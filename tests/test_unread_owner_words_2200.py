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

from personal_agent import mcp_bridge, preparations as prep, trust_record
from personal_agent.agent_runtime import (NEWER_WORDS_LEAD, STEER_FIRST_CODE, Capabilities, ToolError,
                                          claim_newer_owner_words, claim_owner_steers, newer_words_before_effect,
                                          tool_call)
from personal_agent.api_requests import ApiError, ApiRequests, save_slot
from personal_agent.bounded_execution import AgentOSMcpTools
from personal_agent.code_run import CodeRunner
from personal_agent.decision import FixtureDecisionEngine
from personal_agent.effect_ledger import connector_change_refused
from personal_agent.later_instructions import CLEAR, UNCHECKED, memory_item
from personal_agent.messages import msg
from personal_agent.owner_replay import KEY_PREFIX
from personal_agent.quickstart_store import QuickStore
import test_connect_effects as effects
import test_protective_orders_1851 as protective
from test_condition_check_orders_1194 import ARGS_WITH_SET, setup_check, switch
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_later_instructions_2123 import NEW, script
from test_memory_candidate_confirm import TelegramHarness
from test_newer_owner_words_2117 import PAY, STOP, scheduled, status, typed
from test_payment_autonomy_662 import Mode, _Case
from test_preparations import call
from test_refused_effects_1250 import run as code_order
from test_scheduled_runs_ask_821 import _Runs
from test_steer_running_work import _SteerCase

HOME, ELSEWHERE = {'channel': 'telegram:g', 'chat_id': 7}, {'channel': 'slack:g', 'chat_id': 7}
CHANGE = ('save_memory', {'memory_key': 'k', 'content': 'v'})


@pytest.fixture
def store(tmp_path):
    return QuickStore(tmp_path / 'state')


def owner_work(store, **where):
    work = typed(store, 'Send the report', 'first', **(where or HOME))
    status(store, work, 'running')
    return work


def event(store, work, tool, state, detail):
    with store.db() as db:
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work, tool, state, json.dumps(detail), time.time()))


def steered(store, work, key='steer', handed=False):
    """The owner types a stop in the Work's own chat and it is judged to steer it; ``handed``: another result took it."""
    job = store.job(work)
    source = typed(store, STOP, key, channel=job['channel'], chat_id=job['chat_id'])
    assert store.add_steer(work, source, STOP)
    if handed:
        assert STOP in claim_owner_steers(store, work)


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


def test_the_same_channel_with_another_chat_is_another_conversation(store):
    work = owner_work(store)
    typed(store, channel=HOME['channel'], chat_id=HOME['chat_id'] + 1)
    assert [row['message'] for row in store.newer_owner_messages(work)] == [STOP]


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

    def test_words_typed_while_the_change_is_being_allowed_stop_it_at_the_dispatch(self):
        for autonomy, own_chat in ((True, False), (False, False), (True, True), (False, True)):
            with self.subTest(autonomy=autonomy, own_chat=own_chat):
                self.setUp()
                if autonomy:
                    self.switch(True)
                trust_record.set_money(self.store, self.target, True)
                self.job = self.store.job(owner_work(self.store, channel='web'))
                if not autonomy:
                    self.offer()
                    self.assertTrue(self.approve()['approved'])
                    status(self.store, self.job['id'], 'running')
                claim = self.service._connector_effect_claim

                def claimed(*args, **kwargs):
                    if own_chat:  # and the session's stream hands it over at once (#2205)
                        steered(self.store, self.job['id'], handed=True)
                    else:
                        typed(self.store, **ELSEWHERE)
                    return claim(*args, **kwargs)

                with mock.patch.object(self.service, '_connector_effect_claim', claimed):
                    denied = self.call()
                self.assertEqual((denied['behavior'], denied['message']), ('deny', msg('payment_autonomy.newer_words')))
                self.assertEqual(self.receipts(self.job['id']), [])
                self.assertFalse(connector_change_refused(self.store, self.job['id']))
                if not autonomy:
                    self.assertEqual(self.service._browser_request(self.job['id'])['state'], 'issued')
                if not own_chat:
                    self.assertIn(STOP, claim_newer_owner_words(self.store, self.job['id']))
                time.sleep(self.store.NEWER_WORDS_TURN_SECONDS + 0.05)
                self.assertEqual(self.call()['behavior'], 'allow')
                self.assertIsNone(self.service._browser_request(self.job['id']), 'spent')
                self.assertEqual(self.call()['behavior'], 'deny', 'sent once, never again')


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
    """The real approval queue and the real dispatch of each route; only the transports are replaced."""

    def setUp(self):
        super().setUp()
        save_slot(self.store, 'money', ['pay.test'], 'secret-key-value-123456789', money=True)
        self.sent, self.pay = [], {**PAY, 'approval_note': 'Pay the invoice'}

    def work(self):
        self.job = self.store.job(owner_work(self.store, channel='web'))  # an unpaired chat approves nothing
        self.api = ApiRequests(self.store, self.job['id'], approvals=self.service.browser_approvals_for(self.job),
                               transport=lambda *a, **k: self.sent.append(a) or (200, {}, b'{}'))
        return self.job

    def approve(self):
        """The owner presses yes on exactly the step that waits, and the same Work goes on."""
        status(self.store, self.job['id'], 'partial')
        pending = self.service._browser_request(self.job['id'])
        decided = self.service._decide_browser_step(self.job['id'], True, pending['offer_digest'])
        self.assertTrue(decided['approved'] and decided['resumed'])
        status(self.store, self.job['id'], 'running')

    def approved(self):
        self.work()
        with self.assertRaises(ApiError) as asked:
            self.api.call(self.pay)
        self.assertEqual(asked.exception.code, 'approval_required')
        typed(self.store, 'and what is the weather', 'before', **ELSEWHERE)
        self.approve()

    def held(self, call, *args, **kwargs):
        with self.assertRaises(ValueError) as refused:
            call(*args, **kwargs)
        self.assertEqual((str(refused.exception), self.sent), (msg('payment_autonomy.newer_words'), []))
        self.assertIs(refused.exception.ran, False)

    def read(self, text):
        words = newer_words_before_effect(self.store, self.job['id'], *CHANGE)
        self.assertIn(text, words)

    def test_a_prepared_payment_waits_for_words_typed_in_another_conversation(self):
        self.switch(True)
        self.work()
        self.held(self.api._call_slot, PAY, self.api.slots()['money'], before_send=lambda: typed(self.store, **ELSEWHERE))
        self.assertEqual(self.receipts(self.job['id']), [])
        self.read(STOP)
        self.api.call(PAY)  # read, and the Work's AI still judged it right
        self.assertEqual(len(self.sent), 1)

    def test_a_payment_under_way_waits_for_a_stop_typed_in_its_own_chat(self):
        """#2205, in the web chat: recorded and not handed over, or handed over by a session while the call runs."""
        for approved in (False, True):
            for handed in (False, True):
                with self.subTest(approved=approved, handed=handed):
                    self.setUp()
                    if approved:
                        self.approved()
                        self.read('weather')
                    else:
                        self.switch(True)
                        self.work()
                    with tool_call():
                        self.held(self.api._call_slot, self.pay, self.api.slots()['money'],
                                  before_send=lambda: steered(self.store, self.job['id'], handed=handed))
                    if approved:
                        self.assertEqual(self.service._browser_request(self.job['id'])['state'], 'issued')
                    self.assertEqual(claim_owner_steers(self.store, self.job['id']) is None, handed)
                    with mock.patch.object(QuickStore, 'NEWER_WORDS_TURN_SECONDS', 0), tool_call():
                        self.api.call(self.pay)
                    self.assertEqual(len(self.sent), 1)
                    with self.assertRaises(ApiError):
                        self.api.call(self.pay)
                    self.assertEqual(len(self.sent), 1)

    def test_an_approved_payment_waits_once_for_older_words_and_stays_approved(self):
        self.approved()
        self.held(self.api.call, self.pay)
        self.assertEqual(self.service._browser_request(self.job['id'])['state'], 'issued')
        self.read('weather')
        self.api.call(self.pay)
        self.assertEqual(len(self.sent), 1)

    def test_an_approval_of_one_payment_lifts_nothing_for_another(self):
        self.approved()
        self.switch(True)
        other = {**self.pay, 'body': '{"amount":"99"}'}
        self.assertIsNotNone(newer_words_before_effect(self.store, self.job['id'], 'api_request', other))
        typed(self.store, **ELSEWHERE)
        self.held(self.api.call, other)

    def test_a_stop_typed_after_the_approval_stops_the_approved_payment_at_the_dispatch(self):
        self.approved()
        self.read('weather')
        self.held(self.api._call_slot, self.pay, self.api.slots()['money'], before_send=lambda: typed(self.store, **ELSEWHERE))
        # Refused in the transaction that would have spent it: the owner is not asked for the same payment again.
        self.assertEqual(self.service._browser_request(self.job['id'])['state'], 'issued')
        self.read(STOP)
        self.api.call(self.pay)
        self.assertIsNone(self.service._browser_request(self.job['id']), 'spent')
        with self.assertRaises(ApiError):
            self.api.call(self.pay)
        self.assertEqual(len(self.sent), 1)

    def test_a_held_payment_whose_approval_ended_meanwhile_is_not_sent(self):
        for ended in ('expired', 'replaced', 'withdrawn'):
            with self.subTest(ended=ended):
                self.setUp()
                self.approved()
                self.held(self.api.call, self.pay)
                self.read('weather')
                if ended == 'expired':
                    with self.store.db() as db:
                        db.execute('UPDATE memory_approvals SET expires=1')
                elif ended == 'replaced':
                    with self.assertRaises(ApiError):
                        self.api.call({**self.pay, 'body': '{"amount":"99"}'})
                else:
                    self.service._put_browser_request(self.job['id'], None)
                with self.assertRaises(ApiError) as refused:
                    self.api.call(self.pay)
                self.assertEqual((refused.exception.code, self.sent), ('approval_required', []))
                self.assertEqual(self.service._browser_request(self.job['id'])['state'], 'requested', 'asked anew')

    def test_a_browser_payment_waits_with_autonomy_and_with_an_approval(self):
        pay = {'target': 'Buy now', 'effect': 'payment', 'approval_note': 'Buy the item.'}
        for autonomy in (True, False):
            with self.subTest(autonomy=autonomy):
                self.setUp()
                if autonomy:
                    self.switch(True)
                self.work()
                browser, driver = self.browser(self.job)
                if not autonomy:
                    with self.assertRaises(ToolError):
                        browser.click(pay)
                    self.approve()
                typed(self.store, **ELSEWHERE)
                self.held(browser.click, pay)
                self.assertNotIn(True, driver.approved)
                self.read(STOP)
                browser.click(pay)
                self.assertEqual(driver.approved[-1], True)

    def test_a_run_ignores_an_earlier_message_at_the_dispatch_but_not_before_the_change(self):
        # Words from before the run began were there for its worker; only words typed mid-call can be news to it.
        self.switch(True)
        typed(self.store, 'an earlier request still being handled', 'earlier')
        self.job = self.scheduled_job()
        status(self.store, self.job['id'], 'running')
        self.assertIn('earlier', self.store.newer_owner_messages(self.job['id'])[0]['message'])
        ApiRequests(self.store, self.job['id'], approvals=self.service.browser_approvals_for(self.job),
                    transport=lambda *a, **k: self.sent.append(a) or (200, {}, b'{}')).call(PAY)
        self.assertEqual(len(self.sent), 1)


class WriteGate(_Runs):
    """An approved change that is no payment, in a scheduled run: the write gate spends the approval."""

    def setUp(self):
        super().setUp()
        save_slot(self.store, 'notes', ['notes.test'], 'secret-notes-123456789', money=False)
        judged = mock.patch.object(self.service.decision_judge, 'connector_effect', side_effect=self.effect_of)
        judged.start()
        self.addCleanup(judged.stop)
        self.sent, self.meanwhile = [], None
        _, self.job = self.started(accepted_by=prep.ACCEPTED_DREAM)

    def effect_of(self, *_args, **_kwargs):
        if self.meanwhile:
            self.meanwhile()
        return 'irreversible'

    def approve(self):
        self.ended_waiting(self.job)
        offered = self.service._browser_request(self.job['id'])
        self.assertTrue(self.service._decide_browser_step(self.job['id'], True, offered['offer_digest'])['resumed'])
        status(self.store, self.job['id'], 'running')

    def test_a_stop_typed_while_the_change_is_judged_keeps_it_unsent_and_the_approval_unspent(self):
        write = {'slot': 'notes', 'url': 'https://notes.test/items', 'method': 'POST', 'body': '{}', 'effect': 'mutate',
                 'approval_note': 'Leave one line'}
        api = ApiRequests(self.store, self.job['id'], approvals=self.service.browser_approvals_for(self.job),
                          transport=lambda *a, **k: self.sent.append(a) or (200, {}, b'{}'))
        with self.assertRaises(ApiError):
            api.call(write)
        self.approve()
        self.meanwhile = lambda: typed(self.store, **ELSEWHERE)
        with self.assertRaises(ApiError) as refused:
            api.call(write)
        self.assertEqual((str(refused.exception), self.sent), (msg('payment_autonomy.newer_words'), []))
        self.assertEqual(self.service._browser_request(self.job['id'])['state'], 'issued')
        self.assertIn(STOP, claim_newer_owner_words(self.store, self.job['id']))
        self.meanwhile = None
        api.call(write)
        self.assertIsNone(self.service._browser_request(self.job['id']), 'spent')
        self.assertEqual(len(self.sent), 1)


def test_a_confirmed_protective_order_waits_nowhere_and_nothing_else_that_names_one_passes(case):
    line, _root, order, run = protective.setup(case)
    call = {**protective.REQUEST, 'protective_order': order, 'protective_observation': protective.OBSERVATION}

    def waits(args):
        return newer_words_before_effect(case.store, run['id'], 'api_request', args) is not None
    typed(case.store)
    assert waits(call), 'drafted, not confirmed'
    protective.words(case, line, order)
    others = ({**call, 'body': '{"amount":10}'}, {**call, 'url': call['url'] + '&more=1'}, {**call, 'protective_order': 'x'},
              {key: value for key, value in call.items() if key != 'protective_order'})
    for index, other in enumerate(others):
        typed(case.store, STOP, f'other-{index}')
        assert not waits(call)
        assert waits(other)
    typed(case.store, STOP, 'last')
    status(case.store, run['id'], 'running')
    steered(case.store, run['id'])
    sent = []
    protective.send(case.service, run, order, sent)
    assert len(sent) == 1
    assert waits(call), 'an order already sent is no reason to pass again'


@pytest.mark.parametrize('said', ['elsewhere', 'own chat', 'own chat, handed over while it runs', 'own chat, given to no Work'])
def test_a_payment_from_code_waits_with_autonomy_and_with_an_approval(case, said):
    c = case
    setup_check(c)
    for autonomy in (True, False):
        switch(c, autonomy)
        work = c.store.job(typed(c.store, f'Order it {autonomy}', f'order-{autonomy}'))
        sent = []

        def order():
            job = c.store.job(work['id'])
            return code_order(c, job, sent, args={**ARGS_WITH_SET, 'approval_note': 'Send the order'})[1][0]
        if not autonomy:
            assert not order()['allow']
            status(c.store, work['id'], 'partial')
            pending = c.service._browser_request(work['id'])
            assert c.service._decide_browser_step(work['id'], True, pending['offer_digest'])['approved']
        reserve = CodeRunner._claim_state_change

        def typed_first(runner, *args, **kwargs):  # the stop arrives once the approval was found, before the reservation
            key = f'stop-{autonomy}'
            if said == 'elsewhere':
                typed(c.store, STOP, key, **ELSEWHERE)
            elif said == 'own chat, given to no Work':
                event(c.store, typed(c.store, STOP, key), 'owner_steer', 'waits', {})
            else:
                steered(c.store, work['id'], key, handed='handed' in said)
            return reserve(runner, *args, **kwargs)
        status(c.store, work['id'], 'running')
        with mock.patch.object(CodeRunner, '_claim_state_change', typed_first), tool_call():
            refused = order()
        assert not refused['allow'] and refused['reason'] == msg('payment_autonomy.newer_words') and not sent
        if not autonomy:
            assert c.service._browser_request(work['id'])['state'] == 'issued'
        if 'handed' not in said:
            claim = claim_owner_steers if said == 'own chat' else claim_newer_owner_words
            assert STOP in claim(c.store, work['id'])
        assert order()['allow'] and len(sent) == 1
        assert c.service._browser_request(work['id']) is None
        assert not order()['allow'] and len(sent) == 1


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


    def test_a_memory_upkeep_proposes_is_judged_against_words_only_the_worker_was_handed(self):
        run = scheduled(self.store)
        typed(self.store, NEW)
        self.assertIn(NEW, claim_newer_owner_words(self.store, run))
        time.sleep(self.store.NEWER_WORDS_TURN_SECONDS + 0.05)
        # The writer is upkeep, after the reply: same Work, and it never saw what the worker was handed.
        self.store.save_memory_candidate(run, 'profile.routine.commute', 'by subway')
        [row] = self.store.memory_candidates(work_id=run)
        self.assertEqual(self.service.later_instructions.state(self.store.job(run), memory_item(row)), UNCHECKED)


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
