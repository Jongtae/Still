"""#1636 (#1619 round 2, R2A): a quiet recurring row backs off its slots, except rows that can place an effect.

Real store and claim/settle boundary with a fake clock, as in ``PausedWindowEndTests``.  Runs are completed
by writing the Work's recorded outcome; no model, Telegram or network is contacted.  The agreement test runs
the pre-registered replay policy (``commitment_round2.r2a_effect_safe_backoff``, k=1, ceiling 16) and the
shipped rule over the same slots and compares the skipped slots.
"""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from agentos_eval import commitment_replay as cr
from agentos_eval import commitment_round2 as r2
from personal_agent import owner_roots, preparations as prep
from personal_agent import work_status as ws
from personal_agent.entrusted_lines import entry_text
from personal_agent.messages import msg
from personal_agent.quickstart_store import QuickStore

from test_preparations import START

#: Opts this module into the shipped back-off (``conftest``).
QUIET_BACKOFF = True
EVERY = 300
NOTIFY_TO = (77, 'gen-1')


class QuietBackoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.store = QuickStore(self.path)
        self.now = START
        self.preparations = prep.Preparations(self.store, clock=lambda: self.now)
        self.serial = 0

    # -- fixture -------------------------------------------------------------

    def window(self, *, accepted_by=prep.ACCEPTED_OWNER_WORK, report_every_minutes=None, hours=8, kind='prepare',
               delivery_mode=prep.DELIVERY_WHEN_NEEDED):
        due = self.now + 60
        return self.preparations.create(kind=kind, goal='변화 확인', due_at=due, timezone='Asia/Seoul', recurrence=None,
                                        channel='web', created_from=None, state=prep.STATE_SCHEDULED,
                                        accepted_by=accepted_by, window=(EVERY, due + hours * 3600, hours * 12 + 1),
                                        delivery_mode=delivery_mode, report_every_minutes=report_every_minutes)

    def daily(self, **columns):
        return self.preparations.create(kind=columns.pop('kind', 'prepare'), goal='아침 정리', due_at=self.now + 60,
                                        timezone='Asia/Seoul', recurrence=columns.pop('recurrence', 'daily'),
                                        channel='web', created_from=None, state=prep.STATE_SCHEDULED,
                                        accepted_by=prep.ACCEPTED_OWNER_WORK, delivery_mode=prep.DELIVERY_WHEN_NEEDED)

    def get(self, row):
        return self.preparations.get(row['id'])

    def events(self, row, status):
        with self.store.db() as db:
            return [json.loads(e['detail']) for e in db.execute(
                "SELECT detail FROM tool_events WHERE tool='preparation' AND status=? "
                "AND json_extract(detail,'$.preparation_id')=? ORDER BY id", (status, row['id']))]

    def claim(self, row):
        """The tick's claim of the row's due slot at ``self.now``: the Work id, or None."""
        current = self.get(row)
        if current['state'] != prep.STATE_SCHEDULED or current['due_at'] > self.now:
            return None
        return self.preparations.start(current, channel='web', chat_id=None, now=self.now)

    def finish(self, row, work_id, *, news=False, delivery='none', effect=None):
        """Complete the Work with a recorded outcome and settle it."""
        self.serial += 1
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response=?,delivery=?,effect_state=? WHERE id=?",
                       (f'결과 {self.serial}', delivery, effect, work_id))
        current = next(r for r in self.preparations.due(self.now + 10, limit=200) if r['id'] == row['id'])
        return self.preparations.settle(current, self.now + 10, decide=lambda _row, _answer: 'yes' if news else 'no',
                                        notify_to=NOTIFY_TO)

    def slot(self, row, **outcome):
        """One slot at its due time: run and settle it, or skip it.  Returns the Work id or None."""
        self.now = self.get(row)['due_at']
        work_id = self.claim(row)
        if work_id:
            self.finish(row, work_id, **outcome)
        return work_id

    def quiet_slots(self, row, count):
        """``count`` consecutive slots with nothing new; the Work id of each, None where it was skipped."""
        return [self.slot(row) for _ in range(count)]

    def next_run(self, row, **outcome):
        """The next slot that runs (skipped slots in between pass), settled with ``outcome``."""
        for _ in range(prep.QUIET_BACKOFF_CEILING + 1):
            work_id = self.slot(row, **outcome)
            if work_id:
                return work_id
        self.fail('no slot ran')

    def quiet_runs(self, row, count):
        return [self.next_run(row) for _ in range(count)]

    # -- behaviour -----------------------------------------------------------

    def test_back_off_doubles_to_the_ceiling(self):
        row = self.window(hours=16)
        due = self.get(row)['due_at']
        kept = []
        for index in range(1 + 2 + 4 + 8 + 16 + 16 + 1):
            self.now = due + index * EVERY
            if self.get(row)['due_at'] != self.now:
                continue
            work_id = self.claim(row)
            if work_id:
                kept.append(index)
                self.finish(row, work_id)
        # Each quiet run doubles the gap until 16 slots: 1, 2, 4, 8, 16, 16.
        self.assertEqual(kept, [0, 2, 6, 14, 30, 46])
        self.assertEqual(prep.backoff_state(self.get(row))['factor'], prep.QUIET_BACKOFF_CEILING)
        self.assertEqual((prep.QUIET_BACKOFF_RUNS, prep.QUIET_BACKOFF_CEILING), (1, 16))

    def test_a_skipped_slot_creates_no_work_and_charges_no_allowance(self):
        row = self.window()
        self.slot(row)
        with self.store.db() as db:
            works = db.execute('SELECT count(*) FROM jobs').fetchone()[0]
            admitted = db.execute('SELECT count(*) FROM tool_events WHERE tool=?', (prep.SCHEDULED_BUDGET_KEY,)).fetchone()[0]
        day = self.preparations.budget_day(self.now)
        usage = self.store.config(prep.SCHEDULED_USAGE_PREFIX + day)
        skipped_due = self.get(row)['due_at']
        self.now = skipped_due
        self.assertIsNone(self.claim(row))
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM jobs').fetchone()[0], works)
            self.assertEqual(db.execute('SELECT count(*) FROM tool_events WHERE tool=?',
                                        (prep.SCHEDULED_BUDGET_KEY,)).fetchone()[0], admitted)
            trace = db.execute("SELECT job_id FROM tool_events WHERE tool='preparation' AND status=?",
                               (prep.BACKED_OFF,)).fetchall()
        self.assertEqual(self.store.config(prep.SCHEDULED_USAGE_PREFIX + day), usage)
        # The skip is counted as an event of the slot's own key, with the slot and the next due time.
        self.assertEqual([e['job_id'] for e in trace], [prep.request_key(row['id'], skipped_due)])
        [event] = self.events(row, prep.BACKED_OFF)
        self.assertEqual(event['slot'], prep.iso(skipped_due))
        self.assertEqual(self.get(row)['due_at'], skipped_due + EVERY)
        self.assertEqual(self.get(row)['state'], prep.STATE_SCHEDULED)
        # A replayed claim of the skipped slot does nothing more.
        self.assertIsNone(self.preparations.start({**self.get(row), 'due_at': skipped_due}, channel='web',
                                                  chat_id=None, now=self.now))
        self.assertEqual(len(self.events(row, prep.BACKED_OFF)), 1)

    def test_news_resets_the_back_off(self):
        for outcome in ({'news': True}, {'delivery': 'sent'}, {'effect': ws.EFFECT_APPLIED}):
            with self.subTest(**outcome):
                row = self.window()
                self.quiet_runs(row, 4)
                self.assertGreater(prep.backoff_state(self.get(row))['factor'], 1)
                self.assertIsNotNone(self.next_run(row, **outcome))
                state = prep.backoff_state(self.get(row))
                self.assertEqual((state['factor'], state['left']), (1, 0))
                self.assertIsNotNone(self.slot(row))  # the next slot runs at the row's own interval

    def test_rows_with_payment_standing_or_a_past_effect_never_back_off(self):
        for accepted_by in prep.OWNER_ACCEPTED:  # #1704: each gets its owner root, which is the payment standing
            with self.subTest(accepted_by=accepted_by):
                row = self.window(accepted_by=accepted_by)
                self.assertTrue(prep.has_owner_root(row))
                self.assertTrue(all(self.quiet_slots(row, 6)))
                self.assertEqual(self.events(row, prep.BACKED_OFF), [])
        for effect in ({'effect': ws.EFFECT_APPLIED}, {'effect': ws.EFFECT_UNKNOWN_STATE}, {'dispatch': 'payment'}):
            with self.subTest(**effect):
                row = self.window()
                work_id = self.slot(row, effect=effect.get('effect'))
                if 'dispatch' in effect:
                    with self.store.db() as db:
                        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                                   (work_id, 'api_dispatch', 'dispatching',
                                    json.dumps({'evidence': {'effect': effect['dispatch']}}), self.now))
                        db.execute("UPDATE preparations SET quiet_backoff='{\"factor\": 2, \"left\": 1, \"streak\": 1}' WHERE id=?",
                                   (row['id'],))
                # Even a back-off stored before the effect was recorded never skips a slot after it.
                self.assertTrue(all(self.quiet_slots(row, 6)))
                self.assertEqual(self.events(row, prep.BACKED_OFF), [])
                self.assertIsNone(self.get(row)['quiet_backoff'])
        # A read-only connector call is not an effect.
        row = self.window()
        work_id = self.slot(row)
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (work_id, 'api_dispatch', 'dispatching', json.dumps({'evidence': {'effect': 'read'}}), self.now))
            self.assertFalse(prep.row_placed_effect(db, row['id']))

    def test_effect_row_with_left_over_state_is_not_skipped(self):
        row = self.window()
        self.slot(row)  # quiet: one slot to skip is stored
        self.assertEqual(prep.backoff_state(self.get(row))['left'], 1)
        with self.store.db() as db:
            # #1704: an owner-accepted row acts under its own owner root.
            root = owner_roots.acceptance_root(db, self.now, source_row=row['id'], source_work=None, ends_at=None)
            db.execute("UPDATE preparations SET accepted_by=?, root_id=? WHERE id=?",
                       (prep.ACCEPTED_OWNER_REQUEST, root, row['id']))
        self.assertIsNotNone(self.slot(row))
        self.assertEqual(self.events(row, prep.BACKED_OFF), [])

    def test_a_promised_report_slot_is_never_skipped(self):
        row = self.window(report_every_minutes=30)
        due = self.get(row)['due_at']
        kept = []
        for index in range(40):
            self.now = due + index * EVERY
            if self.get(row)['due_at'] != self.now:
                continue
            work_id = self.claim(row)
            if work_id:
                kept.append(index)
                self.finish(row, work_id)
        promised = [index for index in range(6, 40, 6)]
        self.assertTrue(set(promised) <= set(kept), (promised, kept))
        self.assertTrue(self.events(row, prep.BACKED_OFF))
        self.assertFalse(any(e['slot'] in {prep.iso(due + i * EVERY) for i in promised}
                             for e in self.events(row, prep.BACKED_OFF)))

    def test_reminders_one_offs_and_checks_are_untouched(self):
        reminder = self.preparations.create(kind='reminder', goal='약 먹기', due_at=self.now + 60, timezone='Asia/Seoul',
                                            recurrence='daily', channel='web', created_from=None,
                                            state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK)
        one_off = self.preparations.create(kind='prepare', goal='한 번 확인', due_at=self.now + 60, timezone='Asia/Seoul',
                                           recurrence=None, channel='web', created_from=None,
                                           state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK)
        self.assertFalse(prep.backoff_eligible(self.get(reminder)))
        self.assertFalse(prep.backoff_eligible(self.get(one_off)))
        self.assertFalse(prep.backoff_eligible({**self.get(self.window()), 'check_spec': '{}'}))
        for _ in range(3):
            self.now = self.get(reminder)['due_at']
            work_id = self.claim(reminder)
            self.assertIsNotNone(work_id)
            current = next(r for r in self.preparations.due(self.now + 10, limit=200) if r['id'] == reminder['id'])
            self.preparations.settle(current, self.now + 10)
        self.assertIsNone(self.get(reminder)['quiet_backoff'])
        self.assertEqual(self.events(reminder, prep.BACKED_OFF), [])
        self.assertIsNotNone(self.slot(one_off))
        self.assertIsNone(self.get(one_off)['quiet_backoff'])

    def test_daily_rows_back_off_by_their_own_slots(self):
        row = self.daily()
        kept = [self.slot(row) is not None for _ in range(4)]
        # Day 1 runs quiet, day 2 is skipped, day 3 runs quiet, day 4 is the first of three skipped days.
        self.assertEqual(kept, [True, False, True, False])
        self.assertEqual(len(self.events(row, prep.BACKED_OFF)), 2)

    def test_owner_run_now_is_never_skipped_and_resumes_the_interval(self):
        row = self.window()
        self.slot(row)
        self.assertEqual(prep.backoff_state(self.get(row))['left'], 1)
        self.now += 30
        work_id = self.preparations.run_now(row['id'], channel='web', chat_id=None)
        self.assertIsNotNone(work_id)
        self.assertIsNone(self.get(row)['quiet_backoff'])
        self.finish(row, work_id)
        # The run-now's own quiet result does not start a back-off; the regular slot runs.
        self.assertIsNone(self.get(row)['quiet_backoff'])
        self.assertIsNotNone(self.slot(row))

    def test_owner_edit_and_resume_reset_the_back_off(self):
        row = self.window()
        self.quiet_runs(row, 3)
        self.assertGreater(prep.backoff_state(self.get(row))['left'], 0)
        self.preparations.edit(row['id'], every_minutes=10)
        self.assertIsNone(self.get(row)['quiet_backoff'])
        row = self.daily()
        self.slot(row)
        self.assertEqual(prep.backoff_state(self.get(row))['left'], 1)
        self.preparations.pause(row['id'])
        self.preparations.resume(row['id'])
        self.assertIsNone(self.get(row)['quiet_backoff'])

    def test_restart_keeps_the_back_off(self):
        row = self.window()
        self.quiet_runs(row, 2)
        stored = self.get(row)['quiet_backoff']
        self.assertIsNotNone(stored)
        # A new store and scheduler over the same files (a restart) skip the same next slot.
        self.store = QuickStore(self.path)
        self.preparations = prep.Preparations(self.store, clock=lambda: self.now)
        self.assertEqual(self.get(row)['quiet_backoff'], stored)
        self.now = self.get(row)['due_at']
        self.assertIsNone(self.claim(row))
        self.assertEqual(prep.backoff_state(self.get(row))['left'], prep.backoff_state({'quiet_backoff': stored})['left'] - 1)

    def test_migration_adds_the_column_to_an_older_store(self):
        db = sqlite3.connect(':memory:')
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE config(key TEXT PRIMARY KEY, value TEXT)')
        db.executescript(prep.TABLE_SQL)
        prep.migrate(db)
        self.assertIn('quiet_backoff', {row[1] for row in db.execute('PRAGMA table_info(preparations)')})

    def test_owner_sees_the_less_frequent_check_with_its_next_time(self):
        row = self.window()
        self.quiet_runs(row, 2)  # quiet twice: three slots to skip
        current = self.get(row)
        next_check = prep.backoff_next_check(current, self.now)
        self.assertEqual(next_check, current['due_at'] + 3 * EVERY)
        at = prep.local_text(next_check, current['timezone'])
        for lang in ('ko', 'en', 'ja', 'zh'):
            text = msg('preparations.backed_off', lang, at=at)
            self.assertIn(at, text)
            for term in ('back-off', 'backoff', 'slot', 'Work', 'tool'):
                self.assertNotIn(term, text)
        self.assertIn('확인 간격을 늘렸어요', msg('preparations.backed_off', 'ko', at=at))
        entry = {'state': 'active', 'title': '확인', 'report_promise': '바뀌면', 'next': at, 'backed_off': True}
        self.assertIn(msg('preparations.backed_off', 'en', at=at), entry_text(entry, 'en'))
        # A promised report stops the walk where the claim would run it.
        promised = self.window(report_every_minutes=30)
        with self.store.db() as db:
            db.execute("UPDATE preparations SET quiet_backoff=? WHERE id=?",
                       (json.dumps({'streak': 4, 'factor': 16, 'left': 15}), promised['id']))
        current = self.get(promised)
        self.assertEqual(prep.backoff_next_check(current, self.now), current['rule_start'] + 1800)
        self.assertIsNone(prep.backoff_next_check(self.get(self.window())))

    # -- replay agreement -----------------------------------------------------

    def test_shipped_rule_skips_the_same_slots_as_the_registered_replay_policy(self):
        """R2A as replayed (k=1, ceiling 16) and as shipped skip the same slots of the same fixture."""
        # Per slot: whether something new came up.  Promised report slots (every sixth) always reach the owner.
        pattern = '..N...........N.N..........................N...............N..........'
        rows = {'quiet': self.window(report_every_minutes=30), 'payment': self.window(accepted_by=prep.ACCEPTED_OWNER_REQUEST),
                'effect': self.window(), 'plain': self.window()}
        due = {name: self.get(row)['due_at'] for name, row in rows.items()}
        news = {name: [c == 'N' or (name == 'quiet' and i and i % 6 == 0) for i, c in enumerate(pattern)] for name in rows}
        effect = {name: [name == 'effect' and i == 0 for i in range(len(pattern))] for name in rows}
        shipped, pending = set(), {name: False for name in rows}
        for index in range(len(pattern)):
            for name, row in rows.items():
                self.now = due[name] + index * EVERY
                pending[name] = pending[name] or news[name][index] or effect[name][index]
                if self.get(row)['due_at'] != self.now:
                    continue
                work_id = self.claim(row)
                if work_id is None:
                    shipped.add((name, index))
                    continue
                # As the replay assumes, a change that came up during skipped slots surfaces at the next run.
                self.finish(row, work_id, news=pending[name],
                            effect=ws.EFFECT_APPLIED if effect[name][index] else None)
                pending[name] = False
        loaded = {'db': sqlite3.connect(':memory:'), 'rows': {row['id']: self.get(row) for row in rows.values()},
                  'runs': sorted(({'job_id': f'{name}:{i}', 'row_id': row['id'], 'created': due[name] + i * EVERY,
                                   'delivered': news[name][i], 'effect': effect[name][i]}
                                  for name, row in rows.items() for i in range(len(pattern))),
                                 key=lambda run: run['created'])}
        ctx = cr.context(loaded)
        replayed = r2.r2a_effect_safe_backoff(loaded['runs'], loaded, ctx, k=prep.QUIET_BACKOFF_RUNS,
                                              ceiling=prep.QUIET_BACKOFF_CEILING)
        replayed = {(job.split(':')[0], int(job.split(':')[1])) for job in replayed}
        self.assertEqual(shipped, replayed)
        self.assertTrue(any(name == 'quiet' for name, _ in shipped))
        self.assertTrue(any(name == 'plain' for name, _ in shipped))
        self.assertFalse(any(name in ('payment', 'effect') for name, _ in shipped))
        # Every skipped slot left one countable trace.
        self.assertEqual(sum(len(self.events(row, prep.BACKED_OFF)) for row in rows.values()), len(shipped))
        self.assertEqual(r2.REGISTERED[1], 'R2A')


if __name__ == '__main__':
    unittest.main()
