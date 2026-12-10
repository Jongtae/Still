"""Codex and Claude Code Work turns over their pinned ACP adapters, behind the CLI path (#1475).

The adapters are stood in for by a scripted agent that speaks ACP over stdio through the same SDK
(``fixtures/acp_adapter_agent.py``); no model, no network, no credential file of the owner.
"""
import json
import fcntl
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

try:
    import acp  # noqa: F401
except ImportError:
    acp = None

from personal_agent import acp_adapters
from personal_agent import bounded_execution
from personal_agent.bounded_execution import (ACP_ADAPTERS, AgentOSMcpTools, BoundedExecutionAdapter, ExecutionError,
                                              PEER_AUTH_REFRESH_REASON, STALLED, StallWatch, engine_transport, set_engine_transport)
from personal_agent.browser_session import BrowserProfile
from personal_agent.main_ai import MAIN_AI_CHOICES, SUBSCRIPTION_MODELS
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.subscription_engines import SubscriptionEngines

sys.path.insert(0, str(Path(__file__).parent / 'fixtures'))
import fake_codex_login  # noqa: E402

AGENT = str(Path(__file__).parent / 'fixtures' / 'acp_adapter_agent.py')
#: The value handed to Claude Code as its token in these tests; not a credential.
TOKEN = 'fixture-claude-token-not-a-credential'
CLIS = {
    'codex': '#!/bin/sh\necho "Logged in using ChatGPT"\n',
    'claude': '#!/bin/sh\necho \'{"loggedIn": true, "authMethod": "oauth_token"}\'\n',
}


@unittest.skipIf(acp is None, 'agent-client-protocol is not installed')
class AcpAdapterWork(unittest.TestCase):
    engine = 'claude-code'
    mode = ''

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.log = self.root / 'agent.log'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name, script in CLIS.items():
            (self.bin / name).write_text(script, encoding='utf-8')
            (self.bin / name).chmod(0o755)
        # Codex's own login profile, as the CLI wrote it: a fixture, not a credential.
        self.codex_home = self.root / 'owner-codex'
        self.codex_home.mkdir(mode=0o700)
        self.login = self.codex_home / 'auth.json'
        self.login.write_text(fake_codex_login.login('fixture-refresh-token-0', datetime.now(timezone.utc).isoformat()),
                              encoding='utf-8')
        self.login.chmod(0o600)
        # #1518: the fake authority that issues and spends those fixture refresh tokens (no network).
        self.authority = fake_codex_login.Authority(self.root / 'authority.json')
        self.authority.start('fixture-refresh-token-0')
        self.store = QuickStore(self.root / 'state')
        self.store.put('decision_route', {'transport': 'off'})
        self.adapter = BoundedExecutionAdapter(finder=self.find, runtime_root=self.root / 'turns', codex_home=self.codex_home,
                                               credentials=lambda engine_id: TOKEN if engine_id == 'claude-code' else '')
        self.provided = []
        self.adapter.acp_adapter = self.provide
        self.service = AgentService(
            self.store, adapter=ModelAdapter(lambda *_args: {'choices': [{'message': {'content': 'x'}}]}),
            subscription_engines=SubscriptionEngines(finder=self.find, clock=lambda: 1),
            execution_adapter=self.adapter,
            browser_profile=BrowserProfile(self.root / 'browser', available=lambda: False))
        self.service.connect_subscription_engine({'engine': self.engine, 'officially_authenticated': True})

    def provide(self, store_root, engine_id, **_options):
        self.provided.append((Path(store_root), engine_id))
        return sys.executable, (AGENT, str(self.log), engine_id, *((self.mode,) if self.mode else ()))

    def find(self, command):
        return str(self.bin / command) if command in CLIS else None

    def events(self, name):
        rows = [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()] if self.log.exists() else []
        return [row for row in rows if row['event'] == name]

    def engine_events(self, job, status):
        return [event['trace'] for event in self.store.task_events(job)
                if event['tool'] == 'subscription_engine' and event['status'] == status]

    def run_work(self, request, key):
        set_engine_transport(self.store, self.engine, 'acp')
        job = self.store.enqueue('acp adapter request: ' + request, key)
        self.assertTrue(self.service.run_one())
        return job


class SharedChecks:
    """#1475 review findings, held for both adapters through the consumers that read a turn's calls."""

    def captured(self):
        results, turn = [], self.adapter._acp_turn

        def capture(*args, **kwargs):
            result = turn(*args, **kwargs)
            results.append(result)
            return result
        self.adapter._acp_turn = capture
        return results

    def test_the_works_owner_steers_reach_the_acp_turn_and_one_not_taken_goes_back(self):
        # #1774: the turn gets the Work's own claim, the bridge's; a released steer is unclaimed again.
        from personal_agent import acp_client
        real, seen = acp_client.run_turn, []

        def run_turn(*args, steers=None, **kwargs):
            seen.append(steers)
            with self.store.db() as db:
                [running] = [row['id'] for row in db.execute("SELECT id FROM jobs WHERE status='running'")]
            source = self.store.enqueue('also the evening price', self.engine + '-steer-source')
            self.assertTrue(self.store.add_steer(running, source, 'also the evening price'))
            self.assertIn('- also the evening price', steers.claim())
            self.assertIsNone(steers.claim())
            steers.release(0, 1)
            self.assertEqual(self.store.unanswered_steers(running, time.time()), ['also the evening price'])
            return real(*args, steers=steers, **kwargs)
        with patch.object(acp_client, 'run_turn', run_turn):
            self.run_work('say done', self.engine + '-steered')
        [steers] = seen
        self.assertIsInstance(steers, acp_client.Steers)

    def test_its_web_search_is_a_search_for_steer_continuation_and_the_stall_watch_not_a_host_action(self):
        results = self.captured()
        # A local search command the adapter reports as a search is still the CLI's own action.  (First: the
        # next Work's prompt carries this one's request in its conversation.)
        self.run_work('search-the-web', self.engine + '-with-rg')
        self.assertEqual(self.service.cli_host_actions(results[0].meta), ('Search TODO',), results[0].meta['tool_calls'])
        results.clear()
        job = self.run_work('search-the-web web-only', self.engine + '-web-only')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        [result] = results
        self.assertIn({'type': 'web_search', 'name': 'Web search: seoul weather', 'status': 'completed'},
                      result.meta['tool_calls'])
        # Steer continuation (`_steer_continuation_refusal`) reads the turn's own calls this way.
        self.assertEqual(self.service.cli_host_actions(result.meta), ())
        # The stall watch's may_stop reads its summary this way.
        watch = StallWatch(60)
        watch.acp_calls = lambda: result.meta['tool_calls']
        watch.stopped_at = 1  # stopped quiescent: the summary is the turn's account
        self.assertEqual(self.service.cli_host_actions(watch.summary(self.engine)), ())

    def test_a_mixed_turn_counts_only_what_ran_for_steer_continuation_and_the_stall_watch(self):
        from types import SimpleNamespace
        results = self.captured()
        job = self.run_work('mixed-turn', self.engine + '-mixed')
        # The failed bridge call leaves the Work partial; the turn itself ended with its answer.
        self.assertEqual(self.engine_events(job, 'failed'), [])
        meta = results[0].meta
        by_type = [(call['type'], call['name'], call['status']) for call in meta['tool_calls']]
        self.assertIn(('web_search', 'Web search: seoul weather', 'completed'), by_type)
        for title in ('Execute `touch escaped`', 'Write note.txt'):
            # Refused by call id: the call and its permission denial.
            self.assertIn(('tool_use', title, 'denied'), by_type)
        self.assertIn(('mcp_tool_call', 'save_note', 'completed'), by_type)
        self.assertIn(('mcp_tool_call', 'save_note', 'failed'), by_type)
        # Only the local command it ran unasked counts as its own action; it failed, and it still ran.
        self.assertEqual(self.service.cli_host_actions(meta), ('Run `rg missing`',))
        without_local = {**meta, 'tool_calls': [call for call in meta['tool_calls'] if call['name'] != 'Run `rg missing`']}
        self.assertEqual(self.service.cli_host_actions(without_local), ())

        def steer(engine_meta):
            run = SimpleNamespace(job=self.store.job(job), steer_note=None, outcome=None, base_history=[{'content': 'x'}],
                                  unmediated_turn=True, engine_meta=engine_meta, context_approval_needed=[False],
                                  waits_for_sign_in=False, work_budget=None)
            return self.service._steer_continuation_refusal(run)
        self.assertEqual(steer(meta), 'unknown', 'a command that ran unasked is unaccounted')
        # Refused calls, searches and bridge calls are not unaccounted: what remains is the saved note's own
        # recorded effect, which Still accounts for.
        self.assertEqual(steer(without_local), 'effect')

    def test_a_memory_save_before_any_search_is_not_held_as_after_outside_content(self):
        started = time.monotonic()
        job = self.run_work('memory-then-search', self.engine + '-memory-first')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual([row['content'] for row in self.store.memories()], ['cobalt tea'])
        categories = [row.get('category') for row in self.store.outside_content_sources(job)]
        self.assertNotIn('native-search-barrier', categories, 'the start was observed: no timeout fallback')
        self.assertIn('native-search', categories)

    def test_a_memory_save_after_the_engines_own_search_is_held_by_the_barrier(self):
        job = self.run_work('search-then-memory', self.engine + '-search-first')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertEqual(self.store.memories(), [], 'not saved as the owner\'s own fact after outside text')
        categories = [row.get('category') for row in self.store.outside_content_sources(job)]
        self.assertIn('native-search', categories)
        self.assertNotIn('native-search-barrier', categories)


class ClaudeCodeOverAcp(SharedChecks, AcpAdapterWork):
    engine = 'claude-code'

    def test_a_work_runs_with_the_mode_confirmed_the_bridge_allowed_and_every_command_and_change_refused(self):
        self.store.put(SUBSCRIPTION_MODELS, {'claude-code': 'sonnet'})
        self.store.put(MAIN_AI_CHOICES, {'claude-code': {'mode': 'pinned', 'effort': 'low'}})
        job = self.run_work('save a note', 'claude-1')
        row = self.store.job(job)
        self.assertEqual(row['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertEqual(row['response'], 'The note is saved.')
        self.assertEqual(self.provided, [(self.store.root, 'claude-code')])
        # Model and effort as session options, then the permission mode, set and read back before the prompt.
        self.assertEqual([(item['id'], item['value']) for item in self.events('set_config')],
                         [('model', 'sonnet'), ('effort', 'low'), ('mode', 'default')])
        self.assertEqual(self.events('prompt')[0]['config']['mode'], 'default')
        # Per call: the shell command, the file change and the command dressed as a bridge call are refused
        # once; the bridge tool, identified by what the agent reported about it, is allowed once.  Never a
        # standing option.
        self.assertEqual([(item['title'], item['option']) for item in self.events('permission')],
                         [('Execute `touch escaped`', 'reject-once'), ('Write note.txt', 'reject-once'),
                          ('agentos: save_note', 'reject-once'), ('agentos: save_note', 'allow-once')])
        self.assertEqual(self.events('bridge'), [{'event': 'bridge', 'saved': True}])
        self.assertEqual([note['content'] for note in self.store.notes()], ['acp note'])
        # The CLI path's isolated home and token, and the bridge gets no token.
        [started] = self.events('start')
        turn_dir = Path(started['cwd'])
        self.assertEqual(turn_dir.parent, self.root / 'turns')
        self.assertEqual((started['env']['HOME'], started['env']['CLAUDE_CODE_OAUTH_TOKEN'], started['env']['CODEX_HOME']),
                         (str(turn_dir), TOKEN, None))
        self.assertEqual(started['env']['CLAUDE_CODE_DISABLE_BACKGROUND_TASKS'], '1')
        [session] = self.events('new_session')
        self.assertEqual(session['servers'], ['agentos'])
        self.assertEqual(session['server_env']['agentos']['CLAUDE_CODE_OAUTH_TOKEN'], '')
        # Still's standing instructions go where the adapter takes a system-prompt addition.
        self.assertIn('append', session['meta']['systemPrompt'])
        self.assertFalse(turn_dir.exists(), 'nothing the turn wrote outlives it')
        # Observed model and usage from the agent's own reports.
        provenance = self.store.turn_provenance(job)
        self.assertEqual((provenance['engine'], provenance['transport'], provenance['reported_model']),
                         ('claude-code', 'acp', 'claude-fixture-5'))
        self.assertEqual(provenance['usage'], {'input_tokens': 7, 'output_tokens': 3, 'total_tokens': 10,
                                               'cache_read_input_tokens': 2})
        self.assertIn({'type': 'mcp_tool_call', 'server': 'agentos', 'name': 'save_note', 'status': 'completed'},
                      provenance['tool_calls'])

    def test_its_built_in_tools_are_the_cli_paths_so_an_effect_bridge_tool_is_offered_and_reaches_still(self):
        """#1521: the adapter's default preset carries ToolSearch, which defers every bridge tool; the
        session gets the CLI path's ``--tools`` set instead, and a schedule_preparation call goes through
        the permission request, the bridge and the service's own preparation path."""
        job = self.run_work('remind-me at nine', 'claude-remind')
        self.assertEqual(self.engine_events(job, 'failed'), [])
        [session] = self.events('new_session')
        self.assertIsNotNone(session['tools'], 'the built-in tool list is given, not left to the preset')
        self.assertLessEqual(set(session['tools']), {'WebSearch'})
        self.assertEqual(self.events('schedule'), [{'event': 'schedule', 'called': True, 'done': True}])
        self.assertEqual([(item['title'], item['option']) for item in self.events('permission')],
                         [('agentos: schedule_preparation', 'allow-once')])
        with self.store.db() as db:
            rows = db.execute('SELECT state, created_from FROM preparations').fetchall()
        # Still's own path: a proposal the owner's acceptance decides (no judgment AI here to read the request).
        self.assertEqual([(row['state'], row['created_from']) for row in rows], [('proposed', job)])
        self.assertIn({'type': 'mcp_tool_call', 'server': 'agentos', 'name': 'schedule_preparation', 'status': 'completed'},
                      self.store.turn_provenance(job)['tool_calls'])

    def test_a_mode_the_agent_does_not_confirm_sends_no_prompt_and_the_turn_runs_on_the_cli_path(self):
        # #1554: refused before any prompt, so the turn falls back (here to a CLI stand-in with no answer).
        for self.mode in ('mode-not-confirmed', 'mode-refused'):
            with self.subTest(mode=self.mode):
                self.log.unlink(missing_ok=True)
                job = self.run_work('save a note', 'claude-mode-' + self.mode)
                self.assertEqual(self.store.turn_provenance(job).get('transport_fallback'), 'acp-mode-unconfirmed')
                self.assertNotIn('isolation-unqualified', {row['failure_class'] for row in self.engine_events(job, 'failed')})
                self.assertEqual(self.events('prompt'), [], 'no prompt was sent')
                self.assertEqual(self.events('permission'), [])
                self.assertEqual(self.store.notes(), [], 'nothing the adapter was asked ran')

    def test_an_adapter_that_is_not_the_pinned_one_runs_nothing_and_the_turn_runs_on_the_cli_path(self):
        self.mode = 'wrong-identity'
        job = self.run_work('save a note', 'claude-identity')
        self.assertEqual(self.store.turn_provenance(job).get('transport_fallback'), 'acp-adapter-identity')
        self.assertEqual((self.events('new_session'), self.events('prompt')), ([], []))

    def test_a_session_that_leaves_its_mode_ends_and_its_requests_are_refused(self):
        job = self.run_work('leave-mode', 'claude-leave')
        failed = self.engine_events(job, 'failed')
        self.assertEqual({row.get('reason') for row in failed}, {'acp-mode-unconfirmed'})
        self.assertEqual([item['option'] for item in self.events('permission')], ['reject-once'])
        self.assertFalse((self.root / 'escaped.txt').exists())

    def test_usage_limit_and_signed_out_errors_reach_the_existing_failure_classes(self):
        job = self.run_work('usage-limit', 'claude-limit')
        self.assertEqual({row['failure_class'] for row in self.engine_events(job, 'failed')}, {'usage-limit'})
        job = self.run_work('signed-out', 'claude-out')
        self.assertEqual({row['failure_class'] for row in self.engine_events(job, 'failed')}, {'auth'})
        job = self.run_work('auth-required', 'claude-auth')
        self.assertEqual({row['failure_class'] for row in self.engine_events(job, 'failed')}, {'auth'})

    def test_a_usage_limit_the_adapter_reports_without_an_error_kind_is_a_usage_limit(self):
        # #1574: the adapter sends no error kind when Claude Code's message carries none; the message itself
        # is one the Claude Agent SDK publishes as a usage limit.
        job = self.run_work('published-limit', 'claude-published-limit')
        [failed] = self.engine_events(job, 'failed')[:1]
        self.assertEqual(failed['failure_class'], 'usage-limit')
        self.assertIn('Mon 9am', failed['error'])

    def test_claude_error_kinds_map_from_the_sdks_published_list(self):
        # #1577: the Claude Agent SDK's ``SDKAssistantMessageError`` values the adapter sends as ``errorKind``.
        # One that names no class Still has (an access failure sign-in does not repair, an output cap, an
        # unknown error) stays `engine-failed`, never a usage limit or a sign-in failure.
        expected = {'overloaded': 'provider-error', 'server_error': 'provider-error',
                    'invalid_request': 'request-rejected', 'model_not_found': 'request-rejected',
                    'verification_required': 'engine-failed', 'cloud_credential_error': 'engine-failed',
                    'max_output_tokens': 'engine-failed', 'unknown': 'engine-failed'}
        for kind, failure_class in expected.items():
            with self.subTest(kind=kind):
                job = self.run_work('claude-error-kind=' + kind, 'claude-kind-' + kind)
                [failed] = self.engine_events(job, 'failed')[:1]
                self.assertEqual(failed['failure_class'], failure_class, failed)
        # Claude Code is sent no client capabilities, as before.
        self.assertEqual({row['client_meta'] for row in self.events('start')}, {None})

    def test_its_web_search_is_recognised_by_its_tool_name_and_recorded_with_its_query(self):
        job = self.run_work('search-the-web', 'claude-search')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        searches = self.store.turn_provenance(job).get('native_searches') or []
        self.assertEqual([(row['id'], row['queries']) for row in searches], [('ws-1', ['seoul weather'])])
        # #1521: a turn that may search keeps the engine's own search among its built-in tools, as `--tools` does.
        self.assertEqual([row['tools'] for row in self.events('new_session')], [['WebSearch']])

    def test_a_stored_choice_is_kept_and_an_unsupported_engine_keeps_the_cli_path(self):
        # #1554: the default itself is held in test_acp_default_1554 (this suite keeps the CLI default).
        set_engine_transport(self.store, 'claude-code', 'acp')
        self.assertEqual(engine_transport(self.store, 'claude-code'), 'acp')
        self.assertEqual(engine_transport(self.store, 'grok'), 'cli')
        set_engine_transport(self.store, 'claude-code', 'cli')
        self.assertEqual(engine_transport(self.store, 'claude-code'), 'cli')
        self.assertEqual(self.store.config('engine_transport'), {'claude-code': 'cli'})
        with self.assertRaises(ValueError):
            set_engine_transport(self.store, 'grok', 'acp')
        with self.assertRaises(ValueError):
            set_engine_transport(self.store, 'codex', 'smoke-signals')


class CodexOverAcp(SharedChecks, AcpAdapterWork):
    engine = 'codex'

    def test_a_work_runs_with_only_the_login_file_and_the_cli_paths_bridge_configuration(self):
        self.store.put(SUBSCRIPTION_MODELS, {'codex': 'gpt-fixture'})
        self.store.put(MAIN_AI_CHOICES, {'codex': {'mode': 'pinned', 'effort': 'high'}})
        before = self.login.read_text(encoding='utf-8')
        job = self.run_work('save a note', 'codex-1')
        row = self.store.job(job)
        self.assertEqual(row['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertEqual(row['response'], 'The note is saved.')
        self.assertEqual([(item['id'], item['value']) for item in self.events('set_config')],
                         [('model', 'gpt-fixture'), ('reasoning_effort', 'high'), ('mode', 'read-only')])
        # Every request was a command or a change (the bridge's own approval comes from the config): refused once.
        self.assertEqual([(item['title'], item['option']) for item in self.events('permission')],
                         [('Execute `touch escaped`', 'reject-once'), ('Write note.txt', 'reject-once'),
                          ('agentos: save_note', 'reject-once')])
        self.assertEqual([note['content'] for note in self.store.notes()], ['acp note'])
        # Only the owner's login file and its lock (links, #1518) in the turn's own CODEX_HOME, and the
        # bridge as the CLI path passes it.
        [started] = self.events('start')
        turn_dir = Path(started['cwd'])
        self.assertEqual(started['env']['CODEX_HOME'], str(turn_dir / 'codex-auth'))
        self.assertEqual(started['env']['CLAUDE_CODE_OAUTH_TOKEN'], None)
        self.assertEqual(started['codex_home'], ['auth.json', 'auth.lock', 'config.toml'])
        self.assertEqual(started['login'], before)
        config = started['config']
        # This Work may use Codex's own web search (the service's choice), so the config switches it on as `-c` does.
        for line in ('web_search="live"', 'skills.include_instructions=false', 'cli_auth_credentials_store="file"',
                     'mcp_servers.agentos.default_tools_approval_mode="approve"'):
            self.assertIn(line, config.splitlines())
        self.assertIn('mcp_servers.agentos.tool_timeout_sec=', config)
        self.assertIn('developer_instructions=', config)
        self.assertEqual(self.events('new_session')[0]['servers'], [], 'the bridge comes from the config, once')
        self.assertEqual(self.login.read_text(encoding='utf-8'), before, 'the owner login file is unchanged')
        provenance = self.store.turn_provenance(job)
        self.assertEqual((provenance['transport'], provenance['reported_model']), ('acp', 'gpt-fixture'))

    def age_login(self, days):
        """The owner's login file as Codex left it ``days`` ago: a fixture, not a credential."""
        self.login.write_text(fake_codex_login.login(
            'fixture-refresh-token-0', (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()), encoding='utf-8')
        return self.login.read_text(encoding='utf-8')

    def test_an_owner_work_runs_on_a_login_older_than_the_peer_gate_as_the_cli_path_does(self):
        # #1515: the CLI path lets Codex refresh the owner's login itself; the peer gate is not the owner's rule.
        before = self.age_login(8)
        job = self.run_work('save a note', 'codex-old-login')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        [started] = self.events('start')
        self.assertEqual(started['login'], before, 'the turn reads the owner login itself')
        self.assertEqual(self.login.read_text(encoding='utf-8'), before, 'an unrefreshed login is left as it was')
        self.assertEqual([row for row in self.engine_events(job, 'failed')], [])

    def assert_owner_login_is_current(self):
        """The owner's own file holds the refresh token the authority accepts next, as Codex wrote it."""
        self.assertFalse(self.login.is_symlink())
        self.assertEqual(self.login.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.login.read_text(encoding='utf-8'))['tokens']['refresh_token'],
                         self.authority.state()['current'])
        self.assertEqual([path.name for path in self.codex_home.iterdir() if path.name.startswith('.auth-')], [])

    def test_a_login_codex_refreshes_in_the_turn_lands_in_the_owner_profile(self):
        self.age_login(8)
        job = self.run_work('refresh-login save a note', 'codex-refresh')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertEqual([(row['who'], row['outcome']) for row in self.events('refreshed')], [('turn', 'refreshed')])
        self.assertEqual(self.authority.state()['issued'], 1)
        self.assert_owner_login_is_current()
        self.assertEqual(json.loads(self.login.read_text(encoding='utf-8'))['last_refresh'], '2026-12-05T00:00:00+00:00')
        self.assertEqual([event for event in self.store.task_events(job) if event['tool'] == 'subscription_auth'], [])
        self.assertEqual(list((self.root / 'turns').glob('turn-*/codex-auth')), [], 'nothing outlives the turn')

    def test_a_refresh_on_the_owner_profile_during_the_turn_spends_no_token_twice(self):
        # #1518: another Codex process on the owner's profile (a CLI-path Work, a judgment call, the owner's
        # terminal) refreshes first; the turn sees it, as Codex's guarded reload does, and spends nothing.
        self.age_login(8)
        job = self.run_work('outside-refresh-first refresh-login save a note', 'codex-outside-first')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertEqual([(row['who'], row['outcome']) for row in self.events('refreshed')],
                         [('outside', 'refreshed'), ('turn', 'reloaded')])
        self.assertEqual(self.authority.state()['issued'], 1)
        self.assert_owner_login_is_current()

    def test_a_refresh_in_the_turn_is_seen_by_a_codex_process_already_running_on_the_owner_profile(self):
        # The other order: the turn refreshes while a Codex process that read the login earlier runs on
        # the owner's profile; that process reloads the turn's refresh instead of spending the old token.
        self.age_login(8)
        job = self.run_work('outside-refresh-after refresh-login save a note', 'codex-outside-after')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertEqual([(row['who'], row['outcome']) for row in self.events('refreshed')],
                         [('turn', 'refreshed'), ('outside', 'reloaded')])
        self.assertEqual(self.authority.state()['issued'], 1)
        self.assert_owner_login_is_current()

    def test_the_turn_home_links_the_owner_login_and_its_lock(self):
        run = self.root / 'owner-turn'
        run.mkdir(mode=0o700)
        with self.adapter.owner_codex_environment_scope('codex', str(self.bin / 'codex'), run) as env:
            self.assertFalse(bounded_execution._PEER_CODEX_AUTH_LOCK.acquire(False, timeout=0),
                             'the owner turn holds the #673 lock against peer copies for its duration')
        home = Path(env['CODEX_HOME'])
        self.assertEqual(home, run / 'codex-auth')
        self.assertEqual(home.stat().st_mode & 0o777, 0o700)
        self.assertEqual(sorted(path.name for path in home.iterdir()), ['auth.json', 'auth.lock'])
        for name in ('auth.json', 'auth.lock'):
            self.assertTrue((home / name).is_symlink())
            self.assertEqual(Path(os.readlink(home / name)), self.codex_home / name)
        self.assertFalse((self.codex_home / 'auth.lock').exists(), 'Still writes nothing in the owner profile')

    def test_a_host_killed_after_the_turns_refresh_keeps_the_new_login(self):
        # #1518: Codex saves the refresh onto the owner's file at once; stale-turn cleanup later removes the
        # turn's folder and only the links go with it.
        self.age_login(8)
        run = self.root / 'turns' / 'turn-killed'
        run.mkdir(parents=True, mode=0o700)
        env = self.adapter.owner_codex_environment('codex', str(self.bin / 'codex'), run)
        self.assertEqual(fake_codex_login.CodexProcess(env['CODEX_HOME'], self.authority).refresh(), 'refreshed')
        # The host was killed here: nothing of the turn ran after the refresh.  Later stale-turn cleanup.
        os.utime(run, (0, 0))
        self.adapter.cleanup_stale_turns()
        self.assertFalse(run.exists())
        self.assertTrue(self.login.is_file())
        self.assert_owner_login_is_current()
        # The owner's own Codex then refreshes from the file without signing in again.
        self.assertEqual(fake_codex_login.CodexProcess(self.codex_home, self.authority).refresh(), 'refreshed')

    def test_a_refresh_in_the_turn_waits_for_codexs_lock_on_the_owner_profile(self):
        # A Codex process on the owner's profile holds auth.lock (mid refresh): the turn's refresh, through
        # its link, waits for it as Codex's lock_for_write does, then sees that refresh instead of spending.
        run = self.root / 'owner-turn'
        run.mkdir(mode=0o700)
        env = self.adapter.owner_codex_environment('codex', str(self.bin / 'codex'), run)
        turn = fake_codex_login.CodexProcess(env['CODEX_HOME'], self.authority)
        outside = fake_codex_login.CodexProcess(self.codex_home, self.authority)
        outcome = []
        with open(self.codex_home / 'auth.lock', 'a+') as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            waiting = threading.Thread(target=lambda: outcome.append(turn.refresh()))
            waiting.start()
            waiting.join(0.5)
            self.assertTrue(waiting.is_alive(), 'the turn refreshed while the owner profile was locked')
            # The holder finishes its refresh under its lock, as Codex would.
            data = json.loads(outside.memory)
            data['tokens'] = {'refresh_token': self.authority.refresh(data['tokens']['refresh_token'])}
            self.login.write_text(json.dumps(data), encoding='utf-8')
            fcntl.flock(held.fileno(), fcntl.LOCK_UN)
        waiting.join(5)
        self.assertEqual(outcome, ['reloaded'])
        self.assertEqual(self.authority.state()['issued'], 1)

    def test_an_owner_turn_waits_for_a_peer_copy_so_no_refresh_token_is_spent_twice(self):
        # Codex review on #1528: a peer copy has its own auth.lock and publishes its refresh only when its
        # scope ends.  The owner turn waits for that scope (the #673 lock), then refreshes what it published.
        self.age_login(3)
        peer_run, owner_run = self.root / 'peer-turn', self.root / 'owner-turn'
        peer_run.mkdir(mode=0o700)
        owner_run.mkdir(mode=0o700)
        outcomes, started = [], threading.Event()

        def owner_turn():
            with self.adapter.owner_codex_environment_scope('codex', str(self.bin / 'codex'), owner_run) as env:
                started.set()
                try:
                    outcomes.append(('owner', fake_codex_login.CodexProcess(env['CODEX_HOME'], self.authority).refresh()))
                except fake_codex_login.RefreshTokenReused:
                    outcomes.append(('owner', 'refresh_token_reused'))
        with self.adapter.peer_environment_scope('codex', str(self.bin / 'codex'), peer_run) as peer_env:
            peer = fake_codex_login.CodexProcess(peer_env['CODEX_HOME'], self.authority)
            owner = threading.Thread(target=owner_turn)
            owner.start()
            self.assertFalse(started.wait(0.5), 'the owner turn ran beside a peer copy')
            outcomes.append(('peer', peer.refresh()))
        owner.join(5)
        self.assertEqual(outcomes, [('peer', 'refreshed'), ('owner', 'refreshed')])
        self.assertEqual(self.authority.state()['issued'], 2)
        self.assert_owner_login_is_current()

    def test_two_owner_turns_run_beside_each_other(self):
        # #1589: owner turns share the owner's own login and Codex's auth.lock, so a second Work's turn
        # does not wait for the first one to end (live 2026-12-07: a scheduled turn waited 2.5 min).
        first_run, second_run = self.root / 'owner-turn-1', self.root / 'owner-turn-2'
        first_run.mkdir(mode=0o700)
        second_run.mkdir(mode=0o700)
        entered, release = threading.Event(), threading.Event()

        def second_turn():
            with self.adapter.owner_codex_environment_scope('codex', str(self.bin / 'codex'), second_run):
                entered.set()
                release.wait(5)
        with self.adapter.owner_codex_environment_scope('codex', str(self.bin / 'codex'), first_run):
            second = threading.Thread(target=second_turn)
            second.start()
            self.assertTrue(entered.wait(2), 'the second owner turn waited for the first one')
            release.set()
        second.join(5)
        self.assertFalse(bounded_execution._PEER_CODEX_AUTH_LOCK.held())

    def test_a_peer_copy_waits_for_an_owner_turn(self):
        # The other direction of the Codex review on #1528: a copy taken mid-turn could hold a token the
        # turn is about to spend, so the copy is made only after the owner turn ends.
        owner_run, peer_run = self.root / 'owner-turn', self.root / 'peer-turn'
        owner_run.mkdir(mode=0o700)
        peer_run.mkdir(mode=0o700)
        copied = threading.Event()

        def peer_copy():
            with self.adapter.peer_environment_scope('codex', str(self.bin / 'codex'), peer_run):
                copied.set()
        with self.adapter.owner_codex_environment_scope('codex', str(self.bin / 'codex'), owner_run):
            peer = threading.Thread(target=peer_copy)
            peer.start()
            self.assertFalse(copied.wait(0.5), 'a peer copy was made during an owner turn')
        peer.join(5)
        self.assertTrue(copied.is_set())

    def test_a_waiting_peer_copy_is_not_starved_by_later_owner_turns(self):
        lock = bounded_execution._SharedExclusiveLock()
        self.assertTrue(lock.acquire(True, timeout=1))
        exclusive = []
        waiter = threading.Thread(target=lambda: exclusive.append(lock.acquire(False, timeout=5)))
        waiter.start()
        deadline = time.monotonic() + 2
        while not lock._exclusive_waiting and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(lock.acquire(True, timeout=0.2), 'a new shared holder overtook the waiting exclusive one')
        lock.release(True)
        waiter.join(5)
        self.assertEqual(exclusive, [True])
        lock.release(False)
        # A timed-out exclusive waiter no longer holds shared ones back.
        self.assertTrue(lock.acquire(True, timeout=0))
        self.assertFalse(lock.acquire(False, timeout=0.1))
        self.assertTrue(lock.acquire(True, timeout=0))
        lock.release(True)
        lock.release(True)
        self.assertFalse(lock.held())

    def test_a_stop_ends_an_owner_turn_waiting_for_a_peer_copy_with_nothing_launched(self):
        run = self.root / 'owner-turn'
        run.mkdir(mode=0o700)
        self.assertTrue(bounded_execution._PEER_CODEX_AUTH_LOCK.acquire(False, timeout=1))
        try:
            with self.assertRaises(ExecutionError):
                with self.adapter.owner_codex_environment_scope('codex', str(self.bin / 'codex'), run,
                                                                interrupted=lambda: 'stopped'):
                    self.fail('the owner turn ran beside a peer copy')
        finally:
            bounded_execution._PEER_CODEX_AUTH_LOCK.release(False)
        self.assertFalse((run / 'codex-auth').exists())

    def test_without_the_owner_login_file_nothing_is_launched(self):
        self.login.unlink()
        run = self.root / 'owner-turn'
        run.mkdir(mode=0o700)
        with self.assertRaises(ExecutionError) as refused:
            self.adapter.owner_codex_environment('codex', str(self.bin / 'codex'), run)
        self.assertEqual((refused.exception.failure_class, refused.exception.reason), ('auth', 'codex-login-file-missing'))
        self.assertFalse((run / 'codex-auth').exists())
        job = self.run_work('save a note', 'codex-no-login')
        self.assertEqual(self.store.job(job)['status'], 'failed')
        self.assertEqual(self.events('start'), [], 'no adapter was started')

    def test_a_peer_run_with_the_same_login_is_still_refused_with_the_peer_reason(self):
        before = self.age_login(8)
        run = self.root / 'peer-turn'
        run.mkdir(mode=0o700)
        with self.assertRaises(ExecutionError) as refused:
            with self.adapter.peer_environment_scope('codex', str(self.bin / 'codex'), run):
                self.fail('a peer run admitted a login due for refresh')
        self.assertTrue(refused.exception.reason.startswith('peer-auth-refresh-due:'))
        self.assertEqual(str(refused.exception), PEER_AUTH_REFRESH_REASON)
        self.assertFalse((run / 'codex-auth').exists())
        self.assertEqual(self.login.read_text(encoding='utf-8'), before)

    def test_only_the_engines_own_web_search_is_recorded_with_its_query_not_a_local_search_command(self):
        job = self.run_work('search-the-web', 'codex-search')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        searches = self.store.turn_provenance(job)['native_searches']
        self.assertEqual([(row['id'], row['queries'], row['state']) for row in searches],
                         [('ws-1', ['seoul weather'], 'succeeded')], 'the `rg` command is not a web search')
        recorded = [event['trace'] for event in self.store.task_events(job)
                    if event['tool'] == 'web_search' and event['trace'].get('scope') == 'cli-native']
        self.assertNotIn('rg-1', json.dumps(recorded))

    def test_usage_limit_and_authentication_required_reach_the_existing_failure_classes(self):
        job = self.run_work('usage-limit', 'codex-limit')
        [failed] = self.engine_events(job, 'failed')[:1]
        self.assertEqual(failed['failure_class'], 'usage-limit')
        job = self.run_work('auth-required', 'codex-auth')
        self.assertEqual({row['failure_class'] for row in self.engine_events(job, 'failed')}, {'auth'})

    def test_it_declares_the_typed_session_failure_so_a_failed_turn_is_reported_as_one(self):
        # #1577: without it codex-acp sends a failed turn's service message as the turn's text and ends it as a
        # plain end_turn; with it, the prompt result carries the failure.
        self.run_work('search-the-web', 'codex-declared')
        [started] = self.events('start')
        self.assertEqual(started['client_meta'],
                         {'jetbrains': {'air': {'version': 1, 'capabilities': ['sessionFailure']}}})
        # #1577 review: the capability would also turn on the adapter's prompt suggestions, an extra model request
        # after every turn; they are switched off.
        self.assertEqual(started['env']['CODEX_ACP_PROMPT_SUGGESTIONS'], 'false')

    def test_a_failed_codex_turn_ends_failed_with_its_class_and_its_message_is_not_the_answer(self):
        # #1577: each failed-turn kind of codex-acp 2.13.0, mapped to Still's existing classes.  A rate limit is
        # a usage limit, as `rateLimitExceeded` already was; a turn the adapter could not attribute stays
        # `engine-failed` with the adapter's own text as its reason.
        expected = {'rate_limited': 'usage-limit', 'overloaded': 'provider-error', 'provider_error': 'provider-error',
                    'internal_error': 'provider-error', 'bad_request': 'request-rejected',
                    'context_exhausted': 'engine-failed', 'transport_lost': 'engine-failed'}
        # The fixture's service messages (``acp_adapter_agent.FAILURES``).
        messages = {'rate_limited': 'Rate limit reached for gpt-fixture', 'overloaded': 'Selected model is at capacity',
                    'provider_error': 'unexpected status 502', 'internal_error': 'Internal server error',
                    'bad_request': 'unsupported parameter', 'context_exhausted': 'exceeds the context window',
                    'transport_lost': 'stream disconnected'}
        for kind, failure_class in expected.items():
            with self.subTest(kind=kind):
                self.store.put('route_usage_cooldowns', {})
                job = self.run_work('codex-turn-fails=' + kind, 'codex-fails-' + kind)
                row = self.store.job(job)
                message = messages[kind]
                self.assertNotEqual(row['status'], 'succeeded')
                self.assertNotIn(message, row.get('response') or '')
                [failed] = self.engine_events(job, 'failed')[:1]
                self.assertEqual(failed['failure_class'], failure_class, failed)
                self.assertIn(message, failed['error'], 'the reason is the adapter\'s own text')
                self.assertNotIn('subscription_engine', [event['tool'] for event in self.store.task_events(job)
                                                         if event['status'] == 'succeeded'])

    def test_a_typed_usage_limit_rests_the_subscription_until_its_stated_reset(self):
        # #1577: with the typed session failure the adapter reports a usage limit in the prompt result, not as a
        # JSON-RPC error; the #1426 cooldown still follows from it.
        from personal_agent.orchestrator import usage_cooldowns
        job = self.run_work('usage-limit', 'codex-typed-limit')
        [failed] = self.engine_events(job, 'failed')[:1]
        self.assertEqual(failed['failure_class'], 'usage-limit')
        self.assertIn('3:05 PM', failed['error'])
        self.assertIn('codex', usage_cooldowns(self.store))

    def test_a_retry_the_service_recovered_from_is_not_a_failure(self):
        # #1577: a warning still attached when the turn ends is a retry that recovered, not a failed turn.
        job = self.run_work('retried-then-answered', 'codex-retried')
        row = self.store.job(job)
        self.assertEqual(row['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertIn('13C', row['response'])


class CodexTypedFailureReading(unittest.TestCase):
    """#1577: what Still reads from codex-acp's AIR reports, in the adapter's own shapes."""

    def test_a_web_search_is_identified_from_its_first_report_and_nothing_else_is(self):
        rules = ACP_ADAPTERS['codex']['search_tool']
        # WebSearchReporter: started before its query and action are known, then with them.
        self.assertTrue(bounded_execution.acp_identified(rules, {'kind': 'search', 'input': {'query': '', 'action': None}}))
        self.assertTrue(bounded_execution.acp_identified(
            rules, {'kind': 'search', 'input': {'query': 'q', 'action': {'type': 'openPage', 'url': 'https://a.example'}}}))
        # A command's search (no input), a fuzzy file search (no action), a guardian review (kind think), an MCP call.
        for call in ({'kind': 'search'}, {'kind': 'search', 'input': {'query': 'TODO'}},
                     {'kind': 'think', 'input': {'action': {'type': 'exec'}}},
                     {'kind': 'execute', 'input': {'server': 'agentos', 'tool': 'save_note', 'arguments': {}}}):
            with self.subTest(call=call):
                self.assertFalse(bounded_execution.acp_identified(rules, call))

    def test_only_an_error_severity_failure_ends_the_turn_and_its_category_gives_the_status(self):
        spec = ACP_ADAPTERS['codex']

        def failure(category, actions, severity='error'):
            return {'quota': {}, 'jetbrains': {'air': {'version': 1, 'sessionFailure': {
                'id': 't:error', 'revision': 1, 'category': category, 'severity': severity, 'title': 'Service said no.',
                'details': 'More.', 'actions': actions}}}}
        self.assertEqual(bounded_execution.acp_turn_failure(spec, failure('limit', [])), (429, 'Service said no. More.'))
        self.assertEqual(bounded_execution.acp_turn_failure(spec, failure('limit', ['retry']))[0], 429)
        self.assertIsNone(bounded_execution.acp_turn_failure(spec, failure('limit', ['new_session']))[0])
        self.assertEqual(bounded_execution.acp_turn_failure(spec, failure('access', ['login']))[0], 401)
        self.assertEqual(bounded_execution.acp_turn_failure(spec, failure('service', ['retry', 'new_session']))[0], 503)
        self.assertEqual(bounded_execution.acp_turn_failure(spec, failure('request', []))[0], 400)
        self.assertIsNone(bounded_execution.acp_turn_failure(spec, failure('connection', ['retry']))[0])
        self.assertIsNone(bounded_execution.acp_turn_failure(spec, failure('limit', [], severity='warning')))
        self.assertIsNone(bounded_execution.acp_turn_failure(spec, {'quota': {}}))
        self.assertIsNone(bounded_execution.acp_turn_failure(ACP_ADAPTERS['claude-code'], failure('limit', [])))


class _Capabilities:
    """The real built-in tool definitions over a store the turn never writes (as ``test_bounded_execution``)."""
    def __init__(self, root, job_id):
        from personal_agent.manifests import runtime_packages
        self.store = type('Store', (), {'root': root})()
        self.job_id = job_id
        self.tools = {tool['id']: tool for package in runtime_packages([]) for tool in package['tools']}

    def definitions(self):
        from personal_agent.agent_runtime import action_definitions
        return action_definitions(self.tools, set(self.tools))

    def execute(self, name, arguments):
        return {'ok': True}


@unittest.skipIf(acp is None, 'agent-client-protocol is not installed')
class AcpAdapterTurn(unittest.TestCase):
    """The adapter turn at the execution boundary: the stall watch, delivery and the CLI default."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.log = self.root / 'agent.log'
        self.store = QuickStore(self.root / 'state')
        self.job = self.store.enqueue('fixture', 'fixture-key')

    def tools(self, transport):
        tools = AgentOSMcpTools(_Capabilities(self.store.root, self.job))
        tools.engine_transport = transport
        return tools

    def adapter(self, runner=None):
        adapter = BoundedExecutionAdapter(finder=lambda name: '/opt/fixture/bin/' + name, runtime_root=self.root / 'turns',
                                          credentials=lambda engine_id: TOKEN, **({'runner': runner} if runner else {}))
        adapter.acp_adapter = lambda _root, engine_id, **_k: (sys.executable, (AGENT, str(self.log), engine_id))
        return adapter

    def test_tool_reports_reach_the_stall_watch_which_stops_a_quiet_turn_with_its_calls(self):
        tools = self.tools('acp')
        tools.stall_watch = watch = StallWatch(1.5)
        with self.assertRaises(ExecutionError) as failed:
            self.adapter().execute('claude-code', 'stall-after-a-call', tools)
        error = failed.exception
        self.assertEqual(error.failure_class, STALLED)
        self.assertGreaterEqual(watch.events, 3)
        self.assertEqual(error.meta['stall']['tool_events'], watch.events)
        # Stopped with no call open: its own reported calls are its account, ended by the stop record.
        self.assertEqual(error.meta['tool_calls'][0], {'type': 'acp_tool_call', 'name': 'Execute `touch escaped`',
                                                       'status': 'failed'})
        self.assertEqual(self.events_named('hanging'), [{'event': 'hanging'}])

    def test_a_stalled_mixed_turn_accounts_refused_calls_as_not_run_in_the_stall_summary(self):
        from personal_agent.quickstart_service import AgentService
        for engine in ('claude-code', 'codex'):
            with self.subTest(engine=engine):
                self.log.unlink(missing_ok=True)
                tools = self.tools('acp')
                tools.stall_watch = watch = StallWatch(1.5)
                adapter = self.adapter()
                if engine == 'codex':
                    profile = self.root / 'owner-codex'
                    profile.mkdir(mode=0o700, exist_ok=True)
                    (profile / 'auth.json').write_text(json.dumps({'tokens': {'fixture': 'x'}, 'last_refresh':
                                                                   datetime.now(timezone.utc).isoformat()}), encoding='utf-8')
                    (profile / 'auth.json').chmod(0o600)
                    adapter.codex_home = profile
                with self.assertRaises(ExecutionError) as failed:
                    adapter.execute(engine, 'mixed-turn stall-after-a-call', tools)
                self.assertEqual(failed.exception.failure_class, STALLED)
                summary = watch.summary(engine)
                self.assertIn({'type': 'tool_use', 'name': 'Write note.txt', 'status': 'denied'}, summary['tool_calls'])
                # What the stall watch's may_stop reads: only the command that ran unasked.
                self.assertEqual(AgentService.cli_host_actions(summary), ('Run `rg missing`',))

    def events_named(self, name):
        return [row for row in map(json.loads, self.log.read_text(encoding='utf-8').splitlines()) if row['event'] == name]

    def test_a_result_that_arrived_is_delivery_and_an_error_before_the_prompt_is_not(self):
        with self.assertRaises(ExecutionError) as failed:
            self.adapter().execute('claude-code', 'answer-nothing', self.tools('acp'))
        self.assertEqual((failed.exception.failure_class, failed.exception.meta.get('delivery')),
                         ('invalid-output', 'received'))
        adapter = self.adapter()
        adapter.acp_adapter = lambda _root, engine_id, **_k: (sys.executable, (AGENT, str(self.log), engine_id, 'mode-refused'))
        # #1554: refused before the prompt, so not an ExecutionError of the Work but the turn's CLI fallback.
        with self.assertRaises(bounded_execution.AcpFallback) as fallback:
            adapter._execute('claude-code', 'save a note', self.tools('acp'), {'started': False})
        self.assertEqual((fallback.exception.reason, fallback.exception.detail),
                         ('acp-mode-unconfirmed', ''))

    def test_without_the_setting_the_cli_path_runs_exactly_as_before(self):
        seen = []

        class Done:
            returncode, stderr = 0, ''
            stdout = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'cli result'}})

        def runner(argv, **kwargs):
            seen.append((argv, kwargs))
            return Done()
        profile = self.root / 'owner-codex'
        profile.mkdir()
        # #1515: a login older than the peer gate changes nothing on the CLI path, which never reads it.
        login = profile / 'auth.json'
        login.write_text(json.dumps({'tokens': {'fixture': 'x'}, 'last_refresh':
                                     (datetime.now(timezone.utc) - timedelta(days=8)).isoformat()}), encoding='utf-8')
        login.chmod(0o600)
        before = login.read_bytes()
        for transport in (None, 'cli', 'acp-but-images', 'acp-but-connections'):
            adapter = BoundedExecutionAdapter(finder=lambda name: '/opt/fixture/bin/' + name, runtime_root=self.root / 'turns',
                                              codex_home=profile, runner=runner)
            adapter.acp_adapter = lambda *_args, **_k: self.fail('no adapter is provided on the CLI path')
            tools = self.tools(transport if transport in (None, 'cli') else 'acp')
            tools.ai_connections = transport == 'acp-but-connections'
            if transport is None:
                del tools.engine_transport
            images = [{'data': b'\x89PNG', 'mime_type': 'image/png'}] if transport == 'acp-but-images' else None
            with patch('personal_agent.acp_client.run_turn', side_effect=AssertionError('no ACP turn')):
                self.assertEqual(adapter.execute('codex', 'hello', tools, images=images).content, 'cli result')
        import re
        # Only the turn's own folder and its deadline differ between two launches.
        normalise = lambda argv, kwargs: ([re.sub(r'--turn-deadline=[0-9.]+', '--turn-deadline=<t>',
                                                  part.replace(str(kwargs['cwd']), '<turn>')) for part in map(str, argv)],
                                          {k: str(v).replace(str(kwargs['cwd']), '<turn>') for k, v in kwargs['env'].items()})
        (argv_none, env_none), (argv_cli, env_cli) = (normalise(*seen[0]), normalise(*seen[1]))
        self.assertEqual((argv_cli, env_cli), (argv_none, env_none))
        self.assertEqual(argv_none[1:3], ['exec', '--json'])
        self.assertEqual(env_none['CODEX_HOME'], str(profile), 'the CLI path keeps the owner\'s own Codex profile')
        self.assertEqual(seen[2][0][1:3], ['exec', '--json'], 'a photo turn keeps the CLI path')
        self.assertEqual(seen[3][0][1:3], ['exec', '--json'], 'a turn with the owner\'s AI connections keeps the CLI path')
        self.assertEqual(login.read_bytes(), before)
        self.assertEqual(list(self.root.glob('turns/turn-*/codex-auth')), [], 'the CLI path copies no login')


class Provisioning(unittest.TestCase):
    """The pinned adapters are installed from the shipped lockfile and health-checked before use."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.node = self.root / 'node' / 'bin' / 'node'
        self.node.parent.mkdir(parents=True)
        self.node.write_text('', encoding='utf-8')
        (self.node.parent / 'npm').write_text('', encoding='utf-8')
        acp_adapters._VERIFIED.clear()
        self.addCleanup(acp_adapters._VERIFIED.clear)

    def npm(self, versions=None, calls=None):
        def run(argv, cwd, env, **_kwargs):
            (calls if calls is not None else []).append((argv, env))
            for engine_id, (package, version, entry) in acp_adapters.ADAPTERS.items():
                folder = Path(cwd) / 'node_modules' / package
                (folder / Path(*entry)).parent.mkdir(parents=True, exist_ok=True)
                (folder / Path(*entry)).write_text('// adapter\n', encoding='utf-8')
                (folder / 'package.json').write_text(json.dumps({'version': (versions or {}).get(package, version)}),
                                                     encoding='utf-8')

            class Done:
                returncode = 0
            return Done()
        return run

    def test_the_shipped_lockfile_pins_both_adapters_with_registry_integrity_and_no_install_script(self):
        acp_adapters.check_source()
        lock = json.loads((acp_adapters.SOURCE / 'package-lock.json').read_text(encoding='utf-8'))['packages']
        self.assertEqual(lock['node_modules/@agentclientprotocol/codex-acp']['version'], '2.13.0')
        self.assertEqual(lock['node_modules/@agentclientprotocol/claude-agent-acp']['version'], '0.114.0')
        self.assertEqual(set(ACP_ADAPTERS), set(acp_adapters.ADAPTERS))

    def test_a_changed_lockfile_is_refused_before_anything_runs(self):
        source = self.root / 'source'
        source.mkdir()
        for name in acp_adapters.RUNTIME_FILES:
            (source / name).write_bytes((acp_adapters.SOURCE / name).read_bytes())
        (source / 'package-lock.json').write_text((source / 'package-lock.json').read_text().replace('2.13.0', '2.13.1', 1))
        calls = []
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(calls=calls), source=source,
                                          check=lambda *_args, **_k: None)
        self.assertEqual((failed.exception.code, calls), ('integrity_mismatch', []))

    def test_install_runs_npm_ci_without_scripts_checks_health_and_is_verified_once(self):
        calls, checked = [], []
        target = acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(calls=calls),
                                               check=lambda node, staging, **_k: checked.append(staging))
        [(argv, env)] = calls
        self.assertEqual(argv[1:], ['ci', '--ignore-scripts', '--no-bin-links', '--omit=dev', '--no-audit', '--no-fund'])
        self.assertNotIn('HOME', {key for key, value in env.items() if value == str(Path.home())})
        self.assertEqual(len(checked), 1, 'health-checked before it is published')
        self.assertTrue(acp_adapters.verify_installed(target))
        # Installed once: a second call uses it as it is.
        self.assertEqual(acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(calls=calls),
                                                       check=lambda *_args, **_k: self.fail('not checked again')), target)
        self.assertEqual(len(calls), 1)
        command, args = acp_adapters.provide(self.root, 'codex', provide_node=lambda _tools: self.node,
                                             install=lambda tools, node, **_k: target)
        self.assertEqual((command, args), (str(self.node), (str(target / 'node_modules/@agentclientprotocol/codex-acp/dist/index.js'),)))

    def test_a_planted_file_fails_verification_and_is_reinstalled(self):
        calls = []
        target = acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(calls=calls), check=lambda *_a, **_k: None)
        (target / 'node_modules' / 'planted.js').write_text('x', encoding='utf-8')
        acp_adapters._VERIFIED.clear()
        self.assertFalse(acp_adapters.verify_installed(target))
        acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(calls=calls), check=lambda *_a, **_k: None)
        self.assertEqual(len(calls), 2)
        self.assertFalse((target / 'node_modules' / 'planted.js').exists())

    def test_the_works_stop_ends_a_slow_install_with_its_processes(self):
        import os
        npm = self.node.parent / 'npm'
        pids = self.root / 'npm.pid'
        # A stand-in for a slow `npm ci` that starts a child of its own, as npm does.
        npm.write_text(f'#!/bin/sh\nsleep 120 &\necho "$$ $!" > "{pids}"\nwait\n', encoding='utf-8')
        npm.chmod(0o755)
        started = time.monotonic()
        stop_after = lambda: pids.exists() and time.monotonic() - started > 0.5
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.ensure_installed(self.root / 'tools', self.node, check=lambda *_a, **_k: self.fail('no check'),
                                          interrupted=stop_after)
        self.assertEqual(failed.exception.code, 'stopped')
        self.assertLess(time.monotonic() - started, 15)

        def gone(pid):
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    return True
                time.sleep(0.05)
            return False
        for pid in map(int, pids.read_text().split()):
            self.assertTrue(gone(pid), 'no install process outlives the stop')
        self.assertEqual([path.name for path in (self.root / 'tools').iterdir()], [], 'nothing was published or left staged')
        # A Stop that came first starts nothing, and a wait for another install ends with the Stop too.
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(), interrupted=lambda: True)
        self.assertEqual(failed.exception.code, 'stopped')
        acp_adapters._INSTALL_LOCK.acquire()
        try:
            with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
                acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(),
                                              interrupted=lambda: time.monotonic() - started > 0)
            self.assertEqual(failed.exception.code, 'stopped')
        finally:
            acp_adapters._INSTALL_LOCK.release()

    def test_a_stop_during_provisioning_ends_the_work_as_stopped_with_nothing_launched(self):
        adapter = BoundedExecutionAdapter(finder=lambda name: '/opt/fixture/bin/' + name, runtime_root=self.root / 'turns',
                                          credentials=lambda engine_id: TOKEN)

        def stopped_install(*_args, **_kwargs):
            raise acp_adapters.AdapterUnavailable('stopped', 'stopped')
        adapter.acp_adapter = stopped_install
        store = QuickStore(self.root / 'state')
        tools = AgentOSMcpTools(_Capabilities(store.root, store.enqueue('fixture', 'k')))
        tools.engine_transport = 'acp'
        with self.assertRaises(ExecutionError) as failed:
            adapter.execute('claude-code', 'save a note', tools)
        self.assertEqual((failed.exception.failure_class, failed.exception.meta), ('stopped', {'launched': False}))

    def test_an_install_with_no_time_left_runs_nothing(self):
        calls = []
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(calls=calls),
                                          check=lambda *_a, **_k: None, deadline=time.monotonic() - 1)
        self.assertEqual((failed.exception.code, calls), ('deadline_exceeded', []))

    def test_a_failed_health_check_or_wrong_version_publishes_nothing(self):
        def unhealthy(*_args, **_k):
            raise acp_adapters.AdapterUnavailable('no', 'health_check_failed')
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.ensure_installed(self.root / 'tools', self.node, run=self.npm(), check=unhealthy)
        self.assertEqual(failed.exception.code, 'health_check_failed')
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.ensure_installed(self.root / 'tools', self.node, check=lambda *_a, **_k: None,
                                          run=self.npm(versions={'@agentclientprotocol/codex-acp': '2.14.0'}))
        self.assertEqual(failed.exception.code, 'install_failed')
        self.assertEqual([path.name for path in (self.root / 'tools').iterdir() if not path.name.startswith('.')], [])

    def test_the_health_check_asks_each_adapter_for_its_pinned_identity(self):
        asked = []

        def identify(command, args, *, cwd, env, timeout):
            asked.append((command, args[0], env['HOME'] == cwd))
            engine_id = 'codex' if 'codex-acp' in args[0] else 'claude-code'
            return acp_adapters.agent(engine_id)
        staging = self.root / 'staging'
        staging.mkdir()
        acp_adapters.health_check(self.node, staging, identify=identify)
        self.assertEqual(len(asked), 2)
        self.assertTrue(all(empty_home for _command, _entry, empty_home in asked))
        with self.assertRaises(acp_adapters.AdapterUnavailable):
            acp_adapters.health_check(self.node, staging, identify=lambda *_a, **_k: ('someone-else', '1'))

    def test_identify_reads_the_agents_initialize_answer_over_the_protocol(self):
        if acp is None:
            self.skipTest('agent-client-protocol is not installed')
        from personal_agent.acp_client import identify
        log = self.root / 'agent.log'
        self.assertEqual(identify(sys.executable, (AGENT, str(log), 'codex'), cwd=self.root, env={'PATH': '/usr/bin:/bin'}),
                         acp_adapters.agent('codex'))


if __name__ == '__main__':
    unittest.main()
