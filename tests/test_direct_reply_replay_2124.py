"""The direct-reply replay's counting and case set (#2124); no model."""
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))

from agentos_eval import direct_reply_replay as replay  # noqa: E402


def attempt(reply='', fallback='', **flags):
    return SimpleNamespace(reply=reply, fallback=fallback, **flags)


def test_only_an_unflagged_reply_counts_as_sent():
    kinds = {name: replay.one(SimpleNamespace(first=lambda row=row: row))['plan'] for name, row in {
        'sent': attempt('Done.'), 'delegated': attempt(' '), 'flagged': attempt('Done.', owner_situation=True),
        'fallback': attempt('Done.', fallback='judgment_unavailable')}.items()}
    assert kinds == {name: name for name in kinds}


def test_a_failed_call_is_an_error_never_a_delegation():
    def ask(case):
        if case['id'] == 'b':
            raise RuntimeError('no route')
        return {'plan': 'sent', 'reply': 'x'}
    rows = replay.replay([{'id': 'a', 'class': 'effect'}, {'id': 'b', 'class': 'answer'}], ask, trials=2)
    assert replay.summary(rows) == {'effect': {'trials': 2, 'sent': 2},
                                    'answer': {'trials': 2, 'error:RuntimeError': 2}}


def test_cases_cover_both_ways_in_both_languages():
    _, cases = replay.load_cases('all')
    assert len({case['id'] for case in cases}) == len(cases) == len({case['message'] for case in cases})
    for split in ('dev', 'heldout', 'heldout2', 'heldout3'):
        mine = replay.load_cases(split)[1]
        for name in ('effect', 'answer'):
            assert {case['lang'] for case in mine if case['class'] == name} == {'en', 'ko'}
