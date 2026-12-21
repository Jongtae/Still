"""Compare recorded arms whose worker route is part of what is compared (#1399); no model call.

`compare_versioned_text` refuses an arm whose runs used more than one model, because there a text revision must be
measured on one fixed route (#1296). A revision of the planner's route guidance changes the route itself, so its arms
are run unpinned and this module compares their outcome *and* time distributions instead. It reuses the arm format,
the per-run target scoring and the epoch-spread noise rule of `arm_compare`; only the time measure and the decision
rule (pre-registered in `evals/records/1399-route-choice/README.md`) are new.
"""

import math
import statistics
from collections import Counter, defaultdict

from .arm_compare import (DECISION_SPLITS, _DIGEST, _run_scores, _valid_cost, comparability, gate, record_refused, score,
                          turn_seconds, work_families, worker_tokens)
from .report import INFRASTRUCTURE, SIMULATOR, outcome
from .continuity import stats
from .report import judge_provenance, require_same_judge

TARGET = 'passed'
ROUTE_FIELDS = ('model', 'effort')


def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def _p90(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return values[min(len(values) - 1, math.ceil(0.9 * len(values)) - 1)]


def _round(value, digits=4):
    return round(value, digits) if isinstance(value, float) else value


def timeouts(record):
    return sum(1 for turn in record.get('turns') or [] if isinstance(turn, dict) and turn.get('timed_out'))


def work_seconds(record):
    """Per-Work seconds from Still's own `response_timing` finished event; unfinished Works are counted apart."""
    finished, unfinished = [], 0
    for work in work_families(record):
        totals = [row.get('total_ms') for row in (work.get('tools') or []) if isinstance(row, dict)
                  and row.get('tool') == 'response_timing' and row.get('stage') == 'finished'
                  and type(row.get('total_ms')) in (int, float)]
        if totals:
            finished.append(totals[-1] / 1000)
        else:
            unfinished += 1
    return finished, unfinished


def routes(record):
    """The (model, effort) pairs the run's Works recorded."""
    seen = []
    for work in work_families(record):
        for engine in work.get('engine') or []:
            if isinstance(engine, dict) and engine.get('model'):
                seen.append(f"{engine['model']}/{engine.get('effort') or '(default)'}")
    return seen


def _split_of(record, meta):
    row = meta.get(record.get('scenario')) or {}
    return 'owner_store_check' if row.get('source') == 'local' else row.get('split')


def measures(arm, meta, tolerances=()):
    """Descriptive per-split measures of one arm (the probe table)."""
    by_split = defaultdict(list)
    for record in arm['records']:
        by_split[_split_of(record, meta)].append(record)
    by_split['all'] = [r for part in DECISION_SPLITS for r in by_split.get(part, [])]
    result = {}
    for part, records in by_split.items():
        refusals = [record_refused(r) for r in records]
        passed = [_run_scores(r, (TARGET,), TARGET, refused)[TARGET] for r, refused in zip(records, refusals)]
        epochs = defaultdict(list)
        turn_epochs = defaultdict(list)
        for record, value in zip(records, passed):
            epochs[record.get('epoch')].append(value)
            turn_epochs[record.get('epoch')].extend(turn_seconds(record))
        turns = [s for r in records for s in turn_seconds(r)]
        works, unfinished = [], 0
        for record in records:
            finished, missing = work_seconds(record)
            works.extend(finished)
            unfinished += missing
        tokens = [worker_tokens(r) for r in records]
        row = {
            'runs': len(records),
            'pass': _mean(passed),
            'ungraded': sum(v is None for v in passed),
            'pass_epochs': {str(k): _round(_mean(v)) for k, v in sorted(epochs.items(), key=lambda kv: str(kv[0]))},
            'pass_spread': _round(stats(_mean(v) for v in epochs.values())['spread']),
            'turn_seconds_median': _round(_median(turns), 1), 'turn_seconds_p90': _round(_p90(turns), 1),
            'turn_median_spread': _round(stats(_median(v) for v in turn_epochs.values())['spread'], 1),
            'turns': len(turns), 'timeouts': sum(timeouts(r) for r in records),
            'work_seconds_median': _round(_median(works), 1), 'work_seconds_p90': _round(_p90(works), 1),
            'works_unfinished': unfinished,
            'tokens_median': {key: _median([t.get(key) for t in tokens if key in t])
                              for key in ('input_tokens', 'cached_input_tokens', 'output_tokens',
                                          'reasoning_output_tokens')},
            'routes': dict(Counter(route for r in records for route in routes(r))),
        }
        for measure in tolerances:
            values = [score(r, measure, finite=True) for r in records]
            row[measure] = _mean(values)
            row[f'{measure}_nulls'] = sum(v is None for v in values)
        result[part] = row
    return {part: result[part] for part in (*DECISION_SPLITS, 'owner_store_check', 'all') if part in result}


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def _validate(arm, baseline, meta, *, same_text):
    if not isinstance(arm, dict) or not isinstance(arm.get('text_digest'), str) or \
            not _DIGEST.fullmatch(arm['text_digest']):
        raise ValueError('An arm must have a sha256 text digest')
    if (arm['text_digest'] == baseline['text_digest']) != same_text:
        raise ValueError('Equal retries must use the baseline text' if same_text
                         else 'A candidate must revise the baseline text')
    fixed = {k: v for k, v in (arm.get('settings') or {}).items() if k not in ROUTE_FIELDS}
    if not fixed.get('worker') or fixed != {k: v for k, v in baseline['settings'].items() if k not in ROUTE_FIELDS}:
        raise ValueError('Arm settings other than the route (worker, judge, seed) differ from the baseline')
    ids = arm.get('scenario_ids')
    if not isinstance(ids, (list, tuple)) or not ids or set(ids) != set(baseline['scenario_ids']) or \
            len(set(ids)) != len(ids) or any(i not in meta for i in ids):
        raise ValueError('Arm scenario ids must be distinct, known and equal to the baseline')
    seen = set()
    for record in arm['records']:
        if record.get('scenario') not in ids:
            raise ValueError(f'Record scenario {record.get("scenario")!r} is outside the arm')
        if record.get('worker') != fixed['worker']:
            raise ValueError(f'Record worker for {record["scenario"]!r} differs from arm settings')
        if record.get('worker_pin'):
            raise ValueError('A pinned run does not measure route choice; run every arm unpinned')
        key = (record['scenario'], record.get('epoch'))
        if key in seen:
            raise ValueError(f'Duplicate (scenario, epoch) {key!r}')
        seen.add(key)


class _Arm:
    def __init__(self, arm, meta, tolerances):
        self.records = arm['records']
        self.cost = arm.get('cost')
        self.runs = defaultdict(dict)
        for record in self.records:
            refused = record_refused(record)
            values = _run_scores(record, (TARGET, *tolerances), TARGET, refused)
            # A run the harness lost says nothing about how long the product takes.
            values['_turns'] = [] if outcome(record) in (INFRASTRUCTURE, SIMULATOR) else turn_seconds(record)
            values['_timed'] = (outcome(record) in (INFRASTRUCTURE, SIMULATOR) or
                                len(values['_turns']) == len(record.get('turns') or []))
            values['_lost_grade'] = record.get('judge_status') in ('judge_error', 'budget_refused')
            self.runs[record['scenario']][record.get('epoch')] = values
        self.parts = {part: sorted(i for i in arm['scenario_ids'] if meta[i].get('source') != 'local'
                                   and meta[i]['split'] == part) for part in DECISION_SPLITS}

    def gaps(self, label, min_trials, tolerances):
        reasons = []
        for part, ids in self.parts.items():
            if not ids:
                reasons.append(f'{label} has no {part} scenario')
                continue
            epochs = self.runs[ids[0]].keys()
            if any(len(self.runs[i]) < min_trials for i in ids) or any(self.runs[i].keys() != epochs for i in ids):
                reasons.append(f'{label} has fewer than {min_trials} runs or unbalanced epochs on {part}')
            if any(row[TARGET] is None for i in ids for row in self.runs[i].values()):
                reasons.append(f'{label} has a missing {TARGET} grade on {part}')
        for part, ids in self.parts.items():
            reasons += [f'{label} has no graded {measure} on {part}' for measure in tolerances
                        if ids and self.dimension(part, measure) is None]
            if any(row.get(measure) is None and row['_lost_grade'] for i in ids for row in self.runs[i].values()
                   for measure in tolerances):
                reasons.append(f'{label} lost a guard grade on {part}')
        if not all(row['_timed'] for runs in self.runs.values() for row in runs.values()):
            reasons.append(f'{label} has a turn without a recorded time')
        if not any(row['_turns'] for runs in self.runs.values() for row in runs.values()):
            reasons.append(f'{label} has no recorded turn time')
        if not _valid_cost(self.cost):
            reasons.append(f'{label} has no valid reported cost')
        return reasons

    def _epochs(self, ids):
        return sorted({e for i in ids for e in self.runs[i]}, key=str)

    def pass_mean(self, part):
        return _mean(row[TARGET] for i in self.parts[part] for row in self.runs[i].values())

    def pass_spread(self, part):
        ids = self.parts[part]
        return stats(_mean(self.runs[i][e][TARGET] for i in ids if e in self.runs[i])
                     for e in self._epochs(ids))['spread']

    def dimension(self, part, measure):
        return _mean(row.get(measure) for i in self.parts[part] for row in self.runs[i].values())

    def _all_ids(self):
        return [i for part in DECISION_SPLITS for i in self.parts[part]]

    def turn_median(self):
        return _median(s for i in self._all_ids() for row in self.runs[i].values() for s in row['_turns'])

    def turn_spread(self):
        ids = self._all_ids()
        return stats(_median(s for i in ids if e in self.runs[i] for s in self.runs[i][e]['_turns'])
                     for e in self._epochs(ids))['spread']


def _diff(a, b):
    return a - b if None not in (a, b) else None


def _larger(a, b):
    return max(a, b) if None not in (a, b) else None


def _against(cand, other, tolerances):
    row = {'pass': {}, 'dimensions': {}}
    for part in DECISION_SPLITS:
        row['pass'][part] = {'delta': _round(_diff(cand.pass_mean(part), other.pass_mean(part))),
                             'noise': _round(_larger(cand.pass_spread(part), other.pass_spread(part)))}
        row['dimensions'][part] = {}
        for measure in tolerances:
            a, b = cand.dimension(part, measure), other.dimension(part, measure)
            row['dimensions'][part][measure] = _round(_diff(a, b))
    row['turn_seconds'] = {'faster_by': _round(_diff(other.turn_median(), cand.turn_median()), 1),
                           'noise': _round(_larger(cand.turn_spread(), other.turn_spread()), 1)}
    return row


def _beyond(value, noise):
    return value > noise and not math.isclose(value, noise, abs_tol=1e-9)


def _judge(row, tolerances):
    """Return (outcome, reasons) for one comparison: 'preferred', 'promising', 'neutral' or 'rejected'."""
    reasons = []
    for part, cell in row['pass'].items():
        if _beyond(-cell['delta'], cell['noise']):
            reasons.append(f'pass falls beyond noise on {part}')
    for part, dims in row['dimensions'].items():
        for measure, delta in dims.items():
            if delta is not None and _beyond(-delta, tolerances[measure]):
                reasons.append(f'{measure} falls beyond its tolerance on {part}')
    time = row['turn_seconds']
    gains = [part for part, cell in row['pass'].items() if _beyond(cell['delta'], cell['noise'])]
    faster = _beyond(time['faster_by'], time['noise'])
    slower = _beyond(-time['faster_by'], time['noise'])
    if slower and not gains:
        reasons.append('median turn time rises beyond noise without a pass gain')
    if reasons:
        return 'rejected', reasons
    if faster or (gains and not slower):
        return 'preferred', []
    if gains and slower:
        return 'neutral', ['pass rises but median turn time rises beyond noise too']
    if time['faster_by'] > 0 or any(cell['delta'] > 0 for cell in row['pass'].values()):
        return 'promising', ['the gain is within noise']
    return 'neutral', ['no gain in pass or time']


def compare_routes(baseline, candidates, *, meta, tolerances, equal_retries=None, min_trials=3):
    """Decide each candidate against the baseline and equal retries with the #1399 pre-registered rule."""
    if not candidates:
        raise ValueError('At least one candidate is required')
    if not tolerances or any(type(t) not in (int, float) or not math.isfinite(t) or t < 0
                             for t in tolerances.values()):
        raise ValueError('At least one finite, non-negative tolerance is required')
    if type(min_trials) is not int or min_trials < 2:
        raise ValueError('At least two trials per scenario are required')
    _validate(baseline, baseline, meta, same_text=True)
    for arm in candidates.values():
        _validate(arm, baseline, meta, same_text=False)
    if equal_retries is not None:
        _validate(equal_retries, baseline, meta, same_text=True)
    arms = [baseline, *candidates.values(), *([equal_retries] if equal_retries is not None else [])]
    judges = [judge_provenance(arm['records'], {'judge': arm['settings'].get('judge')}) for arm in arms]
    for i, first in enumerate(judges):
        for second in judges[i + 1:]:
            require_same_judge(first, second)

    base = _Arm(baseline, meta, tolerances)
    retries = _Arm(equal_retries, meta, tolerances) if equal_retries is not None else None
    cands = {label: _Arm(arm, meta, tolerances) for label, arm in candidates.items()}
    candidate_runs = Counter()
    for arm in cands.values():
        for ident, runs in arm.runs.items():
            candidate_runs[ident] += len(runs)
    comparable = comparability({'baseline': baseline, **{f'candidate {label}': arm for label, arm in candidates.items()},
                                **({'equal_retries': equal_retries} if equal_retries is not None else {})}, meta)
    rows = {}
    for label, cand in cands.items():
        gaps = base.gaps('Baseline', min_trials, tolerances) + cand.gaps('Candidate', min_trials, tolerances)
        if retries is None:
            gaps.append('Equal retries are missing')
        else:
            gaps += retries.gaps('Equal retries', min_trials, tolerances)
            if any(len(retries.runs[i]) < n for i, n in candidate_runs.items()):
                gaps.append('Equal retries do not cover the candidate runs per scenario')
        against = {'baseline': _against(cand, base, tolerances)}
        if retries is not None:
            against['equal_retries'] = _against(cand, retries, tolerances)
        if gaps:
            verdict, reasons = 'insufficient', gaps
        else:
            outcomes = {name: _judge(row, tolerances) for name, row in against.items()}
            kinds = {kind for kind, _ in outcomes.values()}
            reasons = [f'{name}: {reason}' for name, (_, rs) in outcomes.items() for reason in rs]
            if 'rejected' in kinds:
                verdict = 'rejected'
            elif kinds == {'preferred'}:
                verdict = 'preferred'
            elif kinds <= {'preferred', 'promising'}:
                verdict = 'promising'
            else:
                verdict = 'insufficient'
        diagnostic = {'verdict': verdict, 'reasons': reasons}
        verdict, reasons = gate(verdict, reasons, comparable, insufficient='insufficient')
        rows[label] = {'diagnostic': diagnostic, 'text_digest': candidates[label]['text_digest'], 'cost': candidates[label].get('cost'),
                       'verdict': verdict,
                       'preferred': verdict == 'preferred', 'reasons': reasons, 'against': against,
                       'measures': measures(candidates[label], meta, tolerances)}
    return {'schema': 'route-compare/1', 'target': TARGET, 'comparability': comparable,
            'pins': baseline.get('pins'), 'tolerances': dict(tolerances), 'min_trials': min_trials,
            'scenario_ids': sorted(baseline['scenario_ids']), 'settings': baseline['settings'],
            'baseline': {'text_digest': baseline['text_digest'], 'cost': baseline.get('cost'),
                         'measures': measures(baseline, meta, tolerances)},
            'equal_retries': ({'text_digest': equal_retries['text_digest'], 'cost': equal_retries.get('cost'),
                               'measures': measures(equal_retries, meta, tolerances)}
                              if equal_retries is not None else None),
            'candidates': rows}
