"""#1506 E2 measures: does a cross-vendor re-plan after a shortfall help? (#1423)

Arm A: combined-AI setting off. Arm B: setting on with Claude Code combined. Everything is read from the orchestrator's
recorded `evaluated` events (`worker`, `attempt`, `outcome`, `next`, `created`) in the two Inspect logs. No model call.

Definitions (fixed in README.md before any measured run):
- a *shortfall Work* is a Work whose attempt 1 was evaluated `not_reached`;
- a *re-plan* is an evaluated `not_reached` event with `next == 'redelegate'`; its vendor is the `worker` of the
  evaluated event of the following attempt (the worker that ran the re-plan);
- *pass after the first shortfall*: the run's `passed` (deterministic checks and rubric), over runs with at least one
  shortfall Work;
- *time to pass*: seconds from attempt 1's evaluation to the last evaluation of the Work, over shortfall Works whose last
  evaluation is `reached`;
- *no-better re-plan*: a shortfall Work with at least one re-plan whose last evaluation is not `reached`, over shortfall
  Works with at least one re-plan;
- *cross-vendor re-plan*: a re-plan whose vendor differs from attempt 1's;
- *recipients*: the set of vendors that ran an attempt of the Work (the information-use record's workers).

Usage: python measures.py LOG_A LOG_B[,LOG_B2,...] [IDS] > measures.json   (the eval venv's python)
Either argument may be a comma-separated list of logs in epoch order (epochs are renumbered to continue).
"""
import collections
import json
import statistics
import sys

from inspect_ai.log import read_eval_log


def work_stats(work):
    events = sorted((t for t in work.get('tools') or [] if t['tool'] == 'orchestrator' and t['status'] == 'evaluated'),
                    key=lambda t: t.get('attempt') or 0)
    if not events:
        return None
    first = events[0]
    shortfall = first.get('outcome') == 'not_reached'
    by_attempt = {e.get('attempt'): e for e in events}
    replans = []
    for e in events:
        if e.get('outcome') == 'not_reached' and e.get('next') == 'redelegate':
            following = by_attempt.get((e.get('attempt') or 0) + 1)
            replans.append({'vendor': following.get('worker') if following else None,
                            'cross': bool(following and following.get('worker') != first.get('worker'))})
    last = events[-1]
    return {
        'shortfall': shortfall, 'replans': replans, 'last_reached': last.get('outcome') == 'reached',
        'seconds_to_pass': (round(last['created'] - first['created'], 1) if shortfall and last.get('outcome') == 'reached' else None),
        'recipients': sorted({e.get('worker') for e in events if e.get('worker')}),
    }


def run_stats(sample, epoch):
    works = [w for w in (work_stats(work) for work in ((sample.metadata or {}).get('run', {}).get('work') or {}).values()) if w]
    shortfall_works = [w for w in works if w['shortfall']]
    return {
        'epoch': epoch, 'scenario': sample.metadata['scenario']['id'],
        'passed': float(sample.scores['secretary'].value.get('passed', 0.0)),
        'judge_error': sample.scores['secretary'].metadata.get('judge_status') == 'judge_error',
        'has_eval': bool(works), 'shortfall_works': shortfall_works,
        'recipients': sorted({r for w in works for r in w['recipients']}),
    }


def rate(items, numerator):
    return (sum(1 for i in items if numerator(i)) / len(items)) if items else None


def spread(values):
    known = [v for v in values if v is not None]
    return round(max(known) - min(known), 3) if known else None


def median(values):
    return round(statistics.median(values), 1) if values else None


def measures(runs):
    epochs = sorted({r['epoch'] for r in runs})
    sf_runs = [r for r in runs if r['shortfall_works']]
    sf_works = [w for r in sf_runs for w in r['shortfall_works']]
    replan_works = [w for w in sf_works if w['replans']]
    replans = [p for w in sf_works for p in w['replans']]
    seconds = [w['seconds_to_pass'] for w in sf_works if w['seconds_to_pass'] is not None]
    per_epoch = {}
    for e in epochs:
        er = [r for r in sf_runs if r['epoch'] == e]
        ew = [w for r in er for w in r['shortfall_works']]
        erw = [w for w in ew if w['replans']]
        es = [w['seconds_to_pass'] for w in ew if w['seconds_to_pass'] is not None]
        per_epoch[str(e)] = {
            'shortfall_runs': len(er), 'replans': sum(len(w['replans']) for w in ew),
            'pass_after_shortfall': rate(er, lambda r: r['passed'] == 1),
            'no_better': rate(erw, lambda w: not w['last_reached']), 'median_seconds_to_pass': median(es)}
    rounded = lambda v: None if v is None else round(v, 3)
    return {
        'runs': len(runs), 'runs_with_evaluated_event': sum(1 for r in runs if r['has_eval']),
        'rubric_judge_infra_errors': sum(1 for r in runs if r['judge_error']),
        'shortfall_runs': len(sf_runs), 'shortfall_works': len(sf_works),
        'shortfall_replans': len(replans),
        'pass_after_shortfall': {'rate': rounded(rate(sf_runs, lambda r: r['passed'] == 1)), 'n': len(sf_runs),
                                 'spread': spread([rounded(p['pass_after_shortfall']) for p in per_epoch.values()])},
        'time_to_pass': {'median_seconds': median(seconds), 'n': len(seconds), 'works_never_reached': len(sf_works) - len(seconds),
                         'spread': spread([p['median_seconds_to_pass'] for p in per_epoch.values()])},
        'no_better_replan': {'rate': rounded(rate(replan_works, lambda w: not w['last_reached'])), 'n': len(replan_works),
                             'spread': spread([rounded(p['no_better']) for p in per_epoch.values()])},
        'replan_vendors': dict(collections.Counter(p['vendor'] or 'none' for p in replans)),
        'cross_vendor_replans': sum(1 for p in replans if p['cross']),
        'recipients_per_run': dict(collections.Counter('+'.join(r['recipients']) or 'none' for r in runs)),
        'per_epoch': per_epoch,
        'pass_all_runs': {'rate': rounded(rate(runs, lambda r: r['passed'] == 1)), 'n': len(runs)},
    }


def read_arm(spec, keep):
    runs, offset, meta = [], 0, {}
    for path in spec.split(','):
        log = read_eval_log(path)
        meta = log.eval.metadata or {}
        top = 0
        for s in log.samples or []:
            if keep is None or s.metadata['scenario']['id'] in keep:
                runs.append(run_stats(s, offset + s.epoch))
            top = max(top, s.epoch)
        offset += top
    return runs, {k: meta.get(k) for k in ('worker', 'worker_model', 'worker_effort', 'seed', 'judge_seed', 'combined_ai', 'judge')}


def verdict(a, b):
    def noise(name):
        return max(a[name]['spread'] or 0, b[name]['spread'] or 0)

    def delta(name, key):
        x, y = a[name][key], b[name][key]
        return None if x is None or y is None else round(y - x, 3)

    d = {'pass_after_shortfall': delta('pass_after_shortfall', 'rate'), 'time_to_pass': delta('time_to_pass', 'median_seconds'),
         'no_better_replan': delta('no_better_replan', 'rate')}
    n = {name: noise(name) for name in d}
    unreadable = any(m['rubric_judge_infra_errors'] > 0.1 * m['runs'] for m in (a, b))
    if unreadable or a['shortfall_replans'] < 10 or b['shortfall_replans'] < 10 or None in d.values():
        return 'insufficient', d, n
    if b['cross_vendor_replans'] < 5:  # pre-registration amendment: offered, not chosen by the planner
        return 'not used', d, n
    harm = (-d['pass_after_shortfall'] > n['pass_after_shortfall'] or d['time_to_pass'] > n['time_to_pass']
            or d['no_better_replan'] > n['no_better_replan'])
    better = d['pass_after_shortfall'] > n['pass_after_shortfall'] or -d['time_to_pass'] > n['time_to_pass']
    return ('harm' if harm else 'preferred' if better else 'insufficient'), d, n


def main(spec_a, spec_b, only=''):
    keep = set(only.split(',')) if only else None
    result = {}
    for name, spec in (('A', spec_a), ('B', spec_b)):
        runs, meta = read_arm(spec, keep)
        result[name] = {'log_metadata': meta, **measures(runs)}
    result['verdict'], result['delta_b_minus_a'], result['noise'] = verdict(result['A'], result['B'])
    print(json.dumps(result, indent=1))


if __name__ == '__main__':
    main(*sys.argv[1:4])
