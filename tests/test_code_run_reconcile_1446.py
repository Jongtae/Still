"""#1446: an unknown code-run change is settled from Still's own copy of a later status read.

The receipt broker, the code runner's request decisions, the status-read reconciliation and the judgment
are Still's real local code, with a fake sandbox runner, a fixture transport and a fixture decision
engine.  No live call is made.
"""
import json
import re

import pytest

from personal_agent.agent_runtime import external_effect_events
from personal_agent.api_requests import save_slot
from personal_agent.browser_jar import MemoryKey
from personal_agent.code_run import CodeRunner
from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.decision import FixtureDecisionEngine, OUTCOME_DECIDED, SelectionDecision, fixture_confidence
from personal_agent.self_set_writes import set_allowance

from test_code_run import FakeProcess
from test_effect_continuation_1000 import HOST, claim, setup  # noqa: F401 - fixture

ORDER = '{"symbol":"A100","side":"sell","qty":"3","price":"70000"}'
PLACE = {'method': 'POST', 'host': HOST, 'path': '/order', 'bodyText': ORDER}
CANCEL = {'method': 'POST', 'host': HOST, 'path': '/order-cancel', 'bodyText': '{"order_no":"0001","qty":"3"}'}
STATUS = {'method': 'GET', 'host': HOST, 'path': '/orders', 'query': 'day=today',
          'headers': [['authorization', 'Bearer {{BROKER_KEY}}'], ['accept-encoding', 'gzip'], ['host', HOST]]}
KEY = 'fixture-broker-key-0123456789'


class Broker:
    """The service's status endpoint: lists the order it received, as an order API does."""

    def __init__(self, wire):
        self.wire, self.sent = wire, []
        self.orders = [{'order_no': '0001', 'symbol': 'A100', 'side': 'sell', 'qty': '3', 'price': '70000',
                        'state': 'open'}]
        self.status, self.headers = 200, {}
        #: What the service's name resolves to, and the addresses each sent request was pinned to.
        self.addresses, self.pinned = ['93.184.216.34'], []
        self.resolved = []

    def resolve(self, host, port, **_kwargs):
        self.resolved.append((host, port))
        return [(2, 1, 6, '', (address, port)) for address in self.addresses]

    def pin(self, method, url, headers, body, timeout, addresses):
        self.pinned.append(list(addresses))
        return self(method, url, headers, body, timeout)

    def __call__(self, method, url, headers, body, timeout):
        self.sent.append((method, url, dict(headers)))
        return self.status, dict(self.headers), json.dumps({'orders': self.orders}).encode()


def judged(outcome):
    seen = []

    def choose(context, candidates, _question):
        seen.append(dict(context.facts))
        return SelectionDecision(OUTCOME_DECIDED, outcome, candidates, fixture_confidence())
    return ConversationJudgments(FixtureDecisionEngine(choose=choose)).effect_reconciled, seen


@pytest.fixture
def broker(setup, monkeypatch):  # noqa: F811
    store, service, wire, _ = setup
    store.api_slot_key = MemoryKey()
    save_slot(store, 'broker', [HOST], {'KEY': KEY}, money=False, encrypted=True, code={'fields': ['KEY']})
    set_allowance(service, 'slot:broker', True, 0, 'owner')
    job, _, _ = claim(setup, 'Sell three shares at the limit, and cancel the order if it is still open later.')
    service_wire = Broker(wire)
    monkeypatch.setattr('personal_agent.api_requests.http_request', service_wire)
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', service_wire.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', service_wire.resolve)
    return store, service, job, service_wire


def run(case, requests, *, reconcile=None, result=None, **args):
    store, service, job, _ = case
    process = FakeProcess(requests=requests, result=result)
    runner = CodeRunner(store, job['id'], popen=lambda *a, **k: process, node='/usr/bin/node',
                        install=lambda store, node: store.root, approvals=service.browser_approvals_for(job),
                        download_budget=service.work_budget(job['id']), reconcile=reconcile)
    output = runner.run({'code': 'print(1)', 'secrets': 'broker', 'approval_note': 'Sell the shares.', **args})
    return [item['allow'] for item in process.decisions], output


def unknown_order(case):
    """The order reached the broker, then the run was cut off: its claim stays unknown (#1456)."""
    store, _, job, _ = case
    allowed, output = run(case, [PLACE], result={'timedOut': True, 'exit': None})
    assert allowed == [True] and output['effect'] == 'unknown'
    [], [(receipt, evidence)] = external_effect_events(store, job['id'])
    assert evidence['request'] == f'POST {HOST}/order\n{ORDER}'
    return receipt


def reconcile(case, receipt, outcome, **kwargs):
    judgment, seen = judged(outcome)
    allowed, output = run(case, [STATUS], reconcile=judgment, reconcile_receipt=str(receipt),
                          reconcile_path='/orders', **kwargs)
    assert allowed == [True]
    return output, seen


def test_an_unreconciled_unknown_still_refuses_a_cancel(broker):
    unknown_order(broker)
    allowed, output = run(broker, [CANCEL])
    assert allowed == [False] and not output.get('effects')
    assert output['refused_effects'][0]['path'] == '/order-cancel'


def test_a_reconciled_applied_order_can_be_cancelled_but_never_placed_again(broker):
    store, _, job, service_wire = broker
    receipt = unknown_order(broker)
    output, seen = reconcile(broker, receipt, 'applied')
    assert output['reconciled_receipt'] == receipt
    # Still sent the run's status GET itself, with the masked value filled in for the set's host only.
    [(method, url, headers)] = service_wire.sent
    assert (method, url) == ('GET', f'https://{HOST}/orders?day=today')
    assert headers == {'authorization': f'Bearer {KEY}'}
    # It connected only to the public address it checked, as the sandbox would (#1446 review).
    assert service_wire.resolved == [(HOST, 443)] and service_wire.pinned == [['93.184.216.34']]
    # The judgment compared the recorded request with the service's own records; no stored value reached it.
    [facts] = seen
    assert facts['request_reference'] == f'POST {HOST}/order\n{ORDER}'
    assert '"order_no": "0001"' in facts['authoritative_service_response'] and KEY not in json.dumps(facts)
    [(settled, evidence)], [] = external_effect_events(store, job['id'])
    assert settled == receipt and evidence['resolution'] == 'applied' and evidence['read_digest']
    # A different change to the same order proceeds through its normal authority.
    allowed, output = run(broker, [CANCEL])
    assert allowed == [True] and len(output['effects']) == 1
    # The identical order is never sent again.
    allowed, output = run(broker, [PLACE])
    assert allowed == [False] and not output.get('effects')


@pytest.mark.parametrize(('key', 'float_echo', 'exponent_echo', 'string_echo'), [
    ('12345678901234560', '12345678901234560.0', '1.234567890123456e+16', '12,345,678,901,234,560'),
    ('07', '7.0', '7e0', '7.00'),
    ('9007199254740993', '9007199254740993.0', '9.007199254740993e15', '9007199254740993.00'),
])
def test_numeric_status_echoes_stay_out_of_reconciliation(broker, monkeypatch, caplog,
                                                        key, float_echo, exponent_echo, string_echo):
    store, _, job, service_wire = broker
    # Keep the normal reconciliation path and change only the credential and the wire response.
    save_slot(store, 'broker', [HOST], {'KEY': key}, money=False, encrypted=True, code={'fields': ['KEY']})
    receipt = unknown_order(broker)
    body = (f'{{"orders":{json.dumps(service_wire.orders)},"echoes":'
            f'[{float_echo},{exponent_echo},{json.dumps(string_echo)}],"total":10123}}').encode()

    def status_read(*args):
        status, headers, _ = service_wire.pin(*args)
        return status, headers, body

    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', status_read)
    with caplog.at_level('DEBUG'):
        output, seen = reconcile(broker, receipt, 'applied')

    assert output['reconciled_receipt'] == receipt
    [facts] = seen
    assert json.loads(facts['authoritative_service_response']) == {
        'orders': service_wire.orders, 'echoes': [None, None, None], 'total': 10123,
    }
    for echo in (float_echo, exponent_echo, string_echo):
        # As a value of its own: a random id or digest may contain the characters of a short echo.
        value = re.compile(rf'(?<![\w.]){re.escape(echo)}(?![\w.])')
        assert value.search(json.dumps({'leaked': [echo]}))
        assert not value.search(caplog.text)
        assert not value.search(json.dumps(external_effect_events(store, job['id'])))


@pytest.mark.parametrize('outcome', ['unknown', 'unavailable'])
def test_an_unknown_or_unavailable_judgment_settles_nothing(broker, outcome):
    store, _, job, _ = broker
    receipt = unknown_order(broker)
    output, _ = reconcile(broker, receipt, outcome)
    assert output['unreconciled_receipt'] == receipt and 'reconciled_receipt' not in output
    assert [row for row, _ in external_effect_events(store, job['id'])[1]] == [receipt]
    assert run(broker, [CANCEL])[0] == [False]


@pytest.mark.parametrize('change', ['partial', 'older', 'cut-header', 'other-path'])
def test_a_stale_incomplete_or_unmatched_read_settles_nothing(broker, change):
    store, _, job, service_wire = broker
    receipt = unknown_order(broker)
    status = STATUS
    if change == 'partial':
        service_wire.status = 206
    elif change == 'older':
        # The service says its list is from before the order was sent.
        service_wire.headers = {'last-modified': 'Mon, 01 Jan 2024 00:00:00 GMT'}
    elif change == 'cut-header':
        status = {**STATUS, 'headers': [['authorization', 'Bearer ' + 'x' * 2041]]}
    judgment, seen = judged('applied')
    allowed, output = run(broker, [status], reconcile=judgment, reconcile_receipt=str(receipt),
                          reconcile_path='/elsewhere' if change == 'other-path' else '/orders')
    assert allowed == [True] and output['unreconciled_receipt'] == receipt
    assert not seen
    assert [row for row, _ in external_effect_events(store, job['id'])[1]] == [receipt]
    assert run(broker, [CANCEL])[0] == [False]


def test_a_not_applied_order_may_be_placed_again_once(broker):
    store, _, job, _ = broker
    receipt = unknown_order(broker)
    reconcile(broker, receipt, 'not-applied')
    [(_, evidence)], [] = external_effect_events(store, job['id'])
    assert evidence['resolution'] == 'not-applied' and evidence['read_digest']
    # #1203: known not applied, so the same request may go once more as a dispatch of its own.
    assert run(broker, [PLACE], result={'exit': 0, 'timedOut': False})[0] == [True]
    assert run(broker, [PLACE])[0] == [False]


def test_a_receipt_of_a_set_the_run_did_not_name_is_not_read(broker, monkeypatch):
    store, _, job, service_wire = broker
    receipt = unknown_order(broker)
    save_slot(store, 'other', ['other.example'], {'KEY': 'fixture-other-key-0123'}, money=False, encrypted=True,
              code={'fields': ['KEY']})
    judgment, seen = judged('applied')
    process = FakeProcess(requests=[{**STATUS, 'host': 'other.example'}])
    runner = CodeRunner(store, job['id'], popen=lambda *a, **k: process, node='/usr/bin/node',
                        install=lambda store, node: store.root, download_budget=None, reconcile=judgment)
    output = runner.run({'code': 'print(1)', 'secrets': 'other', 'reconcile_receipt': str(receipt),
                         'reconcile_path': '/orders'})
    assert output['unreconciled_receipt'] == receipt and not seen and not service_wire.sent


@pytest.mark.parametrize('address', ['127.0.0.1', '10.0.0.5', '169.254.169.254', '::1'])
def test_the_copied_status_read_never_reaches_an_address_the_sandbox_refuses(broker, address):
    store, _, job, service_wire = broker
    receipt = unknown_order(broker)
    service_wire.addresses = ['93.184.216.34', address]
    output, seen = reconcile(broker, receipt, 'applied')
    assert output['unreconciled_receipt'] == receipt and not seen and not service_wire.sent
    assert [row for row, _ in external_effect_events(store, job['id'])[1]] == [receipt]


def test_a_bare_set_host_reconciles_a_receipt_sent_on_another_port(broker):
    store, _, job, service_wire = broker
    on_port = {**PLACE, 'host': f'{HOST}:9443', 'port': 9443}
    allowed, output = run(broker, [on_port], result={'timedOut': True, 'exit': None})
    assert allowed == [True]
    [], [(receipt, evidence)] = external_effect_events(store, job['id'])
    # #1923: the receipt names the exact destination the order went to, not the bare set host.
    assert evidence['host'] == f'{HOST}:9443'
    judgment, _ = judged('applied')
    allowed, output = run(broker, [{**STATUS, 'host': f'{HOST}:9443', 'port': 9443}], reconcile=judgment,
                          reconcile_receipt=str(receipt), reconcile_path='/orders')
    assert output['reconciled_receipt'] == receipt
    assert [url for _, url, _ in service_wire.sent] == [f'https://{HOST}:9443/orders?day=today']


def test_the_copied_status_read_fills_every_named_set_on_its_host(broker):
    store, _, _, service_wire = broker
    receipt = unknown_order(broker)
    save_slot(store, 'broker-app', [HOST], {'SECRET': 'fixture-app-secret-0123'}, money=False, encrypted=True,
              code={'fields': ['SECRET']})
    judgment, _ = judged('applied')
    status = {**STATUS, 'headers': [['authorization', 'Bearer {{BROKER_KEY}}'],
                                    ['appsecret', '{{BROKER_APP_SECRET}}']]}
    allowed, output = run(broker, [status], reconcile=judgment, secrets='broker,broker-app',
                          reconcile_receipt=str(receipt), reconcile_path='/orders')
    assert allowed == [True] and output['reconciled_receipt'] == receipt
    [(_, _, headers)] = service_wire.sent
    assert headers == {'authorization': f'Bearer {KEY}', 'appsecret': 'fixture-app-secret-0123'}
