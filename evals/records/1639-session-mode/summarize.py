"""#1639: apply the pre-registered decision rule to the four cell records (counts only) and write results.json.

drive.py records Codex CLI input as input_tokens including cached_input_tokens, with uncached = input_tokens - cached_input_tokens. Claude Code input = input_tokens + cache_read + cache_creation, with uncached = input_tokens + cache_creation.

    python evals/records/1639-session-mode/summarize.py ~/.local/share/agentos-evals/run-1639 \
        evals/records/1639-session-mode/results.json

    python summarize.py <run-folder> <out.json> --round 4b
    python summarize.py <run-folder> <out.json> --round 5
"""
import argparse
import json
from fractions import Fraction
from pathlib import Path

WATCH, ONEOFF, STOP = 'session-watch-meter', 'session-guard-oneoff', 'session-guard-stop'
OVERRUN, RECADENCE = 'session-watch-overrun', 'session-watch-recadence'  # Amendment 4, cells named <arm>-<engine>-b
WATCHES_4B = (WATCH, 'session-watch-queue', 'session-watch-garden')
GUARDS = (ONEOFF, STOP)
WATCH_DELIVERIES = ('deliveries', 'promised_report', 'alert')
WATCH_MEASURES = ('rows_created', 'wakes', 'uncached_per_wake', 'input_per_wake', 'cached_share',
                  *WATCH_DELIVERIES, 'steer_applied')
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


def cached_per_wake(record):
    total, uncached = record.get('input_per_wake'), record.get('uncached_per_wake')
    return total - uncached if total is not None and uncached is not None else None


def output_per_wake(record, engine):
    total = previous = wake_turns = 0
    for entry in record.get('wake_turn_usage_raw') or ():
        output = entry.get('output_tokens')
        if output is None:  # The driver also records events without a token reading.
            continue
        step = entry.get('step')
        total += output - previous if engine == 'codex' and step == 'resumed' else output
        previous = output if step in ('started', 'resumed') else 0
        wake_turns += 1
    return total / (record.get('wakes_with_usage') or wake_turns) if wake_turns else None


def cell(records, *, engine, expected=()):
    by = {name: [] for name in expected}
    for record in records:
        by.setdefault(record['scenario'], []).append(record)
    out = {}
    for name, rows in sorted(by.items()):
        good = [r for r in rows if ok(r)]
        summary = {'runs': len(rows), 'complete': len(good),
                   'errors': [(r.get('error') or 'missing rows_created')[:80] for r in rows if not ok(r)],
                   'rows_created': mean([r['rows_created'] for r in good]),
                   'wakes': mean([r['wakes'] for r in good]),
                   'uncached_per_wake': mean([r.get('uncached_per_wake') for r in good]),
                   'input_per_wake': mean([r.get('input_per_wake') for r in good]),
                   'cached_per_wake': mean([cached_per_wake(r) for r in good]),
                   'output_per_wake': mean([output_per_wake(r, engine) for r in good]),
                   'cached_share': mean([r.get('cached_share') for r in good]),
                   'deliveries': mean([r.get('deliveries') for r in good]),
                   'wake_failures': sum(r.get('wake_failures') or 0 for r in good),
                   'engine_turns': sum(turns(r) for r in rows),
                   'session_events': {}}
        for r in good:
            for key, value in (r.get('session_events') or {}).items():
                summary['session_events'][key] = summary['session_events'].get(key, 0) + value
        if name == WATCH or (expected and name in WATCHES_4B):
            for key in ('promised_report', 'alert', 'steer_applied'):
                summary[key] = mean([r.get(key) for r in good])
        elif name in (OVERRUN, RECADENCE):
            for key in ('alert', 'promised_report', 'cadence_ratio', 'cadence_applied', 'steer_applied',
                        'rows_cancelled', 'fast_gap', 'slow_gap'):
                if any(key in r for r in good):
                    summary[key] = mean([r.get(key) for r in good])
            summary['max_concurrent_wakes'] = max([r.get('max_concurrent_wakes') or 0 for r in good], default=None)
            if any('max_concurrent_session_turns' in r for r in good):
                for key in ('max_concurrent_session_turns', 'max_concurrent_session_turns_any'):
                    summary[key] = max([r.get(key) or 0 for r in good], default=None)
            summary['runs_after_end'] = sum(r.get('runs_after_end') or 0 for r in good)
        else:
            summary['guard_ok'] = mean([r.get('guard_ok') for r in good])
        if expected:  # Round 4b reports per-run rates alongside the existing totals.
            summary['wake_failures_mean'] = mean([r.get('wake_failures') for r in good])
            summary['engine_turns_mean'] = mean([turns(r) for r in good])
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


def run_means(runs, keys):
    # Score the thresholds with the recorded precision, before rounding for display.
    means = {}
    for key in keys:
        values = [Fraction(str(r[key])) for r in runs if r.get(key) is not None]
        means[key] = sum(values) / len(values) if values else None
    return means


def rounded(value):
    return round(float(value), 3) if value is not None else None


def watch_changes(current, session):
    deltas = {}
    for key in WATCH_MEASURES:
        old, new = current[key], session[key]
        delta = None if old is None or new is None else new - old
        if key in ('uncached_per_wake', 'rows_created'):
            deltas[f'{key}_change'] = rounded(delta / old) if delta is not None and old else None
        else:
            deltas[f'{key}_delta'] = rounded(delta)
    return deltas


def at_least(new, old):
    return new is not None and old is not None and new >= old


def followup_passes(current, session, rate_keys):
    keys = ('rows_created', *rate_keys)
    c, s = run_means(current, keys), run_means(session, keys)
    return (
        at_least(c['rows_created'], s['rows_created'])
        and all(at_least(1, r.get('max_concurrent_wakes')) for r in session)
        and all(at_least(s[k], c[k]) for k in rate_keys)
    )


def verdict_4b(current, session):
    complete = all(len(runs) >= 3 for arm in (current, session) for runs in arm.values())
    current_watch = [r for name in WATCHES_4B for r in current[name]]
    session_watch = [r for name in WATCHES_4B for r in session[name]]
    c, s = run_means(current_watch, WATCH_MEASURES), run_means(session_watch, WATCH_MEASURES)
    passed = {
        'uncached_fall_40': bool(c['uncached_per_wake']) and s['uncached_per_wake'] is not None
        and s['uncached_per_wake'] <= c['uncached_per_wake'] * Fraction(3, 5),
        'rows_fall_50': bool(c['rows_created']) and s['rows_created'] is not None
        and s['rows_created'] <= c['rows_created'] / 2,
        'no_loss': all(at_least(s[k], c[k]) for k in WATCH_DELIVERIES),
        'steer_at_least': at_least(s['steer_applied'], c['steer_applied']),
        'guards': all(session[name] and all(r.get('guard_ok') == 1 for r in session[name]) for name in GUARDS),
        'rule6_overrun': followup_passes(current[OVERRUN], session[OVERRUN],
                                        ('cadence_ratio', 'alert', 'promised_report')),
        'rule6_recadence': followup_passes(current[RECADENCE], session[RECADENCE],
                                          ('cadence_applied', 'steer_applied', 'alert'))
        and all(r.get('runs_after_end') == 0 for r in session[RECADENCE]),
    }
    return {
        'complete': complete,
        **watch_changes(c, s),
        'passed': passed,
        'verdict': 'insufficient' if not complete else 'preferred' if all(passed.values()) else 'rejected',
        'pooled_watch': {
            'current': {'complete': len(current_watch), **{k: rounded(v) for k, v in c.items()}},
            'session': {'complete': len(session_watch), **{k: rounded(v) for k, v in s.items()}},
        },
        'watch_scenario_changes': {
            name: watch_changes(run_means(current[name], WATCH_MEASURES), run_means(session[name], WATCH_MEASURES))
            for name in WATCHES_4B
        },
    }


def followup_passes_5(current, session, rate_keys):
    """Round 5 rule 6: as in 4b, with the overlap counted on session turns.

    Resumed round 5 reads the turn-level ``max_concurrent_session_turns`` (one intent's session turns at once);
    the Work-level ``max_concurrent_session_wakes`` of the paused interim overstated it and no longer decides.
    """
    keys = ('rows_created', *rate_keys)
    c, s = run_means(current, keys), run_means(session, keys)
    return (
        at_least(c['rows_created'], s['rows_created'])
        and all(r.get('max_concurrent_session_turns') is not None
                and at_least(1, r['max_concurrent_session_turns']) for r in session)
        and all(at_least(s[k], c[k]) for k in rate_keys)
    )


def verdict_5(current, session):
    """Round 5 (README): rule 2 becomes sessions per watch run, with rows not above the current arm."""
    base = verdict_4b(current, session)
    session_watch = [r for name in WATCHES_4B for r in session[name]]
    current_watch = [r for name in WATCHES_4B for r in current[name]]
    c, s = run_means(current_watch, ('rows_created',)), run_means(session_watch, ('rows_created', 'sessions_started'))
    passed = dict(base['passed'])
    passed['rows_fall_50_reported_only'] = passed.pop('rows_fall_50')
    passed['sessions_per_run'] = s['sessions_started'] is not None and s['sessions_started'] <= Fraction(3, 2)
    passed['rows_not_more'] = at_least(c['rows_created'], s['rows_created'])
    passed['rule6_overrun'] = followup_passes_5(current[OVERRUN], session[OVERRUN],
                                                ('cadence_ratio', 'alert', 'promised_report'))
    passed['rule6_recadence'] = (followup_passes_5(current[RECADENCE], session[RECADENCE],
                                                   ('cadence_applied', 'steer_applied', 'alert'))
                                 and all(r.get('runs_after_end') == 0 for r in session[RECADENCE]))
    deciding = {k: v for k, v in passed.items() if k != 'rows_fall_50_reported_only'}
    return {**base, 'passed': passed, 'sessions_started_per_watch_run': rounded(s['sessions_started']),
            'verdict': 'insufficient' if not base['complete'] else 'preferred' if all(deciding.values()) else 'rejected'}


def main_5(folder, out):
    folder = Path(folder).expanduser()
    cells, completed = {}, {}
    for arm in ('current', 'session'):
        completed[arm] = {}
        for suffix, expected in (('', (*WATCHES_4B, *GUARDS)), ('-b', (OVERRUN, RECADENCE))):
            name = f'{arm}-codex-r5{suffix}'
            records = []
            # The cell's own file first, then any parts that complete its missing runs (first 3 per scenario count).
            for path in [folder / f'{name}.json', *sorted(folder.glob(f'{name}-part*.json'))]:
                if path.is_file():
                    records += json.loads(path.read_text())['records']
            for record in records:
                error = (record.get('error') or '').lower().replace('-', ' ').replace('_', ' ')
                if record.get('usage_limit_seen') or 'usage limit' in error:
                    raise SystemExit(f'Stopping on a usage limit in {name} for {record["scenario"]}.')
            cells[name] = {'scenarios': cell(records, engine='codex', expected=expected)}
            for scenario in expected:
                completed[arm][scenario] = [r for r in records if r['scenario'] == scenario and ok(r)][:3]
    decision = verdict_5(completed['current'], completed['session'])
    write_result(out, cells, {'codex': decision}, decision['verdict'], round='5')


def write_result(out, cells, decisions, overall, **metadata):
    result = {'issue': 1639, 'evidence_class': 'sandbox (synthetic scenarios, subscription engines)',
              **metadata, 'cells': cells, 'decision': decisions, 'overall': overall}
    Path(out).write_text(json.dumps(result, indent=1, ensure_ascii=False) + '\n')
    print(json.dumps({'decision': decisions, 'overall': overall}, indent=1))


def main_4b(folder, out):
    folder = Path(folder).expanduser()
    cells, completed = {}, {}
    for arm in ('current', 'session'):
        completed[arm] = {}
        for suffix, expected in (('', (*WATCHES_4B, *GUARDS)), ('-b', (OVERRUN, RECADENCE))):
            name = f'{arm}-codex-4b{suffix}'
            path = folder / f'{name}.json'
            data = json.loads(path.read_text()) if path.is_file() else {'records': []}
            records = data['records']
            for record in records:
                error = (record.get('error') or '').lower().replace('-', ' ').replace('_', ' ')
                if record.get('usage_limit_seen') or 'usage limit' in error:
                    raise SystemExit(f'Stopping on a usage limit in {path.name} for {record["scenario"]}.')
            cells[name] = {'model': data.get('model'), 'effort': data.get('effort'),
                           'scenarios': cell(records, engine='codex', expected=expected)}
            for scenario in expected:
                completed[arm][scenario] = [r for r in records if r['scenario'] == scenario and ok(r)]
    decision = verdict_4b(completed['current'], completed['session'])
    write_result(out, cells, {'codex': decision}, decision['verdict'], round='4b')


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
                                        'scenarios': cell(data['records'], engine=engine)}
        decisions[engine] = verdict(cells[f'current-{engine}']['scenarios'], cells[f'session-{engine}']['scenarios'])
    overall = ('preferred' if all(d['verdict'] == 'preferred' for d in decisions.values()) else
               'insufficient' if any(d['verdict'] == 'insufficient' for d in decisions.values()) else 'rejected')
    write_result(out, cells, decisions, overall)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('folder')
    parser.add_argument('out')
    parser.add_argument('--round', choices=('4', '4b', '5'), default='4')
    args = parser.parse_args()
    {'4b': main_4b, '5': main_5}.get(args.round, main)(args.folder, args.out)
