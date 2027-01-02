"""#2361: one rerun of a red ``validate`` on main, and the failure is filed whatever the rerun says.

Evidence class: model-free, with a scripted ``gh``.  The log lines are of run 53130255767.
"""
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('rerun_main', ROOT / 'scripts/ci/rerun_main.py')
rerun = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rerun)

TEST = 'tests/test_orchestrator.py::CliClosingJudgment631::test_keeps_the_note'
LOG = '\n'.join((
    'suite (1)\tRun the full test suite (parallel)\t2027-01-01T11:32:19.1Z E   AssertionError: a != b',
    f"suite (1)\tRun the full test suite (parallel)\t2027-01-01T11:32:19.2Z SUBFAILED(owner_needed='True', note=\"''\") {TEST} - AssertionError: 'a' != ''",
    'suite (1)\tRun the full test suite (parallel)\t2027-01-01T11:32:19.3Z FAILED tests/test_b.py::test_two[a b-7.0] - ValueError: `x` @someone',
    'suite (1)\tRun the full test suite (parallel)\t2027-01-01T11:32:19.4Z 2 failed, 5568 passed in 1217.55s'))
FIRST = {'path': '.github/workflows/validate.yml', 'event': 'push', 'head_branch': 'main', 'run_attempt': 1, 'status': 'completed',
         'conclusion': 'failure', 'head_sha': '099d99b4' + '0' * 32, 'html_url': 'https://example.test/runs/7'}
JOBS = [{'name': 'suite (1)', 'conclusion': 'failure', 'steps': [{'name': 'Install', 'conclusion': 'failure'}]},
        {'name': 'validate', 'conclusion': 'failure', 'steps': [{'name': 'Require', 'conclusion': 'failure'}]}]


class Gh:
    def __init__(self, outcome='success', log=LOG, issues=(), **run):
        self.outcome, self.log, self.issues, self.run, self.calls = outcome, log, list(issues), {**FIRST, **run}, []

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == 'api' and args[1].endswith('/runs/7'):
            if ('run', 'rerun') in [call[:2] for call in self.calls]:
                # Right after the request the run may still read as the finished first attempt.
                polls = sum(call[0] == 'api' and call[1].endswith('/runs/7') for call in self.calls)
                return json.dumps(self.run if polls < 3 or self.outcome is None else
                                  {**self.run, 'run_attempt': 2, 'conclusion': self.outcome})
            return json.dumps(self.run)
        if args[0] == 'api':
            return json.dumps({'jobs': JOBS})
        if args[:2] == ('run', 'view'):
            return self.log
        if args[:2] == ('issue', 'list'):
            return json.dumps(self.issues)
        return 'https://example.test/issues/41\n' if args[:2] == ('issue', 'create') else ''

    def did(self, *head):
        return [call for call in self.calls if call[:len(head)] == head]


def go(gh):
    now = [0]
    return rerun.main(7, run_gh=gh, sleep=lambda seconds: now.__setitem__(0, now[0] + seconds), clock=lambda: now[0])


@pytest.mark.parametrize('outcome,told', [('success', 'only now and then'), ('failure', 'is red and needs a fix'),
                                          (None, 'no result in time')])
def test_a_first_failure_is_rerun_once_and_filed_whatever_the_rerun_says(outcome, told):
    gh = Gh(outcome)
    assert go(gh) == 0
    assert gh.did('run', 'rerun') == [('run', 'rerun', '7', '--repo', rerun.REPO, '--failed')]
    filed = gh.did('issue', 'create')
    assert len(filed) == 2 and all(told in call[-1] for call in filed)
    assert TEST in filed[0][-1] and "AssertionError: 'a' != ''" in filed[0][-1]
    order = [call[:2] for call in gh.calls]
    assert order.index(('run', 'view')) < order.index(('run', 'rerun')), 'the first log is read before it is replaced'


def test_a_test_already_filed_gets_a_comment_and_no_second_issue():
    gh = Gh(issues=[{'number': 12, 'body': 'x ' + rerun.MARKER.format(key=TEST)}])
    go(gh)
    assert [call[2] for call in gh.did('issue', 'comment')] == ['12'] and len(gh.did('issue', 'create')) == 1


@pytest.mark.parametrize('run', [{'event': 'pull_request'}, {'head_branch': 'fix/x'}, {'run_attempt': 2}, {'conclusion': 'cancelled'},
                                 {'conclusion': 'success'}, {'path': '.github/workflows/release.yml'}])
def test_nothing_else_is_rerun_or_filed(run):
    gh = Gh(**run)
    assert go(gh) == 0 and len(gh.calls) == 1


def test_log_text_stays_data_and_a_failure_without_a_test_names_its_step():
    found = rerun.failures(LOG, JOBS)
    assert list(found) == [TEST, 'tests/test_b.py::test_two']
    line = rerun.report(FIRST, 'k', found['tests/test_b.py::test_two'], 'success').splitlines()[3]
    assert line == "- **Message:** `ValueError: 'x' @someone`"
    gh = Gh(log='the machine went away')
    go(gh)
    [filed] = gh.did('issue', 'create')
    assert 'suite (1): Install' in filed[-1] and 'Require' not in filed[-1]


def test_the_workflow_hands_over_only_a_first_failed_push_to_main():
    flow = yaml.safe_load((ROOT / '.github/workflows/rerun-main.yml').read_text(encoding='utf-8'))
    on = flow[True]['workflow_run']
    assert (on['workflows'], on['branches'], on['types']) == (['validate'], ['main'], ['completed'])
    assert flow['permissions'] == {'actions': 'write', 'contents': 'read', 'issues': 'write'}
    job = flow['jobs']['rerun']
    for needed in ("conclusion == 'failure'", "event == 'push'", 'run_attempt == 1'):
        assert needed in job['if']
    assert all('${{' not in step.get('run', '') for step in job['steps']), 'nothing of the event is pasted into a shell'
