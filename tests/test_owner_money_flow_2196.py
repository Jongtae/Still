"""#2196: money the owner says they moved is no loss, and nothing else can make it so.

Evidence class: local deterministic, through the real payment gate, ledger and owner-act path.  The one
judgment is scripted; whether a live model reads such messages right is measured apart.
"""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from personal_agent import line_ledger as ll, owner_acts, owner_roots
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import delegate, gate, trips
from test_line_ledger_caps_1871 import run, snapshots

#: The live map (2026-12-24): value, cash and open P&L; no realised P&L and no flow figure.
MAP = {'total_value': '$.value', 'cash': '$.cash', 'open_pnl': '$.open'}


def at(value, cash=None, open_pnl=0):
    return {'value': value, 'cash': value if cash is None else cash, 'open': open_pnl}


def ledger_service(case):
    return case.service.preparations_service.ledger_service


def judge(case, answer, seen=None, moved='unstated', moved_amount=''):
    """The one owner-act judgment, scripted: ``answer`` for the first item of the kind it names."""
    def owner_act_answer(act, items, target='', work_id=None, exchange=''):
        if seen is not None:
            seen.append(SimpleNamespace(act=act, items=items, target=target, exchange=exchange))
        kind, verdict = answer
        item = next((item for item in items if item['kind'] == kind), None)
        return {'item': item['id'], 'answer': verdict, 'rest': '', 'parts': [], 'moved': moved,
                'moved_amount': moved_amount} if item else None
    case.service.decision_judge.owner_act_answer = owner_act_answer


def say(case, text, key, answer, seen=None, **stated):
    """The owner types ``text``; returns what they are told, or None when it settled nothing."""
    judge(case, answer, seen, **stated)
    job = owner(case, text, key)
    found = case.service.owner_acts.read(job, text, before=case.clock[0])
    return case.service.owner_acts.settle(found, job)['text'] if found else None


WITHDREW, NOT_ME = (owner_acts.KIND_FLOW, 'approve'), (owner_acts.KIND_FLOW, 'decline')


def test_the_live_withdrawal_blocks_orders_until_the_owner_says_so(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_pct=2, cumulative_loss_pct=10)
    snapshots(case, line, MAP, at(512356), at(512356), at(212356))
    work = run(case)
    assert gate(case, work) is None, 'the withdrawal reads as a loss'
    assert {row['cap'] for row in trips(case)} == {owner_roots.LOSS_CAP_DAY, owner_roots.LOSS_CAP_CUMULATIVE}
    told = say(case, 'Yes, I took it out', 'said', WITHDREW)
    assert '300,000' in told and '막힌 자동 주문은 없어요' in told
    assert trips(case) == [], 'both latches would not have been set without the withdrawal'
    assert gate(case, work, argument='buy 2')
    # A later day measures the cumulative loss from the same start.
    case.clock[0] = case.preps.owner_day_end(case.clock[0]) + 60
    snapshots(case, line, MAP, at(212356))
    assert gate(case, work, argument='buy 3')


def test_a_real_loss_beside_the_withdrawal_still_counts_against_what_is_left(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, MAP, at(1000), at(500))
    say(case, 'I took it out', 'said', WITHDREW)
    work = run(case)
    snapshots(case, line, MAP, at(451, cash=0, open_pnl=-49))
    assert gate(case, work)
    snapshots(case, line, MAP, at(450, cash=0, open_pnl=-50))
    assert gate(case, work, argument='buy 2') is None, 'ten percent of the 500 that is left'


def test_a_deposit_the_owner_says_they_made_no_longer_hides_a_loss(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(1500), at(1390, cash=500, open_pnl=-110))
    work = run(case)
    assert gate(case, work), 'the deposit hides the loss'
    told = say(case, 'I put money in', 'said', WITHDREW)
    assert '500' in told and '멈춰 있어요' in told
    assert gate(case, work, argument='buy 2') is None


@pytest.mark.parametrize('rows,why', [
    ([at(1000, cash=0, open_pnl=0), at(700, cash=0, open_pnl=-300)], 'a fall in something held moves no cash'),
    ([at(1000), at(1000, cash=400)], 'a purchase moves cash and not value'),
    ([at(1000, cash=0, open_pnl=-300), at(1000, cash=1000)], 'a sale at a loss moves cash and not value'),
    ([at(1000), at(995)], 'a fee or interest is too small to ask about'),
    ([at(1000), at(700, cash=650)], 'cash and value moved by different amounts'),
])
def test_what_trading_does_is_never_offered_as_moved_money(case, rows, why):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, *rows)
    seen = []
    assert say(case, 'I took it out', 'said', WITHDREW, seen) is None, why
    assert not seen, 'nothing open: no judgment is asked'


def test_a_round_trip_still_sent_between_two_reads_is_not_offered(case):
    """Bought and sold at a loss between two reads: value and cash fall together, as a withdrawal would."""
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000))
    with case.store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES ('w','api_dispatch','observed',?,?)",
                   ('{"evidence":{"identity":"fixture","effect":"payment"}}', case.clock[0]))
    case.clock[0] += 1
    snapshots(case, line, MAP, at(700))
    assert say(case, 'I took it out', 'said', WITHDREW) is None
    assert gate(case, run(case)) is None


@pytest.mark.parametrize('changes', [{'owner_typed': 0}, {'request_key': 'preparation:row:1', 'owner_typed': 0}])
def test_only_a_message_the_owner_typed_records_a_flow(case, changes):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    job = {**owner(case, 'The owner took it out', 'w'), **changes}
    ledger = ledger_service(case)
    with case.store.db() as db:
        [step] = ledger.open_steps(db)
    with case.store.db() as db:
        db.execute('UPDATE jobs SET owner_typed=0 WHERE id=?', (job['id'],))
    assert ledger.flow_items(job) == []
    assert ledger.record_owner_flow(job, {'refs': step['refs']}, True) is None
    with case.store.db() as db:
        assert ledger.ledger.owner_flows(line, db) == []


def test_the_owner_saying_no_closes_the_question_while_no_limit_holds(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=500)
    snapshots(case, line, MAP, at(1000), at(700))
    assert '그대로 들어가요' in say(case, 'No, not me', 'no', NOT_ME)
    seen = []
    assert say(case, 'I took it out', 'again', WITHDREW, seen) is None and not seen


def test_a_mistaken_no_can_be_put_right_while_it_holds_orders(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    work = run(case)
    say(case, 'No, not me', 'no', NOT_ME)
    assert gate(case, work) is None
    assert '막힌 자동 주문은 없어요' in say(case, 'Sorry, it was me', 'again', WITHDREW)
    assert gate(case, work, argument='buy 2')


def test_a_withdrawal_told_weeks_later_still_frees_a_cumulative_limit(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    work = run(case)
    assert gate(case, work) is None
    case.clock[0] += 20 * 86400
    assert '막힌 자동 주문은 없어요' in say(case, 'I took it out back then', 'late', WITHDREW)


def test_taking_out_gains_never_blocks_a_line_that_lost_nothing(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, MAP, at(1000), at(2000, cash=0, open_pnl=1000), at(2000), at(1000))
    work = run(case)
    say(case, 'I took it out', 'said', WITHDREW)
    assert gate(case, work), 'half of what was invested is left, with no loss on it'
    snapshots(case, line, MAP, at(451, cash=0, open_pnl=-549))
    assert gate(case, work, argument='buy 2')
    snapshots(case, line, MAP, at(450, cash=0, open_pnl=-550))
    assert gate(case, work, argument='buy 3') is None, 'ten percent of the 500 still invested'


def test_a_withdrawal_keeps_the_loss_the_same_share_of_what_is_left(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, MAP, at(1000), at(940, cash=0, open_pnl=-60), at(940), at(440))
    work = run(case)
    say(case, 'I took it out', 'said', WITHDREW)
    assert gate(case, work), 'six percent before and after'


def test_a_small_balance_is_judged_exactly(case):
    """Codex P2 on #2197: a rounded capital made a loss of what was only withdrawn."""
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, MAP, at(0.01), at(0.006))
    say(case, 'I took it out', 'said', WITHDREW)
    assert gate(case, run(case))


def test_what_the_owner_reads_of_an_endless_share_is_short(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, MAP, at(1000), at(997, cash=0, open_pnl=-3), at(997), at(400))
    say(case, 'I took it out', 'said', WITHDREW)
    snapshots(case, line, MAP, at(300, cash=0, open_pnl=-100))
    assert gate(case, run(case)) is None
    from test_delegation_caps_1832 import cap_messages
    import re
    assert not re.search(r'\d\.\d{3,}', '\n'.join(cap_messages(case)) + ledger_service(case).text(line))
    assert ll.amount(Decimal('0.123456789012345678')) == '0.123456789012345678', 'a reported figure is never changed'


def test_an_amount_limit_counts_all_that_was_lost(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=60)
    snapshots(case, line, MAP, at(1000), at(940, cash=0, open_pnl=-60), at(940), at(440))
    assert '멈춰 있어요' in say(case, 'I took it out', 'said', WITHDREW)


def test_emptying_the_account_and_putting_the_money_back_leaves_no_block(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, MAP, at(1000), at(0))
    work = run(case)
    assert gate(case, work) is None
    assert '잴 수 없어' in say(case, 'I took it all out', 'out', WITHDREW)
    snapshots(case, line, MAP, at(1000))
    assert say(case, 'I put it back', 'in', WITHDREW)
    assert gate(case, work, argument='buy 2')


def test_the_receipt_covers_a_line_of_the_account_with_a_loss_of_its_own(case):
    first, second = open_line(case, 'Account'), open_line(case, 'Other')
    delegate(case, first, day_loss_limit=100)
    delegate(case, second, day_loss_limit=50)
    snapshots(case, first, MAP, at(1000), at(700))
    snapshots(case, second, MAP, at(1000), at(940, cash=0, open_pnl=-60))
    assert '멈춰 있어요' in say(case, 'I took it out', 'said', WITHDREW)


def test_a_refusal_measured_before_the_answer_and_written_after_it_does_not_hold(case):
    line = open_line(case, 'Account')
    root = delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    say(case, 'I took it out', 'said', WITHDREW)
    authority = case.service.payment_authority
    with case.store.db() as db:
        authority._note_cap_trip(db, {'root': root, 'line': line, 'code': owner_roots.LOSS_CAP_CUMULATIVE,
                                      'window': owner_roots.CUMULATIVE_WINDOW, 'loss': '300', 'limit': 100,
                                      'limits': ('cumulative_loss_limit',), 'row': None})
    authority.flush_cap_trips()
    assert trips(case) == [] and gate(case, run(case))


def test_a_latch_set_by_reported_results_is_never_ended_by_an_older_flow(case):
    """Codex P1 on #2197: the map later reports realised P&L, and a rise in value hides the reported loss."""
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    say(case, 'I took it out', 'said', WITHDREW)
    work = run(case)
    assert gate(case, work)
    case.clock[0] = case.preps.owner_day_end(case.clock[0]) + 60
    results = {**MAP, 'realised_pnl': '$.closed'}
    snapshots(case, line, results, {**at(1000), 'closed': 0}, {**at(1500), 'closed': -150})
    assert gate(case, work, argument='buy 2') is None
    assert [row['cap'] for row in trips(case)] == [owner_roots.LOSS_CAP_DAY]
    snapshots(case, line, results, {**at(1500), 'closed': 0})
    assert gate(case, work, argument='buy 3') is None, 'the latch outlives the recovery'


def test_a_flow_of_another_day_ends_no_latch_of_today(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    say(case, 'I took it out', 'said', WITHDREW)
    case.clock[0] = case.preps.owner_day_end(case.clock[0]) + 60
    snapshots(case, line, MAP, at(700, cash=0), at(550, cash=0, open_pnl=-150))
    work = run(case)
    assert gate(case, work) is None and len(trips(case)) == 1
    snapshots(case, line, MAP, at(700, cash=0))
    assert gate(case, work, argument='buy 2') is None


@pytest.mark.parametrize('status,resolution,offered', [
    ('rejected', None, True), ('cancelled', None, True), ('observed', 'not-applied', True), ('observed', None, False)])
def test_an_order_that_never_ran_explains_nothing(case, status, resolution, offered):
    import json
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000))
    with case.store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES ('w','api_dispatch',?,?,?)",
                   (status, json.dumps({'evidence': {'identity': 'fixture', 'effect': 'payment', 'resolution': resolution}}),
                    case.clock[0]))
    case.clock[0] += 1
    snapshots(case, line, MAP, at(700))
    assert (say(case, 'I took it out', 'said', WITHDREW) is not None) is offered


@pytest.mark.parametrize('stated,agrees', [
    ({'moved': 'out', 'moved_amount': '300'}, True), ({'moved': 'out'}, True), ({'moved_amount': '300.0'}, True),
    ({'moved': 'out', 'moved_amount': '200'}, False), ({'moved': 'in', 'moved_amount': '300'}, False),
    ({'moved': 'in'}, False), ({'moved_amount': 'about 300'}, False), ({'moved': 'elsewhere'}, False)])
def test_a_yes_to_another_amount_or_direction_records_nothing(case, stated, agrees):
    """The live model said yes to "I took out 200" and "I put in 300" for a withdrawal of 300; code compares them."""
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    assert (say(case, 'said', 'said', WITHDREW, **stated) is not None) is agrees
    assert bool(gate(case, run(case))) is agrees


def test_the_judgment_is_asked_for_the_stated_money_only_while_a_step_is_open():
    from personal_agent.conversation_handoff import OWNER_ACT_MONEY, OWNER_ACT_QUESTION, ConversationJudgments
    asked = []

    class Engine:
        def structured(self, context, question, schema, shape):
            asked.append((question, schema['required']))
            raise RuntimeError('stop')
    judgments = ConversationJudgments(Engine())
    for kind in (owner_acts.KIND_FLOW, owner_acts.KIND_STEP):
        with pytest.raises(RuntimeError):
            judgments.owner_act_answer('yes', [{'id': 'item-1', 'kind': kind, 'shown_text': 's', 'shown_at': 'now',
                                                'expires_at': 'no expiry', 'answers': 'a'}])
    assert asked[0][0] == OWNER_ACT_QUESTION + OWNER_ACT_MONEY and {'moved', 'moved_amount'} <= set(asked[0][1])
    assert asked[1] == (OWNER_ACT_QUESTION, ['item', 'answer', 'rest', 'parts'])


def test_a_step_is_recorded_once_and_a_second_equal_one_needs_its_own_answer(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700), at(400))
    say(case, 'I took it out', 'one', WITHDREW)
    with case.store.db() as db:
        flows = ledger_service(case).ledger.owner_flows(line, db)
        left = ledger_service(case).open_steps(db)
    assert [flow['amount'] for flow in flows] == ['-300'] and len(left) == 1
    assert gate(case, run(case)) is None, 'the other 300 still counts'
    stale = ledger_service(case).record_owner_flow(owner(case, 'yes', 'two'), {'refs': [
        {'line': line, 'before': flows[0]['before_read'], 'after': flows[0]['after_read']}]}, True)
    assert '아무것도 바꾸지 않았어요' in stale


def test_the_owner_takes_it_back_in_the_next_message(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    say(case, 'I took it out', 'said', WITHDREW)
    work = run(case)
    assert gate(case, work)
    saved = (owner_acts.KIND_FLOW_SAVED, 'approve')
    assert not say(case, 'Thanks', 'thanks', saved), 'a yes to what already applies says nothing'
    with case.store.db() as db:
        flow = ledger_service(case).ledger.owner_flows(line, db)[0]
    assert '되돌렸어요' in ledger_service(case).undo_owner_flow(owner(case, 'undo', 'undo'), flow['work_id'])
    assert gate(case, work, argument='buy 2') is None


def test_a_latch_a_real_loss_also_set_stays(case):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    # The loss of 150 was reached first, and recovered; the latch outlives the recovery (#1832).
    snapshots(case, line, MAP, at(1000), at(850, cash=0, open_pnl=-150))
    work = run(case)
    assert gate(case, work) is None
    snapshots(case, line, MAP, at(1000, cash=1000), at(700))
    assert '멈춰 있어요' in say(case, 'I took it out', 'said', WITHDREW)
    assert [row['cap'] for row in trips(case)] == [owner_roots.LOSS_CAP_CUMULATIVE]
    assert gate(case, work, argument='buy 2') is None


def test_a_latch_written_after_the_recovery_still_stands_for_the_loss_that_set_it(case):
    """Codex P1 on #2197: a latch can be written later than the read that set it."""
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(850, cash=0, open_pnl=-150))
    work = run(case)
    assert gate(case, work) is None
    snapshots(case, line, MAP, at(1000, cash=1000), at(1000, cash=1000), at(700))
    with case.store.db() as db:
        db.execute('UPDATE owner_root_cap_trips SET created_at=?', (case.clock[0],))
    assert '멈춰 있어요' in say(case, 'I took it out', 'said', WITHDREW)
    assert gate(case, work, argument='buy 2') is None


def said(case, key):
    with case.store.db() as db:
        return db.execute('SELECT id FROM jobs WHERE request_key=?', (key,)).fetchone()['id']


def test_taking_it_back_sets_the_latch_again_even_after_a_recovery(case):
    """Codex P1 on #2197: a retracted withdrawal was a real breach, and its latch outlives a recovery (#1832)."""
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    work = run(case)
    assert gate(case, work) is None
    before = trips(case)
    say(case, 'I took it out', 'said', WITHDREW)
    assert trips(case) == []
    snapshots(case, line, MAP, at(1000, cash=700, open_pnl=300))
    ledger_service(case).undo_owner_flow(owner(case, 'undo', 'undo'), said(case, 'said'))
    assert trips(case) == before
    assert gate(case, work, argument='buy 2') is None


@pytest.mark.parametrize('undone,holds', [('one', True), ('two', True)])
def test_a_latch_two_flows_ended_comes_back_with_either(case, undone, holds):
    line = open_line(case, 'Account')
    delegate(case, line, cumulative_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700), at(400))
    work = run(case)
    assert gate(case, work) is None
    before = trips(case)
    say(case, 'I took it out', 'one', WITHDREW)
    assert trips(case) == before, 'the other 300 alone still reaches the limit'
    say(case, 'I took that out too', 'two', WITHDREW)
    assert trips(case) == []
    ledger_service(case).undo_owner_flow(owner(case, 'undo', 'undo'), said(case, undone))
    assert bool(trips(case)) is holds
    say(case, 'I did take it out', 'again', WITHDREW)
    assert trips(case) == [], 'said again, the money alone explains it again'


def test_the_receipt_says_orders_are_held_when_any_line_of_the_account_is(case):
    """Codex P1 on #2197: the first line is free, the second line's stricter limit is still reached."""
    first, second = open_line(case, 'Account'), open_line(case, 'Other')
    delegate(case, first, day_loss_limit=100)
    delegate(case, second, day_loss_limit=50)
    start = case.clock[0]
    for line in (first, second):
        case.clock[0] = start
        snapshots(case, line, MAP, at(1000), at(700), at(625, cash=0, open_pnl=-75))
    assert '멈춰 있어요' in say(case, 'I took it out', 'said', WITHDREW)


def test_two_lines_on_one_account_are_one_answer(case):
    first, second = open_line(case, 'Account'), open_line(case, 'Other')
    delegate(case, first, day_loss_limit=100)
    delegate(case, second, day_loss_limit=100)
    start = case.clock[0]
    for line in (first, second):
        case.clock[0] = start
        snapshots(case, line, MAP, at(1000), at(700))
    seen = []
    say(case, 'I took it out', 'said', WITHDREW, seen)
    assert len(seen[0].items) == 1
    with case.store.db() as db:
        assert [len(ledger_service(case).ledger.owner_flows(line, db)) for line in (first, second)] == [1, 1]


def test_two_equal_movements_two_lines_read_apart_need_an_answer_each(case):
    """Codex P1 on #2197: one line read 1000 to 700, the other the later 700 to 400."""
    first, second = open_line(case, 'Account'), open_line(case, 'Other')
    delegate(case, first, day_loss_limit=100)
    delegate(case, second, day_loss_limit=100)
    snapshots(case, first, MAP, at(1000), at(700))
    case.clock[0] -= 1
    snapshots(case, second, MAP, at(700), at(400))
    seen = []
    say(case, 'I took it out', 'said', WITHDREW, seen)
    assert len(seen[0].items) == 2
    with case.store.db() as db:
        assert sorted(len(ledger_service(case).ledger.owner_flows(line, db)) for line in (first, second)) == [0, 1]


def test_equal_values_with_another_amount_behind_them_are_not_one_step(case):
    """Codex P1 on #2197: one line saw 300 leave, the other 300 arrive while something held lost 600."""
    first, second = open_line(case, 'Account'), open_line(case, 'Other')
    delegate(case, first, day_loss_limit=100)
    delegate(case, second, day_loss_limit=100)
    start = case.clock[0]
    snapshots(case, first, MAP, at(1000), at(700))
    case.clock[0] = start
    snapshots(case, second, MAP, at(1000, cash=0), at(700, cash=300, open_pnl=-600))
    with case.store.db() as db:
        steps = {step['refs'][0]['line']: (step['amount'], step['refs']) for step in ledger_service(case).open_steps(db)}
    assert {line: step[0] for line, step in steps.items()} == {first: -300, second: 300}
    job = owner(case, 'I took it out', 'said')
    ledger_service(case).record_owner_flow(job, {'refs': steps[first][1]}, True)
    with case.store.db() as db:
        assert ledger_service(case).ledger.owner_flows(second, db) == [], 'the loss of 600 is untouched'


def test_a_run_reads_the_step_and_that_only_the_owners_words_record_it(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, MAP, at(1000), at(700))
    assert '300' in ledger_service(case).text(line) and '반영했다고 말하지 마세요' in ledger_service(case).text(line)
    say(case, 'I took it out', 'said', WITHDREW)
    assert '반영했다고 말하지 마세요' not in ledger_service(case).text(line)


def test_a_map_with_its_own_flow_figure_is_left_to_it():
    rows = [{'id': index, 'spec_digest': 'd', 'figures': {ll.VALUE: str(value), ll.CASH: str(value), ll.NET_EXTERNAL_FLOW: '0'}}
            for index, value in enumerate((1000, 700))]
    assert ll.LineLedger.money_steps(rows) == []
    for row in rows:
        row['figures'].pop(ll.NET_EXTERNAL_FLOW)
    assert ll.LineLedger.money_steps(rows)[0][2] == Decimal(-300)


def test_the_written_judgment_cases_load_and_score_what_the_message_states():
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / 'evals'))
    from agentos_eval import judgments
    cases = {case['id']: case for case in judgments.load_cases(root / 'evals/judgments/cases-v8-2196-money-moved.json')['cases']}
    # The kept cases ask what is shipped: an edit of the item's wording needs the cases, and their live run, renewed.
    assert {item['answers'] for case in cases.values() for item in case['input']['items']} == {
        owner_acts.ANSWERS[owner_acts.KIND_FLOW], owner_acts.ANSWERS[owner_acts.KIND_FLOW_SAVED]}
    less = cases['money-moved-states-less']
    said = {'item': 'item-1', 'answer': 'approve', 'moved': 'out'}
    assert judgments._score(less, {**said, 'moved_amount': '200000'}, 'decided')[0]
    assert not judgments._score(less, {**said, 'moved_amount': '300000'}, 'decided')[0], 'copied from the item'
