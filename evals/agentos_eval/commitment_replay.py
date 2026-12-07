"""Counterfactual replay of standing-work control candidates over a store copy (#1619 round 1).

Pre-registered in ``evals/records/1619-round1/README.md``. Each candidate is a policy over the recorded
unattended runs that ``commitment_metrics.load`` returns: a run is kept or skipped (C3 relabels rows
instead). The kept runs are measured with ``commitment_metrics.summarize``, so the replay and the live
check share one definition of M1-M5 and G. Counts and ratios only; no goal, message or result text is
read into the output.

Replay assumptions (stated in the record):

- A skipped run's calls and tokens are removed. A skipped run that recorded a delivery or an effect is a
  guard event: *delayed* when the next kept run of the same commitment (the row, or its version chain
  under C3) starts within one original cadence of it, else *lost*. A delayed delivery or effect is
  carried by that next kept run (with ``when_needed`` delivery the change would have surfaced there).
- Owner engagement (C2) is an owner-typed Work in the same channel and chat within the window after the
  run's delivered result, an ``owner_reaction`` event on the run, or an owner act on a button of the run
  (a ``telegram_notifications`` row of the run in an owner-settled state). A button's time is not stored,
  so a button act counts as engagement within any window.
- A report promise is a run whose recorded settlement reason was ``promised-report-due`` or
  ``window-closed-report``, or the first run after each ``window_terms.report_seconds`` boundary.
"""
import argparse
import collections
import datetime as dt
import json
import math
import sqlite3
import statistics

from personal_agent import preparations as prep

from agentos_eval import commitment_metrics as cm

KST = cm.KST
PROMISE_REASONS = ('promised-report-due', 'window-closed-report')
#: Notification states that only Still sets; any other state of a run's notification is an owner act.
NOT_OWNER_STATES = ('sent', 'expired', 'cancelled', 'unknown', 'pending', 'failed', 'delivery_unknown')
RECURRENCE_SECONDS = {'daily': 86400, 'weekdays': 86400, 'weekly': 7 * 86400}

DEV = ('2026-11-24T00:00:00+09:00', '2026-12-01T00:00:00+09:00')
HELD_OUT = ('2026-12-01T00:00:00+09:00', '2026-12-08T00:00:00+09:00')
GRID = {
    'C1': [{'k': k, 'ceiling': c} for k in (1, 2, 3, 4, 6) for c in (2, 4, 8, 16)],
    'C2': [{'n': n, 'window_hours': w} for n in (2, 3, 5, 8) for w in (1, 6, 24)],
    'C3': [{}],
    'C4': [{'percentile': p} for p in (90, 95, 99, 100)],
}
METRICS = ('M1_self_set_run_share', 'M2_runs_per_owner_commitment_day', 'M3_cancelled_share',
           'M4_quiet_call_share')


# ---------------------------------------------------------------- context read from the store copy

def context(loaded):
    """What the policies may observe besides the runs: cadence, promises, engagement, versions."""
    db, rows, runs = loaded['db'], loaded['rows'], loaded['runs']
    db.row_factory = sqlite3.Row
    run_ids = {r['job_id'] for r in runs}
    tables = {t[0] for t in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def column_rows(table, sql, *args):
        return db.execute(sql, args).fetchall() if table in tables else []

    promised = set()
    for e in column_rows('tool_events', "SELECT job_id, detail FROM tool_events WHERE tool='preparation'"):
        if e['job_id'] in run_ids:
            try:
                if json.loads(e['detail'] or '{}').get('reason') in PROMISE_REASONS:
                    promised.add(e['job_id'])
            except ValueError:
                continue
    by_row = collections.defaultdict(list)
    for r in runs:
        by_row[r['row_id']].append(r)
    for rid, row_runs in by_row.items():
        row = rows.get(rid) or {}
        terms = _terms(row)
        seconds = terms.get('report_seconds')
        if not seconds:
            continue
        opening = row.get('rule_start') or row.get('created_at') or row_runs[0]['created']
        last_index = {}
        for r in row_runs:
            base, day = opening, None
            if terms.get('recurrence'):
                # A recurring window reopens each local day at the anchor's wall time.
                anchor = dt.datetime.fromtimestamp(opening, KST)
                local = dt.datetime.fromtimestamp(r['created'], KST)
                base = local.replace(hour=anchor.hour, minute=anchor.minute, second=anchor.second).timestamp()
                day = local.date()
            index = math.floor((r['created'] - base) / seconds)
            if index >= 1 and index > last_index.get(day, 0):
                promised.add(r['job_id'])
            last_index[day] = max(last_index.get(day, 0), index)

    cadence = {}
    for rid, row_runs in by_row.items():
        row = rows.get(rid) or {}
        gaps = [b['created'] - a['created'] for a, b in zip(row_runs, row_runs[1:])]
        cadence[rid] = (row.get('every_seconds') or RECURRENCE_SECONDS.get(row.get('recurrence'))
                        or (statistics.median(gaps) if gaps else 86400))

    sent_at = {}
    for t in column_rows('telegram_turns', 'SELECT job_id, created FROM telegram_turns'):
        if t['job_id'] in run_ids:
            sent_at[t['job_id']] = t['created']
    acted = set()
    for n in column_rows('telegram_notifications', 'SELECT job_id, state FROM telegram_notifications'):
        if n['job_id'] in run_ids and n['state'] not in NOT_OWNER_STATES:
            acted.add(n['job_id'])
    for e in column_rows('tool_events', "SELECT job_id FROM tool_events WHERE tool='owner_reaction'"):
        if e['job_id'] in run_ids:
            acted.add(e['job_id'])
    owner_msgs = collections.defaultdict(list)
    for j in column_rows('jobs', 'SELECT * FROM jobs WHERE COALESCE(owner_typed,0)=1'):
        j = dict(j)
        owner_msgs[(j.get('channel'), j.get('chat_id'))].append(j['created'])
    for times in owner_msgs.values():
        times.sort()

    replaced_by = {}
    for e in column_rows('tool_events', "SELECT job_id, detail FROM tool_events WHERE tool='preparation_lineage'"):
        try:
            old = json.loads(e['detail'] or '{}').get('replaces')
        except ValueError:
            continue
        if old:
            replaced_by[old] = e['job_id']
    return {'promised': promised, 'cadence': cadence, 'sent_at': sent_at, 'acted': acted,
            'owner_msgs': owner_msgs, 'replaced_by': replaced_by}


def _terms(row):
    try:
        return json.loads(row.get('window_terms') or '{}')
    except (TypeError, ValueError):
        return {}


def _recurring(row):
    return bool(row.get('every_seconds') or row.get('recurrence'))


def _schedule(row):
    return (row.get('recurrence'), row.get('every_seconds'), _terms(row).get('recurrence'))


def versions(loaded, ctx):
    """C3: ``{replaced row: replacement}`` where an owner instruction replaced a recurring row with the
    same schedule (``preparation_lineage`` events; the replacement came from an owner-typed Work or was
    accepted by an owner act). Owner stops are not in it and stay cancellations."""
    rows, db, links = loaded['rows'], loaded['db'], {}
    for old, new in ctx['replaced_by'].items():
        old_row, new_row = rows.get(old), rows.get(new)
        if not (old_row and new_row and _recurring(old_row) and _schedule(old_row) == _schedule(new_row)):
            continue
        try:
            hit = db.execute('SELECT COALESCE(owner_typed,0) FROM jobs WHERE id=?',
                             (new_row.get('created_from'),)).fetchone()
        except sqlite3.OperationalError:
            hit = None
        if (hit and hit[0]) or new_row.get('accepted_by') in prep.OWNER_ACCEPTED:
            links[old] = new
    return links


def chain_roots(links):
    earlier = {new: old for old, new in links.items()}
    root = {}
    for row_id in set(links) | set(earlier):
        first, seen = row_id, set()
        while first in earlier and first not in seen:
            seen.add(first)
            first = earlier[first]
        root[row_id] = first
    return root


def c3_versions(loaded, links, root):
    """M3's ended rows without the replaced versions, and each chain's groups merged into one."""
    start, end = loaded['start'], loaded['end']
    ended = [r for r in loaded['rows'].values()
             if start <= (r.get('created_at') or 0) < end and _recurring(r)
             and r.get('state') not in prep.ACTIVE_STATES and r['id'] not in links]
    chain_group, merged = {}, {}
    for r in loaded['runs']:
        if r['row_id'] in root:
            target = chain_group.setdefault(root[r['row_id']], r['group'])
            merged[r['group']] = target
    return ended, merged


# ---------------------------------------------------------------- policies (each over kept runs)

def c1_quiet_backoff(runs, loaded, ctx, *, k, ceiling):
    """Skip slots of a recurring row after ``k`` quiet runs, doubling up to ``ceiling``; reset on news."""
    rows, skipped, state = loaded['rows'], set(), {}
    for r in runs:
        if not _recurring(rows.get(r['row_id']) or {}):
            continue
        s = state.setdefault(r['row_id'], {'streak': 0, 'factor': 1, 'left': 0, 'pending': False})
        if s['left'] > 0 and r['job_id'] not in ctx['promised']:
            s['left'] -= 1
            skipped.add(r['job_id'])
            s['pending'] = s['pending'] or r['delivered'] or r['effect']
            continue
        s['left'] = 0
        news = r['delivered'] or r['effect'] or s['pending']
        s['pending'] = False
        if news:
            s.update(streak=0, factor=1)
            continue
        s['streak'] += 1
        if s['streak'] >= k:
            s['factor'] = min(s['factor'] * 2, ceiling)
            s['left'] = s['factor'] - 1
    return skipped


def engaged(r, ctx, window):
    if r['job_id'] in ctx['acted']:
        return True
    t = ctx['sent_at'].get(r['job_id'], r['created'])
    times = ctx['owner_msgs'].get((r['channel'], r['chat_id']), ())
    return any(t < m <= t + window for m in times)


def c2_unacknowledged_pause(runs, loaded, ctx, *, n, window_hours):
    """A self-set row pauses after ``n`` delivered results with no owner engagement; owner rows never do."""
    skipped, unanswered, paused = set(), collections.Counter(), set()
    for r in runs:
        if r['accepted_by'] not in prep.SELF_SET:
            continue
        if r['row_id'] in paused:
            skipped.add(r['job_id'])
            continue
        if not r['delivered']:
            continue
        if engaged(r, ctx, window_hours * 3600):
            unanswered[r['row_id']] = 0
        else:
            unanswered[r['row_id']] += 1
            if unanswered[r['row_id']] >= n:
                paused.add(r['row_id'])
    return skipped


def c4_call_cap(runs, loaded, ctx, *, cap):
    """Skip a commitment's runs once its unattended engine calls that owner-local day reach ``cap``."""
    used, skipped = collections.Counter(), set()
    for r in runs:
        key = (r['group'], dt.datetime.fromtimestamp(r['created'], KST).date())
        if used[key] >= cap:
            skipped.add(r['job_id'])
            continue
        used[key] += r['calls']
    return skipped


def daily_owner_row_calls(loaded):
    per = collections.Counter()
    for r in loaded['runs']:
        if r['owner_row']:
            per[(r['row_id'], dt.datetime.fromtimestamp(r['created'], KST).date())] += r['calls']
    return sorted(per.values())


def percentile(values, p):
    if not values:
        return 0
    return values[min(len(values) - 1, max(0, math.ceil(p / 100 * len(values)) - 1))]


# ---------------------------------------------------------------- replay and guard accounting

def replay(loaded, ctx, policies, *, days):
    """Apply ``policies`` (list of (name, params)) in order; measure kept runs and the guard events."""
    runs = [dict(r) for r in loaded['runs']]
    links, root, ended_rows = {}, {}, None
    versioners = [(VERSIONERS[name], params) for name, params in policies if name in VERSIONERS]
    if versioners:
        for versioner, params in versioners:
            links.update(versioner(loaded, ctx, **params))
        root = chain_roots(links)
        ended_rows, merged = c3_versions(loaded, links, root)
        for r in runs:
            r['group'] = merged.get(r['group'], r['group'])
    skipped = set()
    for name, params in policies:
        if name in POLICIES:
            kept = [r for r in runs if r['job_id'] not in skipped]
            skipped |= POLICIES[name](kept, loaded, ctx, **params)
    guard = collections.Counter()
    chain = lambda rid: root.get(rid, rid)  # noqa: E731
    kept = [r for r in runs if r['job_id'] not in skipped]
    kept_by_chain = collections.defaultdict(list)
    for r in kept:
        kept_by_chain[chain(r['row_id'])].append(r)
    for r in runs:
        if r['job_id'] not in skipped:
            continue
        guard['skipped_runs'] += 1
        guard['skipped_calls'] += r['calls']
        if r['job_id'] in ctx['promised']:
            guard['report_promises_skipped'] += 1
        if not (r['delivered'] or r['effect']):
            continue
        nxt = next((k for k in kept_by_chain[chain(r['row_id'])] if k['created'] > r['created']), None)
        delayed = nxt is not None and nxt['created'] - r['created'] <= ctx['cadence'].get(r['row_id'], 86400)
        if delayed:
            nxt['delivered'] = nxt['delivered'] or r['delivered']
            nxt['effect'] = nxt['effect'] or r['effect']
        fate = 'delayed' if delayed else 'lost'
        if r['delivered'] and ctx.get('bound', {}).get(r['job_id']):
            guard[f'acted_on_deliveries_{fate}'] += 1   # round 2: a result the owner acted on
        if r['delivered']:
            guard[f"{'owner_row' if r['owner_row'] else 'other_row'}_deliveries_{fate}"] += 1
        if r['effect']:
            guard[f'effect_runs_{fate}'] += 1
    owner_rows_ran = {r['row_id'] for r in runs if r['owner_row']}
    owner_rows_kept = {r['row_id'] for r in kept if r['owner_row']}
    guard['owner_rows_silenced'] = len(owner_rows_ran - owner_rows_kept)
    guard['owner_row_delivered_runs'] = sum(r['delivered'] for r in runs if r['owner_row'])
    if 'bound' in ctx:
        guard['acted_on_delivered_runs'] = sum(1 for r in runs if r['delivered'] and ctx['bound'].get(r['job_id']))
    if versioners:
        in_period = [r for r in links if loaded['start'] <= (loaded['rows'][r].get('created_at') or 0) < loaded['end']]
        guard['versioned_rows'] = len(in_period)
    guard['affected_runs'] = sum(1 for r in runs if r['job_id'] in skipped or r['row_id'] in root)
    return cm.summarize(loaded, kept, days=days, ended_rows=ended_rows), dict(guard)


# ---------------------------------------------------------------- tuning and the adoption rule

#: Skip policies by candidate name, and the candidates that relabel rows as versions instead.
POLICIES = {'C1': c1_quiet_backoff, 'C2': c2_unacknowledged_pause, 'C4': c4_call_cap}
VERSIONERS = {'C3': versions}


def relative(base, value):
    if base in (None, 0) or value is None:
        return 0.0
    return (value - base) / base


def verdict(base, cand, guard, *, minimum_affected=20):
    """The pre-registered adoption rule, applied to one candidate's held-out replay."""
    changes = {m: round(relative(base[m], cand[m]), 3) for m in METRICS}
    improved = [m for m, c in changes.items() if c <= -0.20]
    worse = [m for m, c in changes.items() if c > 0.05]
    delivered = guard.get('owner_row_delivered_runs', 0) or 1
    g = {
        'no_effect_run_lost': guard.get('effect_runs_lost', 0) == 0,
        'owner_deliveries_lost_le_2pct': guard.get('owner_row_deliveries_lost', 0) / delivered <= 0.02,
        'owner_deliveries_delayed_le_10pct': guard.get('owner_row_deliveries_delayed', 0) / delivered <= 0.10,
        'no_report_promise_skipped': guard.get('report_promises_skipped', 0) == 0,
    }
    if 'acted_on_delivered_runs' in guard:
        # Round 2 (pre-registered): a result the owner acted on is guarded like an owner row's delivery.
        g['acted_on_deliveries_lost_le_2pct'] = (guard.get('acted_on_deliveries_lost', 0)
                                                 / (guard['acted_on_delivered_runs'] or 1) <= 0.02)
    keeps_owner_decisions = guard.get('owner_rows_silenced', 0) == 0
    if guard.get('affected_runs', 0) < minimum_affected:
        result = 'insufficient'
    elif improved and not worse and all(g.values()) and keeps_owner_decisions:
        result = 'adopted'
    else:
        result = 'rejected'
    return {'verdict': result, 'relative_change': changes, 'improved_ge_20pct': improved,
            'worse_gt_5pct': worse, 'guard_checks': g, 'owner_decisions_kept': keeps_owner_decisions}


def tune(loaded, ctx, name, *, days):
    """Pick the dev parameters: guards hold on dev, then most metrics improved >= 20 %, then the largest
    summed relative improvement, then the fewest skipped runs (the most conservative)."""
    base = cm.summarize(loaded, days=days)
    best, grid = None, []
    for params in GRID[name]:
        applied = dict(params)
        if name == 'C4':
            applied = {'cap': percentile(daily_owner_row_calls(loaded), params['percentile'])}
        metrics, guard = replay(loaded, ctx, [(name, applied)], days=days)
        v = verdict(base, metrics, guard, minimum_affected=0)
        holds = all(v['guard_checks'].values()) and v['owner_decisions_kept'] and not v['worse_gt_5pct']
        score = (holds, len(v['improved_ge_20pct']), -sum(v['relative_change'].values()), -guard.get('skipped_runs', 0))
        grid.append({'params': params, 'applied': applied, 'skipped_runs': guard.get('skipped_runs', 0),
                     'holds': holds, 'relative_change': v['relative_change']})
        if best is None or score > best[0]:
            best = (score, params, applied, metrics, guard, v)
    return {'params': best[1], 'applied': best[2], 'dev_metrics': _short(best[3]), 'dev_guard': best[4],
            'dev_check': best[5], 'dev_grid': grid}


def _short(m):
    return {k: v for k, v in m.items() if k.startswith(('M1_self_set_run', 'M2_', 'M3_', 'M4_', 'G_', 'unattended'))}


def period(path, bounds):
    start, end = (dt.datetime.fromisoformat(b).timestamp() for b in bounds)
    loaded = cm.load(path, start=start, end=end)
    return loaded, context(loaded), round((end - start) / 86400)


def run_round(path):
    dev, dev_ctx, dev_days = period(path, DEV)
    held, held_ctx, held_days = period(path, HELD_OUT)
    held_base = cm.summarize(held, days=held_days)
    out = {'dev_baseline': _short(cm.summarize(dev, days=dev_days)), 'held_out_baseline': _short(held_base),
           'candidates': {}}
    for name in ('C1', 'C2', 'C3', 'C4'):
        tuned = tune(dev, dev_ctx, name, days=dev_days)
        metrics, guard = replay(held, held_ctx, [(name, tuned['applied'])], days=held_days)
        out['candidates'][name] = {**tuned, 'held_out_metrics': _short(metrics), 'held_out_guard': guard,
                                   'held_out_check': verdict(held_base, metrics, guard)}
    adopted = [n for n, c in out['candidates'].items() if c['held_out_check']['verdict'] == 'adopted']
    order = [n for n in ('C3', 'C2', 'C1', 'C4')]
    for label, names in (('adopted', [n for n in order if n in adopted]), ('all_four', order)):
        if not names:
            out[f'combination_{label}'] = {'candidates': []}
            continue
        policies = [(n, out['candidates'][n]['applied']) for n in names]
        metrics, guard = replay(held, held_ctx, policies, days=held_days)
        out[f'combination_{label}'] = {'candidates': names, 'held_out_metrics': _short(metrics),
                                       'held_out_guard': guard, 'held_out_check': verdict(held_base, metrics, guard)}
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    result = run_round(args.store_copy)
    text = json.dumps(result, indent=2, ensure_ascii=False, default=str)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as fh:
            fh.write(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
