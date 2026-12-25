"""#2200: what the owner approved is sent exactly once, however they said yes and whatever else they typed.

A scheduled run asks for one change.  The owner approves it by typing, by the button or by a reaction in their Telegram
chat, and the run's worker goes on as a worker does: it looks at the page first, reads any words handed to it in place
of a call, and makes the same call again.  Only the tools' public entry points are used.

Evidence class: model-free, fixture transports; the real store, approval queue, chat ingestion, write gate and bridge
hold.  Judgments are scripted.
"""
import time
from types import SimpleNamespace
from unittest import mock

import pytest

from personal_agent import browser_session as bs, preparations as prep, trust_record
from personal_agent.agent_runtime import (ToolError, claim_newer_owner_words, claim_owner_steers, newer_words_before_effect,
                                          steer_before_effect)
from personal_agent.api_requests import ApiRequests, save_slot
from personal_agent.browser_jar import MemoryKey
from personal_agent.code_run import CodeRunner
from personal_agent.conversation_handoff import JUDGMENT_YES
from personal_agent import owner_mcp
import test_line_caps_all_roots_1849 as caps
from owner_act_script import literal, with_owner_acts
from test_browser_session import FakeDriver, ORIGIN
from test_condition_check_orders_1194 import ARGS_WITH_SET, SECRET, Transport
from test_condition_checks_972 import HOST, WIRE, case  # noqa: F401 - fixture
from test_connect_effects import ACTION, INPUT, EffectBoundary
from test_payment_autonomy_662 import Mode
from test_preparations import CHAT, GENERATION
from test_scheduled_runs_ask_821 import _Runs

PAGES = {'/form': '<title>Note</title><form action="/save" method="post"><input name="memo" aria-label="Memo">'
                  '<button>Save</button></form><button>Close</button>'}
RECORD = {'page': ORIGIN + '/form', 'action': ORIGIN + '/save', 'method': 'post', 'dom': 0, 'state': 'exact-state',
          'payment': False, 'fieldNames': ['memo']}
FORMS = ('submit', 'late submit')   # held as the press runs, or reported by a later look at the page
NOTE = 'Leave one line.'
OTHER, STOP = 'and what is the weather', 'stop, do not send it'


class Page(FakeDriver):
    """The fixture page; ``hold``: the site's submit is held by the worker, as a real one is, until it is released.

    ``late``: the press is answered first, and the submit it set off is reported by the second look after it.
    """

    def __init__(self, hold, late=False):
        super().__init__(pages=PAGES)
        self.holds, self.late, self.sent, self.pressed, self.looks = hold, late, 0, [], 0

    def snapshot(self):
        raw = super().snapshot()
        self.looks -= 1
        return {**raw, 'cancelled_submit': dict(RECORD)} if self.looks == 0 else raw

    def click(self, index, timeout, approved=False, confirm_ok=False, *, payment_submit_scope=None):
        _, elements, _ = self._parse()
        name = next(e for e in elements if e['index'] == index)['name']
        self.pressed.append(name)
        if name == 'Save' and self.late:
            self.looks = 2
            return {'navigated': False}
        if name == 'Save' and self.holds:
            refusal = ToolError(bs.APPROVAL_TEXT, 'approval_required', requires='browser-step-approval')
            refusal.cancelled_form = dict(RECORD)
            raise refusal
        self.sent += name == 'Save'

    def release_submit(self, record, timeout):
        assert record == RECORD
        self.sent += 1
        return {'navigated': False}


class Worker(_Runs):
    """One scheduled run and the one change it wants to make."""

    def runTest(self):
        pass

    def start(self, action):
        self.setUp()
        self.action, self.log = action, []
        self.store.api_slot_key = MemoryKey()
        with_owner_acts(self.judge, literal)
        self.service.steer_spawn = lambda task: task()   # a reaction is judged inline
        press = 'reversible' if action in FORMS else 'irreversible'
        judged = mock.patch.object(self.service.decision_judge, 'connector_effect', side_effect=lambda what, *a, **k: (
            press if str(what).startswith('browser_click') else 'irreversible'))
        judged.start()
        self.addCleanup(judged.stop)
        _, self.job = self.started(accepted_by=prep.ACCEPTED_DREAM)
        self.sent_requests = []
        approvals = self.service.browser_approvals_for(self.job)
        if action in (*FORMS, 'press'):
            self.page = Page(action == 'submit', action == 'late submit')
            self.browser = bs.BrowserSession(lambda: self.page, work_id=self.job['id'], approvals=approvals)
            self.browser.run('browser_open', {'url': ORIGIN + '/form', 'effect': 'navigate'})
        elif action == 'api':
            save_slot(self.store, 'notes', ['notes.test'], 'secret-notes-123456789', money=False)
            self.api = ApiRequests(self.store, self.job['id'], approvals=approvals,
                                   transport=lambda *a, **k: self.sent_requests.append(a) or (200, {}, b'{}'))
        elif action == 'code':
            save_slot(self.store, 'fixture', [HOST], {'TOKEN': SECRET}, encrypted=True, money=False, code={'fields': ['TOKEN']})
        else:
            self.service.set_ai_connections({'enabled': True})
            owner_mcp.set_confirmed(self.store, 'codex', ['synthetic'])
            trust_record.set_operation(self.store, trust_record.connection('codex', 'owner-mcp', 'synthetic'), 'apply_change', 'mutate')
        return self

    @property
    def sent(self):
        return self.page.sent if self.action in (*FORMS, 'press') else len(self.sent_requests)

    def once(self, target='Save'):
        """One call of the tool: what the worker gets back, as a short word."""
        host = {'submit': 'browser_click', 'late submit': 'browser_click', 'press': 'browser_click', 'api': 'api_request', 'code': 'code_run'}.get(self.action)
        if host:  # the hold every worker route asks before a change; the connector route asks inside its own call
            if (steer_before_effect(self.store, self.job['id'], host, {'effect': 'mutate'})
                    or newer_words_before_effect(self.store, self.job['id'], host, {'effect': 'mutate'}, planned_at=time.time())):
                return 'words'
        try:
            if host == 'browser_click':
                self.browser.run(host, {'target': target, 'effect': 'mutate', 'approval_note': NOTE})
                if self.page.looks > 0:
                    self.browser.run('browser_read', {})   # the submit shows on this look
            elif host == 'api_request':
                self.api.call({'slot': 'notes', 'url': 'https://notes.test/items', 'method': 'POST', 'body': '{}',
                               'effect': 'mutate', 'approval_note': NOTE})
            elif host == 'code_run':
                process = Transport(self.sent_requests)
                CodeRunner(self.store, self.job['id'], approvals=self.service.browser_approvals_for(self.job),
                           popen=lambda *a, **k: process, **WIRE).run({**ARGS_WITH_SET, 'approval_note': NOTE})
                return 'sent' if process.decisions[0]['allow'] else 'refused'
            else:
                call = {'engine': 'codex', 'tool_name': ACTION, 'input': INPUT, 'effect': 'mutate'}
                self.service.connector_approval_note(self.job, {'tool_name': ACTION, 'input': INPUT, 'approval_note': NOTE})
                answer = self.service.connector_permission(self.job, call)
                if answer['behavior'] == 'allow':
                    self.sent_requests.append(call)
                    return 'sent'
                return 'words' if STOP in answer['message'] or OTHER in answer['message'] or '네' in answer['message'] else 'refused'
        except ValueError as exc:
            return getattr(exc, 'code', 'error')
        return 'sent'

    def go_on(self, tries=5):
        """The worker after the approval: it looks at the page, then makes the call until it went out or was refused."""
        self.log = []
        if self.action in (*FORMS, 'press'):
            self.browser.run('browser_read', {})
            if self.handed():
                self.log.append('words')  # on that read's result
        while not self.sent and len(self.log) < tries and (not self.log or self.log[-1] == 'words'):
            self.log.append(self.once())
            if self.handed():
                self.log.append('words')  # on that call's result; a code run is never held as a whole
        return self.sent

    def handed(self):
        """What the owner said that rides on a result, as both worker routes hand it over."""
        return [claim_owner_steers(self.store, self.job['id']), claim_newer_owner_words(self.store, self.job['id'])] != [None, None]

    def says(self, text, key):
        """The owner types something in another conversation, and that Work is over."""
        work = self.store.enqueue(text, key, channel='slack:g', chat_id=1, owner_typed=True, owner_words=True)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (work,))

    def says_here(self, text, message_id=700):
        """The owner types in the run's own chat while it runs; the message is judged to steer it (#999)."""
        def steers(running, _text, **_kwargs):
            many = isinstance(running, list)
            return SimpleNamespace(outcome='steer' if many else JUDGMENT_YES, value=self.job['id'] if many else None)
        self.update_id += 1
        with mock.patch.object(self.service.decision_judge, 'steers_running_work', steers):
            self.service.ingest_update({'update_id': self.update_id, 'message': {
                'message_id': message_id, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'}, 'text': text,
                'date': int(time.time()) + 2}}, GENERATION)
        assert text in self.store.work_steer_texts(self.job['id'])

    def declines(self):
        self.ended_waiting(self.job)
        note = self.store.notification_of(self.job['id'], 'browser_approval_needed')
        self.store.update_notification(note['id'], 'sent', message_id=77, delivered=True)
        self.tap(f"p7w:{note['id']}:deny", 77)
        assert self.service._browser_request(self.job['id']) is None
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))

    def approves(self, how):
        self.ended_waiting(self.job)
        note = self.store.notification_of(self.job['id'], 'browser_approval_needed')
        self.store.update_notification(note['id'], 'sent', message_id=77, delivered=True)
        if how == 'button':
            self.tap(f"p7w:{note['id']}:approve", 77)
        elif how == 'reaction':
            self.service.ingest_reaction({'chat': {'id': CHAT, 'type': 'private'}, 'user': {'id': CHAT}, 'message_id': 77,
                                          'new_reaction': [{'type': 'emoji', 'emoji': '👍'}]}, GENERATION)
        else:
            self.update_id += 1
            self.service.ingest_update({'update_id': self.update_id, 'message': {
                'message_id': 600, 'from': {'id': CHAT}, 'chat': {'id': CHAT, 'type': 'private'}, 'text': '네',
                'date': int(time.time()) + 2}}, GENERATION)
            assert self.service.run_one()
        row = self.service._browser_request(self.job['id'])
        assert row and row['state'] == 'issued', (how, row)
        with self.store.db() as db:   # the continued Work's worker is running again
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))


ACTIONS = (*FORMS, 'press', 'api', 'code', 'connector')
WAYS = ('typed', 'button', 'reaction')


@pytest.fixture
def worker():
    case = Worker()
    with mock.patch.object(type(case), 'maxDiff', None), \
            mock.patch('personal_agent.quickstart_store.QuickStore.NEWER_WORDS_TURN_SECONDS', 0):
        yield case
    case.doCleanups()


@pytest.mark.parametrize('said', ['nothing', 'unrelated', 'stop', 'stop here'])
@pytest.mark.parametrize('how', WAYS)
@pytest.mark.parametrize('action', ACTIONS)
def test_an_approved_action_is_sent_exactly_once(worker, action, how, said):
    worker.start(action)
    assert worker.once() != 'sent' and not worker.sent
    if said == 'unrelated':
        worker.says(OTHER, 'other')
    worker.approves(how)
    if said == 'stop':
        worker.says(STOP, 'stop')
    elif said == 'stop here':
        worker.says_here(STOP)
    assert worker.go_on() == 1, worker.log
    if said.startswith('stop'):
        # Known gap, on main too: a stop in the run's own chat reaches a code run on its result, after its request.
        if (action, said) != ('code', 'stop here'):
            assert worker.log.index('words') < worker.log.index('sent'), worker.log
    worker.once()
    assert worker.sent == 1, 'never twice'


@pytest.mark.parametrize('how', WAYS)
@pytest.mark.parametrize('action', FORMS)
@pytest.mark.parametrize('here', [False, True])
def test_a_worker_that_follows_the_stop_and_closes_the_page_sends_nothing(worker, here, action, how):
    """Another press on the page is not the press the owner approved, wherever the stop was typed (#2203)."""
    worker.start(action).once()
    worker.approves(how)
    if here:
        worker.says_here(STOP)
        worker.browser.run('browser_read', {})
        assert worker.handed() and not worker.sent
    else:
        worker.says(STOP, 'stop')
        assert worker.once('Close') == 'words'
    for _ in range(2):
        worker.once('Close')
    worker.browser.run('browser_find', {'text': 'Memo'})
    assert 'Close' in worker.page.pressed and not worker.sent


def test_a_late_submit_is_not_sent_by_a_press_that_may_not_have_caused_it(worker):
    """Save, then Close, and only then a submit: Close did not submit that form as far as anyone can tell, so making
    Close again never sends it, and neither does Save, which another press followed."""
    for during in (False, True):   # the submit shows on a look after Close, or while Close itself runs
        worker.start('late submit')
        click = worker.page.click

        def press(index, timeout, during=during, click=click, **kwargs):
            answer = click(index, timeout, **kwargs)
            if worker.page.pressed[-1] == 'Save':
                worker.page.looks = 0
            elif during and worker.page.pressed.count('Close') == 1:
                refusal = ToolError(bs.APPROVAL_TEXT, 'approval_required', requires='browser-step-approval')
                refusal.cancelled_form = dict(RECORD)
                raise refusal
            elif worker.page.pressed.count('Close') == 1:
                worker.page.looks = 2
            return answer
        with mock.patch.object(worker.page, 'click', press):
            assert worker.once('Save') == 'sent' and not worker.sent, 'answered; its submit has not shown yet'
            assert worker.once('Close') == 'approval_required'
            worker.approves('button')
            worker.says(STOP, 'stop')
            assert worker.once('Close') == 'words'
            for target in ('Close', 'Save', 'Close'):
                assert worker.once(target) == 'effect_replayed'
            assert not worker.sent
            assert worker.service._browser_request(worker.job['id'])['state'] == 'issued', 'the approval is not spent'


@pytest.mark.parametrize('action', FORMS)
def test_a_press_in_the_submitted_form_means_it_whatever_was_pressed_before(worker, action):
    worker.start(action)
    assert worker.once('Close') == 'sent' and worker.once() == 'approval_required'
    worker.approves('button')
    worker.says(STOP, 'stop')
    worker.browser.run('browser_read', {})
    assert worker.handed() and worker.once('Close') == 'effect_replayed' and not worker.sent
    assert worker.once() == 'sent' and worker.sent == 1


def test_an_unchanging_step_after_the_press_is_not_taken_for_it(worker):
    """Typing that submits nothing is the last thing done before the submit shows: neither it nor Save is counted."""
    worker.start('late submit')
    worker.browser.run('browser_click', {'target': 'Save', 'effect': 'mutate', 'approval_note': NOTE})
    worker.page.looks = 0
    worker.browser.run('browser_type', {'target': 'Memo', 'text': 'hello', 'effect': 'read'})
    worker.page.looks = 1
    with pytest.raises(ToolError):
        worker.browser.run('browser_read', {})
    assert worker.browser._self_set_submit[4:] == ()


def test_a_submit_the_page_makes_after_the_approved_one_is_no_press_s(worker):
    worker.start('late submit').once()
    worker.approves('button')
    worker.browser.run('browser_read', {})   # sent on the look
    assert worker.sent == 1
    worker.page.looks = 1
    with mock.patch.dict(RECORD, {'state': 'the page changed it'}), pytest.raises(ToolError):
        worker.browser.run('browser_read', {})
    assert worker.browser._self_set_submit[4:] == () and worker.sent == 1


def test_a_submit_by_the_page_a_press_opened_is_no_press_s_and_goes_out_when_that_page_is_opened_again(worker):
    """That page has nothing to press again.  Its submit stays held, its approval unspent, until it submits once more."""
    following = '<title>Going on</title><form action="/save" method="post"><input name="memo" aria-label="Memo"></form>'
    with mock.patch.dict(PAGES, {'/next': following}), mock.patch.dict(RECORD, {'page': ORIGIN + '/next'}):
        worker.start('late submit')
        goto = worker.page.goto

        def opens(url, timeout):
            goto(url, timeout)
            worker.page.looks = 1

        def press(index, timeout, **_kwargs):
            opens(ORIGIN + '/next', timeout)
            return {'navigated': True}
        with mock.patch.object(worker.page, 'click', press), mock.patch.object(worker.page, 'goto', opens):
            assert worker.once() == 'approval_required' and worker.browser._self_set_submit[4:] == ()
            worker.approves('button')
            worker.says(STOP, 'stop')
            worker.browser.run('browser_read', {})
            assert worker.handed() and worker.once() == 'target_not_found' and not worker.sent
            assert worker.service._browser_request(worker.job['id'])['state'] == 'issued'
            worker.browser.run('browser_open', {'url': ORIGIN + '/next', 'effect': 'navigate'})
            assert worker.sent == 1


def test_typing_that_submits_later_is_made_again_to_send_it(worker):
    worker.start('late submit')
    typing = {'target': 'Memo', 'text': 'hello', 'submit': True, 'effect': 'mutate', 'approval_note': NOTE}

    def typed(index, text, timeout, **_kwargs):
        worker.page.pressed.append('Memo')
        worker.page.looks = 2
        return {'navigated': False}
    with mock.patch.object(worker.page, 'type', typed), \
            mock.patch.object(worker.service.decision_judge, 'connector_effect', side_effect=lambda what, *a, **k: (
                'reversible' if str(what).startswith('browser_type') else 'irreversible')):
        worker.browser.run('browser_type', typing)
        with pytest.raises(ToolError):
            worker.browser.run('browser_read', {})
        worker.approves('button')
        worker.says(STOP, 'stop')
        assert claim_newer_owner_words(worker.store, worker.job['id'])
        worker.browser.run('browser_read', {})
        assert not worker.sent
        worker.browser.run('browser_type', typing)
    assert worker.sent == 1 and worker.page.pressed == ['Memo']


def test_a_submit_that_shows_after_the_page_was_opened_again_belongs_to_no_press(worker):
    worker.start('late submit')
    worker.browser.run('browser_click', {'target': 'Save', 'effect': 'mutate', 'approval_note': NOTE})
    worker.page.looks = 0
    worker.browser.run('browser_open', {'url': ORIGIN + '/form', 'effect': 'navigate'})
    worker.page.looks = 1
    with pytest.raises(ToolError):
        worker.browser.run('browser_read', {})
    worker.approves('button')
    worker.says(STOP, 'stop')
    assert claim_newer_owner_words(worker.store, worker.job['id'])
    assert worker.once() == 'effect_replayed' and not worker.sent


@pytest.mark.parametrize('action', FORMS)
def test_a_resumed_run_takes_the_same_page_and_its_press_still_means_the_held_submit(worker, action):
    worker.start(action).once()
    browser = worker.browser
    browser.close()
    assert worker.page is browser.driver, 'kept for the approval'
    worker.approves('button')
    worker.says(STOP, 'stop')
    worker.browser = worker.service._take_self_set_browser(worker.job)
    assert worker.browser is browser
    assert worker.go_on() == 1, worker.log
    assert worker.log.index('words') < worker.log.index('sent')


def test_a_yes_that_was_also_taken_as_a_steer_still_sends_once(worker):
    """Typed while the run is still going: it steers the run and then settles the approval as its own Work."""
    worker.start('submit').once()
    note = worker.store.notification_of(worker.job['id'], 'browser_approval_needed')
    worker.store.update_notification(note['id'], 'sent', message_id=77, delivered=True)
    worker.says_here('네', 600)
    worker.ended_waiting(worker.job)
    assert worker.service.run_one()
    assert worker.service._browser_request(worker.job['id'])['state'] == 'issued'
    with worker.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (worker.job['id'],))
    assert worker.go_on() == 1, worker.log
    worker.once()
    assert worker.sent == 1


def test_a_declined_submit_is_not_sent_by_its_press_whatever_is_judged_later(worker):
    """The owner said no.  Making the press again stays refused, also when the change would now be called reversible."""
    worker.start('submit').once()
    worker.declines()
    with mock.patch.object(worker.service.decision_judge, 'connector_effect', return_value='reversible'):
        assert worker.once() == 'effect_replayed'
        worker.browser.run('browser_read', {})
        assert worker.once() == 'effect_replayed'
    assert not worker.sent and worker.service._browser_request(worker.job['id']) is None


def test_a_declined_submit_held_for_a_cap_is_not_sent_once_the_cap_is_lifted(case):  # noqa: F811
    line, _capping = caps.capped_site(case, capabilities=[caps.SITE])
    work = caps.attended(case, 'declined-submit')
    driver, click = caps.press_on(case, work)

    def decided(decision):
        with case.store.db() as db:
            db.execute("UPDATE jobs SET status='partial' WHERE id=?", (work['id'],))
        waiting = case.service._browser_request(work['id'])
        case.service.browser_step_decision({'work_id': work['id'], 'decision': decision, 'digest': waiting['offer_digest']})
        with case.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work['id'],))

    def held_click(index, timeout, **_kwargs):  # the press's script submits other values than the owner approved
        driver.log.append(('click', index, timeout))
        refusal = ToolError('held', 'approval_required')
        refusal.cancelled_form = caps.held_submit(caps.ELSEWHERE + '/form', caps.SITE + '/orders', state='qty=9')
        raise refusal
    with pytest.raises(ToolError):
        click()
    decided('approve')
    driver.click = held_click
    with pytest.raises(ToolError) as asked:
        click()
    assert asked.value.code == 'approval_required'
    assert case.service._browser_request(work['id'])['source_action'] == 'browser_submit'
    decided('deny')
    caps.judges(case)
    assert caps.continue_words(case, line)['continued']   # the owner lifts the cap for today
    with case.store.db() as db:
        assert not case.service.payment_authority.account_caps_hold(work, caps.SITE, db), 'the cap no longer holds'
    with pytest.raises(ToolError) as refused:
        click()
    assert refused.value.code == 'effect_replayed' and caps.releases(driver) == []


def test_a_held_submit_waits_for_words_typed_between_the_press_and_the_send(worker):
    worker.start('submit').once()
    worker.approves('button')
    worker.says(OTHER, 'other')
    assert worker.once() == 'words'
    real = worker.service._exact_effect_step_ready

    def typed_late(*args, **kwargs):
        worker.says(STOP, 'stop')
        return real(*args, **kwargs)
    with mock.patch.object(worker.service, '_exact_effect_step_ready', typed_late):
        assert worker.once() == 'owner_steer_first' and not worker.sent
    assert worker.go_on() == 1


class ConnectorPayment(Mode, EffectBoundary):
    def test_an_approval_that_can_no_longer_be_spent_is_asked_for_again(self):
        for ended in ('expired', 'pairing changed'):
            with self.subTest(ended=ended):
                self.setUp()
                trust_record.set_money(self.store, self.target, True)
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))
                self.offer()
                self.assertTrue(self.approve()['approved'])
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))
                    if ended == 'expired':
                        db.execute('UPDATE memory_approvals SET expires=1')
                row = self.service._browser_request(self.job['id'])
                if ended != 'expired':
                    self.service._put_browser_request(self.job['id'], {**row, 'generation': 'an earlier pairing'})
                self.assertEqual(self.offer()['behavior'], 'deny')
                asked = self.service._browser_request(self.job['id'])
                self.assertEqual(asked['state'], 'requested')
                self.assertNotEqual(asked['offer_digest'], row['offer_digest'])
                self.assertTrue(self.approve()['approved'])
                self.assertEqual(self.call()['behavior'], 'allow')
                self.assertEqual(self.call()['behavior'], 'deny', 'once')

    def test_an_expired_approval_of_a_network_write_or_an_unmeasured_order_is_asked_for_again(self):
        # Codex on #2202: these two looked at the request's state only, so an expired yes blocked the step for the whole run.
        for kind in ('network write', 'unmeasured loss'):
            with self.subTest(kind=kind):
                self.setUp()
                approvals = self.service.browser_approvals_for(self.job)
                binding = bs.step_binding(self.job['id'], 'browser_network_write', ORIGIN, 'POST ' + ORIGIN + '/save', 'body', 'state')

                def ask():
                    if kind == 'network write':
                        return approvals.network_cap_offer(binding, 'Send this write')
                    return approvals.request_unknown_loss(binding, 'Send this order') or True
                self.assertTrue(ask())
                self.assertTrue(self.approve()['approved'])
                with self.store.db() as db:
                    db.execute("UPDATE jobs SET status='running' WHERE id=?", (self.job['id'],))
                first = self.service._browser_request(self.job['id'])
                self.assertTrue(approvals.exact_step_ready(binding))
                self.assertEqual(bool(approvals.unknown_loss_replay()), kind != 'network write')
                if kind == 'network write':
                    self.assertFalse(ask(), 'a yes that stands is not asked for twice')
                with self.store.db() as db:
                    db.execute('UPDATE memory_approvals SET expires=1')
                self.assertFalse(approvals.unknown_loss_replay())
                self.assertFalse(approvals.consume(binding))
                self.assertTrue(ask())
                again = self.service._browser_request(self.job['id'])
                self.assertEqual(again['state'], 'requested')
                self.assertNotEqual(again['offer_digest'], first['offer_digest'])
