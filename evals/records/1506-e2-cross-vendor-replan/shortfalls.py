"""#1506 decidability: count first-attempt shortfalls and shortfall-triggered re-plans per scenario in existing eval logs.

A *first-attempt shortfall* is a Work whose attempt 1 was judged `not_reached` by the orchestrator's outcome judgment
(`orchestrator` tool event, status `evaluated`, attempt 1). A *shortfall-triggered re-plan* is an evaluated event with
outcome `not_reached` whose `next` is `redelegate` (the re-plan R2 of #1423 widens to the combined AIs).

Usage: python shortfalls.py [--worker codex] [--model gpt-6.2-sol] LOG... > shortfalls.json   (the eval venv's python)
Without log arguments it reads every `*.eval` under the eval home's `logs`. Logs recorded before the orchestrator's
`evaluated` events existed contribute no rows. No model call.
"""
import argparse
import collections
import glob
import json
import os
import sys

from inspect_ai.log import read_eval_log


def rows(path, worker, model):
    log = read_eval_log(path)
    meta = log.eval.metadata or {}
    if worker and meta.get('worker') != worker:
        return
    if model and (meta.get('worker_model') or '') != model:
        return
    for sample in log.samples or []:
        scenario = sample.metadata['scenario']['id']
        evaluated = []
        for work in ((sample.metadata or {}).get('run', {}).get('work') or {}).values():
            evaluated.append(sorted((t for t in work.get('tools') or []
                                     if t['tool'] == 'orchestrator' and t['status'] == 'evaluated'),
                                    key=lambda t: t.get('attempt') or 0))
        evaluated = [ev for ev in evaluated if ev]
        first = [ev[0] for ev in evaluated]
        yield {
            'log': os.path.basename(path), 'scenario': scenario,
            'has_eval': bool(evaluated),
            'first_attempt_shortfalls': sum(1 for e in first if e.get('outcome') == 'not_reached'),
            'shortfall_replans': sum(1 for ev in evaluated for e in ev
                                     if e.get('outcome') == 'not_reached' and e.get('next') == 'redelegate'),
            'first_attempt_works': len(first),
            'passed': float(sample.scores['secretary'].value.get('passed', 0.0)),
            'next_values': dict(collections.Counter(e.get('next') for ev in evaluated for e in ev)),
        }


def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument('--worker', default='')
    parser.add_argument('--model', default='')
    parser.add_argument('logs', nargs='*')
    args = parser.parse_args(argv)
    home = os.environ.get('AGENTOS_EVAL_HOME') or os.path.expanduser('~/.local/share/agentos-evals')
    paths = args.logs or sorted(glob.glob(os.path.join(home, 'logs', '*.eval')))
    per = collections.OrderedDict()
    logs = collections.OrderedDict()
    for path in paths:
        try:
            found = list(rows(path, args.worker, args.model))
        except Exception as exc:  # an unreadable log is reported, never skipped silently
            logs[os.path.basename(path)] = f'unreadable: {type(exc).__name__}'
            continue
        if not any(r['has_eval'] for r in found):
            continue
        logs[os.path.basename(path)] = len(found)
        for r in found:
            s = per.setdefault(r['scenario'], {'runs': 0, 'runs_with_eval': 0, 'works': 0, 'first_attempt_shortfalls': 0,
                                               'shortfall_replans': 0, 'passed': 0.0})
            s['runs'] += 1
            s['runs_with_eval'] += int(r['has_eval'])
            s['works'] += r['first_attempt_works']
            s['first_attempt_shortfalls'] += r['first_attempt_shortfalls']
            s['shortfall_replans'] += r['shortfall_replans']
            s['passed'] += r['passed']
    ordered = dict(sorted(per.items(), key=lambda kv: -kv[1]['shortfall_replans']))
    for s in ordered.values():
        s['per_run_replan_rate'] = round(s['shortfall_replans'] / s['runs'], 3) if s['runs'] else None
        s['pass_rate'] = round(s['passed'] / s['runs'], 3) if s['runs'] else None
    print(json.dumps({'filter': {'worker': args.worker, 'model': args.model}, 'logs': logs, 'scenarios': ordered,
                      'total_runs': sum(s['runs'] for s in ordered.values()),
                      'total_shortfall_replans': sum(s['shortfall_replans'] for s in ordered.values())}, indent=1))


if __name__ == '__main__':
    main(sys.argv[1:])
