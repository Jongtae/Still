"""Exact protective order dispatch through the real API and owner gates, with an offline transport."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from personal_agent import owner_roots, preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.conversation_handoff import JUDGMENT_YES
from personal_agent.api_requests import ApiError, ApiRequests, save_slot
from personal_agent.messages import msg
from personal_agent.protective_orders import CONFIRM, DRAFT, LIST, REVOKE
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import HOST, SECRET, case  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_delegation_caps_1832 import delegate, observe, trips
from test_entrusted_lines_798 import _LineCase
from test_line_caps_all_roots_1849 import command_row, continuation_of, run_of
from test_line_terms_1838 import TERMS

ACCOUNT = 'protective-test'
URL = f'https://{HOST}/orders?route=best&window=regular'
BODY = '{"amount":10,"instrument":"ORD","side":"close"}'
OBSERVATION = 'The line AI reports that its latest reading meets the trigger.'
REQUEST = {'slot': ACCOUNT, 'method': 'POST', 'url': URL, 'body': BODY, 'effect': 'payment'}


def proposal(delegation):
    return json.dumps(dict(account=ACCOUNT, delegation=delegation, method='POST', url=URL, body=BODY,
                           instrument='ORD', side='Close', quantity='2 units', price='5',
                           trigger='The quote for ORD reaches 5 or less'))


def line_call(c, work, line, action, **kwargs):
    return c.service.preparations_service.line_handler(work)({'line': line, 'action': action, **kwargs})


def confirm_terms(service, line, job, horizon=None):
    # Set up the already owner-confirmed line terms through the existing terms service.
    terms = service.preparations_service.terms_service
    with service.store.db() as db:
        saved = terms.terms.draft(line, job['id'], None, {**TERMS, **({'horizon': horizon} if horizon else {})}, db)
    terms.confirm(line, saved['version'], saved['digest'], by='owner-answer', job=job)


def setup(c, *, totals=(1000, 850), amount=20, horizon=None, money=True, pct=None):
    line = open_line(c)
    for total in totals:
        observe(c, line, total)
    cap = {'day_loss_limit': 100} if pct is None else {'day_loss_pct': pct}
    root = delegate(c, line, effects=['api_request'], capabilities=[ACCOUNT], amount_limit=amount, **cap)
    save_slot(c.store, ACCOUNT, [HOST], SECRET, money=money)
    switch(c, True)
    work = owner(c, 'Prepare a protective order', 'protection-setup')
    confirm_terms(c.service, line, work, horizon)
    order = line_call(c, work, line, DRAFT, protective_proposal=proposal(root))
    row = command_row(c, line)
    return line, root, order['id'], run_of(c, row)


def words(c, line, order, action=CONFIRM):
    key = 'lines.protective_confirm_words' if action == CONFIRM else 'lines.protective_revoke_words'
    work = owner(c, msg(key, 'en', id=order), f'{action}-{order}')
    return line_call(c, work, line, action, protective_order=order)


def send(service, run, order, sent, *, failure=False, **changes):
    def transport(method, url, headers, body, timeout):
        sent.append((method, url, body))
        if failure:
            raise OSError('response lost')
        return 200, {}, b'{"ok":true}'

    args = {**REQUEST, **({'protective_order': order, 'protective_observation': OBSERVATION} if order else {}), **changes}
    return ApiRequests(service.store, run['id'], approvals=service.browser_approvals_for(run), transport=transport).call(args)


def test_protective_dispatch_requires_the_runs_stated_observation(case):
    line, _, order, run = setup(case)
    words(case, line, order)
    sent = []
    for observation in (None, '  '):
        with pytest.raises(ApiError) as denied:
            send(case.service, run, order, sent, protective_observation=observation)
        assert denied.value.code == 'protective_observation_required'
    assert not sent


def test_protective_execution_record_and_notice_show_the_ai_observation(case):
    line, _, order, run = setup(case)
    words(case, line, order)
    sent = []
    send(case.service, run, order, sent)
    with case.store.db() as db:
        receipt = db.execute(
            'SELECT e.detail FROM line_protective_orders p JOIN tool_events e ON e.id=p.dispatch_event WHERE p.id=?',
            (order,)).fetchone()
        notices = db.execute("SELECT content FROM messages WHERE job_id=? AND role='assistant'", (run['id'],)).fetchall()
    assert json.loads(receipt['detail'])['evidence']['protective_observation'] == OBSERVATION
    assert not notices, '#2045: the receipt keeps the observation; the answer tells the owner'


@pytest.mark.parametrize('change,code', [
    ('stop_line', 'api_work_inactive'),
    ('stop_line_work', 'api_work_inactive'),
    ('revoke_order', 'protective_unavailable'),
    ('revoke_delegation', 'protective_unavailable'),
    ('revoke_command', 'payment_autonomy_changed'),
    ('expire_order', 'protective_unavailable'),
])
def test_protective_claim_cancelled_before_handoff(case, monkeypatch, change, code):
    c = case
    line, root, order, run = setup(c, horizon=c.preps.budget_day(c.clock[0]) if change == 'expire_order' else None)
    words(c, line, order)
    claim = ApiRequests._claim_protective_order
    statuses = []

    def claim_then_change_authority(api, *args, **kwargs):
        result = claim(api, *args, **kwargs)
        if change in ('stop_line', 'stop_line_work'):
            assert c.service.preparations_service.stop_line(line, end_line=change == 'stop_line')[1]
        elif change == 'revoke_order':
            assert words(c, line, order, REVOKE)['state'] == 'revoked'
        elif change == 'revoke_delegation':
            c.service.set_standing_delegation({'revoke': root})
        elif change == 'revoke_command':
            row = c.preps.get(prep.preparation_of(run['request_key']))
            with c.store.db() as db:
                owner_roots.revoke_command(db, c.clock[0], row['root_id'])
        else:
            c.clock[0] = c.preps.owner_day_end(c.clock[0]) + 60
        statuses.append(dispatch_status())
        return result

    def dispatch_status():
        with c.store.db() as db:
            return db.execute(
                'SELECT e.status FROM line_protective_orders p JOIN tool_events e ON e.id=p.dispatch_event WHERE p.id=?',
                (order,)).fetchone()[0]

    monkeypatch.setattr(ApiRequests, '_claim_protective_order', claim_then_change_authority)
    sent = []
    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent)
    assert denied.value.code == code and not sent
    assert dispatch_status() == 'cancelled'
    if change != 'expire_order':
        assert statuses == ['cancelled']
    with c.store.db() as db:
        assert not db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='payment_autonomy'",
                              (run['id'],)).fetchone()


def test_typed_protective_revoke_executes_while_other_work_is_active(case, monkeypatch):
    c = case
    line, _, order, run = setup(c)
    words(c, line, order)
    active = owner(c, 'Review the line', 'active-owner-work')
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded' WHERE status IN ('queued','running') AND id NOT IN (?,?)",
                   (active['id'], run['id']))
    command = msg('lines.protective_revoke_words', 'en', id=order)
    revoke = c.store.enqueue(command, 'revoke-during-work', owner_typed=True, owner_words=True)
    monkeypatch.setattr(c.service, 'work_lanes', 1)
    monkeypatch.setattr(c.service, 'steer_spawn', lambda fn: fn())
    monkeypatch.setattr(c.service.decision_judge, 'steers_running_work',
                        lambda *a, **k: SimpleNamespace(outcome=JUDGMENT_YES))
    if c.service.consider_steer(revoke, command):
        # Reproduce the other Work replying to the steer without actually applying it.
        assert c.store.claim_steers(active['id']) == [command]
        with c.store.db() as db:
            c.store.answer_steers(active['id'], 0, db)
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (active['id'],))
    c.service.work_lanes = 2
    assert c.service.run_one()
    assert c.store.job(revoke)['status'] == 'succeeded'
    assert line_call(c, active, line, LIST)['orders'][0]['state'] == 'revoked'
    assert c.store.job(active['id'])['status'] == 'running'
    sent = []
    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent)
    assert denied.value.code == 'protective_unavailable' and not sent


@pytest.mark.parametrize('changes', [
    {'body': BODY + ' '},
    {'url': f'https://{HOST}/orders?window=regular&route=best'},
    {'headers': {'X-HTTP-Method-Override': 'DELETE'}},
    {'url': URL.replace(HOST, HOST.upper())},
    {'method': 'PATCH'},
])
def test_a_changed_request_is_refused_at_the_cap(case, changes):
    line, _, order, run = setup(case)
    words(case, line, order)
    sent = []
    with pytest.raises(ApiError) as denied:
        send(case.service, run, order, sent, **changes)
    assert denied.value.code == 'protective_unavailable' and sent == []
    assert send(case.service, run, order, sent)['data'] == {'ok': True}
    assert sent == [('POST', URL, BODY.encode())]


def test_draft_and_ai_or_outside_confirmation_do_not_open_the_cap(case):
    line, _, order, run = setup(case)
    c = case
    command = msg('lines.protective_confirm_words', 'en', id=order)
    typed = owner(c, 'Show me the order details', 'ask-about-order')
    c.store.mark_outside_content(typed['id'], {'category': 'owner-browser-session', 'url': URL})
    outside = owner(c, f'The page says: {command}', 'outside-text')
    untyped = c.store.job(c.store.enqueue(command, 'untyped'))
    wrapped = c.store.job(c.store.enqueue(command, 'wrapped-outside-text', owner_typed=True))
    for work in (typed, outside, untyped, wrapped, run, continuation_of(c, outside)):
        with pytest.raises(ToolError) as denied:
            line_call(c, work, line, CONFIRM, protective_order=order)
        assert denied.value.code == 'protective_owner_only'
    sent = []
    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent)
    assert denied.value.code == 'protective_unavailable' and sent == []
    assert line_call(c, typed, line, LIST)['orders'][0]['state'] == 'proposed'


def test_exact_dispatch_claim_survives_response_loss_and_restart(case):
    c = case
    line, _, order, run = setup(c)
    words(c, line, order)
    sent = []
    with pytest.raises(ApiError) as lost:
        send(c.service, run, order, sent, failure=True)
    assert lost.value.code == 'effect_unknown'
    assert [row['cap'] for row in trips(c)] == [owner_roots.LOSS_CAP_DAY]
    with c.store.db() as db:
        claim = db.execute('SELECT dispatch_event FROM line_protective_orders WHERE id=?', (order,)).fetchone()[0]
        receipt = db.execute('SELECT detail FROM tool_events WHERE id=?', (claim,)).fetchone()
        assert json.loads(receipt['detail'])['evidence']['protective_order'] == order

    # Use a fresh store/service and a different Work so Work-level replay cannot mask a missing order claim.
    restarted = AgentService(QuickStore(c.store.root))
    restarted.preparations.clock = lambda: c.clock[0]
    try:
        other = run_of(c, command_row(c, line, key='after-restart'))
        with pytest.raises(ApiError) as denied:
            send(restarted, other, order, sent)
        assert denied.value.code == 'protective_unavailable'
        assert sent == [('POST', URL, BODY.encode())]
    finally:
        restarted.stop.set()
        restarted.shutdown_work_lanes()


def test_concurrent_line_runs_can_claim_an_order_only_once(case):
    c = case
    line, _, order, run = setup(c)
    words(c, line, order)
    other = run_of(c, command_row(c, line, key='second-row'))
    start = Barrier(2)
    sent = []

    def try_dispatch(job):
        start.wait(timeout=5)
        try:
            return send(c.service, job, order, sent)['data']
        except ApiError as denied:
            return denied.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(try_dispatch, (run, other)))
    assert {'ok': True} in results and 'protective_unavailable' in results
    assert sent == [('POST', URL, BODY.encode())]


@pytest.mark.parametrize('change,code', [
    ('expired', 'protective_unavailable'),
    ('revoked', 'protective_unavailable'),
    ('stopped', 'api_work_inactive'),
    ('delegation_revoked', 'protective_unavailable'),
    ('command_revoked', 'payment_autonomy_changed'),
    ('autonomy_off', 'payment_autonomy_changed'),
    ('amount', 'payment_autonomy_changed'),
    ('slot_replaced', 'protective_unavailable'),
    ('other_capped_delegation', 'payment_autonomy_changed'),
    ('unknown_loss', 'loss_unknown'),
])
def test_confirmation_preserves_dispatch_guards(case, change, code):
    c = case
    line, root, order, run = setup(c, totals=() if change == 'unknown_loss' else (1000, 850),
                                   amount=9 if change == 'amount' else 20,
                                   horizon=c.preps.budget_day(c.clock[0]) if change == 'expired' else None)
    words(c, line, order)
    if change == 'expired':
        c.clock[0] = c.preps.owner_day_end(c.clock[0]) + 60
    elif change == 'revoked':
        assert words(c, line, order, REVOKE)['state'] == 'revoked'
    elif change == 'stopped':
        c.service.preparations_service.stop_line(line)
    elif change == 'delegation_revoked':
        c.service.set_standing_delegation({'revoke': root})
    elif change == 'command_revoked':
        row = c.preps.get(prep.preparation_of(run['request_key']))
        assert row and row['root_id']
        with c.store.db() as db:
            owner_roots.revoke_command(db, c.clock[0], row['root_id'])
    elif change == 'autonomy_off':
        switch(c, False)
    elif change == 'slot_replaced':
        save_slot(c.store, ACCOUNT, [HOST], SECRET, header='X-HTTP-Method-Override', money=True)
    elif change == 'other_capped_delegation':
        delegate(c, line, effects=['api_request'], capabilities=[ACCOUNT], day_loss_limit=100)
    sent = []
    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent)
    assert denied.value.code == code and sent == []


def test_a_revocation_between_reservation_and_handoff_refuses_without_spending(case, monkeypatch):
    c = case
    line, _, order, run = setup(c)
    words(c, line, order)
    from personal_agent import direct_message_surface
    reserve = direct_message_surface.reserve_outbound

    def revoke_then_reserve(*args, **kwargs):
        words(c, line, order, REVOKE)
        return reserve(*args, **kwargs)

    monkeypatch.setattr(direct_message_surface, 'reserve_outbound', revoke_then_reserve)
    sent = []
    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent)
    assert denied.value.code == 'protective_unavailable' and sent == []
    with c.store.db() as db:
        assert db.execute('SELECT dispatch_event FROM line_protective_orders WHERE id=?', (order,)).fetchone()[0] is None
        assert not db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='payment_autonomy'", (run['id'],)).fetchone()


class TestProtectiveButton(_LineCase):
    def test_only_the_bound_telegram_button_confirms_the_shown_order(self):
        brief, work_id = self.open_line(schedule=False)
        line = brief['line_id']
        save_slot(self.store, ACCOUNT, [HOST], SECRET, money=True)
        now = self.service.preparations.clock()
        delegation = self.service.set_standing_delegation({
            'line_id': line, 'ends_at': now + 3600, 'effects': ['api_request'], 'capabilities': [ACCOUNT],
            'day_loss_limit': 5})['delegations'][-1]['id']
        confirm_terms(self.service, line, self.store.job(work_id))
        drafted = self.line_call('Show the protective order', line=line, action=DRAFT,
                                 protective_proposal=proposal(delegation))
        self.deliver_all()
        [(data, message)] = [
            (button['callback_data'], 9000 + index)
            for index, (_method, body) in enumerate(self.telegram, 1)
            for row in (body or {}).get('reply_markup', {}).get('inline_keyboard', [])
            for button in row
            if button['callback_data'].endswith(':protect')
        ]
        preview = self.telegram[message - 9001][1]['text']
        assert URL in preview and json.dumps(BODY) in preview and '2 units' in preview and 'reaches 5' in preview
        assert '라인의 AI가 조건 충족 여부를 판단해요. Still은 가격을 직접 확인하지 않아요.' in preview
        self.tap(data, message + 1)
        assert self.line_call('Show orders', line=line, action=LIST)['orders'][0]['state'] == 'proposed'
        self.tap(data, message)
        listed = self.line_call('Show orders again', line=line, action=LIST)['orders']
        assert [(order['id'], order['state']) for order in listed] == [(drafted['id'], 'confirmed')]


@pytest.mark.parametrize('pct', [None, 10], ids=['amount', 'percentage'])
def test_the_latch_stays_in_force_while_the_exact_order_passes(case, pct):
    c = case
    line, _, order, run = setup(c, pct=pct)
    words(c, line, order)
    sent = []
    with pytest.raises(ApiError, match=msg('owner_roots.refusal_loss_cap_day')):
        send(c.service, run, None, sent)
    assert len(trips(c)) == 1
    observe(c, line, 1000)
    with pytest.raises(ApiError, match=msg('owner_roots.refusal_loss_cap_day')):
        send(c.service, run, None, sent)
    assert sent == []
    send(c.service, run, order, sent)
    assert sent == [('POST', URL, BODY.encode())]


def test_protective_order_refuses_unknown_loss_even_when_a_source_reaches_the_cap(case):
    c = case
    line, _, order, run = setup(c)
    observe(c, line, None, source='second-source')
    words(c, line, order)
    sent = []

    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent)
    assert denied.value.code == 'loss_unknown'
    assert str(denied.value) == msg('owner_roots.refusal_loss_unknown')
    assert sent == []
    assert c.service._browser_request(run['id']) is None
    assert [trip['cap'] for trip in trips(c)] == [owner_roots.LOSS_CAP_DAY]

    observe(c, line, 1000, source='second-source')
    assert send(c.service, run, order, sent)['data'] == {'ok': True}
    assert sent == [('POST', URL, BODY.encode())]


def test_a_one_use_unknown_loss_approval_cannot_dispatch_a_protective_order(case):
    c = case
    line, _, order, run = setup(c, totals=())
    words(c, line, order)
    sent = []

    with pytest.raises(ApiError, match=msg('owner_roots.refusal_loss_unknown')):
        send(c.service, run, None, sent)
    offer = c.service._browser_request(run['id'])
    assert c.service.browser_step_decision({'work_id': run['id'], 'decision': 'approve',
                                            'digest': offer['offer_digest']})['approved']

    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent)
    assert denied.value.ran is False
    assert sent == []
    assert c.service._browser_request(run['id'])['state'] == 'issued'


def test_a_repeat_needs_its_own_owner_confirmation(case):
    c = case
    line, delegation, order, run = setup(c)
    words(c, line, order)
    sent = []
    send(c.service, run, order, sent)
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (run['id'],))
    retry_run = run_of(c, command_row(c, line, key='repeat-row'))
    typed = owner(c, 'Show me a repeat of that protective order', 'draft-repeat')
    repeat = line_call(c, typed, line, DRAFT, protective_proposal=proposal(delegation))['id']
    for candidate in (order, repeat):
        with pytest.raises(ApiError) as denied:
            send(c.service, retry_run, candidate, sent)
        assert denied.value.code == 'protective_unavailable'
    assert len(sent) == 1
    words(c, line, repeat)
    send(c.service, retry_run, repeat, sent)
    assert sent == [('POST', URL, BODY.encode())] * 2


def test_other_line_and_account_cannot_use_the_confirmation(case):
    c = case
    line, root, order, run = setup(c)
    words(c, line, order)
    other_line = open_line(c, 'Other line')
    other_run = run_of(c, command_row(c, other_line, key='different-line'))
    save_slot(c.store, 'other-account', [HOST], SECRET, money=True)
    sent = []
    for job, changes in ((other_run, {}), (run, {'slot': 'other-account'})):
        with pytest.raises(ApiError) as denied:
            send(c.service, job, order, sent, **changes)
        assert denied.value.code == 'protective_unavailable'
    assert sent == []


def test_a_protective_order_id_does_not_reroute_a_nonpayment_mutation(case):
    c = case
    line, _, order, run = setup(c, money=False)
    words(c, line, order)
    sent = []
    with pytest.raises(ApiError) as denied:
        send(c.service, run, order, sent, effect='mutate')
    assert denied.value.code == 'protective_unavailable' and sent == []
    send(c.service, run, order, sent)
    assert sent == [('POST', URL, BODY.encode())]
