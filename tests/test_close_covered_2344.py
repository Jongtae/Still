"""#2344: a day's last quiet check is not sent when a report of the same line follows at once.

Evidence class: local deterministic, on the real store and the claim and settle boundary of ``test_rest_for_today_2204``;
the notify and early-close judgments are scripted.
"""
import json

import pytest

from personal_agent import preparations as prep
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line
from test_rest_for_today_2204 import Day

CLOSED = (prep.DECISION_NOTIFY, prep.REASON_WINDOW_CLOSED)
HELD = (prep.DECISION_QUIET, prep.REASON_JUDGED_NOT_NEEDED)


def last_check(case, *, answer='no', recurrence='weekdays', after=5, same_line=True, terms=None, recurrence_of_report=False, **report):
    """The day's last check, with another row due ``after`` minutes after it; how it was decided."""
    day = Day(case)
    last = day.start + 12 * 3600
    with case.store.db() as db:
        stored = {'end_time': '20:00:00', **({'recurrence': recurrence} if recurrence else {}), **(terms or {})}
        db.execute('UPDATE preparations SET due_at=?,window_terms=? WHERE id=?', (last, json.dumps(stored), day.row['id']))
    if after is not None:
        case.preps.create(**{**dict(
            kind='prepare', goal='The closing report', due_at=last + after * 60, timezone='Asia/Seoul', recurrence='daily', channel='telegram',
            created_from=None, state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK,
            line_id=day.line if same_line else open_line(case, 'Other')),
            **(dict(recurrence=None, window=(600, last + 7200, 12)) if recurrence_of_report else {}), **report})
        if recurrence_of_report:
            # The row of an owner's own request: ``frequent_send_row`` asks for its root.
            with case.store.db() as db:
                db.execute("UPDATE preparations SET root_id='owner-root' WHERE goal_text='The closing report'")
                found = dict(db.execute("SELECT * FROM preparations WHERE goal_text='The closing report'").fetchone())
            assert prep.frequent_send_row(found)
    case.clock[0] = last
    work = day.preps.start(day.get(), channel='web', chat_id=None, now=last)
    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded',response='nothing changed',delivery='none',created=? WHERE id=?", (last, work))
    case.clock[0] += 60
    # The early-close judgment would say yes: at the last check it must not bring the forced notice back.
    day.preps.settle(next(r for r in day.preps.due(case.clock[0], limit=200) if r['id'] == day.row['id']), case.clock[0],
                     decide=lambda *_: answer, close=lambda *_: True)
    row = day.get()
    return row['last_decision'], row['last_decision_reason']


def test_a_quiet_close_is_left_to_the_report_that_follows(case):
    assert last_check(case) == HELD


def test_news_in_the_last_check_is_still_told_at_once(case):
    assert last_check(case, answer='yes') == (prep.DECISION_NOTIFY, prep.REASON_JUDGED_NEEDED)


@pytest.mark.parametrize('scene', [
    dict(recurrence=None),                                   # a window that does not repeat tells its end
    dict(after=None),                                        # no report follows
    dict(after=90),                                          # it follows too late
    dict(same_line=False),                                   # it is about other work
    dict(delivery_mode=prep.DELIVERY_WHEN_NEEDED),           # it may itself stay quiet
    dict(recurrence_of_report=True),                         # #2346: a frequent one may be judged, and held
    dict(channel='web'),                                     # it is kept, not sent
    dict(state=prep.STATE_PROPOSED, accepted_by=None),       # it is only proposed
    dict(terms={'report_times': ['20:00']})])                # the row's own stated report
def test_every_other_close_is_told(case, scene):
    assert last_check(case, **scene) == CLOSED
