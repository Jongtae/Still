"""Replace an arm's ungraded cells (judge_error / budget_refused) with fresh 1-epoch runs of the same scenario.

Pre-registered in README.md (#1450): the comparator nulls a run whose judge failed, so such a cell is re-run once
under identical arm settings and relabelled to the epoch it replaces. Usage:
    python3 merge_cells.py BASE.json PATCH.json OUT.json
PATCH.json is an arm record (same text digest and settings) run with `--epochs N` (N = the most ungraded cells in one scenario) on the affected scenarios.
"""
import json
import sys


def main(base_path, patch_path, out_path):
    base, patch = json.load(open(base_path)), json.load(open(patch_path))
    if base['text_digest'] != patch['text_digest'] or base['settings'] != patch['settings']:
        raise SystemExit('patch is not from the same text digest and settings')
    spare = {}
    for record in patch['records']:
        if record.get('judge_status') == 'judged':
            spare.setdefault(record['scenario'], []).append(record)
    replaced = []
    for index, record in enumerate(base['records']):
        if record.get('judge_status') == 'judged':
            continue
        if not spare.get(record['scenario']):
            continue
        fresh = dict(spare[record['scenario']].pop(0), epoch=record['epoch'])
        base['records'][index] = fresh
        replaced.append(f"{record['scenario']}#{record['epoch']}")
    for key in ('worker_runs', 'judge_calls'):
        if isinstance(base.get('cost'), dict) and isinstance(patch.get('cost'), dict):
            base['cost'][key] = base['cost'].get(key, 0) + patch['cost'].get(key, 0)
    base['merged_cells'] = replaced
    json.dump(base, open(out_path, 'w'), indent=1)
    left = sum(r.get('judge_status') != 'judged' for r in base['records'])
    print(f'replaced {len(replaced)}: {replaced}; still ungraded: {left}')


if __name__ == '__main__':
    main(*sys.argv[1:4])
