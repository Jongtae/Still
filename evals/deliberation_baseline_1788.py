#!/usr/bin/env python3
"""#1788: relate the plan's chosen depth to outcome, time and owner correction (counts only).

Read-only analysis of a COPY of the local store (never the live file):

    sqlite3 -readonly "file:$HOME/.local/share/agentos/private/quickstart.db?mode=ro" ".backup /tmp/copy.db"
    python3 evals/deliberation_baseline_1788.py /tmp/copy.db > counts.md

No model call, no network, no write to the store.  Output holds counts, rates, Wilson 95%
intervals and medians; no message text, memory text or reason text is read into the output.

Field meanings (verified in src/personal_agent/orchestrator.py and work_executor.py):
  tool_events tool='orchestrator'
    planned   one row per attempt: worker, model (AFTER the #947/#1008/#1380 floor), effort,
              account_change / owner_situation / technical_work (the plan's own flags),
              lifted_from (set only when the floor replaced the plan's model).
    evaluated one row per attempt: outcome (reached / not_reached / worker_failed / owner_needed /
              not_judged / unjudged), next (stop / redelegate), stop (reached / limit / budget /
              effect / owner / unjudged / replan_failed / no_revision / steer).
    fallback  the plan was unavailable/malformed: the default AI ran the raw request.
  tool_events tool='response_timing' stage: queue_wait (created->claimed), routed (claimed->routing
    done; recorded BEFORE the plan call, so it is not planning time; see work_executor _plan_again_early), plan_reply (claimed->direct reply), finished (claimed->terminal).
  jobs.owner_typed=1: a message the owner typed.  NULL: scheduled/line/automatic Works.
  jobs.related_job_id + relation_kind: a LATER job that corrects/retries/steers/references an earlier one.
"""
import datetime
import json
import math
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict

EFFORT_RANK = {'': 0, 'low': 1, 'medium': 2, 'high': 3, 'xhigh': 4, 'max': 5, 'ultra': 6}
#: Tool rows that are bookkeeping, not work steps.
BOOKKEEPING = {'orchestrator', 'response_timing', 'api_dispatch', 'preparation', 'preparation_lineage',
               'scheduled_work_budget', 'owner_model', 'after_work', 'conversation_continuity', 'settings_read',
               'update_check_state', 'schedule_preparation', 'method_gap', 'connection_setup', 'line_held'}
EFFORT_FIRST_SEEN = '2026-10-12'  # effort is recorded from here on; earlier planned rows carry none


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, c - h), min(1.0, c + h))


def rate(k, n):
    if n == 0:
        return 'n=0'
    lo, hi = wilson(k, n)
    return f'{k}/{n} = {100 * k / n:.0f}% [{100 * lo:.0f}–{100 * hi:.0f}]'


def med(values):
    values = [v for v in values if v is not None]
    return (f'{statistics.median(values) / 1000:.0f}s (n={len(values)})' if values else 'n=0')


def load(path):
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    jobs = {r['id']: dict(r) for r in db.execute(
        'SELECT id,channel,status,created,owner_typed,relation_kind,related_job_id,goal_outcome,effect_state FROM jobs')}
    works = defaultdict(lambda: {'planned': [], 'evaluated': [], 'fallback': [], 'timing': {}, 'steps': 0, 'model_calls': 0})
    for r in db.execute("SELECT job_id,tool,status,detail FROM tool_events ORDER BY id"):
        if r['job_id'] not in jobs:
            continue
        w = works[r['job_id']]
        try:
            d = json.loads(r['detail']) if r['detail'] else {}
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        if r['tool'] == 'orchestrator' and r['status'] in ('planned', 'evaluated', 'fallback'):
            w[r['status']].append(d)
        elif r['tool'] == 'response_timing':
            w['timing'][d.get('stage')] = d.get('ms')  # the last row of a stage wins
        elif r['tool'] == 'model':
            w['model_calls'] += 1
        elif r['tool'] not in BOOKKEEPING:
            w['steps'] += 1
    followups = defaultdict(Counter)
    for j in jobs.values():
        if j['related_job_id'] and j['relation_kind']:
            followups[j['related_job_id']][j['relation_kind']] += 1
    return jobs, works, followups


def build(jobs, works, followups):
    rows = []
    for jid, w in works.items():
        if not w['planned'] and not w['fallback']:
            continue
        j = jobs[jid]
        first = w['planned'][0] if w['planned'] else {}
        ev = w['evaluated']
        last = ev[-1] if ev else {}
        fu = followups.get(jid, Counter())
        rows.append({
            'id': jid,
            'day': datetime.datetime.fromtimestamp(j['created'], datetime.timezone.utc).strftime('%Y-%m-%d'),
            'typed': j['owner_typed'] == 1,
            'fallback': bool(w['fallback']) and not w['planned'],
            'direct': j['goal_outcome'] == 'answered_by_plan',
            'worker': first.get('worker'), 'model': first.get('model') or '(worker default)',
            'effort': first.get('effort') or '',
            'account': bool(first.get('account_change')), 'situation': bool(first.get('owner_situation')),
            'technical': bool(first.get('technical_work')), 'lifted': bool(first.get('lifted_from')),
            'attempts': len(w['planned']), 'redelegated': any(e.get('next') == 'redelegate' for e in ev),
            'last_outcome': last.get('outcome'), 'last_stop': last.get('stop'),
            'goal': j['goal_outcome'] or '', 'status': j['status'],
            'corrected': fu['correction'] > 0 or fu['retry'] > 0, 'steered': fu['steer'] > 0,
            'referenced': fu['reference'] > 0,
            'routed_ms': w['timing'].get('routed'), 'finished_ms': w['timing'].get('finished'),
            'queue_ms': w['timing'].get('queue_wait'), 'plan_reply_ms': w['timing'].get('plan_reply'),
            'steps': w['steps'], 'model_calls': w['model_calls'],
        })
    return rows


def table(title, rows, key, order=None, cols=None):
    cols = cols or [
        ('n', lambda g: str(len(g))),
        ('re-delegated', lambda g: rate(sum(r['redelegated'] for r in g), len(g))),
        ('reached / all', lambda g: rate(sum(r['last_outcome'] == 'reached' for r in g if r['attempts']), sum(1 for r in g if r['attempts']))),
        ('reached / judged', lambda g: rate(sum(r['last_outcome'] == 'reached' for r in g), sum(r['last_outcome'] in ('reached', 'not_reached') for r in g))),
        ('owner correction/retry after', lambda g: rate(sum(r['corrected'] for r in g), len(g))),
        ('median finished', lambda g: med([r['finished_ms'] for r in g])),
        ('median steps', lambda g: str(statistics.median([r['steps'] for r in g])) if g else '-')]
    groups = defaultdict(list)
    for r in rows:
        groups[key(r)].append(r)
    keys = order or sorted(groups, key=lambda k: -len(groups[k]))
    out = [f'### {title}', '', '| group | ' + ' | '.join(c[0] for c in cols) + ' |', '|---|' + '---|' * len(cols)]
    for k in keys:
        g = groups.get(k, [])
        if g:
            out.append(f'| {k} | ' + ' | '.join(c[1](g) for c in cols) + ' |')
    return '\n'.join(out) + '\n'


def main(path):
    jobs, works, followups = load(path)
    rows = build(jobs, works, followups)
    days = sorted(r['day'] for r in rows)
    print(f'# Raw counts (generated by evals/deliberation_baseline_1788.py)\n\nWindow: {days[0]} .. {days[-1]} (UTC job creation days); Works with a plan or fallback: {len(rows)}\n')
    new = [r for r in rows if r['day'] >= EFFORT_FIRST_SEEN]
    ok = [r for r in new if not r['fallback'] and r['attempts']]
    print(f'Works with effort recorded (>= {EFFORT_FIRST_SEEN}): {len(new)}; with a plan (not fallback-only): {len(ok)}\n')
    print(table('Scope: owner-typed vs not, by direct/delegated/fallback', new,
                lambda r: ('typed' if r['typed'] else 'scheduled/line/other') + ' / ' +
                ('fallback' if r['fallback'] else 'direct reply' if r['direct'] else 'delegated')))
    typed = [r for r in ok if r['typed'] and not r['direct']]
    auto = [r for r in ok if not r['typed'] and not r['direct']]
    for label, pop in (('OWNER-TYPED delegated', typed), ('NOT owner-typed delegated', auto)):
        print(f'## {label} (n={len(pop)})\n')
        print(table('By first-attempt effort', pop, lambda r: r['effort'] or '(default)',
                    order=['(default)', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra']))
        print(table('By worker', pop, lambda r: r['worker']))
        print(table('By worker / model (top)', pop, lambda r: f"{r['worker']} / {r['model']}"))
        print(table('By flags (plan-judged)', pop, lambda r: 'account' if r['account'] else 'situation' if r['situation'] else 'technical' if r['technical'] else 'none'))
        print(table('By attempts', pop, lambda r: min(r['attempts'], 4), order=[1, 2, 3, 4]))
        print(table('By final stop code', pop, lambda r: r['last_stop'] or '(none)'))
    # Planning cost
    print('## Routing stage (NOT the plan call) and direct replies\n')
    print(f"- routed median, delegated: {med([r['routed_ms'] for r in ok if not r['direct']])}; direct-reply plans: {med([r['routed_ms'] for r in ok if r['direct']])}; plan_reply stage median {med([r['plan_reply_ms'] for r in ok if r['direct']])}")
    print(f"- finished median: direct {med([r['finished_ms'] for r in ok if r['direct']])}; delegated {med([r['finished_ms'] for r in ok if not r['direct']])}\n")
    pairs = [(r['routed_ms'], r['finished_ms']) for r in ok if not r['direct'] and r['routed_ms'] and r['finished_ms']]
    if pairs:
        share = [a / b for a, b in pairs if b]
        print(f'- routed share of finished time (delegated, n={len(share)}): median {100 * statistics.median(share):.0f}%\n')
    # Floor natural experiment
    lifted = [r for r in ok if r['lifted']]
    print('## Floor lifts (plan chose the lowest-cost model, the floor replaced it)\n')
    print(f'- lifted Works: {len(lifted)} of {len(ok)}; re-delegated {rate(sum(r["redelegated"] for r in lifted), len(lifted))}; reached {rate(sum(r["last_outcome"]=="reached" for r in lifted), len(lifted))}\n')
    # Effort within a worker/model family: matched comparison
    print('## Matched: same worker+model, effort differs (delegated, owner-typed)\n')
    fam = defaultdict(list)
    for r in typed:
        fam[(r['worker'], r['model'])].append(r)
    print('| worker / model | effort | n | reached (last attempt) | re-delegated | corrected | median finished |')
    print('|---|---|---|---|---|---|---|')
    for k, g in sorted(fam.items(), key=lambda kv: -len(kv[1])):
        efforts = {r['effort'] for r in g if r['effort']}
        if len(efforts) < 2:
            continue
        for e in sorted(efforts, key=lambda x: EFFORT_RANK[x]):
            s = [r for r in g if r['effort'] == e]
            print(f"| {k[0]} / {k[1]} | {e} | {len(s)} | {rate(sum(r['last_outcome']=='reached' for r in s), len(s))} | "
                  f"{rate(sum(r['redelegated'] for r in s), len(s))} | {rate(sum(r['corrected'] for r in s), len(s))} | {med([r['finished_ms'] for r in s])} |")
    # What a first attempt's redelegation changed: attempt-2 effort vs attempt-1
    print('\n## Re-delegation direction (first -> second attempt effort rank, all delegated, effort era)\n')
    moves = Counter()
    ended = defaultdict(lambda: [0, 0])
    for jid, w in works.items():
        p = w['planned']
        if len(p) >= 2 and datetime.datetime.fromtimestamp(jobs[jid]['created'], datetime.timezone.utc).strftime('%Y-%m-%d') >= EFFORT_FIRST_SEEN:
            a, b = EFFORT_RANK.get(p[0].get('effort') or '', 0), EFFORT_RANK.get(p[1].get('effort') or '', 0)
            m = 'deeper' if b > a else 'same' if b == a else 'shallower'
            moves[m] += 1
            ended[m][0] += 1
            ended[m][1] += (w['evaluated'][-1].get('outcome') == 'reached') if w['evaluated'] else 0
    print(f'- {dict(moves)}; Works ending reached by move: ' + str({k: f"{v[1]}/{v[0]}" for k, v in ended.items()}) + '\n')
    # Corrections overall
    print('## Owner follow-ups on delegated Works (owner-typed)\n')
    print(f"- followed by a correction/retry: {rate(sum(r['corrected'] for r in typed), len(typed))}; steered: {rate(sum(r['steered'] for r in typed), len(typed))}; referenced: {rate(sum(r['referenced'] for r in typed), len(typed))}\n")
    print(table('Goal outcome recorded on the job (owner-typed delegated)', typed, lambda r: r['goal'] or '(none)'))
    # Over-deliberation: high+ effort that reached on attempt 1 with no correction -> time spent
    deep = [r for r in typed if EFFORT_RANK.get(r['effort'], 0) >= 3]
    shallow = [r for r in typed if 1 <= EFFORT_RANK.get(r['effort'], 0) <= 2]
    print('## Deep (high or above) vs shallow (low/medium), owner-typed delegated\n')
    for label, pop in (('deep', deep), ('shallow', shallow)):
        one = [r for r in pop if r['attempts'] == 1 and r['last_outcome'] == 'reached']
        print(f"- {label}: n={len(pop)}; reached on the first attempt {rate(len(one), len(pop))}; median finished all {med([r['finished_ms'] for r in pop])}; first-attempt-reached {med([r['finished_ms'] for r in one])}")
    # Effort x flag (the confound: deep choices go to consequential Works)
    for label, pop in (('owner-typed', typed), ('not owner-typed', auto)):
        print(table(f'Effort within flag, {label} delegated', pop,
                    lambda r: ('account' if r['account'] else 'situation' if r['situation'] else 'technical' if r['technical'] else 'none') + ' / ' + (r['effort'] or '(default)'),
                    order=[f + ' / ' + e for f in ('account', 'situation', 'none') for e in ('(default)', 'low', 'medium', 'high')]))
    # Under-deliberation: cheap first attempt, re-delegated
    print('## Under-deliberation candidates (first attempt low/medium effort, owner-typed delegated)\n')
    cheap = [r for r in typed if r['effort'] in ('low', 'medium')]
    redel = [r for r in cheap if r['redelegated']]
    print(f"- cheap first attempt: {len(cheap)}; re-delegated {rate(len(redel), len(cheap))}; of those, finally reached {rate(sum(r['last_outcome']=='reached' for r in redel), len(redel))}; owner correction after {rate(sum(r['corrected'] for r in redel), len(redel))}")
    deepr = [r for r in typed if EFFORT_RANK.get(r['effort'], 0) >= 3]
    redeep = [r for r in deepr if r['redelegated']]
    print(f"- owner correction after, re-delegated only: cheap {rate(sum(r['corrected'] for r in redel), len(redel))}; deep {rate(sum(r['corrected'] for r in redeep), len(redeep))}")
    print(f"- deep first attempt: {len(deepr)}; re-delegated {rate(sum(r['redelegated'] for r in deepr), len(deepr))}; owner correction after {rate(sum(r['corrected'] for r in deepr), len(deepr))}")
    # Over-deliberation: deep, reached first attempt, no re-delegation, no correction
    ok1 = [r for r in deepr if r['attempts'] == 1 and r['last_outcome'] == 'reached' and not r['corrected']]
    ok1s = [r for r in typed if r['effort'] in ('low', 'medium') and r['attempts'] == 1 and r['last_outcome'] == 'reached' and not r['corrected']]
    print(f"- first attempt reached with no later correction: deep {rate(len(ok1), len(deepr))} (median finished {med([r['finished_ms'] for r in ok1])}); cheap {rate(len(ok1s), len(cheap))} (median finished {med([r['finished_ms'] for r in ok1s])})\n")
    # Time share: attempts after the first
    multi = [r for r in ok if r['attempts'] > 1 and r['finished_ms']]
    single = [r for r in ok if r['attempts'] == 1 and r['finished_ms']]
    print(f"- Works with >1 attempt: {len(multi)} of {len(ok)}; median finished {med([r['finished_ms'] for r in multi])} vs single-attempt {med([r['finished_ms'] for r in single])}\n")
    # Time sensitivity: queue wait
    print(f"- queue_wait median (typed): {med([r['queue_ms'] for r in ok if r['typed']])}; (not typed): {med([r['queue_ms'] for r in ok if not r['typed']])}\n")
    # Fallback
    fb = [r for r in new if r['fallback']]
    print(f"- fallback-only Works (no plan; default AI ran the request): {len(fb)}; owner-typed {sum(r['typed'] for r in fb)}\n")
    print()


if __name__ == '__main__':
    main(sys.argv[1])
