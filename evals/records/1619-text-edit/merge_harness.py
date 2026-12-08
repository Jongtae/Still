"""Replace a harness-error cell (judge_status skipped in a judged arm) with its 1-epoch re-run (#1501 method)."""
import json, sys
base, patch, out = (json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), sys.argv[3])
assert base['text_digest'] == patch['text_digest'], 'digest differs'
spare = {r['scenario']: r for r in patch['records'] if r.get('judge_status') == 'judged'}
replaced = []
for i, r in enumerate(base['records']):
    if r.get('judge_status') != 'judged' and r['scenario'] in spare:
        new = dict(spare.pop(r['scenario']))
        new['epoch'] = r['epoch']
        base['records'][i] = new
        replaced.append((r['scenario'], r['epoch']))
base.setdefault('cost', {})['worker_runs'] = base.get('cost', {}).get('worker_runs', 0) + 1
json.dump(base, open(out, 'w'))
print('replaced', replaced, 'left', [r['scenario'] for r in base['records'] if r.get('judge_status') != 'judged'])
