"""How much a judge varies on the same recorded responses, without running a worker again (#2091).

Adapt: Inspect scores an existing log again (`inspect score`); this repeats Still's own `scoring.score_run`
over the runs a sweep log already holds, so the prompt, parsing and rubric are the shipped ones. The result is
descriptive: it diagnoses the grader, scores no arm and never replaces a recorded grade.
"""
import math

from .report import GRADER, content_digest, outcome
from .scoring import score_run

SCHEMA = 'grader-variation/1'


def frozen_samples(samples):
    """The recorded ``{epoch, scenario, run}`` of every scored sample of a sweep log."""
    rows = []
    for sample in samples or ():
        meta = getattr(sample, 'metadata', None) or {}
        if isinstance(meta.get('scenario'), dict) and isinstance(meta.get('run'), dict):
            rows.append({'epoch': getattr(sample, 'epoch', None), 'scenario': meta['scenario'], 'run': meta['run']})
    if not rows:
        raise ValueError('The log holds no recorded run to grade again')
    return rows


def _grade(value):
    return None if value is None or isinstance(value, float) and math.isnan(value) else value


async def check(frozen, *, judge, times, generate, budget, redact, rubric=None):
    """Grade every frozen response ``times`` times and report agreement per dimension."""
    if type(times) is not int or times < 2:
        raise ValueError('Grader variation needs at least two grades per response')
    rows, failed, ungradable = [], 0, 0
    for item in frozen:
        grades, lost, not_applicable = {}, 0, {}
        for _ in range(times):
            value, meta = await score_run(item['scenario'], item['run'], judge, budget, redact, generate, rubric)
            if meta['judge_status'] == 'skipped':
                break  # the harness lost this run, so the judge was never asked
            if meta['judge_status'] != 'judged' or outcome({**meta, 'value': value}) == GRADER:
                lost += 1
                continue
            grades.setdefault('passed', []).append(value['passed'])
            for name, row in meta['judgment']['dimensions'].items():
                if row['score'] is None:
                    not_applicable[name] = not_applicable.get(name, 0) + 1
                else:
                    grades.setdefault(f'rubric_{name}', []).append(_grade(value[f'rubric_{name}']))
        if meta['judge_status'] == 'skipped':
            ungradable += 1
            continue
        failed += lost
        rows.append({'scenario': item['scenario']['id'], 'epoch': item['epoch'], 'grades': grades,
                     'not_applicable': not_applicable, 'failed_calls': lost})
    measures = {}
    for name in sorted({name for row in rows for name in row['grades']}):
        repeated = [row['grades'][name] for row in rows if len(row['grades'].get(name) or ()) > 1]
        dimension = name.removeprefix('rubric_')
        measures[name] = {
            'responses': len(repeated),
            'unstable': sum(len(set(values)) > 1 for values in repeated),
            'largest_spread': max((max(values) - min(values) for values in repeated), default=None),
            # Graded once and "nothing to assess" another time is variation too, though no spread shows it.
            'applicability_flips': sum(bool(row['grades'].get(name)) and dimension in row['not_applicable'] for row in rows)}
    return {'schema': SCHEMA, 'judge': judge, 'times': times, 'responses': len(rows), 'frozen': content_digest(frozen),
            'worker_runs': 0, 'failed_calls': failed, 'ungradable': ungradable, 'measures': measures, 'rows': rows}
