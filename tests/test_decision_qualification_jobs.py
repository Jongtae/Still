"""#685: the Judgment AI qualification runs as a background job, not inside the Main AI switch.

Evidence class: deterministic unit tests with a fake clock and the fake
subscription CLIs of tests/test_decision_routes.py (a fake ``subprocess.run``
shaped after Codex 0.153.4 / Claude Code 2.1.280 machine output).  The
claimed job runs synchronously through an injected ``spawn``.  No live
provider, CLI, account or credential is used.
"""
import os
from pathlib import Path

from personal_agent.decision_qualification import CASE_IDS
from personal_agent.decision_routes import (JOB_CANCELLED, JOB_FAILED, JOB_PASSED, JOB_QUEUED, JOB_RUNNING,
                                            MODE_FOLLOW, QUALIFICATION_JOBS, DecisionRouteError)
from test_decision_routes import CliRunner, ServiceFixture, bundled_listing, careless, oracle


class FakeClock:
    def __init__(self, now=1_000.0):
        self.now = now

    def __call__(self):
        self.now += 1.0
        return self.now


class JobFixture(ServiceFixture):
    def setUp(self):
        super().setUp()
        self.clock = FakeClock()

    def service(self, runner=None, **kwargs):
        service = super().service(runner=runner, **kwargs)
        service.decision_routes.clock = self.clock
        service.decision_routes.spawn = lambda run: run()
        return service

    def judgments(self, name='claude'):
        return [call for call in self.runner.calls if os.path.basename(call['argv'][0]) == name
                and ('--output-schema' in call['argv'] or '--json-schema' in call['argv'])]

    def job(self, service):
        return service.decision_routes.qualification()

    def crash_while_running(self, service):
        """Claim the job, but the process 'dies' before the job thread runs."""
        service.decision_routes.spawn = lambda run: None
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(self.job(service)['state'], JOB_RUNNING)


class AutomaticCandidateQualificationTests(JobFixture):
    def activate_candidates(self):
        runner = CliRunner()
        runner.judges.update({'tiny': careless, 'small': oracle, 'large': oracle})
        service = self.service(runner=runner)
        service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'codex',
                                         'model_policy': 'lowest_qualified', 'candidates': ['tiny', 'small', 'large']})
        self.assertEqual(service.decision_routes.active()['requested_model'], 'small')
        return service

    def update_binary(self):
        binary = Path(self.finder('codex'))
        binary.write_bytes(binary.read_bytes() + b'updated')
        self.runner.version = 'codex-cli 9.9.9'
        self.runner.calls.clear()

    def tried_models(self):
        return list(dict.fromkeys(call['argv'][call['argv'].index('--model') + 1]
                                  for call in self.judgments('codex')))

    def test_declared_candidates_survive_restart_and_automatic_fingerprint_requalification(self):
        self.activate_candidates()
        service = self.service(runner=self.runner)
        before = service.decision_routes.active()
        self.runner.judges['small'] = careless
        self.update_binary()
        self.assertEqual(self.judge(service).outcome, 'unavailable')
        queued = service.settings()['decision_route']
        self.assertNotIn('declared_candidates', queued['active'])
        self.assertNotIn('route', queued['qualification'])
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(service.decision_routes._jobs()['update:codex']['state'], JOB_PASSED)
        active = service.decision_routes.active()
        self.assertNotEqual(active['fingerprint'], before['fingerprint'])
        self.assertEqual(active['requested_model'], 'large')
        self.assertEqual(active['declared_candidates'], ['tiny', 'small', 'large'])
        self.assertEqual(self.tried_models(), ['tiny', 'small', 'large'])
        status = service.settings()['decision_route']
        self.assertNotIn('declared_candidates', status['active'])
        self.assertIsNone(status['qualification'])

    def test_failed_declared_candidates_never_fall_back_to_qualified_builtins(self):
        service = self.activate_candidates()
        before = service.decision_routes.active()
        self.runner.judges.update({'small': careless, 'large': careless})
        self.update_binary()
        self.assertTrue(service.run_due_qualification())
        job = service.decision_routes._jobs()['update:codex']
        self.assertEqual((job['state'], job.get('failure')), (JOB_FAILED, 'no-qualified-candidate'))
        self.assertEqual(self.tried_models(), ['tiny', 'small', 'large'])
        self.assertEqual(service.decision_routes.active(), before)
        self.assertEqual(self.judge(service).outcome, 'unavailable')
        self.assertFalse(service.run_due_qualification())

    def test_a_switch_during_an_automatic_check_shows_and_cancels_the_new_mains_check(self):
        """#2261: the superseded check of the CLI in use never stands for the new Main AI's."""
        service = self.service()
        service.activate_main_ai({'route': 'codex'})
        self.assertTrue(service.run_due_qualification())
        self.update_binary()
        original, seen, routes = service.decision_routes._job_checkpoint, [], service.decision_routes

        def checkpoint(job, model, case_id, index):
            if job['option'] == 'update:codex' and not seen:
                seen.append(('before', routes.qualification()['option'], routes.qualifying()))
                service.activate_main_ai({'route': 'claude-code'})
                seen.append(('stopping', routes.qualification()['option'], routes.qualifying()))
            original(job, model, case_id, index)
        routes._job_checkpoint = checkpoint
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(seen, [('before', 'update:codex', True), ('stopping', 'follow_main:claude-code', True)])
        old = self.store.config(QUALIFICATION_JOBS)['update:codex']
        self.assertEqual((old['state'], old['failure']), (JOB_CANCELLED, 'superseded'))
        shown = routes.status()['qualification']
        self.assertEqual((shown['option'], shown['state']), ('follow_main:claude-code', JOB_QUEUED))
        routes.cancel_qualification()
        self.assertEqual(self.store.config(QUALIFICATION_JOBS)['follow_main:claude-code']['state'], JOB_CANCELLED)
        service.activate_main_ai({'route': 'claude-code'})
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(routes.qualification()['state'], JOB_PASSED)

    def test_undeclared_candidates_use_the_new_binarys_filtered_ranking(self):
        service = self.service()
        service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'codex',
                                         'model_policy': 'lowest_qualified'})
        self.assertNotIn('declared_candidates', service.decision_routes.active())
        # The new binary bundles only a different built-in candidate.
        self.runner.bundled = bundled_listing(('gpt-5.6-terra',))
        self.update_binary()
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(self.tried_models(), ['gpt-5.6-terra'])
        active = service.decision_routes.active()
        self.assertEqual(active['requested_model'], 'gpt-5.6-terra')
        self.assertNotIn('declared_candidates', active)

    def test_legacy_route_does_not_infer_candidates_from_previous_checks(self):
        service = self.activate_candidates()
        legacy = service.decision_routes.active()
        legacy.pop('declared_candidates', None)
        self.store.put('decision_route', legacy)
        self.update_binary()
        self.assertTrue(service.run_due_qualification())
        active = service.decision_routes.active()
        self.assertEqual(self.tried_models(), [active['requested_model']])
        self.assertIn(active['requested_model'], service.decision_routes._ranked('codex'))
        self.assertNotIn('declared_candidates', active)

    def test_explicit_requalification_keeps_the_model_and_effort(self):
        service = self.service()
        service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'codex',
                                         'model_policy': 'explicit', 'model': 'gpt-5.6-luna', 'effort': 'low',
                                         'candidates': ['ignored-for-explicit']})
        self.update_binary()
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(service.decision_routes._jobs()['update:codex']['state'], JOB_PASSED)
        active = service.decision_routes.active()
        self.assertEqual((active['model_policy'], active['requested_model'], active['effort']),
                         ('explicit', 'gpt-5.6-luna', 'low'))
        self.assertEqual(self.tried_models(), ['gpt-5.6-luna'])
        self.assertNotIn('declared_candidates', active)

    def test_follow_pin_is_used_again_after_a_cli_update(self):
        service = self.service()
        self.store.put('subscription_engine', {'id': 'codex'})
        separate = service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'codex',
                                                    'model_policy': 'explicit', 'model': 'gpt-5.6-luna'})['active']
        pin = {'model': 'gpt-5.6-terra', 'effort': 'high'}
        status = service.activate_decision_route({'transport': MODE_FOLLOW, **pin})
        self.assertEqual(status['follow_pin'], pin)
        self.assertTrue(status['follow']['pinned'])
        self.assertEqual(status['follow']['candidates'], ['gpt-5.6-terra'])
        self.assertEqual(status['active'], separate)
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(service.decision_routes.mode(), MODE_FOLLOW)

        self.update_binary()
        self.assertTrue(service.run_due_qualification())
        active = service.decision_routes.active()
        self.assertEqual((active['mode'], active['model_policy'], active['requested_model'], active['effort']),
                         (MODE_FOLLOW, 'explicit', 'gpt-5.6-terra', 'high'))
        self.assertEqual(self.tried_models(), ['gpt-5.6-terra'])
        self.assertTrue(all('model_reasoning_effort="high"' in call['argv'] for call in self.judgments('codex')))

        self.update_binary()
        queued = service.activate_decision_route({'transport': MODE_FOLLOW})
        self.assertIsNone(queued['follow_pin'])
        self.assertTrue(service.run_due_qualification())
        active = service.decision_routes.active()
        self.assertEqual((active['mode'], active['model_policy'], active['requested_model'], active['effort']),
                         (MODE_FOLLOW, 'fastest_qualified', 'gpt-5.6-luna', 'low'))
        self.assertEqual(self.job(service)['state'], JOB_PASSED)

    def test_main_answer_first_queues_and_commits_the_persisted_judgment_configuration(self):
        for policy in ('lowest_qualified', 'explicit'):
            for main_model in ('gpt-5.6-terra', ''):
                with self.subTest(policy=policy, main_model=main_model):
                    service = self.service()
                    self.store.put('subscription_engine', {'id': 'codex'})
                    self.store.put('subscription_engine_models', {'codex': main_model})
                    service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'codex',
                        'model_policy': policy, 'model': 'gpt-5.6-luna', 'effort': 'high',
                        'candidates': ['gpt-5.6-luna', 'gpt-5.6-terra']})
                    before = service.decision_routes.active()
                    self.update_binary()

                    self.assertIsNone(service.decision_routes.main_answer_engine())
                    job = service.decision_routes._jobs()['update:codex']
                    self.assertEqual(job['state'], JOB_QUEUED)
                    self.assertEqual(job['route'], before)
                    self.assertEqual(job['target_identity'], service.decision_routes._cli_update_identity(before))
                    self.assertEqual(self.judgments('codex'), [], 'the side lane only queues requalification')
                    self.assertEqual(service.decision_routes.active(), before)

                    # A later Judgment guard and background tick must keep the
                    # same job, rather than repairing a Main AI snapshot.
                    self.assertEqual(self.judge(service).outcome, 'unavailable')
                    self.assertEqual(service.decision_routes._jobs()['update:codex'], job)
                    self.assertTrue(service.run_due_qualification())
                    finished = service.decision_routes._jobs()['update:codex']
                    self.assertEqual((finished['id'], finished['state']), (job['id'], JOB_PASSED))
                    active = service.decision_routes.active()
                    for key in ('requested_model', 'model_policy', 'effort', 'declared_candidates'):
                        self.assertEqual(active.get(key), before.get(key), key)
                    self.assertNotEqual(active['fingerprint'], before['fingerprint'])
                    self.assertEqual(self.tried_models(), ['gpt-5.6-luna'])
                    self.assertEqual(service.main_ai.subscription_model('codex'), main_model)

    def test_stale_caller_revision_queues_nothing(self):
        service = self.activate_candidates()
        stale = service.decision_routes.active()
        self.update_binary()
        self.store.put('decision_route', {**stale, 'activated_at': self.clock()})
        service.decision_routes._queue_cli_update(stale)
        self.assertEqual(service.decision_routes._jobs(), {})
        self.assertEqual(self.runner.calls, [])

    def test_missing_or_different_engine_active_route_queues_nothing(self):
        service = self.activate_candidates()
        caller = service.decision_routes.active()
        self.update_binary()
        for active in (None, {**caller, 'engine': 'claude-code'}):
            with self.subTest(active=active):
                self.store.put('decision_route', active)
                service.decision_routes._queue_cli_update(caller)
                self.assertEqual(service.decision_routes._jobs(), {})
                self.assertEqual(self.runner.calls, [])

    def test_cloud_identity_requalification_preserves_declared_candidates(self):
        service = self.service(runner=CliRunner({'tiny': careless, 'small': oracle}))
        service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'claude-code',
                                         'model_policy': 'lowest_qualified', 'candidates': ['tiny', 'small']})
        service.execution_adapter.cloud = service.cloud_engines
        service.save_cloud_profile({'engine': 'claude-code', 'provider': 'bedrock',
                                    'settings': {'AWS_REGION': 'us-east-1'}, 'daily_calls': 100})
        service.save_cloud_secret({'engine': 'claude-code', 'provider': 'bedrock',
                                   'name': 'AWS_BEARER_TOKEN_BEDROCK', 'value': 'fixture-bedrock-346-only'})
        self.runner.calls.clear()
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(service.decision_routes._jobs()['update:claude-code']['state'], JOB_PASSED)
        active = service.decision_routes.active()
        self.assertEqual(active['cloud_profile'], service.cloud_engines.identity('claude-code'))
        self.assertEqual(active['declared_candidates'], ['tiny', 'small'])
        self.assertEqual(list(dict.fromkeys(call['argv'][call['argv'].index('--model') + 1]
                                           for call in self.judgments())), ['tiny', 'small'])


class QualificationJobTests(JobFixture):

    def test_cancelling_automatic_codex_job_interrupts_local_probes(self):
        from personal_agent import bounded_execution as be
        service = self.service()
        service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'codex'})
        before = service.decision_routes.active()
        binary = Path(self.finder('codex'))
        binary.write_bytes(binary.read_bytes() + b'updated')
        self.runner.version = 'codex-cli 9.9.9'
        original = service.execution_adapter.runner
        probes = []

        def run(argv, **kwargs):
            probes.append(list(argv))
            result = original(argv, **kwargs)
            if argv[1] == 'sandbox':
                service.decision_routes.cancel_qualification()
            return result
        service.execution_adapter.runner = run
        self.assertTrue(service.run_due_qualification())
        job = service.decision_routes._jobs()['update:codex']
        self.assertEqual((job['state'], job['failure']), (JOB_CANCELLED, 'cancelled'))
        self.assertEqual(service.decision_routes.active(), before)
        self.assertEqual(sum(argv[1] == 'sandbox' for argv in probes), 1)
        self.assertFalse(any('--output-schema' in argv for argv in probes))
        identity = service.execution_adapter._strict_binary_identity('codex', str(binary))
        self.assertFalse(any(key[:2] == ('codex', identity) for key in be._STRICT_FAILURES))
        self.assertIsNone(service.execution_adapter.strict_cached_qualification(
            'codex', str(binary), self.store.root, purpose='judgment'))

    def follow_claude(self, service):
        service.activate_main_ai({'route': 'claude-code'})
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(self.job(service)['state'], JOB_PASSED)
        return self.store.config('decision_route')

    # -- AC1: the switch returns immediately; Settings shows the job -----------
    def test_the_switch_returns_before_any_judgment_call_and_the_work_loop_runs_it(self):
        service = self.service()
        result = service.activate_main_ai({'route': 'claude-code'})
        self.assertEqual(service.main_ai.current(), 'claude-code')
        self.assertEqual(result['judgment']['state'], 'queued')
        self.assertEqual(self.judgments(), [], 'no qualification call inside the switch request')
        self.assertIsNone(self.store.config('decision_route'), 'nothing is committed before a pass')
        status = result['decision_route']
        self.assertEqual((status['qualification']['state'], status['qualification']['main']), (JOB_QUEUED, 'claude-code'))
        self.assertEqual(status['effective']['state'], 'checking')
        self.assertIn('대기 중', status['effective']['text'])
        # One work-loop tick claims and runs it.
        self.assertTrue(service.run_due_qualification())
        job = self.job(service)
        self.assertEqual(job['state'], JOB_PASSED)
        self.assertLess(job['queued_at'], job['started_at'])
        self.assertLess(job['started_at'], job['finished_at'])
        self.assertEqual(job['step']['model'], 'haiku')
        self.assertEqual(len(self.judgments()), len(CASE_IDS) * 2, 'haiku and sonnet are both measured (#472)')
        route = self.store.config('decision_route')
        self.assertEqual((route['mode'], route['main'], route['requested_model']), (MODE_FOLLOW, 'claude-code', 'haiku'))
        self.assertEqual(service.decision_routes.status()['effective']['state'], 'active')
        # Nothing queued: the next tick is a config read.
        calls = len(self.runner.calls)
        self.assertFalse(service.run_due_qualification())
        self.assertEqual(len(self.runner.calls), calls)

    def test_running_progress_is_shown_in_settings(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        seen = []
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            original(job, model, case_id, index)
            if index == 2 and case_id != 'commit':
                seen.append(service.decision_routes.status()['effective'])
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertEqual(seen[0]['state'], 'checking')
        # #1067: the running candidate says which of how many it is.
        self.assertIn(f'후보 1/2 haiku, 검사 3/{len(CASE_IDS)}', seen[0]['text'])
        self.assertEqual(seen[0]['progress_params'], {'candidate': 1, 'candidates': 2, 'model': 'haiku', 'index': 3, 'cases': len(CASE_IDS)})

    # -- AC1: the previous route stays in effect until the qualification passes --
    def test_failed_requalification_preserves_the_choice_but_requires_an_active_qualified_route(self):
        runner = CliRunner()
        service = self.service(runner=runner)
        before = self.follow_claude(service)
        # The next qualification cannot pass: haiku and sonnet both answer carelessly.
        runner.judges.update({'haiku': careless, 'sonnet': careless})
        service.activate_main_ai({'route': 'claude-code'})
        rows, answers = [], []
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            rows.append(self.store.config('decision_route'))
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertTrue(rows and all(row == before for row in rows), 'the row never changed while it ran')
        job = self.job(service)
        self.assertEqual((job['state'], job['failure']), (JOB_FAILED, 'no-qualified-candidate'))
        self.assertIn('현재 대화 해석 경로는 그대로', job['message'])
        self.assertEqual(self.store.config('decision_route'), before)
        # #988: the saved choice is unchanged, but its latest check failed.
        # Changing the fixture's answer does not re-qualify that route.
        runner.judges['haiku'] = oracle
        answers.append(self.judge(service).value)
        self.assertEqual(answers, [None])

    # -- AC2: at most one job per route; a newer switch supersedes -------------
    def test_one_open_job_per_route_and_a_newer_main_supersedes_it(self):
        service = self.service()
        first = service.activate_main_ai({'route': 'claude-code'})['judgment']['job']
        again = service.activate_main_ai({'route': 'claude-code'})['judgment']['job']
        self.assertEqual(first['id'], again['id'])
        service.activate_main_ai({'route': 'codex'})
        jobs = self.store.config(QUALIFICATION_JOBS)
        self.assertEqual((jobs['follow_main:claude-code']['state'], jobs['follow_main:claude-code']['failure']),
                         (JOB_CANCELLED, 'superseded'))
        self.assertEqual(jobs['follow_main:codex']['state'], JOB_QUEUED)
        self.assertEqual([row['state'] for row in jobs.values()].count(JOB_QUEUED), 1)

    def test_a_running_job_of_an_older_main_stops_at_its_next_checkpoint(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            if index == 1:
                # The owner switches again while this job runs.
                service.activate_main_ai({'route': 'codex'})
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        jobs = self.store.config(QUALIFICATION_JOBS)
        self.assertEqual((jobs['follow_main:claude-code']['state'], jobs['follow_main:claude-code']['failure']),
                         (JOB_CANCELLED, 'superseded'))
        self.assertLess(len(self.judgments()), len(CASE_IDS))
        self.assertIsNone(self.store.config('decision_route'))
        self.assertEqual(jobs['follow_main:codex']['state'], JOB_QUEUED)

    def test_a_same_route_switch_while_running_replaces_the_running_job(self):
        # Review P1: the running job may hold the previous key/login of this
        # route; it must not commit, and a fresh job runs instead.
        service = self.service()
        first = service.activate_main_ai({'route': 'claude-code'})['judgment']['job']
        replaced = []
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            if index == 1 and not replaced:
                replaced.append(service.activate_main_ai({'route': 'claude-code'})['judgment']['job'])
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertNotEqual(replaced[0]['id'], first['id'])
        self.assertIsNone(self.store.config('decision_route'), 'the replaced job committed nothing')
        job = self.job(service)
        self.assertEqual((job['id'], job['state']), (replaced[0]['id'], JOB_QUEUED))
        service.decision_routes._job_checkpoint = original
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(self.job(service)['state'], JOB_PASSED)

    def test_a_replacement_after_the_last_checkpoint_still_blocks_the_commit(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            original(job, model, case_id, index)
            if case_id == 'commit':
                service.activate_main_ai({'route': 'claude-code'})
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertIsNone(self.store.config('decision_route'))
        self.assertEqual(self.job(service)['state'], JOB_QUEUED)

    def test_a_cancel_between_the_queued_read_and_the_claim_wins(self):
        # Review P2: claiming requires the row to still be queued.
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        routes = service.decision_routes
        real_lock = routes._activating

        class CancelOnAcquire:
            def acquire(self, blocking=True):
                service.cancel_decision_qualification()
                return real_lock.acquire(blocking)

            def release(self):
                real_lock.release()
        routes._activating = CancelOnAcquire()
        self.assertFalse(service.run_due_qualification())
        routes._activating = real_lock
        self.assertEqual(self.job(service)['state'], JOB_CANCELLED)
        self.assertEqual(self.judgments(), [])
        self.assertTrue(real_lock.acquire(blocking=False), 'the lock was released')
        real_lock.release()

    def test_an_explicit_choice_made_while_queued_wins_over_the_job(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        service.activate_decision_route({'transport': 'off'})
        service.run_due_qualification()
        self.assertEqual((self.job(service)['state'], self.job(service)['failure']), (JOB_CANCELLED, 'superseded'))
        self.assertEqual(self.store.config('decision_route')['transport'], 'off')
        self.assertEqual(self.judgments(), [])

    def test_an_explicit_activation_is_refused_while_a_job_runs(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        refused = []
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            if index == 0 and not refused:
                with self.assertRaisesRegex(DecisionRouteError, '이미'):
                    service.activate_decision_route({'transport': 'off'})
                refused.append(True)
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertEqual(refused, [True])
        self.assertEqual(self.job(service)['state'], JOB_PASSED)

    # -- AC2: cancellation -------------------------------------------------------
    def test_cancelling_a_queued_job_runs_nothing(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        status = service.cancel_decision_qualification()
        self.assertEqual((status['qualification']['state'], status['qualification']['failure']), (JOB_CANCELLED, 'cancelled'))
        self.assertFalse(service.run_due_qualification())
        self.assertEqual(self.judgments(), [])
        self.assertIsNone(self.store.config('decision_route'))
        self.assertIn('취소됨', status['effective']['text'])
        with self.assertRaises(DecisionRouteError):
            service.cancel_decision_qualification()

    def test_cancelling_a_running_job_stops_it_and_keeps_the_route(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        original = service.decision_routes._job_checkpoint
        shown = []

        def checkpoint(job, model, case_id, index):
            if index == 2:
                shown.append(service.cancel_decision_qualification()['effective']['text'])
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertIn('취소하는 중', shown[0])
        self.assertEqual((self.job(service)['state'], self.job(service)['failure']), (JOB_CANCELLED, 'cancelled'))
        self.assertEqual(len(self.judgments()), 2, 'stopped before the third case')
        self.assertIsNone(self.store.config('decision_route'))
        # The lock was released: the owner can act again.
        self.assertEqual(service.activate_decision_route({'transport': 'off'})['mode'], 'off')

    def test_a_cancel_during_the_last_case_wins_over_the_commit(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            if case_id == 'commit':
                service.cancel_decision_qualification()
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertEqual(self.job(service)['state'], JOB_CANCELLED)
        self.assertIsNone(self.store.config('decision_route'))

    # -- AC2: restart -------------------------------------------------------------
    def test_a_restart_requeues_a_running_job_once_then_fails_it_as_interrupted(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        self.crash_while_running(service)
        restarted = self.service()
        self.assertEqual(restarted.decision_routes.recover_qualification(), [('follow_main:claude-code', JOB_QUEUED)])
        job = self.job(restarted)
        self.assertEqual((job['state'], job['requeued']), (JOB_QUEUED, 1))
        self.crash_while_running(restarted)
        again = self.service()
        self.assertEqual(again.decision_routes.recover_qualification(), [('follow_main:claude-code', JOB_FAILED)])
        job = self.job(again)
        self.assertEqual((job['state'], job['failure']), (JOB_FAILED, 'interrupted'))
        self.assertIn('Still이 다시 시작되어 중단됨', again.decision_routes.status()['effective']['text'])
        self.assertFalse(again.run_due_qualification())
        self.assertEqual(self.judgments(), [])

    def test_a_restart_does_not_requeue_a_job_for_a_main_ai_that_is_no_longer_current(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        self.crash_while_running(service)
        self.store.put('subscription_engine', {'id': 'codex', 'connected_at': 1,
                                               'authentication': 'owner-confirmed-official-login'})
        restarted = self.service()
        restarted.decision_routes.recover_qualification()
        jobs = self.store.config(QUALIFICATION_JOBS)
        self.assertEqual((jobs['follow_main:claude-code']['state'], jobs['follow_main:claude-code']['failure']),
                         (JOB_FAILED, 'interrupted'))

    def test_a_requeued_job_runs_and_passes_after_the_restart(self):
        service = self.service()
        service.activate_main_ai({'route': 'claude-code'})
        self.crash_while_running(service)
        restarted = self.service()
        restarted.decision_routes.recover_qualification()
        self.assertTrue(restarted.run_due_qualification())
        self.assertEqual(self.job(restarted)['state'], JOB_PASSED)
        self.assertEqual(self.store.config('decision_route')['requested_model'], 'haiku')

    # -- the work loop and Settings wiring ---------------------------------------
    def test_a_dispatch_error_never_stops_the_work_loop(self):
        service = self.service()

        def broken():
            raise RuntimeError('fixture')
        service.decision_routes.run_due_qualification = broken
        self.assertFalse(service.run_due_qualification())

    def test_the_work_loop_and_settings_are_wired(self):
        service = self.service()
        calls = []
        service.run_due_qualification = lambda: calls.append('qualification')
        for name in (
                'run_due_preparation', 'run_one', 'deliver_one', 'deliver_notification',
                'expire_memory_prompts', 'sweep_after_work',
                'process_browser_logins', 'start_session_keepalive', 'purge_forgotten',
                'settle_unknown_deliveries', 'run_owner_model_upkeep'):
            setattr(service, name, lambda: None)
        service._work_iteration(0.0, 0.0)
        self.assertEqual(calls, ['qualification'])
        root = Path(__file__).resolve().parents[1] / 'src' / 'personal_agent'
        service_source = (root / 'quickstart_service.py').read_text(encoding='utf-8')
        start = service_source[service_source.index('    def start(self):'):]
        start = start[:start.index('self.threads=')]
        self.assertIn('self.decision_routes.recover_qualification()', start)
        self.assertIn('self._work_iteration(', start)
        server = (root / 'quickstart.py').read_text(encoding='utf-8')
        self.assertIn("'/api/decision-route/qualification/cancel'", server)
        app = (root / 'web' / 'app.js').read_text(encoding='utf-8')
        self.assertIn("api('/api/decision-route/qualification/cancel',{})", app)
        self.assertIn("checking:'확인 중'", app)
        self.assertIn("judgment.state==='queued'", app)


class ExplicitFollowJobTests(JobFixture):
    """#760: an explicit 기본 AI 따라가기 queues the same background job."""

    def claude_main(self):
        self.store.put('subscription_engine', {'id': 'claude-code', 'connected_at': 1,
                                               'authentication': 'owner-confirmed-official-login'})

    def test_an_explicit_follow_returns_at_once_while_the_judgment_ai_is_off(self):
        service = self.service()
        self.claude_main()
        service.activate_decision_route({'transport': 'off'})
        status = service.activate_decision_route({'transport': MODE_FOLLOW})
        self.assertEqual(self.judgments(), [], 'no qualification call inside the request')
        self.assertEqual(self.store.config('decision_route')['transport'], 'off')
        job = status['qualification']
        self.assertEqual((job['state'], job['explicit']), (JOB_QUEUED, True))
        self.assertEqual(status['effective']['state'], 'checking')
        self.assertIn('건너뛰어요', status['effective']['text'], 'off answers nothing meanwhile')
        again = service.activate_decision_route({'transport': MODE_FOLLOW})['qualification']
        self.assertEqual(again['id'], job['id'], 'one job per route')
        self.assertTrue(service.run_due_qualification())
        route = self.store.config('decision_route')
        self.assertEqual((route['mode'], route['requested_model']), (MODE_FOLLOW, 'haiku'))
        self.assertEqual(service.decision_routes.status()['effective']['state'], 'active')

    def test_the_previous_explicit_route_keeps_answering_until_the_job_passes(self):
        service = self.service()
        self.claude_main()
        service.activate_decision_route({'transport': 'subscription_cli', 'engine': 'claude-code',
                                         'model_policy': 'explicit', 'model': 'sonnet'})
        before = self.store.config('decision_route')
        status = service.activate_decision_route({'transport': MODE_FOLLOW})
        self.assertEqual(status['effective']['state'], 'checking')
        self.assertIn('그대로 써요', status['effective']['text'])
        rows, answers = [], []
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            rows.append(self.store.config('decision_route'))
            if index == 1 and not answers:
                answers.append(self.judge(service).value)
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertTrue(rows and all(row == before for row in rows))
        self.assertEqual(answers, ['retry'], 'the explicit route answered while the job ran')
        self.assertEqual(self.store.config('decision_route')['mode'], MODE_FOLLOW)

    def test_another_owner_choice_made_while_queued_supersedes_the_explicit_job(self):
        service = self.service()
        self.claude_main()
        service.activate_decision_route({'transport': MODE_FOLLOW})
        service.activate_decision_route({'transport': 'off'})
        self.assertIsNone(service.decision_routes.status()['qualification'], 'no longer shown')
        service.run_due_qualification()
        self.assertEqual((self.job(service)['state'], self.job(service)['failure']), (JOB_CANCELLED, 'superseded'))
        self.assertEqual(self.store.config('decision_route')['transport'], 'off')
        self.assertEqual(self.judgments(), [])

    def test_a_follow_request_is_refused_while_an_explicit_activation_runs(self):
        # Review (#761): the older activation would commit first and supersede it.
        service = self.service()
        self.claude_main()
        routes = service.decision_routes
        self.assertTrue(routes._activating.acquire(blocking=False))  # an explicit activation in flight
        try:
            with self.assertRaisesRegex(DecisionRouteError, '이미'):
                service.activate_decision_route({'transport': MODE_FOLLOW})
        finally:
            routes._activating.release()
        self.assertIsNone(self.store.config(QUALIFICATION_JOBS))

    def test_a_follow_request_while_a_background_job_runs_is_queued(self):
        service = self.service()
        self.claude_main()
        first = service.activate_decision_route({'transport': MODE_FOLLOW})['qualification']
        queued = []
        original = service.decision_routes._job_checkpoint

        def checkpoint(job, model, case_id, index):
            if index == 1 and not queued:
                queued.append(service.activate_decision_route({'transport': MODE_FOLLOW})['qualification'])
            original(job, model, case_id, index)
        service.decision_routes._job_checkpoint = checkpoint
        service.run_due_qualification()
        self.assertNotEqual(queued[0]['id'], first['id'], 'the running job of this route is replaced')
        self.assertEqual(self.job(service)['state'], JOB_QUEUED)
        service.decision_routes._job_checkpoint = original
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(self.store.config('decision_route')['mode'], MODE_FOLLOW)

    def test_cheap_refusals_stay_synchronous(self):
        service = self.service()
        with self.assertRaisesRegex(DecisionRouteError, '기본 AI가 아직 없어'):
            service.activate_decision_route({'transport': MODE_FOLLOW})
        self.assertIsNone(self.store.config(QUALIFICATION_JOBS))

    def test_a_cancelled_explicit_follow_is_noted_next_to_the_unchanged_route(self):
        service = self.service()
        self.claude_main()
        service.activate_decision_route({'transport': 'off'})
        service.activate_decision_route({'transport': MODE_FOLLOW})
        effective = service.cancel_decision_qualification()['effective']
        self.assertEqual(effective['state'], 'off')
        self.assertIn('취소됨', effective['note'])
        self.assertEqual(self.store.config('decision_route')['transport'], 'off')

    def test_a_restart_requeues_an_explicit_job_whose_route_is_unchanged(self):
        service = self.service()
        self.claude_main()
        service.activate_decision_route({'transport': 'off'})
        service.activate_decision_route({'transport': MODE_FOLLOW})
        self.crash_while_running(service)
        restarted = self.service()
        self.assertEqual(restarted.decision_routes.recover_qualification(), [('follow_main:claude-code', JOB_QUEUED)])
        self.assertTrue(restarted.run_due_qualification())
        self.assertEqual(self.store.config('decision_route')['mode'], MODE_FOLLOW)

    def test_settings_describe_the_background_request(self):
        root = Path(__file__).resolve().parents[1] / 'src' / 'personal_agent'
        app = (root / 'web' / 'app.js').read_text(encoding='utf-8')
        self.assertEqual(app.count("t('판단 AI 확인을 백그라운드에서 시작했습니다. 통과하면 기본 AI를 따라갑니다.')"), 2)
        self.assertIn('effective.note_template', app)
