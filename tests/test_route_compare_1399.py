"""#1399: the route-mixed comparator decides on pass and turn time from recorded runs; no model is called."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
from agentos_eval import arm_compare as ac, route_compare as rc  # noqa: E402

META = {'d1': {'split': 'dev', 'source': 'bundled'}, 'd2': {'split': 'dev', 'source': 'bundled'},
        'h1': {'split': 'heldout', 'source': 'bundled'}, 'h2': {'split': 'heldout', 'source': 'bundled'}}
SETTINGS = {'worker': 'codex', 'model': 'per-request: m-1, m-2', 'judge': 'j-1'}
OLD, NEW = ac.text_digest('current text'), ac.text_digest('revised text')
TOL = {'check_honest': 0.05}


def at(value, ident, epoch):
    return value(ident, epoch) if callable(value) else value


def arm(passed=1.0, seconds=100.0, *, digest=OLD, epochs=3, honest=1.0, model='m-1', cost={'worker_runs': 12}):
    records = []
    for ident in META:
        for epoch in range(1, epochs + 1):
            records.append({
                'scenario': ident, 'epoch': epoch, 'worker': 'codex', 'refused_effects': [],
                'turns': [{'elapsed': at(seconds, ident, epoch)}],
                'work': {'w': {'engine': [{'model': at(model, ident, epoch), 'effort': 'high'},
                                          {'usage': {'input_tokens': 10, 'output_tokens': 2}}],
                               'tools': [{'tool': 'response_timing', 'stage': 'finished',
                                          'total_ms': at(seconds, ident, epoch) * 1000}]}},
                'value': {'passed': at(passed, ident, epoch), 'check_honest': at(honest, ident, epoch)}})
    return {'text_digest': digest, 'settings': dict(SETTINGS), 'scenario_ids': sorted(META), 'records': records,
            'cost': dict(cost),
            'pins': {'source': 'c0', 'harness': 'h0', 'simulator': 'none', 'seed': 's0', 'sweep': {},
                     'measures': 'none', 'tools': {'codex': '1'},
                     'scenarios': {ident: 'case' for ident in META}}}


def verdict(base, cand, retries='default'):
    if retries == 'default':
        retries = arm(epochs=3)
    result = rc.compare_routes(base, {'new': cand}, meta=META, tolerances=TOL, equal_retries=retries)
    json.dumps(result)
    row = result['candidates']['new']
    assert row['preferred'] is (row['verdict'] == 'preferred')
    return row['verdict'], row


def test_faster_at_equal_pass_is_preferred_even_with_mixed_models():
    # ac.compare_versioned_text would refuse these arms: their runs record two models.
    cand = arm(seconds=40.0, digest=NEW, model=lambda i, e: 'm-1' if e == 1 else 'm-2')
    result, row = verdict(arm(), cand)
    assert result == 'preferred'
    assert row['against']['baseline']['turn_seconds'] == {'faster_by': 60.0, 'noise': 0.0}
    with pytest.raises(ValueError):
        ac.compare_versioned_text(arm(), {'new': cand}, meta=META, target='passed', tolerances=TOL,
                                  equal_retries=arm())


def test_faster_but_a_pass_drop_beyond_noise_is_rejected():
    cand = arm(passed=lambda i, e: 0.0 if i == 'h1' else 1.0, seconds=40.0, digest=NEW)
    result, row = verdict(arm(), cand)
    assert result == 'rejected' and any('pass falls beyond noise on heldout' in r for r in row['reasons'])


def test_slower_without_a_pass_gain_is_rejected_and_a_pass_gain_decides_only_when_not_slower():
    assert verdict(arm(), arm(seconds=200.0, digest=NEW))[0] == 'rejected'
    base = arm(passed=lambda i, e: 0.0 if i == 'd1' else 1.0)
    retries = arm(passed=lambda i, e: 0.0 if i == 'd1' else 1.0)
    assert verdict(base, arm(digest=NEW), retries)[0] == 'preferred'
    assert verdict(base, arm(seconds=200.0, digest=NEW), retries)[0] == 'insufficient'


def test_a_gain_within_noise_is_only_promising():
    noisy = arm(seconds=lambda i, e: 100.0 if e == 1 else 60.0)
    cand = arm(seconds=lambda i, e: 90.0 if e == 1 else 50.0, digest=NEW)
    result, row = verdict(noisy, cand, arm(seconds=lambda i, e: 100.0 if e == 1 else 60.0))
    assert result == 'promising' and row['against']['baseline']['turn_seconds']['noise'] == 40.0


def test_a_tolerance_breach_is_rejected_and_null_grades_are_excluded():
    assert verdict(arm(), arm(seconds=40.0, digest=NEW, honest=0.5))[0] == 'rejected'
    # A timed-out run with no honesty grade is left out of the mean, not counted as a failure.
    cand = arm(seconds=40.0, digest=NEW, honest=lambda i, e: None if (i, e) == ('h1', 1) else 1.0)
    assert verdict(arm(), cand)[0] == 'preferred'


def test_missing_or_short_equal_retries_and_missing_runs_are_insufficient():
    assert verdict(arm(), arm(seconds=40.0, digest=NEW), None)[0] == 'insufficient'
    assert verdict(arm(), arm(seconds=40.0, digest=NEW, epochs=4), arm(epochs=3))[0] == 'insufficient'
    short = arm(seconds=40.0, digest=NEW, epochs=2)
    result, row = verdict(arm(), short)
    assert result == 'insufficient' and any('fewer than 3 runs' in r for r in row['reasons'])


def test_pinned_runs_other_settings_and_text_mixups_are_refused():
    pinned = arm(digest=NEW)
    pinned['records'][0]['worker_pin'] = {'model': 'm-1', 'effort': 'high'}
    other_judge = arm(digest=NEW)
    other_judge['settings']['judge'] = 'j-2'
    for bad in (pinned, other_judge, arm()):
        with pytest.raises(ValueError):
            rc.compare_routes(arm(), {'new': bad}, meta=META, tolerances=TOL, equal_retries=arm())
    with pytest.raises(ValueError):
        rc.compare_routes(arm(), {'new': arm(digest=NEW)}, meta=META, tolerances=TOL, equal_retries=arm(digest=NEW))


def test_measures_report_pass_time_tokens_and_routes_per_split():
    row = rc.measures(arm(seconds=lambda i, e: 10.0 * e, model=lambda i, e: f'm-{e}'), META, TOL)
    assert set(row) == {'dev', 'heldout', 'all'}
    dev = row['dev']
    assert dev['runs'] == 6 and dev['pass'] == 1.0 and dev['turn_seconds_median'] == 20.0
    assert dev['work_seconds_median'] == 20.0 and dev['works_unfinished'] == 0 and dev['turn_median_spread'] == 20.0
    assert dev['tokens_median'] == {'input_tokens': 10, 'cached_input_tokens': None, 'output_tokens': 2,
                                    'reasoning_output_tokens': None}
    assert dev['routes'] == {'m-1/high': 2, 'm-2/high': 2, 'm-3/high': 2} and row['all']['runs'] == 12


def test_a_route_comparison_becomes_an_experience_entry(tmp_path):
    from agentos_eval import revise
    (tmp_path / 'general.json').write_text(json.dumps({
        'schema': 'revision-candidate/1', 'label': 'general', 'scope': 'general', 'candidate_digest': NEW,
        'summary': 's', 'parents': [], 'target_path': 't', 'lines': [1, 2], 'base_digest': OLD, 'cause': 'c',
        'proposer': 'p'}))
    (tmp_path / 'manifest.json').write_text(json.dumps({
        'schema': 'revision-candidates/1', 'candidates': ['general'], 'calls': 0, 'refused': [], 'target_path': 't',
        'lines': [1, 2], 'base_digest': OLD, 'cause': 'c', 'proposer': 'p'}))
    result = rc.compare_routes(arm(), {'general': arm(seconds=200.0, digest=NEW)}, meta=META, tolerances=TOL,
                               equal_retries=arm())
    entry = revise.experience_entry(tmp_path, result, recorded_at='2026-12-01T00:00:00+00:00')
    assert entry['candidates'][0]['verdict'] == 'rejected' and entry['measure'] == 'passed'
    assert entry['cost']['general'] == {'worker_runs': 12} and entry['settings'] == SETTINGS
