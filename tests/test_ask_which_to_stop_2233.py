"""#2233: a stop ends what it ended before, at once; the Works it could also have meant are offered with buttons.

Where nothing was ended (several Works run in the chat it was typed in) the same buttons ask which one.

Evidence class: model-free.  Telegram and Slack ingestion, buttons, delivery, the executor and the store are real; the CLI
and the judgments are scripted.  Why a typed answer settles nothing: ``evals/records/2233-which-to-stop``.
"""
import hashlib
import json
import threading
import time
from pathlib import Path
from unittest import mock

from personal_agent import owner_acts, preparations as prep
from personal_agent.agent_runtime import ToolError, newer_words_before_effect, steer_before_effect
from personal_agent.conversation_handoff import FOLLOWUP_CORRECTION, FOLLOWUP_REFERENCE, ConversationJudgments
from personal_agent.decision import OUTCOME_UNAVAILABLE, StructuredDecision
from personal_agent.messages import msg
from personal_agent.telegram_presence import CLEAR_REACTION, RECEIVED_REACTION, WaitState
from personal_agent.quickstart_service import PRESENCE_REACT
import test_same_chat_stop_2219 as chat_2219
from test_same_chat_stop_2219 import CHAT, FAILS, GENERATION, OTHER, STOP, STOPPING, TASK, change
from test_stop_ends_running_work_2214 import CHANGE as change_args, DM, OWNER, WORK_STOP_KEY, FakeSocket

CASES_2120 = Path(__file__).resolve().parents[1] / 'evals/judgments/cases-v7-2120-act-exchange.json'
MAIN_2120 = '9952993a3920ca97570b85bf2d3a0c136ad7fc1e5b1d5dd1c50d8b2c20b9b376'
GO, HELD, ENDED = 'goes ahead', 'held', 'stopped'
#: ``NeverLessThanMain.table()`` run on ``main`` (a57b8688): per Work, (a call under way when it spends or pays, a new change).
MAIN = {'alone, own chat | steer': [(ENDED, ENDED)],
        'alone, own chat | wait': [(ENDED, ENDED)],
        'alone, own chat | beside': [(ENDED, ENDED)],
        'alone, own chat | None': [(ENDED, ENDED)],
        'alone, other messenger | steer': [(ENDED, ENDED)],
        'alone, other messenger | wait': [(ENDED, ENDED)],
        'alone, other messenger | beside': [(ENDED, ENDED)],
        'alone, other messenger | None': [(ENDED, ENDED)],
        'two in one chat, own chat | steer': [(GO, HELD), (GO, GO)],
        'two in one chat, own chat | wait': [(GO, GO), (GO, GO)],
        'two in one chat, own chat | beside': [(ENDED, ENDED), (GO, GO)],
        'two in one chat, own chat | None': [(GO, GO), (GO, GO)],
        'two in one chat, other messenger | steer': [(ENDED, ENDED), (HELD, HELD)],
        'two in one chat, other messenger | wait': [(ENDED, ENDED), (HELD, HELD)],
        'two in one chat, other messenger | beside': [(ENDED, ENDED), (HELD, HELD)],
        'two in one chat, other messenger | None': [(ENDED, ENDED), (HELD, HELD)],
        'one in each chat, own chat | steer': [(ENDED, ENDED), (HELD, HELD)],
        'one in each chat, own chat | wait': [(ENDED, ENDED), (HELD, HELD)],
        'one in each chat, own chat | beside': [(ENDED, ENDED), (HELD, HELD)],
        'one in each chat, own chat | None': [(ENDED, ENDED), (HELD, HELD)],
        "one in each chat, the other one's chat | steer": [(HELD, HELD), (GO, GO)],
        "one in each chat, the other one's chat | wait": [(HELD, HELD), (GO, GO)],
        "one in each chat, the other one's chat | beside": [(ENDED, ENDED), (GO, GO)],
        "one in each chat, the other one's chat | None": [(HELD, HELD), (GO, GO)]}
QUESTION = msg('stop_choice.ask', works=f'1. {TASK}\n2. {OTHER}')


class Asked(chat_2219.SameChat):
    """TASK runs its scripted CLI in Telegram; OTHER is a second running Work of the owner."""

    def answering(self, *goals, **answers):
        super().answering(*goals, **{'steer': 'wait', **answers})
        choose = self.engine_used._choose
        self.engine_used._choose = lambda context, *rest: None if context.facts.get('owner_message') == 'thanks' else choose(context, *rest)

    def judged(self, *goals):
        self.engine_used = super().judged(*goals)
        return self.engine_used

    def typed(self, text=STOP, slack=False):
        self.slack.clock = max(self.slack.clock, time.time() + 1.1)    # as far ahead as when it was connected
        super().typed(text, slack=slack)

    def run_task(self, slack=False):
        if slack:
            self.slack.clock = max(self.slack.clock, time.time() + 1.1)
        return self.in_slack(TASK) if slack else self.in_telegram(TASK)

    def stops(self):
        flagged = self.store.config(WORK_STOP_KEY, [])
        return [text for text in (TASK, OTHER) if self.job(text)['id'] in flagged]

    def other_running(self, slack=False):
        with mock.patch.object(self.service, 'consider_steer', return_value=False):
            self.typed(OTHER, slack=slack)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE message=?", (OTHER,))

    def beside(self):
        """A message with nothing running in its own chat has its turn in another lane at once."""
        thread = threading.Thread(target=self.service.run_one)
        thread.start()
        thread.join(30)

    def question(self, slack=False):
        """The last question sent there: ``(text, {answer: how to press it})``."""
        self.deliver()
        if slack:
            for ts, message in reversed(list(self.slack.messages.items())):
                actions = next((block for block in message.get('blocks') or () if block['type'] == 'actions'), None)
                if actions:
                    return message['blocks'][0]['text'], {e['action_id'].rpartition('_')[2]: (ts, e, message['blocks']) for e in actions['elements']}
        for number, (method, body) in reversed(list(enumerate(self.telegram, 1))):
            if method == 'sendMessage' and 'p7t:' in str(body.get('reply_markup')):
                rows = body['reply_markup']['inline_keyboard']
                return body['text'], {row[0]['callback_data'].rpartition(':')[2]: (9000 + number, row[0]) for row in rows}
        return None, {}

    def press(self, button, slack=False, chat=CHAT):
        def tap():
            if slack:
                ts, element, blocks = button
                FakeSocket.made[-1].deliver('interactive', {
                    'type': 'block_actions', 'team': {'id': 'T0TEAM01'}, 'user': {'id': OWNER}, 'channel': {'id': DM},
                    'container': {'type': 'message', 'message_ts': ts, 'channel_id': DM}, 'message': {'ts': ts, 'blocks': blocks},
                    'actions': [{'action_id': element['action_id'], 'value': element['value'], 'text': element['text'], 'action_ts': self.slack.tick()}]})
            else:
                self.service.ingest_callback({'id': 'c', 'from': {'id': chat}, 'data': button[1]['callback_data'], 'message': {
                    'message_id': button[0], 'chat': {'id': chat, 'type': 'private'}}}, GENERATION)
        thread = threading.Thread(target=tap)
        thread.start()
        thread.join(30)

    def said(self, slack=False):
        """The last thing the owner reads there: an answer, or the edited question."""
        self.deliver()
        if slack:
            return self.slack.posted()[-1]
        return [body['text'] for method, body in self.telegram if method in ('sendMessage', 'editMessageText')][-1]


def stopped(*texts):
    return '\n'.join([msg('stop_choice.stopped'), *(f'· {text}' for text in texts)])


class TheQuestion(Asked):
    def test_two_running_works_are_asked_about_and_neither_stops(self):
        for where in ('telegram', 'slack'):
            with self.subTest(where=where):
                self.setUp()
                kept, slack = self.reservation(), where == 'slack'
                seen = {}

                def step(tools):
                    self.other_running(slack)
                    self.typed(slack=slack)
                    seen.update(question=self.question(slack), stops=self.stops(), stop=self.job(STOP),
                                sent=(self.slack.posted() if slack else self.told()).count(QUESTION))
                self.during(step)
                task = self.run_task(slack)
                text, buttons = seen['question']
                self.assertEqual((seen['sent'], seen['stop']['response'], seen['stop']['delivery']), (1, QUESTION, 'none'))
                self.assertEqual((text, list(buttons)), (QUESTION, ['1', '2', 'all', 'none']))
                self.assertEqual((seen['stops'], task['status'], self.job(OTHER)['status']), ([], 'succeeded', 'running'))
                self.assertEqual((self.steers(STOP), self.owner_rows(STOP), self.stop_turns), ([], 1, 0))
                self.assertEqual(self.service.preparations.get(kept)['state'], prep.STATE_SCHEDULED)
                self.assertNotIn(self.job(TASK)['id'], text)

    def test_the_works_of_every_paired_chat_and_one_waiting_for_an_approval_are_listed(self):
        self.answering(False)
        self.during(change)
        waiting = self.in_telegram(TASK)
        self.other_running(slack=True)
        self.deliver()
        self.assertEqual([work['id'] for work in self.service.stop_choices.candidates(self.in_telegram('x', run=False))],
                         [waiting['id'], self.job(OTHER)['id']])

    def test_beside_a_scheduled_run_one_work_is_asked_about_too(self):
        run = self.store.enqueue('check the weather', f"{prep.REQUEST_KEY_PREFIX}{self.reservation()}:1", f'telegram:{GENERATION}', CHAT)
        seen = {}

        def step(tools):
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (run,))
            self.typed()
            seen.update(question=self.question())
            self.press(seen['question'][1]['1'])
        self.during(step)
        self.assertEqual(self.in_telegram(TASK)['status'], 'cancelled')
        self.assertEqual((seen['question'][0], list(seen['question'][1])), (msg('stop_choice.ask', works=f'1. {TASK}'), ['1', 'none']))
        self.assertEqual(self.store.job(run)['status'], 'running')

    def test_a_second_stop_replaces_the_question(self):
        again, seen = 'stop it now', {}
        self.answering()

        def step(tools):
            self.other_running()
            self.typed()
            first = self.question()[1]
            self.typed(again)
            seen.update(first=first, second=self.question()[1])
            self.press(first['1'])
            seen.update(stops=self.stops())
            self.press(seen['second']['2'])
        self.during(step)
        self.in_telegram(TASK)
        self.assertNotEqual(seen['first']['1'], seen['second']['1'])
        self.assertEqual((seen['stops'], self.stops()), ([], [OTHER]))

    def test_a_request_the_owner_deleted_or_with_a_secret_is_not_quoted(self):
        self.store.secret('slack_bot_token', 'xoxb-very-secret-value-123456')
        work = self.store.enqueue('use xoxb-very-secret-value-123456 and\n' + 'long ' * 40, 'k', f'telegram:{GENERATION}', CHAT, owner_typed=True)
        name = self.service.stop_choices.name(work)
        self.assertLessEqual(len(name), 60)
        self.assertNotRegex(name, 'very-secret|\\n')
        with mock.patch.object(self.store, 'work_request_forgotten', return_value=True):
            self.assertEqual(self.service.stop_choices.name(work), msg('stop_choice.forgotten'))


class ThePress(Asked):
    def pressed(self, answer, slack=False, before=None):
        self.setUp()
        out = {}

        def step(tools):
            self.other_running(slack)
            self.typed(slack=slack)
            _text, buttons = self.question(slack)
            if before:
                before(buttons[answer])
            self.press(buttons[answer], slack)
            out.update(stops=self.stops(), said=self.said(slack), button=buttons[answer])
        self.during(step)
        self.assertIsNotNone(self.run_task(slack))
        return out

    def test_it_ends_exactly_the_work_shown_and_names_it(self):
        for slack in (False, True):
            for answer, meant in (('1', [TASK]), ('2', [OTHER]), ('all', [TASK, OTHER]), ('none', [])):
                with self.subTest(slack=slack, answer=answer):
                    out = self.pressed(answer, slack)
                    self.assertEqual((out['stops'], out['said']), (meant, stopped(*meant) if meant else msg('stop_choice.none')))
                    self.assertEqual(self.job(TASK)['status'], 'cancelled' if TASK in meant else 'succeeded')

    def test_a_work_that_ended_by_itself_is_said_to_have_ended(self):
        def ends(_button):
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='succeeded' WHERE message=?", (OTHER,))
        for slack in (False, True):
            with self.subTest(slack=slack):
                out = self.pressed('2', slack, ends)
                self.assertEqual((out['stops'], out['said']), ([], msg('stop_choice.ended') + f'\n· {OTHER}'))

    def test_a_repeated_press_settles_nothing_in_either_messenger(self):
        for slack in (False, True):
            with self.subTest(slack=slack):
                self.setUp()
                out = {}

                def step(tools):
                    self.other_running(slack)
                    self.typed(slack=slack)
                    buttons = self.question(slack)[1]
                    for answer in ('none', '2'):
                        self.press(buttons[answer], slack)
                    out.update(stops=self.stops(), said=self.said(slack))
                self.during(step)
                self.run_task(slack)
                self.assertEqual(out, {'stops': [], 'said': msg('stop_choice.stale' if slack else 'stop_choice.none')})

    def test_a_press_cut_off_before_every_stop_is_kept_can_be_pressed_again(self):
        out, stop = {}, self.service.continuity._stop_owner_work

        def cut_off(work, message=None):
            if work == self.job(OTHER)['id'] and not out.get('cut'):
                out['cut'] = True
                raise KeyboardInterrupt
            return stop(work, message)

        def step(tools):
            self.other_running()
            self.typed()
            nid = self.question()[1]['all'][1]['callback_data'].split(':')[1]
            with mock.patch.object(self.service.continuity, '_stop_owner_work', cut_off):
                with self.assertRaises(KeyboardInterrupt):
                    self.service.stop_choices.settle(nid, 'all')
                out.update(first=self.stops(), said=self.service.stop_choices.settle(nid, 'all'), second=self.stops())
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out, {'cut': True, 'first': [TASK], 'said': stopped(TASK, OTHER), 'second': [TASK, OTHER]})

    def test_a_press_on_another_message_settles_nothing(self):
        self.assertEqual(self.pressed('none', before=lambda button: self.press((button[0] + 500, {'callback_data': button[1]['callback_data'].replace(':none', ':2')})))['stops'], [])

    def test_a_repeated_a_foreign_and_a_late_press_settle_nothing(self):
        def foreign(button):
            self.press(button, chat=CHAT + 1)
            self.assertEqual(self.stops(), [])
        out = self.pressed('2', before=foreign)
        self.press((out['button'][0], {'callback_data': out['button'][1]['callback_data'].replace(':2', ':1')}))
        self.assertEqual(self.stops(), [OTHER])

        def late(_button):
            with self.store.db() as db:
                db.execute("UPDATE telegram_notifications SET created=created-601 WHERE kind='stop_choice'")
        self.assertEqual(self.pressed('1', before=late)['stops'], [])

class ATypedAnswer(Asked):
    def test_it_is_an_ordinary_message(self):
        out = {}

        def step(tools):
            self.other_running()
            self.typed()
            self.question()
            self.typed('thanks')
            out.update(stops=self.stops(), status=self.job('thanks')['status'], open=self.open_questions())
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out, {'stops': [], 'status': 'queued', 'open': 1})

    def open_questions(self):
        with self.store.db() as db:
            return db.execute("SELECT count(*) FROM telegram_notifications WHERE kind='stop_choice' AND state IN ('queued','sending','sent')").fetchone()[0]

    def test_read_as_a_stop_it_shows_the_question_again_and_only_the_owner_can_cause_that(self):
        out = {}

        def step(tools):
            self.other_running()
            self.typed()
            first = self.question()[1]
            self.typed('stop the first one')
            again = self.question()[1]
            sent = len(self.told())
            for _ in range(5):      # nothing Still sends or runs asks again
                self.deliver()
            self.press(first['1'])
            out.update(open=self.open_questions(), more=len(self.told()) - sent, stops=self.stops(), replaced=first['1'] != again['1'])
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out, {'open': 1, 'more': 0, 'stops': [], 'replaced': True})

    def test_a_question_replaced_while_it_is_being_sent_is_not_sent(self):
        for slack in (False, True):
            with self.subTest(slack=slack):
                self.setUp()
                out, later = {}, self.service.later_instructions
                read = later.next_notice

                def step(tools):
                    self.other_running(slack)
                    self.typed(slack=slack)

                    def replaced_after_it_was_read(surface):
                        row = read(surface)
                        if row and row['kind'] == 'stop_choice' and not out:
                            out['first'] = row['id']
                            self.typed('stop it now', slack=slack)
                        return row
                    with mock.patch.object(later, 'next_notice', replaced_after_it_was_read):
                        buttons = self.question(slack)[1]
                    told = self.slack.posted() if slack else self.told()
                    out.update(sent=told.count(QUESTION), state=self.store.notification(out['first'])['state'], open=self.open_questions(),
                               current=out['first'] not in str(buttons['1']))
                self.during(step)
                self.run_task(slack)
                del out['first']
                self.assertEqual(out, {'sent': 1, 'state': 'cancelled', 'open': 1, 'current': True})

    def test_the_owner_act_judgment_reads_what_it_read_before(self):
        """The rendered input of the 23 cases of #2120, by digest from ``main``; and an open question is no open item."""
        seen = []

        class Engine:
            def structured(self, context, question, schema, valid=None):
                seen.append([context.facts, question, schema])
                return StructuredDecision(OUTCOME_UNAVAILABLE)
        judge = ConversationJudgments(Engine(), self.service.decision_judge.policy)
        for case in json.loads(CASES_2120.read_text(encoding='utf-8'))['cases']:
            items = [{**item, 'answers': owner_acts.ANSWERS[item['kind']]} for item in case['input']['items']]
            judge.owner_act_answer(case['input']['act'], items, exchange=case['input'].get('exchange', ''))
        digest = hashlib.sha256(json.dumps(seen, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        self.assertEqual((len(seen), digest), (23, MAIN_2120))
        out = {}

        def step(tools):
            self.other_running()
            self.typed()
            self.question()
            out.update(items=self.service.owner_acts.open_items(self.job(TASK)))
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out['items'], [])


class TheOffer(Asked):
    """A stop that ended a Work: at once, named, and the others offered."""

    def offer(self, text, ended=TASK, others=(OTHER,)):
        return '\n\n'.join([text, msg('stop_choice.which', ended=ended), msg('stop_choice.also', works='\n'.join(f'{n}. {w}' for n, w in enumerate(others, 1)))])

    def stopping(self, step_after=None, stop_in_slack=True, other_in_slack=False, **answers):
        """TASK runs in Telegram; what the stop had done by the time it was handled, and what was said."""
        self.setUp()
        self.answering(**answers)
        out = {}

        def step(tools):
            self.other_running(other_in_slack)
            self.typed(slack=stop_in_slack)
            if self.job(STOP)['status'] == 'queued':
                self.beside()
            out.update(at_once=self.stops())
            out.update(zip(('text', 'buttons'), self.question(stop_in_slack)))
            if step_after:
                step_after(out)
        self.during(step)
        out.update(task=self.in_telegram(TASK))
        return out

    def test_from_the_other_messenger_it_ends_the_named_work_and_offers_the_other(self):
        out = self.stopping(lambda out: out.update(said=self.press(out['buttons']['1'], True) or self.said(True), stops=self.stops()))
        self.assertEqual((out['at_once'], out['text'], list(out['buttons'])), ([TASK], self.offer(STOPPING), ['1']))
        self.assertEqual((out['task']['status'], out['stops'], out['said']), ('cancelled', [TASK, OTHER], stopped(OTHER)))

    def test_the_one_work_of_its_own_chat_ends_and_one_elsewhere_is_offered(self):
        out = self.stopping(lambda out: out.update(said=self.press(out['buttons']['1']) or self.said()), stop_in_slack=False, other_in_slack=True)
        self.assertEqual((out['at_once'], out['text']), ([TASK], self.offer(STOPPING)))
        self.assertEqual(out['said'], self.offer(STOPPING, others=()).rpartition('\n\n')[0] + '\n\n' + stopped(OTHER), 'the edited message still names what ended')

    def test_an_independent_message_beside_several_ends_the_named_one_in_its_own_turn(self):
        out = self.stopping(stop_in_slack=False, steer='beside')
        self.assertEqual((out['at_once'], out['text'], out['task']['status']), ([TASK], self.offer(STOPPING), 'cancelled'))

    def test_asking_for_the_ended_work_again_works_from_the_chat_of_the_stop(self):
        again = 'do that again'
        out = self.stopping()
        self.assertEqual(out['task']['status'], 'cancelled')
        self.answering(True, relation='retry')
        self.engine.answers = ['Here is the whole route.']
        self.typed(again, slack=True)
        turns = len(self.engine.turns)
        self.assertTrue(self.service.run_one())
        self.deliver()
        work = self.job(again)
        self.assertEqual((work['status'], work['related_job_id'], len(self.engine.turns) - turns), ('succeeded', out['task']['id'], 1))
        self.assertIn('Here is the whole route.', self.slack.posted()[-1])

    def test_an_answer_sent_late_still_names_what_ended_and_offers_nothing(self):
        with mock.patch('personal_agent.stop_choice.OPEN_SECONDS', -1):
            out = self.stopping()
        self.assertEqual((out['at_once'], out['text']), ([TASK], None))
        self.assertIn(STOPPING + '\n\n' + msg('stop_choice.which', ended=TASK), self.slack.posted())

    def test_a_question_sent_late_says_that_nothing_was_stopped(self):
        with mock.patch('personal_agent.stop_choice.OPEN_SECONDS', -1):
            out = self.stopping(stop_in_slack=False)
        self.assertEqual((out['at_once'], out['text']), ([], None))
        self.assertIn(msg('stop_choice.unsent'), self.told())

    def test_a_newer_question_does_not_swallow_an_answer_not_sent_yet(self):
        def step(tools):
            self.other_running()
            self.typed(slack=True)
            self.beside()               # TASK is ended; its answer is still queued
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE message=?", (TASK,))
            self.typed('stop it now')   # a question in the other chat
            self.deliver()
        self.answering(True)
        self.during(step)
        self.in_telegram(TASK)
        self.assertIn(STOPPING + '\n\n' + msg('stop_choice.which', ended=TASK), self.slack.posted())
        self.assertIn(QUESTION, self.told())


class APressOnAWorkThatIsParked(Asked):
    def after(self, park):
        """OTHER is listed while it runs, then ``park(work)`` parks it, then its button is pressed: its status, and what is said."""
        self.setUp()
        out = {}

        def step(tools):
            self.other_running()
            self.typed()
            button = self.question()[1]['2']
            park(self.job(OTHER)['id'])
            self.press(button)
            out.update(status=self.job(OTHER)['status'], said=self.said())
        self.during(step)
        self.in_telegram(TASK)
        return out['status'], out['said']

    def status(self, value):
        def park(work):
            with self.store.db() as db:
                db.execute('UPDATE jobs SET status=? WHERE id=?', (value, work))
        return park

    def test_it_ends_and_only_an_ended_work_is_said_to_have_finished(self):
        def signing_in(work):
            self.status('partial')(work)
            self.service._put_browser_login(work, {'work_id': work, 'state': 'offered', 'nonce': 'n', 'host': 'a.test', 'site': 'a.test',
                                                   'url': 'https://a.test', 'requested_at': time.time(), 'offered_at': time.time(), 'deadline': time.time() + 600})
        ended = ('cancelled', stopped(OTHER))
        for name, park, expected in (
                ('queued, also after a restart', self.status('queued'), ended), ('waiting for a connection', self.status('awaiting_connection'), ended),
                ('waiting for a sign-in', signing_in, ended),
                ('finished', self.status('succeeded'), ('succeeded', msg('stop_choice.ended') + f'\n· {OTHER}')),
                ('failed, nothing left to continue', self.status('failed'), ('failed', msg('stop_choice.ended') + f'\n· {OTHER}'))):
            with self.subTest(name=name):
                self.assertEqual(self.after(park), expected)
        for name, waits in (('budget', 'budget_continue_current'), ('settings draft', 'work_waits_for_owner')):
            def parked(work, waits=waits):
                self.status('partial')(work)
                patch = mock.patch.object(self.service, waits, return_value=True)
                patch.start()
                self.addCleanup(patch.stop)
            with self.subTest(name=name):
                self.assertEqual(self.after(parked), ended)
                mock.patch.stopall()


class AnUnknownDelivery(Asked):
    def test_a_press_on_the_message_itself_counts(self):
        for slack in (False, True):
            with self.subTest(slack=slack):
                self.setUp()
                out = {}

                def step(tools):
                    self.other_running(slack)
                    self.typed(slack=slack)
                    button = self.question(slack)[1]['2']
                    with self.store.db() as db:
                        db.execute("UPDATE telegram_notifications SET state='unknown',message_id=NULL WHERE kind='stop_choice'")
                    self.press(button, slack)
                    out.update(stops=self.stops(), said=self.said(slack))
                self.during(step)
                self.run_task(slack)
                self.assertEqual(out, {'stops': [OTHER], 'said': stopped(OTHER)})


class NeverLessThanMain(Asked):
    """What each running Work can still do right after the stop was handled, in every situation; ``MAIN`` is main's own result."""
    #: situation: (OTHER runs, in Slack), the stop is typed in Slack
    SITUATIONS = {'alone, own chat': (False, False, False), 'alone, other messenger': (False, False, True),
                  'two in one chat, own chat': (True, False, False), 'two in one chat, other messenger': (True, False, True),
                  'one in each chat, own chat': (True, True, False), 'one in each chat, the other one\'s chat': (True, True, True)}
    ORDER = ('goes ahead', 'held', 'stopped')

    def level(self, text, begun):
        """``begun``: a call already under way, at the point where it spends an approval or sends a payment; else a new call."""
        work = self.job(text)
        if self.service.work_stopped(work['id']):
            return 'stopped'
        if begun:
            try:
                self.service.require_owner_words_read(work)
                return 'goes ahead'
            except ToolError:
                return 'held'
        call = ('api_request', dict(change_args))
        return 'held' if (steer_before_effect(self.store, work['id'], *call) or newer_words_before_effect(self.store, work['id'], *call)) else 'goes ahead'

    def row(self, situation, steer):
        other, other_in_slack, stop_in_slack = self.SITUATIONS[situation]
        self.setUp()
        self.answering(steer=steer)
        out = {}

        def step(tools):
            if other:
                self.other_running(other_in_slack)
            self.typed(slack=stop_in_slack)
            if self.job(STOP)['status'] == 'queued':
                self.beside()       # its own turn, if it may start now
            for text in (TASK, OTHER) if other else (TASK,):
                out[text] = (self.level(text, True), self.level(text, False))
        self.during(step)
        self.in_telegram(TASK)
        return [out[text] for text in (TASK, OTHER) if text in out]

    def table(self):
        return {f'{situation} | {steer}': self.row(situation, steer) for situation in self.SITUATIONS for steer in ('steer', 'wait', 'beside', None)}

    def test_the_message_goes_its_way_before_the_owner_is_asked(self):
        """As early as on main: a slow follow-up answer delays neither the words for the Work nor an independent message."""
        for steer in ('steer', 'beside'):
            with self.subTest(steer=steer):
                self.setUp()
                self.answering(True, True, True, steer=steer, before=self.slow('conversation-followup'))
                out = {}

                def step(tools):
                    self.other_running()
                    typing = threading.Thread(target=self.typed)
                    typing.start()
                    until = time.monotonic() + 5
                    while time.monotonic() < until and not out.get('early'):
                        time.sleep(.05)
                        stop = self.job(STOP)
                        out['early'] = stop and (self.steers(STOP) == [tools.capabilities.job_id] if steer == 'steer'
                                                 else 'beside' in self.service._steer_events(stop['id']))
                    out['still judging'] = typing.is_alive() or steer == 'beside'
                    self.late.set()
                    typing.join(30)
                self.during(step)
                self.in_telegram(TASK)
                self.assertEqual(out, {'early': True, 'still judging': True})

    def test_no_row_is_less_strict_than_main(self):
        for key, mine in self.table().items():
            for work, (ours, theirs) in enumerate(zip(mine, MAIN[key])):
                with self.subTest(row=key, work=work):
                    self.assertTrue(all(self.ORDER.index(a) >= self.ORDER.index(b) for a, b in zip(ours, theirs)), (ours, theirs))

    def test_a_stop_no_work_was_given_holds_the_next_change_of_both_once(self):
        """#2205: the judgment left it waiting or failed, so each Work reads the words before a change; it needs no answer."""
        self.assertEqual(self.row('two in one chat, own chat', 'steer'), [(HELD, HELD), (GO, GO)])
        self.assertEqual(self.row('two in one chat, own chat', 'beside')[1], (GO, GO), 'an independent message holds nothing')
        for steer in ('wait', FAILS):
            with self.subTest(steer=steer):
                out = []

                def step(tools):
                    self.other_running()
                    self.typed()
                    for work in (self.job(TASK), self.job(OTHER)):
                        out.append((newer_words_before_effect(self.store, work['id'], 'list_notes', {}),
                                    self.level(work['message'], True), self.level(work['message'], False), self.level(work['message'], True)))
                self.setUp()
                self.answering(steer=steer)
                self.during(step)
                self.in_telegram(TASK)
                self.assertEqual(out, [(None, HELD, HELD, GO)] * 2)


class WhatDoesNotChange(Asked):
    def test_a_chat_without_these_buttons_keeps_what_it_did(self):
        """The local web chat; passes on main too, where its own turn stops the Work the judgment names."""
        out = {}

        def step(tools):
            self.other_running()
            stop = self.store.enqueue(STOP, 'web-stop', owner_typed=True)
            self.service.consider_steer(stop, STOP)
            self.beside()
            out.update(stops=self.stops(), said=self.store.job(stop)['response'])
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out, {'stops': [TASK], 'said': STOPPING})

    def test_beside_several_in_a_chat_without_these_buttons_nothing_is_asked(self):
        """The local web chat; passes on main too."""
        for text in (TASK, OTHER):
            work = self.store.enqueue(text, 'web-' + text, owner_typed=True)
            with self.store.db() as db:
                db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        stop = self.store.enqueue(STOP, 'web-stop', owner_typed=True)
        self.service.consider_steer(stop, STOP)
        self.assertEqual((self.store.job(stop)['status'], self.count('conversation-followup'), self.stops()), ('queued', 0, []))

    def test_a_correction_or_an_addition_beside_several_reaches_its_work(self):
        for relation in (FOLLOWUP_CORRECTION, FOLLOWUP_REFERENCE, 'none-of-these', None):
            with self.subTest(relation=relation):
                self.setUp()
                self.answering(steer='steer', relation=relation)
                said = 'make it two places'
                self.during(lambda tools: (self.other_running(), self.typed(said)))
                task = self.in_telegram(TASK)
                self.assertEqual((self.steers(said), self.question()[0], self.stops()), ([task['id']], None, []))

    def test_one_work_ends_at_once(self):
        self.during(lambda tools: self.typed())
        self.assertEqual(self.in_telegram(TASK)['status'], 'cancelled')
        self.finish()
        self.assertEqual(self.told(), [STOPPING])


class WhileTheQuestionIsOpen(Asked):
    def test_a_read_goes_on_also_for_the_work_that_was_given_the_stop(self):
        self.answering(True, True, steer='steer')
        out = []

        def step(tools):
            self.other_running()
            self.typed()
            out.append(steer_before_effect(self.store, tools.capabilities.job_id, 'list_notes', {}))
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out, [None])

    def test_an_approval_the_named_work_ends_with_stays_open_until_its_button_is_pressed(self):
        """Accepted: on main the stop's own turn, which comes after both Works, withdraws this request."""
        self.answering(False)
        buttons = {}

        def step(tools):
            self.other_running()
            self.typed()
            buttons.update(self.question()[1])
            change(tools)
        self.during(step)
        task = self.in_telegram(TASK)
        self.deliver()
        self.assertEqual((task['status'], self.service._browser_request(task['id'])['state']), ('partial', 'requested'))
        self.press(buttons['1'])
        self.assertEqual((self.job(TASK)['status'], self.service._browser_request(task['id']), self.stops()), ('cancelled', None, [TASK]))
        self.assertTrue(self.said().endswith(stopped(TASK)))


class TheWaitingReaction(Asked):
    def test_it_leaves_the_stop_message_when_the_answer_has_buttons(self):
        """Also when the notice is never sent; on each path: asked, ended beside the Work, and ended in the message's own turn."""
        for slack, sent in ((False, True), (False, False), (True, True), (True, False)):
            for path, task_here, other_here in (('asked', True, True), ('ended here', True, False), ('own turn', False, False)):
                with self.subTest(slack=slack, sent=sent, path=path):
                    self.setUp()
                    seen = []
                    present = self.service._presence_call

                    def call(surface, action, *args):
                        if action == PRESENCE_REACT:
                            seen.append((surface.name, args[-1]))
                        return present(surface, action, *args)

                    def waiting(kind):
                        stop = self.job(STOP)
                        self.service._react_received(stop, self.service.presence.setdefault(stop['id'], WaitState()))
                    self.answering(True, True, before=waiting)

                    def step(tools):
                        self.other_running(slack == other_here)
                        with mock.patch.object(self.service, '_presence_call', call):
                            self.typed(slack=slack)
                            if self.job(STOP)['status'] == 'queued':
                                self.beside()
                            if sent:
                                self.question(slack)
                    self.during(step)
                    self.run_task(slack == task_here)
                    self.assertEqual(self.job(TASK)['status'] == 'cancelled', path != 'asked')
                    name = 'slack' if slack else 'telegram'
                    mine = [emoji for surface, emoji in seen if surface == name]
                    self.assertEqual((mine[:1], mine[-1:]), ([RECEIVED_REACTION], [CLEAR_REACTION]), seen)
                    self.assertNotIn(self.job(STOP)['id'], self.service.presence)


class TheWordsReachTheWorkToo(Asked):
    """The steer judgment gave the stop to TASK: it is handed the words, and the question is still the message's one answer."""

    def run_it(self, answer=None, when='during', goals=(True, True, True)):
        self.setUp()
        self.answering(*goals, steer='steer')
        buttons = {}

        def step(tools):
            self.other_running()
            self.typed()
            buttons.update(self.question()[1])
            if answer and when == 'during':
                self.press(buttons[answer])
        self.during(step)
        task = self.in_telegram(TASK)
        self.deliver()
        if answer and when == 'after':
            self.press(buttons[answer])
        said = self.said()
        self.finish()
        return task, said

    def once(self):
        stop = self.job(STOP)
        with self.store.db() as db:
            replies = [row['content'] for row in db.execute("SELECT content FROM messages WHERE job_id=? AND role='assistant'", (stop['id'],))]
        self.assertEqual((stop['status'], stop['response'], replies, self.owner_rows(STOP)), ('succeeded', QUESTION, [QUESTION], 1))
        self.assertEqual((self.told().count(QUESTION), self.stop_turns), (1, 0))

    def test_the_message_has_one_answer_whenever_the_work_ends(self):
        for answer, when in ((None, ''), ('1', 'after'), ('2', 'after'), ('1', 'during'), ('2', 'during'), ('none', 'during')):
            with self.subTest(answer=answer, when=when):
                task, said = self.run_it(answer, when)
                self.once()
                self.assertEqual(task['status'], 'cancelled' if (answer, when) == ('1', 'during') else 'succeeded')
                if (answer, when) == ('1', 'after'):
                    self.assertEqual(said, msg('stop_choice.ended') + f'\n· {TASK}')

    def test_the_worker_reads_the_words(self):
        self.run_it()
        self.assertIn(STOP, str([turn['prompt'] for turn in self.engine.turns]))

    def test_a_work_that_obeyed_goes_on_when_the_owner_meant_the_other(self):
        """Its answer is judged short, so it is attempted again, as on main."""
        for answer in ('2', 'none'):
            with self.subTest(answer=answer):
                task, _said = self.run_it(answer, goals=(False, True, True))
                self.assertEqual((task['status'], len(self.engine.turns) > 1), ('succeeded', True))
                self.assertIn('Here is the whole route.', ' '.join(self.told()))
                self.once()

    def test_a_work_whose_reply_is_decided_is_not_handed_them(self):
        def step(tools):
            self.other_running()
            self.service.steer_closed.add(tools.capabilities.job_id)
            self.typed()
        self.answering(True, steer='steer')
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(self.steers(STOP), [])
        self.deliver()
        self.once()
