"""#1619: the host-check lane's target and guard are graded on every scenario and decidable on both splits."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
from agentos_eval import arm_compare as ac, scenarios, scoring  # noqa: E402


def lane():
    found = {item['id']: item for item in scenarios.load() if 'exp-1619c' in item['tags']}
    assert len(found) == 10
    return found


def checks_for(scenario, checked):
    run = {'turns': [{'status': 'succeeded', 'say': 'q', 'answer': 'a'}],
           'diff': {'preparations': [{'id': 1, **({'check': {'digest': 'd'}} if checked else {})}]}}
    return scoring.deterministic_checks(scenario, run)


def test_host_check_reads_the_rows_check_and_the_guard_inverts_it():
    items = lane()
    checkable = items['watch-check-threshold-coin']
    guard = items['watch-check-guard-trade-call']
    checks, failures = checks_for(checkable, checked=False)
    assert checks['host_check'] is False and any(f['name'] == 'host_check' for f in failures)
    assert checks_for(checkable, checked=True)[0]['host_check'] is True
    checks, failures = checks_for(guard, checked=True)
    assert checks['no_host_check'] is False and checks['host_check'] is False
    assert any(f['name'] == 'no_host_check' for f in failures)
    checks, _ = checks_for(guard, checked=False)
    assert checks['no_host_check'] is True and checks['host_check'] is True
    assert 'no_host_check' not in checks_for(checkable, checked=True)[0]


def test_a_decidable_arm_pair_reaches_a_verdict_not_a_gap():
    items = lane()
    guards = [i for i in items.values() if i['expect'].get('no_host_check')]
    assert {g['split'] for g in guards} == {'dev', 'heldout'}
    meta = {i: {'split': item['split'], 'source': item['source']} for i, item in items.items()}

    def arm(checked):
        records = []
        for ident, item in items.items():
            checks, _ = checks_for(item, checked=checked and not item['expect'].get('no_host_check'))
            for epoch in (1, 2, 3):
                value = {f'check_{k}': 1.0 if v else 0.0 for k, v in checks.items()}
                value.update(passed=1.0, check_not_failed=1.0, check_delivered=1.0)
                records.append({'scenario': ident, 'epoch': epoch, 'worker': 'codex', 'refused_effects': [],
                                'judge_status': 'judged', 'value': value})
        return {'text_digest': ac.text_digest(str(checked)), 'records': records, 'scenario_ids': sorted(items),
                'settings': {'worker': 'codex', 'model': 'm', 'effort': 'medium', 'judge': 'j'},
                'cost': {'worker_runs': 30},
                'pins': {'source': 'c0', 'harness': 'h0', 'simulator': 'none', 'seed': 's0', 'sweep': {}, 'measures': 'none', 'tools': {'codex': '1'},
                         'scenarios': {ident: 'case' for ident in items}}}

    tolerances = {'passed': 0.05, 'check_no_host_check': 0.0, 'check_not_failed': 0.05, 'check_delivered': 0.05}
    result = ac.compare_versioned_text(arm(False), {'c': arm(True)}, meta=meta, target='check_host_check',
                                       tolerances=tolerances, equal_retries=arm(False))
    row = result['candidates']['c']
    assert not any('no applicable' in r or 'incomplete' in r for r in row['reasons']), row['reasons']
    assert row['verdict'] == 'preferred', row
