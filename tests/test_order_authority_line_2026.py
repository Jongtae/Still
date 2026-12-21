"""#2026: the plan and the worker read the order authority that stands now, instead of guessing about it.

Evidence class: model-free unit tests (local deterministic) over the real delegations, switch and current context.
"""
from personal_agent import owner_roots
from personal_agent.information_use import ORDER_AUTHORITY_LINE
from personal_agent.orchestrator import ROUTE_LINE_PREFIXES
from test_condition_check_orders_1194 import switch
from test_read_then_order_2021 import account, case, connect  # noqa: F401 - fixtures
from test_line_caps_all_roots_1849 import command_row
from test_owner_root_delegation_1704 import run_of


def line_of(c, run=None):
    text = c.service.current_context_text(run or run_of(c, command_row(c, c.line))) or ''
    return next((line for line in text.split('\n') if line.startswith(ORDER_AUTHORITY_LINE)), None)


def test_the_context_states_the_delegation_that_stands_its_scope_and_end(account):  # noqa: F811
    connect(account)
    line = line_of(account)
    assert 'payment autonomy on' in line and "entrusted line 'Account'" in line
    assert 'through fixture' in line and 'day_loss_pct 2' in line and 'until 20' in line
    assert line.startswith(ROUTE_LINE_PREFIXES)  # the plan reads it in its connections fact


def test_autonomy_off_and_an_ended_delegation_are_stated_as_they_are(account):  # noqa: F811
    connect(account)
    switch(account, False)
    run = run_of(account, command_row(account, account.line))
    assert 'payment autonomy off (each order or payment needs the owner to approve it)' in line_of(account, run)
    with account.store.db() as db:
        db.execute('UPDATE owner_roots SET ends_at=? WHERE kind=?', (account.clock[0] - 1, owner_roots.KIND_STANDING))
    # #2084: the owner's typed command that entrusts the line still stands, and is stated as what it is.
    line = line_of(account, run)
    assert '| standing delegation:' not in line and "owner command: the owner's own typed message entrusted line" in line
    with account.store.db() as db:
        db.execute('UPDATE owner_roots SET ends_at=? WHERE kind=?', (account.clock[0] - 1, owner_roots.KIND_COMMAND))
    assert line_of(account, run) is None
