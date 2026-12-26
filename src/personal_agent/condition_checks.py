"""Run proven preparation checks in the existing code sandbox, independently of Work lanes (#972)."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from datetime import datetime
import email.utils
import fcntl
import hashlib
import json
import logging
import math
import re
from pathlib import Path
import time
from urllib.parse import unquote

from . import preparations as prep
from .api_credentials import MAX_STATE_BYTES, ApiCredentials, CredentialError, secret_state_values, work_plain_values
from .api_requests import ApiError
from .code_run import APPROVAL_EXACT_LABEL, MAX_HOSTS, CodeRunError, CodeRunner, _arguments, _hostname, check_arguments_digest, read_run_file
from .current_context import redact_known_secrets
from .direct_message_surface import redact_provenance_values
from .messages import msg

LOG = logging.getLogger(__name__)

MIN_INTERVAL, DEFAULT_INTERVAL = 15, 60
DAILY_WAKES, FAILURE_LIMIT = 24, 3
#: #1597: sysexits.h ``EX_TEMPFAIL`` (Python ``os.EX_TEMPFAIL``). The check's own code exits with it when
#: its failure is temporary (a 5xx or 429 answer, a timeout, a reset connection): the sandbox proxy never
#: shows Still a response, so only the code can tell. Still runs the check again in the same slot.
TEMPFAIL_EXIT = 75
#: Runs again after 2 s, then 4 s (the exponential shape of urllib3 ``Retry``'s backoff), or after the
#: ``Retry-After`` the run reported, only while that wait is at most ``RETRY_WAIT_LIMIT`` seconds and
#: the attempts stay within the check's interval.
TRANSIENT_RETRIES, RETRY_BACKOFF, RETRY_WAIT_LIMIT = 2, 2, 30
#: #1597: a check paused for failures runs again after a cool-down that doubles while it keeps failing
#: and resets after a run that does not fail (Kubernetes CrashLoopBackOff), never past its window.
FAILURE_COOLDOWN, FAILURE_COOLDOWN_LIMIT = 15 * 60, 4 * 3600
_RETRY_AFTER = re.compile(r'^[ \t]*retry-after[ \t]*:[ \t]*(\S.*?)[ \t]*$', re.IGNORECASE | re.MULTILINE)
#: How often states of checks that ended are discarded (D4: discarded when the check is replaced or ends).
SWEEP_SECONDS = 60
#: D4: the check's own state between its runs, for hold durations and edge triggering in the AI's code.
#: Without an underscore, so no secret set's ``<SET>_<FIELD>`` variable (``api_requests.env_name``) can be
#: this name: a set named ``check`` keeps its ``CHECK_STATE_FILE`` (#972 review).
STATE_ENV = 'CHECKSTATEFILE'
PLAN_KEYS = ('calls', 'expires')
PAUSED_NOTICE = prep.BLOCKED_NOTICE_PREFIX + 'check:'


def retry_after(text, now):
    """Seconds until the last ``Retry-After:`` line of ``text`` (RFC 9110 10.2.3: delay-seconds or an HTTP-date)."""
    found = _RETRY_AFTER.findall(text or '')
    if not found:
        return None
    value = found[-1]
    if value.isdigit():
        return int(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, when.timestamp() - now)


def failure_cooldown(streak, interval):
    """The wait before a check paused for failures runs again: doubling per pause in a row, bounded."""
    base = max(FAILURE_COOLDOWN, interval)
    return min(base * 2 ** max(0, streak - 1), max(FAILURE_COOLDOWN_LIMIT, interval))


def _state_acceptable(text):
    """``seal_check_state``'s own rule: empty (discard) or a JSON object of at most ``MAX_STATE_BYTES``."""
    if not text.strip():
        return True
    try:
        return len(text.encode()) <= MAX_STATE_BYTES and isinstance(json.loads(text), dict)
    except ValueError:
        return False


def _rebase_state(original, latest, written):
    """Apply the check's top-level changes where the state still matches its snapshot."""
    if (original == latest or not latest and original == '{}') and check_plan(original) == check_plan(written):
        return written
    before, current, after = (json.loads(text) if text.strip() else {} for text in (original, latest, written))
    for key in (before.keys() | after.keys()) - set(PLAN_KEYS):
        # JSON equality distinguishes booleans from numbers and missing keys from null.
        if (key in current) != (key in before) or json.dumps(current.get(key), sort_keys=True) != json.dumps(
                before.get(key), sort_keys=True):
            continue
        if key in after:
            current[key] = after[key]
        else:
            del current[key]
    return json.dumps(current, ensure_ascii=False, separators=(',', ':'))


def path_key(path):
    if not isinstance(path, str) or not path.startswith('/') or len(path) > 1024:
        raise ValueError
    clean = unquote(path, errors='strict')
    if (any(char in clean for char in '%?#;\\') or '//' in clean
            or any(part in ('.', '..') for part in clean.split('/'))
            or any(ord(char) < 32 or ord(char) == 127 for char in clean)
            or clean.count('/') != path.count('/')):
        raise ValueError
    return clean


def plan_calls(calls):
    if not isinstance(calls, list) or len(calls) > 32:
        raise ValueError
    for call in calls:
        required = {'connection', 'method', 'host', 'path', 'action_id'}
        if not isinstance(call, dict) or not required <= set(call) <= required | {'idempotency_header'}:
            raise ValueError
        if any(not isinstance(value, str) or not 0 < len(value) <= 240 for value in call.values()):
            raise ValueError
        path = call['path'].removesuffix('*') if call['path'].endswith('/*') else call['path']
        if ('*' in path or path_key(path) != path or not re.fullmatch(r'[A-Z]{3,12}', call['method'])
                or call['method'] in ('GET', 'HEAD') or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,96}', call['action_id'])
                or ('idempotency_header' in call and not re.fullmatch(r'[A-Za-z0-9-]{1,64}', call['idempotency_header']))):
            raise ValueError
    return calls


def matching_action(calls, request):
    connection, method, host, path, headers = request
    try:
        path = path_key(path)
    except ValueError:
        return None
    matches = [call for call in calls
               if (connection, method, host) == (call['connection'], call['method'], call['host'])
               and (path.startswith(call['path'][:-1]) if call['path'].endswith('/*') else path == call['path'])
               and ('idempotency_header' not in call or headers.get(call['idempotency_header'].lower()) == call['action_id'])]
    if len({call['action_id'] for call in matches}) != 1:
        return None
    return matches[0]


def check_plan(text):
    state = json.loads(text or '{}')
    if not isinstance(state, dict):
        raise ValueError('check state must be an object')
    return {key: state[key] for key in PLAN_KEYS if key in state}


def plan_expiry(text):
    stamp = datetime.fromisoformat(text)
    if stamp.utcoffset() is None:
        raise ValueError('an explicit timezone offset is required')
    return stamp.timestamp()


def plan_needs_update(plan, now):
    if 'calls' not in plan:
        return False
    try:
        plan_calls(plan['calls'])
        return now >= plan_expiry(plan['expires']) if 'expires' in plan else not plan['calls']
    except (ValueError, TypeError, OverflowError, OSError):
        return True


def clear_line_plans(store, db, line_id):
    """Clear the permissions, leaving an empty list to hold until the next plan patch."""
    if not line_id:
        return
    credentials = ApiCredentials(store)
    rows = db.execute('SELECT id,check_spec,updated_at FROM preparations WHERE line_id=? '
                      'AND check_spec IS NOT NULL AND state IN (?,?,?)',
                      (line_id, prep.STATE_SCHEDULED, prep.STATE_RUNNING, prep.STATE_PAUSED)).fetchall()
    for row in rows:
        check_id, digest = row['id'], json.loads(row['check_spec'])['digest']
        try:
            raw = credentials.read_check_state(check_id, digest, strict=True)
            state = json.loads(raw or '{}')
            if not state.keys() & set(PLAN_KEYS):
                continue
            state.pop('expires', None)
            state['calls'] = []
            sealed = credentials.seal_check_state(check_id, digest, json.dumps(state, ensure_ascii=False))
            if not credentials.store_sealed(sealed):
                raise CredentialError()
        except (CredentialError, ValueError):
            # Keep the owner correction or stop even if the saved state is unavailable.
            # A check whose previous permissions could not be cleared must be proved again.
            spec = {**json.loads(row['check_spec']), 'scrubbed': True}
            db.execute('UPDATE preparations SET state=?,check_spec=? WHERE id=?',
                       (prep.STATE_PAUSED, json.dumps(spec, sort_keys=True), check_id))
        # Fence an already-running check or a concurrent state patch. A running Work
        # keeps the same in-place repair authority it had before the owner's steer.
        revision = math.nextafter(row['updated_at'], math.inf)
        db.execute('UPDATE preparations SET updated_at=?, own_run_revision='
                   'CASE WHEN own_run_revision=updated_at THEN ? ELSE own_run_revision END WHERE id=?',
                   (revision, revision, check_id))


def _redact(store, value):
    return redact_provenance_values(value, lambda item: redact_known_secrets(store, item))


def _redact_arguments(store, value):
    """#1265: a check's own code and hosts are checked against credentials, not against state values."""
    from .current_context import redact_credentials
    return redact_provenance_values(value, lambda item: redact_credentials(store, item))


def parse(value, declared):
    allowed = {'code', 'hosts', 'secrets', 'timeout_seconds', 'every_seconds'}
    try:
        args = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        args = None
    # #1634: each refusal names what to change.
    if not isinstance(args, dict):
        raise prep.PreparationRefusal('invalid_check', msg('preparations.check_json'))
    if set(args) - allowed:
        raise prep.PreparationRefusal('invalid_check', msg('preparations.check_keys', keys=', '.join(sorted(set(args) - allowed)),
                                                          allowed=', '.join(sorted(allowed))))
    try:
        code, _, hosts, names, timeout = _arguments(args, declared)
    except CodeRunError as exc:
        raise prep.PreparationRefusal('invalid_check', str(exc)) from None
    except (ValueError, TypeError, OverflowError):
        raise prep.PreparationRefusal('invalid_check', msg('preparations.check_json')) from None
    interval = args.get('every_seconds')
    interval = DEFAULT_INTERVAL if interval in (None, '') else prep._whole_number(interval)
    if interval is None or not MIN_INTERVAL <= interval <= prep.MAX_EVERY_MINUTES * 60:
        raise prep.PreparationRefusal('invalid_check', msg('preparations.check_interval', low=MIN_INTERVAL,
                                                          high=prep.MAX_EVERY_MINUTES * 60))
    return dict(code=code, hosts=hosts, secrets=names, timeout_seconds=timeout), interval


def parse_for_store(store, value):
    from . import intranet
    return parse(value, lambda host: intranet.host_declared(store, _hostname(host)))


def prove(store, work_id, args, interval):
    """Bind the same Work's successful call and the libraries it actually loaded."""
    if _redact_arguments(store, args) != args:
        raise prep.PreparationRefusal('check_credential')
    expected = check_arguments_digest(args['code'], args['hosts'], args['secrets'], args['timeout_seconds'])
    for event in reversed(store.task_events(work_id)):
        detail = event['trace']
        if event['status'] != 'succeeded' or detail.get('host_action') != 'code_run':
            continue
        proof = (detail.get('evidence') or {}).get('check_proof') or {}
        if proof.get('arguments') == expected:
            spec = {'arguments': args, 'every_seconds': interval, 'libraries': proof['libraries']}
            spec['digest'] = _spec_digest(spec)
            return spec
    raise prep.PreparationRefusal('check_not_proven')


def printed_note(store, work_id, spec):
    """#1965: what a proving run that printed output means for the check it proves, or ''."""
    args = spec['arguments']
    expected = check_arguments_digest(args['code'], args['hosts'], args['secrets'], args['timeout_seconds'])
    for event in reversed(store.task_events(work_id)):
        proof = (event['trace'].get('evidence') or {}).get('check_proof') or {}
        if proof.get('arguments') == expected:
            return msg('checks.proof_printed') if proof.get('printed') else ''
    return ''


def _spec_digest(spec):
    return hashlib.sha256(json.dumps({key: value for key, value in spec.items() if key != 'digest'},
                                     sort_keys=True).encode()).hexdigest()


#: #1274: the tool event a check of a line in rehearsal records its rehearsed requests on.
CHECK_REHEARSAL_EVENT = 'check_rehearsal'


def totals(status):
    # Older rows retain only their latest day's counts.
    return {key: status.get('total_' + key, status.get(key, 0)) for key in ('runs', 'wakes')}


def daily_status(status, day):
    return status if status.get('day') == day else {}


def _host_counts(store, counts):
    redacted = {}
    for host, count in counts.items():
        host = _redact(store, host)
        redacted[host] = redacted.get(host, 0) + count
    return redacted


def owner_view(store, row, day, home_zone=None):
    spec = json.loads(row['check_spec'])
    status = json.loads(row.get('check_status') or '{}')
    today = daily_status(status, day)
    last_run = status.get('last_run_at')
    paused = row['state'] == prep.STATE_PAUSED or row.get('run_return_state') == prep.STATE_PAUSED
    view = _redact(store, {
        'code': spec['arguments']['code'],
        'hosts': spec['arguments']['hosts'],
        'secrets': spec['arguments']['secrets'], 'every_seconds': spec['every_seconds'],
        'digest': spec['digest'], 'status': {
            'day': day, 'runs': today.get('runs', 0), 'wakes': today.get('wakes', 0),
            'last_result': status.get('last_result'), 'last_run_at': last_run,
            'last_run_local': prep.local_text(last_run, row['timezone'], home_zone) if last_run is not None else None,
            'paused': (status.get('paused') or 'requested_pause') if paused else None,
        },
        'daily_wakes': DAILY_WAKES,
    })
    view['status']['host_requests'] = _host_counts(store, today.get('host_requests', {}))
    return view


def spec_summary(store, spec):
    return _redact(store, {'every_seconds': spec['every_seconds'], 'digest': spec['digest'][:12],
                           'hosts': spec['arguments']['hosts'], 'secrets': spec['arguments']['secrets']})


def handoff_event(store, job):
    key = prep.slot_key((job or {}).get('request_key'))
    if not key.startswith(prep.REQUEST_KEY_PREFIX) or '~wake-' not in key:
        return None
    with store.db() as db:
        event = db.execute('SELECT e.* FROM tool_events e JOIN jobs j ON j.id=e.job_id '
                           "WHERE j.request_key=? AND e.tool=? AND e.status='woken'",
                           (key, prep.CHECK_EVENT_TOOL)).fetchone()
    return {**dict(event), 'trace': json.loads(event['detail'])} if event else None


def handoff_text(store, handoff, timezone):
    kind = handoff['kind']
    hosts = ', '.join(handoff.get('allowed_hosts') or ()) or '-'
    sets = ', '.join(handoff.get('allowed_secret_sets', handoff.get('secrets')) or ()) or '-'
    output = '\n\n'.join(part for part in (*handoff.get('dispatched', ()), handoff['output']) if part)
    text = msg('checks.handoff', kind=kind, at=prep.local_text(handoff['at'], timezone),
               digest=handoff['check'], hosts=redact_known_secrets(store, hosts),
               secrets=redact_known_secrets(store, sets), output=redact_known_secrets(store, output))
    if not handoff.get('repeats'):
        return text
    return msg('checks.output_repeated', count=handoff['repeats'] + 1) + '\n' + text


class CheckApprovals:
    """Only standing authority for a proven check, with no owner interaction."""

    #: The authorization record omits the request content (``CodeRunner._state_change``).
    request_content_after_run = True

    def __init__(self, service, row, record_id, digest):
        self.service = service
        self.row = row
        self.digest = digest
        self.claimed = {}
        self.plan = None
        # Use the preparation's unattended standing without opening a Work or consuming a slot.
        self.job = {'id': record_id, 'request_key': prep.request_key(row['id'], row['check_next_at'])}

    def _current_row(self, db):
        row = self.row
        current = db.execute('SELECT * FROM preparations WHERE id=?', (row['id'],)).fetchone()
        if (not current or current['state'] != prep.STATE_SCHEDULED
                or current['check_spec'] != row['check_spec'] or current['updated_at'] != row['updated_at']
                or current['until_at'] <= self.service.preparations.clock()
                or current['run_count'] >= current['max_runs']
                or prep.line_refusal(db, current['line_id']) or self.service.stop.is_set()):
            raise ApiError('The preparation check is no longer current.', 'api_work_inactive', ran=False)
        return dict(current)

    def _planned_action(self, request):
        try:
            plan = check_plan(ApiCredentials(self.service.store).read_check_state(
                self.row['id'], self.digest, strict=True))
        except (CredentialError, ValueError):
            raise ApiError(msg('checks.update_unsaved'), 'check_state_unsaved', ran=False) from None
        if (self.plan is not None and plan != self.plan) or plan_needs_update(plan, self.service.preparations.clock()):
            raise ApiError(msg('checks.plan_held'), 'check_plan_held', ran=False)
        if 'calls' in plan:
            action = matching_action(plan['calls'], request) if request is not None else None
            if not action:
                raise ApiError(msg('checks.plan_call_refused'), 'check_plan_call', ran=False)
            return action
        return None

    def api_effect_evidence(self, db, effect=None, request=None):
        # The effect guard calls this again in the transaction reserving dispatch.
        current = self._current_row(db)
        row = self.row
        evidence = {'check_id': row['id'], 'check_digest': self.digest}
        if request is not None or effect is not None:
            action = self._planned_action(request)
            if action:
                from .browser_session import keyed_step_binding, step_binding
                binding = step_binding(row['line_id'] or row['id'], 'line_action', '', action['action_id'])
                evidence['logical_action_digest'] = keyed_step_binding(self.service.store, binding)['digest']
        # A state change needs the row's root to stand now (revoked or ended roots change nothing), not merely a
        # root id on the row (slice-1 review on #1717).
        if effect == 'mutate':
            root = self.service.row_root(current, db=db)
            if root is None or not self.service.payment_autonomy_settings(db=db)['enabled']:
                raise ApiError(msg('payment_autonomy.changed'), 'payment_autonomy_changed', ran=False)
            # #1832: a root bound to a line stops with the line and at its loss caps, on this path too.
            authority = self.service.payment_authority
            code = authority.bounds_refusal(root, current, db)
            if code:
                raise ApiError(authority.refusal_text(code), 'payment_autonomy_changed', ran=False)
        return evidence

    def unattended(self):
        return True

    def consume(self, binding):
        return False

    def payment_autonomy(self, binding, description, *, ticket=None, dispatch=False, db=None,
                         capability=None, amount=None, check_request=None):
        with (self.service.store.db() if db is None else nullcontext(db)) as connection:
            self._current_row(connection)
            action = self._planned_action(check_request)
            if action:
                # The planned call's connection names the account; the amount stays the sent body's (#1709):
                # the plan is the AI's own text and never vouches for an amount.
                capability = action['connection']
            result = self.service._authorize_payment_autonomy(self.job, binding, description, ticket=ticket,
                                                              dispatch=dispatch, db=connection,
                                                              capability=capability, amount=amount)
            if result is None and ticket is None and binding is not None:
                # #1832: a delegation bound to a line refused (its stop, a reached or unmeasurable loss cap): the
                # check's result says why rather than the generic unattended refusal.
                authority = self.service.payment_authority
                reason = authority.bound_refusal(self.job, binding, capability=capability, amount=amount, db=connection)
                if reason:
                    from .refusal_resolutions import mark_refusal
                    raise mark_refusal(ApiError(authority.refusal_text(reason), 'payment_autonomy_changed', ran=False),
                                       reason)
            return result

    def account_cap_refusal(self, capability, db, request=None):
        """#1849 (D11): a reached loss cap on the account this check's state change goes through refuses it.

        Mutate and payment alike.  The planned call's connection names the account, as for the payment gate; a
        request through several sets has none known, and every capped delegation applies (fail closed).
        """
        action = self._planned_action(request) if request is not None else None
        if action:
            capability = action['connection']
        current = db.execute('SELECT * FROM preparations WHERE id=?', (self.row['id'],)).fetchone()
        authority = self.service.payment_authority
        code = authority.account_caps_refusal(self.job, capability, db, row=current)
        if code:
            from .refusal_resolutions import mark_refusal
            raise mark_refusal(ApiError(authority.refusal_text(code), 'payment_autonomy_changed', ran=False), code)
        return None

    def ledger_account_lines(self, connection):
        """#2021: a check's balance read is the account's, so the caps its own order is judged by read it too."""
        return self.service.preparations_service.ledger_service.account_lines(connection)

    def flush_cap_trips(self):
        # #1832: a cap reached inside the reservation's transaction is latched once it ended.
        return self.service.payment_authority.flush_cap_trips()

    def api_effect_claimed(self, receipt, request):
        self.claimed[receipt] = request

    @staticmethod
    def _label(runner, request):
        """The exact request with stored and this run's state values redacted, or only where it went."""
        method, host, path, query, body = request
        if runner.scratch_secrets is None:
            # Like the run's output (#1126): values that cannot be known are never shown.
            return f"{APPROVAL_EXACT_LABEL} {method} {host}\n{msg('checks.dispatch_withheld')}"
        return runner._exact_request_label(method, host, path, query, body, extra_values=runner.scratch_secrets)

    def publish_dispatch_notices(self, runner):
        if not self.claimed:
            return []
        row = self.row
        preparations = self.service.preparations
        now = preparations.clock()
        destination = self.service.preparations_service.notice_destination(preparations.notice_channel(row))
        messages = []
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for receipt, request in self.claimed.items():
                exact = self._label(runner, request)
                event = db.execute("SELECT status FROM tool_events WHERE id=? AND job_id=? AND tool='api_dispatch'",
                                   (receipt, self.job['id'])).fetchone()
                if not event:
                    continue
                key = 'checks.dispatched' if event['status'] == 'observed' else 'checks.dispatch_unconfirmed'
                message = msg(key) + '\n\n' + exact
                notice = f"{self.job['id']}:effect:{receipt}"
                db.execute('INSERT INTO messages(role,content,channel,created,job_id) SELECT ?,?,?,?,? '
                           'WHERE NOT EXISTS (SELECT 1 FROM messages WHERE job_id=?)',
                           ('assistant', message, 'web', now, notice, notice))
                preparations._queue_status_notice(db, row, notice, prep.CHECK_DISPATCH_NOTICE_KIND, now,
                                                  destination=destination)
                messages.append(message)
        return messages

    def self_set_write(self, *args, **kwargs):
        try:
            return self.service.self_set_write(self.job, *args, request=False, **kwargs)
        except ValueError as exc:
            if getattr(exc, 'code', None) != 'approval_required':
                raise
            from .quickstart_service import UNATTENDED_APPROVAL_TEXT
            raise ApiError(UNATTENDED_APPROVAL_TEXT, 'unattended_run', ran=False) from None

    def self_set_write_check(self, ticket):
        return self.service.self_set_write_check(self.job, ticket)

    def self_set_write_release(self, ticket):
        return self.service.self_set_write_release(self.job, ticket)

    def self_set_write_finished(self, ticket, **kwargs):
        return self.service.self_set_write_finished(self.job, ticket, **kwargs)


class CheckRunner(CodeRunner):
    """Use CodeRunner's normal request policy with a previously loaded library revision."""

    library_hints = False
    persist_states = False  # A check's writes are scratch data.
    withhold_truncated_output = True
    count_allowed_requests = True
    require_success_for_observed_effects = True

    def __init__(self, store, record_id, *, pinned, check_state=None, **kwargs):
        super().__init__(store, record_id, **kwargs)
        self.pinned = pinned
        # (check id, check digest): the state is bound to the exact check code (D4).
        self.check_state = check_state
        self.check_state_saved = None
        #: The snapshot and the state this run left, saved only once its result is accepted.
        self.check_state_change = None
        self._check_file = None
        self.plan = {}
        #: #1265: the Work-written plan strings, which the run's output need not hide.
        self.work_plain = set()

    def _load_states(self, names, workdir, env):
        states = super()._load_states(names, workdir, env)
        if self.check_state:
            credentials = ApiCredentials(self.store)
            original = credentials.read_check_state(*self.check_state, strict=True) or '{}'
            self.work_plain = set(credentials.check_work_plain(self.check_state[0]))
            self.plan = check_plan(original)
            if isinstance(self.approvals, CheckApprovals):
                self.approvals.plan = self.plan
            path = Path(workdir, 'check-state.json')
            path.write_text(original, encoding='utf-8')
            env[STATE_ENV] = str(path)
            self._check_file = (path, original)
        return states

    def _save_states(self, states):
        saved, scratch_secrets = super()._save_states(states)
        if self._check_file:
            path, original = self._check_file
            self._check_file = None
            text = read_run_file(path, MAX_STATE_BYTES)
            # The values this run wrote are redacted from its own output; unknown values withhold it.
            self._state_secrets(text, hashlib.sha256(original.encode()).digest(), scratch_secrets)
            scratch_secrets.difference_update(self.work_plain)
            if text != original:
                # #1126 review: a report-once state must not outlive a hit that was never handed off, so the
                # state is only checked here and saved after the result settles.
                self.check_state_saved = text is not None and _state_acceptable(text)
                if self.check_state_saved:
                    self.check_state_change = original, text
        return saved, scratch_secrets

    def _scratch_values(self, states):
        # #1195 review: a run that stopped early may have put values in its check state too.
        scratch = super()._scratch_values(states)
        if scratch is None or not self._check_file:
            return scratch
        path, original = self._check_file
        self._state_secrets(read_run_file(path, MAX_STATE_BYTES), hashlib.sha256(original.encode()).digest(), scratch)
        scratch.difference_update(self.work_plain)
        return None if self._state_unknown else scratch

    def _libraries(self, names, proposed):
        from .procedures import module_name
        return {name: {'source': row['source'], 'row': row, 'module': module_name(name),
                       'report': f'.agentos-library-{module_name(name)}.json'}
                for name, row in self.pinned.items()}

    def _keep_libraries(self, libraries, workdir, outcome, session):
        return {}


class ConditionChecks:
    def __init__(self, service, runner=CheckRunner):
        self.service = service
        self.store = service.store
        self.preparations = service.preparations
        self.runner = runner

    def wait(self, seconds):
        """Wait between attempts of one slot (#1597); True when Still is stopping."""
        return self.service.stop.wait(seconds)

    def loop(self):
        stop = self.service.stop
        swept = None
        while not stop.is_set():
            try:
                self.run_due()
                if swept is None or time.monotonic() - swept >= SWEEP_SECONDS:
                    swept = time.monotonic()
                    self.sweep_states()
            except Exception as exc:  # Keep the scheduler available without logging payloads.
                LOG.warning('condition check tick failed kind=%s', type(exc).__name__)
            stop.wait(1)

    @contextmanager
    def _scheduler_lock(self):
        # Store-wide and released on process exit. No SQLite lock during execution or state retirement.
        with (self.store.private / 'condition-check.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
            else:
                yield True

    @contextmanager
    def _state_lock(self):
        # Serialize ordinary patches, settlement writes and sweeping across processes.
        # The check executes outside this lock using a snapshot from an atomic secret-file read.
        with (self.store.private / 'condition-check-state.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @staticmethod
    def _state_target(db, check_id, digest):
        from .agent_runtime import ToolError, not_run

        row = db.execute('SELECT state, check_spec, updated_at FROM preparations WHERE id=?', (check_id,)).fetchone()
        if not row or row['state'] not in (prep.STATE_SCHEDULED, prep.STATE_RUNNING) or not row['check_spec']:
            raise not_run(ToolError(msg('checks.update_inactive'), 'check_inactive'))
        if json.loads(row['check_spec'])['digest'] != digest:
            raise not_run(ToolError(msg('checks.update_stale'), 'check_digest_mismatch'))
        return row['updated_at']

    def state_targets(self, preparation):
        """Current check IDs and digests the Work can address, with no state payload."""
        from .agent_runtime import EffectAncestryError, _effect_preparation_tree

        with self.store.db() as db:
            try:
                tree = _effect_preparation_tree(db, preparation, include_replacements=False)
            except EffectAncestryError:
                return []
            rows = db.execute("SELECT id, check_spec FROM preparations "
                              "WHERE check_spec IS NOT NULL AND state IN ('scheduled','running') ORDER BY id")
            return [{'preparation_id': row['id'], 'check_digest': json.loads(row['check_spec'])['digest']}
                    for row in rows if row['id'] in tree]

    @staticmethod
    def _targets_message(targets):
        return msg('checks.update_target_needed', targets=json.dumps(targets)) if targets else msg('checks.update_none')

    def _actionable(self, exc, preparation):
        """#1693, #2131: a refusal names what the Work can address now (its own tree only)."""
        from .agent_runtime import ToolError, not_run

        return not_run(ToolError(f'{exc} {self._targets_message(self.state_targets(preparation))}', exc.code))

    def update_state(self, work_id, args):
        """Merge a Work's data into an active check in its own preparation tree."""
        from .agent_runtime import EffectAncestryError, ToolError, _effect_preparation_tree, not_run

        check_id, digest, patch = (args.get(key) for key in ('preparation_id', 'check_digest', 'patch'))
        # #1670: left out or empty means the run's own check; the digest is this check's current one.
        check_id = check_id.strip() if isinstance(check_id, str) and check_id.strip() else None
        digest = digest.strip() if isinstance(digest, str) and digest.strip() else None
        try:
            if not isinstance(patch, str) or not patch.strip() or not _state_acceptable(patch):
                raise ValueError
            patch = json.loads(patch)
            if patch.get('calls') is not None:
                plan_calls(patch['calls'])
            if patch.get('expires') is not None:
                plan_expiry(patch['expires'])
        except (ValueError, TypeError, RecursionError, OverflowError, OSError):
            raise not_run(ToolError(msg('checks.update_invalid'), 'invalid_check_state')) from None

        with self._state_lock():
            with self.store.db() as db:
                job = db.execute('SELECT request_key FROM jobs WHERE id=?', (work_id,)).fetchone()
                preparation = prep.preparation_of(job['request_key']) if job else None
                if check_id is None and preparation:
                    only = self.state_targets(preparation)
                    if not only:
                        # #2012: the same answer as for a named row without a check; nothing failed.
                        return {'state': 'skipped', 'reason': 'no_check', 'next_step': self._targets_message(only)}
                    if len(only) != 1:
                        raise not_run(ToolError(self._targets_message(only), 'check_target_required'))
                    check_id = only[0]['preparation_id']
                try:
                    allowed = preparation and isinstance(check_id, str) and (
                        check_id == preparation or check_id in _effect_preparation_tree(db, preparation, include_replacements=False))
                except EffectAncestryError:
                    allowed = False
                if not allowed:
                    # #2131: names what this Work can address instead, so the plan is not offered to the same check again.
                    refusal = ToolError(msg('checks.update_scope'), 'check_outside_preparation_tree')
                    raise self._actionable(refusal, preparation) if preparation else not_run(refusal)
                target = db.execute('SELECT state, check_spec FROM preparations WHERE id=?', (check_id,)).fetchone()
                if target and target['state'] in (prep.STATE_SCHEDULED, prep.STATE_RUNNING) and not target['check_spec']:
                    return {'state': 'skipped', 'reason': 'no_check',
                            'next_step': self._targets_message(self.state_targets(preparation))}
                if digest is None and target and target['check_spec']:
                    digest = json.loads(target['check_spec'])['digest']
                try:
                    revision = self._state_target(db, check_id, digest)
                except ToolError as exc:
                    raise self._actionable(exc, preparation) from None

            credentials = ApiCredentials(self.store)
            try:
                current = credentials.read_check_state(check_id, digest, strict=True)
                merged = json.loads(current) if current.strip() else {}
                for key, value in patch.items():
                    if value is None:
                        merged.pop(key, None)
                    else:
                        merged[key] = value
                text = json.dumps(merged, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
                if not _state_acceptable(text):
                    raise ValueError
                # #1265: what this Work writes is its own plan, not a secret it was kept from.
                work_plain = work_plain_values(patch, text, credentials.check_work_plain(check_id))
                state_secrets = secret_state_values(text, work_plain)
                keys = [redact_known_secrets(self.store, key, extra_values=state_secrets) for key in sorted(patch)]
                sealed = credentials.seal_check_state(check_id, digest, text, work_plain)
            except CredentialError:
                raise not_run(ToolError(msg('checks.update_unsaved'), 'check_state_unsaved')) from None
            except (ValueError, RecursionError):
                raise not_run(ToolError(msg('checks.update_invalid'), 'invalid_check_state')) from None

            # Fence cancellation and in-place replacement while publishing the already-sealed value.
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                self.store.require_read_checkpoint_writer(db)
                if self._state_target(db, check_id, digest) != revision or db.execute(
                        'SELECT 1 FROM work_steers WHERE job_id=? AND delivered_at IS NULL', (work_id,)).fetchone():
                    raise not_run(ToolError(f"{msg('checks.update_stale')} {self._targets_message(self.state_targets(preparation))}",
                                            'check_digest_mismatch'))
                if not credentials.store_sealed(sealed):
                    raise not_run(ToolError(msg('checks.update_unsaved'), 'check_state_unsaved'))
        result = {'keys': keys, 'bytes': len(text.encode())}
        # #1965: Still reads the state for the check's code and limits only; an order written here alone never goes out.
        code = json.loads(target['check_spec'])['arguments'].get('code') or ''
        notes = [msg('checks.update_calls_note')] if patch.get('calls') else []
        unnamed = [shown for key, shown in zip(sorted(patch), keys)
                   if patch[key] is not None and key not in ('calls', 'expires') and key not in code]
        if unnamed:
            notes.append(msg('checks.update_unnamed_keys', keys=', '.join(unnamed)))
        return {**result, 'next_step': ' '.join(notes)} if notes else result

    def sweep_states(self):
        """Discard state for ended rows and replaced digests (D4, D10).

        Runs outside any SQLite transaction: discarding reads the owner-held key to retire the values.
        A state that cannot be read now is kept and tried again on the next sweep, never dropped unretired.
        """
        with self._scheduler_lock() as acquired:
            if not acquired:
                return 0
            with self._state_lock():
                return self._sweep_states()

    def _sweep_states(self):
        credentials = ApiCredentials(self.store)
        ids = credentials.check_state_ids()
        if not ids:
            return 0
        with self.store.db() as db:
            live = {row['id']: row['digest'] for row in db.execute(
                f"SELECT id, json_extract(check_spec,'$.digest') AS digest FROM preparations "
                f"WHERE id IN ({','.join('?' * len(ids))}) AND check_spec IS NOT NULL "
                f"AND state IN ({','.join('?' * len(prep.ACTIVE_STATES))})", (*ids, *prep.ACTIVE_STATES))}
        dropped = 0
        for check_id in ids:
            try:
                dropped += bool(credentials.discard_check_state(check_id, keep_digest=live.get(check_id)))
            except Exception:
                continue
        return dropped

    def _due(self, db, now):
        row = db.execute("SELECT * FROM preparations WHERE state='scheduled' AND check_spec IS NOT NULL "
                         'AND check_next_at<=? ORDER BY check_next_at,id LIMIT 1', (now,)).fetchone()
        return dict(row) if row else None

    @staticmethod
    def _cooled(db, now):
        """#1597: checks paused for failures whose cool-down has passed, and no one paused since."""
        return [dict(row) for row in db.execute(
            "SELECT * FROM preparations WHERE state=? AND check_spec IS NOT NULL "
            "AND json_extract(check_status,'$.paused')='failures' AND json_extract(check_status,'$.resume_at')<=? "
            'AND until_at>? AND run_count<max_runs ORDER BY id', (prep.STATE_PAUSED, now, now))]

    def _resume_cooled(self, db, now):
        """Schedule each cooled check now, within its window and the active-check cap.

        The pause stays in its status, so its next result clears the failure count as an owner resume does.
        One that cannot run now (its line refuses, or the cap is full) waits another cool-down.
        """
        for row in self._cooled(db, now):
            status = json.loads(row['check_status'])
            full = db.execute("SELECT count(*) FROM preparations WHERE check_spec IS NOT NULL "
                              "AND state IN ('scheduled','running')").fetchone()[0] >= prep.MAX_ACTIVE_CHECKS
            if full or prep.line_refusal(db, row['line_id']):
                status['resume_at'] = now + FAILURE_COOLDOWN
                db.execute('UPDATE preparations SET check_status=? WHERE id=?', (json.dumps(status), row['id']))
                continue
            status.pop('resume_at')
            db.execute('UPDATE preparations SET state=?,check_next_at=?,check_status=?,updated_at=? WHERE id=?',
                       (prep.STATE_SCHEDULED, now, json.dumps(status),
                        max(now, math.nextafter(row['updated_at'], math.inf)), row['id']))

    def _can_run_at_wake_cap(self, db, row):
        # Only a check with request authority has work it can do independently of the AI.
        from . import owner_roots
        if (not json.loads(row['check_spec'])['arguments']['secrets']
                or not self.service.payment_autonomy_settings(db=db)['enabled']):
            return False
        if self.service.row_root(dict(row), db=db) is not None:
            return True
        # A rootless check runs on only while some standing delegation could cover a code run on one of its
        # own sets (the amount is known only when a request is sent, so it is checked there).
        now = self.preparations.clock()
        names = json.loads(row['check_spec'])['arguments']['secrets']
        # #1832: a delegation bound to a stopped line keeps no check running (its caps are checked at dispatch).
        # #2224: nor does one that names another line than the check's.
        return any(owner_roots.line_allows(root, row['line_id'])
                   and owner_roots.refusal({**root, 'amount_limit': None}, now, 'code_run', name) is None
                   and not (owner_roots.bounded(root) and prep.line_refusal(db, root['line_id']))
                   for root in owner_roots.standing(db, now) for name in names)

    def run_due(self):
        now = self.preparations.clock()
        with self.store.db() as db:
            if self._due(db, now) is None and not self._cooled(db, now):
                return False
        with self._scheduler_lock() as acquired:
            try:
                return self._run_due() if acquired else False
            finally:
                # #1832: a loss cap reached inside a dispatch's transaction is latched and told once it ended.
                flush = getattr(getattr(self.service, 'payment_authority', None), 'flush_cap_trips', None)
                if acquired and callable(flush):
                    flush()

    def _run_due(self):
        now = self.preparations.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._resume_cooled(db, now)
            row = self._due(db, now)
            if row is None:
                return False
            day = self.preparations.budget_day(now, db)
            status = json.loads(row['check_status'] or '{}')
            refusal = prep.line_refusal(db, row['line_id'])
            ended = now >= row['until_at'] or row['run_count'] >= row['max_runs']
            claimed_at = row['check_next_at']
            if not (refusal or ended):
                if (status.get('day') == day and status['wakes'] >= DAILY_WAKES
                        and not self._can_run_at_wake_cap(db, row)):
                    self._advance(db, row, self.preparations.owner_day_end(now, db), status)
                    return True
                # Keep a durable floor even if the process stops or result settling fails.
                claimed_at = min(now + row['every_seconds'], row['until_at'])
                db.execute('UPDATE preparations SET check_next_at=? WHERE id=?', (claimed_at, row['id']))
        result = None
        if not (refusal or ended):
            try:
                result = self._run(row, json.loads(row['check_spec']), status.get('pending'))
            except CredentialError:
                # An unavailable key can prevent even the redactor from running.
                result = {'pause': 'setup_missing'}
        state = result.pop('state', None) if result else None
        if state is None:
            self._settle(row, result, claimed_at=claimed_at)
            return True
        original, written = state
        digest = json.loads(row['check_spec'])['digest']
        credentials = ApiCredentials(self.store)
        with self._state_lock():
            # Seal before settling: a check must never rely on a state the host cannot save.
            sealed = None
            try:
                latest = credentials.read_check_state(row['id'], digest)
                state = _rebase_state(original, latest, written)
                if not _state_acceptable(state):
                    raise ValueError
                sealed = credentials.seal_check_state(row['id'], digest, state)
            except CredentialError:
                result = {'pause': 'setup_missing', 'host_requests': result.get('host_requests', {})}
            except (ValueError, RecursionError):
                # Valid writes can exceed the state limit when combined. Keep the saved state and
                # pause visibly so the check cannot continue relying on bookkeeping it lost.
                result = {'pause': 'state_unsaved', 'host_requests': result.get('host_requests', {})}
            if self._settle(row, result, claimed_at=claimed_at) and sealed is not None:
                self._commit_state(row, sealed, latest)
        return True

    def _commit_state(self, row, sealed, latest):
        """Publish the sealed state only after the result was accepted.

        A stop between the two leaves the earlier state. A store refusal pauses the check with
        an owner notice, so the check never counts on a state it lost.
        """
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT state, check_spec FROM preparations WHERE id=?', (row['id'],)).fetchone()
            if (not current or current['state'] not in (prep.STATE_SCHEDULED, prep.STATE_RUNNING, prep.STATE_PAUSED)
                    or current['check_spec'] != row['check_spec']):
                return
            credentials = ApiCredentials(self.store)
            if credentials.read_check_state(row['id'], json.loads(row['check_spec'])['digest']) != latest:
                return  # An owner correction cleared the plan after settling.
            if credentials.store_sealed(sealed):
                return
        LOG.warning('condition check state not saved')
        try:
            title = redact_known_secrets(self.store, prep.owner_title(row))
        except CredentialError:
            title = row['id']
        destination = self.service.preparations_service.notice_destination(self.preparations.notice_channel(row))
        now = self.preparations.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT * FROM preparations WHERE id=?', (row['id'],)).fetchone()
            if (not current or current['state'] not in (prep.STATE_SCHEDULED, prep.STATE_RUNNING)
                    or current['check_spec'] != row['check_spec']):
                return
            status = json.loads(current['check_status'] or '{}')
            status['paused'] = 'state_unsaved'
            if current['state'] == prep.STATE_RUNNING:
                # The hit's Work is running: the row pauses when it returns, as an owner pause would.
                db.execute('UPDATE preparations SET run_return_state=?,updated_at=?,check_status=? WHERE id=?',
                           (prep.STATE_PAUSED, now, json.dumps(status), row['id']))
            else:
                db.execute('UPDATE preparations SET state=?,updated_at=?,check_status=? WHERE id=?',
                           (prep.STATE_PAUSED, now, json.dumps(status), row['id']))
            self._notice(db, current, title, 'state_unsaved', now, destination)

    def _run(self, row, spec, pending=None):
        from .agent_runtime import outside_result_source
        from .procedures import ProcedureLibrary, digest

        args = spec['arguments']
        if spec.get('scrubbed'):
            return {'pause': 'credential'}
        cleaned = _redact_arguments(self.store, args)
        if cleaned != args:
            scrubbed = {**spec, 'arguments': cleaned, 'libraries': {}, 'scrubbed': True}
            return {'pause': 'credential', 'scrubbed_spec': scrubbed}
        pinned = {}
        if spec['libraries']:
            with self.store.db() as db:
                for name, version in spec['libraries'].items():
                    found = db.execute('SELECT * FROM procedure_versions WHERE id=? AND slot=? AND state!=?',
                                       (version['id'], name, 'forgotten')).fetchone()
                    if not found or found['digest'] != version['digest'] or digest(found['source']) != version['digest']:
                        return {'pause': 'library'}
                    pinned[name] = ProcedureLibrary._row(found)
        if pending:
            return _redact(self.store, pending['result'])
        record_id = prep.CHECK_RECORD_PREFIX + row['id']
        approvals = None
        if _spec_digest(spec) == spec['digest']:
            approvals = CheckApprovals(self.service, row, record_id, spec['digest'])
        def attempt():
            return self.runner(self.store, record_id, pinned=pinned, interrupted=self.service.stop.is_set,
                               check_state=(row['id'], spec['digest']), approvals=approvals)

        runner = attempt()
        failure_reason = None
        # #1597: what the attempts run again for a temporary failure let out, counted once each.
        earlier_hosts, earlier_requests, started = set(), {}, self.preparations.clock()
        held = None
        try:
            for tried in range(TRANSIENT_RETRIES + 1):
                result = runner.run(args, seconds=spec['every_seconds'])
                held = result.get('refused_effects')
                self._record_rehearsed(record_id, result.get('refused_effects'))
                wait = self._retry_wait(result, runner, approvals, tried, started, spec['every_seconds'])
                if wait is None:
                    break
                earlier_hosts |= set(runner.allowed_hosts)
                for host, count in getattr(runner, 'allowed_requests', {}).items():
                    earlier_requests[host] = earlier_requests.get(host, 0) + count
                if self.wait(wait):
                    return None  # Stopping: the slot's durable floor stays, like an interrupted run.
                runner = attempt()
            outside = outside_result_source('code_run', 'code_run', args)
            if result.get('output_withheld'):
                kind, output = 'failure', result.get('stderr') or ''
            elif result.get('exit_status') == 0 and not result.get('timed_out') and not result.get('failed_phase'):
                output = result.get('stdout') or ''
                kind = 'hit' if output else 'quiet'
            else:
                kind = 'failure'
                failure_reason = 'timeout' if result.get('timed_out') else f"exit {result.get('exit_status')}"
                if tried:
                    failure_reason += f' after {tried + 1} attempts'
                output = result.get('stderr') or ''
            if getattr(runner, 'check_state_saved', None) is False:
                # A state the next run would not see is the check's own defect, for its AI to fix (D4, D9):
                # a hit still wakes with the note, and a quiet run counts as a failure.
                note = msg('checks.state_refused')
                kind = 'hit' if kind == 'hit' else 'failure'
                output = f'{output}\n{note}' if output else note
        except CodeRunError as exc:
            self._record_rehearsed(record_id, getattr(exc, 'refused_effects', None))
            if exc.code == 'needs_setup':
                return {'pause': 'setup_missing'}
            if exc.code == 'code_run_interrupted':
                return None
            outside = outside_result_source('code_run', 'code_run', args, dispatched_error=True) if runner.started else None
            kind, output = 'failure', str(exc)
        except CredentialError:
            raise
        except Exception as exc:
            LOG.warning('condition check run failed kind=%s', type(exc).__name__)
            outside = outside_result_source('code_run', 'code_run', args, dispatched_error=True) if runner.started else None
            kind, output = 'failure', msg('checks.failed')
        finally:
            dispatched = approvals.publish_dispatch_notices(runner) if approvals else []

        # #1663: an expired plan holds every call (``check_plan_held``), so it is renewed when the check has
        # something to act on - output, a failure or a call the plan held - not on its own: a quiet run stays
        # quiet, and the note goes with the next real wake instead of spending the day's wakes on it.
        if plan_needs_update(getattr(runner, 'plan', {}), self.preparations.clock()) and (kind != 'quiet' or held):
            output = '\n'.join(part for part in (output, msg('checks.plan_refresh')) if part)
            if kind == 'quiet':
                kind = 'hit'
        if dispatched and kind == 'quiet':
            kind = 'hit'
        # The sandbox proxy records allow decisions before transport. Do not infer contact.
        handoff = _redact(self.store, {
            'kind': kind, 'check': spec['digest'], 'at': self.preparations.clock(),
            'output': output, 'allowed_hosts': sorted(earlier_hosts | set(getattr(runner, 'allowed_hosts', ()))),
            'allowed_secret_sets': args['secrets'], 'outside': outside,
        })
        if dispatched:
            handoff['dispatched'] = dispatched
        requests = dict(earlier_requests)
        for host, count in getattr(runner, 'allowed_requests', {}).items():
            requests[host] = requests.get(host, 0) + count
        handoff['host_requests'] = _host_counts(self.store, requests)
        if kind == 'failure':
            tail = handoff['output'][-600:]
            handoff['output'] = '\n'.join(part for part in (failure_reason, tail) if part)
        if getattr(runner, 'check_state_change', None) is not None:
            # Never stored with the result (a pending hit is kept in SQLite); taken off before settling.
            handoff['state'] = runner.check_state_change
        return handoff

    def _retry_wait(self, result, runner, approvals, tried, started, interval):
        """#1597: seconds to wait before running a temporarily failed check again in its slot, or None.

        Only a clean ``EX_TEMPFAIL`` exit that sent or asked for no state change is run again, so a retry
        never repeats an effect; a permanent failure (any other exit) counts at once.
        """
        if (tried >= TRANSIENT_RETRIES or result.get('exit_status') != TEMPFAIL_EXIT or result.get('timed_out')
                or result.get('failed_phase') or result.get('output_withheld')
                or getattr(runner, '_claims', None) or getattr(runner, '_asked', None)
                or getattr(runner, 'changed_state', False) or (approvals is not None and approvals.claimed)):
            return None
        now = self.preparations.clock()
        reported = retry_after(result.get('stderr'), now)
        wait = RETRY_BACKOFF * 2 ** tried if reported is None else reported
        if wait > RETRY_WAIT_LIMIT or now - started + wait >= interval:
            return None
        return wait

    def _record_rehearsed(self, record_id, rows):
        """#1274: the requests a check of a line in rehearsal recorded instead of sending, on the check's record.

        By method, host and path only (as ``code_run.evidence`` keeps them), so the line's account counts them.
        """
        rows = [{key: row.get(key) for key in ('method', 'host', 'path', 'input_digest') if key in row}
                for row in rows or () if isinstance(row, dict) and row.get('rehearsal')]
        if not rows:
            return
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (record_id, CHECK_REHEARSAL_EVENT, 'succeeded', json.dumps({'rehearsed': rows}),
                        self.preparations.clock()))

    @staticmethod
    def _advance(db, row, next_at, status):
        db.execute('UPDATE preparations SET check_next_at=?, check_status=? WHERE id=?',
                   (min(next_at, row['until_at']), json.dumps(status), row['id']))

    def _settle(self, row, result=None, *, claimed_at=None):
        preparations = self.preparations
        # All secret-dependent rendering and pairing reads happen before the write transaction.
        try:
            title = redact_known_secrets(self.store, prep.owner_title(row))
        except CredentialError:
            title = row['id']
            if not (result and result.get('scrubbed_spec')):
                result = {'pause': 'setup_missing', 'host_requests': (result or {}).get('host_requests', {})}
        status_destination = self.service.preparations_service.notice_destination(preparations.notice_channel(row))
        surface = next((item for item in self.service.surfaces if item.name == row['channel']), None)
        # #1779: a quiet run of a check that rides on a row's regular runs can be that row's regular run.
        can_wake = result and (result.get('kind') in ('hit', 'failure')
                               or bool(row['slot_seconds']) and result.get('kind') == 'quiet')
        pairing = surface.pairing() if can_wake and surface and row['delivery_mode'] != prep.DELIVERY_WHEN_NEEDED else None
        budget_destinations = self.service.preparations_service.budget_notice_destinations() if can_wake else ()
        expected_due = row['check_next_at'] if claimed_at is None else claimed_at
        # Only a failure can pause for failures and name the time it runs again (#1597).
        home_zone = self.service.home_zone() if result and result.get('kind', 'failure') == 'failure' else None
        if result:
            result = dict(result)
        host_requests = result.pop('host_requests', {}) if result else {}
        now = preparations.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current = db.execute('SELECT * FROM preparations WHERE id=?', (row['id'],)).fetchone()
            if (not current or current['state'] != prep.STATE_SCHEDULED or current['check_next_at'] != expected_due
                    or current['updated_at'] != row['updated_at'] or current['check_spec'] != row['check_spec']):
                return
            refusal = prep.line_refusal(db, row['line_id'])
            if refusal:
                state = prep.STATE_CANCELLED if refusal == prep.LINE_STOPPED else prep.STATE_FAILED
                db.execute('UPDATE preparations SET state=?,last_outcome=?,updated_at=? WHERE id=?',
                           (state, state, now, row['id']))
                return
            if now >= row['until_at'] or row['run_count'] >= row['max_runs']:
                status = json.loads(row['check_status'] or '{}')
                if status.pop('pending', None):
                    self._advance(db, row, row['until_at'], status)
                db.execute('UPDATE preparations SET state=?,updated_at=? WHERE id=?', (prep.STATE_EXPIRED, now, row['id']))
                preparations._queue_status_notice(db, row, prep.request_key(row['id'], row['until_at']),
                                                  prep.EXPIRED_NOTICE_KIND, now, destination=status_destination)
                return
            if result is None:
                return
            status = json.loads(row['check_status'] or '{}')
            pending = status.pop('pending', None)
            if status.pop('paused', None):
                status['failures'] = 0
            status.pop('resume_at', None)
            counts = totals(status)
            day = preparations.budget_day(now, db)
            if day != status.get('day'):
                status.update(day=day, runs=0, wakes=0, host_requests={})
            daily_hosts = status.setdefault('host_requests', {})
            for host, count in host_requests.items():
                if host in daily_hosts or len(daily_hosts) < MAX_HOSTS:
                    daily_hosts[host] = daily_hosts.get(host, 0) + count
            next_at = now + row['every_seconds']
            pause = result.get('pause')
            kind = result.get('kind', 'failure')
            if not pending or pause:
                status['runs'] += 1
                counts['runs'] += 1
                status.update(last_result=kind, last_run_at=now,
                              failures=status.get('failures', 0) + 1 if kind == 'failure' else 0)
                if kind != 'failure':
                    status.pop('pause_streak', None)
            if kind == 'quiet':
                status.pop('woke_with', None)
            failed = status['failures'] >= FAILURE_LIMIT
            # Whether this result is kept: counted, handed off, or held for a retry (``_commit_state``).
            accepted = True
            # #1779: a check a run added to its timed row works between the row's regular runs. When a regular
            # slot has come and the check has nothing, the row's regular run starts as a wake of its own.
            regular = False
            if row['slot_seconds'] and not pause:
                status.setdefault('slot_at', prep.check_slot_after(row, now))
                # A failing check is the AI's own helper: the row's regular run still comes at its slot.
                regular = (kind in ('quiet', 'failure') and not pending and not result.get('dispatched')
                           and now >= status['slot_at'])
            # A row with regular runs does not wake between them for its failing check; its next regular run
            # is told why the check failed.
            failure_wake = failed and not row['slot_seconds']
            if not pause and (kind == 'hit' or failure_wake or result.get('dispatched') or regular):
                slot = pending['slot'] if pending else row['check_next_at']
                handoff = {key: value for key, value in result.items() if key != 'outside'}
                if regular:
                    note = msg('checks.regular_run', minutes=max(1, row['slot_seconds'] // 60))
                    handoff['output'] = f"{note}\n{handoff['output']}" if kind == 'failure' and handoff.get('output') else note
                # #1967, #1975: the run is told when the check has not been quiet since it last woke the AI, whatever
                # the output says (a time in it makes every output new). It still wakes: a condition that stays met
                # can still need the AI.
                woke_with, repeats = None, 0
                if kind == 'hit' and not result.get('dispatched'):
                    woke_with = result['check'][:16]
                    if woke_with == status.get('woke_with'):
                        repeats = handoff['repeats'] = status.get('repeats', 0) + 1
                wake = {'handoff': handoff,
                        'outside': result['outside'], 'slot': slot, 'title': title,
                        'budget_destinations': budget_destinations,
                        'return_state': prep.STATE_PAUSED if failure_wake else None}
                # A regular run is one the row had before its check, so it does not spend the check's wakes.
                if (regular or status['wakes'] < DAILY_WAKES) and preparations.start(
                        row, channel=pairing.channel if pairing else 'web', chat_id=pairing.owner if pairing else None,
                        now=now, db=db, wake=wake):
                    if regular:
                        status['regular_runs'] = status.get('regular_runs', 0) + 1
                    else:
                        status['wakes'] += 1
                        counts['wakes'] += 1
                        status.update(woke_with=woke_with, repeats=repeats)
                    if row['slot_seconds']:
                        status['slot_at'] = prep.check_slot_after(row, now)
                    if failure_wake:
                        self._pause_for_failures(row, status, now)
                elif regular:
                    # A full queue tries again on the next check run; a refused budget waits for the next slot.
                    if not wake.get('queue_refused'):
                        status['slot_at'] = prep.check_slot_after(row, now)
                elif failed:
                    pause = 'failures'
                elif wake.get('queue_refused'):
                    status['pending'] = {'slot': slot, 'result': result}
                    next_at = now + 1
                elif wake.get('budget_refused') or status['wakes'] >= DAILY_WAKES:
                    if not self._can_run_at_wake_cap(db, row):
                        if pending:
                            status['pending'] = {'slot': slot, 'result': result}
                        else:
                            accepted = False
                        next_at = self.preparations.owner_day_end(now, db)
                    elif not result.get('dispatched'):
                        # #1195 review: a check that keeps running past the cap keeps its earlier state,
                        # so a report-once hit no Work received is found again once a wake is available.
                        accepted = False
                else:
                    accepted = False
            elif failed and not pause:
                # #2042: a row with regular runs pauses only its check, until its next regular slot.
                pause = 'failures'
            if pause:
                status['paused'] = pause
                if pause == 'failures':
                    self._pause_for_failures(row, status, now)
                scrubbed = result.get('scrubbed_spec')
                spec = json.dumps(scrubbed, sort_keys=True) if scrubbed else row['check_spec']
                db.execute('UPDATE preparations SET state=?,updated_at=?,check_spec=? WHERE id=?',
                           (prep.STATE_PAUSED, now, spec, row['id']))
                # A pause again after a cool-down is not news: the first notice said it keeps trying. A row
                # with regular runs is not stopped by its check failing: its next regular run comes as before
                # and is told why the check failed, so the owner is not told the work was paused (#2042).
                if pause != 'failures' or (status['pause_streak'] == 1 and not row['slot_seconds']):
                    self._notice(db, row, title, pause, now, status_destination,
                                 resume_at=status.get('resume_at'), home_zone=home_zone)
            status.update({f'total_{key}': count for key, count in counts.items()})
            self._advance(db, row, prep.check_by_slot(row, now, next_at) if not pause else next_at, status)
        return accepted

    @staticmethod
    def _pause_for_failures(row, status, now):
        """#1597: pause after ``FAILURE_LIMIT`` failures in a row, to run again after a growing cool-down."""
        status['paused'] = 'failures'
        status['pause_streak'] = status.get('pause_streak', 0) + 1
        status['resume_at'] = now + failure_cooldown(status['pause_streak'], row['every_seconds'])
        if row['slot_seconds']:
            # #2042: the pause stops only the check; it runs again at the row's next regular slot, which is a run.
            status['resume_at'] = min(status['resume_at'], prep.check_slot_after(row, now))

    def _notice(self, db, row, title, pause, now, destination, *, resume_at=None, home_zone=None):
        notice = f"check:{row['id']}:{row['check_next_at']}"
        reason = msg('checks.' + pause)
        if pause == 'failures' and resume_at is not None and resume_at < row['until_at']:
            when = prep.local_text(resume_at, row['timezone'], home_zone)
            reason = f"{reason} {msg('checks.failures_resume', time=when)}"
        message = msg('checks.paused', title=title, reason=reason)
        db.execute('INSERT INTO messages(role,content,channel,created,job_id) VALUES (?,?,?,?,?)',
                   ('assistant', message, 'web', now, notice))
        self.preparations._queue_status_notice(db, row, notice, PAUSED_NOTICE + str(row['check_next_at']),
                                               now, destination=destination)
