"""#2110: an approval request for a press that only looks is withdrawn when the reply served the owner without it.

Local deterministic evidence: the real executor, store and approval rows with a scripted CLI worker and
judgment engine, and the real browser gate over the fixture page.  No live account, model or site.
"""
import json
from types import SimpleNamespace
from unittest import mock

import pytest

from personal_agent.agent_runtime import ToolError
from personal_agent.browser_session import step_binding
from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.conversation_surface import notice_binding
from personal_agent.decision import OUTCOME_DECIDED, OUTCOME_UNAVAILABLE, BinaryDecision
from personal_agent.orchestrator import Orchestration
from personal_agent.self_set_writes import scoped_binding

from test_decision_engine import fixture_confidence
from test_orchestrator import FixtureDecisionEngine, GoalDecidesOutcome, Harness, OrchestrationUnit, decided, plan
from test_press_effect_1063 import presses, work  # noqa: F401  (the marked owner Work and its page)

def held(work_id, source='browser_click'):
    """The write gate's own binding of one press."""
    return scoped_binding(step_binding(work_id, source, 'https://example.test/items', 'button|Item one', '', 'state'))


class UnneededStep2110(Harness):
    def run_held(self, *, needed, served=True, key, declared='navigate', source='browser_click', other_wait=False):
        """One Work whose worker answered after a press was held; returns ``(job, row, asked, notice)``."""
        asked = []
        offered = {}

        def before(tools):
            job = self.store.job(tools.capabilities.job_id)
            GoalDecidesOutcome.step(tools, 'browser_read', 'succeeded', evidence={})
            self.service._request_browser_step(job, held(job['id'], source),
                                               'Press "Item one 6:00"', **({'declared_effect': declared} if declared else {}))
            GoalDecidesOutcome.step(tools, 'browser_click', 'failed', code='approval_required', effect='none', ran=False,
                                    declared_effect='navigate')
            offered.update(self.service._browser_request(job['id']))

        self.engine.before = before
        self.engine.answers = ['Item one is at 6:00.']
        engine = self.script([plan('codex', 'Answer.')])

        def judge(context, proposition):
            if context.purpose == 'goal-reached':
                return BinaryDecision(OUTCOME_DECIDED, served, fixture_confidence(), retry_warranted=False)
            if context.purpose == 'reply-needs-step':
                asked.append(context)
                if needed is None:
                    return BinaryDecision(OUTCOME_UNAVAILABLE, None, fixture_confidence())
                return BinaryDecision(OUTCOME_DECIDED, needed, fixture_confidence())
            return None
        engine._judge = judge
        waits = mock.patch.object(self.service, 'missing_connection_rows', return_value=[object()] if other_wait else [])
        with waits:
            job, row = self.run_work('When is item one?', key=key, owner_words=True)
        assert offered, (row['status'], row['response'], row['error'], len(self.engine.turns), self.store.task_events(job))
        notice = notice_binding(self.service, {'kind': 'browser_approval_needed', 'job_id': job,
                                               'fingerprint': offered['offer_digest']})
        return job, row, asked, notice

    def test_an_answer_that_did_not_need_the_press_withdraws_the_request(self):
        job, row, asked, notice = self.run_held(needed=False, key='withdrawn')
        self.assertIsNone(self.service._browser_request(job))
        self.assertIsNone(notice, 'the queued prompt is no longer shown')
        self.assertEqual((row['status'], row['goal_outcome']), ('succeeded', 'reached'))
        self.assertEqual(len(asked), 1)
        self.assertIn('When is item one?', asked[0].facts['owner_message'])
        self.assertIn('Item one is at 6:00.', asked[0].facts['reply'])
        self.assertIn('Item one', asked[0].facts['held_step'])
        with self.store.db() as db:
            [event] = db.execute("SELECT status,detail FROM tool_events WHERE job_id=? AND tool='action_continuation'",
                                 (job,)).fetchall()
        self.assertEqual((event['status'], json.loads(event['detail'])['reason']), ('withheld', 'answered-without-step'))

    def test_a_needed_unsure_or_unserved_step_still_waits(self):
        for name, needed, served in (('needed', True, True), ('unavailable', None, True), ('unserved', False, False)):
            with self.subTest(name):
                job, row, asked, notice = self.run_held(needed=needed, served=served, key=name)
                self.assertEqual(self.service._browser_request(job)['state'], 'requested')
                self.assertIsNotNone(notice)
                self.assertEqual((row['status'], row['goal_outcome']), ('partial', 'owner_needed'))
                self.assertEqual(len(asked), 1 if served else 0)

    def test_a_change_a_submit_and_another_owner_wait_are_never_withdrawn(self):
        for name, options in (('undeclared', {'declared': None}), ('submit', {'source': 'browser_submit'}),
                              ('other-wait', {'other_wait': True})):
            with self.subTest(name):
                job, _row, asked, notice = self.run_held(needed=False, key='kept-' + name, **options)
                self.assertEqual(self.service._browser_request(job)['state'], 'requested')
                self.assertIsNotNone(notice)
                self.assertEqual(asked, [])


@pytest.mark.parametrize('judged,effect,kept', [
    (None, 'navigate', 'navigate'), (None, 'read', 'read'), (None, 'mutate', None),
    ('irreversible', 'navigate', None), ('irreversible', 'read', None)])
def test_only_an_unclassified_press_declared_as_looking_can_be_withdrawn(work, judged, effect, kept):  # noqa: F811
    service, job, driver, caps, number = work
    with mock.patch.object(service.decision_judge, 'connector_effect', return_value=judged), \
         mock.patch.object(service.decision_judge, 'press_requested', return_value=SimpleNamespace(outcome='no')), \
         pytest.raises(ToolError) as held:
        caps.execute('browser_click', {'target': number('More actions'), 'effect': effect, 'approval_note': 'What this step does on the page.'})
    assert held.value.code == 'approval_required' and presses(driver) == []
    assert service._browser_request(job['id']).get('declared_effect') == kept
    assert (service.browser_signin.withdrawable_step(job['id']) is not None) is bool(kept)


def test_a_replaced_or_approved_request_is_not_withdrawn(work):  # noqa: F811
    service, job, _driver, _caps, _number = work
    service._request_browser_step(job, held(job['id']), 'Press', declared_effect='read')
    row = service.browser_signin.withdrawable_step(job['id'])
    service._put_browser_request(job['id'], {**row, 'state': 'issued', 'token': 'x'})
    assert service.browser_signin.withdrawable_step(job['id']) is None
    assert not service.browser_signin.withdraw_step(job['id'], row)
    assert service._browser_request(job['id'])['state'] == 'issued'


@pytest.mark.parametrize('outcome,judgment,asked_goal,withdrawn', [
    ('succeeded', 'yes', None, True),          # the run judged itself complete: never ``owner_needed``
    ('partial', 'yes', None, True),
    ('succeeded', None, 'yes', True),          # ordinary conversation: judged after the run
    ('succeeded', None, 'unavailable', False), ('succeeded', 'unavailable', None, False), ('partial', 'no', None, False)])
def test_the_direct_route_withdraws_only_after_a_judged_answer(work, outcome, judgment, asked_goal, withdrawn):  # noqa: F811
    service, job, _driver, _caps, _number = work
    service._request_browser_step(job, held(job['id']), 'Press "Item one"', declared_effect='navigate')
    asked = []

    def judge(context, proposition):
        if context.purpose == 'reply-needs-step':
            asked.append(context)
            return BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence())
        assert context.purpose == 'goal-reached' and asked_goal
        return BinaryDecision(*((OUTCOME_DECIDED, True) if asked_goal == 'yes' else (OUTCOME_UNAVAILABLE, None)),
                              fixture_confidence())
    engine = FixtureDecisionEngine(structured=lambda *_: decided(plan('a', 'Answer.')), judge=judge)
    orchestration = Orchestration(ConversationJudgments(engine), OrchestrationUnit.catalogue(None),
                                  request='When is item one?', record=lambda *_: None)
    attempt = orchestration.first()
    result = SimpleNamespace(outcome=outcome, judgment=judgment, goal_judgment=judgment, report={}, reply_source='worker')
    assert service.orchestration_step(orchestration, attempt, job['id'], service.last_event_id(job['id']), result=result,
                                      answer='Item one is at 6:00.', outcome=outcome,
                                      step_pending=service.step_approval_pending(job['id'])) is None
    assert len(asked) == int(withdrawn)
    assert (service._browser_request(job['id']) is None) is withdrawn
    if withdrawn:
        assert orchestration.terminal == 'reached'
