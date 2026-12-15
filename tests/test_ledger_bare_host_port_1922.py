"""#1922: a code-run set's bare host covers every port in the ledger paths, as in the sandbox.

Live 2026-12-15: a broker API served on :9443 under a set listing the bare host.  Code runs reached it, but the
ledger capture refused the balance read (``ledger_candidate_destination``) and the set could not record a
reviewed read or lookup with the port, so the line's loss caps had no measurement.
"""
import json

import pytest

from personal_agent import api_requests
from personal_agent.decision import FixtureDecisionEngine, OUTCOME_DECIDED, StructuredDecision, fixture_confidence
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line
from test_delegation_caps_1832 import delegate
from test_owner_root_delegation_1704 import run_of


def test_covers_bare_host_every_port_and_ported_host_only_its_port():
    assert api_requests.covers(['api.example.com'], 'api.example.com:9443')
    assert api_requests.covers(['api.example.com'], 'API.example.com')
    assert api_requests.covers(['api.example.com:9443'], 'api.example.com:9443')
    assert not api_requests.covers(['api.example.com:9443'], 'api.example.com:8443')
    assert not api_requests.covers(['api.example.com:9443'], 'api.example.com')
    assert not api_requests.covers(['api.example.com'], 'other.example.com:9443')
    assert not api_requests.covers(['api.example.com'], 'evil-api.example.com')


def _setup(case, monkeypatch, hosts):
    from personal_agent import preparations as prep
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import switch
    from test_condition_checks_972 import SECRET
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2, cumulative_loss_pct=10)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', hosts, {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN']})
    switch(case, True)
    row = case.preps.create(kind=prep.KIND_PREPARE, goal='Read account', due_at=case.clock[0] + 120, timezone='UTC',
                            channel='web', created_from=case.owner, state=prep.STATE_SCHEDULED, recurrence=None,
                            accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
    job = run_of(case, row)
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    case.service.use_decision_engine(FixtureDecisionEngine(structured=lambda *_: StructuredDecision(
        OUTCOME_DECIDED, {'total_value': '$.summary.total'}, fixture_confidence())))
    return line, row, job, remote


@pytest.mark.parametrize('listed', ['bare', 'ported'])
def test_balance_read_on_a_non_default_port_is_captured_with_its_port(case, monkeypatch, listed):
    from personal_agent.api_requests import slots
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST, SECRET, finish

    hosts = [HOST] if listed == 'bare' else [f'{HOST}:9443']
    line, row, job, remote = _setup(case, monkeypatch, hosts)
    request = {'method': 'GET', 'host': f'{HOST}:9443', 'path': '/balance',
               'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    worker_sent = []
    assert run_work(case, job, worker_sent, request=request, stdout='{"total":1}')['allow']
    # Still's own copy goes to the port the run used, never to the default port.
    assert remote.sent == [('GET', f'https://{HOST}:9443/balance', {'authorization': f'Bearer {SECRET}'}, None)]
    settings = case.service.settings_orchestrator
    [draft] = settings.pending_for_work(job['id'])
    assert f'{HOST}:9443/balance' in draft['exact_values']
    assert finish(case, row)
    result = case.service.work_settings_draft(job['id'], {'action': 'confirm',
                                                          'digest': settings.drafts_digest([draft])})
    assert result['state'] == 'applied', result
    [read] = slots(case.store)['fixture']['ledger_reads']
    assert read['host'] == f'{HOST}:9443'


def test_balance_read_on_an_unlisted_port_is_not_captured(case, monkeypatch):
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST

    _line, _row, job, remote = _setup(case, monkeypatch, [f'{HOST}:9443'])
    request = {'method': 'GET', 'host': f'{HOST}:8443', 'path': '/balance',
               'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    run_work(case, job, [], request=request, stdout='{"total":1}')
    assert remote.sent == []
    assert not case.service.settings_orchestrator.pending_for_work(job['id'])


def test_reviewed_lookup_and_exchange_keep_the_port_under_a_bare_host(case, monkeypatch):
    from urllib.parse import urlsplit

    from personal_agent.api_requests import save_slot, slots
    from personal_agent.browser_jar import MemoryKey
    from test_condition_checks_972 import HOST
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    values = {'APP_ID': 'fixture-application', 'APP_SECRET': 'fixture-app-secret', 'ACCOUNT': 'fixture-account'}
    reviewed = f'POST {HOST}:9443/session'
    connection = {'fields': [{'name': name, 'use': 'in_code'} for name in values], 'reads': [reviewed]}
    save_slot(case.store, 'fixture', [HOST], values, encrypted=True, money=True, code=connection)
    job = case.store.job(case.store.enqueue('Set up a reviewed balance read', 'typed-balance-setup', owner_typed=True))
    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    lookup = {'host': f'{HOST}:9443', 'path': '/balance', 'params': {'account': '{{FIXTURE_ACCOUNT}}'},
              'headers': {'X-Application': {'field': 'APP_ID'}},
              'exchange': {'read': reviewed, 'fields': [{'key': 'client_id', 'field': 'APP_ID'}],
                           'fixed': {}, 'response_path': '$.token'}}
    settings = case.service.settings_orchestrator
    settings.propose(case.service.settings_owner(job), job['channel'], 'api_connections', 'connect',
                     json.dumps({'name': 'fixture', 'balance_lookup': lookup}), work_id=job['id'])
    [preview] = settings.pending_for_work(job['id'])
    assert f'{HOST}:9443/balance' in preview['exact_values']
    result = settings.confirm(case.service.settings_owner(job), job['channel'], preview['id'], preview['digest'])
    assert result['state'] == 'applied', result
    assert slots(case.store)['fixture']['balance_lookup']['host'] == f'{HOST}:9443'

    remote = Service()
    sent = []

    def pin(method, url, headers, body, timeout, addresses):
        sent.append((method, urlsplit(url).netloc))
        if method == 'POST':
            return 200, {}, b'{"token":"fixture-host-token"}'
        return 200, {}, b'{"total":10123}'

    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    case.service.use_decision_engine(FixtureDecisionEngine(structured=lambda *_: StructuredDecision(
        OUTCOME_DECIDED, {'total_value': '$.total'}, fixture_confidence())))
    case.service.preparations_service.ledger_service.prepare_setup(job, line)
    assert sent == [('POST', f'{HOST}:9443'), ('GET', f'{HOST}:9443')]


def test_reviewed_read_on_another_host_stays_refused():
    with pytest.raises(Exception):
        api_requests.ApiRequests.__new__(api_requests.ApiRequests)._target(
            {'name': 'fixture', 'hosts': ['api.example.com'], 'kind': api_requests.CODE_KIND},
            'https://api.example.com.evil.test:9443/x')
