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
  ask this process for neither;
* an agent that ends its turn as ``cancelled`` right after a refused call is
  told once per refusal, up to ``REFUSAL_FOLLOW_UPS`` times, that the call did
  not run, so one refused call does not cost the owner the whole answer;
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
#: How many times one turn tells the agent that a refused call did not run.
REFUSAL_FOLLOW_UPS = 3
#: What the agent is told then.  It names no tool: the agent knows which call it made.
REFUSAL_TEXT = ('The tool call you just made was refused and did not run. Do not make that call again. '
                'Continue with the tools that are allowed, or answer with what you have.')


class AcpError(RuntimeError):
    """A turn that did not produce a result; ``code`` says why, without agent output.

    For ``agent_error``, ``status`` is the HTTP status the agent reported in its JSON-RPC
    error ``data`` (``http_status``) and ``detail`` its own error text, so the caller can
    classify it as it classifies a CLI's failure (#1421).
    """

    def __init__(self, code, message='', *, status=None, detail=''):
        super().__init__(message or code)
        self.code = code
        self.status = status
        self.detail = detail


def _agent_error(exc):
    """The ``AcpError`` for an agent's JSON-RPC error, keeping its structured status and text."""
    data = getattr(exc, 'data', None)
    data = data if isinstance(data, dict) else {}
    status = data.get('http_status')
    status = status if isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599 else None
    detail = data.get('message') if isinstance(data.get('message'), str) else ''
    if not detail and isinstance(getattr(exc, 'data', None), str):
        detail = exc.data
    return AcpError('agent_error', str(getattr(exc, 'code', '') or ''), status=status,
                    detail=(detail or str(exc) or '')[:2000])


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
    #: The text the agent wrote after its last tool activity: its answer, without the narration between calls.
    answer: str = ''
    stop_reason: str = ''
    #: The agent's own result metadata (model, usage), as it reported it.
    meta: dict = field(default_factory=dict)
    #: ``{'id', 'title', 'status', 'kind', 'output'}`` per tool call the agent reported, in order:
    #: ``kind`` is the protocol's tool kind (``search``, ``fetch``, ``execute``, ...) and ``output``
    #: the agent's own raw result for the call, when it reported one.
    tool_calls: list = field(default_factory=list)
    #: ``{'title', 'input', 'allowed', 'selected'}`` per permission request, in order.
    decisions: list = field(default_factory=list)


def _option(options, kind):
    return next((option for option in options if getattr(option, 'kind', None) == kind), None)


class _Client:
    """The client half of the connection: per-call decisions and the turn's observed events."""

    def __init__(self, decide, turn, over, on_tool=None):
        self._decide, self._turn, self._calls, self._over = decide, turn, {}, over
        self._on_tool = on_tool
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
        call = {'title': getattr(tool_call, 'title', None) or '', 'kind': getattr(tool_call, 'kind', None) or '',
                'input': getattr(tool_call, 'raw_input', None)}
        self.answering += 1
        try:
            # An answer that arrives after the turn ended (its time ran out, or the owner stopped
            # it) grants nothing.
            allowed = await self._decision(call) and not self._over()
        finally:
            self.answering -= 1
            self._touch()
        chosen = _option(options or (), ALLOW_ONCE if allowed else REJECT_ONCE)
        self._turn.decisions.append({'title': call['title'], 'input': call['input'], 'allowed': allowed and chosen is not None,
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
            if self._on_tool is not None:
                try:
                    self._on_tool(dict(row))
                except Exception:
                    pass  # an observer never ends the turn

    async def ext_notification(self, method, params):
        self._touch()
        return None  # vendor notifications carry nothing this client acts on, but they are a sign of life

    async def ext_method(self, method, params):
        self._touch()
        return {}


async def _watch_stop(stopped):
    while not stopped():
        await asyncio.sleep(STOP_POLL_SECONDS)


async def _watch_silence(client, limit):
    while client.silent_for() <= limit:
        await asyncio.sleep(min(1.0, max(0.05, limit / 4)))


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
               idle_timeout, on_tool):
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
    sessions = []
    finished = False

    async def ask(text):
        return await connection.prompt(session_id=sessions[0], prompt=[schema.TextContentBlock(type='text', text=text)])

    async def converse():
        initialized = await connection.initialize(protocol_version=PROTOCOL_VERSION)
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
    talking = asyncio.ensure_future(converse())
    try:
        done, _pending = await asyncio.wait({talking, *(task for task in (watcher, silence) if task)}, timeout=timeout,
                                            return_when=asyncio.FIRST_COMPLETED)
        # Asked once more here: a stop set while the result was arriving is still a stop,
        # whether or not the poll had come round to it.
        if (watcher is not None and watcher.done()) or (stopped is not None and stopped()):
            ended.append('stopped')
            await end_session()
            raise AcpError('stopped')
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
        finished = True
        return turn
    finally:
        for task in (talking, watcher, silence):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(talking, *(task for task in (watcher, silence) if task), return_exceptions=True)
        try:
            await asyncio.wait_for(connection.close(), EXIT_GRACE_SECONDS)
        except Exception:
            pass
        await _end_tree(process, graceful=finished)


def run_turn(command, args=(), *, cwd, env, prompt, decide, servers=(), auth_method=None, timeout, stopped=None,
             session_meta=None, idle_timeout=None, on_tool=None):
    """Run one prompt turn with the agent started by ``command`` and return its ``Turn``.

    ``decide(call)`` receives ``{'title', 'kind', 'input'}`` for each permission
    request and returns True to allow that one call.  ``stopped`` is an optional
    ``() -> bool`` polled while the turn runs.  ``session_meta`` is the agent's
    own ``session/new`` ``_meta`` options, passed through as given.  ``idle_timeout``
    ends the turn as ``idle`` when the agent has sent nothing for that many seconds
    (time spent answering its own permission request does not count).  ``on_tool``
    is called with a copy of a tool call's row each time the agent reports on it,
    in the order the agent's messages arrive.  Raises
    ``AcpError`` when no result was produced.  Must not be called from a
    running event loop.
    """
    if not isinstance(prompt, str) or not prompt:
        raise ValueError('prompt')
    if not callable(decide):
        raise ValueError('decide')
    return asyncio.run(_run(command, tuple(args), cwd, env, prompt, tuple(servers), decide, auth_method, timeout, stopped,
                            session_meta, idle_timeout, on_tool))
