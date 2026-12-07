"""#1574: what a pinned ACP adapter offers and answers before any prompt (no prompt is ever sent, no model call).

``initialize`` → ``session/new`` → the session's configuration options (ids, current value, the values the
adapter lists) → ``session/set_config_option`` for each ``--set id=value``, printing the adapter's answer or its
JSON-RPC error (code, message, data).  The adapter runs from the eval's warm copy of Still's pinned install, in a
temporary folder as its working directory and HOME, with the login the case names:

* Claude Code: ``--claude-token seed`` hands the synthetic seed's stored token as ``CLAUDE_CODE_OAUTH_TOKEN``
  (read from the seed file and never printed); ``none`` gives no token.
* Codex: ``--codex-home <folder>`` as ``CODEX_HOME`` (an empty folder for no login, or one with a stand-in file).

Prints JSON only; values are model ids and option names, never a credential.
"""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'src'))

import acp  # noqa: E402
from acp import schema  # noqa: E402

from personal_agent import acp_adapters  # noqa: E402

TOOLS = Path.home() / '.local' / 'share' / 'agentos-evals' / 'acp-store' / 'tools'
SEED = Path.home() / '.local' / 'share' / 'agentos-evals' / 'seeds' / 'synthetic-terra'


class Client:
    def __init__(self):
        self.notes = []

    def on_connect(self, _connection):
        return None

    async def request_permission(self, *_args, **_kwargs):
        return schema.RequestPermissionResponse(outcome=schema.DeniedOutcome(outcome='cancelled'))

    async def session_update(self, session_id, update, **_kwargs):
        kind = getattr(update, 'session_update', None)
        if kind not in ('agent_message_chunk', 'tool_call', 'tool_call_update'):
            self.notes.append(kind)

    async def ext_notification(self, method, params):
        # The sign-in state only: an account report can carry the account's email, which is never printed.
        status = (params or {}).get('authStatus') if isinstance(params, dict) else None
        self.notes.append({'ext': method, 'kind': status.get('kind') if isinstance(status, dict) else None})

    async def ext_method(self, method, params):
        return {}


def options(answer):
    rows = []
    for option in getattr(answer, 'config_options', None) or ():
        root = getattr(option, 'root', option)
        values = []
        for item in getattr(root, 'options', None) or ():
            item = getattr(item, 'root', item)
            for entry in getattr(item, 'options', None) or (item,):  # grouped or flat
                values.append(getattr(entry, 'value', None))
        rows.append({'id': getattr(root, 'id', None), 'current': getattr(root, 'current_value', None),
                     'values': values})
    return rows


def error(exc):
    return {'code': getattr(exc, 'code', None), 'message': str(exc)[:400],
            'data': getattr(exc, 'data', None) if isinstance(getattr(exc, 'data', None), (dict, str)) else None}


async def probe(engine, env, sets):
    package, version, entry = acp_adapters.ADAPTERS[engine]
    install = next(TOOLS.glob('acp-adapters-*'))
    node = next(TOOLS.glob('node-*')) / 'bin' / 'node'
    script = install / 'node_modules' / package / Path(*entry)
    with tempfile.TemporaryDirectory() as folder:
        env = {'PATH': f'{node.parent}:/usr/bin:/bin', 'HOME': folder, **env}
        process = await asyncio.create_subprocess_exec(str(node), str(script), stdin=asyncio.subprocess.PIPE,
                                                       stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                       env=env, cwd=folder, start_new_session=True, limit=50 * 1024 * 1024)
        client = Client()
        connection = acp.connect_to_agent(client, process.stdin, process.stdout)
        out = {'engine': engine}
        try:
            init = await asyncio.wait_for(connection.initialize(protocol_version=1), 60)
            info = getattr(init, 'agent_info', None)
            out['agent'] = [getattr(info, 'name', None), getattr(info, 'version', None)]
            out['auth_methods'] = [getattr(method, 'id', None) for method in getattr(init, 'auth_methods', None) or ()]
            try:
                session = await asyncio.wait_for(connection.new_session(cwd=folder, mcp_servers=[]), 120)
            except acp.RequestError as exc:
                out['new_session_error'] = error(exc)
                return out
            out['options'] = options(session)
            out['set'] = []
            for config_id, value in sets:
                try:
                    answer = await asyncio.wait_for(connection.set_config_option(
                        config_id=config_id, session_id=session.session_id, value=value), 120)
                    current = {row['id']: row['current'] for row in options(answer)}
                    out['set'].append({'id': config_id, 'value': value, 'accepted': True,
                                       'current_after': current.get(config_id)})
                except acp.RequestError as exc:
                    out['set'].append({'id': config_id, 'value': value, 'accepted': False, 'error': error(exc)})
        finally:
            out['notes'] = client.notes[:20]
            try:
                await asyncio.wait_for(connection.close(), 2)
            except Exception:
                pass
            try:
                os.killpg(process.pid, 15)
            except ProcessLookupError:
                pass
            await process.wait()
        return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('engine', choices=('codex', 'claude-code'))
    parser.add_argument('--claude-token', choices=('seed', 'none'), default='seed')
    parser.add_argument('--codex-home', default='')
    parser.add_argument('--set', action='append', default=[], help='id=value')
    args = parser.parse_args()
    env = {}
    if args.engine == 'claude-code':
        env['CLAUDE_CODE_DISABLE_BACKGROUND_TASKS'] = '1'
        if args.claude_token == 'seed':
            env['CLAUDE_CODE_OAUTH_TOKEN'] = json.loads((SEED / 'private' / 'connections.json').read_text())['claude_code_token']
    else:
        env['CODEX_HOME'] = args.codex_home or str(Path.home() / '.codex')
    sets = [tuple(item.split('=', 1)) for item in args.set]
    print(json.dumps(asyncio.run(probe(args.engine, env, sets)), ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
