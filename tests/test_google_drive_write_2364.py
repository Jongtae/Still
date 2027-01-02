"""#2364: saving to Drive or Sheets spends a separate ``drive.file`` grant, and Still never asks for
client credentials a service cannot accept.  Every provider interaction is injected."""

import io
import json
import tempfile
import unittest
import urllib.error
from types import SimpleNamespace
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet

from personal_agent import connection_slots
from personal_agent.agent_runtime import Capabilities
from personal_agent.api_oauth import grant_unsupported
from personal_agent.api_requests import ApiError, ApiRequests
from personal_agent.calendar_oauth import (DRIVE_GRANT, DRIVE_SECRET_NAMESPACE, DRIVE_WRITE_GRANT, CalendarOAuth,
                                           CalendarOAuthError, EncryptedCalendarSecretStore, drive_transport)
from personal_agent.connector_contract import ConnectorRegistry, ConnectorState
from personal_agent.conversation_handoff import ConnectorHandoff
from personal_agent.google_drive_read import DRIVE_CONNECTOR_ID, DRIVE_FILE_SCOPE, DRIVE_READONLY_SCOPE, DRIVE_WRITE_CONNECTOR_ID, DriveHTTPError, GoogleDriveReader
from personal_agent.messages import msg
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.settings_orchestrator import SettingsError

READ, WRITE = 'ya29.drive-read-token-value', 'ya29.drive-write-token-value'
SHEETS = 'https://sheets.googleapis.com/v4/spreadsheets'
DOCS = 'https://docs.googleapis.com/v1/documents'
FILES = 'https://www.googleapis.com/drive/v3/files'
SHEET = 'abcdefghij0123456789'


class Provider:
    def __init__(self, answer=None, status=200):
        self.calls, self.answer, self.status = [], answer or {'spreadsheetId': SHEET}, status

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        return self.status, {}, json.dumps(self.answer).encode()


class Slot(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = QuickStore(Path(temporary.name))
        self.work = self.store.enqueue('Save the table', 'save')
        self.provider = Provider()

    def call(self, method, url, body='{}', *, writable=True):
        slot = (connection_slots._slot('google-drive', lambda: READ, writable=True, write_token=lambda: WRITE) if writable
                else connection_slots._slot('google-drive', lambda: READ))
        api = ApiRequests(self.store, self.work, transport=self.provider, connections=lambda: {'google-drive': slot})
        args = {'slot': 'google-drive', 'method': method, 'url': url}
        return api.call({**args, 'effect': 'read'} if method == 'GET' else {**args, 'body': body, 'effect': 'write'})

    def test_without_the_write_connection_the_change_names_it_and_nothing_is_sent(self):
        with self.assertRaises(ApiError) as caught:
            self.call('POST', SHEETS, writable=False)
        self.assertEqual((caught.exception.code, caught.exception.requires), ('api_read_only', DRIVE_WRITE_CONNECTOR_ID))
        self.assertEqual(self.provider.calls, [])

    def test_creating_and_filling_a_sheet_spends_only_the_write_token(self):
        for method, url in (('POST', SHEETS), ('PUT', f'{SHEETS}/{SHEET}/values/A1:C5?valueInputOption=USER_ENTERED'),
                            ('POST', f'{SHEETS}/{SHEET}/values/A1:append?valueInputOption=RAW'),
                            ('POST', f'{SHEETS}/{SHEET}:batchUpdate'), ('POST', DOCS), ('POST', f'{DOCS}/{SHEET}:batchUpdate'),
                             ('PATCH', f'{FILES}/{SHEET}')):
            with self.subTest(url=url):
                self.call(method, url)
                sent = self.provider.calls[-1]
                self.assertEqual((sent[0], sent[1], sent[2]['Authorization']), (method, url, 'Bearer ' + WRITE))

    def test_a_read_keeps_the_read_token(self):
        self.call('GET', f'{SHEETS}/{SHEET}/values/A1:C5')
        self.assertEqual(self.provider.calls[-1][2]['Authorization'], 'Bearer ' + READ)

    def test_sharing_permanent_deletion_and_other_paths_are_refused_unsent(self):
        for method, url in (('POST', f'{FILES}/{SHEET}/permissions'), ('DELETE', f'{FILES}/{SHEET}'),
                            ('PATCH', f'{FILES}/{SHEET}/permissions/1'), ('DELETE', f'{FILES}/trash'),
                            ('POST', 'https://www.googleapis.com/drive/v3/drives'),
                            ('POST', 'https://www.googleapis.com/upload/drive/v3/files?uploadType=media'),
                            ('POST', 'https://www.googleapis.com/gmail/v1/users/me/messages/send')):
            with self.subTest(url=url), self.assertRaises(ApiError):
                self.call(method, url)
        self.assertEqual(self.provider.calls, [])


class Grant(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = self.store = QuickStore(Path(temporary.name))
        self.registry = ConnectorRegistry(store, ())
        self.oauth = CalendarOAuth(
            EncryptedCalendarSecretStore(store, Fernet.generate_key(), namespace=DRIVE_SECRET_NAMESPACE),
            'client-id', 'http://localhost:8787/oauth/drive/callback', registry=self.registry, allow_localhost=True,
            grants=(DRIVE_GRANT, DRIVE_WRITE_GRANT))

    def complete(self, scope, grant=DRIVE_WRITE_GRANT, asked=DRIVE_FILE_SCOPE, token=WRITE):
        query = parse_qs(urlparse(self.oauth.begin_oauth('local-owner', grant=grant)['authorization_url']).query)
        self.assertEqual(query['scope'], [asked])
        self.assertEqual(query['include_granted_scopes'], ['false'])
        return self.oauth.complete_oauth('local-owner', {'state': query['state'][0], 'code': 'one-time'}, lambda _: {
            'access_token': token, 'refresh_token': 'refresh', 'expires_in': 3600, 'token_type': 'Bearer', 'scope': scope})

    def state(self, connector_id):
        return self.registry.status('local-owner', connector_id).state

    def test_consent_connects_only_the_write_grant(self):
        self.complete(DRIVE_FILE_SCOPE)
        self.assertEqual(self.state(DRIVE_WRITE_CONNECTOR_ID), ConnectorState.CONNECTED)
        self.assertEqual(self.state(DRIVE_CONNECTOR_ID), ConnectorState.DISCONNECTED)

    def built(self):
        service = type('Service', (), {'connector_registry': self.registry, 'calendar_oauth': None, 'gmail': None,
                                       'drive_oauth': self.oauth, 'drive_read_token_exchange': None})()
        return connection_slots.build(service, 'local-owner')

    def token(self, resolve):
        return resolve()[0]

    def test_the_slot_follows_whichever_grants_are_connected(self):
        self.assertNotIn('google-drive', self.built())
        self.complete(DRIVE_FILE_SCOPE)
        slot = self.built()['google-drive']
        self.assertFalse(slot['read_only'])
        self.assertEqual((self.token(slot['token']), self.token(slot['write_token'])), (WRITE, WRITE))
        self.complete(DRIVE_READONLY_SCOPE, DRIVE_GRANT, DRIVE_READONLY_SCOPE, READ)
        slot = self.built()['google-drive']
        self.assertEqual((self.token(slot['token']), self.token(slot['write_token'])), (READ, WRITE))
        self.oauth.disconnect('local-owner', lambda *_: None, grant=DRIVE_WRITE_GRANT)
        slot = self.built()['google-drive']
        self.assertTrue(slot['read_only'])
        self.assertEqual((self.token(slot['token']), slot['write_token']), (READ, None))

    @staticmethod
    def refused(_):
        raise urllib.error.HTTPError('https://oauth2.googleapis.com/token', 400, 'Bad Request', {},
                                     io.BytesIO(b'{"error": "invalid_grant"}'))

    def shortcut(self, name, opener, **args):
        store = self.store
        reader = GoogleDriveReader(drive_transport(self.oauth, 'local-owner', self.refused, opener=opener))
        caps = Capabilities(store, None, {}, None, store.enqueue('Read it', name + json.dumps(args)), {}, drive=reader)
        return caps._run_drive(name, name, args, None, False)

    def test_with_only_the_write_grant_the_shortcuts_reach_its_files_and_never_claim_absence(self):
        self.complete(DRIVE_FILE_SCOPE)
        sent = []

        def found(url, headers):
            sent.append(headers['Authorization'])
            return json.dumps({'files': [{'id': SHEET, 'name': 'Table', 'mimeType': 'text/plain'}]}).encode()

        def missing(url, headers):
            raise DriveHTTPError(404)
        result = self.shortcut('drive_search', found, query='Table')
        self.assertEqual((len(result['files']), sent), (1, ['Bearer ' + WRITE]))
        self.assertIn(DRIVE_CONNECTOR_ID, result['coverage'])
        for result in (self.shortcut('drive_search', lambda *_: b'{"files": []}', query='Older'),
                       self.shortcut('drive_read', missing, file_id=SHEET)):
            self.assertEqual((result['needs_setup'], result['requires']), (True, DRIVE_CONNECTOR_ID))

    def test_a_rejected_write_grant_parks_the_read_for_that_same_connection(self):
        self.complete(DRIVE_FILE_SCOPE)

        def rejected(url, headers):
            raise DriveHTTPError(401)
        service = AgentService(self.store)
        service.connector_handoff = ConnectorHandoff(self.store, self.registry, token_owner=lambda _: 'local-owner')
        # The first read sees the rejection; a later one finds the connection already waiting for a new sign-in.
        for attempt in ('first', 'later'):
            with self.subTest(attempt):
                result = self.shortcut('drive_search', rejected, query=attempt)
                self.assertEqual(result['requires'], DRIVE_WRITE_CONNECTOR_ID)
                work = self.store.enqueue('Read my table', attempt)
                caps = SimpleNamespace(memo={'read': result})
                self.assertEqual(service.connector_read_need(caps, work), DRIVE_WRITE_CONNECTOR_ID)

    def test_the_read_grant_is_used_and_trusted_when_it_is_connected(self):
        self.complete(DRIVE_FILE_SCOPE)
        self.complete(DRIVE_READONLY_SCOPE, DRIVE_GRANT, DRIVE_READONLY_SCOPE, READ)
        sent = []

        def none(url, headers):
            sent.append(headers['Authorization'])
            return b'{"files": []}'
        result = self.shortcut('drive_search', none, query='Older')
        self.assertEqual((result['files'], sent), ([], ['Bearer ' + READ]))
        self.assertNotIn('coverage', result)

    def test_a_wider_scope_is_refused(self):
        with self.assertRaises(CalendarOAuthError):
            self.complete('https://www.googleapis.com/auth/drive')
        self.assertEqual(self.state(DRIVE_WRITE_CONNECTOR_ID), ConnectorState.DISCONNECTED)

    def test_disconnecting_write_keeps_the_read_connection_usable(self):
        self.complete(DRIVE_READONLY_SCOPE, DRIVE_GRANT, DRIVE_READONLY_SCOPE)
        self.complete(DRIVE_FILE_SCOPE)
        self.oauth.disconnect('local-owner', lambda *_: None, grant=DRIVE_WRITE_GRANT)
        self.assertEqual(self.state(DRIVE_WRITE_CONNECTOR_ID), ConnectorState.DISCONNECTED)
        self.assertFalse(self.oauth.credential_current('local-owner', grant=DRIVE_WRITE_GRANT))
        self.assertEqual(self.state(DRIVE_CONNECTOR_ID), ConnectorState.CONNECTED)
        self.assertTrue(self.oauth.credential_current('local-owner', grant=DRIVE_GRANT))


class UnsupportedGrant(unittest.TestCase):
    SPEC = {'token_url': 'https://issuer.example/token', 'client_auth': 'body', 'scope': ['records.read']}
    DRAFT = {'name': 'records', 'hosts': ['records.example'], 'header': 'Authorization', 'scheme': 'Bearer', 'money': False,
             'note': 'Records', 'subject_field': None, 'subject_value': None,
             'probe': {'url': 'https://records.example/check', 'required_fields': ['$.result']}, 'oauth': SPEC}

    def propose(self, answer, status=400):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store = QuickStore(Path(temporary.name))
        service = AgentService(store)
        self.provider = service.api_input_transport = Provider(answer, status)
        work = store.enqueue('Connect the records service', 'records')
        settings = service.settings_orchestrator
        try:
            return settings.propose(service.settings_owner(store.job(work)), 'web', 'api_connections', 'connect',
                                    json.dumps(self.DRAFT), work_id=work)
        finally:
            self.drafts = settings._drafts()

    def test_the_owner_is_never_asked_when_the_service_cannot_accept_it(self):
        with self.assertRaises(SettingsError) as caught:
            self.propose({'error': 'unsupported_grant_type'})
        self.assertEqual(str(caught.exception), msg('api_input.grant_unsupported'))
        self.assertEqual(self.drafts, {})
        self.assertEqual(len(self.provider.calls), 1)

    def test_refused_placeholders_still_lead_to_the_owner(self):
        self.assertTrue(self.propose({'error': 'invalid_client'}, 401)['draft_id'])

    def test_an_unreachable_or_odd_answer_decides_nothing(self):
        def broken(*_):
            raise TimeoutError
        self.assertFalse(grant_unsupported(self.SPEC, broken))
        self.assertFalse(grant_unsupported(self.SPEC, lambda *_: (200, {}, b'[]')))
        self.assertFalse(grant_unsupported(self.SPEC, lambda *_: (500, {}, b'<html>')))


if __name__ == '__main__':
    unittest.main()
