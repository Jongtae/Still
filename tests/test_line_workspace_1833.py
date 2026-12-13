"""STEWARD-WORKSPACE-01 (#1833): an entrusted line's persistent workspace, model-free.

Evidence class: local deterministic.  The sandbox runner is an injected process (as ``test_code_run``); the
real QuickStore, entrusted lines, forget and line run input run unchanged.  The real Seatbelt/bubblewrap
sandbox runs only with AGENTOS_REAL_SANDBOX_TESTS=1 (``RealSandbox`` below).
"""
import json
import os
import shutil
import stat
import subprocess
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
        self.addCleanup(self._forget_in_flight)

    def _forget_in_flight(self):
        """A test that measured a workspace without finishing a run leaves no run in flight for the next one."""
        for key in [key for key in lw._in_flight if key[0] == os.path.realpath(self.root)]:
            lw._in_flight.pop(key, None)

    def runner(self, popen, line=None, work='work-1'):
        run = CodeRunner(self.store, work, popen=popen, node='/usr/bin/node', install=lambda store, node: store.root)
        patcher = mock.patch.object(CodeRunner, '_line_of_work', return_value=self.line if line is None else line)
        patcher.start()
        self.addCleanup(patcher.stop)
        return run

    def files(self, line=None):
        return Path(os.path.realpath(self.root)) / lw.ROOT / (line or self.line) / lw.FILES

    def tops(self, line=None):
        """Review r7 on #1848: the bytes of the write roots' own attributes (macOS gives a new folder one,
        ``com.apple.provenance``), which count to the workspace's size."""
        base = self.files(line).parent
        return sum(lw.walk(base / name)[2].get('.', (None,) * 6)[5] or 0 for name in (lw.FILES, lw.SEALED))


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
        # Review r7 on #1848: on macOS the runner keeps the write root's own inode unchanged (a literal deny).
        self.assertEqual(config.get('lockedRoots'), [own] if sys.platform == 'darwin' else None)
        self.assertIn(own, config['allowRead'])
        self.assertEqual(workspace_of(config), own)
        # The common parent, so every other line's workspace, stays read-denied; only this line's is re-allowed.
        self.assertIn(str(self.files().parent.parent), config['denyRead'])
        other = str(self.files(self.other))
        self.assertFalse(any(path.startswith(str(self.files(self.other).parent)) for path in
                             config['allowRead'] + config['allowWrite']), other)
        # The run's process starts under a per-file size limit, then runs the code as before.
        argv = config['argv']
        self.assertEqual(argv[4:6], [code_run.LIMIT_LAUNCHER, str(lw.MAX_BYTES - self.tops())])
        self.assertEqual(argv[-1], 'main.py')
        self.assertEqual(result['workspace']['line'], self.line)
        self.assertEqual(result['workspace']['entries'], 1)
        # Its size with its extended attributes (macOS adds one to a new file, ``com.apple.provenance``).
        self.assertEqual(code_run.evidence(result)['workspace']['bytes'], lw.line_usage(self.files().parent)[0])
        self.assertGreaterEqual(result['workspace']['bytes'], len('a,b\n1,2\n'))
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

    def test_code_that_builds_the_name_and_touches_the_workspace_proves_no_check(self):
        # Review r5 on #1848: decided by what the run did, not by the text of its code.
        code = 'import os; open(os.environ["STILL_" + "WORK" + "SPACE"] + "/x", "w").write("1")'
        self.assertNotIn('STILL_WORKSPACE', code)
        touched = self.runner(Popen(Process(act=lambda config: Path(workspace_of(config), 'x').write_text('1'))))
        result = touched.run({'code': code})
        self.assertTrue(result['workspace']['touched'])
        self.assertNotIn('check_proof', result)
        # A run whose finish could not measure the workspace proves none either.
        with mock.patch.object(lw.Workspace, 'finish', side_effect=OSError('unreadable')):
            self.assertNotIn('check_proof', self.runner(Popen(Process())).run({'code': 'print(2)'}))
        untouched = self.runner(Popen(Process())).run({'code': 'print(3)'})
        self.assertFalse(untouched['workspace']['touched'])
        self.assertIn('check_proof', untouched)
        # A removal is a use too; the shared file the first run left goes.
        removed = self.runner(Popen(Process(act=lambda config: Path(workspace_of(config), 'x').unlink()))).run(
            {'code': 'print(4)'})
        self.assertTrue(removed['workspace']['touched'])
        self.assertNotIn('check_proof', removed)
        # A secret run's sealed folder made on first use is Still's, not the run's use; what it writes there is.
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})):
            sealed = self.runner(Popen(Process())).run({'code': 'print(5)', 'secrets': 'example-set'})
            self.assertFalse(sealed['workspace']['touched'])
            wrote = self.runner(Popen(Process(act=lambda config: Path(config['env']['STILL_SEALED_DIR'], 'leak').write_text(
                SECRET)))).run({'code': 'print(6)', 'secrets': 'example-set'})
        self.assertTrue(wrote['workspace']['touched'])
        self.assertNotIn('check_proof', wrote)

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
        # Two links, counted by their own attributes only (macOS may give a link one), never by their targets.
        self.assertEqual(entries, 2)
        self.assertLess(used, 1000)
        self.assertEqual({mark[0] for rel, mark in marks.items() if rel != '.'}, {'l'})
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

    def test_file_limit_allows_appending_and_rewriting_existing_file(self):
        self.files().mkdir(parents=True)
        kept = self.files() / 'kept.bin'
        kept.write_bytes(b'a' * 600)
        outputs = []

        def launch(config):
            outputs.append(subprocess.run(config['argv'], cwd=config['workdir'], capture_output=True, text=True))

        code = (f'from pathlib import Path\np = Path({str(kept)!r})\n'
                'with p.open("ab") as f:\n    f.write(b"b")\n'
                'assert p.read_bytes() == b"a" * 600 + b"b"\n'
                'p.write_bytes(b"c" * 602)\n')
        with mock.patch.object(lw, 'MIN_FILE_LIMIT', 1):
            self.runner(Popen(Process(act=launch))).run({'code': code})
        [outcome] = outputs
        self.assertEqual(outcome.returncode, 0, outcome.stderr)
        self.assertEqual(kept.read_bytes(), b'c' * 602)

    def test_a_full_workspace_may_shrink_and_never_grow(self):
        self.files().mkdir(parents=True)
        (self.files() / 'big.bin').write_bytes(b'x' * 5000)
        # The per-file limit of a full workspace's run is the floor, not zero.
        workspace = lw.Workspace(self.store, self.line).start()
        self.assertTrue(workspace.full())
        self.assertEqual(workspace.file_limit(), lw.MIN_FILE_LIMIT)
        shrink = Process(act=lambda config: Path(workspace_of(config), 'big.bin').unlink())
        result = self.runner(Popen(shrink)).run({'code': 'print(1)'})
        self.assertEqual(result['workspace']['bytes'], self.tops())
        (self.files() / 'big.bin').write_bytes(b'x' * 5000)
        grow = Process(act=lambda config: Path(workspace_of(config), 'more.bin').write_bytes(b'x' * 10), hang=True)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen(grow)).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')

    def test_a_burst_over_the_cap_loses_only_what_the_run_created(self):
        # The first size check runs at once, and what the run itself created past the cap is taken back, so the
        # next run's budget is the cap again (it never ratchets up).
        self.files().mkdir(parents=True)
        (self.files() / 'kept.txt').write_bytes(b'k' * 100)

        def burst(config):
            workspace = Path(workspace_of(config))
            (workspace / 'big.bin').write_bytes(b'x' * 5000)
            (workspace / 'dir').mkdir(exist_ok=True)
            (workspace / 'dir' / 'more.bin').write_bytes(b'x' * 10)
        with mock.patch.object(lw, 'POLL_SECONDS', 3600):
            with self.assertRaises(CodeRunError) as caught:
                self.runner(Popen(Process(act=burst, hang=True))).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')
        # Newest first, and only until it is under the cap: the small file made before the big one may stay.
        left = sorted(str(path.relative_to(self.files())) for path in self.files().rglob('*'))
        self.assertNotIn('big.bin', left)
        self.assertIn('kept.txt', left)
        after = lw.Workspace(self.store, self.line).start()
        self.assertEqual(after.budget_bytes, lw.MAX_BYTES)
        after.release()

    def test_pre_existing_data_is_never_removed_or_truncated_for_size(self):
        # Task 2 on #1848: an append and an atomic rewrite both keep the owner's old data; only new entries go.
        self.files().mkdir(parents=True)
        (self.files() / 'log.csv').write_bytes(b'a' * 100)
        (self.files() / 'model.bin').write_bytes(b'm' * 100)
        (self.files() / 'keep').mkdir()
        (self.files() / 'keep' / 'old.txt').write_bytes(b'o' * 50)

        def act(config):
            workspace = Path(workspace_of(config))
            with open(workspace / 'log.csv', 'ab') as handle:          # appended past the cap
                handle.write(b'a' * 600)
            (workspace / 'tmp-model').write_bytes(b'M' * 600)         # atomic rewrite of a file that was there
            (workspace / 'new').mkdir()                                 # an old file moved into a new folder
            os.rename(workspace / 'keep' / 'old.txt', workspace / 'new' / 'old.txt')
            (workspace / 'scratch.bin').write_bytes(b's' * 200)       # this run's own new file
            # Allocate the new entries before freeing the old model's inode, which the filesystem could reuse.
            os.replace(workspace / 'tmp-model', workspace / 'model.bin')
        with mock.patch.object(lw.Workspace, 'watch', lambda self: None):
            result = self.runner(Popen(Process(act=act))).run({'code': 'print(1)'})
        self.assertEqual((self.files() / 'log.csv').read_bytes(), b'a' * 700)
        self.assertEqual((self.files() / 'model.bin').read_bytes(), b'M' * 600)
        self.assertEqual((self.files() / 'new' / 'old.txt').read_bytes(), b'o' * 50)
        self.assertFalse((self.files() / 'scratch.bin').exists())
        summary = result['workspace']
        # The run's new file, and any attribute it added (macOS gives each new file one), went.
        self.assertGreaterEqual(summary['removed_over_cap'], 1)
        self.assertTrue(summary['over_cap'] and summary['tell_owner'])
        self.assertIn('workspace_notice', result)
        self.assertNotIn('quarantined', summary)
        # Over the cap it stays, may only shrink, and the owner is told once (until it is under the cap again).
        workspace = lw.Workspace(self.store, self.line).start()
        self.assertTrue(workspace.full())
        self.assertEqual(workspace.budget_bytes, workspace.before_bytes)
        workspace.release()
        again = self.runner(Popen(Process())).run({'code': 'print(1)'})
        self.assertTrue(again['workspace']['over_cap'])
        self.assertNotIn('tell_owner', again['workspace'])
        self.assertNotIn('workspace_notice', again)
        shrink = self.runner(Popen(Process(act=lambda config: Path(workspace_of(config), 'log.csv').unlink())))
        self.assertNotIn('over_cap', shrink.run({'code': 'print(1)'})['workspace'])
        self.assertFalse(Path(workspace.base, lw.OVER_CAP).exists())

    def test_two_runs_never_take_each_others_files(self):
        # Task 2 on #1848: one run's finish at a time per line, and a run's size cleanup never removes what another
        # run of the line (still going, or finished while it went) may have made.
        first = lw.Workspace(self.store, self.line).start()
        second = lw.Workspace(self.store, self.line).start()
        Path(second.files, 'second.bin').write_bytes(b'2' * 600)
        Path(first.files, 'first.bin').write_bytes(b'1' * 600)
        summary = first.finish()
        self.assertTrue(Path(first.files, 'second.bin').exists())       # the other run's file stays
        self.assertNotIn('removed_over_cap', summary)
        self.assertTrue(summary['over_cap'])
        summary = second.finish()
        self.assertTrue(Path(first.files, 'first.bin').exists())        # made while it went: not its own
        self.assertTrue(Path(first.files, 'second.bin').exists())
        self.assertNotIn('removed_over_cap', summary)
        self.assertNotIn(lw._line_key(self.store, self.line), lw._in_flight)
        # A run alone again takes back only its own new file.
        third = lw.Workspace(self.store, self.line).start()
        Path(third.files, 'third.bin').write_bytes(b'3' * 10)
        self.assertEqual(third.finish()['removed_over_cap'], 1)
        self.assertEqual(sorted(os.listdir(third.files)), ['first.bin', 'second.bin'])

    def test_finishes_of_one_line_never_overlap(self):
        workspace = lw.Workspace(self.store, self.line).start()
        inside, overlapped = threading.Event(), []
        real = lw.Workspace._finish

        def slow(self, *args):
            if inside.is_set():
                overlapped.append(True)
            inside.set()
            time.sleep(0.2)
            inside.clear()
            return real(self, *args)
        other = lw.Workspace(self.store, self.line).start()
        with mock.patch.object(lw.Workspace, '_finish', slow):
            threads = [threading.Thread(target=item.finish) for item in (workspace, other)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertEqual(overlapped, [])


def sealed_of(config):
    """The one folder a run that named a secret set may write (its shared files are read-only to it)."""
    return config['env']['STILL_SEALED_DIR']


def deny_acl(path, rights='list,search,readattr,readextattr,delete,delete_child'):
    """macOS: an ACL on ``path`` that denies everyone, its owner included, these rights (``chmod +a``)."""
    import subprocess
    subprocess.run(['/bin/chmod', '+a', f'everyone deny {rights}', str(path)], check=True)


def drop_acl(path):
    import subprocess
    subprocess.run(['/bin/chmod', '-RN', str(path)], check=False, capture_output=True)


class Secrets(_Case):
    """Review r5 on #1848: a run that named a secret set writes only its sealed folder (production forbids it the
    shared files), so these runs write there; the shared files change only through separate ordinary runs."""

    def secret_run(self, act):
        process = Process(act=act)
        run = self.runner(Popen(process))
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})):
            result = run.run({'code': 'print(1)', 'secrets': 'example-set'})
        self.assertEqual(process.config['allowWrite'], [sealed_of(process.config)])
        return process, result

    def sealed(self):
        return self.files().parent / lw.SEALED / 'example-set@unbound'

    def ordinary_run(self, act):
        return self.runner(Popen(Process(act=act))).run({'code': 'print(1)'})

    def test_a_file_holding_a_secret_value_is_removed_after_the_run(self):
        def act(config):
            sealed = Path(sealed_of(config))
            (sealed / 'prices.csv').write_text('day,close\n1,100\n')
            (sealed / 'leak.txt').write_text('x' * (lw.SCAN_CHUNK - 3) + SECRET)   # across a chunk boundary
            os.symlink(f'/tmp/{SECRET}', sealed / 'named-link')
            (sealed / f'by-name-{SECRET}').write_text('')
            (sealed / 'sub').mkdir()
            (sealed / 'sub' / 'deep.json').write_text(json.dumps({'account': SECRET}))
        process, result = self.secret_run(act)
        left = sorted(str(path.relative_to(self.sealed())) for path in self.sealed().rglob('*'))
        self.assertEqual(left, ['prices.csv', 'sub'])
        self.assertEqual(result['workspace']['removed_secret_entries'], 4)
        # Evidence keeps numbers only, never a name.
        self.assertNotIn(SECRET, json.dumps(code_run.evidence(result)))

    def test_unknown_state_values_remove_only_what_the_run_surely_made(self):
        # Review r5 on #1848: never an entry of the run's start snapshot, even one it appended to.
        self.sealed().mkdir(parents=True)
        (self.sealed() / 'before.txt').write_text('kept')
        (self.sealed() / 'log.csv').write_text('a')
        self.files().mkdir(parents=True, exist_ok=True)
        (self.files() / 'shared.csv').write_text('shared')

        def act(config):
            Path(sealed_of(config), 'new.txt').write_text('anything')
            with open(Path(sealed_of(config), 'log.csv'), 'a') as handle:
                handle.write('b')
        process = Process(act=act)
        run = self.runner(Popen(process))
        with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})), \
                mock.patch.object(CodeRunner, '_save_states', lambda self, states: (setattr(self, '_state_unknown', True), ({}, set()))[1]):
            run.run({'code': 'print(1)', 'secrets': 'example-set'})
        self.assertEqual(sorted(path.name for path in self.sealed().iterdir()), ['before.txt', 'log.csv'])
        self.assertEqual((self.sealed() / 'log.csv').read_text(), 'ab')
        self.assertEqual((self.files() / 'shared.csv').read_text(), 'shared')

    def test_unknown_values_never_take_a_concurrent_ordinary_runs_change(self):
        # Review r5 on #1848 (P1 b): a secret run whose values are unknown, beside an ordinary run of the line that
        # appends to a file that was there before and makes a new one: both stay.
        self.files().mkdir(parents=True)
        (self.files() / 'log.csv').write_text('old\n')
        ordinary = lw.Workspace(self.store, self.line).start()
        secret = lw.Workspace(self.store, self.line).start()
        sealed = secret.sandbox(sealed={'example-set': 'unbound'})['env']['STILL_SEALED_DIR']
        with open(Path(ordinary.files, 'log.csv'), 'a') as handle:
            handle.write('appended\n')
        Path(ordinary.files, 'fresh.csv').write_text('new')
        Path(sealed, 'mine.txt').write_text('anything')
        summary = secret.finish((), everything=True)
        self.assertEqual((self.files() / 'log.csv').read_text(), 'old\nappended\n')
        self.assertTrue((self.files() / 'fresh.csv').exists())
        self.assertNotIn('quarantined', summary)
        ordinary.finish()
        # Alone, the same run's own new file in its sealed folder goes.
        alone = lw.Workspace(self.store, self.line).start()
        sealed = alone.sandbox(sealed={'example-set': 'unbound'})['env']['STILL_SEALED_DIR']
        Path(sealed, 'own.txt').write_text('anything')
        self.assertEqual(alone.finish((), everything=True)['removed_secret_entries'], 1)
        self.assertFalse(Path(sealed, 'own.txt').exists())
        self.assertTrue(Path(sealed, 'mine.txt').exists())
        self.assertEqual(sorted(os.listdir(self.files())), ['fresh.csv', 'log.csv'])

    def test_a_secret_run_overlapping_an_ordinary_run_leaves_the_shared_files_alone(self):
        # Review r5 on #1848: an ordinary run of the same line may write a value that equals a secret (a public
        # account number in a dataset); the secret run could not write the shared files, so it never cleans them.
        ordinary = lw.Workspace(self.store, self.line).start()
        secret = lw.Workspace(self.store, self.line).start()
        sealed = secret.sandbox(sealed={'example-set': 'unbound'})
        self.assertEqual(sealed['write'], [sealed['env']['STILL_SEALED_DIR']])
        Path(ordinary.files, 'dataset.csv').write_text(f'account\n{SECRET}\n')
        Path(sealed['env']['STILL_SEALED_DIR'], 'token.txt').write_text(SECRET)
        summary = secret.finish([SECRET])
        self.assertEqual(summary['removed_secret_entries'], 1)
        self.assertEqual((self.files() / 'dataset.csv').read_text(), f'account\n{SECRET}\n')
        self.assertFalse(Path(sealed['env']['STILL_SEALED_DIR'], 'token.txt').exists())
        self.assertNotIn('quarantined', ordinary.finish())

    def test_an_unopenable_folder_an_ordinary_run_left_never_costs_the_shared_files(self):
        # Review r5 on #1848 (P1 a): an ordinary run leaves a folder Still cannot open; a later secret run ends.
        # Its mark is the same each time, so it is never the secret run's change, and the secret run never
        # touches the shared files anyway.
        def plant(config):
            workspace = Path(workspace_of(config))
            (workspace / 'prices.csv').write_text('1,2')
            (workspace / 'locked').mkdir()
            (workspace / 'locked' / 'inside.csv').write_text('3,4')
        self.ordinary_run(plant)
        real = lw._open_dir

        def blocked(top, parts, repair=False):
            if parts and parts[-1] == 'locked':
                return lw.BLOCKED
            return real(top, parts, repair)
        # (What cannot be measured counts as over the cap, so the run may not grow the workspace: the watch is off.)
        with mock.patch.object(lw, '_open_dir', blocked), mock.patch.object(lw.Workspace, 'watch', lambda self: None):
            first, second = lw.walk(self.files())[2]['locked'], lw.walk(self.files())[2]['locked']
            self.assertEqual(first, second)
            _process, result = self.secret_run(lambda config: Path(sealed_of(config), 'leak.txt').write_text(SECRET))
        self.assertEqual(sorted(os.listdir(self.files())), ['locked', 'prices.csv'])
        self.assertEqual((self.files() / 'locked' / 'inside.csv').read_text(), '3,4')
        self.assertNotIn('quarantined', result['workspace'])
        self.assertEqual(result['workspace']['removed_secret_entries'], 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACLs')
    def test_an_acl_denied_folder_an_ordinary_run_left_never_costs_the_shared_files(self):
        # The same with a real ACL that denies listing the folder to everyone (its owner included).
        def plant(config):
            workspace = Path(workspace_of(config))
            (workspace / 'prices.csv').write_text('1,2')
            (workspace / 'locked').mkdir()
            (workspace / 'locked' / 'inside.csv').write_text('3,4')
            deny_acl(workspace / 'locked', 'list,search')
        self.addCleanup(drop_acl, self.files())
        self.ordinary_run(plant)
        _process, result = self.secret_run(lambda config: Path(sealed_of(config), 'leak.txt').write_text(SECRET))
        drop_acl(self.files())
        self.assertEqual(sorted(os.listdir(self.files())), ['locked', 'prices.csv'])
        self.assertEqual((self.files() / 'locked' / 'inside.csv').read_text(), '3,4')
        self.assertNotIn('quarantined', result['workspace'])

    def test_a_rewritten_file_with_its_old_mtime_restored_is_still_scanned(self):
        # Codex P1 on #1848: code can restore size and mtime, never ctime.
        self.sealed().mkdir(parents=True)
        original = self.sealed() / 'old.txt'
        original.write_text('x' * len(SECRET))
        info = original.stat()
        time.sleep(0.01)

        def act(config):
            path = Path(sealed_of(config), 'old.txt')
            path.write_text(SECRET)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
        _process, result = self.secret_run(act)
        self.assertFalse(original.exists())
        self.assertEqual(result['workspace']['removed_secret_entries'], 1)

    def test_cleanup_runs_when_the_library_checks_or_state_saving_fail(self):
        # Codex P1 on #1848: the cleanup is in a finally, and the run leaves the line's runs in flight.
        for failing in ('_keep_libraries', '_save_states'):
            with self.subTest(failing=failing):
                process = Process(act=lambda config: Path(sealed_of(config), 'leak.txt').write_text(SECRET))
                run = self.runner(Popen(process))

                def fail(*args, **kwargs):
                    raise CodeRunError('stopped', 'code_run_interrupted')
                with mock.patch.object(CodeRunner, 'secret_sets', return_value=([], {'EXAMPLE_ACCOUNT': SECRET}, {})), \
                        mock.patch.object(CodeRunner, failing, fail):
                    with self.assertRaises(CodeRunError):
                        run.run({'code': 'print(1)', 'secrets': 'example-set'})
                self.assertFalse((self.sealed() / 'leak.txt').exists())
                self.assertNotIn(lw._line_key(self.store, self.line), lw._in_flight)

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
            sealed = Path(sealed_of(config))
            (sealed / 'hidden').mkdir()
            (sealed / 'hidden' / 'token.txt').write_text(SECRET)
            (sealed / 'hidden' / 'data.csv').write_text('1,2')
            os.chmod(sealed / 'hidden', 0)
            (sealed / 'locked').mkdir()
            (sealed / 'locked' / 'copy.txt').write_text(SECRET)
            os.chmod(sealed / 'locked', 0o500)
            os.chmod(sealed, 0o500)
        _process, result = self.secret_run(act)
        self.assertFalse((self.sealed() / 'hidden' / 'token.txt').exists())
        self.assertTrue((self.sealed() / 'hidden' / 'data.csv').exists())
        self.assertFalse((self.sealed() / 'locked' / 'copy.txt').exists())
        self.assertEqual(result['workspace']['removed_secret_entries'], 2)
        self.assertGreaterEqual(lw.walk(self.sealed())[0], 3)   # the size counts what was hidden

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

    def test_what_a_secret_run_cannot_remove_stays_sealed_and_is_counted(self):
        # Review r5 on #1848: it stays in the sealed folder, which only a run naming exactly the same sets at the
        # same authority reaches; nothing else is moved or erased with it.
        self.ordinary_run(lambda config: Path(workspace_of(config), 'keep.csv').write_text('1'))

        def act(config):
            Path(sealed_of(config), 'notes.csv').write_text('1')
            Path(sealed_of(config), 'stuck.txt').write_text(SECRET)

        def refuse(parent, name, info):
            raise PermissionError('immutable')
        with mock.patch.object(lw, '_remove_at', refuse):
            _process, result = self.secret_run(act)
        self.assertNotIn('quarantined', result['workspace'])
        self.assertEqual(result['workspace']['unchecked'], 1)
        self.assertEqual(sorted(os.listdir(self.sealed())), ['notes.csv', 'stuck.txt'])
        self.assertEqual(os.listdir(self.files()), ['keep.csv'])

    def test_a_finish_holding_values_without_a_sealed_folder_fails_closed(self):
        # ``code_run`` never makes one (every run naming a set is sealed); a direct finish still fails closed.
        workspace = lw.Workspace(self.store, self.line).start()
        Path(workspace.files, 'stuck.txt').write_text(SECRET)

        def refuse(parent, name, info):
            raise PermissionError('immutable')
        with mock.patch.object(lw, '_remove_at', refuse):
            summary = workspace.finish([SECRET])
        self.assertTrue(summary['quarantined'])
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
        self.assertEqual(config.get('lockedRoots'), [sealed] if sys.platform == 'darwin' else None)
        self.assertIn(str(self.files()), config['allowRead'])          # shared files: read-only
        self.assertEqual(config['env']['STILL_SEALED_DIR'], sealed)
        # A later run without that set never reaches the sealed folder.
        plain = Process()
        self.runner(Popen(plain)).run({'code': 'print(1)', 'hosts': 'example.com'})
        self.assertNotIn(sealed, plain.config['allowRead'] + plain.config['allowWrite'])
        self.assertIn(str(self.files().parent.parent), plain.config['denyRead'])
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
        self.assertGreaterEqual(workspace.start().before_bytes, 100)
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
        rotated = {first: 'f' * 16}
        with mock.patch.object(workspace, '_registered_bindings', return_value=rotated):
            workspace.sealed(rotated)
        self.assertFalse(Path(hashed).exists())
        self.assertFalse(Path(hashed + lw.SEALED_SETS).exists())
        # A set replaced under the same name (a new binding) erases every folder of its earlier binding.
        rotated = {'set-a': '9999'}
        with mock.patch.object(workspace, '_registered_bindings', return_value=rotated):
            renewed = workspace.sealed(rotated)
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


class ForgetAndDelete(_Case):
    def test_forget_keeps_files_for_undo_and_delete_erases_them(self):
        process = Process(act=lambda config: Path(workspace_of(config), 'data.csv').write_text('1'))
        self.runner(Popen(process)).run({'code': 'print(1)'})
        forget = OwnerForget(self.store)
        receipt = forget.forget('local-owner', 'line:' + self.line)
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

    def test_remove_accepts_a_tree_deeper_than_the_recursion_limit(self):
        workspace = lw.Workspace(self.store, self.line)
        self.addCleanup(shutil.rmtree, workspace.base, ignore_errors=True)
        outside = Path(self.root, 'outside.txt')
        outside.write_text('kept')
        deep = Path(workspace.files)
        for _ in range(180):
            deep /= 'd'
            deep.mkdir()
        (deep / 'link').symlink_to(outside)

        previous = sys.getrecursionlimit()
        try:
            sys.setrecursionlimit(150)
            self.assertEqual(lw.remove(self.store, self.line), 184)
        finally:
            sys.setrecursionlimit(previous)
        self.assertFalse(Path(workspace.base).exists())
        self.assertEqual(outside.read_text(), 'kept')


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

    def test_a_directory_swap_with_inode_reuse_is_refused(self):
        sandbox = lw.Workspace.sandbox
        real_open, real_lstat = os.open, os.lstat
        files = str(self.files())
        opened = []

        def track_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if os.fspath(path) == files:
                opened.append(fd)
            return fd

        def swapped(workspace, *args, **kwargs):
            with mock.patch.object(os, 'open', track_open):
                granted = sandbox(workspace, *args, **kwargs)
            original = real_lstat(files)
            replacement = self.files().with_name('replacement')
            replacement.mkdir()
            os.rmdir(files)
            os.rename(replacement, files)
            for fd in opened:
                try:
                    if os.path.samestat(os.fstat(fd), original):
                        return granted  # The original inode is still allocated.
                except OSError:
                    pass  # The descriptor was already closed.

            def reused_inode(path, *a, **kw):
                if os.fspath(path) == files:
                    return original
                return real_lstat(path, *a, **kw)

            self.enterContext(mock.patch.object(os, 'lstat', reused_inode))
            return granted

        process = Process()
        with mock.patch.object(lw.Workspace, 'sandbox', swapped):
            with self.assertRaises(CodeRunError) as caught:
                self.runner(Popen(process)).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_unavailable')
        self.assertIsNone(process.config)
        for fd in opened:
            with self.assertRaises(OSError):
                os.fstat(fd)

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

    def test_on_linux_the_shared_folder_is_never_removed(self):
        # Review r5 on #1848: /tmp/claude may hold another tool's live files (Claude Code's), so Still never removes
        # it and a run never fails over it; every run is still read-denied it and has its own TMPDIR.
        real = os.path.lexists
        erased = []
        present = lambda path: True if str(path) in code_run.SHARED_TMP else real(path)  # noqa: E731
        process = Process()
        run = CodeRunner(self.store, 'w', popen=Popen(process), node='/usr/bin/node', install=lambda s, n: s.root)
        with mock.patch.object(code_run.sys, 'platform', 'linux'), mock.patch('os.path.lexists', present), \
                mock.patch.object(lw, 'erase', lambda path: erased.append(str(path)) or 0), \
                mock.patch.object(CodeRunner, '_line_of_work', return_value=None):
            result = run.run({'code': 'print(1)'})
        self.assertEqual(erased, [])
        self.assertEqual(result['exit_status'], 0)
        config = process.config
        for path in code_run.SHARED_TMP:
            self.assertIn(path, config['denyRead'])
            self.assertNotIn(path, config.get('denyWrite', ()))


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

        def remove(store, line_id):
            # Another writer gets the store at once: the deletion's transaction has committed.
            probe = sqlite3.connect(self.store.path, timeout=0.2)
            try:
                probe.execute('BEGIN IMMEDIATE')
                probe.rollback()
                free.append(True)
            finally:
                probe.close()
            return real(store, line_id)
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


class AccessControlLists(_Case):
    """Review r5 on #1848: an ACL that denies everyone (the owner included) hides nothing from the size watch, the
    trim or the erase; what still cannot be measured counts as over the cap and is reported."""

    def setUp(self):
        super().setUp()
        for name, value in (('MAX_BYTES', 1000), ('MAX_ENTRIES', 20), ('POLL_SECONDS', 0)):
            patcher = mock.patch.object(lw, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(drop_acl, Path(os.path.realpath(self.root)))

    def hidden(self, parent, rights='list,search,readattr,readextattr,delete,delete_child'):
        folder = Path(parent) / 'hidden'
        folder.mkdir()
        (folder / 'big.bin').write_bytes(b'x' * 5000)
        deny_acl(folder, rights)
        return folder

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACLs')
    def test_a_denied_folder_is_measured_and_erased(self):
        workspace = lw.Workspace(self.store, self.line)
        self.hidden(workspace.files)
        used, _entries, marks = lw.walk(workspace.files)
        self.assertGreaterEqual(used, 5000)
        self.assertEqual(lw.unmeasured(marks), 0)
        self.hidden(workspace.sealed({'example-set': 'aaaa'}), 'list,search,delete,delete_child')
        self.assertGreater(lw.remove(self.store, self.line), 0)
        self.assertFalse(Path(workspace.base).exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACLs')
    def test_a_file_hidden_by_an_acl_still_counts(self):
        workspace = lw.Workspace(self.store, self.line)
        (Path(workspace.files) / 'big.bin').write_bytes(b'x' * 5000)
        deny_acl(Path(workspace.files) / 'big.bin', 'read,readattr,readextattr,delete')
        self.assertGreaterEqual(lw.walk(workspace.files)[0], 5000)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACLs')
    def test_a_run_that_hides_growth_behind_an_acl_is_stopped(self):
        process = Process(act=lambda config: self.hidden(workspace_of(config)), hang=True)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen(process)).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')
        # And what it made past the cap is taken back, newest first until the workspace is under the cap.
        self.assertFalse((self.files() / 'hidden' / 'big.bin').exists())

    def test_what_cannot_be_unlocked_counts_as_over_the_cap_and_is_reported(self):
        workspace = lw.Workspace(self.store, self.line)
        (Path(workspace.files) / 'locked').mkdir()
        (Path(workspace.files) / 'locked' / 'big.bin').write_bytes(b'x' * 10)
        real = lw._open_dir

        def blocked(top, parts, repair=False):
            if parts and parts[-1] == 'locked':
                return lw.BLOCKED
            return real(top, parts, repair)
        with mock.patch.object(lw, 'clear_acl', return_value=False), mock.patch.object(lw, '_open_dir', blocked):
            started = lw.Workspace(self.store, self.line).start()
            self.assertTrue(started.full())
            self.assertGreater(lw.read_part(self.store, self.line)['workspace']['bytes'], lw.MAX_BYTES)
            summary = started.finish()
        self.assertEqual(summary['unmeasured'], 1)
        self.assertTrue(summary['over_cap'] and summary['tell_owner'])


class RunBesideDelete(_Case):
    """Review r5 on #1848: a run's workspace is made under the line's lock, which a settle holds while it erases."""

    def test_a_settle_that_interleaves_never_leaves_files_for_a_deleted_line(self):
        Path(lw.Workspace(self.store, self.line).files, 'data.csv').write_text('1')
        real, deleter, done = lw._line_dir, [], threading.Event()

        def delete():
            try:
                OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
            finally:
                done.set()

        def interleaved(store, line_id, create=True):
            # The line was found active; before its workspace is made, the owner deletes it and the settle runs.
            if not deleter:
                deleter.append(threading.Thread(target=delete))
                deleter[0].start()
                done.wait(1.5)
            return real(store, line_id, create=create)
        with mock.patch.object(lw, '_line_dir', interleaved):
            try:
                self.runner(Popen(Process())).run({'code': 'print(1)'})
            except CodeRunError:
                pass   # the run may find its workspace erased under it: refused, never recreated
        deleter[0].join(10)
        self.assertTrue(done.is_set())
        self.assertIsNone(self.lines.current(self.line))
        self.assertFalse((Path(os.path.realpath(self.root)) / lw.ROOT / self.line).exists())
        # A later run of the deleted line has no workspace at all.
        process = Process()
        self.assertNotIn('workspace', self.runner(Popen(process)).run({'code': 'print(1)'}))
        self.assertFalse((Path(os.path.realpath(self.root)) / lw.ROOT / self.line).exists())

    def test_a_line_whose_erase_is_pending_gets_no_workspace(self):
        from personal_agent.owner_forget import workspace_erase_pending
        with mock.patch.object(lw, 'remove', side_effect=OSError('busy')):
            OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
        with self.store.db() as db:
            self.assertTrue(workspace_erase_pending(db, self.line))
            self.assertFalse(workspace_erase_pending(db, self.other))
        with mock.patch('personal_agent.entrusted_lines.line_state', return_value='active'):
            self.assertNotIn('workspace', self.runner(Popen(Process())).run({'code': 'print(1)'}))


class SettleRace(_Case):
    """Task 5 on #1848: two settles at once erase once and record one true count."""

    def pending(self):
        from personal_agent.owner_forget import WORKSPACE_PENDING
        workspace = lw.Workspace(self.store, self.line)
        for index in range(4):
            Path(workspace.files, f'data-{index}.csv').write_text('1')
        with mock.patch.object(lw, 'remove', side_effect=OSError('busy')):
            receipt = OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
        self.assertEqual(receipt['counts'][WORKSPACE_PENDING], 1)
        return receipt['receipt']

    def counts(self, receipt_id):
        with self.store.db() as db:
            return json.loads(db.execute('SELECT counts_json FROM owner_state_receipts WHERE id=?',
                                         (receipt_id,)).fetchone()['counts_json'])

    def test_two_settles_at_once_erase_once_with_the_true_count(self):
        from personal_agent.owner_forget import WORKSPACE_CLAIM, WORKSPACE_PENDING
        receipt_id = self.pending()
        entries = lw.walk(self.files().parent)[1]
        real, calls, gate = lw.remove, [], threading.Event()

        def slow(store, line_id):
            calls.append(line_id)
            gate.wait(2)
            return real(store, line_id)
        settled = []
        with mock.patch.object(lw, 'remove', slow):
            threads = [threading.Thread(target=lambda: settled.append(OwnerForget(self.store).settle_workspaces()))
                       for _ in range(2)]
            for thread in threads:
                thread.start()
            time.sleep(0.3)
            gate.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(settled), [0, 1])
        counts = self.counts(receipt_id)
        self.assertEqual(counts['workspace_entries'], entries)
        self.assertGreaterEqual(entries, 4)
        self.assertNotIn(WORKSPACE_PENDING, counts)
        self.assertNotIn(WORKSPACE_CLAIM, counts)

    def test_a_claim_cut_off_is_taken_over_and_a_fresh_one_is_left(self):
        from personal_agent import owner_forget
        receipt_id = self.pending()
        counts = self.counts(receipt_id)
        for age, erased in ((10, 0), (owner_forget.WORKSPACE_CLAIM_SECONDS + 10, 1)):
            with self.subTest(age=age):
                claimed = {**counts, owner_forget.WORKSPACE_CLAIM: {'by': 'another', 'at': time.time() - age}}
                with self.store.db() as db:
                    db.execute('UPDATE owner_state_receipts SET counts_json=? WHERE id=?',
                               (json.dumps(claimed, sort_keys=True), receipt_id))
                self.assertEqual(OwnerForget(self.store).settle_workspaces(), erased)
        self.assertFalse(self.files().parent.exists())


def set_xattr(path, name, size_or_value):
    """Test helper: one extended attribute of ``path`` (Python has no xattr calls on macOS)."""
    value = b'y' * size_or_value if isinstance(size_or_value, int) else size_or_value
    if hasattr(os, 'setxattr'):
        os.setxattr(path, name, value, follow_symlinks=False)
        return
    import ctypes
    import ctypes.util
    libc = ctypes.CDLL(ctypes.util.find_library('c'), use_errno=True)
    libc.setxattr.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint32,
                              ctypes.c_int]
    if libc.setxattr(os.fsencode(str(path)), name.encode(), value, len(value), 0, 0x0001) != 0:
        raise OSError(ctypes.get_errno(), 'setxattr')


def xattr_names(path):
    """The attributes a test set (macOS's own ``com.apple.*`` ones, such as provenance, left out)."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        return sorted(name for name in lw.fd_xattrs(fd) if not name.startswith('com.apple.'))
    finally:
        os.close(fd)


def test_secret_xattr_names_and_values_are_removed():
    with tempfile.TemporaryDirectory(dir='/tmp') as root:
        store = QuickStore(root)
        line = el.EntrustedLines(store).open('work-0', task='Study a public dataset',
                                            report_promise='Report weekly')['line_id']
        workspace = lw.Workspace(store, line)
        sealed = Path(workspace.sealed({'example-set': 'unbound'}))
        old = sealed / 'old.txt'
        old.write_text('keep')
        folder = sealed / 'folder'
        folder.mkdir()
        try:
            set_xattr(old, 'user.safe', b'keep')
            set_xattr(folder, 'user.token', b'x' * len(SECRET))
        except (OSError, AttributeError) as exc:
            raise unittest.SkipTest(f'no extended attributes here: {exc}') from exc

        workspace.start()
        workspace.sandbox(sealed={'example-set': 'unbound'})
        fresh = sealed / 'fresh.txt'
        fresh.write_text('keep too')
        set_xattr(fresh, 'user.token', b'token=' + SECRET.encode())
        set_xattr(old, f'user.{SECRET}', b'innocent value')
        set_xattr(folder, 'user.token', SECRET.encode())
        set_xattr(sealed, 'user.token', SECRET.encode())

        summary = workspace.finish([SECRET])

        assert xattr_names(fresh) == []
        assert xattr_names(old) == ['user.safe']
        assert xattr_names(folder) == []
        assert xattr_names(sealed) == []
        assert old.read_text() == 'keep'
        assert fresh.read_text() == 'keep too'
        assert summary['removed_secret_attributes'] == 4


class ExtendedAttributes(_Case):
    """Review fix 9 on #1848: extended attributes (a resource fork is one) count to the cap."""

    def setxattr(self, path, size, name='user.still-test'):
        try:
            set_xattr(path, name, size)
        except (OSError, AttributeError) as exc:
            self.skipTest(f'no extended attributes here: {exc}')

    def test_they_count_and_only_attributes_the_run_added_are_taken_back(self):
        workspace = lw.Workspace(self.store, self.line)
        small = Path(workspace.files, 'small.txt')
        small.write_text('x')
        (Path(workspace.files) / 'dir').mkdir()
        (Path(workspace.files) / 'dir' / 'kept.txt').write_text('k')
        self.setxattr(small, 3000)
        used, _entries, marks = lw.walk(workspace.files)
        self.assertGreaterEqual(used, 3001)
        self.assertGreaterEqual(marks['small.txt'][5], 3000)
        self.assertIn('user.still-test', marks['small.txt'][6])
        with mock.patch.object(lw, 'MAX_BYTES', 5000):
            workspace = lw.Workspace(self.store, self.line).start()
            self.setxattr(small, 4000, 'user.added')                           # a new attribute on an old file
            self.setxattr(Path(workspace.files) / 'dir', 4000)                 # and on a directory that was there
            summary = workspace.finish()
        self.assertTrue(small.exists())
        self.assertEqual(xattr_names(small), ['user.still-test'])               # the owner's own attribute stays
        self.assertTrue((Path(workspace.files) / 'dir' / 'kept.txt').exists())
        self.assertEqual(xattr_names(Path(workspace.files) / 'dir'), [])
        self.assertEqual(summary['removed_over_cap'], 2)
        self.assertNotIn('over_cap', summary)

    def test_a_parent_swapped_for_a_link_is_never_followed(self):
        # Task 3 on #1848: attributes are read and removed through descriptors of a no-follow parent.
        outside = Path(tempfile.mkdtemp())
        (outside / 'owner.txt').write_text('owner')
        self.setxattr(outside / 'owner.txt', 5000, 'user.owner')
        self.setxattr(outside, 5000, 'user.owner')
        workspace = lw.Workspace(self.store, self.line)
        files = Path(workspace.files)
        (files / 'sub').mkdir()
        (files / 'sub' / 'owner.txt').write_text('x')
        self.setxattr(files / 'sub' / 'owner.txt', 10, 'user.owner')
        mark = lw.walk(files)[2]['sub/owner.txt']
        # The parent becomes a link to a folder outside between the walk and the removal.
        (files / 'sub' / 'owner.txt').unlink()
        (files / 'sub').rmdir()
        os.symlink(outside, files / 'sub')
        self.assertIsNone(lw.Workspace._take_attribute(str(files), 'sub/owner.txt', mark, 'user.owner'))
        self.assertFalse(lw.Workspace._take(str(files), 'sub/owner.txt', mark))
        self.assertEqual(xattr_names(outside / 'owner.txt'), ['user.owner'])
        self.assertTrue((outside / 'owner.txt').exists())
        # The walk counts the link, never what it points at; and an entry swapped for a link is not followed.
        used, _entries, marks = lw.walk(files)
        self.assertLess(used, 5000)
        self.assertEqual(marks['sub'][0], 'l')
        os.symlink(outside / 'owner.txt', files / 'file-link')
        top = os.open(files, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.assertEqual(lw.entry_xattrs(top, 'file-link', 'f'), {})
            with self.assertRaises(OSError):
                lw.remove_entry_xattr(top, 'file-link', 'f', 'user.owner')
        finally:
            os.close(top)
        self.assertEqual(xattr_names(outside / 'owner.txt'), ['user.owner'])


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


def unflag(path):
    """Test cleanup: the flags and modes a test set are cleared, so its temporary folder can be removed."""
    path = str(path)
    if not os.path.lexists(path):
        return
    try:
        os.chflags(path, 0, follow_symlinks=False)
    except (OSError, AttributeError, NotImplementedError):
        pass
    if os.path.isdir(path) and not os.path.islink(path):
        try:
            os.chmod(path, 0o700)
            names = os.listdir(path)
        except OSError:
            return
        for name in names:
            unflag(os.path.join(path, name))


def blocking(name):
    """``_open_dir`` as when the folder ``name`` stays unopenable whatever Still repairs."""
    real = lw._open_dir

    def blocked(top, parts, repair=False):
        if parts and parts[-1] == name:
            return lw.BLOCKED
        return real(top, parts, repair)
    return mock.patch.object(lw, '_open_dir', blocked)


LONG_SETS = {f'{"n" * 60}-{index}': f'{index}' * 16 for index in range(4)}


@unittest.skipUnless(sys.platform == 'darwin', 'macOS user file flags')
class FileFlags(_Case):
    """Review r6 on #1848: an immutable or append-only flag the code set (``chflags uchg``/``uappnd``) on a folder it
    also made unopenable hides nothing from the size watch, the trim or the erase."""

    def setUp(self):
        super().setUp()
        for name, value in (('MAX_BYTES', 1000), ('MAX_ENTRIES', 20), ('POLL_SECONDS', 0)):
            patcher = mock.patch.object(lw, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(unflag, os.path.realpath(self.root))

    @staticmethod
    def frozen(parent, name='frozen', size=5000):
        folder = Path(parent) / name
        folder.mkdir()
        (folder / 'big.bin').write_bytes(b'x' * size)
        (folder / 'fixed.txt').write_text('f')
        os.chflags(folder / 'fixed.txt', stat.UF_IMMUTABLE)
        (folder / 'log').mkdir()
        (folder / 'log' / 'line.txt').write_text('1')
        os.chflags(folder / 'log', stat.UF_APPEND)
        os.chmod(folder, 0)
        os.chflags(folder, stat.UF_IMMUTABLE)
        return folder

    def test_a_frozen_folder_is_measured_trimmed_and_erased(self):
        workspace = lw.Workspace(self.store, self.line).start()
        self.frozen(workspace.files)
        first = workspace.finish()
        self.assertNotIn('unmeasured', first)
        self.assertGreaterEqual(first['removed_over_cap'], 1, first)
        self.assertNotIn('over_cap', first)
        self.assertFalse((self.files() / 'frozen' / 'big.bin').exists())
        # The workspace is not over the cap for good: a later run's new file is kept.
        later = lw.Workspace(self.store, self.line).start()
        (self.files() / 'result.csv').write_text('important output')
        second = later.finish()
        self.assertNotIn('removed_over_cap', second)
        self.assertNotIn('over_cap', second)
        self.assertEqual((self.files() / 'result.csv').read_text(), 'important output')
        # A deleted line finishes erasing, whatever was frozen in it.
        self.frozen(self.files(), 'again', size=10)
        self.frozen(lw.Workspace(self.store, self.line).sealed({'example-set': 'aaaa'}), size=10)
        self.assertGreater(lw.remove(self.store, self.line), 0)
        self.assertFalse(self.files().parent.exists())

    def test_growth_through_an_open_descriptor_in_a_frozen_folder_is_taken_back(self):
        def act(config):
            folder = Path(workspace_of(config), 'frozen')
            folder.mkdir()
            fd = os.open(folder / 'big.bin', os.O_WRONLY | os.O_CREAT, 0o600)
            os.chmod(folder, 0)
            os.chflags(folder, stat.UF_IMMUTABLE)
            os.write(fd, b'x' * 5000)
            os.close(fd)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(Popen(Process(act=act, hang=True))).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_full')
        self.assertFalse((self.files() / 'frozen' / 'big.bin').exists())
        self.assertLessEqual(lw.read_part(self.store, self.line)['workspace']['bytes'], lw.MAX_BYTES)


class TrimLimits(_Case):
    """Review r6 on #1848: the trim never takes a sealed folder or its set record, and never trims for what it could
    not measure."""

    def test_nothing_is_trimmed_for_what_could_not_be_measured(self):
        files = Path(lw.Workspace(self.store, self.line).files)
        (files / 'locked').mkdir()
        (files / 'locked' / 'a.txt').write_text('1')
        with blocking('locked'):
            ordinary = lw.Workspace(self.store, self.line).start()
            (files / 'result.csv').write_text('important output')
            plain = ordinary.finish()
            secret = lw.Workspace(self.store, self.line).start()
            folder = secret.sandbox(sealed=LONG_SETS)['env']['STILL_SEALED_DIR']
            Path(folder, 'research.csv').write_text('kept')
            sealed = secret.finish(['abcdefghij-not-present'])
        for summary in (plain, sealed):
            self.assertEqual(summary['unmeasured'], 1)
            self.assertTrue(summary['over_cap'])
            self.assertNotIn('removed_over_cap', summary)
        self.assertEqual((files / 'result.csv').read_text(), 'important output')
        self.assertEqual(Path(folder, 'research.csv').read_text(), 'kept')
        self.assertTrue(os.path.lexists(folder + lw.SEALED_SETS))

    def test_a_sealed_folder_and_its_set_record_are_never_trimmed(self):
        Path(lw.Workspace(self.store, self.line).files, 'old.bin').write_bytes(b'x' * 5000)
        with mock.patch.object(lw, 'MAX_BYTES', 1000):
            secret = lw.Workspace(self.store, self.line).start()
            folder = secret.sandbox(sealed=LONG_SETS)['env']['STILL_SEALED_DIR']
            summary = secret.finish(['abcdefghij-not-present'])
        self.assertTrue(summary['over_cap'])
        self.assertNotIn('removed_over_cap', summary)
        self.assertTrue(os.path.isdir(folder))
        self.assertTrue(os.path.lexists(folder + lw.SEALED_SETS))
        self.assertTrue((self.files() / 'old.bin').exists())


class UnmeasuredUse(_Case):
    def test_writing_inside_an_unmeasurable_folder_proves_no_check(self):
        # Review r6 on #1848: an entry that cannot be measured at the finish may hide what the run wrote in it.
        files = Path(lw.Workspace(self.store, self.line).files)
        (files / 'locked').mkdir()
        process = Process(act=lambda config: Path(workspace_of(config), 'locked', 'inside.txt').write_text('1'))
        with blocking('locked'):
            result = self.runner(Popen(process)).run({'code': 'print(1)'})
        self.assertTrue((files / 'locked' / 'inside.txt').exists())
        self.assertTrue(result['workspace']['touched'])
        self.assertNotIn('check_proof', result)


class SealedRetirement(_Case):
    """Review r6 on #1848: a sealed folder is retired under the line's lock, never under a run using it, and the
    line's next run is told once."""

    def setUp(self):
        super().setUp()
        from personal_agent.browser_jar import MemoryKey
        self.store.api_slot_key = MemoryKey()

    def register(self):
        from personal_agent import api_requests
        from personal_agent.api_credentials import fingerprint
        from test_code_run_secrets import CODE_SET, VALUES
        name = CODE_SET['name']
        api_requests.save_slot(self.store, name, CODE_SET['hosts'], dict(VALUES), note=CODE_SET['note'],
                               money=CODE_SET['money'], encrypted=True,
                               code={'fields': CODE_SET['fields'], 'reads': CODE_SET['reads']})
        return {name: fingerprint(name, api_requests.slots(self.store)[name])[:16]}

    def test_installing_run_cannot_retire_the_newly_registered_folder(self):
        initial = self.register()
        [name] = initial
        current_state = []

        def write_state(config):
            state = Path(sealed_of(config), 'state.json')
            state.write_text('current data')
            current_state.append(state)

        def install(config):
            [target] = config['allowWrite']
            Path(target, 'bin').mkdir()
            Path(target, 'bin', 'python').write_text('#!')
            self.assertNotEqual(initial, self.register())
            self.runner(Popen(Process(act=write_state))).run({'code': 'print(1)', 'secrets': name})

        self.runner(Popen(Process(act=install), Process())).run(
            {'code': 'print(1)', 'secrets': name, 'packages': 'a==1.0'})
        [state] = current_state
        self.assertEqual(state.read_text(), 'current data')

    def test_a_folder_in_use_is_never_retired_and_the_next_run_is_told_once(self):
        initial = self.register()
        [name] = initial
        first = lw.Workspace(self.store, self.line).start()
        old = first.sandbox(sealed=initial)['env']['STILL_SEALED_DIR']
        Path(old, 'state.json').write_text('kept')
        rotated = self.register()
        second = lw.Workspace(self.store, self.line).start()
        second.sandbox(sealed=rotated)
        self.assertEqual(Path(old, 'state.json').read_text(), 'kept')
        first.finish(['abcdefghij-not-present'])
        second.finish(['abcdefghij-not-present'])
        told = msg('lines.workspace_sealed_retired', 'en', sets=name)
        self.assertNotIn(told, lw.run_text(self.store, self.line, lang='en'))
        third = lw.Workspace(self.store, self.line).start()
        third.sandbox(sealed=rotated)
        third.finish(['abcdefghij-not-present'])
        self.assertFalse(os.path.lexists(old))
        self.assertIn(told, lw.run_text(self.store, self.line, lang='en'))
        self.assertNotIn(told, lw.run_text(self.store, self.line, lang='en'))

    def test_retirement_waits_for_the_lines_lock(self):
        workspace = lw.Workspace(self.store, self.line)
        old = workspace.sealed(self.register())
        rotated = self.register()
        held, release = threading.Event(), threading.Event()

        def hold():
            with lw.line_lock(self.store, self.line):
                held.set()
                release.wait(10)
        holder = threading.Thread(target=hold)
        holder.start()
        held.wait(5)
        retiring = threading.Thread(target=workspace.sealed, args=(rotated,))
        retiring.start()
        retiring.join(0.5)
        self.assertTrue(os.path.lexists(old))
        release.set()
        holder.join(5)
        retiring.join(5)
        self.assertFalse(os.path.lexists(old))

    def test_a_workspace_erased_before_its_sandbox_is_refused(self):
        workspace = lw.Workspace(self.store, self.line).start()
        self.addCleanup(workspace.release)
        lw.erase(workspace.base)
        with self.assertRaises(CodeRunError) as caught:
            workspace.sandbox(sealed={'example-set': 'aaaa'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_unavailable')


class EnvironmentsInUse(_Case):
    def test_an_environment_a_run_in_flight_uses_is_never_evicted(self):
        # Review r6 on #1848.
        def install(workspace, pins):
            return workspace.adopt(pins, workspace.fresh_env(pins))
        with mock.patch.object(lw, 'MAX_ENVS', 1):
            first = lw.Workspace(self.store, self.line).start()
            used = install(first, ['a==1'])
            second = lw.Workspace(self.store, self.line).start()
            install(second, ['b==1'])
            self.assertTrue(used.is_dir())
            first.release()
            second.release()
            # One a run found (not installed itself) is kept as long as that run goes, too.
            reader = lw.Workspace(self.store, self.line).start()
            found = reader.env(['b==1'])
            self.assertIsNotNone(found)
            last = lw.Workspace(self.store, self.line).start()
            install(last, ['c==1'])
            last.release()
            self.assertFalse(used.exists())
            self.assertTrue(found.is_dir())
            reader.release()


class AcrossProcesses(_Case):
    """Review r6 on #1848: a line's delete in another process never leaves its folders behind."""

    def test_the_folders_are_made_holding_the_databases_write_lock(self):
        import sqlite3
        real, seen = lw._line_dir, []

        def probing(store, line_id, create=True):
            probe = sqlite3.connect(store.path, timeout=0)
            try:
                probe.execute('BEGIN IMMEDIATE')
                probe.rollback()
                seen.append('free')
            except sqlite3.OperationalError:
                seen.append('locked')
            finally:
                probe.close()
            return real(store, line_id, create=create)
        with mock.patch.object(lw, '_line_dir', probing):
            self.runner(Popen(Process())).run({'code': 'print(1)'})
        self.assertEqual(seen[:1], ['locked'])

    def test_a_folder_made_while_the_erase_went_is_erased_again(self):
        from personal_agent.owner_forget import WORKSPACE_PENDING
        lw.Workspace(self.store, self.line)
        real, calls = lw.remove, []

        def remove(store, line_id):
            erased = real(store, line_id)
            if not calls:
                # Another process's run made the line's folders while this erase went.
                self.files().mkdir(parents=True)
                (self.files() / 'late.csv').write_text('1')
            calls.append(erased)
            return erased
        with mock.patch.object(lw, 'remove', remove):
            receipt = OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
        self.assertFalse(self.files().parent.exists())
        self.assertEqual(len(calls), 2)
        self.assertNotIn(WORKSPACE_PENDING, receipt['counts'])


class WriteRootAttributes(_Case):
    """Review r7 on #1848 (finding 1): a write root's own extended attributes count, mark the run as having used the
    workspace, and what a run surely added is taken back."""

    def setxattr(self, path, size, name='user.grow'):
        try:
            set_xattr(path, name, size)
        except (OSError, AttributeError) as exc:
            self.skipTest(f'no extended attributes here: {exc}')

    def test_the_walk_counts_the_roots_own_attributes_but_not_as_an_entry(self):
        files = Path(lw.Workspace(self.store, self.line).files)
        before_bytes, before_entries, _marks = lw.walk(files)
        self.setxattr(files, 5000)
        used, entries, marks = lw.walk(files)
        self.assertGreaterEqual(used - before_bytes, 5000)
        self.assertEqual(entries, before_entries)
        self.assertIn('user.grow', marks['.'][6])

    def test_attributes_on_the_shared_files_root_are_counted_and_taken_back(self):
        with mock.patch.object(lw, 'MAX_BYTES', 1000):
            workspace = lw.Workspace(self.store, self.line).start()
            self.setxattr(workspace.files, 5000)
            summary = workspace.finish()
        self.assertTrue(summary['touched'])
        self.assertEqual(summary['removed_over_cap'], 1)
        self.assertNotIn('over_cap', summary)
        self.assertEqual(xattr_names(workspace.files), [])

    def test_attributes_on_a_sealed_folder_are_counted_and_taken_back(self):
        folder = lw.Workspace(self.store, self.line).sealed({'example-set': 'aaaa'})
        with mock.patch.object(lw, 'MAX_BYTES', 1000):
            workspace = lw.Workspace(self.store, self.line).start()
            self.assertEqual(workspace.sandbox(sealed={'example-set': 'aaaa'})['env']['STILL_SEALED_DIR'], folder)
            self.setxattr(folder, 5000)
            summary = workspace.finish(['abcdefghij-not-present'])
        self.assertTrue(summary['touched'])
        self.assertEqual(summary['removed_over_cap'], 1)
        self.assertEqual(xattr_names(folder), [])
        self.assertTrue(os.path.isdir(folder))

    def test_a_root_attribute_that_was_there_before_is_never_taken(self):
        files = lw.Workspace(self.store, self.line).files
        self.setxattr(files, 5000, 'user.owner')
        with mock.patch.object(lw, 'MAX_BYTES', 1000):
            summary = lw.Workspace(self.store, self.line).start().finish()
        self.assertFalse(summary['touched'])
        self.assertTrue(summary['over_cap'])
        self.assertNotIn('removed_over_cap', summary)
        self.assertEqual(xattr_names(files), ['user.owner'])


@unittest.skipUnless(sys.platform == 'darwin', 'macOS user file flags')
class FlagRepairs(_Case):
    """Review r7 on #1848 (findings 2, 5 and 6)."""

    def setUp(self):
        super().setUp()
        self.addCleanup(unflag, os.path.realpath(self.root))

    def test_an_attribute_on_an_immutable_entry_is_taken_back(self):
        old = Path(lw.Workspace(self.store, self.line).files, 'old.txt')
        old.write_text('kept')
        with mock.patch.object(lw, 'MAX_BYTES', 1000):
            workspace = lw.Workspace(self.store, self.line).start()
            set_xattr(old, 'user.added', 5000)
            os.chflags(old, stat.UF_IMMUTABLE)
            summary = workspace.finish()
        self.assertEqual(summary.get('removed_over_cap'), 1, summary)
        self.assertNotIn('over_cap', summary)
        self.assertEqual(xattr_names(old), [])
        self.assertEqual(old.read_text(), 'kept')

    def test_an_immutable_root_never_blocks_a_later_run(self):
        workspace = lw.Workspace(self.store, self.line).start()
        os.chflags(workspace.files, stat.UF_IMMUTABLE)          # self-inflicted, as code that could reach it
        workspace.finish()
        lw.Workspace(self.store, self.line).start()
        self.assertFalse(os.stat(workspace.files).st_flags & lw.BLOCKING_FLAGS)
        Path(workspace.files, 'next.csv').write_text('written by a later run')

    def unreadable(self, name):
        """``os.stat`` of ``name`` by name refused, as an ACL denying its attributes would."""
        real = os.stat

        def refusing(path, *args, **kwargs):
            if path == name and kwargs.get('dir_fd') is not None:
                raise PermissionError(13, 'denied')
            return real(path, *args, **kwargs)
        return mock.patch.object(lw.os, 'stat', refusing)

    def test_a_blind_clear_keeps_every_flag_it_can_read_through_a_descriptor(self):
        files = Path(lw.Workspace(self.store, self.line).files)
        (files / 'f').write_text('x')
        os.chflags(files / 'f', stat.UF_IMMUTABLE | stat.UF_HIDDEN)
        top = os.open(files, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.unreadable('f'):
                self.assertTrue(lw.clear_flags(top, 'f', blind=True))
        finally:
            os.close(top)
        self.assertEqual(os.stat(files / 'f').st_flags, stat.UF_HIDDEN)

    def test_a_blind_clear_never_clears_the_compressed_flag(self):
        files = Path(lw.Workspace(self.store, self.line).files)
        (files / 'f').write_text('x')
        written = []
        struct = __import__('struct')

        def at(fd, name, attributes, value, size, options):
            written.append(struct.unpack('=I', value)[0])
            return 0
        top = os.open(files, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.unreadable('f'), mock.patch.object(lw, '_flags_through_descriptor', return_value=None,
                                                         create=True), \
                    mock.patch.object(lw, '_flag_calls', return_value=(at, at, b'', struct)):
                self.assertTrue(lw.clear_flags(top, 'f', blind=True))
        finally:
            os.close(top)
        [value] = written
        self.assertTrue(value & stat.UF_COMPRESSED)
        self.assertFalse(value & lw.BLOCKING_FLAGS)

    def test_the_compressed_flag_written_blind_is_dropped_on_a_plain_file(self):
        files = Path(lw.Workspace(self.store, self.line).files)
        (files / 'f').write_text('x')
        os.chflags(files / 'f', stat.UF_IMMUTABLE)
        top = os.open(files, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.unreadable('f'), mock.patch.object(lw, '_flags_through_descriptor', return_value=None,
                                                         create=True):
                self.assertTrue(lw.clear_flags(top, 'f', blind=True))
        finally:
            os.close(top)
        self.assertEqual(os.stat(files / 'f').st_flags, 0)
        self.assertEqual((files / 'f').read_text(), 'x')


class DatabaseAndEnvironments(_Case):
    """Review r7 on #1848 (findings 3 and 4)."""

    def test_a_busy_database_refuses_the_run_instead_of_dropping_the_workspace(self):
        import sqlite3
        from personal_agent import owner_forget

        def busy(db, line_id):
            raise sqlite3.OperationalError('database is locked')
        popen = Popen(Process())
        with mock.patch.object(owner_forget, 'workspace_erase_pending', busy):
            with self.assertRaises(CodeRunError) as caught:
                self.runner(popen).run({'code': 'print(1)'})
        self.assertEqual(caught.exception.code, 'code_run_workspace_unavailable')
        self.assertEqual(popen.started, [])

    def env_rows(self):
        with self.store.db() as db:
            return db.execute('SELECT COUNT(*) FROM line_workspace_envs WHERE line_id=?', (self.line,)).fetchone()[0]

    def test_a_deleted_lines_environments_leave_the_record(self):
        workspace = lw.Workspace(self.store, self.line)
        workspace.adopt(['a==1'], workspace.fresh_env(['a==1']))
        late = lw.Workspace(self.store, self.line)
        self.assertEqual(self.env_rows(), 1)
        OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
        self.assertFalse(self.files().parent.exists())
        self.assertEqual(self.env_rows(), 0)
        # An install that ends after the line's erase (another process's run) records nothing.
        target = Path(tempfile.mkdtemp()) / 'env'
        target.mkdir()
        with self.assertRaises(CodeRunError) as caught:
            late.adopt(['b==1'], target)
        self.assertEqual(caught.exception.code, 'code_run_workspace_unavailable')
        self.assertEqual(self.env_rows(), 0)
        self.assertFalse(target.exists())

    def test_an_install_ending_while_the_erase_is_pending_records_nothing(self):
        workspace = lw.Workspace(self.store, self.line)
        target = workspace.fresh_env(['a==1'])
        with mock.patch.object(OwnerForget, 'settle_workspaces', lambda self, receipt_id=None: 0):
            OwnerForget(self.store).forget('local-owner', 'line:' + self.line, delete=True)
        with self.assertRaises(CodeRunError):
            workspace.adopt(['a==1'], target)
        self.assertEqual(self.env_rows(), 0)


class EraseReceiptAcrossRetries(SettleRace):
    """Review r8 on #1848: a settle cut off after its erase never understates what the receipt says was erased."""

    def test_a_busy_record_after_the_erase_adds_to_the_count_on_retry(self):
        import sqlite3
        from personal_agent.owner_forget import WORKSPACE_PENDING
        receipt_id = self.pending()
        entries = lw.walk(self.files().parent)[1]
        forget = OwnerForget(self.store)
        real = forget._forget_line_envs

        def busy(line_id):
            # The real code's path: the database refuses the delete of the line's environment rows.
            with mock.patch.object(self.store, 'db', side_effect=sqlite3.OperationalError('database is locked')):
                real(line_id)
        with mock.patch.object(forget, '_forget_line_envs', busy):
            self.assertEqual(forget.settle_workspaces(), 0)
        counts = self.counts(receipt_id)
        self.assertEqual(counts[WORKSPACE_PENDING], 1)
        self.assertEqual(counts['workspace_entries'], entries)
        self.assertFalse(self.files().parent.exists())
        self.assertEqual(OwnerForget(self.store).settle_workspaces(), 1)
        counts = self.counts(receipt_id)
        self.assertNotIn(WORKSPACE_PENDING, counts)
        self.assertEqual(counts['workspace_entries'], entries)

    def test_entries_left_and_erased_later_are_added_up(self):
        receipt_id = self.pending()
        entries = lw.walk(self.files().parent)[1]
        with mock.patch.object(lw, 'remove', side_effect=lw.WorkspaceNotErased(3, entries - 3)):
            self.assertEqual(OwnerForget(self.store).settle_workspaces(), 0)
        self.assertEqual(self.counts(receipt_id)['workspace_entries'], 3)
        base = self.files().parent

        def the_rest(store, line_id):
            shutil.rmtree(base)
            return entries - 3
        with mock.patch.object(lw, 'remove', the_rest):
            self.assertEqual(OwnerForget(self.store).settle_workspaces(), 1)
        counts = self.counts(receipt_id)
        self.assertEqual(counts['workspace_entries'], entries)
        self.assertNotIn('workspace_entries_left', counts)


class EnvironmentDeleteAfterCommit(_Case):
    """Review r8 on #1848: an install deletes a dropped environment after its commit, never holding the write lock."""

    def lock_free(self):
        import sqlite3
        conn = sqlite3.connect(self.store.path, timeout=0)
        try:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('ROLLBACK')
            return True
        except sqlite3.OperationalError:
            return False
        finally:
            conn.close()

    def install(self, workspace, pins):
        return workspace.adopt(pins, workspace.fresh_env(pins))

    def test_an_evicted_environment_is_deleted_after_the_commit(self):
        workspace = lw.Workspace(self.store, self.line)
        with mock.patch.object(lw, 'MAX_ENVS', 1):
            old = self.install(workspace, ['a==1'])
            (old / 'big.bin').write_bytes(b'x' * 1000)
            real, seen = lw.erase, []

            def erase(path):
                seen.append((Path(path).parent.name, self.lock_free(), os.path.lexists(old)))
                return real(path)
            with mock.patch.object(lw, 'erase', erase):
                self.install(lw.Workspace(self.store, self.line), ['b==1'])
        self.assertEqual(seen, [(lw.TRASH, True, False)])
        self.assertFalse(old.exists())
        self.assertEqual(lw.Workspace(self.store, self.line).environments(), [['b==1']])
        self.assertEqual(list((self.files().parent / lw.TRASH).iterdir()), [])

    def test_a_stop_between_the_move_and_the_delete_leaves_no_record_and_is_cleared_later(self):
        workspace = lw.Workspace(self.store, self.line)
        with mock.patch.object(lw, 'MAX_ENVS', 1):
            old = self.install(workspace, ['a==1'])
            with mock.patch.object(lw, 'erase', side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.install(lw.Workspace(self.store, self.line), ['b==1'])
            # Committed without the dropped environment, which is no longer where its pins would be installed.
            self.assertEqual(lw.Workspace(self.store, self.line).environments(), [['b==1']])
            self.assertFalse(old.exists())
            self.assertIsNone(lw.Workspace(self.store, self.line).env(['a==1']))
            [left] = list((self.files().parent / lw.TRASH).iterdir())
            self.install(lw.Workspace(self.store, self.line), ['c==1'])
        self.assertFalse(left.exists())

    def test_a_refused_install_is_moved_aside_under_the_lock_and_deleted_after(self):
        workspace = lw.Workspace(self.store, self.line)
        target = workspace.fresh_env(['a==1'])
        real, seen = lw.erase, []

        def erase(path):
            seen.append((Path(path).parent.name, self.lock_free(), os.path.lexists(target)))
            return real(path)
        with mock.patch('personal_agent.owner_forget.workspace_erase_pending', return_value=True), \
                mock.patch.object(lw, 'erase', erase):
            with self.assertRaises(CodeRunError):
                workspace.adopt(['a==1'], target)
        self.assertEqual(seen, [(lw.TRASH, True, False)])
        self.assertEqual(lw.Workspace(self.store, self.line).environments(), [])


@unittest.skipUnless(shutil.which('node'), 'needs Node')
class RunnerProfileSplice(unittest.TestCase):
    """Review r8 on #1848: the runner's ``lockRoots`` on a command shaped as sandbox-runtime 0.0.79 wraps it
    (``quote()`` of ``env ... /usr/bin/sandbox-exec -p <profile> <shell> -c <command>``), model-free."""

    RUNNER = Path(__file__).resolve().parent.parent / 'src' / 'personal_agent' / 'sandbox' / 'runner.mjs'

    @staticmethod
    def srt_quote(args):
        # sandbox-runtime 0.0.79 dist/utils/shell-quote.js quote().
        import re
        out = []
        for arg in args:
            if arg == '':
                out.append("''")
            elif re.fullmatch(r'[A-Za-z0-9_./:@+,-][A-Za-z0-9_./:=@+,-]*', arg):
                out.append(arg)
            else:
                out.append("'" + arg.replace("'", "'\"'\"'") + "'")
        return ' '.join(out)

    def lock_roots(self, wrapped, roots):
        import subprocess
        text = self.RUNNER.read_text()
        splice = text[text.index('const LOCK_MARKER'):text.index('async function run ()')]
        script = splice + (
            "\nlet input = ''\nprocess.stdin.on('data', d => { input += d }).on('end', () => {\n"
            "  const [wrapped, roots] = JSON.parse(input)\n"
            "  try { process.stdout.write(JSON.stringify({ ok: lockRoots(wrapped, roots) })) }\n"
            "  catch (error) { process.stdout.write(JSON.stringify({ error: String(error.message) })) }\n})\n")
        done = subprocess.run([shutil.which('node'), '--input-type=module', '-e', script],
                              input=json.dumps([wrapped, roots]), capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_the_deny_is_appended_last_with_every_root_quoted(self):
        import shlex
        profile = "(version 1)\n(deny default)\n(allow file-write* (subpath \"/tmp/it's here\"))\n"
        command = "cd '/tmp/run' && python3 -c 'print(1)'"
        wrapped = self.srt_quote(['env', 'HTTP_PROXY=http://localhost:1', '/usr/bin/sandbox-exec', '-p', profile,
                                  '/bin/sh', '-c', command])
        roots = ["/tmp/it's here", '/tmp/a "b"\\c']
        result = self.lock_roots(wrapped, roots)
        self.assertNotIn('error', result)
        argv = shlex.split(result['ok'])
        self.assertEqual(argv[:4], ['env', 'HTTP_PROXY=http://localhost:1', '/usr/bin/sandbox-exec', '-p'])
        self.assertEqual(argv[5:], ['/bin/sh', '-c', command])
        spliced = argv[4]
        self.assertTrue(spliced.startswith(profile))
        rule = spliced[len(profile):]
        self.assertTrue(rule.rstrip().endswith(')'))
        self.assertEqual(rule.strip().splitlines()[-1 - len(roots):],
                         ['(deny file-write-xattr file-write-flags file-write-mode file-write-acl '
                          'file-write-finderinfo'] + [f'  (literal {json.dumps(root)})' for root in roots[:-1]]
                         + [f'  (literal {json.dumps(roots[-1])}))'])

    def test_a_profile_without_the_marker_is_refused(self):
        for wrapped in ("env /usr/bin/sandbox-exec -f /tmp/profile.sb /bin/sh -c 'true'",
                        "env /usr/bin/sandbox-exec -p '(version 1)",
                        "env /usr/bin/sandbox-exec -p '(version 1)'x"):
            with self.subTest(wrapped=wrapped):
                self.assertIn('could not be found', self.lock_roots(wrapped, ['/tmp/root']).get('error', ''))

    def test_no_roots_leaves_the_command_as_it_is(self):
        self.assertEqual(self.lock_roots('anything', []), {'ok': 'anything'})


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

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS ACLs')
    def test_an_acl_set_from_inside_hides_nothing(self):
        # Review r5 on #1848: code in the sandbox denies everyone listing and reading attributes of a folder it
        # filled past the cap; the finish still measures it and takes back what the run made.
        self.addCleanup(drop_acl, Path(os.path.realpath(self.root)))
        code = ('import os, subprocess\n'
                'folder = os.path.join(os.environ["STILL_WORKSPACE"], "hidden")\n'
                'os.mkdir(folder); open(os.path.join(folder, "big.bin"), "wb").write(b"x" * 200000)\n'
                'done = subprocess.run(["/bin/chmod", "+a", "everyone deny list,search,readattr,delete,delete_child", folder])\n'
                'print("ACL", done.returncode)\n')
        with mock.patch.object(lw, 'MAX_BYTES', 100_000), mock.patch.object(lw.Workspace, 'watch', lambda self: None):
            with self.quiet_output():
                result = self.real_runner().run({'code': code})
        self.assertIn('ACL 0', result['stdout'], result)
        self.assertGreaterEqual(result['workspace']['removed_over_cap'], 1, result)
        self.assertNotIn('unmeasured', result['workspace'])
        self.assertFalse((self.files() / 'hidden' / 'big.bin').exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS user file flags')
    def test_flags_set_from_inside_hide_nothing(self):
        # Review r6 on #1848: code makes a folder unopenable and immutable, then grows a file in it through a
        # descriptor it kept; the finish still measures and trims it, a later run's file is kept, and the line erases.
        self.addCleanup(unflag, os.path.realpath(self.root))

        def freeze(name, size):
            return (f'folder = os.path.join(os.environ["STILL_WORKSPACE"], {name!r})\n'
                    'os.mkdir(folder); fd = os.open(os.path.join(folder, "big.bin"), os.O_WRONLY | os.O_CREAT, 0o600)\n'
                    'os.chmod(folder, 0)\n'
                    'try:\n'
                    '    os.chflags(folder, stat.UF_IMMUTABLE); print("FLAGGED")\n'
                    'except OSError as exc: print("refused", exc.errno)\n'
                    f'os.write(fd, b"x" * {size}); os.close(fd)\n')
        with mock.patch.object(lw, 'MAX_BYTES', 100_000), mock.patch.object(lw.Workspace, 'watch', lambda self: None):
            with self.quiet_output():
                result = self.real_runner().run({'code': 'import os, stat\n' + freeze('frozen', 200_000)})
                later = self.real_runner().run({'code': 'import os, stat\n' + freeze('again', 10) + (
                    'open(os.path.join(os.environ["STILL_WORKSPACE"], "result.csv"), "w").write("kept")\n')})
        self.assertIn('FLAGGED', result['stdout'], result)
        self.assertNotIn('unmeasured', result['workspace'])
        self.assertGreaterEqual(result['workspace']['removed_over_cap'], 1, result)
        self.assertFalse((self.files() / 'frozen' / 'big.bin').exists())
        self.assertIn('FLAGGED', later['stdout'], later)
        self.assertNotIn('removed_over_cap', later['workspace'])
        self.assertEqual((self.files() / 'result.csv').read_text(), 'kept')
        self.assertGreater(lw.remove(self.store, self.line), 0)
        self.assertFalse(self.files().parent.exists())

    @unittest.skipUnless(sys.platform == 'darwin', 'the macOS sandbox profile')
    def test_the_workspace_folder_itself_keeps_its_attributes_and_flags(self):
        # Review r7 on #1848: code may write inside its workspace, never on the folder's own inode.
        self.addCleanup(unflag, os.path.realpath(self.root))
        code = ('import ctypes, ctypes.util, os, stat, subprocess\n'
                'libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)\n'
                'def setxattr(path, name, value):\n'
                '    if libc.setxattr(path.encode(), name.encode(), value, len(value), 0, 0) != 0:\n'
                '        raise OSError(ctypes.get_errno(), "setxattr")\n'
                'os.setxattr = setxattr\n'
                'ws = os.environ["STILL_WORKSPACE"]\n'
                'class attrlist(ctypes.Structure):\n'
                '    _fields_ = [("bitmapcount", ctypes.c_ushort), ("reserved", ctypes.c_uint16)]'
                ' + [(name, ctypes.c_uint32) for name in ("common", "vol", "dir", "file", "fork")]\n'
                'def finderinfo(path):\n'
                '    # Review r8 on #1848: setattrlist(ATTR_CMN_FNDRINFO) writes com.apple.FinderInfo by another call.\n'
                '    attrs = attrlist(5, 0, 0x00004000, 0, 0, 0, 0)\n'
                '    info = ctypes.create_string_buffer(b"\\0" * 8 + b"\\x40\\0" + b"\\0" * 22, 32)\n'
                '    if libc.setattrlist(path.encode(), ctypes.byref(attrs), info, 32, 0) != 0:\n'
                '        raise OSError(ctypes.get_errno(), "setattrlist")\n'
                'for name, act in [("xattr", lambda: os.setxattr(ws, "user.grow", b"y" * 200000)),\n'
                '                  ("finderinfo", lambda: finderinfo(ws)),\n'
                '                  ("chflags", lambda: os.chflags(ws, stat.UF_IMMUTABLE)),\n'
                '                  ("chmod", lambda: os.chmod(ws, 0)),\n'
                '                  ("acl", lambda: subprocess.run(["/bin/chmod", "+a", "everyone deny add_file", ws],\n'
                '                                                 check=True, stderr=subprocess.DEVNULL))]:\n'
                '    try:\n'
                '        act(); print("DONE", name)\n'
                '    except (OSError, subprocess.CalledProcessError): print("refused", name)\n'
                'path = os.path.join(ws, "inside.txt"); open(path, "w").write("x")\n'
                'os.setxattr(path, "user.small", b"z"); os.chflags(path, 0); print("inside ok")\n')
        with mock.patch.object(lw, 'MAX_BYTES', 100_000), mock.patch.object(lw.Workspace, 'watch', lambda self: None):
            with self.quiet_output():
                result = self.real_runner().run({'code': code})
        self.assertIn('inside ok', result['stdout'], result)
        self.assertNotIn('DONE', result['stdout'], result['stdout'])
        self.assertEqual(result['stdout'].count('refused'), 5, result['stdout'])
        self.assertEqual(xattr_names(self.files()), [])
        self.assertFalse(os.stat(self.files()).st_flags & lw.BLOCKING_FLAGS)
        self.assertNotIn('over_cap', result['workspace'])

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


if __name__ == '__main__':
    unittest.main()


from test_entrusted_lines_798 import _LineCase  # noqa: E402


class InTheService(_LineCase):
    """The real service: a line run is told its workspace, and its own Work's code runs get it."""

    def run_input(self, bodies):
        """The request the run's worker read (the last user turn of its first model call)."""
        users = [message for message in bodies[0]['messages'] if message.get('role') == 'user']
        return users[-1]['content'] if isinstance(users[-1]['content'], str) else json.dumps(users[-1]['content'], ensure_ascii=False)

    def test_a_line_run_is_told_its_workspace(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        [row] = self.work_rows(line_id)
        seen = self.run_input(self.run_line(row))
        self.assertIn('STILL_WORKSPACE', seen)
        self.assertNotIn('background', seen)
        # The run's own Work belongs to the line, so its code runs get this workspace.
        [run] = self.runs(row['id'])
        self.assertEqual(CodeRunner(self.store, run['id'])._line_of_work(), line_id)
        read = self.line_call('그 일 어떻게 되고 있어?', action='read', line=line_id)
        self.assertEqual(set(read['workspace']), {'bytes', 'entries', 'cap_bytes', 'cap_entries'})

    def test_the_opening_work_can_prepare_files_for_the_lines_later_runs(self):
        brief, work = self.open_line()
        line = brief['line_id']
        [row] = self.work_rows(line)
        self.now += 1
        other, other_work = self.open_line(schedule=False, words='Please take on another piece of work.')

        def run_in(work_id, act):
            process = Process(act=act)
            result = CodeRunner(self.store, work_id, popen=Popen(process), node='/usr/bin/node',
                                install=lambda store, node: store.root).run({'code': 'print(1)'})
            return process.config, result

        config, result = run_in(work, lambda config: Path(workspace_of(config), 'plan.txt').write_text('setup'))
        self.assertEqual(result['workspace']['line'], line)
        self.assertNotIn(lw.Workspace(self.store, other['line_id']).files, config['allowWrite'])
        self.assertIsNone(CodeRunner(self.store, work)._line_of_work())  # setup grants no ledger lineage

        self.run_line(row)
        [scheduled] = self.runs(row['id'])
        seen = []
        run_in(scheduled['id'], lambda config: seen.append(Path(workspace_of(config), 'plan.txt').read_text()))
        self.assertEqual(seen, ['setup'])

        self.assertEqual(run_in(other_work, lambda config: None)[1]['workspace']['line'], other['line_id'])
        unrelated = self.store.enqueue('Read the line', 'unrelated-owner-work', owner_typed=True)
        config, result = run_in(unrelated, lambda config: None)
        self.assertNotIn('STILL_WORKSPACE', config['env'])
        self.assertNotIn('workspace', result)

        self.service.lines.open(work, task='Another line', report_promise='Report once.')
        config, result = run_in(work, lambda config: None)
        self.assertNotIn('STILL_WORKSPACE', config['env'])
        self.assertNotIn('workspace', result)

    def test_startup_and_the_sweep_finish_erasing_deleted_lines(self):
        # Review fix 6 on #1848: ``start`` runs ``purge_forgotten`` before any Work, and the 30-second sweep runs it too.
        brief, _work = self.open_line()
        workspace = lw.Workspace(self.store, brief['line_id'])
        Path(workspace.files, 'data.csv').write_text('1')
        with mock.patch.object(lw, 'remove', side_effect=OSError('busy')):
            receipt = OwnerForget(self.store).forget('local-owner', 'line:' + brief['line_id'], delete=True)
        self.assertEqual(receipt['state'], 'deleted')
        self.assertTrue(Path(workspace.files, 'data.csv').exists())
        self.service.purge_forgotten()
        self.assertFalse(Path(workspace.base).exists())

