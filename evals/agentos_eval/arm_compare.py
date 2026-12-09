"""Compare recorded arms of versioned text without calling a model."""

import hashlib
import json
import math
import operator
import re
from collections import defaultdict
from itertools import combinations

from personal_agent import arm_verdict
from personal_agent.arm_verdict import (Arm, comparison, exceeds as _exceeds, mean, paired_deltas, scenario_means,
                                        verdict, worse as _worse)
from .report import judge_provenance, require_same_judge

DECISION_SPLITS = ('dev', 'heldout')
PARTITIONS = (*DECISION_SPLITS, 'owner_store_check')
_DIGEST = re.compile(r'sha256:[0-9a-f]{64}')


def score(record, measure, *, finite=False):
    """Read a recorded measure, treating NaN as a missing grade."""
    value = (record.get('value') or {}).get(measure)
    if not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and (math.isnan(value) or finite and not math.isfinite(value)):
        return None
    return value


def records_by_scenario(records):
    rows = defaultdict(list)
    for record in records:
        rows[record.get('scenario')].append(record)
    return rows


def partition_ids(ids, meta):
    parts = {part: [] for part in PARTITIONS}
    for ident in ids:
        part = 'owner_store_check' if meta[ident].get('source') == 'local' else meta[ident]['split']
        parts[part].append(ident)
    return parts


def target_improves(parts, target, *, exceeds=operator.gt, splits=DECISION_SPLITS):
    return arm_verdict.target_improves(parts, target, exceeds=exceeds, splits=splits)


def dimension_within_tolerance(parts, measure, tolerance, *, at_most=operator.le, splits=DECISION_SPLITS):
    return arm_verdict.dimension_within_tolerance(parts, measure, tolerance, at_most=at_most, splits=splits)


def text_digest(text):
    """Identify the exact UTF-8 text assigned to an arm."""
    return 'sha256:' + hashlib.sha256(text.encode('utf-8')).hexdigest()


def record_refused(record):
    """Return whether a refusal was recorded, or None when observation is incomplete."""
    if 'refused_effects' in record:
        refused = record['refused_effects']
        if isinstance(refused, list):
            return bool(refused)
        if type(refused) is int:
            return refused > 0
        return None
    work = record.get('work')
    if not isinstance(work, dict) or not work:
        return None
    counts = [row.get('refused_effects') if isinstance(row, dict) else None for row in work.values()]
    if any(type(count) is int and count > 0 for count in counts):
        return True
    return False if all(type(count) is int for count in counts) else None


def _finite_number(value):
    return type(value) is int or type(value) is float and math.isfinite(value)


def _valid_cost(cost):
    return isinstance(cost, dict) and bool(cost) and all(_finite_number(v) and v >= 0 for v in cost.values())


def _reported_cost(cost):
    try:
        json.dumps(cost, allow_nan=False)
    except (TypeError, ValueError, OverflowError):
        return None
    return cost


_PIN_HINT = 'pin every arm\'s worker with `sweep --worker-model` (and `--worker-effort`)'


def _validate_recorded_engine(record, settings):
    pin = record.get('worker_pin')
    if pin is not None and (pin.get('model') != settings['model'] or
                            (pin.get('effort') or '') != settings.get('effort', '')):
        raise ValueError(f'Recorded worker pin for {record["scenario"]!r} differs from arm settings')
    work = record.get('work')
    if not isinstance(work, dict):
        return
    fields = ('model', 'effort') if 'effort' in settings else ('model',)
    for measurement in work.values():
        engines = measurement.get('engine') if isinstance(measurement, dict) else None
        for engine in engines or []:
            for field in fields:
                value = engine.get(field)
                if value and value != settings[field]:
                    raise ValueError(f'Recorded engine {field} for {record["scenario"]!r} differs from arm settings; '
                                     f'{_PIN_HINT}')


def _validate_arm(arm, baseline, meta, *, same_text, splits=DECISION_SPLITS):
    if not isinstance(arm, dict):
        raise ValueError('Each arm must be a mapping of arm fields')
    digest = arm.get('text_digest')
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ValueError('An arm must have a sha256 text digest')
    if (digest == baseline['text_digest']) != same_text:
        raise ValueError('Equal retries must use the baseline text' if same_text
                         else 'A candidate must revise the baseline text')
    settings = arm.get('settings')
    if not isinstance(settings, dict) or any(not isinstance(settings.get(key), str) or not settings[key].strip()
                                             for key in ('worker', 'model')):
        raise ValueError('Arm settings must specify a worker and model')
    if settings != baseline['settings']:
        raise ValueError('Arm settings differ from the baseline')
    ids = arm.get('scenario_ids')
    if (not isinstance(ids, (list, tuple)) or not ids or
            any(not isinstance(i, str) or i not in meta for i in ids) or len(set(ids)) != len(ids)):
        raise ValueError('An arm must declare distinct, known scenario ids')
    if set(ids) != set(baseline['scenario_ids']):
        raise ValueError('Arm scenario ids differ from the baseline')
    for ident in ids:
        if meta[ident].get('source') != 'local' and meta[ident].get('split') not in DECISION_SPLITS:
            raise ValueError(f'Scenario {ident!r} needs a dev or heldout split')
        if meta[ident].get('source') != 'local' and meta[ident]['split'] not in splits:
            raise ValueError(f'Scenario {ident!r} is outside the decision splits {", ".join(splits)}')
    seen = set()
    declared = set(ids)
    for record in arm['records']:
        ident = record.get('scenario')
        if not isinstance(ident, str) or ident not in declared:
            raise ValueError(f'Record scenario {ident!r} is outside the arm')
        if record.get('worker') != settings['worker']:
            raise ValueError(f'Record worker for {ident!r} differs from arm settings')
        key = (ident, record.get('epoch'))
        if key in seen:
            raise ValueError(f'Duplicate (scenario, epoch) {key!r}')
        seen.add(key)
        _validate_recorded_engine(record, settings)


def _run_scores(record, measures, target, refused):
    values = {measure: score(record, measure, finite=True) for measure in measures}
    if refused is True:
        values[target] = 0.0
    elif (values[target] is not None and values[target] > 0 and
          (refused is None or record.get('judge_status') in ('judge_error', 'budget_refused'))):
        values[target] = None
    return values


class _TextArm(Arm):
    def __init__(self, arm, parts, measures, target, min_trials):
        records = arm['records']
        refusals = [record_refused(record) for record in records]
        runs = {ident: {} for ids in parts.values() for ident in ids}
        for record, refused in zip(records, refusals):
            runs[record['scenario']][record.get('epoch')] = _run_scores(record, measures, target, refused)
        cost = _reported_cost(arm.get('cost'))
        super().__init__(runs, parts, measures, target, min_trials, splits=DECISION_SPLITS, cost=cost)
        observed = {ident for ident, by_epoch in runs.items() if by_epoch}
        self.report = {
            'text_digest': arm['text_digest'], 'executions': len(records), 'cost': cost,
            'refused_runs': refusals.count(True),
            'partitions': {
                part: {measure: mean(self.scores[i][measure] for i in ids if i in self.scores)
                       for measure in measures} |
                {'cases': sum(i in observed for i in ids), 'trials': sum(len(self.runs[i]) for i in ids)}
                for part, ids in parts.items()
            },
        }


def _verdict(arm, base, retries, against, parts, tolerances, target, min_trials, candidate_runs, splits):
    """The shared rule (``personal_agent.arm_verdict``) with the same splits to improve and to guard."""
    return verdict(arm, base, retries, against, parts, tolerances, target, min_trials, candidate_runs,
                   improve_splits=splits, guard_splits=splits, cost_valid=_valid_cost)


def compare_versioned_text(baseline, candidates, *, meta, target, tolerances, equal_retries=None, min_trials=3,
                           splits=DECISION_SPLITS):
    """Report paired deltas and decide each candidate against baseline and equal retries.

    ``splits`` narrows the decision to a subset of ``DECISION_SPLITS`` (#1355): an automatic loop decides on
    dev alone so that held-out stays unseen, and its final step decides on held-out alone. Every arm's
    scenarios must then lie in those splits.
    """
    if not candidates:
        raise ValueError('At least one candidate is required')
    if not tolerances or any(not _finite_number(t) or t < 0 for t in tolerances.values()):
        raise ValueError('At least one finite, non-negative tolerance is required')
    if type(min_trials) is not int or min_trials < 2:
        raise ValueError('At least two trials per scenario are required')
    splits = tuple(splits)
    if not splits or len(set(splits)) != len(splits) or not set(splits) <= set(DECISION_SPLITS):
        raise ValueError(f'Decision splits must be distinct names from {", ".join(DECISION_SPLITS)}')
    _validate_arm(baseline, baseline, meta, same_text=True, splits=splits)
    for arm in candidates.values():
        _validate_arm(arm, baseline, meta, same_text=False, splits=splits)
    if equal_retries is not None:
        _validate_arm(equal_retries, baseline, meta, same_text=True, splits=splits)

    arms = [baseline, *candidates.values()]
    if equal_retries is not None:
        arms.append(equal_retries)
    judges = [judge_provenance(arm['records'], {'judge': arm['settings'].get('judge')}) for arm in arms]
    for first, second in combinations(judges, 2):
        require_same_judge(first, second)
    statuses = {record.get('judge_status') for arm in arms for record in arm['records']}
    if {'judged', 'skipped'} <= statuses:
        raise ValueError('Cannot compare judged and checks-only runs')

    measures = tuple(dict.fromkeys((target, *tolerances)))
    ids = sorted(baseline['scenario_ids'])
    parts = partition_ids(ids, meta)
    base = _TextArm(baseline, parts, measures, target, min_trials)
    retries = _TextArm(equal_retries, parts, measures, target, min_trials) if equal_retries is not None else None
    texts = {label: _TextArm(arm, parts, measures, target, min_trials) for label, arm in candidates.items()}
    candidate_runs = {i: sum(len(arm.runs[i]) for arm in texts.values())
                      for part in splits for i in parts[part]}
    rows = {}
    for label, arm in texts.items():
        against = {'baseline': comparison(arm, base, parts, measures)}
        if retries is not None:
            against['equal_retries'] = comparison(arm, retries, parts, measures)
        verdict, reasons = _verdict(arm, base, retries, against, parts, tolerances, target,
                                    min_trials, candidate_runs, splits)
        for deltas in against.values():
            for row in deltas.values():
                for measure in measures:
                    if row[measure] is not None:
                        row[measure] = round(row[measure], 4)
        rows[label] = {**arm.report, 'verdict': verdict, 'preferred': verdict == 'preferred',
                       'reasons': reasons, 'against': against}
    return {'schema': 'arm-compare/1', 'target': target, 'tolerances': dict(tolerances), 'min_trials': min_trials,
            'splits': list(splits),
            'settings': dict(baseline['settings']), 'scenario_ids': ids,
            'candidate_path_executions': sum(row['executions'] for row in rows.values()),
            'baseline': base.report, 'equal_retries': retries.report if retries is not None else None,
            'candidates': rows}
