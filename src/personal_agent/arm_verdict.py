"""#1601: the one adoption rule for a revised text, shared by the evals comparator and owner replay.

Adapt (C15): the Harness² adaptation (arXiv 2610.14224) that the evals comparator ``arm_compare``
(#1278) built - repeated epochs per scenario, the epoch spread as noise, an equal-retries control -
moved here unchanged so there is one rule.  ``arm_compare`` keeps record validation and reporting and
calls this module; owner replay (``owner_replay``) calls it with its own splits.

The rule, for a candidate arm against a baseline arm (and equal retries of the baseline):

* gaps (too few graded trials, unbalanced epochs, no applicable cases) are ``insufficient_evidence``;
* a measure that falls beyond its tolerance on any ``guard_splits`` split is ``rejected``;
* the target worse than noise (or, with zero noise, not better) on any ``improve_splits`` split
  against baseline or equal retries is ``rejected``;
* the target better than noise on every ``improve_splits`` split against both is ``preferred``;
* anything else (within noise, missing retries, missing cost where it is required) is
  ``insufficient_evidence``.

Evals pass the same splits for both roles.  Pure: no model, store or clock.
"""
import math
import operator

PREFERRED, REJECTED, INSUFFICIENT = 'preferred', 'rejected', 'insufficient_evidence'
#: Reason and arm labels the rule writes (its own text, never matched against anything).
NO_RETRIES = 'Equal retries are missing'
BASELINE, CANDIDATE, RETRIES = 'Baseline', 'Candidate', 'Equal retries'


def mean(values, *, digits=4):
    values = [v for v in values if v is not None]
    if not values:
        return None
    average = sum(values) / len(values)
    return round(average, digits) if digits is not None else average


def spread(values):
    """Largest minus smallest finite value, or None when there is none (the epoch noise)."""
    numbers = [v for v in values if type(v) in (int, float) and math.isfinite(v)]
    return max(numbers) - min(numbers) if numbers else None


def scenario_means(rows, measures, *, digits=4):
    """Aggregate per-run scores with one mean per scenario and measure."""
    return {ident: {measure: mean((row[measure] for row in runs), digits=digits)
                    for measure in measures}
            for ident, runs in rows.items()}


def paired_deltas(scores, other, parts, measures, *, digits=4):
    """Average the per-scenario differences for scenarios present in both arms."""
    result = {}
    for part, ids in parts.items():
        shared = [i for i in ids if i in scores and i in other]
        result[part] = {
            measure: mean((scores[i][measure] - other[i][measure] for i in shared
                           if None not in (scores[i][measure], other[i][measure])), digits=digits)
            for measure in measures
        } | {'cases': len(shared)}
    return result


def target_improves(parts, target, *, exceeds=operator.gt, splits):
    return all(parts[part][target] is not None and
               exceeds(parts[part][target], parts[part].get('noise', 0))
               for part in splits)


def dimension_within_tolerance(parts, measure, tolerance, *, at_most=operator.le, splits):
    return all(parts[part][measure] is not None and at_most(-parts[part][measure], tolerance)
               for part in splits)


def exceeds(value, limit):
    return value > limit and not math.isclose(value, limit, abs_tol=1e-12)


def worse(parts, target, splits):
    """Splits where the target is worse than noise, or, with zero noise, not strictly better."""
    return [part for part in splits
            if exceeds(-parts[part][target], parts[part]['noise'])
            or (parts[part]['noise'] == 0 and not exceeds(parts[part][target], 0))]


class Arm:
    """Graded runs of one arm: ``runs[scenario][epoch][measure]`` (None = ungraded), with spreads per split."""

    def __init__(self, runs, parts, measures, target, min_trials, *, splits, cost=None):
        self.runs = runs
        observed = {ident: by_epoch.values() for ident, by_epoch in runs.items() if by_epoch}
        # Keep the precision of the grades through the gate; callers round what they report.
        self.scores = scenario_means(observed, measures, digits=None)
        self.spreads = {part: self._spread(parts[part], target, min_trials) for part in splits}
        self.cost = cost

    def graded(self, ident, measure, min_trials):
        runs = self.runs.get(ident) or {}
        return len(runs) >= min_trials and all(row[measure] is not None for row in runs.values())

    def _spread(self, ids, target, min_trials):
        if not ids or not all(self.graded(i, target, min_trials) for i in ids):
            return None
        epochs = self.runs[ids[0]].keys()
        if any(self.runs[i].keys() != epochs for i in ids):
            return None
        return spread(mean((self.runs[i][epoch][target] for i in ids), digits=None) for epoch in epochs)


def applicable(arms, parts, tolerances, splits):
    return {part: {measure: [i for i in parts[part]
                             if any(arm.scores.get(i, {}).get(measure) is not None for arm in arms)]
                   for measure in tolerances}
            for part in splits}


def evidence_gaps(arm, found, min_trials, label):
    reasons = []
    for part, dimensions in found.items():
        if arm.spreads.get(part) is None:
            reasons.append(f'{label} has incomplete target grades or unbalanced epochs on {part}')
        for measure, ids in dimensions.items():
            if not ids:
                reasons.append(f'{measure} has no applicable scenarios on {part}')
            elif any(not arm.graded(i, measure, min_trials) for i in ids):
                reasons.append(f'{label} has incomplete {measure} grades on {part}')
    return reasons


def comparison(arm, other, parts, measures):
    """Paired deltas per split, each with the larger of the two arms' spreads as its noise."""
    deltas = paired_deltas(arm.scores, other.scores, parts, measures, digits=None)
    for part, row in deltas.items():
        spreads = (arm.spreads.get(part), other.spreads.get(part))
        row['noise'] = max(spreads) if None not in spreads else None
    return deltas


def _split_order(improve_splits, guard_splits):
    return tuple(dict.fromkeys((*improve_splits, *guard_splits)))


def verdict(arm, base, retries, against, parts, tolerances, target, min_trials, candidate_runs, *,
            improve_splits, guard_splits, cost_valid=None):
    """``(verdict, reasons)`` of candidate ``arm`` (see the module text).

    ``against`` holds ``comparison`` rows: ``baseline`` and, when ``retries`` exist, ``equal_retries``.
    ``candidate_runs`` maps each improve-split scenario to the candidate path executions it needs
    equal retries to cover.  ``cost_valid(cost)`` (evals) makes a valid reported cost a requirement;
    None skips the check (a subscription route reports no cost).
    """
    improve_splits, guard_splits = tuple(improve_splits), tuple(guard_splits)
    splits = _split_order(improve_splits, guard_splits)
    found = applicable((base, arm), parts, tolerances, splits)
    gaps = evidence_gaps(base, found, min_trials, BASELINE) + evidence_gaps(arm, found, min_trials, CANDIDATE)
    if gaps:
        return INSUFFICIENT, gaps
    baseline = against['baseline']
    regressions = [f'{measure} falls beyond its tolerance against baseline'
                   for measure, tolerance in tolerances.items()
                   if not dimension_within_tolerance(baseline, measure, tolerance, splits=guard_splits,
                                                     at_most=lambda loss, limit: not exceeds(loss, limit))]
    if regressions:
        return REJECTED, regressions

    if retries is None:
        retry_gaps = [NO_RETRIES]
    else:
        retry_found = applicable((base, arm, retries), parts, tolerances, splits)
        retry_gaps = (evidence_gaps(retries, retry_found, min_trials, RETRIES) +
                      evidence_gaps(arm, retry_found, min_trials, CANDIDATE))
    comparable = {'baseline': baseline}
    if not retry_gaps:
        comparable['equal_retries'] = against['equal_retries']
    worse_rows = [f'{target} does not improve against {label} on {part}'
                  for label, deltas in comparable.items() for part in worse(deltas, target, improve_splits)]
    if worse_rows:
        return REJECTED, worse_rows

    gaps = retry_gaps + [f'{target} is within noise against {label}' for label, deltas in comparable.items()
                         if not target_improves(deltas, target, exceeds=exceeds, splits=improve_splits)]
    if retries is not None and any(len(retries.runs.get(i) or {}) < count for i, count in candidate_runs.items()):
        gaps.append('Equal retries do not cover the candidate path executions per scenario')
    if cost_valid is not None:
        for label, current in zip((BASELINE, CANDIDATE, RETRIES), (base, arm, retries)):
            if current is not None and not cost_valid(current.cost):
                gaps.append(f'{label} has no valid reported cost')
    return (INSUFFICIENT, gaps) if gaps else (PREFERRED, [])


def room(base, parts, target, min_trials, splits):
    """``(True, None)`` when a candidate could still be shown better on every split, else ``(False, reason)``.

    The comparator's own gate (#1331, ``revise.check_room``): even a candidate scoring the maximum on
    every run gains only 1 minus the baseline mean, so a split at its maximum, or one whose spread is at
    least that gain, leaves nothing a comparison could show.
    """
    for part in splits:
        if base.spreads.get(part) is None:
            return False, f'incomplete_{part}'
        gain = 1.0 - mean((base.scores[i][target] for i in parts[part]), digits=None)
        if not exceeds(gain, 0.0):
            return False, f'no_room_on_{part}'
        if not exceeds(gain, base.spreads[part]):
            return False, f'no_detectable_gain_on_{part}'
    return True, None
