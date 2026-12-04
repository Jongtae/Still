"""#1505 (#1423 S4 / R2): a re-plan after a judged shortfall may go to another combined AI.

Evidence class: model-free unit and service tests.  The Judgment AI, the
subscription CLI (``Engine``) and the OpenAI Responses route (``Transport``)
are injected fakes over a temporary store; no live model, CLI or account is used.
"""
import json
import unittest
from unittest import mock

from personal_agent import information_use
from personal_agent.orchestrator import (MAX_REDELEGATIONS, NOT_REACHED, STALLED, WORKER_FAILED, Catalogue,
                                         Orchestration)

from test_orchestrator import Harness, plan


class ShortfallReplan(Harness):
    def setUp(self):
        super().setUp()
        self.same_first_plan = True

    def offered(self, plan_index):
        return set(self.asked_plans[plan_index][2]['properties']['worker']['enum'])

    def combined(self, *members):
        return mock.patch.object(self.service.main_ai, 'together_members', return_value=tuple(members))

    def recipients(self, job):
        return information_use.work_information_use(self.store, job)['sent_to']['recipients']

    def test_setting_off_the_shortfall_replan_is_the_main_ai_only(self):
        self.script([plan('codex', 'Look it up.'), plan('codex', 'Again.', model='gpt-5.6-luna')], goals=[False, True])
        job, row = self.run_work('알려줘')
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.asked_plans), 2)
        self.assertEqual(self.offered(0), {'codex'})
        self.assertEqual(self.offered(1), {'codex'})
        # The re-plan is shown the same catalogue as the first plan: nothing new reaches the plan.
        self.assertEqual(self.asked_plans[1][2]['properties']['worker'], self.asked_plans[0][2]['properties']['worker'])
        self.assertEqual(self.transport.bodies, [], 'no other vendor received the Work')
        self.assertEqual([turn['engine'] for turn in self.engine.turns], ['codex', 'codex'])
        self.assertEqual(self.events(job, 'evaluated')[0][1]['outcome'], NOT_REACHED)

    def test_setting_on_the_shortfall_replan_is_offered_the_combined_ais_never_the_first_plan(self):
        with self.combined('openai'):
            self.script([plan('codex', 'Look it up.'), plan('openai', 'Answer from the sources found.')], goals=[False])
            job, row = self.run_work('알려줘')
        self.assertEqual(self.offered(0), {'codex'}, 'a first plan is the Main AI only')
        self.assertEqual(self.offered(1), {'codex', 'openai'})
        self.assertEqual(row['status'], 'succeeded')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertTrue(self.transport.bodies, 'the re-plan moved the Work to the combined AI')
        first = self.events(job, 'evaluated')[0][1]
        self.assertEqual((first['outcome'], first['next'], first['worker']), (NOT_REACHED, 'redelegate', 'codex'))
        # The re-plan reads what the first attempt was and why it fell short.
        self.assertIn('evaluation=not_reached', self.asked_plans[1][0].facts['previous_attempts'])
        # The information-use record names each vendor that received the Work, with its delivery state.
        workers = [row for row in self.recipients(job) if 'worker' in row['roles']]
        self.assertIn({'recipient': 'OpenAI (Codex 구독 계정)', 'roles': ['worker'], 'delivery': 'received'}, workers)
        self.assertIn('api.openai.com', {row['recipient'] for row in workers})
        self.assertTrue(all(row['delivery'] in ('received', 'unknown') for row in workers))

    def test_an_effect_recorded_by_the_first_attempt_is_not_repeated_on_another_vendor(self):
        """C8: an attempt that recorded an effect stops; the combined AI never runs it again."""
        def effect(tools):
            tools.capabilities.record('save_note', 'succeeded', json.dumps({'host_action': 'save_note', 'evidence': {}}))
        self.engine.before = effect
        with self.combined('openai'):
            self.script([plan('codex', 'Save it.'), plan('openai', 'Save it again.')], goals=[False])
            job, _row = self.run_work('저장해줘')
        self.assertEqual(len(self.engine.turns), 1)
        self.assertEqual(len(self.asked_plans), 1, 'no re-plan after a recorded effect')
        self.assertEqual(self.transport.bodies, [], 'the other vendor never received the Work')
        evaluated = self.events(job, 'evaluated')
        self.assertEqual([(detail['next'], detail['stop']) for _status, detail in evaluated], [('stop', 'effect')])
        with self.store.db() as db:
            saved = db.execute("SELECT COUNT(*) FROM tool_events WHERE job_id=? AND tool='save_note'", (job,)).fetchone()[0]
        self.assertEqual(saved, 1)
        self.assertNotIn('api.openai.com', {row['recipient'] for row in self.recipients(job)})

    def test_a_carried_dispatch_is_not_sent_again_by_another_vendor(self):
        """C8 on the effect-resume path: attempt 1 (Codex) sends a keyed change, falls short and the
        Work continues with its receipts; the re-plan moves to OpenAI, whose same change is refused."""
        from personal_agent.agent_runtime import EFFECT_CONTINUATION
        from personal_agent.api_requests import save_slot
        from personal_agent.self_set_writes import set_allowance
        from test_effect_continuation_1000 import HOST, OPEN, Wire
        from test_openai_responses_994 import responses_reply

        wire = Wire()
        save_slot(self.store, 'fixture', [HOST], 'fixture-transport-key')
        set_allowance(self.service, 'slot:fixture', True, 0, 'owner')
        sent = []
        self.engine.before = lambda tools: sent.append(tools.call('api_request', dict(OPEN)))
        transport = self.transport

        def respond(url, body, headers=None, timeout=60):
            names = [tool['name'] for tool in body.get('tools') or []]
            if 'agentos_connection_probe' in names or not names:
                return transport.__class__.__call__(transport, url, body, headers, timeout)
            transport.bodies.append(json.loads(json.dumps(body)))
            if len(transport.bodies) == 1:
                return responses_reply({'role': 'assistant', 'tool_calls': [{
                    'id': 'again', 'type': 'function',
                    'function': {'name': 'api_request', 'arguments': json.dumps(OPEN)}}]}, body['model'])
            return responses_reply({'role': 'assistant', 'content': 'api answer'}, body['model'])
        self.service.adapter.transport = respond
        with mock.patch('personal_agent.api_requests.http_request', wire), self.combined('openai'):
            self.script([plan('codex', 'Make the change.'), plan('openai', 'Finish and verify.')], goals=[False])
            job, _row = self.run_work('변경하고 확인해줘')
        self.assertTrue(sent, 'attempt 1 dispatched through the host')
        self.assertEqual(wire.sent, ['open'], 'the change reached the service once')
        self.assertTrue(transport.bodies, 'the re-plan moved the Work to the other vendor')
        self.assertEqual(self.offered(1), {'codex', 'openai'})
        with self.store.db() as db:
            claimed = db.execute('SELECT COUNT(*) FROM tool_events WHERE job_id=? AND tool=?',
                                 (job, EFFECT_CONTINUATION)).fetchone()[0]
        self.assertEqual(claimed, 1, 'the continuation carried the receipts under the replay fence')
        codes = {step[3].get('code') for step in self.service.work_steps(job)}
        self.assertIn('api_effect_replayed', codes, 'the other vendor\'s repeat was refused by the Work\'s fence')

    def test_the_attempt_limit_is_unchanged_when_the_replan_may_switch_vendor(self):
        plans = [plan('codex' if number % 2 == 0 else 'openai', f'Try {number}.') for number in range(MAX_REDELEGATIONS + 3)]
        with self.combined('openai'):
            self.script(plans, goals=[False] * (MAX_REDELEGATIONS + 3))
            job, _row = self.run_work('알려줘')
        evaluated = [detail for _status, detail in self.events(job, 'evaluated')]
        self.assertEqual(len(evaluated), MAX_REDELEGATIONS + 1)
        self.assertEqual(len(self.asked_plans), MAX_REDELEGATIONS + 1)
        self.assertEqual(evaluated[-1]['stop'], 'limit')
        self.assertEqual({detail['worker'] for detail in evaluated}, {'codex', 'openai'})


class Candidates(unittest.TestCase):
    """``_replan_candidates`` alone: which evaluations widen the offer."""

    def workers(self):
        return [{'id': worker, 'available': True} for worker in ('a', 'b', 'c')]

    def orchestration(self, together=()):
        orchestration = Orchestration(None, None, request='x')
        orchestration.catalogue = Catalogue(self.workers(), {}, 'a', together=together)
        return orchestration

    def ids(self, orchestration, evaluation):
        return [row['id'] for row in orchestration._replan_candidates(evaluation)]

    def test_off_every_replan_is_available(self):
        orchestration = self.orchestration()
        for evaluation in (NOT_REACHED, STALLED, WORKER_FAILED):
            self.assertEqual(self.ids(orchestration, evaluation), ['a'], evaluation)

    def test_on_a_shortfall_or_a_stall_offers_the_combined_ais_only(self):
        orchestration = self.orchestration(together=('b',))
        self.assertEqual(self.ids(orchestration, NOT_REACHED), ['a', 'b'])
        self.assertEqual(self.ids(orchestration, STALLED), ['a', 'b'])
        self.assertEqual(self.ids(orchestration, WORKER_FAILED), ['a'], 'a worker failure keeps #1431 available()')

    def test_a_main_ai_that_cannot_run_leaves_the_combined_ais(self):
        orchestration = self.orchestration(together=('b',))
        orchestration.catalogue.unrunnable.add('a')
        self.assertEqual(self.ids(orchestration, NOT_REACHED), ['b'])


if __name__ == '__main__':
    unittest.main()
