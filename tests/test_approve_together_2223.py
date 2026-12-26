"""#2223: changes prepared together are approved together, each still bound to its exact request.

Evidence class: model-free, fixture transports; the real store, write gate, approval queue, card, Telegram
ingestion and owner-act settlement.  Judgments are scripted.
"""
import json
import time
from unittest import mock

from personal_agent.api_requests import ApiError, ApiRequests, save_slot
from personal_agent.browser_signin import TOGETHER_LIMIT, step_items
from personal_agent.conversation_handoff import JUDGMENT_NO, Judgment
from personal_agent.messages import msg

import test_owner_acts
from test_preparations import CHAT, GENERATION

URL = 'https://notes.test/items'


class Together(test_owner_acts.OwnerActCase):
    def setUp(self):
        super().setUp()
        save_slot(self.store, 'notes', ['notes.test'], 'fixture-secret-notes-123456789', money=False)
        self.sent = []
        patched = mock.patch.object(self.service.decision_judge, 'press_requested', return_value=Judgment(JUDGMENT_NO))
        patched.start()
        self.addCleanup(patched.stop)
        self.work = self.new_work()

    def new_work(self, key='together'):
        work = self.store.enqueue('Add what the picture shows.', key, channel=f'telegram:{GENERATION}', chat_id=CHAT,
                                  owner_typed=True, owner_words=True)
        self.store.mark_outside_content(work, {'category': 'owner-api', 'operation': 'api_request'})
        self.status(work, 'running')
        return work

    def status(self, work, status):
        with self.store.db() as db:
            db.execute('UPDATE jobs SET status=? WHERE id=?', (status, work))

    def attempt(self):
        with self.store.db() as db:
            db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'orchestrator','planned','{}',?)",
                       (self.work, time.time()))

    def send(self, text, note=None, work=None):
        """One change, as a worker sends it; the refusal code, or None when it went out."""
        job = self.store.job(work or self.work)
        api = ApiRequests(self.store, job['id'], approvals=self.service.browser_approvals_for(job),
                          transport=lambda method, url, headers, body, timeout: self.sent.append(json.loads(body)['text']) or (200, {}, b'{}'))
        try:
            api.call({'slot': 'notes', 'url': URL, 'method': 'POST', 'effect': 'mutate', 'body': json.dumps({'text': text}),
                      'approval_note': note or f'Add {text}'})
        except ApiError as exc:
            self.refusal = str(exc)
            return exc.code

    def row(self):
        return self.service._browser_request(self.work)

    def waiting(self):
        return [item['label'].split('\n')[0] for item in step_items(self.row(), 'requested')]

    def shown(self, message_id=501):
        """The run ends and its one card is delivered."""
        self.status(self.work, 'partial')
        note = self.store.notification_of(self.work, 'browser_approval_needed')
        self.store.update_notification(note['id'], 'sent', message_id=message_id, delivered=True)
        with self.store.db() as db:
            db.execute('UPDATE telegram_notifications SET sent_at=? WHERE id=?', (self.now - 5, note['id']))
        return message_id

    def answer(self, rule, text='1, 3번만', message_id=501):
        self.rule = rule
        self.update_id += 1
        self.message_id += 1
        self.now = time.time() + 1
        self.service.ingest_update({'update_id': self.update_id, 'message': {
            'message_id': self.message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'}, 'text': text,
            'date': int(self.now), 'reply_to_message': {'message_id': message_id}}}, GENERATION)
        self.script = [{'content': 'ok'}] * 4
        with mock.patch.object(self.service, 'can_resume_effect', return_value=False):
            self.service.run_one()

    def approved(self, *texts):
        for text in texts:
            self.assertEqual(self.send(text), 'approval_required')
        self.shown()
        self.assertTrue(self.service._decide_browser_step(self.work, True, self.row()['offer_digest'])['resumed'])
        self.status(self.work, 'running')

    # -- one card ------------------------------------------------------------
    def test_one_card_shows_every_change_with_its_own_words_and_exact_request(self):
        for text in ('alpha', 'beta', 'gamma'):
            self.assertEqual(self.send(text), 'approval_required')
        self.assertEqual(self.refusal, msg('write_allowances.wait_together'))
        self.assertEqual(self.sent, [])
        plain, folded = self.service.browser_step_message(self.work, limit=3800, lang='en')
        web = self.service.browser_status()['pending_steps'][0]
        for text in (plain, folded, self.service.browser_step_prompt(self.work), web['label'] + web['exact_values']):
            for number, name in enumerate(('alpha', 'beta', 'gamma'), 1):
                self.assertIn(f'{number}. Add {name}', text)
                self.assertIn(name, text.split(f'{number}. Add {name}')[1])
        self.assertIn('3 requests need your approval', plain)
        self.assertEqual(web['digest'], self.row()['offer_digest'])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM telegram_notifications WHERE kind='browser_approval_needed'").fetchone()[0], 1)

    def test_a_single_change_looks_and_is_stored_as_before(self):
        self.send('alpha')
        self.assertNotIn('others', self.row())
        self.assertIn(msg('notice.approval_answer_hint'), self.service.browser_step_prompt(self.work))

    def test_the_same_request_again_adds_nothing_and_a_reworded_one_replaces_its_own_line(self):
        self.send('alpha', 'Add the first')
        self.send('beta', 'Add the second')
        card = self.row()
        self.send('alpha', 'Add the first')
        self.assertEqual(self.row(), card)
        self.send('alpha, corrected', 'Add the first')
        self.assertEqual(self.waiting(), ['Add the second', 'Add the first'])
        self.assertIn('alpha, corrected', self.service.browser_step_prompt(self.work))

    def test_a_later_attempt_starts_its_own_card(self):
        self.attempt()
        self.send('alpha')
        self.send('beta')
        self.attempt()
        self.send('gamma')
        self.assertEqual(self.waiting(), ['Add gamma'])

    def test_a_card_never_holds_more_than_it_shows_in_full(self):
        for number in range(TOGETHER_LIMIT + 2):
            self.assertEqual(self.send(f'n{number}'), 'approval_required')
        self.assertEqual(len(self.waiting()), TOGETHER_LIMIT)
        self.work = self.new_work('long')
        for number in range(9):
            self.send(f'm{number}', f'{number}' + ' long words' * 27)
        text, folded = self.service.browser_step_message(self.work, limit=3800, lang=None)
        self.assertGreater(len(self.waiting()), 1)
        for words in self.waiting():
            self.assertIn(words, text)
            self.assertIn(words, folded)

    # -- one yes ----------------------------------------------------------------
    def test_one_yes_sends_each_exact_request_once(self):
        self.approved('alpha', 'beta', 'gamma')
        note = self.service.action_continuation_note(self.store.job(self.work))
        for text in ('alpha', 'beta', 'gamma'):
            self.assertIn(text, note)
        self.assertEqual([self.send(text) for text in ('beta', 'alpha', 'gamma')], [None] * 3)
        self.assertEqual(self.sent, ['beta', 'alpha', 'gamma'])
        self.assertIsNone(self.row())
        self.assertIsNotNone(self.send('beta'), 'an approval is spent once')
        self.assertEqual(len(self.sent), 3)

    def test_a_changed_request_waits_and_the_others_stay_approved(self):
        self.approved('alpha', 'beta', 'gamma')
        self.assertIsNone(self.send('alpha'))
        self.assertEqual(self.send('beta, changed'), 'approval_required')
        self.assertEqual(self.waiting(), ['Add beta, changed'])
        self.assertIsNone(self.send('gamma'))
        self.assertEqual(self.sent, ['alpha', 'gamma'])

    def test_a_later_card_keeps_what_was_approved_and_not_sent_yet(self):
        for later, parts in (('gamma', ()), ('delta', (1,))):
            with self.subTest(parts=parts):
                self.work = self.new_work(later)
                self.approved('alpha', 'beta')
                self.assertIsNone(self.send('alpha'))
                self.assertEqual(self.send(later), 'approval_required')
                if parts:
                    self.send('epsilon')
                self.shown()
                self.assertTrue(self.service._decide_browser_step(self.work, True, self.row()['offer_digest'], parts)['resumed'])
                self.status(self.work, 'running')
                note = self.service.action_continuation_note(self.store.job(self.work))
                self.assertIn('beta', note)
                if parts:
                    self.assertEqual(self.send('epsilon'), 'approval_required')
                self.assertEqual([self.send('beta'), self.send(later)], [None, None])
                self.assertIsNotNone(self.send('beta'), 'still spent once')

    def test_a_later_card_does_not_extend_or_revive_an_earlier_approval(self):
        self.approved('alpha', 'beta')
        with self.store.db() as db:
            db.execute("UPDATE memory_approvals SET expires=1 WHERE state='issued'")
        self.send('gamma')
        self.shown()
        self.service._decide_browser_step(self.work, True, self.row()['offer_digest'])
        self.assertEqual([item['label'].split('\n')[0] for item in step_items(self.row())], ['Add gamma'])
        self.status(self.work, 'running')
        self.assertEqual(self.send('beta'), 'approval_required')
        self.assertEqual(self.sent, [])

    def test_another_work_and_an_expired_approval_send_nothing(self):
        self.approved('alpha', 'beta')
        other = self.new_work('other')
        self.assertEqual(self.send('alpha', work=other), 'approval_required')
        with self.store.db() as db:
            db.execute("UPDATE memory_approvals SET expires=1 WHERE state='issued'")
        self.assertEqual(self.send('beta'), 'approval_required')
        self.assertEqual(self.sent, [])

    def test_a_request_not_sent_gets_its_approval_back_beside_the_others(self):
        from personal_agent.self_set_writes import release
        self.approved('alpha', 'beta')
        job, real = self.store.job(self.work), self.service.self_set_write
        tickets = []

        def stopped(*args, **kwargs):
            tickets.append(real(*args, **kwargs))
            raise RuntimeError('cut off before sending')
        with mock.patch.object(self.service, 'self_set_write', side_effect=stopped):
            with self.assertRaises(RuntimeError):
                self.send('alpha')
        self.assertEqual(len(step_items(self.row(), 'issued')), 1)
        release(self.service, job, tickets[0])
        self.assertEqual(len(step_items(self.row(), 'issued')), 2)
        self.assertEqual([self.send('beta'), self.send('alpha')], [None, None])

    # -- the owner's answer -----------------------------------------------------
    def three(self):
        for text in ('alpha', 'beta', 'gamma'):
            self.send(text)
        self.shown()

    def states(self):
        return [(item['label'].split('\n')[0], item['state']) for item in step_items(self.row())]

    def test_an_answer_that_names_numbers_approves_only_those(self):
        self.three()
        self.answer(lambda act, items: (items[0]['id'], 'approve', '', [1, 3]))
        self.assertEqual(self.states(), [('Add alpha', 'issued'), ('Add gamma', 'issued')])
        note = self.service.action_continuation_note(self.store.job(self.work))
        self.assertIn('left these out', note)
        self.assertIn('- Add beta', note)
        self.status(self.work, 'running')
        self.assertEqual(self.send('beta'), 'approval_required')
        self.assertEqual(self.sent, [])

    def test_the_judgment_reads_every_description_uncut(self):
        for number in range(8):
            self.send(f'n{number}', f'{number}' + ' long words' * 15)
        self.shown()
        seen = []
        self.answer(lambda act, items: seen.append(items[0]['text']) or ('none', 'unrelated', ''))
        self.assertIn('8. 7 long words', seen[0])

    def test_unclear_partial_or_impossible_answers_settle_nothing(self):
        for verdict in (('decline', '', [2]), ('approve', '', [4]), ('approve', '', [1, 9]), ('change', '', [1]), ('unrelated', '')):
            with self.subTest(verdict=verdict):
                self.work = self.new_work(str(verdict))
                self.three()
                self.answer(lambda act, items: (items[0]['id'], *verdict))
                self.assertEqual({state for _label, state in self.states()}, {'requested'})
                self.service._put_browser_request(self.work, None)
        self.assertFalse(self.sent)

    def test_a_no_ends_the_whole_card(self):
        self.three()
        self.assertFalse(self.service._decide_browser_step(self.work, False, self.row()['offer_digest'])['approved'])
        self.assertIsNone(self.row())

    def test_an_answer_to_an_earlier_version_of_the_card_settles_nothing(self):
        self.send('alpha')
        old = self.row()['offer_digest']
        self.send('beta')
        self.shown()
        self.assertFalse(self.service._decide_browser_step(self.work, True, old)['approved'])
        self.assertEqual({state for _label, state in self.states()}, {'requested'})

    def test_an_expired_card_approves_nothing(self):
        self.three()
        row = self.row()
        with mock.patch('personal_agent.browser_signin.time.time', return_value=time.time() + 601):
            self.assertFalse(self.service._decide_browser_step(self.work, True, row['offer_digest'])['approved'])

    # -- what stays one at a time -------------------------------------------------
    def test_payments_presses_code_runs_and_unattended_runs_never_share_a_card(self):
        from personal_agent.browser_session import step_binding
        from personal_agent.self_set_writes import scoped_binding
        job = self.store.job(self.work)
        for action in ('browser_click', 'browser_submit', 'code_run'):
            self.send('alpha')
            binding = scoped_binding(step_binding(self.work, action, URL, action, state=action))
            self.service._request_browser_step(job, binding, f'{action} label')
            self.assertEqual(self.row()['source_action'], action)
            self.assertNotIn('others', self.row())
        self.send('alpha')
        self.service._request_browser_step(job, step_binding(self.work, 'api_request', URL, 'pay', state='pay'), 'pay label')
        self.assertEqual((self.row()['action'], 'others' in self.row()), ('api_request', False))
        self.service._put_browser_request(self.work, None)
        self.send('alpha')
        with mock.patch.object(self.service, 'unattended_work', return_value=True), \
                mock.patch.object(self.service, 'self_set_write_wait', return_value=True):
            binding = scoped_binding(step_binding(self.work, 'api_request', URL, 'later', state='later'))
            self.service._request_browser_step(job, binding, 'unattended label')
        self.assertNotIn('others', self.row())
