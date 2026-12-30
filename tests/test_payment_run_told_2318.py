"""#2318: a ``when_needed`` run that sent a payment or an order reaches the owner, whatever the notify judgment says.

The fake judge always answers "hold". The watch, its runs, the settlement and the notification are the shipped code;
the run's recorded call is a fixture row in the form ``api_requests`` and the browser route write.
"""
import json

from personal_agent import preparations as prep
from personal_agent import work_status as ws
from test_preparations import _WatchCase, watch_engine

HELD = (prep.DECISION_QUIET, prep.REASON_JUDGED_NOT_NEEDED)
TOLD = (prep.DECISION_NOTIFY, prep.REASON_EFFECT_PLACED)


class PaymentRunsAreTold(_WatchCase):
    def setUp(self):
        super().setUp()
        self.service.use_decision_engine(watch_engine([False] * 30))
        self.watched = self.watch()
        self.assertEqual(self.service.preparations.get(self.watched['id'])['delivery_mode'], prep.DELIVERY_WHEN_NEEDED)

    def run_slot(self, answer, *events, effect_state=None):
        row = self.service.preparations.get(self.watched['id'])
        self.now = max(self.now, row['due_at']) + 1
        self.assertTrue(self.tick())
        self.script = [{'content': answer}] * 2
        self.assertTrue(self.service.run_one())
        work_id = self.service.preparations.get(self.watched['id'])['last_run_job_id']
        with self.store.db() as db:
            for tool, status, detail in events:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (work_id, tool, status, json.dumps(detail), self.now))
            if effect_state:
                db.execute('UPDATE jobs SET effect_state=? WHERE id=?', (effect_state, work_id))
        self.assertTrue(self.tick())
        self.service.deliver_notification()
        row = self.service.preparations.get(self.watched['id'])
        return row['last_decision'], row['last_decision_reason']

    def sent(self, text):
        return sum(text in message for message in self.texts())

    def test_a_run_that_sent_an_order_is_told_once_and_the_next_quiet_run_is_not(self):
        self.assertEqual(self.run_slot('Ordered and filled.', ('api_dispatch', 'observed', {'evidence': {'effect': 'payment'}})), TOLD)
        self.assertEqual(self.sent('Ordered and filled.'), 1)
        self.assertEqual(self.run_slot('Nothing changed.'), HELD)
        self.assertEqual((self.sent('Ordered and filled.'), self.sent('Nothing changed.')), (1, 0))

    def test_a_payment_whose_answer_never_came_back_is_told(self):
        self.assertEqual(self.run_slot('The result is unknown.', ('api_dispatch', 'dispatching', {'evidence': {'effect': 'payment'}})), TOLD)

    def test_a_payment_pressed_in_the_browser_is_told(self):
        self.assertEqual(self.run_slot('Paid.', ('browser_click', 'succeeded', {'declared_effect': 'payment'})), TOLD)

    def test_a_browser_payment_that_could_not_be_confirmed_is_told(self):
        """#2328: the press reached the page; whether it paid is unknown."""
        self.assertEqual(self.run_slot('The payment could not be confirmed.', (
            'browser_click', 'failed', {'declared_effect': 'payment', 'code': 'press_unconfirmed', 'effect': 'unknown'})), TOLD)

    def held(self, *event):
        self.assertEqual(self.run_slot('No payment was sent.', event), HELD)
        self.assertEqual(self.sent('No payment was sent.'), 0)

    def test_a_payment_that_was_never_sent_stays_with_the_judgment(self):
        self.held('api_dispatch', 'claimed', {'evidence': {'effect': 'payment'}})

    def test_a_payment_cancelled_before_sending_stays_with_the_judgment(self):
        self.held('api_dispatch', 'cancelled', {'evidence': {'effect': 'payment'}})

    def test_a_refused_payment_press_stays_with_the_judgment(self):
        self.held('browser_click', 'failed', {'declared_effect': 'payment', 'effect': 'none'})

    def test_a_change_that_is_no_payment_stays_with_the_judgment(self):
        self.held('api_dispatch', 'observed', {'evidence': {'effect': 'mutate'}})

    def test_what_a_run_changes_in_still_itself_tells_nobody(self):
        """The rule of a frequent ``send`` row reads this Work state; here it would tell nearly every run."""
        self.assertEqual(self.run_slot('Kept a note.', effect_state=ws.EFFECT_APPLIED), HELD)
