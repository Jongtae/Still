"""#1779: a check a run adds to its timed row works between the row's regular runs; it does not replace them.

Evidence class: model-free, the real QuickStore, AgentService, code_run proof and condition-check
scheduler with fixture processes (as ``test_run_adds_check_1259``).  No live model or API.
"""
import json

from personal_agent import condition_checks as checks
from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_condition_check_replace_972 import edit, proof_in
from test_condition_checks_972 import ARGS, case, current, finish, prepared, status, tick, wake_job  # noqa: F401 - fixture
from test_run_adds_check_1259 import running, window_row

CHECK = {**ARGS, 'every_seconds': 60}


def handoff(c, work):
    [event] = [event['trace'] for event in c.store.task_events(work['id']) if event['tool'] == prep.CHECK_EVENT_TOOL]
    return event


def checked_row(c):
    """A 5-minute window row whose first run added a 1-minute check, settled."""
    row, work = running(c, window_row(c, until=3600))
    proof_in(c, work, CHECK)
    assert edit(c, row, work, CHECK)['applied']
    finish(c, row)
    return row, work


def quiet_until(c, row, offset):
    """Quiet check runs every minute up to ``offset`` seconds after the row's first slot."""
    while current(c, row)['check_next_at'] <= row['due_at'] + offset:
        c.clock[0] = current(c, row)['check_next_at']
        tick(c)
        if current(c, row)['state'] == prep.STATE_RUNNING:
            return True
    return False


def test_a_quiet_check_still_starts_the_rows_regular_run_at_its_slot(case):
    c = case
    row, first = checked_row(c)
    assert current(c, row)['slot_seconds'] == 300
    # Quiet runs before the next 5-minute slot do not wake the AI.
    assert not quiet_until(c, row, 240)
    assert status(c, row)['wakes'] == 0
    # The run at or after the slot starts the row's regular run as a wake, with the regular-run note.
    assert quiet_until(c, row, 360)
    regular = wake_job(c, row)
    assert regular['id'] != first['id'] and '~wake-' in regular['request_key']
    trace = handoff(c, regular)
    assert trace['kind'] == 'quiet'
    assert trace['output'] == msg('checks.regular_run', minutes=5)
    after = status(c, row)
    # It is a run the row had already: the check's own wake allowance is untouched.
    assert after['wakes'] == 0 and after['regular_runs'] == 1
    assert after['slot_at'] == row['due_at'] + 600
    # After the regular run settles, the check goes on and the next slot comes 5 minutes later.
    finish(c, row)
    assert current(c, row)['state'] == prep.STATE_SCHEDULED
    assert not quiet_until(c, row, 540)
    assert quiet_until(c, row, 660)
    assert status(c, row)['regular_runs'] == 2


def test_the_check_runs_at_the_rows_slot_so_the_regular_run_is_on_time_1969(case):
    c = case
    row, work = running(c, window_row(c, until=3600))
    proof_in(c, work, CHECK)
    assert edit(c, row, work, CHECK)['applied']
    c.clock[0] = row['due_at'] + 210  # the first run took until here, so checks fall at :30 past the minute
    finish(c, row)
    assert current(c, row)['check_next_at'] == row['due_at'] + 270
    assert quiet_until(c, row, 360)
    assert c.clock[0] == row['due_at'] + 300
    # The check after a run that ended shortly before the next slot is followed by one at that slot.
    c.clock[0] = row['due_at'] + 570
    finish(c, row)
    tick(c)
    assert current(c, row)['state'] == prep.STATE_SCHEDULED
    assert current(c, row)['check_next_at'] == row['due_at'] + 600


def test_a_hit_counts_as_the_slots_run_and_moves_the_next_slot(case):
    c = case
    row, _ = checked_row(c)
    c.clock[0] = current(c, row)['check_next_at']
    tick(c)  # quiet: the next slot is recorded
    c.clock[0] = row['due_at'] + 290
    with c.store.db() as db:
        db.execute('UPDATE preparations SET check_next_at=? WHERE id=?', (c.clock[0], row['id']))
    tick(c, {'stdout': 'hit'})
    woken = wake_job(c, row)
    assert handoff(c, woken)['output'] == 'hit'
    assert status(c, row)['wakes'] == 1 and status(c, row)['slot_at'] == row['due_at'] + 300
    c.clock[0] = row['due_at'] + 295
    finish(c, row)
    # The slot that came while the woken run worked is taken by the next quiet run.
    assert quiet_until(c, row, 420)
    assert status(c, row).get('regular_runs') == 1


def test_a_watch_set_up_with_its_check_has_no_regular_runs(case):
    c = case
    row = prepared(c, every=60, until=3600)
    assert row['slot_seconds'] is None
    for _ in range(12):
        c.clock[0] = current(c, row)['check_next_at']
        tick(c)
    assert current(c, row)['state'] == prep.STATE_SCHEDULED
    assert status(c, row)['wakes'] == 0 and 'slot_at' not in status(c, row)


def test_an_undone_first_check_ends_the_regular_wakes_with_the_check(case):
    c = case
    row, _ = checked_row(c)
    c.preps.restore(row['id'])
    restored = current(c, row)
    assert (restored['check_spec'], restored['slot_seconds'], restored['every_seconds']) == (None, None, 300)


def test_a_stored_first_check_gets_its_cadence_back_from_its_receipt(case):
    c = case
    row, _ = checked_row(c)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET slot_seconds=NULL WHERE id=?', (row['id'],))
        prep.migrate(db)
    assert current(c, row)['slot_seconds'] == 300
    # An undone receipt or a watch stays without one.
    watch = prepared(c, every=60, until=3600)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET slot_seconds=NULL, self_change_undone=1 WHERE id=?', (row['id'],))
        prep.migrate(db)
    assert current(c, row)['slot_seconds'] is None and current(c, watch)['slot_seconds'] is None
    assert checks.DAILY_WAKES  # the hit-wake cap is unchanged


def test_only_the_last_run_of_a_watch_can_leave_something_pending_1971(case):
    c = case
    row, work = running(c, window_row(c, until=600))
    assert c.service.effect_pending_notice(work) == ''
    c.clock[0] = row['due_at'] + 601
    assert c.service.effect_pending_notice(work) == msg('effects.pending_retained')


def test_a_scheduled_runs_own_report_is_not_called_unfinished_1988(case):
    c = case
    row, work = running(c, window_row(c, until=600))
    c.clock[0] = row['due_at'] + 601
    assert c.service.effect_pending_notice(work, reported=True) == ''
    # A run that stopped without a report still says so, and so does Work the owner asked for directly.
    assert c.service.effect_pending_notice(work) == msg('effects.pending_retained')
    asked = c.store.job(c.store.enqueue('change it', 'owner-asked', owner_typed=True))
    assert c.service.effect_pending_notice(asked, reported=True) == msg('effects.pending_retained')


def test_a_failing_check_pauses_only_itself_and_the_regular_run_still_comes_2042(case):
    # #2042 live: three failures woke the row and paused it 15 minutes, and three 5-minute rounds did not run.
    c = case
    row, first = checked_row(c)
    fail = {'exit': 1, 'stderr': 'Traceback: boom'}
    for _ in range(checks.FAILURE_LIMIT):
        c.clock[0] = current(c, row)['check_next_at']
        tick(c, fail)
        assert current(c, row)['state'] != prep.STATE_RUNNING, 'no wake between the regular runs'
    paused = status(c, row)
    assert current(c, row)['state'] == prep.STATE_PAUSED and paused['wakes'] == 0
    assert paused['resume_at'] == row['due_at'] + 300, 'the check is back at the next regular slot'
    with c.store.db() as db:
        told = [m[0] for m in db.execute("SELECT content FROM messages WHERE role='assistant'")]
    assert not any(msg('checks.failures') in m for m in told), 'the work goes on, so the owner is not told it paused'
    # At the slot the check runs again; it fails, and the row's regular run starts and is told why.
    c.clock[0] = paused['resume_at']
    tick(c, fail)
    regular = wake_job(c, row)
    assert regular['id'] != first['id']
    trace = handoff(c, regular)
    assert trace['kind'] == 'failure'
    assert trace['output'].startswith(msg('checks.regular_run', minutes=5)) and 'boom' in trace['output']
    assert status(c, row)['regular_runs'] == 1 and status(c, row)['wakes'] == 0
    # The run is told the regular runs go on and when the next one is, so it schedules none itself.
    fact = c.service.preparations_service.preparation_run_fact(regular)
    assert msg('checks.scheduled_regular', minutes=5,
               due=prep.local_text(row['due_at'] + 600, row['timezone'])) in fact
    assert msg('checks.scheduled') not in fact
    # The last run of the row is told so, not that another follows.
    for change in ({'until_at': row['due_at'] + 600}, {'max_runs': current(c, row)['run_count']}):
        with c.store.db() as db:
            db.execute(f"UPDATE preparations SET {next(iter(change))}=? WHERE id=?", (*change.values(), row['id']))
        fact = c.service.preparations_service.preparation_run_fact(regular)
        assert msg('preparations.run_last') in fact and 'scheduled_regular' not in fact
        assert msg('checks.scheduled_regular', minutes=5, due=prep.local_text(row['due_at'] + 600, row['timezone'])) not in fact
        with c.store.db() as db:
            db.execute('UPDATE preparations SET until_at=?, max_runs=? WHERE id=?', (row['until_at'], row['max_runs'], row['id']))
    finish(c, row)
    assert current(c, row)['state'] == prep.STATE_SCHEDULED


def test_a_failing_check_of_a_watch_still_wakes_and_pauses(case):
    # A watch has no regular runs: its failures wake the AI and pause the check as before.
    c = case
    row, work = running(c, window_row(c, until=3600))
    proof_in(c, work, CHECK)
    with c.store.db() as db:
        db.execute('UPDATE preparations SET slot_seconds=NULL WHERE id=?', (row['id'],))
    assert edit(c, row, work, CHECK)['applied']
    with c.store.db() as db:
        db.execute('UPDATE preparations SET slot_seconds=NULL WHERE id=?', (row['id'],))
    finish(c, row)
    for _ in range(checks.FAILURE_LIMIT):
        c.clock[0] = current(c, row)['check_next_at']
        tick(c, {'exit': 1, 'stderr': 'boom'})
    assert status(c, row)['wakes'] == 1 and status(c, row)['paused'] == 'failures'
    assert status(c, row)['resume_at'] - c.clock[0] >= checks.FAILURE_COOLDOWN


def test_a_reply_that_waits_only_for_the_owners_press_is_not_called_unfinished_2332(case, monkeypatch):
    c = case
    asked = c.store.job(c.store.enqueue('change it', 'owner-asked', owner_typed=True))
    line = msg('effects.pending_retained')
    assert c.service.effect_pending_notice(asked, reported=True) == line, 'nothing waits for the owner'
    row = c.service.preparations.create(kind='prepare', goal='fixture', due_at=c.clock[0] + 3600, timezone='UTC', channel='web',
                                        state=prep.STATE_PROPOSED, created_from=asked['id'], recurrence=None)
    assert c.service.work_waits_for_owner(asked), row
    assert c.service.effect_pending_notice(asked, reported=True) == ''
    # Without a reply nobody has said it yet.
    assert c.service.effect_pending_notice(asked) == line
