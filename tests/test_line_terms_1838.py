"""#1838: an entrusted line's terms are drafted, confirmed by the owner only, versioned, reviewed and stoppable.

Evidence class: model-free, fixture transports, as ``test_entrusted_lines_798``: a scripted compatible-API model,
a recording Telegram transport, a FixtureDecisionEngine and a fake clock; the real QuickStore, ``AgentService``,
``run_agent`` and ``Capabilities`` run unchanged.  No live model, Telegram or provider is contacted.
"""
import json
import time
from pathlib import Path
from unittest.mock import patch

from personal_agent import entrusted_lines as el
from personal_agent import line_terms as lt
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.decision import OUTCOME_DECIDED, BinaryDecision, FixtureDecisionEngine, StructuredDecision, fixture_confidence
from personal_agent.messages import msg
from personal_agent.owner_forget import OwnerForget

from owner_act_script import with_owner_acts
from test_entrusted_lines_798 import _LineCase, tool_results
from test_preparations import CHAT, GENERATION, call

TERMS = {'target': '1년 동안 원금 대비 8% 늘리기', 'largest_loss': '원금의 10%', 'horizon': '2027-12-31',
         'review_every_days': '3', 'constraints': '레버리지 없이', 'defaults': '유동성: 언제든 인출; 세금: 일반과세',
         'summary': '목표 8%, 최대 손실 10%, 2027년 말까지, 3일마다 점검. 목표에 비해 손실 한도가 빠듯해요.'}


def judge(confirm=True, structured=None):
    """The owner-words judgment answers ``confirm``; the ordinary judgments answer yes."""
    seen = []

    def answer(context, proposition):
        if context.purpose == 'explicit-line-change':
            seen.append(context.facts['proposed_change'])
            return BinaryDecision(OUTCOME_DECIDED, confirm, fixture_confidence())
        if context.purpose in ('goal-reached', 'explicit-preparation-request'):
            return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence())
        return None

    def shaped(context, question, schema):
        if context.purpose == 'offer-accepted':
            seen.append(context.facts['open_offer'])
            return StructuredDecision(OUTCOME_DECIDED, {'offer_about': 'the terms', 'message_about': 'the terms',
                                                        'same_work': True, 'accepts': confirm}, fixture_confidence())
        if context.purpose == 'terms-change-ordered':
            seen.append(context.facts['proposed_change'])
            conflicts = engine.conflicts.pop(0) if engine.conflicts else ''
            return StructuredDecision(OUTCOME_DECIDED, {'order': 'the change', 'added': 'none', 'conflicts': conflicts or 'none',
                                                        'orders_change': confirm, 'no_conflict': not conflicts},
                                      fixture_confidence())
        if context.purpose == 'first-terms-ordered':
            engine.first_seen.append(context.facts)
            left, conflicts = engine.first.pop(0) if engine.first else ('the target', '')
            return StructuredDecision(OUTCOME_DECIDED, {
                'order': 'the work', 'left_open': left or 'none', 'added': 'none', 'conflicts': conflicts or 'none',
                'orders_work': True, 'nothing_open': not left, 'no_conflict': not conflicts}, fixture_confidence())
        return structured(context, question, schema) if structured else None
    engine = FixtureDecisionEngine(judge=answer, structured=shaped)
    engine.seen, engine.conflicts = seen, []
    #: #2258: ``(left_open, conflicts)`` per first-terms judgment; without one the owner still has something to decide.
    engine.first, engine.first_seen = [], []
    return engine


class _TermsCase(_LineCase):
    def setUp(self):
        super().setUp()
        self.verdict = 'approve'
        self.acts = []
        self.owner_acts(self.judge)
        self.service.steer_spawn = lambda task: task()

    def owner_acts(self, engine):
        original = engine.structured

        def structured(context, question, schema, valid=None):
            if context.purpose == 'later-words-replace':   # #2123: no later message here replaces the offered terms
                return StructuredDecision(OUTCOME_DECIDED, {'prepared_about': 'the terms', 'later_about': 'other',
                                                            'same_subject': False, 'replaced': False}, fixture_confidence())
            return original(context, question, schema, valid)
        engine.structured = structured
        with_owner_acts(engine, lambda act, items: (items[0]['id'], self.verdict, ''), asked=self.acts)
        return engine

    def use_judge(self, confirm=True):
        self.judge = self.owner_acts(judge(confirm))
        self.service.use_decision_engine(self.judge)
        return self.judge

    def drafted_in(self, line_id, version):
        with self.store.db() as db:
            return self.service.preparations_service.terms_service.terms.version(line_id, version, db)['written_in']

    def offer(self, version, line_id=None):
        """#1913: the message id of the reply that offered ``version``, once it is delivered."""
        self.deliver_all()
        line_id = line_id or self.service.lines.lines()[0]['line_id']
        return self.service.telegram_turns.get(self.drafted_in(line_id, version))['reply_message_id']

    def react(self, message_id, emoji='👍'):
        return self.service.ingest_reaction({
            'chat': {'type': 'private', 'id': CHAT}, 'user': {'id': CHAT}, 'message_id': message_id,
            'new_reaction': [{'type': 'emoji', 'emoji': emoji}]}, GENERATION)

    def accept(self, version, line_id=None):
        message_id = self.offer(version, line_id)
        self.react(message_id)
        self.deliver_all()
        return message_id

    def reply_text(self, message_id):
        return self.telegram[message_id - 9001][1]['text']

    def draft(self, line_id, words='이 조건으로 맡아 줘', **extra):
        return self.line_call(words, action='draft_terms', line=line_id, **{**TERMS, **extra})

    def status(self, line_id):
        return self.service.preparations_service.terms_service.status(line_id)

    def account_row(self, line_id):
        return self.service.preparations_service.line_account_row(line_id)


class ConfirmationTests(_TermsCase):
    def test_omitted_review_cadence_inherits_confirmed_terms_and_draft_uses_last_read(self):
        brief, work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.accept(1, line)
        handle = self.service.line_handler(self.store.job(work))
        handle({'action': 'read', 'line': line})
        draft = {'action': 'draft_terms', 'line': line,
                 **{key: value for key, value in TERMS.items() if key != 'review_every_days'}}
        revised = handle({**draft, 'target': '1년 동안 9% 늘리기', 'summary': 'Synthetic amendment'})
        self.assertEqual((revised['terms']['version'], revised['terms']['review_every_days']), (2, 3))
        self.assertEqual(self.status(line)['running']['version'], 1)
        # The same Work can build on its own draft, but another Work's intervening change is fenced.
        self.assertEqual(handle({**draft, 'target': '1년 동안 7% 늘리기', 'summary': 'A second amendment'})['terms']['version'], 3)
        self.draft(line, terms_version='3', target='1년 동안 6% 늘리기', summary='An intervening draft')
        with self.assertRaises(ToolError) as refused:
            handle({**draft, 'target': '1년 동안 5% 늘리기', 'summary': 'A stale amendment'})
        self.assertEqual(refused.exception.code, 'terms_version_conflict')
        self.assertEqual(self.status(line)['pending']['version'], 4)

    def test_an_amendment_offers_only_the_field_it_names(self):
        brief, work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.accept(1, line)
        handle = self.service.line_handler(self.store.job(work))
        handle({'action': 'read', 'line': line})
        saved = handle({'action': 'draft_terms', 'line': line, 'largest_loss': '원금의 5%', 'summary': '손실 한도만 줄여요'})
        self.assertEqual((saved['terms']['target'], saved['terms']['horizon'], saved['terms']['constraints']),
                         (TERMS['target'], TERMS['horizon'], TERMS['constraints']))
        terms = self.service.preparations_service.terms_service
        with self.store.db() as db:
            latest = terms.terms.latest(line, db)
            shown = terms.reply_text({'fingerprint': f"{line}:{latest['version']}:{latest['digest']}"}, db)
        self.assertIn('원금의 5%', shown)
        self.assertNotIn(TERMS['target'], shown)
        self.assertNotIn(TERMS['constraints'], shown)
        cleared = handle({'action': 'draft_terms', 'line': line, 'constraints': '-', 'summary': '제약을 없애요'})
        self.assertEqual((cleared['terms']['constraints'], cleared['terms']['largest_loss']), ('', TERMS['largest_loss']))

    def test_a_draft_that_changes_nothing_the_owner_decides_is_neither_saved_nor_offered(self):
        brief, work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.accept(1, line)
        handle = self.service.line_handler(self.store.job(work))
        handle({'action': 'read', 'line': line})
        told = handle({'action': 'draft_terms', 'line': line, 'review_every_days': '3', 'defaults': '오늘은 15분마다 판단', 'summary': '방식만 바꿔요'})
        self.assertTrue(told['terms_unchanged'])
        self.assertIsNone(self.status(line)['pending'])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM tool_events WHERE tool='line_terms_reply_offer'"
                                        " AND status='queued'").fetchone()[0], 0)

    def test_omitted_terms_version_can_amend_a_read_draft(self):
        brief, work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        handle = self.service.line_handler(self.store.job(work))
        handle({'action': 'read', 'line': line})
        amended = handle({'action': 'draft_terms', 'line': line, **{**TERMS, 'summary': 'Synthetic amendment'}})
        self.assertEqual(amended['terms']['version'], 2)

    def test_an_explicit_owner_cadence_can_complete_a_first_draft(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        words = 'Review every 7 days.'

        def extract(context, question, schema):
            self.assertEqual(context.purpose, 'line-review-cadence')
            self.assertEqual(context.facts, {'owner_message': words})
            self.assertIn('ambiguous', question)
            return StructuredDecision(OUTCOME_DECIDED, {'review_every_days': 7}, fixture_confidence())

        self.service.use_decision_engine(judge(structured=extract))
        result = self.draft(line, words=words, review_every_days='')
        self.assertEqual(result['terms']['review_every_days'], 7)
        self.assertIsNone(self.status(line)['running'])

    def test_a_first_draft_without_a_clear_cadence_is_still_refused(self):
        brief, _work = self.open_line()
        for words in ('Review it regularly.', 'Review every 7 days. Review every 3 days.'):
            with self.subTest(words=words):
                result = self.draft(brief['line_id'], words=words, review_every_days='')
                self.assertEqual(result['code'], 'terms_invalid')

    def test_entrusting_an_existing_line_offers_the_method_replacement_in_its_terms(self):
        old_rule = 'Load the old method'
        new_rule = 'Load the new stewardship method'
        brief, _work = self.open_line(rules=[old_rule])
        line = brief['line_id']
        self.draft(line, entrust='yes', method_rule=new_rule, drop_rule='1', expected_version=str(brief['version']))
        self.assertIsNone(self.status(line)['running'])
        self.assertEqual([rule['text'] for rule in self.service.lines.current(line)['rules']], [old_rule])
        message_id = self.offer(1)
        self.assertIn(new_rule, self.reply_text(message_id))
        self.assertIn(old_rule, self.reply_text(message_id))
        self.react(message_id)
        self.assertEqual(self.status(line)['running']['version'], 1)
        self.assertEqual([rule['text'] for rule in self.service.lines.current(line)['rules']], [new_rule])

    def test_stale_method_replacement_leaves_terms_and_rules_unchanged(self):
        brief, _work = self.open_line(rules=['Use the initial method'])
        line = brief['line_id']
        self.draft(line, method_rule='Use the proposed method', drop_rule='1', expected_version=str(brief['version']))
        message_id = self.offer(1)
        self.line_call('Replace the method with a newer choice', action='revise', line=line,
                       expected_version=str(brief['version']), rules='Use the newer method')
        self.react(message_id)
        self.assertIsNone(self.status(line)['running'])
        self.assertEqual([rule['text'] for rule in self.service.lines.current(line)['rules']], ['Use the newer method'])

    def test_a_draft_does_not_run_until_the_owner_answers_the_reply_that_offered_it(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        drafted = self.draft(line)
        self.assertEqual((drafted['terms']['version'], drafted['terms_state']), (1, lt.DRAFT))
        # #1913: the AI is told to explain the proposal, and Still adds the exact terms to that one reply.
        self.assertEqual(drafted['next_step'], msg('lines.terms_drafted_next', version=1))
        self.assertIsNone(self.status(line)['running'])
        message_id = self.offer(1)
        shown = self.reply_text(message_id)
        for value in (TERMS['target'], TERMS['largest_loss'], TERMS['horizon'], TERMS['defaults'],
                      msg('lines.terms_none_applies')):
            self.assertIn(value, shown)
        # No separate confirmation message, and no button.
        self.assertIsNone(self.store.notification_of(self.drafted_in(line, 1), f'{el.NOTICE_TERMS}{line}:1'))
        self.assertFalse([body for _method, body in self.telegram if (body or {}).get('reply_markup', {}).get('inline_keyboard')
                          and any(button.get('callback_data', '').endswith(':confirm')
                                  for row in body['reply_markup']['inline_keyboard'] for button in row)])
        # A declining reaction leaves the terms unconfirmed and says so.
        self.verdict = 'decline'
        self.react(message_id, '👎')
        self.deliver_all()
        self.assertIsNone(self.status(line)['running'])
        self.assertIn(msg('notice.reply_terms_left'), json.dumps(self.telegram, ensure_ascii=False))
        self.verdict = 'approve'
        self.react(message_id)
        self.deliver_all()
        status = self.status(line)
        self.assertEqual((status['state'], status['running']['version'], status['running']['confirmed_by']),
                         (lt.RUNNING, 1, lt.BY_REACTION))
        self.assertIn(msg('notice.reply_terms_confirmed', version=1, days=3), json.dumps(self.telegram, ensure_ascii=False))
        # A second reaction changes nothing: nothing is open on that reply any more.
        self.react(message_id)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tool_events WHERE tool=?", (lt.CONFIRMED_EVENT,)).fetchone()[0], 1)

    def test_a_long_explanation_gives_way_so_the_sent_reply_carries_the_exact_terms(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.script = [{'content': None, 'tool_calls': [call('draft', 'entrusted_line', action='draft_terms',
                                                             line=line, **TERMS)]},
                       {'content': '이 조건을 제안하는 이유와 운용 방식을 설명할게요. ' * 300}]
        self.receive('운용 조건을 만들어 줘')
        message_id = self.offer(1, line)
        with self.store.db() as db:
            [(_fingerprint, shown)] = self.service.preparations_service.terms_service.reply_offers(
                self.drafted_in(line, 1), db)
        self.assertIn(shown, self.reply_text(message_id))
        self.react(message_id)
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_REACTION)

    def test_terms_a_sent_reply_did_not_carry_are_never_confirmed(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        work = self.drafted_in(line, 1)
        terms_service = self.service.preparations_service.terms_service
        with self.store.db() as db:
            terms_service.mark_delivered(self.store.job(work), '조건 설명만 있고 조건 문구는 잘린 답', time.time(), db)
            self.assertEqual(terms_service.reply_offers(work, db), [])
        self.now = time.time() + 1
        self.use_judge(True)
        self.line_call('그 조건 1판으로 확정할게', action='confirm_terms', line=line, terms_version='1')
        self.assertIsNone(self.status(line)['running'])
        self.assertEqual(self.judge.seen, [])

    def test_owner_words_before_the_reply_was_delivered_cannot_confirm(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        # Published, but not yet sent to Telegram.
        self.now = time.time() + 1
        self.use_judge(True)
        refused = self.line_call('그 조건 1판으로 확정할게', action='confirm_terms', line=line, terms_version='1')
        self.assertIn(msg('lines.refused_terms_owner_only'), str(refused))
        self.assertIsNone(self.status(line)['running'])
        self.assertEqual(self.judge.seen, [])

    def test_a_surface_that_does_not_record_its_sent_reply_keeps_the_confirmation_notice(self):
        from types import SimpleNamespace
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        service = self.service
        terms_service = service.preparations_service.terms_service
        work = service.store.job(self.drafted_in(line, 1))
        with service.store.db() as db:
            terms = terms_service.terms.version(line, 1, db)
        queued = []
        with patch.object(service, 'surface_of', return_value=SimpleNamespace(name='slack')), \
                patch.object(service, 'owner_typed_work', return_value=True), \
                patch.object(service, 'queue_notification', side_effect=lambda job, kind, **kw: queued.append(kind)), \
                patch.object(terms_service, 'offer_in_reply') as offered:
            terms_service.queue_confirmation(work, service.lines.current(line), terms)
        self.assertEqual(queued, [f'{el.NOTICE_TERMS}{line}:1'])
        offered.assert_not_called()

    def test_the_exact_terms_are_in_the_owners_language(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.store.put('telegram', {**self.store.config('telegram', {}), 'owner_language': 'en'})
        self.draft(line, words='Please set these terms for the line')
        shown = self.reply_text(self.offer(1, line))
        self.assertIn(msg('lines.terms_none_applies', 'en'), shown)
        self.assertNotIn(msg('lines.terms_none_applies'), shown)
        self.react(self.offer(1, line))
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_REACTION)

    def test_terms_too_long_for_one_chat_reply_keep_the_confirmation_notice(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line, target='가' * 300, largest_loss='나' * 300, constraints='다' * 1000, defaults='라' * 1000)
        work = self.drafted_in(line, 1)
        self.assertIsNotNone(self.store.notification_of(work, f'{el.NOTICE_TERMS}{line}:1'))
        with self.store.db() as db:
            self.assertFalse(db.execute('SELECT 1 FROM tool_events WHERE job_id=? AND tool=?',
                                        (work, 'line_terms_reply_offer')).fetchone())

    def test_terms_a_delivered_reply_cut_off_are_offered_by_their_confirmation_notice(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.script = [{'content': None, 'tool_calls': [call('draft', 'entrusted_line', action='draft_terms',
                                                             line=line, **TERMS)]},
                       {'content': '설명 ' * 2000}]
        # Whatever cuts the sent reply (here, publication leaving the explanation unclipped), the terms stay confirmable.
        with patch('personal_agent.line_terms_service.TELEGRAM_RESULT_PREVIEW_CHARS', 100000):
            self.receive('운용 조건을 만들어 줘')
        self.deliver_all()
        work = self.drafted_in(line, 1)
        with self.store.db() as db:
            self.assertEqual(self.service.preparations_service.terms_service.reply_offers(work, db), [])
        notice = self.store.notification_of(work, f'{el.NOTICE_TERMS}{line}:1')
        self.assertEqual(notice['state'], 'sent')
        [data] = [button['callback_data'] for _method, body in self.telegram
                  for row in ((body or {}).get('reply_markup') or {}).get('inline_keyboard') or [] for button in row
                  if button.get('callback_data', '').endswith(':confirm')]
        self.tap(data, notice['message_id'])
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_BUTTON)

    def test_terms_drafted_by_a_work_that_then_failed_are_offered_by_their_confirmation_notice(self):
        brief, _work = self.open_line()
        line = brief['line_id']

        def fail(body):
            raise RuntimeError('model stopped')

        self.script = [{'content': None, 'tool_calls': [call('draft', 'entrusted_line', action='draft_terms',
                                                             line=line, **TERMS)]}, fail, fail, fail]
        self.receive('운용 조건을 만들어 줘')
        work = self.drafted_in(line, 1)
        self.assertIn(self.store.job(work)['status'], ('failed', 'interrupted'))
        self.deliver_all()
        notice = self.store.notification_of(work, f'{el.NOTICE_TERMS}{line}:1')
        self.assertEqual(notice['state'], 'sent')

    def test_the_fallback_notice_commits_with_the_delivery_or_not_at_all(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        work = self.drafted_in(line, 1)
        terms_service = self.service.preparations_service.terms_service
        kind = f'{el.NOTICE_TERMS}{line}:1'
        with self.assertRaises(RuntimeError), self.store.db() as db:
            terms_service.mark_delivered(self.store.job(work), None, time.time(), db)
            self.assertIsNotNone(db.execute('SELECT 1 FROM telegram_notifications WHERE job_id=? AND kind=?',
                                            (work, kind)).fetchone())
            raise RuntimeError('process stopped before commit')
        # Neither change survived: the offer is still open, so the next settlement offers it again.
        self.assertIsNone(self.store.notification_of(work, kind))
        with self.store.db() as db:
            terms_service.mark_delivered(self.store.job(work), None, time.time(), db)
        self.assertEqual(self.store.notification_of(work, kind)['state'], 'queued')

    def test_terms_of_a_reply_whose_delivery_never_settled_are_offered_by_their_notice(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        work = self.drafted_in(line, 1)
        # The process stopped after sending, before the settlement committed: recovery makes it unknown.
        with self.store.db() as db:
            db.execute("UPDATE jobs SET delivery='unknown' WHERE id=?", (work,))
        self.service.settle_unknown_deliveries(now=time.time())
        kind = f'{el.NOTICE_TERMS}{line}:1'
        self.assertEqual(self.store.notification_of(work, kind)['state'], 'queued')
        with self.store.db() as db:
            self.assertEqual(self.service.preparations_service.terms_service.reply_offers(work, db), [])

    def test_a_reaction_on_another_reply_confirms_nothing(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.offer(1)
        self.receive('오늘 날씨 어때?')
        self.deliver_all()
        with self.store.db() as db:
            other = db.execute('SELECT job_id FROM telegram_turns ORDER BY created DESC LIMIT 1').fetchone()['job_id']
        self.react(self.service.telegram_turns.get(other)['reply_message_id'])
        self.assertIsNone(self.status(line)['running'])
        self.assertEqual(self.acts, [])

    def test_typed_words_confirm_only_when_the_owner_asked_for_exactly_that_version(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.offer(1)
        # The reply is published on the host clock; the owner's next message is dated after it.
        self.now = time.time() + 1
        refused = self.line_call('좋아 보여, 나중에 다시 볼게', action='confirm_terms', line=line, terms_version='1')
        self.assertIn(msg('lines.refused_terms_owner_only'), str(refused))
        self.assertIsNone(self.status(line)['running'])
        engine = self.use_judge(True)
        confirmed = self.line_call('그 조건 1판으로 확정할게', action='confirm_terms', line=line, terms_version='1')
        self.assertEqual(confirmed['terms_state'], lt.RUNNING)
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_WORDS)
        # #1959: the judgment is asked only about the offer the owner was shown, named with its version.
        [context] = [item[1] for item in engine.asked if item[0] == 'structured' and item[1].purpose == 'offer-accepted']
        self.assertEqual(context.facts['owner_message'], '그 조건 1판으로 확정할게')
        self.assertIn('version 1', context.facts['offer_name'])
        self.assertIn(TERMS['target'], context.facts['open_offer'])
        self.assertFalse([item for item in engine.asked if item[1].purpose == 'explicit-line-change'])

    def test_a_yes_to_other_work_or_an_unsure_answer_confirms_nothing(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.offer(1)
        self.now = time.time() + 1
        answers = iter([({'same_work': False, 'accepts': True}, fixture_confidence()),
                        ({'same_work': True, 'accepts': False}, fixture_confidence()),
                        ({'same_work': True, 'accepts': True}, fixture_confidence(0.6))])

        def shaped(context, _question, _schema):
            if context.purpose != 'offer-accepted':
                return None
            flags, sure = next(answers)
            return StructuredDecision(OUTCOME_DECIDED, {'offer_about': 'a', 'message_about': 'b', **flags}, sure)
        engine = FixtureDecisionEngine(structured=shaped)
        self.service.use_decision_engine(engine)
        for _ in range(3):
            refused = self.line_call('확정해줘', action='confirm_terms', line=line, terms_version='1')
            self.assertIn(msg('lines.refused_terms_owner_only'), str(refused))
        self.assertIsNone(self.status(line)['running'])
        self.assertIsNone(next(answers, None))

    def test_a_local_reply_offer_allows_only_later_owner_words(self):
        brief, _ = self.open_line()
        line = brief['line_id']
        kind = f'{el.NOTICE_TERMS}{line}:1'
        words = 'Confirm version 1 exactly as shown.'
        confirm = {'content': None, 'tool_calls': [call('confirm', 'entrusted_line',
                   action='confirm_terms', line=line, terms_version='1')]}
        self.use_judge(True)

        def reply(body):
            [drafted] = tool_results(body, 'entrusted_line')
            self.assertEqual(drafted['next_step'], msg('lines.terms_drafted_next', version=1))
            self.store.enqueue(words, 'early-confirmation', owner_typed=True, owner_words=True)
            return {'content': 'I drafted version 1 for your review.'}

        self.script = [{'content': None, 'tool_calls': [call('draft', 'entrusted_line',
                        action='draft_terms', line=line, **TERMS)]}, reply]
        offer = self.store.enqueue('Draft the terms.', 'draft-reply', owner_typed=True, owner_words=True)
        self.assertTrue(self.service.run_one())
        self.assertIsNone(self.store.notification_of(offer, kind))

        self.script = [confirm, {'content': 'I read the request.'}]
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.judge.seen, [])
        self.assertIsNone(self.status(line)['running'])

        self.script = [confirm, {'content': 'I read the request.'}]
        self.store.enqueue(words, 'later-confirmation', owner_typed=True, owner_words=True)
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.status(line)['state'], lt.RUNNING)
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_WORDS)
        self.assertIn(TERMS['target'], self.store.job(offer)['response'])

    def test_telegram_blockquote_does_not_supply_owner_confirmation(self):
        brief, _ = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.offer(1)
        # The reply is published on the host clock; the owner's next message is dated after it.
        self.now = time.time() + 1
        self.use_judge(True)
        words = 'Confirm version 1 exactly as shown.'
        for metadata in (
            {'entities': [{'type': 'blockquote', 'offset': 0, 'length': len(words)}]},
            {'entities': [{'type': 'expandable_blockquote', 'offset': 0, 'length': len(words)}]},
        ):
            with self.subTest(metadata=metadata):
                self.script = [{'content': None, 'tool_calls': [call('confirm', 'entrusted_line',
                                action='confirm_terms', line=line, terms_version='1')]},
                               {'content': 'I read the quotation.'}]
                work = self.receive(words, **metadata)
                self.assertIsNone(self.status(line)['running'])
                self.assertEqual(self.judge.seen, [])
                self.assertIsNone(self.store.job(work)['owner_typed'])

    def test_a_reply_quoting_part_of_the_offer_is_the_owners_own_answer_2137(self):
        # #2137: Telegram's ``quote`` is the part of Still's message the owner selected; ``text`` holds only what
        # the owner typed.  The reply lost owner standing, so a typed yes to the offer settled nothing.
        brief, _ = self.open_line()
        line = brief['line_id']
        self.draft(line)
        offered = self.offer(1)
        self.now = time.time() + 1
        self.use_judge(True)
        self.script = [{'content': '조건을 확정했어요.'}]
        work = self.receive('yes', reply_to_message={'message_id': offered},
                            quote={'text': 'Version 1 of the terms', 'position': 0})
        self.assertEqual(self.store.job(work)['owner_typed'], 1)
        self.assertEqual([act for act, _items, _target in self.acts], ['yes'])
        self.deliver_all()
        self.assertEqual(self.status(line)['state'], lt.RUNNING)

    def test_the_quoted_part_never_supplies_the_owners_words_2137(self):
        brief, _ = self.open_line()
        line = brief['line_id']
        self.draft(line)
        offered = self.offer(1)
        self.now = time.time() + 1
        self.use_judge(True)
        self.verdict = 'unrelated'
        self.script = [{'content': 'I read the quotation.'}]
        work = self.receive('Please summarize this part.', reply_to_message={'message_id': offered},
                            quote={'text': 'yes', 'position': 0})
        job = self.store.job(work)
        self.assertEqual(job['message'], 'Please summarize this part.')
        # Only the typed text is read as the owner's act; the quoted "yes" is not.
        self.assertEqual([act for act, _items, _target in self.acts], ['Please summarize this part.'])
        self.assertIsNone(self.status(line)['running'])

    def test_queued_owner_words_cannot_confirm_an_offer_delivered_after_they_spoke(self):
        brief, _ = self.open_line()
        line = brief['line_id']
        self.use_judge(True)

        def reply(body):
            # The owner writes while the drafting Work is still running: before its reply is published.
            self.update_id += 1
            self.message_id += 1
            self.service.ingest_update({'update_id': self.update_id, 'message': {
                'message_id': self.message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'},
                'text': 'Yes, confirm version 1.', 'date': int(time.time()) - 1}}, GENERATION)
            return {'content': 'I drafted version 1 for your review.'}

        self.script = [{'content': None, 'tool_calls': [call('draft', 'entrusted_line',
                        action='draft_terms', line=line, **TERMS)]}, reply]
        self.receive('Draft the terms.')
        self.offer(1)
        self.script = [{'content': None, 'tool_calls': [call('confirm', 'entrusted_line',
                        action='confirm_terms', line=line, terms_version='1')]},
                       {'content': 'I read the request.'}]
        self.assertTrue(self.service.run_one())
        self.assertIsNone(self.status(line)['running'])
        self.assertEqual(self.judge.seen, [])

    def test_an_unattended_run_or_untyped_work_proposes_but_never_confirms(self):
        brief, _work = self.open_line(recurrence=None)
        line = brief['line_id']
        self.use_judge(True)
        [row] = self.work_rows(line)
        steps = [{'content': None, 'tool_calls': [call('d', 'entrusted_line', action='draft_terms', line=line, **TERMS)]},
                 {'content': None, 'tool_calls': [call('c', 'entrusted_line', action='confirm_terms', line=line,
                                                       terms_version='1')]},
                 {'content': '조건을 제안했어요.'}]
        bodies = self.run_line(row, steps)
        results = [item for body in bodies for item in tool_results(body, 'entrusted_line')]
        self.assertTrue(any(isinstance(item, dict) and item.get('terms_state') == lt.DRAFT for item in results), results)
        self.assertTrue(any(msg('lines.refused_terms_owner_only') in str(item) for item in results), results)
        self.assertIsNone(self.status(line)['running'])
        # A Work the owner did not type (a replayed or continued turn) cannot confirm either.
        self.script = [{'content': None, 'tool_calls': [call('c', 'entrusted_line', action='confirm_terms', line=line,
                                                            terms_version='1')]}, {'content': '확인했어요.'}]
        self.receive('확정해 줘', owner_typed=False)
        self.assertIsNone(self.status(line)['running'])
        with self.store.db() as db:
            self.assertFalse(db.execute('SELECT 1 FROM tool_events WHERE tool=?', (lt.CONFIRMED_EVENT,)).fetchone())

    def test_a_stale_version_is_not_running_and_an_amendment_waits_for_its_own_confirmation(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.accept(1)
        # The owner's AI proposes an amendment; version 1 keeps applying until the owner confirms version 2.
        amended = self.draft(line, words='손실 한도를 줄이자', largest_loss='원금의 5%', terms_version='1')
        self.assertEqual((amended['terms']['version'], amended['terms_state']), (2, lt.AMENDED))
        status = self.status(line)
        self.assertEqual((status['running']['version'], status['pending']['version']), (1, 2))
        second_id = self.offer(2)
        # #1953: the reply shows what changes, not the terms that stay or the internal version number.
        shown = self.reply_text(second_id)
        self.assertIn(msg('lines.terms_item_largest_loss', value='원금의 5%'), shown)
        for same in (TERMS['target'], TERMS['horizon'], TERMS['constraints'], TERMS['defaults'], '2판', '1판'):
            self.assertNotIn(same, shown)
        # A third draft before the owner answered makes version 2's reply stale: nothing is confirmed.
        self.draft(line, words='기한을 늘리자', horizon='2028-06-30', terms_version='2')
        self.react(second_id)
        self.assertEqual(self.status(line)['running']['version'], 1)
        # A draft written against an old version is refused, and the newer one is kept.
        conflict = self.draft(line, words='다시', terms_version='1')
        self.assertIn(msg('lines.refused_terms_version_conflict', detail='3'), str(conflict))
        self.accept(3)
        status = self.status(line)
        self.assertEqual((status['state'], status['running']['version'], status['pending']), (lt.RUNNING, 3, None))

    def test_the_outcome_judgment_of_a_run_reads_which_terms_the_owner_confirmed_1986(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        row = self.service.preparations.create(
            kind='prepare', goal='act once the terms are confirmed', due_at=self.now + 60, timezone='Asia/Seoul', recurrence=None,
            channel='web', created_from='owner-work', state=prep.STATE_SCHEDULED,
            accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
        run = self.store.job(self.store.enqueue(row['goal_text'], prep.request_key(row['id'], row['due_at'])))
        told = lambda: self.service.preparations_service.work_schedule_fact(run)
        waiting = msg('lines.terms_pending', version=1, defaults=TERMS['defaults'])
        self.assertNotIn(waiting, told())
        self.draft(line)
        self.assertIn(waiting, told())
        self.accept(1)
        confirmed = self.status(line)['running']['confirmed_at']
        self.assertIn(msg('preparations.schedule_terms', version=1, at=prep.local_text(confirmed, 'Asia/Seoul')), told())
        self.assertNotIn(waiting, told())

    def test_a_passed_horizon_ends_the_terms(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line, horizon='2020-01-01')
        self.accept(1)
        self.assertEqual(self.status(line)['state'], lt.ENDED)


class OrderedFirstTermsTests(_TermsCase):
    """#2258: first terms the owner's own message orders apply at once; anything less is asked as before."""

    def setUp(self):
        super().setUp()
        brief, self.work = self.open_line()
        self.line = brief['line_id']
        self.use_judge(True)

    def test_ordered_first_terms_run_at_once_and_the_reply_tells_them_all(self):
        self.judge.first = [('', '')]
        saved = self.draft(self.line, words='이 조건으로 지금 시작해')
        self.assertEqual((saved['terms_state'], saved['next_step']),
                         (lt.RUNNING, msg('lines.first_terms_applied_next', version=1)))
        status = self.status(self.line)
        self.assertEqual((status['running']['confirmed_by'], status['pending']), (lt.BY_REQUEST, None))
        [asked] = self.judge.first_seen
        self.assertEqual(asked['owner_message'], '이 조건으로 지금 시작해')
        for name in ('target', 'largest_loss', 'horizon', 'constraints', 'defaults'):
            self.assertIn(TERMS[name], asked['proposed_terms'])
        self.deliver_all()
        message_id = self.service.telegram_turns.get(self.drafted_in(self.line, 1))['reply_message_id']
        shown = self.reply_text(message_id)
        for name in ('target', 'largest_loss', 'horizon', 'constraints', 'defaults'):
            self.assertIn(TERMS[name], shown)
        self.assertNotIn(msg('lines.terms_none_applies'), shown)
        self.assertNotIn(msg('lines.rules_undo_in_reply'), shown)
        # There is no earlier version to put back, so a reaction undoes nothing.
        self.verdict = 'decline'
        self.react(message_id, '👎')
        self.assertEqual(self.status(self.line)['running']['version'], 1)

    def test_what_the_message_leaves_open_is_asked(self):
        self.judge.first = [('how much may be put at risk', '')]
        self.assertEqual(self.draft(self.line, words='알아서 굴려 줘')['terms_state'], lt.DRAFT)
        self.assertIsNone(self.status(self.line)['running'])
        self.assertIn(msg('lines.terms_none_applies'), self.reply_text(self.offer(1, self.line)))

    def test_terms_against_the_order_go_back_once_then_to_the_owner(self):
        handle = self.service.line_handler(self.store.job(self.work))
        self.judge.first = [('', 'a condition the owner did not name')] * 2
        fields = {**TERMS, 'action': 'draft_terms', 'line': self.line}
        first = handle(fields)
        self.assertEqual((first['terms_saved'], first['next_step']),
                         (False, msg('lines.first_terms_rewrite_next', detail='a condition the owner did not name')))
        self.assertEqual(handle(fields)['terms_state'], lt.DRAFT)
        self.assertIsNone(self.status(self.line)['running'])

    def test_a_corrected_text_of_the_same_work_applies(self):
        self.judge.first = [('', 'a condition the owner did not name'), ('', '')]
        fields = {**TERMS, 'action': 'draft_terms', 'line': self.line}
        self.script = [{'content': None, 'tool_calls': [call('a', 'entrusted_line', **fields)]},
                       {'content': None, 'tool_calls': [call('b', 'entrusted_line', **{**fields, 'constraints': '-'})]},
                       {'content': '시작했어요.'}]
        self.receive('이 조건으로 지금 시작해')
        self.assertEqual(self.status(self.line)['running']['constraints'], '')

    def test_a_later_message_does_not_apply_an_earlier_open_draft(self):
        self.draft(self.line)
        self.judge.first, self.judge.first_seen[:] = [('', '')], []
        self.draft(self.line, words='다시 적어 줘', terms_version='1', target='1년 동안 9% 늘리기')
        self.assertEqual((self.judge.first_seen, self.status(self.line)['running']), ([], None))

    def test_an_untyped_work_and_a_missing_verdict_are_asked(self):
        self.use_judge(True)
        original = self.judge.structured

        def none_for_first(context, question, schema, valid=None):
            if context.purpose == 'first-terms-ordered':
                return StructuredDecision('unavailable', None, fixture_confidence())
            return original(context, question, schema, valid)
        self.judge.structured = none_for_first
        self.assertEqual(self.draft(self.line)['terms_state'], lt.DRAFT)
        with patch.object(self.service, 'owner_typed_work', return_value=False), \
                patch.object(self.service.preparations_service, 'own_running_row', return_value={'line_id': self.line}):
            self.judge.structured, self.judge.first, self.judge.first_seen[:] = original, [('', '')], []
            handle = self.service.line_handler(self.store.job(self.drafted_in(self.line, 1)))
            handle({'action': 'draft_terms', 'line': self.line, **{**TERMS, 'target': '1년 동안 7% 늘리기'}})
        self.assertEqual((self.judge.first_seen, self.status(self.line)['running']), ([], None))


class OrderedChangeTests(_TermsCase):
    """#2182: a change to running terms the owner orders in their own message applies at once, told with its undo."""

    def setUp(self):
        super().setUp()
        brief, _work = self.open_line()
        self.line = brief['line_id']
        self.draft(self.line)
        self.accept(1)
        self.use_judge(True)

    def order(self, words='앞으로는 9% 목표로 해', **fields):
        return self.line_call(words, action='draft_terms', line=self.line, terms_version=str(self.latest()),
                              **{'summary': '바꿔요', **fields})

    def latest(self):
        with self.store.db() as db:
            return self.service.preparations_service.terms_service.terms.latest(self.line, db)['version']

    def running(self):
        return self.status(self.line)['running']

    def told_in(self, version):
        self.deliver_all()
        return self.service.telegram_turns.get(self.drafted_in(self.line, version))['reply_message_id']

    def test_an_ordered_change_runs_at_once_and_the_reply_tells_it_with_its_undo(self):
        saved = self.order(target='1년 동안 9% 늘리기')
        self.assertEqual((saved['terms']['version'], saved['terms_state'], saved['next_step']),
                         (2, lt.RUNNING, msg('lines.terms_applied_next', version=2)))
        self.assertEqual((self.running()['confirmed_by'], self.status(self.line)['pending']), (lt.BY_REQUEST, None))
        # The judge read the owner's words against the changed field alone, with what it was before.
        [asked] = self.judge.seen
        self.assertIn(f"Target: now {TERMS['target']} -> changed to 1년 동안 9% 늘리기", asked)
        self.assertNotIn(TERMS['constraints'], asked)
        shown = self.reply_text(self.told_in(2))
        self.assertIn(msg('lines.terms_item_target', value='1년 동안 9% 늘리기'), shown)
        self.assertIn(msg('lines.rules_undo_in_reply'), shown)
        self.assertNotIn(TERMS['horizon'], shown)

    def test_declining_the_reply_puts_the_earlier_terms_back_once(self):
        self.order(target='1년 동안 9% 늘리기', review_every_days='7')
        self.assertEqual(self.service.lines.current(self.line)['account_every_days'], 7)
        message_id = self.told_in(2)
        self.verdict = 'decline'
        self.react(message_id, '👎')
        self.deliver_all()
        back = self.running()
        self.assertEqual((back['version'], back['target'], back['confirmed_by']), (3, TERMS['target'], lt.BY_UNDO))
        self.assertEqual(self.service.lines.current(self.line)['account_every_days'], 3)
        self.assertIn(msg('lines.terms_undone'), json.dumps(self.telegram, ensure_ascii=False))
        self.react(message_id, '👎')   # nothing is open on that reply any more
        self.assertEqual(self.latest(), 3)

    def test_an_undo_after_a_later_change_reverts_nothing(self):
        self.order(target='1년 동안 9% 늘리기')
        message_id = self.told_in(2)
        self.order('기한은 2028년 6월까지', horizon='2028-06-30')
        self.verdict = 'decline'
        self.react(message_id, '👎')
        self.assertEqual((self.running()['version'], self.running()['target']), (3, '1년 동안 9% 늘리기'))

    def test_changes_of_one_work_are_one_set(self):
        first = [call('a', 'entrusted_line', action='draft_terms', line=self.line, terms_version='1',
                      target='1년 동안 9% 늘리기', summary='하나')]
        second = [call('b', 'entrusted_line', action='draft_terms', line=self.line, terms_version='2',
                       constraints='레버리지와 공매도 없이', summary='둘')]
        self.script = [{'content': None, 'tool_calls': first}, {'content': None, 'tool_calls': second}, {'content': '바꿨어요.'}]
        self.receive('9% 목표로 하고 공매도도 하지 마')
        self.assertEqual(self.running()['version'], 3)
        message_id = self.told_in(3)
        shown = self.reply_text(message_id)
        self.assertIn('1년 동안 9% 늘리기', shown)
        self.assertIn('레버리지와 공매도 없이', shown)
        self.verdict = 'decline'
        self.react(message_id, '👎')
        self.assertEqual((self.running()['target'], self.running()['constraints']), (TERMS['target'], TERMS['constraints']))

    def test_a_method_rule_replaced_with_the_terms_is_undone_with_them(self):
        before = ['예전 방식으로 한다']
        self.line_call('방식을 정하자', action='revise', line=self.line, rule=before[0], rule_scope='standing',
                       expected_version=str(self.service.lines.current(self.line)['version']))
        brief = self.service.lines.current(self.line)
        self.assertEqual([rule['text'] for rule in brief['rules']], before)
        self.order(target='1년 동안 9% 늘리기', drop_rule='1', method_rule='새 방식으로 한다', expected_version=str(brief['version']))
        self.assertIn('새 방식으로 한다', [rule['text'] for rule in self.service.lines.current(self.line)['rules']])
        message_id = self.told_in(2)
        self.assertIn('새 방식으로 한다', self.reply_text(message_id))
        self.verdict = 'decline'
        self.react(message_id, '👎')
        self.assertEqual([rule['text'] for rule in self.service.lines.current(self.line)['rules']], before)
        self.assertEqual(self.running()['target'], TERMS['target'])

    def test_undo_takes_back_the_rules_too_when_a_later_call_moved_the_brief_on(self):
        before = ['예전 방식으로 한다', '두 번째 규칙']
        for rule in before:
            self.line_call('방식을 정하자', action='revise', line=self.line, rule=rule, rule_scope='standing',
                           expected_version=str(self.service.lines.current(self.line)['version']))
        brief = self.service.lines.current(self.line)
        self.script = [
            {'content': None, 'tool_calls': [call('a', 'entrusted_line', action='draft_terms', line=self.line, terms_version='1',
                                                  drop_rule='1', method_rule='새 방식으로 한다', summary='하나',
                                                  expected_version=str(brief['version']))]},
            {'content': None, 'tool_calls': [call('b', 'entrusted_line', action='draft_terms', line=self.line, terms_version='2',
                                                  review_every_days='7', summary='둘')]},
            {'content': '바꿨어요.'}]
        self.receive('새 방식으로 하고 점검은 일주일마다')
        self.assertEqual((self.running()['version'], self.running()['review_every_days']), (3, 7))
        self.verdict = 'decline'
        self.react(self.told_in(3), '👎')
        after = self.service.lines.current(self.line)
        # The same rules in the same order, with the owner turn each came from.
        self.assertEqual((after['rules'], after['account_every_days']), (brief['rules'], 3))
        self.assertEqual(self.running()['review_every_days'], 3)

    def test_an_applied_change_is_told_and_undoable_while_a_newer_draft_waits(self):
        self.script = [
            {'content': None, 'tool_calls': [call('a', 'entrusted_line', action='draft_terms', line=self.line, terms_version='1',
                                                  target='1년 동안 9% 늘리기', summary='하나')]},
            {'content': None, 'tool_calls': [call('b', 'entrusted_line', action='draft_terms', line=self.line, terms_version='2',
                                                  largest_loss='원금의 5%', summary='둘')]},
            {'content': '바꿨어요.'}]
        self.receive('9% 목표로 하고 손실은 5%까지만')
        status = self.status(self.line)
        self.assertEqual((status['running']['version'], status['pending']['version']), (2, 3))
        message_id = self.told_in(3)
        shown = self.reply_text(message_id)
        for told in (msg('lines.terms_item_target', value='1년 동안 9% 늘리기'), msg('lines.rules_undo_in_reply'),
                     msg('lines.terms_item_largest_loss', value='원금의 5%')):
            self.assertIn(told, shown)
        # Both are open on the reply; undoing the applied change also withdraws the draft written on top of it.
        with self.store.db() as db:
            terms = self.service.preparations_service.terms_service
            work = self.drafted_in(self.line, 3)
            [(found, _text)] = terms.reply_applied_terms(work, db)
            self.assertEqual(len(terms.reply_offers(work, db)), 1)
        self.assertTrue(terms.undo_applied(found, self.store.job(work)))
        status = self.status(self.line)
        self.assertEqual((status['running']['target'], status['running']['largest_loss'], status['pending']),
                         (TERMS['target'], TERMS['largest_loss'], None))

    def test_a_change_too_long_for_the_reply_is_told_by_a_notice_whose_button_undoes_it(self):
        with patch('personal_agent.line_terms_service.TELEGRAM_RESULT_PREVIEW_CHARS', 700):
            self.order(constraints='조건 ' * 300)
        self.deliver_all()
        notice = self.store.notification_of(self.drafted_in(self.line, 2), f'{el.NOTICE_TERMS_APPLIED}{self.line}:2')
        self.assertEqual(notice['state'], 'sent')
        [data] = [button['callback_data'] for _method, body in self.telegram
                  for row in ((body or {}).get('reply_markup') or {}).get('inline_keyboard') or [] for button in row
                  if button.get('callback_data', '').endswith(':undo')]
        self.tap(data, notice['message_id'])
        self.assertEqual((self.running()['version'], self.running()['constraints']), (3, TERMS['constraints']))

    def test_what_the_owner_did_not_order_still_waits(self):
        # The loss limit is confirmed whatever the words say, and no judgment is asked for it.
        self.assertEqual(self.order('손실은 5%까지만', largest_loss='원금의 5%')['terms_state'], lt.AMENDED)
        self.assertEqual(self.judge.seen, [])
        # A no from the judgment keeps the draft waiting.
        self.use_judge(False)
        self.assertEqual(self.order('요즘 어때?', target='1년 동안 20% 늘리기')['terms_state'], lt.AMENDED)
        self.assertEqual(self.running()['version'], 1)

    def test_a_text_that_drops_a_limit_is_sent_back_to_the_ai_once_then_to_the_owner(self):
        self.judge.conflicts = ['레버리지 제한이 빠졌어요']
        steps = lambda *texts: [{'content': None, 'tool_calls': [call(f'd{n}', 'entrusted_line', action='draft_terms',
                                                                      line=self.line, terms_version='1', constraints=text,
                                                                      summary='바꿔요')]} for n, text in enumerate(texts)]
        told = []
        self.script = [*steps('공매도 없이', '레버리지와 공매도 없이'),
                       lambda body: told.extend(tool_results(body, 'entrusted_line')) or {'content': '바꿨어요.'}]
        self.receive('공매도도 하지 마')
        self.assertEqual((told[0]['terms_saved'], told[0]['next_step']),
                         (False, msg('lines.terms_rewrite_next', detail='레버리지 제한이 빠졌어요')))
        # Nothing was saved for the first text; the corrected one runs as version 2.
        self.assertEqual((self.running()['version'], self.running()['constraints']), (2, '레버리지와 공매도 없이'))
        self.judge.conflicts = ['또 빠졌어요', '아직 빠졌어요']
        self.script = [*steps('하나', '둘'), {'content': '확인해 주세요.'}]
        for step in self.script[:2]:
            step['tool_calls'][0]['function']['arguments'] = step['tool_calls'][0]['function']['arguments'].replace(
                '"terms_version": "1"', '"terms_version": "2"')
        self.receive('하루 한 번만 해')
        self.assertEqual((self.running()['version'], self.status(self.line)['pending']['constraints']), (2, '둘'))

    def test_no_verdict_keeps_the_change_waiting(self):
        original = self.judge.structured
        self.judge.structured = lambda context, *rest, **more: (
            StructuredDecision('unavailable', None, fixture_confidence()) if context.purpose == 'terms-change-ordered'
            else original(context, *rest, **more))
        self.order(target='1년 동안 9% 늘리기')
        self.assertEqual(self.running()['version'], 1)

    def test_a_run_or_an_untyped_work_never_applies_a_change(self):
        fields = {'action': 'draft_terms', 'line': self.line, 'terms_version': '1', 'target': '1년 동안 30% 늘리기', 'summary': '제안'}
        self.script = [{'content': None, 'tool_calls': [call('d', 'entrusted_line', **fields)]}, {'content': '제안해요.'}]
        self.receive('30%로 바꿔', owner_typed=False)
        row = self.service.preparations.create(
            kind='prepare', goal='판단', due_at=self.now + 60, timezone='Asia/Seoul', recurrence=None, channel='web',
            created_from='owner-work', state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=self.line)
        self.run_line(row, [{'content': None, 'tool_calls': [call('d', 'entrusted_line', **fields)]}, {'content': '제안했어요.'}])
        self.assertEqual((self.latest(), self.status(self.line)['state']), (2, lt.AMENDED))
        self.assertEqual(self.running()['version'], 1)
        self.assertEqual(self.judge.seen, [])

    def test_ended_terms_are_set_again_with_the_owners_confirmation(self):
        with self.store.db() as db:
            terms = self.service.preparations_service.terms_service
            saved = terms.terms.draft(self.line, None, 1, {key: terms.terms.version(self.line, 1, db)[key] for key in lt.FIELDS}
                                      | {'horizon': '2020-01-01'}, db)
            terms.terms.confirm(self.line, 2, saved['digest'], by=lt.BY_BUTTON, work_id=None, db=db)
        self.order('2028년까지 계속해', horizon='2028-12-31')
        self.assertEqual((self.running()['version'], self.judge.seen), (2, []))


class ReviewTests(_TermsCase):
    def test_reviews_follow_the_confirmed_cadence(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.assertEqual(self.account_row(line)['recurrence'], el.account_rule(7))
        self.draft(line)
        # A draft changes no schedule.
        self.assertEqual(self.account_row(line)['recurrence'], el.account_rule(7))
        self.accept(1)
        account = self.account_row(line)
        self.assertEqual(account['recurrence'], el.account_rule(3))
        self.assertEqual(self.service.lines.current(line)['account_every_days'], 3)
        self.assertLessEqual(account['due_at'], self.now + 3 * 86400)
        for row in self.work_rows(line):
            self.service.preparations.cancel(row['id'])
        seen = json.dumps(self.run_line(account)[0]['messages'], ensure_ascii=False)
        self.assertIn(msg('lines.terms_review'), seen)
        self.assertIn(TERMS['target'], seen)

    def test_an_unanswered_review_is_told_once_and_again_only_after_an_answer(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.accept(1)
        terms_service = self.service.preparations_service.terms_service
        account = self.account_row(line)
        note = msg('lines.terms_unanswered', version=1)
        texts = []
        for work in ('review-1', 'review-2', 'review-3'):
            self.now += 3 * 86400
            texts.append(terms_service.run_text({'id': work}, account))
        self.assertEqual([note in text for text in texts], [False, True, False])
        self.assertEqual(self.status(line)['state'], lt.REVIEW)
        # The owner answers: continue.  The next review asks again; one more silence is told once more.
        self.use_judge(True)
        kept = self.line_call('이대로 계속해', action='continue_terms', line=line)
        self.assertEqual(kept['terms_state'], lt.RUNNING)
        texts = []
        for work in ('review-4', 'review-5'):
            self.now += 3 * 86400
            texts.append(terms_service.run_text({'id': work}, account))
        self.assertEqual([note in text for text in texts], [False, True])
        # A run of the line that is not the account reads the terms as criteria and opens no review.
        [row] = self.work_rows(line)
        plain = terms_service.run_text({'id': 'run-1'}, row)
        self.assertIn(TERMS['target'], plain)
        self.assertNotIn(msg('lines.terms_review'), plain)


class StopAndAuthorityTests(_TermsCase):
    def test_one_owner_message_stops_new_actions_and_unwinding_is_asked(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.accept(1)
        stopped = self.line_call('이 일 그만해', action='stop', line=line, scope='line')
        self.assertIn(msg('lines.terms_stop_unwind'), stopped['next_step'])
        self.assertEqual(self.service.lines.current(line)['state'], el.STATE_STOPPED)
        self.assertFalse([row for row in self.service.preparations_service.line_rows(line)
                          if row['state'] in prep.ACTIVE_STATES])
        self.assertEqual(self.status(line)['state'], lt.ENDED)
        # A stopped line's terms are not confirmed or drafted again.
        self.use_judge(True)
        self.assertIn(msg('lines.refused_line_stopped'), str(self.draft(line, terms_version='1')))

    def test_terms_grant_nothing_and_no_authorizing_path_reads_them(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        with self.store.db() as db:
            before_roots = db.execute('SELECT count(*) FROM owner_roots').fetchone()[0]
        before_rows = {row['id']: (row['accepted_by'], row['state']) for row in self.service.preparations.rows()}
        self.draft(line)
        self.accept(1)
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM owner_roots').fetchone()[0], before_roots)
        after_rows = {row['id']: (row['accepted_by'], row['state']) for row in self.service.preparations.rows()}
        self.assertEqual({key: after_rows[key] for key in before_rows}, before_rows)
        # The terms format has no authority, rung, Grant or amount field, and refuses one.
        with self.assertRaises(lt.TermsRefusal):
            lt.validate({**TERMS, 'amount': '1000000'})
        self.assertFalse({'authority', 'rung', 'grant', 'amount', 'cap'} & set(lt.FIELDS))
        # No module that decides authority imports the terms.
        root = Path(__file__).resolve().parents[1] / 'src' / 'personal_agent'
        for name in ('payment_authority.py', 'owner_roots.py', 'trust_record.py', 'self_set_writes.py',
                     'connector_contract.py', 'api_requests.py', 'folder_grants.py', 'local_folder_authority.py'):
            text = (root / name).read_text(encoding='utf-8')
            with self.subTest(module=name):
                self.assertNotIn('line_terms', text)
                self.assertNotIn("'terms:'", text)

    def test_forgetting_the_line_forgets_its_terms_and_undo_restores_them(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        receipt = OwnerForget(self.store).forget('local-owner', el.REF_PREFIX + line)
        self.assertIsNone(self.status(line))
        OwnerForget(self.store).undo('local-owner', receipt['receipt'])
        self.assertEqual(self.status(line)['pending']['version'], 1)


class ThePeriodKeepsTheLineOpenTests(_TermsCase):
    """#1992: a line whose confirmed period still runs is not closed when its scheduled work ends."""

    def line_with_one_run(self, *, confirmed):
        brief, _ = self.open_line(recurrence=None)
        line = brief['line_id']
        self.draft(line)
        if confirmed:
            self.accept(1, line)
        due = self.account_row(line)['due_at']
        [work] = self.work_rows(line)
        self.run_line(work)
        self.assertFalse(self.live(line))
        return line, due

    def live(self, line):
        with self.store.db() as db:
            return self.service.preparations.line_has_live_work(db, line)

    def account_texts(self, line):
        bodies = self.run_line(self.account_row(line), [{'content': '지금 예약된 작업이 없어요.'}])
        return json.dumps([body['messages'] for body in bodies], ensure_ascii=False)

    def test_the_account_keeps_its_cadence_and_says_nothing_is_scheduled(self):
        line, due = self.line_with_one_run(confirmed=True)
        account = self.account_row(line)
        self.assertEqual((account['state'], account['due_at']), (prep.STATE_SCHEDULED, due))
        self.assertIsNotNone(self.service.preparations.line_resume_target(line))
        text = self.account_texts(line)
        self.assertIn(msg('lines.account_idle'), text)
        self.assertNotIn(msg('lines.account_closing'), text)
        after = self.service.preparations.get(account['id'])
        self.assertEqual(after['state'], prep.STATE_SCHEDULED)
        self.assertGreater(after['due_at'], self.now)

    def test_an_unconfirmed_draft_or_an_ended_period_closes_the_line_as_before(self):
        line, _ = self.line_with_one_run(confirmed=False)
        self.assertLessEqual(self.account_row(line)['due_at'], self.now)
        self.assertIn(msg('lines.account_closing'), self.account_texts(line))

    def test_the_period_ends_after_its_last_day(self):
        line, _ = self.line_with_one_run(confirmed=True)
        with self.store.db() as db:
            self.assertTrue(self.service.preparations.line_goes_on(db, line))
            self.now += 800 * 86400
            self.assertFalse(self.service.preparations.line_goes_on(db, line))


class AWaitingDraftHoldsNothingTests(_TermsCase):
    def test_a_run_reads_the_confirmed_terms_and_that_the_newer_draft_holds_nothing_1994(self):
        """#1994: the confirmed version stays in force beside a newer draft, in what a run of the line reads."""
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.accept(1)
        self.draft(line, words='손실 한도를 더 줄인 안도 보여 줘', terms_version='1', largest_loss='원금의 5%',
                   defaults='장 초반에는 전일 고가 돌파로 판단')
        status = self.status(line)
        self.assertEqual((status['running']['version'], status['pending']['version']), (1, 2))
        [row] = self.work_rows(line)
        run = self.store.job(self.store.enqueue(row['goal_text'], prep.request_key(row['id'], row['due_at'])))
        told = self.service.preparations_service.line_run_input(run, row)
        self.assertIn(TERMS['largest_loss'], told)
        # The method the AI filled in is told to the run; a loss limit only the draft changes is not.
        self.assertIn(msg('lines.terms_pending', version=2, defaults='장 초반에는 전일 고가 돌파로 판단'), told)
        self.assertNotIn('원금의 5%', told)
