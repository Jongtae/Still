"""#1710 (#1704 slice 3): a new Work about an existing command revises that command's rows, keyed by root plus line.

The owner's 2026-12-08 observation: one command left several look-alike rows (one entrusted line had two
periodic accounts, and repeated follow-ups for one command).  A command stays one command: the rows set up to
carry it out hang under its root and are revised, not duplicated (Kubernetes controller reconcile).

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, scheduler, payment gate and
migration, a FixtureDecisionEngine for the two judgments and a fake clock.  No network, no model.
"""
import sqlite3

import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from test_commanded_standing_1678 import COMMAND, judges
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner
from test_owner_root_delegation_1704 import authorize, binding, run_of


def follow(c, job, line, **overrides):
    """The follow-up a trading Work sets up for its line; returns the tool result and the stored row."""
    day_end = c.preps.owner_day_end(c.clock[0])
    args = {'kind': 'prepare', 'offer': 'Watch the position every 5 minutes',
            'goal': 'Check the held position; sell on the stop-loss rule', 'due': at(c.clock[0] + 120),
            'every_minutes': '5', 'until': at(day_end + 6 * 3600), 'line': line, **overrides}
    result = c.service.preparation_scheduler(job, '')(args)
    return result, c.preps.get(result['preparation_id'])


def active(c, line):
    with c.store.db() as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM preparations WHERE line_id=? AND origin IS NULL AND state IN (?,?,?,?)",
            (line, *prep.ACTIVE_STATES)).fetchall()]


def commanded_line(c):
    """Work 1: the owner's command; its follow-up row points at the Work's command root."""
    judges(c, request=False, commanded=True)
    line = open_line(c, 'Held position')
    _result, row = follow(c, owner(c, COMMAND, 'command'), line)
    assert row['root_id'] and c.service.row_root(row)['kind'] == owner_roots.KIND_COMMAND
    # Later Works only ask about the work; they neither ask for a schedule nor command a new action.
    judges(c, request=False, commanded=False)
    return line, row


def test_repeated_works_about_one_command_do_not_grow_parallel_active_rows(case):
    c = case
    line, first = commanded_line(c)
    kept = first
    for turn in range(3):
        result, row = follow(c, owner(c, 'How is it going? Keep watching it', f'again-{turn}'), line,
                             goal=f'Check the held position (turn {turn}); sell on the stop-loss rule')
        assert row['root_id'] == first['root_id']  # derived work of the same command
        # Preflight P1: the revision keeps the target's provenance (#821 sign-in, owner-accepted), never a later end.
        assert (row['accepted_by'], row['accepted_from']) == (first['accepted_by'], first['accepted_from'])
        assert first['standing_end'] is None or (row['standing_end'] is not None
                                                 and row['standing_end'] <= first['standing_end'])
        # #1753: the revision continues the same row; its earlier version is kept under a new id, cancelled.
        assert row['id'] == kept['id'] and result['revised']['in_place']
        earlier = c.preps.get(result['revised']['preparation_id'])
        assert earlier['state'] == prep.STATE_CANCELLED and earlier['goal_text'] == kept['goal_text']
        assert {earlier['id'], kept['id']}.isdisjoint(other['preparation_id'] for other in result.get('still_active', []))
        kept = row
    assert [row['id'] for row in active(c, line)] == [kept['id']]
    assert c.service.row_standing_refusal(kept) is None  # the revised row keeps the command's authority


def test_rows_set_up_within_one_work_are_kept_side_by_side(case):
    c = case
    judges(c, request=False, commanded=True)
    line = open_line(c)
    job = owner(c, COMMAND, 'two')
    _r, one = follow(c, job, line)
    result, two = follow(c, job, line, goal='Also check the position; sell on the stop-loss rule')
    assert one['root_id'] == two['root_id'] and 'revised' not in result
    assert {row['id'] for row in active(c, line)} == {one['id'], two['id']}


def test_a_different_command_or_line_is_not_merged(case):
    c = case
    line, first = commanded_line(c)
    other_line = open_line(c, 'Other position')
    result, elsewhere = follow(c, owner(c, 'Keep watching the other one', 'other-line'), other_line)
    assert 'revised' not in result and elsewhere['root_id'] != first['root_id']
    # A new owner command is a new root, even for the same line: both commands' rows stand.
    judges(c, request=False, commanded=True)
    result, second = follow(c, owner(c, COMMAND + ' and again tomorrow', 'second-command'), line)
    assert 'revised' not in result and second['root_id'] != first['root_id']
    assert {row['id'] for row in active(c, line)} == {first['id'], second['id']}


def test_a_dependent_never_replaces_the_row_the_owner_accepted(case):
    from test_correction_keeps_standing_1234 import accepted_row, judged
    c = case
    judged(c)
    line = open_line(c)
    accepted = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST, line=line)
    with c.store.db() as db:
        assert owner_roots.get(db, accepted['root_id'])['source_row'] == accepted['id']
    judges(c, request=False, commanded=False)
    result, extra = follow(c, owner(c, 'Keep an eye on it as well', 'extra'), line)
    assert 'revised' not in result
    assert c.preps.get(accepted['id'])['state'] == prep.STATE_SCHEDULED
    assert {row['id'] for row in active(c, line)} == {accepted['id'], extra['id']}


def test_revising_a_running_row_causes_no_double_effect(case):
    c = case
    line, first = commanded_line(c)
    switch(c, True)
    run = run_of(c, first)
    assert authorize(c, run, binding(run))  # the old row's run placed the sell
    result, revised = follow(c, owner(c, 'Keep watching it', 'while-running'), line)
    assert result['revised']['preparation_id'] == first['id']
    assert c.preps.get(first['id'])['state'] == prep.STATE_CANCELLED  # no future run of the old row
    assert [row['id'] for row in active(c, line)] == [revised['id']]
    again = run_of(c, revised)
    with pytest.raises(ToolError) as refused:
        authorize(c, again, binding(again))  # the same sell under the same root is not placed twice
    assert refused.value.code == 'payment_replayed'


def test_a_recurring_row_keeps_one_pending_piece_and_never_touches_another_chain(case):
    c = case
    judges(c, request=False, commanded=True)
    line = open_line(c)
    job = owner(c, COMMAND, 'pieces')
    _r, one = follow(c, job, line)
    _r, two = follow(c, job, line, goal='Also check the position; sell on the stop-loss rule')

    def piece(run, goal):
        return c.service.preparation_scheduler(run, '')(
            {'kind': 'prepare', 'offer': 'Next step', 'goal': goal, 'due': at(c.clock[0] + 600), 'line': line})

    run_one = run_of(c, one)
    first = piece(run_one, 'Continue the first chain')
    # The piece an earlier run of the same recurring row left waiting.
    with c.store.db() as db:
        # Left by an earlier run, with delivery settings the parent no longer has (Codex review P2).
        db.execute('UPDATE preparations SET piece_of=?,channel=?,delivery_mode=? WHERE id=?',
                   (prep.slot_key(prep.request_key(one['id'], one['due_at'] - 300)), 'stale-channel',
                    prep.DELIVERY_WHEN_NEEDED, first['preparation_id']))
    revised = piece(run_one, 'Continue the first chain, revised')
    assert revised['preparation_id'] == first['preparation_id'] and revised.get('revised_pending')
    stored = c.preps.get(first['preparation_id'])
    parent = c.preps.get(one['id'])
    assert (stored['channel'], stored['delivery_mode']) == (parent['channel'], parent.get('delivery_mode'))
    # A sibling row's run under the same root gets its own piece; the first chain's piece is untouched.
    other = piece(run_of(c, two), 'Continue the second chain')
    assert other['preparation_id'] != first['preparation_id'] and not other.get('revised_pending')
    with c.store.db() as db:
        pending = db.execute('SELECT goal_text FROM preparations WHERE line_id=? AND origin=? AND state=? ORDER BY goal_text',
                             (line, prep.ORIGIN_LINE_PIECE, prep.STATE_SCHEDULED)).fetchall()
    assert [row['goal_text'] for row in pending] == ['Continue the first chain, revised', 'Continue the second chain']


def test_work_of_another_shape_under_the_same_command_is_not_revised(case):
    c = case
    line, first = commanded_line(c)
    # A one-off follow-up or a daily summary is other work than the 5-minute watch: both stand next to it.
    result, once = follow(c, owner(c, 'Look again in ten minutes', 'once'), line,
                          every_minutes=None, until=None, goal='Look at the position once more')
    assert 'revised' not in result
    result, daily = follow(c, owner(c, 'Also summarise it every morning', 'daily'), line,
                           every_minutes=None, until=None, recurrence='daily', goal='Summarise the position')
    assert 'revised' not in result
    assert {row['id'] for row in active(c, line)} == {first['id'], once['id'], daily['id']}


def accounts(c, line):
    with c.store.db() as db:
        return [dict(row) for row in db.execute(
            'SELECT * FROM preparations WHERE line_id=? AND origin=? ORDER BY created_at, rowid',
            (line, prep.ORIGIN_LINE_ACCOUNT)).fetchall()]


def ensure(c, line):
    with c.store.db() as db:
        return c.preps.ensure_line_account(c.service.lines.current(line), created_from=c.owner, db=db)


def test_a_line_has_at_most_one_active_periodic_account(case):
    c = case
    line = open_line(c)
    assert ensure(c, line) and ensure(c, line) is None
    assert [row['state'] for row in accounts(c, line)] == [prep.STATE_SCHEDULED]
    # The store itself refuses a second active account, whatever path tries to add one.
    with c.store.db() as db, pytest.raises(sqlite3.IntegrityError):
        db.execute('INSERT INTO preparations(id,owner,kind,goal_text,due_at,timezone,channel,state,created_at,'
                   'updated_at,origin,line_id) SELECT ?,owner,kind,goal_text,due_at,timezone,channel,state,created_at,'
                   'updated_at,origin,line_id FROM preparations WHERE line_id=? AND origin=?',
                   ('duplicate', line, prep.ORIGIN_LINE_ACCOUNT))


def test_the_owners_undo_cannot_bring_back_a_second_active_account(case):
    c = case
    line = open_line(c)
    old = ensure(c, line)
    c.preps.cancel(old['id'])
    new = ensure(c, line)
    assert new and new['id'] != old['id']
    try:
        c.preps.restore(old['id'])
    except prep.PreparationRefusal as refused:
        assert refused.code == 'reconcile_account_exists'
    assert [row['id'] for row in accounts(c, line) if row['state'] in prep.ACTIVE_STATES] == [new['id']]


def test_migration_collapses_duplicate_accounts_once_and_keeps_the_count(case):
    c = case
    line = open_line(c)
    kept = ensure(c, line)
    with c.store.db() as db:
        db.execute('DROP INDEX preparations_one_line_account')
        db.execute('INSERT INTO preparations(id,owner,kind,goal_text,due_at,timezone,channel,state,created_at,'
                   'updated_at,origin,line_id,check_status) SELECT ?,owner,kind,goal_text,due_at,timezone,channel,state,'
                   'created_at+1,updated_at,origin,line_id,? FROM preparations WHERE id=?',
                   ('second', '{"totals": {"runs": 4, "wakes": 2}}', kept['id']))
        db.execute("DELETE FROM config WHERE key LIKE '%line_account%'")
        prep.migrate(db)
        prep.migrate(db)  # once per store: a second open changes nothing
    rows = accounts(c, line)
    assert [row['id'] for row in rows if row['state'] in prep.ACTIVE_STATES] == [kept['id']]
    assert [row['last_outcome'] for row in rows if row['id'] == 'second'] == ['reconciled']
    assert '"runs": 4' in (c.preps.get(kept['id'])['check_status'] or '')  # the account's totals are not lost


def test_migration_keeps_the_pieces_of_a_replaced_chain_top_standing_as_runtime_does(case):
    """Slice-1 review finding 3: a replacement moves the acceptance to its successor at runtime; migration must too."""
    import json
    c = case
    line = open_line(c)

    def legacy(key, accepted_by, state=prep.STATE_SCHEDULED, **extra):
        row = c.preps.create(kind=prep.KIND_PREPARE, goal=f'Goal {key}', due_at=c.clock[0] + 120, timezone='UTC',
                             recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_PROPOSED,
                             line_id=line)
        values = {'accepted_by': accepted_by, 'state': state, 'root_id': None, **extra}
        with c.store.db() as db:
            db.execute(f"UPDATE preparations SET {','.join(k + '=?' for k in values)} WHERE id=?",
                       (*values.values(), row['id']))
        return row['id']

    replaced = legacy('old', prep.ACCEPTED_OWNER_BUTTON, state=prep.STATE_CANCELLED)
    successor = legacy('new', prep.ACCEPTED_OWNER_BUTTON)
    piece = legacy('piece', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(replaced, 1))
    cancelled_alone = legacy('alone', prep.ACCEPTED_OWNER_BUTTON, state=prep.STATE_CANCELLED)
    orphan = legacy('orphan', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(cancelled_alone, 1))
    with c.store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (successor, 'preparation_lineage', 'replaced', json.dumps({'replaces': replaced}), c.clock[0]))
        db.execute('DELETE FROM owner_roots')
        db.execute('DELETE FROM config WHERE key=?', (prep.ROOTS_MIGRATION,))
        prep.migrate_roots(db, now=c.clock[0])
    with c.store.db() as db:
        assert owner_roots.get(db, c.preps.get(successor)['root_id'])['source_row'] == successor
    assert c.preps.get(piece)['root_id'] == c.preps.get(successor)['root_id']
    assert c.service.row_standing_refusal(c.preps.get(piece)) is None
    # A cancellation that was no replacement still revokes, as before.
    assert c.service.row_standing_refusal(c.preps.get(orphan)) == 'payment_autonomy.standing_required'
    # And cancelling the successor revokes the root for the piece, as at runtime.
    c.preps.cancel(successor)
    assert c.service.row_standing_refusal(c.preps.get(piece)) == 'payment_autonomy.standing_required'


def test_a_store_migrated_by_slice_1_gets_the_replaced_tops_pieces_back(case):
    """Blind review: slice 1's migration already ran on existing stores, so its result is repaired once."""
    import json
    c = case
    line = open_line(c)
    judges(c, request=False, commanded=False)

    def legacy(key, accepted_by, state=prep.STATE_SCHEDULED, **extra):
        row = c.preps.create(kind=prep.KIND_PREPARE, goal=f'Goal {key}', due_at=c.clock[0] + 120, timezone='UTC',
                             recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_PROPOSED,
                             line_id=line)
        with c.store.db() as db:
            values = {'accepted_by': accepted_by, 'state': state, **extra}
            db.execute(f"UPDATE preparations SET {','.join(k + '=?' for k in values)} WHERE id=?",
                       (*values.values(), row['id']))
        return row['id']

    replaced = legacy('old', prep.ACCEPTED_OWNER_BUTTON, state=prep.STATE_CANCELLED)
    successor = legacy('new', prep.ACCEPTED_OWNER_BUTTON)
    piece = legacy('piece', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(replaced, 1))
    plain = legacy('plain', prep.ACCEPTED_OWNER_WORK)
    with c.store.db() as db:
        # What slice 1's migration left: the replaced top's root revoked as migrated-cancelled, the piece under it.
        old_root = owner_roots.acceptance_root(db, c.clock[0], source_row=replaced, source_work=c.owner, ends_at=None)
        owner_roots.revoke_sourced(db, c.clock[0], replaced, 'migrated-cancelled')
        new_root = owner_roots.acceptance_root(db, c.clock[0], source_row=successor, source_work=c.owner, ends_at=None)
        db.execute('UPDATE preparations SET root_id=? WHERE id IN (?,?,?)', (old_root, replaced, piece, plain))
        db.execute('UPDATE preparations SET root_id=? WHERE id=?', (new_root, successor))
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (successor, 'preparation_lineage', 'replaced', json.dumps({'replaces': replaced}), c.clock[0]))
        db.execute("DELETE FROM config WHERE key='preparations_replaced_tops_1710'")
    assert c.service.row_standing_refusal(c.preps.get(piece)) == 'payment_autonomy.standing_required'
    with c.store.db() as db:
        prep.migrate(db)
        prep.migrate(db)
    assert c.preps.get(piece)['root_id'] == new_root
    assert c.service.row_standing_refusal(c.preps.get(piece)) is None
    assert c.preps.get(plain)['root_id'] == old_root  # only the chain's pieces follow; nothing else gains a root


def test_with_several_rows_of_one_shape_the_worker_names_the_one_it_changes(case):
    """Preflight P1: a later Work about the stop-loss never cancels the take-profit watch by guess."""
    c = case
    judges(c, request=False, commanded=True)
    line = open_line(c)
    job = owner(c, COMMAND, 'two-rules')
    _r, stop = follow(c, job, line, goal='Stop-loss: sell if down 3%')
    _r, take = follow(c, job, line, goal='Take-profit: sell if up 5%')
    judges(c, request=False, commanded=False)
    later = owner(c, 'Tighten the stop-loss to 2%', 'tighten')
    with pytest.raises(ToolError) as refused:
        follow(c, later, line, goal='Stop-loss: sell if down 2%')
    assert refused.value.code == 'reconcile_ambiguous'
    assert stop['id'] in str(refused.value) and take['id'] in str(refused.value)
    assert {row['id'] for row in active(c, line)} == {stop['id'], take['id']}  # nothing changed
    result, tightened = follow(c, later, line, goal='Stop-loss: sell if down 2%', replaces=stop['id'])
    assert tightened['id'] == stop['id'] and result['replaced']['in_place']   # #1753: changed in place
    assert c.preps.get(result['replaced']['preparation_id'])['goal_text'] == stop['goal_text']
    assert {row['id'] for row in active(c, line)} == {take['id'], tightened['id']}
    assert c.preps.get(take['id'])['goal_text'] == take['goal_text']
    result, trailing = follow(c, owner(c, 'Add a trailing stop as well', 'trail'), line,
                              goal='Trailing stop: sell 2% under the high', replaces='none')
    assert 'revised' not in result and 'replaced' not in result
    assert {row['id'] for row in active(c, line)} == {take['id'], tightened['id'], trailing['id']}


def test_migration_follows_a_replacement_chain_to_the_row_that_stands(case):
    """Preflight P2: A replaced by B, B by C: A's pieces stand under C's root, as at runtime."""
    import json
    c = case
    line = open_line(c)

    def legacy(key, accepted_by, state=prep.STATE_SCHEDULED, **extra):
        row = c.preps.create(kind=prep.KIND_PREPARE, goal=f'Goal {key}', due_at=c.clock[0] + 120, timezone='UTC',
                             recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_PROPOSED,
                             line_id=line)
        values = {'accepted_by': accepted_by, 'state': state, 'root_id': None, **extra}
        with c.store.db() as db:
            db.execute(f"UPDATE preparations SET {','.join(k + '=?' for k in values)} WHERE id=?",
                       (*values.values(), row['id']))
        return row['id']

    a = legacy('a', prep.ACCEPTED_OWNER_BUTTON, state=prep.STATE_CANCELLED)
    b = legacy('b', prep.ACCEPTED_OWNER_BUTTON, state=prep.STATE_CANCELLED)
    last = legacy('c', prep.ACCEPTED_OWNER_BUTTON)
    piece = legacy('piece', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(a, 1))
    with c.store.db() as db:
        for old, new in ((a, b), (b, last)):
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (new, 'preparation_lineage', 'replaced', json.dumps({'replaces': old}), c.clock[0]))
        db.execute('DELETE FROM owner_roots')
        db.execute('DELETE FROM config WHERE key=?', (prep.ROOTS_MIGRATION,))
        prep.migrate_roots(db, now=c.clock[0])
    assert c.preps.get(piece)['root_id'] == c.preps.get(last)['root_id']
    assert c.service.row_standing_refusal(c.preps.get(piece)) is None
