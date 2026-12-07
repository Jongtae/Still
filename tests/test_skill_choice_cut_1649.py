"""#1649: the methods the plan chose survive a CLI prompt cut to its limit (model-free)."""
import unittest

from personal_agent.agent_runtime import (CUT_TO_FIT_MARKER, SKILLS_HEADING, cut_to_fit, render_turn_prompt,
                                          turn_context)
from personal_agent.bounded_execution import MAX_PROMPT_BYTES
from personal_agent.skills import CHOSEN_MARK, SkillBinding, catalogue_ids

from test_orchestrator import Harness, plan


def entry(skill, description, **extra):
    package, _sep, name = skill.partition('/')
    return {'skill': skill, 'package': package, 'name': name, 'description': description, 'digest': 'sha256:' + '0' * 64,
            'revision': '', 'licence': '', 'source': '', 'status': [], **extra}


class CatalogueOrder(unittest.TestCase):
    def setUp(self):
        self.binding = SkillBinding(None, [entry('alpha/alpha', 'First method.'), entry('beta/beta', 'Second method.'),
                                           entry('gamma/gamma', 'Third method.')])

    def test_without_a_choice_the_catalogue_is_unchanged(self):
        self.assertEqual(self.binding.catalogue_text(), '- alpha/alpha: First method.\n- beta/beta: Second method.\n'
                                                        '- gamma/gamma: Third method.')

    def test_chosen_entries_lead_marked_in_the_plan_order_and_unlisted_ids_are_ignored(self):
        text = self.binding.catalogue_text(('gamma/gamma', 'nope/nope', 'beta/beta', 'gamma/gamma'))
        self.assertEqual(text.splitlines(), ['- gamma/gamma: Third method.' + CHOSEN_MARK,
                                             '- beta/beta: Second method.' + CHOSEN_MARK,
                                             '- alpha/alpha: First method.'])
        self.assertEqual(self.binding.chosen(('gamma/gamma', 'nope/nope', 'beta/beta', 'gamma/gamma')),
                         ('gamma/gamma', 'beta/beta'))
        # The plan's catalogue fact still reads every id from the marked text.
        self.assertEqual(set(catalogue_ids(text)), {'alpha/alpha', 'beta/beta', 'gamma/gamma'})


class CutKeepsTheChoice(unittest.TestCase):
    def test_the_kept_prefix_survives_and_the_rest_is_cut_from_later_sections(self):
        skills = '\n'.join(['- chosen/chosen: The method.' + CHOSEN_MARK] + [f'- other{i}/other{i}: ' + 'x' * 200
                                                                             for i in range(20)])
        sections = {'skills': skills, 'brief': 'note line\n' * 200, 'profile': 'fact\n' * 50}
        trimmed, cut = cut_to_fit(sections, len(skills.encode()) + 500, keep={'skills': 1})
        self.assertEqual(trimmed['skills'], '- chosen/chosen: The method.' + CHOSEN_MARK + '\n' + CUT_TO_FIT_MARKER)
        self.assertEqual(cut, ['skills', 'brief'])
        self.assertTrue(trimmed['brief'].endswith(CUT_TO_FIT_MARKER))
        self.assertEqual(trimmed['profile'], sections['profile'])

    def test_without_keep_the_whole_section_goes_as_before(self):
        sections = {'skills': '- a/a: x\n- b/b: y', 'brief': 'z\n' * 100}
        trimmed, cut = cut_to_fit(sections, 200)
        self.assertEqual(trimmed['skills'], '')
        self.assertEqual(cut, ['skills', 'brief'])

    def test_a_section_no_longer_than_its_kept_prefix_is_not_cut(self):
        sections = {'skills': '- a/a: x' + CHOSEN_MARK, 'brief': 'z\n' * 100}
        trimmed, cut = cut_to_fit(sections, 50, keep={'skills': 1})
        self.assertEqual(trimmed['skills'], sections['skills'])
        self.assertEqual(cut, ['brief'])

    def test_a_cut_cli_prompt_still_names_the_chosen_method_under_the_skills_heading(self):
        binding = SkillBinding(None, [entry('chosen/chosen', 'The method the plan chose.')]
                               + [entry(f'other{i}/other{i}', 'y' * 300) for i in range(20)])
        sections = {'skills': binding.catalogue_text(('chosen/chosen',)), 'brief': 'note\n' * 100,
                    'profile': 'fact line\n' * 2000, 'prepared': '', 'current_context': 'now\n' * 100}
        history = [{'role': 'user', 'content': '요청 ' * 4000}]
        prompt = render_turn_prompt(turn_context(history, 'cli', **sections), include_instructions=False)
        self.assertGreater(len(prompt.encode()), MAX_PROMPT_BYTES)
        trimmed, _cut = cut_to_fit(sections, len(prompt.encode()) - MAX_PROMPT_BYTES, keep={'skills': 1})
        sent = render_turn_prompt(turn_context(history, 'cli', **trimmed), include_instructions=False)
        self.assertLessEqual(len(sent.encode()), MAX_PROMPT_BYTES)
        self.assertIn(SKILLS_HEADING + '\n- chosen/chosen: The method the plan chose.' + CHOSEN_MARK, sent)
        self.assertNotIn('other0/other0', sent)


class ScheduledSizedWork(Harness):
    """Through ``work_executor``: a request large enough to force the cut, and a plan naming a listed method."""

    def test_the_worker_prompt_keeps_the_chosen_method_after_the_cut(self):
        from personal_agent.skills import SETTINGS_KEY
        self.store.put(SETTINGS_KEY, {'enabled': True})
        binding = self.service.skill_binding()
        ids = catalogue_ids(binding.catalogue_text())
        self.assertGreater(len(ids), 1)
        chosen = ids[-1]   # the last by id: the first a tail cut would drop without the fix
        decided_plan = plan('codex', '')
        decided_plan['brief'] = {'notes': '', 'lens': '', 'skills': [chosen]}
        self.script([decided_plan], goals=[True])
        # A request near the limit (as a scheduled run's stored brief and run facts are) forces cut_to_fit.
        request = '𐀀' * 11_000
        job, row = self.run_work(request, key='1649-cut')
        self.assertEqual(row['status'], 'succeeded')
        prompt = self.engine.turns[-1]['prompt']
        self.assertIn('skills', self.engine.turns[-1]['context']['cut_to_fit'])
        self.assertIn(SKILLS_HEADING, prompt)
        self.assertIn(f'- {chosen}: ', prompt)
        self.assertIn(CHOSEN_MARK, prompt)
        self.assertLessEqual(len(prompt.encode()), MAX_PROMPT_BYTES)
