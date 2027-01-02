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
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_allowed'
    told = c.service.row_payment_text(row, lang='en')
    assert msg('payment_autonomy.run_allowed', 'en') in told and 'through broker now' in told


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
    told, _run, sent = told_and_gate(c, row)
    assert sent and told == 'payment_autonomy.run_allowed'
    observe(c, line, 850)  # a reached loss cap still does
    assert 'through api_request now' in c.service.row_payment_text(c.preps.get(row['id']), lang='en')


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
    assert [accounts for _root, accounts in found['open']] == [[parent]]
    assert found['refusals'] == [('loss_unknown', [child])]
    told = c.service.row_payment_text(row, lang='en')
    assert f'(accounts: {parent};' in told and f'through {child} now' in told
    with c.store.db() as db:
        refusal = c.service.payment_authority.account_caps_refusal
        run = run_of(c, row)
        assert refusal(run, child, db) == 'loss_unknown' and refusal(run, parent, db) is None


def scopes(c):
    """Every mix of two delegations: unnamed or named accounts, uncapped, capped, or on a stopped line."""
    stopped, active = open_line(c, 'Stopped'), open_line(c, 'Active')
    c.service.lines.write(stopped, c.owner, None, 'stopped', lambda brief: {**brief, 'state': 'stopped'})
    return {'stopped': {'line': stopped}, 'active': {'line': active}, 'plain': {},
            'capped': {'line': active, 'day_loss_limit': 100}}


ACCOUNTS = [None, ['broker'], ['shop'], ['broker', 'shop']]


@pytest.mark.parametrize('third', [None, ('capped', ['broker'])])
@pytest.mark.parametrize('first', ['stopped', 'active', 'plain', 'capped'])
@pytest.mark.parametrize('second', ['stopped', 'plain', 'capped'])
def test_each_account_is_told_open_exactly_when_the_gate_sends_there(case, first, second, third):
    """Codex P2 on #1931: the notice combines every delegation's scope, account by account, as the gate does."""
    c = case
    kinds = scopes(c)
    switch(c, True)
    row = line_row(c, kinds['active']['line'])
    run = run_of(c, row)
    n = 0
    for one in ACCOUNTS:
        for two in ACCOUNTS:
            for kind, names in ((first, one), (second, two), *([third] if third else [])):
                fields = {key: value for key, value in kinds[kind].items() if key != 'line'}
                delegate(c, kinds[kind].get('line'), **fields, **({'capabilities': names} if names else {}))
            found = c.service.payment_authority.run_authority(c.preps.get(row['id']))
            for account in ('broker', 'shop', 'elsewhere'):
                n += 1
                with c.store.db() as db:
                    refused = {name for _code, names in found['refusals'] for name in (names or [account])}
                    told = account not in refused and any(names is None or account in names for _r, names in found['open'])
                sent = bool(authorize(c, run, binding(run, argument=f'buy {n}'), capability=account))
                assert told == sent, (first, one, second, two, third, account, found)
            with c.store.db() as db:
                made = [root['id'] for root in owner_roots.standing(db, c.clock[0])]
            for root in made:
                c.service.set_standing_delegation({'revoke': root})


def test_reading_the_balance_ends_the_unmeasured_reason_1998(case):
    """#1998: the reason points at reading the balance, and one reading is enough for the next judgment."""
    c = case
    line = open_line(c, 'Account')
    capped_unmeasured(c, line)
    row = line_row(c, line)
    reason = msg('owner_roots.refusal_loss_unknown')
    assert reason in c.service.row_payment_text(c.preps.get(row['id']))
    observe(c, line, 1000)
    assert reason not in c.service.row_payment_text(c.preps.get(row['id']))


@pytest.mark.parametrize('state', sorted(STATES))
def test_one_listing_measures_the_loss_caps_once_and_says_what_each_row_alone_says(case, state, monkeypatch):
    """#2367: every row of a listing is told from one measurement; the gate never takes it."""
    c = case
    line = open_line(c, 'Account')
    STATES[state](c, line)
    rows = [c.preps.get(line_row(c, line)['id']) for _ in range(3)]
    alone = [c.service.row_payment_text(row) for row in rows]
    authority = c.service.payment_authority
    measured, real = [], authority._cap_measurements
    monkeypatch.setattr(authority, '_cap_measurements', lambda *args: measured.append(1) or real(*args))
    listed = c.service.settings_orchestrator._preparations()['cancel']['value_label']
    assert all(text in listed for text in alone)
    assert len(measured) == (1 if state.startswith('capped') else 0)


def test_the_gate_measures_again_after_a_listing(case):
    """#2367: a cap reached after a listing was read refuses the next order."""
    c = case
    line = open_line(c, 'Account')
    capped_measured(c, line)
    row = line_row(c, line)
    run = run_of(c, row)
    caps = c.service.payment_authority.listing_caps()
    assert caps() == ()
    observe(c, line, 850)
    assert caps() == ()  # the listing keeps its one measurement
    assert not authorize(c, run, binding(run, argument='buy 1'))
