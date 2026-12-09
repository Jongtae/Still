"""#1639 spike, round 5 resume: the turn-level session overlap measure in the cell driver.

Pure function over tool-event dicts; no store, CLI, model or network.
"""
import importlib.util
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
_spec = importlib.util.spec_from_file_location('drive_1639', ROOT / 'evals/records/1639-session-mode/drive.py')
drive = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drive)


class Events:
    def __init__(self):
        self.items = []

    def engine(self, job, status, at):
        self.items.append({'job_id': job, 'tool': 'subscription_engine', 'status': status, 'detail': '{}',
                           'created': at})
        return self

    def session(self, job, status, at, intent='i1'):
        self.items.append({'job_id': job, 'tool': 'engine_session', 'status': status,
                           'detail': json.dumps({'intent': intent}), 'created': at})
        return self

    def turn(self, job, start, end, step='resumed', intent='i1'):
        self.engine(job, 'running', start)
        if step:
            self.session(job, step, end - 1, intent)
        return self.engine(job, 'succeeded', end)


class SessionTurnOverlapTests(unittest.TestCase):
    def measure(self, events):
        return drive.session_turn_overlap(sorted(events.items, key=lambda e: e['created']))

    def test_serialised_session_turns_count_one_even_when_their_works_overlap(self):
        # Two wakes whose Works overlap, but the second's session turn starts after the first's ends; a busy
        # wake's cold turn in between does not count (the interim Work-level measure gave 2 here).
        events = Events().turn('w1', 10, 50, 'started').turn('w2', 60, 90)
        events.engine('w3', 'running', 52).session('w3', 'busy', 52).engine('w3', 'succeeded', 70)
        self.assertEqual(self.measure(events), {'per_intent': 1, 'any': 1, 'turns': 2})

    def test_two_turns_of_one_intent_at_once_count_two(self):
        events = Events().turn('w1', 10, 50, 'started').turn('w2', 40, 90)
        self.assertEqual(self.measure(events)['per_intent'], 2)

    def test_different_intents_overlap_only_in_any(self):
        events = Events().turn('w1', 10, 50, 'started', 'a').turn('w2', 20, 60, 'started', 'b')
        self.assertEqual(self.measure(events), {'per_intent': 1, 'any': 2, 'turns': 2})

    def test_cold_turns_and_steps_outside_a_turn_are_not_session_turns(self):
        events = Events().turn('w1', 10, 50, None).turn('w2', 20, 60, None)
        events.session('w1', 'steered', 55)  # an in-place steer is not a turn
        self.assertEqual(self.measure(events), {'per_intent': 0, 'any': 0, 'turns': 0})

    def test_end_touching_start_is_not_overlap_and_a_running_turn_ends_at_the_last_event(self):
        events = Events().turn('w1', 10, 50, 'started').turn('w2', 50, 80)
        self.assertEqual(self.measure(events)['per_intent'], 1)
        events.engine('w3', 'running', 70).session('w3', 'resumed', 75)  # still running when read
        self.assertEqual(self.measure(events)['per_intent'], 2)

    def test_a_re_delegated_work_has_one_turn_per_running_event(self):
        events = Events().turn('w1', 10, 30, 'started').turn('w1', 40, 60).turn('w2', 31, 39)
        self.assertEqual(self.measure(events), {'per_intent': 1, 'any': 1, 'turns': 3})


if __name__ == '__main__':
    unittest.main()
