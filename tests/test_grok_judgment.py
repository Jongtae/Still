"""The Judgment AI on the Grok subscription CLI: one tool-less headless call per judgment (#1404)."""
import json
import os
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from personal_agent.bounded_execution import BoundedExecutionAdapter
from personal_agent.decision import OUTCOME_DECIDED, OUTCOME_MALFORMED, OUTCOME_UNAVAILABLE, DecisionContext
from personal_agent.decision_adapters import DECISION_SYSTEM, HEADLESS_JUDGMENT, SubscriptionCliDecisionEngine
from personal_agent.decision_qualification import qualify
from personal_agent.decision_routes import (DOCUMENTED_CLI_MODELS, FOLLOW_CANDIDATES, FOLLOW_UNAVAILABLE, RANKED_MODELS,
                                            REQUIRED_FLAGS, supported_efforts)
from test_decision_routes import oracle, parse_prompt, schema_answer


class GrokCli:
    """The CLI's headless answer: one JSON object printed over several lines, as observed on 1.0.92."""

    def __init__(self, answer=None, code=0, stderr='', stdout=''):
        self.calls, self.answer, self.code, self.stderr, self.stdout = [], answer, code, stderr, stdout

    def __call__(self, argv, cwd=None, env=None, **_kwargs):
        self.calls.append({'argv': list(argv), 'cwd': cwd, 'env': dict(env or {})})
        if self.code:
            return types.SimpleNamespace(returncode=self.code, stdout=self.stdout, stderr=self.stderr)
        schema = json.loads(argv[argv.index('--json-schema') + 1])
        purpose, facts = parse_prompt(argv[argv.index('-p') + 1])
        answer = schema_answer(schema, purpose, facts, oracle) if self.answer is None else self.answer
        record = {'text': json.dumps(answer), 'stopReason': 'end_turn', 'usage': {'input_tokens': 9}, 'num_turns': 1,
                  'modelUsage': {'grok-fixture-build': {'inputTokens': 9}}}
        if answer != 'no-structured-output':
            record['structuredOutput'] = answer
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(record, indent=2), stderr='')


class GrokJudgment(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.home = self.root / 'owner-home'
        (self.home / '.grok').mkdir(parents=True)
        self.login = self.home / '.grok' / 'auth.json'
        self.login.write_text('{"fixture": "not a credential"}', encoding='utf-8')
        patcher = patch.object(Path, 'home', return_value=self.home)
        patcher.start()
        self.addCleanup(patcher.stop)

    def engine(self, cli, **kwargs):
        self.audit = []
        adapter = BoundedExecutionAdapter(finder=lambda name: f'/fixture/bin/{name}', runner=cli,
                                          runtime_root=self.root / 'runs')
        return SubscriptionCliDecisionEngine(adapter, 'grok', audit=self.audit.append, **kwargs)

    def judge(self, cli, **kwargs):
        return self.engine(cli, **kwargs).judge(DecisionContext('parked-work-withdrawal', {'owner_message': '취소해줘'}),
                                                'withdrawn?')

    def test_a_judgment_is_one_headless_call_with_no_tools_and_an_isolated_home(self):
        cli = GrokCli()
        decision = self.judge(cli, model='grok-4.5', model_policy='explicit', effort='low')
        self.assertEqual((decision.outcome, decision.answer), (OUTCOME_DECIDED, True))
        [call] = cli.calls
        argv = call['argv']
        self.assertEqual(argv[:2], ['/fixture/bin/grok', '-p'])
        self.assertEqual(argv[argv.index('--tools') + 1], '', 'no built-in tool is offered')
        for flag in ('--disable-web-search', '--no-memory', '--no-subagents', '--no-plan'):
            self.assertIn(flag, argv)
        self.assertEqual((argv[argv.index('--max-turns') + 1], argv[argv.index('--permission-mode') + 1]), ('1', 'dontAsk'))
        self.assertEqual(argv[argv.index('--system-prompt-override') + 1], DECISION_SYSTEM)
        self.assertNotIn(DECISION_SYSTEM, argv[2], 'the system prompt goes in its own flag, not twice')
        self.assertEqual((argv[argv.index('--model') + 1], argv[argv.index('--reasoning-effort') + 1]), ('grok-4.5', 'low'))
        # Every flag sent is one the capability check requires the CLI's own help to declare.
        sent = {part for part in argv if part.startswith('--')} - {'--model', '--reasoning-effort'}
        self.assertEqual(sent - set(REQUIRED_FLAGS['grok']), set())
        # The call's own empty home; only the path of the CLI's login file is handed over.
        env, run_dir = call['env'], Path(call['cwd'])
        self.assertEqual((env['HOME'], env['GROK_HOME'], env['GROK_AUTH_PATH']),
                         (str(run_dir), str(run_dir / '.grok'), str(self.login)))
        self.assertEqual(set(env) - {'HOME', 'PATH', 'LANG', 'PYTHONPATH', 'GROK_HOME', 'GROK_AUTH_PATH',
                                     'GROK_DISABLE_AUTOUPDATER'}, set())
        self.assertEqual((self.audit[-1]['engine'], self.audit[-1]['requested_model'], self.audit[-1]['route']),
                         ('grok', 'grok-4.5', 'subscription_cli'))

    def test_no_model_or_effort_sends_neither_flag(self):
        cli = GrokCli()
        self.judge(cli)
        self.assertEqual({'--model', '--reasoning-effort'} & set(cli.calls[0]['argv']), set())

    def test_an_answer_without_structured_output_is_malformed_never_guessed_from_text(self):
        self.assertEqual(self.judge(GrokCli(answer='no-structured-output')).outcome, OUTCOME_MALFORMED)
        self.assertEqual(self.judge(GrokCli(answer=['not', 'an', 'object'])).outcome, OUTCOME_MALFORMED)

    def test_a_signed_out_cli_and_a_missing_login_file_are_unavailable_with_the_reason(self):
        signed_out = self.judge(GrokCli(code=1, stderr='Error: Not signed in. To authenticate without a browser, run:'))
        self.assertEqual((signed_out.outcome, self.audit[-1]['failure']), (OUTCOME_UNAVAILABLE, 'auth'))
        self.login.unlink()
        cli = GrokCli()
        self.assertEqual(self.judge(cli).outcome, OUTCOME_UNAVAILABLE)
        self.assertEqual(cli.calls, [], 'without the login file the CLI is not run')

    def test_a_spent_balance_is_a_usage_limit_with_its_status(self):
        # #1431: the CLI's own output when the Grok Build balance is spent (1.0.92, observed 2026-12-01):
        # a one-line JSON error record on stdout, the same text over several lines on stderr.
        body = json.dumps({'message': 'API error (status 402 Payment Required): Grok Build usage balance exhausted',
                           'http_status': 402}, indent=2)
        cli = GrokCli(code=1, stdout=json.dumps({'type': 'error', 'message': 'Internal error: ' + body, 'cwd': '/x'}),
                      stderr='Error: Internal error: ' + body + '\n')
        decision = self.judge(cli)
        self.assertEqual((decision.outcome, self.audit[-1]['failure']), (OUTCOME_UNAVAILABLE, 'usage-limit'))
        self.assertEqual(self.audit[-1].get('provider_status'), 402)

    def test_the_qualification_suite_passes_through_this_engine(self):
        result = qualify(self.engine(GrokCli(), model='grok-4.5', model_policy='explicit'))
        self.assertTrue(result['qualified'], result)

    def test_a_side_answer_never_goes_to_an_api_connection_kept_from_before_the_switch(self):
        from personal_agent.providers import ModelAdapter
        from personal_agent.quickstart_service import AgentService
        from personal_agent.quickstart_store import QuickStore
        from personal_agent.subscription_engines import SubscriptionEngines
        sent = []
        store = QuickStore(self.root / 'state')
        cli = GrokCli()
        adapter = BoundedExecutionAdapter(finder=lambda name: f'/fixture/bin/{name}', runner=cli, runtime_root=self.root / 'runs')
        service = AgentService(store, adapter=ModelAdapter(lambda *args: sent.append(args) or {'choices': [{'message': {'content': 'x'}}]}),
                               subscription_engines=SubscriptionEngines(finder=lambda name: f'/fixture/bin/{name}', clock=lambda: 1),
                               execution_adapter=adapter)
        # A verified API connection, then the owner switches the Main AI to the subscription engine.
        store.put('model', {'provider': 'openai', 'endpoint': 'https://api.openai.com/v1', 'model': 'gpt-fixture'})
        store.secret('model_key', 'kept-api-key-fixture')
        store.put('model_test', {'ok': True, 'tools_ok': True})
        store.put('subscription_engine', {'id': 'grok'})
        self.assertEqual(service.main_ai.current(), 'grok')
        store.put('decision_route', {'transport': 'off'})
        self.assertIsNone(service.decision_routes.main_answer_engine(), 'no judgment route on the engine: no side lane')
        # A Main AI id this module has no tool-less path for is the same: never the kept API connection.
        with patch.object(service.main_ai, 'current', return_value='some-future-engine'):
            self.assertIsNone(service.decision_routes.main_answer_engine())
        self.assertEqual(sent, [])

    def test_the_route_tables_offer_the_engine_with_documented_models_and_efforts(self):
        self.assertEqual(FOLLOW_CANDIDATES['grok']['candidates'], list(RANKED_MODELS['grok']))
        self.assertNotIn('grok', FOLLOW_UNAVAILABLE)
        self.assertTrue(set(RANKED_MODELS['grok']) <= set(DOCUMENTED_CLI_MODELS['grok']))
        self.assertEqual(supported_efforts('grok', 'grok-4.5'), ('low', 'medium', 'high'))
        self.assertEqual(supported_efforts('grok', 'unknown-model'), ())
        self.assertEqual(set(HEADLESS_JUDGMENT), {'grok'})


if __name__ == '__main__':
    unittest.main()
