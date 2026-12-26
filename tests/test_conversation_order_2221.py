"""#2221: a conversation's Works are taken, and each message answered once, in the order of the owner's acts.

Evidence class: model-free, fixture transports, on the real store, claim and steer code.
"""
import json
import time

from personal_agent.agent_runtime import STEER_EVENT
from personal_agent.messages import msg
from personal_agent.quickstart_service import STEER_FOLDED_TEXT, STEER_NOT_APPLIED

from test_steer_running_work import FIRST, REMARK, _SteerCase
from test_work_lanes_970_concurrent import enqueue, finish, lane  # noqa: F401 - fixture


def set_status(store, work, status):
    with store.db() as db:
        db.execute('UPDATE jobs SET status=? WHERE id=?', (status, work))


def resume(store, work, tool='action_continuation'):
    """What ``_queue_action_continuation`` and ``resume_settings_work`` commit when a Work is queued again."""
    with store.db() as db:
        db.execute("UPDATE jobs SET status='queued' WHERE id=?", (work,))
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work, tool, 'queued', '{}', time.time()))


def claim_all(service, store):
    order = []
    while isinstance(job := service._claim_queued_work(), dict):
        order.append(job['id'])
        finish(store, job['id'])
    return order


def test_a_resumed_work_stands_where_the_approval_does(lane):
    service, store, _ = lane
    for tool in ('action_continuation', 'settings_continuation'):
        first = enqueue(store, tool + '-first', chat=7)
        assert service._claim_queued_work()['id'] == first
        set_status(store, first, 'partial')
        before = enqueue(store, tool + '-before', chat=7)
        resume(store, first, tool)
        after = enqueue(store, tool + '-after', chat=7)
        assert claim_all(service, store) == [before, first, after]


def test_background_works_keep_their_arrival_order(lane):
    service, store, _ = lane
    first = enqueue(store, 'first', owner=False)
    assert service._claim_queued_work()['id'] == first
    set_status(store, first, 'partial')
    second = enqueue(store, 'second', owner=False)
    resume(store, first)
    assert claim_all(service, store) == [first, second]


class OneAnswerPerMessage(_SteerCase):
    def steered(self):
        """``FIRST`` runs and is steered by ``REMARK``; both Works' ids."""
        self.typed(FIRST)
        self.assertEqual(self.service._claim_queued_work()['message'], FIRST)
        self.typed(REMARK)
        jobs = self.jobs()
        self.assertEqual(jobs[REMARK]['relation_kind'], 'steer')
        return jobs[FIRST]['id'], jobs[REMARK]['id']

    def test_a_message_run_as_its_own_work_is_not_handed_to_the_resumed_work(self):
        first, remark = self.steered()
        set_status(self.store, first, 'partial')
        self.script = [{'content': '알겠어요.'}] * 4
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.store.job(remark)['status'], 'succeeded')
        set_status(self.store, first, 'running')
        self.assertEqual(self.store.claim_steers(first), [])

    def test_a_covered_message_is_settled_while_the_conversation_is_busy(self):
        first, remark = self.steered()
        self.assertEqual(self.store.claim_steers(first), [REMARK])
        with self.store.db() as db:
            self.store.answer_steers(first, 0, db)
        set_status(self.store, first, 'partial')
        self.typed('다른 이야기')
        set_status(self.store, self.jobs()['다른 이야기']['id'], 'running')
        calls = len(self.model_calls)
        self.assertTrue(self.service.run_one())
        self.assertEqual((self.store.job(remark)['status'], self.store.job(remark)['response']),
                         ('succeeded', STEER_FOLDED_TEXT))
        self.assertEqual(len(self.model_calls), calls)

    def test_an_uncovered_message_still_waits_for_the_conversation(self):
        first, remark = self.steered()
        set_status(self.store, first, 'partial')
        self.typed('다른 이야기')
        set_status(self.store, self.jobs()['다른 이야기']['id'], 'running')
        self.assertFalse(self.service._claim_queued_work())
        self.assertEqual(self.store.job(remark)['status'], 'queued')

    def test_a_message_that_started_on_its_own_is_never_folded_when_it_resumes(self):
        first, remark = self.steered()
        self.store.claim_steers(first)
        set_status(self.store, first, 'failed')
        self.assertEqual(self.service._claim_queued_work()['id'], remark)
        set_status(self.store, remark, 'partial')
        with self.store.db() as db:
            self.store.answer_steers(first, 0, db)
        set_status(self.store, first, 'succeeded')
        resume(self.store, remark)
        self.assertFalse(self.service.fold_delivered_steer(self.service._claim_queued_work()))

    def test_the_reason_recorded_for_another_message_is_not_said_in_the_works_own_reply(self):
        first, remark = self.steered()
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (first, STEER_EVENT, STEER_NOT_APPLIED, json.dumps({'reason': 'owner'}), time.time()))
        self.assertEqual(self.service.steer_disposition_notice(self.store.job(first)), '')
        self.assertEqual(self.service.steer_disposition_notice(self.store.job(remark)),
                         msg('steer.not_applied.owner'))


del _SteerCase
