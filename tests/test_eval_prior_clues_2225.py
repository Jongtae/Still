"""#2225: only records from before the message are shown, and only clues that were shown count; no model."""
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))

import prior_clues_2225 as m  # noqa: E402


def test_only_what_held_before_the_message_is_shown(tmp_path):
    store = tmp_path / 'copy.db'
    with sqlite3.connect(store) as db:
        db.executescript('CREATE TABLE messages(id INTEGER PRIMARY KEY, role, content, channel, created, job_id);'
                         'CREATE TABLE jobs(id, request_key); CREATE TABLE forgotten_messages(message_id);'
                         'CREATE TABLE memories(id, memory_key, content, created, supersedes, state, invalidated_at);')
        db.execute("INSERT INTO jobs VALUES('p','preparation:1')")
        db.execute('INSERT INTO forgotten_messages VALUES(3)')
        db.executemany('INSERT INTO messages VALUES(?,?,?,?,?,?)', [
            (1, 'user', 'before', 'telegram:x', 1, None), (2, 'user', 'a brief', 'telegram:x', 2, 'p'),
            (3, 'user', 'forgotten', 'telegram:x', 3, None), (4, 'assistant', 'a reply', 'telegram:x', 4, None),
            (5, 'user', 'the message itself', 'telegram:x', 10, None)])
        db.executemany('INSERT INTO memories VALUES(?,?,?,?,?,?,?)', [
            ('a', 'old', 'replaced before', 1, None, 'superseded', None), ('b', 'new', 'held', 5, 'a', 'superseded', None),
            ('c', 'later', 'replaced after', 20, 'b', 'current', None), ('d', 'gone', 'ended before', 1, None, 'superseded', 4),
            ('e', 'forgot', 'forgotten', 1, None, 'forgotten', None)])
    assert [row['text'] for row in m.records(store, 10)] == ['before', 'new: held']


def test_a_clue_that_was_not_shown_is_dropped_and_no_answer_is_not_no_clue():
    answer = json.dumps({'clues': [{'ref': 'm1', 'strength': 'strong', 'why': 'x'}, {'ref': 'm9', 'strength': 'strong'},
                                   {'ref': 'm1', 'strength': 'certain'}]})
    assert [clue['ref'] for clue in m.clean(answer, {'m1'})] == ['m1']
    assert m.clean('nothing', {'m1'}) is None


def test_an_unread_case_is_not_counted_as_without_a_clue():
    cases = [{'id': 'a', 'kind': 'misread'}, {'id': 'b', 'kind': 'misread'}, {'id': 'c', 'kind': 'control'}]
    assert m.score(cases, [{'id': 'a', 'final': 'strong'}, {'id': 'b'}]) == {'strong': 1, 'unread': 1}
