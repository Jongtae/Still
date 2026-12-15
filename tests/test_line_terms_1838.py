"""#1838: an entrusted line's terms are drafted, confirmed by the owner only, versioned, reviewed and stoppable.

Evidence class: model-free, fixture transports, as ``test_entrusted_lines_798``: a scripted compatible-API model,
a recording Telegram transport, a FixtureDecisionEngine and a fake clock; the real QuickStore, ``AgentService``,
``run_agent`` and ``Capabilities`` run unchanged.  No live model, Telegram or provider is contacted.
"""
import json
from unittest.mock import patch
from pathlib import Path

from personal_agent import entrusted_lines as el
from personal_agent import line_terms as lt
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.decision import OUTCOME_DECIDED, BinaryDecision, FixtureDecisionEngine, StructuredDecision, fixture_confidence
from personal_agent.messages import msg
from personal_agent.owner_forget import OwnerForget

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
    engine = FixtureDecisionEngine(judge=answer, structured=structured)
    engine.seen = seen
    return engine


class _TermsCase(_LineCase):
    def use_judge(self, confirm=True):
        self.judge = judge(confirm)
        self.service.use_decision_engine(self.judge)
        return self.judge

    def draft(self, line_id, words='이 조건으로 맡아 줘', **extra):
        return self.line_call(words, action='draft_terms', line=line_id, **{**TERMS, **extra})

    def status(self, line_id):
        return self.service.preparations_service.terms_service.status(line_id)

    def confirm_button(self, version):
        """The confirm button of the sent notice of ``version``: its callback data and message id."""
        self.deliver_all()
        for index, (method, body) in enumerate(self.telegram, 1):
            markup = (body or {}).get('reply_markup') or {}
            for row in markup.get('inline_keyboard') or []:
                for button in row:
                    if button['callback_data'].endswith(':confirm'):
                        notification = self.store.notification(button['callback_data'].split(':')[1])
                        if notification['kind'].endswith(f':{version}'):
                            return button['callback_data'], 9000 + index
        self.fail(f'no confirm button for terms version {version}')

    def account_row(self, line_id):
        return self.service.preparations_service.line_account_row(line_id)


class ConfirmationTests(_TermsCase):
    def test_omitted_review_cadence_inherits_confirmed_terms_and_draft_uses_last_read(self):
        brief, work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.tap(*self.confirm_button(1))
        handle = self.service.line_handler(self.store.job(work))
        handle({'action': 'read', 'line': line})
        draft = {'action': 'draft_terms', 'line': line,
                 **{key: value for key, value in TERMS.items() if key != 'review_every_days'}}
        revised = handle({**draft, 'summary': 'Synthetic amendment'})
        self.assertEqual((revised['terms']['version'], revised['terms']['review_every_days']), (2, 3))
        self.assertEqual(self.status(line)['running']['version'], 1)
        # The same Work can build on its own draft, but another Work's intervening change is fenced.
        self.assertEqual(handle({**draft, 'summary': 'A second amendment'})['terms']['version'], 3)
        self.draft(line, terms_version='3', summary='An intervening draft')
        with self.assertRaises(ToolError) as refused:
            handle({**draft, 'summary': 'A stale amendment'})
        self.assertEqual(refused.exception.code, 'terms_version_conflict')
        self.assertEqual(self.status(line)['pending']['version'], 4)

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
        data, message_id = self.confirm_button(1)
        sent = next(body for _method, body in self.telegram if body and new_rule in body.get('text', ''))
        self.assertIn(old_rule, sent['text'])
        self.tap(data, message_id)
        self.assertEqual(self.status(line)['running']['version'], 1)
        self.assertEqual([rule['text'] for rule in self.service.lines.current(line)['rules']], [new_rule])

    def test_stale_method_replacement_leaves_terms_and_rules_unchanged(self):
        brief, _work = self.open_line(rules=['Use the initial method'])
        line = brief['line_id']
        self.draft(line, method_rule='Use the proposed method', drop_rule='1', expected_version=str(brief['version']))
        data, message_id = self.confirm_button(1)
        self.line_call('Replace the method with a newer choice', action='revise', line=line,
                       expected_version=str(brief['version']), rules='Use the newer method')
        self.tap(data, message_id)
        self.assertIsNone(self.status(line)['running'])
        self.assertEqual([rule['text'] for rule in self.service.lines.current(line)['rules']], ['Use the newer method'])

    def test_a_draft_does_not_run_until_the_owner_presses_its_button(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        drafted = self.draft(line)
        self.assertEqual((drafted['terms']['version'], drafted['terms_state']), (1, lt.DRAFT))
        self.assertIsNone(self.status(line)['running'])
        data, message_id = self.confirm_button(1)
        sent = next(body for _method, body in self.telegram if body and body.get('reply_markup', {}).get(
            'inline_keyboard', [[{}]])[0][0].get('callback_data') == data)
        self.assertIn(TERMS['summary'], sent['text'])
        self.assertIn(msg('lines.terms_none_applies'), sent['text'])
        self.tap(data, message_id)
        status = self.status(line)
        self.assertEqual((status['state'], status['running']['version'], status['running']['confirmed_by']),
                         (lt.RUNNING, 1, lt.BY_BUTTON))
        # A second press changes nothing.
        self.tap(data, message_id)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tool_events WHERE tool=?", (lt.CONFIRMED_EVENT,)).fetchone()[0], 1)

    def test_typed_words_confirm_only_when_the_owner_asked_for_exactly_that_version(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line)
        with patch('personal_agent.telegram_store.time.time', return_value=self.now):
            self.confirm_button(1)
        self.now += 1
        refused = self.line_call('좋아 보여, 나중에 다시 볼게', action='confirm_terms', line=line, terms_version='1')
        self.assertIn(msg('lines.refused_terms_owner_only'), str(refused))
        self.assertIsNone(self.status(line)['running'])
        engine = self.use_judge(True)
        confirmed = self.line_call('그 조건 1판으로 확정할게', action='confirm_terms', line=line, terms_version='1')
        self.assertEqual(confirmed['terms_state'], lt.RUNNING)
        self.assertIn('version 1', engine.seen[-1])
        self.assertIn(TERMS['summary'], engine.seen[-1])
        self.assertEqual(self.status(line)['running']['confirmed_by'], lt.BY_WORDS)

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
            self.assertIn(TERMS['summary'], drafted['next_step'])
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
        self.assertIn(TERMS['summary'], self.store.job(offer)['response'])

    def test_telegram_blockquote_does_not_supply_owner_confirmation(self):
        brief, _ = self.open_line()
        line = brief['line_id']
        self.draft(line)
        with patch('personal_agent.telegram_store.time.time', return_value=self.now):
            self.confirm_button(1)
        self.now += 1
        self.use_judge(True)
        words = 'Confirm version 1 exactly as shown.'
        for metadata in (
            {'entities': [{'type': 'blockquote', 'offset': 0, 'length': len(words)}]},
            {'entities': [{'type': 'expandable_blockquote', 'offset': 0, 'length': len(words)}]},
            {'quote': {'text': words, 'position': 0}},
        ):
            with self.subTest(metadata=metadata):
                self.script = [{'content': None, 'tool_calls': [call('confirm', 'entrusted_line',
                                action='confirm_terms', line=line, terms_version='1')]},
                               {'content': 'I read the quotation.'}]
                work = self.receive(words if 'entities' in metadata else 'Please summarize the quote.', **metadata)
                self.assertIsNone(self.status(line)['running'])
                self.assertEqual(self.judge.seen, [])
                self.assertIsNone(self.store.job(work)['owner_typed'])

    def test_queued_owner_words_cannot_confirm_an_offer_delivered_after_they_spoke(self):
        brief, _ = self.open_line()
        line = brief['line_id']
        self.draft(line)
        self.use_judge(True)
        self.update_id += 1
        self.message_id += 1
        self.service.ingest_update({'update_id': self.update_id, 'message': {
            'message_id': self.message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'},
            'text': 'Yes, confirm version 1.', 'date': int(self.now)}}, GENERATION)
        with patch('personal_agent.telegram_store.time.time', return_value=self.now + 1):
            self.confirm_button(1)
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
        first, first_id = self.confirm_button(1)
        self.tap(first, first_id)
        # The owner's AI proposes an amendment; version 1 keeps applying until the owner confirms version 2.
        amended = self.draft(line, words='손실 한도를 줄이자', largest_loss='원금의 5%', terms_version='1')
        self.assertEqual((amended['terms']['version'], amended['terms_state']), (2, lt.AMENDED))
        status = self.status(line)
        self.assertEqual((status['running']['version'], status['pending']['version']), (1, 2))
        second, second_id = self.confirm_button(2)
        # A third draft before the owner pressed makes version 2's button stale: nothing is confirmed.
        self.draft(line, words='기한을 늘리자', horizon='2028-06-30', terms_version='2')
        self.tap(second, second_id)
        self.assertEqual(self.status(line)['running']['version'], 1)
        self.assertIn(msg('lines.terms_stale_button'), json.dumps(self.telegram, ensure_ascii=False))
        # A draft written against an old version is refused, and the newer one is kept.
        conflict = self.draft(line, words='다시', terms_version='1')
        self.assertIn(msg('lines.refused_terms_version_conflict', detail='3'), str(conflict))
        third, third_id = self.confirm_button(3)
        self.tap(third, third_id)
        status = self.status(line)
        self.assertEqual((status['state'], status['running']['version'], status['pending']), (lt.RUNNING, 3, None))

    def test_a_passed_horizon_ends_the_terms(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line, horizon='2020-01-01')
        data, message_id = self.confirm_button(1)
        self.tap(data, message_id)
        self.assertEqual(self.status(line)['state'], lt.ENDED)


class ReviewTests(_TermsCase):
    def test_reviews_follow_the_confirmed_cadence(self):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.assertEqual(self.account_row(line)['recurrence'], el.account_rule(7))
        self.draft(line)
        # A draft changes no schedule.
        self.assertEqual(self.account_row(line)['recurrence'], el.account_rule(7))
        data, message_id = self.confirm_button(1)
        self.tap(data, message_id)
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
        data, message_id = self.confirm_button(1)
        self.tap(data, message_id)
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
        data, message_id = self.confirm_button(1)
        self.tap(data, message_id)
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
        data, message_id = self.confirm_button(1)
        self.tap(data, message_id)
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
