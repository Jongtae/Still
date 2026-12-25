"""#2123: a notice or memory proposal the owner's later words replaced is not sent, and a yes to it stores nothing.

Evidence class: model-free, fixture transports, as ``test_memory_candidate_confirm`` and ``test_line_terms_1838``.
The judgment engine is scripted per later message; the store, delivery, taps and settle paths are the real ones.
"""
from unittest import mock

from personal_agent import later_instructions as li
from personal_agent import line_terms as lt
from personal_agent.decision import OUTCOME_DECIDED, FixtureDecisionEngine, StructuredDecision, fixture_confidence
from personal_agent.line_terms_service import TermsService
from personal_agent.messages import msg
from personal_agent.owner_acts import KIND_MEMORY_PROPOSAL

import test_entrusted_lines_798 as lines798
from owner_act_script import with_owner_acts
from test_line_terms_1838 import _TermsCase
from test_memory_candidate_confirm import CHAT, GENERATION, KEY, VALUE, TelegramHarness
from test_rule_change_once_1227 import RULE_A, RULE_B, _OnceCase

NEW = '아까 말한 건 취소하고 앞으로는 다르게 해 줘'
OTHER = '내일 날씨 어때?'
AGAIN = '아니야, 원래 말한 대로 해 줘'


def script(verdict, seen):
    """Answers the later-words question: ``verdict(later text)`` is True, False or None (no answer)."""
    def shaped(context, _question, _schema):
        if context.purpose != 'later-words-replace':
            return None
        seen.append(context.facts)
        found = verdict(context.facts['later_messages'])
        if found is None:
            return None
        return StructuredDecision(OUTCOME_DECIDED, {'prepared_about': 'a', 'later_about': 'b', 'same_subject': found,
                                                    'replaced': found}, fixture_confidence())
    return shaped


class MemoryProposalTests(TelegramHarness):
    def setUp(self):
        super().setUp()
        self.seen, self.verdict = [], lambda later: NEW in later
        self.engine = FixtureDecisionEngine(structured=script(lambda later: self.verdict(later), self.seen))
        self.service.use_decision_engine(self.engine)
        self.service.steer_spawn = lambda task: task()

    def said(self, text):
        """The owner's next message, waiting for its own Work."""
        return self.store.enqueue(text, f'later-{text}-{len(self.calls)}', channel=f'telegram:{GENERATION}', chat_id=CHAT, owner_typed=True)

    def proposed(self):
        job = self.turn()
        self.service.deliver_one()
        return job

    def asks(self):
        return [body for body in self.sends() if str(body.get('text')).startswith('기억해 둘까요?')]

    def states(self):
        return [row['state'] for row in self.store.memory_candidates(include_decided=True)]

    def test_a_proposal_the_next_message_replaced_is_not_sent(self):
        job = self.proposed()
        self.said(NEW)
        self.service.deliver_notification()
        self.assertEqual(self.asks(), [])
        self.assertEqual(self.states(), ['retracted'])
        self.assertEqual(self.notification(job)[0]['state'], 'cancelled')
        [facts] = self.seen
        self.assertIn(VALUE, facts['prepared_text'])
        self.assertIn(NEW, facts['later_messages'])

    def test_only_the_replaced_proposal_is_left_out(self):
        job = self.proposed()
        self.store.save_memory_candidate(job, 'profile.routine.commute', '지하철')
        self.said(NEW)
        answer = script(lambda later: True, self.seen)
        other = script(lambda later: False, self.seen)
        self.engine._structured = lambda context, question, schema: (
            answer if VALUE in context.facts.get('prepared_text', '') else other)(context, question, schema)
        self.service.deliver_notification()
        self.assertEqual([body['text'] for body in self.asks()], ['기억해 둘까요?\n• 지하철'])

    def test_a_proposal_nothing_replaced_is_sent_and_judged_once(self):
        self.proposed()
        self.service.deliver_notification()
        self.assertEqual((len(self.asks()), self.seen), (1, []), 'no later message: no judgment at all')

    def test_an_unrelated_message_delays_nothing_and_its_verdict_is_kept(self):
        job = self.proposed()
        self.said(OTHER)
        self.service.deliver_notification()
        self.assertEqual((len(self.asks()), len(self.seen)), (1, 1))
        [row] = self.notification(job)
        self.tap(f"p7m:{row['id']}:1:accept", row['message_id'])
        self.assertEqual([memory['content'] for memory in self.store.memories()], [VALUE])
        self.assertEqual(len(self.seen), 1, 'the tap reuses the verdict')

    def test_without_a_verdict_the_notice_is_sent_but_a_yes_waits(self):
        job = self.proposed()
        self.said(NEW)
        self.verdict = lambda later: None
        self.service.deliver_notification()
        self.assertEqual(len(self.asks()), 1)
        [row] = self.notification(job)
        self.tap(f"p7m:{row['id']}:1:accept", row['message_id'])
        self.assertEqual(self.store.memories(), [])
        self.assertEqual(self.answers()[-1], msg('notice.later_words_unchecked'))
        self.assertEqual(self.notification(job)[0]['state'], 'sent', 'the ask stays open')
        self.verdict = lambda later: False
        self.tap(f"p7m:{row['id']}:1:accept", row['message_id'])
        self.assertEqual([memory['content'] for memory in self.store.memories()], [VALUE])

    def replaced_after_sending(self):
        """The ask was sent, then the owner replaced it; returns ``(notification, candidate)``."""
        job = self.proposed()
        self.service.deliver_notification()
        self.said(NEW)
        return self.notification(job)[0], self.store.memory_candidates(work_id=job)[0]

    def stores_nothing(self, candidate):
        self.assertEqual(self.store.memories(), [])
        self.assertEqual(self.store.memory_candidate(candidate['id'])['state'], 'retracted')

    def test_a_button_yes_after_the_owner_replaced_it_stores_nothing(self):
        row, candidate = self.replaced_after_sending()
        self.tap(f"p7m:{row['id']}:1:accept", row['message_id'])
        self.stores_nothing(candidate)

    def test_a_reaction_yes_after_the_owner_replaced_it_stores_nothing(self):
        row, candidate = self.replaced_after_sending()
        with_owner_acts(self.engine, lambda act, items: (items[0]['id'], 'approve', ''))
        self.service.ingest_reaction({'chat': {'type': 'private', 'id': CHAT}, 'user': {'id': CHAT}, 'message_id': row['message_id'],
                                      'new_reaction': [{'type': 'emoji', 'emoji': '👍'}]}, GENERATION)
        self.stores_nothing(candidate)

    def test_an_answer_that_takes_the_change_back_stores_the_proposal(self):
        row, _candidate = self.replaced_after_sending()
        self.verdict = lambda later: NEW in later and AGAIN not in later
        work = self.store.enqueue(AGAIN, 'again', channel=f'telegram:{GENERATION}', chat_id=CHAT, owner_typed=True)
        self.service.owner_acts.settle({'item': {'kind': KIND_MEMORY_PROPOSAL, 'ref': {'notification_id': row['id']}}, 'approve': True},
                                       self.store.job(work))
        self.assertEqual([memory['content'] for memory in self.store.memories()], [VALUE])

    def test_an_unsure_replaced_verdict_is_no_verdict(self):
        row, _candidate = self.replaced_after_sending()
        unsure = {'prepared_about': 'a', 'later_about': 'b', 'same_subject': True, 'replaced': True}
        self.engine._structured = lambda context, question, schema: (
            StructuredDecision(OUTCOME_DECIDED, unsure, fixture_confidence(0.70)) if context.purpose == 'later-words-replace' else None)
        self.tap(f"p7m:{row['id']}:1:accept", row['message_id'])
        self.assertEqual(self.store.memories(), [])
        self.assertEqual(self.answers()[-1], msg('notice.later_words_unchecked'))

    def test_the_records_page_still_saves_what_the_owner_approves_there_without_a_judgment(self):
        _row, candidate = self.replaced_after_sending()
        self.verdict = lambda later: None
        bound = {'work_ref': candidate['work_ref'], 'id': candidate['id'], 'content_digest': candidate['content_digest']}
        approval = self.service.memory_candidate_request({'operation': 'request-approval', **bound})
        self.service.memory_candidate_request({'operation': 'accept', 'approval_token': approval['approval_token'], **bound})
        self.assertEqual([memory['content'] for memory in self.store.memories()], [VALUE])
        self.assertEqual(self.seen, [])

    def test_every_work_whose_words_the_judgment_read_records_it(self):
        job = self.proposed()
        steer = self.store.enqueue('하나 더', 'steer', channel=f'telegram:{GENERATION}', chat_id=CHAT, owner_typed=True, owner_words=True)
        with self.store.db() as db:
            db.execute('UPDATE jobs SET owner_typed=1 WHERE id=?', (job,))
            db.execute('INSERT INTO work_steers(source_job_id,job_id,content,created,delivered_at) VALUES (?,?,?,?,?)',
                       (steer, job, '하나 더', 1.0, 1.0))
        later = self.said(OTHER)

        def judged(_text):
            self.service.record_decision({'purpose': 'later-words-replace', 'work_id': job})
            return False
        self.verdict = judged
        self.service.deliver_notification()
        for read in (steer, later):
            self.assertEqual([(row['purpose'], row.get('read_for')) for row in self.store.work_decisions(read)],
                             [('later-words-replace', job)])

    def test_a_no_needs_no_judgment(self):
        job = self.proposed()
        self.service.deliver_notification()
        [row] = self.notification(job)
        self.said(NEW)
        self.tap(f"p7m:{row['id']}:1:reject", row['message_id'])
        self.assertEqual((self.states(), self.seen), (['rejected'], []))

    def test_another_notice_goes_out_while_one_is_judged(self):
        self.proposed()
        self.said(NEW)
        tasks = []
        self.service.steer_spawn = tasks.append
        self.assertFalse(self.service.deliver_notification())
        waiting = self.turn('다른 이야기야')
        self.store.queue_notification(waiting, CHAT, GENERATION, 'delivery_unknown')
        before = len(self.sends())
        self.assertTrue(self.service.deliver_notification())
        self.assertEqual(len(self.sends()), before + 1)
        self.assertEqual(self.asks(), [])

    def test_a_judgment_that_never_returns_does_not_keep_the_notice(self):
        self.proposed()
        self.said(NEW)
        self.service.steer_spawn = lambda task: None
        self.assertFalse(self.service.deliver_notification())
        flight = self.service.later_instructions.flight
        for key in flight:
            flight[key] -= li.HOLD_SECONDS
        self.assertTrue(self.service.deliver_notification())
        self.assertEqual(len(self.asks()), 1)

    def test_a_scheduled_or_forgotten_message_is_not_the_owners_later_word(self):
        self.proposed()
        forgotten = self.said(NEW)
        self.store.enqueue(NEW, 'preparation:p1:1', owner_typed=False)
        with self.store.db() as db:
            message = db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('user',?,'web',1,?)",
                                 (NEW, forgotten)).lastrowid
            db.execute("INSERT INTO forgotten_messages(message_id,receipt_id,created) VALUES (?,'r',1)", (message,))
        self.service.deliver_notification()
        self.assertEqual((len(self.asks()), self.seen), (1, []))


class RuleNoticeTests(_OnceCase):
    def noticed(self):
        """A Work that changed two rules; its notice is queued, not yet sent.  Returns ``(line, Work)``."""
        brief, _work = self.open_line()
        self.clear_opening()
        line = brief['line_id']
        # As when the reply could not carry the change: each surface's own notice tells it.
        in_reply = mock.patch.object(TermsService, 'rule_in_reply')
        in_reply.start()
        self.addCleanup(in_reply.stop)
        work, _results = self.revise_calls('두 가지 규칙 정해 줘',
                                           {'action': 'revise', 'line': line, 'expected_version': '1', 'rule': RULE_A},
                                           {'action': 'revise', 'line': line, 'expected_version': '2', 'rule': RULE_B})
        self.service.preparations_service.line_rule_notice(self.store.job(work), line, 2)
        self.service.preparations_service.line_rule_notice(self.store.job(work), line, 3)
        self.service.deliver_one()
        self.seen = []
        self.service.use_decision_engine(FixtureDecisionEngine(structured=script(lambda later: NEW in later, self.seen)))
        self.service.steer_spawn = lambda task: task()
        return line, work

    def said(self, text):
        return self.store.enqueue(text, 'later-' + text, channel=f'telegram:{lines798.GENERATION}', chat_id=lines798.CHAT, owner_typed=True)

    def finish(self, work):
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (work,))

    def test_replaced_rules_wait_for_the_newer_work_and_then_only_what_holds_is_told(self):
        line, _work = self.noticed()
        later = self.said(NEW)
        self.service.deliver_notification()
        self.assertEqual(self.rule_notices(), [], 'not told as current while the newer message is being worked on')
        self.service.lines.write(line, later, None, 'rule', lambda brief: {
            **brief, 'rules': [rule for rule in brief['rules'] if rule['text'] != RULE_A]})
        self.finish(later)
        self.service.deliver_notification()
        [notice] = self.rule_notices()
        self.assertIn(RULE_B, notice['text'])
        self.assertNotIn(RULE_A, notice['text'])
        self.assertEqual(len(self.seen), 1)

    def test_a_later_message_no_one_could_judge_does_not_release_replaced_rules(self):
        self.noticed()
        self.said(NEW)
        self.service.deliver_notification()
        self.service.use_decision_engine(FixtureDecisionEngine(structured=script(lambda later: None, self.seen)))
        self.said(OTHER)
        self.service.deliver_notification()
        self.service.deliver_notification()
        self.assertEqual(self.rule_notices(), [])

    def test_a_change_the_newer_work_left_in_force_is_still_told(self):
        _line, _work = self.noticed()
        later = self.said(NEW)
        self.service.deliver_notification()
        self.finish(later)
        self.service.deliver_notification()
        [notice] = self.rule_notices()
        self.assertIn(RULE_A, notice['text'])

    def test_rules_nothing_replaced_are_told_at_once(self):
        self.noticed()
        self.service.deliver_notification()
        self.assertEqual((len(self.rule_notices()), self.seen), (1, []))

    def test_rules_an_unrelated_message_follows_are_told_at_once(self):
        self.noticed()
        self.said(OTHER)
        self.service.deliver_notification()
        self.assertEqual((len(self.rule_notices()), len(self.seen)), (1, 1))


class TermsTests(_TermsCase):
    def offered(self):
        """Terms whose reply could not carry them, so their notice with a button is queued."""
        brief, _work = self.open_line()
        line = brief['line_id']
        self.deliver_all()
        self.draft(line)
        with self.store.db() as db:
            terms = self.service.preparations_service.terms_service.terms.latest(line, db)
        fingerprint = f"{line}:{terms['version']}:{terms['digest']}"
        self.service.queue_notification(self.store.job(terms['written_in']), f"line_terms:{line}:{terms['version']}", fingerprint)
        self.seen = []
        engine = self.service.decision_engine
        shaped = engine.structured
        later = script(lambda text: NEW in text and AGAIN not in text, self.seen)
        engine.structured = lambda context, question, schema, valid=None: (
            later(context, question, schema) or shaped(context, question, schema, valid))
        self.service.steer_spawn = lambda task: task()
        return line, fingerprint, terms['written_in']

    def said(self, text):
        return self.store.enqueue(text, 'later-' + text, channel=f'telegram:{lines798.GENERATION}', chat_id=lines798.CHAT, owner_typed=True)

    def confirms(self):
        return [body for body in self.sends() if any(button.get('callback_data', '').endswith(':confirm')
                for row in (body.get('reply_markup') or {}).get('inline_keyboard', []) for button in row)]

    def test_replaced_terms_are_not_offered(self):
        line, _fingerprint, _work = self.offered()
        self.said(NEW)
        self.service.deliver_notification()
        self.assertEqual(self.confirms(), [])

    def test_a_yes_to_terms_the_owner_replaced_confirms_nothing(self):
        line, fingerprint, work = self.offered()
        self.service.deliver_notification()
        [offer] = self.confirms()
        self.said(NEW)
        message = 9000 + next(index for index, (_method, item) in enumerate(self.telegram, 1) if item is offer)
        self.tap(offer['reply_markup']['inline_keyboard'][0][0]['callback_data'], message)
        self.assertIsNone(self.status(line)['running'])
        self.assertIsNone(self.service.preparations_service.terms_service.confirm_offered(fingerprint, work, by=lt.BY_REACTION))

    def test_words_that_take_the_change_back_let_the_same_terms_be_confirmed(self):
        line, _fingerprint, _work = self.offered()
        self.service.deliver_notification()
        [offer] = self.confirms()
        message = 9000 + next(index for index, (_method, item) in enumerate(self.telegram, 1) if item is offer)
        press = offer['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.said(NEW)
        self.tap(press, message)
        self.assertIsNone(self.status(line)['running'])
        self.said(AGAIN)
        self.tap(press, message)
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_BUTTON)

    def test_terms_nothing_replaced_are_offered_and_confirmed(self):
        line, _fingerprint, _work = self.offered()
        self.said(OTHER)
        self.service.deliver_notification()
        [offer] = self.confirms()
        message = 9000 + next(index for index, (_method, item) in enumerate(self.telegram, 1) if item is offer)
        self.tap(offer['reply_markup']['inline_keyboard'][0][0]['callback_data'], message)
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_BUTTON)


def test_a_message_the_work_already_read_is_not_later(tmp_path):
    """A steer handed to the Work before it wrote the proposal is part of what the proposal was made from."""
    from personal_agent.quickstart_store import QuickStore
    from personal_agent.quickstart_service import AgentService
    store = QuickStore(tmp_path / 'data')
    service = AgentService(store)
    work = store.enqueue('정해 줘', 'one', owner_typed=True, owner_words=True)
    steer = store.enqueue(NEW, 'two', owner_typed=True, owner_words=True)
    with store.db() as db:
        db.execute('INSERT INTO work_steers(source_job_id,job_id,content,created,delivered_at) VALUES (?,?,?,?,?)', (steer, work, NEW, 100.0, 100.0))
    later = service.later_instructions
    job = store.job(work)
    assert [row['id'] for row in later.messages(job, {'at': 200.0})] == []
    assert [row['id'] for row in later.messages(job, {'at': 50.0})] == [steer]
    with later.answering(steer):
        assert later.messages(job, {'at': 50.0}) == []
    assert [row['id'] for row in later.messages(job, {'at': 50.0})] == [steer]
