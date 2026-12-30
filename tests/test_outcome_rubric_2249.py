"""#2249: the short outcome rubric goes only to the model it was measured on.

Evidence class: model-free unit tests with the fake CLI runner of ``tests/test_decision_routes.py`` and scripted
engines.  They hold the pairing and its fallback, not the quality of a verdict, which the replays on #2249 measured.
"""
import tempfile
import types
import unittest

from personal_agent.conversation_handoff import (GOAL_REACHED_PROPOSITION, GOAL_REACHED_RUBRIC, WATCH_NOTIFY_PROPOSITION,
                                                 ConversationJudgments)
from personal_agent.decision import (MEASURED_MODEL_UNAVAILABLE, OUTCOME_DECIDED, OUTCOME_TIMEOUT, OUTCOME_UNAVAILABLE,
                                     BinaryDecision, DecisionConfidence, DecisionContext, DecisionEngine, RoutedDecisionEngine,
                                     fixture_confidence)
from personal_agent.decision_adapters import SubscriptionCliDecisionEngine
from personal_agent.decision_routes import MEASURED_OUTCOME_MODELS, DecisionRoutes
from personal_agent.orchestration_steps import OrchestrationSteps

from test_decision_routes import PLAN, CliRunner, cli_adapter, oracle


class Scripted(DecisionEngine):
    def __init__(self, model, failure=None, outcome=OUTCOME_UNAVAILABLE):
        self.model, self.failure, self.outcome, self.asked = model, failure, outcome, []

    def measured_outcome_model(self):
        return self.model

    def judge(self, context, proposition):
        self.asked.append((context.measured, proposition))
        if context.measured and self.failure:
            return BinaryDecision(self.outcome, confidence=DecisionConfidence(failure=self.failure))
        return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence(0.95))


class Pairing(unittest.TestCase):
    def asked(self, engine):
        result = ConversationJudgments(RoutedDecisionEngine(lambda: engine)).goal_reached('request', 'observed', answer='reply')
        return result.outcome, engine.asked

    def test_a_route_with_the_measured_model_is_asked_the_rubric_once(self):
        self.assertEqual(self.asked(Scripted('tested')), ('yes', [(True, GOAL_REACHED_RUBRIC)]))

    def test_a_route_without_it_keeps_its_model_and_text(self):
        self.assertEqual(self.asked(Scripted(None)), ('yes', [(False, GOAL_REACHED_PROPOSITION)]))

    def test_a_refused_model_falls_back_with_the_route_text_never_the_rubric(self):
        for failure in ('request-rejected', MEASURED_MODEL_UNAVAILABLE):
            with self.subTest(failure=failure):
                self.assertEqual(self.asked(Scripted('tested', failure)),
                                 ('yes', [(True, GOAL_REACHED_RUBRIC), (False, GOAL_REACHED_PROPOSITION)]))

    def test_another_failure_is_not_asked_again(self):
        for failure, outcome in (('usage-limit', OUTCOME_UNAVAILABLE), ('timeout', OUTCOME_TIMEOUT)):
            with self.subTest(failure=failure):
                verdict, asked = self.asked(Scripted('tested', failure, outcome))
                self.assertNotIn(verdict, ('yes', 'no'))
                self.assertEqual(asked, [(True, GOAL_REACHED_RUBRIC)])


class Notify(unittest.TestCase):
    """#2277: whether a scheduled run's result reaches the owner is asked of the measured model too, with one text."""

    def asked(self, engine):
        result = ConversationJudgments(RoutedDecisionEngine(lambda: engine)).watch_notification_needed(
            'goal', 'Ordered and filled.', None, offer='The fills are told.')
        return result.outcome, engine.asked

    def test_the_measured_model_is_asked_once(self):
        self.assertEqual(self.asked(Scripted('tested')), ('yes', [(True, WATCH_NOTIFY_PROPOSITION)]))

    def test_a_route_without_it_or_refused_on_it_keeps_the_route_model(self):
        self.assertEqual(self.asked(Scripted(None)), ('yes', [(False, WATCH_NOTIFY_PROPOSITION)]))
        for failure in ('request-rejected', MEASURED_MODEL_UNAVAILABLE):
            with self.subTest(failure=failure):
                self.assertEqual(self.asked(Scripted('tested', failure)),
                                 ('yes', [(True, WATCH_NOTIFY_PROPOSITION), (False, WATCH_NOTIFY_PROPOSITION)]))

    def test_another_failure_is_left_to_the_callers_fallback(self):
        verdict, asked = self.asked(Scripted('tested', 'timeout', OUTCOME_TIMEOUT))
        self.assertNotIn(verdict, ('yes', 'no'))
        self.assertEqual(asked, [(True, WATCH_NOTIFY_PROPOSITION)])


class Adapter(unittest.TestCase):
    def engine(self, runner, measured):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.audit = []
        return SubscriptionCliDecisionEngine(cli_adapter(runner, temp.name), 'codex', audit=self.audit.append, model='route-model',
                                             effort='low', codex_disabled_features=PLAN, measured=measured)

    def context(self):
        context = DecisionContext('goal-reached', {'a': 'b'})
        context.measured = True
        return context

    def test_a_measured_call_goes_to_that_model_with_the_route_effort(self):
        runner = CliRunner(judges={'tested': oracle, 'route-model': oracle})
        engine = self.engine(runner, lambda: 'tested')
        self.assertEqual(engine.judge(self.context(), 'q').outcome, OUTCOME_DECIDED)
        [argv] = [call['argv'] for call in runner.calls]
        self.assertEqual(argv[argv.index('--model') + 1], 'tested')
        self.assertIn('model_reasoning_effort="low"', argv)
        self.assertEqual((self.audit[-1]['model'], self.audit[-1]['model_policy']), ('tested', 'measured'))

    def test_a_measured_call_never_reaches_the_route_model(self):
        def unreadable():
            raise OSError('catalogue')
        for measured in (None, lambda: None, unreadable):
            runner = CliRunner(judges={'route-model': oracle})
            decision = self.engine(runner, measured).judge(self.context(), 'q')
            self.assertEqual((decision.outcome, decision.confidence.failure), (OUTCOME_UNAVAILABLE, MEASURED_MODEL_UNAVAILABLE))
            self.assertEqual(runner.calls, [])


class Route(unittest.TestCase):
    def test_only_a_listed_measured_model_is_chosen(self):
        model = MEASURED_OUTCOME_MODELS['codex'][0]
        for listed, override, engine_id, expected in (((model, 'other'), True, 'codex', model), (('other',), True, 'codex', None),
                                                      ((model,), False, 'codex', None), ((model,), True, 'claude-code', None)):
            with self.subTest(listed=listed, override=override, engine=engine_id):
                routes = types.SimpleNamespace(_capabilities=lambda: {engine_id: {'model_override': override}},
                                               bundled_models=lambda _engine: listed)
                self.assertEqual(DecisionRoutes.measured_outcome_model(routes, engine_id), expected)


class Evidence(unittest.TestCase):
    def test_loaded_skill_text_does_not_take_the_room_of_results(self):
        steps = OrchestrationSteps(types.SimpleNamespace(LOCAL_NON_TOOL_EVENTS=frozenset(), attempt_tool_rows=lambda rows: []))
        observed = steps.attempt_observations(types.SimpleNamespace(_redact=lambda text: text), [],
                                              pages=[('skill_load:1', 'skill_load result', 'METHOD ' * 3000),
                                                     ('code_run:2', 'code_run result', 'THE RESULT')])[0]
        self.assertIn('THE RESULT', observed)
        self.assertNotIn('METHOD', observed)


if __name__ == '__main__':
    unittest.main()
