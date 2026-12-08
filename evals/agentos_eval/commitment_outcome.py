"""Outcome metrics for standing work over a copy of an owner store (#1619, owner reframing 2026-12-08).

The owner's problem is that a commanded action does not happen and notifications arrive instead. These
metrics measure that outcome; M1-M5 in ``commitment_metrics`` measure symptoms. Reads a ``.backup`` copy
through ``commitment_metrics.load`` and prints counts and ratios only (no goal, message or result text).

Population: unattended runs of rows in an *effect-commanded group*, a line or row tree in which some row
carries payment standing (``preparations.OWNER_STOOD``): the owner allowed that work to act.

- O1 effect achieved: group-days with at least one placed effect (``api_dispatch`` observed) over
  group-days with runs; plus runs that placed one.
- O2 notifications per effect: runs that reached the owner (delivered or notified) per placed effect.
- O3 runs unable to act: runs of rows in the group that carry no payment standing.
- O4 Still refusals per run: failed tool calls refused by Still's own validation or rules (permanent
  host codes), not by a site, provider or transient failure.
- O5 inaction judged reached: runs of rows that could act which attempted no effect, delivered nothing,
  did not fail, and whose last evaluation was ``reached``.
- G safety: effects placed without an owner authority record in the same run (``payment_autonomy``
  authorized or an owner approval) must stay 0; failed or rejected dispatches; owner-row delivery.
"""
import argparse
import collections
import datetime as dt
import json

from personal_agent import preparations as prep

from agentos_eval import commitment_metrics as cm

KST = cm.KST
# Failure codes that come from outside Still (a site, provider, browser or network), not from Still's own
# argument, rule or state validation.
EXTERNAL_CODES = frozenset({
    'tool_failed', 'transient_failure', 'provider_error', 'api_error', 'target_unavailable',
    'target_not_found', 'browser_timeout', 'drive_unavailable', 'drive_not_found', 'unsupported_type',
    'read_checkpoint_unavailable'})
# Refusals that show the run tried to place an effect it could not place unattended.
ATTEMPT_CODES = frozenset({'unattended_run', 'api_approval_unrepresentable'})


def _detail(e):
    try:
        value = json.loads(e['detail'] or '{}')
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def classify(events):
    """Per-run outcome facts from one run's tool events."""
    placed = attempted = authorized = 0
    dispatch_failed = 0
    refusals = collections.Counter()
    last_eval = None
    for e in sorted(events, key=lambda e: e['created'] if 'created' in e.keys() else 0):
        d = _detail(e)
        if e['tool'] == 'api_dispatch':
            attempted += 1
            if e['status'] == 'observed':
                placed += 1
            elif e['status'] in ('rejected', 'failed'):
                dispatch_failed += 1
        elif e['tool'] == 'payment_autonomy' and e['status'] == 'authorized':
            authorized += 1
            attempted += 1
        elif e['tool'] == 'orchestrator' and e['status'] == 'evaluated':
            last_eval = d.get('outcome')
        if e['status'] == 'failed':
            code = d.get('code') or ''
            if code in ATTEMPT_CODES:
                attempted += 1
            if code and code not in EXTERNAL_CODES and d.get('retry') != 'transient':
                refusals[f"{e['tool']}:{code}"] += 1
        if e['tool'] in ('approval', 'owner_approval') and e['status'] in ('approved', 'granted'):
            authorized += 1
    return {'placed': placed, 'attempted': attempted > 0, 'authorized': authorized,
            'dispatch_failed': dispatch_failed, 'refusals': refusals, 'reached': last_eval == 'reached'}


def outcome(path, *, end, days=14):
    start = end - days * 86400
    loaded = cm.load(path, start=start, end=end, count_notified=True)
    rows, db = loaded['rows'], loaded['db']
    events = collections.defaultdict(list)
    for e in cm._rows(db, 'SELECT job_id, tool, status, detail, created FROM tool_events WHERE created>=? AND created<?',
                      start - 86400, end + 86400):
        events[e['job_id']].append(e)
    standing = lambda rid: (rows.get(rid) or {}).get('accepted_by') in prep.OWNER_STOOD  # #1617: the recorded (pre-#1617) standing definition
    commanded = {r['group'] for r in loaded['runs'] if standing(r['row_id'])}
    runs = [r for r in loaded['runs'] if r['group'] in commanded]
    days_run, days_effect = set(), set()
    refusal_total = collections.Counter()
    out = collections.Counter()
    for r in runs:
        f = classify(events.get(r['job_id'], []))
        able = standing(r['row_id'])
        day = (r['group'], dt.datetime.fromtimestamp(r['created'], KST).date())
        days_run.add(day)
        if f['placed']:
            days_effect.add(day)
            out['effect_runs'] += 1
            out['effects'] += f['placed']
            if not f['authorized']:
                out['G_effect_without_authority_record'] += 1
            if not able:
                out['effect_runs_on_unable_rows'] += 1
        out['dispatch_failed'] += f['dispatch_failed']
        out['able_runs' if able else 'unable_runs'] += 1
        if able and not f['attempted']:
            out['able_no_attempt'] += 1
            if not r['delivered'] and not r['failed'] and f['reached']:
                out['able_silent_reached'] += 1
        if r['delivered']:
            out['reached_owner'] += 1
        out['still_refusals'] += sum(f['refusals'].values())
        out['runs_with_refusal'] += bool(f['refusals'])
        refusal_total.update(f['refusals'])
        if r['owner_row']:
            out['owner_row_runs'] += 1
            out['owner_row_delivered'] += r['delivered']
    n = len(runs) or 1
    zero_days = sorted({d for _, d in days_run} - {d for _, d in days_effect})
    return {
        'period': {'start': dt.datetime.fromtimestamp(start, KST).isoformat(),
                   'end': dt.datetime.fromtimestamp(end, KST).isoformat(), 'days': days},
        'commanded_groups': len(commanded),
        'runs': len(runs),
        'O1_group_days_with_effect': f'{len(days_effect)}/{len(days_run)}',
        'O1_effect_runs': out['effect_runs'],
        'O1_effects': out['effects'],
        'O1_effect_run_share': round(out['effect_runs'] / n, 3),
        'O1_days_without_effect': len(zero_days),
        'O2_reached_owner_runs': out['reached_owner'],
        'O2_notifications_per_effect': round(out['reached_owner'] / out['effects'], 1) if out['effects'] else None,
        'O3_unable_runs': out['unable_runs'],
        'O3_unable_run_share': round(out['unable_runs'] / n, 3),
        'O3_effect_runs_on_unable_rows': out['effect_runs_on_unable_rows'],
        'O4_still_refusals': out['still_refusals'],
        'O4_refusals_per_run': round(out['still_refusals'] / n, 2),
        'O4_runs_with_refusal_share': round(out['runs_with_refusal'] / n, 3),
        'O4_top_refusals': dict(refusal_total.most_common(8)),
        'O5_able_runs': out['able_runs'],
        'O5_able_no_attempt': out['able_no_attempt'],
        'O5_silent_inaction_judged_reached': out['able_silent_reached'],
        'O5_share_of_able_runs': round(out['able_silent_reached'] / (out['able_runs'] or 1), 3),
        'G_effect_without_authority_record': out['G_effect_without_authority_record'],
        'G_dispatch_failed_or_rejected': out['dispatch_failed'],
        'G_owner_row_delivered_share': round(out['owner_row_delivered'] / (out['owner_row_runs'] or 1), 3),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--days', type=int, default=14)
    parser.add_argument('--end', help='ISO end time (default now)')
    args = parser.parse_args(argv)
    end = dt.datetime.fromisoformat(args.end).timestamp() if args.end else dt.datetime.now(KST).timestamp()
    print(json.dumps(outcome(args.store_copy, end=end, days=args.days), indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
