"""#2137: an owner's data folder survives every released upgrade, a restore and a step back.

Each released build (v0.1.0 to v0.9.0) is taken from its git tag and run in its own process, with a
temporary home and no path to a real engine CLI.  It creates a data folder and leaves synthetic owner
state in it: a transcript line, a finished Work, a Work cut off while running, a Memory and a setting.
The current build then:

- opens that folder and runs its start-up recovery, and must still read every row, settle the cut-off
  Work, and hold every table, column, index and trigger a fresh folder has;
- opens it from three processes at once (a restart racing a second launch);
- restores a backup the released build exported, and opens the restored folder.

The last release (v0.9.0) must also open a folder the current build upgraded or created, because a
failed install steps back to it.  Nothing here calls a model or reads the live data folder.
"""
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RELEASES = tuple(f'v0.{minor}.0' for minor in range(1, 10))
PREVIOUS = RELEASES[-1]
CURRENT = 'current'

#: Runs under any build: ``seed``, ``open`` or ``export`` on one data folder; prints a JSON report.
PROBE = r'''
import json, sqlite3, sys, time
from pathlib import Path
action, root = sys.argv[1], Path(sys.argv[2])
from personal_agent.quickstart_store import QuickStore
from personal_agent.quickstart_service import AgentService

def open_service():
    store = QuickStore(root)
    service = AgentService(store)
    # The start-up steps that touch stored state, without the poll threads.
    for name in ('recover_interrupted_work', 'purge_forgotten', 'sweep_after_work'):
        step = getattr(service, name, None)
        if step is not None:
            step()
    orchestrator = getattr(service, 'settings_orchestrator', None)
    if orchestrator is not None and hasattr(orchestrator, 'reconcile'):
        orchestrator.reconcile()
    return store

if action == 'export':
    from personal_agent.portable_state import export_owner_state
    print(json.dumps({'archive': str(export_owner_state(root, Path(sys.argv[3])))}))
    raise SystemExit
store = open_service()
db = sqlite3.connect(store.path)
db.row_factory = sqlite3.Row

if action == 'seed':
    label = sys.argv[3]
    store.put('upgrade_check', {'build': label})
    def insert(table, row):
        have = {r['name'] for r in db.execute(f'PRAGMA table_info({table})')}
        row = {key: value for key, value in row.items() if key in have}
        db.execute(f'INSERT INTO {table}({",".join(row)}) VALUES({",".join("?" * len(row))})', tuple(row.values()))
    then = time.time() - 3600
    insert('messages', {'role': 'user', 'content': f'upgrade check line {label}', 'channel': 'web', 'created': then})
    for work, status in (('upgrade-done', 'succeeded'), ('upgrade-running', 'running')):
        insert('jobs', {'id': work, 'request_key': work, 'message': f'upgrade check {work} {label}', 'channel': 'web',
                        'status': status, 'response': 'done' if status == 'succeeded' else None, 'created': then})
    insert('memories', {'id': 'upgrade-memory', 'memory_key': 'upgrade.check', 'content': f'upgrade check memory {label}',
                        'created': then, 'state': 'current', 'owner_key': 'owner', 'work_key': 'upgrade-done'})
    db.commit()

def names(kind):
    return sorted(r['name'] for r in db.execute("SELECT name FROM sqlite_master WHERE type=? AND name NOT LIKE 'sqlite_%'", (kind,)))
schema = {table: sorted(r['name'] for r in db.execute(f'PRAGMA table_info("{table}")')) for table in names('table')}
jobs = {r['id']: {'status': r['status'], 'message': r['message']}
        for r in db.execute("SELECT id,status,message FROM jobs WHERE id LIKE 'upgrade-%'")}
print(json.dumps({
    'config': store.config('upgrade_check'),
    'jobs': jobs,
    'messages': [r['content'] for r in db.execute("SELECT content FROM messages WHERE content LIKE 'upgrade check line %'")],
    'memories': [r['content'] for r in db.execute("SELECT content FROM memories WHERE id='upgrade-memory'")],
    'integrity': db.execute('PRAGMA integrity_check').fetchone()[0],
    'schema': schema, 'indexes': names('index'), 'triggers': names('trigger'),
}))
'''


def _tag_available(tag):
    return subprocess.run(['git', '-C', str(REPO), 'rev-parse', '--verify', '--quiet', f'{tag}^{{commit}}'],
                          capture_output=True).returncode == 0


@unittest.skipUnless(all(map(_tag_available, RELEASES)) or os.environ.get('CI'),
                     'release tags are not fetched in this clone (CI fetches them)')
class UpgradeSafetyNet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='still-upgrade-')
        cls.work = Path(cls.temp.name)
        (cls.work / 'home').mkdir()
        (cls.work / 'probe.py').write_text(PROBE)
        cls.builds = {CURRENT: REPO / 'src'}
        for tag in RELEASES:
            archive = subprocess.run(['git', '-C', str(REPO), 'archive', tag, 'src'], capture_output=True, check=True).stdout
            target = cls.work / 'builds' / tag
            with tarfile.open(fileobj=BytesIO(archive)) as bundle:
                bundle.extractall(target, filter='data')
            cls.builds[tag] = target / 'src'
        cls.fresh = cls.probe(CURRENT, 'open', cls.work / 'fresh')

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def _command(cls, build, action, root, *extra):
        env = {'HOME': str(cls.work / 'home'), 'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(cls.builds[build]),
               'PYTHONDONTWRITEBYTECODE': '1', 'LANG': 'C.UTF-8'}
        return [sys.executable, str(cls.work / 'probe.py'), action, str(root), *map(str, extra)], env

    @classmethod
    def probe(cls, build, action, root, *extra):
        command, env = cls._command(build, action, root, *extra)
        done = subprocess.run(command, env=env, cwd=cls.work, capture_output=True, text=True, timeout=180)
        if done.returncode:
            raise AssertionError(f'{build} {action} failed:\n{done.stderr[-4000:]}')
        return json.loads(done.stdout.strip().splitlines()[-1])

    def seeded(self, build, name):
        root = self.work / name
        if root.exists():
            shutil.rmtree(root)
        self.probe(build, 'seed', root, build)
        return root

    def assert_kept(self, report, build, *, settled=True):
        self.assertEqual(report['integrity'], 'ok')
        self.assertEqual(report['config'], {'build': build})
        self.assertEqual(report['messages'], [f'upgrade check line {build}'])
        self.assertEqual(report['memories'], [f'upgrade check memory {build}'])
        self.assertEqual(report['jobs']['upgrade-done'], {'status': 'succeeded', 'message': f'upgrade check upgrade-done {build}'})
        cut_off = report['jobs']['upgrade-running']
        self.assertEqual(cut_off['message'], f'upgrade check upgrade-running {build}')
        if settled:
            self.assertNotIn(cut_off['status'], ('running', 'queued'), 'start-up recovery must settle a cut-off Work')

    def assert_current_schema(self, report):
        for table, columns in self.fresh['schema'].items():
            self.assertIn(table, report['schema'])
            self.assertEqual(sorted(set(columns) - set(report['schema'][table])), [], table)
        self.assertEqual(sorted(set(self.fresh['indexes']) - set(report['indexes'])), [])
        self.assertEqual(sorted(set(self.fresh['triggers']) - set(report['triggers'])), [])

    def test_every_release_upgrades_to_the_current_build(self):
        for tag in RELEASES:
            with self.subTest(release=tag):
                root = self.seeded(tag, f'upgrade-{tag}')
                report = self.probe(CURRENT, 'open', root)
                self.assert_kept(report, tag)
                self.assert_current_schema(report)
                # A second start on the upgraded folder changes nothing it kept.
                self.assertEqual(self.probe(CURRENT, 'open', root), report)

    def test_concurrent_first_opens_of_an_old_folder_all_succeed(self):
        for tag in (RELEASES[0], PREVIOUS):
            with self.subTest(release=tag):
                root = self.seeded(tag, f'concurrent-{tag}')
                runs = []
                for _ in range(3):
                    command, env = self._command(CURRENT, 'open', root)
                    runs.append(subprocess.Popen(command, env=env, cwd=self.work, stdout=subprocess.PIPE,
                                                 stderr=subprocess.PIPE, text=True))
                for run in runs:
                    out, err = run.communicate(timeout=180)
                    self.assertEqual(run.returncode, 0, err[-4000:])
                report = self.probe(CURRENT, 'open', root)
                self.assert_kept(report, tag)
                self.assert_current_schema(report)

    def test_a_backup_a_release_exported_restores_into_the_current_build(self):
        from personal_agent.portable_state import restore_owner_state
        for tag in RELEASES:
            with self.subTest(release=tag):
                root = self.seeded(tag, f'backup-{tag}')
                archive = self.probe(tag, 'export', root, self.work / f'backup-{tag}.tar.gz')['archive']
                restored = self.work / f'restored-{tag}'
                restore_owner_state(archive, restored)
                report = self.probe(CURRENT, 'open', restored)
                self.assert_kept(report, tag)
                self.assert_current_schema(report)

    def test_the_previous_release_opens_what_the_current_build_wrote(self):
        upgraded = self.seeded(PREVIOUS, 'step-back-upgraded')
        self.probe(CURRENT, 'open', upgraded)
        created = self.seeded(CURRENT, 'step-back-created')
        for name, root, build in (('upgraded', upgraded, PREVIOUS), ('created', created, CURRENT)):
            with self.subTest(folder=name):
                self.assert_kept(self.probe(PREVIOUS, 'open', root), build)
                # ...and the current build opens it again after the step back.
                report = self.probe(CURRENT, 'open', root)
                self.assert_kept(report, build)
                self.assert_current_schema(report)


class ColumnAddedByAnotherOpener(unittest.TestCase):
    """#2137: a module's own migration meets a column another process added after it looked.

    The three-process open above found this once on a v0.9.0 folder ("duplicate column name: resolver"); it
    is a race, so this case makes the other opener's ``ALTER`` land exactly between the check and the change.
    """

    CASES = (
        ('place_resolutions', 'resolver', 'INTEGER', lambda store: __import__(
            'personal_agent.context_observations', fromlist=['x']).ContextObservations(store)),
        ('telegram_turns', 'reply_to_message_id', 'INTEGER', lambda store: __import__(
            'personal_agent.telegram_presence', fromlist=['x']).TelegramTurnAddressing(store)),
        ('line_decisions', 'validity_at', 'REAL', lambda store: __import__(
            'personal_agent.line_decisions', fromlist=['x']).LineDecisions(store, lambda: 0.0)),
    )

    def test_the_later_opener_finds_the_column_and_goes_on(self):
        import sqlite3
        from unittest import mock
        from personal_agent import quickstart_store
        from personal_agent.quickstart_store import QuickStore
        for table, column, kind, build in self.CASES:
            with self.subTest(table=table), tempfile.TemporaryDirectory() as temp:
                store = QuickStore(temp)
                build(store)
                with sqlite3.connect(store.path) as raw:
                    raw.execute(f'ALTER TABLE {table} DROP COLUMN {column}')
                original = quickstart_store._StoreConnection.execute
                raced = []

                def execute(connection, sql, parameters=(), /):
                    result = original(connection, sql, parameters)
                    if sql.strip() == f'PRAGMA table_info({table})' and not raced:
                        rows = result.fetchall()
                        raced.append(True)
                        with sqlite3.connect(store.path, timeout=10) as other:
                            other.execute(f'ALTER TABLE {table} ADD COLUMN {column} {kind}')
                        return rows
                    return result
                with mock.patch.object(quickstart_store._StoreConnection, 'execute', execute):
                    build(store)
                self.assertEqual(raced, [True])
                with sqlite3.connect(store.path) as raw:
                    self.assertIn(column, {row[1] for row in raw.execute(f'PRAGMA table_info({table})')})


if __name__ == '__main__':
    unittest.main()
