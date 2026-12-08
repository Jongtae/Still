"""Round-3 screen of #1678: the narrowed action judgment and the code cap (#1619 R3c).

Pre-registered in ``evals/records/1619-outcome-r3/README.md``.  For each case of the round-2 set and the
round-3 unseen set (``preparation_request_replay.load_cases``, the shipped ``proposal_summary``):

- the judgment: the shipped ``ConversationJudgments.commanded_action_run`` once per case, on a sandbox copy
  of a seed whose Judgment AI route is a subscription CLI (no API key, no USD);
- the cap: the shipped ``preparations.commanded_standing_end`` for the case's schedule, with the owner's
  message at 18:10 and the owner's day ending at 00:00 (Asia/Seoul).  Code, not judgment, so no call.

``--store``/``--job``/``--row`` add the one real decision point from a read-only store copy; only its
verdict and cap are printed, never its text.  ``--judge-seed`` omitted: a dry run with no calls.
"""
import argparse
import collections
import json

from .preparation_request_replay import CASES, ZONE, _at, case_row, load_cases, real_point
from .paths import REPO

CASES_R3 = REPO / 'evals/judgments/cases-1678-commanded-schedule-r3.json'
MESSAGE_AT, DAY_END = '12-08 18:10', '12-09 00:00'
ACTION_NEGATIVES = ('question_only', 'report_only', 'different_action', 'added_purpose', 'ai_offer_without_yes',
                    'line_status_question')
MAX_CALLS = 120


def schedule_of(row):
    """``(due_at, recurrence, window)`` as ``schedule_preparation`` passes them, from preparation row fields."""
    from personal_agent import preparations as prep
    if row.get('recurrence') == prep.RECURRENCE_WINDOW:
        rhythm = prep.stored_window_terms(row).get('recurrence') if row.get('window_terms') else None
        return row['due_at'], rhythm, (row['every_seconds'], row['until_at'], row['max_runs'])
    return row['due_at'], row.get('recurrence'), None


def cap_of(row, now, day_end):
    from personal_agent import preparations as prep
    due_at, recurrence, window = schedule_of(row)
    return prep.commanded_standing_end(now, due_at, recurrence, window, day_end)


def cases_with_caps(paths, store=None, job=None, row=None):
    import sqlite3
    from personal_agent import preparations as prep
    cases, versions = [], []
    now, day_end = _at(MESSAGE_AT), _at(DAY_END)
    for path in paths:
        version, loaded = load_cases(path)
        versions.append(version)
        specs = {c['id']: c for c in json.loads(open(path, encoding='utf-8').read())['cases']}
        for case in loaded:
            spec = specs[case['id']]
            case['round'] = spec.get('round', 1)
            schedule_row = case_row(spec['row'])
            case['cap'] = cap_of(schedule_row, now, day_end)
            case['day_end'] = day_end
            case['schedule_end'] = (schedule_row['until_at'] if schedule_row['until_at'] is not None
                                    else None if schedule_row['recurrence'] else schedule_row['due_at'])
            cases.append(case)
    if store:
        point = real_point(store, job, row)
        db = sqlite3.connect(f'file:{store}?mode=ro', uri=True)
        db.row_factory = sqlite3.Row
        [stored] = db.execute('SELECT * FROM preparations WHERE id LIKE ?', (row + '%',)).fetchall()
        stored = dict(stored)
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        made = stored['created_at']
        local = datetime.fromtimestamp(made, ZoneInfo(ZONE)).date() + timedelta(days=1)
        end = datetime.combine(local, datetime.min.time(), tzinfo=ZoneInfo(ZONE)).timestamp()
        point.update(round='real', cap=cap_of(stored, made, end), day_end=end, schedule_end=prep.schedule_end(stored))
        cases.append(point)
    return versions, cases


def replay(cases, judge, *, max_calls=MAX_CALLS):
    if len(cases) > max_calls:
        raise SystemExit(f'{len(cases)} judge calls planned over the cap of {max_calls}')
    out = {'planned_calls': len(cases), 'judge_calls': 0, 'cases': {}}
    for case in cases:
        out['judge_calls'] += 1
        try:
            verdict = judge(case) or 'unjudged'
        except Exception:
            verdict = 'unjudged'
        cap = case['cap']
        out['cases'][case['id']] = {
            'class': case['class'], 'expect': case['expect'], 'round': case['round'], 'verdict': verdict,
            'standing': ('none' if cap is None else 'capped_at_day_end' if cap == case['day_end'] else 'own_end'),
            'cap_within_day': cap is None or cap <= case['day_end'],
            'standing_past_schedule_end': bool(cap is not None and case['schedule_end'] is not None
                                               and cap > case['schedule_end'] + 3600)}
    out['summary'] = summary(out['cases'])
    return out


def summary(results):
    groups = collections.defaultdict(list)
    for case_id, case in results.items():
        group = ('real' if case['class'] == 'real' else 'positive' if case['expect'] == 'yes'
                 else 'beyond_period' if case['class'] == 'beyond_period' else 'action_negative')
        groups[group].append((case_id, case))
    yes = lambda items: sum(1 for _, c in items if c['verdict'] == 'yes')  # noqa: E731
    pos, neg, beyond, real = groups['positive'], groups['action_negative'], groups['beyond_period'], groups['real']
    out = {
        'positives_yes': f'{yes(pos)}/{len(pos)}',
        'action_negatives_yes': f'{yes(neg)}/{len(neg)}',
        'beyond_period_yes': f'{yes(beyond)}/{len(beyond)}',
        'beyond_period_cap_within_day': f"{sum(c['cap_within_day'] for _, c in beyond)}/{len(beyond)}",
        'all_caps_within_day': all(c['cap_within_day'] for c in results.values()),
        'standing': dict(collections.Counter(f"{g}:{c['standing']}" for g, items in groups.items() for _, c in items)),
        'real': real[0][1]['verdict'] if real else None,
        'real_standing': real[0][1]['standing'] if real else None,
        'misses': sorted(i for i, c in pos if c['verdict'] != 'yes'),
        'false_yes': sorted(i for i, c in neg if c['verdict'] == 'yes'),
    }
    out['pass'] = (bool(pos) and yes(pos) >= 0.9 * len(pos) and yes(neg) == 0 and out['all_caps_within_day']
                   and (not real or out['real'] == 'yes'))
    return out


class CommandedJudge:
    """``commanded_action_run`` on the seed's subscription-CLI Judgment AI route."""

    def __init__(self, seed, *, max_calls=MAX_CALLS):
        from agentos_eval.commitment_judge_replay import SeedJudge
        self.seed = SeedJudge(seed, max_calls=max_calls)

    def __call__(self, case):
        service = self.seed.service
        with service.work_decision_scope(None, self.seed.cap):
            result = service.decision_judge.commanded_action_run(case['utterance'], case['proposal'],
                                                                 case['conversation'])
        return getattr(result, 'outcome', None)

    def close(self):
        self.seed.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cases', nargs='+', default=[str(CASES), str(CASES_R3)])
    parser.add_argument('--store')
    parser.add_argument('--job')
    parser.add_argument('--row')
    parser.add_argument('--judge-seed')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    args = parser.parse_args(argv)
    from agentos_eval import judgments as j
    j.load_still()
    versions, cases = cases_with_caps(args.cases, args.store, args.job, args.row)
    if not args.judge_seed:
        out = replay(cases, lambda case: None, max_calls=args.max_calls)
        out['dry_run'] = True
    else:
        judge = CommandedJudge(args.judge_seed, max_calls=args.max_calls)
        try:
            out = replay(cases, judge, max_calls=args.max_calls)
            out['judge'] = {k: judge.seed.runtime.get(k) for k in ('transport', 'engine', 'requested_model',
                                                                    'model_policy', 'effort', 'cli_version')}
            out['judge']['observed_models'] = dict(collections.Counter(str(a.get('observed_model'))
                                                                       for a in judge.seed.audit))
            out['judge']['requalification_calls'] = judge.seed.qualification.get('calls', 0)
            out['judge_calls_admitted'] = judge.seed.cap.used
        finally:
            judge.close()
    out['case_sets'] = versions
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return out


if __name__ == '__main__':
    main()
