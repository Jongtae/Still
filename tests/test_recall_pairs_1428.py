"""#1428 synthetic recall held-out split: format, labels and the lexical baseline, model-free.

Reuse review: N/A for fixture content and assertions: no runtime component, dependency
or retrieval case. Adopts the existing recall_pairs loader and the real FTS5 arms.
"""
import importlib.util
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
sys.path.insert(0, str(ROOT))
from agentos_eval import recall_pairs as pairs  # noqa: E402

RECALL = ROOT / 'evals/recall'
FIXTURE = RECALL / 'recall-pairs-1428.json'


def module(name):
    spec = importlib.util.spec_from_file_location(name, RECALL / f'{name}.py')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


@pytest.fixture(scope='module')
def data():
    return pairs.load(FIXTURE)


def test_builder_output_is_committed_bytes():
    assert module('build_1428').render() == FIXTURE.read_bytes()


def test_every_case_is_heldout_labelled_and_balanced(data):
    measure = module('measure_1428')
    assert len(data['cases']) == 30
    assert {case['split'] for case in data['cases']} == {'heldout'}
    counts = Counter(measure.pattern(case) for case in data['cases'])
    assert counts == {'earlier-day': 8, 'cross-language': 8, 'paraphrase': 7, 'trap': 7}


def test_trap_cases_name_withheld_rows_and_others_name_none(data):
    for case in data['cases']:
        is_trap = case['note'].startswith('[pattern:trap]')
        assert bool(case['traps']) == is_trap
        assert case['needed'] and not set(case['needed']) & set(case['traps'])


def test_earlier_day_facts_sit_before_the_newer_rows(data):
    refs = [row['ref'] for row in data['rows']]
    early = [refs.index(ref) for case in data['cases'] if case['note'].startswith('[pattern:earlier-day]')
             for ref in case['needed']]
    assert max(early) < 8 and refs.index('f1428-0000') >= 8
    assert len(refs) - max(early) > 500


def test_lexical_baseline_by_pattern_is_deterministic_and_traps_stay_out():
    result = module('measure_1428').measure()
    lexical = result['arms']['lexical']['by_pattern']
    assert {name: (m['needed_hit'], m['needed_total']) for name, m in lexical.items()} == {
        'earlier-day': (8, 8), 'cross-language': (0, 8), 'paraphrase': (0, 7), 'trap': (7, 7)}
    for arm in result['arms'].values():
        assert all(m['trap_cases'] == 0 for m in arm['by_pattern'].values())
