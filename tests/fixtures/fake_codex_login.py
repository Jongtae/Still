"""A fake of the Codex CLI's ChatGPT login refresh, for #1518 tests.  No credential, no network.

It follows what codex-rs/login/src/auth (openai/codex rust-v0.172.0, the Codex the pinned
codex-acp 2.13.0 bundles) does:

* a process reads ``CODEX_HOME/auth.json`` once and keeps it in memory (``AuthManager``);
* a refresh takes an exclusive lock on ``CODEX_HOME/auth.lock`` (``lock_for_write``: ``File::lock``),
  reloads ``auth.json`` and skips the refresh when another process changed it (guarded reload,
  ``compare_and_save``: "Credentials changed before refresh commit.");
* the authority rotates the refresh token and refuses a spent one (``refresh_token_reused``:
  "your refresh token was already used. Please log out and sign in again.");
* the new login is saved onto the resolved ``auth.json`` (``resolve_auth_file``), through a temporary
  file in that file's own directory renamed over it.

``Authority`` stands in for auth.openai.com: one JSON file holding the refresh token it accepts next.
"""

import fcntl
import json
import os
import tempfile


class RefreshTokenReused(Exception):
    """The authority's ``refresh_token_reused``: the owner must sign in again."""


class Authority:
    def __init__(self, path):
        self.path = str(path)

    def start(self, token):
        with open(self.path, 'w', encoding='utf-8') as handle:
            json.dump({'current': token, 'issued': 0}, handle)

    def state(self):
        with open(self.path, encoding='utf-8') as handle:
            return json.load(handle)

    def refresh(self, token):
        state = self.state()
        if token != state['current']:
            raise RefreshTokenReused(token)
        state['issued'] += 1
        state['current'] = 'fixture-refresh-token-%d' % state['issued']
        with open(self.path, 'w', encoding='utf-8') as handle:
            json.dump(state, handle)
        return state['current']


def login(token, last_refresh='2026-11-20T00:00:00+00:00'):
    """An ``auth.json`` body with a fixture refresh token (not a credential)."""
    return json.dumps({'auth_mode': 'chatgpt', 'tokens': {'refresh_token': token}, 'last_refresh': last_refresh})


def _resolve(path):
    for _ in range(40):
        if not os.path.islink(path):
            return path
        target = os.readlink(path)
        path = target if os.path.isabs(target) else os.path.join(os.path.dirname(path), target)
    raise OSError('too many credential symlinks')


class CodexProcess:
    """One Codex process on ``codex_home``: its login read once at start, as Codex does."""

    def __init__(self, codex_home, authority):
        self.home = str(codex_home)
        self.authority = authority
        self.memory = self._load()

    def _load(self):
        with open(os.path.join(self.home, 'auth.json'), encoding='utf-8') as handle:
            return handle.read()

    def refresh(self, now='2026-12-05T00:00:00+00:00'):
        """Codex's refresh: ``'refreshed'``, or ``'reloaded'`` when another process refreshed first."""
        with open(os.path.join(self.home, 'auth.lock'), 'a+') as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                disk = self._load()
                if disk != self.memory:
                    self.memory = disk
                    return 'reloaded'
                data = json.loads(self.memory)
                data['tokens'] = {'refresh_token': self.authority.refresh(data['tokens']['refresh_token'])}
                data['last_refresh'] = now
                body = json.dumps(data)
                target = _resolve(os.path.join(self.home, 'auth.json'))
                fd, staged = tempfile.mkstemp(prefix='.auth-', dir=os.path.dirname(target))
                with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                    handle.write(body)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.rename(staged, target)
                self.memory = body
                return 'refreshed'
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
