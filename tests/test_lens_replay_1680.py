"""#1680: the lens replay screen's arms, rubric and label scoring are fixed (record only)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))

from agentos_eval import lens_replay as lr  # noqa: E402
from personal_agent.orchestrator import QUESTION  # noqa: E402


class LensRule(unittest.TestCase):
    def test_arm_a_is_the_main_paragraph_and_swaps_only_that_line(self):
        arm_a = lr.arm_question(QUESTION, 'A')
        self.assertEqual(lr.lens_paragraph(arm_a), lr.LENS_A)
        self.assertEqual(arm_a.replace(lr.LENS_A, lr.lens_paragraph(QUESTION)), QUESTION)
        for arm in ('B', 'C'):
            self.assertEqual(lr.arm_question(QUESTION, arm), QUESTION)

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


class RoundThree(unittest.TestCase):
    """#1694: preference visibility per point and the pre-registered criterion."""

    def test_preference_key_pattern_is_generic(self):
        self.assertTrue(lr.PREFERENCE_KEY.search('profile.preference.x_answer_recommendation_first'))
        self.assertTrue(lr.PREFERENCE_KEY.search('profile.preference.voice'))
        self.assertFalse(lr.PREFERENCE_KEY.search('profile.preference.map_service'))
        self.assertFalse(lr.PREFERENCE_KEY.search('profile.fact.report'))

    def test_visibility_counts_each_stage(self):
        self.assertEqual(lr.visibility_counts({1, 2, 3}, [1, 2, 9], [1]),
                         {'relevant': 3, 'snapshot': 2, 'plan': 1})

    def test_visibility_table_and_split(self):
        seen = {1: {'relevant': 2, 'snapshot': 2, 'plan': 2}, 2: {'relevant': 2, 'snapshot': 1, 'plan': 0}}
        table, visible = lr.visibility_table({'signal': [1, 2, 3]}, lambda job_id: seen[job_id])
        self.assertEqual(visible, {1: True, 2: False})
        self.assertEqual((table['signal']['points'], table['signal']['unknown']), (2, 1))
        self.assertEqual((table['signal']['after_plan_cut'], table['signal']['cut_by_snapshot'],
                          table['signal']['cut_by_plan']), (1, 1, 1))

    def test_replay_splits_passes_by_visibility(self):
        class Attempt:
            planned, fallback = True, ''

            def __init__(self, lens):
                self.lens = lens
        chosen = {'population': {'signal': 2, 'control': 2}, 'n': 2, 'groups': {'signal': [1, 2], 'control': [3, 4]}}
        orig = lr.select
        lr.select = lambda path, end=None: chosen
        try:
            out = lr.replay('x', lambda orch, arm: Attempt('adviser' if arm == 'C' else 'trader'),
                            rebuild=lambda job_id: object(), arms=('A', 'C'), max_calls=40,
                            visibility=lambda job_id: {'relevant': 1, 'snapshot': 1, 'plan': int(job_id != 4)})
        finally:
            lr.select = orig
        sig, ctl = out['groups']['signal'], out['groups']['control']
        self.assertEqual((sig['A_pass'], sig['C_pass'], sig['visible_C_pass']), (0, 2, 2))
        self.assertEqual((ctl['cut_points'], ctl['cut_A_pass'], ctl['cut_C_pass']), (1, 1, 0))
        self.assertEqual(out['visibility']['control']['after_plan_cut'], 1)
        self.assertIn('signal_C_share', out['criterion'])

    def test_criterion3(self):
        groups = {'signal': {'points': 20, 'A_pass': 7, 'C_pass': 13},
                  'control': {'points': 20, 'A_pass': 7, 'C_pass': 9, 'cut_points': 5, 'cut_A_pass': 2,
                              'cut_C_pass': 3}}
        checks = lr.criterion3(groups)
        self.assertTrue(checks['pass'])
        self.assertEqual((checks['control_basis'], checks['control_change'], checks['noise']),
                         ('no relevant preference', 1, 2))
        groups['signal']['C_pass'] = 11  # 55%
        self.assertFalse(lr.criterion3(groups)['pass'])
        groups['signal']['C_pass'] = 13
        groups['control']['cut_C_pass'] = 5
        self.assertFalse(lr.criterion3(groups)['pass'])
        del groups['control']['cut_points']
        self.assertEqual(lr.criterion3(groups)['control_basis'], 'all control points')
        self.assertTrue(lr.criterion3(groups)['pass'])


if __name__ == '__main__':
    unittest.main()
