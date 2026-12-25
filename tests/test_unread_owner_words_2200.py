"""#2200: one rule for the owner's words a Work has not read, from any conversation.

Before it, a stop typed in one conversation did not reach a running Work the owner had started in another: steering
matches chat and channel, and the scheduled-run rule (#2117) left out every other Work, at the payment gate too.  The
later-words check (#2123) had a query of its own that did not know what a scheduled run had been handed.

Evidence class: model-free, fixture transports, as ``test_newer_owner_words_2117`` and ``test_later_instructions_2123``.
"""
import io
import json
import sys
import time
from unittest import mock

import pytest

from personal_agent import mcp_bridge, trust_record
from personal_agent.agent_runtime import (NEWER_WORDS_LEAD, STEER_FIRST_CODE, Capabilities, claim_newer_owner_words,
                                          newer_words_before_effect)
from personal_agent.api_requests import ApiError, ApiRequests, save_slot
from personal_agent.bounded_execution import AgentOSMcpTools
from personal_agent.decision import FixtureDecisionEngine
from personal_agent.effect_ledger import connector_change_refused
from personal_agent.later_instructions import CLEAR, UNCHECKED
from personal_agent.owner_replay import KEY_PREFIX
from personal_agent.quickstart_store import QuickStore
import test_connect_effects as effects
from test_later_instructions_2123 import NEW, script
from test_memory_candidate_confirm import TelegramHarness
from test_newer_owner_words_2117 import PAY, STOP, scheduled, status, typed
from test_payment_autonomy_662 import Mode, _Case
from test_preparations import call
from test_steer_running_work import _SteerCase

HOME, ELSEWHERE = {'channel': 'telegram:g', 'chat_id': 7}, {'channel': 'slack:g', 'chat_id': 7}
CHANGE = ('save_memory', {'memory_key': 'k', 'content': 'v'})


@pytest.fixture
def store(tmp_path):
    return QuickStore(tmp_path / 'state')


def owner_work(store):
    work = typed(store, 'Send the report', 'first', **HOME)
    status(store, work, 'running')
    return work


def event(store, work, tool, state, detail):
    with store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work, tool, state, json.dumps(detail), time.time()))


# --- a Work the owner started -----------------------------------------------------------------------------------

def test_a_stop_typed_in_another_conversation_holds_the_next_change_once(store):
    work = owner_work(store)
    typed(store, **ELSEWHERE)
    assert newer_words_before_effect(store, work, 'list_notes', {}) is None, 'a read never waits'
    words = newer_words_before_effect(store, work, *CHANGE)
    assert words.startswith(NEWER_WORDS_LEAD) and STOP in words
    assert newer_words_before_effect(store, work, *CHANGE) is None
    # Told, not steered: the message gives this Work no standing and stays its own Work.
    with store.db() as db:
        assert db.execute('SELECT count(*) FROM work_steers').fetchone()[0] == 0


def test_its_own_conversation_and_anything_older_are_left_alone(store):
    typed(store, 'an older request elsewhere', 'older', **ELSEWHERE)
    time.sleep(0.01)
    work = owner_work(store)
    typed(store, **HOME)  # the steer judgment's
    assert store.newer_owner_messages(work) == []


def test_only_the_owners_own_standing_words_count(store):
    work = owner_work(store)
    store.enqueue('a forwarded text', 'forwarded', **ELSEWHERE)
    store.enqueue('a local client post', 'post', owner_typed=True)
    status(store, typed(store, key='withdrawn', **ELSEWHERE), 'cancelled')
    assert store.newer_owner_messages(work) == []


@pytest.mark.parametrize('key,where', [('a2a:turn', {'channel': 'a2a-peer:p'}), (KEY_PREFIX + 'x', HOME)])
def test_a_peers_work_and_a_replay_never_read_them(store, key, where):
    work = store.enqueue('Answer the peer', key, **where)
    status(store, work, 'running')
    typed(store, **ELSEWHERE)
    assert store.newer_owner_messages(work) == [] and claim_newer_owner_words(store, work) is None


def test_words_older_than_an_exact_approval_do_not_hold_it_but_are_still_read(store):
    work = owner_work(store)
    typed(store, 'and what is the weather', 'before', **ELSEWHERE)
    event(store, work, 'action_continuation', 'queued', {'resumed': True, 'approved_at': time.time()})
    assert newer_words_before_effect(store, work, *CHANGE) is None
    assert store.newer_owner_messages(work, since_start=True, hold=True) == []
    typed(store, STOP, 'after', **ELSEWHERE)
    held = newer_words_before_effect(store, work, *CHANGE)
    assert STOP in held and 'weather' not in held, 'a stop typed after the approval still holds'
    assert 'weather' in claim_newer_owner_words(store, work), 'the older words ride on a result'


def test_a_continuation_that_is_no_exact_approval_hides_nothing(store):
    work = owner_work(store)
    typed(store, **ELSEWHERE)
    event(store, work, 'action_continuation', 'queued', {'resumed': True})
    assert STOP in newer_words_before_effect(store, work, *CHANGE)


class ConnectorRoute(Mode, effects.EffectBoundary):
    def test_a_connector_change_answers_with_words_typed_elsewhere_and_owes_nothing(self):
        self.switch(True)
        trust_record.set_money(self.store, self.target, True)
        self.job = self.store.job(owner_work(self.store))
        typed(self.store, **ELSEWHERE)
        denied = self.call()
        self.assertEqual(denied['behavior'], 'deny')
        self.assertIn(STOP, denied['message'])
        # A worker that follows the owner's words has not fallen short.
        self.assertFalse(connector_change_refused(self.store, self.job['id']))
        time.sleep(self.store.NEWER_WORDS_TURN_SECONDS + 0.05)
        self.assertEqual(self.call()['behavior'], 'allow')


class DirectRoute(_SteerCase):
    def test_the_next_change_returns_the_words_and_does_not_run(self):
        executed, original = [], Capabilities.execute

        def execute(capabilities, name, args, *rest, **kw):
            result = original(capabilities, name, args, *rest, **kw)
            executed.append(name)
            if len(executed) == 1:
                typed(self.store, **ELSEWHERE)
            return result

        self.typed('벨트 하나 기억해 줘')
        self.script = [{'content': None, 'tool_calls': [
            call('1', 'list_notes'), call('2', 'save_memory', memory_key='profile.cart', content='belt')]}, self.after_tool]
        with mock.patch.object(Capabilities, 'execute', execute):
            self.assertTrue(self.service.run_one())
        self.assertEqual(executed, ['list_notes'])
        self.assertTrue(any(STOP in str(m.get('content')) for m in self.seen[0] if m.get('role') == 'user'))


def test_the_bridge_returns_the_words_in_place_of_the_change(store, monkeypatch):
    work, executed = owner_work(store), []
    host = AgentOSMcpTools(Capabilities(store, None, {}, '', work, lambda *args: None, allowed_tools=['save_memory']))

    class Relay:
        def __init__(self, directory):
            pass

        def call(self, name, args):
            if name == 'save_memory':
                executed.append(name)
            return host.call(name, args)

    typed(store, **ELSEWHERE)
    requests = [{'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {}}, {
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': 'save_memory', 'arguments': {
            'memory_key': 'profile.cart', 'content': 'belt'}}}]
    output = io.StringIO()
    monkeypatch.setattr(sys, 'stdin', io.StringIO(''.join(json.dumps(row) + '\n' for row in requests)))
    monkeypatch.setattr(sys, 'stdout', output)
    monkeypatch.setattr(mcp_bridge, 'RelayClient', Relay)
    monkeypatch.setattr(mcp_bridge, 'bridge_secret_redactor', lambda *args: lambda text: text)
    mcp_bridge.serve(str(store.root), work, browser_relay='fixture', relay_browser=False)
    content = json.loads(output.getvalue().splitlines()[-1])['result']['content']
    assert json.loads(content[0]['text'])['code'] == STEER_FIRST_CODE and STOP in content[1]['text']
    assert executed == []


class Payment(Mode, _Case):
    def test_a_prepared_payment_waits_for_words_typed_in_another_conversation(self):
        self.switch(True)
        save_slot(self.store, 'money', ['pay.test'], 'secret-key-value-123456789', money=True)
        job, sent = self.store.job(owner_work(self.store)), []
        api = ApiRequests(self.store, job['id'], approvals=self.service.browser_approvals_for(job),
                          transport=lambda *a, **k: sent.append(a) or (200, {}, b'{}'))
        with self.assertRaises(ApiError) as refused:
            api._call_slot(PAY, api.slots()['money'], before_send=lambda: typed(self.store, **ELSEWHERE))
        self.assertIs(refused.exception.ran, False)
        self.assertEqual((sent, self.receipts(job['id'])), ([], []))
        self.assertIn(STOP, claim_newer_owner_words(self.store, job['id']))
        api.call(PAY)  # read, and the Work's AI still judged it right
        self.assertEqual(len(sent), 1)

    def test_only_an_exact_approval_records_when_the_owner_gave_it(self):
        job = self.store.job(owner_work(self.store))
        for row, approved in (({'digest': 'a', 'offer_digest': 'a', 'state': 'issued', 'issued_at': 5.0}, 5.0),
                              ({'digest': 'b', 'offer_digest': 'b', 'action': 'browser_sign_in'}, None)):
            status(self.store, job['id'], 'partial')
            with self.store.db() as db:
                self.assertTrue(self.service._queue_action_continuation(db, job, row))
                detail = db.execute("SELECT detail FROM tool_events WHERE tool='action_continuation' ORDER BY id DESC").fetchone()[0]
            self.assertEqual(json.loads(detail).get('approved_at'), approved)


# --- something a Work prepared ------------------------------------------------------------------------------------

class Prepared(TelegramHarness):
    def test_words_the_run_had_read_when_it_prepared_the_item_are_not_judged_again(self):
        seen = []
        self.service.use_decision_engine(FixtureDecisionEngine(structured=script(lambda later: True, seen)))
        run = scheduled(self.store)
        typed(self.store, NEW)
        self.assertIn(NEW, claim_newer_owner_words(self.store, run))
        time.sleep(self.store.NEWER_WORDS_TURN_SECONDS + 0.05)
        later, job = self.service.later_instructions, self.store.job(run)
        item = {'key': 'rule:x', 'text': 'the new rule', 'at': time.time()}
        self.assertEqual(later.judge(job, item), CLEAR)
        self.assertEqual(seen, [], 'no judgment about words the run had read')
        # Prepared before the handover, or by a later attempt that never got the words: still judged.
        self.assertEqual(later.state(job, {**item, 'at': job['created']}), UNCHECKED)
        event(self.store, run, 'orchestrator', 'planned', {})
        self.assertEqual(later.state(job, {**item, 'at': time.time()}), UNCHECKED)
        self.assertEqual(later.state(job, item), CLEAR, 'the attempt that prepared it had read them')


def test_the_query_reads_the_owner_index_and_never_scans_the_works(store):
    statements = []
    for work in (owner_work(store), scheduled(store)):
        with store.db() as db:
            db.set_trace_callback(statements.append)
            store.newer_owner_messages(work, db=db)
            db.set_trace_callback(None)
            query = [sql for sql in statements if 'owner_typed=1' in sql][-1]
            plan = ' / '.join(row['detail'] for row in db.execute('EXPLAIN QUERY PLAN ' + query))
        assert 'jobs_owner_typed' in plan, plan
