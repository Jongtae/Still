"""SEC-PROGRESS-01 / #718: observed steps stay available during Work.

The model writes the wording (an optional ``status`` on every tool call); Still
validates, bounds and redacts it, records it on the call's own ``running`` event
and exposes it only while that call runs.  Without a status the line is generic,
keyed on the tool kind plus the host or query of the observed arguments.  The
CLI route streams its own search items while the run is live.

Evidence class: automated synthetic/fixture only.  The service tests drive the
real ingest -> worker -> presence path with a scripted model and a fake Telegram
transport on a fake clock; the CLI tests run a real child process that emits
events over time.  No live Telegram, model or CLI call is made or claimed.
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from personal_agent.agent_runtime import (DEFINITIONS, STATUS_ARGUMENT, STATUS_MAX, Capabilities, action_definitions,
                                          bounded_status, progress_step, recorded_calls, split_status)
from personal_agent.bounded_execution import (AgentOSMcpTools, BoundedExecutionAdapter, bounded_run,
                                              live_native_search_steps, live_progress_reader)
from personal_agent.subscription_engines import SubscriptionEngines
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore

CHAT = 4242
GENERATION = 'g1'
SECRET = 'zq9Wm4LtHv82PkXr'
from personal_agent.telegram_presence import (DEFAULT_STEP_TEXT, NO_STEP_LINE, RETRY_STEP_TEXT, WaitState,
                                              draft_step, draft_step_details, step_line)
from personal_agent.telegram_locale import ai_text



def running(tool, step, call_id=None, created=1.0):
    trace = {'step': step, **({'call_id': call_id} if call_id else {})}
    return {'tool': tool, 'status': 'running', 'created': created, 'trace': trace}


def finished(tool, call_id=None, status='succeeded', created=2.0):
    return {'tool': tool, 'status': status, 'created': created, 'trace': {'call_id': call_id} if call_id else {}}


class StatusArgumentTests(unittest.TestCase):
    def test_every_model_facing_tool_offers_the_optional_generic_status(self):
        tools = {d['function']['name']: {'id': d['function']['name'], 'host_action': d['function']['name']}
                 for d in DEFINITIONS}
        for definition in action_definitions(tools, set(tools)):
            parameters = definition['function']['parameters']
            with self.subTest(tool=definition['function']['name']):
                self.assertEqual(parameters['properties'][STATUS_ARGUMENT]['type'], 'string')
                self.assertNotIn(STATUS_ARGUMENT, parameters['required'], 'the status is optional')
        # No host action declares a status of its own that the display field would shadow.
        for definition in DEFINITIONS:
            self.assertNotIn(STATUS_ARGUMENT, definition['function']['parameters']['properties'])

    def test_status_is_split_off_before_anything_else_reads_the_arguments(self):
        args, status = split_status({'query': 'x', 'status': '찾는 중'})
        self.assertEqual((args, status), ({'query': 'x'}, '찾는 중'))
        self.assertEqual(split_status({'query': 'x'}), ({'query': 'x'}, None))

    def test_status_is_bounded_single_line_and_redacted(self):
        self.assertEqual(bounded_status('  한 줄로\n\t정리  '), '한 줄로 정리')
        long = bounded_status('가' * 100)
        self.assertEqual(len(long), STATUS_MAX)
        self.assertTrue(long.endswith('…'))
        self.assertIsNone(bounded_status(''))
        self.assertIsNone(bounded_status(42))
        self.assertNotIn('sk-abcdef123456', bounded_status('키 sk-abcdef123456 확인'))
        self.assertNotIn(SECRET, bounded_status(f'{SECRET} 넣는 중', lambda text: text.replace(SECRET, '[redacted]')))
        # A redactor that fails withholds the status rather than showing it unredacted.
        self.assertIsNone(bounded_status('x', lambda text: 1 / 0))

    def test_step_targets_come_from_observed_arguments_only(self):
        self.assertEqual(progress_step('browser_open', {'url': 'https://shop.example/a?q=1', 'effect': 'read'}),
                         {'action': 'browser_open', 'host': 'shop.example'})
        self.assertEqual(progress_step('web_search', {'query': '오늘 환율'}, '환율을 찾고 있어요'),
                         {'action': 'web_search', 'status': '환율을 찾고 있어요', 'query': '오늘 환율'})

    def test_typed_browser_text_never_becomes_step_text(self):
        step = progress_step('browser_type', {'target': '3', 'text': 'hunter2-pass', 'effect': 'mutate'},
                             'hunter2-pass 입력하는 중')
        self.assertNotIn('status', step, 'a typing status could echo what was typed')
        self.assertNotIn('hunter2', json.dumps(step, ensure_ascii=False))

    def test_payment_step_is_marked_for_the_approval_prompt_only(self):
        step = progress_step('browser_click', {'target': '9', 'effect': 'payment'}, '결제 버튼을 누르는 중')
        self.assertEqual(step, {'action': 'browser_click', 'approval': True})
        self.assertIsNone(step_line(step))

    def test_recorded_model_calls_keep_only_the_bounded_redacted_status(self):
        tools = {'web_search': {'host_action': 'web_search'}}
        calls = [{'id': 'c1', 'function': {'name': 'web_search', 'arguments': json.dumps(
            {'query': 'q', 'status': f'{SECRET} 찾는 중 ' + '가' * 80})}}]
        [call] = recorded_calls(calls, tools, lambda text: text.replace(SECRET, '[redacted]'))
        recorded = json.loads(call['function']['arguments'])
        self.assertNotIn(SECRET, recorded['status'])
        self.assertLessEqual(len(recorded['status']), STATUS_MAX)
        self.assertEqual(recorded['query'], 'q')

    def test_the_mcp_facade_never_passes_the_status_to_the_tool(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = QuickStore(Path(tmp.name) / 'data')
        caps = Capabilities(store, None, {}, '', 'job', lambda *a: None, document_access=False,
                            allowed_tools={'list_notes'})
        seen = []
        caps.execute = lambda name, args: seen.append(args) or {'notes': []}
        AgentOSMcpTools(caps).call('list_notes', {'status': '메모 보는 중'})
        self.assertEqual(seen, [{}])


class StepLineTests(unittest.TestCase):
    def test_before_any_call_there_is_no_step_line(self):
        self.assertEqual(draft_step([]), (NO_STEP_LINE, False))

    def test_model_status_wins_and_generic_lines_are_keyed_on_kind_and_target(self):
        self.assertEqual(step_line({'action': 'web_search', 'status': '환율을 찾고 있어요', 'query': 'q'}), '환율을 찾고 있어요')
        self.assertEqual(step_line({'action': 'web_search', 'query': '오늘 환율'}), "웹에서 '오늘 환율' 찾아보고 있어요")
        self.assertEqual(step_line({'action': 'web_search'}), '웹에서 찾아보고 있어요')
        self.assertEqual(step_line({'action': 'browser_open', 'host': 'shop.example'}), 'shop.example 열어 보고 있어요')
        self.assertEqual(step_line({'action': 'browser_type'}, last_host='shop.example'), 'shop.example에 입력하고 있어요')
        self.assertEqual(step_line({'action': 'weather'}), '날씨 보고 있어요')
        self.assertEqual(step_line({'action': 'unknown_kind'}), DEFAULT_STEP_TEXT)

    def test_a_masked_line_shows_the_rest_of_its_words(self):
        """#819: a mark stands only where the credential was; the line is not replaced by the dots."""
        self.assertEqual(step_line({'action': 'web_search', 'status': '[redacted] 넣는 중'}),
                         ai_text('[redacted] 넣는 중'))
        self.assertEqual(step_line({'action': 'browser_open', 'host': 'shop.example', 'status': "'예약 - [redacted]' 여는 중"}),
                         ai_text("'예약 - [redacted]' 여는 중"))
        self.assertNotEqual(step_line({'action': 'web_search', 'query': 'token [redacted] 후기'}), NO_STEP_LINE)
        events = [running('web_search', {'action': 'web_search', 'status': '[redacted] 찾는 중'}, 'c1')]
        self.assertEqual(draft_step(events), (ai_text('[redacted] 찾는 중'), False))

    def test_a_line_that_could_not_be_redacted_is_never_shown(self):
        def broken(text):
            raise ValueError
        self.assertEqual(step_line({'action': 'web_search', 'status': '찾는 중'}, clean=broken), NO_STEP_LINE)

    def test_a_step_is_shown_only_while_its_call_runs(self):
        events = [running('web_search', {'action': 'web_search', 'status': '찾는 중'}, 'c1')]
        self.assertEqual(draft_step(events), ('찾는 중', False))
        self.assertEqual(draft_step_details(events), ('찾는 중', False, (None, 1.0, 'web_search', 'c1')))
        events.append(finished('web_search', 'c1'))
        self.assertEqual(draft_step(events), (NO_STEP_LINE, False))
        self.assertIsNone(draft_step_details(events)[2])

    def test_same_visible_line_on_a_new_call_is_a_new_step_identity(self):
        events = [running('web_search', {'action': 'web_search', 'status': '찾는 중'}, 'c1')]
        first = draft_step_details(events)[2]
        events.append(running('web_search', {'action': 'web_search', 'status': '찾는 중'}, 'c2', created=3.0))
        self.assertEqual(draft_step(events)[0], '찾는 중')
        self.assertNotEqual(draft_step_details(events)[2], first)

    def test_a_call_that_never_ran_shows_nothing(self):
        # Refused before its running event (invalid arguments, repeat path): no step exists.
        events = [finished('web_search', 'c9', status='failed')]
        self.assertEqual(draft_step(events), (NO_STEP_LINE, False))
        # A terminal event of another call does not close the call in flight.
        events = [running('web_search', {'action': 'web_search', 'status': '찾는 중'}, 'c1'),
                  finished('web_search', 'c2', status='failed')]
        self.assertEqual(draft_step(events), ('찾는 중', False))

    def test_a_later_call_uses_the_host_an_earlier_observed_call_opened(self):
        events = [running('browser_open', {'action': 'browser_open', 'host': 'shop.example'}),
                  finished('browser_open'),
                  running('browser_click', {'action': 'browser_click'}, created=3.0)]
        self.assertEqual(draft_step(events), ('shop.example에서 고르고 있어요', False))

    def test_payment_step_in_flight_hides_the_wait_status_line(self):
        events = [running('browser_click', {'action': 'browser_click', 'approval': True})]
        self.assertEqual(draft_step(events), (None, True))

    def test_a_newer_live_cli_step_overrides_and_its_completion_closes_it(self):
        events = [running('list_notes', {'action': 'list_notes'}, created=1.0), finished('list_notes', created=2.0)]
        live = {'at': 3.0, 'running': True, 'id': 'ws1', 'step': {'action': 'web_search', 'query': '환율'}}
        self.assertEqual(draft_step(events, live), ("웹에서 '환율' 찾아보고 있어요", False))
        self.assertEqual(draft_step(events, {**live, 'running': False}), (NO_STEP_LINE, False))
        # An older live step does not hide a newer bridge call in flight.
        events.append(running('weather', {'action': 'weather'}, created=4.0))
        self.assertEqual(draft_step(events, live), ('날씨 보고 있어요', False))


class OrchestratedAttemptLineTests(unittest.TestCase):
    """#710/#718/#740: a re-delegated attempt announces itself without the plan's reasoning."""

    def planned(self, attempt, text, created):
        return {'tool': 'orchestrator', 'status': 'planned', 'created': created, 'trace': {'attempt': attempt, 'text': text}}

    def test_attempts_never_show_the_plan_text_and_a_retry_is_announced_generically(self):
        events = [self.planned(1, '1번째 시도: Codex · 기본 모델 — 현재 위치가 없어 추가 확인이 필요', 1.0)]
        self.assertEqual(draft_step(events), (NO_STEP_LINE, False), 'the first attempt announces nothing')
        events += [running('web_search', {'action': 'web_search', 'query': '환율'}, 'c1', created=2.0)]
        self.assertEqual(draft_step(events), ("웹에서 '환율' 찾아보고 있어요", False))
        events += [finished('web_search', 'c1', created=3.0),
                   {'tool': 'orchestrator', 'status': 'evaluated', 'created': 4.0, 'trace': {'text': '목표 미달'}}]
        self.assertEqual(draft_step(events), (NO_STEP_LINE, False), 'an evaluation is not a step')
        events += [self.planned(2, '2번째 시도: Claude Code · 기본 모델 — 다른 경로', 5.0)]
        text, _ = draft_step(events)
        self.assertEqual(text, RETRY_STEP_TEXT)
        self.assertNotIn('다른 경로', text)
        events += [running('weather', {'action': 'weather'}, 'c2', created=6.0)]
        self.assertEqual(draft_step(events), ('날씨 보고 있어요', False), 'the retry line gives way to its steps')

    def test_attempt_one_closes_an_earlier_step_line(self):
        """#753: attempt 1 planned after a preflight step does not keep that step's line."""
        events = [running('web_search', {'action': 'web_search', 'query': 'q'}, 'c0', created=0.5),
                  self.planned(1, '1번째 시도: Codex · 기본 모델 — 이유', 1.0)]
        self.assertEqual(draft_step(events), (NO_STEP_LINE, False))

    def test_a_fallback_attempt_announces_nothing(self):
        events = [{'tool': 'orchestrator', 'status': 'fallback', 'created': 1.0, 'trace': {'text': '기본 AI로 진행'}}]
        self.assertEqual(draft_step(events), (NO_STEP_LINE, False))


class LiveCliParsingTests(unittest.TestCase):
    def test_codex_and_claude_search_items_are_read_as_they_stream(self):
        self.assertEqual(live_native_search_steps('codex', {'type': 'item.started', 'item': {
            'id': 'ws1', 'type': 'web_search', 'query': '환율'}}), [{'id': 'ws1', 'state': 'running', 'query': '환율'}])
        self.assertEqual(live_native_search_steps('codex', {'type': 'item.completed', 'item': {
            'id': 'ws1', 'type': 'web_search', 'action': {'type': 'search', 'query': '환율'}}}),
            [{'id': 'ws1', 'state': 'done', 'query': '환율'}])
        self.assertEqual(live_native_search_steps('codex', {'type': 'item.started', 'item': {'type': 'mcp_tool_call'}}), [])
        self.assertEqual(live_native_search_steps('claude-code', {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 't1', 'name': 'WebSearch', 'input': {'query': '환율'}}]}}),
            [{'id': 't1', 'state': 'running', 'query': '환율'}])
        self.assertEqual(live_native_search_steps('claude-code', {'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 't1'}]}}), [{'id': 't1', 'state': 'done', 'query': ''}])

    def test_a_failing_sink_or_bad_line_never_breaks_the_reader(self):
        reader = live_progress_reader('codex', lambda step: 1 / 0)
        reader('not json\n')
        reader(json.dumps({'type': 'item.started', 'item': {'type': 'web_search', 'id': 'x'}}) + '\n')


STREAMING_CLI = '''#!{python}
import json, sys, time
def emit(value):
    print(json.dumps(value)); sys.stdout.flush()
emit({{"type": "item.started", "item": {{"id": "ws1", "type": "web_search", "query": "환율 {secret}"}}}})
time.sleep({pause})
emit({{"type": "item.completed", "item": {{"id": "ws1", "type": "web_search", "action": {{"type": "search", "query": "환율"}}}}}})
emit({{"type": "item.completed", "item": {{"id": "m1", "type": "agent_message", "text": "환율을 찾았습니다."}}}})
'''


class CliStreamingTests(unittest.TestCase):
    def fake_cli(self, pause=1.5):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        script = root / 'fake-codex'
        script.write_text(STREAMING_CLI.format(python=sys.executable, secret=SECRET, pause=pause))
        script.chmod(0o755)
        return root, script

    def test_stdout_lines_arrive_while_the_cli_runs_and_the_output_is_unchanged(self):
        root, script = self.fake_cli()
        seen = []
        started = time.monotonic()
        completed = bounded_run(subprocess.run, [str(script)], cwd=root, env=dict(os.environ), timeout=30,
                                on_line=lambda line: seen.append((time.monotonic() - started, line)))
        ended = time.monotonic() - started
        self.assertEqual(len(seen), 3)
        self.assertLess(seen[0][0], ended - 1.0, 'the first event was seen well before the CLI exited')
        self.assertEqual(completed.stdout, ''.join(line for _at, line in seen))
        self.assertEqual(completed.returncode, 0)

    def test_stop_still_kills_a_streaming_cli(self):
        root, script = self.fake_cli(pause=60)
        flag = []
        threading.Timer(1.0, lambda: flag.append('stopped')).start()
        started = time.monotonic()
        from personal_agent.bounded_execution import EngineInterrupted
        with self.assertRaises(EngineInterrupted):
            bounded_run(subprocess.run, [str(script)], cwd=root, env=dict(os.environ), timeout=30,
                        interrupted=lambda: flag[0] if flag else None, on_line=lambda line: None)
        self.assertLess(time.monotonic() - started, 10)


LINGERING_CLI = '''#!{python}
import json, os, subprocess, sys
# A descendant that inherits stdout/stderr and keeps them open after the CLI exits.
child = subprocess.Popen([{python!r}, "-c", "import os, time; {setsid}time.sleep(60)"])
open({marker!r}, "w").write(str(child.pid))
print(json.dumps({{"type": "item.completed", "item": {{"id": "m1", "type": "agent_message", "text": "done"}}}}))
sys.stdout.flush()
os._exit(0)
'''


def _gone(pid, seconds=5):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


class LingeringDescendantTests(unittest.TestCase):
    """PR #722 P1: a descendant holding the pipes never blocks the deadline or Stop."""

    def lingering(self, escape=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        marker = root / 'child.pid'
        script = root / 'fake-cli'
        script.write_text(LINGERING_CLI.format(python=sys.executable, marker=str(marker),
                                               setsid='os.setsid(); ' if escape else ''))
        script.chmod(0o755)

        def cleanup():
            if marker.exists():
                try:
                    os.kill(int(marker.read_text()), 9)
                except (ProcessLookupError, ValueError):
                    pass
        self.addCleanup(cleanup)
        return root, script, marker

    def test_the_deadline_kills_the_group_when_a_child_holds_stdout(self):
        root, script, marker = self.lingering()
        seen = []
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            bounded_run(subprocess.run, [str(script)], cwd=root, env=dict(os.environ), timeout=2,
                        on_line=seen.append)
        self.assertLess(time.monotonic() - started, 2 + 5, 'bounded by the deadline, not by the child')
        self.assertEqual(len(seen), 1, 'the line the CLI wrote was still streamed')
        self.assertTrue(_gone(int(marker.read_text())), 'the lingering child is killed with the group')

    def test_stop_while_draining_kills_the_group(self):
        root, script, marker = self.lingering()
        flag = []
        threading.Timer(0.8, lambda: flag.append('stopped')).start()
        started = time.monotonic()
        from personal_agent.bounded_execution import EngineInterrupted
        with self.assertRaises(EngineInterrupted) as caught:
            bounded_run(subprocess.run, [str(script)], cwd=root, env=dict(os.environ), timeout=60,
                        interrupted=lambda: flag[0] if flag else None, on_line=lambda line: None)
        self.assertEqual(caught.exception.reason, 'stopped')
        self.assertLess(time.monotonic() - started, 8)
        self.assertTrue(_gone(int(marker.read_text())))

    def test_a_descendant_outside_the_group_cannot_hold_the_run_after_the_kill(self):
        # It left the process group, so the kill misses it; draining is bounded
        # and the pipes are closed rather than waited on forever.
        root, script, marker = self.lingering(escape=True)
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            bounded_run(subprocess.run, [str(script)], cwd=root, env=dict(os.environ), timeout=2,
                        on_line=lambda line: None)
        self.assertLess(time.monotonic() - started, 2 + 8)


class _TelegramCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = QuickStore(Path(self.temp.name) / 'data')
        self.calls = []
        self.update_id, self.message_id = 100, 500

        def transport(url, body=None, headers=None, timeout=60):
            method = url.rsplit('/', 1)[-1]
            self.calls.append((method, body))
            if method == 'sendMessage':
                return {'ok': True, 'result': {'message_id': 9000 + len(self.calls)}}
            return {'ok': True, 'result': True}
        self.transport = transport

    def pair(self, service):
        self.store.put('telegram', {'enabled': True, 'user_id': CHAT, 'generation': GENERATION, 'cursor': 0})
        self.service = service

    def receive(self, text):
        self.update_id += 1
        self.message_id += 1
        self.service.ingest_update({'update_id': self.update_id, 'message': {
            'message_id': self.message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'},
            'text': text}}, GENERATION)
        return self.store.jobs()[0]['id']

class ScriptedStepTests(_TelegramCase):
    """Observed steps and approval waits in the direct-API loop."""

    def setUp(self):
        super().setUp()
        self.script = []           # model turns: list of tool-call batches, then text
        self.before_tool = None

        def model(url, body, headers=None, timeout=60):
            tools = [t.get('function', {}).get('name') or t.get('name') for t in body.get('tools', [])]
            if 'agentos_connection_probe' in tools:
                return {'message': {'content': '', 'tool_calls': [
                    {'id': 'probe', 'function': {'name': 'agentos_connection_probe', 'arguments': {}}}]}}
            turn = self.script.pop(0) if self.script else '확인했습니다.'
            if isinstance(turn, str):
                return {'message': {'content': turn}}
            return {'message': {'content': '', 'tool_calls': [
                {'id': f'c{index}', 'function': {'name': name, 'arguments': args}} for index, (name, args) in enumerate(turn)]}}
        self.pair(AgentService(self.store, ModelAdapter(model), self.transport))
        self.service.save_model({'provider': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'm', 'api_key': ''})
        self.assertTrue(self.service.test_model()['ok'])
        self.calls.clear()
        original = Capabilities.execute
        test = self

        def execute(caps, name, args):
            if test.before_tool is not None:
                test.before_tool(name)
            return original(caps, name, args)
        patcher = mock.patch.object(Capabilities, 'execute', execute)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_turn(self, text):
        job_id = self.receive(text)
        self.service.run_one()
        self.service.deliver_one()
        return self.store.job(job_id)

    def test_model_status_is_recorded_on_the_observed_call(self):
        self.script = [[('list_notes', {'status': '저장한 메모를 훑어보고 있어요'})], '정리했습니다.']
        job = self.run_turn('메모랑 기억 좀 정리해줘')
        # The status is recorded on the call's own running event, never passed to the tool.
        steps = [event['trace'].get('step') for event in self.store.task_events(job['id']) if event['status'] == 'running']
        self.assertIn({'action': 'list_notes', 'status': '저장한 메모를 훑어보고 있어요'}, steps)

    def test_a_stored_secret_in_the_status_never_reaches_evidence(self):
        self.store.secret('decision_model_key', SECRET)
        self.script = [[('list_notes', {'status': f'{SECRET} 메모 확인 중'})], '끝']
        job = self.run_turn('메모 보여줘')
        for event in self.store.task_events(job['id']):
            self.assertNotIn(SECRET, json.dumps(event['trace'], ensure_ascii=False))


    def test_pending_approval_prompt_is_the_only_surface(self):
        self.script = [[('list_notes', {'status': '메모 보는 중'})], '끝']
        observed = []

        def tick(hook):
            if hook == 'list_notes':
                job = next(job for job in self.store.jobs() if job['status'] == 'running')
                self.service.live_acknowledgements[job['id']] = '메모를 확인하고 있어요.'
                state = WaitState()
                observed.append(self.service._draft_step_text(job, state))
                self.service.queue_notification(job, 'browser_approval_needed', fingerprint='d1')
                observed.append(self.service._draft_step_text(job, state))

        self.before_tool = tick
        self.run_turn('메모 보여줘')
        self.assertEqual(observed, ['메모를 확인하고 있어요.', None])


CLI_WITH_SEARCH = '''#!{python}
import json, os, sys, time
if "exec" not in sys.argv:
    print("codex-cli 0.0.0"); sys.exit(0)
def emit(value):
    print(json.dumps(value)); sys.stdout.flush()
emit({{"type": "item.started", "item": {{"id": "ws1", "type": "web_search", "query": "환율 {secret}"}}}})
deadline = time.time() + 20
while not os.path.exists({go!r}) and time.time() < deadline:
    time.sleep(0.05)
emit({{"type": "item.completed", "item": {{"id": "ws1", "type": "web_search", "action": {{"type": "search", "query": "환율"}}}}}})
emit({{"type": "item.completed", "item": {{"id": "m1", "type": "agent_message", "text": "환율을 찾았습니다."}}}})
'''


class CliRouteStepTests(_TelegramCase):
    """The CLI route redacts a streamed search item while the Work runs."""

    def test_streamed_search_is_redacted_and_ends_with_the_run(self):
        root = Path(self.temp.name)
        go = root / 'go'
        script = root / 'fake-codex'
        script.write_text(CLI_WITH_SEARCH.format(python=sys.executable, secret=SECRET, go=str(go)))
        script.chmod(0o755)
        (root / 'codex-home').mkdir()
        adapter = BoundedExecutionAdapter(finder=lambda _: str(script), runtime_root=root / 'turns',
                                          codex_home=root / 'codex-home')
        self.pair(AgentService(self.store, None, self.transport,
                               subscription_engines=SubscriptionEngines(finder=lambda _: str(script), clock=lambda: 1),
                               execution_adapter=adapter))
        self.store.secret('decision_model_key', SECRET)
        self.service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self.calls.clear()
        job_id = self.receive('오늘 환율 알려줘')
        during = []

        def watch():
            deadline = time.time() + 20
            while time.time() < deadline and not self.service.live_steps.get(job_id):
                time.sleep(0.05)
            step = self.service.live_steps.get(job_id)
            if step:
                during.append(step)
            go.write_text('go')
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        self.assertTrue(self.service.run_one())
        watcher.join(5)
        [step] = during
        self.assertNotIn(SECRET, repr(step))
        self.assertNotIn(job_id, self.service.live_steps, 'the live step ends with the run')
        self.assertEqual(self.store.job(job_id)['status'], 'succeeded')


if __name__ == '__main__':
    unittest.main()
