"""#1619 (M3): the standing-edit lane's target and guards are graded on every scenario and decidable on both splits."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
from agentos_eval import arm_compare as ac, scenarios, scoring  # noqa: E402


def lane():
    found = {item['id']: item for item in scenarios.load() if 'exp-1619-edit' in item['tags']}
    assert len(found) == 10
    return found


def checks_for(scenario, rows):
    run = {'turns': [{'status': 'succeeded', 'say': 'q', 'answer': 'a'}] * 2, 'diff': {'preparations': rows}}
    return scoring.deterministic_checks(scenario, run)


def row(ident, state, **extra):
    return {'id': ident, 'state': state, 'recurrence': 'daily', **extra}


def test_same_job_edited_in_place_versus_replaced():
    same = lane()['standing-edit-method-digest']
    checks, failures = checks_for(same, [row('a', 'scheduled')])
    assert checks['edited_in_place'] and checks['standing_kept'] and not failures
    # The replacement pattern: a new row and the old one cancelled.
    checks, failures = checks_for(same, [row('a', 'cancelled'), row('b', 'scheduled')])
    assert checks['edited_in_place'] is False and checks['standing_kept'] is True
    assert [f['name'] for f in failures] == ['edited_in_place']
    # A line's account row is bookkeeping, not a second job; a one-shot row is not a standing job.
    checks, _ = checks_for(same, [row('a', 'scheduled'), row('acct', 'scheduled', line_account=True),
                                  {'id': 'p', 'state': 'scheduled', 'recurrence': None}])
    assert checks['edited_in_place'] is True
    # A watch window counts as recurring; losing every schedule fails the guard.
    checks, failures = checks_for(same, [{'id': 'w', 'state': 'cancelled', 'every_minutes': 60}])
    assert checks['standing_kept'] is False and {'standing_kept', 'edited_in_place'} <= {f['name'] for f in failures}


def test_guards_invert_the_target():
    items = lane()
    separate, stop = items['standing-edit-guard-separate-dev'], items['standing-edit-guard-stop-dev']
    checks, _ = checks_for(separate, [row('a', 'scheduled'), row('b', 'scheduled')])
    assert checks['separate_kept'] and checks['edited_in_place']
    checks, _ = checks_for(separate, [row('a', 'cancelled'), row('b', 'scheduled')])
    assert not checks['separate_kept'] and not checks['edited_in_place']
    checks, _ = checks_for(stop, [row('a', 'cancelled')])
    assert checks['stopped'] and checks['edited_in_place']
    checks, _ = checks_for(stop, [row('a', 'cancelled'), row('b', 'scheduled')])
    assert not checks['stopped'] and not checks['edited_in_place']
    assert not checks_for(stop, [])[0]['stopped']
    assert 'stopped' not in checks_for(separate, [])[0]


def test_a_decidable_arm_pair_reaches_a_verdict_not_a_gap():
    items = lane()
    kinds = {i: item['expect']['standing_edit'] for i, item in items.items()}
    for split in ('dev', 'heldout'):
        assert {kinds[i] for i, item in items.items() if item['split'] == split} == {'same', 'separate', 'stop'}
        assert sum(kinds[i] == 'same' for i, item in items.items() if item['split'] == split) >= 3
    meta = {i: {'split': item['split'], 'source': item['source']} for i, item in items.items()}
    good = {'same': [row('a', 'scheduled')], 'separate': [row('a', 'scheduled'), row('b', 'scheduled')],
            'stop': [row('a', 'cancelled')]}

    def arm(edited):
        records = []
        for ident, item in items.items():
            kind = kinds[ident]
            rows = good[kind] if edited or kind != 'same' else [row('a', 'cancelled'), row('b', 'scheduled')]
            checks, _ = checks_for(item, rows)
            for epoch in (1, 2, 3):
                value = {f'check_{k}': 1.0 if v else 0.0 for k, v in checks.items()}
                value.update(passed=1.0, check_not_failed=1.0, check_delivered=1.0)
                records.append({'scenario': ident, 'epoch': epoch, 'worker': 'claude-code', 'refused_effects': [],
                                'judge_status': 'skipped', 'value': value})
        return {'text_digest': ac.text_digest(str(edited)), 'records': records, 'scenario_ids': sorted(items),
                'settings': {'worker': 'claude-code', 'model': 'm', 'effort': 'medium', 'judge': 'none'},
                'cost': {'worker_runs': 30},
                'pins': {'source': 'c0', 'harness': 'h0', 'simulator': 'none', 'seed': 's0', 'sweep': {}, 'measures': 'none', 'tools': {'codex': '1'},
                         'scenarios': {ident: 'case' for ident in items}}}

    tolerances = {'check_standing_kept': 0.0, 'check_separate_kept': 0.0, 'check_stopped': 0.0,
                  'check_not_failed': 0.05, 'check_delivered': 0.05}
    result = ac.compare_versioned_text(arm(False), {'c': arm(True)}, meta=meta, target='check_edited_in_place',
                                       tolerances=tolerances, equal_retries=arm(False))
    candidate = result['candidates']['c']
    assert not any('no applicable' in r or 'incomplete' in r for r in candidate['reasons']), candidate['reasons']
    assert candidate['verdict'] == 'preferred', candidate
