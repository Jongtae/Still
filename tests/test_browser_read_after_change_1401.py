"""#1401: a later Work of a row may open and read a site after an earlier browser change, and still never repeat it.

Real local code: the line store, the scheduled run, ``run_agent`` and ``Capabilities`` with the browser session, the
effect fence (``effect_mutation_refusal``) and the line's ``entrusted_line`` read-back.  The model's tool calls and
the browser driver (``FakeDriver``) are fixtures; no site, account or model is called.  Every allowed case has a
paired refusal: only a ``browser_open`` declared ``read``/``navigate`` is released (RFC 9110 §9.2.1: a safe
navigation); a press, typing, a held or self-set submit, a payment and the non-page routes stay held.
"""
import json
import time

import pytest

from personal_agent import browser_session as bs
from personal_agent.agent_runtime import (TARGET_API, TARGET_CONNECTION, TARGET_PAGE, ToolError,
                                          effect_mutation_refusal, effect_target)

from test_browser_read_back_1382 import browser_rows, changed_on_line, evidence_of, report
from test_browser_session import ORIGIN, PAGES as SESSION_PAGES, Approvals, FakeDriver, session
from test_condition_check_orders_1194 import switch  # noqa: F401 - used through changed_on_line
from test_condition_checks_972 import case, finish  # noqa: F401 - fixture
from test_rehearsal_counts_1356 import loop, outcomes
from test_refused_effects_1250 import woken
from test_api_requests import tool_call

#: The later run's view of the same site: the form the earlier run submitted, a field and a plain link.
LATER = {'/items': '<title>Notes</title><form method="post" action="/posted">'
                   '<label>Note <input type="text" name="note"></label>'
                   '<button type="submit">Send note</button></form><a href="/posted">Result</a>',
         '/posted': '<title>Posted</title><p>Done</p>'}


def later_run(c):
    """The row's next scheduled Work, after its earlier run changed something through the browser."""
    line, job, receipt, _ = changed_on_line(c)
    row = c.service.preparations_service.line_rows(line)[0]
    finish(c, row)
    c.clock[0] += 3600
    later = woken(c, row)
    assert later['id'] != job['id']
    return line, job, receipt, later


def element(body, name):
    page = json.loads([m for m in body['messages'] if m.get('role') == 'tool'][-1]['content'])
    return str(next(item['n'] for item in page['elements'] if item['name'] == name))


def step(tool, effect, name):
    """A model turn that names its target from the page it just read."""
    if tool == 'browser_type':
        return lambda body: {'tool_calls': [tool_call('step', tool, target=element(body, name), text='again',
                                                      effect=effect)]}
    return lambda body: {'tool_calls': [tool_call('step', tool, target=element(body, name), effect=effect)]}


# ------------------------------------------------------------ the allowed read and its read-back

def test_a_later_run_reads_the_site_and_its_read_back_is_accepted(case):
    line, _job, receipt, later = later_run(case)
    driver = FakeDriver(pages=LATER, origin='https://notes.test')
    loop(case, later, [tool_call('again', 'browser_open', url='https://notes.test/posted', effect='read')],
         browser=lambda: driver)
    assert outcomes(case, later, 'browser_open') == [('succeeded', None)]
    assert driver.posts == [] and [entry[0] for entry in driver.log if entry[0] in ('click', 'type')] == []
    result = report(case, later, line, receipt, 'applied')
    read_back = evidence_of(case, receipt)['read_back']
    assert result == {'receipt': str(receipt), 'read_back': read_back}
    [opened] = browser_rows(case, later, 'browser_open')
    assert read_back['read_event'] == opened['id'] > receipt and read_back['attributed_to'] == 'owner-ai'
    assert case.service.preparations_service.line_effects(line)['awaiting_browser_read_back'] == 0


@pytest.mark.parametrize('effect', ['read', 'navigate'])
def test_a_later_run_may_open_a_page_declared_read_or_navigate(case, effect):
    _line, _job, _receipt, later = later_run(case)
    driver = FakeDriver(pages=LATER, origin='https://notes.test')
    loop(case, later, [tool_call('again', 'browser_open', url='https://notes.test/items', effect=effect)],
         browser=lambda: driver)
    assert outcomes(case, later, 'browser_open') == [('succeeded', None)]
    assert driver.posts == []


def test_a_later_run_may_open_a_page_without_declaring_an_effect(case):
    """#2251: on the direct route too, an omitted effect is the page load the call is; it is recorded as such."""
    _line, _job, _receipt, later = later_run(case)
    driver = FakeDriver(pages=LATER, origin='https://notes.test')
    loop(case, later, [tool_call('again', 'browser_open', url='https://notes.test/items'),
                       lambda body: {'tool_calls': [tool_call('step', 'browser_click', target=element(body, 'Send note'))]}],
         browser=lambda: driver)
    assert outcomes(case, later, 'browser_open') == [('succeeded', None)]
    assert [json.loads(row['detail'])['declared_effect'] for row in browser_rows(case, later, 'browser_open')] == ['navigate']
    assert outcomes(case, later, 'browser_click') == [('failed', 'invalid_arguments')], 'a press declares its own'
    assert driver.posts == [] and [entry for entry in driver.log if entry[0] == 'click'] == []


@pytest.mark.parametrize('effect', ['mutate', 'payment'])
def test_a_later_run_may_not_open_a_page_declared_to_change_or_pay(case, effect):
    """The pair of the case above: the same open, declared to change or pay, is held and never reaches the page."""
    line, _job, receipt, later = later_run(case)
    driver = FakeDriver(pages=LATER, origin='https://notes.test')
    loop(case, later, [tool_call('again', 'browser_open', url='https://notes.test/items', effect=effect)],
         browser=lambda: driver)
    assert outcomes(case, later, 'browser_open') == [('failed', 'effect_route_unavailable')]
    assert driver.log == [] and driver.posts == []
    with pytest.raises(ToolError):
        report(case, later, line, receipt, 'applied')


# ------------------------------------------------------------ presses and typing stay held

@pytest.mark.parametrize('tool,effect,name', [
    ('browser_click', 'mutate', 'Send note'), ('browser_click', 'payment', 'Send note'),
    ('browser_click', 'read', 'Send note'), ('browser_click', 'navigate', 'Send note'),
    ('browser_type', 'mutate', 'Note'), ('browser_type', 'payment', 'Note'),
    ('browser_type', 'read', 'Note'), ('browser_type', 'navigate', 'Note'),
])
def test_a_later_run_that_read_the_page_still_may_not_press_or_type(case, tool, effect, name):
    """After the allowed read, a press or typing runs page handlers: it stays held whatever it is declared."""
    _line, _job, _receipt, later = later_run(case)
    driver = FakeDriver(pages=LATER, origin='https://notes.test')
    loop(case, later, [tool_call('page', 'browser_open', url='https://notes.test/items', effect='read'),
                       step(tool, effect, name)], browser=lambda: driver)
    assert outcomes(case, later, 'browser_open') == [('succeeded', None)], 'the read ran'
    assert outcomes(case, later, tool) == [('failed', 'effect_route_unavailable')]
    assert driver.posts == [] and [entry for entry in driver.log if entry[0] in ('click', 'type')] == []


def test_a_later_run_may_follow_a_plain_link_as_an_address_open(case):
    """The pair: a navigate press on a plain link runs as that address's open (#971), so it reads; nothing is pressed."""
    _line, _job, _receipt, later = later_run(case)
    driver = FakeDriver(pages=LATER, origin='https://notes.test')
    loop(case, later, [tool_call('page', 'browser_open', url='https://notes.test/items', effect='read'),
                       step('browser_click', 'navigate', 'Result')], browser=lambda: driver)
    assert outcomes(case, later, 'browser_click') == [('succeeded', None)]
    assert driver.url == 'https://notes.test/posted' and driver.posts == []
    assert [entry for entry in driver.log if entry[0] == 'click'] == []


# ------------------------------------------------------------ submits stay held (session level)

HELD = 'effect_route_unavailable'


class Releasing(Approvals):
    """An owner who would approve any submit, and a self-set run whose held submit is ready: only the fence holds it."""

    def consume(self, binding):
        return True

    def payment_autonomy(self, *args, **kwargs):
        return True

    def self_set_submit_ready(self, binding):
        return True

    def self_set_writes_required(self):
        return True

    def self_set_write(self, *args, **kwargs):
        return 'ticket'

    def self_set_write_check(self, ticket):
        return None

    def self_set_write_finished(self, *args, **kwargs):
        return None


def fenced(driver):
    """A later Work's session: the full fence holds the page route, the page-load rule releases a safe open."""
    return session(driver, approvals=Releasing(), mutation_refusal=lambda url: HELD,
                   page_load_refusal=lambda url: None)


def test_a_leftover_self_set_submit_is_not_pressed_by_a_later_open():
    sess, driver = fenced(FakeDriver(SESSION_PAGES))
    driver.url = ORIGIN + '/checkout-forwarded'
    driver.hold(1)
    driver.cancelled = None
    sess._self_set_submit = (dict(driver.held), 'Send', time.time() + 600, False)
    page = sess.open({'url': ORIGIN + '/checkout-forwarded', 'effect': 'read'})
    assert page['title'] == '빠른 결제', 'the open ran as a read'
    assert driver.posts == [] and not [entry for entry in driver.log if entry[0] == 'release']
    assert sess._self_set_submit is not None, 'left held, not pressed'


def test_a_payment_submit_the_load_set_off_is_held_not_released():
    class Submitting(FakeDriver):
        def goto(self, url, timeout):
            super().goto(url, timeout)
            self.hold(1)   # the page's own script submits its payment form on load; the worker cancels and holds it

    sess, driver = fenced(Submitting(SESSION_PAGES))
    page = sess.open({'url': ORIGIN + '/checkout-forwarded', 'effect': 'read'})
    assert page['title'] == '빠른 결제', 'the page is read, not the submit it would lead to'
    assert driver.posts == [] and not [entry for entry in driver.log if entry[0] == 'release']


def test_a_held_submit_is_not_released_on_a_later_read():
    sess, driver = fenced(FakeDriver(SESSION_PAGES))
    sess.open({'url': ORIGIN + '/checkout-forwarded', 'effect': 'navigate'})
    driver.hold(1)
    assert sess.read()['title'] == '빠른 결제'
    assert driver.posts == []


@pytest.mark.parametrize('effect', ['mutate', 'payment'])
def test_the_session_holds_an_open_declared_to_change_or_pay(effect):
    sess, driver = fenced(FakeDriver(SESSION_PAGES))
    with pytest.raises(ToolError) as error:
        sess.open({'url': ORIGIN + '/checkout-forwarded', 'effect': effect})
    assert error.value.code == HELD and driver.log == []


@pytest.mark.parametrize('effect', ['read', 'navigate', 'mutate', 'payment'])
@pytest.mark.parametrize('tool,target', [('click', '결제하기'), ('type', '받는 사람')])
def test_the_session_holds_a_press_or_typing_after_the_allowed_open(tool, target, effect):
    """The session's own hold, apart from ``execute``'s: the open is read, the press or typing is refused."""
    sess, driver = fenced(FakeDriver(SESSION_PAGES))
    sess.open({'url': ORIGIN + '/checkout-forwarded', 'effect': 'read'})
    with pytest.raises(ToolError) as error:
        getattr(sess, tool)({'target': target, 'text': 'again', 'effect': effect})
    assert error.value.code == HELD
    assert driver.posts == [] and [entry for entry in driver.log if entry[0] in ('click', 'type')] == []


def test_a_session_without_a_page_load_rule_keeps_the_full_fence():
    """A session given only the full fence (every caller before #1401) holds even a read-declared open."""
    sess, driver = session(FakeDriver(SESSION_PAGES), mutation_refusal=lambda url: HELD)
    with pytest.raises(ToolError) as error:
        sess.open({'url': ORIGIN + '/checkout-forwarded', 'effect': 'read'})
    assert error.value.code == HELD and driver.log == []


# ------------------------------------------------------------ the rule itself, per route

@pytest.mark.parametrize('target,expected', [
    (effect_target(TARGET_API, 'notes', ('notes.test',)), 'effect_route_unavailable'),   # API and code run
    (effect_target(TARGET_CONNECTION, 'notes', ('notes.test',)), 'effect_route_unavailable'),   # connectors
    (None, None),   # an unkeyed capability: held only in a carried scope, as before
])
def test_the_other_routes_are_unchanged_after_a_browser_change(case, target, expected):
    _line, _job, _receipt, later = later_run(case)
    with case.store.db() as db:
        before = effect_mutation_refusal(db, case.store, later['id'], target)
        narrowed = effect_mutation_refusal(db, case.store, later['id'], target, page_load=True)
    assert before == narrowed == expected


def test_only_a_page_load_on_the_page_route_is_released(case):
    _line, _job, _receipt, later = later_run(case)
    page = effect_target(TARGET_PAGE, 'notes.test', ('notes.test',))
    with case.store.db() as db:
        assert effect_mutation_refusal(db, case.store, later['id'], page) == 'effect_route_unavailable'
        assert effect_mutation_refusal(db, case.store, later['id'], page, page_load=True) is None


def test_the_changing_work_itself_is_unchanged(case):
    """Within the Work that changed something, the page route was and stays open to both rules."""
    _line, job, _receipt, = changed_on_line(case)[:3]
    page = effect_target(TARGET_PAGE, 'notes.test', ('notes.test',))
    api = effect_target(TARGET_API, 'notes', ('notes.test',))
    with case.store.db() as db:
        assert effect_mutation_refusal(db, case.store, job['id'], page) is None
        assert effect_mutation_refusal(db, case.store, job['id'], page, page_load=True) is None
        assert effect_mutation_refusal(db, case.store, job['id'], api) == 'effect_route_unavailable'
        assert effect_mutation_refusal(db, case.store, job['id'], api, page_load=True) == 'effect_route_unavailable'
