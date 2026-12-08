"""#1647: a relative day written before local midnight keeps its date when read after it.

Unit tests over pure helpers and a temporary QuickStore with an injected clock (Asia/Seoul).
No model, network or device is contacted.  Evidence class: unit test.
"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from personal_agent.context_observations import ContextObservations
from personal_agent.conversation_projection import WRITTEN_NOTE, context_message
from personal_agent.current_context import (CLOCK_LEGEND, WRITTEN_LEGEND, CurrentContext, render,
                                            without_moving_clock, written_local_time)
from personal_agent.quickstart_store import QuickStore

SEOUL = ZoneInfo('Asia/Seoul')


def kst(*parts):
    return datetime(*parts, tzinfo=SEOUL).timestamp()


#: 2026-12-07 23:53 KST (a Monday), and moments around the next local midnight.
LATE = kst(2026, 12, 7, 23, 53)
JUST_BEFORE = kst(2026, 12, 7, 23, 59, 59)
MIDNIGHT = kst(2026, 12, 8, 0, 0)
AFTER = kst(2026, 12, 8, 0, 7)


class WrittenLocalTime(unittest.TestCase):
    def test_same_local_date_adds_nothing(self):
        self.assertEqual(written_local_time(LATE, SEOUL, JUST_BEFORE), '')
        self.assertEqual(written_local_time(MIDNIGHT, SEOUL, AFTER), '')

    def test_the_first_minute_after_local_midnight_is_a_new_day(self):
        self.assertEqual(written_local_time(LATE, SEOUL, MIDNIGHT), '2026-12-07T23:53+09:00 Mon')
        self.assertEqual(written_local_time(LATE, SEOUL, AFTER), '2026-12-07T23:53+09:00 Mon')

    def test_the_boundary_is_local_not_utc(self):
        # 23:53 KST is 14:53Z and 00:07 KST is 15:07Z: one UTC date, two local dates.
        self.assertEqual(datetime.fromtimestamp(LATE, ZoneInfo("UTC")).date(), datetime.fromtimestamp(AFTER, ZoneInfo("UTC")).date())
        self.assertTrue(written_local_time(LATE, SEOUL, AFTER))
        # 08:30 and 09:30 KST straddle 00:00Z: two UTC dates, one local date.
        self.assertEqual(written_local_time(kst(2026, 12, 8, 8, 30), SEOUL, kst(2026, 12, 8, 9, 30)), '')

    def test_an_earlier_day_session_still_names_its_date(self):
        self.assertEqual(written_local_time(kst(2026, 12, 6, 22, 0), SEOUL, AFTER), '2026-12-06T22:00+09:00 Sun')

    def test_no_zone_or_no_time_adds_nothing(self):
        self.assertEqual(written_local_time(LATE, None, AFTER), '')
        self.assertEqual(written_local_time(None, SEOUL, AFTER), '')
        self.assertEqual(written_local_time('not a time', SEOUL, AFTER), '')


class WorkerHistory(unittest.TestCase):
    """The worker's history (context_message) carries the written time only across a local date change."""

    def row(self, role='user', created=LATE, **extra):
        return {'role': role, 'content': '내일 오전 9시에 삼성전자 시가 확인해줘', 'created': created, **extra}

    def test_a_tomorrow_written_before_midnight_is_dated_when_read_after_it(self):
        message = context_message(self.row(), tz=SEOUL, now=AFTER)
        self.assertEqual(message['content'].split('\n')[0],
                         WRITTEN_NOTE.format(written='2026-12-07T23:53+09:00 Mon'))
        self.assertTrue(message['content'].endswith('내일 오전 9시에 삼성전자 시가 확인해줘'), 'owner words stay verbatim')

    def test_the_current_message_is_dated_too(self):
        # A Work whose message was written at 23:53 and whose turn runs after 00:00.
        self.assertIn('2026-12-07T23:53', context_message(self.row(), current=True, tz=SEOUL, now=AFTER)['content'])

    def test_before_midnight_the_history_is_unchanged(self):
        plain = context_message(self.row())
        self.assertEqual(context_message(self.row(), tz=SEOUL, now=JUST_BEFORE), plain)
        self.assertEqual(plain['content'], '내일 오전 9시에 삼성전자 시가 확인해줘')

    def test_the_source_time_wins_over_the_stored_time(self):
        # A message sent at 23:58 and stored at 00:01 was written on the earlier day.
        message = context_message(self.row(created=kst(2026, 12, 8, 0, 1), source_at=kst(2026, 12, 7, 23, 58)),
                                  tz=SEOUL, now=AFTER)
        self.assertIn('2026-12-07T23:58', message['content'])

    def test_an_unknown_telegram_writing_time_is_not_replaced_by_receipt_time(self):
        row = self.row(created=kst(2026, 12, 7, 23, 50), channel='telegram')
        self.assertNotIn('local time', context_message(row, tz=SEOUL, now=AFTER)['content'])
        dated = context_message({**row, 'source_at': kst(2026, 12, 7, 23, 49)}, tz=SEOUL, now=AFTER)
        self.assertIn('2026-12-07T23:49', dated['content'])

    def test_assistant_turns_are_not_labelled(self):
        message = context_message(self.row(role='assistant'), tz=SEOUL, now=AFTER)
        self.assertNotIn('local time', message['content'])

    def test_without_a_zone_nothing_is_guessed(self):
        self.assertEqual(context_message(self.row(), tz=None, now=AFTER)['content'],
                         '내일 오전 9시에 삼성전자 시가 확인해줘')


class SnapshotAcrossMidnight(unittest.TestCase):
    """current_context tells a turn after midnight when its own message was written."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name) / 'state')
        self.now = LATE
        self.obs = ContextObservations(self.store, clock=lambda: self.now)
        self.context = CurrentContext(self.store, self.obs)
        # Context use stays off: the clock-only snapshot (#804) still carries the written time.
        self.obs.set_controls({'enabled': False, 'timezone': 'Asia/Seoul'})
        self.job = self.store.enqueue('내일 아침 장 시작 전에 알려줘', 'k1', 'web', None)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE jobs SET created=? WHERE id=?', (LATE, self.job))

    def test_same_day_snapshot_is_unchanged(self):
        self.now = JUST_BEFORE
        body = self.context.snapshot(self.job)
        self.assertNotIn('request_local_time', body)
        self.assertTrue(body['local_time'].startswith('2026-12-07T23:59+09:00'))
        self.assertTrue(render(body).startswith(CLOCK_LEGEND + '\n'))

    def test_after_midnight_the_snapshot_names_when_the_message_was_written(self):
        self.now = AFTER
        body = self.context.snapshot(self.job)
        self.assertTrue(body['local_time'].startswith('2026-12-08T00:07+09:00 Tue'))
        self.assertEqual(body['request_local_time'], '2026-12-07T23:53+09:00 Mon')
        text = render(body)
        self.assertTrue(text.startswith(CLOCK_LEGEND + ' ' + WRITTEN_LEGEND + '\n'))

    def test_the_written_time_does_not_move_with_the_clock(self):
        self.now = AFTER
        first = without_moving_clock(render(self.context.snapshot(self.job)))
        self.now = AFTER + 300
        self.assertEqual(without_moving_clock(render(self.context.snapshot(self.job))), first)

    def test_a_snapshot_without_a_work_has_no_written_time(self):
        self.now = AFTER
        self.assertNotIn('request_local_time', self.context.snapshot(None))

    def test_a_stored_transcript_row_carries_what_the_note_needs(self):
        # The worker history is built from store.history rows: their created/source_at reach the note.
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id) VALUES (?,?,?,?,?,?)',
                       ('user', '내일 아침 장 시작 전에 알려줘', 'web', LATE, None, self.job))
        [row] = self.store.history(through=self.job)
        message = context_message(row, current=True, tz=self.context.local_zone(), now=AFTER)
        self.assertTrue(message['content'].startswith(WRITTEN_NOTE.format(written='2026-12-07T23:53+09:00 Mon')))

    def test_a_message_queued_before_midnight_and_started_after_it_keeps_its_queue_date(self):
        # The transcript row is written when the Work starts (00:07); the Work was queued at 23:53.
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id) VALUES (?,?,?,?,?,?)',
                       ('user', '내일 아침 장 시작 전에 알려줘', 'web', AFTER, None, self.job))
        [row] = self.store.history(through=self.job)
        message = context_message(row, current=True, tz=self.context.local_zone(), now=AFTER)
        self.assertIn('2026-12-07T23:53', message['content'])

    def test_situation_turns_carry_their_date(self):
        self.obs.set_controls({'enabled': True, 'timezone': 'Asia/Seoul'})
        self.now = AFTER
        later = self.store.enqueue('9시 전에 알려줘', 'k2', 'web', None)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE jobs SET created=? WHERE id=?', (AFTER, later))
        [turn] = self.context.situation_turns(later)
        self.assertEqual(turn['local'], '2026-12-07 23:53 Mon')

    def test_a_telegram_turn_is_dated_by_its_source_date_or_not_at_all(self):
        self.obs.set_controls({'enabled': True, 'timezone': 'Asia/Seoul'})
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE jobs SET channel='telegram:g1', created=?, source_at=? WHERE id=?",
                       (kst(2026, 12, 8, 0, 1), kst(2026, 12, 7, 23, 53), self.job))
        self.now = AFTER
        later = self.store.enqueue('9시 전에 알려줘', 'k2', 'web', None)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE jobs SET created=? WHERE id=?', (AFTER, later))
        [turn] = self.context.situation_turns(later)
        self.assertEqual(turn['local'], '2026-12-07 23:53 Mon')
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('UPDATE jobs SET source_at=NULL WHERE id=?', (self.job,))
        [turn] = self.context.situation_turns(later)
        self.assertEqual(turn['local'], '', 'an unknown writing time is not replaced by receipt time')


if __name__ == '__main__':
    unittest.main()
