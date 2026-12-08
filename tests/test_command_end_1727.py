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
    assert root['ends_at'] == day_end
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


def test_a_later_row_of_the_same_work_narrows_but_never_widens(case):  # noqa: F811
    c = case
    judges(c, end='not_stated')
    day_end = c.preps.owner_day_end(c.clock[0])
    job = owner(c, ONE_TIME, 'two')
    first = trade(c, job, recurrence='daily')
    judges(c, end='until_stopped')
    second = trade(c, job, recurrence='daily', goal='Check the price and sell at the limit', offer='Sell at the limit')
    assert first['root_id'] == second['root_id']
    assert c.service.row_root(second)['ends_at'] == day_end
    earlier = c.clock[0] + 600
    judges(c, end='owner_end', until=local(earlier))
    third = trade(c, job, every_minutes='5', until=at(c.clock[0] + 3000), goal='Watch and sell at the limit',
                  offer='Watch the limit')
    assert c.service.row_root(third)['ends_at'] == earlier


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


def test_an_existing_root_without_an_end_keeps_it(case):  # noqa: F811
    c = case
    with c.store.db() as db:
        root_id = owner_roots.command_root(db, c.clock[0], work_id='w-old', ends_at=None)
        assert owner_roots.command_root(db, c.clock[0], work_id='w-old', ends_at=None) == root_id
        assert owner_roots.get(db, root_id)['ends_at'] is None
        assert owner_roots.command_root(db, c.clock[0], work_id='w-old', ends_at=c.clock[0] + 60) == root_id
        assert owner_roots.get(db, root_id)['ends_at'] == c.clock[0] + 60
        owner_roots.command_root(db, c.clock[0], work_id='w-old', ends_at=c.clock[0] + 9999)
        assert owner_roots.get(db, root_id)['ends_at'] == c.clock[0] + 60
