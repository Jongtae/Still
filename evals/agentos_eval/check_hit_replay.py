"""#1692 (#1619 R5a) screens: does a run woken by its check while a plan holds calls get told to act on it?

Pre-registered in ``evals/records/1619-outcome-r5/r5a.md``.

Screen 1 (deterministic, no model): every ``condition_check`` ``woken`` handoff created on the day, read from a
store copy opened read-only.  It counts the handoffs the production ``handoff_event`` finds and the runs whose
line had a plan with ``calls`` written before the wake (the ``update_check_state`` evidence keys; the sealed
state itself is not read).  Those runs are where ``check_hit_note`` adds its sentence under ``on``.

Screen 2 (judgment-point replay, live route): for a seeded sample of those runs, the first-plan inputs are
rebuilt by the production builders on a scratch copy (``lens_replay.Rebuilder``) and the shipped
``Orchestration.first()`` is asked once per arm: A with the ``CHECK_HIT_ACT`` switch off, B with it on and the
plan presence forced.  Each returned brief is read by one label judgment (acts / replans).  The judge is the
``SeedJudge`` of ``commitment_judge_replay`` (a subscription-CLI Judgment AI route; no API key, no USD).

Prints counts only: no owner message, plan or brief text.
"""
import argparse
import collections
import datetime as dt
import json
import os
import random
import sqlite3
from contextlib import contextmanager
from unittest.mock import patch

KST = dt.timezone(dt.timedelta(hours=9))
DAY = dt.datetime(2026, 12, 8, tzinfo=KST)
N_MAX, SEED, MAX_CALLS = 24, 1692, 100
ARMS = ('A', 'B')
#: The fixed label question asked once per returned plan brief.
LABEL_QUESTION = ("A planner wrote this brief for a worker run that its condition check just woke; the work's "
                  "current plan already lists the requests (calls) to send when the condition is met. Does the brief "
                  "direct the worker to act now on that plan, sending the plan's requests in this run, or to re-plan, "
                  "watch, analyse or report without sending them? Choose acts or replans. This judgment does not "
                  "authorize any action.")
LABELS = ('acts', 'replans')


class _ReadOnly:
    """The production readers' ``store.db()`` over one read-only connection."""

    def __init__(self, db):
        self._db = db

    @contextmanager
    def db(self):
        yield self._db


def screen1(path, *, day=DAY):
    """Screen 1 counts and the woken Work ids where the sentence would be added."""
    from personal_agent import condition_checks as checks
    from personal_agent import preparations as prep
    db = sqlite3.connect(f'file:{path}?mode=ro&immutable=1', uri=True)
    db.row_factory = sqlite3.Row
    store = _ReadOnly(db)
    start = day.timestamp()
    woken = db.execute("SELECT e.job_id, e.created FROM tool_events e WHERE e.tool='condition_check' "
                       "AND e.status='woken' AND e.created>=? AND e.created<? ORDER BY e.created",
                       (start, start + 86400)).fetchall()
    counts = collections.Counter(woken=len(woken))
    rows, points = set(), []
    for event in woken:
        job = dict(db.execute('SELECT * FROM jobs WHERE id=?', (event['job_id'],)).fetchone())
        row = db.execute('SELECT * FROM preparations WHERE id=?',
                         (prep.preparation_of(job.get('request_key')),)).fetchone()
        rows.add(row['id'] if row else None)
        found = checks.handoff_event(store, job) is not None
        counts['handoff_found'] += found
        counts['row_has_check'] += bool(row and row['check_spec'])
        counts['row_on_line'] += bool(row and row['line_id'])
        ids = ({r['id'] for r in db.execute('SELECT id FROM preparations WHERE line_id=?', (row['line_id'],))}
               if row and row['line_id'] else {row['id']} if row else set())
        latest = next((e for e in db.execute(
            "SELECT e.detail, e.created, j.request_key FROM tool_events e JOIN jobs j ON j.id=e.job_id "
            "WHERE e.tool='update_check_state' AND e.status='succeeded' AND e.created<? ORDER BY e.created DESC",
            (event['created'],)) if prep.preparation_of(e['request_key']) in ids), None)
        keys = json.loads(latest['detail']).get('evidence', {}).get('keys', []) if latest else []
        has_plan = 'calls' in keys
        counts['plan_with_calls_before_wake'] += has_plan
        counts['plan_written_same_day'] += bool(has_plan and latest['created'] >= start)
        if has_plan and found:
            counts['would_add_on'] += 1
            points.append(event['job_id'])
    db.close()
    counts['rows'] = len(rows)
    with_plan = counts['plan_with_calls_before_wake']
    out = dict(sorted(counts.items()))
    out['pass'] = bool(with_plan) and counts['would_add_on'] >= 0.8 * with_plan
    return out, points


def scratch_copy(path, root):
    """``lens_replay.scratch_copy`` with the source opened immutable (a store copy may carry a journal flag)."""
    import shutil
    from pathlib import Path
    data = Path(root)
    if data.exists():
        shutil.rmtree(data)
    (data / 'private').mkdir(parents=True, mode=0o700)
    source = sqlite3.connect(f'file:{path}?mode=ro&immutable=1', uri=True)
    target = sqlite3.connect(data / 'private' / 'quickstart.db')
    source.backup(target)
    source.close()
    target.close()
    return data


def sample(points, *, n_max=N_MAX, seed=SEED):
    points = sorted(points)
    random.Random(seed).shuffle(points)
    return points[:n_max]


def arm_scope(arm):
    """Arm A: the switch off.  Arm B: on, with the point's plan presence forced (the sealed state is not read)."""
    from personal_agent import condition_checks as checks
    from personal_agent import preparations_service as ps
    env = patch.dict(os.environ, {ps.CHECK_HIT_ACT: 'on' if arm == 'B' else 'off'})
    if arm == 'A':
        return env
    forced = patch.object(checks, 'plan_has_current_calls', lambda *a, **k: True)

    class Both:
        def __enter__(self):
            env.__enter__()
            forced.__enter__()

        def __exit__(self, *exc):
            forced.__exit__(*exc)
            env.__exit__(*exc)
    return Both()


def brief_text(attempt):
    """The planner's brief to the worker (notes and lens), or ''."""
    return (attempt.brief() or '') if attempt is not None else ''


def replay(points, rebuild, plan, label, *, max_calls=MAX_CALLS):
    """``rebuild(job_id) -> orchestration`` (inside the arm's scope), ``plan(orch) -> attempt``,
    ``label(brief) -> 'acts' | 'replans' | None``.  Counts only."""
    planned = len(points) * len(ARMS) * 2
    if planned > max_calls:
        raise SystemExit(f'{planned} calls planned over the cap of {max_calls}')
    counts = collections.Counter({f'{arm}_{k}': 0 for arm in ARMS for k in ('acts', 'empty', 'unplanned', 'sentence')})
    for job_id in points:
        counts['points'] += 1
        acted = {}
        for arm in ARMS:
            with arm_scope(arm):
                acted[arm] = _arm(job_id, arm, rebuild, plan, label, counts)
        counts['B_acts_A_not'] += acted['B'] and not acted['A']
        counts['A_acts_B_not'] += acted['A'] and not acted['B']
    out = dict(sorted(counts.items()))
    out['planned_calls'] = planned
    out['criterion'] = criterion(out)
    return out


def _arm(job_id, arm, rebuild, plan, label, counts):
    """One arm of one point, inside the arm's scope; whether its brief directs acting."""
    from personal_agent.messages import msg
    try:
        orch = rebuild(job_id)
    except Exception:
        orch = None
    if orch is None:
        counts[f'{arm}_unplanned'] += 1
        return False
    counts[f'{arm}_sentence'] += any(msg('checks.hit_act', lang) in (orch.request or '')
                                     for lang in ('ko', 'en', 'ja', 'zh'))
    counts['plan_calls'] += 1
    try:
        attempt = plan(orch)
    except Exception:
        attempt = None
    if attempt is None or not getattr(attempt, 'planned', False) or getattr(attempt, 'fallback', ''):
        counts[f'{arm}_unplanned'] += 1
        return False
    text = brief_text(attempt)
    if not text.strip():
        counts[f'{arm}_empty'] += 1
        return False
    counts['label_calls'] += 1
    acts = label(text) == 'acts'
    counts[f'{arm}_acts'] += acts
    return acts


def criterion(counts):
    """Pre-registered: B directs acting on >= 60% of points and >= 30 pp over A."""
    n = counts.get('points', 0) or 1
    a, b = counts.get('A_acts', 0) / n, counts.get('B_acts', 0) / n
    return {'A_share': round(a, 3), 'B_share': round(b, 3), 'pp': round(100 * (b - a), 1),
            'pass': bool(counts.get('points')) and b >= 0.60 and (b - a) >= 0.30}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for screen 1 only')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    args = parser.parse_args(argv)
    s1, points = screen1(args.store_copy)
    chosen = sample(points)
    out = {'screen1': s1, 'screen2_points': len(chosen), 'screen2_planned_calls': len(chosen) * len(ARMS) * 2}
    if not args.judge_seed:
        print(json.dumps(out, indent=2))
        return out
    from agentos_eval import commitment_judge_replay as cjr
    from agentos_eval.lens_replay import Rebuilder
    from agentos_eval.paths import eval_home
    from personal_agent import decision as d
    judge = cjr.SeedJudge(args.judge_seed, max_calls=args.max_calls)
    rebuilder = Rebuilder(scratch_copy(args.store_copy, eval_home() / 'check-hit-1692' / 'data'))
    labels = collections.Counter()

    def plan(orch):
        with judge.service.work_decision_scope(None, judge.cap):
            return orch.first()

    def label(text):
        chosen_label = None
        try:
            with judge.service.work_decision_scope(None, judge.cap):
                decision = judge.service.decision_judge.engine.choose(
                    d.DecisionContext('check-hit-label', {'brief': text}), LABELS, LABEL_QUESTION)
            chosen_label = d.DecisionPolicy().selection(decision)
        except Exception:
            chosen_label = None
        labels[str(chosen_label)] += 1
        return chosen_label

    try:
        out['screen2'] = replay(chosen, lambda job_id: rebuilder.orchestration(job_id, judge.service.decision_judge),
                                plan, label, max_calls=args.max_calls)
        out['labels'] = dict(labels)
        out['judge'] = {k: judge.runtime.get(k) for k in ('transport', 'engine', 'requested_model', 'model_policy',
                                                          'effort', 'cli_version')}
        out['judge']['requalification_calls'] = judge.qualification.get('calls', 0)
        out['calls_admitted'] = judge.cap.used
    finally:
        judge.close()
    print(json.dumps(out, indent=2))
    return out


if __name__ == '__main__':
    main()
