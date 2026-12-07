"""What drives the #1619 standing-work metrics, over a store copy (round 2 decomposition).

Counts only: owner message text is read to find a stated cadence (a number and a time unit) and
never leaves this module. Uses ``commitment_metrics.load`` for runs, provenance and groups.

- ``groups``: the commitments with the most unattended runs, with who set their rows, their origin and
  cadence, whether the owner stated that cadence, concurrent sibling runs, effect capability, quiet
  share and calls.
- ``ended``: recurring rows created in the period that ended, by why they ended and how long they lived.
- ``engagement``: rows the owner's AI set up inside an owner Work, and how often the owner acted on
  one of their results' own messages (a follow-up the Work linked to that run, a Telegram reply to it,
  a reaction on it or a button bound to it).
"""
import argparse
import collections
import datetime as dt
import json
import re
import sqlite3
import statistics

from personal_agent import preparations as prep

from agentos_eval import commitment_metrics as cm
from agentos_eval import commitment_replay as cr

#: #1617: the payment standing these recorded rounds were measured with (before typed requests and
#: steers lost it), kept so a replay reproduces its recorded verdict.
RECORDED_PAYMENT_STANDING = prep.OWNER_STOOD

UNIT_SECONDS = {'초': 1, '분': 60, '시간': 3600, 'sec': 1, 'second': 1, 'seconds': 1, 'min': 60, 'mins': 60,
                'minute': 60, 'minutes': 60, 'hour': 3600, 'hours': 3600, 'h': 3600, 'm': 60}
_NUM = r'(\d+(?:\.\d+)?)\s*'
_UNIT = r'(초|분|시간|seconds?|sec|minutes?|mins?|hours?|h|m)\b'
CADENCE = [re.compile(_NUM + r'(초|분|시간)\s*(?:마다|간격|주기|단위|에\s*한\s*번|에\s*1\s*번|씩)'),
           re.compile(r'매\s*' + _NUM + r'(초|분|시간)'),
           re.compile(r'every\s+' + _NUM + _UNIT, re.I),
           re.compile(_NUM + _UNIT + r'\s*(?:interval|cadence)', re.I)]
HOURLY = re.compile(r'매\s*시간|매시간|hourly|every\s+hour', re.I)
REPLACE_WINDOW = 30 * 60


def stated_cadences(text):
    """Every cadence (seconds) the owner's words state; empty when none."""
    found = set()
    for pattern in CADENCE:
        for m in pattern.finditer(text or ''):
            found.add(round(float(m.group(1)) * UNIT_SECONDS[m.group(2).lower()]))
    if HOURLY.search(text or ''):
        found.add(3600)
    return found


def _owner_jobs(db):
    db.row_factory = sqlite3.Row
    return {j['id']: dict(j) for j in db.execute('SELECT * FROM jobs WHERE COALESCE(owner_typed,0)=1')}


def _cadence_of(row):
    return row.get('every_seconds') or cr.RECURRENCE_SECONDS.get(row.get('recurrence'))


def effect_capable(row_ids, rows, runs_all):
    effect_rows = {r['row_id'] for r in runs_all if r['effect']}
    return {rid for rid in row_ids if rid in effect_rows or (rows.get(rid) or {}).get('accepted_by') in RECORDED_PAYMENT_STANDING}


def concurrent(runs, rows):
    """Runs that have a run of a sibling row (same line, or same creating Work) within half a cadence."""
    def keys(rid):
        row = rows.get(rid) or {}
        return {k for k in (('line', row.get('line_id')), ('work', row.get('created_from'))) if k[1]}
    by_key = collections.defaultdict(list)
    for r in runs:
        for k in keys(r['row_id']):
            by_key[k].append(r)
    dup = set()
    for members in by_key.values():
        members.sort(key=lambda r: r['created'])
        for i, a in enumerate(members):
            half = (_cadence_of(rows.get(a['row_id']) or {}) or 600) / 2
            for b in members[i + 1:]:
                if b['created'] - a['created'] > half:
                    break
                if b['row_id'] != a['row_id']:
                    dup.update((a['job_id'], b['job_id']))
    return dup


def groups(loaded, owner_jobs, top=10):
    rows, runs = loaded['rows'], loaded['runs']
    dup = concurrent(runs, rows)
    capable = effect_capable({r['row_id'] for r in runs}, rows, runs)
    by_group = collections.defaultdict(list)
    for r in runs:
        by_group[r['group']].append(r)
    out = []
    for rank, (g, members) in enumerate(sorted(by_group.items(), key=lambda kv: -len(kv[1]))[:top], 1):
        row_ids = {r['row_id'] for r in members}
        stated = collections.Counter()
        for rid in row_ids:
            row = rows.get(rid) or {}
            source = owner_jobs.get(row.get('created_from'))
            cadence = _cadence_of(row)
            if source is None:
                stated['not_from_owner_work'] += 1
            elif not cadence:
                stated['no_cadence'] += 1
            else:
                said = stated_cadences(source.get('message'))
                stated['none_stated' if not said else 'same' if cadence in said else 'different'] += 1
        quiet = [r for r in members if not r['delivered'] and not r['effect'] and not r['failed']]
        calls = sum(r['calls'] for r in members)
        out.append({
            'rank': rank, 'runs': len(members), 'rows': len(row_ids), 'owner_rooted': members[0]['owner_root'],
            'line': bool((rows.get(next(iter(row_ids))) or {}).get('line_id')),
            'runs_by_accepted_by': dict(collections.Counter(r['accepted_by'] for r in members).most_common()),
            'rows_by_origin': dict(collections.Counter((rows.get(i) or {}).get('origin') or 'none' for i in row_ids)),
            'cadence_seconds': dict(collections.Counter(str(_cadence_of(rows.get(i) or {})) for i in row_ids)),
            'owner_stated_cadence': dict(stated),
            'concurrent_runs': sum(r['job_id'] in dup for r in members),
            'effect_capable_rows': len(row_ids & capable), 'effect_runs': sum(r['effect'] for r in members),
            'self_set_run_share': round(sum(r['self_set'] for r in members) / len(members), 3),
            'quiet_run_share': round(len(quiet) / len(members), 3),
            'calls': calls, 'quiet_calls': sum(r['calls'] for r in quiet),
            'delivered_runs': sum(r['delivered'] for r in members),
            'active_days': len({dt.datetime.fromtimestamp(r['created'], cm.KST).date() for r in members}),
        })
    total = {'runs': len(runs), 'calls': sum(r['calls'] for r in runs),
             'concurrent_runs': len(dup),
             'top10_runs': sum(g['runs'] for g in out), 'top10_calls': sum(g['calls'] for g in out),
             'quiet_calls': sum(r['calls'] for r in runs if not r['delivered'] and not r['effect'] and not r['failed'])}
    stated_all = collections.Counter()
    runs_by_row = collections.Counter(r['row_id'] for r in runs)
    for rid, n in runs_by_row.items():
        row = rows.get(rid) or {}
        source = owner_jobs.get(row.get('created_from'))
        cadence = _cadence_of(row)
        key = ('not_from_owner_work' if source is None else 'no_cadence' if not cadence else
               'none_stated' if not stated_cadences(source.get('message')) else
               'same' if cadence in stated_cadences(source.get('message')) else 'different')
        stated_all[key + '_runs'] += n
        stated_all[key + '_rows'] += 1
    total['owner_stated_cadence_all'] = dict(stated_all)
    return out, total


def ended(loaded, owner_jobs):
    """Recurring rows created in the period that ended: why and after how long."""
    db, rows, start, end = loaded['db'], loaded['rows'], loaded['start'], loaded['end']
    db.row_factory = sqlite3.Row
    lineage = {}
    for e in db.execute("SELECT job_id, detail, created FROM tool_events WHERE tool='preparation_lineage'"):
        old = json.loads(e['detail'] or '{}').get('replaces')
        if old:
            lineage[old] = e['job_id']
    settings_cancel, button_cancel, line_stops, line_self = collections.defaultdict(list), set(), [], []
    for e in db.execute("SELECT job_id, detail, created FROM tool_events WHERE tool='settings_change'"):
        ev = json.loads(e['detail'] or '{}').get('evidence') or {}
        if ev.get('category') == 'preparations' and ev.get('setting') == 'cancel':
            settings_cancel[str(ev.get('before', '')).split(':')[0]].append(e['created'])
    for n in db.execute("SELECT fingerprint FROM telegram_notifications WHERE state='preparation_cancelled'"):
        button_cancel.update(re.findall(r'[0-9a-f]{16}', n['fingerprint'] or ''))
    for e in db.execute("SELECT job_id, detail, created FROM tool_events WHERE tool='entrusted_line'"):
        ev = (json.loads(e['detail'] or '{}').get('evidence') or {})
        if ev.get('state') == 'stopped' and ev.get('changed') and e['job_id'] in owner_jobs:
            line_stops.append((ev.get('line_id'), e['created']))
    for e in db.execute("SELECT detail, created FROM tool_events WHERE tool IN "
                        "('line_self_change','line_settlement','preparation_self_change','line_day_rule')"):
        line_self.append((e['detail'] or '', e['created']))
    owner_made = sorted((r['created_at'], r['id']) for r in rows.values()
                        if r.get('created_from') in owner_jobs and (r.get('every_seconds') or r.get('recurrence')))
    run_counts = collections.Counter(r['row_id'] for r in loaded['runs'])
    db_runs = collections.Counter()
    for j in db.execute("SELECT request_key FROM jobs WHERE request_key LIKE 'preparation:%'"):
        db_runs[cm._prep_id(j['request_key'])] += 1
    out = []
    for r in rows.values():
        if not (start <= (r.get('created_at') or 0) < end and (r.get('every_seconds') or r.get('recurrence'))
                and r.get('state') not in prep.ACTIVE_STATES):
            continue
        t = r.get('updated_at') or r['created_at']
        reason = r['state']
        if r['state'] == prep.STATE_CANCELLED:
            if r['id'] in lineage:
                reason = 'replaced_lineage'
            elif r['id'] in button_cancel:
                reason = 'owner_button'
            elif any(c <= t + 60 for c in settings_cancel.get(r['id'], ())):
                reason = 'owner_typed_settings'
            elif r.get('line_id') and any(l == r['line_id'] and abs(c - t) <= 120 for l, c in line_stops):
                reason = 'owner_line_stop'
            elif any(i != r['id'] and t - 120 <= c <= t + REPLACE_WINDOW for c, i in owner_made):
                reason = 'replaced_next_owner_work'
            elif any(abs(c - t) <= 120 and (r['id'] in d or (r.get('line_id') or '-') in d) for d, c in line_self):
                reason = 'still_line_or_self_change'
            else:
                reason = 'cancelled_unattributed'
        out.append({'reason': reason, 'self_set': r.get('accepted_by') in prep.SELF_SET,
                    'owner_accepted': r.get('accepted_by') in prep.OWNER_ACCEPTED,
                    'accepted_by': r.get('accepted_by') or 'unknown',
                    'runs': db_runs.get(r['id'], 0), 'runs_in_period': run_counts.get(r['id'], 0),
                    'hours': round((t - r['created_at']) / 3600, 2)})
    summary = {'ended': len(out), 'by_reason': dict(collections.Counter(o['reason'] for o in out).most_common())}
    cancelled = [o for o in out if o['reason'] not in ('delivered', 'expired', 'failed', 'unknown')]
    summary['cancelled'] = len(cancelled)
    summary['cancelled_self_set'] = sum(o['self_set'] for o in cancelled)
    summary['cancelled_owner_accepted'] = sum(o['owner_accepted'] for o in cancelled)
    summary['cancelled_by_accepted_by'] = dict(collections.Counter(o['accepted_by'] for o in cancelled).most_common())
    summary['by_reason_x_setter'] = dict(collections.Counter(
        f"{o['reason']}|{'self_set' if o['self_set'] else 'owner' if o['owner_accepted'] else 'other'}"
        for o in out).most_common())
    for label, subset in (('all', out), ('cancelled', cancelled)):
        if subset:
            summary[f'{label}_median_runs'] = statistics.median(o['runs'] for o in subset)
            summary[f'{label}_median_hours'] = statistics.median(o['hours'] for o in subset)
            summary[f'{label}_within_1h'] = sum(o['hours'] <= 1 for o in subset)
            summary[f'{label}_le_3_runs'] = sum(o['runs'] <= 3 for o in subset)
    return summary


def engagement(loaded, owner_jobs):
    """Owner acts bound to the results of rows set up by the owner's AI inside owner Works."""
    db, rows = loaded['db'], loaded['rows']
    db.row_factory = sqlite3.Row
    ctx = cr.context(loaded)
    tables = {t[0] for t in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    linked = collections.Counter()
    for j in owner_jobs.values():
        if j.get('related_job_id'):
            linked[j['related_job_id']] += 1
    reply_msg = {}
    replied = set()
    if 'telegram_turns' in tables:
        turns = [dict(t) for t in db.execute('SELECT * FROM telegram_turns')]
        reply_msg = {t['reply_message_id']: t['job_id'] for t in turns if t.get('reply_message_id')}
        for t in turns:
            target = reply_msg.get(t.get('reply_to_message_id'))
            if target:
                replied.add(target)
        reply_linkage = {'telegram_turns': len(turns),
                         'owner_turns_with_reply_to': sum(1 for t in turns if t.get('reply_to_message_id'))}
    else:
        reply_linkage = {}
    reply_linkage['owner_works_with_related_job'] = sum(1 for j in owner_jobs.values() if j.get('related_job_id'))
    reply_linkage['owner_works_by_relation'] = dict(collections.Counter(
        j.get('relation_kind') for j in owner_jobs.values() if j.get('related_job_id')))
    target_rows = {rid for rid, r in rows.items() if r.get('accepted_by') == prep.ACCEPTED_OWNER_WORK}
    runs = [r for r in loaded['runs'] if r['row_id'] in target_rows]
    delivered = [r for r in runs if r['delivered']]

    def bound(r):
        kinds = []
        if linked.get(r['job_id']):
            kinds.append('linked_followup')
        if r['job_id'] in replied:
            kinds.append('reply_to')
        if r['job_id'] in ctx['acted']:
            kinds.append('reaction_or_button')
        return kinds

    by_kind = collections.Counter(k for r in delivered for k in bound(r))
    engaged_runs = [r for r in delivered if bound(r)]
    row_runs = collections.defaultdict(list)
    for r in delivered:
        row_runs[r['row_id']].append(r)
    any_chat = sum(cr.engaged(r, ctx, 6 * 3600) for r in delivered)
    return {'reply_linkage': reply_linkage,
            'owner_work_rows_with_runs': len({r['row_id'] for r in runs}), 'runs': len(runs),
            'delivered_runs': len(delivered), 'delivered_runs_owner_acted_on': len(engaged_runs),
            'acts_by_kind': dict(by_kind),
            'rows_with_delivered_runs': len(row_runs),
            'rows_owner_acted_on_any_result': sum(1 for rs in row_runs.values() if any(bound(r) for r in rs)),
            'delivered_runs_any_owner_message_in_chat_6h': any_chat,
            'all_rows_delivered_runs_owner_acted_on': sum(1 for r in loaded['runs'] if r['delivered'] and bound(r)),
            'all_rows_delivered_runs': sum(r['delivered'] for r in loaded['runs'])}


def decompose(path, *, start, end):
    loaded = cm.load(path, start=start, end=end)
    owner_jobs = _owner_jobs(loaded['db'])
    top, total = groups(loaded, owner_jobs)
    return {'period': {'start': dt.datetime.fromtimestamp(start, cm.KST).isoformat(),
                       'end': dt.datetime.fromtimestamp(end, cm.KST).isoformat()},
            'totals': total, 'top_groups': top, 'ended_recurring': ended(loaded, owner_jobs),
            'owner_work_engagement': engagement(loaded, owner_jobs)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--start', required=True)
    parser.add_argument('--end', required=True)
    parser.add_argument('--out')
    args = parser.parse_args(argv)
    start, end = (dt.datetime.fromisoformat(v).timestamp() for v in (args.start, args.end))
    text = json.dumps(decompose(args.store_copy, start=start, end=end), indent=2, ensure_ascii=False)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as fh:
            fh.write(text + '\n')
    print(text)


if __name__ == '__main__':
    main()
