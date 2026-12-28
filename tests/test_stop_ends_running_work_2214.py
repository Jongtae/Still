"""#2214: a stop typed in another conversation ends the running Work it is about, and cancels nothing in its place.

Live, 2026-12-26: "stop" typed in Slack reached a Work running from Telegram, and the follow-up judgment read it as
cancelling that Work, but Still could end only a queued or waiting one.  The obeyed stop was judged a poor answer and
the request was delegated again; a change still asked for approval; and the stop, run as a request of its own,
cancelled a reservation instead.

Evidence class: model-free, fixture transports.  Telegram ``ingest_update``, the Slack Socket Mode listener, ``run_one``,
the approval queue and the write tools' entry point run unchanged; the subscription CLI and the judgments are scripted.
"""
import contextlib
import threading
import time
from unittest import mock

from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.bounded_execution import interruption_error
from personal_agent.api_requests import save_slot
from personal_agent.browser_jar import MemoryKey
from personal_agent.conversation_handoff import FOLLOWUP_CANCEL, FOLLOWUP_CORRECTION, FOLLOWUP_REFERENCE, FOLLOWUP_RETRY
from personal_agent.conversation_surface import OWNER_PROMPT_KINDS, notice_binding
from personal_agent.decision import OUTCOME_DECIDED, SelectionDecision, fixture_confidence
from personal_agent.effect_ledger import WORK_STOP_KEY
from personal_agent.messages import msg
from personal_agent.quickstart_service import MEMORY_PROMPT_KINDS
from owner_act_script import literal, with_owner_acts
from test_orchestrator import Harness, plan
from test_slack_surface import APP_TOKEN, BOT_TOKEN, DM, OWNER, FakeSlack, FakeSocket

CHAT, GENERATION = 8181, 'g1'
TASK, STOP = 'draw the walking route between the four places', 'stop it'
CHANGE = {'slot': 'table', 'url': 'https://table.test/deposits', 'method': 'POST', 'body': '{"amount":"10"}',
          'effect': 'payment', 'approval_note': 'Pay the deposit of 10.'}


class TwoMessengers(Harness):
    """The owner's Telegram chat and Slack direct message on one service, with a scripted CLI."""

    def setUp(self):
        super().setUp()
        self.telegram, self.update, self.stop_turns = [], 100, 0
        self.service.telegram_transport = self.telegram_api
        self.store.secret('telegram_token', '1:fixture')
        self.store.put('telegram', {'enabled': True, 'user_id': CHAT, 'generation': GENERATION, 'cursor': 0})
        self.slack, FakeSocket.made = FakeSlack(), []
        self.service.slack_web, self.service.slack_socket = self.slack.client, FakeSocket
        self.service.connect_slack({'bot_token': BOT_TOKEN, 'app_token': APP_TOKEN, 'owner_user_id': OWNER})
        self.service.slack_surface.receive()
        self.slack.messages.clear()
        self.service.steer_spawn = lambda target: target()
        self.store.api_slot_key = MemoryKey()
        save_slot(self.store, 'table', ['table.test'], 'secret-table-123456789', money=True)
        self.relations = {STOP: FOLLOWUP_CANCEL}

    def telegram_api(self, url, body=None, headers=None, timeout=60):
        method = url.rsplit('/', 1)[-1]
        self.telegram.append((method, body))
        return {'ok': True, 'result': {'message_id': 9000 + len(self.telegram)} if method == 'sendMessage' else True}

    def judged(self, *goals):
        """One plan per attempt; the follow-up judgment links a message named in ``relations`` to the task."""
        engine = self.script([plan('codex', f'Attempt {number}.', model='' if number % 2 else 'gpt-5.6-luna')
                              for number in range(1, 9)], goals=list(goals))
        self.same_first_plan = True

        def choose(context, candidates, question):
            if context.purpose != 'conversation-followup':
                return None
            relation = self.relations.get(context.facts['owner_message'])
            work = next((n for n in range(1, 9) if context.facts.get(f'w{n}_owner_message') == TASK), None)
            return SelectionDecision(OUTCOME_DECIDED, f'{relation} w{work}' if relation and work else 'none-of-these',
                                     candidates, fixture_confidence())
        engine._choose = choose
        return with_owner_acts(engine, literal)

    def in_telegram(self, text, run=True):
        self.update += 1
        self.service.ingest_update({'update_id': self.update, 'message': {
            'message_id': self.update, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'},
            'text': text, 'date': int(time.time())}}, GENERATION)
        if run:
            self.assertTrue(self.service.run_one())
        return self.job(text)

    def in_slack(self, text=STOP):
        """Typed in Slack and run beside the Work that is running, as another lane does."""
        errors = []

        def run():
            try:
                ts = self.slack.tick()
                FakeSocket.made[-1].deliver('events_api', {
                    'team_id': 'T0TEAM01', 'api_app_id': 'A0001', 'type': 'event_callback', 'event_id': f'Ev{ts}',
                    'event': {'type': 'message', 'channel': DM, 'channel_type': 'im', 'user': OWNER, 'text': text, 'ts': ts}})
                self.assertTrue(self.service.run_one())
            except BaseException as exc:  # noqa: BLE001 - raised again on the test's thread
                errors.append(exc)
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(30)
        if errors:
            raise errors[0]
        return self.job(text)

    def job(self, text):
        with self.store.db() as db:
            row = db.execute('SELECT * FROM jobs WHERE message=? ORDER BY created DESC LIMIT 1', (text,)).fetchone()
        return dict(row) if row else None

    def during(self, *steps):
        """What the scripted CLI does in its turns, one step per turn; a stop run as a request does what the live one did."""
        steps = list(steps)

        def before(tools):
            stop = self.job(STOP)
            if stop and tools.capabilities.job_id == stop['id']:
                self.stop_turns += 1
                for row in self.service.preparations.rows():
                    self.service.cancel_preparation(row['id'])
            elif steps:
                steps.pop(0)(tools)
        self.engine.before = before

    def deliver(self):
        slack = self.service.slack_surface
        for send in (self.service.deliver_one, self.service.deliver_notification, slack.deliver_reply, slack.deliver_notification):
            while send():
                pass

    def told(self):
        return [body['text'] for method, body in self.telegram if method == 'sendMessage']

    def record(self, tools, status, detail):
        """The record the bridge keeps of one finished call."""
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (tools.capabilities.job_id, 'api_request', status, detail, time.time()))

    def reservation(self):
        return self.service.preparations.create(
            kind='prepare', goal='check the restaurant for the walk', due_at=time.time() + 3600, timezone='Asia/Seoul',
            recurrence=None, channel='telegram', created_from='settings', state=prep.STATE_SCHEDULED,
            accepted_by=prep.ACCEPTED_OWNER_SETTINGS)['id']


def change(tools):
    """The worker tries the change; what it gets back is the refusal's code."""
    try:
        tools.capabilities.execute('api_request', dict(CHANGE))
    except ToolError as exc:
        return exc.code


class TheOwnersTwoTests(TwoMessengers):
    def test_a_read_only_task_ends_with_no_second_attempt_and_no_late_result(self):
        kept = self.reservation()
        self.judged(False, True)     # an obeyed stop is judged a poor answer; the second attempt would be fine
        self.during(lambda tools: self.in_slack())
        self.engine.answers = ['I stopped looking for the route.', 'Here is the whole route.']
        task = self.in_telegram(TASK)
        self.deliver()
        self.assertEqual(len(self.engine.turns), 1, 'the request is not delegated again')
        self.assertEqual(task['status'], 'cancelled')
        self.assertNotIn('route', ' '.join(self.told()))
        self.assertEqual(self.stop_turns, 0, 'the stop is not run as a request of its own')
        self.assertEqual(self.service.preparations.get(kept)['state'], prep.STATE_SCHEDULED)

    def test_a_stop_before_the_change_leaves_no_approval_request(self):
        self.judged(False)
        codes = []
        self.during(lambda tools: (self.in_slack(), codes.append(change(tools))))
        self.engine.answers = ['I asked for your approval.']
        task = self.in_telegram(TASK)
        self.deliver()
        self.assertIsNone(self.service._browser_request(task['id']), codes)
        self.assertNotIn('approval', ' '.join(self.told()))
        self.assertEqual(task['status'], 'cancelled')

    def test_a_stop_after_the_request_withdraws_it(self):
        self.judged(False)
        self.during(change)
        self.engine.answers = ['I asked for your approval.']
        task = self.in_telegram(TASK)
        self.deliver()
        self.assertEqual(self.service._browser_request(task['id'])['state'], 'requested')
        self.in_slack()
        self.assertIsNone(self.service._browser_request(task['id']))
        self.assertEqual(self.stop_turns, 0)


class WhatTheOwnerReads(TwoMessengers):
    def test_each_chat_gets_one_short_line(self):
        self.judged(False)
        self.during(lambda tools: self.in_slack())
        task = self.in_telegram(TASK)
        self.deliver()
        self.assertEqual(self.told(), [msg('continuity.stopped_here')], 'the request is not left silent, and gets no result')
        self.assertEqual(self.slack.posted(), [msg('continuity.stopping_work')])
        self.assertEqual((task['relation_kind'], self.job(STOP)['related_job_id']), (None, task['id']))

    def test_a_waiting_request_is_said_to_be_withdrawn_and_its_own_chat_hears_nothing_more(self):
        self.judged(False)
        self.during(change)
        self.in_telegram(TASK)
        self.deliver()
        before = self.told()
        self.in_slack()
        self.deliver()
        self.assertEqual(self.slack.posted(), [msg('continuity.stopped_waiting_work')])
        self.assertEqual(self.told(), before)

    def test_a_change_made_before_the_stop_is_said_to_stay(self):
        self.judged(False)

        def step(tools):
            self.record(tools, 'succeeded', '{"host_action":"api_request","declared_effect":"mutate","evidence":{"status":200}}')
            self.in_slack()
        self.during(step)
        task = self.in_telegram(TASK)
        self.deliver()
        stays = ' ' + msg('continuity.stopped_changes_stay')
        self.assertEqual(task['effect_state'], 'applied')
        self.assertEqual(self.told(), [msg('continuity.stopped_here') + stays])
        self.assertEqual(self.slack.posted(), [msg('continuity.stopping_work') + stays])


    def test_a_finished_change_is_told_even_when_another_step_was_held(self):
        self.judged(False)

        def step(tools):
            self.record(tools, 'succeeded', '{"host_action":"api_request","declared_effect":"mutate","evidence":{"status":200}}')
            work = tools.capabilities.job_id
            self.service._put_browser_login(work, {'work_id': work, 'state': 'requested', 'explicit': True, 'nonce': 'n',
                                                   'url': 'https://shop.example/login', 'requested_at': time.time()})
            self.in_slack()
        self.during(step)
        task = self.in_telegram(TASK)
        self.deliver()
        self.assertEqual(task['effect_state'], 'withheld')
        self.assertIn(msg('continuity.stopped_changes_stay'), self.told()[0])
        self.assertIn(msg('continuity.stopped_changes_stay'), self.slack.posted()[0])


class TheAnswerThatAskedForIt(TwoMessengers):
    """A Work whose answer asks for the approval, stopped before that answer went out."""
    ASKS = 'Please approve the deposit.'

    def waiting(self):
        self.judged(False)
        self.during(change)
        self.engine.answers = [self.ASKS]
        return self.in_telegram(TASK)

    def transcript(self, work):
        with self.store.db() as db:
            return [row['content'] for row in db.execute(
                "SELECT content FROM messages WHERE job_id=? AND role='assistant' ORDER BY id", (work,))]

    def test_an_answer_not_sent_yet_becomes_the_stop(self):
        task = self.waiting()
        self.in_slack()
        self.deliver()
        self.assertEqual(self.told(), [msg('continuity.stopped_here')])
        self.assertEqual(self.transcript(task['id']), [msg('continuity.stopped_here')])

    def test_the_same_from_slack_stopped_in_telegram(self):
        self.judged(False)
        self.during(change)
        self.engine.answers = [self.ASKS]
        task = self.in_slack(TASK)
        self.service.conversation_focus.record(
            type('Seen', (), {'intent': 'conversation', 'authority': 'owner', 'argument': None})(), task['id'])
        self.in_telegram(STOP)
        self.deliver()
        self.assertEqual((self.slack.posted(), self.told()),
                         ([msg('continuity.stopped_here')], [msg('continuity.stopped_waiting_work')]))

    def test_an_answer_being_sent_or_sent_stays_as_it_is(self):
        for when in ('during', 'after'):
            with self.subTest(when=when):
                self.setUp()
                task, send = self.waiting(), self.service.telegram_transport

                def sending(url, body=None, headers=None, timeout=60):
                    if url.endswith('/sendMessage') and when == 'during' and not self.job(STOP):
                        self.in_slack()
                    return send(url, body, headers, timeout)
                self.service.telegram_transport = sending
                self.service.deliver_one()
                if when == 'after':
                    self.in_slack()
                self.deliver()
                self.assertEqual([self.ASKS in text for text in self.told()], [True])
                self.assertIn(self.ASKS, self.transcript(task['id'])[0])
                self.assertEqual(self.job(TASK)['status'], 'cancelled')


class ARestartBeforeTheEnd(TwoMessengers):
    """Still stops while the stopped Work is still running, and starts again."""

    def cut_off(self, *events, owner=1):
        self.judged(False)
        work = self.in_telegram(TASK, run=False)['id']
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running',owner_typed=? WHERE id=?", (owner, work))
            for status, detail in events:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (work, 'api_request', status, detail, time.time()))
        self.store.append_config_list(WORK_STOP_KEY, work, 200)
        self.service.recover_interrupted_work()
        self.deliver()
        return self.job(TASK)

    def test_it_ends_as_stopped(self):
        task = self.cut_off(('succeeded', '{"host_action":"api_request","declared_effect":"mutate","evidence":{"status":200}}'))
        self.assertEqual(task['status'], 'cancelled')
        self.assertEqual(self.told(), [msg('continuity.stopped_here') + ' ' + msg('continuity.stopped_changes_stay')])

    def test_an_unknown_effect_keeps_the_restarts_account(self):
        task = self.cut_off(('failed', '{"host_action":"api_request","code":"effect_unknown","effect":"unknown","declared_effect":"mutate"}'))
        self.assertEqual(task['status'], 'interrupted')
        self.assertNotIn(msg('continuity.stopped_here'), ' '.join(self.told()))

    def test_a_scheduled_run_the_owner_stopped_ends_as_stopped_too(self):
        """#2203: the durable stop is only ever the owner's, whoever started the Work."""
        self.assertEqual(self.cut_off(owner=0)['status'], 'cancelled')

    def test_the_old_stop_does_not_hold_the_same_request_made_again(self):
        task, again, codes = self.cut_off(), 'do that again', []
        self.relations = {again: FOLLOWUP_RETRY}
        self.during(lambda tools: codes.append(change(tools)))
        retried = self.in_telegram(again)
        self.assertEqual(retried['related_job_id'], task['id'])
        self.assertEqual(self.service._browser_request(retried['id'])['state'], 'requested', codes)


class Races(TwoMessengers):
    def test_a_stop_while_the_answer_is_judged_starts_no_second_attempt(self):
        engine = self.judged()
        original, asked = engine._judge, []

        def judge(context, proposition):
            if context.purpose == 'goal-reached' and not asked:
                asked.append(True)
                self.in_slack()
                self.goals[:] = [False]
            return original(context, proposition)
        engine._judge = judge
        self.during()
        task = self.in_telegram(TASK)
        self.assertEqual((len(self.engine.turns), task['status']), (1, 'cancelled'))

    def test_a_work_that_ended_first_is_left_as_it_ended(self):
        self.judged(True, True)
        self.during()
        task = self.in_telegram(TASK)
        self.in_slack()
        self.assertEqual(self.job(TASK), task)
        self.assertEqual(self.stop_turns, 1, 'as before: the message runs, and its worker is told nothing was stopped')
        self.assertEqual(self.store.config(WORK_STOP_KEY, []), [])

    def test_a_work_that_ended_short_with_nothing_waiting_is_left_as_it_ended(self):
        self.judged(*[False] * 12)
        self.during()
        task = self.in_telegram(TASK)
        self.assertIn(task['status'], ('partial', 'failed'))
        self.in_slack()
        self.assertEqual(self.job(TASK), task)
        self.assertGreater(self.stop_turns, 0)

    def test_a_stop_just_before_the_answer_is_committed_wins(self):
        self.judged(True)
        self.during()
        settle = self.service._with_disclosures
        with_stop = lambda job_id, text: (self.in_slack() if job_id == self.job(TASK)['id'] else None, settle(job_id, text))[1]
        self.service._with_disclosures = with_stop
        self.assertEqual(self.in_telegram(TASK)['status'], 'cancelled')

    def test_a_stop_between_the_answer_and_its_follow_up_questions_leaves_none(self):
        self.judged(False)
        self.during(change)
        tail = self.service._after_work

        def after(run):
            if run.job['id'] == self.job(TASK)['id']:
                self.in_slack()
            return tail(run)
        self.service._after_work = after
        with mock.patch.object(self.service, 'offer_browser_login') as sign_in, \
                mock.patch.object(self.service, 'queue_settings_confirmation') as settings:
            task = self.in_telegram(TASK)
        self.assertEqual((task['status'], sign_in.called), ('cancelled', False))
        self.assertNotIn(task['id'], [call.args[0]['id'] for call in settings.call_args_list])

    def approval(self):
        self.judged(False)
        self.during(change)
        task = self.in_telegram(TASK)
        self.deliver()
        return task, self.store.notification_of(task['id'], 'browser_approval_needed')

    def test_the_request_is_gone_at_once_and_not_at_the_next_sweep(self):
        task, _prompt = self.approval()
        self.assertTrue(self.service.cancel_focused_work(task, None)[0])
        self.assertIsNone(self.service._browser_request(task['id']))

    def test_an_approval_pressed_after_the_stop_approves_nothing(self):
        task, prompt = self.approval()
        self.in_slack()
        result = self.service._decide_browser_step(task['id'], True, prompt['fingerprint'])
        self.assertEqual((result['approved'], result['resumed']), (False, False))
        self.assertEqual(self.job(TASK)['status'], 'cancelled')

    def test_a_stop_just_after_the_approval_cancels_the_continuation(self):
        task, prompt = self.approval()
        self.assertTrue(self.service._decide_browser_step(task['id'], True, prompt['fingerprint'])['resumed'])
        self.assertEqual(self.job(TASK)['status'], 'queued')
        with self.store.db() as db:     # the stop is taken up first
            db.execute("UPDATE jobs SET created=created+60 WHERE id=?", (task['id'],))
        self.service.followup_candidates = lambda current: [self.store.job(task['id'])]
        self.in_slack()
        self.assertEqual(self.job(TASK)['status'], 'cancelled')
        self.assertFalse(self.service.run_one(), 'nothing is left to run')

    def test_an_approval_pressed_while_the_stop_is_judged_is_not_carried_out(self):
        task, prompt = self.approval()
        judged, pressed = self.service.continuity.followup_context, []

        def press(candidates, current):
            pressed.append(self.service._decide_browser_step(task['id'], True, prompt['fingerprint'])['resumed'])
            return judged(candidates, current)
        with mock.patch.object(self.service, 'followup_context', press):
            self.in_slack()
        self.deliver()
        self.assertEqual((pressed, self.job(TASK)['status']), ([True], 'cancelled'))
        self.assertIsNone(self.service._browser_request(task['id']))
        self.assertEqual(self.slack.posted(), [msg('continuity.stopped_waiting_work')])
        self.assertFalse(self.service.run_one(), 'nothing is left to run')

    def test_a_request_made_as_the_stop_arrives_is_not_asked(self):
        self.judged(False)
        approvals = []

        def step(tools):
            job = self.store.job(tools.capabilities.job_id)
            self.in_slack()
            with self.assertRaises(ToolError) as refused:
                self.service.browser_approvals_for(job).request(
                    {'action': 'api_request', 'page': 'p', 'target': 't', 'step': 's'}, 'POST /deposits 10')
            approvals.append(refused.exception.code)
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(approvals, ['stopped'])

    def test_the_cli_killed_by_the_stop_ends_the_same_way(self):
        self.judged(False)
        self.during(lambda tools: self.in_slack())
        self.engine.fail = [interruption_error('stopped')]
        task = self.in_telegram(TASK)
        self.deliver()
        self.assertEqual((task['status'], self.told()), ('cancelled', [msg('continuity.stopped_here')]))

    def test_an_outcome_still_could_not_confirm_is_told_as_before_and_nothing_is_asked(self):
        self.judged(False)

        def step(tools):
            self.store.save_memory_candidate(tools.capabilities.job_id, 'profile.place.work', 'the old town')
            self.record(tools, 'failed', '{"host_action":"api_request","code":"effect_unknown","effect":"unknown","declared_effect":"mutate"}')
            self.in_slack()
        self.during(step)
        with mock.patch.object(self.service, 'offer_browser_login') as sign_in:
            task = self.in_telegram(TASK)
            self.deliver()
        self.assertEqual((task['status'], len(self.told()), sign_in.called), ('unknown', 1, False))


class AfterTheStop(TwoMessengers):
    def test_a_stopped_work_saves_no_skill(self):
        self.judged(True)
        self.during(lambda tools: self.in_slack())
        with mock.patch.object(self.service, '_settle_procedures', side_effect=lambda work, text, reached: text) as saves:
            task = self.in_telegram(TASK)
        self.assertNotIn(task['id'], [call.args[0] for call in saves.call_args_list])

    def test_a_stopped_work_asks_for_nothing(self):
        """Not for a request recorded in the same instant, nor for the drafts, offers and memories it left."""
        self.judged(False)

        def step(tools):
            work = tools.capabilities.job_id
            self.store.save_memory_candidate(work, 'profile.place.work', 'the old town')
            self.in_slack()
            self.service._put_browser_request(work, {'work_id': work, 'state': 'requested', 'offer_digest': 'd'})
        self.during(step)
        asks = ('queue_settings_confirmation', 'queue_preparation_proposal', 'offer_budget_continue', 'offer_browser_login')
        with contextlib.ExitStack() as stack:
            asked = [stack.enter_context(mock.patch.object(self.service, name)) for name in asks]
            task = self.in_telegram(TASK)
            self.deliver()
        self.assertEqual([ask.called for ask in asked], [False] * len(asks))
        self.assertIsNone(self.service._browser_request(task['id']))
        self.assertEqual(self.told(), [msg('continuity.stopped_here')])

    def test_the_same_request_can_be_asked_for_again(self):
        """The stop holds the Work it ended, not the owner's next request for the same thing."""
        self.judged(False)
        self.during(lambda tools: self.in_slack())
        task = self.in_telegram(TASK)
        again, codes = 'do that again', []
        self.relations = {again: FOLLOWUP_RETRY}
        self.during(lambda tools: codes.append(change(tools)))
        retried = self.in_telegram(again)
        self.assertEqual(retried['related_job_id'], task['id'])
        self.assertEqual(self.service._browser_request(retried['id'])['state'], 'requested', codes)

    def test_a_sign_in_window_that_shows_after_the_stop_asks_nothing(self):
        for stopped in (False, True):
            with self.subTest(stopped=stopped):
                self.setUp()
                self.judged(False)
                self.during(change)
                work = self.in_telegram(TASK)['id']
                self.service._put_browser_login(work, {
                    'work_id': work, 'state': 'opening', 'nonce': 'n', 'host': 'shop.example', 'site': 'shop.example',
                    'url': 'https://shop.example/login', 'requested_at': time.time(), 'offered_at': time.time(),
                    'deadline': time.time() + 600})
                if stopped:
                    self.in_slack()
                self.service._browser_login_opened(work, 'n', 'window')
                prompt = self.store.notification_of(work, 'browser_login_needed')
                self.assertEqual(notice_binding(self.service, prompt), None if stopped else {})
                # Pressed all the same, it signs in and starts nothing.
                self.service._request_login_decision(work, 'n', 'resume')
                self.service._reconcile_browser_login(work)
                if stopped:
                    self.assertEqual(self.job(TASK)['status'], 'cancelled')

    def test_what_was_added_to_the_stopped_work_does_not_run_on_its_own(self):
        engine, added = self.judged(False), 'also add the address'
        choose = engine._choose

        def steers(context, candidates, question):
            if context.purpose == 'running-work-steer' and context.facts.get('owner_message') == added:
                return SelectionDecision(OUTCOME_DECIDED, next(c for c in candidates if c.startswith('steer:')), candidates,
                                         fixture_confidence())
            return choose(context, candidates, question)
        engine._choose = steers

        def step(tools):
            thread = threading.Thread(target=lambda: self.in_telegram(added, run=False))
            thread.start()
            thread.join(30)
            self.in_slack()
        self.during(step)
        task = self.in_telegram(TASK)
        self.assertEqual((self.job(added)['relation_kind'], self.job(added)['related_job_id']), ('steer', task['id']))
        while self.service.run_one():
            pass
        self.assertEqual(len(self.engine.turns), 1)
        self.deliver()
        self.assertNotIn('cli answer', self.told())

    def test_nothing_resumes_a_stopped_work(self):
        self.judged(False)
        self.during(lambda tools: self.in_slack())
        self.in_telegram(TASK)
        self.deliver()
        self.assertFalse(self.service.run_one())
        self.assertEqual(self.job(TASK)['status'], 'cancelled')


class WhatAStoppedWorkStillSays(TwoMessengers):
    """One check, where every surface takes up a notice: a stopped Work asks nothing, whenever it queued the question."""
    ASKS = ('context_approval_needed', 'browser_approval_needed', 'budget_continue', 'browser_login_needed',
            'settings_change_proposed', 'preparation_proposed', *MEMORY_PROMPT_KINDS, 'line_terms:l:2', 'line_protective:p')
    TELLS = ('delivery_unknown', 'preparation_scheduled', 'line_rule:l:2', 'line_stopped:l', 'line_terms_applied:l:2',
             'location_not_continued')

    def test_every_kind_that_asks_is_refused_and_what_only_tells_is_not(self):
        self.judged(False)
        self.during(change)
        work, service = self.in_telegram(TASK)['id'], self.service
        # Each question is still open, so only the stop can withdraw it.
        still_open = [
            (self.store, 'context_attachment', {'approved': 0, 'assistant_id': 'a'}), (service, 'context_assistant_id', 'a'),
            (service, 'external_model', True), (service, '_browser_request', {'state': 'requested', 'offer_digest': 'f'}),
            (service, 'step_approval_pending', True), (service, 'budget_continue_offer', {'nonce': 'f'}),
            (service, 'budget_continue_current', True), (service, '_browser_login', {'state': 'offered', 'nonce': 'f'}),
            (service, 'offered_settings_drafts', ['draft']), (service, 'offered_proposals', (['proposal'], 0)),
            (service, 'bind_memory_prompt', {'candidates': ['c']}), (service, 'scheduled_notice_text', 'told'),
            (service.preparations_service, 'line_notice_text', 'told')]

        def shown():
            with contextlib.ExitStack() as stack:
                for owner, name, value in still_open:
                    stack.enter_context(mock.patch.object(owner, name, return_value=value))
                return [kind for kind in self.ASKS + self.TELLS if notice_binding(
                    service, {'id': 'n', 'job_id': work, 'kind': kind, 'fingerprint': 'f'}) is not None]
        self.assertEqual(shown(), list(self.ASKS + self.TELLS))
        self.in_slack()
        self.assertEqual(shown(), list(self.TELLS))
        self.assertLessEqual(set(OWNER_PROMPT_KINDS) - {'approval_needed'}, set(self.ASKS))

    def test_a_proposal_queued_before_or_just_after_the_stop_is_not_sent(self):
        for home in ('telegram', 'slack'):
            for stop in (None, 'before', 'after'):
                with self.subTest(home=home, stop=stop):
                    self.setUp()
                    self.judged(False)

                    def step(tools):
                        self.service.preparations.create(
                            kind='prepare', goal='check the weather', due_at=time.time() + 3600, timezone='Asia/Seoul',
                            recurrence=None, channel='telegram', created_from=tools.capabilities.job_id, state=prep.STATE_PROPOSED)
                        change(tools)
                    self.during(step)
                    queue = self.service.queue_preparation_proposal

                    def stopping():
                        if home == 'telegram':
                            return self.in_slack()
                        self.service.conversation_focus.record(
                            type('Seen', (), {'intent': 'conversation', 'authority': 'owner', 'argument': None})(), self.job(TASK)['id'])
                        thread = threading.Thread(target=lambda: self.in_telegram(STOP))
                        thread.start()
                        thread.join(30)

                    def queued(job):
                        mine = job['id'] == self.job(TASK)['id']
                        if mine and stop == 'after':    # past the tail's own look at the stop
                            stopping()
                        queue(job)
                        if mine and stop == 'before':
                            stopping()
                    with mock.patch.object(self.service, 'queue_preparation_proposal', queued):
                        work = (self.in_telegram if home == 'telegram' else self.in_slack)(TASK)['id']
                    self.assertEqual(self.store.notification_of(work, 'preparation_proposed')['state'], 'queued')
                    self.deliver()
                    self.assertEqual(self.job(TASK)['status'], 'cancelled' if stop else 'partial')
                    self.assertEqual(self.store.notification_of(work, 'preparation_proposed')['state'], 'cancelled' if stop else 'sent')
                    self.assertEqual(any('check the weather' in text for text in self.told() + self.slack.posted()), not stop)


class WhatDoesNotChange(TwoMessengers):
    def goes_on(self, text, relation):
        self.relations = {text: relation} if relation else {}
        self.judged(True, True)
        self.during(lambda tools: self.in_slack(text))
        self.engine.answers = ['answer to the other message', 'Here is the whole route.']
        task = self.in_telegram(TASK)
        self.assertEqual(task['status'], 'succeeded')
        self.assertEqual(self.store.config(WORK_STOP_KEY, []), [])
        self.assertEqual(len(self.engine.turns), 2, 'the message runs as before')

    def test_a_correction_an_addition_a_question_and_other_requests_do_not_stop_it(self):
        for text, relation in (('make it three places', FOLLOWUP_CORRECTION), ('also add the address', FOLLOWUP_REFERENCE),
                               ('how far along are you?', FOLLOWUP_REFERENCE), ('what is the weather', None),
                               ('cancel my reservation at the restaurant', None)):
            with self.subTest(text=text):
                self.setUp()
                self.goes_on(text, relation)

    def test_a_queued_work_is_withdrawn_as_before(self):
        self.judged()
        self.in_telegram(TASK, run=False)
        with self.store.db() as db:     # behind the stop, so the stop runs first
            db.execute('UPDATE jobs SET created=created+60')
        self.service.conversation_focus.record(
            type('Seen', (), {'intent': 'conversation', 'authority': 'owner', 'argument': None})(), self.job(TASK)['id'])
        self.in_slack()
        self.assertEqual(self.job(TASK)['status'], 'cancelled')
        self.assertEqual(self.job(STOP)['response'], msg('quickstart_service.cancelled_request'))

    def test_a_scheduled_run_is_not_ended(self):
        row = self.reservation()
        run = self.store.enqueue('5-minute check', f'{prep.REQUEST_KEY_PREFIX}{row}:1', f'telegram:{GENERATION}', CHAT)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (run,))
        self.assertIsNone(self.service.continuity._stop_owner_work(run))
        self.assertEqual((self.store.job(run)['status'], self.store.config(WORK_STOP_KEY, [])), ('running', []))
