"""#2047: a line-bound delegation that names no connection caps what that line does, not every connection.

On 2026-12-18 a standing delegation bound to a trading line, set without naming a connection, was read as covering
every connection; a morning briefing's page action then tripped its unmeasured day cap and the owner was asked
whether to continue.  Now such a delegation covers the line's own Works and the connections its ledger reads; another
line's Work through another connection is not held by it.  Until the line's ledger has a source it stays fail-closed.

Evidence class: model-free unit tests (local deterministic) with the real QuickStore, ``AgentService``, payment gate,
line handler and ledger, a FixtureDecisionEngine and a fake clock.  No network, no model.
"""
from personal_agent import owner_roots
from personal_agent.messages import msg

from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import open_line
from test_delegation_caps_1832 import delegate, observe, trips
from test_line_caps_all_roots_1849 import ACCOUNT, OTHER, command_row, judges, refused_with, through
from test_owner_root_delegation_1704 import run_of


def unnamed_capped(c, totals=(1000, 850)):
    """A line whose ledger reads ``ACCOUNT`` and a delegation on it naming no connection (day cap 100)."""
    line = open_line(c, 'Account')
    for total in totals:
        observe(c, line, total, source=ACCOUNT)
    capping = delegate(c, line, effects=['browser'], day_loss_limit=100)
    switch(c, True)
    return line, capping


def test_another_lines_work_through_another_connection_is_not_held(case):
    c = case
    judges(c)
    line, _capping = unnamed_capped(c)
    other = run_of(c, command_row(c, open_line(c, 'Briefing')))
    assert through(c, other, OTHER)  # a briefing's or a shopping payment's connection: not this line's caps
    assert trips(c) == []


def test_the_lines_ledger_connection_is_held_for_any_work(case):
    c = case
    judges(c)
    _line, capping = unnamed_capped(c)
    other = run_of(c, command_row(c, open_line(c, 'Other line')))
    refused_with(c, other, owner_roots.LOSS_CAP_DAY)
    assert [(trip['root_id'], trip['cap']) for trip in trips(c)] == [(capping, owner_roots.LOSS_CAP_DAY)]


def test_the_lines_own_work_is_held_through_any_connection(case):
    c = case
    judges(c)
    line, _capping = unnamed_capped(c)
    run = run_of(c, command_row(c, line))
    refused_with(c, run, owner_roots.LOSS_CAP_DAY, account=OTHER)


def test_a_line_with_no_ledger_source_yet_stays_fail_closed(case):
    c = case
    judges(c)
    line = open_line(c, 'Account')
    delegate(c, line, effects=['browser'], day_loss_limit=100)
    switch(c, True)
    other = run_of(c, command_row(c, open_line(c, 'Briefing')))
    refused_with(c, other, owner_roots.LOSS_UNKNOWN, account=OTHER)


def test_the_notice_for_a_missing_read_tells_the_owner_nothing_to_do():
    """The setup text the unmeasured-cap notice appends (``loss_setup_notice``) when only a reading is missing."""
    from personal_agent.payment_authority import PaymentAuthority
    for status in ('no_read', 'unusable_read'):
        for lang in ('ko', 'en'):
            text = PaymentAuthority._loss_setup_text(status, lang)
            assert msg('owner_roots.ledger_run_read', lang) in text
            assert msg('owner_roots.ledger_review_map', lang) not in text


def test_a_run_under_another_lines_root_is_told_the_ledger_connection_is_closed(case):
    """``_open_scopes``: the run-authority guidance holds the line's ledger connection, not every account."""
    c = case
    judges(c)
    unnamed_capped(c)
    other = open_line(c, 'Other line')
    c.clock[0] += 1  # delegations listed by creation time: the new one is last
    other_root = delegate(c, other, capabilities=[OTHER, ACCOUNT])
    authority = c.service.payment_authority
    with c.store.db() as db:
        roots = [owner_roots.get(db, other_root)]
        opened, refused = authority._open_scopes(roots, db, c.clock[0])
    assert [(root['id'], free) for root, free in opened] == [(other_root, [OTHER])]
    assert refused == [(owner_roots.LOSS_CAP_DAY, [ACCOUNT])]

