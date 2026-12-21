"""Replace an arm's ungraded cells with fresh 1-epoch runs of the same scenario (method from #1501, used by #1578).

The comparator nulls a run whose judge failed, so such a cell is re-run once under identical arm settings and
relabelled to the epoch it replaces. The first run stays on disk; the merged record is a new file.
"""
import json
import sys

from .report import BEHAVIOR, INFRASTRUCTURE, SIMULATOR, outcome

_NOT_A_FAILURE = ('judged', 'skipped')  # `skipped` is a checks-only arm: nothing was meant to be judged.


def is_ungraded(record):
    """A failed grader call, or a run the harness or its environment lost (#2091), also when it says `skipped`."""
    # A failed check stands without its grade: running the case again would erase a real failure.
    category = outcome(record)
    return category != BEHAVIOR and record.get('judge_status') not in _NOT_A_FAILURE or category in (INFRASTRUCTURE, SIMULATOR)


def ungraded_scenarios(arm):
    """Scenario ids with an ungraded cell, in first-seen order."""
    return list(dict.fromkeys(r['scenario'] for r in arm['records'] if is_ungraded(r)))


def merge_cells(base, patch):
    """Return ``(merged, replaced, left)``; ``base`` is not modified.

    ``patch`` is an arm record (same text digest and settings) run with one epoch on the affected scenarios.
    """
    if base['text_digest'] != patch['text_digest'] or base['settings'] != patch['settings']:
        raise ValueError('patch is not from the same text digest and settings')
    if base.get('registration') != patch.get('registration'):
        raise ValueError('patch was not run under the registration of the arm it completes')
    if base.get('pins'):
        ran, cases = patch.get('pins') or {}, base['pins'].get('scenarios') or {}
        differ = [name for name, value in base['pins'].items() if name != 'scenarios' and ran.get(name) != value]
        differ += [f'scenario {ident}' for ident, digest in (ran.get('scenarios') or {}).items()
                   if cases.get(ident) != digest]
        if differ:
            raise ValueError('patch ran other versions than the arm it completes: ' + ', '.join(differ))
    merged = json.loads(json.dumps(base))
    spare = {}
    for record in patch['records']:
        if not is_ungraded(record):
            spare.setdefault(record['scenario'], []).append(record)
    replaced = []
    for index, record in enumerate(merged['records']):
        if not is_ungraded(record) or not spare.get(record['scenario']):
            continue
        merged['records'][index] = dict(spare[record['scenario']].pop(0), epoch=record['epoch'])
        replaced.append(f"{record['scenario']}#{record['epoch']}")
    if base.get('registration') and any(spare.values()):
        raise ValueError('patch holds graded runs that replace no lost cell; compare it as an arm of its own')
    if isinstance(merged.get('cost'), dict) and isinstance(patch.get('cost'), dict):
        for key in ('worker_runs', 'judge_calls'):
            merged['cost'][key] = merged['cost'].get(key, 0) + patch['cost'].get(key, 0)
    merged['merged_cells'] = replaced
    merged['merged_runs'] = [*base.get('merged_runs', []), *patch.get('merged_runs', []), patch.get('run_id')]
    return merged, replaced, sum(is_ungraded(r) for r in merged['records'])


def main(base_path, patch_path, out_path):
    with open(base_path) as base_file, open(patch_path) as patch_file:
        base, patch = json.load(base_file), json.load(patch_file)
    try:
        merged, replaced, left = merge_cells(base, patch)
    except ValueError as exc:
        raise SystemExit(str(exc))
    with open(out_path, 'w') as out:
        json.dump(merged, out, indent=1)
    print(f'replaced {len(replaced)}: {replaced}; still ungraded: {left}')


if __name__ == '__main__':
    main(*sys.argv[1:4])
