"""#1760: Still's own authority judgments spend their own counter; the outcome judgment sees Still's record.

On 2026-12-09 a Work spent 18 of its 24 model turns on scheduling-authority judgments and stopped after one
worker attempt.  The judgments Still asks while serving a tool call (who asked for a scheduled row, whether a
line change follows the owner's words, a settings request) now spend a bounded counter of their own in the
same ledger row, as #1418's reaction judgments do.  An exhausted counter leaves the judgment unavailable,
which every reader treats as no.  The outcome judgment also reads Still's own record of the state changes
the Work made (rows set up with their acceptance and root, day rules saved, line versions written).

Evidence class: model-free unit tests with the real QuickStore, AgentService, WorkLedger, preparations and
routed decision engine, FixtureDecisionEngine scripts and a fake clock.
"""
import json
import tempfile
import unittest
from types import SimpleNamespace

from personal_agent import entrusted_lines as el
from personal_agent import preparations as prep
from personal_agent.agent_runtime import (RECORDED_CHANGES_CHARS, WORK_HOST_JUDGMENT_TURNS, WORK_LEDGER_KEY,
                                          WORK_MODEL_TURNS, ToolError, WorkBudget, WorkLedger, goal_judgment,
                                          work_recorded_changes_text)
from personal_agent.conversation_handoff import ConversationJudgments
from personal_agent.decision import (BinaryDecision, FixtureDecisionEngine, OUTCOME_DECIDED, RoutedDecisionEngine,
                                     fixture_confidence)
from personal_agent.orchestrator import Orchestration
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore

GOAL_TEXT = 'Read material ZQX-GOAL-MARKER and prepare a summary'
RULE_TEXT = 'ZQX-RULE-MARKER sell above the open'


class Recording(FixtureDecisionEngine):
    """A provider that answers every binary judgment with ``answer`` and records each context it saw."""

    def __init__(self, answer=True):
        super().__init__(judge=lambda context, proposition:
                         None if answer is None else BinaryDecision(OUTCOME_DECIDED, answer, fixture_confidence()))
        self.contexts = []

    def judge(self, context, proposition):
        self.contexts.append(context)
        return super().judge(context, proposition)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(tmp.name)
        self.service = AgentService(self.store)
        self.now = 1_800_000_000.0
        self.service.preparations.clock = lambda: self.now
        self.service.context_observations.clock = lambda: self.now
        self.use(Recording())

    def use(self, engine):
        self.fixture = engine
        # The real routed admission (the Work's budget), only the provider replaced.
        self.service.use_decision_engine(RoutedDecisionEngine(
            lambda: self.fixture, budget=self.service.current_decision_budget))

    def work(self, key):
        ident = self.store.enqueue('Prepare reading summaries for the coming days', key, owner_typed=True)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (ident,))
        return self.store.job(ident), self.service.work_budget(ident)

    def schedule(self, job, budget, number=0, goal=GOAL_TEXT):
        with self.service.work_decision_scope(job['id'], budget):
            return self.service.preparation_scheduler(job, job['message'])({
                'offer': f'읽을거리 요약 {number}', 'kind': 'prepare', 'goal': f'{goal} #{number}',
                'due': f'2027-02-{1 + number:02d}T12:00:00+00:00', 'timezone': 'UTC', 'delivery': 'when_needed'})


class HostCounterTests(Base):
    def test_many_rows_keep_the_worker_turns(self):
        """A Work that sets up more rows than the 2026-12-09 Work keeps every work turn for plans and workers."""
        job, budget = self.work('many')
        rows = 20
        for number in range(rows):
            result = self.schedule(job, budget, number)
            self.assertEqual(result['accepted_by'], prep.ACCEPTED_OWNER_REQUEST, result)
        asked = [context.purpose for context in self.fixture.contexts]
        self.assertGreaterEqual(len(asked), rows, 'every row was judged')
        self.assertTrue(all(context.host for context in self.fixture.contexts))
        self.assertEqual(budget.turns_used, 0)
        self.assertEqual(budget.ledger.used('turns'), 0)
        self.assertEqual(budget.host_judgments_used, len(asked))
        self.assertEqual(budget.ledger.used('host_judgments'), len(asked))
        self.assertEqual(budget.left()['turns'], WORK_MODEL_TURNS - 1)
        # The outcome judgment still has its reserved turn and the work turns are whole.
        for _ in range(WORK_MODEL_TURNS):
            budget.spend_turn(reserve=True)

    def test_exhausted_counter_fails_closed_like_an_unavailable_judgment(self):
        """At the bound the judgment is not asked: the row is saved exactly as with an unavailable engine."""
        job, budget = self.work('exhausted')
        for _ in range(WORK_HOST_JUDGMENT_TURNS):
            budget.spend_host_judgment()
        refused = self.schedule(job, budget)
        self.assertEqual(self.fixture.asked, [], 'no provider dispatch past the bound')
        self.assertTrue(self.fixture.contexts)
        self.assertEqual({context.refused for context in self.fixture.contexts}, {'host_judgment_budget'})
        self.assertEqual(budget.ledger.used('host_judgments'), WORK_HOST_JUDGMENT_TURNS)
        self.assertEqual(budget.turns_used, 0, 'an exhausted host counter never falls back to the work turns')
        self.assertNotEqual(refused['accepted_by'], prep.ACCEPTED_OWNER_REQUEST)

        # The same schedule on an engine that cannot answer gives the same, unasked row.
        self.use(Recording(answer=None))
        other, other_budget = self.work('unavailable')
        unavailable = self.schedule(other, other_budget)
        self.assertEqual(refused['accepted_by'], unavailable['accepted_by'])
        row, same = (self.service.preparations.get(refused['preparation_id']),
                     self.service.preparations.get(unavailable['preparation_id']))
        self.assertEqual(prep.has_owner_root(row), prep.has_owner_root(same))
        self.assertEqual(row['standing_end'], same['standing_end'])

        # A host judgment refusal is not a Work budget stop.
        from personal_agent.agent_runtime import BUDGET_CODES
        self.assertNotIn('host_judgment_budget', BUDGET_CODES)

    def test_without_a_ledger_the_counter_is_still_bounded(self):
        budget = WorkBudget()
        for _ in range(WORK_HOST_JUDGMENT_TURNS):
            budget.spend_host_judgment()
        with self.assertRaises(ToolError) as caught:
            budget.spend_host_judgment()
        self.assertEqual(caught.exception.code, 'host_judgment_budget')
        self.assertEqual(budget.turns_used, 0)

    def test_stop_and_deadline_still_refuse_a_host_judgment(self):
        clock = [0.0]
        budget = WorkBudget(seconds=10, clock=lambda: clock[0])
        clock[0] = 10.0
        with self.assertRaises(ToolError) as caught:
            budget.spend_host_judgment()
        self.assertEqual(caught.exception.code, 'deadline_exceeded')
        stopped = WorkBudget(stop=lambda: True)
        with self.assertRaises(ToolError) as caught:
            stopped.spend_host_judgment()
        self.assertEqual(caught.exception.code, 'stopped')

    def test_other_judgments_keep_spending_the_work_turns(self):
        """Only contexts marked as Still's own judgments move; any other judgment spends a work turn as before."""
        from personal_agent.decision import DecisionContext
        job, budget = self.work('other')
        engine = self.service.decision_engine
        with self.service.work_decision_scope(job['id'], budget):
            engine.judge(DecisionContext('watch-notification', {'x': 'y'}), 'p')
            engine.judge(DecisionContext('explicit-line-change', {'x': 'y'}, host=True), 'p')
        self.assertEqual(budget.turns_used, 1)
        self.assertEqual(budget.host_judgments_used, 1)


class LegacyLedgerTests(Base):
    def rewrite(self, job, change):
        key = f"{WORK_LEDGER_KEY}:{job['id']}"
        with self.store.db() as db:
            row = json.loads(db.execute('SELECT value FROM config WHERE key=?', (key,)).fetchone()[0])
            change(row)
            db.execute('UPDATE config SET value=? WHERE key=?', (json.dumps(row), key))

    def test_a_row_written_before_the_counter_loads(self):
        job, budget = self.work('legacy')
        budget.spend_turn()
        self.rewrite(job, lambda row: (row.pop('host_judgments'), row.pop('presentation')))
        counts = budget.ledger.counts()
        self.assertEqual((counts['turns'], counts['host_judgments'], counts['presentation']), (1, 0, 0))
        budget.spend_host_judgment()
        self.assertEqual(budget.ledger.used('host_judgments'), 1)
        self.assertEqual(budget.ledger.used('turns'), 1)

    def test_a_corrupt_counter_refuses_closed(self):
        job, budget = self.work('corrupt')
        self.rewrite(job, lambda row: row.update(host_judgments=-1))
        self.assertIsNone(budget.ledger.counts())
        with self.assertRaises(ToolError) as caught:
            budget.spend_host_judgment()
        self.assertEqual(caught.exception.code, 'budget_unavailable')

    def test_request_migration_adds_the_counter(self):
        row = {'attempts': 1, 'turns': 2, 'nudges': 0, 'presentation': 0, 'host_judgments': 3,
               'deadline': 1.0, 'active': True, 'epoch': 0}
        self.assertEqual(WorkLedger._validate(dict(row))['host_judgments'], 3)
        self.assertEqual(WorkLedger._validate({'attempts': 0, 'deadline': 1.0})['host_judgments'], 0)


class RecordedChangesTests(Base):
    def set_up(self):
        job, budget = self.work('recorded')
        first = self.schedule(job, budget, 1)
        second = self.schedule(job, budget, 2)
        with self.store.db() as db:
            for day in ('2027-01-10', '2027-01-10', '2027-01-11'):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job['id'], el.DAY_RULE_EVENT, 'succeeded',
                            json.dumps({'line_id': 'line-7', 'day': day, 'rule': {'text': RULE_TEXT}}), self.now))
            # Another Work's rule is not this Work's record.
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       ('another-work', el.DAY_RULE_EVENT, 'succeeded',
                        json.dumps({'line_id': 'line-9', 'day': '2027-01-10', 'rule': {'text': RULE_TEXT}}), self.now))
        return job, first, second

    def test_record_lists_rows_roots_and_day_rules_without_text(self):
        job, first, second = self.set_up()
        text = self.service.work_recorded_changes(job)
        record = json.loads(text)
        rows = record['rows_set_up']
        self.assertEqual(rows['count'], 2)
        self.assertEqual([row['id'] for row in rows['rows']], [first['preparation_id'], second['preparation_id']])
        stored = [self.service.preparations.get(row['id']) for row in rows['rows']]
        self.assertEqual([row['accepted_by'] for row in rows['rows']], [row['accepted_by'] for row in stored])
        self.assertEqual([row['owner_root'] for row in rows['rows']], [prep.has_owner_root(row) for row in stored])
        self.assertEqual(rows['with_owner_root'], sum(prep.has_owner_root(row) for row in stored))
        self.assertEqual(record['day_rules_saved'], [{'line': 'line-7', 'day': '2027-01-10', 'count': 2},
                                                     {'line': 'line-7', 'day': '2027-01-11', 'count': 1}])
        for marker in ('ZQX-GOAL-MARKER', 'ZQX-RULE-MARKER', 'line-9', job['message']):
            self.assertNotIn(marker, text)

    def test_nothing_recorded_gives_no_fact(self):
        job, _budget = self.work('empty')
        self.assertEqual(self.service.work_recorded_changes(job), '')

    def test_a_long_record_stays_whole_json(self):
        job, budget = self.work('long')
        with self.store.db() as db:
            for number in range(400):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job['id'], el.DAY_RULE_EVENT, 'succeeded',
                            json.dumps({'line_id': f'line-{number:04d}-' + 'x' * 200, 'day': '2027-01-10',
                                        'rule': {'text': RULE_TEXT}}), self.now))
        text = self.service.work_recorded_changes(job)
        self.assertLessEqual(len(text), RECORDED_CHANGES_CHARS)
        self.assertEqual(json.loads(text), {'day_rules_saved': {'count': 16}})

    def test_the_outcome_judgment_reads_the_record(self):
        """Both routes hand the same record to the one outcome judgment, as its own fact."""
        job, _first, _second = self.set_up()
        text = self.service.work_recorded_changes(job)
        seen = []
        engine = FixtureDecisionEngine(judge=lambda context, proposition:
                                       seen.append(context) or BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence()))
        judgments = ConversationJudgments(engine)
        judged = judgments.goal_reached('Prepare reading summaries', 'none', recorded_changes=text)
        self.assertEqual(judged.outcome, 'yes')
        self.assertEqual(seen[-1].facts['recorded_changes'], text)
        self.assertFalse(seen[-1].too_large(), 'the record widens the bound instead of being cut')
        judgments.goal_reached('Prepare reading summaries', 'none')
        self.assertNotIn('recorded_changes', seen[-1].facts)

        # Direct route: the Work's bound reader reaches ``goal_judgment``.
        captured = {}

        class Judgments:
            def goal_reached(self, *args, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(outcome='yes', value=None, note=None, retry_warranted=None)

        capabilities = SimpleNamespace(work_recorded_changes=lambda: self.service.work_recorded_changes(job))
        goal_judgment(Judgments(), 'Prepare reading summaries', {'summary': 'Set up.', 'evidence_refs': []}, {}, [],
                      recorded_changes=work_recorded_changes_text(capabilities))
        self.assertEqual(captured['recorded_changes'], text)
        self.assertEqual(work_recorded_changes_text(SimpleNamespace()), '')
        self.assertEqual(work_recorded_changes_text(SimpleNamespace(work_recorded_changes=lambda: 1 / 0)), '')

        # Orchestrated route: the reader the service passes is read at each outcome judgment.
        orchestration = Orchestration.__new__(Orchestration)
        orchestration.recorded_changes = lambda: self.service.work_recorded_changes(job)
        self.assertEqual(orchestration._recorded_changes_text(), text)
        orchestration.recorded_changes = None
        self.assertEqual(orchestration._recorded_changes_text(), '')


if __name__ == '__main__':
    unittest.main()
