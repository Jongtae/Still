"""Inventory Still's emitted Work refusal codes, including indirect gate codes."""
import ast
import re

import pytest
from pathlib import Path

from personal_agent.refusal_resolutions import REGISTRY

SOURCE = Path(__file__).resolve().parents[1] / 'src'
ERROR_CODE_POSITION = {
    'ToolError': 1, 'ApiError': 1, 'CodeRunError': 1, 'ContextRefusal': 1,
    'WorkDownloadError': 1, 'SkillError': 1, 'SearchProviderError': 1,
    'PublicDownloadError': 0, 'PreparationRefusal': 0, 'RootRefusal': 0,
    'PaceRefusal': 0, 'TermsRefusal': 0, 'LineRefusal': 0, 'QueryRefused': 1,
    'PeerError': 0, 'WorkerError': 0, 'AdapterUnavailable': 1,
}
GATE_TABLES = {
    'BUDGET_CODES', 'BUDGET_LAPSE_TEXTS', 'PRE_DISPATCH_CODES',
    'COMPENSATION_TEXT', 'CLAIM_REJECTIONS', 'UNUSABLE_CALL_CODES',
    'TRANSIENT_STEP_CODES', 'LOOP_GUARD_CODES', 'UNRUN_TARGET_CODES', 'MEMORY_REFUSALS',
}
CODE_FUNCTIONS = {'effect_mutation_refusal', 'classify_failure'}


def _values(node, constants):
    """Read literals, aliases, code collections and conditional expressions."""
    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else set()
    if isinstance(node, (ast.Name, ast.Attribute)):
        name = node.id if isinstance(node, ast.Name) else node.attr
        return constants.get(name, set())
    if isinstance(node, ast.Dict):
        children = node.keys
    elif isinstance(node, (ast.Set, ast.List, ast.Tuple)):
        children = node.elts
    elif isinstance(node, ast.IfExp):
        children = (node.body, node.orelse)
    elif isinstance(node, ast.BoolOp):
        children = node.values
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        children = node.args if node.func.id in {'tuple', 'frozenset', 'set'} else ()
        if node.func.id == 'getattr':
            children = node.args[2:3]
    elif isinstance(node, ast.Return):
        return _values(node.value, constants)
    else:
        return set()
    return set().union(*(_values(child, constants) for child in children))


def refusal_inventory():
    trees = {file.stem: ast.parse(file.read_bytes()) for file in SOURCE.rglob('*.py')}
    constants = {}
    for tree in trees.values():
        for node in tree.body:
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = node.targets[0]
            if isinstance(target, ast.Name) and target.id.isupper():
                constants.setdefault(target.id, set()).update(_values(node.value, {}))
            if isinstance(target, ast.Tuple) and isinstance(node.value, ast.Tuple):
                for name, value in zip(target.elts, node.value.elts):
                    if isinstance(name, ast.Name) and name.id.isupper():
                        constants.setdefault(name.id, set()).update(_values(value, {}))

    # Code-producing calls with context-dependent codes are traced to their
    # origin, rather than guessing from the local variable's name.
    codes = set().union(*(constants[name] for name in GATE_TABLES))
    for name, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                function = node.func
                called = getattr(function, 'id', getattr(function, 'attr', ''))
                position = ERROR_CODE_POSITION.get(called)
                if called in {'refuse', 'refusal_text', 'refusal_error', '_refuse_request', 'problem'}:
                    position = 0
                if called == 'mark_refusal':
                    position = 1
                if position is not None and len(node.args) > position:
                    codes.update(_values(node.args[position], constants) - {'code'})
                for keyword in node.keywords:
                    if keyword.arg == 'code' and not isinstance(keyword.value, ast.Dict):
                        codes.update(_values(keyword.value, constants))
            if isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value in {'code', 'refused_because'} and not isinstance(value, ast.Dict):
                        codes.update(_values(value, constants))
            if isinstance(node, ast.FunctionDef):
                if name == 'payment_authority' and node.name == 'bound_codes':
                    for child in ast.walk(node):
                        if isinstance(child, ast.Return):
                            codes.update(_values(child, constants))
                if (name == 'agent_runtime' and node.name in CODE_FUNCTIONS or
                        name == 'owner_roots' and node.name in {'refusal', 'compensation_refusal'}):
                    for child in ast.walk(node):
                        if (isinstance(child, ast.Assign) and any(
                                isinstance(target, ast.Name) and target.id == 'code' for target in child.targets)):
                            codes.update(_values(child.value, constants))
                        if isinstance(child, ast.Return):
                            value = child.value
                            if isinstance(value, ast.Tuple):
                                value = value.elts[0]
                            codes.update(_values(value, constants))
    return {code for code in codes if re.fullmatch(r'[a-z][a-z0-9_-]*', code)}


def test_emitted_refusals_have_registry_entries():
    assert not refusal_inventory() - REGISTRY.keys()


def test_every_refusal_names_a_catalog_action_in_each_language():
    from personal_agent.messages import LANGUAGES, catalog
    from personal_agent.refusal_resolutions import problem

    for code, entry in REGISTRY.items():
        for lang in LANGUAGES:
            for field in ('title', 'action'):
                assert catalog()[f'{entry.message_key}.{field}'][lang]
            record = problem(code, lang=lang)
            assert record['type'].endswith(f':{code}')
            assert record['title'] and record['detail']
            assert record['resolution']['kind'] == entry.kind.value
            assert record['resolution']['action']


def test_each_registered_refusal_survives_in_work_evidence():
    from personal_agent.agent_runtime import trail_steps
    from personal_agent.refusal_resolutions import pending_problems

    for code in REGISTRY:
        rows = [('api_request', 'failed', {'code': code, 'effect': 'none', 'ran': False})]
        records = pending_problems(trail_steps(rows), lang='en')
        assert [record['type'] for record in records] == [f'urn:still:refusal:{code}']


def test_successful_reread_is_the_automatic_resolution_record():
    from personal_agent.agent_runtime import RECOVERED, step_recovery, trail_steps
    from personal_agent.refusal_resolutions import pending_problems

    read = {'host_action': 'api_request', 'declared_effect': 'read', 'arguments': {'path': '/state'}}
    rows = [('api_request', 'failed', {**read, 'code': 'transient_failure', 'effect': 'none'})]
    assert len(pending_problems(trail_steps(rows))) == 1
    rows.append(('api_request', 'succeeded', {**read, 'evidence': {'status': 200}}))
    steps = trail_steps(rows)
    assert step_recovery(steps) == {0: RECOVERED}
    assert pending_problems(steps) == []


def test_budget_refused_write_resolves_after_the_same_invocation_succeeds():
    from personal_agent.agent_runtime import RECOVERED, step_recovery, trail_steps
    from personal_agent.refusal_resolutions import pending_problems

    write = {'declared_effect': 'mutate', 'arguments': {'path': '/items/1'}}
    rows = [('api_request', 'failed', {**write, 'code': 'attempt_budget', 'effect': 'none', 'ran': False}),
            ('api_request', 'succeeded', {**write, 'arguments': {'path': '/items/2'}})]
    steps = trail_steps(rows)
    assert step_recovery(steps) == {}
    assert [record['type'] for record in pending_problems(steps)] == ['urn:still:refusal:attempt_budget']

    rows.append(('api_request', 'succeeded', write))
    steps = trail_steps(rows)
    assert step_recovery(steps) == {0: RECOVERED}
    assert pending_problems(steps) == []


def test_refused_write_keeps_the_truthful_reply_and_evidence(tmp_path, monkeypatch):
    import io
    import json
    import sys
    import time
    from contextlib import redirect_stdout

    from personal_agent import mcp_bridge
    from personal_agent.agent_runtime import ToolError, _error_observation
    from personal_agent.quickstart_service import AgentService
    from personal_agent.quickstart_store import QuickStore
    from personal_agent.refusal_resolutions import mark_refusal, pending_problems
    from personal_agent.work_execution import WorkRun

    store = QuickStore(tmp_path)
    service = AgentService(store)
    error = mark_refusal(ToolError('The cap holds.', 'payment_autonomy_changed', ran=False), 'loss_cap_day')

    def refuse_save(_tools, _name, _arguments):
        raise error

    for route in ('direct', 'bridge'):
        work_id = store.enqueue('Make the change.', route, owner_typed=True)
        job = service._claim_queued_work()
        assert job['id'] == work_id
        if route == 'direct':
            detail = _error_observation(error, True, 'save_note')
            assert detail['problem']['type'] == 'urn:still:refusal:loss_cap_day'
            with store.db() as db:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (work_id, 'save_note', 'failed', json.dumps(detail), time.time()))
        else:
            call = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                    'params': {'name': 'save_note', 'arguments': {'content': 'fixture'}}}
            output = io.StringIO()
            with monkeypatch.context() as patch, redirect_stdout(output):
                patch.setattr(mcp_bridge.AgentOSMcpTools, 'call', refuse_save)
                patch.setattr(sys, 'stdin', io.StringIO(json.dumps(call) + '\n'))
                mcp_bridge.serve(str(store.root), work_id)
            result = json.loads(output.getvalue())['result']
            assert result['isError']
            assert result['structuredContent']['code'] == 'payment_autonomy_changed'
            assert 'problem' not in result['structuredContent']
            with store.db() as db:
                event, = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='save_note' AND status='failed'",
                                    (work_id,))
            detail = json.loads(event['detail'])
            assert detail['code'] == 'loss_cap_day'
            assert detail['ran'] is False
            assert 'problem' not in detail

        run = WorkRun(job, time.time())
        run.response = 'I checked the account, but I couldn’t make the change because the daily cap was reached.'
        run.outcome = 'partial'
        assert service.work_executor._finish_work(run) is not False
        service.work_executor._after_work(run)
        stored = store.job(work_id)['response']
        assert stored == 'I checked the account, but I couldn’t make the change because the daily cap was reached.'
        assert [record['type'] for record in pending_problems(service.work_steps(work_id))] == [
            'urn:still:refusal:loss_cap_day']
        assert store.task_notifications(work_id) == []
        with store.db() as db:
            reply, = db.execute('SELECT content FROM messages WHERE job_id=? AND role=?', (work_id, 'assistant'))
        assert reply['content'] == stored


@pytest.mark.parametrize('channel', ['web', 'telegram:paired'])
def test_missing_lookup_input_is_delivered_as_its_own_notice(tmp_path, monkeypatch, channel):
    import json
    import time

    from personal_agent.quickstart_service import AgentService
    from personal_agent.quickstart_store import NOTICE_PROJECTION, QuickStore
    from personal_agent.refusal_resolutions import INPUT_NOTICE_KIND
    from personal_agent.work_execution import WorkRun

    store = QuickStore(tmp_path)
    service = AgentService(store)
    store.put('telegram', {'enabled': True, 'user_id': 42, 'generation': 'paired', 'owner_language': 'en'})
    sent = []

    def send(chat, text, *args, **kwargs):
        sent.append((chat, text))
        return {'message_id': 50}

    monkeypatch.setattr(service.telegram, 'send_message', send)
    chat_id = 42 if channel == 'telegram:paired' else None
    work_id = store.enqueue('Look that up.', 'missing-input', channel=channel, chat_id=chat_id, owner_typed=True)
    job = service._claim_queued_work()
    assert job['id'] == work_id
    with store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work_id, 'web_search', 'failed', json.dumps({'code': 'input_required'}), time.time()))
    run = WorkRun(job, time.time())
    run.outcome = 'failed'
    run.response = 'I couldn’t tell what the lookup was about.'
    assert service.work_executor._finish_work(run) is not False

    # A restart after the Work commit can recover the notice without duplicating the answer.
    assert service.work_executor.sweep_after_work() == 1
    assert service.work_executor.sweep_after_work(now=time.time() + 61) == 0
    question = 'What should I look up? Tell me the topic or place you want me to look up.'
    if chat_id:
        notice = store.notification_of(work_id, INPUT_NOTICE_KIND)
        assert notice['state'] == 'queued'
        assert service.telegram_surface.deliver_notification()
        assert sent == [(chat_id, question)]
        assert store.notification(notice['id'])['state'] == 'sent'
    else:
        assert not sent
    with store.db() as db:
        row, = db.execute('SELECT content,channel FROM messages WHERE job_id=? AND delivery_projection=?',
                          (work_id, NOTICE_PROJECTION))
    assert dict(row) == {'content': question, 'channel': channel}
    assert store.job(work_id)['response'] == run.response
    assert store.last_reply(work_id)['content'] == run.response
