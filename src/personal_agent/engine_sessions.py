"""#1639 spike: one standing intent = one resumed engine session (setting ``engine_session_mode``, default OFF).

With the setting off nothing here is used and every turn takes the product path unchanged.  With it on, the
engine turn of an unattended preparation run resumes one engine session kept per standing intent (the row's
entrusted line, else the first row of its replacement chain) with only the new facts, instead of a cold turn that rebuilds the whole
context.  Adopted from the engines' own continuation: Codex ``codex exec resume <id>`` and Claude Code
``--session-id`` / ``--resume <id>`` (each CLI's ``--help`` is authoritative).

Still keeps everything an engine session must not own: each wake is its own Work with its own bridge, Grants,
payment standing and budget, decided per wake by Still; the stored session record holds only the engine's
session id and counters, never authority.  A session setup failure or a safe-to-retry resume failure falls
back to the cold path once and is recorded (``engine_session`` tool events).
"""

import hashlib
import json
import re
import time
import uuid
from pathlib import Path

from .prompt_files import prompt

#: The setting (a store config key).  Absent or false: off, the product path.
SETTING = 'engine_session_mode'
#: Store config prefix of one intent's session record.
RECORD_PREFIX = 'engine_session:'
#: The tool event of each session step (content-free facts).
EVENT_TOOL = 'engine_session'
ENGINES = ('codex', 'claude-code')
#: A resumed session that has grown past this many wakes starts cold again.
MAX_WAKES = 48
#: Minimum input for rotation after a resumed wake. Codex also has native compaction.
COMPACT_INPUT_TOKENS = 60_000
_KEY = re.compile(r'^(?:line|row):[A-Za-z0-9_.:-]{1,160}$')


class SessionPreparationError(Exception):
    """A pre-launch session failure, identified only by its exception class."""


def _record_event(store, job_id, status, detail, clock=time.time):
    try:
        with store.db() as db:
            store.require_read_checkpoint_writer(db)
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job_id, EVENT_TOOL, status, json.dumps(detail), clock()))
    except Exception:
        pass


def enabled(store):
    """Whether the spike setting is on.  Any read failure is off."""
    try:
        return store.config(SETTING, False) is True
    except Exception:
        return False


#: How many replacements an intent key follows back to the chain's first row (a bound on the walk).
MAX_LINEAGE = 64


def intent_key(row, db=None):
    """The standing intent a preparation row serves: its entrusted line, else the first row of its replacement chain.

    Round 5: when the owner's AI answers a method change with a replacement row (``replaces``; the host records a
    ``preparation_lineage`` ``replaced`` event on the new row), the replacement serves the same intent, so its wakes
    resume the same session.  Without ``db`` only the row itself is read (its line, else its own id).
    """
    if not isinstance(row, dict) or not row.get('id'):
        return None
    if row.get('line_id'):
        return f"line:{row['line_id']}"
    root, seen = row['id'], {row['id']}
    if db is not None:
        for _ in range(MAX_LINEAGE):
            found = db.execute("SELECT json_extract(detail,'$.replaces') FROM tool_events WHERE job_id=? "
                               "AND tool='preparation_lineage' AND status='replaced' ORDER BY id LIMIT 1",
                               (root,)).fetchone()
            parent = found[0] if found else None
            if not isinstance(parent, str) or not parent or parent in seen:
                break
            line = db.execute('SELECT line_id FROM preparations WHERE id=?', (parent,)).fetchone()
            if line and line[0]:
                return f"line:{line[0]}"
            seen.add(parent)
            root = parent
    return f"row:{root}"


class EngineSession:
    """One wake's handle on its intent's engine session (set on the turn's tool facade)."""

    def __init__(self, store, key, job_id, clock=time.time):
        if not isinstance(key, str) or not _KEY.match(key):
            raise ValueError('invalid intent key')
        self.store, self.key, self.job_id, self.clock = store, key, job_id, clock
        #: Set by the adapter for this wake: 'resumed', 'started' or None (cold, not kept).
        self.mode = None

    @property
    def digest(self):
        return hashlib.sha256(self.key.encode()).hexdigest()[:24]

    def _record(self):
        value = self.store.config(RECORD_PREFIX + self.key, {}) or {}
        return value if isinstance(value, dict) else {}

    def stored_id(self, engine_id):
        """The session id kept for this engine, or None (absent, malformed or grown past ``MAX_WAKES``)."""
        entry = self._record().get(engine_id)
        if not isinstance(entry, dict):
            return None
        try:
            value = str(uuid.UUID(str(entry.get('id'))))
        except (ValueError, TypeError):
            return None
        if type(entry.get('wakes')) is not int or entry['wakes'] >= MAX_WAKES:
            return None
        return value

    def last_input_tokens(self, engine_id):
        entry = self._record().get(engine_id)
        value = entry.get('last_input_tokens') if isinstance(entry, dict) else None
        return value if type(value) is int and value >= 0 else None

    def rotation_due(self, engine_id):
        """Whether the last resumed wake reached the cold-start cost and the rotation floor."""
        entry = self._record().get(engine_id)
        if not isinstance(entry, dict):
            return False
        wakes = entry.get('wakes')
        if type(wakes) is not int or wakes < 2:
            return False
        # Older records and unreported cold turns have only the rotation floor.
        base_input = entry.get('base_input_tokens')
        threshold = max(COMPACT_INPUT_TOKENS, base_input) if type(base_input) is int else COMPACT_INPUT_TOKENS
        last_input = entry.get('last_input_tokens')
        return type(last_input) is int and last_input >= threshold

    def remember(self, engine_id, session_id, *, resumed, input_tokens=None):
        """Keep the engine's session id after a turn that ran in it (ids and counters only)."""
        session_id = str(uuid.UUID(str(session_id)))
        record = self._record()
        entry = record.get(engine_id) if isinstance(record.get(engine_id), dict) else {}
        same_session = resumed and entry.get('id') == session_id
        wakes = (entry.get('wakes', 0) + 1) if same_session else 1
        kept = {'id': session_id, 'wakes': wakes, 'updated': self.clock()}
        base_input = entry.get('base_input_tokens') if same_session else input_tokens
        if type(base_input) is int and base_input >= 0:
            kept['base_input_tokens'] = base_input
        if type(input_tokens) is int and input_tokens >= 0:
            if engine_id == 'codex':
                # Codex reports the thread total. An older record or a missing report leaves no baseline.
                kept['input_tokens'] = input_tokens
                previous = entry.get('input_tokens') if same_session else 0
                if type(previous) is int and 0 <= previous <= input_tokens:
                    kept['last_input_tokens'] = input_tokens - previous
            else:
                kept['last_input_tokens'] = input_tokens
        record[engine_id] = kept
        self.store.put(RECORD_PREFIX + self.key, record)
        return wakes

    def forget(self, engine_id):
        record = self._record()
        if engine_id in record:
            record.pop(engine_id)
            self.store.put(RECORD_PREFIX + self.key, record)

    def home(self, engine_id):
        """The durable folder of this intent's engine session (outlives the turn's own folder)."""
        if engine_id not in ENGINES:
            raise ValueError('unsupported engine')
        folder = Path(self.store.root) / 'private' / 'engine-sessions' / self.digest / engine_id
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        return folder

    def try_lock(self, engine_id):
        """Hold this intent's session for one turn: an open locked descriptor, or None while another wake holds it.

        An advisory ``flock`` on a file in the session folder (per open file description, so two wakes in one
        process also exclude each other); closing the descriptor, or the process ending, releases it.
        """
        import fcntl
        import os
        fd = os.open(self.home(engine_id) / '.turn.lock', os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        except BaseException:
            os.close(fd)
            raise
        return fd

    @staticmethod
    def unlock(fd):
        import os
        try:
            os.close(fd)
        except OSError:
            pass

    def event(self, status, **facts):
        """One content-free ``engine_session`` tool event on this wake's Work."""
        detail = {'intent': self.digest, **{k: v for k, v in facts.items() if isinstance(v, (str, int, float, bool))}}
        _record_event(self.store, self.job_id, status, detail, self.clock)


def for_work(store, job, preparations):
    """The ``EngineSession`` of an unattended preparation run when the setting is on, else None."""
    if not enabled(store) or not isinstance(job, dict):
        return None
    from . import preparations as prep
    preparation_id = prep.preparation_of(job.get('request_key'))
    job_id = job.get('id')
    if not preparation_id or not job_id:
        return None
    try:
        row = preparations.get(preparation_id)
        with store.db() as db:
            key = intent_key(row, db)
        return EngineSession(store, key, job_id) if key else None
    except Exception as exc:
        _record_event(store, job_id, 'session_error', {'error': type(exc).__name__})
        return None


def resume_prompt(context):
    """Render the per-turn sections of a resumed wake in turn-prompt order.

    The session already holds the standing instructions, conversation, profile, and skills.
    """
    from .agent_runtime import (
        attachments_section,
        brief_section,
        current_context_section,
        prepared_section,
        surface_section,
    )
    parts = [prompt('engine_session_resume')]
    for section in (current_context_section, prepared_section, brief_section, attachments_section, surface_section):
        rendered = section(context)
        if rendered:
            parts.append(rendered)
    parts.append('# Current request\n' + context['request'])
    return '\n\n'.join(parts)


def claude_session_argv(argv, session_id, *, resume):
    """Claude Code: name the session on a fresh wake (``--session-id``), resume it on a later one (``--resume``)."""
    session_id = str(uuid.UUID(str(session_id)))
    if not argv or '-p' not in argv or '--no-session-persistence' in argv:
        raise ValueError('not a persistent Claude Code print argv')
    at = argv.index('-p') + 1
    return [*argv[:at], *(('--resume', session_id) if resume else ('--session-id', session_id)), *argv[at:]]


#: How far a restated window end may move and still be the same schedule (seconds).
SAME_END_SECONDS = 180


def steer_in_place(store, db, target, *, kind, goal, title, offer, recurrence, window, check, job_id, now):
    """An owner correction of an active recurring row, applied to that row instead of a replacement row.

    Only with the setting on, for the same kind and the same schedule (recurrence, cadence and window end), with
    no condition check on either side and not a line piece.  The row keeps its own standing (``accepted_by``,
    ``accepted_from``, ``standing_end`` are not touched, so a correction never raises it); its goal text changes,
    so the next wake carries the correction into the same engine session.  Returns the updated row, or None for
    the ordinary replacement path.  Runs inside the caller's write transaction (``db``).
    """
    from . import preparations as prep
    if not enabled(store) or not isinstance(target, dict) or check is not None or target.get('check_spec'):
        return None
    if target.get('state') != prep.STATE_SCHEDULED or target.get('kind') != kind or target.get('piece_of'):
        return None
    if (target.get('recurrence') or None) != (prep.RECURRENCE_WINDOW if window is not None else recurrence or None):
        return None
    if window is None or target.get('every_seconds') is None:
        if window is not None or target.get('every_seconds') is not None or not recurrence:
            return None  # a one-shot row is replaced as before
    else:
        every, until, _runs = window
        if (int(target['every_seconds']) != int(every)
                or abs(float(target.get('until_at') or 0) - float(until)) > SAME_END_SECONDS):
            return None
    db.execute('UPDATE preparations SET goal_text=?,title_text=?,offer_text=?,updated_at=? WHERE id=? AND state=?',
               (goal, title, offer, now, target['id'], prep.STATE_SCHEDULED))
    row = db.execute('SELECT * FROM preparations WHERE id=?', (target['id'],)).fetchone()
    if row is None:
        return None
    row = dict(row)
    digest = hashlib.sha256(intent_key(row, db).encode()).hexdigest()[:24]
    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
               (job_id, EVENT_TOOL, 'steered', json.dumps({'intent': digest, 'preparation_id': row['id']}), now))
    return row
