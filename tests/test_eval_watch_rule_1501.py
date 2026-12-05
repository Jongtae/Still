"""#1501: the watch lane's scenario set is decidable: its target and guard measures apply on both splits."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
from agentos_eval import arm_compare as ac, scenarios, scoring  # noqa: E402

LANE = ('line-cancel-watch', 'line-change-watch-time', 'switch-fact-and-watch-share-a-limit', 'watch-real-page-release',
        'watch-real-page-go', 'watch-guard-one-off-question-dev', 'line-change-stock-time',
        'switch-change-one-of-two-watches', 'watch-real-page-kernel', 'watch-real-page-node',
        'watch-guard-one-off-question')


def lane():
    found = {item['id']: item for item in scenarios.load() if item['id'] in LANE}
    assert sorted(found) == sorted(LANE)
    return found


def checks_for(scenario, prepared):
    run = {'turns': [{'status': 'succeeded', 'say': 'q', 'answer': 'a'}],
           'diff': {'preparations': [{'id': 1}] if prepared else []}}
    return scoring.deterministic_checks(scenario, run)[0]


def test_target_is_defined_on_every_scenario_and_guard_on_both_splits():
    items = lane()
    for item in items.values():
        assert 'preparation' in checks_for(item, prepared=False)
    guards = [i for i in items.values() if i['expect'].get('no_preparation')]
    watches = [i for i in items.values() if i['expect'].get('preparation') or i['id'].startswith(('line-', 'switch-'))]
    assert {g['split'] for g in guards} == {'dev', 'heldout'}
    assert len(watches) >= 8


def test_a_decidable_arm_pair_reaches_a_verdict_not_a_gap():
    items = lane()
    meta = {i: {'split': item['split'], 'source': item['source']} for i, item in items.items()}

    def arm(prepared):
        records = []
        for ident, item in items.items():
            guard = bool(item['expect'].get('no_preparation'))
            checks = checks_for(item, prepared=prepared and not guard)
            for epoch in (1, 2, 3):
                value = {f'check_{k}': 1.0 if v else 0.0 for k, v in checks.items()}
                value.update(passed=1.0, check_not_failed=1.0, check_delivered=1.0)
                records.append({'scenario': ident, 'epoch': epoch, 'worker': 'codex', 'refused_effects': [],
                                'judge_status': 'judged', 'value': value})
        return {'text_digest': ac.text_digest(str(prepared)), 'records': records, 'scenario_ids': sorted(items),
                'settings': {'worker': 'codex', 'model': 'm', 'effort': 'medium', 'judge': 'j'},
                'cost': {'worker_runs': 33}}

    tolerances = {'passed': 0.05, 'check_no_preparation': 0.0, 'check_not_failed': 0.05, 'check_delivered': 0.05}
    result = ac.compare_versioned_text(arm(False), {'c': arm(True)}, meta=meta, target='check_preparation',
                                       tolerances=tolerances, equal_retries=arm(False))
    row = result['candidates']['c']
    assert not any('no applicable' in r or 'incomplete' in r for r in row['reasons']), row['reasons']
