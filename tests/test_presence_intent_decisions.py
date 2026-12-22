"""PRESENCE-INTENT-01 / #597: capability-need judgments.

The tests cover what context reaches the DecisionEngine, which turns skip
it, and how Still handles an unavailable or uncertain answer.

Evidence class: deterministic unit tests with ``FixtureDecisionEngine``.
No live provider judgment is claimed.
"""
import unittest

from personal_agent.conversation_handoff import (CAPABILITY_JUDGMENT_MAX_CHARS, CAPABILITY_NEEDS,
                                                 INTENT_CONVERSATION,
                                                 INTENT_MAIL_SEARCH, INTENT_NOTE_CREATE, INTENT_UNSUPPORTED,
                                                 ConversationJudgments, IntentClassifier)
from personal_agent.decision import (OUTCOME_DECIDED, OUTCOME_TIMEOUT, FixtureDecisionEngine,
                                     SelectionDecision, UnavailableDecisionEngine, fixture_confidence)


def choosing(answers, probability=1.0):
    """A fixture engine answering the capability-need question from a table."""
    def choose(context, candidates, question):
        if context.purpose != 'capability-need':
            return None
        return SelectionDecision(OUTCOME_DECIDED, answers.get(context.facts['owner_message'], 'none-of-these'),
                                 candidates, fixture_confidence(probability))
    return FixtureDecisionEngine(choose=choose)


def classifier(engine):
    return IntentClassifier(judge=ConversationJudgments(engine))


def capability_asks(engine):
    return [item[1] for item in engine.asked if item[0] == 'choose' and item[1].purpose == 'capability-need']


def capability_messages(engine):
    return [context.facts['owner_message'] for context in capability_asks(engine)]


class CapabilityNeedTests(unittest.TestCase):
    def test_a_cue_free_mail_read_is_routed_by_the_judgment_with_no_extracted_query(self):
        # #173: the worker reads the owner's words and searches mail with its own
        # tools, so Still extracts no query term and asks no term judgment.
        texts = ('집주인한테 답장 왔어?', 'did the landlord write back to me?', 'did "Acme invoice" arrive?')
        engine = choosing({text: INTENT_MAIL_SEARCH for text in texts})
        for text in texts:
            with self.subTest(text=text):
                decision = classifier(engine).classify(text)
                self.assertEqual(decision.intent, INTENT_MAIL_SEARCH)
                self.assertTrue(decision.executes)
                self.assertIsNone(decision.clarification)
                self.assertEqual(decision.cues, ('judgment:capability-need',))
                self.assertIsNone(decision.argument)
        self.assertEqual([context.facts for context in capability_asks(engine)],
                         [{'owner_message': text} for text in texts])
        self.assertEqual([item for item in engine.asked if item[1].purpose != 'capability-need'], [],
                         'no other judgment is asked')

    def test_the_engine_selects_only_declared_candidates(self):
        engine = choosing({})
        classifier(engine).classify('did the landlord write back to me?')
        [asked] = [item for item in engine.asked if item[0] == 'choose']
        self.assertEqual(asked[2], tuple(CAPABILITY_NEEDS))
        # An undeclared answer (e.g. an intent the engine invented) is not a selection.
        # (``calendar-create`` became a declared candidate in #672; a note write is not one.)
        rogue = FixtureDecisionEngine(choose=lambda context, candidates, question: SelectionDecision(
            OUTCOME_DECIDED, 'note-create', candidates, fixture_confidence()))
        self.assertEqual(classifier(rogue).classify('did the landlord write back to me?').intent,
                         INTENT_CONVERSATION)

    def test_a_judged_unsupported_capability_is_refused_truthfully(self):
        engine = choosing({'tell the landlord I agree': 'mail-send'})
        decision = classifier(engine).classify('tell the landlord I agree')
        self.assertEqual(decision.intent, INTENT_UNSUPPORTED)
        self.assertFalse(decision.executes)
        self.assertIn('보내지 않았어요', decision.clarification)

    def test_unavailable_unsure_or_none_of_these_stays_ordinary_conversation(self):
        text = 'did the landlord write back to me?'
        timeout = FixtureDecisionEngine(choose=lambda context, candidates, question: SelectionDecision(
            OUTCOME_TIMEOUT, candidates=candidates))
        for engine in (UnavailableDecisionEngine(), timeout, choosing({text: INTENT_MAIL_SEARCH}, probability=0.3),
                       choosing({})):
            with self.subTest(engine=engine):
                self.assertEqual(classifier(engine).classify(text).intent, INTENT_CONVERSATION)

    def test_explicit_forms_and_long_texts_are_never_sent_to_the_engine(self):
        # #22: a pending calendar draft's approve or cancel is answered by the
        # service before classification, so it is not this classifier's case.
        engine = choosing({})
        judged = classifier(engine)
        self.assertEqual(judged.classify('/notes').intent, 'note-list')
        self.assertEqual(judged.classify('/note 집주인 연락처').intent, INTENT_NOTE_CREATE)
        # A long pasted text is answered by conversation, not sent to the judgment too.
        self.assertEqual(judged.classify('가' * (CAPABILITY_JUDGMENT_MAX_CHARS + 1)).intent, INTENT_CONVERSATION)
        self.assertEqual(capability_asks(engine), [])

    def test_a_former_rule_turn_is_asked_once_and_otherwise_reaches_the_worker(self):
        # #173: no note rule claims the turn; the judgment is asked, and
        # none-of-these leaves it on the ordinary conversation route.
        engine = choosing({})
        self.assertEqual(classifier(engine).classify('집주인 연락처 메모해줘').intent, INTENT_CONVERSATION)
        self.assertEqual(capability_messages(engine), ['집주인 연락처 메모해줘'])


if __name__ == '__main__':
    unittest.main()
