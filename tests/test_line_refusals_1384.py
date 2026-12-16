"""#1384: an ``entrusted_line`` refusal names the argument, what was sent and the accepted form.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, ``run_agent`` and
entrusted lines, a scripted model transport and a fake clock. No live model is contacted.
"""
from personal_agent import entrusted_lines as el
from personal_agent import line_decisions as ld
from personal_agent.agent_runtime import ENTRUSTED_LINE_ARGUMENTS, ENTRUSTED_LINE_DESCRIPTION, ToolError
from personal_agent.messages import msg

from test_entrusted_lines_798 import PROMISE, TASK, _LineCase
from test_line_outcome_learning_1284 import HOUR, _Case


class StatedUpFrontTests(_LineCase):
    def test_the_description_states_what_each_action_needs(self):
        for text in ('decide with claim, expectation and settle_after', 'Revise and undo can use the version last read'):
            self.assertIn(text, ENTRUSTED_LINE_DESCRIPTION)
        for name, limit in (('task', el.TASK_CHARS), ('report_promise', el.PROMISE_CHARS),
                            ('open_matters', el.OPEN_CHARS)):
            self.assertIn(f'at most {limit} characters', ENTRUSTED_LINE_ARGUMENTS[name])


class RefusalTests(_LineCase):
    def setUp(self):
        super().setUp()
        self.brief, _work = self.open_line(schedule=False)
        self.line_id = self.brief['line_id']

    def call_line(self, **args):
        return self.line_call('이 일 좀 고쳐 줘', line=self.line_id, **args)

    def unchanged(self):
        self.assertEqual(self.service.lines.current(self.line_id)['version'], self.brief['version'])

    def assert_refused(self, result, code, *sent):
        self.assertEqual(result['code'], code, result)
        self.assertIn(msg('lines.refused_' + code), result['error'])
        for key, values in sent:
            self.assertIn(msg('lines.sent_' + key, **values), result['error'])
        self.unchanged()

    def test_too_long_open_matters_is_not_clipped_and_the_refusal_says_how_long_it_was(self):
        long = '가' * (el.OPEN_CHARS + 7)
        result = self.call_line(action='revise', expected_version='1', open_matters=long)
        self.assert_refused(result, 'line_invalid_open',
                            ('length', {'field': 'open_matters', 'length': len(long)}))
        self.assertNotIn(long[:80], str(result))

    def test_a_missing_or_unreadable_version_is_named(self):
        self.assert_refused(self.call_line(action='revise', open_matters='다음엔 목록만'),
                            'line_version_required', ('missing', {'field': 'expected_version'}))
        self.assert_refused(self.call_line(action='revise', expected_version='latest', open_matters='다음엔 목록만'),
                            'line_version_required', ('value', {'field': 'expected_version', 'value': 'latest'}))
        self.assert_refused(self.call_line(action='undo'), 'line_version_required', ('missing', {'field': 'version'}))

    def test_missing_version_uses_this_works_read_of_the_target_line(self):
        work = self.store.job(self.brief['written_in'])
        handle = self.service.line_handler(work)
        handle({'action': 'read', 'line': self.line_id})
        other = self.service.lines.open(work['id'], task='Another line', report_promise=PROMISE)
        handle({'action': 'read', 'line': other['line_id']})
        revised = handle({'action': 'revise', 'line': self.line_id, 'open_matters': 'fixture note'})
        self.assertEqual(revised['version'], 2)
        with self.assertRaises(ToolError) as refused:
            handle({'action': 'revise', 'line': self.line_id, 'open_matters': 'would overwrite'})
        self.assertEqual(refused.exception.code, 'line_version_conflict')
        handle({'action': 'read', 'line': self.line_id})
        self.assertEqual(handle({'action': 'undo', 'line': self.line_id})['open_matters'], '')

    def test_either_spelling_of_the_read_version_is_held_to_the_same_check(self):
        revised = self.call_line(action='revise', version='1', open_matters='다음엔 목록만')
        self.assertEqual(revised['version'], 2, revised)
        stale = self.call_line(action='revise', version='1', open_matters='덮어쓰기')
        self.assertIn('line_version_conflict', str(stale))
        self.assertIn('line_version_conflict', str(self.call_line(action='revise', expected_version='1', task='x')))
        self.assertEqual(self.service.lines.current(self.line_id)['version'], 2)
        undone = self.call_line(action='undo', expected_version='2')
        self.assertEqual(undone['version'], 3, undone)
        self.assertEqual(self.service.lines.current(self.line_id)['open_matters'], '')

    def test_standing_scope_outside_revise_changes_nothing_and_today_is_refused(self):
        read = self.call_line(action='read', rule_scope='standing')
        self.assertEqual(read['line_id'], self.line_id, read)
        refused = self.call_line(action='read', rule_scope='today')
        self.assert_refused(refused, 'line_invalid_rule_scope',
                            ('value', {'field': 'rule_scope', 'value': 'today'}),
                            ('value', {'field': 'action', 'value': 'read'}))

    def test_mixed_today_and_standing_revision_rolls_back_if_standing_changes_are_invalid(self):
        result = self.call_line(action='revise', expected_version='1', rule_scope='today', rule='Temporary rule',
                                open_matters='x' * (el.OPEN_CHARS + 1))
        self.assert_refused(result, 'line_invalid_open')
        day = self.service.preparations.budget_day(self.service.preparations.clock())
        self.assertEqual(self.service.lines.day_rules(self.line_id, day), [])

    def test_a_today_revision_without_rules_is_still_refused(self):
        refused = self.call_line(action='revise', expected_version='1', rule_scope='today')
        self.assert_refused(refused, 'line_invalid_rule_scope', ('missing', {'field': 'rule'}))

    def test_open_matters_alone_are_saved_whatever_the_rule_scope_says(self):
        saved = self.call_line(action='revise', expected_version='1', rule_scope='today', open_matters='Check the log')
        self.assertEqual((saved['version'], saved['open_matters']), (2, 'Check the log'), saved)
        day = self.service.preparations.budget_day(self.service.preparations.clock())
        self.assertEqual(self.service.lines.day_rules(self.line_id, day), [])
        refused = self.call_line(action='revise', expected_version='2', rule_scope='today', task='Another task')
        self.assertEqual(refused['code'], 'line_invalid_rule_scope', refused)

    def test_a_rule_is_dropped_by_its_exact_words_and_by_nothing_close_to_them(self):
        self.call_line(action='revise', expected_version='1', rules='First fixture rule\nSecond fixture rule')
        refused = self.call_line(action='revise', expected_version='2', drop_rule='First fixture')
        self.assertEqual(refused['code'], 'line_invalid_rules', refused)
        self.assertIn(msg('lines.drop_rule_number'), refused['error'])
        dropped = self.call_line(action='revise', expected_version='2', drop_rule='First  fixture rule')
        self.assertEqual([item['text'] for item in self.service.lines.current(self.line_id)['rules']],
                         ['Second fixture rule'], dropped)

    def test_a_method_rule_without_the_rule_it_replaces_says_so(self):
        refused = self.call_line(action='draft_terms', target='Observe', largest_loss='None', horizon='2027-12-31',
                                 review_every_days='7', summary='Observe weekly', method_rule='A new method', expected_version='1')
        self.assertEqual(refused['code'], 'terms_invalid', refused)
        self.assertIn('drop_rule', refused['error'])
        self.assertNotIn('horizon', refused['error'])

    def test_other_argument_refusals_say_what_was_sent(self):
        self.assert_refused(self.line_call('새 일 맡아 줘', action='open', task='', report_promise=PROMISE),
                            'line_invalid_task', ('missing', {'field': 'task'}))
        self.assert_refused(self.line_call('새 일 맡아 줘', action='open', task=TASK,
                                           report_promise=PROMISE, title='가' * 41),
                            'line_invalid_title', ('length', {'field': 'title', 'length': 41}))


    def test_a_stored_secret_sent_in_a_short_argument_is_not_echoed(self):
        secret = 'stored-private-value-1384'
        self.store.secret('decision_model_key', secret)
        for args in ({'action': 'revise', 'expected_version': secret, 'open_matters': '메모'},
                     {'action': 'stop', 'scope': secret}):
            with self.subTest(args=args['action']), self.assertRaises(ToolError) as refused:
                self.service.line_handler(self.store.job(self.brief['written_in']))({'line': self.line_id, **args})
            self.assertNotIn(secret, str(refused.exception))
        self.unchanged()


class DecisionRefusalTests(_Case):
    def test_a_stored_secret_sent_as_a_decision_id_is_not_echoed(self):
        secret = 'stored-private-value-1384'
        self.store.secret('decision_model_key', secret)
        with self.assertRaises(el.LineRefusal) as refused:
            ld.LineDecisions(self.store, lambda: self.clock[0]).settle(
                self.line_id, self.run['id'], {'decision': secret}, self.service._redact_known_secrets)
        self.assertEqual(refused.exception.code, 'line_decision_unknown')
        self.assertNotIn(secret, str(refused.exception.values))

    def test_a_decision_without_about_is_labelled_from_its_claim(self):
        claim = 'The list grows because the source added a weekly batch.'
        result = self.decide(about='', claim=claim)
        self.assertEqual(result['state'], ld.PENDING, result)
        self.assertEqual(self.decisions().get(result['decision'])['subject'], claim)
        self.assertIn(claim, result['note'])
        self.assertNotIn('note', self.decide())

    def test_a_closed_or_unknown_id_is_named_with_the_ids_still_pending(self):
        closed = self.settled()
        pending = self.decide(settle_after=str(self.clock[0] + HOUR))['decision']
        with self.assertRaises(ToolError) as refused:
            self.settle_decision('no-such-id', outcome='o', matched='yes')
        self.assertEqual(refused.exception.code, 'line_decision_unknown')
        self.assertIn('no-such-id', str(refused.exception))
        self.assertIn(pending, str(refused.exception))
        again = self.settle_decision(closed, outcome='o', matched='yes')  # idempotent, not a refusal (#1671)
        self.assertTrue(again['already_settled'])
        self.assertIn(pending, again['note'])
