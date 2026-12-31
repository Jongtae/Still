"""#2338: a yes needs the reply's own words and every part of the question; long facts are asked, not refused.

Evidence class: model-free; a FixtureDecisionEngine answers, the real judgment reads it.
"""
from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.decision import OUTCOME_DECIDED, FixtureDecisionEngine, StructuredDecision, fixture_confidence

REPLY = 'It may be right. Both ways should be compared; I have not done that.'


def judged(reply=REPLY, conversation='', **change):
    seen = []

    def structured(context, _question, _schema):
        seen.append(context)
        return StructuredDecision(OUTCOME_DECIDED, {'question': 'is it right', 'named_check': 'Both ways should be compared',
                                                    'settles_question': True, 'assistant_can': True, 'not_started': True,
                                                    **change}, fixture_confidence())
    engine = FixtureDecisionEngine(judge=lambda *_: None, structured=structured)
    return ConversationJudgments(engine).unmade_check('Is this way right?', reply, conversation=conversation), seen


def test_a_yes_carries_the_words_that_name_the_check():
    verdict, _seen = judged()
    assert (verdict.outcome, verdict.value) == ('yes', 'Both ways should be compared')


def test_words_the_reply_does_not_have_and_any_missing_part_are_no():
    assert judged(named_check='All three should be tested')[0].outcome == 'no'
    assert judged(named_check='')[0].outcome == 'no'
    for part in ('settles_question', 'assistant_can', 'not_started'):
        assert judged(**{part: False})[0].outcome == 'no', part


def test_the_facts_of_a_long_conversation_fit():
    _verdict, [context] = judged(conversation='x' * 12000, reply=REPLY + ' y' * 3000)
    assert not context.too_large(context.render())
