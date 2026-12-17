"""#782: a Work the payment mode allowed requests in closes with a summary; #2045: no notice before.

Model-free: the real service, store and Telegram client over the fake Bot API transport of
``test_owner_settings_conversation._Case``; no model call is made.
"""
import json
import time
import unittest

from personal_agent import browser_session as bs
from personal_agent.messages import msg
from test_owner_settings_conversation import CHAT, GENERATION
import test_payment_autonomy_662 as mode


class ClosingLine(mode.Mode, mode._Case):
    def setUp(self):
        super().setUp()
        self.switch(True)
        self.job = self.store.job(self.store.enqueue('pay', 'closing-782', owner_typed=True))

    def event(self, tool, status, detail):
        with self.store.db() as db:
            return db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                              (self.job['id'], tool, status, json.dumps(detail), time.time())).lastrowid

    def allow(self, n):
        binding = bs.step_binding(self.job['id'], 'browser_click', 'https://pay.test/', f'pay-{n}', f'pay-{n}', 'exact')
        return self.service.browser_approvals_for(self.job).payment_autonomy(binding, f'Pay {n}', dispatch=True)

    def test_no_line_without_a_payment_mode_receipt(self):
        self.event('browser_click', 'succeeded', {'host_action': 'browser_click', 'call_id': 'c0', 'scope': 'browser'})
        self.assertIsNone(self.service.payment_autonomy_closing(self.job['id']))
        self.assertEqual(self.service._with_payment_autonomy_closing(self.job['id'], 'answer'), 'answer')

    def test_the_line_counts_observed_failed_unknown_and_stopped_from_records_only(self):
        for n in range(4):self.allow(n)
        released = self.allow(9)
        self.service._release_payment_autonomy(self.job, released)
        call = {'host_action': 'browser_click', 'scope': 'browser'}
        # Observed: a running record and its success are one call.
        self.event('browser_click', 'running', {**call, 'call_id': 'ok'})
        self.event('browser_click', 'succeeded', {**call, 'call_id': 'ok'})
        self.event('browser_click', 'failed', {**call, 'call_id': 'bad'})
        self.event('browser_click', 'failed', {**call, 'call_id': 'lost', 'effect': 'unknown'})
        self.event('browser_click', 'running', {**call, 'call_id': 'cut'})
        # Refused before any hand-off: no effect, so not counted.
        self.event('browser_click', 'failed', {**call, 'call_id': 'refused', 'ran': False})
        line = self.service.payment_autonomy_closing(self.job['id'])
        self.assertEqual(line, ' '.join((msg('payment_autonomy.closing', allowed=4), msg('payment_autonomy.closing_failed', failed=1),
                                         msg('payment_autonomy.closing_unknown', unknown=2), msg('payment_autonomy.closing_stopped', stopped=1))))
        self.assertEqual(self.service._with_payment_autonomy_closing(self.job['id'], 'answer'), 'answer\n\n' + line)

    def test_no_effect_recorded_is_said_as_none_not_as_success(self):
        self.allow(1)
        self.assertEqual(self.service.payment_autonomy_closing(self.job['id']),
                         msg('payment_autonomy.closing', allowed=1) + ' ' + msg('payment_autonomy.closing_unseen'))

    def test_an_observed_result_adds_no_counts_1971(self):
        self.allow(1)
        self.event('browser_click', 'succeeded', {'host_action': 'browser_click', 'scope': 'browser', 'call_id': 'ok'})
        self.assertEqual(self.service.payment_autonomy_closing(self.job['id']), msg('payment_autonomy.closing', allowed=1))

    def test_nothing_is_sent_before_the_answer_and_an_answerless_end_names_the_orders_2045(self):
        # #2045 live: each order sent a notice with the raw request, then the round's answer said it again.
        self.allow(1)
        self.allow(2)
        with self.store.db() as db:
            told = db.execute("SELECT COUNT(*) FROM messages WHERE job_id=? AND role='assistant'", (self.job['id'],)).fetchone()[0]
        self.assertEqual(told, 0, 'the answer tells the owner; nothing is told before it')
        self.assertEqual([name for name, _body in self.telegram if name in ('sendMessage', 'editMessageText')], [])
        named = self.service.payment_autonomy_closing(self.job['id'], name=True)
        self.assertTrue(named.endswith('\n- Pay 1\n- Pay 2'), named)
        self.assertNotIn('Pay 1', self.service.payment_autonomy_closing(self.job['id']))

    def test_the_last_resort_failure_reply_names_a_sent_order_2045(self):
        # Codex P2 on #2046: a finalizer failure falls back to a fresh reply; it still names the order.
        from types import SimpleNamespace
        self.allow(1)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))
        executor = self.service.work_executor
        run = SimpleNamespace(job=self.store.job(self.job['id']), host_cause=None, reply_notice='', response='', work_budget=None, context_approval_needed=[False], attempt_start=0,
                              outcome=None)
        executor._fail_work_terminal_fenced(run)
        with self.store.db() as db:
            replies = [row[0] for row in db.execute("SELECT content FROM messages WHERE job_id=? AND role='assistant'",
                                                    (self.job['id'],))]
        self.assertEqual(len(replies), 1, replies)
        self.assertIn('\n- Pay 1', replies[0])
        # The Telegram reply is rendered from the Work's row, not its transcript (Codex P2 on #2046).
        job = self.store.job(self.job['id'])
        self.assertIn('\n- Pay 1', self.service.telegram_result_text(
            job['response'], job['owner_cause'] or job['error'], job['status']))

    def test_an_ordinary_failure_reply_names_a_sent_order_2045(self):
        from types import SimpleNamespace
        self.allow(1)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))
        run = SimpleNamespace(job=self.store.job(self.job['id']), host_cause=None, reply_notice='', response='boom',
                              outcome=None, work_budget=None, context_approval_needed=[False], attempt_start=0,
                              work_sources=set(), work_capabilities=[None], claimed_at=0)
        self.service.work_executor._fail_work_fenced(run, RuntimeError('boom'))
        job = self.store.job(self.job['id'])
        self.assertIn(job['status'], ('failed', 'unknown'))
        self.assertIn('\n- Pay 1', self.service.telegram_result_text(
            job['response'], job['owner_cause'] or job['error'], job['status']))

    def test_a_work_cut_off_by_a_restart_names_a_sent_order_2045(self):
        # Codex P2 on #2046: recovery marks the Work interrupted; its one reply still names the order.
        self.allow(1)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))
        self.service.recover_interrupted_work()
        job = self.store.job(self.job['id'])
        self.assertEqual(job['status'], 'interrupted')
        text = self.service.telegram_result_text(job['response'], job['error'], job['status'])
        self.assertIn('\n- Pay 1', text)

    def test_an_unknown_outcome_reply_names_a_sent_order_2045(self):
        # Codex P2/P1 on #2046: the normal finish delivers an unknown outcome from its statement alone.
        from personal_agent.work_execution import WorkRun
        self.allow(1)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))
        run = WorkRun(self.store.job(self.job['id']), time.time())
        run.response = 'answer'
        run.outcome = 'unknown'
        run.unknown_statement = '결과를 확인하지 못했어요.'
        self.service._finish_work(run)
        job = self.store.job(self.job['id'])
        self.assertEqual(job['status'], 'unknown')
        text = self.service.telegram_result_text(job['response'], job['owner_cause'] or job['error'], job['status'])
        self.assertTrue(text.startswith('결과를 확인하지 못했어요.') and '\n- Pay 1' in text, text)

    def test_an_order_without_a_description_is_named_by_its_request_2045(self):
        # Codex P2 on #2046: a code run's label without the AI's note starts with the money line.
        from personal_agent.code_run import APPROVAL_FIELDS_LABEL, APPROVAL_FIELDS_OK, APPROVAL_MONEY_LINE
        from personal_agent.payment_authority import _order_name
        fields = f'{APPROVAL_FIELDS_LABEL}\n종목: 183300\n수량: 1\n{APPROVAL_FIELDS_OK}'
        self.assertEqual(_order_name(f'{APPROVAL_MONEY_LINE}\n\n{fields}\n\n보낼 요청: POST host/order'), '종목: 183300 · 수량: 1')
        self.assertEqual(_order_name(f'{APPROVAL_MONEY_LINE}\n\n보낼 요청: POST host/order\n내용: {{}}'), '보낼 요청: POST host/order')
        self.assertEqual(_order_name(f'코미코 1주 매도\n\n{APPROVAL_MONEY_LINE}'), '코미코 1주 매도')


if __name__ == '__main__':
    unittest.main()
