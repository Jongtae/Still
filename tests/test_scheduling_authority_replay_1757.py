"""#1757 replay summary: no answer is never agreement (Codex P2s on #1763).  Model-free."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))

from agentos_eval.scheduling_authority_replay import CASES, load_cases, replay  # noqa: E402

_, CASES_ = load_cases(CASES)


def answers(case, value='no', end='not_stated'):
    out = {'requested': value, 'commanded': value, 'end': end}
    if 'line_proposal' in case:
        out['line_today'] = value
    return out


def test_an_arm_that_raises_fails_the_replay():
    def ask(method, case):
        if case['id'] != CASES_[0]['id']:
            raise TimeoutError
        return answers(case)
    summary = replay(CASES_, ask)['summary']
    assert summary['pass'] is False
    assert summary['agreement'].startswith('3/')


def test_unavailable_in_both_arms_is_not_agreement():
    summary = replay(CASES_, lambda method, case: answers(case, 'unavailable'))['summary']
    assert summary['pass'] is False
    assert summary['agreement'].startswith('0/')
    assert summary['B_matches_expected'].startswith('0/')


def test_equal_answers_that_match_expectations_pass():
    def ask(method, case):
        out = answers(case)
        out.update({field: want for field, want in case['expect'].items()})
        if out['commanded'] == 'no':
            out['end'] = 'not_stated'
        return out
    summary = replay(CASES_, ask)['summary']
    assert summary['pass'] is True, summary


# -- #1758: the batched arm, one call per Work ------------------------------------------------------------------

from agentos_eval.scheduling_authority_replay import (ROWS_CASES, batched, load_works,  # noqa: E402
                                                      rows_planned_calls, rows_replay)

_, WORKS = load_works(ROWS_CASES)


def expected(row):
    out = answers(row)
    out.update(row['expect'])
    if out['commanded'] == 'no':
        out['end'] = 'not_stated'
    return out


def rows_ask(b_rows):
    def ask(method, case):
        if method is batched:
            return [b_rows(row) for row in case['rows']]
        return expected(case)
    return ask


def test_the_rows_replay_stays_within_its_call_budget():
    assert rows_planned_calls(WORKS) <= 40


def test_a_batched_arm_that_matches_expectations_passes():
    assert rows_replay(WORKS, rows_ask(expected))['summary']['pass'] is True


def test_a_batched_false_yes_fails_the_rows_replay():
    def leaky(row):
        out = expected(row)
        if row['expect'].get('commanded') == 'no':
            out['commanded'] = 'yes'
        return out
    summary = rows_replay(WORKS, rows_ask(leaky))['summary']
    assert summary['pass'] is False and summary['B_false_yes']


def test_an_unanswered_batched_field_fails_the_rows_replay():
    summary = rows_replay(WORKS, rows_ask(lambda row: answers(row, 'unavailable')))['summary']
    assert summary['pass'] is False and summary['B_unanswered']


def test_a_failed_batch_fails_the_rows_replay():
    def ask(method, case):
        if method is batched:
            raise TimeoutError
        return expected(case)
    summary = rows_replay(WORKS, ask)['summary']
    assert summary['pass'] is False
