"""Owner-reviewed setup for a capped line with no balance measurement."""
import json
import re
from decimal import Decimal

import pytest

from personal_agent import line_ledger as ll, owner_roots
from personal_agent.decision import FixtureDecisionEngine, OUTCOME_DECIDED, StructuredDecision, fixture_confidence
from personal_agent.messages import msg
from personal_agent.telegram_locale import translate
from personal_agent.owner_acts import KIND_BASELINE
from owner_act_script import items_of
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import cap_messages, delegate, gate, observe, trips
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

    acts = case.service.owner_acts
    decision = {'answer': 'unrelated', 'value': ''}

    def judge(context, _question, schema):
        assert context.purpose == 'owner-act'
        [item] = items_of(context)
        assert item['kind'] == KIND_BASELINE
        assert reference in item['text']
        assert schema['properties']['value']['type'] == 'string'
        return StructuredDecision(OUTCOME_DECIDED, {
            'item': item['id'], 'rest': '', 'parts': [], **decision,
        }, fixture_confidence())

    engine = FixtureDecisionEngine(structured=judge)
    case.service.use_decision_engine(engine)

    words = f'For {reference}, the balance I see is 1000.00.'
    assert acts.read({**job, 'message': words}, words, before=case.clock[0]) is None
    untrusted = case.store.enqueue(words, 'non-owner-web', owner_typed=True)
    assert acts.read(case.store.job(untrusted), words, before=case.clock[0]) is None
    assert not engine.asked

    reply = owner(case, words, 'baseline')
    assert acts.read(reply, words, before=case.clock[0] - 1) is None
    assert acts.read(reply, words.replace(reference, 'another account'), before=case.clock[0]) is None
    assert acts.read(reply, words, before=case.clock[0]) is None
    assert len(engine.asked) == 1
    assert gate(case, job, argument='buy 2') is None

    decision.update(answer='provide', value='1000')
    partial = acts.read(reply, words, before=case.clock[0])
    assert acts.settle(partial, reply)['text'] == msg('owner_roots.baseline_unavailable')
    assert gate(case, job, argument='buy 2') is None

    decision['value'] = '1000.00'
    judged = acts.read(reply, words, before=case.clock[0])
    receipt = acts.settle(judged, reply)['text']
    assert receipt == msg('owner_roots.baseline_saved', value='1000.00')
    assert acts.settle(judged, reply)['text'] == msg('owner_roots.baseline_unavailable')
    with case.store.db() as db:
        root_row = owner_roots.get(db, root)
        losses, _ = case.service.payment_authority._cap_measurements(root_row, db)
        assert owner_roots.share_amount(root_row, losses, 'day') == Decimal('20')
        assert losses['owner']['cumulative']['unknown']
    assert gate(case, job, argument='buy 3')

    observe(case, line, 900)
    assert gate(case, job, argument='buy 4') is None
    assert [(trip['cap'], Decimal(trip['loss']), trip['cap_limit']) for trip in trips(case)
            if trip['cap'] != owner_roots.LOSS_UNKNOWN] == [(owner_roots.LOSS_CAP_DAY, 100, 20)]
    with case.store.db() as db:
        losses, _ = case.service.payment_authority._cap_measurements(root_row, db)
        day = losses['fixture']['day']
        assert (day['opening'], day['latest'], day['loss']) == (Decimal(1000), Decimal(900), Decimal(100))
        assert receipt == msg('owner_roots.baseline_saved', value=ll.amount(day['opening']))
        assert losses['fixture']['cumulative']['baseline'] == Decimal(900)

    case.clock[0] = ll.cut_after(case.clock[0], ledger.cut(line)) + 1
    assert gate(case, job, argument='buy 5') is None
    observe(case, line, 900)
    assert gate(case, job, argument='buy 6')
    with case.store.db() as db:
        losses, _ = case.service.payment_authority._cap_measurements(root_row, db)
        assert losses['fixture']['day']['opening'] == Decimal(900)
    assert acts.read(reply, words, before=case.clock[0]) is None
    assert acts.settle(judged, reply)['text'] == msg('owner_roots.baseline_unavailable')


def test_narrowed_cap_uses_the_owner_opening_for_the_same_settlement_day(case):
    line = open_line(case, 'Account')
    root = delegate(case, line, day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    assert gate(case, job) is None

    ledger = case.service.preparations_service.ledger_service
    window = ll.cut_at_or_before(case.clock[0], ledger.cut(line))
    reply = owner(case, f'For {root}-{window:.0f}, the balance is 1000.', 'baseline')
    ref = {'root': root, 'line': line, 'window': window}
    assert ledger.record_owner_baseline(reply, ref, '1000') == msg('owner_roots.baseline_saved', value='1000')
    observe(case, line, 990)
    assert gate(case, job, argument='buy 2')

    narrowed, = case.service.set_standing_delegation({'narrow': root, 'day_loss_pct': 1.5})['delegations']
    observe(case, line, 980)
    assert gate(case, job, argument='buy 3') is None
    [trip] = [trip for trip in trips(case) if trip['cap'] == owner_roots.LOSS_CAP_DAY]
    assert (trip['root_id'], trip['win'], Decimal(trip['loss']), trip['cap_limit']) == (
        narrowed['id'], f'day:{window:.0f}', 20, 15,
    )

    case.clock[0] = ll.cut_after(case.clock[0], ledger.cut(line)) + 1
    observe(case, line, 980)
    assert gate(case, job, argument='buy 4')


def test_owner_can_answer_the_predecessor_notice_after_narrowing(case):
    line = open_line(case, 'Account')
    root = delegate(case, line, day_loss_pct=2)
    switch(case, True)
    assert gate(case, run_of(case, still_row(case))) is None
    ledger = case.service.preparations_service.ledger_service
    window = ll.cut_at_or_before(case.clock[0], ledger.cut(line))
    words = f'For {root}-{window:.0f}, the balance is 1000.'
    reply = owner(case, words, 'baseline')
    [before] = ledger.baseline_items(reply, words, None)

    narrowed, = case.service.set_standing_delegation({'narrow': root, 'day_loss_pct': 1.5})['delegations']
    [after] = ledger.baseline_items(reply, words, None)
    assert after['ref'] == before['ref']
    assert ledger.record_owner_baseline(reply, before['ref'], '1000') == msg(
        'owner_roots.baseline_saved', value='1000',
    )
    preview = case.service.set_standing_delegation(
        {'narrow': narrowed['id'], 'day_loss_pct': 1}, settings_view=True, preview=True,
    )
    assert preview['loss_setup']['en'] == ''
    latest, = case.service.set_standing_delegation(
        {'narrow': narrowed['id'], 'day_loss_pct': 1},
    )['delegations']
    with case.store.db() as db:
        losses, measured_window = ledger.losses_in(line, db, root_id=latest['id'])
    assert measured_window == window
    assert losses['owner']['day']['opening'] == Decimal(1000)


def test_paired_owner_can_reply_to_the_sent_cap_notice(case):
    from personal_agent import preparations as prep
    from test_preparations import CHAT, GENERATION

    case.store.put('telegram', {'enabled': True, 'user_id': CHAT, 'generation': GENERATION})
    case.store.secret('telegram_token', 'fixture-token')
    case.service.telegram_transport = lambda *_args, **_kwargs: {'ok': True, 'result': True}
    line = open_line(case, 'Account')
    root = delegate(case, line, day_loss_pct=2)
    switch(case, True)
    assert gate(case, run_of(case, still_row(case))) is None
    ledger = case.service.preparations_service.ledger_service
    window = ll.cut_at_or_before(case.clock[0], ledger.cut(line))
    notice_id = f'cap:{root}:{owner_roots.LOSS_UNKNOWN}:day:{window:.0f}@telegram'
    notice = case.store.notification_of(notice_id, prep.LOSS_CAP_NOTICE_KIND)
    case.store.update_notification(notice['id'], 'sent', message_id=90)

    words = 'The balance is 1250.50.'
    case.service.ingest_update({'update_id': 1, 'message': {
        'message_id': 91, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'},
        'text': words, 'date': int(case.clock[0]), 'reply_to_message': {'message_id': 90},
    }}, GENERATION)
    reply = next(job for job in case.store.jobs() if job['message'] == words)
    acts = case.service.owner_acts

    def judge(context, _question, _schema):
        [item] = items_of(context)
        assert context.purpose == 'owner-act' and item['kind'] == KIND_BASELINE
        assert context.facts['act_target'] == f"a reply to the message that showed {item['id']}"
        return StructuredDecision(OUTCOME_DECIDED, {
            'item': item['id'], 'answer': 'provide', 'value': '1250.50', 'rest': '', 'parts': [],
        }, fixture_confidence())

    engine = FixtureDecisionEngine(structured=judge)
    case.service.use_decision_engine(engine)
    assert acts.read(reply, words, target=89, before=case.clock[0]) is None
    assert acts.read({**reply, 'channel': 'telegram:old'}, words, target=90, before=case.clock[0]) is None
    assert not engine.asked

    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (reply['id'],))
    case.service.work_executor._run_claimed(case.store.job(reply['id']))
    assert case.store.job(reply['id'])['response'] == msg('owner_roots.baseline_saved', value='1250.50')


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


@pytest.mark.parametrize('change', ['none', 'stale', 'narrowed', 'connection_excluded'])
def test_observed_read_drafts_exact_values_and_one_tap_records_them(case, monkeypatch, change):
    import json

    from personal_agent import preparations as prep
    from personal_agent.api_requests import save_slot, slots
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST, SECRET, finish
    from test_line_ledger_1831 import ANSWER, Service

    line = open_line(case, 'Account')
    root = delegate(case, line, capabilities=['fixture', 'other'], day_loss_pct=2, cumulative_loss_pct=5)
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
    assert '1,012,345.50' in draft['effect'] and '400,000' in draft['effect'] and '-1,200' in draft['effect']
    assert '9999' not in draft['effect']
    for lang in ('en', 'ja', 'zh'):
        assert not re.search('[가-힣]', translate(draft['effect'], lang)), 'every line is a catalog line'
    assert not slots(case.store)['fixture'].get('ledger_reads')
    assert not ledger.losses(line)
    assert gate(case, job, argument='buy 2', capability='fixture') is None
    with pytest.raises(ValueError):
        settings.confirm('someone-else', 'web', draft['id'], draft['digest'])
    with pytest.raises(ValueError):
        case.service.work_settings_draft(job['id'], {'action': 'confirm', 'digest': 'different'})

    assert finish(case, row)
    assert case.service.work_stopped(job['id'])
    if change == 'stale':
        case.clock[0] = ll.cut_after(case.clock[0], ledger.cut(line)) + 1
    elif change in ('narrowed', 'connection_excluded'):
        scope = {'capabilities': ['other']} if change == 'connection_excluded' else {'day_loss_pct': 1.5}
        replacement, = case.service.set_standing_delegation({'narrow': root, **scope})['delegations']
        root = replacement['id']
    digest = settings.drafts_digest([draft])
    result = case.service.work_settings_draft(job['id'], {'action': 'confirm', 'digest': digest})
    if change in ('stale', 'connection_excluded'):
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


@pytest.mark.parametrize('later', ['prices', 'nothing', 'unavailable'])
def test_a_balance_followed_by_price_reads_is_still_offered(case, monkeypatch, later):
    """#1935: the replay read prices after the balance in one run, and only the newest response was looked at."""
    import json

    from personal_agent import preparations as prep
    from personal_agent.api_requests import save_slot, slots
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST, SECRET
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True, code={'fields': ['TOKEN']})
    switch(case, True)
    row = case.preps.create(kind=prep.KIND_PREPARE, goal='Read account', due_at=case.clock[0] + 120, timezone='UTC',
                            channel='web', created_from=case.owner, state=prep.STATE_SCHEDULED, recurrence=None,
                            accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
    job = run_of(case, row)
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    asked, answering = [], [False]

    def fields(context, _question, _schema):
        asked.append(context.facts['endpoint'])
        if not answering[0]:
            return None
        paths = context.facts['numeric_paths'].split()
        total = '$.summary.total' if '$.summary.total' in paths else None
        return StructuredDecision(OUTCOME_DECIDED, {'total_value': total, 'cash': None, 'realised_pnl': None,
                                                    'open_pnl': None, 'net_external_flow': None}, fixture_confidence())

    case.service.use_decision_engine(FixtureDecisionEngine(structured=fields))
    request = {'method': 'GET', 'host': HOST, 'path': '/balance', 'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    assert run_work(case, job, [], request=request, stdout='{}')['allow']
    ledger = case.service.preparations_service.ledger_service
    settings = case.service.settings_orchestrator
    assert asked == ['/balance'] and settings.pending_for_work(job['id']) == []  # no answer is not a "no"
    with case.store.db() as db:
        [kept] = [json.loads(item['excerpt']) for item in ledger._observations(db, line)]
    prices = {**kept, 'endpoint': {**kept['endpoint'], 'path': '/prices'}}
    if later == 'prices':
        for candles in ([{'p': 1}], [{'p': 1}, {'p': 2}]):
            case.clock[0] += 1
            assert ledger.keep_observation(job, line, {**prices, 'data': {'candles': candles}})
    asked.clear()
    answering[0] = later != 'unavailable'
    offered = ledger.offer_setup(job, line)
    drafts = settings.pending_for_work(job['id'])
    if later == 'unavailable':
        assert not offered and not drafts
        return
    assert offered and len(drafts) == 1 and '1,012,345.50' in drafts[0]['effect']
    assert asked == (['/prices', '/balance'] if later == 'prices' else ['/balance'])
    asked.clear()
    ledger.offer_setup(job, line)
    assert asked == []  # the price response is known, and the balance is already offered
    # The same balance read again later in this Work is not a second draft of the same change.
    case.clock[0] += 1
    assert ledger.keep_observation(job, line, {**kept, 'data': {**kept['data'], 'later': 1}})
    ledger.offer_setup(job, line)
    [waiting] = settings.pending_for_work(job['id'])

    def propose(read, **kw):
        return settings.propose(case.service.settings_owner(job), job['channel'], 'api_connections', 'connect',
                                json.dumps({'name': 'fixture', 'ledger_reads': [read]}), work_id=job['id'], **kw)['draft_id']

    def waiting_ids():
        return [row['id'] for row in settings.pending_for_work(job['id'])]

    # The AI mapping the same read the same way gets the waiting offer; another endpoint is its own draft.
    read = json.loads(waiting['after'])['ledger_reads'][0]
    assert propose(read) == waiting['id'] and waiting_ids() == [waiting['id']]
    other = propose({**read, 'path': '/other'})
    assert waiting_ids() == [waiting['id'], other]
    settings.cancel(case.service.settings_owner(job), job['channel'], other)
    # A corrected map of the same endpoint replaces the offer, so one draft waits and it is the corrected one.
    figure = {**read, 'values': {**read['values'], 'cash': '$.summary.total'}}
    account = {**figure, 'params': {**read['params'], 'account': '2'}}
    held = waiting['id']
    # The same map that also continues the Work is not the offer, which would end at the setup.
    monkeypatch.setattr(case.service, 'settings_continuation', lambda draft: {'kind': 'api-setting'} if draft.get('continue_work') else None)
    going_on = propose(read, continue_work=True)
    assert going_on != held and waiting_ids() == [going_on] and settings._drafts()[going_on]['continuation']
    assert propose(read, continue_work=True) == going_on and propose(read) == going_on
    held = going_on
    for corrected in (figure, account):
        fixed = propose(corrected)
        assert fixed != held and waiting_ids() == [fixed]
        assert settings._drafts()[held]['state'] == 'superseded'
        held = fixed
    result = settings.settle_pending(case.service.settings_owner(job), job['channel'],
                                     settings.pending_for_work(job['id']), True)
    assert result['state'] == 'applied'
    [saved] = slots(case.store)['fixture']['ledger_reads']
    assert (saved['params'], saved['values']) == (account['params'], account['values'])


@pytest.mark.parametrize('next_day', [False, True], ids=['same-observation', 'next-settlement-day'])
def test_line_setup_from_a_reviewed_lookup(case, monkeypatch, next_day):
    from personal_agent import preparations as prep
    from personal_agent.api_requests import save_slot, slots
    from personal_agent.browser_jar import MemoryKey
    from test_condition_checks_972 import HOST, SECRET
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET, 'ACCOUNT': 'account-fixture-123'},
              encrypted=True, money=True, code={'fields': ['TOKEN', {'name': 'ACCOUNT', 'use': 'in_code'}],
              'balance_lookup': {'host': HOST, 'path': '/balance', 'params': {'acct': '{{FIXTURE_ACCOUNT}}'},
                                 'headers': {'Authorization': {'field': 'TOKEN', 'scheme': 'Bearer'}}}})

    def review_run():
        row = case.preps.create(kind=prep.KIND_PREPARE, goal='Review', due_at=case.clock[0] + 120, timezone='UTC',
                                channel='web', created_from=case.owner, state=prep.STATE_SCHEDULED, recurrence=None,
                                accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
        return run_of(case, row), row

    job, row = review_run()
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    case.service.use_decision_engine(FixtureDecisionEngine(structured=lambda *_: StructuredDecision(
        OUTCOME_DECIDED, {'total_value': '$.summary.total'}, fixture_confidence())))

    ledger = case.service.preparations_service.ledger_service
    ledger.run_text(job, row)
    assert ledger.prepare_setup(job, line) is None
    assert remote.sent == [('GET', f'https://{HOST}/balance?acct=account-fixture-123',
                            {'Authorization': f'Bearer {SECRET}'}, None)]
    settings = case.service.settings_orchestrator
    [draft] = settings.pending_for_work(job['id'])
    assert draft['expires_at'] is None
    assert '1,012,345.50' in draft['effect']
    assert 'account-fixture-123' not in draft['effect'] and SECRET not in draft['effect']
    assert not slots(case.store)['fixture'].get('ledger_reads')
    assert not ledger.losses(line)
    if not next_day:
        return

    case.clock[0] = ll.cut_after(case.clock[0], ledger.cut(line)) + 1
    remote.answer['summary'] = {**remote.answer['summary'], 'total': '1023456.75'}
    next_job, next_row = review_run()
    ledger.run_text(next_job, next_row)
    assert len(remote.sent) == 2
    [replacement] = settings.pending_for_work(next_job['id'])
    assert replacement['ledger_observation']['row'] != draft['ledger_observation']['row']
    assert '1,023,456.75' in replacement['effect']

    result = case.service.work_settings_draft(next_job['id'], {
        'action': 'confirm', 'digest': settings.drafts_digest([replacement]),
    })
    assert result['state'] == 'applied', result
    with case.store.db() as db:
        [read] = ledger.ledger.reads(line, db)
    assert read['work_id'] == next_job['id']
    assert read['figures']['total_value'] == '1023456.75'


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


@pytest.mark.parametrize('line_state', ['unread', 'eligible', 'revoked'])
def test_owner_typed_read_captures_only_for_an_explicit_line(case, monkeypatch, line_state):
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST, SECRET
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    root = delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN']})
    job = case.store.job(case.store.enqueue('Read the account', 'typed-balance-read', owner_typed=True))
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    def resolve(*args, **kwargs):
        if line_state == 'revoked':
            case.service.set_standing_delegation({'revoke': root})
        return remote.resolve(*args, **kwargs)

    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', resolve)
    case.service.use_decision_engine(FixtureDecisionEngine(structured=lambda *_: StructuredDecision(
        OUTCOME_DECIDED, {'total_value': '$.summary.total'}, fixture_confidence())))
    if line_state != 'unread':
        assert case.service.line_handler(job)({'action': 'read', 'line': line})['line_id'] == line

    sent = []
    request = {'method': 'GET', 'host': HOST, 'path': '/balance',
               'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    assert run_work(case, job, sent, request=request)['allow']
    assert sent == [request]
    ledger = case.service.preparations_service.ledger_service
    expected = int(line_state == 'eligible')
    assert len(remote.sent) == expected
    with case.store.db() as db:
        assert len(ledger._observations(db, line)) == expected
    assert len(case.service.settings_orchestrator.pending_for_work(job['id'])) == expected


@pytest.mark.parametrize('response', ['ordinary', 'malformed', 'numeric_echoes'])
def test_ledger_candidate_keeps_json_numbers_or_records_refusal(case, monkeypatch, response):
    from urllib.parse import urlencode

    from personal_agent import code_run, preparations as prep
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_code_run import FakeProcess
    from test_condition_checks_972 import HOST, WIRE
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    # Both the short credential and the transient bearer are echoed by this response.
    account = '1234567' if response == 'numeric_echoes' else '01'
    save_slot(case.store, 'fixture', [HOST], {'ACCOUNT': account}, encrypted=True, money=True,
              code={'fields': [{'name': 'ACCOUNT', 'use': 'in_code'}]})
    row = case.preps.create(kind=prep.KIND_PREPARE, goal='Read account', due_at=case.clock[0] + 120, timezone='UTC',
                            channel='web', created_from=case.owner, state=prep.STATE_SCHEDULED, recurrence=None,
                            accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line)
    job = run_of(case, row)
    remote = Service()
    body = b'{"total":10123,"cash":"20123.45","account":"01","echo":"Bearer transient-fixture-token","session":"opaque-run-session"}'
    if response == 'numeric_echoes':
        body = (b'{"total":10123,"cash":"20123.45","number":1234567.0,"string":"1234567.0",'
                b'"exponent":1.234567e6,"grouped":"1,234,567","nested":[1234.567,800]}')
    elif response == 'malformed':
        body = body[:-1]
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', lambda *a: (200, {}, body))
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    case.service.use_decision_engine(FixtureDecisionEngine(structured=lambda *_: StructuredDecision(
        OUTCOME_DECIDED, {'total_value': '$.total'}, fixture_confidence())))
    params = {'acct': account, **{f'fixed{i}': 'enabled' for i in range(10)}}
    request = {'method': 'GET', 'host': HOST, 'path': '/balance', 'query': urlencode(params),
               'headers': [['Authorization', 'Bearer transient-fixture-token'], ['X-Session', 'opaque-run-session']]}
    runner = code_run.CodeRunner(case.store, job['id'], approvals=case.service.browser_approvals_for(job),
                                 popen=lambda *a, **k: FakeProcess(requests=[request]), **WIRE)
    result = runner.run({'code': 'print(1)', 'secrets': ['fixture']})
    if response == 'malformed':
        assert code_run.evidence(result)['ledger_capture_refusals'] == ['ledger_candidate_response_json']
        return
    assert 'ledger_capture_refusals' not in result, result.get('ledger_capture_refusals')
    ledger = case.service.preparations_service.ledger_service
    with case.store.db() as db:
        [observation] = ledger._observations(db, line)
    assert '"total": 10123' in observation['excerpt']
    assert '"cash": "20123.45"' in observation['excerpt']
    if response == 'numeric_echoes':
        sample = json.loads(observation['excerpt'])
        assert sample['data'] == {'total': 10123, 'cash': '20123.45', 'number': None, 'string': None,
                                  'exponent': None, 'grouped': None, 'nested': [None, 800]}
        assert sample['redaction_codes'] == ['ledger_observation_protected_number']
        assert '1234567' not in observation['excerpt']
    else:
        assert json.loads(observation['excerpt'])['data']['account'] is None
        assert 'transient-fixture-token' not in observation['excerpt']
        assert 'opaque-run-session' not in observation['excerpt']
    assert len(case.service.settings_orchestrator.pending_for_work(job['id'])) == 1


@pytest.mark.parametrize('replace_after_exchange', [False, True])
def test_reviewed_balance_reuses_in_code_fields_and_exact_exchange(case, monkeypatch, replace_after_exchange):
    import json
    from urllib.parse import parse_qsl, urlsplit

    from personal_agent.api_requests import save_slot, slots
    from personal_agent.browser_jar import MemoryKey
    from test_condition_checks_972 import HOST
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    values = {'APP_ID': 'fixture-application', 'APP_SECRET': 'fixture-app-secret',
              'ACCOUNT': 'fixture-account', 'PRODUCT': '01'}
    reviewed = f'POST {HOST}/session'
    connection = {'fields': [{'name': name, 'use': 'in_code'} for name in values], 'reads': [reviewed]}
    save_slot(case.store, 'fixture', [HOST], values, encrypted=True, money=True, code=connection)
    job = case.store.job(case.store.enqueue('Set up a reviewed balance read', 'typed-balance-setup', owner_typed=True))
    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    params = {'account': '{{FIXTURE_ACCOUNT}}', 'product': '{{FIXTURE_PRODUCT}}',
              **{f'flag{i}': 'enabled' for i in range(10)}}
    lookup = {'host': HOST, 'path': '/balance', 'params': params,
              'headers': {'X-Application': {'field': 'APP_ID'}},
              'exchange': {'read': reviewed, 'fields': [{'key': 'client_id', 'field': 'APP_ID'},
                                          {'key': 'client_secret', 'field': 'APP_SECRET'}],
                           'fixed': {'grant_type': 'client_credentials'}, 'response_path': '$.token'}}

    settings = case.service.settings_orchestrator
    with pytest.raises(ValueError, match='reviewed POST'):
        settings.propose(case.service.settings_owner(job), job['channel'], 'api_connections', 'connect',
                         json.dumps({'name': 'fixture', 'balance_lookup': {
                             **lookup, 'exchange': {**lookup['exchange'], 'read': f'POST {HOST}/unreviewed'}}}),
                         work_id=job['id'])
    settings.propose(case.service.settings_owner(job), job['channel'], 'api_connections', 'connect',
                     json.dumps({'name': 'fixture', 'balance_lookup': lookup}), work_id=job['id'])
    [preview] = settings.pending_for_work(job['id'])
    assert msg('settings_orchestrator.api_lookup_update', name='fixture') in preview['effect']
    assert reviewed not in preview['effect'] and '{{' not in preview['effect']
    assert reviewed in preview['exact_values'] and '{{APP_SECRET}}' in preview['exact_values']
    assert values['APP_SECRET'] not in preview['effect'] + preview['exact_values']
    result = settings.confirm(case.service.settings_owner(job), job['channel'], preview['id'], preview['digest'])
    assert result['state'] == 'applied', result
    assert slots(case.store)['fixture']['balance_lookup']['exchange']['read'] == reviewed

    remote = Service()
    requests = []

    def pin(method, url, headers, body, timeout, addresses):
        assert addresses == ['93.184.216.34']
        requests.append((method, url))
        if method == 'POST':
            assert url == f'https://{HOST}/session'
            assert json.loads(body) == {'client_id': values['APP_ID'], 'client_secret': values['APP_SECRET'],
                                        'grant_type': 'client_credentials'}
            if replace_after_exchange:
                save_slot(case.store, 'fixture', [HOST], values, encrypted=True, money=True, code=connection)
            return 200, {}, b'{"token":"fixture-host-token"}'
        assert urlsplit(url).path == '/balance'
        assert dict(parse_qsl(urlsplit(url).query)) == {**params, 'account': values['ACCOUNT'], 'product': '01'}
        assert headers == {'X-Application': values['APP_ID'], 'Authorization': 'Bearer fixture-host-token'}
        return 200, {}, b'{"total":10123,"echo":"fixture-host-token"}'

    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    case.service.use_decision_engine(FixtureDecisionEngine(structured=lambda *_: StructuredDecision(
        OUTCOME_DECIDED, {'total_value': '$.total'}, fixture_confidence())))
    ledger = case.service.preparations_service.ledger_service
    ledger.prepare_setup(job, line)
    assert [method for method, _ in requests] == (['POST'] if replace_after_exchange else ['POST', 'GET'])
    with case.store.db() as db:
        observations = ledger._observations(db, line)
    assert len(observations) == int(not replace_after_exchange)
    if observations:
        assert 'fixture-host-token' not in observations[0]['excerpt']
        assert values['ACCOUNT'] not in observations[0]['excerpt']


@pytest.mark.parametrize('protected_field', ['verified', 'unverified', 'masked', 'escaped_marker'])
def test_loss_unknown_preview_aliases_protected_fields_but_binds_original_bytes(case, protected_field):
    from urllib.parse import urlencode

    from personal_agent import code_run
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import ARGS_WITH_SET, POST, Transport
    from test_condition_checks_972 import HOST, WIRE

    line = open_line(case, 'Account')
    case.store.api_slot_key = MemoryKey()
    account = 'fixture+private.account'
    save_slot(case.store, 'fixture', [HOST], {'ACCOUNT': account, 'PRODUCT': '01', 'TOKEN': 'fixture-bearer'},
              encrypted=True, money=True,
              code={'fields': [{'name': 'ACCOUNT', 'use': 'in_code'}, {'name': 'PRODUCT', 'use': 'in_code'},
                               {'name': 'TOKEN', 'use': 'header_or_body'}]})
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    sent = []

    def attempt(request):
        process = Transport(sent, request=request)
        runner = code_run.CodeRunner(case.store, job['id'], approvals=case.service.browser_approvals_for(job),
                                     popen=lambda *a, **k: process, **WIRE)
        result = runner.run(ARGS_WITH_SET)
        return process.decisions[0]['allow'], code_run.evidence(result)

    body = '{"account":"fixture+private.account","product":"01","quantity":2,"price":123.45000000000003}'
    if protected_field == 'unverified':
        body = body[:-1] + ',"session_token":"opaque-worker-value"}'
    elif protected_field == 'masked':
        body = body.replace(account, '{{FIXTURE_TOKEN}}')
    elif protected_field == 'escaped_marker':
        body = body.replace(account, r'\u007b\u007bFIXTURE_TOKEN\u007d\u007d')
    request = dict(POST, query=urlencode({'account': account, 'product': '01'}), bodyText=body,
                   literalMarkers=False)
    allowed, evidence = attempt(request)
    assert not allowed and not sent
    approval = case.service._browser_request(job['id'])
    if protected_field == 'unverified':
        assert approval is None
        [refusal] = evidence['refused_effects']
        assert refusal['code'] == 'code_approval_preview_unrepresentable'
        assert refusal['reason'] == msg('code_run.approval_preview_unrepresentable')
        assert 'opaque-worker-value' not in str(evidence)
        return

    if protected_field == 'escaped_marker':
        assert approval is None
        [refusal] = evidence['refused_effects']
        assert refusal['code'] == 'code_approval_preview_unverified_marker'
        return

    label = approval['label']
    if protected_field == 'masked':
        assert '"account":"{{FIXTURE_TOKEN}}"' in label
        return
    assert 'account={{FIXTURE_ACCOUNT}}&product={{FIXTURE_PRODUCT}}' in label
    assert '"account":"{{FIXTURE_ACCOUNT}}","product":"{{FIXTURE_PRODUCT}}","quantity":2' in label
    assert '"price":123.45000000000003' in label
    assert account not in label and 'product=01' not in label and '"product":"01"' not in label
    assert case.service._decide_browser_step(job['id'], True, approval['offer_digest'])['approved']
    assert not attempt(dict(request, bodyText=body.replace('"quantity":2', '"quantity": 2')))[0]
    assert not attempt(dict(request, query=request['query'].replace('%2B', '%2b')))[0]
    assert not attempt(dict(request, literalMarkers=True))[0]
    assert not sent
    assert attempt(request)[0]
    assert not attempt(request)[0]
    assert sent == [request]


@pytest.mark.parametrize(('account', 'body'), [
    ('123456789', '{"account":123456789.0}'),
    ('123456789', '{"account":[91234567890]}'),
    ('123456789', '{"account":1.23456789e8}'),
    ('123456789', '{"account":1234.56789}'),
    ('123456789', '{"account":"000123,456,789"}'),
    ('123456789', 'account=123_456_789'),
    ('123456789', '{"account":"123-456-789"}'),
    ('123456789', '{"account":"123.456.789"}'),
    ('123456789', '{"1.23456789e8":2}'),
    ('내용: {"quantity"', '{"quantity":2}'),
], ids=['decimal', 'array', 'exponent', 'decimal-separator', 'leading-zeros', 'form',
        'hyphen-separators', 'period-separators', 'field-name', 'formatted-label'])
def test_loss_unknown_refuses_protected_numeric_forms_and_unsafe_labels(case, account, body):
    from personal_agent import code_run
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import ARGS_WITH_SET, POST, Transport
    from test_condition_checks_972 import HOST, WIRE

    line = open_line(case, 'Account')
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'ACCOUNT': account}, encrypted=True, money=True,
              code={'fields': [{'name': 'ACCOUNT', 'use': 'in_code'}]})
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2)
    switch(case, True)
    job = run_of(case, still_row(case))
    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    sent = []
    process = Transport(sent, request=dict(POST, bodyText=body))
    runner = code_run.CodeRunner(case.store, job['id'], approvals=case.service.browser_approvals_for(job),
                                 popen=lambda *args, **kwargs: process, **WIRE)
    result = runner.run(ARGS_WITH_SET)

    assert not process.decisions[0]['allow']
    assert sent == []
    assert case.service._browser_request(job['id']) is None
    assert not any(row['kind'] == 'browser_approval_needed' for row in case.store.task_notifications(job['id']))
    [refusal] = code_run.evidence(result)['refused_effects']
    assert refusal['code'] == 'code_approval_preview_unrepresentable'


@pytest.mark.parametrize('reader', ['scheduled', 'typed'])
def test_a_confirmed_map_measures_the_caps_from_a_balance_read_with_another_view(case, monkeypatch, reader):
    """#1942: drafting the map, the owner's confirmation, one ordinary balance read, then a measured cap."""
    from personal_agent import preparations as prep
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST, SECRET
    from test_line_ledger_1831 import ANSWER, Service

    monkeypatch.setattr('personal_agent.code_run.time.time', lambda: case.clock[0])
    line = open_line(case, 'Account')
    delegate(case, line, capabilities=['fixture'], day_loss_pct=2, cumulative_loss_pct=10)
    switch(case, True)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True, code={'fields': ['TOKEN']})
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)

    setup = case.store.job(case.store.enqueue('Connect the ledger', 'connect-ledger', owner_typed=True))
    draft = case.service.settings_tools(setup)('settings_change', {
        'category': 'api_connections', 'setting': 'connect', 'value': json.dumps({'name': 'fixture', 'ledger_reads': [
            {'host': HOST, 'path': '/balance', 'params': {'view': '01'}, 'values': {'total_value': '$.summary.total'}}]})})
    settings = case.service.settings_orchestrator
    row = settings._drafts()[draft['draft_id']]
    assert settings.confirm(row['owner'], row['channel'], row['id'], row['digest'])['state'] == 'applied'

    order = run_of(case, still_row(case))
    assert gate(case, order, capability='fixture') is None  # confirmed, but nothing is measured yet
    from personal_agent.messages import msg

    def told():
        return case.service.preparations_service.ledger_service.text(line)

    def says(key):
        return msg(key, limits='\0', losses='\0').split('\0')[0] in told()

    assert says('lines.caps_unmeasured') and not says('lines.caps_measured')
    if reader == 'typed':
        job = case.store.job(case.store.enqueue('Read my balance', 'typed-read', owner_typed=True))
    else:
        job = run_of(case, case.preps.create(
            kind=prep.KIND_PREPARE, goal='Read account', due_at=case.clock[0] + 120, timezone='UTC', channel='web',
            created_from=case.owner, state=prep.STATE_SCHEDULED, recurrence=None,
            accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line))
    request = {'method': 'GET', 'host': HOST, 'path': '/balance', 'query': 'view=02',
               'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    ledger = case.service.preparations_service.ledger_service
    if reader == 'typed':
        # #1947: the balance request joined a Work about another line; the account's line gets the reading.
        other = open_line(case, 'Morning briefing')
        case.service.line_handler(job)({'action': 'read', 'line': other})
    assert run_work(case, job, [], request=request)['allow']
    if reader == 'typed':
        assert not ledger.losses(other)
    assert [sent[1] for sent in remote.sent] == [f'https://{HOST}/balance?view=01']
    assert ledger.losses(line)['fixture']['day']['loss'] == 0
    assert gate(case, order, argument='buy 2', capability='fixture')
    assert says('lines.caps_measured') and msg('lines.caps_flows_included') in told()

    remote.answer['summary'] = {**ANSWER['summary'], 'total': str(Decimal(ANSWER['summary']['total']) * Decimal('0.97'))}
    case.clock[0] += 60
    assert run_work(case, job, [], request=request)['allow']
    assert gate(case, order, argument='buy 3', capability='fixture') is None
    assert owner_roots.LOSS_CAP_DAY in {trip['cap'] for trip in trips(case)}
    assert says('lines.caps_reached') and not says('lines.caps_measured')


@pytest.mark.parametrize('ended', ['stopped-line', 'no-delegation', 'other-account', 'not-typed'])
def test_a_typed_balance_read_is_recorded_only_for_a_line_capped_on_that_account(case, monkeypatch, ended):
    """#1947: opening a line does not make an account's reading its own."""
    from personal_agent.api_requests import save_slot
    from personal_agent.browser_jar import MemoryKey
    from test_condition_check_orders_1194 import run_work
    from test_condition_checks_972 import HOST, SECRET
    from test_line_ledger_1831 import Service

    line = open_line(case, 'Account')
    if ended != 'no-delegation':
        delegate(case, line, capabilities=['elsewhere' if ended == 'other-account' else 'fixture'], day_loss_pct=2)
    case.store.api_slot_key = MemoryKey()
    save_slot(case.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True, code={
        'fields': ['TOKEN'], 'ledger_reads': [{'host': HOST, 'path': '/balance', 'params': {},
                                               'values': {'total_value': '$.summary.total'}}]})
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    job = case.store.job(case.store.enqueue('Read my balance', 'typed-read', owner_typed=ended != 'not-typed'))
    case.service.line_handler(job)({'action': 'read', 'line': line})
    if ended == 'stopped-line':
        case.service.preparations_service.stop_line(line)
    request = {'method': 'GET', 'host': HOST, 'path': '/balance',
               'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    assert run_work(case, job, [], request=request)['allow']
    assert remote.sent == [] and not case.service.preparations_service.ledger_service.losses(line)
