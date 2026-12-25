"""CONNECT-CODE-01 (#1380) slice 2: code-run secret sets, model-free.

The owner enters named values on the existing one-time input page; code_run
receives them masked (or, when declared in_code, as real values limited to the
set's hosts) and may send only reads.  No service is named: the fixtures are a
synthetic API at example hosts.
"""
import json
import os
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest import mock

from personal_agent import api_input, api_requests, code_run, issued_tokens, phone_input
from personal_agent.api_credentials import ApiCredentials, credential_values
from personal_agent.api_requests import ApiError, slots
from personal_agent.browser_jar import MemoryKey
from personal_agent.code_run import CodeRunError, CodeRunner
from personal_agent.messages import msg
from test_code_run import FakeProcess
from test_phone_input import PhoneInputServiceCase

HOST = 'api.example.com:9443'
CODE_SET = {'name': 'example-broker', 'hosts': [HOST], 'money': True, 'note': 'Read-only account data',
            'fields': [{'name': 'APP_KEY', 'label': 'App key', 'use': 'header_or_body'},
                       {'name': 'APP_SECRET', 'label': 'App secret', 'use': 'header_or_body'},
                       {'name': 'ACCOUNT', 'label': 'Account number', 'use': 'in_code'}],
            'reads': [f'POST {HOST}/oauth2/token']}
VALUES = {'APP_KEY': 'key-value-0001', 'APP_SECRET': 'secret-value-0002', 'ACCOUNT': '12345678-01'}


def code_run_arguments(hosts):
    from personal_agent.code_run import _arguments
    return _arguments({'code': 'print(1)', 'hosts': hosts})[2]


class Validation(unittest.TestCase):
    def test_named_fields_are_a_credential_shape(self):
        self.assertEqual(credential_values(VALUES), tuple(VALUES.values()))
        # #1380 live: an account product code such as "01" is a valid value of a code-run set.
        self.assertEqual(credential_values({'PRODUCT_CODE': '01'}), ('01',))
        for bad in ({'app_key': 'x' * 8}, {'APP_KEY': ''}, {'APP_KEY': 'a\nb'}, {f'K{i}': 'x' * 8 for i in range(9)}):
            with self.subTest(bad=list(bad)[:2]), self.assertRaises(ValueError):
                credential_values(bad)
        with self.assertRaises(ValueError):
            credential_values('short')  # a single-secret slot keeps its 8-character floor

    def test_code_set_rejects_reads_off_its_hosts_and_bad_fields(self):
        api_requests.code_set(CODE_SET, [HOST])
        cases = [{**CODE_SET, 'reads': ['POST other.example.net/token']},
                 {**CODE_SET, 'reads': ['DELETE api.example.com:9443/orders']},
                 {**CODE_SET, 'fields': [{'name': 'APP_KEY', 'label': 'x', 'use': 'anywhere'}]},
                 {**CODE_SET, 'fields': CODE_SET['fields'] + [CODE_SET['fields'][0]]}]
        for case in cases:
            with self.subTest(case=str(case)[-60:]), self.assertRaises(ApiError):
                api_requests.code_set(case, [HOST])

    def test_local_and_private_hosts_are_refused(self):
        # #1445: a set's values reach code that calls its hosts; a local address would reach the owner's Mac.
        for host in ('127.0.0.1:8787', 'localhost:8787', '[::1]:9000', 'printer.local', 'nas.internal', '10.0.0.5'):
            with self.subTest(host=host), self.assertRaises(ApiError) as caught:
                api_requests.code_set({'fields': ['APP_KEY']}, [host])
            self.assertIn('내부 주소', str(caught.exception))
        for host in ('printer.local', 'localhost'):
            with self.subTest(host=host), self.assertRaises(CodeRunError):
                code_run_arguments(host)
        self.assertEqual(code_run_arguments('api.example.com'), ['api.example.com'])

    def test_mechanical_differences_are_normalized(self):
        loose = {'fields': ['app-key', {'name': 'app secret', 'description': 'ignored', 'label': '앱 시크릿 ' * 6},
                            {'name': 'ACCOUNT', 'use': 'in_code'}],
                 'reads': [f'post https://{HOST}/oauth2/token']}
        result = api_requests.code_set(loose, [HOST])
        self.assertEqual([item['name'] for item in result['fields']], ['APP_KEY', 'APP_SECRET', 'ACCOUNT'])
        self.assertEqual([item['use'] for item in result['fields']], ['header_or_body', 'header_or_body', 'in_code'])
        self.assertEqual(result['fields'][0]['label'], 'APP_KEY')
        self.assertEqual(result['reads'], [f'POST {HOST}/oauth2/token'])

    def test_refusals_name_the_item_and_reason(self):
        cases = [({'fields': [{'name': 'APP_KEY'}, {'name': '1bad'}]}, 'fields[1].name'),
                 ({'fields': [{'name': 'APP_KEY', 'use': 'query'}]}, 'fields[0].use'),
                 ({'fields': [{'name': 'APP_KEY', 'label': 'x' * 81}]}, 'fields[0].label'),
                 ({'fields': ['A_KEY'], 'reads': ['GET api.example.com:9443/v1']}, 'reads[0]'),
                 ({'fields': ['A_KEY'], 'reads': ['POST other.example.net/token']}, 'other.example.net')]
        for value, expected in cases:
            with self.subTest(expected=expected), self.assertRaises(ApiError) as caught:
                api_requests.code_set(value, [HOST])
            self.assertIn(expected, str(caught.exception))

    def test_draft_defaults_optional_keys_and_names_unknown_ones(self):
        store = types.SimpleNamespace(config=lambda key, default=None: {}, secret_items=lambda prefix: {})
        with mock.patch('personal_agent.api_input.redact_known_secrets', lambda store, text, public=(): text):
            canonical = json.loads(api_input.value(store, json.dumps(
                {'name': 'Example_Broker', 'hosts': f'https://{HOST}/v1', 'fields': ['APP_KEY']})))
            self.assertEqual(canonical['hosts'], [HOST])
            self.assertEqual((canonical['name'], canonical['money'], canonical['reads'], canonical['note']),
                             ('example-broker', True, [], ''))
            with self.assertRaises(ValueError) as caught:
                api_input.value(store, json.dumps({**CODE_SET, 'endpoint': 'x'}))
            self.assertIn('endpoint', str(caught.exception))

    def test_input_draft_is_canonical_and_public_only(self):
        store = types.SimpleNamespace(config=lambda key, default=None: {}, secret_items=lambda prefix: {})
        with mock.patch('personal_agent.api_input.redact_known_secrets', lambda store, text, public=(): text):
            canonical = json.loads(api_input.value(store, json.dumps(CODE_SET)))
            self.assertEqual(canonical['reads'], CODE_SET['reads'])
            self.assertTrue(api_input.code_draft(canonical))
            with self.assertRaises(ValueError):
                api_input.value(store, json.dumps({**CODE_SET, 'probe': {}}))


class Storage(unittest.TestCase):
    def setUp(self):
        import pathlib
        import tempfile
        from personal_agent.quickstart_store import QuickStore
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = QuickStore(str(pathlib.Path(temp.name) / 'data'))
        self.store.api_slot_key = MemoryKey()

    def save(self, **changes):
        data = {**CODE_SET, **changes}
        return api_requests.save_slot(self.store, data['name'], data['hosts'], dict(VALUES), note=data['note'],
                                      money=data['money'], encrypted=True,
                                      code={'fields': data['fields'], 'reads': data['reads']})

    def test_a_saved_function_library_is_listed_with_its_set(self):
        # #1486: the next request on this set finds what worked last time, by name and signature.
        from personal_agent.procedures import ProcedureLibrary
        self.save()
        self.assertNotIn('saved functions', api_requests.context_line(self.store))
        library = ProcedureLibrary(self.store)
        library.propose('w1', 'example-broker', 'def holdings(account):\n    """Holdings."""\n',
                        [{'name': 'holdings', 'signature': '(account)', 'doc': 'Holdings of one account.'}])
        library.settle('w1', True)
        line = api_requests.context_line(self.store)
        self.assertIn('saved functions v1 (import lib_example_broker; ref procedure:', line)
        self.assertIn('holdings(account) - Holdings of one account.]', line)

    def test_saved_set_is_code_only_and_listed_by_environment_name(self):
        described = self.save()
        self.assertEqual(described['env'], {'EXAMPLE_BROKER_APP_KEY': 'header_or_body',
                                            'EXAMPLE_BROKER_APP_SECRET': 'header_or_body',
                                            'EXAMPLE_BROKER_ACCOUNT': 'in_code'})
        slot = slots(self.store)['example-broker']
        self.assertEqual(slot['kind'], 'code')
        line = api_requests.context_line(self.store)
        self.assertIn('code_run secrets only', line)
        self.assertNotIn('key-value-0001', line)
        # #1504: a worker reads what Still enforces, never the setup-time note that can go stale.
        self.assertIn('sent once after the owner approves', line)
        self.assertNotIn('Read-only account data', line)
        # #1566: an add-only redraft must repeat the stored money flag, so the worker sees it.
        self.assertIn('money: true', line)
        with self.assertRaises(ApiError) as caught:
            api_requests.ApiRequests(self.store, 'work').call(
                {'slot': 'example-broker', 'url': f'https://{HOST}/v1/balance', 'method': 'GET', 'effect': 'read'})
        self.assertEqual(caught.exception.code, 'api_slot_code_only')
        # #983: the refusal names the tool and the library module that take this set instead.
        self.assertIn('code_run', str(caught.exception))
        self.assertIn('lib_example_broker', str(caught.exception))
        self.assertIn('packages에 넣지 않고 import lib_example_broker', str(caught.exception))
        self.assertIn('name==1.2.3', str(caught.exception))

    def test_each_kind_has_its_own_line_headed_for_its_tool(self):
        # #983: a code-run set listed under the api_request header was sent through api_request.
        def headed(line, tool):
            return line.split(':', 1)[0].split('(', 1)[1].split(';', 1)[0].startswith(tool)
        self.save()
        only_code = api_requests.context_line(self.store).split('\n')
        self.assertEqual(len(only_code), 1)
        self.assertTrue(headed(only_code[0], 'code_run'))
        self.assertIn('example-broker', only_code[0])
        api_requests.save_slot(self.store, 'example-weather', ['weather.example.com'], 'weather-value-0003')
        both = api_requests.context_line(self.store).split('\n')
        self.assertEqual(len(both), 2)
        api_line, code_line = both
        self.assertTrue(headed(api_line, 'api_request'))
        self.assertTrue(headed(code_line, 'code_run'))
        self.assertIn('example-weather (weather.example.com', api_line)
        self.assertNotIn('example-broker', api_line)
        self.assertNotIn('code_run secrets only', api_line)
        self.assertIn('example-broker (api.example.com:9443) [code_run secrets only', code_line)
        self.assertNotIn('example-weather', code_line)
        self.assertNotIn('weather-value-0003', '\n'.join(both))
        api_requests.remove_slot(self.store, 'example-broker')
        only_api = api_requests.context_line(self.store).split('\n')
        self.assertEqual(len(only_api), 1)
        self.assertTrue(headed(only_api[0], 'api_request'))

    def test_values_must_match_the_declared_fields_and_stay_encrypted(self):
        with self.assertRaises(ApiError):
            api_requests.save_slot(self.store, 'example-broker', [HOST], {'APP_KEY': 'key-value-0001'}, encrypted=True,
                                   note='', money=True, code={'fields': CODE_SET['fields'], 'reads': []})
        with self.assertRaises(ApiError):
            api_requests.save_slot(self.store, 'example-broker', [HOST], dict(VALUES), encrypted=False,
                                   note='', money=True, code={'fields': CODE_SET['fields'], 'reads': []})
        self.save()
        slot = slots(self.store)['example-broker']
        self.assertEqual(ApiCredentials(self.store).read('example-broker', slot), VALUES)
        self.assertTrue(set(VALUES.values()) <= set(api_requests.encrypted_secret_values(self.store)))

    def test_short_values_are_stored_but_not_redacted(self):
        from personal_agent.current_context import redact_known_secrets
        api_requests.save_slot(self.store, 'short-set', [HOST], {'APP_KEY': VALUES['APP_KEY'], 'PRODUCT': '01'},
                               note='', money=True, encrypted=True,
                               code={'fields': ['APP_KEY', {'name': 'PRODUCT', 'use': 'in_code'}], 'reads': []})
        text = redact_known_secrets(self.store, f"key={VALUES['APP_KEY']} year=2001 product=01")
        self.assertEqual(text, 'key=[redacted] year=2001 product=01')

    def test_a_short_value_does_not_garble_an_api_response(self):
        """#368 live: a stored "01" was replaced in every API response, so Gmail ids reached the AI as
        ``1a17[redacted]b50b38a121``; the AI read them back and got HTTP 400.  Long values stay redacted."""
        import json
        from personal_agent.connection_slots import _slot
        api_requests.save_slot(self.store, 'short-set', [HOST], {'APP_KEY': VALUES['APP_KEY'], 'PRODUCT': '01'},
                               note='', money=True, encrypted=True,
                               code={'fields': ['APP_KEY', {'name': 'PRODUCT', 'use': 'in_code'}], 'reads': []})
        body = {'messages': [{'id': '1a1701b50b38a121'}], 'echo': VALUES['APP_KEY']}
        transport = lambda method, url, headers, data, timeout: (200, {}, json.dumps(body).encode())
        held = {'gmail': _slot('gmail', lambda: 'ya29.connection-access-token-value')}
        result = api_requests.ApiRequests(self.store, 'work', transport=transport, connections=lambda: held).call(
            {'slot': 'gmail', 'url': 'https://gmail.googleapis.com/gmail/v1/users/me/messages', 'effect': 'read'})
        text = json.dumps(result)
        self.assertIn('1a1701b50b38a121', text, 'the id reaches the AI whole')
        self.assertNotIn(VALUES['APP_KEY'], text)
        self.assertIn('[redacted]', text)

    def test_changing_reviewed_reads_rebinds_the_stored_values(self):
        self.save()
        slot = dict(slots(self.store)['example-broker'])
        slot['reads'] = [f'POST {HOST}/v1/orders']
        with self.assertRaises(ValueError):
            ApiCredentials(self.store).read('example-broker', slot)

    def runner(self, process):
        return CodeRunner(self.store, 'work-1', popen=lambda *a, **k: process, node='/usr/bin/node',
                          install=lambda store, node: store.root)

    def test_masked_values_reviewed_reads_and_in_code_values(self):
        self.save()
        process = FakeProcess(requests=[
            {'method': 'POST', 'host': HOST, 'path': '/oauth2/token'},
            {'method': 'GET', 'host': HOST, 'path': '/v1/balance/12345678-01'},
            {'method': 'POST', 'host': HOST, 'path': '/v1/orders'},
            {'method': 'GET', 'host': 'public.example.org', 'path': '/'}],
            result={'stdout': 'balance for 12345678-01', 'stderr': ''})
        result = self.runner(process).run({'code': 'print(1)', 'hosts': '', 'secrets': 'example-broker'})
        self.assertEqual([item['allow'] for item in process.decisions], [True, True, False, False])
        masked = {item['name']: item for item in process.config['masked']}
        self.assertEqual(set(masked), {'EXAMPLE_BROKER_APP_KEY', 'EXAMPLE_BROKER_APP_SECRET'})
        self.assertEqual(masked['EXAMPLE_BROKER_APP_KEY']['injectHosts'], ['api.example.com'])
        self.assertEqual(process.config['env']['EXAMPLE_BROKER_ACCOUNT'], '12345678-01')
        self.assertNotIn('EXAMPLE_BROKER_APP_KEY', process.config['env'])
        self.assertEqual(process.config['allowedDomains'], [HOST])
        # Stored values never come back: not in output, not in the request log, not in Evidence.
        self.assertNotIn('12345678-01', result['stdout'])
        self.assertNotIn('12345678-01', json.dumps(result['requests']))
        self.assertEqual(result['secrets'], ['example-broker'])

    def test_in_code_values_keep_the_run_on_the_set_hosts(self):
        self.save()
        with self.assertRaises(CodeRunError) as caught:
            self.runner(FakeProcess()).run({'code': 'print(1)', 'hosts': 'public.example.org', 'secrets': 'example-broker'})
        self.assertEqual(caught.exception.code, 'code_run_argument_invalid')

    def test_masked_only_sets_may_add_public_hosts(self):
        values = {key: VALUES[key] for key in ('APP_KEY', 'APP_SECRET')}
        api_requests.save_slot(self.store, 'example-broker', [HOST], values, note='', money=True, encrypted=True,
                               code={'fields': CODE_SET['fields'][:2], 'reads': []})
        process = FakeProcess(result={'stdout': '', 'stderr': ''})
        self.runner(process).run({'code': 'print(1)', 'hosts': 'public.example.org', 'secrets': 'example-broker'})
        self.assertEqual(process.config['allowedDomains'], [HOST, 'public.example.org'])

    def test_a_bare_set_host_covers_its_other_ports(self):
        api_requests.save_slot(self.store, 'bare-set', ['api.example.com'], {'APP_KEY': VALUES['APP_KEY']}, note='',
                               money=True, encrypted=True,
                               code={'fields': [{'name': 'APP_KEY', 'label': 'k', 'use': 'header_or_body'}],
                                     'reads': ['POST api.example.com/oauth2/token']})
        process = FakeProcess(requests=[
            {'method': 'POST', 'host': 'api.example.com:9443', 'path': '/oauth2/token'},
            {'method': 'GET', 'host': 'api.example.com:9443', 'path': '/v1/balance'},
            {'method': 'POST', 'host': 'api.example.com:9443', 'path': '/v1/orders'},
            {'method': 'GET', 'host': 'other.example.com:9443', 'path': '/'}],
            result={'stdout': '', 'stderr': ''})
        self.runner(process).run({'code': 'print(1)', 'secrets': 'bare-set'})
        self.assertEqual([item['allow'] for item in process.decisions], [True, True, False, False])
        # A refusal names what is allowed, so the worker can correct a path instead of giving up.
        self.assertIn('POST api.example.com/oauth2/token', process.decisions[2]['reason'])
        self.assertIn('api.example.com', process.decisions[3]['reason'])

    def test_a_replaced_or_removed_run_state_token_stays_redacted(self):
        """Codex review on #259: a rotated access token in saved run state is retired, not forgotten."""
        from personal_agent.api_credentials import ApiCredentials
        from personal_agent.current_context import redact_known_secrets
        self.save()
        slot = api_requests.slots(self.store)['example-broker']
        old, new = 'old-access-token-' + 'a' * 20, 'new-access-token-' + 'b' * 20
        credentials = ApiCredentials(self.store)
        self.assertTrue(credentials.write_state('example-broker', slot, json.dumps({'access_token': old})))
        self.assertTrue(credentials.write_state('example-broker', slot, json.dumps({'access_token': new})))
        self.assertEqual(redact_known_secrets(self.store, f'token {old} then {new}'), 'token [redacted] then [redacted]')
        api_requests.remove_slot(self.store, 'example-broker')
        self.assertEqual(redact_known_secrets(self.store, f'later {new}'), 'later [redacted]')

    def test_an_unreadable_credential_keeps_the_slot_for_a_later_removal(self):
        """Codex review on #259: retirement runs before the slot's metadata goes, so a retry still finds it."""
        from personal_agent.api_credentials import ApiCredentials, CredentialError
        self.save()
        with mock.patch.object(ApiCredentials, 'values', side_effect=CredentialError()):
            with self.assertRaises(CredentialError):
                api_requests.remove_slot(self.store, 'example-broker')
        self.assertIn('example-broker', api_requests.slots(self.store))
        # An unreadable OAuth token cache stops the removal the same way (Codex review on #259).
        slot = dict(api_requests.slots(self.store)['example-broker'])
        cache = 'api_credential:' + 'c' * 48
        self.store.secret(cache, 'cache-ciphertext')
        real = ApiCredentials.values
        def cache_unreadable(credentials, records):
            if cache in records:
                raise CredentialError()
            return real(credentials, records)
        with mock.patch.object(api_requests, 'slots', lambda store: {'example-broker': {**slot, 'token_cache': {'reference': cache}}}), \
                mock.patch.object(ApiCredentials, 'values', cache_unreadable):
            with self.assertRaises(CredentialError):
                api_requests.remove_slot(self.store, 'example-broker')
        self.assertIn('example-broker', api_requests.slots(self.store))
        self.assertTrue(api_requests.remove_slot(self.store, 'example-broker'))
        self.assertNotIn('example-broker', api_requests.slots(self.store))

    def test_run_state_persists_encrypted_and_its_token_is_redacted(self):
        # #1380 live: each run requested a new token and the vendor refused the second within a minute.
        self.save()
        token = 'access-token-' + 'x' * 40
        seen = []

        class Writer(FakeProcess):
            def _lines(inner):
                path = inner.config['env']['EXAMPLE_BROKER_STATE_FILE']
                with open(path, encoding='utf-8') as handle:
                    seen.append(handle.read())
                with open(path, 'w', encoding='utf-8') as handle:
                    json.dump({'access_token': token, 'expires_at': '2026-10-13 09:00:00'}, handle)
                yield from FakeProcess._lines(inner)

        first = self.runner(Writer(result={'stdout': f'issued {token} ok', 'stderr': ''})).run(
            {'code': 'print(1)', 'secrets': 'example-broker'})
        self.assertEqual(first['state_saved'], {'example-broker': True})
        self.assertEqual(first['stdout'], 'issued [redacted] ok', 'a saved token is redacted like a stored value')
        self.runner(Writer(result={'stdout': '2026-10-13 09:00:00', 'stderr': ''})).run(
            {'code': 'print(1)', 'secrets': 'example-broker'})
        self.assertEqual(seen[0], '{}')
        self.assertEqual(json.loads(seen[1])['access_token'], token, 'the next run reads the saved state')
        self.assertNotIn(token, json.dumps(self.store.secret_items('api_credential_state:')), 'stored encrypted')
        # Changed set metadata does not hand over an older state; removing the set removes it.
        self.save(reads=[])
        third = Writer(result={'stdout': '', 'stderr': ''})
        self.runner(third).run({'code': 'print(1)', 'secrets': 'example-broker'})
        self.assertEqual(seen[2], '{}')
        api_requests.remove_slot(self.store, 'example-broker')
        self.assertEqual(self.store.secret_items('api_credential_state:'), {})

    def test_the_ai_is_told_what_the_state_holds(self):
        # #2030: names only, so code outside the saved library finds the saved token and its expiry.
        self.save()
        token = 'access-token-' + 'x' * 40

        class Saver(FakeProcess):
            def _lines(inner):
                Path(inner.config['env']['EXAMPLE_BROKER_STATE_FILE']).write_text(json.dumps(
                    {'access_token': token, 'expires_at': 1, 'a value used as a key ' + token: 1}), encoding='utf-8')
                yield from FakeProcess._lines(inner)
        self.assertNotIn('now holds', api_requests.context_line(self.store))
        self.runner(Saver(result={'stdout': '', 'stderr': ''})).run({'code': 'print(1)', 'secrets': 'example-broker'})
        line = api_requests.context_line(self.store)
        self.assertIn('EXAMPLE_BROKER_STATE_FILE now holds: access_token, expires_at;', line)
        self.assertNotIn(token, line)

    def test_a_repeated_sign_in_gets_the_token_already_issued(self):
        # #2034 live: code written anew signed in again while the last token was valid, and the service refused.
        self.save()
        now = [1_000_000.0]
        cache = issued_tokens.IssuedTokens(clock=lambda: now[0])
        token = 'issued-token-' + 'x' * 40
        body = json.dumps({'grant_type': 'client_credentials', 'appkey': '{{EXAMPLE_BROKER_APP_KEY}}'})

        def sign_in(text=body, path='/oauth2/token'):
            return {'method': 'POST', 'protocol': 'https:', 'host': HOST, 'port': 9443, 'path': path, 'query': '',
                    'bodyText': text, 'headers': [], 'headersComplete': True}

        def run(*requests, status=200, reply=None, refused=False, **result):
            """One run; the service answers each sign-in that goes out with ``reply``."""
            reply = json.dumps({'access_token': token, 'expires_in': 86400}) if reply is None else reply

            class Service(FakeProcess):
                def _lines(inner):
                    for index, request in enumerate(inner._requests, 1):
                        yield json.dumps({'type': 'request', 'id': index, **request}) + '\n'
                        while len(inner.decisions) < index:  # the host reads on another thread
                            time.sleep(0.001)
                        ask = inner.decisions[-1].get('token') or {}
                        if ask.get('keep'):
                            fell_back = refused and bool(ask.get('fallback'))
                            yield json.dumps({'type': 'token', 'id': index, 'status': 403 if refused else status,
                                              **({'fallback': True} if fell_back else {'body': reply})}) + '\n'
                    yield json.dumps({'type': 'result', 'exit': 0, 'timedOut': False, 'stdout': '', 'stderr': '', **result}) + '\n'
            process = Service(requests=requests)
            with mock.patch.object(issued_tokens, 'ISSUED', cache):
                outcome = self.runner(process).run({'code': 'print(1)', 'secrets': 'example-broker'})
            return [item.get('token') for item in process.decisions], outcome

        asked, outcome = run(sign_in(), stdout=f'got {token}')
        self.assertEqual(asked, [{'keep': True}], 'the first sign-in goes to the service')
        self.assertNotIn(token, outcome['stdout'], 'an issued token stays out of the output even when it was not saved')

        now[0] += 300  # the next round, with the body's fields in another order
        asked, outcome = run(sign_in(json.dumps({'appkey': '{{EXAMPLE_BROKER_APP_KEY}}', 'grant_type': 'client_credentials'})),
                             stdout=token)
        self.assertEqual(json.loads(asked[0]['answer']), {'access_token': token, 'expires_in': 86100})
        self.assertEqual(outcome['requests'][0]['answered_by'], code_run.HELD_TOKEN)
        self.assertEqual(code_run.evidence(outcome)['requests'][0]['answered_by'], code_run.HELD_TOKEN)
        self.assertEqual(outcome['sources'], [], 'nothing was sent')
        self.assertNotIn(token, outcome['stdout'])

        # Asked again in one run, the service is asked; when it refuses for now the held token stands in.
        asked, outcome = run(sign_in(), sign_in(), refused=True)
        self.assertIn('answer', asked[0])
        self.assertTrue(asked[1]['keep'])
        self.assertIn(token, asked[1]['fallback'])
        self.assertEqual(outcome['requests'][1]['answered_by'], code_run.HELD_TOKEN)

        # Another sign-in, another destination or a body that is no sign-in is never answered from it.
        for other in (sign_in(json.dumps({'grant_type': 'client_credentials', 'appkey': 'another'})),
                      {**sign_in(), 'headers': [['Authorization', 'Basic other']]}, {**sign_in(), 'headersComplete': False},
                      sign_in(json.dumps({'date': '20261217'}))):
            with self.subTest(other=str(other)[-80:]):
                asked, _ = run(other, reply='{}')
                self.assertNotIn('answer', asked[0] or {})

        now[0] += issued_tokens.FRESH_SECONDS
        asked, _ = run(sign_in(), reply='{}', status=401)
        self.assertTrue(asked[0]['keep'], 'a token is asked for again after a while, in case it was withdrawn')
        self.assertEqual(run(sign_in())[0], [{'keep': True}], 'credentials the service refused drop the held token')
        self.assertIn('answer', run(sign_in())[0][0])
        self.save()  # the owner entered the values again
        self.assertEqual(run(sign_in(), reply='{}')[0], [{'keep': True}], 'a token never outlives the set it was issued to')

    def test_sign_ins_made_at_once_reach_the_service_one_at_a_time(self):
        # #2038: each thread of a run signs in as it starts; a service with one token a minute refused the others.
        self.save()
        token = json.dumps({'access_token': 'issued-token-' + 'x' * 40, 'expires_in': 86400})
        request = {'method': 'POST', 'protocol': 'https:', 'host': HOST, 'port': 9443, 'path': '/oauth2/token', 'query': '',
                   'bodyText': json.dumps({'grant_type': 'client_credentials', 'appkey': '{{EXAMPLE_BROKER_APP_KEY}}'}),
                   'headers': [], 'headersComplete': True}

        def run(*replies):
            """Three sign-ins before any answer; the service answers each that goes out with the next of ``replies``."""
            left, sent = list(replies), []

            class Service(FakeProcess):
                def _lines(inner):
                    for index in (1, 2, 3):
                        yield json.dumps({'type': 'request', 'id': index, **request}) + '\n'
                    while len(inner.decisions) < 3 or len(sent) < len(replies):
                        kept = [item['id'] for item in list(inner.decisions) if item['token'].get('keep') and item['id'] not in sent]
                        if not kept:
                            time.sleep(0.001)
                            continue
                        time.sleep(0.05)
                        sent.append(kept[0])
                        status, body = left.pop(0)
                        yield json.dumps({'type': 'token', 'id': kept[0], 'status': status, 'body': body}) + '\n'
                    yield json.dumps({'type': 'result', 'exit': 0, 'timedOut': False, 'stdout': '', 'stderr': ''}) + '\n'
            process = Service()
            with mock.patch.object(issued_tokens, 'ISSUED', issued_tokens.IssuedTokens()):
                self.runner(process).run({'code': 'print(1)', 'secrets': 'example-broker'})
            return sent, {item['id']: 'answer' in item['token'] for item in process.decisions}

        self.assertEqual(run((200, token)), ([1], {1: False, 2: True, 3: True}))
        self.assertEqual(run((503, ''), (200, token)), ([1, 2], {1: False, 2: False, 3: True}),
                         'when the first brought no token the next one goes out')
        with mock.patch.object(code_run, 'SIGN_IN_WAIT_SECONDS', 0):
            sent, answered = run((503, ''), (503, ''), (503, ''))
        self.assertEqual((sorted(sent), set(answered.values())), ([1, 2, 3], {False}), 'a wait always ends')

    def test_only_a_standard_unexpired_token_is_held(self):
        now = [1000.0]
        cache = issued_tokens.IssuedTokens(clock=lambda: now[0])
        for reply in ('', '[]', '{}', '{"access_token": "abc"}', '{"access_token": "abc", "expires_in": "soon"}',
                      '{"access_token": "abc", "expires_in": 60}', '{"access_token": 1, "expires_in": 9000}'):
            with self.subTest(reply=reply):
                self.assertFalse(cache.keep('k', reply))
                self.assertIsNone(cache.held('k'))
        self.assertTrue(cache.keep('k', '{"access_token": "abc", "expires_in": "900"}'))
        now[0] += 900 - issued_tokens.MARGIN_SECONDS
        self.assertIsNone(cache.held('k'))

    def test_a_run_state_linked_to_a_host_file_is_never_read(self):
        # #1126 review: the unsandboxed host reads the state file the code left, so it must not follow a link.
        self.save()
        outside = Path(tempfile.mkdtemp()) / 'host.json'
        outside.write_text(json.dumps({'host_only': 'host-file-value-the-sandbox-cannot-read'}), encoding='utf-8')

        for link in (os.symlink, os.link):
            class Linker(FakeProcess):
                def _lines(inner):
                    path = inner.config['env']['EXAMPLE_BROKER_STATE_FILE']
                    os.remove(path)
                    link(outside, path)
                    yield from FakeProcess._lines(inner)

            with self.subTest(link=link.__name__):
                result = self.runner(Linker(result={'stdout': '', 'stderr': ''})).run(
                    {'code': 'print(1)', 'secrets': 'example-broker'})
                self.assertEqual(result['state_saved'], {'example-broker': False})
                self.assertEqual(self.store.secret_items('api_credential_state:'), {})

    def test_a_run_state_whose_values_cannot_be_known_withholds_the_output(self):
        # #1126 review: a token put in a state too large to save is not a stored value, so it stays unredacted
        # unless the run's own pass sees it; when it cannot, the output is withheld.
        self.save()
        token = 'access-token-' + 'z' * 40
        for label, state in (('too-large', json.dumps({'access_token': token, 'pad': 'p' * 20000})),
                             ('not-json', '{"access_token": "' + token + '"')):
            class Writer(FakeProcess):
                def _lines(inner):
                    Path(inner.config['env']['EXAMPLE_BROKER_STATE_FILE']).write_text(state, encoding='utf-8')
                    yield from FakeProcess._lines(inner)

            with self.subTest(state=label):
                result = self.runner(Writer(result={'stdout': f'issued {token}', 'stderr': token})).run(
                    {'code': 'print(1)', 'secrets': 'example-broker'})
                self.assertTrue(result['output_withheld'])
                self.assertNotIn(token, json.dumps(result))
                self.assertEqual(result['state_saved'], {'example-broker': False})

    def test_an_unknown_set_asks_for_setup(self):
        with self.assertRaises(CodeRunError) as caught:
            self.runner(FakeProcess()).run({'code': 'print(1)', 'secrets': 'missing-set'})
        self.assertEqual((caught.exception.code, caught.exception.requires), ('needs_setup', 'api-slot:missing-set'))

    def test_an_unknown_set_refusal_lists_the_code_sets_by_name_only(self):
        # #1383: a worker guessed set names; the refusal lists the ones a code run can name, or says none.
        for slot_name in list(api_requests.slots(self.store)):
            api_requests.remove_slot(self.store, slot_name)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(FakeProcess()).run({'code': 'print(1)', 'secrets': 'missing-set'})
        self.assertIn('하나도 없어요', str(caught.exception))
        self.save()
        api_requests.save_slot(self.store, 'plain-api', ['api.example.com'], 'plain-api-key-value', encrypted=True)
        with self.assertRaises(CodeRunError) as caught:
            self.runner(FakeProcess()).run({'code': 'print(1)', 'secrets': 'plain-api'})
        text = str(caught.exception)
        self.assertIn('지금 있는 코드 실행용 묶음: example-broker.', text)
        for value in (*VALUES.values(), 'plain-api-key-value'):
            self.assertNotIn(value, text)

    def test_a_port_named_on_a_set_host_keeps_its_reviewed_reads(self):
        api_requests.save_slot(self.store, 'bare-set', ['api.example.com'], {'APP_KEY': VALUES['APP_KEY']}, note='',
                               money=True, encrypted=True,
                               code={'fields': [{'name': 'APP_KEY', 'label': 'k', 'use': 'in_code'}],
                                     'reads': ['POST api.example.com/oauth2/token']})
        process = FakeProcess(requests=[
            {'method': 'POST', 'host': 'api.example.com:9443', 'port': 9443, 'path': '/oauth2/token'}],
            result={'stdout': '', 'stderr': ''})
        self.runner(process).run({'code': 'print(1)', 'hosts': 'api.example.com:9443', 'secrets': 'bare-set'})
        self.assertEqual([item['allow'] for item in process.decisions], [True])
        self.assertEqual(process.config['allowedDomains'], ['api.example.com'])


class FakeApprovals:
    """The Work's per-action approval surface: ``consume`` a granted binding once, ``request`` records the ask."""

    def __init__(self):
        self.granted, self.requested = [], []

    def exact_step_ready(self, binding):
        return binding in self.granted

    def consume(self, binding, db=None):
        if binding in self.granted:
            self.granted.remove(binding)
            return True
        return False

    def request(self, binding, label):
        self.requested.append((binding, label))

    def api_effect_current(self):
        return True


class OwnerApprovedStateChange(Storage):
    """#1456: a state-changing request to a set's host is sent once, only with the owner's exact approval."""

    ORDER = '{"CANO":"12345678-01","PDNO":"360750","ORD_QTY":"2","ORD_UNPR":"25900","KEY":"{{EXAMPLE_BROKER_APP_KEY}}"}'

    def setUp(self):
        super().setUp()
        self.save()
        self.work = self.store.enqueue('360750 2주 25,900원에 예약매수해줘', 'order-1')
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.work,))
        self.approvals = FakeApprovals()

    def run_order(self, body=ORDER, host=HOST, path='/uapi/domestic-stock/v1/trading/order-resv', note='예약 주문을 넣어요'):
        process = FakeProcess(requests=[{'method': 'POST', 'host': host, 'path': path, 'query': '', 'bodyText': body}],
                              result={'stdout': 'ok', 'stderr': ''})
        runner = CodeRunner(self.store, self.work, popen=lambda *a, **k: process, node='/usr/bin/node',
                            install=lambda store, node: store.root, approvals=self.approvals)
        # #953: a state change that asks the owner's approval carries the AI's words.
        return process, runner.run({'code': 'print(1)', 'hosts': '', 'secrets': 'example-broker',
                                    **({'approval_note': note} if note is not None else {})})

    def test_no_approval_is_requested_without_the_ais_words(self):
        """#953 (owner choice 2026-11-17): the run is refused and told to add approval_note; nothing is asked or sent."""
        for note in (None, '  \n '):
            with self.subTest(note=note):
                process, _result = self.run_order(note=note)
                self.assertEqual([item['allow'] for item in process.decisions], [False])
                self.assertIn('approval_note', process.decisions[0]['reason'])
                self.assertEqual(self.approvals.requested, [])
                self.assertEqual(self.dispatches(), [])

    def dispatches(self):
        with self.store.db() as db:
            return [row['status'] for row in db.execute("SELECT status FROM tool_events WHERE tool='api_dispatch'")]

    def test_the_first_run_asks_the_owner_for_exactly_that_request(self):
        process, result = self.run_order()
        self.assertEqual([item['allow'] for item in process.decisions], [False])
        self.assertIn('asked the owner to approve exactly this request', process.decisions[0]['reason'])
        [(binding, label)] = self.approvals.requested
        self.assertEqual(binding['action'], 'code_run')
        self.assertIn('/uapi/domestic-stock/v1/trading/order-resv', label)
        self.assertIn('보낼 요청: POST ', label)
        self.assertIn('"ORD_QTY":"2"', label)
        self.assertIn('{{EXAMPLE_BROKER_APP_KEY}}', label, 'a masked value is shown by its name')
        self.assertNotIn('12345678-01', label, 'a stored value never reaches the approval text')
        self.assertIn('돈이 오가는 요청이에요.', label, 'money is said plainly')
        self.assertNotIn('payment', label, 'no internal effect name')
        self.assertEqual(result['approval_requested'][0]['method'], 'POST')
        kept = code_run.evidence(result)
        self.assertEqual(kept['refused_because'], 'owner-approval-requested')
        self.assertEqual(self.dispatches(), [], 'nothing was sent')

    def test_an_approved_request_is_sent_once_and_never_again(self):
        self.run_order()
        [(binding, _label)] = self.approvals.requested
        self.approvals.granted.append(binding)
        process, result = self.run_order()
        self.assertEqual([item['allow'] for item in process.decisions], [True])
        self.assertEqual(result['effects'], [{'method': 'POST', 'host': HOST, 'path': '/uapi/domestic-stock/v1/trading/order-resv'}])
        self.assertEqual(self.dispatches(), ['observed'])
        self.assertIn('effects', code_run.evidence(result))
        from personal_agent.agent_runtime import EFFECT_CHANGED, record_effect
        self.assertEqual(record_effect('code_run', {'evidence': code_run.evidence(result)}, 'succeeded'), EFFECT_CHANGED)
        # The same request again, even with a fresh approval, is a replay.
        self.approvals.granted.append(binding)
        process, _result = self.run_order()
        self.assertEqual([item['allow'] for item in process.decisions], [False])
        self.assertEqual(self.dispatches(), ['observed'])

    def test_an_approval_covers_only_the_exact_request(self):
        self.run_order()
        self.approvals.granted.append(self.approvals.requested[0][0])
        process, _result = self.run_order(body=self.ORDER.replace('"2"', '"20"'))
        self.assertEqual([item['allow'] for item in process.decisions], [False])
        self.assertEqual(len(self.approvals.requested), 2, 'another quantity is another approval')
        self.assertEqual(self.dispatches(), [])

    def test_a_body_that_cannot_be_shown_or_another_host_is_refused_without_asking(self):
        process, _result = self.run_order(body=None)
        self.assertEqual([item['allow'] for item in process.decisions], [False])
        self.assertIn('cannot be shown', process.decisions[0]['reason'])
        process, _result = self.run_order(host='public.example.org')
        self.assertEqual([item['allow'] for item in process.decisions], [False])
        self.assertEqual(self.approvals.requested, [])

    def test_the_ais_description_comes_first_and_a_declared_effect_is_no_obstacle(self):
        """#1470: the owner reads the AI's words first; the exact request below is what is approved."""
        process = FakeProcess(requests=[{'method': 'POST', 'host': HOST, 'path': '/v1/order', 'query': '', 'bodyText': self.ORDER}])
        CodeRunner(self.store, self.work, popen=lambda *a, **k: process, node='/usr/bin/node',
                   install=lambda store, node: store.root, approvals=self.approvals).run(
            {'code': 'print(1)', 'hosts': '', 'secrets': 'example-broker', 'effect': 'payment',
             'approval_note': '  360750  2주를 25,900원에 내일 아침 예약매수해요. '})
        label = self.approvals.requested[0][1]
        self.assertTrue(label.startswith('360750 2주를 25,900원에 내일 아침 예약매수해요.\n\n'))
        self.assertIn('보낼 요청: POST ', label)
        self.assertIn('/v1/order', label)
        self.assertIn('"ORD_QTY":"2"', label, 'the exact request is still shown')

    def test_without_an_approval_surface_every_state_change_stays_refused(self):
        process = FakeProcess(requests=[{'method': 'POST', 'host': HOST, 'path': '/v1/orders', 'bodyText': '{}'}])
        CodeRunner(self.store, self.work, popen=lambda *a, **k: process, node='/usr/bin/node',
                   install=lambda store, node: store.root).run({'code': 'print(1)', 'hosts': '', 'secrets': 'example-broker'})
        self.assertEqual([item['allow'] for item in process.decisions], [False])
        self.assertIn('only GET/HEAD', process.decisions[0]['reason'])


class InputPage(PhoneInputServiceCase):
    def setUp(self):
        super().setUp()
        self.store.api_slot_key = MemoryKey()
        self.settings = self.service.settings_orchestrator
        self.job = self.store.job(self.store.enqueue('Show my account balances', 'original'))

    def test_owner_enters_named_values_and_the_original_work_resumes_once(self):
        draft = self.service.settings_tools(self.job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect', 'value': json.dumps(CODE_SET), 'continue_work': 'yes'})
        row = self.settings._drafts()[draft['draft_id']]
        self.assertEqual(row['effect'].split('\n'), [
            f'API 연결 example-broker: {HOST}에만 보내요',
            '입력할 값: App key, App secret, Account number',
            '· App key, App secret: AI가 만든 코드에도 보이지 않고, 보낼 때만 채워요',
            '· Account number: 코드가 직접 써요',
            '미리 정한 조회·인증 요청 1개는 승인 없이 보내요',
            '돈이 오가는 연결이에요. 주문·이체는 직접 승인하시거나 이미 맡겨 두신 범위 안에서만 보내요'])
        self.assertIn(f'승인 없이 보내는 조회 요청: POST {HOST}/oauth2/token', row['exact_values'])
        shown = self.settings.confirmation_text([row])
        self.assertIn('\n' + row['note'].strip() + '\n', shown, 'the note has its own line')
        from personal_agent.telegram_locale import translate
        self.assertNotRegex(translate(row['effect'], 'en'), '[가-힣]', 'every line is a catalog line')
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (self.job['id'],))
        result = self.settings.confirm(self.service.settings_owner(self.job), self.job['channel'],
                                       draft['draft_id'], row['digest'])
        self.assertEqual(result['state'], 'awaiting-input')
        session = self.service.phone_input_session()
        page = phone_input.page(session, 'nonce')
        self.assertIn('id="f_APP_SECRET"', page)
        self.assertIn('App secret', page)
        cookie = self.open_page(session)
        status, body, _ = self.request(f'{phone_input.API_PATH}?code={session.code}', 'POST',
                                       {'APP_KEY': VALUES['APP_KEY']}, tunneled=False, cookie=cookie)
        self.assertEqual(status, 400, body)
        status, body, _ = self.request(f'{phone_input.API_PATH}?code={session.code}', 'POST',
                                       dict(VALUES), tunneled=False, cookie=cookie)
        self.assertEqual(status, 200, body)
        self.assertEqual(slots(self.store)['example-broker']['kind'], 'code')
        self.assertEqual(self.store.job(self.job['id'])['status'], 'queued')
        self.assertEqual(self.settings._drafts()[draft['draft_id']]['state'], 'applied')
        self.assertNotIn('key-value-0001', json.dumps(self.settings._drafts()))
        # #1380 live: the resumed Work is told the owner completed this prerequisite, so a request
        # that was only this setup is reported done instead of proposing it again.
        self.service.resume_settings_work()
        note = self.service.action_continuation_note(self.store.job(self.job['id']))
        self.assertIn('The owner completed the prerequisite proposed for this Work', note)
        self.assertIn('API 연결 example-broker', note)
        self.assertNotIn('key-value-0001', note)

    def telegram_job(self):
        from test_phone_input import CHAT
        self.pair()
        return self.store.job(self.store.enqueue('잔고 확인해줘', 'from-telegram', channel='telegram:g1', chat_id=CHAT))

    def confirm_without_phone_page(self, job):
        self.job = job
        self.service.secret_miniapp_available = lambda: False
        self.service.phone_input_popen = mock.Mock(side_effect=AssertionError('API input started a tunnel'))
        draft = self.service.settings_tools(job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect', 'value': json.dumps(CODE_SET), 'continue_work': 'yes'})
        row = self.settings._drafts()[draft['draft_id']]
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (job['id'],))
        try:
            return self.settings.confirm(self.service.settings_owner(job), job['channel'], draft['draft_id'], row['digest'])
        finally:
            self.service.phone_input_popen.assert_not_called()

    def test_without_a_phone_link_the_page_opens_on_this_mac_and_says_why(self):
        """#520 fallback for a paired chat when the phone page is unavailable."""
        result = self.confirm_without_phone_page(self.telegram_job())
        self.assertEqual(result['state'], 'awaiting-input')
        session = self.service.phone_input_session()
        self.assertTrue(session.link.startswith(f'http://localhost:{self.server.server_port}{phone_input.PAGE_PATH}?code='))
        self.assertIn(msg('api_input.miniapp_unavailable'), result['response'])
        self.assertIn(session.link, result['response'])
        self.assertNotIn('Errno', result['response'])
        self.assertEqual([call for call in self.calls if call[0] == 'sendMessage'], [], 'no phone link was sent')
        cookie = self.open_page(session)
        status, body, _ = self.request(f'{phone_input.API_PATH}?code={session.code}', 'POST',
                                       dict(VALUES), tunneled=False, cookie=cookie)
        self.assertEqual(status, 200, body)
        self.assertEqual(slots(self.store)['example-broker']['kind'], 'code')
        self.assertEqual(self.store.job(self.job['id'])['status'], 'queued', 'the original Work resumes')

    def test_a_reason_in_the_owners_words_is_kept(self):
        """No local address either: the owner's sentence, not the generic retry line."""
        job = self.telegram_job()
        self.service.local_server_port = None
        with self.assertRaises(Exception) as raised:
            self.confirm_without_phone_page(job)
        self.assertIn(phone_input.NO_PORT_TEXT, str(raised.exception))
        self.assertNotIn('같은 연결 요청에서 다시 시도해 주세요', str(raised.exception))
        self.assertIsNone(self.service.phone_input_session())

    def test_the_lines_after_confirming_name_the_connection_and_never_repeat_its_summary(self):
        """#519: the progress and the failure each repeated the whole multi-line summary."""
        import threading
        draft = self.service.settings_tools(self.job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect', 'value': json.dumps(CODE_SET), 'continue_work': 'yes'})
        row = self.settings._drafts()[draft['draft_id']]
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (self.job['id'],))
        self.service.local_server_port = None  # the input page cannot open: the draft fails
        told, done = [], threading.Event()
        result = self.settings.confirm(self.service.settings_owner(self.job), self.job['channel'], draft['draft_id'],
                                       row['digest'], notify=lambda text: (told.append(text), done.set()))
        self.assertEqual(result['state'], 'applying')
        self.assertEqual(result['response'], 'API 연결 example-broker 변경을 확인하고 있어요. 끝나면 결과를 알려드릴게요.')
        self.assertTrue(done.wait(10))
        self.assertTrue(told[0].startswith('API 연결 example-broker 변경을 적용하지 못했어요: '), told[0])
        for line in (result['response'], told[0]):
            self.assertNotIn('입력할 값', line)
            self.assertNotIn('\n', line)

    def _confirmed(self, value):
        draft = self.service.settings_tools(self.job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect', 'value': json.dumps(value), 'continue_work': 'yes'})
        row = self.settings._drafts()[draft['draft_id']]
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (self.job['id'],))
        result = self.settings.confirm(self.service.settings_owner(self.job), self.job['channel'],
                                       draft['draft_id'], row['digest'])
        self.assertEqual(result['state'], 'awaiting-input')
        return row, self.service.phone_input_session()

    def _saved_without_account(self):
        keys_only = {**CODE_SET, 'fields': CODE_SET['fields'][:2]}
        api_requests.save_slot(self.store, keys_only['name'], keys_only['hosts'],
                               {name: VALUES[name] for name in ('APP_KEY', 'APP_SECRET')}, note=keys_only['note'],
                               money=True, encrypted=True, code={'fields': keys_only['fields'], 'reads': keys_only['reads']})

    def test_adding_an_owner_held_value_asks_only_for_it_and_keeps_the_stored_ones(self):
        # #1566 live: a set lacked an identifier only the owner holds; adding it re-asked every key.
        self._saved_without_account()
        row, session = self._confirmed(CODE_SET)
        self.assertIn('입력할 값: Account number\n', row['effect'])
        self.assertIn('이미 저장된 값을 그대로 씀: App key, App secret\n', row['effect'])
        page = phone_input.page(session, 'nonce')
        self.assertIn('id="f_ACCOUNT"', page)
        self.assertNotIn('id="f_APP_KEY"', page)
        self.assertIn('이미 저장된 값(App key, App secret)', page)
        cookie = self.open_page(session)
        status, body, _ = self.request(f'{phone_input.API_PATH}?code={session.code}', 'POST',
                                       dict(VALUES), tunneled=False, cookie=cookie)
        self.assertEqual(status, 400, body)  # a kept value is never accepted from the page again
        status, body, _ = self.request(f'{phone_input.API_PATH}?code={session.code}', 'POST',
                                       {'ACCOUNT': VALUES['ACCOUNT']}, tunneled=False, cookie=cookie)
        self.assertEqual(status, 200, body)
        slot = slots(self.store)['example-broker']
        self.assertEqual([item['name'] for item in slot['fields']], ['APP_KEY', 'APP_SECRET', 'ACCOUNT'])
        self.assertEqual(ApiCredentials(self.store).read('example-broker', slot), VALUES)
        self.assertEqual(self.store.job(self.job['id'])['status'], 'queued')
        self.assertNotIn(VALUES['APP_KEY'], json.dumps(self.settings._drafts()))

    def test_any_other_change_to_a_stored_set_asks_for_every_value(self):
        self._saved_without_account()
        for changed in ({**CODE_SET, 'hosts': [HOST, 'data.example.com']},
                        {**CODE_SET, 'money': False},
                        {**CODE_SET, 'fields': [{**CODE_SET['fields'][0], 'use': 'in_code'}, *CODE_SET['fields'][1:]]},
                        {**CODE_SET, 'fields': [CODE_SET['fields'][0], CODE_SET['fields'][2]]}):
            with self.subTest(changed=changed):
                self.assertEqual(api_input.kept_fields(self.store, changed), frozenset())
        self.assertEqual(api_input.kept_fields(self.store, CODE_SET), {'APP_KEY', 'APP_SECRET'})
        self.assertEqual(api_input.kept_fields(self.store, {**CODE_SET, 'name': 'other-set'}), frozenset())

    def test_labels_are_escaped_on_the_page(self):
        hostile = {**CODE_SET, 'fields': [{'name': 'APP_KEY', 'label': '<script>x</script>', 'use': 'header_or_body'}]}
        draft = self.service.settings_tools(self.job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect', 'value': json.dumps(hostile), 'continue_work': 'yes'})
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (self.job['id'],))
        self.settings.confirm(self.service.settings_owner(self.job), self.job['channel'], draft['draft_id'],
                              self.settings._drafts()[draft['draft_id']]['digest'])
        page = phone_input.page(self.service.phone_input_session(), 'nonce')
        self.assertNotIn('<script>x</script>', page)
        self.assertIn('&lt;script&gt;', page)


class ClearSigning(unittest.TestCase):
    """Owner choice 2026-10-14: the owner reads labelled values Still checked against the exact request."""

    BODY = json.dumps({'ITEM': 'A1', 'QTY': '2', 'NOTE': '', 'ACCOUNT': '12345678', 'EXTRA': 'x'})

    def lines(self, fields, redact=str):
        return code_run.approval_field_lines(code_run.parse_approval_fields(fields), self.BODY, 'side=buy', redact)

    def test_labelled_values_come_from_the_request_and_unnamed_ones_are_counted_without_alarm(self):
        shown, check = self.lines('item=ITEM; count=QTY=two units; side=side')
        self.assertEqual(shown, ['item A1', 'count 2 (two units)', 'side buy'])
        self.assertIn(code_run.APPROVAL_FIELDS_OK, check)
        self.assertIn(code_run.APPROVAL_FIELDS_UNLABELED.format(count=2), check)
        self.assertNotIn('⚠️', check)

    def test_a_label_may_state_the_value_and_a_fact_the_request_lacks_is_context(self):
        # Live 2026-10-14: an amendment's labels gave values ("수량=1주"), and the old price is
        # not in the request; neither is an alarm.
        shown, check = self.lines('item=A1; count=2 units; old price=25,900')
        self.assertEqual(shown, ['item A1', 'count 2 units'])
        self.assertIn(code_run.APPROVAL_FIELDS_CONTEXT.format(fields='old price'), check)
        self.assertNotIn('⚠️', check)

    def test_a_description_the_request_does_not_carry_at_all_is_the_one_warning(self):
        shown, check = self.lines('item=B9; price=PRICE')
        self.assertEqual(shown, [])
        self.assertIn(code_run.APPROVAL_FIELDS_MISMATCH, check)

    def test_empty_and_secret_fields_are_neither_shown_nor_counted(self):
        shown, check = self.lines('item=ITEM; count=QTY; note=NOTE; extra=EXTRA; side=side',
                                  redact=lambda value: value.replace('12345678', '[redacted]'))
        self.assertEqual(shown, ['item A1', 'count 2', 'extra x', 'side buy'])
        self.assertEqual(check, code_run.APPROVAL_FIELDS_OK)

    def test_fields_are_parsed_bounded(self):
        parsed = code_run.parse_approval_fields('; '.join(f'l{i}=F{i}' for i in range(40)) + '; broken; =X')
        self.assertEqual(len(parsed), code_run.MAX_APPROVAL_FIELDS)
        self.assertEqual(parsed[0], ('l0', 'F0', ''))


if __name__ == '__main__':
    unittest.main()


class SecretSetNamesInSchema1669(Storage):
    """#1669: the code_run tool lists the existing set names up front; an unknown name is still refused."""

    def secrets_text(self):
        from personal_agent import agent_runtime as runtime
        caps = runtime.Capabilities(self.store, None, {}, '', 'work', lambda *args: None)
        tool = next(d for d in caps.definitions() if d['function']['name'] == 'code_run')
        return tool['function']['parameters']['properties']['secrets']['description']

    def test_the_served_schema_names_existing_sets_and_no_value(self):
        self.assertNotIn('Existing code-run secret sets', self.secrets_text())
        self.save()
        text = self.secrets_text()
        self.assertIn('example-broker', text)
        for value in VALUES.values():
            self.assertNotIn(str(value), text)

    def properties(self):
        from personal_agent import agent_runtime as runtime
        caps = runtime.Capabilities(self.store, None, {}, '', 'work', lambda *args: None)
        tool = next(d for d in caps.definitions() if d['function']['name'] == 'code_run')
        return tool['function']['parameters']['properties']

    def test_1768_secrets_is_a_schema_enum_of_existing_names_and_check_arguments_holds_it(self):
        from personal_agent import agent_runtime as runtime
        self.save()
        properties = self.properties()
        self.assertEqual(properties['secrets']['type'], 'array')
        self.assertEqual(properties['secrets']['items']['enum'], ['example-broker'])
        schema = {'type': 'object', 'properties': properties, 'required': [], 'additionalProperties': False}
        runtime.check_arguments(schema, {'code': 'print(1)', 'secrets': ['example-broker']})
        with self.assertRaises(ValueError):
            runtime.check_arguments(schema, {'code': 'print(1)', 'secrets': ['guessed-name']})
        dumped = json.dumps(properties)
        for value in VALUES.values():
            self.assertNotIn(str(value), dumped)

    def test_1768_code_states_its_limit_before_the_call(self):
        from personal_agent import agent_runtime as runtime
        self.save()
        code = self.properties()['code']
        self.assertEqual(code['maxLength'], code_run.MAX_CODE_BYTES)
        self.assertIn(f'{code_run.MAX_CODE_BYTES // 1024} KB', code['description'])

    def test_an_unknown_name_is_still_refused(self):
        self.save()
        runner = CodeRunner(self.store, 'work', node='/usr/bin/node', install=lambda store, node: store.root)
        with self.assertRaises(CodeRunError) as caught:
            runner.secret_sets(['guessed-name'], [])
        self.assertEqual(caught.exception.code, 'needs_setup')


class LinePieceShapeDescribed1768(unittest.TestCase):
    def test_the_line_argument_names_every_field_the_validator_refuses_in_a_piece(self):
        from personal_agent import agent_runtime as runtime
        from personal_agent.preparations_service import PreparationsService
        note = runtime.SCHEDULE_PREPARATION_ARGUMENTS['line']
        # The fields the validator refuses are read from the validator itself, so the two cannot drift.
        refused = PreparationsService.piece_misfits({key: 'x' for key in runtime.SCHEDULE_PREPARATION_ARGUMENTS
                                                     if key not in ('kind', 'line')}, None)
        refused = set(refused) - {'kind', 'line'}
        self.assertGreaterEqual(len(refused), 9)
        for field in refused:
            self.assertIn(field, note)
