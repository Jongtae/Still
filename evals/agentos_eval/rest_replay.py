"""Counterfactual replay of the rest for today (#2204) on recorded runs. Read-only, on a store copy.

Walks one window row's recorded runs in order. Each run the policy would still have made is judged by the shipped
judgment, from what that run read and answered; a yes leaves out the day's later runs until something the shipped rule
wakes on. Counts what was left out and what was in it: an effect, a notice to the owner, a decision to act.

``python -m agentos_eval rest-replay --store COPY.db --row ID [--from DAY --to DAY] --seed SEED``
The printed summary holds counts, times and the quotes; quotes are the owner's records and stay on this machine.
"""
import bisect
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3

RECORDS, RECORD_CHARS, RULE_CHARS, EARLIER = 7, 1500, 6000, 3   # as ``PreparationsService.rest_judgment``
#: What the shipped rule counts as sent (``preparations.sent_since``), before #2334 left out unrelated connections: never fewer.
SENT = ("(tool='api_dispatch' AND status NOT IN ('rejected','cancelled') OR tool='connector_permission' AND status IN "
        "('claiming','allowed')) AND json_extract(detail,'$.evidence.effect') IN ('payment','mutate')")
ASK_CEILING = 16   # ``preparations.REST_ASK_CEILING``
SKIPPED = ('skill_load', 'skill_resource', 'method_gap', 'skill_save', 'settings_read')


def local(moment, shape='%Y-%m-%d %H:%M (%a)'):
    return datetime.fromtimestamp(moment).strftime(shape)


def runs_of(db, row_id, first=None, last=None):
    rows = [dict(row) for row in db.execute(
        "SELECT * FROM jobs WHERE request_key GLOB ? AND status NOT IN ('queued','running') ORDER BY created",
        (f'preparation:{row_id}:*',)) if '␟' not in row['request_key']]
    return [row for row in rows if (first or '') <= local(row['created'], '%Y-%m-%d') <= (last or '9999')]


def wakes(db, row):
    """When something the shipped rule wakes on happened (``preparations.rest_broken``)."""
    own, line = f"preparation:{row['id']}:*", row['line_id']
    found = [item[0] for item in db.execute(
        "SELECT d.made_at FROM line_decisions d JOIN jobs j ON j.id=d.work_id WHERE d.line_id=? AND j.request_key NOT GLOB ?", (line, own))]
    found += [item[0] for item in db.execute(
        "SELECT v.saved FROM procedure_versions v LEFT JOIN jobs j ON j.id=v.work_id WHERE v.slot IN (?,?) AND v.saved IS NOT NULL "
        "AND (j.id IS NULL OR j.request_key NOT GLOB ?)", (f'line:{line}', f'terms:{line}', own))]
    found += [item[0] for item in db.execute(
        "SELECT created FROM tool_events WHERE tool='line_day_rule' AND json_extract(detail,'$.line_id')=?", (line,))]
    return sorted(found)


def happened(db, work):
    one = lambda sql: db.execute(sql, (work,)).fetchone()[0]
    return {'effect': one('SELECT count(*) FROM tool_events WHERE job_id=? AND ' + SENT),
            'told': one("SELECT count(*) FROM telegram_notifications WHERE job_id=? AND kind='preparation_notify' AND state='sent'"),
            'signal': one("SELECT count(*) FROM line_decisions WHERE work_id=? AND (claim LIKE '%signal: yes%' OR claim LIKE '%신호: 있음%')")}


def facts_of(db, row, runs, index):
    run, line = runs[index], row['line_id']
    end = min(run['created'] + 60, runs[index + 1]['created'] if index + 1 < len(runs) else run['created'] + 60)
    brief = db.execute("SELECT source FROM procedure_versions WHERE slot=? AND saved<=? ORDER BY saved DESC LIMIT 1",
                       (f'line:{line}', run['created'])).fetchone()
    rules = [rule.get('text', '') for rule in json.loads(brief[0]).get('rules') or []] if brief else []
    rules += [json.loads(item[0])['rule']['text'] for item in db.execute(
        "SELECT detail FROM tool_events WHERE tool='line_day_rule' AND created<=? AND json_extract(detail,'$.line_id')=? "
        "AND json_extract(detail,'$.day')=? ORDER BY id", (end, line, local(end, '%Y-%m-%d')))]
    read = [item for item in db.execute('SELECT tool,excerpt FROM work_read_results WHERE job_id=? ORDER BY id', (run['id'],))
            if item['tool'] not in SKIPPED][-RECORDS:]
    return {'now': local(end), 'row_request': row['goal_text'], 'owner_rules': '\n'.join('- ' + rule for rule in rules)[-RULE_CHARS:] or 'none',
            'this_run_records': '\n---\n'.join(f"{item['tool']}: {(item['excerpt'] or '')[:RECORD_CHARS]}" for item in read) or 'none',
            'this_run_answer': (run['response'] or run['error'] or '')[:2500],
            'earlier_answers': '\n---\n'.join(f"[{local(item['created'])}] {(item['response'] or '')[:500]}"
                                              for item in runs[max(0, index - EARLIER):index]) or 'none'}


def replay(db, row_id, ask, first=None, last=None, judgment_alone=False):
    """``ask(facts)`` returns the quote of a yes, or None.  ``judgment_alone`` asks every run,
    on days with an effect too: how far the answer itself can be trusted."""
    row = dict(db.execute('SELECT * FROM preparations WHERE id GLOB ?', (row_id + '*',)).fetchone())
    runs, woken = runs_of(db, row['id'], first, last), wakes(db, row)
    effects = [item[0] for item in db.execute('SELECT created FROM tool_events WHERE ' + SENT)]
    woken = sorted(woken + effects)
    until, gap, left, last, asked_day = 0, 1, 0, 0, None
    out = {'row': row['id'][:6], 'runs': len(runs), 'asked': 0, 'rests': [], 'left_out': 0, 'lost': []}
    for index, run in enumerate(runs):
        day = local(run['created'], '%Y-%m-%d')
        if run['created'] < until:
            out['left_out'] += 1
            found = happened(db, run['id'])
            if any(found.values()):
                out['lost'].append({'at': local(run['created']), **found})
            continue
        settled = run['created'] + 60
        if not judgment_alone and any(sent <= settled and local(sent, '%Y-%m-%d') == day for sent in effects):
            continue   # a day with an effect so far never rests; what is sent later is not known yet
        at = bisect.bisect_right(woken, last)
        if day != asked_day or at < len(woken) and woken[at] <= settled:
            gap, left = 0, 0   # a new day, or something changed since the last question
        if left and not judgment_alone:
            left -= 1
            continue
        out['asked'] += 1
        gap = min(gap * 2, ASK_CEILING) or 1
        left, last, asked_day = gap - 1, run['created'], day
        quote = ask(facts_of(db, row, runs, index))
        if quote:
            end = datetime.fromtimestamp(run['created']).replace(hour=23, minute=59, second=59).timestamp()
            at = bisect.bisect_right(woken, run['created'])
            until = min(end, woken[at] if at < len(woken) else end)
            out['rests'].append({'at': local(run['created']), 'until': local(until), 'quote': quote})
    return out


def run(args):
    from .cli_judge import CliJudge
    judge = CliJudge(args.judge, args.seed, max_calls=args.max_judge_calls)
    try:
        judge._service = service = judge._start()

        def ask(facts):
            with service.work_decision_scope(None, judge.cap):
                return service.decision_judge.closed_for_today(facts).value
        with closing(sqlite3.connect(f'file:{Path(args.store).resolve()}?mode=ro', uri=True)) as db:
            db.row_factory = sqlite3.Row
            for row in args.row:
                print(json.dumps(replay(db, row, ask, args.first, args.last, args.judgment_alone), ensure_ascii=False), flush=True)
    finally:
        judge.close()
    return 0


def configure(sub):
    parser = sub.add_parser('rest-replay', help='what a rest for today would have left out of recorded runs (#2204)')
    parser.add_argument('--store', required=True, help='a copy of the store, never the live file')
    parser.add_argument('--row', required=True, action='append', help='preparation id or its start (repeatable)')
    parser.add_argument('--from', dest='first')
    parser.add_argument('--to', dest='last')
    parser.add_argument('--judgment-alone', action='store_true', help='ask every run, on days with an effect too, which the shipped rule never does')
    parser.add_argument('--seed', required=True)
    parser.add_argument('--judge', default='subscription-cli:codex')
    parser.add_argument('--max-judge-calls', type=int, default=300)
    parser.set_defaults(func=run)
