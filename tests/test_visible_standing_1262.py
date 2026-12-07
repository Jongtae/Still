"""#1262: a run and the owner's Work are told whether a scheduled row may pay, by the payment gate's own rule.

Real SQLite, scheduler and payment gate (as ``test_correction_keeps_standing_1234``); only the
judgment is a fixture.  Each case checks the told standing against the gate's actual decision.
"""
import pytest

from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401
from test_correction_keeps_standing_1234 import accepted_row, judged, run_of


def told(c, run):
    return c.service.preparations_service.preparation_run_fact(run)


@pytest.mark.parametrize(('accepted_by', 'autonomy', 'key', 'pays'), [
    (prep.ACCEPTED_OWNER_BUTTON, True, 'payment_autonomy.run_allowed', True),
    (prep.ACCEPTED_OWNER_BUTTON, False, 'payment_autonomy.run_approval', False),
    # #1617: a typed request schedules the owner's work; payment waits for the owner's act on the row.
    (prep.ACCEPTED_OWNER_REQUEST, True, 'payment_autonomy.run_not_entrusted', False),
    (prep.ACCEPTED_OWNER_STEER, True, 'payment_autonomy.run_not_entrusted', False),
    # #1480: set up by the owner's AI in conversation, not judged entrusted: its own reason, same refusal.
    (prep.ACCEPTED_OWNER_WORK, True, 'payment_autonomy.run_not_entrusted', False),
    (prep.ACCEPTED_OWNER_WORK, False, 'payment_autonomy.run_not_entrusted', False),
    (prep.ACCEPTED_DREAM, True, 'payment_autonomy.run_self_set', False),
])
def test_a_run_is_told_the_standing_the_payment_gate_applies(case, accepted_by, autonomy, key, pays):
    c = case
    judged(c)
    row = accepted_row(c, accepted_by)
    run = run_of(c, row)
    switch(c, autonomy)
    fact = told(c, run)
    assert msg(key) in fact
    assert sum(msg(other) in fact for other in ('payment_autonomy.run_allowed', 'payment_autonomy.run_approval',
                                                 'payment_autonomy.run_self_set', 'payment_autonomy.run_not_entrusted',
                                                 'payment_autonomy.run_standing_ended')) == 1
    assert (c.service._authorize_payment_autonomy(run, None, 'buy') is not None) is pays


def test_an_ended_standing_is_told_as_ended(case):
    c = case
    judged(c)
    row = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON)
    run = run_of(c, row)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET standing_end=? WHERE id=?', (c.clock[0] - 1, row['id']))
    switch(c, True)
    assert msg('payment_autonomy.run_standing_ended') in told(c, run)
    assert c.service._authorize_payment_autonomy(run, None, 'buy') is None


def test_the_owners_work_reads_each_rows_standing_in_settings(case):
    c = case
    judged(c)
    asked = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON)
    switch(c, True)
    listing = c.service.settings_orchestrator.read('local-owner', 'preparations')
    text = str(listing)
    assert msg('payment_autonomy.run_allowed') in text
    with c.store.db() as db:
        db.execute('UPDATE preparations SET accepted_by=? WHERE id=?', (prep.ACCEPTED_OWNER_WORK, asked['id']))
    text = str(c.service.settings_orchestrator.read('local-owner', 'preparations'))
    assert msg('payment_autonomy.run_not_entrusted') in text and msg('payment_autonomy.run_allowed') not in text


def test_the_setup_result_says_when_runs_cannot_pay(case):
    """#1480: the worker learns at setup, in the result it reports from, whether the new row's runs may pay."""
    from test_correction_keeps_standing_1234 import ORIGINAL, owner, schedule as scheduled_row
    c = case
    judged(c)
    switch(c, True)
    results = []
    original = c.service.preparation_scheduler

    def capture(job, prompt):
        tool = original(job, prompt)

        def call(args):
            results.append(tool(args))
            return results[-1]
        return call
    c.service.preparation_scheduler = capture
    asked = scheduled_row(c, owner(c, 'Trade today, sell before 15:20 only on a stop loss', 'asked'), ORIGINAL)
    assert asked['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    # #1617: the owner asked for it, but payment waits for the owner's act on the row; told at setup.
    assert msg('payment_autonomy.run_not_entrusted') in results[-1]['payment']
    # The owner's words do not ask for this schedule (the fixture judges no): owner-work, told at setup.
    unasked = scheduled_row(c, owner(c, 'Change the strategy to a one or two day hold', 'unasked'),
                            'Hold one to two days and sell on the exit rule')
    assert unasked['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert msg('payment_autonomy.run_not_entrusted') in results[-1]['payment']
    run = run_of(c, unasked)
    assert c.service._authorize_payment_autonomy(run, None, 'sell') is None  # the rule itself is unchanged
