"""#1831: an entrusted line's ledger takes its figures only from the destination's own answer to Still's read.

Evidence class: model-free and local deterministic.  The code runner's request decisions, Still's own copy of a
run's GET (``ApiRequests.code_own_read``), the ledger store, settlement and the settings confirmation path are
Still's real local code; the sandbox runner is a fake (``FakeProcess``), the service is a recorded-response fixture
transport, and the clock is fixed.  No live call is made.  No service is named: a synthetic API at an example host.
"""
import json
import re
import time
import uuid
from datetime import timezone
from decimal import Decimal
from pathlib import Path

import pytest

from personal_agent import api_input, api_requests
from personal_agent import line_ledger as ll
from personal_agent.api_requests import save_slot, slots
from personal_agent.browser_jar import MemoryKey
from personal_agent.code_run import CodeRunner
from personal_agent.draft_formats import CodeSetDraft, FormatError, validate
from personal_agent.quickstart_store import QuickStore

from test_code_run import FakeProcess
from test_effect_continuation_1000 import setup  # noqa: F401 - fixture

ROOT = Path(__file__).resolve().parents[1]
HOST = 'ledger.example'
KEY = 'fixture-ledger-key-0123456789'
ACCOUNT = '55550000-01'
READ = {'host': HOST, 'path': '/balance', 'params': {'acct': '{{BOOK_ACCOUNT}}', 'view': 'summary'},
        'values': {'total_value': '$.summary.total', 'cash': '$.summary.cash', 'realised_pnl': '$.summary.realised',
                   'open_pnl': '$.summary.open', 'executions': '$.fills[*]'}}
#: A recorded balance answer of the synthetic service.
ANSWER = {'summary': {'total': '1012345.50', 'cash': 400000, 'realised': '-1200', 'open': '13545.5'},
          'fills': [{'id': 1}, {'id': 2}, {'id': 3}]}
BALANCE = {'method': 'GET', 'host': HOST, 'path': '/balance', 'query': f'acct={ACCOUNT}&view=summary',
           'headers': [['authorization', 'Bearer {{BOOK_KEY}}'], ['x-session', 'run-token-abc']]}


class Service:
    """The synthetic service: answers every GET with ``answer`` and records what was sent."""

    def __init__(self):
        self.answer, self.sent, self.resolved = dict(ANSWER), [], []

    def resolve(self, host, port, **_kwargs):
        self.resolved.append((host, port))
        return [(2, 1, 6, '', ('93.184.216.34', port))]

    def pin(self, method, url, headers, body, timeout, addresses):
        self.sent.append((method, url, dict(headers), body))
        return 200, {}, json.dumps(self.answer).encode()


@pytest.fixture
def book(setup, monkeypatch):  # noqa: F811
    store, service, wire, _ = setup
    store.api_slot_key = MemoryKey()
    save_slot(store, 'book', [HOST], {'KEY': KEY, 'ACCOUNT': ACCOUNT}, money=True, encrypted=True,
              code={'fields': [{'name': 'KEY', 'use': 'header_or_body'}, {'name': 'ACCOUNT', 'use': 'in_code'}],
                    'reads': [], 'ledger_reads': [READ]})
    remote = Service()
    monkeypatch.setattr('personal_agent.api_requests.pinned_http_request', remote.pin)
    monkeypatch.setattr('personal_agent.api_requests.http_request', lambda *a, **k: pytest.fail('unpinned request'))
    monkeypatch.setattr('personal_agent.local_tools._bounded_system_resolver', remote.resolve)
    return store, service, wire, remote


def line_work(store, line_id='line-a', message='Keep the account on track.'):
    """A Work started for a row of ``line_id`` (as the scheduler starts a line run)."""
    now = 1_800_000_000
    preparation = f'prep-{line_id}'
    with store.db() as db:
        if db.execute('SELECT 1 FROM preparations WHERE id=?', (preparation,)).fetchone() is None:
            db.execute('INSERT INTO preparations(id,owner,kind,goal_text,due_at,timezone,channel,state,created_at,'
                       'updated_at,line_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       (preparation, 'owner', 'prepare', message, now, 'UTC', 'web', 'scheduled', now, now, line_id))
    return store.enqueue(message, f'preparation:{preparation}:slot-{uuid.uuid4().hex[:8]}')


def run(store, work_id, requests, *, result=None, **args):
    process = FakeProcess(requests=requests, result=result)
    runner = CodeRunner(store, work_id, popen=lambda *a, **k: process, node='/usr/bin/node',
                        install=lambda store, node: store.root)
    output = runner.run({'code': 'print(1)', 'secrets': 'book', **args})
    return [item['allow'] for item in process.decisions], output


def recorded(store, line_id='line-a'):
    with store.db() as db:
        return ll.LineLedger(store, lambda: 0).reads(line_id, db)


# -- host-observed figures --------------------------------------------------------------------------------------

def test_figures_come_from_stills_own_copy_of_the_runs_balance_read(book):
    store, _, _, remote = book
    work = line_work(store)
    allowed, output = run(store, work, [BALANCE])
    assert allowed == [True]
    assert output['ledger_reads_recorded'] == 1
    # Still sent the same GET itself, once, to the set's host and path, with the masked value filled in.
    [(method, url, headers, body)] = remote.sent
    assert (method, url, body) == ('GET', f'https://{HOST}/balance?acct={ACCOUNT}&view=summary', None)
    assert headers == {'authorization': f'Bearer {KEY}', 'x-session': 'run-token-abc'}
    [row] = recorded(store)
    assert row['figures'] == {'total_value': '1012345.50', 'cash': '400000', 'realised_pnl': '-1200',
                              'open_pnl': '13545.5', 'executions': '3'}
    assert (row['source'], row['work_id'], row['evidence_class']) == ('book', work, 'connection-check')
    assert row['content_digest'] == api_requests.content_digest(ANSWER)
    assert row['spec_digest'] == ll.spec_digest(READ)


def test_a_figure_the_ai_declares_is_never_read(book):
    store, _, _, remote = book
    work = line_work(store)
    # The run's own output (what the AI sees and could repeat) claims other figures; only Still's read counts.
    claimed = {'summary': {'total': '9999999', 'cash': 1}, 'fills': []}
    allowed, output = run(store, work, [BALANCE], result={'stdout': json.dumps(claimed)},
                          total_value='9999999', ledger_figures=json.dumps(claimed))
    assert allowed == [True] and output['ledger_reads_recorded'] == 1
    [row] = recorded(store)
    assert row['figures']['total_value'] == '1012345.50' and row['figures']['executions'] == '3'
    # Nothing in the ledger module takes a figure from anywhere but a response it is handed.
    source = (ROOT / 'src/personal_agent/line_ledger.py').read_text()
    assert source.count('INSERT INTO line_ledger_reads') == 1
    callers = [path.name for path in (ROOT / 'src/personal_agent').glob('*.py')
               if re.search(r'LineLedger\([^)]*\)\.record\(|ledger\.record\(', path.read_text())]
    assert set(callers) == {'code_run.py', 'line_ledger_service.py'}


def test_a_missing_or_unconfirmable_figure_is_unknown_never_estimated(book):
    store, _, _, remote = book
    work = line_work(store)
    run(store, work, [BALANCE])
    remote.answer = {'summary': {'total': 'n/a', 'cash': True, 'realised': ['1', '2']}, 'fills': 'none'}
    run(store, work, [BALANCE])
    first, second = recorded(store)
    assert second['figures'] == {'total_value': None, 'cash': None, 'realised_pnl': None, 'open_pnl': None,
                                 'executions': None}
    # Settlement keeps the reported values and lists what no read reported; nothing is carried into the unknown.
    ledger = ll.LineLedger(store, lambda: 0)
    with store.db() as db:
        summary = ledger.summary(ledger.reads('line-a', db)[1:])
    assert summary['opening_value'] is None and summary['closing_value'] is None
    assert summary['unknown'] == sorted(READ['values'])


def test_a_read_of_another_account_still_measures_only_the_pinned_one_and_nothing_outside_a_line(book):
    store, _, _, remote = book
    other_account = {**BALANCE, 'query': 'acct=99990000-01&view=summary'}
    allowed, output = run(store, line_work(store), [other_account])
    assert allowed == [True] and output['ledger_reads_recorded'] == 1
    assert [entry[1] for entry in remote.sent] == [f'https://{HOST}/balance?acct={ACCOUNT}&view=summary']
    remote.sent.clear()
    # A Work that is not a line's run records nothing and sends no copy.
    plain = store.enqueue('What is my balance?', 'owner-question', owner_typed=True)
    allowed, output = run(store, plain, [BALANCE])
    assert allowed == [True] and 'ledger_reads_recorded' not in output
    assert remote.sent == []


def test_whatever_query_the_run_used_still_sends_exactly_the_pinned_query(book):
    # #1843: an extra, repeated or missing parameter could name another account or sub-account, so none is sent.
    # #1942: the run is never told the parameters; another view of the same read must not leave the ledger empty.
    store, _, _, remote = book
    for query in (f'acct={ACCOUNT}&view=summary&sub=02', f'acct={ACCOUNT}&acct=99990000-01&view=summary',
                  f'acct={ACCOUNT}', f'acct={ACCOUNT}&view=summary&view=detail', f'acct={ACCOUNT}&view=02', ''):
        allowed, output = run(store, line_work(store), [{**BALANCE, 'query': query}])
        assert allowed == [True], query
        assert output['ledger_reads_recorded'] == 1 and 'ledger_reads_unrecorded' not in output, query
        assert [entry[1] for entry in remote.sent] == [f'https://{HOST}/balance?acct={ACCOUNT}&view=summary'], query
        remote.sent.clear()


OTHER_KEY = 'fixture-other-key-9876543210'
OTHER_ACCOUNT = '77770000-09'


def test_only_this_sets_values_are_filled_and_another_sets_in_a_header_refuse_the_copy(book):
    # #1843: another set named by the same run on the same host could switch the measured account.
    store, _, _, remote = book
    save_slot(store, 'other', [HOST], {'KEY': OTHER_KEY, 'ACCOUNT': OTHER_ACCOUNT}, money=True, encrypted=True,
              code={'fields': [{'name': 'KEY', 'use': 'header_or_body'}, {'name': 'ACCOUNT', 'use': 'in_code'}],
                    'reads': []})
    for header in (['authorization', 'Bearer {{OTHER_KEY}}'], ['x-account', OTHER_ACCOUNT],
                   ['x-unknown', '{{NOT_A_SET_VALUE}}']):
        request = {**BALANCE, 'headers': [BALANCE['headers'][1], header]}
        _allowed, output = run(store, line_work(store), [request], secrets='book,other')
        assert (output['ledger_reads_recorded'], output['ledger_reads_unrecorded']) == (0, 1), header
    assert remote.sent == []
    _allowed, output = run(store, line_work(store), [BALANCE], secrets='book,other')
    assert output['ledger_reads_recorded'] == 1
    [(_method, _url, headers, _body)] = remote.sent
    assert headers == {'authorization': f'Bearer {KEY}', 'x-session': 'run-token-abc'}


def test_an_application_key_shared_with_another_accounts_set_is_still_this_sets_own(book):
    # #1843 Codex review: two accounts' sets on one host may share an application key; only the account differs.
    store, _, _, remote = book
    save_slot(store, 'other', [HOST], {'KEY': KEY, 'ACCOUNT': OTHER_ACCOUNT}, money=True, encrypted=True,
              code={'fields': [{'name': 'KEY', 'use': 'header_or_body'}, {'name': 'ACCOUNT', 'use': 'in_code'}],
                    'reads': []})
    _allowed, output = run(store, line_work(store), [BALANCE], secrets='book,other')
    assert output['ledger_reads_recorded'] == 1
    assert [entry[1] for entry in remote.sent] == [f'https://{HOST}/balance?acct={ACCOUNT}&view=summary']
    # The other account in a header still refuses the copy.
    request = {**BALANCE, 'headers': [*BALANCE['headers'], ['x-account', OTHER_ACCOUNT]]}
    _allowed, output = run(store, line_work(store), [request], secrets='book,other')
    assert (output['ledger_reads_recorded'], output['ledger_reads_unrecorded']) == (0, 1)
    assert len(remote.sent) == 1


def test_a_failed_ledger_read_leaves_the_runs_result_and_counts_as_unrecorded(book, monkeypatch):
    # #1843 (C8): the run's effects already happened; a locked database or an unexpected error in Still's own
    # ledger read must not turn it into a failed run that invites a retry.
    import sqlite3
    store, _, _, remote = book

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError('database is locked')

    def unexpected(*_args, **_kwargs):
        raise RuntimeError('unexpected')

    plain = run(store, line_work(store), [BALANCE], result={'stdout': 'order sent'})[1]
    monkeypatch.setattr(ll.LineLedger, 'record', locked)
    allowed, output = run(store, line_work(store), [BALANCE], result={'stdout': 'order sent'})
    assert allowed == [True]
    assert (output['ledger_reads_recorded'], output['ledger_reads_unrecorded']) == (0, 1)
    assert output['ledger_read_refusals'] == ['ledger_candidate_unavailable']
    same = {key: value for key, value in output.items() if not key.startswith('ledger_read')}
    assert same == {key: value for key, value in plain.items() if not key.startswith('ledger_read')}
    monkeypatch.setattr(api_requests.ApiRequests, 'code_own_read', unexpected)
    _allowed, output = run(store, line_work(store), [BALANCE], result={'stdout': 'order sent'})
    assert (output['ledger_reads_recorded'], output['ledger_reads_unrecorded']) == (0, 1)
    assert {key: value for key, value in output.items() if not key.startswith('ledger_read')} == same
    assert len(recorded(store)) == 1


def test_no_new_destination_secret_or_approval_path_is_used(book, monkeypatch):
    store, _, _, remote = book
    work = line_work(store)
    other_path = {**BALANCE, 'path': '/orders'}
    run(store, work, [other_path, BALANCE])
    # Only the reviewed GET was copied, to the set's own host, at the address the sandbox would reach.
    assert [entry[1].split('?')[0] for entry in remote.sent] == [f'https://{HOST}/balance']
    assert remote.resolved == [(HOST, 443)]
    with store.db() as db:
        tools = {row[0] for row in db.execute('SELECT DISTINCT tool FROM tool_events WHERE job_id=?', (work,))}
    assert not tools & {'api_dispatch', 'approval_requested', 'payment_approval'}
    # No stored value reaches the ledger rows.
    with store.db() as db:
        dumped = json.dumps([dict(row) for row in db.execute('SELECT * FROM line_ledger_reads')])
    assert KEY not in dumped and ACCOUNT not in dumped
    # #1843: the ledger's own reads, settlement and reports send nothing, open no credential and change no
    # connection or approval: every network and credential path fails the test if it is reached.
    def refused(*_args, **_kwargs):
        pytest.fail('the ledger reached a network or credential path')

    from personal_agent.api_credentials import ApiCredentials
    for target in ('personal_agent.api_requests.pinned_http_request', 'personal_agent.api_requests.http_request',
                   'personal_agent.local_tools._bounded_system_resolver'):
        monkeypatch.setattr(target, refused)
    for method in ('resolve', 'read', 'stage'):
        monkeypatch.setattr(ApiCredentials, method, refused)
    connections = store.config(api_requests.SLOTS_KEY, {})
    clock = Clock(time.time() + 2 * DAY)
    ledger = ll.LineLedger(store, clock)
    assert ledger.settle('line-a', UTC_CUT) >= 1
    assert ledger.settle('line-a', UTC_CUT) == 0
    assert set(ledger.losses('line-a', UTC_CUT)) == {'book'}
    with store.db() as db:
        assert ledger.summary(ledger.reads('line-a', db))['closing_value'] == '1012345.50'
        assert ledger.days('line-a', db)
    assert store.config(api_requests.SLOTS_KEY, {}) == connections
    with store.db() as db:
        tools = {row[0] for row in db.execute('SELECT DISTINCT tool FROM tool_events')}
    assert not tools & {'api_dispatch', 'approval_requested', 'payment_approval'}


# -- settlement --------------------------------------------------------------------------------------------------

class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


FLOW_READ = {**READ, 'values': {'total_value': '$.summary.total', 'net_external_flow': '$.summary.transfers'}}


def observe(ledger, clock, at, total, **more):
    clock.now = at
    answer = {'summary': {'total': total, 'transfers': 0, **more}, 'fills': []}
    return ledger.record('line-a', 'book', FLOW_READ, answer, {'content_digest': api_requests.content_digest(answer)})


UTC_CUT = (timezone.utc, 15, 30)
DAY = 86400
#: 2027-01-04 00:00 UTC
MONDAY = 1_799_020_800


def test_daily_settlement_is_idempotent_across_rerun_and_restart(tmp_path):
    store = QuickStore(tmp_path)
    clock = Clock(MONDAY)
    ledger = ll.LineLedger(store, clock)
    observe(ledger, clock, MONDAY + 10 * 3600, '1000')
    observe(ledger, clock, MONDAY + 15 * 3600, '990')
    observe(ledger, clock, MONDAY + 16 * 3600, '980')       # after Monday's cut: Tuesday's window
    observe(ledger, clock, MONDAY + DAY + 9 * 3600, '1010')
    clock.now = MONDAY + 3 * DAY + 16 * 3600                 # Thursday after the cut
    assert ledger.settle('line-a', UTC_CUT) == 4             # Mon, Tue, Wed (no read), Thu (no read)
    assert ledger.settle('line-a', UTC_CUT) == 0
    restarted = ll.LineLedger(store, clock)
    assert restarted.settle('line-a', UTC_CUT) == 0
    with store.db() as db:
        days = {row['day']: row for row in restarted.days('line-a', db, limit=10)}
    assert sorted(days) == ['2027-01-04', '2027-01-05', '2027-01-06', '2027-01-07']
    assert (days['2027-01-04']['opening_value'], days['2027-01-04']['closing_value'], days['2027-01-04']['reads']) == ('1000', '990', 2)
    assert (days['2027-01-05']['opening_value'], days['2027-01-05']['closing_value']) == ('980', '1010')
    wednesday = days['2027-01-06']
    assert wednesday['reads'] == 0 and wednesday['closing_value'] is None and wednesday['unknown'] == sorted(ll.FIGURES)
    assert days['2027-01-05']['source_read'] and days['2027-01-05']['source_digest']
    assert days['2027-01-05']['evidence_class'] == 'connection-check'
    # A window not yet closed is not settled.
    observe(ledger, clock, MONDAY + 4 * DAY + 10 * 3600, '1020')
    assert ledger.settle('line-a', UTC_CUT) == 0


def test_losses_for_mandate_measure_from_the_ledger_and_stay_unknown_without_a_value(tmp_path):
    store = QuickStore(tmp_path)
    clock = Clock(MONDAY)
    ledger = ll.LineLedger(store, clock)
    observe(ledger, clock, MONDAY + 10 * 3600, '1000')
    observe(ledger, clock, MONDAY + 16 * 3600, '950')
    observe(ledger, clock, MONDAY + 17 * 3600, '930')
    [(source, measures)] = ledger.losses('line-a', UTC_CUT).items()
    assert source == 'book'
    assert (measures['day']['opening'], measures['day']['latest'], measures['day']['loss']) == (Decimal('950'), Decimal('930'), Decimal('20'))
    assert (measures['cumulative']['baseline'], measures['cumulative']['loss']) == (Decimal('1000'), Decimal('70'))
    assert not measures['day']['unknown'] and not measures['cumulative']['unknown']
    # From a later start (the running terms' confirmation) the cumulative baseline moves with it.
    later = ledger.losses('line-a', UTC_CUT, since=MONDAY + 16 * 3600)['book']['cumulative']
    assert (later['baseline'], later['change']) == (Decimal('950'), Decimal('-20'))
    # A window where the service reported no value has an unknown loss, never zero.
    observe(ledger, clock, MONDAY + DAY + 16 * 3600, 'n/a')
    day = ledger.losses('line-a', UTC_CUT)['book']['day']
    assert day['unknown'] and day['loss'] is None and day['change'] is None


# -- progress against the terms ----------------------------------------------------------------------------------

def test_progress_is_numeric_only_where_the_terms_state_one_percentage():
    assert ll.percent('1년 동안 원금 대비 8% 늘리기') == Decimal('8')
    assert ll.percent('원금의 10 %') == Decimal('10')
    assert ll.percent('lose no more than 12.5％') == Decimal('12.5')
    assert ll.percent('2027년까지 10%') == Decimal('10')
    for words in ('100,000원 넘게 잃지 않기', '8% 또는 10%', '조금 늘리기', '0%', '', None):
        assert ll.percent(words) is None, words
    cumulative = {'baseline': Decimal('1000'), 'change': Decimal('-50')}
    found = ll.progress({'target': '원금 대비 8% 늘리기', 'largest_loss': '원금의 10%'}, cumulative)
    assert (found['change_percent'], found['target_share'], found['loss_share']) == (Decimal('-5'), Decimal('-62.5'), Decimal('50'))
    unparsed = ll.progress({'target': '100만원 벌기', 'largest_loss': '30만원'}, cumulative)
    assert unparsed['change_percent'] == Decimal('-5')
    assert unparsed['target_share'] is None and unparsed['loss_share'] is None
    unknown = ll.progress({'target': '8%', 'largest_loss': '10%'}, {'baseline': None, 'change': None})
    assert unknown['change_percent'] is None and unknown['target_share'] is None


# -- the read spec is owner-reviewed data ---------------------------------------------------------------------------

def test_the_read_spec_is_validated_against_the_sets_hosts_and_fields():
    base = {'name': 'book', 'hosts': [HOST], 'fields': ['KEY', {'name': 'ACCOUNT', 'use': 'in_code'}]}
    assert validate(CodeSetDraft, {**base, 'ledger_reads': [READ]}).ledger_reads[0].values['executions'] == '$.fills[*]'
    for bad in ({**READ, 'host': 'elsewhere.example'}, {**READ, 'values': {'total_value': 'summary.total'}},
                {**READ, 'values': {'balance_of_xyz': '$.a'}}, {**READ, 'params': {'acct': '{{OTHER_ACCOUNT}}'}},
                {**READ, 'path': '/balance?acct=1'}, {**READ, 'values': {}},
                # #1843: a masked value is a placeholder in the run's query, so naming one could never match.
                {**READ, 'params': {'acct': '{{BOOK_KEY}}'}}, {**READ, 'params': {'acct': 'x{{BOOK_ACCOUNT}}'}}):
        with pytest.raises(FormatError):
            validate(CodeSetDraft, {**base, 'ledger_reads': [bad]})
    with pytest.raises(FormatError):
        validate(CodeSetDraft, {**base, 'ledger_reads': [READ, {**READ, 'path': '/other'}]})


from test_code_run_secrets import CODE_SET, VALUES  # noqa: E402
from test_phone_input import PhoneInputServiceCase  # noqa: E402


class OwnerPath(PhoneInputServiceCase):
    """The ledger read changes only through the settings draft the owner confirms (as a set's reviewed reads)."""

    def setUp(self):
        super().setUp()
        self.store.api_slot_key = MemoryKey()
        self.settings = self.service.settings_orchestrator
        self.job = self.store.job(self.store.enqueue('Keep a ledger of the account', 'original'))

    LEDGER = {'host': CODE_SET['hosts'][0], 'path': '/v1/balance', 'params': {'view': 'summary'},
              'values': {'total_value': '$.total'}}

    def _saved(self):
        api_requests.save_slot(self.store, CODE_SET['name'], CODE_SET['hosts'], dict(VALUES), note=CODE_SET['note'],
                               money=True, encrypted=True, code={'fields': CODE_SET['fields'], 'reads': CODE_SET['reads']})

    def test_a_drafted_read_spec_applies_only_on_the_owners_confirmation(self):
        self._saved()
        before = slots(self.store)['example-broker']
        draft = self.service.settings_tools(self.job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect',
            'value': json.dumps({**CODE_SET, 'ledger_reads': [self.LEDGER]}), 'continue_work': 'yes'})
        row = self.settings._drafts()[draft['draft_id']]
        self.assertIn(f"GET {CODE_SET['hosts'][0]}/v1/balance", row['exact_values'])
        self.assertNotIn('/v1/balance', row['effect'])
        # Drafting alone changes nothing: the set has no ledger read until the owner confirms.
        self.assertNotIn('ledger_reads', slots(self.store)['example-broker'])
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (self.job['id'],))
        result = self.settings.confirm(self.service.settings_owner(self.job), self.job['channel'],
                                       draft['draft_id'], row['digest'])
        self.assertEqual(result['state'], 'applied')
        after = slots(self.store)['example-broker']
        self.assertEqual(after['ledger_reads'], [self.LEDGER])
        # The stored values stay as they were; no value is asked for again.
        self.assertEqual(ApiCredentialsRead(self.store, after), VALUES)
        self.assertEqual(after['revision'], before['revision'] + 1)
        self.assertNotIn('ledger_reads', json.dumps(api_requests.describe(before)))
        self.assertIn('ledger_reads', api_requests.describe(after))

    def _confirm_racing(self, during):
        """Confirm a ledger-read draft while ``during`` changes the set right after its stored values were read."""
        from unittest import mock
        from personal_agent.api_credentials import ApiCredentials
        self._saved()
        draft = self.service.settings_tools(self.job)('settings_change', {
            'category': 'api_connections', 'setting': 'connect',
            'value': json.dumps({**CODE_SET, 'ledger_reads': [self.LEDGER]}), 'continue_work': 'yes'})
        row = self.settings._drafts()[draft['draft_id']]
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (self.job['id'],))
        real, raced = ApiCredentials.read, []

        def read(credentials, name, slot):
            values = real(credentials, name, slot)
            if not raced:
                raced.append(True)
                during()
            return values

        with mock.patch.object(ApiCredentials, 'read', read):
            try:
                result = self.settings.confirm(self.service.settings_owner(self.job), self.job['channel'],
                                               draft['draft_id'], row['digest'])
            except Exception as exc:  # the refusal may surface as the confirmation's error
                result = {'state': 'refused', 'error': str(exc)}
        self.assertEqual(raced, [True])
        self.assertNotEqual(result.get('state'), 'applied')
        self.assertIn(msg('api_input.connection_changed'), json.dumps(result, ensure_ascii=False))
        return result

    def test_a_set_removed_while_its_ledger_read_is_applied_is_not_resurrected(self):
        # #1843: the old values must not come back under the confirmed metadata.
        self._confirm_racing(lambda: api_requests.remove_slot(self.store, CODE_SET['name']))
        self.assertNotIn(CODE_SET['name'], slots(self.store))
        self.assertNotIn(CODE_SET['name'], self.store.config(api_requests.SLOTS_KEY, {}))

    def test_rotated_keys_saved_meanwhile_are_kept_and_the_old_values_do_not_come_back(self):
        rotated = {**VALUES, 'APP_KEY': 'key-value-rotated-9', 'APP_SECRET': 'secret-value-rotated-8'}

        def rotate():
            api_requests.save_slot(self.store, CODE_SET['name'], CODE_SET['hosts'], dict(rotated),
                                   note=CODE_SET['note'], money=True, encrypted=True,
                                   code={'fields': CODE_SET['fields'], 'reads': CODE_SET['reads']})

        self._confirm_racing(rotate)
        after = slots(self.store)[CODE_SET['name']]
        self.assertNotIn('ledger_reads', after)
        self.assertEqual(ApiCredentialsRead(self.store, after), rotated)

    def test_no_other_writer_sets_a_ledger_read(self):
        # The set row is normalized in ``code_set`` (inside ``save_slot``) and saved only from the confirmed draft.
        writers = sorted(path.name for path in (ROOT / 'src/personal_agent').glob('*.py')
                         if re.search(r"\[['\"]ledger_reads['\"]\]\s*=|'ledger_reads':", path.read_text()))
        self.assertEqual(writers, ['api_input.py', 'api_requests.py'])
        savers = sorted(path.name for path in (ROOT / 'src/personal_agent').glob('*.py')
                        if re.search(r'save_slot\(', path.read_text()))
        self.assertEqual(savers, ['api_input.py', 'api_requests.py'])
        self.assertTrue(api_input.code_draft({'fields': []}))


def test_owner_can_draft_only_the_ledger_map_for_an_existing_connection(setup):
    store, service, _wire, _home = setup
    store.api_slot_key = MemoryKey()
    name = CODE_SET['name']
    api_requests.save_slot(store, name, CODE_SET['hosts'], dict(VALUES), note=CODE_SET['note'],
                           money=True, encrypted=True, code={'fields': CODE_SET['fields'], 'reads': CODE_SET['reads']})
    job = store.job(store.enqueue('Keep a ledger of the account', 'original'))
    setting = service.settings_tools(job)
    found = setting('settings_read', {'category': 'api_connections'})
    assert name in {slot['slot'] for slot in found['settings']['api_connections']['connect']['code_sets']}
    draft = setting('settings_change', {
        'category': 'api_connections', 'setting': 'connect',
        'value': json.dumps({'name': name, 'ledger_reads': [OwnerPath.LEDGER]})})
    settings = service.settings_orchestrator
    row = settings._drafts()[draft['draft_id']]
    # #1940: plain words in the body, and every exact detail in the same message below it.
    for detail in ('/v1/balance', 'total_value $.total', 'view=summary'):
        assert detail in row['exact_values'] and detail not in row['effect']
        assert detail in settings.confirmation_text([row])
    for lang in ('en', 'ja', 'zh'):
        assert not re.search('[가-힣]', translate(row['effect'], lang)), 'every line is a catalog line'
    assert '$.' not in row['effect'] and '{{' not in row['effect'] and CODE_SET['hosts'][0] in row['effect']
    for lang in ('en', 'ja', 'zh'):
        for shown in (settings.confirmation_text([row]), settings.confirmation_text([row], folded=True)):
            told = translate(shown, lang)
            assert not re.search('[가-힣]', told) and 'total_value $.total' in told and '/v1/balance' in told
    with store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (job['id'],))
    [web] = service.task_progress(job['id'])['selected']['settings_drafts']
    for lang in ('en', 'ja', 'zh'):
        told = web['texts'][lang]['exact_values']
        assert not re.search('[가-힣]', told) and 'total_value $.total' in told
    body, folded = settings.confirmation_text([row], folded=True).split('<blockquote expandable>')
    assert '/v1/balance' not in body and '/v1/balance' in folded
    assert 'ledger_reads' not in slots(store)[name]

    # A draft is confirmed only by the owner's own act, never by a Work Still ran (#662, #814).
    typed = {'operation': 'text', 'text': f"확인 {row['id']}"}
    with pytest.raises(ValueError, match=re.escape(msg('settings_orchestrator.not_owner_typed'))):
        service.conversation_settings_request(typed, row['owner'], row['channel'], owner_typed=False)
    assert 'ledger_reads' not in slots(store)[name]
    assert service.conversation_settings_request(typed, row['owner'], row['channel'])['state'] == 'applied'
    saved = slots(store)[name]
    assert saved['ledger_reads'] == [OwnerPath.LEDGER]
    assert saved['reads'] == CODE_SET['reads']
    assert ApiCredentialsRead(store, saved) == VALUES
    assert service.phone_input_session() is None


def ApiCredentialsRead(store, slot):  # noqa: N802 - reads like the call it wraps
    from personal_agent.api_credentials import ApiCredentials
    return ApiCredentials(store).read(slot['name'], slot)


# -- told in conversation: the review and the line's runs ------------------------------------------------------

from personal_agent.messages import msg  # noqa: E402
from personal_agent.telegram_locale import translate
from test_line_terms_1838 import TERMS, _TermsCase  # noqa: E402


class ToldInConversation(_TermsCase):
    def running_line(self, **terms):
        brief, _work = self.open_line()
        line = brief['line_id']
        self.draft(line, **terms)
        self.accept(1, line)
        return line

    def observe(self, line, total):
        self.now += 60
        answer = {'summary': {'total': total, 'cash': '100', 'transfers': 0}, 'fills': [{}]}
        ll.LineLedger(self.store, lambda: self.now).record(
            line, 'book', FLOW_READ, answer, {'content_digest': api_requests.content_digest(answer)})

    def test_the_review_reports_progress_against_the_terms_from_the_ledger(self):
        line = self.running_line()
        self.observe(line, '1000000')
        self.observe(line, '1020000')
        ledger = self.service.preparations_service.ledger_service
        account = self.account_row(line)
        for row in self.work_rows(line):
            self.service.preparations.cancel(row['id'])
        seen = json.dumps(self.run_line(account)[0]['messages'], ensure_ascii=False)
        # The terms state 8% and 10%: progress is a number against each.
        self.assertIn(msg('lines.ledger_change_percent', percent='2.00'), seen)
        self.assertIn(msg('lines.ledger_target_progress', target=TERMS['target'], share='25.0'), seen)
        self.assertIn(msg('lines.ledger_loss_progress', loss=TERMS['largest_loss'], share='0.0'), seen)
        self.assertIn(msg('lines.ledger_note'), seen)
        # MANDATE's read: the cumulative change from the running terms' start, from the same ledger.
        [(source, measures)] = ledger.losses(line).items()
        self.assertEqual((source, measures['cumulative']['change'], measures['cumulative']['loss']),
                         ('book', Decimal('20000'), Decimal('0')))
        # The line read shows the ledger too.
        read = self.service.preparations_service.line_read(line)
        self.assertIn(msg('lines.ledger_note'), read['text'])

    def test_terms_whose_words_do_not_parse_get_figures_beside_them_and_a_plain_statement(self):
        line = self.running_line(target='연말까지 300만원 벌기', largest_loss='100만원')
        self.observe(line, '1000000')
        self.observe(line, '990000')
        text = self.service.preparations_service.ledger_service.text(line, review=True)
        self.assertIn(msg('lines.ledger_change_percent', percent='-1.00'), text)
        self.assertIn(msg('lines.ledger_not_numeric', which=msg('lines.ledger_which_target'),
                          words='연말까지 300만원 벌기'), text)
        self.assertIn(msg('lines.ledger_not_numeric', which=msg('lines.ledger_which_loss'), words='100만원'), text)

    def test_a_line_without_a_ledger_is_told_nothing_and_a_routine_run_gets_no_progress(self):
        line = self.running_line()
        ledger = self.service.preparations_service.ledger_service
        self.assertEqual(ledger.text(line, review=True), '')
        [row] = self.work_rows(line)
        self.observe(line, '1000000')
        plain = ledger.run_text({'id': 'run-1'}, row)
        self.assertIn(msg('lines.ledger_note'), plain)
        self.assertNotIn(msg('lines.ledger_change_percent', percent='0.00'), plain)


@pytest.mark.parametrize('resumes', [True, False])
def test_the_saved_answer_never_says_a_withheld_work_goes_on(setup, resumes):
    """#1940: live, the answer said the Work goes on after its continuation had been withheld."""
    store, service, _wire, _home = setup
    store.api_slot_key = MemoryKey()
    name = CODE_SET['name']
    api_requests.save_slot(store, name, CODE_SET['hosts'], dict(VALUES), note=CODE_SET['note'],
                           money=True, encrypted=True, code={'fields': CODE_SET['fields'], 'reads': CODE_SET['reads']})
    job = store.job(store.enqueue('Keep a ledger of the account', 'original'))
    draft = service.settings_tools(job)('settings_change', {
        'category': 'api_connections', 'setting': 'connect', 'continue_work': 'yes',
        'value': json.dumps({'name': name, 'ledger_reads': [OwnerPath.LEDGER]})})
    settings = service.settings_orchestrator
    row = settings._drafts()[draft['draft_id']]
    if not resumes:
        with store.db() as db:
            db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'settings_continuation','withheld',?,?)",
                       (job['id'], json.dumps({'draft_ids': [row['id']], 'resumed': False}), 1.0))
    answer = settings.confirm(row['owner'], row['channel'], row['id'], row['digest'])['response']
    assert (msg('settings_orchestrator.reads_added') in answer) is resumes
    assert (msg('settings_orchestrator.reads_saved_not_resumed') in answer) is not resumes
