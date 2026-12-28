"""#2206: a held submit whose approval ended is asked for again, and leaves only on an approval of exactly it.

A scheduled run presses or types on a page; the site's submit is held and the owner is asked.  The approval then ends
unused, or the owner says no, and the worker makes the same step again.

Evidence class: model-free, fixture page; the real store, approval queue, write gate and browser session.  Judgments are
scripted.
"""
from types import SimpleNamespace
from unittest import mock

import pytest

import test_line_caps_all_roots_1849 as caps
from personal_agent import browser_session as bs
from personal_agent.agent_runtime import ToolError
from personal_agent.conversation_handoff import JUDGMENT_NO, JUDGMENT_YES
from personal_agent.messages import msg
from test_approved_action_is_sent_2200 import NOTE, RECORD, Page, Worker
from test_browser_session import ORIGIN
from test_condition_checks_972 import case  # noqa: F401 - fixture

HELD = 'write_allowances.submit_held'


class TypedPage(Page):
    """The same page, whose submit can also be set off by typing in its field."""

    def type(self, index, text, timeout, approved=False, confirm_ok=False, *, payment_submit_scope=None):
        return self.click(next(e['index'] for e in self._parse()[1] if e['name'] == 'Save'), timeout)


class Run(Worker):
    def begin(self, step, late=False):
        self.step, self.late = step, late
        self.start('late submit' if late else 'submit')
        self.new_page()
        judged = self.judged('irreversible')
        judged.start()
        self.addCleanup(judged.stop)
        return self

    def new_page(self):
        """The Work's page, opened again: what the old one held is gone with it."""
        sent = self.page.sent
        self.page = TypedPage(not self.late, self.late)
        self.page.sent = sent
        self.browser = bs.BrowserSession(lambda: self.page, work_id=self.job['id'],
                                         approvals=self.service.browser_approvals_for(self.job))
        self.browser.run('browser_open', {'url': ORIGIN + '/form', 'effect': 'navigate'})

    def look(self):
        self.browser.run('browser_read', {})

    def again(self):
        """The step once more, then a look at the page; the refusal, or None when nothing refused it."""
        args = {'effect': 'mutate', 'approval_note': NOTE}
        try:
            if self.step == 'type':
                self.browser.run('browser_type', {'target': 'Memo', 'text': 'one line', **args})
            else:
                self.browser.run('browser_click', {'target': 'Save', **args})
            while self.page.looks > 0:
                self.look()
        except ToolError as exc:
            return exc

    def refused(self):
        exc = self.again()
        return exc and (exc.code, str(exc))

    def asked(self):
        """The identity of the request waiting for the owner, when it is for the held submit."""
        row = self.service._browser_request(self.job['id']) or {}
        return row.get('state') == 'requested' and row.get('source_action') == 'browser_submit' and row['offer_digest']

    def judged(self, submit, press='reversible'):
        return mock.patch.object(self.service.decision_judge, 'connector_effect', side_effect=lambda what, *a, **k: (
            submit if what.startswith('browser_submit') else press))

    def status(self, status):
        with self.store.db() as db:
            db.execute('UPDATE jobs SET status=? WHERE id=?', (status, self.job['id']))

    def says_yes(self):
        self.status('partial')
        assert self.service._decide_browser_step(self.job['id'], True, self.asked())['approved']
        self.status('running')

    def says_no(self):
        self.status('partial')
        self.service.browser_step_decision({'work_id': self.job['id'], 'decision': 'deny', 'digest': self.asked()})
        self.status('running')

    def ends(self, how, *, approved=False):
        """The approval ends unused."""
        if approved:
            self.says_yes()
        if how == 'replaced':
            other = bs.step_binding(self.job['id'], 'browser_click', ORIGIN + '/other', 'another button', 'another button')
            with self.judged(None, 'irreversible'), pytest.raises(ToolError):
                self.service.self_set_write(self.job, other, None, 'browser_click', ORIGIN + '/other', ('button', 'other'),
                                            description='another step', note='Another step.')
            assert self.service._browser_request(self.job['id'])['source_action'] == 'browser_click'
            return
        row = self.service._browser_request(self.job['id'])
        with self.store.db() as db:
            db.execute('UPDATE memory_approvals SET expires=1')
        self.service._put_browser_request(self.job['id'], {**row, 'requested_at': 1, **({'issued_at': 1} if approved else {})})
        if how == 'withdrawn':
            self.service.resume_action_work()
            assert self.service._browser_request(self.job['id']) is None

    def receipts(self):
        with self.store.db() as db:
            return [dict(row) for row in db.execute("SELECT status,detail FROM tool_events WHERE job_id=? AND tool='self_set_write' "
                                                    'ORDER BY id', (self.job['id'],))]


@pytest.fixture
def run():
    work = Run()
    with mock.patch('personal_agent.quickstart_store.QuickStore.NEWER_WORDS_TURN_SECONDS', 0):
        yield work
    work.doCleanups()


steps = pytest.mark.parametrize('step', ['press', 'type'])
lates = pytest.mark.parametrize('late', [False, True], ids=['at once', 'late'])
pages = pytest.mark.parametrize('kept', [True, False], ids=['page kept', 'page gone'])


@steps
@lates
@pages
@pytest.mark.parametrize('approved', [False, True], ids=['unanswered', 'approved'])
@pytest.mark.parametrize('how', ['expired', 'replaced', 'withdrawn'])
def test_an_approval_that_ended_is_asked_for_once_more_and_sent_once_after_a_new_yes(run, how, approved, kept, late, step):
    run.begin(step, late)
    assert run.again().code == 'approval_required'
    first = run.asked()
    run.ends(how, approved=approved)
    if not kept:
        run.new_page()
    run.look()
    assert not run.sent, 'nothing goes on the ended approval'
    with run.judged('reversible'):   # the submit stays what it was judged when it was held
        assert run.refused() == ('approval_required', msg(HELD)) and not run.sent
        second = run.asked()
        assert second and second != first
        assert run.refused() == ('approval_required', msg(HELD)) and run.asked() == second, 'one new request'
        run.look()
        assert not run.sent
        run.says_yes()
        run.look()
        assert run.sent == 1
        assert run.refused() == ('effect_replayed', msg('write_allowances.replayed'))
        run.look()
    assert run.sent == 1 and run.service._browser_request(run.job['id']) is None


@steps
@pytest.mark.parametrize('how', ['expired', 'withdrawn'])
def test_a_step_the_owner_approved_itself_is_not_asked_about_again_while_its_submit_is_held(run, how, step):
    run.begin(step)
    with run.judged('irreversible', 'irreversible'):
        assert run.again().code == 'approval_required' and not run.asked(), 'the step itself'
        run.status('partial')
        assert run.service._decide_browser_step(run.job['id'], True)['approved']
        run.status('running')
        assert run.again().code == 'approval_required'
        first = run.asked()
        assert first
        run.ends(how)
        assert run.refused() == ('approval_required', msg(HELD)) and run.asked() not in (False, first)
        run.says_yes()
        run.look()
        assert run.sent == 1


@steps
@lates
@pages
@pytest.mark.parametrize('judged', ['irreversible', 'reversible', 'read', None])
def test_a_declined_submit_is_neither_sent_nor_asked_again(run, judged, kept, late, step):
    run.begin(step, late).again()
    run.says_no()
    if not kept:
        run.new_page()
    with run.judged(judged):
        for _ in range(2):
            assert run.refused() == ('owner_declined', msg('write_allowances.declined'))
            run.look()
    assert not run.sent and run.service._browser_request(run.job['id']) is None


@steps
@pages
@pytest.mark.parametrize('ended', ['declined', 'expired'])
def test_a_submit_of_a_step_judged_to_only_look_is_held_by_its_own_record(run, ended, kept, step):
    """That step has no receipt of its own, so nothing but what is known of the submit keeps it."""
    run.begin(step)
    with run.judged('irreversible', 'read'):
        assert run.again().code == 'approval_required'
    run.says_no() if ended == 'declined' else run.ends('expired')
    if not kept:
        run.new_page()
    with run.judged('reversible', 'read'):
        for _ in range(2):
            assert run.again().code == ('owner_declined' if ended == 'declined' else 'approval_required')
            run.look()
    assert not run.sent and bool(run.asked()) == (ended == 'expired')


@steps
@pages
def test_after_a_no_only_newer_owner_words_that_ask_for_it_open_a_new_request(run, kept, step):
    run.begin(step)
    run.says('please send the memo', 'before the no')
    run.handed()
    run.again()
    run.says_no()
    if not kept:
        run.new_page()
    heard = []

    def judge(words, *_args, **_kwargs):
        heard.append(words)
        return SimpleNamespace(outcome=JUDGMENT_YES if 'send it after all' in words else JUDGMENT_NO)
    with mock.patch.object(run.service.decision_judge, 'press_requested', side_effect=judge), run.judged('reversible'):
        assert run.again().code == 'owner_declined' and heard == [], 'what was typed before the no is not newer'
        run.says('how is the weather', 'other')
        run.handed()
        assert run.again().code == 'owner_declined' and heard and not run.asked()
        run.says('send it after all', 'yes')
        run.handed()
        assert run.refused() == ('approval_required', msg(HELD)) and run.asked()
        run.look()
        assert not run.sent, 'asked, not sent'
        run.says_yes()
        run.look()
    assert run.sent == 1
    assert not any('please send the memo' in words for words in heard)


@steps
def test_a_no_stands_when_the_newer_words_cannot_be_judged(run, step):
    run.begin(step).again()
    run.says_no()
    run.says('send it after all', 'yes')
    run.handed()
    with mock.patch.object(run.service.decision_judge, 'press_requested', side_effect=RuntimeError('unavailable')):
        assert run.again().code == 'owner_declined'
    assert not run.asked() and not run.sent


@steps
@pages
def test_the_step_says_the_submit_is_held_while_the_owner_has_not_answered(run, kept, step):
    run.begin(step).again()
    first = run.asked()
    if not kept:
        run.new_page()
    assert run.refused() == ('approval_required', msg(HELD)) and run.asked() == first


@steps
def test_a_release_whose_outcome_is_unknown_is_said_to_be_unknown(run, step):
    run.begin(step).again()
    run.says_yes()
    with mock.patch.object(run.page, 'release_submit', side_effect=ToolError('lost', 'browser_timeout')), pytest.raises(ToolError):
        run.look()
    assert run.refused() == ('effect_replayed', msg('write_allowances.unknown')) and not run.asked()


@steps
def test_a_form_that_is_gone_from_the_page_was_not_sent_and_its_approval_still_stands(run, step):
    """The page was opened again after the ask: the step holds the same submit once more, and that one is sent."""
    run.begin(step).again()
    run.says_yes()
    gone = ToolError('form changed', 'target_unavailable')
    with mock.patch.object(run.page, 'release_submit', side_effect=gone), pytest.raises(ToolError):
        run.look()
    assert run.again() is None and run.sent == 1
    assert run.again().code == 'effect_replayed' and run.sent == 1


def test_another_press_that_failed_while_a_submit_was_held_is_not_recorded_as_held(run):
    run.begin('press').again()
    close = {'target': 'Close', 'effect': 'mutate', 'approval_note': NOTE}
    with mock.patch.object(run.page, 'click', side_effect=ToolError('lost', 'browser_timeout')), pytest.raises(ToolError):
        run.browser.run('browser_click', close)
    assert run.receipts()[-1]['status'] == 'unknown'
    with pytest.raises(ToolError) as refused:
        run.browser.run('browser_click', close)
    assert str(refused.value) == msg('write_allowances.unknown')


@steps
def test_a_step_that_ran_is_not_said_to_have_sent_a_change(run, step):
    run.begin(step)
    run.page.holds = False
    assert run.again() is None
    assert run.refused() == ('effect_replayed', msg('write_allowances.step_made'))


@pytest.mark.parametrize('ended', ['declined', 'expired'])
@pytest.mark.parametrize('lifted', ['continued', 'delegation gone'])
def test_a_submit_held_for_a_cap_is_not_sent_once_the_cap_is_gone(case, lifted, ended):  # noqa: F811
    """The press itself needs no approval here, so nothing but the submit's own record holds it."""
    line, _capping = caps.capped_site(case, capabilities=[caps.SITE])
    work = caps.attended(case, 'submit-for-a-cap')
    driver, click = caps.press_on(case, work, '/local', 'Save')

    def held(index, timeout, **_kwargs):
        driver.log.append(('click', index, timeout))
        refusal = ToolError('held', 'approval_required')
        refusal.cancelled_form = caps.held_submit(caps.ELSEWHERE + '/local', caps.SITE + '/orders')
        raise refusal
    driver.click = held
    with mock.patch.object(case.store, 'outside_content_sources', return_value=[]):
        with pytest.raises(ToolError) as asked:
            click()
        assert asked.value.code == 'approval_required'
        row = case.service._browser_request(work['id'])
        assert row['source_action'] == 'browser_submit'
        if ended == 'declined':
            case.service.browser_step_decision({'work_id': work['id'], 'decision': 'deny', 'digest': row['offer_digest']})
        else:
            case.service._put_browser_request(work['id'], {**row, 'requested_at': 1})
        caps.judges(case)
        if lifted == 'continued':
            assert caps.continue_words(case, line)['continued']
        else:
            capped = mock.patch.object(case.service.payment_authority, 'has_capped_delegation', return_value=False)
            holds = mock.patch.object(case.service.payment_authority, 'account_caps_hold', return_value=False)
            capped.start(), holds.start()
        try:
            with case.store.db() as db:
                assert not case.service.payment_authority.account_caps_hold(work, caps.SITE, db), 'the cap no longer holds'
            assert case.service.browser_approvals_for(work).submits_held(), 'the page still hands its submits to the gate'
            for _ in range(2):
                with pytest.raises(ToolError) as refused:
                    click()
                assert refused.value.code == ('owner_declined' if ended == 'declined' else 'approval_required')
                assert caps.releases(driver) == []
        finally:
            if lifted != 'continued':
                capped.stop(), holds.stop()
    assert bool(case.service._browser_request(work['id'])) == (ended == 'expired')


def test_an_approved_press_does_not_release_the_submit_the_owner_said_no_to(case):  # noqa: F811
    """The page's own script set the submit off first; the owner said no to it, and yes to a press in that same form."""
    caps.capped_site(case, capabilities=[caps.SITE])
    work = caps.attended(case, 'press-after-a-no')

    def decided(decision, source):
        row = case.service._browser_request(work['id'])
        assert row['source_action'] == source
        case.service.browser_step_decision({'work_id': work['id'], 'decision': decision, 'digest': row['offer_digest']})
        with case.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work['id'],))
    driver, click = caps.press_on(case, work)
    submit = caps.held_submit(caps.ELSEWHERE + '/form', caps.SITE + '/orders', basis=driver.basis(0))
    driver.cancelled = dict(submit)
    with pytest.raises(ToolError):
        click()
    decided('deny', 'browser_submit')
    driver, click = caps.press_on(case, work)
    with pytest.raises(ToolError):
        click()
    decided('approve', 'browser_click')

    def held(index, timeout, **_kwargs):
        driver.log.append(('click', index, timeout))
        refusal = ToolError('held', 'approval_required')
        refusal.cancelled_form = dict(submit)
        raise refusal
    driver.click = held
    with pytest.raises(ToolError) as refused:
        click()
    assert refused.value.code == 'owner_declined' and caps.releases(driver) == []


@steps
def test_the_way_that_asks_again_cannot_send_whatever_the_gate_answers(run, step):
    run.begin(step).again()
    run.ends('expired')
    real = run.service.self_set_write

    def ticket(job, binding, *args, **kwargs):
        return {'event': 0} if binding['action'] == 'browser_submit' else real(job, binding, *args, **kwargs)
    with mock.patch.object(run.service, 'self_set_write', ticket):
        assert run.refused() == ('approval_required', msg(HELD))
    assert not run.sent


@steps
def test_a_yes_given_while_the_step_is_made_again_is_kept_for_the_next_step(run, step):
    run.begin(step).again()
    real, answered = run.service.self_set_write, []

    def yes_first(job, binding, *args, **kwargs):
        if not answered:
            answered.append(run.says_yes())
        return real(job, binding, *args, **kwargs)
    with mock.patch.object(run.service, 'self_set_write', yes_first):
        assert run.refused() == ('approval_required', msg(HELD)) and not run.sent
    assert run.service._browser_request(run.job['id'])['state'] == 'issued'
    run.look()
    assert run.sent == 1


def test_the_records_of_a_no_keep_nothing_of_the_form(run):
    run.begin('press').again()
    run.says_no()
    assert 'declined' in [row['status'] for row in run.receipts()]
    assert not any(RECORD['state'] in row['detail'] or 'memo' in row['detail'] for row in run.receipts())
