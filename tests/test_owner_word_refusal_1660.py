"""#1660: an attempt that ended on a refusal only the owner's words lift stops for the owner, not re-delegated.

Live record 2026-12-08: an owner-directed line change was refused ``line_change_needs_owner`` on each of
four attempts (about 17 min) while the owner's next messages waited behind it.
"""
import json

from personal_agent.agent_runtime import ToolError, classify_failure, not_run
from personal_agent.entrusted_lines import OWNER_WORD_CODES
from personal_agent.quickstart_service import owner_word_refusal

import test_orchestrator as fixtures
from test_read_rejudgment_fencing_1007 import case  # noqa: F401 - pytest fixture


def refusal(code, waits=True):
    error = not_run(ToolError('refused', code))
    if waits:error.waits_for_owner = True
    return error


def test_a_refusal_typed_for_the_owner_has_the_owner_retry_class():
    for code in OWNER_WORD_CODES:
        assert classify_failure(refusal(code)) == (code, 'owner', 'none')
    # The class follows the typed attribute, never the code's name alone.
    assert classify_failure(refusal('line_change_needs_owner', waits=False))[1] == 'permanent'
    assert classify_failure(refusal('line_invalid_rule_scope', waits=False))[1] == 'permanent'


def test_only_a_later_non_read_success_of_the_same_tool_gets_past_it():
    failed = ('entrusted_line', 'failed', {'code': 'line_change_needs_owner', 'retry': 'owner'})
    read = ('entrusted_line', 'succeeded', {'declared_effect': 'read'})
    changed = ('entrusted_line', 'succeeded', {'evidence': {'version': 4}})
    other = ('code_run', 'succeeded', {})
    # Codex review: a line's bookkeeping record (decide/settle/learn) is no change the refusal was about.
    decided = ('entrusted_line', 'succeeded', {'evidence': {'line_id': 'l', 'state': 'pending', 'line_record': 'decide'}})
    assert owner_word_refusal([failed])
    assert owner_word_refusal([failed, read, other])
    assert owner_word_refusal([failed, decided])
    assert not owner_word_refusal([failed, changed])
    assert owner_word_refusal([changed, failed])
    assert not owner_word_refusal([('entrusted_line', 'failed', {'code': 'line_invalid_rule_scope', 'retry': 'permanent'})])
    assert not owner_word_refusal([])


def record(case, tool, status, detail):
    with case.store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (case.id, tool, status, json.dumps(detail), case.now[0]))


def test_the_continuation_rule_stops_a_redelegation_for_the_owner(case):
    record(case, 'entrusted_line', 'failed', {'scope': 'main', 'call_id': 'c1', 'host_action': 'entrusted_line',
                                              'code': 'line_invalid_rule_scope', 'retry': 'permanent', 'effect': 'none',
                                              'ran': False})
    assert case.service.continuation_reasons(case.id, 'redelegate') == ()
    record(case, 'entrusted_line', 'failed', {'scope': 'main', 'call_id': 'c2', 'host_action': 'entrusted_line',
                                              'code': 'line_change_needs_owner', 'retry': 'owner', 'effect': 'none',
                                              'ran': False})
    assert case.service.continuation_reasons(case.id, 'redelegate') == ('owner',)
    # The refusal changed nothing, so the owner's own retry or a steer is not held back by it.
    for purpose in ('retry', 'steer'):
        assert 'owner' not in case.service.continuation_reasons(case.id, purpose)


class RefusedForTheOwner(fixtures.Harness):
    def run_refused(self, retry):
        def work(tools):
            fixtures.GoalDecidesOutcome.step(tools, 'entrusted_line', 'succeeded', declared_effect='read',
                                             evidence={'line_id': 'l', 'version': 3})
            fixtures.GoalDecidesOutcome.step(tools, 'entrusted_line', 'failed', code='line_change_needs_owner',
                                             retry=retry, effect='none', ran=False, error='refused')
        self.engine.before = work
        self.engine.answers = ['규칙을 바꾸려면 직접 확인해 주세요.']
        self.script([fixtures.plan('codex', 'Change the rule.'), fixtures.plan('codex', 'Try again.')],
                    goals=[False, False])
        return self.run_work('기준을 낮춰봐', key=f'refused-{retry}')

    def test_an_owner_word_refusal_is_not_re_delegated(self):
        job, row = self.run_refused('owner')
        self.assertEqual(len(self.engine.turns), 1, 'no re-delegation into the same refusal')
        evaluated = self.events(job, 'evaluated')[-1][1]
        self.assertEqual((evaluated['outcome'], evaluated['stop']), ('owner_needed', 'owner'))
        self.assertEqual(len(self.asked_goals), 1, 'the one outcome judgment still runs')
        self.assertIn('규칙을 바꾸려면', row['response'])

    def test_any_other_refusal_is_re_delegated_as_before(self):
        job, _row = self.run_refused('permanent')
        self.assertEqual(len(self.engine.turns), 2)
        self.assertEqual(self.events(job, 'evaluated')[0][1]['next'], 'redelegate')
