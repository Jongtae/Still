"""#2219: a stop typed in the running Work's own chat ends it, as one from another messenger does (#2214).

The follow-up judgment is asked beside the steer judgment; a ``cancel`` of a running Work of that chat stops it and the
message is answered, not steered.  Anything else goes the way it went.

Evidence class: model-free.  Telegram and Slack ingestion, routing, the executor and the store are real; the CLI and the
judgments are scripted, so nothing here says how a real model reads a message (evals/records/2219-same-chat-stop).
"""
import contextlib
import threading
import time
from unittest import mock

from personal_agent import preparations as prep
from personal_agent.conversation_handoff import FOLLOWUP_CANCEL, FOLLOWUP_CORRECTION, FOLLOWUP_REFERENCE
from personal_agent.decision import OUTCOME_DECIDED, SelectionDecision, fixture_confidence
from personal_agent.messages import msg
import test_stop_ends_running_work_2214 as stop_2214
from test_stop_ends_running_work_2214 import CHAT, GENERATION, STOP, TASK, change

OTHER = 'find a cafe near the first place'
ADDITION = 'also add the address'
STOPPING = msg('continuity.stopping_work')
FAILS = 'fails'


class Named(str):
    """A Work the steer judgment names by its id."""


class SameChat(stop_2214.TwoMessengers):
    """One chat; ``steer`` and ``relation`` are what the two judgments answer for the message typed mid-run."""

    def setUp(self):
        super().setUp()
        self.asked = []
        self.answering()

    def answering(self, *goals, steer='steer', relation=FOLLOWUP_CANCEL, about=TASK, before=None):
        engine = self.judged(*(goals or (False, True)))

        def choose(context, candidates, question):
            if context.purpose not in ('running-work-steer', 'conversation-followup'):
                return None
            kind, said = context.purpose, context.facts['owner_message']
            if said in (TASK, OTHER):
                return None
            self.asked.append((kind, said))
            if before:
                before(kind)
            if said == ADDITION:
                kind, answer = 'running-work-steer', 'steer' if kind == 'running-work-steer' else 'none-of-these'
                return SelectionDecision(OUTCOME_DECIDED, 'steer:' + self.job(TASK)['id'] if answer == 'steer' else answer,
                                         candidates, fixture_confidence())
            answer = steer if kind == 'running-work-steer' else relation
            if answer == FAILS:
                raise RuntimeError('judgment failed')
            if answer is None:
                return None
            if kind == 'conversation-followup':
                work = next((n for n in range(1, 9) if context.facts.get(f'w{n}_owner_message') == about), None)
                answer = f'{answer} w{work}' if work else 'none-of-these'
            elif answer == 'steer':
                answer = 'steer:' + self.job(TASK)['id']
            elif isinstance(answer, Named):
                answer = 'steer:' + answer
            elif answer == 'other':
                answer = 'steer:' + self.job(OTHER)['id']
            return SelectionDecision(OUTCOME_DECIDED, answer, candidates, fixture_confidence())
        engine._choose = choose
        self.engine.answers = ['I stopped looking for the route.', 'Here is the whole route.']

    def typed(self, text=STOP, slack=False):
        """Typed mid-run on the poll thread; returns once it was judged."""
        def ingest():
            if not slack:
                return self.in_telegram(text, run=False)
            ts = self.slack.tick()
            stop_2214.FakeSocket.made[-1].deliver('events_api', {
                'team_id': 'T0TEAM01', 'api_app_id': 'A0001', 'type': 'event_callback', 'event_id': f'Ev{ts}',
                'event': {'type': 'message', 'channel': stop_2214.DM, 'channel_type': 'im', 'user': stop_2214.OWNER, 'text': text, 'ts': ts}})
        thread = threading.Thread(target=ingest)
        thread.start()
        thread.join(30)

    def deliver(self):
        """As the live loop does: until nothing is left to send."""
        sent = None
        while sent != (sent := (len(self.telegram), len(self.slack.posted()))):
            super().deliver()

    def finish(self):
        self.deliver()
        while self.service.run_one():
            self.deliver()

    def count(self, purpose):
        return [kind for kind, _said in self.asked].count(purpose)

    def steers(self, message):
        with self.store.db() as db:
            return [row['job_id'] for row in db.execute('SELECT job_id FROM work_steers WHERE source_job_id=?', (self.job(message)['id'],))]

    def owner_rows(self, message):
        with self.store.db() as db:
            return db.execute("SELECT count(*) FROM messages WHERE role='user' AND job_id=?", (self.job(message)['id'],)).fetchone()[0]

    def in_slack_unclaimed(self, text):
        """The owner's latest Work, running in the other messenger."""
        self.typed(text, slack=True)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE message=?", (text,))
        work = self.job(text)
        self.service.conversation_focus.record(
            type('Seen', (), {'intent': 'conversation', 'authority': 'owner', 'argument': None})(), work['id'])
        return work

    def slow(self, kind):
        """``kind`` answers only once ``late`` is set (or the test is long over)."""
        self.late = threading.Event()
        self.addCleanup(self.late.set)
        return lambda asked: self.late.wait(25) if asked == kind else None

    @staticmethod
    def waits(seconds):
        stack = contextlib.ExitStack()
        for module in ('steer_service', 'work_executor'):
            stack.enter_context(mock.patch(f'personal_agent.{module}.STEER_JUDGMENT_WAIT_SECONDS', seconds, create=True))
        return stack

    def second_running(self):
        """Another Work of this chat, running in its own lane."""
        self.in_telegram(OTHER, run=False)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE message=?", (OTHER,))


class AStopInItsOwnChat(SameChat):
    def test_a_read_only_task_ends_with_one_turn_and_one_line(self):
        for slack in (False, True):
            with self.subTest(slack=slack):
                self.setUp()
                kept = self.reservation()
                self.during(lambda tools: self.typed(slack=slack))
                task = self.in_slack(TASK) if slack else self.in_telegram(TASK)
                self.finish()
                self.assertEqual((len(self.engine.turns), task['status']), (1, 'cancelled'))
                self.assertEqual(self.slack.posted() if slack else self.told(), [STOPPING])
                stop = self.job(STOP)
                self.assertEqual((stop['status'], stop['relation_kind'], stop['related_job_id']), ('succeeded', 'cancel', task['id']))
                self.assertEqual((self.steers(STOP), self.owner_rows(STOP)), ([], 1))
                self.assertEqual(self.service.preparations.get(kept)['state'], prep.STATE_SCHEDULED)
                self.assertEqual(self.stop_turns, 0)
                self.assertNotIn(task['id'], self.service.presence, 'nothing is left waiting on the first message')

    def test_a_stop_before_an_approval_request_leaves_none(self):
        codes = []
        self.during(lambda tools: (self.typed(), codes.append(change(tools))))
        task = self.in_telegram(TASK)
        self.finish()
        self.assertEqual(codes, ['stopped'])
        self.assertIsNone(self.service._browser_request(task['id']))
        self.assertEqual(self.told(), [STOPPING])

    def test_a_change_made_before_the_stop_is_told_when_the_work_ends(self):
        def step(tools):
            self.typed()
            self.deliver()      # the live loop answers the stop while the Work is still ending
            self.record(tools, 'succeeded', '{"host_action":"api_request","declared_effect":"mutate","evidence":{"status":200}}')
        self.during(step)
        self.in_telegram(TASK)
        self.finish()
        self.assertEqual(self.told(), [STOPPING, msg('continuity.stopped_here') + ' ' + msg('continuity.stopped_changes_stay')])

    def test_a_change_already_made_is_told_once_with_the_answer(self):
        made = '{"host_action":"api_request","declared_effect":"mutate","evidence":{"status":200}}'
        for before in (True, False):        # before the stop, or while its answer is still unsent
            with self.subTest(before=before):
                self.setUp()

                def step(tools):
                    if before:
                        self.record(tools, 'succeeded', made)
                    self.typed()
                    if not before:
                        self.record(tools, 'succeeded', made)
                self.during(step)
                self.in_telegram(TASK)
                self.finish()
                self.assertEqual(self.told(), [STOPPING + ' ' + msg('continuity.stopped_changes_stay')])

    def test_a_restart_after_the_stop_answers_once(self):
        def killed(tools):
            self.typed()
            raise KeyboardInterrupt
        self.during(killed)
        with self.assertRaises(KeyboardInterrupt):
            self.in_telegram(TASK)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE message=? AND status!='cancelled'", (TASK,))
        self.service.recover_interrupted_work()
        self.finish()
        self.assertEqual((self.job(TASK)['status'], self.told(), len(self.asked)), ('cancelled', [STOPPING], 2))


class WhenTheJudgmentsDisagreeOrFail(SameChat):
    def outcome(self, second=False, **answers):
        self.setUp()
        self.answering(**answers)
        self.during(lambda tools: ((self.second_running() if second else None), self.typed()))
        return self.in_telegram(TASK)

    def test_a_cancel_wins_over_any_answer_that_names_no_other_work(self):
        for steer in ('steer', 'wait', 'beside', None):
            with self.subTest(steer=steer):
                self.assertEqual(self.outcome(steer=steer)['status'], 'cancelled')
                self.finish()
                self.assertEqual((self.steers(STOP), self.told()), ([], [STOPPING]))

    def test_an_addition_taken_back_reaches_the_worker_and_the_work_goes_on(self):
        back = 'never mind the address'
        self.answering(about=ADDITION)
        self.during(lambda tools: (self.typed(ADDITION), self.typed(back)))
        task = self.in_telegram(TASK)
        self.assertEqual((task['status'], self.steers(back)), ('succeeded', [task['id']]))
        self.assertIn(back, str(self.engine.turns), 'the worker gets the words')
        self.assertFalse(self.store.config(stop_2214.WORK_STOP_KEY, []))

    def test_without_a_cancel_the_message_is_a_steer_as_before(self):
        for relation in (FOLLOWUP_CORRECTION, FOLLOWUP_REFERENCE, 'none-of-these', None, FAILS):
            with self.subTest(relation=relation):
                task = self.outcome(relation=relation)
                self.assertEqual((task['status'], self.steers(STOP)), ('succeeded', [task['id']]))

    def test_a_cancel_of_a_work_that_is_not_running_here_stops_nothing(self):
        self.setUp()
        self.answering(True, about='an earlier request')
        self.in_telegram('an earlier request')
        self.answering(about='an earlier request')
        self.during(lambda tools: self.typed())
        task = self.in_telegram(TASK)
        self.assertEqual((task['status'], self.steers(STOP)), ('succeeded', [task['id']]))

    def test_a_cancel_of_a_work_running_in_another_chat_is_left_to_the_messages_own_turn(self):
        def step(tools):
            self.in_slack_unclaimed(OTHER)
            self.typed()
        self.answering(True, steer='wait', about=OTHER)
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual((self.job(OTHER)['status'], self.job(STOP)['status']), ('running', 'queued'))
        self.assertFalse(self.store.config(stop_2214.WORK_STOP_KEY, []))
        self.assertEqual(self.count('conversation-followup'), 1)

    def test_a_failed_steer_judgment_leaves_the_message_its_own_turn(self):
        task = self.outcome(steer=FAILS)
        self.assertEqual((task['status'], self.job(STOP)['status']), ('succeeded', 'queued'))
        self.finish()
        self.assertEqual(self.owner_rows(STOP), 1)


class SeveralRunning(SameChat):
    """Two of the owner's Works run in the chat: which one is meant would be a guess, so nothing changes."""

    def test_a_stop_goes_the_way_it_went(self):
        """Passes on main too: what each steer answer led to there, and still does."""
        for steer in ('steer', 'other', 'wait', 'beside'):
            with self.subTest(steer=steer):
                self.setUp()
                self.answering(steer=steer)
                seen = {}

                def step(tools):
                    self.second_running()
                    self.typed()
                    seen.update(asked=self.count('conversation-followup'), stopped=self.store.config(stop_2214.WORK_STOP_KEY, []))
                    if steer == 'beside':       # its own lane, beside the two
                        thread = threading.Thread(target=self.service.run_one)
                        thread.start()
                        thread.join(30)
                self.during(step)
                task = self.in_telegram(TASK)
                self.assertEqual(seen, {'asked': 0, 'stopped': []})
                self.assertEqual(self.steers(STOP), {'steer': [task['id']], 'other': [self.job(OTHER)['id']]}.get(steer, []))
                # Beside them its own turn stops the one the follow-up judgment names; otherwise both run on.
                self.assertEqual(task['status'], 'cancelled' if steer == 'beside' else 'succeeded')
                self.assertEqual(self.job(OTHER)['status'], 'running')
                if steer == 'beside':
                    self.deliver()
                    self.assertEqual(sorted(self.told()), sorted([STOPPING, msg('continuity.stopped_here')]),
                                     'the stopped one still says so itself')

    def test_a_second_work_that_starts_during_either_judgment_is_seen(self):
        for last in ('running-work-steer', 'conversation-followup'):
            with self.subTest(last=last):
                self.setUp()
                first = threading.Event()

                def before(kind):
                    if kind != last:
                        first.set()
                    elif first.wait(20) and not self.job(OTHER):
                        self.second_running()
                self.answering(before=before)
                self.during(lambda tools: self.typed())
                task = self.in_telegram(TASK)
                self.assertFalse(self.store.config(stop_2214.WORK_STOP_KEY, []))
                self.assertEqual((task['status'], self.job(OTHER)['status'], self.steers(STOP)), ('succeeded', 'running', [task['id']]))

    def test_a_work_the_owner_did_not_type_counts_too(self):
        """A scheduled run, or a Work the Retry button started."""
        for scheduled in (True, False):
            with self.subTest(scheduled=scheduled):
                self.setUp()
                key = f"{prep.REQUEST_KEY_PREFIX}{self.reservation()}:1" if scheduled else 'retried'
                run = self.store.enqueue('check the weather', key, f'telegram:{GENERATION}', CHAT)

                def step(tools):
                    with self.store.db() as db:
                        db.execute("UPDATE jobs SET status='running' WHERE id=?", (run,))
                    self.typed()
                self.during(step)
                task = self.in_telegram(TASK)
                self.assertEqual((task['status'], self.store.job(run)['status'], self.steers(STOP)), ('succeeded', 'running', [task['id']]))
                self.assertEqual(self.count('conversation-followup'), 0)
                stop = self.in_telegram('stop now', run=False)
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='running' WHERE id=?", (task['id'],))
                self.assertIsNone(self.service.continuity._stop_owner_work(task['id'], message=stop), 'counted in the transaction too')

    def test_a_message_steered_to_a_scheduled_run_stops_nothing(self):
        run = self.store.enqueue('check the weather', f"{prep.REQUEST_KEY_PREFIX}{self.reservation()}:1", f'telegram:{GENERATION}', CHAT)
        self.answering(steer=Named(run))

        def step(tools):
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (run,))
            self.typed()
        self.during(step)
        self.assertEqual((self.in_telegram(TASK)['status'], self.steers(STOP)), ('succeeded', [run]))


class Races(SameChat):
    def test_either_judgment_may_answer_first(self):
        for last in ('running-work-steer', 'conversation-followup'):
            with self.subTest(last=last):
                self.setUp()
                other = threading.Event()

                def before(kind):
                    if kind == last:
                        self.assertTrue(other.wait(20), 'the two are asked side by side')
                    else:
                        other.set()
                self.answering(before=before)
                self.during(lambda tools: self.typed())
                self.assertEqual(self.in_telegram(TASK)['status'], 'cancelled')
                self.finish()
                self.assertEqual(self.told(), [STOPPING])

    def test_a_slow_follow_up_answer_does_not_make_a_correction_miss_its_work(self):
        for steer in ('steer', 'beside'):
            with self.subTest(steer=steer):
                self.setUp()
                self.answering(steer=steer, before=self.slow('conversation-followup'))
                self.during(lambda tools: self.typed())
                with self.waits(2):
                    started = time.monotonic()
                    task = self.in_telegram(TASK)
                self.assertLess(time.monotonic() - started, 15)
                self.assertEqual(task['status'], 'succeeded', 'a late cancel is ignored')
                self.assertEqual(self.steers(STOP), [task['id']] if steer == 'steer' else [])
                self.assertEqual('beside' in self.service._steer_events(self.job(STOP)['id']), steer == 'beside')

    def test_a_stop_in_the_second_attempt_has_its_own_wait(self):
        def before(kind):
            if kind == 'conversation-followup':
                time.sleep(.5)      # a little after the steer judgment
        self.answering(False, True, before=before)
        self.during(lambda tools: None, lambda tools: (time.sleep(3.5), self.typed()))      # the first attempt's wait is over
        with self.waits(4):
            task = self.in_telegram(TASK)
        self.assertEqual((len(self.engine.turns), task['status'], self.steers(STOP)), (2, 'cancelled', []))
        self.assertEqual(self.service.steer_waits, {})

    def test_a_finish_guard_already_waiting_shortens_the_wait(self):
        self.answering(before=self.slow('conversation-followup'))

        def step(tools):
            self.service.steer_waits[tools.capabilities.job_id] = time.monotonic() + 1.5
            started = time.monotonic()
            self.typed()
            took.append(time.monotonic() - started)
        took = []
        self.during(step)
        task = self.in_telegram(TASK)
        self.assertLess(took[0], 1.5)
        self.assertEqual(self.steers(STOP), [task['id']])

    def test_a_work_that_ended_meanwhile_is_left_and_the_message_is_answered_once(self):
        read = self.service.owner_acts.read

        def ends(job, *args, **kwargs):
            if job['id'] == (self.job(STOP) or {}).get('id') and self.job(TASK)['status'] == 'running':
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='succeeded',response='Here it is.',delivery='none' WHERE message=?", (TASK,))
                ended.append(self.service.owner_acts.read)
            return read(job, *args, **kwargs)
        ended = []
        self.service.owner_acts.read = ends
        self.during(lambda tools: self.typed())
        self.in_telegram(TASK)
        self.assertTrue(ended)
        self.assertFalse(self.service.store.config(stop_2214.WORK_STOP_KEY, []))
        self.assertEqual(self.job(STOP)['status'], 'queued')
        self.finish()
        self.assertEqual((self.owner_rows(STOP), len([t for t in self.told() if t == STOPPING])), (1, 0))

    def test_a_work_that_ended_waiting_for_an_approval_is_stopped_by_the_messages_own_turn(self):
        self.answering(False)
        self.during(change)
        task = self.in_telegram(TASK)
        self.deliver()
        before = self.told()
        stop = self.in_telegram(STOP, run=False)
        self.assertIsNone(self.service.continuity._stop_owner_work(task['id'], message=stop))
        self.assertEqual((self.job(STOP)['status'], self.service._browser_request(task['id'])['state']), ('queued', 'requested'))
        self.finish()
        self.assertEqual(self.told()[len(before):], [msg('continuity.stopped_waiting_work')])

    def test_a_work_waiting_for_an_approval_is_not_stopped_here_while_another_one_runs(self):
        self.answering(False)
        self.during(change)
        task = self.in_telegram(TASK)
        self.second_running()
        stop = self.in_telegram(STOP, run=False)
        self.assertIsNone(self.service.continuity._stop_owner_work(task['id'], message=stop))
        self.assertEqual((self.job(STOP)['status'], self.service._browser_request(task['id'])['state']), ('queued', 'requested'))

    def test_a_message_withdrawn_meanwhile_stops_nothing(self):
        def step(tools):
            stop = self.in_telegram(STOP, run=False)
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='cancelled' WHERE id=?", (stop['id'],))
            stopped.append(self.service.continuity._stop_owner_work(self.job(TASK)['id'], message=stop))
        stopped = []
        self.service.consider_steer = lambda *args: False
        self.answering(True)
        self.during(step)
        self.assertEqual((self.in_telegram(TASK)['status'], self.job(STOP)['status'], stopped), ('succeeded', 'cancelled', [None]))

    def test_a_message_that_already_started_is_not_answered_here_too(self):
        def step(tools):
            stop = self.in_telegram(STOP, run=False)
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (stop['id'],))
            stopped.append(self.service.continuity._stop_owner_work(self.job(TASK)['id'], message=stop))
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (stop['id'],))
        stopped = []
        self.service.consider_steer = lambda *args: False
        self.answering(True)
        self.during(step)
        self.assertEqual((self.in_telegram(TASK)['status'], self.owner_rows(STOP), stopped), ('succeeded', 0, [None]))

    def test_a_reply_already_decided_but_not_committed_gives_way_to_the_stop(self):
        guard = self.service._continue_for_steers

        def closed(run):
            again = guard(run)
            if run.job['message'] == TASK and not self.job(STOP):
                self.assertIn(run.job['id'], self.service.steer_closed)
                self.typed()
            return again
        self.service._continue_for_steers = closed
        self.answering(True)
        self.assertEqual(self.in_telegram(TASK)['status'], 'cancelled')
        self.finish()
        self.assertEqual(self.told(), [STOPPING])


class TheMessagesOwnTurn(SameChat):
    NEW = 'what is the capital of Peru'

    def test_the_answer_is_kept_while_what_it_read_is_the_same(self):
        self.answering(True, True, True, steer='beside', relation='none-of-these')
        self.engine.answers = ['done', 'done', 'done']

        def step(tools):
            self.typed(self.NEW)
            with self.store.db() as db:
                db.execute('UPDATE jobs SET created=created-60 WHERE message=?', (TASK,))
            thread = threading.Thread(target=self.service.run_one)     # its own lane, beside the running Work
            thread.start()
            thread.join(30)
            self.assertEqual(self.job(self.NEW)['status'], 'succeeded')
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(self.count('conversation-followup'), 1)

    def test_it_is_asked_again_once_the_earlier_work_has_answered(self):
        self.answering(True, True, True, steer='wait', relation='none-of-these')
        self.engine.answers = ['done', 'done', 'done']
        self.during(lambda tools: self.typed(self.NEW))
        self.in_telegram(TASK)
        self.finish()
        self.assertEqual(self.count('conversation-followup'), 2)


class WhatDoesNotChange(SameChat):
    def test_a_no_to_an_open_approval_answers_that_and_stops_nothing(self):
        self.answering(False)
        self.engine.answers = ['I asked for your approval.']
        self.during(change)
        asking = self.in_telegram(OTHER)
        self.deliver()
        self.assertEqual(self.service._browser_request(asking['id'])['state'], 'requested')
        for said, status in (('cancel', 'succeeded'), (STOP, 'cancelled')):
            with self.subTest(said=said):
                self.answering(True, True, steer='wait')
                self.during(lambda tools: self.typed(said))
                self.assertEqual(self.in_telegram(TASK)['status'], status)
                if said == 'cancel':
                    self.finish()
                    self.assertNotEqual((self.service._browser_request(asking['id']) or {}).get('state'), 'requested')

    def test_a_scheduled_run_is_not_stopped(self):
        run = self.store.enqueue('check the weather', f"{prep.REQUEST_KEY_PREFIX}{self.reservation()}:1", f'telegram:{GENERATION}', CHAT)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (run,))
        self.answering(steer=None, about='check the weather')
        self.typed()
        self.assertEqual(self.count('conversation-followup'), 0, 'no Work of the owner runs here')
        self.assertEqual((self.store.job(run)['status'], self.job(STOP)['status']), ('running', 'queued'))
        self.assertFalse(self.store.config(stop_2214.WORK_STOP_KEY, []))

    def test_the_single_lane_path_asks_one_judgment(self):
        self.service.work_lanes = 1
        self.during(lambda tools: self.typed())
        self.in_telegram(TASK)
        self.assertEqual(self.count('conversation-followup'), 0)

    def test_a_message_with_nothing_running_asks_as_before(self):
        self.answering(True, True)
        self.engine.answers = ['done', 'done']
        self.in_telegram(TASK)
        self.in_telegram('thanks')
        self.assertEqual((self.count('conversation-followup'), self.count('running-work-steer')), (1, 0))

