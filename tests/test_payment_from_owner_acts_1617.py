"""#1617 (owner decision 2026-12-07): payment standing comes only from the owner's act on the exact row.

A typed request or a steer still schedules the work the owner asked for, but whether the owner's words asked for
that row is a model's reading of AI-written text, so it gives no payment standing.  The owner entrusts a row with
payment by the button on the message that showed it, or by its Settings entry.  Real SQLite, scheduler, Telegram
callback path and payment gate; the Telegram API is a fake and no model is asked.
"""
import json

from personal_agent import preparations as prep
from personal_agent.messages import msg
from personal_agent.quickstart_service import PREPARED_IDS_PREFIX

from test_preparations import CHAT, GENERATION, _Case


class EntrustPaymentTests(_Case):
    def switch(self, enabled):
        revision = self.service.payment_autonomy_settings()['revision']
        self.service.set_payment_autonomy({'enabled': enabled, 'revision': revision})

    def row(self, work, goal, accepted_by=prep.ACCEPTED_OWNER_REQUEST, **extra):
        return self.service.preparations.create(kind='prepare', goal=goal, due_at=self.now + 600, timezone='Asia/Seoul',
                                                recurrence=None, channel='telegram', created_from=work,
                                                state=prep.STATE_SCHEDULED, accepted_by=accepted_by, **extra)

    def notice(self, accepted_by=prep.ACCEPTED_OWNER_REQUEST, goals=('첫 자료', '둘째 자료')):
        work = self.store.enqueue('자료 확인', f'entrust-{len(goals)}-{accepted_by}', f'telegram:{GENERATION}', CHAT)
        rows = [self.row(work, goal, accepted_by) for goal in goals]
        self.service.queue_notification(self.store.job(work), 'preparation_scheduled',
                                        fingerprint=PREPARED_IDS_PREFIX + ','.join(row['id'] for row in rows))
        self.service.deliver_notification()
        notice = self.store.notification_of(work, 'preparation_scheduled')
        sent = [body for method, body in self.telegram if method == 'sendMessage'][-1]
        return rows, notice, sent

    def buttons(self, body):
        return [button['callback_data'] for line in body['reply_markup']['inline_keyboard'] for button in line]

    def pay_button(self, body):
        [data] = [data for data in self.buttons(body) if ':pay:' in data]
        return data

    def accepted(self, row):
        return self.service.preparations.get(row['id'])['accepted_by']

    def test_a_typed_requests_row_cannot_pay_until_the_owner_entrusts_it(self):
        self.switch(True)
        work = self.store.enqueue('매일 주문해 줘', 'asked', owner_typed=True)
        for accepted_by in (prep.ACCEPTED_OWNER_REQUEST, prep.ACCEPTED_OWNER_STEER, prep.ACCEPTED_OWNER_WORK):
            with self.subTest(accepted_by=accepted_by):
                row = self.row(work, 'order ' + accepted_by, accepted_by)
                self.assertEqual(self.service.row_standing_refusal(row), 'payment_autonomy.changed')
                self.assertEqual(self.service.row_payment_standing(row), 'payment_autonomy.run_not_entrusted')
                kept, changed = self.service.preparations.entrust_payment(row['id'], prep.ACCEPTED_OWNER_BUTTON)
                self.assertTrue(changed)
                self.assertIsNone(self.service.row_standing_refusal(kept))

    def test_the_notice_offers_the_button_only_while_payment_autonomy_is_on(self):
        _rows, notice, sent = self.notice()
        self.assertEqual(self.buttons(sent), [f"p7p:{notice['id']}:cancel"])
        self.assertNotIn(msg('notice.preparation_payment_hint'), sent['text'])
        self.switch(True)
        _rows, notice, sent = self.notice(goals=('셋째 자료',))
        self.assertEqual(self.buttons(sent)[0], f"p7p:{notice['id']}:cancel")
        self.assertTrue(self.pay_button(sent).startswith(f"p7p:{notice['id']}:pay:"))
        self.assertIn(msg('notice.preparation_payment_hint'), sent['text'])

    def test_the_notice_shows_the_instructions_the_button_entrusts(self):
        """Codex P1 on #1662 (second round): the owner can read what each run would be entrusted to do."""
        self.switch(True)
        _rows, _notice, sent = self.notice(goals=('첫 자료를 찾아 주문 준비', '둘째 자료 확인'))
        for goal in ('첫 자료를 찾아 주문 준비', '둘째 자료 확인'):
            self.assertIn(msg('preparations.proposal_brief', goal=goal), sent['text'])

    def test_the_button_binds_the_rows_the_text_was_rendered_from(self):
        """Codex P1 on #1662 (second round): text and digest come from one read, so a rewrite between
        rendering the text and building the keyboard does not let the button cover the unseen revision."""
        from personal_agent.conversation_surface import notice_binding
        self.switch(True)
        rows, notice, _sent = self.notice()
        bound = notice_binding(self.service, notice)
        with self.store.db() as db:  # the row's own run rewrites its instruction after the text was rendered
            db.execute('UPDATE preparations SET goal_text=? WHERE id=?', ('보이지 않은 지시', rows[0]['id']))
        markup = self.service.telegram_surface._notice_markup(notice, bound)
        [pay] = [button['callback_data'] for line in markup['inline_keyboard'] for button in line if ':pay:' in button['callback_data']]
        self.assertNotIn('보이지 않은 지시', bound['scheduled_text'])
        self.assertIsNone(self.service.entrust_payment(notice, pay.split(':')[3]))
        self.assertEqual([self.accepted(row) for row in rows], [prep.ACCEPTED_OWNER_REQUEST] * 2)

    def test_a_notice_too_long_for_one_message_points_to_settings_instead_of_a_button(self):
        """Codex P2 on #1662: long instructions would push the notice past Telegram's limit, so the message
        offers no button and the owner entrusts each row in Settings, where its instructions are shown."""
        self.switch(True)
        goals = tuple(f'{n}번 자료 ' + '자세한 지시 ' * 200 for n in range(4))
        _rows, notice, sent = self.notice(goals=goals)
        self.assertEqual(self.buttons(sent), [f"p7p:{notice['id']}:cancel"])
        self.assertIn(msg('notice.preparation_payment_in_settings'), sent['text'])
        self.assertLessEqual(len(sent['text']), prep.PROPOSAL_TEXT_LIMIT)

    def test_settings_shows_the_instructions_beside_the_entrust_action(self):
        """Codex P1 on #1662 (third round): the label the Settings list puts beside the action, and the row's
        whole instruction it fills in, come with the same listing the fingerprint does."""
        work = self.store.enqueue('설정', 'settings-brief', owner_typed=True)
        row = self.row(work, '전체 지시 내용', title='짧은 제목')
        status = self.service.preparations_status()
        listed = {item['id']: item for item in status['preparations']}[row['id']]
        self.assertEqual(listed['goal'], '전체 지시 내용')
        self.assertEqual(listed['payment_fingerprint'], prep.payment_content_digest([self.service.preparations.get(row['id'])]))
        self.assertIn('{goal}', json.dumps(status['management']['payment_instructions'], ensure_ascii=False))

    def test_rows_with_standing_of_their_own_get_no_button(self):
        self.switch(True)
        _rows, notice, sent = self.notice(accepted_by=prep.ACCEPTED_OWNER_BUTTON)
        self.assertEqual(self.buttons(sent), [f"p7p:{notice['id']}:cancel"])

    def test_the_button_entrusts_exactly_the_rows_its_message_showed(self):
        self.switch(True)
        other_work = self.store.enqueue('다른 일', 'other', owner_typed=True)
        outside = self.row(other_work, '다른 주문')
        rows, notice, sent = self.notice()
        self.tap(self.pay_button(sent), notice['message_id'])
        self.assertEqual([self.accepted(row) for row in rows], [prep.ACCEPTED_OWNER_BUTTON] * 2)
        self.assertEqual(self.accepted(outside), prep.ACCEPTED_OWNER_REQUEST)
        with self.store.db() as db:
            events = [json.loads(row['detail']) for row in db.execute(
                'SELECT detail FROM tool_events WHERE tool=? ORDER BY id', (prep.PAYMENT_ENTRUSTED_EVENT,))]
        self.assertEqual([(event['preparation_id'], event['before'], event['by']) for event in events],
                         [(row['id'], prep.ACCEPTED_OWNER_REQUEST, prep.ACCEPTED_OWNER_BUTTON) for row in rows])
        edit = [body for method, body in self.telegram if method == 'editMessageText'][-1]
        self.assertIn(msg('notice.preparation_payment_entrusted'), edit['text'])
        self.assertEqual(self.buttons(edit), [f"p7p:{notice['id']}:cancel"])
        # A second tap changes nothing and records nothing more.
        self.tap(self.pay_button(sent), notice['message_id'])
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tool_events WHERE tool=?',
                                        (prep.PAYMENT_ENTRUSTED_EVENT,)).fetchone()[0], 2)

    def test_a_tap_on_another_message_or_from_another_chat_entrusts_nothing(self):
        self.switch(True)
        rows, notice, sent = self.notice()
        self.tap(self.pay_button(sent), notice['message_id'] + 1)
        self.service.ingest_callback({'id': 'cb', 'from': {'id': CHAT + 1}, 'data': self.pay_button(sent),
                                      'message': {'message_id': notice['message_id'],
                                                  'chat': {'id': CHAT + 1, 'type': 'private'}}}, GENERATION)
        self.assertEqual([self.accepted(row) for row in rows], [prep.ACCEPTED_OWNER_REQUEST] * 2)

    def test_a_cancelled_message_cannot_entrust(self):
        self.switch(True)
        rows, notice, sent = self.notice()
        self.tap(f"p7p:{notice['id']}:cancel", notice['message_id'])
        self.tap(self.pay_button(sent), notice['message_id'])
        self.assertEqual([self.accepted(row) for row in rows], [prep.ACCEPTED_OWNER_REQUEST] * 2)

    def test_a_row_changed_after_the_notice_is_not_entrusted_and_the_message_shows_it_now(self):
        """Codex P1 on #1662: the button binds the rows as the message showed them."""
        self.switch(True)
        rows, notice, sent = self.notice()
        with self.store.db() as db:  # e.g. the row's own run rewrote its instruction (``change_own``)
            db.execute('UPDATE preparations SET goal_text=? WHERE id=?', ('주문까지 진행', rows[0]['id']))
        self.tap(self.pay_button(sent), notice['message_id'])
        self.assertEqual([self.accepted(row) for row in rows], [prep.ACCEPTED_OWNER_REQUEST] * 2)
        edit = [body for method, body in self.telegram if method == 'editMessageText'][-1]
        self.assertNotIn(msg('notice.preparation_payment_entrusted'), edit['text'])
        # Codex P1 on #1662 (second round): the re-shown message shows the instruction the button now covers.
        self.assertIn(msg('preparations.proposal_brief', goal='주문까지 진행'), edit['text'])
        # The re-shown message binds the rows as they are now; tapping it entrusts them.
        self.assertNotEqual(self.pay_button(edit), self.pay_button(sent))
        self.tap(self.pay_button(edit), notice['message_id'])
        self.assertEqual([self.accepted(row) for row in rows], [prep.ACCEPTED_OWNER_BUTTON] * 2)

    def test_a_run_starting_after_the_notice_does_not_make_the_button_stale(self):
        """Codex P2 on #1662: run bookkeeping (next slot, run count, run revision) is not what the owner saw."""
        self.switch(True)
        rows, notice, sent = self.notice()
        with self.store.db() as db:
            db.execute('UPDATE preparations SET own_run_revision=?, run_count=run_count+1, due_at=due_at+86400 WHERE id=?',
                       (notice['created'] + 1, rows[0]['id']))
        self.tap(self.pay_button(sent), notice['message_id'])
        self.assertEqual([self.accepted(row) for row in rows], [prep.ACCEPTED_OWNER_BUTTON] * 2)

    def test_still_set_rows_and_non_bound_acts_never_gain_standing(self):
        work = self.store.enqueue('돌아보기', 'dream', owner_typed=True)
        cases = [self.row(work, 'dream', prep.ACCEPTED_DREAM, origin=prep.ORIGIN_DREAM),
                 self.row(work, 'plan', prep.ACCEPTED_DAY_PLAN, origin=prep.ORIGIN_DAY_PLAN),
                 self.row(work, 'self piece', prep.ACCEPTED_LINE_PIECE)]
        for row in cases:
            with self.subTest(accepted_by=row['accepted_by']):
                self.assertFalse(prep.payment_entrustable(row))
                with self.assertRaises(prep.PreparationRefusal):
                    self.service.preparations.entrust_payment(row['id'], prep.ACCEPTED_OWNER_BUTTON)
                self.assertEqual(self.accepted(row), row['accepted_by'])
        asked = self.row(work, 'asked')
        for act in (prep.ACCEPTED_OWNER_REQUEST, prep.ACCEPTED_OWNER_STEER, prep.ACCEPTED_LINE_PIECE_OWNER, None):
            with self.subTest(act=act), self.assertRaises(prep.PreparationRefusal):
                self.service.preparations.entrust_payment(asked['id'], act)
        self.assertEqual(self.accepted(asked), prep.ACCEPTED_OWNER_REQUEST)

    def test_entrusting_adds_standing_never_time(self):
        work = self.store.enqueue('오늘만', 'today', owner_typed=True)
        end = self.now + 3600
        row = self.row(work, 'today', standing_end=end)
        kept, _ = self.service.preparations.entrust_payment(row['id'], prep.ACCEPTED_OWNER_BUTTON)
        self.assertEqual((kept['standing_end'], kept['due_at'], kept['until_at']), (end, row['due_at'], row['until_at']))
        self.now = end
        self.assertEqual(self.service.row_standing_refusal(kept), 'payment_autonomy.standing_required')

    def test_settings_entrusts_one_row_and_lists_which_may_be(self):
        work = self.store.enqueue('설정', 'settings', owner_typed=True)
        row = self.row(work, 'settings row')
        bound = self.row(work, 'button row', prep.ACCEPTED_OWNER_BUTTON)
        listing = {item['id']: item for item in self.service.preparations_status()['preparations']}
        self.assertEqual((listing[row['id']]['payment_entrustable'], listing[bound['id']]['payment_entrustable']), (True, False))
        shown = listing[row['id']]['payment_fingerprint']
        # Codex P1 on #1662: the Settings act binds the row as the list showed it.
        with self.assertRaises(ValueError):
            self.service.preparation_request({'operation': 'entrust_payment', 'id': row['id']})
        with self.store.db() as db:
            db.execute('UPDATE preparations SET goal_text=? WHERE id=?', ('바뀐 지시', row['id']))
        with self.assertRaises(prep.PreparationRefusal):
            self.service.preparation_request({'operation': 'entrust_payment', 'id': row['id'], 'fingerprint': shown})
        self.assertEqual(self.accepted(row), prep.ACCEPTED_OWNER_REQUEST)
        shown = {item['id']: item for item in self.service.preparations_status()['preparations']}[row['id']]['payment_fingerprint']
        self.service.preparation_request({'operation': 'entrust_payment', 'id': row['id'], 'fingerprint': shown})
        self.assertEqual(self.accepted(row), prep.ACCEPTED_OWNER_SETTINGS)
        listed = {item['id']: item['payment_entrustable'] for item in self.service.preparations_status()['preparations']}
        self.assertFalse(listed[row['id']])

    def test_a_settings_draft_from_the_conversation_cannot_entrust(self):
        """The owner's AI cannot draft the entrusting act for a confirmation the owner gives in conversation."""
        from personal_agent.settings_orchestrator import SettingsError
        work = self.store.enqueue('설정', 'draft', owner_typed=True)
        row = self.row(work, 'draft row')
        with self.assertRaises(SettingsError):
            self.service.settings_orchestrator.propose('local-owner', 'web', 'preparations', 'entrust_payment',
                                                       row['id'], work_id=work)
        self.assertEqual(self.accepted(row), prep.ACCEPTED_OWNER_REQUEST)


class LegacyPieceStandingTests(_Case):
    """Codex P1 on #1662 (fourth round): pieces stored before #1617 of a root that was only asked for."""

    def piece(self, work, parent, accepted_by=prep.ACCEPTED_LINE_PIECE_OWNER):
        # Stored as an earlier version did; ``create`` itself no longer gives an asked-for root's piece this value.
        row = self.service.preparations.create(kind='prepare', goal='piece of ' + parent['goal_text'], due_at=self.now + 900,
                                               timezone='Asia/Seoul', recurrence=None, channel='telegram', created_from=work,
                                               state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_REQUEST)
        with self.store.db() as db:
            db.execute('UPDATE preparations SET accepted_by=?,origin=?,piece_of=? WHERE id=?',
                       (accepted_by, prep.ORIGIN_LINE_PIECE, prep.request_key(parent['id'], parent['due_at']), row['id']))
        return self.service.preparations.get(row['id'])

    def test_pieces_of_an_asked_for_root_give_up_standing_and_pieces_of_an_entrusted_root_keep_it(self):
        work = self.store.enqueue('매일 주문해 줘', 'legacy', owner_typed=True)
        rows = {}
        for name, accepted_by in (('asked', prep.ACCEPTED_OWNER_REQUEST), ('steered', prep.ACCEPTED_OWNER_STEER),
                                  ('button', prep.ACCEPTED_OWNER_BUTTON)):
            rows[name] = self.service.preparations.create(kind='prepare', goal=name, due_at=self.now + 600, timezone='Asia/Seoul',
                                                          recurrence=None, channel='telegram', created_from=work,
                                                          state=prep.STATE_SCHEDULED, accepted_by=accepted_by)
        pieces = {name: self.piece(work, row) for name, row in rows.items()}
        grandchild = self.piece(work, pieces['asked'])
        kept_grandchild = self.piece(work, pieces['button'])
        with self.store.db() as db:
            db.execute("DELETE FROM config WHERE key='preparations_piece_standing_1617'")
            prep.migrate(db)
            prep.migrate(db)  # once per store
        get = lambda row: self.service.preparations.get(row['id'])['accepted_by']
        self.assertEqual(get(pieces['asked']), prep.ACCEPTED_LINE_PIECE_ASKED)
        self.assertEqual(get(pieces['steered']), prep.ACCEPTED_LINE_PIECE_ASKED)
        self.assertEqual(get(grandchild), prep.ACCEPTED_LINE_PIECE_ASKED)
        self.assertEqual(get(pieces['button']), prep.ACCEPTED_LINE_PIECE_OWNER)
        self.assertEqual(get(kept_grandchild), prep.ACCEPTED_LINE_PIECE_OWNER)
        self.assertEqual(self.service.row_standing_refusal(self.service.preparations.get(grandchild['id'])),
                         'payment_autonomy.changed')
