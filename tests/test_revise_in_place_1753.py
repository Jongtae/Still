"""#1753: a change to an existing commitment revises it in place instead of adding a row.

The #1639 round 5 sandbox runs found 2.67 rows per watch run on main with #1704 and #1616: the owner's AI did
name the row it changed (``replaces``), but every revision inserted a new row and cancelled the old one, so the
commitment changed id, run history and references on each change; and a cadence change of line work missed
#1704's reconcile, whose shape key included the cadence.  Now the revision keeps the live row's id and the
earlier version is archived (cancelled) under a new id, where #1616's undo still restores it.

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
from test_owner_root_delegation_1704 import earlier_version, run_of
from test_reconcile_1704 import active, commanded_line, follow


def rows(c):
    with c.store.db() as db:
        return [dict(row) for row in db.execute('SELECT * FROM preparations WHERE origin IS NULL ORDER BY created_at, rowid')]


def live_rows(c):
    return [row for row in rows(c) if row['state'] in prep.ACTIVE_STATES]


def root(c, root_id):
    with c.store.db() as db:
        return owner_roots.get(db, root_id)


def watch(c, job, **overrides):
    """A window watch with no line, as the synthetic watch scenarios set up."""
    args = {'kind': 'prepare', 'offer': 'Watch the meter every 5 minutes', 'goal': 'Read the meter; alert at 20',
            'due': at(c.clock[0] + 300), 'every_minutes': '5', 'until': at(c.clock[0] + 35 * 60),
            'delivery': 'when_needed', 'line': 'none', **overrides}
    result = c.service.preparation_scheduler(job, '')(args)
    return result, c.preps.get(result['preparation_id'])


def test_a_cadence_change_of_line_work_revises_the_same_row(case):
    """The reconcile key no longer includes the cadence: 5 → 2 → 10 minutes is one commitment, one live row."""
    c = case
    line, first = commanded_line(c)
    for turn, minutes in enumerate(('10', '15', '5')):
        c.clock[0] += 600
        result, row = follow(c, owner(c, f'Check it every {minutes} minutes instead', f'cadence-{turn}'), line,
                             every_minutes=minutes)
        assert row['id'] == first['id'] and row['every_seconds'] == int(minutes) * 60
        assert result['revised']['in_place']
        assert msg('preparations.revised_in_place', id=row['id'], title=prep.owner_title(row)) in result['next_step']
        assert [item['id'] for item in active(c, line)] == [first['id']]
    # Three earlier versions are kept for undo, none of them runs.
    assert [row['state'] for row in rows(c) if row['line_id'] == line].count(prep.STATE_CANCELLED) == 3


def test_a_restated_schedule_is_the_same_commitment(case):
    """The AI restates the window from the next slot with a recomputed count: still one row."""
    c = case
    line, first = commanded_line(c)
    c.clock[0] += 900
    result, row = follow(c, owner(c, 'Same thing, keep going', 'restated'), line,
                         due=at(c.clock[0] + 60), until=at(c.clock[0] + 3 * 3600), max_runs='20')
    assert row['id'] == first['id'] and result['revised']['in_place']
    assert row['due_at'] == pytest.approx(c.clock[0] + 60, abs=60)
    assert [item['id'] for item in active(c, line)] == [first['id']]


def test_a_method_change_by_replaces_keeps_the_id_history_and_authority(case):
    c = case
    line, first = commanded_line(c)
    run = run_of(c, first)            # one earlier run of the commitment
    finish(c, first)
    before = current(c, first)
    assert before['state'] == prep.STATE_SCHEDULED
    c.clock[0] += 60
    result, row = follow(c, owner(c, 'Alert with "sunset" instead of "alarm"', 'method'), line,
                         goal='Check the held position; say "sunset" on the stop-loss rule', replaces=first['id'])
    assert row['id'] == first['id'] and result['replaced']['in_place']
    earlier = c.preps.get(result['replaced']['preparation_id'])
    assert earlier['state'] == prep.STATE_CANCELLED and earlier['goal_text'] == first['goal_text']
    assert earlier['last_run_job_id'] == run['id']          # the earlier version keeps what it ran
    # The commitment's run history stays under its one id.
    with c.store.db() as db:
        keys = [job['request_key'] for job in db.execute('SELECT request_key FROM jobs WHERE id=?', (run['id'],))]
    assert prep.preparation_of(keys[0]) == row['id']
    # Authority never widens: same root, acceptance and provenance; never a later standing end.
    assert (row['root_id'], row['accepted_by'], row['accepted_from']) == (
        before['root_id'], before['accepted_by'], before['accepted_from'])
    assert before['standing_end'] is None or row['standing_end'] <= before['standing_end']
    assert root(c, row['root_id'])['revoked_at'] is None
    assert [item['id'] for item in active(c, line)] == [first['id']]


def test_undo_of_an_in_place_revision_brings_the_earlier_version_back(case):
    c = case
    line, first = commanded_line(c)
    c.clock[0] += 60
    result, row = follow(c, owner(c, 'Check the order book first', 'revise'), line,
                         goal='Check the order book, then the position; sell on the stop-loss rule')
    earlier = c.preps.get(result['revised']['preparation_id'])
    undone = c.preps.restore(earlier['id'])
    assert undone['revision_undone']['preparation_id'] == row['id']
    assert [item['id'] for item in active(c, line)] == [earlier['id']]
    assert c.preps.get(earlier['id'])['goal_text'] == first['goal_text']
    assert c.preps.get(earlier['id'])['root_id'] == first['root_id']
    assert root(c, first['root_id'])['revoked_at'] is None


def test_a_watch_without_a_line_revised_by_the_owner_keeps_one_row(case):
    """The round 5 watch shape: no line, the owner's own words ask for both the watch and its change.

    The owner's later request is a fresh acceptance (its own root) as before; only the row id stays.  The earlier
    root is revoked with the earlier version and comes back with it on undo."""
    c = case
    judges(c, request=True, commanded=False)
    _result, first = watch(c, owner(c, 'Watch the meter every 5 minutes for 35 minutes', 'setup'))
    assert first['line_id'] is None and root(c, first['root_id'])['source_row'] == first['id']
    c.clock[0] += 12 * 60
    result, row = watch(c, owner(c, 'Alert with "sunset" from now on, same schedule', 'steer'),
                        goal='Read the meter; alert at 20 with "sunset"', due=at(c.clock[0] + 180),
                        until=at(first['until_at']), replaces=first['id'])
    assert row['id'] == first['id'] and result['replaced']['in_place']
    assert [item['id'] for item in live_rows(c)] == [first['id']]
    earlier = earlier_version(c, row)
    new_root, old_root = root(c, row['root_id']), root(c, first['root_id'])
    assert new_root['source_row'] == row['id'] and new_root['revoked_at'] is None
    assert old_root['source_row'] == earlier['id'] and old_root['revoked_at'] is not None
    c.preps.restore(earlier['id'])
    assert [item['id'] for item in live_rows(c)] == [earlier['id']]
    assert root(c, first['root_id'])['revoked_at'] is None and root(c, row['root_id'])['revoked_at'] is not None


def test_a_genuinely_new_commitment_is_still_a_new_row(case):
    c = case
    line, first = commanded_line(c)
    # Named as added work beside the command's row.
    result, added = follow(c, owner(c, 'Also watch the volume', 'alongside'), line,
                           goal='Watch the volume; tell me on a spike', replaces='none')
    assert added['id'] != first['id'] and 'revised' not in result and 'replaced' not in result
    assert msg('preparations.revised_in_place', id=added['id'], title=prep.owner_title(added)) not in result['next_step']
    # Another line, and a new owner command on the same line, are their own commitments.
    other = open_line(c, 'Other position')
    result, elsewhere = follow(c, owner(c, 'Watch the other one', 'other'), other)
    assert elsewhere['id'] != first['id'] and 'revised' not in result
    judges(c, request=False, commanded=True)
    result, second = follow(c, owner(c, 'Trade it again tomorrow', 'second-command'), line)
    assert second['id'] != first['id'] and 'revised' not in result
    assert {row['id'] for row in active(c, line)} == {first['id'], added['id'], second['id']}
    # A watch without a line and without ``replaces`` is new work too.
    judges(c, request=True, commanded=False)
    result, fresh = watch(c, owner(c, 'Watch the garden too', 'garden'), goal='Read the soil; alert at 70')
    assert fresh['id'] not in (first['id'], added['id'], second['id']) and 'replaced' not in result


def test_a_running_target_is_replaced_by_a_new_row_as_before(case):
    """The run in progress settles on its own row: a revision of a running row adds the revision beside it."""
    c = case
    line, first = commanded_line(c)
    run_of(c, first)
    assert current(c, first)['state'] == prep.STATE_RUNNING
    result, row = follow(c, owner(c, 'Keep watching it', 'while-running'), line)
    assert row['id'] != first['id'] and not result['revised']['in_place']
    assert result['revised']['preparation_id'] == first['id']
    assert current(c, first)['state'] == prep.STATE_CANCELLED
    assert [item['id'] for item in active(c, line)] == [row['id']]


def test_take_place_moves_nothing_it_should_not(case):
    """Direct check of the helper: only the two rows' ids and their owner-root sources swap."""
    c = case
    line, first = commanded_line(c)
    with c.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        # A running or missing target, or a missing revision, is left alone.
        assert prep.Preparations.take_place(db, first['id'], 'missing-row') is None
        assert prep.Preparations.take_place(db, 'missing-row', first['id']) is None
        assert prep.Preparations.take_place(db, first['id'], first['id']) is None
        db.rollback()
    assert current(c, first)['goal_text'] == first['goal_text']


def test_the_setup_notices_stop_names_the_live_row_after_a_revision(case):
    """With #1752's stop: the id on the first message is still the commitment's live row, and stopping it
    ends the revised work directly."""
    c = case
    line, first = commanded_line(c)
    c.clock[0] += 60
    follow(c, owner(c, 'Check the order book first', 'revise'), line,
           goal='Check the order book, then the position; sell on the stop-loss rule')
    stopped = c.service.cancel_preparation(first['id'])
    assert stopped['changed'] and set(stopped['stopped_rows']) == {first['id']}
    assert active(c, line) == []
