"""#1729: a view's config reads share one read connection, still see each commit, and never hold a writer."""
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from personal_agent import quickstart_store
from personal_agent.quickstart_store import QuickStore


class StoreReading(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = QuickStore(Path(self.tmp.name) / 'state')
        self.store.put('a', 1)
        self.store.put('b', 2)
        real = sqlite3.connect
        self.opened = []

        def counting(*args, **kwargs):
            conn = real(*args, **kwargs)
            self.opened.append(conn)
            return conn

        patcher = patch.object(quickstart_store.sqlite3, 'connect', counting)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_reads_in_one_scope_open_one_connection_and_close_it(self):
        with self.store.reading():
            values = [self.store.config('a'), self.store.config('b'), self.store.config('missing', 'd')]
            with self.store.reading():  # a nested scope reuses the outer connection
                values.append(self.store.config('a'))
        self.assertEqual(values, [1, 2, 'd', 1])
        self.assertEqual(len(self.opened), 1)
        with self.assertRaises(sqlite3.ProgrammingError):  # closed when the scope ends
            self.opened[0].execute('SELECT 1')
        self.store.config('a')
        self.assertEqual(len(self.opened), 2)  # outside a scope each read opens its own again

    def test_a_write_during_the_scope_is_seen_and_commits_without_waiting(self):
        with self.store.reading():
            self.assertEqual(self.store.config('a'), 1)
            done = []
            writer = threading.Thread(target=lambda: (self.store.put('a', 5), done.append(True)))
            writer.start()
            writer.join(5)
            self.assertEqual(done, [True])
            self.assertEqual(self.store.config('a'), 5)

    def test_another_thread_does_not_use_this_threads_connection(self):
        seen = []
        with self.store.reading():
            shared = self.store._reads.conn
            thread = threading.Thread(target=lambda: seen.append(getattr(self.store._reads, 'conn', None)))
            thread.start()
            thread.join(5)
            self.assertEqual(self.store.config('b'), 2)
        self.assertEqual(seen, [None])
        self.assertIsNotNone(shared)
        self.assertIsNone(self.store._reads.conn)

    def test_the_scope_closes_its_connection_when_the_view_fails(self):
        with self.assertRaises(RuntimeError):
            with self.store.reading():
                self.store.config('a')
                raise RuntimeError('view failed')
        self.assertIsNone(self.store._reads.conn)
        with self.assertRaises(sqlite3.ProgrammingError):
            self.opened[0].execute('SELECT 1')


class SettingsViewReads(unittest.TestCase):
    """The settings view (GET /api/settings and every settings save's reply) reads through one scope."""

    def test_the_settings_view_opens_a_handful_of_connections_not_one_per_key(self):
        from test_pa1_memory_candidate_owner_path import _OwnerSurface

        class Surface(_OwnerSurface):
            def runTest(self):
                pass

        surface = Surface()
        surface.setUp()
        self.addCleanup(surface.doCleanups)
        real = sqlite3.connect
        opened = []

        def counting(*args, **kwargs):
            opened.append(1)
            return real(*args, **kwargs)

        with patch.object(quickstart_store.sqlite3, 'connect', counting):
            view = surface.service.settings()
        self.assertEqual(view['model']['model'], 'test-model')
        # Before #1729 this view opened ~150 connections, one per config key.
        self.assertLess(len(opened), 20)

    def test_the_conversation_settings_read_shares_one_connection_too(self):
        """#1732: GET /api/settings (the conversation-settings read) had the same per-key connections."""
        from test_pa1_memory_candidate_owner_path import _OwnerSurface

        class Surface(_OwnerSurface):
            def runTest(self):
                pass

        surface = Surface()
        surface.setUp()
        self.addCleanup(surface.doCleanups)
        real = sqlite3.connect
        opened = []

        def counting(*args, **kwargs):
            opened.append(1)
            return real(*args, **kwargs)

        with patch.object(quickstart_store.sqlite3, 'connect', counting):
            view = surface.service.conversation_settings_request({'operation': 'read'})
        self.assertEqual(view['state'], 'read')
        # Before #1732 this read opened ~140 connections, one per config key.
        self.assertLess(len(opened), 30)


if __name__ == '__main__':
    unittest.main()
