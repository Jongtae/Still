"""#2139: every Main AI switch re-points a following Judgment AI, and a first-setup key is seen.

Evidence class: deterministic unit tests over the fake subscription CLIs of
tests/test_decision_routes.py.  No live provider, CLI, account or credential.
"""
from personal_agent.decision_routes import JOB_QUEUED
from personal_agent.main_ai import key_slot
from test_decision_qualification_jobs import JobFixture


class EverySwitchFollows(JobFixture):
    def following_codex(self):
        service = self.service()
        service.activate_main_ai({'route': 'codex'})
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(service.decision_routes.status()['effective']['state'], 'active')
        return service

    def test_a_subscription_switch_outside_settings_queues_the_judgment_check(self):
        service = self.following_codex()
        service.connect_subscription_engine({'engine': 'claude-code', 'officially_authenticated': True})
        self.assertEqual(service.main_ai.current(), 'claude-code')
        job = service.decision_routes.qualification()
        self.assertEqual((job['state'], job['main']), (JOB_QUEUED, 'claude-code'))
        self.assertTrue(service.run_due_qualification())
        self.assertEqual(service.decision_routes.status()['effective']['state'], 'active')

    def test_reselecting_the_same_engine_queues_nothing(self):
        service = self.following_codex()
        before = service.decision_routes.qualification()
        service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self.assertEqual(service.decision_routes.qualification(), before)


class FirstSetupKeyIsSeen(JobFixture):
    def test_a_key_saved_after_settings_was_opened_reaches_its_provider_slot(self):
        service = self.service()
        service.main_ai.status()  # Settings opened once: the one-time migration has run
        service.save_model({'provider': 'openai', 'endpoint': 'https://api.openai.com/v1',
                            'model': 'gpt-4o-mini', 'api_key': 'sk-first-setup'})
        self.assertEqual(self.store.secret(key_slot('openai')), 'sk-first-setup')
        row = next(r for r in service.main_ai.status()['routes'] if r['id'] == 'openai')
        self.assertEqual((row['key']['saved'], row['key']['pending']), (True, False), row)


class ApiProviderChangeFollows(JobFixture):
    def test_a_new_direct_api_provider_queues_the_judgment_check(self):
        service = self.service()
        service.save_model({'provider': 'openai', 'endpoint': 'https://api.openai.com/v1',
                            'model': 'gpt-4o-mini', 'api_key': 'sk-a'})
        self.assertEqual(service.main_ai.current(), 'openai')
        job = service.decision_routes.qualification()
        self.assertEqual((job['state'], job['main']), (JOB_QUEUED, 'openai'))
        service.save_model({'provider': 'anthropic', 'endpoint': 'https://api.anthropic.com',
                            'model': 'claude-opus-5-5', 'api_key': 'sk-b'})
        self.assertEqual(service.main_ai.current(), 'anthropic')
        job = service.decision_routes.qualification()
        self.assertEqual((job['state'], job['main']), (JOB_QUEUED, 'anthropic'))

    def test_settings_activate_queues_once(self):
        service = self.service()
        calls = []
        original = service.decision_routes.follow_main_switched
        service.decision_routes.follow_main_switched = lambda main: calls.append(main) or original(main)
        service.activate_main_ai({'route': 'claude-code'})
        self.assertEqual(calls, ['claude-code'])
