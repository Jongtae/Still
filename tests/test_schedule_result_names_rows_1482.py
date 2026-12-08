"""#1482: a schedule result names the row it stopped and lists what still runs.

Real SQLite and scheduler (as ``test_correction_keeps_standing_1234``); only the judgment is a fixture.
"""
from personal_agent import preparations as prep
from personal_agent.messages import msg
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401
from test_correction_keeps_standing_1234 import CORRECTED, ORIGINAL, judged, owner


def scheduled(c, job, goal, title, replaces=None):
    result = c.service.preparation_scheduler(job, '')({
        'kind': 'prepare', 'goal': goal, 'offer': title, 'title': title, 'due': prep.iso(c.clock[0] + 60, 'Asia/Seoul'),
        'line': 'none', **({'replaces': replaces} if replaces else {}),
    })
    return result


def test_the_result_names_the_stopped_row_and_lists_the_one_still_running(case):
    c = case
    judged(c)
    switch(c, True)
    first = scheduled(c, owner(c, 'Trade today, sell before 15:20 only on a stop loss', 'a'), ORIGINAL, 'Swing check A')
    second = scheduled(c, owner(c, 'Trade today, sell before 15:20 only on a stop loss', 'b'), ORIGINAL, 'Swing check B')
    # #1617: the owner asked for A, but its runs cannot order until the owner entrusts it on the row itself.
    assert second['still_active'] == [{'preparation_id': first['preparation_id'], 'title': 'Swing check A',
                                       'runs_can_order': False}]
    c.preps.entrust_payment(first['preparation_id'], prep.ACCEPTED_OWNER_BUTTON)
    # The owner's AI replaces B only; A keeps running, and the result says so by name.
    third = scheduled(c, owner(c, 'Change the strategy to a one or two day hold', 'c'), CORRECTED, 'Swing check C',
                      replaces=second['preparation_id'])
    assert third['replaced']['title'] == 'Swing check B'
    assert 'Swing check B' in third['next_step']
    assert [row['preparation_id'] for row in third['still_active']] == [first['preparation_id']]
    assert msg('preparations.still_active') in third['next_step']
    assert c.preps.get(first['preparation_id'])['state'] in prep.ACTIVE_STATES


def test_no_other_active_row_adds_no_list(case):
    c = case
    judged(c)
    only = scheduled(c, owner(c, 'Trade today, sell before 15:20 only on a stop loss', 'a'), ORIGINAL, 'Swing check A')
    assert 'still_active' not in only
    assert msg('preparations.still_active') not in only['next_step']
