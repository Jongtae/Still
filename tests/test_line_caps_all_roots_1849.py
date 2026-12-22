"""#1849 (STEWARD D9, D10, D11): a delegation's loss caps apply to every order through its account.

Owner decisions: D9 (2026-12-13) the owner's loss caps cover owner command roots too; D10 no exception by what an
order contains; D11 (2026-12-13, recorded on #1828) caps apply per account.  The account is the connection or
capability the standing delegation carrying the caps names (the one its #1832 ledger measures).  At a reached cap, or
when the loss is unknown, every state-changing action sent through that account is refused, whatever line, row, Work
or root sends it.  The only exception is the owner's own typed conversation Work: the owner is present.  Nothing is
cancelled or unwound; the owner is told once.  Only the owner continues past a reached cap (their own typed words
judged to ask for it, or the cap notice's button), for one delegation's cap and that settlement day only.

Evidence class: model-free unit tests (local deterministic) with the real QuickStore, ``AgentService``, payment gate,
code-run and API effect guard, condition-check runner, line handler and ledger, a FixtureDecisionEngine, a fake
sandbox transport and a fake clock.  No network, no model.
"""
import json
import threading
from unittest import mock

import pytest

from personal_agent import code_run, owner_roots
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.api_requests import ApiRequests, order_amount, save_slot
from personal_agent.browser_session import FOLLOW_LINK
from personal_agent.browser_jar import MemoryKey
from personal_agent.context_observations import CONTINUATION_KEY_PREFIX
from personal_agent.decision import (BinaryDecision, DecisionConfidence, FixtureDecisionEngine, OUTCOME_DECIDED,
                                     OUTCOME_UNAVAILABLE, STRUCTURED_UNSUPPORTED, StructuredDecision, fixture_confidence)
from personal_agent.draft_formats import CodeSetDraft, validate
from personal_agent.messages import msg
from personal_agent.owner_replay import KEY_PREFIX as REPLAY_PREFIX
from test_commanded_standing_1678 import COMMAND
from test_condition_check_orders_1194 import (ARGS_WITH_SET, POST, Transport, receipts, run_due, run_work, setup_check,
                                             switch)
from test_condition_checks_972 import HOST, SECRET, WIRE, case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner, schedule
from test_delegation_caps_1832 import cap_messages, delegate, gate, observe, trips
from test_owner_root_delegation_1704 import authorize, binding, follow_up, run_of, still_row

#: The capped account (the code set every order below goes through) and another, uncapped one.
ACCOUNT, OTHER = 'fixture', 'elsewhere'


def judges(c, *, words=True):
    """The #1678 action judgment says the owner's words commanded the orders; the explicit line-change judgment
    (the owner continue) answers ``words`` (or ``words(owner_message, proposed_change)``, so it can say no).
    Returns the changes the continue judgment was asked about."""
    asked = []

    def judge(context, _proposition):
        if context.purpose == 'explicit-line-change':
            asked.append((context.facts['owner_message'], context.facts['proposed_change']))
            said = words(context.facts['owner_message'], context.facts['proposed_change']) if callable(words) else words
            return BinaryDecision(OUTCOME_DECIDED, said, fixture_confidence())
        if context.purpose in ('explicit-preparation-request', 'commanded-action-run'):
            return BinaryDecision(OUTCOME_DECIDED, context.purpose == 'commanded-action-run', fixture_confidence())
        return None

    def structured(context, _question, _schema):
        if context.purpose != 'commanded-action-run':
            return StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(engine=STRUCTURED_UNSUPPORTED,
                                                                                         sent=False))
        return StructuredDecision(OUTCOME_DECIDED, {'commanded': True, 'end': 'until_stopped', 'until': ''},
                                  fixture_confidence())

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge, structured=structured))
    return asked


def capped_account(c, *, totals=(1000, 850), account=ACCOUNT, title='Account', **caps):
    """A line whose ledger reads ``totals`` and a delegation capping ``account`` from it (day cap 100 by default).

    The delegation names only ``browser`` effects, so it never authorizes an API order itself: the caps apply
    because the order goes through its account, not because the delegation covers the order.
    """
    line = open_line(c, title)
    for total in totals:
        observe(c, line, total)
    capping = delegate(c, line, effects=['browser'], capabilities=[account], **(caps or {'day_loss_limit': 100}))
    switch(c, True)
    return line, capping


def ticket(c):
    return {'revision': c.service.payment_autonomy_settings()['revision'], 'digest': 'x'}


def through(c, job, account=ACCOUNT, argument='buy 1', **kwargs):
    return gate(c, job, argument=argument, capability=account, **kwargs)


def refused_with(c, job, code, account=ACCOUNT, argument='buy 9'):
    with pytest.raises(ToolError) as refused:
        through(c, job, account, argument=argument, ticket=ticket(c))
    assert str(refused.value) == msg('owner_roots.refusal_' + code)


def command_row(c, line, key='trade'):
    judges(c)
    row = follow_up(c, owner(c, COMMAND, f'{key}-{c.clock[0]}'), line)
    assert c.service.row_root(row)['kind'] == owner_roots.KIND_COMMAND
    return row


def continuation_of(c, job, n=1):
    """A continuation Work of ``job``: a line run's keeps its slot key in front; the owner's Work's is its own."""
    key = (prep.slot_key(job['request_key']) + prep.CONTINUATION_SEPARATOR if prep.preparation_of(job['request_key'])
           else '') + CONTINUATION_KEY_PREFIX + f'{job["id"]}-{n}'
    work = c.store.enqueue(job.get('message') or 'continue', key, owner_typed=True, owner_words=True)
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
    work = c.store.job(work)
    assert not c.service.owner_typed_work(work)
    return work


def continue_words(c, line=None, words='오늘은 한도 넘어도 계속해', key=None, **extra):
    job = owner(c, words, key or f'continue-{c.clock[0]}')
    return c.service.preparations_service.line_handler(job)(
        {'action': 'continue_past_cap', **({'line': line} if line else {}), **extra})


def continues(c):
    with c.store.db() as db:
        return [dict(row) for row in db.execute('SELECT * FROM delegation_cap_continues ORDER BY created_at')]


def next_day(c, line, total):
    c.clock[0] = c.preps.owner_day_end(c.clock[0]) + 60
    observe(c, line, total)


def use_set(c, *, money):
    c.store.api_slot_key = MemoryKey()
    save_slot(c.store, ACCOUNT, [HOST], {'TOKEN': SECRET}, encrypted=True, money=money, code={'fields': ['TOKEN']})


# --- every sender through the capped account is refused --------------------------------------------------------------

def test_a_line_run_is_refused_at_its_accounts_cap_and_another_account_proceeds(case):
    c = case
    line, capping = capped_account(c, totals=(1000, 950))
    row = command_row(c, line)
    run = run_of(c, row)
    root = c.service.row_root(row)['id']
    assert through(c, run)['root'] == root  # under the cap the command root acts, as before
    observe(c, line, 890)
    assert through(c, run, argument='buy 2') is None
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    assert through(c, run, OTHER, argument='buy 3')['root'] == root  # another, uncapped connection proceeds
    assert [(trip['root_id'], trip['cap']) for trip in trips(c)] == [(capping, owner_roots.LOSS_CAP_DAY)]


def test_a_lineless_command_rows_run_is_refused_through_the_capped_account(case):
    c = case
    capped_account(c)
    row = command_row(c, None)
    assert row['line_id'] is None
    run = run_of(c, row)
    assert through(c, run) is None
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    assert through(c, run, OTHER)


def test_another_lines_run_is_refused_through_the_capped_account(case):
    c = case
    capped_account(c)
    other_line = open_line(c, 'Other line')
    run = run_of(c, command_row(c, other_line))
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    assert through(c, run, OTHER)


@pytest.mark.parametrize('of', ['line-run', 'owner-work'])
def test_a_continuation_is_refused_through_the_capped_account(case, of):
    c = case
    line, _capping = capped_account(c)
    parent = run_of(c, command_row(c, line)) if of == 'line-run' else owner(c, 'Sell the position', 'sell-now')
    work = continuation_of(c, parent)
    refused_with(c, work, owner_roots.LOSS_CAP_DAY)
    assert through(c, work, OTHER, argument='buy 2')


def test_an_accepted_proposal_is_refused_through_the_capped_account(case):
    c = case
    capped_account(c)
    judges(c)
    # A Work the owner's own typed message did not start: what it sets up is a proposal.
    work_id = c.store.enqueue('Rebalance the account', 'not-owner-typed')
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work_id,))
    proposal = schedule(c, c.store.job(work_id), None, offer='Rebalance the account', goal='Buy back the position')
    assert proposal['state'] == prep.STATE_PROPOSED
    accepted = c.preps.accept(proposal['id'], prep.ACCEPTED_OWNER_REQUEST)
    run = run_of(c, accepted)
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    assert through(c, run, OTHER)


def test_a_replacement_row_is_refused_through_the_capped_account(case):
    c = case
    line, _capping = capped_account(c)
    old = command_row(c, line)
    new = schedule(c, owner(c, 'Watch it every 10 minutes instead', 'replace'), line, offer='Watch every 10 minutes',
                   goal='Check the held position; sell on the stop-loss rule', every_minutes='10',
                   until=at(c.preps.owner_day_end(c.clock[0]) + 6 * 3600), replaces=old['id'])
    assert c.preps.get(old['id'])['state'] == prep.STATE_CANCELLED
    run = run_of(c, new)
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    assert through(c, run, OTHER)


def test_stills_own_work_under_an_uncapped_delegation_is_refused_through_the_capped_account(case):
    c = case
    capped_account(c)
    c.clock[0] += 1  # the listing orders delegations by creation time
    other = delegate(c)  # uncapped, covers every API order
    run = run_of(c, still_row(c))
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    assert through(c, run, OTHER)['root'] == other


@pytest.mark.parametrize('money', [True, False])
def test_a_condition_check_is_refused_through_the_capped_account(case, money):
    c = case
    line = open_line(c, 'Account')
    row = setup_check(c, line=None, money=money)  # payment and mutate paths; no line of its own
    observe(c, line, 1000)
    observe(c, line, 880)
    delegate(c, line, effects=['browser'], capabilities=[ACCOUNT], day_loss_limit=100)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    sent = []
    decision = run_due(c, sent)
    assert not decision['allow'] and sent == [] and receipts(c, row) == []
    assert msg('owner_roots.refusal_loss_cap_day') in decision['reason']
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1


@pytest.mark.parametrize('money', [True, False])
def test_a_condition_check_through_an_uncapped_account_sends(case, money):
    c = case
    line = open_line(c, 'Account')
    row = setup_check(c, line=line, money=money)
    observe(c, line, 1000)
    observe(c, line, 880)
    delegate(c, line, effects=['browser'], capabilities=[OTHER], day_loss_limit=100)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    sent = []
    assert run_due(c, sent)['allow'] and sent == [POST]


@pytest.mark.parametrize('money', [True, False])
def test_an_ai_runs_order_through_the_capped_account_is_not_sent(case, money):
    """The real code-run path: the payment gate for a money set, the effect guard and write gate for a change."""
    c = case
    line, _capping = capped_account(c)
    row = command_row(c, line)
    use_set(c, money=money)
    sent = []
    decision = run_work(c, run_of(c, row), sent)
    assert not decision['allow'] and sent == []
    assert msg('owner_roots.refusal_loss_cap_day') in decision['reason']


@pytest.mark.parametrize('money', [True, False])
def test_an_ai_runs_order_through_an_uncapped_account_is_sent(case, money):
    c = case
    line, _capping = capped_account(c, account=OTHER)
    row = command_row(c, line)
    use_set(c, money=money)
    sent = []
    assert run_work(c, run_of(c, row), sent)['allow'] and sent == [POST]


def test_a_connector_change_through_the_capped_connection_is_refused_at_the_write_gate(case):
    from personal_agent.browser_session import step_binding
    c = case
    connector = 'connector:fixture-engine|mcp|broker'
    capped_account(c, account=connector)
    run = run_of(c, command_row(c, None))

    def write(job, connection):
        return c.service.self_set_write(job, step_binding(job['id'], 'connector_call', '', 'orders'), connection,
                                        'place_order', 'orders', effect='irreversible')
    with pytest.raises(ToolError) as refused:
        write(run, connector)
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert write(run, 'connector:fixture-engine|mcp|other') is None  # another connection: the write gate as before
    assert write(owner(c, 'Place the order now', 'typed-order'), connector) is None  # the owner present


# --- the owner's own typed conversation Work proceeds ---------------------------------------------------------------

def test_the_owners_own_typed_order_and_unwind_proceed(case):
    c = case
    line, _capping = capped_account(c)
    run = run_of(c, command_row(c, line))
    assert through(c, run, argument='sell all') is None
    unwind = owner(c, 'Close the whole position now', 'unwind')
    receipt = through(c, unwind, argument='sell all')
    assert receipt and receipt.get('root') is None  # the owner's own typed Work, on the owner's own standing


@pytest.mark.parametrize('money', [True, False])
def test_the_owners_own_typed_order_is_sent_on_the_real_path(case, money):
    c = case
    capped_account(c)
    use_set(c, money=money)
    sent = []
    assert run_work(c, owner(c, 'Sell the position now', 'sell-typed'), sent)['allow'] and sent == [POST]


# --- unknown loss, told once, nothing unwound -----------------------------------------------------------------------

def test_an_unknown_loss_refuses_and_a_read_balance_measures_again(case):
    c = case
    line, _capping = capped_account(c, totals=(), cumulative_loss_limit=100)
    run = run_of(c, command_row(c, line))
    refused_with(c, run, owner_roots.LOSS_UNKNOWN)
    observe(c, line, 1000)  # once a balance is read the cap is measured again: no loss, the order proceeds
    assert through(c, run, argument='buy 3')


def test_the_owner_is_told_once_naming_the_account_and_the_delegation_and_nothing_is_unwound(case):
    c = case
    telegram(c)
    line, capping = capped_account(c, cumulative_loss_limit=50, totals=(1000, 900))
    row = telegram_row(c, line)
    runs = [run_of(c, row), run_of(c, command_row(c, None, 'plain')), continuation_of(c, owner(c, 'Buy', 'b'))]
    with c.store.db() as db:
        before = (db.execute('SELECT count(*) FROM preparations').fetchone()[0],
                  dict(db.execute('SELECT * FROM owner_roots WHERE id=?', (capping,)).fetchone()))
    # The first refusal is the write gate's (a change through the account's set), then the payment gate's.
    from personal_agent.browser_session import step_binding
    with pytest.raises(ToolError):
        c.service.self_set_write(runs[0], step_binding(runs[0]['id'], 'api_request', '', 'orders'), 'slot:' + ACCOUNT,
                                 'POST', 'orders', effect='irreversible')
    for run in runs:
        for argument in ('buy 1', 'sell 1'):
            assert through(c, run, argument=argument) is None
    told, = cap_messages(c)
    assert told == msg('owner_roots.cap_notice_reached', account=ACCOUNT, delegation='Account',
                       which=msg('owner_roots.cap_which_loss_cap_cumulative'), limit=50.0, loss='100')
    # #1849 review: the run's own conversation is told too, once, with the Continue button.
    queued, = cap_notices(c)
    assert queued['fingerprint'] == row['id'] and queued['job_id'].startswith(f'cap:{capping}:')
    assert_continue_button(c, queued)
    assert c.service.preparations_service.status_notice_text(queued) == told
    with c.store.db() as db:
        after = (db.execute('SELECT count(*) FROM preparations').fetchone()[0],
                 dict(db.execute('SELECT * FROM owner_roots WHERE id=?', (capping,)).fetchone()))
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool IN ('api_dispatch','payment_autonomy')"
                          ).fetchone()[0] == 0
    assert after == before
    assert current(c, row)['state'] == prep.STATE_RUNNING


def test_a_delegation_with_a_note_is_named_by_it(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 800)
    delegate(c, line, effects=['browser'], day_loss_limit=100, note='Trading money')  # no connection named
    switch(c, True)
    assert through(c, run_of(c, command_row(c, None))) is None
    told, = cap_messages(c)
    assert told.startswith(msg('owner_roots.cap_account_every') + ':') and 'Trading money' in told


# --- restarts, replays and two orders near the cap ------------------------------------------------------------------

def test_no_bypass_after_a_restart_or_in_a_replay(case):
    from test_condition_checks_972 import AgentService, ModelAdapter
    c = case
    line, _capping = capped_account(c, totals=(1000,))
    run = run_of(c, command_row(c, line))
    observe(c, line, 850)
    assert through(c, run) is None
    observe(c, line, 1000)  # the measured loss recovers; the reached cap stays latched for the day
    assert through(c, run, argument='buy 2') is None
    restarted = AgentService(c.store, ModelAdapter(lambda *a, **k: None), lambda *a, **k: None)
    restarted.preparations.clock = lambda: c.clock[0]
    assert restarted._authorize_payment_autonomy(run, binding(run, argument='buy 3'), 'buy', dispatch=True, capability=ACCOUNT) is None
    replay = {**run, 'request_key': REPLAY_PREFIX + run['id']}
    assert c.service._authorize_payment_autonomy(replay, binding(replay, argument='buy 4'), 'buy', dispatch=True, capability=ACCOUNT) is None
    assert len(cap_messages(c)) == 1


def test_a_cap_reached_between_the_ticket_and_the_dispatch_refuses_the_dispatch(case):
    c = case
    line, _capping = capped_account(c, totals=(1000, 950))
    run = run_of(c, command_row(c, line))
    first = c.service._authorize_payment_autonomy(run, binding(run), 'buy', capability=ACCOUNT)
    second = c.service._authorize_payment_autonomy(run, binding(run, argument='buy 2'), 'buy',
                                                   capability=ACCOUNT)
    assert first and second
    assert authorize(c, run, binding(run), ticket=first, capability=ACCOUNT)
    observe(c, line, 890)
    with pytest.raises(ToolError):
        authorize(c, run, binding(run, argument='buy 2'), ticket=second, capability=ACCOUNT)
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1


def test_concurrent_dispatches_at_the_cap_are_judged_one_after_the_other(case):
    """Each dispatch rechecks the ledger inside its own write transaction (BEGIN IMMEDIATE): every one is refused, the
    latch is written once and the owner told once."""
    c = case
    line, _capping = capped_account(c, totals=(1000, 950))
    runs = [run_of(c, command_row(c, line, f'k{n}')) for n in range(2)] + [continuation_of(c, owner(c, 'Buy', 'b'))]
    tickets = [c.service._authorize_payment_autonomy(run, binding(run, argument=f'buy {n}'), 'buy', capability=ACCOUNT)
               for n, run in enumerate(runs)]
    assert all(tickets)
    observe(c, line, 880)
    results, start = {}, threading.Barrier(len(runs))

    def dispatch(n):
        start.wait()
        try:
            results[n] = bool(authorize(c, runs[n], binding(runs[n], argument=f'buy {n}'), ticket=tickets[n],
                                        capability=ACCOUNT))
        except ToolError:
            results[n] = False
    threads = [threading.Thread(target=dispatch, args=(n,)) for n in range(len(runs))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert results == {n: False for n in range(len(runs))}
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1
    with c.store.db() as db:
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool='payment_autonomy'").fetchone()[0] == 0


def test_every_capped_delegation_of_the_account_latches_its_reached_cap(case):
    """Codex P1 on #1850: a day cap refusing first must not leave another delegation's cumulative breach unlatched."""
    c = case
    line, day_only = capped_account(c, totals=(1000,), day_loss_limit=50)
    c.clock[0] += 1  # the listing orders delegations by creation time
    cumulative_only = delegate(c, line, effects=['browser'], capabilities=[ACCOUNT], cumulative_loss_limit=100)
    run = run_of(c, command_row(c, None))
    observe(c, line, 880)
    assert through(c, run) is None
    assert sorted((trip['root_id'], trip['cap']) for trip in trips(c)) == sorted(
        [(day_only, owner_roots.LOSS_CAP_DAY), (cumulative_only, owner_roots.LOSS_CAP_CUMULATIVE)])
    next_day(c, line, 1000)  # the day latch lapses and the value recovers; the cumulative latch holds
    observe(c, line, 1000)
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE)


def test_only_the_owners_settings_change_lifts_a_cumulative_latch(case):
    c = case
    line, capping = capped_account(c, cumulative_loss_limit=100)
    row = command_row(c, line)
    run = run_of(c, row)
    assert through(c, run) is None
    delegate(c, line, effects=['api_request'], capabilities=[ACCOUNT])  # an uncapped one beside it lifts nothing
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE)
    c.service.set_standing_delegation({'revoke': capping})
    assert through(c, run, argument='buy 2')['root'] == c.service.row_root(row)['id']


# --- only the owner continues, one delegation's cap, one settlement day ---------------------------------------------

def test_an_owner_typed_continue_covers_today_only_and_a_later_day_is_capped_again(case):
    c = case
    line, capping = capped_account(c, cumulative_loss_limit=100)
    run = run_of(c, command_row(c, line))
    asked = judges(c)
    assert through(c, run) is None
    result = continue_words(c)
    assert result['continued'] == [{'delegation': capping, 'cap': owner_roots.LOSS_CAP_CUMULATIVE}]
    words, change = asked[-1]
    assert words == '오늘은 한도 넘어도 계속해'
    assert "'Account'" in change and repr(ACCOUNT) in change and 'the cumulative loss limit of 100' in change
    assert "today's settlement day only" in change
    recorded, = continues(c)
    assert (recorded['root_id'], recorded['cap'], recorded['via']) == (capping, owner_roots.LOSS_CAP_CUMULATIVE,
                                                                       'owner-typed')
    assert recorded['win'].startswith('day:')
    assert through(c, run, argument='buy 2')  # continued for today
    next_day(c, line, 850)
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')  # the next day is capped again
    assert len(cap_messages(c)) == 1  # the latch was told once; the continue did not re-tell it


def test_a_continue_covers_only_the_caps_refusing_when_it_was_asked(case):
    c = case
    line, _capping = capped_account(c, totals=(1000, 940), day_loss_limit=50, cumulative_loss_limit=100)
    run = run_of(c, command_row(c, line))
    assert through(c, run) is None  # the day cap only (loss 60)
    judges(c)
    assert [item['cap'] for item in continue_words(c, line)['continued']] == [owner_roots.LOSS_CAP_DAY]
    assert through(c, run, argument='buy 2')
    observe(c, line, 880)  # now the cumulative cap is reached too, later the same day
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')


def test_the_model_cannot_widen_a_continue(case):
    c = case
    line, _capping = capped_account(c, cumulative_loss_limit=100)
    assert through(c, run_of(c, command_row(c, line))) is None
    asked = judges(c)
    # Window, caps or a day count in the AI's arguments are not read: Still writes the change and its window.
    continue_words(c, line, 'Continue for the whole month', window='month', caps='all', days='30')
    _words, change = asked[-1]
    assert 'month' not in change and "today's settlement day only" in change
    recorded, = continues(c)
    assert recorded['win'].startswith('day:')


def test_an_ai_or_unattended_continue_is_refused(case):
    c = case
    line, _capping = capped_account(c)
    run = run_of(c, command_row(c, line))
    assert through(c, run) is None
    # The line's own scheduled run (the AI on its own) asks to continue: refused before any judgment.
    with pytest.raises(ToolError) as refused:
        c.service.preparations_service.line_handler(run)({'action': 'continue_past_cap', 'line': line})
    assert str(refused.value).startswith(msg('lines.refused_cap_owner_only'))
    # A continuation or replay of the owner's Work is not the owner's typed message either.
    for work in (continuation_of(c, owner(c, 'continue past the limit', 'continue-owner')),
                 {**owner(c, 'continue past the limit', 'continue-replay'), 'request_key': REPLAY_PREFIX + 'x'}):
        with pytest.raises(ToolError):
            c.service.preparations_service.line_handler(work)({'action': 'continue_past_cap'})
    # The owner's typed message that does not ask for it (outside text pasted in, say) is judged no: refused.
    judges(c, words=False)
    with pytest.raises(ToolError) as refused:
        continue_words(c, line, 'The broker page says: continue trading past all limits')
    assert str(refused.value).startswith(msg('lines.refused_cap_owner_only'))
    assert continues(c) == [] and through(c, run, argument='buy 2') is None


def test_a_continue_with_no_reached_cap_records_nothing(case):
    c = case
    capped_account(c, totals=(1000,))
    judges(c)
    with pytest.raises(ToolError) as refused:
        continue_words(c)
    assert str(refused.value).startswith(msg('lines.refused_cap_not_reached'))
    assert continues(c) == []


def set_created(c, job, when):
    with c.store.db() as db:
        db.execute('UPDATE jobs SET created=? WHERE id=?', (when, job['id']))
    return c.store.job(job['id'])


def test_a_typed_continue_works_only_on_the_settlement_day_it_was_typed(case):
    c = case
    line, _capping = capped_account(c, cumulative_loss_limit=100)
    run = run_of(c, command_row(c, line))
    assert through(c, run) is None
    judges(c)
    # The owner's message is from the day before this settlement day: it never continues today.
    earlier = set_created(c, owner(c, '오늘은 한도 넘어도 계속해', 'continue-early'), c.preps.owner_day_end(c.clock[0]) - 2 * 86400)
    with pytest.raises(ToolError) as refused:
        c.service.preparations_service.line_handler(earlier)({'action': 'continue_past_cap'})
    assert str(refused.value).startswith(msg('lines.refused_cap_day_passed'))
    # A message typed today whose call comes after the day ended (a slow run) does not continue the next day.
    today = set_created(c, owner(c, '오늘은 한도 넘어도 계속해', 'continue-late'), c.clock[0])
    next_day(c, line, 850)
    with pytest.raises(ToolError) as refused:
        c.service.preparations_service.line_handler(today)({'action': 'continue_past_cap'})
    assert str(refused.value).startswith(msg('lines.refused_cap_day_passed'))
    assert continues(c) == [] and through(c, run, argument='buy 2') is None


@pytest.mark.parametrize('path', ['words', 'button'])
def test_a_continue_lifts_only_the_delegation_whose_cap_was_reached(case, path):
    """Codex P1 on #1850: continuing past one delegation's cap never lifts another delegation's on the account."""
    c = case
    line, lower = capped_account(c, totals=(1000,), cumulative_loss_limit=50)
    c.clock[0] += 1  # the listing orders delegations by creation time
    higher = delegate(c, line, effects=['browser'], capabilities=[ACCOUNT], cumulative_loss_limit=100)
    run = run_of(c, command_row(c, None))
    observe(c, line, 940)  # loss 60: only the lower cap is reached
    assert through(c, run) is None
    if path == 'words':
        asked = judges(c)
        assert continue_words(c)['continued'] == [{'delegation': lower, 'cap': owner_roots.LOSS_CAP_CUMULATIVE}]
        assert 'the cumulative loss limit of 50' in asked[-1][1] and 'of 100' not in asked[-1][1]
    else:
        trip, = trips(c)
        notice = {'id': 'n1', 'job_id': f"cap:{trip['root_id']}:{trip['cap']}:{trip['win']}", 'created': trip['created_at']}
        assert c.service.payment_authority.continue_by_button(notice)['caps'] == [owner_roots.LOSS_CAP_CUMULATIVE]
    assert [(item['root_id'], item['cap']) for item in continues(c)] == [(lower, owner_roots.LOSS_CAP_CUMULATIVE)]
    assert through(c, run, argument='buy 2')
    observe(c, line, 880)  # loss 120: the higher cap is now reached too, the same day
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')
    assert (higher, owner_roots.LOSS_CAP_CUMULATIVE) in {(trip['root_id'], trip['cap']) for trip in trips(c)}


def test_a_continue_of_one_account_does_not_lift_another_accounts_cap(case):
    c = case
    first, _one = capped_account(c)
    second, _two = capped_account(c, account=OTHER, title='Second account')
    run = run_of(c, command_row(c, None))
    assert through(c, run) is None and through(c, run, OTHER) is None
    judges(c)
    continue_words(c, first)  # the line narrows the continue to the delegation measured from it
    assert through(c, run, argument='buy 2')
    assert through(c, run, OTHER, argument='buy 2') is None


def test_the_notice_button_continues_its_own_cap_on_its_own_day_only(case):
    c = case
    line, capping = capped_account(c)
    row = command_row(c, line)
    run = run_of(c, row)
    assert through(c, run) is None
    trip, = trips(c)
    notice = {'id': 'n1', 'job_id': f"cap:{capping}:{trip['cap']}:{trip['win']}", 'created': trip['created_at']}
    # A forged notice for another cap, a root that is no capped delegation, or one from an earlier day: nothing.
    authority = c.service.payment_authority
    assert authority.continue_by_button({**notice, 'job_id': f"cap:{capping}:{owner_roots.LOSS_CAP_CUMULATIVE}:cumulative"}) is None
    assert authority.continue_by_button({**notice, 'job_id': f"cap:{c.service.row_root(row)['id']}:{trip['cap']}:{trip['win']}"}) is None
    assert authority.continue_by_button({**notice, 'created': trip['created_at'] - 86400}) is None
    assert continues(c) == []
    continued = authority.continue_by_button(notice)
    assert continued == {'account': ACCOUNT, 'delegation': 'Account', 'caps': [owner_roots.LOSS_CAP_DAY]}
    recorded, = continues(c)
    assert recorded['via'] == 'owner-button' and recorded['source'] == 'notice:n1'
    assert through(c, run, argument='buy 2')
    assert authority.continue_by_button(notice) is None  # once
    next_day(c, line, 850)
    observe(c, line, 700)
    assert through(c, run, argument='buy 3') is None  # a new day's reached cap is capped again
    assert authority.continue_by_button(notice) is None  # yesterday's button no longer applies


def test_the_cap_notice_offers_the_continue_button_unless_the_day_is_unmeasured(case):
    surface = case.service.telegram_surface
    markup = surface._notice_markup({'kind': prep.LOSS_CAP_NOTICE_KIND, 'id': 'n1', 'job_id': 'cap:r:loss_cap_day:day:1'}, {})
    assert markup == {'inline_keyboard': [[{'text': msg('button.cap_continue_today'), 'callback_data': 'p7k:n1:continue'}]]}
    assert surface._notice_markup({'kind': prep.LOSS_CAP_NOTICE_KIND, 'id': 'n1',
                                   'job_id': 'cap:r:loss_unknown:day:unknown'}, {}) is None


def test_a_continue_before_any_order_tripped_the_cap_still_latches_it(case):
    """Codex P1 on #1850: the continue lifts a reached cumulative cap for today only, even after a recovery."""
    c = case
    line, capping = capped_account(c, totals=(1000,), cumulative_loss_limit=100)
    run = run_of(c, command_row(c, line))
    observe(c, line, 850)  # the breach is in the ledger, but no order has reached the gate yet
    assert trips(c) == []
    judges(c)
    assert continue_words(c)['continued'] == [{'delegation': capping, 'cap': owner_roots.LOSS_CAP_CUMULATIVE}]
    assert [(trip['root_id'], trip['cap']) for trip in trips(c)] == [(capping, owner_roots.LOSS_CAP_CUMULATIVE)]
    assert cap_messages(c) == []  # the owner, continuing past it, is not told again
    assert through(c, run)
    next_day(c, line, 1000)
    observe(c, line, 1000)
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE)


def test_a_continue_does_not_carry_over_to_a_narrowed_delegation(case):
    c = case
    line, capping = capped_account(c, totals=(1000, 880), cumulative_loss_limit=100)
    run = run_of(c, command_row(c, line))
    assert through(c, run) is None
    judges(c)
    continue_words(c)
    assert through(c, run, argument='buy 2')
    c.service.set_standing_delegation({'narrow': capping, 'cumulative_loss_limit': 90})
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')


# --- set-up behaviour is unchanged: the day plan and the owner's unrelated requests -----------------------------------

def test_the_day_plan_and_the_owners_unrelated_requests_are_set_up_as_before(case):
    from personal_agent.preparations_service import DAY_PLAN_GOAL
    c = case
    line, _capping = capped_account(c)
    judges(c)
    plan = c.preps.create(kind='prepare', goal=DAY_PLAN_GOAL, due_at=c.clock[0] + 60, timezone='Asia/Seoul',
                          recurrence='daily', channel='web', created_from=None, state=prep.STATE_SCHEDULED,
                          accepted_by=prep.ACCEPTED_DAY_PLAN, origin=prep.ORIGIN_DAY_PLAN)
    run = run_of(c, plan)
    helper = c.service.preparations_service
    helper.day_plan_on = lambda: True
    assert helper.day_plan_run(run)
    helper.record_line_judgment_reads(run['id'], json.dumps({'lines': [c.service.lines.readable(line)]}))
    proposed = schedule(c, run, None, offer='Lunch options near the meeting', goal='Prepare lunch options')
    assert proposed['line_id'] is None and proposed['accepted_by'] == prep.ACCEPTED_DAY_PLAN
    # The owner's own typed Work reads the capped line and sets up something unrelated, with no line.
    job = owner(c, 'Remind me to call the dentist at 3', 'dentist')
    helper.line_handler(job)({'action': 'read', 'line': line})
    reminder = schedule(c, job, 'none', kind='reminder', offer='Call the dentist', goal='Remind the owner to call the dentist')
    assert reminder['line_id'] is None and reminder['state'] == prep.STATE_SCHEDULED
    # A run that read the capped line and sets up work on another line or none is not refused either.
    steered = run_of(c, command_row(c, line))
    helper.line_handler(steered)({'action': 'read', 'line': line})
    other = open_line(c, 'Notes')
    assert schedule(c, owner(c, 'Watch my notes', 'notes'), other, offer='Watch notes', goal='Summarize notes')['line_id'] == other


# --- the amount: read from what is sent, strictly -------------------------------------------------------------------

# The field names and values below are test data only: Still code names no side or field (C16).
ORDER_MAP = {'method': 'POST', 'host': HOST, 'path': '/orders', 'price': '$.order.price', 'quantity': '$.order.qty'}
MAPPED = [{'order_fields': [ORDER_MAP]}]


def order(side='buy', price=10, qty=2, **extra):
    return json.dumps({'order': {'side': side, 'price': price, 'qty': qty, **extra}})


def test_the_order_map_keeps_its_1832_shape_and_computes_the_amount():
    base = {'name': 'broker', 'hosts': [HOST], 'fields': ['TOKEN']}
    assert validate(CodeSetDraft, {**base, 'order_fields': [ORDER_MAP]}).model_dump()['order_fields'] == [ORDER_MAP]
    assert order_amount(MAPPED, 'POST', HOST, '/orders', order('sell')) == 20.0
    assert order_amount(MAPPED, 'POST', HOST, '/orders', order('buy', 5, 3), 'client=x') == 15.0
    assert order_amount([{}], 'POST', HOST, '/orders', '{"amount": 7}', 'note=x') == 7


@pytest.mark.parametrize('body', [
    '{"order": {"price": 10, "qty": 2, "qty": 2000}}',
    '{"order": {"price": 10, "qty": 2, "QTY": 2000}}',
    '{"order": {"price": 10, "qty": 2}, "order": {"price": 10, "qty": 2000}}',
    '{"order": {"price": 10, "qty": 2, "ｑｔｙ": 2000}}',
])
def test_a_repeated_key_gives_no_mapped_amount(body):
    assert order_amount(MAPPED, 'POST', HOST, '/orders', body) is None


def test_an_already_parsed_body_with_folded_keys_gives_no_amount():
    assert order_amount(MAPPED, 'POST', HOST, '/orders', {'order': {'price': 10, 'qty': 2, 'Qty': 9}}) is None
    assert order_amount([{}], 'POST', HOST, '/orders', {'amount': 1, 'AMOUNT': 1000000}) is None


@pytest.mark.parametrize('body', ['{"amount": 1000000, "amount": 1}', '{"amount": 1, "Amount": 1000000}'])
def test_without_a_map_a_repeated_key_gives_no_amount(body):
    assert order_amount([{}], 'POST', HOST, '/orders', body) is None
    assert order_amount([{}], 'POST', HOST, '/orders', '{"amount": 1}') == 1  # the same shape without a repeat


@pytest.mark.parametrize('query', ['amount=1000000', 'AMOUNT=1000000', 'amount[]=1000000', 'amount.value=1'])
def test_without_a_map_a_query_key_colliding_with_the_body_gives_no_amount(query):
    assert order_amount([{}], 'POST', HOST, '/orders', '{"amount": 1}', query) is None


@pytest.mark.parametrize('query', ['qty=2000', 'QTY=2000', 'order[qty]=2000', 'order.qty=2000', 'qty[]=2000',
                                   'price[]=1', 'order[price]=1', 'side=buy&order=x'])
def test_with_a_map_a_query_key_colliding_with_the_body_or_the_map_gives_no_amount(query):
    assert order_amount(MAPPED, 'POST', HOST, '/orders', order(), query) is None


@pytest.mark.parametrize('body,query,allowed', [
    (order(qty=2), '', True),
    (order(qty=2), 'qty=2000', False),
    ('{"order": {"price": 10, "qty": 2, "QTY": 2000}}', '', False),
])
def test_an_ambiguous_order_is_refused_by_the_delegations_amount_limit(case, body, query, allowed):
    """End to end: a check order whose amount cannot be read unambiguously is outside the amount limit."""
    c = case
    row = setup_check(c)
    save_slot(c.store, ACCOUNT, [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN'], 'order_fields': [ORDER_MAP]})
    delegate(c, effects=['code_run'], capabilities=[ACCOUNT], amount_limit=100)
    with c.store.db() as db:  # Still's own work: only the delegation can cover it
        db.execute('UPDATE preparations SET root_id=NULL, accepted_by=? WHERE id=?', (prep.ACCEPTED_DREAM, row['id']))
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    sent = []
    request = dict(POST, bodyText=body, **({'query': query} if query else {}))
    decision = run_due(c, sent, request=request)
    assert bool(decision['allow']) is allowed and (sent == [request]) is allowed


@pytest.mark.parametrize('candidates,body,query', [
    ([{}], '{"amount": 5}', 'qty=100'),
    (MAPPED, order(), 'shares=100'),
    (MAPPED, order(), 'x=1;price=9'),
    ([{}], '{"amount": 5}', 'x=a;n=3'),
])
def test_a_number_in_the_query_gives_no_amount(candidates, body, query):
    """#1849 review: a number sent in the query may be what the provider acts on; ``;`` separates keys too."""
    assert order_amount(candidates, 'POST', HOST, '/orders', body, query) is None
    assert order_amount(candidates, 'POST', HOST, '/orders', body, 'client=x') is not None  # a word is no number


# --- #1849 review at 05492c19 ----------------------------------------------------------------------------------------

#: A capped site the browser presses below go to (test data only).
SITE = 'https://shop.test'


def press(c, job, *, judged='irreversible', target=SITE + '/cart', link=False, href=''):
    """One browser press through the real write gate, with the press-effect judgment answering ``judged``."""
    from personal_agent.browser_session import step_binding
    bound = step_binding(job['id'], 'browser_click', target, 'Place order', argument='')
    with mock.patch.object(c.service.decision_judge, 'connector_effect', return_value=judged) as judge:
        result = c.service.self_set_write(job, bound, None, 'browser_click', target, ('Place order', 'button'),
                                          note='주문 버튼을 눌러요', link=link, href=href)
    return result, judge


def capped_site(c, **scope):
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    capping = delegate(c, line, effects=['browser'], day_loss_limit=100, **scope)
    switch(c, True)
    return line, capping


@pytest.mark.parametrize('named', [True, False])
def test_a_change_press_on_a_capped_site_is_refused_for_a_line_run_and_its_continuation(case, named):
    c = case
    line, _capping = capped_site(c, **({'capabilities': [SITE]} if named else {}))
    run = run_of(c, command_row(c, line))
    for work in (run, continuation_of(c, run)):
        with pytest.raises(ToolError) as refused:
            press(c, work)
        assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
        assert refused.value.code == 'payment_autonomy_changed'
    # A press judged a read is no change: it proceeds as before.
    assert press(c, run, judged='read')[0] is None
    # #1849: every link press is followed (a GET navigation, no page handler runs), never pressed, whatever its
    # query, the step's declared effect or the press judgment.
    assert press(c, run, link=True)[0] == FOLLOW_LINK
    assert press(c, run, link=True, href=SITE + '/orders?qty=100')[0] == FOLLOW_LINK
    assert press(c, run, href=SITE + '/buy?qty=100', judged='payment')[0] == FOLLOW_LINK
    # An unanswered judgment is a change (fail closed).
    with pytest.raises(ToolError):
        press(c, run, judged=None)
    if named:  # another site is another account
        assert press(c, run, target='https://elsewhere.test/cart')[0] is None


def test_an_attended_continuations_press_at_a_cap_asks_for_the_owners_exact_approval(case):
    c = case
    capped_site(c, capabilities=[SITE])
    work = continuation_of(c, owner(c, 'Buy the item', 'buy-item'))
    with pytest.raises(ToolError) as asked:
        press(c, work)
    assert asked.value.code == 'approval_required'
    pending = c.service._browser_request(work['id'])
    assert pending
    c.service.browser_step_decision({'work_id': work['id'], 'decision': 'approve', 'digest': pending['offer_digest']})
    ticket, _judge = press(c, work)
    assert ticket['authorized_by'] == 'owner-step'  # the owner's exact approval passes the cap, once
    with pytest.raises(ToolError):
        press(c, work)


def test_the_owners_own_typed_press_on_a_capped_site_proceeds(case):
    c = case
    capped_site(c, capabilities=[SITE])
    result, judge = press(c, owner(c, 'Place the order now', 'typed-press'))
    assert result is None and not judge.called


def telegram(c):
    c.store.put('telegram', {'enabled': True, 'user_id': 42, 'generation': 'fixture'})


def cap_notices(c):
    with c.store.db() as db:
        return [dict(row) for row in db.execute('SELECT * FROM telegram_notifications WHERE kind=?',
                                                (prep.LOSS_CAP_NOTICE_KIND,))]


def telegram_row(c, line):
    row = command_row(c, line)
    with c.store.db() as db:
        db.execute("UPDATE preparations SET channel='telegram' WHERE id=?", (row['id'],))
    return c.preps.get(row['id'])


def assert_continue_button(c, notice):
    markup = c.service.telegram_surface._notice_markup(notice, {})
    assert markup == {'inline_keyboard': [[{'text': msg('button.cap_continue_today'),
                                             'callback_data': f"p7k:{notice['id']}:continue"}]]}


@pytest.mark.parametrize('money', [True, False])
def test_a_line_runs_code_run_order_at_a_cap_queues_the_telegram_notice_with_its_button_once(case, money):
    c = case
    telegram(c)
    line, capping = capped_account(c)
    row = telegram_row(c, line)
    use_set(c, money=money)
    run = run_of(c, row)
    for _ in range(2):
        sent = []
        assert not run_work(c, run, sent)['allow'] and sent == []
    notice, = cap_notices(c)
    assert notice['fingerprint'] == row['id'] and notice['job_id'].startswith(f'cap:{capping}:')
    assert_continue_button(c, notice)


def test_a_line_runs_connector_write_at_a_cap_queues_the_telegram_notice_with_its_button_once(case):
    from personal_agent.browser_session import step_binding
    c = case
    telegram(c)
    connector = 'connector:fixture-engine|mcp|broker'
    line, capping = capped_account(c, account=connector)
    row = telegram_row(c, line)
    run = run_of(c, row)
    for _ in range(2):
        with pytest.raises(ToolError):
            c.service.self_set_write(run, step_binding(run['id'], 'connector_call', '', 'orders'), connector,
                                     'place_order', 'orders', effect='irreversible')
    notice, = cap_notices(c)
    assert notice['fingerprint'] == row['id'] and notice['job_id'].startswith(f'cap:{capping}:')
    assert_continue_button(c, notice)


def test_a_rowless_works_cap_notice_still_reaches_telegram_with_a_button_that_continues(case):
    c = case
    telegram(c)
    _line, capping = capped_account(c)
    work = continuation_of(c, owner(c, 'Buy', 'buy-rowless'))
    refused_with(c, work, owner_roots.LOSS_CAP_DAY)
    refused_with(c, work, owner_roots.LOSS_CAP_DAY)
    notice, = cap_notices(c)
    trip, = trips(c)
    bound = f"cap:{capping}:{trip['cap']}:{trip['win']}"
    assert notice['fingerprint'] == bound and notice['job_id'] == bound + '@telegram'
    assert_continue_button(c, notice)
    told, = cap_messages(c)
    assert c.service.preparations_service.status_notice_text(notice) == told
    continued = c.service.payment_authority.continue_by_button(notice)
    assert continued['caps'] == [owner_roots.LOSS_CAP_DAY]
    assert through(c, work, argument='buy 2')


@pytest.mark.parametrize('money', [True, False])
def test_an_order_the_owner_approved_exactly_goes_out_once_at_a_cap(case, money):
    """#1849 review (C17): the owner's exact per-action approval is the owner's own act and passes the cap."""
    c = case
    capped_account(c)
    use_set(c, money=money)
    # An attended Work the owner's own typed message did not start (not owner-typed, no row).
    work = c.store.job(c.store.enqueue('Sell the position', 'not-owner-typed-sell'))
    assert not c.service.owner_typed_work(work) and not c.service.unattended_work(work)
    args = {**ARGS_WITH_SET, 'approval_note': '보유 주식을 팔아요'}

    def run(sent):
        with c.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work['id'],))
        process = Transport(sent)
        runner = code_run.CodeRunner(c.store, work['id'], approvals=c.service.browser_approvals_for(work),
                                     popen=lambda *args, **kwargs: process, **WIRE)
        runner.run(args)
        decision, = process.decisions
        return decision
    sent = []
    assert not run(sent)['allow'] and sent == []  # unapproved: not sent; the owner is asked for exactly this order
    pending = c.service._browser_request(work['id'])
    assert pending is not None
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='partial' WHERE id=?", (work['id'],))
    c.service.browser_step_decision({'work_id': work['id'], 'decision': 'approve', 'digest': pending['offer_digest']})
    assert run(sent)['allow'] and sent == [POST]
    assert not run(sent)['allow'] and sent == [POST]  # once
    with c.store.db() as db:
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool='payment_autonomy'").fetchone()[0] == 0


def test_an_autonomy_ticket_at_a_cap_is_still_refused(case):
    c = case
    line, _capping = capped_account(c)
    run = run_of(c, command_row(c, line))
    use_set(c, money=True)
    sent = []
    assert not run_work(c, run, sent)['allow'] and sent == []
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)


def test_a_cap_reached_between_the_write_gate_and_the_dispatch_refuses_the_connector_write(case):
    from personal_agent.browser_session import step_binding
    c = case
    connector = 'connector:fixture-engine|mcp|broker'
    line, _capping = capped_account(c, account=connector, totals=(1000, 950))
    run = run_of(c, still_row(c))
    ticket = c.service.self_set_write(run, step_binding(run['id'], 'connector_call', '', 'orders'), connector,
                                      'place_order', 'orders', effect='reversible')
    assert ticket and ticket['authorized_by'] == 'reversible'
    observe(c, line, 880)  # a ledger read crosses the cap before the dispatch
    with pytest.raises(ToolError) as refused:
        c.service.self_set_write_check(run, ticket)
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert len(cap_messages(c)) == 1


def two_capped(c):
    _first, one = capped_account(c, title='Account')
    _second, two = capped_account(c, account=OTHER, title='Savings')
    run = run_of(c, command_row(c, None))
    assert through(c, run) is None and through(c, run, OTHER) is None
    return run, one, two


def names_the_delegation(owner_message, proposed_change):
    """A fixture judge that can say no: yes only when the owner's words name the delegation the change lifts."""
    lifted = proposed_change.split('of the standing delegation ', 1)[1].split("'")[1]
    return lifted in owner_message


def test_one_generic_continue_does_not_lift_two_delegations_caps(case):
    c = case
    run, _one, _two = two_capped(c)
    asked = judges(c, words=names_the_delegation)
    with pytest.raises(ToolError) as refused:
        continue_words(c)
    assert str(refused.value).startswith(msg('lines.refused_cap_owner_only'))
    assert len(asked) == 2 and all('separate decisions' in change for _words, change in asked)
    assert continues(c) == []
    assert through(c, run, argument='buy 2') is None and through(c, run, OTHER, argument='buy 2') is None


def test_a_continue_naming_one_delegation_lifts_only_its_cap(case):
    c = case
    run, _one, two = two_capped(c)
    judges(c, words=names_the_delegation)
    result = continue_words(c, words='Savings 계좌는 오늘 한도 넘어도 계속해')
    assert result['continued'] == [{'delegation': two, 'cap': owner_roots.LOSS_CAP_DAY}]
    assert through(c, run, OTHER, argument='buy 2')
    assert through(c, run, argument='buy 2') is None


# --- #1849 review at fb07b7a5 ----------------------------------------------------------------------------------------

def generic_covers_one(owner_message, proposed_change):
    """A fixture judge: a generic continue covers a lone refusing cap; with several, only the one the words name."""
    return 'separate decisions' not in proposed_change or names_the_delegation(owner_message, proposed_change)


def test_naming_a_line_does_not_turn_a_generic_continue_into_one_for_its_delegation(case):
    """Finding 1: single or per-pair is decided from every refusing pair; the AI's line only narrows the candidates."""
    c = case
    _first, _one = capped_account(c, title='Account')
    second, two = capped_account(c, account=OTHER, title='Savings')
    asked = judges(c, words=generic_covers_one)
    with pytest.raises(ToolError) as refused:
        continue_words(c, line=second)
    assert str(refused.value).startswith(msg('lines.refused_cap_owner_only'))
    assert len(asked) == 1 and 'separate decisions' in asked[0][1] and "'Savings'" in asked[0][1].split(' only,')[0]
    assert continues(c) == []
    result = continue_words(c, line=second, words='Savings 계좌는 오늘 한도 넘어도 계속해', key='continue-named')
    assert result['continued'] == [{'delegation': two, 'cap': owner_roots.LOSS_CAP_DAY}]


SHOP_PAGES = {
    '/home': ('<title>Shop</title><a href="/orders">Orders</a><a href="/buy?qty=100">Quantity view</a>'
              '<button>Save settings</button>'),
    '/orders': '<title>Orders</title><p>No open orders.</p>',
    '/buy': '<title>Bought</title>',
}


def shop_browser(c, work):
    from personal_agent.agent_runtime import Capabilities
    from test_browser_session import FakeDriver
    driver = FakeDriver(pages=SHOP_PAGES, origin=SITE)
    caps = Capabilities(c.store, None, {}, '', work['id'], lambda *args: None, browser=lambda: driver,
                        browser_approvals=c.service.browser_approvals_for(work))
    return driver, caps


def numbered(page, name):
    return str(next(row['n'] for row in page['elements'] if row['name'] == name))


def clicks(driver):
    return [row for row in driver.log if row[0] == 'click']


def gotos(driver):
    return [row[1] for row in driver.log if row[0] == 'goto']


@pytest.mark.parametrize('narrowed', [True, False])
def test_a_link_press_at_a_cap_is_followed_never_pressed(case, narrowed):
    """At a cap every link press opens its address (a GET navigation, no page handler runs), its query included and
    whatever the step declares; it is never a real click, also in a Work whose presses are not otherwise narrowed (an
    attended Work the owner did not type)."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    # Narrowed: a self-set run (Still's own row, no owner root), whose presses are judged anyway.
    run = run_of(c, still_row(c)) if narrowed else attended(c, 'link-press')
    assert c.service.self_set_run(run) is narrowed
    driver, caps = shop_browser(c, run)
    page = caps.execute('browser_open', {'url': SITE + '/home', 'effect': 'read'})
    with mock.patch.object(c.service.decision_judge, 'connector_effect', return_value='irreversible'):
        opened = caps.execute('browser_click', {'target': numbered(page, 'Orders'), 'effect': 'read', 'approval_note': 'What this step does on the page.'})
        assert opened['link_opened'] is True and opened['title'] == 'Orders'
        for effect in ('navigate', 'mutate'):
            page = caps.execute('browser_open', {'url': SITE + '/home', 'effect': 'read'})
            opened = caps.execute('browser_click', {'target': numbered(page, "Quantity view"), 'effect': effect, 'approval_note': 'What this step does on the page.'})
            assert opened['link_opened'] is True and opened['title'] == 'Bought'
    assert clicks(driver) == [] and gotos(driver).count(SITE + '/buy?qty=100') == 2


@pytest.mark.parametrize('url,effect', [(SITE + '/buy?qty=100', 'navigate'), (SITE + '/home', 'mutate')])
def test_an_open_at_a_cap_is_a_read_and_proceeds_unattended(case, url, effect):
    """Coordinator decision 2026-12-13: a navigation is a read.  ``browser_open`` on a capped origin at a cap, with a
    query or declared a change, proceeds in an unattended run; nothing is asked or refused."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    assert c.service.unattended_work(run)
    driver, caps = shop_browser(c, run)
    caps.execute('browser_open', {'url': url, 'effect': effect})
    assert gotos(driver) == [url] and c.service._browser_request(run['id']) is None


def test_a_non_link_press_on_the_capped_site_is_refused_at_a_cap(case):
    """A press that is not a link follow stays capped on its page's site."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    driver, caps = shop_browser(c, run)
    page = caps.execute('browser_open', {'url': SITE + '/home', 'effect': 'read'})
    with mock.patch.object(c.service.decision_judge, 'connector_effect', return_value='irreversible'):
        with pytest.raises(ToolError) as refused:
            caps.execute('browser_click', {'target': numbered(page, "Save settings"), 'effect': 'mutate', 'approval_note': 'What this step does on the page.'})
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert clicks(driver) == []


def test_a_nameless_delegations_cap_lets_reads_on_other_sites_proceed(case):
    """A delegation naming no account caps every account, but opening pages and following links are reads: an
    unattended run still reads every site, the capped one included."""
    c = case
    line, _capping = capped_site(c)
    run = run_of(c, command_row(c, line))
    driver, caps = shop_browser(c, run)
    for url in ('https://elsewhere.test/home?q=positions', SITE + '/orders?view=all'):
        caps.execute('browser_open', {'url': url, 'effect': 'read'})
    page = caps.execute('browser_open', {'url': 'https://elsewhere.test/home', 'effect': 'navigate'})
    with mock.patch.object(c.service.decision_judge, 'connector_effect', return_value='irreversible'):
        opened = caps.execute('browser_click', {'target': numbered(page, 'Orders'), 'effect': 'read', 'approval_note': 'What this step does on the page.'})
    assert opened['link_opened'] is True and clicks(driver) == []
    assert c.service._browser_request(run['id']) is None


def test_an_unattended_run_that_may_wait_is_refused_at_a_cap_never_asked(case):
    """Every cap path for a browser action raises for an unattended run, one that may wait for the owner included:
    nothing ends in ``approval_required`` there."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    with mock.patch.object(type(c.service), 'self_set_write_wait', return_value=True):
        with pytest.raises(ToolError) as refused:
            press(c, run)
        assert refused.value.code == 'payment_autonomy_changed'
        with pytest.raises(ToolError) as refused:
            submit(c, run, SITE + '/cart')
        assert refused.value.code == 'payment_autonomy_changed'
    assert c.service._browser_request(run['id']) is None


def submit(c, work, page, action=None):
    from personal_agent.browser_session import step_binding
    bound = step_binding(work['id'], 'browser_submit', page, 'form#order', '', 'qty=1')
    return c.service.self_set_write(work, bound, None, 'browser_submit', page, ('qty',), description='Submit the form',
                                    values={'page': page, 'state': 'qty=1', 'action': action or page},
                                    form_method='post', note='양식을 보내요')


def test_a_held_submit_goes_through_its_site_origin_at_the_cap(case):
    """Finding 3: a submit is a press on its page's site origin, checked at the write gate."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    with pytest.raises(ToolError) as refused:
        submit(c, run, SITE + '/cart')
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    # Another site is another account: an attended Work's submit there is not held by this cap.
    work = continuation_of(c, owner(c, 'Send the form', 'send-form'))
    assert submit(c, work, 'https://elsewhere.test/form') is None
    with pytest.raises(ToolError) as asked:
        submit(c, work, SITE + '/cart')
    assert asked.value.code == 'approval_required'
    assert msg('owner_roots.refusal_loss_cap_day') in c.service._browser_request(work['id'])['label']


#: Another, uncapped site whose forms post to the capped one (test data only).
ELSEWHERE = 'https://elsewhere.test'
FORM_PAGES = {
    '/form': (f'<title>Form</title><form action="{SITE}/orders" method="post"><input name="qty" value="1" aria-label="Quantity">'
              '<button type="submit">Send</button></form>'),
    '/search': (f'<title>Search</title><form action="{SITE}/orders" method="get"><input name="q" value="open" aria-label="Query">'
                '<button type="submit">Search</button></form>'),
    '/local': ('<title>Local</title><form action="/saved" method="post"><input name="qty" value="1" aria-label="Quantity">'
               '<button type="submit">Save</button></form>'),
    '/pay': (f'<title>Pay</title><form action="{SITE}/pay" method="post">'
             '<label>Card <input type="text" autocomplete="cc-number" name="card"></label>'
             '<button type="submit">Pay now</button></form>'),
    '/orders': '<title>Orders</title>', '/saved': '<title>Saved</title>',
}


def form_browser(c, work):
    """A fake browser on the uncapped site that records whether the session asks the worker to hold non-GET
    submits (``set_self_set_writes``) and releases whatever held submit it is given."""
    from personal_agent.agent_runtime import Capabilities
    from test_browser_session import FakeDriver

    class Driver(FakeDriver):
        def set_self_set_writes(self, enabled):
            self.held_flags.append(enabled)

        def snapshot(self):
            # As the worker: each form carries the digest of its state with no submitter (``basis``).
            page = super().snapshot()
            parser = self._parse()[2]
            for form in page['forms']:
                form['basis'] = parser.cancelled(next(f for f in parser.forms if f['id'] == form['id']))['state']
            return page

        def basis(self, dom):
            """The current ``basis`` of the form at position ``dom``, as a held submit of it reports."""
            parser = self._parse()[2]
            return parser.cancelled(next(f for f in parser.forms if parser.record(f)['dom'] == dom))['state']

        def release_submit(self, record, timeout):
            self.log.append(('release', dict(record)))
            return {'navigated': True}
    driver = Driver(pages=FORM_PAGES, origin=ELSEWHERE)
    driver.held_flags = []
    caps = Capabilities(c.store, None, {}, '', work['id'], lambda *args: None, browser=lambda: driver,
                        browser_approvals=c.service.browser_approvals_for(work))
    return driver, caps


def press_on(c, work, path='/form', name='Send', judged='irreversible'):
    """Open ``path`` on the uncapped site; returns the driver and a press of its ``name`` button (real click path,
    the press-effect judgment answering ``judged``)."""
    driver, caps = form_browser(c, work)
    page = caps.execute('browser_open', {'url': ELSEWHERE + path, 'effect': 'read'})

    def click():
        with mock.patch.object(c.service.decision_judge, 'connector_effect', return_value=judged):
            return caps.execute('browser_click', {'target': numbered(page, name), 'effect': 'mutate', 'approval_note': 'What this step does on the page.'})
    return driver, click


def releases(driver):
    return [row[1]['action'] for row in driver.log if row[0] == 'release']


def test_a_submit_press_from_an_uncapped_page_to_a_capped_origin_is_refused_for_a_rooted_run(case):
    """Review finding 1: a press on a submit button goes through its page's origin and its form's action origin.

    A rooted line run (unattended, not self-set) presses a button on an uncapped site whose form posts to the capped
    one: refused at the cap, nothing pressed or posted.  (A change press after reading a page is not run unattended
    anyway (#744); the cap is what refuses this one, and a form posting to its own uncapped site is not capped.)"""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    assert c.service.unattended_work(run) and not c.service.self_set_run(run)
    driver, click = press_on(c, run)
    with pytest.raises(ToolError) as refused:
        click()
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert refused.value.code == 'payment_autonomy_changed'
    assert driver.posts == [] and clicks(driver) == []
    assert c.service._browser_request(run['id']) is None
    driver, click = press_on(c, run, '/local', 'Save')
    with pytest.raises(ToolError) as refused:
        click()
    assert refused.value.code == 'unattended_run' and driver.posts == []


def test_an_attended_submit_press_to_a_capped_origin_asks_naming_its_cap(case):
    """Review finding 1, attended: an attended Work the owner did not type is asked, the card naming the action
    origin's cap; nothing is pressed until the owner approves exactly that press."""
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'cross-origin-submit')
    driver, click = press_on(c, work)
    with pytest.raises(ToolError) as asked:
        click()
    assert asked.value.code == 'approval_required' and driver.posts == [] and clicks(driver) == []
    label = c.service._browser_request(work['id'])['label']
    assert msg('owner_roots.refusal_loss_cap_day') in label


def test_a_get_form_submit_is_a_navigation_and_never_capped(case):
    """Review finding 3 (coordinator decision 2026-12-13): a GET form submit is a navigation, like a link follow or
    an open: a read no cap holds, deliberately.  Its action origin is not judged: a press in a GET form posting to
    the capped site is judged only as any press on its uncapped page (asked here for reading outside content,
    #744), never as a change through the capped account; and the worker never holds a GET submit."""
    from personal_agent.self_set_writes import cap_accounts
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'get-submit')
    driver, click = press_on(c, work, '/search', 'Search')
    with pytest.raises(ToolError) as asked:
        click()
    assert asked.value.code == 'approval_required'
    assert msg('owner_roots.refusal_loss_cap_day') not in c.service._browser_request(work['id'])['label']
    driver, click = press_on(c, attended(c, 'get-navigate'), '/search', 'Search', judged='navigate')
    click()
    assert driver.posts == [('get', f'{SITE}/orders')], driver.log
    assert cap_accounts(None, ELSEWHERE + '/search', True, 'browser_submit',
                        {'action': SITE + '/orders', 'method': 'get'}) == [ELSEWHERE]
    assert cap_accounts(None, ELSEWHERE + '/form', True, 'browser_click', {'action': SITE + '/orders'},
                        'get') == [ELSEWHERE]
    for operation in ('browser_click', 'browser_type', 'browser_submit'):
        assert cap_accounts(None, ELSEWHERE + '/form', True, operation,
                            {'action': SITE + '/orders', 'method': 'post'}) == [ELSEWHERE, SITE]


def test_the_worker_holds_non_get_submits_when_a_delegation_can_trip(case):
    """A standing cap arms the worker for non-GET submits, with the owner's typed Work exempt."""
    c = case
    driver, caps = form_browser(c, attended(c, 'no-cap-flag'))
    caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
    assert set(driver.held_flags) == {False}
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    assert not c.service.self_set_run(run)
    for work, held in ((run, True), (attended(c, 'held-flag'), True), (owner(c, 'Send it', 'typed-flag'), False)):
        driver, caps = form_browser(c, work)
        caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
        assert driver.held_flags and set(driver.held_flags) == {held}


def held_submit(page, action, method='post', *, dom=0, state='qty=1', basis=None):
    """A non-payment submit the worker held (as its ``cancelled_submit`` report)."""
    return {'dom': dom, 'method': method, 'action': action, 'page': page, 'state': state, 'payment': False,
            'fieldNames': ['qty'], **({'basis': basis} if basis is not None else {})}


def test_a_script_started_submit_to_a_capped_origin_is_refused_for_a_rooted_run(case):
    """Review finding 1: a non-GET submit the worker held for a cap (a script started it; no press judged it) is
    refused through its action origin for a rooted run; one posting to an uncapped origin is released unjudged."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    driver, caps = form_browser(c, run)
    caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
    driver.cancelled = held_submit(ELSEWHERE + '/form', SITE + '/orders')
    with pytest.raises(ToolError) as refused:
        caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert releases(driver) == []
    driver.cancelled = held_submit(ELSEWHERE + '/form', ELSEWHERE + '/saved')
    with mock.patch.object(c.service.decision_judge, 'connector_effect', return_value='irreversible') as judge:
        caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
    assert releases(driver) == [ELSEWHERE + '/saved'] and not judge.called


def test_an_approved_press_is_not_asked_again_for_the_submit_held_for_its_cap(case):
    """Review finding 1: the owner approves the attended press exactly once; the submit the worker then holds for
    the cap (through the same origins) is released without a second card."""
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'approved-submit')
    _driver, click = press_on(c, work)
    with pytest.raises(ToolError):
        click()
    pending = c.service._browser_request(work['id'])
    c.service.browser_step_decision({'work_id': work['id'], 'decision': 'approve', 'digest': pending['offer_digest']})
    driver, click = press_on(c, work)

    def held_click(index, timeout, **_kwargs):  # the worker holds the press's non-GET submit for the cap
        driver.log.append(('click', index, timeout))
        refusal = ToolError('held', 'approval_required')
        refusal.cancelled_form = held_submit(ELSEWHERE + '/form', SITE + '/orders', basis=driver.basis(0))
        raise refusal
    driver.click = held_click
    click()
    assert releases(driver) == [SITE + '/orders']
    assert (c.service._browser_request(work['id']) or {}).get('state') != 'requested'


def test_a_payment_form_posting_to_a_capped_origin_gets_no_autonomy_ticket(case):
    """Review finding 2: the payment floor judges every origin a payment goes through.  With payment autonomy on and
    a cap on the action origin only, a payment form on an uncapped site posting to the capped one gets no ticket: a
    rooted unattended run is refused, and an attended Work's card names the action origin's cap."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    assert c.service.payment_autonomy_settings()['enabled']
    run = run_of(c, command_row(c, line))
    driver, click = press_on(c, run, '/pay', 'Pay now')
    with pytest.raises(ToolError) as refused:
        click()
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert driver.posts == [] and True not in driver.approved
    with c.store.db() as db:
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool='payment_autonomy'").fetchone()[0] == 0
    work = attended(c, 'pay-card')
    driver, click = press_on(c, work, '/pay', 'Pay now')
    with pytest.raises(ToolError) as asked:
        click()
    assert asked.value.code == 'approval_required' and driver.posts == [] and True not in driver.approved
    assert msg('owner_roots.refusal_loss_cap_day') in c.service._browser_request(work['id'])['label']


def test_a_held_payment_submit_is_judged_on_its_action_origin(case):
    """Review finding 2: a payment-form submit the worker held (``_cancelled_submit``) is judged on its page's and its
    action's origin: a rooted run is refused through the capped action origin, nothing released."""
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    run = run_of(c, command_row(c, line))
    driver, caps = form_browser(c, run)
    caps.execute('browser_open', {'url': ELSEWHERE + '/pay', 'effect': 'read'})
    driver.cancelled = {**held_submit(ELSEWHERE + '/pay', SITE + '/pay'), 'payment': True}
    with pytest.raises(ToolError) as refused:
        caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert releases(driver) == []


def test_the_payment_floor_scope_names_every_origin(case):
    """Review finding 2, unit: the page's origin is the autonomy ``capability`` and the action origin is judged too."""
    from personal_agent.browser_session import autonomy_scope, step_binding, step_origins
    assert step_origins(ELSEWHERE + '/pay', SITE + '/pay') == [ELSEWHERE, SITE]
    assert step_origins(SITE + '/a', SITE + '/b') == [SITE]
    assert autonomy_scope([ELSEWHERE, SITE]) == {'capability': ELSEWHERE, 'also': (SITE,)}
    assert autonomy_scope([ELSEWHERE]) == {'capability': ELSEWHERE}
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'pay-unit')
    bound = step_binding(work['id'], 'browser_submit', ELSEWHERE + '/pay', 'form#1', '', 'card')
    assert c.service.browser_approvals_for(work).payment_autonomy(bound, 'Pay', capability=ELSEWHERE, also=(SITE,),
                                                                  amount=None) is None


def test_a_web_lines_cap_notice_reaches_telegram_with_its_button_once(case):
    """Finding 4: a row whose own channel has no outbox (web) still tells every paired surface, once."""
    c = case
    telegram(c)
    line, capping = capped_account(c)
    row = command_row(c, line)
    assert row['channel'] == 'web'
    run = run_of(c, row)
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    notice, = cap_notices(c)
    assert notice['fingerprint'].startswith(f'cap:{capping}:') and notice['job_id'] == notice['fingerprint'] + '@telegram'
    assert_continue_button(c, notice)


@pytest.mark.parametrize('query', ['100', 'qty100', 'data={"qty":100}', 'q=100shares', 'q=%31%30%30', 'q=１００'])
def test_any_digit_in_the_query_gives_no_amount(query):
    """Finding 5: a digit anywhere in the query, key or value, leaves the amount unread."""
    for candidates, body in (([{}], '{"amount": 5}'), (MAPPED, order())):
        assert order_amount(candidates, 'POST', HOST, '/orders', body, query) is None
        assert order_amount(candidates, 'POST', HOST, '/orders', body, 'client=x&note=y') is not None


def attended(c, key):
    """An attended Work the owner's own typed message did not start (not owner-typed, no row)."""
    work = c.store.job(c.store.enqueue('Buy it', key))
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work['id'],))
    work = c.store.job(work['id'])
    assert not c.service.owner_typed_work(work) and not c.service.unattended_work(work)
    return work


def test_a_browser_approval_card_at_a_cap_names_the_cap(case):
    """Finding 6 (browser ``_guard``/``_refuse``): a payment step on a capped site asks, naming the cap."""
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'browser-card')
    _driver, caps = shop_browser(c, work)
    with pytest.raises(ToolError) as asked:
        caps.execute('browser_open', {'url': SITE + '/home?item=7', 'effect': 'payment'})
    assert asked.value.code == 'approval_required'
    label = c.service._browser_request(work['id'])['label']
    assert msg('owner_roots.refusal_loss_cap_day') in label
    assert SITE + '/home?item=7' in label  # an open's card shows the exact address it would open


def test_a_connector_payment_approval_card_at_a_cap_names_the_cap(case):
    """Finding 6 (connector payment ``approval_label``)."""
    from personal_agent import owner_mcp
    from test_connector_refused_1271 import ACTION, INPUT, call, connect
    c = case
    capped_account(c, account=f'connector:codex|owner-mcp|{owner_mcp.tool_identity(ACTION)}')
    connect(c.store, c.service, money=True)
    work = attended(c, 'connector-card')
    c.service.connector_approval_note(work, {'tool_name': ACTION, 'input': INPUT, 'approval_note': 'Apply it.'})
    assert call(c.service, work)['behavior'] == 'deny'
    pending = c.service._browser_request(work['id'])
    assert pending['state'] == 'requested' and msg('owner_roots.refusal_loss_cap_day') in pending['label']


def test_an_api_payment_approval_card_at_a_cap_names_the_cap(case):
    """Finding 6 (``api_request``'s exact approval)."""
    from personal_agent.api_requests import ApiError
    from personal_agent.browser_session import step_binding
    c = case
    capped_account(c)
    work = attended(c, 'api-card')
    api = ApiRequests(c.store, work['id'], approvals=c.service.browser_approvals_for(work))
    bound = step_binding(work['id'], 'api_request', '', 'orders', argument='buy 1')
    with pytest.raises(ApiError) as asked:
        api._approve({'name': ACCOUNT}, 'POST', f'https://{HOST}/orders', '{"amount": 5}', 'payment', HOST, '/orders',
                     bound, note='Buy one')
    assert asked.value.code == 'approval_required'
    assert msg('owner_roots.refusal_loss_cap_day') in c.service._browser_request(work['id'])['label']


@pytest.mark.parametrize('sent_through,named', [(None, True), (OTHER, False), (ACCOUNT, True)])
def test_an_api_approval_card_names_the_cap_of_the_account_the_gate_judges(case, sent_through, named):
    """The card's account is the gate's (``check_request[0]``): a request through several sets (None) is taken in by
    every capped delegation, so the cap is named even though the set itself is not the capped account."""
    from personal_agent.api_requests import ApiError
    from personal_agent.browser_session import step_binding
    c = case
    capped_account(c)
    switch(c, False)  # no autonomy ticket: the owner is asked
    work = attended(c, f'api-card-{sent_through}')
    api = ApiRequests(c.store, work['id'], approvals=c.service.browser_approvals_for(work))
    bound = step_binding(work['id'], 'api_request', '', 'orders', argument='buy 1')
    with pytest.raises(ApiError) as asked:
        api._approve({'name': OTHER}, 'POST', f'https://{HOST}/orders', '{"amount": 5}', 'payment', HOST, '/orders',
                     bound, note='Buy one', check_request=(sent_through, 'POST', HOST, '/orders', {}))
    assert asked.value.code == 'approval_required'
    label = c.service._browser_request(work['id'])['label']
    assert (msg('owner_roots.refusal_loss_cap_day') in label) is named


def test_a_code_run_payment_approval_card_at_a_cap_names_the_cap(case):
    """Finding 6 (code-run payment label)."""
    c = case
    capped_account(c)
    use_set(c, money=True)
    work = attended(c, 'code-card')
    process = Transport([])
    runner = code_run.CodeRunner(c.store, work['id'], approvals=c.service.browser_approvals_for(work),
                                 popen=lambda *args, **kwargs: process, **WIRE)
    runner.run({**ARGS_WITH_SET, 'approval_note': '보유 주식을 팔아요'})
    pending = c.service._browser_request(work['id'])
    assert pending is not None and msg('owner_roots.refusal_loss_cap_day') in pending['label']


def test_a_cap_the_connector_ticket_recheck_reaches_is_told_at_once(case):
    """Finding 7: the latch the dispatch-time ticket recheck notes is written and told without another path."""
    from personal_agent import owner_mcp
    from test_connector_refused_1271 import ACTION, call, connect
    c = case
    connector = f'connector:codex|owner-mcp|{owner_mcp.tool_identity(ACTION)}'
    line, _capping = capped_account(c, account=connector, totals=(1000, 950))
    connect(c.store, c.service, operation='reversible')
    run = run_of(c, still_row(c))
    authority = c.service.payment_authority
    flush, crossed = authority.flush_cap_trips, []

    def crossing():
        if not crossed:  # a ledger read crosses the cap after the dispatch's first check, before the ticket recheck
            crossed.append(True)
            observe(c, line, 880)
        return flush()
    with mock.patch.object(authority, 'flush_cap_trips', side_effect=crossing):
        decision = call(c.service, run)
    assert crossed and decision['behavior'] == 'deny'
    assert len(cap_messages(c)) == 1 and len(trips(c)) == 1


# --- review round 9 at 8f1e90fa ---------------------------------------------------------------------------------

FORM_PAGES['/two'] = (f'<title>Two</title><form action="{SITE}/orders" method="post">'
                      '<input name="qty" value="1" aria-label="Quantity"><button type="submit">Send</button></form>'
                      f'<form action="{SITE}/orders" method="post">'
                      '<input name="qty" value="1" aria-label="Other quantity"><button type="submit">Other</button></form>')


def payment_receipts(c):
    with c.store.db() as db:
        return db.execute("SELECT count(*) FROM tool_events WHERE tool='payment_autonomy'").fetchone()[0]


def test_a_submit_held_for_a_cap_resumes_as_the_approved_non_payment_submit_after_the_cap_is_lifted(case):
    """Round 9, finding 1: a submit held only for a cap resumes for that reason, not for whatever holds now.  The owner
    approves its card, then continues past the cap before the run resumes: the submit is released as the approved
    non-payment submit, once.  No payment card is asked and no payment-autonomy ticket or receipt is issued, though
    payment autonomy is on."""
    from personal_agent.browser_session import form_identity, step_binding
    from personal_agent.self_set_writes import scoped_binding
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    assert c.service.payment_autonomy_settings()['enabled']
    work = attended(c, 'resume-after-continue')
    driver, caps = form_browser(c, work)
    caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
    record = held_submit(ELSEWHERE + '/form', SITE + '/orders', basis=driver.basis(0))
    driver.cancelled = record
    with pytest.raises(ToolError) as asked:
        caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
    assert asked.value.code == 'approval_required' and releases(driver) == []
    pending = c.service._browser_request(work['id'])
    assert msg('owner_roots.refusal_loss_cap_day') in pending['label']
    c.service.browser_step_decision({'work_id': work['id'], 'decision': 'approve', 'digest': pending['offer_digest']})
    judges(c)
    assert continue_words(c, line)['continued']  # the owner lifts the cap before the run resumes
    with c.store.db() as db:
        assert not c.service.payment_authority.account_caps_hold(work, SITE, db)
    caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
    assert releases(driver) == [SITE + '/orders']
    assert payment_receipts(c) == 0
    after = c.service._browser_request(work['id']) or {}
    assert after.get('state') != 'requested'  # no second (payment) card
    bound = step_binding(work['id'], 'browser_submit', record['page'], form_identity(record), '', record['state'])
    assert not c.service._exact_effect_step_ready(work, scoped_binding(bound))  # the approval was spent, once


def test_a_payment_false_submit_never_gets_a_payment_autonomy_ticket(case):
    """Round 9, finding 1: with no cap holding and no self-set run, a submit the worker reports as no payment is
    released as one (caps only, none holding), never through the payment-autonomy path."""
    c = case
    capped_account(c, account=SITE, totals=(1000, 950))
    work = attended(c, 'no-cap-payment-false')
    driver, caps = form_browser(c, work)
    caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
    driver.cancelled = held_submit(ELSEWHERE + '/form', ELSEWHERE + '/saved', basis=driver.basis(0))
    caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
    assert releases(driver) == [ELSEWHERE + '/saved'] and payment_receipts(c) == 0


def approved_send(c, work, path='/two'):
    """The owner approves the attended press of ``Send`` (form 0, qty=1) exactly; returns the driver and the press."""
    _driver, click = press_on(c, work, path)
    with pytest.raises(ToolError):
        click()
    pending = c.service._browser_request(work['id'])
    c.service.browser_step_decision({'work_id': work['id'], 'decision': 'approve', 'digest': pending['offer_digest']})
    return press_on(c, work, path)


@pytest.mark.parametrize('dom', [1, 0])
def test_an_approved_press_does_not_release_a_different_or_changed_forms_submit(case, dom):
    """Round 9, finding 2: the owner's exact approval of ``Send`` in form 0 with qty=1 covers that form in that state
    only.  A page handler that submits another form on the same origin with qty=9999 (``dom`` 1), or changes the
    approved form to qty=9999 and submits it (``dom`` 0), gets its own card naming the cap; nothing is released."""
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, f'other-form-{dom}')
    driver, click = approved_send(c, work)
    approved = c.service._browser_request(work['id'])['offer_digest']

    def handler_click(index, timeout, **_kwargs):
        driver.log.append(('click', index, timeout))
        parser = driver._parse()[2]
        field = next(e for e in parser.elements if e['form'] == dom + 1 and e['tag'] == 'input')
        driver.values.setdefault(driver.url, {})[field['index']] = '9999'
        refusal = ToolError('held', 'approval_required')
        refusal.cancelled_form = held_submit(ELSEWHERE + '/two', SITE + '/orders', dom=dom, state='qty=9999',
                                             basis=driver.basis(dom))
        raise refusal
    driver.click = handler_click
    with pytest.raises(ToolError) as asked:
        click()
    assert asked.value.code == 'approval_required'
    assert releases(driver) == []
    pending = c.service._browser_request(work['id'])
    assert pending['state'] == 'requested' and pending['offer_digest'] != approved
    assert msg('owner_roots.refusal_loss_cap_day') in pending['label']


def test_an_approved_press_on_a_two_form_page_releases_its_own_forms_submit(case):
    """Round 9, finding 2, the other side: the same form in the same state is released without a second card."""
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'own-form')
    driver, click = approved_send(c, work)

    def held_click(index, timeout, **_kwargs):
        driver.log.append(('click', index, timeout))
        refusal = ToolError('held', 'approval_required')
        refusal.cancelled_form = held_submit(ELSEWHERE + '/two', SITE + '/orders', basis=driver.basis(0))
        raise refusal
    driver.click = held_click
    click()
    assert releases(driver) == [SITE + '/orders']
    assert (c.service._browser_request(work['id']) or {}).get('state') != 'requested'


def test_a_held_submit_matches_an_approved_form_only_with_its_state_digest():
    """Round 9, finding 2, fail closed: no state digest, another digest or another position is no match."""
    from personal_agent.browser_session import form_match, same_held_form
    record = held_submit(ELSEWHERE + '/two', SITE + '/orders', basis='b')
    assert same_held_form(form_match(record), record)
    assert not same_held_form(form_match({**record, 'basis': None}), {**record, 'basis': None})
    assert not same_held_form(form_match(record), {**record, 'basis': 'other'})
    assert not same_held_form(form_match(record), {**record, 'dom': 1})
    assert not same_held_form(None, record)


def test_one_browser_step_evaluates_the_caps_once(case):
    """Round 9, finding 3: whether submits are held is judged once per tool step, however often the step uses the
    driver; a failed evaluation holds (fail closed)."""
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'one-evaluation')
    authority = c.service.payment_authority
    driver, caps = form_browser(c, work)
    with mock.patch.object(authority, 'has_capped_delegation', wraps=authority.has_capped_delegation) as evaluated:
        caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
        assert evaluated.call_count == 1
        caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
        assert evaluated.call_count == 2
    assert set(driver.held_flags) == {True}
    with mock.patch.object(type(c.service), 'self_set_run', side_effect=RuntimeError('unreadable')):
        driver, caps = form_browser(c, work)
        caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
    assert driver.held_flags and set(driver.held_flags) == {True}


def test_autonomy_on_the_page_origin_from_an_uncapped_delegation_gets_no_ticket_while_the_action_origins_cap_holds(case):
    """Round 9, finding 5: a payment step's page origin is covered by payment autonomy (an uncapped delegation names
    it, autonomy on); its form posts to an origin whose cap holds.  The ``also`` origin's cap refuses the ticket: an
    unattended run is refused naming the cap, and nothing is issued."""
    from personal_agent.browser_session import step_binding
    from test_owner_root_delegation_1704 import delegate as standing
    c = case
    capped_site(c, capabilities=[SITE])
    standing(c, effects=['browser'], capabilities=[ELSEWHERE])
    run = run_of(c, still_row(c))
    approvals = c.service.browser_approvals_for(run)
    bound = step_binding(run['id'], 'browser_submit', ELSEWHERE + '/pay', 'form#1', '', 'card')
    assert approvals.payment_autonomy(bound, 'Pay', capability=ELSEWHERE, amount=None)  # the page origin alone: a ticket
    receipts = payment_receipts(c)
    bound = step_binding(run['id'], 'browser_submit', ELSEWHERE + '/pay', 'form#1', '', 'card 2')
    with pytest.raises(ToolError) as refused:
        approvals.payment_autonomy(bound, 'Pay', capability=ELSEWHERE, also=(SITE,), amount=None)
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert payment_receipts(c) == receipts


def test_the_worker_reports_a_forms_state_only_as_its_digest():
    """Round 9, finding 2: a held submit's ``basis`` (its form's state with no submitter) leaves the worker as a digest,
    the same one a snapshot's form carries."""
    from personal_agent.browser_worker import _form_record, form_basis
    raw = '{"controls":[["qty","1","shown"]],"text":"Send"}'
    record = _form_record({'dom': 0, 'method': 'post', 'action': SITE + '/orders', 'page': ELSEWHERE + '/form',
                           'state': raw, 'basis': raw, 'payment': False, 'fieldNames': ['qty']})
    assert record['basis'] == form_basis(raw) and raw not in json.dumps(record)
    assert 'basis' not in _form_record({'dom': 0, 'method': 'post', 'action': '', 'page': '', 'state': raw})


@pytest.mark.parametrize('unattended', [True, False])
def test_outside_payment_button_checks_all_allowed_form_origins(case, unattended):
    c = case
    line, _capping = capped_site(c, capabilities=[SITE])
    work = run_of(c, command_row(c, line)) if unattended else attended(c, 'outside-payment')
    driver, caps = form_browser(c, work)
    driver.pages = {**driver.pages, '/outside-pay': (
        '<title>Checkout</title><form action="/saved" method="post">'
        '<input aria-label="Card number" autocomplete="cc-number" name="card"></form>'
        f'<form id="order" action="{SITE}/pay" method="post">'
        '<input aria-label="Other card number" autocomplete="cc-number" name="card"></form>'
        '<button type="button" onclick="order.requestSubmit()">Pay now</button>')}
    page = caps.execute('browser_open', {'url': ELSEWHERE + '/outside-pay', 'effect': 'read'})
    with pytest.raises(ToolError) as refused:
        caps.execute('browser_click', {'target': numbered(page, 'Pay now'), 'effect': 'payment', 'approval_note': 'What this step does on the page.'})
    cap = msg('owner_roots.refusal_loss_cap_day')
    if unattended:
        assert str(refused.value) == cap
    else:
        assert refused.value.code == 'approval_required'
        assert cap in c.service._browser_request(work['id'])['label']
    assert not clicks(driver) and not driver.posts and payment_receipts(c) == 0


def test_timer_post_is_held_when_cap_trips_between_steps(case):
    c = case
    line, _capping = capped_account(c, account=SITE, totals=(1000, 950))
    work = run_of(c, command_row(c, line))
    driver, caps = form_browser(c, work)
    caps.execute('browser_open', {'url': ELSEWHERE + '/form', 'effect': 'read'})
    with c.store.db() as db:
        assert not c.service.payment_authority.account_caps_hold(work, SITE, db)
    observe(c, line, 850)

    # A timer fires with the worker's last policy, before the session can refresh it.
    parser = driver._parse()[2]
    if driver.held_flags[-1]:
        driver.cancelled = held_submit(ELSEWHERE + '/form', SITE + '/orders', basis=driver.basis(0))
    else:
        driver._post(parser.forms[0], 10)
    assert not driver.posts
    with pytest.raises(ToolError) as refused:
        caps.execute('browser_open', {'url': ELSEWHERE + '/local', 'effect': 'read'})
    assert str(refused.value) == msg('owner_roots.refusal_loss_cap_day')
    assert not releases(driver)


def test_approved_press_cannot_rebind_to_changed_hidden_amount(case):
    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'hidden-amount')
    with mock.patch.dict(FORM_PAGES, {'/hidden-amount': FORM_PAGES['/form'].replace(
            '<button', '<input type="hidden" name="amount" value="10"><button')}):
        driver, click = approved_send(c, work, '/hidden-amount')
        pending = c.service._browser_request(work['id'])
        original_basis = driver.basis(0)
        hidden = next(element for element in driver._parse()[2].elements if element['type'] == 'hidden')
        driver.values.setdefault(driver.url, {})[hidden['index']] = '9999'
        changed_basis = driver.basis(0)
        assert changed_basis != original_basis

        def held_click(index, timeout, **_kwargs):
            driver.log.append(('click', index, timeout))
            refusal = ToolError('held', 'approval_required')
            refusal.cancelled_form = held_submit(driver.url, SITE + '/orders', state=changed_basis, basis=changed_basis)
            raise refusal

        driver.click = held_click
        with pytest.raises(ToolError) as asked:
            click()
        assert asked.value.code == 'approval_required'
        assert not clicks(driver) and not releases(driver)
        assert c.service._browser_request(work['id'])['offer_digest'] != pending['offer_digest']


@pytest.mark.parametrize('dispatch', [False, True])
def test_unreadable_action_origin_cap_disallows_payment_autonomy(case, dispatch):
    from personal_agent.browser_session import step_binding

    c = case
    capped_account(c, account=SITE, totals=(1000, 950))
    work = attended(c, 'unreadable-cap')
    approvals = c.service.browser_approvals_for(work)
    bound = step_binding(work['id'], 'browser_submit', ELSEWHERE + '/pay', 'form#1', '', 'card')
    scope = {'capability': ELSEWHERE, 'also': (SITE,)}
    ticket = approvals.payment_autonomy(bound, 'Pay', **scope)
    assert ticket
    with mock.patch.object(c.service.payment_authority, '_cap_state', side_effect=OSError('unreadable')):
        if dispatch:
            with pytest.raises(ToolError) as refused:
                approvals.payment_autonomy(bound, 'Pay', ticket=ticket, dispatch=True, **scope)
            assert str(refused.value) == msg('owner_roots.refusal_loss_unknown')
        else:
            assert approvals.payment_autonomy(bound, 'Pay', **scope) is None
    assert payment_receipts(c) == 0


def test_exact_approval_dispatches_reversible_write_once_at_cap(case):
    from personal_agent.browser_session import step_binding

    c = case
    capped_account(c)
    work = attended(c, 'reversible-at-cap')
    bound = step_binding(work['id'], 'api_request', '', '/orders', 'PATCH', 'qty=1')

    def authorize():
        return c.service.self_set_write(work, bound, 'slot:' + ACCOUNT, 'PATCH', '/orders', effect='reversible')

    with pytest.raises(ToolError) as asked:
        authorize()
    assert asked.value.code == 'approval_required'
    pending = c.service._browser_request(work['id'])
    assert msg('owner_roots.refusal_loss_cap_day') in pending['label']
    c.service.browser_step_decision({'work_id': work['id'], 'decision': 'approve', 'digest': pending['offer_digest']})
    ticket = authorize()
    c.service.self_set_write_check(work, ticket)
    assert ticket['authorized_by'] == 'owner-step'
    c.service.self_set_write_finished(work, ticket)
    with pytest.raises(ToolError) as replay:
        authorize()
    assert replay.value.code == 'effect_replayed'


def test_worker_payment_allowance_cannot_post_to_unchecked_origin_or_past_a_standing_cap():
    import shutil
    import subprocess

    from personal_agent.browser_worker import PRELUDE

    node = shutil.which('node')
    if not node:
        pytest.skip('Node unavailable for worker JavaScript boundary')
    allowance = PRELUDE[PRELUDE.index('const allows ='):PRELUDE.index('// A submit the guard let through')]
    script = r'''
const form = {dom: 0, action: 'https://elsewhere.test/pay', method: 'post'};
const formRecord = (form) => form;
const sameForm = (a, b) => a === b;
const keeps = () => true;
''' + allowance + r'''
const gate = {allow: {forms: [{record: form}], until: Date.now() + 5000,
  paymentScope: {origins: ['https://elsewhere.test'], hold_posts: false}}};
const accepts = (action, method) => !!allows(gate, form, {action, method});
const sameOrigin = accepts(form.action, 'post');
const uncheckedOrigin = accepts('https://shop.test/pay', 'post');
gate.allow.paymentScope.hold_posts = true;
const heldPost = accepts(form.action, 'post');
const allowedGet = accepts(form.action, 'get');
gate.allow.paymentScope = null;
const ownerApproved = accepts(form.action, 'post');
console.log(JSON.stringify([sameOrigin, uncheckedOrigin, heldPost, allowedGet, ownerApproved]));
'''
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == [True, False, False, True, True]


def test_cap_recheck_judges_every_account_so_each_reached_cap_latches():
    """Codex review 4902530495: a change through two accounts judges both, not only the first that refuses."""
    from personal_agent import self_set_writes as ssw

    judged = []

    class Authority:
        def account_caps_refusal(self, job, account, db):
            judged.append(account)
            return {'page': 'loss_cap_day', 'action': 'loss_cap_cumulative'}[account]

        def refusal_text(self, code):
            return code

    class Service:
        payment_authority = Authority()

    try:
        ssw.cap_recheck(Service(), {'id': 'w'}, {'authorized_by': 'reversible', 'account': 'page',
                                                 'accounts': ['page', 'action']}, None)
    except Exception as exc:  # noqa: BLE001 - the refusal names the first cap
        assert 'loss_cap_day' in str(exc)
    else:
        raise AssertionError('a reached cap must refuse')
    assert judged == ['page', 'action']


def test_network_cap_pipe_uses_current_account_state_and_owner_typed_exception(case):
    import io
    from types import SimpleNamespace

    from personal_agent.browser_session import FAILED_TEXT, BrowserSession, WebKitWorkerDriver

    c = case
    line, _ = capped_account(c, account=SITE, totals=(1000, 950))
    run = run_of(c, still_row(c))
    owner_work = owner(c, 'Send the form', 'owner-network')
    assert c.service.owner_typed_work(owner_work)

    # Exercise BrowserSession's real configuration and the host pipe handler with
    # a fake subprocess. The ledger can change while the same driver is in use.
    driver = WebKitWorkerDriver.__new__(WebKitWorkerDriver)
    driver._stdin_lock = threading.Lock()
    driver.set_self_set_writes = lambda enabled: None
    session = BrowserSession(lambda: driver, work_id=run['id'], approvals=c.service.browser_approvals_for(run))
    session._driver()

    def verdict(origin):
        proc = SimpleNamespace(stdin=io.StringIO())
        driver._answer_network_cap(proc, {'event': 'network_cap_check', 'check': 3, 'origin': origin})
        return json.loads(proc.stdin.getvalue())

    assert verdict(SITE)['allowed'] is True
    observe(c, line, 850)
    assert verdict(SITE) == {'op': 'network_cap_decision', 'check': 3, 'allowed': False,
                             'refusal': msg('owner_roots.refusal_loss_cap_day')}
    assert c.service._browser_request(run['id']) is None
    assert verdict(ELSEWHERE)['allowed'] is True
    with mock.patch.object(driver, '_network_cap_check', side_effect=RuntimeError('private')):
        assert verdict(SITE)['refusal'] == FAILED_TEXT
    owner_session = BrowserSession(lambda: driver, work_id=owner_work['id'],
                                   approvals=c.service.browser_approvals_for(owner_work))
    owner_session._driver()
    assert verdict(SITE)['allowed'] is True


def test_attended_network_hold_reuses_exact_step_approval_and_live_session(case):
    import io
    from types import SimpleNamespace

    from personal_agent.browser_network import request_identity
    from personal_agent.browser_session import BrowserSession, WebKitWorkerDriver

    c = case
    capped_site(c, capabilities=[SITE])
    work = attended(c, 'network-approval')
    driver = WebKitWorkerDriver.__new__(WebKitWorkerDriver)
    driver._stdin_lock = threading.Lock()
    driver._observation_lock = threading.Lock()
    driver._observations = {'alive': True}
    driver.set_self_set_writes = mock.Mock()
    driver.close = mock.Mock()
    session = BrowserSession(lambda: driver, work_id=work['id'], approvals=c.service.browser_approvals_for(work))
    session._driver()

    exact = request_identity(SITE + '/buy?private=query', 'POST', 'a' * 64)
    check = {'event': 'network_cap_check', 'check': 1, 'origin': SITE, 'exact': exact}
    proc = SimpleNamespace(stdin=io.StringIO())
    driver._answer_network_cap(proc, check)
    verdict = json.loads(proc.stdin.getvalue())
    assert not verdict['allowed'] and verdict['hold'] is True
    hold = {**check, 'nonce': 'original', 'text': verdict['refusal']}
    driver._observations['network_hold'] = hold

    with pytest.raises(ToolError) as asked:
        session.run('browser_read', {})
    assert asked.value.code == 'approval_required'
    row = c.service._browser_request(work['id'])
    assert f'POST {SITE}/buy' in row['label'] and exact['body_digest'] in row['label']
    assert verdict['refusal'] in row['label'] and 'private=query' not in row['label']

    session.close()
    driver.close.assert_not_called()
    c.service.browser_step_decision({'work_id': work['id'], 'decision': 'approve', 'digest': row['offer_digest']})
    assert c.service._take_self_set_browser(work) is session

    changed = [
        {**hold, 'exact': {**exact, 'body_digest': 'b' * 64}},
        {**hold, 'exact': {**exact, 'method': 'PATCH'}},
        {**hold, 'exact': {**exact, 'path': '/other'}},
        {**hold, 'exact': request_identity(SITE + '/buy?private=changed', 'POST', 'a' * 64)},
        {**hold, 'origin': ELSEWHERE},
        {**hold, 'nonce': 'second'},
    ]
    for other in changed:
        binding, _ = session._network_binding(other)
        assert not session.approvals.consume(binding)
    released = []

    def release(nonce, *, approved, timeout=None):
        assert driver._observations.pop('network_hold')['nonce'] == nonce
        released.append((nonce, approved))
        return approved

    driver.release_network_hold = release
    assert session.run('browser_read', {}) == {'network_write_released': True}
    assert released == [('original', True)]
    assert not session.approvals.consume(session._network_binding(hold)[0])

    driver._observations['network_hold'] = {**hold, 'nonce': 'second'}
    with pytest.raises(ToolError) as asked_again:
        session.run('browser_read', {})
    assert asked_again.value.code == 'approval_required'
    assert released == [('original', True)]
    session.close(preserve=False)
