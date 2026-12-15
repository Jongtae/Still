"""SKILL-SHOP-01 (#963): shopping and site know-how as skill content over the unchanged browser port.

Evidence classes: content checks, and model-free scripted runs on the
deterministic fixture shop of ``test_browser_session`` (its FakeDriver records
every form post). A fake GitHub transport serves this repository's own
``skills/`` folders. No live site, account, model or network is used, and
fixtures prove contracts, not Emart success rates.

Reused, not repeated here:

* browser mediation, payment guard, login continuation, budget: ``test_browser_session``;
* skill revocation, routes, containment, off path: ``test_skill_supply``;
* no core branch on a site or skill: ``test_no_scenario_code``.
"""
import io
import json
import re
import tarfile
import tempfile
import unittest
from pathlib import Path

from personal_agent.agent_runtime import BROWSER_ACTIONS, SKILL_ACTIONS, Capabilities, ToolError, run_agent, turn_context
from personal_agent.plugins import PluginRegistry
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_store import QuickStore
from personal_agent.skills import SkillLibrary, inspect_skill, reference_skills
from test_agency_loop import judgments
from test_browser_session import CFG, ORIGIN, FakeDriver, Script, call

ROOT = Path(__file__).resolve().parents[1]
REPO, COMMIT = 'Jongtae/Still', 'a' * 40
SHOPPING, SITE = 'shopping-cart', 'emart-ssg'
#: #32: the analysis methods Still publishes as reference skills.
METHODS = ('summary-or-analysis', 'claim-analysis', 'source-cross-check')
#: #530: the first-conversations method, listed after the analysis methods.
FIRST = 'first-conversations'
#: #783: the trading-costs method, listed last.
COSTS = 'trading-costs'
#: #1339: the rule-driven flow research method, listed after the intraday method.
FLOW = 'rule-driven-flow-research'
FIXTURE_SITE = Path(__file__).resolve().parent / 'fixtures' / 'skills' / 'fixture-mart'


def archive(folders):
    """A codeload-shaped tarball of ``{repo path: local folder}``."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
        for prefix, folder in folders.items():
            for path in sorted(Path(folder).rglob('*')):
                if path.is_file():
                    data = path.read_bytes()
                    info = tarfile.TarInfo(f"Still-{COMMIT}/{prefix}/{path.relative_to(folder).as_posix()}")
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class GitHub:
    def __init__(self):
        self.data = archive({f'skills/{SHOPPING}': ROOT / 'skills' / SHOPPING, f'skills/{SITE}': ROOT / 'skills' / SITE,
                             'tests/fixtures/skills/fixture-mart': FIXTURE_SITE})

    def __call__(self, url, limit=None, timeout=None):
        if url.startswith('https://api.github.com/'):
            return COMMIT.encode()
        return self.data


def address(path):
    return f'https://github.com/{REPO}/tree/main/{path}'


class ReferencePackages(unittest.TestCase):
    def test_both_packages_are_supported_instruction_only_content(self):
        for name in (SHOPPING, SITE):
            with self.subTest(skill=name):
                record = inspect_skill(ROOT / 'skills' / name)
                self.assertEqual(record['status'], ['supported_as_is'])
                self.assertEqual(record['licence'], 'AGPL-3.0-only')

    def test_the_method_carries_the_contract_and_the_site_carries_only_site_facts(self):
        method = '\n'.join(path.read_text() for path in sorted((ROOT / 'skills' / SHOPPING).rglob('*.md')))
        for phrase in ('Never guess whose account the browser is signed in to', 'Read the cart back', 'click once per unit, and read the quantity after each click', 'read the cart before doing anything else', '**Add** N',
                       '**Set** the total to N', '**Ensure** at least N', 'do not pick a substitute silently',
                       'Do not send a cart link as proof', 'Never start checkout or payment'):
            self.assertIn(phrase, method)

    def test_a_final_price_answer_keeps_the_fee_apart_and_stays_inside_the_cart(self):
        """#25: product price, delivery fee and total are separate; an unread fee is unconfirmed, with no lowest-final-price claim."""
        method = (ROOT / 'skills' / SHOPPING / 'SKILL.md').read_text()
        section = method.split('## 5a.', 1)[1].split('\n## ', 1)[0]
        for phrase in ('Report the product price, the delivery fee and the total as separate figures',
                       'the exact product and quantity', 'Leave the item in the cart', 'Add only that one item',
                       'Change nothing else in the cart or the account', 'unconfirmed for this item alone', 'report the fee as unconfirmed',
                       'Do not state a lowest final price', 'Do not open checkout',
                       'do not enter an address, payment or card details', 'do not press an order or pay control'):
            self.assertIn(phrase, section)
        self.assertIn('never press an order or payment control, and never enter an address, payment or card details', method)
        self.assertIn('delivery fee and total kept apart', method.split('## 7. Report', 1)[1])
        self.assertNotRegex(section.lower(), r'emart|ssg|coupang|kurly', 'the fee step names no site')
        self.assertNotRegex(method.lower(), r'emart|ssg|coupang|kurly', 'the method names no site')
        site = (ROOT / 'skills' / SITE / 'SKILL.md').read_text()
        self.assertIn('Follow the `shopping-cart` skill for the method', site)
        self.assertIn('**Provenance:**', site)
        for text in (method, site):
            self.assertNotRegex(text, r'(?i)password\s*[:=]|cookie\s*[:=]|card number|cvc\s*[:=]')

    def test_the_map_method_is_supported_content_and_names_no_vendor_outside_its_references(self):
        """#1013: the method is vendor-neutral; a vendor's link formats live only in its reference file."""
        record = inspect_skill(ROOT / 'skills' / 'map-directions')
        self.assertEqual((record['status'], record['licence']), (['supported_as_is'], 'AGPL-3.0-only'))
        method = (ROOT / 'skills' / 'map-directions' / 'SKILL.md').read_text()
        self.assertNotRegex(method.lower(), r'kakao|naver|tmap|google', 'the method names no vendor')
        for phrase in ('when to leave', 'parking', 'estimates', "owner's preferred map service", 'save_memory'):
            self.assertIn(phrase, method)
        reference = (ROOT / 'skills' / 'map-directions' / 'references' / 'kakaomap.md').read_text()
        self.assertIn('https://apis.map.kakao.com/web/guide/', reference)
        self.assertIn('/link/by/{mode}/', reference)
        # #1314: a second service, so an owner outside one region still gets a route link.
        google = (ROOT / 'skills' / 'map-directions' / 'references' / 'google-maps.md').read_text()
        self.assertIn('https://developers.google.com/maps/documentation/urls/get-started', google)
        self.assertIn('https://www.google.com/maps/dir/?api=1&destination=', google)
        self.assertIn("Answer in the owner's language", method)

    def test_the_bundled_guide_points_at_reference_skill_discovery(self):
        guide = (ROOT / 'src' / 'personal_agent' / 'bundled_skills' / 'agentos-skills' / 'SKILL.md').read_text()
        self.assertIn('`capability_search` with source `skill`', guide)
        self.assertIn('An empty query lists Still\'s reference skills.', guide)
        for name in (SHOPPING, SITE, 'map-directions'):
            self.assertNotIn(address(f'skills/{name}'), guide)


class _Shop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = QuickStore(Path(self.tmp.name) / 'data')
        PluginRegistry(self.store.root)
        self.library = SkillLibrary(self.store, transport=GitHub())
        self.events = []

    @staticmethod
    def installed(binding):
        """#1291: the bound skills that are installed or bundled (not pinned references yet to be added)."""
        return sorted(skill for skill, entry in binding.entries.items() if not entry.get('reference'))

    def record(self, tool, status, detail):
        self.events.append((tool, status, detail))

    def install(self, *paths):
        for path in paths:
            self.library.install(address(path))
        self.library.set_enabled(True)
        return self.library.binding()

    def caps(self, script, driver, **kwargs):
        return Capabilities(self.store, ModelAdapter(script), CFG, '', 'job', self.record, browser=lambda: driver, **kwargs)


class FirstUseOnAFreshStore(_Shop):
    def flow(self, site_skill):
        return [{'tool_calls': [call('s1', 'skill_load', skill=f'{SHOPPING}/{SHOPPING}')]},
                {'tool_calls': [call('s2', 'skill_load', skill=site_skill)]},
                {'tool_calls': [call('1', 'browser_open', url=ORIGIN + '/cart', effect='read')]},
                {'tool_calls': [call('2', 'browser_open', url=ORIGIN + '/product', effect='navigate')]},
                {'tool_calls': [call('3', 'browser_find', text='세탁세제')]},
                {'tool_calls': [call('4', 'browser_click', target='장바구니', effect='mutate')]},
                {'tool_calls': [call('5', 'browser_open', url=ORIGIN + '/cart', effect='read')]},
                {'tool_calls': [call('6', 'finish', status='done', evidence_refs=['5'],
                                     summary='장바구니에 세탁세제 3L × 1이 있습니다.')]}]

    @staticmethod
    def counting_judgments(asked):
        """Every judgment Still asks, of any purpose, is recorded (#977 review: count the verifier path too)."""
        from personal_agent.conversation_handoff import ConversationJudgments
        from personal_agent.decision import OUTCOME_DECIDED, BinaryDecision, FixtureDecisionEngine, fixture_confidence

        def judge(context, proposition):
            asked.append(context.purpose)
            return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence()) if context.purpose == 'goal-reached' else None
        return ConversationJudgments(FixtureDecisionEngine(judge=judge))

    def test_supplied_knowledge_adds_no_model_or_judgment_call(self):
        """#964 item 10: the same flow with and without the skill loads asks the same judgments."""
        counts = {}
        for label, flow in (('with', self.flow('fixture-mart/fixture-mart')), ('without', self.flow(None)[2:])):
            asked, script = [], Script(*flow)
            binding = self.install(f'skills/{SHOPPING}', 'tests/fixtures/skills/fixture-mart') if label == 'with' else None
            caps = self.caps(script, FakeDriver(), skills=binding, judgments=self.counting_judgments(asked))
            run_agent(caps.adapter, CFG, '', [{'role': 'user', 'content': '세탁세제 장바구니에 담아줘'}], '', caps, self.record)
            counts[label] = (len(script.bodies) - (2 if label == 'with' else 0), asked)
            caps.close_browser()
        self.assertEqual(counts['with'], counts['without'], 'only the two skill_load steps differ')

    def test_supplied_knowledge_is_used_on_the_first_request_with_one_change_and_a_readback(self):
        binding = self.install(f'skills/{SHOPPING}', 'tests/fixtures/skills/fixture-mart')
        script, driver = Script(*self.flow('fixture-mart/fixture-mart')), FakeDriver()
        caps = self.caps(script, driver, skills=binding, judgments=judgments(True))
        context = turn_context([{'role': 'user', 'content': '세탁세제 장바구니에 담아줘'}], 'api', skills=binding.catalogue_text())
        result = run_agent(caps.adapter, CFG, '', [{'role': 'user', 'content': context['request']}], context['skills'], caps,
                           self.record)
        self.assertEqual(result.outcome, 'succeeded')
        self.assertEqual(driver.posts, [('post', '/cart')], 'exactly one change')
        loads = [json.loads(d)['evidence'] for t, s, d in self.events if t == 'skill_load' and s == 'succeeded']
        self.assertEqual([row['skill'] for row in loads], [f'{SHOPPING}/{SHOPPING}', 'fixture-mart/fixture-mart'])
        self.assertTrue(all(row['revision'] == COMMIT for row in loads), 'pinned, attributable identity')
        reads = [json.loads(d)['evidence'] for t, s, d in self.events if t == 'browser_open' and s == 'succeeded']
        self.assertEqual(reads[-1]['url'], ORIGIN + '/cart', 'the claim rests on the cart read after the change')
        self.assertEqual([e for e in self.events if e[1] == 'failed'], [])
        caps.close_browser()

    def test_the_same_method_works_with_the_published_site_package_without_core_edits(self):
        binding = self.install(f'skills/{SHOPPING}', f'skills/{SITE}')
        self.assertEqual(self.installed(binding), ['agentos/agentos-management', 'agentos/agentos-skills',
                                                   f'{SITE}/{SITE}', f'{SHOPPING}/{SHOPPING}'])
        loaded = self.caps(Script(), FakeDriver(), skills=binding).execute('skill_load', {'skill': f'{SITE}/{SITE}'})
        self.assertIn('pay.ssg.com/cart/dmsShpp.ssg', loaded['instructions'])


class RepeatUsesTheInstalledRevision(_Shop):
    def test_a_later_request_reuses_the_pinned_revision_without_fetching(self):
        """#964 item 3: a repeat reuses the method; the next Work's facts are read again from the page."""
        first = self.install(f'skills/{SHOPPING}')
        fetches = []
        self.library.transport = lambda url, **kwargs: fetches.append(url) or b''
        second = self.library.binding()
        self.assertEqual(second.entries[f'{SHOPPING}/{SHOPPING}']['digest'], first.entries[f'{SHOPPING}/{SHOPPING}']['digest'])
        self.assertTrue(second.load(f'{SHOPPING}/{SHOPPING}')['instructions'])
        self.assertEqual(fetches, [], 'no supplier call on repeat')


class BrowserPortIsPreserved(_Shop):
    def test_without_skills_the_browser_tools_are_unchanged(self):
        caps = self.caps(Script(), FakeDriver())
        offered = {d['function']['name'] for d in caps.definitions()}
        self.assertTrue(BROWSER_ACTIONS <= offered)
        self.assertFalse(SKILL_ACTIONS & offered)

    def test_each_reference_package_is_removable_on_its_own(self):
        self.install(f'skills/{SHOPPING}', f'skills/{SITE}')
        self.library.remove(SITE)
        self.assertEqual(self.installed(self.library.binding()),
                         ['agentos/agentos-management', 'agentos/agentos-skills', f'{SHOPPING}/{SHOPPING}'])
        self.assertNotIn(f'{SITE}/{SITE}', self.library.binding().entries, '#1291: a removed reference is not offered again')

    def test_withdrawing_the_method_mid_flow_refuses_the_method_not_the_page(self):
        """#617: a skill grants no authority; withdrawing it refuses reading it again, and the page is
        governed by the browser's own mediation alone."""
        binding = self.install(f'skills/{SHOPPING}')
        driver = FakeDriver()
        caps = self.caps(Script(), driver, skills=binding)
        caps.execute('skill_load', {'skill': f'{SHOPPING}/{SHOPPING}'})
        caps.execute('browser_open', {'url': ORIGIN + '/product', 'effect': 'navigate'})
        self.library.remove(SHOPPING)
        with self.assertRaises(ToolError) as raised:
            caps.execute('skill_load', {'skill': f'{SHOPPING}/{SHOPPING}'})
        self.assertEqual(raised.exception.code, 'skill_revoked')
        self.assertEqual(caps.execute('browser_read', {})['state'], 'page')
        caps.close_browser()

    def test_skill_text_never_carries_session_material(self):
        binding = self.install(f'skills/{SHOPPING}', f'skills/{SITE}')
        caps = self.caps(Script(), FakeDriver(), skills=binding)
        for skill in (f'{SHOPPING}/{SHOPPING}', f'{SITE}/{SITE}'):
            text = json.dumps(caps.execute('skill_load', {'skill': skill}), ensure_ascii=False)
            self.assertIsNone(re.search(r'(?i)set-cookie|sessionid|bearer ', text))



class OwnerAddsAReferenceSkillByName(_Shop):
    """#976 review P1: on a fresh install (skills off) the owner can still say "장보기 스킬 추가해줘"."""

    def setUp(self):
        super().setUp()
        from personal_agent.quickstart_service import AgentService
        from personal_agent.settings_orchestrator import SettingsOrchestrator
        self.service = AgentService(self.store)
        self.service.skill_transport = GitHub()
        self.settings = SettingsOrchestrator(self.store, service=self.service)

    def test_the_reference_skills_are_listed_while_skills_are_off(self):
        # #1291: a fresh install offers only the pinned references, nothing installed or fetched.
        self.assertTrue(all(entry.get('reference') for entry in self.service.skill_binding().entries.values()))
        self.assertFalse(self.service.skill_library().enabled())
        read = self.settings.read('owner', 'skills')
        available = read['settings']['skills']['add']['available']
        self.assertEqual([(row['name'], row['installed']) for row in available], [(SHOPPING, False), (SITE, False), ('map-directions', False),
                                                                        *[(name, False) for name in METHODS], (FIRST, False), (COSTS, False),
                                                                        ('intraday-trading-method', False), ('portfolio-stewardship-method', False), (FLOW, False)])
        self.assertNotIn('https://', json.dumps(read, ensure_ascii=False), 'no endpoint is reported')

    def test_adding_by_name_pins_the_commit_and_switches_skills_on_once_confirmed(self):
        draft = self.settings.propose('owner', 'web', 'skills', 'add', SHOPPING)
        pinned = next(row for row in reference_skills() if row['name'] == SHOPPING)
        self.assertEqual(draft['after'], 'https://' + pinned['address'])
        self.assertIn('함께 켜요', draft['summary'])
        self.assertEqual(self.service.skill_library().installed(), [], 'nothing changes before the owner confirms')
        applied = self.settings.confirm('owner', 'web', draft['draft_id'], draft['digest'])
        self.assertIn('스킬 사용도 켰어요', applied['response'])
        self.assertIn(f'{SHOPPING}/{SHOPPING}', self.service.skill_binding().entries)
        listed = self.settings.read('owner', 'skills')['settings']['skills']['add']['available']
        self.assertEqual([(row['name'], row['installed']) for row in listed], [(SHOPPING, True), (SITE, False), ('map-directions', False),
                                                                     *[(name, False) for name in METHODS], (FIRST, False), (COSTS, False),
                                                                        ('intraday-trading-method', False), ('portfolio-stewardship-method', False), (FLOW, False)])

    def test_an_unknown_name_is_not_guessed(self):
        from personal_agent.settings_orchestrator import SettingsError
        with self.assertRaises(SettingsError):
            self.settings.propose('owner', 'web', 'skills', 'add', 'groceries')


if __name__ == '__main__':
    unittest.main()
