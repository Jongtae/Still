"""#1711 (#1704 slice 4): scheduled work is shown and stopped under the owner root it acts for.

Owner observation 2026-12-08: one daily-briefing request showed up as two look-alike rows (the briefing and its
automatic periodic account), and one entrusted line piled up rows with nothing tying them to the command.  A
command stays one command; the work created to carry it out is listed under it, and the owner can stop it there.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, scheduler, payment gate and
information-use view, a FixtureDecisionEngine for the judgments and a fake clock.  No network, no model.
"""
import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.information_use import render_korean, work_information_use
from personal_agent.messages import msg
from test_commanded_standing_1678 import COMMAND, judges
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import open_line, owner
from test_owner_root_delegation_1704 import authorize, binding, follow_up, run_of, still_row


def account_for(c, line_id):
    """The periodic account Still keeps for a line: a row of its own, with no root of its own."""
    brief = next(brief for brief in c.service.lines.lines() if brief['line_id'] == line_id)
    with c.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        account = c.preps.ensure_line_account(brief, created_from=c.owner, db=db)
    assert account['origin'] == prep.ORIGIN_LINE_ACCOUNT and account['root_id'] is None
    return account


def commanded(c, title='Held position'):
    judges(c, request=False, commanded=True)
    line = open_line(c, title)
    row = follow_up(c, owner(c, COMMAND, title), line)
    assert row['root_id']
    return line, row


def status(c):
    data = c.service.preparations_status()
    return data, {row['id']: row for row in data['preparations']}, {root['id']: root for root in data['roots']}


def tool_event_count(c):
    with c.store.db() as db:
        return db.execute('SELECT count(*) FROM tool_events').fetchone()[0]


# --- grouping ---------------------------------------------------------------------------------------------------

def test_a_command_and_its_periodic_account_are_one_group(case):
    c = case
    line, row = commanded(c)
    account = account_for(c, line)
    data, rows, roots = status(c)
    # Both rows are listed under the command's root, so the owner sees one command, not two look-alike items.
    assert rows[row['id']]['root_id'] == row['root_id'] == rows[account['id']]['root_id']
    assert list(roots) == [row['root_id']]
    group = roots[row['root_id']]
    assert set(group['rows']) == {row['id'], account['id']}
    assert group['kind'] == owner_roots.KIND_COMMAND and group['stands'] and group['stoppable']
    assert group['name'] == COMMAND  # the owner's own typed words


def test_a_row_with_no_root_is_still_shown_on_its_own(case):
    c = case
    _, row = commanded(c)
    alone = still_row(c)
    _, rows, roots = status(c)
    assert rows[alone['id']]['root_id'] is None
    assert all(alone['id'] not in group['rows'] for group in roots.values())
    assert row['id'] in roots[row['root_id']]['rows']


def test_two_commands_stay_two_groups(case):
    c = case
    _, first = commanded(c, 'First position')
    _, second = commanded(c, 'Second position')
    assert first['root_id'] != second['root_id']
    _, rows, roots = status(c)
    assert set(roots) == {first['root_id'], second['root_id']}
    assert roots[first['root_id']]['rows'] == [first['id']]


def test_the_row_label_names_the_root(case):
    c = case
    _, row = commanded(c)
    _, _, roots = status(c)
    label = c.service.settings_orchestrator._preparation_label(c.preps.get(row['id']))
    assert roots[row['root_id']]['name'] == COMMAND
    assert msg('owner_roots.display_under', name=COMMAND) in label


SECRET = 'sk-proj-AbCdEf0123456789AbCdEf0123'


def test_a_root_name_is_redacted_everywhere_the_owner_reads_it(case):
    c = case
    judges(c, request=False, commanded=True)
    line = open_line(c, 'Secret line')
    row = follow_up(c, owner(c, f'Sell with key {SECRET} after hours', 'secret'), line)
    _, _, roots = status(c)
    names = [roots[row['root_id']]['name'],
             c.service.settings_orchestrator._preparation_label(c.preps.get(row['id']))]
    audit = work_information_use(c.store, run_of(c, row)['id'], c.service._redact_known_secrets)
    names += [audit['root']['name'], render_korean(audit)]
    for text in names:
        assert SECRET not in text and 'Sell with key' in text


def test_an_accepted_row_root_is_named_by_the_row_title(case):
    c = case
    row = c.preps.create(kind=prep.KIND_PREPARE, goal='Morning briefing goal', due_at=c.clock[0] + 120, timezone='UTC',
                         recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_SCHEDULED,
                         accepted_by=prep.ACCEPTED_OWNER_BUTTON, title='Morning briefing')
    assert row['root_id']
    _, _, roots = status(c)
    assert roots[row['root_id']]['name'] == 'Morning briefing'


# --- the root stop ----------------------------------------------------------------------------------------------

def test_stopping_a_root_revokes_the_next_action_and_keeps_the_records(case):
    c = case
    line, row = commanded(c)
    account = account_for(c, line)
    alone = still_row(c)
    switch(c, True)
    run = run_of(c, row)
    receipt = authorize(c, run, binding(run))
    assert receipt and receipt['root'] == row['root_id']
    events = tool_event_count(c)

    data = c.service.stop_owner_root({'id': row['root_id']})

    with c.store.db() as db:
        root = owner_roots.get(db, row['root_id'])
    assert root['revoked_at'] is not None and root['revoked_reason'] == 'owner-stopped'
    # The next action under the root is refused; the run in flight gets no new authority.
    assert authorize(c, run, binding(run, argument='sell 2')) is None
    assert c.service.row_payment_standing(c.preps.get(row['id'])) != 'payment_autonomy.run_allowed'
    # Rows and Evidence are kept: the rows are cancelled (restorable), nothing is deleted.
    assert c.preps.get(row['id'])['state'] == prep.STATE_CANCELLED
    assert c.preps.get(account['id'])['state'] == prep.STATE_CANCELLED
    assert tool_event_count(c) >= events
    with c.store.db() as db:
        assert db.execute('SELECT 1 FROM tool_events WHERE id=?', (receipt['receipt'],)).fetchone()
    # Work under no root, or under another root, is untouched.
    assert c.preps.get(alone['id'])['state'] in prep.ACTIVE_STATES
    rows = {item['id']: item for item in data['preparations']}
    assert rows[row['id']]['state'] == prep.STATE_CANCELLED


def test_undoing_a_cancelled_row_does_not_bring_a_stopped_root_back(case):
    c = case
    _, row = commanded(c)
    c.service.stop_owner_root({'id': row['root_id']})
    c.service.restore_preparation(row['id'])
    assert c.preps.get(row['id'])['state'] in prep.ACTIVE_STATES
    assert c.service.row_root(c.preps.get(row['id'])) is None


@pytest.mark.parametrize('body', [{}, {'id': ''}, {'id': 'missing'}, None])
def test_a_stop_without_a_command_root_is_refused(case, body):
    with pytest.raises(ValueError):
        case.service.stop_owner_root(body)


def test_a_standing_delegation_is_not_stopped_as_a_command(case):
    c = case
    delegation = c.service.set_standing_delegation({'effects': ['api_request'], 'ends_at': c.clock[0] + 86400})
    root_id = delegation['delegations'][-1]['id']
    with pytest.raises(ValueError):
        c.service.stop_owner_root({'id': root_id})
    with c.store.db() as db:
        assert owner_roots.get(db, root_id)['revoked_at'] is None


def test_a_stopped_root_cannot_be_stopped_twice(case):
    c = case
    _, row = commanded(c)
    c.service.stop_owner_root({'id': row['root_id']})
    with pytest.raises(ValueError):
        c.service.stop_owner_root({'id': row['root_id']})


# --- information use --------------------------------------------------------------------------------------------

def test_information_use_names_the_root_of_a_scheduled_run(case):
    c = case
    _, row = commanded(c)
    run = run_of(c, row)
    audit = work_information_use(c.store, run['id'])
    _, _, roots = status(c)
    assert audit['root']['id'] == row['root_id']
    assert audit['root']['kind'] == owner_roots.KIND_COMMAND
    assert audit['root']['name'] == roots[row['root_id']]['name'] == COMMAND
    assert msg('owner_roots.display_information_use', name=COMMAND) in render_korean(audit)


def test_information_use_says_a_run_has_no_root(case):
    c = case
    run = run_of(c, still_row(c))
    audit = work_information_use(c.store, run['id'])
    assert 'root' in audit and audit['root'] is None
    assert msg('owner_roots.display_information_use_none') in render_korean(audit)


def test_an_owner_typed_work_has_no_root_entry(case):
    c = case
    audit = work_information_use(c.store, c.owner)
    assert 'root' not in audit


# --- slice-1 review: an owner-typed command ends with the last row that carried it ------------------------------

def derived(c, row):
    """Work derived from a commanded row: a line piece under the same root, set up by the row's run."""
    return c.preps.create(kind=prep.KIND_PREPARE, goal='Next piece', due_at=c.clock[0] + 600, timezone='UTC',
                          recurrence=None, channel='web', created_from=c.store.enqueue('Next piece run', 'derived-' + row['id']),
                          state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_LINE_PIECE_OWNER, origin=prep.ORIGIN_LINE_PIECE,
                          piece_of=row['id'], line_id=row['line_id'], root_id=row['root_id'])


def replacement(c, row):
    """The owner's change of a commanded row, made in a later typed Work: it keeps the command's root."""
    return c.preps.create(kind=prep.KIND_PREPARE, goal='Changed watch', due_at=c.clock[0] + 900, timezone='UTC',
                          recurrence=None, channel='web', created_from=c.store.enqueue('Change it', 'change-' + row['id']),
                          state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_REQUEST,
                          line_id=row['line_id'], root_id=row['root_id'])


def test_cancelling_the_commanded_row_ends_the_command_for_derived_work(case):
    c = case
    _, row = commanded(c)
    piece = derived(c, row)
    assert c.service.row_root(piece)
    c.service.cancel_preparation(row['id'])
    assert c.service.row_root(c.preps.get(piece['id'])) is None
    # The owner's undo brings the command back for the derived work.
    c.service.restore_preparation(row['id'])
    assert c.service.row_root(c.preps.get(piece['id']))


def test_cancelling_derived_work_leaves_the_command_standing(case):
    c = case
    _, row = commanded(c)
    piece = derived(c, row)
    c.service.cancel_preparation(piece['id'])
    assert c.service.row_root(c.preps.get(row['id']))


def test_a_command_with_another_live_row_still_stands(case):
    c = case
    line, row = commanded(c)
    work = c.store.job(row['created_from'])
    second = follow_up(c, work, line, offer='Check the order book', goal='Read the order book')
    assert second['root_id'] == row['root_id']
    c.service.cancel_preparation(row['id'])
    assert c.service.row_root(c.preps.get(second['id']))
    c.service.cancel_preparation(second['id'])
    assert c.service.row_root(c.preps.get(second['id'])) is None


def test_deleting_the_scheduled_commanded_row_ends_the_command(case):
    c = case
    _, row = commanded(c)
    piece = derived(c, row)
    c.preps.delete(row['id'])
    assert c.service.row_root(c.preps.get(piece['id'])) is None


def test_a_replacement_from_a_later_work_still_carries_the_command(case):
    c = case
    line, row = commanded(c)
    second = follow_up(c, c.store.job(row['created_from']), line, offer='Check the order book', goal='Read the order book')
    changed = replacement(c, row)
    c.preps.cancel(row['id'], successor=changed['id'])
    c.service.cancel_preparation(second['id'])
    # The owner's changed row still carries the command, so it keeps standing.
    assert c.service.row_root(c.preps.get(changed['id']))
    piece = derived(c, changed)
    c.service.cancel_preparation(changed['id'])
    assert c.service.row_root(c.preps.get(piece['id'])) is None


def test_stopping_one_command_leaves_a_shared_line_row_to_the_other(case):
    c = case
    line, first = commanded(c, 'Shared line')
    account = account_for(c, line)
    second = follow_up(c, owner(c, COMMAND, 'second command'), line, offer='Second watch', goal='Second watch goal')
    assert second['root_id'] and second['root_id'] != first['root_id']
    _, rows, roots = status(c)
    # The line's account serves both commands, so it is listed on its own, not under either.
    assert rows[account['id']]['root_id'] is None
    assert all(account['id'] not in group['rows'] for group in roots.values())
    c.service.stop_owner_root({'id': first['root_id']})
    assert c.preps.get(first['id'])['state'] == prep.STATE_CANCELLED
    assert c.preps.get(account['id'])['state'] in prep.ACTIVE_STATES
    assert c.preps.get(second['id'])['state'] in prep.ACTIVE_STATES
    # With one command left on the line, the account is listed under it again.
    _, rows, _ = status(c)
    assert rows[account['id']]['root_id'] == second['root_id']


def test_information_use_of_a_listed_rootless_run_does_not_claim_a_root(case):
    c = case
    line, _ = commanded(c)
    account = account_for(c, line)
    _, rows, _ = status(c)
    assert rows[account['id']]['root_id']  # listed under the command
    audit = work_information_use(c.store, run_of(c, account)['id'])
    assert audit['root'] is None  # but it does not act under it


def test_cancelling_the_commanded_row_refuses_work_the_ai_added_for_the_line(case):
    """#1568 rows (``owner-work``) take the line's command root; they are derived work, not the command."""
    c = case
    _, row = commanded(c)
    added = c.preps.create(kind=prep.KIND_PREPARE, goal='Added check', due_at=c.clock[0] + 300, timezone='UTC',
                           recurrence=None, channel='web', created_from=c.store.enqueue('Add a check', 'added-' + row['id']),
                           state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK,
                           line_id=row['line_id'], root_id=row['root_id'])
    piece = derived(c, row)
    switch(c, True)
    assert c.service.row_payment_standing(c.preps.get(added['id'])) == 'payment_autonomy.run_allowed'
    c.service.cancel_preparation(row['id'])
    for other in (added, piece):
        assert c.service.row_payment_standing(c.preps.get(other['id'])) != 'payment_autonomy.run_allowed'
        run = run_of(c, c.preps.get(other['id']))
        assert authorize(c, run, binding(run, argument='sell ' + other['id'])) is None


def test_information_use_names_the_delegation_a_rootless_run_paid_under(case):
    """Codex review: the record names the authority the run's receipts used, not only the schedule's link."""
    c = case
    switch(c, True)
    delegation = c.service.set_standing_delegation({'effects': ['api_request'], 'ends_at': c.clock[0] + 86400,
                                                    'note': 'Weekly groceries'})['delegations'][-1]['id']
    run = run_of(c, still_row(c))
    assert authorize(c, run, binding(run))['root'] == delegation
    audit = work_information_use(c.store, run['id'])
    assert audit['root'] is None  # the schedule has no root of its own
    assert [root['id'] for root in audit['acted_under']] == [delegation]
    assert audit['acted_under'][0]['name'] == 'Weekly groceries'
    assert msg('owner_roots.display_information_use_acted', name='Weekly groceries') in render_korean(audit)


def test_information_use_of_a_run_that_did_not_pay_names_no_acting_root(case):
    c = case
    _, row = commanded(c)
    audit = work_information_use(c.store, run_of(c, row)['id'])
    assert audit['root']['id'] == row['root_id'] and 'acted_under' not in audit


def test_stopping_a_command_stops_its_running_work_even_with_a_standing_delegation(case):
    """Codex review: a running Work of a stopped command does not go on paying under a covering delegation."""
    c = case
    _, row = commanded(c)
    switch(c, True)
    c.service.set_standing_delegation({'effects': ['api_request'], 'ends_at': c.clock[0] + 86400})
    run = run_of(c, row)
    assert authorize(c, run, binding(run))
    c.service.stop_owner_root({'id': row['root_id']})
    assert c.service.work_stopped(run['id'])
    assert authorize(c, run, binding(run, argument='sell 2')) is None


def test_undoing_through_the_self_change_path_brings_the_command_back(case):
    """Codex review: a row whose run had narrowed it is restored by undoing that change; the command returns too."""
    import json
    c = case
    _, row = commanded(c)
    piece = derived(c, row)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET max_runs=2, self_change=? WHERE id=?',
                   (json.dumps({'operations': ['edit'], 'before': {'max_runs': 5}, 'after': {'max_runs': 2}}), row['id']))
    c.service.cancel_preparation(row['id'])
    cancelled = c.preps.get(row['id'])
    assert any(prep.Preparations.self_undoable(cancelled, op) for op in prep.SELF_CHANGE_OPERATIONS)
    assert c.service.row_root(c.preps.get(piece['id'])) is None
    c.service.restore_preparation(row['id'])
    restored = c.preps.get(row['id'])
    assert restored['state'] in prep.ACTIVE_STATES and restored['self_change_undone']
    assert c.service.row_root(c.preps.get(piece['id']))


def test_an_unreadable_credential_key_masks_only_the_root_name(case):
    """CI: the redaction raises when the stored key cannot be read; the list still loads, as for a check view."""
    from personal_agent.api_credentials import CredentialError

    c = case
    _, row = commanded(c)
    alone = still_row(c)

    def unreadable(text):
        raise CredentialError()

    c.service._redact_known_secrets = unreadable
    data, rows, roots = status(c)
    assert roots[row['root_id']]['name'] == '[redacted]'
    assert rows[alone['id']]['goal'] == alone['goal_text']
