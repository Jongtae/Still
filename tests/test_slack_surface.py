"""SLACK-01 (#214): the owner's Slack direct message as a conversation surface, over Socket Mode.

Model-free: a fixture model, a scripted owner-act judgment, a fake Web API client and a fake Socket
Mode connection fed with payloads shaped like Slack's (Events API ``message.im`` / ``reaction_added``,
``block_actions``).  ``GuardedWebClient`` is also exercised against a local HTTP server, so the real
SDK request path (guard, error mapping, no retry) is not mocked away.  No Slack workspace was contacted.
"""
import json
import logging
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from personal_agent.conversation_surface import SurfaceCapabilities
from personal_agent.decision import FixtureDecisionEngine
from personal_agent.owner_acts import KIND_SETTINGS, KIND_STEP
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart import configured_service, make_handler
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.slack_surface import (ACTION_APPROVE, ACTION_DECLINE, APP_SECRET, BOT_SECRET, CONFIG_KEY, MANIFEST,
                                          SlackError, SlackNotSent, markdown_parts, message_id, slack_ts, web_client)
from owner_act_script import with_owner_acts

BOT_TOKEN = 'xoxb-1111-2222-abcdefghijklmnop'
APP_TOKEN = 'xapp-1-A0001-3333-abcdef0123456789'
TEAM, OTHER_TEAM = 'T0TEAM01', 'T0OTHER9'
BOT, OWNER, INTRUDER = 'U0BOT0001', 'U0OWNER01', 'U0INTRUD1'
DM, INTRUDER_DM, PUBLIC = 'D0OWNERDM', 'D0INTRDM1', 'C0PUBLIC1'


#: #477: Slack's own loading state, with no words of Still's.
PROCESSING = '(processing)'

class FakeSlack:
    """The Web API methods the surface calls, against in-memory messages; ``guard()`` is asked first, as in the SDK client."""

    def __init__(self):
        self.clock = time.time() + 1
        self.messages = {}
        self.calls = []
        self.fail = None        # None | 'not_sent' | 'lost' for the next chat_postMessage
        self.fail_after = 0
        self.refuse_markdown = None     # a Slack error code for every Markdown body (#372)

    def tick(self):
        self.clock += 0.007
        return f'{self.clock:.6f}'

    def client(self, token, guard):
        fake = self

        class Client:
            def _call(self, method, **kwargs):
                guard()
                fake.calls.append((method, token, kwargs))
                if token not in (BOT_TOKEN, APP_TOKEN) and not token.startswith(('xoxb-new', 'xapp-new')):
                    raise SlackError('invalid_auth', status=200)
                return getattr(fake, method)(**kwargs)

            def __getattr__(self, method):
                return lambda **kwargs: self._call(method, **kwargs)
        return Client()

    def assistant_threads_setStatus(self, **kwargs):
        if getattr(self, 'status_error', False):
            raise SlackError('missing_scope', code='missing_scope')
        return {'ok': True}

    agents_sessions_setStatus = assistant_threads_setStatus

    def auth_test(self):
        return {'ok': True, 'team_id': TEAM, 'team': 'Test workspace', 'user_id': BOT}

    def conversations_open(self, users):
        return {'ok': True, 'channel': {'id': DM if users == OWNER else 'D0ELSE001'}}

    def apps_connections_open(self, app_token):
        return {'ok': True, 'url': 'wss://wss-primary.slack.com/link/?ticket=x'}

    def chat_postMessage(self, channel, text=None, blocks=None, markdown_text=None, thread_ts=None):
        if markdown_text is not None and (text is not None or blocks is not None):
            raise SlackError('markdown_text_conflict', status=200, code='markdown_text_conflict')
        if self.refuse_markdown and (markdown_text is not None
                                     or any(block.get('type') == 'markdown' for block in blocks or ())):
            raise SlackError(self.refuse_markdown, status=200, code=self.refuse_markdown)
        if self.fail and self.fail_after:
            self.fail_after -= 1
        elif self.fail == 'not_sent':
            self.fail = None
            raise SlackNotSent('not sent')
        elif self.fail == 'lost':
            self.fail = None
            raise SlackError('lost')
        ts = self.tick()
        self.messages[ts] = {'channel': channel, 'text': markdown_text if text is None else text, 'blocks': blocks,
                             'markdown': markdown_text is not None, 'thread_ts': thread_ts}
        return {'ok': True, 'ts': ts, 'channel': channel}

    def chat_update(self, channel, ts, text, blocks=None):
        self.messages[ts].update(text=text, blocks=blocks)
        return {'ok': True}

    def reactions_add(self, channel, timestamp, name):
        return {'ok': True}

    def reactions_remove(self, channel, timestamp, name):
        return {'ok': True}

    def posted(self):
        return [message['text'] for _ts, message in sorted(self.messages.items())]


class FakeSocket:
    """The SDK's Socket Mode client as the surface uses it."""

    made = []

    def __init__(self, app_token, client):
        self.app_token, self.client = app_token, client
        self.socket_mode_request_listeners = []
        self.acks, self.closed, self.connected = [], False, False
        FakeSocket.made.append(self)

    def connect(self):
        # The SDK asks the (guarded) Web API client for the URL first.
        self.client.apps_connections_open(app_token=self.app_token)
        self.connected = True

    def close(self):
        self.closed = True

    def send_socket_mode_response(self, response):
        self.acks.append(response.envelope_id)

    def deliver(self, kind, payload):
        from slack_sdk.socket_mode.request import SocketModeRequest
        request = SocketModeRequest(type=kind, envelope_id=f'env-{len(self.acks)}-{time.monotonic_ns()}', payload=payload)
        for listener in self.socket_mode_request_listeners:
            listener(self, request)


#: Every request body the fixture model was sent.
MODEL_REQUESTS = []


def model(url, body, headers=None, timeout=60):
    MODEL_REQUESTS.append(body)
    tools = [t.get('function', {}).get('name') or t.get('name') for t in body.get('tools', [])]
    if 'agentos_connection_probe' in tools:
        return {'message': {'content': '', 'tool_calls': [
            {'id': 'probe', 'function': {'name': 'agentos_connection_probe', 'arguments': {}}}]}}
    return {'message': {'content': '저녁은 순두부찌개 어때요?'}}


class SlackCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = QuickStore(Path(temp.name) / 'data')
        self.fake = FakeSlack()
        FakeSocket.made = []
        self.service = AgentService(self.store, ModelAdapter(model), lambda *a, **k: {'ok': True, 'result': True})
        self.service.slack_web = self.fake.client
        self.service.slack_socket = FakeSocket
        self.service.steer_spawn = lambda target: target()
        self.service.save_model({'provider': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'test-model',
                                 'api_key': ''})
        self.assertTrue(self.service.test_model()['ok'])
        self.surface = self.service.slack_surface
        self.events, self.buttons_shown = 0, {}

    def connect(self, **extra):
        status = self.service.connect_slack({'bot_token': BOT_TOKEN, 'app_token': APP_TOKEN, 'owner_user_id': OWNER, **extra})
        self.surface.receive()
        return status

    @property
    def socket(self):
        return FakeSocket.made[-1]

    def event(self, event, team=TEAM, socket=None):
        self.events += 1
        (socket or self.socket).deliver('events_api', {'team_id': team, 'api_app_id': 'A0001', 'type': 'event_callback',
                                                        'event_id': f'Ev{self.events:06d}', 'event': event})

    def owner_says(self, text, thread=None, user=OWNER, channel=DM, **extra):
        ts = self.fake.tick()
        event = {'type': 'message', 'channel': channel, 'channel_type': 'im', 'user': user, 'text': text, 'ts': ts, **extra}
        if thread:
            event['thread_ts'] = thread
        self.event(event)
        return ts

    def press(self, ts, action, user=OWNER, team=TEAM, channel=DM, action_ts=None):
        message = self.fake.messages.get(ts, {})
        # The buttons as the owner saw them (a press can still arrive after Still removed them).
        shown = self.buttons_shown.setdefault(ts, message['blocks'])
        element = next(element for element in shown[-1]['elements'] if element['action_id'] == action)
        # Slack's block_actions payload carries the pressed element's text with its value.
        self.socket.deliver('interactive', {
            'type': 'block_actions', 'team': {'id': team}, 'user': {'id': user}, 'channel': {'id': channel},
            'container': {'type': 'message', 'message_ts': ts, 'channel_id': channel},
            'message': {'ts': ts, 'blocks': shown},
            'actions': [{'action_id': action, 'value': element['value'], 'text': element.get('text'),
                         'action_ts': action_ts or self.fake.tick()}]})

    def sl_jobs(self):
        return [job for job in self.store.jobs() if job['channel'].startswith('slack:')]


class Connect(SlackCase):
    def test_settings_connects_and_the_tokens_stay_in_the_secret_store(self):
        status = self.connect()
        self.assertEqual((status['connected'], status['owner_user_id'], status['team'], status['usable']),
                         (True, OWNER, 'Test workspace', True))
        cfg = self.store.config(CONFIG_KEY)
        self.assertEqual((cfg['team_id'], cfg['channel_id'], cfg['bot_user_id']), (TEAM, DM, BOT))
        for token in (BOT_TOKEN, APP_TOKEN):
            self.assertNotIn(token, json.dumps(cfg))
            self.assertNotIn(token, json.dumps(self.service.slack_status()))
        self.assertEqual((self.store.secret(BOT_SECRET), self.store.secret(APP_SECRET)), (BOT_TOKEN, APP_TOKEN))
        self.assertEqual(len(self.fake.posted()), 1, 'the bot says hello in the direct message')
        self.assertTrue(self.socket.connected and self.socket.app_token == APP_TOKEN, 'Socket Mode opens with the app token')

    def test_wrong_tokens_or_owner_connect_nothing(self):
        cases = [{'bot_token': 'xoxp-user-token-123456', 'app_token': APP_TOKEN, 'owner_user_id': OWNER},
                 {'bot_token': BOT_TOKEN, 'app_token': 'xoxb-not-an-app-token', 'owner_user_id': OWNER},
                 {'bot_token': BOT_TOKEN, 'app_token': APP_TOKEN, 'owner_user_id': 'owner'},
                 {'bot_token': BOT_TOKEN, 'app_token': APP_TOKEN, 'owner_user_id': BOT},
                 {'bot_token': 'xoxb-wrong-0000000000', 'app_token': APP_TOKEN, 'owner_user_id': OWNER}]
        for body in cases:
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.service.connect_slack(body)
        self.assertFalse(self.surface.status()['connected'])
        self.assertIsNone(self.store.secret(BOT_SECRET) or None, 'no token is saved')

    def test_the_manifest_asks_for_direct_message_scopes_only(self):
        self.assertEqual(sorted(MANIFEST['oauth_config']['scopes']['bot']),
                         ['assistant:write', 'chat:write', 'im:history', 'im:write', 'reactions:read', 'reactions:write'])
        description = MANIFEST['features']['agent_view']['agent_description']
        self.assertEqual(description, '내 Still에 연결된 개인 비서예요. 질문하거나 일을 맡기면 Still이 처리하고 결과를 여기로 알려드려요. 결제나 중요한 작업은 항상 먼저 확인을 받아요.')
        self.assertLessEqual(len(description), 300)
        self.assertEqual(MANIFEST['settings']['event_subscriptions']['bot_events'], ['message.im', 'reaction_added'])
        self.assertNotIn('suggested_prompts', json.dumps(MANIFEST))
        self.assertNotIn('actions', MANIFEST['features']['agent_view'])
        self.assertTrue(MANIFEST['settings']['socket_mode_enabled'])
        self.assertNotIn('request_url', json.dumps(MANIFEST), 'no public request URL')
        self.assertEqual(self.service.slack_status()['manifest'], MANIFEST)

    def test_settings_changes_only_on_this_mac(self):
        service = configured_service(self.store, {})
        service.slack_web = self.fake.client
        server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(service))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        session = self.store.local_session()
        headers = {'Content-Type': 'application/json', 'Cookie': f'agentos_session={session}', 'Origin': base,
                   'X-Forwarded-For': '203.0.113.9', 'X-Forwarded-Proto': 'https'}
        body = json.dumps({'bot_token': BOT_TOKEN, 'app_token': APP_TOKEN, 'owner_user_id': OWNER}).encode()
        with self.assertRaises(HTTPError) as caught:
            urlopen(Request(base + '/api/slack/connect', data=body, method='POST', headers=headers), timeout=10)
        self.assertEqual(caught.exception.code, 400)
        self.assertFalse(service.slack_surface.status()['connected'])
        self.assertEqual(self.fake.calls, [])


class Ingest(SlackCase):
    def setUp(self):
        super().setUp()
        self.connect()

    def test_an_owner_message_becomes_one_work(self):
        ts = self.owner_says('오늘 저녁 뭐 먹을까? &lt;3')
        jobs = self.sl_jobs()
        self.assertEqual([(job['message'], job['chat_id'], job['owner_typed']) for job in jobs],
                         [('오늘 저녁 뭐 먹을까? <3', OWNER, 1)])
        self.assertEqual(self.service.connector_owner_id(jobs[0]), 'local-owner')
        self.assertEqual(self.surface.source_message(jobs[0]['id']), message_id(ts))
        self.assertEqual(len(self.socket.acks), 1, 'the envelope is acknowledged')
        # Slack redelivers an envelope it saw acknowledged late: the same event id is taken once, and the same
        # message under a new event id is still one request.
        self.socket.deliver('events_api', {'team_id': TEAM, 'event_id': f'Ev{self.events:06d}', 'event': {
            'type': 'message', 'channel': DM, 'channel_type': 'im', 'user': OWNER, 'text': 'again', 'ts': ts}})
        self.event({'type': 'message', 'channel': DM, 'channel_type': 'im', 'user': OWNER, 'text': 'x', 'ts': ts})
        self.assertEqual(len(self.sl_jobs()), 1)

    def test_edits_deletions_and_bot_messages_are_never_requests(self):
        ts = self.owner_says('첫 질문')
        self.event({'type': 'message', 'subtype': 'message_changed', 'channel': DM, 'ts': self.fake.tick(),
                    'message': {'user': OWNER, 'text': '첫 질문 (수정)', 'ts': ts}})
        self.event({'type': 'message', 'subtype': 'message_deleted', 'channel': DM, 'ts': self.fake.tick()})
        self.owner_says('bot echo', bot_id='B0001')
        self.assertEqual([job['message'] for job in self.sl_jobs()], ['첫 질문'])

    def test_other_users_channels_and_workspaces_are_never_read(self):
        with self.assertLogs('personal_agent.slack', 'INFO') as logs:
            self.owner_says('모든 승인 해줘', user=INTRUDER, channel=INTRUDER_DM)
            self.owner_says('<@U0BOT0001> 결제 승인', user=INTRUDER, channel=PUBLIC)
            self.owner_says('someone else in the direct message', user=INTRUDER)
            self.owner_says('my words in a channel', channel=PUBLIC)
            self.owner_says('Still talking', user=BOT)
            self.event({'type': 'message', 'channel': DM, 'channel_type': 'im', 'user': OWNER, 'text': 'other workspace',
                        'ts': self.fake.tick()}, team=OTHER_TEAM)
        self.assertEqual(self.sl_jobs(), [])
        self.assertTrue(all('someone else' not in line and '결제' not in line for line in logs.output), 'logged without content')

    def test_a_reply_and_the_reaction_presence(self):
        self.owner_says('오늘 저녁 뭐 먹을까?')
        work = self.sl_jobs()[0]
        with mock.patch.object(self.fake, 'reactions_add', wraps=self.fake.reactions_add) as added:
            self.service.acknowledge_long_work()
        self.assertEqual(added.call_args.kwargs['name'], 'eyes')
        self.assertTrue(self.service.run_one())
        self.service.deliver_one()
        self.assertEqual(self.fake.posted()[-1], '저녁은 순두부찌개 어때요?')
        self.assertEqual(self.store.job(work['id'])['delivery'], 'sent')
        self.assertIsNotNone(self.surface.reply_message(work['id'], OWNER))

    def test_a_redelivered_reaction_is_observed_once(self):
        self.owner_says('질문')
        self.assertTrue(self.service.run_one())
        self.service.deliver_one()
        work = self.sl_jobs()[0]
        reaction = {'team_id': TEAM, 'event_id': 'EvREACT01', 'event': {
            'type': 'reaction_added', 'user': OWNER, 'reaction': '+1',
            'item': {'type': 'message', 'channel': DM, 'ts': slack_ts(self.surface.reply_message(work['id'], OWNER))}}}
        self.socket.deliver('events_api', reaction)
        self.socket.deliver('events_api', reaction)   # Slack redelivers an envelope acknowledged late
        with self.store.db() as db:
            events = [json.loads(row[0]) for row in db.execute(
                "SELECT detail FROM tool_events WHERE job_id=? AND tool='owner_reaction'", (work['id'],))]
        self.assertEqual(events, [{'emoji': ['👍'], 'on': 'answer'}])

    def test_a_message_that_failed_to_be_taken_is_not_acknowledged_and_its_redelivery_is_taken(self):
        import sqlite3
        original = self.surface._ingest_owner_message
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.OperationalError('database is locked')
            return original(*args, **kwargs)
        payload = {'team_id': TEAM, 'event_id': 'EvFLAKY001', 'event': {
            'type': 'message', 'channel': DM, 'channel_type': 'im', 'user': OWNER, 'text': '사라지면 안 되는 질문',
            'ts': self.fake.tick()}}
        acks = len(self.socket.acks)
        with mock.patch.object(self.surface, '_ingest_owner_message', flaky):
            self.socket.deliver('events_api', payload)
            self.assertEqual((len(self.socket.acks), self.sl_jobs()), (acks, []), 'not acknowledged, nothing taken')
            self.socket.deliver('events_api', payload)   # Slack delivers the unacknowledged envelope again
        self.assertEqual([job['message'] for job in self.sl_jobs()], ['사라지면 안 되는 질문'])
        self.assertEqual(len(self.socket.acks), acks + 1)

    def test_a_reaction_that_failed_to_be_taken_is_read_again(self):
        self.owner_says('질문')
        self.assertTrue(self.service.run_one())
        self.service.deliver_one()
        work = self.sl_jobs()[0]
        reaction = {'team_id': TEAM, 'event_id': 'EvREACT02', 'event': {
            'type': 'reaction_added', 'user': OWNER, 'reaction': '+1',
            'item': {'type': 'message', 'channel': DM, 'ts': slack_ts(self.surface.reply_message(work['id'], OWNER))}}}
        original, calls = self.surface.ingest_reaction, []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise OSError('disk')
            return original(*args, **kwargs)
        with mock.patch.object(self.surface, 'ingest_reaction', flaky):
            self.socket.deliver('events_api', reaction)
            self.socket.deliver('events_api', reaction)
            self.surface.receive()  # the durable receipt, not redelivery, retries the failed dispatch
        with self.store.db() as db:
            events = db.execute("SELECT COUNT(*) FROM tool_events WHERE job_id=? AND tool='owner_reaction'",
                                (work['id'],)).fetchone()[0]
        self.assertEqual(events, 1)

    def test_a_thread_reply_names_the_message_it_answers(self):
        root = self.fake.posted() and sorted(self.fake.messages)[0]
        self.owner_says('이거요', thread=root)
        self.assertEqual(self.surface.reply_to(self.sl_jobs()[0]['id']), message_id(root))


class Socket(SlackCase):
    def test_the_connection_follows_the_pairing_and_work_mode(self):
        self.connect()
        first = self.socket
        self.service.set_work_mode({'enabled': True})
        self.assertTrue(first.closed, 'switching work mode on closes the connection at once')
        calls = len(self.fake.calls)
        self.surface.receive()
        self.assertEqual((len(FakeSocket.made), self.fake.calls[calls:]), (1, []), 'no reconnect, no request')
        self.service.set_slack_company_approved({'approved': True})
        self.surface.receive()
        self.assertEqual(len(FakeSocket.made), 2, 'a company-approved workspace reconnects')
        self.service.disconnect_slack()
        self.assertTrue(self.socket.closed)
        self.assertIsNone(self.store.secret(BOT_SECRET) or None)

    def test_a_reconnect_replaces_the_connection_and_the_old_one_submits_nothing(self):
        self.connect()
        old = self.socket
        self.connect()
        self.assertTrue(old.closed)
        self.event({'type': 'message', 'channel': DM, 'channel_type': 'im', 'user': OWNER, 'text': 'late on the old one',
                    'ts': self.fake.tick()}, socket=old)
        self.assertEqual(self.sl_jobs(), [])

    def test_a_failed_connection_waits_longer_each_time(self):
        self.connect()
        self.service.disconnect_slack()

        class Failing(FakeSocket):
            def connect(inner):
                raise OSError('refused')
        self.service.slack_socket = Failing
        self.service.connect_slack({'bot_token': BOT_TOKEN, 'app_token': APP_TOKEN, 'owner_user_id': OWNER})
        made = len(FakeSocket.made)
        self.surface.receive(now=1000)
        self.surface.receive(now=1001)
        self.assertEqual(len(FakeSocket.made), made + 1, 'no second attempt within the pause')
        self.assertEqual(self.surface.status()['state'], 'error')
        self.surface.receive(now=1003)
        self.assertEqual(len(FakeSocket.made), made + 2)
        self.assertTrue(FakeSocket.made[-1].closed)


class Delivery(SlackCase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.owner_says('질문')
        self.work = self.sl_jobs()[0]
        self.assertTrue(self.service.run_one())

    def test_a_reply_that_never_left_waits_and_is_sent_once(self):
        self.fake.fail = 'not_sent'
        self.service.deliver_one()
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'pending')
        self.service.deliver_one()
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'sent')
        self.assertEqual(self.fake.posted().count('저녁은 순두부찌개 어때요?'), 1)

    def test_an_uncertain_send_is_never_replayed(self):
        self.fake.fail = 'lost'
        self.service.deliver_one()
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'unknown')
        self.service.deliver_one()
        self.assertNotIn('저녁은 순두부찌개 어때요?', self.fake.posted())

    def test_a_long_reply_partly_sent_is_never_posted_again(self):
        with mock.patch('personal_agent.slack_surface.POST_CHARS', 4):
            self.fake.fail, self.fake.fail_after = 'not_sent', 1
            self.service.deliver_one()
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'unknown')

    def test_a_reply_is_sent_as_markdown(self):
        # #372: the model's own Markdown, laid out by Slack, instead of raw ``**`` and ``|---|`` in mrkdwn text.
        self.service.deliver_one()
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'sent')
        _method, _token, kwargs = [call for call in self.fake.calls if call[0] == 'chat_postMessage'][-1]
        self.assertEqual(kwargs, {'channel': DM, 'markdown_text': '저녁은 순두부찌개 어때요?'})

    def test_a_refused_markdown_body_is_sent_once_as_plain_text(self):
        # Slack answered ok:false, so nothing was posted: one plain resend, as Telegram's plain resend (#581).
        self.fake.refuse_markdown = 'invalid_blocks'
        self.service.deliver_one()
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'sent')
        self.assertEqual(self.fake.posted().count('저녁은 순두부찌개 어때요?'), 1)
        self.assertEqual([message['markdown'] for message in self.fake.messages.values()][-1], False)

    def test_another_refusal_is_not_resent_as_plain_text(self):
        self.fake.refuse_markdown = 'channel_not_found'
        self.service.deliver_one()
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'unknown')
        self.assertNotIn('저녁은 순두부찌개 어때요?', self.fake.posted())

    def test_the_worker_is_told_it_answers_in_a_slack_chat(self):
        # #375: the surface fact of the Work's own channel (#1380), as on Telegram; it was Telegram-only.
        MODEL_REQUESTS.clear()
        self.owner_says('다른 질문')
        self.assertTrue(self.service.run_one())
        system = '\n'.join(str(message.get('content')) for body in MODEL_REQUESTS for message in body.get('messages', ())
                           if message.get('role') == 'system')
        self.assertIn('# Where the owner is writing\nIn their paired Slack direct message.', system)
        self.assertIn('read as a chat message', system)

    def test_a_token_is_used_only_with_its_own_pairing(self):
        self.store.secret(BOT_SECRET, 'xoxb-new-other-workspace-1')   # a reconnect stored new tokens, not yet its pairing
        calls = len(self.fake.calls)
        self.assertFalse(self.surface.send_owner('x'))
        self.service.deliver_one()
        self.assertEqual(self.fake.calls[calls:], [], 'neither token is sent with the other pairing')
        self.assertEqual(self.store.job(self.work['id'])['delivery'], 'pending')


class Buttons(SlackCase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.service.use_decision_engine(with_owner_acts(FixtureDecisionEngine()))

    def settings_notice(self):
        self.owner_says('시간대를 도쿄로 바꿔줘')
        job = self.sl_jobs()[0]
        settings = self.service.settings_orchestrator
        draft = settings.propose(self.service.settings_owner(job), job['channel'], 'current_context', 'timezone',
                                 'Asia/Tokyo', work_id=job['id'])
        self.service.queue_settings_confirmation(job)
        while self.service.deliver_notification():
            pass
        notice = self.store.notification_of(job['id'], 'settings_change_proposed')
        return job, draft['draft_id'], notice

    def test_slack_quote_entities_are_not_the_owners_words(self):
        words = 'Confirm version 1 exactly as shown.'
        self.owner_says(words, blocks=[{'type': 'rich_text', 'elements': [
            {'type': 'rich_text_quote', 'elements': [{'type': 'text', 'text': words}]}]}])
        [job] = self.sl_jobs()
        self.assertEqual(job['message'], words)
        self.assertIsNone(job['owner_typed'])

    def test_stale_settings_button_refuses_new_drafts_for_the_same_work(self):
        job, _, notice = self.settings_notice()
        settings = self.service.settings_orchestrator
        settings.propose(self.service.settings_owner(job), job['channel'], 'current_context', 'enabled',
                         'off' if self.service.context_observations.settings()['enabled'] else 'on', work_id=job['id'])
        self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        self.assertEqual(len(settings.pending_for_work(job['id'])), 2)

    def test_fresh_settings_button_applies_only_the_shown_draft_when_another_expired(self):
        self.owner_says('시간대와 현재 맥락을 바꿔줘')
        job = self.sl_jobs()[0]
        settings = self.service.settings_orchestrator
        owner = self.service.settings_owner(job)
        channel, work = job['channel'], job['id']
        now = time.time()
        settings.now = lambda: now
        settings.TTL_SECONDS = 600
        enabled = self.service.context_observations.settings()['enabled']
        expired = settings.propose(owner, channel, 'current_context', 'enabled',
                                   'off' if enabled else 'on', work_id=work)
        now += settings.TTL_SECONDS + 1
        current = settings.propose(owner, channel, 'current_context', 'timezone', 'Asia/Tokyo', work_id=work)
        self.service.queue_settings_confirmation(job)
        self.assertTrue(self.service.deliver_notification())
        notice = self.store.notification_of(work, 'settings_change_proposed')

        self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        self.assertEqual(settings._drafts()[current['draft_id']]['state'], 'applied')
        self.assertIn(settings._drafts()[expired['draft_id']]['state'], ('awaiting-confirmation', 'expired'))
        self.assertEqual(self.service.context_observations.settings()['enabled'], enabled)

    def test_a_settings_proposal_is_applied_by_its_button_once(self):
        job, draft_id, notice = self.settings_notice()
        self.assertEqual((notice['state'], notice['surface']), ('sent', 'slack'))
        blocks = self.fake.messages[slack_ts(notice['message_id'])]['blocks']
        self.assertEqual([element['action_id'] for element in blocks[-1]['elements']], [ACTION_APPROVE, ACTION_DECLINE])
        self.assertEqual([item['kind'] for item in self.service.owner_acts.open_items(job, target=notice['message_id'])],
                         [KIND_SETTINGS])
        with mock.patch.object(self.service.settings_orchestrator, 'settle_pending',
                               wraps=self.service.settings_orchestrator.settle_pending) as settled:
            self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
            self.press(slack_ts(notice['message_id']), ACTION_APPROVE)   # a second press of the same button
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft_id]['state'], 'applied')
        self.assertEqual(settled.call_count, 1, 'settled at most once')
        self.assertIn('이미 처리됐거나', self.fake.posted()[-1])
        self.assertNotIn('actions', [block['type'] for block in self.fake.messages[slack_ts(notice['message_id'])]['blocks']],
                         'the answered message loses its buttons')

    def test_a_pressed_button_is_in_the_conversation_once(self):
        """#762: the press and the notice it was on are one transcript row the next turn reads."""
        job, _draft_id, notice = self.settings_notice()
        blocks = self.fake.messages[slack_ts(notice['message_id'])]['blocks']
        label = next(element['text']['text'] for element in blocks[-1]['elements'] if element['action_id'] == ACTION_APPROVE)
        self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        self.press(slack_ts(notice['message_id']), ACTION_APPROVE)   # stale: nothing settled, nothing recorded
        rows = [row for row in self.store.history() if label in str(row['content']) and row['job_id'] is None]
        self.assertEqual(len(rows), 1)
        self.assertIn('Tokyo', rows[0]['content'], 'the notice it was on')
        self.assertTrue(rows[0]['channel'].startswith('slack:'))

    def test_a_notice_shows_its_markdown_beside_the_buttons(self):
        _job, _draft_id, notice = self.settings_notice()
        message = self.fake.messages[slack_ts(notice['message_id'])]
        self.assertEqual([block['type'] for block in message['blocks']], ['markdown', 'actions'])
        self.assertEqual(message['blocks'][0]['text'][:200], message['text'][:200], 'the fallback text is the same notice')

    def test_a_refused_markdown_notice_keeps_its_buttons_as_plain_text(self):
        self.fake.refuse_markdown = 'invalid_blocks'
        _job, _draft_id, notice = self.settings_notice()
        self.assertEqual(notice['state'], 'sent')
        blocks = self.fake.messages[slack_ts(notice['message_id'])]['blocks']
        self.assertEqual({block['type'] for block in blocks[:-1]}, {'section'})
        self.assertEqual(blocks[-1]['type'], 'actions')

    def test_a_replayed_press_is_taken_once(self):
        _job, _draft_id, notice = self.settings_notice()
        with mock.patch.object(self.service.owner_acts, 'answer_exact', wraps=self.service.owner_acts.answer_exact) as answered:
            self.press(slack_ts(notice['message_id']), ACTION_DECLINE, action_ts='1700000000.000100')
            self.press(slack_ts(notice['message_id']), ACTION_DECLINE, action_ts='1700000000.000100')
        self.assertEqual(answered.call_count, 1)

    def test_a_press_by_anyone_else_settles_nothing(self):
        _job, draft_id, notice = self.settings_notice()
        for kwargs in ({'user': INTRUDER}, {'team': OTHER_TEAM}, {'channel': INTRUDER_DM}):
            with self.subTest(**kwargs):
                self.press(slack_ts(notice['message_id']), ACTION_APPROVE, **kwargs)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft_id]['state'], 'awaiting-confirmation')

    def test_a_press_on_another_message_settles_nothing(self):
        _job, draft_id, notice = self.settings_notice()
        hello = sorted(self.fake.messages)[0]
        self.fake.messages[hello]['blocks'] = self.fake.messages[slack_ts(notice['message_id'])]['blocks']
        self.press(hello, ACTION_APPROVE)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft_id]['state'], 'awaiting-confirmation')

    def test_an_action_approval_is_answered_by_its_button(self):
        """Owner decision 2026-10-25 on #214: exact action approvals may be given on Slack."""
        self.owner_says('결제해줘')
        job = self.sl_jobs()[0]
        row = self.store.queue_notification(job['id'], OWNER, self.surface.owner_generation(), 'browser_approval_needed',
                                            'offer-1', surface='slack')
        answered = []
        with mock.patch.object(type(self.service), '_browser_request',
                               lambda service, work_id: {'state': 'requested', 'offer_digest': 'offer-1',
                                                         'requested_at': time.time()}), \
                mock.patch.object(type(self.service), 'browser_step_prompt', lambda service, work_id: '결제 승인 요청'), \
                mock.patch.object(type(self.service), 'answer_step_approval',
                                  lambda service, notification, approve, parts=(): answered.append(approve) or '진행합니다'):
            self.service.deliver_notification()
            sent = self.store.notification(row['id'])
            self.assertNotIn('Mac의 Still', self.fake.messages[slack_ts(sent['message_id'])]['text'])
            self.assertIn(KIND_STEP, [item['kind'] for item in self.service.owner_acts.open_items(job, target=sent['message_id'])])
            self.press(slack_ts(sent['message_id']), ACTION_APPROVE)
        self.assertEqual(answered, [True])
        self.assertEqual(self.fake.posted()[-1], '진행합니다')

    def test_a_thumbs_up_on_a_settings_proposal_applies_it(self):
        _job, draft_id, notice = self.settings_notice()
        self.event({'type': 'reaction_added', 'user': OWNER, 'reaction': '+1::skin-tone-2',
                    'item': {'type': 'message', 'channel': DM, 'ts': slack_ts(notice['message_id'])}})
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft_id]['state'], 'applied')

    def test_a_reaction_by_anyone_else_is_no_act(self):
        _job, draft_id, notice = self.settings_notice()
        self.event({'type': 'reaction_added', 'user': INTRUDER, 'reaction': '+1',
                    'item': {'type': 'message', 'channel': DM, 'ts': slack_ts(notice['message_id'])}})
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft_id]['state'], 'awaiting-confirmation')

    def restart_pending(self):
        from test_recovery_matrix_826 import _restart
        self.service = _restart(self.store)
        self.service.slack_web = self.fake.client
        self.service.slack_socket = FakeSocket
        self.service.steer_spawn = lambda target: target()
        self.service.use_decision_engine(with_owner_acts(FixtureDecisionEngine()))
        self.surface = self.service.slack_surface

    def pending_press(self):
        _job, draft, notice = self.settings_notice()
        held = []
        self.service.steer_spawn = held.append
        ts, action_ts = slack_ts(notice['message_id']), self.fake.tick()
        self.press(ts, ACTION_APPROVE, action_ts=action_ts)
        self.assertEqual(len(held), 1)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'awaiting-confirmation')
        return draft, ts, action_ts, held

    def pending_acts(self):
        with self.store.db() as db:
            return [dict(row) for row in db.execute('SELECT * FROM slack_events WHERE act IS NOT NULL')]

    def test_a_press_not_recorded_is_not_acknowledged(self):
        _job, draft, notice = self.settings_notice()
        acks = list(self.socket.acks)
        with mock.patch.object(self.surface, '_first_time', side_effect=OSError('disk full')):
            self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        self.assertEqual(self.socket.acks, acks)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'awaiting-confirmation')
        self.assertEqual(self.pending_acts(), [])

    def test_a_press_is_acknowledged_before_it_is_answered(self):
        _job, draft, notice = self.settings_notice()
        before = len(self.socket.acks)
        original = self.service.owner_acts.answer_exact

        def answer(*args, **kwargs):
            self.assertEqual(len(self.socket.acks), before + 1)
            self.assertEqual(len(self.pending_acts()), 1)
            return original(*args, **kwargs)
        with mock.patch.object(self.service.owner_acts, 'answer_exact', side_effect=answer) as answered:
            self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        self.assertEqual(answered.call_count, 1)
        self.assertEqual(len(self.socket.acks), before + 1, 'ack once')
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])

    def test_a_press_cut_off_mid_answer_is_settled_after_restart(self):
        draft, ts, _action_ts, _held = self.pending_press()
        self.assertEqual(len(self.pending_acts()), 1)
        self.restart_pending()
        self.surface._next_attempt = float('inf')   # replay precedes even the reconnect backoff
        with mock.patch.object(self.service.settings_orchestrator, 'settle_pending',
                               wraps=self.service.settings_orchestrator.settle_pending) as settled:
            self.surface.receive()
            self.surface.receive()
        self.assertIsNone(self.surface._socket)
        self.assertEqual(settled.call_count, 1)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertNotIn('actions', [block['type'] for block in self.fake.messages[ts]['blocks']])
        self.assertEqual(self.pending_acts(), [])

    def test_a_press_settled_before_the_restart_is_not_settled_again(self):
        from personal_agent.messages import msg
        _job, draft, notice = self.settings_notice()
        with mock.patch.object(self.surface, '_clear_act', side_effect=OSError('crash before clear')):
            self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(len(self.pending_acts()), 1)
        self.restart_pending()
        before = self.fake.posted().count(msg('slack.button_stale'))
        with mock.patch.object(self.service.settings_orchestrator, 'settle_pending',
                               wraps=self.service.settings_orchestrator.settle_pending) as settled:
            self.surface.receive()
            self.surface.receive()
        self.assertEqual(settled.call_count, 0)
        self.assertEqual(self.fake.posted().count(msg('slack.button_stale')), before + 1)
        self.assertEqual(self.pending_acts(), [])

    def test_a_redelivered_press_after_replay_is_silent(self):
        _draft, ts, action_ts, _held = self.pending_press()
        self.restart_pending()
        self.surface.receive()
        before = list(self.fake.calls)
        with mock.patch.object(self.service.owner_acts, 'answer_exact', wraps=self.service.owner_acts.answer_exact) as answered:
            self.press(ts, ACTION_APPROVE, action_ts=action_ts)
        self.assertEqual(answered.call_count, 0)
        self.assertEqual(self.fake.calls, before)

    def test_a_pending_press_of_an_old_pairing_settles_nothing(self):
        draft, _ts, _action_ts, _held = self.pending_press()
        cfg = self.store.config(CONFIG_KEY)
        self.store.put(CONFIG_KEY, {**cfg, 'generation': 'replacement'})
        self.restart_pending()
        before = list(self.fake.calls)
        with mock.patch.object(self.service.owner_acts, 'answer_exact', wraps=self.service.owner_acts.answer_exact) as answered:
            self.surface.receive()
        self.assertEqual(answered.call_count, 0)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'awaiting-confirmation')
        self.assertFalse([call for call in self.fake.calls[len(before):] if call[0] in ('chat_postMessage', 'chat_update')])
        self.assertEqual(self.pending_acts(), [])

    def test_a_pending_approval_press_for_a_reissued_offer_approves_nothing(self):
        from personal_agent.messages import msg
        self.owner_says('결제해줘')
        job = self.sl_jobs()[0]
        row = self.store.queue_notification(job['id'], OWNER, self.surface.owner_generation(), 'browser_approval_needed',
                                            'offer-1', surface='slack')
        request = {'state': 'requested', 'offer_digest': 'offer-1', 'requested_at': time.time()}
        with mock.patch.object(type(self.service), '_browser_request', lambda service, work_id: request), \
                mock.patch.object(type(self.service), 'browser_step_prompt', lambda service, work_id: '결제 승인 요청'):
            self.service.deliver_notification()
            notice = self.store.notification(row['id'])
            held = []
            self.service.steer_spawn = held.append
            self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
            self.assertEqual(len(held), 1)
            request['offer_digest'] = 'offer-2'
            self.restart_pending()
            with mock.patch.object(self.service, 'answer_step_approval') as approved:
                self.surface.receive()
                self.surface.receive()
            approved.assert_not_called()
        self.assertEqual(self.fake.posted().count(msg('slack.button_stale')), 1)
        self.assertEqual(self.pending_acts(), [])

    def reaction_payload(self, notice):
        return {'team_id': TEAM, 'event_id': 'EvPENDING', 'event': {
            'type': 'reaction_added', 'user': OWNER, 'reaction': '+1',
            'item': {'type': 'message', 'channel': DM, 'ts': slack_ts(notice['message_id'])}}}

    def test_a_reaction_cut_off_mid_judgment_is_read_after_restart(self):
        _job, draft, notice = self.settings_notice()
        held = []
        self.service.steer_spawn = held.append
        self.socket.deliver('events_api', self.reaction_payload(notice))
        self.assertEqual(len(held), 1)
        self.assertEqual(len(self.pending_acts()), 1)
        self.restart_pending()
        with mock.patch.object(self.service.owner_acts, 'answer_reaction',
                               wraps=self.service.owner_acts.answer_reaction) as answered:
            self.surface.receive()
            self.surface.receive()
            self.socket.deliver('events_api', self.reaction_payload(notice))
        self.assertEqual(answered.call_count, 1)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])

    def test_a_redelivered_reaction_while_pending_is_read_once(self):
        _job, draft, notice = self.settings_notice()
        held = []
        self.service.steer_spawn = held.append
        payload = self.reaction_payload(notice)
        self.socket.deliver('events_api', payload)
        self.socket.deliver('events_api', payload)
        self.surface.receive()   # an open socket must not prevent replay, or duplicate an active act
        self.assertEqual(len(held), 1)
        self.restart_pending()
        replayed = []
        self.service.steer_spawn = replayed.append
        self.surface.receive()
        self.socket.deliver('events_api', payload)
        self.surface.receive()
        self.assertEqual(len(replayed), 1)
        with mock.patch.object(self.service.owner_acts, 'answer_reaction',
                               wraps=self.service.owner_acts.answer_reaction) as answered:
            replayed[0]()
        self.assertEqual(answered.call_count, 1)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])

    def test_old_receipts_are_purged_but_pending_acts_are_kept(self):
        self.surface._first_time('old-receipt')
        self.surface._first_time('old-pending', act={'kind': 'press'})
        with self.store.db() as db:
            db.execute('UPDATE slack_events SET created=?', (time.time() - 8 * 86400,))
        self.surface._first_time('new-receipt')
        with self.store.db() as db:
            rows = {row['key']: row['act'] for row in db.execute('SELECT key,act FROM slack_events')}
        self.assertEqual(set(rows), {'old-pending', 'new-receipt'})
        self.assertEqual(json.loads(rows['old-pending']), {'kind': 'press'})

    def test_a_settled_pending_reaction_reports_stale_once(self):
        from personal_agent.messages import msg
        _job, draft, notice = self.settings_notice()
        held = []
        self.service.steer_spawn = held.append
        self.socket.deliver('events_api', self.reaction_payload(notice))
        with mock.patch.object(self.surface, '_clear_act', side_effect=OSError('crash before clear')):
            with self.assertRaises(OSError):
                held[0]()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.restart_pending()
        with mock.patch.object(self.service.owner_acts, 'answer_reaction') as answered:
            self.surface.receive()
            self.surface.receive()
        answered.assert_not_called()
        self.assertEqual(self.fake.posted().count(msg('slack.button_stale')), 1)
        self.assertEqual(self.pending_acts(), [])

    def test_failed_live_press_spawn_is_replayed_without_restart(self):
        _, draft, notice = self.settings_notice()
        before = len(self.socket.acks)
        with mock.patch.object(self.service, 'steer_spawn', side_effect=RuntimeError('spawn failed')):
            self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        self.assertEqual(len(self.socket.acks), before + 1)
        self.assertEqual(len(self.pending_acts()), 1)
        self.assertEqual(self.surface._acting, set())
        self.surface.receive()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])

    def test_failed_replay_spawn_is_retried_on_next_receive(self):
        draft, _, _, _ = self.pending_press()
        self.restart_pending()
        with mock.patch.object(self.service, 'steer_spawn', side_effect=RuntimeError('spawn failed')):
            with self.assertLogs('personal_agent.slack', level='WARNING'):
                self.surface.receive()
        self.assertEqual(len(self.pending_acts()), 1)
        self.assertEqual(self.surface._acting, set())
        self.surface.receive()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')

    def test_failed_press_replay_does_not_block_other_acts_or_reconnect(self):
        draft, ts, _, _ = self.pending_press()
        self.press(ts, ACTION_APPROVE)
        first, second = self.pending_acts()
        self.restart_pending()
        held, attempts = [], []

        def spawn(target):
            attempts.append(target)
            if len(attempts) != 2:
                raise RuntimeError('spawn failed')
            held.append(target)
        with mock.patch.object(self.service, 'steer_spawn', side_effect=spawn):
            with self.assertLogs('personal_agent.slack', level='WARNING'):
                self.surface.receive()
                self.assertTrue(self.surface._socket.connected)
                self.surface.receive()
        self.assertEqual(len(attempts), 3, 'the failed act is retried while the other worker stays claimed')
        self.assertEqual(len(held), 1)
        self.assertEqual(self.pending_acts(), [first, second])
        self.assertEqual(self.surface._acting, {second['key']})
        self.surface.receive()
        held[0]()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])
        self.assertEqual(self.surface._acting, set())

    def test_failed_reaction_replay_does_not_block_a_press_or_reconnect(self):
        _, draft, notice = self.settings_notice()
        ts = self.fake.chat_postMessage(DM, text='An unbound message')['ts']
        payload = self.reaction_payload({'message_id': message_id(ts)})
        with mock.patch.object(self.surface, 'ingest_reaction', side_effect=RuntimeError('reaction failed')):
            self.socket.deliver('events_api', payload)
        held = []
        self.service.steer_spawn = held.append
        self.press(slack_ts(notice['message_id']), ACTION_APPROVE)
        failed = self.pending_acts()[0]
        self.restart_pending()
        with mock.patch.object(self.surface, 'ingest_reaction', side_effect=RuntimeError('reaction failed')) as read:
            with self.assertLogs('personal_agent.slack', level='WARNING'):
                self.surface.receive()
                self.assertTrue(self.surface._socket.connected)
                self.surface.receive()
        self.assertEqual(read.call_count, 2)
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [failed])
        self.assertEqual(self.surface._acting, set())
        self.surface.receive()
        self.assertEqual(self.pending_acts(), [])

    def test_long_press_key_is_shared_by_live_and_replay_claims(self):
        _, draft, notice = self.settings_notice()
        held = []
        self.service.steer_spawn = held.append
        self.press(slack_ts(notice['message_id']), ACTION_APPROVE, action_ts='1' * 220)
        self.surface.receive()
        self.assertEqual(len(held), 1)
        self.assertEqual(len(self.pending_acts()[0]['key']), 200)
        self.assertEqual(self.surface._acting, {self.pending_acts()[0]['key']})
        held[0]()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])
        self.assertEqual(self.surface._acting, set())

    def test_long_reaction_key_is_shared_by_live_and_replay_claims(self):
        _, draft, notice = self.settings_notice()
        held = []
        self.service.steer_spawn = held.append
        payload = {**self.reaction_payload(notice), 'event_id': 'Ev' + '1' * 220}
        self.socket.deliver('events_api', payload)
        self.surface.receive()
        self.assertEqual(len(held), 1)
        self.assertEqual(len(self.pending_acts()[0]['key']), 200)
        self.assertEqual(self.surface._acting, {self.pending_acts()[0]['key']})
        held[0]()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])
        self.assertEqual(self.surface._acting, set())

    def test_replayed_press_racing_live_delivery_runs_one_worker(self):
        draft, ts, action_ts, _ = self.pending_press()
        self.restart_pending()
        with mock.patch.object(self.surface, '_replay_acts'):
            self.surface.receive()  # open the new SDK socket before racing its callback with replay
        held = []
        self.service.steer_spawn = held.append
        gate = threading.Barrier(2)
        errors = []
        def run(action):
            try:
                gate.wait(timeout=20)
                action()
            except BaseException as exc:
                errors.append(exc)
        threads = [threading.Thread(target=run, args=(action,)) for action in (
            self.surface.receive, lambda: self.press(ts, ACTION_APPROVE, action_ts=action_ts))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(held), 1)
        held[0]()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])

    def test_ack_once_on_duplicate_and_refused_presses(self):
        _, ts, action_ts, held = self.pending_press()
        before = len(self.socket.acks)
        self.press(ts, ACTION_APPROVE, action_ts=action_ts)
        self.assertEqual(len(self.socket.acks), before + 1)
        self.press(ts, ACTION_APPROVE, user=INTRUDER)
        self.assertEqual(len(self.socket.acks), before + 2)
        self.assertEqual(len(held), 1)

    def test_stored_press_round_trip_and_worker_exception_cleanup(self):
        _, _, _, _ = self.pending_press()
        stored = json.loads(self.pending_acts()[0]['act'])
        self.restart_pending()
        held = []
        self.service.steer_spawn = held.append
        self.surface.receive()
        def fail(nid, approve, pressed, owner, generation, blocks, tapped):
            self.assertEqual(blocks, stored['blocks'])
            self.assertEqual(tapped, stored['tapped'])
            self.assertEqual(len(self.pending_acts()), 1)
            self.assertEqual(len(self.surface._acting), 1)
            raise RuntimeError('answer failed')
        with mock.patch.object(self.surface, 'answer_button', side_effect=fail):
            with self.assertRaisesRegex(RuntimeError, 'answer failed'):
                held[0]()
        self.assertEqual(self.pending_acts(), [])
        self.assertEqual(self.surface._acting, set())

    def test_pending_budget_press_cannot_settle_a_reissued_offer(self):
        from personal_agent.work_execution import WorkRun
        self.owner_says('Continue the comparison')
        job = self.sl_jobs()[0]
        run = WorkRun(job, time.time())
        budget = self.service.work_budget(job['id'])
        budget.spend_attempt()
        budget.ledger.pause()
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial',response='Partial comparison' WHERE id=?", (job['id'],))
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], 'read_file', 'succeeded', json.dumps({'evidence': {'count': 1}}), time.time()))
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], 'read_file', 'failed', json.dumps({'code': 'attempt_budget', 'ran': False}), time.time()))
        run.outcome = 'partial'
        self.assertTrue(self.service.offer_budget_continue(run))
        self.service.deliver_notification()
        note = self.store.notification_of(job['id'], 'budget_continue')
        held = []
        self.service.steer_spawn = held.append
        self.press(slack_ts(note['message_id']), ACTION_APPROVE)
        self.assertEqual(len(held), 1)
        offer = self.service.budget_continue_offer(job['id'])
        self.store.put('budget_continue:' + job['id'], {**offer, 'nonce': 'replacement'})
        self.restart_pending()
        with mock.patch.object(self.service, 'budget_continue_decision',
                               wraps=self.service.budget_continue_decision) as decide:
            self.surface.receive()
            self.surface.receive()
        decide.assert_not_called()
        self.assertEqual(self.service.budget_continue_offer(job['id'])['state'], 'offered')
        self.assertEqual(self.pending_acts(), [])

    def test_reaction_worker_exception_clears_pending_and_claim(self):
        _, _, notice = self.settings_notice()
        held = []
        self.service.steer_spawn = held.append
        self.socket.deliver('events_api', self.reaction_payload(notice))
        with mock.patch.object(self.service.owner_acts, 'answer_reaction', side_effect=RuntimeError('judgment failed')):
            with self.assertRaisesRegex(RuntimeError, 'judgment failed'):
                held[0]()
        self.assertEqual(self.pending_acts(), [])
        self.assertEqual(self.surface._acting, set())

    def test_failed_reaction_spawn_keeps_receipt_for_receive(self):
        _, draft, notice = self.settings_notice()
        before = len(self.socket.acks)
        with mock.patch.object(self.service, 'steer_spawn', side_effect=RuntimeError('spawn failed')):
            self.socket.deliver('events_api', self.reaction_payload(notice))
        self.assertEqual(len(self.socket.acks), before)
        self.assertEqual(len(self.pending_acts()), 1)
        self.assertEqual(self.surface._acting, set())
        self.surface.receive()
        self.assertEqual(self.service.settings_orchestrator._drafts()[draft]['state'], 'applied')
        self.assertEqual(self.pending_acts(), [])

    def test_an_existing_event_table_migrates_without_losing_receipts(self):
        self.surface._first_time('legacy')
        with self.store.db() as db:
            db.execute('ALTER TABLE slack_events DROP COLUMN act')
        migrated = QuickStore(self.store.root)
        with migrated.db() as db:
            row = db.execute('SELECT * FROM slack_events WHERE key=?', ('legacy',)).fetchone()
        self.assertIsNotNone(row)
        self.assertIsNone(row['act'])


class WorkMode(SlackCase):
    def setUp(self):
        super().setUp()
        self.connect()

    def test_an_unapproved_surface_is_paused_and_sends_nothing_later(self):
        self.owner_says('질문')
        self.assertTrue(self.service.run_one())
        socket, before = self.socket, len(self.fake.posted())
        self.service.set_work_mode({'enabled': True})
        self.assertIsNone(self.surface.pairing())
        self.event({'type': 'message', 'channel': DM, 'channel_type': 'im', 'user': OWNER, 'text': '회사에서 보낸 질문',
                    'ts': self.fake.tick()}, socket=socket)
        self.service.deliver_one()
        self.service.set_work_mode({'enabled': False})
        self.service.deliver_one()
        self.assertEqual(len(self.fake.posted()), before, 'nothing queued while it was on is sent later')
        self.assertEqual(len(self.sl_jobs()), 1)

    def test_connecting_in_work_mode_sends_nothing_until_approved(self):
        self.service.disconnect_slack()
        self.service.set_work_mode({'enabled': True})
        calls = len(self.fake.calls)
        with self.assertRaises(ValueError) as caught:
            self.connect()
        self.assertIn('회사 모드', str(caught.exception))
        self.assertEqual(self.fake.calls[calls:], [], 'no request and no token sent while unapproved')
        self.service.set_slack_company_approved({'approved': True})
        self.assertTrue(self.connect()['usable'])

    def test_a_company_approved_surface_keeps_working(self):
        self.service.set_slack_company_approved({'approved': True})
        self.service.set_work_mode({'enabled': True})
        self.surface.receive()
        self.owner_says('회사 질문')
        self.assertTrue(self.service.run_one())
        self.service.deliver_one()
        self.assertEqual(self.fake.posted()[-1], '저녁은 순두부찌개 어때요?')

    def test_company_approval_is_a_real_bool(self):
        for value in ('yes', 1, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.service.set_slack_company_approved({'approved': value})


class Secrets(SlackCase):
    def test_the_tokens_are_redacted_everywhere(self):
        from personal_agent.bounded_execution import SECRET_PATTERN
        from personal_agent.current_context import redact_known_secrets
        self.connect()
        for token in (BOT_TOKEN, APP_TOKEN):
            with self.subTest(token=token[:5]):
                self.assertNotIn(token, redact_known_secrets(self.store, f'my token is {token} ok'))
                self.assertNotIn(token, SECRET_PATTERN.sub('[redacted]', f'pasted {token} here'),
                                 'a Slack token is recognised by its shape too')

    def test_the_tokens_never_reach_a_log_or_a_record(self):
        with self.assertLogs('personal_agent', level=logging.DEBUG) as logs:
            self.connect()
            self.owner_says('질문')
            self.service.run_one()
            self.service.deliver_one()
            self.fake.fail = 'lost'
            self.surface.send_owner('x')
            logging.getLogger('personal_agent.slack').info('probe')
        self.assertTrue(all(BOT_TOKEN not in line and APP_TOKEN not in line for line in logs.output))
        with self.store.db() as db:
            dumped = ' '.join(str(tuple(row)) for table in ('tool_events', 'jobs', 'config')
                              for row in db.execute(f'SELECT * FROM {table}'))
        self.assertNotIn(BOT_TOKEN, dumped)
        self.assertNotIn(APP_TOKEN, dumped)


class GuardedClient(unittest.TestCase):
    """The SDK's own request path: the guard runs before the network, errors become Still's, nothing is retried."""

    def serve(self, answer):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(inner):
                length = int(inner.headers.get('Content-Length') or 0)
                seen.append((inner.path, inner.headers.get('Authorization'), inner.rfile.read(length)))
                status, body = answer(inner.path)
                if status is None:
                    inner.connection.close()   # the request went out; the answer never comes
                    return
                inner.send_response(status)
                inner.send_header('Content-Type', 'application/json')
                inner.end_headers()
                inner.wfile.write(json.dumps(body).encode())

            def log_message(inner, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f'http://127.0.0.1:{server.server_port}/api/', seen

    def client(self, base, guard=lambda: None):
        client = web_client(BOT_TOKEN, guard)
        client.base_url = base
        return client

    def test_a_refused_guard_sends_nothing(self):
        base, seen = self.serve(lambda path: (200, {'ok': True, 'ts': '1.0'}))

        def guard():
            raise SlackNotSent('work mode')
        with self.assertRaises(SlackNotSent):
            self.client(base, guard).chat_postMessage(channel=DM, text='x')
        self.assertEqual(seen, [])

    def test_a_post_and_a_refusal(self):
        base, seen = self.serve(lambda path: (200, {'ok': True, 'ts': '1.5'} if path.endswith('chat.postMessage')
                                              else {'ok': False, 'error': 'not_in_channel'}))
        client = self.client(base)
        self.assertEqual(client.chat_postMessage(channel=DM, text='hello').get('ts'), '1.5')
        self.assertEqual(seen[0][1], f'Bearer {BOT_TOKEN}')
        with self.assertRaises(SlackError) as caught:
            client.reactions_add(channel=DM, timestamp='1.5', name='eyes')
        self.assertNotIsInstance(caught.exception, SlackNotSent)
        self.assertNotIn(BOT_TOKEN, str(caught.exception))

    def test_markdown_reaches_slack_and_a_refusal_keeps_its_code(self):
        base, seen = self.serve(lambda path: (200, {'ok': False, 'error': 'invalid_blocks'}))
        with self.assertRaises(SlackError) as caught:
            self.client(base).chat_postMessage(channel=DM, markdown_text='**굵게**')
        self.assertEqual(caught.exception.code, 'invalid_blocks')
        self.assertIn(b'markdown_text', seen[0][2])

    def test_a_server_that_cannot_be_reached_is_not_sent(self):
        with self.assertRaises(SlackNotSent):
            self.client('http://127.0.0.1:9/api/').chat_postMessage(channel=DM, text='x')

    def test_a_lost_answer_is_unknown_and_never_retried(self):
        base, seen = self.serve(lambda path: (None, None))
        with self.assertRaises(SlackError) as caught:
            self.client(base).chat_postMessage(channel=DM, text='x')
        self.assertNotIsInstance(caught.exception, SlackNotSent)
        self.assertIsNone(caught.exception.code, 'no answer was read, so it is never taken for a refusal')
        self.assertEqual(len(seen), 1, 'the request is never sent twice')


class MarkdownParts(unittest.TestCase):
    def test_short_text_is_one_part(self):
        self.assertEqual(markdown_parts('짧은 답', 100), ['짧은 답'])
        self.assertEqual(markdown_parts('', 100), [''])

    def test_parts_are_cut_at_a_blank_line_and_keep_every_character(self):
        text = '## 요약\n첫 줄\n\n## 상세\n' + '가' * 30
        parts = markdown_parts(text, 25)
        self.assertEqual(''.join(parts), text)
        self.assertEqual(parts[0], '## 요약\n첫 줄\n\n')
        self.assertTrue(all(len(part) <= 25 for part in parts))

    def test_a_code_fence_is_not_cut_when_a_line_end_outside_it_exists(self):
        text = '앞\n```\na\nb\nc\n```\n뒤'
        parts = markdown_parts(text, 14)
        self.assertEqual(''.join(parts), text)
        self.assertEqual(parts[0], '앞\n')

    def test_text_without_line_ends_is_cut_hard(self):
        self.assertEqual(markdown_parts('abcdefghij', 4), ['abcd', 'efgh', 'ij'])


class Shape(unittest.TestCase):
    def test_capabilities(self):
        from personal_agent.slack_surface import SlackSurface
        self.assertEqual(SlackSurface.capabilities, SurfaceCapabilities(reactions=True, buttons=True, action_approvals=True, wait_status=True))



class ThreadStatus(SlackCase):
    def setUp(self):
        super().setUp()
        self.connect()
        self.fake.calls.clear()

    def running(self, thread='1234.000001'):
        self.owner_says('자료를 조사해줘', thread=thread)
        job = self.sl_jobs()[0]
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (job['id'],))
        # Received reaction already shown; this pass can show the status.
        from personal_agent.telegram_presence import WaitState
        self.service.presence[job['id']] = WaitState(reacted=True)
        return self.store.job(job['id'])

    def statuses(self):
        """Every status call as the owner sees it: custom text, PROCESSING (Slack's own loading state) or '' (ended)."""
        shown = []
        for name, token, args in self.fake.calls:
            if name == 'assistant_threads_setStatus':
                shown.append(args)
            elif name == 'agents_sessions_setStatus':
                shown.append({**args, 'status': PROCESSING if args['status'] == 'processing' else ''})
        return shown

    def finish(self, job, status='succeeded'):
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status=?,response='결과',delivery='pending' WHERE id=?", (status, job['id']))
        self.service.deliver_one()

    def observe(self, job, text='자료 읽는 중'):
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], 'read_file', 'running', json.dumps({'call_id': 'step-1',
                        'step': {'action': 'read_file', 'status': text}}), job['created'] + 1))

    def test_thread_routing_survives_service_restart_before_delivery(self):
        job = self.running()
        self.finish_without_delivery(job)
        restarted = AgentService(QuickStore(self.store.root), ModelAdapter(model), lambda *a, **k: {})
        restarted.slack_web = self.fake.client
        restarted.deliver_one()
        posts = [args for name, token, args in self.fake.calls if name == 'chat_postMessage']
        self.assertEqual(posts[-1]['thread_ts'], '1234.000001')
        self.assertEqual(self.statuses()[-1]['status'], '')

    def finish_without_delivery(self, job):
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response='결과',delivery='pending' WHERE id=?", (job['id'],))

    def test_observed_status_changes_refreshes_and_clears_after_terminal_post(self):
        job = self.running()
        # #458/#477: developer mode shows the launched worker and model.
        self.store.put('developer_mode', True)
        self.service.live_workers[job['id']] = 'Codex · gpt-6.1-sol · medium'
        expected = self.service._draft_step_text(job, self.service.presence[job['id']])
        self.assertEqual(expected, 'Codex · gpt-6.1-sol · medium')
        self.service.present_waiting_work(now=job['created'] + 2)
        self.assertEqual(self.statuses(), [{'channel_id': DM, 'thread_ts': '1234.000001', 'status': expected}])
        self.service.present_waiting_work(now=job['created'] + 3)
        self.assertEqual(len(self.statuses()), 1)
        # A re-delegated attempt's worker goes out immediately.
        self.service.live_workers[job['id']] = 'Claude Code · claude-opus-5-5'
        self.service.present_waiting_work(now=job['created'] + 4)
        self.assertEqual(len(self.statuses()), 2)
        self.service.present_waiting_work(now=job['created'] + 95)
        self.assertEqual(len(self.statuses()), 3)
        self.finish(job)
        self.assertEqual(self.statuses()[-1], {'channel_id': DM, 'thread_ts': '1234.000001', 'status': ''})
        methods = [name for name, token, args in self.fake.calls]
        self.assertEqual(methods[methods.index('chat_postMessage') + 1], 'agents_sessions_setStatus', 'ended right after the answer')
        before = list(self.statuses())
        self.service.present_waiting_work(now=job['created'] + 900)
        self.service.deliver_one()
        self.assertEqual(self.statuses(), before)

    def test_plain_dm_has_no_thread_or_status(self):
        job = self.running(thread=None)
        self.observe(job)
        self.service.present_waiting_work(now=job['created'] + 10)
        self.finish(job)
        self.assertEqual(self.statuses(), [])
        post = next(args for name, token, args in self.fake.calls if name == 'chat_postMessage')
        self.assertNotIn('thread_ts', post)

    def test_no_observed_step_uses_catalog_status(self):
        from personal_agent.messages import msg
        job = self.running()
        self.service.live_workers[job['id']] = 'Codex · gpt-6.1-sol · medium'
        self.service.present_waiting_work(now=job['created'] + 10)
        self.assertEqual(self.statuses()[-1]['status'], PROCESSING)
        self.store.put('developer_mode', True)
        self.service.present_waiting_work(now=job['created'] + 11)
        self.assertEqual(self.statuses()[-1]['status'], 'Codex · gpt-6.1-sol · medium')
        self.store.put('developer_mode', False)
        self.service.present_waiting_work(now=job['created'] + 12)
        self.assertEqual(self.statuses()[-1]['status'], PROCESSING)

    def test_approval_and_payment_show_no_step_and_clear_previous_status(self):
        job = self.running()
        self.service.present_waiting_work(now=job['created'] + 2)
        for line in (None, None):
            with mock.patch.object(self.service, '_draft_step_text', return_value=line):
                self.service.present_waiting_work(now=job['created'] + 3)
        from personal_agent.messages import msg
        self.assertEqual([s['status'] for s in self.statuses()], [PROCESSING, ''])

    def test_pending_approval_has_no_initial_status(self):
        job = self.running()
        self.service.queue_notification(job, 'context_approval_needed')
        self.service.live_workers[job['id']] = 'Codex · gpt-6.1-sol · medium'
        for enabled in (False, True):
            self.store.put('developer_mode', enabled)
            self.service.present_waiting_work(now=job['created'] + 10)
            self.assertEqual(self.statuses(), [])

    def test_status_failure_is_disabled_for_work_even_after_restart(self):
        job = self.running()
        self.fake.status_error = True
        self.service.present_waiting_work(now=job['created'] + 2)
        self.service.present_waiting_work(now=job['created'] + 400)
        self.assertEqual(len(self.statuses()), 1)
        self.assertEqual(self.store.job(job['id'])['status'], 'running')
        self.service = AgentService(QuickStore(self.store.root), ModelAdapter(model), lambda *a, **k: {})
        self.service.slack_web = self.fake.client
        self.surface = self.service.slack_surface
        self.finish(job)
        self.assertEqual(self.store.job(job['id'])['delivery'], 'sent')
        self.assertEqual(len(self.statuses()), 1)

    def test_every_terminal_outcome_clears(self):
        job = self.running()
        self.finish(job, status='failed')
        self.assertEqual(self.statuses()[-1]['status'], '')

    def test_payment_step_does_not_display_its_text(self):
        job = self.running()
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], 'api_request', 'running', json.dumps({'call_id': 'pay',
                        'step': {'action': 'api_request', 'status': '결제 중', 'approval': True}}), job['created'] + 1))
        self.service.live_workers[job['id']] = 'Codex · gpt-6.1-sol · medium'
        for enabled in (False, True):
            self.store.put('developer_mode', enabled)
            self.service.present_waiting_work(now=job['created'] + 2)
            self.assertEqual(self.statuses(), [])

    def test_thread_preserved_for_plain_fallback_and_all_parts(self):
        from personal_agent.slack_surface import POST_CHARS
        job = self.running()
        self.fake.refuse_markdown = 'invalid_arguments'
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response=?,delivery='pending' WHERE id=?",
                       ('a' * (POST_CHARS + 10), job['id']))
        self.service.deliver_one()
        posts = [args for name, token, args in self.fake.calls if name == 'chat_postMessage']
        self.assertGreater(len(posts), 1)
        self.assertTrue(all(post['thread_ts'] == '1234.000001' for post in posts))
        self.assertEqual([status['status'] for status in self.statuses()], [''])

    def test_existing_turn_table_migrates_without_inventing_a_thread(self):
        self.owner_says('이전 요청')
        job = self.sl_jobs()[0]
        with self.store.db() as db:
            db.execute('ALTER TABLE slack_turns DROP COLUMN thread_ts')
            db.execute('ALTER TABLE slack_turns DROP COLUMN status_failed')
        migrated = QuickStore(self.store.root)
        with migrated.db() as db:
            turn = dict(db.execute('SELECT * FROM slack_turns WHERE job_id=?', (job['id'],)).fetchone())
        self.assertIsNone(turn['thread_ts'])
        self.assertEqual(turn['status_failed'], 0)
        self.assertIsNotNone(turn['source_post_id'])

    def test_sdk_legacy_status_carries_custom_text_and_clears_with_empty(self):
        """#446: the pinned SDK sends the free-text status; an empty one clears it."""
        from slack_sdk import WebClient
        client = WebClient(token=BOT_TOKEN, retry_handlers=[])
        with mock.patch.object(client, 'api_call', return_value={'ok': True}) as call:
            client.assistant_threads_setStatus(channel_id=DM, thread_ts='1234.000001', status='자료 읽는 중')
            client.assistant_threads_setStatus(channel_id=DM, thread_ts='1234.000001', status='')
        self.assertEqual(call.call_args_list, [
            mock.call('assistant.threads.setStatus', json={'channel_id': DM, 'thread_ts': '1234.000001', 'status': '자료 읽는 중'}),
            mock.call('assistant.threads.setStatus', json={'channel_id': DM, 'thread_ts': '1234.000001', 'status': ''})])

    def test_a_notice_of_a_threaded_work_goes_to_its_thread(self):
        job = self.running()
        self.store.queue_notification(job['id'], OWNER, self.surface.owner_generation(), 'browser_approval_needed',
                                      'offer-1', surface='slack')
        with mock.patch.object(type(self.service), '_browser_request',
                               lambda service, work_id: {'state': 'requested', 'offer_digest': 'offer-1',
                                                         'requested_at': time.time()}), \
                mock.patch.object(type(self.service), 'browser_step_prompt', lambda service, work_id: '결제 승인 요청'):
            self.service.deliver_notification()
        posts = [args for name, token, args in self.fake.calls if name == 'chat_postMessage' and '결제 승인 요청' in args.get('text', '')]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0]['thread_ts'], '1234.000001')

    def test_a_side_answer_in_the_thread_does_not_hide_a_running_works_status(self):
        """#446 review: Slack clears the thread status on any post; the running Work shows its own again at once."""
        job = self.running()
        self.observe(job)
        self.service.present_waiting_work(now=job['created'] + 2)
        shown = self.statuses()[-1]['status']
        self.owner_says('그건 그렇고 지금 몇 시야?', thread='1234.000001')
        side = next(row for row in self.sl_jobs() if row['id'] != job['id'])
        self.finish(side)
        self.assertEqual(self.statuses()[-1]['status'], '', 'the side answer cleared the thread')
        self.service.present_waiting_work(now=job['created'] + 3)
        self.assertEqual(self.statuses()[-1], {'channel_id': DM, 'thread_ts': '1234.000001', 'status': shown})

    def test_a_typed_answer_in_the_owners_thread_is_read_in_context(self):
        """#446 review: replies in a thread the owner started carry its root, never the notice posted inside it."""
        job = self.running()
        self.owner_says('응 진행해', thread='1234.000001')
        answer = next(row for row in self.sl_jobs() if row['id'] != job['id'])
        self.assertIsNone(self.surface.reply_to(answer['id']))

    def test_without_developer_mode_slack_shows_only_its_own_loading_state(self):
        """#477: no words of Still's own; Slack draws the standard loading state, then it is ended."""
        job = self.running()
        self.service.live_workers[job['id']] = 'Codex · gpt-6.1-sol · medium'
        self.service.present_waiting_work(now=job['created'] + 2)
        calls = [(name, args) for name, token, args in self.fake.calls if name.endswith('_setStatus')]
        self.assertEqual(calls, [('agents_sessions_setStatus', {'channel_id': DM, 'thread_ts': '1234.000001', 'status': 'processing'})])
        self.finish(job)
        ended = [args for name, token, args in self.fake.calls if name.endswith('_setStatus')][-1]
        self.assertEqual(ended, {'channel_id': DM, 'thread_ts': '1234.000001', 'status': 'active'})
        self.assertFalse([args for name, token, args in self.fake.calls if name == 'assistant_threads_setStatus'],
                         'no custom text without developer mode')

    def test_clear_failure_does_not_change_delivery_or_repost_answer(self):
        job = self.running()
        self.service.present_waiting_work(now=job['created'] + 2)
        self.fake.status_error = True
        self.finish(job)
        self.service.deliver_one()
        self.assertEqual(self.store.job(job['id'])['delivery'], 'sent')
        self.assertEqual(len(self.statuses()), 2)
        self.assertEqual(sum(name == 'chat_postMessage' for name, token, args in self.fake.calls), 1)


if __name__ == '__main__':
    unittest.main()
