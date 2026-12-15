"""Message-bound reservation decisions using a scripted judgment and Telegram transport."""
import json
import time

from personal_agent import preparations as prep
from personal_agent.messages import msg
from personal_agent.owner_acts import KIND_RESERVATIONS
from personal_agent.quickstart_service import REACTION_EVENT

from owner_act_script import with_owner_acts
from test_preparations import CHAT, GENERATION, _Case


class ReplyReservations(_Case):
    def setUp(self):
        super().setUp()
        self.verdict = 'decline'
        self.acts = []
        with_owner_acts(self.judge, lambda act, items: (items[0]['id'], self.verdict, ''), asked=self.acts)
        self.service.steer_spawn = lambda task: task()

    def reply(self, *reservations):
        work = self.receive('이 일정들을 잡아 주세요')
        rows = [self.service.preparations.create(
            kind='prepare', goal=goal, title=goal, due_at=self.now + 3600 + index, timezone='Asia/Seoul',
            recurrence=None, channel=prep.CHANNEL_TELEGRAM, created_from=work,
            state=prep.STATE_SCHEDULED, accepted_by=accepted_by)
            for index, (goal, accepted_by) in enumerate(reservations)]
        self.service.deliver_one()
        return (work, self.service.telegram_turns.get(work)['reply_message_id'],
                [self.service.preparations.get(row['id']) for row in rows])

    def react(self, message_id):
        # Identical reaction in all cases. Only the judgment changes.
        return self.service.ingest_reaction({
            'chat': {'type': 'private', 'id': CHAT}, 'user': {'id': CHAT}, 'message_id': message_id,
            'new_reaction': [{'type': 'emoji', 'emoji': '🧩'}],
        }, GENERATION)

    def observations(self, work):
        with self.store.db() as db:
            events = db.execute('SELECT detail FROM tool_events WHERE job_id=? AND tool=?', (work, REACTION_EVENT))
            review = db.execute("SELECT reason FROM owner_model_upkeep WHERE job_id=? AND kind='self-review'",
                                (work,)).fetchone()
            return [json.loads(row['detail']) for row in events], review['reason'] if review else None

    def assert_observed(self, work, review=None):
        self.assertEqual(self.observations(work), ([{'emoji': ['🧩'], 'on': 'answer'}], review))

    def test_decline_cancels_only_the_target_replies_reservations(self):
        work, message_id, rows = self.reply(
            ('아침 준비', prep.ACCEPTED_OWNER_REQUEST), ('오후 준비', prep.ACCEPTED_OWNER_WORK),
            ('저녁 준비', prep.ACCEPTED_OWNER_STEER), ('주간 준비', prep.ACCEPTED_LINE_INHERIT),
            ('별도 제안', prep.ACCEPTED_DREAM))
        _, _, [other] = self.reply(('다른 답변의 일정', prep.ACCEPTED_OWNER_REQUEST))
        with self.store.db() as db:
            # Existing cancellation follows lineage by default. The reply must stay scoped to its own rows.
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (other['id'], 'preparation_lineage', 'replaced', json.dumps({'replaces': rows[0]['id']}), self.now))
        sent = len(self.sends())

        self.assertEqual(self.react(message_id), 'owner_act')
        act, [item], target = self.acts[0]
        self.assertEqual((act, item['kind']), ('reaction: 🧩', KIND_RESERVATIONS))
        self.assertIn('a reaction on', target)
        for row in rows[:-1]:
            self.assertIn(row['title_text'], item['text'])
            self.assertEqual(self.service.preparations.get(row['id'])['state'], prep.STATE_CANCELLED)
        for row in (rows[-1], other):
            self.assertNotIn(row['title_text'], item['text'])
            self.assertEqual(self.service.preparations.get(row['id'])['state'], prep.STATE_SCHEDULED)
        self.assertEqual(self.texts()[sent:], [msg('notice.reply_reservations_cancelled')])
        self.assert_observed(work)

    def test_approve_keeps_the_rows_and_sends_nothing(self):
        self.verdict = 'approve'
        work, message_id, [row] = self.reply(('아침 준비', prep.ACCEPTED_OWNER_REQUEST))
        sent = len(self.sends())
        self.assertEqual(self.react(message_id), 'owner_act')
        self.assertEqual(self.service.preparations.get(row['id']), row)
        self.assertEqual(len(self.sends()), sent)
        self.assert_observed(work, 'reaction')

    def test_unrelated_reaction_still_queues_self_review(self):
        self.verdict = 'unrelated'
        work, message_id, [row] = self.reply(('아침 준비', prep.ACCEPTED_OWNER_REQUEST))
        sent = len(self.sends())
        self.assertEqual(self.react(message_id), 'owner_act')
        self.assertEqual(self.service.preparations.get(row['id']), row)
        self.assertEqual(len(self.sends()), sent)
        self.assert_observed(work, 'reaction')

    def test_plain_reply_reaction_still_goes_directly_to_self_review(self):
        self.reply(('다른 답변의 일정', prep.ACCEPTED_OWNER_REQUEST))
        work, message_id, _ = self.reply()
        self.assertEqual(self.react(message_id), 'answer')
        self.assertEqual(self.acts, [])
        self.assert_observed(work, 'reaction')

    def test_typed_decline_answers_only_when_it_replies_to_the_message(self):
        _, message_id, [row] = self.reply(('아침 준비', prep.ACCEPTED_OWNER_REQUEST))
        self.receive('그 일정은 빼 주세요')
        self.assertEqual(self.acts, [])
        self.assertEqual(self.service.preparations.get(row['id']), row)
        self.service.deliver_one()

        self.receive('그 일정은 빼 주세요', date=int(time.time()), reply_to_message={'message_id': message_id})
        self.assertIn('a reply to', self.acts[0][2])
        self.assertEqual(self.service.preparations.get(row['id'])['state'], prep.STATE_CANCELLED)
        self.service.deliver_one()
        self.assertEqual(self.texts()[-1], msg('notice.reply_reservations_cancelled'))

    def test_typed_approve_sends_nothing(self):
        self.verdict = 'approve'
        _, message_id, [row] = self.reply(('아침 준비', prep.ACCEPTED_OWNER_REQUEST))
        sent = len(self.sends())
        reactions = len([body for method, body in self.telegram if method == 'setMessageReaction'])
        self.receive('그대로 진행해 주세요', date=int(time.time()), reply_to_message={'message_id': message_id})
        self.assertIn('a reply to', self.acts[0][2])
        self.service.deliver_one()
        self.assertEqual(self.service.preparations.get(row['id']), row)
        self.assertEqual(len(self.sends()), sent)
        # No reply goes out, so the waiting reaction is cleared and no presence state is kept.
        with self.store.db() as db:
            act = db.execute('SELECT id FROM jobs ORDER BY created DESC, rowid DESC LIMIT 1').fetchone()['id']
        self.assertNotIn(act, self.service.presence)
        cleared = [body for method, body in self.telegram if method == 'setMessageReaction'][reactions:]
        self.assertTrue(cleared, 'the waiting reaction was shown and then cleared')
        self.assertEqual(cleared[-1].get('reaction'), [])
