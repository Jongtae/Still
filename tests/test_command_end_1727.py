"""#1727: a command root ends where the owner's own words asked, not where the AI's schedule does.

C17 (as amended by #1703): a command stands for the work it asked for, until an end the owner gave; what it
covers is judged over the owner's own words.  Before #1727 every command root had no end, so a one-time
command carried by a recurring row the owner's AI set up kept order and payment authority until the owner
stopped it (independent review of #1717, P1).  The ``commanded-action-run`` judgment now also answers the end
the owner's words asked for, and ``Preparations.commanded_end`` reads it deterministically:

* ``until_stopped`` (recurring, ongoing or conditional work): no end, as before;
* ``owner_end``: the stated time;
* ``not_stated``, an unreadable or missing end, or an engine that answers only the bare action: the end of the
  owner's day the work starts in (the conservative reading; documented on ``commanded_end``).

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparations, owner roots and
standing rule, a FixtureDecisionEngine and a fake clock.  No model was called.
"""
from datetime import datetime

import pytest

from personal_agent import owner_roots
from personal_agent import preparations as prep
from personal_agent.decision import BinaryDecision, FixtureDecisionEngine, OUTCOME_DECIDED, fixture_confidence
from test_commanded_standing_1678 import judges, trade
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import at, owner

ONE_TIME = 'Sell the held stock if it drops below the limit'
EVERY_DAY = 'Every day, sell the held stock if it drops below the limit, until I say stop'


def local(timestamp):
    return datetime.fromtimestamp(timestamp).astimezone().isoformat(timespec='seconds')


def standing(c, row):
    return c.service.row_standing_refusal(row)


def test_a_one_time_command_on_a_recurring_row_loses_authority_after_the_owners_day(case):  # noqa: F811
    c = case
    judges(c, end='not_stated')
    day_end = c.preps.owner_day_end(c.clock[0])
    row = trade(c, owner(c, ONE_TIME, 'once'), recurrence='daily')
    root = c.service.row_root(row)
    assert root['ends_at'] == day_end and row['standing_end'] == day_end
    assert standing(c, row) is None
    c.clock[0] = day_end + 60
    assert standing(c, row) == 'payment_autonomy.standing_required'
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_standing_ended'
    # The row itself still runs; it is the AI's schedule, without the command's authority.
    assert c.preps.get(row['id'])['state'] in prep.ACTIVE_STATES


def test_an_explicitly_recurring_command_keeps_its_authority(case):  # noqa: F811
    c = case
    judges(c, end='until_stopped')
    row = trade(c, owner(c, EVERY_DAY, 'daily'), recurrence='daily')
    assert c.service.row_root(row)['ends_at'] is None
    c.clock[0] += 5 * 86400
    assert standing(c, row) is None


def test_an_end_the_owner_stated_wins_over_a_longer_schedule(case):  # noqa: F811
    c = case
    stated = c.clock[0] + 2 * 3600
    judges(c, end='owner_end', until=local(stated))
    row = trade(c, owner(c, 'Sell it if it drops below the limit before 8 pm', 'until'),
                every_minutes='5', until=at(c.clock[0] + 20 * 3600))
    assert c.service.row_root(row)['ends_at'] == stated
    c.clock[0] = stated - 60
    assert standing(c, row) is None
    c.clock[0] = stated
    assert standing(c, row) == 'payment_autonomy.standing_required'


def test_the_ais_schedule_and_brief_never_lengthen_the_end(case):  # noqa: F811
    """C17 case 3: only the judged end counts; the AI's until, recurrence and goal text are not read."""
    c = case
    asked = judges(c, end='not_stated')
    day_end = c.preps.owner_day_end(c.clock[0])
    row = trade(c, owner(c, ONE_TIME, 'brief'), recurrence='daily',
                goal='Keep selling every day until the owner says stop', offer='Sell daily, indefinitely')
    assert c.service.row_root(row)['ends_at'] == day_end
    facts = [facts for purpose, facts in asked if purpose == 'commanded-action-run'][-1]
    assert facts['owner_message'] == ONE_TIME
    assert facts['owner_clock'] != 'unknown'


@pytest.mark.parametrize('longer_first', [False, True])
def test_two_actions_of_one_message_keep_their_own_ends(case, longer_first):  # noqa: F811
    """Codex P2 on #1734: a shorter action of the same message never cuts a longer one's authority."""
    c = case
    tonight, friday = c.clock[0] + 3 * 3600, c.clock[0] + 3 * 86400
    job = owner(c, 'Sell A if it drops below its limit tonight, and sell B if it drops below its limit by Friday', 'two')
    rows = {}
    for name, end in ((('B', friday), ('A', tonight)) if longer_first else (('A', tonight), ('B', friday))):
        judges(c, end='owner_end', until=local(end))
        rows[name] = trade(c, job, recurrence='daily', goal=f'Check {name} and sell it at its limit',
                           offer=f'Sell {name} at its limit')
    assert rows['A']['root_id'] == rows['B']['root_id']
    assert c.preps.get(rows['A']['id'])['standing_end'] == tonight
    assert c.preps.get(rows['B']['id'])['standing_end'] == friday
    assert c.service.row_root(c.preps.get(rows['B']['id']))['ends_at'] == friday
    c.clock[0] = tonight + 60
    assert standing(c, c.preps.get(rows['A']['id'])) == 'payment_autonomy.standing_required'
    assert standing(c, c.preps.get(rows['B']['id'])) is None
    c.clock[0] = friday
    assert standing(c, c.preps.get(rows['B']['id'])) == 'payment_autonomy.standing_required'


def test_an_until_stopped_action_beside_a_one_time_one(case):  # noqa: F811
    c = case
    day_end = c.preps.owner_day_end(c.clock[0])
    job = owner(c, 'Sell A once today; every day until I stop, sell B at its limit', 'mixed')
    judges(c, end='not_stated')
    once = trade(c, job, recurrence='daily', goal='Sell A at its limit', offer='Sell A')
    judges(c, end='until_stopped')
    daily = trade(c, job, recurrence='daily', goal='Sell B at its limit', offer='Sell B')
    c.clock[0] = day_end + 5 * 86400
    assert standing(c, c.preps.get(once['id'])) == 'payment_autonomy.standing_required'
    assert standing(c, c.preps.get(daily['id'])) is None


def test_an_unreadable_end_is_the_owners_day(case):  # noqa: F811
    c = case
    judges(c, end='owner_end', until='after the market closes')
    row = trade(c, owner(c, ONE_TIME, 'garbled'), recurrence='daily')
    assert c.service.row_root(row)['ends_at'] == c.preps.owner_day_end(c.clock[0])


def test_an_end_already_past_gives_no_authority(case):  # noqa: F811
    c = case
    judges(c, end='owner_end', until=local(c.clock[0] - 3600))
    row = trade(c, owner(c, ONE_TIME, 'past'), every_minutes='5', until=at(c.clock[0] + 1800))
    assert row['root_id']
    assert standing(c, row) == 'payment_autonomy.standing_required'


def test_an_engine_without_structured_answers_falls_back_to_the_owners_day(case):  # noqa: F811
    c = case

    def judge(context, _proposition):
        if context.purpose in ('explicit-preparation-request', 'commanded-action-run'):
            return BinaryDecision(OUTCOME_DECIDED, context.purpose == 'commanded-action-run', fixture_confidence())
        return None
    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge))
    row = trade(c, owner(c, EVERY_DAY, 'bare'), recurrence='daily')
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert c.service.row_root(row)['ends_at'] == c.preps.owner_day_end(c.clock[0])


def test_an_unanswered_judgment_gives_no_command(case):  # noqa: F811
    c = case
    judges(c, commanded=False)
    row = trade(c, owner(c, ONE_TIME, 'no'), recurrence='daily')
    assert not prep.has_owner_root(row)
    assert standing(c, row) == 'payment_autonomy.changed'


def test_a_root_without_an_end_keeps_it_and_one_with_an_end_takes_the_latest(case):  # noqa: F811
    c = case
    with c.store.db() as db:
        old = owner_roots.command_root(db, c.clock[0], work_id='w-old', ends_at=None)
        assert owner_roots.command_root(db, c.clock[0], work_id='w-old', ends_at=c.clock[0] + 60) == old
        assert owner_roots.get(db, old)['ends_at'] is None
        new = owner_roots.command_root(db, c.clock[0], work_id='w-new', ends_at=c.clock[0] + 60)
        owner_roots.command_root(db, c.clock[0], work_id='w-new', ends_at=c.clock[0] + 30)
        assert owner_roots.get(db, new)['ends_at'] == c.clock[0] + 60
        owner_roots.command_root(db, c.clock[0], work_id='w-new', ends_at=c.clock[0] + 600)
        assert owner_roots.get(db, new)['ends_at'] == c.clock[0] + 600
