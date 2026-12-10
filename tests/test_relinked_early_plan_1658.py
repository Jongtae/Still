"""#1658: a follow-up's first plan is asked again as soon as its link is recorded, beside routing."""
from unittest import mock

from personal_agent.orchestrator import PURPOSE
import test_orchestrator as fixtures


class RelinkedEarlyPlan(fixtures.Harness):
    def follow_up(self, relation, previous):
        reply = {'relation': relation, 'previous': self.store.job(previous)}
        return mock.patch.object(self.service, 'continuity_relation', return_value=reply)

    def plan_calls(self, job):
        return [context for context, _question, _schema in self.asked_plans
                if context.purpose == PURPOSE and context.work_id == job]

    def test_a_linked_follow_up_uses_the_plan_asked_over_its_link(self):
        for relation in ('reference', 'correction'):
            with self.subTest(relation=relation):
                self.asked_plans.clear()
                self.script([fixtures.plan('codex', '')], goals=[True])
                first, row = self.run_work('Compare the two synthetic records', key=f'first-{relation}')
                self.assertEqual(row['status'], 'succeeded')
                # The unlinked speculative plan (spent, not used) and the one asked over the link.
                self.script([fixtures.plan('codex', ''), fixtures.plan('codex', '')], goals=[True])
                with self.follow_up(relation, first):
                    second, row = self.run_work('And the third one?', key=f'second-{relation}')
                self.assertEqual(row['status'], 'succeeded', row)
                self.assertEqual(row['relation_kind'], relation)
                planned = self.events(second, 'planned')
                self.assertTrue(planned[0][1].get('early'), planned[0][1])
                self.assertNotIn('early_missed', planned[0][1])
                calls = self.plan_calls(second)
                self.assertEqual(len(calls), 2, 'no third plan call in line after routing')
                # #1759: routing no longer waits for the speculative plan before recording the link,
                # so it may already have read the link; the plan used (``early``, no ``early_missed``)
                # was asked over the link either way.
                self.assertTrue(any(call.facts.get('continues') != 'none' for call in calls))

    def test_a_work_that_wanted_no_plan_starts_none_after_its_link(self):
        """An explicit command asks no speculative plan (#1389); recording a link starts none either."""
        started = []
        original = self.service.start_early_judgment

        def start(work_id, call, *args, **kwargs):
            if call == self.service.early_work_plan:started.append(work_id)
            return original(work_id, call, *args, **kwargs)
        self.service.start_early_judgment = start
        from personal_agent.work_execution import WorkRun
        run = WorkRun({'id': 'w', 'message': '/help'}, 0)
        run.early_plan = None
        self.service.work_executor._plan_again_early(run)
        self.assertEqual((started, run.early_plan), ([], None))

    def test_a_refused_retry_still_plans_over_its_link_beside_routing(self):
        """Codex review: a retry ``safe_retry`` refuses runs the new message linked as a reference; it wanted a plan."""
        self.script([fixtures.plan('codex', '')], goals=[True])
        first, row = self.run_work('Compare the two synthetic records', key='first-retry')
        self.assertEqual(row['status'], 'succeeded')
        self.asked_plans.clear()
        self.script([fixtures.plan('codex', ''), fixtures.plan('codex', '')], goals=[True])
        with self.follow_up('retry', first), \
                mock.patch.object(self.service, 'safe_retry', return_value=(False, 'Not safe to repeat.')):
            second, row = self.run_work('Try that again', key='second-retry')
        self.assertEqual(row['relation_kind'], 'reference', row)
        planned = self.events(second, 'planned')
        self.assertTrue(planned[0][1].get('early'), planned[0][1])
        calls = self.plan_calls(second)
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(calls[1].facts.get('continues'), 'none')
