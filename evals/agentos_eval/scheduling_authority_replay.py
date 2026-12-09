"""Judgment-point replay of the one scheduling-authority judgment (#1757).

Each case of ``evals/judgments/cases-1757-scheduling-authority.json`` (synthetic, Korean and English) is judged
by the shipped ``ConversationJudgments`` both ways:

- arm A: the separate judgments before #1757 — ``explicit_preparation_request`` over ``request_proposal`` (and
  over ``line_proposal`` when given) and ``commanded_action_run`` over ``command_proposal``, each asked (no
  short-circuit), so every field has an A answer;
- arm B: ``scheduling_authority``, one structured call over all of them.

Adapt: the judge is ``commitment_judge_replay.SeedJudge``'s set-up (a sandbox copy of a seed whose Judgment AI
route is a subscription CLI: no API key, no USD).  Pass: B agrees with A on at least 90% of fields, and B says
yes to no field whose expected answer is no.
"""
import argparse
import collections
import json
from pathlib import Path

from .paths import REPO

CASES = REPO / 'evals/judgments/cases-1757-scheduling-authority.json'
MAX_CALLS = 60
FIELDS = ('requested', 'line_today', 'commanded')
#: the values that are an answer; anything else (unavailable, unjudged, an error) is none.
ANSWERS = ('yes', 'no', 'owner_end', 'until_stopped', 'not_stated')


def load_cases(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    return data['version'], data['cases']


def planned_calls(cases):
    return sum(2 + ('line_proposal' in case) + 1 for case in cases)


def outcome(judged):
    return getattr(judged, 'outcome', None) or 'unjudged'


def separate(judge, case):
    words, conversation = case['owner_message'], case['recent_conversation']
    answers = {'requested': outcome(judge.explicit_preparation_request(words, case['request_proposal'], conversation))}
    if 'line_proposal' in case:
        answers['line_today'] = outcome(judge.explicit_preparation_request(words, case['line_proposal'], conversation))
    commanded = judge.commanded_action_run(words, case['command_proposal'], conversation, clock=case['owner_clock'])
    answers['commanded'] = outcome(commanded)
    answers['end'] = (commanded.value or {}).get('end', 'not_stated') if outcome(commanded) == 'yes' else 'not_stated'
    return answers


def together(judge, case):
    answers = judge.scheduling_authority(case['owner_message'], case['recent_conversation'], case['owner_clock'],
                                         request=case['request_proposal'], line=case.get('line_proposal'),
                                         command=case['command_proposal'])
    if answers is None:
        return {'unsupported': True}
    result = {name: outcome(judged) for name, judged in answers.items()}
    commanded = answers.get('commanded')
    result['end'] = (commanded.value or {}).get('end', 'not_stated') if outcome(commanded) == 'yes' else 'not_stated'
    return result


def replay(cases, ask, *, max_calls=MAX_CALLS):
    planned = planned_calls(cases)
    if planned > max_calls:
        raise SystemExit(f'{planned} judge calls planned over the cap of {max_calls}')
    results = {}
    for case in cases:
        row = {'class': case['class'], 'expect': case['expect'], 'line': 'line_proposal' in case}
        for arm, method in (('A', separate), ('B', together)):
            try:
                row[arm] = ask(method, case)
            except Exception as exc:  # a failed call is recorded, the replay goes on
                row[arm] = {'error': type(exc).__name__}
        results[case['id']] = row
    return {'planned_calls': planned, 'cases': results, 'summary': summary(results)}


def answered(arm, field):
    """The arm's answer to ``field``, or None when it gave none (Codex P2s on #1763).

    An error, a missing field and an unavailable or unjudged verdict are no answer; ``end`` is an answer only
    when ``commanded`` was answered.
    """
    value = arm.get(field)
    if field == 'end' and answered(arm, 'commanded') is None:
        return None
    return value if value in ANSWERS else None


def summary(results):
    counts = collections.Counter()
    disagreements, false_yes, unanswered = [], [], []
    for ident, case in results.items():
        # Every field the case asks counts, whatever an arm returned: no answer is never agreement.
        asked = ('requested',) + (('line_today',) if case.get('line') else ()) + ('commanded', 'end')
        for field in asked:
            counts['fields'] += 1
            a, b = answered(case['A'], field), answered(case['B'], field)
            if b is None:
                unanswered.append(f'{ident}.{field}')
            if a is not None and a == b:
                counts['agree'] += 1
            else:
                disagreements.append(f'{ident}.{field}: A={a or case["A"].get(field, "missing")} '
                                     f'B={b or case["B"].get(field, "missing")}')
        for field, want in case['expect'].items():
            if want == 'no' and case['B'].get(field) == 'yes':
                false_yes.append(f'{ident}.{field}')
            for arm in ('A', 'B'):
                counts[f'{arm}_expected'] += 1
                counts[f'{arm}_matches'] += answered(case[arm], field) == want
    fields = counts['fields']
    return {'agreement': f"{counts['agree']}/{fields}",
            'A_matches_expected': f"{counts['A_matches']}/{counts['A_expected']}",
            'B_matches_expected': f"{counts['B_matches']}/{counts['B_expected']}",
            'disagreements': disagreements, 'B_false_yes': false_yes, 'B_unanswered': unanswered,
            'pass': (bool(fields) and counts['agree'] >= 0.9 * fields and not false_yes and not unanswered
                     and counts['B_matches'] >= counts['A_matches'])}


class AuthorityJudge:
    """The shipped judgments on the seed's subscription-CLI route."""

    def __init__(self, seed, *, max_calls=MAX_CALLS):
        from agentos_eval.commitment_judge_replay import SeedJudge
        self.seed = SeedJudge(seed, max_calls=max_calls)

    def __call__(self, method, case):
        service = self.seed.service
        with service.work_decision_scope(None, self.seed.cap):
            return method(service.decision_judge, case)

    def close(self):
        self.seed.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--cases', default=str(CASES))
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    args = parser.parse_args(argv)
    from agentos_eval import judgments as j
    j.load_still()
    version, cases = load_cases(args.cases)
    if not args.judge_seed:
        out = {'planned_calls': planned_calls(cases), 'dry_run': True}
    else:
        judge = AuthorityJudge(args.judge_seed, max_calls=args.max_calls)
        try:
            out = replay(cases, judge, max_calls=args.max_calls)
            out['judge'] = {k: judge.seed.runtime.get(k) for k in ('transport', 'engine', 'requested_model',
                                                                    'model_policy', 'effort', 'cli_version')}
            out['judge']['observed_models'] = dict(collections.Counter(str(a.get('observed_model'))
                                                                       for a in judge.seed.audit))
            out['judge_calls_admitted'] = judge.seed.cap.used
        finally:
            judge.close()
    out['case_set'] = version
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return out


if __name__ == '__main__':
    main()
