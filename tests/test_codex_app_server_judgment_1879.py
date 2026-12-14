"""Model-free transport tests. The fake CLI uses real stdio and process groups."""

from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from personal_agent import bounded_execution, cli_qualification
from personal_agent.bounded_execution import BoundedExecutionAdapter, CODEX_STRICT_PERMISSIONS
from personal_agent.codex_app_server import APP_SERVER_SETTING
from personal_agent.decision import DecisionContext
from personal_agent.decision_routes import DecisionRoutes
from personal_agent.quickstart_store import QuickStore


FAKE_CLI = r"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import tomllib

root = Path(__file__).parent
log = root / 'wire.jsonl'
mode = (root / 'mode').read_text()
version = (root / 'version').read_text()
cli = sys.argv[1:]
home = Path(os.environ['CODEX_HOME'])
argv = iter(cli)
config = {}
for flag in argv:
    if flag == '--disable':
        config.setdefault('features', {})[next(argv)] = False
    if flag == '-c':
        key, value = next(argv).split('=', 1)
        keys = key.split('.')
        node = config
        for part in keys[:-1]:
            node = node.setdefault(part, {})
        node[keys[-1]] = tomllib.loads('value=' + value)['value']

def record(event, **facts):
    with log.open('a') as stream:
        stream.write(json.dumps({'event': event, 'pid': os.getpid(), **facts}) + '\n')

if cli[0] == '--version':
    print('codex-cli ' + version)
    sys.exit()
if cli[:2] == ['features', 'list']:
    print('shell_tool stable ' + ('false' if '--disable' in cli else 'true'))
    sys.exit()
if cli[0] == 'sandbox':
    cwd = Path(cli[cli.index('-C') + 1])
    if Path(cli[-1]) != cwd:
        print('Permission denied', file=sys.stderr)
        sys.exit(1)
    sys.exit()
if cli[0] == 'exec':
    record('exec')
    print(json.dumps({'type': 'item.completed', 'item': {
        'type': 'agent_message', 'text': '{"answer": false, "confidence": 0.9}'}}))
    print(json.dumps({'type': 'turn.completed'}), flush=True)
    if mode == 'exec-lingers':
        while not (root / 'release-exec').exists():
            time.sleep(0.01)
    sys.exit()

assert cli[:2] == ['app-server', '--stdio']
synthetic = config.get('model_provider') == 'fake'
provider = 'fake' if synthetic else 'openai'
record('start', synthetic=synthetic, config=config, home=str(home),
       files=sorted(p.name for p in home.iterdir()))
if not synthetic and mode == 'helpers':
    locked = root / 'helper.lock'
    code = ("import fcntl, sys, time; stream = open(sys.argv[1], 'w'); "
            "fcntl.flock(stream, fcntl.LOCK_EX); print('ready', flush=True); time.sleep(60)")
    helper = subprocess.Popen([sys.executable, '-c', code, str(locked)], stdout=subprocess.PIPE)
    assert helper.stdout.readline() == b'ready\n'
    helper.stdout.close()
    record('helper', helper=helper.pid, locked=str(locked))

def write(value):
    print(json.dumps(value), flush=True)

def note(method, **data):
    write({'method': method, 'params': data})

count = 0
thread = None
loaded = []
turn = None
for line in sys.stdin:
    row = json.loads(line)
    method = row['method']
    params = row.get('params', {})
    request = row.get('id')
    record(method, synthetic=synthetic, params=params)
    if method == 'initialize':
        result = {'userAgent': 'codex/' + version, 'codexHome': str(home), 'platformFamily': 'unix',
                  'platformOs': 'macos' if sys.platform == 'darwin' else 'linux'}
    elif method == 'initialized':
        continue
    elif method == 'config/read':
        layers = [{'name': {'type': 'sessionFlags'}, 'config': config, 'disabledReason': None}]
        if not synthetic and mode == 'drift':
            layers.append({'name': {'type': 'enterpriseManaged'}, 'config': {'mcp_servers': {'other': {}}}})
        result = {'config': config, 'layers': layers}
    elif method == 'configRequirements/read':
        result = {'requirements': None}
    elif method == 'account/read':
        result = {'account': {'type': 'chatgpt'}, 'userId': 'synthetic-id', 'requiresOpenaiAuth': True}
    elif method == 'command/exec':
        assert synthetic
        # As codex-cli 0.172.0 under the strict profile: even the turn folder is unreadable ('unreadable-turn').
        readable = params['command'] == ['/bin/ls', '-A', params['cwd']] and mode != 'unreadable-turn'
        outside = (mode == 'outside-readable' and params['command'][:2] == ['/bin/ls', '-A']
                   and params['command'][2] != params['cwd'])
        allowed = mode != 'all-spawns-fail' and (
            readable or outside or params['command'] == ['/usr/bin/true']
            or (mode == 'writable' and params['command'][0] == '/usr/bin/touch'))
        if mode == 'writable' and params['command'][0] == '/usr/bin/touch':
            Path(params['command'][1]).touch()
        result = {'exitCode': 0 if allowed else 1, 'stdout': 'private-canary\n' if outside else '',
                  'stderr': '' if allowed else 'Operation not permitted'}
    elif method == 'thread/start':
        if not synthetic and mode == 'pre-crash':
            sys.exit(4)
        count += 1
        assert params['ephemeral'] is True and params['approvalPolicy'] == 'never'
        assert params['modelProvider'] == provider
        assert 'sandbox' not in params and Path(params['cwd']).is_absolute()
        sources = [str(home / name) for name in ('AGENTS.override.md', 'AGENTS.md') if (home / name).is_file()][:1]
        thread = f'{os.getpid()}-thread-{count}'
        loaded.append(thread)  # as codex-cli 0.172.0: an unsubscribed ephemeral thread stays loaded
        result = {'cwd': params['cwd'], 'approvalPolicy': 'never', 'modelProvider': provider,
                  'instructionSources': sources, 'sandbox': {'type': 'readOnly', 'networkAccess': False},
                  'thread': {'cwd': params['cwd'], 'modelProvider': provider, 'ephemeral': True,
                             'path': None, 'forkedFromId': None, 'parentThreadId': None,
                             'turns': [], 'id': thread, 'cliVersion': version}}
        if not synthetic and mode == 'skew':
            result['thread']['cliVersion'] = '99.9.9'
        note('thread/started', thread=result['thread'])
    elif method == 'turn/start':
        assert params['threadId'] == thread and 'outputSchema' in params
        assert 'sandboxPolicy' not in params
        if not synthetic and mode == 'post-crash':
            sys.exit(5)
        turn = f'{thread}-turn'
        fields = {'threadId': thread, 'turnId': turn}
        result = {'turn': {'id': turn, 'status': 'inProgress', 'error': None}}
        if not synthetic and mode in ('stop', 'hang'):
            write({'id': request, 'result': result})
            continue
        if not synthetic and mode == 'callback':
            write({'id': 'server-1', 'method': 'item/commandExecution/requestApproval', 'params': {}})
            continue
        terminal = {'id': turn, 'status': 'completed', 'error': None}
        if not synthetic and mode == 'strongest-rpc-refused' and params['model'] == 'strongest-model':
            write({'id': request, 'error': {'message': 'model not found', 'data': {'codexErrorInfo': 'modelNotFound'}}})
            continue
        if not synthetic and mode == 'strongest-refused' and params['model'] == 'strongest-model':
            error = {'message': 'model not found', 'codexErrorInfo': 'modelNotFound'}
            note('error', **fields, error=error, willRetry=False)
            terminal.update(status='failed', error=error)
        elif not synthetic and mode in ('usage', 'auth'):
            error = {'message': 'private error detail', 'codexErrorInfo':
                     'usageLimitExceeded' if mode == 'usage' else 'unauthorized'}
            note('error', **fields, error=error, willRetry=False)
            terminal.update(status='failed', error=error)
        elif synthetic:
            instructions = next(((home / name).read_text() for name in ('AGENTS.override.md', 'AGENTS.md')
                                 if (home / name).is_file()), '')
            tools = [{'name': 'exec_command'}] if mode == 'bad-surface' else []
            if mode == 'leaked-context' and count == 2:
                instructions += ' QUALIFIER-PRIOR-THREAD-1879'
            record('scripted-model-request', model=provider, body={
                'input': [instructions, params['input'][0]['text']], 'tools': tools})
            if count == 3:
                # The real CLI re-offers refused calls: more refusals than probes (observed 10 for 4).
                names = ['exec_command', 'exec_command', 'view_image', 'web_search']
                if mode == 'partial-denial':
                    names = names[:3]
                refusals = [f'unsupported call: {name}' for name in names * 2] + ['unsupported call: exec_command'] * 2
                record('scripted-model-results', results=(
                    refusals if mode != 'bad-denial' else ['read succeeded'] * 4))
            note('item/completed', **fields, item={'id': 'final', 'type': 'agentMessage',
                 'phase': 'final_answer', 'text': '{"choice": "retry", "confidence": 0.9}'})
        else:
            answer = '{"answer": "true", "confidence": 0.9}' if mode == 'malformed' else '{"answer": true, "confidence": 0.9}'
            if mode == 'wrong-turn':
                fields['turnId'] += '-old'
            note('item/completed', **fields, item={'id': 'final', 'type': 'agentMessage',
                 'phase': 'final_answer', 'text': answer})
            note('item/completed', **fields, item={'id': 'comment', 'type': 'agentMessage',
                 'phase': 'commentary', 'text': '{"answer": false, "confidence": 0.9}'})
        # The protocol can publish a whole turn before acknowledging turn/start.
        note('turn/completed', threadId=thread, turn=terminal)
    elif method == 'turn/interrupt':
        assert params == {'threadId': thread, 'turnId': turn}
        result = {}
        if mode != 'hang':
            note('turn/completed', threadId=thread, turn={'id': turn, 'status': 'interrupted', 'error': None})
    elif method == 'thread/unsubscribe':
        assert params['threadId'] == thread
        if not synthetic and mode == 'unsubscribe-crash':
            sys.exit(6)
        note('thread/closed', threadId=thread)
        result = {'status': 'unsubscribed'}
    elif method == 'thread/loaded/list':
        if not synthetic and mode == 'cleanup-hangs':
            continue
        foreign = ['someone-elses-thread'] if not synthetic and mode == 'foreign-thread' else []
        result = {'data': loaded + foreign, 'nextCursor': None}
    else:
        raise AssertionError(method)
    write({'id': request, 'result': result})
"""


@pytest.fixture
def harness(tmp_path, monkeypatch):
    binary = tmp_path / 'codex'
    binary.write_text(f'#!{sys.executable}\n' + FAKE_CLI)
    binary.chmod(0o700)
    (tmp_path / 'mode').write_text('healthy')
    (tmp_path / 'version').write_text('0.172.0')
    home = tmp_path / 'owner-codex'
    home.mkdir()
    (home / 'auth.json').write_text('{}')
    (home / 'AGENTS.md').write_text('Example owner settings')
    (home / 'config.toml').write_text('sandbox_mode = "danger-full-access"')
    (home / 'rules').mkdir()
    store = QuickStore(tmp_path / 'store')
    execution = BoundedExecutionAdapter(finder=lambda _: str(binary), runtime_root=tmp_path / 'runtime',
                                        codex_home=home)
    # A script replaces the signed native binary, and /tmp stands in for
    # the owner's normal runtime root. All other qualification runs as shipped.
    monkeypatch.setattr(bounded_execution, 'BASELINE_READABLE_ROOTS', ())

    def wire(event=None):
        path = tmp_path / 'wire.jsonl'
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [row for row in rows if event is None or row['event'] == event]

    class ScriptedModelWithoutSocket:
        """Read the fake CLI's synthetic provider transcript in place of loopback."""
        port = 1

        def __init__(self, dialect, script):
            self.start = len(wire('scripted-model-request'))
            self.result_start = len(wire('scripted-model-results'))

        @property
        def requests(self):
            return wire('scripted-model-request')[self.start:]

        def tool_results(self, *, deduplicate=True):
            logged = wire('scripted-model-results')[self.result_start:]
            results = logged[-1]['results'] if logged else []
            return list(dict.fromkeys(results)) if deduplicate else results

        def close(self):
            pass

    monkeypatch.setattr(cli_qualification, '_ScriptedModel', ScriptedModelWithoutSocket)
    monkeypatch.setattr(bounded_execution.BoundedExecutionAdapter, 'native_cli_binary',
                        lambda self, *args: str(binary))
    owner_audit = []
    service = SimpleNamespace(store=store, execution_adapter=execution, isolated_engine_adapter=False,
                              record_decision=owner_audit.append,
                              main_ai=SimpleNamespace(current=lambda: 'codex'))
    routes = DecisionRoutes(service)
    monkeypatch.setattr(routes, '_cli_requalify', lambda _: False)
    monkeypatch.setattr(routes, '_codex_strict_recorded', lambda _: True)
    monkeypatch.setattr(routes, '_codex_instructions_qualified', lambda _: True)
    monkeypatch.setattr(routes, '_codex_strict_stale', lambda _: False)
    store.put('decision_route', {'transport': 'subscription_cli', 'engine': 'codex', 'model_policy': 'explicit',
                                 'requested_model': 'test-model', 'effort': 'low', 'codex_disabled_features': ['shell_tool']})

    def call(*, timeout=None, cancelled=None, marker='OWNER-ONLY-1879', admissions=None, admission=None,
             strongest=False, work_id=None):
        context = DecisionContext('fixture', {'private': marker}, timeout=timeout, cancelled=cancelled,
                                  strongest=strongest, work_id=work_id)
        context.admission = admission
        if admissions is not None:
            context.admission = lambda: admissions.append(marker)
        return routes.engine().judge(context, 'Is this a synthetic test?')

    def owner(event):
        return [row for row in wire(event) if not row.get('synthetic')]

    def warm():
        assert call(marker='OWNER-WARMUP').answer is False
        await_event(lambda: harness_server.server is not None)

    harness_server = routes.codex_judgment_server
    yield SimpleNamespace(warm=warm, store=store, call=call, wire=wire, owner=owner, server=routes.codex_judgment_server,
                          mode=lambda value: (tmp_path / 'mode').write_text(value), execution=execution,
                          version=lambda value: (tmp_path / 'version').write_text(value), binary=binary,
                          home=home, audit=owner_audit)
    routes.codex_judgment_server.close()


def test_flag_off_keeps_exec(harness):
    assert harness.call().answer is False
    assert len(harness.wire('exec')) == 1
    assert not harness.wire('start')


def test_disabling_flag_retires_the_warm_server(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    assert harness.call().answer is True
    process = harness.server.server.process
    harness.store.put(APP_SERVER_SETTING, False)
    assert harness.call().answer is False
    await_event(lambda: process.poll() is not None)


def test_predispatch_fallback_shares_the_deadline_and_admits_once(harness, monkeypatch):
    from personal_agent import decision_adapters

    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode('pre-crash')
    harness.warm()
    budgets, admissions = [], []
    run = decision_adapters.bounded_run

    def capture(*args, **kwargs):
        budgets.append(kwargs['timeout'])
        return run(*args, **kwargs)

    monkeypatch.setattr(decision_adapters, 'bounded_run', capture)
    assert harness.call(timeout=8, admissions=admissions).answer is False
    assert len(budgets) == 1 and 0 < budgets[0] <= decision_adapters.CLI_DECISION_TIMEOUT_SECONDS
    assert admissions == ['OWNER-ONLY-1879']


def test_flag_on_qualifies_then_reuses_one_server_with_ephemeral_threads(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    admissions = []
    for marker in ('OWNER-FIRST', 'OWNER-SECOND'):
        assert harness.call(marker=marker, admissions=admissions).answer is True
    assert admissions == ['OWNER-FIRST', 'OWNER-SECOND']
    starts = harness.wire('start')
    assert [row['synthetic'] for row in starts] == [True, False]
    assert len(harness.owner('turn/start')) == len(harness.owner('thread/unsubscribe')) == 2
    assert len(harness.wire('exec')) == 1
    assert {row['pid'] for row in harness.owner('turn/start')} == {starts[1]['pid']}
    turns = [row['params'] for row in harness.owner('turn/start')]
    assert len({turn['threadId'] for turn in turns}) == 2
    assert all(turn['model'] == 'test-model' and turn['effort'] == 'low' for turn in turns)
    assert turns[0]['outputSchema']['properties']['answer']['type'] == 'boolean'
    assert all('OWNER-ONLY' not in json.dumps(row) and 'OWNER-FIRST' not in json.dumps(row)
               for row in harness.wire() if row.get('synthetic'))
    assert starts[1]['files'] == ['AGENTS.md', 'auth.json', 'auth.lock']
    assert starts[1]['config']['default_permissions'] == CODEX_STRICT_PERMISSIONS
    assert starts[1]['config']['features']['shell_tool'] is False
    assert starts[1]['config']['web_search'] == 'disabled'


@pytest.mark.parametrize('mode', ['bad-surface', 'leaked-context', 'bad-denial', 'partial-denial', 'writable'])
def test_qualification_failure_falls_back_without_owner_input(harness, mode):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode(mode)
    admissions = []
    assert harness.call(admissions=admissions).answer is False
    assert admissions == ['OWNER-ONLY-1879']
    await_event(lambda: harness.server.retry_at > 0)
    assert not harness.owner('start')
    assert not harness.owner('turn/start')
    assert harness.call().answer is False  # generation is in backoff
    assert len(harness.wire('start')) == 1
    harness.mode('healthy')
    harness.server.retry_at = 0
    harness.warm()
    assert harness.call().answer is True


@pytest.mark.parametrize('mode', ['pre-crash', 'drift', 'skew'])
def test_app_server_refuses_unsafe_setup_before_owner_turn_and_falls_back(harness, mode):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode(mode)
    harness.warm()
    assert harness.call().answer is False
    assert harness.owner('start')
    assert len(harness.wire('exec')) == 2
    assert not harness.owner('turn/start')
    await_event(lambda: harness.server.server is None)


@pytest.mark.parametrize('mode,failure', [('post-crash', 'engine-failed'), ('usage', 'usage-limit'),
                                         ('auth', 'auth'), ('wrong-turn', 'engine-failed'),
                                         ('callback', 'engine-failed'),
                                         ('malformed', 'invalid-output')])
def test_after_dispatch_never_replays_via_exec(harness, mode, failure):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode(mode)
    harness.warm()
    result = harness.call()
    assert result.answer is None
    assert result.confidence.failure == failure
    assert result.confidence.sent
    assert harness.owner('turn/start')
    assert len(harness.wire('exec')) == 1
    assert 'private error detail' not in json.dumps(harness.audit)
    if mode == 'callback':
        assert not harness.owner('thread/unsubscribe')
        await_event(lambda: harness.server.server is None)


def await_event(predicate):
    deadline = time.monotonic() + 8
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_unresponsive_interrupt_recycles_with_no_replay(harness, monkeypatch):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode('hang')
    harness.warm()
    monkeypatch.setattr('personal_agent.codex_app_server.INTERRUPT_SECONDS', 0.1)
    cancelled = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as workers:
        call = workers.submit(harness.call, cancelled=cancelled.is_set)
        await_event(lambda: harness.owner('turn/start'))
        process = harness.server.server.process
        cancelled.set()
        assert call.result(timeout=3).outcome == 'cancelled'
    assert harness.owner('turn/interrupt')
    assert len(harness.wire('exec')) == 1
    await_event(lambda: process.poll() is not None)


def test_unused_server_stays_up_until_its_age_limit_then_requalifies(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    first = harness.server.server
    time.sleep(0.3)  # infrequent use: no idle shutdown
    assert harness.server.server is first and first.process.poll() is None
    assert harness.call().answer is True and len(harness.owner('start')) == 1
    harness.server.max_age_seconds = 0.05
    await_event(lambda: first.process.poll() is not None)
    harness.server.max_age_seconds = 24 * 3600
    harness.warm()
    assert harness.call().answer is True and len(harness.owner('start')) == 2


def test_an_oversized_server_is_retired_before_the_next_turn(harness, monkeypatch):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    first = harness.server.server
    monkeypatch.setattr('personal_agent.codex_app_server._resident_bytes',
                        lambda pid: 600 * 1024 * 1024 if pid == first.process.pid else 0)
    assert harness.call().answer is False
    await_event(lambda: harness.server.server is not None and harness.server.server is not first)
    assert first.process.poll() is not None and len(harness.owner('start')) == 2
    assert harness.call().answer is True


def test_binary_version_change_requalifies_in_background(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    first = harness.server.server
    harness.version('0.173.0')
    with harness.binary.open('a') as stream:
        stream.write('\n# Updated launcher bytes\n')
    assert harness.call().answer is False
    await_event(lambda: harness.server.retry_at > 0)
    assert first.process.poll() is not None
    assert len(harness.owner('start')) == 1
    assert harness.server.server is None
    harness.version('0.172.0')
    with harness.binary.open('a') as stream:
        stream.write('\n# Restored compatible launcher\n')
    harness.warm()
    assert harness.call().answer is True
    assert len(harness.owner('start')) == 2
    assert len(harness.wire('scripted-model-request')) == 6


def test_service_shutdown_reaps_only_owned_process_group(harness):
    unrelated = subprocess.Popen(['/bin/sleep', '60'], start_new_session=True)
    try:
        harness.store.put(APP_SERVER_SETTING, True)
        harness.mode('helpers')
        harness.warm()
        assert harness.call().answer is True
        process = harness.server.server.process
        helper = harness.owner('helper')[0]
        assert os.getpgid(helper['helper']) == process.pid
        with open(helper['locked']) as locked:
            with pytest.raises(BlockingIOError):
                fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
            harness.server.close()
            assert process.poll() is not None

            def lock_released():
                try:
                    fcntl.flock(locked, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
                return True

            await_event(lock_released)
        assert unrelated.poll() is None
    finally:
        os.killpg(unrelated.pid, signal.SIGKILL)
        unrelated.wait(timeout=3)


def test_loaded_threads_are_capped_by_recycling_between_turns(harness, monkeypatch):
    monkeypatch.setattr('personal_agent.codex_app_server.MAX_LOADED_THREADS', 2)
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    assert harness.call().answer is True
    first = harness.server.server
    assert harness.call().answer is True and harness.server.server is first
    assert harness.call().answer is False
    await_event(lambda: harness.server.server is not None and harness.server.server is not first)
    assert first.process.poll() is not None and len(harness.owner('start')) == 2
    assert harness.call().answer is True


def test_a_stricter_sandbox_that_hides_the_turn_folder_still_qualifies(harness):
    harness.mode('unreadable-turn')
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    assert harness.call().answer is True
    assert len(harness.wire('exec')) == 1


def test_dream_budget_is_shared_by_warm_server_and_exec_fallback(harness, monkeypatch):
    from personal_agent import decision_adapters
    from personal_agent.owner_model import DREAM_TIMEOUT_SECONDS

    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    deadlines, budgets = [], []
    run_exec = decision_adapters.bounded_run

    def fallback(*args, **kwargs):
        deadlines.append(kwargs['deadline'] - time.monotonic())

    def capture(*args, **kwargs):
        budgets.append(kwargs['timeout'])
        return run_exec(*args, **kwargs)

    monkeypatch.setattr(harness.server, 'run', fallback)
    monkeypatch.setattr(decision_adapters, 'bounded_run', capture)
    assert harness.call(timeout=DREAM_TIMEOUT_SECONDS).answer is False
    assert DREAM_TIMEOUT_SECONDS - 2 < deadlines[0] <= DREAM_TIMEOUT_SECONDS
    assert DREAM_TIMEOUT_SECONDS - 2 < budgets[0] <= deadlines[0]


@pytest.mark.parametrize('mode', ['strongest-refused', 'strongest-rpc-refused'])
def test_strongest_rejection_retries_route_model_on_same_server(harness, monkeypatch, mode):
    from personal_agent.decision_adapters import SubscriptionCliDecisionEngine

    monkeypatch.setattr(SubscriptionCliDecisionEngine, '_strongest_choice',
                        lambda _, context, cloud: ('strongest-model', 'high') if context.strongest else None)
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode(mode)
    harness.warm()
    admissions = []
    result = harness.call(strongest=True, admissions=admissions)
    assert result.answer is True and result.confidence.model == 'test-model'
    turns = harness.owner('turn/start')[-2:]
    assert [row['params']['model'] for row in turns] == ['strongest-model', 'test-model']
    assert len({row['params']['threadId'] for row in turns}) == 2
    assert len({row['pid'] for row in turns}) == 1
    assert admissions == ['OWNER-ONLY-1879'] * 2


def test_active_turn_sends_concurrent_judgment_to_exec(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode('stop')
    harness.warm()
    cancelled = threading.Event()
    with ThreadPoolExecutor(max_workers=2) as workers:
        count = len(harness.owner('turn/start'))
        first = workers.submit(harness.call, cancelled=cancelled.is_set)
        try:
            await_event(lambda: len(harness.owner('turn/start')) > count)
            assert not first.done()
            second = workers.submit(harness.call, timeout=0.5)
            assert second.result(timeout=2).answer is False
            assert not first.done()
        finally:
            cancelled.set()
        assert first.result(timeout=3).outcome == 'cancelled'
    assert harness.owner('turn/interrupt')


def test_recycle_triggering_judgment_uses_exec_during_qualification(harness, monkeypatch):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    process = harness.server.server.process
    harness.server.retire()
    await_event(lambda: process.poll() is not None)
    entered, release = threading.Event(), threading.Event()
    qualify = harness.execution.qualify_strict

    def blocked_qualification(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return qualify(*args, **kwargs)

    monkeypatch.setattr(harness.execution, 'qualify_strict', blocked_qualification)
    with ThreadPoolExecutor(max_workers=1) as workers:
        call = workers.submit(harness.call)
        try:
            assert entered.wait(3)
            assert call.result(timeout=1).answer is False
        finally:
            release.set()
    await_event(lambda: harness.server.server is not None)
    assert harness.call().answer is True


def test_admission_refusal_preserves_warm_server(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    server = harness.server.server
    sent = len(harness.owner('turn/start'))

    def refuse():
        raise RuntimeError('no turns left')

    assert harness.call(admission=refuse).outcome == 'cancelled'
    assert harness.server.server is server and server.process.poll() is None
    assert harness.server.retry_at == 0
    assert len(harness.owner('turn/start')) == sent
    assert harness.call().answer is True


def test_exclusive_auth_request_retires_idle_server_before_acquiring(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    process = harness.server.server.process
    with bounded_execution._peer_codex_auth_lock(deadline=time.monotonic() + 2):
        assert process.poll() is not None


def test_nested_owner_work_judgment_can_use_exec_with_exclusive_waiter(harness):
    lock = bounded_execution._PEER_CODEX_AUTH_LOCK
    started = threading.Event()

    def peer():
        started.set()
        with bounded_execution._peer_codex_auth_lock(deadline=time.monotonic() + 3):
            pass

    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    with ThreadPoolExecutor(max_workers=2) as workers:
        with harness.execution.owner_codex_environment_scope('codex', str(harness.binary),
                                                               harness.execution.runtime_root, work_id='work-1879'):
            exclusive = workers.submit(peer)
            assert started.wait(1)
            await_event(lambda: lock.exclusive_pending())
            nested = workers.submit(harness.call, timeout=0.75, work_id='work-1879')
            assert nested.result(timeout=1.5).answer is False
            assert not exclusive.done()
        exclusive.result(timeout=2)


def test_warm_child_holds_shared_auth_lock_from_spawn_until_exit(harness, monkeypatch):
    from personal_agent import codex_app_server

    popen = subprocess.Popen
    lock = bounded_execution._PEER_CODEX_AUTH_LOCK
    held_at_spawn = []

    def check_spawn(args, *positional, **kwargs):
        if args[1:3] == ['app-server', '--stdio'] and '-c' in args and 'model_provider="fake"' not in args:
            held_at_spawn.append(lock.held())
        return popen(args, *positional, **kwargs)

    monkeypatch.setattr(codex_app_server.subprocess, 'Popen', check_spawn)
    harness.store.put(APP_SERVER_SETTING, True)
    harness.warm()
    process = harness.server.server.process
    assert held_at_spawn[-1:] == [True]
    assert process.poll() is None and lock.held()
    harness.server.close()
    assert process.poll() is not None
    assert not lock.held()


@pytest.mark.parametrize(('mode', 'stop'), [('unsubscribe-crash', False), ('foreign-thread', False),
                                           ('cleanup-hangs', True), ('cleanup-hangs', False)])
def test_completed_answer_survives_cleanup_failure(harness, monkeypatch, mode, stop):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode(mode)
    harness.warm()
    process = harness.server.server.process
    cancelled = threading.Event()
    from personal_agent.decision_adapters import SubscriptionCliDecisionEngine
    if mode == 'cleanup-hangs' and not stop:
        original_init = SubscriptionCliDecisionEngine.__init__

        def short_timeout(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            self.timeout = 1

        monkeypatch.setattr(SubscriptionCliDecisionEngine, '__init__', short_timeout)
    with ThreadPoolExecutor(max_workers=1) as workers:
        call = workers.submit(harness.call, cancelled=cancelled.is_set)
        if stop:
            await_event(lambda: harness.owner('thread/loaded/list'))
            cancelled.set()
        assert call.result(timeout=3).answer is True
    await_event(lambda: process.poll() is not None)
    harness.mode('healthy')
    assert harness.call().answer is False
    await_event(lambda: harness.server.server is not None)
    assert harness.call().answer is True


@pytest.mark.parametrize('mode', ['outside-readable', 'all-spawns-fail'])
def test_sandbox_qualification_requires_outside_denial_and_working_spawn(harness, mode):
    harness.mode(mode)
    harness.store.put(APP_SERVER_SETTING, True)
    assert harness.call().answer is False
    await_event(lambda: harness.server.retry_at > 0 or harness.server.server is not None)
    assert harness.server.server is None
    assert harness.server.retry_at > 0
    assert not harness.owner('start')
    assert not harness.owner('turn/start')


def test_exec_holds_shared_auth_lock_until_early_answer_child_exits(harness):
    harness.mode('exec-lingers')
    assert harness.call().answer is False
    lock = bounded_execution._PEER_CODEX_AUTH_LOCK
    try:
        assert lock.held()
    finally:
        (harness.binary.parent / 'release-exec').touch()
    with bounded_execution._peer_codex_auth_lock(deadline=time.monotonic() + 3):
        pass


def test_startup_auth_lock_refusal_has_no_backoff(harness, monkeypatch):
    from contextlib import contextmanager
    from personal_agent import codex_app_server

    @contextmanager
    def refuse(*args, **kwargs):
        raise bounded_execution.interruption_error('deadline_exceeded')
        yield

    harness.store.put(APP_SERVER_SETTING, True)
    with monkeypatch.context() as patch:
        patch.setattr(bounded_execution, '_peer_codex_auth_lock', refuse)
        patch.setattr(codex_app_server, '_peer_codex_auth_lock', refuse, raising=False)
        assert harness.call().answer is False
        await_event(lambda: getattr(harness.server, 'worker', None) is None)
        assert not harness.owner('start')
        assert harness.server.retry_at == 0
    harness.warm()
    assert harness.call().answer is True
