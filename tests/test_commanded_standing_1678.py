"""#1678: a schedule that carries out the owner's commanded action stands for the owner until today ends.

Owner decision 2026-12-08: a schedule the owner's AI sets up to carry out an action the owner commanded
inherits the command's standing within that action and period; payment still follows the owner's payment
autonomy setting.  The judgment answers only the action (``commanded-action-run``); code ends the standing
at the earlier of the schedule's end and the owner's day end, and a schedule that outlives today gets none.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparations and standing
rule, a FixtureDecisionEngine and a fake clock.
"""
import pytest

from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.decision import BinaryDecision, FixtureDecisionEngine, OUTCOME_DECIDED, fixture_confidence
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner, schedule
from test_run_revises_own_plan_968 import NEW_GOAL, _RunCase

COMMAND = 'Trade the held stock in the after-hours session until 8 pm'


def judges(c, *, request=False, commanded=True):
    """The #1259 request judgment and the #1678 action judgment, each a fixed answer; records what was asked."""
    asked = []

    def judge(context, _proposition):
        if context.purpose not in ('explicit-preparation-request', 'commanded-action-run'):
            return None
        asked.append((context.purpose, dict(context.facts)))
        answer = request if context.purpose == 'explicit-preparation-request' else commanded
        return BinaryDecision(OUTCOME_DECIDED, answer, fixture_confidence())

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge))
    return asked


def trade(c, job, **overrides):
    return schedule(c, job, None, **{'line': 'none', 'offer': 'Trade every 5 minutes',
                                     'goal': 'Check the price and place the limit order the rules allow', **overrides})


def test_a_commanded_window_stands_until_its_own_end(case):  # noqa: F811
    c = case
    asked = judges(c)
    day_end = c.preps.owner_day_end(c.clock[0])
    until = min(c.clock[0] + 2 * 3600, day_end - prep.run_seconds() - 600)
    row = trade(c, owner(c, COMMAND, 'cmd'), every_minutes='5', until=at(until))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert row['standing_end'] == row['until_at'] + prep.run_seconds() <= day_end
    assert c.service.row_standing_refusal(row) is None
    assert [purpose for purpose, _ in asked] == ['explicit-preparation-request', 'commanded-action-run']
    assert asked[-1][1]['owner_message'] == COMMAND


def test_a_commanded_window_near_the_day_end_stands_until_the_day_end(case):  # noqa: F811
    c = case
    judges(c)
    day_end = c.preps.owner_day_end(c.clock[0])
    c.clock[0] = day_end - 1800
    row = trade(c, owner(c, COMMAND, 'late'), due=at(c.clock[0] + 120), every_minutes='5', until=at(day_end))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert row['standing_end'] == day_end


def test_a_run_after_the_cap_has_no_standing(case):  # noqa: F811
    c = case
    judges(c)
    row = trade(c, owner(c, COMMAND, 'cap'), every_minutes='5', until=at(c.clock[0] + 1800))
    assert c.service.row_standing_refusal(row) is None
    c.clock[0] = row['standing_end']
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.standing_required'
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_standing_ended'


@pytest.mark.parametrize('shape', ['past-today', 'daily'])
def test_a_schedule_that_outlives_today_stands_until_the_day_end(case, shape):  # noqa: F811
    """#1704 (intentional change): the schedule keeps running; its authority ends with the command root.

    Before #1704 a commanded schedule that outlived today got no standing at all, which left the
    2026-12-08 stop-loss follow-up unable to sell (``test_owner_root_delegation_1704``).
    """
    c = case
    asked = judges(c)
    day_end = c.preps.owner_day_end(c.clock[0])
    job = owner(c, COMMAND, shape)
    if shape == 'past-today':
        row = trade(c, job, every_minutes='30', until=at(day_end + 3600))
    else:
        row = trade(c, job, recurrence='daily')
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert row['standing_end'] == day_end and row['root_id']
    assert c.service.row_standing_refusal(row) is None
    assert 'commanded-action-run' in [purpose for purpose, _ in asked]
    c.clock[0] = day_end
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.standing_required'


def test_a_schedule_that_starts_on_a_later_day_gets_no_standing_and_no_judgment(case):  # noqa: F811
    c = case
    asked = judges(c)
    day_end = c.preps.owner_day_end(c.clock[0])
    row = trade(c, owner(c, COMMAND, 'tomorrow'), due=at(day_end + 3600))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert row['standing_end'] is None and row['root_id'] is None
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.changed'
    assert 'commanded-action-run' not in [purpose for purpose, _ in asked]


def test_the_judgments_no_leaves_it_the_owner_ais_own(case):  # noqa: F811
    c = case
    judges(c, commanded=False)
    row = trade(c, owner(c, 'How is the after-hours price?', 'question'), every_minutes='5',
                until=at(c.clock[0] + 1800))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert row['standing_end'] is None
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.changed'


def test_an_asked_reminder_keeps_the_request_judgment_alone(case):  # noqa: F811
    c = case
    asked = judges(c, request=True)
    row = trade(c, owner(c, 'Remind me at 7', 'remind'), kind='reminder', goal='Call the broker', offer=None)
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert row['standing_end'] is None
    assert [purpose for purpose, _ in asked] == ['explicit-preparation-request']


def test_payment_autonomy_off_still_asks_per_action(case):  # noqa: F811
    c = case
    judges(c)
    assert not c.service.payment_autonomy_settings()['enabled']
    row = trade(c, owner(c, COMMAND, 'off'), every_minutes='5', until=at(c.clock[0] + 1800))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert c.service.row_payment_standing(row) == 'payment_autonomy.run_approval'


def test_a_work_not_in_the_owners_words_is_not_judged(case):  # noqa: F811
    c = case
    asked = judges(c)
    work_id = c.store.enqueue(COMMAND, 'relayed', owner_typed=True, owner_words=False)
    with c.store.db() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (work_id,))
    row = trade(c, c.store.job(work_id), every_minutes='5', until=at(c.clock[0] + 1800))
    assert row['accepted_by'] != prep.ACCEPTED_OWNER_REQUEST
    assert 'commanded-action-run' not in [purpose for purpose, _ in asked]


END = 100000


@pytest.mark.parametrize('now,due,recurrence,window,expect', [
    (0, 10, None, None, 10 + prep.run_seconds()),
    (0, 10, None, (300, 600, 2), 600 + prep.run_seconds()),
    (0, 10, None, (300, END, 4), END),
    (0, END - 5, None, None, END),
    (0, 10, None, (300, END + 1, 4), END),  # #1704: runs on past the day end; its authority does not
    (0, END, None, None, None),
    (20, 10, None, None, None),
    (0, 10, 'daily', None, END),  # #1704: as above
])
def test_the_cap_is_code(now, due, recurrence, window, expect):
    assert prep.commanded_standing_end(now, due, recurrence, window, END) == expect


class OutsideContentSteerTest(_RunCase):
    """#968, C17 case 3: a steered scheduled run after outside content is unchanged: never judged as a command."""

    def test_a_marked_steered_run_is_not_judged_as_a_command(self):
        def judge(context, proposition):
            self.asked.append((context.purpose, dict(context.facts)))
            if context.purpose == 'explicit-preparation-request':
                return BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence())
            if context.purpose == 'commanded-action-run':
                return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence())
            return None
        self.service.use_decision_engine(FixtureDecisionEngine(judge=judge))
        row, run = self.running()
        self.steer(run)
        self.mark(run)
        schedule = self.service.preparation_scheduler(run, '')
        with self.assertRaises(ToolError) as refused:
            schedule({'offer': 'Trade every 5 minutes', 'kind': 'prepare', 'goal': NEW_GOAL,
                      'due': prep.iso(self.clock[0] + 600, 'UTC')})
        self.assertEqual(refused.exception.code, 'unattended_run')
        self.assertNotIn('commanded-action-run', [purpose for purpose, _ in self.asked])
        self.assertEqual(len([r for r in self.preps.rows() if r['state'] in prep.ACTIVE_STATES]), 1)
