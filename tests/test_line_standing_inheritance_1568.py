"""#1568 (owner decision 2026-12-07, C17 amendment): work the owner's AI sets up in the owner's own conversation
for an entrusted line inherits the standing of a current row of that line the owner accepted, only while it stands.

Real SQLite, scheduler and payment gate (as ``test_correction_keeps_standing_1234``); only the judgment is a fixture.
"""
from personal_agent import preparations as prep
from test_condition_check_orders_1194 import switch
from test_condition_checks_972 import case, current  # noqa: F401
from test_continuous_line_1218 import open_line, owner
from test_correction_keeps_standing_1234 import accepted_row, judged, run_of, schedule

WATCH = 'Watch the line every minute and report when the plan conditions are met.'


def watch(c, line, goal=WATCH, key='faster'):
    # The owner's words do not ask for this schedule (the fixture judges no), so it would be owner-work.
    return schedule(c, owner(c, 'Make the trading work react faster between checks', key), goal, line=line)


def test_a_line_addition_inherits_the_owner_accepted_rows_standing(case):
    c = case
    judged(c)
    line = open_line(c)
    parent = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON, line=line)
    child = watch(c, line)
    assert (child['accepted_by'], child['accepted_from']) == (prep.ACCEPTED_LINE_INHERIT, parent['id'])
    switch(c, True)
    assert c.service.row_standing_refusal(child) is None
    run = run_of(c, child)
    assert c.service._authorize_payment_autonomy(run, None, 'sell') is not None
    switch(c, False)  # autonomy off: per-action approval as before, which an unattended run cannot give
    assert c.service._authorize_payment_autonomy(run, None, 'sell') is None


def test_the_inherited_standing_ends_with_its_parent(case):
    c = case
    judged(c)
    line = open_line(c)
    parent = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON, line=line)
    child = watch(c, line)
    c.service.cancel_preparation(parent['id'])
    assert c.service.row_standing_refusal(c.preps.get(child['id'])) == 'payment_autonomy.standing_required'
    switch(c, True)
    run = run_of(c, child)
    assert c.service._authorize_payment_autonomy(run, None, 'sell') is None


def test_no_inheritance_without_an_owner_accepted_row_or_outside_a_line(case):
    c = case
    judged(c)
    line = open_line(c)
    accepted_row(c, prep.ACCEPTED_OWNER_WORK, line=line)  # only the AI's own row on the line
    assert watch(c, line)['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert watch(c, 'none', goal='Report prices every ten minutes.', key='outside')['accepted_by'] == prep.ACCEPTED_OWNER_WORK


def test_an_inherited_row_does_not_pass_its_standing_on(case):
    c = case
    judged(c)
    line = open_line(c)
    parent = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON, line=line)
    child = watch(c, line)
    c.service.cancel_preparation(parent['id'])  # only the inherited row is left on the line
    grandchild = watch(c, line, goal='Report the line every ten minutes.', key='another')
    assert grandchild['id'] != child['id']
    assert grandchild['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert child['accepted_by'] == prep.ACCEPTED_LINE_INHERIT


def test_a_piece_of_an_inherited_row_ends_with_the_owner_accepted_row(case):
    """#1568 review P1: a piece keeps the inherited dependency, so cancelling the root revokes it too."""
    from test_condition_check_orders_1194 import start_piece
    c = case
    judged(c)
    line = open_line(c)
    parent = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON, line=line)
    child = watch(c, line)
    c.clock[0] = child['due_at']
    assert c.preps.start(child, channel='web', chat_id=None, now=c.clock[0])
    piece = start_piece(c, c.preps.get(child['id']))
    assert (piece['accepted_by'], piece['accepted_from']) == (prep.ACCEPTED_LINE_INHERIT, parent['id'])
    assert c.service.row_standing_refusal(c.preps.get(piece['id'])) is None
    c.service.cancel_preparation(parent['id'])
    assert c.service.row_standing_refusal(c.preps.get(piece['id'])) == 'payment_autonomy.standing_required'


def test_a_parent_that_cannot_cover_the_schedule_leaves_an_older_one_to_try(case):
    """#1568 review P2: the search continues past a row whose standing ends too early."""
    c = case
    judged(c)
    line = open_line(c)
    wide = accepted_row(c, prep.ACCEPTED_OWNER_BUTTON, line=line)
    narrow = schedule(c, owner(c, 'Trade today, sell before 15:20 only on a stop loss', 'second'),
                      'Also check the position at noon and sell before 15:20 only on a stop loss.', line=line)
    assert narrow['id'] != wide['id'] and narrow['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    c.preps.entrust_payment(narrow['id'], prep.ACCEPTED_OWNER_BUTTON)
    with c.store.db() as db:  # the newer row's standing ends before the new work would run
        db.execute('UPDATE preparations SET standing_end=?, updated_at=updated_at+10 WHERE id=?', (c.clock[0] + 30, narrow['id']))
        db.execute('UPDATE preparations SET standing_end=NULL WHERE id=?', (wide['id'],))
    child = watch(c, line)
    assert (child['accepted_by'], child['accepted_from']) == (prep.ACCEPTED_LINE_INHERIT, wide['id'])


def test_a_row_the_owner_only_asked_for_passes_no_standing_on(case):
    """#1617: a typed request's row has no payment standing of its own until the owner entrusts it, so line work
    the owner's AI adds beside it inherits none either; once the owner's button entrusts it, it does."""
    c = case
    judged(c)
    line = open_line(c)
    parent = accepted_row(c, prep.ACCEPTED_OWNER_REQUEST, line=line)
    child = watch(c, line)
    assert (child['accepted_by'], child['accepted_from']) == (prep.ACCEPTED_OWNER_WORK, None)
    switch(c, True)
    assert c.service.row_standing_refusal(child) == 'payment_autonomy.changed'
    c.preps.entrust_payment(parent['id'], prep.ACCEPTED_OWNER_BUTTON)
    later = watch(c, line, goal=WATCH + ' Also at noon.', key='later')
    assert (later['accepted_by'], later['accepted_from']) == (prep.ACCEPTED_LINE_INHERIT, parent['id'])
