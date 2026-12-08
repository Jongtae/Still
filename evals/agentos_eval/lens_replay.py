"""Judgment-point replay of the planner's professional lens: arm A (main) vs arm B (#1680 rule).

The screen pre-registered in ``evals/records/1680-lens/README.md``. It reads a ``.backup`` copy of an owner
store, selects owner-typed signal and control Works by the fixed patterns below, rebuilds each Work's first-plan
inputs through the production builders on a scratch copy of that store, and asks the shipped
``Orchestration.first()`` once per point per arm.  Arm A swaps the ``brief.lens`` paragraph back to its
``origin/main`` text; arm B is this checkout's planner prompt.  The returned lens is scored by the fixed rubric.

Adapt: the ``SeedJudge`` pattern of ``commitment_judge_replay`` (a sandbox copy of a seed whose Judgment AI
route is a subscription CLI, ``judgments.CallCap``) runs the plan call; no API key, no USD.  Prints counts only:
no owner message, reply or lens text.
"""
import argparse
import collections
import datetime as dt
import json
import random
import re
import shutil
import sqlite3
from pathlib import Path

KST = dt.timezone(dt.timedelta(hours=9))
END = dt.datetime(2026, 12, 8, 18, 15, tzinfo=KST).timestamp()
DAYS = 14
N_MAX, SEED, MAX_CALLS = 20, 1680, 80
ARMS = ('A', 'B')

SIGNAL = re.compile(r'왜|이유|근거|설명|무슨 ?뜻|의미|어떻게 생각|조언|추천|괜찮을까|맞(아|나|는지)|이해가|모르겠|why|reason|'
                    r'explain|advi[cs]e|should i|what do you think', re.I)
COMMAND = re.compile(r'해\s?줘|해\s?주세요|해라|하자|진행|실행|매수|매도|사\s?줘|팔아|주문|보내|예약|등록|설정|켜|꺼|바꿔|추가|삭제|'
                     r'만들어|정리해|시작|멈춰|중지')
ADVISE = re.compile(r'advis|wealth|private bank|\bpb\b|financial planner|counsel|consult|coach|tutor|teach|educat|'
                    r'explain|mentor|자산\s?관리|자문|상담|조언|설명', re.I)
EXECUTE = re.compile(r'trader|trading|execution|desk|operator|broker|assistant|secretary|booking|agent|engineer|'
                     r'developer|technician|purchas|buyer|concierge|coordinator|scheduler|비서|트레이더|실행', re.I)

#: The ``brief.lens`` paragraph as on origin/main (2757bbd2): arm A.
LENS_A = ("- brief.lens (#1459): the professional whose practice fits the owner's message - for example a personal "
          "assistant, an investment adviser, a travel planner or a researcher, or several when the message spans them - "
          "and in one or two sentences how that professional would read it and report to this owner: what matters, which "
          "numbers, risks and next steps belong in the answer and when to report them; \"\" only when no profession fits. "
          "It frames the content the worker reads and reports; it never adds work, changes the goal or grants any "
          "permission.")


def lens_paragraph(question):
    """The ``brief.lens`` line of a planner prompt."""
    return next(line for line in question.splitlines() if line.startswith('- brief.lens'))


def arm_question(question, arm):
    return question if arm == 'B' else question.replace(lens_paragraph(question), LENS_A)


def signal_pass(lens):
    return bool(ADVISE.search(lens or ''))


def control_pass(lens):
    lens = lens or ''
    return bool(lens.strip()) and (bool(EXECUTE.search(lens)) or not ADVISE.search(lens))


def select(path, *, end=END, days=DAYS, n_max=N_MAX, seed=SEED):
    """The signal and control Work ids (equal counts, seeded sample)."""
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    rows = db.execute("SELECT id, message, relation_kind, related_job_id, request_key FROM jobs WHERE owner_typed=1 "
                      "AND created>=? AND created<? ORDER BY id", (end - days * 86400, end)).fetchall()
    signal, control = [], []
    for r in rows:
        if str(r['request_key'] or '').startswith('preparation'):
            continue
        message = str(r['message'] or '')
        if r['relation_kind'] in ('reference', 'correction') and r['related_job_id']:
            earlier = db.execute('SELECT response FROM jobs WHERE id=?', (r['related_job_id'],)).fetchone()
            if earlier and str(earlier['response'] or '').strip() and (
                    r['relation_kind'] == 'correction' or SIGNAL.search(message)):
                signal.append(r['id'])
        elif r['relation_kind'] is None and not SIGNAL.search(message) and COMMAND.search(message):
            control.append(r['id'])
    n = min(len(signal), n_max)

    def take(ids):
        ids = sorted(ids)
        random.Random(seed).shuffle(ids)
        return ids[:n]
    db.close()
    return {'population': {'signal': len(signal), 'control': len(control)}, 'n': n,
            'groups': {'signal': take(signal), 'control': take(control)}}


def scratch_copy(path, root):
    """A writable copy of the store copy under ``root`` (sqlite backup); the source is opened read-only."""
    data = Path(root)
    if data.exists():
        shutil.rmtree(data)
    (data / 'private').mkdir(parents=True, mode=0o700)
    source = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    target = sqlite3.connect(data / 'private' / 'quickstart.db')
    source.backup(target)
    source.close()
    target.close()
    return data


class Rebuilder:
    """The first-plan ``Orchestration`` of a recorded Work, built by the production service over a scratch copy."""

    def __init__(self, data):
        from agentos_eval import judgments as j
        self.service = j.service_factory(data)

    def orchestration(self, job_id, judge):
        from personal_agent import preparations as prep
        s = self.service
        job = s.store.job(job_id)
        stored = s.history_for_models(s.preparation_history(job) if prep.preparation_of(job.get('request_key'))
                                      else s.store.history(through=job['id'])[-16:])
        document_jobs = set(s.store.config('file_workspace_document_jobs', []))
        recall = s.profile_recall_enabled(job)
        query, _ = s.recall_selector(job.get('message'), recall=recall)
        profile, items = s.profile_section(query, recall=recall, consume=False)
        sections = {'profile': profile, 'profile_items': items, 'current_context': s.current_context_text(job),
                    'prepared': s.prepared_text(job)}
        orch = s.work_orchestration(job, job.get('message') or '', list(stored), sections, None,
                                    document_jobs=document_jobs, can_ask_location=False)
        if orch is None:
            return None
        orch.judgments = judge
        orch.record = lambda status, detail: None
        return orch


#: Round 2 (``README-2.md``): the fixed label question asked once per returned non-empty lens.
LABEL_QUESTION = ("A plan names the professional practice whose standards frame the report a worker gives its owner. "
                  "Does the practice this lens names give a report that explains or advises (the reasons, the risk and "
                  "the fit to the owner's goals and situation, a recommendation), or one that executes or monitors "
                  "orders and tasks? Choose advises or executes. This judgment does not authorize any action.")
LABELS = ('advises', 'executes')


def label_scores(label):
    """Round 2 scorers over ``label(lens) -> 'advises' | 'executes' | None``; an empty lens is not labelled."""
    def labelled(lens):
        return label(lens) if (lens or '').strip() else None
    return {'signal': lambda lens: labelled(lens) == 'advises', 'control': lambda lens: labelled(lens) == 'executes'}


def replay(path, plan, *, rebuild, end=END, max_calls=MAX_CALLS, scores=None, label_calls=0):
    """``plan(orchestration, arm) -> attempt``; counts only.  ``scores`` maps a group to its scorer (round 1's
    lexical rubric by default); ``label_calls`` is the most extra calls each plan's scoring may add."""
    scores = scores or {'signal': signal_pass, 'control': control_pass}
    chosen = select(path, end=end)
    planned = 2 * len(ARMS) * chosen['n'] * (1 + label_calls)
    if planned > max_calls:
        raise SystemExit(f'{planned} plan calls planned over the cap of {max_calls}')
    out = {'population': chosen['population'], 'n': chosen['n'], 'planned_calls': planned, 'plan_calls': 0,
           'groups': {}}
    for name, ids in chosen['groups'].items():
        counts = collections.Counter({f'{arm}_{k}': 0 for arm in ARMS for k in ('pass', 'empty', 'unplanned')})
        score = scores[name]
        for job_id in ids:
            counts['points'] += 1
            lenses = {}
            for arm in ARMS:
                try:
                    orch = rebuild(job_id)
                except Exception:
                    orch = None
                if orch is None:
                    counts[f'{arm}_unplanned'] += 1
                    lenses[arm] = None
                    continue
                out['plan_calls'] += 1
                try:
                    attempt = plan(orch, arm)
                except Exception:
                    attempt = None
                if attempt is None or not getattr(attempt, 'planned', False) or getattr(attempt, 'fallback', ''):
                    counts[f'{arm}_unplanned'] += 1
                    lenses[arm] = None
                    continue
                lens = getattr(attempt, 'lens', '') or ''
                counts[f'{arm}_empty'] += not lens.strip()
                lenses[arm] = bool(score(lens))
                counts[f'{arm}_pass'] += lenses[arm]
                counts[f'{arm}_advise_lexical'] += bool(ADVISE.search(lens))
                counts[f'{arm}_execute_lexical'] += bool(EXECUTE.search(lens))
            a, b = (bool(lenses[arm]) for arm in ARMS)
            counts['B_pass_A_not'] += b and not a
            counts['A_pass_B_not'] += a and not b
        out['groups'][name] = dict(sorted(counts.items()))
    out['criterion'] = criterion(out['groups'])
    return out


def criterion(groups):
    """Pre-registered: B passes >= 60% of signal points and >= 30 pp over A; B passes >= 80% of controls."""
    sig, ctl = groups.get('signal', {}), groups.get('control', {})
    ns, nc = sig.get('points', 0) or 1, ctl.get('points', 0) or 1
    a, b, c = sig.get('A_pass', 0) / ns, sig.get('B_pass', 0) / ns, ctl.get('B_pass', 0) / nc
    checks = {'signal_A_share': round(a, 3), 'signal_B_share': round(b, 3), 'signal_pp': round(100 * (b - a), 1),
              'control_A_share': round(ctl.get('A_pass', 0) / nc, 3), 'control_B_share': round(c, 3)}
    checks['pass'] = bool(sig.get('points')) and b >= 0.60 and (b - a) >= 0.30 and c >= 0.80
    return checks


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    parser.add_argument('--label', action='store_true', help='round 2: read each lens with one label judgment')
    args = parser.parse_args(argv)
    if not args.judge_seed:
        out = select(args.store_copy)
        out = {'population': out['population'], 'n': out['n'], 'planned_calls': 2 * len(ARMS) * out['n'],
               'dry_run': True}
        print(json.dumps(out, indent=2))
        return out
    from agentos_eval import commitment_judge_replay as cjr
    from agentos_eval.paths import eval_home
    from personal_agent import orchestrator as o
    judge = cjr.SeedJudge(args.judge_seed, max_calls=args.max_calls)
    rebuilder = Rebuilder(scratch_copy(args.store_copy, eval_home() / 'lens-1680' / 'data'))
    shipped = o.QUESTION
    lens_paragraph(shipped)  # the shipped prompt carries the paragraph the arms swap

    def plan(orch, arm):
        o.QUESTION = arm_question(shipped, arm)
        try:
            with judge.service.work_decision_scope(None, judge.cap):
                return orch.first()
        finally:
            o.QUESTION = shipped

    from personal_agent import decision as d
    labels = collections.Counter()

    def label(lens):
        out_label = None
        try:
            with judge.service.work_decision_scope(None, judge.cap):
                decision = judge.service.decision_judge.engine.choose(
                    d.DecisionContext('lens-label', {'lens': lens}), LABELS, LABEL_QUESTION)
            out_label = d.DecisionPolicy().selection(decision)
        except Exception:
            out_label = None
        labels[str(out_label)] += 1
        return out_label

    try:
        out = replay(args.store_copy, plan, rebuild=lambda job_id: rebuilder.orchestration(
            job_id, judge.service.decision_judge), max_calls=args.max_calls,
            scores=label_scores(label) if args.label else None, label_calls=1 if args.label else 0)
        if args.label:
            out['labels'] = dict(labels)
        out['judge'] = {k: judge.runtime.get(k) for k in ('transport', 'engine', 'requested_model', 'model_policy',
                                                          'effort', 'cli_version')}
        out['judge']['observed_models'] = dict(collections.Counter(str(a.get('observed_model')) for a in judge.audit))
        out['judge']['requalification_calls'] = judge.qualification.get('calls', 0)
        out['plan_calls_admitted'] = judge.cap.used
    finally:
        judge.close()
    print(json.dumps(out, indent=2))
    return out


if __name__ == '__main__':
    main()
