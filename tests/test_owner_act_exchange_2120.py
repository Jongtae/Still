"""An owner's yes is read with the exchange it answers, and a lapsed approval is said to have lapsed (#2120)."""
import json
import time
import uuid

from personal_agent.owner_acts import KIND_SETTINGS, KIND_STEP, LAPSED_SHOWN_SECONDS
from test_owner_acts import CHAT, GENERATION, OwnerActCase


class Exchange(OwnerActCase):
    def contexts(self):
        """The facts of every owner-act question asked from now on."""
        seen, inner = [], self.judge.structured

        def structured(context, question, schema, valid=None):
            if context.purpose == 'owner-act':
                seen.append(dict(context.facts))
            return inner(context, question, schema, valid)
        self.judge.structured = structured
        return seen

    def test_a_typed_act_is_read_with_what_was_said_just_before_and_a_bound_one_is_not(self):
        shown = self.offered('현재 맥락 켜 줘')
        seen = self.contexts()
        self.receive('좋아')
        self.assertIn('현재 맥락 켜 줘', seen[-1]['recent_conversation'])
        self.assertNotIn('좋아', seen[-1]['recent_conversation'], 'the act itself is not its own context')
        self.receive_reply('좋아', shown)
        self.assertNotIn('recent_conversation', seen[-1], 'a reply already names its message')

    def test_what_was_said_on_another_surface_is_not_what_the_act_answers(self):
        self.offered('현재 맥락 켜 줘')
        self.typed_on_web('다른 화면에서 한 이야기')
        seen = self.contexts()
        self.receive('좋아')
        self.assertIn('현재 맥락 켜 줘', seen[-1]['recent_conversation'])
        self.assertNotIn('다른 화면에서 한 이야기', seen[-1]['recent_conversation'])

    def test_an_unreadable_conversation_leaves_the_judgment_as_it_was(self):
        self.offered()
        seen = self.contexts()
        self.service.preparations_service.preparation_conversation = lambda job, **options: ''
        self.rule = lambda act, items: (items[0]['id'], 'approve', '')
        self.receive('좋아')
        self.assertNotIn('recent_conversation', seen[-1])
        self.assertEqual(self.offered_state(), 'applied')


class Lapsed(OwnerActCase):
    def asked(self, *, ago, reason='expired', generation=GENERATION):
        """A step approval asked ``ago`` seconds before now, whose wait then ended for ``reason``."""
        work, shown = self.store.enqueue('장바구니에 담아 줘', f'step-{uuid.uuid4()}', owner_typed=True), time.time() - ago
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial',channel=?,chat_id=? WHERE id=?", (f'telegram:{GENERATION}', CHAT, work))
            db.execute('INSERT INTO telegram_notifications(id,job_id,chat_id,generation,kind,fingerprint,state,message_id,created,sent_at,surface) '
                       "VALUES (?,?,?,?,'browser_approval_needed','d','sent',?,?,?,'telegram')",
                       (str(uuid.uuid4()), work, CHAT, generation, int(ago), shown, shown))
            if reason:
                db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'action_continuation','withheld',?,?)",
                           (work, json.dumps({'resumed': False, 'reason': reason}), shown + 600))
        return work

    def test_the_plan_is_told_that_an_approval_lapsed_and_nothing_can_settle_it(self):
        work = self.asked(ago=720)
        job = {**self.store.job(work), 'created': time.time()}
        self.assertEqual(self.service.awaiting_in_conversation(job),
                         f'{KIND_STEP} (shown 12 minutes before this message, lapsed unanswered, nothing ran)')
        self.assertEqual(self.service.owner_acts.open_items(job), [])
        self.rule = lambda act, items: self.fail('a lapsed approval is not an item to judge')
        self.assertIsNone(self.service.owner_acts.read(job, '승인'))

    def test_only_an_unanswered_recent_wait_of_this_conversation_is_named(self):
        for given in ({'ago': 720, 'reason': 'owner-revoked'}, {'ago': 720, 'reason': None},
                      {'ago': LAPSED_SHOWN_SECONDS + 60}, {'ago': 720, 'generation': 'another'}):
            job = self.store.job(self.asked(**given))
            self.assertEqual(self.service.owner_acts.lapsed_approvals(job), [], given)

    def test_a_waiting_change_and_a_lapsed_approval_are_told_apart(self):
        self.offered()
        work = self.asked(ago=720)
        job = {**self.store.job(work), 'created': time.time()}
        told = self.service.awaiting_in_conversation(job)
        self.assertRegex(told, rf'{KIND_SETTINGS} \(.*, waiting\); {KIND_STEP} \(.*lapsed unanswered')


def test_the_recorded_cases_load_and_carry_the_exchange():
    from pathlib import Path
    from agentos_eval import judgments
    path = Path(__file__).resolve().parents[1] / 'evals/judgments/cases-v7-2120-act-exchange.json'
    cases = judgments.load_cases(path)['cases']
    assert all(case['input']['exchange'] for case in cases)
    assert {case['expect']['answer'] for case in cases} == {'approve', 'unrelated'}
