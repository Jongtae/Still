"""#1740: a replacement the owner's words ask for or command takes its authority from those words.

Live 2026-12-09: a one-off run (its standing ending with its one run) was replaced, at the owner's ask, by a
day-long window; the window kept the one-off's end, so from then on every replacement and piece had no
order authority, and two later grants in the owner's own words could not bring it back.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparations, owner roots
and standing rule, a FixtureDecisionEngine and a fake clock.
"""
from datetime import datetime

import pytest

from personal_agent import preparations as prep
from test_commanded_standing_1678 import judges, trade
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import at, owner


def local(timestamp):
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec='seconds')


def one_off_with_a_short_end(c):
    judges(c, request=True, commanded=False)
    row = trade(c, owner(c, 'Check the market once at the open and trade if the rules allow', 'once'))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    end = c.clock[0] + 1800
    with c.store.db() as db:
        db.execute('UPDATE preparations SET standing_end=? WHERE id=?', (end, row['id']))
    return c.preps.get(row['id']), end


def test_an_asked_replacement_the_owner_commands_until_a_time_stands_until_then(case):  # noqa: F811
    """The 17:57 case: asked for and commanded ("orders until 8 pm") - the old row's end is not kept."""
    c = case
    first, end = one_off_with_a_short_end(c)
    stated = c.clock[0] + 10 * 3600
    judges(c, request=True, commanded=True, end='owner_end', until=local(stated))
    row = trade(c, owner(c, 'Every 5 minutes until 8 pm, and I leave the buy and sell orders to you', 'all day'),
                replaces=first['id'], every_minutes='5', until=at(c.clock[0] + 10 * 3600))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert row['standing_end'] == stated
    c.clock[0] = end + 3600
    assert c.service.row_standing_refusal(c.preps.get(row['id'])) is None


def test_a_command_in_a_replacing_work_gives_the_replacement_the_commands_authority(case):  # noqa: F811
    c = case
    first, end = one_off_with_a_short_end(c)
    c.clock[0] = end + 60  # the first row's authority has ended, as at 09:55
    assert c.service.row_standing_refusal(first) == 'payment_autonomy.standing_required'
    stated = c.clock[0] + 8 * 3600
    asked = judges(c, request=False, commanded=True, end='owner_end', until=local(stated))
    job = owner(c, 'I give you the order authority again until 8 pm', 'regrant')
    row = trade(c, job, replaces=first['id'], every_minutes='5', until=at(c.clock[0] + 9 * 3600))
    assert 'commanded-action-run' in [purpose for purpose, _ in asked]
    root = c.service.row_root(row)
    assert root and root['kind'] == 'command' and root['source_work'] == job['id']
    assert row['standing_end'] == stated
    assert c.service.row_standing_refusal(row) is None
    c.clock[0] = stated
    assert c.service.row_standing_refusal(c.preps.get(row['id'])) == 'payment_autonomy.standing_required'


@pytest.mark.parametrize('owner_asked', [False, True])
def test_a_replacement_the_owner_does_not_command_keeps_the_old_end(case, owner_asked):  # noqa: F811
    """#1416 unchanged: without a command in the owner's words, no authority past the replaced row's end,
    even when the owner asked for the change (the AI's longer schedule never lengthens it, #1727)."""
    c = case
    first, end = one_off_with_a_short_end(c)
    judges(c, request=owner_asked, commanded=False)
    row = trade(c, owner(c, 'Use a tighter stop on it', 'tweak'), replaces=first['id'],
                every_minutes='5', until=at(c.clock[0] + 10 * 3600))
    assert row['standing_end'] == end
    c.clock[0] = end + 60
    assert c.service.row_standing_refusal(c.preps.get(row['id'])) is not None


def test_the_command_is_judged_over_the_whole_replacement(case):  # noqa: F811
    """Codex P1 on #1741: an action past the folded preview, and every changed place, reach the judgment."""
    c = case
    first, _end = one_off_with_a_short_end(c)
    asked = judges(c, request=False, commanded=True, end='until_stopped')
    tail = 'Also buy the second stock at market price.'
    goal = 'Check the price and place the limit order the rules allow. ' * 20 + tail
    assert len(goal) > prep.BRIEF_PREVIEW_CHARS
    trade(c, owner(c, 'I give you the order authority again', 'long'), replaces=first['id'], goal=goal,
          every_minutes='5', until=at(c.clock[0] + 3600))
    proposal = [facts for purpose, facts in asked if purpose == 'commanded-action-run'][-1]['proposed_preparation']
    assert proposal.endswith(tail) or tail in proposal
    assert 'changed at these places' in proposal and 'second stock' in proposal.split('changed at these places')[1]
