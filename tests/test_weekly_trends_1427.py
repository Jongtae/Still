"""#1427: weekly trends report on a temporary store built by the product's own schema code."""
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals' / 'trends'))
import weekly_trends as wt
from personal_agent import owner_forget
from personal_agent.quickstart_store import QuickStore

SECRET = 'SECRET-OWNER-TEXT-ZZZ'
# 2026-11-18 (Wed, ISO week 47) and 2026-11-25 (Wed, ISO week 48), UTC.
W47 = datetime(2026, 11, 18, 12, tzinfo=timezone.utc).timestamp()
W48 = datetime(2026, 11, 25, 12, tzinfo=timezone.utc).timestamp()


def build(root):
    store = QuickStore(root)
    db = sqlite3.connect(store.path)
    db.executescript(owner_forget.DDL)

    def job(i, created, typed, outcome, provider):
        db.execute('INSERT INTO jobs(id,request_key,message,channel,status,provider,created,owner_typed,goal_outcome)'
                   ' VALUES (?,?,?,?,?,?,?,?,?)',
                   (f'j{i}', f'k{i}', SECRET, 'telegram', 'succeeded', provider, created, typed, outcome))

    job(1, W47, 1, 'reached', 'codex')
    job(2, W47, 1, 'not_reached', 'codex')
    job(3, W47, 1, 'not_judged', 'claude')
    job(4, W47, 1, 'reached', 'claude')
    job(5, W47, None, 'reached', 'codex')  # not owner-typed: excluded
    job(6, W48, 1, 'reached', 'openai')
    db.execute('INSERT INTO work_steers(source_job_id,job_id,content,created) VALUES (?,?,?,?)', ('s1', 'j1', SECRET, W47))
    db.execute('INSERT INTO work_steers(source_job_id,job_id,content,created) VALUES (?,?,?,?)', ('s2', 'j6', SECRET, W48))

    def mem(i, created, state, origin, invalidated=None):
        db.execute('INSERT INTO memories(id,memory_key,content,created,state,origin,owner_key,invalidated_at)'
                   ' VALUES (?,?,?,?,?,?,?,?)', (f'm{i}', f'k{i}', SECRET, created, state, origin, 'o', invalidated))

    mem(1, W47, 'current', 'dream')
    mem(2, W47, 'retracted', 'dream')
    mem(3, W47, 'superseded', 'dream', W48)
    mem(4, W48, 'retracted', None)
    mem(5, W48, 'current', None)
    db.execute("INSERT INTO owner_state_receipts(id,owner_key,operation,kind,items_json,state,created) VALUES "
               "('r1','o','forget','memory',?,'forgotten',?)", (SECRET, W48))
    db.execute("INSERT INTO owner_state_receipts(id,owner_key,operation,kind,items_json,state,created) VALUES "
               "('r2','o','migrate','memory','[]','forgotten',?)", (W48,))
    db.commit()
    db.close()
    return store.path


class WeeklyTrends(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = build(self.tmp.name)

    def test_counts_and_ratios_per_iso_week(self):
        report = wt.collect(self.path)
        w47, w48 = report['weeks']['2026-W47'], report['weeks']['2026-W48']
        self.assertEqual(w47['owner_typed_works'], 4)
        self.assertEqual(w47['outcome_no_share'], 0.25)
        self.assertEqual(w47['outcome_unavailable_share'], 0.25)
        self.assertEqual(w47['vendor_share'], {'claude': 0.5, 'codex': 0.5})
        self.assertEqual(w47['owner_corrections_while_running'], 1)
        self.assertEqual((w47['dream_saved'], w47['dream_undone_or_forgotten'], w47['dream_invalidated']), (3, 1, 1))
        self.assertEqual(w47['memory_undo'], 1)
        self.assertEqual(w48['owner_typed_works'], 1)
        self.assertEqual(w48['vendor_share'], {'openai': 1.0})
        self.assertEqual(w48['memory_undo'], 1)
        self.assertEqual(w48['memory_forget'], 1)
        self.assertIn('reasks', report['unsupported'])

    def test_no_text_in_output(self):
        out = io.StringIO()
        with redirect_stdout(out):
            wt.main(['--store', str(self.path), '--json'])
            wt.main(['--store', str(self.path)])
        self.assertNotIn(SECRET, out.getvalue())
        self.assertNotIn(self.tmp.name, out.getvalue())
        json.loads(out.getvalue().split('\n}\n')[0] + '\n}')

    def test_never_selects_text_columns_and_is_read_only(self):
        statements = []
        real = sqlite3.connect

        def traced(*a, **k):
            conn = real(*a, **k)
            conn.set_trace_callback(statements.append)
            return conn
        sqlite3.connect = traced
        try:
            wt.collect(self.path)
        finally:
            sqlite3.connect = real
        text = ' '.join(statements).lower()
        for column in ('message', 'response', 'content', 'items_json', 'memory_key', 'detail'):
            self.assertNotIn(column, text)
        with self.assertRaises(sqlite3.OperationalError):
            ro = real(f'file:{self.path}?mode=ro', uri=True)
            ro.execute('DELETE FROM jobs')


if __name__ == '__main__':
    unittest.main()
