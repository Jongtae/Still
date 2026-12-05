"""#1559: a refused folder read parks the Work only when the outcome judgment names the missing grant.

#1450 (ACP, Codex): the worker tried a folder search (no folder granted), set the watch, and proposed a
settings change that waits for the owner's confirmation.  The attempt stopped for that confirmation
(``owner_needed``); its outcome judgment found the request served (``judged: reached``), yet the Work was
parked for a folder grant.  The #1453 rule holds whatever else the attempt waits for: the folder is the
owner's stop only when the judgment names its ``missing_grants`` id (or gives no verdict).

The real service, store, orchestration and bridge records (``test_optional_folder_read_1453``); the
worker turn reports itself as an ACP turn or a CLI turn, the two transports a CLI engine runs over.
"""
import json
import time

from personal_agent.agent_runtime import evidence_summary
from personal_agent.conversation_handoff import LOCAL_AUTHORITY_SKIPPED, LOCAL_FOLDER_READ
from test_optional_folder_read_1453 import ANSWER, REQUEST, OptionalFolderRead
from test_orchestrator import plan


class FolderReadBesideAnOwnerWait(OptionalFolderRead):
    #: What the worker turn's own report says about its transport.
    meta = None

    def setUp(self):
        if self.meta is None:
            self.skipTest('a transport subclass runs these')
        super().setUp()

    def folder_read_and_proposal(self, tools):
        """The refused folder read, then a call whose own record waits for the owner's decision."""
        self.folder_read(tools)
        result = {'draft_id': 'd-1559', 'category': 'current_context', 'setting': 'enabled', 'after': 'on',
                  'requires_owner_confirmation': True, 'applied': False}
        base = {'scope': 'subscription-mcp-bridge', 'call_id': 'c-settings', 'host_action': 'settings_change'}
        with self.store.db() as db:
            for status, detail in (('running', base),
                                   ('succeeded', {**base, 'evidence': evidence_summary('settings_change', result)})):
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (tools.capabilities.job_id, 'settings_change', status, json.dumps(detail), time.time()))

    def run_turn(self, verdicts, answer):
        self.engine.meta = {**self.engine.meta, **self.meta}
        self.script_gaps([plan('codex', 'Set up the weekly check.'), plan('codex', 'unused')], verdicts)
        self.engine.before = self.folder_read_and_proposal
        self.engine.answers = [answer]
        return self.run_work(REQUEST)

    def test_a_served_answer_waiting_on_another_owner_step_is_not_parked_for_the_folder(self):
        job, row = self.run_turn([(True, [])], ANSWER)
        self.assertNotEqual(row['status'], 'awaiting_connection', row['response'])
        self.assertEqual(self.local_requests(job), [])
        self.assertEqual(self.service.local_authority_requests()['requests'], [])
        self.assertIsNone(self.service.resume_index.record(LOCAL_FOLDER_READ, work_id=job))
        self.assertTrue(row['response'].startswith(ANSWER), row['response'])
        self.assertEqual(row['response'].count(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ]), 1,
                         'the served answer carries the one optional folder line')
        self.assertEqual(len(self.engine.turns), 1, 'the attempt stops for the owner, never re-delegated')
        [evaluated] = self.evaluated(job)
        self.assertEqual((evaluated['outcome'], evaluated.get('judged')), ('owner_needed', 'reached'))
        [fact] = self.grant_facts
        self.assertTrue(fact.startswith('g1 find_files: '), 'the judgment was given the typed fact')

    def test_a_shortfall_naming_the_missing_folder_parks_as_before(self):
        job, row = self.run_turn([(False, ['g1'])], '폴더 권한이 필요해요.')
        self.assert_parked(job, row)
        self.assertEqual(len(self.engine.turns), 1)

    def test_a_shortfall_for_another_reason_is_not_parked_for_the_folder(self):
        job, row = self.run_turn([(False, ['other'])], '가게 페이지를 찾지 못했어요.')
        self.assertNotEqual(row['status'], 'awaiting_connection')
        self.assertEqual(self.local_requests(job), [])
        self.assertEqual(self.service.local_authority_requests()['requests'], [])
        self.assertNotIn(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ], row['response'])

    def test_no_verdict_parks_as_before(self):
        job, row = self.run_turn([], '폴더 권한이 필요해요.')
        self.assert_parked(job, row)


class OverAcp(FolderReadBesideAnOwnerWait):
    meta = {'transport': 'acp'}


class OverCli(FolderReadBesideAnOwnerWait):
    meta = {}


class DirectRouteBesideAnOwnerWait(OptionalFolderRead):
    """The direct route reads its own run judgment (``evaluate_run``): the same rule holds."""

    def setUp(self):
        super().setUp()
        self.use_main('openai')
        transport = self.transport

        def folder_read_and_proposal(url, body, headers=None, timeout=60):
            names = [tool['name'] for tool in body.get('tools') or []]
            if 'find_files' in names and not any(item.get('type') == 'function_call_output'
                                                 for item in body.get('input') or [] if isinstance(item, dict)):
                transport.bodies.append(json.loads(json.dumps(body)))
                return {'id': 'r-folder', 'model': body['model'], 'status': 'completed', 'output': [
                    {'type': 'function_call', 'call_id': 'c-folder', 'name': 'find_files',
                     'arguments': json.dumps({'query': '헬스장'})},
                    {'type': 'function_call', 'call_id': 'c-settings', 'name': 'settings_change',
                     'arguments': json.dumps({'category': 'current_context', 'setting': 'enabled', 'value': 'on',
                                              'reason': 'weekly check'})}]}
            return type(transport).__call__(transport, url, body, headers, timeout)
        self.service.adapter.transport = folder_read_and_proposal

    def test_a_served_answer_waiting_on_another_owner_step_is_not_parked_for_the_folder(self):
        self.script([plan('openai', 'Set up the weekly check.'), plan('openai', 'unused')], goals=[True, True])
        self.transport.answers = [ANSWER]
        job, row = self.run_work(REQUEST)
        # The proposal waits for the owner (the direct route records it withheld with its draft).
        [proposal] = [event for event in self.store.task_events(job)
                      if event['tool'] == 'settings_change' and event['status'] != 'running']
        self.assertTrue(proposal['trace']['evidence']['requires_owner_confirmation'])
        self.assertEqual(self.evaluated(job)[0]['outcome'], 'owner_needed')
        self.assertNotEqual(row['status'], 'awaiting_connection', row['response'])
        self.assertEqual(self.local_requests(job), [])
        self.assertTrue(row['response'].startswith(ANSWER), row['response'])
        self.assertEqual(row['response'].count(LOCAL_AUTHORITY_SKIPPED[LOCAL_FOLDER_READ]), 1)

    def test_a_shortfall_naming_the_missing_folder_parks_as_before(self):
        self.script_gaps([plan('openai', 'Find the file.'), plan('openai', 'unused')],
                         [(False, ['g1']), (False, ['g1'])])
        self.transport.answers = ['폴더 권한이 필요해요.']
        job, row = self.run_work(REQUEST)
        self.assert_parked(job, row)
