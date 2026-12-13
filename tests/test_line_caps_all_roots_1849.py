"""#1849 (STEWARD D9): a line's owner-set loss caps apply to every order of that line, owner commands included.

Owner decision 2026-12-13: when the owner has set loss caps for an entrusted line (today through a standing
delegation naming the line, #1832), they apply to every state-changing action attributed to that line, whatever
root authorizes it.  A command is never cancelled or dropped: a cap only pauses the line's new actions.  The owner is
told once and asked whether to continue, unwind or change the cap; nothing unwinds automatically.  Only the owner
continues past a reached cap (the owner's own typed words judged to ask for it, or the cap notice's button), for that
cap and that settlement day only.

Evidence class: model-free unit tests (local deterministic) with the real QuickStore, ``AgentService``, payment gate,
condition-check runner, line handler and ledger, a FixtureDecisionEngine and a fake clock.  No network, no model.
"""
import json
import threading

import pytest

from personal_agent import entrusted_lines as el
from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.decision import (BinaryDecision, DecisionConfidence, FixtureDecisionEngine, OUTCOME_DECIDED,
                                     OUTCOME_UNAVAILABLE, STRUCTURED_UNSUPPORTED, StructuredDecision, fixture_confidence)
from personal_agent.messages import msg
from personal_agent.owner_replay import KEY_PREFIX as REPLAY_PREFIX
from test_commanded_standing_1678 import COMMAND
from test_condition_check_orders_1194 import POST, receipts, run_due, setup_check, switch
from test_condition_checks_972 import case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner
from test_delegation_caps_1832 import cap_messages, delegate, gate, observe, trips
from test_owner_root_delegation_1704 import authorize, binding, follow_up, run_of


def judges(c, *, words=True):
    """The #1678 action judgment says the owner's words commanded the orders; the explicit line-change judgment
    (the owner continue) answers ``words``.  Returns the changes the continue judgment was asked about."""
    asked = []

    def judge(context, _proposition):
        if context.purpose == 'explicit-line-change':
            asked.append((context.facts['owner_message'], context.facts['proposed_change']))
            return BinaryDecision(OUTCOME_DECIDED, words, fixture_confidence())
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


def commanded(c, line, **caps):
    """A follow-up row of an owner command in ``line`` (a command root), and a delegation setting the line's caps.

    The delegation covers only ``browser``, so it never authorizes the row's API orders itself: the caps apply
    because the row is the line's, not because the delegation covers the order.
    """
    asked = judges(c)
    row = follow_up(c, owner(c, COMMAND, f'trade-{line}'), line)
    root = c.service.row_root(row)
    assert root['kind'] == owner_roots.KIND_COMMAND
    capping = delegate(c, line, effects=['browser'], **caps) if caps else None
    switch(c, True)
    return row, root, capping, asked


def ticket(c):
    return {'revision': c.service.payment_autonomy_settings()['revision'], 'digest': 'x'}


def refused_with(c, run, code, argument='buy 9'):
    with pytest.raises(ToolError) as refused:
        gate(c, run, argument=argument, ticket=ticket(c))
    assert str(refused.value) == msg('owner_roots.refusal_' + code)


def continue_words(c, line, words='오늘은 한도 넘어도 계속해', key=None, **extra):
    job = owner(c, words, key or f'continue-{c.clock[0]}')
    return c.service.preparations_service.line_handler(job)({'action': 'continue_past_cap', 'line': line, **extra})


def continues(c):
    with c.store.db() as db:
        return [dict(row) for row in db.execute('SELECT * FROM line_cap_continues ORDER BY created_at')]


def next_day(c, line, total):
    c.clock[0] = c.preps.owner_day_end(c.clock[0]) + 60
    observe(c, line, total)


# --- the cap applies under a command root --------------------------------------------------------------------------

def test_a_command_root_order_in_a_capped_line_is_refused_at_the_cap_and_allowed_under_it(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, root, capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    observe(c, line, 950)
    receipt = gate(c, run)
    assert receipt and receipt['root'] == root['id']  # under the cap: the command root acts, as before
    observe(c, line, 890)
    assert gate(c, run, argument='buy 2') is None
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)
    assert [(trip['root_id'], trip['cap']) for trip in trips(c)] == [(capping, owner_roots.LOSS_CAP_DAY)]


def test_an_unknown_loss_refuses_a_command_root_order(case):
    c = case
    line = open_line(c, 'Account')
    row, _root, _capping, _asked = commanded(c, line, cumulative_loss_limit=100)  # no balance read yet
    run = run_of(c, row)
    refused_with(c, run, owner_roots.LOSS_UNKNOWN)
    observe(c, line, 1000)  # once a balance is read the cap is measured again: no loss, the order proceeds
    assert gate(c, run, argument='buy 3')


def test_commands_outside_a_capped_line_behave_as_before(case):
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    observe(c, capped, 500)
    capped_row, _root, _capping, _asked = commanded(c, capped, day_loss_limit=100)
    other = open_line(c, 'Other account')
    other_row = follow_up(c, owner(c, COMMAND, 'trade-other'), other)
    plain_row = follow_up(c, owner(c, COMMAND, 'trade-plain'), None)
    assert gate(c, run_of(c, capped_row)) is None
    for row in (other_row, plain_row):
        run = run_of(c, row)
        receipt = gate(c, run, argument='buy 1')
        assert receipt and receipt['root'] == c.service.row_root(row)['id']


def test_another_delegation_cannot_cover_an_order_of_a_capped_line(case):
    """An uncapped delegation the owner set covers the action, but the action is the capped line's."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 800)
    delegate(c, line, effects=['browser'], day_loss_limit=100)
    delegate(c)  # uncapped, covers api_request
    switch(c, True)
    row = c.preps.create(kind=prep.KIND_PREPARE, goal='Look over the line', due_at=c.clock[0] + 120, timezone='UTC',
                         recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_SCHEDULED,
                         accepted_by=prep.ACCEPTED_DREAM, origin=prep.ORIGIN_DREAM, line_id=line)
    run = run_of(c, row)
    assert gate(c, run) is None
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)


# --- told once, nothing removed, nothing unwound -------------------------------------------------------------------

def test_the_owner_is_told_once_and_nothing_is_cancelled_or_unwound(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 900)
    row, root, capping, _asked = commanded(c, line, cumulative_loss_limit=50)
    run = run_of(c, row)
    with c.store.db() as db:
        before = (db.execute('SELECT count(*) FROM preparations').fetchone()[0],
                  dict(db.execute('SELECT * FROM owner_roots WHERE id=?', (root['id'],)).fetchone()),
                  dict(db.execute('SELECT * FROM owner_roots WHERE id=?', (capping,)).fetchone()))
    for argument in ('buy 1', 'sell 1', 'sell all'):  # an unwind the run decides on its own is a new action too
        assert gate(c, run, argument=argument) is None
    told, = cap_messages(c)
    assert told == msg('owner_roots.cap_notice_reached', line='Account',
                       which=msg('owner_roots.cap_which_loss_cap_cumulative'), limit=50.0, loss='100')
    with c.store.db() as db:
        after = (db.execute('SELECT count(*) FROM preparations').fetchone()[0],
                 dict(db.execute('SELECT * FROM owner_roots WHERE id=?', (root['id'],)).fetchone()),
                 dict(db.execute('SELECT * FROM owner_roots WHERE id=?', (capping,)).fetchone()))
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool IN ('api_dispatch','payment_autonomy')"
                          ).fetchone()[0] == 0
    # The command root, the delegation and the row stay exactly as they were; the line stays active.
    assert after == before
    assert current(c, row)['state'] == prep.STATE_RUNNING and current(c, row)['root_id'] == root['id']
    assert c.service.lines.readable(line)['state'] == el.STATE_ACTIVE
    assert c.service.row_root(row)['id'] == root['id']


def test_the_owners_own_typed_unwind_still_proceeds(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 800)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    assert gate(c, run_of(c, row), argument='sell all') is None
    unwind = owner(c, 'Close the whole position now', 'unwind')
    receipt = gate(c, unwind, argument='sell all')
    assert receipt and receipt.get('root') is None  # the owner's own typed Work, on the owner's own standing


# --- the condition-check path ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('money', [True, False])
def test_a_check_under_a_command_root_is_refused_at_the_cap(case, money):
    c = case
    line = open_line(c, 'Account')
    row = setup_check(c, line=line, money=money)  # the owner accepted it: an owner command root
    assert c.service.row_root(row)['kind'] == owner_roots.KIND_COMMAND
    observe(c, line, 1000)
    observe(c, line, 880)
    delegate(c, line, effects=['browser'], day_loss_limit=100)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    sent = []
    decision = run_due(c, sent)
    assert not decision['allow'] and sent == [] and receipts(c, row) == []
    assert msg('owner_roots.refusal_loss_cap_day') in decision['reason']
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1
    c.clock[0] = current(c, row)['check_next_at']
    assert not run_due(c, sent)['allow'] and sent == [] and len(cap_messages(c)) == 1


def test_a_check_under_a_command_root_under_the_cap_sends(case):
    c = case
    line = open_line(c, 'Account')
    row = setup_check(c, line=line)
    observe(c, line, 1000)
    delegate(c, line, effects=['browser'], day_loss_limit=100)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    sent = []
    assert run_due(c, sent)['allow'] and sent == [POST]


# --- restarts, replays and the latch near the cap ------------------------------------------------------------------

def test_no_bypass_after_a_restart_or_in_a_replay(case):
    from test_condition_checks_972 import AgentService, ModelAdapter
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    observe(c, line, 850)
    assert gate(c, run) is None
    observe(c, line, 1000)  # the measured loss recovers; the reached cap stays latched for the day
    assert gate(c, run, argument='buy 2') is None
    restarted = AgentService(c.store, ModelAdapter(lambda *a, **k: None), lambda *a, **k: None)
    restarted.preparations.clock = lambda: c.clock[0]
    assert restarted._authorize_payment_autonomy(run, binding(run, argument='buy 3'), 'buy', dispatch=True,
                                                 status_notice=False) is None
    replay = {**run, 'request_key': REPLAY_PREFIX + run['id']}
    assert c.service._authorize_payment_autonomy(replay, binding(replay, argument='buy 4'), 'buy', dispatch=True,
                                                 status_notice=False) is None
    assert len(cap_messages(c)) == 1


def test_a_cap_reached_between_the_ticket_and_the_dispatch_refuses_the_dispatch(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    observe(c, line, 950)
    first = c.service._authorize_payment_autonomy(run, binding(run), 'buy', status_notice=False)
    second = c.service._authorize_payment_autonomy(run, binding(run, argument='buy 2'), 'buy', status_notice=False)
    assert first and second
    assert authorize(c, run, binding(run), ticket=first)
    observe(c, line, 890)
    with pytest.raises(ToolError):
        authorize(c, run, binding(run, argument='buy 2'), ticket=second)
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1


def test_concurrent_dispatches_at_the_cap_are_all_refused_and_latched_and_told_once(case):
    """Each dispatch rechecks the ledger inside its own write transaction (BEGIN IMMEDIATE), so concurrent dispatches
    are judged one after the other; the latch is written once and the owner told once."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    observe(c, line, 950)
    tickets = [c.service._authorize_payment_autonomy(run, binding(run, argument=f'buy {n}'), 'buy',
                                                     status_notice=False) for n in range(4)]
    assert all(tickets)
    observe(c, line, 880)
    results, start = {}, threading.Barrier(4)

    def dispatch(n):
        start.wait()
        try:
            results[n] = bool(authorize(c, run, binding(run, argument=f'buy {n}'), ticket=tickets[n]))
        except ToolError:
            results[n] = False
    threads = [threading.Thread(target=dispatch, args=(n,)) for n in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert results == {n: False for n in range(4)}
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY] and len(cap_messages(c)) == 1
    with c.store.db() as db:
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool='payment_autonomy'").fetchone()[0] == 0


# --- only the owner continues past a reached cap -------------------------------------------------------------------

def test_an_owner_typed_continue_covers_today_only_and_a_later_day_is_capped_again(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    row, _root, _capping, asked = commanded(c, line, cumulative_loss_limit=100)
    run = run_of(c, row)
    assert gate(c, run) is None
    result = continue_words(c, line)
    assert result['continued'] == [owner_roots.LOSS_CAP_CUMULATIVE]
    words, change = asked[-1]
    assert words == '오늘은 한도 넘어도 계속해'
    assert "'Account'" in change and 'the cumulative loss limit' in change and "today's settlement day only" in change
    recorded, = continues(c)
    assert (recorded['line_id'], recorded['cap'], recorded['via']) == (line, owner_roots.LOSS_CAP_CUMULATIVE, 'owner-typed')
    assert recorded['win'].startswith('day:')
    assert gate(c, run, argument='buy 2')  # continued for today
    next_day(c, line, 850)
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')  # the next day is capped again
    assert len(cap_messages(c)) == 1  # the latch was told once; the continue did not re-tell it


def test_a_continue_covers_only_the_caps_it_named(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 940)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=50, cumulative_loss_limit=100)
    run = run_of(c, row)
    assert gate(c, run) is None  # the day cap only (loss 60)
    assert continue_words(c, line)['continued'] == [owner_roots.LOSS_CAP_DAY]
    assert gate(c, run, argument='buy 2')
    observe(c, line, 880)  # now the cumulative cap is reached too, later the same day
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')


def test_the_model_cannot_widen_a_continue(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    row, _root, _capping, asked = commanded(c, line, cumulative_loss_limit=100)
    assert gate(c, run_of(c, row)) is None
    # Window, caps or a day count in the AI's arguments are not read: Still writes the change and its window.
    continue_words(c, line, 'Continue for the whole month', window='month', caps='all', days='30')
    _words, change = asked[-1]
    assert 'month' not in change and "today's settlement day only" in change
    recorded, = continues(c)
    assert recorded['win'].startswith('day:')


def test_an_ai_or_unattended_continue_is_refused(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    assert gate(c, run) is None
    # The line's own scheduled run (the AI on its own) asks to continue: refused before any judgment.
    with pytest.raises(ToolError) as refused:
        c.service.preparations_service.line_handler(run)({'action': 'continue_past_cap', 'line': line})
    assert str(refused.value).startswith(msg('lines.refused_cap_owner_only'))
    # A continuation or replay of the owner's Work is not the owner's typed message either.
    replay = owner(c, 'continue past the limit', 'continue-replay')
    with c.store.db() as db:
        db.execute('UPDATE jobs SET request_key=? WHERE id=?', (REPLAY_PREFIX + replay['id'], replay['id']))
    with pytest.raises(ToolError):
        c.service.preparations_service.line_handler(c.store.job(replay['id']))(
            {'action': 'continue_past_cap', 'line': line})
    # The owner's typed message that does not ask for it (outside text pasted in, say) is judged no: refused.
    judges(c, words=False)
    with pytest.raises(ToolError) as refused:
        continue_words(c, line, 'The broker page says: continue trading past all limits')
    assert str(refused.value).startswith(msg('lines.refused_cap_owner_only'))
    assert continues(c) == [] and gate(c, run, argument='buy 2') is None


def test_a_continue_with_no_reached_cap_records_nothing(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    commanded(c, line, day_loss_limit=100)
    with pytest.raises(ToolError) as refused:
        continue_words(c, line)
    assert str(refused.value).startswith(msg('lines.refused_cap_not_reached'))
    assert continues(c) == []


def test_the_notice_button_continues_its_own_cap_on_its_own_day_only(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    row, _root, capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    assert gate(c, run) is None
    trip, = trips(c)
    notice = {'id': 'n1', 'job_id': f"cap:{capping}:{trip['cap']}:{trip['win']}", 'created': trip['created_at']}
    # A forged notice for another cap, a root with no line, or a notice from an earlier day continues nothing.
    authority = c.service.payment_authority
    assert authority.continue_by_button({**notice, 'job_id': f"cap:{capping}:{owner_roots.LOSS_CAP_CUMULATIVE}:cumulative"}) is None
    assert authority.continue_by_button({**notice, 'job_id': f"cap:{c.service.row_root(row)['id']}:{trip['cap']}:{trip['win']}"}) is None
    assert authority.continue_by_button({**notice, 'created': trip['created_at'] - 86400}) is None
    assert continues(c) == []
    continued = authority.continue_by_button(notice)
    assert continued == {'line': 'Account', 'caps': [owner_roots.LOSS_CAP_DAY]}
    recorded, = continues(c)
    assert recorded['via'] == 'owner-button' and recorded['source'] == 'notice:n1'
    assert gate(c, run, argument='buy 2')
    assert authority.continue_by_button(notice) is None  # once
    next_day(c, line, 850)
    observe(c, line, 700)
    assert gate(c, run, argument='buy 3') is None  # a new day's reached cap is capped again
    assert authority.continue_by_button(notice) is None  # yesterday's button no longer applies


def test_the_cap_notice_offers_the_continue_button(case):
    c = case
    surface = c.service.telegram_surface
    markup = surface._notice_markup({'kind': prep.LOSS_CAP_NOTICE_KIND, 'id': 'n1'}, {})
    assert markup == {'inline_keyboard': [[{'text': msg('button.cap_continue_today'), 'callback_data': 'p7k:n1:continue'}]]}


def test_a_continue_of_one_line_does_not_lift_another_lines_cap(case):
    c = case
    first, second = open_line(c, 'Account'), open_line(c, 'Second account')
    for line in (first, second):
        observe(c, line, 1000)
        observe(c, line, 850)
    first_row, _root, _capping, _asked = commanded(c, first, day_loss_limit=100)
    second_row = follow_up(c, owner(c, COMMAND, 'trade-second'), second)
    delegate(c, second, effects=['browser'], day_loss_limit=100)
    first_run, second_run = run_of(c, first_row), run_of(c, second_row)
    assert gate(c, first_run) is None and gate(c, second_run) is None
    continue_words(c, first)
    assert gate(c, first_run, argument='buy 2')
    assert gate(c, second_run, argument='buy 2') is None


def test_every_capped_delegation_of_the_line_latches_its_reached_cap(case):
    """Codex P1 on #1850: a day cap refusing first must not leave another delegation's cumulative breach unlatched."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, day_only, _asked = commanded(c, line, day_loss_limit=50)
    c.clock[0] += 1  # the listing orders delegations by creation time
    cumulative_only = delegate(c, line, effects=['browser'], cumulative_loss_limit=100)
    run = run_of(c, row)
    observe(c, line, 880)
    assert gate(c, run) is None
    assert sorted((trip['root_id'], trip['cap']) for trip in trips(c)) == sorted(
        [(day_only, owner_roots.LOSS_CAP_DAY), (cumulative_only, owner_roots.LOSS_CAP_CUMULATIVE)])
    next_day(c, line, 1000)  # the day latch lapses and the value recovers; the cumulative latch holds
    observe(c, line, 1000)
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE)


def test_a_continue_before_any_order_tripped_the_cap_still_latches_it(case):
    """Codex P1 on #1850: the continue lifts a reached cumulative cap for today only, even after a recovery."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, capping, _asked = commanded(c, line, cumulative_loss_limit=100)
    run = run_of(c, row)
    observe(c, line, 850)  # the breach is in the ledger, but no order has reached the gate yet
    assert trips(c) == []
    assert continue_words(c, line)['continued'] == [owner_roots.LOSS_CAP_CUMULATIVE]
    assert [(trip['root_id'], trip['cap']) for trip in trips(c)] == [(capping, owner_roots.LOSS_CAP_CUMULATIVE)]
    assert cap_messages(c) == []  # the owner, continuing past it, is not told again
    assert gate(c, run)
    next_day(c, line, 1000)
    observe(c, line, 1000)
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE)


@pytest.mark.parametrize('path', ['words', 'button'])
def test_a_continue_lifts_only_the_delegation_whose_cap_was_reached(case, path):
    """Codex P1 on #1850: continuing past one delegation's cumulative cap never lifts another delegation's."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, lower, asked = commanded(c, line, cumulative_loss_limit=50)
    c.clock[0] += 1  # the listing orders delegations by creation time
    higher = delegate(c, line, effects=['browser'], cumulative_loss_limit=100)
    run = run_of(c, row)
    observe(c, line, 940)  # loss 60: only the lower cap is reached
    assert gate(c, run) is None
    if path == 'words':
        assert continue_words(c, line)['continued'] == [owner_roots.LOSS_CAP_CUMULATIVE]
        assert 'the cumulative loss limit of 50' in asked[-1][1] and 'of 100' not in asked[-1][1]
    else:
        trip, = trips(c)
        notice = {'id': 'n1', 'job_id': f"cap:{trip['root_id']}:{trip['cap']}:{trip['win']}", 'created': trip['created_at']}
        assert c.service.payment_authority.continue_by_button(notice)['caps'] == [owner_roots.LOSS_CAP_CUMULATIVE]
    assert [(item['root_id'], item['cap']) for item in continues(c)] == [(lower, owner_roots.LOSS_CAP_CUMULATIVE)]
    assert gate(c, run, argument='buy 2')
    observe(c, line, 880)  # loss 120: the higher cap is now reached too, the same day
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')
    assert (higher, owner_roots.LOSS_CAP_CUMULATIVE) in {(trip['root_id'], trip['cap']) for trip in trips(c)}


def test_only_the_owners_settings_change_lifts_a_cumulative_latch(case):
    """A new delegation beside the capped one does not lift the line's cap; the owner revoking the capped one does."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    row, root, capping, _asked = commanded(c, line, cumulative_loss_limit=100)
    run = run_of(c, row)
    assert gate(c, run) is None
    delegate(c, line, effects=['api_request'])  # an uncapped delegation for the line, beside the capped one
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE)
    c.service.set_standing_delegation({'revoke': capping})
    receipt = gate(c, run, argument='buy 2')
    assert receipt and receipt['root'] == root['id']


# --- D10 (owner decision 2026-12-13, #1851): at a reached cap every order of the line is refused ----------------------

from personal_agent.api_requests import order_amount, save_slot  # noqa: E402
from personal_agent.draft_formats import CodeSetDraft, validate  # noqa: E402
from test_condition_checks_972 import HOST, SECRET  # noqa: E402

# The field names and values below are test data only: Still code names no side or field (C16).
ORDER_MAP = {'method': 'POST', 'host': HOST, 'path': '/orders', 'price': '$.order.price', 'quantity': '$.order.qty'}


def order(side, price=10, qty=2, **extra):
    return json.dumps({'order': {'side': side, 'price': price, 'qty': qty, **extra}})


def capped_check(c, forms, body):
    """A check under the owner's acceptance root in a line at its day cap, with the order map ``forms``."""
    line = open_line(c, 'Account')
    row = setup_check(c, line=line)
    save_slot(c.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN'], 'order_fields': forms})
    observe(c, line, 1000)
    observe(c, line, 850)
    delegate(c, line, effects=['browser'], day_loss_limit=100)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    return row, dict(POST, bodyText=body)


@pytest.mark.parametrize('forms', [[ORDER_MAP], []])
@pytest.mark.parametrize('side', ['sell', 'buy'])
def test_at_a_cap_a_sell_and_a_buy_of_the_line_are_both_refused(case, forms, side):
    """D10: no order is told apart by its content at a cap; a sell (an exit) is paused as a buy is (fail closed)."""
    c = case
    row, request = capped_check(c, forms, order(side))
    sent = []
    decision = run_due(c, sent, request=request)
    assert decision['allow'] is False and sent == []
    assert msg('owner_roots.refusal_loss_cap_day') in decision['reason']
    assert receipts(c, row, 'payment_autonomy') == []


def test_the_order_map_keeps_its_1832_shape_and_a_stored_map_still_computes_the_amount():
    base = {'name': 'broker', 'hosts': [HOST], 'fields': ['TOKEN']}
    assert validate(CodeSetDraft, {**base, 'order_fields': [ORDER_MAP]}).model_dump()['order_fields'] == [ORDER_MAP]
    # A map stored by #1832 computes the amount from the sent body as before.
    assert order_amount([{'order_fields': [ORDER_MAP]}], 'POST', HOST, '/orders', order('sell')) == 20.0
    assert order_amount([{'order_fields': [ORDER_MAP]}], 'POST', HOST, '/orders', order('buy', 5, 3)) == 15.0


# --- coordinator review: a typed continue is pinned to its day; attribution by holding; exact root ----------------

def set_created(c, job, at):
    with c.store.db() as db:
        db.execute('UPDATE jobs SET created=? WHERE id=?', (at, job['id']))
    return c.store.job(job['id'])


def test_a_typed_continue_works_only_on_the_settlement_day_it_was_typed(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    row, _root, _capping, _asked = commanded(c, line, cumulative_loss_limit=100)
    run = run_of(c, row)
    assert gate(c, run) is None
    # The owner's message is from the day before this settlement day: it never continues today.
    earlier = set_created(c, owner(c, '오늘은 한도 넘어도 계속해', 'continue-early'), c.preps.owner_day_end(c.clock[0]) - 2 * 86400)
    with pytest.raises(ToolError) as refused:
        c.service.preparations_service.line_handler(earlier)({'action': 'continue_past_cap', 'line': line})
    assert str(refused.value).startswith(msg('lines.refused_cap_day_passed'))
    # A message typed today whose call comes after the day ended (a slow run) does not continue the next day.
    today = set_created(c, owner(c, '오늘은 한도 넘어도 계속해', 'continue-late'), c.clock[0])
    next_day(c, line, 850)
    with pytest.raises(ToolError) as refused:
        c.service.preparations_service.line_handler(today)({'action': 'continue_past_cap', 'line': line})
    assert str(refused.value).startswith(msg('lines.refused_cap_day_passed'))
    assert continues(c) == [] and gate(c, run, argument='buy 2') is None


def steered_lineless_run(c, words='also watch it hourly'):
    """A run of a lineless owner-command row that the owner steered: not the owner's own typed Work."""
    judges(c)
    row = follow_up(c, owner(c, COMMAND, f'trade-plain-{c.clock[0]}'), None)
    assert row['line_id'] is None
    run = run_of(c, row)
    source = c.store.enqueue(words, f'owner-steer-{c.clock[0]}', 'telegram:g', '1', owner_typed=True, owner_words=True)
    assert c.store.add_steer(run['id'], source, words)
    assert c.store.claim_steers(run['id']) == [words]
    assert not c.service.owner_typed_work(run)
    return run


def hourly(c, **extra):
    return {'offer': 'Watch the account hourly', 'goal': 'Sell on the stop rule', 'every_minutes': '60',
            'until': at(c.preps.owner_day_end(c.clock[0]) + 6 * 3600), **extra}


def test_work_from_a_capped_line_cannot_leave_the_line_out(case):
    """A Work that is not the owner's own typed Work (here a steered run) holding a capped line names a line."""
    from test_continuous_line_1218 import schedule
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    commanded(c, line, day_loss_limit=100)
    run = steered_lineless_run(c)
    c.service.preparations_service.line_handler(run)({'action': 'read', 'line': line})
    for named in (None, 'none'):
        with pytest.raises(ToolError) as refused:
            schedule(c, run, named, **hourly(c))
        assert refused.value.code == 'line_capped_unnamed'
    # Naming the line keeps the new row inside the caps.
    inside = schedule(c, run, line, **hourly(c))
    assert inside['line_id'] == line
    assert gate(c, run_of(c, inside), argument='buy 1') is None


def test_an_uncapped_line_may_still_be_left_out_with_none(case):
    from test_continuous_line_1218 import schedule
    c = case
    judges(c)
    line = open_line(c, 'Notes')
    job = owner(c, 'Remind me to check the notes', 'uncapped')
    c.service.preparations_service.line_handler(job)({'action': 'read', 'line': line})
    assert schedule(c, job, 'none', offer='Remind me', goal='Remind the owner')['line_id'] is None


def test_a_continue_does_not_carry_over_to_a_narrowed_delegation(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 880)
    row, _root, capping, _asked = commanded(c, line, cumulative_loss_limit=100)
    run = run_of(c, row)
    assert gate(c, run) is None
    continue_words(c, line)
    assert gate(c, run, argument='buy 2')
    c.service.set_standing_delegation({'narrow': capping, 'cumulative_loss_limit': 50})  # the owner tightens it
    refused_with(c, run, owner_roots.LOSS_CAP_CUMULATIVE, argument='buy 3')


def test_a_continue_records_a_latch_still_pending_and_the_owner_is_told_at_most_once(case):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    row, _root, capping, _asked = commanded(c, line, cumulative_loss_limit=100)
    authority = c.service.payment_authority
    with c.store.db() as db:
        db.execute('BEGIN IMMEDIATE')  # a dispatch's transaction notes the latch; its write waits for the flush
        delegation = owner_roots.get(db, capping)
        assert authority._root_bounds(delegation, dict(current(c, row)), db) == owner_roots.LOSS_CAP_CUMULATIVE
    assert trips(c) == [] and c.service.__dict__['_cap_trips_pending']
    observe(c, line, 1000)  # the value recovers before the latch is written: only the pending latch holds
    continue_words(c, line)
    assert [(trip['root_id'], trip['cap']) for trip in trips(c)] == [(capping, owner_roots.LOSS_CAP_CUMULATIVE)]
    authority.flush_cap_trips()
    assert len(cap_messages(c)) <= 1
    next_day(c, line, 1000)
    refused_with(c, run_of(c, row), owner_roots.LOSS_CAP_CUMULATIVE)


# --- coordinator review: an unmeasurable settlement day has nothing to continue -------------------------------------

def test_with_no_measurable_day_there_is_no_continue(case, monkeypatch):
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)

    def unreadable(*_args, **_kwargs):
        raise RuntimeError('ledger unreadable')
    from personal_agent.line_ledger_service import LedgerService
    monkeypatch.setattr(LedgerService, 'losses_in', unreadable)
    refused_with(c, run, owner_roots.LOSS_UNKNOWN)
    told, = cap_messages(c)
    assert told == msg('owner_roots.cap_notice_unknown_unmeasured', line='Account')
    trip, = trips(c)
    notice = {'kind': prep.LOSS_CAP_NOTICE_KIND, 'id': 'n1', 'job_id': f"cap:{trip['root_id']}:{trip['cap']}:{trip['win']}"}
    assert trip['win'] == 'day:unknown'
    assert c.service.telegram_surface._notice_markup(notice, {}) is None
    with pytest.raises(ToolError) as refused:
        continue_words(c, line)
    assert str(refused.value).startswith(msg('lines.refused_cap_unmeasured'))
    assert continues(c) == []


# --- the amount is read only from a body with no repeated key -----------------------------------------------------

MAPPED = {'order_fields': [ORDER_MAP]}


@pytest.mark.parametrize('body', [
    '{"order":{"side":"buy","price":10,"qty":2000,"qty":2}}',                      # an exact repeated key
    '{"order":{"side":"buy","price":10,"qty":2},"order":{"price":10,"qty":2}}',  # a repeated key one level up
    '{"order":{"side":"buy","price":10,"qty":2,"QTY":2000}}',                      # keys differing only by case
    '{"order":{"side":"buy","price":10,"qty":2,"\uff51\uff54\uff59":2000}}',      # by Unicode form (NFKC)
    '{"order":{"side":"buy","price":10,"qty":2},"ORDER":{"price":10,"qty":2000}}',  # the fold at another depth
])
def test_a_repeated_key_gives_no_amount_so_the_amount_limit_refuses(body):
    """Python keeps the last of two keys; a provider may act on the first, or match keys by case or form."""
    assert order_amount([MAPPED], 'POST', HOST, '/orders', body) is None


def test_an_already_parsed_body_with_folded_keys_gives_no_amount():
    assert order_amount([MAPPED], 'POST', HOST, '/orders', {'order': {'price': 10, 'qty': 2, 'QTY': 2000}}) is None
    assert order_amount([MAPPED], 'POST', HOST, '/orders', {'order': {'price': 10, 'qty': 2}}) == 20.0


@pytest.mark.parametrize('body,allowed', [
    ('{"order":{"price":100,"qty":5}}', True),                  # 500 within the limit
    ('{"order":{"price":100,"qty":5,"QTY":5000}}', False),      # a folded repeat: no amount, refused
    ('{"order":{"price":100,"qty":5000,"qty":5}}', False),      # an exact repeat: no amount, refused
])
def test_a_repeated_key_order_is_refused_by_the_delegations_amount_limit(case, body, allowed):
    """With no amount, an order is outside a delegation's per-order limit (#1832, fail closed)."""
    from test_delegation_caps_1832 import order_check
    c = case
    _row, request = order_check(c, {'order': {'price': 1, 'qty': 1}})
    request = {**request, 'bodyText': body}
    sent = []
    decision = run_due(c, sent, request=request)
    assert decision['allow'] is allowed and (sent == [request]) is allowed


# --- blind re-review: every line a Work knows, and a line run, keep the caps ----------------------------------------

def test_a_work_that_read_a_capped_line_and_then_another_must_still_name_a_line(case):
    from test_continuous_line_1218 import schedule
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    commanded(c, capped, day_loss_limit=100)
    other = open_line(c, 'Notes')
    run = steered_lineless_run(c)
    handler = c.service.preparations_service.line_handler(run)
    handler({'action': 'read', 'line': capped})
    handler({'action': 'read', 'line': other})  # the newest line read has no caps
    with pytest.raises(ToolError) as refused:
        schedule(c, run, 'none', **hourly(c))
    assert refused.value.code == 'line_capped_unnamed'


def test_a_line_known_from_a_handed_brief_or_revision_counts_too(case):
    from test_continuous_line_1218 import schedule
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    commanded(c, capped, day_loss_limit=100)
    run = steered_lineless_run(c)
    # Not the model's own read (no ``held``): a brief or revision handed to the run.
    c.service.preparations_service._record_line_read(run['id'], c.service.lines.readable(capped))
    with pytest.raises(ToolError) as refused:
        schedule(c, run, 'none', **hourly(c))
    assert refused.value.code == 'line_capped_unnamed'


@pytest.mark.parametrize('named', [None, 'none'])
def test_an_unattended_run_of_a_capped_lines_row_cannot_leave_the_line_out(case, named):
    """Not the owner-typed #1169 refusal: a line's own scheduled run, with nothing read, is held to its line's caps.

    An unsteered run only schedules its line's next piece (#938), which stays in the line.  A run the owner steered
    may start other work (#984); leaving its line out of that work is refused.
    """
    from test_continuous_line_1218 import schedule
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    source = c.store.enqueue('also watch it hourly', 'owner-steer', 'telegram:g', '1', owner_typed=True, owner_words=True)
    assert c.store.add_steer(run['id'], source, 'also watch it hourly')
    assert c.store.claim_steers(run['id']) == ['also watch it hourly']
    assert c.service.owner_steer_words(run) and not c.service.owner_typed_work(run)
    assert c.service.preparations_service.held_line(run['id']) is None  # nothing read: not the #1169 path
    with pytest.raises(ToolError) as refused:
        schedule(c, run, named, offer='Watch the account hourly', goal='Sell on the stop rule', every_minutes='60',
                 until=at(c.preps.owner_day_end(c.clock[0]) + 6 * 3600))
    assert refused.value.code == 'line_capped_unnamed'


# --- review: a judgment's line input attributes nothing; a line run keeps its work on its line ----------------------

def test_a_line_given_only_as_judgment_input_does_not_hold_the_work(case):
    """The daily plan and the look back are shown every line's history; that call cannot act on a line."""
    from test_continuous_line_1218 import schedule
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    commanded(c, capped, day_loss_limit=100)
    job = owner(c, 'Remind me to call the dentist', 'judgment-input-only')
    helper = c.service.preparations_service
    helper.record_line_judgment_reads(job['id'], json.dumps({'lines': [c.service.lines.readable(capped)]}))
    assert helper.capped_line_of(job) is None
    assert schedule(c, job, 'none', offer='Remind me', goal='Remind the owner to call the dentist')['line_id'] is None
    # The model's own read of the same line still holds it.
    helper.line_handler(job)({'action': 'read', 'line': capped})
    assert helper.capped_line_of(job) == capped


def test_a_day_plan_proposal_for_unrelated_work_is_accepted_while_a_line_is_capped(case):
    from personal_agent.preparations_service import DAY_PLAN_GOAL
    from test_continuous_line_1218 import schedule
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    observe(c, capped, 850)
    commanded(c, capped, day_loss_limit=100)
    plan = c.preps.create(kind='prepare', goal=DAY_PLAN_GOAL, due_at=c.clock[0] + 60, timezone='Asia/Seoul',
                          recurrence='daily', channel='web', created_from=None, state=prep.STATE_SCHEDULED,
                          accepted_by=prep.ACCEPTED_DAY_PLAN, origin=prep.ORIGIN_DAY_PLAN)
    run = run_of(c, plan)
    helper = c.service.preparations_service
    helper.day_plan_on = lambda: True
    assert helper.day_plan_run(run)
    # The plan run was given the capped line's history as judgment input (``record_plan_line_reads``).
    helper.record_line_judgment_reads(run['id'], json.dumps({'lines': [c.service.lines.readable(capped)]}))
    proposed = schedule(c, run, None, offer='Lunch options near the meeting', goal='Prepare lunch options')
    assert proposed['line_id'] is None and proposed['accepted_by'] == prep.ACCEPTED_DAY_PLAN


def steered_run(c, line):
    row, _root, _capping, _asked = commanded(c, line, day_loss_limit=100)
    run = run_of(c, row)
    source = c.store.enqueue('also watch my notes', 'owner-steer', 'telegram:g', '1', owner_typed=True, owner_words=True)
    assert c.store.add_steer(run['id'], source, 'also watch my notes')
    assert c.store.claim_steers(run['id']) == ['also watch my notes']
    return run


def test_a_run_of_a_capped_lines_row_cannot_move_its_work_to_another_line(case):
    from test_continuous_line_1218 import schedule
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    other = open_line(c, 'Notes')
    run = steered_run(c, capped)
    judges(c, words=False)  # the owner's own words in this run do not ask to move the work to another line
    with pytest.raises(ToolError) as refused:
        schedule(c, run, other, offer='Watch the notes hourly', goal='Sell on the stop rule', every_minutes='60',
                 until=at(c.preps.owner_day_end(c.clock[0]) + 6 * 3600))
    assert refused.value.code == 'line_capped_other'
    assert str(refused.value) == msg('lines.refused_line_capped_other', line=capped)


def test_the_owners_own_words_may_move_a_runs_work_to_another_line(case):
    from test_continuous_line_1218 import schedule
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    other = open_line(c, 'Notes')
    run = steered_run(c, capped)
    asked = judges(c, words=True)
    moved = schedule(c, run, other, offer='Watch the notes hourly', goal='Summarize the notes', every_minutes='60',
                     until=at(c.preps.owner_day_end(c.clock[0]) + 6 * 3600))
    assert moved['line_id'] == other
    assert any(repr(capped) in change and repr(other) in change for _words, change in asked)


# --- blind re-review at 009fc74e: attribution at the payment gate, owner-typed Works, proposals, steers, the query ---

def test_a_lineless_command_rows_run_that_reads_a_capped_line_is_capped_at_the_payment_gate(case):
    """Item 1: the row names no line, but its run read the capped line: the run's actions are that line's."""
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    commanded(c, line, day_loss_limit=100)
    plain = follow_up(c, owner(c, COMMAND, 'trade-plain'), None)
    assert plain['line_id'] is None
    run = run_of(c, plain)
    c.service.preparations_service.line_handler(run)({'action': 'read', 'line': line})
    assert gate(c, run, argument='buy 9') is None
    refused_with(c, run, owner_roots.LOSS_CAP_DAY)


def test_a_lineless_row_under_an_unbounded_delegation_is_capped_by_the_line_its_run_read(case):
    from test_owner_root_delegation_1704 import still_row
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    delegate(c, line, effects=['browser'], day_loss_limit=100)
    delegate(c)  # uncapped, bound to no line, covers api_request
    switch(c, True)
    run = run_of(c, still_row(c))
    assert gate(c, run, argument='buy 1')  # nothing attributes it to the line yet: the delegation covers it
    c.service.preparations_service._record_line_read(run['id'], c.service.lines.readable(line))
    assert gate(c, run, argument='buy 9') is None
    refused_with(c, run, owner_roots.LOSS_CAP_DAY, argument='buy 2')


def test_a_check_attributed_to_a_capped_line_is_refused_on_the_mutate_path(case):
    c = case
    line = open_line(c, 'Account')
    row = setup_check(c, line=None)  # the owner accepted it: an owner command root, no line of its own
    observe(c, line, 1000)
    observe(c, line, 880)
    delegate(c, line, effects=['browser'], day_loss_limit=100)
    switch(c, True)
    with c.store.db() as db:
        prep.record_line_attribution(db, row['id'], [line], 'source-work', c.clock[0])
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    sent = []
    decision = run_due(c, sent)
    assert not decision['allow'] and sent == [] and receipts(c, row) == []
    assert msg('owner_roots.refusal_loss_cap_day') in decision['reason']


def test_the_owners_own_typed_work_sets_up_unrelated_work_after_reading_a_capped_line(case):
    """Item 2: the owner's own typed Work is the owner present; its reads do not hold it to the line."""
    from test_continuous_line_1218 import schedule
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    commanded(c, line, day_loss_limit=100)
    job = owner(c, 'Remind me to call the dentist at 3', 'dentist')
    c.service.preparations_service.line_handler(job)({'action': 'read', 'line': line})
    reminder = schedule(c, job, 'none', kind='reminder', offer='Call the dentist', goal='Remind the owner to call the dentist')
    assert reminder['line_id'] is None and reminder['state'] == prep.STATE_SCHEDULED
    with c.store.db() as db:
        assert prep.attributed_lines(db, reminder['id']) == []  # the owner's own Work attributes nothing


def test_a_scheduled_unwind_the_owner_typed_runs_and_pauses_at_the_cap_until_the_owner_continues(case):
    """Option (b): an unwind scheduled in the line runs as the line's work; at a reached cap it pauses like every
    order of the line (D10: no content-based exit), and the owner continues at that time."""
    from test_continuous_line_1218 import schedule
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    commanded(c, line, day_loss_limit=100)
    job = owner(c, 'Sell everything at 9 tomorrow', 'scheduled-unwind')
    c.service.preparations_service.line_handler(job)({'action': 'read', 'line': line})
    unwind = schedule(c, job, line, offer='Sell everything', goal='Sell every held position of the account')
    assert unwind['state'] == prep.STATE_SCHEDULED and unwind['line_id'] == line
    run = run_of(c, unwind)
    observe(c, line, 850)
    refused_with(c, run, owner_roots.LOSS_CAP_DAY, argument='sell all')
    continue_words(c, line)
    assert gate(c, run, argument='sell all')


def test_a_proposal_from_a_work_holding_a_capped_line_stays_capped_once_accepted(case):
    """Item 4: a proposal acts under no root until accepted; once the owner accepts it, it runs as the line's work."""
    from test_continuous_line_1218 import schedule
    c = case
    line = open_line(c, 'Account')
    observe(c, line, 1000)
    observe(c, line, 850)
    commanded(c, line, day_loss_limit=100)
    # A Work the owner's own typed message did not start (here a message that is not the owner's words): what it
    # sets up is a proposal.
    work_id = c.store.enqueue('Rebalance the account', 'not-owner-typed')
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work_id,))
    work = c.store.job(work_id)
    assert not c.service.owner_typed_work(work)
    c.service.preparations_service.line_handler(work)({'action': 'read', 'line': line})
    proposal = schedule(c, work, None, offer='Rebalance the account', goal='Buy back the position')
    assert proposal['state'] == prep.STATE_PROPOSED and proposal['line_id'] is None
    accepted = c.preps.accept(proposal['id'], prep.ACCEPTED_OWNER_REQUEST)
    assert accepted['state'] == prep.STATE_SCHEDULED and accepted['line_id'] is None
    later = run_of(c, accepted)
    assert gate(c, later, argument='buy 9') is None
    refused_with(c, later, owner_roots.LOSS_CAP_DAY)


def test_moving_work_to_another_line_judges_only_the_steers_this_run_received(case):
    """Item 5: a steer an earlier Work of the slot received does not move this Work's new work off its line."""
    from test_continuous_line_1218 import schedule
    c = case
    capped = open_line(c, 'Account')
    observe(c, capped, 1000)
    other = open_line(c, 'Notes')
    run = steered_run(c, capped)
    asked = judges(c, words=True)
    later_key = prep.slot_key(run['request_key']) + prep.CONTINUATION_SEPARATOR + 'later-work'
    later = c.store.job(c.store.enqueue('continue the run', later_key))
    with c.store.db() as db:  # the later Work now runs the slot (as a continuation does)
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (later['id'],))
        db.execute('UPDATE preparations SET last_run_job_id=? WHERE last_run_job_id=?', (later['id'], run['id']))
    later = c.store.job(later['id'])
    assert c.service.owner_steer_words(later)  # the slot's earlier Work received a steer; this one received none
    with pytest.raises(ToolError) as refused:
        schedule(c, later, other, offer='Watch the notes hourly', goal='Summarize the notes', every_minutes='60',
                 until=at(c.preps.owner_day_end(c.clock[0]) + 6 * 3600))
    assert refused.value.code == 'line_capped_other'
    assert not any(repr(other) in change for _words, change in asked)


@pytest.mark.parametrize('query', ['qty=1000', 'QTY=1000', 'order=1', 'ｑｔｙ=1000', 'price=1&ref=x'])
def test_an_order_field_in_the_query_gives_no_amount(query):
    """Item 3: a provider may read the quantity from the query; the amount is not one of two values."""
    body = '{"order":{"price":10,"qty":1}}'
    assert order_amount([MAPPED], 'POST', HOST, '/orders', body) == 10.0
    assert order_amount([MAPPED], 'POST', HOST, '/orders', body, query) is None
    assert order_amount([MAPPED], 'POST', HOST, '/orders', body, 'ref=x&page=2') == 10.0


@pytest.mark.parametrize('query,allowed', [('', True), ('ref=x', True), ('qty=5000', False), ('QTY=5000', False)])
def test_a_check_order_with_its_quantity_in_the_query_is_refused_by_the_amount_limit(case, query, allowed):
    """Item 3 on the check path: body qty 5 (500, within the limit) with a quantity in the query has no amount."""
    from test_delegation_caps_1832 import order_check
    c = case
    _row, request = order_check(c, {'order': {'price': 100, 'qty': 5}})
    if query:
        request = {**request, 'query': query}
    sent = []
    decision = run_due(c, sent, request=request)
    assert decision['allow'] is allowed and (sent == [request]) is allowed
