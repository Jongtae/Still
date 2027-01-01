"""One bounded turn with an agent CLI over the Agent Client Protocol (#1404).

The Agent Client Protocol (https://agentclientprotocol.com) is JSON-RPC over
the agent's stdio: ``initialize``, ``authenticate``, ``session/new`` with the
MCP servers the session may use, ``session/prompt``, and the agent's own
``session/request_permission`` before a tool call.  The wire, the typed
messages and the process lifecycle are the official SDK's
(``agent-client-protocol``, Apache-2.0); this module is the narrow Still side:

* every permission request is answered **per call** through ``decide``: an
  allowed call selects the agent's ``allow_once`` option and anything else its
  ``reject_once`` option.  A standing option (``allow_always``,
  ``reject_always``) is never selected, so no answer outlives the call.  When
  the agent offers no per-call option the request is cancelled, which denies;
* the client declares no filesystem or terminal capability, so the agent can
  ask this process for neither.  A caller may add the agent's own capability
  ``_meta`` (#1577: an adapter's typed turn failure), which grants nothing;
* an agent that ends its turn as ``cancelled`` right after a refused call is
  told once per refusal, up to ``REFUSAL_FOLLOW_UPS`` times, that the call did
  not run, so one refused call does not cost the owner the whole answer;
* a caller that names a permission ``mode`` (#1475) has it set on the session
  with ``session/set_config_option`` and read back from the agent's answer
  before any prompt is sent; a mode the answer does not confirm refuses the
  turn (``mode``), and a later report that the session left that mode ends it.
  An agent in another permission mode could run a call without asking, so
  neither case is treated as an ordinary failure;
* the agent's reported sign-in state (the ACP ``auth/status_update``
  notification, and its ``_auth/status_update`` extension form) is kept on the
  turn, and on an error, so a signed-out agent reads as signed out;
* a caller that gives ``steers`` (#1774) has each owner message it claims
  while the prompt runs sent to the running turn with the ACP steering wire
  protocol (``_session/steering``, ``idleBehavior: promptRequired``), only to
  an agent whose ``initialize`` answer advertises ``_meta.steering.supported``.
  One the agent did not answer ``injected``, or still on its way when the
  turn ended, is handed back to the caller (``release``);
* the turn ends on its result, on ``timeout`` or when ``stopped()`` turns
  true.  The agent is started in its own process group with exactly the
  environment the caller gave, and on the way out the whole group is ended:
  the agent and everything it started, the MCP servers included, so nothing a
  turn launched keeps running after the turn is reported over.

Nothing here names an agent.  The caller supplies the command, its
environment and working folder, the MCP servers and the decision.
"""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import threading
from dataclasses import dataclass, field

PROTOCOL_VERSION = 1
#: The only option kinds this client ever selects.
ALLOW_ONCE, REJECT_ONCE = 'allow_once', 'reject_once'
#: How often the owner's stop is looked at while a turn runs.
STOP_POLL_SECONDS = 0.2
#: How long an agent that finished its turn gets to exit on its own, and how long the
#: group gets after each signal, before the next step.
EXIT_GRACE_SECONDS = 2
#: Line buffer for the agent's JSON-RPC stream (the SDK's own default for an agent).
STREAM_LIMIT_BYTES = 50 * 1024 * 1024
#: #1774: how often a running prompt looks for owner messages to steer it with.
STEER_POLL_SECONDS = 0.5
#: #1774: the ACP steering wire protocol's request (the SDK adds the extension's leading ``_``).
STEERING_METHOD = 'session/steering'
#: How many times one turn tells the agent that a refused call did not run.
REFUSAL_FOLLOW_UPS = 3
#: What the agent is told then.  It names no tool: the agent knows which call it made.
REFUSAL_TEXT = ('The tool call you just made was refused and did not run. Do not make that call again. '
                'Continue with the tools that are allowed, or answer with what you have.')


class AcpError(RuntimeError):
    """A turn that did not produce a result; ``code`` says why, without agent output.

    For ``agent_error``, ``status`` is the HTTP status the agent reported in its JSON-RPC
    error ``data`` (``http_status``) and ``detail`` its own error text, so the caller can
    classify it as it classifies a CLI's failure (#1421); ``rpc_code`` is the JSON-RPC
    error code and ``data`` the error's structured ``data`` as the agent sent it.
    ``prompted`` says whether the prompt had been sent when the turn ended (#1475: an
    error before it gave the agent nothing to work on), and ``auth`` the sign-in state
    the agent last reported (``signed-in``, ``signed-out`` or ``''``).
    """

    def __init__(self, code, message='', *, status=None, detail='', rpc_code=None, data=None):
        super().__init__(message or code)
        self.code = code
        self.status = status
        self.detail = detail
        self.rpc_code = rpc_code
        self.data = data if isinstance(data, dict) else {}
        self.prompted = False
        self.auth = ''


def _agent_error(exc):
    """The ``AcpError`` for an agent's JSON-RPC error, keeping its structured status and text."""
    data = getattr(exc, 'data', None)
    data = data if isinstance(data, dict) else {}
    status = data.get('http_status')
    status = status if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 else None
    detail = data.get('message') if isinstance(data.get('message'), str) else ''
    if not detail and isinstance(getattr(exc, 'data', None), str):
        detail = exc.data
    code = getattr(exc, 'code', None)
    return AcpError('agent_error', str(code or ''), status=status, detail=(detail or str(exc) or '')[:2000],
                    rpc_code=code if isinstance(code, int) and not isinstance(code, bool) else None, data=data)


@dataclass(frozen=True)
class McpServer:
    """A stdio MCP server the session may use."""
    name: str
    command: str
    args: tuple = ()
    env: tuple = ()  # ((name, value), ...)


@dataclass
class Turn:
    text: str = ''
    #: The last message the agent wrote after its last tool activity: its answer, without the notes before it (#2349).
    answer: str = ''
    stop_reason: str = ''
    #: The agent's own result metadata (model, usage), as it reported it.
    meta: dict = field(default_factory=dict)
    #: ``{'id', 'title', 'status', 'kind', 'output'}`` per tool call the agent reported, in order:
    #: ``kind`` is the protocol's tool kind (``search``, ``fetch``, ``execute``, ...) and ``output``
    #: the agent's own raw result for the call, when it reported one.
    tool_calls: list = field(default_factory=list)
    #: ``{'id', 'title', 'input', 'allowed', 'selected'}`` per permission request, in order (``id``: the call's).
    decisions: list = field(default_factory=list)
    #: The prompt result's own ``usage`` (the protocol's names), when the agent reported it.
    usage: dict = field(default_factory=dict)
    #: The ``_meta`` of the agent's ``usage_update`` reports, merged in arrival order (#1475).
    usage_meta: dict = field(default_factory=dict)
    #: The sign-in state the agent last reported: ``signed-in``, ``signed-out`` or ``''``.
    auth: str = ''


def _option(options, kind):
    return next((option for option in options if getattr(option, 'kind', None) == kind), None)


#: #1475: the protocol's sign-in report (an agent may also send it as the ``_``-prefixed extension).
AUTH_STATUS_METHOD = 'auth/status_update'


def current_option(options, config_id):
    """The current value of one session configuration option in an agent's list, or None when it is not listed."""
    for option in options or ():
        root = getattr(option, 'root', option)
        if getattr(root, 'id', None) == config_id:
            value = getattr(root, 'current_value', None)
            return value if isinstance(value, (str, bool)) else None
    return None


@dataclass
class Steers:
    """#1774: where a running turn's owner steers come from and what becomes of each.

    ``claim()`` returns the text of the owner messages not handed to any worker
    yet (marking them handed), or None; ``accepted()`` is told when the agent
    took one into its running turn; ``release(since, count)`` gets back the ones
    claimed from ``since`` (wall-clock time) that it did not take.
    """
    claim: object
    accepted: object = None
    release: object = None


def steering_supported(initialized):
    """Whether an ``initialize`` answer advertises the steering wire protocol (``_meta.steering.supported``)."""
    meta = getattr(initialized, 'field_meta', None)
    steering = meta.get('steering') if isinstance(meta, dict) else None
    return isinstance(steering, dict) and steering.get('supported') is True


async def _pump_steers(connection, session_id, steers, held, wall=None):
    """#1774: hand each newly claimed owner steer to the running turn until one is not taken.

    ``held`` holds the claim time of each steer on its way or not taken; one
    leaves it once the agent took it, so whatever is left when the turn ends is
    released.
    """
    import time
    wall = wall or time.time
    while True:
        await asyncio.sleep(STEER_POLL_SECONDS)
        claimed_at = wall()
        try:
            text = await asyncio.to_thread(steers.claim)
        except Exception:
            text = None
        if not text:
            continue
        held.append(claimed_at)
        try:
            answer = await connection.ext_method(STEERING_METHOD, {
                'sessionId': session_id, 'prompt': [{'type': 'text', 'text': text}],
                '_meta': {'steering': {'idleBehavior': 'promptRequired'}}})
        except Exception:
            answer = None
        if not (isinstance(answer, dict) and answer.get('outcome') == 'injected'):
            # Not taken (no running turn, or it failed): the caller keeps it, and no more are sent.
            return
        held.remove(claimed_at)
        if steers.accepted is not None:
            try:
                steers.accepted()
            except Exception:
                pass


def _release_steers(steers, held):
    if held and steers is not None and steers.release is not None:
        try:
            steers.release(min(held), len(held))
        except Exception:
            pass
    held.clear()


class _Client:
    """The client half of the connection: per-call decisions and the turn's observed events."""

    def __init__(self, decide, turn, over, on_tool=None):
        self._decide, self._turn, self._calls, self._over = decide, turn, {}, over
        self._on_tool = on_tool
        #: ``(config id, value)`` of the permission mode this session must stay in, once it is confirmed (#1475).
        self.mode, self.mode_left = None, False
        #: What the agent reported about each tool call beyond its row: ``{'input', 'meta'}`` by call id.
        self._reported = {}
        #: The message the agent is writing (its ``messageId``), when it names one (#2349).
        self._message = None
        #: When the agent was last heard from, and how many of its requests Still is still answering
        #: (time Still spends deciding is not the agent's silence).
        self.heard, self.answering = None, 0

    def _touch(self):
        self.heard = asyncio.get_running_loop().time()

    def silent_for(self):
        """Seconds since the agent last sent anything; 0 while a request of its own awaits Still's answer."""
        if self.answering or self.heard is None:
            return 0.0
        return asyncio.get_running_loop().time() - self.heard

    async def _decision(self, call):
        """``decide(call) is True``, computed off the event loop.

        A decision may take as long as a judgment takes; the deadline and the owner's stop must
        keep running meanwhile.  Its own daemon thread, so a decision that never returns holds
        neither the loop nor the turn's exit.
        """
        loop = asyncio.get_running_loop()
        answer = loop.create_future()

        def settle(value):
            if not answer.done():
                answer.set_result(value)

        def work():
            try:
                value = self._decide(dict(call)) is True
            except Exception:
                value = False  # a decision that cannot be made is a refusal
            try:
                loop.call_soon_threadsafe(settle, value)
            except RuntimeError:
                pass  # the turn is over and its loop closed
        threading.Thread(target=work, name='acp-decision', daemon=True).start()
        return await answer

    def on_connect(self, _connection):
        return None

    async def request_permission(self, session_id, tool_call, options, **_kwargs):
        from acp import schema
        call_id = getattr(tool_call, 'tool_call_id', None)
        call = {'id': call_id, 'title': getattr(tool_call, 'title', None) or '', 'kind': getattr(tool_call, 'kind', None) or '',
                'input': getattr(tool_call, 'raw_input', None)}
        if call_id in self._calls:
            # #1475: a permission request updates a call the agent already reported; what it reported
            # then (title, kind, input, ``_meta``) goes with it.  The request's own fields stay as sent: a
            # decision that reads the earlier report reads it from ``reported``.
            call['reported'] = {**self._calls[call_id], **self._reported.get(call_id, {})}
        self.answering += 1
        try:
            # An answer that arrives after the turn ended (its time ran out, or the owner stopped
            # it) grants nothing, and neither does one in a session that left its permission mode.
            allowed = (not self.mode_left and await self._decision(call) and not self._over()
                       and not self.mode_left)
        finally:
            self.answering -= 1
            self._touch()
        chosen = _option(options or (), ALLOW_ONCE if allowed else REJECT_ONCE)
        # The record names the call as the agent reported it when the request itself carried no title.
        title = call['title'] or (call.get('reported') or {}).get('title') or ''
        self._turn.decisions.append({'id': call_id, 'title': title, 'input': call['input'], 'allowed': allowed and chosen is not None,
                                     'selected': getattr(chosen, 'kind', None) or 'cancelled'})
        if chosen is None:
            return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome(outcome='cancelled'))
        return schema.RequestPermissionResponse(outcome=schema.AllowedOutcome(outcome='selected', option_id=chosen.option_id))

    async def session_update(self, session_id, update, **_kwargs):
        self._touch()
        kind = getattr(update, 'session_update', None)
        if kind == 'agent_message_chunk':
            text = getattr(getattr(update, 'content', None), 'text', None)
            if isinstance(text, str):
                # #2349: "A change in messageId indicates a new message has started" (ACP).  The answer is the last
                # message, as on the exec route (#621); what came before it is the agent's note.
                message = getattr(update, 'message_id', None)
                if message and text.strip():
                    if self._message and message != self._message:
                        self._turn.answer = ''
                    self._message = message
                self._turn.text += text
                self._turn.answer += text
        elif kind in ('tool_call', 'tool_call_update'):
            self._turn.answer = ''
            call_id = getattr(update, 'tool_call_id', None)
            row = self._calls.get(call_id)
            if row is None:
                row = self._calls[call_id] = {'id': call_id, 'title': '', 'status': '', 'kind': '', 'output': None}
                self._turn.tool_calls.append(row)
            row['title'] = getattr(update, 'title', None) or row['title']
            row['status'] = getattr(update, 'status', None) or row['status']
            row['kind'] = getattr(update, 'kind', None) or row['kind']
            output = getattr(update, 'raw_output', None)
            if output is not None:
                row['output'] = output
            reported = self._reported.setdefault(call_id, {'input': None, 'meta': {}})
            if getattr(update, 'raw_input', None) is not None:
                reported['input'] = update.raw_input
            meta = getattr(update, 'field_meta', None)
            if isinstance(meta, dict):
                reported['meta'] = {**reported['meta'], **meta}
            if self._on_tool is not None:
                try:
                    # #1475: with what the agent reported about the call beyond its row (input, ``_meta``).
                    self._on_tool({**row, **reported})
                except Exception:
                    pass  # an observer never ends the turn

        elif kind == 'usage_update':
            meta = getattr(update, 'field_meta', None)
            if isinstance(meta, dict):
                self._turn.usage_meta.update(meta)
        elif kind == 'current_mode_update' and self.mode is not None:
            if getattr(update, 'current_mode_id', None) != self.mode[1]:
                self.mode_left = True
        elif kind == 'config_option_update' and self.mode is not None:
            if current_option(getattr(update, 'config_options', None), self.mode[0]) not in (None, self.mode[1]):
                self.mode_left = True

    def auth_status(self, params):
        """#1475: the agent's own sign-in report, in the ACP ``auth/status_update`` form or its extension form."""
        params = params if isinstance(params, dict) else {}
        state, identity = params.get('state'), params.get('authStatus')
        if state == 'unauthenticated' or (isinstance(identity, dict) and identity.get('kind') == 'none'):
            self._turn.auth = 'signed-out'
        elif state == 'authenticated' or (isinstance(identity, dict) and isinstance(identity.get('kind'), str)):
            self._turn.auth = 'signed-in'

    async def ext_notification(self, method, params):
        self._touch()
        if method == AUTH_STATUS_METHOD:
            self.auth_status(params)
        return None  # other vendor notifications carry nothing this client acts on, but they are a sign of life

    async def ext_method(self, method, params):
        self._touch()
        return {}


async def _watch_stop(stopped):
    while not stopped():
        await asyncio.sleep(STOP_POLL_SECONDS)


async def _watch_silence(client, limit):
    while client.silent_for() <= limit:
        await asyncio.sleep(min(1.0, max(0.05, limit / 4)))


async def _watch_mode(client):
    while not client.mode_left:
        await asyncio.sleep(STOP_POLL_SECONDS)


def _listen_for_auth_status(connection, client):
    """Route the protocol's ``auth/status_update`` notification to ``client.auth_status`` (#1475).

    The pinned SDK's client router has no route for it, so each report would be answered as an
    unknown method; the route is added to the router this connection dispatches with.
    """
    from acp.router import Route
    router = getattr(getattr(connection, '_conn', None), '_handler', None)
    if not callable(getattr(router, 'add_route', None)):
        return

    async def handle(params):
        client._touch()
        client.auth_status(params)
    router.add_route(Route(method=AUTH_STATUS_METHOD, func=handle, kind='notification'))


def _group_alive(pid):
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _end_tree(process, graceful):
    """End the agent and every process in its group; returns once the group is gone.

    The agent was started as the leader of its own session, so its pid is the group id.  An
    agent that finished its turn first gets a moment to exit by itself (its stdin is closed);
    whatever is left then, and everything at once after a stop or timeout, gets SIGTERM and,
    if still there, SIGKILL.
    """
    pid = process.pid
    if process.stdin is not None:
        try:
            process.stdin.close()
        except Exception:
            pass
    if graceful:
        try:
            await asyncio.wait_for(process.wait(), EXIT_GRACE_SECONDS)
        except asyncio.TimeoutError:
            pass
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not _group_alive(pid):
            break
        try:
            os.killpg(pid, sig)
        except ProcessLookupError:
            break
        except PermissionError:
            pass
        deadline = asyncio.get_running_loop().time() + EXIT_GRACE_SECONDS
        while _group_alive(pid) and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.05)
    try:
        await asyncio.wait_for(process.wait(), EXIT_GRACE_SECONDS)
    except asyncio.TimeoutError:
        pass


async def _run(command, args, cwd, env, prompt, servers, decide, auth_method, timeout, stopped, session_meta,
               idle_timeout, on_tool, session_config=(), mode=None, agent=None, client_meta=None, steers=None):
    import acp
    from acp import schema
    if stopped is not None and stopped():
        raise AcpError('stopped')  # a stopped turn starts no agent
    turn = Turn()
    try:
        # Its own session and process group, and only the caller's environment (the SDK's own
        # launcher adds inherited variables and ends only the direct child).
        process = await asyncio.create_subprocess_exec(
            command, *args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(env), cwd=str(cwd), start_new_session=True, limit=STREAM_LIMIT_BYTES)
    except (OSError, ValueError) as exc:
        raise AcpError('unavailable', type(exc).__name__) from None
    ended = []
    client = _Client(decide, turn, lambda: bool(ended), on_tool)
    client._touch()  # the launch counts as the first sign of life
    connection = acp.connect_to_agent(client, process.stdin, process.stdout)
    _listen_for_auth_status(connection, client)
    sessions = []
    prompted = []
    finished = False
    #: #1774: whether the agent takes steers, the pump while a prompt runs, and a steer on its way.
    steerable, held = [], []

    async def ask(text):
        prompted.append(True)
        pump = (asyncio.ensure_future(_pump_steers(connection, sessions[0], steers, held))
                if steers is not None and steerable else None)
        try:
            return await connection.prompt(session_id=sessions[0], prompt=[schema.TextContentBlock(type='text', text=text)])
        finally:
            if pump is not None:
                pump.cancel()
                await asyncio.gather(pump, return_exceptions=True)

    async def configure():
        """#1475: the session's options, then its permission mode, confirmed from the agent's own answer."""
        for config_id, value in session_config:
            await connection.set_config_option(config_id=config_id, session_id=sessions[0], value=value)
        if mode is None:
            return
        try:
            answer = await connection.set_config_option(config_id=mode[0], session_id=sessions[0], value=mode[1])
        except acp.RequestError:
            raise AcpError('mode', 'the agent did not accept the permission mode') from None
        if current_option(getattr(answer, 'config_options', None), mode[0]) != mode[1]:
            raise AcpError('mode', 'the agent did not confirm the permission mode')
        # From here on, a report that the session left this mode ends the turn.
        client.mode = tuple(mode)

    async def converse():
        # #1577: only the ``_meta`` the caller names; no filesystem or terminal capability either way.
        capabilities = (schema.ClientCapabilities(fs=schema.FileSystemCapabilities(read_text_file=False, write_text_file=False),
                                                  terminal=False, field_meta=dict(client_meta)) if client_meta else None)
        initialized = await connection.initialize(protocol_version=PROTOCOL_VERSION, client_capabilities=capabilities)
        if agent is not None:
            info = getattr(initialized, 'agent_info', None)
            if (getattr(info, 'name', None), getattr(info, 'version', None)) != tuple(agent):
                raise AcpError('identity', 'the agent is not the expected one')
        if steering_supported(initialized):
            steerable.append(True)
        if auth_method:
            offered = [getattr(method, 'id', None) for method in getattr(initialized, 'auth_methods', None) or ()]
            if auth_method not in offered:
                raise AcpError('auth', 'the agent does not offer this sign-in method')
            await connection.authenticate(method_id=auth_method)
        session = await connection.new_session(cwd=str(cwd), mcp_servers=[
            schema.McpServerStdio(name=server.name, command=server.command, args=list(server.args),
                                  env=[schema.EnvVariable(name=name, value=value) for name, value in server.env])
            for server in servers], **dict(session_meta or {}))
        sessions.append(session.session_id)
        if stopped is not None and stopped():
            raise AcpError('stopped')  # stopped during setup: no prompt is sent
        await configure()
        if stopped is not None and stopped():
            raise AcpError('stopped')
        result = await ask(prompt)
        told = 0
        for _ in range(REFUSAL_FOLLOW_UPS):
            answered = len(turn.decisions)
            refused = bool(turn.decisions) and not turn.decisions[-1]['allowed']
            # One follow-up per refusal: a turn cancelled again with no new request ends here.
            if getattr(result, 'stop_reason', None) != 'cancelled' or not refused or told == answered:
                break
            told = answered
            if stopped is not None and stopped():
                raise AcpError('stopped')  # a stopped turn starts no further agent work
            if client.mode_left:
                raise AcpError('mode', 'the session left its permission mode')
            result = await ask(REFUSAL_TEXT)
        return result

    async def end_session():
        if sessions:
            try:
                await asyncio.wait_for(connection.cancel(session_id=sessions[0]), 2)
            except Exception:
                pass

    # The owner's stop is watched for the whole turn, setup included, and wins a tie with a result.
    watcher = asyncio.ensure_future(_watch_stop(stopped)) if stopped is not None else None
    silence = asyncio.ensure_future(_watch_silence(client, idle_timeout)) if idle_timeout else None
    moved = asyncio.ensure_future(_watch_mode(client)) if mode is not None else None
    talking = asyncio.ensure_future(converse())
    try:
        done, _pending = await asyncio.wait({talking, *(task for task in (watcher, silence, moved) if task)},
                                            timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        # Asked once more here: a stop set while the result was arriving is still a stop,
        # whether or not the poll had come round to it.
        if (watcher is not None and watcher.done()) or (stopped is not None and stopped()):
            ended.append('stopped')
            await end_session()
            raise AcpError('stopped')
        if client.mode_left:
            # #1475: the session left the permission mode it was confirmed in; its result is not used.
            ended.append('mode')
            await end_session()
            raise AcpError('mode', 'the session left its permission mode')
        if talking not in done:
            # Nothing heard from the agent for ``idle_timeout``, or the turn's whole time is up.
            code = 'idle' if silence is not None and silence.done() else 'timeout'
            ended.append(code)
            await end_session()
            raise AcpError(code)
        try:
            result = talking.result()
        except AcpError:
            raise
        except acp.RequestError as exc:
            raise _agent_error(exc) from None
        except (ConnectionError, EOFError, OSError) as exc:
            raise AcpError('closed', type(exc).__name__) from None
        turn.stop_reason = getattr(result, 'stop_reason', None) or ''
        meta = getattr(result, 'field_meta', None)
        turn.meta = dict(meta) if isinstance(meta, dict) else {}
        usage = getattr(result, 'usage', None)
        if usage is not None and callable(getattr(usage, 'model_dump', None)):
            turn.usage = {key: value for key, value in usage.model_dump(by_alias=True, exclude_none=True).items()
                          if not key.startswith('_')}
        finished = True
        return turn
    except AcpError as exc:
        exc.prompted, exc.auth = bool(prompted), turn.auth
        raise
    finally:
        for task in (talking, watcher, silence, moved):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(talking, *(task for task in (watcher, silence, moved) if task), return_exceptions=True)
        # #1774: a steer the turn did not take goes back to the caller.
        await asyncio.to_thread(_release_steers, steers, held)
        try:
            await asyncio.wait_for(connection.close(), EXIT_GRACE_SECONDS)
        except Exception:
            pass
        await _end_tree(process, graceful=finished)


def run_turn(command, args=(), *, cwd, env, prompt, decide, servers=(), auth_method=None, timeout, stopped=None,
             session_meta=None, idle_timeout=None, on_tool=None, session_config=(), mode=None, agent=None,
             client_meta=None, steers=None):
    """Run one prompt turn with the agent started by ``command`` and return its ``Turn``.

    ``decide(call)`` receives ``{'title', 'kind', 'input'}`` for each permission
    request and returns True to allow that one call.  ``stopped`` is an optional
    ``() -> bool`` polled while the turn runs.  ``session_meta`` is the agent's
    own ``session/new`` ``_meta`` options, passed through as given.  ``idle_timeout``
    ends the turn as ``idle`` when the agent has sent nothing for that many seconds
    (time spent answering its own permission request does not count).  ``on_tool``
    is called with a copy of a tool call's row each time the agent reports on it,
    in the order the agent's messages arrive.  ``session_config`` is
    ``((config id, value), ...)`` set on the session before the prompt;
    ``mode`` the ``(config id, value)`` of the permission mode the session
    must be in, set after them and confirmed from the agent's answer (raises
    ``AcpError('mode')`` before any prompt when it is not, and ends the turn
    the same way when the session reports leaving it); ``agent`` the
    ``(name, version)`` the agent must report in ``initialize``
    (``AcpError('identity')`` otherwise); ``client_meta`` the ``_meta`` of the
    client capabilities sent in ``initialize`` (none when not given), passed
    through as given; ``steers`` a ``Steers`` whose owner messages reach the
    running prompt (#1774).  Raises ``AcpError`` when no
    result was produced.  Must not be called from a running event loop.
    """
    if not isinstance(prompt, str) or not prompt:
        raise ValueError('prompt')
    if not callable(decide):
        raise ValueError('decide')
    return asyncio.run(_run(command, tuple(args), cwd, env, prompt, tuple(servers), decide, auth_method, timeout, stopped,
                            session_meta, idle_timeout, on_tool, tuple(session_config), mode, agent, client_meta,
                            steers))


async def _identify(command, args, cwd, env, timeout, stopped):
    import acp
    if stopped is not None and stopped():
        raise AcpError('stopped')
    try:
        process = await asyncio.create_subprocess_exec(
            command, *args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(env), cwd=str(cwd), start_new_session=True, limit=STREAM_LIMIT_BYTES)
    except (OSError, ValueError) as exc:
        raise AcpError('unavailable', type(exc).__name__) from None
    client = _Client(lambda call: False, Turn(), lambda: True)
    connection = acp.connect_to_agent(client, process.stdin, process.stdout)
    _listen_for_auth_status(connection, client)
    asking = asyncio.ensure_future(connection.initialize(protocol_version=PROTOCOL_VERSION))
    watcher = asyncio.ensure_future(_watch_stop(stopped)) if stopped is not None else None
    finished = False
    try:
        done, _pending = await asyncio.wait({asking, *((watcher,) if watcher else ())}, timeout=timeout,
                                            return_when=asyncio.FIRST_COMPLETED)
        if (watcher is not None and watcher.done()) or (stopped is not None and stopped()):
            raise AcpError('stopped')
        if asking not in done:
            raise AcpError('timeout')
        try:
            initialized = asking.result()
        except acp.RequestError as exc:
            raise _agent_error(exc) from None
        except (ConnectionError, EOFError, OSError) as exc:
            raise AcpError('closed', type(exc).__name__) from None
        finished = True
        info = getattr(initialized, 'agent_info', None)
        return getattr(info, 'name', None), getattr(info, 'version', None)
    finally:
        for task in (asking, watcher):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(asking, *((watcher,) if watcher else ()), return_exceptions=True)
        try:
            await asyncio.wait_for(connection.close(), EXIT_GRACE_SECONDS)
        except Exception:
            pass
        await _end_tree(process, graceful=finished)


def identify(command, args=(), *, cwd, env, timeout=60, stopped=None):
    """The ``(name, version)`` an agent reports in ``initialize``: a health check that opens no session (#1475).

    No sign-in, no session and no prompt; the agent and everything it started end afterwards, at once
    when ``stopped()`` turns true while it answers (``AcpError('stopped')``).
    """
    return asyncio.run(_identify(command, tuple(args), cwd, env, timeout, stopped))
