"""#1898: what a run is told about its orders and what the payment gate decides are one decision.

Live, 2026-12-14: an entrusted line's runs were told "the owner's AI set this up without a command covering its
orders" while a standing delegation covered the line, so they never tried; 42 runs, 0 attempts, 0 refusals.  The gate
would have acted (``row_standing_refusal``'s own docstring says so).  Here, for each state a line run can be in, a
run is told it may order exactly when the gate lets the same run's order through, and a refusing line or loss cap is
named.

Evidence class: model-free unit tests (local deterministic) with the real QuickStore, ``AgentService`` and payment
gate, a fake clock, no network and no model.
"""
import pytest

from personal_agent import owner_roots, preparations as prep
from personal_agent.messages import msg
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import open_line
from test_delegation_caps_1832 import delegate, observe
from test_owner_root_delegation_1704 import authorize, binding, run_of

MAY_ORDER = {'payment_autonomy.run_allowed', 'payment_autonomy.run_delegated'}


def line_row(c, line):
    """A run the owner's AI set up for the line in conversation, with no root of its own (the live shape)."""
    return c.preps.create(kind=prep.KIND_PREPARE, goal='Check the account and act within the rules',
                          due_at=c.clock[0] + 120, timezone='UTC', recurrence=None, channel='web',
                          created_from=c.owner, state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK,
                          line_id=line)


def told_and_gate(c, row):
    run = run_of(c, row)
    told = c.service.row_payment_standing(c.preps.get(row['id']))
    receipt = authorize(c, run, binding(run, argument='buy 1'))
    return told, run, bool(receipt)


def uncapped(c, line):
    delegate(c, line)
    switch(c, True)


def capped_unmeasured(c, line):
    delegate(c, line, day_loss_limit=100)
    switch(c, True)


def capped_measured(c, line):
    observe(c, line, 1000)
    delegate(c, line, day_loss_limit=100)
    switch(c, True)


def capped_reached(c, line):
    observe(c, line, 1000)
    observe(c, line, 850)
    delegate(c, line, day_loss_limit=100)
    switch(c, True)


def no_delegation(c, line):
    switch(c, True)


def autonomy_off(c, line):
    delegate(c, line)
    switch(c, False)


STATES = {'uncapped': uncapped, 'capped_unmeasured': capped_unmeasured, 'capped_measured': capped_measured,
          'capped_reached': capped_reached, 'no_delegation': no_delegation, 'autonomy_off': autonomy_off}


@pytest.mark.parametrize('state', sorted(STATES))
def test_a_run_is_told_it_may_order_exactly_when_the_gate_lets_it(case, state):
    c = case
    line = open_line(c, 'Account')
    STATES[state](c, line)
    told, _run, sent = told_and_gate(c, line_row(c, line))
    assert (told in MAY_ORDER) == sent, (state, told)


def test_a_line_run_under_the_owners_delegation_is_told_it_may_order(case):
    """The live regression: a rootless line run under a covering delegation was told it was not entrusted."""
    c = case
    line = open_line(c, 'Account')
    uncapped(c, line)
    row = line_row(c, line)
    told, _run, sent = told_and_gate(c, row)
    assert sent and told == 'payment_autonomy.run_delegated'
    assert 'api_request' in c.service.row_payment_text(c.preps.get(row['id']))


def test_an_unmeasurable_loss_is_named_as_the_reason(case):
    c = case
    line = open_line(c, 'Account')
    capped_unmeasured(c, line)
    row = line_row(c, line)
    told, _run, sent = told_and_gate(c, row)
    assert not sent and told == 'payment_autonomy.run_capped'
    assert msg('owner_roots.refusal_loss_unknown') in c.service.row_payment_text(c.preps.get(row['id']))


def test_with_no_delegation_the_run_is_still_told_it_was_not_entrusted(case):
    c = case
    line = open_line(c, 'Account')
    no_delegation(c, line)
    told, _run, sent = told_and_gate(c, line_row(c, line))
    assert not sent and told == 'payment_autonomy.run_not_entrusted'


def test_a_cap_on_one_account_is_told_for_that_account_only(case):
    """A commanded row may use any account; another delegation's cap refuses only the account it names."""
    c = case
    line = open_line(c, 'Account')
    delegate(c, line, capabilities=['broker'], day_loss_limit=100)
    switch(c, True)
    row = c.preps.create(kind=prep.KIND_PREPARE, goal='Order the groceries', due_at=c.clock[0] + 120, timezone='UTC',
                         recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_SCHEDULED,
                         accepted_by=prep.ACCEPTED_OWNER_REQUEST)
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_capped'
    told = c.service.row_payment_text(row, lang='en')
    assert 'through broker now' in told


def test_the_missing_ledger_notice_agrees_with_the_gate_on_the_owners_own_order(case):
    """Live 2026-12-15: an owner-typed order Work read "orders are blocked" and gave up without trying.

    The gate sends the owner's own typed order whatever the caps say (D11); the notice now says so.
    """
    from test_continuous_line_1218 import owner
    c = case
    line = open_line(c, 'Account')
    capped_unmeasured(c, line)
    [root] = c.service.standing_delegations(settings_view=True)['delegations']
    assert msg('owner_roots.ledger_still_sends', 'en') in root['loss_setup']['en']
    typed, run = owner(c, 'Buy it now', 'typed-order'), run_of(c, line_row(c, line))
    refusal = c.service.payment_authority.account_caps_refusal
    with c.store.db() as db:
        assert refusal(typed, 'api_request', db) is None
        assert refusal(run, 'api_request', db) == 'loss_unknown'


def test_another_delegations_stopped_line_does_not_refuse_a_run_with_its_own_root(case):
    """Only its loss caps reach other runs of the account; its line stop refuses under that delegation alone."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    delegate(c, line, capabilities=['api_request'], day_loss_limit=100)
    switch(c, True)
    row = c.preps.create(kind=prep.KIND_PREPARE, goal='Order the groceries', due_at=c.clock[0] + 120, timezone='UTC',
                         recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_SCHEDULED,
                         accepted_by=prep.ACCEPTED_OWNER_REQUEST)
    c.service.lines.write(line, c.owner, None, 'stopped', lambda brief: {**brief, 'state': 'stopped'})
    with c.store.db() as db:
        [delegation] = owner_roots.standing(db, c.clock[0])
        assert c.service.payment_authority.caps_code(delegation, db) == owner_roots.LINE_NOT_ACTIVE
    told, _run, sent = told_and_gate(c, row)
    assert sent and told == 'payment_autonomy.run_allowed'
    observe(c, line, 850)  # a reached loss cap still does
    assert c.service.row_payment_standing(c.preps.get(row['id'])) == 'payment_autonomy.run_capped'


def test_a_cap_on_a_subdomain_is_told_to_a_run_under_the_parent_origin(case):
    """The parent origin's delegation also reaches the subdomain, where the gate refuses for the other one's cap."""
    c = case
    parent, child = 'https://example.test', 'https://pay.example.test'
    line = open_line(c, 'Account')
    delegate(c, None, capabilities=[parent])
    delegate(c, line, capabilities=[child], day_loss_limit=100)  # no balance read: unmeasurable
    switch(c, True)
    row = line_row(c, line)
    found = c.service.payment_authority.run_authority(row)
    assert (found['key'], found['accounts']) == ('payment_autonomy.run_capped', [child])
    told = c.service.row_payment_text(row, lang='en')
    assert f'through {child} now' in told
    with c.store.db() as db:
        refusal = c.service.payment_authority.account_caps_refusal
        run = run_of(c, row)
        assert refusal(run, child, db) == 'loss_unknown' and refusal(run, parent, db) is None
