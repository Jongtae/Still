"""#1416: an owner-typed Work replacing entrusted work keeps the standing the owner gave it.

Real SQLite, scheduler and payment gate; only the judgment is a fixture, and it says the owner did not
ask for scheduled work, so the explicit-request path (#1234/#1259) never supplies the standing.
"""
import pytest

from personal_agent import agent_runtime as runtime, preparations as prep
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401
from test_continuous_line_1218 import at, open_line, owner, schedule, start
from test_owner_root_delegation_1704 import earlier_version
from test_preparations import engine

WINDOW = {'every_minutes': '5'}


def entrusted(c, line_id, *, accepted_by=prep.ACCEPTED_OWNER_BUTTON, origin=None, until=900, standing_end=None,
              recurrence=None):
    window = None if recurrence else (300, c.clock[0] + until, until // 300)
    return c.preps.create(kind='prepare', goal='Trade within the limits', due_at=c.clock[0] + 60, timezone='UTC',
                          recurrence=recurrence, window=window, channel='web', created_from=c.owner,
                          state=prep.STATE_SCHEDULED, accepted_by=accepted_by, origin=origin, line_id=line_id,
                          standing_end=standing_end)


def replace(c, job, row, **args):
    c.service.use_decision_engine(engine(preparation=False))
    return schedule(c, job, row['line_id'], replaces=row['id'], goal='Trade within the revised limits', **args)


def review(c):
    return owner(c, 'Review the strategy and update it', 'review')


def may_pay(c, row):
    run = start(c, row)
    switch(c, True)
    return not c.service.self_set_run(run) and c.service._authorize_payment_autonomy(run, None, 'buy') is not None


@pytest.mark.parametrize('accepted_by', [prep.ACCEPTED_OWNER_REQUEST, prep.ACCEPTED_OWNER_BUTTON])
def test_owner_typed_replacement_keeps_the_standing_and_its_end(case, accepted_by):
    c = case
    end = c.preps.owner_day_end(c.clock[0])
    old = entrusted(c, open_line(c), accepted_by=accepted_by, standing_end=end)
    new = replace(c, review(c), old, **WINDOW, until=at(c.clock[0] + 900))
    assert (new['accepted_by'], new['standing_end']) == (accepted_by, end)
    assert new['id'] == old['id'] and earlier_version(c, new)['state'] == prep.STATE_CANCELLED   # #1753: in place
    assert may_pay(c, new)


def test_without_a_stored_end_the_standing_ends_with_the_replaced_row(case):
    c = case
    old = entrusted(c, open_line(c))
    cap = old['until_at'] + prep.run_seconds()
    new = replace(c, review(c), old, **WINDOW, until=at(c.clock[0] + 600))
    assert (new['accepted_by'], new['standing_end']) == (prep.ACCEPTED_OWNER_BUTTON, cap)
    assert may_pay(c, new)


def test_a_replacement_that_would_outlive_the_replaced_row_stands_only_until_its_end(case):
    # #1704 (intentional change): the replacement keeps the replaced row's root, and its authority ends at the
    # replaced row's end while the schedule runs on; before, it got no standing at all.
    c = case
    old = entrusted(c, open_line(c))
    cap = old['until_at'] + prep.run_seconds()
    new = replace(c, review(c), old, **WINDOW, until=at(old['until_at'] + 3600))
    assert (new['accepted_by'], new['standing_end'], new['root_id']) == (prep.ACCEPTED_OWNER_BUTTON, cap, old['root_id'])
    assert new['id'] == old['id'] and earlier_version(c, new)['state'] == prep.STATE_CANCELLED   # #1753: in place
    assert may_pay(c, new)
    c.clock[0] = cap
    assert c.service.row_standing_refusal(current(c, new)) == 'payment_autonomy.standing_required'


def test_a_stored_end_is_never_extended(case):
    c = case
    end = c.preps.owner_day_end(c.clock[0])
    old = entrusted(c, open_line(c), standing_end=end)
    # #1704: the schedule may outlive the stored end; its authority still ends there.
    new = replace(c, review(c), old, **WINDOW, until=at(end + 60))
    assert new['standing_end'] == end and new['root_id'] == old['root_id']
    c.clock[0] = end
    assert c.service.row_standing_refusal(current(c, new)) == 'payment_autonomy.standing_required'


def test_an_unbounded_rule_has_no_end_to_outlive(case):
    c = case
    old = entrusted(c, open_line(c), recurrence='daily')
    new = replace(c, review(c), old, due=at(c.clock[0] + 120))
    assert (new['accepted_by'], new['standing_end']) == (prep.ACCEPTED_OWNER_BUTTON, None)


@pytest.mark.parametrize(('accepted_by', 'origin'), [
    (prep.ACCEPTED_OWNER_WORK, None),                         # no standing to keep
    (prep.ACCEPTED_DAY_PLAN, prep.ORIGIN_DAY_PLAN),           # Still set it up
    (prep.ACCEPTED_OWNER_REQUEST, prep.ORIGIN_LINE_ACCOUNT),  # Still-set origin: the #1262 rule says none
])
def test_no_standing_is_created_where_the_replaced_row_had_none(case, accepted_by, origin):
    c = case
    old = entrusted(c, open_line(c), accepted_by=accepted_by, origin=origin)
    new = replace(c, review(c), old, **WINDOW, until=at(c.clock[0] + 600))
    assert not prep.has_owner_root(new)
    assert not may_pay(c, new)


def test_a_standing_that_already_ended_is_not_kept(case):
    c = case
    old = entrusted(c, open_line(c), until=500, standing_end=case.clock[0] + 600)
    c.clock[0] += 300
    with c.store.db() as db:  # the standing ended; the row itself still runs
        db.execute('UPDATE preparations SET standing_end=? WHERE id=?', (c.clock[0] - 1, old['id']))
    new = replace(c, review(c), current(c, old), **WINDOW, until=at(c.clock[0] + 300))
    assert not prep.has_owner_root(new)  # #1704: an ended root is not kept


def test_an_unattended_run_never_replaces_into_standing(case):
    c = case
    old = entrusted(c, open_line(c), accepted_by=prep.ACCEPTED_OWNER_WORK)
    run = start(c, old)
    with pytest.raises(runtime.ToolError):
        replace(c, run, old, **WINDOW, until=at(c.clock[0] + 600))
    assert current(c, old)['state'] in prep.ACTIVE_STATES
    assert current(c, old)['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert not any(row['root_id'] for row in all_rows(c))


def all_rows(c):
    with c.store.db() as db:
        return [dict(row) for row in db.execute('SELECT accepted_by,root_id FROM preparations')]


def steered_run(c, old, *, outside):
    run = start(c, old)
    source = c.store.enqueue('Review the strategy and update it', 'steer', owner_typed=True, owner_words=True)
    assert c.store.add_steer(run['id'], source, 'Review the strategy and update it')
    c.store.claim_steers(run['id'])
    if outside:
        c.store.mark_outside_content(run['id'], {'category': 'native-search', 'operation': 'web_search'})
    return c.store.job(run['id'])


def test_after_outside_content_the_steer_check_still_decides(case):
    c = case
    old = entrusted(c, open_line(c), accepted_by=prep.ACCEPTED_OWNER_BUTTON)
    run = steered_run(c, old, outside=True)
    with pytest.raises(runtime.ToolError) as refused:
        replace(c, run, old, **WINDOW, until=at(c.clock[0] + 600))
    assert refused.value.code == 'unattended_run'
    assert current(c, old)['state'] in prep.ACTIVE_STATES


def test_a_steered_replacement_keeps_the_existing_outcome(case):
    """A steer is not an owner-typed Work: without the judgment's yes it keeps no standing, as before."""
    c = case
    old = entrusted(c, open_line(c), accepted_by=prep.ACCEPTED_OWNER_BUTTON)
    run = steered_run(c, old, outside=False)
    new = replace(c, run, old, **WINDOW, until=at(c.clock[0] + 600))
    assert new['accepted_by'] == prep.ACCEPTED_OWNER_WORK


def test_a_bounded_rule_whose_end_cannot_be_found_keeps_no_standing(case):
    """A finite rule whose last slot lies past the scan bound is not read as having no end."""
    c = case
    old = entrusted(c, open_line(c), recurrence='RRULE:FREQ=DAILY;UNTIL=20300101T000000Z')
    assert prep.schedule_end(old) is None
    assert prep.replaced_standing_end(old) == (False, None)
    new = replace(c, review(c), old, recurrence='daily')
    assert (new['accepted_by'], new['standing_end']) == (prep.ACCEPTED_OWNER_WORK, None)
    assert prep.replaced_standing_end({**old, 'recurrence': 'RRULE:FREQ=DAILY'}) == (True, None)


def test_a_repeating_window_keeps_its_standing_past_todays_close(case):
    """A daily window continues after today's until; its standing has no end to outlive."""
    c = case
    old = c.preps.create(kind='prepare', goal='Trade within the limits', due_at=c.clock[0] + 60, timezone='UTC',
                         recurrence='daily', window=(300, c.clock[0] + 900, 3), channel='web', created_from=c.owner,
                         state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_BUTTON, line_id=open_line(c))
    assert prep.stored_window_terms(old)['recurrence'] == 'daily'
    assert prep.replaced_standing_end(old) == (True, None)
    new = replace(c, review(c), old, **WINDOW, until=at(c.clock[0] + 900), recurrence='daily')
    assert (new['accepted_by'], new['standing_end']) == (prep.ACCEPTED_OWNER_BUTTON, None)
    assert prep.stored_window_terms(new)['recurrence'] == 'daily'
