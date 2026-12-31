"""ORCH-01 (#710): the Judgment AI orchestrates each Work.

Evidence class: model-free unit and service tests.  A scripted
``FixtureDecisionEngine`` plays the Judgment AI (plan and ``goal_reached``),
a fixture HTTP transport plays the API worker, and a fake execution adapter
plays the subscription CLI; the real ``AgentService.run_one``, ``run_agent``,
``Capabilities``, bridge argv/config builders and ``mcp_bridge.serve`` run
unchanged.  No live model, CLI, account or credential is used, and no
request, site, provider or category is named in ``src``.
"""
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from personal_agent.conversation_handoff import Judgment
from personal_agent import bounded_execution
from personal_agent import browser_session as bs
from personal_agent import mcp_bridge
from personal_agent.agent_runtime import GOAL_NOT_SHOWN, GOAL_UNJUDGED, WorkBudget, render_turn_prompt, turn_context
from personal_agent.bounded_execution import (BOUNDED_PROFILE, AgentOSMcpTools, BoundedExecutionAdapter,
                                              ExecutionError, ExecutionResult, turn_actions)
from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.current_context import render as render_context
from personal_agent.decision import (OUTCOME_DECIDED, OUTCOME_MALFORMED, OUTCOME_UNAVAILABLE, STRUCTURED_UNSUPPORTED,
                                     BinaryDecision, DecisionContext, DecisionPolicy, FixtureDecisionEngine,
                                     ModelDecisionEngine, RoutedDecisionEngine, StructuredDecision,
                                     UnavailableDecisionEngine, audit_record, fixture_confidence)
from personal_agent.decision_adapters import JevDecisionEngine
from personal_agent.memory_service import VOICE_PREFERENCE_KEY
from personal_agent.messages import msg
from personal_agent.orchestrator import (ATTEMPTS_CHARS, CONVERSATION_CHARS, EVENT_TOOL, OBSERVATION_CHARS, PAGE_TEXT_FLOOR_CHARS, PAGE_TEXT_HEADER,
                                         observations_with_pages, FALLBACK_TEXT, MAX_REDELEGATIONS, NOTICE_ONCE,
                                         PURPOSE, QUESTION, SECTIONS, Attempt, Catalogue, Orchestration, plan_schema,
                                         render_catalogue)
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.subscription_engines import SubscriptionEngines
from test_openai_responses_994 import responses_reply

OPENAI_KEY = 'sk-fixture-openai-0710'
#: A bundled listing without the ranked gpt-6-luna (codex-cli 0.153.4 shape).
BUNDLED = ('gpt-5.6-terra', 'gpt-5.6-luna', 'gpt-5.5')
SEARCH_TOOLS = ('web_search',)
#: #795: what ``cli_metadata`` reports for a complete CLI stream with no tool
#: call.  A trusted-local attempt is re-delegated only when its CLI reported this much.
NO_TOOL_CALLS = {'tool_calls': [], 'stream_tail': ['thread.started', 'turn.started', 'turn.completed']}



def system_text(content):
    """The system text of a Responses input item; #1164 sends Still's static prefix as text blocks."""
    return content if isinstance(content, str) else ''.join(block['text'] for block in content)

def reported(calls, end='turn.completed'):
    """``cli_metadata``'s shape for a stream that ended with ``end`` and reported ``calls``."""
    return {'tool_calls': list(calls), 'stream_tail': ['turn.started', end]}


def plan(worker, notes, *, model='', reason='fits', effort=None):
    """One plan (#820, #826): worker, model and optional notes; it never selects context, criteria or a tool subset."""
    return {'reply': '', 'recall_query': '', 'worker': worker, 'model': model, 'brief': {'notes': notes}, 'reason': reason,
            **({'effort': effort} if effort is not None else {})}


def decided(data, probability=0.9):
    return StructuredDecision(OUTCOME_DECIDED, data, fixture_confidence(probability))


class Transport:
    """OpenAI Responses: the connection probe, then scripted answers."""

    def __init__(self):
        self.bodies = []
        self.answers = []

    def __call__(self, url, body, headers=None, timeout=60):
        tools = body.get('tools') or []
        names = [tool['name'] for tool in tools]
        if 'agentos_connection_probe' in names:
            return responses_reply({'role': 'assistant', 'tool_calls': [
                {'id': 'p1', 'type': 'function', 'function': {'name': 'agentos_connection_probe', 'arguments': '{}'}}]}, body['model'])
        if not tools:
            return responses_reply({'role': 'assistant', 'content': 'ok'}, body['model'])
        self.bodies.append(json.loads(json.dumps(body)))
        answer = self.answers.pop(0) if self.answers else 'api answer'
        return responses_reply({'role': 'assistant', 'content': answer}, body['model'])


class Engine:
    """A fake subscription CLI: records what each turn was given and answers."""

    def __init__(self):
        self.turns = []
        self.answers = []
        self.before = None
        self.fail = []
        self.meta = dict(NO_TOOL_CALLS)

    def execute(self, engine, prompt, tools, **kwargs):
        offered = sorted(tools._offered())
        self.turns.append({'engine': engine, 'prompt': prompt, 'model': kwargs.get('model'), 'effort': kwargs.get('effort'),
                           'native_search': tools.native_search, 'reason': tools.native_search_reason,
                           'offered': offered,
                           'context': kwargs.get('context')})
        if self.before:
            self.before(tools)
        if self.fail:
            raise self.fail.pop(0)
        return ExecutionResult(self.answers.pop(0) if self.answers else 'cli answer', engine, 0, self.meta)

    def login_status(self, engine_id, binary=None):
        return {'state': 'signed-in'}


class EarlyPlan(unittest.TestCase):
    """#1261: the plan call asked while routing runs stands in only for the same inputs."""

    def catalogue(self):
        return OrchestrationUnit.catalogue(self)

    def orchestration(self, asked, request='요청', budget=None, current=None):
        def structured(context, question, schema):
            asked.append(context.facts['owner_request'])
            return decided(plan('a', 'g'))
        engine = FixtureDecisionEngine(structured=structured)
        events = []
        orchestration = Orchestration(ConversationJudgments(engine), self.catalogue(), request=request, budget=budget,
                                      sections={'current_context': current} if current else None,
                                      record=lambda status, detail: events.append((status, detail)))
        return orchestration, events

    @staticmethod
    def clock(local, age=2, status='fresh'):
        """A current-context section read at ``local`` (Seoul) with one shared position."""
        return render_context({'version': 'current-context-v1', 'as_of': 'moves', 'timezone': 'Asia/Seoul',
                               'local_time': local, 'locations': [{'ref': 'obs:1', 'kind': 'position',
                                                                   'status': status, 'age_min': age,
                                                                   'approx': '37.57,126.98'}]})

    def test_a_minute_that_passed_while_routing_ran_uses_the_early_answer(self):
        """#384: the clock and a position's age move by themselves; the plan asked over 12:00 stands."""
        asked = []
        early = self.orchestration(asked, current=self.clock('2026-10-14T12:00+09:00 Wed'))[0].early_plan()
        orchestration, events = self.orchestration(asked, current=self.clock('2026-10-14T12:01+09:00 Wed', age=3))
        orchestration.first(early=self.future(early))
        self.assertEqual(asked, ['요청'], 'one plan call, asked early')
        self.assertTrue(events[0][1]['early'])
        self.assertNotIn('early_missed', events[0][1])

    def test_the_plan_record_carries_when_the_plan_call_started_and_how_long_it_took(self):
        """#1795: planning cost is measurable from clock readings; the plan itself is unchanged."""
        import time
        asked = []
        orchestration, events = self.orchestration(asked)
        before = time.time()
        orchestration.first()
        after = time.time()
        detail = events[0][1]
        self.assertTrue(before - 1 <= detail['plan_started_at'] <= after)
        self.assertIsInstance(detail['plan_ms'], int)
        self.assertGreaterEqual(detail['plan_ms'], 0)
        self.assertLessEqual(detail['plan_ms'], int((after - before) * 1000) + 1)

    def test_a_new_day_or_a_changed_position_still_asks_again(self):
        """#384: local midnight and a position that went stale are real changes."""
        for before, after in ((self.clock('2026-10-14T23:59+09:00 Wed'), self.clock('2026-10-15T00:00+09:00 Thu')),
                              (self.clock('2026-10-14T12:00+09:00 Wed'),
                               self.clock('2026-10-14T12:00+09:00 Wed', status='stale'))):
            with self.subTest(after=after):
                asked = []
                early = self.orchestration(asked, current=before)[0].early_plan()
                orchestration, events = self.orchestration(asked, current=after)
                orchestration.first(early=self.future(early))
                self.assertEqual(asked, ['요청', '요청'])
                self.assertEqual(events[0][1]['early_missed'], ['current_context'])

    @staticmethod
    def future(value):
        import concurrent.futures
        future = concurrent.futures.Future()
        future.set_result(value)
        return future

    def test_the_same_inputs_use_the_early_answer_without_a_second_call(self):
        asked = []
        early = self.orchestration(asked, budget=WorkBudget())[0].early_plan()
        orchestration, events = self.orchestration(asked, budget=WorkBudget())
        attempt = orchestration.first(early=self.future(early))
        self.assertEqual((attempt.worker, asked), ('a', ['요청']), 'one plan call, asked early')
        self.assertEqual(events[0][0], 'planned')
        self.assertTrue(events[0][1]['early'])

    def test_changed_inputs_ask_again(self):
        asked = []
        early = self.orchestration(asked, request='처음 메시지')[0].early_plan()
        orchestration, events = self.orchestration(asked, request='다시 쓴 메시지')
        orchestration.first(early=self.future(early))
        self.assertEqual(asked, ['처음 메시지', '다시 쓴 메시지'])
        self.assertNotIn('early', events[0][1])

    def test_a_failed_early_answer_stands_but_a_budget_stop_or_an_error_does_not(self):
        asked = []
        orchestration, events = self.orchestration(asked)
        digest = orchestration.plan_digest(self.catalogue().available())
        attempt = orchestration.first(early=self.future({'digest': digest, 'data': None, 'failure': 'plan_malformed'}))
        self.assertEqual((attempt.fallback, asked), ('plan_malformed', []), 'the same call already answered')
        for early in (self.future({'digest': digest, 'data': None, 'failure': 'budget_short'}),
                      self.future(None)):
            asked.clear()
            self.orchestration(asked)[0].first(early=early)
            self.assertEqual(asked, ['요청'])
        import concurrent.futures
        broken = concurrent.futures.Future()
        broken.set_exception(RuntimeError('early thread failed'))
        asked.clear()
        self.orchestration(asked)[0].first(early=broken)
        self.assertEqual(asked, ['요청'])

    def test_a_miss_names_the_inputs_that_changed(self):
        """#1293: an unused early plan says which input moved (names only), never a value."""
        asked = []
        early = self.orchestration(asked, request='처음 메시지')[0].early_plan()
        orchestration, events = self.orchestration(asked, request='다시 쓴 메시지')
        orchestration.first(early=self.future(early))
        self.assertEqual(events[0][1]['early_missed'], ['owner_request'])
        self.assertNotIn('다시 쓴', json.dumps(events[0][1]['early_missed'], ensure_ascii=False))
        same = self.orchestration(asked)[0].early_plan()
        orchestration, events = self.orchestration(asked)
        orchestration.first(early=self.future(same))
        self.assertNotIn('early_missed', events[0][1])

    def test_the_budget_is_checked_where_the_plan_was_asked_before(self):
        asked = []
        early = self.orchestration(asked)[0].early_plan()
        asked.clear()
        spent, _events = self.orchestration(asked, budget=WorkBudget(seconds=30))
        self.assertEqual(spent.first(early=self.future(early)).fallback, 'budget_short')


class Clock:
    """The current-context clock: fixed unless a test moves it (#9)."""

    #: 2026-10-14 (a Wednesday) 12:00:30 UTC, mid-minute and mid-day.
    START = 1_791_979_230.0

    def __init__(self):
        self.now = self.START

    def __call__(self):
        return self.now


class Harness(unittest.TestCase):
    """Two configured workers: Codex (the default Main AI) and a verified OpenAI API route."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.store = QuickStore(self.tmp / 'state')
        self.transport = Transport()
        self.engine = Engine()
        self.service = AgentService(self.store, adapter=ModelAdapter(self.transport),
                                    subscription_engines=SubscriptionEngines(finder=lambda _: '/runtime/cli', clock=lambda: 1),
                                    execution_adapter=self.engine,
                                    browser_profile=bs.BrowserProfile(self.tmp / 'browser', available=lambda: False))
        # #9: the plan reads the clock to the minute (#1308).  On the wall clock a minute
        # boundary between the #1261 early plan and the Work's own plan call made the Work
        # ask again, and a one-plan script then answered nothing (``judgment_unavailable``).
        self.clock = Clock()
        self.service.context_observations.clock = self.clock
        self.service.use_decision_engine(UnavailableDecisionEngine())
        # The owner connected OpenAI with 확인하고 사용, then made Codex the Main AI.
        self.service.save_main_ai_key({'provider': 'openai', 'key': OPENAI_KEY})
        with mock.patch.object(self.service.decision_routes, 'follow_main_switched', return_value={'state': 'skipped'}):
            self.service.activate_main_ai({'route': 'openai'})
            self.service.activate_main_ai({'route': 'codex'})
        self.assertEqual(self.service.main_ai.current(), 'codex')
        # #735: what `codex debug models --bundled` lists for the installed binary.
        self.service.decision_routes.bundled_models = lambda engine: list(BUNDLED)
        self.plans, self.goals = [], []
        self.asked_plans = []
        self.same_first_plan = False

    def use_main(self, route):
        """Make ``route`` the Main AI; #1431: a plan then runs that worker while it can run."""
        with mock.patch.object(self.service.decision_routes, 'follow_main_switched', return_value={'state': 'skipped'}):
            self.service.activate_main_ai({'route': route})
        self.assertEqual(self.service.main_ai.current(), route)

    def script(self, plans, goals=(), owner_inputs=()):
        """The Judgment AI: ``plans`` answer the plan calls in order, ``goals`` the CLI goal judgments,
        ``owner_inputs`` the #740 owner-input judgments asked after a goal judged no."""
        self.plans, self.goals, self.owner_inputs = list(plans), list(goals), list(owner_inputs)
        self.asked_owner_inputs = []
        self.asked_goals = []
        # ``same_first_plan``: the first plan each Work was given answers that Work's first-plan
        # question again.  A Work asks its first plan again when the #1261 early plan's inputs no
        # longer match; on a loaded CI runner that took the next scripted plan (the one meant for a
        # re-plan), so the Work ran the wrong worker and the test read no evaluation.  A class that
        # tests what follows the first plan, not the early-plan reuse itself, turns it on.
        first_plans = {}
        self.reasked_first_plans = []

        def structured(context, question, schema):
            # Background upkeep and other semantic questions do not own this
            # Work's orchestration script (#1286).
            if context.purpose != PURPOSE:
                return None
            first = (self.same_first_plan and context.work_id is not None
                     and (context.facts or {}).get('previous_attempts') == 'none')
            if first and context.work_id in first_plans:
                self.reasked_first_plans.append(context.work_id)
                return first_plans[context.work_id]
            self.asked_plans.append((context, question, schema))
            if not self.plans:
                return None
            item = self.plans.pop(0)
            answer = item if isinstance(item, StructuredDecision) or item is None else decided(item)
            if first:
                first_plans[context.work_id] = answer
            return answer

        def judge(context, proposition):
            if context.purpose == 'owner-input-needed':
                self.asked_owner_inputs.append(context)
                if self.owner_inputs:
                    return BinaryDecision(OUTCOME_DECIDED, self.owner_inputs.pop(0), fixture_confidence())
                return None
            if context.purpose == 'goal-reached':
                self.asked_goals.append(context)
            if context.purpose != 'goal-reached' or not self.goals:
                return None
            return BinaryDecision(OUTCOME_DECIDED, self.goals.pop(0), fixture_confidence())
        engine = FixtureDecisionEngine(structured=structured, judge=judge)
        self.service.use_decision_engine(engine)
        return engine

    def run_work(self, text, key=None, owner_words=False):
        job = self.store.enqueue(text, key or f'orch-{len(self.engine.turns)}-{len(self.transport.bodies)}-{text}',
                                 owner_typed=owner_words, owner_words=owner_words)
        self.assertTrue(self.service.run_one())
        return job, self.store.job(job)

    def codex_tools(self):
        from personal_agent.orchestrator import worker_catalogue
        return worker_catalogue(self.service).worker('codex')['tools']

    def events(self, job, status=None):
        with self.store.db() as db:
            rows = db.execute('SELECT status,detail FROM tool_events WHERE job_id=? AND tool=? ORDER BY id',
                              (job, EVENT_TOOL)).fetchall()
        return [(row['status'], json.loads(row['detail'])) for row in rows if status is None or row['status'] == status]


class ScriptIsolation(Harness):
    def test_unrelated_background_judgment_cannot_consume_a_work_plan(self):
        from concurrent.futures import ThreadPoolExecutor
        engine = self.script([plan('codex', 'First attempt.'), plan('codex', 'Finish the remaining research.', model='gpt-5.6-luna')],
                             goals=[False, True])
        unrelated = []
        def during_attempt(_tools):
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix='fixture-upkeep') as pool:
                result = pool.submit(engine.structured, DecisionContext('owner-model-upkeep', {}, work_id='other'),
                                     'unrelated upkeep', {}).result(timeout=5)
                unrelated.append(result)
        self.engine.before = during_attempt
        job, row = self.run_work('두 자료를 비교해줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.engine.turns), 2)
        self.assertTrue(unrelated)
        self.assertTrue(all(result.outcome == OUTCOME_UNAVAILABLE for result in unrelated))
        self.assertEqual(len(self.asked_plans), 2)
        self.assertTrue(all(context.purpose == 'work-orchestration' for context, _, _ in self.asked_plans))


class EarlyPlanContinuity(Harness):
    """#309 L1: speculative planning overlaps continuity without escaping its Work."""

    def followup(self, relation, status='succeeded'):
        import threading
        from personal_agent.agent_runtime import WorkLedger
        from personal_agent.decision import SelectionDecision
        from personal_agent.conversation_handoff import (IntentDecision, INTENT_CONVERSATION, AUTHORITY_OWNER,
                                                         FOLLOWUP_RELATIONS)
        previous = self.store.enqueue('Earlier request', 'earlier-plan')
        self.service.conversation_focus.record(IntentDecision(INTENT_CONVERSATION, AUTHORITY_OWNER), previous)
        with self.store.db() as db:
            db.execute('UPDATE jobs SET status=? WHERE id=?', (status, previous))
        self.previous = previous
        self.previous_turns = WorkLedger(self.store, previous).used('turns')
        self.engine.turns.clear()
        self.asked_plans.clear()
        engine = self.script([plan('codex', 'Speculative notes.'), plan('codex', 'Fresh notes.')], goals=[True])
        plan_started, continuity_running = threading.Event(), threading.Event()
        structured = engine._structured

        def planning(context, question, schema):
            if context.purpose == PURPOSE and not self.asked_plans:
                self.assertTrue(continuity_running.wait(5), 'continuity never started')
                plan_started.set()
            return structured(context, question, schema)

        def choose(context, candidates, question):
            if context.purpose != 'conversation-followup':return None
            continuity_running.set()
            self.assertTrue(plan_started.wait(5), 'plan did not start while continuity was blocked')
            choice = relation + ' w1' if relation in FOLLOWUP_RELATIONS else relation  # #1087: the latest Work
            return SelectionDecision(OUTCOME_DECIDED, choice, candidates=candidates, confidence=fixture_confidence())

        engine._structured, engine._choose = planning, choose
        futures = []
        start, record = self.service.start_early_judgment, self.service.record_continuity

        def start_early(work_id, call, *args, **kwargs):
            future = start(work_id, call, *args, **kwargs)
            if call == self.service.early_work_plan:futures.append(future)
            return future

        def record_continuity(*args, **kwargs):
            # #1759: only a retry (which migrates the budget) waits for the speculative plan here;
            # a reference or correction link is recorded without waiting (test_routing_stale_plan_1759).
            if relation == 'retry':
                self.assertTrue(futures[0].done(), 'settle before migrating the budget')
            return record(*args, **kwargs)

        complete = self.service.complete_continuity_turn

        def complete_continuity_turn(*args, **kwargs):
            # #2137: an executed cancel waits for it only where the turn ends.
            self.assertTrue(futures[0].done(), 'settle before ending the turn')
            return complete(*args, **kwargs)

        runs, route = [], self.service._route_work

        def routed(run):
            runs.append(run)
            return route(run)
        with mock.patch.object(self.service, 'start_early_judgment', start_early), \
                mock.patch.object(self.service, 'record_continuity', record_continuity), \
                mock.patch.object(self.service, 'complete_continuity_turn', complete_continuity_turn), \
                mock.patch.object(self.service, '_route_work', routed):
            job, row = self.run_work('Current request')
        self.assertTrue(futures[0].done(), 'no speculative judgment outlives its Work')
        self.assertTrue(plan_started.is_set())
        self.assertIsNone(runs[0].early_plan, 'no plan future survives the Work')
        self.assertEqual(self.asked_plans[0][0].facts['continues'], 'none')
        self.assertIn('plan_context_messages', self.store.turn_provenance(job))
        self.assertIn('owner_information', self.store.turn_provenance(job))
        self.turns = WorkLedger(self.store, job).used('turns')
        return job, row

    def test_no_relation_overlaps_and_reuses_one_charged_plan(self):
        job, row = self.followup(None)
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.asked_plans), 1)
        self.assertTrue(self.events(job, 'planned')[0][1]['early'])
        self.assertEqual(self.turns, 4, 'one plan, one worker turn, one goal judgment and one unmade-check judgment')

    def test_cancel_settles_charges_and_audits_without_using_or_delivering_the_plan(self):
        # #1261: Still's cancel reply ends the turn only when a Work was withdrawn (here a waiting one).
        with mock.patch.object(self.service, 'cancel_focused_work', return_value=(True, 'Cancelled the earlier request.')):
            job, row = self.followup('cancel', status='running')
        self.assertEqual(row['model'], 'continuity')
        self.assertEqual(row['relation_kind'], 'cancel')
        self.assertEqual(self.turns, 1, 'only the speculative plan spent a turn')
        self.assertEqual(len(self.asked_plans), 1)
        self.assertEqual(self.engine.turns, [])
        self.assertEqual(self.events(job, 'planned'), [])
        self.assertNotIn('Speculative notes.', row['response'])

    def test_a_relation_changes_continues_and_the_plan_is_asked_again_over_the_link(self):
        # #1658: the plan asked over the unlinked state is spent, not used; the one asked again
        # as soon as the link is recorded (beside routing) carries ``continues`` and is used.
        job, row = self.followup('reference')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.asked_plans), 2)
        self.assertIn('[owner] Earlier request', self.asked_plans[1][0].facts['continues'])
        [(_status, detail)] = self.events(job, 'planned')
        self.assertNotIn('early_missed', detail)
        self.assertTrue(detail['early'])
        self.assertEqual(self.turns, 5, 'two plans, one worker turn, one goal judgment and one unmade-check judgment')
        self.assertNotIn('Speculative notes.', self.engine.turns[0]['prompt'])
        self.assertIn('Fresh notes.', self.engine.turns[0]['prompt'])

    def test_retry_discards_the_plan_and_folds_its_charge_into_the_original_budget(self):
        job, row = self.followup('retry', status='failed')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['relation_kind'], 'retry')
        self.assertEqual(len(self.asked_plans), 2)
        self.assertEqual(self.asked_plans[1][0].facts['owner_request'], 'Earlier request')
        self.assertIn('[owner] Earlier request', self.asked_plans[1][0].facts['continues'])
        self.assertEqual(self.turns, self.previous_turns + 5)
        self.assertNotIn('early', self.events(job, 'planned')[0][1])
        self.assertNotIn('Speculative notes.', self.engine.turns[0]['prompt'])
        self.assertIn('Fresh notes.', self.engine.turns[0]['prompt'])


class RoutingAndBriefs(Harness):
    def test_an_ordinary_new_request_is_planned_while_routing_runs(self):
        """#1261: the routed Work reads the plan asked alongside routing; nothing is asked twice."""
        self.script([plan('codex', 'Look it up.')], goals=[True])
        job, row = self.run_work('이 두 가지 비교해줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.asked_plans), 1)
        self.assertTrue(self.events(job, 'planned')[0][1]['early'])

    def test_a_minute_boundary_during_routing_keeps_the_early_plan(self):
        """#384 (was #9): the early plan was asked over the earlier minute of the same day, so it
        answers the Work; the worker still reads its own sections, at the later minute."""
        import threading
        self.clock.now = Clock.START - Clock.START % 60 + 59.0
        snapshot, worker = self.service.current_context_text, threading.current_thread()
        runs, route = [], self.service._route_work

        def routed(run):
            runs.append(run)
            return route(run)

        def current_context_text(job):
            if threading.current_thread() is worker:
                runs[0].early_plan.result()  # the early plan read 12:00
                self.clock.now += 2  # the Work reads its own sections at 12:01
            return snapshot(job)
        self.script([plan('codex', 'Asked at 12:00.')], goals=[True])
        with mock.patch.object(self.service, 'current_context_text', current_context_text), \
                mock.patch.object(self.service, '_route_work', routed):
            job, row = self.run_work('이 두 가지 비교해줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.asked_plans), 1)
        [(_s, planned)] = self.events(job, 'planned')
        self.assertTrue(planned['early'])
        self.assertNotIn('early_missed', planned)
        self.assertIn('Asked at 12:00.', self.engine.turns[-1]['prompt'])
        later = self.service.current_context_text(self.store.job(job))
        # ``as_of`` is always there; ``local_time`` needs a zone the CI host may not have.
        self.assertEqual(json.loads(later.split('\n')[1])['as_of'], '2026-10-14T12:01:00Z')
        self.assertIn('"as_of":"2026-10-14T12:01:00Z"', self.engine.turns[-1]['prompt'],
                      'the worker reads the later minute')

    def test_saved_api_effort_reaches_worker_and_record(self):
        with mock.patch.object(self.service.decision_routes, 'follow_main_switched', return_value={'state': 'skipped'}):
            self.service.activate_main_ai({'route': 'openai', 'model_mode': 'auto', 'effort': 'high'})
        self.script([plan('openai', 'Fixture work')], goals=[True])
        job, result = self.run_work('Fixture API effort')
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(self.transport.bodies[-1]['reasoning'], {'effort': 'high'})
        self.assertEqual(self.store.turn_provenance(job)['workers'][-1]['effort'], 'high')

    def test_owner_effort_follows_only_the_owner_model(self):
        from personal_agent.main_ai import MAIN_AI_CHOICES, SUBSCRIPTION_MODELS
        self.store.put(SUBSCRIPTION_MODELS, {'codex': 'gpt-5.6-luna'})
        self.store.put(MAIN_AI_CHOICES, {'codex': {'mode': 'pinned', 'effort': 'high'}})
        self.service.decision_routes.bundled_efforts = lambda engine: {'gpt-5.6-luna': ['low', 'medium', 'high']}
        for index, (model, effort, expected) in enumerate([
                ('gpt-5.6-luna', None, 'high'), ('gpt-5.6-terra', None, None),
                ('gpt-5.6-luna', 'medium', 'medium')]):
            with self.subTest(model=model, effort=effort):
                self.script([plan('codex', 'Check it.', model=model, effort=effort)], goals=[True])
                job, result = self.run_work('Fixture owner effort ' + str(index))
                self.assertEqual(result['status'], 'succeeded')
                self.assertEqual(self.engine.turns[-1]['effort'], expected)
                self.assertEqual(self.store.turn_provenance(job)['workers'][-1]['effort'], expected or '')
                with self.store.db() as db:
                    rows = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='subscription_engine' AND status='running'", (job,)).fetchall()
                self.assertEqual(json.loads(rows[-1]['detail'])['effort'], expected or '')

    def test_the_planned_effort_reaches_the_worker_turn_and_its_evidence(self):
        """#1434: the catalogue shows each model's declared efforts; the chosen one reaches the CLI turn."""
        self.service.decision_routes.bundled_efforts = lambda engine: (
            {'gpt-5.6-luna': ['low', 'medium', 'high']} if engine == 'codex' else {})
        self.script([plan('codex', 'Check it.', model='gpt-5.6-luna', effort='high')], goals=[True])
        job, row = self.run_work('오늘 문 열었는지 확인해줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual((self.engine.turns[0]['model'], self.engine.turns[0]['effort']), ('gpt-5.6-luna', 'high'))
        self.assertIn('gpt-5.6-luna (', self.asked_plans[0][0].facts['workers'])
        self.assertIn('effort: low/medium/high', self.asked_plans[0][0].facts['workers'])
        [(_s, planned)] = self.events(job, 'planned')
        self.assertEqual(planned['effort'], 'high')
        self.assertIn('Codex · gpt-5.6-luna · high', planned['text'])

    def test_different_requests_go_to_different_models_of_the_main_ai_with_their_own_briefs(self):
        """#1431: requests vary the Main AI's model, never the vendor, while the Main AI can run."""
        self.script([plan('codex', 'Find and compare the two options the owner named; cite each source.',
                          model='gpt-5.6-luna'),
                     plan('codex', 'Rewrite the owner\'s paragraph in a warmer tone, same meaning.', model='gpt-5.6-terra')],
                    goals=[True, True])
        first, row = self.run_work('이 두 가지 비교해줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.engine.turns), 1)
        turn = self.engine.turns[0]
        self.assertEqual((turn['engine'], turn['model']), ('codex', 'gpt-5.6-luna'))
        self.assertIn('# Orchestration notes', turn['prompt'])
        self.assertIn('Find and compare the two options', turn['prompt'])
        self.assertNotIn('Done when:', turn['prompt'], '#820: a plan writes no completion criteria')
        self.assertIn('# Current request\n이 두 가지 비교해줘', turn['prompt'], 'the owner\'s words stay the request')

        second, row = self.run_work('이 문단 다정하게 다시 써줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.engine.turns), 2)
        turn = self.engine.turns[1]
        self.assertEqual((turn['engine'], turn['model']), ('codex', 'gpt-5.6-terra'))
        self.assertIn('Rewrite the owner\'s paragraph in a warmer tone', turn['prompt'])
        self.assertEqual(self.transport.bodies, [], 'the connected API route is not chosen over the Main AI')
        requests = [context.facts['owner_request'] for context, _q, _s in self.asked_plans]
        self.assertEqual(requests, ['이 두 가지 비교해줘', '이 문단 다정하게 다시 써줘'])
        self.assertEqual(set(self.asked_plans[0][2]['properties']['worker']['enum']), {'codex'})
        # Evidence: worker, model, brief digest and the one-line reason, never the brief text.
        [(status, planned)] = self.events(first, 'planned')
        self.assertEqual((planned['worker'], planned['model'], planned['reason']), ('codex', 'gpt-5.6-luna', 'fits'))
        self.assertRegex(planned['brief_digest'], r'^[0-9a-f]{16}$')
        self.assertNotIn('Find and compare', json.dumps(planned))
        self.assertIn('Codex · gpt-5.6-luna', planned['text'])
        [(_s, evaluated)] = self.events(first, 'evaluated')
        self.assertEqual((evaluated['outcome'], evaluated['next'], evaluated['stop']), ('reached', 'stop', 'reached'))
        [(_s, planned)] = self.events(second, 'planned')
        # #804, #820: every section is always given; a plan selects none.
        self.assertEqual((planned['worker'], planned['model'], planned['sections']),
                         ('codex', 'gpt-5.6-terra', ['current_context', 'history', 'prepared', 'profile']))

    def test_a_plan_never_drops_the_conversation_the_worker_receives(self):
        """#820: the conversation always reaches the worker; the plan's notes only add to it."""
        self.store.put('model', self.store.config('model', {}))
        self.store.enqueue('앞선 질문', 'orch-history')
        self.engine.answers = ['first']
        self.service.use_decision_engine(UnavailableDecisionEngine())
        self.assertTrue(self.service.run_one())
        self.script([plan('codex', 'Answer from general knowledge.')], goals=[True])
        self.run_work('다음 질문')
        context = self.engine.turns[-1]['context']
        self.assertEqual([m['content'] for m in context['conversation']], ['앞선 질문', 'first'])
        self.assertEqual(context['request'], '다음 질문')
        self.assertTrue(context['brief'].startswith('Answer from general knowledge.\nAllowance left in this Work: '))


class Redelegation(Harness):
    def test_a_shortfall_is_redelegated_with_an_adjusted_brief_to_another_model(self):
        """#1431: the re-plan changes the Main AI's model, not the vendor."""
        self.engine.answers = ['cli answer', 'better answer']
        self.script([plan('codex', 'Look it up.', model='gpt-5.6-luna'),
                     plan('codex', 'Explain it step by step with the definition first.', model='gpt-5.6-terra')],
                    goals=[False, True])
        job, row = self.run_work('이것 좀 알려줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['response'], 'better answer', 'the owner gets the attempt that reached the goal')
        self.assertEqual([(turn['engine'], turn['model']) for turn in self.engine.turns],
                         [('codex', 'gpt-5.6-luna'), ('codex', 'gpt-5.6-terra')])
        self.assertEqual(self.transport.bodies, [])
        self.assertIn('Any evaluator critique in these notes is advice for review', self.engine.turns[1]['prompt'])
        # The re-plan saw the first attempt and its evaluation.
        attempts = self.asked_plans[1][0].facts['previous_attempts']
        self.assertIn('attempt 1: worker=codex', attempts)
        self.assertIn('evaluation=not_reached', attempts)
        self.assertIn('cli answer', attempts)
        self.assertEqual(set(self.asked_plans[1][2]['properties']['worker']['enum']), {'codex'})
        rows = [(status, detail.get('attempt'), detail.get('worker'), detail.get('outcome'), detail.get('next'))
                for status, detail in self.events(job)]
        self.assertEqual(rows, [('planned', 1, 'codex', None, None), ('evaluated', 1, 'codex', 'not_reached', 'redelegate'),
                                ('planned', 2, 'codex', None, None), ('evaluated', 2, 'codex', 'reached', 'stop')])
        digests = [detail['brief_digest'] for status, detail in self.events(job, 'planned')]
        self.assertNotEqual(digests[0], digests[1])

    def unmade(self, *answers):
        """The unmade-check judgment answers in order with the reply's own words that name the check, '' for none."""
        asked, given = [], list(answers)

        def ask(owner_message, reply, **facts):
            asked.append((owner_message, reply, facts))
            named = given.pop(0) if given else ''
            return Judgment('yes', named) if named else Judgment('no')
        patcher = mock.patch.object(self.service.decision_judge, 'unmade_check', ask)
        patcher.start()
        self.addCleanup(patcher.stop)
        return asked

    def test_a_reply_that_only_names_the_check_is_sent_back_once_to_make_it(self):
        """#2338: judged as serving the owner, yet it leaves their question to a check the assistant could make."""
        self.engine.answers = ['Both ways should be compared; not done yet.', 'Compared: the first way was better.']
        self.script([plan('codex', 'Answer it.', model='gpt-5.6-luna'), plan('codex', 'Compare them.', model='gpt-5.6-terra')],
                    goals=[True, True])
        asked = self.unmade('Both ways should be compared', 'never asked again')
        job, row = self.run_work('Is this way right?')
        self.assertEqual((row['status'], row['response']), ('succeeded', 'Compared: the first way was better.'))
        self.assertEqual(len(asked), 1, 'one reply is sent back, once')
        self.assertEqual(asked[0][1], 'Both ways should be compared; not done yet.')
        told = self.asked_plans[1][0].facts['previous_attempts']
        self.assertIn(msg('orchestration.unmade_check', check='Both ways should be compared')[:200], told)
        self.assertEqual([detail['outcome'] for _s, detail in self.events(job, 'evaluated')], ['not_reached', 'reached'])

    def test_the_good_reply_stands_when_no_attempt_can_make_the_check(self):
        """#2338: asking for the check never costs the owner the reply they would have had."""
        self.engine.answers = ['Both ways should be compared.']
        self.script([plan('codex', 'Answer it.', model='gpt-5.6-luna')], goals=[True])
        self.unmade('Both ways should be compared')
        job, row = self.run_work('Is this way right?')
        self.assertEqual((row['status'], row['response'], len(self.engine.turns)),
                         ('succeeded', 'Both ways should be compared.', 1))
        self.assertEqual([detail['outcome'] for _s, detail in self.events(job, 'evaluated')], ['reached'])

    def test_the_good_reply_is_delivered_when_the_attempt_to_make_the_check_fails(self):
        self.engine.answers = ['Both ways should be compared.']
        self.script([plan('codex', 'Answer it.', model='gpt-5.6-luna'), plan('codex', 'Compare them.', model='gpt-5.6-terra')],
                    goals=[True])

        def ask(owner_message, reply, **facts):
            self.engine.fail = [ExecutionError('usage limit', failure_class='usage-limit', meta=NO_TOOL_CALLS) for _ in range(3)]
            return Judgment('yes', 'Both ways should be compared')
        with mock.patch.object(self.service.decision_judge, 'unmade_check', ask):
            job, row = self.run_work('Is this way right?')
        self.assertEqual((row['status'], row['response'], row['error']), ('succeeded', 'Both ways should be compared.', None))
        self.assertEqual([detail['outcome'] for _s, detail in self.events(job, 'evaluated')][:2], ['not_reached', 'worker_failed'])

    def test_a_later_attempt_is_asked_too_until_one_was_sent_back(self):
        self.engine.answers = ['Wrong thing.', 'Both ways should be compared.', 'Compared: the first way was better.']
        self.script([plan('codex', 'Answer it.', model='gpt-5.6-luna'), plan('codex', 'Answer that.', model='gpt-5.6-terra'),
                     plan('codex', 'Compare them.', model='gpt-5.6-luna')], goals=[False, True, True])
        asked = self.unmade('Both ways should be compared', 'never asked again')
        _job, row = self.run_work('Is this way right?')
        self.assertEqual((row['response'], [reply for _m, reply, _f in asked]),
                         ('Compared: the first way was better.', ['Both ways should be compared.']))

    def test_a_plain_lookup_is_not_asked(self):
        self.service.decision_routes.bundled_efforts = lambda engine: (
            {'gpt-5.6-luna': ['low', 'medium', 'high']} if engine == 'codex' else {})
        self.engine.answers = ['Open until nine.']
        self.script([plan('codex', 'Look it up.', model='gpt-5.6-luna', effort='low')], goals=[True])
        asked = self.unmade('never asked')
        self.assertEqual((self.run_work('Is it open?')[1]['status'], asked), ('succeeded', []))

    def test_a_reply_that_made_its_check_is_delivered_as_it_is(self):
        self.engine.answers = ['Compared: the first way was better.']
        self.script([plan('codex', 'Answer it.', model='gpt-5.6-luna')], goals=[True])
        self.unmade('')
        _job, row = self.run_work('Is this way right?')
        self.assertEqual((row['status'], row['response'], len(self.engine.turns)),
                         ('succeeded', 'Compared: the first way was better.', 1))

    def test_at_most_max_redelegations(self):
        # #729: each re-plan must change the worker, model or tools.
        self.script([plan('codex', f'Try path {n}.', model=model)
                     for n, model in enumerate(('', 'gpt-5.6-luna', 'gpt-5.6-terra', 'haiku', 'sonnet'))],
                    goals=[False] * 5)
        job, row = self.run_work('끝까지 해줘')
        self.assertEqual(len(self.engine.turns), 1 + MAX_REDELEGATIONS)
        self.assertEqual(len(self.asked_plans), 1 + MAX_REDELEGATIONS)
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['attempt'], last['next'], last['stop']), (1 + MAX_REDELEGATIONS, 'stop', 'limit'))
        self.assertEqual(row['response'], 'cli answer')
        # Review P1: judged short and not re-delegated is never stored as succeeded;
        # no tool result was observed, so it failed.
        self.assertEqual(row['status'], 'failed')
        self.assertIn(GOAL_NOT_SHOWN, row['owner_cause'])

    def test_the_default_turns_reach_the_redelegation_limit_after_the_opening_judgments(self):
        # #601: a live Work spends a few judgments (capability need, follow-up, self-review)
        # before its first plan; the default turns still leave room for every attempt.
        opened, work_budget = set(), self.service.work_budget

        def budget(job_id):
            spent = work_budget(job_id)
            if job_id not in opened:
                opened.add(job_id)
                for _ in range(3):
                    spent.spend_turn()
            return spent
        self.service.work_budget = budget
        self.script([plan('codex', f'Try path {n}.', model=model)
                     for n, model in enumerate(('', 'gpt-5.6-luna', 'gpt-5.6-terra', 'haiku'))], goals=[False] * 4)
        job, _row = self.run_work('끝까지 해줘')
        self.assertEqual(len(self.engine.turns), 1 + MAX_REDELEGATIONS)
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['attempt'], last['stop']), (1 + MAX_REDELEGATIONS, 'limit'))

    def test_a_cli_attempt_judged_short_with_an_observation_is_partial(self):
        def search(tools):
            tools.capabilities.record('web_search', 'succeeded',
                                      json.dumps({'host_action': 'web_search', 'evidence': {'sources': ['https://a.test']}}))
        self.engine.before = search
        self.script([plan('codex', 'Look it up.')], goals=[False])
        job, row = self.run_work('찾아줘')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['stop'], 'replan_failed')
        self.assertEqual(row['status'], 'partial')
        self.assertIn(GOAL_NOT_SHOWN, row['owner_cause'])

    def test_an_unavailable_judgment_is_recorded_without_a_fixed_reply_suffix(self):
        self.script([plan('codex', 'Look it up.')], goals=[])
        job, row = self.run_work('찾아줘')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['outcome'], last['stop']), ('unjudged', 'unjudged'))
        self.assertEqual(row['status'], 'partial')
        self.assertIn(GOAL_UNJUDGED, row['owner_cause'])
        self.assertEqual(len(self.asked_goals), 1, 'the outcome judgment still runs')
        self.assertEqual(row['goal_outcome'], 'not_judged')
        self.assertIsNone(row['owner_note'])
        self.assertEqual(self.service.telegram_result_text(row['response'], row['owner_cause'], row['status'],
                                                           note=row['owner_note']), row['response'])

    def test_a_complete_reply_on_the_last_turns_is_still_judged(self):
        # #1445 rehearsal: the right answer on the Work's last turns was left unjudged and the Work
        # ended partial.  With time left, the judgment's held turn decides it (it cannot re-delegate).
        self.service.work_budget = lambda job_id: WorkBudget(turns=3)
        self.script([plan('codex', 'Look it up.')], goals=[True])
        job, row = self.run_work('찾아줘')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual(last['outcome'], 'reached')
        self.assertEqual(row['status'], 'succeeded')

    def test_no_redelegation_when_the_work_budget_is_nearly_spent(self):
        clock = [0.0]
        self.service.work_budget = lambda job_id: WorkBudget(clock=lambda: clock[0], seconds=600)
        self.engine.before = lambda tools: clock.__setitem__(0, clock[0] + 590)
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Other path.')], goals=[False])
        job, _row = self.run_work('시간 걸리는 일')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertEqual(self.transport.bodies, [])
        # Review P2-3: the deadline is checked before each call, so neither the
        # goal judgment nor a re-plan is asked once the time is short.
        self.assertEqual(self.goals, [False], 'no goal_reached call')
        self.assertEqual(len(self.asked_plans), 1, 'no plan call')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['outcome'], last['stop']), ('not_judged', 'budget'))

    def test_no_attempt_starts_that_the_time_left_cannot_carry(self):
        """#671: each attempt took 250 s of a 600 s Work.  After the second, 100 s are left: a third
        attempt would be killed at the deadline, so the second reply is judged once as final and
        delivered under the shortfall header instead of being lost with the third."""
        clock = [0.0]
        self.service.work_budget = lambda job_id: WorkBudget(clock=lambda: clock[0], seconds=600)

        def slow_search(tools):
            clock[0] += 250
            tools.capabilities.record('web_search', 'succeeded',
                                      json.dumps({'host_action': 'web_search', 'evidence': {'sources': ['https://a.test']}}))
        self.engine.before = slow_search
        self.engine.answers = ['first report', 'second report', 'third report']
        self.script([plan('codex', 'Look it up.', model='gpt-5.6-luna'),
                     plan('codex', 'Check the filings too.', model='gpt-5.6-terra'),
                     plan('codex', 'Once more.', model='haiku')],
                    goals=[False, False, True])
        job, row = self.run_work('시간 걸리는 일')
        self.assertEqual(len(self.engine.turns), 2, 'no third attempt')
        self.assertEqual(len(self.asked_plans), 2, 'no re-plan after the second attempt')
        self.assertEqual(self.goals, [True], 'the second reply was judged once, as final')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['attempt'], last['outcome'], last['stop'], last.get('code')),
                         (2, 'not_reached', 'budget', 'deadline_exceeded'))
        self.assertEqual((row['status'], row['response']), ('partial', 'second report'))
        self.assertIn(GOAL_NOT_SHOWN, row['owner_cause'])

    def test_an_attempt_starts_while_the_time_left_carries_one(self):
        """#671: the same Work with 900 s re-delegates after 500 s, when 400 s still cover a 250 s attempt."""
        clock = [0.0]
        self.service.work_budget = lambda job_id: WorkBudget(clock=lambda: clock[0], seconds=900)
        self.engine.before = lambda tools: clock.__setitem__(0, clock[0] + 250)
        self.engine.answers = ['first report', 'second report', 'third report']
        self.script([plan('codex', 'Look it up.', model='gpt-5.6-luna'),
                     plan('codex', 'Check the filings too.', model='gpt-5.6-terra'),
                     plan('codex', 'Once more.', model='haiku')],
                    goals=[False, False, True])
        job, row = self.run_work('시간 걸리는 일')
        self.assertEqual(len(self.engine.turns), 3)
        self.assertEqual((row['status'], row['response']), ('succeeded', 'third report'))

    def test_a_preparation_run_is_judged_as_this_run_not_as_the_schedule(self):
        """#671: the plan and the outcome judgment of a preparation's Work read the run fact with its
        brief, so one run is not asked to prove the schedule or the delivery Still itself keeps."""
        from personal_agent import preparations as prep
        goal = '매시간 시세를 확인해 Telegram으로 보고한다'
        scheduled = {'id': 'w1', 'message': goal, 'request_key': prep.request_key('p1', 1_800_000_000)}
        ordinary = {'id': 'w2', 'message': goal, 'request_key': 'web-1'}
        row = self.service.preparations.create(kind='prepare', goal=goal, due_at=1_800_000_000,
            timezone='Asia/Seoul', recurrence=None, channel='telegram', created_from='settings',
            state=prep.STATE_SCHEDULED)
        scheduled['request_key'] = prep.request_key(row['id'], row['due_at'])
        with self.store.db() as db:
            db.execute('UPDATE preparations SET run_count=1 WHERE id=?', (row['id'],))
        fact = self.service.preparation_run_fact(scheduled)
        self.assertIn('1번째 실행', fact)
        self.assertIn('이번이 마지막 실행', fact)
        for job, carries in ((scheduled, True), (ordinary, False)):
            orchestration = self.service.work_orchestration(job, goal, [], {}, WorkBudget())
            self.assertTrue(orchestration.request.startswith(goal))
            self.assertEqual(fact in orchestration.request, carries)

    def test_the_deadline_is_checked_again_before_the_replan(self):
        clock = [0.0]
        self.service.work_budget = lambda job_id: WorkBudget(clock=lambda: clock[0], seconds=600)
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Other path.')])

        def judge(context, proposition):
            # The goal judgment itself uses up the Work's remaining time.
            clock[0] += 590
            return BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence())
        self.service.decision_engine._judge = judge
        job, _row = self.run_work('시간 걸리는 일')
        self.assertEqual(len(self.asked_plans), 1, 'the re-plan call was not made')
        self.assertEqual(self.transport.bodies, [])
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['outcome'], last['stop']), ('not_reached', 'budget'))

    def test_a_later_attempt_keeps_this_works_private_reads_in_its_record(self):
        """Review P2-1 / #826: attempt 1 read notes; attempt 2 keeps the CLI's own web search and the
        private reads together (owner decision), and the local envelope is retained."""
        def read_notes(tools):
            if len(self.engine.turns) == 1:
                tools.capabilities.record('list_notes', 'succeeded',
                                          json.dumps({'host_action': 'list_notes', 'evidence': {'count': 1}}))
        self.engine.before = read_notes
        self.script([plan('codex', 'Read the saved notes.'), plan('codex', 'Answer from them.', model='gpt-5.6-luna')],
                    goals=[False, True])
        job, row = self.run_work('메모 확인해줘')
        self.assertEqual(len(self.engine.turns), 2)
        first, second = self.engine.turns
        self.assertTrue(second['native_search'])
        self.assertIn('list_notes', second['offered'])
        record = self.store.turn_provenance(job)
        self.assertIn('personal-space', record['egress_taint'])
        self.assertEqual(row['status'], 'succeeded')

    def test_no_redelegation_after_an_attempt_that_ran_an_effect(self):
        def effect(tools):
            tools.capabilities.record('save_note', 'succeeded', json.dumps({'host_action': 'save_note', 'evidence': {}}))
        self.engine.before = effect
        self.script([plan('codex', 'Save it.'), plan('openai', 'Save it again.')], goals=[False])
        job, _row = self.run_work('이거 처리해줘')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertEqual(len(self.asked_plans), 1, 'no re-plan after an effect')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['stop'], 'effect')
        self.assertEqual(self.goals, [], 'a known effect blocks replay, not outcome judgment')

    def test_a_failed_worker_is_redelegated(self):
        self.engine.fail = [ExecutionError('usage limit', failure_class='usage-limit', meta=NO_TOOL_CALLS)]
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
        job, row = self.run_work('알려줘')
        self.assertEqual(row['status'], 'succeeded')
        # #1426: the usage limit rests Codex, so the owner is told which AI did the Work.
        self.assertEqual(row['response'], msg('work_executor.usage_cooldown_other_ai', main='Codex', worker='OpenAI')
                         + '\n\napi answer')
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next']), ('worker_failed', 'redelegate'))

    def test_a_failed_worker_without_a_new_plan_fails_as_before(self):
        self.engine.fail = [ExecutionError('usage limit', failure_class='usage-limit', meta=NO_TOOL_CALLS)]
        self.script([plan('codex', 'Look it up.')])
        job, row = self.run_work('알려줘')
        self.assertEqual(row['status'], 'failed')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['stop'], 'replan_failed')


class UsageLimitCooldown(Harness):
    """#1426: a subscription that hit its usage limit rests until its reset, across Works."""

    LIMITED = "You've hit your usage limit. Try again in 2 hours."

    def limit(self, phrase='in 2 hours'):
        return ExecutionError(self.LIMITED, failure_class='usage-limit',
                              meta={**NO_TOOL_CALLS, **({'limit_reset': phrase} if phrase else {})})

    def offered(self, plan_index):
        return set(self.asked_plans[plan_index][2]['properties']['worker']['enum'])

    def openai_name(self):
        from personal_agent.orchestrator import worker_catalogue
        return worker_catalogue(self.service).worker('openai')['name']

    def test_the_next_work_goes_to_another_ai_until_the_reset_then_the_main_ai_again(self):
        from personal_agent.orchestrator import USAGE_COOLDOWNS_KEY, usage_cooldowns, worker_catalogue
        judgment_route = self.service.decision_routes.active()
        self.engine.fail = [self.limit()]
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
        before = time.time()
        self.run_work('하나')
        until = usage_cooldowns(self.store)['codex']
        self.assertAlmostEqual(until, before + 7200, delta=60)
        codex = worker_catalogue(self.service).worker('codex')
        self.assertEqual((codex['available'], codex['reason']), (False, 'usage_limit'))
        # The next Work is not tried on Codex first: its plan is offered only the other AI.
        turns = len(self.engine.turns)
        self.script([plan('openai', 'Answer directly.')])
        job, row = self.run_work('둘')
        self.assertEqual(self.offered(-1), {'openai'})
        self.assertEqual(len(self.engine.turns), turns, 'Codex was not run while it rests')
        self.assertEqual(row['status'], 'succeeded')
        when = self.service._owner_local_time(until)
        self.assertTrue(when)
        self.assertEqual(row['response'], msg('work_executor.usage_cooldown_other_ai_until', main='Codex',
                                               worker=self.openai_name(), until=when) + '\n\napi answer')
        self.assertNotIn('말씀해 주세요', row['response'])
        # The reset time passed (the stored clock moves past it): the Main AI again, with no notice.
        rows = self.store.config(USAGE_COOLDOWNS_KEY, {})
        self.store.put(USAGE_COOLDOWNS_KEY, {'codex': {**rows['codex'], 'until': time.time() - 1}})
        self.assertEqual(usage_cooldowns(self.store), {})
        self.script([plan('codex', 'Look it up.')], goals=[True])
        job, row = self.run_work('셋')
        self.assertEqual(self.offered(-1), {'codex'})
        self.assertEqual(self.engine.turns[-1]['engine'], 'codex')
        self.assertEqual(row['response'], 'cli answer')
        # The Judgment AI's route is not the worker catalogue's: the cooldown never moved it.
        self.assertEqual(self.service.decision_routes.active(), judgment_route)

    def test_a_plan_fallback_skips_the_resting_main_ai(self):
        """Live 2026-12-10: the Judgment AI could not plan, and the fallback ran the Main AI whose
        subscription was resting, so every Work failed with "tell me to switch".  The fallback now
        takes the same other AI a plan would have been offered, and says which AI did the Work."""
        from personal_agent.orchestrator import remember_usage_limit
        remember_usage_limit(self.store, 'codex', '')
        job, row = self.run_work('알려줘')
        [(status, detail)] = [event for event in self.events(job) if event[0] == 'fallback']
        self.assertEqual((detail['code'], detail['worker']), ('judgment_unavailable', 'openai'))
        self.assertNotIn('codex', [turn.get('engine') for turn in self.engine.turns])
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['response'], msg('work_executor.usage_cooldown_other_ai', main='Codex',
                                               worker=self.openai_name()) + '\n\napi answer')
        self.assertNotIn('말씀해 주세요', row['response'])

    def test_a_plan_fallback_keeps_the_main_ai_when_it_can_run(self):
        job, row = self.run_work('알려줘')
        [(status, detail)] = [event for event in self.events(job) if event[0] == 'fallback']
        self.assertEqual(detail['worker'], 'codex')
        self.assertEqual([turn['engine'] for turn in self.engine.turns], ['codex'])
        self.assertNotIn('작업은', row['response'] or '')

    def test_a_cooldown_ends_at_its_time_on_the_fake_clock(self):
        from personal_agent.orchestrator import remember_usage_limit, usage_cooldowns
        from zoneinfo import ZoneInfo
        now = Clock.START
        until = remember_usage_limit(self.store, 'codex', 'in 2 hours', now=now, tz=ZoneInfo('Asia/Seoul'))
        self.assertEqual(until, now + 7200)
        self.assertEqual(usage_cooldowns(self.store, now=now + 7199), {'codex': now + 7200})
        self.assertEqual(usage_cooldowns(self.store, now=now + 7200), {})

    def test_with_no_reset_phrase_the_next_successful_run_ends_it(self):
        from personal_agent.orchestrator import (USAGE_COOLDOWN_UNKNOWN_SECONDS, remember_usage_limit, usage_cooldowns,
                                                 worker_catalogue)
        self.engine.fail = [self.limit(phrase='')]
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
        _job, row = self.run_work('하나')
        self.assertEqual(usage_cooldowns(self.store), {'codex': None})
        self.assertEqual(row['response'], msg('work_executor.usage_cooldown_other_ai', main='Codex',
                                               worker=self.openai_name()) + '\n\napi answer')
        # A run of Codex that answered (here with no other AI to offer) ends the cooldown.
        with mock.patch('personal_agent.orchestrator.usage_cooldowns', return_value={}):
            self.script([plan('codex', 'Look it up.')], goals=[True])
            self.run_work('둘')
        self.assertEqual(self.engine.turns[-1]['engine'], 'codex')
        self.assertEqual(usage_cooldowns(self.store), {})
        self.assertTrue(worker_catalogue(self.service).worker('codex')['available'])
        # Unread, it still ends by itself so a worker never run again is retried at last.
        remember_usage_limit(self.store, 'codex', '', now=Clock.START)
        self.assertEqual(usage_cooldowns(self.store, now=Clock.START + USAGE_COOLDOWN_UNKNOWN_SECONDS), {})

    def test_a_passing_settings_check_ends_it(self):
        from personal_agent.orchestrator import remember_usage_limit, usage_cooldowns
        remember_usage_limit(self.store, 'codex', '')
        self.service.main_ai.check()
        self.assertEqual(usage_cooldowns(self.store), {})

    def test_with_no_other_ai_connected_the_message_is_todays(self):
        from personal_agent.orchestrator import remember_usage_limit, worker_catalogue
        original = self.service.main_ai.status

        def only_codex():
            data = original()
            return {**data, 'routes': [row for row in data['routes'] if row['id'] == 'codex']}
        with mock.patch.object(self.service.main_ai, 'status', side_effect=only_codex):
            remember_usage_limit(self.store, 'codex', 'in 2 hours')
            # Nothing else could take the Work, so the resting Main AI is still offered and planned.
            self.assertEqual([worker['id'] for worker in worker_catalogue(self.service).available()], ['codex'])
            self.engine.fail = [ExecutionError(bounded_execution.usage_limit_hint('codex', self.LIMITED),
                                               failure_class='usage-limit', meta=NO_TOOL_CALLS)]
            self.script([plan('codex', 'Look it up.')])
            job, row = self.run_work('하나')
        self.assertEqual(self.offered(-1), {'codex'})
        self.assertEqual(self.events(job)[0][0], 'planned', 'a plan, not the judgment-unavailable fallback')
        self.assertEqual(row['status'], 'failed')
        # Today's message: the usage limit named on the failed Work, no "another AI did it" line.
        self.assertIn('Codex 구독의 사용량 한도에 도달했습니다', row['owner_cause'])
        self.assertEqual([turn['engine'] for turn in self.engine.turns], ['codex'])
        self.assertNotIn('작업은', row['response'] or '')


class Fallback(Harness):
    def assert_default_raw_run(self, job, code):
        [turn] = self.engine.turns
        self.assertEqual((turn['engine'], turn['model']), ('codex', None))
        self.assertNotIn('# Brief for this attempt', turn['prompt'])
        [(status, detail)] = self.events(job)
        self.assertEqual((status, detail['code'], detail['worker']), ('fallback', code, 'codex'))
        self.assertEqual(detail['text'], FALLBACK_TEXT[code])

    def test_unavailable_judgment_ai_runs_the_default_with_the_raw_request(self):
        job, row = self.run_work('알려줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assert_default_raw_run(job, 'judgment_unavailable')
        self.assertNotIn(NOTICE_ONCE, row['response'], 'nothing changed: orchestration never worked here')

    def test_an_unavailable_plan_records_why_on_the_row_and_in_the_log(self):
        # #1502 (live 2026-12-04): every owner-typed Work fell back for six hours and neither the
        # fallback row nor the log said why.  The route's fixed failure label is now on both.
        self.service.use_decision_engine(UnavailableDecisionEngine('follow-check-failed:strict-profile-unqualified'))
        with self.assertLogs('personal_agent.orchestrator', 'WARNING') as logs:
            job, _row = self.run_work('알려줘')
        self.assert_default_raw_run(job, 'judgment_unavailable')
        [(_status, detail)] = self.events(job)
        self.assertEqual(detail['cause'], 'follow-check-failed:strict-profile-unqualified')
        self.assertTrue(any('code=judgment_unavailable' in line
                            and 'cause=follow-check-failed:strict-profile-unqualified' in line
                            for line in logs.output), logs.output)

    def test_an_engine_without_a_route_names_not_configured(self):
        job, _row = self.run_work('알려줘')
        [(_status, detail)] = self.events(job)
        self.assertEqual(detail['cause'], 'not-configured')

    def test_an_adapter_failure_label_reaches_the_fallback_row(self):
        from personal_agent.decision import DecisionConfidence
        self.script([StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(failure='usage-limit'))])
        job, _row = self.run_work('알려줘')
        [(_status, detail)] = self.events(job)
        self.assertEqual((detail['code'], detail['cause']), ('judgment_unavailable', 'usage-limit'))

    def test_a_raising_engine_records_the_exception_class_only(self):
        secret = 'sk-fixture-should-not-leak-1502'

        def structured(context, question, schema):
            if context.purpose != PURPOSE:
                return None
            raise RuntimeError(f'provider said {secret}')
        self.service.use_decision_engine(FixtureDecisionEngine(structured=structured))
        with self.assertLogs('personal_agent.orchestrator', 'WARNING') as logs:
            job, _row = self.run_work('알려줘')
        [(_status, detail)] = self.events(job)
        self.assertEqual((detail['code'], detail['cause']), ('judgment_unavailable', 'exception:RuntimeError'))
        self.assertNotIn(secret, json.dumps(detail))
        self.assertNotIn(secret, '\n'.join(logs.output))

    def test_an_invalid_plan_runs_the_default_with_the_raw_request(self):
        # #1495: an unlisted model is no longer an invalid plan (it runs the worker's default).
        for bad, what in ((plan('not-a-worker', 'x'), 'worker'),):
            with self.subTest(what=what):
                self.engine.turns.clear()
                self.script([bad])
                job, row = self.run_work('알려줘', key=f'bad-{what}')
                self.assert_default_raw_run(job, 'plan_invalid')
                self.assertEqual(self.events(job)[0][1]['invalid'], what)

    def test_a_malformed_or_unconfident_plan_falls_back(self):
        for answer, code in ((StructuredDecision(OUTCOME_MALFORMED), 'plan_malformed'),
                             (decided(plan('codex', 'x'), probability=0.2), 'plan_unconfident')):
            with self.subTest(code=code):
                self.engine.turns.clear()
                self.script([answer])
                job, _row = self.run_work('알려줘', key=f'weak-{code}')
                self.assert_default_raw_run(job, code)

    def test_the_owner_is_told_once_when_working_orchestration_falls_back(self):
        self.script([plan('codex', 'Look it up.')], goals=[True])
        _job, row = self.run_work('하나')
        self.assertNotIn(NOTICE_ONCE, row['response'])
        self.service.use_decision_engine(UnavailableDecisionEngine())
        _job, row = self.run_work('둘')
        self.assertTrue(row['response'].endswith(NOTICE_ONCE))
        _job, row = self.run_work('셋')
        self.assertNotIn(NOTICE_ONCE, row['response'], 'said once, not on every turn')

    def test_a_running_judgment_check_is_a_state_not_an_unavailable_notice(self):
        # #1227: right after a Main AI switch the Judgment AI is being checked (#685).
        self.script([plan('codex', 'Look it up.')], goals=[True])
        _job, row = self.run_work('하나')
        self.service.use_decision_engine(UnavailableDecisionEngine())
        self.engine.turns.clear()
        with mock.patch.object(self.service.decision_routes, 'qualifying', return_value=True):
            job, row = self.run_work('둘')
        self.assert_default_raw_run(job, 'judgment_qualifying')
        self.assertNotIn(NOTICE_ONCE, row['response'])
        # The working state is kept: a real outage afterwards is still told once.
        self.engine.turns.clear()
        _job, row = self.run_work('셋')
        self.assertTrue(row['response'].endswith(NOTICE_ONCE))


class PrivateReadsWithSearch(Harness):
    """EGRESS-OPEN-01 (#826): private reads and the CLI's own web search run in the same attempt."""

    def test_private_reads_and_the_clis_own_search_are_offered_together(self):
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work('메모에서 찾아서 웹에서도 확인해줘')
        [turn] = self.engine.turns
        self.assertTrue(turn['native_search'])
        for name in ('list_notes', 'list_memory', 'calendar_query', 'find_files', 'read_file', 'list_roots', 'save_memory'):
            self.assertIn(name, turn['offered'])
        self.assertFalse(set(turn['offered']) & set(SEARCH_TOOLS), 'the CLI\'s own search replaces the bridge search')

    def test_the_claude_allowlist_pre_approves_private_reads_beside_websearch(self):
        adapter = BoundedExecutionAdapter(finder=lambda name: '/runtime/' + name, runner=lambda *a, **k: None,
                                          runtime_root=self.tmp / 'turns')
        config = self.tmp / 'mcp.json'
        config.write_text(json.dumps({'mcpServers': {'agentos': {'args': []}}}))
        argv = adapter.command('claude-code', '/runtime/claude', 'p', config, native_search=True)
        allowed = argv[-1].split(',')
        self.assertIn('WebSearch', allowed)
        # #798: the calendar read too, so a native-search turn can reach the connection hand-off.
        for name in ('list_notes', 'list_memory', 'find_files', 'read_file', 'calendar_query'):
            self.assertIn('mcp__agentos__' + name, allowed)
        self.assertNotIn('mcp__agentos__web_search', allowed)
        self.assertEqual(turn_actions(BOUNDED_PROFILE, native_search=True),
                         tuple(name for name in turn_actions(BOUNDED_PROFILE) if name not in SEARCH_TOOLS))

    def test_the_bridge_process_serves_private_reads_on_a_native_search_turn(self):
        job = self.store.enqueue('메모', 'bridge-native')
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job,))
        requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]
        out = io.StringIO()
        with mock.patch.object(sys, 'stdin', io.StringIO(''.join(json.dumps(r) + '\n' for r in requests))), \
                mock.patch.object(sys, 'stdout', out):
            mcp_bridge.serve(str(self.store.root), job, native_search=True)
        replies = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]
        names = [tool['name'] for tool in replies[1]['result']['tools']]
        for name in ('list_notes', 'find_files', 'read_file', 'list_roots', 'public_page_read'):
            self.assertIn(name, names)
        self.assertNotIn('web_search', names)


class ToolsAndReplan(Harness):
    """ORCH-02 (#729): full toolset by default, learning from failed attempts, the bridge timeout."""

    def test_the_worker_always_keeps_its_full_toolset(self):
        """#826: the plan has no tool subset (its one reason, keeping private reads and search apart, is gone)."""
        self.assertIn('The worker keeps its full offered toolset', QUESTION)
        self.script([plan('codex', 'Answer.')], goals=[True])
        job, _row = self.run_work('알려줘')
        [turn] = self.engine.turns
        self.assertIn('weather', turn['offered'], 'the full offered toolset, not a subset')
        context, _question, schema = self.asked_plans[0]
        self.assertEqual(set(schema['required']), {'worker', 'model', 'effort', 'brief', 'reason', 'account_change',
                                                   'owner_situation', 'technical_work', 'needs_doing', 'reply',
                                                   'recall_query',
                                                   'acknowledgement'})
        descriptions = context.facts['tool_descriptions']
        self.assertIn('- public_page_read: ', descriptions)
        self.assertIn('- list_notes: ', descriptions)
        self.assertTrue(all(len(line) < 260 for line in descriptions.splitlines()), 'one line per tool')
        self.assertNotIn('tools', self.events(job, 'planned')[0][1])

    def test_a_replan_never_repeats_a_failed_combination_and_sees_the_incomplete_call(self):
        def hang(tools):
            # The bridge recorded the call as running; the CLI closed the connection before a result.
            tools.capabilities.record('web_search', 'running', json.dumps(
                {'scope': 'subscription-mcp-bridge', 'host_action': 'web_search'}))
        self.engine.before = hang
        first = plan('codex', 'Research it.')
        self.script([first, dict(first)], goals=[False])
        job, row = self.run_work('조사해줘')
        self.assertEqual(len(self.engine.turns), 1, 'the identical combination was not run again')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['stop'], last['invalid']), ('replan_failed', 'repeat'))
        replan = self.asked_plans[1][0].facts['previous_attempts']
        self.assertIn('tools called: web_search', replan)
        self.assertIn('never completed (tool_incomplete): web_search', replan)
        self.assertIn('did not show the goal met', replan)
        with self.store.db() as db:
            failed = [json.loads(r['detail']) for r in db.execute(
                "SELECT detail FROM tool_events WHERE job_id=? AND tool='web_search' AND status='failed'", (job,))]
        self.assertEqual([(item['code'], item['retry'], item['effect']) for item in failed],
                         [('tool_incomplete', 'transient', 'none')])
        self.assertNotEqual(row['status'], 'succeeded')

    def test_a_changed_model_is_allowed_after_a_failure(self):
        self.script([plan('codex', 'Research it.'), plan('codex', 'Try another model.', model='gpt-5.6-luna')],
                    goals=[False, True])
        job, row = self.run_work('조사해줘')
        self.assertEqual(len(self.engine.turns), 2)
        self.assertEqual(self.engine.turns[1]['model'], 'gpt-5.6-luna')
        self.assertEqual(row['status'], 'succeeded')

    def test_an_incomplete_effect_is_recorded_as_unknown(self):
        def hang(tools):
            tools.capabilities.record('save_note', 'running', json.dumps(
                {'scope': 'subscription-mcp-bridge', 'host_action': 'save_note'}))
        self.engine.before = hang
        self.script([plan('codex', 'Save it.')], goals=[False])
        job, row = self.run_work('처리해줘')
        with self.store.db() as db:
            [detail] = [json.loads(r['detail']) for r in db.execute(
                "SELECT detail FROM tool_events WHERE job_id=? AND tool='save_note' AND status='failed'", (job,))]
        self.assertEqual((detail['code'], detail['effect']), ('tool_incomplete', 'unknown'))
        self.assertEqual(row['status'], 'unknown')

    def test_goal_reached_sees_the_model_stated_answer_when_native_search_has_no_urls(self):
        seen = []
        self.engine.meta = {**NO_TOOL_CALLS, 'native_searches': [{'id': 'n1', 'state': 'succeeded', 'queries': ['q'], 'results': []}]}
        self.engine.answers = ['about forty minutes by car']
        self.script([plan('codex', 'Answer it.'), plan('openai', 'Answer it another way.')])

        def judge(context, proposition):
            seen.append(dict(context.facts))
            return BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence())
        self.service.decision_engine._judge = judge
        self.run_work('얼마나 걸려?')
        # #820: the reply is its own fact, labelled model-stated by the proposition; the observations are tools' results.
        self.assertEqual(seen[0]['reply'], 'about forty minutes by car')
        # #1308 (live 2026-10-10): unreported results are said as unseen, never as "0 results" / nothing found.
        self.assertIn("Still cannot see its results", seen[0]['observations'])
        self.assertIn('queries: ["q"]', seen[0]['observations'])
        self.assertNotIn('result_count', seen[0]['observations'])
        self.assertIn('own web searches that reported no source URL: 1', self.asked_plans[1][0].facts['previous_attempts'])

    def test_goal_reached_sees_the_workers_reported_sources_text_and_cited_urls(self):
        """#621: the worker's own search evidence reaches the one outcome judgment, labelled by evidence class."""
        seen = []
        self.engine.meta = {**NO_TOOL_CALLS, 'cited_urls': ['https://museum.example/special'], 'native_searches': [
            {'id': 'n1', 'state': 'succeeded', 'queries': ['museum hours'], 'action': 'search',
             'results': [{'title': 'Visit', 'url': 'https://museum.example/visit'}], 'excerpt': 'Open daily 10:00-17:00.'},
            {'id': 'n2', 'state': 'succeeded', 'queries': ['special exhibition'], 'results': []}]}
        self.engine.answers = ['Open 10:00-17:00 (https://museum.example/visit); the exhibition runs until 30 November '
                               '(https://museum.example/special).']
        self.script([plan('codex', 'Answer it.')])

        def judge(context, proposition):
            seen.append(dict(context.facts))
            return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence())
        self.service.decision_engine._judge = judge
        self.run_work('박물관 몇 시까지 해?')
        observations = seen[0]['observations']
        self.assertIn('worker-reported', observations)
        self.assertIn('Visit <https://museum.example/visit>', observations)
        self.assertIn('Open daily 10:00-17:00.', observations)
        self.assertIn("Still cannot see its results", observations)
        self.assertIn('worker-cited', observations)
        self.assertIn('https://museum.example/special', observations)

    def test_the_goal_judgment_reads_an_unseen_search_as_looked_up_not_as_proof_of_an_action(self):
        """#1308: a hidden native search shows a lookup ran; action claims still need observations."""
        from personal_agent.conversation_handoff import GOAL_REACHED_PROPOSITION
        self.assertIn('own web search whose results Still could not see', GOAL_REACHED_PROPOSITION)
        self.assertIn('looked up, not invented, though unverified', GOAL_REACHED_PROPOSITION)
        self.assertIn('still needs the observations', GOAL_REACHED_PROPOSITION)
        # #621: worker-reported sources count as observed; worker-cited URLs are the worker's statement.
        self.assertIn('is worker-reported', GOAL_REACHED_PROPOSITION)
        self.assertIn('worker-cited', GOAL_REACHED_PROPOSITION)


    def test_goal_reached_reads_the_attempts_latest_page_text_and_the_next_attempt_does_not(self):
        """#1282 (live 2026-10-10): a cart answer was judged short because the judgment saw only URLs and titles."""
        seen = []

        def browse(tools):
            if len(self.engine.turns) == 1:
                bridge_step(tools.capabilities.record, 'browser_open', 'read', host='shop.example.test')
                tools.capabilities._keep_browser_page({'url': 'https://shop.example.test/cart', 'title': 'Cart',
                                                       'text': 'Cart\n  Book A   45,000 won  qty 1\nTotal items: 5'})
        self.engine.before = browse
        self.engine.answers = ['Added Book A (45,000 won); the cart holds 5 items.', 'Answered directly.']
        self.script([plan('codex', 'Add it.'), plan('openai', 'Answer directly.')])

        def judge(context, proposition):
            if context.purpose == 'goal-reached':
                seen.append(dict(context.facts))
            return BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence())
        self.service.decision_engine._judge = judge
        self.run_work('장바구니 담아줘')
        self.assertIn(PAGE_TEXT_HEADER, seen[0]['observations'])
        self.assertIn('Book A 45,000 won qty 1\nTotal items: 5', seen[0]['observations'])
        self.assertIn('- browser_open:', seen[0]['observations'], 'the step lines stay')
        self.assertTrue(all(PAGE_TEXT_HEADER not in facts['observations'] for facts in seen[1:]),
                        'an attempt\'s pages are judged with that attempt only')



class ObservationsWithPages(unittest.TestCase):
    """#1282: the CLI judgment reads page text within the same total bound as the direct route."""

    def test_no_pages_leaves_the_step_lines_unchanged(self):
        self.assertEqual(observations_with_pages(['- a', '- b'], []), '- a\n- b')

    def test_pages_come_newest_first_redacted_and_within_the_bound(self):
        calls = []

        def redact(text):
            calls.append(text)
            return text.replace('SECRET', '[redacted]')
        text = observations_with_pages(['- browser_open: {}'], [('https://s.test/cart', 'Cart', 'item SECRET\n\n  x  y'),
                                                                 ('https://s.test/', '', 'home')], redact)
        self.assertLess(text.index('Cart (https://s.test/cart)'), text.index('- https://s.test/:'))
        self.assertIn('item [redacted]\nx y', text)
        self.assertTrue(calls, 'page text passes the stored-secret redactor')
        self.assertLessEqual(len(text), OBSERVATION_CHARS)

    def test_a_long_page_and_many_steps_keep_the_floor_and_the_bound(self):
        lines = [f'- browser_click: step {n} ' + 'x' * 200 for n in range(80)]
        text = observations_with_pages(lines, [('https://s.test/cart', 'Cart', 'y' * 20000), ('https://s.test/a', 'A', 'z' * 900)])
        self.assertLessEqual(len(text), OBSERVATION_CHARS)
        # #767: the room is split fairly, so the earlier short page is kept whole beside the long
        # newest one, and page text together still keeps the floor.
        self.assertIn('z' * 900, text, 'an earlier page is not crowded out by the newest')
        self.assertGreaterEqual(text.count('y') + text.count('z'), PAGE_TEXT_FLOOR_CHARS - 200)
        self.assertIn('step 79', text, 'the latest step lines are kept, the oldest cut')
        self.assertNotIn('step 0 ', text)


class RunnableModels(Harness):
    """#735: only bundled models, and a model the account refused never comes back."""

    def test_codex_offers_only_bundled_listed_models(self):
        from personal_agent.orchestrator import worker_catalogue
        models = worker_catalogue(self.service).worker('codex')['models']
        self.assertEqual(set(models), set(BUNDLED))
        self.assertNotIn('gpt-6-luna', models, 'ranked but not bundled by the installed binary')
        self.service.decision_routes.bundled_models = lambda engine: None
        self.assertEqual(worker_catalogue(self.service).worker('codex')['models'], [],
                         'no listing: only the worker default')

    def test_a_refused_model_is_remembered_and_never_repeated(self):
        from personal_agent.orchestrator import MODEL_REFUSALS_KEY, worker_catalogue
        refusal = "The 'gpt-5.6-luna' model is not supported when using Codex with a ChatGPT account."
        self.engine.fail = [ExecutionError('Codex 엔진이 작업을 완료하지 못했습니다(종료 코드 1). 엔진 응답: ' + refusal,
                                           failure_class='request-rejected', exit_code=1, reason=refusal,
                                           meta={**NO_TOOL_CALLS, 'unsupported_model': 'gpt-5.6-luna'})]
        self.script([plan('codex', 'Answer.', model='gpt-5.6-luna'), plan('codex', 'Answer.', model='gpt-5.6-luna')])
        job, row = self.run_work('알려줘')
        # #1495: the re-plan naming the refused model runs the worker's default instead.
        self.assertEqual(len(self.engine.turns), 2)
        self.assertNotEqual(self.events(job, 'planned')[-1][1].get('model'), 'gpt-5.6-luna', 'the refused model did not run again')
        stored = self.store.config(MODEL_REFUSALS_KEY, {})
        self.assertEqual(set(stored['codex']), {'gpt-5.6-luna'})
        self.assertNotIn(refusal, json.dumps(stored), 'no refusal text is kept')
        self.assertNotIn('gpt-5.6-luna', worker_catalogue(self.service).worker('codex')['models'])

    def test_another_rejection_is_not_a_model_refusal(self):
        """#735 review: a generic rejection that names the model (context length) is not a refusal."""
        from personal_agent.orchestrator import MODEL_REFUSALS_KEY, model_refused
        context = "This model's maximum context length for gpt-5.6-luna is exceeded."
        self.engine.fail = [ExecutionError('rejected: ' + context, failure_class='request-rejected', reason=context,
                                           meta=NO_TOOL_CALLS)]
        self.script([plan('codex', 'Answer.', model='gpt-5.6-luna')])
        self.run_work('알려줘')
        self.assertEqual(self.store.config(MODEL_REFUSALS_KEY, {}), {})
        self.assertFalse(model_refused('gpt-5.5', {}))
        self.assertFalse(model_refused('', {'unsupported_model': ''}))
        self.assertFalse(model_refused('gpt-5.5', {'unsupported_model': 'gpt-5.6-luna'}))

    def test_a_refused_configured_default_is_substituted_by_the_next_runnable_model(self):
        """#735 review, choice recorded: "" runs the next runnable model; with none left the worker is unavailable."""
        from personal_agent.main_ai import SUBSCRIPTION_MODELS
        from personal_agent.orchestrator import remember_model_refusal, worker_catalogue
        self.store.put(SUBSCRIPTION_MODELS, {'codex': 'gpt-5.6-luna'})
        remember_model_refusal(self.store, 'codex', 'gpt-5.6-luna')
        codex = worker_catalogue(self.service).worker('codex')
        self.assertEqual((codex['default_model'], codex['default_refused'], codex['available']),
                         ('gpt-5.6-terra', 'gpt-5.6-luna', True))
        self.assertNotIn('gpt-5.6-luna', codex['models'])
        self.script([plan('codex', 'Answer.')], goals=[True])
        job, _row = self.run_work('알려줘')
        self.assertEqual(self.engine.turns[0]['model'], 'gpt-5.6-terra', 'the refused default is never run')
        self.assertEqual(self.events(job, 'planned')[0][1]['model'], 'gpt-5.6-terra')
        for model in BUNDLED:
            remember_model_refusal(self.store, 'codex', model)
        codex = worker_catalogue(self.service).worker('codex')
        self.assertEqual((codex['available'], codex['reason']), (False, 'default_model_refused'))

    def test_a_default_refused_mid_work_is_not_resolved_again(self):
        from personal_agent.main_ai import SUBSCRIPTION_MODELS
        self.store.put(SUBSCRIPTION_MODELS, {'codex': 'gpt-5.6-luna'})
        refusal = "The 'gpt-5.6-luna' model is not supported when using Codex with a ChatGPT account."
        self.engine.fail = [ExecutionError(refusal, failure_class='request-rejected', reason=refusal,
                                           meta={**NO_TOOL_CALLS, 'unsupported_model': 'gpt-5.6-luna'})]
        self.script([plan('codex', 'Answer.'), plan('codex', 'Answer again.')], goals=[True])
        self.run_work('알려줘')
        self.assertEqual([turn['model'] for turn in self.engine.turns], ['gpt-5.6-luna', 'gpt-5.6-terra'])

    def test_a_refusal_expires(self):
        from personal_agent.orchestrator import MODEL_REFUSAL_TTL_SECONDS, refused_models, remember_model_refusal
        remember_model_refusal(self.store, 'codex', 'gpt-5.5', now=1000)
        self.assertEqual(refused_models(self.store, now=1001), {'codex': {'gpt-5.5'}})
        self.assertEqual(refused_models(self.store, now=1000 + MODEL_REFUSAL_TTL_SECONDS), {'codex': set()})


class BundledListing(__import__('test_decision_routes').ServiceFixture):
    """#735/#1406: the Codex catalog is read once per installed binary (and day), not per Work."""

    def test_the_bundled_listing_is_cached_per_binary(self):
        service = self.service()
        self.assertEqual(service.decision_routes.bundled_models('codex'), ['gpt-5.6-terra', 'gpt-5.6-luna'],
                         'hidden models are not offered')
        self.assertEqual(service.decision_routes.bundled_models('codex'), ['gpt-5.6-terra', 'gpt-5.6-luna'])
        listings = [call for call in self.runner.calls if call['argv'][1:3] == ['debug', 'models']]
        self.assertEqual([call['argv'][1:] for call in listings], [['debug', 'models', '-c', 'model_provider="openai"']],
                         'run once')
        self.assertIsNone(service.decision_routes.bundled_models('claude-code'), 'no machine-readable listing')

    def test_declared_efforts_come_from_the_same_cached_listing(self):
        """#1434: efforts per listed model; a cache from before #1434 (no efforts) is refreshed once."""
        from personal_agent.decision_routes import CLAUDE_CODE_MODELS
        service = self.service()
        routes = service.decision_routes
        efforts = routes.bundled_efforts('codex')
        self.assertEqual(set(efforts), {'gpt-5.6-terra', 'gpt-5.6-luna'}, 'hidden models are not offered')
        cached = self.store.config(routes.BUNDLED_CACHE)
        self.assertEqual(cached['efforts'], efforts)
        self.store.put(routes.BUNDLED_CACHE, {key: value for key, value in cached.items() if key != 'efforts'})
        routes.bundled_efforts('codex')
        listings = [call for call in self.runner.calls if call['argv'][1:3] == ['debug', 'models']]
        self.assertEqual(len(listings), 2, 'refreshed once for the missing efforts')
        self.assertEqual(routes.bundled_efforts('claude-code'),
                         {alias: list(levels) for alias, levels in CLAUDE_CODE_MODELS.items() if levels})

    def test_the_catalogue_follows_the_cli_listing_order_descriptions_and_runnable_tiers(self):
        """#1439: the CLI's order and own descriptions; tiers rank among the models it can run."""
        from personal_agent.orchestrator import model_tier, render_catalogue, worker_catalogue
        from test_decision_routes import CliRunner
        listing = json.dumps({'models': [
            {'slug': 'gpt-5.6-luna', 'visibility': 'list', 'priority': 8, 'description': 'Fast and affordable.'},
            {'slug': 'gpt-6-astra', 'visibility': 'list', 'priority': 1, 'description': 'Most capable.'},
            {'slug': 'gpt-5.4-mini', 'visibility': 'hide', 'priority': 2, 'description': 'Hidden.'}]})
        service = self.service(runner=CliRunner(bundled=listing))
        self.assertEqual(service.decision_routes.bundled_models('codex'), ['gpt-6-astra', 'gpt-5.6-luna'],
                         'the CLI\'s own order')
        self.assertEqual(service.decision_routes.bundled_notes('codex'),
                         {'gpt-6-astra': 'Most capable.', 'gpt-5.6-luna': 'Fast and affordable.'})
        self.assertIn('newest Haiku', service.decision_routes.bundled_notes('claude-code')['haiku'])
        ranked = {'codex': ('gpt-6-luna', 'gpt-5.6-luna', 'gpt-5.6-terra')}
        runnable = ['gpt-5.6-terra', 'gpt-5.6-luna']
        self.assertEqual(model_tier('codex', 'gpt-5.6-luna', ranked, runnable), 'lowest-cost',
                         'a ranked model the CLI does not list cannot leave every runnable model higher-cost')
        self.assertEqual(model_tier('codex', 'gpt-5.6-terra', ranked, runnable), 'higher-cost')
        self.assertEqual(model_tier('codex', 'gpt-5.6-luna', ranked), 'higher-cost', 'unchanged without runnable')
        worker = {'id': 'codex', 'name': 'Codex', 'kind': 'subscription', 'default': True, 'cost': 'c', 'latency': 'l',
                  'native_search': True, 'browser': False, 'tools': [], 'default_model': '',
                  'models': ['gpt-6-astra', 'gpt-5.6-luna'], 'model_tiers': {'gpt-5.6-luna': 'lowest-cost'},
                  'model_efforts': {'gpt-6-astra': ['low', 'high']},
                  'model_notes': {'gpt-6-astra': 'Our most capable model for complex, demanding work.'}}
        rendered = render_catalogue([worker])
        self.assertIn('gpt-6-astra (unranked; effort: low/high; "Our most capable model for complex, demanding work."; observed:',
                      rendered)
        self.assertIn('gpt-5.6-luna (lowest-cost; observed:', rendered)

    def test_a_failed_listing_is_cached_per_binary_too(self):
        """#735 review: a binary whose listing failed (both forms) is not re-run on every Work."""
        from test_decision_routes import CliRunner
        service = self.service(runner=CliRunner(bundled=''))
        self.assertIsNone(service.decision_routes.bundled_models('codex'))
        self.assertIsNone(service.decision_routes.bundled_models('codex'))
        listings = [call for call in self.runner.calls if call['argv'][1:3] == ['debug', 'models']]
        self.assertEqual(len(listings), 2, 'one refresh and one fallback, then cached for this binary')
        self.assertTrue(self.store.config(service.decision_routes.BUNDLED_CACHE)['failed'])


class UnsupportedModelSignal(unittest.TestCase):
    """#735 review: only the CLI's own unsupported-model signal marks a model refused."""

    def run_codex(self, message, model='gpt-5.6-luna'):
        error = json.dumps({'status': 400, 'error': {'type': 'invalid_request_error', 'message': message}})

        class Failed:
            returncode = 1
            stdout = json.dumps({'type': 'turn.failed', 'error': {'message': error}})
            stderr = ''
        with tempfile.TemporaryDirectory() as folder:
            store = QuickStore(Path(folder) / 'state')
            from personal_agent.agent_runtime import Capabilities
            adapter = BoundedExecutionAdapter(finder=lambda name: '/runtime/' + name, runner=lambda *a, **k: Failed(),
                                              runtime_root=Path(folder) / 'turns', codex_home=Path(folder))
            with self.assertRaises(ExecutionError) as caught:
                adapter.execute('codex', 'hello', AgentOSMcpTools(Capabilities(store, None, {}, '', 'job', lambda *a: None,
                                                                               document_access=False)), model=model)
        return caught.exception

    def test_the_codex_unsupported_model_message_is_remembered(self):
        exc = self.run_codex("The 'gpt-5.6-luna' model is not supported when using Codex with a ChatGPT account.")
        self.assertEqual((exc.failure_class, exc.meta.get('unsupported_model')), ('request-rejected', 'gpt-5.6-luna'))

    def test_a_context_length_rejection_naming_the_model_is_not(self):
        exc = self.run_codex("This model's maximum context length is 400000 tokens for gpt-5.6-luna.")
        self.assertEqual(exc.failure_class, 'request-rejected')
        self.assertNotIn('unsupported_model', exc.meta)

    def test_another_models_refusal_is_not_this_models(self):
        exc = self.run_codex("The 'gpt-5.5' model is not supported when using Codex with a ChatGPT account.")
        self.assertNotIn('unsupported_model', exc.meta)

    def test_claude_codes_own_tag(self):
        from personal_agent.bounded_execution import unsupported_model
        self.assertEqual(unsupported_model('claude-code', 'opus', '', 'x [claude-code:unrecognized_model] y'), 'opus')
        self.assertEqual(unsupported_model('claude-code', 'opus', "model 'opus' context too long", ''), '')


class ResolverProcess(unittest.TestCase):
    """#735 root cause: the page reader's resolver child must never end the caller with an EOFError."""

    def test_macos_resolves_in_a_spawned_process(self):
        from personal_agent.local_tools import resolver_start_method
        self.assertEqual(resolver_start_method('darwin', ['fork', 'spawn', 'forkserver']), 'spawn')
        self.assertEqual(resolver_start_method('linux', ['fork', 'spawn', 'forkserver']), 'fork')
        self.assertEqual(resolver_start_method('win32', ['spawn']), 'spawn')

    def test_a_resolver_child_that_dies_is_an_os_error(self):
        from personal_agent.local_tools import _bounded_system_resolver
        with self.assertRaises(OSError) as caught:
            _bounded_system_resolver('localhost', 443, timeout=20, target=_resolver_child_dies)
        self.assertIn('ended without an answer', str(caught.exception))


def _resolver_child_dies(send_connection, host, port):
    """A resolver child that crashes before answering (module level, so a spawned child can load it)."""
    import os
    os._exit(3)


class BridgeSurvives(unittest.TestCase):
    """#735: the real stdio bridge answers a call whose tool raised an unmapped exception, and keeps serving."""

    def test_the_bridge_types_an_unexpected_exception_and_stays_up(self):
        import subprocess
        with tempfile.TemporaryDirectory() as folder:
            store = QuickStore(Path(folder) / 'state')
            store.put('subscription_engine', {'id': 'codex', 'connected_at': 0})
            job = store.enqueue('요청', 'bridge-survives')
            with store.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (job,))
            # The search step raises what a dead resolver child used to raise.
            launcher = Path(folder) / 'launch.py'
            launcher.write_text(
                'import runpy\n'
                'from personal_agent import agent_runtime\n'
                'def search(self, *args, **kwargs):\n'
                '    raise EOFError()\n'
                'agent_runtime.Capabilities._read_network = search\n'
                'runpy.run_module("personal_agent.mcp_bridge", run_name="__main__")\n', encoding='utf-8')
            requests = [{'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
                            'name': 'web_search', 'arguments': {'query': 'q'}}},
                        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'}]
            src = str(Path(__file__).resolve().parents[1] / 'src')
            import os
            env = {**os.environ, 'PYTHONPATH': os.pathsep.join(filter(None, (src, os.environ.get('PYTHONPATH'))))}
            done = subprocess.run([sys.executable, str(launcher), '--data', str(store.root), '--job', job,
                                   '--profile=trusted-local'],
                                  input=''.join(json.dumps(r) + '\n' for r in requests), capture_output=True, text=True,
                                  env=env, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr[-2000:])
            replies = {reply['id']: reply for reply in map(json.loads, done.stdout.splitlines())}
            self.assertEqual(set(replies), {1, 2, 3}, 'the call was answered and the bridge kept serving')
            typed = replies[2]['result']['structuredContent']
            self.assertEqual((replies[2]['result']['isError'], typed['code'], typed['effect'], typed['exception']),
                             (True, 'tool_failed', 'none', 'EOFError'))
            with store.db() as db:
                rows = [(r['status'], json.loads(r['detail'])) for r in db.execute(
                    "SELECT status,detail FROM tool_events WHERE job_id=? AND tool='web_search' ORDER BY id", (job,))]
            self.assertEqual([status for status, _detail in rows], ['running', 'failed'], 'a terminal record, not incomplete')


class BridgeTimeout(unittest.TestCase):
    """#729: the agentos server's own tool-call timeout on the Codex argv (fake CLI)."""

    def argv(self, engine='codex', budget=None, relay=False):
        seen = {}

        class Done:
            returncode = 0
            stdout = (json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'ok'}}) if engine == 'codex'
                      else json.dumps({'type': 'result', 'result': 'ok', 'is_error': False}))
            stderr = ''

        def runner(argv, **kwargs):
            seen['argv'] = list(argv)
            return Done()
        with tempfile.TemporaryDirectory() as folder:
            store = QuickStore(Path(folder) / 'state')
            from personal_agent.agent_runtime import Capabilities
            capabilities = Capabilities(store, None, {}, '', 'job', lambda *a: None, document_access=False,
                                        **({'budget': budget} if budget else {}))
            tools = AgentOSMcpTools(capabilities)
            if relay:
                tools.browser_relay = str(Path(folder) / 'relay')
            adapter = BoundedExecutionAdapter(finder=lambda name: '/runtime/' + name, runner=runner,
                                              runtime_root=Path(folder) / 'turns', codex_home=Path(folder))
            adapter.execute(engine, 'hello', tools)
        return seen['argv']

    @staticmethod
    def overrides(argv):
        return [argv[index + 1] for index, value in enumerate(argv[:-1]) if value == '-c']

    def test_codex_carries_the_verified_per_server_tool_timeout(self):
        from personal_agent.bounded_execution import (BRIDGE_TOOL_MARGIN_SECONDS, CODEX_TOOL_TIMEOUT_KEY,
                                                      MAX_TIMEOUT_SECONDS, bridge_tool_bound)
        self.assertEqual(CODEX_TOOL_TIMEOUT_KEY, 'tool_timeout_sec')
        timeouts = [value for value in self.overrides(self.argv()) if CODEX_TOOL_TIMEOUT_KEY in value]
        search = bridge_tool_bound(['web_search'])
        self.assertGreater(search, 60, 'longer than Codex\'s own default')
        expected = min(MAX_TIMEOUT_SECONDS, search + BRIDGE_TOOL_MARGIN_SECONDS)
        self.assertEqual(timeouts, [f'mcp_servers.agentos.tool_timeout_sec={expected}'], 'the agentos server only')

    def test_the_timeout_is_capped_by_the_remaining_work_budget(self):
        clock = [0.0]
        budget = WorkBudget(clock=lambda: clock[0], seconds=45)
        timeouts = [value for value in self.overrides(self.argv(budget=budget)) if 'tool_timeout_sec' in value]
        # #927: with under twice the closing reserve left, the turn gets half of it.
        self.assertEqual(timeouts, ['mcp_servers.agentos.tool_timeout_sec=22'])

    def test_a_long_tool_uses_the_work_bound_minus_reserve_instead_of_the_idle_cap(self):
        with mock.patch('personal_agent.bounded_execution.bridge_tool_bound', return_value=900):
            for seconds, expected in ((1500, 930), (500, 380)):
                with self.subTest(seconds=seconds):
                    budget = WorkBudget(clock=lambda: 0, seconds=seconds)
                    timeouts = [value for value in self.overrides(self.argv(budget=budget)) if 'tool_timeout_sec' in value]
                    self.assertEqual(timeouts, [f'mcp_servers.agentos.tool_timeout_sec={expected}'])

    def test_a_native_search_bound_covers_every_continuation_request(self):
        """#729 review: an ai-native search may resend after pause_turn; each request has its own timeout."""
        from personal_agent.bounded_execution import bridge_tool_bound
        from personal_agent.search_providers import (NATIVE_CONTINUATIONS, NATIVE_MAX_REQUESTS, NATIVE_TIMEOUT_SECONDS,
                                                     SEARCH_TIMEOUT_SECONDS)
        self.assertEqual(NATIVE_MAX_REQUESTS, NATIVE_CONTINUATIONS + 1)
        search = NATIVE_MAX_REQUESTS * NATIVE_TIMEOUT_SECONDS
        self.assertGreater(search, SEARCH_TIMEOUT_SECONDS)
        self.assertEqual(bridge_tool_bound(['web_search']), search)

    def test_the_anthropic_search_sends_at_most_the_bounded_number_of_requests(self):
        from personal_agent.search_providers import NATIVE_MAX_REQUESTS, AiNativeProvider, SearchProviderError
        sent = []

        def transport(url, body, headers, timeout):
            sent.append(timeout)
            # Always paused and never using a search: only the request cap ends it.
            return {'type': 'message', 'stop_reason': 'pause_turn', 'content': [{'type': 'text', 'text': 'x'}]}
        search = AiNativeProvider('anthropic', {'endpoint': 'https://api.anthropic.com', 'model': 'm'}, 'k', transport=transport)
        with self.assertRaises(SearchProviderError):
            search.search('q')  # nothing cited: an empty native search
        self.assertEqual(len(sent), NATIVE_MAX_REQUESTS)

    def test_the_longest_offered_tool_sets_the_bound(self):
        from personal_agent.bounded_execution import bridge_tool_bound, bridge_tool_timeout
        from personal_agent.cli_browser_relay import CALL_SECONDS
        self.assertEqual(bridge_tool_bound(['list_notes', 'browser_click']), CALL_SECONDS)
        self.assertEqual(bridge_tool_bound([]), 60)
        self.assertEqual(bridge_tool_timeout(['browser_open'], 120), 120)
        self.assertEqual(bridge_tool_timeout(['weather'], 600), 25 + 30)

    def test_claude_code_argv_is_unchanged(self):
        self.assertFalse([value for value in self.argv('claude-code') if 'tool_timeout_sec' in value])

    def test_incomplete_bridge_calls_are_paired_by_tool(self):
        from personal_agent.bounded_execution import incomplete_bridge_calls
        bridge = lambda action: json.dumps({'scope': 'subscription-mcp-bridge', 'host_action': action})  # noqa: E731
        rows = [('web_search', 'running', bridge('web_search')), ('web_search', 'succeeded', bridge('web_search')),
                ('public_page_read', 'running', bridge('public_page_read')),
                ('web_search', 'running', bridge('web_search')),
                ('model', 'running', '{}'), ('weather', 'running', json.dumps({'scope': 'other'}))]
        self.assertEqual(incomplete_bridge_calls(rows), [('public_page_read', 'public_page_read'),
                                                         ('web_search', 'web_search')])


class PlannerHistory(Harness):
    def test_the_plan_call_reads_the_conversation_the_worker_is_shown(self):
        """#826: document-job rows reach the worker, but neither planner nor evaluator."""
        from personal_agent.agent_runtime import WORK_SOURCES_KEY
        jobs = []
        for text, answer in (('문서 질문', 'DOCUMENT-ANSWER'), ('브라우저 질문', 'BROWSER-ANSWER'), ('일반 질문', 'PLAIN-ANSWER')):
            self.engine.answers = [answer]
            jobs.append(self.run_work(text)[0])
        document, browsed, _plain = jobs
        self.store.put('file_workspace_document_jobs', [document])
        records = self.store.config(WORK_SOURCES_KEY, {})
        records[browsed] = [*records[browsed], 'owner-browser-session', 'history:personal-space']
        self.store.put(WORK_SOURCES_KEY, records)
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work('이어서')
        excerpt = self.asked_plans[-1][0].facts['recent_conversation']
        for shown in ('PLAIN-ANSWER', '일반 질문', 'BROWSER-ANSWER', '브라우저 질문'):
            self.assertIn(shown, excerpt)
        judged = self.asked_goals[-1].facts['recent_conversation']
        worker = self.engine.turns[-1]['context']['conversation']
        for withheld in ('DOCUMENT-ANSWER', '문서 질문'):
            self.assertNotIn(withheld, excerpt)
            self.assertNotIn(withheld, judged)
            self.assertTrue(any(withheld in message['content'] for message in worker),
                            'the document exclusion must not change the worker input')
        self.assertEqual(self.asked_plans[-1][0].context_messages, 4)
        self.assertEqual(self.asked_goals[-1].context_messages, 4)

    def test_a_work_without_a_source_record_is_still_shown(self):
        from personal_agent.agent_runtime import WORK_SOURCES_KEY
        self.engine.answers = ['UNRECORDED-ANSWER']
        earlier, _row = self.run_work('예전 질문')
        records = self.store.config(WORK_SOURCES_KEY, {})
        records.pop(earlier)
        self.store.put(WORK_SOURCES_KEY, records)
        row = {'role': 'assistant', 'content': 'x', 'job_id': earlier}
        self.assertEqual(self.service.planner_history([row, {'role': 'user', 'content': 'now'}], ()), [row])

    def test_the_question_never_lets_a_plan_rewrite_the_owners_message(self):
        """#820: the plan chooses worker, model and tools; the owner's words reach the worker verbatim."""
        self.assertIn('recent_conversation', QUESTION)
        self.assertIn('you do not rewrite the owner\'s message', QUESTION)
        self.assertIn('receives the owner\'s message verbatim', QUESTION)
        self.assertIn('Notes never restate, replace, narrow or extend the owner\'s message', QUESTION)
        self.assertIn('never tell the worker to skip looking something up or to skip a tool', QUESTION)
        self.assertIn('never ask it to ask the owner for something', QUESTION)


class ContinuedExchange(Harness):
    """#980 (live 2026-10-02): "어디 열렸어?" right after a sign-in reply was answered from a Memory that
    shared a word.  The exchange the follow-up judgment linked is given to the plan and the goal judgment."""

    def test_the_linked_exchange_reaches_the_plan_and_the_goal_judgment(self):
        self.engine.answers = ['SIGN-IN-REPLY: 이 Mac에 로그인 창을 열게요.']
        earlier, _row = self.run_work('EARLIER-REQUEST 장바구니 확인해줘')
        self.engine.answers = ['로그인 창은 이 Mac에 열려요.']
        self.script([plan('codex', 'Answer.')], goals=[True])
        job = self.store.enqueue('어디 열렸어?', 'continued-1')
        self.store.link_work_relation(job, earlier, 'reference')
        self.assertTrue(self.service.run_one())
        for continues in (self.asked_plans[-1][0].facts['continues'], self.asked_goals[-1].facts['continues']):
            self.assertIn('[owner] EARLIER-REQUEST', continues)
            self.assertIn('[assistant] SIGN-IN-REPLY', continues)

    def test_an_unlinked_or_cancelled_message_continues_nothing(self):
        self.engine.answers = ['first']
        earlier, _row = self.run_work('예전 질문')
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work('새 질문')
        self.assertEqual(self.asked_plans[-1][0].facts['continues'], 'none')
        self.assertEqual(self.asked_goals[-1].facts['continues'], 'none')
        job = self.store.enqueue('취소해줘', 'continued-cancel')
        self.store.link_work_relation(job, earlier, 'cancel')
        self.assertEqual(self.service.continued_exchange(self.store.job(job)), '')

    def test_the_conversation_decides_the_referent_and_a_shared_word_does_not(self):
        """Generic wording only (C16): no request, site or category is named."""
        from personal_agent.agent_runtime import CORE_INSTRUCTIONS
        from personal_agent.conversation_handoff import GOAL_REACHED_PROPOSITION
        for text in (QUESTION, GOAL_REACHED_PROPOSITION):
            self.assertIn('continues', text)
            self.assertIn('merely shares words with the message is not its subject', text)
        self.assertIn('never point the worker at a profile or Memory fact as the answer', QUESTION)
        self.assertIn('never treat a saved fact as the subject of a request only because it shares words with it',
                      CORE_INSTRUCTIONS)

    def test_an_invented_attachment_or_a_question_the_conversation_answers_falls_short(self):
        """#997 (REFERENT-01): generic wording only; the adjusted brief names the likely referent."""
        from personal_agent.conversation_handoff import GOAL_REACHED_PROPOSITION
        self.assertIn('carries an attachment', GOAL_REACHED_PROPOSITION)
        self.assertIn('the message states it does not have', GOAL_REACHED_PROPOSITION)
        self.assertIn('asked the owner for something recent_conversation already contains', QUESTION)
        self.assertIn('name the likely referent from recent_conversation', QUESTION)
        for text in (QUESTION, GOAL_REACHED_PROPOSITION):
            for banned in ('product', 'shopping', 'this is the one'):
                self.assertNotIn(banned, text.lower())

class OwnerQuestion(Harness):
    """#740, #820: a worker's question the owner must answer is judged by the one outcome judgment."""

    def test_a_needed_question_is_the_reply_and_is_not_re_delegated(self):
        """The one judgment reads the reply and the conversation; a needed question serves the message."""
        self.engine.answers = ['출발 위치를 알려 주시겠어요?']
        self.script([plan('codex', 'Answer.'), plan('openai', 'Other path.')], goals=[True])
        job, row = self.run_work('얼마나 걸려?')
        self.assertEqual(len(self.engine.turns), 1, 'no re-delegation')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['response'], '출발 위치를 알려 주시겠어요?')
        [(_status, evaluated)] = self.events(job, 'evaluated')
        self.assertEqual((evaluated['outcome'], evaluated['stop']), ('reached', 'reached'))
        [context] = self.asked_goals
        self.assertEqual(context.facts['reply'], '출발 위치를 알려 주시겠어요?')
        self.assertEqual(context.facts['owner_request'], '얼마나 걸려?')
        self.assertIn('recent_conversation', context.facts)
        self.assertEqual(self.asked_owner_inputs, [], '#820: one outcome judgment, no second one')

    def test_an_unneeded_question_stays_short_and_is_re_delegated(self):
        self.engine.answers = ['어디서 출발하세요?', 'answer']
        self.script([plan('codex', 'Answer.'), plan('openai', 'Other path.')], goals=[False, True])
        job, _row = self.run_work('얼마나 걸려?')
        outcomes = [detail['outcome'] for _status, detail in self.events(job, 'evaluated')]
        self.assertEqual(outcomes[0], 'not_reached')
        self.assertEqual(len(self.asked_plans), 2, 'the attempt was re-delegated')

    def test_a_short_attempt_still_delivers_its_reply(self):
        """#820/#847: a reply judged not to serve the message is delivered first, then one note."""
        from personal_agent.conversation_projection import TERMINAL_FAILED_NOTE
        self.engine.answers = ['어느 날짜로 할까요?']
        self.script([plan('codex', 'Answer.')], goals=[False])
        job, row = self.run_work('찾아줘')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['outcome'], 'not_reached')
        self.assertEqual(row['status'], 'failed')
        self.assertEqual(row['response'], '어느 날짜로 할까요?')
        bubble = self.service.telegram_result_text(row['response'], row['owner_cause'], row['status'], note=row['owner_note'])
        self.assertTrue(bubble.startswith('어느 날짜로 할까요?\n\n' + TERMINAL_FAILED_NOTE), bubble)
        self.assertNotIn('구독 CLI', bubble)

    def test_the_conversation_is_redacted_before_it_is_cut(self):
        """Review P2: a cut landing inside a stored secret never leaves a fragment of it."""
        self.engine.answers = ['키: ' + OPENAI_KEY + ' ' + 'Y' * 1490]
        self.run_work('예전 질문')
        self.engine.answers = ['출발 위치를 알려 주세요?']
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work('이어서')
        excerpts = [self.asked_plans[-1][0].facts['recent_conversation'],
                    self.asked_goals[-1].facts['recent_conversation']]
        for excerpt in excerpts:
            self.assertNotIn(OPENAI_KEY[-6:], excerpt)


class Preflight(Harness):
    def test_the_preflight_still_runs_with_the_usual_tools(self):
        self.script([plan('codex', 'Search it.')], goals=[True])
        job, _row = self.run_work('/search 서울 날씨')
        with self.store.db() as db:
            scopes = [json.loads(r['detail']).get('scope') for r in db.execute(
                "SELECT detail FROM tool_events WHERE job_id=? AND tool='web_search'", (job,))]
        self.assertIn('subscription-preflight', scopes)


class NotPinned(Harness):
    def test_spliced_private_material_no_longer_pins_the_default_worker(self):
        """#826: material spliced into the turn (here the notes of /summarize) does not pin a worker; #1431: the Main AI does."""
        self.store.save_note = None
        with self.store.db() as db:
            db.execute('INSERT INTO notes VALUES (?,?,?)', ('n1', 'a saved note', 1.0))
        self.script([plan('codex', 'Summarize the notes.')], goals=[True])
        self.run_work('/summarize')
        [(_context, _question, schema)] = self.asked_plans
        self.assertEqual(set(schema['properties']['worker']['enum']), {'codex'})


class CatalogueData(Harness):
    def observation_event(self, job, tool, status, detail, created):
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, tool, status, json.dumps(detail), created))

    def observed_attempt(self, job, model, seconds, usage=None, status='succeeded'):
        self.observation_event(job, 'subscription_engine', 'running', {'engine': 'codex', 'model': model}, 10)
        self.observation_event(job, 'subscription_engine', status, {'engine': 'codex', **(usage or {})}, 10 + seconds)

    def catalogue_line(self):
        from personal_agent.orchestrator import worker_catalogue
        return render_catalogue([worker_catalogue(self.service).worker('codex')])

    def test_observed_latency_and_reported_usage_per_model(self):
        self.store.put('subscription_engine_models', {'codex': BUNDLED[0]})
        # Use the fixture's configured default, including its empty/default catalogue entry.
        from personal_agent.orchestrator import worker_catalogue
        default = worker_catalogue(self.service).worker('codex')['default_model']
        other = next(model for model in BUNDLED if model != default)
        for index, seconds in enumerate((12, 42, 180)):
            self.observed_attempt('samples', default, seconds,
                                  {'usage': {'input_tokens': 100 + index * 100, 'output_tokens': 10 + index * 10},
                                   'num_turns': index + 1, 'cli_tool_calls': index * 2},
                                  status='failed' if index == 2 else 'succeeded')
        self.observed_attempt('other', other, 8, {'usage': {'input_tokens': 700}})
        line = self.catalogue_line()
        self.assertIn('observed: 3 attempts, median 42 s (12–180 s)', line)
        self.assertIn('(12–180 s); tool calls per attempt (median): 2, 33 s per call; '
                      'CLI-reported per attempt (median): input_tokens 200, output_tokens 20, num_turns 2', line)
        self.assertIn(f'{other} (', line)
        self.assertIn('observed: 1 attempt, median 8.0 s (8.0–8.0 s)', line)
        self.assertIn('input_tokens 700', line)
        self.observed_attempt('fractional', other, 117.303, {'usage': {'input_tokens': 1234567.5}})
        self.assertIn('median 63 s (8.0–117 s)', self.catalogue_line())
        self.assertIn(f'worker default: {default}; observed: 3 attempts', line)

    def test_no_observations_or_unavailable_read(self):
        from personal_agent.orchestrator import worker_observations
        self.assertEqual(worker_observations(object()), {})
        for failure in (None, RuntimeError('unavailable')):
            with mock.patch.object(self.store, 'worker_attempt_events', side_effect=failure, return_value=[]):
                line = self.catalogue_line()
                self.assertIn('observed: not measured', line)
                self.assertIn('CLI-reported per attempt (median): not reported', line)

    def test_old_attempt_attribution_requires_an_explicit_matching_plan(self):
        from personal_agent.orchestrator import worker_observations
        for job, planned in (('known', {'worker': 'codex', 'model': BUNDLED[0]}),
                             ('default', {'worker': 'codex', 'model': ''}),
                             ('wrong', {'worker': 'other', 'model': BUNDLED[0]}),
                             ('unknown', {})):
            self.observation_event(job, 'orchestrator', 'planned', planned, 1)
            self.observation_event(job, 'subscription_engine', 'running', {'engine': 'codex'}, 2)
            # A later plan cannot attribute the running attempt.
            self.observation_event(job, 'orchestrator', 'planned', {'worker': 'codex', 'model': BUNDLED[1]}, 3)
            self.observation_event(job, 'subscription_engine', 'succeeded', {'engine': 'codex'}, 12)
        observations = worker_observations(self.store)
        self.assertEqual(list(observations), [('codex', BUNDLED[0])])
        self.assertEqual(observations[('codex', BUNDLED[0])]['seconds'], [10])
        self.assertIn('CLI-reported per attempt (median): not reported', self.catalogue_line())

    def test_observation_window_bounds_terminal_attempts(self):
        from personal_agent.orchestrator import WORKER_OBSERVATION_WINDOW, worker_observations
        self.observed_attempt('old', BUNDLED[0], 999)
        for index in range(WORKER_OBSERVATION_WINDOW):
            self.observed_attempt('recent', BUNDLED[1], 2)
        observations = worker_observations(self.store)
        self.assertNotIn(('codex', BUNDLED[0]), observations)
        self.assertEqual(observations[('codex', BUNDLED[1])]['seconds'], [2] * WORKER_OBSERVATION_WINDOW)

    def test_invalid_or_duplicate_attempts_do_not_add_observations(self):
        from personal_agent.orchestrator import worker_observations
        self.observed_attempt('valid', BUNDLED[0], 10, {'usage': {'input_tokens': 100}})
        self.observation_event('valid', 'subscription_engine', 'succeeded', {'engine': 'codex'}, 30)
        self.observed_attempt('negative', BUNDLED[0], -1)
        self.observed_attempt('unknown', None, 5)
        self.observation_event('orphan', 'subscription_engine', 'failed', {'engine': 'codex'}, 30)
        self.observation_event('malformed', 'subscription_engine', 'running', [], 10)
        self.observation_event('malformed', 'subscription_engine', 'failed', {'engine': 'codex'}, 20)
        self.assertEqual(worker_observations(self.store), {
            ('codex', BUNDLED[0]): {'seconds': [10], 'usage': {'input_tokens': [100]}, 'tool_calls': []}})

    def test_usage_medians_ignore_missing_values_and_bound_cli_keys(self):
        self.observed_attempt('first', BUNDLED[0], 10,
                              {'usage': {'input_tokens': 100, 'output_tokens': 10, 'other': 999},
                               'num_turns': 2, 'cli_tool_calls': 3})
        self.observed_attempt('second', BUNDLED[0], 20, {'usage': {'output_tokens': 20}})
        line = self.catalogue_line()
        self.assertIn('input_tokens 100, output_tokens 15, num_turns 2', line)
        self.assertNotIn('other 999', line)

    def test_reported_tool_calls_give_the_task_size_and_seconds_per_call(self):
        """#498: a model that gets big tasks shows their size next to its time."""
        for job, seconds, calls in (('a', 120, 30), ('b', 100, 25), ('c', 30, 3)):
            self.observed_attempt(job, BUNDLED[0], seconds, {'cli_tool_calls': calls})
        line = self.catalogue_line()
        self.assertIn('observed: 3 attempts, median 100 s (30–120 s); tool calls per attempt (median): 25, '
                      '4.0 s per call;', line)
        self.assertNotIn('reported in', line)

    def test_missing_or_partial_tool_calls_are_not_reported_never_inferred(self):
        self.observed_attempt('none', BUNDLED[0], 40, {'usage': {'input_tokens': 100}})
        self.observed_attempt('partial', BUNDLED[0], 60, {'cli_tool_calls': 2, 'cli_tool_calls_partial': True})
        line = self.catalogue_line()
        self.assertIn('(40–60 s); tool calls per attempt: not reported; CLI-reported per attempt (median): '
                      'input_tokens 100', line)
        self.assertNotIn('per call', line)

    def test_mixed_attempts_count_only_reported_tool_calls(self):
        self.observed_attempt('reported', BUNDLED[0], 50, {'cli_tool_calls': 5})
        self.observed_attempt('idle', BUNDLED[0], 6, {'cli_tool_calls': 0})
        self.observed_attempt('missing', BUNDLED[0], 300)
        line = self.catalogue_line()
        # The median over the two reporting attempts; zero calls give no per-call time.
        self.assertIn('observed: 3 attempts, median 50 s (6.0–300 s); tool calls per attempt (median): 2 '
                      '(reported in 2 of 3), 10 s per call;', line)

    def test_subscription_cost_states_a_finite_allowance(self):
        from personal_agent.orchestrator import KIND_SUBSCRIPTION, KIND_TIERS
        cost = KIND_TIERS[KIND_SUBSCRIPTION]['cost']
        self.assertNotIn('included', cost)
        self.assertIn('finite', cost)
        self.assertIn('limit', cost)

    def test_running_event_records_resolved_model_and_effort(self):
        self.service.decision_routes.bundled_efforts = lambda engine: {BUNDLED[1]: ['high']}
        self.script([plan('codex', '', model=BUNDLED[1], effort='high')], goals=[True])
        job, _ = self.run_work('알려줘')
        with self.store.db() as db:
            detail = json.loads(db.execute("SELECT detail FROM tool_events WHERE job_id=? "
                                           "AND tool='subscription_engine' AND status='running'", (job,)).fetchone()[0])
        self.assertEqual((detail['model'], detail['effort']), (BUNDLED[1], 'high'))

    def test_catalogue_lists_configured_routes_with_models_tiers_and_availability(self):
        from personal_agent.orchestrator import worker_catalogue
        catalogue = worker_catalogue(self.service)
        codex, openai = catalogue.worker('codex'), catalogue.worker('openai')
        self.assertTrue(codex['default'] and codex['available'])
        self.assertIn('gpt-5.6-luna', codex['models'])
        self.assertIn('list_notes', codex['tools'])
        self.assertNotIn('private_tools', codex)
        self.assertTrue(openai['available'])
        self.assertEqual(openai['models'], ['gpt-6.2-sol'], 'only the tool-call-verified model')
        self.assertEqual(openai['model_tiers'], {'gpt-6.2-sol': 'unranked'})
        self.assertEqual((catalogue.worker('claude-code')['available'], catalogue.worker('claude-code')['reason']),
                         (False, 'not_connected'))
        self.assertEqual(catalogue.worker('anthropic')['reason'], 'no_api_key')
        self.assertNotIn(OPENAI_KEY, render_catalogue(catalogue.workers))
        self.assertNotIn(OPENAI_KEY, json.dumps(catalogue.workers))

    def test_a_key_saved_after_the_probe_is_not_offered(self):
        from personal_agent.orchestrator import worker_catalogue
        self.service.save_main_ai_key({'provider': 'openai', 'key': 'sk-fixture-later-0710'})
        self.assertEqual(worker_catalogue(self.service).worker('openai')['reason'], 'not_verified')

    def test_a_passing_recheck_keeps_the_route_offerable_after_a_switch(self):
        """Review P2: 확인 on an API Main AI keeps its verified config and probe fields."""
        from personal_agent.orchestrator import worker_catalogue
        with mock.patch.object(self.service.decision_routes, 'follow_main_switched', return_value={'state': 'skipped'}):
            self.service.activate_main_ai({'route': 'openai'})
        self.service.check_main_ai()
        check = self.store.config('main_ai_checks', {})['openai']
        self.assertEqual((check['state'], check['config']['model']), ('ok', 'gpt-6.2-sol'))
        self.assertTrue(check['test']['tools_ok'])
        self.assertNotIn(OPENAI_KEY, json.dumps(check))
        with mock.patch.object(self.service.decision_routes, 'follow_main_switched', return_value={'state': 'skipped'}):
            self.service.activate_main_ai({'route': 'codex'})
        self.assertTrue(worker_catalogue(self.service).worker('openai')['available'])

    def test_a_recheck_with_a_replaced_pending_key_does_not_verify_that_key(self):
        with mock.patch.object(self.service.decision_routes, 'follow_main_switched', return_value={'state': 'skipped'}):
            self.service.activate_main_ai({'route': 'openai'})
        self.service.save_main_ai_key({'provider': 'openai', 'key': 'sk-fixture-pending-0710'})
        self.service.check_main_ai()
        self.assertNotIn('config', self.store.config('main_ai_checks', {})['openai'])

    def test_a_signed_out_cli_is_not_offered(self):
        from personal_agent.orchestrator import worker_catalogue
        self.store.put('main_ai_checks', {**self.store.config('main_ai_checks', {}), 'claude-code': {'state': 'ok', 'checked_at': 1}})
        self.store.put('engine_login', {'claude-code': {'state': 'signed-out'}})
        self.assertEqual(worker_catalogue(self.service).worker('claude-code')['reason'], 'signed_out')


INVALID_OUTPUT = '엔진이 요구된 구조화된 응답을 반환하지 않았습니다.'


def bridge_step(record, tool, declared=None, *, status='succeeded', host='page.example.test', observed=None):
    """One browser call as the MCP bridge records it: its running event, then its result (#787).

    ``observed``: #899's ``observed_step`` of a click or typing result; ``status=None`` leaves the call running.
    """
    extra = {'declared_effect': declared} if declared else {}
    record(tool, 'running', json.dumps({'scope': 'subscription-mcp-bridge', 'host_action': tool,
                                        'step': {'action': tool, 'host': host}, **extra}))
    if status is None:
        return
    evidence = {'state': 'page', 'url': f'https://{host}/', 'title': 'Page',
                **({'observed_step': observed} if observed is not None else {})}
    result = ({'evidence': evidence} if status == 'succeeded'
              else {'code': 'tool_failed', 'retry': 'permanent', 'effect': 'none', 'error': '실행하지 못했습니다.'})
    record(tool, status, json.dumps({'scope': 'subscription-mcp-bridge', 'host_action': tool, **result, **extra}))


class ReadIsNotAnEffect(Harness):
    """ORCH-05 (#787): a page load the worker declared read/navigate is repeatable; a state change is not."""

    def setUp(self):
        super().setUp()
        # These Works run in subtest loops over one store; see ``Harness.script``.
        self.same_first_plan = True

    def attempt_with(self, *steps, plans=None):
        def run(tools):
            if len(self.engine.turns) == 1:
                for tool, declared in steps:
                    bridge_step(tools.capabilities.record, tool, declared)
        self.engine.before = run
        self.engine.fail = [ExecutionError(INVALID_OUTPUT, failure_class='invalid-output', meta=NO_TOOL_CALLS)]
        self.script(plans or [plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
        return self.run_work('알려줘', key=f'read-effect-{len(self.asked_plans)}-{steps}')

    def test_a_failed_attempt_that_only_loaded_a_page_is_redelegated(self):
        for declared in ('read', 'navigate'):
            with self.subTest(declared=declared):
                self.engine.turns.clear()
                job, row = self.attempt_with(('browser_open', declared), ('browser_read', None), ('browser_find', None))
                first = self.events(job, 'evaluated')[0][1]
                self.assertEqual((first['outcome'], first['next'], first['stop']), ('worker_failed', 'redelegate', None))
                self.assertEqual(row['status'], 'succeeded')
                self.assertEqual(row['response'], 'api answer')

    def test_a_failed_attempt_with_a_sandboxed_code_run_is_redelegated(self):
        # #1380 live: a code run (reads only by construction) was counted as an effect, so a
        # judged shortfall stopped instead of being re-delegated.
        self.engine.turns.clear()
        job, row = self.attempt_with(('code_run', None))
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next'], first['stop']), ('worker_failed', 'redelegate', None))

    def test_an_api_call_refused_before_sending_does_not_stop_redelegation(self):
        # #1380 live: a declared-mutate api_request refused as code-run-only (nothing sent) stopped
        # the Work as an effect.  The same call refused with a code that can follow a send stays one.
        for code, expected in (('api_slot_code_only', ('redelegate', None)), ('needs_setup', ('stop', 'effect'))):
            with self.subTest(code=code):
                self.engine.turns.clear()
                self.asked_plans.clear()

                def run(tools, code=code):
                    if len(self.engine.turns) == 1:
                        call = {'scope': 'subscription-mcp-bridge', 'host_action': 'api_request', 'call_id': f'c-{code}',
                                'declared_effect': 'mutate'}
                        tools.capabilities.record('api_request', 'running', json.dumps(call))
                        tools.capabilities.record('api_request', 'failed', json.dumps(
                            {**call, 'code': code, 'retry': 'permanent', 'effect': 'none', 'error': 'refused'}))
                self.engine.before = run
                self.engine.fail = [ExecutionError(INVALID_OUTPUT, failure_class='invalid-output', meta=NO_TOOL_CALLS)]
                self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
                job, _row = self.run_work('알려줘', key=f'api-refused-{code}')
                first = self.events(job, 'evaluated')[0][1]
                self.assertEqual((first['next'], first['stop']), expected)

    def test_a_failed_attempt_that_may_have_changed_state_is_not_redelegated(self):
        for steps in ((('browser_open', 'read'), ('browser_click', 'navigate')),
                      (('browser_open', 'read'), ('browser_type', 'read')),
                      (('browser_open', 'mutate'),),
                      (('browser_open', 'payment'),),
                      # A record with no declaration (written before #787) stays an effect.
                      (('browser_open', None),)):
            with self.subTest(steps=steps):
                self.engine.turns.clear()
                self.asked_plans.clear()
                bodies = len(self.transport.bodies)
                job, row = self.attempt_with(*steps)
                last = self.events(job, 'evaluated')[-1][1]
                self.assertEqual((last['outcome'], last['next'], last['stop']), ('worker_failed', 'stop', 'effect'))
                self.assertEqual(len(self.asked_plans), 1, 'no re-plan after a possible state change')
                self.assertEqual(len(self.transport.bodies), bodies, 'no other worker ran')
                self.assertEqual(row['status'], 'failed')

    def observed_attempt(self, *calls):
        """``calls``: (tool, declared, status, observed) recorded in the first attempt."""
        def run(tools):
            if len(self.engine.turns) == 1:
                for tool, declared, status, observed in calls:
                    bridge_step(tools.capabilities.record, tool, declared, status=status, observed=observed)
        self.engine.before = run
        self.engine.fail = [ExecutionError(INVALID_OUTPUT, failure_class='invalid-output', meta=NO_TOOL_CALLS)]
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
        self.observed_runs = getattr(self, 'observed_runs', 0) + 1
        return self.run_work('알려줘', key=f'observed-{self.observed_runs}')

    def test_a_typed_search_and_navigating_clicks_with_nothing_posted_are_redelegated(self):
        """#899: declared read/navigate, no non-GET form submission, no spent approval."""
        quiet = {'posted': False, 'approved': False}
        job, row = self.observed_attempt(('browser_open', 'read', 'succeeded', None),
                                         ('browser_type', 'read', 'succeeded', quiet),
                                         ('browser_click', 'navigate', 'succeeded', quiet))
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next'], first['stop']), ('worker_failed', 'redelegate', None))
        self.assertEqual(row['response'], 'api answer')

    def test_an_input_step_that_posted_spent_an_approval_failed_or_never_finished_stays_an_effect(self):
        quiet = {'posted': False, 'approved': False}
        for call in (('browser_click', 'navigate', 'succeeded', {'posted': True, 'approved': False}),
                     ('browser_click', 'navigate', 'succeeded', {'posted': False, 'approved': True}),
                     ('browser_click', 'mutate', 'succeeded', quiet),
                     ('browser_click', None, 'succeeded', quiet),
                     ('browser_type', 'read', 'failed', None),
                     ('browser_click', 'navigate', None, None)):
            with self.subTest(call=call):
                self.engine.turns.clear()
                self.asked_plans.clear()
                job, _row = self.observed_attempt(('browser_open', 'read', 'succeeded', None), call)
                last = self.events(job, 'evaluated')[-1][1]
                self.assertEqual((last['outcome'], last['next'], last['stop']), ('worker_failed', 'stop', 'effect'))

    def test_a_failed_final_attempt_reports_what_was_tried_what_failed_and_the_next_step(self):
        from personal_agent.conversation_projection import TERMINAL_FAILED_HEADER
        from personal_agent.quickstart_service import FAILED_NEXT_REVIEW
        job, row = self.attempt_with(('browser_open', 'navigate'), plans=[plan('codex', 'Look it up.')])
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['stop'], 'replan_failed')
        self.assertEqual(row['status'], 'failed')
        report = row['owner_cause']
        self.assertTrue(report)
        self.assertIn('구독 CLI 실행: ' + INVALID_OUTPUT, report)
        self.assertIn('시도한 단계: 브라우저 페이지 열기 (page.example.test) 완료', report)
        self.assertIn('판단 AI가 새 계획을 내지 못해 더 맡기지 않았습니다.', report)
        # The next step says what the retry gate allows: a trusted-local CLI turn is not replayed blindly.
        self.assertIn('다음 단계 제안: ' + FAILED_NEXT_REVIEW, report)
        self.assertFalse(self.service.safe_retry(row)[0])
        with self.store.db() as db:
            said = db.execute("SELECT content FROM messages WHERE job_id=? AND role='assistant'", (job,)).fetchone()[0]
        self.assertEqual(said, TERMINAL_FAILED_HEADER + '\n\n' + report)
        bubble = self.service.telegram_result_text(None, report, 'failed')
        self.assertIn(report, bubble)

    def test_failed_report_keeps_observed_payments_before_the_tried_cutoff_and_in_the_transcript(self):
        from personal_agent.conversation_projection import TERMINAL_FAILED_HEADER

        def run(tools):
            for index in range(7):
                bridge_step(tools.capabilities.record, 'browser_read', host=f'read-{index}.example.test')
            for index in range(2):
                evidence = {'kind': 'api-slot', 'identity': f'fixture-slot-{index}', 'operation': 'POST',
                            'effect': 'payment', 'host': 'dispatch.example.test',
                            'arguments': {'account_id': 'fixture-account', 'amount': 4321987},
                            'response_body': 'fixture-response-only'}
                tools.capabilities.record('api_dispatch', 'observed', json.dumps({'scope': 'api', 'evidence': evidence}))

        self.engine.before = run
        self.engine.fail = [ExecutionError(INVALID_OUTPUT, failure_class='invalid-output', meta=NO_TOOL_CALLS)]
        self.script([plan('codex', 'Try the request.')])
        job, row = self.run_work('요청을 처리해 줘', key='failed-payment-report')
        self.assertEqual(row['status'], 'failed')
        report = row['owner_cause']
        line = '외부 요청 기록: 결제 요청 (dispatch.example.test) 2건 보냄. 반복하기 전에 해당 서비스에서 실제 상태를 확인해 주세요.'
        self.assertIn(line, report)
        self.assertLess(report.index(line), report.index('시도한 단계:'))
        self.assertIn('외 2건', report)
        for private in ('fixture-slot-', 'POST', 'arguments', 'account_id', 'fixture-account', 'amount', '4321987',
                        'response_body', 'fixture-response-only'):
            self.assertNotIn(private, report)
        with self.store.db() as db:
            said = db.execute("SELECT content FROM messages WHERE job_id=? AND role='assistant'", (job,)).fetchone()[0]
        self.assertEqual(said, TERMINAL_FAILED_HEADER + '\n\n' + report)

    def test_failed_report_distinguishes_unresolved_dispatch_claims_in_each_effect_host_group(self):
        job = self.store.enqueue('요청을 처리해 줘', 'failed-dispatch-claim')
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
            for effect, host, status in (('payment', 'dispatch.example.test', 'observed'),
                                         ('payment', 'dispatch.example.test', 'dispatching'),
                                         ('payment', 'dispatch.example.test', 'dispatching'),
                                         ('mutate', 'dispatch.example.test', 'observed'),
                                         ('payment', 'other.example.test', 'observed')):
                detail = {'scope': 'api', 'evidence': {'kind': 'api-slot', 'identity': 'fixture-slot',
                          'operation': 'POST', 'effect': effect, 'host': host}}
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job, 'api_dispatch', status, json.dumps(detail), 2.0))
        report = self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
        for entry in ('결제 요청 (dispatch.example.test) 1건 보냄 · 결제 요청 (dispatch.example.test) 2건 시도 기록, 전송 여부 미확인',
                      '변경 요청 (dispatch.example.test) 1건 보냄', '결제 요청 (other.example.test) 1건 보냄'):
            self.assertIn(entry, report)

    def _report_with_tell_owner(self, key, rows):
        """#928: a failed Work's report from raw ``(tool, status, detail, created)`` rows after the worker failure."""
        job = self.store.enqueue('요청을 처리해 줘', key)
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
            for tool, status, detail, created in rows:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job, tool, status, json.dumps(detail), created))
        return self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)

    def test_failed_report_names_a_message_the_worker_sent_after_the_last_change(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from personal_agent.current_context import resolve_local_timezone
        dispatch = ('api_dispatch', 'observed', {'scope': 'api', 'evidence': {
            'kind': 'api-slot', 'identity': 'fixture-slot', 'operation': 'POST', 'effect': 'payment',
            'host': 'dispatch.example.test'}}, 100.0)
        told_at = 1_800_000_000.0

        def tell(status='succeeded', sent=True, created=told_at):
            return ('tell_owner', status, {'scope': 'subscription-mcp-bridge', 'host_action': 'tell_owner',
                                           'evidence': {'sent': sent, 'channel': 'telegram'}}, created)

        plain = '외부 요청 기록: 결제 요청 (dispatch.example.test) 1건 보냄. 반복하기 전에 해당 서비스에서 실제 상태를 확인해 주세요.'
        when = datetime.fromtimestamp(told_at, ZoneInfo(resolve_local_timezone(self.store))).strftime('%H:%M')
        told = (f'외부 요청 기록: 결제 요청 (dispatch.example.test) 1건 보냄. 작업 AI가 그 뒤 {when}에 따로 알림을 보냈어요. '
                'Still이 직접 확인한 결과는 아니니, 반복하기 전에 그 알림과 해당 서비스의 실제 상태를 확인해 주세요.')
        report = self._report_with_tell_owner('told-after', [dispatch, tell()])
        self.assertIn(told, report)
        self.assertNotIn(plain, report)
        for key, rows in (('told-before', [tell(created=50.0), dispatch]), ('never-told', [dispatch]),
                          ('told-unsent', [dispatch, tell(sent=False)]), ('told-failed', [dispatch, tell(status='failed')])):
            with self.subTest(key=key):
                report = self._report_with_tell_owner(key, rows)
                self.assertIn(plain, report)
                self.assertNotIn('따로 알림을 보냈어요', report)
        with self.subTest('no change, a message alone adds no record line'):
            self.assertNotIn('외부 요청 기록:', self._report_with_tell_owner('told-only', [tell()]) or '')

    def test_failed_report_leaves_an_earlier_works_dispatch_to_that_work(self):
        job = self.store.enqueue('요청을 처리해 줘', 'failed-earlier-dispatch')
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
            for work_id in ('earlier-fixture-work', job):
                detail = {'scope': 'api', 'evidence': {'kind': 'api-slot', 'identity': 'fixture-slot', 'operation': 'POST',
                          'effect': 'payment', 'host': 'dispatch.example.test', 'work_id': work_id}}
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job, 'api_dispatch', 'observed', json.dumps(detail), 2.0))
        report = self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
        self.assertIn('결제 요청 (dispatch.example.test) 1건 보냄.', report)

    def test_failed_report_attributes_retry_api_dispatches_on_the_root_works_rows(self):
        from personal_agent.agent_runtime import external_effect_progress
        earlier = self.store.enqueue('요청을 처리해 줘', 'failed-root-dispatch')
        job = self.store.enqueue('다시 처리해 줘', 'failed-retry-dispatch')
        self.store.link_work_relation(job, earlier, 'retry')
        evidence = {'kind': 'api-slot', 'identity': 'fixture-slot', 'operation': 'POST',
                    'effect': 'payment', 'host': 'dispatch.example.test'}
        own = {**evidence, 'work_id': job}
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
            for row_job, attributed, status in ((earlier, own, 'observed'), (earlier, own, 'dispatching'),
                                               (earlier, evidence, 'observed'), (job, evidence, 'observed'),
                                               (job, {**evidence, 'work_id': earlier}, 'observed')):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (row_job, 'api_dispatch', status, json.dumps({'scope': 'api', 'evidence': attributed}), 2.0))
        self.assertEqual(external_effect_progress(self.store, job, attributed_to=job), ([own, evidence], [own]))
        report = self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
        self.assertIn('결제 요청 (dispatch.example.test) 2건 보냄 · '
                      '결제 요청 (dispatch.example.test) 1건 시도 기록, 전송 여부 미확인.', report)

    def test_failed_report_leaves_an_earlier_works_connector_change_to_that_work(self):
        from personal_agent.agent_runtime import external_effect_progress
        earlier = self.store.enqueue('요청을 처리해 줘', 'failed-earlier-connector')
        job = self.store.enqueue('다시 처리해 줘', 'failed-retry-connector')
        self.store.link_work_relation(job, earlier, 'retry')
        evidence = {'kind': 'owner-mcp', 'identity': 'fixture-connection',
                    'operation': 'fixture_change', 'effect': 'mutate'}
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
            claim = db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (earlier, 'connector_permission', 'allowed', json.dumps({'evidence': evidence}), 2.0)).lastrowid
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (earlier, 'connector_read', 'succeeded', json.dumps({'permission_event': claim, 'effect': 'mutate'}), 3.0))
        self.assertEqual(external_effect_progress(self.store, job), ([evidence], []))
        self.assertEqual(external_effect_progress(self.store, job, attributed_to=job), ([], []))
        report = self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
        self.assertIsNotNone(report)
        self.assertNotIn('외부 요청 기록:', report)

    def test_failed_report_does_not_claim_an_unresolved_connector_request_was_sent(self):
        from personal_agent.messages import msg
        job = self.store.enqueue('요청을 처리해 줘', 'failed-connector-claim')
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
            for status in ('claiming', 'allowed'):
                detail = {'evidence': {'kind': 'owner-mcp', 'identity': 'fixture-connection', 'effect': 'mutate'}}
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job, 'connector_permission', status, json.dumps(detail), 2.0))
        report = self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
        self.assertIn('외부 요청 기록: 변경 요청 2건 시도 기록, 전송 여부 미확인.', report)
        self.assertNotIn('보냄', report)
        for lang, expected in (('ko', '변경 요청 (dispatch.example.test) 2건 시도 기록, 전송 여부 미확인'),
                               ('en', 'Change request (dispatch.example.test): 2 attempted, not confirmed sent'),
                               ('ja', '変更リクエスト (dispatch.example.test): 2件の試行記録、送信の有無は未確認'),
                               ('zh', '更改请求 (dispatch.example.test)：2次尝试记录，是否发送尚未确认')):
            with self.subTest(lang=lang):
                self.assertEqual(msg('quickstart_service.failed_effect_unconfirmed', lang=lang,
                                     effect=msg('quickstart_service.failed_effect_mutate', lang=lang),
                                     host=' (dispatch.example.test)', count=2), expected)

    def test_failed_report_with_only_reads_is_unchanged(self):
        job, row = self.attempt_with(('browser_open', 'read'), plans=[plan('codex', 'Read the page.')])
        before = row['owner_cause']
        self.assertNotIn('외부 요청 기록:', before)
        with self.store.db() as db:
            detail = {'evidence': {'kind': 'owner-mcp', 'identity': 'fixture-reader', 'effect': 'read'}}
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'connector_permission', 'allowed', json.dumps(detail), 2.0))
        self.assertEqual(self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT), before)

    def test_failed_report_includes_observed_connector_changes_without_exposing_identity(self):
        job = self.store.enqueue('요청을 처리해 줘', 'failed-connector-report')
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
            detail = {'evidence': {'kind': 'owner-mcp', 'identity': 'fixture-connection',
                                  'operation': 'fixture_change', 'effect': 'mutate'}}
            claim = db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (job, 'connector_permission', 'allowed', json.dumps(detail), 2.0)).lastrowid
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'connector_read', 'succeeded', json.dumps({'permission_event': claim, 'effect': 'mutate'}), 3.0))
        report = self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
        self.assertIn('외부 요청 기록: 변경 요청 1건 보냄.', report)
        for private in ('fixture-connection', 'fixture_change', 'owner-mcp'):
            self.assertNotIn(private, report)

    def test_an_unobservable_turn_that_only_read_is_not_reported_as_an_executed_change(self):
        """Live 2026-10-28 (Work 655c9aba): a CLI turn cut off at the output cap had only read, yet the
        owner was told an irreversible action had run.  It still stops (C8), and says it could not confirm."""
        from personal_agent.orchestrator import NEXT_TEXT, STOP_EFFECT
        def run(tools):
            if len(self.engine.turns) == 1:
                bridge_step(tools.capabilities.record, 'browser_open', 'read')
        self.engine.before = run
        cut_off = {'tool_calls': [], 'tool_calls_partial': True, 'stream_tail': ['thread.started', 'turn.started']}
        self.engine.fail = [ExecutionError(INVALID_OUTPUT, failure_class='invalid-output', meta=cut_off)]
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
        job, row = self.run_work('알려줘', key='unobserved-read-only')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['next'], last['stop']), ('stop', 'effect'), 'an unobservable turn is never re-delegated')
        self.assertIn(NEXT_TEXT[STOP_EFFECT + ':unknown'], row['owner_cause'])
        self.assertNotIn(NEXT_TEXT[STOP_EFFECT], row['owner_cause'])

    def test_the_report_after_a_state_change_names_the_effect_stop_and_no_retry(self):
        from personal_agent.quickstart_service import FAILED_NEXT_REVIEW
        job, row = self.attempt_with(('browser_open', 'read'), ('browser_click', 'mutate'))
        report = row['owner_cause']
        self.assertIn('브라우저에서 누르기 (page.example.test) 완료', report)
        self.assertIn('바깥의 상태를 바꾼 동작이 기록되어, 같은 일이 두 번 일어나지 않도록 같은 요청을 다시 맡기지 않았습니다.', report)
        self.assertIn('다음 단계 제안: ' + FAILED_NEXT_REVIEW, report)
        self.assertFalse(self.service.safe_retry(row)[0])
        # Without the unmediated-turn gate, the recorded click alone refuses the retry.
        self.assertFalse(self.service.effect_calls({'tool': 'browser_open', 'trace': {'host_action': 'browser_open',
                                                                                     'declared_effect': 'read'}}))
        self.assertTrue(any(self.service.effect_calls(event) for event in self.store.task_events(job)))

    def test_the_next_step_follows_a_typed_need_then_the_retry_gate(self):
        from personal_agent.quickstart_service import FAILED_NEXT_RETRY, FAILED_NEXT_SETUP
        job = self.store.enqueue('알려줘', 'next-step')
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job, 'subscription_engine', 'failed', json.dumps({'error': INVALID_OUTPUT}), 1.0))
        with mock.patch.object(self.service, 'safe_retry', return_value=(True, None)):
            self.assertTrue(self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
                            .endswith('다음 단계 제안: ' + FAILED_NEXT_RETRY))
            with self.store.db() as db:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job, 'calendar_query', 'failed', json.dumps({'host_action': 'calendar_query', 'code': 'needs_setup',
                                                                        'requires': 'connector', 'error': '연결이 필요합니다.'}), 2.0))
            report = self.service.failed_attempt_report(self.store.job(job), INVALID_OUTPUT)
        self.assertTrue(report.endswith('다음 단계 제안: ' + FAILED_NEXT_SETUP))
        self.assertIn('일정 조회: 연결이 필요합니다.', report)
        self.assertIn('일정 조회 실패', report)

    def test_a_malformed_declaration_is_an_effect(self):
        from personal_agent.agent_runtime import page_load_only
        for value in ({'x': 1}, ['read'], 'Read', ' read', None, 1):
            with self.subTest(value=value):
                self.assertFalse(page_load_only('browser_open', {'declared_effect': value}))
        self.assertFalse(page_load_only('browser_click', {'declared_effect': 'read'}))
        self.assertTrue(page_load_only('browser_open', {'declared_effect': 'navigate'}))

    def test_a_worker_failure_before_any_attempt_keeps_the_plain_failure(self):
        # A Work with no recorded worker attempt has nothing observed to report.
        job = self.store.enqueue('알려줘', 'no-attempt')
        self.assertIsNone(self.service.failed_attempt_report(self.store.job(job), 'x'))


class RetryReadIsNotAnEffect(Harness):
    """#787: ``safe_retry`` uses the same page-load rule as re-delegation."""

    def failed_work(self, *events):
        job = self.store.enqueue('다시 해볼 요청', f'retry-{len(events)}-{json.dumps(events)}')
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job,))
            for tool, host_action, declared in events:
                detail = {'host_action': host_action, **({'declared_effect': declared} if declared else {})}
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job, tool, 'succeeded', json.dumps(detail), 1.0))
        return self.store.job(job)

    def test_only_a_declared_page_load_is_replayable(self):
        from personal_agent.quickstart_service import EFFECT_RETRY_REFUSAL
        cases = [((('browser_open', 'browser_open', 'read'),), True),
                 ((('browser_open', 'browser_open', 'navigate'), ('browser_read', 'browser_read', None)), True),
                 # A package tool id aliasing the open keeps the declaration of its host action.
                 ((('package_open', 'browser_open', 'navigate'),), True),
                 ((('browser_open', 'browser_open', None),), False),
                 ((('browser_open', 'browser_open', 'mutate'),), False),
                 ((('browser_open', 'browser_open', 'payment'),), False),
                 ((('browser_open', 'browser_open', 'read'), ('browser_click', 'browser_click', 'read')), False),
                 ((('browser_type', 'browser_type', 'navigate'),), False),
                 # A public id naming the open cannot hide a write behind its host action.
                 ((('browser_open', 'save_note', 'read'),), False)]
        for events, allowed in cases:
            with self.subTest(events=events):
                self.assertEqual(self.service.safe_retry(self.failed_work(*events)),
                                 (True, None) if allowed else (False, EFFECT_RETRY_REFUSAL))

    def test_the_retry_note_lists_only_steps_that_may_have_changed_state(self):
        note = self.service.retry_effect_note(self.failed_work(('browser_open', 'browser_open', 'read'),
                                                               ('browser_click', 'browser_click', 'mutate')))
        self.assertIn('- browser_click', note)
        self.assertNotIn('browser_open', note)
        self.assertIsNone(self.service.retry_effect_note(self.failed_work(('browser_open', 'browser_open', 'navigate'))))


class PlanAsksLocation(unittest.TestCase):
    """#1293: the first plan may ask the owner's position only when the Work can ask it."""

    def orchestration(self, answer, can_ask_location):
        asked = []

        def structured(context, question, schema):
            asked.append((question, schema))
            return decided(answer)
        events = []
        orchestration = Orchestration(ConversationJudgments(FixtureDecisionEngine(structured=structured)),
                                      OrchestrationUnit.catalogue(self), request='갈 만한 곳 찾아줘',
                                      record=lambda status, detail: events.append((status, detail)),
                                      can_ask_location=can_ask_location)
        return orchestration, asked, events

    def test_offered_only_to_a_work_that_can_ask_and_carried_on_the_first_attempt(self):
        answer = {**plan('a', ''), 'ask_location': '  지금 어디 계세요?\n가까운 곳으로 볼게요. ',
                  'location_button': '현재 위치 보내기'}
        orchestration, asked, events = self.orchestration(answer, True)
        attempt = orchestration.first()
        question, schema = asked[0]
        self.assertIn('ask_location', question)
        self.assertEqual(schema['required'][-2:], ['ask_location', 'location_button'])
        self.assertEqual((attempt.ask_location, attempt.location_button),
                         ('지금 어디 계세요? 가까운 곳으로 볼게요.', '현재 위치 보내기'))
        self.assertTrue(events[0][1]['ask_location'])
        # A re-plan never asks: its question and schema do not offer it.
        self.assertFalse(orchestration.can_ask_location)
        self.assertNotIn('ask_location', orchestration._schema(orchestration.catalogue.available())['properties'])

        orchestration, asked, events = self.orchestration(answer, False)
        attempt = orchestration.first()
        question, schema = asked[0]
        self.assertNotIn('ask_location', question)
        self.assertNotIn('ask_location', schema['properties'])
        self.assertEqual((attempt.ask_location, attempt.location_button), ('', ''))
        self.assertNotIn('ask_location', events[0][1])

    def test_an_empty_question_drops_the_label_and_a_non_string_is_refused(self):
        orchestration, _asked, _events = self.orchestration({**plan('b', ''), 'ask_location': '',
                                                             'location_button': 'Share'}, True)
        self.assertEqual((orchestration.first().location_button), '')
        orchestration, _asked, _events = self.orchestration({**plan('b', ''), 'ask_location': True,
                                                             'location_button': ''}, True)
        self.assertEqual(orchestration.first().fallback, 'plan_invalid')


def unit_catalogue():
    """Three workers, one unavailable; a helper importers share without re-running a test class (#2141)."""
    workers = [{'id': 'a', 'kind': 'subscription', 'name': 'A', 'destination': '', 'default': True, 'available': True,
                'reason': '', 'native_search': True, 'browser': False, 'cost': 'c', 'latency': 'l',
                'default_model': '', 'models': ['m1'], 'model_tiers': {'m1': 'lowest-cost'},
                'tools': ['list_notes', 'web_search']},
               {'id': 'b', 'kind': 'api', 'name': 'B', 'destination': '', 'default': False, 'available': True,
                'reason': '', 'native_search': False, 'browser': False, 'cost': 'c', 'latency': 'l',
                'default_model': 'm2', 'models': ['m2'], 'model_tiers': {}, 'tools': ['weather']},
               {'id': 'c', 'kind': 'api', 'name': 'C', 'destination': '', 'default': False, 'available': False,
                'reason': 'no_api_key', 'native_search': False, 'browser': False, 'cost': 'c', 'latency': 'l',
                'default_model': '', 'models': [], 'model_tiers': {}, 'tools': []}]
    return Catalogue(workers, {}, 'a')


class OrchestrationUnit(unittest.TestCase):
    def catalogue(self):
        return unit_catalogue()

    def orchestration(self, answer, **kwargs):
        engine = FixtureDecisionEngine(structured=lambda context, question, schema: answer)
        events = []
        orchestration = Orchestration(ConversationJudgments(engine), self.catalogue(), request='요청',
                                      record=lambda status, detail: events.append((status, detail)), **kwargs)
        return orchestration, events, engine

    def test_validation_is_deterministic(self):
        catalogue = self.catalogue()
        orchestration, _events, _engine = self.orchestration(None)
        # Validation itself is checked over every runnable worker; which are offered is below (#1431).
        candidates = [row for row in catalogue.workers if row['available']]
        self.assertEqual([row['id'] for row in candidates], ['a', 'b'], 'an unavailable worker is never offered')
        ok, _ = orchestration.validate(plan('b', 'g'), candidates, 1)
        self.assertEqual((ok.worker, ok.signature), ('b', ('b', 'm2')))
        # #1495: a model the worker does not list runs the worker's default instead of failing the plan.
        unlisted, _ = orchestration.validate(plan('a', 'g', model='m2'), candidates, 1)
        self.assertEqual((unlisted.worker, unlisted.model), ('a', ''))
        for data, what in ((plan('c', 'g'), 'worker'), (plan('zz', 'g'), 'worker'),
                           ({'worker': 'a'}, 'shape'),
                           ({**plan('a', 'g'), 'brief': {'goal': 'g'}}, 'shape')):
            with self.subTest(what=what):
                self.assertEqual(orchestration.validate(data, candidates, 1), (None, what))
        spent = Orchestration(None, catalogue, request='r', budget=WorkBudget(seconds=10))
        self.assertEqual(spent.validate(plan('a', 'g'), candidates, 1), (None, 'budget'))

    def test_no_plan_or_goal_call_once_the_deadline_is_short(self):
        asked = []
        engine = FixtureDecisionEngine(structured=lambda *a: asked.append('plan'),
                                       judge=lambda *a: asked.append('goal'))
        orchestration = Orchestration(ConversationJudgments(engine), self.catalogue(), request='r',
                                      budget=WorkBudget(seconds=30))
        attempt = orchestration.first()
        self.assertEqual((attempt.fallback, asked), ('budget_short', []))
        self.assertEqual(orchestration.evaluate_answer('answer', 'none'), 'not_judged')
        self.assertEqual(asked, [])

    def test_effort_is_kept_only_when_the_chosen_model_declares_it(self):
        """#1434: a declared effort runs; an undeclared one runs at the model's default; it is part of the signature."""
        catalogue = self.catalogue()
        catalogue.worker('a')['model_efforts'] = {'m1': ['low', 'medium', 'high']}
        orchestration = Orchestration(None, catalogue, request='r')
        candidates = catalogue.available()
        kept, _ = orchestration.validate(plan('a', 'g', model='m1', effort='high'), candidates, 1)
        self.assertEqual((kept.effort, kept.signature), ('high', ('a', 'm1', 'high')))
        dropped, _ = orchestration.validate(plan('a', 'g', model='m1', effort='ultra'), candidates, 1)
        self.assertEqual((dropped.effort, dropped.signature), ('', ('a', 'm1')))
        orchestration.failed.add((dropped.signature, dropped.digest, dropped.context_digest))
        self.assertEqual(orchestration.validate(plan('a', 'g', model='m1'), candidates, 2), (None, 'repeat'))
        again, _ = orchestration.validate(plan('a', 'g', model='m1', effort='high'), candidates, 2)
        self.assertEqual(again.effort, 'high', 'the same model may be retried at a higher effort')
        self.assertIn('m1 (lowest-cost; effort: low/medium/high; observed:', render_catalogue(candidates))
        self.assertIn('effort is "" for the model', QUESTION)

    def test_the_main_ai_is_offered_while_it_can_run(self):
        """#1431 (owner 2026-10-12): the plan varies the Main AI's model, not the vendor."""
        catalogue = self.catalogue()
        self.assertEqual([row['id'] for row in catalogue.available()], ['a'])
        catalogue.unrunnable.add('a')
        self.assertEqual([row['id'] for row in catalogue.available()], ['a', 'b'], 'its own run failed: the others are offered too')
        catalogue = self.catalogue()
        catalogue.worker('a')['available'] = False
        self.assertEqual([row['id'] for row in catalogue.available()], ['b'], 'unavailable: the others are offered')
        workers = [dict(row, default=False) for row in self.catalogue().workers]
        self.assertEqual([row['id'] for row in Catalogue(workers, {}, '').available()], ['a', 'b'],
                         'with no Main AI among them every available worker is offered')

    def test_the_question_and_catalogue_name_no_request(self):
        offered = [row for row in self.catalogue().workers if row['available']]
        rendered = render_catalogue(offered)
        self.assertIn('tools: list_notes, web_search', rendered)
        self.assertIn('m1 (lowest-cost; observed:', rendered)
        schema = plan_schema(offered)
        self.assertEqual(schema['properties']['worker']['enum'], ['a', 'b'])
        self.assertEqual(set(schema['required']), set(schema['properties']))
        self.assertEqual(set(schema['properties']['brief']['required']), set(schema['properties']['brief']['properties']))
        self.assertIn('except for the direct reply below, you delegate the work', QUESTION)

    def test_the_plan_context_carries_the_request_whole_and_bounds_the_rest(self):
        request = '긴 요청 ' * 2000
        seen = []
        engine = FixtureDecisionEngine(structured=lambda context, question, schema: seen.append(context))
        orchestration = Orchestration(ConversationJudgments(engine), self.catalogue(), request=request,
                                      conversation='x' * (CONVERSATION_CHARS + 9000))
        orchestration.first()
        [context] = seen
        self.assertEqual(context.facts['owner_request'], request)
        self.assertEqual(len(context.facts['recent_conversation']), CONVERSATION_CHARS)
        self.assertFalse(context.too_large())

    def test_attempts_history_is_bounded(self):
        orchestration, _events, _engine = self.orchestration(None)
        orchestration.orchestrated = True
        for n in range(3):
            orchestration.history.append((Attempt(n + 1, 'a', notes='g' * 500, planned=True), 'not_reached', 'y' * 900, 'z' * 900))
        self.assertLessEqual(len(orchestration._attempts_text()), ATTEMPTS_CHARS)


class DecisionLayerStructured(unittest.TestCase):
    def test_model_engine_answers_one_structured_object_and_audits_no_content(self):
        audits = []

        class Adapter:
            def tool_turn(self, config, key, messages, tools, **kwargs):
                self.tools = tools
                arguments = {'worker': 'a', 'secret_text': 'owner words', 'confidence': 0.8}
                return {'tool_calls': [{'function': {'name': 'decide', 'arguments': json.dumps(arguments)}}]}, 'm'
        adapter = Adapter()
        engine = ModelDecisionEngine(adapter, lambda: ({'provider': 'openai', 'endpoint': 'https://api.openai.com/v1',
                                                        'model': 'gpt-4o-mini'}, 'k'), audit=audits.append)
        schema = {'type': 'object', 'properties': {'worker': {'type': 'string'}, 'secret_text': {'type': 'string'}},
                  'required': ['worker', 'secret_text']}
        decision = engine.structured(DecisionContext('p', {'f': 'v'}), 'q', schema)
        self.assertEqual(decision.outcome, OUTCOME_DECIDED)
        self.assertEqual(decision.data, {'worker': 'a', 'secret_text': 'owner words'})
        declared = adapter.tools[0]['function']['parameters']
        self.assertEqual(declared['required'], ['worker', 'secret_text', 'confidence'])
        self.assertFalse(declared['additionalProperties'])
        self.assertIsNone(audits[0]['answer'])
        self.assertNotIn('owner words', json.dumps(audits))
        self.assertEqual(DecisionPolicy().structured(decision), {'worker': 'a', 'secret_text': 'owner words'})
        bad = engine.structured(DecisionContext('p', {}), 'q', schema, valid=lambda data: False)
        self.assertEqual(bad.outcome, OUTCOME_MALFORMED)

    def test_engines_without_a_structured_answer_say_so(self):
        for engine in (UnavailableDecisionEngine(), JevDecisionEngine(lambda: 'k'), FixtureDecisionEngine(),
                       RoutedDecisionEngine(lambda: UnavailableDecisionEngine())):
            with self.subTest(engine=type(engine).__name__):
                decision = engine.structured(DecisionContext('p', {}), 'q', {'type': 'object', 'properties': {}})
                self.assertEqual(decision.outcome, OUTCOME_UNAVAILABLE)
                self.assertIsNone(DecisionPolicy().structured(decision))
        self.assertEqual(UnavailableDecisionEngine().structured(DecisionContext('p', {}), 'q', {}).confidence.engine,
                         STRUCTURED_UNSUPPORTED)
        self.assertEqual(FixtureDecisionEngine().asked, [], 'an unscripted fixture records no structured call')

    def test_audit_record_of_a_structured_answer_is_content_free(self):
        record = audit_record(DecisionContext('p', {}), 'structured', OUTCOME_DECIDED, {'goal': 'owner text'},
                              fixture_confidence(), 1.0)
        self.assertIsNone(record['answer'])


class TurnContextBrief(unittest.TestCase):
    def test_brief_is_its_own_section_before_the_request(self):
        context = turn_context([{'role': 'user', 'content': 'the request'}], 'cli', brief='a note')
        text = render_turn_prompt(context)
        self.assertLess(text.index('# Orchestration notes'), text.index('# Current request'))
        self.assertIn('never replace or narrow the owner\'s request', text)
        self.assertTrue(text.endswith('# Current request\nthe request'))
        self.assertNotIn('brief', turn_context([{'role': 'user', 'content': 'r'}], 'cli'))




class LiveContinuationEvidence(Harness):
    """#1375: regressions from real short requests, independent of the service."""

    def test_bookkeeping_and_refused_read_click_allow_another_attempt(self):
        def work(tools):
            record = tools.capabilities.record
            record('conversation_continuity', 'succeeded', json.dumps({'relation': 'followup'}))
            record('browser_click', 'running', json.dumps({'host_action': 'browser_click', 'declared_effect': 'read'}))
            record('browser_click', 'failed', json.dumps({'host_action': 'browser_click', 'declared_effect': 'read',
                                                        'code': 'target_unavailable', 'effect': 'none'}))
        self.engine.before = work
        self.engine.answers = ['아직 연결되지 않아 조회하지 못했습니다.', 'usable path answer']
        self.script([plan('codex', 'Read the account.'), plan('codex', 'Find a usable path.', model='gpt-5.6-terra')],
                    goals=[False])
        job, row = self.run_work('내 계정의 현재 내역 알려줘')
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next'], first['stop']), ('not_reached', 'redelegate', None))
        self.assertEqual(row['response'], 'usable path answer')

    def test_a_known_effect_does_not_exempt_a_limitation_answer_from_judgment(self):
        def work(tools):
            tools.capabilities.record('browser_click', 'succeeded', json.dumps({'host_action': 'browser_click'}))
        self.engine.before = work
        self.engine.answers = ['조회하지 못했습니다.']
        self.script([plan('codex', 'Read the account.'), plan('openai', 'Other path.')], goals=[False])
        job, row = self.run_work('내 계정의 현재 내역 알려줘')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['outcome'], last['stop']), ('not_reached', 'effect'))
        self.assertEqual(len(self.engine.turns), 1, 'judgment cannot authorize replay')
        self.assertNotEqual(row['status'], 'succeeded')

    def test_unobserved_host_action_never_becomes_success(self):
        """#2189: the judgment is asked and recorded; the action Still did not observe keeps the Work partial."""
        from personal_agent.agent_runtime import CLI_ACTIONS_UNOBSERVED, GOAL_UNJUDGED
        self.engine.meta = reported([{'type': 'command_execution', 'name': 'command_execution', 'status': 'completed'}])
        self.script([plan('codex', 'Read the account.')], goals=[True])
        job, row = self.run_work('내 계정의 현재 내역 알려줘')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['outcome'], 'reached')
        self.assertEqual(self.goals, [])
        self.assertEqual((row['goal_outcome'], row['status']), ('reached', 'partial'))
        self.assertIn(CLI_ACTIONS_UNOBSERVED, row['owner_cause'])
        self.assertNotIn(GOAL_UNJUDGED, row['owner_cause'])


def goal_step(tools, action, status, **detail):
    tools.capabilities.record(action, status, json.dumps({'host_action': action, **detail}))


class GoalDecidesOutcome(Harness):
    """#752: the goal judgment decides a CLI Work's outcome, not its intermediate steps."""

    step = staticmethod(goal_step)

    def test_a_reached_goal_after_an_effect_succeeds_despite_step_failures(self):
        def work(tools):
            self.step(tools, 'browser_open', 'succeeded', evidence={'qualifiers': ['truncated']})
            # #630: the click that succeeded is the same invocation (equal recorded arguments).
            clicked = {'target': '2', 'effect': 'mutate'}
            self.step(tools, 'browser_click', 'failed', code='target_not_found', effect='none', error='없음. 목록: 1 · 2',
                      arguments=clicked)
            self.step(tools, 'browser_click', 'succeeded', evidence={}, arguments=clicked)
            self.step(tools, 'weather', 'failed', code='transient_failure')
        self.engine.before = work
        self.engine.answers = ['추천 상품 네 가지와 링크입니다.']
        self.script([plan('codex', 'Answer.'), plan('openai', 'Other path.')], goals=[True])
        job, row = self.run_work('어디서 살 수 있을까?')
        self.assertEqual(len(self.engine.turns), 1, 'no re-delegation after an effect')
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['outcome'], last['stop']), ('reached', 'reached'))
        self.assertEqual(row['status'], 'succeeded')
        self.assertFalse(row['owner_cause'])
        self.assertEqual(row['response'], '추천 상품 네 가지와 링크입니다.')

    def test_a_goal_not_shown_after_an_effect_stays_short(self):
        def work(tools):
            self.step(tools, 'browser_click', 'succeeded', evidence={})
            self.step(tools, 'weather', 'failed', code='transient_failure')
        self.engine.before = work
        self.script([plan('codex', 'Answer.')], goals=[False])
        job, row = self.run_work('해줘')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['stop'], 'effect')
        self.assertEqual(row['status'], 'partial')

    def test_an_unknown_effect_is_never_judged(self):
        def work(tools):
            self.step(tools, 'browser_click', 'failed', code='tool_incomplete', effect='unknown')
        self.engine.before = work
        self.script([plan('codex', 'Answer.')], goals=[True])
        job, row = self.run_work('해줘')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['outcome'], 'not_judged')
        self.assertEqual(self.goals, [True], 'no goal judgment was asked')
        self.assertNotEqual(row['status'], 'succeeded')

    def test_a_reached_verdict_never_outranks_a_failed_state_changing_action(self):
        """#752 review: a refused click or write with no later success keeps the Work short."""
        for code in ('approval_required', 'tool_failed'):
            with self.subTest(code=code):
                def work(tools, code=code):
                    self.step(tools, 'browser_click', 'succeeded', evidence={})
                    self.step(tools, 'browser_type', 'failed', code=code, effect='none')
                    self.step(tools, 'browser_read', 'succeeded', evidence={})
                self.engine.before = work
                self.script([plan('codex', 'Answer.')], goals=[True])
                job, row = self.run_work('주문해줘', key=f'short-{code}')
                self.assertEqual(self.events(job, 'evaluated')[-1][1]['outcome'], 'reached')
                self.assertEqual(row['status'], 'partial')

    def test_a_pending_browser_approval_blocks_the_upgrade(self):
        from personal_agent.quickstart_service import BROWSER_REQUESTS_KEY
        def work(tools):
            self.step(tools, 'browser_click', 'succeeded', evidence={})
            self.step(tools, 'weather', 'failed', code='transient_failure')
            self.store.put(BROWSER_REQUESTS_KEY, {tools.capabilities.job_id: {'state': 'requested', 'action': 'browser_click'}})
        self.engine.before = work
        self.script([plan('codex', 'Answer.')], goals=[True])
        _job, row = self.run_work('결제해줘')
        self.assertEqual(row['status'], 'partial', 'approving the step must still resume this Work (C14)')

    def test_a_reached_goal_is_not_demoted_by_a_login_page_and_asks_no_login(self):
        from personal_agent.quickstart_service import BROWSER_LOGINS_KEY
        def work(tools):
            self.step(tools, 'browser_open', 'succeeded', evidence={'state': 'login_required'})
            self.store.put(BROWSER_LOGINS_KEY, {tools.capabilities.job_id: {
                'work_id': tools.capabilities.job_id, 'url': 'https://login.test/', 'host': 'login.test',
                'state': 'requested', 'requested_at': 1.0}})
            self.step(tools, 'weather', 'failed', code='transient_failure')
        self.engine.before = work
        self.script([plan('codex', 'Answer.')], goals=[True])
        with mock.patch.object(self.service, 'offer_browser_login') as offer:
            job, row = self.run_work('찾아줘')
        self.assertEqual(row['status'], 'succeeded')
        offer.assert_not_called()


    def test_a_sign_in_the_ai_asked_for_is_offered_even_when_the_goal_was_reached(self):
        """#978 (live 2026-10-02): the AI called browser_sign_in and told the owner to sign in; the
        goal judgment said reached, and no window or phone link ever came.  An explicit request is offered."""
        from personal_agent.quickstart_service import BROWSER_LOGINS_KEY
        def work(tools):
            self.step(tools, 'browser_sign_in', 'succeeded', evidence={'state': 'login_required'})
            self.store.put(BROWSER_LOGINS_KEY, {tools.capabilities.job_id: {
                'work_id': tools.capabilities.job_id, 'url': 'https://login.test/', 'host': 'login.test',
                'state': 'requested', 'requested_at': 1.0, 'explicit': True}})
        self.engine.before = work
        self.script([plan('codex', 'Answer.')], goals=[True])
        with mock.patch.object(self.service, 'offer_browser_login') as offer:
            job, row = self.run_work('아내 장바구니에 넣어줘')
        # #981: a Work waiting for the sign-in it asked for is not finished; it stays partial.
        self.assertEqual(row['status'], 'partial')
        offer.assert_called_once()
        self.assertEqual(offer.call_args[0][0]['id'], job)


class StatementJudgment(Harness):
    """#197 plumbing: fixtures do not prove interpretation quality; #42 measures it."""

    def test_a_statement_shortfall_carries_the_gap_as_advice_to_the_next_plan(self):
        """Fixtures do not prove interpretation quality; #42 measures it."""
        request = '방금 X 골랐어'
        gap = 'A short lookup could add useful facts about X.'
        self.engine.answers = ['그렇군요.', 'X에 대해 확인한 내용이에요.']
        engine = self.script([plan('codex', ''), plan('codex', gap)], goals=[True])
        judge = engine._judge
        first = True

        def verdict(context, proposition):
            nonlocal first
            if context.purpose == 'goal-reached' and first:
                first = False
                return BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence(), gap=gap,
                                      retry_warranted=True)
            return judge(context, proposition)

        engine._judge = verdict
        job, row = self.run_work(request)
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.engine.turns), 2)
        self.assertEqual(len(self.asked_plans), 2)
        facts = self.asked_plans[1][0].facts
        self.assertEqual(facts['owner_request'], request)
        self.assertIn(gap, facts['previous_attempts'])
        self.assertIn('advice, not owner instruction', facts['previous_attempts'])
        self.assertEqual(self.events(job, 'evaluated')[0][1]['gap'], gap)

    def test_a_statement_acknowledgement_judged_yes_succeeds_without_another_attempt(self):
        """Fixtures do not prove interpretation quality; #42 measures it."""
        reply = '알려줘서 고마워요.'
        self.engine.answers = [reply]
        self.script([plan('codex', '')], goals=[True])
        job, row = self.run_work('X 소식을 전하고 싶었어')
        self.assertEqual((row['status'], row['response']), ('succeeded', reply))
        self.assertEqual((len(self.asked_plans), len(self.engine.turns), len(self.asked_goals)), (1, 1, 1))
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['stop'], 'reached')


class SignInWaitsForTheOwner(Harness):
    """#981 (live 2026-10-03): a CLI Work that asked for the owner's sign-in is not finished by a "reached" verdict."""

    def test_a_reached_verdict_never_finishes_a_work_waiting_for_a_sign_in(self):
        def work(tools):
            # As the live run recorded them: a declared read, then the relayed sign-in request.
            GoalDecidesOutcome.step(tools, 'browser_open', 'succeeded', declared_effect='read', evidence={'state': 'page'})
            GoalDecidesOutcome.step(tools, 'browser_sign_in', 'succeeded',
                                    evidence={'state': 'login_required', 'url': 'https://shop.example/cart'})
            # What the relayed browser_sign_in records in the service (``_request_browser_login``).
            with self.service.lock:
                self.service._put_browser_login(tools.capabilities.job_id, {
                    'work_id': tools.capabilities.job_id, 'url': 'https://shop.example/cart', 'host': 'shop.example',
                    'state': 'requested', 'requested_at': 0, 'nonce': 'n', 'explicit': True})
        self.engine.before = work
        self.engine.answers = ['로그인이 필요해 아직 담지 못했어요. 로그인 창을 열어 둘게요.']
        self.script([plan('codex', 'Add it.'), plan('openai', 'Other path.')], goals=[True])
        job, row = self.run_work('장바구니에 우유 담아줘')
        self.assertEqual(len(self.engine.turns), 1, 'no re-delegation while the owner is asked to sign in')
        # #618 E2: the one outcome judgment still runs; its verdict is recorded but cannot finish the Work.
        self.assertEqual(len(self.asked_goals), 1)
        evaluated = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((evaluated['outcome'], evaluated['stop'], evaluated.get('judged')), ('owner_needed', 'owner', 'reached'))
        self.assertIn(row['status'], ('failed', 'partial'))
        self.assertNotEqual((self.service._browser_login(job) or {}).get('state'), 'requested',
                            'the login was taken up after the run instead of expiring unseen')


class SignInRefusedStillWaits(Harness):
    """#995 review: a sign-in the worker asked for on a site Still may not sign in to (no login row)."""

    def test_a_refused_sign_in_is_still_not_a_reached_goal(self):
        def work(tools):
            GoalDecidesOutcome.step(tools, 'browser_sign_in', 'succeeded',
                                    evidence={'state': 'login_required', 'url': 'https://shared.example/cart'})
        self.engine.before = work
        self.engine.answers = ['이 사이트는 로그인할 수 없어 아직 담지 못했어요.']
        self.script([plan('codex', 'Add it.'), plan('openai', 'Other path.')], goals=[True])
        job, row = self.run_work('장바구니에 우유 담아줘')
        self.assertIsNone(self.service._browser_login(job), 'no login row was made')
        # #618 E2: judged once, never reached: the stop stays the owner's.
        self.assertEqual(len(self.asked_goals), 1)
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['stop'], 'owner')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertIn(row['status'], ('failed', 'partial'))


class OwnerStateOnTheCliRoute(Harness):
    """#774: the trusted-local CLI turn reaches Memory, preparations and the calendar through the service."""

    def test_a_cli_turn_schedules_a_preparation_through_the_service(self):
        from datetime import datetime, timedelta, timezone
        due = (datetime.now(timezone.utc) + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%S+00:00')
        seen = {}

        def work(tools):
            seen['offered'] = sorted(tools._offered())
            try:
                seen['result'] = tools.call('schedule_preparation', {
                'kind': 'reminder', 'goal': '출발 시간입니다.', 'due': due, 'timezone': 'Asia/Seoul'})
            except Exception as exc:
                seen['result'] = f'{type(exc).__name__}: {exc} {getattr(exc, "code", "")}'
        self.engine.before = work
        self.script([plan('codex', 'Remind the owner.')], goals=[True])
        job, _row = self.run_work('오후 4시 반에 출발하라고 알려줘')
        # A native-search turn offers the relayed writes and, since #826, the private reads too.
        for name in ('schedule_preparation', 'calendar_query'):
            self.assertIn(name, seen['offered'])
        with self.store.db() as db:
            rows = db.execute('SELECT goal_text,state FROM preparations').fetchall()
        self.assertEqual([row['goal_text'] for row in rows], ['출발 시간입니다.'], seen.get('result'))

    def test_a_cli_memory_write_is_saved_at_once_on_the_relayed_path(self):
        """#918 slice (a): the owner's CLI worker saves directly, attributed to the Work; no candidate, no ask."""
        self.engine.before = lambda tools: tools.call('save_memory', {'memory_key': 'profile.place.home',
                                                                      'content': '성남 백현동'})
        self.script([plan('codex', 'Answer.')], goals=[True])
        job, _row = self.run_work('백현동에서 출발해')
        with self.store.db() as db:
            memories = db.execute("SELECT content,state,work_key FROM memories").fetchall()
            candidates = db.execute('SELECT count(*) FROM memory_candidates').fetchone()[0]
        self.assertEqual([(row['content'], row['state']) for row in memories], [('성남 백현동', 'current')])
        self.assertEqual(memories[0]['work_key'], self.store._work_binding(job))
        self.assertEqual(candidates, 0)

    def test_the_request_sentence_is_refused_at_the_save_boundary(self):
        """#846: a worker that saves the owner's wish sentence as a value makes no candidate at all."""
        request = '값이  내려가면 알려줘.'
        results = []
        self.engine.before = lambda tools: results.append(tools.call('save_memory', {
            'memory_key': 'profile.wish', 'content': ' 값이 내려가면 알려줘. '}))
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work(request)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM memories').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT count(*) FROM memory_candidates').fetchone()[0], 0)
        self.assertIn('value-is-the-request', json.dumps(results))


class HostRelayRouting(unittest.TestCase):
    """#774: the relay serves browser and owner-state tools, and nothing else."""

    def test_the_relay_forwards_owner_state_calls_and_refuses_others(self):
        from personal_agent.cli_browser_relay import BrowserRelay, RelayClient

        class Tools:
            def __init__(self):
                self.calls = []
                self.capabilities = type('C', (), {'tools': {
                    'schedule_preparation': {'host_action': 'schedule_preparation'},
                    'save_memory': {'host_action': 'save_memory'},
                    'web_search': {'host_action': 'web_search'}}})()

            def call(self, name, arguments):
                self.calls.append(name)
                return {'ok': name}
        tools = Tools()
        relay = BrowserRelay(tools)
        try:
            client = RelayClient(relay.address)
            self.assertEqual(client.call('schedule_preparation', {'kind': 'reminder'}), {'ok': 'schedule_preparation'})
            self.assertEqual(client.call('save_memory', {'memory_key': 'k', 'content': 'v'}), {'ok': 'save_memory'})
            with self.assertRaises(Exception):
                client.call('web_search', {'query': 'x'})
            self.assertEqual(tools.calls, ['schedule_preparation', 'save_memory'])
        finally:
            relay.close()

    def test_the_bridge_facade_forwards_owner_state_calls_to_the_relay(self):
        from personal_agent.bounded_execution import AgentOSMcpTools

        class Relay:
            def __init__(self):
                self.calls = []

            def call(self, name, arguments):
                self.calls.append(name)
                return {'relayed': name}

        class Capabilities:
            tools = {'save_memory': {'host_action': 'save_memory'}}

            def definitions(self):
                return [{'function': {'name': 'save_memory', 'parameters': {
                    'type': 'object', 'properties': {'memory_key': {'type': 'string'}, 'content': {'type': 'string'}},
                    'required': ['memory_key', 'content'], 'additionalProperties': False}}}]

            def execute(self, name, arguments):
                raise AssertionError('an owner-state call must not run in the bridge')
        facade = AgentOSMcpTools(Capabilities())
        facade.relay = Relay()
        self.assertEqual(facade.call('save_memory', {'memory_key': 'k', 'content': 'v'}), {'relayed': 'save_memory'})
        self.assertEqual(facade.relay.calls, ['save_memory'])


class RelayAuthority(Harness):
    """#774 review: the relay grants nothing beyond the turn's own offered set."""

    def test_a_direct_relay_call_to_a_tool_the_turn_does_not_offer_is_refused_by_the_service(self):
        from personal_agent.cli_browser_relay import BrowserRelay, RelayClient
        seen = {}

        def work(tools):
            # No browser profile is available, so the browser tools are not offered this turn (#826:
            # the private reads now are).  The CLI can read the relay key, so it tries the socket
            # directly; the service-side facade refuses it.
            relay = BrowserRelay(tools)
            try:
                try:
                    RelayClient(relay.address).call('browser_open', {'url': 'https://example.com/', 'effect': 'read'})
                    seen['result'] = 'ran'
                except Exception as exc:
                    seen['result'] = type(exc).__name__
            finally:
                relay.close()
        self.engine.before = work
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work('알려줘')
        self.assertTrue(self.engine.turns[0]['native_search'])
        self.assertNotIn('browser_open', self.engine.turns[0]['offered'])
        self.assertEqual(seen['result'], 'ExecutionError')

    def test_a_relayed_owner_state_result_reaches_the_service_memo(self):
        """The CLI route's connector park reads the same typed result the direct route's memo holds."""
        from personal_agent.cli_browser_relay import BrowserRelay, RelayClient
        needs = {'needs_setup': True, 'requires': 'google-calendar'}

        class Tools:
            def __init__(self):
                self.capabilities = type('C', (), {'tools': {'calendar_query': {'host_action': 'calendar_query'}},
                                                   'memo': {}})()

            def call(self, name, arguments):
                return needs
        tools = Tools()
        relay = BrowserRelay(tools)
        try:
            RelayClient(relay.address).call('calendar_query', {'start': 's', 'end': 'e', 'timezone': 'Asia/Seoul'})
        finally:
            relay.close()
        self.assertEqual(list(tools.capabilities.memo.values()), [needs])
        # The service's own park decision reads it (#606 T5 logic, unchanged).
        self.service.connector_handoff = type('H', (), {'known': staticmethod(lambda cid: cid == 'google-calendar')})()
        self.service.may_continue = lambda job_id, purpose, **_: (True, None)
        self.assertEqual(self.service.connector_read_need(tools.capabilities, 'job'), 'google-calendar')


class SecretaryStandard(Harness):
    """#767, #820: worker guidance holds answers to the secretary standard; the outcome judgment reads the reply."""

    def test_the_outcome_judgment_reads_no_plan_criteria(self):
        """#820: nothing the plan wrote is part of the outcome judgment."""
        self.script([plan('codex', 'Name options with current facts.')], goals=[True])
        self.run_work('추천해줘')
        [context] = self.asked_goals
        self.assertNotIn('completion_criteria', context.facts)
        self.assertNotIn('Name options', json.dumps(context.facts, ensure_ascii=False))
        self.assertEqual(context.facts['owner_request'], '추천해줘')
        # #829: the judgment sees the owner model the worker was given.
        self.assertIn('owner_profile:', context.facts['owner_context'])
        self.assertIn('current_context:', context.facts['owner_context'])

    def test_the_watch_and_memory_tool_descriptions_state_the_standing_wish_default(self):
        """#846: the tool text carries the default cadence and the value-not-request rule, with no task names."""
        from personal_agent.agent_runtime import DEFINITIONS, PROFILE_KEY_GUIDANCE, model_facing_text
        from test_no_scenario_code import scenario_tokens
        by_name = {tool['function']['name']: model_facing_text(tool['function']) for tool in DEFINITIONS}
        for text in (by_name['schedule_preparation'],):
            self.assertIn('about three checks a day', text)
            self.assertIn('every_minutes around 360 to 480', text)
            self.assertIn('hourly or closer only when the owner asks for it or the deadline is within hours', text)
            self.assertIn('never save the request sentence with save_memory', text)
            self.assertIn('After an invalid_window result, correct and retry that same bounded watch', text)
            self.assertIn('never replace it with separately dated one-shot or daily preparations', text)
            self.assertEqual(scenario_tokens(text), [])
        self.assertIn('A value is a fact about the owner, never the request itself', by_name['save_memory'])
        # PROFILE_KEY_GUIDANCE is pre-existing key text; the save_memory sentence itself names no task.
        self.assertEqual(scenario_tokens(by_name['save_memory'].replace(PROFILE_KEY_GUIDANCE, '')), [])

    def test_the_worker_guidance_and_the_judgment_state_the_standard(self):
        from personal_agent.agent_runtime import API_TOOL_GUIDANCE, CLI_TOOL_GUIDANCE, CORE_INSTRUCTIONS
        from personal_agent.conversation_handoff import GOAL_REACHED_PROPOSITION
        self.assertIn("specific, actionable options fitted to the owner's situation", CORE_INSTRUCTIONS)
        self.assertIn('look them up and cite the sources', CORE_INSTRUCTIONS)
        # #1423: an answer may carry a guide the owner can follow along with, judged by the worker
        # (#1508: stated for any request, not only a how-to one).
        self.assertIn('Link a step-by-step guide (page or video) next to the step it helps', CORE_INSTRUCTIONS)
        self.assertIn('only links a lookup returned', CORE_INSTRUCTIONS)
        for guidance in (API_TOOL_GUIDANCE, CLI_TOOL_GUIDANCE):
            self.assertIn('ordinary conversation that needs no current facts', guidance)
        # #846, #755: a standing wish is set up as a watch; #1508: its method and cadence are stated once,
        # in the schedule_preparation description, not repeated in the core prompt.
        from personal_agent.agent_runtime import DEFINITIONS, model_facing_text
        [preparation] = [tool['function'] for tool in DEFINITIONS if tool['function']['name'] == 'schedule_preparation']
        self.assertIn('about three checks a day', model_facing_text(preparation))
        self.assertNotIn('about three checks a day', CORE_INSTRUCTIONS)
        self.assertNotIn('every_minutes', CORE_INSTRUCTIONS)
        self.assertIn('never the request sentence itself', CORE_INSTRUCTIONS)
        # #923: no invented title for the owner; no offer the assistant cannot carry out.
        self.assertIn('without a title or honorific unless they asked for one', CORE_INSTRUCTIONS)
        self.assertIn('never inherit one only earlier replies used', CORE_INSTRUCTIONS)
        self.assertIn('only what you can carry out with your tools', CORE_INSTRUCTIONS)
        self.assertIn('capable assistant who knows them', GOAL_REACHED_PROPOSITION)
        self.assertIn('read in the light of the recent conversation', GOAL_REACHED_PROPOSITION)
        self.assertIn('the reply\'s own claims are not evidence', GOAL_REACHED_PROPOSITION)
        # #829: evidence stays strict for action claims; a current fact may be sourced or flagged instead.
        self.assertIn('claims an action the observations do not show', GOAL_REACHED_PROPOSITION)
        self.assertIn('counts only when that source appears in the observations', GOAL_REACHED_PROPOSITION)
        self.assertIn('not whether it is perfect', GOAL_REACHED_PROPOSITION)
        self.assertNotIn('when it is unclear', GOAL_REACHED_PROPOSITION)
        # #876: when the message asks, offering to look something up with no attempt observed is not an answer.
        self.assertIn('when the message asks about something or asks for something to be done', GOAL_REACHED_PROPOSITION)
        self.assertIn('offers to look it up, check it or do it', GOAL_REACHED_PROPOSITION)
        self.assertIn('when the observations show no attempt to find it', GOAL_REACHED_PROPOSITION)

    def test_the_guidance_puts_the_source_next_to_a_looked_up_fact_and_sets_up_a_watch_despite_an_assumable_detail(self):
        """#854: a looked-up changing fact carries its link or is called unsourced; an assumable missing detail never
        blocks a watch (#406: only one that decides what is checked is asked first)."""
        from personal_agent.agent_runtime import (CLI_NATIVE_SEARCH_GUIDANCE, CORE_INSTRUCTIONS, DEFINITIONS,
                                                  model_facing_text)
        from test_no_scenario_code import scenario_tokens
        self.assertIn('put the source link right next to it in the answer', CORE_INSTRUCTIONS)
        self.assertIn('if the lookup returned no link, say briefly that the fact is unsourced rather than presenting it as checked',
                      CORE_INSTRUCTIONS)
        self.assertIn('next to the facts they support; if it returned no URL for a fact, say so', CLI_NATIVE_SEARCH_GUIDANCE)
        # #1419: a page the CLI's own search could not open or show is read with the recorded browser tools first.
        self.assertIn('open and read that page with the agentos browser tools where offered', CLI_NATIVE_SEARCH_GUIDANCE)
        self.assertIn('before saying it could not be checked', CLI_NATIVE_SEARCH_GUIDANCE)
        by_name = {tool['function']['name']: model_facing_text(tool['function']) for tool in DEFINITIONS}
        for text in (by_name['schedule_preparation'],):
            self.assertIn('set up the watch with that assumption', text)
            self.assertIn('the owner can change or cancel it', text)
            self.assertIn('Ask one question first only when the missing detail decides what is checked '
                          '(which date, which item) and only the owner can give it', text)
        for text in (CORE_INSTRUCTIONS, CLI_NATIVE_SEARCH_GUIDANCE, by_name['schedule_preparation']):
            self.assertEqual(scenario_tokens(text), [])

    def test_the_guidance_links_only_pages_the_owner_can_open(self):
        """#929: an API endpoint is never an owner-facing link; an observed account record is the source."""
        from personal_agent.agent_runtime import CORE_INSTRUCTIONS
        from test_no_scenario_code import scenario_tokens
        self.assertIn('Link only pages the owner can open, never API URLs', CORE_INSTRUCTIONS)
        self.assertIn('cite account reads by item and time, changes by where they show', CORE_INSTRUCTIONS)
        self.assertEqual(scenario_tokens(CORE_INSTRUCTIONS), [])

    def test_preparation_guidance_acts_then_tells_without_a_setup_question(self):
        """#755: exported tool guidance matches #717 without changing proposal/run boundaries."""
        from personal_agent.agent_runtime import DEFINITIONS, model_facing_text
        [tool] = [t['function'] for t in DEFINITIONS if t['function']['name'] == 'schedule_preparation']
        text = model_facing_text(tool)
        for stale in ('propose one kind prepare watch', 'ask in the same reply',
                      'asking whether to set it up', 'reads and accepts'):
            self.assertNotIn(stale, text)
        self.assertIn('when it runs, how the owner hears and that it can be cancelled', text)
        self.assertIn('choose a reasonable missing time', text)
        self.assertIn('Ask one question only for a decisive detail the owner must supply', text)
        self.assertIn('Claim it is scheduled only after the tool confirms it', text)
        offer = tool['parameters']['properties']['offer']['description']
        self.assertIn('state what is set up and that it can be cancelled', offer)
        self.assertIn('describe what would run after acceptance without claiming it is set up', offer)
        self.assertIn('Ask nothing', offer)

    def test_a_tool_less_direct_reply_gets_the_one_judgment_and_stays_on_the_main_ai_when_short(self):
        """#820 review P1: a direct run that asked no judgment (no external tool) is judged once, like a CLI attempt.

        #1431: with the API route as the Main AI, a re-plan cannot move the Work to another vendor.
        """
        self.use_main('openai')
        # run_agent's own execution check (#606) asks the model once more; it answers the same.
        self.transport.answers = ['일반적인 조언입니다.', '일반적인 조언입니다.']
        self.script([plan('openai', 'Name options.'), plan('codex', 'Look them up.')], goals=[False, True])
        job, row = self.run_work('추천해줘')
        evaluated = [detail for _status, detail in self.events(job, 'evaluated')]
        self.assertEqual([(row['outcome'], row['next']) for row in evaluated], [('not_reached', 'stop')])
        self.assertEqual(self.engine.turns, [], 'the CLI was not chosen over the Main AI')
        self.assertEqual(set(self.asked_plans[1][2]['properties']['worker']['enum']), {'openai'})
        self.assertNotEqual(row['status'], 'succeeded')
        self.assertEqual(self.asked_goals[0].facts['reply'], '일반적인 조언입니다.')
        self.assertNotIn('completion_criteria', self.asked_goals[0].facts)

    def test_a_tool_less_direct_reply_is_kept_when_the_judgment_is_unavailable(self):
        self.use_main('openai')
        self.transport.answers = ['답입니다.', '답입니다.']
        self.script([plan('openai', 'Answer.')], goals=[])
        job, row = self.run_work('질문')
        self.assertEqual(self.events(job, 'evaluated')[-1][1]['outcome'], 'reached')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['response'], '답입니다.')

    def test_the_outcome_judgment_reads_a_long_reply_whole(self):
        """#820 review P2: no claim in a long reply is hidden from the one judgment."""
        reply = '앞부분. ' + '가' * 5000 + ' 중간에 예약을 완료했습니다. ' + '나' * 5000 + ' 끝부분.'
        self.engine.answers = [reply]
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work('알려줘')
        self.assertEqual(self.asked_goals[0].facts['reply'], reply)
        self.assertFalse(self.asked_goals[0].too_large())

    def test_an_owner_request_not_to_look_things_up_is_honoured_by_the_standard(self):
        from personal_agent.agent_runtime import CORE_INSTRUCTIONS
        self.assertIn('unless the owner asked you not to', CORE_INSTRUCTIONS)
        self.assertIn('never tell the worker to skip looking something up', QUESTION)


class StreamDiagnostics(unittest.TestCase):
    def test_the_end_of_a_codex_stream_is_recorded_without_content(self):
        from personal_agent.bounded_execution import cli_metadata
        raw = '\n'.join(json.dumps(line) for line in (
            {'type': 'thread.started'}, {'type': 'item.started', 'item': {'type': 'mcp_tool_call', 'tool': 'browser_open'}},
            {'type': 'error', 'message': 'stream disconnected before completion'},
            {'type': 'turn.failed', 'error': {'message': 'model   stream ended'}}))
        meta = cli_metadata('codex', raw)
        self.assertEqual(meta['stream_tail'], ['thread.started', 'item.started', 'error', 'turn.failed'])
        self.assertEqual(meta['stream_errors'], ['stream disconnected before completion', 'model stream ended'])

class StreamRedaction(unittest.TestCase):
    def test_stream_errors_are_redacted_like_failure_details(self):
        from personal_agent.bounded_execution import cli_metadata
        raw = json.dumps({'type': 'error', 'message': 'bad key sk-proj-ABCDEFGHIJKLMNOPQRSTUVWX1234 \x07 rejected'})
        [error] = cli_metadata('codex', raw)['stream_errors']
        self.assertNotIn('ABCDEFGHIJKLMNOPQRSTUVWX1234', error)



class StreamErrorsInTheTurnRecord(Harness):
    def test_stream_error_preserves_request_text_and_excludes_credentials(self):
        """#792 review: the stored turn record passes the service redaction, not only the pattern pass."""
        self.engine.fail = [ExecutionError('no answer', failure_class='invalid-output',
                                           meta={'stream_errors': [f'rejected: 비밀 요청 문장 그대로 반복 key {OPENAI_KEY}',
                                                                   f'bad key {OPENAI_KEY}']})]
        self.script([plan('codex', 'Answer.')], goals=[True])
        job, _row = self.run_work('비밀 요청 문장 그대로 반복')
        errors = self.store.turn_provenance(job).get('stream_errors')
        self.assertEqual(len(errors or []), 2, 'the errors are recorded, redacted')
        self.assertIn('bad key', errors[1])
        stored = json.dumps(errors, ensure_ascii=False)
        self.assertNotIn(OPENAI_KEY, stored)
        self.assertIn('비밀 요청 문장 그대로 반복', stored)


class OwnerModelAlwaysOn(Harness):
    """#804: the profile and the current-context snapshot reach every worker and the plan call."""

    def setUp(self):
        super().setUp()
        from personal_agent.agent_runtime import MEMORY_OWNER
        from personal_agent.memory_service import MemoryService
        MemoryService(self.store, private_read_sink=MemoryService.NO_EGRESS_GUARD).remember_profile(
            MEMORY_OWNER, 'settings', 'profile.place.work', '판교 사무실')

    def test_saved_voice_preference_reaches_workers_planner_location_and_outcome_note(self):
        from personal_agent.agent_runtime import MEMORY_OWNER
        from personal_agent.memory_service import MemoryService
        from personal_agent.prompt_files import prompt
        preference = '일할 땐 짧게, 힘든 얘기엔 다정하게 말해 줘'
        MemoryService(self.store, private_read_sink=MemoryService.NO_EGRESS_GUARD).remember_profile(
            MEMORY_OWNER, 'settings', VOICE_PREFERENCE_KEY, preference)
        self.script([plan('codex', 'Answer.'), plan('openai', 'Answer.')], goals=[True, True])
        cli_job, _ = self.run_work('안녕')
        cli = self.engine.turns[-1]['prompt']
        self.use_main('openai')
        self.run_work('고마워')
        system = system_text(self.transport.bodies[-1]['input'][0]['content'])
        sent = self.store.turn_provenance(cli_job)
        self.assertEqual(sent['instructions_channel'], 'developer-instructions')
        self.assertIn(preference, cli)
        self.assertNotIn(preference, sent['instructions'])
        self.assertIn(prompt('voice'), sent['instructions'])
        self.assertIn(preference, system)
        self.assertIn(prompt('voice'), system)
        for context, question, _schema in self.asked_plans:
            self.assertIn(preference, context.facts['owner_profile'])
            self.assertIn(prompt('voice'), question)
        self.assertEqual(len(self.asked_goals), 2)
        for context in self.asked_goals:
            self.assertIn(preference, context.facts['owner_context'])

    def test_location_question_generation_keeps_the_shared_voice(self):
        from personal_agent.prompt_files import prompt
        orchestration = Orchestration(self.service.decision_judge, OrchestrationUnit.catalogue(None), request='요청')
        orchestration.can_ask_location = True
        question = orchestration._question()
        self.assertIn('ask_location', question)
        self.assertEqual(question.count(prompt('voice')), 1)
        self.assertNotIn("owner's language and register", question)

    @mock.patch.dict('os.environ', {'TZ': 'Asia/Seoul'})  # #804: a host zone, not the CI's unset UTC
    def test_both_routes_get_the_owner_model_when_the_brief_selects_no_section(self):
        from personal_agent.agent_runtime import CURRENT_CONTEXT_HEADING, PROFILE_HEADING
        self.script([plan('codex', 'Recommend lunch.'), plan('openai', 'Recommend lunch.')],
                    goals=[True])
        self.run_work('점심 추천해줘')
        prompt = self.engine.turns[-1]['prompt']
        self.use_main('openai')  # #1431: the API route runs when it is the Main AI
        self.run_work('저녁 추천해줘')
        system = system_text(self.transport.bodies[0]['input'][0]['content'])
        for text in (prompt, system):
            self.assertIn(PROFILE_HEADING + '\n', text)
            self.assertIn('판교 사무실', text)
            self.assertIn(CURRENT_CONTEXT_HEADING + '\n', text)
            self.assertIn('"local_time":', text, 'the clock, with current context off')
        self.assertEqual(self.engine.turns[-1]['context']['conversation'], [], 'the first turn has no history yet')

    @mock.patch.dict('os.environ', {'TZ': 'Asia/Seoul'})  # #804: a host zone, not the CI's unset UTC
    def test_the_plan_call_reads_the_owner_model_and_selects_only_the_extra_sections(self):
        from personal_agent.skills import SETTINGS_KEY
        self.store.put(SETTINGS_KEY, {'enabled': False})  # #1503: pin the brief schema without a methods catalogue.
        self.script([plan('codex', 'Answer.')], goals=[True])
        self.run_work('오늘 점심 추천해줘')
        context, _question, schema = self.asked_plans[0]
        self.assertIn('판교 사무실', context.facts['owner_profile'])
        self.assertIn('"local_time":', context.facts['current_context'])
        self.assertIn('always given to the worker: the owner\'s message verbatim, history', context.facts['context_sections'])
        self.assertEqual(schema['properties']['brief']['properties'],
                         {'notes': {'type': 'string'}, 'lens': {'type': 'string'}, 'needs': {'type': 'string'}},
                         '#820: no section choice; #202: a rejectable reading, not completion criteria')
        self.assertFalse(context.too_large())

    def test_a_native_search_turn_offers_save_memory_and_list_memory(self):
        """#826: the Memory read is offered beside the CLI's own search."""
        self.script([plan('codex', 'Acknowledge.')], goals=[True])
        self.run_work('난 오늘 판교로 출근했어')
        turn = self.engine.turns[-1]
        self.assertTrue(turn['native_search'])
        self.assertIn('save_memory', turn['offered'])
        self.assertIn('list_memory', turn['offered'])


class OwnerModelUnit(unittest.TestCase):
    def test_an_attempt_always_carries_every_section(self):
        """#804, #820: the owner model, the conversation and the prepared answers are never a plan's choice."""
        attempt = Attempt(1, 'a', notes='g', planned=True)
        self.assertEqual(attempt.section('profile', 'P'), 'P')
        self.assertEqual(attempt.section('current_context', 'C'), 'C')
        self.assertIs(attempt.section('history', True), True)
        self.assertEqual(attempt.section('prepared', 'R'), 'R')
        self.assertEqual(set(attempt.sections), set(SECTIONS))
        self.assertIsNone(Attempt(1, 'a', planned=True).brief(), 'no notes: no notes section')

    def test_the_owner_model_facts_are_redacted_and_bounded(self):
        from personal_agent.orchestrator import CURRENT_CONTEXT_FACT_CHARS, PROFILE_FACT_CHARS
        seen = []
        engine = FixtureDecisionEngine(structured=lambda context, question, schema: seen.append(context))
        catalogue = OrchestrationUnit.catalogue(None)
        orchestration = Orchestration(ConversationJudgments(engine), catalogue, request='요청', conversation='x' * 9000,
                                      sections={'profile': '가' * PROFILE_FACT_CHARS + '\n' + '가' * 500, 'current_context': '나' * 5000})
        orchestration.first()
        [context] = seen
        self.assertEqual(len(context.facts['owner_profile']), PROFILE_FACT_CHARS)
        self.assertEqual(len(context.facts['current_context']), CURRENT_CONTEXT_FACT_CHARS)
        self.assertFalse(context.too_large())
        orchestration = Orchestration(ConversationJudgments(engine), catalogue, request='요청')
        orchestration.first()
        self.assertEqual((seen[-1].facts['owner_profile'], seen[-1].facts['current_context']), ('none', 'none'))

    def test_the_question_leaves_the_owners_message_to_the_worker(self):
        """#820: no topic-continuation or statement-handling wording: the worker reads the message itself."""
        from personal_agent.prompt_files import prompt
        # The shared voice mentions topics only to keep the same voice across them.
        planning = QUESTION.removesuffix('\n\n' + prompt('voice'))
        self.assertNotIn('brief.goal', QUESTION)
        self.assertNotIn('topic', plan_schema([])['properties'])
        self.assertNotIn('propose a memory', QUESTION)
        self.assertIn('it decides for itself what the message needs', QUESTION)


class StatedProfileInLookups(unittest.TestCase):
    """#804 review: an owner-stated, accepted profile fact may shape a lookup; other written values stay out (#605 N4)."""

    def test_only_an_accepted_profile_fact_is_not_a_lookup_exclusion(self):
        from personal_agent.lookup_privacy import owner_stated_profile
        self.assertTrue(owner_stated_profile('profile.place.work', {'state': 'current', 'id': 'm1'}))
        self.assertFalse(owner_stated_profile('profile.place.work', {'state': 'pending', 'requires_owner_approval': True}))
        self.assertFalse(owner_stated_profile('passport', {'state': 'current', 'id': 'm2'}))

class UnmediatedEngine(Harness):
    """ORCH-07 (#795): re-delegation honours the unmediated-engine rule ``safe_retry`` applies.

    On trusted-local Still does not confine the CLI's own tools, so an
    attempt there is a possible effect unless the CLI's own report shows no
    host action.  A strict-isolated attempt is judged from its tool events only.
    """

    def failing_attempt(self, meta, before=None):
        self.engine.before = before
        self.engine.fail = [ExecutionError(INVALID_OUTPUT, failure_class='invalid-output', meta=meta)]
        self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')])
        return self.run_work('알려줘', key=f'unmediated-{len(self.engine.turns)}')

    def assert_stopped_for_effect(self, job, outcome='worker_failed'):
        last = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((last['outcome'], last['next'], last['stop']), (outcome, 'stop', 'effect'))
        self.assertEqual(len(self.asked_plans), 1, 'no re-plan after a possible unmediated effect')
        self.assertEqual(self.transport.bodies, [], 'no other worker ran')

    def test_a_trusted_local_attempt_recorded_unmediated_without_a_cli_report_stops_with_effect(self):
        from personal_agent.agent_runtime import ENGINE_UNMEDIATED, work_source_records
        # A killed or timed-out CLI reports no parsed stream: absent evidence is not "no action".
        for meta in (None, {'argv': ['codex', 'exec'], 'duration_ms': 1}):
            with self.subTest(meta=meta):
                self.asked_plans.clear()
                job, row = self.failing_attempt(meta)
                self.assertIn(ENGINE_UNMEDIATED, work_source_records(self.store)[job])
                self.assert_stopped_for_effect(job)
                self.assertEqual(row['status'], 'failed')

    def test_a_trusted_local_attempt_whose_cli_ran_a_host_action_stops_with_effect(self):
        for call in ({'type': 'command_execution', 'name': 'command_execution', 'status': 'completed'},
                     {'type': 'file_change', 'name': 'file_change', 'status': 'completed'},
                     {'type': 'tool_use', 'name': 'Read', 'status': 'requested'}):
            with self.subTest(call=call):
                self.asked_plans.clear()
                job, _row = self.failing_attempt(reported([call]))
                self.assert_stopped_for_effect(job)

    def test_a_trusted_local_answer_after_a_host_action_is_judged_but_not_redelegated(self):
        """#2189: the judgment ends the Work; it never authorizes another attempt."""
        for goal, outcome, status in ((True, 'reached', 'partial'), (False, 'not_reached', 'failed')):
            with self.subTest(goal=goal):
                self.asked_plans.clear()
                self.engine.meta = reported([{'type': 'command_execution', 'name': 'command_execution', 'status': 'completed'}])
                self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer directly.')], goals=[goal])
                job, row = self.run_work('알려줘', key=f'host-action-{goal}')
                last = self.events(job, 'evaluated')[-1][1]
                self.assertEqual((last['outcome'], last['next']), (outcome, 'stop'))
                self.assertEqual((row['goal_outcome'], row['status']), (outcome, status))
                facts = str(self.asked_goals[-1].facts)
                self.assertIn('not observed by Still', facts)
                self.assertIn('command_execution', facts)
                self.assertEqual(len(self.asked_plans), 1, 'no re-plan after an action Still did not observe')
                self.assertEqual(self.transport.bodies, [], 'no other worker ran')

    def test_an_answer_with_a_call_of_unknown_effect_is_still_not_judged(self):
        def cut_off(tools):
            tools.capabilities.record('api_request', 'running', json.dumps({'host_action': 'api_request', 'call_id': 'c1'}))
        self.engine.before = cut_off
        self.engine.meta = reported([{'type': 'command_execution', 'name': 'command_execution', 'status': 'completed'}])
        self.script([plan('codex', 'Look it up.')], goals=[True])
        job, row = self.run_work('알려줘')
        self.assert_stopped_for_effect(job, outcome='not_judged')
        self.assertEqual(self.goals, [True], 'no goal judgment was asked')
        self.assertNotEqual(row['status'], 'succeeded')

    def test_a_trusted_local_attempt_whose_cli_reported_no_host_action_is_redelegated(self):
        calls = [{'type': 'mcp_tool_call', 'name': 'web_search', 'status': 'completed', 'server': 'agentos'},
                 {'type': 'web_search', 'name': 'web_search', 'status': 'completed'},
                 {'type': 'tool_use', 'name': 'mcp__agentos__list_notes', 'status': 'requested'},
                 {'type': 'tool_use', 'name': 'WebSearch', 'status': 'requested'},
                 # Claude Code's permission layer refused it, so it did not run.
                 {'type': 'tool_use', 'name': 'Bash', 'status': 'requested'},
                 {'type': 'tool_use', 'name': 'Bash', 'status': 'denied'}]
        job, row = self.failing_attempt(reported(calls, end='result'))
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next'], first['stop']), ('worker_failed', 'redelegate', None))
        self.assertEqual(row['response'], 'api answer')

    def strict(self):
        from personal_agent.bounded_execution import STRICT_PROFILE, StrictIsolatedAgentOSMcpTools
        self.store.put('subscription_isolation', {'profile': STRICT_PROFILE,
                                                  'qualified': {'codex': {'platform': sys.platform}}})
        self.assertIs(self.service.subscription_facade('codex')[0], StrictIsolatedAgentOSMcpTools)

    def test_a_failure_before_the_cli_launched_is_redelegated(self):
        """#808: a missing binary, an oversized prompt or a start error ran nothing."""
        from personal_agent.bounded_execution import NOT_LAUNCHED
        job, row = self.failing_attempt(dict(NOT_LAUNCHED))
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next'], first['stop']), ('worker_failed', 'redelegate', None))
        self.assertEqual(row['response'], 'api answer')

    def test_a_strict_profile_attempt_with_only_reads_is_redelegated(self):
        self.strict()

        def read(tools):
            tools.capabilities.record('web_search', 'succeeded',
                                      json.dumps({'host_action': 'web_search', 'evidence': {'sources': ['https://a.test']}}))
        # Still confined this CLI's own tools, so no CLI report is needed.
        job, row = self.failing_attempt(None, before=read)
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next'], first['stop']), ('worker_failed', 'redelegate', None))
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['response'], 'api answer')

    def test_a_strict_profile_attempt_that_ran_an_effect_still_stops(self):
        self.strict()

        def save(tools):
            tools.capabilities.record('save_note', 'succeeded', json.dumps({'host_action': 'save_note', 'evidence': {}}))
        job, _row = self.failing_attempt(None, before=save)
        self.assert_stopped_for_effect(job)


class CliHostActions(unittest.TestCase):
    """#795: what a CLI's own report shows about host actions, read in ``cli_metadata``'s shape."""

    def test_unobservable_reports_are_none(self):
        from personal_agent.quickstart_service import CLI_TOOL_CALLS_KEPT
        host = AgentService.cli_host_actions
        full = [{'type': 'mcp_tool_call', 'name': 'web_search', 'status': 'completed'}] * CLI_TOOL_CALLS_KEPT
        cut = {**reported(full), 'tool_calls_partial': True}  # a summary that kept fewer calls than it read
        for meta in (None, {}, {'tool_calls': None}, {'tool_calls': 'x'}, reported([None]), cut,
                     # No end-of-turn record: a report from before #793, or a stream that stopped mid-turn.
                     {'tool_calls': []}, reported([], end='item.completed'), {'tool_calls': [], 'stream_tail': 'x'}):
            with self.subTest(meta=meta):
                self.assertIsNone(host(meta))

    def test_a_long_complete_list_of_bridge_calls_is_accounted(self):
        """#2049: the app-server path passes every call of a turn; 30 or more bridge reads are no host action."""
        from personal_agent.quickstart_service import CLI_TOOL_CALLS_KEPT
        reads = [{'type': 'mcp_tool_call', 'server': 'agentos', 'name': 'public_page_read', 'status': 'completed'}]
        searches = [{'type': 'web_search', 'name': 'web_search', 'status': 'completed'}]
        for count in (CLI_TOOL_CALLS_KEPT, CLI_TOOL_CALLS_KEPT + 10):
            with self.subTest(count=count):
                self.assertEqual(AgentService.cli_host_actions(reported(reads * (count - 6) + searches * 6)), ())
        shell = [{'type': 'acp_tool_call', 'name': 'curl', 'status': 'completed'}]
        self.assertEqual(AgentService.cli_host_actions(reported(reads * CLI_TOOL_CALLS_KEPT + shell)), ('curl',))

    def test_an_empty_malformed_or_cut_off_stream_is_unobservable(self):
        """#803 review P1: ``cli_metadata`` reports ``tool_calls: []`` for any stdout; that alone is no evidence."""
        from personal_agent.bounded_execution import cli_metadata
        started = json.dumps({'type': 'item.started', 'item': {'type': 'agent_message'}})
        for engine, raw in (('codex', ''), ('codex', 'not json\n{broken'), ('claude-code', ''),
                            ('codex', json.dumps({'type': 'turn.started'}) + '\n' + started),
                            ('claude-code', json.dumps({'type': 'system', 'subtype': 'init'}))):
            with self.subTest(engine=engine, raw=raw):
                meta = cli_metadata(engine, raw)
                self.assertEqual(meta['tool_calls'], [])
                self.assertIsNone(AgentService.cli_host_actions(meta))

    def test_bridge_calls_own_search_and_denied_calls_are_not_host_actions(self):
        host = AgentService.cli_host_actions
        self.assertEqual(host(reported([])), ())
        self.assertEqual(host(reported([{'type': 'mcp_tool_call', 'name': 'save_note', 'status': 'completed', 'server': 'agentos'},
                                              {'type': 'tool_use', 'name': 'mcp__agentos__save_note', 'status': 'requested'},
                                              {'type': 'web_search', 'name': 'web_search', 'status': 'completed'},
                                              {'type': 'tool_use', 'name': 'WebSearch', 'status': 'requested'}])), ())
        self.assertEqual(host(reported([{'type': 'tool_use', 'name': 'Bash', 'status': 'requested'},
                                              {'type': 'tool_use', 'name': 'Bash', 'status': 'denied'}])), ())

    def test_everything_else_is_named(self):
        host = AgentService.cli_host_actions
        self.assertEqual(host(reported([{'type': 'command_execution', 'name': 'command_execution', 'status': 'in_progress'},
                                              {'type': 'file_change', 'name': 'file_change', 'status': 'completed'},
                                              {'type': 'tool_use', 'name': 'Write', 'status': 'requested'}])),
                         ('command_execution', 'file_change', 'Write'))
        # A denial covers one call only; an MCP server other than agentos is not the bridge.
        self.assertEqual(host(reported([{'type': 'tool_use', 'name': 'Bash', 'status': 'requested'},
                                              {'type': 'tool_use', 'name': 'Bash', 'status': 'requested'},
                                              {'type': 'tool_use', 'name': 'Bash', 'status': 'denied'},
                                              {'type': 'tool_use', 'name': 'mcp__other__x', 'status': 'requested'},
                                              {'type': 'mcp_tool_call', 'name': 'other_server_tool', 'status': 'completed'}])),
                         ('Bash', 'mcp__other__x', 'other_server_tool'))

    def test_the_kept_count_and_shapes_match_cli_metadata(self):
        from personal_agent.bounded_execution import cli_metadata
        from personal_agent.quickstart_service import CLI_TOOL_CALLS_KEPT
        line = json.dumps({'type': 'item.completed', 'item': {'type': 'command_execution', 'status': 'completed'}})
        calls = cli_metadata('codex', '\n'.join([line] * (CLI_TOOL_CALLS_KEPT + 10)))['tool_calls']
        self.assertEqual(len(calls), CLI_TOOL_CALLS_KEPT)
        self.assertIsNone(AgentService.cli_host_actions({'tool_calls': calls}))
        ended = json.dumps({'type': 'turn.completed'})
        self.assertEqual(AgentService.cli_host_actions(cli_metadata('codex', line + '\n' + ended)), ('command_execution',))
        self.assertEqual(AgentService.cli_host_actions(cli_metadata('codex', json.dumps({'type': 'turn.failed'}))), ())
        claude = json.dumps({'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'mcp__agentos__web_search'}, {'type': 'tool_use', 'name': 'Bash'}]}})
        denied = json.dumps({'type': 'result', 'permission_denials': [{'tool_name': 'Bash'}]})
        self.assertEqual(AgentService.cli_host_actions(cli_metadata('claude-code', claude + '\n' + denied)), ())
        result = json.dumps({'type': 'result', 'subtype': 'success'})
        self.assertEqual(AgentService.cli_host_actions(cli_metadata('claude-code', claude + '\n' + result)), ('Bash',))
        self.assertIsNone(AgentService.cli_host_actions(cli_metadata('claude-code', claude)), 'no result record')

    def test_a_call_of_a_tool_the_session_does_not_have_ran_nothing(self):
        # #2262: Claude Code answered a bare ``skill_load`` with an error; it was read as an action Still could not see.
        from personal_agent.bounded_execution import cli_metadata

        def host(name, *, is_error=True, tools=('WebSearch', 'Bash', 'mcp__agentos__skill_load'), answered=True):
            lines = [{'type': 'system', 'subtype': 'init', 'tools': list(tools)}] if tools is not None else []
            lines.append({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'a', 'name': name}]}})
            if answered:
                lines.append({'type': 'user', 'message': {'content': [
                    {'type': 'tool_result', 'tool_use_id': 'a', 'is_error': is_error}]}})
            lines.append({'type': 'result', 'subtype': 'success'})
            meta = cli_metadata('claude-code', '\n'.join(map(json.dumps, lines)))
            self.assertEqual(len(meta['tool_calls']), 1, 'the record keeps the call')
            return AgentService.cli_host_actions(meta)

        self.assertEqual(host('skill_load'), ())
        # Anything that may have run is still named.
        self.assertEqual(host('Bash'), ('Bash',), 'a listed tool that failed may have acted')
        self.assertEqual(host('skill_load', is_error=False), ('skill_load',))
        self.assertEqual(host('skill_load', answered=False), ('skill_load',))
        self.assertEqual(host('skill_load', tools=None), ('skill_load',), 'no init record')
        self.assertEqual(host('mcp__other__x'), ('mcp__other__x',), 'a server may add tools later')


    def test_codex_items_beyond_the_four_known_kinds_are_calls(self):
        """#808: a sub-agent spawn and an apps connector call named like a bridge action are host actions."""
        from personal_agent.bounded_execution import cli_metadata
        ended = json.dumps({'type': 'turn.completed'})
        collab = json.dumps({'type': 'item.completed', 'item': {'id': 'i1', 'type': 'collab_tool_call', 'tool': 'spawn_agent',
                                                                'status': 'completed'}})
        apps = json.dumps({'type': 'item.completed', 'item': {'id': 'i2', 'type': 'mcp_tool_call', 'server': 'codex_apps',
                                                              'tool': 'save_note', 'status': 'completed'}})
        bridge = json.dumps({'type': 'item.completed', 'item': {'id': 'i3', 'type': 'mcp_tool_call', 'server': 'agentos',
                                                                'tool': 'save_note', 'status': 'completed'}})
        talk = json.dumps({'type': 'item.completed', 'item': {'id': 'i4', 'type': 'agent_message', 'text': 'hi'}})
        meta = cli_metadata('codex', '\n'.join([collab, apps, bridge, talk, ended]))
        self.assertEqual(AgentService.cli_host_actions(meta), ('spawn_agent', 'save_note'))
        self.assertEqual(meta['tool_calls'][1]['server'], 'codex_apps')

    def test_a_dropped_line_makes_the_report_unobservable(self):
        from personal_agent.bounded_execution import MAX_OUTPUT_BYTES, cli_metadata
        ended = json.dumps({'type': 'turn.completed'})
        for dropped in ('{"type": "item.completed", "item": ' + 'x' * MAX_OUTPUT_BYTES + '}', '{not json'):
            with self.subTest(size=len(dropped)):
                meta = cli_metadata('codex', dropped + '\n' + ended)
                self.assertTrue(meta['tool_calls_partial'])
                self.assertIsNone(AgentService.cli_host_actions(meta))

    def test_started_and_completed_events_count_once(self):
        """#808: fifteen bridge calls stay observable although Codex writes two events for each."""
        from personal_agent.bounded_execution import cli_metadata
        lines = []
        for index in range(15):
            item = {'id': f'c{index}', 'type': 'mcp_tool_call', 'server': 'agentos', 'tool': 'web_search'}
            lines += [json.dumps({'type': 'item.started', 'item': {**item, 'status': 'in_progress'}}),
                      json.dumps({'type': 'item.completed', 'item': {**item, 'status': 'completed'}})]
        meta = cli_metadata('codex', '\n'.join(lines + [json.dumps({'type': 'turn.completed'})]))
        # #372: bridge calls are counted, not listed; Still records each one as its own tool event.
        self.assertEqual((meta['tool_calls'], meta['bridge_calls']), ([], 15))
        self.assertNotIn('tool_calls_partial', meta)
        self.assertEqual(AgentService.cli_host_actions(meta), ())

    def test_many_bridge_calls_do_not_make_the_summary_partial(self):
        """#372: a Work reading 124 mail messages through the bridge stays observable; the CLI's own actions still count."""
        from personal_agent.bounded_execution import CLI_TOOL_CALLS_KEPT, cli_metadata
        lines = []
        for index in range(CLI_TOOL_CALLS_KEPT * 4):
            item = {'id': f'c{index}', 'type': 'mcp_tool_call', 'server': 'agentos', 'tool': 'api_request'}
            lines += [json.dumps({'type': 'item.started', 'item': {**item, 'status': 'in_progress'}}),
                      json.dumps({'type': 'item.completed', 'item': {**item, 'status': 'completed'}})]
        end = json.dumps({'type': 'turn.completed'})
        meta = cli_metadata('codex', '\n'.join(lines + [end]))
        self.assertNotIn('tool_calls_partial', meta)
        self.assertEqual(AgentService.cli_host_actions(meta), ())
        command = json.dumps({'type': 'item.completed', 'item': {'id': 'x', 'type': 'command_execution', 'status': 'completed'}})
        self.assertEqual(AgentService.cli_host_actions(cli_metadata('codex', '\n'.join(lines + [command, end]))),
                         ('command_execution',))
        other = json.dumps({'type': 'item.completed', 'item': {'id': 'y', 'type': 'mcp_tool_call', 'server': 'codex_apps',
                                                               'tool': 'api_request', 'status': 'completed'}})
        self.assertEqual(AgentService.cli_host_actions(cli_metadata('codex', '\n'.join(lines + [other, end]))),
                         ('api_request',), 'another server is a host action whatever its tool is named')
        unknown = json.dumps({'type': 'item.completed', 'item': {'id': 'z', 'type': 'mcp_tool_call', 'server': 'agentos',
                                                                 'tool': 'not_a_bridge_action', 'status': 'completed'}})
        self.assertEqual(AgentService.cli_host_actions(cli_metadata('codex', '\n'.join(lines + [unknown, end]))),
                         ('not_a_bridge_action',), 'an agentos name outside the bridge stays a host action')
        many = [json.dumps({'type': 'item.completed', 'item': {'id': f'h{i}', 'type': 'command_execution', 'status': 'completed'}})
                for i in range(CLI_TOOL_CALLS_KEPT + 1)]
        self.assertIsNone(AgentService.cli_host_actions(cli_metadata('codex', '\n'.join(many + [end]))),
                          "the cap still makes the CLI's own actions unobservable")

    def test_one_id_reported_as_two_kinds_is_unobservable(self):
        """#808 review P2: a started command and a completed bridge call under one id are not merged into a bridge call."""
        from personal_agent.bounded_execution import cli_metadata
        started = json.dumps({'type': 'item.started', 'item': {'id': 'i1', 'type': 'command_execution', 'status': 'in_progress'}})
        done = json.dumps({'type': 'item.completed', 'item': {'id': 'i1', 'type': 'mcp_tool_call', 'server': 'agentos',
                                                              'tool': 'save_note', 'status': 'completed'}})
        meta = cli_metadata('codex', '\n'.join([started, done, json.dumps({'type': 'turn.completed'})]))
        self.assertTrue(meta['tool_calls_partial'])
        self.assertIsNone(AgentService.cli_host_actions(meta))

    def test_a_not_launched_report_is_no_host_action(self):
        from personal_agent.bounded_execution import NOT_LAUNCHED
        self.assertEqual(AgentService.cli_host_actions(dict(NOT_LAUNCHED)), ())


class CatalogueNamesOwnConnections(Harness):
    """#1285: the decision model is told which worker reads the owner's services through its own connection."""

    def test_claude_code_lists_reviewed_services_only_while_ai_connections_are_on(self):
        from personal_agent.orchestrator import render_catalogue, worker_catalogue

        def claude(catalogue):
            return next(worker for worker in catalogue.workers if worker['id'] == 'claude-code')
        self.assertNotIn('own_connections', claude(worker_catalogue(self.service)))
        self.service.store.put('ai_connections', {'enabled': True, 'changed_at': 1})
        listed = claude(worker_catalogue(self.service))
        self.assertEqual(listed['own_connections'], sorted(self.service.reviewed_connector_reads()))
        self.assertIn('Google Drive', listed['own_connections'])
        line = next(row for row in render_catalogue(worker_catalogue(self.service).workers).splitlines() if 'worker=claude-code' in row)
        self.assertIn('owner services it reads through its own connection: Google Drive', line)
        codex = next(row for row in render_catalogue(worker_catalogue(self.service).workers).splitlines() if 'worker=codex' in row)
        self.assertIn('owner services it reads through its own connection: none', codex)


class CatalogueMatchesOffered(Harness):
    """#812 (Work 33d1d85f): a plan never briefs a context-gated tool the turn does not offer."""

    def test_a_package_alias_of_a_gated_action_is_hidden_on_every_worker(self):
        """#812 review: gating follows the host action, so an alias is hidden too, on the API workers as well."""
        from personal_agent.orchestrator import worker_catalogue
        packages = self.service.runtime_packages()
        alias = {'id': 'remember_where', 'host_action': 'propose_current_state', 'mode': 'write'}
        with mock.patch.object(self.service, 'runtime_packages',
                               return_value=[*packages, {'id': 'pkg', 'enabled': True, 'tools': [alias]}]):
            catalogue = worker_catalogue(self.service)
            for worker in catalogue.workers:
                with self.subTest(worker=worker['id']):
                    self.assertNotIn('remember_where', worker['tools'])
                    self.assertNotIn('propose_current_state', worker['tools'])
            self.service.context_observations.set_controls({'enabled': True})
            self.assertIn('remember_where', worker_catalogue(self.service).worker('openai')['tools'])

    def test_propose_current_state_is_listed_only_while_current_context_is_on(self):
        from personal_agent.orchestrator import worker_catalogue
        self.assertNotIn('propose_current_state', worker_catalogue(self.service).worker('codex')['tools'])
        self.service.context_observations.set_controls({'enabled': True})
        self.assertIn('propose_current_state', worker_catalogue(self.service).worker('codex')['tools'])


class ThinOrchestration(Harness):
    """ARCH-THIN-01 (#820), live Work 2026-09-28 16:05 KST: the owner said "I already had lunch at a restaurant".

    Observed on main 65e75e3: the plan narrowed the goal to a short acknowledgement with an empty tool
    subset; the worker acknowledged; the goal judgment (observations only) said not reached three times,
    three workers ran and the Work was stored ``failed``.  Now the owner's words, the conversation and the
    full toolset reach the worker, one judgment reads the reply, and the Work ends succeeded.
    """

    STATEMENT = '점심은 이미 반포6 분짜오 먹었어'
    ACK = '오늘 점심은 이미 반포6에서 분짜오를 드셨군요.'

    def earlier_turn(self):
        self.engine.answers = ['근처 점심으로 분짜와 국밥을 추천드려요.']
        self.run_work('점심 뭐 먹을까?')

    def test_an_owner_statement_acknowledged_ends_succeeded_after_one_attempt(self):
        self.earlier_turn()
        before = len(self.engine.turns)
        self.engine.answers = [self.ACK]
        # The plan of the live Work: notes that narrow to an acknowledgement (#826: no tool subset exists).
        self.script([plan('codex', 'Short acknowledgement only.'),
                     plan('openai', 'Other path.'), plan('codex', 'Third.', model='gpt-5.6-luna')],
                    goals=[True, False, False])
        job, row = self.run_work(self.STATEMENT, owner_words=True)
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(row['response'], self.ACK)
        self.assertEqual(len(self.asked_plans), 1, 'one plan call')
        self.assertEqual(len(self.asked_goals), 1, 'one outcome judgment')
        self.assertEqual(len(self.engine.turns) - before, 1, 'no re-delegation')
        self.assertEqual(self.transport.bodies, [])
        turn = self.engine.turns[-1]
        # The owner's words verbatim, with the conversation; the notes only add to them.
        self.assertEqual(turn['context']['request'], self.STATEMENT)
        self.assertEqual([m['content'] for m in turn['context']['conversation']],
                         ['점심 뭐 먹을까?', '근처 점심으로 분짜와 국밥을 추천드려요.'])
        self.assertTrue(turn['prompt'].endswith('# Current request\n' + self.STATEMENT))
        # The worker keeps its full toolset: the Memory write path stays offered.
        self.assertIn('save_memory', turn['offered'])
        # The one judgment read the reply and the conversation, not a plan-written goal.
        [judged] = self.asked_goals
        self.assertEqual(judged.facts['owner_request'], self.STATEMENT)
        self.assertEqual(judged.facts['reply'], self.ACK)
        self.assertIn('점심 뭐 먹을까?', judged.facts['recent_conversation'])
        self.assertNotIn('acknowledgement', json.dumps(judged.facts, ensure_ascii=False))
        # A succeeded Work gets the #805 owner-model upkeep, which proposes the stated fact.
        with self.store.db() as db:
            self.assertIn(job, [r['job_id'] for r in db.execute('SELECT job_id FROM owner_model_upkeep')])

    def test_a_worker_that_proposes_the_fact_ends_succeeded_and_is_not_redelegated(self):
        def propose(tools):
            tools.capabilities.record('save_memory', 'succeeded', json.dumps(
                {'host_action': 'save_memory', 'evidence': {'saved': False, 'state': 'pending',
                                                            'refused_because': 'value-not-in-owner-request'}}))
        self.engine.before = propose
        self.engine.answers = [self.ACK + ' 기억해 둘까요?']
        self.script([plan('codex', ''), plan('openai', 'Other path.')], goals=[True])
        job, row = self.run_work(self.STATEMENT)
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertEqual(self.transport.bodies, [], 'a memory proposal is never re-delegated')
        self.assertIn(self.ACK, row['response'])

    def test_a_reply_judged_short_is_still_delivered_and_the_notes_never_become_the_goal(self):
        from personal_agent.conversation_projection import TERMINAL_FAILED_NOTE
        self.engine.answers = [self.ACK]
        self.script([plan('codex', 'Only record the state.')], goals=[False])
        job, row = self.run_work(self.STATEMENT)
        self.assertEqual(row['status'], 'failed')
        self.assertEqual(row['response'], self.ACK)
        bubble = self.service.telegram_result_text(row['response'], row['owner_cause'], row['status'], note=row['owner_note'])
        self.assertTrue(bubble.startswith(self.ACK + '\n\n' + TERMINAL_FAILED_NOTE), bubble)
        prompt = self.engine.turns[-1]['prompt']
        self.assertLess(prompt.index('Only record the state.'), prompt.index('# Current request\n' + self.STATEMENT))
        self.assertIn('never replace or narrow the owner\'s request', prompt)


class AccountChangeFloor(unittest.TestCase):
    """#947 (owner decision 2026-10-01): account-changing work never runs on the lowest-cost model."""

    def worker(self, default_model='opus', models=None):
        from personal_agent.decision_routes import RANKED_MODELS, known_models
        from personal_agent.orchestrator import model_tier, runnable_models
        offered = runnable_models(None, 'claude-code', default_model, known_models('claude-code'), {})
        if models is not None:
            offered = [model for model in offered if model in models]
        return {'models': offered, 'model_tiers': {
            model: model_tier('claude-code', model, RANKED_MODELS, offered) for model in offered},
            'default_model': default_model}

    def test_the_question_covers_api_accounts_and_a_new_change_names_no_model(self):
        # #1502 (owner decision 2026-10-14): information for the choice, not a rule naming a model.
        self.assertIn('through stored API keys', QUESTION)
        self.assertIn('no saved function listed in connections covers yet', QUESTION)
        self.assertIn('able to finish it in the first attempt', QUESTION)
        for name in ('gpt-', 'sonnet', 'opus', 'haiku'):
            self.assertNotIn(name, QUESTION)

    def test_a_lowest_cost_choice_is_lifted_to_the_non_lowest_configured_model(self):
        from personal_agent.orchestrator import lift_model
        worker = self.worker()
        self.assertEqual(worker['models'], ['opus', 'sonnet', 'haiku'], 'configured first, then documented capability order')
        self.assertEqual(lift_model(worker, 'haiku'), 'opus')
        self.assertIsNone(lift_model(self.worker(), 'sonnet'))
        self.assertIsNone(lift_model(self.worker(), ''), 'a non-lowest default is not lifted')
        self.assertEqual(lift_model(self.worker(default_model='sonnet'), 'haiku'), 'sonnet',
                         'a non-lowest configured model takes precedence over the other models')
        worker['default_model'] = 'not-offered'
        self.assertEqual(lift_model(worker, 'haiku'), 'opus', 'a default outside the runnable list cannot be chosen')
        del worker['model_tiers']['opus']
        self.assertEqual(lift_model(worker, 'haiku'), 'opus', 'a missing tier does not make a model lowest-cost')

    def test_a_lowest_configured_codex_model_is_lifted_in_cli_priority_order(self):
        from types import SimpleNamespace
        from personal_agent.decision_routes import RANKED_MODELS, known_models
        from personal_agent.orchestrator import lift_model, model_tier, runnable_models
        priority = ['gpt-6-astra', 'gpt-5.6-terra', 'gpt-5.6-luna', 'gpt-6-luna']
        service = SimpleNamespace(decision_routes=SimpleNamespace(bundled_models=lambda route: priority))
        models = runnable_models(service, 'codex', 'gpt-6-luna', known_models('codex'), {})
        worker = {'models': models, 'default_model': 'gpt-6-luna', 'model_tiers': {
            model: model_tier('codex', model, RANKED_MODELS, models) for model in models}}
        self.assertEqual(models, ['gpt-6-luna', 'gpt-6-astra', 'gpt-5.6-terra', 'gpt-5.6-luna'])
        self.assertEqual(lift_model(worker, ''), 'gpt-6-astra')
        self.assertEqual(lift_model(worker, 'gpt-6-luna'), 'gpt-6-astra')
        worker['default_model'] = ''
        self.assertEqual(lift_model(worker, 'gpt-6-luna'), 'gpt-6-astra', 'the CLI default need not have a known identity')
        models = runnable_models(service, 'codex', 'gpt-6-luna', known_models('codex'), {'codex': {'gpt-6-astra'}})
        worker.update(models=models, default_model='gpt-6-luna')
        self.assertEqual(lift_model(worker, ''), 'gpt-5.6-terra', 'a refused model is never a lift target')

    def test_a_lowest_configured_claude_model_is_lifted_to_the_unranked_documented_model(self):
        from personal_agent.decision_routes import RANKED_MODELS, known_models
        from personal_agent.orchestrator import lift_model, model_tier, runnable_models
        worker = self.worker(default_model='haiku')
        self.assertEqual(worker['models'], ['haiku', 'opus', 'sonnet'])
        self.assertEqual(lift_model(worker, ''), 'opus')
        self.assertEqual(lift_model(worker, 'haiku'), 'opus')
        models = runnable_models(None, 'claude-code', 'haiku', known_models('claude-code'), {'claude-code': {'opus'}})
        worker.update(models=models, model_tiers={
            model: model_tier('claude-code', model, RANKED_MODELS, models) for model in models})
        self.assertEqual(lift_model(worker, ''), 'sonnet', 'only runnable models can be chosen')
        self.assertIsNone(lift_model(self.worker(default_model='haiku', models=('haiku',)), ''), 'no non-lowest model')

    def test_validate_lifts_only_when_the_plan_says_account_change(self):
        from personal_agent.orchestrator import Orchestration
        worker = {**self.worker(), 'id': 'claude-code', 'available': True}
        orchestration = Orchestration(None, None, request='')
        orchestration.failed, orchestration.budget_allows = set(), (lambda: True)
        plan = {'reply': '', 'worker': 'claude-code', 'model': 'haiku', 'brief': {'notes': ''}, 'reason': 'r'}
        attempt, why = orchestration.validate({**plan, 'account_change': True}, [worker], 1)
        self.assertEqual((attempt.model, attempt.lifted_from, attempt.account_change, why), ('opus', 'haiku', True, ''))
        for other in ({**plan, 'account_change': False}, plan):
            fresh = Orchestration(None, None, request='')
            fresh.failed, fresh.budget_allows = set(), (lambda: True)
            attempt, _ = fresh.validate(other, [worker], 1)
            self.assertEqual((attempt.model, attempt.lifted_from), ('haiku', None), 'false or missing: not lifted')

    def test_the_floor_is_sticky_across_replans_and_a_non_boolean_is_malformed(self):
        """#948 review P1/P2."""
        from personal_agent.orchestrator import Orchestration
        worker = {**self.worker(), 'id': 'claude-code', 'available': True}
        orchestration = Orchestration(None, None, request='')
        orchestration.failed, orchestration.budget_allows = set(), (lambda: True)
        plan = {'reply': '', 'worker': 'claude-code', 'model': 'haiku', 'brief': {'notes': ''}, 'reason': 'r'}
        orchestration.validate({**plan, 'account_change': True}, [worker], 1)
        attempt, _ = orchestration.validate({**plan, 'account_change': False}, [worker], 2)
        self.assertEqual((attempt.model, attempt.account_change), ('opus', True), 'a replan saying false keeps the floor')
        fresh = Orchestration(None, None, request='')
        fresh.failed, fresh.budget_allows = set(), (lambda: True)
        for value in ('true', 1, None):
            with self.subTest(value=value):
                self.assertEqual(fresh.validate({**plan, 'account_change': value}, [worker], 1), (None, 'shape'))

    def test_a_fallback_after_an_account_change_plan_is_lifted(self):
        """#948 review P1: an invalid plan that said account_change still keeps the floor."""
        from personal_agent.orchestrator import Orchestration
        worker = {**self.worker(default_model='haiku'), 'id': 'claude-code', 'available': True}
        catalogue = type('Catalogue', (), {'default': 'claude-code', 'available': lambda self: [worker],
                                           'fallback_worker': lambda self: 'claude-code',
                                           'worker': lambda self, wid: worker if wid == 'claude-code' else None})()
        orchestration = Orchestration(None, None, request='')
        orchestration.failed, orchestration.budget_allows, orchestration.attempts = set(), (lambda: True), []
        orchestration.catalogue, orchestration.notice, orchestration.account_change = catalogue, None, False
        orchestration._ask = lambda candidates: ({'reply': '', 'worker': 'nope', 'model': 'haiku', 'brief': {'notes': ''},
                                                  'reason': 'r', 'account_change': True}, '')
        orchestration._set_state = lambda value: {}
        orchestration.record = lambda *args, **kwargs: None
        attempt = orchestration.first()
        self.assertEqual((attempt.fallback != '', attempt.model, attempt.lifted_from), (True, 'opus', 'haiku'))


class OwnerSituationFloor(unittest.TestCase):
    """#1008 (owner decision 2026-10-05): a reply that depends on the owner's own situation never runs
    on the lowest-cost model (the 2026-10-05 "다이소 몇시 문열어?" ran on Haiku and fitted nothing)."""

    worker = AccountChangeFloor.worker

    def orchestration(self):
        from personal_agent.orchestrator import Orchestration
        orchestration = Orchestration(None, None, request='')
        orchestration.failed, orchestration.budget_allows = set(), (lambda: True)
        return orchestration

    def test_owner_situation_lifts_is_sticky_and_false_keeps_the_low_cost_choice(self):
        worker = {**self.worker(), 'id': 'claude-code', 'available': True}
        plan = {'reply': '', 'worker': 'claude-code', 'model': 'haiku', 'brief': {'notes': ''}, 'reason': 'r', 'account_change': False}
        orchestration = self.orchestration()
        attempt, why = orchestration.validate({**plan, 'owner_situation': True}, [worker], 1)
        self.assertEqual((attempt.model, attempt.lifted_from, attempt.owner_situation, attempt.account_change, why),
                         ('opus', 'haiku', True, False, ''))
        attempt, _ = orchestration.validate({**plan, 'owner_situation': False}, [worker], 2)
        self.assertEqual((attempt.model, attempt.owner_situation), ('opus', True), 'a replan saying false keeps the floor')
        for other in ({**plan, 'owner_situation': False}, plan):
            attempt, _ = self.orchestration().validate(other, [worker], 1)
            self.assertEqual((attempt.model, attempt.lifted_from), ('haiku', None), 'false or missing: not lifted')
        for value in ('true', 1, None):
            with self.subTest(value=value):
                self.assertEqual(self.orchestration().validate({**plan, 'owner_situation': value}, [worker], 1),
                                 (None, 'shape'))

    def test_an_owner_statement_lifts_and_keeps_lookup_notes_in_the_worker_brief(self):
        """#197: fixtures do not prove interpretation quality; #42 measures it."""
        from personal_agent.orchestrator import plan_shape
        worker = {**self.worker(), 'id': 'claude-code', 'available': True}
        notes = 'A short lookup would add useful facts about X now.'
        data = {**plan('claude-code', notes, model='haiku'), 'owner_situation': True}
        self.assertTrue(plan_shape(data))
        orchestration = self.orchestration()
        orchestration.request = 'I just picked item X.'
        attempt, why = orchestration.validate(data, [worker], 1)
        self.assertEqual((attempt.model, attempt.lifted_from, attempt.owner_situation, why),
                         ('opus', 'haiku', True, ''))
        context = turn_context([{'role': 'user', 'content': orchestration.request}], 'cli', brief=attempt.brief())
        self.assertEqual(context['request'], orchestration.request)
        self.assertIn(notes, render_turn_prompt(context))

    def test_technical_work_lifts_and_is_sticky(self):
        # #1380 live: a lowest-cost worker misread a code-run refusal and asked for a token in chat.
        from personal_agent.orchestrator import QUESTION
        worker = {**self.worker(), 'id': 'claude-code', 'available': True}
        plan = {'reply': '', 'worker': 'claude-code', 'model': 'haiku', 'brief': {'notes': ''}, 'reason': 'r',
                'account_change': False, 'owner_situation': False}
        orchestration = self.orchestration()
        attempt, why = orchestration.validate({**plan, 'technical_work': True}, [worker], 1)
        self.assertEqual((attempt.model, attempt.lifted_from, attempt.technical_work, why), ('opus', 'haiku', True, ''))
        attempt, _ = orchestration.validate({**plan, 'technical_work': False}, [worker], 2)
        self.assertEqual(attempt.model, 'opus', 'a replan saying false keeps the floor')
        attempt, _ = self.orchestration().validate({**plan, 'technical_work': False}, [worker], 1)
        self.assertEqual((attempt.model, attempt.lifted_from), ('haiku', None))
        self.assertEqual(self.orchestration().validate({**plan, 'technical_work': 'yes'}, [worker], 1), (None, 'shape'))
        self.assertIn('technical_work is true when serving the message needs multi-step technical work', QUESTION)

    def test_a_fallback_after_an_owner_situation_plan_is_lifted(self):
        from personal_agent.orchestrator import Orchestration
        worker = {**self.worker(default_model='haiku'), 'id': 'claude-code', 'available': True}
        catalogue = type('Catalogue', (), {'default': 'claude-code', 'available': lambda self: [worker],
                                           'fallback_worker': lambda self: 'claude-code',
                                           'worker': lambda self, wid: worker if wid == 'claude-code' else None})()
        orchestration = self.orchestration()
        orchestration.attempts, orchestration.catalogue, orchestration.notice = [], catalogue, None
        orchestration._ask = lambda candidates: ({'reply': '', 'worker': 'nope', 'model': 'haiku', 'brief': {'notes': ''},
                                                  'reason': 'r', 'account_change': False, 'owner_situation': True}, '')
        orchestration._set_state = lambda value: {}
        orchestration.record = lambda *args, **kwargs: None
        attempt = orchestration.first()
        self.assertEqual((attempt.model, attempt.lifted_from, attempt.owner_situation, attempt.account_change),
                         ('opus', 'haiku', True, False))

    def test_a_worker_with_nothing_above_lowest_is_refused_only_when_another_worker_has_more(self):
        """#1010 review: the floor is not silently skipped when a higher model exists elsewhere."""
        from personal_agent.orchestrator import TIER_LOWEST
        api = {'id': 'openai', 'available': True, 'models': ['gpt-4o-mini'], 'model_tiers': {'gpt-4o-mini': TIER_LOWEST},
               'default_model': 'gpt-4o-mini'}
        cli = {**self.worker(), 'id': 'claude-code', 'available': True}
        plan = {'reply': '', 'worker': 'openai', 'model': '', 'brief': {'notes': ''}, 'reason': 'r', 'account_change': False,
                'owner_situation': True}
        self.assertEqual(self.orchestration().validate(plan, [api, cli], 1), (None, 'floor'))
        attempt, why = self.orchestration().validate(plan, [api], 1)
        self.assertEqual((attempt.worker, why), ('openai', ''), 'nothing better anywhere: it runs')
        attempt, why = self.orchestration().validate({**plan, 'owner_situation': False}, [api, cli], 1)
        self.assertEqual((attempt.worker, why), ('openai', ''), 'no floor: the low-cost choice stands')

    def test_the_question_asks_for_it_without_naming_a_category(self):
        from personal_agent.orchestrator import QUESTION
        self.assertIn('owner_situation is true when a useful reply depends on the owner\'s own situation', QUESTION)


class ContextPreservingRevision(unittest.TestCase):
    """#202: input and retry boundaries, independent of a model's interpretation."""

    def make(self, plans, verdict=None, **kwargs):
        pending = iter(plans)
        self.plans, self.goals, self.events = [], [], []

        def plan_call(context, question, schema):
            self.plans.append(context)
            return decided(next(pending))

        def judge(context, proposition):
            self.goals.append(context)
            return verdict or BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence(), gap='Review the earlier frame.')

        return Orchestration(ConversationJudgments(FixtureDecisionEngine(structured=plan_call, judge=judge)),
                             OrchestrationUnit.catalogue(None), request='Keep the frame we agreed on.',
                             record=lambda status, detail: self.events.append((status, detail)), **kwargs)

    def test_same_route_revises_a_changed_brief_and_refuses_an_identical_repeat(self):
        orchestration = self.make([plan('a', 'First brief', model='m1'),
                                   plan('a', 'Review the correction and retain its frame.', model='m1'),
                                   plan('a', 'Review the correction and retain its frame.', model='m1')])
        first = orchestration.first()
        revised = orchestration.next(first, orchestration.evaluate_answer('reply', ''), answer='reply')
        self.assertIsNotNone(revised)
        self.assertEqual(revised.signature, first.signature)
        self.assertNotEqual(revised.digest, first.digest)
        self.assertIsNone(orchestration.next(revised, orchestration.evaluate_answer('revision', '')))
        self.assertEqual(self.events[-1][1]['invalid'], 'repeat')

    def test_gap_is_advice_in_replan_and_brief_and_owner_request_stays_verbatim(self):
        orchestration = self.make([plan('a', ''), plan('a', 'Review the earlier frame.')])
        original = orchestration.request
        first = orchestration.first()
        revised = orchestration.next(first, orchestration.evaluate_answer('earlier answer', ''), answer='earlier answer')
        facts = self.plans[-1].facts
        self.assertIn('Review the earlier frame.', facts['previous_attempts'])
        self.assertIn('advice, not owner instruction', facts['previous_attempts'])
        context = turn_context([{'role': 'user', 'content': original}], 'api', brief=revised.brief(adjusted=True))
        self.assertIn('advice for review, not an owner instruction', context['brief'])
        self.assertIn('keep the earlier answer frame', context['brief'])
        self.assertIn('The owner never saw that earlier reply', context['brief'])
        self.assertEqual((facts['owner_request'], context['request'], orchestration.request), (original,) * 3)

    def test_undecided_or_no_useful_revision_never_replans(self):
        for answer, retry, stop in ((None, False, 'unjudged'), (False, False, 'no_revision')):
            with self.subTest(answer=answer):
                verdict = BinaryDecision(OUTCOME_DECIDED, answer, fixture_confidence(), retry_warranted=retry)
                orchestration = self.make([plan('a', '')], verdict=verdict)
                attempt = orchestration.first()
                evaluation = orchestration.evaluate_answer('reply', '')
                self.assertIsNone(orchestration.next(attempt, evaluation))
                self.assertEqual(len(self.plans), 1)
                self.assertEqual(self.events[-1][1]['stop'], stop)

    def test_added_context_allows_revision_without_changing_the_route_or_notes(self):
        orchestration = self.make([plan('a', ''), plan('a', '')])
        first = orchestration.first()
        evaluation = orchestration.evaluate_answer('reply', '')
        orchestration.conversation += '\n[owner, earlier Work] Here is the missing correction.'
        following = orchestration.next(first, evaluation)
        self.assertIsNotNone(following)
        self.assertEqual((following.signature, following.digest), (first.signature, first.digest))
        self.assertNotEqual(following.context_digest, first.context_digest)

    def test_direct_route_carries_no_retry_through_its_verdict(self):
        from types import SimpleNamespace
        from personal_agent.agent_runtime import goal_judgment
        verdict = BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence(), retry_warranted=False)
        orchestration = self.make([plan('a', '')], verdict=verdict)
        first = orchestration.first()
        judged = goal_judgment(orchestration.judgments, orchestration.request,
                               {'summary': 'reply', 'evidence_refs': []}, {}, [])
        self.assertEqual(judged, 'no')
        self.assertFalse(judged.retry_warranted)
        evaluation = orchestration.evaluate_run(SimpleNamespace(outcome='partial', judgment=judged))
        self.assertIsNone(orchestration.next(first, evaluation))
        self.assertEqual(len(self.plans), 1)
        self.assertEqual(self.events[-1][1]['stop'], 'no_revision')

    def test_changed_brief_never_bypasses_effect_stop(self):
        for effect in (True, 'unknown'):
            with self.subTest(effect=effect):
                orchestration = self.make([plan('a', ''), plan('a', 'changed')])
                attempt = orchestration.first()
                self.assertIsNone(orchestration.next(attempt, 'not_reached', effect=effect))
                self.assertEqual(len(self.plans), 1)
                self.assertEqual(self.events[-1][1]['stop'], 'effect')

    def test_worker_window_reaches_both_evaluators_and_is_bounded(self):
        from personal_agent.agent_runtime import (CONTEXT_BUDGET_BYTES, CONTEXT_MESSAGES, GOAL_CONVERSATION_CHARS,
                                                  goal_judgment)
        from personal_agent.conversation_projection import earlier_turn_line
        history = [{'role': 'user' if n % 2 == 0 else 'assistant',
                    'content': f'Exchange {n}: ' + ('가나다 ' * 180)} for n in range(30)]
        history.append({'role': 'user', 'content': 'Keep the frame we agreed on.'})
        context = turn_context(history, 'cli')
        self.assertLessEqual(len(context['conversation']), CONTEXT_MESSAGES - 1)
        self.assertTrue(context['conversation'])
        self.assertLessEqual(sum(len(m['content'].encode()) + 16 for m in context['conversation']), CONTEXT_BUDGET_BYTES)
        orchestration = self.make([plan('a', '')])
        orchestration.worker_context(context)
        orchestration.evaluate_answer('reply', '')
        recent = self.goals[-1].facts['recent_conversation']
        for message in context['conversation']:
            self.assertIn(message['content'], recent)
        self.assertNotIn('Exchange 0:', recent)
        self.assertLessEqual(len(recent), GOAL_CONVERSATION_CHARS)
        self.assertFalse(self.goals[-1].too_large())
        api_context = turn_context(history, 'api')
        transcript = '\n'.join(earlier_turn_line(m, m) for m in api_context['conversation'])
        goal_judgment(orchestration.judgments, context['request'], {'evidence_refs': [], 'summary': 'reply'},
                      {}, [], conversation=transcript)
        self.assertEqual(self.goals[-1].facts['recent_conversation'], transcript)
        self.assertLessEqual(len(transcript), GOAL_CONVERSATION_CHARS)
        orchestration.conversation = 'x' * (GOAL_CONVERSATION_CHARS + 1000)
        orchestration.evaluate_answer('reply', '')
        self.assertEqual(len(self.goals[-1].facts['recent_conversation']), GOAL_CONVERSATION_CHARS)
        goal_judgment(orchestration.judgments, context['request'], {'evidence_refs': [], 'summary': 'reply'},
                      {}, [], conversation=orchestration.conversation)
        self.assertEqual(len(self.goals[-1].facts['recent_conversation']), GOAL_CONVERSATION_CHARS)


class PlanReadingJudgment(unittest.TestCase):
    """#202 Q3-A: an attempt's plan reading reaches either route's judgment as a reference."""

    def make(self, plans, **kwargs):
        pending = iter(plans)
        engine = FixtureDecisionEngine(structured=lambda *_: decided(next(pending)))
        return Orchestration(ConversationJudgments(engine), OrchestrationUnit.catalogue(None),
                             request='The owner request stays verbatim.', **kwargs)

    def test_needs_is_requested_on_every_plan_and_rejects_nontext(self):
        from personal_agent.orchestrator import plan_shape
        for preview in (True, False):
            brief = plan_schema([{'id': 'a'}], preview=preview)['properties']['brief']
            self.assertEqual(brief['properties']['needs'], {'type': 'string'})
            self.assertIn('needs', brief['required'])
        self.assertFalse(plan_shape({**plan('a', ''), 'brief': {'notes': '', 'needs': 42}}))

    def test_plan_reading_is_retained_redacted_bounded_and_passed_as_its_own_kwarg(self):
        from types import SimpleNamespace
        from personal_agent.orchestrator import MAX_PLAN_READING_CHARS
        # Redact a value that crosses the truncation boundary: truncating first
        # would leak a prefix of this secret.
        secret = 'fixture-private-value'
        reading = 'x' * (MAX_PLAN_READING_CHARS - 5) + secret + 'y' * 500
        data = {**plan('a', ''), 'brief': {'notes': '', 'needs': reading}}
        orchestration = self.make([data])
        orchestration.judgments.redact = lambda text: str(text).replace(secret, '[redacted]')
        attempt = orchestration.first()
        expected = reading.replace(secret, '[redacted]')[:MAX_PLAN_READING_CHARS]
        self.assertEqual(attempt.plan_reading, expected)
        calls = []

        def goal(request, observations, failed, **kwargs):
            calls.append((request, kwargs))
            return SimpleNamespace(outcome='yes')

        orchestration.judgments.goal_reached = goal
        self.assertEqual(orchestration.evaluate_answer('reply', 'none'), 'reached')
        self.assertEqual(calls[0][0], orchestration.request)
        self.assertEqual(calls[0][1]['plan_reading'], expected)
        self.assertEqual(len(calls), 1)

    def test_absent_empty_or_fallback_reading_omits_kwarg(self):
        from types import SimpleNamespace
        for data in (plan('a', ''), {**plan('a', ''), 'brief': {'notes': '', 'needs': '  '}}, None):
            with self.subTest(data=data):
                orchestration = self.make([data])
                orchestration.first()
                calls = []
                orchestration.judgments.goal_reached = lambda *args, **kwargs: (
                    calls.append(kwargs) or SimpleNamespace(outcome='yes'))
                self.assertEqual(orchestration.evaluate_answer('reply', ''), 'reached')
                self.assertNotIn('plan_reading', calls[0])

    def test_direct_goal_judgment_redacts_before_bounding_the_reading(self):
        from types import SimpleNamespace
        from personal_agent.agent_runtime import MAX_PLAN_READING_CHARS, goal_judgment
        secret = 'fixture-private-value'
        reading = '  ' + 'x' * (MAX_PLAN_READING_CHARS - 5) + secret + 'y' * 500
        calls = []
        judgments = SimpleNamespace(goal_reached=lambda *args, **kwargs: (
            calls.append(kwargs) or SimpleNamespace(outcome='yes')))
        verdict = goal_judgment(judgments, 'request', {'evidence_refs': [], 'summary': 'reply'}, {}, '',
                                redact=lambda text: text.replace(secret, '[redacted]'), plan_reading=reading)
        self.assertEqual(verdict, 'yes')
        self.assertEqual(calls[0]['plan_reading'], reading.replace(secret, '[redacted]').strip()[:MAX_PLAN_READING_CHARS])
        self.assertEqual(len(calls[0]['plan_reading']), 300)
        self.assertEqual(len(calls), 1)

    def test_direct_goal_judgment_omits_empty_reading(self):
        from types import SimpleNamespace
        from personal_agent.agent_runtime import goal_judgment
        calls = []
        judgments = SimpleNamespace(goal_reached=lambda *args, **kwargs: (
            calls.append(kwargs) or SimpleNamespace(outcome='yes')))
        for extra in ({}, {'plan_reading': ''}, {'plan_reading': '  '}, {'plan_reading': 'secret'}):
            with self.subTest(extra=extra):
                verdict = goal_judgment(judgments, 'request', {'evidence_refs': [], 'summary': 'reply'}, {}, '',
                                        redact=lambda text: text.replace('secret', ''), **extra)
                self.assertEqual(verdict, 'yes')
                self.assertNotIn('plan_reading', calls[-1])

    def test_both_routes_use_one_plan_reading_cap(self):
        import ast
        from personal_agent import agent_runtime, orchestrator
        # Guard the shared bound itself: equal duplicate literals could drift later.
        tree = ast.parse(Path(orchestrator.__file__).read_text())
        imports = [node for node in tree.body if isinstance(node, ast.ImportFrom) and node.module == 'agent_runtime']
        self.assertTrue(any(alias.name == 'MAX_PLAN_READING_CHARS' for node in imports for alias in node.names))
        self.assertFalse(any(isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                             and node.id == 'MAX_PLAN_READING_CHARS' for node in ast.walk(tree)))
        self.assertEqual(orchestrator.MAX_PLAN_READING_CHARS, agent_runtime.MAX_PLAN_READING_CHARS)
        self.assertEqual(agent_runtime.MAX_PLAN_READING_CHARS, 300)

    def test_api_attempt_passes_its_reading_unchanged_to_capabilities(self):
        from types import SimpleNamespace
        from personal_agent.work_executor import WorkExecutor
        # There is no narrower API-attempt harness. Stop at the constructor so this
        # checks the real glue without needing a worker or the later recording path.
        service = mock.Mock()
        service.work_lanes = 3
        service.surface_claiming.return_value = None
        service.shown_history_provenance.return_value = set()
        service.work_lookup_options.return_value = {}
        run = SimpleNamespace(job={'id': 'job'}, config={'provider': 'compatible', 'model': 'fixture'},
                              attempt_test={}, history=[{'role': 'user', 'content': 'request'}], work_budget=WorkBudget(),
                              section_values={'current_context': '', 'profile': '', 'prepared': ''},
                              brief=None, skill_binding=None, image_inputs=[], history_rows=[], document_jobs=set(),
                              orchestration=None, key='', record=lambda *args: None,
                              turn_provenance=set(), work_private=set(), prompt='request', decision=None)

        class Captured(Exception):
            pass

        for attempt in (SimpleNamespace(plan_reading='  Read the request. ' + 'x' * 400), None):
            with self.subTest(attempt=attempt), mock.patch('personal_agent.work_executor.Capabilities',
                                                         side_effect=Captured) as built:
                run.attempt = attempt
                with self.assertRaises(Captured):
                    WorkExecutor(service)._run_api_attempt(run)
                built.assert_called_once()
                self.assertEqual(built.call_args.kwargs['plan_reading'], attempt.plan_reading if attempt is not None else '')

    def test_replan_uses_its_own_reading_without_requiring_a_preview(self):
        data = [{**plan('a', notes), 'brief': {'notes': notes, 'needs': needs}}
                for notes, needs in (('first', 'First reading.'), ('revised', 'Revised reading.'))]
        orchestration = self.make(data)
        goals = []
        orchestration.judgments.engine.judge = lambda context, _: (
            goals.append(context) or BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence(), retry_warranted=True))
        first = orchestration.first()
        evaluation = orchestration.evaluate_answer('first reply', '')
        following = orchestration.next(first, evaluation)
        self.assertIsNotNone(following)
        orchestration.evaluate_answer('revised reply', '')
        self.assertEqual([context.facts['plan_reading'] for context in goals], ['First reading.', 'Revised reading.'])
        self.assertEqual([context.facts['owner_request'] for context in goals], [orchestration.request] * 2)


class ContextWindowAndPreviousRoute(Harness):
    def test_planner_and_evaluator_read_the_exchange_beyond_the_old_cut(self):
        from personal_agent.agent_runtime import GOAL_CONVERSATION_CHARS
        # Store history without running a model: the relevant exchange is older than four rows
        # and the former 1500-character tail, yet inside the worker's actual selected window.
        for n in range(5):
            job = self.store.enqueue(f'Prior exchange {n}: ' + 'details ' * 40, f'prior-{n}')
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (job,))
                for role, text in (('user', f'Prior exchange {n}: ' + 'details ' * 40),
                                   ('assistant', f'Agreed frame {n}: ' + 'details ' * 40)):
                    db.execute('INSERT INTO messages(role,content,job_id,created) VALUES (?,?,?,?)', (role, text, job, n + 1))
        self.script([plan('codex', '')], goals=[True])
        self.run_work('Continue that frame.')
        worker = self.engine.turns[-1]['context']['conversation']
        planned = self.asked_plans[-1][0].facts['recent_conversation']
        judged = self.asked_goals[-1].facts['recent_conversation']
        self.assertIn('Agreed frame 0:', planned)
        for message in worker:
            self.assertIn(message['content'], planned)
            self.assertIn(message['content'], judged)
        self.assertLessEqual(len(planned), GOAL_CONVERSATION_CHARS)
        self.assertLessEqual(len(judged), GOAL_CONVERSATION_CHARS)

    def test_previous_related_route_comes_from_work_records(self):
        self.script([plan('codex', '', model='gpt-5.6-terra', effort='medium')], goals=[True])
        prior, _ = self.run_work('Earlier request')
        # The related Work need not be the most recent Work in the history.
        current = self.store.enqueue('Keep the same model.', 'related-route')
        with self.store.db() as db:
            db.execute("UPDATE jobs SET related_job_id=?,relation_kind='reference' WHERE id=?", (prior, current))
        self.script([plan('codex', '', model='gpt-5.6-terra')], goals=[True])
        self.assertTrue(self.service.run_one())
        recorded = self.events(prior, 'planned')[-1][1]
        route = json.loads(self.asked_plans[-1][0].facts['previous_route'])
        self.assertEqual((route['work_id'], route['worker'], route['model'], route['effort']),
                         (prior, recorded['worker'], recorded['model'], recorded['effort'] or 'default'))


class JudgmentHistoryAudit(Harness):
    def history(self):
        document = self.store.enqueue('DOCUMENT-REQUEST', 'document-history')
        earlier = self.store.enqueue('VISIBLE-REQUEST', 'visible-history')
        with self.store.db() as db:
            for job, request, answer in ((document, 'DOCUMENT-REQUEST', 'DOCUMENT-EXCERPT'),
                                         (earlier, 'VISIBLE-REQUEST', 'VISIBLE-ANSWER')):
                db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (job,))
                for role, text in (('user', request), ('assistant', answer)):
                    db.execute('INSERT INTO messages(role,content,job_id,created) VALUES (?,?,?,?)', (role, text, job, 1))
        self.store.put('file_workspace_document_jobs', [document])
        return document

    def test_actual_plan_and_cli_judgment_audits_match_filtered_inputs(self):
        from test_decision_engine import OPENAI, ScriptedTransport, openai_tool_reply
        document = self.history()
        ident = self.store.enqueue('Current request', 'judgment-audit')
        job = self.store.job(ident)
        rows = [*self.store.history(), {'role': 'user', 'content': job['message'], 'job_id': ident}]
        data = {**plan('codex', ''), 'brief': {'notes': '', 'lens': ''}, 'effort': '',
                'account_change': False, 'owner_situation': False, 'technical_work': False, 'confidence': 0.9}
        transport = ScriptedTransport(openai_tool_reply(data),
                                      openai_tool_reply({'answer': True, 'gap': '', 'note': '', 'confidence': 0.9}),
                                      openai_tool_reply({'question': '', 'named_check': '', 'settles_question': False,
                                                         'assistant_can': False, 'not_started': True, 'confidence': 0.9}))
        engine = ModelDecisionEngine(ModelAdapter(transport), lambda: (OPENAI, OPENAI_KEY), audit=self.service.record_decision)
        self.service.use_decision_engine(engine)
        worker = turn_context(rows, 'cli')
        filtered = self.service.judgment_history(worker, rows, [document])
        self.assertEqual((len(worker['conversation']), len(filtered)), (4, 2))
        with self.service.work_decision_scope(ident, None):
            orchestration = self.service.work_orchestration(job, job['message'], rows, {}, None, document_jobs=[document])
            self.assertTrue(orchestration.first().planned)
            orchestration.worker_context({**worker, 'conversation': filtered})
            self.assertEqual(orchestration.evaluate_answer('reply', ''), 'reached')
        records = self.store.work_decisions(ident)
        self.assertEqual([(row['purpose'], row['context_messages']) for row in records],
                         [('work-orchestration', 2), ('goal-reached', 2), ('unmade-check', 2)])
        self.assertEqual(self.store.turn_provenance(ident)['plan_context_messages'], 2)
        audit = self.service.work_information_use(ident)
        self.assertEqual(audit['sent_to']['judgment_ai']['contexts'],
                         [{'purpose': row['purpose'], 'context_messages': 2} for row in records])
        self.assertEqual(audit['conversation_turns'], 2)
        for call in transport.calls:
            content = call['body']['input'][-1]['content']
            self.assertIn('VISIBLE-ANSWER', content)
            for hidden in ('DOCUMENT-REQUEST', 'DOCUMENT-EXCERPT'):
                self.assertNotIn(hidden, content)
                self.assertNotIn(hidden, json.dumps(records))
        self.assertTrue(any('DOCUMENT-EXCERPT' in row['content'] for row in worker['conversation']))

    def test_early_plan_rejected_before_sending_records_no_history_receipt(self):
        from test_decision_engine import ScriptedTransport
        self.history()
        ident = self.store.enqueue('Current request', 'unsent-history-audit')
        transport = ScriptedTransport()
        engine = ModelDecisionEngine(ModelAdapter(transport), lambda: None, audit=self.service.record_decision)
        self.service.use_decision_engine(engine)
        with self.service.work_decision_scope(ident, None):
            self.service.early_work_plan(self.store.job(ident), 'Current request')
        self.assertEqual(transport.calls, [])
        self.assertNotIn('plan_context_messages', self.store.turn_provenance(ident) or {})
        self.assertTrue(self.store.work_decisions(ident))
        self.assertTrue(all('context_messages' not in record for record in self.store.work_decisions(ident)))

    def test_direct_worker_keeps_document_history_and_the_evaluator_counts_its_actual_input(self):
        import test_agency_loop as loop
        from test_openai_responses_994 import Transport as ResponsesTransport
        self.history()
        self.use_main('openai')
        script = ResponsesTransport(responses_reply({'tool_calls': [loop.call('lookup', 'web_search', query='fixture')]}),
                                    responses_reply(loop.finish('finish', 'lookup', summary='The result.')))
        self.service.adapter = ModelAdapter(script)
        self.service.local_tools = loop.Network()
        self.script([plan('openai', '')], goals=[True])
        _ident, row = self.run_work('Current request')
        self.assertEqual(row['status'], 'succeeded')
        worker = json.dumps(script.calls[0][1]['input'])
        for hidden in ('DOCUMENT-REQUEST', 'DOCUMENT-EXCERPT'):
            # #820: the configured model sees the earlier document Work; the judgments still do not (#826).
            self.assertIn(hidden, worker)
            self.assertNotIn(hidden, self.asked_plans[-1][0].facts['recent_conversation'])
            self.assertNotIn(hidden, self.asked_goals[-1].facts['recent_conversation'])
        self.assertIn('VISIBLE-ANSWER', worker)
        self.assertEqual(self.asked_goals[-1].context_messages, 2)


class ClosingJudgment631(unittest.TestCase):
    def test_decided_notes_survive_the_engine_handoff_and_terminal_attempt(self):
        # #631: one call, either verdict, with and without an owner stop.
        for answer in (True, False):
            for note in ('', 'The example attachment is still missing.', None):
                for owner_needed in (False, True):
                    with self.subTest(answer=answer, note=note, owner_needed=owner_needed):
                        calls = []
                        def judge(context, proposition):
                            calls.append(context)
                            return BinaryDecision(OUTCOME_DECIDED, answer, fixture_confidence(), gap='Internal gap.', note=note,
                                                  retry_warranted=False)
                        engine = FixtureDecisionEngine(structured=lambda *_: decided(plan('a', 'Answer.')), judge=judge)
                        orchestration = Orchestration(ConversationJudgments(engine), OrchestrationUnit.catalogue(None),
                                                      request='Compare example drafts.', record=lambda *_: None)
                        attempt = orchestration.first()
                        verdict = orchestration.evaluate_answer('Please send the example value.', 'Example read succeeded.',
                                                                'Example write failed.')
                        orchestration.next(attempt, 'owner_needed' if owner_needed else verdict,
                                           judged=verdict if owner_needed else None, effect=True)
                        self.assertEqual(orchestration.terminal_note, note)
                        self.assertEqual(len(calls), 1)
                        self.assertEqual(calls[0].facts['failed_steps'], 'Example write failed.')
                        self.assertEqual(orchestration.terminal_gap, '' if answer else 'Internal gap.')

    def test_undecided_notes_are_absent(self):
        for outcome, answer in ((OUTCOME_UNAVAILABLE, True), (OUTCOME_DECIDED, None)):
            self.assertIsNone(BinaryDecision(outcome, answer, fixture_confidence(), note='Not decided.').note)


class CliClosingJudgment631(Harness):
    def test_partial_cli_reached_and_owner_needed_keep_the_note_through_storage(self):
        from personal_agent.conversation_projection import TERMINAL_PARTIAL_NOTE
        for owner_needed in (False, True):
            for note in ('', 'The example draft could not be saved.', None):
                with self.subTest(owner_needed=owner_needed, note=note):
                    def work(tools):
                        GoalDecidesOutcome.step(tools, 'browser_read', 'succeeded', evidence={})
                        GoalDecidesOutcome.step(tools, 'browser_type', 'failed', code='tool_failed', effect='none')
                    self.engine.before = work
                    self.engine.answers = ['Please send the example value.']
                    engine = self.script([plan('codex', 'Answer.')])
                    calls = []
                    def judge(context, proposition):
                        if context.purpose != 'goal-reached':return None
                        calls.append(context)
                        return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence(), note=note)
                    engine._judge = judge # #631: replace only the fixture's outcome answer.
                    with mock.patch.object(self.service, 'step_approval_pending', return_value=owner_needed):
                        job, row = self.run_work('Compare example drafts.', key=f'closing-{owner_needed}-{note}')
                    self.assertEqual(row['status'], 'partial')
                    self.assertEqual(row['owner_note'], note if note is not None else TERMINAL_PARTIAL_NOTE)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(self.events(job, 'evaluated')[-1][1]['outcome'],
                                     'owner_needed' if owner_needed else 'reached')


if __name__ == '__main__':
    unittest.main()


class PlanDirectReply749(Harness):
    """Injected engines, real Work executor and finish/delivery, temporary owner store."""

    def setUp(self):
        super().setUp()
        # These Works run in subtest loops over one store; see ``Harness.script``.
        self.same_first_plan = True

    def test_given_facts_reply_finishes_without_worker_or_goal_judgment(self):
        from personal_agent.agent_runtime import MEMORY_OWNER
        from personal_agent.memory_service import MemoryService
        MemoryService(self.store, private_read_sink=MemoryService.NO_EGRESS_GUARD).remember_profile(
            MEMORY_OWNER, 'settings', VOICE_PREFERENCE_KEY, 'Use a brief voice.')
        data = {**plan('codex', ''), 'needs_doing': False,
                'reply': 'The facts already given answer this.',
                'brief': {'notes': '', 'lens': ''}, 'effort': '', 'account_change': False,
                'owner_situation': False, 'technical_work': False, 'confidence': 0.9}
        fixture = self.script([data])
        from test_decision_engine import OPENAI, openai_tool_reply
        from personal_agent.orchestrator import plan_shape
        model = ModelDecisionEngine(ModelAdapter(lambda *args, **kwargs: openai_tool_reply(data)),
                                    lambda: (OPENAI, OPENAI_KEY), audit=self.service.record_decision, now=self.clock)
        scripted = fixture._structured
        def structured(context, question, schema):
            result = scripted(context, question, schema)
            return model.structured(context, question, schema, plan_shape) if context.purpose == PURPOSE else result
        fixture._structured = structured
        with mock.patch('personal_agent.work_executor.time.time', self.clock):
            job, row = self.run_work('What did I already tell you?', owner_words=True)
        self.assertEqual((row['status'], row['response'], row['goal_outcome'], row['effect_state']),
                         ('succeeded', 'The facts already given answer this.', 'answered_by_plan', 'none'))
        self.assertEqual(self.engine.turns, [])
        self.assertEqual(self.transport.bodies, [])
        self.assertEqual(self.asked_goals, [])
        self.assertEqual(len(self.asked_plans), 1)
        self.assertIn('Use a brief voice.', self.asked_plans[0][0].facts['owner_profile'])
        routes = [r for r in self.store.work_decisions(job) if r.get('kind') == 'route']
        self.assertEqual([(r['route'], r['outcome']) for r in routes], [('plan_reply', 'answered_by_plan')])
        self.assertGreaterEqual(routes[0]['elapsed_seconds'], 0)
        audit = self.service.work_information_use(job)
        self.assertEqual(audit['sent_to']['workers'], [])
        self.assertEqual(audit['sent_to']['judgment_ai']['calls'], 1)
        self.assertTrue(any(VOICE_PREFERENCE_KEY in str(item) for item in audit['used']))
        self.assertEqual(self.store.history()[-1]['content'], row['response'])
        with self.store.db() as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM owner_model_upkeep WHERE job_id=?', (job,)).fetchone())

    def test_blockers_delegate_through_the_real_executor(self):
        # Inject only input state after real preparation. Worker execution and settlement stay real.
        for blocker in ('photo', 'attachment', 'account_change', 'owner_situation', 'technical_work',
                        'ask_location', 'preview', 'steer', 'continuation', 'later_attempt', 'empty'):
            with self.subTest(blocker=blocker):
                self.script([{**plan('codex', ''), 'needs_doing': False,
                              'reply': '' if blocker == 'empty' else 'DIRECT'}], goals=[True])
                prepare = self.service._prepare_worker_turn
                def prepared(run):
                    step = prepare(run)
                    if blocker == 'photo':run.photo_file_ids = ['photo']
                    elif blocker == 'attachment':run.turn_provenance.add('owner-context-inbox')
                    elif blocker in ('account_change', 'owner_situation', 'technical_work'):
                        setattr(run.attempt, blocker, True)
                    elif blocker == 'ask_location':run.attempt.ask_location = 'Where?'
                    elif blocker == 'preview':run.attempt.preview = {'understanding': 'Preview', 'steps': []}
                    elif blocker == 'steer':run.attempt.steer = True
                    elif blocker == 'continuation':run.continued = {'work_id': 'earlier'}
                    elif blocker == 'later_attempt':run.attempt.number = 2
                    return step
                before = len(self.engine.turns)
                with mock.patch.object(self.service, '_prepare_worker_turn', side_effect=prepared):
                    job, row = self.run_work('Request with ' + blocker)
                self.assertEqual(len(self.engine.turns), before + 1)
                self.assertEqual(len(self.asked_goals), 1)
                self.assertNotEqual(row['response'], 'DIRECT')
                self.assertEqual(row['goal_outcome'], 'reached')
                self.assertFalse(any(r.get('route') == 'plan_reply' for r in self.store.work_decisions(job)))

    def test_a_reply_to_a_request_that_needs_something_done_is_delegated(self):
        """#2124: the plan can book, keep or change nothing, so its "I will remind you" never goes out."""
        words_only = {'needs_doing': False}
        # A route that left the answer out is never read as "only words".
        for name, answers in (('asked', {'needs_doing': True}), ('left-out', {})):
            with self.subTest(name=name):
                before = len(self.engine.turns)
                self.script([{**plan('codex', ''), **answers, 'reply': 'I will remind you at three.',
                              'acknowledgement': 'Setting it up.'}], goals=[True])
                job, row = self.run_work('Remind me at three.', key='promise-' + name)
                self.assertEqual(len(self.engine.turns), before + 1)
                self.assertEqual((row['status'], row['goal_outcome']), ('succeeded', 'reached'))
                self.assertNotIn('I will remind you', row['response'])
                self.assertNotIn('I will remind you', str(self.engine.turns[-1]))
                self.assertEqual([g.facts['reply'] for g in self.asked_goals], ['cli answer'])
                planned = self.events(job, 'planned')[0][1]
                self.assertEqual({key: planned[key] for key in words_only},
                                 {key: bool(answers.get(key)) for key in words_only})
                self.assertFalse(any(r.get('route') == 'plan_reply' for r in self.store.work_decisions(job)))

    def test_a_reply_the_plan_calls_words_only_is_sent_without_any_judgment(self):
        """The live path #2124 found: nothing after the plan reads its reply, so its own answer has to be right."""
        self.script([{**plan('codex', ''), 'needs_doing': False, 'reply': 'I will remind you at three.'}])
        job, row = self.run_work('Remind me at three.')
        self.assertEqual((row['response'], row['goal_outcome']), ('I will remind you at three.', 'answered_by_plan'))
        self.assertEqual((self.engine.turns, self.asked_goals), ([], []))
        self.assertIs(self.events(job, 'planned')[0][1]['needs_doing'], False)

    def test_needs_doing_is_asked_before_the_reply_and_typed(self):
        from personal_agent.orchestrator import plan_shape
        schema = plan_schema([{'id': 'codex'}])
        names = list(schema['properties'])
        self.assertLess(names.index('needs_doing'), names.index('reply'))
        self.assertIn('needs_doing', schema['required'])
        for value in ('true', 1, None):
            self.assertFalse(plan_shape({**plan('codex', ''), 'reply': '', 'needs_doing': value}))

    def test_redelegation_reply_is_not_used(self):
        self.script([plan('codex', ''), {**plan('codex', 'Correct the observed gap.'), 'needs_doing': False, 'reply': 'DIRECT'}],
                    goals=[False, True])
        self.engine.answers = ['first', 'second']
        _job, row = self.run_work('Please answer the request.')
        self.assertEqual(len(self.engine.turns), 2)
        self.assertEqual(row['response'], 'second')
        self.assertEqual(len(self.asked_goals), 2)

    def test_reply_is_required_typed_and_bounded(self):
        from personal_agent.orchestrator import REPLY_CHARS, plan_shape
        data = plan('codex', '')
        self.assertIn('reply', plan_schema([{'id': 'codex'}])['required'])
        for value in (None, 1, True, [], {}):
            self.assertFalse(plan_shape({**data, 'reply': value}))
        missing = dict(data)
        missing.pop('reply')
        self.assertFalse(plan_shape(missing))
        self.script([{**data, 'needs_doing': False, 'reply': 'x' * (REPLY_CHARS + 1)}])
        _job, row = self.run_work('Answer from the facts.')
        self.assertEqual(row['response'], 'x' * REPLY_CHARS)
        self.assertEqual(self.engine.turns, [])

    def test_malformed_reply_is_a_malformed_plan(self):
        from test_decision_engine import OPENAI, ScriptedTransport, openai_tool_reply
        data = {**plan('codex', ''), 'brief': {'notes': '', 'lens': ''}, 'effort': '',
                'account_change': False, 'owner_situation': False, 'technical_work': False,
                'reply': [], 'confidence': 0.9}
        engine = ModelDecisionEngine(ModelAdapter(lambda *args, **kwargs: openai_tool_reply(data)),
                                     lambda: (OPENAI, OPENAI_KEY), audit=self.service.record_decision)
        self.service.use_decision_engine(engine)
        job, row = self.run_work('Answer from the facts if possible.')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertEqual(self.events(job, 'fallback')[0][1]['code'], 'plan_malformed')

    def test_changed_inputs_discard_the_speculative_reply(self):
        calls = []
        def make(request, reply):
            def structured(context, question, schema):
                calls.append(context.facts['owner_request'])
                return decided({**plan('a', ''), 'needs_doing': False, 'reply': reply})
            return Orchestration(ConversationJudgments(FixtureDecisionEngine(structured=structured)),
                                 OrchestrationUnit.catalogue(self), request=request)
        speculative = make('Old request', 'STALE').early_plan()
        final = make('Changed request', 'CURRENT').first(early=EarlyPlan.future(speculative))
        self.assertEqual(final.reply, 'CURRENT')
        self.assertEqual(calls, ['Old request', 'Changed request'])

    def test_unoffered_location_question_or_preview_still_blocks_the_reply(self):
        for extra in ({'ask_location': 'Where?'},
                      {'preview': {'understanding': 'A preview', 'approach': '', 'steps': []}}):
            with self.subTest(extra=extra):
                self.script([{**plan('codex', ''), 'needs_doing': False, 'reply': 'DIRECT', **extra}], goals=[True])
                before = len(self.engine.turns)
                _job, row = self.run_work('Please handle this.', key='raw-blocker-' + str(extra))
                self.assertEqual(len(self.engine.turns), before + 1)
                self.assertNotEqual(row['response'], 'DIRECT')


class SecretRedactionPlan(Harness):
    """#772: cached/uncached facts and receipts across the real early/final plan boundary."""

    def test_early_and_final_plan_share_one_key_read_and_identical_redaction(self):
        from cryptography.fernet import Fernet
        from personal_agent import api_requests
        from personal_agent.api_credentials import ApiCredentials, PREFIX, STATE_PREFIX
        from personal_agent.browser_jar import MemoryKey
        key = mock.Mock(wraps=MemoryKey(Fernet.generate_key()))
        self.store.api_slot_key = key
        secret, state = 'plan-secret-772"\\한글', 'plan-state-token-' + 'x' * 24
        api_requests.save_slot(self.store, 'fixture', ['api.example.com'], secret, encrypted=True)
        self.assertTrue(ApiCredentials(self.store).write_state('fixture', api_requests.slots(self.store)['fixture'],
                                                              json.dumps({'token': state})))
        # Both an earlier message and the current request traverse the real redactor.
        with self.store.db() as db:
            db.execute('INSERT INTO messages(role,content,created) VALUES (?,?,?)',
                       ('user', secret + ' ' + state, self.clock()))
        ident = self.store.enqueue(secret + ' ' + state, 'secret-plan-772')
        job = self.store.job(ident)
        sections = {'profile': 'profile.' + secret + ': value',
                    'current_context': EarlyPlan.clock('2026-10-14T12:00+09:00 Wed')}
        spliced = [{'kind': 'file', 'ref': secret, 'label': state + ' 한글 " \\'}]

        def run():
            self.script([plan('codex', '')])
            budget = WorkBudget(clock=lambda: 1)
            early = self.service.early_work_plan(job, job['message'], budget)
            self.assertIsNotNone(early)
            orchestration = self.service.work_orchestration(job, job['message'], self.store.history(), sections, budget)
            # Use precisely the early inputs so first exercises the reuse boundary.
            matching = self.service.work_orchestration(
                job, job['message'], self.service.history_for_models(self.store.history()),
                {'profile': self.service.owner_profile_snapshot(job['message']),
                 'current_context': self.service.current_context_text(job), 'prepared': self.service.prepared_text(job)}, budget)
            self.assertTrue(matching.first(early=EarlyPlan.future(early)).planned)
            facts = orchestration._plan_context(orchestration.catalogue.available()).facts
            refs = self.service.owner_information_refs(sections, spliced)
            receipt = self.store.turn_provenance(ident)['owner_information']
            return json.dumps([self.asked_plans[-1][0].facts, facts, refs, receipt], ensure_ascii=False).encode()

        # Baseline is the original implementation, with decryption and the entire
        # redaction boundary intact; only memoization is bypassed.
        def uncached(store):
            records = store.secret_items(PREFIX)
            credentials = ApiCredentials(store)
            if not records:
                return ()
            states = []
            for token in store.secret_items(STATE_PREFIX).values():
                try:
                    states.extend(credentials._state_strings(token))
                except Exception:
                    continue
            return credentials.values(records) + tuple(states)

        with mock.patch.object(api_requests, 'encrypted_secret_values', uncached):
            baseline = run()
        # #819: the per-revision material the baseline read is dropped, so this run reads it itself.
        self.store._known_secret_material = None
        key.get.reset_mock()
        cached = run()
        self.assertEqual(key.get.call_count, 1)
        self.assertEqual(cached, baseline)
        self.assertNotIn(secret.encode(), cached)
        self.assertNotIn(state.encode(), cached)
        self.assertIn(b'[redacted]', cached)
        self.assertTrue(ApiCredentials(self.store).write_state('fixture', api_requests.slots(self.store)['fixture'],
                                                              json.dumps({'token': state + '-rotated'})))
        key.get.reset_mock()
        run()
        self.assertEqual(key.get.call_count, 1, 'a new ciphertext revision is decrypted once too')


class RecallPlan883(unittest.TestCase):
    catalogue=OrchestrationUnit.catalogue
    # Inherit the fixture builders without running the parent unit tests again.
    def make(self, answers, *, profile='request-only profile', redact=None):
        calls=[]
        def transport(context, question, schema):
            calls.append(context)
            value=answers.pop(0)
            return value if isinstance(value,StructuredDecision) else decided(value)
        orchestration=Orchestration(ConversationJudgments(FixtureDecisionEngine(structured=transport)),
            self.catalogue(),request='request',sections={'profile':profile})
        if redact is not None: orchestration._redact=redact
        return orchestration,calls

    def test_recall_query_schema_is_bounded_and_empty_means_optional(self):
        from personal_agent.orchestrator import plan_shape
        schema=plan_schema(self.catalogue().available(),ask_location=True,preview=True)
        self.assertEqual(set(schema['required']),set(schema['properties']))
        self.assertEqual(schema['properties']['recall_query']['type'],'string')
        self.assertIn('500',schema['properties']['recall_query']['description'])
        for value in ('', '   ', None):
            data=plan('a','')
            if value is not None:data['recall_query']=value
            else:data.pop('recall_query')
            self.assertTrue(plan_shape(data))
            orch,calls=self.make([data])
            self.assertEqual(orch.first().recall_query,'')
            self.assertEqual(len(calls),1)

    def test_recall_query_invalid_type_or_size_falls_back_without_another_call(self):
        for value in (None,True,[],{},'x'*501):
            with self.subTest(value=type(value)):
                data=dict(plan('b','keep notes'),brief={'notes':'keep notes','lens':'keep lens'},
                          recall_query=value,account_change=True,owner_situation=True,technical_work=True)
                orch,calls=self.make([data])
                orch.catalogue.default='b'
                attempt=orch.first()
                self.assertTrue(attempt.planned)
                self.assertEqual((attempt.worker,attempt.notes,attempt.lens),('b','keep notes','keep lens'))
                self.assertTrue(attempt.account_change and attempt.owner_situation and attempt.technical_work)
                self.assertEqual(attempt.recall_query,value[:500] if isinstance(value,str) else '')
                self.assertEqual(len(calls),1)
        for answer in (decided(dict(plan('a',''),recall_query='rejected'),0.1),
                       dict(plan('unknown',''),recall_query='rejected'),
                       StructuredDecision(OUTCOME_MALFORMED,dict(plan('a',''),recall_query='rejected'))):
            orch,calls=self.make([answer])
            self.assertFalse(orch.first().recall_query)
            self.assertEqual(len(calls),1)

    def test_wire_missing_or_invalid_selector_does_not_add_transport_call(self):
        from test_decision_engine import OPENAI, ScriptedTransport, openai_tool_reply
        for value in ('missing',None,True,[],{},'x'*501,''):
            with self.subTest(value=type(value)):
                data={**plan('b','keep notes'),'effort':'','brief':{'notes':'keep notes','lens':'keep lens'},
                      'account_change':True,'owner_situation':True,'technical_work':True,'confidence':0.9}
                if value == 'missing':data.pop('recall_query')
                else:data['recall_query']=value
                transport=ScriptedTransport(openai_tool_reply(data))
                engine=ModelDecisionEngine(ModelAdapter(transport),lambda:(OPENAI,OPENAI_KEY))
                orch=Orchestration(ConversationJudgments(engine),self.catalogue(),request='request')
                orch.catalogue.default='b'
                attempt=orch.first()
                self.assertTrue(attempt.planned)
                self.assertEqual((attempt.worker,attempt.notes,attempt.lens),('b','keep notes','keep lens'))
                self.assertTrue(attempt.account_change and attempt.owner_situation and attempt.technical_work)
                self.assertEqual(attempt.recall_query,value[:500] if isinstance(value,str) and value!='missing' else '')
                self.assertEqual(len(transport.calls),1)
                schema=transport.calls[0]['body']['tools'][0]['parameters']
                self.assertEqual(set(schema['required']),set(schema['properties']))
                self.assertIn('recall_query',schema['required'])
        # Only the declared optional field may be absent; reply remains mandatory.
        data.pop('reply')
        transport=ScriptedTransport(openai_tool_reply(data))
        engine=ModelDecisionEngine(ModelAdapter(transport),lambda:(OPENAI,OPENAI_KEY))
        orch=Orchestration(ConversationJudgments(engine),self.catalogue(),request='request')
        self.assertFalse(orch.first().planned)
        self.assertEqual(len(transport.calls),1)

    def test_plan_wire_schema_uses_existing_supported_keywords(self):
        # Reuse the existing transport.calls -> parameters schema inspection.
        from test_decision_engine import OPENAI, ScriptedTransport, openai_tool_reply
        transport=ScriptedTransport(openai_tool_reply({'choices':[],'confidence':0.9}),
                                    openai_tool_reply({'answer':True,'confidence':0.9}))
        engine=ModelDecisionEngine(ModelAdapter(transport),lambda:(OPENAI,OPENAI_KEY))
        # An array-shaped schema production already sends: the owner-model upkeep's ``structured`` answer.
        from personal_agent.owner_model import SCHEMA as UPKEEP_SCHEMA
        engine.structured(DecisionContext('fixture'),'upkeep',UPKEEP_SCHEMA)
        engine.judge(DecisionContext('fixture'),'judge')
        def keywords(schema):
            found=set(schema)
            for child in schema.get('properties',{}).values():found |= keywords(child)
            if isinstance(schema.get('items'),dict):found |= keywords(schema['items'])
            return found
        allowed={'description'}  # Existing schema annotation, not a validation constraint.
        for call in transport.calls:
            schema=call['body']['tools'][0]['parameters']
            allowed |= keywords(schema)
            self.assertNotIn('uniqueItems',keywords(schema))
        schema=plan_schema(self.catalogue().available(),ask_location=True,preview=True)
        self.assertLessEqual(keywords(schema),allowed)
        self.assertNotIn('maxLength',keywords(schema))
        self.assertNotIn('minLength',keywords(schema))

    def test_recall_query_is_redacted_before_attempt_storage_and_digest(self):
        orch,calls=self.make([dict(plan('a',''),recall_query='secret needle')],
                            redact=lambda text:text.replace('secret','[redacted]'))
        attempt=orch.first()
        self.assertEqual(attempt.recall_query,'[redacted] needle')
        from personal_agent.orchestrator import digest
        self.assertEqual(attempt.digest,digest({'notes':'','recall_query':'[redacted] needle'}))

    def test_changed_recall_query_changes_attempt_identity(self):
        orch,_=self.make([])
        first,_=orch.validate(dict(plan('a',''),recall_query='alpha'),orch.catalogue.available(),1)
        orch.failed.add((first.signature,first.digest,first.context_digest))
        repeated,why=orch.validate(dict(plan('a',''),recall_query='alpha'),orch.catalogue.available(),2)
        self.assertIsNone(repeated);self.assertEqual(why,'repeat')
        changed,_=orch.validate(dict(plan('a',''),recall_query='beta'),orch.catalogue.available(),2)
        self.assertIsNotNone(changed)
        self.assertNotEqual(first.digest,changed.digest)

    def test_matching_early_plan_reuses_one_call_and_its_query(self):
        from concurrent.futures import Future
        orch,calls=self.make([dict(plan('a',''),recall_query='accepted')])
        early=Future();early.set_result(orch.early_plan())
        attempt=orch.first(early=early)
        self.assertEqual(attempt.recall_query,'accepted')
        self.assertTrue(orch.early_used);self.assertEqual(len(calls),1)

    def test_stale_early_query_is_not_used_by_final_attempt(self):
        from concurrent.futures import Future
        orch,calls=self.make([dict(plan('a',''),recall_query='stale'),dict(plan('a',''),recall_query='fresh')])
        early=Future();early.set_result(orch.early_plan())
        orch.request='changed request'
        self.assertEqual(orch.first(early=early).recall_query,'fresh')
        self.assertFalse(orch.early_used);self.assertEqual(len(calls),2)

    def test_replan_sees_request_only_profile_but_judgment_sees_actual_worker_profile(self):
        orch,calls=self.make([dict(plan('a',''),recall_query='selected'),plan('b','')])
        orch.first()
        orch.worker_context({'profile':'actual worker profile','conversation':[]})
        self.assertIn('actual worker profile',orch._owner_context())
        orch._ask(orch.catalogue.available())
        self.assertEqual([c.facts['owner_profile'] for c in calls],['request-only profile']*2)

    def test_steer_continuation_does_not_reuse_unresolved_old_query(self):
        orch,calls=self.make([dict(plan('a',''),recall_query='old query')])
        first=orch.first()
        following=orch.continue_for_steers(first,'correction',1)
        self.assertEqual(following.recall_query,'');self.assertTrue(following.steer)
        self.assertNotEqual(first.digest,following.digest)
        self.assertEqual(len(calls),1)


class RecallShortCircuits883(Harness):
    def test_empty_selector_reply_and_location_park_do_not_build_worker_recall(self):
        with mock.patch.object(self.service,'worker_profile_snapshot',wraps=self.service.worker_profile_snapshot) as refresh:
            self.script([dict(plan('codex',''),reply='given facts suffice',recall_query='',needs_doing=False)])
            self.run_work('request')
            refresh.assert_not_called()
        self.assertEqual(len(self.asked_plans),1)
        self.script([dict(plan('codex',''),ask_location='Where?',location_button='Share',recall_query='unused')])
        with mock.patch.object(self.service,'location_requester',return_value=lambda *a:None), \
                mock.patch.object(self.service,'plan_asked_location',return_value=True), \
                mock.patch.object(self.service,'worker_profile_snapshot') as refresh:
            self.run_work('location request')
            refresh.assert_not_called()
        self.assertEqual(len(self.asked_plans),2)


class PlanSeesInstalledSkills(unittest.TestCase):
    """#1503: the plan reads the Work's catalogue and names fitting methods in brief.skills."""

    def make(self, plans, **kwargs):
        pending = iter(plans)
        self.plans, self.events = [], []

        def plan_call(context, question, schema):
            self.plans.append(context)
            return decided(next(pending))

        engine = FixtureDecisionEngine(structured=plan_call)
        return Orchestration(ConversationJudgments(engine), OrchestrationUnit.catalogue(None),
                             request='Check the market before the open.',
                             record=lambda status, detail: self.events.append((status, detail)), **kwargs)

    def test_the_catalogue_is_a_plan_fact_only_when_the_work_has_skills(self):
        from personal_agent.orchestrator import SKILLS_NOTE
        catalogue = '- methods/intraday: A method for intraday trading on short closed bars.'
        with_skills = self.make([plan('a', '')], sections={'skills': catalogue})
        with_skills.first()
        self.assertEqual(self.plans[-1].facts['installed_skills'], SKILLS_NOTE + '\n' + catalogue)
        without = self.make([plan('a', '')], sections={})
        without.first()
        self.assertNotIn('installed_skills', self.plans[-1].facts)

    def test_the_catalogue_fact_is_bounded(self):
        from personal_agent.orchestrator import SKILLS_FACT_CHARS, SKILLS_NOTE
        orchestration = self.make([plan('a', '')], sections={'skills': 'x' * (SKILLS_FACT_CHARS + 50)})
        orchestration.first()
        self.assertEqual(len(self.plans[-1].facts['installed_skills']), len(SKILLS_NOTE) + 1 + SKILLS_FACT_CHARS)

    def test_the_lens_reaches_the_worker_brief_and_the_attempt_event(self):
        lens = 'An investment adviser: lead with the decision and the risk.'
        orchestration = self.make([{**plan('a', ''), 'brief': {'notes': '', 'lens': lens, 'needs': ''}}],
                                  sections={'skills': '- methods/intraday: A method.'})
        attempt = orchestration.first()
        self.assertTrue(attempt.planned)
        self.assertIn(lens, attempt.brief())
        # #1494: the lens shapes the answer as that professional's judgment, the request's items briefly after it.
        self.assertIn('Lead with the judgment this professional would give the owner now', attempt.brief())
        self.assertIn('Items the request lists still appear', attempt.brief())
        recorded = [detail for _, detail in self.events if isinstance(detail, dict) and detail.get('attempt') == 1]
        self.assertTrue(recorded)
        self.assertEqual(recorded[0].get('lens'), lens)

    def test_no_lens_records_no_lens_key(self):
        orchestration = self.make([plan('a', '')])
        orchestration.first()
        self.assertFalse(any('lens' in detail for _, detail in self.events if isinstance(detail, dict)))

    def test_the_planner_and_worker_texts_state_the_method_route(self):
        from personal_agent.agent_runtime import SKILLS_HEADING
        from personal_agent.orchestrator import SKILLS_NOTE
        self.assertIn('In brief.skills list the ids here', SKILLS_NOTE)
        self.assertIn('load it with skill_load before you work', SKILLS_HEADING)


class PlanSkillsThroughWork(Harness):
    """#1469: a Work with installed skills hands the plan the same catalogue the worker is offered."""

    def test_the_plan_reads_the_bundled_catalogue_and_the_early_plan_is_reused(self):
        from personal_agent.skills import SETTINGS_KEY
        self.store.put(SETTINGS_KEY, {'enabled': True})
        catalogue = self.service.skill_binding().catalogue_text()
        self.assertTrue(catalogue)
        self.script([plan('codex', '')], goals=[True])
        _, row = self.run_work('장 전 점검해줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.asked_plans), 1)  # the #1261 early plan asked over the same catalogue
        self.assertTrue(self.asked_plans[0][0].facts['installed_skills'].endswith('\n' + catalogue))

    def test_skills_off_sends_no_catalogue_fact(self):
        from personal_agent.skills import SETTINGS_KEY
        self.store.put(SETTINGS_KEY, {'enabled': False})
        self.assertIsNone(self.service.skill_binding())
        self.script([plan('codex', '')], goals=[True])
        _, row = self.run_work('장 전 점검해줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertNotIn('installed_skills', self.asked_plans[0][0].facts)
