"""#1402: the run judgment's schedule fact states a bounded rule's end and run total.

A schedule bounded by its own rule (``COUNT``/``UNTIL``) stores no ``until_at``; the fact used to say
"schedule ends: none".  It now states the last slot the scheduler itself can run, expanded by the same
rule reading as ``next_rule_slot``, and for a COUNT rule how many runs it holds.
"""
import time
from datetime import datetime, timezone

from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_condition_checks_972 import case, current  # noqa: F401
from test_continuous_line_1218 import at, owner


def ts(*args):
    return datetime(*args, tzinfo=timezone.utc).timestamp()


def test_last_rule_slot_follows_the_scheduler():
    start = ts(2026, 11, 29, 8)
    last = prep.last_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY;COUNT=21', rule_start=start)
    assert last == ts(2026, 12, 19, 8)
    # The scheduler runs that slot and nothing after it.
    assert prep.next_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY;COUNT=21', last - 1, start, 20) == last
    assert prep.next_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY;COUNT=21', last, start, 20) is None
    # UNTIL includes its whole local day.
    assert prep.last_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY;UNTIL=20261203', start) == ts(2026, 12, 3, 8)
    # A far UNTIL is not expanded past the bound: unknown, and quickly.
    began = time.monotonic()
    assert prep.last_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY;UNTIL=99991231', start) is None
    assert time.monotonic() - began < 1
    # COUNT's maximum fits the bound.
    assert prep.last_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY;COUNT=366', start) == start + 365 * 86400
    # Unbounded, not a rule, or COUNT with no start of its own: unknown.
    assert prep.last_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY', start) is None
    assert prep.last_rule_slot(start, 'UTC', 'daily', start) is None
    assert prep.last_rule_slot(start, 'UTC', 'RRULE:FREQ=DAILY;COUNT=3', None) is None


def test_last_rule_slot_keeps_wall_time_across_dst():
    start = datetime(2026, 3, 7, 8, tzinfo=prep.zone('America/New_York')).timestamp()
    last = prep.last_rule_slot(start, 'America/New_York', 'RRULE:FREQ=DAILY;COUNT=3', start)
    assert datetime.fromtimestamp(last, prep.zone('America/New_York')).strftime('%m-%d %H:%M') == '03-09 08:00'


def test_schedule_end_prefers_the_stored_end():
    row = {'until_at': 123.0, 'due_at': 0.0, 'timezone': 'UTC', 'recurrence': 'RRULE:FREQ=DAILY;COUNT=2', 'rule_start': 0.0}
    assert prep.schedule_end(row) == 123.0
    assert prep.schedule_end({**row, 'until_at': None}) == 86400.0
    assert prep.rule_run_total('RRULE:FREQ=DAILY;COUNT=21') == 21
    assert prep.rule_run_total('RRULE:FREQ=DAILY;UNTIL=20261203') is None
    assert prep.rule_run_total(None) is None


def count_row(c, job, rrule='FREQ=DAILY;COUNT=3'):
    result = c.service.preparation_scheduler(job, '')({
        'kind': 'prepare', 'goal': 'Record the lists each morning', 'offer': 'Record each morning',
        'due': at(c.clock[0] + 60), 'rrule': rrule, 'timezone': 'UTC',
    })
    return c.preps.get(result['preparation_id'])


def test_the_judgment_is_told_a_count_schedules_end_and_total(case):
    c = case
    setup = owner(c, 'Each morning for three days, record the lists', 'setup')
    row = count_row(c, setup)
    assert row['until_at'] is None and row['rule_start'] is not None
    end = prep.local_text(row['rule_start'] + 2 * 86400, 'UTC')
    told = c.service.work_schedule_fact(setup)
    assert told == msg('preparations.schedule_set_up_work', id=row['id'], state=row['state'], goal=row['goal_text'],
                       next=prep.local_text(row['due_at'], 'UTC'), end=end)
    c.clock[0] = row['due_at']
    assert c.preps.start(row, channel='web', chat_id=None, now=c.clock[0])
    run = c.store.job(current(c, row)['last_run_job_id'])
    fact = c.service.work_schedule_fact(run)
    assert fact == (msg('preparations.schedule_run', id=row['id'], run=1, state=prep.STATE_RUNNING,
                        next=prep.local_text(row['due_at'] + 86400, 'UTC'), end=end)
                    + ' ' + msg('preparations.schedule_run_total', total=3))
    assert msg('label.none') not in fact


def test_an_unbounded_rule_still_says_no_end(case):
    c = case
    row = count_row(c, owner(c, 'Every morning, record the lists', 'setup'), rrule='FREQ=DAILY')
    c.clock[0] = row['due_at']
    assert c.preps.start(row, channel='web', chat_id=None, now=c.clock[0])
    fact = c.service.work_schedule_fact(c.store.job(current(c, row)['last_run_job_id']))
    assert fact == msg('preparations.schedule_run', id=row['id'], run=1, state=prep.STATE_RUNNING,
                       next=prep.local_text(row['due_at'] + 86400, 'UTC'), end=msg('label.none'))
