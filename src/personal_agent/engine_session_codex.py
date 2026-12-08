"""Codex CLI helpers for a persistent trusted-local engine session."""

import errno
import json
import os
import uuid
from pathlib import Path

from .engine_sessions import COMPACT_INPUT_TOKENS


def _canonical_uuid(value):
    if not isinstance(value, str):
        raise ValueError('session id must be a UUID string')
    return str(uuid.UUID(value))


def session_argv(argv, prompt, session_id=None, *, cwd=None):
    """Make a trusted-local Codex exec argv persistent, optionally resuming a session."""
    argv = list(argv)
    if len(argv) < 3 or argv[1] != 'exec' or Path(argv[0]).name not in ('codex', 'codex.exe'):
        raise ValueError('expected a codex exec argv')
    if argv.count(prompt) != 1 or (prompt_index := argv.index(prompt)) < 2:
        raise ValueError('expected exactly one prompt in the codex exec argv')
    if prompt_index > 2 and argv[2] in ('resume', 'fork', 'review', 'help'):
        raise ValueError('expected a fresh codex exec argv')

    result = argv[:2]
    if session_id is not None:
        session_id = _canonical_uuid(session_id)
        if cwd is not None:
            # --cd is an exec option. It overrides the saved cwd, including deleted per-turn folders.
            result.extend(('-C', str(cwd)))
        result.append('resume')

    # The builder puts options before the prompt and image pairs after it.
    options = iter(argv[2:prompt_index])
    for option in options:
        if option == '--ephemeral':
            continue
        if option in ('--sandbox', '-s', '-c', '--config', '--model', '-m'):
            value = next(options, None)
            if value is None:
                raise ValueError(f'missing value for {option}')
            if session_id is not None:
                if option in ('--sandbox', '-s'):
                    result.extend(('-c', f'sandbox_mode={json.dumps(value)}'))
                    continue
                if option in ('-c', '--config') and value.startswith('developer_instructions='):
                    continue
            result.extend((option, value))
        else:
            result.append(option)

    result.extend(('-c', f'model_auto_compact_token_limit={COMPACT_INPUT_TOKENS}'))
    if session_id is not None:
        result.append(session_id)
    result.extend(argv[prompt_index:])
    return result


def thread_id(stdout):
    """Return the first thread.started event's UUID from Codex JSONL, if valid."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get('type') == 'thread.started':
            try:
                return _canonical_uuid(event.get('thread_id'))
            except ValueError:
                return None
    return None


def prepare_home(home, login_profile):
    """Create a durable CODEX_HOME linked to the existing Codex login profile."""
    home = Path(home)
    profile = Path(os.path.abspath(login_profile))
    auth = profile / 'auth.json'
    if not auth.is_file():
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), auth)

    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ('auth.json', 'auth.lock'):
        link = home / name
        target = profile / name
        if link.is_symlink():
            if link.readlink() == target:
                continue
            link.unlink()
        link.symlink_to(target)
    return home
