"""Model-free replay of the incident's refusal shapes using only synthetic inputs."""
from collections import Counter

from personal_agent import agent_runtime as runtime
from personal_agent.bounded_execution import AgentOSMcpTools
from personal_agent.decision import OUTCOME_DECIDED, StructuredDecision, fixture_confidence
from personal_agent.skills import SkillLibrary
from test_agency_loop import CFG
from test_check_plan_1201 import capabilities, plain, planning_run
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_line_terms_1838 import judge
from test_skill_methods import GitHub, METHODS, REPO, SKILL


def test_synthetic_refusal_shapes_complete_on_the_first_call(case):
    c = case
    owner = c.store.enqueue('Review every 7 days.', 'replay-1918', owner_typed=True)
    handle = c.service.line_handler(c.store.job(owner))
    line = handle({'action': 'open', 'task': 'Observe a fixture', 'report_promise': 'Report changes'})['line_id']

    def change(action, **args):
        return handle({'action': action, 'line': line, **args})

    caps = runtime.Capabilities(c.store, None, CFG, '', owner, lambda *args: None)
    bridge = AgentOSMcpTools(caps)
    counts = Counter()
    bridge.call('search_conversation', {'query': 'fixture', 'extra_hint': 'synthetic'})
    # #2014: more exchanges than one page holds is answered with one page.
    assert len(bridge.call('search_conversation', {'query': 'fixture', 'limit': 50})['exchanges']) <= 10
    counts['invalid_arguments'] += 1

    draft = {'target': 'Observe a fixture', 'largest_loss': 'One missing reading', 'horizon': '2027-12-31',
             'summary': 'Review the readings weekly.'}
    def extract(context, question, schema):
        assert context.purpose == 'line-review-cadence'
        return StructuredDecision(OUTCOME_DECIDED, {'review_every_days': 7}, fixture_confidence())

    engine = c.service.decision_judge.engine
    c.service.use_decision_engine(judge(structured=extract))
    assert change('draft_terms', **draft)['terms']['review_every_days'] == 7
    counts['terms_invalid'] += 1

    change('read')
    assert change('draft_terms', **{**draft, 'summary': 'Check this updated draft.'})['terms']['version'] == 2
    counts['terms_version_conflict'] += 1
    c.service.use_decision_engine(engine)

    assert change('revise', open_matters='Review these readings')['version'] == 2
    counts['line_version_required'] += 1

    row = plain(c, owner, line)
    run = planning_run(c, row)
    check_bridge = AgentOSMcpTools(capabilities(c, run))
    assert check_bridge.call('update_check_state', {'preparation_id': row['id'], 'patch': '{}'})['state'] == 'skipped'
    counts['check_inactive'] += 1

    decision = change('decide', claim='The fixture is stable', expectation='The next reading matches',
                      settle_after=str(c.clock[0] - 30))
    assert decision['settle_after_normalized'] and decision['settle_after'] > c.clock[0]
    counts['line_decision_invalid'] += 1

    mixed = change('revise', expected_version='2', rule_scope='today', rule='Take one reading today',
                   open_matters='Record all readings')
    assert mixed['version'] == 3 and mixed['today_rules'] == ['Take one reading today']
    counts['line_invalid_rule_scope'] += 1

    sentence = 'Review ' + 'each available reading, ' * 7 + 'in sequence.'
    assert change('revise', expected_version='3', rule=f'{sentence} {sentence}')['rules'] == [sentence, sentence]
    counts['line_invalid_rules'] += 1

    library = SkillLibrary(c.store, transport=GitHub())
    for method in METHODS:
        library.install(f'https://github.com/{REPO}/tree/main/skills/{method}')
    library.set_enabled(True)
    caps = runtime.Capabilities(c.store, None, CFG, '', owner, lambda *args: None, skills=library.binding())
    for skill in ['agentos/agentos-management', *(SKILL[method] for method in METHODS)]:
        assert caps.execute('skill_load', {'skill': skill})['skill'] == skill
    counts['skill_limit'] += 1

    assert counts == Counter(invalid_arguments=1, terms_invalid=1, terms_version_conflict=1,
                             line_version_required=1, check_inactive=1, line_decision_invalid=1,
                             line_invalid_rule_scope=1, line_invalid_rules=1, skill_limit=1)
