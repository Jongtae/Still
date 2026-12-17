"""#1830 (STEWARD-PACE-01): a line run finishes within its owner-stated pace.

Evidence class: local deterministic, model-free, as ``test_line_pieces_938``: the real QuickStore,
``AgentService``, ``Preparations``, the claim and ``Orchestration.validate`` run unchanged over a
scripted compatible-API model and a fake clock.  No live model, Telegram, provider or account is
contacted, and no latency claim is made from these tests.
"""
import json
import time
from types import SimpleNamespace
from unittest import mock

from personal_agent import entrusted_lines as el
from personal_agent import line_pace
from personal_agent import preparations as prep
from personal_agent.agent_runtime import SKILLS_HEADING, ToolError
from personal_agent.orchestrator import Catalogue, Orchestration

from test_line_pieces_938 import _PieceCase
from test_orchestrator import plan

SKILL = 'owner/method'


class _PaceCase(_PieceCase):
    def set_pace(self, **pace):
        """The owner's own typed message sets the line's pace through ``entrusted_line``."""
        args = {'action': 'pace', 'line': self.line_id, **{'pace_' + key: value for key, value in pace.items()}}
        return self.line_call('이 일은 빠른 모델로 2분 안에 끝내 줘', **args)

    def finished_run(self, row, slot, *, version=None, loads=(), settings=(), extra=None):
        """A delivered earlier run of ``row`` that read the brief and loaded ``loads`` (skill, digest)."""
        work = self.store.enqueue(row['goal_text'], prep.request_key(row['id'], slot))
        version = version if version is not None else self.service.lines.current(self.line_id)['version']
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response='done',delivery='none' WHERE id=?", (work,))
            events = [(el.READ_EVENT, {'evidence': {'line_id': self.line_id, 'version': version}})]
            events += [('skill_load', {'evidence': {'skill': skill, 'digest': digest, **(extra or {})}})
                       for skill, digest in loads]
            events += [('settings_read', {'evidence': {'category': category, 'settings': []}}) for category in settings]
            for tool, detail in events:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (work, tool, 'succeeded', json.dumps(detail), self.now))
        return work

    def installed(self, digest):
        return mock.patch.object(self.service, 'skill_binding',
                                 return_value=SimpleNamespace(entries={SKILL: {'skill': SKILL, 'digest': digest}}))

    def routine(self):
        """A repeating work row of the line, an earlier finished run of it, and its current run."""
        row = self.line_row(recurrence='daily')
        self.finished_run(row, row['due_at'] - 600, loads=[(SKILL, 'd1')], settings=['connections'])
        time.sleep(0.002)
        return row, self.running(row)


class PaceIsSetOnlyByTheOwner(_PaceCase):
    def test_the_owners_typed_message_sets_and_clears_a_pace(self):
        result = self.set_pace(model='fast-model', effort='low', seconds='120')
        self.assertEqual(result['pace'], {'model': 'fast-model', 'effort': 'low', 'seconds': 120})
        stored = line_pace.pace_of(self.store, self.line_id)
        self.assertEqual({key: stored[key] for key in line_pace.FIELDS}, result['pace'])
        self.assertTrue(stored['set_in'])
        self.set_pace(model='', effort='', seconds='')
        self.assertIsNone(line_pace.pace_of(self.store, self.line_id))

    def test_an_invalid_pace_is_refused_and_nothing_is_stored(self):
        for pace in ({'seconds': '5'}, {'seconds': '9000'}, {'effort': 'fastest'}, {'model': 'bad model;rm'}):
            with self.subTest(pace=pace):
                self.set_pace(**pace)
                self.assertIsNone(line_pace.pace_of(self.store, self.line_id))

    def test_a_scheduled_run_cannot_set_change_or_clear_a_pace(self):
        self.set_pace(model='fast-model', seconds='120')
        job = self.running(self.line_row(recurrence='daily'))
        handle = self.service.preparations_service.line_handler(job)
        for pace in ({'pace_model': 'other-model'}, {'pace_model': '', 'pace_effort': '', 'pace_seconds': ''}):
            with self.subTest(pace=pace), self.assertRaises(ToolError) as refused:
                handle({'action': 'pace', 'line': self.line_id, **pace})
            self.assertEqual(refused.exception.code, 'unattended_run')
        self.assertEqual(line_pace.pace_of(self.store, self.line_id)['model'], 'fast-model')

    def test_a_pace_holds_no_authority_field(self):
        """A pace names a model, an effort and a time budget; any other key is dropped when it is read."""
        self.store.put(line_pace.CONFIG_KEY, {self.line_id: {'model': 'm', 'grant': 'payment', 'amount': 10}})
        self.assertEqual(set(line_pace.pace_of(self.store, self.line_id)), {*line_pace.FIELDS, 'set_in', 'set_at'})


class PaceIsHonoured(_PaceCase):
    def test_a_routine_run_with_an_unchanged_method_runs_on_the_pace_and_its_time_budget(self):
        row, job = self.routine()
        self.assertIsNone(self.service.preparations_service.line_pace_for(job), 'no pace set yet')
        self.set_pace(model='fast-model', effort='low', seconds='120')
        with self.installed('d1'):
            pace = self.service.preparations_service.line_pace_for(job)
            self.assertEqual((pace['model'], pace['effort'], pace['seconds']), ('fast-model', 'low', 120))
            budget = self.service.work_budget(job['id'])
            self.assertLessEqual(budget.deadline - time.monotonic(), 120)

    def test_a_deep_run_plans_as_before(self):
        """No pace for the first run, after the rules changed, after a day rule or a newer method version."""
        self.set_pace(model='fast-model', seconds='120')
        first = self.running(self.line_row(recurrence='daily', goal='first'))
        self.assertIsNone(self.service.preparations_service.line_pace_for(first), 'no earlier finished run')
        row, job = self.routine()
        with self.installed('d2'):
            self.assertIsNone(self.service.preparations_service.line_pace_for(job), 'a newer method version')
        with self.installed('d1'):
            self.assertIsNotNone(self.service.preparations_service.line_pace_for(job))
            with self.store.db() as db:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           ('owner-work', el.DAY_RULE_EVENT, 'succeeded',
                            json.dumps({'line_id': self.line_id, 'day': '2026-12-12', 'rule': {'text': 't'}}), self.now))
            self.assertIsNone(self.service.preparations_service.line_pace_for(job), 'a day rule since')
            self.assertEqual(self.service.preparations_service.line_carry(job, row)['changes'], [line_pace.CHANGE_DAY_RULE])

    def test_a_rule_change_makes_a_deep_run_and_an_open_matters_change_does_not(self):
        self.set_pace(model='fast-model', seconds='120')
        row, job = self.routine()
        brief = self.service.lines.current(self.line_id)
        self.service.lines.write(self.line_id, 'run', brief['version'], 'revised',
                                 lambda value: {**value, 'open_matters': '내일 다시 볼 것'})
        with self.installed('d1'):
            self.assertIsNotNone(self.service.preparations_service.line_pace_for(job), 'the plan, not the method')
            brief = self.service.lines.current(self.line_id)
            self.service.lines.write(self.line_id, 'owner-work', brief['version'], 'rule',
                                     lambda value: {**value, 'rules': [{'text': '새 규칙', 'from': 'owner-work'}]})
            self.assertIsNone(self.service.preparations_service.line_pace_for(job))
            self.assertIn(line_pace.CHANGE_RULES, self.service.preparations_service.line_carry(job, row)['changes'])

    def test_the_line_account_is_never_paced(self):
        self.set_pace(model='fast-model', seconds='120')
        account = self.line_row(recurrence='daily', origin=prep.ORIGIN_LINE_ACCOUNT, accepted_by=prep.ACCEPTED_LINE_PIECE)
        self.finished_run(account, account['due_at'] - 600)
        self.assertIsNone(self.service.preparations_service.line_pace_for(self.running(account)))


class TheOrchestratorAppliesThePace(_PaceCase):
    @staticmethod
    def catalogue():
        def worker(worker_id, models, efforts=None):
            return {'id': worker_id, 'kind': 'api', 'name': worker_id.upper(), 'destination': '', 'default': worker_id == 'a',
                    'available': True, 'reason': '', 'native_search': False, 'browser': False, 'cost': 'c',
                    'latency': 'l', 'default_model': models[0], 'models': list(models), 'model_tiers': {},
                    'model_efforts': efforts or {}, 'tools': []}
        return Catalogue([worker('a', ['big', 'small'], {'small': ['low', 'high']}), worker('b', ['other'])], {}, 'a')

    def paced(self, pace, data):
        catalogue = self.catalogue()
        orchestration = Orchestration(None, catalogue, request='r')
        orchestration.pace = pace
        # Every runnable worker, as the validation tests do; which the plan is offered is #1431's.
        attempt, why = orchestration.validate(data, [row for row in catalogue.workers if row['available']], 1)
        self.assertEqual(why, '')
        return attempt, orchestration.pace_applied

    def test_the_pace_model_and_effort_replace_the_plans(self):
        attempt, applied = self.paced({'model': 'small', 'effort': 'low'}, plan('a', 'g', model='big', effort='high'))
        self.assertEqual((attempt.worker, attempt.model, attempt.effort), ('a', 'small', 'low'))
        self.assertEqual(applied, {'model': 'small', 'effort': 'low'})

    def test_the_attempt_moves_to_a_worker_that_offers_the_pace_model(self):
        attempt, _ = self.paced({'model': 'other'}, plan('a', 'g', model='big'))
        self.assertEqual((attempt.worker, attempt.model), ('b', 'other'))

    def test_a_model_no_worker_offers_leaves_the_plans_choice(self):
        attempt, applied = self.paced({'model': 'missing'}, plan('a', 'g', model='big'))
        self.assertEqual((attempt.worker, attempt.model), ('a', 'big'))
        self.assertEqual(applied, {'model_unavailable': 'missing'})

    def test_an_effort_the_model_does_not_declare_runs_at_its_default(self):
        attempt, _ = self.paced({'model': 'big', 'effort': 'low'}, plan('a', 'g', model='small'))
        self.assertEqual((attempt.model, attempt.effort), ('big', ''))

    def test_without_a_pace_the_plan_is_unchanged(self):
        attempt, applied = self.paced(None, plan('a', 'g', model='big'))
        self.assertEqual((attempt.model, applied), ('big', None))


class CarriedForwardWithoutInjection(_PaceCase):
    def test_a_routine_run_is_told_what_its_earlier_run_loaded_and_read_as_facts(self):
        row = self.line_row(recurrence='daily')
        self.finished_run(row, row['due_at'] - 600, loads=[(SKILL, 'd1')], settings=['connections'],
                          extra={'instructions': 'METHOD-BODY-TEXT'})
        time.sleep(0.002)
        job = self.running(row)
        with self.installed('d1'):
            text = self.service.preparations_service.line_run_input(job, row)
        self.assertIn(SKILL + ': loaded with skill_load in that run; the same version is still installed', text)
        # #2042: the run does not have that text, so it is told to load what it acts with, never that it need not.
        self.assertIn('load it again before you decide, act or record with it', text)
        self.assertNotIn('need not', text)
        self.assertIn('settings_read: connections', text)
        self.assertNotIn('METHOD-BODY-TEXT', text, 'only ids and versions are carried, never a method text')
        self.assertNotIn('method changed since', text)

    def test_a_newer_method_version_makes_a_deep_run_that_is_told_what_changed(self):
        row, job = self.routine()
        with self.installed('d2'):
            text = self.service.preparations_service.line_run_input(job, row)
        self.assertIn(line_pace.CHANGE_METHOD_VERSION, text)
        self.assertNotIn('the same version is still installed', text)

    def test_no_code_path_loads_a_skill_for_the_run(self):
        """The carried note reads only Still's event records; the skill library's text is never read."""
        row, job = self.routine()
        library = mock.Mock()
        library.read.side_effect = AssertionError('a skill text was read by code')
        binding = SimpleNamespace(entries={SKILL: {'skill': SKILL, 'digest': 'd1'}}, library=library)
        with mock.patch.object(self.service, 'skill_binding', return_value=binding):
            self.service.preparations_service.line_run_input(job, row)
        library.read.assert_not_called()
        with self.store.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool='skill_load'", (job['id'],)).fetchone())
        self.assertIn('skill_load', SKILLS_HEADING, 'skill_load stays offered; the model decides')

    def test_the_paced_run_is_told_its_time_budget(self):
        self.set_pace(seconds='120')
        row, job = self.routine()
        with self.installed('d1'):
            self.assertIn(line_pace.PACE_NOTE.format(seconds=120), self.service.preparations_service.line_run_input(job, row))


class QueueIsolation(_PaceCase):
    def setUp(self):
        super().setUp()
        self.service.work_lanes = 3

    def piece(self, goal):
        return self.service.preparations.create(
            kind='prepare', goal=goal, due_at=self.now + 600, timezone='Asia/Seoul', recurrence=None, channel='web',
            created_from='run', state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_LINE_PIECE_OWNER,
            origin=prep.ORIGIN_LINE_PIECE, line_id=self.line_id, piece_of=f'preparation:{goal}:1')

    def test_a_line_run_is_claimed_before_older_unrelated_background_work(self):
        unrelated = self.store.enqueue('scheduled check', 'api-1')
        line_run = self.piece_run(self.piece('next'))
        self.assertEqual(self.service._claim_queued_work()['id'], line_run['id'])
        self.assertEqual(self.service._claim_queued_work()['id'], unrelated)

    def test_a_paced_line_keeps_a_background_lane_from_unrelated_work(self):
        first = self.store.enqueue('scheduled one', 'api-1')
        second = self.store.enqueue('scheduled two', 'api-2')
        self.assertEqual(self.service._claim_queued_work()['id'], first)
        self.set_pace(seconds='120')
        self.assertIs(self.service._claim_queued_work(), False, 'the last background lane waits for line runs')
        line_run = self.piece_run(self.piece('next'))
        self.assertEqual(self.service._claim_queued_work()['id'], line_run['id'])
        self.set_pace(model='', effort='', seconds='')
        self.service.work_lanes = 4
        self.assertEqual(self.service._claim_queued_work()['id'], second)

    def test_a_piece_due_while_only_its_parent_runs_waits_for_it(self):
        parent = self.running(self.line_row(recurrence='daily'))
        piece = self.service.preparations.get(self.schedule(parent)['preparation_id'])
        waiting = self.piece_run(piece)
        with self.store.db() as db:
            self.assertIsNone(prep.Preparations.run_refusal(db, waiting['id'], self.now), 'the chain never breaks')

    def test_a_piece_due_while_a_later_round_runs_is_skipped(self):
        parent = self.running(self.line_row(recurrence='daily'))
        piece = self.service.preparations.get(self.schedule(parent)['preparation_id'])
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (parent['id'],))
        # A later round of the line (another repeating row) started after the parent and is running.
        self.running(self.line_row(recurrence='daily', goal='round'))
        covered = self.piece_run(piece)
        with self.store.db() as db:
            self.assertEqual(prep.Preparations.run_refusal(db, covered['id'], self.now), prep.LINE_RUN_COVERED)
            self.service.preparations.refuse_run(db, covered['id'], self.now, prep.LINE_RUN_COVERED)
        skipped = self.store.job(covered['id'])
        self.assertEqual(skipped['status'], 'failed')
        self.assertIn('이미 진행 중', skipped['owner_cause'])
        self.assertEqual(self.service.preparations.get(piece['id'])['state'], prep.STATE_EXPIRED)

    def test_a_run_the_line_account_or_a_one_time_row_runs_never_covers_a_piece(self):
        root = self.line_row(recurrence='daily')
        parent = self.running(root)
        piece = self.service.preparations.get(self.schedule(parent)['preparation_id'])
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (parent['id'],))
        self.running(self.line_row(recurrence='daily', origin=prep.ORIGIN_LINE_ACCOUNT, accepted_by=prep.ACCEPTED_LINE_PIECE))
        self.running(self.line_row(goal='20:00 stop'))
        job = self.piece_run(piece)
        with self.store.db() as db:
            self.assertIsNone(prep.Preparations.run_refusal(db, job['id'], self.now))


class AQueuedRunIsNotARunningOne(_PaceCase):
    def test_a_run_reads_that_the_lines_next_run_has_not_started_1984(self):
        """#1984: the line's other row is due while this one runs; the list must not say it is already running."""
        from personal_agent.messages import msg
        current = self.running(self.line_row(recurrence='daily'))
        due = self.line_row(goal='sell what is left')
        work = self.store.enqueue(due['goal_text'], prep.request_key(due['id'], due['due_at']))
        with self.store.db() as db:
            db.execute("UPDATE preparations SET state='running',last_run_job_id=? WHERE id=?", (work, due['id']))
        listed = lambda: self.service.settings_orchestrator._preparations()['cancel']['value_label']
        waiting = msg('settings_orchestrator.waiting_line')
        self.assertEqual(listed().count(waiting), 1)
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',delivery='none' WHERE id=?", (current['id'],))
            db.execute("UPDATE jobs SET status='running' WHERE id=?", (work,))
        self.assertNotIn(waiting, listed())


class ThePlanReadsTheLinesRules(_PaceCase):
    """#1990: an owner's rule about how a line's runs go reaches the call that chooses their model and effort."""

    RULE = '점검은 빠른 모델과 낮은 추론으로 2분 안에 마친다'

    def test_a_run_of_the_line_hands_its_rules_and_todays_corrections_to_the_plan(self):
        rules = self.service.preparations_service.line_rules_for
        run = self.running(self.line_row(recurrence='daily'))
        self.assertNotIn(self.RULE, rules(run))
        brief = self.service.lines.current(self.line_id)
        self.service.lines.write(self.line_id, 'owner-work', brief['version'], 'rule',
                                 lambda value: {**value, 'rules': [{'text': self.RULE, 'from': 'owner-work'}]})
        self.assertIn('- ' + self.RULE, rules(run).split('\n'))
        # The line's account and Work outside a line plan as before.
        account = self.line_row(recurrence='daily', origin=prep.ORIGIN_LINE_ACCOUNT, accepted_by=prep.ACCEPTED_LINE_PIECE)
        self.assertEqual(rules(self.running(account)), '')
        self.assertEqual(rules(self.store.job(self.store.enqueue('hello', 'plain'))), '')

    def test_the_plan_is_asked_over_the_rules_only_when_there_are_some(self):
        orchestration = Orchestration(None, TheOrchestratorAppliesThePace.catalogue(), request='r')
        self.assertNotIn('line_rules', orchestration._plan_context([]).facts)
        orchestration.line_rules = '- ' + self.RULE
        self.assertIn(self.RULE, orchestration._plan_context([]).facts['line_rules'])
