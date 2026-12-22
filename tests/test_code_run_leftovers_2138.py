"""A code run leaves no temporary folder behind (#2138).

sandbox-runtime writes its certificate authority (with its key), trust bundle and sockets to the runner's temporary
folder and removes them in ``reset()``.  The runner now resets before it reports and on SIGTERM; each run's runner
gets a folder Still owns and removes after the runner exits; and older leftovers are swept by exact name, owner and
age.  The real sandbox cases run only with AGENTOS_REAL_SANDBOX_TESTS=1.
"""
import os
import tempfile
import time
import types
import unittest
from unittest import mock

from personal_agent import code_run
from personal_agent.code_run import CodeRunError, CodeRunner
from test_code_run import FakeProcess, runner


class RunnerFolder(unittest.TestCase):
    def run_with(self, process, **kwargs):
        seen = {}

        def popen(*args, **options):
            seen['tmp'] = options['env']['TMPDIR']
            seen['existed'] = os.path.isdir(seen['tmp'])
            return process
        run = runner(process, **kwargs)
        run.popen = popen
        return run, seen

    def test_each_run_has_its_own_folder_removed_after_the_runner_ends(self):
        for process, kwargs in ((FakeProcess(result={'stdout': 'ok', 'stderr': ''}), {}),
                                (FakeProcess(error='boom'), {}),
                                (FakeProcess(silent=True), {'interrupted': lambda: 'stopped'})):
            with self.subTest(kwargs=kwargs):
                run, seen = self.run_with(process, **kwargs)
                try:
                    run.run({'code': 'print(1)'})
                except CodeRunError:
                    pass
                self.assertTrue(seen['existed'])
                self.assertTrue(os.path.basename(seen['tmp']).startswith(code_run.RUNNER_TMP_PREFIX))
                self.assertFalse(os.path.exists(seen['tmp']))

    def test_a_runner_that_cannot_start_leaves_no_folder(self):
        made = []
        real = tempfile.mkdtemp

        def mkdtemp(*args, **kwargs):
            made.append(real(*args, **kwargs))
            return made[-1]
        run = runner(FakeProcess())
        run.popen = mock.Mock(side_effect=OSError('no node'))
        with mock.patch.object(code_run.tempfile, 'mkdtemp', mkdtemp), self.assertRaises((CodeRunError, OSError)):
            run.run({'code': 'print(1)'})
        ours = [path for path in made if os.path.basename(path).startswith(code_run.RUNNER_TMP_PREFIX)]
        self.assertEqual(len(ours), 1)
        self.assertFalse(os.path.exists(ours[0]))


class Sweep(unittest.TestCase):
    def setUp(self):
        self.parent = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__('shutil').rmtree(self.parent, ignore_errors=True))
        self.now = max(time.time(), code_run.LEGACY_BEFORE + 2 * 86400)
        self.old = self.now - code_run.LEFTOVER_SECONDS - 60
        self.legacy = code_run.LEGACY_BEFORE - code_run.LEGACY_IDLE_SECONDS - 60

    def folder(self, name, files=(), *, age=None):
        path = os.path.join(self.parent, name)
        os.mkdir(path)
        for file in files:
            open(os.path.join(path, file), 'w').close()
        stamp = self.old if age is None else age
        os.utime(path, (stamp, stamp))
        return path

    def test_only_old_folders_of_ours_by_exact_name_and_content_go(self):
        gone = [self.folder(code_run.RUNNER_TMP_PREFIX + 'abc123', ['srt-ca-x']),
                self.folder('srt-ca-AbC123', ['ca.crt', 'ca.key'], age=self.legacy),
                self.folder('srt-ca-Zz9yY8', ['trust-bundle.crt'], age=self.legacy)]
        kept = [self.folder(code_run.RUNNER_TMP_PREFIX + 'fresh1', age=self.now),
                self.folder('srt-ca-Fresh1', ['ca.crt'], age=self.now),
                # Another tool's folder of the same name: idle under three days, or made after runners had their own.
                self.folder('srt-ca-Idle01', ['ca.crt'], age=self.now - code_run.LEGACY_IDLE_SECONDS + 60),
                self.folder('srt-ca-After1', ['ca.crt'], age=code_run.LEGACY_BEFORE + 60),
                self.folder('srt-ca-Other1', ['ca.crt', 'notes.txt']),
                self.folder('srt-ca-toolong1', ['ca.crt']),
                self.folder('srt-mux-abcdef'),
                self.folder('claude-502')]
        os.symlink(gone[1], os.path.join(self.parent, 'srt-ca-Link01'))
        self.assertEqual(code_run.sweep_leftovers(self.parent, now=self.now), len(gone))
        self.assertEqual([os.path.exists(path) for path in gone], [False] * len(gone))
        self.assertEqual([os.path.exists(path) for path in kept], [True] * len(kept))

    def test_a_folder_of_another_user_is_left(self):
        path = self.folder('srt-ca-AbC123', ['ca.crt'])
        with mock.patch.object(code_run.os, 'getuid', return_value=os.getuid() + 1):
            self.assertEqual(code_run.sweep_leftovers(self.parent, now=self.now), 0)
        self.assertTrue(os.path.exists(path))

    def test_superseded_runtimes_go_once_unused_for_a_day_and_the_current_stays(self):
        root = types.SimpleNamespace(root=self.parent)
        current = code_run._runtime_digest()[:16]
        base = os.path.join(self.parent, 'sandbox-runtime')
        for name in (current, '0123456789abcdef', 'fedcba9876543210'):
            os.makedirs(os.path.join(base, name, 'node_modules', code_run.RUNTIME_PACKAGE))
            open(os.path.join(base, name, 'node_modules', code_run.RUNTIME_PACKAGE, 'package.json'), 'w').close()
        unused = time.time() - code_run.LEFTOVER_SECONDS - 60
        os.utime(os.path.join(base, current), (unused, unused))
        os.utime(os.path.join(base, '0123456789abcdef'), (unused, unused))
        os.makedirs(os.path.join(base, 'install-staging'))
        self.assertEqual(str(code_run.ensure_runtime(root, '/usr/bin/node')), os.path.join(base, current))
        # Another revision used 'fedcba…' within the day; the current one is marked as used now.
        self.assertEqual(sorted(os.listdir(base)), sorted([current, 'fedcba9876543210', 'install-staging']))
        self.assertGreater(os.stat(os.path.join(base, current)).st_mtime, unused + 60)


@unittest.skipUnless(os.environ.get('AGENTOS_REAL_SANDBOX_TESTS') == '1', 'starts a real sandbox and proxy')
class RealRunnerLeavesNothing(unittest.TestCase):
    """The runner itself empties its folder before Still removes it: success, failure, timeout and cancel."""

    def run_and_look(self, code, **kwargs):
        left = []
        real = code_run._remove_tree

        def remove(path):
            if os.path.basename(path).startswith(code_run.RUNNER_TMP_PREFIX):
                left.append(sorted(os.listdir(path)))
            real(path)
        store = types.SimpleNamespace(root=tempfile.mkdtemp(), config=lambda key, default=None: default)
        run = CodeRunner(store, 'work-1', **kwargs)
        run._intranet_host = lambda host: False
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text, **_: text), \
                mock.patch.object(code_run, '_remove_tree', remove):
            try:
                run.run({'code': code, 'hosts': 'example.com'})
            except CodeRunError:
                pass
        return left

    def test_success_failure_timeout_and_cancel(self):
        started = []

        def cancel_after_start():
            if not started:
                started.append(time.monotonic())
            return 'stopped' if time.monotonic() - started[0] > 3 else None
        cases = {'success': ('print(1)', {}), 'failure': ('raise SystemExit(3)', {}),
                 'timeout': ('import time; time.sleep(60)', {}), 'cancel': ('import time; time.sleep(60)',
                                                                         {'interrupted': cancel_after_start})}
        for name, (code, kwargs) in cases.items():
            with self.subTest(name), mock.patch.object(code_run, 'MAX_SECONDS', 2 if name == 'timeout' else 120):
                self.assertEqual(self.run_and_look(code, **kwargs), [[]])


if __name__ == '__main__':
    unittest.main()


FAKE_RUNTIME = '''
import { writeFileSync } from 'node:fs'
const mark = process.env.RESET_MARK
export const SandboxManager = {
  async initialize () {},
  getSentinelRegistry () { return { register: name => name } },
  async wrapWithSandbox (command) { return command },
  annotateStderrWithSandboxFailures (command, stderr) { return stderr },
  // A reset that takes a while, as sandbox-runtime's does (it closes its proxies, then removes its folders).
  async reset () { await new Promise(resolve => setTimeout(resolve, 300)); writeFileSync(mark, 'reset') }
}
'''


@unittest.skipUnless(__import__('shutil').which('node'), 'needs Node.js')
class RunnerShutdownOrder(unittest.TestCase):
    """runner.mjs itself, against a stand-in sandbox-runtime: its reset finishes before the host may stop it."""

    def setUp(self):
        import shutil
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        package = os.path.join(self.dir, 'node_modules', '@anthropic-ai', 'sandbox-runtime')
        os.makedirs(package)
        with open(os.path.join(package, 'package.json'), 'w') as handle:
            handle.write('{"name": "@anthropic-ai/sandbox-runtime", "type": "module", "main": "index.mjs"}')
        with open(os.path.join(package, 'index.mjs'), 'w') as handle:
            handle.write(FAKE_RUNTIME)
        shutil.copyfile(os.path.join(os.path.dirname(code_run.__file__), 'sandbox', 'runner.mjs'),
                        os.path.join(self.dir, 'runner.mjs'))
        with open(os.path.join(self.dir, 'package.json'), 'w') as handle:
            handle.write('{"type": "module"}')
        self.mark = os.path.join(self.dir, 'reset-mark')

    def start(self, command):
        import json
        import subprocess
        process = subprocess.Popen([__import__('shutil').which('node'), 'runner.mjs'], cwd=self.dir, text=True,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   env={'PATH': '/usr/bin:/bin', 'RESET_MARK': self.mark})
        self.addCleanup(lambda: process.poll() is None and process.kill())
        process.stdin.write(json.dumps({'workdir': self.dir, 'argv': ['/bin/sh', '-c', command], 'allowedDomains': [],
                                        'env': {'PATH': '/usr/bin:/bin'}, 'timeoutMs': 60000,
                                        'outputBytes': 1000}) + '\n')
        process.stdin.flush()
        return process

    def test_the_result_comes_after_the_reset(self):
        import json
        process = self.start('echo hi')
        line = json.loads(process.stdout.readline())
        self.assertEqual((line['type'], line['stdout'].strip()), ('result', 'hi'))
        self.assertTrue(os.path.exists(self.mark), 'the host stops the runner on the result; reset must be done')

    def test_sigterm_waits_for_the_reset(self):
        process = self.start('sleep 30')
        time.sleep(1)
        process.terminate()
        self.assertEqual(process.wait(timeout=10), 143)
        self.assertTrue(os.path.exists(self.mark))
