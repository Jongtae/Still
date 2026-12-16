"""#1951: what the owner types into a running Work counts as their request, like the message that opened it.

Evidence class: model-free, fixture transports, as ``test_line_terms_1838``.  No live model or provider is contacted.
"""
import time

from personal_agent import line_terms as lt
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.messages import msg
from personal_agent.decision import OUTCOME_DECIDED, BinaryDecision, FixtureDecisionEngine, fixture_confidence

from test_line_terms_1838 import _TermsCase
from test_preparations import CHAT

OPENING = '오늘 작업을 다시 시작해 줘'
CONFIRM = '그 운용안으로 확정하고 마감 정리도 다시 예약해 줘'


class MidWorkWordsTests(_TermsCase):
    def running(self, text=OPENING):
        with self.store.db() as db:
            channel = db.execute("SELECT channel FROM jobs WHERE channel LIKE 'telegram%' LIMIT 1").fetchone()[0]
        work = self.store.enqueue(text, f'open-{text}', channel, str(CHAT), owner_typed=True, owner_words=True)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        self.channel = channel
        return self.store.job(work)

    def add(self, work, text=CONFIRM, *, owner_typed=True, owner_words=True, deliver=True):
        source = self.store.enqueue(text, f'add-{text}', self.channel, str(CHAT), owner_typed=owner_typed, owner_words=owner_words)
        with self.store.db() as db:
            db.execute('UPDATE jobs SET source_at=created WHERE id=?', (source,))
        self.assertTrue(self.store.add_steer(work['id'], source, text))
        if deliver:
            self.assertEqual(self.store.claim_steers(work['id']), [text])
        return source

    def drafted(self):
        brief, _work = self.open_line()
        before = time.time()
        self.draft(brief['line_id'])
        self.offer(1)
        work = self.running()
        with self.store.db() as db:  # it began before the offer was shown
            db.execute('UPDATE jobs SET created=?,source_at=? WHERE id=?', (before, before, work['id']))
        return brief['line_id'], self.store.job(work['id'])

    def confirm(self, line, work):
        return self.service.line_handler(work)({'action': 'confirm_terms', 'line': line, 'terms_version': '1'})

    def test_only_the_owners_delivered_messages_join_the_request(self):
        self.open_line()
        work = self.running()
        self.assertEqual(self.service.owner_request_words(work), OPENING)
        self.add(work, '아직 전달 전', deliver=False)
        self.assertEqual(self.service.owner_request_words(work), OPENING)
        self.store.claim_steers(work['id'])
        self.add(work, '전달된 다른 글', owner_typed=False)
        self.assertEqual(self.service.owner_request_words(work), OPENING + '\n아직 전달 전')

    def test_words_added_after_the_offer_confirm_it_and_only_those_are_judged(self):
        line, work = self.drafted()
        engine = self.use_judge(True)
        with self.assertRaises(ToolError):
            self.confirm(line, work)  # the opening message came before the offer
        self.assertEqual(engine.seen, [])
        self.add(work)
        self.assertEqual(self.confirm(line, work)['terms_state'], lt.RUNNING)
        [context] = [item[1] for item in engine.asked if item[0] == 'structured' and item[1].purpose == 'offer-accepted']
        self.assertEqual(context.facts['owner_message'], CONFIRM)

    def test_added_words_the_judgment_reads_as_no_confirm_nothing(self):
        line, work = self.drafted()
        self.use_judge(False)
        self.add(work, '나중에 볼게')
        with self.assertRaises(ToolError):
            self.confirm(line, work)
        self.assertIsNone(self.status(line)['running'])

    def schedule(self, work, line, goal):
        return self.service.preparation_scheduler(work, '')({
            'kind': 'prepare', 'goal': goal, 'offer': '마감에 정리해 드려요.', 'line': line, 'delivery': 'when_needed',
            'due': self.due_iso(3600), 'recurrence': 'none'})

    def asks(self, *wanted):
        """The owner asked for a schedule only where the words judged carry one of ``wanted``."""
        def answer(context, proposition):
            if context.purpose == 'goal-reached':
                return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence())
            return None
        engine = FixtureDecisionEngine(judge=answer)
        self.service.use_decision_engine(self.owner_acts(engine))
        from unittest.mock import patch
        from personal_agent import preparations_service as ps
        words_seen = self.words_seen = []

        class Authority:
            REQUEST, LINE, COMMAND = 'request', 'line', 'command'

            def __init__(self, _judge, words, *_args):
                self.words = words
                self.asked = {}
                words_seen.append(words)

            def ask(self, key, proposed):
                self.asked[key] = proposed

            def yes(self, key):
                return key == self.REQUEST and any(word in self.words or word in self.asked.get(key, '') for word in wanted)

            def answer(self, key):
                from types import SimpleNamespace
                return SimpleNamespace(outcome='no', value=None)
        patcher = patch.object(ps, 'SchedulingAuthority', Authority)
        patcher.start()
        self.addCleanup(patcher.stop)

    def declined_piece(self, line, goal='마감 정리'):
        row = self.service.preparations.create(
            kind='prepare', goal=goal, due_at=self.now + 600, timezone='UTC', recurrence=None, channel='web',
            created_from=None, state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK, line_id=line)
        self.service.cancel_preparation(row['id'])
        return goal

    def test_words_added_to_a_running_work_ask_for_a_cancelled_schedule_again(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        goal = self.declined_piece(line)
        work = self.running()
        self.asks('마감 정리도 다시')
        with self.assertRaises(ToolError) as refused:
            self.schedule(work, line, goal)
        self.assertEqual(refused.exception.code, 'declined_before')
        self.add(work)
        self.assertEqual(self.schedule(work, line, goal)['accepted_by'], prep.ACCEPTED_OWNER_REQUEST)

    def test_a_piece_of_line_work_the_owner_asked_for_here_is_not_a_declined_proposal(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        goal = self.declined_piece(line)
        work = self.running()
        self.asks('본 작업')  # only the main work is judged as asked for
        with self.assertRaises(ToolError) as refused:
            self.schedule(work, line, goal)
        self.assertEqual(refused.exception.code, 'declined_before')
        self.assertEqual(self.schedule(work, line, '본 작업 점검')['accepted_by'], prep.ACCEPTED_OWNER_REQUEST)
        self.assertEqual(self.schedule(work, line, goal)['accepted_by'], prep.ACCEPTED_OWNER_WORK)

    def restarts(self, work, owner_request=lambda summary: True):
        tools = self.service.settings_orchestrator.work_tools('local-owner', self.channel, work['id'],
                                                              owner_request=owner_request)
        return lambda row: tools('settings_change', {'category': 'preparations', 'setting': 'restore', 'value': row['id']})

    def record(self, work, row, **evidence):
        """The bridge's own record of an applied restore."""
        import json
        detail = json.dumps({'evidence': {'category': 'preparations', 'setting': 'restore', 'after': row['id'],
                                          'applied': True, **evidence}})
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (work['id'], 'settings_change', 'succeeded', detail, self.now))

    def cancelled(self, line, goal):
        row = self.service.preparations.create(
            kind='prepare', goal=goal, due_at=self.now + 3600, timezone='UTC', recurrence=None, channel='web',
            created_from=None, state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
        self.service.cancel_preparation(row['id'])
        return row

    def test_restarted_line_work_lets_its_companion_piece_through(self):
        """#2012: the closing step beside a schedule the owner restarted is not a declined proposal."""
        brief, _work = self.open_line()
        line = brief['line_id']
        row, goal = self.cancelled(line, '본 작업'), self.declined_piece(line)
        work = self.running()
        self.asks('없는 말')
        for unsettled in ({'applied': False}, {'setting': 'cancel'}, {'after': 'other'}):
            self.record(work, row, **unsettled)
            with self.assertRaises(ToolError) as refused:
                self.schedule(work, line, goal)
            self.assertEqual(refused.exception.code, 'declined_before')
        self.record(work, row)
        self.assertEqual(self.schedule(work, line, goal)['accepted_by'], prep.ACCEPTED_OWNER_WORK)

    def test_a_restart_shows_the_instruction_it_will_run(self):
        """#2012: a wait the AI once wrote into the row is seen when the owner restarts it."""
        brief, _work = self.open_line()
        row = self.cancelled(brief['line_id'], '새 조건 확정 전 주문 보류')
        work = self.running()
        result = self.restarts(work)(row)
        self.assertTrue(result['applied'])
        self.assertIn('새 조건 확정 전 주문 보류', result['next_step'])
        self.assertIn('replaces: ' + row['id'], result['next_step'])
        self.assertEqual(self.service.preparations.get(row['id'])['state'], prep.STATE_SCHEDULED)

    def test_a_schedule_set_up_beside_a_waiting_draft_is_told_it_does_not_wait(self):
        """#2016: an instruction copied from an old note is corrected while it is being set up."""
        line, work = self.drafted()
        self.asks('본 작업')
        beside = self.schedule(work, line, '본 작업 점검')
        self.assertTrue(beside['scheduled'])
        self.assertIn(msg('lines.schedule_beside_draft', version=1, id=beside['preparation_id']), beside['next_step'])

    def test_a_schedule_without_a_waiting_draft_is_not_told_about_one(self):
        brief, _work = self.open_line()
        work = self.running()
        self.asks('본 작업')
        alone = self.schedule(work, brief['line_id'], '본 작업 점검')
        self.assertTrue(alone['scheduled'])
        self.assertNotIn(msg('lines.schedule_beside_draft', version=1, id=alone['preparation_id']), alone['next_step'])
