"""#1688 (#1619 R6a): a frequent commanded ``send`` run reaches the owner when it matters, not every slot.

Under ``STILL_FREQUENT_NOTIFY_JUDGMENT`` the run goes through the existing ``when_needed`` notify judgment; a run
that placed an effect, waits for the owner, falls at a promised report time or is the window's last run is
delivered by code whatever the judgment says (the fake judge here always answers "hold").
"""
import json
import os
from datetime import datetime
from unittest import mock

from personal_agent import preparations as prep
from personal_agent import preparations_service as ps
from personal_agent import work_status as ws
from test_preparations import SEOUL, _WatchCase, watch_engine

SWITCH = ps.FREQUENT_NOTIFY_JUDGMENT


class FrequentSendRuns(_WatchCase):
    def setUp(self):
        super().setUp()
        self.judge = watch_engine([False] * 30)  # "hold" on every asked run
        self.service.use_decision_engine(self.judge)

    def switch(self, mode):
        patcher = mock.patch.dict(os.environ, {SWITCH: mode})
        patcher.start()
        self.addCleanup(patcher.stop)

    def notifications(self):
        return [text for text in self.texts() if '\n\n지켜보던 일: ' in text]

    def run_slot(self, answer, before_settle=None):
        row = self.service.preparations.get(self.watched['id'])
        self.now = max(self.now, row['due_at']) + 1
        self.assertTrue(self.tick())
        self.script = [{'content': answer}] * 2
        self.assertTrue(self.service.run_one())
        self.service.deliver_one()
        if before_settle:
            with self.store.db() as db:
                before_settle(db, self.service.preparations.get(self.watched['id'])['last_run_job_id'])
        self.assertTrue(self.tick())
        self.service.deliver_notification()
        return self.service.preparations.get(self.watched['id'])

    def test_off_leaves_every_run_delivered_without_a_judgment(self):
        self.switch('off')
        self.watched = self.watch(delivery=None)
        for index in range(3):
            self.run_slot(f'변화가 없어요 {index}')
        self.assertEqual(self.watch_asks(), [])
        self.assertEqual(sum('변화가 없어요' in text for text in self.texts()), 3)
        self.assertEqual(self.notifications(), [])

    def test_on_holds_a_no_change_run_the_judgment_holds(self):
        self.switch('on')
        self.watched = self.watch(delivery=None)
        row = self.run_slot('변화가 없어요.')
        self.assertEqual((row['last_decision'], row['last_decision_reason']),
                         (prep.DECISION_QUIET, prep.REASON_JUDGED_NOT_NEEDED))
        self.assertEqual(len(self.watch_asks()), 1)
        self.assertFalse(any('변화가 없어요' in text for text in self.texts()))
        # The run is kept in Still: its Work is local and its result stays there.
        job = self.store.job(row['last_run_job_id'])
        self.assertEqual(job['channel'], 'web')

    def test_on_delivers_an_effect_run_and_an_owner_waiting_run_whatever_the_judgment_says(self):
        self.switch('on')
        self.watched = self.watch(delivery=None)

        def placed(db, work_id):
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (work_id, 'api_dispatch', 'observed', json.dumps({'evidence': {'effect': 'payment'}}), self.now))

        def waiting(db, work_id):
            db.execute('UPDATE jobs SET goal_outcome=? WHERE id=?', (ws.GOAL_OWNER_NEEDED, work_id))

        row = self.run_slot('확인이 필요해요.', waiting)
        self.assertEqual((row['last_decision'], row['last_decision_reason']),
                         (prep.DECISION_NOTIFY, prep.REASON_OWNER_WAITING))
        row = self.run_slot('주문을 넣었어요.', placed)
        self.assertEqual((row['last_decision'], row['last_decision_reason']),
                         (prep.DECISION_NOTIFY, prep.REASON_EFFECT_PLACED))
        self.assertEqual(self.watch_asks(), [])
        self.assertEqual(len(self.notifications()), 2)

    def test_on_delivers_a_promised_report_and_the_windows_last_run(self):
        self.switch('on')
        self.watched = self.watch(delivery=None, runs=3)
        with self.store.db() as db:
            # A promised report every 10 minutes (the schedule field ``window_report_reason`` reads).
            db.execute('UPDATE preparations SET window_terms=? WHERE id=?',
                       (json.dumps({'report_seconds': 600}), self.watched['id']))
        reasons = [self.run_slot(f'변화가 없어요 {index}')['last_decision_reason'] for index in range(3)]
        # 1st: judged and held; 2nd (10 minutes in): the promised report; 3rd: the window's last run.
        self.assertEqual(reasons, [prep.REASON_JUDGED_NOT_NEEDED, prep.REASON_PROMISED_REPORT,
                                   prep.REASON_WINDOW_CLOSED])
        self.assertEqual(len(self.watch_asks()), 1)
        self.assertEqual(len(self.notifications()), 2)

    def test_a_slow_or_uncommanded_row_is_not_judged(self):
        self.switch('on')
        self.watched = self.watch(delivery=None)
        row = self.service.preparations.get(self.watched['id'])
        self.assertTrue(prep.frequent_send_row(row))
        self.assertFalse(prep.frequent_send_row({**row, 'every_seconds': prep.PLAN_EXECUTE_SECONDS + 60}))
        self.assertFalse(prep.frequent_send_row({**row, 'accepted_by': prep.ACCEPTED_DREAM}))
        # #1617: a row the owner asked for is commanded whether or not it was entrusted with payment.
        for asked in (prep.ACCEPTED_OWNER_REQUEST, prep.ACCEPTED_OWNER_STEER, prep.ACCEPTED_LINE_PIECE_ASKED):
            self.assertTrue(prep.frequent_send_row({**row, 'accepted_by': asked}))
        self.assertFalse(prep.frequent_send_row({**row, 'delivery_mode': prep.DELIVERY_WHEN_NEEDED}))
        self.assertFalse(prep.frequent_send_row({**row, 'channel': prep.CHANNEL_WEB}))

    def test_the_decision_made_at_start_holds_when_the_switch_turns_off(self):
        self.switch('on')
        self.watched = self.watch(delivery=None)
        row = self.service.preparations.get(self.watched['id'])
        self.now = max(self.now, row['due_at']) + 1
        self.assertTrue(self.tick())
        os.environ[SWITCH] = 'off'
        self.script = [{'content': '변화가 없어요.'}] * 2
        self.assertTrue(self.service.run_one())
        self.service.deliver_one()
        self.assertTrue(self.tick())
        row = self.service.preparations.get(self.watched['id'])
        self.assertEqual(row['last_decision_reason'], prep.REASON_JUDGED_NOT_NEEDED)
        self.assertFalse(any('변화가 없어요' in text for text in self.texts()))


def test_alternate_follows_the_kst_date_parity():
    even = datetime(2026, 12, 8, 12, tzinfo=SEOUL).timestamp()
    odd = datetime(2026, 12, 9, 12, tzinfo=SEOUL).timestamp()
    env = {SWITCH: 'alternate'}
    assert ps.frequent_notify_judgment_on(even, env) and not ps.frequent_notify_judgment_on(odd, env)
    assert ps.frequent_notify_judgment_on(odd, {SWITCH: 'on'})
    assert not ps.frequent_notify_judgment_on(even, {}) and not ps.frequent_notify_judgment_on(even, {SWITCH: 'x'})
    # The line-task switch keeps its own name and behaviour.
    assert ps.line_task_judgment_on(even, {ps.LINE_TASK_JUDGMENT: 'alternate'})
    assert not ps.line_task_judgment_on(even, env)
