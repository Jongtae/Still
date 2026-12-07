import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from personal_agent import bounded_execution, information_use
from personal_agent.bounded_execution import (
    AgentOSMcpTools,
    BoundedExecutionAdapter,
    ExecutionError,
    ReadOnlyAgentOSMcpTools,
)
from personal_agent.code_run import find_node
from personal_agent.quickstart_service import AgentService
from personal_agent.quickstart_store import QuickStore
from personal_agent.subscription_engines import SubscriptionEngines


class _Capabilities:
    """Records executions; its definitions are the real built-in action source (#604)."""
    def __init__(self, allowed=None):
        from personal_agent.manifests import runtime_packages
        self.calls=[]; self.store=type('Store',(),{'root':Path('/safe-owner-runtime')})(); self.job_id='fixture-job'
        self.tools={tool['id']:tool for package in runtime_packages([]) for tool in package['tools']}
        self.allowed=set(self.tools if allowed is None else allowed)
    def definitions(self):
        from personal_agent.agent_runtime import action_definitions
        return action_definitions(self.tools, self.allowed)
    def execute(self, name, arguments): self.calls.append((name, arguments)); return {'ok': True}


# The fixture's definitions are ungated: #627's propose_current_state is a
# declared profile action (Capabilities offers it only while context is on).
# #774: the owner-state tools are relayed to the service on the trusted-local route.
# #814: so are the owner settings tools.
BOUNDED_NAMES = ['ask_location', 'browser_click', 'browser_find', 'browser_history_search', 'browser_open', 'browser_read', 'browser_sign_in', 'browser_type',
                 'calendar_query',
                 'capability_search',  # #1299: metadata-only discovery on the owner-state relay.
                 'code_run',  # #1380: sandboxed code runs, decided by the service.
                 # #1172: the owner's Drive reads, relayed to the service.
                 'drive_read', 'drive_search',
                 'entrusted_line',  # #798: the owner's entrusted lines, relayed to the service.
                 'find_files',
                 'forget_record', 'information_use', 'list_memory', 'list_notes', 'list_roots',
                 'mail_read', 'mail_search',  # #150: the owner's Gmail reads, relayed to the service.
                 'propose_current_state', 'public_download', 'public_page_read',
                 'read_file', 'save_memory', 'save_note',
                 'save_result',  # #182: a new result file in the file workspace, in the bridge process.
                 'schedule_preparation',
                 'search_conversation', 'search_memory', 'settings_change', 'settings_read',
                 'tell_owner',  # #407: an interim message to the owner, relayed to the service.
                 'update_check_state',
                 'weather', 'web_search',
                 # #1216: authenticated API calls by slot, relayed to the service.
                 'api_request']
# #961: the skill tools join only when the Work has a skill binding (skills on, one installed).
SKILL_NAMES = ['skill_load', 'skill_resource', 'method_gap', 'skill_save']  # #32: the method-gap note; #1600: skill_save
#: #1380: whether this host can start the code-run sandbox, which gates ``code_run``.
NODE_AVAILABLE = find_node() is not None
#: The ungated fixture below lists every declared profile action.
FIXTURE_NAMES = sorted(BOUNDED_NAMES + SKILL_NAMES)


class WorkerInactivityTests(unittest.TestCase):
    """#927: deterministic wait boundaries, plus the real stdout/stderr and group-kill seam."""

    def wait(self, *, total, idle, lines=(), finish=None, interrupt=None):
        clock = [0.0]
        process = mock.Mock(args=['fixture-cli'], returncode=0)
        streamed = mock.Mock(last_line=0.0)
        events = list(lines)
        killed = []

        def communicate(timeout):
            if killed:
                return '', ''
            end = clock[0] + timeout
            while events and events[0] <= end:
                clock[0] = streamed.last_line = events.pop(0)
            if finish is not None and finish <= end:
                clock[0] = finish
                return '', ''
            clock[0] = end
            raise subprocess.TimeoutExpired(process.args, timeout)

        streamed.communicate.side_effect = communicate
        with mock.patch.object(bounded_execution.time, 'monotonic', side_effect=lambda: clock[0]), \
             mock.patch.object(bounded_execution, 'kill_process_group', side_effect=lambda proc: killed.append(proc)):
            try:
                result = bounded_execution._bounded_wait(process, streamed, process.args, total,
                    (lambda: interrupt(clock[0])) if interrupt else None, idle_timeout=idle)
            except (subprocess.TimeoutExpired, bounded_execution.EngineInterrupted) as exc:
                result = exc
        return result, clock[0], killed, process

    def test_progress_past_idle_bound_can_finish_or_reach_total_bound(self):
        result, elapsed, killed, _ = self.wait(total=1380, idle=600, lines=(500, 1000), finish=1200)
        self.assertIsInstance(result, subprocess.CompletedProcess)
        self.assertEqual(elapsed, 1200)
        self.assertEqual(killed, [])
        result, elapsed, killed, process = self.wait(total=1380, idle=600, lines=(500, 1000))
        self.assertIs(type(result), subprocess.TimeoutExpired)
        self.assertEqual(elapsed, 1380)
        self.assertEqual(killed, [process])

    def test_silence_kills_the_group_at_idle_bound_with_a_long_total(self):
        result, elapsed, killed, process = self.wait(total=1380, idle=600)
        self.assertIsInstance(result, bounded_execution._IdleTimeoutExpired)
        self.assertEqual(elapsed, 600)
        self.assertEqual(killed, [process])

    def test_stop_and_shared_deadline_take_precedence_and_kill_at_the_next_poll(self):
        for reason in ('stopped', 'deadline_exceeded'):
            with self.subTest(reason=reason):
                result, elapsed, killed, process = self.wait(total=1380, idle=600,
                    interrupt=lambda now: reason if now >= 1 else None)
                self.assertIsInstance(result, bounded_execution.EngineInterrupted)
                self.assertEqual(result.reason, reason)
                self.assertEqual(elapsed, 1)
                self.assertEqual(killed, [process])

    def test_total_bound_and_idle_bound_have_distinct_owner_errors(self):
        from personal_agent.agent_runtime import WorkBudget
        for seconds, idle in ((1500, False), (1500, True), (45, False), (None, False)):
            with self.subTest(seconds=seconds, idle=idle), tempfile.TemporaryDirectory() as folder:
                caps = _Capabilities()
                if seconds is not None:
                    caps.budget = WorkBudget(seconds=seconds, clock=lambda: 0)

                def runner(argv, **kwargs):
                    total = 600 if seconds is None else bounded_execution.worker_turn_seconds(seconds)
                    self.assertEqual(kwargs['timeout'], total)
                    error = bounded_execution._IdleTimeoutExpired if idle else subprocess.TimeoutExpired
                    raise error(argv, 600 if idle else total)

                adapter = BoundedExecutionAdapter(finder=lambda name: '/runtime/' + name, runner=runner,
                                                  runtime_root=folder, codex_home=folder)
                with mock.patch.object(bounded_execution.time, 'monotonic', return_value=0), \
                     self.assertRaises(ExecutionError) as caught:
                    adapter.execute('codex', 'fixture prompt', AgentOSMcpTools(caps))
                self.assertEqual(caught.exception.failure_class,
                                 'deadline_exceeded' if seconds is not None and not idle else 'timeout')
                self.assertIn('600초 동안 진행 출력이 없어' if idle else
                              '이 작업의 실행 시간이 다 되어' if seconds is not None else '실행 제한 시간 600초',
                              str(caught.exception))

    def test_a_short_budget_splits_the_rest_with_the_closing_judgment(self):
        """#927: the closing reserve never leaves a budgeted turn a useless second."""
        for remaining, expected in ((1500, 1380), (240, 120), (100, 50), (1, 1)):
            with self.subTest(remaining=remaining):
                self.assertEqual(bounded_execution.worker_turn_seconds(remaining), expected)

    def test_setup_and_retry_share_the_bridge_end(self):
        from personal_agent.agent_runtime import WorkBudget
        clock, timeouts = [0.0], []
        with tempfile.TemporaryDirectory() as folder:
            caps = _Capabilities()
            caps.budget = WorkBudget(seconds=1500, clock=lambda: clock[0])

            def runner(argv, **kwargs):
                args = json.loads((Path(kwargs['cwd']) / 'agentos-mcp.json').read_text())['mcpServers']['agentos']['args']
                self.assertIn('--turn-deadline=2380.0', args)
                timeouts.append(kwargs['timeout'])
                clock[0] += 2
                if len(timeouts) == 1:
                    return subprocess.CompletedProcess(argv, 1, '', 'stream-json unsupported')
                return subprocess.CompletedProcess(argv, 0, json.dumps({'result': 'answer'}), '')

            adapter = BoundedExecutionAdapter(finder=lambda name: '/runtime/' + name, runner=runner,
                                              runtime_root=folder, codex_home=folder)
            command = adapter.command

            def construct(*args, **kwargs):
                clock[0] += 3  # launch preparation uses the same total allowance
                return command(*args, **kwargs)

            with mock.patch.object(bounded_execution.time, 'time', return_value=1000.0), \
                 mock.patch.object(bounded_execution.time, 'monotonic', side_effect=lambda: clock[0]), \
                 mock.patch.object(adapter, 'command', side_effect=construct), \
                 mock.patch.object(adapter, '_stream_input_rejected', return_value=True):
                adapter.execute('claude-code', 'fixture prompt', AgentOSMcpTools(caps))
        self.assertEqual(timeouts, [1377, 1375])

    def test_real_stdout_resets_idle_but_stderr_and_partial_stdout_do_not(self):
        from personal_agent.agent_runtime import WorkBudget
        import signal
        for output in ('stdout', 'stderr', 'partial', 'total'):
            with self.subTest(output=output), tempfile.TemporaryDirectory() as folder:
                caps = _Capabilities()
                caps.budget = WorkBudget(seconds=2 if output == 'total' else 130)
                target = 'sys.stderr' if output == 'stderr' else 'sys.stdout'
                ending = "''" if output == 'partial' else "'\\n'"
                script = (f'import sys,time\nfor _ in range(12):\n print(\'{{"type":"thread.started"}}\', file={target}, end={ending}, flush=True)\n time.sleep(0.1)\n'
                          'print(\'{"type":"item.completed","item":{"type":"agent_message","text":"answer"}}\', flush=True)')
                adapter = BoundedExecutionAdapter(finder=lambda name: os.sys.executable,
                                                  runtime_root=folder, codex_home=folder)
                with mock.patch.object(adapter, 'command', return_value=[os.sys.executable, '-c', script]), \
                     mock.patch.object(adapter, 'environment', return_value=dict(os.environ)), \
                     mock.patch.object(bounded_execution, 'MAX_TIMEOUT_SECONDS', 0.6), \
                     mock.patch.object(bounded_execution, 'TURN_CLOSING_RESERVE_SECONDS', 1), \
                     mock.patch.object(bounded_execution.os, 'killpg', wraps=os.killpg) as kill:
                    if output == 'stdout':
                        self.assertEqual(adapter.execute('codex', 'fixture prompt', AgentOSMcpTools(caps)).content, 'answer')
                        kill.assert_not_called()
                    else:
                        with self.assertRaises(ExecutionError) as caught:
                            adapter.execute('codex', 'fixture prompt', AgentOSMcpTools(caps))
                        self.assertEqual(caught.exception.failure_class, 'deadline_exceeded' if output == 'total' else 'timeout')
                        self.assertEqual(kill.call_count, 1)
                        self.assertEqual(kill.call_args.args[1], signal.SIGKILL)


class BoundedExecutionTests(unittest.TestCase):
    def test_mcp_facade_exposes_only_agentos_allowlist(self):
        caps=_Capabilities(); tools=AgentOSMcpTools(caps)
        # Every built-in action is allowed here; the facade still offers only its profile.
        self.assertEqual([tool['name'] for tool in tools.definitions()], FIXTURE_NAMES)
        self.assertEqual(tools.call('web_search', {'query':'public weather'}), {'ok':True})
        with self.assertRaises(ExecutionError): tools.call('read_file', {'path':'/etc/passwd'})
        with self.assertRaises(ExecutionError): tools.call('save_note', {'content':''})
        self.assertEqual(caps.calls, [('web_search', {'query':'public weather'})])

    def test_adapter_uses_empty_turn_dir_fixed_env_and_no_shell(self):
        seen={}
        class Done:
            returncode=0
            stdout=json.dumps({'result':'bounded result'})
        def runner(argv, **kwargs):
            seen['argv'],seen['kwargs']=argv,kwargs
            return Done()
        with tempfile.TemporaryDirectory() as folder:
            adapter=BoundedExecutionAdapter(finder=lambda name:'/runtime/'+name, runner=runner, runtime_root=folder)
            result=adapter.execute('claude-code','hello',AgentOSMcpTools(_Capabilities()))
        self.assertEqual(result.content,'bounded result')
        self.assertEqual(seen['argv'][:2], ['/runtime/claude','-p'])
        self.assertTrue(seen['kwargs']['shell'] is False)
        # #460: one fixed Still value, not inherited: sub-agents run inside the turn.
        self.assertEqual(set(seen['kwargs']['env']), {'HOME','PATH','LANG','PYTHONPATH','CLAUDE_CODE_DISABLE_BACKGROUND_TASKS'})
        self.assertEqual(seen['kwargs']['env']['CLAUDE_CODE_DISABLE_BACKGROUND_TASKS'], '1')
        # The allowed temporary runtime and checkout may both sit under /private.
        # Ignore only those known paths when checking for undeclared private inputs.
        turn_root = str(Path(folder).resolve())
        self.assertNotIn('private', str(seen['argv']).replace(turn_root, '<turn-root>'))
        self.assertNotIn('private', str({k:v for k,v in seen['kwargs']['env'].items()
                                      if k!='PYTHONPATH'}).replace(turn_root, '<turn-root>'))

    def test_codex_uses_only_its_existing_profile_and_cli_directory(self):
        seen={}
        class Done:
            returncode=0
            stdout=json.dumps({'type': 'item.completed', 'item':{'type':'agent_message','text':'bounded result'}})
        def runner(argv, **kwargs):
            seen['kwargs']=kwargs
            return Done()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);profile=root/'official-codex-profile';profile.mkdir()
            adapter=BoundedExecutionAdapter(finder=lambda _: '/opt/homebrew/bin/codex', runner=runner,
                                            runtime_root=root/'turns', codex_home=profile)
            result=adapter.execute('codex','hello',AgentOSMcpTools(_Capabilities()))
        self.assertEqual(result.content,'bounded result')
        env=seen['kwargs']['env']
        self.assertEqual(env['CODEX_HOME'],str(profile))
        self.assertTrue(Path(env['HOME']).name.startswith('turn-'))
        self.assertEqual(env['PATH'],'/opt/homebrew/bin:/usr/bin:/bin')
        self.assertNotIn('GITHUB_TOKEN',env)
        self.assertNotIn('OPENAI_API_KEY',env)
        self.assertIn('PYTHONPATH',env)

    def test_codex_command_references_the_generated_agentos_mcp_bridge(self):
        seen={}
        class Done:
            returncode=0
            stdout=json.dumps({'type': 'item.completed', 'item':{'type':'agent_message','text':'bounded result'}})
        def runner(argv, **kwargs): seen['argv'],seen['kwargs']=argv,kwargs; return Done()
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder); profile=root/'profile'; profile.mkdir()
            adapter=BoundedExecutionAdapter(finder=lambda _: '/bin/codex', runner=runner, runtime_root=root/'turns', codex_home=profile)
            adapter.execute('codex','hello',AgentOSMcpTools(_Capabilities()))
        args=seen['argv']; self.assertIn('mcp_servers.agentos.command="'+os.sys.executable+'"',args)
        bridge=next(value for value in args if 'mcp_servers.agentos.args=' in value)
        self.assertIn('personal_agent.mcp_bridge',bridge)

    def test_stdio_mcp_bridge_executes_declared_tool_and_records_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            store=QuickStore(Path(folder)/'data')
            with store.db() as db: db.execute('INSERT INTO notes VALUES (?,?,?)',('n1','Bridge note',1))
            # The bridge acts only for a running Work of this store (#604).
            job=store.enqueue('bridge turn','bridge-key')
            with store.db() as db: db.execute("UPDATE jobs SET status='running' WHERE id=?",(job,))
            process=subprocess.Popen([os.sys.executable,'-m','personal_agent.mcp_bridge','--data',str(store.root),'--job',job],
                                     stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            try:
                process.stdin.write(json.dumps({'jsonrpc':'2.0','id':1,'method':'initialize'})+'\n')
                process.stdin.write(json.dumps({'jsonrpc':'2.0','id':2,'method':'tools/list'})+'\n')
                process.stdin.write(json.dumps({'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'list_notes','arguments':{}}})+'\n'); process.stdin.flush()
                replies=[json.loads(process.stdout.readline()) for _ in range(3)]
            finally:
                process.terminate(); process.wait(timeout=3); process.stdin.close(); process.stdout.close()
            self.assertEqual(replies[-1]['result']['content'][0]['type'],'text')
            self.assertIn('Bridge note',replies[-1]['result']['content'][0]['text'])
            with store.db() as db: self.assertEqual(db.execute("SELECT status FROM tool_events WHERE job_id=? AND tool='list_notes' ORDER BY id DESC",(job,)).fetchone()[0],'succeeded')

    def test_both_clis_receive_the_binding_turn_deadline_in_the_mcp_config(self):
        from personal_agent.agent_runtime import WorkBudget

        now = 1_700_000_000.25
        for engine in ('codex', 'claude-code'):
            for seconds in (None, 1400, 99.75):
                with self.subTest(engine=engine, seconds=seconds), tempfile.TemporaryDirectory() as folder:
                    caps = _Capabilities()
                    if seconds is not None:
                        caps.budget = WorkBudget(seconds=seconds, clock=lambda: 0)

                    def runner(argv, **kwargs):
                        config = json.loads((Path(kwargs['cwd']) / 'agentos-mcp.json').read_text())
                        args = config['mcpServers']['agentos']['args']
                        deadline = float(next(arg.split('=', 1)[1] for arg in args if arg.startswith('--turn-deadline=')))
                        self.assertGreaterEqual(deadline, now)
                        total = 600 if seconds is None else bounded_execution.worker_turn_seconds(seconds)
                        self.assertEqual(deadline, now + total)
                        if engine == 'codex':
                            encoded = next(arg.split('=', 1)[1] for arg in argv if arg.startswith('mcp_servers.agentos.args='))
                            self.assertEqual(json.loads(encoded), args)
                        else:
                            self.assertEqual(Path(argv[argv.index('--mcp-config') + 1]), Path(kwargs['cwd']) / 'agentos-mcp.json')
                        self.assertEqual(kwargs['timeout'], total)
                        text = (json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'fixture answer'}})
                                if engine == 'codex' else json.dumps({'result': 'fixture answer'}))
                        return subprocess.CompletedProcess(argv, 0, text, '')

                    adapter = BoundedExecutionAdapter(finder=lambda name: '/runtime/' + name, runner=runner,
                                                      runtime_root=Path(folder) / 'turns', codex_home=Path(folder))
                    with mock.patch.object(bounded_execution.time, 'time', return_value=now), \
                         mock.patch.object(bounded_execution.time, 'monotonic', return_value=0):
                        adapter.execute(engine, 'fixture prompt', AgentOSMcpTools(caps))

    def test_work_route_passes_the_owners_model_on_both_clis(self):
        # #679: --ignore-user-config drops the owner's ~/.codex/config.toml
        # model, so the Main AI model is passed as the CLI's own --model.
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / 'agentos-mcp.json'
            config.write_text(json.dumps({'mcpServers': {'agentos': {'command': 'python3', 'args': ['-m', 'x']}}}))
            adapter = BoundedExecutionAdapter(finder=lambda name: '/runtime/' + name)
            codex = adapter.command('codex', '/runtime/codex', 'prompt', config, model='gpt-5.6-luna')
            self.assertEqual(codex[-3:], ['--model', 'gpt-5.6-luna', 'prompt'], 'the prompt stays the last argument')
            self.assertIn('--ignore-user-config', codex)
            default = adapter.command('codex', '/runtime/codex', 'prompt', config)
            self.assertNotIn('--model', default, 'no model: the CLI default, as before')
            strict = adapter.command('codex', '/runtime/codex', 'prompt', config, profile='strict-isolated',
                                     disabled_features=['apps', 'shell_tool'], model='gpt-5.6-luna')
            self.assertEqual(strict[-3:], ['--model', 'gpt-5.6-luna', 'prompt'])
            claude = adapter.command('claude-code', '/runtime/claude', 'prompt', config, 'instructions', model='sonnet')
            self.assertEqual(claude[claude.index('--model') + 1], 'sonnet')
            self.assertEqual(claude[-2], '--allowedTools', 'the variadic --allowedTools stays last')
            for bad in ('--dangerously-bypass-approvals-and-sandbox', 'a b', 'x;y'):
                with self.subTest(bad=bad), self.assertRaises(ExecutionError):
                    adapter.command('codex', '/runtime/codex', 'prompt', config, model=bad)
            # #1434: the plan's effort through each CLI's own setting; the prompt stays last.
            codex = adapter.command('codex', '/runtime/codex', 'prompt', config, model='gpt-5.6-luna', effort='high')
            self.assertEqual(codex[-5:], ['--model', 'gpt-5.6-luna', '-c', 'model_reasoning_effort="high"', 'prompt'])
            claude = adapter.command('claude-code', '/runtime/claude', 'prompt', config, 'instructions', model='sonnet',
                                     effort='high')
            self.assertEqual(claude[claude.index('--effort') + 1], 'high')
            self.assertEqual(claude[-2], '--allowedTools')
            with self.assertRaises(ExecutionError):
                adapter.command('codex', '/runtime/codex', 'prompt', config, effort='high"; x')

    def test_the_requested_work_model_is_recorded_for_provenance(self):
        seen = {}

        class Done:
            returncode = 0
            stdout = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'bounded result'}})

        def runner(argv, **kwargs):
            seen['argv'] = argv
            return Done()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); profile = root / 'profile'; profile.mkdir()
            adapter = BoundedExecutionAdapter(finder=lambda _: '/bin/codex', runner=runner, runtime_root=root / 'turns',
                                              codex_home=profile)
            result = adapter.execute('codex', 'hello', AgentOSMcpTools(_Capabilities()), model='gpt-5.6-luna')
        self.assertEqual(seen['argv'][-3:-1], ['--model', 'gpt-5.6-luna'])
        self.assertEqual(result.meta['requested_model'], 'gpt-5.6-luna')
        self.assertIn('--model', result.meta['argv'])

    def test_default_engine_run_directory_is_owner_local_and_private(self):
        adapter=BoundedExecutionAdapter()
        self.assertEqual(adapter.runtime_root, Path.home()/'.local/share/agentos/engine-runs')

    def test_codex_uses_last_agent_message_not_terminal_usage_event(self):
        raw='\n'.join([json.dumps({'type':'thread.started'}),json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'final answer'}}),json.dumps({'type':'turn.completed','usage':{'input_tokens':1}})])
        self.assertEqual(BoundedExecutionAdapter._content('codex',raw),'final answer')

    def test_rejects_unstructured_or_failed_engine_output(self):
        class Failed: returncode=1; stdout='{}'
        with tempfile.TemporaryDirectory() as folder:
            adapter=BoundedExecutionAdapter(finder=lambda _: '/runtime/codex', runner=lambda *a,**k:Failed(), runtime_root=folder)
            with self.assertRaises(ExecutionError): adapter.execute('codex','hello',AgentOSMcpTools(_Capabilities()))


class EngineFailureDiagnosticsTests(unittest.TestCase):
    CODEX_MODEL_REJECTED = '\n'.join([
        json.dumps({'type': 'thread.started'}),
        json.dumps({'type': 'turn.started'}),
        json.dumps({'type': 'turn.failed', 'error': {'message': json.dumps({'type': 'error', 'status': 400, 'error': {
            'type': 'invalid_request_error', 'message': "The 'x-model' model is not supported when using Codex with a ChatGPT account."}})}}),
    ])

    def _run(self, stdout, stderr='', returncode=1, prompt='hello there friend', engine='codex'):
        class Failed: pass
        Failed.returncode, Failed.stdout, Failed.stderr = returncode, stdout, stderr
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'profile'; profile.mkdir()
            adapter = BoundedExecutionAdapter(finder=lambda _: '/runtime/x', runner=lambda *a, **k: Failed(),
                                              runtime_root=Path(folder) / 'turns', codex_home=profile)
            with self.assertLogs('personal_agent.engine', 'INFO') as logs, self.assertRaises(ExecutionError) as caught:
                adapter.execute(engine, prompt, AgentOSMcpTools(_Capabilities()))
        return caught.exception, '\n'.join(logs.output)

    def test_codex_turn_failure_names_status_hint_and_provider_reason(self):
        error, logs = self._run(self.CODEX_MODEL_REJECTED)
        self.assertEqual(error.failure_class, 'request-rejected')
        self.assertEqual(error.exit_code, 1)
        self.assertIn("'x-model' model is not supported", str(error))
        self.assertNotIn('종료 코드 1', str(error))
        self.assertIn('모델·계정 설정', str(error))
        self.assertIn('class=request-rejected', logs)

    def test_unclassified_cli_exit_uses_owner_words_and_keeps_exit_code_typed(self):
        error, _logs = self._run('',stderr='process returned 1\n')
        self.assertEqual(error.failure_class,'engine-failed')
        self.assertEqual(error.exit_code,1)
        self.assertTrue(str(error).startswith('Codex가 요청을 끝까지 처리하지 못했어요.'),str(error))
        self.assertNotIn('종료 코드',str(error))

    def test_status_selects_auth_and_usage_hints(self):
        # #1421: 402 Payment Required (a spent balance) is a usage limit, not a rejected request.
        for status, expected in ((401, 'auth'), (402, 'usage-limit'), (429, 'usage-limit'), (503, 'provider-error')):
            out = json.dumps({'type': 'error', 'message': json.dumps({'status': status, 'error': {'message': 'nope'}})})
            error = self._run(out)[0]
            self.assertEqual(error.failure_class, expected)
            if expected == 'usage-limit':
                self.assertTrue(str(error).startswith('Codex 구독의 사용량 한도에 도달했습니다. '), str(error))

    CODEX_USAGE_LIMIT = json.dumps({'type': 'error', 'message': "You've hit your usage limit. Visit https://chatgpt.com/"
                                    "codex/settings/usage to purchase more credits or try again at Oct 4th, 2026 2:09 AM."})

    def test_codex_usage_limit_is_named_to_the_owner_with_its_reset_time(self):
        # #873 (owner observation 2026-09-30): the CLI states the limit without a
        # status, so the status hints never fired and the owner read a process code.
        from personal_agent.conversation_projection import owner_cause
        error, logs = self._run(self.CODEX_USAGE_LIMIT)
        self.assertEqual(error.failure_class, 'usage-limit')
        self.assertTrue(str(error).startswith('Codex 구독의 사용량 한도에 도달했습니다(재개: Oct 4th, 2026 2:09 AM). '), str(error))
        self.assertNotIn('종료 코드 1', str(error))
        self.assertIn('class=usage-limit', logs)
        # The bubble's cause is that one sentence, not the exit code.
        cause = owner_cause([('subscription_engine', str(error))])
        self.assertIn('구독 CLI 실행: Codex 구독의 사용량 한도에 도달했습니다(재개: Oct 4th, 2026 2:09 AM).', cause)
        self.assertNotIn('종료 코드', cause)
        self.assertNotIn('…', cause)

    def test_usage_limit_carries_its_reset_phrase_for_the_cooldown(self):
        """#1426: the CLI's reset phrase, with its preposition, rides on the failure's meta."""
        error, _ = self._run(self.CODEX_USAGE_LIMIT)
        self.assertEqual(error.meta.get('limit_reset'), 'at Oct 4th, 2026 2:09 AM')
        error, _ = self._run('', stderr='Error: usage limit reached\n', engine='claude-code')
        self.assertNotIn('limit_reset', error.meta)

    def test_reset_phrases_are_read_into_times(self):
        """#1426: durations, clock times and dates; an unreadable or past phrase is None."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        seoul = ZoneInfo('Asia/Seoul')
        now = datetime(2026, 10, 3, 12, 0, tzinfo=seoul).timestamp()
        at = lambda *parts, tz=seoul: datetime(*parts, tzinfo=tz).timestamp()
        phrase = bounded_execution.limit_reset_phrase
        for text, expected in (
                ("try again at Oct 4th, 2026 2:09 AM.", at(2026, 10, 4, 2, 9)),
                ('5-hour limit reached ∙ resets 3pm', at(2026, 10, 3, 15, 0)),
                ('resets 9am (Asia/Seoul)', at(2026, 10, 4, 9, 0)),
                ('resets at 3:00 PM (UTC). more', at(2026, 10, 3, 15, 0, tz=ZoneInfo('UTC'))),
                ('try again in 2 hours.', now + 7200),
                ('try again in 1h 30m', now + 5400),
                ('try again at soon', None),
                ('try again at Oct 1st, 2026 2:09 AM.', None),
                ('try again later', None)):
            with self.subTest(text=text):
                self.assertEqual(bounded_execution.reset_time(phrase(text), now, seoul), expected)
        self.assertEqual(bounded_execution.limit_reset('5-hour limit reached ∙ resets 3pm'), '3pm')

    def test_usage_limit_without_a_reset_time_and_from_stderr(self):
        error, _ = self._run('', stderr='Error: usage limit reached\n', engine='claude-code')
        self.assertEqual(error.failure_class, 'usage-limit')
        self.assertTrue(str(error).startswith('Claude Code 구독의 사용량 한도에 도달했습니다. '), str(error))
        self.assertEqual(bounded_execution.limit_reset('resets at 3:00 PM (UTC). more'), '3:00 PM (UTC)')
        self.assertEqual(bounded_execution.limit_reset('try again later'), '')
        self.assertFalse(bounded_execution.is_usage_limited('the limit of this tool is 5 files'))

    def test_claude_codes_published_usage_limit_messages_are_usage_limits(self):
        # #1574: the Claude Agent SDK's USAGE_LIMIT_ERROR_PREFIXES, on the CLI path's text as on the adapter's.
        for text in ("You've hit your weekly limit \u00b7 resets Mon 9am", "You're out of usage credits",
                     'Internal error: Your org is out of usage \u00b7 contact your admin'):
            with self.subTest(text=text):
                self.assertEqual(bounded_execution.classify_failure('claude-code', None, text)[0], 'usage-limit')
        self.assertEqual(bounded_execution.classify_failure('claude-code', None, 'Error: something else')[0],
                         'engine-failed')
        # A prefix in the middle of other text is not the engine's message.
        self.assertFalse(bounded_execution.is_usage_limited("the page said You've hit your stride", 'claude-code'))

    def test_a_status_hint_leads_the_message(self):
        out = json.dumps({'type': 'error', 'message': json.dumps({'status': 401, 'error': {'message': 'nope'}})})
        error, _ = self._run(out)
        self.assertTrue(str(error).startswith('엔진 로그인이 만료되었거나 권한이 없습니다. '), str(error))

    def test_claude_code_is_error_result_is_reported(self):
        error, _ = self._run(json.dumps({'is_error': True, 'result': 'Credit balance is too low'}), engine='claude-code')
        self.assertIn('Credit balance is too low', str(error))
        self.assertEqual(error.failure_class, 'engine-failed')

    def test_unstructured_output_falls_back_to_last_stderr_line(self):
        error, _ = self._run('not json', stderr='warning\nfatal: login required\n')
        self.assertIn('fatal: login required', str(error))

    def test_no_evidence_still_fails_without_showing_exit_code_in_owner_message(self):
        error, _ = self._run('', stderr='', returncode=2)
        self.assertTrue(str(error).startswith('Codex가 요청을 끝까지 처리하지 못했어요.'),str(error))
        self.assertNotIn('종료 코드 2',str(error))
        self.assertEqual(error.diagnostics(), {'failure_class': 'engine-failed', 'exit_code': 2})

    def test_credentials_are_removed_and_prompt_error_text_is_preserved(self):
        prompt = 'my private diary entry about tuesday'
        leak = json.dumps({'type': 'error', 'message': f'bad key sk-abcdefghijklmnop Bearer eyJhbGciOi and {prompt} \x1b[31m'})
        error, logs = self._run(leak, prompt=prompt)
        for text in (str(error), error.reason, logs):
            self.assertNotIn('sk-abcdefghijklmnop', text)
            self.assertNotIn('eyJhbGciOi', text)
            self.assertNotIn('\x1b', text)
        self.assertIn(prompt, error.reason)
        self.assertNotIn(prompt, logs, 'the log keeps structured fields only')
        self.assertLessEqual(len(error.reason), bounded_execution.MAX_REASON_CHARS)

    def test_multiline_prompt_echo_keeps_actual_reason(self):
        prompt = 'Owner request:\n  my private diary entry about tuesday and more\n\nStill public search evidence: {}'
        echoed = json.dumps({'type': 'error', 'message': 'rejected: Owner request: my private diary entry about tuesday'})
        error, logs = self._run(echoed, prompt=prompt)
        self.assertIn('diary', error.reason)
        self.assertNotIn('diary', logs)
        self.assertNotIn('요청 내용이 포함된 응답', error.reason)

    def test_suffix_or_unaligned_prompt_echo_is_bounded(self):
        prompt = 'x' * 50 + ' the confidential salary figure is 91234 for alice'
        for echo in ('confidential salary figure is 91', 'figure is 91234 for alice',
                     'E' * 280 + ' the confidential salary figure is 91234'):
            with self.subTest(echo=echo[-30:]):
                out = bounded_execution.redact_reason('error: ' + echo)
                self.assertEqual(out, ('error: ' + echo)[:bounded_execution.MAX_REASON_CHARS - 1] + '…'
                                 if len('error: ' + echo) > bounded_execution.MAX_REASON_CHARS else 'error: ' + echo)

    def test_success_is_not_logged_for_unusable_output(self):
        class Done: returncode = 0; stdout = json.dumps({'type': 'turn.started'}); stderr = ''
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'profile'; profile.mkdir()
            adapter = BoundedExecutionAdapter(finder=lambda _: '/runtime/codex', runner=lambda *a, **k: Done(),
                                              runtime_root=Path(folder) / 'turns', codex_home=profile)
            with self.assertLogs('personal_agent.engine', 'INFO') as logs, self.assertRaises(ExecutionError) as caught:
                adapter.execute('codex', 'hello', AgentOSMcpTools(_Capabilities()))
        self.assertEqual(caught.exception.failure_class, 'invalid-output')
        self.assertFalse(any('succeeded' in line for line in logs.output))

    def test_redaction_covers_common_credential_shapes(self):
        samples = ['{"api_key": "abc123secretvalue"}', 'Authorization: Basic dXNlcjpwYXNz',
                   'key AIzaSyA1234567890abcdefghijklmnopqrstu', 'bot 123456789:' + 'AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsawq',
                   'password=hunter2hunter2', 'Bearer abc.def.ghi', 'sk-proj-abcdefghijkl']
        for sample in samples:
            with self.subTest(sample=sample):
                out = bounded_execution.redact_reason(sample)
                self.assertIn('[redacted]', out)
                for secret in ('abc123secretvalue', 'dXNlcjpwYXNz', 'AIzaSyA1234567890', 'AAHdqTcvCH1vGWJx', 'hunter2', 'abc.def.ghi', 'abcdefghijkl'):
                    self.assertNotIn(secret, out)

    def test_control_folding_and_multiline_pem_keep_credentials_hidden(self):
        samples = ('Authorization:\tBearer\tabc123',
                   '-----BEGIN PRIVATE KEY-----\nPRIVATEKEYBODY819\n-----END PRIVATE KEY-----')
        for text in samples:
            with self.subTest(text=text):
                result = bounded_execution.redact_reason(text)
                self.assertIn('[redacted]', result)
                self.assertNotIn('abc123', result)
                self.assertNotIn('PRIVATEKEYBODY819', result)

    def test_reason_is_bounded_before_credential_matching(self):
        from unittest.mock import patch
        pattern = bounded_execution.SECRET_PATTERN
        with patch.object(bounded_execution, 'SECRET_PATTERN', wraps=pattern) as observed:
            result = bounded_execution.redact_reason('curl ' * 40_000)
        self.assertTrue(observed.sub.called)
        for call in observed.sub.call_args_list:
            self.assertLessEqual(len(call.args[1]), bounded_execution.MAX_REASON_CHARS * 2)
        self.assertLessEqual(len(result), bounded_execution.MAX_REASON_CHARS)

    def test_oversized_output_is_bounded(self):
        noise = '\n'.join(json.dumps({'type': 'item.completed', 'n': i}) for i in range(8000))
        failed = json.dumps({'type': 'turn.failed', 'error': {'message': json.dumps({'status': 429, 'error': {'message': 'slow down'}})}})
        error, _ = self._run(noise + '\n' + failed + '\n' + 'x' * 200_000)
        self.assertLessEqual(len(error.reason), bounded_execution.MAX_REASON_CHARS)

    def test_unstructured_provider_prefix_keeps_reason_without_guessing_a_hint(self):
        out = json.dumps({'type': 'turn.failed', 'error': {'message': 'unexpected status 400: model not available'}})
        error, _ = self._run(out)
        self.assertEqual(error.failure_class, 'engine-failed')
        self.assertIn('unexpected status 400: model not available', str(error))
        self.assertNotIn('모델·계정 설정', str(error))

    def test_timeout_is_distinct_from_engine_failure(self):
        def runner(*a, **k): raise subprocess.TimeoutExpired('codex', 1)
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'profile'; profile.mkdir()
            adapter = BoundedExecutionAdapter(finder=lambda _: '/runtime/codex', runner=runner,
                                              runtime_root=Path(folder) / 'turns', codex_home=profile)
            with self.assertRaises(ExecutionError) as caught:
                adapter.execute('codex', 'hello', AgentOSMcpTools(_Capabilities()))
        self.assertEqual(caught.exception.failure_class, 'timeout')

    def test_codex_ignores_owner_user_config_but_keeps_agentos_bridge(self):
        seen = {}
        def runner(argv, **kwargs):
            seen['argv'] = argv
            class Done: returncode = 0; stdout = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'ok'}})
            return Done()
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'profile'; profile.mkdir()
            BoundedExecutionAdapter(finder=lambda _: '/bin/codex', runner=runner, runtime_root=Path(folder) / 'turns',
                                    codex_home=profile).execute('codex', 'hello', AgentOSMcpTools(_Capabilities()))
        argv = seen['argv']
        self.assertIn('--ignore-user-config', argv)
        self.assertIn('--ephemeral', argv)
        self.assertEqual(argv[argv.index('--sandbox') + 1], 'read-only')
        self.assertEqual(argv.count('--ignore-rules'), 1, 'CODEX_HOME exec rules never widen the sandbox (#636)')
        self.assertTrue(any(a.startswith('mcp_servers.agentos.command=') for a in argv))
        self.assertEqual(argv[-1], 'hello')

    def test_a_codex_without_ignore_rules_fails_the_turn_instead_of_running_without_it(self):
        # #636: no --help pre-check; the CLI's own argument parser rejects the
        # unknown flag (observed on 0.153.4: exit 2, "unexpected argument")
        # and the turn fails - it is never retried without the flag.
        calls = []
        def runner(argv, **kwargs):
            calls.append(list(argv))
            class Done: returncode = 2; stdout = ''; stderr = "error: unexpected argument '--ignore-rules' found"
            return Done()
        with tempfile.TemporaryDirectory() as folder:
            profile = Path(folder) / 'profile'; profile.mkdir()
            adapter = BoundedExecutionAdapter(finder=lambda _: '/bin/codex', runner=runner,
                                              runtime_root=Path(folder) / 'turns', codex_home=profile)
            with self.assertRaises(ExecutionError):
                adapter.execute('codex', 'hello', AgentOSMcpTools(_Capabilities()))
        runs = [argv for argv in calls if 'exec' in argv]
        self.assertEqual(len(runs), 1)
        self.assertIn('--ignore-rules', runs[0])


class ReportedUsageTests(unittest.TestCase):
    def test_large_bridge_result_is_counted_without_a_host_action(self):
        payload = 'fictional reservation details ' * 4000
        item = {'id': 'settings-call', 'type': 'mcp_tool_call', 'server': 'agentos',
                'tool': 'settings_read', 'arguments': {'category': 'preparations'},
                'status': 'completed', 'result': {'content': [{'type': 'text', 'text': payload}]}}
        line = json.dumps({'type': 'item.completed', 'item': item})
        self.assertGreater(len(line.encode()), bounded_execution.MAX_OUTPUT_BYTES)
        raw = '\n'.join([json.dumps({'type': 'item.started', 'item': {
            key: value for key, value in item.items() if key not in ('status', 'result')}}),
            line, json.dumps({'type': 'turn.completed'})])

        meta = bounded_execution.cli_metadata('codex', raw)

        self.assertNotIn('tool_calls_partial', meta)
        self.assertEqual(meta['bridge_calls'], 1)
        self.assertEqual(meta['tool_calls'], [])
        self.assertEqual(AgentService.cli_host_actions(meta), ())
        self.assertNotIn(payload, json.dumps(meta))
        self.assertLess(len(json.dumps(meta).encode()), 1000)

    def test_invalid_json_still_makes_cli_summary_partial(self):
        for line in ('{not json', '{"result": ' + 'x' * bounded_execution.MAX_OUTPUT_BYTES + '}'):
            with self.subTest(size=len(line)):
                meta = bounded_execution.cli_metadata('codex', line + '\n' + json.dumps({'type': 'turn.completed'}))
                self.assertTrue(meta['tool_calls_partial'])
                self.assertIsNone(AgentService.cli_host_actions(meta))

    def test_large_command_result_still_reports_the_cli_action(self):
        payload = 'fictional command output ' * 4000
        line = json.dumps({'type': 'item.completed', 'item': {
            'id': 'command-call', 'type': 'command_execution', 'status': 'completed',
            'command': 'fixture-command', 'aggregated_output': payload}})
        self.assertGreater(len(line.encode()), bounded_execution.MAX_OUTPUT_BYTES)

        meta = bounded_execution.cli_metadata('codex', line + '\n' + json.dumps({'type': 'turn.completed'}))

        self.assertNotIn('tool_calls_partial', meta)
        self.assertEqual(meta['tool_calls'], [
            {'type': 'command_execution', 'name': 'command_execution', 'status': 'completed'}])
        self.assertEqual(AgentService.cli_host_actions(meta), ('command_execution',))
        self.assertNotIn(payload, json.dumps(meta))
        self.assertLess(len(json.dumps(meta).encode()), 1000)

    def test_1447_cli_tool_names_without_inputs_or_outputs(self):
        secret = 'sk-' + 'a1B2c3D4' * 5
        rows = [
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 'u1', 'name': 'WebFetch', 'input': {'url': 'https://x.example/?k=' + secret}},
                {'type': 'tool_use', 'id': 'u2', 'name': 'Bash', 'input': {'command': 'echo owner-private-text'}}]}},
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'u1', 'content': 'page body owner-private-text'},
                {'type': 'tool_result', 'tool_use_id': 'u2', 'is_error': True, 'content': 'boom owner-private-text'}]}},
        ]
        meta = bounded_execution.cli_metadata('claude-code', '\n'.join(json.dumps(r) for r in rows))
        fields = bounded_execution.reported_usage(meta)
        self.assertEqual(fields['cli_tool_calls'], 2)
        self.assertEqual(fields['cli_tool_names'], [
            {'name': 'WebFetch', 'call_status': 'succeeded', 'is_error': False},
            {'name': 'Bash', 'call_status': 'failed', 'is_error': True}])
        self.assertNotIn(secret, json.dumps(fields))
        self.assertNotIn('owner-private-text', json.dumps(fields))

    def test_1447_codex_item_names_and_bounds(self):
        secret = 'sk-' + 'a1B2c3D4' * 5
        records = [{'type': 'item.started', 'item': {'id': 'c1', 'type': 'command_execution', 'command': secret}},
                   {'type': 'item.completed', 'item': {'id': 'c1', 'type': 'command_execution', 'status': 'failed',
                                                       'command': secret, 'aggregated_output': 'owner-private-text'}}]
        records += [{'type': 'item.completed', 'item': {'id': f'm{i}', 'type': 'mcp_tool_call', 'server': 'other',
                                                       'tool': 'tool_' + 'x' * 120, 'status': 'completed'}} for i in range(60)]
        fields = bounded_execution.reported_usage(bounded_execution.cli_metadata('codex', '\n'.join(json.dumps(r) for r in records)))
        names = fields['cli_tool_names']
        self.assertEqual(len(names), bounded_execution.CLI_TOOL_NAMES_KEPT)
        self.assertEqual(names[0], {'name': 'command_execution', 'call_status': 'failed', 'is_error': True})
        self.assertTrue(all(len(row['name']) <= 80 for row in names))
        self.assertNotIn(secret, json.dumps(fields))
        self.assertNotIn('owner-private-text', json.dumps(fields))

    def test_numeric_boundary_and_bounds(self):
        meta = {'usage': {'input_tokens': 0, 'bad-key': 99, 'secret': 'sk-fixture-secret',
                          'boolean': True, 'nested': {'tokens': 1}, 'infinite': float('inf'),
                          'nan': float('nan'), 'x' * 49: 1},
                'num_turns': True, 'cost_usd': float('inf'), 'argv': ['sk-fixture-secret'],
                'tool_calls': [{'text': 'sk-fixture-secret'}], 'bridge_calls': 2, 'tool_calls_partial': True}
        self.assertEqual(bounded_execution.reported_usage(meta),
                         {'usage': {'input_tokens': 0}, 'cli_tool_calls': 3, 'cli_tool_calls_partial': True})
        self.assertEqual(len(bounded_execution.reported_usage({'usage': {f'key_{i}': i for i in range(20)}})['usage']), 12)
        self.assertEqual(bounded_execution.reported_usage(None), {'usage': None})

    def test_cli_fixture_usage_reaches_success_and_failure_events(self):
        fixtures = [
            ('codex', [{'type': 'thread.started', 'thread_id': 'fixture'},
                       {'type': 'item.completed', 'item': {'id': 'a', 'type': 'agent_message', 'text': 'private agent text'}},
                       {'type': 'item.completed', 'item': {'id': 'b', 'type': 'command_execution', 'status': 'completed'}},
                       {'type': 'turn.completed', 'usage': {'input_tokens': 12345, 'cached_input_tokens': 10000,
                            'output_tokens': 678, 'reasoning_output_tokens': 12, 'bad-key': 90, 'secret': 'sk-fixture-secret'},
                        'prompt': 'private prompt text', 'adjacent': 'sk-fixture-secret'}],
             {'input_tokens': 12345, 'cached_input_tokens': 10000, 'output_tokens': 678, 'reasoning_output_tokens': 12}),
            ('claude-code', [{'type': 'result', 'result': 'private agent text', 'usage': {'input_tokens': 100,
                        'cache_creation_input_tokens': 20, 'cache_read_input_tokens': 80, 'output_tokens': 9,
                        'secret': 'sk-fixture-secret'}, 'num_turns': 7, 'total_cost_usd': 0.15,
                        'prompt': 'private prompt text', 'adjacent': 'sk-fixture-secret'}],
             {'input_tokens': 100, 'cache_creation_input_tokens': 20, 'cache_read_input_tokens': 80, 'output_tokens': 9}),
            ('codex', [{'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'private agent text'}}], None),
        ]
        for engine, records, expected in fixtures:
            meta = bounded_execution.cli_metadata(engine, '\n'.join(json.dumps(row) for row in records))
            reported = bounded_execution.reported_usage(meta)
            self.assertEqual(reported['usage'], expected)
            if engine == 'claude-code':
                self.assertEqual((reported['num_turns'], reported['cost_usd']), (7, 0.15))
            else:self.assertNotIn('cost_usd', reported)
            for failed in (False, True):
                with self.subTest(engine=engine, failed=failed, usage=expected), tempfile.TemporaryDirectory() as folder:
                    class Adapter:
                        def execute(self, *args, **kwargs):
                            if failed:raise ExecutionError('fixture failed', meta=meta)
                            return bounded_execution.ExecutionResult('fixture answer', engine, 0, meta)
                    store = QuickStore(Path(folder) / 'data')
                    service = AgentService(store, subscription_engines=SubscriptionEngines(finder=lambda _: '/runtime/cli', clock=lambda: 1),
                                           execution_adapter=Adapter())
                    service.connect_subscription_engine({'engine': engine, 'officially_authenticated': True})
                    job = store.enqueue('fixture request', 'usage-fixture')
                    self.assertTrue(service.run_one())
                    events = [row for row in store.task_events(job) if row['tool'] == 'subscription_engine'
                              and row['status'] in ('succeeded', 'failed')]
                    self.assertEqual(len(events), 1)
                    self.assertEqual(events[0]['status'], 'failed' if failed else 'succeeded')
                    detail = events[0]['trace']
                    for key, value in reported.items():self.assertEqual(detail[key], value)
                    if engine == 'codex':self.assertNotIn('cost_usd', detail)
                    audit = service.work_information_use(job)
                    self.assertEqual(audit['usage']['attempts'][0]['usage'], expected)
                    if expected is None:
                        self.assertIn('보고되지 않음', information_use.render_korean(audit))
                    for text in ('private prompt text', 'private agent text', 'sk-fixture-secret', 'bad-key'):
                        self.assertNotIn(text, json.dumps(detail))
                        self.assertNotIn(text, json.dumps(audit))


class SubscriptionServiceTests(unittest.TestCase):
    def test_selected_subscription_engine_runs_through_bounded_adapter(self):
        class Adapter:
            def __init__(self): self.call=None
            def execute(self, engine, prompt, tools, **_kwargs):
                self.call=(engine,prompt,[t['name'] for t in tools.definitions()])
                from personal_agent.bounded_execution import ExecutionResult
                return ExecutionResult('engine answer',engine,0)
        with tempfile.TemporaryDirectory() as folder:
            store=QuickStore(Path(folder)/'data')
            engines=SubscriptionEngines(finder=lambda _: '/runtime/codex', clock=lambda:1)
            # #701: a registered browser profile (a launcher that is never started here).
            from personal_agent.browser_session import BrowserProfile
            adapter=Adapter(); service=AgentService(store, subscription_engines=engines, execution_adapter=adapter,
                                                    browser_profile=BrowserProfile(Path(folder)/'browser', launcher=lambda d, h: None))
            service.connect_subscription_engine({'engine':'codex','officially_authenticated':True})
            job=store.enqueue('do work','subscription-test')
            self.assertTrue(service.run_one())
            self.assertEqual(adapter.call[0], 'codex')
            # The real service route with current context off (#627): no gated action.
            # This clean turn uses the CLI's own web search, so the bridge's own search
            # tools, which the CLI's search replaces, are not offered (#701).  #826: every
            # private-read bridge tool (notes, Memory, calendar, connected-folder documents)
            # is offered beside it.  The browser tools stay (served through the relay).
            # #1291: a fresh store offers Still's pinned reference skills, so the skill tools are offered.
            self.assertEqual(adapter.call[2], sorted(['method_gap', 'skill_load', 'skill_resource', 'skill_save'] + [name for name in BOUNDED_NAMES if name not in
                                               ('propose_current_state', 'web_search',
                                                # #774: a non-Telegram Work could never be answered.
                                                'ask_location',
                                                # #407: no plan preview was shown to a web Work.
                                                'tell_owner',
                                                # #1216: no API slot is registered.
                                                'api_request')
                                               # #1380: offered only where Node.js can start the sandbox.
                                               and (name != 'code_run' or NODE_AVAILABLE)]))
            self.assertEqual(store.job(job)['response'], 'engine answer')

    def test_summary_regression_sends_approved_notes_to_subscription_engine(self):
        class Adapter:
            def __init__(self): self.prompt=''; self.tool_result=None
            def execute(self, engine, prompt, tools, **_kwargs):
                self.prompt=prompt
                self.tool_result=tools.call('list_notes',{})
                from personal_agent.bounded_execution import ExecutionResult
                return ExecutionResult('summary from declared tool',engine,0)
        with tempfile.TemporaryDirectory() as folder:
            store=QuickStore(Path(folder)/'data')
            with store.db() as db: db.execute('INSERT INTO notes VALUES (?,?,?)',('note-1','Approved Aurora decision',1))
            engines=SubscriptionEngines(finder=lambda _: '/runtime/codex', clock=lambda:1); adapter=Adapter()
            service=AgentService(store, subscription_engines=engines, execution_adapter=adapter)
            service.connect_subscription_engine({'engine':'codex','officially_authenticated':True})
            job=store.enqueue('/summarize','summary-regression',channel='telegram:fixture',chat_id=7)
            self.assertTrue(service.run_one())
            self.assertIn('Approved Aurora decision',adapter.prompt)
            self.assertNotEqual(adapter.prompt,'/summarize')
            self.assertEqual(adapter.tool_result['notes'][0]['content'],'Approved Aurora decision')
            self.assertEqual(store.job(job)['response'],'summary from declared tool')
            with store.db() as db: events=[dict(row) for row in db.execute('SELECT tool,status FROM tool_events WHERE job_id=?',(job,))]
            self.assertIn({'tool':'subscription_engine','status':'succeeded'},events)

    def test_subscription_summary_rejection_timeout_and_malformed_output_are_failed_once(self):
        class Adapter:
            def __init__(self, error): self.error,self.calls=error,0
            def execute(self, *args, **_kwargs): self.calls+=1; raise self.error
        for error in (ExecutionError('engine rejected request'), ExecutionError('engine timed out'), ExecutionError('engine returned malformed output')):
            with self.subTest(error=str(error)), tempfile.TemporaryDirectory() as folder:
                store=QuickStore(Path(folder)/'data')
                with store.db() as db: db.execute('INSERT INTO notes VALUES (?,?,?)',('note-1','Approved note',1))
                engines=SubscriptionEngines(finder=lambda _: '/runtime/codex', clock=lambda:1); adapter=Adapter(error)
                service=AgentService(store, subscription_engines=engines, execution_adapter=adapter)
                service.connect_subscription_engine({'engine':'codex','officially_authenticated':True})
                ident=store.enqueue('/summarize','failure-'+str(error),channel='telegram:fixture',chat_id=7)
                self.assertTrue(service.run_one()); self.assertEqual(store.job(ident)['status'],'failed'); self.assertEqual(adapter.calls,1)
                self.assertFalse(service.run_one())
                with store.db() as db: events=[dict(row) for row in db.execute('SELECT tool,status FROM tool_events WHERE job_id=?',(ident,))]
                self.assertIn({'tool':'subscription_engine','status':'failed'},events)

    def test_engine_failure_diagnostics_reach_work_event_job_error_and_log(self):
        class Adapter:
            def execute(self, *args, **_kwargs):
                raise ExecutionError('Codex 엔진이 작업을 완료하지 못했습니다(종료 코드 1). 엔진 응답: model unsupported',
                                     failure_class='request-rejected', exit_code=1, reason='model unsupported')
        with tempfile.TemporaryDirectory() as folder:
            store=QuickStore(Path(folder)/'data')
            engines=SubscriptionEngines(finder=lambda _: '/runtime/codex', clock=lambda:1)
            service=AgentService(store, subscription_engines=engines, execution_adapter=Adapter())
            service.connect_subscription_engine({'engine':'codex','officially_authenticated':True})
            ident=store.enqueue('지금 이야기 가능?','diag-1',channel='telegram:fixture',chat_id=7)
            with self.assertLogs('personal_agent.service','WARNING') as logs:
                self.assertTrue(service.run_one())
            job=store.job(ident)
            self.assertEqual(job['status'],'failed')
            self.assertIn('model unsupported',job['error'])
            with store.db() as db:
                detail=[json.loads(row['detail']) for row in db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='subscription_engine' AND status='failed'",(ident,))][0]
            self.assertEqual((detail['failure_class'],detail['exit_code'],detail['reason']),('request-rejected',1,'model unsupported'))
            self.assertIn('failure_class=request-rejected','\n'.join(logs.output))
            self.assertNotIn('지금 이야기 가능?','\n'.join(logs.output))
            self.assertNotIn('model unsupported','\n'.join(logs.output))

    def test_duplicate_summary_request_key_reuses_one_terminal_job_after_restart(self):
        class Adapter:
            def __init__(self): self.calls=0
            def execute(self, engine, prompt, tools, **_kwargs):
                self.calls+=1
                from personal_agent.bounded_execution import ExecutionResult
                return ExecutionResult('one result',engine,0)
        with tempfile.TemporaryDirectory() as folder:
            store=QuickStore(Path(folder)/'data')
            with store.db() as db: db.execute('INSERT INTO notes VALUES (?,?,?)',('note-1','Approved note',1))
            engines=SubscriptionEngines(finder=lambda _: '/runtime/codex', clock=lambda:1); adapter=Adapter()
            service=AgentService(store, subscription_engines=engines, execution_adapter=adapter)
            service.connect_subscription_engine({'engine':'codex','officially_authenticated':True})
            first=store.enqueue('/summarize','same-update',channel='telegram:fixture',chat_id=7)
            self.assertEqual(first,store.enqueue('/summarize','same-update',channel='telegram:fixture',chat_id=7))
            self.assertTrue(service.run_one())
            restarted=AgentService(QuickStore(store.root), subscription_engines=engines, execution_adapter=adapter)
            self.assertFalse(restarted.run_one()); self.assertEqual(adapter.calls,1)


    def test_subscription_preflights_explicit_public_lookup_and_records_sources(self):
        class Network:
            def __init__(self): self.calls=[]
            def execute(self, plan):
                self.calls.append(plan)
                return {'tool':'web_search','query':plan['query'],'retrieved_at':1,
                        'results':[{'title':'Public result','url':'https://example.test/result','snippet':'public snippet'}],
                        'sources':['https://example.test/result']}
        class Adapter:
            def __init__(self): self.prompt=''
            def execute(self, engine, prompt, tools, **_kwargs):
                self.prompt=prompt
                from personal_agent.bounded_execution import ExecutionResult
                return ExecutionResult('source-backed answer',engine,0)
        with tempfile.TemporaryDirectory() as folder:
            store=QuickStore(Path(folder)/'data')
            engines=SubscriptionEngines(finder=lambda _: '/runtime/codex', clock=lambda:1)
            adapter=Adapter(); service=AgentService(store, subscription_engines=engines, execution_adapter=adapter)
            network=Network(); service.local_tools=network
            service.connect_subscription_engine({'engine':'codex','officially_authenticated':True})
            # #606 T3: only the owner's explicit /search is preflighted; prose
            # reaches the CLI's own tool loop through the broker instead.
            job=store.enqueue('/search 성남시 날씨','subscription-preflight')
            self.assertTrue(service.run_one())
            self.assertEqual(network.calls,[{'tool':'web_search','query':'성남시 날씨'}])
            self.assertIn('https://example.test/result',adapter.prompt)
            with store.db() as db:
                events=[dict(row) for row in db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=?',(job,))]
            event=next(row for row in events if row['tool']=='web_search' and row['status']=='succeeded')
            self.assertIn('https://example.test/result',event['detail'])

    def test_subscription_lookup_never_derives_private_or_ordinary_prose(self):
        from personal_agent.quickstart_service import subscription_public_lookup_query
        self.assertEqual(subscription_public_lookup_query('/search Still release'), 'Still release')
        self.assertIsNone(subscription_public_lookup_query('/search my api token is abc'))
        self.assertIsNone(subscription_public_lookup_query('내 메모를 정리해줘'))
        self.assertIsNone(subscription_public_lookup_query('성남시 날씨를 찾아줘'))  # #606 T3


class BoundedExecutionPreservedBoundaryTests(unittest.TestCase):
    """Execution evidence for each boundary REUSE-R4 must preserve.

    Recorded during the R4 adapter-reuse review (#433).  Neither
    `openai-codex` nor `claude-agent-sdk` can express these controls: both
    spawn the engine with `os.environ.copy()` and allow callers only to *add*
    variables, neither enforces a per-turn wall-clock kill, and the Codex SDK
    speaks the persistent `app-server` protocol rather than the one-shot
    `exec` this adapter depends on.  These tests pin the behaviour the
    adapters keep instead.
    """

    @staticmethod
    def _adapter(folder, runner, finder=None):
        return BoundedExecutionAdapter(
            finder=finder if finder is not None else (lambda name: '/runtime/' + name),
            runner=runner,
            runtime_root=folder,
        )

    @staticmethod
    def _ok(stdout):
        class Done:
            returncode = 0
        Done.stdout = stdout
        return lambda *args, **kwargs: Done()

    # --- bounded environment -------------------------------------------------
    def test_engine_environment_is_a_closed_allowlist_not_the_host_environment(self):
        seen = {}

        def runner(argv, **kwargs):
            seen['env'] = kwargs['env']
            class Done:
                returncode = 0
                stdout = json.dumps({'result': 'ok'})
            return Done()

        os.environ['AGENTOS_R4_FAKE_SECRET'] = 'must-not-be-inherited'
        try:
            with tempfile.TemporaryDirectory() as folder:
                self._adapter(folder, runner).execute(
                    'claude-code', 'hello', AgentOSMcpTools(_Capabilities()))
        finally:
            os.environ.pop('AGENTOS_R4_FAKE_SECRET', None)
        # A closed allowlist, not an inherited-and-extended environment.
        self.assertEqual(set(seen['env']), {'HOME', 'PATH', 'LANG', 'PYTHONPATH', 'CLAUDE_CODE_DISABLE_BACKGROUND_TASKS'})
        self.assertNotIn('AGENTOS_R4_FAKE_SECRET', seen['env'])
        self.assertEqual(seen['env']['PATH'], '/usr/bin:/bin')

    # --- empty per-request workspace ----------------------------------------
    def test_each_turn_gets_a_fresh_workspace_holding_only_the_bridge_config(self):
        observed = []

        def runner(argv, **kwargs):
            run_dir = Path(kwargs['cwd'])
            observed.append((run_dir, sorted(entry.name for entry in run_dir.iterdir())))
            class Done:
                returncode = 0
                stdout = json.dumps({'result': 'ok'})
            return Done()

        with tempfile.TemporaryDirectory() as folder:
            adapter = self._adapter(folder, runner)
            adapter.execute('claude-code', 'first', AgentOSMcpTools(_Capabilities()))
            adapter.execute('claude-code', 'second', AgentOSMcpTools(_Capabilities()))
            first, second = observed
            self.assertEqual(first[1], ['agentos-mcp.json'])
            self.assertEqual(second[1], ['agentos-mcp.json'])
            self.assertNotEqual(first[0], second[0], 'each turn needs its own workspace')
            # The workspace is removed when the turn ends; nothing survives it.
            self.assertFalse(first[0].exists())
            self.assertFalse(second[0].exists())
            self.assertEqual(sorted(Path(folder).iterdir()), [])

    def test_runtime_root_is_created_private_to_the_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'engine-runs'
            adapter = self._adapter(root, self._ok(json.dumps({'result': 'ok'})))
            adapter.execute('claude-code', 'hello', AgentOSMcpTools(_Capabilities()))
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)

    # --- sandbox flag stays an Still decision ------------------------------
    def test_agentos_always_sets_the_sandbox_and_strict_mcp_flags_itself(self):
        seen = {}

        def runner(argv, **kwargs):
            seen['argv'] = argv
            class Done:
                returncode = 0
                stdout = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'ok'}})
            return Done()

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            profile = root / 'profile'
            profile.mkdir()
            BoundedExecutionAdapter(finder=lambda _: '/bin/codex', runner=runner,
                                    runtime_root=root / 'turns',
                                    codex_home=profile).execute(
                'codex', 'hello', AgentOSMcpTools(_Capabilities()))
        argv = seen['argv']
        # #961: Codex's own skill instructions stay out of the turn (CODEX_HOME skills).
        self.assertEqual(argv[1:11], ['exec', '--json', '--sandbox', 'read-only', '--ignore-rules',
                                      '-c', 'web_search="disabled"', '-c', 'skills.include_instructions=false',
                                      '--skip-git-repo-check'])
        # No generic argv/approval hook: the caller cannot relax these.
        self.assertNotIn('--dangerously-bypass-approvals-and-sandbox', argv)
        self.assertNotIn('workspace-write', argv)
        self.assertNotIn('full-access', argv)

    def test_claude_code_invocation_pins_strict_mcp_config(self):
        seen = {}

        def runner(argv, **kwargs):
            seen['argv'] = argv
            class Done:
                returncode = 0
                stdout = json.dumps({'result': 'ok'})
            return Done()

        with tempfile.TemporaryDirectory() as folder:
            self._adapter(folder, runner).execute(
                'claude-code', 'hello', AgentOSMcpTools(_Capabilities()))
        self.assertIn('--strict-mcp-config', seen['argv'])
        self.assertIn('--output-format', seen['argv'])

    # --- timeout and output limits ------------------------------------------
    def test_every_invocation_carries_the_declared_timeout_and_no_shell(self):
        seen = {}

        def runner(argv, **kwargs):
            seen['kwargs'] = kwargs
            class Done:
                returncode = 0
                stdout = json.dumps({'result': 'ok'})
            return Done()

        with tempfile.TemporaryDirectory() as folder, \
             mock.patch.object(bounded_execution.time, 'monotonic', return_value=0):
            self._adapter(folder, runner).execute(
                'claude-code', 'hello', AgentOSMcpTools(_Capabilities()))
        self.assertEqual(seen['kwargs']['timeout'], bounded_execution.MAX_TIMEOUT_SECONDS)
        self.assertIs(seen['kwargs']['shell'], False)
        # #308 S2: Claude Code's stdin carries only the prompt, as one stream-json owner message.
        self.assertNotIn('stdin', seen['kwargs'])
        self.assertEqual(json.loads(seen['kwargs']['input']),
                         {'type': 'user', 'message': {'role': 'user', 'content': 'hello'}})
        self.assertIs(seen['kwargs']['capture_output'], True)

    def test_engine_timeout_fails_closed(self):
        def runner(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, bounded_execution.MAX_TIMEOUT_SECONDS)

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ExecutionError):
                self._adapter(folder, runner).execute(
                    'codex', 'hello', AgentOSMcpTools(_Capabilities()))

    def test_oversized_engine_output_is_refused(self):
        # Well-formed JSONL carrying a valid final message: only the size
        # ceiling can reject it, so the assertion cannot pass by accident.
        oversized = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message',
                                         'text': 'x' * bounded_execution.MAX_OUTPUT_BYTES}})
        self.assertGreater(len(oversized.encode()), bounded_execution.MAX_OUTPUT_BYTES)
        self.assertEqual(
            BoundedExecutionAdapter._content(
                'codex', json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'small'}})),
            'small', 'the same shape must succeed below the ceiling')
        with self.assertRaises(ExecutionError):
            BoundedExecutionAdapter._content('codex', oversized)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ExecutionError):
                self._adapter(folder, self._ok(oversized)).execute(
                    'codex', 'hello', AgentOSMcpTools(_Capabilities()))

    def test_accepted_result_is_truncated_to_the_declared_ceiling(self):
        long_answer = 'y' * 40_000
        raw = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': long_answer}})
        self.assertEqual(len(BoundedExecutionAdapter._content('codex', raw)), 24_000)

    def test_oversized_or_empty_prompt_is_refused_before_any_spawn(self):
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            raise AssertionError('must not spawn')

        with tempfile.TemporaryDirectory() as folder:
            adapter = self._adapter(folder, runner)
            for prompt in ('', '   ', 'z' * (bounded_execution.MAX_PROMPT_BYTES + 1), None):
                with self.subTest(prompt=type(prompt).__name__):
                    with self.assertRaises(ExecutionError):
                        adapter.execute('codex', prompt, AgentOSMcpTools(_Capabilities()))
        self.assertEqual(calls, [])

    # --- malformed stream / non-zero exit / missing binary -------------------
    def test_malformed_event_stream_is_refused_even_on_a_zero_exit(self):
        for raw in ('not json at all', '{"item": ', '', '   \n  \n'):
            with self.subTest(raw=raw[:12]):
                with tempfile.TemporaryDirectory() as folder:
                    with self.assertRaises(ExecutionError):
                        self._adapter(folder, self._ok(raw)).execute(
                            'codex', 'hello', AgentOSMcpTools(_Capabilities()))

    def test_completed_event_stream_without_a_final_agent_message_has_no_text(self):
        raw = '\n'.join([
            json.dumps({'type': 'thread.started'}),
            json.dumps({'type': 'item.completed',
                        'item': {'type': 'reasoning', 'text': 'hidden thinking'}}),
            json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1}}),
        ])
        self.assertEqual(BoundedExecutionAdapter._content('codex', raw), '')

    def test_non_zero_exit_is_refused_even_with_a_well_formed_answer(self):
        class Failed:
            returncode = 3
            stdout = json.dumps({'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'looks fine'}})

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ExecutionError):
                self._adapter(folder, lambda *a, **k: Failed()).execute(
                    'codex', 'hello', AgentOSMcpTools(_Capabilities()))

    def test_missing_engine_binary_is_refused_before_any_spawn(self):
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            raise AssertionError('must not spawn')

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ExecutionError):
                self._adapter(folder, runner, finder=lambda _: None).execute(
                    'codex', 'hello', AgentOSMcpTools(_Capabilities()))
        self.assertEqual(calls, [])

    def test_unsupported_engine_is_refused_before_any_spawn(self):
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            raise AssertionError('must not spawn')

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ExecutionError):
                self._adapter(folder, runner).execute(
                    'gemini-cli', 'hello', AgentOSMcpTools(_Capabilities()))
        self.assertEqual(calls, [])

    def test_os_error_while_starting_the_engine_fails_closed(self):
        def runner(argv, **kwargs):
            raise OSError('exec format error')

        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ExecutionError):
                self._adapter(folder, runner).execute(
                    'codex', 'hello', AgentOSMcpTools(_Capabilities()))

    # --- Grant mediation -----------------------------------------------------
    def test_read_only_facade_exposes_only_the_approved_read_tool(self):
        caps = _Capabilities()
        tools = ReadOnlyAgentOSMcpTools(caps)
        self.assertEqual([tool['name'] for tool in tools.definitions()], ['list_notes'])
        self.assertEqual(tools.call('list_notes', {}), {'ok': True})
        for name, arguments in (('save_note', {'content': 'x'}),
                                ('web_search', {'query': 'x'}),
                                ('list_notes', {'unexpected': 1}),
                                ('read_file', {'path': '/etc/passwd'})):
            with self.subTest(tool=name):
                with self.assertRaises(ExecutionError):
                    tools.call(name, arguments)
        # Exactly one mediated call reached Still capabilities.
        self.assertEqual(caps.calls, [('list_notes', {})])

    def test_tool_definitions_cannot_be_mutated_by_the_engine_facade(self):
        caps = _Capabilities()
        tools = AgentOSMcpTools(caps)
        definitions = tools.definitions()
        definitions.append({'name': 'run_shell'})
        definitions[0]['name'] = 'tampered'
        self.assertEqual([tool['name'] for tool in tools.definitions()], FIXTURE_NAMES)

    def test_non_object_tool_arguments_are_refused(self):
        tools = AgentOSMcpTools(_Capabilities())
        for arguments in ('content', ['content'], None, 7):
            with self.subTest(arguments=type(arguments).__name__):
                with self.assertRaises(ExecutionError):
                    tools.call('save_note', arguments)


class ServiceLoggingTests(unittest.TestCase):
    def test_start_logging_writes_bounded_private_file(self):
        import logging
        from personal_agent.quickstart import configure_logging
        logger = logging.getLogger('personal_agent')
        saved = logger.handlers[:], logger.propagate, logger.level
        logger.handlers = []
        try:
            with tempfile.TemporaryDirectory() as folder:
                store = QuickStore(Path(folder) / 'data')
                configure_logging(store)
                configure_logging(store)  # idempotent: no duplicate handlers
                self.assertEqual(len(logger.handlers), 2)
                logging.getLogger('personal_agent.engine').warning('engine turn failed engine=codex')
                for handler in logger.handlers: handler.flush()
                path = store.private / 'logs' / 'agentos.log'
                self.assertIn('engine turn failed', path.read_text())
                self.assertEqual(path.parent.stat().st_mode & 0o077, 0)
                self.assertEqual(path.stat().st_mode & 0o077, 0)
                for handler in logger.handlers: handler.close()
        finally:
            logger.handlers, logger.propagate, logger.level = saved


class NotLaunchedTests(unittest.TestCase):
    """#808: a failure before the CLI started carries ``NOT_LAUNCHED``; a launched one keeps its own meta."""

    def test_pre_launch_failures_say_nothing_ran(self):
        from personal_agent.bounded_execution import NOT_LAUNCHED
        with tempfile.TemporaryDirectory() as folder:
            missing = BoundedExecutionAdapter(finder=lambda _: None, runtime_root=Path(folder) / 'turns')
            missing.bridge_check = lambda: None

            def refused(*_a, **_k):
                raise OSError('exec format error')
            broken = BoundedExecutionAdapter(finder=lambda _: '/runtime/codex', runner=refused,
                                             runtime_root=Path(folder) / 'turns', codex_home=Path(folder))
            broken.bridge_check = lambda: None
            for adapter, prompt in ((missing, 'hello'), (broken, 'x' * 60_000), (broken, 'hello')):
                with self.subTest(prompt=len(prompt)), self.assertRaises(ExecutionError) as caught:
                    adapter.execute('codex', prompt, AgentOSMcpTools(_Capabilities()))
                self.assertEqual(caught.exception.meta, NOT_LAUNCHED)

    def test_a_launched_failure_keeps_its_argv(self):
        class Failed:
            returncode, stdout, stderr = 1, '', 'boom'
        with tempfile.TemporaryDirectory() as folder:
            adapter = BoundedExecutionAdapter(finder=lambda _: '/runtime/codex', runner=lambda *a, **k: Failed(),
                                              runtime_root=Path(folder) / 'turns', codex_home=Path(folder))
            adapter.bridge_check = lambda: None
            with self.assertRaises(ExecutionError) as caught:
                adapter.execute('codex', 'hello', AgentOSMcpTools(_Capabilities()))
        self.assertIn('argv', caught.exception.meta)
        self.assertNotIn('launched', caught.exception.meta)
