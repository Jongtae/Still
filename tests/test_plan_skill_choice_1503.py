"""#1503: the plan chooses fitting listed methods as structured output, and the outcome judgment
judges an unmet ask to find something new.

Evidence class: model-free unit tests.  A scripted ``FixtureDecisionEngine`` plays the plan
judgment; no live model, CLI, account or credential is used.  The method ids below are neutral
fixtures; ``src`` names no skill, domain, site or task.
"""
import unittest

import test_orchestrator as base
from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.decision import FixtureDecisionEngine
from personal_agent.orchestrator import Orchestration, plan_schema, plan_shape
from personal_agent.prompt_files import prompt
from personal_agent.skills import REFERENCE_MARK

INSTALLED = '- methods/check-sources: Cross-check claims against independent sources before answering.'
REFERENCE = '- digest-notes/digest-notes: Summarize or analyse a long text for a reader.' + REFERENCE_MARK
CATALOGUE = INSTALLED + '\n' + REFERENCE


def chose(skills, lens=''):
    return {**base.plan('a', ''), 'brief': {'notes': '', 'lens': lens, 'needs': '', 'skills': skills}}


class PlanChoosesListedMethods(unittest.TestCase):

    def make(self, plans, sections=None):
        pending = iter(plans)
        self.schemas, self.contexts, self.events = [], [], []

        def plan_call(context, question, schema):
            self.contexts.append(context)
            self.schemas.append(schema)
            return base.decided(next(pending))

        engine = FixtureDecisionEngine(structured=plan_call)
        return Orchestration(ConversationJudgments(engine), base.OrchestrationUnit.catalogue(None),
                             request='Look into this for me.', sections=sections if sections is not None else {},
                             record=lambda status, detail: self.events.append((status, detail)))

    def planned(self):
        return [detail for _status, detail in self.events if isinstance(detail, dict) and detail.get('attempt') == 1
                and 'brief_digest' in detail]

    def test_the_schema_offers_exactly_the_listed_ids_including_reference_methods(self):
        orchestration = self.make([chose([])], sections={'skills': CATALOGUE})
        orchestration.first()
        brief = self.schemas[-1]['properties']['brief']
        self.assertIn('skills', brief['required'])
        self.assertEqual(sorted(brief['properties']['skills']['items']['enum']),
                         ['digest-notes/digest-notes', 'methods/check-sources'])

    def test_a_work_without_methods_asks_with_the_schema_unchanged(self):
        orchestration = self.make([base.plan('a', '')])
        orchestration.first()
        self.assertNotIn('skills', self.schemas[-1]['properties']['brief']['properties'])
        self.assertEqual(self.schemas[-1], plan_schema(base.OrchestrationUnit.catalogue(None).available()))
        self.assertNotIn('installed_skills', self.contexts[-1].facts)

    def test_a_chosen_method_reaches_the_brief_and_the_attempt_event(self):
        orchestration = self.make([chose(['digest-notes/digest-notes'])], sections={'skills': CATALOGUE})
        attempt = orchestration.first()
        self.assertEqual(tuple(attempt.skills), ('digest-notes/digest-notes',))
        brief = attempt.brief()
        self.assertIn('digest-notes/digest-notes', brief)
        self.assertIn('skill_load', brief)
        self.assertEqual(self.planned()[0].get('skills'), ['digest-notes/digest-notes'])

    def test_the_chosen_method_is_part_of_the_brief_digest(self):
        with_method = self.make([chose(['methods/check-sources'])], sections={'skills': CATALOGUE}).first()
        without = self.make([chose([])], sections={'skills': CATALOGUE}).first()
        self.assertNotEqual(with_method.digest, without.digest)

    def test_an_id_not_listed_is_dropped_and_duplicates_kept_once(self):
        orchestration = self.make([chose(['methods/invented', 'methods/check-sources', 'methods/check-sources'])],
                                  sections={'skills': CATALOGUE})
        attempt = orchestration.first()
        self.assertTrue(attempt.planned)
        self.assertEqual(tuple(attempt.skills), ('methods/check-sources',))
        self.assertNotIn('methods/invented', attempt.brief())
        self.assertEqual(self.planned()[0].get('skills'), ['methods/check-sources'])

    def test_a_listed_id_chosen_without_a_catalogue_is_dropped(self):
        attempt = self.make([chose(['methods/check-sources'])]).first()
        self.assertTrue(attempt.planned)
        self.assertEqual(tuple(attempt.skills), ())
        self.assertFalse(any('skills' in detail for detail in self.planned()))

    def test_no_choice_adds_no_method_line(self):
        attempt = self.make([chose([])], sections={'skills': CATALOGUE}).first()
        self.assertEqual(tuple(attempt.skills), ())
        self.assertIsNone(attempt.brief())

    def test_ids_beyond_the_catalogue_the_plan_read_are_not_offered(self):
        from personal_agent.orchestrator import SKILLS_FACT_CHARS
        filler = '\n'.join(f'- pack{i}/m{i}: ' + 'x' * 80 for i in range(SKILLS_FACT_CHARS // 80 + 10))
        orchestration = self.make([chose([])], sections={'skills': filler + '\n' + INSTALLED})
        orchestration.first()
        offered = self.schemas[-1]['properties']['brief']['properties']['skills']['items']['enum']
        self.assertNotIn('methods/check-sources', offered)
        for skill_id in offered:
            self.assertIn('- ' + skill_id + ':', self.contexts[-1].facts['installed_skills'])

    def test_the_plan_fact_holds_a_full_worker_catalogue(self):
        from personal_agent.orchestrator import SKILLS_FACT_CHARS
        from personal_agent.skills import CATALOGUE_BYTES
        self.assertGreaterEqual(SKILLS_FACT_CHARS, CATALOGUE_BYTES)

    def test_a_malformed_choice_is_a_malformed_plan(self):
        self.assertTrue(plan_shape(chose(['methods/check-sources'])))
        self.assertTrue(plan_shape(base.plan('a', '')))  # an older plan without the field stays valid
        self.assertFalse(plan_shape(chose('methods/check-sources')))
        self.assertFalse(plan_shape(chose([3])))

    def test_the_planner_note_asks_for_the_structured_choice_not_a_lens_suffix(self):
        from personal_agent.orchestrator import SKILLS_NOTE
        self.assertIn('brief.skills', SKILLS_NOTE)
        self.assertNotIn('end the lens', SKILLS_NOTE)


class OutcomeJudgesAnUnmetFind(unittest.TestCase):
    """The outcome judgment reads generic criteria: re-reading what is already offered does not serve an ask
    to find something new.  Its verdict stays the judgment's own; code matches no words of the message."""

    def test_the_outcome_criteria_name_the_observed_search_a_find_needs(self):
        text = prompt('goal_reached')
        self.assertIn('#1503', text)
        criterion = text[text.index('#1503') - 1200:text.index('#1503')]
        self.assertIn('already', criterion)
        self.assertIn('search', criterion)
        self.assertIn('retry_warranted true', criterion)


if __name__ == '__main__':
    unittest.main()
