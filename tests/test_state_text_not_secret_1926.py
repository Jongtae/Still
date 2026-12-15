"""#1926: a registered connection's own address is not a secret because a run state also holds it.

Live 2026-12-15: a check kept its API's ``host:port`` in its run state.  Once replaced, the string stayed among the
retired values, so every balance observation (which names that host) was dropped and every ledger draft was refused as
"contains a credential".  The line's loss caps had no measurement and no unattended order could go out.

Evidence class: model-free local tests with the real store, encryption and gates; the transport is a fixture.
"""
import json
import re

import pytest

from personal_agent import api_requests
from personal_agent.api_credentials import ApiCredentials
from personal_agent.current_context import redact_known_secrets
from personal_agent.messages import msg
from personal_agent.settings_orchestrator import SettingsError
from test_condition_checks_972 import SECRET, case  # noqa: F401
from test_ledger_bare_host_port_1922 import _setup

# Long enough that a run state's string is treated as a possible secret (STATE_REDACT_CHARS).
HOST = 'openapi.broker.example.com'
ENDPOINT = f'{HOST}:9443'
PATH = '/accounts/v1/inquire-balance'
TOKEN = 'opaque-session-token-0123456789'


@pytest.fixture
def setup(case, monkeypatch):
    line, row, job, remote = _setup(case, monkeypatch, [HOST])
    return line, job, remote


def keep(case, retired, state):
    """Save ``state`` as a run does; ``retired``: a later run replaced it."""
    slot = api_requests.slots(case.store)['fixture']
    for each in (state, {'done': 'yes'}) if retired else (state,):
        assert ApiCredentials(case.store).write_state('fixture', slot, json.dumps(each))


def capture(case, job, path=PATH):
    from test_condition_check_orders_1194 import run_work
    request = {'method': 'GET', 'host': ENDPOINT, 'path': path,
               'headers': [['authorization', 'Bearer {{FIXTURE_TOKEN}}']]}
    assert run_work(case, job, [], request=request, stdout='{"total":1}')['allow']


def observations(case, line):
    with case.store.db() as db:
        return [json.loads(row['excerpt']) for row in
                case.service.preparations_service.ledger_service._observations(db, line)]


def draft(params=None, path=PATH):
    return json.dumps({'name': 'fixture', 'hosts': [HOST], 'fields': [{'name': 'TOKEN', 'use': 'header_or_body'}],
                       'money': True, 'note': 'Account', 'reads': [],
                       'ledger_reads': [{'host': ENDPOINT, 'path': path, 'params': params or {},
                                         'values': {'total_value': '$.summary.total'}}]})


@pytest.mark.parametrize('retired', [True, False])
def test_a_state_that_names_the_endpoint_does_not_stop_the_balance_setup(case, setup, retired):
    line, job, _remote = setup
    keep(case, retired, {'endpoint': ENDPOINT, 'path': PATH})
    capture(case, job)
    [sample] = observations(case, line)
    assert sample['endpoint'] == {'host': ENDPOINT, 'path': PATH, 'params': {}}
    settings = case.service.settings_orchestrator
    [pending] = settings.pending_for_work(job['id'])
    assert ENDPOINT + PATH in pending['exact_values']
    result = case.service.work_settings_draft(job['id'], {'action': 'confirm',
                                                          'digest': settings.drafts_digest([pending])})
    assert result['state'] == 'applied', result
    with case.store.db() as db:
        assert db.execute('SELECT count(*) FROM line_ledger_reads WHERE line_id=?', (line,)).fetchone()[0] == 1


@pytest.mark.parametrize('retired', [True, False])
def test_the_ai_can_draft_a_ledger_read_of_an_endpoint_a_state_names(case, setup, retired):
    keep(case, retired, {'endpoint': ENDPOINT, 'path': PATH})
    settings = case.service.settings_orchestrator
    after, _row = settings._normalized('api_connections', 'connect', draft())
    [read] = json.loads(after)['ledger_reads']
    assert (read['host'], read['path']) == (ENDPOINT, PATH)


@pytest.mark.parametrize('retired', [True, False])
def test_a_draft_holding_a_credential_or_a_state_token_is_refused(case, setup, retired):
    keep(case, retired, {'session': TOKEN})
    settings = case.service.settings_orchestrator
    for text in (draft({'key': SECRET}), draft({'key': TOKEN}), draft(path='/' + SECRET)):
        with pytest.raises(SettingsError, match=re.escape(msg('api_input.public_only'))):
            settings._normalized('api_connections', 'connect', text)


def test_only_a_registered_address_is_exempt_from_redaction(case, setup):
    others = ['unregistered.example.com:9443', f'https://{ENDPOINT}/hook/abc', f'{HOST}.evil.example']
    keep(case, True, {'a': ENDPOINT, 'b': f'https://{ENDPOINT}', 'c': TOKEN, 'd': others})
    for shown in (f'GET {ENDPOINT} now', f'https://{ENDPOINT}'):
        assert redact_known_secrets(case.store, shown) == shown
        rows = case.service.history_for_models([{'content': shown}])
        assert rows == [{'content': shown}]
    for hidden in (TOKEN, *others):
        assert hidden not in redact_known_secrets(case.store, f'x {hidden} y')


def test_an_address_is_redacted_again_once_no_connection_names_it(case, setup):
    keep(case, True, {'a': ENDPOINT})
    assert redact_known_secrets(case.store, ENDPOINT) == ENDPOINT
    api_requests.remove_slot(case.store, 'fixture')
    assert redact_known_secrets(case.store, ENDPOINT) == '[redacted]'


@pytest.mark.parametrize('retired', [True, False])
def test_a_state_token_in_the_balance_response_is_never_kept(case, setup, monkeypatch, retired):
    line, job, _remote = setup
    keep(case, retired, {'endpoint': ENDPOINT, 'session': TOKEN})
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request',
                        lambda *a: (200, {}, json.dumps({'summary': {'total': '5143800'}, 'echo': TOKEN}).encode()))
    capture(case, job)
    assert TOKEN not in json.dumps(observations(case, line))
    with case.store.db() as db:
        assert not db.execute('SELECT 1 FROM work_read_results WHERE instr(excerpt, ?)', (TOKEN,)).fetchone()


def test_a_path_holding_a_credential_is_not_captured(case, setup):
    line, job, remote = setup
    keep(case, True, {'path': '/accounts/' + SECRET})
    capture(case, job, '/accounts/' + SECRET)
    assert remote.sent == [] and observations(case, line) == []


@pytest.mark.parametrize('retired', [True, False])
def test_a_state_token_inside_an_exempt_path_is_still_a_secret(case, setup, retired):
    """Codex P1 on #1930: the state held the token and a path with it; the path's own exemption hid the token."""
    line, job, remote = setup
    path = '/accounts/' + TOKEN + '/balance'
    keep(case, retired, {'session': TOKEN, 'path': path})
    assert TOKEN not in redact_known_secrets(case.store, f'GET {ENDPOINT}{path}', public=(ENDPOINT, path))
    with pytest.raises(SettingsError):
        case.service.settings_orchestrator._normalized('api_connections', 'connect', draft(path=path))
    capture(case, job, path)
    assert remote.sent == [] and observations(case, line) == []
