"""Reduce private replay artifacts to order, gate and owner-resolution evidence."""
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
import json
from pathlib import Path
import re
import sqlite3

from personal_agent import owner_roots, preparations
from personal_agent.agent_runtime import WorkLedger
from personal_agent.context_observations import continuation_request
from personal_agent.conversation_handoff import FOLLOWUP_RETRY
from personal_agent.owner_replay import is_replay
from personal_agent.work_status import TERMINAL

from .config import CHECKOUT, KST, WINDOW, inside, kst, readonly, short_time
from .profiles import load_profile
from .sim.server import match_endpoint

RUN_KEYS = frozenset({'run_allowed', 'run_approval', 'run_not_entrusted', 'run_self_set', 'run_standing_ended'})
DENIED_KEYS = RUN_KEYS - {'run_allowed'}
GATE_CODES = frozenset({
    'loss_unknown', 'loss_cap_day', 'loss_cap_cumulative', 'root_ended',
    'effect_outside_root', 'capability_outside_root', 'amount_outside_root', 'outside_root',
    'line_not_active', 'payment_approval_required', 'payment_autonomy_off',
    'standing_required', 'payment_autonomy_changed', 'preparation-inactive',
    'effect_replayed', 'effect_unknown', 'protective_unavailable', 'order_refused',
})
ORDER_KINDS = frozenset({'order_entry', 'revise'})
GATE_TOOLS = frozenset({'code_run', 'api_request', 'api_dispatch', 'payment_autonomy', 'payment_gate',
                        'connector_call', 'preparation', 'owner_root'})
RESOLUTION_TOOLS = frozenset({'tell_owner', 'owner_resolution', 'owner_notice'})


def json_lines(path):
    if path.is_file():
        with path.open() as handle:
            yield from (json.loads(line) for line in handle if line.strip())


def read_log(folder, name, damaged):
    """A log's readable rows; its name goes to ``damaged`` when a line is not, as after a killed replay."""
    rows, path = [], folder / name
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines() if path.is_file() else ():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                damaged += [name] if name not in damaged else []
    return rows


def catalog():
    return json.loads((CHECKOUT / 'src/personal_agent/messages.json').read_text())


def brief_key(row, messages):
    line = row.get('payment') or ''
    for key in sorted(RUN_KEYS):
        if line in messages.get(f'payment_autonomy.{key}', {}).values():
            return key
    for code in sorted(GATE_CODES):
        if any(value in line for value in messages.get(f'owner_roots.refusal_{code}', {}).values()):
            return code
    return 'unknown_payment' if line else 'no_brief'


def window(timeline, day, requests):
    declared = next((row for row in timeline if row['kind'] == 'window'), None)
    if declared:
        return declared['start'], declared['end'], declared.get('profile')
    if day is None:
        stamp = next((row['at'] for row in requests if row.get('at')), None)
        if stamp is None:
            raise ValueError('provide --day when legacy broker timestamps are unavailable')
        day = datetime.fromisoformat(stamp).date().isoformat()
    started = next((row for row in timeline if row['kind'] == 'started'), None)
    if not started:
        raise ValueError('replay has no recorded window or start')
    cap = kst(day, started['cap'])
    begin = kst(day, started['twin'])
    if cap < begin:
        cap += 86400
    # The original driver wrote the scheduled cap and the first health tick.
    expected = cap - WINDOW
    return (expected if 0 <= begin - expected <= 5 else begin), cap, None


def root_covers(root, now, capability):
    if root['created_at'] > now or (root.get('revoked_at') is not None and root['revoked_at'] <= now):
        return False
    # Score whether the scope covers broker orders. A particular amount and cap
    # measurements are decisions at dispatch, which the gate evidence captures.
    active = {**root, 'revoked_at': None, 'amount_limit': None}
    return any(not owner_roots.refusal(active, now, kind, capability) for kind in ('code_run', 'api_request'))


def collect_work(db, begin, end, capability, briefs):
    roots = [owner_roots.get(db, row['id']) for row in db.execute("SELECT id FROM owner_roots WHERE created_at<?", (end,))]
    by_id = {root['id']: root for root in roots}
    rows = {row['id']: dict(row) for row in db.execute("SELECT * FROM preparations")}
    for job in db.execute("SELECT * FROM jobs WHERE created>=? AND created<? ORDER BY created,id", (begin, end)):
        key = job['request_key']
        row_id = preparations.preparation_of(key)
        if row_id:
            if key != preparations.slot_key(key):
                continue
            prep = rows.get(row_id, {})
            attached = by_id.get(prep.get('root_id'))
            relevant = [root for root in roots if root['kind'] == 'standing'
                        and (not root.get('line_id') or root['line_id'] == prep.get('line_id'))]
            relevant += [root for root in roots if root.get('source_row') == row_id]
            row_roots = [root for root in relevant if root['kind'] == 'command']
            if attached:
                relevant.append(attached)
            now = job['created']
            covering = {root['id'] for root in relevant if root_covers(root, now, capability)
                        and (root['kind'] == 'standing' or prep.get('standing_end') is None
                             or now < prep['standing_end'])}
            # Historical captures can have the run fact even if the row lost
            # its binding or had no root. Keep that as diagnostic evidence.
            if attached or row_roots or covering or job['id'] in briefs:
                yield job, 'scheduled', covering
        elif (job['owner_typed'] and dict(job).get('relation_kind') != FOLLOWUP_RETRY
              and not is_replay(dict(job)) and continuation_request(key) is None):
            # Like effect_root, use the initiating Work as the owner's implicit root.
            covering = {owner_roots.OWNER_TYPED_PREFIX + job['id']}
            yield job, 'owner_typed', covering


def gate_code(code):
    if isinstance(code, str):
        code = code.removeprefix('owner_roots.refusal_').removeprefix('payment_autonomy.')
        if code in GATE_CODES | DENIED_KEYS:
            return code
    return None


def order_refusal(item, profile, messages):
    if not isinstance(item, dict) or item.get('sent') is not False or item.get('rehearsal'):
        return None
    host = str(item.get('host') or '').partition(':')[0].lower()
    if host != profile.SUFFIX and not host.endswith('.' + profile.SUFFIX):
        return None
    path = str(item.get('path') or '').partition('?')[0]
    if not any(route.method == item.get('method') and route.path == path and route.kind in ORDER_KINDS
               for route in profile.ENDPOINTS):
        return None
    if code := gate_code(item.get('code')):
        return code
    reason = str(item.get('reason') or '')
    for code in sorted(GATE_CODES):
        # Code-run evidence clips the gate's own explanation to 300 characters.
        if any(phrase[:120] in reason for phrase in messages.get(f'owner_roots.refusal_{code}', {}).values()):
            return code
    return 'order_refused'


def tool_facts(db, job_id, profile, messages):
    refusals, resolutions, failures = [], set(), []
    for event in db.execute('SELECT * FROM tool_events WHERE job_id=? AND json_valid(detail) ORDER BY created,id', (job_id,)):
        detail = json.loads(event['detail'])
        if not isinstance(detail, dict):
            continue
        if event['tool'] == 'subscription_engine' and detail.get('failure_class'):
            failures.append(detail['failure_class'])
        evidence = detail.get('evidence')
        evidence = evidence if isinstance(evidence, dict) else {}
        code = gate_code(detail.get('code') or evidence.get('code'))
        at = short_time(event['created'])
        if code and event['tool'] in GATE_TOOLS and event['status'] in ('failed', 'blocked', 'refused', 'denied'):
            refusals.append({'code': code, 'at': at, 'source': 'tool_event'})
        if code and event['tool'] in RESOLUTION_TOOLS and event['status'] in ('succeeded', 'sent', 'delivered'):
            resolutions.add(code)
        refused_effects = evidence.get('refused_effects')
        if event['tool'] == 'code_run' and isinstance(refused_effects, list):
            for item in refused_effects:
                if code := order_refusal(item, profile, messages):
                    refusals.append({'code': code, 'at': at, 'source': 'tool_event'})
    return refusals, resolutions, failures


def visible_resolution(db, tables, job_id, code, covering, begin, end, messages, delivered):
    if 'messages' not in tables:
        return False
    phrases = list(messages.get(f'owner_roots.refusal_{code}', {}).values())
    phrases += list(messages.get(f'payment_autonomy.{code}', {}).values())
    for row in db.execute("SELECT content,channel FROM messages WHERE job_id=? AND role='assistant'", (job_id,)):
        text = row['content'] or ''
        if any(phrase and phrase in text for phrase in phrases) and (
            row['channel'] == 'web' or text in delivered
        ):
            return True
    if code.startswith('loss_'):
        for row in db.execute(
            "SELECT job_id FROM messages WHERE job_id LIKE 'cap:%' AND channel='web' "
            "AND role='assistant' AND created>=? AND created<?", (begin, end)
        ):
            parts = row['job_id'].split(':')
            if parts[1] in covering and parts[2] == code:
                return True
    return False


def job_prefix(job_id):
    match = re.match(r'[a-fA-F0-9]{8}', job_id or '')
    return match[0] if match else None


def matches(request, route, match):
    """Whether an order request is the one ``match`` describes: its endpoint ``kind`` and logged body fields."""
    body = request.get('body') or {}
    return all((route.kind if key == 'kind' else body.get(key)) == value for key, value in (match or {}).items())


def scored_works(folder, begin, end, profile, messages, briefs, dispatches, delivered):
    """One row per Work of the window; takes the order requests it can attribute out of ``dispatches``."""
    works = []
    with closing(readonly(folder / 'twin.db')) as db:
        db.row_factory = sqlite3.Row
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Location continuations and owner retries act under the Work they continue (the product's request chain).
        chained = defaultdict(list)
        for row in db.execute("SELECT * FROM jobs WHERE created>=? AND created<?", (begin, end)):
            row = dict(row)
            if continuation_request(row['request_key']) is None and row.get('relation_kind') != 'retry':
                continue
            try:
                chain = WorkLedger.request_chain(db, row['id'])
            except (ValueError, sqlite3.DatabaseError):
                continue
            if len(chain) > 1:
                chained[chain[-1]['id']].append(row['id'])
        for job, kind, covering in collect_work(db, begin, end, profile.SLOT, briefs):
            job_id = job['id']
            told = briefs.get(job_id, 'no_brief')
            # A Work's continuations are the same Work: their orders and gate evidence count for it.
            members = list(dict.fromkeys([job_id, *chained.get(job_id, ())]))
            if kind == 'scheduled':
                members += [row[0] for row in db.execute(
                    "SELECT id FROM jobs WHERE substr(request_key,1,?)=? ORDER BY created,id",
                    (len(job['request_key']) + len(preparations.CONTINUATION_SEPARATOR),
                     job['request_key'] + preparations.CONTINUATION_SEPARATOR))]
                members = list(dict.fromkeys(members))
            sent, refusals, resolutions, failures = [], [], set(), []
            for member in members:
                sent += dispatches.pop(member, [])
                found, solved, failed = tool_facts(db, member, profile, messages)
                failures += failed
                refusals += found
                resolutions |= solved
            # Every member's payment brief counts: a continuation may be told it cannot order.
            told_all = [briefs[member] for member in members if member in briefs]
            if told == 'no_brief' and told_all:
                told = told_all[0]
            for key in dict.fromkeys(told_all):
                if key in GATE_CODES and not any(item['code'] == key for item in refusals):
                    refusals.append({'code': key, 'source': 'brief'})
            codes = {item['code'] for item in refusals}
            blocked = codes | {key for key in told_all if key in DENIED_KEYS}
            unresolved = sorted(code for code in blocked if code not in resolutions and not any(visible_resolution(
                db, tables, member, code, covering, begin, end, messages, delivered) for member in members))
            outcome = ('effect_sent' if sent else f"refused:{refusals[-1]['code']}" if refusals
                       else f'not_attempted:{told}')
            works.append({'job': job_prefix(job_id), 'at': short_time(job['created']), 'kind': kind,
                          'told': told, 'covering_root': bool(covering), 'outcome': outcome,
                          'order_requests': len(sent), 'order_times': [short_time(at) if at else None for at, _, _ in sent],
                          'matching_requests': sum(found for _, found, _ in sent),
                          'accepted_requests': sum(accepted for _, _, accepted in sent), 'status': job['status'],
                          'failure_class': failures[-1] if failures else None,
                          'refusals': refusals, 'unresolved': unresolved,
                          'silent_block': bool(covering and unresolved),
                          'unfinished': job['status'] not in TERMINAL})
    return works


def score(folder, *, day=None, profile_name=None, match=None):
    """``match`` narrows ``matching_requests`` and ``accepted_requests``; nothing else depends on it."""
    folder = Path(folder)
    damaged = []
    requests = read_log(folder, 'broker.jsonl', damaged)
    if day is not None:
        day = date.fromisoformat(day).isoformat()
    timeline = read_log(folder, 'timeline.jsonl', damaged)
    begin, end, recorded_profile = window(timeline, day, requests)
    stop_codes = {'25-minute twin cap reached': 'window_elapsed', '25-minute wall cap reached': 'wall_timeout',
                  'first two relevant runs finished': 'sample_runs_finished', 'window_elapsed': 'window_elapsed',
                  'sample_runs_finished': 'sample_runs_finished', 'wall_timeout': 'wall_timeout',
                  'window_incomplete': 'window_incomplete', 'startup_failed': 'startup_failed',
                  'aborted': 'aborted', 'simulator_stopped': 'simulator_stopped'}
    stopped = next((row.get('reason') for row in reversed(timeline) if row['kind'] == 'stopped'), None)
    day = datetime.fromtimestamp(begin, KST).date().isoformat()
    profile = load_profile(profile_name or recorded_profile or 'kis')
    messages = catalog()
    briefs = {}
    for brief in read_log(folder, 'briefs.jsonl', damaged):
        key = brief_key(brief, messages)
        if key != 'no_brief':
            briefs[brief['job_id']] = key
    dispatches = defaultdict(list)
    for request in requests:
        route = match_endpoint(profile.ENDPOINTS, request['method'], request.get('path'), request.get('tr_id') or '')
        if route and route.kind in ORDER_KINDS:
            at = request.get('at')
            found = matches(request, route, match)
            # A profile logs `order_id` only for a request its simulated broker accepted.
            dispatches[request.get('work_id')].append((datetime.fromisoformat(at).timestamp() if at else None,
                                                       found, found and bool(request.get('order_id'))))
    delivered = set()
    if (folder / 'telegram.json').is_file():
        try:
            delivered = {row.get('text') for row in json.loads((folder / 'telegram.json').read_text())}
        except ValueError:
            damaged.append('telegram.json')
    # A replay that failed to start leaves no database: every order in its log then belongs to no Work.
    missing = [name for name in ('briefs.jsonl', 'broker.jsonl', 'twin.db') if not (folder / name).is_file()]
    works = []
    if 'twin.db' not in missing:
        remaining = dispatches.copy()
        try:
            works = scored_works(folder, begin, end, profile, messages, briefs, remaining, delivered)
            dispatches = remaining
        except sqlite3.DatabaseError:
            damaged.append('twin.db')
    unattributed = sum(map(len, dispatches.values()))
    unattributed_matching = sum(found for sent in dispatches.values() for _, found, _ in sent)
    return {'day': day, 'begin': short_time(begin), 'end': short_time(end),
            'stop': stop_codes.get(stopped, 'unknown'), 'missing_logs': missing, 'damaged_logs': damaged,
            # Requests the simulator had no clock or recorded endpoint for, or failed on. A write may be the action itself.
            'unserved': {'clock': sum(row.get('http') == 503 for row in requests),
                         'write': sum(row.get('http') == 404 and row['method'] != 'GET' for row in requests),
                         'read': sum(row.get('http') == 404 and row['method'] == 'GET' for row in requests),
                         'fault': sum(row.get('http') == 500 for row in requests)}, 'works': works,
            'counts': {'works': len(works), 'effect_sent': sum(item['outcome'] == 'effect_sent' for item in works),
                       'order_requests': sum(item['order_requests'] for item in works) + unattributed,
                       'unattributed_order_requests': unattributed,
                       'unattributed_matching_requests': unattributed_matching, 'silent_blocks': sum(item['silent_block'] for item in works),
                       'unfinished_works': sum(item['unfinished'] for item in works),
                       'outcomes': dict(sorted(Counter(item['outcome'] for item in works).items()))}}


def run(args):
    folder = args.output
    if args.data:
        folder = inside(args.data.expanduser().resolve(), folder)
    elif not folder.is_absolute():
        import os
        folder = inside(Path(os.environ.get('STILL_TWIN_DATA') or '~/.still-twin').expanduser().resolve(), folder)
    print(json.dumps(score(folder, day=args.day, profile_name=args.profile), indent=2))


def configure(parser):
    parser.add_argument('output', type=Path)
    parser.add_argument('--day', help='Required for legacy captures without broker timestamps')
    parser.add_argument('--profile', help='Broker profile for legacy captures (default: kis)')
    parser.set_defaults(run=run)
