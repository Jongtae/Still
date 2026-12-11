"""#1822: a today-only line rule takes effect like a standing one.

The owner's today limit withdraws a check's orders planned under the earlier rules (no order planned before the
limit is sent after it), and a line run already in flight is told the rule at its next step.

Evidence class: local deterministic, fixture transports (as ``test_continuous_line_1218`` and
``test_entrusted_lines_798``).  No live model, broker or order is contacted, and none is claimed.
"""
import json

from personal_agent.messages import msg
from test_condition_check_state_972 import saved
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import POST, at, install_plan, open_line, owner, receipts, run_due, setup_check, switch
from test_entrusted_lines_798 import _LineCase, call, text_of
from test_run_revises_own_plan_968 import _RunCase

LIMIT = '1회 주문은 10만 원까지'
ORDER = {**POST, 'path': '/orders/1', 'headers': [['Idempotency-Key', 'send-1']]}


def revise_today(c, line_id, rule, key):
    work = owner(c, f'오늘은 {rule}', key)
    version = str(c.service.lines.current(line_id)['version'])
    return c.service.preparations_service.line_handler(work)(
        {'action': 'revise', 'line': line_id, 'expected_version': version, 'rule': rule, 'rule_scope': 'today'})


def test_a_today_rule_withdraws_the_checks_planned_orders(case):
    c = case
    line_id = open_line(c)
    row = setup_check(c, line=line_id)
    switch(c, True)
    install_plan(c, row, expires=at(c.clock[0] + 600))
    result = revise_today(c, line_id, LIMIT, 'limit')
    assert result.get('today_rules') == [LIMIT], result
    assert c.service.lines.current(line_id)['version'] == 1, 'a today rule writes no brief version'
    assert json.loads(saved(c, row)) == {'calls': [], 'count': 1}
    sent = []
    assert not run_due(c, sent, request=ORDER)['allow']
    assert not sent and not receipts(c, row)


def test_a_plan_made_after_the_today_rule_still_sends(case):
    c = case
    line_id = open_line(c)
    row = setup_check(c, line=line_id)
    switch(c, True)
    revise_today(c, line_id, LIMIT, 'limit')
    install_plan(c, row, expires=at(c.clock[0] + 600))
    sent = []
    assert run_due(c, sent, request=ORDER)['allow']
    assert sent == [ORDER] and len(receipts(c, row)) == 1


def test_a_day_rule_already_recorded_withdraws_nothing_again(case):
    c = case
    line_id = open_line(c)
    day = c.service.preparations.budget_day(c.service.preparations.clock())
    entry = {'text': LIMIT, 'from': 'owner-work', 'at': c.clock[0]}
    added = []
    c.service.lines.add_day_rule(line_id, 'owner-work', 1, day, dict(entry), on_added=added.append)
    c.service.lines.add_day_rule(line_id, 'owner-work', 1, day, dict(entry), on_added=added.append)
    assert len(added) == 1


class TodayRuleDuringRunTests(_LineCase):
    def test_a_today_rule_during_a_run_reaches_that_runs_next_step(self):
        brief, _work = self.open_line()
        line_id = brief['line_id']
        [row] = self.work_rows(line_id)
        today = '오늘 1회 주문은 10만 원까지'

        def first_step(body):
            # The owner's today-only limit lands (in another Work) while this run works.
            day = self.service.preparations.budget_day(self.service.preparations.clock())
            self.service.lines.add_day_rule(line_id, 'owner-work', 1, day,
                                            {'text': today, 'from': 'owner-work', 'at': self.now})
            return {'content': None, 'tool_calls': [call('notes', 'list_notes')]}
        bodies = self.run_line(row, [first_step, {'content': None, 'tool_calls': [call('notes', 'list_notes')]},
                                     {'content': '오늘 한도대로 정리했습니다.'}])
        notes = [message for message in bodies[-1]['messages']
                 if msg('lines.changed_during_run') in json.dumps(message, ensure_ascii=False)]
        self.assertEqual(len(notes), 1, 'told once, at the step after the rule')
        self.assertIn(today, json.dumps(notes[0], ensure_ascii=False))
        self.assertEqual(self.service.lines.current(line_id)['version'], 1)

    def test_a_run_without_a_change_gets_no_note(self):
        brief, _work = self.open_line()
        [row] = self.work_rows(brief['line_id'])
        bodies = self.run_line(row, [{'content': None, 'tool_calls': [call('notes', 'list_notes')]},
                                     {'content': '정리했습니다.'}])
        self.assertFalse([body for body in bodies if msg('lines.changed_during_run') in text_of(body)])


def test_a_today_rule_landing_while_a_read_is_built_is_still_told(case, monkeypatch):
    """Codex P1 on #1823: the mark is bound to the text given, not to the moment the read is recorded."""
    c = case
    line_id = open_line(c)
    work = owner(c, 'Read the line', 'read')
    service = c.service.preparations_service
    built = service.line_read

    def read_then_rule_lands(line):
        result = built(line)
        day = c.service.preparations.budget_day(c.service.preparations.clock())
        c.service.lines.add_day_rule(line_id, 'owner-work', 1, day, {'text': LIMIT, 'from': 'owner-work', 'at': c.clock[0]})
        return result
    monkeypatch.setattr(service, 'line_read', read_then_rule_lands)
    result = service.line_handler(work)({'action': 'read', 'line': line_id})
    assert LIMIT not in result['text']
    note = service.line_note(work)
    assert note and LIMIT in note
    assert service.line_note(work) is None, 'told once'


def test_a_judgment_block_read_never_hides_a_today_rule(case):
    c = case
    line_id = open_line(c)
    work = owner(c, 'Plan the day', 'plan')
    block = json.dumps({'lines': [{'line_id': line_id, 'version': 1}]})
    day = c.service.preparations.budget_day(c.service.preparations.clock())
    c.service.lines.add_day_rule(line_id, 'owner-work', 1, day, {'text': LIMIT, 'from': 'owner-work', 'at': c.clock[0]})
    c.service.preparations_service.record_line_judgment_reads(work['id'], block)
    note = c.service.preparations_service.line_note(work)
    assert note and LIMIT in note


class OwnRevisionKeepsTheSeenMark(_RunCase):
    """Codex P1 on #1823 (abf2e51): a run's own brief revision does not mark an unseen today rule as read."""

    def test_a_today_rule_before_the_runs_own_revision_is_still_told(self):
        brief = self.line()
        _row, run = self.running(line=brief['line_id'], window=(600, self.clock[0] + 7200, 8))
        service = self.service.preparations_service
        service._record_line_read(run['id'], brief)
        day = self.service.preparations.budget_day(self.service.preparations.clock())
        self.service.lines.add_day_rule(brief['line_id'], 'owner-work', 1, day,
                                        {'text': LIMIT, 'from': 'owner-work', 'at': self.clock[0]})
        result = self.line_call(run, action='revise', line=brief['line_id'], expected_version='1',
                                open_matters='second check pending')
        self.assertEqual(result['version'], 2, result)
        self.assertNotIn(LIMIT, json.dumps(result, ensure_ascii=False))
        note = service.line_note(self.store.job(run['id']))
        self.assertTrue(note and LIMIT in note, note)
        self.assertIsNone(service.line_note(self.store.job(run['id'])), 'told once')
