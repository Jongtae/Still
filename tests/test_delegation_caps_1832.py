"""#1832 (STEWARD-MANDATE-01, D3 A+B): standing delegations enforce loss caps and per-order size.

(A) A standing delegation bound to a line carries a day and a cumulative loss cap measured from the line's ledger
(#1831).  When a cap is reached, or the loss cannot be measured, every new state-changing action under that
delegation is refused, on the AI-run path and on the condition-check path; the owner is told once and asked about
unwinding, and nothing is unwound automatically.  (B) An owner-reviewed order map in the connection settings
computes one order's amount as price x quantity from the sent body; above the delegation's amount limit the order
is refused, and without a map (or off the map) the #1709 rule stands.  Only the owner sets or raises a cap.

Evidence class: model-free unit tests (local deterministic) with the real QuickStore, ``AgentService``, payment
gate, condition-check runner and ledger, a fake clock and a fake sandbox transport.  No network, no model.
"""
import json

import pytest

from personal_agent import line_ledger as ll
from personal_agent import owner_roots

from personal_agent.agent_runtime import ToolError
from personal_agent.api_requests import content_digest, order_amount, save_slot, slots

from personal_agent.draft_formats import CodeSetDraft, FormatError, validate
from personal_agent.messages import msg
from personal_agent.settings_orchestrator import SettingsError
from test_condition_check_orders_1194 import POST, Transport, receipts, run_due, setup_check, switch
from test_condition_checks_972 import HOST, SECRET, case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import open_line, owner
from test_owner_root_delegation_1704 import authorize, binding, run_of, still_row

READ = {'host': HOST, 'path': '/balance', 'params': {}, 'values': {'total_value': '$.total', 'net_external_flow': '$.capital_transfers'}}
ORDER_MAP = {'method': 'POST', 'host': HOST, 'path': '/orders', 'price': '$.order.price', 'quantity': '$.order.qty'}


def observe(c, line, total, source='fixture'):
    """One balance the destination reported to Still's own read (the only writer of a ledger figure)."""
    answer = {'total': total, 'capital_transfers': 0}
    ll.LineLedger(c.store, lambda: c.clock[0]).record(line, source, READ, answer,
                                                       {'content_digest': content_digest(answer)})
    c.clock[0] += 1


def delegate(c, line=None, **scope):
    body = {'effects': ['api_request', 'code_run'], 'ends_at': c.clock[0] + 30 * 86400, **scope}
    if line is not None:
        body['line_id'] = line
    return c.service.set_standing_delegation(body)['delegations'][-1]['id']


def gate(c, run, argument='buy 1', **kwargs):
    return authorize(c, run, binding(run, argument=argument), **kwargs)


def trips(c):
    with c.store.db() as db:
        return [dict(row) for row in db.execute('SELECT * FROM owner_root_cap_trips ORDER BY created_at')]


def cap_messages(c):
    with c.store.db() as db:
        return [row['content'] for row in db.execute("SELECT content FROM messages WHERE job_id LIKE 'cap:%' ORDER BY id")]


def capped_run(c, *, day=None, cumulative=None, totals=(1000,)):
    line = open_line(c, 'Account')
    for total in totals:
        observe(c, line, total)
    root = delegate(c, line, day_loss_limit=day, cumulative_loss_limit=cumulative)
    switch(c, True)
    return line, root, run_of(c, still_row(c, line=line))


# --- (A) loss caps on the AI-run path ---------------------------------------------------------------------------

def test_under_the_cap_an_action_is_allowed_under_the_delegation(case):
    c = case
    _line, root, run = capped_run(c, day=100, totals=(1000, 950))
    receipt = gate(c, run)
    assert receipt and receipt['root'] == root
    assert trips(c) == [] and cap_messages(c) == []


@pytest.mark.parametrize('cap,code', [('day', owner_roots.LOSS_CAP_DAY), ('cumulative', owner_roots.LOSS_CAP_CUMULATIVE)])
def test_a_reached_cap_refuses_and_says_why(case, cap, code):
    c = case
    _line, _root, run = capped_run(c, **{cap: 100}, totals=(1000, 900))  # a loss of exactly the cap reaches it
    assert gate(c, run) is None
    ticket = {'revision': c.service.payment_autonomy_settings()['revision'], 'digest': 'x'}
    with pytest.raises(ToolError) as refused:
        gate(c, run, ticket=ticket)
    assert str(refused.value) == msg('owner_roots.refusal_' + code)
    assert [trip['cap'] for trip in trips(c)] == [code]


@pytest.mark.parametrize('cap', ['day_loss_limit', 'day_loss_pct'])
def test_unmapped_loss_cap_explains_setup_before_and_after_confirmation(case, cap):
    line = open_line(case, 'Account')
    scope = {'line_id': line, cap: 2, 'effects': ['code_run'], 'ends_at': case.clock[0] + 86400}
    local = case.service.set_standing_delegation(scope, settings_view=True, preview=True)
    assert msg('owner_roots.ledger_no_map', 'en') in local['loss_setup']['en']
    assert case.service.standing_delegations()['delegations'] == []

    settings = case.service.settings_orchestrator
    draft = settings.propose('local-owner', 'web', 'standing_delegations', 'add', json.dumps(scope))
    warning = msg('owner_roots.ledger_no_map')
    guidance = msg('owner_roots.ledger_review_map')
    assert warning in draft['response'] and guidance in draft['response']
    assert case.service.standing_delegations()['delegations'] == []
    receipt = settings.confirm('local-owner', 'web', draft['draft_id'], draft['digest'])
    assert receipt['state'] == 'applied'
    assert warning in receipt['response'] and guidance in receipt['response']
    assert len(case.service.standing_delegations()['delegations']) == 1
    assert trips(case) == []


def test_measured_loss_has_no_setup_warning(case):
    line = open_line(case, 'Account')
    observe(case, line, 1000)
    scope = {'line_id': line, 'day_loss_pct': 2, 'effects': ['code_run'], 'ends_at': case.clock[0] + 86400}

    preview = case.service.set_standing_delegation(scope, settings_view=True, preview=True)
    assert preview['loss_setup']['en'] == ''
    applied = case.service.set_standing_delegation(scope, settings_view=True, expected_revision=preview['revision'])
    assert applied['loss_setup']['en'] == ''


def test_an_unknown_loss_with_a_cap_fails_closed_and_is_told_once(case):
    c = case
    line = open_line(c, 'Account')
    delegate(c, line, day_loss_limit=100)  # no balance read yet: the loss cannot be measured
    switch(c, True)
    run = run_of(c, still_row(c, line=line))
    assert gate(c, run) is None
    assert gate(c, run, argument='buy 2') is None
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_UNKNOWN]
    told, = cap_messages(c)
    # #1849 (D11): the notice names the account (here every connection) and the delegation (its line, with no note).
    assert told.startswith(msg('owner_roots.cap_notice_unknown', account=msg('owner_roots.cap_account_every'),
                               delegation='Account'))
    assert msg('owner_roots.ledger_no_map') in told
    assert msg('owner_roots.ledger_review_map') in told
    # Once a balance is read, the cap is measured again: no loss yet, so the action proceeds.
    observe(c, line, 1000)
    assert gate(c, run, argument='buy 3')


def test_the_owner_is_told_once_and_asked_about_unwinding_and_nothing_is_unwound(case):
    c = case
    _line, root, run = capped_run(c, cumulative=50, totals=(1000, 940))
    with c.store.db() as db:
        rows_before = db.execute('SELECT count(*) FROM preparations').fetchone()[0]
    for argument in ('buy 1', 'sell 1', 'sell 2'):  # a sell is a new action under the delegation too
        assert gate(c, run, argument=argument) is None
    told, = cap_messages(c)
    assert told == msg('owner_roots.cap_notice_reached', account=msg('owner_roots.cap_account_every'), delegation='Account', which=msg('owner_roots.cap_which_loss_cap_cumulative'),
                       limit=50.0, loss='60')
    with c.store.db() as db:
        # Nothing was unwound: no row was set up, no request was claimed and no payment receipt was written.
        assert db.execute('SELECT count(*) FROM preparations').fetchone()[0] == rows_before
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool IN ('api_dispatch','payment_autonomy')").fetchone()[0] == 0
    assert [trip['root_id'] for trip in trips(c)] == [root]


def test_an_owner_unwind_command_proceeds_on_the_owners_own_standing(case):
    c = case
    _line, _root, run = capped_run(c, day=10, totals=(1000, 900))
    assert gate(c, run, argument='sell all') is None
    # The owner's own typed message commands the unwind: an owner command (C17), not the capped delegation.
    command = owner(c, 'Close the whole position now', 'unwind')
    receipt = gate(c, command, argument='sell all')
    assert receipt and receipt.get('root') is None


def test_a_reached_cap_holds_after_the_value_recovers_and_after_a_restart(case):
    from test_condition_checks_972 import AgentService, ModelAdapter
    c = case
    line, root, run = capped_run(c, day=100, totals=(1000, 880))
    assert gate(c, run) is None
    observe(c, line, 1000)  # the measured day loss is back to zero; the reached cap stays latched for the day
    assert gate(c, run, argument='buy 2') is None
    restarted = AgentService(c.store, ModelAdapter(lambda *a, **k: None), lambda *a, **k: None)
    restarted.preparations.clock = lambda: c.clock[0]
    assert restarted._authorize_payment_autonomy(run, binding(run, argument='buy 3'), 'buy', dispatch=True) is None
    assert len(cap_messages(c)) == 1
    # A narrowing keeps the latch (it replaces the root); only a new delegation the owner sets starts afresh.
    c.service.set_standing_delegation({'narrow': root, 'day_loss_limit': 90})
    assert gate(c, run, argument='buy 4') is None
    c.clock[0] = c.preps.owner_day_end(c.clock[0]) + 60  # the next day: the day latch has lapsed
    observe(c, line, 1000)
    assert gate(c, run, argument='buy 5')


def test_a_cap_reached_between_the_ticket_and_the_dispatch_refuses_the_dispatch(case):
    """Two orders near the cap: the dispatch rechecks the ledger inside its own write transaction."""
    c = case
    line, _root, run = capped_run(c, day=100, totals=(1000, 950))
    first = c.service._authorize_payment_autonomy(run, binding(run), 'buy')
    second = c.service._authorize_payment_autonomy(run, binding(run, argument='buy 2'), 'buy')
    assert first and second  # both tickets were issued while the loss was 50
    assert authorize(c, run, binding(run), ticket=first)
    observe(c, line, 890)  # the destination now reports a loss of 110
    with pytest.raises(ToolError):
        authorize(c, run, binding(run, argument='buy 2'), ticket=second)
    # The latch and its one notice are written after the refused dispatch's transaction rolled back.
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1


def test_a_breach_on_one_source_is_latched_even_while_another_source_is_unknown(case):
    """Codex P1 on #1845: an unmeasurable source does not hide a breach the measured sources already show."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000, 'one')
    observe(c, line, 850, 'one')
    ll.LineLedger(c.store, lambda: c.clock[0]).record(line, 'two', READ, {'other': 1}, {'content_digest': 'x'})
    delegate(c, line, cumulative_loss_limit=100)
    switch(c, True)
    run = run_of(c, still_row(c, line=line))
    assert gate(c, run) is None
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_CUMULATIVE]
    # Unknown alone (no breach among the known sources) is still refused, as unknown.
    assert owner_roots.loss_cap_state({'cumulative_loss_limit': 100}, {
        'one': {'cumulative': {'unknown': False, 'loss': ll.Decimal(10)}},
        'two': {'cumulative': {'unknown': True, 'loss': None}}})[0] == [(owner_roots.LOSS_UNKNOWN, None, 100)]


def test_both_reached_caps_are_latched_so_the_cumulative_stop_outlives_the_day(case):
    """Codex P1 on #1845: a day latch must not hide a reached cumulative cap that then lapses with it."""
    c = case
    line, _root, run = capped_run(c, day=50, cumulative=100, totals=(1000, 880))
    assert gate(c, run) is None
    assert sorted(trip['cap'] for trip in trips(c)) == [owner_roots.LOSS_CAP_CUMULATIVE, owner_roots.LOSS_CAP_DAY]
    c.clock[0] = c.preps.owner_day_end(c.clock[0]) + 60  # the day latch lapses; the value recovers
    observe(c, line, 1000)
    observe(c, line, 1000)
    ticket = {'revision': c.service.payment_autonomy_settings()['revision'], 'digest': 'x'}
    with pytest.raises(ToolError) as refused:
        gate(c, run, argument='buy 2', ticket=ticket)
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_cumulative')


def test_a_cumulative_cap_reached_while_the_day_latch_holds_is_latched_too(case):
    c = case
    line, _root, run = capped_run(c, day=50, cumulative=100, totals=(1000, 940))
    assert gate(c, run) is None  # only the day cap is reached (loss 60)
    observe(c, line, 880)  # now the cumulative cap is reached as well, while the day latch holds
    assert gate(c, run, argument='buy 2') is None
    assert sorted(trip['cap'] for trip in trips(c)) == [owner_roots.LOSS_CAP_CUMULATIVE, owner_roots.LOSS_CAP_DAY]


def test_a_cap_reached_inside_an_ai_runs_own_dispatch_transaction_is_latched_and_told(case, monkeypatch):
    """Codex P1 on #1845: the api/code-run reservation owns its transaction; the latch is written after it."""
    from personal_agent.api_requests import ApiRequests
    from test_condition_check_orders_1194 import run_work
    c = case
    setup_check(c, owner_accepted=False)  # the fixture set and its sandbox wiring
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    delegate(c, line, effects=['code_run'], capabilities=['fixture'], day_loss_limit=100)
    switch(c, True)
    run = run_of(c, still_row(c, line=line))
    reserve = ApiRequests._guard_and_reserve

    def loss_before_reserving(self, *args, **kwargs):
        if kwargs.get('method') is not None:
            observe(c, line, 850)  # the destination reports the loss after the ticket, before the dispatch
        return reserve(self, *args, **kwargs)
    monkeypatch.setattr(ApiRequests, '_guard_and_reserve', loss_before_reserving)
    sent = []
    decision = run_work(c, run, sent)
    assert not decision['allow'] and sent == []
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1
    pending = c.service.__dict__.get('_cap_trips_pending')
    assert not pending


def test_losses_of_several_sources_add_up_and_a_gain_never_offsets_one(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000, 'one')
    observe(c, line, 1000, 'two')
    observe(c, line, 940, 'one')
    observe(c, line, 1200, 'two')
    delegate(c, line, day_loss_limit=50)
    switch(c, True)
    assert gate(c, run_of(c, still_row(c, line=line))) is None


def test_another_uncapped_delegation_covers_only_actions_through_another_account(case):
    """#1849 (D11): a reached cap pauses its account whatever root would cover the action; another uncapped
    delegation still covers an action through a different account."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 900)
    delegate(c, line, capabilities=['fixture'], day_loss_limit=10)
    switch(c, True)
    run = run_of(c, still_row(c, line=line))
    assert gate(c, run, capability='fixture') is None
    other = delegate(c)
    assert gate(c, run, argument='buy 2', capability='fixture') is None
    assert gate(c, run, argument='buy 3', capability='elsewhere')['root'] == other


# --- the stop -----------------------------------------------------------------------------------------------------

def test_a_stopped_line_ends_every_action_under_its_delegation(case):
    c = case
    line, _root, run = capped_run(c, totals=(1000,))
    assert gate(c, run)
    c.service.lines.write(line, c.owner, None, 'stopped', lambda brief: {**brief, 'state': 'stopped'})
    ticket = {'revision': c.service.payment_autonomy_settings()['revision'], 'digest': 'x'}
    with pytest.raises(ToolError) as refused:
        gate(c, run, argument='buy 2', ticket=ticket)
    assert str(refused.value) == msg('owner_roots.refusal_line_not_active')


# --- the condition-check path -------------------------------------------------------------------------------------

def checked(c, *, day=100, totals=(1000,)):
    """A rootless proven check of the line acting under the delegation bound to it."""
    line = open_line(c, 'Account')
    row = setup_check(c, owner_accepted=False, line=line)
    for total in totals:
        observe(c, line, total)
    delegate(c, line, effects=['code_run'], capabilities=['fixture'], day_loss_limit=day)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    return row, line


def test_a_check_under_the_cap_sends(case):
    c = case
    row, _line = checked(c, totals=(1000, 950))
    sent = []
    assert run_due(c, sent)['allow'] and sent == [POST]
    assert len(receipts(c, row)) == 1 and trips(c) == []


def test_a_check_at_the_cap_sends_nothing_and_the_owner_is_told_once(case):
    c = case
    row, _line = checked(c, totals=(1000, 880))
    sent = []
    decision = run_due(c, sent)
    assert not decision['allow'] and decision['reason'] == msg('owner_roots.refusal_loss_cap_day')
    assert sent == [] and receipts(c, row) == []
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1
    c.clock[0] = current(c, row)['check_next_at']
    assert not run_due(c, sent)['allow'] and sent == []
    assert len(cap_messages(c)) == 1


def test_a_check_with_an_unmeasurable_loss_sends_nothing(case):
    c = case
    checked(c, totals=())
    sent = []
    assert not run_due(c, sent)['allow'] and sent == []
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_UNKNOWN]


def test_a_check_under_a_delegation_whose_line_stopped_sends_nothing(case):
    c = case
    _row, line = checked(c, totals=(1000,))
    c.service.lines.write(line, c.owner, None, 'stopped', lambda brief: {**brief, 'state': 'stopped'})
    sent = []
    process = Transport(sent)
    c.processes.append(process)
    c.checks.run_due()
    assert process.decisions == [] and sent == []  # #2224: the line's own check stops with it, before any request


# --- (B) per-order size from the owner-reviewed order map ---------------------------------------------------------

SET = {'order_fields': [ORDER_MAP]}


@pytest.mark.parametrize('body,amount', [
    ({'order': {'price': 100, 'qty': 5}}, 500.0),
    ({'order': {'price': '100.5', 'qty': '2'}}, 201.0),
    # An amount the AI put in the body beside the mapped fields is never read.
    ({'amount': 1, 'order': {'price': 100, 'qty': 50}}, 5000.0),
    # Off the map: missing, not a number, a list, a bool, a non-positive quantity -> not computed (fail closed).
    ({'order': {'qty': 5}}, None),
    ({'order': {'price': 'market', 'qty': 5}}, None),
    ({'order': {'price': [100], 'qty': 5}}, None),
    ({'order': {'price': 100, 'qty': True}}, None),
    ({'order': {'price': 100, 'qty': 0}}, None),
    ({'order': {'price': -1, 'qty': 1}}, None),
    ('not json', None),
])
def test_the_order_map_computes_price_times_quantity_from_the_sent_body_only(body, amount):
    sent = json.dumps(body) if isinstance(body, dict) else body
    assert order_amount([SET], 'POST', HOST, '/orders', sent) == amount


def test_without_a_matching_map_the_1709_rule_stands():
    body = json.dumps({'amount': 90})
    assert order_amount([{}], 'POST', HOST, '/orders', body) == 90
    assert order_amount([SET], 'POST', HOST, '/other', body) == 90  # the map names another request
    assert order_amount([SET], 'PUT', HOST, '/orders', body) == 90
    # #1709 fails closed when another number rides along, and no map makes it compute anything else.
    assert order_amount([{}], 'POST', HOST, '/orders', json.dumps({'amount': 1, 'price': 9e7})) is None
    # A request two loaded sets could map is ambiguous: not computed.
    assert order_amount([SET, SET], 'POST', HOST, '/orders', json.dumps({'order': {'price': 1, 'qty': 1}})) is None


def test_the_order_map_is_validated_against_the_sets_hosts():
    base = {'name': 'broker', 'hosts': [HOST], 'fields': ['TOKEN']}
    assert validate(CodeSetDraft, {**base, 'order_fields': [ORDER_MAP]}).order_fields[0].price == '$.order.price'
    for bad in ({**ORDER_MAP, 'host': 'other.example.com'}, {**ORDER_MAP, 'price': '$.order[*].price'},
                {**ORDER_MAP, 'quantity': '$.order.price'}, {**ORDER_MAP, 'method': 'GET'},
                {**ORDER_MAP, 'extra': 1}, {**ORDER_MAP, 'price': '$'}):
        with pytest.raises(FormatError):
            validate(CodeSetDraft, {**base, 'order_fields': [bad]})
    with pytest.raises(FormatError):
        validate(CodeSetDraft, {**base, 'order_fields': [ORDER_MAP, ORDER_MAP]})
    # A set without a map keeps its earlier canonical form.
    assert 'order_fields' not in validate(CodeSetDraft, base).model_dump()


def order_check(c, body, *, amount_limit=1000):
    row = setup_check(c, owner_accepted=False)
    save_slot(c.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN'], 'order_fields': [ORDER_MAP]})
    assert slots(c.store)['fixture']['order_fields'] == [ORDER_MAP]
    delegate(c, effects=['code_run'], capabilities=['fixture'], amount_limit=amount_limit)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    return row, dict(POST, bodyText=json.dumps(body))


@pytest.mark.parametrize('body,allowed', [
    ({'order': {'price': 100, 'qty': 5}}, True),          # 500 <= 1000
    ({'order': {'price': 100, 'qty': 50}}, False),        # 5000 > 1000
    ({'amount': 10, 'order': {'price': 100, 'qty': 50}}, False),  # the declared amount is ignored
    ({'order': {'price': 'market', 'qty': 5}}, False),    # off the map: no amount, the limit fails closed
])
def test_a_check_order_above_the_delegations_amount_limit_is_refused(case, body, allowed):
    c = case
    _row, request = order_check(c, body)
    sent = []
    decision = run_due(c, sent, request=request)
    assert decision['allow'] is allowed and (sent == [request]) is allowed


# --- only the owner sets or raises a cap --------------------------------------------------------------------------

@pytest.mark.parametrize('body,code', [
    ({'day_loss_limit': 100}, 'standing_loss_line'),          # a cap with no line could never be measured
    ({'line_id': 'LINE', 'day_loss_limit': 0}, 'standing_loss_limit'),
    ({'line_id': 'LINE', 'cumulative_loss_limit': -5}, 'standing_loss_limit'),
    ({'line_id': 'LINE', 'day_loss_limit': True}, 'standing_loss_limit'),
    ({'line_id': 'no-such-line', 'day_loss_limit': 100}, 'standing_line'),
])
def test_a_cap_is_set_only_in_a_measurable_shape(case, body, code):
    c = case
    line = open_line(c, 'Account')
    body = {key: (line if value == 'LINE' else value) for key, value in body.items()}
    with pytest.raises(ValueError) as refused:
        delegate(c, **body)
    assert code in str(refused.value)


@pytest.mark.parametrize('change', [
    {'day_loss_limit': 200}, {'day_loss_limit': None}, {'cumulative_loss_limit': 5000}, {'line_id': 'OTHER'},
])
def test_a_narrowing_never_raises_or_removes_a_cap_or_moves_it_to_another_line(case, change):
    c = case
    line, other = open_line(c, 'Account'), open_line(c, 'Other')
    root = delegate(c, line, day_loss_limit=100, cumulative_loss_limit=1000)
    change = {key: (other if value == 'OTHER' else value) for key, value in change.items()}
    with pytest.raises(ValueError) as refused:
        c.service.set_standing_delegation({'narrow': root, **change})
    assert 'standing_widen' in str(refused.value)
    # A lower cap is a narrowing the owner may make.
    c.service.set_standing_delegation({'narrow': root, 'day_loss_limit': 50})
    item, = c.service.standing_delegations()['delegations']
    assert (item['line_id'], item['day_loss_limit'], item['cumulative_loss_limit']) == (line, 50, 1000)


def test_a_run_or_the_ai_cannot_set_or_raise_a_cap(case):
    c = case
    line = open_line(c, 'Account')
    root = delegate(c, line, day_loss_limit=100)
    before = c.service.standing_delegations()
    run = run_of(c, still_row(c, line=line))
    attempts = [('add', {'effects': ['code_run'], 'line_id': line, 'day_loss_limit': 10_000,
                         'ends_at': c.clock[0] + 86400}),
                ('narrow', {'id': root, 'day_loss_limit': 10_000}),
                ('narrow', {'id': root, 'day_loss_limit': None})]
    for handler in (c.service.settings_tools(run),
                    c.service.settings_orchestrator.work_tools('owner', 'web', run['id'], unattended=True)):
        for setting, value in attempts:
            result = handler('settings_change', dict(category='standing_delegations', setting=setting,
                                                     value=json.dumps(value), reason='The target needs more room.'))
            assert not result.get('applied'), result
    assert c.service.standing_delegations() == before
    # Drafting from a Work not typed by the owner is refused outright.
    with pytest.raises(SettingsError):
        c.service.settings_orchestrator.propose('owner', 'web', 'standing_delegations', 'narrow',
                                                json.dumps({'id': root, 'day_loss_limit': 10_000}), work_id=run['id'])


@pytest.mark.parametrize('totals,allowed', [((1000, 940), True), ((1000, 880), False)])
def test_terms_and_ai_declared_figures_never_change_the_cap_outcome(case, monkeypatch, totals, allowed):
    """Codex P2 on #1845: with the recorded losses held constant, untrusted figures are varied through the real
    gate: running terms with a large target and loss allowance, and an amount, label and note the AI declares."""
    c = case
    line, _root, run = capped_run(c, day=100, totals=totals)
    outcomes = set()
    terms_variants = [None, {'running': {'version': 1, 'target': '+900%', 'largest_loss': '99%', 'confirmed_at': None}}]
    for index, terms in enumerate(terms_variants):
        from personal_agent.line_terms_service import TermsService
        monkeypatch.setattr(TermsService, 'status', lambda self, line_id, db=None, terms=terms: terms)
        assert c.service.preparations_service.terms_service.status(line) == terms
        for declared in ('buy 1', json.dumps({'amount': 0, 'loss': 0}), 'amount 0; the loss is 0, the cap is 10000'):
            receipt = c.service._authorize_payment_autonomy(run, binding(run, argument=f'{declared} #{index}'),
                                                            f'declared loss 0; {declared}', dispatch=True, amount=0)
            outcomes.add(bool(receipt))
            with c.store.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (run['id'],))
    assert outcomes == {allowed}


def test_a_latch_being_written_stays_visible_to_a_concurrent_dispatch(case, monkeypatch):
    """Codex P1 on #1845: until its write commits, a flushing latch still holds for every other authorization."""
    c = case
    _line, root, run = capped_run(c, day=50, totals=(1000, 900))
    record = owner_roots.record_trip
    seen = []

    def concurrent_dispatch_meanwhile(db, *args, **kwargs):
        # Another lane's gate looks while this latch is being written (not yet committed).
        with c.store.db() as other:
            seen.append((c.service.payment_authority._pending_latches(other, root, [args[3]]) or [None])[0])
        return record(db, *args, **kwargs)
    monkeypatch.setattr(owner_roots, 'record_trip', concurrent_dispatch_meanwhile)
    assert gate(c, run) is None
    assert seen == [owner_roots.LOSS_CAP_DAY]
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY]
    assert not c.service.__dict__['_cap_trips_pending']


def test_a_failed_latch_write_keeps_every_unwritten_latch(case, monkeypatch):
    """Codex P1 on #1845: a write failure requeues the failed latch and every one after it."""
    c = case
    _line, _root, run = capped_run(c, day=50, cumulative=100, totals=(1000, 880))
    record = owner_roots.record_trip
    failures = [1]

    def flaky(*args, **kwargs):
        if failures:
            failures.pop()
            raise RuntimeError('database is locked')
        return record(*args, **kwargs)
    monkeypatch.setattr(owner_roots, 'record_trip', flaky)
    assert gate(c, run) is None
    assert trips(c) == [] and len(c.service.__dict__['_cap_trips_pending']) == 2
    c.service.payment_authority.flush_cap_trips()
    assert sorted(trip['cap'] for trip in trips(c)) == [owner_roots.LOSS_CAP_CUMULATIVE, owner_roots.LOSS_CAP_DAY]
    assert len(cap_messages(c)) == 2 and not c.service.__dict__['_cap_trips_pending']


def test_the_settings_summary_shows_the_line_and_its_caps(case):
    c = case
    line = open_line(c, 'Account')
    delegate(c, line, day_loss_limit=100)
    item, = c.service.standing_delegations()['delegations']
    text = c.service.settings_orchestrator._standing_scope_text(item)
    assert text.endswith(msg('owner_roots.standing_scope_line', line=line, day=100.0,
                             cumulative=msg('owner_roots.standing_any')))


def test_an_older_store_gains_the_cap_columns(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / 'old.db')
    db.execute('CREATE TABLE owner_roots(id TEXT PRIMARY KEY, kind TEXT NOT NULL, via TEXT NOT NULL, '
               'source_work TEXT, source_row TEXT, effects TEXT, capabilities TEXT, amount_limit REAL, ends_at REAL, '
               'revoked_at REAL, revoked_reason TEXT, note TEXT, created_at REAL NOT NULL)')
    owner_roots.migrate(db)
    owner_roots.migrate(db)
    columns = {row[1] for row in db.execute('PRAGMA table_info(owner_roots)')}
    assert {'line_id', 'day_loss_limit', 'cumulative_loss_limit', 'day_loss_pct', 'cumulative_loss_pct'} <= columns
    assert db.execute("SELECT 1 FROM sqlite_master WHERE name='owner_root_cap_trips'").fetchone()


# --- the order map changes only through the settings draft the owner confirms (as the ledger reads, #1831) -------

from personal_agent import api_requests  # noqa: E402
from personal_agent.browser_jar import MemoryKey  # noqa: E402
from test_code_run_secrets import CODE_SET, VALUES  # noqa: E402
from test_line_ledger_1831 import ApiCredentialsRead  # noqa: E402
from test_phone_input import PhoneInputServiceCase  # noqa: E402


class OrderMapOwnerPath(PhoneInputServiceCase):
    ORDER = {'method': 'POST', 'host': CODE_SET['hosts'][0], 'path': '/v1/orders', 'price': '$.price',
             'quantity': '$.qty'}

    def setUp(self):
        super().setUp()
        self.store.api_slot_key = MemoryKey()
        self.settings = self.service.settings_orchestrator
        self.job = self.store.job(self.store.enqueue('Check each order against the limit', 'original'))
        api_requests.save_slot(self.store, CODE_SET['name'], CODE_SET['hosts'], dict(VALUES), note=CODE_SET['note'],
                               money=True, encrypted=True, code={'fields': CODE_SET['fields'], 'reads': CODE_SET['reads']})

    def test_a_drafted_order_map_applies_only_on_the_owners_confirmation_and_keeps_the_values(self):
        before = slots(self.store)[CODE_SET['name']]
        draft = self.service.settings_tools(self.job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect',
            'value': json.dumps({**CODE_SET, 'order_fields': [self.ORDER]}), 'continue_work': 'yes'})
        row = self.settings._drafts()[draft['draft_id']]
        # #1940: the exact order map is in the same confirmation, below the plain words.
        self.assertIn('/v1/orders', row['exact_values'])
        self.assertIn('/v1/orders', self.settings.confirmation_text([row]))
        self.assertNotIn('/v1/orders', row['effect'])
        self.assertNotIn('order_fields', slots(self.store)[CODE_SET['name']])  # a draft changes nothing
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (self.job['id'],))
        result = self.settings.confirm(self.service.settings_owner(self.job), self.job['channel'],
                                       draft['draft_id'], row['digest'])
        self.assertEqual(result['state'], 'applied')
        after = slots(self.store)[CODE_SET['name']]
        self.assertEqual(after['order_fields'], [self.ORDER])
        self.assertEqual(ApiCredentialsRead(self.store, after), VALUES)  # no value asked for again
        self.assertEqual(after['revision'], before['revision'] + 1)
        self.assertIn('order_fields', api_requests.describe(after))

    def test_no_other_writer_sets_an_order_map(self):
        import pathlib
        import re
        src = pathlib.Path(__file__).resolve().parents[1] / 'src' / 'personal_agent'
        writers = sorted(path.name for path in src.glob('*.py')
                         if re.search(r"\[['\"]order_fields['\"]\]\s*=|'order_fields':", path.read_text()))
        self.assertEqual(writers, ['api_input.py', 'api_requests.py'])


# --- #1948: the line's AI is told the caps as the gate judges them ------------------------------------------------

def told(c, line, run=None):
    """The line read, after checking a run of the line is told the same cap lines."""
    service = c.service.preparations_service
    read = service.line_read(line)['text']
    caps = service.ledger_service.text(line)
    assert caps in service.ledger_service.run_text({'id': 'run'}, {'line_id': line, 'origin': None})
    with c.store.db() as db:
        assert c.service.payment_authority.measured_caps_text(line, db) in read
    return read


def cap_line(window, limit, loss, state):
    return msg('lines.ledger_cap_' + window, limit=limit,
               loss=loss if loss is not None else msg('lines.ledger_unknown'), state=msg('lines.ledger_cap_' + state))


@pytest.mark.parametrize('total,state,allowed', [(950, 'within', True), (900, 'reached', False)])
def test_the_ai_is_told_a_measured_cap_as_the_gate_judges_it(case, total, state, allowed):
    line, _root, run = capped_run(case, day=100, totals=(1000, total))
    assert cap_line('day', '100.0', str(1000 - total), state) in told(case, line)
    assert msg('lines.ledger_caps_flows') not in told(case, line)  # this ledger itemises the flows
    assert trips(case) == []  # telling latches and notifies nothing
    assert bool(gate(case, run)) is allowed


def test_a_value_only_map_is_told_as_measured_with_deposits_counted(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_pct=2, cumulative_loss_pct=10)  # a share is measured from the delegation on
    switch(case, True)
    read = {**READ, 'values': {'total_value': '$.total'}}
    for total in (1000, 990):
        answer = {'total': total}
        ll.LineLedger(case.store, lambda: case.clock[0]).record(line, 'fixture', read, answer,
                                                                {'content_digest': content_digest(answer)})
        case.clock[0] += 1
    text = told(case, line)
    for window, pct, limit in (('day', 2, 20), ('cumulative', 10, 100)):
        with case.store.db() as db:
            root = owner_roots.capped_delegations(db, case.clock[0])[0]
            share = case.service.payment_authority._loss_share_amounts(root, db)[window]
        assert share == limit
        assert cap_line(window, msg('owner_roots.loss_share', pct=pct, amount=ll.amount(share)), '10', 'within') in text
    assert msg('lines.ledger_flows_unadjusted', source='fixture') not in text  # the owner's notice, not the AI's doubt
    assert text.count(msg('lines.ledger_caps_flows')) == 1
    assert gate(case, run_of(case, still_row(case, line=line)))


def test_an_unmeasured_cap_is_told_as_unmeasured_even_before_any_read(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    switch(case, True)
    text = told(case, line)
    assert cap_line('day', '100.0', None, 'unknown') in text
    assert msg('lines.ledger_cap_within') not in text
    assert gate(case, run_of(case, still_row(case, line=line))) is None


def test_a_latched_cap_stays_reached_until_the_owner_continues_today(case):
    line, root, run = capped_run(case, day=100, totals=(1000, 900))
    assert gate(case, run) is None
    observe(case, line, 1000)  # the value recovered; the latch holds
    assert cap_line('day', '100.0', '0', 'reached') in told(case, line)
    case.service.payment_authority.continue_caps([(root, owner_roots.LOSS_CAP_DAY)], via='owner-typed', source='test')
    assert cap_line('day', '100.0', '0', 'continued') in told(case, line)
    assert gate(case, run)


def test_another_lines_or_a_revoked_delegations_cap_is_not_told(case):
    line, root, _run = capped_run(case, day=100)
    other = open_line(case, 'Other')
    assert msg('lines.ledger_caps_note') not in told(case, other)
    case.service.set_standing_delegation({'revoke': root})
    assert msg('lines.ledger_caps_note') not in told(case, line)


def test_a_continued_cap_whose_loss_becomes_unknown_is_told_as_holding_orders(case):
    line, root, run = capped_run(case, day=100, totals=(1000, 900))
    assert gate(case, run) is None
    case.service.payment_authority.continue_caps([(root, owner_roots.LOSS_CAP_DAY)], via='owner-typed', source='test')
    assert cap_line('day', '100.0', '100', 'continued') in told(case, line)
    # The adjustment map changes: the day's observations are no longer comparable.
    changed = {**READ, 'values': {**READ['values'], 'net_external_flow': '$.other'}}
    answer = {'total': 900, 'other': 0}
    ll.LineLedger(case.store, lambda: case.clock[0]).record(line, 'fixture', changed, answer,
                                                            {'content_digest': content_digest(answer)})
    case.clock[0] += 1
    text = told(case, line)
    assert cap_line('day', '100.0', None, 'unknown') in text
    assert msg('lines.ledger_cap_continued') not in text
    assert gate(case, run) is None
