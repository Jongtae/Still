"""#2224: a standing delegation that names a line is used only by that line's runs and checks.

Owner decision 2026-12-26.  Before it, any run with no owner root of its own could order under such a delegation,
also one Still set up for something unrelated.  Its loss caps still hold the whole account (#1849).

Evidence class: model-free unit tests (local deterministic) with the real store, payment gate and check runner.
"""
import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep

from test_condition_check_orders_1194 import POST, receipts, run_due, setup_check, switch
from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import open_line
from test_delegation_caps_1832 import delegate, gate, observe, trips
from test_owner_root_delegation_1704 import binding, run_of, still_row


def authority(c, row):
    return c.service.payment_authority.run_authority(row)


@pytest.mark.parametrize('acting', ['no line', 'another line'])
def test_a_run_outside_the_line_neither_orders_nor_is_told_it_may(case, acting):
    c = case
    line = open_line(c, 'Account')
    other = open_line(c, 'Dinner') if acting == 'another line' else None
    delegate(c, line)
    switch(c, True)
    row = still_row(c, line=other)
    run = run_of(c, row)
    # Neither a ticket nor a dispatch, which reads the authority again.
    assert c.service._authorize_payment_autonomy(run, binding(run), 'buy') is None
    assert gate(c, run) is None
    found = authority(c, row)
    assert found['open'] == [] and found['key'] != 'payment_autonomy.run_delegated'
    assert receipts(c, row) == []


def test_a_run_of_the_line_still_orders_under_it(case):
    c = case
    line = open_line(c, 'Account')
    root = delegate(c, line)
    switch(c, True)
    row = still_row(c, line=line)
    assert gate(c, run_of(c, row))['root'] == root
    found = authority(c, row)
    assert found['key'] == 'payment_autonomy.run_delegated' and [item['id'] for item, _ in found['open']] == [root]


def test_a_delegation_that_names_no_line_still_covers_any_run(case):
    c = case
    line = open_line(c, 'Account')
    delegate(c, line)
    c.clock[0] += 1
    unbound = delegate(c)
    switch(c, True)
    row = still_row(c)
    assert gate(c, run_of(c, row))['root'] == unbound
    assert [item['id'] for item, _ in authority(c, row)['open']] == [unbound]


def test_a_reached_cap_of_the_line_still_holds_the_account_for_an_unrelated_run(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    delegate(c, line, capabilities=['fixture'], day_loss_limit=100)
    c.clock[0] += 1
    delegate(c)  # covers any run, but not past the account's reached cap
    switch(c, True)
    run = run_of(c, still_row(c))
    assert gate(c, run, capability='fixture') is None
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY]
    assert gate(c, run, argument='buy 2', capability='elsewhere')


@pytest.mark.parametrize('own', [True, False])
def test_a_check_orders_and_keeps_running_past_the_wake_cap_only_for_its_own_line(case, own):
    c = case
    line = open_line(c, 'Account')
    row = setup_check(c, owner_accepted=False, line=line if own else None)
    delegate(c, line, effects=['code_run'], capabilities=['fixture'])
    switch(c, True)
    with c.store.db() as db:
        stored = db.execute('SELECT * FROM preparations WHERE id=?', (row['id'],)).fetchone()
        assert c.checks._can_run_at_wake_cap(db, stored) is own
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    sent = []
    assert run_due(c, sent)['allow'] is own
    assert sent == ([POST] if own else []) and len(receipts(c, row)) == int(own)


def test_a_run_whose_finished_line_row_was_deleted_is_still_the_lines(case):
    c = case
    line = open_line(c, 'Account')
    root = delegate(c, line)
    switch(c, True)
    row = still_row(c, line=line)
    run = run_of(c, row)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET state=? WHERE id=?', (prep.STATE_DELIVERED, row['id']))
    c.preps.delete(row['id'])
    with c.store.db() as db:
        assert owner_roots.work_line(db, run) == line
        assert owner_roots.line_allows(owner_roots.get(db, root), owner_roots.work_line(db, run))
