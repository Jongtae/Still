"""#1753: a change to an existing commitment revises it instead of leaving another live row.

The #1639 round 5 sandbox runs counted 2.67 rows per watch run.  Kept sandboxes (#1639 4b and a re-run on
main) show the owner's AI naming the row it changed (``replaces``) for a method change; each such revision
is a new row recorded as the commitment's next version (#1616), with the earlier row cancelled.  The
remaining defect was in #1704's reconcile: its shape key included a window's cadence, so a later Work that
changed or restated the cadence of the same line work left two live rows.

A revision stays a new row: every run's request key names the row whose content and root it ran under, which
the information-use audit, receipts, check state and run history read (Codex P1 on #1762).

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparation scheduler and
owner roots, fixed judgments and a fake clock.  No network, no model.
"""
import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_commanded_standing_1678 import judges
from test_condition_checks_972 import case, current, finish  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner
from test_owner_root_delegation_1704 import run_of
from test_reconcile_1704 import active, commanded_line, follow


def root(c, root_id):
    with c.store.db() as db:
        return owner_roots.get(db, root_id)


def test_a_cadence_change_of_line_work_revises_it(case):
    """5 → 10 → 15 → 5 minutes is one commitment: one live row at each step, the earlier one cancelled."""
    c = case
    line, first = commanded_line(c)
    kept = first
    for turn, minutes in enumerate(('10', '15', '5')):
        c.clock[0] += 600
        result, row = follow(c, owner(c, f'Check it every {minutes} minutes instead', f'cadence-{turn}'), line,
                             every_minutes=minutes)
        assert row['every_seconds'] == int(minutes) * 60
        assert result['revised']['preparation_id'] == kept['id']
        assert msg('preparations.reconcile_revised', id=kept['id'], title=result['revised']['title']) in result['next_step']
        assert current(c, kept)['state'] == prep.STATE_CANCELLED
        # Authority never widens: same root and provenance, never a later standing end.
        assert (row['root_id'], row['accepted_by'], row['accepted_from']) == (
            first['root_id'], first['accepted_by'], first['accepted_from'])
        assert first['standing_end'] is None or row['standing_end'] <= first['standing_end']
        assert [item['id'] for item in active(c, line)] == [row['id']]
        kept = row
    assert root(c, first['root_id'])['revoked_at'] is None


def test_a_restated_schedule_revises_the_same_work(case):
    """The AI restates the window from the next slot with a recomputed count: still one live row."""
    c = case
    line, first = commanded_line(c)
    c.clock[0] += 900
    result, row = follow(c, owner(c, 'Same thing, keep going', 'restated'), line,
                         due=at(c.clock[0] + 60), until=at(c.clock[0] + 3 * 3600), max_runs='20', every_minutes='10')
    assert result['revised']['preparation_id'] == first['id']
    assert [item['id'] for item in active(c, line)] == [row['id']]


def test_two_rows_of_one_shape_at_different_cadences_are_named_not_guessed(case):
    """Without the cadence in the key, a stop-loss and a take-profit watch at different cadences are the same
    shape: a later change names which one it changes (``replaces``) or adds (``replaces: none``)."""
    from personal_agent.agent_runtime import ToolError
    c = case
    judges(c, request=False, commanded=True)
    line = open_line(c)
    job = owner(c, 'Trade the held stock: stop-loss and take-profit', 'two')
    _r, stop = follow(c, job, line, goal='Stop-loss: sell if down 3%', every_minutes='5')
    _r, take = follow(c, job, line, goal='Take-profit: sell if up 5%', every_minutes='10')
    judges(c, request=False, commanded=False)
    later = owner(c, 'Check the stop-loss every 15 minutes', 'later')
    with pytest.raises(ToolError) as refused:
        follow(c, later, line, goal='Stop-loss: sell if down 3%', every_minutes='15')
    assert refused.value.code == 'reconcile_ambiguous'
    assert {row['id'] for row in active(c, line)} == {stop['id'], take['id']}
    result, changed = follow(c, later, line, goal='Stop-loss: sell if down 3%', every_minutes='15', replaces=stop['id'])
    assert result['replaced']['preparation_id'] == stop['id']
    assert {row['id'] for row in active(c, line)} == {take['id'], changed['id']}


def test_a_genuinely_new_commitment_is_still_a_new_row(case):
    c = case
    line, first = commanded_line(c)
    result, added = follow(c, owner(c, 'Also watch the volume', 'alongside'), line,
                           goal='Watch the volume; tell me on a spike', every_minutes='10', replaces='none')
    assert 'revised' not in result and 'replaced' not in result
    other = open_line(c, 'Other position')
    result, elsewhere = follow(c, owner(c, 'Watch the other one', 'other'), other, every_minutes='10')
    assert 'revised' not in result and elsewhere['root_id'] != first['root_id']
    judges(c, request=False, commanded=True)
    result, second = follow(c, owner(c, 'Trade it again tomorrow', 'second-command'), line, every_minutes='10')
    assert 'revised' not in result and second['root_id'] != first['root_id']
    assert {row['id'] for row in active(c, line)} == {first['id'], added['id'], second['id']}


def test_an_earlier_run_still_resolves_to_the_row_and_root_it_ran_under(case):
    """Codex P1 on #1762: after a revision, a run's request key names the row whose content and owner root
    it ran under, never the revision's (the information-use audit, receipts and check state read it)."""
    c = case
    judges(c, request=True, commanded=False)
    job = owner(c, 'Watch the meter every 5 minutes for an hour', 'setup')
    args = {'kind': 'prepare', 'offer': 'Watch the meter', 'goal': 'Read the meter; alert at 20',
            'due': at(c.clock[0] + 300), 'every_minutes': '5', 'until': at(c.clock[0] + 3600),
            'delivery': 'when_needed', 'line': 'none'}
    first = c.preps.get(c.service.preparation_scheduler(job, '')(args)['preparation_id'])
    run = run_of(c, first)
    finish(c, first)
    c.clock[0] += 60
    steer = owner(c, 'Alert with "sunset" from now on', 'steer')
    result = c.service.preparation_scheduler(steer, '')({**args, 'goal': 'Read the meter; alert at 20 with "sunset"',
                                                         'due': at(c.clock[0] + 180), 'replaces': first['id']})
    revised = c.preps.get(result['preparation_id'])
    assert revised['id'] != first['id'] and revised['root_id'] != first['root_id']   # the owner's new request
    ran = c.preps.get(prep.preparation_of(c.store.job(run['id'])['request_key']))
    assert ran['id'] == first['id'] and ran['goal_text'] == first['goal_text'] and ran['root_id'] == first['root_id']
    assert ran['state'] == prep.STATE_CANCELLED
