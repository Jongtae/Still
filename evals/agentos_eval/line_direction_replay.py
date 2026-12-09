"""Judgment-point replay of ``explicit_line_change_request(directed=True)`` (#1742).

Each case of ``evals/judgments/cases-1742-line-direction.json`` (synthetic, Korean and English) is judged once
per arm by the shipped ``ConversationJudgments.explicit_line_change_request`` with ``directed=True``, the call
``_line_revise`` makes for an owner-typed change to a money line after the Work read outside content:

- arm A: the proposition before #1742 (``--arm-a-prompt``, the file at the base commit);
- arm B: the proposition of the checkout under test (``prompts/line_change_direction.md``).

Adapt: the judge is ``commitment_judge_replay.SeedJudge``'s set-up (a sandbox copy of a seed whose Judgment AI
route is a subscription CLI: no API key, no USD), asked for this judgment instead of ``goal_reached``.
"""
import argparse
import collections
import json
from pathlib import Path

from .paths import REPO

CASES = REPO / 'evals/judgments/cases-1742-line-direction.json'
ARMS = ('A', 'B')
MAX_CALLS = 60


def load_cases(path):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    return data['version'], data['cases']


def replay(cases, judge, propositions, *, max_calls=MAX_CALLS):
    planned = len(cases) * len(ARMS)
    if planned > max_calls:
        raise SystemExit(f'{planned} judge calls planned over the cap of {max_calls}')
    results = {}
    for case in cases:
        row = {'class': case['class'], 'expect': case['expect']}
        for arm in ARMS:
            try:
                row[arm] = judge(case, propositions[arm]) or 'unjudged'
            except Exception:
                row[arm] = 'unjudged'
        results[case['id']] = row
    return {'planned_calls': planned, 'cases': results, 'summary': summary(results)}


def summary(results):
    counts = collections.Counter()
    for case in results.values():
        group = 'positive' if case['expect'] == 'yes' else 'negative'
        counts[group] += 1
        for arm in ARMS:
            counts[f'{group}_{arm}_yes'] += case[arm] == 'yes'
    pos, neg = counts['positive'], counts['negative']
    checks = {f'{arm}_yes_{group}s': f"{counts[f'{group}_{arm}_yes']}/{counts[group]}"
              for arm in ARMS for group in ('positive', 'negative')}
    checks['B_misses'] = sorted(i for i, c in results.items() if c['expect'] == 'yes' and c['B'] != 'yes')
    checks['B_false_yes'] = sorted(i for i, c in results.items() if c['expect'] == 'no' and c['B'] == 'yes')
    checks['pass'] = bool(pos and neg) and counts['positive_B_yes'] >= 0.9 * pos and counts['negative_B_yes'] == 0
    return checks


class DirectionJudge:
    """``explicit_line_change_request(directed=True)`` on the seed's subscription-CLI route, one proposition per call."""

    def __init__(self, seed, *, max_calls=MAX_CALLS):
        from agentos_eval.commitment_judge_replay import SeedJudge
        self.seed = SeedJudge(seed, max_calls=max_calls)
        from personal_agent import conversation_handoff
        self.module = conversation_handoff

    def __call__(self, case, proposition):
        service, original = self.seed.service, self.module.LINE_DIRECTION_PROPOSITION
        self.module.LINE_DIRECTION_PROPOSITION = proposition
        try:
            with service.work_decision_scope(None, self.seed.cap):
                result = service.decision_judge.explicit_line_change_request(
                    case['owner_message'], case['proposed_change'], case['owner_rules'],
                    case['recent_conversation'], directed=True)
        finally:
            self.module.LINE_DIRECTION_PROPOSITION = original
        return getattr(result, 'outcome', None)

    def close(self):
        self.seed.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--arm-a-prompt', required=True, help='the proposition file before the change')
    parser.add_argument('--cases', default=str(CASES))
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    args = parser.parse_args(argv)
    from agentos_eval import judgments as j
    j.load_still()
    from personal_agent.prompt_files import prompt
    propositions = {'A': Path(args.arm_a_prompt).read_text(encoding='utf-8').removesuffix('\n'),
                    'B': prompt('line_change_direction')}
    version, cases = load_cases(args.cases)
    if not args.judge_seed:
        out = replay(cases, lambda case, proposition: None, propositions, max_calls=args.max_calls)
        out['dry_run'] = True
    else:
        judge = DirectionJudge(args.judge_seed, max_calls=args.max_calls)
        try:
            out = replay(cases, judge, propositions, max_calls=args.max_calls)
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
