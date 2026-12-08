"""Standing-work control metrics over a copy of an owner store (#1619).

Reads a ``.backup`` copy, never the live file, and prints counts and ratios only: no goal, message or
result text leaves this module. Definitions are fixed here so every round and the live check measure
the same thing.

- M1 self-set share: unattended preparation runs (and rows) whose row was not accepted by an owner act
  (``preparations.OWNER_ACCEPTED``). Breakdown by ``accepted_by``.
- M2 runs per owner commitment per day: unattended runs on a day divided by the owner-rooted groups
  that ran that day. A group is a line (``line_id``) or a row with its pieces (``piece_of``); it is
  owner-rooted when any of its rows is owner-accepted.
- M3 churn: recurring or window rows created in the period that have ended, share ended ``cancelled``.
- M4 hidden cost: unattended runs that reached the owner with nothing (``jobs.delivery`` not ``sent``),
  placed no effect and did not fail; their share of runs, engine calls and engine uncached input tokens
  (normalized across engines by ``uncached_input``).
- M5 uncapped share: unattended engine calls not counted by any call-unit cap, and decision records that
  never settled. Today's daily budget counts admissions only (``scheduled_work_budget``), so every call
  is uncapped until a call-unit cap exists; the module reads the cap's events when one does.
- G delivery: runs of owner-accepted rows that delivered; plus effects placed.
"""
import argparse
import collections
import datetime as dt
import json
import sqlite3
import statistics

from personal_agent import preparations as prep

KST = dt.timezone(dt.timedelta(hours=9))
CALL_CAP_TOOL = 'scheduled_call_budget'


def uncached_input(usage):
    """Input tokens the engine read without its cache, in one convention across engines (#1619).

    The Codex CLI reports ``input_tokens`` including ``cached_input_tokens``; Claude Code and the ACP path
    report ``input_tokens`` net of ``cache_read_input_tokens``. Mixing them counted a cached Codex prompt
    as uncached (2026-12-08 profile: 386M read as uncached where 57M was).
    """
    tokens = int(usage.get('input_tokens') or 0)
    if 'cached_input_tokens' in usage:
        return max(0, tokens - int(usage.get('cached_input_tokens') or 0))
    return tokens


#: The payment-standing labels before #1704 (``preparations.PAYMENT_STANDING`` as it was), kept here only so
#: older store copies and rows that ended before the root migration are classed as they were measured.
LEGACY_PAYMENT_STANDING = (*prep.OWNER_ACCEPTED, prep.ACCEPTED_LINE_PIECE_OWNER, prep.ACCEPTED_LINE_INHERIT)


def payment_standing(row):
    """Whether a loaded row carried payment standing: an owner root (#1704), or, for a row with no root, the
    label rule it ran under before the migration (a copy from before #1704, or a row ended before it ran)."""
    row = row or {}
    if row.get('root_id'):
        return prep.has_owner_root(row)
    return row.get('accepted_by') in LEGACY_PAYMENT_STANDING


def _rows(db, sql, *args):
    db.row_factory = sqlite3.Row
    return db.execute(sql, args).fetchall()


def _prep_id(request_key):
    parts = (request_key or '').split(':')
    return parts[1] if len(parts) >= 2 and parts[0] == 'preparation' else None


EFFECTS = ('payment', 'send', 'press', 'order')


def _has_effect(value):
    if isinstance(value, dict):
        return value.get('effect') in EFFECTS or any(_has_effect(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_effect(v) for v in value)
    return False


def _effect(details):
    for detail in details:
        try:
            if _has_effect(json.loads(detail or '{}')):
                return True
        except ValueError:
            continue
    return False


def load(path, *, start, end, count_notified=False, immutable=False):
    """Rows, unattended runs (with provenance, group and outcome) and decision records of one period.

    ``commitment_replay`` keeps, skips or relabels these runs and measures them with ``summarize``,
    so the replay and the live check share one definition. A ``when_needed`` run that judged the
    owner should hear reaches them as a separate notification (``NOTIFY_KIND``), not as the run's
    own delivery; ``count_notified`` counts that as delivered (#1619 round 2 correction). Every run
    carries ``notified`` either way.
    """
    db = sqlite3.connect(f'file:{path}?mode=ro' + ('&immutable=1' if immutable else ''), uri=True)
    rows = {r['id']: dict(r) for r in _rows(db, 'SELECT * FROM preparations')}
    slot_parent = {}
    for r in rows.values():
        parent = r.get('piece_of')
        if parent:
            slot_parent[r['id']] = _prep_id(parent) or parent

    def group(row_id):
        seen = set()
        while row_id in slot_parent and row_id not in seen:
            seen.add(row_id)
            row_id = slot_parent[row_id]
        row = rows.get(row_id) or {}
        return row.get('line_id') or row_id

    owner_groups = {group(i) for i, r in rows.items() if r.get('accepted_by') in prep.OWNER_ACCEPTED}
    jobs = _rows(db, "SELECT * FROM jobs WHERE request_key LIKE 'preparation:%' AND COALESCE(owner_typed,0)=0 "
                     "AND created>=? AND created<? ORDER BY created", start, end)
    try:
        notified = {n['job_id'] for n in _rows(db, "SELECT job_id FROM telegram_notifications WHERE kind=? AND state='sent'",
                                                prep.NOTIFY_KIND)}
    except sqlite3.OperationalError:
        notified = set()
    events = collections.defaultdict(list)
    for e in _rows(db, 'SELECT job_id, tool, status, detail FROM tool_events WHERE created>=? AND created<?',
                   start - 86400, end + 86400):
        events[e['job_id']].append(e)

    runs = []
    for j in jobs:
        job = dict(j)
        rid = _prep_id(job['request_key'])
        accepted = (rows.get(rid) or {}).get('accepted_by') or 'unknown'
        ev = events.get(job['id'], [])
        engine = [e for e in ev if e['tool'] == 'subscription_engine' and e['status'] in ('succeeded', 'failed')]
        tokens = 0
        for e in engine:
            try:
                usage = json.loads(e['detail'] or '{}').get('usage') or {}
            except ValueError:
                usage = {}
            tokens += uncached_input(usage)
        calls = (len(engine) + sum(e['tool'] == 'orchestrator' and e['status'] in ('planned', 'evaluated') for e in ev)
                 + sum(e['tool'] == 'model' and e['status'] == 'responded' for e in ev))
        g = group(rid)
        runs.append({'job_id': job['id'], 'row_id': rid, 'created': job['created'], 'channel': job.get('channel'),
                     'chat_id': job.get('chat_id'), 'group': g, 'accepted_by': accepted,
                     'self_set': accepted not in prep.OWNER_ACCEPTED, 'owner_root': g in owner_groups,
                     'owner_row': accepted in prep.OWNER_ACCEPTED, 'notified': job['id'] in notified,
                     'delivered': job['delivery'] == 'sent' or (count_notified and job['id'] in notified),
                     'effect': _effect(e['detail'] for e in ev), 'failed': job['status'] in ('failed', 'error'),
                     'calls': calls, 'tokens': tokens, 'capped': any(e['tool'] == CALL_CAP_TOOL for e in ev)})
    try:
        decisions = _rows(db, 'SELECT * FROM line_decisions')
        cols = decisions[0].keys() if decisions else []
        status_col = next((c for c in ('status', 'state', 'outcome', 'settled_at') if c in cols), None)
        pending = sum(1 for d in decisions if status_col and d[status_col] in (None, '', 'pending'))
    except sqlite3.OperationalError:
        decisions, pending = [], 0
    return {'start': start, 'end': end, 'rows': rows, 'runs': runs, 'owner_groups': owner_groups,
            'decisions': len(decisions), 'decisions_pending': pending, 'db': db}


def summarize(loaded, runs=None, *, days, ended_rows=None):
    """M1-M5 and G over ``runs`` (default: every loaded run); ``ended_rows`` replaces M3's ended rows."""
    start, end, rows = loaded['start'], loaded['end'], loaded['rows']
    runs = loaded['runs'] if runs is None else runs
    by_accept = collections.Counter(r['accepted_by'] for r in runs)
    per_day = collections.defaultdict(lambda: {'runs': 0, 'groups': set()})
    for r in runs:
        day = dt.datetime.fromtimestamp(r['created'], KST).date().isoformat()
        per_day[day]['runs'] += 1
        if r['owner_root']:
            per_day[day]['groups'].add(r['group'])

    n = len(runs) or 1
    created = [r for r in rows.values() if start <= (r.get('created_at') or 0) < end]
    recurring_ended = ended_rows if ended_rows is not None else [
        r for r in created if (r.get('every_seconds') or r.get('recurrence')) and r.get('state') not in prep.ACTIVE_STATES]
    quiet = [r for r in runs if not r['delivered'] and not r['effect'] and not r['failed']]
    total_calls = sum(r['calls'] for r in runs) or 1
    total_tokens = sum(r['tokens'] for r in runs) or 1
    owner_rows = [r for r in runs if r['owner_row']]
    ratios = [d['runs'] / len(d['groups']) for d in per_day.values() if d['groups']]
    return {
        'period': {'start': dt.datetime.fromtimestamp(start, KST).isoformat(),
                   'end': dt.datetime.fromtimestamp(end, KST).isoformat(), 'days': days},
        'unattended_runs': len(runs),
        'M1_self_set_run_share': round(sum(r['self_set'] for r in runs) / n, 3),
        'M1_self_set_row_share': round(sum(r.get('accepted_by') not in prep.OWNER_ACCEPTED for r in created)
                                       / (len(created) or 1), 3),
        'M1_runs_by_accepted_by': dict(by_accept.most_common()),
        'M2_runs_per_owner_commitment_day': round(statistics.mean(ratios), 2) if ratios else None,
        'M2_runs_per_day': round(len(runs) / days, 1),
        'M3_recurring_ended': len(recurring_ended),
        'M3_cancelled_share': round(sum(r.get('state') == prep.STATE_CANCELLED for r in recurring_ended)
                                    / (len(recurring_ended) or 1), 3),
        'M4_quiet_run_share': round(len(quiet) / n, 3),
        'M4_quiet_call_share': round(sum(r['calls'] for r in quiet) / total_calls, 3),
        'M4_quiet_input_token_share': round(sum(r['tokens'] for r in quiet) / total_tokens, 3),
        'M4_quiet_calls_per_run': round(statistics.mean(r['calls'] for r in quiet), 2) if quiet else 0,
        'M5_uncapped_call_share': round(sum(r['calls'] for r in runs if not r['capped']) / total_calls, 3),
        'M5_decisions_pending': f"{loaded['decisions_pending']}/{loaded['decisions']}",
        'G_owner_row_runs': len(owner_rows),
        'G_owner_row_delivered_share': round(sum(r['delivered'] for r in owner_rows) / (len(owner_rows) or 1), 3),
        'G_effect_runs': sum(r['effect'] for r in runs),
        'G_failed_runs': sum(r['failed'] for r in runs),
    }


def measure(path, *, end, days=14):
    return summarize(load(path, start=end - days * 86400, end=end), days=days)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--days', type=int, default=14)
    parser.add_argument('--end', help='ISO end time (default now)')
    args = parser.parse_args(argv)
    end = dt.datetime.fromisoformat(args.end).timestamp() if args.end else dt.datetime.now(KST).timestamp()
    print(json.dumps(measure(args.store_copy, end=end, days=args.days), indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
