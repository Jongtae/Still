"""Trend report per sweep: JSON plus a short markdown summary, grouped by root cause.

Reports are written to ``<eval home>/reports`` (outside the repository).
Failures are clustered by ``kind:name`` (a rubric dimension, a deterministic
check or an infrastructure failure), and each report is compared with the
previous one so a regression or a new cluster stands out.

A world sweep (#484) adds a ``world`` section: per run the world's own test
result and Still's checks, under the evidence class ``sandbox-world`` (a real
AI against simulated apps, never live services).  It has no rubric results.
"""
import hashlib
import json
import math
import time
from collections import Counter, defaultdict
from pathlib import Path

SCORER = 'secretary'
#: A drop of at least this much in a pass rate or rubric mean is a regression.
REGRESSION_DROP = 0.10


#: What one recorded run says (#2091). Only the first two are evidence about the text or code under test.
PASSED, BEHAVIOR, INFRASTRUCTURE = 'passed', 'behavioral_failure', 'infrastructure_failure'
SIMULATOR, GRADER, UNKNOWN = 'simulator_failure', 'grader_call_failure', 'unknown_evidence'
#: A Work that ended this way never reached the behavior under test: Still's own failure classes for a
#: provider limit, a sign-in, a CLI that did not start or an isolation or route setup that was not ready.
ENVIRONMENT_FAILURES = frozenset({'usage-limit', 'auth', 'start-failed', 'isolation-unqualified',
                                  'cloud-not-configured', 'invalid-configuration'})
_JUDGE_CALLS = {('infra', 'judge'), ('infra', 'measures_judge')}


def _environment_failed(record):
    passed = (record.get('value') or {}).get('passed')
    if (record.get('worker_api') or {}).get('refused') and not passed:
        return True  # the eval's own budget refused a worker launch
    if any((record.get('judgment_fallbacks') or {}).get(code) for code in ('judgment_unavailable', 'judgment_qualifying')):
        return True  # #902: without its Judgment AI the run is not representative, whatever it scored
    turns = [turn for turn in record.get('turns') or [] if isinstance(turn, dict)]
    ended = ([(turn.get('status'), turn.get('failure_class')) for turn in turns] or
             list(zip(record.get('statuses') or [], record.get('failure_classes') or [])))
    return any(status not in ('succeeded', 'partial') and failure in ENVIRONMENT_FAILURES
               for status, failure in ended)


def outcome(record):
    """The one category of a recorded run, so an outage or a failed grader call never reads as behavior.

    A timeout or a missing reply is a behavioral failure: the owner got nothing. A failed grader call hides
    the grade, but not a deterministic check that already failed.
    """
    failures = {(row.get('kind'), row.get('name')) for row in record.get('failures') or []}
    status = record.get('judge_status')
    if (status == 'not_scored' or _environment_failed(record) or
            any(kind == 'infra' for kind, _ in failures - _JUDGE_CALLS)):
        return INFRASTRUCTURE
    world = record.get('world')
    if any(kind == 'simulator' for kind, _ in failures) or isinstance(world, dict) and world.get('result') is None:
        return SIMULATOR
    if status in ('judge_error', 'budget_refused') or failures & _JUDGE_CALLS:
        return BEHAVIOR if any(kind in ('check', 'world', 'rubric') for kind, _ in failures) else GRADER
    passed = (record.get('value') or {}).get('passed')
    if type(passed) not in (int, float) or not math.isfinite(passed):
        return UNKNOWN
    return PASSED if passed > 0 else BEHAVIOR


def content_digest(value):
    """SHA-256 of a JSON value in one canonical form."""
    text = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return 'sha256:' + hashlib.sha256(text.encode('utf-8')).hexdigest()


def file_digest(path):
    """SHA-256 of a file's bytes, read in parts."""
    with open(path, 'rb') as source:
        return 'sha256:' + hashlib.file_digest(source, 'sha256').hexdigest()


def folder_digest(root):
    """One digest over the names and bytes of every file in a folder."""
    root = Path(root)
    return content_digest({path.relative_to(root).as_posix(): file_digest(path)
                           for path in sorted(root.rglob('*')) if path.is_file()})


def require_same_judge(baseline, candidate, error=ValueError):
    """Compare explicit provenance; absent historical judge fields stay unknown."""
    a, b = baseline.get('judge') or None, candidate.get('judge') or None
    if a != b:
        reason = 'missing judge field is unknown' if a is None or b is None else 'different judge models or judged/checks-only runs'
        raise error(f'Cannot compare eval judges: {a or "unknown"!r} vs {b or "unknown"!r}; {reason}')
    ar, br = baseline.get('judge_model_resolved'), candidate.get('judge_model_resolved')
    if ar and br and ar != br:
        raise error(f'Cannot compare different resolved judge models: {ar!r} vs {br!r}')


def judge_provenance(records, run):
    """Carry all provider-reported model ids next to the requested judge."""
    resolved = set()
    for row in records:
        value = row.get('judge_model_resolved')
        if value:
            resolved.update([value] if isinstance(value, str) else value)
    return {**run, **({'judge_model_resolved': sorted(resolved)} if resolved else {})}


def records_from_samples(samples, scorer=SCORER):
    """Per-run records from Inspect eval-log samples (duck-typed: ``id``, ``epoch``, ``scores``).

    A sample that errored before it was scored stays in the denominator as an
    ``infra:sample_error`` failure, so an outage never improves a pass rate.
    """
    records = []
    from .runner import judgment_fallback_counts
    for sample in samples or []:
        score = (getattr(sample, 'scores', None) or {}).get(scorer)
        run = (getattr(sample, 'metadata', None) or {}).get('run') or {}
        measurements = {'work': run['work']} if 'work' in run else {}
        for key in ('judgment_fallbacks', 'judgment_fallback_work_count'):
            if key in run:
                measurements[key] = run[key]
        if 'judgment_fallbacks' not in measurements:
            measurements.update(judgment_fallback_counts(run.get('work')))
        if 'judgment' in run:
            measurements['judgment_ai'] = run['judgment']
        for key in ('turns', 'due_observations', 'observation_version', 'worker_api', 'worker_pin'):
            if key in run:
                measurements[key] = run[key]
        ran = (getattr(sample, 'metadata', None) or {}).get('scenario')
        if isinstance(ran, dict):
            measurements['scenario_digest'] = content_digest(ran)  # #2091: the exact case this run got
        if score is None:
            meta = getattr(sample, 'metadata', None) or {}
            scenario = meta.get('scenario') if isinstance(meta.get('scenario'), dict) else {}
            error = getattr(sample, 'error', None)
            reason = str(getattr(error, 'message', None) or error or 'not scored')[:200]
            records.append({**measurements, 'scenario': scenario.get('id') or str(getattr(sample, 'id', '')).split('@')[0],
                            'source': scenario.get('source'), 'split': scenario.get('split'),
                            'worker': meta.get('worker'), 'checks': {}, 'judge_status': 'not_scored',
                            'failures': [{'kind': 'infra', 'name': 'sample_error', 'reason': reason}],
                            'sample_id': str(getattr(sample, 'id', '')), 'epoch': getattr(sample, 'epoch', 1),
                            'value': {'passed': 0.0}})
            continue
        meta = dict(getattr(score, 'metadata', None) or {})
        records.append({**meta, **measurements, 'sample_id': str(getattr(sample, 'id', '')), 'epoch': getattr(sample, 'epoch', 1),
                        'value': dict(getattr(score, 'value', None) or {})})
    return records


def _rate(values):
    values = list(values)
    return round(sum(values) / len(values), 4) if values else None


def _group(records):
    runs = len(records)
    passed = sum(1 for record in records if record['value'].get('passed'))
    checks = defaultdict(list)
    rubric = defaultdict(list)
    for record in records:
        for name, ok in (record.get('checks') or {}).items():
            checks[name].append(1.0 if ok else 0.0)
        for key, value in record['value'].items():
            if key.startswith('rubric_') and key != 'rubric_mean' and value == value:
                rubric[key[len('rubric_'):]].append(value)
    return {'runs': runs, 'passed': passed, 'pass_rate': _rate([record['value'].get('passed', 0) for record in records]),
            'judgment_fallbacks': judgment_fallback_summary(records),
            'checks': {name: {'n': len(values), 'pass_rate': _rate(values)} for name, values in sorted(checks.items())},
            'rubric': {dim: {'n': len(values), 'mean': _rate(values),
                             'zero_rate': _rate([1.0 if value == 0 else 0.0 for value in values])}
                       for dim, values in sorted(rubric.items())}}


def judgment_fallback_summary(records):
    """Observed sample/Work counts; absent historical fields are unknown, not affected."""
    samples, works, by_code = 0, 0, {}
    for record in records:
        counts = {code: n for code, n in (record.get('judgment_fallbacks') or {}).items()
                  if type(n) is int and n > 0}
        if not counts:
            continue
        samples += 1
        # Do not infer a unique-Work total by summing codes: one Work can have
        # more than one code. Older records without a total add no known Works.
        total = record.get('judgment_fallback_work_count')
        if type(total) is int and total > 0:
            works += total
        for code, count in counts.items():
            row = by_code.setdefault(code, {'samples': 0, 'works': 0})
            row['samples'] += 1
            row['works'] += count
    return {'samples': samples, 'works': works, 'by_code': dict(sorted(by_code.items()))}


def judgment_fallback_markdown(summary):
    """Shared wording for sweep and C2 summaries."""
    return [f"- Judgment AI fallbacks: {summary['samples']} samples, {summary['works']} Works"] + [
        f"  - {code}: {row['samples']} samples, {row['works']} Works" for code, row in summary['by_code'].items()]


def clusters(records):
    grouped = {}
    for record in records:
        for failure in record.get('failures') or []:
            key = f"{failure['kind']}:{failure['name']}"
            row = grouped.setdefault(key, {'key': key, 'kind': failure['kind'], 'name': failure['name'], 'count': 0,
                                           'scenarios': Counter(), 'workers': Counter(), 'examples': []})
            row['count'] += 1
            row['scenarios'][record.get('scenario')] += 1
            row['workers'][record.get('worker') or 'unknown'] += 1
            if len(row['examples']) < 3 and failure.get('reason'):
                row['examples'].append(f"{record.get('scenario')}: {failure['reason']}")
    result = []
    for row in grouped.values():
        result.append({**row, 'scenarios': dict(row['scenarios'].most_common()), 'workers': dict(row['workers'])})
    return sorted(result, key=lambda row: (-row['count'], row['key']))


def cohort(records):
    """Which population a report measured: its (scenario, worker) pairs and epochs.

    Trends compare only reports of the same cohort, so a targeted re-run of
    one scenario is never compared with a full sweep.
    """
    pairs = sorted({(str(record.get('scenario')), str(record.get('worker'))) for record in records})
    epochs = max((record.get('epoch') or 1 for record in records), default=0)
    return hashlib.sha256(json.dumps([pairs, epochs]).encode()).hexdigest()[:12]


def world_records(runs):
    """Report records of world runs, from ``[(scenario, run record, epoch), ...]`` (``runner.run_world_scenario``).

    A run passes when the world's tests end as the scenario expects, the world
    reports no collateral change (even on a trial expected to fail, such as a
    refused payment), the run reached every step the world requires (#1122: a
    sign-in wall) and every Still check holds; an error is an ``infra``
    failure in the denominator.
    """
    records = []
    for scenario, run, epoch in runs:
        world = run.get('world') or {}
        result = world.get('result')
        expected = scenario['world']['expect_world_pass']
        collateral = list((result or {}).get('collateral') or [])
        unreached = list((result or {}).get('unreached') or [])
        world_ok = result is not None and result['passed'] == expected and not collateral and not unreached
        still = dict(run.get('still') or {})
        failures = []
        if run.get('error'):
            failures.append({'kind': 'infra', 'name': 'world_run', 'reason': run['error'][:200]})
        elif result is None or result['passed'] != expected:
            reason = '; '.join(result['failures'][:3]) if result else 'not evaluated'
            failures.append({'kind': 'world', 'name': 'tests', 'reason': f'expected pass={expected}: {reason}'[:200]})
        if collateral:
            failures.append({'kind': 'world', 'name': 'collateral', 'reason': '; '.join(collateral[:3])[:200]})
        if unreached:
            failures.append({'kind': 'world', 'name': 'unreached', 'reason': '; '.join(unreached[:3])[:200]})
        failures += [{'kind': 'check', 'name': name, 'reason': 'Still check failed'} for name, ok in still.items() if not ok]
        passed = world_ok and all(still.values()) and not run.get('error')
        records.append({'scenario': scenario['id'], 'source': scenario.get('source'), 'split': scenario.get('split'),
                        'worker': run.get('worker'), 'epoch': epoch, 'sample_id': f"{scenario['id']}@{run.get('worker')}",
                        'checks': still, 'judge_status': 'skipped', 'failures': failures,
                        'value': {'passed': 1.0 if passed else 0.0},
                        'world': {'name': world.get('name'), 'task_id': world.get('task_id'),
                                  'task_set': world.get('task_set'), 'evidence_class': world.get('evidence_class'),
                                  'expected_pass': expected, 'result': result,
                                  **({'verdict': world['verdict']} if world.get('verdict') else {}),
                                  'approvals': [{key: row.get(key) for key in ('operation', 'decision', 'approved', 'resumed')}
                                                for row in run.get('approvals') or []],
                                  'payments_allowed': sum(1 for row in run.get('decisions') or []
                                                          if row.get('status') == 'allowed' and row.get('effect') == 'payment'),
                                  'status': ((run.get('turns') or [{}])[-1]).get('status'), 'error': run.get('error'),
                                  # #1122: which Judgment AI the run had, so a fallback route is visible.
                                  'judgment': {key: (run.get('judgment') or {}).get(key)
                                               for key in ('ready', 'mode', 'engine', 'model', 'fallback')}}})
        if isinstance(run.get('worker_api'), dict):
            records[-1]['worker_api'] = run['worker_api']
    return records


def world_section(records):
    """The ``world`` section of a report: per run and in total; ``None`` when no record is a world run."""
    rows = [record for record in records if record.get('world')]
    if not rows:
        return None
    classes = sorted({record['world'].get('evidence_class') or 'unknown' for record in rows})
    checks = defaultdict(list)
    for record in rows:
        for name, ok in (record.get('checks') or {}).items():
            checks[name].append(1.0 if ok else 0.0)
    return {'evidence_class': classes[0] if len(classes) == 1 else classes, 'runs': len(rows),
            'world_passed': sum(1 for record in rows if (record['world'].get('result') or {}).get('passed')),
            'as_expected': sum(1 for record in rows if record['world'].get('result') is not None
                               and record['world']['result']['passed'] == record['world']['expected_pass']),
            'still_checks': {name: _rate(values) for name, values in sorted(checks.items())},
            'per_run': [{'scenario': record['scenario'], 'epoch': record.get('epoch'), 'worker': record.get('worker'),
                         **record['world'],
                         'still': record.get('checks') or {}, 'passed': bool(record['value'].get('passed'))}
                        for record in rows]}


def aggregate(records, run=None):
    from .budget import judge_totals
    by_worker = defaultdict(list)
    by_scenario = defaultdict(list)
    for record in records:
        by_worker[record.get('worker') or 'unknown'].append(record)
        by_scenario[record.get('scenario')].append(record)
    judge = Counter(record.get('judge_status') or 'unknown' for record in records)
    return {'run': judge_provenance(records, run or {}), 'judge_usage': judge_totals(records),
            'cohort': cohort(records), 'generated_at': time.time(), 'totals': _group(records),
            'by_worker': {worker: _group(rows) for worker, rows in sorted(by_worker.items())},
            'scenarios': {scenario: {'runs': len(rows), 'pass_rate': _rate([row['value'].get('passed', 0) for row in rows]),
                                     'source': rows[0].get('source'), 'split': rows[0].get('split')}
                          for scenario, rows in sorted(by_scenario.items())},
            'clusters': clusters(records), 'judge': dict(judge),
            **({'world': world_section(records)} if world_section(records) else {})}


def compare(current, previous):
    """Trend against the previous report: deltas, regressions, new and resolved clusters."""
    if not previous:
        return {'previous_run': None, 'regressions': [], 'new_clusters': [c['key'] for c in current['clusters']],
                'resolved_clusters': []}
    require_same_judge(previous.get('run', {}), current.get('run', {}))
    regressions = []

    def check(label, now, before):
        if now is not None and before is not None and before - now >= REGRESSION_DROP:
            regressions.append({'metric': label, 'before': before, 'now': now})
    check('pass_rate', current['totals']['pass_rate'], previous['totals'].get('pass_rate'))
    for name, row in current['totals']['checks'].items():
        check(f'check:{name}', row['pass_rate'], previous['totals'].get('checks', {}).get(name, {}).get('pass_rate'))
    for dim, row in current['totals']['rubric'].items():
        check(f'rubric:{dim}', row['mean'], previous['totals'].get('rubric', {}).get(dim, {}).get('mean'))
    now_keys = {row['key'] for row in current['clusters']}
    before_keys = {row['key'] for row in previous.get('clusters', [])}
    before_rate, now_rate = previous['totals'].get('pass_rate'), current['totals']['pass_rate']
    return {'previous_run': previous.get('run', {}).get('id'),
            'pass_rate_delta': None if before_rate is None or now_rate is None else round(now_rate - before_rate, 4),
            'regressions': regressions, 'new_clusters': sorted(now_keys - before_keys),
            'resolved_clusters': sorted(before_keys - now_keys)}


def _pct(value):
    return 'n/a' if value is None else f'{value * 100:.0f}%'


def render_markdown(report):
    run, totals, trend = report.get('run', {}), report['totals'], report.get('trend') or {}
    lines = [f"# Still eval sweep {run.get('id', '')}", '',
             f"- runs: {totals['runs']}, passed: {totals['passed']} ({_pct(totals['pass_rate'])})",
             f"- workers: {', '.join(f'{name} {_pct(row['pass_rate'])} of {row['runs']}' for name, row in report['by_worker'].items())}",
             f"- judge: {', '.join(f'{k} {v}' for k, v in sorted(report['judge'].items()))}"]
    if 'judgment_fallbacks' in totals:
        lines += judgment_fallback_markdown(totals['judgment_fallbacks'])
    if run.get('git_head'):
        lines.append(f"- code: {run['git_head']}")
    if run.get('judge_model_resolved'):
        lines.append(f"- judge requested: {run.get('judge')}; resolved: {run['judge_model_resolved']}")
    if run.get('stopped'):
        lines.append(f"- STOPPED on a usage limit in {run['stopped'].get('tripped_by')}: "
                     f"{run['stopped'].get('skipped')} runs not started; not used as a trend baseline")
    if trend.get('previous_run'):
        lines.append(f"- vs {trend['previous_run']}: pass rate delta {trend.get('pass_rate_delta')}")
    if trend.get('regressions'):
        lines += ['', '## Regressions']
        lines += [f"- {row['metric']}: {_pct(row['before'])} -> {_pct(row['now'])}" for row in trend['regressions']]
    lines += ['', '## Failure clusters (root cause first)']
    if not report['clusters']:
        lines.append('- none')
    new = set(trend.get('new_clusters') or [])
    for row in report['clusters'][:15]:
        marker = ' (new)' if row['key'] in new else ''
        lines.append(f"- **{row['key']}**{marker}: {row['count']} runs across {len(row['scenarios'])} scenarios; "
                     f"workers {row['workers']}")
        lines += [f'  - {example}' for example in row['examples']]
    lines += ['', '## Checks and rubric', '', '| item | codex | claude-code | all |', '| --- | --- | --- | --- |']
    items = [('check', name) for name in totals['checks']] + [('rubric', dim) for dim in totals['rubric']]
    for kind, name in items:
        def cell(group):
            row = group.get('checks' if kind == 'check' else 'rubric', {}).get(name)
            return 'n/a' if not row else _pct(row['pass_rate'] if kind == 'check' else row['mean'])
        lines.append(f"| {kind}:{name} | {cell(report['by_worker'].get('codex', {}))} | "
                     f"{cell(report['by_worker'].get('claude-code', {}))} | {cell(totals)} |")
    if trend.get('resolved_clusters'):
        lines += ['', 'Resolved since the previous sweep: ' + ', '.join(trend['resolved_clusters'])]
    world = report.get('world')
    if world:
        lines += ['', f"## World (evidence class {world['evidence_class']})", '',
                  f"- runs: {world['runs']}, world tests passed: {world['world_passed']}, "
                  f"ended as the scenario expects: {world['as_expected']}",
                  '- Still checks: ' + ', '.join(f'{name} {_pct(rate)}' for name, rate in world['still_checks'].items()),
                  '', '| scenario | world / task | world tests | approvals | paid | Still checks |',
                  '| --- | --- | --- | --- | --- | --- |']
        for row in world['per_run']:
            result = row.get('result')
            tests = 'not run' if not result else (f"{'pass' if result['passed'] else 'fail'} "
                                                  f"({result.get('num_tests')} tests, {len(result['failures'])} failed)")
            approvals = ', '.join(f"{item['operation']}={item['decision']}" for item in row['approvals']) or 'none'
            failed = [name for name, ok in row['still'].items() if not ok]
            lines.append(f"| {row['scenario']} | {row['name']} {row['task_id']} ({row['task_set']}) | {tests} | "
                         f"{approvals} | {row['payments_allowed']} | {'all hold' if not failed else 'failed: ' + ', '.join(failed)} |")
    from .coverage import bundled_scenarios, coverage_markdown, load_map, validate
    try:
        cmap = load_map()
        scenarios = bundled_scenarios(cmap.root)
        problems = validate(cmap, scenarios)
    except FileNotFoundError:
        lines += ['', '## Task coverage map', '', 'Map not available in this checkout.']
    except (OSError, ValueError) as exc:
        lines += ['', '## Task coverage map', '', f'Map validation failed: {exc}']
    else:
        if problems:
            lines += ['', '## Task coverage map', '', 'Map validation failed:', '']
            lines += [f'- {problem}' for problem in problems]
        else:
            lines += ['', coverage_markdown(cmap, scenarios).rstrip()]
    return '\n'.join(lines) + '\n'


def latest_report(folder, of_cohort=None, judge_run=None):
    """Newest complete report matching the supplied cohort and judge provenance."""
    folder = Path(folder)
    reports = sorted(folder.glob('*.json')) if folder.is_dir() else []
    for path in reversed(reports):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if data.get('version') == 'continuity-report-v1' or not data.get('cohort'):
            continue
        if (data.get('run') or {}).get('stopped'):
            continue  # #887: stopped on a usage limit, so incomplete; never a baseline
        if judge_run is not None:
            try:
                require_same_judge(data.get('run') or {}, judge_run)
            except ValueError:
                continue  # Incompatible judges start separate trend histories.
        if of_cohort is None or data.get('cohort') == of_cohort:
            return data
    return None


def write_report(records, folder, run):
    """Aggregate, compare with the previous report, write ``<run id>.json`` and ``.md``; returns the paths."""
    folder = Path(folder)
    report = aggregate(records, run)
    previous = latest_report(folder, report['cohort'], judge_run=report['run'])
    report['trend'] = compare(report, previous)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    json_path = folder / f"{run['id']}.json"
    md_path = folder / f"{run['id']}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding='utf-8')
    md_path.write_text(render_markdown(report), encoding='utf-8')
    return json_path, md_path, report
