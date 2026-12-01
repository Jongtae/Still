"""PRESENCE-SETTINGS-02 / #619: Main AI chooser, per-provider keys, follow_main.

Evidence class: deterministic unit tests with a fixture HTTP transport shaped
after the OpenAI chat-completions and Anthropic messages responses, a fixture
subscription-engine finder and a fake execution adapter.  No live provider,
CLI, account or credential is used.
"""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from personal_agent.bounded_execution import ExecutionResult
from personal_agent.decision import OUTCOME_DECIDED, DecisionContext, UnavailableDecisionEngine
from personal_agent.decision_routes import DecisionRouteError, MODE_FOLLOW
from personal_agent.main_ai import MainAiError
from personal_agent.providers import ModelAdapter
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.subscription_engines import SubscriptionEngines
from personal_agent.decision_qualification import CASE_IDS
from test_decision_routes import CliRunner, careless, cli_adapter, oracle, parse_prompt, schema_answer
from test_openai_responses_994 import responses_reply

OPENAI_KEY = 'sk-fixture-openai-0001'
ANTHROPIC_KEY = 'ak-fixture-anthropic-0001'


class Transport:
    """Answers the connection probe and one `decide` call, per destination."""

    def __init__(self):
        self.calls = []
        self.refuse = set()  # hostnames that answer HTTP 401
        self.refuse_decide = set()  # hostnames that answer the probe but not a judgment
        self.careless = set()  # models that answer every judgment carelessly (never qualify, #679)

    def __call__(self, url, body, headers=None, timeout=60):
        from urllib.parse import urlsplit
        from personal_agent.providers import ProviderError
        host = urlsplit(url).hostname
        self.calls.append({'host': host, 'model': body.get('model'), 'headers': dict(headers or {})})
        if host in self.refuse:
            raise ProviderError('HTTP 401', status=401)
        tools = body.get('tools') or []
        name = (tools[0].get('function') or {}).get('name') if tools and 'function' in tools[0] else \
            (tools[0].get('name') if tools else None)
        if name == 'decide' and host in self.refuse_decide:
            raise ProviderError('HTTP 401', status=401)
        if name == 'decide':
            # #679: the Judgment AI is qualified with the synthetic suite, so
            # judgments are answered by the shared fixture oracle.
            last = body['input' if url.endswith('/responses') else 'messages'][-1]['content']
            text = last if isinstance(last, str) else ' '.join(part.get('text', '') for part in last)
            schema = (tools[0]['parameters'] if url.endswith('/responses') else
                      tools[0]['function']['parameters'] if 'function' in tools[0] else tools[0]['input_schema'])
            purpose, facts = parse_prompt(text)
            arguments = schema_answer(schema, purpose, facts, careless if body.get('model') in self.careless else oracle)
        elif name:
            arguments = {}
        if url.endswith('/v1/messages'):
            if not name:
                return {'model': body['model'], 'content': [{'type': 'text', 'text': 'ok'}]}
            return {'model': body['model'], 'content': [{'type': 'tool_use', 'id': 't1', 'name': name, 'input': arguments}]}
        if url.endswith('/responses'):
            message = ({'tool_calls': [{'id': 'c1', 'type': 'function',
                        'function': {'name': name, 'arguments': json.dumps(arguments)}}]} if name else {'content': 'ok'})
            return responses_reply(message, body['model'])
        if not name:
            return {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'content': 'ok'}}]}
        return {'model': body['model'], 'choices': [{'message': {'role': 'assistant', 'tool_calls': [
            {'id': 'c1', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(arguments)}}]}}]}


class _Engine:
    def __init__(self):
        self.calls = 0
        self.kwargs = []

    def execute(self, engine, prompt, tools, **kwargs):
        self.calls += 1
        self.kwargs.append(dict(kwargs))
        return ExecutionResult('engine answer', engine, 0)

    def login_status(self, engine_id, binary=None):
        return {'state': 'signed-in'}


class MainAiRouteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'state'
        self.transport = Transport()
        self.service = self._service()
        self.store = self.service.store

    def _service(self):
        service = AgentService(QuickStore(self.root), adapter=ModelAdapter(self.transport),
                               subscription_engines=SubscriptionEngines(finder=lambda _: '/runtime/cli', clock=lambda: 1),
                               execution_adapter=_Engine())
        # #685: the claimed qualification job runs synchronously in the test.
        service.decision_routes.spawn = lambda run: run()
        # #472: equal measured latency, so fastest_qualified falls back to the ranked order.
        service.decision_routes.timer = lambda: 0.0
        return service

    def _activate(self, body):
        """The Main AI switch, then one work-loop tick of the queued qualification (#685).

        The switch itself returns before any qualification call; the job's
        result stands in for the former synchronous ``judgment``.
        """
        result = self.service.activate_main_ai(body)
        if result['judgment']['state'] != 'queued':
            return result
        self.assertEqual(result['decision_route']['qualification']['state'], 'queued')
        self.assertTrue(self.service.run_due_qualification())
        job = self.service.decision_routes.qualification()
        return {**result, 'judgment': job.get('result') or {'state': job['state'], 'failure': job.get('failure')},
                'decision_route': self.service.decision_routes.status(), 'job': job}

    def _save(self, provider, key):
        return self.service.save_main_ai_key({'provider': provider, 'key': key})

    def test_model_choices_probe_and_commit(self):
        from unittest.mock import patch
        from personal_agent.main_ai import MAIN_AI_CHOICES, API_ROUTES
        self.store.put('decision_route', {'transport': 'off'})
        self._save('openai', OPENAI_KEY)
        with patch.object(self.service, 'probe_model', wraps=self.service.probe_model) as probe:
            self._activate({'route': 'openai', 'model_mode': 'pinned', 'model': 'gpt-6.2-sol', 'effort': 'high'})
            self.assertEqual(probe.call_args.args[0]['effort'], 'high')
        self.assertEqual(self.store.config(MAIN_AI_CHOICES)['openai'], {'mode': 'pinned', 'effort': 'high'})
        before = {key: self.store.config(key) for key in ('model', MAIN_AI_CHOICES, 'subscription_engine')}
        self.transport.refuse.add('api.openai.com')
        with self.assertRaises(MainAiError):
            self._activate({'route': 'openai', 'model_mode': 'auto', 'effort': 'low'})
        self.assertEqual(before, {key: self.store.config(key) for key in before})
        self.transport.refuse.clear()
        result = self._activate({'route': 'openai', 'model_mode': 'auto', 'model': 'ignored-model', 'effort': 'medium'})
        row = next(row for row in result['main_ai']['routes'] if row['id'] == 'openai')
        self.assertEqual((row['model_mode'], row['model'], row['default_model'], row['effort']),
                         ('auto', API_ROUTES['openai']['model'], 'gpt-6.2-sol', 'medium'))
        self.assertEqual(self.store.config('model')['effort'], 'medium')
        self._activate({'route': 'codex', 'model_mode': 'pinned', 'model': 'fixture-model', 'effort': 'high'})
        self.assertEqual(self.service.main_ai.subscription_effort('codex'), 'high')
        self.store.enqueue('fixture work', 'owner-effort')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.service.execution_adapter.kwargs[-1]['effort'], 'high')
        result = self._activate({'route': 'codex', 'model_mode': 'auto', 'effort': ''})
        row = next(row for row in result['main_ai']['routes'] if row['id'] == 'codex')
        self.assertEqual((row['model_mode'], row['model'], row['default_model'], row['effort']), ('auto', '', '', ''))

    def test_invalid_choices_change_nothing(self):
        from unittest.mock import patch
        from personal_agent.main_ai import MAIN_AI_CHOICES
        self._activate({'route': 'codex', 'model': 'fixture-model', 'effort': 'high'})
        before = {key: self.store.config(key) for key in (MAIN_AI_CHOICES, 'subscription_engine_models', 'subscription_engine', 'model')}
        for body in ({'model_mode': 'bad'}, {'model_mode': None}, {'effort': 'bad'}, {'effort': None},
                     {'model_mode': 'pinned'}, {'model_mode': 'pinned', 'model': 'a b'}):
            with self.subTest(body=body), self.assertRaises(MainAiError):
                self._activate({'route': 'codex', **body})
            self.assertEqual(before, {key: self.store.config(key) for key in before})
        with patch.object(self.service, 'connect_subscription_engine', side_effect=ValueError('fixture refused')):
            with self.assertRaises(MainAiError):
                self._activate({'route': 'codex', 'model_mode': 'auto', 'effort': 'low'})
        self.assertEqual(before, {key: self.store.config(key) for key in before})
        with patch.object(self.service, 'isolated_engine_adapter', object()):
            with self.assertRaises(MainAiError):
                self._activate({'route': 'codex', 'model_mode': 'auto', 'effort': 'high'})
        self.assertEqual(before, {key: self.store.config(key) for key in before})

    def test_switch_without_model_fields_keeps_saved_choice(self):
        # `/ai codex` names no model or effort: the pinned model and effort stay.
        self.store.put('decision_route', {'transport': 'off'})
        self._activate({'route': 'codex', 'model_mode': 'pinned', 'model': 'fixture-model', 'effort': 'high'})
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        self._activate({'route': 'codex'})
        rows = {row['id']: row for row in self.service.main_ai.status()['routes']}
        self.assertEqual((rows['codex']['model_mode'], rows['codex']['model'], rows['codex']['effort']),
                         ('pinned', 'fixture-model', 'high'))

    def test_legacy_model_modes_are_inferred_without_writes(self):
        from personal_agent.main_ai import MAIN_AI_CHOICES
        self.store.put('subscription_engine_models', {'codex': 'fixture-model'})
        self.store.put('model', {'provider': 'openai', 'endpoint': 'https://api.openai.com/v1', 'model': 'legacy-model'})
        rows = {row['id']: row for row in self.service.main_ai.status()['routes']}
        self.assertEqual((rows['codex']['model_mode'], rows['openai']['model_mode'], rows['anthropic']['model_mode']),
                         ('pinned', 'pinned', 'auto'))
        self.assertIsNone(self.store.config(MAIN_AI_CHOICES))

    # -- AC4 per-provider keys -------------------------------------------------
    def test_keys_are_stored_per_provider_and_never_returned(self):
        self._save('openai', OPENAI_KEY)
        status = self._save('anthropic', ANTHROPIC_KEY)
        self.assertEqual(self.store.secret('api_key:openai'), OPENAI_KEY)
        self.assertEqual(self.store.secret('api_key:anthropic'), ANTHROPIC_KEY)
        routes = {row['id']: row for row in status['routes']}
        self.assertTrue(routes['openai']['key']['saved'] and routes['anthropic']['key']['saved'])
        self.assertIsNotNone(routes['openai']['key']['saved_at'])
        self.assertFalse(routes['openrouter']['key']['saved'])
        dumped = json.dumps(self.service.settings())
        self.assertNotIn(OPENAI_KEY, dumped)
        self.assertNotIn(ANTHROPIC_KEY, dumped)
        self.assertNotIn('fixture-openai', dumped)  # no partial value either

    def test_saving_a_key_never_switches(self):
        self.service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self._save('openai', OPENAI_KEY)
        self.assertEqual(self.service.main_ai.current(), 'codex')
        self.assertEqual(self.store.secret('model_key'), '')
        self.assertEqual(self.transport.calls, [])

    def test_migration_moves_model_key_into_its_provider_slot_exactly_once(self):
        self.store.put('model', {'provider': 'openai', 'endpoint': 'https://api.openai.com/v1', 'model': 'gpt-4o-mini'})
        self.store.secret('model_key', OPENAI_KEY)
        self.assertTrue(self.service.main_ai.migrate())
        self.assertEqual(self.store.secret('api_key:openai'), OPENAI_KEY)
        # Survives a restart and never runs twice.
        restarted = self._service()
        self.store.secret('model_key', 'sk-typed-later')
        self.assertFalse(restarted.main_ai.migrate())
        self.assertEqual(self.store.secret('api_key:openai'), OPENAI_KEY)

    def test_migration_does_not_attribute_a_local_or_unknown_endpoint(self):
        self.store.put('model', {'provider': 'compatible', 'endpoint': 'https://example.test/v1', 'model': 'm'})
        self.store.secret('model_key', 'k-other')
        self.service.main_ai.migrate()
        for slot in ('openai', 'anthropic', 'openrouter', 'xai'):
            self.assertEqual(self.store.secret(f'api_key:{slot}'), '')

    # -- AC5 probe-and-switch ------------------------------------------------
    def test_confirm_and_use_probes_then_switches_work_and_judgment(self):
        self.service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self._save('anthropic', ANTHROPIC_KEY)
        result = self._activate({'route': 'anthropic'})
        self.assertEqual(self.service.main_ai.current(), 'anthropic')
        self.assertEqual(self.store.secret('model_key'), ANTHROPIC_KEY)
        self.assertTrue(self.service.model_ready())
        # AC7: the following Judgment AI moved to Anthropic's light model.
        self.assertEqual(result['judgment'], {'state': 'active'})
        active = result['decision_route']['active']
        self.assertEqual((active['source'], active['destination'], active['requested_model']),
                         ('follow', 'api.anthropic.com', 'claude-haiku-5-5'))
        self.assertTrue(active['available'])
        self.assertEqual({call['host'] for call in self.transport.calls}, {'api.anthropic.com'})

    def test_xai_route_switches_work_and_a_following_judgment_to_api_x_ai(self):
        # #1386: the xAI route is table data over the compatible transport.
        self._save('xai', 'xai-fixture-key-0001')
        self.assertEqual(self.service.main_ai.current(), '')      # saving a key never switches
        result = self._activate({'route': 'xai'})
        self.assertEqual(self.service.main_ai.current(), 'xai')
        self.assertEqual(self.store.config('model'),
                         {'provider': 'compatible', 'endpoint': 'https://api.x.ai/v1', 'model': 'grok-4.7'})
        self.assertEqual(self.store.secret('model_key'), 'xai-fixture-key-0001')
        active = result['decision_route']['active']
        self.assertEqual((active['source'], active['destination'], active['requested_model']),
                         ('follow', 'api.x.ai', 'grok-4.3'))
        self.assertEqual({call['host'] for call in self.transport.calls}, {'api.x.ai'})
        self.assertEqual({call['headers'].get('Authorization') for call in self.transport.calls},
                         {'Bearer xai-fixture-key-0001'})
        self.assertNotIn('xai-fixture-key-0001', self.service._redact_provenance('k xai-fixture-key-0001 k'))
        # #1396: Settings reports the route's own search exactly when the runtime has it.
        from personal_agent.search_providers import native_route
        self.assertEqual(native_route(self.store.config('model')), ('xai', ''))
        search = {row['id']: row for row in self.service.main_ai.status()['routes']}['xai']['agency']['search']
        self.assertEqual((search['available'], search['reason']), (True, ''))

    def test_failed_probe_keeps_previous_main_and_judgment(self):
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        judgment_before = self.store.config('decision_route')
        self._save('anthropic', ANTHROPIC_KEY)
        self.transport.refuse.add('api.anthropic.com')
        with self.assertRaisesRegex(MainAiError, '그대로'):
            self._activate({'route': 'anthropic'})
        self.assertEqual(self.service.main_ai.current(), 'openai')
        self.assertEqual(self.store.secret('model_key'), OPENAI_KEY)
        self.assertEqual(self.store.config('decision_route'), judgment_before)
        check = {row['id']: row for row in self.service.main_ai.status()['routes']}['anthropic']['check']
        self.assertEqual((check['state'], bool(check['checked_at'])), ('failed', True))

    def test_missing_key_is_refused_without_a_call(self):
        with self.assertRaisesRegex(MainAiError, '키'):
            self._activate({'route': 'openrouter'})
        self.assertEqual(self.transport.calls, [])

    def test_removing_the_active_key_needs_attention_without_fallback(self):
        self._save('openai', OPENAI_KEY)
        self._save('anthropic', ANTHROPIC_KEY)
        self._activate({'route': 'openai'})
        self._save('openai', '')
        self.assertEqual(self.service.main_ai.current(), 'openai')
        self.assertFalse(self.service.model_ready())
        self.assertEqual(self.store.secret('model_key'), '')
        self.assertEqual(self.store.secret('api_key:anthropic'), ANTHROPIC_KEY)
        # The following Judgment AI does not borrow any other key.
        self.assertIsNone(self.service.decision_routes._follow_resolve(self.store.config('decision_route')))

    def test_a_newly_saved_key_reaches_neither_work_nor_judgment_before_confirm(self):
        # #643 review P2-1: the Judgment AI uses the Main AI's probed key.
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        self._save('openai', 'sk-fixture-openai-NEW')
        self.assertTrue({row['id']: row for row in self.service.main_ai.status()['routes']}['openai']['key']['pending'])
        before = len(self.transport.calls)
        decision = self.service.decision_engine.choose(DecisionContext('p', {'a': 'b'}), ('retry', 'x'), 'q')
        self.assertEqual(decision.outcome, OUTCOME_DECIDED)
        used = [call['headers'].get('Authorization') for call in self.transport.calls[before:]]
        self.assertEqual(used, ['Bearer ' + OPENAI_KEY])

    def test_pending_and_inactive_provider_keys_are_redacted_from_provenance(self):
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        self._save('openai', 'pending-fixture-openai-0002')   # saved, not confirmed
        self._save('anthropic', ANTHROPIC_KEY)              # inactive provider
        self.store.secret('api_key:openrouter', 'or-fixture-openrouter-0001')
        text = 'a pending-fixture-openai-0002 b ak-fixture-anthropic-0001 c or-fixture-openrouter-0001 d ' + OPENAI_KEY
        redacted = self.service._redact_provenance(text)
        for secret in ('pending-fixture-openai-0002', ANTHROPIC_KEY, 'or-fixture-openrouter-0001', OPENAI_KEY):
            self.assertNotIn(secret, redacted)

    # -- AC6 re-check without switching ----------------------------------------
    def test_check_reprobes_current_without_switching(self):
        self._save('openai', OPENAI_KEY)
        self._save('anthropic', ANTHROPIC_KEY)
        self._activate({'route': 'openai'})
        before = len(self.transport.calls)
        status = self.service.check_main_ai()['main_ai']
        self.assertEqual(status['current'], 'openai')
        self.assertEqual(status['last_check']['state'], 'ok')
        self.assertGreater(len(self.transport.calls), before)
        self.assertEqual({call['host'] for call in self.transport.calls[before:]}, {'api.openai.com'})

    # -- AC7 no fallback on a failed judgment probe -------------------------------
    def test_failed_follow_probe_leaves_judgment_needing_attention(self):
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        self._save('anthropic', ANTHROPIC_KEY)
        self.transport.refuse_decide.add('api.anthropic.com')
        result = self._activate({'route': 'anthropic'})
        self.assertEqual(self.service.main_ai.current(), 'anthropic')
        self.assertEqual(result['judgment']['state'], 'attention')
        # #685: the previous row stays until a qualification passes; resolved
        # for the previous Main AI, it is stale and answers nothing.
        row = self.store.config('decision_route')
        self.assertEqual((row['mode'], row['main'], row['transport']), (MODE_FOLLOW, 'openai', 'direct_api'))
        self.assertEqual((result['job']['state'], result['job']['failure']), ('failed', 'no-qualified-candidate'))
        self.assertFalse(result['decision_route']['active']['available'])
        effective = result['decision_route']['effective']
        self.assertEqual(effective['state'], 'attention')
        self.assertIn('적격 모델 없음', effective['text'])
        # No judgment reaches OpenAI (the previous route) or any other host.
        calls = len(self.transport.calls)
        decision = self.service.decision_engine.choose(DecisionContext('p', {'a': 'b'}), ('x', 'y'), 'q')
        self.assertNotEqual(decision.outcome, OUTCOME_DECIDED)
        self.assertEqual(len(self.transport.calls), calls)

    def test_stale_follow_row_is_unavailable_after_a_legacy_switch(self):
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        # A legacy/other path switches the Work route without re-resolving.
        self.service.connect_subscription_engine({'engine': 'claude-code', 'officially_authenticated': True})
        self.assertIsInstance(self.service.decision_routes.engine(), UnavailableDecisionEngine)
        active = self.service.decision_routes.status()['active']
        self.assertTrue(active['stale'])
        self.assertFalse(active['available'])

    def test_explicit_judgment_is_not_changed_by_a_main_switch(self):
        self._save('anthropic', ANTHROPIC_KEY)
        self.store.put('decision_route', {'transport': 'off'})
        result = self._activate({'route': 'anthropic'})
        self.assertEqual(result['judgment']['state'], 'unchanged')
        self.assertEqual(self.store.config('decision_route'), {'transport': 'off'})
        self.assertEqual(result['decision_route']['mode'], 'off')

    # -- AC8 (#679): Codex is followed under the strict profile ---------------------
    def test_codex_main_is_followable_and_a_failed_strict_check_needs_attention(self):
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        calls = len(self.transport.calls)
        result = self._activate({'route': 'codex'})
        self.assertEqual(self.service.main_ai.current(), 'codex')
        route = result['decision_route']
        self.assertTrue(route['follow']['available'])
        self.assertEqual((route['follow']['transport'], route['follow']['model_policy'], route['follow']['candidates']),
                         ('subscription_cli', 'fastest_qualified', ['gpt-6-luna', 'gpt-5.6-luna', 'gpt-5.6-terra']))
        # The fake execution adapter here cannot run the strict qualification:
        # the follow row needs attention, and nothing falls back to OpenAI.
        self.assertEqual(result['judgment']['state'], 'attention')
        self.assertFalse(route['active']['available'])
        self.assertEqual(route['effective']['state'], 'attention')
        decision = self.service.decision_engine.choose(DecisionContext('p', {'a': 'b'}), ('x', 'y'), 'q')
        self.assertNotEqual(decision.outcome, OUTCOME_DECIDED)
        self.assertEqual(len(self.transport.calls), calls, 'no judgment reached api.openai.com')

    def test_claude_code_follow_uses_the_ranked_list(self):
        seen = []

        def fake_cli(body, extra=None):
            seen.append((body, extra))
            raise DecisionRouteError('fixture: not qualified')
        self.service.decision_routes._activate_cli = fake_cli
        result = self._activate({'route': 'claude-code'})
        # No explicit candidates: activation qualifies the ranked list
        # (haiku, then sonnet), filtered by its own capability check.
        self.assertEqual(seen, [({'engine': 'claude-code', 'model_policy': 'fastest_qualified'},
                                 {'mode': MODE_FOLLOW, 'main': 'claude-code'})])
        self.assertEqual(result['judgment']['state'], 'attention')
        self.assertIsNone(self.store.config('decision_route'), 'the previous (default) route is kept (#685)')
        self.assertEqual(result['decision_route']['follow']['candidates'], ['haiku', 'sonnet'])

    # -- #679/#472: API follow defaults are the fastest qualified ranked model ---
    def test_openai_follow_defaults_to_the_fastest_qualified_model(self):
        self._save('openai', OPENAI_KEY)
        result = self._activate({'route': 'openai'})
        active = result['decision_route']['active']
        self.assertEqual((active['model_policy'], active['requested_model'], active['destination']),
                         ('fastest_qualified', 'gpt-6-luna', 'api.openai.com'), 'equal speed: the ranked order decides')
        self.assertEqual(active['qualification']['model'], 'gpt-6-luna')
        for model in ('gpt-6-luna', 'gpt-6.1-terra'):
            judged = [call for call in self.transport.calls if call['model'] == model]
            self.assertGreaterEqual(len(judged), len(CASE_IDS), 'the full suite on every candidate, not a single probe')
        self.assertEqual([row['model'] for row in active['qualification']['compared']], ['gpt-6-luna', 'gpt-6.1-terra'])
        self.assertEqual(result['decision_route']['effective']['text'], '기본 AI(OpenAI API)를 따라가는 중 — gpt-6-luna, 검증됨')

    def test_openai_follow_tries_the_next_ranked_model_only_when_the_first_fails(self):
        self._save('openai', OPENAI_KEY)
        self.transport.careless.add('gpt-6-luna')
        active = self._activate({'route': 'openai'})['decision_route']['active']
        self.assertEqual(active['requested_model'], 'gpt-6.1-terra')
        self.transport.careless.add('gpt-6.1-terra')
        self.store.put('decision_route', None)
        result = self._activate({'route': 'openai'})
        self.assertEqual((result['judgment']['state'], result['judgment']['failure']), ('attention', 'no-qualified-candidate'))
        self.assertIsNone(self.store.config('decision_route'), 'no other model, key or route (#685: row unchanged)')

    def test_anthropic_follow_defaults_to_haiku(self):
        self._save('anthropic', ANTHROPIC_KEY)
        active = self._activate({'route': 'anthropic'})['decision_route']['active']
        self.assertEqual((active['model_policy'], active['requested_model']), ('fastest_qualified', 'claude-haiku-5-5'))

    def test_explicit_follow_failure_keeps_previous_judgment(self):
        self._save('openai', OPENAI_KEY)
        self._activate({'route': 'openai'})
        self.store.put('decision_route', {'transport': 'off'})
        self.transport.refuse_decide.add('api.openai.com')
        # #760: the request returns at once; the background job fails and the row stays.
        status = self.service.activate_decision_route({'transport': MODE_FOLLOW})
        self.assertEqual(status['qualification']['state'], 'queued')
        self.assertEqual(status['effective']['state'], 'checking')
        self.assertTrue(self.service.run_due_qualification())
        self.assertEqual(self.store.config('decision_route'), {'transport': 'off'})
        status = self.service.decision_routes.status()
        self.assertEqual(status['qualification']['state'], 'failed')
        self.assertEqual(status['effective']['state'], 'off')
        self.assertIn('적격 모델 없음', status['effective']['note'])

    # -- #679: the Work route passes the owner's CLI model -------------------------
    def test_subscription_main_model_is_saved_shown_and_passed_to_work(self):
        status = self._activate({'route': 'codex', 'model': 'gpt-5.6-luna'})['main_ai']
        codex = next(row for row in status['routes'] if row['id'] == 'codex')
        self.assertEqual(codex['model'], 'gpt-5.6-luna')
        self.assertIn('~/.codex/config.toml', codex['model_note'], 'Settings says the owner config model is not used')
        self.assertEqual(next(row for row in status['routes'] if row['id'] == 'claude-code')['model_note'], '')
        self.store.enqueue('do work', 'work-model-1')
        self.assertTrue(self.service.run_one())
        self.assertEqual(self.service.execution_adapter.kwargs[-1].get('model'), 'gpt-5.6-luna')
        # An empty model clears the choice: the CLI's own default, no --model.
        self._activate({'route': 'codex', 'model': ''})
        self.assertEqual(self.service.main_ai.subscription_model('codex'), '')
        self.store.enqueue('do more work', 'work-model-2')
        self.assertTrue(self.service.run_one())
        self.assertNotIn('model', self.service.execution_adapter.kwargs[-1])

    def test_the_isolated_sidecar_takes_no_work_model_so_it_is_hidden_refused_and_never_ignored(self):
        # #679 review P1: the sidecar's closed contract (prompt, engine, bearer,
        # task id) carries no model; nothing may silently drop the owner's choice.
        from personal_agent.isolated_mcp_proxy import TaskCapabilityRegistry
        from personal_agent.isolated_engine_sidecar import IsolatedEngineSidecar, SidecarError

        class Isolated:
            def __init__(self):
                self.calls = []

            def issue_task_token(self, **kwargs):
                import secrets
                return secrets.token_urlsafe(32)

            def execute(self, **kwargs):
                self.calls.append(kwargs)
                return 'isolated answer'
        # A Work model saved before isolation was configured.
        self._activate({'route': 'codex', 'model': 'gpt-5.6-luna'})
        isolated = Isolated()
        service = AgentService(self.store, adapter=ModelAdapter(self.transport),
                               subscription_engines=SubscriptionEngines(finder=lambda _: '/runtime/cli', clock=lambda: 1),
                               execution_adapter=_Engine(), isolated_engine_adapter=isolated,
                               isolated_mcp_registry=TaskCapabilityRegistry())
        codex = next(row for row in service.main_ai.status()['routes'] if row['id'] == 'codex')
        self.assertFalse(codex['model_selectable'])
        self.assertEqual(codex['model'], 'gpt-5.6-luna', 'the stored choice stays visible')
        self.assertIn('격리 런타임', codex['model_note'])
        job = self.store.enqueue('do work', 'isolated-work-model')
        service.run_one()
        self.assertEqual(isolated.calls, [], 'the Work is refused, not run on the CLI default')
        self.assertEqual(self.store.job(job)['status'], 'failed')
        self.assertIn('작업 모델', self.store.job(job)['error'] or '')
        with self.assertRaisesRegex(MainAiError, '격리 런타임'):
            service.activate_main_ai({'route': 'codex', 'model': 'gpt-5.6-terra'})
        service.activate_main_ai({'route': 'codex', 'model': ''})
        self.assertEqual(service.main_ai.subscription_model('codex'), '')
        second = self.store.enqueue('do more work', 'isolated-work-model-2')
        service.run_one()
        self.assertEqual(len(isolated.calls), 1, self.store.job(second))
        self.assertNotIn('model', isolated.calls[0])
        # The sidecar itself still refuses any extra request field.
        sidecar = IsolatedEngineSidecar('http://engine-callback.invalid/mcp')
        with self.assertRaises(SidecarError):
            sidecar._validate({'prompt': 'p', 'engine_id': 'codex', 'token': 't', 'task_id': 'j', 'model': 'gpt-5.6-luna'})

    def test_a_malformed_work_model_changes_nothing(self):
        self._activate({'route': 'claude-code', 'model': 'sonnet'})
        with self.assertRaisesRegex(MainAiError, '그대로'):
            self._activate({'route': 'codex', 'model': '--dangerously-bypass-approvals-and-sandbox'})
        self.assertEqual(self.service.main_ai.current(), 'claude-code')
        self.assertEqual(self.service.main_ai.subscription_model('claude-code'), 'sonnet')
        self.assertEqual(self.service.main_ai.subscription_model('codex'), '')

    # -- AC9 / AC11 --------------------------------------------------------------
    def test_existing_ollama_config_renders_truthfully_and_is_not_offered(self):
        self.store.put('model', {'provider': 'ollama', 'endpoint': 'http://127.0.0.1:11434', 'model': 'llama'})
        status = self.service.main_ai.status()
        self.assertEqual(status['current'], 'other')
        self.assertEqual(status['other']['provider'], 'ollama')
        self.assertEqual(status['order'], ['codex', 'claude-code', 'grok', 'openai', 'anthropic', 'openrouter', 'xai'])
        self.assertNotIn('ollama', [row['id'] for row in status['routes']])

    def test_opening_settings_makes_no_model_call(self):
        self._save('openai', OPENAI_KEY)
        self.service.settings()
        self.service.settings()
        self.assertEqual(self.transport.calls, [])


class MainAiCommandTests(unittest.TestCase):
    """#1017: the owner-typed /ai switches the Main AI with no model asked anything."""

    setUp, _service, _save = MainAiRouteTests.setUp, MainAiRouteTests._service, MainAiRouteTests._save

    def _send(self, text, key, owner_typed=True):
        job_id = self.store.enqueue(text, key, owner_typed=owner_typed)
        self.assertTrue(self.service.run_one())
        return self.store.job(job_id)

    def test_typed_ai_switches_through_the_settings_switch_with_no_model_call(self):
        self.service.connect_subscription_engine({'engine': 'claude-code', 'officially_authenticated': True})
        engine = self.service.execution_adapter
        job = self._send('/ai codex', 'switch')
        self.assertEqual(job['status'], 'succeeded')
        self.assertEqual(self.service.main_ai.current(), 'codex')
        self.assertIn('Codex', job['response'])
        self.assertIn('OpenAI (Codex 구독 계정)', job['response'])
        self.assertEqual((engine.calls, self.transport.calls), (0, []))
        # #1227: the Judgment AI check is shown as a state, with what happens meanwhile.
        self.assertIn('판단 AI도 Codex에 맞춰 확인하는 중이에요', job['response'])
        self.assertIn('Codex이(가) 바로 처리합니다', job['response'])
        self.assertEqual(self.service.main_ai.status()['routes'][0]['check']['state'], 'ok')

    def test_bare_ai_lists_current_and_targets_and_changes_nothing(self):
        self.service.connect_subscription_engine({'engine': 'claude-code', 'officially_authenticated': True})
        self._save('openai', OPENAI_KEY)
        job = self._send('/ai', 'list')
        self.assertEqual(self.service.main_ai.current(), 'claude-code')
        self.assertIn('기본 AI: Claude Code', job['response'])
        self.assertIn('Codex (/ai codex)', job['response'])
        self.assertIn('OpenAI (/ai openai)', job['response'])
        self.assertNotIn('Anthropic', job['response'])  # no key saved
        self.assertEqual(self.transport.calls, [])

    def test_bare_ai_lists_a_cli_last_seen_signed_out(self):
        """#1389: a stale sign-out record does not hide the CLI; the switch re-checks it."""
        self.service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self.service._remember_engine_login('claude-code', 'signed-out', 'run')
        job = self._send('/ai', 'list-signed-out')
        self.assertIn('Claude Code (/ai claude-code, 마지막 확인 때 로그아웃 상태)', job['response'])
        self.assertEqual(self.service.main_ai.current(), 'codex')

    def test_name_and_unique_prefix_resolve_and_ambiguity_is_refused(self):
        self.service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self.assertIn('Claude Code', self.service.main_ai.command('claude'))
        self.assertEqual(self.service.main_ai.current(), 'claude-code')
        with self.assertRaisesRegex(MainAiError, '하나로 찾지 못했어요.*그대로'):
            self.service.main_ai.command('open')  # openai or openrouter
        with self.assertRaisesRegex(MainAiError, '그대로'):
            self.service.main_ai.command('gemini')
        self.assertEqual(self.service.main_ai.current(), 'claude-code')
        self.assertIn('이미 Claude Code', self.service.main_ai.command('claude-code'))

    def test_a_multi_word_name_is_the_route_not_a_model(self):
        """#1215: '/ai claude code' saved 'code' as the model and the next Works failed."""
        self.service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self.assertIn('Claude Code', self.service.main_ai.command('claude code'))
        self.assertEqual(self.service.main_ai.current(), 'claude-code')
        self.assertFalse(self.service.main_ai.subscription_model('claude-code'))
        self.assertIn('이미 Claude Code', self.service.main_ai.command('Claude Code'))
        # A word after the whole name is still the model.
        self.service.main_ai.command('claude code sonnet')
        self.assertEqual(self.service.main_ai.subscription_model('claude-code'), 'sonnet')
        with self.assertRaisesRegex(MainAiError, '모델 하나만'):
            self.service.main_ai.command('claude code sonnet extra')

    def test_failed_probe_leaves_main_unchanged_and_says_why(self):
        self.service.connect_subscription_engine({'engine': 'codex', 'officially_authenticated': True})
        self._save('anthropic', ANTHROPIC_KEY)
        self.transport.refuse.add('api.anthropic.com')
        job = self._send('/ai anthropic', 'refused')
        self.assertEqual(job['status'], 'failed')
        self.assertIn('그대로', job['error'])
        self.assertEqual(self.service.main_ai.current(), 'codex')

    def test_a_message_the_owner_did_not_type_never_switches(self):
        self.service.connect_subscription_engine({'engine': 'claude-code', 'officially_authenticated': True})
        job = self._send('/ai codex', 'replayed', owner_typed=False)
        self.assertEqual(job['status'], 'failed')
        self.assertEqual(self.service.main_ai.current(), 'claude-code')

    def test_api_route_with_model_switches_after_its_probe(self):
        self._save('openai', OPENAI_KEY)
        reply = self.service.main_ai.command('openai gpt-4.1-mini')
        self.assertEqual(self.service.main_ai.current(), 'openai')
        self.assertEqual(self.store.config('model')['model'], 'gpt-4.1-mini')
        self.assertIn('OpenAI · gpt-4.1-mini', reply)
        self.assertIn('api.openai.com', reply)
        self.assertEqual({call['host'] for call in self.transport.calls}, {'api.openai.com'})


class UnusableModelCli(CliRunner):
    """The fake CLIs, refusing ``code`` with each CLI's own unsupported-model signal (#1417)."""

    def __init__(self):
        super().__init__()
        self.limited = False
        self.judgments = []

    def __call__(self, argv, **kwargs):
        if '-p' in argv or '--output-schema' in argv:
            if '--help' not in argv:
                model = argv[argv.index('--model') + 1] if '--model' in argv else None
                self.judgments.append(model)
                done = lambda out='', err='': SimpleNamespace(returncode=1, stdout=out, stderr=err)
                if self.limited:
                    return done(err="You've hit your usage limit.")
                if model == 'code':
                    if Path(argv[0]).name == 'codex':
                        reason = "The 'code' model is not supported when using Codex with a ChatGPT account."
                        return done(json.dumps({'type': 'turn.failed', 'error': {'message': reason}}))
                    # Claude Code 2.1.326, observed: exit 1, an error result and this stderr tag.
                    return done(json.dumps({'type': 'result', 'is_error': True, 'api_error_status': 404,
                                            'result': "There's an issue with the selected model (code)."}),
                                '[claude-code:unrecognized_model] {"model":"code","query_source":"sdk"}')
        return super().__call__(argv, **kwargs)


class MainAiModelCheckTests(unittest.TestCase):
    """#1417: a switch never leaves the route on a model its CLI refuses.

    Evidence class: the real ``BoundedExecutionAdapter`` and failure classifier with a fake
    process runner; no live CLI or model.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.cli = UnusableModelCli()
        self.service = AgentService(QuickStore(root / 'state'), adapter=ModelAdapter(Transport()),
                                    subscription_engines=SubscriptionEngines(finder=lambda name: f'/fixture/bin/{name}',
                                                                             clock=lambda: 1),
                                    execution_adapter=cli_adapter(self.cli, root))
        self.store = self.service.store
        self.store.put('decision_route', {'transport': 'off'})

    def _pin(self, current, **models):
        self.service.connect_subscription_engine({'engine': current, 'officially_authenticated': True})
        self.store.put('subscription_engine_models', {key.replace('_', '-'): value for key, value in models.items()})

    def test_a_saved_model_the_cli_refuses_is_removed_by_the_switch_and_said(self):
        for route, other in (('claude-code', 'codex'), ('codex', 'claude-code')):
            with self.subTest(route=route):
                self._pin(other, **{route.replace('-', '_'): 'code'})
                reply = self.service.main_ai.command(route)
                self.assertEqual(self.service.main_ai.current(), route)
                self.assertEqual(self.service.main_ai.subscription_model(route), '')
                row = next(row for row in self.service.main_ai.status()['routes'] if row['id'] == route)
                self.assertEqual((row['model'], row['model_mode']), ('', 'auto'))
                self.assertIn("'code' 모델은", reply)
                self.assertIn('지웠어요', reply)
                self.assertNotIn('· code', reply)

    def test_a_named_model_the_cli_refuses_refuses_the_switch(self):
        self._pin('codex', claude_code='sonnet')
        with self.assertRaisesRegex(MainAiError, "'code' 모델을 쓸 수 없어.*그대로"):
            self.service.main_ai.command('claude-code code')
        self.assertEqual(self.service.main_ai.current(), 'codex')
        self.assertEqual(self.service.main_ai.subscription_model('claude-code'), 'sonnet')

    def test_a_listed_pin_survives_away_and_back_with_no_model_call(self):
        self._pin('claude-code', claude_code='sonnet')
        self.service.main_ai.command('codex')
        reply = self.service.main_ai.command('claude-code')
        self.assertEqual(self.service.main_ai.subscription_model('claude-code'), 'sonnet')
        self.assertIn('Claude Code · sonnet', reply)
        self.assertEqual(self.cli.judgments, [])

    def test_an_unlisted_pin_that_runs_is_kept(self):
        self._pin('codex', claude_code='claude-fixture-full-id')
        reply = self.service.main_ai.command('claude-code')
        self.assertEqual(self.service.main_ai.subscription_model('claude-code'), 'claude-fixture-full-id')
        self.assertEqual(self.cli.judgments, ['claude-fixture-full-id'])
        self.assertIn('확인을 통과했고', reply)
        self.assertNotIn('확인하지 못했어요', reply)

    def test_an_inconclusive_check_keeps_the_pin_and_does_not_claim_it_passed(self):
        self._pin('codex', claude_code='claude-fixture-full-id')
        self.cli.limited = True
        reply = self.service.main_ai.command('claude-code')
        self.assertEqual(self.service.main_ai.current(), 'claude-code')
        self.assertEqual(self.service.main_ai.subscription_model('claude-code'), 'claude-fixture-full-id')
        self.assertIn('로그인 확인은 통과했고', reply)
        self.assertIn('실행되는지는 확인하지 못했어요', reply)


if __name__ == '__main__':
    unittest.main()
