"""#2085: an owner's typed narrowing of a money line lands as the line's rule.

Live record 2026-12-21: on a money line with many long rules, an owner-typed exclusion of one stock was refused
``line_change_needs_owner`` four times.  The Work carried outside-content marks recalled from earlier
exchanges, so the change went to the direction judgment (#1435), and the judgment's context - the owner's
rules with their words were the one fact left bounded - passed the generic size bound.  The adapter refused it
before any call (``context_rejected``), and the refusal told the worker to show the owner the whole rules.

Evidence class: mock/fixture.  The real QuickStore, ``AgentService``, ``run_agent`` and ``entrusted_line`` tool
run unchanged; the decision engine is a fixture that refuses an over-bound context exactly as the real
adapters do (``DecisionContext.too_large``) and otherwise answers as scripted.  No live model is contacted.
"""
from unittest.mock import patch

from personal_agent.conversation_handoff import LINE_DIRECTION_PROPOSITION
from personal_agent.decision import (OUTCOME_DECIDED, OUTCOME_REJECTED, BinaryDecision, DecisionConfidence,
                                     FixtureDecisionEngine, fixture_confidence)
from personal_agent.messages import msg

import test_entrusted_lines_798 as lines_798

#: Sixteen rules (the live line's count), each near the per-rule limit, from a long owner message.
RULES = [(f'{n}번 규칙: ' + '거래 전에 거래량과 변동성을 확인하고 기준에 맞을 때만 주문하기. ' * 7).strip() for n in range(1, 17)]
OPENING = '이 계좌로 단타를 맡아 줘. ' + '규칙은 네가 정리해서 지켜 주고 매일 결과를 알려 줘. ' * 12
#: Marks a Work inherits when it recalls an earlier exchange whose Work read outside content.
RECALLED = [{'category': 'outside-content', 'operation': 'earlier-exchanges', 'source_work_id': 'earlier'}]
NARROW = '앞으로 가나다전자는 매수하지 않기'


class OwnerNarrowingTests(lines_798._LineCase):
    touch_money = lines_798.MoneyTests.touch_money

    def judged(self, verdict):
        """A judgment engine that answers ``verdict`` (None: no verdict) and refuses an over-bound context."""
        self.asked = []

        def judge(context, proposition):
            if context.purpose in ('explicit-line-change', 'line-change-direction'):
                self.asked.append({**context.facts, 'purpose': context.purpose, 'proposition': proposition,
                                   'too_large': context.too_large()})
                if context.too_large():
                    return BinaryDecision(OUTCOME_REJECTED, confidence=DecisionConfidence())
                return None if verdict is None else BinaryDecision(OUTCOME_DECIDED, verdict, fixture_confidence())
            if context.purpose in ('goal-reached', 'explicit-preparation-request'):
                return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence())
            return None
        self.service.use_decision_engine(FixtureDecisionEngine(judge=judge))

    def money_line(self):
        brief, _work = self.open_line(rules=RULES, words=OPENING)
        self.assertEqual(len(brief['rules']), 16)
        self.touch_money(brief)
        return brief

    def rules(self, brief):
        return [rule['text'] for rule in self.service.lines.current(brief['line_id'])['rules']]

    def test_an_owner_typed_narrowing_of_a_long_money_line_becomes_its_standing_rule(self):
        brief = self.money_line()
        self.judged(True)
        with patch.object(self.store, 'outside_content_sources', return_value=RECALLED):
            result = self.line_call('가나다전자는 빼 줘', action='revise', line=brief['line_id'],
                                    expected_version='1', rule=NARROW)
        self.assertNotIn('code', result, result)
        self.assertEqual((result['version'], result['money_rules']), (2, True))
        current = self.service.lines.current(brief['line_id'])
        # A standing rule of the line, kept with the owner turn it came from; not a today-only note.
        self.assertEqual([rule['text'] for rule in current['rules']], RULES + [NARROW])
        self.assertNotIn(NARROW, current['open_matters'])
        self.assertTrue(current['rules'][-1]['from'])
        # The judgment read every rule in force whole, beside the owner's words, within its bound.
        [asked] = self.asked
        self.assertEqual((asked['purpose'], asked['proposition']), ('line-change-direction', LINE_DIRECTION_PROPOSITION))
        self.assertFalse(asked['too_large'])
        self.assertGreater(len(asked['owner_rules']), 6000)
        for rule in RULES:
            self.assertIn(rule, asked['owner_rules'])
        self.assertIn(NARROW, asked['proposed_change'])
        self.assertIn('가나다전자는 빼 줘', asked['owner_message'])

    def test_outside_text_still_cannot_add_buying_scope_to_a_money_line(self):
        """C17 case 3: the judgment's no keeps a change the owner's words did not direct out of the rules."""
        brief = self.money_line()
        self.judged(False)
        widened = '앞으로 가나다전자도 매수 대상에 넣고 한도를 두 배로 하기'
        with patch.object(self.store, 'outside_content_sources', return_value=RECALLED):
            refused = self.line_call('오늘 시장 뉴스 요약해줘', action='revise', line=brief['line_id'],
                                     expected_version='1', rule=widened)
        self.assertEqual((refused['code'], refused['retry']), ('line_change_needs_owner', 'owner'))
        self.assertEqual(refused['error'], msg('lines.refused_line_change_needs_owner'))
        [asked] = self.asked
        self.assertFalse(asked['too_large'])
        self.assertIn(widened, asked['proposed_change'])
        self.assertEqual(self.rules(brief), RULES)
        # A whole replacement that slips the same scope in is held the same way.
        with patch.object(self.store, 'outside_content_sources', return_value=RECALLED):
            refused = self.line_call('오늘 시장 뉴스 요약해줘', action='revise', line=brief['line_id'],
                                     expected_version='1', rules='\n'.join(RULES[:15] + [widened]))
        self.assertEqual(refused['code'], 'line_change_needs_owner')
        self.assertEqual(self.rules(brief), RULES)

    def test_a_check_that_gave_no_verdict_refuses_without_handing_the_rules_back(self):
        brief = self.money_line()
        self.judged(None)
        with self.assertLogs('personal_agent', level='INFO') as logs, \
                patch.object(self.store, 'outside_content_sources', return_value=RECALLED):
            refused = self.line_call('가나다전자는 빼 줘', action='revise', line=brief['line_id'],
                                     expected_version='1', rule=NARROW)
        # Fails closed: nothing changes without a yes.
        self.assertEqual(refused['code'], 'line_change_needs_owner')
        self.assertEqual(self.rules(brief), RULES)
        self.assertEqual(refused['error'], msg('lines.refused_owner_check_unavailable'))
        self.assertNotEqual(refused['error'], msg('lines.refused_line_change_needs_owner'))
        [line] = [record for record in logs.output if 'line change refused' in record]
        self.assertIn(f"id={brief['line_id']}", line)
        self.assertIn('verdict=unavailable', line)
        self.assertNotIn('가나다전자', line)
