"""#2276: the first result of a repeating check reaches the owner once, though nothing needs them.

Evidence class: model-free; a FixtureDecisionEngine answers the two judgments, the real service asks them.
"""
from personal_agent.decision import OUTCOME_DECIDED, BinaryDecision, FixtureDecisionEngine, fixture_confidence
from test_condition_checks_972 import case  # noqa: F401 - fixture

ROW = {'goal_text': 'Read the notices every morning.', 'recurrence': 'daily', 'every_seconds': None,
       'last_notified_at': None, 'last_notified_text': None, 'line_id': None, 'last_run_job_id': None,
       'offer_text': 'I read the notices every morning.'}


def judged(c, row, *, needed=False, first=True):
    asked = []

    def judge(context, _proposition):
        asked.append(context.purpose)
        answer = {'watch-notification': needed, 'first-check-result': first}.get(context.purpose)
        return None if answer is None else BinaryDecision(OUTCOME_DECIDED, answer, fixture_confidence())
    c.service.use_decision_engine(FixtureDecisionEngine(judge=judge))
    return c.service.preparations_service.watch_judgment(row, 'All crossings run as planned.'), asked


def test_a_new_check_that_finds_nothing_is_told_once(case):
    assert judged(case, ROW) == ('yes', ['watch-notification', 'first-check-result'])
    # Something reached the owner: from then on only what matters does, and nothing more is asked.
    assert judged(case, {**ROW, 'last_notified_at': 1.0, 'last_notified_text': 'As planned.'}) == ('no', ['watch-notification'])


def test_the_owner_who_asked_for_silence_until_something_happens_gets_it(case):
    assert judged(case, ROW, first=False)[0] == 'no'


def test_a_frequent_watch_or_a_single_run_is_not_a_first_result(case):
    for row in ({**ROW, 'every_seconds': 600, 'recurrence': 'window'}, {**ROW, 'recurrence': None}):
        assert judged(case, row) == ('no', ['watch-notification'])


def test_what_matters_is_told_without_the_second_question(case):
    assert judged(case, ROW, needed=True) == ('yes', ['watch-notification'])
