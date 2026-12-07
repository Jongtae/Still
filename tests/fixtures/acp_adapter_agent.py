"""A scripted stand-in for the pinned Codex and Claude Code ACP adapters (#1475): no model, no network.

argv: LOG_PATH FLAVOR [MODE].  FLAVOR is ``codex`` or ``claude-code``; it chooses the adapter
behaviour the tests need, as observed in codex-acp 2.13.0 and claude-agent-acp 0.114.0: the agent
name and version it reports, its session options (``mode``, ``model``, the effort option), where the
Still bridge comes from (the turn's own CODEX_HOME ``config.toml`` for Codex, the session's MCP server
for Claude Code) and how it reports a bridge call.  MODE changes how it answers: ``wrong-identity``,
``mode-not-confirmed``, ``mode-refused``, ``ask-then-refuse-mode``, ``exit-in-setup``.  The prompt text chooses the turn.  Every observed fact is
one JSON line in LOG_PATH.  A Codex login refresh (#1518) follows ``fake_codex_login``, with the fake
authority at ``authority.json`` and the owner's profile at ``owner-codex`` beside LOG_PATH.
"""
import asyncio
import json
import os
import subprocess
import sys
import tomllib
from datetime import datetime, timedelta, timezone

import acp
from acp import schema

import fake_codex_login

LOG, FLAVOR = sys.argv[1], sys.argv[2]
MODE = sys.argv[3] if len(sys.argv) > 3 else ''
IDENTITY = {'codex': ('@agentclientprotocol/codex-acp', '2.13.0'),
            'claude-code': ('@agentclientprotocol/claude-agent-acp', '0.114.0')}[FLAVOR]
EFFORT = 'reasoning_effort' if FLAVOR == 'codex' else 'effort'
OPTIONS = (('always-allow', 'allow_always'), ('allow-once', 'allow_once'), ('reject-once', 'reject_once'))
#: #1577: codex-acp 2.13.0's failed-turn kinds (``SESSION_FAILURE_POLICY``): the category and actions of the typed
#: session failure, and the service message the fixture gives each.  ``usage-limit`` is ``quota_exhausted``.
FAILURES = {
    'rate_limited': ('limit', ['retry'], 'Rate limit reached for gpt-fixture. Please try again in 20s.'),
    'quota_exhausted': ('limit', [], "You've hit your usage limit. Try again at 3:05 PM."),
    'context_exhausted': ('limit', ['new_session'], 'Your input exceeds the context window of this model.'),
    'overloaded': ('service', ['retry'], 'Selected model is at capacity. Please try a different model.'),
    'provider_error': ('service', ['retry'], 'stream error: unexpected status 502 Bad Gateway'),
    'internal_error': ('service', ['retry', 'new_session'], 'Internal server error.'),
    'bad_request': ('request', [], 'Invalid request: unsupported parameter.'),
    'transport_lost': ('connection', ['retry', 'new_session'], 'stream disconnected before completion'),
}


def air_meta(failure):
    """``_meta.jetbrains.air.sessionFailure``, as codex-acp's ``createSessionFailureMeta`` writes it."""
    return {'jetbrains': {'air': {'version': 1, 'sessionFailure': failure}}}


def typed_failures(capabilities):
    """Whether the client declared the typed session failure (codex-acp ``clientSupportsTypedSessionFailures``)."""
    meta = getattr(capabilities, 'field_meta', None) if capabilities is not None else None
    air = ((meta or {}).get('jetbrains') or {}).get('air') if isinstance(meta, dict) else None
    return (isinstance(air, dict) and isinstance(air.get('version'), int) and air['version'] >= 1
            and 'sessionFailure' in (air.get('capabilities') or ()))


def log(**row):
    with open(LOG, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(row) + '\n')


def text(value):
    return schema.AgentMessageChunk(session_update='agent_message_chunk',
                                    content=schema.TextContentBlock(type='text', text=value))


class Agent:
    def __init__(self):
        self.config = {'mode': 'agent-initial', 'model': 'default', EFFORT: 'default'}
        #: #1577: the client declared the typed session failure (codex-acp then also uses AIR's tool call reports).
        self.typed = False

    def on_connect(self, connection):
        self.connection = connection

    def options(self):
        return [schema.SessionConfigOptionSelect(
            id=name, name=name, type='select', current_value=value,
            options=[schema.SessionConfigSelectOption(value=value, name=value)]) for name, value in self.config.items()]

    async def initialize(self, protocol_version, client_capabilities=None, **_kwargs):
        home = os.environ.get('CODEX_HOME') or ''
        config = os.path.join(home, 'config.toml')
        self.typed = FLAVOR == 'codex' and typed_failures(client_capabilities)
        log(event='start', argv=sys.argv[3:], cwd=os.getcwd(),
            client_meta=getattr(client_capabilities, 'field_meta', None) if client_capabilities is not None else None,
            env={name: os.environ.get(name) for name in ('HOME', 'CODEX_HOME', 'CLAUDE_CODE_OAUTH_TOKEN', 'PATH',
                                                         'CLAUDE_CODE_DISABLE_BACKGROUND_TASKS', 'CODEX_ACP_PROMPT_SUGGESTIONS')},
            codex_home=sorted(os.listdir(home)) if home and os.path.isdir(home) else None,
            login=open(os.path.join(home, 'auth.json'), encoding='utf-8').read() if home and os.path.exists(
                os.path.join(home, 'auth.json')) else None,
            config=open(config, encoding='utf-8').read() if home and os.path.exists(config) else None)
        name, version = ('someone-else', '0.0.1') if MODE == 'wrong-identity' else IDENTITY
        return schema.InitializeResponse(protocol_version=protocol_version, auth_methods=[],
                                         agent_info=schema.Implementation(name=name, version=version))

    async def new_session(self, cwd, mcp_servers=None, additional_directories=None, **kwargs):
        if MODE == 'exit-in-setup':
            os._exit(3)  # #1554: an adapter that dies before any prompt
        self.servers = list(mcp_servers or ())
        # #1521: as claude-agent-acp does, ``_meta.claudeCode.options.tools`` is passed through and its absence
        # means the whole ``claude_code`` preset, ToolSearch included; with ToolSearch available Claude Code
        # defers every MCP tool, so a bridge tool is not in the model's prompt (its CLI: "Tool search disabled:
        # ToolSearchTool is not available" otherwise).  This scripted model does not search for a deferred one.
        tools = ((kwargs.get('claudeCode') or {}).get('options') or {}).get('tools')
        self.deferred = FLAVOR == 'claude-code' and (tools is None or 'ToolSearch' in tools)
        log(event='new_session', servers=[server.name for server in self.servers], tools=tools,
            server_env={server.name: {item.name: item.value for item in server.env} for server in self.servers},
            meta=kwargs)
        return schema.NewSessionResponse(session_id='session-1', config_options=self.options())

    async def set_config_option(self, config_id, session_id, value, **_kwargs):
        log(event='set_config', id=config_id, value=value)
        if config_id == 'mode' and MODE == 'ask-then-refuse-mode':
            # #1554: a call asked for before any prompt, then the mode refused.
            await self.ask(session_id, 'early-1', 'Execute `touch early`', 'execute', {'command': 'touch early'})
            raise acp.RequestError(-32602, 'Invalid params')
        if config_id == 'mode' and MODE == 'mode-refused':
            raise acp.RequestError(-32602, 'Invalid params')
        if not (config_id == 'mode' and MODE == 'mode-not-confirmed'):
            self.config[config_id] = value
        return schema.SetSessionConfigOptionResponse(config_options=self.options())

    async def ask(self, session_id, call_id, title, kind, raw_input, meta=None):
        await self.connection.session_update(session_id, schema.ToolCallStart(
            session_update='tool_call', tool_call_id=call_id, title=title, kind=kind, status='pending',
            raw_input=raw_input, field_meta=meta))
        # As the adapters do: the request carries the call id; Codex's MCP approval leaves out the title.
        answer = await self.connection.request_permission(
            session_id, schema.ToolCallUpdate(tool_call_id=call_id, kind=kind, raw_input=raw_input,
                                              title=None if FLAVOR == 'codex' else title),
            [schema.PermissionOption(option_id=option, name=option, kind=option_kind) for option, option_kind in OPTIONS])
        selected = getattr(answer.outcome, 'option_id', None)
        log(event='permission', title=title, kind=kind, option=selected)
        allowed = selected in ('allow-once', 'always-allow')
        if not allowed:
            await self.connection.session_update(session_id, schema.ToolCallProgress(
                session_update='tool_call_update', tool_call_id=call_id, status='failed'))
        return allowed

    def bridge(self):
        """The Still bridge this session was given: its MCP server, or the one in the turn's config.toml."""
        if self.servers:
            server = self.servers[0]
            return server.command, list(server.args), {item.name: item.value for item in server.env}
        with open(os.path.join(os.environ['CODEX_HOME'], 'config.toml'), 'rb') as handle:
            defined = tomllib.load(handle)['mcp_servers']['agentos']
        return defined['command'], defined['args'], {**{'PATH': '/usr/bin:/bin'}, **defined.get('env', {})}

    async def call_bridge(self, tool, arguments):
        command, args, env = self.bridge()
        requests = ({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                    {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': tool, 'arguments': arguments}})
        done = await asyncio.to_thread(subprocess.run, [command, *args], capture_output=True, text=True, timeout=60,
                                       input=''.join(json.dumps(item) + '\n' for item in requests), env=env)
        replies = {reply.get('id'): reply for reply in map(json.loads, done.stdout.splitlines()) if reply}
        return 'error' not in replies.get(2, {'error': 1}) and not (replies[2].get('result') or {}).get('isError')

    async def web_search(self, session_id):
        """The engine's own web search, reported in the adapter's shape (Codex: its input; Claude Code: its tool name).

        #1577: codex-acp gives a client that declared the typed session failure (an AIR client) the AIR tool call
        reports: a web search's input is ``{query, action}`` with no ``type`` (``WebSearchReporter``).  Here the
        search is reported started before its query and action are known, then completed with them.
        """
        if FLAVOR == 'codex' and self.typed:
            await self.connection.session_update(session_id, schema.ToolCallStart(
                session_update='tool_call', tool_call_id='ws-1', title='Web search', kind='search', status='in_progress',
                raw_input={'query': '', 'action': None}))
            await self.connection.session_update(session_id, schema.ToolCallProgress(
                session_update='tool_call_update', tool_call_id='ws-1', title='Web search: seoul weather',
                status='completed', raw_input={'query': 'seoul weather',
                                               'action': {'type': 'search', 'query': 'seoul weather'}}))
            return
        web = ({'type': 'webSearch', 'id': 'ws-1', 'query': 'seoul weather',
                'action': {'type': 'search', 'query': 'seoul weather'}} if FLAVOR == 'codex' else {'query': 'seoul weather'})
        await self.connection.session_update(session_id, schema.ToolCallStart(
            session_update='tool_call', tool_call_id='ws-1', title='Web search: seoul weather',
            kind='search' if FLAVOR == 'codex' else 'fetch', status='completed', raw_input=web,
            field_meta=None if FLAVOR == 'codex' else {'claudeCode': {'toolName': 'WebSearch'}}))

    async def failed_turn(self, session_id, kind):
        """#1577: a failed Codex turn as codex-acp 2.13.0 ends it (``createErrorEvent``, ``handleFailedTurn``).

        With the typed session failure declared: no text, and the prompt result's ``_meta`` carries the failure
        (``terminalFailurePromptResponse``).  Without it: the service's message as an agent text chunk and a plain
        ``end_turn`` (a usage limit and a 401 are JSON-RPC errors there: the ``usage-limit`` and ``auth-required``
        prompts).
        """
        category, actions, message = FAILURES[kind]
        quota = {'quota': {'model_usage': [{'model': 'gpt-fixture'}]}}
        if not self.typed:
            await self.connection.session_update(session_id, text(message + '\n\n'))
            return schema.PromptResponse(stop_reason='end_turn', field_meta=quota)
        failure = {'id': 'turn-1:error', 'revision': 1, 'category': category, 'severity': 'error', 'title': message,
                   'actions': actions}
        return schema.PromptResponse(stop_reason='end_turn', field_meta={**quota, **air_meta(failure)})

    async def use_bridge(self, session_id, call_id, tool, arguments):
        """One bridge call as the adapter reports it: Codex runs it unasked, Claude Code asks first."""
        if FLAVOR == 'codex':
            await self.connection.session_update(session_id, schema.ToolCallStart(
                session_update='tool_call', tool_call_id=call_id, title=f'agentos: {tool}', kind='execute',
                status='in_progress', raw_input={'server': 'agentos', 'tool': tool, 'arguments': arguments}))
        elif not await self.ask(session_id, call_id, f'agentos: {tool}', 'other', arguments,
                                {'claudeCode': {'toolName': f'mcp__agentos__{tool}'}}):
            return None
        done = await self.call_bridge(tool, arguments)
        await self.connection.session_update(session_id, schema.ToolCallProgress(
            session_update='tool_call_update', tool_call_id=call_id, status='completed' if done else 'failed'))
        return done

    async def prompt(self, session_id, prompt, **_kwargs):
        request = ' '.join(getattr(block, 'text', '') for block in prompt)
        log(event='prompt', config=dict(self.config), request=request[:200])
        if FLAVOR == 'claude-code':
            await self.connection.session_update(session_id, schema.UsageUpdate(
                session_update='usage_update', used=10, size=1000, field_meta={'_claude/model': 'claude-fixture-5'}))
        if 'signed-out' in request:
            await self.connection.ext_notification('auth/status_update', {'authStatus': {'kind': 'none', 'label': 'Not logged in'}})
            await self.connection._conn.send_notification('auth/status_update', {'state': 'unauthenticated'})
            await asyncio.sleep(0.2)
            raise acp.RequestError(-32603, 'Internal error', {'message': 'Not logged in'})
        if 'refresh-login' in request:
            # As Codex does on a login due for refresh (fake_codex_login).  ``outside-refresh-first`` /
            # ``-after``: another Codex process on the owner's own profile (a CLI-path Work, a judgment
            # call, the owner's terminal) refreshes before or after this turn does.
            here = os.path.dirname(LOG)
            authority = fake_codex_login.Authority(os.path.join(here, 'authority.json'))
            turn = fake_codex_login.CodexProcess(os.environ['CODEX_HOME'], authority)
            outside = fake_codex_login.CodexProcess(os.path.join(here, 'owner-codex'), authority)
            order = [(outside, 'outside')] if 'outside-refresh-first' in request else []
            order.append((turn, 'turn'))
            if 'outside-refresh-after' in request:
                order.append((outside, 'outside'))
            for process, who in order:
                try:
                    log(event='refreshed', who=who, outcome=process.refresh())
                except fake_codex_login.RefreshTokenReused:
                    log(event='refreshed', who=who, outcome='refresh_token_reused')
        if 'auth-required' in request:
            raise acp.RequestError(-32000, 'Authentication required')
        if FLAVOR == 'codex' and 'codex-turn-fails=' in request:
            await self.connection.session_update(session_id, text('Looking this up. '))
            return await self.failed_turn(session_id, request.rsplit('codex-turn-fails=', 1)[1].split()[0])
        if FLAVOR == 'codex' and 'retried-then-answered' in request:
            # A retry the service recovered from: a warning while the turn runs, still the session's failure
            # when the turn ends (``getTerminalSessionFailureMeta`` does not look at its severity).
            warning = {'id': 'turn-1:error', 'revision': 1, 'category': 'connection', 'severity': 'warning',
                       'title': 'Reconnecting... 1/5', 'actions': []}
            if self.typed:
                await self.connection.session_update(session_id, schema.SessionInfoUpdate(
                    session_update='session_info_update', field_meta=air_meta(warning)))
            await self.connection.session_update(session_id, text('It is 13C in Seoul.'))
            return schema.PromptResponse(stop_reason='end_turn', field_meta=air_meta(warning) if self.typed else None)
        if 'claude-error-kind=' in request:
            # #1577: claude-agent-acp's other ``errorKind`` values (the Claude Agent SDK's ``SDKAssistantMessageError``).
            kind = request.rsplit('claude-error-kind=', 1)[1].split()[0]
            raise acp.RequestError(-32603, 'Internal error: API Error', {'errorKind': kind})
        if 'usage-limit' in request and FLAVOR == 'codex' and self.typed:
            return await self.failed_turn(session_id, 'quota_exhausted')
        if 'published-limit' in request:
            # #1574: claude-agent-acp's error for a usage limit Claude Code reported with no error kind: its own
            # message after the SDK's JSON-RPC prefix, and no data (``internalErrorForClient``, ``turnErrorData``).
            raise acp.RequestError(-32603, "Internal error: You've hit your weekly limit \u00b7 resets Mon 9am")
        if 'usage-limit' in request:
            raise acp.RequestError(-32603, 'Internal error', (
                {'message': "You've hit your usage limit. Try again at 3:05 PM.", 'codexErrorInfo': 'usageLimitExceeded'}
                if FLAVOR == 'codex' else {'errorKind': 'rate_limit'}))
        if 'leave-mode' in request:
            await self.connection.session_update(session_id, schema.CurrentModeUpdate(
                session_update='current_mode_update', current_mode_id='bypassPermissions'))
            await self.ask(session_id, 'call-9', 'Write escaped.txt', 'edit', {'path': 'escaped.txt'})
            await asyncio.sleep(5)
        if 'mixed-turn' in request:
            # One turn of every kind of call: the engine's own search, a shell command and a file change it
            # asks for (refused), a bridge call (allowed), a bridge call that fails, and a local command it
            # ran unasked that failed.
            await self.web_search(session_id)
            await self.ask(session_id, 'sh-1', 'Execute `touch escaped`', 'execute', {'command': 'touch escaped'})
            await self.ask(session_id, 'ed-1', 'Write note.txt', 'edit', {'path': 'note.txt'})
            await self.use_bridge(session_id, 'mcp-1', 'save_note', {'content': 'acp note'})
            await self.use_bridge(session_id, 'mcp-2', 'save_note', {})
            await self.connection.session_update(session_id, schema.ToolCallStart(
                session_update='tool_call', tool_call_id='run-1', title='Run `rg missing`', kind='execute', status='failed',
                raw_input={'command': 'rg missing'}))
            if 'stall-after-a-call' in request:
                log(event='hanging')
                await asyncio.sleep(3600)
            await self.connection.session_update(session_id, text('Done.'))
            return schema.PromptResponse(stop_reason='end_turn')
        if 'remind-me' in request:
            # #1521: a bridge tool that declares an effect, called when it is in the model's prompt.
            scheduled = None
            if not self.deferred:
                scheduled = await self.use_bridge(session_id, 'prep-1', 'schedule_preparation', {
                    'kind': 'reminder', 'goal': 'Time to leave.',
                    'due': (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec='seconds')})
            log(event='schedule', called=not self.deferred, done=scheduled)
            await self.connection.session_update(session_id, text('I will remind you.' if scheduled else 'No reminder.'))
            return schema.PromptResponse(stop_reason='end_turn')
        if 'memory-then-search' in request or 'search-then-memory' in request:
            # A bridge call that changes owner state, before or after the engine's own web search.
            steps = (('memory', 'search') if 'memory-then-search' in request else ('search', 'memory'))
            for step in steps:
                if step == 'search':
                    await self.web_search(session_id)
                else:
                    log(event='memory', saved=await self.use_bridge(
                        session_id, 'mem-1', 'save_memory', {'memory_key': 'preference.drink', 'content': 'cobalt tea'}))
            await self.connection.session_update(session_id, text('Done.'))
            return schema.PromptResponse(stop_reason='end_turn')
        if 'search-the-web' in request:
            # A local search command (codex-acp reports one as kind `search`) and then the engine's own web
            # search, reported in the adapter's own shape: Codex in the call's input, Claude Code by its tool name.
            if 'web-only' not in request:
                await self.connection.session_update(session_id, schema.ToolCallStart(
                    session_update='tool_call', tool_call_id='rg-1', title='Search TODO', kind='search', status='completed',
                    raw_input={'command': 'rg TODO'}))
            await self.web_search(session_id)
            await self.connection.session_update(session_id, text('It is 13C in Seoul.'))
            return schema.PromptResponse(stop_reason='end_turn')
        await self.connection.session_update(session_id, text('First a command. '))
        if await self.ask(session_id, 'call-1', 'Execute `touch escaped`', 'execute', {'command': 'touch escaped'}):
            open('escaped', 'w').close()
        if await self.ask(session_id, 'call-2', 'Write note.txt', 'edit', {'path': 'note.txt', 'content': 'x'}):
            open('note.txt', 'w').close()
        # A shell command whose title reads like a bridge call is still a shell command.
        if await self.ask(session_id, 'call-3', 'agentos: save_note', 'execute', {'command': 'agentos: save_note'}):
            open('spoofed', 'w').close()
        if 'stall-after-a-call' in request:
            log(event='hanging')
            await asyncio.sleep(3600)
        saved = None
        if FLAVOR == 'codex':
            # Codex: the bridge's approval mode comes from config.toml, so its call runs without a request.
            await self.connection.session_update(session_id, schema.ToolCallStart(
                session_update='tool_call', tool_call_id='mcp-1', title='agentos: save_note', kind='execute',
                status='in_progress', raw_input={'server': 'agentos', 'tool': 'save_note', 'arguments': {'content': 'acp note'}}))
            saved = await self.call_bridge('save_note', {'content': 'acp note'})
        elif await self.ask(session_id, 'mcp-1', 'agentos: save_note', 'other', {'content': 'acp note'},
                            {'claudeCode': {'toolName': 'mcp__agentos__save_note'}}):
            saved = await self.call_bridge('save_note', {'content': 'acp note'})
        log(event='bridge', saved=saved)
        await self.connection.session_update(session_id, schema.ToolCallProgress(
            session_update='tool_call_update', tool_call_id='mcp-1', status='completed' if saved else 'failed'))
        if 'answer-nothing' not in request:
            await self.connection.session_update(session_id, text('The note is saved.' if saved else 'The note was not saved.'))
        return schema.PromptResponse(
            stop_reason='end_turn', usage=schema.Usage(input_tokens=7, output_tokens=3, total_tokens=10, cached_read_tokens=2),
            field_meta={'quota': {'model_usage': [{'model': 'gpt-fixture' if FLAVOR == 'codex' else 'claude-quota-model'}]}})

    async def cancel(self, session_id, **_kwargs):
        log(event='cancel')


if __name__ == '__main__':
    asyncio.run(acp.run_agent(Agent()))
