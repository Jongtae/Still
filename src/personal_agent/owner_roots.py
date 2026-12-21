"""Owner roots (#1704, C17 as amended by #1703): where order and payment authority comes from.

A **root** is an owner command (the owner's typed words, or an owner act accepting one row) or an owner
standing delegation (set in Settings on this computer).  Every derived ``preparations`` row points at
exactly one root (``preparations.root_id``) or at none; its payment authority is its root's, narrowed by
the row's own ``standing_end``, and never more.  Work Still starts on its own has no row root: it may act
only under a standing delegation whose scope covers the action.

Adapted from delegation chains rooted at the principal with attenuation (RFC 8693 ``act``; UCAN and
Biscuit) and from Kubernetes ``ownerReferences``: one owner per dependent, revocation at the owner.  No
tokens: nothing here crosses a trust boundary.  Only owner paths call the creating functions; no worker
tool, package or runtime writes this table, and no tool argument is read as a root.

The scope is generic over effect kinds (the payment gate's action names); code never names a site,
provider or task (C16).  No model, no network.
"""
import json
import math
import uuid
from datetime import datetime, timezone
from decimal import Decimal

KIND_COMMAND, KIND_STANDING = 'command', 'standing'
VIA_TYPED, VIA_ACCEPTANCE, VIA_SETTINGS = 'owner-typed', 'owner-acceptance', 'owner-settings'
#: The effect kinds a standing delegation may name: the payment gate's action names, every browser step
#: counted as one kind.  A delegation naming anything else is refused when it is set.
EFFECT_KINDS = ('api_request', 'connector_call', 'code_run', 'self_set_write', 'line_action', 'browser')
#: C8: a second row under one root authorizing the same exact action this soon is refused as a duplicate.
ROOT_DUPLICATE_SECONDS = 15 * 60
MAX_STANDING = 20
NOTE_MAX_CHARS = 200
#: #1793: how an effect claim names an authority that is not an owner root.  The owner's own typed Work acts
#: with the owner's own standing; a per-action approval authorizes exactly one action.  Neither is a root that
#: work under another root may compensate under (docs/design/effect-compensation-1787.en.md, §1).
OWNER_TYPED_PREFIX, APPROVAL_PREFIX = 'owner-typed:', 'approval:'
#: #1793: why a call that names the effect it compensates (``compensates``) was not sent.
COMPENSATION_TARGET_UNKNOWN = 'compensation_target_unknown'
COMPENSATION_TARGET_NOT_APPLIED = 'compensation_target_not_applied'
COMPENSATION_NOT_CONTRACTION = 'compensation_not_contraction'
COMPENSATION_EXISTS = 'compensation_exists'
COMPENSATION_OUTSIDE_ROOT = 'compensation_outside_root'
#: The reason ``compensation_refusal`` gives when the run's own root covers the call but the original was not
#: placed under it (design §2 rule 6): the call may go unlinked, judged as an order under the run's root.
OTHER_ROOT = 'other_root'
#: #1832 (D3 A): the loss caps a standing delegation may carry, measured from its linked line's ledger.
LOSS_PCTS = ('day_loss_pct', 'cumulative_loss_pct')
LOSS_CAPS = ('day_loss_limit', 'cumulative_loss_limit', *LOSS_PCTS)
LINE_ID_MAX_CHARS = 64
#: Why a delegation bound to a line does not cover a new state-changing action now (``bounds_refusal``).
LOSS_CAP_DAY, LOSS_CAP_CUMULATIVE = 'loss_cap_day', 'loss_cap_cumulative'
CAP_WINDOWS = {LOSS_CAP_DAY: 'day', LOSS_CAP_CUMULATIVE: 'cumulative'}
LOSS_UNKNOWN, LINE_NOT_ACTIVE = 'loss_unknown', 'line_not_active'
#: The window a cumulative cap's trip is kept for: it holds until the owner sets a new delegation.
CUMULATIVE_WINDOW = 'cumulative'

TABLE_SQL = '''
CREATE TABLE IF NOT EXISTS owner_roots(id TEXT PRIMARY KEY, kind TEXT NOT NULL, via TEXT NOT NULL,
    source_work TEXT, source_row TEXT, effects TEXT, capabilities TEXT, amount_limit REAL, ends_at REAL,
    revoked_at REAL, revoked_reason TEXT, note TEXT, created_at REAL NOT NULL, replaces TEXT, line_id TEXT,
    day_loss_limit REAL, cumulative_loss_limit REAL, day_loss_pct REAL, cumulative_loss_pct REAL);
CREATE INDEX IF NOT EXISTS owner_roots_source_row ON owner_roots(source_row);
CREATE INDEX IF NOT EXISTS owner_roots_kind ON owner_roots(kind, revoked_at);
'''
#: #1832: one row per delegation, cap and window the cap was reached in (or the loss was unknown in).  A reached
#: cap is a latch, the kill switch of broker pre-trade controls: it holds for the rest of its window (the day, or
#: for a cumulative cap until the owner sets a new delegation) even if the measured loss recovers, across restarts.
#: ``limits`` names the window's limits (amount, share) it reached; NULL, from before #1927, means any of them.
#: The row is also the "told once" record: the owner is told when it is first written.
TRIPS_SQL = '''
CREATE TABLE IF NOT EXISTS owner_root_cap_trips(root_id TEXT NOT NULL, cap TEXT NOT NULL, win TEXT NOT NULL,
    line_id TEXT, loss TEXT, cap_limit REAL, created_at REAL NOT NULL, limits TEXT,
    PRIMARY KEY(root_id, cap, win));
'''
#: #1849 (D11): the owner's continue past a reached loss cap of one standing delegation, one row per delegation, cap
#: and settlement day.  Only the authenticated owner-interaction path writes it (the owner's own typed words judged to
#: ask for exactly this, or the cap notice's button); it lifts that one delegation's one cap for that one day and
#: nothing else.  The row is the owner evidence: which path (``via``) and which Work or notice (``source``).
CONTINUES_SQL = '''
CREATE TABLE IF NOT EXISTS delegation_cap_continues(root_id TEXT NOT NULL, cap TEXT NOT NULL, win TEXT NOT NULL,
    via TEXT NOT NULL, source TEXT, created_at REAL NOT NULL, PRIMARY KEY(root_id, cap, win));
'''
#: How an owner continue reached Still: the owner's typed words, or the cap notice's button.
CONTINUE_VIA = (VIA_TYPED, 'owner-button')


def migrate(db):
    """Add the columns a store created before them lacks."""
    present = {row[1] for row in db.execute('PRAGMA table_info(owner_roots)')}
    for column, kind in (('replaces', 'TEXT'), ('line_id', 'TEXT'), *((key, 'REAL') for key in LOSS_CAPS)):
        if column not in present:
            db.execute(f'ALTER TABLE owner_roots ADD COLUMN {column} {kind}')
    db.executescript(TRIPS_SQL)
    if 'limits' not in {row[1] for row in db.execute('PRAGMA table_info(owner_root_cap_trips)')}:
        db.execute('ALTER TABLE owner_root_cap_trips ADD COLUMN limits TEXT')
    db.executescript(CONTINUES_SQL)


class RootRefusal(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def effect_kind(action):
    """The effect kind of one payment-gate action name."""
    action = str(action or '')
    return 'browser' if action.startswith('browser_') else action


def capability_name(value):
    """A capability name as compared: surrounding space removed, case kept.

    Identities such as connector or set names are case-sensitive (two connections may differ only in case),
    so folding case would let a delegation for one cover the other (Codex P1 on #1723).  Web origins are
    already lower-case from ``site_origin``.
    """
    return (value.strip() or None) if isinstance(value, str) else None


def finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def capability_covers(delegated, capability):
    """Whether one delegated capability name covers the capability an action passes.

    Names match exactly after ``capability_name``.  A delegated web origin also covers the same scheme's
    subdomains (``https://example.test`` covers ``https://pay.example.test``), the way a stored site's
    sign-in covers its subdomains; nothing else is widened.  Generic over sites (C16).
    """
    capability = capability_name(capability)
    if capability is None or delegated is None:
        return False
    if capability == delegated:
        return True
    for scheme in ('https://', 'http://'):
        if delegated.startswith(scheme) and capability.startswith(scheme):
            site, host = delegated[len(scheme):], capability[len(scheme):]
            return bool(site) and '/' not in site and '/' not in host and host.endswith('.' + site)
    return False


def checkable_amount(value):
    return finite_number(value) and value >= 0


def action_amount(values):
    """The amount one action carries, read from what is actually sent, or None (#1709).

    Only a top-level numeric ``amount`` of the sent values (a connector call's input, or a JSON object request
    body) counts.  Nothing an AI declares about the action (a plan, a label, a note) is read: an amount limit
    is checked against the action itself or not at all, and an action without one is not covered by a
    delegation that names a limit (``refusal`` fails closed).  Generic over actions (C16).
    """
    if isinstance(values, (str, bytes)):
        try:
            values = json.loads(values)
        except (ValueError, RecursionError):
            return None
    amount = values.get('amount') if isinstance(values, dict) else None
    if not checkable_amount(amount):
        return None
    # Fail closed when anything else sent is a number: ``amount`` may then be a quantity beside a price
    # (``{"amount": 0.5, "price": 90000000}``), and only the destination knows which.  Generic: no field names.
    others = {key: value for key, value in values.items() if key != 'amount'}
    return None if _carries_number(others) else amount


def _carries_number(value, depth=0):
    if depth > 32:
        return True
    if isinstance(value, bool) or value is None:
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        try:
            float(value.strip().replace(',', ''))
        except ValueError:
            return False
        return True
    if isinstance(value, dict):
        return any(_carries_number(item, depth + 1) for item in value.values())
    if isinstance(value, list):
        return any(_carries_number(item, depth + 1) for item in value)
    return False


def action_key(store, binding):
    """The exact action, without the Work it came from: two rows' runs doing the same thing share it.

    The state digest stays: a browser form submit carries its submitted values there, so two different
    amounts through one form are two actions.  Installation-keyed (``keyed_step_binding``), never a plain
    hash: the digests it covers are hashes of typed text, guessable when short.
    """
    from .browser_session import keyed_step_binding
    return keyed_step_binding(store, {**binding, 'work_id': ''})['digest']


def _row(record):
    if record is None:
        return None
    root = dict(record)
    for key in ('effects', 'capabilities'):
        root[key] = json.loads(root[key]) if root.get(key) else None
    return root


def get(db, root_id):
    if not isinstance(root_id, str) or not root_id:
        return None
    return _row(db.execute('SELECT * FROM owner_roots WHERE id=?', (root_id,)).fetchone())


def stands(root, now):
    """Whether ``root`` still gives authority at ``now``: not revoked and not past its end."""
    return bool(root and root.get('revoked_at') is None
                and (root.get('ends_at') is None or now < root['ends_at']))


def refusal(root, now, kind, capability=None, amount=None):
    """Why ``root`` does not cover one action now (a short code), or None when it does.

    An effect, capability or amount the root names must be shown by the caller; one the caller cannot
    show (no capability or amount passed) is not covered: the check fails closed.
    """
    if not stands(root, now):
        return 'root_ended'
    if root.get('effects') is not None and kind not in root['effects']:
        return 'effect_outside_root'
    if root.get('capabilities') is not None and not any(
            capability_covers(name, capability) for name in root['capabilities']):
        return 'capability_outside_root'
    if root.get('amount_limit') is not None and (
            not checkable_amount(amount) or amount > root['amount_limit']):
        return 'amount_outside_root'
    return None


def same_root(acting, placed):
    """#1793: whether an effect recorded under ``placed`` was placed under the owner root ``acting`` (an id).

    Only an owner root id matches, exactly.  An owner-typed Work's or a per-action approval's record, or an
    effect with no root recorded (one from before #1793), is never "under the same root".
    """
    return (isinstance(acting, str) and isinstance(placed, str) and bool(acting) and acting == placed
            and not placed.startswith((OWNER_TYPED_PREFIX, APPROVAL_PREFIX)))


def compensation_refusal(root, placed, now, kind, capability=None, amount=None):
    """#1793: why a run acting under ``root`` may not compensate an effect placed under ``placed``, or None.

    Attenuation, no new authority (design §2, rules 1, 5 and 6): the run's own root must stand and cover the
    compensation exactly as it would an order (``refusal``), and the original must have been placed under
    that same root.  A run with no standing root (``root`` None) compensates nothing through a link.
    """
    if root is None:
        return 'root_ended'
    code = refusal(root, now, kind, capability, amount)
    if code:
        return code
    return None if same_root(root.get('id'), placed) else OTHER_ROOT


def bounded(root):
    """#1832: whether ``root`` is bound to a line (the line's stop and its loss caps apply to it)."""
    return bool(root) and root.get('line_id') is not None


def capped(root):
    return bool(root) and any(root.get(key) is not None for key in LOSS_CAPS)


def loss_refusal(root, losses):
    """#1832 (D3 A): ``(code, loss)``: why ``root``'s loss caps refuse a new state-changing action, or ``(None, None)``.

    ``losses`` is ``LedgerService.losses_in`` for the root's line (``{source: {'day', 'cumulative'}}``), or None
    when it could not be read.  Fail closed: a cap whose loss the ledger cannot measure (no source, or no value
    the destination reported in the window) refuses.  Losses of several sources add up; a gain in one never
    offsets a loss in another.  Nothing the AI declares and no terms target enters here, so neither can raise a
    cap.  ``loss`` is the measured loss (a ``Decimal``) or None.
    """
    found = reached_caps(root, losses)
    return found[0][:2] if found else (None, None)


def reached_caps(root, losses):
    """#1832: every cap of ``root`` that refuses now, as ``(code, loss, limit)``: reached caps, and ``LOSS_UNKNOWN``
    for a cap whose loss cannot be measured.  Each cap is judged on its own, so a reached cumulative cap is found
    (and latched) even while the day cap is also reached or unmeasurable (Codex P1 on #1845)."""
    reached, _loss_unknown = loss_cap_state(root, losses)
    return reached


def _cap_measurements(losses, window, *, share=False):
    return [item.get(f'{window}_pct', item[window]) if share else item[window]
            for item in (losses or {}).values()]


def share_amount(root, losses, window):
    """The share's current amount, if every source has a positive, comparable capital basis."""
    pct = root.get(f'{window}_loss_pct')
    if pct is None:
        return None
    bases = [item.get('basis') for item in _cap_measurements(losses, window, share=True)]
    if not bases or any(value is None or value <= 0 for value in bases):
        return None
    return sum(bases) * Decimal(str(pct)) / 100


def _limit_state(root, losses, window, key):
    """``(loss, limit, unknown)`` of one configured limit, on its own measurement (a share may start from another base)."""
    share = key in LOSS_PCTS
    limit = share_amount(root, losses, window) if share else root[key]
    measurements = _cap_measurements(losses, window, share=share)
    known = [item['loss'] for item in measurements if not item['unknown'] and item['loss'] is not None]
    unknown = limit is None or not measurements or len(known) < len(measurements)
    # A known subtotal is a lower bound because one source's gain never offsets a loss.
    return (sum(known, Decimal(0)) if known else None), limit, unknown


def _is_reached(loss, limit):
    return limit is not None and loss is not None and loss >= Decimal(str(limit))


def reached_limits(root, losses, cap):
    """#1927: the limits of ``cap``'s window that are reached or cannot be measured now (what a latch is for)."""
    window = CAP_WINDOWS[cap]
    found = []
    for key in (f'{window}_loss_limit', f'{window}_loss_pct'):
        if root.get(key) is not None:
            loss, limit, unknown = _limit_state(root, losses, window, key)
            if unknown or _is_reached(loss, limit):
                found.append(key)
    return tuple(found)


def measured_limits(root, losses):
    """#1948: each configured limit as the gate judges it: ``(cap, window, key, loss, limit, unknown, reached)``."""
    found = []
    for code, window in CAP_WINDOWS.items():
        for key in (f'{window}_loss_limit', f'{window}_loss_pct'):
            if root.get(key) is not None:
                loss, limit, unknown = _limit_state(root, losses, window, key)
                found.append((code, window, key, loss, limit, unknown, _is_reached(loss, limit)))
    return found


def loss_cap_state(root, losses):
    """Return every reached window (or unknown loss), and whether any cap lacks data."""
    found = []
    loss_unknown = False
    for code, window in CAP_WINDOWS.items():
        reached = []
        unknown = False
        for key in (f'{window}_loss_limit', f'{window}_loss_pct'):
            if root.get(key) is None:
                continue
            loss, limit, lacks = _limit_state(root, losses, window, key)
            unknown |= lacks
            if _is_reached(loss, limit):
                reached.append((code, loss, limit))
        if reached:
            found.append(min(reached, key=lambda item: Decimal(str(item[2]))))
        elif unknown:
            found.append((LOSS_UNKNOWN, None, root.get(f'{window}_loss_limit')))
        loss_unknown |= unknown
    return sorted(found, key=lambda item: item[0] == LOSS_UNKNOWN), loss_unknown


def share_start(db, root):
    """Narrowing or changing keeps the original delegation's start."""
    root_id = root.get('narrow') or root.get('change') or root.get('id')
    if root_id is None:
        return root.get('created_at')
    ids = lineage(db, root_id)
    return db.execute(f"SELECT min(created_at) FROM owner_roots WHERE id IN ({','.join('?' * len(ids))})",
                      ids).fetchone()[0]


def lineage(db, root_id):
    """``root_id`` and every root it replaced (a narrowing keeps its predecessor's reached caps)."""
    return [row[0] for row in db.execute(
        'WITH RECURSIVE lineage(id) AS (SELECT ? UNION SELECT r.replaces FROM owner_roots r JOIN lineage l '
        'ON r.id=l.id WHERE r.replaces IS NOT NULL) SELECT id FROM lineage', (root_id,))]


def latch_holds(db, root_id, trip):
    """Whether a latch (``root_id``, ``cap``, ``limits``) still holds for ``root_id`` (#1832, #1927).

    A delegation keeps the latches of those it replaced.  A change that raised or lifted the limit that was reached
    ends its latch: the owner then set another one, and the loss is measured against it.  A window may have an amount
    and a share limit: raising one leaves a latch the other, unraised, also reached.
    """
    window = CAP_WINDOWS[trip['cap']]
    keys = (f'{window}_loss_limit', f'{window}_loss_pct')
    raised, seen, root = set(), set(), get(db, root_id)
    while root is not None and root['id'] not in seen:
        seen.add(root['id'])
        if root['id'] == trip['root_id']:
            limits = trip.get('limits') or [key for key in keys if root.get(key) is not None]
            return not raised or any(key not in raised for key in limits)
        earlier = get(db, root['replaces']) if root.get('replaces') else None
        if earlier is not None:
            raised |= {key for key in keys if _wider(root.get(key), earlier.get(key))}
        root = earlier
    return False


def _wider(limit, earlier):
    """Whether ``limit`` allows more than ``earlier``; None is no limit."""
    return earlier is not None and (limit is None or limit > earlier)


def tripped(db, root_id, windows):
    """#1832: the reached cap whose latch holds for ``root_id`` (or a root it replaced) in ``windows``, or None."""
    return next(iter(tripped_codes(db, root_id, windows)), None)


def tripped_codes(db, root_id, windows):
    """#1849: every reached cap whose latch holds for ``root_id`` (or a root it replaced) in ``windows``, oldest first."""
    ids = lineage(db, root_id)
    found = []
    for row in db.execute(
            f"SELECT root_id,cap,limits FROM owner_root_cap_trips WHERE root_id IN ({','.join('?' * len(ids))}) "
            f"AND cap IN ({','.join('?' * len(CAP_WINDOWS))}) AND win IN ({','.join('?' * len(windows))}) "
            'ORDER BY created_at, rowid', (*ids, *CAP_WINDOWS, *windows)).fetchall():
        trip = {**dict(row), 'limits': (row['limits'] or '').split()}
        if trip['cap'] not in found and latch_holds(db, root_id, trip):
            found.append(trip['cap'])
    return found


def line_sources(db, line_id):
    """#2047: the connections the ledger of ``line_id`` has recorded reads from (its account), oldest name first."""
    if db is None or not line_id or db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_reads'").fetchone() is None:
        return []
    return [row[0] for row in db.execute('SELECT DISTINCT source FROM line_ledger_reads WHERE line_id=? ORDER BY source',
                                         (line_id,))]


def work_line(db, job):
    """#2047: the entrusted line the Work ``job`` runs for, or None (a Work with no request key has none)."""
    if job is None or not job.get('request_key'):
        return None
    from .preparations import line_of_works
    return line_of_works(db, [job])


def account_names(root, db):
    """#2047: the connections a capped delegation's caps hold: those it names, else its line's ledger sources, else
    None (every connection)."""
    names = root.get('capabilities')
    if names is not None or db is None:
        return names
    return line_sources(db, root.get('line_id')) or None


def account_covers(root, capability, *, db=None, line=None):
    """#1849 (D11): whether the account of capped delegation ``root`` takes in an action sent through ``capability``.

    A delegation's account is the connection or capability it names (``capabilities``, compared as the gate compares
    them, ``capability_covers``).  An action whose connection is not known (``capability`` None, e.g. one request
    through two sets) is taken in by every capped delegation: fail closed.
    #2047: a delegation naming none that is bound to a line takes in what that line does: the line's own Works
    (``line``, the acting Work's line) and the connections its ledger reads (``line_sources`` on ``db``).  Until the
    line's ledger has a source, or without ``db``, it takes in every connection, as before (fail closed).  So one
    line's caps never hold another delegation's account, such as a shopping payment or a briefing's page.
    """
    names = root.get('capabilities')
    if capability_name(capability) is None:
        return True
    if names is None:
        sources = line_sources(db, root.get('line_id'))
        if not sources:
            return True
        return line == root['line_id'] or any(capability_covers(name, capability) for name in sources)
    return any(capability_covers(name, capability) for name in names)


def account_delegations(db, now, capability, *, line=None):
    """#1849 (D11): the standing delegations with loss caps whose account takes in ``capability`` now, oldest first.

    A delegation that ended or that the owner revoked sets no cap any more (the owner's own setting ended it).
    ``line`` is the acting Work's line, if any (#2047).
    """
    return [root for root in standing(db, now) if capped(root) and account_covers(root, capability, db=db, line=line)]


def capped_delegations(db, now):
    """#1849 (D11): every standing delegation that carries a loss cap now, oldest first."""
    return [root for root in standing(db, now) if capped(root)]


def continued(db, root_id, window):
    """#1849: the caps of delegation ``root_id`` the owner continued past for the day ``window``.

    A continue is bound to the exact delegation whose cap was reached (Codex P1 on #1850): another delegation's cap
    of the same kind on the same account is not lifted by it, and neither is the delegation a narrowing puts in its
    place (its caps may be stricter; the owner continued past the caps they saw).
    """
    if not root_id or not window:
        return set()
    return {row[0] for row in db.execute('SELECT cap FROM delegation_cap_continues WHERE root_id=? AND win=?',
                                         (root_id, window))}


def record_continue(db, now, caps, window, via, source):
    """#1849: record the owner's continue past ``caps`` (``(root_id, cap)`` pairs) for the day ``window``.

    Returns the pairs written.  Only the owner-interaction paths call this (``PaymentAuthority.continue_caps``).
    ``window`` is a settlement day (``day:<start>``); each row lifts one delegation's one cap for that day, never a
    later day or another delegation, and nothing here touches a root, a line or a cap.
    """
    if via not in CONTINUE_VIA or not isinstance(window, str) or not window.startswith('day:'):
        raise RootRefusal('continue_invalid')
    written = []
    for root_id, cap in caps:
        if cap not in (LOSS_CAP_DAY, LOSS_CAP_CUMULATIVE, LOSS_UNKNOWN) or not isinstance(root_id, str):
            raise RootRefusal('continue_invalid')
        if db.execute('INSERT OR IGNORE INTO delegation_cap_continues(root_id,cap,win,via,source,created_at) '
                      'VALUES (?,?,?,?,?,?)', (root_id, cap, window, via, source, now)).rowcount == 1:
            written.append((root_id, cap))
    return written


def record_trip(db, now, root_id, cap, window, line_id, loss, limit, limits=()):
    """Record one reached cap (or unknown loss) once; True when this call wrote it (the owner is told then).

    ``limits`` (``reached_limits``) are added to a latch already written: another limit of the window may be reached
    while it holds.
    """
    if db.execute('INSERT OR IGNORE INTO owner_root_cap_trips(root_id,cap,win,line_id,loss,cap_limit,created_at,limits) '
                  'VALUES (?,?,?,?,?,?,?,?)', (root_id, cap, window, line_id, str(loss) if loss is not None else None,
                                               str(limit) if isinstance(limit, Decimal) else limit, now,
                                               ' '.join(limits) or None)).rowcount == 1:
        return True
    key = (root_id, cap, window)
    known = db.execute('SELECT limits FROM owner_root_cap_trips WHERE root_id=? AND cap=? AND win=?', key).fetchone()[0]
    if known and not set(limits) <= set(known.split()):
        db.execute('UPDATE owner_root_cap_trips SET limits=? WHERE root_id=? AND cap=? AND win=?',
                   (' '.join(sorted({*known.split(), *limits})), *key))
    return False


def _insert(db, now, **fields):
    root = {'id': uuid.uuid4().hex[:16], 'created_at': now, **fields}
    for key in ('effects', 'capabilities'):
        if root.get(key) is not None:
            root[key] = json.dumps(sorted(set(root[key])))
    db.execute(f"INSERT INTO owner_roots({','.join(root)}) VALUES ({','.join('?' * len(root))})", tuple(root.values()))
    return root['id']


def acceptance_root(db, now, *, source_row, source_work, ends_at):
    """The root of the owner's acceptance of one row (created by ``Preparations`` only)."""
    return _insert(db, now, kind=KIND_COMMAND, via=VIA_ACCEPTANCE, source_row=source_row,
                   source_work=source_work, ends_at=ends_at)


def command_root(db, now, *, work_id, ends_at):
    """The root of one owner-typed Work's command, one per Work.

    The caller has established that the Work is the owner's own typed message and that the owner's own
    words commanded the action (C17 case 3), and ``ends_at`` is the end those words asked for that action
    (#1727, ``Preparations.commanded_end``; None stands until the owner stops it).  One message may command
    several actions with different ends, and they share this root, so each action's own end is its row's
    ``standing_end`` (the caller sets it), and the root's end is the latest of them: a shorter action never
    cuts a longer one's authority, and the root never outlives every end its message's words gave
    (Codex P2 on #1734).  Roots recorded before #1727 have no end and keep it.
    """
    found = db.execute('SELECT id,ends_at FROM owner_roots WHERE kind=? AND via=? AND source_work=? AND source_row IS NULL '
                       'AND line_id IS NULL ORDER BY created_at LIMIT 1', (KIND_COMMAND, VIA_TYPED, work_id)).fetchone()
    if found:
        if found['ends_at'] is not None and (ends_at is None or ends_at > found['ends_at']):
            db.execute('UPDATE owner_roots SET ends_at=? WHERE id=?', (ends_at, found['id']))
        return found['id']
    return _insert(db, now, kind=KIND_COMMAND, via=VIA_TYPED, source_work=work_id, ends_at=ends_at)


#: #1896: why a line's root ended when the owner stopped the line or its work.
LINE_STOPPED = 'line-stopped'


def line_root(db, now, *, work_id, line_id, ends_at):
    """#1896: the root of the owner's entrusting of one line, one per Work and line.

    The caller has established that the Work is the owner's own typed message and that the owner's own words
    entrusted the line's work to the owner's AI (C17 case 3), and ``ends_at`` is the end those words gave
    (``Preparations.commanded_end``; None stands until the owner stops the line).  The root belongs to the line:
    work the owner's AI adds to the line records it (``standing_line_root``), and the line's stop ends it
    (``revoke_line_roots``).  Only a row that carries the command itself (the owner's, ``_carries``) ends it when
    the owner cancels the last such row (#1711), as for any command; work the AI derived never does.  Being bound
    to the line (``bounded``), it covers nothing while the line is stopped.  As ``command_root``, a later end in
    the same Work's words extends it and an earlier one never shortens it.
    """
    found = db.execute('SELECT id,ends_at FROM owner_roots WHERE kind=? AND via=? AND source_work=? AND line_id=? '
                       'AND source_row IS NULL AND revoked_at IS NULL ORDER BY created_at LIMIT 1',
                       (KIND_COMMAND, VIA_TYPED, work_id, line_id)).fetchone()
    if found:
        if found['ends_at'] is not None and (ends_at is None or ends_at > found['ends_at']):
            db.execute('UPDATE owner_roots SET ends_at=? WHERE id=?', (ends_at, found['id']))
        return found['id']
    return _insert(db, now, kind=KIND_COMMAND, via=VIA_TYPED, source_work=work_id, line_id=line_id, ends_at=ends_at)


def standing_line_root(db, now, line_id):
    """#1896: the newest root of the owner's entrusting of ``line_id`` that stands at ``now``, or None."""
    if not isinstance(line_id, str) or not line_id:
        return None
    return _row(db.execute('SELECT * FROM owner_roots WHERE kind=? AND via=? AND line_id=? AND source_row IS NULL '
                           'AND revoked_at IS NULL AND (ends_at IS NULL OR ends_at>?) ORDER BY created_at DESC, id LIMIT 1',
                           (KIND_COMMAND, VIA_TYPED, line_id, now)).fetchone())


def standing_line_roots(db, now):
    """#2084: for each line, the root of the owner's entrusting that stands at ``now`` (``standing_line_root``).

    Newest first per line, as the line's new work records it; lines whose entrusting has no standing root are absent.
    """
    found = {}
    for record in db.execute('SELECT * FROM owner_roots WHERE kind=? AND via=? AND line_id IS NOT NULL AND source_row IS NULL '
                             'AND revoked_at IS NULL AND (ends_at IS NULL OR ends_at>?) ORDER BY created_at DESC, id',
                             (KIND_COMMAND, VIA_TYPED, now)):
        found.setdefault(record['line_id'], _row(record))
    return list(found.values())


def revoke_line_roots(db, now, line_id, reason=LINE_STOPPED):
    """#1896: the owner stopped the line or its work: every root of its entrusting ends (inside the stop).

    The stop cancels the line's rows first, so a root may already have ended with its last carrying row
    (``COMMAND_ROWS_CANCELLED``).  The stop's own reason replaces that one, so undoing one row's cancellation
    (``restore_cancelled_command``) can never bring the line's authority back (Codex P1 on #1897).
    """
    ended = [row['id'] for row in db.execute(
        'SELECT id FROM owner_roots WHERE kind=? AND via=? AND line_id=? AND source_row IS NULL '
        'AND (revoked_at IS NULL OR revoked_reason=?)', (KIND_COMMAND, VIA_TYPED, line_id, COMMAND_ROWS_CANCELLED))]
    if not ended:
        return []
    from .protective_orders import cancel_claims
    for root_id in ended:
        db.execute('UPDATE owner_roots SET revoked_at=coalesce(revoked_at,?),revoked_reason=? WHERE id=?',
                   (now, reason, root_id))
        cancel_claims(db, root_id=root_id)
    return ended


def revoke_sourced(db, now, source_row, reason, successor=None):
    """An accepted row stops: its acceptance root is revoked, or moved to ``successor`` (a replacement)."""
    if successor is not None:
        db.execute('UPDATE owner_roots SET source_row=? WHERE source_row=? AND revoked_at IS NULL',
                   (successor, source_row))
        return
    db.execute('UPDATE owner_roots SET revoked_at=?,revoked_reason=? WHERE source_row=? AND revoked_at IS NULL',
               (now, reason, source_row))
    from .protective_orders import cancel_claims
    for root in db.execute('SELECT id FROM owner_roots WHERE source_row=? AND revoked_at=?', (source_row, now)):
        cancel_claims(db, root_id=root['id'])


def restore_sourced(db, source_row, root_id, reasons):
    """The owner undid the cancellation of ``source_row``: its root, revoked for one of ``reasons``, stands again.

    The root's own end is unchanged, so an undo never extends it.
    """
    db.execute(f"UPDATE owner_roots SET revoked_at=NULL,revoked_reason=NULL WHERE id=? AND source_row=? "
               f"AND revoked_reason IN ({','.join('?' * len(reasons))})", (root_id, source_row, *reasons))


def validated_scope(body):
    """The scope of a new standing delegation from the Settings body, or RootRefusal."""
    body = body if isinstance(body, dict) else {}
    effects = body.get('effects')
    if (not isinstance(effects, list) or not effects or len(effects) > len(EFFECT_KINDS)
            or any(item not in EFFECT_KINDS for item in effects)):
        raise RootRefusal('standing_effects')
    capabilities = body.get('capabilities')
    if capabilities is not None:
        if (not isinstance(capabilities, list) or not capabilities or len(capabilities) > 20
                or any(not capability_name(item) or len(capability_name(item)) > 200 for item in capabilities)):
            raise RootRefusal('standing_capabilities')
        capabilities = sorted({capability_name(item) for item in capabilities})
    amount = body.get('amount_limit')
    if amount is not None and (not checkable_amount(amount) or float(amount) > amount):
        raise RootRefusal('standing_amount')
    ends_at = body.get('ends_at')
    if not finite_number(ends_at) or float(ends_at) > ends_at:
        # No open-ended delegation: the owner says until when.
        raise RootRefusal('standing_end')
    try:
        # Store the same precision as the ISO timestamp in the owner's preview.
        ends_at = datetime.fromtimestamp(ends_at, timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        raise RootRefusal('standing_end') from None
    note = body.get('note')
    if note is not None and (not isinstance(note, str) or len(note) > NOTE_MAX_CHARS):
        raise RootRefusal('standing_note')
    # #1832 (D3 A): a delegation may name the line whose ledger measures its loss caps.  A cap is a positive
    # amount or share; a cap with no line could never be measured.
    line_id = body.get('line_id')
    if line_id is not None and (not isinstance(line_id, str) or not line_id.strip()
                                or len(line_id) > LINE_ID_MAX_CHARS or line_id != line_id.strip()):
        raise RootRefusal('standing_line')
    caps = {}
    for key in LOSS_CAPS:
        value = body.get(key)
        if value is not None and (not checkable_amount(value) or value <= 0 or (key in LOSS_PCTS and value > 100)):
            raise RootRefusal('standing_loss_limit')
        caps[key] = float(value) if value is not None else None
    if line_id is None and any(value is not None for value in caps.values()):
        raise RootRefusal('standing_loss_line')
    return {'effects': sorted(set(effects)), 'capabilities': capabilities,
            'amount_limit': float(amount) if amount is not None else None, 'ends_at': float(ends_at), 'note': note,
            'line_id': line_id, **caps}


def set_standing(db, now, body):
    """A new owner standing delegation.  Only the local Settings path on this computer calls this."""
    scope = validated_scope(body)
    if scope['ends_at'] <= now:
        raise RootRefusal('standing_end')
    if db.execute('SELECT count(*) FROM owner_roots WHERE kind=? AND revoked_at IS NULL AND ends_at>?',
                  (KIND_STANDING, now)).fetchone()[0] >= MAX_STANDING:
        raise RootRefusal('standing_too_many')
    return _insert(db, now, kind=KIND_STANDING, via=VIA_SETTINGS, **scope)


def revoke_standing(db, now, root_id):
    if not isinstance(root_id, str):
        raise RootRefusal('standing_not_found')
    changed = db.execute('UPDATE owner_roots SET revoked_at=?,revoked_reason=? WHERE id=? AND kind=? AND revoked_at IS NULL',
                         (now, 'owner-revoked', root_id, KIND_STANDING)).rowcount
    if not changed:
        raise RootRefusal('standing_not_found')
    from .protective_orders import cancel_claims
    cancel_claims(db, root_id=root_id)


def narrower_scope(root, now, body):
    """Validate a partial edit against the currently active standing root."""
    if not stands(root, now) or root['kind'] != KIND_STANDING:
        raise RootRefusal('standing_not_found')
    scope = validated_scope({**root, **body})
    for key in ('effects', 'capabilities'):
        if root[key] is not None and (scope[key] is None or not set(scope[key]) <= set(root[key])):
            raise RootRefusal('standing_widen')
    for key in ('amount_limit', 'ends_at', *LOSS_CAPS):
        if root.get(key) is not None and (scope[key] is None or scope[key] > root[key]):
            raise RootRefusal('standing_widen')
    # #1832: the line a delegation's caps are measured from never changes (another line's ledger could show less
    # loss); a delegation with no line may gain one, which only adds refusals.
    if root.get('line_id') is not None and scope['line_id'] != root['line_id']:
        raise RootRefusal('standing_widen')
    if scope['ends_at'] <= now:
        raise RootRefusal('standing_end')
    return scope


def changed_scope(root, now, body):
    """#1927: the scope the owner's change gives the standing root, wider or narrower; a null field lifts that limit.

    The line its caps are measured from stays: another line's ledger could show less loss.
    """
    if not root or not stands(root, now) or root['kind'] != KIND_STANDING:
        raise RootRefusal('standing_not_found')
    scope = validated_scope({**root, **body})
    if root.get('line_id') is not None and scope['line_id'] != root['line_id']:
        raise RootRefusal('standing_line')
    if scope['ends_at'] <= now:
        raise RootRefusal('standing_end')
    return scope


def narrow_standing(db, now, root_id, body):
    """The owner's narrowing (``narrower_scope``) of the active root."""
    return _replace_standing(db, now, root_id, narrower_scope(get(db, root_id), now, body), 'owner-narrowed')


def change_standing(db, now, root_id, body):
    """#1927: the owner's change (``changed_scope``) of the active root.  Only the owner's confirmed draft calls this."""
    return _replace_standing(db, now, root_id, changed_scope(get(db, root_id), now, body), 'owner-changed')


def _replace_standing(db, now, root_id, scope, reason):
    """Replace the active root in the caller's write transaction, invalidating its dispatch tickets."""
    db.execute('UPDATE owner_roots SET revoked_at=?, revoked_reason=? WHERE id=?', (now, reason, root_id))
    from .protective_orders import cancel_claims
    cancel_claims(db, root_id=root_id)
    # The new root names the one it replaces, so an order still in flight under the old root keeps holding
    # the duplicate guard (``duplicate``); the old root's own tickets still fail, as they name it.
    return _insert(db, now, kind=KIND_STANDING, via=VIA_SETTINGS, replaces=root_id, **scope)


def standing_revision(db, now):
    """Bind drafts across adds, revocations, replacements and expiry."""
    counts = db.execute(
        'SELECT count(*), count(revoked_at), count(CASE WHEN revoked_at IS NULL AND ends_at>? THEN 1 END) '
        'FROM owner_roots WHERE kind=?', (now, KIND_STANDING)).fetchone()
    return ':'.join(str(count) for count in counts)


def standing(db, now):
    """Every standing delegation that stands at ``now``, oldest first."""
    return [_row(record) for record in db.execute(
        'SELECT * FROM owner_roots WHERE kind=? AND revoked_at IS NULL AND (ends_at IS NULL OR ends_at>?) '
        'ORDER BY created_at, id', (KIND_STANDING, now))]


def covering_standing(db, now, kind, capability=None, amount=None):
    """The first standing delegation that covers one action now, or None."""
    for root in standing(db, now):
        if refusal(root, now, kind, capability, amount) is None:
            return root
    return None


def duplicate(db, now, root_id, key, preparation_id):
    """C8: whether another row under ``root_id`` is placing the same exact action right now.

    An authorization counts unless its Work ended cleanly (``succeeded``): two parallel rows doing the same
    thing at once is the duplication C8 forbids, and a Work that failed, was interrupted or left an unknown
    effect may have sent the order, so it keeps blocking the window.  A later round (the next line piece
    buying the same one share after the earlier piece's Work succeeded) is a legitimate repeat, not a replay
    (slice-1 review on #1717); one Work's own replay is held by its exact-step receipts.

    A condition check runs without a Work (its receipts sit under ``check:<row>``) and records no end, so its
    authorization counts for the whole window, as before (Codex P1 on #1723).

    The roots ``root_id`` replaced count as the same root: narrowing a delegation must not release an order
    that is still in flight under the scope it narrowed (Codex P1 on #1723).
    """
    from .preparations import CHECK_RECORD_PREFIX
    SUCCEEDED = 'succeeded'
    return db.execute(
        "WITH RECURSIVE lineage(id) AS (SELECT ? UNION SELECT r.replaces FROM owner_roots r JOIN lineage l "
        "ON r.id=l.id WHERE r.replaces IS NOT NULL) "
        "SELECT 1 FROM tool_events t LEFT JOIN jobs j ON j.id=t.job_id "
        "WHERE t.tool='payment_autonomy' AND t.status='authorized' AND t.created>? "
        "AND json_extract(t.detail,'$.evidence.root') IN (SELECT id FROM lineage) "
        "AND json_extract(t.detail,'$.evidence.root_action')=? "
        "AND json_extract(t.detail,'$.evidence.root_row') IS NOT ? "
        "AND ((j.id IS NOT NULL AND j.status!=?) OR (j.id IS NULL AND substr(t.job_id,1,?)=?)) LIMIT 1",
        (root_id, now - ROOT_DUPLICATE_SECONDS, key, preparation_id, SUCCEEDED,
         len(CHECK_RECORD_PREFIX), CHECK_RECORD_PREFIX)).fetchone() is not None


def revoke_command(db, now, root_id):
    """Stop an unrevoked command, including one whose authority has already ended."""
    changed = db.execute('UPDATE owner_roots SET revoked_at=?,revoked_reason=? WHERE id=? AND kind=? AND revoked_at IS NULL',
                         (now, 'owner-stopped', root_id, KIND_COMMAND)).rowcount
    if not changed:
        raise RootRefusal('command_not_found')
    from .protective_orders import cancel_claims
    cancel_claims(db, root_id=root_id)


def label(db, root, *, redact=lambda value: value):
    """The owner's name for a root, if its source is still available."""
    if root['kind'] == KIND_STANDING:
        return redact(root['note']) if root['note'] else None
    if root['via'] == VIA_ACCEPTANCE:
        from .preparations import owner_title
        row = db.execute('SELECT title_text,goal_text FROM preparations WHERE id=?', (root['source_row'],)).fetchone()
        if row:
            return owner_title({key: redact(value) for key, value in dict(row).items() if value}) or None
    if root['via'] == VIA_TYPED:
        work = db.execute('SELECT message FROM jobs WHERE id=?', (root['source_work'],)).fetchone()
        if work and work['message']:
            text = ' '.join(redact(work['message']).split())
            return (text[:79] + '…' if len(text) > 80 else text) or None
    return None


#: The reason a command root ends when the owner stops the last row that carried the command itself.
COMMAND_ROWS_CANCELLED = 'command-rows-cancelled'


def _carries(row):
    """Whether ``row`` carries a command itself rather than being work derived from it.

    The command's own rows are labelled as the owner's (``OWNER_ACCEPTED``), and a replacement keeps the
    replaced row's label, whichever Work set it up.  Derived work points at the same root but is not the
    command: a line piece, a resume follow-up, or work the owner's AI added for the line (#1568, ``owner-work``).
    """
    from .preparations import ORIGIN_LINE_PIECE, ORIGIN_LINE_RESUME, OWNER_ACCEPTED
    return (row.get('accepted_by') in OWNER_ACCEPTED and not row.get('piece_of')
            and row.get('origin') not in (ORIGIN_LINE_PIECE, ORIGIN_LINE_RESUME))


def _carried_command(db, row):
    """The owner-typed command root ``row`` carries itself, or None."""
    root = get(db, (row or {}).get('root_id'))
    if root and root['kind'] == KIND_COMMAND and root['via'] == VIA_TYPED and _carries(row):
        return root
    return None


def revoke_cancelled_command(db, now, row):
    """The owner cancelled ``row``: when no other active row carries its command, the command root ends.

    Derived rows then act under no root, as work under a cancelled owner-accepted row does (slice-1 review,
    #1711).  Called after ``row`` is cancelled, inside the cancelling transaction.  Rows and Evidence stay.
    """
    from .preparations import ACTIVE_STATES
    root = _carried_command(db, row)
    if root is None or root.get('revoked_at') is not None:
        return
    marks = ','.join('?' * len(ACTIVE_STATES))
    if any(_carries(dict(other)) for other in db.execute(
            f'SELECT accepted_by,origin,piece_of FROM preparations WHERE root_id=? AND id<>? AND state IN ({marks})',
            (root['id'], row['id'], *ACTIVE_STATES))):
        return
    db.execute('UPDATE owner_roots SET revoked_at=?,revoked_reason=? WHERE id=? AND revoked_at IS NULL',
               (now, COMMAND_ROWS_CANCELLED, root['id']))
    from .protective_orders import cancel_claims
    cancel_claims(db, root_id=root['id'])


def restore_cancelled_command(db, row):
    """The owner undid the cancellation of ``row``: a command root that ended with its rows stands again.

    Only a root that ended because its rows were cancelled; one the owner stopped (``owner-stopped``) stays.
    """
    root = _carried_command(db, row)
    if root is not None and root.get('revoked_reason') == COMMAND_ROWS_CANCELLED:
        db.execute('UPDATE owner_roots SET revoked_at=NULL,revoked_reason=NULL WHERE id=? AND revoked_reason=?',
                   (root['id'], COMMAND_ROWS_CANCELLED))
