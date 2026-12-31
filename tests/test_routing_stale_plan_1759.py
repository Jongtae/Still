"""#1759: routing no longer waits for a speculative plan a follow-up link made stale.

Evidence class: model-free unit and service tests with injected fixture decision engines.

Measured on the owner's live record (counts only): ``conversation-followup`` and
``capability-need`` already run side by side (#969) over different inputs, and a
``reference``/``correction`` link changes the plan's inputs, so the plan is asked
again over the link (#1658).  Before this change routing first waited for the
speculative plan asked over the unlinked state (median 9 s, up to 30 s), only
because that plan's digest was read *after* its answer came back.  The digest now
names the inputs the call was sent, so the link is recorded at once and the stale
call is settled when the Work ends.
"""
import concurrent.futures
import threading
import unittest
from unittest import mock

from personal_agent.agent_runtime import WorkLedger
from personal_agent.conversation_handoff import (AUTHORITY_OWNER, INTENT_CONVERSATION, ConversationJudgments,
                                                 IntentDecision)
from personal_agent.decision import (OUTCOME_DECIDED, OUTCOME_UNAVAILABLE, FixtureDecisionEngine, SelectionDecision,
                                     StructuredDecision, fixture_confidence)
from personal_agent.orchestrator import FALLBACK_UNAVAILABLE, PURPOSE, Orchestration
import test_orchestrator as fixtures


def future(value):
    done = concurrent.futures.Future()
    done.set_result(value)
    return done


class EarlyPlanDigestNamesWhatWasSent(unittest.TestCase):
    """The early plan stands in for the first plan only over the inputs it was actually asked."""

    def orchestration(self, asked, answer, state):
        def structured(context, question, schema):
            asked.append(context.facts['awaiting_owner'])
            # An input read when the question is built moves while the call runs
            # (as a link recorded by the follow-up judgment does).
            state['left'] = state.get('then', state.get('left', ''))
            return answer()
        engine = FixtureDecisionEngine(structured=structured)
        events = []
        orchestration = Orchestration(ConversationJudgments(engine), fixtures.OrchestrationUnit.catalogue(None),
                                      request='요청', awaiting_work=lambda: state.get('left', ''),
                                      record=lambda status, detail: events.append((status, detail)))
        return orchestration, events

    def test_outcomes_over_answers_and_moving_inputs(self):
        """Each row: the early answer kind, whether an input moved during the early call → plan calls, early used.

        Equal inputs keep today's answer (one call, the early one stands, a failed early answer
        included); an input that moved during the call is asked again, as an input that moved
        before it always was.
        """
        answers = {
            'decided': lambda: StructuredDecision(OUTCOME_DECIDED, fixtures.plan('a', 'g'), fixture_confidence()),
            'undecided': lambda: StructuredDecision(OUTCOME_UNAVAILABLE, None, fixture_confidence()),
        }
        table = [
            ('decided', False, 1, True),
            ('decided', True, 2, False),
            ('undecided', False, 1, True),
            ('undecided', True, 2, False),
        ]
        for kind, moved, calls, used in table:
            with self.subTest(answer=kind, moved=moved):
                asked, state = [], ({'left': '', 'then': 'an approval'} if moved else {'left': ''})
                early = self.orchestration(asked, answers[kind], state)[0].early_plan()
                state.pop('then', None)
                orchestration, events = self.orchestration(asked, answers['decided'], state)
                orchestration.first(early=future(early))
                self.assertEqual(len(asked), calls, asked)
                self.assertEqual(orchestration.early_used, used)
                if moved:
                    self.assertEqual(asked, ['none', 'left by this Work: an approval'])
                    self.assertEqual(orchestration.early_missed, ['awaiting_owner'])
                if kind == 'undecided' and used:
                    # Today's unavailable: the default worker, as when the plan itself was unavailable.
                    self.assertEqual(events[0][1]['code'], FALLBACK_UNAVAILABLE)
                    self.assertEqual(orchestration.attempts[0].worker, orchestration.catalogue.default)

    def test_an_engine_without_structured_answers_reads_the_inputs_after_the_call_as_before(self):
        """No question is built without structured answers; the early failure stands for equal inputs."""
        engine = FixtureDecisionEngine()
        engine.structured = None
        orchestration = Orchestration(ConversationJudgments(engine), fixtures.OrchestrationUnit.catalogue(None),
                                      request='요청')
        early = orchestration.early_plan()
        self.assertIsNone(orchestration.sent_inputs)
        self.assertEqual(early['digest'], orchestration.plan_digest(fixtures.OrchestrationUnit.catalogue(None).available()))
        self.assertEqual(early['failure'], FALLBACK_UNAVAILABLE)


class LinkRecordedWithoutWaiting(fixtures.Harness):
    """A reference or correction link is recorded, and the Work routed, while the stale plan still runs."""

    def linked(self, relation):
        previous = self.store.enqueue('Earlier request', f'earlier-{relation}')
        self.service.conversation_focus.record(IntentDecision(INTENT_CONVERSATION, AUTHORITY_OWNER), previous)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (previous,))
        self.engine.turns.clear()
        self.asked_plans.clear()
        engine = self.script([fixtures.plan('codex', 'Speculative notes.'), fixtures.plan('codex', 'Fresh notes.')],
                             goals=[True])
        routed, built, release = threading.Event(), threading.Event(), threading.Event()
        structured = engine._structured
        seen, entered = {}, []

        def planning(context, question, schema):
            if context.purpose == PURPOSE:
                entered.append(context.facts['continues'])
                if len(entered) == 1:
                    built.set()
                    # The speculative plan answers only after the Work was routed, and holds on
                    # until Still settles the plans a link left unread.
                    seen['routed_first'] = routed.wait(5)
                    seen['held_to_settle'] = release.wait(5)
            return structured(context, question, schema)

        def choose(context, candidates, question):
            if context.purpose != 'conversation-followup':
                return None
            # As live: the speculative plan's question was built before the follow-up answered.
            self.assertTrue(built.wait(5), 'the speculative plan never started')
            return SelectionDecision(OUTCOME_DECIDED, relation + ' w1', candidates=candidates,
                                     confidence=fixture_confidence())
        engine._structured, engine._choose = planning, choose
        futures, runs = [], []
        start, stage, route = self.service.start_early_judgment, self.service.record_stage, self.service._route_work

        def start_early(work_id, call, *args, **kwargs):
            made = start(work_id, call, *args, **kwargs)
            if call == self.service.early_work_plan:
                futures.append(made)
            return made

        def record_stage(job_id, name, since, *args, **kwargs):
            if name == 'routed':
                seen['stale_done_at_routed'] = futures[0].done()
                routed.set()
            return stage(job_id, name, since, *args, **kwargs)

        finish = self.service.work_executor._finish_work_fenced
        settle = self.service.work_executor._settle_unread_plans

        def settling(run):
            release.set()
            return settle(run)

        def finishing(run):
            seen['stale_done_at_finish'] = futures[0].done()
            return finish(run)

        def routing(run):
            runs.append(run)
            return route(run)
        with mock.patch.object(self.service, 'start_early_judgment', start_early), \
                mock.patch.object(self.service, 'record_stage', record_stage), \
                mock.patch.object(self.service, '_route_work', routing), \
                mock.patch.object(self.service.work_executor, '_finish_work_fenced', finishing), \
                mock.patch.object(self.service.work_executor, '_settle_unread_plans', settling):
            job, row = self.run_work('And the third one?')
        return job, row, seen, futures, runs[0], entered

    def check(self, relation):
        job, row, seen, futures, run, entered = self.linked(relation)
        self.assertEqual(row['status'], 'succeeded', row)
        self.assertEqual(row['relation_kind'], relation)
        # Fewer calls in line before the worker: the stale plan was still running when routed.
        self.assertFalse(seen['stale_done_at_routed'], 'routing waited for the stale speculative plan')
        self.assertTrue(seen['routed_first'])
        self.assertTrue(seen['held_to_settle'])
        # Same answers as today: two plan calls, the first over the unlinked state, the one over the link used.
        self.assertEqual(len(entered), 2)
        self.assertEqual(entered[0], 'none')
        self.assertIn('[owner] Earlier request', entered[1])
        [(_status, planned)] = self.events(job, 'planned')
        self.assertTrue(planned['early'])
        self.assertNotIn('early_missed', planned)
        self.assertEqual(len(self.engine.turns), 1)
        # Which scripted plan each call drew depends on which finished first; the worker
        # reads the plan asked over the link, never the one asked over the unlinked state.
        fresh = [context for context, _q, _s in self.asked_plans if context.facts['continues'] != 'none']
        self.assertEqual(len(fresh), 1)
        self.assertEqual(WorkLedger(self.store, job).used('turns'), 5,
                         'two plans, one worker turn, one goal judgment and one unmade-check judgment (#2338)')
        # No speculative call outlives its Work (#969).
        self.assertTrue(all(made.done() for made in futures))
        self.assertEqual((run.early_plan, run.unread_plans), (None, []))
        # The information-use record names what the stale plan was sent, before the answer is written.
        self.assertTrue(seen['stale_done_at_finish'])
        self.assertIn('owner_information', self.store.turn_provenance(job))

    def test_a_reference_is_routed_without_waiting_for_the_stale_plan(self):
        self.check('reference')

    def test_a_correction_is_routed_without_waiting_for_the_stale_plan(self):
        self.check('correction')


class RetryAndCancelDoNotWaitForTheirStalePlan(fixtures.Harness):
    """#2137: a retry Still refuses, and a cancel that stopped nothing, ran as a fresh turn only after the plan
    asked over the unlinked state came back, then asked the plan again in line: two plans one after the other."""

    linked = LinkRecordedWithoutWaiting.linked

    def check_fresh_turn(self, relation):
        job, row, seen, futures, run, entered = self.linked(relation)
        self.assertEqual(row['status'], 'succeeded', row)
        self.assertIsNotNone(row['related_job_id'])
        self.assertFalse(seen['stale_done_at_routed'], 'routing waited for the stale speculative plan')
        self.assertTrue(seen['routed_first'])
        # The second plan was asked early, over the link, and the first never outlived the Work.
        self.assertEqual(len(entered), 2)
        self.assertEqual(entered[0], 'none')
        self.assertIn('[owner] Earlier request', entered[1])
        [(_status, planned)] = self.events(job, 'planned')
        self.assertTrue(planned['early'])
        self.assertTrue(all(made.done() for made in futures))
        self.assertEqual((run.early_plan, run.unread_plans), (None, []))

    def test_a_refused_retry_runs_as_a_fresh_turn_without_waiting(self):
        with mock.patch.object(self.service, 'safe_retry', return_value=(False, 'refused for the test')):
            self.check_fresh_turn('retry')

    def test_a_cancel_that_stopped_nothing_runs_without_waiting(self):
        job, row, seen, futures, run, entered = self.linked('cancel')
        self.assertEqual(row['status'], 'succeeded', row)
        self.assertFalse(seen['stale_done_at_routed'], 'routing waited for the speculative plan')
        # Its plan was not asked over a link, so it is kept, not asked twice.
        self.assertEqual(entered, ['none'])
        [(_status, planned)] = self.events(job, 'planned')
        self.assertTrue(planned['early'])
        self.assertTrue(all(made.done() for made in futures))

if __name__ == '__main__':
    unittest.main()
