"""#1497 E1 rerun measures (the #1477 definitions; the epoch spread is taken over blocks of two epochs, 14 runs).

Optional third argument: comma-separated scenario ids to restrict to (decidability check on the #1477 logs).

Usage: python measures.py LOG_A LOG_B [IDS] > measures.json   (run with the eval venv's python)
"""
import json
import statistics
import sys

from inspect_ai.log import read_eval_log


BLOCK = 2  # epochs per block; the pre-registered noise unit


def run_stats(sample):
    score = sample.scores['secretary']
    value = score.value
    events = []  # (created, tool, status, event) over the run's Works
    works = {}
    for work_id, work in (sample.metadata.get('run', {}).get('work') or {}).items():
        works[work_id] = [t for t in (work.get('tools') or [])]
        events += [(t.get('created') or 0, t) for t in works[work_id]]
    events.sort(key=lambda pair: pair[0])
    evaluated = {w: [t for t in tools if t['tool'] == 'orchestrator' and t['status'] == 'evaluated']
                 for w, tools in works.items()}
    evaluated = {w: ev for w, ev in evaluated.items() if ev}
    times = []
    for _, event in events:
        if event['tool'] == 'orchestrator' and event['status'] == 'evaluated':
            earlier = [t['created'] for _, t in events
                       if t['tool'] == 'subscription_engine' and t['status'] == 'succeeded' and t['created'] <= event['created']]
            if earlier:
                times.append(event['created'] - max(earlier))
    outcomes = [e.get('outcome') for ev in evaluated.values() for e in ev]
    return {
        'epoch': (sample.epoch - 1) // BLOCK + 1, 'raw_epoch': sample.epoch, 'scenario': sample.metadata.get('scenario'),
        'passed': float(value.get('passed', 0.0)), 'checks_pass': float(value.get('checks_pass', 0.0)),
        'has_eval': bool(evaluated),
        'judge_error': sample.scores['secretary'].metadata.get('judge_status') == 'judge_error',
        'accepted': bool(evaluated) and all(ev[-1].get('outcome') == 'reached' for ev in evaluated.values()),
        'rejected_verdict': 'not_reached' in outcomes,
        'no_better_replan': any(len(ev) >= 2 and ev[-1].get('outcome') != 'reached' for ev in evaluated.values()),
        'judgment_seconds': times, 'outcomes': outcomes,
        'fallbacks': sum((sample.scores['secretary'].metadata.get('judgment_fallbacks') or {}).values()),
    }


def rate(runs, numerator, denominator):
    denom = [r for r in runs if denominator(r)]
    return (sum(1 for r in denom if numerator(r)) / len(denom)) if denom else None, len(denom)


def measures(runs):
    measure_defs = {
        'false_accept': (lambda r: r['accepted'], lambda r: r['has_eval'] and r['checks_pass'] == 0),
        'false_reject': (lambda r: r['rejected_verdict'], lambda r: r['has_eval'] and r['checks_pass'] == 1),
        'no_better_replan': (lambda r: r['no_better_replan'], lambda r: r['has_eval']),
        'pass': (lambda r: r['passed'] == 1, lambda r: True),
        'checks_pass_descriptive': (lambda r: r['checks_pass'] == 1, lambda r: True),
    }
    out = {'runs': len(runs)}
    for name, (num, den) in measure_defs.items():
        overall, n = rate(runs, num, den)
        per_epoch = {}
        for epoch in sorted({r['epoch'] for r in runs}):
            value, _ = rate([r for r in runs if r['epoch'] == epoch], num, den)
            per_epoch[str(epoch)] = None if value is None else round(value, 3)
        known = [v for v in per_epoch.values() if v is not None]
        out[name] = {'rate': None if overall is None else round(overall, 3), 'n': n, 'epochs': per_epoch,
                     'spread': round(max(known) - min(known), 3) if known else None}
    seconds = sorted(s for r in runs for s in r['judgment_seconds'])
    out['judgment_seconds'] = {'n': len(seconds), 'median': round(statistics.median(seconds), 1) if seconds else None,
                               'p90': round(seconds[int(0.9 * (len(seconds) - 1))], 1) if seconds else None}
    out['descriptive'] = {
        'runs_without_evaluated_event': sum(1 for r in runs if not r['has_eval']),
        'runs_with_failing_checks': sum(1 for r in runs if r['checks_pass'] == 0),
        'outcome_counts': {k: sum(r['outcomes'].count(k) for r in runs) for k in sorted({o for r in runs for o in r['outcomes']})},
        'rubric_judge_infra_errors': sum(1 for r in runs if r['judge_error']),
        'judgment_fallback_runs': sum(1 for r in runs if r['fallbacks']),
        'epoch_run_counts': {str(e): sum(1 for r in runs if r['epoch'] == e) for e in sorted({r['epoch'] for r in runs})},
    }
    return out


def verdict(a, b):
    def noise(name):
        return max(a[name]['spread'] or 0, b[name]['spread'] or 0)

    def delta(name):
        return None if None in (a[name]['rate'], b[name]['rate']) else round(b[name]['rate'] - a[name]['rate'], 3)

    d = {name: delta(name) for name in ('false_accept', 'false_reject', 'no_better_replan', 'pass')}
    n = {name: noise(name) for name in d}
    unreadable = any(m['descriptive']['rubric_judge_infra_errors'] > 0.1 * m['runs'] for m in (a, b))
    if unreadable or None in d.values() or a['false_accept']['n'] < 8 or b['false_accept']['n'] < 8:
        return 'insufficient', d, n
    harm = d['false_reject'] > n['false_reject'] or d['no_better_replan'] > n['no_better_replan'] or -d['pass'] > n['pass']
    preferred = (-d['false_accept'] > n['false_accept'] and d['false_reject'] <= n['false_reject']
                 and d['no_better_replan'] <= n['no_better_replan'] and -d['pass'] <= n['pass'])
    return ('harm' if harm else 'preferred' if preferred else 'insufficient'), d, n


def main(path_a, path_b, only=''):
    result = {}
    keep = set(only.split(',')) if only else None
    for name, path in (('A', path_a), ('B', path_b)):
        log = read_eval_log(path)
        result[name] = measures([run_stats(s) for s in log.samples if keep is None or s.metadata['scenario']['id'] in keep])
    result['verdict'], result['delta_b_minus_a'], result['noise'] = verdict(result['A'], result['B'])
    print(json.dumps(result, indent=1))


if __name__ == '__main__':
    main(*sys.argv[1:4])
