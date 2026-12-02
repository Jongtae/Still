"""#1453: a refused optional folder read does not replace a served answer with a folder-grant stop.

The real service, store and orchestration with an injected CLI engine, an injected model transport
and a scripted Judgment AI (``test_orchestrator.Harness``).  The worker's folder read runs through
Still's own tool (no folder is granted, so it returns ``needs_setup``); the one outcome judgment
decides whether the attempt served the request and, when not, whether the missing folder is its gap
(a typed ``missing_grants`` id in its ``not_done``).  No model, browser or account calls.
"""
import json
import time
import unittest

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

    def script_gaps(self, plans, verdicts):
        """``verdicts``: ``(answer, not_done)`` per outcome judgment; ``not_done`` are the typed ids it names.

        Also keeps the ``missing_grants`` fact each outcome judgment was given (``self.grant_facts``).
        """
        engine = self.script(plans, goals=[answer for answer, _ in verdicts])
        judge, not_done = engine._judge, [ids for _, ids in verdicts]
        self.grant_facts = []

        def judge_with_ids(context, proposition):
            result = judge(context, proposition)
            if context.purpose == 'goal-reached':
                self.grant_facts.append(context.facts.get('missing_grants'))
                if result is not None and not_done:
                    result.not_done = list(not_done.pop(0))
            return result
        engine._judge = judge_with_ids
        return engine


class CliRoute(OptionalFolderRead):
    def test_a_served_answer_is_delivered_without_parking(self):
        self.script([plan('codex', 'Set up the daily check.')], goals=[True])
        self.engine.before = self.folder_read
        self.engine.answers = [ANSWER]
        job, row = self.run_work(REQUEST)
        self.assert_delivered(job, row, ANSWER)
        self.assertEqual(len(self.asked_goals), 1, 'the one outcome judgment decided')
        self.assertEqual([detail['outcome'] for detail in self.evaluated(job)], ['reached'])

    def test_a_shortfall_the_judgment_names_the_missing_folder_for_parks_as_before(self):
        self.script_gaps([plan('codex', 'Find the file.'), plan('codex', 'unused')], [(False, ['g1'])])
        self.engine.before = self.folder_read
        self.engine.answers = ['폴더 권한이 필요해요.']
        job, row = self.run_work('내 계약서 파일 찾아줘')
        self.assert_parked(job, row)
        self.assertEqual(len(self.engine.turns), 1, 'never re-delegated past the missing folder')
        [evaluated] = self.evaluated(job)
        self.assertEqual((evaluated['outcome'], evaluated['stop'], evaluated.get('judged')),
                         ('owner_needed', 'owner', 'not_reached'))
        [fact] = self.grant_facts
        self.assertTrue(fact.startswith('g1 find_files: '), fact)

    def test_a_shortfall_whose_judgment_gives_no_not_done_parks_as_before(self):
        """An engine that does not answer the typed question (no ``not_done``) keeps the earlier park."""
        self.script([plan('codex', 'Find the file.'), plan('codex', 'unused')], goals=[False])
        self.engine.before = self.folder_read
        self.engine.answers = ['폴더 권한이 필요해요.']
        job, row = self.run_work('내 계약서 파일 찾아줘')
        self.assert_parked(job, row)
        self.assertEqual(len(self.engine.turns), 1)

    def test_a_shortfall_for_another_reason_is_re_planned_not_parked(self):
        """The judgment's gap is not the folder: the normal re-plan follows, with no folder request."""
        self.script_gaps([plan('codex', 'Set up the check.'), plan('codex', 'Search the shop page again.')],
                         [(False, ['other']), (True, [])])
        self.engine.before = lambda tools: self.folder_read(tools) if len(self.engine.turns) == 1 else None
        self.engine.answers = ['가게 페이지를 찾지 못했어요.', ANSWER]
        job, row = self.run_work(REQUEST)
        self.assertEqual(len(self.engine.turns), 2, 're-planned through the normal path')
        self.assertEqual(row['status'], 'succeeded', row.get('error'))
        self.assertEqual(row['response'], ANSWER, 'no folder line: the second attempt read no folder')
        self.assertEqual(self.local_requests(job), [])
        self.assertEqual(self.service.local_authority_requests()['requests'], [])
        self.assertEqual([d['outcome'] for d in self.evaluated(job)], ['not_reached', 'reached'])
        self.assertTrue(self.grant_facts[0].startswith('g1 find_files: '))
        self.assertIsNone(self.grant_facts[1], 'an attempt with no refused read adds no fact')

    def test_a_shortfall_for_another_reason_with_no_re_plan_is_delivered_short(self):
        self.script_gaps([plan('codex', 'Set up the check.')], [(False, [])])
        self.engine.before = self.folder_read
        self.engine.answers = ['가게 페이지를 찾지 못했어요.']
        job, row = self.run_work(REQUEST)
        self.assertEqual(len(self.engine.turns), 1)
        self.assertNotEqual(row['status'], 'awaiting_connection')
        self.assertTrue(row['response'].startswith('가게 페이지를 찾지 못했어요.'))
        self.assertNotIn(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ], row['response'])
        self.assertEqual(self.local_requests(job), [])
        # A follow-up turn inherits no folder park: it runs as a Work of its own.
        self.script_gaps([plan('codex', 'Move it.')], [(True, [])])
        self.engine.before = None
        self.engine.answers = ['11시로 옮겼어요.']
        follow, row = self.run_work('11시로 옮겨줘')
        self.assertEqual(row['status'], 'succeeded', row.get('error'))
        self.assertEqual(self.local_requests(follow), [])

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

    def test_a_shortfall_the_judgment_names_the_missing_folder_for_parks_as_before(self):
        self.script_gaps([plan('openai', 'Find the file.'), plan('openai', 'unused')],
                         [(False, ['g1']), (False, ['g1'])])
        self.transport.answers = ['폴더 권한이 필요해요.']
        job, row = self.run_work('내 계약서 파일 찾아줘')
        self.assertEqual(self.calls, 1)
        self.assert_parked(job, row)
        self.assertTrue(self.grant_facts[0].startswith('g1 find_files: '))

    def test_a_shortfall_for_another_reason_is_not_parked(self):
        self.script_gaps([plan('openai', 'Set up the check.'), plan('openai', 'Search again.')],
                         [(False, ['other']), (False, ['other']), (True, []), (True, [])])
        self.transport.answers = ['가게 페이지를 찾지 못했어요.', ANSWER]
        job, row = self.run_work(REQUEST)
        self.assertNotEqual(row['status'], 'awaiting_connection')
        self.assertEqual(self.local_requests(job), [])
        self.assertEqual(self.service.local_authority_requests()['requests'], [])
        self.assertEqual(self.evaluated(job)[0]['outcome'], 'not_reached')
        self.assertTrue(self.grant_facts[0].startswith('g1 find_files: '), 'the judgment was given the typed fact')
        self.assertNotIn(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ], row['response'])


class TypedFacts(unittest.TestCase):
    """The fact and the gap are typed: ``needs_setup``/``requires`` in, judgment ids out, never wording."""

    def test_only_a_typed_missing_grant_is_listed(self):
        from personal_agent.agent_runtime import missing_grants
        steps = [('find_files', 'find_files', 'succeeded', {'needs_setup': True, 'requires': LOCAL_FOLDER_READ}, None),
                 ('read_file', 'read_file', 'succeeded',
                  {'evidence': {'requires': 'local-result-write', 'qualifiers': ['setup-required']}}, None),
                 ('web_search', 'web_search', 'succeeded', {'message': 'connect a folder on this Mac'}, None),
                 ('calendar_query', 'calendar_query', 'succeeded', {'needs_setup': True, 'requires': 'google-calendar'}, None),
                 ('find_files', 'find_files', 'failed', {'needs_setup': True, 'requires': LOCAL_FOLDER_READ}, 'x')]
        self.assertEqual(missing_grants(steps), [('g1', 'find_files', LOCAL_FOLDER_READ),
                                                 ('g2', 'read_file', 'local-result-write')])

    def test_only_listed_ids_count_as_the_gap(self):
        from personal_agent.agent_runtime import grant_gap
        grants = [('g1', 'find_files', LOCAL_FOLDER_READ)]
        self.assertEqual(grant_gap(grants, ['G1 ', 'other', 'e1', 'g2']), ('g1',))
        self.assertEqual(grant_gap(grants, ['other']), ())
        self.assertIsNone(grant_gap(grants, None), 'no not_done: the judgment did not say')
        self.assertEqual(grant_gap((), ['g1']), ())
