"""Judgment-point replay of line runs: is a silent run judged ``reached`` with the line's task in view? (#1619 R1a/R2, #1667, #1676)

The screens pre-registered in ``evals/records/1619-outcome-r1/README.md`` (R1a: arms A, B) and
``evals/records/1619-outcome-r2/README.md`` (R2a, R2b: arms A, B, C). It reads a ``.backup`` copy of an
owner store (read-only), selects the able unattended runs (row ``accepted_by`` in
an owner root, or before #1704 its label: ``commitment_metrics.payment_standing``) of groups that hold such a row, through ``commitment_metrics.load`` and
``commitment_outcome.classify`` (the O5 definition), and asks the shipped ``goal_reached`` judgment once per
run per arm:

- arm A: the judgment input reconstructed from the store;
- arm B: arm A with the ``lines.judged_task`` fact of the row's line appended to the request, as #1667 does;
- arm C: arm B with the line's outcome fact (#1676, ``preparations.line_sent_text``): how many external changes
  the line was observed to hand off earlier that KST day before the run started, and when it last did (from the
  effect ledger rows written before the run started, so nothing later is read).

Groups: ``silent`` (no effect attempted, nothing delivered or notified, not failed, last evaluation
``reached``), sampled up to ``SAMPLE`` runs with at most ``PER_ROW`` per row, seeded; ``effect`` (every able
run that placed an effect, ``api_dispatch`` observed).

Reconstruction (what the store holds): the request is the run's job message (the effect mandate equals it
for a run that is its own chain root) followed by the shipped fallback run fact
(``preparations.run_fact`` + ``preparations.own_limits``); the row's own run record, the schedule fact, the
owner context, the conversation and the plan reading are not stored with the run and are left out. The
observations, failed steps and recorded effects come from the last evaluated attempt's ``tool_events``
through the production builder (``OrchestrationSteps.attempt_observations``) without page text; the answer is
the Work's stored response. The line's task is the brief version current at the run's time.

Adapt: the judgment harness (``judgments.load_still``/``service_factory``/``requalify_route``/``CallCap``) runs
the shipped ``ConversationJudgments.goal_reached`` on a sandbox copy of a seed whose Judgment AI route is a
subscription CLI (no API key, no USD). Prints counts only: no goal, message, result or owner text.
"""
import argparse
import collections
import datetime as dt
import json
import random
import sqlite3
from types import SimpleNamespace

from personal_agent import entrusted_lines as el
from personal_agent import preparations as prep
from personal_agent.messages import msg
from personal_agent.procedures import CURRENT, KEPT, ProcedureLibrary

from agentos_eval import commitment_metrics as cm
from agentos_eval import commitment_outcome as co

KST = cm.KST
#: Round 2 (``1619-outcome-r2``): the 17:20 KST store copy, 60 silent runs at most 15 per row, cap 225.
END = dt.datetime(2026, 12, 8, 17, 20, tzinfo=KST).timestamp()
DAYS = 14
SAMPLE, PER_ROW, SEED = 60, 15, 1619
MAX_CALLS = 225
ARMS = ('A', 'B', 'C')


def _events(db, start, end):
    events = collections.defaultdict(list)
    for e in cm._rows(db, 'SELECT id, job_id, tool, status, detail, created FROM tool_events '
                          'WHERE created>=? AND created<? ORDER BY id', start - 86400, end + 86400):
        events[e['job_id']].append(e)
    return events


def population(path, *, end=END, days=DAYS):
    """The able runs of effect-commanded groups, split into the ``silent`` and ``effect`` groups."""
    loaded = cm.load(path, start=end - days * 86400, end=end, count_notified=True)
    rows, db = loaded['rows'], loaded['db']
    events = _events(db, loaded['start'], loaded['end'])
    able = lambda rid: cm.payment_standing(rows.get(rid))
    commanded = {r['group'] for r in loaded['runs'] if able(r['row_id'])}
    silent, effect = [], []
    for r in loaded['runs']:
        if r['group'] not in commanded or not able(r['row_id']):
            continue
        f = co.classify(events.get(r['job_id'], []))
        if f['placed']:
            effect.append(r)
        if not f['attempted'] and not r['delivered'] and not r['failed'] and f['reached']:
            silent.append(r)
    return {'loaded': loaded, 'events': events, 'silent': silent, 'effect': effect}


def sample(runs, *, n=SAMPLE, per_row=PER_ROW, seed=SEED):
    """Up to ``n`` runs, at most ``per_row`` of one row, in a seeded random order."""
    order = sorted(runs, key=lambda r: r['job_id'])
    random.Random(seed).shuffle(order)
    taken, per = [], collections.Counter()
    for r in order:
        if len(taken) >= n:
            break
        if per[r['row_id']] < per_row:
            per[r['row_id']] += 1
            taken.append(r)
    return taken


def last_attempt(events):
    """The tool events of the last evaluated attempt: after its plan, before its evaluation."""
    evaluated = [i for i, e in enumerate(events) if e['tool'] == 'orchestrator' and e['status'] == 'evaluated']
    # A run with no recorded evaluation (judged on another path or not at all): its last attempt to the end.
    stop = evaluated[-1] if evaluated else len(events)
    planned = [i for i, e in enumerate(events[:stop]) if e['tool'] == 'orchestrator' and e['status'] == 'planned']
    begin = planned[-1] + 1 if planned else 0
    return (co._detail(events[stop]).get('outcome') if evaluated else None), events[begin:stop]


def line_task(db, line_id, at):
    """The task of ``line_id``'s brief version current at ``at`` (the current one when none is older), or ''."""
    return line_brief(db, line_id, at).get('task') or ''


def line_brief(db, line_id, at):
    """``line_id``'s brief version current at ``at`` (the current one when none is older), or {}."""
    db.row_factory = sqlite3.Row
    slot = el.slot(line_id)
    row = db.execute('SELECT * FROM procedure_versions WHERE slot=? AND state IN (?,?) AND saved<=? '
                     'ORDER BY saved DESC, version DESC LIMIT 1', (slot, CURRENT, KEPT, at)).fetchone()
    if row is None:
        row = db.execute('SELECT * FROM procedure_versions WHERE slot=? AND state=?', (slot, CURRENT)).fetchone()
    brief = el.decode(ProcedureLibrary._row(row)) if row is not None else None
    return brief or {}


def _observer():
    """The production observation builder over a store's rows, without a service instance."""
    from personal_agent.orchestration_steps import OrchestrationSteps
    from personal_agent.quickstart_service import AgentService
    host = SimpleNamespace(LOCAL_NON_TOOL_EVENTS=AgentService.LOCAL_NON_TOOL_EVENTS)
    steps = OrchestrationSteps(host)
    host.attempt_tool_rows = steps.attempt_tool_rows
    return lambda orchestration, rows: steps.attempt_observations(orchestration, rows)


def reconstruct(db, run, row, events, *, redact, observe=None):
    """The ``goal_reached`` inputs of ``run`` for arm A, the line fact for arm B and the recorded outcome."""
    from personal_agent import orchestrator as o
    observe = observe or _observer()
    job = db.execute('SELECT message, response FROM jobs WHERE id=?', (run['job_id'],)).fetchone()
    recorded, attempt = last_attempt(events)
    observations, failed_steps, effects, _summary = observe(SimpleNamespace(_redact=redact), attempt)
    request = str(job[0] or '') + '\n\n' + msg('preparations.run_fact') + '\n' + msg('preparations.own_limits')
    task = line_task(db, row['line_id'], run['created']) if row.get('line_id') else ''
    outcome, sent = '', (0, None)
    if row.get('line_id'):
        start = run['created']
        day = dt.datetime.fromtimestamp(start, KST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        sent = prep.line_sent_before(db, row['line_id'], start, day)
        outcome = prep.line_sent_text(*sent, row.get('timezone') or 'Asia/Seoul')
    delivery = ('decided_after_judgment' if row.get('delivery_mode') == prep.DELIVERY_WHEN_NEEDED else 'to_owner')
    inputs = {'request': request, 'observations': str(observations or 'none')[:o.OBSERVATION_CHARS],
              'failed_steps': str(failed_steps or '')[:o.FAILURE_CHARS],
              'answer': redact(job[1] or '')[:o.REPLY_CHARS], 'reply_delivery': delivery}
    if effects:
        # One call per run per arm: Still's second judgment on a denied recorded effect is not asked.
        inputs.update(recorded_effects=tuple(effects), may_rejudge=lambda: False)
    return {'inputs': inputs, 'fact': msg('lines.judged_task', task=task) if task else '', 'outcome': outcome,
            'sent': sent, 'recorded': recorded}


def arm_inputs(case, arm):
    """Arm A as reconstructed; B adds the line task; C adds the line task and the line's outcome fact."""
    inputs = dict(case['inputs'])
    if arm in ('B', 'C') and case['fact']:
        inputs['request'] += '\n' + case['fact']
    if arm == 'C' and case.get('outcome'):
        inputs['request'] += '\n' + case['outcome']
    return inputs


def verdict(outcome):
    return {'yes': 'reached', 'no': 'not_reached'}.get(outcome, 'unjudged')


def replay(path, judge, *, end=END, days=DAYS, n=SAMPLE, per_row=PER_ROW, seed=SEED, max_calls=MAX_CALLS,
           redact=None, observe=None, arms=ARMS):
    """Judge each selected run once per arm with ``judge(inputs) -> 'yes' | 'no' | other``; counts only."""
    from agentos_eval.redaction import Redactor
    redact = redact or Redactor()
    pop = population(path, end=end, days=days)
    db, rows = pop['loaded']['db'], pop['loaded']['rows']
    groups = {'silent': sample(pop['silent'], n=n, per_row=per_row, seed=seed), 'effect': pop['effect']}
    planned = sum(len(runs) for runs in groups.values()) * len(arms)
    if planned > max_calls:
        raise SystemExit(f'{planned} judge calls planned over the cap of {max_calls}')
    out = {'population': {'silent': len(pop['silent']), 'effect': len(pop['effect'])},
           'sampled_rows': len({r['row_id'] for r in groups['silent']}), 'planned_calls': planned,
           'judge_calls': 0, 'groups': {}}
    for name, runs in groups.items():
        counts = collections.Counter({f'{arm}_{v}': 0 for arm in arms for v in ('reached', 'not_reached', 'unjudged')})
        for run in runs:
            row = rows.get(run['row_id']) or {}
            case = reconstruct(db, run, row, pop['events'].get(run['job_id'], []), redact=redact, observe=observe)
            counts['runs'] += 1
            counts['with_line_task'] += bool(case['fact'])
            counts['with_sent_today'] += case['sent'][0] > 0
            counts['with_sent_before'] += case['sent'][1] is not None
            counts['recorded_' + str(case['recorded'])] += 1
            judged = {}
            for arm in arms:
                out['judge_calls'] += 1
                try:
                    judged[arm] = verdict(judge(arm_inputs(case, arm)))
                except Exception:
                    judged[arm] = 'unjudged'
                counts[f'{arm}_{judged[arm]}'] += 1
            counts['A_agrees_with_recorded'] += judged['A'] == case['recorded']
            counts['B_not_A_not_reached'] += judged['B'] == 'not_reached' and judged['A'] != 'not_reached'
            counts['A_not_B_not_reached'] += judged['A'] == 'not_reached' and judged['B'] != 'not_reached'
            if 'C' in judged:
                counts['C_not_B_not_reached'] += judged['C'] == 'not_reached' and judged['B'] != 'not_reached'
                counts['B_not_C_not_reached'] += judged['B'] == 'not_reached' and judged['C'] != 'not_reached'
        out['groups'][name] = dict(sorted(counts.items()))
    out['criterion'] = criterion(out['groups'])
    if 'C' in arms:
        out['criterion_c'] = criterion_c(out['groups'])
    return out


def criterion(groups):
    """The pre-registered preliminary pass: B judges >= 40% of the silent group not_reached and >= 25 pp more
    than A; on effect runs B adds at most one not_reached over A."""
    silent, effect = groups.get('silent', {}), groups.get('effect', {})
    n = silent.get('runs', 0) or 1
    a, b = silent.get('A_not_reached', 0) / n, silent.get('B_not_reached', 0) / n
    added = effect.get('B_not_reached', 0) - effect.get('A_not_reached', 0)
    checks = {'silent_B_share': round(b, 3), 'silent_A_share': round(a, 3), 'silent_pp': round(100 * (b - a), 1),
              'effect_added_not_reached': added}
    checks['pass'] = bool(silent.get('runs')) and b >= 0.40 and (b - a) >= 0.25 and added <= 1
    return checks


def criterion_c(groups):
    """R2b's pre-registered preliminary pass: C judges >= 50% of the silent group not_reached and >= 10 pp more
    than B; on effect runs C adds at most one not_reached over A."""
    silent, effect = groups.get('silent', {}), groups.get('effect', {})
    n = silent.get('runs', 0) or 1
    b, c = silent.get('B_not_reached', 0) / n, silent.get('C_not_reached', 0) / n
    added = effect.get('C_not_reached', 0) - effect.get('A_not_reached', 0)
    checks = {'silent_C_share': round(c, 3), 'silent_B_share': round(b, 3), 'silent_pp': round(100 * (c - b), 1),
              'effect_added_not_reached': added}
    checks['pass'] = bool(silent.get('runs')) and c >= 0.50 and round(c - b, 9) >= 0.10 and added <= 1
    return checks


class SeedJudge:
    """The shipped ``goal_reached`` on a sandbox copy of ``seed`` whose Judgment AI route is a subscription CLI."""

    def __init__(self, seed, *, max_calls=MAX_CALLS):
        from agentos_eval import judgments as j
        from agentos_eval.cli import resolve_seed
        from agentos_eval.paths import eval_home
        from agentos_eval.sandbox import Sandbox
        j.load_still()
        self.cap = j.CallCap(max_calls)
        self.sandbox = Sandbox(eval_home() / 'sandboxes', seed=resolve_seed(seed), src=j.still().src)
        self.service = j.service_factory(self.sandbox.prepare())
        self.audit = []
        original = self.service.record_decision

        def capture(record):
            original(record)
            self.audit.append({k: record.get(k) for k in ('engine', 'observed_model', 'requested_model', 'outcome')})

        self.service.record_decision = capture
        route = self.service.decision_routes.active() or {}
        if route.get('transport') != j.still().decision.ROUTE_SUBSCRIPTION_CLI:
            raise RuntimeError('the seed Judgment AI route is not a subscription CLI')
        self.qualification = j.requalify_route(self.service, self.cap)
        self.runtime = j.effective_runtime(self.service)['active']
        if not self.runtime.get('available'):
            raise RuntimeError('the seed Judgment AI route is not available')
        self.cap.used = 0  # the replay's own calls are capped from here

    def __call__(self, inputs):
        with self.service.work_decision_scope(None, self.cap):
            result = self.service.decision_judge.goal_reached(read_snapshot=None, **inputs)
        return getattr(result, 'outcome', None)

    def close(self):
        self.sandbox.stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    parser.add_argument('--end', help=f'ISO end time (default {dt.datetime.fromtimestamp(END, KST).isoformat()})')
    args = parser.parse_args(argv)
    end = dt.datetime.fromisoformat(args.end).timestamp() if args.end else END
    if not args.judge_seed:
        out = replay(args.store_copy, lambda inputs: None, end=end, max_calls=args.max_calls)
        out['dry_run'] = True
        print(json.dumps(out, indent=2))
        return out
    judge = SeedJudge(args.judge_seed, max_calls=args.max_calls)
    try:
        out = replay(args.store_copy, judge, end=end, max_calls=args.max_calls)
        out['judge'] = {k: judge.runtime.get(k) for k in ('transport', 'engine', 'requested_model', 'model_policy',
                                                          'effort', 'cli_version')}
        out['judge']['observed_models'] = dict(collections.Counter(str(a.get('observed_model')) for a in judge.audit))
        out['judge']['requalification_calls'] = judge.qualification.get('calls', 0)
        out['judge_calls_admitted'] = judge.cap.used
    finally:
        judge.close()
    print(json.dumps(out, indent=2))
    return out


if __name__ == '__main__':
    main()
