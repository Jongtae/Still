"""#1752 (C17): an owner stop ends every row and wake of the commitment, including in-flight claims.

The #1639 round 5 sandbox run that woke after the owner's stop left two rows, one cancelled, and the surviving
row woke on the stopped watch's own 5-minute phase only after the stop: a live row of the same commitment the stop
never reached.  A commitment is every row its ``preparation_lineage`` events connect (#1616, #1746); a stop named
by any of them (a button on an earlier message, an earlier id) ends the live one, and a run claimed before the
stop and still finishing acts under no root and no standing delegation.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparation scheduler, owner
roots and payment gate, a FixtureDecisionEngine for the judgments and a fake clock.  No network, no model.
"""
import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from test_commitment_brief_versions_1616 import earlier, revise
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_owner_root_delegation_1704 import authorize, binding, delegate, run_of
from test_reconcile_1704 import active, commanded_line


def due_ids(c, later=3600):
    """Every slot the tick would claim within ``later`` seconds."""
    return [row['id'] for row in c.preps.due(c.clock[0] + later, limit=50)]


def root_of(c, row):
    with c.store.db() as db:
        return owner_roots.get(db, row['root_id'])


def test_a_stop_between_claim_and_start_runs_nothing(case):
    c = case
    _line, row = commanded_line(c)
    c.clock[0] = row['due_at']
    work_id = c.preps.start(c.preps.get(row['id']), channel='web', chat_id=None, now=c.clock[0])
    assert work_id and c.store.job(work_id)['status'] == 'queued'
    stopped = c.service.cancel_preparation(row['id'])
    assert stopped['changed'] and stopped['stopped_rows'] == {row['id']: stopped['updated_at']}
    # The claimed Work is refused at admission, before any engine turn; no later slot is due.
    with c.store.db() as db:
        assert prep.Preparations.run_refusal(db, work_id, c.clock[0]) == 'preparation-inactive'
    assert due_ids(c) == [] and c.preps.get(row['id'])['state'] == prep.STATE_CANCELLED
    assert c.preps.start(c.preps.get(row['id']), channel='web', chat_id=None, now=c.clock[0] + 300) is None


def test_a_run_still_finishing_after_the_stop_places_no_effect(case):
    c = case
    _line, row = commanded_line(c)
    switch(c, True)
    run = run_of(c, row)
    assert authorize(c, run, binding(run))   # before the stop the run acts under the command root
    delegate(c)                               # even a standing delegation that would cover the action
    c.service.cancel_preparation(row['id'])
    assert prep.Preparations.owns_running(c.preps.get(row['id']), run) is False
    assert c.service.row_root(c.preps.get(row['id'])) is None
    assert authorize(c, run, binding(run, argument='sell 2')) is None   # refused at dispatch


def test_a_stop_named_by_an_earlier_revision_ends_the_live_row(case):
    c = case
    line, first = commanded_line(c)
    result, second = revise(c, line, 'revise')
    # #1753: the revision keeps the live id; the earlier version is a cancelled row with an id of its own.
    first = earlier(c, result)
    assert c.preps.get(first['id'])['state'] == prep.STATE_CANCELLED and active(c, line)[0]['id'] == second['id']
    # A stop that names the earlier version's id; the commitment goes on in the live row.
    stopped = c.service.cancel_preparation(first['id'])
    assert stopped['changed'] and set(stopped['stopped_rows']) == {second['id']}
    assert active(c, line) == [] and due_ids(c) == []
    assert root_of(c, second)['revoked_reason'] == owner_roots.COMMAND_ROWS_CANCELLED
    with c.store.db() as db:
        assert prep.stopped(db, c.preps.get(first['id'])) and prep.stopped(db, c.preps.get(second['id']))


def test_a_stop_reaches_the_live_row_through_several_revisions_and_an_undo(case):
    c = case
    line, first = commanded_line(c)
    _result, second = revise(c, line, 'revise')
    result, third = revise(c, line, 'revise-again', goal='Check the order book twice, then the position')
    second = earlier(c, result)   # #1753: the second version, archived under its own id
    assert [row['id'] for row in active(c, line)] == [third['id']]
    c.preps.restore(second['id'])             # the owner's undo brings the second back in place of the third
    assert [row['id'] for row in active(c, line)] == [second['id']]
    stopped = c.service.cancel_preparation(third['id'])   # a stale id of the same commitment
    assert set(stopped['stopped_rows']) == {second['id']}
    assert active(c, line) == [] and due_ids(c) == []
    # The owner's undo of that stop restores exactly the row it ended.
    c.service.restore_preparation(second['id'], cancelled_at=stopped['stopped_rows'][second['id']])
    assert [row['id'] for row in active(c, line)] == [second['id']]


def test_a_replacement_after_the_stop_is_refused_and_nothing_wakes(case):
    c = case
    line, first = commanded_line(c)
    c.service.cancel_preparation(first['id'])
    from test_continuous_line_1218 import owner
    from test_reconcile_1704 import follow
    with pytest.raises(ToolError) as refused:
        follow(c, owner(c, 'Keep watching it, but check the order book first', 'late'), line, replaces=first['id'])
    assert refused.value.code == 'replace_not_found'
    assert active(c, line) == [] and due_ids(c) == []


def test_a_replaced_rows_own_run_keeps_its_root_while_the_commitment_goes_on(case):
    """Positive control: a revision cancels the earlier row but is not a stop; only the stop ends the root."""
    c = case
    line, first = commanded_line(c)
    _result, second = revise(c, line, 'revise')
    with c.store.db() as db:
        assert not prep.stopped(db, c.preps.get(first['id']))
        assert not prep.stopped(db, c.preps.get(second['id']))
    assert c.service.row_root(c.preps.get(first['id'])) is not None
    c.service.cancel_preparation(second['id'])
    with c.store.db() as db:
        assert prep.stopped(db, c.preps.get(first['id'])) and prep.stopped(db, c.preps.get(second['id']))
    assert c.service.row_root(c.preps.get(first['id'])) is None

