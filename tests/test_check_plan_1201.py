"""Work-scoped plan updates through the host tool, encrypted store and check scheduler."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import threading

import pytest

from personal_agent import agent_runtime as runtime, code_run, condition_checks as checks, preparations as prep
from personal_agent.api_credentials import MAX_STATE_BYTES, ApiCredentials
from personal_agent.api_requests import save_slot
from personal_agent.bounded_execution import AgentOSMcpTools
from personal_agent.messages import msg
from personal_agent.providers import ModelAdapter
from test_agency_loop import CFG, Script, call, finish as complete, judgments
from test_code_run import FakeProcess
from test_condition_check_orders_1194 import ARGS_WITH_SET, POST, Transport, receipts, start_piece, switch
from test_condition_check_state_972 import StateProcess, keyed, run, saved  # noqa: F401 - fixture
from test_condition_checks_972 import (  # noqa: F401 - fixture
    HOST, SECRET, WIRE, case, current, finish, prepared, prove, record, schedule, wake_job,
)
from test_preparations import engine


ACTION = 'update_check_state'
CALL = {'connection': 'fixture', 'method': 'POST', 'host': HOST, 'path': '/orders', 'action_id': 'order-1'}


def arguments(row, patch):
    return {'preparation_id': row['id'], 'check_digest': json.loads(row['check_spec'])['digest'],
            'patch': json.dumps(patch)}


def capabilities(c, work_id, *, adapter=None, record=lambda *args: None):
    return runtime.Capabilities(c.store, adapter, CFG, '', work_id, record, allowed_tools={ACTION},
                                check_state_update=lambda args: c.checks.update_state(work_id, args),
                                judgments=judgments(True))


def update(c, work_id, row, values, **overrides):
    return AgentOSMcpTools(capabilities(c, work_id)).call(ACTION, arguments(row, values) | overrides)


def line(c):
    return c.service.lines.open(c.owner, task='Observe the condition', report_promise='Report findings')['line_id']


def plain(c, work, line_id, goal='Plan the next step'):
    """A row without a check, set up by ``work`` for ``line_id`` ('none' for no line)."""
    result = c.service.preparation_scheduler(c.store.job(work), '')({
        'offer': 'Plan the next step', 'kind': 'prepare', 'goal': goal,
        'due': datetime.fromtimestamp(c.clock[0] + 60, timezone.utc).isoformat(), 'line': line_id,
    })
    return c.preps.get(result['preparation_id'])


def planning_run(c, row):
    assert c.preps.run_now(row['id'], channel='web', chat_id=None)
    return wake_job(c, row)['id']


def test_a_line_row_set_up_beside_the_check_updates_it(keyed):
    """#1596: one Work sets up a planning row and a between-run check for one line; the plan reaches the check."""
    c = keyed
    line_id = line(c)
    check = prepared(c, line=line_id)
    planning = plain(c, c.owner, line_id)
    assert planning['created_from'] == check['created_from'] == c.owner and planning['line_id'] == line_id
    run(c, '{"count":1}')
    work = planning_run(c, planning)
    target = {'preparation_id': check['id'], 'check_digest': arguments(check, {})['check_digest']}
    assert target in c.checks.state_targets(planning['id'])
    # A state patch stays a state patch: the check's hosts, secrets and standing do not move.
    patch = {'plan': {'limit': 4}, 'hosts': ['elsewhere.example'], 'secrets': ['OTHER']}
    assert update(c, work, check, patch)['keys'] == ['hosts', 'plan', 'secrets']
    after = current(c, check)
    assert (after['check_spec'], after['accepted_by']) == (check['check_spec'], check['accepted_by'])
    assert json.loads(saved(c, check)) == {'count': 1, **patch}
    with pytest.raises(runtime.ToolError) as exc:
        update(c, work, check, {'calls': [{**CALL, 'secrets': 'OTHER'}]})
    assert exc.value.code == 'invalid_check_state'
    c.preps.cancel(check['id'])
    assert not c.checks.state_targets(planning['id'])
    with pytest.raises(runtime.ToolError) as exc:
        update(c, work, check, {'plan': 5})
    # An ended row links nothing, so a cancelled sibling check is out of scope, not merely inactive.
    assert exc.value.code == 'check_outside_preparation_tree'


@pytest.mark.parametrize('relation', ['other_work', 'other_line', 'no_line'])
def test_a_row_without_the_checks_line_and_origin_cannot_update_it(keyed, relation):
    c = keyed
    line_id = line(c)
    check = prepared(c, line=line_id)
    run(c, '{"count":1}')
    if relation == 'other_work':
        planning = plain(c, c.store.enqueue('Plan the same line', 'owner-2', owner_typed=True), line_id)
    else:
        planning = plain(c, c.owner, line(c) if relation == 'other_line' else 'none')
    work = planning_run(c, planning)
    assert all(item['preparation_id'] != check['id'] for item in c.checks.state_targets(planning['id']))
    with pytest.raises(runtime.ToolError) as exc:
        update(c, work, check, {'plan': 'out of scope'})
    assert exc.value.code == 'check_outside_preparation_tree'
    assert json.loads(saved(c, check)) == {'count': 1}


@pytest.mark.parametrize('beside', [True, False])
def test_a_line_run_is_told_only_of_checks_it_may_update_2187(keyed, beside):
    """The plan hand-over names exactly what ``update_check_state`` accepts from this row.

    A line whose check sits on a row another Work set up told each run to hand its plan to that check, and
    every call was refused as out of scope.
    """
    c = keyed
    line_id = line(c)
    check = prepared(c, line=line_id)
    owner = c.owner if beside else c.store.enqueue('Look at the same line often', 'owner-2', owner_typed=True)
    row = c.preps.get(plain(c, owner, line_id)['id'])
    frequent = {**row, 'every_seconds': 300}
    service = c.service.preparations_service
    shown = [item['preparation_id'] for item in c.checks.state_targets(row['id'])]
    assert shown == ([check['id']] if beside else [])
    for item in (row, frequent):
        note = service.plan_execute_note(item)
        assert (check['id'] in note) is beside
        assert ('update_check_state' in note) is beside, 'no hand-over is asked for without a check to take it'
    c.preps.cancel(check['id'])
    # With no live check on the line, a frequent row is still told how to add one of its own (#1253).
    assert service.plan_execute_note(row) == ''
    assert 'update_check_state' in service.plan_execute_note(frequent)


def test_replacing_a_planning_row_names_the_check_it_leaves_behind(keyed):
    """#2131: a later command replaces the planning row only; the check stays under the earlier command, and is told."""
    c = keyed
    line_id = line(c)
    check = prepared(c, line=line_id)
    planning = plain(c, c.owner, line_id)
    run(c, '{"count":1}')
    later = c.store.enqueue('Revise the plan', 'owner-2', owner_typed=True)

    def replace(target, work):
        return c.service.preparation_scheduler(c.store.job(work), '')({
            'offer': 'Plan the next step', 'kind': 'prepare', 'goal': 'Plan the revised step', 'replaces': target,
            'due': datetime.fromtimestamp(c.clock[0] + 60, timezone.utc).isoformat(), 'line': line_id})
    result = replace(planning['id'], later)
    assert result['replaced']['preparation_id'] == planning['id']
    assert [item['preparation_id'] for item in result['checks_left']] == [check['id']]
    assert check['id'] in result['next_step']

    # The later command's run never reaches the earlier command's check, and the refusal says what it can do instead.
    row = c.preps.get(result['preparation_id'])
    work = planning_run(c, row)
    with pytest.raises(runtime.ToolError) as exc:
        update(c, work, check, {'calls': [CALL]})
    assert exc.value.code == 'check_outside_preparation_tree'
    assert msg('checks.update_scope') in str(exc.value) and msg('checks.update_none') in str(exc.value)
    assert json.loads(saved(c, check)) == {'count': 1}

    # Replaced within the Work that set both up, or with the check already ended, nothing is left behind.
    beside = plain(c, c.owner, line_id, goal='Plan another step')
    assert 'checks_left' not in replace(beside['id'], c.owner)
    c.preps.cancel(check['id'])
    ended = plain(c, c.owner, line_id, goal='Plan a third step')
    assert 'checks_left' not in replace(ended['id'], c.store.enqueue('Revise again', 'owner-3', owner_typed=True))


def test_own_work_updates_next_check_and_preserves_bookkeeping(keyed):
    c = keyed
    row = prepared(c)
    run(c, '{"count":1}', stdout='Condition met')
    job = wake_job(c, row)
    args = arguments(row, {'plan': {'limit': 2}})
    assert args['check_digest'] in c.service.preparation_run_fact(job)
    assert update(c, job['id'], row, {'plan': {'limit': 2}})['keys'] == ['plan']
    finish(c, row)
    assert json.loads(run(c, '{"count":2,"plan":{"limit":2}}').seen) == {'count': 1, 'plan': {'limit': 2}}
    assert json.loads(run(c).seen) == {'count': 2, 'plan': {'limit': 2}}


def test_an_update_says_what_the_state_does_not_do_1965(keyed):
    """Still sends nothing from the state, and a key the check's code never names is told."""
    c = keyed
    row = prepared(c)
    run(c, stdout='Condition met')
    job = wake_job(c, row)
    code = json.loads(row['check_spec'])['arguments']['code']
    assert 'entry_plan' not in code
    told = update(c, job['id'], row, {'calls': [CALL], 'expires': None, 'entry_plan': {'limit': 2}})['next_step']
    assert msg('checks.update_calls_note') in told
    assert msg('checks.update_unnamed_keys', keys='entry_plan') in told
    # Holding or removing sends nothing the AI could be waiting for.
    assert 'next_step' not in update(c, job['id'], row, {'calls': [], 'entry_plan': None})


def test_only_the_same_piece_tree_can_update_a_check(keyed):
    c = keyed
    line_id = line(c)
    row = prepared(c, line=line_id)
    run(c, stdout='Condition met')
    piece = start_piece(c, start_piece(c, row))
    work = wake_job(c, piece)
    fact = c.service.preparation_run_fact(work)
    assert row['id'] in fact and arguments(row, {})['check_digest'] in fact
    assert update(c, work['id'], row, {'plan': {'limit': 3}})['keys'] == ['plan']

    # #1596: a row of the same line set up by another Work stays outside the check's scope.
    other = plain(c, c.store.enqueue('Observe something else', 'owner-2', owner_typed=True), line_id)
    assert c.preps.run_now(other['id'], channel='web', chat_id=None)
    for caller in (wake_job(c, other)['id'], c.owner):
        with pytest.raises(runtime.ToolError) as exc:
            update(c, caller, row, {'plan': 'out of scope'})
        assert exc.value.code == 'check_outside_preparation_tree'
    assert json.loads(saved(c, row)) == {'plan': {'limit': 3}}


@pytest.mark.parametrize('omit', [{}, {'preparation_id': '', 'check_digest': ' '}, {'check_digest': ''}])
def test_the_runs_only_check_is_the_default_target(keyed, omit):
    """#1670: with one check in the run's tree an omitted or empty target means it; authority is unchanged."""
    c = keyed
    line_id = line(c)
    row = prepared(c, line=line_id)
    run(c, stdout='Condition met')
    work = wake_job(c, start_piece(c, row))
    values = {'patch': json.dumps({'plan': {'limit': 4}})}
    if 'preparation_id' not in omit and omit:
        values['preparation_id'] = row['id']
    values.update(omit)
    assert AgentOSMcpTools(capabilities(c, work['id'])).call(ACTION, values)['keys'] == ['plan']
    assert json.loads(saved(c, row)) == {'plan': {'limit': 4}}

    # A Work with no check in its tree gets no default, and a named id outside the tree stays refused.
    other = plain(c, c.store.enqueue('Observe something else', 'owner-2', owner_typed=True), line_id)
    assert c.preps.run_now(other['id'], channel='web', chat_id=None)
    outsider = wake_job(c, other)['id']
    unnamed = AgentOSMcpTools(capabilities(c, outsider)).call(ACTION, {'patch': '{}'})
    assert (unnamed['state'], unnamed['reason']) == ('skipped', 'no_check')  # #2012: nothing to update is not a failure
    with pytest.raises(runtime.ToolError) as exc:
        AgentOSMcpTools(capabilities(c, outsider)).call(ACTION, {'patch': '{}', 'preparation_id': row['id']})
    assert exc.value.code == 'check_outside_preparation_tree'
    assert json.loads(saved(c, row)) == {'plan': {'limit': 4}}


@pytest.mark.parametrize('end', ['cancel', 'replace'])
def test_ended_and_replaced_rows_refuse_writes(keyed, end):
    c = keyed
    row = prepared(c, line=line(c))
    run(c, '{"count":1}', stdout='Condition met')
    piece = start_piece(c, row)
    if end == 'cancel':
        c.preps.cancel(row['id'])
    else:
        replacement = schedule(c, goal='Revised observation', replaces=row['id'])
        assert replacement['id'] != row['id']
        assert not c.checks.state_targets(piece['id'])
        with pytest.raises(runtime.ToolError) as exc:
            update(c, wake_job(c, piece)['id'], replacement, {'plan': 1})
        assert exc.value.code == 'check_outside_preparation_tree'
    with pytest.raises(runtime.ToolError) as exc:
        update(c, wake_job(c, piece)['id'], row, {'plan': 1})
    assert exc.value.code == 'check_inactive'
    assert json.loads(saved(c, row)) == {'count': 1}


def test_cancellation_during_sealing_fences_the_write(keyed, monkeypatch):
    c = keyed
    row = prepared(c)
    run(c, '{"count":1}', stdout='Condition met')
    original_seal = ApiCredentials.seal_check_state

    def cancel_after_seal(credentials, *args):
        sealed = original_seal(credentials, *args)
        c.preps.cancel(row['id'])
        return sealed

    monkeypatch.setattr(ApiCredentials, 'seal_check_state', cancel_after_seal)
    with pytest.raises(runtime.ToolError) as exc:
        update(c, wake_job(c, row)['id'], row, {'plan': 1})
    assert exc.value.code == 'check_inactive'
    assert json.loads(saved(c, row)) == {'count': 1}


def test_previous_digest_refused_after_in_place_check_replacement(keyed):
    c = keyed
    row = prepared(c)
    run(c, '{"count":1}', stdout='Condition met')
    job = wake_job(c, row)
    spec = json.loads(row['check_spec'])
    args = {**spec['arguments'], 'code': 'print(2)'}
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
    runner = code_run.CodeRunner(c.store, job['id'], popen=lambda *a, **k: FakeProcess(), **WIRE)
    record(c, 'code_run', runner.run(args), work=job['id'])
    c.preps.change_own(row['id'], job['id'], 'check', {'check': {**args, 'every_seconds': 15}})
    updated = current(c, row)
    assert arguments(updated, {})['check_digest'] != spec['digest']
    with pytest.raises(runtime.ToolError) as exc:
        update(c, job['id'], row, {'plan': 1})
    assert exc.value.code == 'check_digest_mismatch'
    assert not saved(c, updated)
    update(c, job['id'], updated, {'plan': 2})
    assert json.loads(saved(c, updated)) == {'plan': 2}


def test_top_level_replacement_and_null_removal(keyed):
    c = keyed
    row = prepared(c)
    run(c, '{"plan":{"keep":1},"obsolete":true,"count":4}', stdout='Condition met')
    work_id = wake_job(c, row)['id']
    update(c, work_id, row, {'obsolete': None, 'plan': {'new': None}})
    assert json.loads(saved(c, row)) == {'plan': {'new': None}, 'count': 4}


@pytest.mark.parametrize('patch', [
    '[1,2]', 'null', 'malformed', '{"value":NaN}', json.dumps({'big': 'x' * MAX_STATE_BYTES}),
    json.dumps({'also_big': 'y' * (MAX_STATE_BYTES // 2)}),
], ids=['list', 'null', 'malformed', 'nan', 'large-patch', 'large-result'])
def test_invalid_patch_or_result_is_refused_atomically(keyed, patch):
    c = keyed
    row = prepared(c)
    original = json.dumps({'existing': 'x' * (MAX_STATE_BYTES // 2)})
    run(c, original, stdout='Condition met')
    with pytest.raises(runtime.ToolError) as exc:
        update(c, wake_job(c, row)['id'], row, {}, patch=patch)
    assert exc.value.code == 'invalid_check_state'
    assert saved(c, row) == original


def test_inflight_check_rebases_changes_onto_the_new_plan(keyed):
    c = keyed
    row = prepared(c, line=line(c))
    baseline = {'plan': {'limit': 1}, 'drop_by_work': 1, 'drop_by_check': 2, 'count': 1}
    run(c, json.dumps(baseline), stdout='Condition met')
    piece = start_piece(c, row)
    loaded, release = threading.Event(), threading.Event()

    class BlockedCheck(StateProcess):
        def _lines(self):
            for line in super()._lines():
                loaded.set()
                assert release.wait(10)
                yield line

    process = BlockedCheck(json.dumps({'plan': {'limit': 99}, 'drop_by_work': 1, 'count': 2, 'check_null': None}))
    c.processes.append(process)
    with ThreadPoolExecutor() as pool:
        settled = pool.submit(c.checks.run_due)
        try:
            assert loaded.wait(5)
            assert json.loads(process.seen) == baseline
            write = pool.submit(update, c, wake_job(c, piece)['id'], row,
                                {'plan': {'limit': 2}, 'drop_by_work': None})
            assert write.result(timeout=5)['keys'] == ['drop_by_work', 'plan']
        finally:
            release.set()
        assert settled.result(timeout=5)
    assert json.loads(saved(c, row)) == {'plan': {'limit': 2}, 'count': 2, 'check_null': None}


@pytest.mark.parametrize('owner_accepted', [False, True])
def test_check_dispatch_uses_plan_and_existing_authority(keyed, owner_accepted):
    c = keyed
    save_slot(c.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=True,
              code={'fields': ['TOKEN']})
    c.service.use_decision_engine(engine(preparation=owner_accepted))
    args = {**ARGS_WITH_SET, 'code': f'''import json
import os
from pathlib import Path
from urllib.request import Request, urlopen

if state := os.environ.get("CHECKSTATEFILE"):
    plan = json.loads(Path(state).read_text()).get("plan")
    if plan:
        urlopen(Request("https://{HOST}{POST['path']}", json.dumps(plan).encode(), method="POST"))
'''}
    prove(c, args)
    row = schedule(c, args)
    assert row['accepted_by'] in (prep.OWNER_ACCEPTED if owner_accepted else prep.SELF_SET)
    switch(c, True)
    run(c, stdout='Condition met')
    plan = {'order_id': 'next-effect'}
    update(c, wake_job(c, row)['id'], row, {'plan': plan})
    after = current(c, row)
    assert (after['accepted_by'], after['check_spec']) == (row['accepted_by'], row['check_spec'])
    finish(c, row)
    sent = []

    class PlanTransport(Transport):
        def _lines(self):
            state = json.loads(Path(self.config['env'][checks.STATE_ENV]).read_text())
            self.request = dict(POST, bodyText=json.dumps(state['plan']))
            self._requests = [self.request]
            yield from super()._lines()

    process = PlanTransport(sent)
    c.processes.append(process)
    assert c.checks.run_due()
    decision, = process.decisions
    assert decision['allow'] is owner_accepted
    assert len(receipts(c, row, 'payment_autonomy')) == int(owner_accepted)
    assert len(receipts(c, row)) == int(owner_accepted)
    assert [json.loads(request['bodyText']) for request in sent] == ([plan] if owner_accepted else [])


def test_tool_result_and_work_evidence_keep_only_redacted_keys_and_size(keyed):
    c = keyed
    row = prepared(c)
    run(c, stdout='Condition met')
    work_id = wake_job(c, row)['id']
    c.store.secret('telegram_token', SECRET)
    fresh = 'fresh-opaque-state-value-0001'
    alternate = 'value-only-used-by-the-check'
    patch = {'plan': {'payload': fresh, 'secondary': alternate}, SECRET: 1, fresh: 2}
    args = arguments(row, patch)
    tool = call('update', ACTION, **args, status=f'Updating {alternate}')
    script = Script({'tool_calls': [tool]}, complete('done', 'update', summary='Updated.'))

    def record(name, status, detail):
        with c.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (work_id, name, status, detail, c.clock[0]))

    caps = capabilities(c, work_id, adapter=ModelAdapter(script), record=record)
    runtime.run_agent(caps.adapter, CFG, '', [{'role': 'user', 'content': 'Update the check'}], '', caps, record)
    results = [json.loads(message['content']) for message in script.bodies[1]['messages'] if message['role'] == 'tool']
    result, = results
    # #1265: a stored secret used as a key stays redacted; the values the Work wrote are its own plan.
    assert result['keys'].count('[redacted]') == 1 and 'plan' in result['keys'] and fresh in result['keys']
    assert result['bytes'] == len(saved(c, row).encode())
    assert json.loads(saved(c, row)) == patch

    events = c.store.task_events(work_id)
    event, = [event for event in events if event['tool'] == ACTION and event['status'] == 'succeeded']
    assert event['trace']['evidence'] == {'keys': result['keys'], 'bytes': result['bytes']}
    assert SECRET not in json.dumps(results)
    assert SECRET not in json.dumps(events)


def test_stale_digest_refusal_lists_live_targets_1693(keyed):
    c = keyed
    row = prepared(c)
    run(c, '{"count":1}', stdout='Condition met')
    work = wake_job(c, row)
    with pytest.raises(runtime.ToolError) as exc:
        update(c, work['id'], row, {'plan': 1}, check_digest='0' * 64)
    assert exc.value.code == 'check_digest_mismatch'
    assert row['id'] in str(exc.value) and arguments(row, {})['check_digest'] in str(exc.value)


def test_patch_to_an_active_row_without_a_check_skips_and_lists_live_targets(keyed):
    c = keyed
    row = prepared(c, line=line(c))
    run(c, stdout='Condition met')
    piece = start_piece(c, row)
    work = wake_job(c, piece)
    result = update(c, work['id'], row, {'plan': 1}, preparation_id=piece['id'])
    assert (result['state'], result['reason']) == ('skipped', 'no_check')
    assert row['id'] in result['next_step'] and arguments(row, {})['check_digest'] in result['next_step']
    assert not current(c, piece)['check_spec']
    assert not saved(c, row)


def test_inactive_refusal_names_the_creation_path_when_no_target_1693(keyed):
    c = keyed
    row = prepared(c)
    run(c, '{"count":1}', stdout='Condition met')
    work = wake_job(c, row)
    c.preps.cancel(row['id'])
    with pytest.raises(runtime.ToolError) as exc:
        update(c, work['id'], row, {'plan': 1})
    assert exc.value.code == 'check_inactive'
    assert msg('checks.update_none') in str(exc.value)


def test_outside_tree_refusal_leaks_no_target_1693(keyed):
    c = keyed
    line_id = line(c)
    row = prepared(c, line=line_id)
    run(c, stdout='Condition met')
    other = plain(c, c.store.enqueue('Observe something else', 'owner-2', owner_typed=True), line_id)
    assert c.preps.run_now(other['id'], channel='web', chat_id=None)
    with pytest.raises(runtime.ToolError) as exc:
        update(c, wake_job(c, other)['id'], row, {'plan': 1})
    assert exc.value.code == 'check_outside_preparation_tree'
    assert row['id'] not in str(exc.value) and arguments(row, {})['check_digest'] not in str(exc.value)
