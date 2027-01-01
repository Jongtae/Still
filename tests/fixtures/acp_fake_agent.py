"""A scripted Agent Client Protocol agent for tests (#1404): no model, no network.

argv: LOG_PATH [MODE].  Every observed fact is appended to LOG_PATH as one JSON line.
The prompt text chooses the behaviour: ``tool`` asks permission for one tool call,
``standing-only`` offers no per-call allow option, ``hang`` never answers, and
``stops-when-refused`` ends the turn as cancelled after a refusal, as some agents do,
and ``talks-briefly`` keeps writing for about two seconds.  A MODE starting with
``steer`` advertises the steering wire protocol (#1774): ``steer`` takes each steer
into the running turn, ``steer-idle`` answers ``promptRequired`` and ``steer-slow``
does not answer before the turn ends.
"""
import asyncio
import json
import subprocess
import sys

import acp
from acp import schema

LOG = sys.argv[1]
MODE = sys.argv[2] if len(sys.argv) > 2 else ''


def log(**row):
    with open(LOG, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(row) + '\n')


OPTIONS = {
    'tool': (('always-allow', 'allow_always'), ('allow-once', 'allow_once'), ('reject-once', 'reject_once')),
    'standing-only': (('always-allow', 'allow_always'), ('reject-always', 'reject_always')),
}


class Agent:
    def on_connect(self, connection):
        self.connection = connection

    async def initialize(self, protocol_version, client_capabilities=None, **_kwargs):
        capabilities = client_capabilities
        import os
        log(event='initialize', protocol=protocol_version,
            env=sorted(name for name in os.environ if name not in ('__CF_USER_TEXT_ENCODING', 'LC_CTYPE')),
            fs_read=bool(getattr(getattr(capabilities, 'fs', None), 'read_text_file', False)),
            fs_write=bool(getattr(getattr(capabilities, 'fs', None), 'write_text_file', False)),
            terminal=bool(getattr(capabilities, 'terminal', False)))
        if MODE == 'stalls-in-setup':
            await asyncio.sleep(3600)
        methods = [] if MODE == 'no-auth' else [schema.AuthMethodAgent(id='cached_token', name='cached token')]
        return schema.InitializeResponse(protocol_version=protocol_version, auth_methods=methods,
                                         field_meta={'steering': {'supported': True}} if MODE.startswith('steer') else None)

    async def ext_method(self, method, params):
        log(event='ext', method=method, params=params)
        if MODE == 'steer-slow':
            await asyncio.sleep(3600)
        if MODE == 'steer-idle':
            return {'outcome': 'promptRequired', 'reason': 'noRunningTurn'}
        return {'outcome': 'injected'}

    async def authenticate(self, method_id, **_kwargs):
        log(event='authenticate', method=method_id)
        return schema.AuthenticateResponse()

    async def new_session(self, cwd, mcp_servers=None, additional_directories=None, **kwargs):
        log(event='new_session', cwd=cwd, meta=kwargs, servers=[[server.name, server.command, list(server.args),
                                                     [[item.name, item.value] for item in server.env]]
                                                    for server in mcp_servers or ()])
        return schema.NewSessionResponse(session_id='session-1')

    async def prompt(self, session_id, prompt, **_kwargs):
        text = ' '.join(getattr(block, 'text', '') for block in prompt)
        log(event='prompt', text=text)
        if 'starts-a-child' in text:
            # A process of its own, as an MCP server or a shell command would be.
            child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
            log(event='child', pid=child.pid)
        if 'keeps-talking' in text:
            # A long turn that is not silent.
            for _ in range(20):
                await self.connection.session_update(session_id, schema.AgentMessageChunk(
                    session_update='agent_message_chunk', content=schema.TextContentBlock(type='text', text='.')))
                await asyncio.sleep(0.4)
        if 'talks-briefly' in text:
            for _ in range(6):
                await self.connection.session_update(session_id, schema.AgentMessageChunk(
                    session_update='agent_message_chunk', content=schema.TextContentBlock(type='text', text='.')))
                await asyncio.sleep(0.4)
        if 'hang' in text:
            await asyncio.sleep(3600)
        if 'balance-exhausted' in text:
            # The JSON-RPC error Grok Build 1.0.92 sends when its usage balance is spent (#1421).
            raise acp.RequestError(-32603, 'Internal error', {
                'message': 'API error (status 402 Payment Required): Grok Build usage balance exhausted',
                'http_status': 402})
        if 'plain-error' in text:
            raise acp.RequestError(-32603, 'Internal error')
        if text.startswith('The tool call you just made was refused'):
            if MODE == 'always-cancels':
                return schema.PromptResponse(stop_reason='cancelled')
            await self.connection.session_update(session_id, schema.AgentMessageChunk(
                session_update='agent_message_chunk', content=schema.TextContentBlock(type='text', text=' continued')))
            return schema.PromptResponse(stop_reason='end_turn', field_meta={'modelId': 'fake-model'})
        await self.connection.session_update(session_id, schema.AgentMessageChunk(
            session_update='agent_message_chunk', content=schema.TextContentBlock(type='text', text='working. ')))
        if text.startswith('messages:'):
            # Each ``id=text`` is one chunk; an empty id names no message.
            for part in text[len('messages:'):].split('|'):
                message, _, said = part.partition('=')
                await self.connection.session_update(session_id, schema.AgentMessageChunk(
                    session_update='agent_message_chunk', content=schema.TextContentBlock(type='text', text=said),
                    **({'message_id': message} if message else {})))
            return schema.PromptResponse(stop_reason='end_turn')
        kind = next((name for name in OPTIONS if name in text), None)
        if kind:
            call = schema.ToolCallUpdate(tool_call_id='call-1', title='probe__write', kind='other',
                                         raw_input={'path': 'note.txt', 'text': 'hi'})
            await self.connection.session_update(session_id, schema.ToolCallStart(
                session_update='tool_call', tool_call_id='call-1', title='probe__write', status='pending'))
            answer = await self.connection.request_permission(session_id, call, [
                schema.PermissionOption(option_id=option, name=option, kind=option_kind) for option, option_kind in OPTIONS[kind]])
            outcome = answer.outcome
            selected = getattr(outcome, 'option_id', None)
            log(event='permission', outcome=outcome.outcome, option=selected)
            ran = selected in ('allow-once', 'always-allow')
            if ran:
                log(event='tool_ran')
            await self.connection.session_update(session_id, schema.ToolCallProgress(
                session_update='tool_call_update', tool_call_id='call-1', status='completed' if ran else 'failed'))
            await self.connection.session_update(session_id, schema.AgentMessageChunk(
                session_update='agent_message_chunk', content=schema.TextContentBlock(type='text', text='ran' if ran else 'refused')))
            if not ran and 'stops-when-refused' in text:
                return schema.PromptResponse(stop_reason='cancelled')
        else:
            await self.connection.session_update(session_id, schema.AgentMessageChunk(
                session_update='agent_message_chunk', content=schema.TextContentBlock(type='text', text='done')))
            log(event='answering')  # the last thing before the result is returned
        return schema.PromptResponse(stop_reason='end_turn', field_meta={'modelId': 'fake-model', 'usage': {'inputTokens': 3}})

    async def cancel(self, session_id, **_kwargs):
        log(event='cancel')


if __name__ == '__main__':
    asyncio.run(acp.run_agent(Agent()))
