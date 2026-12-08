"""#1692 (#1619 R5a): a check that wakes a run hands it the moment to act on the current plan.

Real SQLite, scheduler and secret store; injected sandbox processes and a fake clock, as
``test_condition_check_state_972``.  Behind the ``CHECK_HIT_ACT`` live switch: off by default, ``on``,
or ``alternate`` (on for even KST dates of the preparations clock).
"""
import json
import os
from datetime import datetime
from unittest.mock import patch

import pytest

from personal_agent import condition_checks as checks, preparations as prep, preparations_service as ps
from personal_agent.api_credentials import ApiCredentials
from personal_agent.browser_jar import MemoryKey
from personal_agent.messages import msg
from test_condition_check_state_972 import run
from test_condition_checks_972 import case, current, prepared, wake_job  # noqa: F401
from test_entrusted_lines_798 import _LineCase

SWITCH = ps.CHECK_HIT_ACT
CALL = {'connection': 'broker', 'method': 'POST', 'host': 'api.example.com', 'path': '/orders', 'action_id': 'a1'}
LATER, EARLIER = '2100-01-01T00:00:00+00:00', '2000-01-01T00:00:00+00:00'


@pytest.fixture
def keyed(case):  # noqa: F811
    case.store.api_slot_key = MemoryKey()
    return case


def plan(c, row, state):
    digest = json.loads(current(c, row)['check_spec'])['digest']
    assert ApiCredentials(c.store).write_check_state(row['id'], digest, json.dumps(state))


def woken_input(c, row):
    run(c, stdout='condition met')
    return c.service.preparation_history(wake_job(c, row))[-1]['content']


def test_a_current_plan_with_calls_is_read_from_the_checks_own_state(keyed):
    c = keyed
    row = prepared(c)
    now = c.clock[0]
    assert not checks.plan_has_current_calls(c.store, current(c, row), now)
    for state, expected in (({'calls': [CALL], 'expires': LATER}, True), ({'calls': [CALL]}, True),
                            ({'calls': [CALL], 'expires': EARLIER}, False), ({'calls': [], 'expires': LATER}, False),
                            ({'level': 1}, False)):
        plan(c, row, state)
        assert checks.plan_has_current_calls(c.store, current(c, row), now) is expected, state
    # A row with no check, or none at all, holds no plan.
    assert not checks.plan_has_current_calls(c.store, {'id': row['id']}, now)
    assert not checks.plan_has_current_calls(c.store, None, now)


def test_a_run_woken_while_the_plan_holds_calls_is_told_to_act_when_switched_on(keyed):
    c = keyed
    row = prepared(c)
    plan(c, row, {'calls': [CALL], 'expires': LATER})
    with patch.dict(os.environ, {SWITCH: 'on'}):
        content = woken_input(c, row)
    # The sentence follows the check's handoff in the woken run's own request.
    assert msg('checks.hit_act') in content
    assert content.index(msg('checks.hit_act')) > content.index('condition met')


def test_the_woken_runs_plan_reads_the_same_sentence_and_no_other_work_does(keyed):
    c = keyed
    row = prepared(c)
    plan(c, row, {'calls': [CALL], 'expires': LATER})
    run(c, stdout='condition met')
    job = wake_job(c, row)
    service = c.service.preparations_service
    with patch.dict(os.environ, {SWITCH: 'on'}):
        assert service.check_hit_fact(job) == msg('checks.hit_act')
        # The owner's own Work and a run no check woke carry none.
        assert service.check_hit_fact(c.store.job(current(c, row)['created_from'])) == ''
        assert service.check_hit_fact({**job, 'request_key': prep.request_key(row['id'], 1.0)}) == ''
    with patch.dict(os.environ, {SWITCH: 'off'}):
        assert service.check_hit_fact(job) == ''


def test_off_by_default_and_without_a_current_plan_the_woken_run_is_unchanged(keyed):
    c = keyed
    row = prepared(c)
    plan(c, row, {'calls': [CALL], 'expires': LATER})
    environ = {k: v for k, v in os.environ.items() if k != SWITCH}
    with patch.dict(os.environ, environ, clear=True):
        content = woken_input(c, row)
        job = wake_job(c, row)
    assert 'condition met' in content
    assert msg('checks.hit_act') not in content
    for value in ('off', 'unknown'):
        with patch.dict(os.environ, {SWITCH: value}):
            assert msg('checks.hit_act') not in c.service.preparation_history(job)[-1]['content']
    # Switched on, an expired plan is no current plan: the run plans again as before.
    plan(c, row, {'calls': [CALL], 'expires': EARLIER})
    with patch.dict(os.environ, {SWITCH: 'on'}):
        assert msg('checks.hit_act') not in c.service.preparation_history(job)[-1]['content']


def test_alternate_follows_the_kst_date_of_the_preparations_clock(keyed):
    c = keyed
    row = prepared(c)
    plan(c, row, {'calls': [CALL], 'expires': LATER})
    run(c, stdout='condition met')
    job = wake_job(c, row)
    preparations = c.service.preparations
    with patch.dict(os.environ, {SWITCH: 'alternate'}):
        for day, on in ((8, True), (9, False), (10, True), (31, False)):
            stamp = datetime(2026, 12, day, 10, 0, tzinfo=ps.LINE_TASK_JUDGMENT_ZONE).timestamp()
            with patch.object(preparations, 'clock', lambda stamp=stamp: stamp):
                assert (msg('checks.hit_act') in c.service.preparation_history(job)[-1]['content']) is on, day
    late = datetime(2026, 12, 8, 23, 30, tzinfo=ps.timezone.utc).timestamp()
    assert not ps.check_hit_act_on(late, {SWITCH: 'alternate'})
    assert ps.check_hit_act_on(late, {SWITCH: ' ON '})
    assert not ps.check_hit_act_on(late, {})


def test_the_sentence_names_acting_on_the_plan_and_keeps_the_payment_rules():
    for language in ('ko', 'en', 'ja', 'zh'):
        text = msg('checks.hit_act', lang=language)
        assert 'calls' in text and 'update_check_state' in text, language
    english = msg('checks.hit_act', 'en')
    assert 'moment to act on that plan' in english and 'usual approval and payment rules apply' in english


class CheckCountsTests(_LineCase):
    def line_check(self):
        brief, _ = self.open_line()
        [row] = self.work_rows(brief['line_id'])
        day = self.service.preparations.budget_day(self.service.preparations.clock())
        status = {'day': day, 'runs': 9, 'wakes': 3, 'total_runs': 20, 'total_wakes': 7}
        with self.service.store.db() as db:
            db.execute('UPDATE preparations SET check_spec=?,check_status=? WHERE id=?',
                       (json.dumps({'digest': 'd1'}), json.dumps(status), row['id']))
        return self.service.preparations.get(row['id'])

    def test_switched_on_each_check_carries_its_counts_and_an_idle_check_is_pointed_at_the_proven_script(self):
        row = self.line_check()
        service = self.service.preparations_service
        target = {'preparation_id': row['id'], 'check_digest': 'd1', 'wakes_today': 3, 'wakes_total': 7, 'requests_sent': 0}
        idle = msg('lines.plan_execute_check_idle', check=row['id'], edit=json.dumps({'id': row['id'], 'check': '...'}))
        with patch.dict(os.environ, {SWITCH: 'on'}):
            note = service.plan_execute_note(row)
        self.assertIn(msg('lines.plan_execute_checks', targets=json.dumps([target])), note)
        self.assertIn(idle, note)
        # A check that sent a plan request is not idle; only observed dispatches count.
        with self.service.store.db() as db:
            for state in ('observed', 'rejected'):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (prep.CHECK_RECORD_PREFIX + row['id'], 'api_dispatch', state, '{}', 1.0))
        with patch.dict(os.environ, {SWITCH: 'on'}):
            note = service.plan_execute_note(row)
        self.assertIn(msg('lines.plan_execute_checks', targets=json.dumps([{**target, 'requests_sent': 1}])), note)
        self.assertNotIn(idle, note)

    def test_the_plan_request_of_a_run_ends_with_the_check_hit_fact(self):
        brief, _ = self.open_line()
        [row] = self.work_rows(brief['line_id'])
        self.run_line(row)
        [run_job] = self.runs(row['id'])
        run_job = self.store.job(run_job['id'])
        with patch.object(self.service.preparations_service, 'check_hit_fact', lambda job: 'HIT'):
            planned = self.service.work_orchestration(run_job, run_job['message'], [], {}, None)
        self.assertTrue(planned.request.endswith(self.service.preparation_run_fact(run_job) + '\nHIT'))
        planned = self.service.work_orchestration(run_job, run_job['message'], [], {}, None)
        self.assertNotIn('HIT', planned.request)

    def test_off_the_check_list_is_as_before(self):
        row = self.line_check()
        environ = {k: v for k, v in os.environ.items() if k != SWITCH}
        with patch.dict(os.environ, environ, clear=True):
            note = self.service.preparations_service.plan_execute_note(row)
        target = json.dumps([{'preparation_id': row['id'], 'check_digest': 'd1'}])
        self.assertIn(msg('lines.plan_execute_checks', targets=target), note)
        self.assertNotIn('wakes_total', note)
