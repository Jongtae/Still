"""#2208: the counting and the go rule of the reply look-ahead experiment, with no model."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))

import reply_lookahead_2208 as m  # noqa: E402


def item(ident, label, owner=True, after='x'):
    return {'id': ident, 'label': label, 'owner_next': after, **({'owner_label': label} if owner else {})}


def row(ident, decision, arm='plain', trial=0):
    return {'id': ident, 'arm': arm, 'trial': trial, 'answer': decision and {'decision': decision}}


def test_majority_vote_counts_each_label_source_apart():
    items = [item('a', 'odd'), item('b', 'not_odd'), item('c', 'odd', owner=False), item('d', 'not_odd')]
    rows = [row('a', 'revise'), row('a', 'revise', trial=1), row('a', 'send', trial=2),
            row('b', 'send'), row('b', 'revise', trial=1), row('c', 'send'), row('d', None)]
    got = m.score(items, rows)
    owner = got['owner']['plain']
    assert (owner['odd_caught'], owner['fine_passed'], owner['ungraded'], owner['split_votes']) == (1, 1, 1, 2)
    assert owner['balanced_accuracy'] == 1.0
    assert got['automatic']['plain']['odd_caught'] == 0


def test_go_needs_the_gain_and_keeps_fine_replies():
    arm = lambda accuracy, passed: {'balanced_accuracy': accuracy, 'fine_passed': passed}  # noqa: E731
    assert m.decide({'plain': arm(.6, 20), 'readings': arm(.7, 18), 'reactions': arm(.8, 17)}) == {
        'readings': True, 'reactions': False}
    assert m.decide({'plain': arm(.6, 20), 'readings': arm(.69, 20), 'reactions': arm(.6, 20)}) == {
        'readings': False, 'reactions': False}


def test_decoy_is_never_the_real_next_message():
    items = [item('a', 'odd', after='same'), item('b', 'odd', after='same'), item('c', 'odd', after='other')]
    assert m.decoy(items, items[0]) == 'other'


def test_owner_text_is_refused_inside_the_repository():
    with pytest.raises(SystemExit):
        m.outside_repo(m.REPO / 'evals' / 'rows.json')


def test_arms_share_everything_but_the_added_step():
    for arm, steps in m.STEPS.items():
        text = m.system(arm)
        assert m.OPENING in text and m.DECISION in text
        assert [step for step in m.TEXT if m.TEXT[step] in text] == list(steps)
