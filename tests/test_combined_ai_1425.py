"""#1425 (#1423 S1): the owner's "use connected AIs together" setting.

Evidence class: deterministic unit tests on a temporary store with a fixture
subscription-engine finder, a fake execution adapter and a fixture HTTP
transport.  No live provider, CLI, account or credential is used.
"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from personal_agent import agent_runtime, information_use
from personal_agent.bounded_execution import NOT_LAUNCHED, ExecutionError
from personal_agent.decision import UnavailableDecisionEngine
from personal_agent.main_ai import TOGETHER, MainAiError
from personal_agent.orchestrator import Catalogue, plan_schema, render_catalogue, worker_catalogue
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.settings_orchestrator import SettingsError
from personal_agent.subscription_engines import SubscriptionEngines
import test_attempt_provenance as provenance
from test_main_ai_routes import Transport, _Engine

BUNDLED = ['gpt-6.2-sol', 'gpt-6.2-astra']


def finder(name):
    # Grok's CLI is not installed on this fixture computer.
    return None if 'grok' in str(name) else '/runtime/cli'


class TogetherSetting(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name) / 'state')
        self.transport, self.engine = Transport(), _Engine()
        self.service = AgentService(self.store, adapter=ModelAdapter(self.transport),
                                    subscription_engines=SubscriptionEngines(finder=finder, clock=lambda: 1),
                                    execution_adapter=self.engine)
        self.service.use_decision_engine(UnavailableDecisionEngine())
        self.service.decision_routes.bundled_models = lambda engine: list(BUNDLED)
        # The owner connected Claude Code with 확인하고 사용, then made Codex the Main AI.
        with mock.patch.object(self.service.decision_routes, 'follow_main_switched', return_value={'state': 'skipped'}):
            self.service.activate_main_ai({'route': 'claude-code'})
            self.service.activate_main_ai({'route': 'codex'})
        self.assertEqual(self.service.main_ai.current(), 'codex')
        self.main_ai = self.service.main_ai

    def together(self):
        return self.main_ai.status()['together']

    def candidates(self):
        return {row['id']: row for row in self.together()['candidates']}

    # -- the stored setting -----------------------------------------------------
    def test_off_by_default_with_the_main_ai_always_included(self):
        together = self.together()
        self.assertEqual((together['enabled'], together['routes']), (False, []))
        rows = self.candidates()
        self.assertEqual(rows['codex']['reason'], 'main_ai')
        self.assertTrue(rows['claude-code']['joinable'])
        self.assertEqual(rows['grok']['reason'], 'not_installed')
        self.assertEqual(self.main_ai.together_members(), ())

    def test_reading_the_status_runs_no_subprocess_and_calls_no_model(self):
        self.main_ai.set_together({'enabled': True, 'routes': ['claude-code']})
        calls, runs = len(self.transport.calls), self.engine.calls
        with mock.patch.object(subprocess, 'Popen', side_effect=AssertionError('subprocess')), \
                mock.patch.object(subprocess, 'run', side_effect=AssertionError('subprocess')):
            self.main_ai.status()
            self.main_ai.together_members()
            self.service.settings_orchestrator.read('owner', 'main_ai')
        self.assertEqual((len(self.transport.calls), self.engine.calls), (calls, runs))

    def test_on_stores_the_ticked_ai_and_off_keeps_the_choice(self):
        result = self.service.set_main_ai_together({'enabled': True, 'routes': ['claude-code', 'codex']})
        self.assertEqual(result['main_ai']['together']['routes'], ['claude-code'], 'the Main AI is not stored')
        self.assertEqual(self.main_ai.together_members(), ('claude-code',))
        self.main_ai.set_together({'enabled': False})
        self.assertEqual(self.store.config(TOGETHER), {'enabled': False, 'routes': ['claude-code']})
        self.assertEqual(self.main_ai.together_members(), ())

    # -- negative: refused with the reason, nothing changed ------------------------
    def test_a_signed_out_ai_is_refused_with_the_reason(self):
        self.service._remember_engine_login('claude-code', 'signed-out', 'run')
        self.assertEqual(self.candidates()['claude-code']['reason'], 'signed_out')
        with self.assertRaisesRegex(MainAiError, 'Claude Code.*로그인되어 있지 않아'):
            self.main_ai.set_together({'enabled': True, 'routes': ['claude-code']})
        self.assertIsNone(self.store.config(TOGETHER))

    def test_a_not_connected_or_not_installed_ai_is_refused_with_the_reason(self):
        self.store.put('main_ai_checks', {key: value for key, value in self.store.config('main_ai_checks').items()
                                          if key != 'claude-code'})
        self.assertEqual(self.candidates()['claude-code']['reason'], 'not_connected')
        with self.assertRaisesRegex(MainAiError, '확인하고 사용으로 연결한 적이 없어요'):
            self.main_ai.set_together({'enabled': True, 'routes': ['claude-code']})
        with self.assertRaisesRegex(MainAiError, 'Grok.*CLI를 찾지 못해'):
            self.main_ai.set_together({'enabled': True, 'routes': ['grok']})
        self.assertIsNone(self.store.config(TOGETHER))

    def test_an_unknown_ai_or_nothing_besides_the_main_ai_is_refused(self):
        for body in ({'enabled': True, 'routes': ['openai']}, {'enabled': True, 'routes': 'claude-code'},
                     {'enabled': 'yes'}, {'enabled': True, 'routes': ['codex']}, {'enabled': True, 'routes': []}):
            with self.subTest(body=body), self.assertRaises(MainAiError):
                self.main_ai.set_together(body)
        self.assertIsNone(self.store.config(TOGETHER))

    # -- the catalogue: off is today's catalogue, byte for byte ---------------------
    def snapshot(self):
        catalogue = worker_catalogue(self.service)
        return (json.dumps(catalogue.workers, sort_keys=True), render_catalogue(catalogue.available()),
                json.dumps(plan_schema(catalogue.available()), sort_keys=True, default=str),
                [row['id'] for row in catalogue.available()]), catalogue

    def test_off_and_on_leave_the_catalogue_and_plan_facts_unchanged_in_this_slice(self):
        today, catalogue = self.snapshot()
        self.assertEqual([row['id'] for row in catalogue.combined()], ['codex'])
        self.main_ai.set_together({'enabled': False, 'routes': ['claude-code']})
        off, catalogue = self.snapshot()
        self.assertEqual(off, today)
        self.assertEqual([row['id'] for row in catalogue.combined()], ['codex'])
        self.main_ai.set_together({'enabled': True, 'routes': ['claude-code']})
        on, catalogue = self.snapshot()
        self.assertEqual(on, today, 'available() and what the plan reads are unchanged in S1')
        self.assertEqual([row['id'] for row in catalogue.combined()], ['codex', 'claude-code'])

    def test_combined_leaves_out_an_ai_that_cannot_run_now(self):
        self.main_ai.set_together({'enabled': True, 'routes': ['claude-code']})
        self.service._remember_engine_login('claude-code', 'signed-out', 'run')
        self.assertEqual([row['id'] for row in worker_catalogue(self.service).combined()], ['codex'])

    # -- the conversation's settings request --------------------------------------
    def test_the_conversation_reads_proposes_and_applies_after_confirmation(self):
        settings = self.service.settings_orchestrator
        row = settings.read('owner', 'main_ai')['settings']['main_ai']['together']
        self.assertEqual(row['value'], 'off')
        self.assertEqual([option['value'] for option in row['options']], ['off', 'claude-code'])
        self.assertEqual([item['value'] for item in row['unavailable']], ['grok'])
        draft = settings.propose('owner', 'http', 'main_ai', 'together', 'Claude Code')
        self.assertIn('Anthropic (Claude Code 구독 계정)', draft['note'])
        self.assertIsNone(self.store.config(TOGETHER), 'a draft applies nothing')
        settings.confirm('owner', 'http', draft['draft_id'], draft['digest'])
        self.assertEqual(self.main_ai.together_members(), ('claude-code',))
        self.assertEqual(settings.read('owner', 'main_ai')['settings']['main_ai']['together']['value'], 'claude-code')
        off = settings.propose('owner', 'http', 'main_ai', 'together', 'off')
        settings.confirm('owner', 'http', off['draft_id'], off['digest'])
        self.assertEqual(self.main_ai.together_members(), ())

    def test_the_conversation_refuses_a_signed_out_ai_with_the_reason(self):
        self.service._remember_engine_login('claude-code', 'signed-out', 'run')
        with self.assertRaisesRegex(SettingsError, 'Claude Code.*로그인되어 있지 않아'):
            self.service.settings_orchestrator.propose('owner', 'http', 'main_ai', 'together', 'claude-code')
        with self.assertRaisesRegex(SettingsError, '다음 중에서'):
            self.service.settings_orchestrator.propose('owner', 'http', 'main_ai', 'together', 'openai')
        self.assertIsNone(self.store.config(TOGETHER))


class Recipients(unittest.TestCase):
    """The information-use record names every AI provider that received the Work's content."""

    def test_the_worker_and_the_judgment_ai_vendors_are_listed(self):
        with tempfile.TemporaryDirectory() as folder:
            store = QuickStore(Path(folder) / 'state')
            service = AgentService(store)
            job = store.enqueue('질문', 'recipients')

            def attempt(entry, state):
                ref = f"r{entry['attempt']}"
                service.record_turn_provenance(job, attempt_input_append={
                    **{key: entry[key] for key in ('attempt', 'route', 'engine', 'provider') if key in entry},
                    'ref': ref, 'input': 'prepared'})
                service.record_turn_worker(job, entry)
                if state:
                    service.record_attempt_input(job, ref, state)
            attempt({'attempt': 1, 'route': 'subscription', 'engine': 'codex', 'model': 'gpt-6.2-sol'}, 'sent')
            attempt({'attempt': 2, 'route': 'direct-api', 'provider': 'compatible', 'model': 'grok-4.7',
                     'destination': 'api.x.ai'}, 'sent')
            # The record cannot tell: the dispatch failed after launch, or the attempt never settled.
            attempt({'attempt': 3, 'route': 'subscription', 'engine': 'claude-code'}, 'unknown')
            attempt({'attempt': 4, 'route': 'direct-api', 'provider': 'openai', 'destination': 'api.openai.com'}, None)
            # Known not sent: the budget ended the run before its first model turn.
            attempt({'attempt': 5, 'route': 'subscription', 'engine': 'grok'}, 'not-sent')
            for record in ({'kind': 'judge', 'provider': 'claude-code', 'engine': 'claude-code', 'route': 'subscription_cli',
                            'outcome': 'unavailable', 'delivery': 'received'},
                           {'kind': 'judge', 'provider': 'openai', 'engine': 'openai', 'route': 'direct_api', 'outcome': 'decided',
                            'delivery': 'received', 'destination': 'api.openai.com'},
                           # A decided judgment recorded before the sent flag existed.
                           {'kind': 'judge', 'provider': 'codex', 'engine': 'codex', 'route': 'subscription_cli', 'outcome': 'decided'},
                           # Not sent: the CLI was missing, or no Judgment AI was configured at all.
                           {'kind': 'judge', 'provider': 'grok', 'engine': 'grok', 'route': 'subscription_cli',
                            'outcome': 'unavailable', 'failure': 'cli-not-found', 'delivery': 'not_sent'},
                           {'kind': 'judge', 'provider': '', 'engine': '', 'route': 'direct_api', 'outcome': 'unavailable',
                            'delivery': 'received'},
                           {'kind': 'route', 'provider': 'grok', 'engine': 'grok'}):
                store.add_work_decision(job, record)
            audit = information_use.work_information_use(store, job)
            self.assertEqual(audit['sent_to']['recipients'], [
                {'recipient': 'OpenAI (Codex 구독 계정)', 'roles': ['worker', 'judgment'], 'delivery': 'received'},
                {'recipient': 'api.x.ai', 'roles': ['worker'], 'delivery': 'received'},
                {'recipient': 'Anthropic (Claude Code 구독 계정)', 'roles': ['worker'], 'delivery': 'unknown'},
                {'recipient': 'api.openai.com', 'roles': ['worker'], 'delivery': 'unknown'},
                {'recipient': 'Anthropic (Claude Code 구독 계정)', 'roles': ['judgment'], 'delivery': 'received'},
                {'recipient': 'api.openai.com', 'roles': ['judgment'], 'delivery': 'received'}])
            text = information_use.render_korean(audit)
            self.assertIn('- 내용을 받은 AI 제공자: OpenAI (Codex 구독 계정) (작업 AI, 판단 AI); api.x.ai (작업 AI); '
                          'Anthropic (Claude Code 구독 계정) (판단 AI); api.openai.com (판단 AI)', text)
            self.assertIn('- 전달됐는지 기록으로 알 수 없는 AI 제공자: Anthropic (Claude Code 구독 계정) (작업 AI); '
                          'api.openai.com (작업 AI)', text)
            self.assertNotIn('xAI (Grok', text, 'a known not-sent attempt names no recipient')

    def test_a_worker_row_with_no_recorded_input_state_is_unknown_never_received(self):
        with tempfile.TemporaryDirectory() as folder:
            store = QuickStore(Path(folder) / 'state')
            service = AgentService(store)
            job = store.enqueue('질문', 'no-input-state')
            service.record_turn_worker(job, {'attempt': 1, 'route': 'subscription', 'engine': 'codex'})
            audit = information_use.work_information_use(store, job)
            self.assertEqual(audit['sent_to']['recipients'],
                             [{'recipient': 'OpenAI (Codex 구독 계정)', 'roles': ['worker'], 'delivery': 'unknown'}])
            self.assertNotIn('내용을 받은 AI 제공자:', information_use.render_korean(audit))

    def test_a_cloud_profile_or_an_endpoint_url_names_the_host_that_received_it(self):
        self.assertEqual(information_use.recipient({'engine': 'claude-code', 'destination': 'bedrock-runtime.us-east-1.amazonaws.com'}),
                         'bedrock-runtime.us-east-1.amazonaws.com')
        self.assertEqual(information_use.recipient({'provider': 'openai', 'destination': 'https://api.openai.com/v1'}),
                         'api.openai.com')
        self.assertEqual(information_use.recipient({'engine': 'grok', 'destination': 'grok'}), 'xAI (Grok 구독 계정)')
        self.assertEqual(information_use.recipient({'route': 'direct_api'}), '')

    def test_a_work_with_no_ai_call_names_no_recipient(self):
        with tempfile.TemporaryDirectory() as folder:
            store = QuickStore(Path(folder) / 'state')
            job = store.enqueue('질문', 'no-recipients')
            audit = information_use.work_information_use(store, job)
            self.assertEqual(audit['sent_to']['recipients'], [])
            self.assertNotIn('내용을 받은 AI 제공자', information_use.render_korean(audit))


class ExecutedRecipients(unittest.TestCase):
    """Through the work executor: an attempt that never reached its provider names no recipient."""

    # The #825 executor fixtures, borrowed without their own tests.
    _api, _cli = provenance.RouteAttemptInputs._api, provenance.RouteAttemptInputs._cli

    def recipients(self):
        return information_use.work_information_use(self.store, self.store.jobs()[0]['id'])['sent_to']['recipients']

    def test_a_direct_api_run_the_budget_ends_before_its_first_turn_names_no_worker_recipient(self):
        calls = []

        def transport(url, body, headers):
            calls.append(url)
            return {'choices': [{'message': {'content': 'api answer'}}]}

        spend = agent_runtime.WorkBudget.spend_turn

        def refuse(budget, reserve=False):
            # The worker's own model turns are refused; the judgment reserve stays as it is.
            if not reserve:
                raise agent_runtime.ToolError(agent_runtime.WORK_TURNS_EXHAUSTED, 'turn_budget')
            return spend(budget, reserve=reserve)
        with mock.patch.object(agent_runtime.WorkBudget, 'spend_turn', refuse):
            record = self._api(transport)
        self.assertEqual(calls, [], 'nothing reached the provider')
        self.assertEqual([row['input'] for row in record['attempt_inputs']], ['not-sent'])
        self.assertEqual([row for row in self.recipients() if 'worker' in row['roles']], [])

    def test_a_direct_api_run_that_answered_names_its_host_as_received(self):
        record = self._api(lambda url, body, headers: {'choices': [{'message': {'content': 'api answer'}}]})
        self.assertEqual(record['attempt_inputs'][-1]['input'], 'sent')
        self.assertIn({'recipient': '127.0.0.1', 'roles': ['worker'], 'delivery': 'received'}, self.recipients())

    def test_a_worker_http_error_is_received_and_a_connection_error_unknown(self):
        import io
        from urllib.error import HTTPError, URLError
        from personal_agent.providers import request_json
        for error, state in ((HTTPError('http://127.0.0.1:9999/chat/completions', 500, 'x', {}, io.BytesIO(b'{}')), 'sent'),
                             (URLError(ConnectionRefusedError()), 'unknown')):
            with self.subTest(state=state), Delivery.opener(error):
                record = self._api(lambda url, body, headers: request_json(url, body, headers))
            self.assertEqual(record['attempt_inputs'][-1]['input'], state)

    def test_a_cli_attempt_that_never_launched_names_no_worker_recipient(self):
        failure = ExecutionError('binary missing', failure_class='not-installed')
        failure.meta = dict(NOT_LAUNCHED)
        self._cli(provenance._Engine(fail=failure))
        self.assertEqual([row for row in self.recipients() if 'worker' in row['roles']], [])

    def test_a_cli_attempt_whose_delivery_is_unknown_is_shown_as_unknown(self):
        launched = ExecutionError('cli exited', failure_class='engine-error')
        launched.meta = {'argv': ['codex', 'exec']}
        self._cli(provenance._Engine(fail=launched))
        workers = [row for row in self.recipients() if 'worker' in row['roles']]
        self.assertEqual(workers, [{'recipient': 'OpenAI (Codex 구독 계정)', 'roles': ['worker'], 'delivery': 'unknown'}])


class Delivery(unittest.TestCase):
    """One delivery rule for every transport: ``received`` only on response evidence."""

    def context(self):
        from personal_agent.decision import DecisionContext
        return DecisionContext('fixture', {'owner_message': '확인'})

    @staticmethod
    def opener(error):
        class Opener:
            def open(self, request, timeout=None):
                raise error
        return mock.patch('personal_agent.providers.build_opener', return_value=Opener())

    def direct(self, error):
        from personal_agent.decision import ModelDecisionEngine
        from personal_agent.providers import ModelAdapter, request_json
        audit = []
        engine = ModelDecisionEngine(ModelAdapter(request_json), lambda: ({'provider': 'openai', 'endpoint': 'https://api.openai.com/v1',
                                                                          'model': 'gpt-fixture'}, 'sk-fixture'), audit=audit.append)
        with self.opener(error):
            engine.judge(self.context(), 'q?')
        return audit[-1]['delivery']

    def test_direct_api_judgment_failures_follow_response_evidence(self):
        import io
        import socket
        from urllib.error import HTTPError, URLError
        self.assertEqual(self.direct(URLError(socket.gaierror(8, 'nodename nor servname provided'))), 'unknown',
                         'a DNS failure before connect is never received')
        self.assertEqual(self.direct(URLError(ConnectionResetError())), 'unknown')
        self.assertEqual(self.direct(TimeoutError('timed out')), 'unknown')
        for status in (401, 500):
            with self.subTest(status=status):
                error = HTTPError('https://api.openai.com/v1/responses', status, 'x', {}, io.BytesIO(b'{}'))
                self.assertEqual(self.direct(error), 'received', 'the provider answered with a status')

    def test_jev_judgment_failures_follow_response_evidence(self):
        from personal_agent.decision_adapters import JevDecisionEngine
        from personal_agent.providers import ProviderError

        def delivery(error):
            audit = []

            def transport(*args):
                raise error
            JevDecisionEngine(lambda: 'k', transport=transport, audit=audit.append).judge(self.context(), 'q?')
            return audit[-1]['delivery']
        self.assertEqual(delivery(ProviderError('unreachable', delivery='unknown')), 'unknown')
        self.assertEqual(delivery(ProviderError('unreachable', status='timeout')), 'unknown')
        self.assertEqual(delivery(ProviderError('HTTP 429', status=429)), 'received')
        audit = []
        JevDecisionEngine(lambda: '', audit=audit.append).judge(self.context(), 'q?')
        self.assertEqual(audit[-1]['delivery'], 'not_sent', 'no key: nothing left this machine')

    def test_cli_judgment_failures_follow_the_cli_output(self):
        import types
        from personal_agent.decision_adapters import SubscriptionCliDecisionEngine
        from test_decision_routes import CliRunner, cli_adapter

        def delivery(fail=None):
            audit = []
            with tempfile.TemporaryDirectory() as root:
                engine = SubscriptionCliDecisionEngine(cli_adapter(CliRunner(fail=fail), root), 'claude-code', audit=audit.append)
                engine.judge(self.context(), 'q?')
            return audit[-1]['delivery']
        self.assertEqual(delivery(), 'received', 'a structured answer is the model turn')
        self.assertEqual(delivery(lambda engine, argv: types.SimpleNamespace(returncode=1, stdout='', stderr='network error')),
                         'unknown', 'a failed run with no model turn in its output')

        def timeout(engine, argv):
            raise subprocess.TimeoutExpired(argv, 1)
        self.assertEqual(delivery(timeout), 'unknown')

    # The CLIs' own records (Claude Code stream-json, Codex exec --json ThreadEvents).
    CLAUDE_INIT = {'type': 'system', 'subtype': 'init', 'model': 'claude-fixture', 'session_id': 's'}
    CLAUDE_ASSISTANT = {'type': 'assistant', 'message': {'model': 'claude-fixture', 'role': 'assistant',
                                                         'content': [{'type': 'text', 'text': 'thinking it over'}]}}
    CLAUDE_ERROR = {'type': 'result', 'subtype': 'error_during_execution', 'is_error': True,
                    'result': 'API Error: Connection error.'}
    CODEX_START = [{'type': 'thread.started', 'thread_id': 't'}, {'type': 'turn.started'}]
    CODEX_REASONING = {'type': 'item.completed', 'item': {'id': 'i', 'type': 'reasoning', 'text': 'considering'}}
    CODEX_ERROR = {'type': 'error', 'message': 'stream disconnected before completion'}

    def cli_delivery(self, engine_id, records):
        import types
        from personal_agent.decision_adapters import SubscriptionCliDecisionEngine
        from test_decision_routes import PLAN, CliRunner, cli_adapter
        stdout = '\n'.join(json.dumps(record) for record in records)
        audit = []
        with tempfile.TemporaryDirectory() as root:
            runner = CliRunner(fail=lambda engine, argv: types.SimpleNamespace(returncode=1, stdout=stdout, stderr='crashed'))
            options = {'codex_disabled_features': PLAN} if engine_id == 'codex' else {}
            SubscriptionCliDecisionEngine(cli_adapter(runner, root), engine_id, audit=audit.append,
                                          **options).judge(self.context(), 'q?')
        return audit[-1]['delivery']

    def test_an_init_record_before_a_connection_failure_is_unknown_never_received(self):
        self.assertEqual(self.cli_delivery('claude-code', [self.CLAUDE_INIT, self.CLAUDE_ERROR]), 'unknown',
                         'the init record names a model but nothing was answered')
        self.assertEqual(self.cli_delivery('codex', [*self.CODEX_START, self.CODEX_ERROR]), 'unknown')

    def test_a_model_turn_before_a_crash_is_received(self):
        self.assertEqual(self.cli_delivery('claude-code', [self.CLAUDE_INIT, self.CLAUDE_ASSISTANT]), 'received')
        self.assertEqual(self.cli_delivery('codex', [*self.CODEX_START, self.CODEX_REASONING, self.CODEX_ERROR]), 'received')

    def test_model_turn_evidence_is_separate_from_the_reported_model(self):
        from personal_agent.bounded_execution import cli_metadata, model_turn_observed
        init = json.dumps(self.CLAUDE_INIT)
        self.assertEqual(cli_metadata('claude-code', init)['reported_model'], 'claude-fixture', 'turn provenance keeps its meaning')
        self.assertFalse(model_turn_observed('claude-code', init))
        self.assertTrue(model_turn_observed('claude-code', json.dumps({'type': 'result', 'is_error': False, 'result': 'ok'})))
        self.assertTrue(model_turn_observed('codex', json.dumps({'type': 'turn.completed', 'usage': {}})))
        self.assertFalse(model_turn_observed('grok', json.dumps(self.CLAUDE_ASSISTANT)), 'another engine is not read')


class CatalogueCombined(unittest.TestCase):
    def workers(self):
        row = {'tools': [], 'models': [], 'default_model': ''}
        return [{'id': 'a', 'available': True, **row}, {'id': 'b', 'available': True, **row},
                {'id': 'c', 'available': False, **row}]

    def test_combined_is_the_main_ai_alone_while_off_and_available_is_unchanged(self):
        off = Catalogue(self.workers(), {}, 'a')
        on = Catalogue(self.workers(), {}, 'a', together=('b', 'c'))
        self.assertEqual([row['id'] for row in off.combined()], ['a'])
        self.assertEqual([row['id'] for row in on.combined()], ['a', 'b'], 'an unavailable ticked AI is left out')
        self.assertEqual(off.available(), on.available())
        on.unrunnable.add('b')
        self.assertEqual([row['id'] for row in on.combined()], ['a'])


if __name__ == '__main__':
    unittest.main()


def test_the_together_group_is_locked_while_a_save_is_pending():
    """Each save sends the whole list, so a second box cannot be ticked before the first save lands."""
    import shutil
    import pytest
    from test_settings_ui import DOM_CHECKS, ROOT
    node = shutil.which('node')
    if not node:
        pytest.skip('node unavailable')
    checks = DOM_CHECKS.split('// #781:')[0] + r"""
const together={enabled:true,routes:['claude-code'],candidates:[
 {id:'codex',name:'Codex',destination:'',ticked:false,joinable:false,reason:'main_ai',reason_text:''},
 {id:'claude-code',name:'Claude Code',destination:'Anthropic (Claude Code 구독 계정)',ticked:true,joinable:true,reason:'',reason_text:''},
 {id:'grok',name:'Grok',destination:'xAI (Grok 구독 계정)',ticked:false,joinable:true,reason:'',reason_text:''}]};
const pending=new Promise(()=>{});
(async()=>{
 const group=ctx.togetherGroup(together);$('active-ai').append(group);
 const box=id=>group.querySelectorAll('input').find(node=>node.name==='together-'+id);
 gate={promise:pending};box('grok').checked=true;box('grok').onchange();await null;
 assert.equal(calls.length,1);
 assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body)),{enabled:true,routes:['claude-code','grok']});
 assert.equal(box('claude-code').disabled,true,'another box is locked while the save is pending');
 assert.equal(group.querySelectorAll('button').every(node=>node.disabled),true,'the switch is locked too');
 // A refused save that cannot re-render restores the controls as they were.
 gate=null;failRoute=true;const fresh=ctx.togetherGroup(together);$('active-ai').append(fresh);
 const other=fresh.querySelectorAll('input').find(node=>node.name==='together-claude-code');
 const grok=fresh.querySelectorAll('input').find(node=>node.name==='together-grok');
 grok.onchange();await new Promise(resolve=>setTimeout(resolve,0));
 assert.equal(other.disabled,false,'controls come back after a refused save');
 assert.equal(fresh.querySelectorAll('input').find(node=>node.name==='together-codex').disabled,true,'the Main AI box stays locked');
 console.log('ok');
})().catch(error=>{console.error(error);process.exit(1);});
"""
    import subprocess
    result = subprocess.run([node, '-e', checks, str(ROOT / 'app.js')], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip().endswith('ok')
