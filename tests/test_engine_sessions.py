"""#1639 spike: one standing intent = one resumed engine session (setting ``engine_session_mode``, default off).

Real store, fake clock, injected engine turns: no CLI, model, Telegram or network is contacted.
"""
import json
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from personal_agent import engine_session_codex, engine_sessions as es
from personal_agent import preparations as prep
from personal_agent.bounded_execution import BoundedExecutionAdapter, ExecutionError, ExecutionResult
from personal_agent.quickstart_store import QuickStore

START = 1_900_000_000.0
CODEX_SESSION_ID = '01890abc-def0-7123-8abc-def012345678'


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = QuickStore(Path(tmp.name))
        self.now = START
        self.preparations = prep.Preparations(self.store, clock=lambda: self.now)

    def events(self, job_id=None):
        with self.store.db() as db:
            rows = db.execute("SELECT job_id,status,detail FROM tool_events WHERE tool='engine_session' ORDER BY id").fetchall()
        return [(r['job_id'], r['status'], json.loads(r['detail'])) for r in rows if job_id in (None, r['job_id'])]

    def window_row(self, every=300, accepted_by=prep.ACCEPTED_OWNER_WORK, line_id=None, goal='확인 방법 A'):
        return self.preparations.create(kind='prepare', goal=goal, due_at=self.now + every, timezone='Asia/Seoul',
                                        recurrence=None, channel='web', created_from='w-setup',
                                        state=prep.STATE_SCHEDULED, accepted_by=accepted_by,
                                        window=(every, self.now + 2100, 8), line_id=line_id)


class SettingTests(Base):
    def test_off_by_default_and_only_true_turns_it_on(self):
        self.assertFalse(es.enabled(self.store))
        for value in (1, 'true', 'on', {}, None):
            self.store.put(es.SETTING, value)
            self.assertFalse(es.enabled(self.store), value)
        self.store.put(es.SETTING, True)
        self.assertTrue(es.enabled(self.store))

    def test_no_handle_when_off_or_not_a_preparation_run(self):
        row = self.window_row()
        job = {'id': 'w1', 'request_key': prep.request_key(row['id'], row['due_at'])}
        self.assertIsNone(es.for_work(self.store, job, self.preparations))  # setting off: product path
        self.store.put(es.SETTING, True)
        self.assertIsNone(es.for_work(self.store, {'id': 'w2', 'request_key': 'owner:abc'}, self.preparations))
        handle = es.for_work(self.store, job, self.preparations)
        self.assertEqual(handle.key, 'row:' + row['id'])
        self.assertEqual(es.intent_key({'id': 'r', 'line_id': 'L1'}), 'line:L1')

    def test_preparation_lookup_failure_leaves_the_work_on_the_product_path(self):
        self.store.put(es.SETTING, True)
        job = {'id': 'w1', 'request_key': prep.request_key('row-id', self.now)}
        with patch.object(self.preparations, 'get', side_effect=RuntimeError('internal details')):
            self.assertIsNone(es.for_work(self.store, job, self.preparations))
        self.assertEqual(self.events('w1'), [('w1', 'session_error', {'error': 'RuntimeError'})])


class LineageKeyTests(Base):
    """Round 5: a replacement row serves the same intent as the row it replaced."""

    def replace(self, new_id, old_id):
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (new_id, 'preparation_lineage', 'replaced', json.dumps({'replaces': old_id}), self.now))

    def key_of(self, row):
        self.store.put(es.SETTING, True)
        job = {'id': 'w-' + row['id'], 'request_key': prep.request_key(row['id'], row['due_at'])}
        return es.for_work(self.store, job, self.preparations).key

    def test_a_replacement_chain_keeps_its_first_rows_session(self):
        first, second, third = self.window_row(goal='방법 1'), self.window_row(every=120, goal='방법 2'), self.window_row(every=300, goal='방법 3')
        self.replace(second['id'], first['id'])
        self.replace(third['id'], second['id'])
        self.assertEqual(self.key_of(third), 'row:' + first['id'])
        self.assertEqual(self.key_of(second), 'row:' + first['id'])
        self.assertEqual(self.key_of(first), 'row:' + first['id'])

    def test_a_line_anywhere_up_the_chain_keys_the_line_and_a_cycle_ends_the_walk(self):
        lined, plain = self.window_row(line_id='L7', goal='방법 4'), self.window_row(goal='방법 5')
        self.replace(plain['id'], lined['id'])
        self.assertEqual(self.key_of(plain), 'line:L7')
        a, b = self.window_row(goal='방법 6'), self.window_row(goal='방법 7')
        self.replace(a['id'], b['id'])
        self.replace(b['id'], a['id'])
        self.assertIn(self.key_of(a), {'row:' + a['id'], 'row:' + b['id']})

    def test_an_unrelated_row_keeps_its_own_session(self):
        first, other = self.window_row(goal='방법 8'), self.window_row(goal='방법 9')
        self.assertEqual(self.key_of(other), 'row:' + other['id'])
        self.assertNotEqual(self.key_of(other), self.key_of(first))


class TurnLockTests(Base):
    """Round 5: one turn at a time per intent's session; a busy session sends the wake to the cold path."""

    def test_the_lock_excludes_a_second_holder_until_released(self):
        one = es.EngineSession(self.store, 'row:r1', 'w1')
        two = es.EngineSession(self.store, 'row:r1', 'w2')
        other = es.EngineSession(self.store, 'row:r2', 'w3')
        held = one.try_lock('codex')
        self.assertIsNotNone(held)
        self.assertIsNone(two.try_lock('codex'))
        free = other.try_lock('codex')
        self.assertIsNotNone(free)
        one.unlock(held)
        again = two.try_lock('codex')
        self.assertIsNotNone(again)
        two.unlock(again)
        other.unlock(free)

    def test_a_busy_session_runs_the_wake_cold_and_leaves_the_session_alone(self):
        holder = es.EngineSession(self.store, 'row:r1', 'w-run', clock=lambda: self.now)
        session_id = str(uuid.uuid4())
        holder.remember('codex', session_id, resumed=False)
        held = holder.try_lock('codex')
        handle = es.EngineSession(self.store, 'row:r1', 'w-busy', clock=lambda: self.now)
        adapter = FallbackAdapter(['ok'])
        tools = SimpleNamespace(engine_session=handle, PROFILE='trusted-local')
        self.assertEqual(adapter.execute('codex', 'p', tools).content, 'ok')
        self.assertEqual(adapter.seen, [None])  # cold: no session handle reached the turn
        self.assertFalse(tools.engine_session_cold)
        self.assertEqual([s for _j, s, _d in self.events('w-busy')], ['busy'])
        self.assertEqual(handle.stored_id('codex'), session_id)
        holder.unlock(held)
        adapter = FallbackAdapter(['ok'])
        adapter.execute('codex', 'p', tools)
        self.assertIsNotNone(adapter.seen[0])  # free again: the session is used
        self.assertIsNotNone(handle.try_lock('codex'))  # released after the turn


class RecordTests(Base):
    def test_record_keeps_ids_and_counts_only_and_bounds_growth(self):
        handle = es.EngineSession(self.store, 'line:L1', 'w1', clock=lambda: self.now)
        self.assertIsNone(handle.stored_id('codex'))
        sid = str(uuid.uuid4())
        self.assertEqual(handle.remember('codex', sid, resumed=False), 1)
        self.assertEqual(handle.remember('codex', sid, resumed=True), 2)
        self.assertEqual(handle.stored_id('codex'), sid)
        record = self.store.config(es.RECORD_PREFIX + 'line:L1')
        self.assertEqual(set(record['codex']), {'id', 'wakes', 'updated'})  # no authority, standing or budget
        self.store.put(es.RECORD_PREFIX + 'line:L1', {'codex': {'id': sid, 'wakes': es.MAX_WAKES}})
        self.assertIsNone(handle.stored_id('codex'))  # grown past the bound: a fresh session
        self.store.put(es.RECORD_PREFIX + 'line:L1', {'codex': {'id': 'not-a-uuid', 'wakes': 1}})
        self.assertIsNone(handle.stored_id('codex'))
        handle.forget('codex')
        self.assertEqual(self.store.config(es.RECORD_PREFIX + 'line:L1'), {})

    def test_codex_rotation_uses_the_turn_delta_at_the_threshold(self):
        handle = es.EngineSession(self.store, 'line:L1', 'w1')
        sid = str(uuid.uuid4())
        total = 40_000
        handle.remember('codex', sid, resumed=False, input_tokens=total)
        self.assertEqual(handle.last_input_tokens('codex'), total)
        self.assertFalse(handle.rotation_due('codex'))
        for delta, due in ((es.COMPACT_INPUT_TOKENS - 1, False), (es.COMPACT_INPUT_TOKENS, True), (70_000, True)):
            total += delta
            handle.remember('codex', sid, resumed=True, input_tokens=total)
            self.assertEqual(handle.last_input_tokens('codex'), delta)
            self.assertEqual(handle.rotation_due('codex'), due)
            self.assertEqual(self.store.config(es.RECORD_PREFIX + handle.key)['codex']['input_tokens'], total)

    def test_codex_rotation_compares_resumed_input_with_an_expensive_cold_turn(self):
        handle = es.EngineSession(self.store, 'line:L1', 'w1')
        sid = str(uuid.uuid4())
        handle.remember('codex', sid, resumed=False, input_tokens=150_000)
        self.assertFalse(handle.rotation_due('codex'))
        handle.remember('codex', sid, resumed=True, input_tokens=180_000)
        self.assertEqual(handle.last_input_tokens('codex'), 30_000)
        self.assertFalse(handle.rotation_due('codex'))
        handle.remember('codex', sid, resumed=True, input_tokens=250_000)
        self.assertEqual(handle.last_input_tokens('codex'), 70_000)
        self.assertFalse(handle.rotation_due('codex'))
        handle.remember('codex', sid, resumed=True, input_tokens=410_000)
        self.assertEqual(handle.last_input_tokens('codex'), 160_000)
        self.assertTrue(handle.rotation_due('codex'))
        record = self.store.config(es.RECORD_PREFIX + handle.key)['codex']
        self.assertEqual(record['base_input_tokens'], 150_000)

    def test_codex_resume_without_a_baseline_records_the_total_for_the_next_wake(self):
        handle = es.EngineSession(self.store, 'line:L1', 'w1')
        sid = str(uuid.uuid4())
        handle.remember('codex', sid, resumed=False)
        handle.remember('codex', sid, resumed=True, input_tokens=97_000)
        self.assertIsNone(handle.last_input_tokens('codex'))
        self.assertFalse(handle.rotation_due('codex'))
        handle.remember('codex', sid, resumed=True, input_tokens=186_000)
        self.assertEqual(handle.last_input_tokens('codex'), 89_000)
        self.assertTrue(handle.rotation_due('codex'))

    def test_claude_keeps_the_last_result_usage_with_both_cache_counts(self):
        handle = es.EngineSession(self.store, 'line:L1', 'w1')
        sid = str(uuid.uuid4())
        stdout = '\n'.join(map(json.dumps, (
            {'type': 'result', 'usage': {'input_tokens': 1}},
            {'type': 'result', 'usage': {'input_tokens': 100, 'cache_read_input_tokens': 50_000,
                                        'cache_creation_input_tokens': 9900}},
            {'type': 'other', 'usage': {'input_tokens': 2}},
        )))
        BoundedExecutionAdapter._session_kept(handle, 'claude-code', stdout, sid, None)
        self.assertEqual(handle.last_input_tokens('claude-code'), 60_000)
        self.assertFalse(handle.rotation_due('claude-code'))
        stdout = json.dumps({'type': 'result', 'usage': {'input_tokens': 123}})
        BoundedExecutionAdapter._session_kept(handle, 'claude-code', stdout, sid, sid)
        self.assertEqual(handle.last_input_tokens('claude-code'), 123)
        self.assertFalse(handle.rotation_due('claude-code'))
        record = self.store.config(es.RECORD_PREFIX + handle.key)['claude-code']
        self.assertEqual(record['base_input_tokens'], 60_000)

    def test_invalid_key_refused(self):
        with self.assertRaises(ValueError):
            es.EngineSession(self.store, '../x', 'w1')

    def test_claude_argv(self):
        sid = str(uuid.uuid4())
        argv = ['claude', '-p', '--input-format', 'stream-json', '--allowedTools', 'a']
        self.assertEqual(es.claude_session_argv(argv, sid, resume=False)[1:4], ['-p', '--session-id', sid])
        self.assertEqual(es.claude_session_argv(argv, sid, resume=True)[1:4], ['-p', '--resume', sid])
        self.assertEqual(es.claude_session_argv(argv, sid, resume=True)[-2:], ['--allowedTools', 'a'])
        with self.assertRaises(ValueError):
            es.claude_session_argv([*argv, '--no-session-persistence'], sid, resume=True)

    def test_resume_prompt_carries_only_new_facts(self):
        context = {
            'request': 'run 3 of the watch',
            'conversation': [{'role': 'user', 'content': 'OLD'}],
            'profile': 'PROFILE',
            'instructions': 'INSTR',
            'skills': 'SKILLS',
            'current_context': 'Local time is 09:00.',
            'prepared': 'The previous report is ready.',
            'brief': 'Include the timestamp of the latest update.',
            'attachments': '1 document.',
            'surface': 'slack',
        }
        text = es.resume_prompt(context)
        self.assertTrue(text.startswith('# New wake of the same standing work\n'))
        expected = (context['current_context'], context['prepared'], context['brief'], context['attachments'],
                    'In their paired Slack direct message.', '# Current request\n' + context['request'])
        for section in expected:
            self.assertIn(section, text)
        positions = [text.index(section) for section in expected]
        self.assertEqual(positions, sorted(positions))
        for old in ('OLD', 'PROFILE', 'INSTR', 'SKILLS'):
            self.assertNotIn(old, text)


class CodexSessionLaunchTests(Base):
    def test_session_preparation_failure_runs_the_product_path_once(self):
        context = {'instructions': '', 'conversation': [{'role': 'user', 'content': 'Standing conversation'}],
                   'request': 'Prepare the briefing'}
        root = Path(self.store.root)
        login = root / 'codex-login'
        login.mkdir()
        (login / 'auth.json').touch()
        for stage in ('rotation_due', 'resume_prompt', 'prepare_home'):
            with self.subTest(stage=stage):
                handle = es.EngineSession(self.store, 'row:replacement', stage)
                handle.remember('codex', CODEX_SESSION_ID, resumed=False, input_tokens=22_369)
                work = handle.home('codex') / 'work'
                work.mkdir(exist_ok=True)
                launches = []

                def runner(argv, *, cwd, env, **_kwargs):
                    launches.append((argv, cwd, env['CODEX_HOME']))
                    stdout = json.dumps({'type': 'item.completed',
                                         'item': {'type': 'agent_message', 'text': 'ok'}})
                    return subprocess.CompletedProcess(argv, 0, stdout, '')

                adapter = BoundedExecutionAdapter(finder=lambda name: '/fixture/' + name, runner=runner,
                                                  runtime_root=root / 'turns', codex_home=login)
                adapter.bridge_check = lambda: None
                capabilities = SimpleNamespace(store=self.store, job_id=stage)
                tools = SimpleNamespace(engine_session=handle, capabilities=capabilities)

                owner = {'rotation_due': handle, 'resume_prompt': es, 'prepare_home': engine_session_codex}[stage]
                with patch.object(owner, stage, side_effect=RuntimeError('internal details')):
                    result = adapter.execute('codex', context['request'], tools, context=context)
                self.assertEqual(result.content, 'ok')
                self.assertEqual(len(launches), 1)
                argv, cwd, codex_home = launches[0]
                self.assertIn('--ephemeral', argv)
                self.assertIn('Standing conversation', argv[-1])
                self.assertEqual(Path(cwd).parent, root / 'turns')
                self.assertEqual(Path(codex_home), login)
                self.assertIsNone(handle.mode)
                self.assertEqual(handle.stored_id('codex'), CODEX_SESSION_ID)
                self.assertFalse(tools.engine_session_cold)
                self.assertEqual(self.events(stage), [
                    (stage, 'session_error', {'intent': handle.digest, 'engine': 'codex', 'error': 'RuntimeError'}),
                    (stage, 'cold_fallback', {'intent': handle.digest, 'engine': 'codex'}),
                ])

    def test_wakes_share_a_private_working_folder_and_rotate_with_the_full_prompt(self):
        root = Path(self.store.root)
        login = root / 'codex-login'
        login.mkdir()
        (login / 'auth.json').write_text('fixture login')
        session_id = CODEX_SESSION_ID
        fresh_id = str(uuid.uuid4())
        previous = es.EngineSession(self.store, 'row:previous', 'w0')
        previous.remember('codex', str(uuid.uuid4()), resumed=False, input_tokens=31_000)
        engine_session_codex.prepare_home(previous.home('codex') / 'codex-home', login)
        launched = []

        def runner(argv, *, cwd, **_kwargs):
            path = Path(cwd)
            self.assertEqual(path.stat().st_mode & 0o777, 0o700)
            which_id, total = ((session_id, 150_000), (session_id, 310_000), (fresh_id, 10_000))[len(launched)]
            if which_id == fresh_id:
                self.assertIsNone(es.EngineSession(self.store, 'row:replacement', 'w3').stored_id('codex'))
            launched.append((argv, path))
            stdout = '\n'.join(map(json.dumps, (
                {'type': 'thread.started', 'thread_id': which_id},
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'ok'}},
                {'type': 'turn.completed', 'usage': {'input_tokens': total}},
            )))
            return subprocess.CompletedProcess(argv, 0, stdout, '')

        adapter = BoundedExecutionAdapter(finder=lambda name: '/fixture/' + name, runner=runner,
                                          runtime_root=root / 'turns', codex_home=login)
        adapter.bridge_check = lambda: None
        context = {'instructions': '', 'conversation': [{'role': 'user', 'content': 'Standing conversation'}],
                   'request': 'Prepare the briefing'}
        for job_id, mode in (('w1', 'started'), ('w2', 'resumed'), ('w3', 'started')):
            handle = es.EngineSession(self.store, 'row:replacement', job_id)
            capabilities = SimpleNamespace(store=self.store, job_id=job_id)
            tools = SimpleNamespace(engine_session=handle, capabilities=capabilities)
            result = adapter.execute('codex', context['request'], tools, context=context)
            self.assertEqual(result.content, 'ok')
            self.assertEqual(handle.mode, mode)

        work = handle.home('codex') / 'work'
        self.assertEqual([cwd for _argv, cwd in launched], [work, work, work])
        self.assertTrue(work.is_dir())
        self.assertEqual(launched[1][0][1:5], ['exec', '-C', str(work), 'resume'])
        self.assertIn(session_id, launched[1][0])
        self.assertNotIn('Standing conversation', launched[1][0][-1])
        self.assertNotIn('resume', launched[2][0])
        self.assertNotIn(session_id, launched[2][0])
        self.assertIn('Standing conversation', launched[2][0][-1])
        self.assertEqual(launched[2][0][-1], launched[0][0][-1])
        self.assertEqual(handle.stored_id('codex'), fresh_id)
        self.assertEqual(handle.last_input_tokens('codex'), 10_000)
        self.assertEqual(self.events('w3'), [
            ('w3', 'rotated', {'intent': handle.digest, 'engine': 'codex', 'last_input_tokens': 160_000}),
            ('w3', 'started', {'intent': handle.digest, 'engine': 'codex', 'wakes': 1}),
        ])


class FallbackAdapter(BoundedExecutionAdapter):
    """``_execute_turn`` replaced by a script; ``execute``'s fallback logic is the real one."""

    def __init__(self, script):
        super().__init__()
        self.script, self.seen = list(script), []

    def _execute_turn(self, engine_id, prompt, tools, **_kw):
        handle = self._engine_session(engine_id, tools, None)
        self.seen.append(None if handle is None else handle.stored_id(engine_id))
        if handle is not None:
            handle.mode = 'resumed' if handle.stored_id(engine_id) else 'started'
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return ExecutionResult('ok', engine_id, 0, {})


class FallbackTests(Base):
    def tools(self, handle):
        return SimpleNamespace(engine_session=handle, PROFILE='trusted-local')

    def resumed_handle(self):
        handle = es.EngineSession(self.store, 'row:r1', 'w9', clock=lambda: self.now)
        handle.remember('codex', str(uuid.uuid4()), resumed=False)
        return handle

    def test_resume_failure_before_tool_calls_runs_cold_once_and_is_recorded(self):
        handle = self.resumed_handle()
        adapter = FallbackAdapter([ExecutionError('no such session', failure_class='engine-error'), 'ok'])
        tools = self.tools(handle)
        result = adapter.execute('codex', 'p', tools)
        self.assertEqual(result.content, 'ok')
        self.assertIsNotNone(adapter.seen[0])
        self.assertIsNone(adapter.seen[1])  # the second run had no session: the cold product path
        self.assertFalse(tools.engine_session_cold)
        self.assertEqual([s for _j, s, _d in self.events('w9')], ['resume_failed', 'cold_fallback'])
        self.assertIsNone(handle.stored_id('codex'))

    def test_no_fallback_after_tool_calls_or_for_limits(self):
        for error in (ExecutionError('x', failure_class='engine-error', meta={'cli_tool_calls': 2}),
                      ExecutionError('limit', failure_class='usage-limit'),
                      ExecutionError('stop', failure_class='stopped')):
            handle = self.resumed_handle()
            adapter = FallbackAdapter([error, 'ok'])
            with self.assertRaises(ExecutionError):
                adapter.execute('codex', 'p', self.tools(handle))
            self.assertEqual(len(adapter.seen), 1)  # never run twice: no duplicate effects

    def test_setting_off_is_the_old_path(self):
        adapter = FallbackAdapter([ExecutionError('x', failure_class='engine-error')])
        with self.assertRaises(ExecutionError):
            adapter.execute('codex', 'p', SimpleNamespace(PROFILE='trusted-local'))
        self.assertEqual(adapter.seen, [None])
        self.assertEqual(self.events(), [])

    def test_session_only_on_plain_trusted_local_turns(self):
        handle = self.resumed_handle()
        pick = BoundedExecutionAdapter._engine_session
        self.assertIs(pick('codex', self.tools(handle), None), handle)
        self.assertIsNone(pick('codex', self.tools(handle), [{'data': b''}]))
        self.assertIsNone(pick('grok', self.tools(handle), None))
        self.assertIsNone(pick('codex', SimpleNamespace(engine_session=handle, PROFILE='strict-isolated'), None))
        self.assertIsNone(pick('codex', SimpleNamespace(engine_session=handle, PROFILE='trusted-local',
                                                         ai_connections=True), None))
        self.assertIsNone(pick('codex', SimpleNamespace(engine_session=object(), PROFILE='trusted-local'), None))


class SteerInPlaceTests(Base):
    def steer(self, target, **over):
        args = dict(kind='prepare', goal='확인 방법 B', title=None, offer=None, recurrence=None,
                    window=(target['every_seconds'], target['until_at'], 8), check=None, job_id='w-steer', now=self.now)
        args.update(over)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            return es.steer_in_place(self.store, db, target, **args)

    def test_off_keeps_the_replacement_path(self):
        self.assertIsNone(self.steer(self.window_row()))

    def test_same_schedule_changes_the_row_and_keeps_its_standing(self):
        self.store.put(es.SETTING, True)
        row = self.window_row(accepted_by=prep.ACCEPTED_OWNER_WORK)
        changed = self.steer(row)
        self.assertEqual(changed['id'], row['id'])
        self.assertEqual(changed['goal_text'], '확인 방법 B')
        for key in ('accepted_by', 'accepted_from', 'standing_end', 'state', 'every_seconds', 'until_at'):
            self.assertEqual(changed[key], row[key], key)
        self.assertEqual([s for _j, s, _d in self.events('w-steer')], ['steered'])
        with self.store.db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM preparations').fetchone()[0], 1)

    def test_other_schedule_kind_or_check_takes_the_replacement_path(self):
        self.store.put(es.SETTING, True)
        row = self.window_row()
        self.assertIsNone(self.steer(row, window=(600, row['until_at'], 8)))
        self.assertIsNone(self.steer(row, window=(300, row['until_at'] + 3600, 8)))
        self.assertIsNone(self.steer(row, kind='reminder'))
        self.assertIsNone(self.steer(row, check={'digest': 'x'}))
        self.assertIsNone(self.steer(row, window=None))
        self.assertEqual(self.preparations.get(row['id'])['goal_text'], '확인 방법 A')


if __name__ == '__main__':
    unittest.main()
