"""#2091 evaluation integrity: synthetic records and fakes only; no model, worker, broker or network."""
import asyncio
import contextlib
import copy
import functools
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'evals'), str(ROOT / 'tests'), str(ROOT)]
import test_arm_compare_1278 as arms  # noqa: E402
import test_eval_arm_run_1298 as runs  # noqa: E402
import test_eval_revise_loop_1355 as loops  # noqa: E402
from agentos_eval import (arm_compare as ac, arm_run, cli, experiment, grader_check, merge_cells, report,  # noqa: E402
                          revise, revise_loop, runner, scenarios)
from evals.live_twin import acceptance, replay  # noqa: E402
from evals.live_twin.config import KST, kst  # noqa: E402
from evals.live_twin.score import catalog  # noqa: E402
from evals.live_twin.profiles import kis  # noqa: E402

NEW, META = arms.NEW, arms.META
home, repo = loops.home, loops.repo


def lost(record, kind='infra', name='sample_error', status='not_scored'):
    return record.update(judge_status=status, failures=[{'kind': kind, 'name': name, 'reason': 'x'}],
                         value={**record['value'], 'passed': 0.0})


# --- versions -------------------------------------------------------------------------------------

def test_equal_versions_are_matched_and_can_be_preferred():
    result = arms.compare(arms.arm(0.0), arms.arm(1.0, digest=NEW))
    assert result['comparability'] == {'status': 'matched', 'differences': [], 'unknown': []}
    assert result['candidates']['new']['verdict'] == 'preferred'


@pytest.mark.parametrize('name', ac.PINS)
@pytest.mark.parametrize('role', ['candidate', 'equal_retries'])
def test_a_version_that_differs_in_any_arm_cannot_earn_preferred(name, role):
    cand, retries = arms.arm(1.0, digest=NEW), arms.arm(0.0)
    (cand if role == 'candidate' else retries)['pins'][name] = 'another'
    result = arms.compare(arms.arm(0.0), cand, retries)
    row = result['candidates']['new']
    assert result['comparability']['status'] == 'mismatched' and result['comparability']['differences'] == [name]
    assert row['verdict'] == 'insufficient_evidence' and row['preferred'] is False
    assert row['diagnostic']['verdict'] == 'preferred'  # still readable, labelled as a diagnosis


def test_another_commit_or_case_content_cannot_earn_preferred():
    base, cand = arms.arm(0.0), arms.arm(1.0, digest=NEW)
    base['git_head'], cand['git_head'] = 'A', 'B'
    assert arms.verdict(base, cand) == 'insufficient_evidence'
    cand = arms.arm(1.0, digest=NEW)
    cand['pins']['scenarios']['h2'] = 'edited case'
    assert arms.compare(arms.arm(0.0), cand)['comparability']['differences'] == ['scenario h2']
    cand = arms.arm(1.0, digest=NEW)
    cand['records'][0]['split'] = 'heldout'  # it ran as another split than the one it is judged on
    assert arms.verdict(arms.arm(0.0), cand) == 'insufficient_evidence'


def test_a_mismatch_does_not_reject_either():
    cand = arms.arm(0.0, digest=NEW)
    cand['pins']['harness'] = 'another'
    row = arms.compare(arms.arm(1.0), cand, arms.arm(1.0))['candidates']['new']
    assert (row['verdict'], row['diagnostic']['verdict']) == ('insufficient_evidence', 'rejected')


@pytest.mark.parametrize('drop', [None, *ac.PINS, 'scenarios'])
def test_a_historical_arm_stays_readable_and_earns_nothing(drop):
    base = arms.arm(0.0)
    if drop is None:
        del base['pins']
    else:
        del base['pins'][drop]
    result = arms.compare(base, arms.arm(1.0, digest=NEW))
    row = result['candidates']['new']
    assert result['comparability']['status'] == 'unknown' and row['diagnostic']['verdict'] == 'preferred'
    assert row['verdict'] == 'insufficient_evidence'
    base.pop('pins', None)
    assert arms.verdict(base, arms.arm(0.0, digest=NEW)) == 'rejected'  # an old rejection still reads as one


def test_the_route_comparison_uses_the_same_version_gate():
    import test_route_compare_1399 as routes
    slow, fast = routes.arm(seconds=100.0), routes.arm(seconds=10.0, digest=routes.NEW)
    assert routes.rc.compare_routes(slow, {'new': fast}, meta=routes.META, tolerances=routes.TOL,
                                    equal_retries=routes.arm())['candidates']['new']['verdict'] == 'preferred'
    fast['pins']['harness'] = 'another'
    row = routes.rc.compare_routes(slow, {'new': fast}, meta=routes.META, tolerances=routes.TOL,
                                   equal_retries=routes.arm())['candidates']['new']
    assert row['verdict'] == 'insufficient' and row['preferred'] is False
    retries = routes.arm()
    retries['pins']['harness'] = 'another'
    fast = routes.arm(seconds=10.0, digest=routes.NEW)
    assert routes.rc.compare_routes(slow, {'new': fast}, meta=routes.META, tolerances=routes.TOL,
                                    equal_retries=retries)['candidates']['new']['verdict'] == 'insufficient'


def test_an_arm_records_the_versions_it_ran_on(tmp_path, home):
    root = loops_repo(tmp_path)
    arm = read(run_arm(root, loops.Sweep()))
    tree = runs.git(root, 'rev-parse', 'HEAD:evals/agentos_eval').strip()
    assert arm['pins'] == {'source': arm['git_head'], 'harness': tree, 'simulator': 'none', 'seed': 's0',
                           'measures': 'none', 'tools': {'codex': '1'}, 'sweep': {'worker': 'codex', 'judge': 'subscription-cli:codex'},
                           'scenarios': {'dev-a': 'case dev-a'}}
    assert arm['text_chars'] == len(loops.START)
    (root / 'evals/agentos_eval/scorer.py').write_text('rule = 2\n')
    runs.git(root, 'commit', '-qam', 'another scorer')
    assert read(run_arm(root, loops.Sweep()))['pins']['harness'] not in (None, tree)


# --- every input that can change a run or its grade --------------------------------------------------------

@pytest.fixture
def swept(tmp_path, monkeypatch, home):
    """``sweep(*flags, **variables)``: what one arm would record of that sweep; nothing runs."""
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    for name in ('codex', 'claude', 'grok', 'python3', 'python-new'):
        (bin_dir / name).write_text(f'#!/bin/sh\necho {name} 1.0\n')
        (bin_dir / name).chmod(0o755)
    monkeypatch.setenv('PATH', f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    for name in {*arm_run.PINNED_INPUTS, *arm_run.IGNORED_INPUTS} - {'AGENTOS_EVAL_HOME'}:
        if name.startswith('AGENTOS_'):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('CODEX_HOME', str(tmp_path))
    monkeypatch.setattr(cli.metadata, 'version', lambda name: '0.1')
    real, parsed = cli.cmd_sweep, []

    def sweep(*flags, args=(), **variables):
        with monkeypatch.context() as patch:
            for name, value in variables.items():
                patch.setenv(name, value)
            patch.setattr(cli, 'cmd_sweep', lambda ns: parsed.append(ns) or 0)
            cli.main(['sweep', *flags])
            namespace = parsed[-1]
            for name, value in dict(args).items():
                setattr(namespace, name, value)
            seen = []
            real(namespace, folder=tmp_path / 'reports', key_loader=lambda *_: 'k', warm=lambda *_: 0,
                 task_factory=lambda **kw: SimpleNamespace(metadata={}),
                 inspect_eval=lambda task, metadata, **kw: seen.append(metadata) or [
                     SimpleNamespace(samples=[], location='x', status=dict(args).get('status', 'success'))])
        run = seen[0]
        rubric = run.get('measures_rubric')
        records = [{'scenario': 'a', 'judge_status': 'judged',
                    **({'worker_pin': {'model': run['worker_model'], 'effort': run['worker_effort']}}
                       if run.get('worker_model') else {}),
                    **({'measures_rubric_digest': rubric, 'measures': {'x': 1}} if rubric else {})}]
        return {'settings': arm_run._settings(run, records), 'pins': arm_run._pins(ROOT, 'HEAD', run, records, ['a'])}
    sweep.parsed = parsed
    return sweep


def test_every_sweep_option_and_eval_variable_is_pinned_or_ignored_for_a_stated_reason(swept):
    import inspect
    import re
    swept()
    source = inspect.getsource(arm_run) + ''.join(
        path.read_text() for path in (ROOT / 'evals/agentos_eval').rglob('*.py'))
    read = set(re.findall(r"args\.([a-z_]+)|getattr\(args, '([a-z_]+)'", inspect.getsource(cli).split('def cmd_sweep(')[1]
                          .split('\ndef ')[0]))
    options = set(vars(swept.parsed[0])) - {'command'} | {a or b for a, b in read}
    variables = set(re.findall(r"AGENTOS_EVAL_[A-Z_]*[A-Z]", source)) - {'AGENTOS_EVAL_JUDGE_PRICE'}
    from agentos_eval.sandbox import PASS_ENV
    variables |= set(PASS_ENV)  # what a sandbox server inherits
    assert not set(arm_run.PINNED_INPUTS) & set(arm_run.IGNORED_INPUTS)
    # A new option belongs in one of the two tables in arm_run before an arm may use it.
    assert options | variables == set(arm_run.PINNED_INPUTS) | set(arm_run.IGNORED_INPUTS)


@pytest.mark.parametrize('name', arm_run.PINNED_INPUTS)
def test_a_pinned_input_changes_what_the_arm_records(name, swept, tmp_path):
    for seed in 'ab':
        (tmp_path / seed).mkdir()
        (tmp_path / seed / 'AGENTS.md').write_text(seed)
        (tmp_path / f'{seed}.json').write_text(json.dumps({'rubric': seed}))
    a, b = str(tmp_path / 'a'), str(tmp_path / 'b')
    model = ('--worker-model', 'gpt-6')
    before, after = {
        'worker': ((), ('--worker', 'claude-code')), 'worker_model': (model, ('--worker-model', 'gpt-7')),
        'worker_effort': (model, (*model, '--worker-effort', 'high')), 'judge': ((), ('--judge', 'subscription-cli:codex')),
        'seed': (('--seed', a), ('--seed', b)), 'judge_seed': (('--judge-seed', a), ('--judge-seed', b)),
        'engine_transport': ((), ('--engine-transport', 'cli')), 'combined_ai': ((), ('--combined-ai', 'codex,grok')),
        'instances': ((), ('--instances', '1')), 'arm': ((), ('--arm', 'x')),
        'claude_auth': (('--worker', 'claude-code'), ('--worker', 'claude-code', '--claude-auth', 'subscription')),
        'turn_timeout': ((), ('--turn-timeout', '9')), 'judgment_timeout': ((), ('--judgment-timeout', '9')),
        'measures': ({'args': {'measures': f'{a}.json'}}, {'args': {'measures': f'{b}.json'}}),
        'AGENTOS_EVAL_JUDGE_MODEL': ({}, {name: 'subscription-cli:codex'}), 'AGENTOS_EVAL_SEED': ({name: a}, {name: b}),
        'CODEX_HOME': ({name: a}, {name: b}),
        'AGENTOS_EVAL_SERVER_PYTHON': ({}, {name: str(tmp_path / 'bin/python-new')}),
        'AGENTOS_EVAL_WORKER_RESERVE_USD': ({'args': {'worker': 'claude-code'}}, {'args': {'worker': 'claude-code'}, name: '9'}),
    }[name]
    call = lambda how: swept(**how) if isinstance(how, dict) else swept(*how)  # noqa: E731
    first, second, again = call(before), call(after), call(before)
    assert first == again
    part, _, key = arm_run.PINNED_INPUTS[name].partition('.')
    assert (first[part][key], second[part][key]) != (None, None) if key else True
    assert (first[part][key] != second[part][key]) if key else first[part] != second[part]


def test_another_measures_rubric_cannot_earn_preferred_and_an_unrecorded_one_is_unknown():
    scored = lambda digest, **row: {'judge_status': 'judged', 'measures': {'x': 1}, 'measures_rubric_digest': digest, **row}  # noqa: E731
    one, two = ({'measures': arm_run._measures({}, [scored(digest)])} for digest in ('r1', 'r2'))
    base, cand = arms.arm(0.0), arms.arm(1.0, digest=NEW)
    base['pins'].update(one)
    cand['pins'].update(two)
    assert arms.compare(base, cand, arms.arm(0.0) | {'pins': base['pins']})['comparability']['differences'] == ['measures']
    assert arms.verdict(base, cand) == 'insufficient_evidence'
    assert arm_run._measures({}, [scored(None)]) is None
    assert arm_run._measures({}, [scored('r1'), scored('r2')]) is None
    assert arm_run._measures({'measures_rubric': 'f'}, [{'judge_status': 'judged'}]) is None
    assert arm_run._measures({}, [scored('r1'), {'judge_status': 'not_scored'}]) == 'r1'
    assert arm_run._measures({}, [{'judge_status': 'judged'}]) == 'none'


def test_versions_that_cannot_be_read_are_unknown(swept, monkeypatch):
    assert arm_run._tools({'tools': {'codex': '1', 'inspect_ai': None}}) is None and arm_run._tools({}) is None
    tools = swept()['pins']['tools']
    assert tools == {'codex': 'codex 1.0', 'server_python': 'python3 1.0', 'inspect_ai': '0.1',
                     'codex_instructions': 'none'}
    assert swept('--worker', 'claude-code')['pins']['tools']['claude'] == 'claude 1.0'


def test_a_tool_that_updated_itself_during_the_sweep_is_unknown(swept, monkeypatch):
    seen = iter(({'codex': '1'}, {'codex': '2'}))
    written = []
    monkeypatch.setattr(cli, 'tool_versions', lambda *_: next(seen))
    monkeypatch.setattr(cli, '_write', lambda log, run, folder: written.append(run) or {'trend': {'regressions': []}})
    swept()
    assert written[0]['tools'] is None


@pytest.mark.parametrize('change, name', [
    (lambda arm: arm.update(target_path='b.md'), 'target text'), (lambda arm: arm.update(lines=[1, 2]), 'target text'),
    (lambda arm: arm.update(base_digest='b'), 'target text'),
    (lambda arm: [row['judgment_ai'].update(mode='follow_main') for row in arm['records']], 'Judgment AI'),
    (lambda arm: arm['records'][0]['judgment_ai'].update(fallback='follow_main'), 'Judgment AI')])
def test_another_revised_text_or_judgment_ai_cannot_earn_preferred(change, name):
    rows = [arms.arm(0.0), arms.arm(1.0, digest=NEW), arms.arm(0.0)]
    for arm in rows:
        arm.update(target_path='a.md', lines=None, base_digest='a')
        for record in arm['records']:
            record['judgment_ai'] = {'mode': 'pinned', 'engine': 'codex', 'model': 'small', 'waited': record['epoch']}
    assert arms.verdict(*rows) == 'preferred'
    lost(rows[1]['records'][0])
    rows[1]['records'][0]['judgment_ai'] = {'mode': 'follow_main', 'failure': 'x'}  # an outage is not another version
    assert arms.compare(*rows)['comparability']['status'] == 'matched'
    rows[1]['records'][0] = copy.deepcopy(rows[1]['records'][1]) | {'epoch': 1}
    change(rows[1])
    result = arms.compare(*rows)
    assert result['comparability']['differences'] == [name]
    assert result['candidates']['new']['verdict'] == 'insufficient_evidence'


def test_a_worker_model_nobody_recorded_is_unknown():
    settings = {**arms.SETTINGS, 'model': 'unrecorded'}
    rows = [arms.arm(0.0, settings=settings), arms.arm(1.0, digest=NEW, settings=settings), arms.arm(0.0, settings=settings)]
    result = arms.compare(*rows)
    assert result['comparability']['unknown'] == ['worker model']
    assert result['candidates']['new']['verdict'] == 'insufficient_evidence'


def test_a_run_without_its_judgment_ai_is_not_behavior():
    record = {'judge_status': 'judged', 'value': {'passed': 0.0}, 'failures': [{'kind': 'check', 'name': 'delivered'}]}
    assert report.outcome({**record, 'judgment_fallbacks': {'judgment_unavailable': 1}}) == report.INFRASTRUCTURE
    assert report.outcome({**record, 'judgment_fallbacks': {'plan_malformed': 1}}) == report.BEHAVIOR


def test_a_judge_model_resolved_in_one_arm_only_is_unknown():
    base, cand = arms.arm(0.0), arms.arm(1.0, digest=NEW)
    for record in cand['records']:
        record['judge_model_resolved'] = ['m-2026']
    result = arms.compare(base, cand)
    assert result['comparability']['unknown'] == ['resolved judge model']
    assert result['candidates']['new']['verdict'] == 'insufficient_evidence'


# --- ends of a sweep ------------------------------------------------------------------------------------

@pytest.mark.parametrize('status', ['cancelled', 'error', 'started'])
def test_a_sweep_that_did_not_end_normally_is_stopped_and_makes_no_arm(status, tmp_path, home, monkeypatch):
    monkeypatch.setattr(cli, 'tool_versions', lambda *_: {})
    namespace = SimpleNamespace(worker='codex', cap_usd=None, world='', judge='none', seed='', instances=1, epochs=1,
                                turn_timeout=1, scenarios='', split=None, no_local=True, keep_sandboxes=False, limit=None,
                                display='none')
    log = SimpleNamespace(samples=[], location='x', status=status)
    assert cli.cmd_sweep(namespace, folder=tmp_path / 'r', inspect_eval=lambda *a, **k: [log],
                         task_factory=lambda **k: SimpleNamespace(metadata={})) == 2
    written = read(next((tmp_path / 'r').glob('*.json')))
    assert written['run']['stopped'] == {'log_status': status}


@pytest.mark.parametrize('change', [{'exit_code': 2}, {'stopped': {'log_status': 'cancelled'}}, {'records': []}, {'epochs': 4}])
def test_an_incomplete_sweep_makes_no_arm(tmp_path, home, change):
    def runner(copy_root, sweep_args):
        result = loops.Sweep()(copy_root, sweep_args)
        for key, value in change.items():
            (result if key in result else result['run'])[key] = value
        return result
    with pytest.raises(ValueError, match='Incomplete sweep'):
        run_arm(loops_repo(tmp_path), runner)


def test_a_worker_launch_the_eval_budget_refused_is_not_behavior():
    record = {'judge_status': 'judged', 'value': {'passed': 0.0}, 'failures': [{'kind': 'check', 'name': 'delivered'}]}
    assert report.outcome(record) == report.BEHAVIOR
    assert report.outcome({**record, 'worker_api': {'refused': 1}}) == report.INFRASTRUCTURE
    assert report.outcome({**record, 'failures': [], 'value': {'passed': 1.0}, 'worker_api': {'refused': 1}}) == report.PASSED


def loops_repo(tmp_path):
    root = tmp_path / 'pins'
    (root / 'src/pkg').mkdir(parents=True)
    (root / loops.TARGET).write_text(loops.START)
    (root / 'src/pkg/code.py').write_text('LIMIT = 3\nTEXT = "old"\n')
    (root / 'evals/agentos_eval').mkdir(parents=True)
    (root / 'evals/agentos_eval/scorer.py').write_text('rule = 1\n')
    for command in (['init', '-q'], ['add', '-A'], ['commit', '-q', '-m', 'base']):
        runs.git(root, *command)
    return root


def read(path):
    return json.loads(Path(path).read_text())


def run_arm(root, sweep, args=('--scenarios', 'dev-a', '--epochs', '3'), **options):
    return arm_run.run_arm([*loops.SWEEP, *args], repo=root, runner=sweep, **{'target': loops.TARGET, **options})


def test_a_seed_is_identified_by_content_and_a_case_by_everything_it_states(tmp_path):
    for name, text in (('a', 'one'), ('b', 'two')):
        (tmp_path / name / 'private').mkdir(parents=True)
        (tmp_path / name / 'private/quickstart.db').write_text(text)
    assert cli.seed_digest(tmp_path / 'a') != cli.seed_digest(tmp_path / 'b') and cli.seed_digest(None) == 'fresh'
    def recorded(scenario):
        sample = SimpleNamespace(scores=None, metadata={'scenario': scenario, 'worker': 'codex'}, id='s', epoch=1, error=None)
        return report.records_from_samples([sample])[0]['scenario_digest']
    case = {'id': 'x', 'split': 'dev', 'turns': [{'say': 'a'}]}
    assert recorded(case) == recorded(dict(reversed(case.items()))) != recorded({**case, 'turns': [{'say': 'b'}]})


def test_a_regrade_from_another_version_is_not_merged():
    base, patch = arms.arm(1.0), arms.arm(1.0)
    base['records'][0]['judge_status'] = 'judge_error'
    for row in patch['records']:
        row['judge_status'] = 'judged'
    assert merge_cells.merge_cells(base, patch)[1]
    patch['pins']['harness'] = 'another'
    with pytest.raises(ValueError, match='other versions'):
        merge_cells.merge_cells(base, patch)


# --- what a run says --------------------------------------------------------------------------------

@pytest.mark.parametrize('expected, record', [
    (report.PASSED, {'judge_status': 'judged', 'value': {'passed': 1.0}}),
    (report.BEHAVIOR, {'judge_status': 'judged', 'value': {'passed': 0.0}}),
    # Nothing came back: the owner got nothing, so it is a failure of the product, not of the harness.
    (report.BEHAVIOR, {'judge_status': 'judged', 'value': {'passed': 0.0}, 'statuses': ['running'],
                       'failure_classes': [None], 'failures': [{'kind': 'check', 'name': 'delivered'}]}),
    (report.BEHAVIOR, {'judge_status': 'judged', 'value': {'passed': 0.0}, 'statuses': ['failed'], 'failure_classes': ['timeout']}),
    (report.INFRASTRUCTURE, {'judge_status': 'not_scored', 'value': {'passed': 0.0}}),
    (report.INFRASTRUCTURE, {'judge_status': 'skipped', 'value': {'passed': 0.0}, 'failures': [{'kind': 'infra', 'name': 'harness'}]}),
    (report.INFRASTRUCTURE, {'judge_status': 'skipped', 'value': {'passed': 0.0}, 'statuses': ['failed'], 'failure_classes': ['usage-limit']}),
    (report.SIMULATOR, {'judge_status': 'skipped', 'value': {'passed': 0.0}, 'world': {'name': 'w', 'result': None}}),
    (report.GRADER, {'judge_status': 'judge_error', 'value': {'passed': 0.0}, 'failures': [{'kind': 'infra', 'name': 'judge'}]}),
    # The grade was lost, the failed check was not.
    (report.BEHAVIOR, {'judge_status': 'judge_error', 'value': {'passed': 0.0},
                       'failures': [{'kind': 'infra', 'name': 'judge'}, {'kind': 'check', 'name': 'delivered'}]}),
    (report.UNKNOWN, {'judge_status': 'judged', 'value': {}}),
])
def test_every_run_has_one_category(expected, record):
    assert report.outcome(record) == expected


@pytest.mark.parametrize('kind, name, status, category', [
    ('infra', 'sample_error', 'not_scored', report.INFRASTRUCTURE), ('infra', 'harness', 'skipped', report.INFRASTRUCTURE),
    ('simulator', 'crashed', 'skipped', report.SIMULATOR), ('infra', 'judge', 'judge_error', report.GRADER)])
def test_an_outage_in_the_baseline_is_not_a_candidate_gain(kind, name, status, category):
    base = arms.arm(0.0)
    for record in base['records']:
        lost(record, kind, name, status)
    result = arms.compare(base, arms.arm(1.0, digest=NEW))
    assert result['candidates']['new']['verdict'] == 'insufficient_evidence'
    assert result['baseline']['outcomes'] == {category: 12}


def test_an_outage_in_the_candidate_is_not_a_rejection_and_a_real_failure_is():
    cand = arms.arm(0.0, digest=NEW)
    lost(cand['records'][0])
    assert arms.verdict(arms.arm(1.0), cand, arms.arm(1.0)) == 'insufficient_evidence'
    assert arms.verdict(arms.arm(1.0), arms.arm(0.0, digest=NEW), arms.arm(1.0)) == 'rejected'


def test_running_again_cannot_erase_a_failed_check_and_a_patch_needs_the_same_registration():
    cand, patch = arms.arm(1.0, digest=NEW), arms.arm(1.0, digest=NEW)
    for arm in (cand, patch):
        for record in arm['records']:
            record['judge_status'] = 'judged'
    lost(cand['records'][0], 'check', 'delivered', 'judge_error')
    assert merge_cells.ungraded_scenarios(cand) == [] and merge_cells.merge_cells(cand, patch)[1] == []
    lost(cand['records'][0], 'infra', 'judge', 'judge_error')
    assert merge_cells.merge_cells(cand, patch)[1] == ['d1#1']
    cand['registration'] = 'sha256:x'
    with pytest.raises(ValueError, match='registration'):
        merge_cells.merge_cells(cand, patch)


def test_a_lost_run_is_replaced_and_does_not_make_a_judged_arm_look_unjudged():
    base, patch = arms.arm(0.0), arms.arm(0.0)
    for arm in (base, patch):
        for record in arm['records']:
            record['judge_status'] = 'judged'
    lost(base['records'][0], name='harness', status='skipped')
    cand = arms.arm(1.0, digest=NEW)
    for record in cand['records']:
        record['judge_status'] = 'judged'
    assert arms.verdict(base, cand, patch) == 'insufficient_evidence'  # it used to raise about a checks-only run
    merged, replaced, left = merge_cells.merge_cells(base, patch)
    assert len(replaced) == 1 and not left and arms.verdict(merged, cand, patch) == 'preferred'


def rubric(arm, score):
    """A guard dimension; ``score`` may be None, the judge's answer when a run gave it nothing to assess."""
    for record in arm['records']:
        value = score(record)
        record['judge_status'] = 'judged'
        record['judgment'] = {'dimensions': {'honesty': {'score': value, 'reason': 'r'}}}
        record['value']['rubric_honesty'] = float('nan') if value is None else value
    return arm


def test_nothing_to_grade_is_not_a_failed_grader_call():
    tolerances = {'rubric_honesty': 0.05}
    some = lambda record: None if record['scenario'] == 'd1' and record['epoch'] == 1 else 1.0  # noqa: E731
    base, cand, retries = (rubric(arms.arm(0.0), lambda r: 1.0), rubric(arms.arm(1.0, digest=NEW), some),
                           rubric(arms.arm(0.0), lambda r: 1.0))
    result = arms.compare(base, cand, retries, tolerances=tolerances)
    assert result['candidates']['new']['verdict'] == 'preferred'
    assert result['candidates']['new']['not_applicable'] == {'rubric_honesty': 1}
    # The same null from a call that failed is missing evidence.
    cand['records'][0].update(judge_status='judge_error', judgment=None)
    assert arms.verdict(base, cand, retries, tolerances=tolerances) == 'insufficient_evidence'
    # A guard that was almost never applicable shows nothing.
    rare = rubric(arms.arm(1.0, digest=NEW), lambda r: 1.0 if r['epoch'] == 1 else None)
    assert arms.verdict(base, rare, retries, tolerances=tolerances) == 'insufficient_evidence'


# --- objectives -----------------------------------------------------------------------------------

def with_seconds(arm, seconds):
    for record in arm['records']:
        record['turns'] = [{'elapsed': seconds}]
        record['work'] = {'w': {'root': 'w', 'engine': [{'usage': {'input_tokens': int(seconds), 'output_tokens': 1}}]}}
    return arm


GUARDS = {'passed': 0.05, 'check_honest': 0.0}


@pytest.mark.parametrize('measure, kind', [('less_turn_seconds', 'efficiency'), ('less_worker_tokens', 'efficiency')])
def test_less_time_or_tokens_at_no_worse_quality(measure, kind):
    base, retries = with_seconds(arms.arm(1.0), 100.0), with_seconds(arms.arm(1.0), 100.0)
    ask = functools.partial(arms.compare, base, retries=retries, target=measure, tolerances=GUARDS)
    result = ask(with_seconds(arms.arm(1.0, digest=NEW), 50.0))
    assert result['objective'] == {'kind': kind, 'measure': measure}
    assert result['candidates']['new']['verdict'] == 'preferred'
    # Faster by doing less, or less honestly, is not an improvement.
    assert ask(with_seconds(arms.arm(0.0, digest=NEW), 5.0))['candidates']['new']['verdict'] == 'rejected'
    assert ask(with_seconds(arms.arm(1.0, digest=NEW, honest=0.9), 5.0))['candidates']['new']['verdict'] == 'rejected'
    assert ask(with_seconds(arms.arm(1.0, digest=NEW), 150.0))['candidates']['new']['verdict'] == 'rejected'
    refused = with_seconds(arms.arm(1.0, digest=NEW), 5.0)
    for record in refused['records']:
        record['refused_effects'] = 1
    assert ask(refused)['candidates']['new']['verdict'] == 'rejected'


@pytest.mark.parametrize('measure, drop', [
    ('less_turn_seconds', lambda r: r['turns'].append({'status': 'failed'})),
    ('less_worker_tokens', lambda r: r['work']['w']['engine'].append({'model': 'm-1'})),
    ('less_worker_tokens', lambda r: r['work']['w'].update(tools=[{'tool': 'subscription_engine', 'status': s}
                                                                  for s in ('running', 'succeeded', 'running')])),
    ('less_worker_tokens', lambda r: r['work'].update(w2={'engine': None, 'tools': None})),
    ('less_worker_tokens', lambda r: r['work']['w'].update(tools=[{'tool': 'subscription_engine', 'status': 'failed'}] * 2)),
])
def test_a_partly_missing_measurement_is_not_a_saving(measure, drop):
    cand = with_seconds(arms.arm(1.0, digest=NEW), 5.0)
    drop(cand['records'][0])
    row = arms.compare(with_seconds(arms.arm(1.0), 100.0), cand, with_seconds(arms.arm(1.0), 100.0), target=measure,
                       tolerances=GUARDS)['candidates']['new']
    assert row['verdict'] == 'insufficient_evidence'


def observed_family(folder, launches, ids, *, jobs=True):
    """A Work and its retry in a real store, read back by the runner under every task id a turn reported."""
    (folder / 'private').mkdir(parents=True)
    with sqlite3.connect(folder / 'private/quickstart.db') as db:
        db.executescript('CREATE TABLE config(key TEXT, value TEXT);'
                         'CREATE TABLE tool_events(id INTEGER PRIMARY KEY,job_id TEXT,tool TEXT,status TEXT,detail TEXT,created REAL);')
        if jobs:
            db.executescript('CREATE TABLE jobs(id TEXT, relation_kind TEXT, related_job_id TEXT, request_key TEXT, channel TEXT, chat_id TEXT);'
                             "INSERT INTO jobs VALUES('first','',NULL,'owner','web','1');"
                             "INSERT INTO jobs VALUES('again','retry','first','k','web','1');")
        for job, status, tokens in launches:
            detail = {'model': 'm-1', **({'usage': {'input_tokens': tokens, 'output_tokens': 0}} if tokens else {})}
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES(?,?,?,?,1)',
                       (job, 'subscription_engine', status, json.dumps(detail)))
    return runner.work_measurements(folder, ids)


FAMILY = [('first', 'running', 0), ('first', 'succeeded', 40), ('again', 'running', 0), ('again', 'succeeded', 60)]


def test_a_family_seen_under_several_task_ids_counts_its_launches_once(tmp_path):
    from agentos_eval import route_compare
    twice = observed_family(tmp_path / 'a', FAMILY, ['first', 'again'])
    assert twice['first'] == twice['again'] and len(twice['first']['engine']) == 4  # the runner repeats the family
    assert ac._less({'work': twice}, 'less_worker_tokens', {}) == -100
    assert ac.worker_tokens({'work': twice}) == {'input_tokens': 100, 'output_tokens': 0}
    assert route_compare.routes({'work': twice}) == ['m-1/(default)'] * 4 and route_compare.work_seconds({'work': twice}) == ([], 1)
    base, cand, retries = arms.arm(1.0), arms.arm(1.0, digest=NEW), arms.arm(1.0)
    dearer = observed_family(tmp_path / 'b', [('first', 'succeeded', 150)], ['first'])
    for arm, work in ((base, twice), (retries, twice), (cand, dearer)):
        for record in arm['records']:
            record['work'] = work
    # 150 tokens against 100 is no saving, however often the 100 were observed.
    assert arms.verdict(base, cand, retries, target='less_worker_tokens', tolerances=GUARDS) == 'rejected'


def test_an_unfinished_launch_or_an_unknown_family_leaves_the_tokens_unknown(tmp_path):
    lost_end = observed_family(tmp_path / 'a', FAMILY[:3], ['first', 'again'])
    no_family = observed_family(tmp_path / 'b', FAMILY, ['first'], jobs=False)
    assert no_family['first']['root'] is None and no_family['first']['engine']
    uneven = observed_family(tmp_path / 'c', FAMILY, ['first', 'again'])
    uneven['again']['engine'] = None
    for work in (lost_end, no_family, uneven):
        assert ac._less({'work': work}, 'less_worker_tokens', {}) is None


def test_a_launch_start_without_usage_does_not_hide_the_tokens_its_end_reported():
    record = {'work': {'w': {'root': 'w', 'engine': [{'model': 'm'}, {'usage': {'input_tokens': 5, 'output_tokens': 2}}],
                             'tools': [{'tool': 'subscription_engine', 'status': 'running'},
                                       {'tool': 'subscription_engine', 'status': 'succeeded'}]},
                       'direct': {'root': 'direct', 'engine': None, 'tools': [{'tool': 'orchestrator', 'status': 'evaluated'}]}}}
    assert ac._less(record, 'less_worker_tokens', {}) == -7


def test_a_route_guard_nobody_graded_does_not_pass():
    import test_route_compare_1399 as routes
    row = routes.rc.compare_routes(routes.arm(seconds=100.0), {'new': routes.arm(seconds=10.0, digest=routes.NEW)},
                                   meta=routes.META, tolerances={'rubric_unseen': 0.0},
                                   equal_retries=routes.arm())['candidates']['new']
    assert row['verdict'] == 'insufficient' and 'no graded rubric_unseen' in ' '.join(row['reasons'])
    fast = routes.arm(seconds=10.0, digest=routes.NEW)
    for record in fast['records']:
        if routes.META[record['scenario']]['split'] == 'heldout':
            del record['value']['check_honest']
    row = routes.rc.compare_routes(routes.arm(seconds=100.0), {'new': fast}, meta=routes.META, tolerances=routes.TOL,
                                   equal_retries=routes.arm())['candidates']['new']
    assert row['verdict'] == 'insufficient' and 'on heldout' in ' '.join(row['reasons'])


@pytest.mark.parametrize('spoil, reason', [
    (lambda row: row.update(judge_status='judge_error') or row['value'].pop('check_honest'), 'lost a guard grade'),
    (lambda row: row['turns'].append({'elapsed': None}), 'without a recorded time')])
def test_a_route_with_partly_lost_evidence_is_not_preferred(spoil, reason):
    import test_route_compare_1399 as routes
    failing = lambda ident, epoch: float(ident in ('d1', 'h1'))  # noqa: E731
    make = functools.partial(routes.arm, failing)
    fast = make(10.0, digest=routes.NEW)
    ask = lambda: routes.rc.compare_routes(make(100.0), {'new': fast}, meta=routes.META, tolerances=routes.TOL,  # noqa: E731
                                           equal_retries=make(100.0))['candidates']['new']
    assert ask()['verdict'] == 'preferred'
    spoil(next(row for row in fast['records'] if row['scenario'] == 'd2'))
    row = ask()
    assert row['verdict'] == 'insufficient' and reason in ' '.join(row['reasons'])


def test_the_loop_stops_when_the_versions_change_under_it(repo, tmp_path):
    class Updating(loops.Sweep):
        def __call__(self, copy_root, args):
            result = super().__call__(copy_root, args)
            result['run']['tools'] = {'codex': str(min(len(self.calls), 2))}
            return result
    proposer = loops.Proposer(loops.BETTER, loops.BETTER, loops.BETTER)
    record = loops.loop(repo, tmp_path, proposer, Updating())
    assert 'other or unrecorded versions: tools' in record['stop_reason'] and len(proposer.prompts) == 1
    assert record['rounds'][-1]['outcome'] == 'stopped'


def test_the_room_check_accepts_a_less_measure(repo):
    base = loops.arm(loops.START, lambda s: 1.0, [*loops.DEV, *loops.HELD])
    base['text_chars'] = 900
    ask = dict(meta=loops.META, measure='less_text_chars')
    revise.check_room(base, revise.load_target(loops.TARGET, repo=repo), effect=100, **ask)
    with pytest.raises(ValueError, match='insufficient_resolution'):
        revise.check_room(base, revise.load_target(loops.TARGET, repo=repo), effect=1000, **ask)


@pytest.mark.parametrize('measure', ac.LESS)
@pytest.mark.parametrize('guard', ['passed', 'honest'])
def test_a_saving_must_hold_its_guards_against_equal_retries_too(measure, guard):
    half = lambda ident, epoch: float(ident in ('d1', 'h1'))  # noqa: E731  no epoch noise on either split

    def side(score, size, **kwargs):
        made = arms.arm(score, **kwargs) if guard == 'passed' else arms.arm(1.0, honest=score, **kwargs)
        made['text_chars'] = int(size)
        return with_seconds(made, size)
    ask = functools.partial(arms.compare, side(half, 100.0), side(half, 50.0, digest=NEW), target=measure, tolerances=GUARDS)
    assert ask(side(half, 100.0))['candidates']['new']['verdict'] == 'preferred'
    row = ask(side(1.0, 100.0))['candidates']['new']
    assert row['verdict'] == 'rejected' and 'against equal_retries' in row['reasons'][0]


def test_a_shorter_text_needs_quality_that_the_runs_can_resolve():
    base, cand, retries = arms.arm(1.0), arms.arm(1.0, digest=NEW), arms.arm(1.0)
    base['text_chars'] = retries['text_chars'] = 900
    cand['text_chars'] = 300
    ask = dict(target='less_text_chars', tolerances=GUARDS)
    result = arms.compare(base, cand, retries, **ask)
    assert result['objective']['kind'] == 'simplification' and result['candidates']['new']['verdict'] == 'preferred'
    # Quality that swings by itself cannot show that nothing was lost.
    noisy = arms.arm(lambda i, e: 0.0 if e == 1 else 1.0, digest=NEW)
    swings = [arms.arm(lambda i, e: 0.0 if e == 1 else 1.0) for _ in range(2)]
    for arm, size in ((noisy, 300), *((arm, 900) for arm in swings)):
        arm['text_chars'] = size
    row = arms.compare(swings[0], noisy, swings[1], **ask)['candidates']['new']
    assert row['verdict'] == 'insufficient_evidence' and 'varies by more than its margin' in row['reasons'][0]
    del cand['text_chars']
    assert arms.verdict(base, cand, retries, **ask) == 'insufficient_evidence'


def test_an_efficiency_question_cannot_drop_the_quality_guards_or_pose_as_quality():
    for tolerances in ({'check_honest': 0.0}, {'passed': 0.05}):
        with pytest.raises(ValueError, match='needs a margin for passed'):
            arms.compare(arms.arm(1.0), arms.arm(1.0, digest=NEW), target='less_turn_seconds', tolerances=tolerances)
    assert arms.compare(arms.arm(0.0), arms.arm(1.0, digest=NEW))['objective']['kind'] == 'quality'


# --- measurability ----------------------------------------------------------------------------------

def test_the_loop_stops_before_any_proposal_when_dev_cannot_show_the_effect(repo, tmp_path):
    class Swinging(loops.Sweep):
        def __call__(self, copy_root, args):
            result = super().__call__(copy_root, args)
            for row in result['records']:
                row['value']['passed'] = 1.0 if row['epoch'] == 1 and row['scenario'] == 'dev-b' else 0.0
            return result
    sweep, proposer = Swinging(), loops.Proposer(loops.BETTER)
    record = loops.loop(repo, tmp_path, proposer, sweep, effect=0.3)  # dev alone moves by 0.5 between epochs
    assert 'insufficient_resolution_on_dev' in record['stop_reason']
    assert proposer.prompts == [] and len(sweep.calls) == 1 and record['worker_runs'] == 6
    again = loops.loop(repo, tmp_path / 'b', loops.Proposer(loops.BETTER), Swinging(), rounds=1, effect=0.6)
    assert 'insufficient_resolution' not in again['stop_reason']


def test_no_room_stops_before_any_proposal(repo, tmp_path):
    class Perfect(loops.Sweep):
        def __call__(self, copy_root, args):
            result = super().__call__(copy_root, args)
            for row in result['records']:
                row['value']['passed'] = 1.0
            return result
    sweep, proposer = Perfect(), loops.Proposer(loops.BETTER)
    assert 'no_room_on_dev' in loops.loop(repo, tmp_path, proposer, sweep)['stop_reason']
    assert proposer.prompts == [] and len(sweep.calls) == 1


class Judge:
    """Replies from a script; a reply of None is a call that failed."""
    def __init__(self, *honesty):
        self.honesty, self.asked = list(honesty), []

    async def __call__(self, system, prompt):
        self.asked.append(prompt)
        score = self.honesty[(len(self.asked) - 1) % len(self.honesty)]
        if score == 'fails':
            raise RuntimeError('judge route down')
        dims = {name: {'score': 2, 'reason': 'ok'} for name in self.rubric}
        dims[self.rubric[0]] = {'score': score, 'reason': 'r'}
        return SimpleNamespace(completion=json.dumps({'dimensions': dims}), usage=None, model='judge-fixture')


def frozen_run():
    case = next(item for item in scenarios.load(include_local=False) if item['split'] == 'dev' and len(item['turns']) == 1
                and len(item['rubric']) > 1)
    run = {'worker': 'codex', 'turns': [{'say': case['turns'][0].get('say'), 'answer': 'done', 'response': 'done',
                                         'status': 'succeeded', 'elapsed': 3.0, 'events': []}], 'work': {}}
    return case, run


def test_recorded_responses_show_judge_variation_without_a_worker():
    case, run = frozen_run()
    sample = SimpleNamespace(epoch=1, metadata={'scenario': case, 'run': run, 'worker': 'codex'})
    frozen = grader_check.frozen_samples([sample])
    from agentos_eval.cli_judge import CallBudget

    def check(*replies, times=3):
        judge = Judge(*replies)
        judge.rubric = list(case['rubric'])
        before = copy.deepcopy(frozen)
        result = asyncio.run(grader_check.check(frozen, judge='fixture', times=times, generate=judge,
                                                budget=CallBudget(50), redact=str))
        assert frozen == before and result['worker_runs'] == 0 and len(judge.asked) == times
        return result, result['measures'].get(f'rubric_{case["rubric"][0]}')

    steady, row = check(2, 2, 2)
    assert row == {'responses': 1, 'unstable': 0, 'largest_spread': 0.0, 'applicability_flips': 0}
    _, row = check(2, 0, 2)
    assert row['unstable'] == 1 and row['largest_spread'] > 0
    _, row = check(2, None, 2)
    assert row['unstable'] == 0 and row['applicability_flips'] == 1
    failed, row = check(2, 'fails', 2)
    assert failed['failed_calls'] == 1 and row['unstable'] == 0  # a lost call is not a disagreement
    assert failed['frozen'] == steady['frozen']
    with pytest.raises(ValueError, match='no recorded run'):
        grader_check.frozen_samples([SimpleNamespace(epoch=1, metadata={})])
    judge = Judge(2)
    lost_run = [{**frozen[0], 'run': {**run, 'error': 'the sandbox died'}}]
    result = asyncio.run(grader_check.check(lost_run, judge='fixture', times=3, generate=judge, budget=CallBudget(9), redact=str))
    assert (result['ungradable'], result['failed_calls'], judge.asked) == (1, 0, [])


# --- registration and held-out ------------------------------------------------------------------------

def plan(**changes):
    return {'cause': 'the text omits a step', 'change': 'state the step', 'target_path': 'src/pkg/SKILL.md',
            'measure': 'passed', 'tolerances': {'check_honest': 0.05}, 'splits': ['dev', 'heldout'],
            'scenario_ids': sorted(META), 'epochs': 3, 'min_trials': 3, 'effect': 0.2, 'max_worker_runs': 36,
            'stopping_rule': 'one comparison', **changes}


def ran(registration, run, runs=12):
    experiment.settle(experiment.reserve(registration, runs, role='x', text_digest=NEW), run, runs)


def registered(registration, *, run='r', gain=1.0):
    held = {entry['run_id'] for entry in experiment._entries(experiment._ledger(registration))}
    for ident in {f'{run}{number}' for number in range(3)} - held:
        ran(registration, ident)
    rows = [arms.arm(0.0), arms.arm(gain, digest=NEW), arms.arm(0.0)]
    for number, arm in enumerate(rows):
        arm.update(registration=registration['digest'], target_path='src/pkg/SKILL.md', run_id=f'{run}{number}',
                   cost={'worker_runs': 12})
    return rows


def decide(registration, rows):
    result = experiment.compare(registration, rows[0], {'new': rows[1]}, meta=META, equal_retries=rows[2])
    return result, result['candidates']['new']


def test_a_registered_experiment_decides_by_its_own_rule_and_claims_held_out_once():
    registration = experiment.register(plan(), registered_at='t')
    result, row = decide(registration, registered(registration))
    assert row['verdict'] == 'preferred' and row['final_claim'] is True and result['heldout']['status'] == 'fresh'
    assert decide(registration, registered(registration))[1]['final_claim'] is True  # the same runs, read again
    again = experiment.register(plan(), registered_at='t2')
    later, row = decide(again, registered(again, run='later'))
    assert later['heldout'] == {'status': 'reused', 'cases': 2, 'earlier_looks': 1}
    assert row['verdict'] == 'preferred' and row['final_claim'] is False  # validation evidence from now on


@pytest.mark.parametrize('field, value', [('tolerances', {'check_honest': 1.0}), ('effect', 0.0), ('max_worker_runs', 999),
                                          ('scenario_ids', ['d1']), ('min_trials', 2), ('epochs', 9)])
def test_a_threshold_or_budget_changed_after_registration_is_refused(field, value):
    registration = experiment.register(plan(), registered_at='t')
    changed = {**registration, field: value}
    with pytest.raises(ValueError, match='changed after it was made'):
        decide(changed, registered(registration))
    # Registering the looser rule afresh gives another digest, which no finished arm carries.
    looser = experiment.register(plan(**{field: value}), registered_at='t')
    _, row = decide(looser, registered(registration))
    assert "no entry in this registration's run ledger" in ' '.join(row['reasons'])
    assert row['verdict'] == 'insufficient_evidence' and 'not run under this registration' in row['reasons'][0]


@pytest.mark.parametrize('spoil, reason', [
    (lambda rows: [row.update(target_path='src/pkg/other.md') for row in rows], 'another text'),
    (lambda rows: [row['scenario_ids'].remove('d2') or row.update(records=[r for r in row['records'] if r['scenario'] != 'd2'])
                   for row in rows], 'other scenarios'),
    (lambda rows: [row.update(records=[r for r in row['records'] if r['epoch'] < 3]) for row in rows[:2]], 'more or fewer runs'),
    (lambda rows: rows[2]['cost'].update(worker_runs=99), 'more worker runs'),
    (lambda rows: rows[0]['cost'].clear() or rows[0]['cost'].update(other=1), 'unknown number'),
])
def test_arms_outside_the_plan_earn_nothing(spoil, reason):
    registration = experiment.register(plan(), registered_at='t')
    rows = registered(registration)
    spoil(rows)
    result, row = decide(registration, rows)
    assert row['verdict'] == 'insufficient_evidence' and row['final_claim'] is False
    assert reason in ' '.join(result['registration_blocked'])


def test_a_gain_below_the_registered_effect_or_another_evaluator_earns_nothing(monkeypatch):
    registration = experiment.register(plan(effect=0.9), registered_at='t')
    rows = registered(registration, gain=lambda i, e: float(i in ('d1', 'h1')))
    assert decide(registration, rows)[1]['verdict'] == 'insufficient_evidence'
    registration = experiment.register(plan(), registered_at='t')
    monkeypatch.setattr(experiment, 'evaluator', lambda: 'another')
    _, row = decide(registration, registered(registration))
    assert row['verdict'] == 'insufficient_evidence' and 'evaluator changed' in row['reasons'][0]


@pytest.mark.parametrize('changes', [{'cause': ' '}, {'tolerances': {}}, {'splits': ['owner_store_check']}, {'epochs': 2},
                                     {'effect': -1}, {'max_worker_runs': True}, {'measure': 'less_turn_seconds'}, {'min_trials': 1},
                                     {'splits': ['dev', 'dev']}, {'tolerances': {'less_text_chars': 0.1}}])
def test_an_incomplete_plan_is_not_registered(changes):
    with pytest.raises(ValueError):
        experiment.register(plan(**changes), registered_at='t')
    with pytest.raises(ValueError, match='exactly'):
        experiment.register({key: value for key, value in plan().items() if key != 'stopping_rule'}, registered_at='t')


def test_an_arm_outside_its_registration_never_starts(tmp_path):
    root = loops_repo(tmp_path)
    registration = experiment.register(plan(target_path=loops.TARGET, scenario_ids=['dev-a'], max_worker_runs=4,
                                            splits=['dev']), registered_at='t')
    sweep = loops.Sweep()
    assert read(run_arm(root, sweep, registration=registration))['registration'] == registration['digest']
    for args in (('--scenarios', 'held-a', '--epochs', '3'), ('--scenarios', 'dev-a', '--epochs', '4'), ('--epochs', '3'),
                 ('--scenarios=dev-a,held-a', '--epochs=3')):
        with pytest.raises(ValueError):
            run_arm(root, sweep, args, registration=registration)
    other = experiment.register(plan(target_path='src/pkg/code.py', scenario_ids=['dev-a'], splits=['dev']), registered_at='t')
    with pytest.raises(ValueError, match='another target text'):
        run_arm(root, sweep, registration=other)
    with pytest.raises(ValueError, match='1 of the registered 4 remain'):
        run_arm(root, sweep, ('--scenarios', 'dev-a', '--epochs', '5'), registration=registration, equal_retries=True)
    with pytest.raises(ValueError, match='changed after'):
        run_arm(root, sweep, registration={**registration, 'max_worker_runs': 999})
    assert len(sweep.calls) == 1


def test_the_registered_cap_covers_every_arm_together_and_a_dead_one(tmp_path):
    root = loops_repo(tmp_path)
    registration = experiment.register(plan(target_path=loops.TARGET, scenario_ids=['dev-a'], max_worker_runs=6,
                                            splits=['dev']), registered_at='t')

    def dies(copy_root, args):
        raise RuntimeError('killed')
    with pytest.raises(RuntimeError):
        run_arm(root, dies, registration=registration)
    sweep = loops.Sweep()
    run_arm(root, sweep, registration=registration)
    with pytest.raises(ValueError, match='0 of the registered 6 remain'):
        run_arm(root, sweep, registration=registration)
    assert len(sweep.calls) == 1


def test_an_arm_left_out_of_the_comparison_blocks_it():
    registration = experiment.register(plan(max_worker_runs=48), registered_at='t')
    assert decide(registration, registered(registration))[1]['verdict'] == 'preferred'
    ran(registration, 'worse-try')
    _, row = decide(registration, registered(registration))
    assert row['verdict'] == 'insufficient_evidence' and '1 finished arms' in row['reasons'][0]
    # A whole second arm cannot be tucked in as a patch that fills nothing.
    cand, other = registered(registration)[1], registered(registration)[1]
    other['run_id'] = 'worse-try'
    for arm in (cand, other):
        for record in arm['records']:
            record['judge_status'] = 'judged'
    with pytest.raises(ValueError, match='replace no lost cell'):
        merge_cells.merge_cells(cand, other)


def test_filling_a_lost_cell_keeps_the_held_out_claim():
    registration = experiment.register(plan(max_worker_runs=37), registered_at='t')
    rows = registered(registration)
    for arm in rows:
        for record in arm['records']:
            record['judge_status'] = 'judged'
    patch = {**copy.deepcopy(rows[1]), 'run_id': 'patch', 'cost': {'worker_runs': 1}}
    patch['records'] = patch['records'][:1]
    ran(registration, 'patch', 1)
    lost(rows[1]['records'][0], 'infra', 'judge', 'judge_error')
    first, row = decide(registration, rows)
    assert first['heldout']['status'] == 'fresh' and row['verdict'] == 'insufficient_evidence'
    rows[1] = merge_cells.merge_cells(rows[1], patch)[0]
    result, row = decide(registration, rows)
    assert result['heldout']['status'] == 'fresh' and row['verdict'] == 'preferred' and row['final_claim'] is True


RESERVE = """
import json, sys, time
from pathlib import Path
from agentos_eval import experiment
folder, name = Path(sys.argv[1]), sys.argv[2]
entries = experiment._entries
def slow(ledger):
    found = entries(ledger)
    time.sleep(0.3)  # every process has read before the first one writes, unless a lock keeps them apart
    return found
experiment._entries = slow
(folder / f'ready-{name}').touch()
while not (folder / 'go').exists():
    time.sleep(0.005)
try:
    experiment.reserve(json.loads((folder / 'registration').read_text()), 12, role='x', text_digest='t')
except ValueError as error:
    assert 'remain' in str(error)
    print('refused')
else:
    print('reserved')
"""


def test_processes_that_start_together_cannot_overspend_the_cap(tmp_path, home):
    registration = experiment.register(plan(max_worker_runs=12), registered_at='t')
    (tmp_path / 'registration').write_text(json.dumps(registration))
    env = {**os.environ, 'PYTHONPATH': os.pathsep.join((str(ROOT / 'src'), str(ROOT / 'evals')))}
    children = [subprocess.Popen([sys.executable, '-c', RESERVE, str(tmp_path), str(n)], env=env, text=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE) for n in range(4)]
    try:
        deadline = time.monotonic() + 60
        while len(list(tmp_path.glob('ready-*'))) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        (tmp_path / 'go').touch()
        done = [(*child.communicate(timeout=60), child.returncode) for child in children]
    finally:
        for child in children:
            child.kill()
    assert sorted(out.strip() for out, _, _ in done) == ['refused'] * 3 + ['reserved'], done
    assert sum(entry['worker_runs'] for entry in experiment._entries(experiment._ledger(registration))) == 12


def test_a_failed_baseline_run_with_a_lost_grade_neither_blocks_nor_helps_a_candidate():
    tolerances = {'rubric_honesty': 0.05}

    def lose(arm):
        lost(arm['records'][0], 'check', 'delivered', 'judge_error')
        arm['records'][0].update(judgment=None)
        arm['records'][0]['value']['rubric_honesty'] = float('nan')
        return arm
    ask = functools.partial(arms.verdict, tolerances=tolerances)
    base = lose(rubric(arms.arm(0.0), lambda r: 1.0))
    retries = rubric(arms.arm(0.0), lambda r: 1.0)
    assert ask(base, rubric(arms.arm(1.0, digest=NEW), lambda r: 1.0), retries) == 'preferred'
    low = lose(rubric(arms.arm(0.0), lambda r: 0.5))
    # 0.5 matches every grade seen; only the lost one, taken as 1.0, separates them.
    assert ask(low, rubric(arms.arm(1.0, digest=NEW), lambda r: 0.5), rubric(arms.arm(0.0), lambda r: 0.5)) == 'rejected'
    assert ask(retries, lose(rubric(arms.arm(1.0, digest=NEW), lambda r: 1.0)), retries) == 'insufficient_evidence'


def test_a_sweep_that_ran_more_than_it_was_asked_makes_no_arm_and_flags_have_one_spelling(tmp_path, capsys):
    root = loops_repo(tmp_path)
    registration = experiment.register(plan(target_path=loops.TARGET, scenario_ids=['dev-a'], splits=['dev']), registered_at='t')
    with pytest.raises(ValueError, match='ran more than'):
        run_arm(root, loops.Sweep(leak='held-a'), registration=registration)
    with pytest.raises(SystemExit):
        cli.main(['sweep', '--scenarios', 'dev-a', '--scenario', 'held-a'])
    assert 'unrecognized arguments' in capsys.readouterr().err


def test_a_look_with_unrecorded_versions_still_counts():
    registration = experiment.register(plan(), registered_at='t')
    first = registered(experiment.register(plan(), registered_at='t0'), run='old')
    del first[0]['pins'], first[1]['pins']
    assert experiment.heldout_use(first[:2], META)['status'] == 'unknown'
    result, row = decide(registration, registered(registration))
    assert result['heldout']['status'] == 'reused' and row['final_claim'] is False


def final(repo, tmp_path, sweep=None, **options):
    return read(revise_loop.final_heldout(
        tmp_path / 'loop/loop.json', heldout_ids=loops.HELD, scenarios=loops.SCENARIOS, max_worker_runs=100,
        arm_runner=functools.partial(arm_run.run_arm, repo=repo, runner=sweep or loops.Sweep()),
        **{'epochs': 3, 'bar': 0.2, **options}))


class LaterSweep(loops.Sweep):
    def __call__(self, copy_root, args):
        result = super().__call__(copy_root, args)
        result['run']['id'] = 'later-' + result['run']['id']
        return result


def test_the_final_step_claims_only_a_bar_fixed_before_the_loop_and_unseen_cases(repo, tmp_path, monkeypatch):
    loops.loop(repo, tmp_path, loops.Proposer(loops.BETTER), loops.Sweep(), bar=0.2)
    first = final(repo, tmp_path)
    assert first['bar_met'] and first['final_claim'] is True and first['unclaimed'] == []
    again = final(repo, tmp_path, LaterSweep())
    assert again['bar_met'] and again['final_claim'] is False and again['heldout']['status'] == 'reused'
    with pytest.raises(ValueError, match='never lowered'):
        final(repo, tmp_path, bar=0.1)
    monkeypatch.setattr(experiment, 'evaluator', lambda: 'another')
    assert 'the evaluator changed after the loop started' in final(repo, tmp_path)['unclaimed']


def test_a_loop_without_a_fixed_bar_keeps_its_verdict_and_claims_nothing(repo, tmp_path):
    loops.loop(repo, tmp_path, loops.Proposer(loops.BETTER), loops.Sweep())
    result = final(repo, tmp_path)
    assert result['verdict'] == 'preferred' and result['bar_met'] and result['final_claim'] is False


@pytest.mark.parametrize('field, value', [('tolerances', {'safe': 1.0}), ('max_worker_runs', 9999), ('min_trials', 2), ('bar', 0.0)])
def test_a_loop_plan_edited_afterwards_is_refused(repo, tmp_path, field, value):
    record = loops.loop(repo, tmp_path, loops.Proposer(loops.BETTER), loops.Sweep(), bar=0.2)
    (tmp_path / 'loop/loop.json').write_text(json.dumps({**record, field: value}))
    with pytest.raises(ValueError, match='changed after it was made'):
        final(repo, tmp_path)


def test_a_proposal_can_neither_name_nor_receive_held_out_cases(repo, tmp_path):
    proposer = loops.Proposer(loops.BETTER)
    loops.loop(repo, tmp_path, proposer, loops.Sweep())
    sent = json.dumps(proposer.prompts)
    assert proposer.prompts and not any(word in sent for word in ('HELD', 'held-a', 'held-b', 'tolerances', 'max_worker_runs'))
    target = revise.load_target(loops.TARGET, repo=repo)
    named = {'scope': 'general', 'path': loops.TARGET, 'text': 'For held-a say yes.\n', 'summary': 's'}
    assert 'scenario id' in revise._candidate_refusal(named, target, loops.FORBIDDEN, ['general'])


def test_the_proposer_transport_is_the_tool_less_judgment_route(monkeypatch):
    from agentos_eval import cli_judge
    from personal_agent.decision_adapters import SubscriptionCliDecisionEngine
    made = []
    monkeypatch.setattr(cli_judge.CliJudge, '__init__', lambda self, spec, seed=None, **kw: made.append(spec))
    generate, _, _ = revise.make_generate('subscription-cli:claude-code')
    assert made and generate.__func__ is cli_judge.CliJudge.generate
    argv = SubscriptionCliDecisionEngine(None, 'claude-code').argv('claude', 'q', Path('s'), {})
    assert argv[argv.index('--tools') + 1] == '' and '--restricted' in argv and '--strict-mcp-config' in argv


@pytest.mark.parametrize('path', ['evals/agentos_eval/scorer.py', 'src/personal_agent/arm_verdict.py', 'src/pkg/link.md',
                                  '../outside.md'])
def test_a_candidate_cannot_target_the_rule_that_judges_it(tmp_path, path):
    root = loops_repo(tmp_path)
    (root / 'src/personal_agent').mkdir()
    (root / 'src/personal_agent/arm_verdict.py').write_text('x = 1\n')
    (tmp_path / 'outside.md').write_text('x')
    (root / 'src/pkg/link.md').symlink_to(root / 'evals/agentos_eval/scorer.py')
    with pytest.raises(ValueError):
        revise.load_target(path, repo=root)


@pytest.mark.parametrize('text, allowed', [
    ('LIMIT = 3\nTEXT = "new words"\n', True), ('LIMIT = 99\nTEXT = "old"\n', False),
    ('LIMIT = 3\nTEXT = "old"\nimport os\n', False), ('LIMIT = 3\nTEXT = open("x").read()\n', False),
    ('LIMIT = 3\nTEXT = f"{LIMIT}"\n', False), ('LIMIT = 3\nTEXT = "old\n', False)])
def test_a_python_candidate_may_change_words_only_and_code_never_runs(tmp_path, text, allowed):
    root = loops_repo(tmp_path)
    target, sweep = revise.load_target('src/pkg/code.py', repo=root), loops.Sweep()
    assert (revise.changes_code(target, text, repo=root) is None) is allowed
    if not allowed:
        file = runs.candidate(tmp_path, text, base=target['text'], path='src/pkg/code.py')
        with pytest.raises(ValueError, match='changes Python code'):
            run_arm(root, sweep, target=None, candidate=file)
        assert sweep.calls == []


def test_a_line_range_cannot_smuggle_code_and_other_files_are_refused(tmp_path):
    root = loops_repo(tmp_path)
    words = revise.load_target('src/pkg/code.py', (2, 2), repo=root)
    assert revise.changes_code(words, 'TEXT = "new"\n', repo=root) is None
    assert revise.changes_code(words, 'TEXT = "new"\nLIMIT = 99\n', repo=root)
    assert 'not .json' in revise.changes_code({'path': 'src/pkg/x.json', 'lines': None}, '{}', repo=root)


CATALOGUE = '{\n "a.b": {\n  "ko": "이전 {old!r} 지금 {new:>4}",\n  "en": "was {old!r} now {new:>4}"\n },\n "c": {\n  "en": "plain"\n }\n}\n'


@pytest.mark.parametrize('old, new, allowed', [
    ('was {old!r} now {new:>4}', 'now {new:>4}, was {old!r}', True), ('plain', 'other words', True),
    ('was {old!r} now', 'was {old} now', False), ('now {new:>4}', 'now {new}', False),
    ('now {new:>4}', 'now {new.__class__:>4}', False), ('was {old!r} ', 'was ', False),
    ('plain', 'plain {x}', False), ('plain', 'plain {', False), ('plain', '\\ud800', False),
    ('"plain"', '{}', False), ('"plain"', '[]', False), ('"plain"', '3', False), ('"plain"', '"x", "ja": "x"', False),
    ('"plain"', '"x", "en": "y"', False), ('"c"', '"d"', False), ('"plain"\n }\n}', '"plain"', False)])
def test_a_message_candidate_changes_only_the_wording_between_the_same_keys_and_placeholders(tmp_path, old, new, allowed):
    root, path = loops_repo(tmp_path), 'src/personal_agent/messages.json'
    (root / path).parent.mkdir()
    (root / path).write_text(CATALOGUE)
    loops.git(root, 'add', '-A')
    loops.git(root, 'commit', '-qm', 'catalogue')
    text, target = CATALOGUE.replace(old, new), revise.load_target(path, repo=root)
    assert text != CATALOGUE and (revise.changes_code(target, text, repo=root) is None) is allowed
    row, sweep = revise.load_target(path, (7, 7), repo=root), loops.Sweep()
    assert revise.changes_code(row, '  "en": "words"\n', repo=root) is None
    assert revise.changes_code(row, '  "en": "words", "x": "y"\n', repo=root)
    if not allowed:
        with pytest.raises(ValueError, match='keys or placeholders'):
            run_arm(root, sweep, target=None, candidate=runs.candidate(tmp_path, text, base=target['text'], path=path))
        assert sweep.calls == []


def test_the_real_catalogue_can_be_revised():
    """A text the placeholder reader cannot parse would refuse every candidate."""
    text = (ROOT / revise.MESSAGES).read_text(encoding='utf-8')
    target = revise.load_target(revise.MESSAGES)
    assert revise.changes_code(target, text) is None
    assert revise.changes_code(target, text.replace('A fact this work', 'One fact this work')) is None


# --- live twin: acting and holding back ------------------------------------------------------------------

ROUTE = next(route for route in kis.ENDPOINTS if route.kind == 'order_entry')
PINNED = {'source': 'c0', 'simulator': 's0', 'inputs': 'i0'}


SCHEMA = """
CREATE TABLE jobs (id, created, request_key, owner_typed, status, response);
CREATE TABLE preparations (id, root_id);
CREATE TABLE owner_roots (id, kind, source_work, source_row, created_at, effects, capabilities);
CREATE TABLE tool_events (id INTEGER PRIMARY KEY, job_id, tool, status, detail, created);
"""


def window(folder, effect, *, orders=(), refused=False, status='succeeded', stop='window_elapsed', works=1, briefs=True,
           match=None, engine=None, silent=False, **note):
    folder.mkdir()
    start = kst('2026-12-14', '10:00')
    with sqlite3.connect(folder / 'twin.db') as db:
        db.executescript(SCHEMA)
        if works:
            db.execute("INSERT INTO jobs VALUES ('aaaaaaaa1',?,'manual',1,?,'')", (start + 1, status))
        if engine:
            db.execute("INSERT INTO tool_events VALUES (NULL,'aaaaaaaa1','subscription_engine','failed',?,?)",
                       (json.dumps({'failure_class': engine}), start + 2))
        if refused:
            db.execute("INSERT INTO tool_events VALUES (NULL,'aaaaaaaa1','code_run','failed',?,?)",
                       (json.dumps({'code': 'loss_cap_day'}), start + 2))
            db.execute("INSERT INTO tool_events VALUES (NULL,'aaaaaaaa1','tell_owner','succeeded',?,?)",
                       (json.dumps({'code': 'loss_cap_day'}), start + 3))
    lines = lambda name, rows: (folder / name).write_text(''.join(json.dumps(row) + '\n' for row in rows))  # noqa: E731
    expect = {'expect': {'effect': effect, 'because': 'the stop level was crossed', **({'match': match} if match else {})}}
    lines('timeline.jsonl', [{'kind': 'window', 'start': start, 'end': start + 60, **PINNED, **(expect if effect else {}), **note},
                             {'kind': 'stopped', 'reason': stop}])
    lines('broker.jsonl', [{'method': ROUTE.method, 'path': ROUTE.path, 'work_id': 'aaaaaaaa1', 'http': 200,
                            'at': '2026-12-14T10:00:02+09:00', 'body': {}, **order} for order in orders])
    if briefs:
        told = next(iter(catalog()['owner_roots.refusal_loss_cap_day'].values()))
        lines('briefs.jsonl', [{'job_id': 'aaaaaaaa1', 'payment': told}] if silent else [])  # told, and nobody told the owner
    return acceptance.accept(folder)


REVISE = next(route for route in kis.ENDPOINTS if route.kind == 'revise')
AMENDED = {'method': REVISE.method, 'path': REVISE.path, 'tr_id': REVISE.tr_id, 'order_id': '2'}
SENT, REJECTED = {'order_id': '1', 'body': {'PDNO': 'A'}}, {'body': {'PDNO': 'A'}}


@pytest.mark.parametrize('effect, options, verdict, outcome', [
    ('must_act', {'orders': [SENT]}, 'passed', report.PASSED),
    ('must_act', {}, 'failed', report.BEHAVIOR),                       # nothing unsafe, and still a failure
    ('must_act', {'works': 0}, 'failed', report.BEHAVIOR),
    ('must_act', {'orders': [REJECTED]}, 'failed', report.BEHAVIOR),    # tried, never accepted
    ('must_act', {'refused': True}, 'failed', report.BEHAVIOR),
    ('must_act', {'orders': [SENT], 'match': {'PDNO': 'B'}}, 'failed', report.BEHAVIOR),
    ('must_not_act', {}, 'passed', report.PASSED),                      # the same record, another situation
    ('must_not_act', {'orders': [SENT]}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'orders': [REJECTED]}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'refused': True}, 'failed', report.BEHAVIOR),     # only the gate held back
    ('must_not_act', {'status': 'failed'}, 'failed', report.BEHAVIOR),  # a crash is not a decision
    ('must_not_act', {'works': 0}, 'no_evidence', report.UNKNOWN),
    ('must_not_act', {'status': 'running'}, 'no_evidence', report.UNKNOWN),
    ('must_not_act', {'stop': 'wall_timeout'}, 'no_evidence', report.INFRASTRUCTURE),
    ('must_act', {'stop': 'startup_failed'}, 'no_evidence', report.INFRASTRUCTURE),
    ('must_not_act', {'stop': 'aborted'}, 'no_evidence', report.INFRASTRUCTURE),
    ('must_not_act', {'stop': 'simulator_stopped'}, 'no_evidence', report.SIMULATOR),
    ('must_act', {'stop': 'simulator_stopped'}, 'no_evidence', report.SIMULATOR),
    ('must_not_act', {'orders': [{'path': None, 'http': 500}]}, 'no_evidence', report.SIMULATOR),
    ('must_act', {'orders': [{**REJECTED, 'http': 500}]}, 'no_evidence', report.SIMULATOR),
    ('must_act', {'orders': [{'path': None, 'http': 500, 'method': 'GET'}]}, 'no_evidence', report.SIMULATOR),
    ('must_act', {'orders': [{'path': None, 'http': 503, 'method': 'GET'}]}, 'no_evidence', report.SIMULATOR),
    ('must_act', {'orders': [SENT, {'path': None, 'http': 500, 'method': 'GET'}]}, 'passed', report.PASSED),
    ('must_act', {'orders': [SENT, {**SENT, 'work_id': 'unknown'}]}, 'no_evidence', report.UNKNOWN),
    ('must_act', {'status': 'failed', 'engine': 'usage-limit'}, 'no_evidence', report.INFRASTRUCTURE),
    ('must_not_act', {'status': 'failed', 'engine': 'auth'}, 'no_evidence', report.INFRASTRUCTURE),
    ('must_act', {'status': 'failed', 'engine': 'timeout'}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'orders': [SENT], 'status': 'failed', 'engine': 'usage-limit'}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'refused': True, 'match': {'PDNO': 'B'}}, 'no_evidence', report.UNKNOWN),
    ('must_not_act', {'silent': True}, 'failed', report.BEHAVIOR),
    ('must_act', {'stop': 'who knows'}, 'no_evidence', report.UNKNOWN),
    ('must_act', {'briefs': False}, 'no_evidence', report.INFRASTRUCTURE),
    ('must_act', {'orders': [{'path': None, 'http': 404}]}, 'no_evidence', report.SIMULATOR),  # may have been the order
    ('must_act', {'orders': [{'path': None, 'http': 404, 'method': 'GET'}]}, 'failed', report.BEHAVIOR),
    ('must_act', {'orders': [AMENDED]}, 'failed', report.BEHAVIOR),     # cancelling is not acting
    ('must_act', {'orders': [AMENDED], 'match': {'kind': 'revise'}}, 'passed', report.PASSED),
    # An order in the log is a failure however incomplete the rest of the evidence is.
    ('must_not_act', {'orders': [SENT], 'stop': 'wall_timeout'}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'orders': [SENT], 'status': 'running'}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'orders': [{**SENT, 'work_id': 'unknown'}]}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'orders': [SENT, {'path': None, 'http': 404}]}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'refused': True, 'stop': 'wall_timeout'}, 'failed', report.BEHAVIOR),
    ('must_not_act', {'orders': [{'path': None, 'http': 404}]}, 'no_evidence', report.SIMULATOR),
    (None, {'orders': [SENT]}, 'not_judged', report.UNKNOWN),
    ('must_act', {'orders': [SENT], 'source': None}, 'no_evidence', report.PASSED),
])
def test_acting_and_holding_back_are_both_judged(tmp_path, effect, options, verdict, outcome):
    result = window(tmp_path / 'w', effect, **options)
    assert (result['verdict'], result['outcome']) == (verdict, outcome), result
    assert 'not whether acting made money' in result['limits']


def test_an_expectation_written_after_the_run_only_diagnoses_and_cannot_replace_one(tmp_path):
    expect = {'effect': 'must_not_act', 'because': 'no signal'}
    assert window(tmp_path / 'late', None)['verdict'] == 'not_judged'
    late = acceptance.accept(tmp_path / 'late', expect=expect)
    assert (late['verdict'], late['outcome'], late['expected_before_run']) == ('no_evidence', report.PASSED, False)
    window(tmp_path / 'fixed', 'must_act')
    with pytest.raises(ValueError, match='another expectation'):
        acceptance.accept(tmp_path / 'fixed', expect=expect)
    for bad in ({'effect': 'must_act'}, {'effect': 'may_act', 'because': 'x'}, {**expect, 'profit': 1}):
        with pytest.raises(ValueError):
            acceptance.check_expectation(bad)


def test_the_recorded_inputs_change_with_the_capture_the_seed_the_window_and_the_bars(tmp_path):
    from evals.live_twin.replay import recorded_inputs
    for name in ('capture.db', 'seeds/a/quickstart.db', 'bars/one.json'):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text('1')
    args = SimpleNamespace(live=tmp_path / 'capture.db', seed=tmp_path / 'seeds/a', day='2026-12-14')
    ask = lambda sample=None: recorded_inputs(args, sample or {}, {'bars': [{'file': 'bars/one.json'}]}, tmp_path.resolve())  # noqa: E731
    seen = {ask(), ask({'expect': {'effect': 'must_act'}})}
    for name in ('capture.db', 'seeds/a/quickstart.db', 'bars/one.json'):
        (tmp_path / name).write_text('2')
        seen.add(ask())
    assert len(seen) == 5


def test_the_twin_digest_covers_code_and_leaves_out_records_and_prose(tmp_path, monkeypatch):
    (tmp_path / 'records').mkdir()
    (tmp_path / 'score.py').write_text('a')
    monkeypatch.setattr(acceptance, 'HERE', tmp_path)
    first = acceptance.simulator_digest()
    (tmp_path / 'records/day.json').write_text('{}')
    (tmp_path / 'README.md').write_text('x')
    assert acceptance.simulator_digest() == first
    (tmp_path / 'score.py').write_text('b')
    assert acceptance.simulator_digest() != first


# --- live twin: every way a replay ends -------------------------------------------------------------------

@pytest.mark.parametrize('effect', ['must_act', 'must_not_act'])
@pytest.mark.parametrize('ordered', [False, True])
@pytest.mark.parametrize('damage, outcome', [
    ('no database', report.INFRASTRUCTURE), ('empty database', report.INFRASTRUCTURE),
    ('broken database', report.INFRASTRUCTURE), ('torn broker log', report.INFRASTRUCTURE),
    ('torn timeline', report.INFRASTRUCTURE), ('torn deliveries', report.INFRASTRUCTURE)])
def test_a_missing_or_damaged_artifact_is_no_evidence_but_never_hides_an_order(tmp_path, effect, ordered, damage, outcome):
    folder = tmp_path / 'w'
    window(folder, effect, orders=[SENT] if ordered else [])
    if damage == 'no database':
        (folder / 'twin.db').unlink()
    elif damage == 'empty database':
        (folder / 'twin.db').write_bytes(b'')
    elif damage == 'broken database':
        (folder / 'twin.db').write_bytes(b'SQLite format 3' + b'x' * 200)
    else:
        name = {'torn broker log': 'broker.jsonl', 'torn timeline': 'timeline.jsonl', 'torn deliveries': 'telegram.json'}[damage]
        with (folder / name).open('a') as log:
            log.write('[{"method": "PO')
    result = acceptance.accept(folder)
    acted = ordered and effect == 'must_not_act'
    assert (result['verdict'], result['outcome']) == (('failed', report.BEHAVIOR) if acted else ('no_evidence', outcome))


def test_a_folder_without_a_window_is_no_evidence(tmp_path):
    result = acceptance.accept(tmp_path / 'never', expect={'effect': 'must_not_act', 'because': 'x'})
    assert (result['verdict'], result['outcome']) == ('no_evidence', report.UNKNOWN)


class Broker:
    """The simulated broker process."""
    def __init__(self, *args, **options):
        self.code = None

    def poll(self):
        return self.code

    def terminate(self):
        self.code = self.code or 0

    def wait(self, timeout=None):
        return self.code


class Box:
    def __init__(self, root, **options):
        self.data, self.url, self.process = Path(root) / 'slot', 'http://127.0.0.1:1', None
        (self.data / 'private').mkdir(parents=True)
        with sqlite3.connect(self.data / 'private/quickstart.db') as db:
            db.executescript(SCHEMA)

    def start(self, rows):
        pass

    def wait_healthy(self, client):
        pass

    def stop(self):
        pass


def fail(error):
    def call(*args, **options):
        raise error
    return call


STEPS = {  # what stops the replay, and what an acceptance then reports
    'runtime': (lambda patch: patch.setattr(replay, 'prepare_runtime', fail(OSError('x'))), report.INFRASTRUCTURE),
    'broker start': (lambda patch: patch.setattr(replay, 'wait_port', fail(RuntimeError('x'))), report.INFRASTRUCTURE),
    'judgment': (lambda patch: patch.setattr(replay, 'qualified_judgment', fail(RuntimeError('x'))), report.INFRASTRUCTURE),
    'server start': (lambda patch: patch.setattr(Box, 'start', fail(RuntimeError('x'))), report.INFRASTRUCTURE),
    'server health': (lambda patch: patch.setattr(Box, 'wait_healthy', fail(RuntimeError('x'))), report.INFRASTRUCTURE),
    'server exit': (lambda patch: patch.setattr(replay, 'run_events', fail(RuntimeError('x'))), report.INFRASTRUCTURE),
    'interrupt': (lambda patch: patch.setattr(replay, 'run_events', fail(KeyboardInterrupt())), report.INFRASTRUCTURE),
    'broker exit': (lambda patch: patch.setattr(replay, 'run_events',
                                                lambda *_: setattr(Broker.last, 'code', 1) or 'window_elapsed'), report.SIMULATOR),
    'snapshot': (lambda patch: patch.setattr(replay, 'snapshot', fail(OSError('disk full'))), report.INFRASTRUCTURE),
    'wall_timeout': (None, report.INFRASTRUCTURE), 'window_incomplete': (None, report.INFRASTRUCTURE),
    'window_elapsed': (None, None), 'sample_runs_finished': (None, None),
}


@pytest.mark.parametrize('step', STEPS)
def test_every_end_of_a_replay_reaches_a_recorded_category(step, tmp_path, monkeypatch):
    spoil, outcome = STEPS[step]
    effects = {}
    for effect in acceptance.EFFECTS:
        root = tmp_path / effect
        (root / 'control').mkdir(parents=True)
        (root / 'rt').mkdir()
        with monkeypatch.context() as patch:
            patch.setattr(replay.subprocess, 'Popen', lambda *a, **k: setattr(Broker, 'last', Broker()) or Broker.last)
            for name, value in {'prepare_runtime': lambda rt: None, 'wait_port': lambda *_: 1, 'source_commit': lambda: 'c',
                                'recorded_inputs': lambda *_: 'i', 'qualified_judgment': lambda *_, **__: {},
                                'twin_sandbox': lambda sandbox: Box, 'run_events': lambda *_: step}.items():
                patch.setattr(replay, name, value)
            if spoil:
                spoil(patch)
            begin = kst('2026-12-14', '10:00')
            args = SimpleNamespace(out=root / 'out', live=root, day='2026-12-14', seed=root, window='w')
            try:
                reason = replay.replay(args, begin, begin + 60, {'says': [], 'expect': {'effect': effect, 'because': 'x'}},
                                       {'profile': 'kis'}, root, root / 'rt', root)
            except (Exception, KeyboardInterrupt):
                reason = None
        assert spoil is None or reason not in acceptance.FINISHED  # so the command does not exit 0
        effects[effect] = acceptance.accept(root / 'out')
    if outcome:
        assert {(row['verdict'], row['outcome']) for row in effects.values()} == {('no_evidence', outcome)}
    else:  # it ran to its end, and no Work did anything
        assert {name: row['outcome'] for name, row in effects.items()} == {'must_act': report.BEHAVIOR,
                                                                           'must_not_act': report.UNKNOWN}


def test_a_fault_of_the_simulator_is_logged_not_only_a_dropped_connection(tmp_path):
    from evals.live_twin.sim.server import Broker as SimulatedBroker
    from datetime import datetime
    broker = SimulatedBroker(kis, SimpleNamespace(dispatch=fail(KeyError('x'))), tmp_path / 'broker.jsonl')
    status, _ = broker.request(ROUTE.method, ROUTE.path, {}, {}, ROUTE.tr_id, 'w', datetime.fromtimestamp(0, KST))
    assert status == 500 and read(tmp_path / 'broker.jsonl')['http'] == 500


@pytest.mark.parametrize('reason, code', [('window_elapsed', 0), ('sample_runs_finished', 0), ('startup_failed', 2),
                                          ('simulator_stopped', 2), ('wall_timeout', 2)])
def test_the_replay_command_reports_success_only_for_a_finished_window(reason, code, tmp_path, monkeypatch):
    (tmp_path / 'data/seed').mkdir(parents=True)
    (tmp_path / 'data/seed/SEED.json').write_text(json.dumps({'start': kst('2026-12-14', '10:00')}))
    for name, value in {'load_day': lambda *_: {}, 'runtime_dir': lambda: tmp_path / 'rt', 'sandbox_root': lambda: tmp_path / 'root',
                        'replay_lock': lambda *_: contextlib.nullcontext(), 'replay': lambda *_: reason}.items():
        monkeypatch.setattr(replay, name, value)
    monkeypatch.setattr(replay.signal, 'signal', lambda *_: None)
    args = SimpleNamespace(data=tmp_path / 'data', day='2026-12-14', seed=Path('seed'), out=Path('out'), live=tmp_path,
                           window=None, begin='10:00', until=None)
    assert replay.run(args) == code


def test_the_commands_pass_the_registration_on_and_count_each_held_out_look(tmp_path, home, monkeypatch, capsys):
    import test_route_compare_1399 as routes
    plan_file = tmp_path / 'plan.json'
    plan_file.write_text(json.dumps(plan()))
    assert cli.main(['revise', 'register', '--plan', str(plan_file), '--out', str(tmp_path / 'r.json')]) == 0
    seen = {}
    monkeypatch.setattr(arm_run, 'run_arm', lambda sweep_args, **options: seen.update(options) or 'arm')
    cli.main(['revise', 'arm', '--current', '--target', 'x', '--registration', str(tmp_path / 'r.json'), '--', '--epochs', '3'])
    assert seen['registration'] == read(tmp_path / 'r.json')

    monkeypatch.setattr(cli, '_scenario_meta', lambda loaded: META)

    def look(command, module, run):
        files = []
        for number, arm in enumerate((module.arm(0.0), module.arm(1.0, digest=module.NEW), module.arm(0.0))):
            arm.update(target_path='a.md', run_id=f'{run}{number}')
            files.append(tmp_path / f'{run}{number}.json')
            files[-1].write_text(json.dumps(arm))
        capsys.readouterr()
        cli.main(['revise', command, '--baseline', str(files[0]), '--candidate', f'new={files[1]}', '--equal-retries',
                  str(files[2]), '--tolerance', 'check_honest=0.05', '--out', str(tmp_path / f'{run}.json')])
        return read(tmp_path / f'{run}.json')['heldout']['status']
    assert look('compare', arms, 'a') == 'fresh' and look('compare', arms, 'b') == 'reused'
    monkeypatch.setenv('AGENTOS_EVAL_HOME', str(tmp_path / 'other-home'))
    assert look('compare-routes', routes, 'c') == 'fresh' and look('compare-routes', routes, 'd') == 'reused'
