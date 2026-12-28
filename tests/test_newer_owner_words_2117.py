"""#2117: a scheduled run already executing reads what the owner typed since, before it changes anything.

The regression is live, 2026-12-22: the owner typed a stop while a scheduled run of the same line was executing.
The message was in another conversation than the run, so nothing handed it to the run, which then started a new
state-changing call and placed an order.

Evidence class: model-free, fixture transports.  The real QuickStore, ``AgentService``, payment gate and MCP bridge
run; only the network and the CLI's stdio are replaced.
"""
import io
import json
import sys
import time
from unittest import mock

import pytest

from personal_agent import mcp_bridge, preparations as prep, trust_record
from personal_agent.agent_runtime import (NEWER_WORDS_LEAD, NEWER_WORDS_UNREADABLE, STEER_FIRST_CODE, Capabilities,
                                          claim_newer_owner_words, newer_words_before_effect)
from personal_agent.api_requests import ApiError, ApiRequests, save_slot
from personal_agent.bounded_execution import AgentOSMcpTools
from personal_agent.information_use import work_information_use
from personal_agent.messages import msg
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_store import QuickStore
from test_condition_check_orders_1194 import receipts, run_due, setup_check, switch
from test_condition_checks_972 import case  # noqa: F401 - fixture
import test_connect_effects as effects
from test_payment_autonomy_662 import Mode, _Case
from test_steer_running_work import _SteerCase
from test_preparations import call

STOP = 'Stop buying now'
PAY = {'slot': 'money', 'url': 'https://pay.test/pay', 'method': 'POST', 'body': '{"amount":"10"}', 'effect': 'payment'}


def typed(store, text=STOP, key='stop', **kwargs):
    return store.enqueue(text, key, **{'owner_typed': True, 'owner_words': True, **kwargs})


def status(store, work, value):
    with store.db() as db:
        db.execute('UPDATE jobs SET status=? WHERE id=?', (value, work))


def scheduled(store, key='row', slot=1000):
    work = store.enqueue('Trade the line', prep.request_key(key, slot))
    status(store, work, 'running')
    return work


@pytest.fixture
def store(tmp_path):
    return QuickStore(tmp_path / 'state')


# --- which messages a run has not read -------------------------------------------------------------------------

def test_a_message_typed_after_the_run_began_is_read_once(store):
    run = scheduled(store)
    assert claim_newer_owner_words(store, run) is None
    typed(store, channel='telegram:conversation', chat_id=7)
    words = claim_newer_owner_words(store, run)
    assert words.startswith(NEWER_WORDS_LEAD) and STOP in words
    assert claim_newer_owner_words(store, run) is None


def test_every_running_run_reads_it_and_the_message_stays_its_own_work(store):
    runs = [scheduled(store, key) for key in ('a', 'b')]
    message = typed(store)
    assert all(STOP in claim_newer_owner_words(store, run) for run in runs)
    assert store.job(message)['status'] == 'queued' and store.job(message)['relation_kind'] is None
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM work_steers').fetchone()[0] == 0  # no steer standing for the run


@pytest.mark.parametrize('state,unread', [('queued', True), ('running', True), ('succeeded', False), ('failed', False)])
def test_an_earlier_message_counts_only_while_a_work_still_handles_it(store, state, unread):
    message = typed(store)
    status(store, message, state)
    time.sleep(0.01)
    run = scheduled(store)
    assert bool(store.newer_owner_messages(run)) is unread
    assert store.newer_owner_messages(run, at_dispatch=True) == []  # the dispatch hold is for words typed mid-run


def test_only_the_owners_own_standing_words_count(store):
    run = scheduled(store)
    store.enqueue('text from a page', 'outside')
    store.enqueue('a local client post', 'post', owner_typed=True)  # web, not marked as the owner's words
    scheduled(store, 'another')
    status(store, typed(store, key='withdrawn'), 'cancelled')
    forgotten = typed(store, key='forgotten')
    with store.db() as db:
        message = db.execute("INSERT INTO messages(role,content,channel,created,job_id) VALUES ('user',?,'web',1,?)",
                             (STOP, forgotten)).lastrowid
        db.execute("INSERT INTO forgotten_messages(message_id,receipt_id,created) VALUES (?,'r',1)", (message,))
    assert store.newer_owner_messages(run) == []


def test_a_work_the_owner_started_is_left_to_the_steer_judgment(store):
    first = typed(store, 'Buy it', 'first')
    status(store, first, 'running')
    typed(store)
    assert store.newer_owner_messages(first) == []


def test_a_new_attempt_reads_it_again(store):
    run = scheduled(store)
    typed(store)
    assert claim_newer_owner_words(store, run)
    with store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'orchestrator','planned','{}',1)", (run,))
    assert STOP in claim_newer_owner_words(store, run)


def test_a_read_does_not_wait_and_a_secret_is_never_shown(store):
    run = scheduled(store)
    typed(store, 'the key is hunter2')
    assert newer_words_before_effect(store, run, 'list_notes', {}) is None
    words = newer_words_before_effect(store, run, 'save_memory', {'memory_key': 'k', 'content': 'v'},
                                      redact=lambda text: text.replace('hunter2', '[redacted]'))
    assert '[redacted]' in words and 'hunter2' not in words

    def broken(text):
        raise RuntimeError('no key')
    typed(store, 'the key is hunter2', 'again')
    words = claim_newer_owner_words(store, run, redact=broken)
    assert NEWER_WORDS_UNREADABLE in words and 'hunter2' not in words


# --- both worker routes ----------------------------------------------------------------------------------------

@pytest.mark.parametrize('session_steers', [False, True])
def test_the_bridge_returns_the_words_in_place_of_the_change(store, monkeypatch, session_steers):
    run = scheduled(store)
    host = AgentOSMcpTools(Capabilities(store, None, {}, '', run, lambda *args: None, allowed_tools=['save_memory']))
    executed = []

    class Relay:
        def __init__(self, directory):
            pass

        def call(self, name, args):
            if name == 'save_memory':
                executed.append(name)
            return host.call(name, args)

    typed(store)

    def serve(calls):
        requests = [{'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {}}] + [
            {'jsonrpc': '2.0', 'id': index, 'method': 'tools/call', 'params': {'name': 'save_memory', 'arguments': {
                'memory_key': 'profile.cart', 'content': 'belt'}}} for index in calls]
        output = io.StringIO()
        monkeypatch.setattr(sys, 'stdin', io.StringIO(''.join(json.dumps(row) + '\n' for row in requests)))
        monkeypatch.setattr(sys, 'stdout', output)
        mcp_bridge.serve(str(store.root), run, browser_relay='fixture', relay_browser=False, session_steers=session_steers)
        replies = {row['id']: row['result'] for row in map(json.loads, output.getvalue().splitlines())}
        return [replies[index] for index in calls]

    monkeypatch.setattr(mcp_bridge, 'RelayClient', Relay)
    monkeypatch.setattr(mcp_bridge, 'bridge_secret_redactor', lambda *args: lambda text: text)
    # Two changes sent together: the second was decided without the words too, so it does not run either.
    for reply in serve((1, 2)):
        content = reply['content']
        assert reply['isError'] and json.loads(content[0]['text'])['code'] == STEER_FIRST_CODE
        assert content[1]['text'].startswith(NEWER_WORDS_LEAD) and STOP in content[1]['text']
    assert executed == []
    # The run's AI decides: the same call, made after it could read the words, runs.
    time.sleep(store.NEWER_WORDS_TURN_SECONDS + 0.05)
    reply, = serve((3,))
    assert STEER_FIRST_CODE not in reply['content'][0]['text'] and executed == ['save_memory']


def test_a_change_queued_behind_a_read_that_carried_the_words_waits_too(store):
    run = scheduled(store)
    typed(store)
    sent = time.time()
    assert claim_newer_owner_words(store, run)  # on the earlier read's result
    change = ('save_memory', {'memory_key': 'k', 'content': 'v'})
    assert STOP in newer_words_before_effect(store, run, *change, planned_at=sent)
    assert newer_words_before_effect(store, run, *change, planned_at=time.time() + store.NEWER_WORDS_TURN_SECONDS) is None


def test_the_information_use_record_counts_what_the_run_was_handed(store):
    run = scheduled(store)
    typed(store)
    typed(store, 'And tell me the balance', 'more')
    assert claim_newer_owner_words(store, run)
    used = json.dumps(work_information_use(store, run)['used'], ensure_ascii=False)
    assert msg('information_use.newer_owner_messages', count=2) in used and STOP not in used


class DirectRoute(_SteerCase):
    def test_the_rest_of_the_batch_waits_for_the_words(self):
        executed, original = [], Capabilities.execute

        def execute(capabilities, name, args, *rest, **kw):
            result = original(capabilities, name, args, *rest, **kw)
            executed.append(name)
            if len(executed) == 1:
                typed(self.store, channel='telegram:conversation', chat_id=99)
            return result

        work = Mode.scheduled_job(self)['id']
        self.script = [{'content': None, 'tool_calls': [
            call('1', 'list_notes'), call('2', 'save_memory', memory_key='profile.cart', content='belt')]}, self.after_tool]
        with mock.patch.object(Capabilities, 'execute', execute):
            self.assertTrue(self.service.run_one())
        self.assertNotEqual(self.store.job(work)['status'], 'queued')
        self.assertEqual(executed, ['list_notes'])
        words = [m for m in self.seen[0] if m.get('role') == 'user' and str(m.get('content')).startswith(NEWER_WORDS_LEAD)]
        self.assertEqual(len(words), 1)
        self.assertIn(STOP, words[0]['content'])


def test_a_specialist_never_reads_the_words_in_place_of_the_run(store):
    """A delegated specialist shares the run's Work id; its report would not carry the words back."""
    run, bodies = scheduled(store), []

    def transport(url, body, headers):
        bodies.append(json.dumps(body, ensure_ascii=False))
        if len(bodies) == 1:
            typed(store)
            return {'choices': [{'message': {'tool_calls': [
                {'id': '1', 'function': {'name': 'list_notes', 'arguments': '{}'}}]}}]}
        return {'choices': [{'message': {'content': 'The report'}}]}

    config = {'provider': 'compatible', 'model': 'test', 'endpoint': 'http://localhost/v1'}
    capabilities = Capabilities(store, ModelAdapter(transport), config, '', run, lambda *args: None)
    capabilities.execute('delegate_agent', {'agent_id': 'reviewer', 'task': 'Review the notes'})
    assert len(bodies) > 1 and not any(STOP in body for body in bodies)
    assert STOP in claim_newer_owner_words(store, run)


# --- an order already in flight --------------------------------------------------------------------------------

class PaymentInFlight(Mode, _Case):
    def api(self, job, sent):
        return ApiRequests(self.store, job['id'], approvals=self.service.browser_approvals_for(job),
                           transport=lambda *a, **k: sent.append(a) or (200, {}, b'{}'))

    def test_an_order_prepared_before_the_message_is_not_sent_until_the_run_read_it(self):
        self.switch(True)
        save_slot(self.store, 'money', ['pay.test'], 'secret-key-value-123456789', money=True)
        job, sent = self.scheduled_job(), []
        status(self.store, job['id'], 'running')
        api = self.api(job, sent)
        with self.assertRaises(ApiError) as refused:
            api._call_slot(PAY, api.slots()['money'], before_send=lambda: typed(self.store))
        self.assertIs(refused.exception.ran, False)
        self.assertEqual((sent, self.receipts(job['id'])), ([], []))
        self.assertIn(STOP, claim_newer_owner_words(self.store, job['id']))
        api.call(PAY)  # read, and the run's AI still judged it right
        self.assertEqual(len(sent), 1)

    def test_the_owners_own_work_is_not_held(self):
        self.switch(True)
        save_slot(self.store, 'money', ['pay.test'], 'secret-key-value-123456789', money=True)
        job, sent = self.store.job(typed(self.store, 'pay', 'pay')), []
        typed(self.store)
        self.api(job, sent).call(PAY)
        self.assertEqual(len(sent), 1)


class ConnectorInFlight(Mode, effects.EffectBoundary):
    def test_a_connector_change_answers_with_the_words_first(self):
        self.switch(True)
        trust_record.set_money(self.store, self.target, True)
        self.job = self.scheduled_job()
        status(self.store, self.job['id'], 'running')
        typed(self.store)
        denied = self.call()
        self.assertEqual(denied['behavior'], 'deny')
        self.assertIn(STOP, denied['message'])
        self.assertEqual(self.call()['behavior'], 'deny', 'sent together with the first')
        time.sleep(self.store.NEWER_WORDS_TURN_SECONDS + 0.05)
        self.assertEqual(self.call()['behavior'], 'allow')


    def test_the_owners_running_work_reads_their_steer_before_a_connector_change_2137(self):
        # #2137: the direct route and the bridge hand a waiting steer to the worker before a change (#1801);
        # an AI-connector change checked newer words only for scheduled runs, so "not that one" typed into
        # the owner's own running Work could arrive after the change (with payment autonomy on, a payment).
        self.switch(True)
        trust_record.set_money(self.store, self.target, True)
        self.job = self.store.job(typed(self.store, 'Pay the invoice', 'owner-work'))
        status(self.store, self.job['id'], 'running')
        source = typed(self.store, 'Not that one, stop', 'steer', channel=self.job['channel'])
        self.assertTrue(self.store.add_steer(self.job['id'], source, 'Not that one, stop'))
        denied = self.call()
        self.assertEqual(denied['behavior'], 'deny')
        self.assertIn('Not that one, stop', denied['message'])
        self.assertEqual(self.store.claim_steers(self.job['id']), [], 'handed to the worker once')
        # The call was not run and owes nothing: a worker that follows the steer has not fallen short.
        from personal_agent.effect_ledger import connector_change_refused
        self.assertFalse(connector_change_refused(self.store, self.job['id']))
        self.assertEqual(self.call()['behavior'], 'deny', 'sent together with the first')
        time.sleep(self.store.NEWER_WORDS_TURN_SECONDS + 0.05)
        self.assertEqual(self.call()['behavior'], 'allow')

    def test_a_stored_secret_in_the_steer_never_reaches_the_worker_2137(self):
        # Codex review on #2163: the steer goes back to the worker's model, so known secrets are redacted,
        # and a steer that cannot be redacted is not shown (fail closed), as the #2117 path does.
        secret = 'secret-key-value-123456789'
        save_slot(self.store, 'money', ['pay.test'], secret, money=True)
        self.switch(True)
        trust_record.set_money(self.store, self.target, True)
        self.job = self.store.job(typed(self.store, 'Pay the invoice', 'owner-work'))
        status(self.store, self.job['id'], 'running')
        for key, broken in (('steer-secret', False), ('steer-unreadable', True)):
            with self.subTest(broken=broken):
                source = typed(self.store, f'Use {secret} instead', key, channel=self.job['channel'])
                self.assertTrue(self.store.add_steer(self.job['id'], source, f'Use {secret} instead'))
                if broken:
                    with mock.patch.object(self.service, '_redact_known_secrets', side_effect=ValueError('no')):
                        denied = self.call()
                    self.assertIn(NEWER_WORDS_UNREADABLE, denied['message'])
                else:
                    denied = self.call()
                    self.assertIn('Use ', denied['message'])
                self.assertEqual(denied['behavior'], 'deny')
                self.assertNotIn(secret, denied['message'])

def test_a_condition_checks_own_order_never_waits(case):
    """No worker reads inside a check: a stop-loss it sends must not wait for one."""
    row = setup_check(case)
    switch(case, True)
    typed(case.store)
    sent = []
    run_due(case, sent)
    assert len(sent) == 1 and receipts(case, row)
