"""#1382: a browser change a line made is named until the owner's AI reads it back, then carries that read-back.

Real local code: the line store, the scheduled run, ``run_agent`` and ``Capabilities`` with the browser session,
the effect rule (``record_effect``), the line's ``entrusted_line`` handler and its account.  The model's tool calls
and the browser driver (``FakeDriver``) are fixtures; no site, account or model is called.  The receipt is the
browser step's own record; the read-back is the owner's AI's report, and Still checks only that this Work read
the same page host after the step.
"""
import json

import pytest

from personal_agent.agent_runtime import ToolError, browser_step_kind, record_effect
from personal_agent.messages import msg

from test_browser_session import FakeDriver
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_rehearsal_counts_1356 import line_work, loop
from test_api_requests import tool_call

PAGES = {'/items': '<title>Notes</title><form method="post" action="/posted">'
                   '<button type="submit">Send note</button></form>',
         '/posted': '<title>Posted</title><p>Done</p>'}


def press(body):
    page = json.loads([m for m in body['messages'] if m.get('role') == 'tool'][-1]['content'])
    target = next(element['n'] for element in page['elements'] if element['name'] == 'Send note')
    return {'tool_calls': [tool_call('press', 'browser_click', target=str(target), effect='payment')]}


def browser_rows(c, job, tool):
    with c.store.db() as db:
        return [dict(row) for row in db.execute("SELECT id,status,detail FROM tool_events WHERE job_id=? AND tool=? "
                                                "AND status!='running' ORDER BY id", (job['id'], tool))]


def changed_on_line(c):
    """A line's unattended run presses a payment form's submit under the owner's payment autonomy."""
    switch(c, True)
    line, job = line_work(c, False)
    driver = FakeDriver(pages=PAGES, origin='https://notes.test')
    loop(c, job, [tool_call('page', 'browser_open', url='https://notes.test/items?ref=abc', effect='read'), press],
         browser=lambda: driver)
    assert driver.posts == [('post', '/posted')]
    [click] = browser_rows(c, job, 'browser_click')
    assert click['status'] == 'succeeded'
    return line, job, click['id'], driver


def read_page(c, job, url, driver=None):
    """The owner's AI looks again: a browser read in ``job``."""
    driver = driver or FakeDriver(pages=PAGES, origin='https://notes.test')
    loop(c, job, [tool_call('again', 'browser_open', url=url, effect='read')], browser=lambda: driver)


def report(c, job, line, receipt, outcome):
    handle = c.service.preparations_service.line_handler(job)
    return handle({'action': 'read_back', 'line': line, 'receipt': str(receipt), 'outcome': outcome})


def evidence_of(c, receipt):
    with c.store.db() as db:
        return json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()['detail'])['evidence']


def test_a_browser_change_is_named_until_read_back(case):
    line, job, receipt, _ = changed_on_line(case)
    lines = case.service.preparations_service
    effects = lines.line_effects(line)
    assert (effects['sent'], effects['awaiting_browser_read_back']) == (1, 1)
    [item] = effects['awaiting_browser_read_back_items']
    assert item == {'receipt': str(receipt), 'operation': 'browser_click', 'host': 'notes.test', 'step': 'payment',
                    'read': 'none'}
    assert effects['awaiting_connector_read_back'] == 0 and effects['awaiting_read_back'] == 0
    text = lines.line_effects_text(effects)
    assert msg('lines.effects_receipt', receipt=receipt) in text and 'read_back' in text
    assert 'notes.test' in text
    for leaked in ('/items', '/posted', 'ref=abc', 'Send note', 'Done'):
        assert leaked not in text, 'never a path, query or page content'


def test_a_read_back_reported_after_reading_the_host_is_recorded_as_the_ais_report(case):
    line, job, receipt, _ = changed_on_line(case)
    read_page(case, job, 'https://notes.test/posted')
    result = report(case, job, line, receipt, 'applied')
    read_back = evidence_of(case, receipt)['read_back']
    assert result == {'receipt': str(receipt), 'read_back': read_back}
    assert read_back['outcome'] == 'applied' and read_back['attributed_to'] == 'owner-ai'
    [_first, again] = browser_rows(case, job, 'browser_open')
    assert read_back['read_event'] == again['id'] > receipt
    effects = case.service.preparations_service.line_effects(line)
    assert effects['awaiting_browser_read_back'] == 0 and effects['sent'] == 1
    assert case.service.preparations_service.line_effects_text(effects) == ''


def test_a_read_back_still_open_keeps_it_named(case):
    line, job, receipt, _ = changed_on_line(case)
    read_page(case, job, 'https://notes.test/posted')
    report(case, job, line, receipt, 'unknown')
    effects = case.service.preparations_service.line_effects(line)
    assert effects['awaiting_browser_read_back'] == 1
    assert effects['awaiting_browser_read_back_items'][0]['read'] == 'open'


def test_not_applied_is_named_in_the_account_as_the_ais_report(case):
    line, job, receipt, _ = changed_on_line(case)
    read_page(case, job, 'https://notes.test/posted')
    report(case, job, line, receipt, 'not-applied')
    lines = case.service.preparations_service
    effects = lines.line_effects(line)
    assert effects['awaiting_browser_read_back'] == 0 and effects['not_applied'] == 0, 'the step stays a send'
    [item] = effects['read_back_not_applied_reported']
    assert item['receipt'] == str(receipt)
    assert lines.line_effects_text(effects) == '', 'nothing open: a run is not told'
    account = lines.line_effects_text(effects, account=True)
    named = ' '.join([msg('lines.effects_receipt', receipt=receipt), 'browser_click', 'notes.test', 'payment'])
    assert msg('lines.effects_read_back_not_applied_reported', items=named) in account
    assert msg('lines.effects_read_back_not_applied', items=named) not in account, "never told as the site's answer"


def test_a_report_with_no_read_after_the_step_records_nothing(case):
    """The run's own browser_open of the same host came before the press: it does not count."""
    line, job, receipt, _ = changed_on_line(case)
    assert browser_rows(case, job, 'browser_open')[0]['id'] < receipt
    with pytest.raises(ToolError):
        report(case, job, line, receipt, 'applied')
    assert 'read_back' not in evidence_of(case, receipt)


def test_a_read_of_another_host_records_nothing(case):
    line, job, receipt, _ = changed_on_line(case)
    read_page(case, job, 'https://elsewhere.test/posted')
    [_first, again] = browser_rows(case, job, 'browser_open')
    assert json.loads(again['detail'])['evidence']['url'].startswith('https://elsewhere.test/'), 'the read ran'
    with pytest.raises(ToolError):
        report(case, job, line, receipt, 'applied')
    assert 'read_back' not in evidence_of(case, receipt)


def test_a_paired_same_host_read_is_accepted_where_another_host_is_refused(case):
    """The pair of the case above: the same fixture with the host the step recorded is accepted."""
    line, job, receipt, _ = changed_on_line(case)
    read_page(case, job, 'https://elsewhere.test/posted')
    with pytest.raises(ToolError):
        report(case, job, line, receipt, 'applied')
    read_page(case, job, 'https://notes.test/posted')
    report(case, job, line, receipt, 'applied')
    assert evidence_of(case, receipt)['read_back']['outcome'] == 'applied'


def test_a_receipt_that_is_not_a_browser_change_records_nothing(case):
    line, job, receipt, _ = changed_on_line(case)
    read_page(case, job, 'https://notes.test/posted')
    [first, again] = browser_rows(case, job, 'browser_open')
    with case.store.db() as db:
        before = [row['detail'] for row in db.execute('SELECT detail FROM tool_events ORDER BY id')]
        newest = db.execute('SELECT MAX(id) FROM tool_events').fetchone()[0]
    for other in (first['id'], again['id'], newest + 50, 'x'):
        with pytest.raises(ToolError):
            report(case, job, line, other, 'applied')
    with case.store.db() as db:
        after = [row['detail'] for row in db.execute('SELECT detail FROM tool_events ORDER BY id')]
    assert after[:len(before)] == before, 'no record changed'


def test_a_receipt_of_another_line_is_not_read_back(case):
    line, job, receipt, _ = changed_on_line(case)
    other_line = case.service.lines.open(case.owner, task='Another watch', report_promise='Report')['line_id']
    plain = case.store.job(case.store.enqueue('Did the note on the other watch go through?', 'plain-1382'))
    read_page(case, plain, 'https://notes.test/posted')
    with pytest.raises(ToolError):
        report(case, plain, other_line, receipt, 'applied')
    read_page(case, job, 'https://notes.test/posted')
    with pytest.raises(ToolError):
        report(case, job, other_line, receipt, 'applied')
    assert 'read_back' not in evidence_of(case, receipt)


def test_a_later_run_of_the_same_row_reads_the_site_before_its_report_counts(case):
    """#1401: a later run of the row may read the site back; its report still needs its own newer read.

    The earlier run's reads do not count for it, and the read-back is accepted once the later run read the host.
    """
    from test_condition_checks_972 import finish
    from test_refused_effects_1250 import woken
    line, job, receipt, _ = changed_on_line(case)
    row = case.service.preparations_service.line_rows(line)[0]
    finish(case, row)
    case.clock[0] += 3600
    later = woken(case, row)
    assert later['id'] != job['id']
    with pytest.raises(ToolError):
        report(case, later, line, receipt, 'applied')
    assert 'read_back' not in evidence_of(case, receipt)
    read_page(case, later, 'https://notes.test/posted')
    [(status, detail)] = [(item['status'], json.loads(item['detail'])) for item in browser_rows(case, later, 'browser_open')]
    assert (status, detail.get('code')) == ('succeeded', None)
    report(case, later, line, receipt, 'applied')
    assert evidence_of(case, receipt)['read_back']['outcome'] == 'applied'
    assert case.service.preparations_service.line_effects(line)['awaiting_browser_read_back'] == 0


def test_an_owner_work_about_the_line_can_read_back_a_runs_change(case):
    """A Work outside the row's lineage (the owner's own, naming the line) reads the site again and reports."""
    line, job, receipt, _ = changed_on_line(case)
    plain = case.store.job(case.store.enqueue('Did the note go through?', 'plain-1382-own', owner_typed=True))
    read_page(case, plain, 'https://notes.test/posted')
    report(case, plain, line, receipt, 'applied')
    read_back = evidence_of(case, receipt)['read_back']
    assert read_back['attributed_to'] == 'owner-ai' and read_back['read_event'] > receipt
    assert case.service.preparations_service.line_effects(line)['awaiting_browser_read_back'] == 0


def test_the_step_kind_names_an_observed_submit_before_the_declaration():
    """A released or resumed submit is named by what Still observed, whatever browser call carried it."""
    submitted = {'declared_effect': 'read', 'evidence': {'observed_step': {'posted': True, 'approved': True}}}
    assert browser_step_kind(submitted) == 'submit'
    assert browser_step_kind({'declared_effect': 'mutate', 'evidence': {'observed_step': {'posted': False, 'approved': False}}}) == 'mutate'
    assert browser_step_kind({'evidence': {}}) == 'change'


def test_a_submit_carried_by_a_read_call_is_named_awaiting(case):
    """The resumed self-set submit is released inside whichever browser call came next; its record shows the post."""
    line, job, receipt, _ = changed_on_line(case)
    with case.store.db() as db:
        detail = {'scope': 'main', 'call_id': 'resumed', 'host_action': 'browser_read', 'declared_effect': 'read',
                  'evidence': {'url': 'https://notes.test/posted', 'observed_step': {'posted': True, 'approved': True}}}
        resumed = db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                             (job['id'], 'browser_read', 'succeeded', json.dumps(detail), case.clock[0])).lastrowid
    items = case.service.preparations_service.line_effects(line)['awaiting_browser_read_back_items']
    assert [(item['receipt'], item['operation'], item['step']) for item in items] == [
        (str(receipt), 'browser_click', 'payment'), (str(resumed), 'browser_read', 'submit')]


@pytest.mark.parametrize('outcome', ['applied', 'not-applied', 'unknown'])
def test_a_read_back_changes_no_effect_class_hold_or_count(case, outcome):
    """No new hold, no released one: the step's class, the Work's effect state and the counts stay as they were."""
    line, job, receipt, _ = changed_on_line(case)
    read_page(case, job, 'https://notes.test/posted')
    lines = case.service.preparations_service
    counts = ('sent', 'not_applied', 'unconfirmed', 'refused', 'asked', 'rehearsed')

    def state():
        detail = json.loads(next(row for row in browser_rows(case, job, 'browser_click') if row['id'] == receipt)['detail'])
        effects = lines.line_effects(line)
        return (record_effect('browser_click', detail, 'succeeded'), case.service.work_effect_state(job['id']),
                case.service.goal_upgrade_allowed(job['id']), {key: effects[key] for key in counts})

    before = state()
    report(case, job, line, receipt, outcome)
    assert state() == before
    assert 'resolution' not in evidence_of(case, receipt), 'a read-back never rewrites the send'


def test_a_step_with_no_recorded_host_is_named_but_cannot_be_matched(case):
    """Narrowed scope: Still cannot match a read to a step whose record kept no page address."""
    line, job, receipt, _ = changed_on_line(case)
    with case.store.db() as db:
        detail = json.loads(db.execute('SELECT detail FROM tool_events WHERE id=?', (receipt,)).fetchone()['detail'])
        detail['evidence'].pop('url')
        db.execute('UPDATE tool_events SET detail=? WHERE id=?', (json.dumps(detail), receipt))
    [item] = case.service.preparations_service.line_effects(line)['awaiting_browser_read_back_items']
    assert 'host' not in item and item['receipt'] == str(receipt)
    read_page(case, job, 'https://notes.test/posted')
    with pytest.raises(ToolError):
        report(case, job, line, receipt, 'applied')
    assert 'read_back' not in evidence_of(case, receipt)
