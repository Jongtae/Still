"""#1453: a refused optional folder read does not replace a served answer with a folder-grant stop.

The real service, store and orchestration with an injected CLI engine, an injected model transport
and a scripted Judgment AI (``test_orchestrator.Harness``).  The worker's folder read runs through
Still's own tool (no folder is granted, so it returns ``needs_setup``); the one outcome judgment
decides whether the attempt served the request.  No model, browser or account calls.
"""
import json
import time

from personal_agent.agent_runtime import evidence_summary
from personal_agent.conversation_handoff import LOCAL_AUTHORITY_SKIPPED, LOCAL_FOLDER_READ, local_authority_guidance
from test_orchestrator import Harness, plan

REQUEST = '재입고 소식을 매일 오전 9시에 확인해 알려줘'
ANSWER = '매일 오전 9시에 재입고 소식을 확인해 알려드릴게요.'


class OptionalFolderRead(Harness):
    def folder_read(self, tools):
        """The worker tries a local folder search first; no folder is granted.

        Still's own tool runs; its call is recorded as the CLI's bridge records it (``mcp_bridge``).
        """
        caps = tools.capabilities
        result = caps.execute('find_files', {'query': '재입고'})
        self.assertEqual((result.get('needs_setup'), result.get('requires')), (True, LOCAL_FOLDER_READ))
        base = {'scope': 'subscription-mcp-bridge', 'call_id': 'c-folder', 'host_action': 'find_files'}
        with self.store.db() as db:
            for status, detail in (('running', base),
                                   ('succeeded', {**base, 'evidence': evidence_summary('find_files', result)})):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (caps.job_id, 'find_files', status, json.dumps(detail), time.time()))

    def local_requests(self, job):
        return [event for event in self.store.task_events(job) if event['tool'] == 'local_authority']

    def assert_parked(self, job, row):
        self.assertEqual(row['status'], 'awaiting_connection')
        [request] = self.local_requests(job)
        self.assertEqual(request['status'], 'requested')
        self.assertEqual(request['trace']['scopes'], ['folder:read'])
        self.assertEqual(len(self.service.local_authority_requests()['requests']), 1)
        self.assertIsNotNone(self.service.resume_index.record(LOCAL_FOLDER_READ, work_id=job))
        self.assertEqual(self.store.turn_provenance(job)['status'], 'setup-required')
        guidance = local_authority_guidance(LOCAL_FOLDER_READ, self.service.local_folder_request_url())
        self.assertTrue(row['response'].endswith(guidance), 'the owner is told the one next step, as before')
        self.assertNotIn(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ], row['response'])

    def assert_delivered(self, job, row, answer):
        self.assertEqual(row['status'], 'succeeded', row.get('error'))
        self.assertTrue(row['response'].startswith(answer))
        self.assertIn(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ], row['response'])
        self.assertEqual(row['response'].count(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ]), 1)
        self.assertEqual(self.local_requests(job), [])
        self.assertEqual(self.service.local_authority_requests()['requests'], [])
        self.assertIsNone(self.service.resume_index.record(LOCAL_FOLDER_READ, work_id=job))
        # The missing folder stays a fact: the read's own setup-required record.
        [read] = [event for event in self.store.task_events(job)
                  if event['tool'] == 'find_files' and event['status'] == 'succeeded']
        self.assertIn('setup-required', read['trace']['evidence']['qualifiers'])

    def evaluated(self, job):
        return [detail for _status, detail in self.events(job, 'evaluated')]


class CliRoute(OptionalFolderRead):
    def test_a_served_answer_is_delivered_without_parking(self):
        self.script([plan('codex', 'Set up the daily check.')], goals=[True])
        self.engine.before = self.folder_read
        self.engine.answers = [ANSWER]
        job, row = self.run_work(REQUEST)
        self.assert_delivered(job, row, ANSWER)
        self.assertEqual(len(self.asked_goals), 1, 'the one outcome judgment decided')
        self.assertEqual([detail['outcome'] for detail in self.evaluated(job)], ['reached'])

    def test_an_answer_the_judgment_found_short_parks_as_before(self):
        self.script([plan('codex', 'Find the file.'), plan('codex', 'unused')], goals=[False])
        self.engine.before = self.folder_read
        self.engine.answers = ['폴더 권한이 필요해요.']
        job, row = self.run_work('내 계약서 파일 찾아줘')
        self.assert_parked(job, row)
        self.assertEqual(len(self.engine.turns), 1, 'never re-delegated past the missing folder')
        [evaluated] = self.evaluated(job)
        self.assertEqual((evaluated['outcome'], evaluated['stop'], evaluated.get('judged')),
                         ('owner_needed', 'owner', 'not_reached'))

    def test_an_attempt_with_a_recorded_change_keeps_todays_rule(self):
        """#618: a change in the attempt never parks and resumes, whatever the judgment says."""
        def folder_read_and_change(tools):
            self.folder_read(tools)
            base = {'scope': 'subscription-mcp-bridge', 'call_id': 'c-click', 'host_action': 'browser_click',
                    'declared_effect': 'mutate'}
            with self.store.db() as db:
                for status in ('running', 'succeeded'):
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (tools.capabilities.job_id, 'browser_click', status, json.dumps(base), time.time()))
        for goal in (True, False):
            with self.subTest(goal=goal):
                self.engine.turns.clear()
                self.script([plan('codex', 'Do it.'), plan('codex', 'unused')], goals=[goal, goal])
                self.engine.before = folder_read_and_change
                self.engine.answers = [ANSWER]
                job, row = self.run_work(REQUEST, key=f'effect-{goal}')
                self.assertNotEqual(row['status'], 'awaiting_connection')
                self.assertEqual(self.local_requests(job), [])
                self.assertEqual(len(self.engine.turns), 1, 'never re-delegated past a change')
                self.assertNotIn(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ], row['response'])

    def test_an_unavailable_judgment_parks_as_before(self):
        self.script([plan('codex', 'Find the file.')], goals=[])
        self.engine.before = self.folder_read
        job, row = self.run_work('내 계약서 파일 찾아줘')
        self.assert_parked(job, row)
        self.assertEqual(len(self.engine.turns), 1)


class DirectRoute(OptionalFolderRead):
    def setUp(self):
        super().setUp()
        self.use_main('openai')
        self.calls = 0
        transport = self.transport

        def answer_after_a_folder_read(url, body, headers=None, timeout=60):
            names = [tool['name'] for tool in body.get('tools') or []]
            if 'find_files' in names and not any(item.get('type') == 'function_call_output'
                                                 for item in body.get('input') or [] if isinstance(item, dict)):
                transport.bodies.append(json.loads(json.dumps(body)))
                self.calls += 1
                return {'id': 'r-folder', 'model': body['model'], 'status': 'completed', 'output': [
                    {'type': 'function_call', 'call_id': 'c-folder', 'name': 'find_files',
                     'arguments': json.dumps({'query': '재입고'})}]}
            return type(transport).__call__(transport, url, body, headers, timeout)
        self.service.adapter.transport = answer_after_a_folder_read

    def test_a_served_answer_is_delivered_without_parking(self):
        self.script([plan('openai', 'Answer from the web.')], goals=[True, True])
        self.transport.answers = [ANSWER]
        job, row = self.run_work(REQUEST)
        self.assertEqual(self.calls, 1)
        self.assert_delivered(job, row, ANSWER)

    def test_an_answer_the_judgment_found_short_parks_as_before(self):
        self.script([plan('openai', 'Find the file.'), plan('openai', 'unused')], goals=[False, False])
        self.transport.answers = ['폴더 권한이 필요해요.']
        job, row = self.run_work('내 계약서 파일 찾아줘')
        self.assertEqual(self.calls, 1)
        self.assert_parked(job, row)
