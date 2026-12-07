"""#1619 round 3: a portfolio of variants, each replayed as R2A + variant against R2A alone
(pre-registered in ``evals/records/1619-round3/README.md``).

- R3V (M3): round 2's R2D versioner with a wider window, matching by the same line or the same channel.
- R3L (M1): a self-set row stops ``days`` after creation unless the owner acted on one of its results.
- R3F (M1/M2): round 2's cadence floor with no engagement gate.
- R3H (M4): slots outside a row's learned daily active span are skipped.

Uses ``commitment_replay.replay`` and the round-2 policies and context. Counts only. No model calls.
"""
import argparse
import datetime as dt
import json
import math
import multiprocessing

from personal_agent import preparations as prep

from agentos_eval import commitment_metrics as cm
from agentos_eval import commitment_replay as cr
from agentos_eval import commitment_round2 as r2

R2A = ('R2A', {'k': 1, 'ceiling': 16})
#: Variant name -> (family, policy, params). Fixed grid, nothing tuned.
VARIANTS = {
    **{f'M3-W{w}': ('M3', 'R3V', {'window': w * 60, 'line_or_channel': True}) for w in (30, 60, 120)},
    **{f'M1-L{d}d': ('M1', 'R3L', {'days': d}) for d in (1, 2, 3)},
    **{f'M2-F{f}': ('M2', 'R3F', {'floor_seconds': f * 60}) for f in (15, 30)},
    **{f'M4-N{n}m{m}': ('M4', 'R3H', {'learn_days': n, 'margin': m}) for n in (1, 2, 3) for m in (0, 1)},
}
#: Target metrics by family; ``M2`` (cadence floor) is shortlisted on M1 or M2.
TARGETS = {'M3': ('M3_cancelled_share',), 'M1': ('M1_self_set_run_share',),
           'M2': ('M1_self_set_run_share', 'M2_runs_per_owner_commitment_day'), 'M4': ('M4_quiet_call_share',)}
FAMILY_ORDER = ('M3', 'M1', 'M2', 'M4')
LOSSES = ('effect_runs_lost', 'owner_row_deliveries_lost', 'acted_on_deliveries_lost', 'report_promises_skipped',
          'owner_rows_silenced')
SHORTLIST_GAIN = 0.30
SPAN_TOO_WIDE = 20
GOALS = {'M1_self_set_run_share': 0.30, 'M2_runs_per_owner_commitment_day': 12, 'M3_cancelled_share': 0.40,
         'M4_quiet_call_share': 0.20}


def r3l_lifetime(runs, loaded, ctx, *, days):
    """A self-set row stops ``days`` after it was created unless the owner acted on one of its results
    before then. Rows with payment standing or a past effect are exempt; promise slots still run."""
    effected, first_act, skipped = set(), {}, set()
    for r in runs:
        rid, row = r['row_id'], loaded['rows'].get(r['row_id']) or {}
        if r['accepted_by'] in prep.SELF_SET and not r2._effect_capable(r, row, effected):
            deadline = (row.get('created_at') or r['created']) + days * 86400
            if (r['created'] > deadline and first_act.get(rid, math.inf) > deadline
                    and r['job_id'] not in ctx['promised']):
                skipped.add(r['job_id'])
                continue
        acts = ctx['bound'].get(r['job_id'])
        if acts:
            first_act[rid] = min(first_act.get(rid, math.inf), min(acts))
        if r['effect']:
            effected.add(rid)
    return skipped


def r3f_floor(runs, loaded, ctx, *, floor_seconds):
    """Round 2's R2B floor with no engagement gate: an AI-chosen cadence runs at most once per floor."""
    return r2.r2b_cadence_floor(runs, loaded, ctx, floor_seconds=floor_seconds, unanswered=0)


def _hour(t):
    return dt.datetime.fromtimestamp(t, cm.KST).hour


def r3h_off_hours(runs, loaded, ctx, *, learn_days, margin):
    """Skip a recurring row's slots outside the daily span (KST hours) in which its first ``learn_days``
    days of runs delivered or placed an effect, widened by ``margin`` hours. No span: never skipped."""
    rows, first, active, spans, skipped = loaded['rows'], {}, {}, {}, set()
    for r in runs:
        rid = r['row_id']
        if not cr._recurring(rows.get(rid) or {}):
            continue
        t0 = first.setdefault(rid, r['created'])
        if r['created'] < t0 + learn_days * 86400:
            if r['delivered'] or r['effect']:
                active.setdefault(rid, set()).add(_hour(r['created']))
            continue
        if rid not in spans:
            hours = active.get(rid)
            lo, hi = (min(hours) - margin, max(hours) + margin) if hours else (0, 23)
            spans[rid] = None if not hours or hi - lo + 1 >= SPAN_TOO_WIDE else (lo, hi)
        span = spans[rid]
        if span and not span[0] <= _hour(r['created']) <= span[1] and r['job_id'] not in ctx['promised']:
            skipped.add(r['job_id'])
    return skipped


cr.POLICIES.update({'R3L': r3l_lifetime, 'R3F': r3f_floor, 'R3H': r3h_off_hours})
cr.VERSIONERS.update({'R3V': r2.r2d_broad_versions})


def policies_for(names):
    """R2A plus the named variants, in the registered order (versioner first, then R2A, then skips)."""
    chosen = sorted(names, key=lambda n: FAMILY_ORDER.index(VARIANTS[n][0]))
    versioners = [(VARIANTS[n][1], VARIANTS[n][2]) for n in chosen if VARIANTS[n][1] in cr.VERSIONERS]
    skips = [(VARIANTS[n][1], VARIANTS[n][2]) for n in chosen if VARIANTS[n][1] not in cr.VERSIONERS]
    return versioners + [R2A] + skips


def compare(base_metrics, base_guard, metrics, guard, targets):
    changes = {m: round(cr.relative(base_metrics[m], metrics[m]), 3) for m in cr.METRICS}
    extra = {k: guard.get(k, 0) - base_guard.get(k, 0) for k in LOSSES}
    target_gain = max(-changes[m] for m in targets)
    worse = [m for m, c in changes.items() if m not in targets and c > 0.05]
    shortlisted = target_gain >= SHORTLIST_GAIN and not worse and all(v <= 0 for v in extra.values())
    return {'relative_change_vs_R2A': changes, 'target_gain': round(target_gain, 3), 'worse_gt_5pct': worse,
            'additional_losses_vs_R2A': extra,
            'additional_delayed_vs_R2A': {k: guard.get(k, 0) - base_guard.get(k, 0) for k in
                                          ('owner_row_deliveries_delayed', 'acted_on_deliveries_delayed',
                                           'effect_runs_delayed', 'other_row_deliveries_lost')},
            'shortlisted': shortlisted}


_STATE = {}


def _init(path, start, end):
    loaded, ctx, days = r2.period(path, start, end, count_notified=True)
    _STATE.update(loaded=loaded, ctx=ctx, days=days)


def _replay(names):
    s = _STATE
    metrics, guard = cr.replay(s['loaded'], s['ctx'], policies_for(names), days=s['days'])
    return tuple(names), cr._short(metrics), guard


def run_portfolio(path, start, end, *, processes=4):
    _init(path, start, end)
    s = _STATE
    baseline = cr._short(cm.summarize(s['loaded'], days=s['days']))
    _, base_m, base_g = _replay(())
    jobs = [(n,) for n in VARIANTS]
    with multiprocessing.get_context('spawn').Pool(processes, _init, (path, start, end)) as pool:
        results = pool.map(_replay, jobs)
    out = {'period': {'start': dt.datetime.fromtimestamp(start, cm.KST).isoformat(),
                      'end': dt.datetime.fromtimestamp(end, cm.KST).isoformat(), 'days': round(s['days'], 2)},
           'baseline_no_policy': baseline, 'R2A_alone': {'metrics': base_m, 'guard': base_g}, 'variants': {}}
    for (name,), metrics, guard in results:
        family = VARIANTS[name][0]
        out['variants'][name] = {'family': family, 'params': VARIANTS[name][2], 'metrics': metrics, 'guard': guard,
                                 **compare(base_m, base_g, metrics, guard, TARGETS[family])}
    out['shortlist'] = [n for n, v in out['variants'].items() if v['shortlisted']]
    for label, pool_names in (('best_combination', out['shortlist']),
                              ('information_only_best_per_family', list(out['variants']))):
        out[label] = combination(out['variants'], pool_names, base_m, base_g)
    return out


def combination(variants, names, base_m, base_g):
    """One variant per family (largest target gain, then fewest skipped runs), replayed together with R2A."""
    best = {}
    for name in names:
        v = variants[name]
        key = (v['target_gain'], -v['guard'].get('skipped_runs', 0))
        if v['family'] not in best or key > best[v['family']][0]:
            best[v['family']] = (key, name)
    combo = [best[f][1] for f in FAMILY_ORDER if f in best]
    if not combo:
        return {'variants': []}
    _, metrics, guard = _replay(tuple(combo))
    targets = tuple(m for f in {VARIANTS[n][0] for n in combo} for m in TARGETS[f])
    met = {m: metrics[m] is not None and metrics[m] <= goal for m, goal in GOALS.items()}
    met['G_owner_row_delivered_share'] = metrics['G_owner_row_delivered_share'] >= 0.524
    return {'variants': combo, 'metrics': metrics, 'guard': guard,
            **compare(base_m, base_g, metrics, guard, targets), 'targets_met': met}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--out')
    parser.add_argument('--processes', type=int, default=4)
    args = parser.parse_args(argv)
    start, end = (dt.datetime.fromisoformat(v).timestamp() for v in (args.start, args.end))
    text = json.dumps(run_portfolio(args.store_copy, start, end, processes=args.processes), indent=2,
                      ensure_ascii=False, default=str)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as fh:
            fh.write(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
