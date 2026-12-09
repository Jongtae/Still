"""#1704 (C17 as amended by #1703): payment authority comes from one owner root; derived work acts under it.

The regression is the 2026-12-08 failure: an owner-typed Work commanded orders, the same Work set up a recurring
follow-up row for the line that the request judgment left as the AI's own (``owner-work``), and the line had no
current owner-accepted row.  Its runs were told ``run_not_entrusted`` and a stop-loss sell was never sent.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, scheduler, payment gate and
migration, a FixtureDecisionEngine for the two judgments and a fake clock.  No network, no model.
"""
import json

import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.browser_session import step_binding
from test_commanded_standing_1678 import COMMAND, judges
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner, schedule


def follow_up(c, job, line, **overrides):
    """The follow-up a trading Work sets up for its line: every 5 minutes, outliving today."""
    day_end = c.preps.owner_day_end(c.clock[0])
    return schedule(c, job, line, **{'offer': 'Watch the position every 5 minutes',
                                     'goal': 'Check the held position; sell on the stop-loss rule',
                                     'every_minutes': '5', 'until': at(day_end + 6 * 3600), **overrides})


def run_of(c, row):
    c.clock[0] = max(c.clock[0], row['due_at'])
    assert c.preps.start(c.preps.get(row['id']), channel='web', chat_id=None, now=c.clock[0])
    job = c.store.job(current(c, row)['last_run_job_id'])
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    return c.store.job(job['id'])


def binding(job, action='api_request', target='orders', argument='sell 1'):
    return step_binding(job['id'], action, '', target, argument=argument)


def authorize(c, job, bound, **kwargs):
    return c.service._authorize_payment_autonomy(job, bound, 'sell the held position', dispatch=True,
                                                 status_notice=False, **kwargs)


def still_row(c, origin=prep.ORIGIN_DREAM, accepted_by=prep.ACCEPTED_DREAM):
    return c.preps.create(kind=prep.KIND_PREPARE, goal='Look over the day', due_at=c.clock[0] + 120, timezone='UTC',
                          recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_SCHEDULED,
                          accepted_by=accepted_by, origin=origin)


def delegate(c, **scope):
    body = {'effects': ['api_request'], 'ends_at': c.clock[0] + 86400, **scope}
    return c.service.set_standing_delegation(body)['delegations'][-1]['id']


# --- the regression ---------------------------------------------------------------------------------------------

def test_a_follow_up_the_ai_set_up_for_a_commanded_line_sends_the_stop_loss(case):
    c = case
    judges(c, request=False, commanded=True)  # not asked for as a schedule; the owner's words commanded the orders
    line = open_line(c, 'Held position')
    job = owner(c, COMMAND, 'trade')
    row = follow_up(c, job, line)
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST and row['root_id']
    root = c.service.row_root(row)
    assert root['kind'] == owner_roots.KIND_COMMAND and root['source_work'] == job['id']
    # C17 (#1703): a command asking for a watch or stop condition stands as long as that work stands.
    assert row['standing_end'] is None and root['ends_at'] is None
    switch(c, True)
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_allowed'
    run = run_of(c, row)
    receipt = authorize(c, run, binding(run))
    assert receipt and receipt['root'] == root['id'] and receipt['root_kind'] == owner_roots.KIND_COMMAND
    with c.store.db() as db:
        stored = db.execute("SELECT detail FROM tool_events WHERE id=?", (receipt['receipt'],)).fetchone()
    assert json.loads(stored['detail'])['evidence']['root'] == root['id']  # the receipt names the root


def test_the_stop_loss_still_sells_the_next_day_and_a_stopped_line_refuses_its_runs(case):
    c = case
    judges(c, request=False, commanded=True)
    line = open_line(c)
    row = follow_up(c, owner(c, COMMAND, 'day'), line)
    switch(c, True)
    c.clock[0] = c.preps.owner_day_end(c.clock[0]) + 3600
    assert c.service.row_standing_refusal(row) is None
    run = run_of(c, row)
    assert authorize(c, run, binding(run))
    # The owner stops the line: the run itself is refused from then on (``run_refusal``), so nothing more is sent.
    c.service.lines.write(line, c.owner, None, 'stopped', lambda brief: {**brief, 'state': 'stopped'})
    with c.store.db() as db:
        assert prep.Preparations.run_refusal(db, run['id'], c.clock[0]) == prep.LINE_STOPPED


def test_payment_autonomy_off_still_means_per_action_approval(case):
    c = case
    judges(c, request=False, commanded=True)
    row = follow_up(c, owner(c, COMMAND, 'off'), open_line(c))
    run = run_of(c, row)
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_approval'
    assert authorize(c, run, binding(run)) is None


# --- negative matrix -------------------------------------------------------------------------------------------

def test_no_covering_root_is_refused_with_the_reason(case):
    c = case
    judges(c, request=False, commanded=False)
    row = follow_up(c, owner(c, 'How is the position doing?', 'question'), open_line(c))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK and row['root_id'] is None
    switch(c, True)
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_not_entrusted'
    run = run_of(c, row)
    assert authorize(c, run, binding(run)) is None
    ticket = {'revision': c.service.payment_autonomy_settings()['revision'], 'digest': 'x'}
    with pytest.raises(ToolError):
        authorize(c, run, binding(run), ticket=ticket)


def test_an_effect_kind_outside_the_delegation_is_refused_at_the_gate(case):
    c = case
    delegate(c, effects=['code_run'])
    switch(c, True)
    run = run_of(c, still_row(c))
    assert authorize(c, run, binding(run)) is None  # api_request is not delegated


@pytest.mark.parametrize('scope,kwargs,code', [
    ({'effects': ['api_request']}, {'kind': 'code_run'}, 'effect_outside_root'),
    ({'capabilities': ['broker-a']}, {}, 'capability_outside_root'),
    ({'capabilities': ['broker-a']}, {'capability': 'broker-b'}, 'capability_outside_root'),
    ({'amount_limit': 100}, {}, 'amount_outside_root'),
    ({'amount_limit': 100}, {'amount': 150}, 'amount_outside_root'),
    ({'ends_at': 10}, {}, 'root_ended'),
    ({'revoked_at': 5}, {}, 'root_ended'),
    ({'capabilities': ['broker-a'], 'amount_limit': 100}, {'capability': 'broker-a', 'amount': 90}, None),
])
def test_the_scope_check_fails_closed(scope, kwargs, code):
    root = {'effects': None, 'capabilities': None, 'amount_limit': None, 'ends_at': None, 'revoked_at': None, **scope}
    kwargs = {'kind': 'api_request', **kwargs}
    assert owner_roots.refusal(root, 20, kwargs.pop('kind'), **kwargs) == code


def test_a_delegation_can_be_scoped_to_an_account_or_amount(case):
    c = case
    delegate(c, capabilities=['broker-a'], amount_limit=100)
    delegation, = c.service.standing_delegations()['delegations']
    assert delegation['capabilities'] == ['broker-a']
    assert delegation['amount_limit'] == 100


def test_an_action_inside_the_delegation_is_allowed_and_ends_with_it(case):
    c = case
    root = delegate(c, ends_at=c.clock[0] + 3600)
    switch(c, True)
    run = run_of(c, still_row(c))
    bound = binding(run)
    receipt = authorize(c, run, bound)
    assert receipt['root'] == root and receipt['root_kind'] == owner_roots.KIND_STANDING
    # The action key is an HMAC under the installation secret, never the guessable plain digest of the action.
    from personal_agent.browser_session import binding_digest
    import hashlib, hmac
    plain = binding_digest({**bound, 'work_id': ''})
    secret = c.store.secret('browser_step_secret').encode()
    assert receipt['root_action'] == hmac.new(secret, plain.encode(), hashlib.sha256).hexdigest() != plain
    c.clock[0] += 3600
    assert authorize(c, run, binding(run, argument='sell 2')) is None


@pytest.mark.parametrize('origin,accepted_by', [
    (prep.ORIGIN_DREAM, prep.ACCEPTED_DREAM), (prep.ORIGIN_DAY_PLAN, prep.ACCEPTED_DAY_PLAN),
    (prep.ORIGIN_LINE_ACCOUNT, prep.ACCEPTED_OWNER_WORK)])
def test_still_initiated_runs_pay_only_under_a_covering_standing_delegation(case, origin, accepted_by):
    c = case
    switch(c, True)
    if origin == prep.ORIGIN_LINE_ACCOUNT:
        line = open_line(c)
        row = c.preps.create(kind=prep.KIND_PREPARE, goal=prep.LINE_ACCOUNT_GOAL, due_at=c.clock[0] + 120,
                             timezone='UTC', recurrence=None, channel='web', created_from=c.owner,
                             state=prep.STATE_SCHEDULED, accepted_by=accepted_by, origin=origin, line_id=line)
    else:
        row = still_row(c, origin, accepted_by)
    assert row['root_id'] is None and c.service.row_standing_refusal(row) == 'payment_autonomy.changed'
    run = run_of(c, row)
    assert authorize(c, run, binding(run)) is None  # no delegation: never pays
    root = delegate(c)
    assert authorize(c, run, binding(run))['root'] == root
    switch(c, False)
    assert authorize(c, run, binding(run, argument='sell 2')) is None


def test_a_revoked_delegation_takes_effect_on_the_next_action(case):
    c = case
    root = delegate(c)
    switch(c, True)
    run = run_of(c, still_row(c))
    ticket = c.service._authorize_payment_autonomy(run, binding(run), 'sell', status_notice=False)
    assert ticket['root'] == root
    c.service.set_standing_delegation({'revoke': root})
    assert c.service.standing_delegations() == {'delegations': []}
    with pytest.raises(ToolError):
        authorize(c, run, binding(run), ticket=ticket)


@pytest.mark.parametrize('stop', ['cancel', 'delete'])
def test_cancelling_or_deleting_the_accepted_row_revokes_its_root_for_derived_work(case, stop):
    from test_correction_keeps_standing_1234 import accepted_row, judged
    c = case
    judged(c)
    line = open_line(c)
    parent = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST, line=line)
    child = schedule(c, owner(c, 'Make the trading work react faster', 'faster'), line,
                     goal='Watch the line every five minutes', every_minutes='5', until=at(c.clock[0] + 7200))
    assert child['accepted_by'] == prep.ACCEPTED_OWNER_WORK and child['root_id'] == parent['root_id']
    assert c.service.row_standing_refusal(child) is None
    if stop == 'cancel':
        c.service.cancel_preparation(parent['id'])
    else:
        c.preps.delete(parent['id'])
    assert c.service.row_standing_refusal(c.preps.get(child['id'])) == 'payment_autonomy.standing_required'


def test_deleting_a_finished_rows_record_leaves_its_derived_work_under_the_root(case):
    from test_correction_keeps_standing_1234 import accepted_row, judged
    c = case
    judged(c)
    line = open_line(c)
    parent = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST, line=line)
    child = schedule(c, owner(c, 'Make the trading work react faster', 'faster'), line,
                     goal='Watch the line every five minutes', every_minutes='5', until=at(c.clock[0] + 7200))
    with c.store.db() as db:
        db.execute('UPDATE preparations SET state=? WHERE id=?', (prep.STATE_DELIVERED, parent['id']))
    c.preps.delete(parent['id'])
    assert c.service.row_standing_refusal(c.preps.get(child['id'])) is None


def test_the_owners_undo_of_a_cancellation_brings_back_the_root_and_never_extends_it(case):
    from test_correction_keeps_standing_1234 import accepted_row, judged
    c = case
    judged(c)
    row = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST)
    c.service.cancel_preparation(row["id"])
    assert c.service.row_standing_refusal(c.preps.get(row['id'])) == 'payment_autonomy.standing_required'
    c.service.restore_preparation(row['id'], cancelled_at=c.preps.get(row['id'])['updated_at'])
    restored = c.preps.get(row['id'])
    assert restored['state'] == prep.STATE_SCHEDULED and restored['root_id'] == row['root_id']
    assert c.service.row_standing_refusal(restored) is None
    with c.store.db() as db:
        before = owner_roots.get(db, row['root_id'])['ends_at']
        # A root the owner's deletion or a different revocation ended is not brought back by an undo.
        owner_roots.revoke_sourced(db, c.clock[0], row['id'], 'row-deleted')
        owner_roots.restore_sourced(db, row['id'], row['root_id'], ('row-cancelled',))
        root = owner_roots.get(db, row['root_id'])
    assert root['ends_at'] == before and not owner_roots.stands(root, c.clock[0])


def earlier_version(c, row):
    """#1753: a revision keeps ``row``'s id; the version it replaced is the row its newest lineage names."""
    with c.store.db() as db:
        found = db.execute("SELECT json_extract(detail,'$.replaces') AS earlier FROM tool_events "
                           "WHERE tool='preparation_lineage' AND status='replaced' AND job_id=? ORDER BY id DESC LIMIT 1",
                           (row['id'],)).fetchone()
    return c.preps.get(found['earlier']) if found else None


def test_a_replacement_takes_over_the_root_instead_of_revoking_it(case):
    from test_correction_keeps_standing_1234 import ORIGINAL, accepted_row, judged
    c = case
    judged(c)
    old = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON)
    new = schedule(c, owner(c, 'Report it at noon too', 'noon'), 'none', goal=ORIGINAL + ' Also at noon.',
                   replaces=old['id'])
    # #1753: the replacement continues the accepted row's id; the earlier version is cancelled under a new one.
    assert new['id'] == old['id'] and new['goal_text'] != old['goal_text']
    previous = earlier_version(c, new)
    assert previous['state'] == prep.STATE_CANCELLED and previous['goal_text'] == old['goal_text']
    assert new['root_id'] == old['root_id'] and c.service.row_standing_refusal(new) is None
    with c.store.db() as db:
        assert owner_roots.get(db, new['root_id'])['source_row'] == new['id']
        assert owner_roots.get(db, new['root_id'])['revoked_at'] is None


def test_two_rows_under_one_root_do_not_place_the_same_effect_twice(case):
    c = case
    judges(c, request=False, commanded=True)
    job = owner(c, COMMAND, 'two')
    line = open_line(c)
    first = follow_up(c, job, line)
    second = follow_up(c, job, line, goal='Also check the position; sell on the stop-loss rule')
    assert first['root_id'] == second['root_id']
    switch(c, True)
    one, two = run_of(c, first), run_of(c, second)
    assert authorize(c, one, binding(one))
    with pytest.raises(ToolError) as refused:
        authorize(c, two, binding(two))
    assert refused.value.code == 'payment_replayed'
    assert authorize(c, two, binding(two, argument='sell 2'))  # a different action is not a duplicate
    # A form submit carries its submitted values in its state: another amount through the same form is
    # another action, and the same values again are the duplicate.
    form = lambda job, values: step_binding(job['id'], 'browser_submit', 'order page', 'order form', '', values)
    assert authorize(c, one, form(one, 'quantity=1'))
    assert authorize(c, two, form(two, 'quantity=3'))
    with pytest.raises(ToolError):
        authorize(c, two, form(two, 'quantity=1'))


def test_a_root_comes_only_from_owner_acts_never_from_tool_arguments_or_relayed_words(case):
    c = case
    asked = judges(c, request=False, commanded=True)
    standing = delegate(c)
    # A tool argument naming a root (as outside text could make the AI write) is not read.
    row = follow_up(c, owner(c, COMMAND, 'arg'), open_line(c), root_id=standing, root=standing)
    assert row['root_id'] != standing
    # The command judgment reads the owner's own words, never outside text.
    assert [facts['owner_message'] for purpose, facts in asked if purpose == 'commanded-action-run'] == [COMMAND]
    # A Work whose words are not the owner's own is never judged as a command and gets no root.
    relayed = c.store.enqueue(COMMAND, 'relayed', owner_typed=True, owner_words=False)
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (relayed,))
    relayed_row = follow_up(c, c.store.job(relayed), 'none')
    assert relayed_row['root_id'] is None


def test_a_scheduled_run_of_stills_own_work_is_refused_before_any_root_and_cannot_pay(case):
    c = case
    judges(c, request=False, commanded=True)
    switch(c, True)
    row = still_row(c)
    run = run_of(c, row)
    # A scheduled run's own schedule call creates no command root (it is refused, or a piece of a rootless parent).
    with pytest.raises(ToolError):
        c.service.preparation_scheduler(run, '')({'kind': 'prepare', 'offer': 'x', 'goal': 'Sell now',
                                                 'due': at(c.clock[0] + 600), 'line': 'none'})
    with c.store.db() as db:
        assert db.execute('SELECT count(*) FROM owner_roots').fetchone()[0] == 0
    assert authorize(c, run, binding(run)) is None


def test_standing_delegation_needs_scope_and_an_end(case):
    c = case
    for body in ({'effects': ['api_request']}, {'effects': [], 'ends_at': c.clock[0] + 60},
                 {'effects': ['send_money'], 'ends_at': c.clock[0] + 60},
                 {'effects': ['api_request'], 'ends_at': c.clock[0] - 1},
                 {'effects': ['api_request'], 'ends_at': c.clock[0] + 60, 'amount_limit': True}):
        with pytest.raises(ValueError):
            c.service.set_standing_delegation(body)
    assert c.service.standing_delegations() == {'delegations': []}


# --- migration -------------------------------------------------------------------------------------------------

def _old_rule(rows, row, now):
    """The #1262/#1568 rule this change replaces, kept here only to show that migration grants nothing."""
    standing = (*prep.OWNER_ACCEPTED, prep.ACCEPTED_LINE_PIECE_OWNER, prep.ACCEPTED_LINE_INHERIT)
    if row['origin'] in prep.STILL_SET_ORIGINS or row['accepted_by'] not in standing:
        return False
    if row['standing_end'] is not None and now >= row['standing_end']:
        return False
    if row['accepted_by'] == prep.ACCEPTED_LINE_INHERIT:
        parent = rows.get(row['accepted_from'])
        return bool(parent and parent['state'] in prep.ACTIVE_STATES
                    and parent['accepted_by'] != prep.ACCEPTED_LINE_INHERIT and _old_rule(rows, parent, now))
    return True


def test_migration_assigns_roots_from_provenance_and_grants_nothing(case):
    c = case
    line = open_line(c)

    def legacy(key, accepted_by, state=prep.STATE_SCHEDULED, origin=None, **extra):
        row = c.preps.create(kind=prep.KIND_PREPARE, goal=f'Goal {key}', due_at=c.clock[0] + 120, timezone='UTC',
                             recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_PROPOSED,
                             origin=origin, line_id=line if origin != prep.ORIGIN_DREAM else None)
        values = {'accepted_by': accepted_by, 'state': state, 'root_id': None, **extra}
        with c.store.db() as db:
            db.execute(f"UPDATE preparations SET {','.join(k + '=?' for k in values)} WHERE id=?",
                       (*values.values(), row['id']))
        return row['id']

    top = legacy('top', prep.ACCEPTED_OWNER_BUTTON)
    done_top = legacy('done', prep.ACCEPTED_OWNER_REQUEST, state=prep.STATE_DELIVERED)
    gone_top = legacy('gone', prep.ACCEPTED_OWNER_REQUEST, state=prep.STATE_CANCELLED)
    ids = {
        'top': top,
        'piece': legacy('piece', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(top, 1)),
        'piece_of_done': legacy('pd', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(done_top, 1)),
        'piece_of_gone': legacy('pg', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(gone_top, 1)),
        'inherit': legacy('inh', prep.ACCEPTED_LINE_INHERIT, accepted_from=top),
        'inherit_gone': legacy('ig', prep.ACCEPTED_LINE_INHERIT, accepted_from=gone_top),
        'ended': legacy('end', prep.ACCEPTED_OWNER_ANSWER, standing_end=c.clock[0] - 1),
        'work': legacy('work', prep.ACCEPTED_OWNER_WORK),
        'self_piece': legacy('sp', prep.ACCEPTED_LINE_PIECE, piece_of=prep.request_key(top, 2)),
        'dream': legacy('dream', prep.ACCEPTED_OWNER_BUTTON, origin=prep.ORIGIN_DREAM),
    }
    # Codex review: inherited from an owner line piece (an old standing parent other than line-inherit).
    ids['inherit_piece'] = legacy('ip', prep.ACCEPTED_LINE_INHERIT, accepted_from=ids['piece'])
    # Codex review: a finished ancestor the owner deleted (its lineage kept) does not cut a piece off.
    deleted_top = legacy('dt', prep.ACCEPTED_OWNER_REQUEST, state=prep.STATE_DELIVERED)
    ids['piece_of_deleted_top'] = legacy('pdt', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(deleted_top, 1))
    middle = legacy('mid', prep.ACCEPTED_LINE_PIECE_OWNER, state=prep.STATE_DELIVERED, piece_of=prep.request_key(top, 3))
    ids['piece_of_deleted_middle'] = legacy('pdm', prep.ACCEPTED_LINE_PIECE_OWNER, piece_of=prep.request_key(middle, 1))
    c.preps.delete(deleted_top)
    c.preps.delete(middle)
    with c.store.db() as db:
        db.execute('DELETE FROM owner_roots')
        db.execute('DELETE FROM config WHERE key=?', (prep.ROOTS_MIGRATION,))
        before_rows = {row['id']: dict(row) for row in db.execute('SELECT * FROM preparations')}
        before = {key: _old_rule(before_rows, before_rows[pid], c.clock[0]) for key, pid in ids.items()}
        prep.migrate_roots(db, now=c.clock[0])
        prep.migrate_roots(db, now=c.clock[0])  # once per store
        assert db.execute('SELECT count(*) FROM owner_roots WHERE kind=?', (owner_roots.KIND_STANDING,)).fetchone()[0] == 0
    after = {key: c.service.row_standing_refusal(c.preps.get(pid)) is None for key, pid in ids.items()}
    assert all(before[key] for key in after if after[key]), (before, after)  # nothing gains authority
    assert after == {'top': True, 'piece': True, 'piece_of_done': True, 'piece_of_gone': False, 'inherit': True,
                     'inherit_gone': False, 'ended': False, 'work': False, 'self_piece': False, 'dream': False,
                     'inherit_piece': True, 'piece_of_deleted_top': True, 'piece_of_deleted_middle': True}
    rows = {key: c.preps.get(pid) for key, pid in ids.items()}
    assert (rows['piece']['root_id'] == rows['inherit']['root_id'] == rows['inherit_piece']['root_id']
            == rows['piece_of_deleted_middle']['root_id'] == rows['top']['root_id'])
    # Codex review: a row the owner cancelled before the upgrade gets its root revoked, and the owner's undo
    # of that cancellation brings it back.
    assert c.service.row_standing_refusal(c.preps.get(gone_top)) == 'payment_autonomy.standing_required'
    c.service.restore_preparation(gone_top)
    assert c.preps.get(gone_top)['state'] == prep.STATE_SCHEDULED
    assert c.service.row_standing_refusal(c.preps.get(gone_top)) is None


def test_accepting_a_still_offer_is_an_owner_root_but_stills_own_scheduling_is_not(case):
    """C17 (#1703): accepting a Still offer through a bound button is an owner root covering that offer."""
    c = case
    offer = c.preps.create(kind=prep.KIND_PREPARE, goal='Rebalance when the rule says so', due_at=c.clock[0] + 120,
                           timezone='UTC', recurrence=None, channel='web', created_from=c.owner,
                           state=prep.STATE_PROPOSED, origin=prep.ORIGIN_DREAM)
    assert offer['root_id'] is None
    accepted = c.preps.accept(offer['id'], prep.ACCEPTED_OWNER_BUTTON)
    assert accepted['root_id'] and c.service.row_standing_refusal(accepted) is None
    # The look back scheduling on its own, the daily plan and a line account stay rootless.
    assert still_row(c)['root_id'] is None
    account = c.preps.create(kind=prep.KIND_PREPARE, goal=prep.LINE_ACCOUNT_GOAL, due_at=c.clock[0] + 120,
                             timezone='UTC', recurrence=None, channel='web', created_from=c.owner,
                             state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_REQUEST,
                             origin=prep.ORIGIN_LINE_ACCOUNT, line_id=open_line(c))
    assert account['root_id'] is None and c.service.row_standing_refusal(account) == 'payment_autonomy.changed'
