"""#1935: a structured judgment sends a schema the owner's route accepts, and the test double refuses one it would not."""
import pytest

from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.decision import (OUTCOME_DECIDED, DecisionContext, FixtureDecisionEngine, StructuredDecision,
                                     fixture_confidence, strict_schema_gap)

PATHS = ['$.summary.total', '$.summary.cash']
NOTHING = dict.fromkeys(('total_value', 'cash', 'realised_pnl', 'open_pnl', 'net_external_flow'))


def judge(answer):
    return ConversationJudgments(FixtureDecisionEngine(
        structured=lambda *_args: StructuredDecision(OUTCOME_DECIDED, answer, fixture_confidence())))


@pytest.mark.parametrize('answer, kept', [
    ({**NOTHING, 'total_value': PATHS[0], 'cash': PATHS[1]}, {'total_value': PATHS[0], 'cash': PATHS[1]}),
    ({'total_value': PATHS[0]}, {'total_value': PATHS[0]}),
    ({**NOTHING, 'cash': PATHS[1]}, None),
    (NOTHING, None),
    ({**NOTHING, 'total_value': '$.made.up'}, None),
])
def test_an_unclear_figure_is_null_and_is_not_mapped(answer, kept):
    assert judge(answer).ledger_map('work', '/balance', PATHS) == kept


@pytest.mark.parametrize('answer, days', [({'review_every_days': 7}, 7), ({'review_every_days': None}, None), ({}, None)])
def test_an_unclear_cadence_is_null(answer, days):
    assert judge(answer).line_review_cadence('Review it every 7 days.', work_id='work') == days


TEXT = {'type': 'string'}


@pytest.mark.parametrize('schema, gap', [
    ({'type': 'object', 'properties': {'a': TEXT}, 'required': ['a'], 'additionalProperties': False}, None),
    ({'type': 'object', 'properties': {'a': TEXT}, 'additionalProperties': False}, '$'),
    ({'type': 'object', 'properties': {'a': TEXT}, 'required': ['a']}, '$'),
    ({'type': 'object', 'required': ['a'], 'additionalProperties': False, 'properties': {
        'a': {'type': 'array', 'items': {'type': 'object', 'properties': {'b': TEXT}, 'additionalProperties': False}}}},
     '$.a.items'),
])
def test_the_fixture_engine_refuses_what_a_strict_route_refuses(schema, gap):
    assert strict_schema_gap(schema) == gap
    engine = FixtureDecisionEngine(structured=lambda *_args: StructuredDecision(OUTCOME_DECIDED, {}, fixture_confidence()))
    if gap:
        with pytest.raises(ValueError, match='strict route'):
            engine.structured(DecisionContext('fixture'), 'question', schema)
    else:
        assert engine.structured(DecisionContext('fixture'), 'question', schema).outcome == OUTCOME_DECIDED
