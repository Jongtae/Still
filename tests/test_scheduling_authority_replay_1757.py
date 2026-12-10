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
