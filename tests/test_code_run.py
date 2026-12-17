"""CONNECT-CODE-01 (#1380): sandboxed code runs, model-free.

The runner protocol is exercised with an injected process; the real sandbox
runs only with AGENTOS_REAL_SANDBOX_TESTS=1 (it starts Seatbelt and a proxy).
"""
import json
import os
import tempfile
import time
import types
import unittest
from unittest import mock

from personal_agent import code_run
from personal_agent.code_run import CodeRunError, CodeRunner
from personal_agent.messages import msg


class FakeProcess:
    """A runner that asks about the given requests, then reports ``result``."""

    def __init__(self, requests=(), result=None, error=None, silent=False):
        self.decisions, self.config = [], None
        self._requests, self._result, self._error, self._silent = list(requests), result, error, silent
        self.terminated = False
        self.stdin = self
        self.stdout = LazyStdout(self)

    def write(self, text):
        message = json.loads(text)
        if self.config is None:
            self.config = message
        else:
            self.decisions.append(message)

    def flush(self):
        pass

    def _lines(self):
        for index, request in enumerate(self._requests, 1):
            yield json.dumps({'type': 'request', 'id': index, **request}) + '\n'
        if self._error:
            yield json.dumps({'type': 'error', 'message': self._error}) + '\n'
        elif not self._silent:
            yield json.dumps({'type': 'result', 'exit': 0, 'timedOut': False, **(self._result or {})}) + '\n'

    def poll(self):
        return None if not self.terminated else 0

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.terminated = True


class LazyStdout:
    """Yield the fake runner's lines only after the host sent its config."""

    def __init__(self, process):
        self.process = process

    def __iter__(self):
        # A run refused before it sent its config never sends one: stop waiting once the process is killed or
        # after a bound, so no reader thread spins on into later tests (it polluted their time.sleep mocks).
        deadline = time.monotonic() + 5
        while self.process.config is None:
            if self.process.terminated or time.monotonic() > deadline:
                return
            time.sleep(0.001)
        yield from self.process._lines()


def runner(process, **kwargs):
    # #208: a run asks the owner store whether work mode is on; this fake store has no row (personal mode).
    store = types.SimpleNamespace(root=tempfile.mkdtemp(), config=lambda key, default=None: default)
    run = CodeRunner(store, 'work-1', popen=lambda *a, **k: process, node='/usr/bin/node',
                     install=lambda store, node: store.root, **kwargs)
    return run


class Arguments(unittest.TestCase):
    def test_refuses_what_this_slice_does_not_support(self):
        bad = [({}, 'code_run_argument_invalid'),
               ({'code': 'print(1)', 'packages': 'requests'}, 'code_run_argument_invalid'),
               ({'code': 'print(1)', 'hosts': 'not a host!'}, 'code_run_argument_invalid'),
               ({'code': 'print(1)', 'hosts': '10.0.0.1'}, 'code_run_argument_invalid'),
               # #1470: a declared mutate or payment is no obstacle (each request needs approval); nonsense is.
               ({'code': 'print(1)', 'effect': 'delete-everything'}, 'code_run_argument_invalid'),
               ({'code': 'print(1)', 'secrets': 'Not_A_Set'}, 'code_run_argument_invalid'),
               ({'code': 'print(1)', 'secrets': 'a,b,c,d,e'}, 'code_run_argument_invalid'),
               ({'code': 'x' * (code_run.MAX_CODE_BYTES + 1)}, 'code_run_argument_invalid')]
        for args, code in bad:
            with self.subTest(args=str(args)[:40]):
                with self.assertRaises(CodeRunError) as caught:
                    code_run._arguments(args)
                self.assertEqual(caught.exception.code, code)

    def test_missing_and_oversized_code_are_told_apart(self):
        for args, key in (({}, 'code_run.code_missing'), ({'code': ' '}, 'code_run.code_missing'),
                          ({'code': 'x' * (code_run.MAX_CODE_BYTES + 1)}, 'code_run.code_too_long')):
            with self.assertRaises(CodeRunError) as caught:
                code_run._arguments(args)
            self.assertEqual(str(caught.exception), msg(key, size=code_run.MAX_CODE_BYTES + 1, limit=code_run.MAX_CODE_BYTES))

    def test_a_status_path_without_a_receipt_settles_nothing_and_refuses_nothing(self):
        self.assertIsNone(code_run._reconcile_argument({'reconcile_path': '/orders'}, ['fixture']))
        self.assertEqual(code_run._reconcile_argument({'reconcile_receipt': '7', 'reconcile_path': '/orders'}, ['fixture']),
                         (7, '/orders'))
        with self.assertRaises(CodeRunError):
            code_run._reconcile_argument({'reconcile_receipt': '7'}, ['fixture'])

    def test_an_unpinned_package_refusal_names_the_item_and_the_way_on(self):
        # #983: a worker retried an unpinned name unchanged; the refusal names it, the form and lib_<set>.
        with self.assertRaises(CodeRunError) as caught:
            code_run._arguments({'code': 'print(1)', 'packages': 'a==1.0, requests'})
        text = str(caught.exception)
        self.assertIn('requests', text)
        self.assertNotIn('a==1.0', text.split('(', 2)[-1])
        self.assertIn('name==1.2.3', text)
        self.assertIn('lib_', text)
        self.assertIn('패키지 없이 바로 import', text)

    def test_accepts_comma_separated_hosts_and_pins(self):
        code, packages, hosts, names, seconds = code_run._arguments(
            {'code': 'print(1)', 'hosts': 'API.example.com:443, data.example.org', 'packages': 'a==1.0,b==2',
             'secrets': 'set-b, set-a', 'timeout_seconds': '999'})
        self.assertEqual(hosts, ['api.example.com', 'data.example.org'])
        self.assertEqual(names, ['set-a', 'set-b'])
        self.assertEqual(packages, ['a==1.0', 'b==2'])
        self.assertEqual(seconds, code_run.MAX_SECONDS)

    def refusal(self, hosts):
        with self.assertRaises(CodeRunError) as caught:
            code_run._arguments({'code': 'print(1)', 'hosts': hosts})
        self.assertEqual(caught.exception.code, 'code_run_argument_invalid')
        return str(caught.exception)

    def test_a_host_refusal_names_each_rejected_host_its_reason_and_the_form(self):
        # #1383: a worker retried unchanged because the refusal did not say which host failed or why.
        text = self.refusal('api.example.com, 10.0.0.1, printer.local, https://data.example.org/v1')
        for part in ('10.0.0.1 (IP 주소)', 'printer.local (설정에 등록하지 않은 사내 이름)',
                     'https://data.example.org/v1 (형식 오류)', 'api.example.com:9443'):
            self.assertIn(part, text)
        self.assertNotIn('api.example.com (', text)
        for host in ('[::1]:8443', '::1'):
            self.assertIn('(IP 주소)', self.refusal(host))
        for host in ('api.example.com:0', 'api.example.com:09443', 'api.example.com:70000'):
            self.assertIn(f'{host} (형식 오류)', self.refusal(host))
        self.assertIn('호스트가 17개', self.refusal(','.join(f'h{i}.example.com' for i in range(17))))

    def test_a_host_may_name_a_port(self):
        # #1383: secret sets and the sandbox runtime take name:port; only this argument refused it.
        hosts = code_run._arguments({'code': 'print(1)', 'hosts': 'api.example.com:9443'})[2]
        self.assertEqual(hosts, ['api.example.com:9443'])

    def test_private_roots_cover_the_owner_home(self):
        self.assertIn(os.path.realpath(os.path.expanduser('~')), code_run.private_roots())


class RequestPolicy(unittest.TestCase):
    def test_a_named_port_limits_reads_to_that_port(self):
        process = FakeProcess(requests=[
            {'method': 'GET', 'host': 'api.example.com:9443', 'port': 9443, 'path': '/'},
            {'method': 'GET', 'host': 'api.example.com:8443', 'port': 8443, 'path': '/'},
            {'method': 'GET', 'host': 'plain.example.com', 'port': 80, 'path': '/'},
            {'method': 'GET', 'host': 'plain.example.com', 'port': 443, 'path': '/'},
            {'method': 'POST', 'host': 'api.example.com:9443', 'port': 9443, 'path': '/'}],
            result={'stdout': '', 'stderr': ''})
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text: text):
            runner(process).run({'code': 'print(1)', 'hosts': 'api.example.com:9443, plain.example.com:80'})
        self.assertEqual([item['allow'] for item in process.decisions], [True, False, True, False, False])

    def test_reads_to_declared_hosts_only(self):
        process = FakeProcess(requests=[
            {'method': 'GET', 'host': 'api.example.com', 'path': '/v1/items'},
            {'method': 'POST', 'host': 'api.example.com', 'path': '/v1/orders'},
            {'method': 'GET', 'host': 'other.example.net', 'path': '/'},
            {'method': 'HEAD', 'host': 'api.example.com:443', 'path': '/'}],
            result={'stdout': 'ok', 'stderr': ''})
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text: text):
            result = runner(process).run({'code': 'print(1)', 'hosts': 'api.example.com'})
        self.assertEqual([item['allow'] for item in process.decisions], [True, False, False, True])
        self.assertEqual([row['allowed'] for row in result['requests']], [True, False, False, True])
        self.assertEqual(result['sources'], ['https://api.example.com/v1/items', 'https://api.example.com/'])
        # The sandbox never inherits the host environment, and home stays unreadable.
        self.assertEqual(set(process.config['env']), {'PATH', 'HOME', 'LANG', 'PYTHONIOENCODING', 'PYTHONDONTWRITEBYTECODE'})
        self.assertEqual(process.config['masked'], [])
        self.assertEqual(process.config['allowedDomains'], ['api.example.com'])
        self.assertIn(os.path.realpath(os.path.expanduser('~')), process.config['denyRead'])
        self.assertEqual(process.config['env']['HOME'], process.config['workdir'])

    def test_output_is_redacted_and_evidence_keeps_no_output_or_code(self):
        process = FakeProcess(result={'stdout': 'token=s3cr3t-value', 'stderr': ''})
        with mock.patch('personal_agent.current_context.redact_known_secrets',
                        lambda store, text: text.replace('s3cr3t-value', '[redacted]')):
            result = runner(process).run({'code': 'print("secret code")', 'hosts': ''})
        self.assertEqual(result['stdout'], 'token=[redacted]')
        kept = json.dumps(code_run.evidence(result))
        self.assertNotIn('secret code', kept)
        self.assertNotIn('token=', kept)
        self.assertIn('code_digest', kept)

    def test_a_direct_api_work_whose_run_reached_a_host_concludes(self):
        # #989: the run's sources joined the Work's source list as dicts, and the direct-API
        # loop's deduplication raised ``unhashable type: 'dict'``, failing the whole Work.
        from pathlib import Path
        from personal_agent.agent_runtime import Capabilities, run_agent
        from personal_agent.providers import ModelAdapter
        from personal_agent.quickstart_store import QuickStore
        from test_agency_loop import CFG, Network, Script, call, finish, judgments
        process = FakeProcess(requests=[{'method': 'GET', 'host': 'api.example.com', 'path': '/v1/items'}],
                              result={'stdout': '3 items', 'stderr': ''})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        events = []
        script = Script({'tool_calls': [call('1', 'code_run', code='print(1)', hosts='api.example.com')]},
                        finish('2', '1', summary='3 items.'))
        caps = Capabilities(QuickStore(Path(tmp.name) / 'data'), ModelAdapter(script), CFG, '', 'job',
                            lambda *row: events.append(row), network=Network(), judgments=judgments(True))
        caps._code_runner = runner(process)
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text: text):
            result = run_agent(caps.adapter, CFG, '', [{'role': 'user', 'content': 'count the items'}], '', caps,
                               lambda *row: events.append(row))
        self.assertEqual(result.outcome, 'succeeded')
        # #1014: the request address stays in Evidence; Still appends no source block to the answer.
        self.assertNotIn('https://api.example.com/v1/items', result.content)
        self.assertIn(('model', 'concluded'), [row[:2] for row in events])


class Failures(unittest.TestCase):
    def test_runner_error_and_silent_exit_are_failures(self):
        for process, code in ((FakeProcess(error='boom'), 'code_run_failed'),
                              (FakeProcess(silent=True), 'code_run_failed')):
            with self.subTest(code=code), self.assertRaises(CodeRunError) as caught:
                runner(process).run({'code': 'print(1)'})
            self.assertEqual(caught.exception.code, code)
            self.assertTrue(process.terminated)

    def test_a_stopped_work_stops_the_run(self):
        process = FakeProcess(silent=True)
        with self.assertRaises(CodeRunError) as caught:
            runner(process, interrupted=lambda: 'stopped').run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_interrupted')
        self.assertTrue(process.terminated)

    def test_without_node_or_a_pin_the_capability_is_unavailable(self):
        store = types.SimpleNamespace(root=tempfile.mkdtemp(), config=lambda key, default=None: default)
        with mock.patch.object(code_run, 'find_node', return_value=None), \
                mock.patch.object(code_run.node_runtime, 'pin', return_value=None):
            run = CodeRunner(store, 'work-1', provide_node=lambda directory: self.fail('nothing to download'))
            self.assertFalse(run.available())
            with self.assertRaises(CodeRunError) as caught:
                run.run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_unavailable')

    def test_a_host_without_node_still_runs_code_on_the_pinned_node(self):
        """#593 (live 2026-11-02): a new Mac without Homebrew Node lost code_run silently.  Where a pin exists the
        capability stays offered, and the first run gets the pinned Node into Still's own tool directory."""
        store = types.SimpleNamespace(root=tempfile.mkdtemp(), config=lambda key, default=None: default)
        provided, installed = [], []

        def provide(directory):
            provided.append(directory)
            return '/still/tools/node-v26/bin/node'

        def install(store, node):
            installed.append(node)
            return store.root

        with mock.patch.object(code_run, 'find_node', return_value=None), \
                mock.patch.object(code_run.node_runtime, 'pin', return_value=('darwin-arm64', 'a' * 64, 'b' * 64)):
            run = CodeRunner(store, 'work-1', popen=lambda *a, **k: FakeProcess(result={'stdout': 'ok', 'stderr': ''}),
                             install=install, provide_node=provide)
            self.assertTrue(run.available())
            self.assertEqual(provided, [], 'offering the tool downloads nothing')
            run.run({'code': 'print(1)'})
            run.run({'code': 'print(2)'})
        self.assertEqual([str(directory) for directory in provided], [os.path.join(store.root, 'tools')])
        self.assertEqual(installed, ['/still/tools/node-v26/bin/node'] * 2)

    def test_a_failed_node_download_runs_nothing(self):
        store = types.SimpleNamespace(root=tempfile.mkdtemp(), config=lambda key, default=None: default)

        def provide(directory):
            raise RuntimeError('the Node.js 26.13.0 download did not match its pinned SHA-256; nothing was run.')

        with mock.patch.object(code_run, 'find_node', return_value=None), \
                mock.patch.object(code_run.node_runtime, 'pin', return_value=('darwin-arm64', 'a' * 64, 'b' * 64)):
            run = CodeRunner(store, 'work-1', popen=lambda *a, **k: self.fail('nothing runs'),
                             install=lambda store, node: self.fail('nothing installs'), provide_node=provide)
            with self.assertRaises(CodeRunError) as caught:
                run.run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_unavailable')


class Runtime(unittest.TestCase):
    def test_install_uses_the_lockfile_without_scripts(self):
        calls = []

        def fake_run(argv, cwd, **kwargs):
            calls.append(argv)
            package = os.path.join(cwd, 'node_modules', '@anthropic-ai', 'sandbox-runtime')
            os.makedirs(package)
            with open(os.path.join(package, 'package.json'), 'w') as handle:
                json.dump({'version': code_run.RUNTIME_VERSION}, handle)
            return types.SimpleNamespace(returncode=0)
        with tempfile.TemporaryDirectory() as root:
            node_dir = os.path.join(root, 'bin')
            os.makedirs(node_dir)
            for name in ('node', 'npm'):
                open(os.path.join(node_dir, name), 'w').close()
            store = types.SimpleNamespace(root=os.path.join(root, 'store'))
            target = code_run.ensure_runtime(store, os.path.join(node_dir, 'node'), run=fake_run)
            self.assertEqual(calls[0][1:], ['ci', '--ignore-scripts', '--omit=dev', '--no-audit', '--no-fund'])
            self.assertTrue((target / 'runner.mjs').is_file())
            self.assertEqual(code_run.ensure_runtime(store, os.path.join(node_dir, 'node'), run=fake_run), target)
            self.assertEqual(len(calls), 1)

    def test_lockfile_pins_the_reviewed_runtime(self):
        lock = json.loads((code_run.SOURCE / 'package-lock.json').read_text())
        entry = lock['packages']['node_modules/@anthropic-ai/sandbox-runtime']
        self.assertEqual(entry['version'], code_run.RUNTIME_VERSION)
        self.assertTrue(all(item.get('integrity') for key, item in lock['packages'].items() if key))


@unittest.skipUnless(os.environ.get('AGENTOS_REAL_SANDBOX_TESTS') == '1', 'starts a real sandbox and proxy')
class RealSandbox(unittest.TestCase):
    def test_home_is_unreadable_and_writes_stay_in_the_run(self):
        store = types.SimpleNamespace(root=tempfile.mkdtemp())
        code = ('import os\n'
                f'for p in [{os.path.expanduser("~/.zshrc")!r}, "/tmp/agentos-run-escape"]:\n'
                '    try:\n'
                '        open(p, "a").close(); print("OPENED", p)\n'
                '    except OSError as e: print("denied", type(e).__name__)\n'
                'open("ok.txt", "w").write("x"); print("workdir ok")\n')
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text: text):
            result = CodeRunner(store, 'work-1').run({'code': code})
        self.assertNotIn('OPENED', result['stdout'])
        self.assertIn('workdir ok', result['stdout'])

    def test_a_held_token_answers_the_code_without_a_request(self):
        # #2034: the proxy returns the token itself; example.invalid never resolves, so anything sent would fail.
        runner = CodeRunner(types.SimpleNamespace(root=tempfile.mkdtemp()), 'work-1')
        runner._intranet_host = lambda host: False
        held = json.dumps({'access_token': 'held-token-000000', 'expires_in': 900})

        def decide(message, policy, check=False):
            runner._sign_in = 'key'
            return True, ''
        code = ('import json, urllib.request\n'
                'q = urllib.request.Request("https://example.invalid/token", b"grant_type=client_credentials")\n'
                'print(sorted(json.load(urllib.request.urlopen(q))))\n')
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text, **_: text), \
                mock.patch.object(runner, '_decide', decide), \
                mock.patch.object(code_run.issued_tokens.ISSUED, 'held', lambda key: (held, True)):
            result = runner.run({'code': code, 'hosts': 'example.invalid'})
        self.assertIn("['access_token', 'expires_in']", result['stdout'], result['stderr'])
        self.assertEqual([row['answered_by'] for row in result['requests']], [code_run.HELD_TOKEN])


if __name__ == '__main__':
    unittest.main()
