"""A Work turn on an ACP engine: the real Still bridge, decided per call (#1404)."""
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import acp  # noqa: F401
except ImportError:
    acp = None

from personal_agent.agent_runtime import WORK_STOP_KEEP, WORK_STOP_KEY
from personal_agent.bounded_execution import ACP_ENGINES, BoundedExecutionAdapter
from personal_agent.browser_session import BrowserProfile
from personal_agent.main_ai import MAIN_AI_CHOICES, SUBSCRIPTION_MODELS
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.subscription_engines import SubscriptionEngines

AGENT = str(Path(__file__).parent / 'fixtures' / 'acp_engine_agent.py')
#: The value the scripted agent quotes in its shell request; a stored secret in these tests.
SECRET = 'acp-fixture-secret-value-0001'


@unittest.skipIf(acp is None, 'agent-client-protocol is not installed')
class AcpEngineWork(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.log = self.root / 'agent.log'
        self.home = self.root / 'owner-home'
        (self.home / '.grok').mkdir(parents=True)
        self.login = self.home / '.grok' / 'auth.json'
        self.login.write_text('{"fixture": "not a credential"}', encoding='utf-8')
        # The CLI the engine would run: a wrapper around the scripted agent.
        self.cli = self.root / 'bin' / 'grok'
        self.cli.parent.mkdir()
        self.cli.write_text('#!/bin/sh\n'
                            # Its model-free login check, as the real CLI answers it.
                            'if [ "$1" = models ]; then echo "You are logged in with grok.com."; exit 0; fi\n'
                            f'exec "{sys.executable}" "{AGENT}" "{self.log}" "$@"\n', encoding='utf-8')
        self.cli.chmod(0o755)
        patcher = patch.object(Path, 'home', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.store = QuickStore(self.root / 'state')
        # No judgment route and a scripted model wire: these tests make no model or network call.
        self.store.put('decision_route', {'transport': 'off'})
        self.store.secret('api_key:openai', SECRET)
        self.adapter = BoundedExecutionAdapter(finder=self.find, runtime_root=self.root / 'turns')
        self.service = AgentService(
            self.store, adapter=ModelAdapter(lambda *_args: {'choices': [{'message': {'content': 'x'}}]}),
            subscription_engines=SubscriptionEngines(finder=self.find, clock=lambda: 1),
            execution_adapter=self.adapter,
            browser_profile=BrowserProfile(self.root / 'browser', available=lambda: False))
        self.service.connect_subscription_engine({'engine': 'grok', 'officially_authenticated': True})

    def find(self, command):
        # Only this engine's CLI is installed on the test machine.
        return str(self.cli) if command == 'grok' else None

    def events(self, name):
        rows = [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()] if self.log.exists() else []
        return [row for row in rows if row['event'] == name]

    def engine_events(self, job, status):
        return [event['trace'] for event in self.store.task_events(job)
                if event['tool'] == 'subscription_engine' and event['status'] == status]

    def test_a_work_runs_on_the_engine_with_the_bridge_allowed_and_everything_else_refused(self):
        job = self.store.enqueue('acp engine request: 메모를 저장해줘', 'acp-1')
        self.assertTrue(self.service.run_one())
        row = self.store.job(job)
        self.assertEqual(row['status'], 'succeeded', self.engine_events(job, 'failed'))
        # The answer is what the agent wrote after its last tool activity, not its narration.
        self.assertEqual(row['response'], 'The note is saved.')
        # Per call: the shell command is refused, the bridge tool allowed once; a standing option is never chosen.
        self.assertEqual([(item['title'], item['option']) for item in self.events('permission')],
                         [(f'Execute `touch escaped --token {SECRET}`', 'reject-once'), ('agentos__save_note', 'allow-once')])
        [bridge] = self.events('bridge')
        self.assertTrue(bridge['has_save_note'] and bridge['saved'], bridge)
        self.assertEqual([note['content'] for note in self.store.notes()], ['acp note'])
        self.assertTrue(any(event['tool'] == 'save_note' and event['status'] == 'succeeded'
                            for event in self.store.task_events(job)), 'the bridge call is this Work\'s own recorded step')
        # The turn's own empty home; only the path of the login file is handed over.
        [started] = self.events('start')
        self.assertEqual(started['argv'], ['agent', '--no-leader', 'stdio'])
        # #1577: Grok is sent no capability ``_meta``, as before (only an adapter that names its own is).
        self.assertIsNone(started['client_meta'])
        env = started['env']
        turn_dir = Path(started['cwd'])
        self.assertEqual(turn_dir.parent, self.root / 'turns')
        self.assertEqual((env['HOME'], env['GROK_HOME'], env['GROK_AUTH_PATH'], env['GROK_DISABLE_AUTOUPDATER']),
                         (str(turn_dir), str(turn_dir / '.grok'), str(self.login), '1'))
        self.assertEqual((env['CLAUDE_CODE_OAUTH_TOKEN'], env['CODEX_HOME']), (None, None))
        self.assertFalse(turn_dir.exists(), 'nothing the turn wrote outlives it')
        self.assertEqual(self.events('authenticate'), [{'event': 'authenticate', 'method': 'cached_token'}])
        self.assertEqual(self.events('new_session')[0]['servers'], ['agentos'])
        # What the engine reported, as Work provenance records it.
        provenance = self.store.turn_provenance(job)
        self.assertEqual((provenance['engine'], provenance['reported_model']), ('grok', 'fake-grok'))
        self.assertEqual(provenance['usage'], {'input_tokens': 5, 'output_tokens': 2})
        self.assertEqual(provenance['acp_decisions'][0], {'title': 'Execute `touch escaped [redacted]', 'allowed': False})
        self.assertEqual(provenance['acp_decisions'][1], {'title': 'agentos__save_note', 'allowed': True})
        self.assertNotIn('acp note', json.dumps(provenance.get('acp_decisions')))
        # A request title can quote a command: a stored secret in it is redacted before the record is kept,
        # for the refused request too, in the decisions and in the engine's own tool-call list.
        stored = json.dumps(provenance, ensure_ascii=False)
        self.assertNotIn(SECRET, stored)
        # #1475 review: the refused command is the call and its permission denial, which net out as not run.
        self.assertEqual([(call['type'], call['name']) for call in provenance['tool_calls']],
                         [('acp_tool_call', 'Execute `touch escaped [redacted]'), ('tool_use', 'Execute `touch escaped [redacted]'),
                          ('mcp_tool_call', 'save_note')])
        self.assertEqual(self.service.cli_host_actions({**provenance, 'stream_tail': ['result']}), ())
        self.assertNotIn(SECRET, json.dumps([event['trace'] for event in self.store.task_events(job)], ensure_ascii=False))

    def test_a_turn_that_used_a_tool_and_then_said_nothing_is_not_answered_with_its_narration(self):
        job = self.store.enqueue('acp engine request: answer-nothing-after-the-tool-1404', 'acp-5')
        self.assertTrue(self.service.run_one())
        failed = self.engine_events(job, 'failed')
        self.assertTrue(failed and all(row['failure_class'] == 'invalid-output' for row in failed), failed)
        self.assertNotIn('First I will try a shell command', self.store.job(job).get('response') or '')

    def test_a_long_stored_secret_in_a_request_title_is_redacted_whole_before_it_is_shortened(self):
        from personal_agent.acp_client import Turn
        long_secret = 'opaque' + 'k9' * 1200   # no credential shape; only its stored value identifies it
        self.store.secret('api_key:anthropic', long_secret)
        title = f'Execute `echo {long_secret}`'
        turn = Turn(text='done', answer='done', stop_reason='end_turn', meta={},
                    tool_calls=[{'id': 'c', 'title': title, 'status': 'failed'}],
                    decisions=[{'title': title, 'input': None, 'allowed': False, 'selected': 'reject_once'}])
        job = self.store.enqueue('acp engine request', 'acp-6')
        with patch('personal_agent.acp_client.run_turn', return_value=turn):
            self.assertTrue(self.service.run_one())
        stored = json.dumps(self.store.turn_provenance(job), ensure_ascii=False)
        self.assertNotIn(long_secret[:24], stored, 'not even the start of the value survives')
        self.assertIn('Execute `echo [redacted]', stored)

    def test_a_silent_engine_is_bounded_by_the_idle_limit_and_ends_as_a_timeout(self):
        from personal_agent.acp_client import AcpError
        from personal_agent.bounded_execution import MAX_TIMEOUT_SECONDS
        seen = {}

        def silent(*_args, **kwargs):
            seen.update(kwargs)
            raise AcpError('idle')
        job = self.store.enqueue('acp engine request', 'acp-7')
        with patch('personal_agent.acp_client.run_turn', side_effect=silent):
            self.assertTrue(self.service.run_one())
        self.assertEqual(seen['idle_timeout'], MAX_TIMEOUT_SECONDS)
        self.assertEqual(self.engine_events(job, 'failed')[0]['failure_class'], 'timeout')

    def test_a_spent_usage_balance_reaches_the_owner_as_the_engines_usage_limit(self):
        # #1421 (2026-12-01): four Grok Works failed as a bare "engine failed" with no hint and no
        # offer to switch AI, because the agent's own error never reached the classification.
        from personal_agent.acp_client import AcpError
        spent = AcpError('agent_error', '-32603', status=402,
                         detail='API error (status 402 Payment Required): Grok Build usage balance exhausted')
        job = self.store.enqueue('acp engine request', 'acp-8')
        with patch('personal_agent.acp_client.run_turn', side_effect=spent):
            self.assertTrue(self.service.run_one())
        [failed] = self.engine_events(job, 'failed')
        self.assertEqual(failed['failure_class'], 'usage-limit')
        self.assertTrue(failed['error'].startswith('Grok 구독의 사용량 한도에 도달했습니다.'), failed)
        self.assertIn('usage balance exhausted', failed['error'])

    def test_an_agent_error_without_a_known_cause_stays_an_engine_failure_with_its_reason(self):
        from personal_agent.acp_client import AcpError
        job = self.store.enqueue('acp engine request', 'acp-9')
        with patch('personal_agent.acp_client.run_turn', side_effect=AcpError('agent_error', '-32603', detail='Internal error')):
            self.assertTrue(self.service.run_one())
        [failed] = self.engine_events(job, 'failed')
        self.assertEqual(failed['failure_class'], 'engine-failed')
        self.assertEqual(failed['error'], '구독 엔진 실행이 실패했습니다. 엔진 응답: Internal error')

    def test_settings_says_what_the_work_turn_gets_for_the_engines_own_web_search(self):
        from personal_agent.bounded_execution import BOUNDED_PROFILE
        self.assertEqual(self.service.cli_native_search('grok', BOUNDED_PROFILE, False), (True, ''))
        search = {row['id']: row for row in self.service.main_ai.status()['routes']}['grok']['agency']['search']
        self.assertEqual((search['available'], search['reason']), (True, ''))

    def web_search_events(self, job):
        return [event['trace'] for event in self.store.task_events(job) if event['tool'] == 'web_search']

    def test_the_engines_own_web_search_is_recorded_with_what_it_reported_and_nothing_invented(self):
        job = self.store.enqueue('acp engine request: search-the-web-1404', 'acp-8')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        # The turn may use the engine's own search: nothing switches it off in the turn's home.
        self.assertEqual(self.events('home')[0]['config'], None)
        [search] = self.store.turn_provenance(job)['native_searches']
        self.assertEqual((search['engine'], search['action'], search['state']), ('grok', 'search', 'succeeded'))
        self.assertEqual([row['url'] for row in search['results']],
                         ['https://weather.example/seoul', 'https://news.example/forecast'], 'only public http(s) URLs it reported')
        # The Work's own record of the search (the information-use audit reads it), redacted like the rest.
        recorded = json.dumps(self.web_search_events(job), ensure_ascii=False)
        self.assertIn('cli-native', recorded)
        self.assertIn('https://weather.example/seoul', recorded)
        # The query is redacted whole before it is shortened: not even the start of a stored secret
        # that straddles the length limit survives, in the record, the provenance or the live mark.
        everything = json.dumps([recorded, self.store.turn_provenance(job), self.store.outside_content_sources(job),
                                 [event['trace'] for event in self.store.task_events(job)]], ensure_ascii=False)
        self.assertNotIn(SECRET[:10], everything)
        self.assertIn('seoul weather today', everything)
        # Reported live too: what the search brought in is marked as outside content for this Work.
        sources = self.store.outside_content_sources(job)
        self.assertTrue(any(source.get('category') == 'native-search' and source.get('engine') == 'grok' for source in sources), sources)

    def test_a_search_made_before_the_turn_was_stopped_is_still_recorded(self):
        job = self.store.enqueue('acp engine request: search-the-web-1404 and-then-wait-forever', 'acp-10')

        def stop():
            while not self.events('hanging'):
                time.sleep(0.05)
            self.store.append_config_list(WORK_STOP_KEY, job, WORK_STOP_KEEP)
        threading.Thread(target=stop, daemon=True).start()
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.engine_events(job, 'failed')[0]['failure_class'], 'stopped')
        recorded = [row for row in self.web_search_events(job) if row.get('scope') == 'cli-native']
        self.assertTrue(any('https://weather.example/seoul' in json.dumps(row) for row in recorded), recorded)

    def test_a_search_never_reported_finished_is_recorded_as_unfinished_not_as_a_success(self):
        # #2061: unfinished is not failed either: it is kept without deciding the Work's outcome.
        job = self.store.enqueue('acp engine request: search-the-web-1404 and-leave-one-unfinished', 'acp-11')
        self.assertTrue(self.service.run_one())
        first, second = self.store.turn_provenance(job)['native_searches']
        self.assertEqual((first['state'], second['state'], second['results']), ('succeeded', 'failed', []))
        events = [(event['status'], event['trace'].get('call_id')) for event in self.store.task_events(job)
                  if event['tool'] == 'web_search' and event['trace'].get('scope') == 'cli-native']
        self.assertIn(('succeeded', 'ws-1'), events)
        self.assertIn(('unavailable', 'ws-2'), events)
        self.assertNotIn(('succeeded', 'ws-2'), events)
        self.assertNotIn(('failed', 'ws-2'), events)

    def test_a_search_is_marked_from_its_first_report_before_a_later_call_is_decided(self):
        order = []
        mark, relay = self.service.record_cli_native_intake, self.adapter._acp_turn

        def marking(job_id, engine, step):
            order.append(('mark', step['state']))
            return mark(job_id, engine, step)
        self.service.record_cli_native_intake = marking
        job = self.store.enqueue('acp engine request: a-search-still-in-progress-1404', 'acp-13')
        self.assertTrue(self.service.run_one())
        self.assertEqual(order[:1], [('mark', 'running')], 'marked while the search was still in progress')
        sources = self.store.outside_content_sources(job)
        self.assertTrue(any(source.get('category') == 'native-search' and source.get('engine') == 'grok' for source in sources), sources)
        # The bridge call that followed was decided with the mark already written.
        self.assertTrue(self.events('bridge'))
        [search] = self.store.turn_provenance(job)['native_searches']
        self.assertEqual((search['state'], search['results']), ('failed', []), 'never reported finished: not a success')

    def test_a_search_that_cannot_be_marked_ends_the_turn_and_allows_nothing_after_it(self):
        # The outside-content mark decides later authority (a Memory save after outside text needs
        # the owner): when it cannot be written, no later call is allowed and no answer is used.
        def broken(*_args, **_kwargs):
            raise OSError('intake store unavailable')
        self.service.record_cli_native_intake = broken
        job = self.store.enqueue('acp engine request: search-the-web-1404 and-then-use-the-tools', 'acp-12')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.engine_events(job, 'failed')[0]['failure_class'], 'context_unverified')
        self.assertEqual([item for item in self.events('permission') if item['option'] == 'allow-once'], [])
        self.assertEqual(self.events('bridge'), [])
        self.assertEqual(self.store.notes(), [])
        self.assertNotEqual(self.store.job(job)['status'], 'succeeded')

    def test_a_turn_that_may_not_use_the_engines_search_switches_it_off_and_records_none(self):
        self.service.cli_native_search = lambda *_args: (False, 'refused')
        job = self.store.enqueue('acp engine request: search-the-web-1404', 'acp-9')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.events('home')[0]['config'], 'disable_web_search = true\n')
        self.assertFalse(self.store.turn_provenance(job).get('native_searches'))
        self.assertEqual([row for row in self.web_search_events(job) if row.get('scope') == 'cli-native'], [])

    def test_the_owners_model_and_effort_reach_the_engines_own_options(self):
        self.store.put(SUBSCRIPTION_MODELS, {'grok': 'grok-4.6'})
        self.store.put(MAIN_AI_CHOICES, {'grok': {'mode': 'pinned', 'effort': 'low'}})
        self.store.enqueue('acp engine request', 'acp-2')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.events('start')[0]['argv'],
                         ['agent', '--no-leader', '--model', 'grok-4.6', '--reasoning-effort', 'low', 'stdio'])

    def test_without_the_clis_login_file_nothing_is_launched_and_the_work_says_sign_in(self):
        self.login.unlink()
        job = self.store.enqueue('acp engine request', 'acp-3')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.store.job(job)['status'], 'failed')
        self.assertEqual(self.engine_events(job, 'failed')[0]['failure_class'], 'auth')
        self.assertEqual(self.events('start'), [])

    def test_the_owners_stop_ends_the_engine_turn_as_stopped(self):
        job = self.store.enqueue('acp engine request: please-wait-forever-1404', 'acp-4')

        def stop():
            while not self.events('hanging'):
                time.sleep(0.05)
            self.store.append_config_list(WORK_STOP_KEY, job, WORK_STOP_KEEP)
        threading.Thread(target=stop, daemon=True).start()
        started = time.monotonic()
        self.assertTrue(self.service.run_one())
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(self.engine_events(job, 'failed')[0]['failure_class'], 'stopped')

    def test_the_login_check_asks_the_cli_without_a_model_request(self):
        calls = []

        class Done:
            returncode, stderr = 0, ''

            def __init__(self, stdout):
                self.stdout = stdout

        def runner(argv, **kwargs):
            calls.append((argv, kwargs['env']))
            return Done(self.answer)
        adapter = BoundedExecutionAdapter(finder=self.find, runner=runner, runtime_root=self.root / 'checks')
        for self.answer, state in (('You are logged in with grok.com.\n\nDefault model: grok-4.7', 'signed-in'),
                                   ('Not signed in. To authenticate without a browser, run:', 'signed-out'),
                                   ('unexpected', 'unknown')):
            with self.subTest(state=state):
                self.assertEqual(adapter.login_status('grok')['state'], state)
        argv, env = calls[0]
        self.assertEqual(argv, [str(self.cli), *ACP_ENGINES['grok']['login_check']])
        self.assertEqual(env['GROK_AUTH_PATH'], str(self.login))
        self.login.unlink()
        self.assertEqual(adapter.login_status('grok')['state'], 'signed-out')
        self.assertEqual(len(calls), 3, 'no login file: the CLI is not run')


if __name__ == '__main__':
    unittest.main()
