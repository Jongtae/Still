"""Pinned Codex stdio transport for ordinary subscription Judgment (#1879)."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import threading
import time
import tomllib

from .bounded_execution import (CODEX_STRICT_PERMISSIONS, EngineInterrupted, ExecutionError,
                                STOP_POLL_SECONDS, _peer_codex_auth_lock, classify_failure,
                                codex_auth_exclusive_pending, failure_details, kill_process_group,
                                strict_launch_arguments)
from .cli_qualification import qualification_timeout

APP_SERVER_SETTING = 'decision_codex_app_server'
APP_SERVER_VERSION = '0.172.0'
#: Owner direction 2026-12-14 (#1879): requests are infrequent, so the server is never stopped for idleness.
#: A generation is retired (and re-qualified on next use) once it is this old, only while no turn runs.
MAX_AGE_SECONDS = 24 * 3600
#: A serving child above this resident size is retired before reuse (a leak guard, not a budget).
MAX_RSS_BYTES = 500 * 1024 * 1024
#: Unsubscribed ephemeral threads stay loaded on 0.172.0; the generation is recycled between turns at this count.
MAX_LOADED_THREADS = 100
QUALIFICATION_SECONDS = 180
RPC_SECONDS = 20
INTERRUPT_SECONDS = 2
MAX_FRAME_BYTES = 2_000_000
INSTRUCTION_FILES = ('AGENTS.override.md', 'AGENTS.md')
TOKEN_FIELDS = {'inputTokens': 'input_tokens', 'outputTokens': 'output_tokens',
                'cachedInputTokens': 'cached_input_tokens', 'reasoningOutputTokens': 'reasoning_output_tokens',
                'totalTokens': 'total_tokens'}


class AppServerError(ValueError):
    """Protocol or turn failure. Detail is transient provider text."""

    def __init__(self, code='engine-failed', *, status=None, detail=''):
        super().__init__(code)
        self.code, self.status, self.detail = code, status, detail
        self.sent = self.reusable = False

    @property
    def failure(self):
        if self.code == 'usage-limit':
            return self.code
        failure = classify_failure('codex', self.status, self.detail)[0]
        if failure in ('auth', 'usage-limit'):
            return failure
        if self.code == 'model-not-found' or self.status is not None and 400 <= self.status < 500:
            return 'request-rejected'
        return 'engine-failed'


class CompletedTurn(AppServerError):
    """The answer is complete, but its thread could not be retired safely."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer


class AdmissionRefused(AppServerError):
    """No owner input was written, and the caller still owns the admission result."""


def _turn_error(error):
    error = _object(error)
    detail = error.get('message')
    if not isinstance(detail, str):
        raise AppServerError()
    info = error.get('codexErrorInfo')
    statuses = {'unauthorized': 401, 'badRequest': 400, 'modelNotFound': 404, 'rateLimitExceeded': 429}
    status = statuses.get(info) if isinstance(info, str) else None
    if isinstance(info, dict):
        for variant in ('httpConnectionFailed', 'responseStreamConnectionFailed', 'responseStreamDisconnected',
                        'responseTooManyFailedAttempts'):
            if isinstance(info.get(variant), dict):
                reported = info[variant].get('httpStatusCode')
                if type(reported) is int and 100 <= reported <= 599:
                    status = reported
                break
    # Some JSON-RPC errors carry provider status only in the CLI's message.
    if status is None:
        status, detail = failure_details('codex', json.dumps({'type': 'error', 'message': detail}), '')
    code = {'usageLimitExceeded': 'usage-limit', 'modelNotFound': 'model-not-found'}.get(
        info, 'engine-failed') if isinstance(info, str) else 'engine-failed'
    return AppServerError(code, status=status, detail=detail[:8000])


def _object(value):
    if not isinstance(value, dict):
        raise AppServerError()
    return value


def _id(value):
    if not isinstance(value, str) or not value:
        raise AppServerError()
    return value


def _strict_config(disabled):
    args = iter(strict_launch_arguments('codex', disabled))
    config = []
    for flag in args:
        if flag == '--ignore-rules':
            # app-server lacks this exec switch. Its private home contains no rules.
            continue
        config.extend((flag, next(args)))
    return (*config, '-c', 'approval_policy="never"', '-c', 'cli_auth_credentials_store="file"')


def link_instructions(source, home):
    for name in INSTRUCTION_FILES:
        path = source / name
        if path.is_file():
            (home / name).symlink_to(path)


def _instruction_paths(home):
    for name in INSTRUCTION_FILES:
        path = home / name
        if path.is_file() and path.stat().st_size:
            return {path, path.resolve()}
    return set()


def _bounded_deadline(cap, deadline, interrupted):
    return time.monotonic() + qualification_timeout(cap, deadline=deadline, interrupted=interrupted)


class CodexStdio:
    """Synchronous NDJSON RPC over one private process group. One caller owns the pipes."""

    def __init__(self, binary, cwd, env, disabled, *, provider='openai', extra=()):
        self.home = Path(env['CODEX_HOME']).resolve()
        self.provider = provider
        self.config = _strict_config(disabled)
        self.process = subprocess.Popen([binary, 'app-server', '--stdio', *self.config, *extra],
                                        cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0)
        try:
            self.input = self.process.stdin.fileno()
            self.output = self.process.stdout.fileno()
            os.set_blocking(self.input, False)
            os.set_blocking(self.output, False)
        except OSError:
            self.close(wait=True)
            raise
        self.buffer = bytearray()
        self.sequence = 0
        self.threads = set()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self, *, wait=False):
        self.process.stdin.close()
        try:
            try:
                self.process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            kill_process_group(self.process)
            self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            # waitpid may be delayed by the OS even after SIGKILL.
            if wait:
                self.process.wait()
            else:
                threading.Thread(target=self.process.wait, daemon=True).start()
        finally:
            self.process.stdout.close()

    def _send(self, message, deadline, interrupted, *, written=None):
        data = memoryview((json.dumps(message, allow_nan=False) + '\n').encode())
        while data:
            delay = qualification_timeout(STOP_POLL_SECONDS, deadline=deadline, interrupted=interrupted)
            if select.select([], [self.input], [], delay)[1]:
                try:
                    count = os.write(self.input, data)
                except BlockingIOError:
                    continue
                if written is not None:
                    written()
                data = data[count:]

    def _read(self, deadline, interrupted, *, ready_only=False):
        while True:
            delay = qualification_timeout(STOP_POLL_SECONDS, deadline=deadline, interrupted=interrupted)
            end = self.buffer.find(b'\n')
            if end >= 0:
                if end > MAX_FRAME_BYTES:
                    raise AppServerError()
                line = bytes(self.buffer[:end])
                del self.buffer[:end + 1]
                record = _object(json.loads(line))
                if record.get('jsonrpc', '2.0') != '2.0' or ('method' in record and 'id' in record):
                    # Includes every approval, tool and auth callback. Never answer one.
                    raise AppServerError()
                return record
            if len(self.buffer) > MAX_FRAME_BYTES:
                raise AppServerError()
            if not select.select([self.output], [], [], 0 if ready_only and not self.buffer else delay)[0]:
                if ready_only and not self.buffer:
                    return None
                continue
            chunk = os.read(self.output, 65536)
            if not chunk:
                raise AppServerError()
            self.buffer.extend(chunk)

    def _request(self, method, params, deadline, interrupted, *, written=None):
        self.sequence += 1
        self._send({'id': self.sequence, 'method': method, 'params': params},
                   deadline, interrupted, written=written)
        return self.sequence

    def _response(self, request, deadline, interrupted, notify, *, previous=None):
        while True:
            record = self._read(deadline, interrupted)
            if self._notification(record, notify):
                continue
            if previous is not None and record.get('id') == previous:
                previous = None
                continue
            if type(record.get('id')) is not int or record['id'] != request:
                raise AppServerError()
            if 'error' in record and 'result' not in record:
                error = _object(record['error'])
                data = error.get('data')
                raise _turn_error({**(data if isinstance(data, dict) else {}), 'message': error.get('message')})
            if 'error' in record:
                raise AppServerError()
            return _object(record.get('result'))

    def _notification(self, record, notify):
        if 'method' not in record:
            return False
        if 'result' in record or 'error' in record:
            raise AppServerError()
        method = _id(record['method'])
        params = _object(record.get('params', {}))
        if method == 'account/updated' and self.provider == 'openai' and params.get('authMode') != 'chatgpt':
            raise AppServerError()
        notify(method, params)
        return True

    def rpc(self, method, params, deadline, interrupted, notify=lambda *_: None):
        bound = _bounded_deadline(RPC_SECONDS, deadline, interrupted)
        request = self._request(method, params, bound, interrupted)
        try:
            return self._response(request, bound, interrupted, notify)
        except EngineInterrupted:
            qualification_timeout(RPC_SECONDS, deadline=deadline, interrupted=interrupted)
            raise AppServerError('timeout') from None

    def initialize(self, deadline, interrupted):
        result = self.rpc('initialize', {'clientInfo': {'name': 'still', 'version': '1'},
                          'capabilities': {'experimentalApi': True, 'requestAttestation': False,
                                           'explicitGatewayOauth': True}}, deadline, interrupted)
        _id(result.get('userAgent'))
        if (result.get('codexHome') != str(self.home) or result.get('platformFamily') != 'unix'
                or result.get('platformOs') != {'darwin': 'macos', 'linux': 'linux'}.get(sys.platform)):
            raise AppServerError()
        self._send({'method': 'initialized'}, deadline, interrupted)

    def check_config(self, cwd, deadline, interrupted):
        params = {'cwd': str(cwd), 'includeLayers': True}
        result = self.rpc('config/read', params, deadline, interrupted)
        layers = result.get('layers')
        if not isinstance(layers, list) or not layers:
            raise AppServerError()
        session = None
        for layer in layers:
            layer = _object(layer)
            name = _object(layer.get('name')).get('type')
            if name == 'sessionFlags':
                if session is not None or layer.get('disabledReason') is not None:
                    raise AppServerError()
                session = _object(layer.get('config'))
            if name != 'sessionFlags' and (name not in ('system', 'user', 'packagedDefaults') or layer.get('config') != {}):
                raise AppServerError()
        if session is None:
            raise AppServerError()
        # The typed effective config can omit keys (for example tools.update_plan).
        # Verify the full raw session layer and reject any other nonempty policy layer.
        config = _object(result.get('config'))
        flag_args = iter(self.config)
        for flag in flag_args:
            value = next(flag_args)
            if flag == '--disable':
                if _object(session.get('features')).get(value) is not False:
                    raise AppServerError()
                continue
            key, _, value = value.partition('=')
            found = session
            for part in key.split('.'):
                found = _object(found).get(part)
            if found != tomllib.loads('value=' + value)['value']:
                raise AppServerError()
        if (config.get('mcp_servers') not in ({}, None) or config.get('approval_policy') != 'never'
                or config.get('web_search') != 'disabled' or config.get('sandbox_mode') is not None
                or config.get('model_provider') not in (self.provider, None)
                or (self.provider == 'openai' and any(config.get(key) for key in ('model_providers', 'openai_base_url')))):
            raise AppServerError()
        requirements = self.rpc('configRequirements/read', {}, deadline, interrupted)
        if 'requirements' not in requirements or requirements['requirements'] is not None:
            raise AppServerError()

    def account(self, deadline, interrupted):
        result = self.rpc('account/read', {'refreshToken': False}, deadline, interrupted)
        account = _object(result.get('account'))
        if account.get('type') != 'chatgpt' or result.get('requiresOpenaiAuth') is not True:
            raise AppServerError()
        return _id(result.get('userId') or account.get('email')), account.get('workspaceName')

    @staticmethod
    def _read_only(policy):
        return isinstance(policy, dict) and policy.get('type') == 'readOnly' and policy.get('networkAccess') is False

    def turn(self, cwd, prompt, schema, *, deadline, interrupted, model=None, effort=None,
             admit=lambda: True, dispatch=lambda: None, observe=lambda _: None):
        cwd = cwd.resolve()
        self.check_config(cwd, deadline, interrupted)
        thread_id = turn_id = None
        completed = None
        answer = final_answer = None
        usage = {}
        error = None
        opened = []
        settings_ids = set()
        retiring = False

        def notify(method, params):
            nonlocal turn_id, completed, answer, final_answer, error
            if method == 'thread/started':
                opened.append(_id(_object(params.get('thread')).get('id')))
                if thread_id is not None and opened != [thread_id]:
                    raise AppServerError()
            if method == 'thread/closed' and params.get('threadId') == thread_id and not retiring:
                raise AppServerError()
            if method == 'thread/settings/updated':
                settings_id = _id(params.get('threadId'))
                settings_ids.add(settings_id)
                if thread_id is not None and settings_id != thread_id:
                    raise AppServerError()
                settings = _object(params.get('threadSettings'))
                profile = _object(settings.get('activePermissionProfile'))
                if (settings.get('cwd') != str(cwd) or settings.get('modelProvider') != self.provider
                        or settings.get('approvalPolicy') != 'never' or profile.get('id') != CODEX_STRICT_PERMISSIONS
                        or not self._read_only(settings.get('sandboxPolicy'))):
                    raise AppServerError()
            if method not in ('turn/started', 'turn/completed', 'item/started', 'item/completed', 'error',
                              'thread/tokenUsage/updated'):
                return
            if thread_id is None or params.get('threadId') != thread_id:
                raise AppServerError()
            record = _object(params.get('turn')) if method.startswith('turn/') else None
            event_turn = _id(record.get('id') if record is not None else params.get('turnId'))
            if turn_id is not None and event_turn != turn_id:
                raise AppServerError()
            turn_id = event_turn
            observe('first_event_s')
            if method == 'turn/completed':
                if completed is not None:
                    raise AppServerError()
                completed = record
            elif method == 'error':
                if type(params.get('willRetry')) is not bool:
                    raise AppServerError()
                if not params['willRetry']:
                    error = _turn_error(params.get('error'))
            elif method in ('item/started', 'item/completed'):
                item = _object(params.get('item'))
                _id(item.get('id'))
                allowed = ('userMessage', 'agentMessage', 'reasoning')
                if self.provider != 'openai':
                    allowed += ('functionCallOutput',)
                if item.get('type') not in allowed:
                    raise AppServerError()
                if method == 'item/completed' and item.get('type') == 'agentMessage':
                    phase, value = item.get('phase'), item.get('text')
                    if phase not in (None, 'commentary', 'partial_answer', 'final_answer') or not isinstance(value, str):
                        raise AppServerError()
                    if phase == 'final_answer':
                        final_answer = value
                    if phase is None:
                        answer = value
            elif method == 'thread/tokenUsage/updated':
                total = _object(_object(params.get('tokenUsage')).get('total'))
                usage.update({name: total[key] for key, name in TOKEN_FIELDS.items()
                              if type(total.get(key)) is int and total[key] >= 0})

        start = self.rpc('thread/start', {'cwd': str(cwd), 'ephemeral': True, 'approvalPolicy': 'never',
                                         'modelProvider': self.provider, 'model': model}, deadline, interrupted, notify)
        thread = _object(start.get('thread'))
        thread_id = _id(thread.get('id'))
        sources = start.get('instructionSources')
        expected = _instruction_paths(self.home)
        if (thread_id in self.threads or (opened and opened != [thread_id]) or settings_ids - {thread_id}
                or thread.get('ephemeral') is not True
                or thread.get('cliVersion') != APP_SERVER_VERSION or thread.get('cwd') != str(cwd)
                or thread.get('modelProvider') != self.provider or 'path' not in thread or thread['path'] is not None
                or any(key not in thread or thread[key] is not None for key in ('forkedFromId', 'parentThreadId'))
                or thread.get('turns') != [] or start.get('cwd') != str(cwd)
                or start.get('approvalPolicy') != 'never' or start.get('modelProvider') != self.provider
                or not self._read_only(start.get('sandbox')) or not isinstance(sources, list)
                or len(sources) != bool(expected) or any(Path(_id(path)) not in expected for path in sources)):
            raise AppServerError()
        self.threads.add(thread_id)
        while (record := self._read(deadline, interrupted, ready_only=True)) is not None:
            if not self._notification(record, notify):
                raise AppServerError()
        if turn_id is not None:
            raise AppServerError()
        pending = None
        request_deadline = _bounded_deadline(RPC_SECONDS, deadline, interrupted)
        if not admit():
            retiring = True
            refusal = AdmissionRefused()
            try:
                self._retire_thread(thread_id, time.monotonic() + INTERRUPT_SECONDS, None, notify)
                refusal.reusable = True
            except (EngineInterrupted, OSError, ValueError):
                pass
            raise refusal
        try:
            pending = self._request('turn/start', {'threadId': thread_id, 'model': model, 'effort': effort,
                                    'input': [{'type': 'text', 'text': prompt, 'text_elements': []}],
                                    'outputSchema': schema}, request_deadline, interrupted, written=dispatch)
            try:
                reply = self._response(pending, request_deadline, interrupted, notify)
            except AppServerError as rejection:
                if rejection.failure == 'request-rejected' and completed is None and turn_id is None:
                    retiring = True
                    self._finish_rejected_thread(rejection, thread_id, deadline, interrupted, notify)
                raise
            pending = None
            response_turn = _object(reply.get('turn'))
            response_id = _id(response_turn.get('id'))
            if response_turn.get('status') != 'inProgress' or (turn_id is not None and turn_id != response_id):
                raise AppServerError()
            turn_id = response_id
            while completed is None:
                if not self._notification(self._read(deadline, interrupted), notify):
                    raise AppServerError()
        except EngineInterrupted:
            if pending is not None or turn_id is not None:
                self._interrupt(thread_id, turn_id, pending, notify, lambda: completed)
            qualification_timeout(RPC_SECONDS, deadline=deadline, interrupted=interrupted)
            raise AppServerError('timeout') from None
        if completed.get('status') != 'completed':
            if completed.get('status') == 'failed':
                rejection = error or _turn_error(completed.get('error'))
                if rejection.failure == 'request-rejected':
                    retiring = True
                    self._finish_rejected_thread(rejection, thread_id, deadline, interrupted, notify)
                raise rejection
            raise AppServerError()
        if error or 'error' not in completed or completed['error'] is not None:
            raise AppServerError()
        observe('answered_s')
        retiring = True
        result = (final_answer if final_answer is not None else answer, usage.copy())
        try:
            self._retire_thread(thread_id, min(deadline, time.monotonic() + INTERRUPT_SECONDS), interrupted, notify)
        except (EngineInterrupted, OSError, ValueError):
            raise CompletedTurn(result) from None
        return result

    def _finish_rejected_thread(self, rejection, thread_id, deadline, interrupted, notify):
        try:
            self._retire_thread(thread_id, min(deadline, time.monotonic() + INTERRUPT_SECONDS), interrupted, notify)
        except (EngineInterrupted, OSError, ValueError):
            return
        rejection.reusable = True

    def _retire_thread(self, thread_id, deadline, interrupted, notify):
        retirement = self.rpc('thread/unsubscribe', {'threadId': thread_id}, deadline, interrupted, notify)
        if retirement.get('status') != 'unsubscribed':
            raise AppServerError()
        # Observed on codex-cli 0.172.0 (2026-12-14): an unsubscribed ephemeral thread stays loaded until the
        # server exits, and `thread/delete` refuses it ("not persisted").  So retirement is: unsubscribed, and
        # the server holds no thread Still did not create.  Judgment threads carry no tools and a read-only
        # sandbox, so a loaded, unsubscribed thread holds no authority; the generation is recycled at
        # MAX_LOADED_THREADS (see CodexJudgmentServer) to bound memory.
        loaded = self.rpc('thread/loaded/list', {}, deadline, interrupted, notify)
        data = loaded.get('data')
        if (not isinstance(data, list) or 'nextCursor' not in loaded or loaded['nextCursor'] is not None
                or any(_id(item) not in self.threads for item in data)):
            raise AppServerError()

    def _interrupt(self, thread_id, turn_id, request, notify, completed):
        deadline = time.monotonic() + INTERRUPT_SECONDS
        try:
            if turn_id is None:
                reply = self._response(request, deadline, None, notify)
                turn_id = _id(_object(reply.get('turn')).get('id'))
                request = None
            if completed() is None:
                interrupt = self._request('turn/interrupt', {'threadId': thread_id, 'turnId': turn_id}, deadline, None)
                self._response(interrupt, deadline, None, notify, previous=request)
                while completed() is None:
                    record = self._read(deadline, None)
                    if not self._notification(record, notify) and record.get('id') != request:
                        break
        except (EngineInterrupted, OSError, ValueError):
            pass
        # The caller always recycles the generation after an interrupted turn.


def _resident_bytes(pid):
    """The child's resident size via ``ps`` (POSIX); 0 when it cannot be read, so reuse is never refused by it."""
    try:
        out = subprocess.run(['ps', '-o', 'rss=', '-p', str(pid)], capture_output=True, text=True, timeout=2).stdout
        return int(out.strip() or 0) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


class CodexJudgmentServer:
    """One lazy generation for the service's ordinary Codex Judgment route."""

    def __init__(self, execution, store_root, *, enabled, max_age_seconds=MAX_AGE_SECONDS, max_rss_bytes=MAX_RSS_BYTES):
        self.execution, self.store_root = execution, store_root
        self.enabled, self.max_age_seconds, self.max_rss_bytes = enabled, max_age_seconds, max_rss_bytes
        self.condition = threading.Condition()
        self.active = self.closed = self.retiring = False
        self.worker = self.server = self.key = self.account = None
        self.started_at = None
        self.next_generation = None
        self.failures = self.retry_at = 0

    def retire(self):
        with self.condition:
            self.next_generation = None
            self.key = None
            self.failures = self.retry_at = 0
            self.retiring = True
            self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self.retire()
            self.condition.wait_for(lambda: self.worker is None)

    def _generation_key(self, binary, disabled, route):
        profile = self.execution._login_profile().resolve()
        identity = self.execution._strict_binary_identity('codex', binary)
        if not identity:
            raise AppServerError()
        bindings = []
        for name in ('auth.json', *INSTRUCTION_FILES):
            path = profile / name
            stat = path.stat() if path.is_file() else None
            bindings.append((path.resolve(), stat.st_ino, stat.st_ctime_ns, stat.st_size) if stat else None)
        binary_times = tuple(Path(path).stat().st_ctime_ns for path, *_ in identity)
        return identity, binary_times, profile, tuple(bindings), self.execution.runtime_root, tuple(disabled), route

    def _schedule(self, binary, disabled, route, key):
        self.next_generation = binary, disabled, route, key
        if self.worker is None:
            self.worker = threading.Thread(target=self._work, name='codex-judgment-server', daemon=True)
            self.worker.start()
        else:
            self.retiring = True
        self.condition.notify_all()

    def _backoff(self):
        self.failures += 1
        self.retry_at = time.monotonic() + min(60, 2 ** min(self.failures - 1, 6))

    def _work(self):
        while True:
            with self.condition:
                if self.next_generation is None or self.closed:
                    self.worker = None
                    self.condition.notify_all()
                    return
                binary, disabled, route, key = self.next_generation
                self.next_generation = None
                if key != self.key:
                    self.key, self.failures, self.retry_at = key, 0, 0
                self.retiring = False
            try:
                self._serve(binary, disabled, route, key)
            except Exception as exc:
                # Qualification runs off-thread. Any unexpected setup error must
                # still release the worker slot so callers can continue via exec.
                stopped = isinstance(exc, EngineInterrupted) and exc.reason == 'stopped'
                with self.condition:
                    if not (stopped or self.closed or self.retiring or codex_auth_exclusive_pending()):
                        self._backoff()
            finally:
                with self.condition:
                    self.retiring = True
                    self.condition.notify_all()

    def _serve(self, binary, disabled, route, key):
        def retiring():
            return self.retiring or self.closed or codex_auth_exclusive_pending()

        def stopped():
            return 'stopped' if retiring() or not self.enabled() else None

        deadline = time.monotonic() + QUALIFICATION_SECONDS
        result = self.execution.qualify_strict('codex', binary, self.store_root, purpose='judgment',
                                              deadline=deadline, interrupted=stopped, app_server=True)
        if (not result.get('qualified') or result.get('version') != APP_SERVER_VERSION
                or set(result.get('disabled_features') or ()) != set(disabled)):
            raise AppServerError()
        if (result.get('identity') != self.execution._strict_binary_identity('codex', binary)
                or any(result.get(name) != value for name, value in self.execution.strict_digests('codex', binary).items())):
            raise AppServerError()
        with tempfile.TemporaryDirectory(dir=self.execution.runtime_root, prefix='judgment-server-') as folder, ExitStack() as auth:
            # Only the serving child uses the owner's login. A lock wait is not a server failure.
            try:
                auth.enter_context(_peer_codex_auth_lock(stopped, deadline, shared=True))
            except ExecutionError:
                return
            if self._generation_key(binary, disabled, route) != key:
                return
            private = Path(folder)
            env = self.execution.owner_codex_environment('codex', binary, private)
            link_instructions(self.execution._login_profile().resolve(), Path(env['CODEX_HOME']))
            qualification_timeout(RPC_SECONDS, deadline=deadline, interrupted=stopped)
            server = CodexStdio(binary, private, env, disabled)
            try:
                started_at = time.monotonic()
                server.initialize(deadline, stopped)
                account = server.account(deadline, stopped)
                with self.condition:
                    if stopped() or self._generation_key(binary, disabled, route) != key:
                        return
                    self.server, self.account, self.started_at = server, account, started_at
                    # Poll for peer refresh and an idle child exit. The age limit starts at spawn.
                    while self.active or not (retiring() or server.process.poll() is not None
                                              or time.monotonic() - started_at >= self.max_age_seconds):
                        self.condition.wait(STOP_POLL_SECONDS)
                    if server.process.poll() is not None and not retiring():
                        self._backoff()
                    self.retiring = True
            finally:
                with self.condition:
                    if self.server is server:
                        self.server = None
                        self.retiring = True
                server.close(wait=True)

    def run(self, binary, disabled, route, cwd, prompt, schema, *, deadline, interrupted, admit, model, effort,
            observe, retry=None):
        """Return None for pre-dispatch fallback. A sent turn propagates its failure."""
        sent = False

        def stopped():
            return 'stopped' if self.closed else interrupted()

        def dispatched():
            nonlocal sent
            # A partially written frame has an ambiguous outcome if stdin is closed.
            sent = True

        with self.condition:
            if self.active or self.closed or not self.enabled() or codex_auth_exclusive_pending():
                return None
            try:
                key = self._generation_key(binary, disabled, route)
            except (AppServerError, OSError, ValueError, TypeError):
                return None
            if key == self.key and time.monotonic() < self.retry_at:
                return None
            if self.server is None or key != self.key or self.retiring:
                if self.next_generation is None and (self.retiring or self.worker is None or key != self.key):
                    self._schedule(binary, tuple(disabled), route, key)
                return None
            server = self.server
            self.active = True
        try:
            if server.process.poll() is not None:
                raise AppServerError()
            # Leave space for both attempts of a strongest-model judgment.
            if (time.monotonic() - self.started_at >= self.max_age_seconds
                    or len(server.threads) + (retry is not None) >= MAX_LOADED_THREADS
                    or _resident_bytes(server.process.pid) > self.max_rss_bytes):
                with self.condition:
                    if not self.retiring:
                        self._schedule(binary, tuple(disabled), route, key)
                return None
            if server.account(deadline, stopped) != self.account:
                raise AppServerError()

            def admit_current():
                if self.retiring or not self.enabled() or codex_auth_exclusive_pending():
                    return False
                if self._generation_key(binary, disabled, route) != key:
                    raise AppServerError()
                return admit()

            def turn(model, effort):
                return server.turn(cwd, prompt, schema, deadline=deadline, interrupted=stopped,
                                   model=model, effort=effort, admit=admit_current, dispatch=dispatched,
                                   observe=observe)

            try:
                answer = turn(model, effort)
            except AppServerError as exc:
                if not (retry and sent and exc.reusable and exc.failure == 'request-rejected'):
                    raise
                answer = turn(*retry())
            self.failures = self.retry_at = 0
            return answer
        except CompletedTurn as exc:
            self.retire()
            return exc.answer
        except AdmissionRefused as exc:
            if not exc.reusable:
                self.retire()
            if not sent:
                return None
            exc.code, exc.sent = 'stopped', True
            raise
        except (EngineInterrupted, OSError, ValueError, TypeError) as exc:
            with self.condition:
                if not (self.retiring or self.closed or codex_auth_exclusive_pending()):
                    self._backoff()
                self.retiring = True
            if sent:
                if isinstance(exc, EngineInterrupted):
                    exc = AppServerError('timeout' if exc.reason == 'deadline_exceeded' else 'stopped')
                error = exc if isinstance(exc, AppServerError) else AppServerError()
                error.sent = True
                raise error from None
            return None
        finally:
            with self.condition:
                self.active = False
                self.condition.notify_all()
