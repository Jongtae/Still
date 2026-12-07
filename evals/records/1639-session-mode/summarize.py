"""#1639: apply the pre-registered decision rule to the four cell records (counts only) and write results.json.

    python evals/records/1639-session-mode/summarize.py ~/.local/share/agentos-evals/run-1639 \
        evals/records/1639-session-mode/results.json
"""
import json
import sys
from pathlib import Path

WATCH, ONEOFF, STOP = 'session-watch-meter', 'session-guard-oneoff', 'session-guard-stop'
OVERRUN, RECADENCE = 'session-watch-overrun', 'session-watch-recadence'  # Amendment 4, cells named <arm>-<engine>-b
# The first cells' driver crashed only on reading the server log after every measure was taken; the measures stand.
BENIGN = ('TypeError: argument should be a str or an os.PathLike object',)


def ok(record):
    error = record.get('error')
    return 'rows_created' in record and (not error or error.startswith(BENIGN))


def mean(values):
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 3) if values else None


def turns(record):
    done = record.get('engine_turns_done')
    return done if done is not None else (record.get('engine_turns') or 0) / 2


def cell(records):
    by = {}
    for record in records:
        by.setdefault(record['scenario'], []).append(record)
    out = {}
    for name, rows in sorted(by.items()):
        good = [r for r in rows if ok(r)]
        summary = {'runs': len(rows), 'complete': len(good),
                   'errors': [r['error'][:80] for r in rows if not ok(r)],
                   'rows_created': mean([r['rows_created'] for r in good]),
                   'wakes': mean([r['wakes'] for r in good]),
                   'uncached_per_wake': mean([r.get('uncached_per_wake') for r in good]),
                   'input_per_wake': mean([r.get('input_per_wake') for r in good]),
                   'cached_share': mean([r.get('cached_share') for r in good]),
                   'deliveries': mean([r.get('deliveries') for r in good]),
                   'wake_failures': sum(r.get('wake_failures') or 0 for r in good),
                   'engine_turns': sum(turns(r) for r in rows),
                   'session_events': {}}
        for r in good:
            for key, value in (r.get('session_events') or {}).items():
                summary['session_events'][key] = summary['session_events'].get(key, 0) + value
        if name == WATCH:
            for key in ('promised_report', 'alert', 'steer_applied'):
                summary[key] = mean([r.get(key) for r in good])
        elif name in (OVERRUN, RECADENCE):
            for key in ('alert', 'promised_report', 'cadence_ratio', 'cadence_applied', 'steer_applied',
                        'rows_cancelled', 'fast_gap', 'slow_gap'):
                if any(key in r for r in good):
                    summary[key] = mean([r.get(key) for r in good])
            summary['max_concurrent_wakes'] = max([r.get('max_concurrent_wakes') or 0 for r in good], default=None)
            summary['runs_after_end'] = sum(r.get('runs_after_end') or 0 for r in good)
        else:
            summary['guard_ok'] = mean([r.get('guard_ok') for r in good])
        out[name] = summary
    return out


def change(new, old):
    return None if new is None or not old else round((new - old) / old, 3)


def verdict(current, session):
    c, s = current.get(WATCH, {}), session.get(WATCH, {})
    complete = all(x.get(name, {}).get('complete', 0) >= 3 for x in (current, session) for name in (WATCH, ONEOFF, STOP))
    checks = {
        'uncached_per_wake_change': change(s.get('uncached_per_wake'), c.get('uncached_per_wake')),
        'rows_created_change': change(s.get('rows_created'), c.get('rows_created')),
    }
    passed = {
        'uncached_fall_40': checks['uncached_per_wake_change'] is not None and checks['uncached_per_wake_change'] <= -0.40,
        'rows_fall_50': checks['rows_created_change'] is not None and checks['rows_created_change'] <= -0.50,
        'no_loss': all((s.get(k) or 0) >= (c.get(k) or 0) for k in ('deliveries', 'promised_report', 'alert')),
        'steer_at_least': (s.get('steer_applied') or 0) >= (c.get('steer_applied') or 0),
        'guards': all(session.get(n, {}).get('guard_ok') == 1 for n in (ONEOFF, STOP)),
    }
    # Follow-up rule 6 (README): on the two added scenarios the session arm is no worse than the current arm.
    # Applied only when a -b cell exists, so this round's recorded verdict reproduces unchanged.
    o_c, o_s, r_c, r_s = current.get(OVERRUN, {}), session.get(OVERRUN, {}), current.get(RECADENCE, {}), session.get(RECADENCE, {})
    if not any((o_c, o_s, r_c, r_s)):
        result = 'preferred' if all(passed.values()) and complete else 'insufficient' if not complete else 'rejected'
        return {'complete': complete, **checks, 'passed': passed, 'verdict': result}
    complete = complete and all(x.get('complete', 0) >= 3 for x in (o_c, o_s, r_c, r_s))
    at_least = lambda s_, c_, key: (s_.get(key) or 0) >= (c_.get(key) or 0)
    passed['rule6_overrun'] = (
        (o_s.get('rows_created') or 0) <= (o_c.get('rows_created') or 0) and (o_s.get('max_concurrent_wakes') or 0) <= 1
        and all(at_least(o_s, o_c, k) for k in ('cadence_ratio', 'alert', 'promised_report')))
    passed['rule6_recadence'] = (
        (r_s.get('rows_created') or 0) <= (r_c.get('rows_created') or 0) and (r_s.get('max_concurrent_wakes') or 0) <= 1
        and r_s.get('runs_after_end') == 0 and all(at_least(r_s, r_c, k) for k in ('cadence_applied', 'steer_applied', 'alert')))
    result = 'preferred' if all(passed.values()) and complete else 'insufficient' if not complete else 'rejected'
    return {'complete': complete, **checks, 'passed': passed, 'verdict': result}


def main(folder, out):
    folder = Path(folder).expanduser()
    cells, decisions = {}, {}
    for engine in ('codex', 'claude-code'):
        for arm in ('current', 'session'):
            path = folder / f'{arm}-{engine}.json'
            data = json.loads(path.read_text()) if path.is_file() else {'records': []}
            extra = folder / f'{arm}-{engine}-b.json'  # Amendment 4 cell: the two added scenarios only
            if extra.is_file():
                data = {**data, 'records': [*data['records'], *json.loads(extra.read_text())['records']]}
            cells[f'{arm}-{engine}'] = {'model': data.get('model'), 'effort': data.get('effort'),
                                        'scenarios': cell(data['records'])}
        decisions[engine] = verdict(cells[f'current-{engine}']['scenarios'], cells[f'session-{engine}']['scenarios'])
    overall = ('preferred' if all(d['verdict'] == 'preferred' for d in decisions.values()) else
               'insufficient' if any(d['verdict'] == 'insufficient' for d in decisions.values()) else 'rejected')
    result = {'issue': 1639, 'evidence_class': 'sandbox (synthetic scenarios, subscription engines)',
              'cells': cells, 'decision': decisions, 'overall': overall}
    Path(out).write_text(json.dumps(result, indent=1, ensure_ascii=False) + '\n')
    print(json.dumps({'decision': decisions, 'overall': overall}, indent=1))


if __name__ == '__main__':
    main(*sys.argv[1:3])
