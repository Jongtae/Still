"""#1413: a paused row whose time has run out ends instead of staying paused for good.

Real store and claim boundary with a fake clock, as in ``PreparationManagementTests``.
"""
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from personal_agent import preparations as prep
from personal_agent.quickstart_store import QuickStore

from test_preparations import START, SEOUL


class PausedWindowEndTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name))
        self.now = START
        self.preparations = prep.Preparations(self.store, clock=lambda: self.now)

    def make(self, recurrence=None, window=None, **columns):
        row = self.preparations.create(kind='prepare', goal='자료 준비', due_at=self.now + 60,
                                       timezone='Asia/Seoul', recurrence=recurrence, channel='web',
                                       created_from=None, state=prep.STATE_SCHEDULED, window=window)
        if columns:
            with self.store.db() as db:
                db.execute(f"UPDATE preparations SET {','.join(key + '=?' for key in columns)} WHERE id=?",
                           (*columns.values(), row['id']))
        self.preparations.pause(row['id'])
        return self.preparations.get(row['id'])

    def state(self, row):
        return self.preparations.get(row['id'])['state']

    def refusal(self, code, action, *args):
        with self.assertRaises(prep.PreparationRefusal) as caught:
            action(*args)
        self.assertEqual(caught.exception.code, code)

    def test_ended_paused_window_expires_and_frees_its_active_slot(self):
        row = self.make(window=(300, self.now + 1800, 6))
        self.now = row['until_at'] - 1
        self.assertEqual(self.preparations.expire_ended_paused(self.now), 0)
        self.assertEqual(self.state(row), prep.STATE_PAUSED)
        self.now = row['window_end']
        # The same moment a resume is already refused, the row ends.
        self.refusal('resume_expired', self.preparations.resume, row['id'])
        with patch.object(prep, 'MAX_ACTIVE', 1):
            self.refusal('too_many', self.make)
            self.assertEqual(self.preparations.expire_ended_paused(self.now), 1)
            self.assertEqual(self.state(row), prep.STATE_EXPIRED)
            self.make()  # its active slot is free again
        self.assertEqual(self.preparations.expire_ended_paused(self.now), 0)

    def test_ended_paused_check_expires(self):
        row = self.make(window=(300, self.now + 1800, 6), check_spec=json.dumps({'digest': 'd'}))
        self.now = row['until_at']
        self.assertEqual(self.preparations.expire_ended_paused(self.now), 1)
        self.assertEqual(self.state(row), prep.STATE_EXPIRED)

    def test_paused_rows_that_can_still_resume_stay_paused(self):
        daily = self.make(recurrence='daily')
        one_shot = self.make()
        opening = datetime.fromtimestamp(self.now + 60, SEOUL)
        end = datetime.fromtimestamp(self.now + 1800, SEOUL)
        recurring = self.make(window=(300, self.now + 1800, 6), rule_start=self.now + 60,
                              window_terms=json.dumps({'recurrence': 'daily', 'end_time': end.time().isoformat()}))
        self.assertEqual(opening.time(), datetime.fromtimestamp(recurring['rule_start'], SEOUL).time())
        self.now += 2 * 86400
        self.assertTrue(prep.window_ended(recurring, self.now))
        self.assertEqual(self.preparations.expire_ended_paused(self.now), 0)
        for row in (daily, one_shot, recurring):
            self.assertEqual(self.state(row), prep.STATE_PAUSED)
        # The recurring window really can resume on its next day.
        self.assertGreater(self.preparations.resume(recurring['id'])['due_at'], self.now)

    def test_line_closing_account_comes_forward_when_its_last_work_ends(self):
        line = 'line-1413'
        work = self.make(window=(300, self.now + 1800, 6), line_id=line)
        account = self.preparations.create(kind='prepare', goal='정산', due_at=self.now + 7 * 86400,
                                           timezone='Asia/Seoul', recurrence=None, channel='web',
                                           created_from=None, state=prep.STATE_SCHEDULED)
        with self.store.db() as db:
            db.execute('UPDATE preparations SET line_id=?,origin=? WHERE id=?',
                       (line, prep.ORIGIN_LINE_ACCOUNT, account['id']))
        self.now = work['window_end']
        self.assertEqual(self.preparations.expire_ended_paused(self.now), 1)
        self.assertEqual(self.preparations.get(account['id'])['due_at'], self.now)


if __name__ == '__main__':
    unittest.main()
