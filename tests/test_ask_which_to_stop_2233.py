"""#2233: a stop that could mean more than one Work is asked about; the answer ends exactly the Work shown.

Evidence class: model-free.  Telegram and Slack ingestion, buttons, delivery, the executor and the store are real; the CLI
and the judgments are scripted (``evals/records/2233-which-to-stop`` measures how a real model reads a typed answer).
"""
import threading
import time
from unittest import mock

from personal_agent import preparations as prep
from personal_agent.conversation_handoff import FOLLOWUP_CORRECTION, FOLLOWUP_REFERENCE
from personal_agent.messages import msg
from owner_act_script import with_owner_acts
import test_same_chat_stop_2219 as chat_2219
from test_same_chat_stop_2219 import CHAT, GENERATION, OTHER, STOP, STOPPING, TASK, change
from test_stop_ends_running_work_2214 import DM, OWNER, WORK_STOP_KEY, FakeSocket

QUESTION = msg('stop_choice.ask', works=f'1. {TASK}\n2. {OTHER}')
#: What this fixture reads as an answer (a scripted model, not a Still rule).
ANSWERS = {'the first one': ('approve', [1]), 'the cafe one': ('approve', [2]), 'both': ('approve', []), 'neither, go on': ('decline', [])}


def picks(act, items):
    item = next((item for item in items if item['kind'] == 'which-to-stop'), None)
    found = ANSWERS.get(act) if item else None
    return (item['id'], found[0], '', found[1]) if found else ('none', 'unrelated', '')


class Asked(chat_2219.SameChat):
    """TASK runs its scripted CLI in Telegram; OTHER is a second running Work of the owner."""

    def answering(self, *goals, **answers):
        super().answering(*goals, **{'steer': 'wait', **answers})
        choose = self.engine_used._choose
        self.engine_used._choose = lambda context, *rest: None if context.facts.get('owner_message') == 'thanks' else choose(context, *rest)
        with_owner_acts(self.engine_used, picks)

    def judged(self, *goals):
        self.engine_used = super().judged(*goals)
        return self.engine_used

    def typed(self, text=STOP, slack=False):
        self.slack.clock = max(self.slack.clock, time.time() + 1.1)    # as far ahead as when it was connected
        super().typed(text, slack=slack)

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
        for where in ('telegram', 'slack'):         # typed beside them, or in the other messenger
            with self.subTest(where=where):
                self.setUp()
                kept, slack = self.reservation(), where == 'slack'
                seen = {}

                def step(tools):
                    self.other_running()
                    self.typed(slack=slack)
                    if slack:
                        self.beside()
                    seen.update(question=self.question(slack), stops=self.stops())
                self.during(step)
                task = self.in_telegram(TASK)
                text, buttons = seen['question']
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
            self.other_running()
            self.typed(slack=slack)
            if slack:
                self.beside()
            _text, buttons = self.question(slack)
            if before:
                before(buttons[answer])
            self.press(buttons[answer], slack)
            out.update(stops=self.stops(), said=self.said(slack), button=buttons[answer])
        self.during(step)
        self.assertIsNotNone(self.in_telegram(TASK))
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

    def test_a_reaction_on_the_question_picks_nothing(self):
        def react(button):
            surface = self.service.telegram_surface
            self.service.owner_acts.answer_reaction(surface, CHAT, GENERATION, button[0], '👍')
        self.assertEqual(self.pressed('none', before=react)['stops'], [])


class TheTypedAnswer(Asked):
    def test_it_is_settled_at_once_while_the_works_run(self):
        for slack in (False, True):
            for answer, meant in (('the first one', [TASK]), ('the cafe one', [OTHER]), ('both', [TASK, OTHER]), ('neither, go on', [])):
                with self.subTest(slack=slack, answer=answer):
                    self.setUp()
                    out = {}

                    def step(tools):
                        self.other_running()
                        for text in (STOP, answer):
                            self.typed(text, slack=slack)
                            if slack:
                                self.beside()
                            self.question(slack)
                        out.update(stops=self.stops(), said=self.said(slack), status=self.job(answer)['status'])
                    self.during(step)
                    task = self.in_telegram(TASK)
                    self.assertEqual(out, {'stops': meant, 'said': stopped(*meant) if meant else msg('stop_choice.none'), 'status': 'succeeded'})
                    self.assertEqual(task['status'], 'cancelled' if TASK in meant else 'succeeded')

    def test_anything_else_typed_meanwhile_goes_its_own_way(self):
        out = {}

        def step(tools):
            self.other_running()
            self.typed()
            self.question()
            self.typed('thanks')
            out.update(stops=self.stops(), thanks=self.job('thanks')['status'])
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out, {'stops': [], 'thanks': 'queued'})

    def test_the_local_web_chat_is_asked_in_the_reply_and_answered_by_typing(self):
        def web(text):
            work = self.store.enqueue(text, 'web-' + text, owner_typed=True)
            self.service.consider_steer(work, text)
            return self.store.job(work)
        out = {}

        def step(tools):
            self.other_running()
            stop = web(STOP)
            if stop['status'] == 'queued':
                self.beside()
            out.update(asked=self.store.job(stop['id'])['response'])
            answer = web('the cafe one')
            if answer['status'] == 'queued':
                self.beside()
            out.update(stops=self.stops(), said=self.store.job(answer['id'])['response'])
        self.during(step)
        self.in_telegram(TASK)
        self.assertEqual(out, {'asked': QUESTION, 'stops': [OTHER], 'said': stopped(OTHER)})


class WhatDoesNotChange(Asked):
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

