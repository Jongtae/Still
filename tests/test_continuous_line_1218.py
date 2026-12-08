"""#1237 through the existing scheduler, encrypted check state and effect broker."""
from datetime import datetime, timezone
import json

import pytest

from personal_agent import agent_runtime as runtime, code_run, condition_checks as checks, preparations as prep
from personal_agent.api_requests import UNKNOWN_EFFECT_TEXT, ApiError, ApiRequests, save_slot
from personal_agent.browser_jar import MemoryKey
from personal_agent.decision import BinaryDecision, FixtureDecisionEngine, OUTCOME_DECIDED, fixture_confidence
from personal_agent.messages import msg
from test_check_plan_1201 import update
from test_code_run import FakeProcess
from test_condition_check_orders_1194 import ARGS_WITH_SET, POST, receipts, run_due, setup_check, start_piece, switch
from test_condition_check_state_972 import StateProcess, saved
from test_condition_checks_972 import (  # noqa: F401
    HOST, SECRET, WIRE, case, current, finish, prove, record, schedule as schedule_check, status, tick, wake_job,
)
from test_preparations import engine


def at(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def owner(c, message, key):
    work_id = c.store.enqueue(message, key, owner_typed=True, owner_words=True)
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work_id,))
    return c.store.job(work_id)


def schedule(c, job, line_id, **overrides):
    args = {'kind': 'prepare', 'offer': 'Work on incoming reports', 'goal': 'Process the next report',
            'due': at(c.clock[0] + 120), 'line': line_id, **overrides}
    result = c.service.preparation_scheduler(job, '')(args)
    return c.preps.get(result['preparation_id'])


def open_line(c, title='Incoming reports'):
    return c.service.lines.open(c.owner, title=title, task=f'Process {title.lower()}',
                                report_promise='Report changes')['line_id']


def start(c, row):
    c.clock[0] = row['due_at']
    assert c.preps.start(row, channel='web', chat_id=None, now=c.clock[0])
    job = wake_job(c, row)
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    return c.store.job(job['id'])


def allowed(**overrides):
    return {'connection': 'fixture', 'method': 'POST', 'host': HOST, 'path': '/orders/*',
            'action_id': 'send-1', 'idempotency_header': 'Idempotency-Key', **overrides}


def install_plan(c, row, **overrides):
    tick(c, {'stdout': 'Update the check plan'})
    work = wake_job(c, row)
    update(c, work['id'], row, {'calls': [allowed()], 'expires': at(c.clock[0] + 120), 'count': 1, **overrides})
    finish(c, row)
    c.clock[0] += 15


@pytest.mark.parametrize('overrides', [
    {},
    {'path': '/orders'},
    {'path': '/orders/%2e%2e/outside'},
    {'method': 'PATCH'},
    {'headers': [['Idempotency-Key', 'different']]},
])
def test_current_plan_is_checked_at_dispatch(case, overrides):
    row = setup_check(case)
    switch(case, True)
    install_plan(case, row)
    request = {**POST, 'path': '/orders/1', 'headers': [['IDEMPOTENCY-KEY', 'send-1']], **overrides}
    sent = []
    decision = run_due(case, sent, request=request)
    assert decision['allow'] is (not overrides)
    assert sent == ([] if overrides else [request])
    assert len(receipts(case, row)) == int(not overrides)


def test_same_action_id_cannot_dispatch_again_with_a_different_body(case):
    row = setup_check(case)
    switch(case, True)
    install_plan(case, row)
    sent = []
    request = {**POST, 'path': '/orders/1', 'headers': [['Idempotency-Key', 'send-1']]}
    assert run_due(case, sent, request=request)['allow']
    update(case, wake_job(case, row)['id'], row, {'expires': at(case.clock[0] + 120)})
    finish(case, row)
    case.clock[0] += 15
    assert not run_due(case, sent, request={**request, 'bodyText': '{"version":2}'})['allow']
    assert sent == [request] and len(receipts(case, row)) == 1


def test_expired_plan_holds_and_replans_on_the_same_row(case):
    row = setup_check(case)
    switch(case, True)
    install_plan(case, row, expires=at(case.clock[0] + 15))
    sent = []
    request = {**POST, 'path': '/orders/1', 'headers': [['Idempotency-Key', 'send-1']]}
    assert not run_due(case, sent, request=request)['allow']
    assert not receipts(case, row)
    job = wake_job(case, row)
    assert prep.preparation_of(job['request_key']) == row['id']
    assert msg('checks.plan_refresh') in checks.handoff_event(case.store, job)['trace']['output']
    assert status(case, row)['wakes'] == 2
    update(case, job['id'], row, {'expires': at(case.clock[0] + 120)})
    finish(case, row)
    case.clock[0] += 15
    assert run_due(case, sent, request=request)['allow']
    assert sent == [request]


def test_an_expired_plan_alone_does_not_spend_a_wake(case):
    """#1663: a quiet run with an expired plan stays quiet; the note goes with the next real wake."""
    row = setup_check(case)
    switch(case, True)
    install_plan(case, row, expires=at(case.clock[0] + 15))
    before = status(case, row)['wakes']
    tick(case, {'stdout': ''})
    assert status(case, row)['wakes'] == before
    assert status(case, row)['last_result'] == 'quiet'
    case.clock[0] = current(case, row)['check_next_at']
    tick(case, {'stdout': 'Price reached the level'})
    assert status(case, row)['wakes'] == before + 1
    output = checks.handoff_event(case.store, wake_job(case, row))['trace']['output']
    assert 'Price reached the level' in output and msg('checks.plan_refresh') in output


@pytest.mark.parametrize('scheduled', [True, False])
def test_authenticated_steer_clears_plan_before_dispatch_reservation(case, monkeypatch, scheduled):
    c = case
    line_id = open_line(c)
    row = setup_check(c, line=line_id)
    switch(c, True)
    install_plan(c, row, expires=at(c.clock[0] + 600))
    work = owner(c, 'Review incoming reports', 'review')
    if scheduled:
        work = start(c, schedule(c, work, line_id))
    else:
        c.service.preparations_service.line_handler(work)({'action': 'read', 'line': line_id})
    source = c.store.enqueue('Use the revised limit', 'steer', owner_typed=True, owner_words=True)
    guard = ApiRequests._effect_guard

    def correct_before_reserving(api, *args, **kwargs):
        if kwargs.get('method') is not None:
            assert c.store.add_steer(work['id'], source, 'Use the revised limit')
        return guard(api, *args, **kwargs)

    monkeypatch.setattr(ApiRequests, '_effect_guard', correct_before_reserving)
    sent = []
    assert not run_due(c, sent, request={**POST, 'path': '/orders/1',
                                         'headers': [['Idempotency-Key', 'send-1']]})['allow']
    assert not sent and not receipts(c, row)
    assert json.loads(saved(c, row)) == {'calls': [], 'count': 1}


def test_stop_clears_plan_before_a_check_can_be_restored(case):
    line_id = open_line(case)
    row = setup_check(case, line=line_id)
    install_plan(case, row)
    case.service.preparations_service.stop_line(line_id, end_line=False)
    assert current(case, row)['state'] == prep.STATE_CANCELLED
    assert json.loads(saved(case, row)) == {'calls': [], 'count': 1}


def test_check_bookkeeping_cannot_widen_plan_permissions(case):
    row = setup_check(case)
    install_plan(case, row)
    process = StateProcess('{"count":2}')
    case.processes.append(process)
    assert case.checks.run_due()
    state = json.loads(saved(case, row))
    assert state['count'] == 2 and state['calls'] == [allowed()] and state['expires']


def test_autonomy_off_holds_even_a_matching_plan(case):
    row = setup_check(case)
    switch(case, True)
    install_plan(case, row, calls=[allowed(path='/orders', idempotency_header='X-Action')])
    switch(case, False)
    sent = []
    assert not run_due(case, sent, request={**POST, 'headers': [['X-Action', 'send-1']]})['allow']
    assert not sent and not receipts(case, row)


def accept_resume(c, line_id):
    offered = c.preps.create(kind='prepare', goal='Resume the agreed work today', due_at=c.clock[0] + 120,
                             timezone='UTC', recurrence=None, channel='web', created_from=c.owner,
                             state=prep.STATE_PROPOSED, origin=prep.ORIGIN_LINE_RESUME, line_id=line_id,
                             offer='Continue today?')
    c.service.preparation_request({'operation': 'accept', 'id': offered['id'], 'fingerprint': prep.digest([offered])})
    return current(c, offered)


def test_owner_accepts_resume_and_its_check_and_piece_inherit_standing(case):
    c = case
    line_id = open_line(c)
    row = accept_resume(c, line_id)
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_BUTTON
    end = c.preps.owner_day_end(c.clock[0])
    notice = msg('lines.entrusted', title='Incoming reports', end=prep.local_text(end, c.service.home_zone()))
    with c.store.db() as db:
        assert db.execute('SELECT COUNT(*) FROM messages WHERE content=?', (notice,)).fetchone()[0] == 1
    job = start(c, row)
    c.store.api_slot_key = MemoryKey()
    save_slot(c.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True, code={'fields': ['TOKEN']})
    proof = code_run.CodeRunner(c.store, job['id'], popen=lambda *args, **kwargs: FakeProcess(), **WIRE)
    record(c, 'code_run', proof.run(ARGS_WITH_SET), work=job['id'])
    args = {'check': json.dumps({**ARGS_WITH_SET, 'every_seconds': 15}),
            'until': at(c.clock[0] + 900), 'goal': 'Check for a change'}
    with pytest.raises(runtime.ToolError) as exc:
        schedule(c, job, line_id, **{**args, 'until': at(end + 60)})
    assert exc.value.code == 'unattended_run'
    row = schedule(c, job, line_id, **args)
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_BUTTON
    assert row['standing_end'] == end
    c.clock[0] = row['due_at']
    switch(c, True)
    sent = []
    assert run_due(c, sent)['allow']
    assert sent == [POST]
    piece = start_piece(c, row)
    assert piece['accepted_by'] == prep.ACCEPTED_LINE_PIECE_OWNER
    assert piece['standing_end'] == end


def test_keep_today_judgment_uses_line_title_and_emits_one_notice(case):
    c = case
    line_id = open_line(c)
    other = open_line(c, 'Weekly summaries')
    seen = []

    def judge(context, proposition):
        if context.purpose != 'explicit-preparation-request':
            return None
        preview = context.facts['proposed_preparation']
        seen.append(preview)
        accepted = 'Continue the line' in preview and all(
            word in context.facts['owner_message'] for word in ('Incoming reports', 'today'))
        return BinaryDecision(OUTCOME_DECIDED, accepted, fixture_confidence())

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge))
    ambiguous = owner(c, 'Keep it running today', 'ambiguous')
    assert schedule(c, ambiguous, other)['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    job = owner(c, 'Keep Incoming reports running today', 'continue-today')
    row = schedule(c, job, line_id, every_minutes='5', until=at(c.clock[0] + 900))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert 'Incoming reports' in seen[-1] and 'Process incoming reports' in seen[-1]
    assert schedule(c, job, line_id, every_minutes='5', until=at(c.clock[0] + 900))['id'] == row['id']
    with c.store.db() as db:
        texts = [r['content'] for r in db.execute("SELECT content FROM messages WHERE role='assistant'")]
    [notice] = texts
    assert 'Incoming reports' in notice and prep.local_text(row['until_at'], c.service.home_zone()) in notice
    assert row['standing_end'] == row['until_at']
    assert '멈춰' in notice or 'stop' in notice
    assert '\n' not in notice
    assert 'ask which title' in runtime.ENTRUSTED_LINE_ARGUMENTS['action']
    with pytest.raises(runtime.ToolError) as exc:
        schedule(c, start(c, row), line_id, due=at(row['until_at'] + 60))
    assert exc.value.code == 'standing_window'


def test_keep_today_persists_standing_when_adopting_an_existing_proposal(case):
    c = case
    line_id = open_line(c)
    proposed = c.preps.create(kind='prepare', goal='Process the next report', due_at=c.clock[0] + 120,
                              timezone='UTC', recurrence=None, channel='web', created_from=c.owner,
                              state=prep.STATE_PROPOSED, line_id=line_id)
    c.service.use_decision_engine(engine(preparation=True))
    job = owner(c, 'Keep Incoming reports running today', 'adopt-today')
    accepted = schedule(c, job, line_id)
    assert accepted['id'] == proposed['id']
    assert accepted['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert accepted['standing_end'] == c.preps.owner_day_end(c.clock[0])


@pytest.mark.parametrize('steered', [False, True])
@pytest.mark.parametrize('standing', [prep.ACCEPTED_OWNER_BUTTON, prep.ACCEPTED_OWNER_WORK])
def test_correction_keeps_exact_row_standing(case, steered, standing):
    c = case
    line_id = open_line(c)
    original = c.preps.create(kind='prepare', goal='Old instruction', due_at=c.clock[0] + 60, timezone='UTC',
                               recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_SCHEDULED,
                               accepted_by=standing, line_id=line_id)
    c.service.use_decision_engine(engine(preparation=True))
    if steered:
        job = start(c, original)
        source = c.store.enqueue('Use the revised limits', 'correction', owner_typed=True, owner_words=True)
        assert c.store.add_steer(job['id'], source, 'Use the revised limits')
        c.store.claim_steers(job['id'])
    else:
        job = owner(c, 'Use the revised limits', 'correction')
    replacement = schedule(c, job, line_id, replaces=original['id'], goal='Use the revised limits')
    # The judgment here says the owner asked: accepted work keeps its exact standing, and a self-set
    # row replaced on the owner's own request takes the owner's standing (#1259).
    assert replacement['accepted_by'] == (standing if standing in prep.PAYMENT_STANDING
                                           else prep.ACCEPTED_OWNER_REQUEST)
    assert current(c, original)['state'] == prep.STATE_CANCELLED


@pytest.mark.parametrize(('failure', 'corrections'), [(None, 1), ('exit', 1), (None, 2)])
def test_check_correction_carries_dispatch_receipts(case, failure, corrections):
    c = case
    original = setup_check(c, line=open_line(c))
    switch(c, True)
    sent = []
    assert run_due(c, sent, failure=failure)['allow']
    receipt, = receipts(c, original)
    assert receipt['status'] == ('dispatching' if failure else 'observed')

    replacement = original
    for number in range(corrections):
        target = replacement
        c.owner = owner(c, f'Use correction {number}', f'correction-{number}')['id']
        assert prove(c, ARGS_WITH_SET)['check_proof']
        replacement = schedule_check(c, ARGS_WITH_SET, replaces=target['id'], goal=f'Use correction {number}')
        assert current(c, target)['state'] == prep.STATE_CANCELLED
        assert replacement['line_id'] == original['line_id']
        if target is not original:
            c.preps.delete(target['id'])

    decision = run_due(c, sent)
    assert not decision['allow']
    if failure:
        assert decision['reason'] == UNKNOWN_EFFECT_TEXT
    else:
        assert '이미 보낸 API 동작' in decision['reason']
    assert sent == ([] if failure else [POST])
    assert not receipts(c, replacement)
    with c.store.db() as db:
        assert prep.CHECK_RECORD_PREFIX + replacement['id'] in runtime.effect_record_ids(
            db, prep.CHECK_RECORD_PREFIX + original['id'])


@pytest.mark.parametrize('cycle', [True, False])
def test_invalid_replacement_ancestry_fails_closed(case, cycle):
    edges = [('next', 'original'), ('original', 'next')] if cycle else [
        (f'row-{i + 1}', f'row-{i}') for i in range(1025)]
    with case.store.db() as db:
        db.executemany("INSERT INTO tool_events(job_id,tool,status,detail,created) "
                       "VALUES (?,'preparation_lineage','replaced',?,?)",
                       [(row, json.dumps({'replaces': parent}), case.clock[0]) for row, parent in edges])
        record_id = prep.CHECK_RECORD_PREFIX + edges[0][1]
        with pytest.raises(runtime.EffectAncestryError, match='cyclic' if cycle else 'depth'):
            runtime.effect_record_ids(db, record_id)
        unrelated = prep.CHECK_RECORD_PREFIX + 'unrelated'
        assert runtime.effect_record_ids(db, unrelated) == {unrelated}


@pytest.mark.parametrize('same_line', [True, False])
def test_unrelated_check_keeps_its_own_dispatch_scope_after_correction(case, same_line):
    c = case
    line = open_line(c)
    original = setup_check(c, line=line)
    switch(c, True)
    sent = []
    assert run_due(c, sent)['allow']

    replacement = schedule_check(c, ARGS_WITH_SET, replaces=original['id'], goal='Revised observation')
    assert current(c, original)['state'] == prep.STATE_CANCELLED
    assert not run_due(c, sent)['allow']
    unrelated_line = line if same_line else open_line(c, 'Other reports')
    unrelated = schedule_check(c, ARGS_WITH_SET, line=unrelated_line, goal='Independent observation')
    unrelated, _ = c.preps.entrust_payment(unrelated['id'], prep.ACCEPTED_OWNER_BUTTON)  # #1617: the owner's button
    c.preps.pause(replacement['id'])
    assert run_due(c, sent)['allow']
    assert sent == [POST, POST]
    assert len(receipts(c, unrelated)) == 1


@pytest.fixture(params=['keep-today', 'resume-offer'])
def today_row(case, request):
    line_id = open_line(case)
    if request.param == 'resume-offer':
        return accept_resume(case, line_id)
    case.service.use_decision_engine(engine(preparation=True))
    job = owner(case, 'Keep Incoming reports running today', 'keep-today')
    row = schedule(case, job, line_id)
    # #1617: the owner's button on the scheduled notice entrusts today's row with payment, within its day.
    return case.preps.entrust_payment(row['id'], prep.ACCEPTED_OWNER_BUTTON)[0]


def test_today_piece_cannot_be_moved_to_tomorrow(case, today_row):
    end = case.preps.owner_day_end(case.clock[0])
    line_id = today_row['line_id']
    job = start(case, today_row)
    with pytest.raises(runtime.ToolError) as exc:
        schedule(case, job, line_id, due=at(end + 60))
    assert exc.value.code == 'standing_window'
    piece = schedule(case, job, line_id, due=at(case.clock[0] + 600))
    with pytest.raises(runtime.ToolError) as exc:
        schedule(case, job, line_id, due=at(end + 60))
    assert exc.value.code == 'standing_window'
    assert current(case, piece)['due_at'] == piece['due_at']
    assert piece['standing_end'] == end


@pytest.mark.parametrize('window', [False, True])
def test_replacement_cannot_extend_today_standing(case, today_row, window):
    end = case.preps.owner_day_end(case.clock[0])
    line_id = today_row['line_id']
    case.service.use_decision_engine(engine(preparation=True))
    job = owner(case, 'Use the revised limits', 'correction')
    args = {'every_minutes': '5', 'until': at(end + 60)} if window else {'due': at(end + 60)}
    with pytest.raises(runtime.ToolError) as exc:
        schedule(case, job, line_id, replaces=today_row['id'], **args)
    assert exc.value.code == 'standing_window'
    assert current(case, today_row)['state'] == prep.STATE_SCHEDULED
    replacement = schedule(case, job, line_id, replaces=today_row['id'], goal='Use the revised limits')
    assert replacement['standing_end'] == end
    assert current(case, today_row)['state'] == prep.STATE_CANCELLED


@pytest.mark.parametrize('in_flight', [False, True])
def test_payment_dispatch_after_today_standing_ends(case, today_row, monkeypatch, in_flight):
    end = case.preps.owner_day_end(case.clock[0])
    job = start(case, today_row)
    switch(case, True)
    api = money_api(case, job, lambda *_a, **_kw: pytest.fail('sent after the cutoff'))
    if in_flight:
        guard = api._effect_guard

        def cross_cutoff(*args, **kwargs):
            if kwargs.get('method') is not None:
                case.clock[0] = end + 1
            return guard(*args, **kwargs)

        monkeypatch.setattr(api, '_effect_guard', cross_cutoff)
    else:
        case.clock[0] = end + 1
    with pytest.raises(ApiError if in_flight else runtime.ToolError) as exc:
        api.call({'slot': 'fixture', 'url': f'https://{HOST}/orders', 'method': 'POST', 'body': '{}'})
    assert str(exc.value) == msg('payment_autonomy.standing_required')
    assert case.service.self_set_run(job)
    assert not case.service.browser_step_requests()
    assert not any(event['tool'] == 'payment_autonomy' for event in case.store.task_events(job['id']))


def money_api(c, job, transport):
    c.store.api_slot_key = MemoryKey()
    save_slot(c.store, 'fixture', [HOST], SECRET, encrypted=True, money=True)
    return ApiRequests(c.store, job['id'], approvals=c.service.browser_approvals_for(job), transport=transport)


def test_ordinary_owner_accepted_line_can_schedule_and_pay_tomorrow(case):
    c = case
    line_id = open_line(c)
    tomorrow = c.preps.owner_day_end(c.clock[0]) + 60
    row = c.preps.create(kind='prepare', goal='Report changes', due_at=c.clock[0] + 60, timezone='UTC',
                         recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_PROPOSED,
                         line_id=line_id)
    row = c.preps.accept(row['id'], prep.ACCEPTED_OWNER_SETTINGS)
    piece = schedule(c, start(c, row), line_id, due=at(tomorrow))
    job = start(c, piece)
    switch(c, True)
    sent = []

    def transport(*args, **kwargs):
        sent.append(args)
        return 200, {'content-type': 'application/json'}, b'{}'

    api = money_api(c, job, transport)
    api.call({'slot': 'fixture', 'url': f'https://{HOST}/orders', 'method': 'POST', 'body': '{}'})
    assert len(sent) == 1
    assert not c.service.self_set_run(job)


@pytest.mark.parametrize(('origin', 'standing'), [
    (prep.ORIGIN_DREAM, prep.ACCEPTED_DREAM),
    (prep.ORIGIN_DAY_PLAN, prep.ACCEPTED_DAY_PLAN),
    (prep.ORIGIN_LINE_ACCOUNT, prep.ACCEPTED_OWNER_WORK),
])
def test_self_set_runs_cannot_pay_and_explain_why(case, origin, standing):
    c = case
    line_id = open_line(c)
    c.store.api_slot_key = MemoryKey()
    save_slot(c.store, 'fixture', [HOST], SECRET, encrypted=True, money=True)
    row = c.preps.create(kind='prepare', goal='Report changes', due_at=c.clock[0] + 60, timezone='UTC',
                         recurrence=None, channel='web', created_from=c.owner, state=prep.STATE_SCHEDULED,
                         origin=origin, line_id=line_id, accepted_by=standing)
    job = start(c, row)
    switch(c, True)
    api = ApiRequests(c.store, job['id'], approvals=c.service.browser_approvals_for(job),
                      transport=lambda *_a, **_kw: pytest.fail('sent without owner standing'))
    with pytest.raises(runtime.ToolError) as exc:
        api.call({'slot': 'fixture', 'url': f'https://{HOST}/orders', 'method': 'POST', 'body': '{}'})
    assert exc.value.code == 'unattended_run'
    assert str(exc.value) == msg('payment_autonomy.standing_required')
    assert not c.service.browser_step_requests()
