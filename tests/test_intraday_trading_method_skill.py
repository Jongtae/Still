"""#1285: the intraday trading method Still publishes as a reference skill.

Evidence class: content checks of the skill folder and its listings, and a
model-free install/load/disable/remove run of ``SkillLibrary`` over a fake GitHub
transport serving this repository's own folder.  No live model, broker, account
or network is used, so nothing here shows how a live model applies the method,
that a backtest ran in ``code_run`` or that any order was placed or withheld.

Reused, not repeated here: install pinning, licence and containment
(``test_skill_supply``); the reference-skill settings flow (``test_skill_shop``);
the same lifecycle shape as ``test_trading_costs_skill``.
"""
import re
import tempfile
import unittest
from pathlib import Path

from personal_agent.agent_runtime import Capabilities, ToolError
from personal_agent.plugins import PluginRegistry
from personal_agent.quickstart_store import QuickStore
from personal_agent.skills import MAX_BODY_BYTES, SkillLibrary, inspect_skill, parse_frontmatter, reference_skills, usage_header
from test_agency_loop import CFG
from test_no_scenario_code import CATEGORY_TOKENS, SITE_TOKENS
from test_skill_shop import COMMIT, REPO, archive

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src' / 'personal_agent'
NAME = 'intraday-trading-method'
FOLDER = ROOT / 'skills' / NAME
SKILL = f'{NAME}/{NAME}'
GATE = 'references/backtest-gate.md'
SEARCH = 'references/method-search.md'
STOP = 'references/stop-check.md'


class GitHub:
    def __init__(self):
        self.data = archive({f'skills/{NAME}': FOLDER})

    def __call__(self, url, limit=None, timeout=None):
        return COMMIT.encode() if url.startswith('https://api.github.com/') else self.data


class IntradayMethodContent(unittest.TestCase):
    def setUp(self):
        self.text = (FOLDER / 'SKILL.md').read_text()
        self.gate = (FOLDER / GATE).read_text()

    def test_it_is_supported_versioned_content_listed_for_the_owner_to_add(self):
        record = inspect_skill(FOLDER)
        self.assertEqual((record['status'], record['licence']), (['supported_as_is'], 'AGPL-3.0-only'))
        self.assertEqual(sorted(record['files']), ['SKILL.md', GATE, SEARCH, STOP], 'text only: no scripts Still would refuse')
        frontmatter, _body = parse_frontmatter(self.text)
        self.assertEqual(frontmatter['metadata']['version'], '31')
        listed = {row['name']: row for row in reference_skills()}
        # #1291: pinned to one exact commit and its content digest.
        self.assertRegex(listed[NAME]['address'], rf'^github\.com/{REPO}/tree/[0-9a-f]{{40}}/skills/{NAME}$')
        self.assertTrue(listed[NAME]['pinned'])
        self.assertIn(f'`{NAME}`', (ROOT / 'skills' / 'README.md').read_text())

    def test_its_usage_header_leaves_limits_to_the_owner_and_grants_nothing(self):
        _frontmatter, body = parse_frontmatter(self.text)
        header, cut = usage_header(body)
        self.assertFalse(cut, 'the whole usage header fits the header read')
        for phrase in ('Use this', 'Do not use it', "come from the owner's line or request, never from this skill",
                       'never an owner limit', 'It also grants nothing',
                       "owner's approval, or the owner's standing autonomy setting", 'never widens a budget'):
            self.assertIn(phrase, header)

    def test_it_carries_the_adopted_general_methods(self):
        # v8: relative-volume admission, exhaustion exit, one-bet limit, plan outcome classes, strength check.
        for phrase in ('**Candidates must be in play by relative volume, for every method.**', '**Exhaustion exit:**',
                       '**Do not double one bet.**', 'it never widens them', 'davdunc/davdunc-plugins, MIT'):
            self.assertIn(phrase, self.text)
        # v21 (#2057): settling plans and the strength check moved to the gate reference the run reads.
        for phrase in ('**Settle each entry plan by what the bars show.**', '**Check that stronger signals do better.**',
                       'record the order as unknown rather than guessing', 'aidalong/hk-intraday-trading, MIT-0'):
            self.assertIn(phrase, self.gate)
        self.assertIn('settle each entry plan and check signal strength as `references/backtest-gate.md` says', self.text)

    def test_an_entry_rule_the_owner_names_is_the_rule(self):
        # #1623, live 2026-12-07: an owner-named three-condition rule lost to this skill's own filters in every run.
        owner_rule = self.text.split('**An entry rule the owner names is the rule.**', 1)[1].split('## 2.', 1)[0]
        for phrase in ('apply exactly those conditions', 'become reference only',
                       'none of them may hold back an entry the owner\'s conditions allow',
                       'not for the owner\'s own rule', 'read again from the latest closed bars at each decision',
                       'unless the owner fixed the number', 'fill only that gap'):
            self.assertIn(phrase, owner_rule)
        # Execution hygiene and the owner's limits are not dropped by the owner's rule.
        for phrase in ("the owner's limits", 'closed bars only', "the owner's stop", 'the daily loss stop'):
            self.assertIn(phrase, owner_rule)
        self.assertIn('When the owner names an entry rule, use it (section 1) instead of this table.', self.text)
        self.assertIn('A rule you would bring in yourself from outside these methods', self.text)
        self.assertIn('**A report is not a condition.**', self.text)

    def test_a_way_of_executing_the_owner_names_replaces_the_execution_defaults(self):
        # #1772: an owner's "market order / chase / boldly" lost to the skill's limit-only and no-chase defaults.
        part = self.text.split('**A way of executing the owner names is the rule too.**', 1)[1].split('## 2.', 1)[0]
        for phrase in ('apply only when the owner says nothing about them', 'a market order', 'chasing',
                       'holding past the time exit', 'trading boldly or recklessly', "inside the owner's limits",
                       'do not ask again', 'never widens the budget, stop or daily loss stop'):
            self.assertIn(phrase, part)
        self.assertIn("read it from the owner's words", self.text)
        self.assertIn('unless the owner says to hold past it', self.text)

    def test_inside_an_exploration_budget_filters_set_the_size(self):
        # #1834 (v12): a live entry gate of 4-5 conditions left a line in cash for most decisions; a portfolio
        # method's exploration budget scales size instead, while the owner's limits and hard stops stay.
        part = self.text.split('**Filters set the size; they do not refuse.**', 1)[1].split('## 2.', 1)[0]
        for phrase in ('`portfolio-stewardship-method`', 'halves its size, down to the smallest lot', 'instead of standing aside',
                       "Only the owner's limits and caps, stale data, the spent budget",
                       'a cost of half the expected move or more stop a bet', 'Record every bet (section 11)'):
            self.assertIn(phrase, part)
        # Relative volume chooses candidates only, and cost is compared with the move, not the nearest resistance.
        self.assertIn('never add a volume multiple as an entry condition', self.text)
        self.assertIn('never with the distance to the nearest resistance', self.text)
        gate = self.text[self.text.index('## 9. Backtest gate'):self.text.index('## 10.')]
        self.assertIn('0 and 1 of 84 rules on two pairs over 248 sessions; local deterministic', gate)
        # The body stays inside the loader's limit, so a full load is never cut (skills.MAX_BODY_BYTES).
        _frontmatter, body = parse_frontmatter(self.text)
        self.assertLessEqual(len(body.encode()), MAX_BODY_BYTES)

    def test_exits_are_set_where_they_can_fill_in_the_session_left(self):
        # #1682: a take profit was placed mechanically in a thin after-market session with no fill basis.
        part = self.text.split('- **Exits come from the session that is trading.**', 1)[1].split('## 9.', 1)[0]
        for phrase in ('never the regular session\'s ATR', 'sqrt(bars left)', 'resting depth', 'Avellaneda and Stoikov',
                       'nearest reachable level that still clears the round-trip cost', 'session-end exit',
                       'there is no trade', 'the bars left and the depth seen', 'in one line', 'never moves a stop wider'):
            self.assertIn(phrase, part)

    def test_venue_sessions_come_from_their_operators_not_from_bars(self):
        # Live 2026-12-05: bars until 19:59 were read as one venue's after-hours session, which ends earlier.
        self.assertIn("**Venue sessions come from each venue's own operator, not from bars.**", self.text)
        self.assertIn('never infer a session', self.text)
        self.assertIn('say the bars cannot be told apart', self.text)

    def test_it_teaches_the_rules_the_live_runs_lacked(self):
        for phrase in ('**Act only on closed bars.**', '**Stale data stops the run.**', '**Hysteresis:**',
                       '**Persistence:**', '**Carry it forward:**', 'limit order', 'Never use a market order to enter',
                       'anchor + 1 × ATR(14)', '**Anchor the entry to the level the signal refers to.**', '**No upward re-pricing.**', 'never use a wider stop than the owner\'s',
                       '**Time exit:**', 'quantity = floor(risk per trade ÷ (entry price − stop price))',
                       "within the owner's budget", '**Daily loss stop:**', 'observe-only',
                       'The condition check only does what the plan states', '**Finish inside the run\'s time.**',
                       'Skipped signals matter', '**checkable expectation:**', '**settle by:**',
                       '**Full gate**', '**Data-limited mode**', 'a quarter of the normal risk per trade',
                       'with every owner limit unchanged', 'the rule is data-limited', '**Let history accumulate.**',
                       'the full gate applies', '**Recorded outcomes also decide.**', 'returns to observe-only',
                       'Data-limited mode lowers risk; it never widens'):
            self.assertIn(phrase, self.text)

    def test_a_schedule_without_a_condition_check_still_trades(self):
        """#2004: rounds looked for a check, found none and held a valid entry."""
        for phrase in ('**No condition check is not a reason to hold.**', 'This run sends the entry;',
                       'Enter when a later run comes before the time exit', 'the stop is judged at each run'):
            self.assertIn(phrase, self.text)

    def test_a_met_exit_is_sent_and_the_check_sends_the_stop_itself(self):
        """#2134: a print-only watch woke a run that sold later, and a broken entry reason was only noted."""
        exits = self.text[self.text.index('## 8. Exits'):self.text.index('## 9.')]
        for phrase in ('Record it with the entry as a price', '**A met exit is an order, not a note.**',
                       'while that session can still fill it', 'Do not leave it to the next session'):
            self.assertIn(phrase, exits)
        plan = self.text[self.text.index('## 10. Plan'):self.text.index('## 11.')]
        for phrase in ('**With a position open, the check sends the stop.**', 'Before you set, renew or replace a watch on a holding, read `references/stop-check.md`', 'set one at the fill'):
            self.assertIn(phrase, plan)
        self.assertNotIn('you may add a check for a faster stop', self.text)
        stop = (FOLDER / STOP).read_text()
        for phrase in ('do not send another', 'write the attempt to the state first', 'never more', 'Never send again on a guess',
                       'It gives nothing new', 'A proving run that orders is refused', '`calls`', '`expires`'):
            self.assertIn(phrase, ' '.join(stop.split()))

    def test_it_judges_the_day_and_keeps_one_method_learned_by_day_type(self):
        # #1342: replays loaded the skill yet improvised a different rule each run.
        for phrase in ('## 3. Judge the day before choosing a method', '**Use only what was public at the decision time.**',
                       '**Macro backdrop**', '**The initial range:**', '**High volatility:**', '**Unclear:**',
                       '## 4. Choose one method for the day, and keep it', '**Use this method; do not improvise another.**',
                       'A rule you would bring in yourself from outside these methods', 'is a rule change', '**Keep it for the session.**',
                       '**Switch only on a clear change,**', 'never a switch just because the method has lost',
                       '**Read what the line learned first.**', '`entrusted_line` with `action` `decide`',
                       '`settle_after`', '`lessons_applied`', '**Learn by day type and method.**',
                       'Do not write a lesson from one outcome', 'Say in passing which day judgment and method you used'):
            self.assertIn(phrase, self.text)
        # #1342 dev-day replays: a VWAP-tied limit and ceiling blocked every trend pullback.
        self.assertNotIn('lowest of the last close, VWAP and EMA(20)', self.text)
        self.assertNotIn('`subject`', self.text, 'the decide argument is about, not subject')
        self.assertLess(self.text.index('## 3. Judge the day'), self.text.index('## 6. Signals by method'))

    def test_it_lists_what_to_read_at_every_decision_and_checks_cost_per_instrument(self):
        # #1363: runs read different inputs each time and used an instrument whose cost matched the move.
        for phrase in ('**What to read at every decision.**', '**Always:**', '**For the regime (section 5):**',
                       '**When the broker streams them:**', '**Once before the session:**',
                       '**Cost check, per instrument, every time:**', 'do not use that instrument for a hold that short',
                       '**Do not lean on:**', 'say in the plan which ones you could not get'):
            self.assertIn(phrase, self.text)
        self.assertLess(self.text.index('**What to read at every decision.**'), self.text.index('## 3. Judge the day'))

    def test_every_decision_reads_the_tracked_index_future_beside_the_index(self):
        # #1374: live runs read the index only; the future was never read and nothing said so.
        regime = self.text[self.text.index('**For the regime (section 5):**'):self.text.index('**When the broker streams them:**')]
        for phrase in ("**and** that index's future", 'the nearest contract', 'say so in the plan', 'the basis',
                       'Do not treat them as a lead on the next bars'):
            self.assertIn(phrase, regime)
        self.assertNotIn('the index or index future', self.text)

    def test_an_opening_range_breakout_for_stocks_in_play_with_its_source_and_limits(self):
        # #1377: a steadily rising stock never pulled back to EMA(20), so the only method gave no entry.
        signals = self.text[self.text.index('## 6. Signals by method'):self.text.index('## 7. Entries')]
        for phrase in ('**Opening-range breakout (stocks in play only):**', 'SSRN 4729284', 'It has not been tested on any other exchange',
                       'first 5-minute bar', 'previous 14 sessions', '(relative volume) is at least 1', 'otherwise there is no trade',
                       'once per stock per day'):
            self.assertIn(phrase, signals)
        entries = self.text[self.text.index('## 7. Entries'):self.text.index('## 8. Exits')]
        self.assertIn('anchor + 0.1 × the 14-day daily ATR', entries)
        self.assertIn('do not enter that stock again that day', entries)
        exits = self.text[self.text.index('## 8. Exits'):self.text.index('## 9.')]
        for phrase in ('0.1 × the 14-day daily ATR from the fill', 'or the owner\'s stop if that is closer', 'no take profit',
                       'half the stop distance or more'):
            self.assertIn(phrase, exits)
        self.assertIn('| Any day, for an allowed stock that is in play (section 6) |', self.text)
        self.assertIn('Never use a market order to enter.', entries)

    def test_the_gate_pins_maintained_packages_that_fit_code_run(self):
        # #1348: code_run accepts only name==version, so every named package carries its version.
        for pin in ('backtesting==0.6.6', 'pandas-ta-classic==0.9.0', 'pandas==3.1.1', 'numpy==2.5.5'):
            self.assertIn(pin, self.text)
            self.assertIn(pin, self.gate)
        for text in (self.text, self.gate):
            self.assertIsNone(re.search(r'`(pandas|numpy)`', text), 'an unpinned package name is refused by code_run')
        self.assertIn('import pandas_ta_classic as ta', self.gate)
        self.assertIn('from backtesting import Backtest, Strategy', self.gate)
        for rejected in ('vectorbt', 'backtrader', 'import pandas_ta\n'):
            self.assertNotIn(rejected, self.text + self.gate)

    def test_it_names_no_site_provider_or_owner_figure_and_no_core_module_names_it(self):
        both = (self.text + self.gate + (FOLDER / STOP).read_text()).lower()
        tokens = re.compile(r'(?<![a-z0-9])(' + '|'.join(map(re.escape, SITE_TOKENS)) + r')')
        self.assertIsNone(tokens.search(both))
        for token in (t for t in CATEGORY_TOKENS if t.isascii()):
            self.assertIsNone(re.search(rf'(?<![a-z0-9]){token}', both), token)
        self.assertIsNone(re.search(r'\d+(\.\d+)?\s?%', self.text), 'no stop, loss or fee is stated as a fixed percentage')
        self.assertIsNone(re.search(r'\d[\d,]*\s?(krw|won|usd|원)', both), 'no budget amount is hard-coded')
        for module in SRC.rglob('*.py'):
            self.assertNotIn(NAME, module.read_text(), f'{module.name} names the {NAME} skill')


    def test_it_finds_gates_and_adopts_sourced_methods_and_records_regime_method_signal(self):
        """#2057 (v18): given only a goal and limits, the line never looked for a method beyond the table, a
        seen signal was held for an unconfirmed fee or a missed chase, and rounds recorded no comparable
        regime, method and signal."""
        choose = self.text[self.text.index('## 4. Choose one method'):self.text.index('## 5.')]
        for phrase in ('**Find sourced methods**', '`references/method-search.md`', '`skill_resource`', '`skill_save`',
                       'a method adopted for the line replaces its row for that day type', '"no verified method yet" is never a reason for cash'):
            self.assertIn(phrase, choose)
        self.assertIn('**A schedule you write states when and what to check, never a hold.**', self.text)
        self.assertIn('asks for the section 11 form as its first record', self.text)
        entries = self.text[self.text.index('## 7. Entries'):self.text.index('## 8.')]
        for phrase in ('**A signal places its order in the run that sees it.**', 'record which',
                       "A fee the account does not show is no reason to hold", 'the limit is the current ask, once'):
            self.assertIn(phrase, entries)
        first = self.text[self.text.index('## 1. The owner'):self.text.index('## 2.')]
        self.assertIn("**Every run's first record** (section 11)", first)
        self.assertIn('a setup, close-out or check run too', first)
        self.assertIn('before any report or change of terms', first)
        record = self.text[self.text.index('## 11. Record each decision'):self.text.index('## 12.')]
        for phrase in ('`regime: <day type> → method: <method> | signal: yes`', '`| signal: no`',
                       'Every run, a check-woken one too, makes this its first decision', '`stand aside`'):
            self.assertIn(phrase, record)
        search = (FOLDER / SEARCH).read_text()
        for phrase in ('## When to search', '**Search across everything the owner allows, not one fund.**', 'individual stocks that are in play by relative volume', '**Where the search runs.**', 'call `schedule_preparation` once for a one-off run', 'Never put the search or the line\'s overall goal into the recurring rounds', '**Pick candidates per day type, best evidence first.**', 'If none passes, that is a finished search', 'Use only what was public at the decision time', 
                       'Run the gate (section 9) on each', '**Gather history first.**', 'at least 20 sessions', '**Find the real fee first.**', 'published fee schedule', '**The gate decides, not the index.**', '**Too little history is data-limited mode, not a rejection.**', '**This procedure is yours, not the owner\'s.**', 'not a filter on each method', 'Never adopt a method because its source is famous',
                       'with `skill_save`', 'Do not paste the source', '| adopted from <source>',
                       '`skill_load` (`owner/<name>`)', '**Carry the rules with it.**', 'A test you run again during the session does not move it to observe-only', 'returns to observe-only',
                       "never widens the owner's budget", 'never replaces an entry rule the owner named'):
            self.assertIn(phrase, search)


class IntradayMethodLifecycle(unittest.TestCase):
    """Listed, loadable only through the model's own ``skill_load``, and off or gone when the owner says so."""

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
        self.assertIn(SKILL, binding.entries)
        self.assertIn(SKILL, binding.catalogue_text())
        self.assertEqual(binding.loaded, {}, 'nothing is loaded until the model asks')
        caps = self.caps()
        loaded = caps.execute('skill_load', {'skill': SKILL})
        self.assertIn('## 7. Entries: limit orders, no chasing by default', loaded['instructions'])
        resource = caps.execute('skill_resource', {'skill': SKILL, 'path': GATE})
        self.assertIn('class Pullback(Strategy)', str(resource))

    def test_disabling_it_removes_it_from_the_catalogue_and_refuses_its_load(self):
        caps = self.caps()
        PluginRegistry(self.store.root).set_enabled(NAME, False)
        self.assertNotIn(SKILL, self.library.binding().entries)
        self.assertNotIn(SKILL, [entry['skill'] for entry in self.library.loadable()])
        with self.assertRaises(ToolError) as raised:
            caps.execute('skill_load', {'skill': SKILL})
        self.assertIn(raised.exception.code, {'skill_revoked', 'skill_unavailable'})

    def test_the_owner_can_remove_it_on_its_own(self):
        self.library.remove(NAME)
        self.assertEqual(self.library.installed(), [])
        self.assertNotIn(SKILL, self.library.binding().entries)
        self.assertNotIn(SKILL, [row['skill'] for row in self.library.summary()])


if __name__ == '__main__':
    unittest.main()


class ProposalProtocolReference(unittest.TestCase):
    """#1913: the proposal protocol this skill points to exists where it points."""

    def test_the_pointed_section_of_the_stewardship_skill_holds_the_proposal_protocol(self):
        _frontmatter, body = parse_frontmatter((FOLDER / 'SKILL.md').read_text())
        pointer = re.search(r'`(portfolio-stewardship-method)` section (\d+)', body)
        self.assertIsNotNone(pointer, 'the intraday skill points to where proposals are explained')
        _target_frontmatter, target = parse_frontmatter((ROOT / 'skills' / pointer.group(1) / 'SKILL.md').read_text())
        section = re.search(rf'^## {pointer.group(2)}\. .*?(?=^## |\Z)', target, re.S | re.M)
        self.assertIsNotNone(section)
        self.assertIn('**Proposing or changing terms.**', section.group(0))
