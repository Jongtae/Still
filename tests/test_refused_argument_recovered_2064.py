"""#2064: an attempt refused for its arguments ran nothing; a later success of the same action recovers it."""
import json

from personal_agent.agent_runtime import outcome_from_events


def event(tool, status, **detail):
    return (tool, status, json.dumps({'host_action': tool, **detail}))


REFUSED = dict(ran=False, effect='none', code='invalid_rrule', retry='permanent', error='rrule must be DAILY')


def test_a_refused_argument_corrected_on_the_next_call_leaves_the_work_succeeded():
    rows = [event('schedule_preparation', 'failed', **REFUSED), event('schedule_preparation', 'succeeded'),
            event('entrusted_line', 'succeeded')]
    outcome, refusals = outcome_from_events(rows)
    assert outcome == 'succeeded'
    # The refusal stays visible.
    assert [tool for tool, _reason in refusals] == ['schedule_preparation']


def test_a_refusal_never_followed_by_a_success_of_the_same_action_keeps_the_work_partial():
    rows = [event('entrusted_line', 'succeeded'), event('schedule_preparation', 'failed', **REFUSED)]
    assert outcome_from_events(rows)[0] == 'partial'
    # A success before the refusal does not recover it either.
    rows = [event('schedule_preparation', 'succeeded'), event('schedule_preparation', 'failed', **REFUSED)]
    assert outcome_from_events(rows)[0] == 'partial'


def test_a_failure_that_ran_something_or_had_an_effect_is_not_forgiven():
    for detail in (dict(REFUSED, ran=True), dict(REFUSED, effect='unknown'), {'code': 'tool_failed'}):
        rows = [event('schedule_preparation', 'failed', **detail), event('schedule_preparation', 'succeeded')]
        assert outcome_from_events(rows)[0] == 'partial', detail
