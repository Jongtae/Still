"""#1597: a temporary failure is run again inside its slot, and a check paused for failures resumes after a cool-down.

Real SQLite and scheduler, injected sandbox processes and a fake clock (``test_condition_checks_972``).
"""
from email.utils import formatdate
import json
from types import SimpleNamespace

from personal_agent import condition_checks as checks, preparations as prep
from test_code_run import FakeProcess
from test_condition_checks_972 import HOST, case, current, finish, prepared, status  # noqa: F401 (fixture)

EVERY = 60
REQUEST = {'host': HOST, 'method': 'GET', 'path': '/quote'}


def fake_waits(c):
    waits = []

    def wait(seconds):
        waits.append(seconds)
        c.clock[0] += seconds
        return False
    c.checks.wait = wait
    return waits


def slot(c, *results):
    """Run one due slot whose attempts end with ``results``; returns the processes left unused."""
    c.processes.extend(FakeProcess(requests=[REQUEST], result=result) for result in results)
    assert c.checks.run_due()
    left = len(c.processes)
    c.processes.clear()
    return left


TEMPFAIL = {'exit': checks.TEMPFAIL_EXIT, 'stderr': 'HTTP 500'}


def test_two_temporary_failures_then_success_count_as_one_good_run(case):
    c = case
    waits = fake_waits(c)
    row = prepared(c, every=EVERY)
    assert slot(c, TEMPFAIL, TEMPFAIL, {'exit': 0, 'stdout': ''}) == 0
    assert waits == [2, 4]
    now = status(c, row)
    assert now['last_result'] == 'quiet' and now['failures'] == 0
    # One slot is one run; each attempt's request went out and is counted once.
    assert now['runs'] == 1 and now['host_requests'] == {HOST: 3}
    assert current(c, row)['state'] == prep.STATE_SCHEDULED


def test_a_permanent_failure_counts_at_once_without_another_attempt(case):
    c = case
    waits = fake_waits(c)
    row = prepared(c, every=EVERY)
    assert slot(c, {'exit': 1, 'stderr': 'HTTP 404'}, {'exit': 0}) == 1
    assert waits == []
    assert status(c, row)['failures'] == 1 and status(c, row)['host_requests'] == {HOST: 1}


def test_retry_after_is_honored_and_a_long_one_is_not_waited_out(case):
    c = case
    waits = fake_waits(c)
    row = prepared(c, every=EVERY)
    assert slot(c, {**TEMPFAIL, 'stderr': 'HTTP 503\nRetry-After: 7'}, {'exit': 0}) == 0
    assert waits == [7]
    assert status(c, row)['failures'] == 0
    c.clock[0] = current(c, row)['check_next_at']
    date = formatdate(c.clock[0] + 9, usegmt=True)
    assert slot(c, {**TEMPFAIL, 'stderr': f'retry-after: {date}'}, {'exit': 0}) == 0
    assert waits == [7, 9]
    c.clock[0] = current(c, row)['check_next_at']
    # Longer than the slot can wait: the run counts as a failure now, nothing is run again.
    assert slot(c, {**TEMPFAIL, 'stderr': 'Retry-After: 120'}, {'exit': 0}) == 1
    assert waits == [7, 9] and status(c, row)['failures'] == 1


def exhausted_slots(c, row, count):
    for _ in range(count):
        c.clock[0] = max(c.clock[0], current(c, row)['check_next_at'])
        assert slot(c, TEMPFAIL, TEMPFAIL, TEMPFAIL) == 0


def test_slots_that_exhaust_their_attempts_pause_then_resume_after_a_cool_down(case):
    c = case
    fake_waits(c)
    row = prepared(c, every=EVERY, until=6 * 3600)
    exhausted_slots(c, row, checks.FAILURE_LIMIT - 1)
    assert status(c, row)['failures'] == checks.FAILURE_LIMIT - 1
    assert current(c, row)['state'] == prep.STATE_SCHEDULED
    exhausted_slots(c, row, 1)
    paused = status(c, row)
    assert paused['paused'] == 'failures' and paused['pause_streak'] == 1
    assert paused['resume_at'] == c.clock[0] + checks.FAILURE_COOLDOWN
    # The failure woke the AI; the row returns paused when that Work ends, as before.
    finish(c, row)
    assert current(c, row)['state'] == prep.STATE_PAUSED
    c.clock[0] = paused['resume_at'] - 1
    assert not c.checks.run_due()
    c.clock[0] = paused['resume_at']
    assert slot(c, {'exit': 0, 'stdout': ''}) == 0
    resumed = status(c, row)
    assert current(c, row)['state'] == prep.STATE_SCHEDULED
    assert resumed['failures'] == 0 and resumed['last_result'] == 'quiet'
    assert 'paused' not in resumed and 'resume_at' not in resumed and 'pause_streak' not in resumed


def test_a_second_pause_in_a_row_waits_twice_as_long_and_sends_no_second_notice(case, monkeypatch):
    c = case
    fake_waits(c)
    row = prepared(c, every=EVERY, until=6 * 3600)
    # No AI wake starts: the failures pause is settled by the check itself, with the owner notice.
    monkeypatch.setattr(c.preps, 'start', lambda *args, **kwargs: False)
    exhausted_slots(c, row, checks.FAILURE_LIMIT)
    first = status(c, row)
    assert current(c, row)['state'] == prep.STATE_PAUSED and first['pause_streak'] == 1
    def notices():
        with c.store.db() as db:
            return [item['content'] for item in db.execute(
                'SELECT content FROM messages WHERE job_id LIKE ?', (f"check:{row['id']}:%",))]
    [notice] = notices()
    # The notice says when it runs again, in the owner's terms.
    when = prep.local_text(first['resume_at'], current(c, row)['timezone'], c.service.home_zone())
    assert when in notice
    c.clock[0] = first['resume_at']
    exhausted_slots(c, row, checks.FAILURE_LIMIT)
    second = status(c, row)
    assert current(c, row)['state'] == prep.STATE_PAUSED and second['pause_streak'] == 2
    assert second['resume_at'] == c.clock[0] + 2 * checks.FAILURE_COOLDOWN
    assert notices() == [notice]


def test_a_requested_pause_or_another_reason_is_not_resumed(case):
    c = case
    fake_waits(c)
    row = prepared(c, every=EVERY, until=6 * 3600)
    exhausted_slots(c, row, checks.FAILURE_LIMIT)
    finish(c, row)
    resume_at = status(c, row)['resume_at']
    # The owner (or the woken Work) pausing it again holds it.
    c.preps.pause(row['id'])
    assert 'resume_at' not in status(c, row)
    c.clock[0] = resume_at + 1
    assert not c.checks.run_due()
    assert current(c, row)['state'] == prep.STATE_PAUSED
    # A pause for another reason never carries a cool-down.
    with c.store.db() as db:
        db.execute('UPDATE preparations SET check_status=? WHERE id=?',
                   (json.dumps({'paused': 'setup_missing', 'resume_at': c.clock[0] - 1}), row['id']))
    assert not c.checks.run_due()


def test_an_attempt_that_claimed_a_state_change_is_never_run_again(case):
    c = case
    result = {'exit_status': checks.TEMPFAIL_EXIT}
    clean = SimpleNamespace(_claims=[], _asked=[], changed_state=False)
    assert c.checks._retry_wait(result, clean, None, 0, c.clock[0], EVERY) == 2
    assert c.checks._retry_wait(result, SimpleNamespace(**{**vars(clean), '_claims': [1]}), None, 0, c.clock[0], EVERY) is None
    assert c.checks._retry_wait(result, SimpleNamespace(**{**vars(clean), '_asked': [1]}), None, 0, c.clock[0], EVERY) is None
    assert c.checks._retry_wait(result, clean, SimpleNamespace(claimed={'r': 1}), 0, c.clock[0], EVERY) is None
    assert c.checks._retry_wait({**result, 'timed_out': True}, clean, None, 0, c.clock[0], EVERY) is None
    assert c.checks._retry_wait(result, clean, None, checks.TRANSIENT_RETRIES, c.clock[0], EVERY) is None
    # The attempts stay within the check's own interval.
    assert c.checks._retry_wait(result, clean, None, 0, c.clock[0], 2) is None
