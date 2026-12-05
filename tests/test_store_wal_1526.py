"""#1526: the store runs in WAL, so a long reader never locks out a writer, and a long hold names its holder."""
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from personal_agent import quickstart_store
from personal_agent.quickstart_store import QuickStore


class StoreWal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'

    def test_a_new_store_and_an_old_rollback_journal_store_both_open_in_wal(self):
        store = QuickStore(self.root)
        with store.db() as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
        # A store that an earlier version left in rollback-journal mode is switched when opened.
        with sqlite3.connect(store.path) as conn:
            conn.execute('PRAGMA journal_mode=DELETE')
        reopened = QuickStore(self.root)
        with reopened.db() as db:
            self.assertEqual(db.execute('PRAGMA journal_mode').fetchone()[0], 'wal')

    def test_a_writer_commits_while_another_connection_holds_an_open_read(self):
        """The 2026-12-05 outage: an open read blocked every commit and, through it, every reader."""
        store = QuickStore(self.root)
        reader = sqlite3.connect(store.path, timeout=0.2)
        self.addCleanup(reader.close)
        reader.execute('BEGIN')
        reader.execute('SELECT count(*) FROM messages').fetchone()   # a SHARED read kept open
        with patch.object(quickstart_store.sqlite3, 'connect', _short):
            with store.db() as db:
                db.execute("INSERT INTO messages(role,content,channel,created) VALUES ('user','x','web',1)")
            with store.db() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone()[0], 1)

    def test_a_connection_held_past_the_threshold_is_logged_with_its_caller_and_no_data(self):
        store = QuickStore(self.root)
        clock = iter([0.0, quickstart_store.HOLD_WARN_SECONDS + 1])
        with patch.object(quickstart_store.time, 'monotonic', lambda: next(clock)), \
                self.assertLogs('personal_agent.quickstart_store', 'WARNING') as logs:
            with store.db() as db:
                db.execute("INSERT INTO messages(role,content,channel,created) VALUES ('user','private words','web',1)")
        [line] = [row for row in logs.output if 'held' in row]
        self.assertIn('wrote=True', line)
        self.assertIn('test_store_wal_1526.py', line)
        self.assertIn('test_a_connection_held_past_the_threshold', line)
        self.assertNotIn('private words', line)

    def test_a_short_connection_is_not_logged(self):
        store = QuickStore(self.root)
        with patch.object(quickstart_store.LOG, 'warning') as warning:
            with store.db() as db:
                db.execute('SELECT 1').fetchone()
        self.assertFalse([call for call in warning.call_args_list if 'held' in str(call)])


_real_connect = sqlite3.connect


def _short(*args, **kwargs):
    """The store's connection with a short busy timeout, so a lock shows as an error instead of a wait."""
    return _real_connect(*args, **{**kwargs, 'timeout': 0.2})


if __name__ == '__main__':
    unittest.main()
