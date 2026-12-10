"""#1796: a decision declares what it rests on; Still keeps its validity current and never acts on it.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparations, entrusted lines,
a FixtureDecisionEngine (no judgment is asked) and a fake clock. No model is contacted. The owner's AI declares
premises and cites earlier decisions; Still links them to exact Memory rows, computes ``stale`` and shows it.
"""
import json
from datetime import datetime, timezone

from personal_agent import line_decisions as ld
from personal_agent import premise_changes
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.messages import msg

import test_premise_change_1785 as t1785
from test_line_outcome_learning_1284 import HOUR, _Case
from test_preparations import _Case as _PrepCase

KEY, OTHER = 'profile.trip', 'profile.home'
LEAD = msg('preparations.premise_changed_lead')
#: Schedules and owner roots. Dispatches, approvals and payments are tool events, checked by tool name below.
GUARDED = ('preparations', 'owner_roots')


def _snapshot(store):
    with store.db() as db:
        return {name: [dict(row) for row in db.execute(f'SELECT * FROM {name} ORDER BY rowid')] for name in GUARDED}


class DecisionValidityTests(_Case):
    def setUp(self):
        super().setUp()
        self.trip = self.store.save_memory(KEY, '다음 달 도쿄 3일 여행')
        self.home = self.store.save_memory(OTHER, '서울')

    def validity(self, decision, as_of=None):
        return self.decisions().validity(decision, as_of=self.clock[0] if as_of is None else as_of)

    def test_declared_premises_are_kept_as_exact_memory_rows(self):
        result = self.decide(premises=f'{KEY}, lesson.reports, profile.nothing', valid_while='the trip city holds',
                             review_when='the trip date moves')
        row = self.decisions().get(result['decision'])
        self.assertEqual(row['premises'], {KEY: self.trip['id']})
        self.assertEqual(result['premises_unknown'], ['lesson.reports', 'profile.nothing'])
        self.assertEqual((row['valid_while'], row['review_when'], row['validity']),
                         ('the trip city holds', 'the trip date moves', ld.ACTIVE))
        self.assertEqual(self.decisions().get(self.decide(premises='none')['decision'])['premises'], {})
        self.assertIsNone(self.decisions().get(self.decide()['decision'])['premises'], 'undeclared stays undeclared')

    def test_a_memory_row_id_is_a_premise_too(self):
        row = self.decisions().get(self.decide(premises=self.trip['id'])['decision'])
        self.assertEqual(row['premises'], {KEY: self.trip['id']})

    def test_a_declared_premise_change_makes_it_stale_and_an_undo_makes_it_active_again(self):
        decision = self.decide(premises=KEY)['decision']
        self.assertEqual(self.validity(decision)['state'], ld.ACTIVE)
        self.clock[0] += 10
        changed = self.store.save_memory(KEY, '다음 달 오사카 3일 여행')
        self.assertEqual(self.validity(decision), {'state': ld.STALE, 'changed': [KEY]})
        self.assertEqual(self.decisions().get(decision)['validity'], ld.ACTIVE, 'stale is computed, never stored')
        self.store.retract_memory('local-owner', changed['id'], changed['content_digest'])
        self.assertEqual(self.validity(decision)['state'], ld.ACTIVE)

    def test_an_unrelated_change_or_a_restated_value_leaves_it_active(self):
        decision = self.decide(premises=KEY)['decision']
        self.store.save_memory(OTHER, '부산')
        self.store.save_memory(KEY, '다음 달 도쿄 3일 여행')
        self.assertEqual(self.validity(decision)['state'], ld.ACTIVE)

    def test_stale_is_point_in_time(self):
        decision = self.decide(premises=KEY)['decision']
        changed = self.store.save_memory(KEY, '오사카')
        # Memory keeps its own save times; read the label just before and at the change.
        self.assertEqual(self.validity(decision, as_of=changed['created'] - 1e-3)['state'], ld.ACTIVE)
        self.assertEqual(self.validity(decision, as_of=changed['created'])['state'], ld.STALE)

    def test_a_forgotten_premise_is_named_by_key_and_a_deleted_one_is_not_reported(self):
        from personal_agent.owner_forget import OwnerForget
        forgotten = self.decide(premises=KEY)['decision']
        deleted = self.decide(premises=OTHER)['decision']
        OwnerForget(self.store).forget('local-owner', 'memory:' + self.trip['id'])
        OwnerForget(self.store).forget('local-owner', 'memory:' + self.home['id'], delete=True)
        self.assertEqual(self.validity(forgotten), {'state': ld.STALE, 'changed': [KEY]})
        self.assertEqual(self.validity(deleted)['state'], ld.ACTIVE)

    def test_a_settled_decision_is_not_listed_for_review_and_a_due_one_is_never_pushed_out(self):
        settled = self.decide(about='settled-one', premises=KEY)['decision']
        due = self.decide(about='due-one', claim='c' * ld.CLAIM_CHARS, expectation='e' * ld.EXPECTATION_CHARS,
                          check='k' * ld.CHECK_CHARS)['decision']
        keys = [f'profile.k{n}' for n in range(30)]
        for key in keys:
            self.store.save_memory(key, 'a')
        for n in range(5):
            self.decide(about=f'stale-{n}', premises=', '.join(keys), settle_after=str(self.clock[0] + 9 * HOUR))
        self.clock[0] += HOUR + 1
        self.settle_decision(settled, outcome='done', matched='yes')
        self.store.save_memory(KEY, '오사카')
        for key in keys:
            self.store.save_memory(key, 'b')
        text = self.decisions().recall_text(self.line_id, as_of=self.clock[0] + 10)
        self.assertIn(due, text)
        self.assertNotIn(msg('lines.decisions_stale', decision=settled, about='settled-one', keys=KEY), text)
        self.assertIn('(+25)', text, 'a stale line names a bounded number of keys')

    def test_the_run_input_lists_a_stale_decision_until_the_ai_reviews_it(self):
        decision = self.decide(about='trip-plan', premises=KEY)['decision']
        self.store.save_memory(KEY, '오사카')
        self.clock[0] += 1
        for _ in range(2):  # repeated on every run: stale means it still needs review
            text = self.service.preparations_service.line_run_input(self.run, self.row)
            self.assertIn(msg('lines.decisions_stale', decision=decision, about='trip-plan', keys=KEY), text)
        self.decide(about='trip-plan', premises=KEY, supersedes=decision)
        text = self.service.preparations_service.line_run_input(self.run, self.row)
        self.assertNotIn(msg('lines.decisions_stale', decision=decision, about='trip-plan', keys=KEY), text)

    def test_superseded_and_invalidated_only_through_a_later_cited_decision(self):
        old = self.decide(premises=KEY)['decision']
        wrong = self.decide(premises=KEY)['decision']
        self.store.save_memory(KEY, '오사카')
        new = self.decide(premises=KEY, supersedes=old)
        shown = self.decide(claim='The earlier call was wrong: the trip moved.', expectation='', settle_after='',
                            invalidates=wrong)
        self.assertEqual(shown['state'], ld.RECORDED, 'a record that only cites needs no expectation')
        rows = {item: self.decisions().get(item) for item in (old, wrong)}
        self.assertEqual((rows[old]['validity'], rows[old]['validity_by']), (ld.SUPERSEDED, new['decision']))
        self.assertEqual((rows[wrong]['validity'], rows[wrong]['validity_by']), (ld.INVALIDATED, shown['decision']))
        self.assertEqual(self.validity(new['decision'])['state'], ld.ACTIVE, 'the new label holds the new value')
        with self.store.db() as db:
            evidence = [json.loads(item['detail'])['evidence'] for item in db.execute(
                "SELECT detail FROM tool_events WHERE tool='line_decision' ORDER BY id")]
        self.assertEqual(evidence[-2]['supersedes'], old)
        self.assertEqual(evidence[-1]['invalidates'], wrong)

    def test_citing_needs_an_active_decision_of_the_same_line(self):
        old = self.decide()['decision']
        self.decide(supersedes=old)
        for cited in (old, 'no-such-decision', ''):
            if cited:
                self.assertEqual(self.refused_line(self.run, action='decide', line=self.line_id, claim='c',
                                                   expectation='e', settle_after=str(self.clock[0] + HOUR),
                                                   supersedes=cited), 'line_decision_cited')
        other = self.decide()['decision']
        self.assertEqual(self.refused_line(self.run, action='decide', line=self.line_id, claim='c',
                                           supersedes=other, invalidates=other), 'line_decision_cited')
        self.assertEqual(self.decisions().get(other)['validity'], ld.ACTIVE)

    def test_without_a_citation_the_expectation_is_still_required(self):
        with self.assertRaises(ToolError) as refused:
            self.decide(expectation='', settle_after='')
        self.assertEqual(refused.exception.code, 'line_decision_invalid')

    def test_still_never_sets_invalidated_or_superseded_on_its_own(self):
        decision = self.decide(premises=KEY)['decision']
        self.store.save_memory(KEY, '오사카')
        self.clock[0] += HOUR + 1
        self.service.preparations_service.line_run_input(self.run, self.row)
        self.settle_decision(decision, outcome='moved', matched='no')
        self.assertEqual(self.decisions().get(decision)['validity'], ld.ACTIVE)

    def test_superseding_keeps_the_premises_relinked_to_the_current_value(self):
        old = self.decide(premises=KEY)['decision']
        changed = self.store.save_memory(KEY, '오사카')
        new = self.decide(supersedes=old)['decision']
        self.assertEqual(self.decisions().get(new)['premises'], {KEY: changed['id']})
        self.store.save_memory(KEY, '교토')
        self.assertEqual(self.validity(new)['state'], ld.STALE)

    def test_validity_and_settlement_are_separate_axes(self):
        decision = self.decide()['decision']
        self.decide(supersedes=decision)
        self.clock[0] += HOUR + 1
        self.assertEqual(self.settle_decision(decision, outcome='4 more', matched='yes')['state'], ld.SETTLED)
        row = self.decisions().get(decision)
        self.assertEqual((row['state'], row['validity']), (ld.SETTLED, ld.SUPERSEDED))

    def test_validity_changes_no_effect_schedule_root_approval_or_payment(self):
        decision = self.decide(premises=KEY)['decision']
        before = _snapshot(self.store)
        with self.store.db() as db:
            tools = {item[0] for item in db.execute('SELECT DISTINCT tool FROM tool_events')}
        self.store.save_memory(KEY, '오사카')
        self.service.preparations_service.line_run_input(self.run, self.row)
        self.decide(premises=KEY, supersedes=decision)
        self.decide(claim='wrong', expectation='', settle_after='', invalidates=self.decide()['decision'])
        self.assertEqual(_snapshot(self.store), before)
        with self.store.db() as db:
            added = {item[0] for item in db.execute('SELECT DISTINCT tool FROM tool_events')} - tools
        self.assertLessEqual(added, {'line_decision', 'entrusted_line_read', premise_changes.EVENT})


class DeclaredPremiseNoteTests(_PrepCase):
    """#1785's note uses the declared premises of a scope when it has any, else the carried keys."""

    work = t1785.PremiseChangeTests.work
    row = t1785.PremiseChangeTests.row
    run_input = t1785.PremiseChangeTests.run_input

    def declared_row(self, keys, names, goal, line_id=None):
        work = self.work(keys)
        row = self.row(work, goal, line_id=line_id)
        with self.store.db() as db:
            premise_changes.declare(db, premise_changes.scope_of(row), work, names, self.now)
        return row

    def test_an_undeclared_carried_key_is_not_told_when_premises_are_declared(self):
        self.store.save_memory(KEY, '도쿄')
        self.store.save_memory(OTHER, '서울')
        reading = self.declared_row([KEY, OTHER], OTHER, '읽을거리 정리')
        nothing = self.declared_row([KEY, OTHER], 'none', '관심 목록 정리')
        dependent = self.declared_row([KEY, OTHER], KEY, '여행 준비')
        self.store.save_memory(KEY, '오사카')
        self.assertNotIn(LEAD, self.run_input(reading))
        self.assertNotIn(LEAD, self.run_input(nothing))
        self.assertIn(LEAD, self.run_input(dependent))

    def test_a_declared_key_the_setup_work_never_carried_is_told(self):
        self.store.save_memory(KEY, '도쿄')
        dependent = self.declared_row([], KEY, '여행 준비')
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(dependent))

    def test_schedule_preparation_declares_premises_for_its_row(self):
        self.store.save_memory(KEY, '도쿄')
        self.store.save_memory(OTHER, '서울')
        work = self.work([KEY, OTHER])
        schedule = self.service.preparation_scheduler(self.store.job(work), '맡아 줘')
        result = schedule({'kind': 'prepare', 'goal': '읽을거리 정리', 'due': datetime.fromtimestamp(self.now + 3600, timezone.utc).isoformat(),
                           'offer': '정리해 드려요.', 'premises': f'{OTHER}, profile.unknown'})
        self.assertEqual(result['premises_unknown'], ['profile.unknown'])
        row = self.service.preparations.get(result['preparation_id'])
        self.store.save_memory(KEY, '오사카')
        self.assertNotIn(LEAD, self.run_input(row))
        self.store.save_memory(OTHER, '부산')
        self.assertIn(LEAD, self.run_input(row))

    def test_a_line_piece_cannot_narrow_or_silence_its_line(self):
        self.store.save_memory(KEY, '도쿄')
        opener = self.work([KEY])
        line = self.service.lines.open(opener, task='여행 준비를 맡아 하기', report_promise='정리해 알려 드려요')
        row = self.row(opener, '여행 준비 점검', line_id=line['line_id'])
        with self.store.db() as db:
            self.assertEqual(self.service.preparations_service.declare_premises(db, row, opener, 'none', self.now), [])
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(row))

    def test_a_rotated_decisions_declared_keys_stop_counting(self):
        self.store.save_memory(KEY, '도쿄')
        self.store.save_memory(OTHER, '서울')
        opener = self.work([KEY, OTHER])
        line = self.service.lines.open(opener, task='여행 준비를 맡아 하기', report_promise='정리해 알려 드려요')
        row = self.row(opener, '여행 준비 점검', line_id=line['line_id'])
        decided = ld.LineDecisions(self.store, lambda: self.now).decide(
            line['line_id'], self.work([]), {'claim': 'c', 'expectation': 'e', 'premises': OTHER,
                                             'settle_after': str(self.now + 3600)}, str)['decision']
        with self.store.db() as db:
            db.execute('DELETE FROM line_decisions WHERE id=?', (decided,))
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(row), 'the carried keys count again once no declaration stands')

    def test_a_superseded_decisions_declared_keys_stop_counting_for_its_line(self):
        self.store.save_memory(KEY, '도쿄')
        self.store.save_memory(OTHER, '서울')
        opener = self.work([])
        line = self.service.lines.open(opener, task='여행 준비를 맡아 하기', report_promise='정리해 알려 드려요')
        row = self.row(opener, '여행 준비 점검', line_id=line['line_id'])
        decisions = ld.LineDecisions(self.store, lambda: self.now)
        decided = self.work([])
        old = decisions.decide(line['line_id'], decided, {'claim': 'c', 'expectation': 'e', 'premises': KEY,
                                                          'settle_after': str(self.now + 3600)}, str)['decision']
        decisions.decide(line['line_id'], decided, {'claim': 'c2', 'premises': OTHER, 'supersedes': old}, str)
        self.store.save_memory(KEY, '오사카')
        self.assertNotIn(LEAD, self.run_input(row))
        self.store.save_memory(OTHER, '부산')
        self.assertIn(LEAD, self.run_input(row))


class MigrationTests(_PrepCase):
    def test_a_store_made_before_1796_gains_the_columns_and_keeps_its_decisions(self):
        with self.store.db() as db:
            db.execute('DROP TABLE IF EXISTS line_decisions')
            db.execute(ld.DDL.split(';')[0].split('premises TEXT')[0].rstrip().rstrip(',') + ')')
            db.execute("INSERT INTO line_decisions(id,line_id,work_id,made_at,subject,claim,expectation,settle_after,"
                       "check_plan,lessons_applied,state) VALUES ('old','l','w',1,'s','c','e',2,'','[]','pending')")
        decisions = ld.LineDecisions(self.store, lambda: 3.0)
        ld.LineDecisions(self.store, lambda: 3.0)  # a second construction adds nothing and fails nothing
        row = decisions.get('old')
        self.assertEqual((row['validity'], row['premises'], row['state']), (ld.ACTIVE, None, ld.PENDING))
