"""#1834: the portfolio stewardship method Still publishes as a reference skill (STEWARD-SKILL-01).

Evidence class: content checks of the skill folder, and a model-free
install/load/disable/remove run of ``SkillLibrary`` over a fake GitHub
transport serving this repository's own folder.  No live model, broker,
market data, workspace or network is used, so nothing here shows how a live
model applies the method, that a replay ran, or that any order was placed or
withheld.

Reused, not repeated here: install pinning, licence and containment
(``test_skill_supply``); listing and pins (``test_skill_shop``, once the skill
is listed and pinned after merge, as with #1336 and #1340).
"""
import re
import tempfile
import unittest
from pathlib import Path

from personal_agent.agent_runtime import Capabilities, ToolError
from personal_agent.plugins import PluginRegistry
from personal_agent.quickstart_store import QuickStore
from personal_agent.skills import MAX_BODY_BYTES, SkillLibrary, inspect_skill, parse_frontmatter, usage_header
from test_agency_loop import CFG
from test_flow_research_skill import MARKET_TOKENS
from test_no_scenario_code import CATEGORY_TOKENS, SITE_TOKENS
from test_skill_shop import COMMIT, REPO, archive

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' / 'personal_agent'
NAME = 'portfolio-stewardship-method'
FOLDER = ROOT / 'skills' / NAME
SKILL = f'{NAME}/{NAME}'
EVIDENCE = 'references/evidence.md'


def section(text, start, end):
    return text[text.index(start):text.index(end)]


class GitHub:
    def __init__(self):
        self.data = archive({f'skills/{NAME}': FOLDER})

    def __call__(self, url, limit=None, timeout=None):
        return COMMIT.encode() if url.startswith('https://api.github.com/') else self.data


class StewardshipContent(unittest.TestCase):
    def setUp(self):
        self.text = (FOLDER / 'SKILL.md').read_text()
        self.evidence = (FOLDER / EVIDENCE).read_text()

    def test_it_is_supported_versioned_text_in_the_catalogue(self):
        record = inspect_skill(FOLDER)
        self.assertEqual((record['status'], record['licence']), (['supported_as_is'], 'AGPL-3.0-only'))
        self.assertEqual(sorted(record['files']), ['SKILL.md', EVIDENCE], 'text only: no scripts Still would refuse')
        frontmatter, body = parse_frontmatter(self.text)
        self.assertEqual(frontmatter['metadata']['version'], '4')
        self.assertLessEqual(len(body.encode()), MAX_BODY_BYTES)
        self.assertIn(f'`{NAME}`', (ROOT / 'skills' / 'README.md').read_text())

    def test_its_usage_header_leaves_terms_to_the_owner_and_grants_nothing(self):
        _frontmatter, body = parse_frontmatter(self.text)
        header, cut = usage_header(body)
        self.assertFalse(cut, 'the whole usage header fits the header read')
        for phrase in ('Use this', 'Do not use it', 'come from the owner, never from this skill', 'never an owner limit',
                       'never names an asset', 'It also grants nothing',
                       "owner's approval, or the owner's standing autonomy setting", 'never widens a delegation'):
            self.assertIn(phrase, header)

    def test_targets_are_translated_into_risk_and_conflicts_go_to_the_owner(self):
        part = section(self.text, '## 2. Targets as risk', '## 3.')
        for phrase in ('A target return is a choice of risk, not a promise', "the line's research workspace",
                       'background job', 'rolling windows of the horizon\'s length', 'The largest accepted loss rules',
                       '**State any conflict with options.**', 'Never resolve a conflict yourself', '`draft_terms`',
                       'not a forecast', '**Never raise risk on your own to catch up with a target.**',
                       'A shortfall goes to the review', 'only the owner confirms'):
            self.assertIn(phrase, part)

    def test_the_core_layer_enters_on_the_current_signal_then_trades_on_change(self):
        part = section(self.text, '## 4. Core layer', '## 5.')
        for phrase in ('**Lookback of 20 sessions or more.**', 'Shorter lookbacks replayed weakly',
                       '**Volatility sizing.**', "realised volatility", '**Enter from cash or below target.**',
                       'At the first eligible decision', 'per-order and loss caps',
                       '**Trade on change once holdings match the signal.**', "only where the owner's terms allow one",
                       'otherwise hold cash', '**Settle on paper daily.**',
                       'Daily settlement does not mean daily trading'):
            self.assertIn(phrase, part)

    def test_the_exploration_layer_sizes_instead_of_refusing_and_records_every_bet(self):
        layers = section(self.text, '## 3. Two layers', '## 4.')
        self.assertIn("never borrows from the core's share", layers)
        part = section(self.text, '## 5. Exploration layer', '## 6.')
        for phrase in ('**Filters set the size; they do not refuse.**', 'halves the size, down to the smallest lot',
                       'leaves the line in cash and teaches nothing', '**What still stops a bet:**',
                       "the delegation's caps", '**Relative volume picks candidates, never the entry.**',
                       'not with the distance to the nearest resistance', 'the square root of the bars held',
                       '**Record every bet**'):
            self.assertIn(phrase, part)

    def test_a_rule_change_passes_an_out_of_sample_gate_with_public_libraries(self):
        part = section(self.text, '## 6. Validation gate', '## 7.')
        for library in ('`bt` (MIT)', '`backtesting` (AGPL-3.0)', '`pandas-ta-classic` (MIT)', '`TA-Lib` (BSD-2-Clause)',
                        '`scikit-learn` (BSD-3-Clause)', '`arch` (NCSA)', '`quantstats` (Apache-2.0)'):
            self.assertIn(library, part)
        for phrase in ('Pin each to an exact version', 'Do not write your own backtester', '**Out of sample.**',
                       'both halves', '**Say what was searched.**', 'correct for it', "**Do not re-pick winners per instrument.**",
                       'the rule stays on paper', 'not a promise'):
            self.assertIn(phrase, part)

    def test_it_reads_the_ledger_and_caps_and_asks_about_unwinding_at_a_cap(self):
        first = section(self.text, '## 1.', '## 2.')
        for phrase in ('the cumulative change since the running terms were confirmed', 'stays unknown',
                       'Keep any sizing estimate in the workspace', 'A pending draft is not a condition', 'changes no target, accepted loss or constraint yet'):
            self.assertIn(phrase, first)
        part = section(self.text, '## 7. Caps and the ledger', '## 8.')
        for phrase in ('**Size with conservative estimates.**', "broker's stated fees", 'latest balance read',
                       'Record the balance, estimated figures, assumptions and resulting order size in the line workspace',
                       '**When a cap is reached,**', 'place no new order under the line', 'ask whether to unwind',
                       'Never assume an unwind', "never change the ledger's figure"):
            self.assertIn(phrase, part)
        review = section(self.text, '## 9. Reviews', '## 10.')
        self.assertIn('never a quiet increase of risk', review)
        self.assertIn('continue, change or stop', review)

    def test_protecting_gains_is_the_ais_own_choice_within_the_mandate(self):
        # D12 (2026-12-13, #1828): no lock by default; the AI reduces risk on stated conditions and reports why.
        part = section(self.text, '## 8. Protecting gains', '## 9.')
        for phrase in ('By default there is no lock on gains', 'not an option the owner has to pick',
                       'the line has reached its target and the trend weakens or volatility rises',
                       "would take the line past the owner's largest accepted loss", 'little of the horizon remains',
                       'cut exposure by half', 'ratchet a floor under a share of the gains', 'never lowering it',
                       'step aside to cash if the floor is crossed', "replay it in the line's research workspace",
                       '**Reducing risk never needs the owner.**', 'undoing a reduction to catch up with the target',
                       'a terms amendment the owner confirms', '**Report it at the review**'):
            self.assertIn(phrase, part)
        review = section(self.text, '## 9. Reviews', '## 10.')
        self.assertIn('any risk you reduced to protect gains (section 8)', review)
        sources = self.text[self.text.index('## 12.'):]
        for source in ('Black and Jones', 'Perold and Sharpe', 'Grossman and Zhou'):
            self.assertIn(source, sources)
        gains = self.evidence[self.evidence.index('## Protecting gains'):]
        for figure in ('−7.7%', '−3% to −4%', '15% target', '7% target', '11.8% to 9.3–10.6%', '−3.2%',
                       'losing years never reach the target'):
            self.assertIn(figure, gains)

    def test_it_cites_published_sources_and_carries_aggregate_lessons_with_their_class(self):
        sources = self.text[self.text.index('## 12.'):]
        for source in ('Moskowitz, Ooi and Pedersen', 'Moreira and Muir', 'Barroso and Santa-Clara', 'Jegadeesh and Titman',
                       'Lou, Polk and Skouras', 'Bailey and López de Prado', 'Investment Policy Statement',
                       'local deterministic evidence, not live returns', f'`{EVIDENCE}`'):
            self.assertIn(source, sources)
        for figure in ('0 of 84', '1 of 84', '248 sessions', '38 funds', '129 out-of-sample sessions', '56 selected',
                       '20 were positive', '0.14', '0.55 to 0.69', '−36% to −30%', '−42% to −21%', 'about 9% a year',
                       '−50% to −65%', 'one year in five', '35–48%', '56 of 81', '**local deterministic**'):
            self.assertIn(figure, self.evidence)

    def test_it_is_a_reusable_method_with_no_market_site_date_or_owner_figure(self):
        both = (self.text + self.evidence).lower()
        for token in MARKET_TOKENS:
            self.assertNotIn(token, both)
        tokens = re.compile(r'(?<![a-z0-9])(' + '|'.join(map(re.escape, SITE_TOKENS)) + r')')
        self.assertIsNone(tokens.search(both))
        for token in (t for t in CATEGORY_TOKENS if t.isascii()):
            self.assertIsNone(re.search(rf'(?<![a-z0-9]){token}', both), token)
        self.assertIsNone(re.search(r'\d+(\.\d+)?\s?%', self.text), 'no target, loss or share is stated as a percentage')
        self.assertIsNone(re.search(r'\d[\d,]*\s?(krw|won|usd|원)', both), 'no amount is hard-coded')
        self.assertIsNone(re.search(r'20[12]\d-\d\d-\d\d', both), 'no dated scenario')
        for module in SRC.rglob('*.py'):
            self.assertNotIn(NAME, module.read_text(), f'{module.name} names the {NAME} skill')


class StewardshipLifecycle(unittest.TestCase):
    """Catalogued, loadable only through the model's own ``skill_load``, and off or gone when the owner says so."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name) / 'data')
        PluginRegistry(self.store.root)
        self.library = SkillLibrary(self.store, transport=GitHub())
        self.library.install(f'https://github.com/{REPO}/tree/main/skills/{NAME}')
        self.library.set_enabled(True)

    def caps(self):
        return Capabilities(self.store, None, CFG, '', 'job', lambda *a: None, skills=self.library.binding())

    def test_it_is_catalogued_and_loads_only_through_skill_load(self):
        binding = self.library.binding()
        self.assertIn(SKILL, binding.catalogue_text())
        self.assertEqual(binding.loaded, {}, 'nothing is loaded until the model asks')
        caps = self.caps()
        loaded = caps.execute('skill_load', {'skill': SKILL})
        self.assertIn('## 4. Core layer: daily trend with volatility sizing', loaded['instructions'])
        self.assertIn('## 12. Sources and what replays showed', loaded['instructions'], 'the whole body loads')
        resource = caps.execute('skill_resource', {'skill': SKILL, 'path': EVIDENCE})
        self.assertIn('## Targets as risk', str(resource))

    def test_disabling_it_removes_it_from_the_catalogue_and_refuses_its_load(self):
        caps = self.caps()
        PluginRegistry(self.store.root).set_enabled(NAME, False)
        self.assertNotIn(SKILL, self.library.binding().entries)
        with self.assertRaises(ToolError) as raised:
            caps.execute('skill_load', {'skill': SKILL})
        self.assertIn(raised.exception.code, {'skill_revoked', 'skill_unavailable'})

    def test_the_owner_can_remove_it_on_its_own(self):
        self.library.remove(NAME)
        self.assertEqual(self.library.installed(), [])
        self.assertNotIn(SKILL, self.library.binding().entries)


if __name__ == '__main__':
    unittest.main()
