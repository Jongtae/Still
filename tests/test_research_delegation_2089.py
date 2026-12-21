"""#2089: the proposed bounded research delegation, checked without a model against a synthetic plan."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path

import pytest

pytest.importorskip('jsonschema')

from scripts.dev import research_delegation as delegation

ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_PLAN = ROOT / 'tests/fixtures/governance/research-delegation-synthetic-plan.json'
NOW = datetime(2026, 1, 3, tzinfo=timezone.utc)
UNUSED = dict.fromkeys(delegation.BUDGET_KEYS, 0)


def plan():
    return json.loads(SYNTHETIC_PLAN.read_text(encoding='utf-8'))


def record():
    return plan()['iterations'][0]['research_delegation']


def request(**changes):
    return {'effect': 'experiment', 'paths': ['src/personal_agent/prompts/example.md'],
            'data_sources': ['synthetic_scenarios'],
            'needs': {'worker_runs': 9, 'model_calls': 4, 'wall_clock_minutes': 30, 'api_usd': 0}, **changes}


def refusals(rec, req=None, *, used=UNUSED, now=NOW):
    return delegation.step_refusals(rec, req or request(), used=used, now=now)


def check(tmp_path, data, **kwargs):
    path = tmp_path / 'plan.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    return delegation.check_step(path, request(), used=UNUSED, now=NOW, **kwargs)


def test_an_authorised_step_continues_without_another_approval(tmp_path):
    assert check(tmp_path, plan(), in_force=True) == []
    # A later step continues on recorded usage, up to exactly the budget.
    later = {'worker_runs': 51, 'model_calls': 36, 'wall_clock_minutes': 210, 'api_usd': 0}
    assert refusals(record(), used=later) == []
    assert refusals(record(), request(effect='change_proposal', needs=UNUSED)) == []


def test_nothing_is_allowed_until_the_owner_adopts_the_proposal(tmp_path):
    assert check(tmp_path, plan()) == ['not_adopted']


@pytest.mark.parametrize('change', [
    lambda p: p['next_goal'].update(status='owner-activated-goal-ready'),
    lambda p: p['next_goal'].update(id=None),
    lambda p: p['iterations'][0].update(activation_status='proposed'),
    lambda p: p['history'].update(documented_completed_iterations=['SYNTHETIC-RESEARCH-01']),
    lambda p: p['iterations'][0].pop('research_delegation'),
])
def test_only_the_selected_active_goal_carries_a_delegation(tmp_path, change):
    data = plan()
    change(data)
    assert check(tmp_path, data, in_force=True) == ['no_delegation']


@pytest.mark.parametrize('key', ['objective', 'starts_at', 'expires_at', 'allowed', 'budget', 'activated_by'])
def test_missing_scope_budget_end_or_owner_decision_is_refused(key):
    rec = record()
    del rec[key]
    assert refusals(rec) == ['invalid_record']


@pytest.mark.parametrize('group,key', [('allowed', 'paths'), ('allowed', 'data_sources'), ('allowed', 'effects'),
                                       *(('budget', key) for key in delegation.BUDGET_KEYS)])
def test_a_partial_scope_or_budget_is_refused(group, key):
    rec = record()
    del rec[group][key]
    assert refusals(rec) == ['invalid_record']


def test_expiry_and_start_bound_the_delegation():
    assert refusals(record(), now=datetime(2026, 1, 7, 23, 59, tzinfo=timezone.utc)) == []
    assert refusals(record(), now=datetime(2026, 1, 8, tzinfo=timezone.utc)) == ['expired']
    assert refusals(record(), now=datetime(2025, 12, 31, tzinfo=timezone.utc)) == ['not_started']


@pytest.mark.parametrize('changes', [{'expires_at': '2026-01-08T00:00:00'}, {'expires_at': '2025-12-31T00:00:00+00:00'},
                                     {'expires_at': 'later'}])
def test_an_unusable_end_is_refused(changes):
    assert refusals({**record(), **changes}) == ['invalid_record']


def test_pause_revocation_and_proposal_stop_the_next_step():
    owner = record()['activated_by']
    assert refusals({**record(), 'state': 'paused', 'paused_by': owner}) == ['state_paused']
    assert refusals({**record(), 'state': 'revoked', 'revoked_by': owner}) == ['state_revoked']
    assert refusals({**record(), 'state': 'proposed'}) == ['state_proposed']


@pytest.mark.parametrize('path,reason', [
    ('src/personal_agent/other.py', 'path_outside_scope'),
    ('src/personal_agent/prompts_other.md', 'path_outside_scope'),
    ('docs/example.en.md.bak', 'path_outside_scope'),
    ('src/personal_agent/prompts/../other.py', 'path_invalid'),
    ('/etc/hosts', 'path_invalid'),
    ('src/personal_agent/prompts/', 'path_invalid'),
])
def test_a_candidate_outside_the_paths_is_refused(path, reason):
    assert refusals(record(), request(paths=['src/personal_agent/prompts/example.md', path])) == [reason]


@pytest.mark.parametrize('path', ['delivery-plan.yaml', 'Delivery-Plan.yaml', 'docs/goal-execution-contract.en.md',
                                  'scripts/dev/research_delegation.py', 'schemas/dev/research-delegation-v1.schema.json',
                                  'evals/agentos_eval/arm_compare.py', 'src/personal_agent/arm_verdict.py'])
def test_a_candidate_never_changes_its_own_authority_or_evaluation(path):
    rec = record()
    rec['allowed']['paths'] += [path, path.split('/')[0] + '/']
    assert delegation.record_errors(rec) == []
    assert refusals(rec, request(paths=[path])) == ['path_protected']


def test_every_protected_path_exists():
    """A renamed file must not silently lose its protection."""
    assert [path for path in delegation.PROTECTED if not (ROOT / path).exists()] == []


@pytest.mark.parametrize('effect', ['merge', 'install', 'restart', 'live_observation'])
def test_other_authorities_can_be_neither_used_nor_delegated_here(effect):
    assert refusals(record(), request(effect=effect)) == ['effect_outside_scope']
    rec = record()
    rec['allowed']['effects'].append(effect)
    assert refusals(rec, request(effect=effect)) == ['invalid_record']


def test_an_undeclared_data_source_is_refused():
    assert refusals(record(), request(data_sources=['synthetic_scenarios', 'owner_replay'])) == ['data_source_outside_scope']


def test_budget_is_a_hard_total_and_unknown_usage_is_not_zero():
    assert refusals(record(), used={**UNUSED, 'worker_runs': 52}) == ['budget_exceeded_worker_runs']
    assert refusals(record(), used={**UNUSED, 'model_calls': None}) == ['usage_unknown_model_calls']
    assert refusals(record(), used=None) == ['usage_unknown_worker_runs', 'usage_unknown_model_calls',
                                             'usage_unknown_wall_clock_minutes']
    paid = request(needs={**request()['needs'], 'api_usd': 0.01})
    assert refusals(record(), paid) == ['budget_exceeded_api_usd']
    for bad in ({'worker_runs': 1}, {**UNUSED, 'worker_runs': -1}, {**UNUSED, 'worker_runs': float('nan')}):
        assert refusals(record(), request(needs=bad)) == ['needs_unknown']


@pytest.mark.parametrize('amount', [float('nan'), float('inf'), -1, None, '5'])
def test_a_budget_without_a_finite_amount_is_refused(amount):
    rec = record()
    rec['budget']['api_usd'] = amount
    assert refusals(rec) == ['invalid_record']


def test_a_change_proposal_names_its_files():
    assert refusals(record(), request(effect='change_proposal', paths=[])) == ['paths_missing']


def test_the_command_reads_the_reviewed_plan_and_grants_nothing_today(tmp_path):
    """The real repository: no request is in scope, whatever the working copy says."""
    path = tmp_path / 'request.json'
    path.write_text(json.dumps({**request(), 'used': UNUSED}), encoding='utf-8')
    out = io.StringIO()
    with redirect_stdout(out):
        code = delegation.main([str(path)])
    assert code == 1
    assert json.loads(out.getvalue())['within_scope'] is False


def test_delegations_recorded_in_the_real_plan_are_well_formed():
    data = json.loads((ROOT / 'delivery-plan.yaml').read_text(encoding='utf-8'))
    for item in data['iterations']:
        if 'research_delegation' in item:
            assert delegation.record_errors(item['research_delegation']) == [], item['id']
