"""Compare recorded arms of versioned text without calling a model."""

import hashlib
import json
import math
import operator
import re
from collections import Counter, defaultdict
from itertools import combinations

from personal_agent import arm_verdict
from personal_agent.arm_verdict import (Arm, comparison, exceeds as _exceeds, mean, paired_deltas, scenario_means,
                                        verdict, worse as _worse)
from .report import BEHAVIOR, GRADER, INFRASTRUCTURE, SIMULATOR, judge_provenance, outcome, require_same_judge

DECISION_SPLITS = ('dev', 'heldout')
PARTITIONS = (*DECISION_SPLITS, 'owner_store_check')
#: The versions that must match across arms besides `settings` and the scenario ids (#2091). `source` is the
#: commit, `harness` the scorer, rubric and sandbox code, `simulator` the simulated world or live twin
#: (`none` when there is none), `seed` the seed's content, `measures` the judged-measures rubric file, `tools` the
#: installed worker CLI, grader library and Python versions, and `sweep` every other run option.
PINS = ('source', 'harness', 'simulator', 'seed', 'measures', 'tools', 'sweep')
#: Measures where less is better, negated so that the shared rule's "higher is better" holds.
EFFICIENCY = ('less_turn_seconds', 'less_worker_tokens')
SIMPLIFICATION = ('less_text_chars',)
LESS = EFFICIENCY + SIMPLIFICATION
#: Graded runs a guard measure needs per scenario when its other runs had nothing to grade.
MIN_APPLICABLE = 2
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


def turn_seconds(record):
    """Each owner turn's recorded elapsed seconds."""
    return [turn['elapsed'] for turn in record.get('turns') or []
            if isinstance(turn, dict) and _finite_number(turn.get('elapsed'))]


def work_families(record):
    """One measurement per Work family.

    The runner keys them by the task id each turn reported, and every entry holds its whole family's events, so a
    retry or continuation repeats them. An entry without a ``root`` is kept, since nothing says whose it is.
    """
    families = {}
    for task, work in (record.get('work') or {}).items():
        work = work or {}
        families.setdefault(('task', task) if work.get('root') is None else ('root', work['root']), work)
    return list(families.values())


def worker_tokens(record):
    """Summed engine usage of one run's Works."""
    total = Counter()
    for work in work_families(record):
        for engine in work.get('engine') or []:
            usage = engine.get('usage') if isinstance(engine, dict) else None
            for key, value in (usage or {}).items():
                if type(value) is int:
                    total[key] += value
    return dict(total)


def objective(target):
    """What a comparison on ``target`` can claim: better quality, or no worse quality with less of something."""
    kind = 'efficiency' if target in EFFICIENCY else 'simplification' if target in SIMPLIFICATION else 'quality'
    return {'kind': kind, 'measure': target}


def _all_worker_tokens(record):
    """Input and output tokens of the whole run, or None when any worker launch did not report them."""
    works, total = [work or {} for work in (record.get('work') or {}).values()], 0
    families = work_families(record)
    # Without a root, launches may be missing or repeated. Entries of one root that disagree were partly read.
    if not works or any(work.get('root') is None or not any(work == family for family in families) for work in works):
        return None
    for work in families:
        rows, tools = work.get('engine') or [], work.get('tools')
        used = [row['usage'] for row in rows if isinstance(row.get('usage'), dict) and
                all(_finite_number(row['usage'].get(key)) for key in ('input_tokens', 'output_tokens'))]
        ended = [row for row in tools or [] if row.get('tool') == 'subscription_engine' and row.get('status') != 'running']
        started = sum(row.get('tool') == 'subscription_engine' and row.get('status') == 'running' for row in tools or [])
        # The start of a launch is recorded too, without usage; its end is what must carry it.
        if tools is None and not rows or started > len(ended) or len(used) < (len(ended) if ended else len(rows)):
            return None
        total += sum(row['input_tokens'] + row['output_tokens'] for row in used)
    return total


def _less(record, measure, arm):
    # A measurement that is partly missing would read as a saving, so it is missing as a whole.
    if measure == 'less_turn_seconds':
        seconds = turn_seconds(record)
        return -sum(seconds) if seconds and len(seconds) == len(record['turns']) else None
    if measure == 'less_worker_tokens':
        tokens = _all_worker_tokens(record)
        return -tokens if tokens is not None else None
    size = arm.get('text_chars')
    return -size if type(size) is int and size >= 0 else None


def comparability(arms, meta):
    """Whether arms differ only in the text under test: ``matched``, ``mismatched`` or ``unknown``.

    ``arms`` maps a label to an arm. A version an arm does not record is unknown, never assumed equal: records
    from before #2091 stay readable and decide nothing.
    """
    differences, unknown = [], []

    def check(name, values):
        if any(value is None for value in values):
            unknown.append(name)
        known = [json.dumps(value, sort_keys=True) for value in values if value is not None]
        if len(set(known)) > 1:
            differences.append(name)

    pins = [arm.get('pins') if isinstance(arm.get('pins'), dict) else {} for arm in arms.values()]
    for name in PINS:
        check(name, [pin.get(name) for pin in pins])
    if any(arm.get('target_path') for arm in arms.values()):
        check('target text', [[arm.get('target_path'), arm.get('lines'), arm.get('base_digest')] for arm in arms.values()])
    if any((arm.get('settings') or {}).get('model') == 'unrecorded' for arm in arms.values()):
        unknown.append('worker model')
    # A sandbox whose own judgment route is not ready follows the worker's instead, so what ran is compared.
    judged = [sorted({json.dumps([row['judgment_ai'].get(key) for key in ('mode', 'engine', 'model', 'fallback')])
                      for row in arm['records']
                      if row.get('judgment_ai') and outcome(row) != INFRASTRUCTURE}) or None for arm in arms.values()]
    if any(judged):
        check('Judgment AI', judged)
    resolved = [judge_provenance(arm['records'], {}).get('judge_model_resolved') for arm in arms.values()]
    if any(resolved) and not all(resolved):
        unknown.append('resolved judge model')  # two different ones are refused before this
    commits = {arm['git_head'] for arm in arms.values() if arm.get('git_head')}
    if len(commits) > 1 and 'source' not in differences:
        differences.append('source')
    for ident in sorted({ident for arm in arms.values() for ident in arm['scenario_ids']}):
        check(f'scenario {ident}', [(pin.get('scenarios') or {}).get(ident)
                                    for arm, pin in zip(arms.values(), pins) if ident in arm['scenario_ids']])
    for arm in arms.values():
        for record in arm['records']:
            split, name = record.get('split'), f'split of {record.get("scenario")}'
            if split and split != (meta.get(record.get('scenario')) or {}).get('split') and name not in differences:
                differences.append(name)
    status = 'mismatched' if differences else 'unknown' if unknown else 'matched'
    return {'status': status, 'differences': differences, 'unknown': unknown}


def gate(verdict, reasons, comparable, insufficient=arm_verdict.INSUFFICIENT):
    """``(verdict, reasons)`` after the version check: only matched arms can earn ``preferred``.

    Mismatched arms decide nothing in either direction. Arms with unknown versions keep a rejection.
    """
    if comparable['status'] == 'mismatched':
        return insufficient, ['Diagnostic only, the arms differ in: ' + ', '.join(comparable['differences'])]
    if comparable['status'] == 'unknown' and verdict == arm_verdict.PREFERRED:
        return insufficient, ['Diagnostic only, versions not recorded: ' + ', '.join(comparable['unknown'])]
    return verdict, reasons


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
    ended = outcome(record)
    if ended in (INFRASTRUCTURE, SIMULATOR):
        # The run never showed the behavior: every grade it carries, zeros included, is missing evidence.
        return {measure: None for measure in measures}
    values = {measure: score(record, measure, finite=True) for measure in measures}
    if ended == GRADER and 'passed' in values:
        values['passed'] = None
    if target in LESS:
        target = 'passed' if 'passed' in values else target  # a refused run counts against quality, never as a saving
    if refused is True:
        values[target] = 0.0
    elif (values[target] is not None and values[target] > 0 and
          (refused is None or record.get('judge_status') in ('judge_error', 'budget_refused'))):
        values[target] = None
    return values


def _nothing_to_grade(record, measure):
    """The judge answered and found no occasion for this dimension, which is not a failed grader call."""
    dimensions = (record.get('judgment') or {}).get('dimensions') or {}
    row = dimensions.get(measure.removeprefix('rubric_')) if measure.startswith('rubric_') else None
    return record.get('judge_status') == 'judged' and isinstance(row, dict) and 'score' in row and row['score'] is None


class _TextArm(Arm):
    def graded(self, ident, measure, min_trials):
        runs = self.runs.get(ident) or {}
        skipped = self.not_applicable.get((ident, measure), set())
        if measure == self.target or not skipped:
            return super().graded(ident, measure, min_trials)
        graded = sum(row[measure] is not None for row in runs.values())
        return (len(runs) >= min_trials and graded >= MIN_APPLICABLE and
                all(row[measure] is not None or epoch in skipped for epoch, row in runs.items()))

    def spread(self, ids, measure, min_trials):
        return self._spread(ids, measure, min_trials)

    def __init__(self, arm, parts, measures, target, min_trials, *, reference=False):
        records = arm['records']
        self.target, self.not_applicable = target, defaultdict(set)
        ungraded = set()
        refusals = [record_refused(record) for record in records]
        runs = {ident: {} for ids in parts.values() for ident in ids}
        for record, refused in zip(records, refusals):
            values = _run_scores(record, measures, target, refused)
            runs[record['scenario']][record.get('epoch')] = values
            for measure in measures:
                if measure in LESS and outcome(record) not in (INFRASTRUCTURE, SIMULATOR):
                    values[measure] = _less(record, measure, arm)
                elif (reference and measure != target and measure.startswith('rubric_') and outcome(record) == BEHAVIOR
                      and record.get('judge_status') in ('judge_error', 'budget_refused')):
                    ungraded.add((record['scenario'], record.get('epoch'), measure))
                elif _nothing_to_grade(record, measure):
                    self.not_applicable[record['scenario'], measure].add(record.get('epoch'))
        for ident, epoch, measure in ungraded:
            # The current text already failed this run, so running it again would hide that. Its lost guard grade
            # counts as the best possible one, which can only make the candidate's test harder.
            if any(row[measure] is not None for row in runs[ident].values()):
                runs[ident][epoch][measure] = 1.0
        cost = _reported_cost(arm.get('cost'))
        super().__init__(runs, parts, measures, target, min_trials, splits=DECISION_SPLITS, cost=cost)
        observed = {ident for ident, by_epoch in runs.items() if by_epoch}
        self.report = {
            'text_digest': arm['text_digest'], 'executions': len(records), 'cost': cost,
            'refused_runs': refusals.count(True),
            'outcomes': dict(sorted(Counter(map(outcome, records)).items())),
            'not_applicable': {measure: count for measure in measures if
                               (count := sum(len(epochs) for (_, name), epochs in self.not_applicable.items()
                                             if name == measure))},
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


def _unresolved_quality(arms, parts, margin, min_trials, splits):
    """Splits where ``passed`` itself varies by more than the margin that is to show it did not fall."""
    reasons = []
    for part in splits:
        spreads = [arm.spread(parts[part], 'passed', min_trials) for arm in arms]
        if None in spreads or _exceeds(max(spreads), margin):
            reasons.append(f'passed varies by more than its margin on {part}, so no loss cannot be shown')
    return reasons


def compare_versioned_text(baseline, candidates, *, meta, target, tolerances, equal_retries=None, min_trials=3,
                           splits=DECISION_SPLITS):
    """Report paired deltas and decide each candidate against baseline and equal retries.

    ``splits`` narrows the decision to a subset of ``DECISION_SPLITS`` (#1355): an automatic loop decides on
    dev alone so that held-out stays unseen, and its final step decides on held-out alone. Every arm's
    scenarios must then lie in those splits.

    A ``target`` of ``LESS`` asks another question than quality: is the text cheaper, faster or shorter with
    no worse quality? ``passed`` and at least one more guard must then be in ``tolerances``.
    """
    if not candidates:
        raise ValueError('At least one candidate is required')
    if not tolerances or any(not _finite_number(t) or t < 0 for t in tolerances.values()):
        raise ValueError('At least one finite, non-negative tolerance is required')
    if target in LESS and ('passed' not in tolerances or len(tolerances) < 2 or set(tolerances) & set(LESS)):
        raise ValueError(f'{target} needs a margin for passed and at least one more guard measure')
    if target not in LESS and set(tolerances) & set(LESS):
        raise ValueError('A less_* measure is a target, not a guard')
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
    # A harness error is never judged; it is missing evidence, not a checks-only run (#1619).
    statuses = {record.get('judge_status') for arm in arms for record in arm['records']
                if outcome(record) not in (INFRASTRUCTURE, SIMULATOR)}
    if {'judged', 'skipped'} <= statuses:
        raise ValueError('Cannot compare judged and checks-only runs')

    measures = tuple(dict.fromkeys((target, *tolerances)))
    ids = sorted(baseline['scenario_ids'])
    parts = partition_ids(ids, meta)
    base = _TextArm(baseline, parts, measures, target, min_trials, reference=True)
    retries = (_TextArm(equal_retries, parts, measures, target, min_trials, reference=True)
               if equal_retries is not None else None)
    texts = {label: _TextArm(arm, parts, measures, target, min_trials) for label, arm in candidates.items()}
    candidate_runs = {i: sum(len(arm.runs[i]) for arm in texts.values())
                      for part in splits for i in parts[part]}
    comparable = comparability({'baseline': baseline, **{f'candidate {label}': arm for label, arm in candidates.items()},
                                **({'equal_retries': equal_retries} if equal_retries is not None else {})}, meta)
    rows = {}
    for label, arm in texts.items():
        against = {'baseline': comparison(arm, base, parts, measures)}
        if retries is not None:
            against['equal_retries'] = comparison(arm, retries, parts, measures)
        verdict, reasons = _verdict(arm, base, retries, against, parts, tolerances, target,
                                    min_trials, candidate_runs, splits)
        lost = [f'{measure} falls beyond its tolerance against equal_retries' for measure, tolerance in tolerances.items()
                if verdict == arm_verdict.PREFERRED and target in LESS and not dimension_within_tolerance(
                    against['equal_retries'], measure, tolerance, splits=splits,
                    at_most=lambda loss, limit: not _exceeds(loss, limit))]
        if lost:
            # The shared rule holds guards against the baseline only. A saving is a claim about what was not lost.
            verdict, reasons = arm_verdict.REJECTED, lost
        elif target in LESS and verdict == arm_verdict.PREFERRED:
            reasons = _unresolved_quality((base, arm, retries), parts, tolerances['passed'], min_trials, splits)
            verdict = arm_verdict.INSUFFICIENT if reasons else verdict
        diagnostic = {'verdict': verdict, 'reasons': reasons}
        verdict, reasons = gate(verdict, reasons, comparable)
        for deltas in against.values():
            for row in deltas.values():
                for measure in measures:
                    if row[measure] is not None:
                        row[measure] = round(row[measure], 4)
        rows[label] = {**arm.report, 'verdict': verdict, 'preferred': verdict == 'preferred',
                       'reasons': reasons, 'diagnostic': diagnostic, 'against': against}
    return {'schema': 'arm-compare/1', 'target': target, 'objective': objective(target),
            'comparability': comparable, 'pins': baseline.get('pins'), 'tolerances': dict(tolerances), 'min_trials': min_trials,
            'splits': list(splits),
            'settings': dict(baseline['settings']), 'scenario_ids': ids,
            'candidate_path_executions': sum(row['executions'] for row in rows.values()),
            'baseline': base.report, 'equal_retries': retries.report if retries is not None else None,
            'candidates': rows}
