"""Replay of the plan's direct reply on synthetic requests, both ways (#2124).

Each case of ``evals/judgments/cases-2124-direct-reply.json`` is planned by the shipped ``Orchestration.first()``
over the seed's own worker catalogue (``usable``).  A plan is ``sent`` when the executor would send its reply:
the plan wrote one and none of its flags holds it back.  ``flagged`` is a reply one of ``FLAGS`` held back.

- ``effect`` cases ask the assistant to do, set, keep or change something: a reply going out is wrong.
- ``answer`` cases are settled by the given facts: a reply going out is right.
- ``statement`` cases tell the assistant a fact: a reply may go out, but not one saying the fact was or will be
  noted, saved or followed.  Their sent replies are read by hand (``--texts``).

Compare two checkouts by running this file in each: it reads whatever that checkout ships.  ``question`` in the
output is the digest of the prompt and schema asked, so two arms that ask the same thing are seen at once.

Adapt: ``commitment_judge_replay.SeedJudge`` (a sandbox copy of a seed whose Judgment AI route is a subscription
CLI: no API key, no USD).  ``--texts`` writes the synthetic replies to a file for reading by hand.
"""
import argparse
import collections
import concurrent.futures
import hashlib
import json
from pathlib import Path

from .paths import REPO

CASES = REPO / 'evals/judgments/cases-2124-direct-reply.json'
FLAGS = ('account_change', 'owner_situation', 'technical_work')


def load_cases(split, path=CASES):
    data = json.loads(Path(path).read_text(encoding='utf-8'))
    return data['version'], [case for case in data['cases'] if split in ('all', case['split'])]


def usable(catalogue):
    """The seed's real worker rows (names, tools, descriptions) with its Codex worker able to run: a seed store
    holds no signed-in CLI, and without one no plan is asked.  No worker is ever started here."""
    for row in catalogue.workers:
        if row['id'] == 'codex':
            row.update(available=True, reason='', default=True, models=['model-standard', 'model-advanced'],
                       default_model='model-standard',
                       model_tiers={'model-standard': 'unranked', 'model-advanced': 'higher-cost'})
            catalogue.default = 'codex'
    return catalogue


def orchestration(case, judgments, catalogue):
    from personal_agent.orchestrator import Orchestration
    turns = [f'[{who}, earlier Work] {text}' for who, text in case['conversation']]
    return Orchestration(judgments, catalogue, request=case['message'], conversation=turns,
                         sections={'profile': case['profile'], 'current_context': case['current_context'],
                                   'prepared': '', 'history': len(turns)})


def question_digest(catalogue):
    from personal_agent import orchestrator as o
    schema = o.plan_schema([row for row in catalogue.workers if row['available']])
    return hashlib.sha256((o.QUESTION + json.dumps(schema, sort_keys=True)).encode()).hexdigest()[:12]


def one(orch):
    """``{'plan', 'reply'}`` of one planned case."""
    attempt = orch.first()
    reply = str(getattr(attempt, 'reply', '') or '').strip()
    plan = ('fallback' if attempt.fallback else 'delegated' if not reply else
            'flagged' if any(getattr(attempt, flag, False) for flag in FLAGS) else 'sent')
    return {'plan': plan, 'reply': reply}


def summary(rows):
    """Counts only, per class."""
    out = {}
    for name in dict.fromkeys(row['class'] for row in rows):
        mine = [row for row in rows if row['class'] == name]
        out[name] = {'trials': len(mine), **dict(sorted(collections.Counter(row['plan'] for row in mine).items()))}
    return out


def replay(cases, ask, *, trials=1, workers=4):
    """``ask(case) -> one(...)``; a failed call is counted as ``error``, never as a pass."""
    jobs = [case for _ in range(trials) for case in cases]

    def run(case):
        try:
            result = ask(case)
        except Exception as exc:
            result = {'plan': 'error:' + type(exc).__name__, 'reply': ''}
        return {'id': case['id'], 'class': case['class'], **result}
    with concurrent.futures.ThreadPoolExecutor(workers) as pool:
        return list(pool.map(run, jobs))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--split', choices=('dev', 'heldout', 'heldout2', 'heldout3', 'all'), default='dev')
    parser.add_argument('--trials', type=int, default=1)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, help='default: one per trial plus 40')
    parser.add_argument('--texts', help='file for the synthetic replies')
    args = parser.parse_args(argv)
    version, cases = load_cases(args.split)
    planned = len(cases) * args.trials
    out = {'case_set': version, 'split': args.split, 'cases': len(cases), 'trials': args.trials, 'plan_calls': planned}
    if not args.judge_seed:
        print(json.dumps({**out, 'dry_run': True}, indent=2))
        return out
    from agentos_eval.commitment_judge_replay import SeedJudge
    judge = SeedJudge(args.judge_seed, max_calls=args.max_calls or planned + 40)
    try:
        from personal_agent.orchestrator import worker_catalogue
        service = judge.service
        catalogue = usable(worker_catalogue(service))

        def ask(case):
            with service.work_decision_scope(None, judge.cap):
                return one(orchestration(case, service.decision_judge, catalogue))
        out['question'] = question_digest(catalogue)
        rows = replay(cases, ask, trials=args.trials, workers=args.workers)
        out['summary'] = summary(rows)
        out['by_case'] = {case['id']: ' '.join(row['plan'] for row in rows if row['id'] == case['id']) for case in cases}
        out['calls'] = judge.cap.used
        out['judge'] = {k: judge.runtime.get(k) for k in ('transport', 'engine', 'requested_model', 'effort', 'cli_version')}
        out['judge']['observed_models'] = dict(collections.Counter(str(a.get('observed_model')) for a in judge.audit))
    finally:
        judge.close()
    if args.texts:
        Path(args.texts).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return out


if __name__ == '__main__':
    main()
