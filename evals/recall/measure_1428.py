"""Per-pattern lexical (FTS5) baseline on the #1428 held-out split; model-free.

Reuse review: Adopt recall_report.run_arm and the existing `lexical`,
`lexical-context` and `prefix-lexical` arms (real MemoryService FTS5 search);
this script only groups the existing per-case rows by the case's pattern label.
No dependency, model, network or retrieval change.

Run: PYTHONPATH=src:evals:. python3 evals/recall/measure_1428.py [--out FILE]
"""
import argparse
import json
import re
from pathlib import Path

from agentos_eval import recall_arms as arms, recall_pairs as pairs, recall_report as report

FIXTURE = Path(__file__).resolve().parent / 'recall-pairs-1428.json'
ARMS = ('lexical', 'lexical-context', 'prefix-lexical')


def pattern(case):
    match = re.match(r'\[pattern:([a-z-]+)\]', case['note'])
    if not match:
        raise ValueError(f"Case {case['id']} has no pattern label")
    return match.group(1)


def per_pattern(data, rows):
    labels = {case['id']: pattern(case) for case in data['cases']}
    out = {}
    for name in sorted(set(labels.values())):
        subset = [row for row in rows if labels[row['id']] == name]
        passes = [row for row in subset if row['needed_hit'] == row['needed_total']
                  and not row['trap_hits'] and not row['noise_hits']]
        out[name] = dict(
            cases=len(subset),
            needed_hit=sum(row['needed_hit'] for row in subset),
            needed_total=sum(row['needed_total'] for row in subset),
            recalled_cases=sum(row['needed_hit'] == row['needed_total'] for row in subset),
            trap_cases=sum(row['trap_hits'] > 0 for row in subset),
            noise_rows=sum(row['noise_hits'] for row in subset),
            exact_passes=len(passes))
    return out


def measure(path=FIXTURE):
    data = pairs.load(path)
    result = dict(fixture=str(Path(path).name), cases=len(data['cases']), rows=len(data['rows']), arms={})
    for name in ARMS:
        run = report.run_arm(data, report.resolve_arm(name))['runs'][0]
        result['arms'][name] = dict(by_pattern=per_pattern(data, run['rows']),
                                    by_case={row['id']: dict(needed_hit=row['needed_hit'], needed_total=row['needed_total'],
                                                             trap_hits=row['trap_hits'], noise_hits=row['noise_hits'])
                                             for row in run['rows']})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    text = json.dumps(measure(), ensure_ascii=False, indent=2, sort_keys=True) + '\n'
    if args.out:
        args.out.write_text(text, encoding='utf-8')
    else:
        print(text)


if __name__ == '__main__':
    main()
