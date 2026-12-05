"""#1523: the line-bundle flush's per-part message check uses an index, on new and existing stores."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from personal_agent.quickstart_store import QuickStore

#: The per-part check ``PreparationsService.line_bundle_parts`` runs inside the flush transaction.
FORGOTTEN_CHECK = ('SELECT 1 FROM messages m JOIN forgotten_messages f ON f.message_id=m.id WHERE m.job_id=?')


class MessagesJobIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def plan(self, store):
        with store.db() as db:
            return ' '.join(row[-1] for row in db.execute('EXPLAIN QUERY PLAN ' + FORGOTTEN_CHECK, ('job',)))

    def test_a_new_store_searches_messages_by_job_through_the_index(self):
        store = QuickStore(self.root / 'state')
        plan = self.plan(store)
        self.assertIn('messages_job', plan)
        self.assertNotIn('SCAN m', plan)

    def test_an_existing_store_without_the_index_gets_it_when_opened(self):
        store = QuickStore(self.root / 'state')
        with store.db() as db:
            db.execute('DROP INDEX messages_job')
        self.assertIn('SCAN m', self.plan(store))
        reopened = QuickStore(self.root / 'state')
        self.assertIn('messages_job', self.plan(reopened))


if __name__ == '__main__':
    unittest.main()
