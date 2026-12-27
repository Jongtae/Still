"""#2233: a stop that could mean more than one Work is asked about with buttons; the press ends exactly the Work shown.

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
from personal_agent.agent_runtime import steer_before_effect
from personal_agent.conversation_handoff import FOLLOWUP_CORRECTION, FOLLOWUP_REFERENCE, ConversationJudgments
from personal_agent.decision import OUTCOME_UNAVAILABLE, StructuredDecision
from personal_agent.messages import msg
import test_same_chat_stop_2219 as chat_2219
from test_same_chat_stop_2219 import CHAT, GENERATION, OTHER, STOP, STOPPING, TASK, change
from test_stop_ends_running_work_2214 import CHANGE as change_args, DM, OWNER, WORK_STOP_KEY, FakeSocket

CASES_2120 = Path(__file__).resolve().parents[1] / 'evals/judgments/cases-v7-2120-act-exchange.json'
MAIN_2120 = '9952993a3920ca97570b85bf2d3a0c136ad7fc1e5b1d5dd1c50d8b2c20b9b376'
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
                    seen.update(question=self.question(slack), stops=self.stops(), stop=self.job(STOP),
                                sent=(self.slack.posted() if slack else self.told()).count(QUESTION))
                self.during(step)
                task = self.in_telegram(TASK)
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

    def test_a_repeated_press_settles_nothing_in_either_messenger(self):
        for slack in (False, True):
            with self.subTest(slack=slack):
                self.setUp()
                out = {}

                def step(tools):
                    self.other_running()
                    self.typed(slack=slack)
                    if slack:
                        self.beside()
                    buttons = self.question(slack)[1]
                    for answer in ('none', '2'):
                        self.press(buttons[answer], slack)
                    out.update(stops=self.stops(), said=self.said(slack))
                self.during(step)
                self.in_telegram(TASK)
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
                    self.other_running()
                    self.typed(slack=slack)
                    if slack:
                        self.beside()

                    def replaced_after_it_was_read(surface):
                        row = read(surface)
                        if row and row['kind'] == 'stop_choice' and not out:
                            out['first'] = row['id']
                            self.typed('stop it now', slack=slack)
                            if slack:
                                self.beside()
                        return row
                    with mock.patch.object(later, 'next_notice', replaced_after_it_was_read):
                        buttons = self.question(slack)[1]
                    told = self.slack.posted() if slack else self.told()
                    out.update(sent=told.count(QUESTION), state=self.store.notification(out['first'])['state'], open=self.open_questions(),
                               current=out['first'] not in str(buttons['1']))
                self.during(step)
                self.in_telegram(TASK)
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
    """What a listed Work's next call does after a stop typed in its own chat."""
    CALLS = {'approval request': ('api_request', dict(change_args)), 'change on its own': ('save_memory', {'memory_key': 'k', 'content': 'v'}),
             'read': ('list_notes', {})}

    def held(self, steer, call):
        self.setUp()
        self.answering(steer=steer)
        out = []

        def step(tools):
            self.other_running()
            self.typed()
            out.append(steer_before_effect(self.store, tools.capabilities.job_id, *self.CALLS[call]) is not None)
        self.during(step)
        self.in_telegram(TASK)
        return out[0]

    def test_a_listed_works_next_call(self):
        """As on main, row by row: the Work the steer judgment gave the stop to reads it before its next change."""
        for steer in ('wait', 'steer'):
            for call in self.CALLS:
                with self.subTest(steer=steer, call=call):
                    self.assertEqual(self.held(steer, call), steer == 'steer' and call != 'read')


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
