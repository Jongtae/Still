"""#2137: a fact the owner typed into a running Work is the owner's own words for that Work.

``owner_stated_value`` read only the messages up to when the Work began, so a fact typed while it ran (and
handed to its worker as a steer) was not the owner's: after outside content, the owner was asked to confirm
what they had just typed.  It now also reads the owner's typed messages that reached the worker, as
``owner_request_messages`` does (#1951).  Evidence class: local deterministic, temporary store.
"""
import tempfile
import unittest

from personal_agent.quickstart_store import QuickStore


class OwnerWordsWhileRunning(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = QuickStore(temp.name)

    def running_work(self):
        work = self.store.enqueue('내 일정 정리해 줘', 'k-work', 'telegram:g', 7, owner_typed=True)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        return work

    def steer(self, work, text, key, *, owner_typed=True):
        source = self.store.enqueue(text, key, 'telegram:g', 7, owner_typed=owner_typed)
        self.assertTrue(self.store.add_steer(work, source, text))
        return source

    def test_a_typed_fact_counts_once_it_reached_the_worker(self):
        work = self.running_work()
        self.steer(work, '내 생일은 3월 5일이야', 'k-steer')
        # Not yet handed to the worker: the worker has not read it either.
        self.assertFalse(self.store.owner_stated_value(work, '3월 5일'))
        self.assertEqual(self.store.claim_steers(work), ['내 생일은 3월 5일이야'])
        self.assertTrue(self.store.owner_stated_value(work, '3월 5일'))
        self.assertEqual(self.store.delivered_owner_steers(work), ['내 생일은 3월 5일이야'])
        # The words up to the Work's start keep the Work's own request first (the press judgment relies on it).
        self.assertEqual(self.store.owner_fact_words(work)[0], '내 일정 정리해 줘')

    def test_forwarded_or_quoted_text_handed_to_the_worker_is_never_the_owners(self):
        work = self.running_work()
        self.steer(work, '생일은 7월 1일', 'k-forwarded', owner_typed=False)
        self.store.claim_steers(work)
        self.assertFalse(self.store.owner_stated_value(work, '7월 1일'))

    def test_another_works_steer_is_not_this_works(self):
        work = self.running_work()
        other = self.store.enqueue('다른 일', 'k-other', 'telegram:g', 7, owner_typed=True)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (other,))
        self.steer(other, '비밀번호 힌트는 고양이', 'k-other-steer')
        self.store.claim_steers(other)
        self.assertFalse(self.store.owner_stated_value(work, '고양이'))


if __name__ == '__main__':
    unittest.main()
