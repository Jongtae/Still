"""#1479: an owner's ask to keep an entrusted line running covers work that starts on the owner's next day.

An evening ask for work that runs the next morning gets the owner's standing for that one day, through
the same keep-running judgment; nothing further out does.  Real scheduler and standing rule, with a
fixture decision engine.
"""
import pytest

from personal_agent import preparations as prep
from personal_agent.decision import BinaryDecision, FixtureDecisionEngine, OUTCOME_DECIDED, fixture_confidence
from test_condition_checks_972 import case  # noqa: F401 - fixture
from test_continuous_line_1218 import at, open_line, owner, schedule


def keep_running(c):
    """A judgment that says yes only to the keep-running preview, and records what it was shown."""
    seen = []

    def judge(context, _proposition):
        if context.purpose != 'explicit-preparation-request':
            return None
        seen.append(context.facts['proposed_preparation'])
        return BinaryDecision(OUTCOME_DECIDED, 'Continue the line' in seen[-1], fixture_confidence())

    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge))
    return seen


def test_an_evening_ask_for_next_morning_work_gets_that_days_standing(case):  # noqa: F811
    c = case
    line_id = open_line(c)
    seen = keep_running(c)
    today_end = c.preps.owner_day_end(c.clock[0])
    next_end = c.preps.owner_day_end(today_end)
    job = owner(c, 'Turn Incoming reports back on', 'evening')
    row = schedule(c, job, line_id, due=at(today_end + 8 * 3600), every_minutes='30',
                   until=at(today_end + 15 * 3600))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert row['standing_end'] == row['until_at'] <= next_end
    assert "next day" in seen[-1]
    # #1617: the judged ask sets the day's bound; payment within it waits for the owner's act on the row.
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.changed'
    row, _ = c.preps.entrust_payment(row['id'], prep.ACCEPTED_OWNER_BUTTON)
    assert row['standing_end'] == row['until_at']
    assert c.service.row_standing_refusal(row) is None


def test_next_day_work_without_a_window_stands_until_that_day_ends(case):  # noqa: F811
    c = case
    line_id = open_line(c)
    keep_running(c)
    today_end = c.preps.owner_day_end(c.clock[0])
    row = schedule(c, owner(c, 'Turn Incoming reports back on', 'one-off'), line_id, due=at(today_end + 3600))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_REQUEST
    assert row['standing_end'] == c.preps.owner_day_end(today_end)


@pytest.mark.parametrize('shape', ['day-after', 'past-next-day'])
def test_work_beyond_the_next_day_stays_the_owner_ais_own(case, shape):  # noqa: F811
    c = case
    line_id = open_line(c)
    seen = keep_running(c)
    today_end = c.preps.owner_day_end(c.clock[0])
    next_end = c.preps.owner_day_end(today_end)
    job = owner(c, 'Turn Incoming reports back on', shape)
    if shape == 'day-after':
        row = schedule(c, job, line_id, due=at(next_end + 3600))
    else:
        row = schedule(c, job, line_id, due=at(today_end + 3600), every_minutes='30', until=at(next_end + 3600))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK
    assert not any('Continue the line' in text for text in seen)
    assert c.service.row_standing_refusal(row) == 'payment_autonomy.changed'


def test_the_judgments_no_leaves_next_day_work_the_owner_ais_own(case):  # noqa: F811
    c = case
    line_id = open_line(c)
    c.service.use_decision_engine(FixtureDecisionEngine(
        judge=lambda context, _p: (BinaryDecision(OUTCOME_DECIDED, False, fixture_confidence())
                                   if context.purpose == 'explicit-preparation-request' else None)))
    today_end = c.preps.owner_day_end(c.clock[0])
    row = schedule(c, owner(c, 'How is Incoming reports doing?', 'status'), line_id, due=at(today_end + 3600))
    assert row['accepted_by'] == prep.ACCEPTED_OWNER_WORK
