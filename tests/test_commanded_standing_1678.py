"""#1678: a schedule that carries out the owner's commanded action is the owner's command's work.

Owner decision 2026-12-08: a schedule the owner's AI sets up to carry out an action the owner commanded
inherits the command's authority; payment still follows the owner's payment autonomy setting.  The judgment
answers only the action (``commanded-action-run``), over the owner's own words.

#1704 (C17 as amended by #1703, intentional change): the schedule points at the Work's command root, which
stands as long as the commanded work stands.  It is no longer capped at the owner's day end, and a schedule
that outlives today or starts on a later day is no longer left without authority.

Evidence class: model-free unit tests with the real QuickStore, ``AgentService``, preparations and standing
rule, a FixtureDecisionEngine and a fake clock.
"""
import pytest

from personal_agent import preparations as prep
from personal_agent.agent_runtime import ToolError
from personal_agent.decision import (BinaryDecision, DecisionConfidence, FixtureDecisionEngine, OUTCOME_DECIDED,
                                     OUTCOME_UNAVAILABLE, STRUCTURED_UNSUPPORTED, StructuredDecision, fixture_confidence)
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner, schedule
from test_run_revises_own_plan_968 import NEW_GOAL, _RunCase

COMMAND = 'Trade the held stock in the after-hours session until 8 pm'


def judges(c, *, request=False, commanded=True, end='until_stopped', until=''):
    """The #1259 request judgment and the #1678 action judgment, each a fixed answer; records what was asked.

    #1727: the action judgment is one structured answer that also gives the end the owner's words asked for
    (``end``/``until``); the default is a command for work that stands until the owner stops it.
    """
    asked = []

    def judge(context, _proposition):
        if context.purpose not in ('explicit-preparation-request', 'commanded-action-run'):
            return None
        asked.append((context.purpose, dict(context.facts)))
        answer = request if context.purpose == 'explicit-preparation-request' else commanded
        return BinaryDecision(OUTCOME_DECIDED, answer, fixture_confidence())

    def structured(context, _question, _schema):
        if context.purpose != 'commanded-action-run':
            return StructuredDecision(OUTCOME_UNAVAILABLE, confidence=DecisionConfidence(engine=STRUCTURED_UNSUPPORTED,
                                                                                         sent=False))
        asked.append((context.purpose, dict(context.facts)))
        return StructuredDecision(OUTCOME_DECIDED, {'commanded': commanded, 'end': end if commanded else 'not_stated',
                                                    'until': until if commanded else ''}, fixture_confidence())

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge, structured=structured))
    return asked


def trade(c, job, **overrides):
    return schedule(c, job, None, **{'line': 'none', 'offer': 'Trade every 5 minutes',
                                     'goal': 'Check the price and place the limit order the rules allow', **overrides})


def test_a_commanded_window_stands_under_the_command_root(case):  # noqa: F811
    c = case
    asked = judges(c)
    job = owner(c, COMMAND, 'cmd')
    row = trade(c, job, every_minutes='5', until=at(c.clock[0] + 2 * 3600))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    root = c.service.row_root(row)
    assert root['kind'] == 'command' and root['source_work'] == job['id'] and root['ends_at'] is None
    assert row['standing_end'] is None
    assert c.service.row_standing_refusal(row) is None
    assert [purpose for purpose, _ in asked] == ['explicit-preparation-request', 'commanded-action-run']
    assert asked[-1][1]['owner_message'] == COMMAND


@pytest.mark.parametrize('shape', ['past-today', 'tomorrow', 'daily'])
def test_a_commanded_schedule_that_outlives_today_keeps_the_commands_authority(case, shape):  # noqa: F811
    """#1704: before, such a schedule got no standing at all (the 2026-12-08 stop-loss failure)."""
    c = case
    asked = judges(c)
    day_end = c.preps.owner_day_end(c.clock[0])
    job = owner(c, COMMAND, shape)
    if shape == 'past-today':
        row = trade(c, job, every_minutes='30', until=at(day_end + 3600))
    elif shape == 'tomorrow':
        row = trade(c, job, due=at(day_end + 3600))
    else:
        row = trade(c, job, recurrence='daily')
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST and row['root_id']
    assert 'commanded-action-run' in [purpose for purpose, _ in asked]
    c.clock[0] = day_end + 1800
    assert c.service.row_standing_refusal(row) is None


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
