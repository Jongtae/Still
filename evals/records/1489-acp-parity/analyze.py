"""#1489: per-arm measures and the parity rule from the sweeps' Inspect logs.

Usage (from evals/): <eval venv python> records/1489-acp-parity/analyze.py cli=<log> acp=<log> [cli=... acp=...]
Arms are given as label=<log.eval>; the first of a worker's two labels is the CLI control. Prints JSON.
"""
import json
import statistics
import sys
from collections import Counter, defaultdict

from inspect_ai.log import read_eval_log

sys.path.insert(0, '.')
from agentos_eval.report import records_from_samples  # noqa: E402


def load(path):
    log = read_eval_log(path)
    records = records_from_samples(log.samples)
    return [(sample.epoch, record) for sample, record in zip(log.samples, records)]


def mean(values):
    return round(sum(values) / len(values), 3) if values else None


def percentile(values, q):
    values = sorted(values)
    return round(values[min(len(values) - 1, int(q * len(values)))], 1) if values else None


def measures(rows):
    out = {'runs': len(rows), 'checks': {}, 'rubric': {}, 'per_epoch': defaultdict(lambda: defaultdict(list))}
    check, rubric, elapsed, classes, reasons = defaultdict(list), defaultdict(list), [], Counter(), Counter()
    per_epoch_elapsed = defaultdict(list)
    passed = []
    for epoch, rec in rows:
        for name, value in (rec.get('checks') or {}).items():
            check[name].append(bool(value))
            out['per_epoch'][name][epoch].append(bool(value))
        for name, dim in ((rec.get('judgment') or {}).get('dimensions') or {}).items():
            if isinstance(dim.get('score'), (int, float)):
                rubric[name].append(dim['score'])
                out['per_epoch'][name][epoch].append(dim['score'])
        passed.append(all((rec.get('checks') or {}).values()) if rec.get('checks') else False)
        out['per_epoch']['all_checks'][epoch].append(passed[-1])
        for seconds in rec.get('elapsed') or ():
            if isinstance(seconds, (int, float)):
                elapsed.append(seconds)
                per_epoch_elapsed[epoch].append(seconds)
        for cls in rec.get('failure_classes') or ():
            if cls:
                classes[cls] += 1
        for failure in rec.get('failures') or ():
            reasons[str(failure)[:120]] += 1
    out['checks'] = {name: {'n': len(v), 'mean': mean(v)} for name, v in check.items()}
    out['rubric'] = {name: {'n': len(v), 'mean': mean(v)} for name, v in rubric.items()}
    out['all_checks'] = mean(passed)
    spreads = {}
    for name, by_epoch in out.pop('per_epoch').items():
        means = [mean(v) for v in by_epoch.values() if v]
        spreads[name] = round(max(means) - min(means), 3) if means else None
    out['epoch_spread'] = spreads
    medians = [statistics.median(v) for v in per_epoch_elapsed.values() if v]
    out['turn_s'] = {'median': round(statistics.median(elapsed), 1) if elapsed else None,
                     'p90': percentile(elapsed, 0.9), 'n': len(elapsed),
                     'median_epoch_spread': round(max(medians) - min(medians), 1) if medians else None}
    out['failure_classes'] = dict(classes)
    out['failure_reasons'] = dict(reasons.most_common(8))
    return out


def parity(cli, acp):
    verdict = {'checks': {}, 'fail': []}
    for name in sorted(set(cli['checks']) | set(acp['checks']) | set(cli['rubric']) | set(acp['rubric'])):
        a = (cli['checks'].get(name) or cli['rubric'].get(name) or {}).get('mean')
        b = (acp['checks'].get(name) or acp['rubric'].get(name) or {}).get('mean')
        bar = max(cli['epoch_spread'].get(name) or 0, acp['epoch_spread'].get(name) or 0)
        ok = a is not None and b is not None and abs(a - b) <= bar
        verdict['checks'][name] = {'cli': a, 'acp': b, 'bar': bar, 'ok': ok}
        if not ok:
            verdict['fail'].append(f'rule 1: {name}')
    new = sorted(set(acp['failure_classes']) - set(cli['failure_classes']))
    if new:
        verdict['fail'].append(f'rule 2: new failure classes {new}')
    bar = max(cli['turn_s']['median_epoch_spread'] or 0, acp['turn_s']['median_epoch_spread'] or 0)
    delta = (acp['turn_s']['median'] or 0) - (cli['turn_s']['median'] or 0)
    verdict['time'] = {'delta_median_s': round(delta, 1), 'bar': bar, 'ok': delta <= bar}
    if delta > bar:
        verdict['fail'].append('rule 3: time')
    return verdict


def main(argv):
    arms = {}
    for item in argv:
        label, path = item.split('=', 1)
        arms[label] = measures(load(path))
    print(json.dumps({'arms': arms, **({'parity': parity(arms['cli'], arms['acp'])} if {'cli', 'acp'} <= set(arms) else {})},
                     indent=1, default=str))


if __name__ == '__main__':
    main(sys.argv[1:])
