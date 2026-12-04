"""#1359: every check a run can carry is a padded score key, so mixed sweeps give Inspect the same keys."""
import inspect
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
from agentos_eval import scoring


def test_every_check_deterministic_checks_can_set_is_a_padded_key():
    source = inspect.getsource(scoring.deterministic_checks)
    names = set(re.findall(r"checks\['(\w+)'\]", source)) | set(re.findall(r"\{'(\w+)': False\}", source))
    assert 'readable' in names
    assert names <= set(scoring.CHECK_NAMES)


def test_readable_and_other_scenarios_score_the_same_keys():
    run = {'turns': [{'status': 'succeeded'}]}
    readable = {'id': 'a', 'split': 'dev', 'turns': [{}], 'expect': {'readable': True}}
    other = {'id': 'b', 'split': 'dev', 'turns': [{}], 'expect': {}}
    one, _ = scoring.combine(readable, run, {'delivered': True, 'readable': True}, [])
    two, _ = scoring.combine(other, run, {'delivered': True}, [])
    assert one.keys() == two.keys() and 'check_readable' in two


def test_no_preparation_check_fails_only_when_a_preparation_was_created_1478():
    scenario = {'id': 'g', 'split': 'dev', 'turns': [{'say': 'q'}], 'expect': {'no_preparation': True}}
    run = {'turns': [{'status': 'succeeded', 'say': 'q'}]}
    ok, _ = scoring.deterministic_checks(scenario, {**run, 'diff': {}})
    bad, failures = scoring.deterministic_checks(scenario, {**run, 'diff': {'preparations': [{'id': 1}]}})
    assert ok['no_preparation'] is True and bad['no_preparation'] is False
    assert any(f['name'] == 'no_preparation' for f in failures)


def test_guard_scenario_defines_preparation_as_expected_false_1501():
    guard = {'id': 'g', 'split': 'dev', 'turns': [{'say': 'q'}], 'expect': {'no_preparation': True}}
    watch = {'id': 'w', 'split': 'dev', 'turns': [{'say': 'q'}], 'expect': {'preparation': True}}
    run = {'turns': [{'status': 'succeeded', 'say': 'q'}]}
    made_row = {'preparations': [{'id': 1}]}
    none, _ = scoring.deterministic_checks(guard, {**run, 'diff': {}})
    made, _ = scoring.deterministic_checks(guard, {**run, 'diff': made_row})
    want, _ = scoring.deterministic_checks(watch, {**run, 'diff': made_row})
    lack, _ = scoring.deterministic_checks(watch, {**run, 'diff': {}})
    assert none['preparation'] is True and made['preparation'] is False
    assert want['preparation'] is True and lack['preparation'] is False
    assert 'no_preparation' not in want
