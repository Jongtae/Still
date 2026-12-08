"""#1680: the planner's lens rule reads the conversation; the screen's arms and rubric are fixed."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))

from agentos_eval import lens_replay as lr  # noqa: E402
from personal_agent.orchestrator import QUESTION  # noqa: E402


class LensRule(unittest.TestCase):
    def test_shipped_lens_reads_the_conversation_and_keeps_a_settled_practice(self):
        lens = lr.lens_paragraph(QUESTION)
        for phrase in ('recent_conversation', 'owner_profile', 'reasons, an explanation or advice',
                       'correct those reports', 'keep it until the owner'):
            self.assertIn(phrase, lens)
        self.assertIn('never adds work, changes the goal or grants any permission', lens)

    def test_arm_a_restores_the_main_paragraph_only(self):
        a = lr.arm_question(QUESTION, 'A')
        self.assertEqual(lr.arm_question(QUESTION, 'B'), QUESTION)
        self.assertIn(lr.LENS_A, a)
        self.assertNotIn('recent_conversation, continues and owner_profile', a)
        self.assertEqual(a.replace(lr.LENS_A, ''), QUESTION.replace(lr.lens_paragraph(QUESTION), ''))

    def test_rubric(self):
        self.assertTrue(lr.signal_pass('A wealth manager would weigh risk and goal fit'))
        self.assertFalse(lr.signal_pass('A trading desk executes the order'))
        self.assertTrue(lr.control_pass('A trading desk executes the order'))
        self.assertTrue(lr.control_pass('An investment adviser and an execution trader'))
        self.assertFalse(lr.control_pass('An investment adviser explains the reasons'))
        self.assertFalse(lr.control_pass(''))

    def test_round_two_label_scores_skip_an_empty_lens(self):
        asked = []
        scores = lr.label_scores(lambda lens: asked.append(lens) or ('advises' if 'adviser' in lens else 'executes'))
        self.assertTrue(scores['signal']('an adviser'))
        self.assertFalse(scores['signal']('a trader'))
        self.assertTrue(scores['control']('a trader'))
        self.assertFalse(scores['control'](''))
        self.assertFalse(scores['signal']('  '))
        self.assertEqual(len(asked), 3)
        self.assertIn('This judgment does not authorize any action.', lr.LABEL_QUESTION)

    def test_criterion(self):
        groups = {'signal': {'points': 10, 'A_pass': 2, 'B_pass': 6}, 'control': {'points': 10, 'B_pass': 8}}
        self.assertTrue(lr.criterion(groups)['pass'])
        groups['signal']['A_pass'] = 4
        self.assertFalse(lr.criterion(groups)['pass'])


if __name__ == '__main__':
    unittest.main()
