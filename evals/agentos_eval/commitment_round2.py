"""#1619 round 2 candidates, replayed with ``commitment_replay`` (pre-registered in
``evals/records/1619-round2/README.md``).

- R2A effect-safe back-off: round 1's C1, except that a row that can place an effect (payment standing,
  or an effect already placed by the row) is never backed off.
- R2B cadence floor for AI-chosen cadences: a row that can place no effect, whose cadence the owner's
  creating message did not state, runs at most once per ``floor_seconds``.
- R2C engagement-bound pause: round 1's C2 with engagement read only from owner acts bound to that
  result: a follow-up Work the owner's message was linked to that run, a Telegram reply to its message,
  a reaction on it or a button on it.
- R2D replacement as version, broadened: any owner-instructed replacement (a ``preparation_lineage``
  event, whatever the schedule, or a recurring row created from an owner-typed Work within 30 minutes
  after the cancellation in the same line or, without a line, the same channel) is a version.

Counts only; owner text is read only to find a stated cadence (``commitment_drivers.stated_cadences``).
"""
import argparse
import collections
import datetime as dt
import json
import sqlite3

from personal_agent import preparations as prep

from agentos_eval import commitment_drivers as cd
from agentos_eval import commitment_metrics as cm
from agentos_eval import commitment_replay as cr

#: #1617: the payment standing these recorded rounds were measured with (before typed requests and
#: steers lost it), kept so a replay reproduces its recorded verdict.
RECORDED_PAYMENT_STANDING = prep.OWNER_STOOD

REPLACE_WINDOW = 30 * 60
#: Registered for the round-2 held-out, in combination order. R2C was replayed on dev and not registered.
REGISTERED = ('R2D', 'R2A', 'R2B')
GRID = {
    'R2A': [{'k': k, 'ceiling': c} for k in (1, 2, 3, 4, 6) for c in (2, 4, 8, 16)],
    'R2B': [{'floor_seconds': f, 'unanswered': u} for f in (900, 1800, 3600) for u in (2, 3, 5, 8)],
    'R2C': [{'n': n, 'window_hours': w} for n in (3, 5, 8, 12) for w in (1, 6, 24)],
    'R2D': [{}],
}


def bound_acts(loaded):
    """``{run job: [times of owner acts bound to that run's result]}``."""
    db, runs = loaded['db'], loaded['runs']
    db.row_factory = sqlite3.Row
    run_ids = {r['job_id']: r for r in runs}
    tables = {t[0] for t in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    acts = collections.defaultdict(list)
    for j in db.execute('SELECT * FROM jobs WHERE COALESCE(owner_typed,0)=1'):
        j = dict(j)
        if j.get('related_job_id') in run_ids:
            acts[j['related_job_id']].append(j['created'])
    if 'telegram_turns' in tables:
        turns = [dict(t) for t in db.execute('SELECT * FROM telegram_turns')]
        by_reply = {t['reply_message_id']: t['job_id'] for t in turns if t.get('reply_message_id')}
        for t in turns:
            target = by_reply.get(t.get('reply_to_message_id'))
            if target in run_ids:
                acts[target].append(t['created'])
    for e in db.execute("SELECT job_id, created FROM tool_events WHERE tool='owner_reaction'"):
        if e['job_id'] in run_ids:
            acts[e['job_id']].append(e['created'])
    if 'telegram_notifications' in tables:
        for n in db.execute('SELECT job_id, state FROM telegram_notifications'):
            if n['job_id'] in run_ids and n['state'] not in cr.NOT_OWNER_STATES:
                acts[n['job_id']].append(run_ids[n['job_id']]['created'])  # a button act has no stored time
    return acts


def ai_chosen_cadence(loaded):
    """Rows whose cadence the creating owner message did not state (or that no owner Work created)."""
    db = loaded['db']
    db.row_factory = sqlite3.Row
    owner_jobs = {j['id']: j['message'] for j in db.execute('SELECT id, message FROM jobs WHERE COALESCE(owner_typed,0)=1')}
    chosen = set()
    for rid, row in loaded['rows'].items():
        cadence = row.get('every_seconds')
        if cadence and cadence not in cd.stated_cadences(owner_jobs.get(row.get('created_from'))):
            chosen.add(rid)
    return chosen


def context(loaded):
    ctx = cr.context(loaded)
    ctx['bound'] = bound_acts(loaded)
    ctx['ai_cadence'] = ai_chosen_cadence(loaded)
    return ctx


def _effect_capable(r, row, effected):
    return row.get('accepted_by') in RECORDED_PAYMENT_STANDING or r['row_id'] in effected


def r2a_effect_safe_backoff(runs, loaded, ctx, *, k, ceiling):
    rows, effected, eligible = loaded['rows'], set(), []
    for r in runs:
        if not _effect_capable(r, rows.get(r['row_id']) or {}, effected):
            eligible.append(r)
        if r['effect']:
            effected.add(r['row_id'])
    return cr.c1_quiet_backoff(eligible, loaded, ctx, k=k, ceiling=ceiling)


def r2b_cadence_floor(runs, loaded, ctx, *, floor_seconds, unanswered=3, window_hours=1):
    """An AI-chosen cadence slows to ``floor_seconds`` while the owner has not acted on the row's last
    ``unanswered`` delivered results; an owner act on a result restores the row's own cadence."""
    rows, effected, last, skipped = loaded['rows'], set(), {}, set()
    streak, window = collections.Counter(), window_hours * 3600
    for r in runs:
        row = rows.get(r['row_id']) or {}
        if (r['row_id'] in ctx['ai_cadence'] and not _effect_capable(r, row, effected)
                and streak[r['row_id']] >= unanswered and r['job_id'] not in ctx['promised']
                and r['row_id'] in last and r['created'] - last[r['row_id']] < floor_seconds):
            skipped.add(r['job_id'])
        else:
            last[r['row_id']] = r['created']
            if r['delivered']:
                acted = any(r['created'] <= t <= r['created'] + window for t in ctx['bound'].get(r['job_id'], ()))
                streak[r['row_id']] = 0 if acted else streak[r['row_id']] + 1
        if r['effect']:
            effected.add(r['row_id'])
    return skipped


def r2c_bound_engagement_pause(runs, loaded, ctx, *, n, window_hours):
    window, skipped, unanswered, paused = window_hours * 3600, set(), collections.Counter(), set()
    for r in runs:
        if r['accepted_by'] not in prep.SELF_SET:
            continue
        if r['row_id'] in paused:
            if r['job_id'] not in ctx['promised']:
                skipped.add(r['job_id'])
            continue
        if not r['delivered']:
            continue
        if any(r['created'] <= t <= r['created'] + window for t in ctx['bound'].get(r['job_id'], ())):
            unanswered[r['row_id']] = 0
        else:
            unanswered[r['row_id']] += 1
            if unanswered[r['row_id']] >= n:
                paused.add(r['row_id'])
    return skipped


def r2d_broad_versions(loaded, ctx, *, window=REPLACE_WINDOW, line_or_channel=False):
    """``line_or_channel`` (round 3): the rows match when they share a line or share a channel, instead of
    R2D's same line when either has one, else the same channel."""
    rows, db = loaded['rows'], loaded['db']
    db.row_factory = sqlite3.Row
    owner_typed = {j['id'] for j in db.execute('SELECT id FROM jobs WHERE COALESCE(owner_typed,0)=1')}

    def owner_made(row):
        return row.get('created_from') in owner_typed or row.get('accepted_by') in prep.OWNER_ACCEPTED

    links = {}
    for old, new in ctx['replaced_by'].items():
        if old in rows and new in rows and cr._recurring(rows[old]) and owner_made(rows[new]):
            links[old] = new
    made = sorted((r['created_at'], r['id']) for r in rows.values() if cr._recurring(r) and r.get('created_from') in owner_typed)
    taken = set(links.values())
    for old, row in rows.items():
        if old in links or row.get('state') != prep.STATE_CANCELLED or not cr._recurring(row):
            continue
        t = row.get('updated_at') or row['created_at']
        for created, new in made:
            other = rows[new]
            if new == old or new in taken or not t - 120 <= created <= t + window:
                continue
            same_line = bool(row.get('line_id')) and row.get('line_id') == other.get('line_id')
            if line_or_channel:
                if not (same_line or row.get('channel') == other.get('channel')):
                    continue
            elif (row.get('line_id') or other.get('line_id')) and not same_line:
                continue
            elif not row.get('line_id') and row.get('channel') != other.get('channel'):
                continue
            links[old] = new
            taken.add(new)
            break
    return links


cr.POLICIES.update({'R2A': r2a_effect_safe_backoff, 'R2B': r2b_cadence_floor, 'R2C': r2c_bound_engagement_pause})
cr.VERSIONERS.update({'R2D': r2d_broad_versions})


def period(path, start, end, *, count_notified):
    loaded = cm.load(path, start=start, end=end, count_notified=count_notified)
    return loaded, context(loaded), (end - start) / 86400


def tune(loaded, ctx, name, *, days):
    """Round 1's tuning order: guards and owner decisions hold on dev, then most metrics improved ≥ 20 %,
    then the largest summed improvement, then the fewest skipped runs."""
    base = cm.summarize(loaded, days=days)
    best, grid = None, []
    for params in GRID[name]:
        metrics, guard = cr.replay(loaded, ctx, [(name, params)], days=days)
        v = cr.verdict(base, metrics, guard, minimum_affected=0)
        holds = all(v['guard_checks'].values()) and v['owner_decisions_kept'] and not v['worse_gt_5pct']
        score = (holds, len(v['improved_ge_20pct']), -sum(v['relative_change'].values()), -guard.get('skipped_runs', 0))
        grid.append({'params': params, 'skipped_runs': guard.get('skipped_runs', 0), 'holds': holds,
                     'relative_change': v['relative_change']})
        if best is None or score > best[0]:
            best = (score, params, metrics, guard, v)
    return {'params': best[1], 'dev_metrics': cr._short(best[2]), 'dev_guard': best[3], 'dev_check': best[4],
            'dev_grid': grid}


def run_dev(path, start, end):
    out = {}
    for label, notified in (('corrected_delivery', True), ('round1_delivery', False)):
        loaded, ctx, days = period(path, start, end, count_notified=notified)
        out[f'dev_baseline_{label}'] = cr._short(cm.summarize(loaded, days=days))
        if not notified:
            continue
        out['candidates'] = {name: tune(loaded, ctx, name, days=days) for name in GRID}
        base = cm.summarize(loaded, days=days)
        for label, names in (('registered', REGISTERED), ('with_R2C', ('R2D', 'R2C', 'R2A', 'R2B'))):
            metrics, guard = cr.replay(loaded, ctx, [(n, out['candidates'][n]['params']) for n in names], days=days)
            out[f'dev_combination_{label}'] = {'order': list(names), 'metrics': cr._short(metrics), 'guard': guard,
                                               'check': cr.verdict(base, metrics, guard)}
    return out


def run_heldout(path, start, end, frozen):
    """The registered verdict on a held-out window, with ``frozen`` parameters (``dev.json``'s choices)."""
    params = {name: frozen['candidates'][name]['params'] for name in REGISTERED}
    out = {'frozen_params': params}
    for label, notified in (('corrected_delivery', True), ('round1_delivery', False)):
        loaded, ctx, days = period(path, start, end, count_notified=notified)
        base = cm.summarize(loaded, days=days)
        result = {'baseline': cr._short(base), 'candidates': {}}
        for name in REGISTERED:
            metrics, guard = cr.replay(loaded, ctx, [(name, params[name])], days=days)
            result['candidates'][name] = {'metrics': cr._short(metrics), 'guard': guard,
                                          'check': cr.verdict(base, metrics, guard)}
        adopted = [n for n in REGISTERED if result['candidates'][n]['check']['verdict'] == 'adopted']
        for label2, names in (('registered', REGISTERED), ('adopted', adopted)):
            if not names:
                result[f'combination_{label2}'] = {'order': []}
                continue
            metrics, guard = cr.replay(loaded, ctx, [(n, params[n]) for n in names], days=days)
            result[f'combination_{label2}'] = {'order': list(names), 'metrics': cr._short(metrics), 'guard': guard,
                                               'check': cr.verdict(base, metrics, guard)}
        out[label] = result
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--out')
    parser.add_argument('--frozen', help="dev.json of the registered round; judge this window as held-out")
    args = parser.parse_args(argv)
    start, end = (dt.datetime.fromisoformat(v).timestamp() for v in (args.start, args.end))
    if args.frozen:
        with open(args.frozen, encoding='utf-8') as fh:
            result = run_heldout(args.store_copy, start, end, json.load(fh))
    else:
        result = run_dev(args.store_copy, start, end)
    text = json.dumps(result, indent=2, ensure_ascii=False, default=str)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as fh:
            fh.write(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
