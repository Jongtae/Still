"""Current-state hypotheses and their consumption (CONTEXT-STATE-01, #627).

Slice 2 of the current-context contract (docs/current-context-contract.en.md,
playbook STATE S1-S4), under the SECRETARY-01 pilot posture
(docs/secretary-agency-contract.en.md).  It adds no engine, worker or model
call of its own:

* **Hypotheses** are rows of ``current_state_claims`` in the same QuickStore
  DB as #626's observations.  The ordinary model proposes one through the
  ``propose_current_state`` tool while handling the owner's message; the host
  validates source, owner, epoch, revision, time and scope here.  A proposal
  is an interpretation (``owner_statement_interpretation``), a report
  (``source_report``, a shared position restated) or an inference
  (``inferred``) - never sensor-verified, never owner-approved, never
  canonical Memory, and it never writes ``profile.*``.
* **The snapshot** is a bounded, source-qualified view (now/timezone, source
  ages, current hypotheses, opaque refs) that both the direct-API and the CLI
  route put into ``turn_context(..., current_context=)``.
* **Location refs** (``obs:<id>``, ``profile:place.<name>``) are resolved by
  the broker at dispatch against the *current* store state, so a pause, a
  clear, an expired or re-paired source or a deleted anchor refuses every
  later call.  This is a validity check, not a disclosure judgment: under the
  pilot an admitted place label or coordinate may go into a lookup, and the
  only deterministic filters are the lookup composition's exclusion of
  withdrawn current context (``Capabilities._compose``) plus the stored-secret
  redaction below.

Vocabulary is mapped, not installed: OWL-Time intervals (``effective_from``/
``effective_until``), PROV-O derivation (``source_refs``), Schema.org
``homeLocation``/``workLocation`` (the ``profile.place.*`` anchors).
"""
import json
from collections import OrderedDict
from pathlib import Path
import os
import math
import uuid
import threading
import time
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .context_observations import (CLOCK_SKEW_SECONDS, CONFIG_KEY as SETTINGS_KEY, FRESHNESS_SECONDS, POSITION_KINDS,
                                   RETENTION_SECONDS, USABLE_ENTRY_LIMIT, ContextObservations)

SNAPSHOT_VERSION = 'current-context-v1'
#: The contract's new-context budget: at most 8 entries / 4096 UTF-8 bytes,
#: inside (not in addition to) the turn context budget.
SNAPSHOT_BYTES = 4096
SNAPSHOT_ENTRIES = USABLE_ENTRY_LIMIT
PREDICATES = ('current_place', 'work_mode', 'availability_hint')
WORK_MODES = ('remote', 'office', 'off', 'away', 'unknown')
KINDS = ('owner_statement_interpretation', 'source_report', 'inferred')
#: SITUATION-01 (#1004): the running note of the owner's day so far.  The owner-model
#: upkeep's Judgment AI writes it after each answered Work (``note_situation``); the
#: worker's ``propose_current_state`` cannot (it is not in ``PREDICATES``).  One note is
#: live at a time: the newest supersedes the rest.  A model's summary of the
#: conversation, never the owner's words, a measurement, Memory or a profile fact.
SITUATION = 'situation'
SITUATION_KIND = 'conversation_summary'
SITUATION_CHARS = 400
#: A note no later Work refreshed is gone after this long (also capped by retention).
SITUATION_SECONDS = 6 * 3600
#: The turns a rewrite folds in (#1005 review): the Works since the live note, oldest first.
SITUATION_TURNS = 8
SITUATION_TURN_CHARS = 300
VALUE_CHARS = 80
ANCHOR_CHARS = 120
#: Coordinates in the snapshot and in a weather dispatch: two decimals (about
#: 1 km).  Rounding is minimization, not anonymization.
APPROX_DECIMALS = 2
OBS_PREFIX, PROFILE_PREFIX, STATE_PREFIX, REQUEST_PREFIX = 'obs:', 'profile:', 'state:', 'request:'
CURRENT_REQUEST = 'current_request'
#: ``profile.place.*`` Memory rows are the permanent place anchors (#658).
PLACE_KEY_PREFIX = 'profile.place.'
#: The one local Memory owner (``agent_runtime.MEMORY_OWNER``; a test pins it).
PROFILE_OWNER = 'local-owner'
LOCAL_OWNER_KEY = 'local:' + PROFILE_OWNER

#: Stored secrets whose literal values never reach a prompt or a lookup (#570,
#: pilot boundary 1).  ``AgentService.KNOWN_SECRET_NAMES`` is this tuple.
def _known_secret_names():
    from .search_providers import SECRET_SLOTS
    # #213 (#306 review): the Mattermost bot token is redacted and retired like the Telegram one; #214 the Slack ones.
    return ('model_key', 'decision_model_key', 'decision_jev_key', 'claude_code_token', 'telegram_token', 'mattermost_token',
            'slack_bot_token', 'slack_app_token',
            'api_key:openai', 'api_key:anthropic', 'api_key:openrouter', 'api_key:xai', *SECRET_SLOTS)


KNOWN_SECRET_NAMES = _known_secret_names()


def exposure_rows(store, job_id):
    """The location text a Work's snapshots showed it, by source (``_record_exposures``); a plain read.

    #617: read without building ``CurrentContext`` (whose setup writes), so a
    Work shown no location is never refused over the context tables.  A store
    that never created the table has shown no Work any location.
    """
    with store.db() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='current_context_exposures'").fetchone() is None:
            return []
        return db.execute('SELECT source_ref, revision, strings_json FROM current_context_exposures WHERE job_id=?',
                          (job_id,)).fetchall()


def exposed_strings(rows):
    """Every location string in ``rows`` (``exposure_rows``)."""
    return sorted({value for row in rows for value in json.loads(row['strings_json']) if isinstance(value, str)})


def _literal_redaction_values(values, text):
    """Match nested JSON strings and mixed logs without decoding the surrounding text."""
    if '\\' not in text:
        return sorted(set(values), key=len, reverse=True)
    from .quickstart_store import QuickStore
    matches = forms = set(values)
    for _ in range(3):
        forms = {escaped for value in forms for escaped in QuickStore.json_escaped_forms(value)} - matches
        if not forms:
            break
        matches = matches | forms
    return sorted(matches, key=len, reverse=True)


def redact_known_secrets(store, text, *, extra_values=(), public=()):
    """The stored secrets' literal values and credential shapes, replaced.

    The deterministic pass provenance records and the #658 profile snapshot
    already use, callable from any process holding the store (the CLI's MCP
    bridge resolves profile anchors without the service).

    A bridge store carries the service's pass (``mcp_bridge.relay_store_redaction``): encrypted
    API slot values need the owner's Keychain key, which the process a CLI starts cannot read
    (#369).  A failed relayed call raises, so the caller withholds as before.

    ``extra_values`` are run-local secrets and must never enter the store's redaction cache.

    ``public`` (#1926): whole strings the owner reviews as where a read goes (its host and path).  A run
    state that also holds one does not make it a secret.  A credential inside one is still replaced.
    """
    from .bounded_execution import SECRET_PATTERN
    text = str(text or '')
    if public and redact_credentials(store, text) != text:
        public = ()
    relayed = getattr(store, 'relayed_secret_redaction', None)
    if callable(relayed):
        text = str(relayed(text))
        for value in _literal_redaction_values(extra_values, text):
            text = text.replace(value, '[redacted]')
        return text
    entry = _material_entry(store)
    values, ledger = entry['values'], entry['ledger']
    # #819: the same text (a prompt envelope, a recorded step) is redacted several times per Work; its result
    # is kept with this secrets revision's own entry, so it is dropped with it on any secrets change.
    memo = None if extra_values or public else entry.get('results')
    if memo is not None:
        with _MATERIAL_LOCK:
            known = memo.pop(text, None)
            if known is not None:
                memo[text] = known
                return known
    original = text
    if public:
        values = [value for value in values if value not in public]
    for value in _literal_redaction_values((*values, *extra_values), text):
        text = text.replace(value, '[redacted]')
    # #258 (Codex review): a value since replaced or removed is no longer stored; its spans are found by
    # their retired digests, at this one boundary every model-bound text already passes.
    if ledger:
        from .quickstart_store import QuickStore
        text = QuickStore.redact_secret_spans(
            text, (), ledger, keep=lambda span: span in public or entry['public'](span))
    text = SECRET_PATTERN.sub('[redacted]', text)
    if memo is not None and len(original) <= MEMO_MAX_CHARS:
        with _MATERIAL_LOCK:
            memo[original] = text
            while len(memo) > MEMO_ENTRIES:
                memo.popitem(last=False)
    return text


#: #819: how many redacted texts, of at most how many characters, one secrets revision remembers.
MEMO_ENTRIES = 128
MEMO_MAX_CHARS = 16384
#: #819: guards the per-store material entry and its memo across threads.
_MATERIAL_LOCK = threading.RLock()


#: #819: how long after a secrets file's last modification its metadata alone identifies its content.  A file
#: modified within this window of the read is "racy" (git's racy-timestamp rule, Documentation/technical/
#: racy-git.txt): a second write in the same timestamp tick with the same size could reuse the inode, so its
#: content is compared instead.  Two seconds covers the coarsest common timestamp granularity (FAT).
RACY_SECONDS = 2


def _file_stat(path):
    """``(inode, mtime_ns, size)`` of one secrets file, None when it does not exist."""
    try:
        stat = os.stat(path)
    except FileNotFoundError:
        return None
    return (stat.st_ino, stat.st_mtime_ns, stat.st_size)


def _file_bytes(path):
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return None


def redaction_material(store):
    """``(stored values, retired ledger)`` for ``redact_known_secrets``, read once per secrets revision (#819)."""
    entry = _material_entry(store)
    return entry['values'], entry['ledger']


def _material_entry(store):
    """This secrets revision's ``{'values', 'ledger', 'results'?}``, read only when the revision changed (#819).

    Before #819 every call took the secrets lock and read the secrets file once per known name, then the
    ledger, dozens to hundreds of times per Work.  Now they are read again only when the secrets revision
    changed: the secrets file (plaintext slots, encrypted API credentials, cloud credentials) or the
    retired-secret ledger was rewritten (a new value, a rotation, a removal or a retirement, by this or
    another process sharing the store - every write is an atomic replace), the configured slot names
    changed, or the encrypted-slot key provider changed.  Unchanged metadata identifies an unchanged file
    unless the file was modified within ``RACY_SECONDS`` of the read; then its bytes are compared.

    Every revision is taken *before* the values are read, so a write that lands during the read leaves an
    older revision cached and the next call reads again.  A failing read (an unreadable ledger, an encrypted
    slot whose key is unavailable) raises as before and caches nothing, so model-bound text stays withheld;
    a partial read (an undecryptable run state, #772) is used once and not cached.  A store without secrets
    files (a test double) is read on every call, as before, and gets no memo.
    """
    from .api_requests import public_destination
    secret_path = getattr(store, 'secret_path', None)
    retired_path = getattr(store, 'retired_secrets_path', None)
    if secret_path is None or retired_path is None:
        values, ledger = _read_material(store)
        return {'values': values, 'ledger': ledger, 'public': public_destination(store)}
    from .api_requests import REDACTION_STATE, secret_names
    with _MATERIAL_LOCK:
        now = time.time_ns()
        stats = (_file_stat(secret_path), _file_stat(retired_path))
        public = public_destination(store)
        others = (secret_names(store, strict=True), id(getattr(store, 'api_slot_key', None)), public.hosts)
        cached = getattr(store, '_known_secret_material', None)
        if cached is not None and cached['others'] == others:
            if cached['trusted'] and cached['stats'] == stats:
                return cached
            contents = (_file_bytes(secret_path), _file_bytes(retired_path))
            if contents == cached['contents']:
                cached.update(stats=stats, trusted=_settled(stats, now))
                return cached
        else:
            contents = (_file_bytes(secret_path), _file_bytes(retired_path))
        REDACTION_STATE.partial = False
        values, ledger = _read_material(store, others[0])
        entry = {'stats': stats, 'contents': contents, 'others': others, 'trusted': _settled(stats, now),
                 'values': values, 'ledger': ledger, 'public': public, 'results': OrderedDict()}
        if getattr(REDACTION_STATE, 'partial', False):
            # An encrypted run state could not be decrypted: retried on the next call, as before (#772).
            store._known_secret_material = None
            return {'values': values, 'ledger': ledger, 'public': public}
        try:
            store._known_secret_material = entry
        except AttributeError:
            pass
        return entry


def _settled(stats, now):
    """Whether every secrets file was last modified more than ``RACY_SECONDS`` before ``now``."""
    return all(stat is None or now - stat[1] > RACY_SECONDS * 1_000_000_000 for stat in stats)


def _read_material(store, names=None):
    values = tuple(stored_secret_values(store, names))
    ledger = getattr(store, 'retired_secret_ledger', None)
    ledger = ledger() if callable(ledger) else None
    return values, ledger


#: #258: the plaintext secret namespaces ``stored_secret_values`` reads besides ``KNOWN_SECRET_NAMES``
#: (API slots, cloud engine credentials); encrypted API credentials are retired by ``ApiCredentials.discard``.
REDACTED_SECRET_PREFIXES = ('api_slot:', 'cloud_engine:')


def is_redacted_secret_key(key):
    """Whether ``stored_secret_values`` reads the plaintext under this secret key (#258)."""
    return isinstance(key, str) and (key in KNOWN_SECRET_NAMES or key.startswith(REDACTED_SECRET_PREFIXES))


#: #1380, #368: the shortest stored value redaction replaces.  A shorter one (an account product code
#: such as "01") identifies nothing alone and, replaced everywhere, garbles every id and number it occurs in.
MIN_REDACTED_CHARS = 8


def redact_credentials(store, text):
    """#1265: ``text`` with the stored credentials and credential shapes replaced, but not state values.

    For a condition check's own arguments (its code and hosts): a run or check state holds the Work's
    plan and the check's own data, which are not a credential leaving to anyone.  A real credential, a
    retired credential (a mark a state alone did not set) and a credential shape are still found.
    """
    from .bounded_execution import SECRET_PATTERN
    text = str(text or '')
    if callable(getattr(store, 'relayed_secret_redaction', None)):
        return redact_known_secrets(store, text)
    values = stored_secret_values(store, states=False)
    for value in _literal_redaction_values(values, text):
        text = text.replace(value, '[redacted]')
    read = getattr(store, 'retired_secret_ledger', None)
    ledger = read() if callable(read) else None
    if ledger and ledger.get('marks'):
        from .quickstart_store import QuickStore
        state_only = set(ledger.get(QuickStore.STATE_MARKS) or ())
        ledger = {**ledger, 'marks': [mark for mark in ledger['marks'] if mark[1] not in state_only]}
        text = QuickStore.redact_secret_spans(text, (), ledger)
    return SECRET_PATTERN.sub('[redacted]', text)


def stored_secret_values(store, names=None, *, states=True):
    """The stored secrets' literal values that ``redact_known_secrets`` replaces (8 characters or more).

    #1489: a function library is checked for these values only.  Credential shapes
    (``SECRET_PATTERN``) match ordinary API client code (an ``Authorization`` header
    built from the environment), so they are a redaction rule, not a sign that a
    secret was written into code.
    """
    from .api_requests import secret_names, encrypted_secret_values, encrypted_credential_values, public_destination
    values = []
    # #1216: every registered API slot's secret too.
    read = getattr(store, 'secret', None)
    # A store without plaintext secrets (a test double, a read-only view) has none to replace.
    # ``names``: the configured slot names the caller already read (``_material_entry`` keys its cache on
    # them, so the values it caches always match that key; Codex review on #839).
    slots = secret_names(store) if names is None else names
    for name in ((*KNOWN_SECRET_NAMES, *slots) if callable(read) else ()):
        # #819 (Codex review on #839): a stored value that cannot be read raises instead of being left out,
        # so every caller withholds its text (an error falls back to Still's fixed text, a judgment fact to
        # ``[redacted]``, an export stops) and nothing is cached; the next call reads again.
        value = read(name)
        if isinstance(value, str) and len(value) >= MIN_REDACTED_CHARS:
            values.append(value)
    # #1380: a short code-run value (an account product code such as "01") identifies nothing
    # alone and would garble every number it occurs in; the same floor as above.
    encrypted = encrypted_secret_values(store) if states else encrypted_credential_values(store)
    # #1926: a registered connection's own address, kept in a run state, is not a secret.
    public = public_destination(store)
    values.extend(value for value in encrypted if len(value) >= MIN_REDACTED_CHARS and not public(value))
    # #211: the owner's cloud provider credentials.
    from .cloud_engines import CloudEngines
    values.extend(CloudEngines(store).secret_values())
    return values


class ContextRefusal(ValueError):
    """A typed refusal (``code``) the broker turns into a ``ToolError``."""
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


REFUSALS = {
    'context_paused': '소유자가 현재 맥락 사용을 멈춰 두어 이 정보를 쓰지 않았습니다. 필요하면 소유자에게 지역을 한 번 물어보세요.',
    'location_ref_unknown': '이 위치 참조는 현재 맥락에 없거나 더 이상 쓸 수 없습니다(지웠거나 만료됐거나 다른 계정의 것). 소유자에게 현재 위치나 지역을 한 번 물어보세요.',
    'location_stale': '이 위치는 15분 넘게 지난 마지막 위치라 현재 위치로 쓰지 않았습니다. 소유자에게 지금 위치나 지역을 한 번 물어보세요.',
    'location_ref_delegated': '위임된 전문 에이전트는 소유자의 현재 위치 참조를 쓸 수 없습니다. 필요한 지역을 작업에 직접 적어 주세요.',
    'unsupported_predicate': '지원하는 현재 상황 종류는 current_place, work_mode, availability_hint입니다.',
    'invalid_value': '값이 비어 있거나 너무 깁니다. work_mode는 remote, office, off, away, unknown 중 하나입니다.',
    'unsupported_source': '근거는 current_request 또는 현재 맥락의 obs: 위치 참조만 쓸 수 있습니다. 요약이나 이전 가설은 새 근거가 아닙니다.',
    'source_unavailable': '근거로 든 메시지나 위치를 지금 쓸 수 없습니다(수정, 만료, 지우기 또는 멈춤 이후).',
    'source_time_unknown': '근거 메시지의 보낸 시각을 알 수 없어 기간을 정하지 않았습니다.',
    'timezone_unknown': '소유자 시간대가 설정되지 않아 "오늘"의 끝을 정할 수 없습니다. 끝나는 시각을 오프셋과 함께 주거나 소유자에게 시간대를 물어보세요.',
    'invalid_interval': 'until은 today, now 또는 오프셋이 있는 RFC3339 시각이어야 하며, 지금 이후이고 근거로부터 24시간 이내여야 합니다.',
    'invalid_place_ref': 'place_ref는 현재 맥락의 obs: 위치 참조 또는 저장된 profile:place. 장소여야 합니다.',
    'invalid_supersedes': '고칠 가설(state:)을 찾지 못했거나, 소유자 메시지 근거 없이 다른 가설을 대체하려 했습니다.',
    'source_stale': '근거 위치가 15분 넘게 지난 마지막 위치라 현재 장소로 기록하지 않았습니다. 소유자에게 지금 위치를 한 번 물어보세요.',
    'situation_empty': '상황 메모가 비어 있어 기록하지 않았습니다.',
    'situation_newer': '더 나중 메시지에서 쓴 상황 메모가 이미 있어 이 메모로 바꾸지 않았습니다.',
}


def refusal(code):
    return ContextRefusal(REFUSALS[code], code)


# --- pure helpers (fake-clock unit tests) -----------------------------------

def iso(ts):
    """UTC ISO-8601 for a stored timestamp; UTC is representation, not the owner's zone."""
    return datetime.fromtimestamp(ts, dt_timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def zone(name):
    """The owner's chosen IANA zone, or None.  Never the server's local zone."""
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def owner_zone_name(store):
    """The zone the owner set in Settings or conversation (``current_context.timezone``), or ''."""
    return ContextObservations._normalize(store.config(SETTINGS_KEY, None))['timezone'] if store is not None else ''


def resolve_local_timezone(store=None, environ=None):
    """The IANA zone dates are read in: the owner's setting, then TZ, then the host."""
    environ = os.environ if environ is None else environ
    candidates = [owner_zone_name(store)]
    candidates.append(environ.get('TZ'))
    try:
        real = os.path.realpath('/etc/localtime')
        if 'zoneinfo/' in real:
            candidates.append(real.split('zoneinfo/', 1)[1])
    except OSError:
        pass
    for name in candidates:
        if not isinstance(name, str) or not name or name.startswith((':', '/')):
            continue
        try:
            ZoneInfo(name)
        except (ValueError, ZoneInfoNotFoundError):
            continue
        return name
    return 'UTC'


def owner_today(store, now=None):
    """The owner's calendar date (``YYYY-MM-DD``) in ``resolve_local_timezone`` (#220: a fact's last day)."""
    return datetime.fromtimestamp(time.time() if now is None else float(now),
                                  ZoneInfo(resolve_local_timezone(store))).date().isoformat()


def job_written_at(job):
    """When the owner wrote a Work's message: its source time when known (#626), else when it was queued.

    ``job`` is a Work row or a transcript row; a transcript owner row's own ``created`` is when its Work
    started, so the Work's queue time (``work_created``) comes first.

    A Telegram message's writing time is its source date only: when that is missing or was refused
    (clock skew), receipt time is not when it was written, so it stays unknown, as in ``snapshot``.
    """
    if not job:
        return None
    if str(job.get('channel') or '').startswith('telegram'):
        return job.get('source_at')
    return job.get('source_at') or job.get('work_created') or job.get('created')


def written_local_time(written_at, tz, now):
    """#1647: ``written_at``'s local date, time and weekday when its local date is before ``now``'s, else ''.

    A relative day word (today, tomorrow) means that day as of when its message was written (#1640);
    on the same local date the turn's own clock already says so, so nothing is added.
    """
    if tz is None or written_at is None:
        return ''
    try:
        written = datetime.fromtimestamp(float(written_at), tz)
        today = datetime.fromtimestamp(float(now), tz).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return ''
    if written.date() >= today:
        return ''
    return written.isoformat(timespec='minutes') + ' ' + written.strftime('%a')


def host_zone(store=None, environ=None):
    """``(name, tzinfo)`` of the host's local zone, for the turn's clock only (#804).

    ``resolve_local_timezone`` (the owner's
    zone, ``TZ``, then the host's ``/etc/localtime``); a host offset with no
    IANA name is labelled ``host-local``.  A bare UTC that nothing set - no
    owner zone, no ``TZ``, a zero offset: a container's default - is not the
    owner's clock, so it raises ``LookupError`` and the zone stays unknown
    (#804 review).  Never used for a hypothesis interval.
    """
    environ = os.environ if environ is None else environ
    name = resolve_local_timezone(store, environ)
    local = datetime.now().astimezone().tzinfo
    if name == 'UTC' and local.utcoffset(None) != timedelta(0):
        return 'host-local', local
    explicit = environ.get('TZ') or owner_zone_name(store)
    if name in ('UTC', 'Etc/UTC') and not explicit:
        raise LookupError('host zone is an unset UTC default')
    return name, ZoneInfo(name)


def local_day_end(source_at, timezone_name):
    """Unix time of the local midnight that ends the source utterance's day.

    Uses the owner-selected IANA zone (DST-aware through ``zoneinfo``); with
    no zone chosen it refuses rather than guessing from the server clock.
    """
    tz = zone(timezone_name)
    if tz is None:
        raise refusal('timezone_unknown')
    day = datetime.fromtimestamp(source_at, tz).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, tzinfo=tz).timestamp()


def parse_until(until, predicate, kind, source_at, timezone_name, now):
    """``effective_until`` for one proposal, or a typed refusal.

    ``today`` ends at the source day's local midnight; ``now`` and an
    omitted value for a place or availability are one freshness interval.
    An explicit RFC3339 time needs an explicit offset.  Everything is capped
    at the temporary retention from the source time, and an ``inferred``
    hypothesis never outlives the implicit-place freshness.
    """
    if until in (None, ''):
        until = 'today' if predicate == 'work_mode' else 'now'
    if until == 'today':
        end = local_day_end(source_at, timezone_name)
    elif until == 'now':
        end = now + FRESHNESS_SECONDS
    else:
        try:
            parsed = datetime.fromisoformat(str(until).replace('Z', '+00:00'))
        except ValueError:
            raise refusal('invalid_interval') from None
        if parsed.tzinfo is None:
            raise refusal('invalid_interval')
        end = parsed.timestamp()
    if kind == 'inferred':
        end = min(end, now + FRESHNESS_SECONDS)
    end = min(end, source_at + RETENTION_SECONDS)
    if not math.isfinite(end) or end <= now:
        raise refusal('invalid_interval')
    return end


def overlaps(a, b):
    return a['effective_from'] < b['end'] and b['effective_from'] < a['end']


def mark_conflicts(claims):
    """``state`` per claim: ``conflicting`` when another live claim of the same
    predicate says something different over an overlapping interval.

    Contradictory evidence stays visible; no global newest-wins rule decides it.
    """
    for claim in claims:
        claim['state'] = 'supported'
    for index, a in enumerate(claims):
        for b in claims[index + 1:]:
            if a['predicate'] == b['predicate'] and overlaps(a, b) and \
                    (a['value'], a.get('place_ref')) != (b['value'], b.get('place_ref')):
                a['state'] = b['state'] = 'conflicting'
    return claims


def approx(value):
    return round(float(value), APPROX_DECIMALS)


def _owner_scope(db):
    """One owner and the current source-generation fingerprint."""
    identity = ContextObservations._active_identity(db)
    return identity if identity is not None else (LOCAL_OWNER_KEY, '')


class CurrentContext:
    """Hypotheses, snapshot and ref resolution over one QuickStore.

    ``observations`` shares #626's settings, clock and tables; the CLI's MCP
    bridge builds its own over the same store and gets the same answers.
    """

    def __init__(self, store, observations=None):
        self.store = store
        self.observations = observations or ContextObservations(store)

    def now(self):
        return self.observations.clock()

    def enabled(self):
        try:
            return bool(self.observations.settings()['enabled'])
        except Exception:
            return False

    # --- sources ----------------------------------------------------------

    def _request_source(self, db, job_id, settings):
        """This Work's own owner message as a source: time and edit revision."""
        job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone() if job_id else None
        if not job:
            raise refusal('source_unavailable')
        job = dict(job)
        telegram = str(job.get('channel') or '').startswith('telegram:')
        # A Telegram message keeps its own date (#626); a local message was
        # typed where it was stored.  A missing Telegram date stays unknown.
        at = job.get('source_at') if telegram else (job.get('source_at') or job.get('created'))
        if at is None:
            raise refusal('source_time_unknown')
        if at < settings['cutoff']:
            # Sent before the last clear/resume: it cannot recreate context.
            raise refusal('source_unavailable')
        return {'ref': REQUEST_PREFIX + job['id'], 'revision': job.get('source_edited_at') or 0, 'at': float(at)}

    def _observation(self, db, scope, epoch, obs_id, now):
        predicate, identities = self.observations._source_filter(db)
        row = db.execute(f'SELECT * FROM context_observations WHERE id=? AND ({predicate}) '
                         "AND context_epoch=? AND expires_at>? AND state NOT IN ('invalidated','forgotten')",
                         (obs_id, *identities, epoch, now)).fetchone()
        if row is None or row['source_kind'] == 'text_edit':
            return None
        return row

    def _source_live(self, db, scope, epoch, source, now):
        """Is a stored source ref still exactly what the claim was derived from?"""
        ref = source.get('ref', '')
        if ref.startswith(REQUEST_PREFIX):
            job = db.execute('SELECT source_edited_at FROM jobs WHERE id=?', (ref[len(REQUEST_PREFIX):],)).fetchone()
            return job is not None and (job['source_edited_at'] or 0) == source.get('revision')
        if ref.startswith(OBS_PREFIX):
            row = self._observation(db, scope, epoch, ref[len(OBS_PREFIX):], now)
            return row is not None and row['source_revision'] == source.get('revision')
        return False

    def _place_anchor(self, key):
        """A current ``profile.place.*`` Memory row, redacted, or None."""
        if not isinstance(key, str) or not key.startswith(PLACE_KEY_PREFIX):
            return None
        for row in self.store.memories(PROFILE_OWNER, limit=101, key_prefix=PLACE_KEY_PREFIX,
                                      holding_on=owner_today(self.store)):
            if row.get('memory_key') == key:
                label = ' '.join(redact_known_secrets(self.store, row.get('content')).split())[:ANCHOR_CHARS]
                return {'memory_key': key, 'label': label, 'memory_id': row.get('id')}
        return None

    def anchors(self):
        rows = self.store.memories(PROFILE_OWNER, limit=101, key_prefix=PLACE_KEY_PREFIX,
                                      holding_on=owner_today(self.store))
        out = []
        for row in sorted(rows, key=lambda row: row.get('memory_key') or ''):
            key = row.get('memory_key') or ''
            if key.startswith(PLACE_KEY_PREFIX):
                out.append({'ref': PROFILE_PREFIX + key[len('profile.'):],
                            'label': ' '.join(redact_known_secrets(self.store, row.get('content')).split())[:ANCHOR_CHARS]})
        return out

    # --- hypotheses (S1, S4) ----------------------------------------------

    def _live_claims(self, db, scope, settings, now):
        rows = db.execute("SELECT * FROM current_state_claims WHERE owner_key=? AND generation=? AND context_epoch=? "
                          "AND state='current' AND expires_at>? AND effective_until>? ORDER BY effective_from",
                          (*scope, settings['epoch'], now, now)).fetchall()
        claims = []
        for row in rows:
            sources = json.loads(row['source_refs_json'])
            if not all(self._source_live(db, scope, settings['epoch'], source, now) for source in sources):
                # A corrected, edited, cleared or expired source invalidates
                # exactly the hypotheses derived from it.
                db.execute("UPDATE current_state_claims SET state='invalidated' WHERE id=?", (row['id'],))
                continue
            value = json.loads(row['value_json'])
            claims.append({'id': row['id'], 'predicate': row['predicate'], 'value': value.get('value', ''),
                           'place_ref': value.get('place_ref'), 'kind': row['kind'], 'sources': sources,
                           'effective_from': row['effective_from'], 'effective_until': row['effective_until'],
                           'end': min(row['effective_until'], row['expires_at']), 'expires_at': row['expires_at']})
        return mark_conflicts(claims)

    def _sent_changes(self, since, now):
        """#1484: external changes Still observed sent between ``since`` and ``now`` (any Work), oldest first."""
        try:
            with self.store.db() as db:
                rows = db.execute("SELECT created,detail FROM tool_events WHERE tool='api_dispatch' AND status='observed' "
                                  'AND created>? AND created<=? ORDER BY id DESC LIMIT 20', (since, now)).fetchall()
        except Exception:
            return []
        changes = []
        for row in reversed(rows):
            try:
                evidence = json.loads(row['detail']).get('evidence') or {}
            except (TypeError, ValueError, AttributeError):
                continue
            changes.append({'at': row['created'], 'service': str(evidence.get('identity') or ''),
                            'operation': str(evidence.get('operation') or '')})
        return changes

    def hypotheses(self, now=None):
        """Live hypotheses of the current owner and epoch (empty while paused)."""
        now = self.now() if now is None else now
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            settings = self.observations.settings(db)
            if not settings['enabled']:
                return []
            return self._live_claims(db, _owner_scope(db), settings, now)

    def propose(self, job_id, args, now=None):
        """Validate and record one model-proposed hypothesis for this Work.

        Returns a plain result either way: a refused proposal is reported to
        the model (``recorded: False`` with a typed reason) and never blocks
        the rest of the turn or fabricates a remembered fact.
        """
        now = self.now() if now is None else now
        try:
            return self._propose(job_id, args, now)
        except ContextRefusal as exc:
            return {'recorded': False, 'reason': exc.code, 'message': str(exc)}

    def _propose(self, job_id, args, now):
        predicate = args.get('predicate')
        if predicate not in PREDICATES:
            raise refusal('unsupported_predicate')
        # Pilot boundary 1: a stored secret or credential shape never becomes
        # a stored or returned hypothesis value.
        value = ' '.join(redact_known_secrets(self.store, args.get('value') or '').split())
        if predicate == 'work_mode' and value not in WORK_MODES:
            raise refusal('invalid_value')
        if len(value) > VALUE_CHARS or (not value and not args.get('place_ref')):
            raise refusal('invalid_value')
        source_arg = args.get('source') or CURRENT_REQUEST
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            settings = self.observations.settings(db)
            if not settings['enabled']:
                raise refusal('context_paused')
            scope = _owner_scope(db)
            epoch = settings['epoch']
            if source_arg == CURRENT_REQUEST:
                source = self._request_source(db, job_id, settings)
                kind = 'owner_statement_interpretation'
            elif isinstance(source_arg, str) and source_arg.startswith(OBS_PREFIX):
                row = self._observation(db, scope, epoch, source_arg[len(OBS_PREFIX):], now)
                if row is None:
                    raise refusal('source_unavailable')
                source = {'ref': source_arg, 'revision': row['source_revision'], 'at': row['observed_at']}
                kind = 'source_report' if predicate == 'current_place' and args.get('place_ref') == source_arg \
                    and row['source_kind'] in POSITION_KINDS else 'inferred'
            else:
                # A state:, an assistant summary or any other text is not new
                # independent evidence (CT-11).
                raise refusal('unsupported_source')
            if source['at'] > now + CLOCK_SKEW_SECONDS:
                raise refusal('source_unavailable')
            place_ref = args.get('place_ref') or None
            if place_ref is not None:
                if place_ref.startswith(OBS_PREFIX):
                    if self._observation(db, scope, epoch, place_ref[len(OBS_PREFIX):], now) is None:
                        raise refusal('invalid_place_ref')
                elif not (place_ref.startswith(PROFILE_PREFIX)
                          and self._place_anchor('profile.' + place_ref[len(PROFILE_PREFIX):])):
                    raise refusal('invalid_place_ref')
            until = parse_until(args.get('until'), predicate, kind, source['at'], settings['timezone'], now)
            # A claim derived from an observation - as its source or as the
            # place it names - never outlives that observation's own validity,
            # whatever its kind; a stale position cannot found a current place.
            for ref in {source_arg if source['ref'].startswith(OBS_PREFIX) else None, place_ref}:
                if not (isinstance(ref, str) and ref.startswith(OBS_PREFIX)):
                    continue
                row = self._observation(db, scope, epoch, ref[len(OBS_PREFIX):], now)
                if row['source_kind'] in POSITION_KINDS:
                    if row['valid_until'] is None or row['valid_until'] <= now:
                        if predicate == 'current_place' or ref == source_arg:
                            raise refusal('source_stale')
                        continue
                    until = min(until, row['valid_until'])
                until = min(until, row['expires_at'])
            effective_from = min(source['at'], now)
            new = {'predicate': predicate, 'value': value, 'place_ref': place_ref, 'effective_from': effective_from,
                   'end': until}
            live = self._live_claims(db, scope, settings, now)
            for claim in live:
                if claim['predicate'] == predicate and (claim['value'], claim['place_ref']) == (value, place_ref) \
                        and any(s['ref'] == source['ref'] for s in claim['sources']):
                    # The same proposition from the same source: no second row,
                    # no double evidence.
                    return self._result(claim, duplicate=True)
            superseded = []
            wanted = args.get('supersedes') or None
            if wanted is not None:
                target = next((c for c in live if STATE_PREFIX + c['id'] == wanted), None)
                if target is None or target['predicate'] != predicate or kind != 'owner_statement_interpretation':
                    raise refusal('invalid_supersedes')
                superseded.append(target['id'])
            if kind == 'owner_statement_interpretation':
                # The owner's later statement of the same proposition over an
                # overlapping interval corrects their earlier one; a report or
                # an inference never overrides the owner (it stays a conflict).
                superseded += [c['id'] for c in live if c['predicate'] == predicate and c['id'] not in superseded
                               and c['kind'] == 'owner_statement_interpretation' and overlaps(c, new)
                               and c['sources'][0].get('at', 0) <= source['at']]
            for claim_id in superseded:
                db.execute("UPDATE current_state_claims SET state='superseded' WHERE id=?", (claim_id,))
            claim_id = str(uuid.uuid4())
            expires_at = source['at'] + RETENTION_SECONDS
            db.execute('INSERT INTO current_state_claims VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                       (claim_id, *scope, epoch, predicate, json.dumps({'value': value, 'place_ref': place_ref}),
                        kind, json.dumps([source]), effective_from, until, expires_at, 1,
                        STATE_PREFIX + superseded[0] if superseded else None, 'current', job_id, now))
        return self._result({'id': claim_id, 'predicate': predicate, 'value': value, 'place_ref': place_ref,
                             'kind': kind, 'effective_from': effective_from, 'effective_until': until,
                             'end': min(until, expires_at), 'sources': [source]},
                            superseded=[STATE_PREFIX + item for item in superseded])

    def local_zone(self, settings=None):
        """The zone the turn's clock is read in: the owner's setting, else the host's (#804), else None."""
        settings = self.observations.settings() if settings is None else settings
        tz = zone(settings['timezone'])
        if tz is None:
            try:
                _name, tz = host_zone(self.store)
            except Exception:
                tz = None
        return tz

    # --- the running situation note (SITUATION-01, #1004) ------------------

    def situation(self, now=None):
        """The live situation note ``{'ref', 'value', 'at', 'sources'}`` or None (off, cleared, expired or none)."""
        for claim in self.hypotheses(now):
            if claim['predicate'] == SITUATION:
                return {'ref': STATE_PREFIX + claim['id'], 'value': claim['value'],
                        'at': max(source.get('at', 0) for source in claim['sources']), 'sources': claim['sources']}
        return None

    def situation_turns(self, job_id, now=None):
        """The Works a rewrite from ``job_id`` folds in: ``[{'id', 'local', 'message', 'response'}]``, oldest first.

        The upkeep runs the newest pending Work first (#876), so the Works that
        finished since the live note - or, with none, within ``SITUATION_SECONDS``
        - and before ``job_id`` are given to the same judgment instead of being
        lost (#1005 review).  At most ``SITUATION_TURNS``; preparation runs and
        the live note's own sources are left out.  Raw texts: the caller applies
        the stored-secret redaction.
        """
        now = self.now() if now is None else now
        job = self.store.job(job_id) if job_id else None
        if not job:
            return []
        live = self.situation(now)
        start = live['at'] if live else now - SITUATION_SECONDS
        noted = {source.get('ref') for source in (live or {}).get('sources', ())}
        from .quickstart_store import forgotten_turn
        with self.store.db() as db:
            rows = [dict(row) for row in db.execute(
                # #367: what the owner forgot of a Work is not read back into the day's note.
                f"SELECT id,CASE WHEN {forgotten_turn('user')} THEN '' ELSE message END AS message,"
                f"CASE WHEN {forgotten_turn('assistant')} THEN '' ELSE response END AS response,created,source_at,channel "
                "FROM jobs WHERE created>=? AND created<? AND id!=? "
                "AND request_key NOT LIKE 'preparation:%' ORDER BY created DESC LIMIT ?",
                (start, job['created'], job_id, SITUATION_TURNS + len(noted)))]
            settings = self.observations.settings(db)
        tz = self.local_zone(settings)
        turns = []
        for row in reversed(rows):
            if REQUEST_PREFIX + row['id'] in noted:
                continue
            # #1647: the date too - the note's window can cross local midnight, where a bare time
            # leaves which day a "tomorrow" in that turn meant unknown.
            # Dated by when the owner wrote it (a Telegram source date; unknown stays unlabelled).
            written = job_written_at(row)
            local = datetime.fromtimestamp(written, tz).strftime('%Y-%m-%d %H:%M %a') if tz and written else ''
            turns.append({'id': row['id'], 'local': local, 'message': str(row['message'] or '')[:SITUATION_TURN_CHARS],
                          'response': str(row['response'] or '')[:SITUATION_TURN_CHARS]})
        return turns[-SITUATION_TURNS:]

    def note_situation(self, job_id, text, now=None, folded=()):
        """Record the upkeep's running note of the owner's day, sourced from Work ``job_id``.

        The source is the Work's own owner message, so an edit invalidates the
        note and a message sent before the last clear cannot write one.  The
        note supersedes every live note, except that a note written from a
        later message is never replaced by one from an earlier message (an
        older upkeep that ran late).  A rewrite carries details forward, so its
        sources are its own message, the live note's still-valid sources and
        the ``folded`` Works' messages: an edit to any of them invalidates it
        (#1005 review).  Stored secrets are removed first; the text is bounded.
        Returns a plain result; a refusal never raises.
        """
        now = self.now() if now is None else now
        text = ' '.join(redact_known_secrets(self.store, text or '').split())
        if len(text) > SITUATION_CHARS:
            text = text[:SITUATION_CHARS - 1].rstrip() + '…'
        try:
            if not text:
                raise refusal('situation_empty')
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                settings = self.observations.settings(db)
                if not settings['enabled']:
                    raise refusal('context_paused')
                scope = _owner_scope(db)
                source = self._request_source(db, job_id, settings)
                if source['at'] > now + CLOCK_SKEW_SECONDS:
                    raise refusal('source_unavailable')
                live = [claim for claim in self._live_claims(db, scope, settings, now) if claim['predicate'] == SITUATION]
                if any(item.get('at', 0) > source['at'] for claim in live for item in claim['sources']):
                    raise refusal('situation_newer')
                sources = {source['ref']: source}
                for claim in live:
                    sources.update((item['ref'], item) for item in claim['sources'] if item['ref'] not in sources)
                for other in folded:
                    try:
                        item = self._request_source(db, other, settings)
                    except ContextRefusal:
                        continue
                    sources.setdefault(item['ref'], item)
                until = min(now + SITUATION_SECONDS, source['at'] + RETENTION_SECONDS)
                if until <= now:
                    raise refusal('invalid_interval')
                superseded = [claim['id'] for claim in live]
                for claim_id in superseded:
                    db.execute("UPDATE current_state_claims SET state='superseded' WHERE id=?", (claim_id,))
                claim_id = str(uuid.uuid4())
                db.execute('INSERT INTO current_state_claims VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           (claim_id, *scope, settings['epoch'], SITUATION, json.dumps({'value': text, 'place_ref': None}),
                            SITUATION_KIND, json.dumps(list(sources.values())), min(source['at'], now), until,
                            source['at'] + RETENTION_SECONDS, 1,
                            STATE_PREFIX + superseded[0] if superseded else None, 'current', job_id, now))
        except ContextRefusal as exc:
            return {'recorded': False, 'reason': exc.code}
        return {'recorded': True, 'state_ref': STATE_PREFIX + claim_id, 'chars': len(text),
                'superseded': [STATE_PREFIX + item for item in superseded], 'until': iso(until)}

    @staticmethod
    def _result(claim, duplicate=False, superseded=()):
        # ``state_ref`` names the hypothesis; ``ref`` is reserved for the loop's
        # call id that a ``finish`` claim cites (#657).
        result = {'recorded': True, 'state_ref': STATE_PREFIX + claim['id'], 'predicate': claim['predicate'],
                  'value': claim['value'], 'kind': claim['kind'], 'until': iso(claim['end']),
                  'note': 'A revisable, source-qualified hypothesis for the stated interval. It is not Memory, '
                          'not a profile fact and not verified GPS.'}
        if claim.get('place_ref'):
            result['place_ref'] = claim['place_ref']
        if duplicate:
            result['duplicate'] = True
        if superseded:
            result['superseded'] = list(superseded)
        return result

    # --- location refs at dispatch (S3 under the pilot) --------------------

    def keep_place_resolution(self, ref, memory_id, location):
        """Keep the first valid geocode for this revision of a saved place."""
        from .local_tools import PLACE_RESOLVER_REVISION, _check_coordinates

        if not isinstance(ref, str) or not ref.startswith(PROFILE_PREFIX) or not isinstance(location, dict):
            return
        anchor = self._place_anchor('profile.' + ref[len(PROFILE_PREFIX):])
        if anchor is None or anchor['memory_id'] != memory_id:
            return
        latitude, longitude = location.get('latitude'), location.get('longitude')
        try:
            _check_coordinates(latitude, longitude)
        except ValueError:
            return
        region = {key: redact_known_secrets(self.store, location[key])
                  for key in ('name', 'country', 'country_code', 'admin1', 'admin2', 'admin3', 'admin4')
                  if isinstance(location.get(key), str) and location[key]}
        with self.store.db() as db:
            # A correction or deletion may have arrived since the anchor check.
            # #1514: a geocode kept by an older resolver revision is replaced; a current one is kept.
            db.execute("INSERT INTO place_resolutions SELECT id, memory_key, ?, ?, ?, ?, ? FROM memories "
                       "WHERE id=? AND memory_key=? AND state='current' ON CONFLICT(memory_id) DO UPDATE SET "
                       "latitude=excluded.latitude, longitude=excluded.longitude, region_json=excluded.region_json, "
                       "resolved_at=excluded.resolved_at, resolver=excluded.resolver "
                       "WHERE place_resolutions.resolver IS NULL OR place_resolutions.resolver<excluded.resolver",
                       (latitude, longitude, json.dumps(region, ensure_ascii=False), self.now(), PLACE_RESOLVER_REVISION,
                        memory_id, anchor['memory_key']))

    def resolve_location(self, job_id, ref, now=None):
        """The admitted source behind one opaque location ref, checked now.

        ``obs:<id>``: a #626 observation of the current owner, epoch and
        generation, usable for this Work (context on, or requested for this
        task), unexpired; a position must still be fresh.  Returns rounded
        coordinates.  ``profile:place.<name>``: a current ``profile.place.*``
        Memory anchor, redacted; returns its label and any kept geocode for
        that Memory row.  Anything else refuses.
        """
        now = self.now() if now is None else now
        if not isinstance(ref, str):
            raise refusal('location_ref_unknown')
        if ref.startswith(PROFILE_PREFIX):
            anchor = self._place_anchor('profile.' + ref[len(PROFILE_PREFIX):])
            if anchor is None or not anchor['label'].strip() or anchor['label'] == '[redacted]':
                raise refusal('location_ref_unknown')
            from .local_tools import PLACE_RESOLVER_REVISION
            with self.store.db() as db:
                # #1514: one kept by an older resolver revision is resolved by name again.
                kept = db.execute('SELECT latitude, longitude, region_json FROM place_resolutions WHERE memory_id=? '
                                  'AND resolver>=?', (anchor['memory_id'], PLACE_RESOLVER_REVISION)).fetchone()
            source = {'ref': ref, 'kind': 'profile_place_anchor'}
            if kept is not None:
                return {'label': anchor['label'], 'latitude': approx(kept['latitude']),
                        'longitude': approx(kept['longitude']), 'region': json.loads(kept['region_json']),
                        'source': {**source, 'resolved': 'kept',
                                   'basis': "owner-saved place's stored geocode, not a measured position"}}
            return {'label': anchor['label'], 'memory_id': anchor['memory_id'],
                    'source': {**source, 'resolved': 'by_name',
                               'basis': 'owner-saved place (canonical Memory), not a measured position'}}
        if not ref.startswith(OBS_PREFIX):
            raise refusal('location_ref_unknown')
        obs_id = ref[len(OBS_PREFIX):]
        entry = next((e for e in self.observations.usable(now=now, job_id=job_id) if e['id'] == obs_id), None)
        if entry is None or entry['kind'] == 'text_edit':
            raise refusal('location_ref_unknown' if self.enabled() else 'context_paused')
        payload = entry['payload']
        if entry['kind'] in POSITION_KINDS and entry['freshness'] != 'fresh':
            raise refusal('location_stale')
        basis = ('sender-reported position, not verified GPS' if entry['kind'] in POSITION_KINDS
                 else 'a place the owner shared, not their measured position')
        return {'latitude': approx(payload['latitude']), 'longitude': approx(payload['longitude']),
                'label': payload.get('label') or '',
                'source': {'ref': ref, 'kind': entry['kind'], 'freshness': entry['freshness'],
                           'age_seconds': max(0, int(now - entry['observed_at'])), 'basis': basis}}

    def ref_revision(self, ref):
        """The current revision of the source behind a location ref, or None.

        ``obs:<id>`` -> the observation's source revision (a new live point
        is a new revision); ``profile:place.<name>`` -> the current Memory row
        id (a correction supersedes the row).  The loop keys a repeated
        ``weather(location_ref)`` on it, so the same ref is a repeat only
        while its source is unchanged (#657 path keys).
        """
        if not isinstance(ref, str):
            return None
        if ref.startswith(PROFILE_PREFIX):
            anchor = self._place_anchor('profile.' + ref[len(PROFILE_PREFIX):])
            return None if anchor is None else 'memory:' + str(anchor['memory_id'])
        if ref.startswith(OBS_PREFIX):
            with self.store.db() as db:
                row = db.execute('SELECT source_revision, context_epoch FROM context_observations WHERE id=?',
                                 (ref[len(OBS_PREFIX):],)).fetchone()
            return None if row is None else f"{row['context_epoch']}:{row['source_revision']}"
        return None

    # --- snapshot (S2) -----------------------------------------------------

    def snapshot(self, job_id=None, now=None):
        """The bounded current-context snapshot for one Work, or None.

        With context use off only a location explicitly requested for this
        Work (task scope) is shown (CT-18); otherwise the snapshot is the clock
        only (#804): as_of, the zone and the local date, time and weekday - no
        location, anchor or hypothesis.  The zone is the owner's setting, else
        the host's (``timezone_source: host``).
        """
        now = self.now() if now is None else now
        settings = self.observations.settings()
        observations = [e for e in self.observations.usable(now=now, job_id=job_id) if e['kind'] != 'text_edit']
        enabled = settings['enabled']
        # #1308: to the minute, like local_time; seconds made the #1261 early plan's inputs differ every time.
        snap = {'version': SNAPSHOT_VERSION, 'as_of': iso(now - now % 60), 'timezone': settings['timezone'] or 'unknown'}
        tz = zone(settings['timezone'])
        if tz is None:
            # #804: the turn always knows the time; the host's zone, said to be the host's.
            try:
                snap['timezone'], tz = host_zone(self.store)
                snap['timezone_source'] = 'host'
            except Exception:
                tz = None
        job = self.store.job(job_id) if job_id else None
        if tz is not None:
            local = datetime.fromtimestamp(now, tz)
            snap['local_time'] = local.isoformat(timespec='minutes') + ' ' + local.strftime('%a')
            # #1647: a message written before local midnight and read after it; its relative days
            # (today, tomorrow) keep that date, so the turn is told when it was written.
            written = written_local_time(job_written_at(job), tz, now) if job else ''
            if written:
                snap['request_local_time'] = written
        if not enabled and not observations:
            return snap
        if job:
            telegram = str(job.get('channel') or '').startswith('telegram:')
            sent = job.get('source_at') if telegram else (job.get('source_at') or job.get('created'))
            snap['request_sent_at'] = iso(sent) if sent else 'unknown'
        hypotheses = []
        if enabled:
            claims = self.hypotheses(now)
            sent = self._sent_changes(min((c['effective_from'] for c in claims), default=now), now) if claims else []
            for claim in claims:
                item = {'ref': STATE_PREFIX + claim['id'], 'predicate': claim['predicate'], 'value': claim['value'],
                        'kind': claim['kind'], 'state': claim['state'], 'since': iso(claim['effective_from']),
                        'until': iso(claim['end']), 'sources': [s['ref'] for s in claim['sources']]}
                if claim.get('place_ref'):
                    item['place_ref'] = claim['place_ref']
                # #1484: external changes Still sent after this hypothesis began, so a later run re-reads
                # what they may have changed instead of repeating the hypothesis as current.
                later = [change for change in sent if change['at'] > claim['effective_from']][-CHANGES_SHOWN:]
                if later:
                    item['changes_since'] = [{'sent_at': iso(change['at']), 'service': change['service'],
                                              'operation': change['operation']} for change in later]
                hypotheses.append(item)
        locations = []
        for entry in observations:
            payload = entry['payload']
            status = entry['freshness'] if entry['state'] != 'ended' else 'stale'
            item = {'ref': OBS_PREFIX + entry['id'], 'kind': entry['kind'], 'status': status,
                    'age_min': max(0, int((now - entry['observed_at']) // 60)),
                    'approx': f"{approx(payload['latitude'])},{approx(payload['longitude'])}"}
            if payload.get('accuracy_m') is not None:
                item['accuracy_m'] = int(payload['accuracy_m'])
            if payload.get('label'):
                item['label'] = payload['label']
            if entry['state'] == 'ended':
                item['live'] = 'ended'
            if payload.get('time_uncertain'):
                item['time_uncertain'] = True
            locations.append(item)
        anchors = self.anchors() if enabled else []
        # Priority when the budget binds: hypotheses, fresh/reference places,
        # anchors, then stale last-known positions.
        fresh = [item for item in locations if item['status'] != 'stale']
        stale = [item for item in locations if item['status'] == 'stale']
        ranked = [('hypotheses', item) for item in hypotheses] + [('locations', item) for item in fresh] + \
                 [('anchors', item) for item in anchors] + [('locations', item) for item in stale]
        ranked = ranked[:SNAPSHOT_ENTRIES]
        while True:
            body = dict(snap)
            for section in ('hypotheses', 'locations', 'anchors'):
                items = [item for name, item in ranked if name == section]
                if items:
                    body[section] = items
            text = render(body)
            if len(text.encode()) <= SNAPSHOT_BYTES or not ranked:
                return body if len(text.encode()) <= SNAPSHOT_BYTES else None
            ranked.pop()

    def render(self, job_id=None, now=None):
        """The section text for one Work; records what location text it exposed."""
        body = self.snapshot(job_id, now)
        if body and job_id:
            self._record_exposures(job_id, body, self.now() if now is None else now)
        return render(body) if body else None

    # --- exposed location text (finding on #670) ----------------------------

    def _record_exposures(self, job_id, body, now):
        """Remember, per Work, the exact location strings this snapshot showed
        the worker and the source revision each came from, so a lookup
        dispatched after a pause, clear or correction can withdraw them."""
        rows = []
        by_id = {'obs:' + e['id']: e for e in self.observations.usable(now=now, job_id=job_id)}
        for item in body.get('locations', []):
            entry = by_id.get(item['ref'])
            if entry is None:
                continue
            lat, lon = item['approx'].split(',')
            strings = [item['approx'], f'{lat}, {lon}', f'{lat} {lon}', lat, lon]
            if item.get('label'):
                strings.append(item['label'])
            rows.append((item['ref'], str(entry['revision']), strings))
        for item in body.get('anchors', []):
            rows.append((item['ref'], str(self.ref_revision(item['ref'])), [item['label']]))
        for item in body.get('hypotheses', []):
            if item['predicate'] == 'current_place' and item.get('value'):
                rows.append((item['ref'], '1', [item['value']]))
        if not rows:
            return  # #804: a clock-only snapshot exposed no location text.
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for ref, revision, strings in rows:
                db.execute('INSERT OR REPLACE INTO current_context_exposures VALUES (?,?,?,?,?)',
                           (job_id, ref, revision, json.dumps(sorted({s for s in strings if s.strip()}),
                                                              ensure_ascii=False), now))

    def withdrawn_strings(self, job_id, now=None, rows=None):
        """Exposed location strings of this Work whose source is no longer valid.

        Deterministic, no judgment: a context source (observation or
        hypothesis) is withdrawn when context is paused or cleared, the source
        expired or was re-paired away, or its revision changed; a saved-place
        anchor when its Memory row was deleted or corrected (canonical Memory
        is not paused with current context).  A string a still-valid source
        also carries stays usable.  ``rows`` are this Work's ``exposure_rows``
        when the caller already read them.
        """
        now = self.now() if now is None else now
        if rows is None:
            rows = exposure_rows(self.store, job_id)
        if not rows:
            return []
        usable = {'obs:' + e['id']: str(e['revision']) for e in self.observations.usable(now=now, job_id=job_id)}
        live = {STATE_PREFIX + c['id'] for c in self.hypotheses(now)}
        valid, gone = set(), set()
        for row in rows:
            ref, strings = row['source_ref'], json.loads(row['strings_json'])
            if ref.startswith(OBS_PREFIX):
                ok = usable.get(ref) == row['revision']
            elif ref.startswith(STATE_PREFIX):
                ok = ref in live
            else:
                ok = str(self.ref_revision(ref)) == row['revision']
            (valid if ok else gone).update(strings)
        return sorted(gone - valid)

    def status(self, now=None):
        """#626 status plus the live hypotheses the owner can inspect."""
        status = self.observations.status(now)
        status['hypotheses'] = [{'ref': STATE_PREFIX + claim['id'], 'predicate': claim['predicate'],
                                 'value': claim['value'], 'place_ref': claim.get('place_ref'), 'kind': claim['kind'],
                                 'state': claim['state'], 'until': claim['end']}
                                for claim in self.hypotheses(now)]
        return status


#: #1484: at most this many later external changes are listed on one hypothesis.
CHANGES_SHOWN = 3

LEGEND = ('Refs are opaque. Pass a location ref to weather(location_ref) instead of asking again; a profile: ref is '
          'a saved place. status fresh = a recent sender-reported position (not verified GPS); stale = last known, '
          'not current; reference = a place that was shared, not where the owner is. hypotheses are revisable '
          'interpretations for their interval, not Memory; record or correct today\'s situation with '
          'propose_current_state. A situation hypothesis is the assistant\'s own running note of the owner\'s day '
          'so far, summarised from earlier messages: background, not the owner\'s words. changes_since lists external '
          'changes Still sent after a hypothesis began; read again what they may have changed before stating it as current.')


#: #804: the legend and keys of a clock-only snapshot (context off: no refs to explain).
CLOCK_LEGEND = 'The clock at this turn: local_time is the local date, time and weekday in timezone.'
CLOCK_KEYS = frozenset({'version', 'as_of', 'timezone', 'timezone_source', 'local_time', 'request_local_time'})
#: #1647: said only when the snapshot carries ``request_local_time``.
WRITTEN_LEGEND = ('request_local_time is when the owner wrote this message, on an earlier local date than '
                  'local_time: a relative day in it (today, tomorrow, tonight) means that day as of request_local_time.')


def render(body):
    """The section text: one legend line and the compact JSON snapshot."""
    legend = CLOCK_LEGEND if set(body) <= CLOCK_KEYS else LEGEND
    if 'request_local_time' in body:
        legend += ' ' + WRITTEN_LEGEND
    return legend + '\n' + json.dumps(body, ensure_ascii=False, separators=(',', ':'))


def without_moving_clock(text):
    """The section text as the #1261 early plan's reuse check compares it (#384).

    ``as_of``, the time of day in ``local_time`` and each location's ``age_min`` move by
    themselves while one Work is routed.  The local date, the weekday and every other value
    stay, so a midnight crossing or a real change still asks the plan again.  Text whose
    snapshot line does not parse (cut or redacted) is returned unchanged.
    """
    lines = (text or '').split('\n')
    for index, line in enumerate(lines):
        if not line.startswith('{'):
            continue
        try:
            body = json.loads(line)
        except ValueError:
            return text
        if not isinstance(body, dict):
            return text
        body.pop('as_of', None)
        local = body.get('local_time')
        if isinstance(local, str):
            body['local_time'] = local.split('T')[0] + ' ' + local.rsplit(' ', 1)[-1]
        for item in body.get('locations') or []:
            if isinstance(item, dict):
                item.pop('age_min', None)
        lines[index] = json.dumps(body, ensure_ascii=False, separators=(',', ':'))
        return '\n'.join(lines)
    return text
