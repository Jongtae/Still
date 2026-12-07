"""#1583: the read-checkpoint judgment's model call runs with no store connection open."""
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore


class JudgmentOutsideConnection(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = QuickStore(Path(self.tmp.name) / 'state')
        self.open = 0
        real = self.store.db

        @contextmanager
        def counted():
            with real() as db:
                self.open += 1
                try:
                    yield db
                finally:
                    self.open -= 1
        self.store.db = counted

    def test_a_work_without_a_read_checkpoint_judges_after_closing_its_connection(self):
        seen = []

        def call():
            seen.append(self.open)
            return {'outcome': 'yes'}
        host = SimpleNamespace(store=self.store, current_decision_budget=lambda: SimpleNamespace(ledger=None))
        result = AgentService.read_checkpoint_judgment(host, 'work-1', 'goal-reached', {}, 'note', call, snapshot=None)
        self.assertEqual(result, {'outcome': 'yes'})
        self.assertEqual(seen, [0], 'the model call ran while a store connection was open')


if __name__ == '__main__':
    unittest.main()
