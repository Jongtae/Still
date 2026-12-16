"""#2021: the gate judges an order with the balance reads its own run already sent.

The loss caps of a standing delegation are measured on recorded balance reads, and a settlement day starts with none.
A run reads the balance and then orders; that read counts for its own order.

Evidence class: model-free unit tests (local deterministic) with the real ``CodeRunner`` request decisions, payment
gate, condition-check runner and ledger, a fake sandbox transport, a recorded-response service and a fake clock.
"""
from pathlib import Path

import pytest

from personal_agent import code_run, owner_roots
from personal_agent.api_requests import save_slot
from personal_agent.browser_jar import MemoryKey
from personal_agent.messages import msg
from test_code_run import FakeProcess
from test_condition_check_orders_1194 import ARGS_WITH_SET, POST, setup_check, switch
from test_condition_checks_972 import HOST, SECRET, WIRE, case, current  # noqa: F401 - fixture
from test_continuous_line_1218 import open_line
from test_delegation_caps_1832 import delegate, trips
from test_line_caps_all_roots_1849 import command_row
from test_line_ledger_1831 import ANSWER, Service, recorded
from test_owner_root_delegation_1704 import run_of

READ = {'host': HOST, 'path': '/balance', 'params': {}, 'values': {'total_value': '$.summary.total'}}
BALANCE = {'method': 'GET', 'host': HOST, 'path': '/balance', 'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}


@pytest.fixture
def account(case, monkeypatch):  # noqa: F811
    """An account with a 2 % day cap and a reviewed balance read; nothing read yet this settlement day."""
    case.store.api_slot_key = MemoryKey()
    monkeypatch.setattr('personal_agent.code_run.time.time', lambda: case.clock[0])
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    case.line = open_line(case, 'Account')
    case.remote = remote
    return case


def connect(c):
    save_slot(c.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN'], 'ledger_reads': [READ]})
    delegate(c, c.line, effects=['browser'], capabilities=['fixture'], day_loss_pct=2)
    switch(c, True)


def send(c, job, *requests):
    """One code run of ``job`` sending ``requests`` in order: ``(allowed, reasons, result)``."""
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    process = FakeProcess(requests=list(requests))
    runner = code_run.CodeRunner(c.store, job['id'], approvals=c.service.browser_approvals_for(job),
                                 popen=lambda *a, **k: process, **WIRE)
    result = runner.run(ARGS_WITH_SET)
    return [item['allow'] for item in process.decisions], [item.get('reason') for item in process.decisions], result


def order(number):
    return {**POST, 'bodyText': '{"order_id":"fixture-%d"}' % number}


def test_the_first_order_of_the_day_is_judged_with_the_balance_its_run_just_read(account):
    c = account
    connect(c)
    run = run_of(c, command_row(c, c.line))
    allowed, _reasons, result = send(c, run, BALANCE, order(1))
    assert allowed == [True, True] and trips(c) == []
    assert result['ledger_reads_recorded'] == 1 and len(c.remote.sent) == 1  # read once, not again after the run
    # A later read of the same run is recorded at its end, and the run is told of both.
    _allowed, _reasons, result = send(c, run, BALANCE, order(2), BALANCE)
    assert result['ledger_reads_recorded'] == 2 and len(c.remote.sent) == 3


def test_a_loss_read_in_the_same_run_refuses_that_runs_order(account):
    c = account
    connect(c)
    run = run_of(c, command_row(c, c.line))
    assert send(c, run, BALANCE, order(1))[0] == [True, True]
    c.remote.answer = {'summary': {**ANSWER['summary'], 'total': '900000'}}
    c.clock[0] += 60
    allowed, reasons, _result = send(c, run, BALANCE, order(2))
    assert allowed == [True, False] and msg('owner_roots.refusal_loss_cap_day') in reasons[1]
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY]


@pytest.mark.parametrize('why', ['not-read', 'read-failed'])
def test_an_order_with_no_recorded_balance_is_still_refused(account, why):
    c = account
    connect(c)
    run = run_of(c, command_row(c, c.line))
    if why == 'read-failed':
        c.remote.answer = {'error': 'unavailable'}
    allowed, reasons, _result = send(c, run, *([BALANCE] if why == 'read-failed' else []), order(1))
    assert allowed[-1] is False and msg('owner_roots.refusal_loss_unknown') in reasons[-1]


@pytest.mark.parametrize('stopped', [False, True])
def test_another_lines_order_is_judged_with_the_balance_it_read(account, stopped):
    """The caps hold the account, so a new line's own read must reach the ledger they are measured on."""
    c = account
    connect(c)
    if stopped:
        c.service.preparations_service.stop_line(c.line)
    run = run_of(c, command_row(c, open_line(c, 'New line')))
    assert send(c, run, BALANCE, order(1))[0] == [True, True]


def test_a_condition_checks_order_is_judged_with_the_balance_it_read(account):
    c = account
    row = setup_check(c, line=c.line)
    save_slot(c.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN'], 'ledger_reads': [READ]})
    delegate(c, c.line, effects=['browser'], capabilities=['fixture'], day_loss_pct=2)
    switch(c, True)
    c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
    process = FakeProcess(requests=[BALANCE, POST])
    c.processes.append(process)
    assert c.checks.run_due()
    assert [item['allow'] for item in process.decisions] == [True, True], process.decisions


def test_a_run_is_told_the_days_first_read_settles_the_limit_not_that_orders_are_held(account):
    c = account
    connect(c)
    ledger = c.service.preparations_service.ledger_service
    text = ledger.text(c.line)
    assert msg('lines.ledger_cap_unread', reads=f'fixture: GET {HOST}/balance') in text
    assert msg('lines.ledger_cap_unknown') not in text
    # A balance that was read and cannot be used is a real fault and is still told as one.
    c.remote.answer = {'summary': {}}
    send(c, run_of(c, command_row(c, c.line)), BALANCE)
    assert msg('lines.ledger_cap_unknown') in ledger.text(c.line)


class StateProcess(FakeProcess):
    """A run that writes ``state`` to its set's state file before it sends anything."""

    state = '{}'

    def _lines(self):
        Path(self.config['env']['FIXTURE_STATE_FILE']).write_text(self.state, encoding='utf-8')
        yield from super()._lines()


@pytest.mark.parametrize('state', ['{"access_token": "90817263544536271809453627"}', 'not json'])
def test_a_credential_the_run_just_obtained_never_enters_the_ledger(account, state):
    """The read before the order is redacted with the run's own state values, as the read at its end is."""
    c = account
    connect(c)
    c.remote.answer = {'summary': {'total': '90817263544536271809453627'}}
    run = run_of(c, command_row(c, c.line))
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (run['id'],))
    process = StateProcess(requests=[BALANCE, order(1)])
    process.state = state
    code_run.CodeRunner(c.store, run['id'], approvals=c.service.browser_approvals_for(run),
                        popen=lambda *a, **k: process, **WIRE).run(ARGS_WITH_SET)
    assert [item['allow'] for item in process.decisions] == [True, False]
    kept = recorded(c.store, c.line)
    assert not any('90817263544536271809453627' in str(row['figures']) for row in kept)
