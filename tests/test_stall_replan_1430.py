"""#1430 (#1423 R4): a Work whose worker records no progress is re-planned.

Evidence class: model-free unit and service tests.  A fake clock drives the
``StallWatch``; a fake subscription CLI (``StallingEngine``) reports stream
records and goes silent; one real ``bounded_run`` test uses a short-lived
local Python child.  No live model, CLI or account is used.
"""
import json
import subprocess
import sys
import time
import unittest
from unittest import mock

from personal_agent import bounded_execution as be
from personal_agent.bounded_execution import (STALL_RECHECK_SECONDS, STALL_STOP_RECORD, STALLED, EngineInterrupted,
                                              ExecutionResult, StallWatch, bounded_run, interruption_error,
                                              stall_interrupt, stream_tool_events)
from personal_agent.orchestrator import (MAX_REDELEGATIONS, STALL_FLOOR_SECONDS, STALL_MEDIAN_FACTOR, Attempt,
                                         Orchestration, stall_window)

from test_orchestrator import NO_TOOL_CALLS, Engine, Harness, plan


class FakeClock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def codex(kind, item_type, item_id, **extra):
    return json.dumps({'type': kind, 'item': {'id': item_id, 'type': item_type, **extra}})


REASONING = json.dumps({'type': 'item.completed', 'item': {'id': 'r1', 'type': 'reasoning', 'text': 'thinking'}})
MESSAGE = json.dumps({'type': 'item.completed', 'item': {'id': 'm1', 'type': 'agent_message', 'text': 'I am working'}})


class StallWatchClock(unittest.TestCase):
    """The progress clock on a fake clock: tool events only, open calls wait, the decision is gated."""

    def watch(self, window=200, **kwargs):
        clock = FakeClock()
        return StallWatch(window, clock=clock, **kwargs), clock

    def test_a_slow_but_progressing_worker_is_never_stopped(self):
        watch, clock = self.watch()
        for number in range(20):  # 20 windows' worth of time, one tool event just inside each window
            clock.now += watch.window - 1
            self.assertIsNone(watch.poll())
            watch.line(codex('item.started', 'mcp_tool_call', f'c{number}', server='agentos', tool='web_search'))
            watch.line(codex('item.completed', 'mcp_tool_call', f'c{number}', server='agentos', tool='web_search'))
        self.assertIsNone(watch.poll())
        self.assertIsNone(watch.stopped_at)

    def test_silence_past_the_window_stops_with_the_observed_facts(self):
        watch, clock = self.watch(basis='2 x the median default worker turn (100 s)')
        watch.line(codex('item.completed', 'web_search', 's1'))
        clock.now += 199
        self.assertIsNone(watch.poll())
        clock.now += 2
        self.assertEqual(watch.poll(), STALLED)
        self.assertEqual(watch.poll(), STALLED, 'once stopped, the poll keeps answering')
        facts = watch.facts()
        self.assertEqual(facts['silent_seconds'], 201)
        self.assertEqual(facts['window_seconds'], 200)
        self.assertEqual(facts['tool_events'], 1)
        self.assertEqual(facts['last_tools'], ['web_search'])
        self.assertIn('median', facts['window_basis'])

    def tools_finished(self, watch):
        watch.line(codex('item.started', 'mcp_tool_call', 'c1', server='agentos', tool='web_search'))
        watch.line(codex('item.completed', 'mcp_tool_call', 'c1', server='agentos', tool='web_search'))

    def test_reasoning_and_partial_deltas_are_not_progress(self):
        """Tools finished, then only reasoning and partial output past the window: stopped."""
        watch, clock = self.watch()
        self.tools_finished(watch)
        for _ in range(10):
            clock.now += 30
            watch.line(REASONING)
            watch.line(json.dumps({'type': 'item.updated', 'item': {'id': 'm1', 'type': 'agent_message', 'text': 'par'}}))
            watch.line(json.dumps({'type': 'stream_event', 'event': {'type': 'content_block_delta',
                                                                     'delta': {'type': 'text_delta', 'text': 'x'}}}))
            watch.line('not json at all')
        self.assertEqual(watch.poll(), STALLED)
        self.assertEqual(watch.facts()['completed_outputs'], 0)

    def test_completed_messages_after_the_tools_are_progress(self):
        """Tools finished, then a long stretch of completed agent messages: never stopped."""
        watch, clock = self.watch()
        self.tools_finished(watch)
        claude = json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Part two.'}]}})
        for number in range(20):  # 20 windows' worth of time with no tool event
            clock.now += watch.window - 1
            self.assertIsNone(watch.poll())
            watch.line(MESSAGE if number % 2 else claude)
        self.assertIsNone(watch.poll())
        self.assertEqual(watch.facts()['tool_events'], 2)
        self.assertEqual(watch.facts()['completed_outputs'], 20)

    def test_a_completed_message_after_the_stop_keeps_the_stop_accounted(self):
        """Model output is not a call: it never makes a quiescent stop unaccounted."""
        watch, clock = self.watch()
        clock.now += watch.window
        self.assertEqual(watch.poll(), STALLED)
        watch.line(MESSAGE)
        self.assertTrue(watch.quiescent())

    def test_a_call_still_open_is_waiting_on_a_tool_not_stalled(self):
        watch, clock = self.watch()
        watch.line(codex('item.started', 'command_execution', 'x1', command='make'))
        clock.now += 10 * watch.window
        self.assertIsNone(watch.poll())
        watch.line(codex('item.completed', 'command_execution', 'x1', command='make'))
        clock.now += watch.window
        self.assertEqual(watch.poll(), STALLED)

    def test_a_claude_tool_use_stays_open_until_its_result(self):
        watch, clock = self.watch()
        watch.line(json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'text', 'text': 'let me look'}, {'type': 'tool_use', 'id': 'tu1', 'name': 'mcp__agentos__web_search'}]}}))
        clock.now += 5 * watch.window
        self.assertIsNone(watch.poll())
        watch.line(json.dumps({'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'tu1'}]}}))
        clock.now += watch.window
        self.assertEqual(watch.poll(), STALLED)

    def test_the_stop_waits_for_the_replan_check_and_asks_again_later(self):
        answers = [False, True]
        asked = []

        def may_stop():
            asked.append(True)
            return answers.pop(0)
        watch, clock = self.watch(may_stop=may_stop)
        clock.now += watch.window + 1
        self.assertIsNone(watch.poll())
        clock.now += 1
        self.assertIsNone(watch.poll())
        self.assertEqual(len(asked), 1, 'not asked again before the recheck interval')
        clock.now += STALL_RECHECK_SECONDS
        self.assertEqual(watch.poll(), STALLED)
        self.assertEqual(len(asked), 2)

    def test_a_failing_check_never_stops(self):
        def may_stop():
            raise RuntimeError('unreadable')
        watch, clock = self.watch(may_stop=may_stop)
        clock.now += 10 * watch.window
        self.assertIsNone(watch.poll())

    def test_stop_and_the_deadline_come_before_the_stall(self):
        watch, clock = self.watch()
        clock.now += 10 * watch.window
        self.assertEqual(stall_interrupt(watch, lambda: 'stopped')(), 'stopped')
        self.assertIsNone(watch.stopped_at)
        self.assertEqual(stall_interrupt(watch, lambda: None)(), STALLED)

    def test_a_quiescent_stop_is_accounted_from_its_own_stream(self):
        watch, clock = self.watch()
        watch.line(json.dumps({'type': 'turn.started'}))
        watch.line(codex('item.started', 'mcp_tool_call', 'c1', server='agentos', tool='web_search'))
        watch.line(codex('item.completed', 'mcp_tool_call', 'c1', server='agentos', tool='web_search'))
        watch.line(REASONING)
        clock.now += watch.window
        self.assertEqual(watch.poll(), STALLED)
        meta = watch.stopped_meta('codex')
        self.assertEqual(meta['stream_tail'][-1], STALL_STOP_RECORD)
        self.assertEqual(meta['tool_calls'], [], 'the bridge call is Still-recorded, not a host action')
        self.assertEqual(meta['stall']['tool_events'], 2)

    def test_a_tool_record_in_the_drain_leaves_the_stop_unaccounted(self):
        watch, clock = self.watch()
        clock.now += watch.window
        self.assertEqual(watch.poll(), STALLED)
        watch.line(codex('item.started', 'command_execution', 'late', command='rm -rf build'))
        meta = watch.stopped_meta('codex')
        self.assertNotIn('stream_tail', meta)
        self.assertNotIn('tool_calls', meta)
        self.assertIn('stall', meta)

    def test_a_stream_past_its_bound_is_partial(self):
        watch, clock = self.watch()
        with mock.patch.object(be, 'STALL_STREAM_CHARS', 10):
            watch.line(REASONING)
        self.assertTrue(watch.partial)
        clock.now += watch.window
        watch.poll()
        self.assertFalse(watch.quiescent())
        self.assertTrue(watch.summary('codex')['tool_calls_partial'])
        self.assertNotIn(STALL_STOP_RECORD, watch.summary('codex')['stream_tail'])

    def test_stream_tool_events_reads_the_cli_metadata_calls_only(self):
        self.assertEqual(stream_tool_events(json.loads(REASONING)), [])
        self.assertEqual(stream_tool_events(json.loads(MESSAGE)), [])
        from personal_agent.bounded_execution import stream_output_completed
        self.assertTrue(stream_output_completed(json.loads(MESSAGE)))
        self.assertTrue(stream_output_completed({'type': 'result', 'result': 'done'}))
        self.assertTrue(stream_output_completed({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'a'}]}}))
        self.assertFalse(stream_output_completed({'type': 'assistant', 'message': {'content': [{'type': 'thinking'}]}}))
        self.assertFalse(stream_output_completed(json.loads(REASONING)))
        self.assertFalse(stream_output_completed({'type': 'item.updated', 'item': {'type': 'agent_message'}}))
        self.assertFalse(stream_output_completed({'type': 'stream_event'}))
        self.assertEqual(stream_tool_events(json.loads(codex('item.started', 'file_change', 'f1'))),
                         [('f1', 'open', 'file_change')])
        self.assertEqual(stream_tool_events({'type': 'turn.completed'}), [])
        self.assertEqual(stream_tool_events('nope'), [])

    def test_the_stalled_interrupt_has_its_own_failure_class(self):
        error = interruption_error(STALLED, {'stall': {'silent_seconds': 3}})
        self.assertEqual(error.diagnostics()['failure_class'], STALLED)
        self.assertEqual(error.meta['stall'], {'silent_seconds': 3})


class Window(unittest.TestCase):
    """The no-progress window is derived from observed timing, with a floor; no timing, no watch."""

    def test_no_observed_timing_means_no_watch(self):
        self.assertIsNone(stall_window({}))
        self.assertIsNone(stall_window(None, 'high'))
        self.assertIsNone(stall_window({'default': 0, 'high': True}))

    def test_the_planned_level_decides_above_the_floor(self):
        seconds, basis = stall_window({'default': 100, 'high': 300}, 'high')
        self.assertEqual(seconds, STALL_MEDIAN_FACTOR * 300)
        self.assertIn('high', basis)
        seconds, _ = stall_window({'default': 100, 'high': 300}, '')
        self.assertEqual(seconds, max(STALL_FLOOR_SECONDS, STALL_MEDIAN_FACTOR * 100))

    def test_the_floor_holds_for_fast_turns(self):
        seconds, basis = stall_window({'default': 20}, '')
        self.assertEqual(seconds, STALL_FLOOR_SECONDS)
        self.assertIn('floor', basis)

    def test_an_unrecorded_level_takes_the_longest_recorded_median(self):
        seconds, basis = stall_window({'low': 90, 'medium': 150}, 'xhigh')
        self.assertEqual(seconds, STALL_MEDIAN_FACTOR * 150)
        self.assertIn('longest', basis)


class WindowPerEngine(Harness):
    """#1443: the window follows the engine's own observed timing, then the pooled level median, then no watch."""

    def record(self, engine, effort, seconds, number):
        from personal_agent.orchestrator import EVENT_TOOL
        job_id, start = f'{engine}-{number}', time.time() - 3600 + number * 2000
        with self.store.db() as db:
            for tool, status, detail, at in ((EVENT_TOOL, 'planned', {'effort': effort}, start),
                                             ('subscription_engine', 'running', {'engine': engine}, start),
                                             ('subscription_engine', 'succeeded', {'engine': engine}, start + seconds)):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job_id, tool, status, json.dumps(detail), at))

    def window(self, engine, effort='high'):
        self.service._effort_timing = None
        return stall_window(self.service.effort_turn_medians(), effort, self.service.engine_turn_medians(), engine)

    def test_a_slow_engine_is_not_stopped_inside_its_own_window(self):
        for number in range(3):
            self.record('claude', 'high', 600, number)
        for number in range(3, 9):
            self.record('codex', 'high', 60, number)
        pooled = stall_window(self.service.effort_turn_medians(), 'high')
        seconds, basis = self.window('claude')
        self.assertEqual(seconds, STALL_MEDIAN_FACTOR * 600)
        self.assertIn('claude', basis)
        self.assertLess(pooled[0], seconds)
        clock = FakeClock()
        watch = StallWatch(seconds, clock=clock, basis=basis)
        watch.line(codex('item.completed', 'web_search', 's1'))
        clock.now += pooled[0] + 100  # past the pooled window, inside the engine's own
        self.assertIsNone(watch.poll())
        self.assertIsNone(watch.stopped_at)
        self.assertEqual(self.window('codex')[0], STALL_FLOOR_SECONDS)

    def test_an_engine_without_its_own_records_uses_the_pooled_median(self):
        for number in range(3):
            self.record('claude', 'high', 300, number)
        seconds, basis = self.window('codex')
        self.assertEqual(seconds, STALL_MEDIAN_FACTOR * 300)
        self.assertNotIn('codex', basis)

    def test_too_few_own_turns_fall_back_to_the_pooled_median(self):
        for number in range(3):
            self.record('claude', 'high', 300, number)
        self.record('codex', 'high', 900, 5)
        self.assertEqual(self.window('codex')[0], STALL_MEDIAN_FACTOR * 300)

    def test_no_records_means_no_watch(self):
        self.assertIsNone(self.window('codex'))


class RealProcess(unittest.TestCase):
    """The stall stops a real child through the existing Stop poll (process-group kill and drain)."""

    def run_child(self, script, watch, timeout=20):
        return bounded_run(subprocess.run, [sys.executable, '-c', script], cwd=None, env=None, timeout=timeout,
                           interrupted=stall_interrupt(watch, lambda: None), on_line=watch.line)

    def test_a_silent_child_is_killed_and_reported_stalled(self):
        watch = StallWatch(0.5)
        script = ('import json,sys,time\n'
                  'print(json.dumps({"type":"item.completed","item":{"id":"r","type":"reasoning"}}),flush=True)\n'
                  'time.sleep(30)\n')
        started = time.monotonic()
        with self.assertRaises(EngineInterrupted) as caught:
            self.run_child(script, watch)
        self.assertEqual(caught.exception.reason, STALLED)
        self.assertLess(time.monotonic() - started, 10)
        self.assertTrue(watch.quiescent())

    def test_a_slow_progressing_child_finishes(self):
        watch = StallWatch(0.6)
        script = ('import json,time\n'
                  'for n in range(6):\n'
                  '    time.sleep(0.3)\n'
                  '    print(json.dumps({"type":"item.completed","item":{"id":str(n),"type":"web_search"}}),flush=True)\n'
                  'print(json.dumps({"type":"turn.completed"}),flush=True)\n')
        done = self.run_child(script, watch)
        self.assertEqual(done.returncode, 0)
        self.assertIsNone(watch.stopped_at)
        self.assertEqual(watch.events, 6)


class StallingEngine(Engine):
    """A fake subscription CLI whose first turns report ``lines`` and then go silent past the watch's window."""

    def __init__(self):
        super().__init__()
        self.stalls = []  # per turn: a list of stream lines, then silence; None runs normally
        self.watches = []
        self.clock = FakeClock()

    def execute(self, engine, prompt, tools, **kwargs):
        watch = getattr(tools, 'stall_watch', None)
        self.watches.append(watch)
        script = self.stalls.pop(0) if self.stalls else None
        if script is None:
            return super().execute(engine, prompt, tools, **kwargs)
        self.turns.append({'engine': engine, 'prompt': prompt, 'model': kwargs.get('model'),
                           'effort': kwargs.get('effort'), 'offered': sorted(tools._offered())})
        if self.before:
            self.before(tools)
        assert watch is not None, 'the turn was not armed'
        watch.clock = self.clock
        watch.start()
        for line in script:
            watch.line(line)
        poll = stall_interrupt(watch, None)
        for _ in range(20):
            self.clock.now += watch.window / 2
            if poll():
                raise interruption_error(STALLED, {**watch.stopped_meta(engine), 'duration_ms': 1})
        return ExecutionResult('ran to the end', engine, 0, self.meta)


class ServiceReplan(Harness):
    """The stalled attempt is cancelled and re-planned once with the stall facts."""

    def setUp(self):
        super().setUp()
        self.engine = StallingEngine()
        self.service.execution_adapter = self.engine
        self.medians = {'default': 100}
        self.service.effort_turn_medians = lambda: dict(self.medians)

    def offered(self, plan_index):
        return set(self.asked_plans[plan_index][2]['properties']['worker']['enum'])

    def facts(self, plan_index):
        return self.asked_plans[plan_index][0].facts

    def test_a_stalled_attempt_is_stopped_and_replanned_with_the_stall_facts(self):
        self.engine.stalls = [[json.dumps({'type': 'turn.started'}), REASONING], None]
        self.script([plan('codex', 'Look it up.'), plan('codex', 'Answer from what you know.', model='gpt-5.6-luna')],
                    goals=[True])
        job, row = self.run_work('알려줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['response'], 'cli answer')
        self.assertEqual(len(self.engine.turns), 2)
        self.assertEqual(len(self.asked_plans), 2, 'exactly one re-plan')
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next']), ('stalled', 'redelegate'))
        self.assertEqual(first['stall']['window_seconds'], STALL_MEDIAN_FACTOR * 100)
        self.assertGreaterEqual(first['stall']['silent_seconds'], STALL_MEDIAN_FACTOR * 100)
        # One observed-fact line: the seconds, no estimate.
        self.assertIn(f"{first['stall']['silent_seconds']}초 동안 도구를 쓰지도 답을 내놓지도 않아", first['text'])
        replan = self.facts(1)['previous_attempts']
        self.assertIn('evaluation=stalled', replan)
        self.assertIn('observed stall=no tool event or completed output for', replan)
        self.assertIn('window 200 s', replan)
        # Setting off: the Main AI's worker only, and it stays runnable after a stall.
        self.assertEqual(self.offered(1), {'codex'})
        self.assertEqual(self.engine.turns[1]['engine'], 'codex')

    def test_with_the_combined_setting_on_the_replan_is_offered_the_combined_ais(self):
        self.engine.stalls = [[REASONING]]
        with mock.patch.object(self.service.main_ai, 'together_members', return_value=('openai',)):
            self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
            job, row = self.run_work('알려줘')
        self.assertEqual(self.offered(0), {'codex'}, 'a first plan is the Main AI only')
        self.assertEqual(self.offered(1), {'codex', 'openai'})
        self.assertEqual(row['status'], 'succeeded')
        self.assertTrue(self.transport.bodies, 'the re-plan moved the Work to the combined AI')
        self.assertEqual(self.events(job, 'evaluated')[0][1]['outcome'], 'stalled')

    def test_a_shortfall_replan_is_unchanged_by_the_setting(self):
        """Only a stall widens the offer; a judged shortfall keeps today's ``available()``."""
        self.engine.stalls = [None, None]
        with mock.patch.object(self.service.main_ai, 'together_members', return_value=('openai',)):
            self.script([plan('codex', 'Look it up.'), plan('codex', 'Again.', model='gpt-5.6-luna')], goals=[False, True])
            self.run_work('알려줘')
        self.assertEqual(self.offered(1), {'codex'})

    def test_no_observed_timing_arms_no_watch(self):
        self.medians = {}
        self.engine.stalls = [None]
        self.script([plan('codex', 'Look it up.')], goals=[True])
        _job, row = self.run_work('알려줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(self.engine.watches, [None])

    def test_the_armed_watch_uses_the_engines_own_median(self):
        """#1443: the caller passes the engine, so a slow engine's watch is longer than the pooled one."""
        self.service.engine_turn_medians = lambda: {'codex': {'default': 700}}
        self.engine.stalls = [None]
        self.script([plan('codex', 'Look it up.')], goals=[True])
        self.run_work('알려줘')
        self.assertEqual(self.engine.watches[0].window, STALL_MEDIAN_FACTOR * 700)
        self.assertIn('codex', self.engine.watches[0].basis)

    def test_an_attempt_that_recorded_an_effect_is_not_stopped(self):
        """C8: an attempt with a recorded effect cannot be re-delegated, so the stall never stops it."""
        def effect(tools):
            tools.capabilities.record('save_note', 'succeeded', json.dumps({'host_action': 'save_note', 'evidence': {}}))
        self.engine.before = effect
        self.engine.stalls = [[REASONING]]
        self.script([plan('codex', 'Save it.'), plan('codex', 'Save it again.')], goals=[True])
        job, row = self.run_work('저장해줘')
        self.assertEqual(len(self.engine.turns), 1, 'the effect was not run a second time')
        self.assertEqual(len(self.asked_plans), 1)
        self.assertIsNone(self.engine.watches[0].stopped_at)
        self.assertNotIn('stalled', [detail['outcome'] for _status, detail in self.events(job, 'evaluated')])
        with self.store.db() as db:
            saved = db.execute("SELECT COUNT(*) FROM tool_events WHERE job_id=? AND tool='save_note'", (job,)).fetchone()[0]
        self.assertEqual(saved, 1)

    def test_a_reported_host_action_keeps_the_turn_running_on_trusted_local(self):
        self.engine.stalls = [[codex('item.started', 'command_execution', 'x1', command='touch a'),
                               codex('item.completed', 'command_execution', 'x1', command='touch a')]]
        self.script([plan('codex', 'Do it.'), plan('codex', 'Again.')], goals=[True])
        self.run_work('해줘')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertIsNone(self.engine.watches[0].stopped_at)

    def test_the_last_allowed_attempt_is_never_stopped(self):
        """The stall spends the existing re-delegation budget and never extends it."""
        self.engine.stalls = [[REASONING]] * (MAX_REDELEGATIONS + 1) + [[REASONING]]
        plans = [plan('codex', f'Try {n}.', model=('gpt-5.6-luna' if n % 2 else '')) for n in range(MAX_REDELEGATIONS + 2)]
        self.script(plans, goals=[True])
        job, _row = self.run_work('알려줘')
        outcomes = [detail['outcome'] for _status, detail in self.events(job, 'evaluated')]
        self.assertLessEqual(len(self.engine.turns), MAX_REDELEGATIONS + 1)
        self.assertLessEqual(len(self.asked_plans), MAX_REDELEGATIONS + 1)
        # The last attempt ran to its own end: its watch never stopped it.
        self.assertIsNone(self.engine.watches[-1].stopped_at)
        self.assertNotEqual(outcomes[-1], 'stalled')

    def test_a_stalled_turn_is_left_out_of_the_observed_timing(self):
        self.engine.stalls = [[REASONING], None]
        self.script([plan('codex', 'Look it up.'), plan('codex', 'Again.', model='gpt-5.6-luna')], goals=[True])
        self.run_work('알려줘')
        del self.service.effort_turn_medians
        self.service._effort_timing = None
        with self.store.db() as db:
            rows = db.execute("SELECT status,detail FROM tool_events WHERE tool='subscription_engine' AND status!='running'").fetchall()
        self.assertEqual([json.loads(row['detail']).get('failure_class') for row in rows], [STALLED, None])
        # Three 100 s turns and three 1000 s stalled ones at one level: counted, the stalled turns
        # would make the median 1000 s; left out, it stays 100 s.
        from personal_agent.orchestrator import EVENT_TOOL
        now = time.time() - 3600
        with self.store.db() as db:
            for number, (seconds, failure) in enumerate([(100, None)] * 3 + [(1000, STALLED)] * 3):
                job_id, start = f'timing-{number}', now + number * 2000
                end = {'engine': 'codex', **({'failure_class': failure} if failure else {})}
                for tool, status, detail, at in ((EVENT_TOOL, 'planned', {'effort': 'high'}, start),
                                                 ('subscription_engine', 'running', {'engine': 'codex'}, start),
                                                 ('subscription_engine', 'failed' if failure else 'succeeded', end,
                                                  start + seconds)):
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (job_id, tool, status, json.dumps(detail), at))
        medians, text = self.service._effort_timing_read()
        self.assertEqual(medians['high'], 100)
        self.assertIn('high 100 s (3 turns)', text)


class OrchestrationBudget(unittest.TestCase):
    def test_may_replan_follows_the_attempt_limit(self):
        orchestration = Orchestration(None, None, request='x')
        self.assertFalse(orchestration.may_replan(), 'not orchestrated')
        orchestration.orchestrated = True
        orchestration.attempts = [Attempt(n + 1, 'codex') for n in range(MAX_REDELEGATIONS)]
        self.assertTrue(orchestration.may_replan())
        orchestration.attempts.append(Attempt(MAX_REDELEGATIONS + 1, 'codex'))
        self.assertFalse(orchestration.may_replan())
        orchestration.attempts = [Attempt(1, 'codex')]
        orchestration.attempts[0].steer = True
        self.assertFalse(orchestration.may_replan(), 'a steer continuation is never re-delegated')


if __name__ == '__main__':
    unittest.main()
