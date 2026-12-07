"""#1554: Codex and Claude Code run over their ACP adapters by default; a turn the adapter refuses before any
prompt runs on the CLI path instead, recorded and told once; a failure after the prompt stands (C8).

The adapters are stood in for by the scripted ACP agent (``fixtures/acp_adapter_agent.py``) and the CLI by
a runner that returns one Codex answer; no model, no network, no credential of the owner.
"""
import json
import re
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

try:
    import acp  # noqa: F401
except ImportError:
    acp = None

from personal_agent import acp_adapters, bounded_execution
# Imported before any test's fixture runs: the value Still ships, not the suite's CLI guard (conftest).
from personal_agent.bounded_execution import DEFAULT_ENGINE_TRANSPORT as SHIPPED_DEFAULT
from personal_agent.bounded_execution import (ACP_FALLBACK_IDENTITY, ACP_FALLBACK_MODE, ACP_FALLBACK_UNAVAILABLE,
                                              ENGINE_TRANSPORT_FALLBACK, AgentOSMcpTools, BoundedExecutionAdapter,
                                              ExecutionError, StallWatch, engine_transport, set_engine_transport)
from personal_agent.quickstart_store import QuickStore

sys.path.insert(0, str(Path(__file__).parent))
from test_acp_adapter_engine import AGENT, TOKEN, AcpAdapterWork, _Capabilities  # noqa: E402

CLI_ANSWER = 'cli result'


class Done:
    returncode, stderr = 0, ''
    stdout = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': CLI_ANSWER}})


class TheDefault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = QuickStore(Path(self.tmp.name) / 'state')

    def test_still_ships_acp_as_the_default_for_both_clis(self):
        self.assertEqual(SHIPPED_DEFAULT, 'acp')

    def test_no_stored_row_is_acp_and_a_stored_cli_is_kept(self):
        with patch.object(bounded_execution, 'DEFAULT_ENGINE_TRANSPORT', SHIPPED_DEFAULT):
            self.assertEqual((engine_transport(self.store, 'codex'), engine_transport(self.store, 'claude-code')),
                             ('acp', 'acp'))
            # An engine with no pinned adapter keeps its CLI path whatever the default.
            self.assertEqual(engine_transport(self.store, 'grok'), 'cli')
            set_engine_transport(self.store, 'codex', 'cli')
            self.assertEqual(self.store.config('engine_transport'), {'codex': 'cli'})
            self.assertEqual((engine_transport(self.store, 'codex'), engine_transport(self.store, 'claude-code')),
                             ('cli', 'acp'))
            set_engine_transport(self.store, 'claude-code', 'cli')
            set_engine_transport(self.store, 'codex', 'acp')
            self.assertEqual(self.store.config('engine_transport'), {'codex': 'acp', 'claude-code': 'cli'})
            # A row that is not a transport is no choice: the default.
            self.store.put('engine_transport', {'codex': 'smoke-signals'})
            self.assertEqual(engine_transport(self.store, 'codex'), 'acp')


@unittest.skipIf(acp is None, 'agent-client-protocol is not installed')
class TurnFallback(unittest.TestCase):
    """The execution boundary: which ACP failures run the turn on the CLI path, and which stand."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.log = self.root / 'agent.log'
        self.store = QuickStore(self.root / 'state')
        self.job = self.store.enqueue('fixture', 'fixture-key')
        self.profile = self.root / 'owner-codex'
        self.profile.mkdir(mode=0o700)
        login = self.profile / 'auth.json'
        login.write_text(json.dumps({'tokens': {'fixture': 'x'}, 'last_refresh': datetime.now(timezone.utc).isoformat()}),
                         encoding='utf-8')
        login.chmod(0o600)
        self.launches = []

    def runner(self, argv, **kwargs):
        self.launches.append((argv, kwargs))
        return Done()

    def tools(self, transport='acp'):
        tools = AgentOSMcpTools(_Capabilities(self.store.root, self.job))
        tools.engine_transport = transport
        return tools

    def adapter(self, mode=''):
        adapter = BoundedExecutionAdapter(finder=lambda name: '/opt/fixture/bin/' + name, runtime_root=self.root / 'turns',
                                          codex_home=self.profile, credentials=lambda engine_id: TOKEN, runner=self.runner)
        adapter.acp_adapter = lambda _root, engine_id, **_k: (sys.executable, (AGENT, str(self.log), engine_id,
                                                                                *((mode,) if mode else ())))
        return adapter

    def agent_events(self, name):
        rows = [json.loads(line) for line in self.log.read_text(encoding='utf-8').splitlines()] if self.log.exists() else []
        return [row for row in rows if row['event'] == name]

    @staticmethod
    def normalise(argv, kwargs):
        """Only the turn's own folder and its deadline differ between two launches."""
        return ([re.sub(r'--turn-deadline=[0-9.]+', '--turn-deadline=<t>', part.replace(str(kwargs['cwd']), '<turn>'))
                 for part in map(str, argv)],
                {key: str(value).replace(str(kwargs['cwd']), '<turn>') for key, value in kwargs['env'].items()})

    def test_a_stored_cli_runs_the_cli_path_with_no_adapter(self):
        adapter = self.adapter()
        adapter.acp_adapter = lambda *_a, **_k: self.fail('no adapter is provided for a stored cli')
        with patch('personal_agent.acp_client.run_turn', side_effect=AssertionError('no ACP turn')):
            result = adapter.execute('codex', 'hello', self.tools('cli'))
        self.assertEqual(result.content, CLI_ANSWER)
        self.assertNotIn('transport_fallback', result.meta)
        self.assertEqual(self.launches[0][0][1:3], ['exec', '--json'])

    def test_a_refusal_before_any_prompt_runs_the_turn_on_the_cli_path_as_a_cli_turn(self):
        plain = self.adapter()
        plain.execute('codex', 'hello', self.tools('cli'))
        baseline = self.normalise(*self.launches.pop())

        def unavailable(*_args, **_kwargs):
            raise acp_adapters.AdapterUnavailable('fixture', 'install_failed')
        def preparing(store_root, engine_id, **_kwargs):
            # The shipped provider with an adapter not installed yet: it starts no install in this test.
            return acp_adapters.provide_prepared(store_root, engine_id, prepare=lambda _root: False)
        cases = (('wrong-identity', None, ACP_FALLBACK_IDENTITY), ('mode-refused', None, ACP_FALLBACK_MODE),
                 ('mode-not-confirmed', None, ACP_FALLBACK_MODE), ('', unavailable, ACP_FALLBACK_UNAVAILABLE),
                 ('', preparing, ACP_FALLBACK_UNAVAILABLE), ('exit-in-setup', None, ACP_FALLBACK_UNAVAILABLE))
        for engine in ('codex', 'claude-code'):
            for mode, provide, reason in cases:
                with self.subTest(engine=engine, mode=mode or provide.__name__, reason=reason):
                    self.log.unlink(missing_ok=True)
                    self.launches.clear()
                    adapter = self.adapter(mode)
                    if provide is not None:
                        adapter.acp_adapter = provide
                    tools = self.tools()
                    tools.stall_watch = watch = StallWatch(60)
                    if engine == 'codex':
                        result = adapter.execute(engine, 'hello', tools)
                        self.assertEqual(result.content, CLI_ANSWER)
                        meta = result.meta
                        # The CLI path's own launch, byte for byte as a stored cli gives it.
                        self.assertEqual(self.normalise(*self.launches[0]), baseline)
                    else:
                        # Claude Code's CLI path is a stream session; that it starts, not its answer, is the point.
                        with patch.object(adapter, '_session_identity', return_value=None), \
                                patch.object(adapter, 'steer_session', return_value=None):
                            try:
                                meta = adapter.execute(engine, 'hello', tools).meta
                            except ExecutionError as exc:
                                meta = exc.meta
                        self.assertTrue(self.launches, 'the CLI path was launched')
                    self.assertEqual((meta.get('transport'), meta.get('transport_fallback')), ('cli', reason))
                    self.assertNotIn('delivery', meta, 'nothing reached the adapter')
                    self.assertEqual(self.agent_events('prompt'), [], 'no prompt was sent over ACP')
                    self.assertEqual(self.agent_events('permission'), [])
                    self.assertIsNone(watch.acp_calls, 'the stall watch reads the CLI path')

    def test_a_failure_after_the_prompt_stands_with_its_own_class_and_no_cli_launch(self):
        for engine in ('codex', 'claude-code'):
            for request, failure_class in (('usage-limit', 'usage-limit'), ('leave-mode', 'isolation-unqualified'),
                                           ('answer-nothing', 'invalid-output')):
                with self.subTest(engine=engine, request=request):
                    self.log.unlink(missing_ok=True)
                    self.launches.clear()
                    with self.assertRaises(ExecutionError) as failed:
                        self.adapter().execute(engine, request, self.tools())
                    self.assertEqual(failed.exception.failure_class, failure_class)
                    self.assertNotIn('transport_fallback', failed.exception.meta or {})
                    self.assertNotEqual(failed.exception.meta, {'launched': False})
                    self.assertEqual(self.launches, [], 'the CLI path never ran the same input again')
                    self.assertTrue(self.agent_events('prompt'))

    def test_a_session_that_asked_for_a_call_before_its_mode_failed_does_not_fall_back(self):
        for engine in ('codex', 'claude-code'):
            with self.subTest(engine=engine):
                self.log.unlink(missing_ok=True)
                self.launches.clear()
                with self.assertRaises(ExecutionError) as failed:
                    self.adapter('ask-then-refuse-mode').execute(engine, 'hello', self.tools())
                self.assertEqual((failed.exception.failure_class, failed.exception.reason),
                                 ('isolation-unqualified', ACP_FALLBACK_MODE))
                self.assertNotEqual(failed.exception.meta, {'launched': False})
                self.assertNotIn('transport_fallback', failed.exception.meta)
                self.assertEqual(self.agent_events('prompt'), [])
                self.assertEqual([row['option'] for row in self.agent_events('permission')], ['reject-once'])
                self.assertEqual(self.launches, [], 'the CLI path never ran after the agent acted')

    def test_a_stop_or_spent_time_while_preparing_the_adapter_runs_nothing(self):
        for code, failure_class in (('stopped', 'stopped'), ('deadline_exceeded', 'start-failed')):
            with self.subTest(code=code):
                adapter = self.adapter()

                def refused(*_args, _code=code, **_kwargs):
                    raise acp_adapters.AdapterUnavailable('fixture', _code)
                adapter.acp_adapter = refused
                with self.assertRaises(ExecutionError) as failed:
                    adapter.execute('codex', 'hello', self.tools())
                self.assertEqual((failed.exception.failure_class, failed.exception.meta), (failure_class, {'launched': False}))
                self.assertEqual(self.launches, [])

    def test_a_cli_failure_after_the_fallback_carries_the_reason(self):
        def refused(argv, **kwargs):
            self.launches.append((argv, kwargs))

            class Failed:
                returncode, stdout, stderr = 1, '', 'fixture failure'
            return Failed()
        adapter = self.adapter('wrong-identity')
        adapter.runner = refused
        with self.assertRaises(ExecutionError) as failed:
            adapter.execute('codex', 'hello', self.tools())
        self.assertEqual(failed.exception.meta.get('transport_fallback'), ACP_FALLBACK_IDENTITY)
        self.assertEqual(len(self.launches), 1)


@unittest.skipIf(acp is None, 'agent-client-protocol is not installed')
class WorkNotice(AcpAdapterWork):
    """A Work whose ACP turn fell back: recorded in its turn record, told once, shown in Settings."""
    engine = 'codex'

    def setUp(self):
        super().setUp()
        self.patched = patch.object(bounded_execution, 'DEFAULT_ENGINE_TRANSPORT', SHIPPED_DEFAULT)
        self.patched.start()
        self.addCleanup(self.patched.stop)
        self.launches = []

        def runner(argv, **kwargs):
            if argv[1:3] == ['exec', '--json']:
                self.launches.append(argv)
                return Done()
            return self.real_runner(argv, **kwargs)
        self.real_runner = self.adapter.runner
        self.adapter.runner = runner

    def work(self, request, key):
        job = self.store.enqueue('acp default request: ' + request, key)
        self.assertTrue(self.service.run_one())
        return job

    def route(self):
        return next(row for row in self.service.main_ai.status()['routes'] if row['id'] == self.engine)

    def test_with_no_stored_row_a_work_runs_over_acp(self):
        self.assertIsNone(self.store.config('engine_transport'))
        job = self.work('save a note', 'default-acp')
        self.assertEqual(self.store.job(job)['status'], 'succeeded', self.engine_events(job, 'failed'))
        self.assertEqual(self.store.turn_provenance(job)['transport'], 'acp')
        self.assertEqual(self.launches, [])
        self.assertTrue(self.events('prompt'))
        self.assertEqual((self.route()['engine_transport'], self.route()['transport_fallback']), ('acp', ''))

    def test_a_fallback_is_recorded_and_told_once_until_acp_runs_again(self):
        self.mode = 'wrong-identity'
        first = self.work('hello', 'fallback-1')
        self.assertEqual(self.store.job(first)['status'], 'succeeded', self.engine_events(first, 'failed'))
        provenance = self.store.turn_provenance(first)
        self.assertEqual((provenance.get('transport'), provenance.get('transport_fallback')), ('cli', ACP_FALLBACK_IDENTITY))
        told = self.store.job(first)['response']
        self.assertIn('Codex', told)
        self.assertIn(CLI_ANSWER, told)
        self.assertEqual(self.store.config(ENGINE_TRANSPORT_FALLBACK), {'codex': ACP_FALLBACK_IDENTITY})
        self.assertEqual((self.route()['engine_transport'], self.route()['transport_fallback']),
                         ('acp', ACP_FALLBACK_IDENTITY))
        second = self.work('hello again', 'fallback-2')
        self.assertEqual(self.store.job(second)['response'], CLI_ANSWER, 'told once')
        self.assertEqual(len(self.launches), 2)
        # The adapter works again: the record clears, so a later fallback is told again.
        self.mode = ''
        self.work('save a note', 'acp-again')
        self.assertEqual(self.store.config(ENGINE_TRANSPORT_FALLBACK), {})
        self.mode = 'mode-refused'
        again = self.work('hello once more', 'fallback-3')
        self.assertNotEqual(self.store.job(again)['response'], CLI_ANSWER)
        self.assertEqual(self.store.config(ENGINE_TRANSPORT_FALLBACK), {'codex': ACP_FALLBACK_MODE})

    def test_a_first_install_under_way_is_not_told_but_a_failed_install_is(self):
        """#1566: ``preparing`` runs the turn as before and says nothing; ``install_failed`` is told once."""
        def preparing(store_root, engine_id, **_kwargs):
            return acp_adapters.provide_prepared(store_root, engine_id, prepare=lambda _root: False)
        self.adapter.acp_adapter = preparing
        self.addCleanup(acp_adapters._PREPARE_FAILED.clear)
        first = self.work('hello', 'preparing-1')
        provenance = self.store.turn_provenance(first)
        self.assertEqual((provenance.get('transport'), provenance.get('transport_fallback')), ('cli', ACP_FALLBACK_UNAVAILABLE))
        self.assertEqual(self.store.job(first)['response'], CLI_ANSWER, 'a first install is not told')
        self.assertIn(self.store.config(ENGINE_TRANSPORT_FALLBACK), (None, {}))
        self.assertEqual(self.route()['transport_fallback'], '')
        # The background install failed: the next turn names it, once.
        acp_adapters._PREPARE_FAILED[str(Path(self.store.root))] = time.monotonic()
        failed = self.work('hello again', 'preparing-2')
        told = self.store.job(failed)['response']
        self.assertNotEqual(told, CLI_ANSWER)
        self.assertIn('Codex', told)
        self.assertEqual(self.store.config(ENGINE_TRANSPORT_FALLBACK), {'codex': ACP_FALLBACK_UNAVAILABLE})
        self.assertEqual(self.store.job(self.work('once more', 'preparing-3'))['response'], CLI_ANSWER, 'told once')

    def test_start_installs_the_adapters_in_the_background_only_for_an_engine_over_acp(self):
        """#1566: the install starts when Still starts, not on the first Work's turn; #1572: workers count."""
        started = []
        main_ai = self.service.main_ai

        def prepare():
            return main_ai.prepare_acp_adapters(prepare=lambda root: started.append(root) or True)
        engines = self.service.subscription_engines
        with patch.object(acp_adapters, 'ready', return_value=False):
            with patch.object(engines, 'available', return_value=[]):
                self.assertTrue(prepare(), 'the Main AI over ACP')
                self.assertEqual(started, [self.store.root])
                set_engine_transport(self.store, 'codex', 'cli')
                self.assertFalse(prepare(), 'a stored cli')
                set_engine_transport(self.store, 'codex', 'acp')
                self.store.put('subscription_engine', {'id': 'grok'})
                self.assertFalse(prepare(), 'a Main AI with no adapter and no installed worker')
            workers = [{'id': 'claude-code', 'installed': True}, {'id': 'grok', 'installed': True},
                       {'id': 'codex', 'installed': False}]
            with patch.object(engines, 'available', return_value=workers):
                self.assertTrue(prepare(), 'an installed worker over ACP')
                set_engine_transport(self.store, 'claude-code', 'cli')
                self.assertFalse(prepare(), 'the installed worker keeps its CLI path')
        self.store.put('subscription_engine', {'id': 'codex'})
        with patch.object(acp_adapters, 'ready', return_value=True):
            self.assertFalse(prepare(), 'already installed')
        self.assertEqual(len(started), 2)

    def test_a_stored_cli_shows_in_settings_and_runs_no_adapter(self):
        set_engine_transport(self.store, 'codex', 'cli')
        job = self.work('hello', 'stored-cli')
        self.assertEqual(self.store.job(job)['response'], CLI_ANSWER)
        self.assertEqual(self.provided, [])
        self.assertEqual((self.route()['engine_transport'], self.route()['transport_kept']), ('cli', 'setting'))

    def test_settings_names_the_cli_path_while_the_owners_ai_connections_are_on(self):
        self.assertEqual((self.route()['engine_transport'], self.route()['transport_kept']), ('acp', ''))
        self.store.put(self.service.AI_CONNECTIONS_KEY, {'enabled': True})
        self.assertEqual((self.route()['engine_transport'], self.route()['transport_kept']), ('cli', 'ai_connections'))
        # A route with no pinned adapter shows no transport line.
        grok = next(row for row in self.service.main_ai.status()['routes'] if row['id'] == 'grok')
        self.assertNotIn('engine_transport', grok)

    def test_settings_names_the_cli_path_under_strict_or_an_unrecognised_isolation_profile(self):
        for row in ({'profile': 'strict-isolated', 'qualified': {}}, {'profile': 'from-a-later-build'}):
            with self.subTest(row=row):
                self.store.put('subscription_isolation', row)
                self.assertEqual((self.route()['engine_transport'], self.route()['transport_kept']), ('cli', 'profile'))


class BackgroundInstall(unittest.TestCase):
    """#1554: a Work never waits for the first adapter install; it runs in the background, one at a time."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        acp_adapters._PREPARE_FAILED.clear()
        self.addCleanup(acp_adapters._PREPARE_FAILED.clear)

    def test_an_adapter_not_installed_yet_raises_preparing_and_starts_the_install(self):
        started = []
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.provide_prepared(self.root, 'codex', prepare=started.append)
        self.assertEqual((failed.exception.code, started), ('preparing', [self.root]))
        with patch.object(acp_adapters, 'ready', return_value=True), \
                patch.object(acp_adapters, 'provide', return_value=('node', ('entry',))) as provide:
            self.assertEqual(acp_adapters.provide_prepared(self.root, 'codex', prepare=started.append), ('node', ('entry',)))
        provide.assert_called_once()
        self.assertEqual(len(started), 1, 'an installed adapter starts no install')

    def test_after_a_failed_install_the_turn_is_told_install_failed(self):
        """#1566: ``preparing`` only while no install failed; a failed one is a cause the owner hears."""
        acp_adapters._PREPARE_FAILED[str(self.root)] = time.monotonic()
        started = []
        with self.assertRaises(acp_adapters.AdapterUnavailable) as failed:
            acp_adapters.provide_prepared(self.root, 'codex', prepare=started.append)
        self.assertEqual((failed.exception.code, started), ('install_failed', [self.root]))

    def test_one_install_at_a_time_and_a_failed_one_waits_before_the_next(self):
        import threading
        release, calls, now = threading.Event(), [], [100.0]

        def slow_install(store_root, engine_id):
            calls.append(engine_id)
            release.wait(10)
            raise acp_adapters.AdapterUnavailable('fixture', 'install_failed')
        clock = lambda: now[0]
        self.assertTrue(acp_adapters.prepare_in_background(self.root, install=slow_install, clock=clock))
        self.assertFalse(acp_adapters.prepare_in_background(self.root, install=slow_install, clock=clock), 'one at a time')
        # A Work meanwhile is not ready: its turn takes the CLI path at once.
        self.assertFalse(acp_adapters.ready(self.root))
        release.set()
        for _ in range(200):
            if not acp_adapters._PREPARING.locked():
                break
            time.sleep(0.01)
        self.assertFalse(acp_adapters._PREPARING.locked())
        self.assertFalse(acp_adapters.prepare_in_background(self.root, install=slow_install, clock=clock), 'cooling down')
        now[0] += acp_adapters.PREPARE_RETRY_SECONDS + 1
        done = []
        self.assertTrue(acp_adapters.prepare_in_background(self.root, install=lambda *a: done.append(a), clock=clock))
        for _ in range(200):
            if not acp_adapters._PREPARING.locked():
                break
            time.sleep(0.01)
        self.assertEqual(len(done), 1)
        self.assertNotIn(str(self.root), acp_adapters._PREPARE_FAILED)
        self.assertEqual(calls, ['codex'])


class NoticeText(unittest.TestCase):
    def test_every_reason_has_a_notice_in_every_locale(self):
        catalog = json.loads((Path(bounded_execution.__file__).parent / 'messages.json').read_text(encoding='utf-8'))
        for reason in bounded_execution.ACP_FALLBACK_REASONS:
            row = catalog['work_executor.transport_fallback.' + reason]
            self.assertEqual(set(row), {'ko', 'en', 'ja', 'zh'})
            for text in row.values():
                self.assertIn('{engine}', text)
                self.assertIn('CLI', text)


if __name__ == '__main__':
    unittest.main()
