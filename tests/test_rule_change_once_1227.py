"""#1227: rule changes from one owner Work reach the owner once, as what changed.

Evidence class: model-free, fixture transports (as ``test_entrusted_lines_798``): a scripted
compatible-API model, a recording Telegram transport, a FixtureDecisionEngine and a fake clock;
the real QuickStore, ``AgentService``, ``run_agent`` and ``Capabilities`` run unchanged.  No live
model, Telegram or provider is contacted, and none is claimed.
"""
from personal_agent import entrusted_lines as el
from personal_agent.line_terms_service import REPLY_OFFER_EVENT
from personal_agent.messages import msg
from owner_act_script import with_owner_acts
from test_preparations import CHAT, GENERATION

import test_entrusted_lines_798 as lines798
from test_entrusted_lines_798 import TASK, _LineCase, tool_results
from test_preparations import call

RULE_A = '거래가 없어도 한 시간마다 보고하기'
RULE_B = '20시 전까지만 하기'
KEPT = '하루 10만원까지만'


class _OnceCase(_LineCase):
    def revise_calls(self, work_text, *calls):
        """One owner message in which the AI makes several ``entrusted_line`` calls; returns their results."""
        seen = []
        steps = [(lambda body, args=args: {'content': None, 'tool_calls': [call(f'line{index}', 'entrusted_line', **args)]})
                 for index, args in enumerate(calls)]

        def answer(body):
            seen.extend(tool_results(body, 'entrusted_line'))
            return {'content': '알겠습니다.'}

        self.script = [*steps, answer]
        work = self.receive(work_text)
        return work, seen

    def rule_notices(self):
        """Every message that told a rule change: #1920's reply closing with it, or a rule notice."""
        return [body for body in self.sends() if msg('lines.rules_changed', title=TASK) in str(body.get('text', ''))]

    def message_id_of(self, body):
        return 9000 + next(index for index, (_method, item) in enumerate(self.telegram, 1) if item is body)

    def undo_data(self, body):
        [[button]] = body['reply_markup']['inline_keyboard']
        self.assertTrue(button['callback_data'].endswith(':undo'))
        return button['callback_data']

    def told(self, body, title=TASK):
        """Each rule-change set ``body`` tells, as its notice text (#1920: a reply's closing sets, undo line aside)."""
        header = msg('lines.rules_changed', title=title)
        text = str(body.get('text', '')).removesuffix('\n\n' + msg('lines.rules_undo_in_reply'))
        return [header + part.rstrip('\n') for part in text.split(header)[1:]]

    def undo(self, body, only=None):
        """Undo what ``body`` told: a notice's Undo button, or (#1920) a reaction on the reply judged as undo."""
        if body.get('reply_markup'):
            return self.tap(self.undo_data(body), self.message_id_of(body))
        self.assertIn(msg('lines.rules_undo_in_reply'), body['text'])
        asked = []
        engine = self.service.decision_engine
        if not getattr(engine, 'answers_owner_acts', False):
            engine.answers_owner_acts = True
            with_owner_acts(engine,
                            lambda act, items: (next(item['id'] for item in items if item['kind'] == 'reply-rules'
                                                     and self.undo_only in item['text']), 'decline', ''), asked=asked)
        self.undo_only = only or ''
        self.service.steer_spawn = lambda task: task()
        self.service.ingest_reaction({
            'chat': {'type': 'private', 'id': CHAT}, 'user': {'id': CHAT}, 'message_id': self.message_id_of(body),
            'new_reaction': [{'type': 'emoji', 'emoji': '👎'}]}, GENERATION)
        self.deliver_all()

    def queued_rule_notices(self, work):
        """Each rule-change set ``work`` tells the owner: a rule notice, or a set its reply tells (#1920)."""
        with self.store.db() as db:
            notices = [dict(row) for row in db.execute('SELECT * FROM telegram_notifications WHERE job_id=? AND kind LIKE ?',
                                                       (work, el.NOTICE_RULE + '%'))]
            told = [dict(row) for row in db.execute("SELECT * FROM tool_events WHERE job_id=? AND tool=? AND status!='notice' "
                                                    "AND json_extract(detail,'$.rule') IS NOT NULL",
                                                    (work, REPLY_OFFER_EVENT))]
        return notices + told

    def clear_opening(self):
        self.deliver_all()
        self.telegram.clear()


class OneNoticeTests(_OnceCase):
    def test_two_rule_changes_in_one_work_are_one_notice_listing_both_and_undo_reverts_both(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        work, results = self.revise_calls('앞으로 거래 없어도 한 시간마다 보고하고, 20시 전까지만 해 줘',
                                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A},
                                          {'action': 'revise', 'line': line_id, 'expected_version': '2', 'rule': RULE_B})
        self.assertEqual([result['version'] for result in results], [2, 3])
        self.assertEqual(len(self.queued_rule_notices(work)), 1)
        self.deliver_all()
        [notice] = self.rule_notices()
        self.assertIn(msg('lines.rule_added', rule=RULE_A), notice['text'])
        self.assertIn(msg('lines.rule_added', rule=RULE_B), notice['text'])
        # No other message restates either rule.
        self.assertEqual([body for body in self.sends() if RULE_A in str(body.get('text'))], [notice])
        self.undo(notice)
        current = self.service.lines.current(line_id)
        # One undo puts back the brief from before the first change of the set, exactly.
        self.assertEqual((current['version'], current['change'], current['rules']), (4, 'undo', []))
        self.assertEqual(current['task'], self.service.lines.version(line_id, 1)['task'])
        # The owner is told it was undone (#1920: in answer to the reaction on the reply that told the change).
        self.assertTrue(any(msg('lines.undone') in str(body.get('text')) for _method, body in self.telegram))

    def test_a_change_set_undo_after_a_later_change_is_stale_and_changes_nothing(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        self.revise_calls('두 가지 규칙 정해 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A},
                          {'action': 'revise', 'line': line_id, 'expected_version': '2', 'rule': RULE_B})
        self.deliver_all()
        [notice] = self.rule_notices()
        # A later owner Work changes the line again before the owner taps Undo.
        self.revise_calls('보고는 30분마다로 해 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '3', 'drop_rule': '1', 'rule': '30분마다 보고하기'})
        self.assertEqual(self.service.lines.current(line_id)['version'], 4)
        self.undo(notice)
        current = self.service.lines.current(line_id)
        self.assertEqual((current['version'], [rule['text'] for rule in current['rules']]), (4, [RULE_B, '30분마다 보고하기']))

    def test_a_change_the_notice_does_not_show_splits_the_set_so_undo_never_reverts_it(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        self.revise_calls('규칙 하나 넣고 이름 바꾸고 하나 더 넣어 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A},
                          {'action': 'revise', 'line': line_id, 'expected_version': '2', 'title': '아침 요약'},
                          {'action': 'revise', 'line': line_id, 'expected_version': '3', 'rule': RULE_B})
        self.deliver_all()
        [reply] = [body for body in self.sends() if msg('lines.rules_changed', title='아침 요약') in str(body.get('text', ''))]
        sets = self.told(reply, title='아침 요약')
        self.assertEqual(len(sets), 2)
        later = next(told for told in sets if RULE_B in told)
        self.assertNotIn(RULE_A, later)
        # #1920: each set is its own answer on the reply; the owner undoes the later one.
        self.undo(reply, only=RULE_B)
        current = self.service.lines.current(line_id)
        # Only the later rule is undone; the title change, which no notice showed, stays.
        self.assertEqual((current['version'], current['title'], [rule['text'] for rule in current['rules']]),
                         (5, '아침 요약', [RULE_A]))

    def test_a_rule_change_made_with_another_field_starts_its_own_set_so_undo_keeps_that_field(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        days = brief['account_every_days']
        self.clear_opening()
        self.revise_calls('규칙 넣고 정리 주기도 바꾸고 하나 더 넣어 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A,
                           'account_every_days': str(days + 7)},
                          {'action': 'revise', 'line': line_id, 'expected_version': '2', 'rule': RULE_B})
        self.deliver_all()
        [reply] = self.rule_notices()
        sets = self.told(reply)
        self.assertEqual(len(sets), 2)
        later = next(told for told in sets if RULE_B in told)
        self.assertNotIn(RULE_A, later)
        self.undo(reply, only=RULE_B)
        current = self.service.lines.current(line_id)
        # Only the later rule is undone; the interval changed alongside the first rule stays.
        self.assertEqual((current['account_every_days'], [rule['text'] for rule in current['rules']]),
                         (days + 7, [RULE_A]))

    def test_a_replacement_in_one_call_reads_before_and_after(self):
        brief, _work = self.open_line(rules=[RULE_A])
        line_id = brief['line_id']
        self.clear_opening()
        self.revise_calls('보고는 30분마다로 바꿔 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'drop_rule': '1', 'rule': '30분마다 보고하기'})
        self.deliver_all()
        [notice] = self.rule_notices()
        self.assertIn(msg('lines.rule_replaced', before=RULE_A, after='30분마다 보고하기'), notice['text'])

    def test_a_rule_added_then_dropped_in_the_same_work_is_not_told(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        self.revise_calls('그 규칙 넣었다가 다시 빼 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A},
                          {'action': 'revise', 'line': line_id, 'expected_version': '2', 'drop_rule': '1'})
        self.deliver_all()
        self.assertEqual(self.rule_notices(), [])
        self.assertFalse([body for body in self.sends() if RULE_A in str(body.get('text'))])

    def test_a_rule_changed_then_undone_before_delivery_is_not_told(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        self.revise_calls('앞으로 한 시간마다 보고해 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A})
        # A second owner Work undoes it before the first Work's notice went out.
        self.revise_calls('아니 방금 거 되돌려 줘', {'action': 'undo', 'line': line_id, 'version': '2'})
        self.assertEqual(self.service.lines.current(line_id)['rules'], [])
        self.deliver_all()
        # #1920: the first reply told the change when it was made; nothing tells it again once it is undone.
        self.assertLessEqual(len([body for body in self.sends() if RULE_A in str(body.get('text'))]), 1)
        with self.store.db() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM telegram_notifications WHERE kind LIKE ?',
                                         (el.NOTICE_RULE + '%',)).fetchone())

    def test_a_web_conversation_says_the_change_in_the_reply_and_queues_no_notice(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        seen = []

        def step(body):
            return {'content': None, 'tool_calls': [call('line', 'entrusted_line', action='revise', line=line_id,
                                                         expected_version='1', rule=RULE_A)]}

        def answer(body):
            seen.extend(tool_results(body, 'entrusted_line'))
            return {'content': '알겠습니다.'}

        self.script = [step, answer]
        work = self.web_turn('앞으로 한 시간마다 보고해 줘', owner_typed=True)
        [result] = seen
        # The reply is the one place it is told: nothing is queued beside it.
        self.assertIn(msg('lines.rule_added', rule=RULE_A), result['next_step'])
        self.assertEqual(self.queued_rule_notices(work), [])


class MoneyOnceTests(_OnceCase):
    touch_money = lines798.MoneyTests.touch_money
    owner_turn = lines798.MoneyTests.owner_turn

    def test_a_money_line_notice_shows_the_changed_rule_with_the_owners_words_and_no_unchanged_rule(self):
        brief, _work = self.open_line(rules=[KEPT])
        self.touch_money(brief)
        self.owner_turn(True)
        self.clear_opening()
        self.revise_calls('앞으로는 20시 전까지만 해 줘',
                          {'action': 'revise', 'line': brief['line_id'], 'expected_version': '1', 'rule': RULE_B})
        self.deliver_all()
        [notice] = self.rule_notices()
        self.assertIn(msg('lines.rule_added', rule=RULE_B), notice['text'])
        self.assertIn('앞으로는 20시 전까지만 해 줘', notice['text'])
        # The unchanged rule and the words it came from are not restated.
        self.assertNotIn(KEPT, notice['text'])
        self.assertNotIn('앞으로 매일 아침 관심 목록 확인해서 정리해 줘', notice['text'])

    def test_dropping_a_money_line_rule_is_told_explicitly(self):
        brief, _work = self.open_line(rules=[KEPT, RULE_B])
        self.touch_money(brief)
        self.owner_turn(True)
        self.clear_opening()
        self.revise_calls('하루 한도는 없애 줘',
                          {'action': 'revise', 'line': brief['line_id'], 'expected_version': '1', 'drop_rule': '1'})
        self.deliver_all()
        [notice] = self.rule_notices()
        self.assertIn(msg('lines.rule_dropped', rule=KEPT), notice['text'])
        self.assertNotIn(RULE_B, notice['text'])

    def test_a_replaced_limit_another_work_put_back_is_told_as_added_not_as_removed(self):
        # Codex review of #1232: a stale "before -> after" would read as the limit being gone.
        brief, _work = self.open_line(rules=[KEPT])
        self.touch_money(brief)
        self.owner_turn(True)
        self.clear_opening()
        first_work, _seen = self.revise_calls('한도를 하루 20만원으로 바꿔 줘',
                          {'action': 'revise', 'line': brief['line_id'], 'expected_version': '1', 'drop_rule': '1', 'rule': '하루 20만원까지만'})
        # A second owner Work puts the earlier limit back before the first notice went out.
        self.revise_calls('아니 10만원 한도도 다시 넣어 줘',
                          {'action': 'revise', 'line': brief['line_id'], 'expected_version': '2', 'rule': KEPT})
        self.assertEqual([rule['text'] for rule in self.service.lines.current(brief['line_id'])['rules']], ['하루 20만원까지만', KEPT])
        self.deliver_all()
        # #1920: each reply tells the change its own Work made, when it made it; the second puts the limit back.
        [first, second] = self.rule_notices()
        self.assertEqual(self.told(first), [msg('lines.rules_changed', title=TASK) + '\n'
                         + msg('lines.rule_replaced', before=KEPT, after='하루 20만원까지만') + ' '
                         + msg('lines.your_words', words='한도를 하루 20만원으로 바꿔 줘')])
        self.assertIn(msg('lines.rule_added', rule=KEPT), second['text'])
        # Answering the first reply now only offers what is still in force: the new limit, as added.
        self.assertNotIn(msg('lines.rule_added', rule=KEPT), first['text'])
        with self.store.db() as db:
            [(_range, now_told)] = self.service.preparations_service.terms_service.reply_rule_changes(first_work, db)
        self.assertIn(msg('lines.rule_added', rule='하루 20만원까지만'), now_told)
        self.assertNotIn(KEPT, now_told)


class LongNoticeTests(_OnceCase):
    def test_a_long_set_of_changes_is_sent_in_parts_with_undo_on_the_last(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        rules = [f'{number:02d} ' + '가' * 296 for number in range(14)]
        self.revise_calls('규칙 열네 개를 정해 줘', *({'action': 'revise', 'line': line_id, 'expected_version': str(number + 1), 'rule': rule}
                                                 for number, rule in enumerate(rules)))
        self.assertEqual(len(self.service.lines.current(line_id)['rules']), 14)
        self.deliver_all()
        sent = [body for body in self.sends() if any(rule in str(body.get('text')) for rule in rules)]
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(len(body['text']) <= 4096 for body in sent))
        # Every rule reaches the owner, and only the last part carries Undo.
        joined = '\n'.join(body['text'] for body in sent)
        self.assertTrue(all(msg('lines.rule_added', rule=rule) in joined for rule in rules))
        self.assertEqual([bool(body.get('reply_markup')) for body in sent], [False] * (len(sent) - 1) + [True])
        last = sent[-1]
        self.undo(last)
        current = self.service.lines.current(line_id)
        self.assertEqual((current['version'], current['rules']), (16, []))


class RewriteNoticeTests(_OnceCase):
    """#1256: a whole rewrite is told as the new rules, the removed ones by count, the owner's words once."""

    touch_money = lines798.MoneyTests.touch_money
    owner_turn = lines798.MoneyTests.owner_turn

    def test_a_money_line_rewrite_lists_new_rules_counts_removed_ones_and_quotes_the_words_once(self):
        old = [KEPT, RULE_A, RULE_B, '11/26 오늘만 매도 제한 해제']
        brief, _work = self.open_line(rules=old)
        line_id = brief['line_id']
        self.touch_money(brief)
        self.owner_turn(True)
        self.clear_opening()
        new = ['예산은 총 10만 원, 현금만', '손실 -2%면 정리', '보고는 추천을 맨 앞에']
        words = '규칙을 아래 세 개로 바꿔 줘. 나머지는 모두 지워.'
        self.revise_calls(words, {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rules': '\n'.join(new)})
        self.deliver_all()
        [notice] = self.rule_notices()
        self.assertEqual(self.told(notice), ['\n'.join([msg('lines.rules_changed', title=TASK),
                                                    *(msg('lines.rule_added', rule=rule) for rule in new),
                                                    msg('lines.rules_dropped_count', count=len(old)),
                                                    msg('lines.your_words', words=words)])])
        for rule in old:
            self.assertNotIn(rule, notice['text'])
        # Undo still puts every removed rule back.
        self.undo(notice)
        self.assertEqual([rule['text'] for rule in self.service.lines.current(line_id)['rules']], old)

    def test_a_rewrite_that_keeps_a_rule_does_not_restate_it_and_counts_only_what_left(self):
        old = [KEPT, RULE_A, RULE_B]
        brief, _work = self.open_line(rules=old)
        line_id = brief['line_id']
        self.owner_turn(True)
        self.clear_opening()
        self.revise_calls('한도만 남기고 30분마다 보고로 바꿔 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rules': KEPT + '\n30분마다 보고하기'})
        self.deliver_all()
        [notice] = self.rule_notices()
        self.assertEqual(self.told(notice), ['\n'.join([msg('lines.rules_changed', title=TASK),
                                                    msg('lines.rule_added', rule='30분마다 보고하기'),
                                                    msg('lines.rules_dropped_count', count=2)])])

    def test_removing_rules_without_new_ones_still_names_each_removed_rule(self):
        brief, _work = self.open_line(rules=[KEPT, RULE_A, RULE_B])
        line_id = brief['line_id']
        self.touch_money(brief)
        self.owner_turn(True)
        self.clear_opening()
        self.revise_calls('한도만 남기고 지워 줘', {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rules': KEPT})
        self.deliver_all()
        [notice] = self.rule_notices()
        self.assertIn(msg('lines.rule_dropped', rule=RULE_A), notice['text'])
        self.assertIn(msg('lines.rule_dropped', rule=RULE_B), notice['text'])
        self.assertNotIn(msg('lines.rules_dropped_count', count=2), notice['text'])

    def test_rules_from_different_owner_words_keep_their_own_words(self):
        brief, _work = self.open_line(rules=[KEPT])
        self.touch_money(brief)
        self.owner_turn(True)
        self.clear_opening()
        line_id = brief['line_id']
        self.revise_calls('거래 없어도 한 시간마다 보고해 줘', {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A})
        self.revise_calls('20시 전까지만 해 줘', {'action': 'revise', 'line': line_id, 'expected_version': '2', 'rule': RULE_B})
        self.deliver_all()
        texts = [notice['text'] for notice in self.rule_notices()]
        self.assertIn(msg('lines.rule_added', rule=RULE_A) + ' ' + msg('lines.your_words', words='거래 없어도 한 시간마다 보고해 줘'), '\n'.join(texts))
        self.assertIn(msg('lines.rule_added', rule=RULE_B) + ' ' + msg('lines.your_words', words='20시 전까지만 해 줘'), '\n'.join(texts))


class InReplyTests(_OnceCase):
    """#1920: the reply of the owner's Work tells the change; a notice only when no sent reply carried it."""

    def test_the_reply_tells_the_change_once_with_no_notice_and_words_on_it_undo_it(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        work, _seen = self.revise_calls('앞으로 거래 없어도 한 시간마다 보고해 줘',
                                        {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A})
        self.deliver_all()
        [reply] = self.rule_notices()
        self.assertTrue(reply['text'].startswith('알겠습니다.'))
        self.assertNotIn('reply_markup', reply)
        with self.store.db() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM telegram_notifications WHERE job_id=? AND kind LIKE ?',
                                         (work, el.NOTICE_RULE + '%')).fetchone())
        self.undo(reply)
        self.assertEqual(self.service.lines.current(line_id)['rules'], [])

    def test_a_reaction_on_another_reply_undoes_nothing(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()
        self.revise_calls('앞으로 거래 없어도 한 시간마다 보고해 줘',
                          {'action': 'revise', 'line': line_id, 'expected_version': '1', 'rule': RULE_A})
        self.deliver_all()
        [reply] = self.rule_notices()
        with_owner_acts(self.service.decision_engine, lambda act, items: (items[0]['id'], 'decline', ''))
        self.service.steer_spawn = lambda task: task()
        self.service.ingest_reaction({'chat': {'type': 'private', 'id': CHAT}, 'user': {'id': CHAT},
                                      'message_id': self.message_id_of(reply) + 50,
                                      'new_reaction': [{'type': 'emoji', 'emoji': '👎'}]}, GENERATION)
        self.assertEqual([rule['text'] for rule in self.service.lines.current(line_id)['rules']], [RULE_A])

    def test_a_change_from_a_work_that_then_failed_keeps_its_notice_and_undo_button(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        self.clear_opening()

        def fail(body):
            raise RuntimeError('model stopped')

        self.script = [{'content': None, 'tool_calls': [call('line', 'entrusted_line', action='revise', line=line_id,
                                                             expected_version='1', rule=RULE_A)]}, fail, fail, fail]
        self.receive('앞으로 거래 없어도 한 시간마다 보고해 줘')
        self.deliver_all()
        [notice] = [body for body in self.rule_notices() if body.get('reply_markup')]
        self.assertIn(msg('lines.rule_added', rule=RULE_A), notice['text'])
        self.undo(notice)
        self.assertEqual(self.service.lines.current(line_id)['rules'], [])

