"""Settings read model and the retired CapabilityRegistry control plane (#506).

The legacy registry-backed pause/disconnect/resume changed only a config row
while the real connector credential and execution path stayed usable.  These
tests are the opposing regression: the action no longer exists on any
channel, a draft left over from the old control plane can never apply, and the
owner-visible connection state is derived from the authoritative boundaries.
"""
import copy
import json
import tempfile
import threading
import unittest
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor

from personal_agent.capabilities import CapabilityRegistry
from personal_agent.connector_contract import ConnectorRegistry, ConnectorState
from personal_agent.gmail import GMAIL_CONNECTOR
from personal_agent.portable_state import export_owner_state, restore_owner_state
from personal_agent import preparations as prep
from personal_agent.messages import msg
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.settings_orchestrator import RETIRED_CONTROL_MESSAGE, SettingsError, SettingsOrchestrator
from personal_agent.quickstart import make_handler


class FakeGoogle:
    """Answers the pure local credential check and fails any network use."""

    def __init__(self, current):
        self.current, self.asked = current, []
        self.redirect_uri = 'http://localhost:8765/oauth/gmail/callback'

    def credential_current(self, owner_id, write=False):
        self.asked.append((owner_id, write))
        return self.current

    def credential_renewable(self, owner_id, write=False):
        # #1172: also a pure local check (a stored refresh token), no network.
        return False

    def __getattr__(self, name):
        raise AssertionError(f"Settings must not call {name}")


def legacy_draft(owner='owner', channel='http'):
    change = {'target': 'google-drive-read', 'action': 'pause', 'before': 'enabled', 'after': 'paused',
              'effect': 'google-drive-read 상태를 paused로 변경', 'recovery': '검토된 연결 다시 시작 초안'}
    return {'id': 'legacy-draft', 'owner': owner, 'channel': channel, **change, 'digest': 'legacy-digest',
            'created_at': 900, 'expires_at': 1600, 'state': 'awaiting-confirmation'}


class SettingsOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.store = QuickStore(self.temp.name); self.clock = [1000]
        self.rows = [{'id': 'telegram', 'service': 'Telegram', 'state': 'connected'},
                     {'id': 'google-gmail-read', 'service': 'Google Gmail', 'state': 'reauth_required', 'connectable': True},
                     {'id': 'google-drive', 'service': 'Google Drive', 'state': 'disconnected', 'connectable': True},
                     {'id': 'mystery', 'service': 'Mystery', 'state': 'strange'}]
        self.settings = SettingsOrchestrator(self.store, now=lambda: self.clock[0], connections=lambda: self.rows)
        # A historical enabled registry row must neither be read nor changed.
        CapabilityRegistry(self.store).transition('google-drive-read', 'enabled', ('read',))
        self.history = copy.deepcopy(self.store.config('capability_registry'))

    def tearDown(self): self.temp.cleanup()

    def test_read_reports_owner_states_from_the_supplied_authority_only(self):
        self.store.put('private-provider-token', {'token': 'never-expose', 'path': '/private/path'})
        read = self.settings.read('owner')
        self.assertEqual(read['state'], 'read')
        self.assertNotIn('never-expose', json.dumps(read)); self.assertNotIn('/private/path', json.dumps(read))
        self.assertNotIn('capabilities', read)
        labels = {row['id']: row['state_label'] for row in read['connections']}
        self.assertEqual(labels, {'telegram': '연결됨', 'google-gmail-read': '다시 인증 필요',
                                  'google-drive': '연결 안 됨', 'mystery': '확인 필요'})
        self.assertIn('Google Gmail · 다시 인증 필요', read['response'])
        self.assertNotIn('google-gmail-read', read['response'], 'chat summary uses owner names, not IDs')
        drive = next(row for row in read['connections'] if row['id'] == 'google-drive')
        self.assertIn('설정', drive['next_action'])
        self.assertEqual(self.store.config('capability_registry'), self.history)
        with self.assertRaises(SettingsError): self.settings.read('owner', 'runtime')

    def test_lifecycle_requests_change_no_authority(self):
        # #173: the command's free text is never re-read for a phrase; it is the
        # read, and a free-text lifecycle draft stays retired.
        for text in ('Drive pause', '드라이브 연결 해제해줘', 'pause the calendar connection', 'mcp resume'):
            with self.subTest(text=text):
                result = self.settings.handle_text('owner', 'http', text)
                self.assertEqual(result['state'], 'read')
                self.assertEqual(self.settings.draft('owner', 'http', text)['response'], RETIRED_CONTROL_MESSAGE)
        self.assertEqual(self.store.config('settings_change_drafts', {}), {})
        self.assertEqual(self.store.config('capability_registry'), self.history)

    def test_a_legacy_draft_never_applies_and_fails_terminally(self):
        self.store.put('settings_change_drafts', {'legacy-draft': legacy_draft()})
        with self.assertRaises(SettingsError): self.settings.confirm('other', 'http', 'legacy-draft', 'legacy-digest')
        with self.assertRaisesRegex(SettingsError, '일시 정지하거나 다시 시작하는 기능은 아직 없어요'):
            self.settings.confirm('owner', 'http', 'legacy-draft', 'legacy-digest')
        self.assertEqual(self.store.config('settings_change_drafts')['legacy-draft']['state'], 'failed')
        audit = self.store.config('settings_audit')
        self.assertEqual((audit[-1]['terminal'], audit[-1]['error_class']), ('failed', 'retired-control'))
        with self.assertRaises(SettingsError): self.settings.handle_text('owner', 'http', 'Confirm legacy-draft')
        self.assertEqual(self.store.config('capability_registry'), self.history)

    def test_a_legacy_draft_can_still_be_cancelled(self):
        self.store.put('settings_change_drafts', {'legacy-draft': legacy_draft()})
        self.assertFalse(self.settings.cancel('owner', 'http', 'legacy-draft')['idempotent'])
        self.assertTrue(self.settings.cancel('owner', 'http', 'legacy-draft')['idempotent'])

    def test_recovery_answers_from_connection_state(self):
        result = self.settings.recovery('owner', 'google-gmail-read')
        self.assertEqual((result['state'], result['target']), ('recovery', 'google-gmail-read'))
        self.assertIn('다시 연결', result['action'])
        answer = self.settings.handle_text('owner', 'http', 'Gmail 어떻게 복구해?')
        self.assertEqual(answer['state'], 'read')
        self.assertIn('Google Gmail · 다시 인증 필요 · 설정 > 외부 연결에서 다시 연결하세요.', answer['response'])
        with self.assertRaises(SettingsError): self.settings.recovery('owner', 'builtin-mcp-read')


class ServiceSettingsProjectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.store = QuickStore(self.temp.name)

    def tearDown(self): self.temp.cleanup()

    def test_connection_card_folds_the_complete_api_setup(self):
        service = AgentService(self.store)
        settings = service.settings_orchestrator
        work_id = self.store.enqueue('Connect the records service', 'records-setup')
        owner = service.settings_owner(self.store.job(work_id))
        probe = 'https://records.example/check'
        token = 'https://issuer.example/access'
        data = {'name': 'records', 'hosts': ['records.example'], 'header': 'Authorization', 'scheme': 'Bearer',
                'money': True, 'note': 'Account records', 'subject_field': '$.account', 'subject_value': 'owner-account',
                'probe': {'url': probe, 'required_fields': ['$.result']},
                'oauth': {'token_url': token, 'client_auth': 'basic', 'scope': ['records.read']}}
        draft = settings.propose(owner, 'web', 'api_connections', 'connect', json.dumps(data), work_id=work_id)
        row = settings.pending_for_conversation(owner, 'web')[0]
        summary, exact = settings.confirmation_text([row], folded=True).split('<blockquote expandable>')
        self.assertIn('records', summary)
        self.assertIn(msg('settings_orchestrator.api_money'), summary)
        for value in (probe, token):
            self.assertNotIn(value, summary)
            self.assertIn(value, exact)
        self.assertEqual(json.loads(row['exact_values']), json.loads(draft['after']))

    def test_many_preparations_keep_full_details_once_and_option_ids(self):
        service = AgentService(self.store)
        service.preparations.clock = lambda: 1000
        anchor = self.store.enqueue('Fictional reservation request', 'reservation-fixture')
        states = ('proposed', 'scheduled', 'paused', 'cancelled', 'running')
        fixtures = []
        for index in range(34):
            state = states[index % len(states)]
            row = service.preparations.create(
                kind='prepare', goal=f'Fictional brief {index}: ' + 'Review imaginary notes. ' * 20,
                title=f'가상 준비 {index}', offer=f'가상 자료 {index}의 변화를 확인합니다.',
                due_at=2000 + index * 60, timezone='Asia/Seoul', recurrence='daily',
                channel='web', created_from=anchor, state='proposed')
            with self.store.db() as db:
                db.execute('UPDATE preparations SET state=? WHERE id=?', (state, row['id']))
            fixtures.append({**row, 'state': state})
        # Match the public list order: active states first, then the due time.
        order = {'proposed': 0, 'running': 1, 'scheduled': 2, 'paused': 3}
        fixtures.sort(key=lambda row: (order.get(row['state'], 4), row['due_at']))
        eligible = {'cancel': ('proposed', 'scheduled', 'running', 'paused'), 'accept': ('proposed',),
                    'pause': ('scheduled',), 'resume': ('paused',), 'restore': ('cancelled',),
                    'run_now': ('scheduled', 'paused'), 'edit': ('proposed', 'scheduled', 'paused')}

        snapshot = service.settings_orchestrator.read('local-owner', 'preparations')

        operations = snapshot['settings']['preparations']
        # #904: the full reservation text appears once, not in every operation and option.
        self.assertLess(len(json.dumps(operations, ensure_ascii=False).encode()), 60_000)
        self.assertEqual(set(operations), set(eligible))
        for operation, allowed in eligible.items():
            options = operations[operation]['options']
            self.assertEqual([option['value'] for option in options],
                             [row['id'] for row in fixtures if row['state'] in allowed])
            for option in options:
                row = next(row for row in fixtures if row['id'] == option['value'])
                self.assertIn(row['title_text'], option['label'])
                self.assertIn(prep.schedule_text(row), option['label'])
                self.assertNotIn(row['goal_text'], option['label'])
                self.assertNotIn(row['offer_text'], option['label'])
            if operation != 'cancel':
                self.assertEqual(operations[operation]['value_label'],
                                 ', '.join(option['label'] for option in options) or msg('label.none'))
        for row in fixtures:
            self.assertEqual(operations['cancel']['value_label'].count(prep.proposal_summary(row)), 1)


    def connected_gmail_service(self, current):
        registry = ConnectorRegistry(self.store, (GMAIL_CONNECTOR,))
        service = AgentService(self.store, connector_registry=registry, gmail=FakeGoogle(current))
        owner = service.connector_callback_owner('google-gmail-read')
        registry.transition(owner, 'google-gmail-read', ConnectorState.CONNECTED,
                            granted_scopes=GMAIL_CONNECTOR.required_scopes)
        return service, registry, owner

    def test_connected_row_with_expired_local_credential_is_not_reported_connected(self):
        service, registry, owner = self.connected_gmail_service(False)
        before = self.store.config('connector_contract_state')
        row = service.settings()['connectors'][0]
        self.assertEqual((row['state'], row['detail_state']), ('reauth_required', 'connected-credential-expired'))
        self.assertIn('Google Gmail · 다시 인증 필요',
                      service.conversation_settings_request({'operation': 'read'})['response'])
        self.assertEqual(registry.status(owner, 'google-gmail-read').state, ConnectorState.CONNECTED)
        self.assertEqual(self.store.config('connector_contract_state'), before, 'Settings records nothing')

    def test_connected_row_with_current_local_credential_stays_connected(self):
        service, _registry, _owner = self.connected_gmail_service(True)
        self.assertEqual(service.settings()['connectors'][0]['state'], 'connected')
        self.assertTrue(service.gmail.asked)

    def test_connected_row_that_cannot_be_checked_is_unknown_not_connected(self):
        registry = ConnectorRegistry(self.store, (GMAIL_CONNECTOR,))
        service = AgentService(self.store, connector_registry=registry)
        registry.transition(service.connector_callback_owner('google-gmail-read'), 'google-gmail-read',
                            ConnectorState.CONNECTED, granted_scopes=GMAIL_CONNECTOR.required_scopes)
        self.assertEqual(service.settings()['connectors'][0]['state'], 'unknown')

    def test_install_without_connectors_reports_only_telegram(self):
        service = AgentService(self.store)
        self.assertEqual(service.settings()['connectors'], [])
        self.assertEqual([row['id'] for row in service.conversation_settings_request({'operation': 'read'})['connections']],
                         ['telegram'])

    def test_queued_telegram_settings_commands_read_and_change_nothing(self):
        # #173: the explicit command's free text is never re-read for a phrase; it reads.
        CapabilityRegistry(self.store).transition('google-drive-read', 'enabled', ('read',))
        history = copy.deepcopy(self.store.config('capability_registry'))
        service = AgentService(self.store)
        job = self.store.enqueue('/settings Drive pause', 'settings-telegram-draft', channel='telegram', chat_id=42)
        self.assertTrue(service.run_one())
        self.assertIn('Telegram · ', self.store.job(job)['response'])
        self.assertEqual(self.store.config('settings_change_drafts', {}), {})
        self.assertEqual(self.store.config('capability_registry'), history)

    def test_http_routes_offer_no_capability_control_plane(self):
        self.store.claim(self.store.bootstrap.read_text(), 'long-password-test')
        server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(AgentService(self.store)))
        thread = threading.Thread(target=server.serve_forever); thread.start()
        client = build_opener(HTTPCookieProcessor(CookieJar())); base = 'http://127.0.0.1:' + str(server.server_port)
        def request(path, body=None):
            req = Request(base + path, data=None if body is None else json.dumps(body).encode(),
                          headers={'Content-Type': 'application/json'})
            with client.open(req, timeout=3) as response: return json.load(response)
        try:
            request('/api/login', {'password': 'long-password-test'})
            self.assertEqual(request('/api/settings/request', {'operation': 'draft', 'intent': 'Drive pause'})['state'], 'unsupported')
            self.assertEqual(request('/api/settings')['connections'][0]['id'], 'telegram')
            with self.assertRaises(HTTPError) as caught: request('/api/capabilities')
            self.assertEqual(caught.exception.code, 404)
        finally:
            server.shutdown(); thread.join(); server.server_close()

    def test_export_drops_pending_confirmation_and_keeps_only_redacted_audit(self):
        self.store.put('settings_change_drafts', {'legacy-draft': legacy_draft()})
        SettingsOrchestrator(self.store, now=lambda: 1000).cancel('owner', 'http', 'legacy-draft')
        archive = export_owner_state(self.temp.name, self.temp.name + '/owner.tar.gz')
        target = self.temp.name + '/restored'; restored = QuickStore(restore_owner_state(archive, target))
        self.assertIsNone(restored.config('settings_change_drafts'))
        self.assertNotIn('legacy-digest', json.dumps(restored.config('settings_audit', [])))
        self.assertNotIn('owner', json.dumps(restored.config('settings_audit', [])))


if __name__ == '__main__':
    unittest.main()
