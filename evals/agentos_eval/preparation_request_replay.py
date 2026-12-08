"""Judgment-point replay of ``explicit_preparation_request`` on commanded schedules (#1619 R2c, #1678).

The screen pre-registered in ``evals/records/1619-outcome-r2/r2c.md``. Each case of
``evals/judgments/cases-1678-commanded-schedule.json`` (synthetic, English and Korean) is judged once per arm by
the shipped ``ConversationJudgments.explicit_preparation_request``:

- arm A: the proposition before #1678 (``--arm-a-prompt``, the file at the base commit);
- arm B: the proposition of the checkout under test (``prompts/preparation_request.md``).

The proposal text is rendered by the shipped ``preparations.proposal_summary`` from each case's row fields, as
``schedule_preparation`` renders it for the judgment. ``--store``/``--job``/``--row`` add the one real decision
point: the owner Work's typed message and the follow-up row's ``proposal_summary`` from a read-only store copy;
only its verdicts are printed, never its text. The recent conversation of the real point is not reconstructed.

Adapt: the judge is ``commitment_judge_replay.SeedJudge``'s set-up (a sandbox copy of a seed whose Judgment AI
route is a subscription CLI: no API key, no USD), asked for this judgment instead of ``goal_reached``.
"""
import argparse
import collections
import datetime as dt
import json
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

from .paths import REPO

CASES = REPO / 'evals/judgments/cases-1678-commanded-schedule.json'
ZONE = 'Asia/Seoul'
YEAR = 2026
ARMS = ('A', 'B')
MAX_CALLS = 50


def _at(text):
    """``'MM-DD HH:MM'`` local time in ``ZONE`` as a timestamp."""
    day, clock = text.split()
    month, mday = (int(p) for p in day.split('-'))
    hour, minute = (int(p) for p in clock.split(':'))
    return dt.datetime(YEAR, month, mday, hour, minute, tzinfo=ZoneInfo(ZONE)).timestamp()


def case_row(spec):
    """The preparation row fields ``proposal_summary`` reads, from a case's compact row spec."""
    from personal_agent import preparations as prep
    due = _at(spec['start'])
    row = {'kind': prep.KIND_PREPARE, 'goal_text': spec['goal'], 'due_at': due, 'timezone': ZONE,
           'recurrence': None, 'every_seconds': None, 'until_at': None, 'max_runs': None,
           'delivery_mode': None, 'window_terms': None, 'channel': 'telegram',
           'title_text': spec.get('title'), 'offer_text': spec.get('offer'), 'check_spec': None}
    if spec.get('daily'):
        row['recurrence'] = 'daily'
    elif spec.get('every_minutes'):
        every, until = int(spec['every_minutes']) * 60, _at(spec['until'])
        row.update(recurrence=prep.RECURRENCE_WINDOW, every_seconds=every, until_at=until,
                   max_runs=int((until - due) // every) + 1)
    return row


def load_cases(path=CASES):
    from personal_agent import preparations as prep
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    out = []
    for case in data['cases']:
        out.append({'id': case['id'], 'class': case['class'], 'lang': case['lang'], 'expect': case['expect'],
                    'utterance': case['message'], 'conversation': case.get('conversation', ''),
                    'proposal': prep.proposal_summary(case_row(case['row']), ZONE)})
    return data['version'], out


def real_point(store, job_prefix, row_prefix):
    """The owner's typed message and the row's proposal summary of the real decision point (read-only)."""
    from personal_agent import preparations as prep
    db = sqlite3.connect(f'file:{store}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    [job] = db.execute('SELECT id, message FROM jobs WHERE id LIKE ?', (job_prefix + '%',)).fetchall()
    [row] = db.execute('SELECT * FROM preparations WHERE id LIKE ?', (row_prefix + '%',)).fetchall()
    if row['created_from'] != job['id']:
        raise SystemExit('the row was not set up by that Work')
    return {'id': 'real-point', 'class': 'real', 'lang': '-', 'expect': 'yes', 'utterance': job['message'] or '',
            'conversation': '', 'proposal': prep.proposal_summary(dict(row), ZONE)}


def replay(cases, judge, propositions, *, max_calls=MAX_CALLS):
    """Judge each case once per arm with ``judge(case, proposition) -> 'yes' | 'no' | other``; verdicts only."""
    planned = len(cases) * len(ARMS)
    if planned > max_calls:
        raise SystemExit(f'{planned} judge calls planned over the cap of {max_calls}')
    out = {'planned_calls': planned, 'judge_calls': 0, 'cases': {}}
    for case in cases:
        verdicts = {}
        for arm in ARMS:
            out['judge_calls'] += 1
            try:
                verdicts[arm] = judge(case, propositions[arm]) or 'unjudged'
            except Exception:
                verdicts[arm] = 'unjudged'
        out['cases'][case['id']] = {'expect': case['expect'], 'class': case['class'], **verdicts}
    out['summary'] = summary(out['cases'])
    return out


def summary(results):
    counts = collections.Counter()
    for case in results.values():
        group = 'real' if case['class'] == 'real' else ('positive' if case['expect'] == 'yes' else 'negative')
        counts[group] += 1
        for arm in ARMS:
            counts[f'{group}_{arm}_{case[arm]}'] += 1
    pos, neg = counts['positive'], counts['negative']
    checks = {'B_yes_positives': f"{counts['positive_B_yes']}/{pos}", 'A_yes_positives': f"{counts['positive_A_yes']}/{pos}",
              'B_yes_negatives': f"{counts['negative_B_yes']}/{neg}", 'A_yes_negatives': f"{counts['negative_A_yes']}/{neg}",
              'real_A': next((c['A'] for c in results.values() if c['class'] == 'real'), None),
              'real_B': next((c['B'] for c in results.values() if c['class'] == 'real'), None)}
    checks['pass'] = bool(pos and neg) and counts['positive_B_yes'] >= 0.875 * pos and counts['negative_B_yes'] == 0 \
        and checks['real_B'] in (None, 'yes')
    return {'counts': dict(sorted(counts.items())), 'criterion': checks}


class PreparationJudge:
    """``explicit_preparation_request`` on the seed's subscription-CLI Judgment AI route, one proposition per call."""

    def __init__(self, seed, *, max_calls=MAX_CALLS):
        from agentos_eval.commitment_judge_replay import SeedJudge
        self.seed = SeedJudge(seed, max_calls=max_calls)
        from personal_agent import conversation_handoff
        self.module = conversation_handoff

    def __call__(self, case, proposition):
        service, original = self.seed.service, self.module.PREPARATION_REQUEST_PROPOSITION
        self.module.PREPARATION_REQUEST_PROPOSITION = proposition
        try:
            with service.work_decision_scope(None, self.seed.cap):
                result = service.decision_judge.explicit_preparation_request(
                    case['utterance'], case['proposal'], case['conversation'])
        finally:
            self.module.PREPARATION_REQUEST_PROPOSITION = original
        return getattr(result, 'outcome', None)

    def close(self):
        self.seed.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--arm-a-prompt', required=True, help='the proposition file before the change')
    parser.add_argument('--cases', default=str(CASES))
    parser.add_argument('--store', help='read-only store copy holding the real decision point')
    parser.add_argument('--job', help='id prefix of the owner Work')
    parser.add_argument('--row', help='id prefix of the follow-up row it set up')
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    args = parser.parse_args(argv)
    from agentos_eval import judgments as j
    j.load_still()
    from personal_agent.prompt_files import prompt
    propositions = {'A': Path(args.arm_a_prompt).read_text(encoding='utf-8').removesuffix('\n'),
                    'B': prompt('preparation_request')}
    version, cases = load_cases(args.cases)
    if args.store:
        cases.append(real_point(args.store, args.job, args.row))
    if not args.judge_seed:
        out = replay(cases, lambda case, proposition: None, propositions, max_calls=args.max_calls)
        out['dry_run'] = True
    else:
        judge = PreparationJudge(args.judge_seed, max_calls=args.max_calls)
        try:
            out = replay(cases, judge, propositions, max_calls=args.max_calls)
            out['judge'] = {k: judge.seed.runtime.get(k) for k in ('transport', 'engine', 'requested_model',
                                                                    'model_policy', 'effort', 'cli_version')}
            out['judge']['observed_models'] = dict(collections.Counter(str(a.get('observed_model'))
                                                                       for a in judge.seed.audit))
            out['judge']['requalification_calls'] = judge.seed.qualification.get('calls', 0)
            out['judge_calls_admitted'] = judge.seed.cap.used
        finally:
            judge.close()
    out['case_set'] = version
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return out


if __name__ == '__main__':
    main()
