"""#1795: the SPAB harness reads its own results correctly and names only tests that exist.

Evidence class: model-free. Nothing here asserts a desired product behavior for the gap cases: the
scenarios record what Still does, and these tests only hold the harness itself (index parsing, snapshots,
scenario output shape).
"""
import ast
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'evals'))

import spab_index_1795 as index  # noqa: E402

JUNIT = '''<testsuites><testsuite>
<testcase classname="tests.test_a.TestA" name="test_ok"/>
<testcase classname="tests.test_a" name="test_param[x]"/>
<testcase classname="tests.test_a" name="test_param[y]"><failure message="boom"/></testcase>
<testcase classname="tests.test_b" name="test_skipped"><skipped/></testcase>
</testsuite></testsuites>'''


def test_junit_results_map_to_passed_failed_skipped_and_missing():
    wanted = ['tests/test_a.py::test_ok', 'tests/test_a.py::test_param', 'tests/test_b.py::test_skipped',
              'tests/test_a.py::test_renamed']
    assert index.results_from_junit(JUNIT, wanted) == {
        'tests/test_a.py::test_ok': 'passed', 'tests/test_a.py::test_param': 'failed',
        'tests/test_b.py::test_skipped': 'skipped', 'tests/test_a.py::test_renamed': 'missing'}


@pytest.mark.parametrize('results,status', [({'a': 'passed'}, 'tests_pass'), ({'a': 'passed', 'b': 'missing'}, 'tests_broken'),
                                            ({'a': 'failed'}, 'tests_broken'), ({'a': 'skipped'}, 'tests_skipped')])
def test_a_case_passes_only_when_every_named_test_passes(results, status):
    assert index.case_status({'tests': list(results)}, results) == status


def test_a_case_with_no_test_is_reported_as_no_test():
    assert index.case_status({'tests': []}, {}) == 'no_test'


def test_every_case_names_only_tests_that_exist_and_all_twelve_are_listed():
    cases = index.load_cases()
    assert [case['id'] for case in cases] == [f'{n:02d}' for n in range(1, 13)]
    for case in cases:
        for test in case['tests']:
            path, name = test.split('::')
            names = {node.name for node in ast.walk(ast.parse((ROOT / path).read_text())) if isinstance(node, ast.FunctionDef)}
            assert name in names, test


def test_the_index_runs_a_case_through_pytest_and_reports_it():
    [row] = index.run_index({'04'})
    assert row['id'] == '04' and row['status'] == 'tests_pass' and len(row['tests']) == 4


def test_snapshot_and_delta_see_a_reaction_to_a_change():
    import spab_scenarios_1795 as scen
    from personal_agent.quickstart_store import QuickStore
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        store = QuickStore(Path(folder) / 'data')
        before = scen.snapshot(store)
        assert scen.delta(before, scen.snapshot(store)) == ({}, {})
        store.enqueue('안녕', 'web-1', owner_typed=True)
        store.save_memory('profile.x', 'y')
        tables, tools = scen.delta(before, scen.snapshot(store))
        assert tables['jobs'] == 1 and tables['memories'] == 1


def test_an_in_place_change_to_a_job_is_seen_and_a_memory_write_alone_is_not_a_reaction():
    import spab_scenarios_1795 as scen
    from personal_agent.quickstart_store import QuickStore
    import tempfile
    with tempfile.TemporaryDirectory() as folder:
        store = QuickStore(Path(folder) / 'data')
        job = store.enqueue('안녕', 'web-1', owner_typed=True)
        before = scen.snapshot(store)
        with store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (job,))
        tables, tools = scen.delta(before, scen.snapshot(store))
        assert tables == {'jobs_changed': 1} and scen.reacted(tables, tools)
    assert not scen.reacted({'memories': 1}, {})
    assert scen.reacted({'memories': 1}, {'premise_link': 1})


def test_the_scenarios_return_their_observation_fields():
    import spab_scenarios_1795 as scen
    out = scen.run_all()
    for row in out['01_later_conversation']:
        assert {'dependent_told', 'carried_unrelated_told', 'fact_current'} <= set(row)
    assert {'impact_detected', 'table_growth', 'tool_event_growth'} <= set(out['03'])
    six = out['06']
    assert six['steer_received_after_calls'] == 1 and six['executed_total'] == 2  # the batch ran as scripted
    assert {'effect_calls_after_steer', 'steer_events', 'steer_reached_next_model_turn'} <= set(six)
    assert {'run_told_strategy_changed', 'run_request_has_new_key_info'} <= set(out['10'])
    assert {'after_page_read', 'no_page_read'} <= set(out['11'])
    json.dumps(out)
