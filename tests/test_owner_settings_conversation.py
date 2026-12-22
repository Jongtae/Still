"""OWNER-SETTINGS-01 (#814): owner settings read and changed in conversation, confirm-before-apply.

Evidence class: model-free, fixture transports.  A scripted compatible-API
model and a recording Telegram transport replace only the provider and the
wires; the real QuickStore, ``AgentService`` (its own setters, ``run_one``,
``deliver_notification``, the callback handler), ``SettingsOrchestrator``,
``run_agent`` and ``Capabilities`` run unchanged.  The Judgment AI
qualification suite is replaced by a pass for the one model-change case.  No
live model or Telegram is contacted, and none is claimed.
"""
import json
from unittest.mock import patch
from datetime import datetime
import tempfile
import threading
import time
import unittest
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.request import HTTPCookieProcessor, Request, build_opener

from personal_agent.messages import msg
from personal_agent.agent_runtime import SETTINGS_ACTIONS, Capabilities, recorded_arguments
from personal_agent.bounded_execution import (BOUNDED_PROFILE, ISOLATED_PROFILE, STRICT_PROFILE, profile_actions,
                                              route_unavailable)
from personal_agent.providers import ModelAdapter
from test_openai_responses_994 import responses_reply
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent import preparations as prep
from conftest import SERVICE_THREAD_JOIN_SECONDS
from personal_agent.settings_orchestrator import (CREDENTIAL_VALUE_MESSAGE, FOLLOW_REQUESTED_MESSAGE,
                                                  NOT_OWNER_TYPED_MESSAGE, STALE_MESSAGE, SettingsError,
                                                  canonical_timezone)

CHAT, GENERATION = 77, 'gen-1'
TELEGRAM_SECRET = 'bot-token-value-1234-abcdef'
OPENAI_KEY = 'openai-owner-key-value-0001'
OPENROUTER_KEY = 'openrouter-owner-key-value-0002'


def call(ident, name, **args):
    return {'id': ident, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args, ensure_ascii=False)}}


class _Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name) / 'data')
        self.telegram, self.script, self.urls = [], [], []
        self.clock = [1000.0]
        self.service = AgentService(self.store, ModelAdapter(self._model), self._telegram)
        self.settings = self.service.settings_orchestrator
        self.addCleanup(self._join_settings_worker)
        self.settings.now = lambda: self.clock[0]
        self.store.secret('telegram_token', TELEGRAM_SECRET)
        self.store.put('telegram', {'enabled': True, 'user_id': CHAT, 'generation': GENERATION, 'cursor': 0})
        self.update_id, self.message_id = 100, 500

    def _join_settings_worker(self):
        # Cleanups run LIFO: drain follow-up writes before removing the store.
        # A queued continuation does not mean the settings worker has finished.
        thread = self.service.settings_orchestrator.thread
        if thread is not None:
            thread.join(SERVICE_THREAD_JOIN_SECONDS)
            self.assertFalse(thread.is_alive(), 'settings worker still running at teardown')

    def _model(self, url, body, headers=None, timeout=60):
        self.urls.append(url)
        names = [(tool.get('function') or tool).get('name') for tool in body.get('tools', [])]
        if 'agentos_connection_probe' in names:
            step = {'tool_calls': [{'id': 'p', 'function': {'name': 'agentos_connection_probe', 'arguments': '{}'}}]}
        else:
            step = self.script.pop(0) if self.script else {'content': '끝났습니다.'}
        if url == 'https://api.openai.com/v1/responses':
            return responses_reply(step)
        return {'choices': [{'message': step}]}

    def _telegram(self, url, body=None, headers=None, timeout=60):
        method = url.rsplit('/', 1)[-1]
        self.telegram.append((method, body))
        if method == 'sendMessage':
            return {'ok': True, 'result': {'message_id': 9000 + len(self.telegram)}}
        return {'ok': True, 'result': True}

    def connect_two_api_routes(self):
        """OpenAI then OpenRouter, both checked; OpenRouter is the Main AI."""
        self.service.main_ai.save_key({'provider': 'openai', 'key': OPENAI_KEY})
        self.service.activate_main_ai({'route': 'openai'})
        self.service.main_ai.save_key({'provider': 'openrouter', 'key': OPENROUTER_KEY})
        self.service.activate_main_ai({'route': 'openrouter'})

    def draft(self, category, setting, value, owner='owner', channel='http'):
        return self.settings.draft(owner, channel, {'category': category, 'setting': setting, 'value': value})

    def context(self):
        return self.service.context_observations.settings()


class OrchestratorCategories(_Case):
    def test_read_is_redacted_and_names_the_allowed_values(self):
        self.connect_two_api_routes()
        self.store.secret('decision_model_key', 'decision-owner-key-value-0003')
        read = self.settings.read('owner')
        text = json.dumps(read, ensure_ascii=False)
        for secret in (TELEGRAM_SECRET, OPENAI_KEY, OPENROUTER_KEY, 'decision-owner-key-value-0003'):
            self.assertNotIn(secret, text)
        self.assertNotIn('https://', text, 'no endpoint is reported')
        self.assertEqual(set(read['settings']), {'write_allowances', 'payment_autonomy', 'standing_delegations', 'current_context', 'scheduled_work', 'judgment_ai', 'main_ai', 'owner_model', 'developer_mode', 'skills', 'phone_link', 'ai_connections', 'api_connections', 'preparations', 'browser'})
        self.assertEqual([o['value'] for o in read['settings']['main_ai']['route']['options']], ['openai', 'openrouter'])
        self.assertEqual(read['settings']['current_context']['enabled']['value'], 'off')
        self.assertIn('기본 AI · 경로: OpenRouter', read['response'])
        self.assertIn('Telegram', read['response'])
        only = self.settings.read('owner', 'current_context')
        self.assertEqual(list(only['settings']), ['current_context'])
        with self.assertRaises(SettingsError):
            self.settings.read('owner', 'secrets')

    def test_current_context_enabled_applies_once_after_confirm(self):
        draft = self.draft('current_context', 'enabled', 'on')
        self.assertEqual((draft['state'], draft['applied'], draft['before'], draft['after']),
                         ('awaiting-confirmation', False, 'off', 'on'))
        self.assertFalse(self.context()['enabled'], 'a draft changes nothing')
        with self.assertRaises(SettingsError):
            self.settings.confirm('owner', 'http', draft['draft_id'], 'f' * 64)
        with self.assertRaises(SettingsError):
            self.settings.confirm('other', 'http', draft['draft_id'], draft['digest'])
        self.assertFalse(self.context()['enabled'])
        applied = self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(applied['state'], 'applied')
        self.assertTrue(self.context()['enabled'])
        with self.assertRaisesRegex(SettingsError, '이미 적용'):
            self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        terminals = [row['terminal'] for row in self.store.config('settings_audit')]
        self.assertEqual(terminals, ['drafted', 'applied'])

    def test_owner_previews_name_reservations_without_the_run_brief(self):
        """#1612: a cancel or pause preview names the reservation; an accept preview still shows its run brief."""
        brief = 'Run brief: read the calendar, compare the candidates and keep the result for the owner.'
        make = lambda state: self.service.preparations.create(
            kind='prepare', goal=brief, due_at=4102444800, timezone='Asia/Seoul', recurrence=None, channel='web',
            created_from=None, state=state, title='아침 준비', offer='매일 아침 필요한 것을 준비해 둬요.',
            accepted_by=prep.ACCEPTED_OWNER_REQUEST if state == prep.STATE_SCHEDULED else None)
        scheduled, proposed = make(prep.STATE_SCHEDULED), make(prep.STATE_PROPOSED)
        for setting in ('cancel', 'pause'):
            draft = self.settings.propose('owner', 'http', 'preparations', setting, scheduled['id'])
            self.assertIn('아침 준비', draft['summary'])
            self.assertIn(prep.schedule_text(scheduled, self.service.home_zone()), draft['summary'])
            self.assertNotIn(brief, draft['summary'])
            self.assertNotIn(scheduled['offer_text'], draft['summary'])
        # #1614: an accept names it with its offer; the brief (the AI's instruction) is never shown to the owner.
        accept = self.settings.propose('owner', 'http', 'preparations', 'accept', proposed['id'])
        self.assertIn('아침 준비', accept['summary'])
        self.assertIn(proposed['offer_text'], accept['summary'])
        self.assertNotIn(brief, accept['summary'])
        self.assertNotIn(msg('preparations.brief_label'), accept['summary'])
        # The owner's AI still reads the brief in the settings listing, so it can say what the reservation does.
        listing = self.settings.read('preparations')['settings']['preparations']['cancel']['value_label']
        self.assertIn(brief, listing)

    def test_reservations_are_listed_cancelled_and_accepted_in_the_conversation(self):
        """#1455: the owner sees and manages reservations in chat; each change waits for the owner's confirm."""
        make = lambda goal, state: self.service.preparations.create(
            kind='prepare', goal=goal, due_at=4102444800, timezone='Asia/Seoul', recurrence=None, channel='web',
            created_from=None, state=state, accepted_by=prep.ACCEPTED_OWNER_REQUEST if state == prep.STATE_SCHEDULED else None)
        scheduled, proposed = make('내일 아침 시장 확인', prep.STATE_SCHEDULED), make('주간 보고 준비', prep.STATE_PROPOSED)
        read = self.settings.read('preparations')['settings']['preparations']
        self.assertIn('내일 아침 시장 확인 (예약됨)', read['cancel']['value_label'])
        self.assertEqual({option['value'] for option in read['cancel']['options']}, {scheduled['id'], proposed['id']})
        self.assertEqual([option['value'] for option in read['accept']['options']], [proposed['id']])
        draft = self.settings.propose('owner', 'http', 'preparations', 'cancel', scheduled['id'])
        self.assertIn('예약을 취소해요: 내일 아침 시장 확인', draft['summary'])
        self.assertNotIn('[미리 준비]', draft['summary'])
        self.assertEqual(self.service.preparations.get(scheduled['id'])['state'], prep.STATE_SCHEDULED, 'a draft changes nothing')
        self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(self.service.preparations.get(scheduled['id'])['state'], prep.STATE_CANCELLED)
        accept = self.settings.propose('owner', 'http', 'preparations', 'accept', proposed['id'])
        self.settings.confirm('owner', 'http', accept['draft_id'], accept['digest'])
        self.assertEqual(self.service.preparations.get(proposed['id'])['accepted_by'], prep.ACCEPTED_OWNER_SETTINGS)
        with self.assertRaises(SettingsError):
            self.settings.propose('owner', 'http', 'preparations', 'accept', scheduled['id'])
        stale = self.settings.propose('owner', 'http', 'preparations', 'cancel', proposed['id'])
        self.service.cancel_preparation(proposed['id'])
        with self.assertRaises(SettingsError):
            self.settings.confirm('owner', 'http', stale['draft_id'], stale['digest'])

    def test_timezone_draft_cancel_expiry_and_stale(self):
        with self.assertRaisesRegex(SettingsError, 'IANA'):
            self.draft('current_context', 'timezone', 'Mars/Olympus')
        cancelled = self.draft('current_context', 'timezone', 'Asia/Seoul')
        self.assertEqual(self.settings.cancel('owner', 'http', cancelled['draft_id'])['state'], 'canceled')
        with self.assertRaises(SettingsError):
            self.settings.confirm('owner', 'http', cancelled['draft_id'], cancelled['digest'])
        # #619: these cases cover a draft made before #619, which carries its own 10-minute expiry.
        self.settings.TTL_SECONDS = 600
        expired = self.draft('current_context', 'timezone', 'Asia/Seoul')
        self.settings.TTL_SECONDS = None
        self.clock[0] += 600 + 1
        with self.assertRaisesRegex(SettingsError, '만료'):
            self.settings.confirm('owner', 'http', expired['draft_id'], expired['digest'])
        stale = self.draft('current_context', 'timezone', 'Asia/Seoul')
        self.service.set_current_context({'timezone': 'Europe/Paris'})
        with self.assertRaisesRegex(SettingsError, '바뀌었'):
            self.settings.confirm('owner', 'http', stale['draft_id'], stale['digest'])
        self.assertEqual(self.context()['timezone'], 'Europe/Paris', 'a stale draft never applies')
        fresh = self.draft('current_context', 'timezone', 'Asia/Seoul')
        self.settings.confirm('owner', 'http', fresh['draft_id'], fresh['digest'])
        self.assertEqual(self.context()['timezone'], 'Asia/Seoul')

    def test_owner_model_upkeep_pause_and_cap(self):
        """#805's controls, through ``owner_model_request`` (set) only."""
        self.assertEqual(self.settings.read('owner', 'owner_model')['settings']['owner_model']['enabled']['value'], 'on')
        pause = self.draft('owner_model', 'enabled', 'off')
        self.assertTrue(self.service.owner_model.settings()['enabled'], 'a draft changes nothing')
        self.settings.confirm('owner', 'http', pause['draft_id'], pause['digest'])
        self.assertFalse(self.service.owner_model.settings()['enabled'])
        for value in ('-1', '201', '1.5', '열', '２０'):
            with self.subTest(value=value), self.assertRaisesRegex(SettingsError, '0~200'):
                self.draft('owner_model', 'daily_calls', value)
        cap = self.draft('owner_model', 'daily_calls', 5)
        self.assertEqual((cap['after'], cap['summary']), ('5', '알아 두기 하루 판단 횟수: 20회 → 5회'))
        self.settings.confirm('owner', 'http', cap['draft_id'], cap['digest'])
        self.assertEqual(self.service.owner_model.settings()['daily_calls'], 5)

    def test_judgment_ai_mode_and_model(self):
        draft = self.draft('judgment_ai', 'mode', 'off')
        self.assertEqual(self.service.decision_routes.mode(), 'follow_main')
        self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(self.service.decision_routes.mode(), 'off')
        # An owner-chosen direct route: the model is one of its listed models.
        self.store.secret('decision_model_key', 'decision-owner-key-value-0003')
        self.store.put('decision_route', {'transport': 'direct_api', 'provider': 'openai',
                                          'requested_model': 'gpt-4o-mini', 'model_policy': 'explicit'})
        with self.assertRaisesRegex(SettingsError, '다음 중 하나'):
            self.draft('judgment_ai', 'model', 'gpt-imaginary')
        qualified = []
        self.service.decision_routes._first_qualified = lambda candidates, make, policy=None: (
            qualified.append(list(candidates)) or candidates[0],
            {'suite_version': 'test', 'score': 1.0, 'qualified': True}, [{'observed_model': candidates[0]}])
        model = self.draft('judgment_ai', 'model', 'gpt-6-luna')
        self.assertEqual(qualified, [], 'a draft runs no qualification')
        self.settings.confirm('owner', 'http', model['draft_id'], model['digest'])
        self.assertEqual(qualified, [['gpt-6-luna']])
        self.assertEqual(self.service.decision_routes.active()['requested_model'], 'gpt-6-luna')

    def test_main_ai_route_and_model_only_among_connected_checked_routes(self):
        self.connect_two_api_routes()
        with self.assertRaisesRegex(SettingsError, '다음 중 하나'):
            self.draft('main_ai', 'route', 'anthropic')  # no key, never checked
        with self.assertRaisesRegex(SettingsError, '다음 중 하나'):
            self.draft('main_ai', 'route', 'codex')
        with self.assertRaisesRegex(SettingsError, '이미'):
            self.draft('main_ai', 'route', 'openrouter')
        probes = len(self.urls)
        draft = self.draft('main_ai', 'route', 'openai')
        self.assertIn('api.openai.com', draft['note'], 'a destination change says where Work goes')
        self.assertEqual((self.service.main_ai.current(), len(self.urls)), ('openrouter', probes), 'nothing probed or switched')
        self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(self.service.main_ai.current(), 'openai')
        with self.assertRaisesRegex(SettingsError, '다음 중 하나'):
            self.draft('main_ai', 'model', 'gpt-imaginary')
        model = self.draft('main_ai', 'model', 'gpt-6-luna')
        self.settings.confirm('owner', 'http', model['draft_id'], model['digest'])
        self.assertEqual(self.store.config('model')['model'], 'gpt-6-luna')

    def test_refusals_are_fail_closed(self):
        self.connect_two_api_routes()
        before = self.store.config('settings_change_drafts', {})
        for category, setting, value, message in (
                ('main_ai', 'api_key', 'x', '대화로 바꿀 수 있는 설정이 아니에요'),
                ('main_ai', 'endpoint', 'https://evil.example', '대화로 바꿀 수 있는 설정이 아니에요'),
                ('secrets', 'route', 'openai', '대화로 바꿀 수 있는 설정이 아니에요'),
                ('main_ai', 'route', 'sk-proj-abcdefghijklmnopqrstuvwxyz0123456789', CREDENTIAL_VALUE_MESSAGE),
                ('main_ai', 'model', OPENAI_KEY, CREDENTIAL_VALUE_MESSAGE),
                ('current_context', 'timezone', TELEGRAM_SECRET, CREDENTIAL_VALUE_MESSAGE),
                ('current_context', 'enabled', 'maybe', '다음 중 하나'),
                ('connections', 'telegram', 'off', '일시 정지하거나 다시 시작하는 기능은 아직 없어요')):
            with self.subTest(setting=setting, value=value[:12]):
                with self.assertRaises(SettingsError) as caught:
                    self.draft(category, setting, value)
                self.assertIn(message, str(caught.exception))
                self.assertNotIn(value if len(value) > 20 else '\0', str(caught.exception))
        self.assertEqual(self.store.config('settings_change_drafts', {}), before)
        self.assertEqual(self.service.main_ai.current(), 'openrouter')


class ToolSurface(_Case):
    def caps(self, **kwargs):
        return Capabilities(self.store, None, {}, '', 'job', lambda *a: None, document_access=False, **kwargs)

    def test_offered_only_when_wired_and_relayed_only_on_trusted_local(self):
        names = lambda caps: {d['function']['name'] for d in caps.definitions()}
        self.assertFalse(SETTINGS_ACTIONS & names(self.caps()))
        self.assertEqual(SETTINGS_ACTIONS & names(self.caps(settings=lambda *a: None)), SETTINGS_ACTIONS)
        self.assertLessEqual(SETTINGS_ACTIONS, set(profile_actions(BOUNDED_PROFILE)))
        for profile in (STRICT_PROFILE, ISOLATED_PROFILE):
            with self.subTest(profile=profile):
                self.assertFalse(SETTINGS_ACTIONS & set(profile_actions(profile)))
                self.assertLessEqual(SETTINGS_ACTIONS, set(route_unavailable(profile)))
        delegated = self.caps(settings=lambda *a: {'applied': True}, delegated=True)
        with self.assertRaisesRegex(Exception, '설정'):
            delegated.execute('settings_change', {'category': 'current_context', 'setting': 'enabled', 'value': 'on'})

    def test_a_proposed_credential_value_is_never_recorded(self):
        args = {'category': 'main_ai', 'setting': 'model', 'value': 'sk-proj-abcdefghijklmnopqrstuvwxyz0123456789'}
        recorded = recorded_arguments('settings_change', args, redact=self.service._redact_known_secrets)
        self.assertNotIn('abcdefghijklmnopqrstuvwxyz', json.dumps(recorded))

    def test_settings_read_tool_output_holds_no_secret(self):
        self.connect_two_api_routes()
        tools = self.service.settings_tools({'id': 'w', 'channel': 'web', 'chat_id': None})
        text = json.dumps(tools('settings_read', {}), ensure_ascii=False)
        for secret in (TELEGRAM_SECRET, OPENAI_KEY, OPENROUTER_KEY):
            self.assertNotIn(secret, text)
        self.assertIn('main_ai', text)


class ConversationConfirmation(_Case):
    def setUp(self):
        super().setUp()
        # #619: these cases cover a draft made before #619, which carries its own 10-minute expiry.
        self.settings.TTL_SECONDS = 600
        self.service.save_model({'provider': 'compatible', 'endpoint': 'https://example.test/v1', 'model': 'test-model', 'api_key': 'k'})
        self.assertTrue(self.service.test_model()['ok'])
        self.applies = []
        original = self.service.set_current_context
        self.service.set_current_context = lambda body: (self.applies.append(dict(body)), original(body))[1]

    def change_turn(self):
        self.script = [{'content': None, 'tool_calls': [call('1', 'settings_change', category='current_context',
                                                             setting='enabled', value='on', reason='현재 맥락을 켜 달라고 하셨습니다.')]},
                       {'content': '현재 맥락 켜기를 확인해 주세요.'}]

    def test_a_web_turn_drafts_and_the_owner_confirms_in_the_conversation(self):
        self.change_turn()
        work = self.store.enqueue('현재 맥락 켜 줘', 'web-1')
        self.assertTrue(self.service.run_one())
        job = self.store.job(work)
        self.assertEqual(job['status'], 'partial', 'drafted, not applied')
        self.assertEqual(self.applies, [])
        self.assertFalse(self.context()['enabled'])
        [draft] = self.settings.pending_for_work(work)
        # #855: no command is ever shown; the compatibility form still confirms when the owner types it.
        self.assertNotIn('/settings', json.dumps(self.store.task_events(work), ensure_ascii=False))
        # The web chat route (``/api/chat``) enqueues the owner's typed message with ``owner_typed``.
        self.assertTrue(self.store.enqueue(f"/settings 확인 {draft['id']}", 'web-2', owner_typed=True))
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.applies, [{'enabled': True}])
        self.assertTrue(self.context()['enabled'])

    def receive(self, text):
        self.update_id += 1
        self.message_id += 1
        self.service.ingest_update({'update_id': self.update_id, 'message': {
            'message_id': self.message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'},
            'text': text, 'date': 1}}, GENERATION)
        work = self.store.jobs()[0]['id']
        self.assertTrue(self.service.run_one())
        return work

    def tap(self, data, message_id, sender=CHAT):
        self.service.ingest_callback({'id': 'cb', 'from': {'id': sender}, 'data': data,
                                      'message': {'message_id': message_id, 'chat': {'id': sender, 'type': 'private'}}},
                                     GENERATION)

    def notification(self, work):
        with self.store.db() as db:
            return dict(db.execute("SELECT * FROM telegram_notifications WHERE job_id=? AND kind='settings_change_proposed'",
                                   (work,)).fetchone())

    def test_telegram_button_applies_exactly_once_and_only_for_the_exact_message(self):
        self.change_turn()
        work = self.receive('현재 맥락 켜 줘')
        self.assertEqual(self.store.job(work)['owner_typed'], 1, 'Telegram text ingress marks the owner-typed message')
        self.service.deliver_one()
        self.assertTrue(self.service.deliver_notification())
        sent = [body for method, body in self.telegram if method == 'sendMessage'][-1]
        self.assertIn('현재 맥락 사용: 꺼짐 → 켜짐', sent['text'])
        self.assertIn('p7s:', json.dumps(sent['reply_markup']))
        self.assertEqual(self.applies, [])
        notification = self.notification(work)
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'] + 1)
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'], sender=CHAT + 1)
        self.assertEqual(self.applies, [], 'another message or chat applies nothing')
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.assertEqual(self.applies, [{'enabled': True}], 'applied exactly once')
        self.assertTrue(self.context()['enabled'])
        edits = [body for method, body in self.telegram if method == 'editMessageText']
        self.assertIn('바꿨어요', edits[0]['text'])
        self.assertEqual(edits[-1]['text'], '이미 적용했어요.', 'a repeated tap shows the settled state, not an error')

    def test_a_tap_after_the_draft_timed_out_still_applies_the_exact_shown_change(self):
        self.change_turn()
        work = self.receive('현재 맥락 켜 줘')
        self.service.deliver_one()
        self.service.deliver_notification()
        notification = self.notification(work)
        self.clock[0] += self.settings.TTL_SECONDS + 1
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.assertEqual(self.applies, [{'enabled': True}], 'the tap approved the exact effect the message showed')
        self.assertTrue(self.context()['enabled'])
        answers = [body['text'] for method, body in self.telegram if method == 'answerCallbackQuery']
        self.assertNotIn('처리할 수 있는 요청이 아닙니다.', answers)
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.assertEqual(self.applies, [{'enabled': True}], 'still exactly once')
        edited = [body for method, body in self.telegram if method == 'editMessageText'][-1]
        self.assertEqual(edited['text'], '이미 적용했어요.', 'the message shows what became of it')

    def test_expired_telegram_apply_refuses_a_changed_draft_set(self):
        self.change_turn()
        work = self.receive('현재 맥락 켜 줘')
        self.service.deliver_one()
        self.assertTrue(self.service.deliver_notification())
        notice = self.notification(work)
        self.clock[0] += self.settings.TTL_SECONDS + 1
        job = self.store.job(work)
        newer = self.settings.propose(self.service.settings_owner(job), job['channel'],
                                      'current_context', 'timezone', 'Asia/Tokyo', work_id=work)
        self.tap(f"p7s:{notice['id']}:confirm", notice['message_id'])
        self.assertEqual(self.applies, [])
        self.assertEqual([row['id'] for row in self.settings.pending_for_work(work)], [newer['draft_id']])

    def test_a_timed_out_tap_does_not_apply_when_the_setting_moved_since(self):
        draft = self.settings.propose('owner', 'http', 'current_context', 'timezone', 'Asia/Seoul')
        self.service.set_current_context({'timezone': 'Europe/Paris'})   # another control moved it after the message
        self.clock[0] += self.settings.TTL_SECONDS + 1
        rows = self.settings.pending_or_renewable('owner', 'http')
        self.assertEqual([row['id'] for row in rows], [draft['draft_id']])
        result = self.settings.settle_pending('owner', 'http', rows, True)
        self.assertIn('설정이 바뀌었', result['response'])
        self.assertEqual(self.context()['timezone'], 'Europe/Paris', 'the approval covered the value the owner saw, not this one')

    def test_a_cancel_after_the_draft_timed_out_changes_nothing_and_says_so(self):
        self.change_turn()
        work = self.receive('현재 맥락 켜 줘')
        self.service.deliver_one()
        self.service.deliver_notification()
        notification = self.notification(work)
        self.clock[0] += self.settings.TTL_SECONDS + 1
        self.tap(f"p7s:{notification['id']}:cancel", notification['message_id'])
        self.assertEqual(self.applies, [])
        answers = [body['text'] for method, body in self.telegram if method == 'answerCallbackQuery']
        self.assertEqual(answers[-1], '바꾸지 않은 상태예요.')

    def test_a_stale_digest_or_a_cancel_applies_nothing(self):
        self.change_turn()
        work = self.receive('현재 맥락 켜 줘')
        self.service.deliver_one()
        self.service.deliver_notification()
        notification = self.notification(work)
        with self.store.db() as db:
            db.execute('UPDATE telegram_notifications SET fingerprint=? WHERE id=?', ('0' * 64, notification['id']))
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.assertEqual(self.applies, [])
        with self.store.db() as db:
            db.execute('UPDATE telegram_notifications SET fingerprint=? WHERE id=?', (notification['fingerprint'], notification['id']))
        self.tap(f"p7s:{notification['id']}:cancel", notification['message_id'])
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.assertEqual(self.applies, [])
        self.assertFalse(self.context()['enabled'])
        [row] = [row for row in self.store.config('settings_change_drafts').values() if row.get('work_id') == work]
        self.assertEqual(row['state'], 'canceled')


class ReviewRemediation(ConversationConfirmation):
    """#814 review: P1 owner-typed confirmation, P2 receipts/scrub/off-thread apply, P3 hardening."""

    def web_draft(self, reason='현재 맥락을 켜 달라고 하셨습니다.'):
        self.script = [{'content': None, 'tool_calls': [call('1', 'settings_change', category='current_context',
                                                             setting='enabled', value='on', reason=reason)]},
                       {'content': '확인해 주세요.'}]
        work = self.store.enqueue('현재 맥락 켜 줘', 'web-1', owner_typed=True)
        self.assertTrue(self.service.run_one())
        [draft] = self.settings.pending_for_work(work)
        return work, draft

    def test_p1_a_model_authored_preparation_cannot_confirm_or_cancel(self):
        """The reviewer's scenario: a preparation whose goal is the confirm command."""
        work, draft = self.web_draft()
        for command in (f"/settings 확인 {draft['id']}", f"/settings 취소 {draft['id']}"):
            with self.subTest(command=command):
                now = self.service.preparations.clock()
                self.service.preparations.create(kind=prep.KIND_PREPARE, goal=command, due_at=now - 1, timezone='UTC',
                                                 recurrence=None, channel=prep.CHANNEL_WEB, created_from=work,
                                                 state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_REQUEST,
                                                 window=None, delivery_mode=None)
                self.assertTrue(self.service.run_due_preparation())
                self.assertTrue(self.service.run_one())
                ran = self.store.jobs()[0]
                self.assertIsNone(ran['owner_typed'])
                self.assertIn(NOT_OWNER_TYPED_MESSAGE, str(ran['response']) + str(ran['error']))
        self.assertEqual(self.applies, [])
        self.assertFalse(self.context()['enabled'])
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'awaiting-confirmation')
        # Any other Still-enqueued message (no owner_typed) is refused the same way.
        self.store.enqueue(f"/settings 확인 {draft['id']}", 'agentos-internal')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.applies, [])

    def test_p1_the_web_chat_route_marks_the_owner_typed_message(self):
        from http.cookiejar import CookieJar
        from http.server import ThreadingHTTPServer
        from urllib.request import HTTPCookieProcessor, Request, build_opener
        from personal_agent.quickstart import make_handler
        self.store.claim(self.store.bootstrap.read_text(), 'long-password-test')
        server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.service))
        thread = threading.Thread(target=server.serve_forever); thread.start()
        client = build_opener(HTTPCookieProcessor(CookieJar())); base = 'http://127.0.0.1:' + str(server.server_port)
        def post(path, body):
            with client.open(Request(base + path, data=json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json'}), timeout=3) as response:
                return json.load(response)
        try:
            post('/api/login', {'password': 'long-password-test'})
            work = post('/api/chat', {'message': '/settings 확인 abc', 'request_key': 'web-typed'})['id']
        finally:
            server.shutdown(); thread.join(); server.server_close()
        self.assertEqual(self.store.job(work)['owner_typed'], 1)

    def test_p2_1_follow_main_is_requested_not_applied(self):
        self.service.main_ai.save_key({'provider': 'openai', 'key': OPENAI_KEY})
        self.service.activate_main_ai({'route': 'openai'})
        off = self.draft('judgment_ai', 'mode', 'off')
        self.assertEqual(self.settings.confirm('owner', 'http', off['draft_id'], off['digest'])['state'], 'applied')
        follow = self.draft('judgment_ai', 'mode', 'follow_main')
        result = self.settings.confirm('owner', 'http', follow['draft_id'], follow['digest'])
        self.assertEqual((result['state'], result['response']), ('requested', FOLLOW_REQUESTED_MESSAGE))
        self.assertNotIn('바꿨어요', result['response'])
        self.assertEqual(self.store.config('settings_change_drafts')[follow['draft_id']]['state'], 'requested')
        self.assertEqual(self.store.config('settings_audit')[-1]['terminal'], 'requested')
        self.assertIsNotNone(self.service.decision_routes.qualification('openai'), 'only a qualification was queued')

    def test_p2_2_reason_is_scrubbed_where_arguments_are_recorded(self):
        work, _draft = self.web_draft(reason=f'토큰 {TELEGRAM_SECRET} 로 바꿔 달라고 하셨습니다.')
        recorded = recorded_arguments('settings_change', {'value': 'on', 'reason': f'x {TELEGRAM_SECRET}'},
                                      redact=self.service._redact_known_secrets)
        self.assertNotIn(TELEGRAM_SECRET, json.dumps(recorded))
        with self.store.db() as db:
            details = [row['detail'] for row in db.execute('SELECT detail FROM tool_events WHERE job_id=?', (work,))]
        self.assertTrue(any('settings_change' in str(detail) for detail in details))
        self.assertNotIn(TELEGRAM_SECRET, json.dumps(details))

    def slow_openai_probe(self):
        """The OpenAI probe waits until released, as a slow provider check would."""
        started, release, original = threading.Event(), threading.Event(), self._model
        def model(url, body, headers=None, timeout=60):
            if 'api.openai.com' in url:
                started.set(); release.wait(5)
            return original(url, body, headers, timeout)
        self.service.adapter.transport = model
        return started, release

    def test_p2_3_a_slow_setter_runs_off_the_callers_thread_single_flight(self):
        self.service.main_ai.save_key({'provider': 'openai', 'key': OPENAI_KEY})
        self.service.activate_main_ai({'route': 'openai'})
        self.service.main_ai.save_key({'provider': 'openrouter', 'key': OPENROUTER_KEY})
        self.service.activate_main_ai({'route': 'openrouter'})
        started, release = self.slow_openai_probe()
        told = []
        route = self.draft('main_ai', 'route', 'openai')
        result = self.settings.confirm('owner', 'http', route['draft_id'], route['digest'], notify=told.append)
        self.assertEqual(result['state'], 'applying', 'answered before the probe finished')
        self.assertTrue(started.wait(5))
        self.assertEqual(self.service.main_ai.current(), 'openrouter')
        timezone = self.draft('current_context', 'timezone', 'Asia/Seoul')
        self.settings.confirm('owner', 'http', timezone['draft_id'], timezone['digest'], notify=told.append)
        self.assertEqual(self.context()['timezone'], 'Asia/Seoul', 'a fast setter is not held behind a slow one')
        release.set(); self.settings.thread.join(5)
        self.assertEqual(self.service.main_ai.current(), 'openai')
        self.assertEqual(len(told), 1)
        self.assertIn('바꿨어요', told[0])
        self.assertEqual(self.store.config('settings_change_drafts')[route['draft_id']]['state'], 'applied')

    def two_api_routes_and_a_direct_judgment_route(self):
        self.service.main_ai.save_key({'provider': 'openai', 'key': OPENAI_KEY})
        self.service.activate_main_ai({'route': 'openai'})
        self.service.main_ai.save_key({'provider': 'openrouter', 'key': OPENROUTER_KEY})
        self.service.activate_main_ai({'route': 'openrouter'})
        self.store.secret('decision_model_key', 'decision-owner-key-value-0003')
        self.store.put('decision_route', {'transport': 'direct_api', 'provider': 'openai',
                                          'requested_model': 'gpt-4o-mini', 'model_policy': 'explicit'})
        self.service.decision_routes._first_qualified = lambda candidates, make, policy=None: (
            candidates[0], {'suite_version': 'test', 'score': 1.0, 'qualified': True}, [{'observed_model': candidates[0]}])

    def telegram_drafts(self, *changes):
        self.script = [{'content': '알겠습니다.'}]
        work = self.receive('설정 바꿔 줘')
        job = self.store.job(work)
        owner = self.service.settings_owner(job)
        drafts = []
        for category, setting, value in changes:
            drafts.append(self.settings.propose(owner, job['channel'], category, setting, value, work_id=work))
            self.clock[0] += 1
        self.service.queue_settings_confirmation(job)
        self.service.deliver_one()
        self.assertTrue(self.service.deliver_notification())
        return work, drafts

    def test_p2_3_one_tap_queues_two_slow_drafts_in_order(self):
        """Re-review P2: both slow drafts of one tap apply, one after another, each told once."""
        self.two_api_routes_and_a_direct_judgment_route()
        work, (route, model) = self.telegram_drafts(('main_ai', 'route', 'openai'), ('judgment_ai', 'model', 'gpt-6-luna'))
        notification = self.notification(work)
        started, release = self.slow_openai_probe()
        self.telegram.clear()
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.assertTrue(started.wait(5))
        edited = [body['text'] for method, body in self.telegram if method == 'editMessageText'][-1]
        self.assertEqual(edited.count('확인하고 있어요'), 2, 'both drafts are queued, neither is refused')
        release.set(); self.settings.thread.join(10)
        drafts = self.store.config('settings_change_drafts')
        self.assertEqual((drafts[route['draft_id']]['state'], drafts[model['draft_id']]['state']), ('applied', 'applied'))
        self.assertEqual(self.service.main_ai.current(), 'openai')
        self.assertEqual(self.service.decision_routes.active()['requested_model'], 'gpt-6-luna')
        told = [body['text'] for method, body in self.telegram if method == 'sendMessage']
        self.assertEqual(len(told), 2)
        self.assertIn('기본 AI', told[0]); self.assertIn('판단 AI', told[1])

    def test_p2_3_a_queued_draft_rechecks_its_own_before(self):
        """The reviewer's reproduction: two drafts with the same ``before``; the second is refused as stale."""
        self.two_api_routes_and_a_direct_judgment_route()
        work, (first, second) = self.telegram_drafts(('main_ai', 'route', 'openai'), ('main_ai', 'route', 'openai'))
        notification = self.notification(work)
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.settings.thread.join(10)
        drafts = self.store.config('settings_change_drafts')
        self.assertEqual((drafts[first['draft_id']]['state'], drafts[second['draft_id']]['state']), ('applied', 'failed'))
        told = [body['text'] for method, body in self.telegram if method == 'sendMessage'][-2:]
        self.assertIn('바꿨어요', told[0]); self.assertIn('바뀌었', told[1])
        self.assertEqual(self.settings.pending_for_work(work), [], 'nothing is left awaiting a consumed message')

    def test_p3_a_worker_that_cannot_start_fails_its_draft_and_releases_everything(self):
        from personal_agent import settings_orchestrator as orchestrator
        self.two_api_routes_and_a_direct_judgment_route()
        route = self.draft('main_ai', 'route', 'openai')
        class Refused(threading.Thread):
            def start(self):raise RuntimeError('cannot start thread')
        real = orchestrator.threading.Thread
        orchestrator.threading.Thread = Refused
        try:
            with self.assertRaisesRegex(SettingsError, '시작하지 못했어요'):
                self.settings.confirm('owner', 'http', route['draft_id'], route['digest'], notify=lambda text: None)
        finally:
            orchestrator.threading.Thread = real
        self.assertEqual(self.store.config('settings_change_drafts')[route['draft_id']]['state'], 'failed')
        self.assertEqual(self.settings._in_flight, set())
        again = self.draft('main_ai', 'route', 'openai')
        self.settings.confirm('owner', 'http', again['draft_id'], again['digest'], notify=lambda text: None)
        self.settings.thread.join(10)
        self.assertEqual(self.service.main_ai.current(), 'openai', 'the worker slot was released')

    def test_p3_the_retired_control_branch_settles_its_draft_under_the_lock(self):
        from test_settings_orchestrator import legacy_draft
        self.store.put('settings_change_drafts', {'legacy-draft': legacy_draft()})
        held = []
        original = self.settings._settle
        self.settings._settle = lambda *args, **kwargs: (held.append(self.settings._confirming._is_owned()), original(*args, **kwargs))[1]
        with self.assertRaises(SettingsError):
            self.settings.confirm('owner', 'http', 'legacy-draft', 'legacy-digest')
        self.assertEqual(held, [True])
        self.assertEqual(self.store.config('settings_change_drafts')['legacy-draft']['state'], 'failed')

    def test_p2_3_the_telegram_tap_is_answered_before_a_slow_apply(self):
        self.service.main_ai.save_key({'provider': 'openai', 'key': OPENAI_KEY})
        self.service.activate_main_ai({'route': 'openai'})
        self.service.main_ai.save_key({'provider': 'openrouter', 'key': OPENROUTER_KEY})
        self.service.activate_main_ai({'route': 'openrouter'})
        self.script = [{'content': '알겠습니다.'}]
        work = self.receive('기본 AI를 OpenAI로 바꿔 줘')
        job = self.store.job(work)
        self.settings.propose(self.service.settings_owner(job), job['channel'], 'main_ai', 'route', 'openai', work_id=work)
        self.service.queue_settings_confirmation(job)
        self.service.deliver_one()
        self.assertTrue(self.service.deliver_notification())
        notification = self.notification(work)
        started, release = self.slow_openai_probe()
        self.telegram.clear()
        self.tap(f"p7s:{notification['id']}:confirm", notification['message_id'])
        self.assertTrue(started.wait(5))
        methods = [method for method, _body in self.telegram]
        self.assertEqual(methods[:2], ['answerCallbackQuery', 'editMessageText'], 'the tap is answered at once')
        self.assertIn('확인하고 있어요', self.telegram[1][1]['text'])
        release.set(); self.settings.thread.join(5)
        self.assertEqual(self.service.main_ai.current(), 'openai')
        followup = [body for method, body in self.telegram if method == 'sendMessage']
        self.assertEqual(len(followup), 1)
        self.assertIn('바꿨어요', followup[0]['text'])

    def test_a_draft_cut_off_mid_apply_by_a_restart_is_in_doubt_not_failed(self):
        """Codex P2 (restart): the setter may or may not have committed; the owner is told to check."""
        draft = self.draft('current_context', 'timezone', 'Asia/Seoul')
        rows = self.store.config('settings_change_drafts')
        rows[draft['draft_id']].update(state='applying', applying_at=self.clock[0])
        self.store.put('settings_change_drafts', rows)
        # A restart: a new service over the same store starts with nothing in flight.
        restarted = AgentService(self.store, ModelAdapter(self._model), self._telegram)
        restarted.settings_orchestrator.now = lambda: self.clock[0]
        restarted.settings_orchestrator.reconcile()
        row = self.store.config('settings_change_drafts')[draft['draft_id']]
        self.assertEqual(row['state'], 'unknown')
        audit = self.store.config('settings_audit')[-1]
        self.assertEqual((audit['terminal'], audit['error_class']), ('unknown', 'interrupted'))
        read = restarted.settings_orchestrator.read('owner')
        self.assertIn('현재 값을 확인', read['response'])
        self.assertIn('시간대', read['response'])
        with self.assertRaisesRegex(SettingsError, '확인하지 못했어요'):
            restarted.settings_orchestrator.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(self.context()['timezone'], '', 'an in-doubt draft is never re-applied')

    def test_an_in_process_apply_is_not_mistaken_for_an_interrupted_one(self):
        started, release = threading.Event(), threading.Event()
        original = self.service.set_current_context
        def slow(body):
            started.set(); release.wait(5); return original(body)
        self.service.set_current_context = slow
        draft = self.draft('current_context', 'enabled', 'on')
        worker = threading.Thread(target=self.settings.confirm, args=('owner', 'http', draft['draft_id'], draft['digest']))
        worker.start()
        self.assertTrue(started.wait(5))
        self.settings.read('owner')
        self.assertEqual(self.store.config('settings_change_drafts')[draft['draft_id']]['state'], 'applying')
        release.set(); worker.join(5)
        self.assertEqual(self.store.config('settings_change_drafts')[draft['draft_id']]['state'], 'applied')

    def test_concurrent_confirms_of_one_setting_are_compare_and_apply(self):
        """Codex P2: two drafts with the same ``before``; the second is refused as stale, never applied."""
        first = self.draft('current_context', 'timezone', 'Asia/Seoul')
        second = self.draft('current_context', 'timezone', 'Europe/Paris')
        self.assertEqual(first['before'], second['before'])
        entered, release = threading.Event(), threading.Event()
        original = self.service.set_current_context
        def slow(body):
            entered.set(); release.wait(5); return original(body)
        self.service.set_current_context = slow
        outcomes = {}
        def confirm(draft):
            try:outcomes[draft['draft_id']] = self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])['state']
            except SettingsError as exc:outcomes[draft['draft_id']] = str(exc)
        one = threading.Thread(target=confirm, args=(first,)); one.start()
        self.assertTrue(entered.wait(5))
        two = threading.Thread(target=confirm, args=(second,)); two.start()
        two.join(0.3)
        self.assertTrue(two.is_alive(), 'the second compare-and-apply waits for the first')
        release.set(); one.join(5); two.join(5)
        self.assertEqual(outcomes[first['draft_id']], 'applied')
        self.assertIn('바뀌었', outcomes[second['draft_id']])
        self.assertEqual(self.context()['timezone'], 'Asia/Seoul')
        states = {key: row['state'] for key, row in self.store.config('settings_change_drafts').items()}
        self.assertEqual((states[first['draft_id']], states[second['draft_id']]), ('applied', 'superseded'))

    def test_the_off_thread_apply_holds_the_category_lock_until_it_commits(self):
        self.service.main_ai.save_key({'provider': 'openai', 'key': OPENAI_KEY})
        self.service.activate_main_ai({'route': 'openai'})
        self.service.main_ai.save_key({'provider': 'openrouter', 'key': OPENROUTER_KEY})
        self.service.activate_main_ai({'route': 'openrouter'})
        started, release = self.slow_openai_probe()
        route = self.draft('main_ai', 'route', 'openai')
        again = self.draft('main_ai', 'route', 'openai')
        self.settings.confirm('owner', 'http', route['draft_id'], route['digest'], notify=lambda text: None)
        self.assertTrue(started.wait(5))
        waiter = {}
        def confirm_second():
            try:waiter['state'] = self.settings.confirm('owner', 'http', again['draft_id'], again['digest'])['state']
            except SettingsError as exc:waiter['state'] = str(exc)
        second = threading.Thread(target=confirm_second); second.start()
        second.join(0.3)
        self.assertTrue(second.is_alive())
        release.set(); self.settings.thread.join(5); second.join(10)
        self.assertEqual(self.service.main_ai.current(), 'openai')
        self.assertIn('바뀌었', waiter['state'], 'refused as stale after the first committed')

    def test_p3_non_string_fields_are_settings_errors(self):
        for intent in ({'category': ['main_ai'], 'setting': 'route', 'value': 'openai'},
                       {'category': 'main_ai', 'setting': {'x': 1}, 'value': 'openai'},
                       {'category': 'current_context', 'setting': 'timezone', 'value': ['Asia/Seoul']},
                       {'category': 'current_context', 'setting': 'timezone', 'value': 'Asia/Seoul', 'reason': 7}):
            with self.subTest(intent=intent), self.assertRaises(SettingsError):
                self.settings.draft('owner', 'http', intent)
        with self.assertRaises(ValueError):
            self.service.conversation_settings_request({'operation': 'draft', 'intent': {'category': 1, 'setting': 2, 'value': 3}})

    def test_p3_timezone_is_stored_in_its_canonical_spelling(self):
        self.assertEqual(canonical_timezone('asia/seoul'), 'Asia/Seoul')
        draft = self.draft('current_context', 'timezone', 'asia/SEOUL')
        self.assertEqual(draft['after'], 'Asia/Seoul')
        self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(self.context()['timezone'], 'Asia/Seoul')

    def test_p3_concurrent_drafts_and_settles_lose_nothing(self):
        drafts = [self.draft('current_context', 'timezone', zone) for zone in ('Asia/Seoul', 'Europe/Paris')]
        errors = []
        def propose(index):
            try:self.draft('current_context', 'timezone', 'America/New_York' if index % 2 else 'Asia/Tokyo')
            except Exception as exc:errors.append(exc)
        def cancel(draft):
            try:self.settings.cancel('owner', 'http', draft['draft_id'])
            except Exception as exc:errors.append(exc)
        threads = [threading.Thread(target=propose, args=(i,)) for i in range(20)]
        threads += [threading.Thread(target=cancel, args=(draft,)) for draft in drafts]
        for thread in threads:thread.start()
        for thread in threads:thread.join(5)
        self.assertEqual(errors, [])
        rows = self.store.config('settings_change_drafts')
        self.assertEqual(len(rows), 22)
        self.assertEqual([rows[d['draft_id']]['state'] for d in drafts], ['canceled', 'canceled'])


if __name__ == '__main__':
    unittest.main()


class TypedConfirmation(ReviewRemediation):
    """OWNER-SETTINGS-02 (#855), OWNER-ACT-01 (#172): a typed message answers the pending draft; no command is shown.

    The one owner-act judgment is replaced by a fixed answer (``judge``);
    everything else - the open-item collector, the store, ``run_one``, the
    orchestrator's confirm path with digest/TTL/audit, the web route - runs
    unchanged.
    """

    def judge(self, answer='approve', pick=lambda items: items[0]['id'], during=None):
        """Patch the owner-act judgment: ``answer`` for the item ``pick`` names (None: unavailable)."""
        def owner_act(act, items, target='', work_id=None, exchange=''):
            if during:
                during()
            if answer is None:
                return None
            return {'item': pick(items) if answer in ('approve', 'decline') else 'none', 'answer': answer, 'rest': ''}
        return self.enterContext(mock.patch.object(self.service.decision_judge, 'owner_act_answer',
                                                   side_effect=owner_act))

    def owner_turn(self, text, owner_typed=True, reply='알겠습니다.'):
        self.script = [{'content': reply}] * 4
        work = self.store.enqueue(text, 'web-next-' + str(len(self.store.jobs())), owner_typed=owner_typed)
        self.assertTrue(self.service.run_one())
        return self.store.job(work)

    def test_a_typed_yes_applies_through_the_confirm_path(self):
        work, draft = self.web_draft()
        judged = self.judge('approve')
        job = self.owner_turn('응, 그렇게 바꿔')
        self.assertEqual(self.applies, [{'enabled': True}])
        self.assertTrue(self.context()['enabled'])
        self.assertIn('바꿨어요', job['response'])
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'applied')
        [(message, items, *_rest)] = [call.args for call in judged.call_args_list]
        self.assertEqual(message, '응, 그렇게 바꿔')
        self.assertEqual([item['kind'] for item in items], ['settings-drafts'])
        self.assertIn('현재 맥락 사용', items[0]['shown_text'])
        self.assertEqual(self.store.config('settings_audit')[-1]['terminal'], 'applied')

    def second_pending_work(self, owner_typed=True):
        work = self.store.enqueue('시간대 바꿔 줘', 'second-settings', owner_typed=owner_typed)
        job = self.store.job(work)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (work,))
        draft = self.settings.propose(self.service.settings_owner(job), job['channel'], 'current_context',
                                      'timezone', 'Asia/Tokyo', work_id=work)
        return work, draft

    def test_typed_yes_settles_only_the_item_the_judgment_names(self):
        # #172: each Work's drafts are one item; a yes settles the one named, never every wait at once.
        # #1240: both are open to this yes - the owner's previous Work's draft, and one a Work the owner
        # did not type showed since (on the settings clock, after the owner spoke).
        self.clock[0] = time.time()
        work, first = self.web_draft()
        self.clock[0] = time.time()
        _other, second = self.second_pending_work(owner_typed=False)
        judged = self.judge('approve', pick=lambda items: next(item['id'] for item in items
                                                                if '현재 맥락 사용' in item['shown_text']))
        self.owner_turn('응, 그렇게 바꿔')
        self.assertEqual(len(judged.call_args.args[1]), 2, 'both waits were shown to the one judgment')
        self.assertEqual(self.settings._drafts()[first['id']]['state'], 'applied')
        self.assertEqual(self.settings._drafts()[second['draft_id']]['state'], 'awaiting-confirmation')

    def test_an_act_judged_to_answer_no_one_item_settles_nothing(self):
        _work, first = self.web_draft()
        _other, second = self.second_pending_work()
        for answer in ('unrelated', 'change', None):
            with self.subTest(answer=answer):
                self.judge(answer)
                self.owner_turn('응')
                self.assertEqual(self.settings._drafts()[first['id']]['state'], 'awaiting-confirmation')
                self.assertEqual(self.settings._drafts()[second['draft_id']]['state'], 'awaiting-confirmation')
        self.assertEqual(self.applies, [])

    def test_an_approve_naming_an_item_that_is_not_open_settles_nothing(self):
        _work, first = self.web_draft()
        self.judge('approve', pick=lambda items: 'item-9')
        self.owner_turn('응')
        self.assertEqual(self.applies, [])
        self.assertEqual(self.settings._drafts()[first['id']]['state'], 'awaiting-confirmation')

    def test_pending_changes_are_available_as_owner_scoped_context(self):
        work, first = self.web_draft()
        owner = self.service.settings_owner(self.store.job(work))
        result = self.settings.work_tools(owner, 'web', work)('settings_read', {'category': 'current_context'})
        self.assertEqual(result['pending_changes'][0]['id'], first['id'])
        self.assertNotIn('digest', result['pending_changes'][0])
        self.assertEqual(self.settings.read('other-owner', 'current_context')['pending_changes'], [])

    def test_model_context_includes_renewable_changes_until_grace_ends(self):
        work, first = self.web_draft()
        owner = self.service.settings_owner(self.store.job(work))
        read = self.settings.work_tools(owner, 'web', work)
        self.clock[0] += self.settings.TTL_SECONDS + 1
        pending = read('settings_read', {})['pending_changes']
        self.assertEqual([row['id'] for row in pending], [first['id']])
        self.assertTrue(pending[0]['renewable'])
        self.assertNotIn('digest', pending[0])
        self.clock[0] += self.settings.RENEW_GRACE_SECONDS
        self.assertEqual(read('settings_read', {})['pending_changes'], [])

    def test_expired_decline_snapshot_cannot_overwrite_concurrent_apply(self):
        work, first = self.web_draft()
        owner = self.service.settings_owner(self.store.job(work))
        self.clock[0] += self.settings.TTL_SECONDS + 1
        offered = self.settings.pending_or_renewable(owner, 'web', work)
        self.settings.settle_pending(owner, 'web', offered, True)
        self.assertEqual(len(self.applies), 1)
        result = self.settings.settle_pending(owner, 'web', offered, False)
        self.assertEqual(result['state'], 'failed')
        self.assertNotIn('아무것도 바꾸지 않았어요', result['response'])
        self.assertEqual(self.settings._drafts()[first['id']]['state'], 'renewed')

    def test_cancellation_during_judgment_cannot_renew_an_expired_snapshot(self):
        work, first = self.web_draft()
        owner = self.service.settings_owner(self.store.job(work))
        self.clock[0] += self.settings.TTL_SECONDS + 1
        self.judge('approve', during=lambda: self.settings.cancel(owner, 'web', first['id']))
        self.owner_turn('응')
        self.assertEqual(self.applies, [])
        self.assertEqual(self.settings._drafts()[first['id']]['state'], 'canceled')

    def test_a_draft_added_during_judgment_is_not_implicitly_approved(self):
        _work, first = self.web_draft()
        inserted = []
        self.judge('approve', during=lambda: inserted.append(self.second_pending_work()[1]))
        self.owner_turn('응')
        self.assertEqual(self.settings._drafts()[first['id']]['state'], 'applied')
        self.assertEqual(self.settings._drafts()[inserted[0]['draft_id']]['state'], 'awaiting-confirmation')

    def test_a_message_agentos_ran_never_confirms_even_when_judged_a_yes(self):
        work, draft = self.web_draft()
        judged = self.judge('approve')
        self.owner_turn('응, 그렇게 바꿔', owner_typed=False)
        judged.assert_not_called()
        self.assertEqual(self.applies, [])
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'awaiting-confirmation')

    def test_a_typed_no_cancels(self):
        work, draft = self.web_draft()
        self.judge('decline')
        job = self.owner_turn('아니')
        self.assertEqual(self.applies, [])
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'canceled')
        self.assertIn('취소했어요', job['response'])

    def test_an_unrelated_or_unjudged_message_leaves_the_draft_pending_and_is_a_normal_turn(self):
        work, draft = self.web_draft()
        for answer in ('unrelated', None):
            with self.subTest(answer=answer):
                self.judge(answer)
                job = self.owner_turn('오늘 저녁 뭐 먹을까', reply='김치찌개 어떠세요.')
                self.assertEqual(job['status'], 'succeeded')
                self.assertIn('김치찌개', job['response'])
        self.assertEqual(self.applies, [])
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'awaiting-confirmation')
        self.assertEqual(self.settings.pending_for_work(work), [dict(self.settings.pending_for_work(work)[0])])

    def test_a_still_focused_expired_draft_can_be_confirmed_once(self):
        _work, draft = self.web_draft()
        self.clock[0] += self.settings.TTL_SECONDS + 1
        judged = self.judge('approve')
        job = self.owner_turn('응')
        judged.assert_called()
        self.assertEqual(self.applies, [{'enabled': True}])
        self.assertNotIn('만료', job['response'])
        self.assertEqual(self.settings._drafts()[draft['id']]['state'], 'renewed')

    def test_the_web_button_after_the_time_ran_out_applies_the_shown_change(self):
        work, draft = self.web_draft()
        digest = self.service.task_progress(work)['selected']['settings_drafts_digest']
        self.clock[0] += self.settings.TTL_SECONDS + 1
        result = self.service.work_settings_draft(work, {'action': 'confirm', 'digest': digest})
        self.assertEqual(self.applies, [{'enabled': True}])
        self.assertNotIn('만료', result['response'])
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'renewed')
        with self.assertRaises(ValueError):
            self.service.work_settings_draft(work, {'action': 'confirm'})
        self.assertEqual(self.applies, [{'enabled': True}], 'carried forward exactly once')

    def test_fresh_web_apply_settles_only_the_shown_draft_when_another_expired(self):
        work, expired = self.web_draft()
        self.clock[0] += self.settings.TTL_SECONDS + 1
        job = self.store.job(work)
        owner = self.service.settings_owner(job)
        channel = job['channel']
        current = self.settings.propose(owner, channel, 'current_context', 'timezone', 'Asia/Tokyo',
                                        work_id=work)

        task = self.service.task_progress(work)['selected']
        self.assertEqual([row['id'] for row in task['settings_drafts']], [current['draft_id']])
        self.assertEqual({row['id'] for row in self.settings.pending_or_renewable(owner, channel, work)},
                         {expired['id'], current['draft_id']})
        result = self.service.work_settings_draft(work, {'action': 'confirm', 'digest': task['settings_drafts_digest']})
        self.assertEqual(result['state'], 'applied')
        self.assertEqual(result['drafts'], [current['draft_id']])
        self.assertEqual(self.applies, [{'timezone': 'Asia/Tokyo'}])
        self.assertFalse(self.context()['enabled'])

    def test_no_owner_facing_string_names_a_settings_command(self):
        from personal_agent.agent_runtime import DEFINITIONS, model_facing_text
        [change] = [row['function'] for row in DEFINITIONS if row['function']['name'] == 'settings_change']
        work, draft = self.web_draft()
        tools = self.service.settings_tools(self.store.job(work))
        result = tools('settings_change', {'category': 'current_context', 'setting': 'timezone', 'value': 'America/New_York'})
        texts = [result['next_step'], model_facing_text(change), json.dumps(self.store.task_events(work), ensure_ascii=False),
                 self.settings.confirmation_text(self.settings.pending_for_work(work)), str(self.store.job(work)['response'])]
        for text in texts:
            self.assertNotIn('/settings', text)
        self.assertIn('적용', result['next_step'])

    def test_the_web_turn_offers_the_same_buttons_through_the_work_scoped_route(self):
        from personal_agent.quickstart import make_handler
        work, draft = self.web_draft()
        self.store.claim(self.store.bootstrap.read_text(), 'long-password-test')
        server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(self.service))
        thread = threading.Thread(target=server.serve_forever); thread.start()
        client = build_opener(HTTPCookieProcessor(CookieJar())); base = 'http://127.0.0.1:' + str(server.server_port)
        def request(path, body=None):
            data = None if body is None else json.dumps(body).encode()
            with client.open(Request(base + path, data=data, headers={'Content-Type': 'application/json'} if data else {}),
                             timeout=3) as response:
                return json.load(response)
        try:
            request('/api/login', {'password': 'long-password-test'})
            task = request('/api/tasks/' + work)['selected']
            [shown] = task['settings_drafts']
            self.assertEqual(shown['id'], draft['id'])
            self.assertNotIn('digest', shown)
            self.assertIn('현재 맥락 사용', shown['effect'])
            applied = request('/api/tasks/' + work + '/settings-draft',
                              {'action': 'confirm', 'digest': task['settings_drafts_digest']})
            self.assertEqual(applied['state'], 'applied')
            self.assertEqual(request('/api/tasks/' + work)['selected']['settings_drafts'], [])
        finally:
            server.shutdown(); thread.join(); server.server_close()
        self.assertEqual(self.applies, [{'enabled': True}])
        app = (Path(__file__).resolve().parents[1] / 'src/personal_agent/web/app.js').read_text()
        self.assertIn("/settings-draft'", app)
        self.assertIn('settings_drafts', app)
        self.assertNotIn('/settings 확인', app)

    def test_review_p1_a_typed_no_is_the_drafts_decline_not_a_continuity_cancel(self):
        work, draft = self.web_draft()
        self.judge('decline')
        with mock.patch.object(self.service, 'continuity_relation') as continuity, \
                mock.patch.object(self.service, 'cancel_focused_work') as cancel_work:
            job = self.owner_turn('아니')
        continuity.assert_not_called()
        cancel_work.assert_not_called()
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'canceled')
        self.assertIn('취소했어요', job['response'])

    def test_review_p2_the_web_receipt_outlives_the_buttons(self):
        work, draft = self.web_draft()
        digest = self.service.task_progress(work)['selected']['settings_drafts_digest']
        result = self.service.work_settings_draft(work, {'action': 'confirm', 'digest': digest})
        self.assertEqual(self.service.task_progress(work)['selected']['settings_drafts'], [])
        self.assertIn(result['response'], self.store.job(work)['response'])
        self.assertIn('바꿨어요', self.store.job(work)['response'])

    def test_the_web_cancel_button_and_a_second_press_apply_nothing(self):
        work, draft = self.web_draft()
        self.assertEqual(self.service.work_settings_draft(work, {'action': 'cancel'})['state'], 'canceled')
        with self.assertRaises(ValueError):
            self.service.work_settings_draft(work, {'action': 'confirm'})
        self.assertEqual(self.applies, [])
        self.assertEqual(self.store.config('settings_change_drafts')[draft['id']]['state'], 'canceled')


class PreparationManagementConversation(_Case):
    """Schedule changes use the same digest and owner-typed confirmation as cancel (#575)."""

    def setUp(self):
        super().setUp()
        self.clock[0] = 1_791_979_230.0
        self.service.preparations.clock = lambda: self.clock[0]
        self.row = self.service.preparations.create(kind='prepare', goal='자료 준비', due_at=self.clock[0] + 3600,
                                                   timezone='Asia/Seoul', recurrence='daily', channel='web',
                                                   created_from=None, state=prep.STATE_SCHEDULED)

    def apply(self, operation, value):
        draft = self.settings.propose('owner', 'http', 'preparations', operation, value)
        self.assertTrue(draft['requires_owner_confirmation'])
        with self.assertRaisesRegex(SettingsError, NOT_OWNER_TYPED_MESSAGE):
            self.settings.handle_text('owner', 'http', 'confirm ' + draft['draft_id'], owner_typed=False)
        self.settings.handle_text('owner', 'http', 'confirm ' + draft['draft_id'], owner_typed=True)
        return self.service.preparations.get(self.row['id'])

    def test_pause_resume_edit_and_run_now_are_confirmed_owner_changes(self):
        read = self.settings.read('preparations')['settings']['preparations']
        self.assertEqual(set(read), {'cancel', 'accept', 'pause', 'resume', 'restore', 'edit', 'run_now'})
        draft = self.settings.propose('owner', 'http', 'preparations', 'pause', self.row['id'])
        self.assertEqual(self.service.preparations.get(self.row['id'])['state'], prep.STATE_SCHEDULED)
        self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        read = self.settings.read('preparations')['settings']['preparations']
        self.assertEqual(read['resume']['options'][0]['value'], self.row['id'])
        self.assertEqual(read['cancel']['options'][0]['value'], self.row['id'])
        edit = json.dumps({'id': self.row['id'], 'recurrence': 'weekly'})
        self.assertEqual(self.apply('edit', edit)['state'], prep.STATE_PAUSED)
        self.assertEqual(self.apply('resume', self.row['id'])['state'], prep.STATE_SCHEDULED)
        self.assertEqual(self.apply('pause', self.row['id'])['state'], prep.STATE_PAUSED)
        current = self.apply('run_now', self.row['id'])
        self.assertEqual((current['state'], current['due_at'], current['recurrence']),
                         (prep.STATE_RUNNING, self.row['due_at'], 'weekly'))
        self.assertIsNotNone(current['last_run_job_id'])

    def test_cancelled_reservation_restores_in_one_owner_requested_settings_call(self):
        self.service.cancel_preparation(self.row['id'])
        read = self.settings.read('owner', 'preparations')['settings']['preparations']
        self.assertEqual([item['value'] for item in read['restore']['options']], [self.row['id']])
        self.assertEqual(read['cancel']['options'], [])
        tools = self.settings.work_tools('owner', 'http', None, owner_request=lambda summary: True)
        result = tools('settings_change', {'category': 'preparations', 'setting': 'restore', 'value': self.row['id']})
        self.assertTrue(result['applied'])
        self.assertEqual(self.service.preparations.get(self.row['id'])['state'], prep.STATE_SCHEDULED)
        self.assertIn('복원', result['response'])
        self.assertEqual(result['state'], 'applied')

    def test_restore_draft_is_stale_after_a_different_cancellation(self):
        self.service.cancel_preparation(self.row['id'])
        draft = self.settings.propose('owner', 'http', 'preparations', 'restore', self.row['id'])
        self.service.restore_preparation(self.row['id'])
        self.service.cancel_preparation(self.row['id'])
        with self.assertRaisesRegex(SettingsError, STALE_MESSAGE):
            self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(self.service.preparations.get(self.row['id'])['state'], prep.STATE_CANCELLED)

    def test_an_applied_reservation_operation_says_what_it_did(self):
        """#701: the receipt is the done operation, never the draft's question with "(으)로 바꿨습니다" appended."""
        watch = self.service.preparations.create(
            kind='prepare', goal='주식 현황 알림', due_at=self.clock[0] + 600, timezone='Asia/Seoul', recurrence=None,
            channel='web', created_from=None, state=prep.STATE_PROPOSED, title='국내 주식 현황 알림',
            window=(3600, self.clock[0] + 600 + 6 * 3600, 7))
        until = datetime.fromtimestamp(self.clock[0] + 600 + 7 * 3600, prep.zone('Asia/Seoul')).isoformat()
        receipts = {}
        for operation, value in (('edit', json.dumps({'id': watch['id'], 'until': until, 'max_runs': 8})),
                                 ('accept', watch['id']), ('pause', watch['id']), ('resume', watch['id']),
                                 ('cancel', watch['id'])):
            draft = self.settings.propose('owner', 'http', 'preparations', operation, value)
            receipts[operation] = self.settings.handle_text('owner', 'http', 'confirm ' + draft['draft_id'],
                                                            owner_typed=True)['response']
        edited = self.service.preparations.get(watch['id'])
        self.assertEqual(receipts['edit'], '예약 일정을 바꿨어요: 국내 주식 현황 알림\n  '
                         + prep.schedule_text({**edited, 'state': prep.STATE_PROPOSED}, self.service.home_zone()))
        self.assertEqual(receipts['cancel'], '예약을 취소했어요: 국내 주식 현황 알림')
        for operation, receipt in receipts.items():
            self.assertNotIn('(으)로', receipt, operation)
            self.assertNotIn('할까요', receipt, operation)
            self.assertIn('국내 주식 현황 알림', receipt, operation)

    def test_an_edit_draft_reads_as_the_schedule_now_and_after_never_the_drafts_json(self):
        """The owner confirms a schedule edit by its name and both schedules, not ``{"id": ...}``."""
        watch = self.service.preparations.create(
            kind='prepare', goal='주식 현황 알림', due_at=self.clock[0] + 600, timezone='Asia/Seoul', recurrence=None,
            channel='web', created_from=None, state=prep.STATE_SCHEDULED, title='국내 주식 현황 알림',
            window=(3600, self.clock[0] + 600 + 11 * 3600, 12))
        until = datetime.fromtimestamp(self.clock[0] + 600 + 8 * 3600, prep.zone('Asia/Seoul')).isoformat()
        draft = self.settings.propose('owner', 'http', 'preparations', 'edit',
                                      json.dumps({'id': watch['id'], 'until': until, 'max_runs': 9}))
        text = self.settings.confirmation_text([self.store.config('settings_change_drafts')[draft['draft_id']]])
        edited = {**watch, **prep.Preparations.edit_values(watch, {'until': until, 'max_runs': 9}, self.clock[0])}
        for part in ('국내 주식 현황 알림', prep.schedule_text(watch), prep.schedule_text(edited)):
            self.assertIn(part, text)
        self.assertNotEqual(prep.schedule_text(watch), prep.schedule_text(edited))
        for leaked in ('{', watch['id'], 'max_runs', 'bound_timezone'):
            self.assertNotIn(leaked, text)

    def count_limited_watch(self):
        start = self.clock[0] + 600
        return self.service.preparations.create(
            kind='prepare', goal='새 결과 확인', due_at=start, timezone='Asia/Seoul', recurrence=None,
            channel='web', created_from=None, state=prep.STATE_SCHEDULED, window=(300, start + 3600, 3))

    def test_watch_edit_confirmation_and_receipt_save_the_shown_count(self):
        for supplied, expected in ((3, 3), ('', 25), (None, 25)):
            with self.subTest(max_runs=supplied):
                watch = self.count_limited_watch()
                end = watch['due_at'] + 7200
                changes = {'id': watch['id'], 'until': datetime.fromtimestamp(end, prep.zone('Asia/Seoul')).isoformat()}
                if supplied is not None:
                    changes['max_runs'] = supplied
                draft = self.settings.propose('owner', 'http', 'preparations', 'edit', json.dumps(changes))
                bound = self.settings._drafts()[draft['draft_id']]
                self.assertEqual(json.loads(bound['after'])['max_runs'], expected)
                self.assertIn(f'최대 {expected}번', self.settings.confirmation_text([bound]))
                result = self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
                saved = self.service.preparations.get(watch['id'])
                self.assertEqual((result['state'], saved['max_runs'], saved['until_at']), ('applied', expected, end))
                self.assertIn(f'최대 {expected}번', result['response'])

    def test_watch_edit_count_change_before_confirmation_is_stale(self):
        for renewal in (False, True):
            with self.subTest(renewal=renewal):
                watch = self.count_limited_watch()
                end = datetime.fromtimestamp(watch['due_at'] + 7200, prep.zone('Asia/Seoul')).isoformat()
                draft = self.settings.propose('owner', 'http', 'preparations', 'edit', json.dumps({'id': watch['id'], 'until': end}))
                self.assertIn('최대 25번', draft['summary'])
                self.service.preparations.edit(watch['id'], every_minutes=10)
                changed = self.service.preparations.get(watch['id'])
                with self.assertRaises(SettingsError) as caught:
                    if renewal:
                        self.settings._renew('owner', 'http', self.settings._drafts()[draft['draft_id']])
                    else:
                        self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
                self.assertEqual(str(caught.exception), STALE_MESSAGE)
                self.assertEqual(self.service.preparations.get(watch['id']), changed)

    def test_watch_edit_count_change_during_summary_or_apply_is_refused(self):
        for phase in ('_edit_summary', '_apply'):
            with self.subTest(phase=phase):
                watch = self.count_limited_watch()
                end = datetime.fromtimestamp(watch['due_at'] + 7200, prep.zone('Asia/Seoul')).isoformat()
                value = json.dumps({'id': watch['id'], 'until': end})
                original = getattr(self.settings, phase)
                changed = []

                def race(argument):
                    # A real intervening edit; only its timing is injected.
                    changed.append(self.service.preparations.edit(watch['id'], every_minutes=10))
                    return original(argument)

                if phase == '_edit_summary':
                    with mock.patch.object(self.settings, phase, side_effect=race), self.assertRaises(SettingsError) as caught:
                        self.settings.propose('owner', 'http', 'preparations', 'edit', value)
                else:
                    draft = self.settings.propose('owner', 'http', 'preparations', 'edit', value)
                    self.assertIn('최대 25번', draft['summary'])
                    with mock.patch.object(self.settings, phase, side_effect=race), self.assertRaises(SettingsError) as caught:
                        self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
                self.assertEqual(len(changed), 1)
                self.assertEqual(str(caught.exception), STALE_MESSAGE)
                self.assertEqual(self.service.preparations.get(watch['id']), changed[0])

    def test_an_edit_of_this_works_unoffered_proposal_applies_without_a_second_ask(self):
        """#702: the Work corrects its own proposal before the owner sees it; anything else stays a confirmed draft."""
        def watch(work, state=prep.STATE_PROPOSED):
            return self.service.preparations.create(
                kind='prepare', goal='주식 현황 ' + work, due_at=self.clock[0] + 600, timezone='Asia/Seoul', recurrence=None,
                channel='web', created_from=work, state=state, window=(3600, self.clock[0] + 600 + 6 * 3600, 7))

        def edit(work, row, runs):
            tools = self.settings.work_tools('owner', 'http', work)
            return tools('settings_change', {'category': 'preparations', 'setting': 'edit',
                                             'value': json.dumps({'id': row['id'], 'max_runs': runs})})

        own = watch('work-a')
        result = edit('work-a', own, 5)
        self.assertEqual((result['applied'], result.get('own_proposal')), (True, True))
        current = self.service.preparations.get(own['id'])
        self.assertEqual((current['state'], current['max_runs'], current['accepted_by']), (prep.STATE_PROPOSED, 5, None),
                         'changed, still waiting for the owner\'s one yes')
        self.assertEqual(self.settings.pending_for_work('work-a'), [], 'nothing left waiting')
        self.assertIn('예약 일정을 바꿨어요', result['response'])

        other = edit('work-b', own, 4)  # another Work's edit of it
        offered_row = watch('work-c')
        self.store.queue_notification('work-c', 1, 'g', 'preparation_proposed')
        offered = edit('work-c', offered_row, 4)  # already offered to the owner
        accepted = watch('work-d', prep.STATE_SCHEDULED)
        scheduled = edit('work-d', accepted, 4)  # already accepted
        # Codex P1 on #704: the owner accepts in web Settings right after the eligibility check.
        racing = watch('work-e')
        offered_check = self.store.notification_of

        def accept_then_check(job_id, kind):
            if job_id == 'work-e':
                self.service.preparations.accept(racing['id'], prep.ACCEPTED_OWNER_SETTINGS)
            return offered_check(job_id, kind)
        with patch.object(self.store, 'notification_of', side_effect=accept_then_check):
            raced = edit('work-e', racing, 4)
        for name, waiting, row in (('other work', other, own), ('offered', offered, offered_row),
                                   ('scheduled', scheduled, accepted), ('accepted meanwhile', raced, racing)):
            with self.subTest(name):
                self.assertEqual((waiting['applied'], waiting['requires_owner_confirmation']), (False, True))
                self.assertNotEqual(self.service.preparations.get(row['id'])['max_runs'], 4)

    def test_new_owner_requested_edit_supersedes_only_alternatives_of_the_same_preparation(self):
        other = self.service.preparations.create(kind='prepare', goal='Example second report', due_at=self.clock[0] + 3600,
                                                  timezone='Asia/Seoul', recurrence='daily', channel='web',
                                                  created_from=None, state=prep.STATE_SCHEDULED)
        def edit(ident, recurrence, work=None):
            return self.settings.propose('owner', 'http', 'preparations', 'edit',
                                         json.dumps({'id': ident, 'recurrence': recurrence}), work_id=work)
        old = edit(self.row['id'], 'weekly', 'example-work')
        offered = self.settings.pending_for_work('example-work')
        notification = {'job_id': 'example-work', 'fingerprint': self.settings.drafts_digest(offered)}
        self.assertEqual(len(self.service.offered_settings_drafts(notification)), 1)
        expired = edit(self.row['id'], 'weekly')
        self.settings._settle(expired['draft_id'], 'expired', 'expired')
        different = edit(other['id'], 'weekly')
        context = self.settings.propose('owner', 'http', 'current_context', 'enabled', 'on')
        newer = edit(self.row['id'], 'weekdays')
        self.assertTrue(self.settings._apply_owner_request('owner', 'http', newer, lambda summary: True)['applied'])
        for draft in (old, expired):
            self.assertEqual(self.settings._drafts()[draft['draft_id']]['state'], 'superseded')
            self.assertTrue(any(row['draft_ref'] == draft['draft_id'] and row['terminal'] == 'superseded'
                                for row in self.store.config('settings_audit')))
            with self.assertRaises(SettingsError) as caught:
                self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
            self.assertEqual(str(caught.exception), STALE_MESSAGE)
            with self.assertRaises(SettingsError):
                self.settings._renew('owner', 'http', self.settings._drafts()[draft['draft_id']])
            self.assertTrue(self.settings.cancel('owner', 'http', draft['draft_id'])['idempotent'])
        self.assertEqual(self.settings.pending_for_work('example-work'), [])
        self.assertEqual(self.service.offered_settings_drafts(notification), [])
        self.assertEqual(self.settings.renew_expired('owner', 'http', 'example-work', notification['fingerprint']), [])
        self.assertEqual(self.settings.settle_pending('owner', 'http', offered, False)['state'], 'superseded')
        self.assertEqual(self.settings.settle_pending('owner', 'http', [self.settings._drafts()[expired['draft_id']]], False)['state'], 'superseded')
        self.assertEqual(self.service.preparations.get(self.row['id'])['recurrence'], 'weekdays')
        self.assertEqual({row['id'] for row in self.settings.pending_drafts()}, {different['draft_id'], context['draft_id']})
        for draft in (different, context):
            self.assertEqual(self.settings._drafts()[draft['draft_id']]['state'], 'awaiting-confirmation')
            self.assertEqual(self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])['state'], 'applied')

    def test_pending_read_supersedes_only_definitively_stale_bindings(self):
        draft = self.settings.propose('owner', 'http', 'current_context', 'timezone', 'Europe/Paris')
        self.service.set_current_context({'timezone': 'America/New_York'})
        with mock.patch.object(self.settings, '_snapshot', side_effect=RuntimeError('example unavailable')):
            self.assertEqual([row['id'] for row in self.settings.pending_drafts()], [draft['draft_id']])
        self.assertEqual(self.settings._drafts()[draft['draft_id']]['state'], 'awaiting-confirmation')
        with mock.patch.object(self.service, 'set_current_context', side_effect=AssertionError('read must not apply')):
            self.assertEqual(self.settings.pending_drafts(), [])
            self.assertEqual(self.settings.read('owner')['pending_changes'], [])
        self.assertEqual(self.settings._drafts()[draft['draft_id']]['state'], 'superseded')
        audit = [row for row in self.store.config('settings_audit') if row['draft_ref'] == draft['draft_id']]
        self.assertEqual([row['terminal'] for row in audit], ['drafted', 'superseded'])
        self.assertEqual(audit[-1]['error_class'], 'stale')

    def test_a_sweep_over_many_waiting_drafts_reads_each_category_once(self):
        """#2130: the staleness sweep grew with the waiting drafts; each one rebuilt the whole snapshot."""
        def report(goal):
            return self.service.preparations.create(kind='prepare', goal=goal, due_at=self.clock[0] + 3600, timezone='Asia/Seoul',
                                                     recurrence='daily', channel='web', created_from=None, state=prep.STATE_SCHEDULED)
        rows = [report(f'Example report {number}') for number in range(4)]
        drafts = [self.settings.propose('owner', 'http', 'preparations', 'cancel', row['id']) for row in rows]
        zone = self.settings.propose('owner', 'http', 'current_context', 'timezone', 'Europe/Paris')
        gone, kept = drafts[0], drafts[1]
        self.service.preparations.cancel(rows[0]['id'])
        real, seen = self.settings._snapshot, []

        def snapshot(category):
            seen.append(category)
            return real(category)
        with mock.patch.object(self.settings, '_snapshot', side_effect=snapshot):
            offered = {row['id'] for row in self.settings.pending_drafts()}
        self.assertEqual(sorted(seen), ['current_context', 'preparations'])
        self.assertEqual(offered, {draft['draft_id'] for draft in drafts[1:]} | {zone['draft_id']})
        self.assertNotIn(gone['draft_id'], offered)
        # The next sweep and an apply read the state of their own moment.
        self.service.preparations.cancel(rows[1]['id'])
        self.assertNotIn(kept['draft_id'], {row['id'] for row in self.settings.pending_drafts()})
        self.service.set_current_context({'timezone': 'America/New_York'})
        with self.assertRaises(SettingsError):
            self.settings.confirm('owner', 'http', zone['draft_id'], zone['digest'])
        self.assertEqual(self.context()['timezone'], 'America/New_York')

    def test_pending_read_checks_normalized_changes_and_explicit_stale_without_reviving_terminals(self):
        draft = self.settings.propose('owner', 'http', 'current_context', 'enabled', 'on')
        with mock.patch.object(self.settings, '_normalized', return_value=('off', {})):
            self.assertEqual(self.settings.pending_drafts(), [])
        self.assertEqual(self.settings._drafts()[draft['draft_id']]['state'], 'superseded')
        second = self.settings.propose('owner', 'http', 'current_context', 'enabled', 'on')
        with mock.patch.object(self.settings, '_normalized', side_effect=SettingsError(STALE_MESSAGE)):
            self.assertEqual(self.settings.pending_drafts(), [])
        self.assertEqual(self.settings._drafts()[second['draft_id']]['state'], 'superseded')
        self.assertFalse(self.context()['enabled'])

    def test_requested_outcome_also_supersedes_another_change_from_the_same_prior_state(self):
        zone = self.context()['timezone']
        old = self.settings.propose('owner', 'http', 'current_context', 'timezone', 'Europe/Paris')
        same = self.settings.propose('owner', 'http', 'current_context', 'timezone', 'Asia/Tokyo')
        new = self.settings.propose('owner', 'http', 'current_context', 'timezone', 'Asia/Tokyo')
        with mock.patch.object(self.settings, '_apply', return_value='requested'):
            self.assertEqual(self.settings.confirm('owner', 'http', new['draft_id'], new['digest'])['state'], 'requested')
        audit = {row['draft_ref']: row for row in self.store.config('settings_audit') if row['terminal'] == 'superseded'}
        self.assertEqual(self.settings._drafts()[old['draft_id']]['state'], 'superseded')
        self.assertEqual(audit[old['draft_id']]['error_class'], 'superseded-by:' + new['draft_id'])
        # #675: the same change asked again keeps its own path.
        self.assertEqual(self.settings._drafts()[same['draft_id']]['state'], 'awaiting-confirmation')
        self.assertEqual(self.context()['timezone'], zone)

    def test_watch_edit_card_uses_local_times_and_catalog_languages_through_renewal(self):
        from personal_agent.telegram_locale import translate
        self.service.set_current_context({'timezone': 'America/New_York'})
        watch = self.service.preparations.create(
            kind='prepare', goal='Example window report', title='Example watch', due_at=self.clock[0] + 600,
            timezone='Asia/Seoul', recurrence=None, channel='web', created_from=None, state=prep.STATE_SCHEDULED,
            window=(3600, self.clock[0] + 86400, 24))
        local = datetime.fromtimestamp(self.clock[0] + 86400, prep.zone('Asia/Seoul')).replace(hour=20, minute=10, second=0)
        draft = self.settings.propose('owner', 'http', 'preparations', 'edit',
                                      json.dumps({'id': watch['id'], 'until': local.isoformat(), 'max_runs': 9}))
        row = self.settings._drafts()[draft['draft_id']]
        for current in (row, self.settings._renew('owner', 'http', row)):
            text = self.settings.confirmation_text([current])
            for part in ('Example watch', '07:10', '9'):  # 20:10 in Seoul, shown in the home zone (New York)
                self.assertIn(part, text)
            for leaked in ('{', watch['id'], 'max_runs', 'bound_timezone', '+09:00'):
                self.assertNotIn(leaked, text)
                self.assertNotIn(leaked, self.settings.short_label(current))
            self.assertIn("Change the reservation's schedule", translate(text, 'en'))
            self.assertIn('予約の予定を変更しますか', translate(text, 'ja'))

    def test_preparation_descriptions_never_fall_back_to_internal_values(self):
        for operation in ('cancel', 'accept', 'pause', 'resume', 'run_now', 'edit'):
            with self.subTest(operation=operation):
                value = json.dumps({'id': self.row['id'], 'recurrence': 'weekly'}) if operation == 'edit' else self.row['id']
                text = self.settings._describe('preparations', operation, value, {operation: {'options': []}})
                self.assertIn(prep.owner_title(self.row), text)
                self.assertNotIn(self.row['id'], text)
                self.assertNotIn('{', text)

    def test_rule_edit_uses_the_same_owner_confirmation(self):
        """Rules remain schedule edits with the existing confirmation boundary (#580)."""
        value = json.dumps({'id':self.row['id'], 'due':'2026-10-15T09:00',
                            'timezone':'Asia/Seoul', 'rrule':'FREQ=WEEKLY;BYDAY=MO,TH;COUNT=3'})
        edited = self.apply('edit', value)
        self.assertEqual(edited['recurrence'], 'RRULE:FREQ=WEEKLY;BYDAY=MO,TH;COUNT=3')
        self.assertEqual(edited['rule_start'], edited['due_at'])

    def test_edit_draft_is_bound_to_the_preparation_and_the_change_and_rejects_goal_changes(self):
        # #619 (owner decision 2026-11-03): the draft binds to the preparation's identity and the
        # requested change; a schedule change since does not void it, the requested change is applied.
        value = json.dumps({'id': self.row['id'], 'recurrence': 'weekly'})
        draft = self.settings.propose('owner', 'http', 'preparations', 'edit', value)
        self.service.preparations.edit(self.row['id'], recurrence='weekdays')
        self.assertEqual(self.settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])['state'], 'applied')
        self.assertEqual(self.service.preparations.get(self.row['id'])['recurrence'], 'weekly')
        with self.assertRaises(prep.PreparationRefusal) as caught:
            self.settings.propose('owner', 'http', 'preparations', 'edit', json.dumps({'id': self.row['id'], 'goal': '다른 목표'}))
        self.assertEqual(caught.exception.code, 'goal_not_editable')
