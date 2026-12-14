"""Owner-reviewed setup for a capped line with no balance measurement."""
from decimal import Decimal

import pytest

from personal_agent import line_ledger as ll, owner_roots
from personal_agent.messages import msg
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import cap_messages, delegate, gate
from test_owner_root_delegation_1704 import run_of, still_row


def test_owner_value_answers_current_notice_and_opens_only_that_day(case):
    line = open_line(case, 'Account')
    root = delegate(case, line, day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    assert gate(case, job) is None
    ledger = case.service.preparations_service.ledger_service
    window = ll.cut_at_or_before(case.clock[0], ledger.cut(line))
    reference = f'{root}-{window:.0f}'
    assert msg('owner_roots.baseline_question', reference=reference) in cap_messages(case)[0]

    words = f'Account value {reference} is 1250.50'
    assert ledger.owner_baseline_reply({**job, 'message': words}) is None
    untrusted = case.store.enqueue(words, 'non-owner-web', owner_typed=True)
    assert ledger.owner_baseline_reply(case.store.job(untrusted)) is None
    assert gate(case, job, argument='buy 2') is None

    reply = owner(case, words, 'baseline')
    assert ledger.owner_baseline_reply(reply) == msg('owner_roots.baseline_saved', value='1250.50')
    assert ledger.owner_baseline_reply(reply) == msg('owner_roots.baseline_unavailable')
    with case.store.db() as db:
        root_row = owner_roots.get(db, root)
        losses, _ = case.service.payment_authority._cap_measurements(root_row, db)
        assert owner_roots.share_amount(root_row, losses, 'day') == Decimal('25.01')
        assert losses['owner']['cumulative']['unknown']
    assert gate(case, job, argument='buy 3')

    case.clock[0] = ll.cut_after(case.clock[0], ledger.cut(line)) + 1
    assert gate(case, job, argument='buy 4') is None
    assert ledger.owner_baseline_reply(reply) == msg('owner_roots.baseline_unavailable')


def test_loss_unknown_holds_exact_order_until_owner_approves(case):
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import POST, run_work
    from test_condition_checks_972 import HOST, SECRET

    line = open_line(case, 'Account')
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN']})
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    request = dict(POST, bodyText='{"quantity":2}')
    sent = []
    assert not run_work(case, job, sent, request=request)['allow']
    assert not sent

    offer = case.service._browser_request(job['id'])
    assert msg('owner_roots.exact_unknown_order') in offer['label']
    assert '/orders' in offer['label'] and '"quantity":2' in offer['label']
    assert not case.service._decide_browser_step(job['id'], True, 'different')['approved']
    assert not run_work(case, job, sent, request=request)['allow']
    assert not sent

    assert case.service._decide_browser_step(job['id'], True, offer['offer_digest'])['approved']
    assert not run_work(case, job, sent, request=dict(request, bodyText='{"quantity":3}'))['allow']
    assert not sent
    assert run_work(case, job, sent, request=request)['allow']
    assert sent == [request]
    assert not run_work(case, job, sent, request=request)['allow']
    assert sent == [request]


@pytest.mark.parametrize('stale', [False, True])
def test_observed_read_drafts_exact_values_and_one_tap_records_them(case, monkeypatch, stale):
    import json

    from personal_agent import preparations as prep
    from personal_agent.api_requests import save_slot, slots
    from personal_agent.browser_jar import MemoryKey
    from personal_agent.decision import FixtureDecisionEngine, OUTCOME_DECIDED, StructuredDecision, fixture_confidence
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST, SECRET, finish
    from test_line_ledger_1831 import ANSWER, Service

    line = open_line(case, 'Account')
    root = delegate(case, line, capabilities=['fixture'], day_loss_pct=2, cumulative_loss_pct=5)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN']})
    switch(case, True)
    row = case.preps.create(kind=prep.KIND_PREPARE, goal='Read account', due_at=case.clock[0] + 120, timezone='UTC',
                            channel='web', created_from=case.owner, state=prep.STATE_SCHEDULED, recurrence=None,
                            accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
    job = run_of(case, row)
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)

    def fields(context, _question, _schema):
        assert context.purpose == 'ledger-map'
        assert '$.summary.total' in context.facts['numeric_paths']
        return StructuredDecision(OUTCOME_DECIDED, {
            'total_value': '$.summary.total', 'cash': '$.summary.cash',
            'realised_pnl': '$.summary.realised', 'open_pnl': '$.summary.open',
        }, fixture_confidence())

    case.service.use_decision_engine(FixtureDecisionEngine(structured=fields))
    ledger = case.service.preparations_service.ledger_service
    case.store.record_read_result(job['id'], tool='code_run', text=json.dumps({'total': 9999}), source_kind='outside',
                                  now=case.clock[0])
    assert ledger.offer_setup(job, line) is None
    assert gate(case, job, capability='fixture') is None

    request = {'method': 'GET', 'host': HOST, 'path': '/balance',
               'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    worker_sent = []
    assert run_work(case, job, worker_sent, request=request, stdout='{"total":9999}')['allow']
    assert worker_sent == [request]
    assert remote.sent == [('GET', f'https://{HOST}/balance', {'authorization': f'Bearer {SECRET}'}, None)]
    settings = case.service.settings_orchestrator
    [draft] = settings.pending_for_work(job['id'])
    assert '1012345.50' in draft['effect'] and '400000' in draft['effect'] and '-1200' in draft['effect']
    assert '9999' not in draft['effect']
    assert not slots(case.store)['fixture'].get('ledger_reads')
    assert not ledger.losses(line)
    assert gate(case, job, argument='buy 2', capability='fixture') is None
    with pytest.raises(ValueError):
        settings.confirm('someone-else', 'web', draft['id'], draft['digest'])
    with pytest.raises(ValueError):
        case.service.work_settings_draft(job['id'], {'action': 'confirm', 'digest': 'different'})

    assert finish(case, row)
    assert case.service.work_stopped(job['id'])
    if stale:
        case.clock[0] = ll.cut_after(case.clock[0], ledger.cut(line)) + 1
    digest = settings.drafts_digest([draft])
    result = case.service.work_settings_draft(job['id'], {'action': 'confirm', 'digest': digest})
    if stale:
        assert result['state'] == 'failed', result
        assert not slots(case.store)['fixture'].get('ledger_reads')
        assert not ledger.losses(line)
        return
    assert result['state'] == 'applied', result
    assert slots(case.store)['fixture']['ledger_reads'][0]['values']['total_value'] == '$.summary.total'
    with case.store.db() as db:
        [read] = ledger.ledger.reads(line, db)
        assert read['work_id'] == job['id']
        assert read['figures']['total_value'] == ANSWER['summary']['total']
        assert read['evidence_class'] == ll.EVIDENCE_CLASS
        root_row = owner_roots.get(db, root)
        losses, _ = case.service.payment_authority._cap_measurements(root_row, db)
        assert not owner_roots.loss_cap_state(root_row, losses)[1]
    assert len(remote.sent) == 1


def test_line_actively_reads_its_reviewed_lookup_without_a_worker_response(case, monkeypatch):
    from personal_agent import preparations as prep
    from personal_agent.api_requests import save_slot, slots
    from personal_agent.browser_jar import MemoryKey
    from personal_agent.decision import FixtureDecisionEngine, OUTCOME_DECIDED, StructuredDecision, fixture_confidence
    from test_condition_checks_972 import HOST, SECRET
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET, 'ACCOUNT': 'account-fixture-123'},
              encrypted=True, money=True, code={'fields': ['TOKEN', {'name': 'ACCOUNT', 'use': 'in_code'}],
              'balance_lookup': {'host': HOST, 'path': '/balance', 'params': {'acct': '{{FIXTURE_ACCOUNT}}'},
                                 'headers': {'Authorization': {'field': 'TOKEN', 'scheme': 'Bearer'}}}})
    row = case.preps.create(kind=prep.KIND_PREPARE, goal='Review', due_at=case.clock[0] + 120, timezone='UTC',
                            channel='web', created_from=case.owner, state=prep.STATE_SCHEDULED, recurrence=None,
                            accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
    job = run_of(case, row)
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    case.service.use_decision_engine(FixtureDecisionEngine(structured=lambda *_: StructuredDecision(
        OUTCOME_DECIDED, {'total_value': '$.summary.total'}, fixture_confidence())))

    ledger = case.service.preparations_service.ledger_service
    ledger.run_text(job, row)
    ledger.run_text(job, row)
    assert remote.sent == [('GET', f'https://{HOST}/balance?acct=account-fixture-123',
                            {'Authorization': f'Bearer {SECRET}'}, None)]
    [draft] = case.service.settings_orchestrator.pending_for_work(job['id'])
    assert '1012345.50' in draft['effect']
    assert 'account-fixture-123' not in draft['effect'] and SECRET not in draft['effect']
    assert not slots(case.store)['fixture'].get('ledger_reads')
    assert not ledger.losses(line)


def test_api_order_with_unknown_loss_uses_a_single_exact_approval(case):
    from personal_agent.api_requests import ApiError, ApiRequests, save_slot
    from test_condition_checks_972 import HOST, SECRET

    line = open_line(case, 'Account')
    save_slot(case.store, 'fixture', [HOST], SECRET, money=True)
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    sent = []

    def transport(method, url, headers, body, timeout):
        sent.append((method, url, body))
        return 200, {}, b'{"accepted":true}'

    api = ApiRequests(case.store, job['id'], approvals=case.service.browser_approvals_for(job), transport=transport)
    args = {'slot': 'fixture', 'method': 'POST', 'url': f'https://{HOST}/orders',
            'effect': 'payment', 'body': '{"quantity":2}'}
    with pytest.raises(ApiError, match=msg('owner_roots.refusal_loss_unknown')):
        api.call(args)
    assert sent == []
    offer = case.service._browser_request(job['id'])
    assert case.service.browser_step_decision({'work_id': job['id'], 'decision': 'approve',
                                               'digest': offer['offer_digest']})['approved']
    with pytest.raises(ApiError):
        api.call({**args, 'body': '{"quantity":3}'})
    assert not sent
    api.call(args)
    assert len(sent) == 1
    with pytest.raises(ApiError):
        api.call(args)
    assert len(sent) == 1
