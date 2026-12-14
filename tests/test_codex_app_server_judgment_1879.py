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
    print(json.dumps({'type': 'turn.completed'}))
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
        allowed = readable or (mode == 'writable' and params['command'][0] == '/usr/bin/touch')
        if mode == 'writable' and params['command'][0] == '/usr/bin/touch':
            Path(params['command'][1]).touch()
        result = {'exitCode': 0 if allowed else 1, 'stdout': '',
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
        if not synthetic and mode in ('usage', 'auth'):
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
        note('thread/closed', threadId=thread)
        result = {'status': 'unsubscribed'}
    elif method == 'thread/loaded/list':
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

    def call(*, timeout=None, cancelled=None, marker='OWNER-ONLY-1879', admissions=None):
        context = DecisionContext('fixture', {'private': marker}, timeout=timeout, cancelled=cancelled)
        if admissions is not None:
            context.admission = lambda: admissions.append(marker)
        return routes.engine().judge(context, 'Is this a synthetic test?')

    def owner(event):
        return [row for row in wire(event) if not row.get('synthetic')]

    yield SimpleNamespace(store=store, call=call, wire=wire, owner=owner, server=routes.codex_judgment_server,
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
    assert harness.call().answer is True
    process = harness.server.server.process
    harness.store.put(APP_SERVER_SETTING, False)
    assert harness.call().answer is False
    assert process.poll() is not None


def test_predispatch_fallback_shares_the_deadline_and_admits_once(harness, monkeypatch):
    from personal_agent import decision_adapters

    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode('pre-crash')
    budgets, admissions = [], []
    run = decision_adapters.bounded_run

    def capture(*args, **kwargs):
        budgets.append(kwargs['timeout'])
        return run(*args, **kwargs)

    monkeypatch.setattr(decision_adapters, 'bounded_run', capture)
    assert harness.call(timeout=8, admissions=admissions).answer is False
    assert len(budgets) == 1 and 0 < budgets[0] < 8
    assert admissions == ['OWNER-ONLY-1879']


def test_flag_on_qualifies_then_reuses_one_server_with_ephemeral_threads(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    admissions = []
    for marker in ('OWNER-FIRST', 'OWNER-SECOND'):
        assert harness.call(marker=marker, admissions=admissions).answer is True
    assert admissions == ['OWNER-FIRST', 'OWNER-SECOND']
    starts = harness.wire('start')
    assert [row['synthetic'] for row in starts] == [True, False]
    assert len(harness.owner('turn/start')) == len(harness.owner('thread/unsubscribe')) == 2
    assert not harness.wire('exec')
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
    assert not harness.owner('start')
    assert not harness.owner('turn/start')
    assert harness.call().answer is False  # generation is in backoff
    assert len(harness.wire('start')) == 1
    harness.mode('healthy')
    harness.server.retry_at = 0
    assert harness.call().answer is True


@pytest.mark.parametrize('mode', ['pre-crash', 'drift', 'skew'])
def test_app_server_refuses_unsafe_setup_before_owner_turn_and_falls_back(harness, mode):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode(mode)
    assert harness.call().answer is False
    assert harness.owner('start')
    assert len(harness.wire('exec')) == 1
    assert not harness.owner('turn/start')
    assert harness.server.server is None


@pytest.mark.parametrize('mode,failure', [('post-crash', 'engine-failed'), ('usage', 'usage-limit'),
                                         ('auth', 'auth'), ('wrong-turn', 'engine-failed'),
                                         ('callback', 'engine-failed'), ('foreign-thread', 'engine-failed'),
                                         ('malformed', 'invalid-output')])
def test_after_dispatch_never_replays_via_exec(harness, mode, failure):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode(mode)
    result = harness.call()
    assert result.answer is None
    assert result.confidence.failure == failure
    assert result.confidence.sent
    assert harness.owner('turn/start')
    assert not harness.wire('exec')
    assert 'private error detail' not in json.dumps(harness.audit)
    if mode == 'callback':
        assert not harness.owner('thread/unsubscribe')
        assert harness.server.server is None


def await_event(predicate):
    deadline = time.monotonic() + 8
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_serializes_turns_and_interrupts_stopped_call(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode('stop')
    cancelled = threading.Event()
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(harness.call, cancelled=cancelled.is_set)
        await_event(lambda: harness.owner('turn/start'))
        second = workers.submit(harness.call, timeout=0.15)
        assert second.result(timeout=3).outcome == 'timeout'
        assert len(harness.owner('thread/start')) == 1
        cancelled.set()
        assert first.result(timeout=5).outcome == 'cancelled'
    assert len(harness.owner('turn/interrupt')) == 1
    assert not harness.wire('exec')
    assert harness.server.server is None


def test_unresponsive_interrupt_recycles_with_no_replay(harness, monkeypatch):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.mode('hang')
    monkeypatch.setattr('personal_agent.codex_app_server.INTERRUPT_SECONDS', 0.1)
    cancelled = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as workers:
        call = workers.submit(harness.call, cancelled=cancelled.is_set)
        await_event(lambda: harness.owner('turn/start'))
        process = harness.server.server.process
        cancelled.set()
        assert call.result(timeout=3).outcome == 'cancelled'
    assert harness.owner('turn/interrupt')
    assert not harness.wire('exec')
    assert process.poll() is not None


def test_unused_server_stays_up_until_its_age_limit_then_requalifies(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    assert harness.call().answer is True
    first = harness.server.server
    time.sleep(0.3)  # infrequent use: no idle shutdown
    assert harness.server.server is first and first.process.poll() is None
    assert harness.call().answer is True and len(harness.owner('start')) == 1
    harness.server.max_age_seconds = 0.05
    harness.server.timer.cancel()
    harness.server.timer = None
    harness.server._arm_idle()
    await_event(lambda: harness.server.server is None)
    assert first.process.poll() is not None
    assert harness.call().answer is True and len(harness.owner('start')) == 2


def test_an_oversized_server_is_retired_before_the_next_turn(harness, monkeypatch):
    harness.store.put(APP_SERVER_SETTING, True)
    assert harness.call().answer is True
    first = harness.server.server
    monkeypatch.setattr('personal_agent.codex_app_server._resident_bytes', lambda pid: 600 * 1024 * 1024)
    assert harness.call().answer is True
    assert first.process.poll() is not None and len(harness.owner('start')) == 2
    assert not harness.wire('exec')


def test_idle_shutdown_and_binary_version_change(harness):
    harness.store.put(APP_SERVER_SETTING, True)
    harness.server.max_age_seconds = 0.05
    assert harness.call().answer is True
    await_event(lambda: harness.server.server is None)
    assert harness.call().answer is True
    harness.server.max_age_seconds = 24 * 3600
    harness.version('0.173.0')
    with harness.binary.open('a') as stream:
        stream.write('\n# Updated launcher bytes\n')
    assert harness.call().answer is False
    assert len(harness.owner('start')) == 2
    assert harness.server.server is None
    harness.version('0.172.0')
    with harness.binary.open('a') as stream:
        stream.write('\n# Restored compatible launcher\n')
    assert harness.call().answer is True
    assert len(harness.owner('start')) == 3
    assert len(harness.wire('scripted-model-request')) == 9


def test_service_shutdown_reaps_only_owned_process_group(harness):
    unrelated = subprocess.Popen(['/bin/sleep', '60'], start_new_session=True)
    try:
        harness.store.put(APP_SERVER_SETTING, True)
        harness.mode('helpers')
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
    assert harness.call().answer is True
    first = harness.server.server
    assert harness.call().answer is True and harness.server.server is first
    assert harness.call().answer is True
    assert first.process.poll() is not None and len(harness.owner('start')) == 2
    assert not harness.wire('exec')


def test_a_stricter_sandbox_that_hides_the_turn_folder_still_qualifies(harness):
    harness.mode('unreadable-turn')
    harness.store.put(APP_SERVER_SETTING, True)
    assert harness.call().answer is True
    assert not harness.wire('exec')
