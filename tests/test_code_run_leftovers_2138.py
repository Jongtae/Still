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
        self.old = time.time() - code_run.LEFTOVER_SECONDS - 60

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
                self.folder('srt-ca-AbC123', ['ca.crt', 'ca.key']),
                self.folder('srt-ca-Zz9yY8', ['trust-bundle.crt'])]
        kept = [self.folder(code_run.RUNNER_TMP_PREFIX + 'fresh1', age=time.time()),
                self.folder('srt-ca-Fresh1', ['ca.crt'], age=time.time()),
                self.folder('srt-ca-Other1', ['ca.crt', 'notes.txt']),
                self.folder('srt-ca-toolong1', ['ca.crt']),
                self.folder('srt-mux-abcdef'),
                self.folder('claude-502')]
        os.symlink(gone[1], os.path.join(self.parent, 'srt-ca-Link01'))
        self.assertEqual(code_run.sweep_leftovers(self.parent), len(gone))
        self.assertEqual([os.path.exists(path) for path in gone], [False] * len(gone))
        self.assertEqual([os.path.exists(path) for path in kept], [True] * len(kept))

    def test_a_folder_of_another_user_is_left(self):
        path = self.folder('srt-ca-AbC123', ['ca.crt'])
        with mock.patch.object(code_run.os, 'getuid', return_value=os.getuid() + 1):
            self.assertEqual(code_run.sweep_leftovers(self.parent), 0)
        self.assertTrue(os.path.exists(path))

    def test_superseded_runtimes_go_and_the_current_stays(self):
        root = types.SimpleNamespace(root=self.parent)
        current = code_run._runtime_digest()[:16]
        base = os.path.join(self.parent, 'sandbox-runtime')
        for name in (current, '0123456789abcdef'):
            os.makedirs(os.path.join(base, name, 'node_modules', code_run.RUNTIME_PACKAGE))
            open(os.path.join(base, name, 'node_modules', code_run.RUNTIME_PACKAGE, 'package.json'), 'w').close()
        os.makedirs(os.path.join(base, 'install-staging'))
        self.assertEqual(str(code_run.ensure_runtime(root, '/usr/bin/node')), os.path.join(base, current))
        self.assertEqual(sorted(os.listdir(base)), sorted([current, 'install-staging']))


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
