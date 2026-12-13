"""STEWARD-WORKSPACE-01 (#1833): an entrusted line's workspace and its background code jobs, model-free.

Evidence class: local deterministic.  The sandbox runner is an injected process (as ``test_code_run``); the
real QuickStore, entrusted lines, forget and line run input run unchanged.  The real Seatbelt/bubblewrap
sandbox runs only with AGENTOS_REAL_SANDBOX_TESTS=1 (``RealSandbox`` below).
"""
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from personal_agent import code_run
from personal_agent import entrusted_lines as el
from personal_agent import line_workspace as lw
from personal_agent.code_run import CodeRunError, CodeRunner
from personal_agent.messages import msg
from personal_agent.owner_forget import OwnerForget
from personal_agent.quickstart_store import QuickStore

from test_code_run import FakeProcess

SECRET = '12345678-SECRET-01'


class Process(FakeProcess):
    """A runner that acts as the sandboxed code once it has its configuration, and may run until stopped."""

    def __init__(self, act=None, hang=False, **kwargs):
        super().__init__(silent=hang, **kwargs)
        self.act, self.hang = act, hang

    def write(self, text):
        first = self.config is None
        super().write(text)
        if first and self.act is not None:
            self.act(self.config)

    def _lines(self):
        yield from super()._lines()
        while self.hang and not self.terminated:
            time.sleep(0.01)


class Popen:
    """Hands out the next process for each sandbox session and keeps every one."""

    def __init__(self, *processes):
        self.queue, self.started, self.kwargs = list(processes), [], []

    def __call__(self, *args, **kwargs):
        process = self.queue.pop(0) if self.queue else Process()
        self.started.append(process)
        self.kwargs.append(kwargs)
        return process


def workspace_of(config):
    return config['env']['STILL_WORKSPACE']


class _Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.store = QuickStore(self.root)
        self.lines = el.EntrustedLines(self.store)
        self.line = self.lines.open('work-0', task='Study a public dataset', report_promise='Report weekly')['line_id']
        self.other = self.lines.open('work-0', task='Another study', report_promise='Report monthly')['line_id']
        self.addCleanup(self._stop_jobs)

    def _stop_jobs(self):
        with self.store.db() as db:
            ids = [row['id'] for row in db.execute("SELECT id FROM line_jobs WHERE state='running'")] if lw._has_jobs(db) else []
            for job_id in ids:
                db.execute("UPDATE line_jobs SET cancel_reason='test-ended' WHERE id=?", (job_id,))
        lw.signal_cancelled(self.store, ids)
        time.sleep(0.05)

    def runner(self, popen, line=None, work='work-1'):
        run = CodeRunner(self.store, work, popen=popen, node='/usr/bin/node', install=lambda store, node: store.root)
        patcher = mock.patch.object(CodeRunner, '_line_of_work', return_value=self.line if line is None else line)
        patcher.start()
        self.addCleanup(patcher.stop)
        return run

    def files(self, line=None):
        return Path(os.path.realpath(self.root)) / lw.ROOT / (line or self.line) / lw.FILES

    def wait(self, job_id, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            row = lw.Jobs(self.store).get(job_id)
            if row['state'] != lw.RUNNING:
                return row
            time.sleep(0.02)
        self.fail(f'job {job_id} still running')

    def started(self, process, seconds=5):
        """Wait until the job's runner has its configuration (the job checks its stop before it starts)."""
        deadline = time.monotonic() + seconds
        while process.config is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(process.config)

    def events(self):
        with self.store.db() as db:
            return [(row['status'], json.loads(row['detail'])) for row in
                    db.execute("SELECT status,detail FROM tool_events WHERE tool=? ORDER BY id", (lw.EVENT,))]


class OutsideALine(_Case):
    def test_a_run_outside_a_line_is_unchanged(self):
        # A store without a database (as every earlier code_run test) and a Work of no line both get no workspace.
        bare = types.SimpleNamespace(root=tempfile.mkdtemp(), config=lambda key, default=None: default)
        for store, line in ((bare, None), (self.store, None)):
            process = Process()
            run = CodeRunner(store, 'work-1', popen=lambda *a, **k: process, node='/usr/bin/node',
                             install=lambda store, node: store.root)
            with mock.patch.object(CodeRunner, '_line_of_work', return_value=line):
                result = run.run({'code': 'print(1)'})
            with self.subTest(store=type(store).__name__):
                self.assertNotIn('workspace', result)
                self.assertNotIn('STILL_WORKSPACE', process.config['env'])
                self.assertNotIn('allowWrite', process.config)
                self.assertEqual(process.config['outputBytes'], code_run.OUTPUT_BYTES)
                self.assertEqual(process.config['argv'][-1], 'main.py')
                self.assertNotIn(code_run.LIMIT_LAUNCHER, process.config['argv'])
        self.assertFalse((Path(os.path.realpath(self.root)) / lw.ROOT / self.line).exists())

    def test_a_check_or_replay_runner_has_no_workspace(self):
        for attribute in ('line_workspace', 'persist_states'):
            process = Process()
            run = self.runner(lambda *a, **k: process)
            setattr(run, attribute, False)
            with self.subTest(attribute=attribute):
                self.assertNotIn('workspace', run.run({'code': 'print(1)'}))
                self.assertNotIn('STILL_WORKSPACE', process.config['env'])


class Reach(_Case):
    def test_a_line_run_reaches_only_its_own_workspace(self):
        process = Process(act=lambda config: Path(workspace_of(config), 'kept.csv').write_text('a,b\n1,2\n'))
        result = self.runner(Popen(process)).run({'code': 'print(1)'})
        config, own = process.config, str(self.files())
        self.assertEqual(config['allowWrite'], [own])
        self.assertIn(own, config['allowRead'])
        self.assertEqual(workspace_of(config), own)
        # The common parent, so every other line's workspace, stays read-denied; only this line's is re-allowed.
        self.assertIn(str(self.files().parent.parent), config['denyRead'])
        other = str(self.files(self.other))
        self.assertFalse(any(path.startswith(str(self.files(self.other).parent)) for path in
                             config['allowRead'] + config['allowWrite']), other)
        # The run's process starts under a per-file size limit, then runs the code as before.
        argv = config['argv']
        self.assertEqual(argv[4:6], [code_run.LIMIT_LAUNCHER, str(lw.MAX_BYTES)])
        self.assertEqual(argv[-1], 'main.py')
        self.assertEqual(result['workspace']['line'], self.line)
        self.assertEqual(result['workspace']['entries'], 1)
        self.assertEqual(code_run.evidence(result)['workspace']['bytes'], len('a,b\n1,2\n'))
        # Kept for the next run of the same line.
        second = Process()
        self.runner(Popen(second)).run({'code': 'print(open("x").read())'})
        self.assertEqual(Path(workspace_of(second.config), 'kept.csv').read_text(), 'a,b\n1,2\n')

    def test_code_using_the_workspace_proves_no_condition_check(self):
        # Codex P2 on #1848: a scheduled check runs without a workspace, so such code cannot pass its preflight.
        uses = self.runner(Popen(Process())).run({'code': 'import os; print(os.environ["STILL_WORKSPACE"])'})
        self.assertNotIn('check_proof', uses)
        plain = self.runner(Popen(Process())).run({'code': 'print(1)'})
        self.assertIn('check_proof', plain)

    def test_another_line_run_gets_its_own_workspace(self):
        mine, theirs = Process(), Process()
        self.runner(Popen(mine)).run({'code': 'print(1)'})
        mock.patch.stopall()
        self.runner(Popen(theirs), line=self.other).run({'code': 'print(1)'})
        self.assertNotEqual(workspace_of(mine.config), workspace_of(theirs.config))
        self.assertNotIn(workspace_of(mine.config), theirs.config['allowRead'] + theirs.config['allowWrite'])

    def test_a_forgotten_line_has_no_workspace(self):
        OwnerForget(self.store).forget('local-owner', 'line:' + self.line)
        process = Process()
        self.assertNotIn('workspace', self.runner(Popen(process)).run({'code': 'print(1)'}))
        self.assertNotIn('STILL_WORKSPACE', process.config['env'])

    def test_traversal_names_are_refused(self):
        for bad in ('..', '../x', '/etc', 'a/b', '', 'x' * 65, '.', 'a\0b'):
            with self.subTest(bad=bad):
                with self.assertRaises(CodeRunError) as caught:
                    lw.Workspace(self.store, bad)
                self.assertEqual(caught.exception.code, 'code_run_workspace_unavailable')
                self.assertEqual(lw.remove(self.store, bad), 0)
        self.assertTrue(Path(self.root).exists())

    def test_a_workspace_replaced_by_a_link_is_never_followed(self):
        # Review fix 2 on #1848: the link goes (never what it points at) and a real directory takes its place.
        outside = tempfile.mkdtemp()
        Path(outside, 'owner.txt').write_text('keep')
        base = Path(os.path.realpath(self.root)) / lw.ROOT
        base.mkdir()
        os.symlink(outside, base / self.line)
        workspace = lw.Workspace(self.store, self.line)
        self.assertFalse(os.path.islink(base / self.line))
        self.assertEqual(os.listdir(workspace.files), [])
        self.assertEqual(Path(outside, 'owner.txt').read_text(), 'keep')
        # Removing a link left there removes the link only.
        lw.remove(self.store, self.line)
        os.symlink(outside, base / self.line)
        lw.remove(self.store, self.line)
        self.assertEqual(Path(outside, 'owner.txt').read_text(), 'keep')

    def test_host_walks_and_scans_never_follow_a_link(self):
        outside = Path(tempfile.mkdtemp())
        (outside / 'big.bin').write_bytes(b'x' * 50_000)
        (outside / 'secret.txt').write_text(f'token={SECRET}')
        workspace = lw.Workspace(self.store, self.line).start()
        files = Path(workspace.files)
        os.symlink(outside, files / 'dir-link')
        os.symlink(outside / 'secret.txt', files / 'file-link')
        used, entries, marks = lw.walk(files)
        self.assertEqual((used, entries), (0, 2))
        self.assertEqual({mark[0] for mark in marks.values()}, {'l'})
        summary = workspace.finish([SECRET])
        self.assertNotIn('removed_secret_entries', summary)
        self.assertEqual((outside / 'secret.txt').read_text(), f'token={SECRET}')
        lw.remove(self.store, self.line)
        self.assertTrue((outside / 'big.bin').exists() and (outside / 'secret.txt').exists())


class SizeCap(_Case):
    def setUp(self):
        super().setUp()
        for name, value in (('MAX_BYTES', 1000), ('MAX_ENTRIES', 20), ('POLL_SECONDS', 0)):
            patcher = mock.patch.object(lw, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_run_that_grows_past_the_cap_is_stopped(self):
        process = Process(act=lambda config: Path(workspace_of(config), 'big.bin').write_bytes(b'x' * 5000), hang=True)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen(process)).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')
        self.assertTrue(process.terminated)

    def test_too_many_entries_stop_a_run_too(self):
        def many(config):
            for index in range(30):
                Path(workspace_of(config), f'f{index}').write_text('')
        process = Process(act=many, hang=True)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen(process)).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')

    def test_a_full_workspace_may_shrink_and_never_grow(self):
        self.files().mkdir(parents=True)
        (self.files() / 'big.bin').write_bytes(b'x' * 5000)
        # The per-file limit of a full workspace's run is the floor, not zero.
        workspace = lw.Workspace(self.store, self.line).start()
        self.assertTrue(workspace.full())
        self.assertEqual(workspace.file_limit(), lw.MIN_FILE_LIMIT)
        shrink = Process(act=lambda config: Path(workspace_of(config), 'big.bin').unlink())
        result = self.runner(Popen(shrink)).run({'code': 'print(1)'})
        self.assertEqual(result['workspace']['bytes'], 0)
        (self.files() / 'big.bin').write_bytes(b'x' * 5000)
        grow = Process(act=lambda config: Path(workspace_of(config), 'more.bin').write_bytes(b'x' * 10), hang=True)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen(grow)).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')
        # A background job does not start in a full workspace.
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen()).run({'code': 'print(1)', 'background': True})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')

    def test_a_burst_over_the_cap_never_stays_and_the_budget_never_grows(self):
        # Review fix 5 on #1848: the first size check runs at once, and what a run created or grew past its budget
        # is taken back, so the next run's budget is the cap again (it never ratchets up).
        self.files().mkdir(parents=True)
        (self.files() / 'kept.txt').write_bytes(b'k' * 100)
        (self.files() / 'grows.txt').write_bytes(b'g' * 10)

        def burst(config):
            workspace = Path(workspace_of(config))
            (workspace / 'big.bin').write_bytes(b'x' * 5000)
            (workspace / 'dir').mkdir(exist_ok=True)
            (workspace / 'dir' / 'more.bin').write_bytes(b'x' * 10)
            with open(workspace / 'grows.txt', 'ab') as handle:
                handle.write(b'g' * 10)
        with mock.patch.object(lw, 'POLL_SECONDS', 3600):
            with self.assertRaises(CodeRunError) as caught:
                self.runner(Popen(Process(act=burst, hang=True))).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')
        self.assertEqual(sorted(path.name for path in self.files().iterdir()), ['kept.txt'])
        after = lw.Workspace(self.store, self.line).start()
        self.assertEqual((after.before_bytes, after.budget_bytes), (100, lw.MAX_BYTES))
        # A burst the size check never saw (it ended between checks) is taken back when the run ends.
        (self.files() / 'grows.txt').write_bytes(b'g' * 10)
        with mock.patch.object(lw.Workspace, 'watch', lambda self: None):
            result = self.runner(Popen(Process(act=burst))).run({'code': 'print(1)'})
        self.assertEqual(result['workspace']['removed_over_cap'], 3)
        self.assertNotIn('over_cap', result['workspace'])
        self.assertEqual(sorted(path.name for path in self.files().iterdir()), ['kept.txt'])
        self.assertEqual(lw.Workspace(self.store, self.line).start().budget_bytes, lw.MAX_BYTES)


class Secrets(_Case):
    def secret_run(self, act):
        process = Process(act=act)
        run = self.runner(Popen(process))
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})):
            result = run.run({'code': 'print(1)', 'secrets': 'example-set'})
        return process, result

    def test_a_file_holding_a_secret_value_is_removed_after_the_run(self):
        def act(config):
            workspace = Path(workspace_of(config))
            (workspace / 'prices.csv').write_text('day,close\n1,100\n')
            (workspace / 'leak.txt').write_text('x' * (lw.SCAN_CHUNK - 3) + SECRET)   # across a chunk boundary
            os.symlink(f'/tmp/{SECRET}', workspace / 'named-link')
            (workspace / f'by-name-{SECRET}').write_text('')
            (workspace / 'sub').mkdir()
            (workspace / 'sub' / 'deep.json').write_text(json.dumps({'account': SECRET}))
        process, result = self.secret_run(act)
        left = sorted(str(path.relative_to(self.files())) for path in self.files().rglob('*'))
        self.assertEqual(left, ['prices.csv', 'sub'])
        self.assertEqual(result['workspace']['removed_secret_entries'], 4)
        # Evidence keeps numbers only, never a name.
        self.assertNotIn(SECRET, json.dumps(code_run.evidence(result)))

    def test_unknown_state_values_remove_everything_the_run_changed(self):
        self.files().mkdir(parents=True)
        (self.files() / 'before.txt').write_text('kept')
        process = Process(act=lambda config: Path(workspace_of(config), 'new.txt').write_text('anything'))
        run = self.runner(Popen(process))
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})), \
                mock.patch.object(CodeRunner, '_save_states', lambda self, states: (setattr(self, '_state_unknown', True), ({}, set()))[1]):
            run.run({'code': 'print(1)', 'secrets': 'example-set'})
        self.assertEqual(sorted(path.name for path in self.files().iterdir()), ['before.txt'])

    def test_a_rewritten_file_with_its_old_mtime_restored_is_still_scanned(self):
        # Codex P1 on #1848: code can restore size and mtime, never ctime.
        self.files().mkdir(parents=True)
        original = self.files() / 'old.txt'
        original.write_text('x' * len(SECRET))
        info = original.stat()
        time.sleep(0.01)

        def act(config):
            path = Path(workspace_of(config), 'old.txt')
            path.write_text(SECRET)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        _process, result = self.secret_run(act)
        self.assertFalse(original.exists())
        self.assertEqual(result['workspace']['removed_secret_entries'], 1)

    def test_a_secret_run_and_a_background_job_never_share_the_workspace(self):
        # Codex P1 on #1848: a job could read a value before the run's cleanup and write it back after.
        job = self.runner(Popen(Process(hang=True))).run({'code': 'print(1)', 'background': True})['background_job']
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})):
            with self.assertRaises(CodeRunError) as caught:
                self.runner(Popen()).run({'code': 'print(1)', 'secrets': 'example-set'})
        self.assertEqual(caught.exception.code, 'code_run_background_busy')
        self.assertIn(job['id'], str(caught.exception))
        lw.Jobs(self.store).cancel(self.line, job['id'], reason='owner')
        self.wait(job['id'])
        # And no job starts while a run holding secret values is going.
        with lw.SecretRun(self.store, self.line):
            with self.assertRaises(CodeRunError) as caught:
                self.runner(Popen()).run({'code': 'print(2)', 'background': True})
            self.assertEqual(caught.exception.code, 'code_run_background_busy')
        self.assertFalse(lw.secret_run_active(self.line))

    def test_what_a_job_changed_is_checked_against_stored_values(self):
        process = Process(act=lambda config: Path(workspace_of(config), 'copy.txt').write_text(SECRET))
        with mock.patch('personal_agent.current_context.stored_secret_values', return_value=[SECRET]):
            job = self.runner(Popen(process)).run({'code': 'print(1)', 'background': True})['background_job']
            self.wait(job['id'])
        self.assertFalse((self.files() / 'copy.txt').exists())

    def test_cleanup_runs_when_the_library_checks_or_state_saving_fail(self):
        # Codex P1 on #1848: the cleanup is in a finally, before the secret-run guard is released.
        for failing in ('_keep_libraries', '_save_states'):
            with self.subTest(failing=failing):
                process = Process(act=lambda config: Path(workspace_of(config), 'leak.txt').write_text(SECRET))
                run = self.runner(Popen(process))

                def fail(*args, **kwargs):
                    raise CodeRunError('stopped', 'code_run_interrupted')
                with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})), \
                        mock.patch.object(CodeRunner, failing, fail):
                    with self.assertRaises(CodeRunError):
                        run.run({'code': 'print(1)', 'secrets': 'example-set'})
                self.assertFalse((self.files() / 'leak.txt').exists())
                self.assertFalse(lw.secret_run_active(self.line))

    def test_one_unreadable_name_never_stops_the_cleanup(self):
        # Codex P1 on #1848: a name that is not UTF-8 is encoded as the filesystem has it, and an entry that
        # fails to scan goes instead of aborting the rest.
        self.assertTrue(lw._holds(os.fsencode('bad-\udcff-' + SECRET), [SECRET.encode()]))
        workspace = lw.Workspace(self.store, self.line).start()
        files = Path(workspace.files)
        try:
            with open(os.path.join(os.fsencode(workspace.files), b'bad-\xff'), 'w') as handle:
                handle.write(SECRET)
        except OSError:
            pass   # a filesystem that refuses non-UTF-8 names (APFS); the encoding is checked above
        (files / 'odd.txt').write_text('fine')
        (files / 'leak.txt').write_text(SECRET)
        real = lw._holds

        def flaky(data, values):
            if data == b'odd.txt':
                raise ValueError('cannot read this one')
            return real(data, values)
        with mock.patch.object(lw, '_holds', flaky):
            workspace.finish([SECRET])
        self.assertEqual(sorted(os.listdir(os.fsencode(workspace.files))), [])

    def test_a_directory_made_untraversable_is_opened_and_cleaned(self):
        # Codex P1 on #1848: chmod 0 on a directory does not hide a value from the cleanup or the size watch.
        def act(config):
            workspace = Path(workspace_of(config))
            (workspace / 'hidden').mkdir()
            (workspace / 'hidden' / 'token.txt').write_text(SECRET)
            (workspace / 'hidden' / 'data.csv').write_text('1,2')
            os.chmod(workspace / 'hidden', 0)
            (workspace / 'locked').mkdir()
            (workspace / 'locked' / 'copy.txt').write_text(SECRET)
            os.chmod(workspace / 'locked', 0o500)
            os.chmod(workspace, 0o500)
        _process, result = self.secret_run(act)
        self.assertFalse((self.files() / 'hidden' / 'token.txt').exists())
        self.assertTrue((self.files() / 'hidden' / 'data.csv').exists())
        self.assertFalse((self.files() / 'locked' / 'copy.txt').exists())
        self.assertEqual(result['workspace']['removed_secret_entries'], 2)
        self.assertEqual(lw.walk(self.files())[0], 3)   # the size counts what was hidden

    def test_permission_repair_never_follows_a_link_swapped_in(self):
        # Codex P1 on #1848: the code may swap a locked directory for a link between the check and the change.
        outside = Path(tempfile.mkdtemp()) / 'owner.txt'
        outside.write_text('owner')
        os.chmod(outside, 0o600)
        workspace = lw.Workspace(self.store, self.line)
        files = Path(workspace.files)
        os.symlink(outside, files / 'swapped')
        top = os.open(files, os.O_RDONLY | os.O_DIRECTORY)
        try:
            lw._chmod_dir_nofollow(top, 'swapped')   # changes the link itself (macOS) or refuses it (Linux)
        except OSError:
            pass
        finally:
            os.close(top)
        self.assertEqual(outside.stat().st_mode & 0o777, 0o600)
        # A real locked directory is repaired.
        (files / 'locked').mkdir()
        os.chmod(files / 'locked', 0)
        top = os.open(files, os.O_RDONLY | os.O_DIRECTORY)
        try:
            lw._chmod_dir_nofollow(top, 'locked')
        finally:
            os.close(top)
        self.assertEqual((files / 'locked').stat().st_mode & 0o777, 0o700)

    def test_what_cannot_be_checked_or_removed_takes_the_workspace_out_of_reach(self):
        def act(config):
            Path(workspace_of(config), 'keep.csv').write_text('1')
            Path(workspace_of(config), 'stuck.txt').write_text(SECRET)

        def refuse(parent, name, info):
            raise PermissionError('immutable')
        with mock.patch.object(lw, '_remove_at', refuse):
            _process, result = self.secret_run(act)
        self.assertTrue(result['workspace']['quarantined'])
        self.assertEqual(list(self.files().iterdir()), [])
        # Whatever stays of it is under the line's read-denied directory, never the workspace a run reaches.
        self.assertTrue(all(path.name.startswith('.quarantine-') or path.name in (lw.FILES, lw.ENVS, lw.SEALED)
                            for path in self.files().parent.iterdir()))

    def test_a_run_naming_a_secret_set_writes_only_its_sealed_folder(self):
        # Codex P1 on #1848: no scan finds every encoding of a value (an extended attribute, another encoding), so a
        # run holding in-code values cannot write where a run reaching other hosts reads.
        process = Process()
        run = self.runner(Popen(process))
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_SET_ACCOUNT': SECRET}, {})):
            run.run({'code': 'print(1)', 'secrets': 'example-set'})
        config = process.config
        sealed = str(self.files().parent / lw.SEALED / 'example-set@unbound')
        self.assertEqual(config['allowWrite'], [sealed])
        self.assertIn(str(self.files()), config['allowRead'])          # shared files: read-only
        self.assertEqual(config['env']['STILL_SEALED_DIR'], sealed)
        # A later run without that set, and a background job, never reach the sealed folder.
        plain, job = Process(), Process()
        self.runner(Popen(plain)).run({'code': 'print(1)', 'hosts': 'example.com'})
        self.runner(Popen(job)).run({'code': 'print(1)', 'background': True})
        time.sleep(0.2)
        for other in (plain, job):
            self.assertNotIn(sealed, other.config['allowRead'] + other.config['allowWrite'])
            self.assertIn(str(self.files().parent.parent), other.config['denyRead'])
        # Codex P1 on #1848: a run with only placeholder values still holds the set's saved state token, so it is
        # sealed the same way.
        masked = Process()
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([{'name': 'X', 'value': 'v', 'injectHosts': []}], {}, {})):
            self.runner(Popen(masked)).run({'code': 'print(1)', 'secrets': 'example-set'})
        self.assertEqual(masked.config['allowWrite'], [sealed])

    def test_the_sealed_folder_is_bound_to_the_sets_exact_authority(self):
        from personal_agent import api_requests
        from personal_agent.api_credentials import fingerprint
        from personal_agent.browser_jar import MemoryKey
        from test_code_run_secrets import CODE_SET, VALUES
        self.store.api_slot_key = MemoryKey()

        def save(money):
            api_requests.save_slot(self.store, CODE_SET['name'], CODE_SET['hosts'], dict(VALUES), note=CODE_SET['note'],
                                   money=money, encrypted=True, code={'fields': CODE_SET['fields'], 'reads': CODE_SET['reads']})
            return fingerprint(CODE_SET['name'], api_requests.slots(self.store)[CODE_SET['name']])[:16]
        first = save(False)
        run = CodeRunner(self.store, 'w')
        run.secret_sets([CODE_SET['name']], [])
        self.assertEqual(run._set_bindings, {CODE_SET['name']: first})
        second = save(True)   # re-registered with other authority
        run.secret_sets([CODE_SET['name']], [])
        self.assertEqual(run._set_bindings, {CODE_SET['name']: second})
        self.assertNotEqual(first, second)

    def test_sealed_folders_count_to_the_cap_and_go_with_the_line(self):
        workspace = lw.Workspace(self.store, self.line)
        Path(workspace.sealed({'example-set': 'aaaa'}), 'account.json').write_text('x' * 100)
        self.assertEqual(workspace.start().before_bytes, 100)
        for combination in ({'../escape': 'aaaa'}, {'example-set': '../x'}, {'example-set': ''}, {}):
            with self.assertRaises(CodeRunError):
                workspace.sealed(combination)
        # Codex P1 on #1848: each combination of sets has its own folder, so what a run naming A and B kept never
        # reaches a run naming A and C.
        both = workspace.sealed({'set-a': '1111', 'set-b': '2222'})
        Path(both, 'b-token').write_text('kept')
        other = workspace.sealed({'set-a': '1111', 'set-c': '3333'})
        self.assertNotEqual(both, other)
        self.assertEqual(os.listdir(other), [])
        self.assertEqual(os.listdir(both), ['b-token'])
        # A long combination is named by its digest and still retired when one of its sets is re-registered.
        long_names = {f'{"n" * 60}-{index}': f'{index}' * 16 for index in range(4)}
        hashed = workspace.sealed(long_names)
        self.assertTrue(Path(hashed).name.startswith(lw.HASHED))
        first = next(iter(long_names))
        workspace.sealed({first: 'f' * 16})
        self.assertFalse(Path(hashed).exists())
        self.assertFalse(Path(hashed + lw.SEALED_SETS).exists())
        # A set replaced under the same name (a new binding) erases every folder of its earlier binding.
        renewed = workspace.sealed({'set-a': '9999'})
        self.assertEqual(sorted(os.listdir(Path(renewed).parent)),
                         ['example-set@aaaa', f'{first}@{"f" * 16}', 'set-a@9999'])
        # The size a run and the owner are told counts the sealed folders too.
        told = lw.read_part(self.store, self.line)['workspace']
        self.assertEqual(told['bytes'], lw.Workspace(self.store, self.line).start().before_bytes)
        self.assertGreaterEqual(told['bytes'], 100)
        lw.remove(self.store, self.line)
        self.assertFalse(Path(workspace.sealed_root).exists())

    def test_library_check_sessions_keep_the_workspace_limits(self):
        # Codex P2 on #1848: a proposed library's checks write under the same per-file limit and size watch.
        process = Process()
        run = self.runner(Popen(process))
        run._run_workspace, run._run_python = lw.Workspace(self.store, self.line).start(), '/usr/bin/python3'
        run._run_sandbox = run._run_workspace.sandbox()
        with mock.patch.object(CodeRunner, '_session', wraps=run._session) as session:
            run._check_call('lib_x', 'f', {}, tempfile.mkdtemp(), ('/usr/bin/node', self.root, ['py', '-I'], {}, [], [], {}),
                            '0_0', 10)
        argv, kwargs = session.call_args.args[3], session.call_args.kwargs
        self.assertEqual(argv[4:6], [code_run.LIMIT_LAUNCHER, str(run._run_workspace.file_limit())])
        self.assertIsNotNone(kwargs['watch'])
        self.assertEqual(kwargs['sandbox'], run._run_sandbox)

    def test_a_run_without_secrets_is_not_scanned(self):
        process = Process(act=lambda config: Path(workspace_of(config), 'note.txt').write_text(SECRET))
        self.runner(Popen(process)).run({'code': 'print(1)'})
        self.assertTrue((self.files() / 'note.txt').exists())


class Packages(_Case):
    def install_process(self):
        def act(config):
            [staging] = config['allowWrite']
            Path(staging, 'bin').mkdir()
            Path(staging, 'bin', 'python').write_text('#!')
        return Process(act=act)

    def test_pinned_packages_install_once_per_workspace_and_stay_read_only(self):
        install, first = self.install_process(), Process()
        popen = Popen(install, first)
        self.runner(popen).run({'code': 'import a', 'packages': 'b==2,a==1.0'})
        config = install.config
        [staging] = config['allowWrite']
        self.assertEqual(sorted(config['allowedDomains']), sorted(code_run.PACKAGE_INDEX))
        self.assertIn('--only-binary=:all:', config['argv'][-1])
        self.assertIn(str(self.files().parent.parent), config['denyRead'])
        self.assertNotIn(str(self.files()), config['allowRead'] + config['allowWrite'])
        self.assertEqual(config['masked'], [])
        env = Path(first.config['argv'][6]).parent.parent
        self.assertEqual(env.parent.name, lw.ENVS)
        # Codex P2 on #1848: installed where it stays, so console-script shebangs keep pointing at it.
        self.assertEqual(Path(staging), env)
        self.assertIn(str(env), first.config['allowRead'])
        self.assertNotIn(str(env), first.config['allowWrite'])
        # The same pins in another order: no second install.
        again = Process()
        self.runner(Popen(again)).run({'code': 'import a', 'packages': 'a==1.0,b==2'})
        self.assertEqual(again.config['argv'][6], first.config['argv'][6])
        self.assertEqual(len(popen.started), 2)

    def test_at_most_max_envs_environments_are_kept(self):
        for version in range(lw.MAX_ENVS + 2):
            self.runner(Popen(self.install_process(), Process())).run({'code': 'import a', 'packages': f'a=={version}'})
        envs = [path for path in (self.files().parent / lw.ENVS).iterdir()]
        self.assertEqual(len(envs), lw.MAX_ENVS)
        self.assertEqual(len(lw.Workspace(self.store, self.line).environments()), lw.MAX_ENVS)

    def test_a_failed_install_keeps_nothing(self):
        failed = Process(result={'exit': 1, 'stderr': 'no matching wheel'})
        result = self.runner(Popen(failed)).run({'code': 'import a', 'packages': 'a==1.0'})
        self.assertEqual(result['failed_phase'], 'install')
        self.assertEqual(list((self.files().parent / lw.ENVS).iterdir()), [])


class Background(_Case):
    def start(self, popen, **args):
        return self.runner(popen).run({'code': 'print("long")', 'background': True, **args})

    def test_a_job_has_its_own_budget_no_network_and_no_secrets(self):
        process = Process(requests=[{'method': 'GET', 'host': 'example.com', 'path': '/'}],
                          act=lambda config: Path(workspace_of(config), 'result.json').write_text('{}'),
                          result={'stdout': 'done'})
        result = self.start(Popen(process), timeout_seconds='3600')
        job = result['background_job']
        self.assertEqual((job['network'], job['secrets'], job['timeout_seconds']), ('none', 'none', 3600))
        row = self.wait(job['id'])
        config = process.config
        self.assertEqual(config['allowedDomains'], [])
        self.assertEqual(config['masked'], [])
        self.assertEqual(config['timeoutMs'], 3600 * 1000)
        self.assertEqual(config['outputBytes'], lw.JOB_OUTPUT_BYTES)
        self.assertEqual(config['allowWrite'], [str(self.files())])
        self.assertEqual(set(config['env']) - {'PATH', 'HOME', 'LANG', 'PYTHONIOENCODING', 'PYTHONDONTWRITEBYTECODE'},
                         {'STILL_WORKSPACE'})
        self.assertEqual([decision['allow'] for decision in process.decisions], [False])
        self.assertEqual((row['state'], row['exit_status']), (lw.FINISHED, 0))
        self.assertTrue((self.files() / 'result.json').exists())
        # Evidence: started and finished, with the budget and never the output.
        events = self.events()
        self.assertEqual([status for status, _detail in events], [lw.RUNNING, lw.FINISHED])
        self.assertEqual(events[0][1]['timeout_seconds'], 3600)
        self.assertNotIn('done', json.dumps(events))
        self.assertIn('background_job', code_run.evidence(result))

    def test_what_a_job_cannot_carry_is_refused(self):
        for args in ({'hosts': 'example.com'}, {'secrets': 'example-set'}, {'library': 'x'},
                     {'download_artifact': 'a'}, {'effect': 'mutate'}, {'timeout_seconds': lw.JOB_MAX_SECONDS + 1},
                     {'timeout_seconds': 'soon'}):
            with self.subTest(args=args):
                with self.assertRaises(CodeRunError) as caught:
                    self.start(Popen(), **args)
                self.assertEqual(caught.exception.code, 'code_run_argument_invalid')

    def test_a_job_starts_only_in_a_run_of_an_active_line(self):
        run = CodeRunner(self.store, 'work-1', popen=Popen(), node='/usr/bin/node', install=lambda s, n: s.root)
        with mock.patch.object(CodeRunner, '_line_of_work', return_value=None):
            with self.assertRaises(CodeRunError) as caught:
                run.run({'code': 'print(1)', 'background': 'true'})
        self.assertEqual(caught.exception.code, 'code_run_background_unavailable')
        self.lines.write(self.line, 'work-0', None, 'stopped', lambda brief: {**brief, 'state': el.STATE_STOPPED})
        with self.assertRaises(CodeRunError) as caught:
            self.start(Popen())
        self.assertEqual(caught.exception.code, 'code_run_background_unavailable')

    def test_the_owner_cancels_a_job(self):
        process = Process(hang=True)
        job = self.start(Popen(process))['background_job']
        self.started(process)
        cancelled = lw.Jobs(self.store).cancel(self.line, job['id'], reason='owner', work_id='owner-work')
        self.assertEqual(cancelled['state'], 'cancelling')
        row = self.wait(job['id'])
        self.assertEqual((row['state'], row['reason']), (lw.CANCELLED, 'owner'))
        self.assertTrue(process.terminated)
        self.assertEqual([status for status, _ in self.events()], [lw.RUNNING, 'cancel_requested', lw.CANCELLED])
        # Another line's id finds nothing.
        self.assertIsNone(lw.Jobs(self.store).cancel(self.other, job['id'], reason='owner'))

    def test_the_lines_stop_cancels_its_job(self):
        process = Process(hang=True)
        job = self.start(Popen(process))['background_job']
        self.started(process)
        self.lines.write(self.line, 'work-0', None, 'stopped', lambda brief: {**brief, 'state': el.STATE_STOPPED})
        row = self.wait(job['id'])
        self.assertEqual((row['state'], row['reason']), (lw.CANCELLED, 'line-stopped'))
        self.assertTrue(process.terminated)

    def test_a_cancel_recorded_by_another_process_stops_the_job(self):
        process = Process(hang=True)
        with mock.patch.object(lw, 'STATE_SECONDS', 0):
            job = self.start(Popen(process))['background_job']
            with self.store.db() as db:
                db.execute("UPDATE line_jobs SET cancel_reason='owner' WHERE id=?", (job['id'],))
            row = self.wait(job['id'])
        self.assertEqual((row['state'], row['reason']), (lw.CANCELLED, 'owner'))

    def test_a_job_whose_line_state_changed_elsewhere_stops(self):
        # Safety net: a stop written without the hook (another process) is seen on the next state check.
        process = Process(hang=True)
        with mock.patch.object(lw, 'STATE_SECONDS', 0), mock.patch.object(lw, 'cancel_jobs_in', lambda *a, **k: []):
            job = self.start(Popen(process))['background_job']
            self.lines.write(self.line, 'work-0', None, 'stopped', lambda brief: {**brief, 'state': el.STATE_STOPPED})
            row = self.wait(job['id'])
        self.assertEqual((row['state'], row['reason']), (lw.CANCELLED, 'line-stopped'))

    def test_one_job_per_line_runs_at_a_time(self):
        first = self.start(Popen(Process(hang=True)))['background_job']
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen()).run({'code': 'print("other")', 'background': True})
        self.assertEqual(caught.exception.code, 'code_run_background_busy')
        self.assertIn(first['id'], str(caught.exception))

    def test_a_restart_marks_a_running_job_interrupted_and_never_starts_it_again(self):
        process = Process(hang=True)
        popen = Popen(process)
        job = self.start(popen)['background_job']
        self.started(process)
        # The Still process that ran it is gone (review fix 8 on #1848: a live one keeps its job, see Lease below).
        with mock.patch.object(lw, 'PROCESS', 'a-later-still-process'), mock.patch.object(lw, '_alive', lambda pid: False):
            # The same Work, retried after the restart with the same arguments, gets the same job back.
            again = self.start(popen)['background_job']
            self.assertEqual((again['id'], again['state']), (job['id'], lw.INTERRUPTED))
            self.assertEqual(len(popen.started), 1)
            self.assertIn((lw.INTERRUPTED, 'still-restarted'),
                          [(status, detail.get('reason')) for status, detail in self.events()])
        # The cut-off thread ending later does not overwrite the interrupted record.
        lw.job_event(job['id']).set()
        time.sleep(0.3)
        self.assertEqual(lw.Jobs(self.store).get(job['id'])['state'], lw.INTERRUPTED)

    def test_the_next_run_is_told_once_how_a_job_ended(self):
        job = self.start(Popen(Process(result={'stdout': 'mean=4.2'})))['background_job']
        self.wait(job['id'])
        text = lw.run_text(self.store, self.line, 'run-1')
        self.assertIn(job['id'], text)
        self.assertIn('mean=4.2', text)
        # The same run's input built again still has it; the next run does not.
        self.assertIn('mean=4.2', lw.run_text(self.store, self.line, 'run-1'))
        self.assertNotIn('mean=4.2', lw.run_text(self.store, self.line, 'run-2'))
        self.assertEqual(lw.read_part(self.store, self.line)['workspace']['jobs'][0]['state'], lw.FINISHED)

    def test_a_job_with_pinned_packages_uses_the_workspace_environment(self):
        def install(config):
            [staging] = config['allowWrite']
            Path(staging, 'bin').mkdir()
        job_process = Process()
        popen = Popen(Process(act=install), job_process)
        job = self.start(popen, packages='a==1.0')['background_job']
        self.wait(job['id'])
        python = job_process.config['argv'][6]
        self.assertTrue(python.endswith('/bin/python') and f'/{lw.ENVS}/' in python)
        self.assertEqual(job_process.config['allowedDomains'], [])


class ForgetAndDelete(_Case):
    def test_forget_cancels_jobs_keeps_files_for_undo_and_delete_erases_them(self):
        process = Process(hang=True, act=lambda config: Path(workspace_of(config), 'data.csv').write_text('1'))
        job = self.runner(Popen(process)).run({'code': 'print(1)', 'background': True})['background_job']
        self.started(process)
        forget = OwnerForget(self.store)
        receipt = forget.forget('local-owner', 'line:' + self.line)
        row = self.wait(job['id'])
        self.assertEqual((row['state'], row['reason']), (lw.CANCELLED, 'line-forgotten'))
        self.assertTrue((self.files() / 'data.csv').exists())
        forget.undo('local-owner', receipt['receipt'])
        self.assertTrue((self.files() / 'data.csv').exists())
        deleted = forget.forget('local-owner', 'line:' + self.line, delete=True)
        self.assertFalse(self.files().parent.exists())
        self.assertGreaterEqual(deleted['counts']['workspace_entries'], 3)
        self.assertNotIn('workspace_entries_left', deleted['counts'])
        # Another line's workspace is untouched.
        lw.Workspace(self.store, self.other)
        self.assertTrue(self.files(self.other).exists())


class Erase(_Case):
    def test_deleting_a_line_waits_for_its_job_and_the_job_never_recreates_it(self):
        # Codex P1 on #1848: a job registered but not yet started when its line is deleted launches nothing.
        gate, popen = threading.Event(), Popen(Process(hang=True))
        real = CodeRunner._job_thread

        def delayed(runner, *args):
            gate.wait(5)
            return real(runner, *args)
        with mock.patch.object(CodeRunner, '_job_thread', delayed):
            job = self.runner(popen).run({'code': 'print(1)', 'background': True})['background_job']
            done = []
            deleter = threading.Thread(target=lambda: done.append(
                OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)))
            deleter.start()
            time.sleep(0.2)
            gate.set()
            deleter.join(10)
        self.assertEqual(popen.started, [])                     # nothing was launched
        self.assertFalse(self.files().parent.exists())          # and nothing was recreated
        self.assertNotIn('workspace_entries_left', done[0]['counts'])
        self.assertEqual(self.wait(job['id'])['state'], lw.CANCELLED)

    def test_a_run_stopped_before_its_sandbox_starts_is_never_handed_over(self):
        process = Process()
        run = CodeRunner(self.store, 'w', popen=lambda *a, **k: process, node='/usr/bin/node',
                         install=lambda s, n: s.root, interrupted=lambda: True)
        with mock.patch.object(CodeRunner, '_line_of_work', return_value=None):
            with self.assertRaises(CodeRunError) as caught:
                run.run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_interrupted')
        self.assertIsNone(process.config)

    def test_read_only_and_untraversable_directories_are_erased_and_verified(self):
        # Codex P1 on #1848: a directory the code made read-only (0500) or untraversable (0) is still erased.
        workspace = lw.Workspace(self.store, self.line)
        files = Path(workspace.files)
        (files / 'ro').mkdir()
        (files / 'ro' / 'owner.csv').write_text('data')
        (files / 'ro' / 'deep').mkdir()
        (files / 'ro' / 'deep' / 'more.csv').write_text('data')
        os.chmod(files / 'ro' / 'deep', 0)
        os.chmod(files / 'ro', 0o500)
        self.assertGreaterEqual(lw.remove(self.store, self.line), 5)
        self.assertFalse(files.parent.exists())

    def test_what_cannot_be_erased_is_reported_not_counted(self):
        workspace = lw.Workspace(self.store, self.line)
        Path(workspace.files, 'kept.csv').write_text('data')
        with mock.patch.object(lw, '_remove_tree_at', side_effect=PermissionError('immutable')):
            with self.assertRaises(lw.WorkspaceNotErased) as caught:
                lw.remove(self.store, self.line)
            self.assertGreater(caught.exception.left, 0)
            receipt = OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
        self.assertGreater(receipt['counts']['workspace_entries_left'], 0)


class Pinned(_Case):
    """Review fix 1 on #1848: a granted directory cannot be swapped for a link, inside the sandbox or before it."""

    def test_writable_directories_are_pinned_and_checked_again_by_the_runner(self):
        process = Process()
        self.runner(Popen(process)).run({'code': 'print(1)'})
        files, base = str(self.files()), str(self.files().parent)
        pinned = {path: (dev, ino) for path, dev, ino in process.config['pinned']}
        self.assertEqual(set(pinned), {base, files})
        info = os.lstat(files)
        self.assertEqual(pinned[files], (str(info.st_dev), str(info.st_ino)))
        if sys.platform == 'darwin':
            # The pin's literal-ancestor protection is what keeps ``files`` itself from being removed or renamed.
            self.assertIn(os.path.join(files, lw.PIN), process.config['denyWrite'])

    def test_a_directory_swapped_before_the_start_is_refused(self):
        outside = tempfile.mkdtemp()
        real = lw.Workspace.sandbox
        for swap in ('link', 'other-directory'):
            with self.subTest(swap=swap):
                def swapped(workspace, *args, **kwargs):
                    result = real(workspace, *args, **kwargs)
                    os.rmdir(workspace.files)
                    if swap == 'link':
                        os.symlink(outside, workspace.files)
                    else:
                        os.mkdir(workspace.files)
                    return result
                process = Process()
                with mock.patch.object(lw.Workspace, 'sandbox', swapped):
                    with self.assertRaises(CodeRunError) as caught:
                        self.runner(Popen(process)).run({'code': 'print(1)'})
                self.assertEqual(caught.exception.code, 'code_run_workspace_unavailable')
                self.assertIsNone(process.config)          # nothing was handed to the runner
                self.assertEqual(os.listdir(outside), [])
                if os.path.islink(self.files()):
                    os.unlink(self.files())

    def test_an_entry_at_the_pin_is_cleared_before_a_run(self):
        workspace = lw.Workspace(self.store, self.line)
        outside = tempfile.mkdtemp()
        Path(outside, 'owner.txt').write_text('keep')
        os.symlink(outside, Path(workspace.files, lw.PIN))
        self.runner(Popen(Process())).run({'code': 'print(1)'})
        self.assertFalse(os.path.lexists(Path(workspace.files, lw.PIN)))
        self.assertEqual(Path(outside, 'owner.txt').read_text(), 'keep')

    def test_a_path_whose_real_path_differs_is_never_granted(self):
        workspace = lw.Workspace(self.store, self.line)
        alias = Path(tempfile.mkdtemp()) / 'alias'
        os.symlink(workspace.files, alias)
        with self.assertRaises(CodeRunError):
            lw.identity(str(alias))
        with self.assertRaises(CodeRunError):
            lw.verify_identities([[str(alias), *lw.identity(workspace.files)]])


class Repair(_Case):
    """Review fix 2 on #1848: a broken Still-owned folder never makes every run of the line fail."""

    def test_a_broken_files_or_sealed_folder_is_replaced_and_told_once(self):
        workspace = lw.Workspace(self.store, self.line)
        outside = tempfile.mkdtemp()
        Path(outside, 'owner.txt').write_text('keep')
        folder = workspace.sealed({'example-set': 'aaaa'})
        os.rmdir(workspace.files)
        os.symlink('/nonexistent/still-dangling', workspace.files)
        os.rmdir(folder)
        os.symlink(outside, folder)
        process = Process(act=lambda config: Path(workspace_of(config), 'new.txt').write_text('ok'))
        result = self.runner(Popen(process)).run({'code': 'print(1)'})
        self.assertEqual(result['exit_status'], 0)
        self.assertFalse(os.path.islink(workspace.files))
        self.assertTrue(Path(workspace.files, 'new.txt').exists())
        again = lw.Workspace(self.store, self.line).sealed({'example-set': 'aaaa'})
        self.assertFalse(os.path.islink(again))
        self.assertEqual(os.listdir(again), [])
        self.assertEqual(os.listdir(outside), ['owner.txt'])           # the link went, never its target
        told = msg('lines.workspace_repaired', 'ko', folders=f'{lw.FILES}, {lw.SEALED}/example-set@aaaa')
        self.assertIn(told, lw.run_text(self.store, self.line, 'run-1'))
        self.assertNotIn(told.split('{')[0][:12], lw.run_text(self.store, self.line, 'run-2'))

    def test_a_file_in_place_of_a_folder_is_set_aside_too(self):
        base = Path(os.path.realpath(self.root)) / lw.ROOT / self.line
        base.mkdir(parents=True)
        (base / lw.FILES).write_text('not a folder')
        workspace = lw.Workspace(self.store, self.line)
        self.assertTrue(os.path.isdir(workspace.files))
        self.assertEqual([name for name in os.listdir(base) if name.startswith('.quarantine')], [])


class ProcessTree(_Case):
    """Review fix 3 on #1848: a job is quiet only once every process of its sandbox is gone."""

    def test_a_job_whose_sandbox_left_a_process_is_never_quiet(self):
        def prepare(workdir):
            Path(workdir, 'marker').write_text('')
            return os.path.join(workdir, 'marker')
        process = Process()
        with mock.patch.object(code_run.sandbox_reap, 'prepare', prepare), \
                mock.patch.object(code_run.sandbox_reap, 'reap', return_value=1):
            job = self.runner(Popen(process)).run({'code': 'print(1)', 'background': True})['background_job']
            self.wait(job['id'])
            time.sleep(0.2)
        self.addCleanup(lw._quiet.pop, job['id'], None)
        self.assertIn(process.config['workdir'] + '/marker', process.config['denyRead'])
        self.assertFalse(lw.wait_quiet(self.line, 0.1))
        with self.assertRaises(lw.WorkspaceNotErased):
            lw.remove(self.store, self.line, wait=0.1)
        self.assertTrue(self.files().exists())

    def test_a_job_whose_tree_is_gone_is_quiet(self):
        with mock.patch.object(code_run.sandbox_reap, 'reap', return_value=0):
            job = self.runner(Popen(Process())).run({'code': 'print(1)', 'background': True})['background_job']
            self.wait(job['id'])
            time.sleep(0.2)
        self.assertTrue(lw.wait_quiet(self.line, 0.1))


class SharedTemporaryFolder(_Case):
    """Review fix 4 on #1848: no run reads what another left in sandbox-runtime's shared /tmp/claude."""

    def test_every_run_has_its_own_temporary_folder(self):
        popen = Popen(Process(), Process())
        self.runner(popen).run({'code': 'print(1)'})
        run = CodeRunner(self.store, 'w', popen=popen, node='/usr/bin/node', install=lambda s, n: s.root)
        with mock.patch.object(CodeRunner, '_line_of_work', return_value=None):
            run.run({'code': 'print(2)'})
        for process, kwargs in zip(popen.started, popen.kwargs):
            config = process.config
            self.assertEqual(kwargs['env']['CLAUDE_CODE_TMPDIR'], config['workdir'])
            for path in code_run.SHARED_TMP:
                self.assertIn(path, config['denyRead'])
                if sys.platform == 'darwin':
                    self.assertIn(path, config['denyWrite'])


class DeleteAfterCommit(_Case):
    """Review fix 6 on #1848: a line's files are erased only after its deletion committed."""

    def test_a_delete_that_rolls_back_erases_nothing(self):
        workspace = lw.Workspace(self.store, self.line)
        Path(workspace.files, 'data.csv').write_text('1')
        forget = OwnerForget(self.store)
        with self.assertRaises(RuntimeError):
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                forget.forget_in(db, 'local-owner', 'line:' + self.line, operation='delete')
                raise RuntimeError('rolled back')
        self.assertTrue(Path(workspace.files, 'data.csv').exists())
        self.assertIsNotNone(self.lines.current(self.line))

    def test_files_are_erased_outside_the_deletes_transaction(self):
        import sqlite3
        lw.Workspace(self.store, self.line)
        free = []
        real = lw.remove

        def remove(store, line_id, wait=60):
            # Another writer gets the store at once: the deletion's transaction has committed.
            probe = sqlite3.connect(self.store.path, timeout=0.2)
            try:
                probe.execute('BEGIN IMMEDIATE')
                probe.rollback()
                free.append(True)
            finally:
                probe.close()
            return real(store, line_id, wait)
        with mock.patch.object(lw, 'remove', remove):
            receipt = OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
        self.assertEqual(free, [True])
        self.assertFalse(self.files().parent.exists())
        self.assertNotIn('workspace_erase_pending', receipt['counts'])

    def test_a_line_whose_files_wait_to_be_erased_is_never_undoable(self):
        from personal_agent.owner_forget import WORKSPACE_PENDING, ForgetError
        lw.Workspace(self.store, self.line)
        forget = OwnerForget(self.store)
        with mock.patch.object(lw, 'remove', side_effect=lw.WorkspaceNotErased(0, 2)):
            receipt = forget.forget('local-owner', 'line:' + self.line, delete=True)
        self.assertEqual(receipt['state'], 'deleted')
        self.assertEqual(receipt['counts'][WORKSPACE_PENDING], 1)
        self.assertEqual(receipt['counts']['workspace_entries_left'], 2)
        with self.assertRaises(ForgetError):
            forget.undo('local-owner', receipt['receipt'])
        self.assertNotIn(receipt['receipt'], [entry['receipt'] for entry in forget.undoable('local-owner')])
        # The startup recovery (and the periodic sweep) finishes the erase.
        self.assertEqual(lw.recover(self.store)['erased'], 1)
        self.assertFalse(self.files().parent.exists())
        self.assertEqual(lw.recover(self.store)['erased'], 0)


class CancelAfterCommit(_Case):
    """Review fix 7 on #1848: a stop is signalled to a job only once committed; a rolled-back stop kills nothing."""

    def test_a_stop_that_rolls_back_never_kills_the_job(self):
        process = Process(hang=True)
        with mock.patch.object(lw, 'STATE_SECONDS', 0):
            job = self.runner(Popen(process)).run({'code': 'print(1)', 'background': True})['background_job']
            self.started(process)
            forget = OwnerForget(self.store)
            for stop in ('line-stop', 'forget'):
                with self.subTest(stop=stop):
                    with self.assertRaises(RuntimeError):
                        with self.store.db() as db:
                            db.execute('BEGIN IMMEDIATE')
                            if stop == 'line-stop':
                                self.lines.write(self.line, 'work-0', None, 'stopped',
                                                 lambda brief: {**brief, 'state': el.STATE_STOPPED}, db=db)
                            else:
                                forget.forget_in(db, 'local-owner', 'line:' + self.line)
                            self.assertFalse(lw.job_event(job['id']).is_set())
                            raise RuntimeError('rolled back')
            # Even a stray wake-up is only a hint: the job reads the committed row and runs on.
            lw.job_event(job['id']).set()
            time.sleep(0.4)
            self.assertEqual(lw.Jobs(self.store).get(job['id'])['state'], lw.RUNNING)
            self.assertFalse(process.terminated)
            # A committed stop is signalled after the commit and ends it.
            self.lines.write(self.line, 'work-0', None, 'stopped', lambda brief: {**brief, 'state': el.STATE_STOPPED})
            row = self.wait(job['id'])
        self.assertEqual((row['state'], row['reason']), (lw.CANCELLED, 'line-stopped'))


class Lease(_Case):
    """Review fix 8 on #1848: a job of a live Still process is never marked interrupted by another one."""

    def insert(self, job_id, heartbeat, pid):
        lw.ensure_schema(self.store)
        with self.store.db() as db:
            db.execute("INSERT INTO line_jobs(id,line_id,work_id,start_key,state,code_digest,packages,timeout_seconds,"
                       "output_bytes,process,created,heartbeat,pid) VALUES (?,?,?,?,'running','d','[]',60,1024,"
                       "'another-still',?,?,?)", (job_id, self.line, 'w', 'key-' + job_id, heartbeat, heartbeat, pid))

    def test_only_a_gone_or_silent_process_loses_its_jobs(self):
        now = time.time()
        gone = 2 ** 22 + 12345
        while lw._alive(gone):
            gone += 1
        self.insert('live', now, os.getpid())
        self.insert('silent', now - lw.LEASE_SECONDS - 5, os.getpid())
        self.insert('gone', now, gone)
        self.assertEqual(lw.Jobs(self.store).reconcile(), 2)
        states = {job_id: lw.Jobs(self.store).get(job_id)['state'] for job_id in ('live', 'silent', 'gone')}
        self.assertEqual(states, {'live': lw.RUNNING, 'silent': lw.INTERRUPTED, 'gone': lw.INTERRUPTED})
        # Recovery at service start does the same.
        self.assertEqual(lw.recover(self.store)['interrupted'], 0)

    def test_a_running_job_keeps_its_heartbeat(self):
        process = Process(hang=True)
        with mock.patch.object(lw, 'STATE_SECONDS', 0), mock.patch.object(lw, 'HEARTBEAT_SECONDS', 0):
            job = self.runner(Popen(process)).run({'code': 'print(1)', 'background': True})['background_job']
            self.started(process)
            first = lw.Jobs(self.store).get(job['id'])
            time.sleep(1.2)
            later = lw.Jobs(self.store).get(job['id'])
        self.assertEqual(first['pid'], os.getpid())
        self.assertGreater(later['heartbeat'], first['heartbeat'])

    def test_an_older_table_gains_the_lease_columns(self):
        import sqlite3
        path = Path(tempfile.mkdtemp()) / 'old.db'
        with sqlite3.connect(path) as db:
            db.execute('CREATE TABLE line_jobs(id TEXT PRIMARY KEY, line_id TEXT NOT NULL, work_id TEXT NOT NULL, '
                       'start_key TEXT NOT NULL UNIQUE, state TEXT NOT NULL, code_digest TEXT NOT NULL, packages TEXT NOT NULL, '
                       'timeout_seconds INTEGER NOT NULL, output_bytes INTEGER NOT NULL, process TEXT NOT NULL, '
                       'created REAL NOT NULL, finished REAL, exit_status INTEGER, timed_out INTEGER, stdout TEXT, '
                       'stderr TEXT, reason TEXT, cancel_reason TEXT, told TEXT)')
        store = types.SimpleNamespace(path=str(path), db=lambda: sqlite3.connect(path))
        lw.ensure_schema(store)
        with sqlite3.connect(path) as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(line_jobs)')}
        self.assertTrue({'heartbeat', 'pid'} <= columns)


class ExtendedAttributes(_Case):
    """Review fix 9 on #1848: extended attributes (a resource fork is one) count to the cap."""

    def setxattr(self, path, size):
        try:
            os.setxattr(path, 'user.still-test', b'y' * size, follow_symlinks=False)
        except (OSError, AttributeError) as exc:
            self.skipTest(f'no extended attributes here: {exc}')

    def test_they_count_and_an_overshoot_through_them_is_taken_back(self):
        workspace = lw.Workspace(self.store, self.line)
        small = Path(workspace.files, 'small.txt')
        small.write_text('x')
        (Path(workspace.files) / 'dir').mkdir()
        (Path(workspace.files) / 'dir' / 'kept.txt').write_text('k')
        self.setxattr(small, 3000)
        used, _entries, marks = lw.walk(workspace.files)
        self.assertGreaterEqual(used, 3001)
        self.assertGreaterEqual(marks['small.txt'][5], 3000)
        with mock.patch.object(lw, 'MAX_BYTES', 5000):
            workspace = lw.Workspace(self.store, self.line).start()
            self.setxattr(small, 4000)                                        # grew through its attribute
            self.setxattr(Path(workspace.files) / 'dir', 4000)                # a directory that was there
            summary = workspace.finish()
        self.assertFalse(small.exists())
        self.assertTrue((Path(workspace.files) / 'dir' / 'kept.txt').exists())
        self.assertEqual(os.listxattr(Path(workspace.files) / 'dir'), [])
        self.assertEqual(summary['removed_over_cap'], 2)
        self.assertNotIn('over_cap', summary)


class SealedNames(_Case):
    """Review fix 10 on #1848: a set named like the digest prefix keeps its own folder."""

    def test_a_set_named_h_is_never_read_as_a_digest_name(self):
        workspace = lw.Workspace(self.store, self.line)
        folder = workspace.sealed({'h': '1234abcd1234abcd'})
        Path(folder, 'token').write_text('kept')
        workspace.sealed({'other': 'ffff'})
        self.assertEqual(Path(folder, 'token').read_text(), 'kept')
        self.assertEqual(lw.Workspace._sealed_combination(Path(workspace.sealed_root), Path(folder).name),
                         {'h': '1234abcd1234abcd'})

    def test_a_digest_folder_of_an_earlier_build_is_renamed_and_kept(self):
        workspace = lw.Workspace(self.store, self.line)
        long_names = {f'{"n" * 60}-{index}': f'{index}' * 16 for index in range(4)}
        name = '+'.join(f'{key}@{long_names[key]}' for key in sorted(long_names))
        digest = __import__('hashlib').sha256(name.encode()).hexdigest()
        root = Path(workspace.sealed_root)
        (root / ('h@' + digest)).mkdir()
        (root / ('h@' + digest) / 'state.json').write_text('kept')
        (root / ('h@' + digest + lw.SEALED_SETS)).write_text(json.dumps(long_names))
        folder = workspace.sealed(long_names)
        self.assertEqual(Path(folder).name, lw.HASHED + digest)
        self.assertEqual(Path(folder, 'state.json').read_text(), 'kept')
        self.assertFalse(os.path.lexists(root / ('h@' + digest)))


@unittest.skipUnless(os.environ.get('AGENTOS_REAL_SANDBOX_TESTS') == '1', 'starts a real sandbox and proxy')
class RealSandbox(_Case):
    """C6 local operating observation: the real sandbox-runtime enforces the workspace boundary."""

    def real_runner(self, line=None):
        run = CodeRunner(self.store, 'work-1')
        patcher = mock.patch.object(CodeRunner, '_line_of_work', return_value=line or self.line)
        patcher.start()
        self.addCleanup(patcher.stop)
        return run

    def test_only_the_own_workspace_is_reachable(self):
        other = lw.Workspace(self.store, self.other)
        Path(other.files, 'theirs.txt').write_text('theirs')
        code = ('import os\n'
                'ws = os.environ["STILL_WORKSPACE"]\n'
                'open(os.path.join(ws, "mine.txt"), "w").write("mine"); print("own ok")\n'
                f'targets = [os.path.join(ws, "..", "..", {self.other!r}, "files", "theirs.txt"), {str(Path(other.files, "theirs.txt"))!r},\n'
                f'           os.path.join(ws, "..", "escape.txt"), {str(Path(other.files, "planted.txt"))!r}]\n'
                'os.symlink(targets[1], os.path.join(ws, "link"))\n'
                'for path in [*targets, os.path.join(ws, "link")]:\n'
                '    for mode in ("r", "a"):\n'
                '        try:\n'
                '            open(path, mode).close(); print("REACHED", mode, path)\n'
                '        except OSError as exc: print("denied", mode, type(exc).__name__)\n')
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text, **k: text):
            result = self.real_runner().run({'code': code})
        self.assertIn('own ok', result['stdout'], result)
        self.assertNotIn('REACHED', result['stdout'], result['stdout'])
        # Every attempt ran: five paths (the link too), each read and appended.
        self.assertEqual(result['stdout'].count('denied'), 10, result['stdout'])
        self.assertEqual(Path(self.files(), 'mine.txt').read_text(), 'mine')
        self.assertFalse(Path(other.files, 'planted.txt').exists())
        self.assertEqual(Path(other.files, 'theirs.txt').read_text(), 'theirs')

    def test_a_file_larger_than_the_limit_cannot_be_written(self):
        with mock.patch.object(lw, 'MAX_BYTES', 2 * lw.MIN_FILE_LIMIT):
            code = ('import os\n'
                    'try:\n'
                    '    open(os.path.join(os.environ["STILL_WORKSPACE"], "big"), "wb").write(b"x" * (3 * 1024 * 1024)); print("WROTE")\n'
                    'except OSError as exc: print("refused", exc.errno)\n')
            with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text, **k: text):
                result = self.real_runner().run({'code': code})
        self.assertIn('refused', result['stdout'], result)

    def test_pinned_packages_install_once_into_the_workspace(self):
        code = 'import six, os; print("six", six.__version__); print(os.access(six.__file__, os.W_OK))'
        with mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text, **k: text):
            first = self.real_runner().run({'code': code, 'packages': 'six==1.17.0'})
            second = self.real_runner().run({'code': code, 'packages': 'six==1.17.0'})
        self.assertIn('six 1.17.0', first['stdout'], first)
        self.assertIn('six 1.17.0\nFalse', second['stdout'], second)   # the environment is read-only to the run
        self.assertTrue(any(row['phase'] == 'install' for row in first['requests']))
        self.assertFalse(any(row['phase'] == 'install' for row in second['requests']))

    def quiet_output(self):
        return mock.patch('personal_agent.current_context.redact_known_secrets', lambda store, text, **k: text)

    def test_the_workspace_folder_cannot_be_removed_or_swapped_from_inside(self):
        # Review fix 1 on #1848: only the folder's contents may change; the folder itself stays the one Still made.
        outside = tempfile.mkdtemp()
        Path(outside, 'owner.txt').write_text('keep')
        before = os.lstat(lw.Workspace(self.store, self.line).files)
        code = ('import os, shutil\n'
                'ws = os.environ["STILL_WORKSPACE"]\n'
                'open(os.path.join(ws, "inside.txt"), "w").write("ok")\n'
                'os.mkdir(os.path.join(ws, "sub")); os.rmdir(os.path.join(ws, "sub")); print("contents ok")\n'
                'os.chdir("/")\n'
                f'out = {outside!r}\n'
                'for name, act in [("rmdir", lambda: os.rmdir(ws)), ("rename", lambda: os.rename(ws, ws + "-moved")),\n'
                '                  ("rmtree", lambda: shutil.rmtree(ws)), ("symlink", lambda: os.symlink(out, ws)),\n'
                '                  ("pin", lambda: os.symlink(out, os.path.join(ws, ".still-pin")))]:\n'
                '    try:\n'
                '        act(); print("DONE", name)\n'
                '    except OSError as exc: print("refused", name)\n')
        with self.quiet_output():
            result = self.real_runner().run({'code': code})
        self.assertIn('contents ok', result['stdout'], result)
        self.assertNotIn('DONE', result['stdout'], result['stdout'])
        self.assertEqual(result['stdout'].count('refused'), 5, result['stdout'])
        after = os.lstat(self.files())
        self.assertEqual((after.st_dev, after.st_ino), (before.st_dev, before.st_ino))
        self.assertEqual(os.listdir(outside), ['owner.txt'])
        # The next run starts as usual.
        with self.quiet_output():
            again = self.real_runner().run({'code': 'import os; print(sorted(os.listdir(os.environ["STILL_WORKSPACE"])))'})
        self.assertIn('[]', again['stdout'], again)            # rmtree took the contents, never the folder

    def test_a_folder_changed_after_the_hosts_check_is_refused_by_the_runner(self):
        # Review fix 1(b) on #1848: the runner checks device and inode again after sandbox-runtime resolved the paths.
        real = lw.Workspace.sandbox

        def wrong(workspace, *args, **kwargs):
            granted = real(workspace, *args, **kwargs)
            granted['pinned'] = [[path, dev, ino + 1 if path == workspace.files else ino]
                                 for path, dev, ino in granted['pinned']]
            return granted
        code = 'import os; open(os.path.join(os.environ["STILL_WORKSPACE"], "ran.txt"), "w").write("ran")'
        with mock.patch.object(lw.Workspace, 'sandbox', wrong), mock.patch.object(lw, 'verify_identities', lambda pinned: None):
            with self.assertRaises(CodeRunError) as caught:
                self.real_runner().run({'code': code})
        self.assertEqual(caught.exception.code, 'code_run_failed')
        self.assertFalse((self.files() / 'ran.txt').exists())

    def watch_beat(self, beat, seconds=60):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            try:
                return int(beat.read_text())
            except (OSError, ValueError):
                time.sleep(0.1)
        self.fail('the forked process never wrote')

    def assert_gone(self, beat, pid):
        def stray():
            # Only if the test failed: the beat still moves, so the pid is certainly the escaped process.
            try:
                first = beat.stat().st_mtime_ns
                time.sleep(0.3)
                if beat.stat().st_mtime_ns != first:
                    os.kill(pid, 9)
            except OSError:
                pass
        self.addCleanup(stray)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        first = beat.stat().st_mtime_ns
        time.sleep(0.5)
        self.assertEqual(beat.stat().st_mtime_ns, first)

    ESCAPE = ('import os, time\n'
              'ws = os.environ["STILL_WORKSPACE"]\n'
              'if os.fork() == 0:\n'
              '    os.setsid()\n'
              '    if os.fork() == 0:\n'
              '        while True:\n'
              '            open(os.path.join(ws, "beat"), "w").write(str(os.getpid()))\n'
              '            time.sleep(0.1)\n'
              '    os._exit(0)\n')

    def test_a_job_that_forks_and_leaves_its_session_is_gone_after_cancel(self):
        # Review fix 3 on #1848: fork + setsid left the process group the runner kills.
        code = self.ESCAPE + 'time.sleep(600)\n'
        job = self.real_runner().run({'code': code, 'background': True, 'timeout_seconds': 600})['background_job']
        beat = self.files() / 'beat'
        pid = self.watch_beat(beat)
        lw.Jobs(self.store).cancel(self.line, job['id'], reason='owner')
        row = self.wait(job['id'], seconds=60)
        self.assertEqual((row['state'], row['reason']), (lw.CANCELLED, 'owner'))
        self.assertTrue(lw.wait_quiet(self.line, 30))
        self.assert_gone(beat, pid)

    def test_a_run_that_leaves_a_process_behind_ends_it(self):
        code = self.ESCAPE + 'time.sleep(1); print("main done")\n'
        with self.quiet_output():
            result = self.real_runner().run({'code': code, 'timeout_seconds': 60})
        self.assertIn('main done', result['stdout'], result)
        self.assert_gone(self.files() / 'beat', int((self.files() / 'beat').read_text()))

    def test_runs_share_no_temporary_folder(self):
        # Review fix 4 on #1848: sandbox-runtime's /tmp/claude is neither the runs' TMPDIR nor readable by them.
        shared = Path('/private/tmp/claude')
        made = not os.path.lexists(shared)
        planted = shared / f'still-test-{os.getpid()}-{time.monotonic_ns()}'
        planted.mkdir(parents=True)
        (planted / 'left.txt').write_text('left by another run')

        stray = shared / f'{planted.name}-new.txt'

        def clean():
            for path in planted.iterdir():
                path.unlink()
            planted.rmdir()
            if os.path.lexists(stray):
                os.unlink(stray)
            if made:
                try:
                    shared.rmdir()
                except OSError:
                    pass
        self.addCleanup(clean)
        code = ('import os, tempfile, shutil\n'
                'print("TMPDIR", os.environ.get("TMPDIR"))\n'
                'fd, name = tempfile.mkstemp(); os.write(fd, b"x"); os.close(fd); print("TEMP", os.path.dirname(name))\n'
                f'left = {str(planted / "left.txt")!r}\n'
                'for name, act in [("read", lambda: open(left).read()),\n'
                '                  ("move", lambda: shutil.move(left, "moved.txt")),\n'
                f'                  ("write", lambda: open({str(planted / "new.txt")!r}, "w").write("x")),\n'
                f'                  ("write-tmp", lambda: open({str(stray)!r}, "w").write("x"))]:\n'
                '    try:\n'
                '        print("DONE", name, act())\n'
                '    except OSError as exc: print("refused", name)\n')
        with self.quiet_output():
            result = self.real_runner().run({'code': code})
        stdout = result['stdout']
        workdir = stdout.split('TMPDIR ', 1)[1].split('\n', 1)[0]
        self.assertTrue(workdir.startswith(os.path.realpath(tempfile.gettempdir())) and 'agentos-run-' in workdir, stdout)
        self.assertIn(f'TEMP {workdir}', stdout)
        self.assertNotIn('left by another run', stdout)
        self.assertNotIn('DONE', stdout, stdout)
        self.assertEqual(sorted(path.name for path in planted.iterdir()), ['left.txt'])
        self.assertFalse(os.path.lexists(stray))

    def test_extended_attributes_count_to_the_cap(self):
        # Review fix 9 on #1848: a large attribute (or resource fork) is counted, and an overshoot is taken back.
        code = ('import os\n'
                'path = os.path.join(os.environ["STILL_WORKSPACE"], "small.txt")\n'
                'open(path, "w").write("x")\n'
                'try:\n'
                '    os.setxattr(path, "user.still-test", b"y" * 200000); print("SET")\n'
                'except OSError as exc: print("refused", exc.errno)\n')
        with mock.patch.object(lw, 'MAX_BYTES', 100_000), mock.patch.object(lw.Workspace, 'watch', lambda self: None):
            with self.quiet_output():
                result = self.real_runner().run({'code': code})
        if 'SET' in result['stdout']:
            self.assertEqual(result['workspace']['removed_over_cap'], 1, result)
            self.assertFalse((self.files() / 'small.txt').exists())
        self.assertLessEqual(lw.Workspace(self.store, self.line).start().before_bytes, 100_000)

    def test_a_background_job_has_no_network(self):
        code = ('import urllib.request\n'
                'try:\n'
                '    urllib.request.urlopen("https://example.com", timeout=10); print("REACHED")\n'
                'except Exception as exc: print("no network", type(exc).__name__)\n')
        job = self.real_runner().run({'code': code, 'background': True, 'timeout_seconds': 60})['background_job']
        row = self.wait(job['id'], seconds=90)
        self.assertIn('no network', row['stdout'], row)
        self.assertNotIn('REACHED', row['stdout'])


if __name__ == '__main__':
    unittest.main()


from test_entrusted_lines_798 import _LineCase  # noqa: E402


class InTheService(_LineCase):
    """The real service: a line run is told its workspace, and the owner cancels a job through the line tool."""

    def run_input(self, bodies):
        """The request the run's worker read (the last user turn of its first model call)."""
        users = [message for message in bodies[0]['messages'] if message.get('role') == 'user']
        return users[-1]['content'] if isinstance(users[-1]['content'], str) else json.dumps(users[-1]['content'], ensure_ascii=False)

    def test_a_line_run_is_told_its_workspace_and_an_ended_job_once(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        [row] = self.work_rows(line_id)
        jobs = lw.Jobs(self.store)
        job, _created = jobs.start(line_id, 'earlier-run', 'key-1', 'digest', [], 60, 1024)
        jobs.finish(job['id'], lw.FINISHED, exit_status=0, stdout='mean=4.2')
        seen = self.run_input(self.run_line(row))
        self.assertIn('STILL_WORKSPACE', seen)
        self.assertIn('mean=4.2', seen)
        # The run's own Work belongs to the line, so its code runs get this workspace.
        [run] = self.runs(row['id'])
        self.assertEqual(CodeRunner(self.store, run['id'])._line_of_work(), line_id)
        following = self.service.preparations.get(row['id'])
        later = self.run_input(self.run_line(following))
        self.assertIn('STILL_WORKSPACE', later)
        self.assertNotIn('mean=4.2', later)

    def test_startup_and_the_sweep_recover_line_workspaces(self):
        # Review fix 8 on #1848: ``start`` runs ``purge_forgotten`` before any Work, and the 30-second sweep runs it too.
        brief, _work = self.open_line()
        jobs = lw.Jobs(self.store)
        job, _created = jobs.start(brief['line_id'], 'a-run', 'key-3', 'digest', [], 60, 1024)
        with self.store.db() as db:
            db.execute("UPDATE line_jobs SET process='an-earlier-still', pid=NULL WHERE id=?", (job['id'],))
        self.service.purge_forgotten()
        self.assertEqual(jobs.get(job['id'])['state'], lw.INTERRUPTED)

    def test_the_owner_cancels_a_job_through_the_line_tool(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        jobs = lw.Jobs(self.store)
        job, _created = jobs.start(line_id, 'a-run', 'key-2', 'digest', [], 60, 1024)
        result = self.line_call('그 분석은 멈춰 줘', action='cancel_job', line=line_id, job=job['id'])
        self.assertEqual((result['job'], result['state']), (job['id'], 'cancelling'))
        self.assertEqual(jobs.get(job['id'])['cancel_reason'], 'owner')
        self.assertTrue(lw.job_event(job['id']).is_set())
        refused = self.line_call('다른 것도 멈춰 줘', action='cancel_job', line=line_id, job='no-such-job')
        self.assertEqual(refused['code'], 'line_job_not_found')
        read = self.line_call('그 일 어떻게 되고 있어?', action='read', line=line_id)
        self.assertEqual(read['workspace']['jobs'][0]['id'], job['id'])
        lw.drop_event(job['id'])
