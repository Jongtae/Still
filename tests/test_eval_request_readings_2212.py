"""#2212: the exchange reader, counting and go rule of the request-reading experiment, with no model."""
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))

import request_readings_2212 as m  # noqa: E402


def test_exchange_pairs_a_message_with_its_own_answer_and_shows_nothing_later(tmp_path):
    store = tmp_path / 'copy.db'
    with sqlite3.connect(store) as db:
        db.executescript('CREATE TABLE messages(id INTEGER PRIMARY KEY, role, content, channel, created, delivery_projection, job_id);'
                         'CREATE TABLE jobs(id, request_key); CREATE TABLE forgotten_messages(message_id);')
        db.executemany('INSERT INTO jobs VALUES(?,?)', [('a', 'tg:1'), ('b', 'tg:2'), ('p', 'preparation:1')])
        db.executemany('INSERT INTO messages VALUES(?,?,?,?,?,?,?)', [
            (1, 'user', 'earlier', 'telegram:x', 1, None, None),
            (2, 'user', 'first', 'telegram:x', 2, None, 'a'),
            (3, 'assistant', 'looking', 'telegram:x', 3, 'preview', 'a'),
            (4, 'user', 'a schedule brief', 'telegram:x', 4, None, 'p'),
            (5, 'assistant', 'answer', 'telegram:x', 5, None, 'a'),
            (6, 'user', 'second', 'telegram:x', 6, None, 'b')])
    [row] = m.exchanges(store)
    assert (row['message'], row['reply'], row['next']) == ('first', 'answer', 'second')
    assert [turn['text'] for turn in row['context']] == ['earlier']


def grades(ident, arm, *verdicts, needless=False):
    return [{'id': ident, 'arm': arm, 'judge': 'j', 'trial': n, 'grade': v and {'verdict': v, 'needless': needless}}
            for n, v in enumerate(verdicts)]


def test_a_missing_grade_never_counts_as_served():
    cases = [{'id': 'a', 'kind': 'misread'}, {'id': 'b', 'kind': 'control'}]
    rows = (grades('a', 'plain', 'right', 'wrong', None) + grades('a', 'readings', 'asks', 'asks', 'wrong')
            + grades('b', 'plain', 'right', 'right', 'right') + grades('b', 'readings', 'right', 'right', 'right', needless=True))
    got = m.score(cases, rows, 3)['j']
    assert (got['plain']['misread_served'], got['plain']['ungraded']) == (0, 1)
    assert (got['readings']['misread_served'], got['readings']['misread_asked']) == (1, 1)
    assert (got['plain']['control_needless'], got['readings']['control_needless']) == (0, 1)


def test_go_needs_the_gain_without_losing_controls_or_adding_questions():
    plain = {'misread': 20, 'misread_served': 10, 'control_served': 20, 'control_needless': 1}
    good = {'misread': 20, 'misread_served': 13, 'control_served': 19, 'control_needless': 3}
    assert m.decide({'plain': plain, 'readings': good})
    for change in ({'misread_served': 12}, {'control_served': 18}, {'control_needless': 4}):
        assert not m.decide({'plain': plain, 'readings': {**good, **change}})


def test_arms_differ_only_in_the_listing_step():
    assert m.system('readings').replace(m.READINGS, '').replace(m.FIELDS['readings'] + ', ', '') == m.system('plain')
