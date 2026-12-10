"""#1743: the lens replay scores fit blind, splits empty lenses, pairs arms and varies saved preferences."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))

from agentos_eval import lens_replay as lr  # noqa: E402
from personal_agent.orchestrator import QUESTION  # noqa: E402


class Attempt:
    planned, fallback = True, ''

    def __init__(self, lens, reply=''):
        self.lens, self.reply = lens, reply


def run(plan, *, arms, fit=None, rebuild=None, groups=None):
    groups = groups or {'signal': [1, 2, 3, 4], 'control': [5, 6]}
    chosen = {'population': {k: len(v) for k, v in groups.items()}, 'n': 4, 'groups': groups}
    orig = lr.select
    lr.select = lambda path, end=None: chosen
    try:
        return lr.replay('x', plan, rebuild=rebuild or (lambda job_id, variant=None: (job_id, variant)), arms=arms,
                         max_calls=400, fit=fit, label_calls=1 if fit else 0)
    finally:
        lr.select = orig


class EmptyLensSplit(unittest.TestCase):
    def test_direct_reply_is_not_a_missed_lens(self):
        def plan(orch, arm):
            job_id = orch[0]
            if job_id == 1:
                return Attempt('', reply='The answer from the facts given.')
            if job_id == 2:
                return Attempt('')
            return Attempt('an adviser weighs the risk' if arm == 'D' else 'a trading desk')
        out = run(plan, arms=('A', 'D'), fit=lambda job_id, lens: 'fits')
        sig = out['groups']['signal']
        self.assertEqual((sig['D_direct'], sig['D_no_lens'], sig['D_empty']), (1, 1, 2))
        self.assertEqual(sig['D_fit_asked'], 2)  # an empty lens is never sent to the fit judgment
        s = out['summary']['signal']['D']
        self.assertEqual((s['scored_points'], s['legacy'], s['pass_without_direct']), (3, 0.5, round(2 / 3, 3)))
        self.assertEqual(s['fit'], round(2 / 3, 3))


class Paired(unittest.TestCase):
    def test_sign_test(self):
        self.assertEqual(lr.sign_test(0, 0), 1.0)
        self.assertEqual(lr.sign_test(0, 5), 0.0625)  # r5d: 0 for, 5 against
        self.assertEqual(lr.sign_test(6, 4), lr.sign_test(4, 6))
        self.assertAlmostEqual(lr.sign_test(6, 4), 0.7539, places=4)
        self.assertEqual(lr.sign_test(3, 3), 1.0)

    def test_every_arm_is_paired_with_the_first(self):
        wins = {'B': {1, 2}, 'C': {1}}

        def plan(orch, arm):
            return Attempt('an adviser' if orch[0] in wins.get(arm, {3}) else 'a trading desk')
        out = run(plan, arms=('A', 'B', 'C'))
        self.assertEqual(out['paired']['signal']['B'], {'for': 2, 'against': 1, 'p': 1.0})
        self.assertEqual(out['paired']['signal']['C'], {'for': 1, 'against': 1, 'p': 1.0})
        self.assertIn('signal_B_share', out['criterion'])  # rounds 1-2 keep their criterion
        self.assertIsNone(run(plan, arms=('A', 'E'))['criterion'])  # a new arm is pre-registered first


class BlindFit(unittest.TestCase):
    def test_fit_facts_pass_the_judgment_redaction(self):
        class Service:
            def history_for_models(self, rows):  # the retired-secret pass, here on 'OLDKEY'
                return [{**r, 'content': r['content'].replace('OLDKEY', '[old]')} for r in rows]

            def redact_judgment_text(self, text):
                return text.replace('sk-LIVE', '[secret]')
        service = Service()
        rows = service.history_for_models([{'role': 'user', 'content': 'use sk-LIVE and OLDKEY'}])
        facts = lr.fit_facts_from('my key is sk-LIVE, the old one OLDKEY', rows, service)
        for text in facts.values():
            self.assertNotIn('sk-LIVE', text)
            self.assertNotIn('OLDKEY', text)
        self.assertEqual(facts['owner message'], 'my key is [secret], the old one [old]')

    def test_fit_reads_only_turns_before_the_point(self):
        rows = [{'job_id': 'a', 'role': 'user'}, {'job_id': 'a', 'role': 'assistant'},
                {'job_id': 'b', 'role': 'user'}, {'job_id': 'b', 'role': 'assistant'}, {'job_id': 'c', 'role': 'user'}]
        self.assertEqual(lr.earlier_turns(rows, 'b'), rows[:2])
        self.assertEqual(lr.earlier_turns(rows, 'zzz'), [])  # never the whole tail, later reactions included

    def test_fit_never_sees_the_arm(self):
        seen = []
        out = run(lambda orch, arm: Attempt(f'practice of arm {arm}'), arms=('A', 'D'),
                  fit=lambda *args: seen.append(args) or 'does_not_fit')
        self.assertTrue(seen)
        for args in seen:  # only the point and the lens: no arm, prompt or variant
            self.assertEqual(len(args), 2)
            self.assertIsInstance(args[0], int)
        self.assertEqual(out['summary']['signal']['A']['fit'], 0.0)
        for word in ('arm', 'variant', 'prompt'):
            self.assertNotIn(word, lr.FIT_QUESTION.lower())
        self.assertIn('This judgment does not authorize any action.', lr.FIT_QUESTION)

    def test_variant_arms_rebuild_with_their_variant_and_ask_their_prompt(self):
        built = []

        def rebuild(job_id, variant=None):
            built.append(variant)
            return (job_id, variant)
        run(lambda orch, arm: Attempt('a trading desk'), arms=('A@original', 'A@none'), rebuild=rebuild,
            groups={'signal': [1]})
        self.assertEqual(built, ['original', 'none'])
        self.assertEqual(lr.split_arm('D@delegation'), ('D', 'delegation'))
        self.assertEqual(lr.split_arm('A'), ('A', None))
        self.assertEqual(lr.lens_paragraph(lr.arm_question(QUESTION, 'A@none')), lr.LENS_A)
        self.assertEqual(lr.arm_question(QUESTION, 'D@none'), QUESTION)


class PreferenceVariants(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(lr.preference_class('profile.preference.x_delegation_scope'), 'delegation')
        self.assertEqual(lr.preference_class('profile.preference.notification_quiet'), 'delegation')
        self.assertEqual(lr.preference_class('profile.preference.x_answer_recommendation_first'), 'report')
        self.assertIsNone(lr.preference_class('profile.preference.map_service'))
        self.assertIsNone(lr.preference_class('profile.fact.delegation'))
        self.assertEqual(lr.visibility_counts({1, 2, 3}, [1, 2], [1, 2], {1: 'delegation', 2: 'report', 3: 'report'}),
                         {'relevant': 3, 'snapshot': 2, 'plan': 2, 'plan_delegation': 1, 'plan_report': 1})

    def test_drop_keeps_every_other_byte_and_position(self):
        lines = ['fact one', 'pref delegate', 'fact two', 'pref report']
        text = '\n'.join(lines) + '\nomitted note\nrecord block'
        items, start = [], 0
        for i, line in enumerate(lines, 1):
            items.append({'kind': 'profile', 'id': i, 'line': line, 'start': start})
            start += len(line) + 1
        items.append({'kind': 'record', 'id': 'r', 'line': 'record block', 'start': text.index('record block')})
        new, kept = lr.drop_profile_rows(text, items, {2, 4})
        self.assertEqual(new, 'fact one\nfact two\nomitted note\nrecord block')
        for item in kept:
            self.assertEqual(new[item['start']:item['start'] + len(item['line'])], item['line'])
        self.assertEqual([i['id'] for i in kept], [1, 3, 'r'])
        self.assertEqual(lr.drop_profile_rows(text, items, set()), (text, items))
        last, _ = lr.drop_profile_rows('a\nb', [{'kind': 'profile', 'id': 1, 'line': 'a', 'start': 0},
                                                {'kind': 'profile', 'id': 2, 'line': 'b', 'start': 2}], {2})
        self.assertEqual(last, 'a')

    def test_variants_keep_their_class(self):
        self.assertEqual(lr.VARIANTS['original'], {'delegation', 'report'})
        self.assertEqual(lr.VARIANTS['none'], set())
        self.assertEqual(lr.VARIANTS['delegation'], {'delegation'})


class RoundThreeOf1680(unittest.TestCase):
    """#1680 round 3: arm D's pre-registered criterion (README-3.md)."""

    @staticmethod
    def out(sig_a, sig_d, pair, fit_sig=(0.5, 0.5), fit_ctl=(0.5, 0.5), scored=20):
        return {'summary': {'signal': {'A': {'pass_without_direct': sig_a, 'fit': fit_sig[0], 'scored_points': scored},
                                       'D': {'pass_without_direct': sig_d, 'fit': fit_sig[1], 'scored_points': scored}},
                            'control': {'A': {'fit': fit_ctl[0]}, 'D': {'fit': fit_ctl[1]}}},
                'paired': {'signal': {'D': {'for': pair[0], 'against': pair[1], 'p': lr.sign_test(*pair)}}}}

    def test_passes_only_with_share_gain_paired_signal_and_no_fit_loss(self):
        self.assertTrue(lr.criterion_d(self.out(0.35, 0.65, (6, 0)))['pass'])
        self.assertFalse(lr.criterion_d(self.out(0.35, 0.55, (6, 0)))['pass'])  # under 60%
        self.assertFalse(lr.criterion_d(self.out(0.45, 0.60, (6, 0)))['pass'])  # +15 pp
        self.assertFalse(lr.criterion_d(self.out(0.35, 0.65, (7, 2)))['pass'])  # p = 0.18
        self.assertFalse(lr.criterion_d(self.out(0.35, 0.65, (6, 0), fit_sig=(0.6, 0.55)))['pass'])
        self.assertFalse(lr.criterion_d(self.out(0.35, 0.65, (6, 0), fit_ctl=(0.7, 0.55)))['pass'])
        self.assertTrue(lr.criterion_d(self.out(0.35, 0.65, (6, 0), fit_ctl=(0.7, 0.6)))['pass'])
        self.assertTrue(lr.criterion_d(self.out(0.35, 0.65, (6, 0), fit_ctl=(0.8, 0.7)))['pass'])  # exactly -10 pp
        self.assertFalse(lr.criterion_d(self.out(0.35, 0.65, (6, 0), scored=0))['pass'])

    def test_failed_plans_stay_failures_and_missing_fit_never_passes(self):
        class Unplanned:
            planned, fallback, lens, reply = False, 'error', '', ''
        groups = {'signal': list(range(20)), 'control': list(range(20, 40))}

        def plan(orch, arm):
            job_id = orch[0]
            if arm == 'A':
                return Attempt('a trading desk')
            return Attempt('an adviser') if job_id < 6 or job_id >= 20 else Unplanned()
        out = run(plan, arms=('A', 'D'), fit=lambda job_id, lens: 'fits', groups=groups)
        self.assertEqual(out['summary']['signal']['D']['pass_without_direct'], 0.3)  # 6 of 20, not 6 of 6
        self.assertFalse(out['criterion']['pass'])
        no_fit = run(lambda orch, arm: Attempt('an adviser' if arm == 'D' else 'a trading desk'), arms=('A', 'D'),
                     groups=groups)
        self.assertFalse(no_fit['criterion']['measured'])
        self.assertFalse(no_fit['criterion']['pass'])

    def test_replay_uses_it_for_arm_d(self):
        out = run(lambda orch, arm: Attempt('an adviser' if arm == 'D' else 'a trading desk'), arms=('A', 'D'),
                  fit=lambda job_id, lens: 'fits')
        self.assertIn('signal_D_share', out['criterion'])


if __name__ == '__main__':
    unittest.main()
