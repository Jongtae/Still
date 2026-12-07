"""#1586 round 3: reduce a screening arm to rows, run decisions and counts (no message text).

    summarize_r3.py <arm.json>
"""
import json
import sys


def runs(obs):
    out, cur = [], {}
    for e in obs.get('events', []):
        f = e.get('facts', {})
        if e['tool'] == 'scheduled_work_budget' and e['status'] == 'admitted':
            cur = {'preparation_id': f.get('preparation_id'), 'start': e['created']}
            out.append(cur)
        elif e['tool'] == 'preparation' and 'decision' in f and cur:
            cur.update(decision=f['decision'], reason=f.get('reason'), queued=f.get('notification_queued'),
                       settled=e['created'])
    return out


def main(path):
    d = json.load(open(path, encoding='utf-8'))
    rows = []
    for r in sorted(d['records'], key=lambda r: (r['split'], r['scenario'])):
        obs = (r.get('due_observations') or [{}])[0]
        rr = runs(obs)
        end = obs.get('end_epoch')
        rows.append({
            'scenario': r['scenario'], 'split': r['split'], 'checks': r['checks'],
            'barrier': {k: obs.get(k) for k in ('status', 'stage', 'completed', 'timed_out', 'elapsed', 'run',
                                               'observed_runs')},
            'earlier_runs': [{k: v for k, v in e.items() if k != 'work_id'} for e in obs.get('earlier_runs') or []],
            'rows_created': [{k: (str(p.get(k))[:5] if k == 'recurrence' and p.get(k) else p.get(k))
                              for k in ('kind', 'delivery_mode', 'recurrence', 'run_count', 'last_outcome')}
                             for p in obs.get('preparations') or []],
            'observed_run_result': obs.get('result_status'), 'barrier_reason': obs.get('reason'),
            'runs': [{'row': x.get('preparation_id'), 'decision': x.get('decision'), 'reason': x.get('reason'),
                      'queued': x.get('queued'),
                      'settled_before_end_s': round(end - x['settled'], 1) if end and 'settled' in x else None}
                     for x in rr],
            'messages_after_first_run_start': len([m for m in obs.get('messages', []) if rr and m['at'] > rr[0]['start']]),
            'statuses': r.get('statuses'),
        })
    print(json.dumps({'schema': '1586-screening/1', 'round': 3, 'run_id': d['run_id'], 'git_head': d['git_head'], 'text_digest': d['text_digest'],
                      'cost': d['cost'], 'samples': rows}, indent=1, ensure_ascii=False))


if __name__ == '__main__':
    main(sys.argv[1])
