"""Judgment-point replay of frequent ``send`` runs: would the shipped notify judgment hold them? (#1619 R4a, #1688)

The screen pre-registered in ``evals/records/1619-outcome-r4/README.md`` (R4a). It reads a ``.backup`` copy of an
owner store (read-only) through ``commitment_metrics.load`` and ``commitment_outcome.classify`` and selects the
runs that reached the owner from rows that deliver every run (``send``: not ``when_needed``, not kept on the web)
and repeat every ``FREQUENT_SECONDS`` or less, in a group holding a row with payment standing
(``preparations.OWNER_STOOD``). Groups:

- ``no_new``: the run placed no effect (``api_dispatch`` observed), recorded no line decision and did not fail;
  sampled up to ``SAMPLE`` runs with at most ``PER_ROW`` per row, seeded;
- ``effect``: every such run that placed an effect.

Each selected run is judged once by the shipped ``ConversationJudgments.watch_notification_needed`` with the
inputs ``preparations_service.watch_judgment`` gives it: the row's goal, the run's stored result (redacted, cut
to ``WATCH_RESULT_CHARS``), the last result delivered before it on the same row (cut as ``record_notified``
stores it), the accepted offer, and the line's report promise from the brief version current at the run's time.
A ``no`` holds the run; ``yes`` notifies; anything else is unjudged.

Adapt: the harness of ``commitment_judge_replay`` (``SeedJudge``: the judgment on a sandbox copy of a seed whose
Judgment AI route is a subscription CLI; no API key, no USD). Prints counts only: no goal, message, result or
owner text.
"""
import argparse
import collections
import datetime as dt
import json

from personal_agent import preparations as prep

from agentos_eval import commitment_judge_replay as cjr
from agentos_eval import commitment_metrics as cm
from agentos_eval import commitment_outcome as co

KST = cm.KST
#: Round 4 (``1619-outcome-r4``): the 19:45 KST store copy, 40 no-new runs at most 10 per row, cap 60.
END = dt.datetime(2026, 12, 8, 19, 45, tzinfo=KST).timestamp()
DAYS = 14
FREQUENT_SECONDS = 15 * 60
SAMPLE, PER_ROW, SEED = 40, 10, 1619
MAX_CALLS = 60
#: ``AgentService.WATCH_RESULT_CHARS``: the result cut the shipped caller applies.
RESULT_CHARS = 3000


def sends_every_run(row):
    return row.get('delivery_mode') != prep.DELIVERY_WHEN_NEEDED and row.get('channel') != prep.CHANNEL_WEB


def frequent(row):
    return bool(row.get('every_seconds')) and row['every_seconds'] <= FREQUENT_SECONDS


def population(path, *, end=END, days=DAYS, immutable=False):
    """Delivered runs of frequent ``send`` rows in commanded groups, split into ``no_new`` and ``effect``."""
    loaded = cm.load(path, start=end - days * 86400, end=end, count_notified=True, immutable=immutable)
    rows, db = loaded['rows'], loaded['db']
    events = cjr._events(db, loaded['start'], loaded['end'])
    standing = lambda rid: (rows.get(rid) or {}).get('accepted_by') in prep.OWNER_STOOD  # #1617: commanded = owner-asked, not only payment-entrusted
    commanded = {r['group'] for r in loaded['runs'] if standing(r['row_id'])}
    no_new, effect, skipped = [], [], collections.Counter()
    for r in loaded['runs']:
        row = rows.get(r['row_id']) or {}
        if r['group'] not in commanded or not r['delivered'] or not sends_every_run(row) or not frequent(row):
            continue
        run_events = events.get(r['job_id'], [])
        if co.classify(run_events)['placed']:
            effect.append(r)
        elif any(e['tool'] == 'line_decision' for e in run_events):
            skipped['decision'] += 1
        elif r['failed']:
            skipped['failed'] += 1
        else:
            no_new.append(r)
    return {'loaded': loaded, 'no_new': no_new, 'effect': effect, 'skipped': dict(skipped)}


def previous_delivered(runs, run):
    """The last run of ``run``'s row delivered before it, or None."""
    earlier = [r for r in runs if r['row_id'] == run['row_id'] and r['delivered'] and r['created'] < run['created']]
    return max(earlier, key=lambda r: r['created']) if earlier else None


def reconstruct(db, run, row, runs, *, redact):
    """The ``watch_notification_needed`` inputs of ``run`` as ``watch_judgment`` builds them."""
    response = lambda job_id: str((db.execute('SELECT response FROM jobs WHERE id=?', (job_id,)).fetchone()
                                   or [''])[0] or '')
    result = redact(response(run['job_id']))
    if len(result) > RESULT_CHARS:
        result = result[:RESULT_CHARS] + ' [...]'
    before = previous_delivered(runs, run)
    last = prep.bounded_text(redact(response(before['job_id']))) if before else None
    brief = cjr.line_brief(db, row['line_id'], run['created']) if row.get('line_id') else {}
    return {'goal': row.get('goal_text') or '', 'result': result, 'last_notified': last,
            'offer': prep.accepted_offer(row) or None, 'report_promise': brief.get('report_promise') or None}


def verdict(outcome):
    return {'yes': 'notify', 'no': 'hold'}.get(outcome, 'unjudged')


def replay(path, judge, *, end=END, days=DAYS, n=SAMPLE, per_row=PER_ROW, seed=SEED, max_calls=MAX_CALLS,
           redact=None, exclude_seeds=(), judge_effects=True, immutable=False):
    """Judge each selected run once with ``judge(inputs) -> 'yes' | 'no' | other``; counts only.

    ``exclude_seeds`` leaves out the ``no_new`` runs an earlier round sampled with those seeds (same ``n`` and
    ``per_row``), so a later round draws a fresh sample (#1688 R6a excludes R4a's seed 1619). With
    ``judge_effects`` false the effect runs are counted but not judged: the design delivers them by code.
    """
    from agentos_eval.redaction import Redactor
    redact = redact or Redactor()
    pop = population(path, end=end, days=days, immutable=immutable)
    db, rows, runs = pop['loaded']['db'], pop['loaded']['rows'], pop['loaded']['runs']
    excluded = {r['job_id'] for s in exclude_seeds for r in cjr.sample(pop['no_new'], n=n, per_row=per_row, seed=s)}
    fresh = [r for r in pop['no_new'] if r['job_id'] not in excluded]
    groups = {'no_new': cjr.sample(fresh, n=n, per_row=per_row, seed=seed)}
    if judge_effects:
        groups['effect'] = pop['effect']
    planned = sum(len(g) for g in groups.values())
    if planned > max_calls:
        raise SystemExit(f'{planned} judge calls planned over the cap of {max_calls}')
    out = {'population': {'no_new': len(pop['no_new']), 'effect': len(pop['effect']), 'skipped': pop['skipped'],
                          'excluded': len(excluded)},
           'sampled_rows': len({r['row_id'] for r in groups['no_new']}), 'planned_calls': planned,
           'judge_calls': 0, 'groups': {}}
    for name, selected in groups.items():
        counts = collections.Counter({k: 0 for k in ('hold', 'notify', 'unjudged')})
        for run in selected:
            inputs = reconstruct(db, run, rows.get(run['row_id']) or {}, runs, redact=redact)
            counts['runs'] += 1
            counts['with_report_promise'] += bool(inputs['report_promise'])
            counts['with_last_delivered'] += inputs['last_notified'] is not None
            counts['with_offer'] += bool(inputs['offer'])
            counts['same_as_last'] += inputs['last_notified'] is not None and inputs['result'] == inputs['last_notified']
            out['judge_calls'] += 1
            try:
                counts[verdict(judge(inputs))] += 1
            except Exception:
                counts['unjudged'] += 1
        out['groups'][name] = dict(sorted(counts.items()))
    if not judge_effects:
        out['effect_forced_by_code'] = len(pop['effect'])
    out['criterion'] = criterion(out['groups'])
    return out


def criterion(groups):
    """The pre-registered preliminary pass: hold >= 60% of the no-new group; notify every effect run."""
    no_new, effect = groups.get('no_new', {}), groups.get('effect', {})
    held = no_new.get('hold', 0) / (no_new.get('runs', 0) or 1)
    told = effect.get('notify', 0) / (effect.get('runs', 0) or 1)
    checks = {'no_new_hold_share': round(held, 3), 'effect_notify_share': round(told, 3) if effect.get('runs') else None}
    checks['pass'] = bool(no_new.get('runs')) and held >= 0.60 and (not effect.get('runs') or told == 1.0)
    return checks


class NotifyJudge(cjr.SeedJudge):
    """The shipped ``watch_notification_needed`` on a sandbox copy of a subscription-CLI judgment seed."""

    def __call__(self, inputs):
        with self.service.work_decision_scope(None, self.cap):
            result = self.service.decision_judge.watch_notification_needed(
                inputs['goal'], inputs['result'], inputs['last_notified'], offer=inputs['offer'],
                report_promise=inputs['report_promise'])
        return getattr(result, 'outcome', None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('store_copy')
    parser.add_argument('--judge-seed', help='seed with a subscription-CLI Judgment AI route; omit for a dry run')
    parser.add_argument('--max-calls', type=int, default=MAX_CALLS)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--exclude-seed', type=int, action='append', default=[],
                        help='leave out the no-new runs an earlier round sampled with this seed')
    parser.add_argument('--no-effect-calls', action='store_true', help='count effect runs without judging them')
    parser.add_argument('--immutable', action='store_true', help='open the copy with immutable=1')
    parser.add_argument('--end', help=f'ISO end time (default {dt.datetime.fromtimestamp(END, KST).isoformat()})')
    args = parser.parse_args(argv)
    end = dt.datetime.fromisoformat(args.end).timestamp() if args.end else END
    opts = {'end': end, 'max_calls': args.max_calls, 'seed': args.seed, 'exclude_seeds': args.exclude_seed,
            'judge_effects': not args.no_effect_calls, 'immutable': args.immutable}
    if not args.judge_seed:
        out = replay(args.store_copy, lambda inputs: None, **opts)
        out['dry_run'] = True
        print(json.dumps(out, indent=2))
        return out
    judge = NotifyJudge(args.judge_seed, max_calls=args.max_calls)
    try:
        out = replay(args.store_copy, judge, **opts)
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
