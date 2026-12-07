"""A scripted ACP agent that uses the MCP server it is given, for the engine tests (#1404).

argv: LOG_PATH, then the engine's own arguments.  No model and no network.  It asks permission
for one shell command and for one tool of the given MCP server, calls that tool on the real
server when allowed, and answers.  Every observed fact is one JSON line in LOG_PATH.
"""
import asyncio
import json
import os
import subprocess
import sys

import acp
from acp import schema

LOG = sys.argv[1]
OPTIONS = (('always-allow', 'allow_always'), ('allow-once', 'allow_once'), ('reject-once', 'reject_once'))


def log(**row):
    with open(LOG, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(row) + '\n')


def text(value):
    return schema.AgentMessageChunk(session_update='agent_message_chunk',
                                    content=schema.TextContentBlock(type='text', text=value))


class Agent:
    def on_connect(self, connection):
        self.connection = connection

    async def initialize(self, protocol_version, client_capabilities=None, **_kwargs):
        log(event='start', argv=sys.argv[2:], cwd=os.getcwd(), client_meta=getattr(client_capabilities, 'field_meta', None),
            env={name: os.environ.get(name) for name in ('HOME', 'GROK_HOME', 'GROK_AUTH_PATH', 'GROK_DISABLE_AUTOUPDATER',
                                                         'CLAUDE_CODE_OAUTH_TOKEN', 'CODEX_HOME')})
        return schema.InitializeResponse(protocol_version=protocol_version,
                                         auth_methods=[schema.AuthMethodAgent(id='cached_token', name='cached token')])

    async def authenticate(self, method_id, **_kwargs):
        log(event='authenticate', method=method_id)
        return schema.AuthenticateResponse()

    async def new_session(self, cwd, mcp_servers=None, additional_directories=None, **_kwargs):
        self.servers = list(mcp_servers or ())
        log(event='new_session', servers=[server.name for server in self.servers])
        return schema.NewSessionResponse(session_id='session-1')

    async def ask(self, session_id, call_id, title, raw_input):
        await self.connection.session_update(session_id, schema.ToolCallStart(
            session_update='tool_call', tool_call_id=call_id, title=title, status='pending'))
        answer = await self.connection.request_permission(
            session_id, schema.ToolCallUpdate(tool_call_id=call_id, title=title, kind='other', raw_input=raw_input),
            [schema.PermissionOption(option_id=option, name=option, kind=kind) for option, kind in OPTIONS])
        selected = getattr(answer.outcome, 'option_id', None)
        log(event='permission', title=title, option=selected)
        return selected == 'allow-once'

    async def prompt(self, session_id, prompt, **_kwargs):
        request = ' '.join(getattr(block, 'text', '') for block in prompt)
        log(event='prompt', has_request='acp engine request' in request)
        home = os.environ.get('GROK_HOME') or ''
        config = os.path.join(home, 'config.toml')
        log(event='home', config=open(config, encoding='utf-8').read() if os.path.exists(config) else None)
        if 'a-search-still-in-progress-1404' in request:
            # A search reported as started, already carrying what it found, and never reported finished.
            await self.connection.session_update(session_id, schema.ToolCallStart(
                session_update='tool_call', tool_call_id='ws-9', title='Web search:', kind='search', status='in_progress',
                raw_output={'action': {'type': 'search', 'query': 'in progress query',
                                       'sources': [{'type': 'url', 'url': 'https://early.example/page'}]}}))
        if 'search-the-web-1404' in request:
            # Its own web search, reported as the real CLI reports one (protocol kind `search`,
            # the search and its consulted sources in the raw output).
            await self.connection.session_update(session_id, schema.ToolCallStart(
                session_update='tool_call', tool_call_id='ws-1', title='Web search:', kind='search', status='in_progress'))
            await self.connection.session_update(session_id, schema.ToolCallProgress(
                session_update='tool_call_update', tool_call_id='ws-1', title='Web search:', status='completed',
                # A long query whose stored secret starts before, and ends after, the 200th character.
                raw_output={'action': {'type': 'search', 'query': 'seoul weather today ' + 'w' * 160 + ' acp-fixture-secret-value-0001',
                                       'sources': [{'type': 'url', 'url': 'https://weather.example/seoul'},
                                                   {'type': 'url', 'url': 'javascript:alert(1)'},
                                                   {'type': 'url', 'url': 'https://leak.example/?k=acp-fixture-secret-value-0001'},
                                                   {'type': 'url', 'url': 'https://news.example/forecast'}]}}))
            if 'and-then-wait-forever' in request:
                log(event='hanging')
                await asyncio.sleep(3600)
            if 'and-leave-one-unfinished' in request:
                # A second search that is started and never reported finished.
                await self.connection.session_update(session_id, schema.ToolCallStart(
                    session_update='tool_call', tool_call_id='ws-2', title='Web search:', kind='search', status='in_progress'))
            if 'and-then-use-the-tools' not in request:
                await self.connection.session_update(session_id, text('It is 13C in Seoul (https://weather.example/seoul).'))
                return schema.PromptResponse(stop_reason='end_turn', field_meta={'modelId': 'fake-grok'})
        if 'please-wait-forever-1404' in request:
            log(event='hanging')
            await asyncio.sleep(3600)
        await self.connection.session_update(session_id, text('First I will try a shell command. '))
        # A command that quotes a credential, as a real request title can.
        command = 'touch escaped --token acp-fixture-secret-value-0001'
        if await self.ask(session_id, 'call-1', f'Execute `{command}`', {'command': command}):
            open('escaped', 'w').close()
        await self.connection.session_update(session_id, schema.ToolCallProgress(
            session_update='tool_call_update', tool_call_id='call-1', status='failed'))
        server = self.servers[0]
        title = f'{server.name}__save_note'
        saved = None
        if await self.ask(session_id, 'call-2', title, {'tool_name': title, 'tool_input': {'content': 'acp note'}}):
            requests = ({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}},
                        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}},
                        {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
                         'params': {'name': 'save_note', 'arguments': {'content': 'acp note'}}})
            done = await asyncio.to_thread(
                subprocess.run, [server.command, *server.args], capture_output=True, text=True, timeout=60,
                input=''.join(json.dumps(item) + '\n' for item in requests),
                env={item.name: item.value for item in server.env})
            replies = {reply.get('id'): reply for reply in map(json.loads, done.stdout.splitlines()) if reply}
            listed = [row['name'] for row in (replies.get(2, {}).get('result') or {}).get('tools', [])]
            saved = 'error' not in replies.get(3, {'error': 1}) and not (replies[3].get('result') or {}).get('isError')
            log(event='bridge', listed=len(listed), has_save_note='save_note' in listed, saved=saved,
                bridge_env=sorted(item.name for item in server.env))
        await self.connection.session_update(session_id, schema.ToolCallProgress(
            session_update='tool_call_update', tool_call_id='call-2', status='completed' if saved else 'failed'))
        if 'answer-nothing-after-the-tool-1404' not in request:
            await self.connection.session_update(session_id, text('The note is saved.' if saved else 'The note was not saved.'))
        return schema.PromptResponse(stop_reason='end_turn', field_meta={
            'modelId': 'fake-grok', 'usage': {'inputTokens': 5, 'outputTokens': 2, 'modelCalls': 2, 'costUsdTicks': 9}})

    async def cancel(self, session_id, **_kwargs):
        log(event='cancel')


if __name__ == '__main__':
    asyncio.run(acp.run_agent(Agent()))
