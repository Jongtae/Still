"""Cash-flow-adjusted loss enforcement through the existing payment gate (#1871)."""
from decimal import Decimal

import pytest

from personal_agent import line_ledger as ll, owner_roots
from personal_agent.draft_formats import LedgerRead
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import HOST, case  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import cap_messages, delegate, gate, trips
from test_owner_root_delegation_1704 import run_of, still_row


def snapshots(case, line, values, *answers, source='fixture'):
    read = {'host': HOST, 'path': '/account', 'params': {}, 'values': values}
    ledger = ll.LineLedger(case.store, lambda: case.clock[0])
    for answer in answers:
        ledger.record(line, source, read, answer, {})
        case.clock[0] += 1


TOTAL = {'total_value': '$.value'}
FLOW = {**TOTAL, 'net_external_flow': '$.transfers'}
PNL = {**TOTAL, 'realised_pnl': '$.closed', 'open_pnl': '$.unrealized'}


def run(case):
    switch(case, True)
    return run_of(case, still_row(case))


def test_withdrawal_does_not_reach_an_amount_cap(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, FLOW, {'value': 1000, 'transfers': 0}, {'value': 800, 'transfers': -200})
    assert gate(case, run(case))
    assert trips(case) == []


def test_deposit_does_not_hide_loss_in_reported_pnl(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, PNL, {'value': 1000, 'closed': 10, 'unrealized': 20},
              {'value': 1100, 'closed': 35, 'unrealized': -105})
    assert gate(case, run(case)) is None
    assert [(row['cap'], row['loss']) for row in trips(case)] == [(owner_roots.LOSS_CAP_DAY, '100')]
    assert gate(case, owner(case, 'Close the whole position now', 'unwind'), argument='sell all')


def test_daily_share_uses_the_new_days_opening_value(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_pct=10, day_loss_limit=200)
    snapshots(case, line, FLOW, {'value': 1000, 'transfers': 0})
    case.clock[0] = case.preps.owner_day_end(case.clock[0]) + 60
    snapshots(case, line, FLOW, {'value': 500, 'transfers': -500}, {'value': 451, 'transfers': -500})
    work = run(case)
    assert gate(case, work)
    snapshots(case, line, FLOW, {'value': 450, 'transfers': -500})
    assert gate(case, work, argument='buy 2') is None
    assert [(row['cap'], row['cap_limit']) for row in trips(case)] == [(owner_roots.LOSS_CAP_DAY, 50)]
    assert '10%' in cap_messages(case)[0] and '50' in cap_messages(case)[0]


def test_cumulative_share_adjusts_the_original_delegation_baseline_after_narrowing(case):
    line = open_line(case, 'Account')
    snapshots(case, line, FLOW, {'value': 5000, 'transfers': 4000})
    root = delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, FLOW, {'value': 1000, 'transfers': 0}, {'value': 2200, 'transfers': 1000})
    case.service.set_standing_delegation({'narrow': root, 'cumulative_loss_pct': 9})
    snapshots(case, line, FLOW, {'value': 1821, 'transfers': 1000})
    work = run(case)
    assert gate(case, work)
    snapshots(case, line, FLOW, {'value': 1820, 'transfers': 1000})
    assert gate(case, work, argument='buy 2') is None
    assert [(row['cap'], row['cap_limit']) for row in trips(case)] == [(owner_roots.LOSS_CAP_CUMULATIVE, 180)]


def test_unmeasurable_loss_fails_closed_even_with_account_values(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100)
    snapshots(case, line, TOTAL, {'value': 1000}, {'value': 950})
    assert gate(case, run(case)) is None
    assert [row['cap'] for row in trips(case)] == [owner_roots.LOSS_UNKNOWN]


def test_amount_cap_still_applies_when_it_is_tighter_and_gains_do_not_offset_loss(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_limit=100, day_loss_pct=20)
    snapshots(case, line, FLOW, {'value': 1000, 'transfers': 0}, {'value': 1200, 'transfers': 0}, source='other')
    snapshots(case, line, FLOW, {'value': 1000, 'transfers': 0}, {'value': 900, 'transfers': 0})
    assert gate(case, run(case)) is None
    assert [(row['cap'], row['cap_limit']) for row in trips(case)] == [(owner_roots.LOSS_CAP_DAY, 100)]


def test_owner_reviewed_read_accepts_an_external_flow_path():
    read = LedgerRead(host=HOST, path='/account', values=FLOW)
    assert read.model_dump()['values']['net_external_flow'] == '$.transfers'


@pytest.mark.parametrize('pct', [0, -1, 100.01, True, float('inf')])
def test_invalid_share_is_refused(case, pct):
    line = open_line(case, 'Account')
    with pytest.raises(ValueError, match='standing_loss_limit'):
        delegate(case, line, day_loss_pct=pct)


def test_reported_pnl_and_value_supply_a_share_basis_without_a_flow_counter(case):
    line = open_line(case, 'Account')
    snapshots(case, line, PNL, {'value': 1000, 'closed': 0, 'unrealized': 0},
              {'value': 1400, 'closed': -100, 'unrealized': 0})
    losses = case.service.preparations_service.ledger_service.losses(line)['fixture']['cumulative']
    assert (losses['loss'], losses['basis']) == (Decimal(100), Decimal(1500))


def test_owner_words_draft_and_confirm_the_percentage_and_its_current_amount(case, monkeypatch):
    import json
    from types import SimpleNamespace

    from personal_agent.conversation_handoff import JUDGMENT_YES
    from personal_agent.telegram_locale import translate

    line = open_line(case, 'Account')
    snapshots(case, line, FLOW, {'value': 1000, 'transfers': 0})
    job = owner(case, 'Pause at a daily loss of ten percent of the Account line until tomorrow.', 'cap-request')
    summaries = []

    def judge(words, summary, *_args, **_kwargs):
        assert words == job['message']
        summaries.append(summary)
        return SimpleNamespace(outcome=JUDGMENT_YES)

    monkeypatch.setattr(case.service.decision_judge, 'explicit_settings_request', judge)
    draft = case.service.settings_tools(job)('settings_change', {
        'category': 'standing_delegations', 'setting': 'add', 'reason': job['message'],
        'value': json.dumps({'line_id': line, 'day_loss_pct': 10, 'effects': ['api_request'],
                             'ends_at': case.clock[0] + 86400})})
    assert draft['requires_owner_confirmation']
    assert case.service.standing_delegations()['delegations'] == []
    [summary] = summaries
    assert '10% (currently 100' in translate(summary, 'en')
    [pending] = case.service.settings_orchestrator._drafts().values()
    case.service.settings_orchestrator.confirm(pending['owner'], pending['channel'], pending['id'], pending['digest'])
    [root] = case.service.standing_delegations(settings_view=True)['delegations']
    assert root['day_loss_pct'] == 10
    assert '10% (currently 100' in root['loss_scope']['en']
    assert set(root['loss_scope']) == {'en', 'ko', 'ja', 'zh-CN'}


def test_adjusted_loss_uses_reported_pnl_before_the_flow_fallback(case):
    line = open_line(case, 'Account')
    snapshots(case, line, {**FLOW, **PNL}, {'value': 1000, 'transfers': 0, 'closed': 0, 'unrealized': 0},
              {'value': 1100, 'transfers': 120, 'closed': -100, 'unrealized': 0})
    losses = case.service.preparations_service.ledger_service.losses(line)['fixture']['cumulative']
    assert (losses['loss'], losses['basis']) == (Decimal(100), Decimal(1120))


def test_a_map_change_does_not_turn_an_old_window_into_zero_loss(case):
    line = open_line(case, 'Account')
    delegate(case, line, day_loss_pct=10)
    snapshots(case, line, TOTAL, {'value': 1000})
    snapshots(case, line, FLOW, {'value': 900, 'transfers': 0})
    assert gate(case, run(case)) is None
    assert [row['cap'] for row in trips(case)] == [owner_roots.LOSS_UNKNOWN]


def test_cumulative_share_starts_at_the_confirmed_terms_when_available(case):
    from test_protective_orders_1851 import confirm_terms

    line = open_line(case, 'Account')
    snapshots(case, line, FLOW, {'value': 2000, 'transfers': 0})
    confirmation = owner(case, 'Confirm the terms for Account.', 'confirm-baseline')
    confirm_terms(case.service, line, confirmation)
    case.clock[0] += 1
    snapshots(case, line, FLOW, {'value': 1000, 'transfers': 0})
    delegate(case, line, cumulative_loss_pct=10)
    snapshots(case, line, FLOW, {'value': 900, 'transfers': 0})
    assert gate(case, run(case)) is None
    assert [(row['cap'], row['cap_limit']) for row in trips(case)] == [(owner_roots.LOSS_CAP_CUMULATIVE, 100)]
