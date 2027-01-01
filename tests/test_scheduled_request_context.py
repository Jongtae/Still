"""Model-free regression: a saved task parameter must not become an owner statement.

Exercise real SQLite -> transcript projection -> API/CLI envelopes and the
related-exchange path. This verifies attribution, not a live model's judgment.
"""
import json
from datetime import datetime, timezone
from unittest import mock

from personal_agent import preparations as prep
from personal_agent.agent_runtime import PREVIOUS_REPORT_BYTES, render_turn_prompt, turn_context
from personal_agent.conversation_projection import context_message, earlier_turn_line
from test_preparations import _Case


class ScheduledRequestContext(_Case):
    GOAL = '이번 초안은 600자로 작성한다'
    CORRECTION = '다음 초안은 분량도 목적에 맞게 알아서 판단해 줘'

    def saved_run(self):
        row = self.scheduled(goal=self.GOAL)
        self.now += 120
        self.assertTrue(self.tick())
        self.assertTrue(self.service.run_one())
        [job] = self.runs(row['id'])
        return row, job

    def test_a_saved_parameter_is_context_instead_of_an_owner_instruction(self):
        row, job = self.saved_run()
        stored = next(m for m in self.store.history() if m['job_id'] == job['id'] and m['role'] == 'user')
        self.assertEqual(stored['content'], self.GOAL, 'original evidence stays unchanged')
        projected = context_message(stored)
        self.assertEqual(projected['role'], 'assistant', 'a generated goal is not the owner speaking')
        _label, source_json, goal = projected['content'].split('\n', 2)
        source = json.loads(source_json)
        self.assertEqual(source['kind'], 'scheduled_request')
        self.assertEqual(source['preparation_ref'], 'prep:' + row['id'])
        self.assertEqual(source['work_id'], job['id'])
        self.assertEqual(goal, self.GOAL)
        self.assertEqual(source['run_at'], datetime.fromtimestamp(stored['created'], timezone.utc).isoformat())
        for route in ('api', 'cli'):
            with self.subTest(route=route):
                context = turn_context([projected, {'role': 'user', 'content': self.CORRECTION}], route)
                self.assertEqual(context['request'], self.CORRECTION)
                self.assertEqual(context['conversation'][0]['role'], 'assistant')
                self.assertIn(job['id'], render_turn_prompt(context))
                judgment_line = earlier_turn_line(stored, context['conversation'][0])
                self.assertTrue(judgment_line.startswith('[assistant,'))

    def test_a_run_is_shown_the_report_it_continues_from_whatever_else_is_sent(self):
        """#2339: the run is told to continue from its previous report and is judged against it, so both read it."""
        report = {'role': 'assistant', 'content': '지난 보고: 총평가액 217,040원'}
        older = {'role': 'user', 'content': '처음 부탁한 말'}
        request = {'role': 'user', 'content': '라' * 12_000}
        full = {'profile': '가' * 7_000, 'current_context': '나' * 5_000, 'skills': 's' * 8_000}
        for route in ('cli', 'api'):
            with self.subTest(route=route):
                self.assertEqual(turn_context([older, report, request], route, previous_report=True, **full)['conversation'], [report])
                self.assertEqual(turn_context([older, report, request], route, **full)['conversation'], [],
                                 'a turn that is no previous report still gives way')
        long = {'role': 'assistant', 'content': '보고의 첫 줄. ' + '바' * 3_900}
        [shown] = turn_context([older, long, request], 'cli', previous_report=True, **full)['conversation']
        self.assertTrue(shown['content'].startswith('보고의 첫 줄.') and shown['content'].endswith(' [...]'))
        self.assertLessEqual(len(shown['content'].encode()) + 16, PREVIOUS_REPORT_BYTES)

    def test_the_second_run_of_a_row_reads_the_first_report_on_its_route(self):
        row = self.scheduled(goal=self.GOAL, recurrence='daily')
        self.now += 120
        self.assertTrue(self.tick())
        self.assertTrue(self.service.run_one())
        [first] = self.runs(row['id'])
        with self.store.db() as db:
            db.execute("UPDATE jobs SET delivery='sent',response='첫 회차 보고예요.' WHERE id=?", (first['id'],))
        self.store.mark_outside_content(first['id'], {'category': 'outside-content', 'operation': 'public_page_read'})
        self.tick()
        self.now += 86400
        self.assertTrue(self.tick())
        second = next(job for job in self.runs(row['id']) if job['id'] != first['id'])
        self.assertTrue(self.service.preparation_history(self.store.job(second['id']))[-2]['previous_report'])
        self.model_calls.clear()
        with mock.patch('personal_agent.agent_runtime.CONTEXT_BUDGET_BYTES', 1):
            self.assertTrue(self.service.run_one())
        sent = json.dumps(self.model_calls[0]['messages'], ensure_ascii=False)
        self.assertIn('첫 회차 보고예요.', sent)
        self.assertIn(first['id'], [source.get('source_work_id') for source in self.store.outside_content_sources(second['id'])])

    def test_later_api_worker_receives_the_parameter_only_as_attributed_context(self):
        row, job = self.saved_run()
        self.model_calls.clear()
        self.receive(self.CORRECTION)
        sent = self.model_calls[0]['messages']
        historical = [m for m in sent[1:] if self.GOAL in m.get('content', '')]
        self.assertTrue(historical)
        self.assertTrue(all(m['role'] == 'assistant' for m in historical))
        self.assertIn('prep:' + row['id'], json.dumps(historical))
        self.assertEqual(sent[-1], {'role': 'user', 'content': self.CORRECTION})
        # The source remains a scheduled Work, not relabelled as owner-typed in storage.
        self.assertFalse(self.store.job(job['id'])['owner_typed'])

    def test_related_exchange_does_not_call_the_generated_goal_an_owner_statement(self):
        row, job = self.saved_run()
        current = self.store.enqueue(self.CORRECTION, 'correction', owner_typed=True)
        self.store.link_work_relation(current, job['id'], 'correction')
        continued = self.service.continued_exchange(self.store.job(current))
        self.assertFalse(continued.startswith('[owner]'))
        self.assertIn('prep:' + row['id'], continued)
        self.assertIn(self.GOAL, continued)

    def test_a_follow_up_sees_the_sign_in_the_earlier_work_asked_for(self):
        """#815 (live 2026-11-13): a login prompt is a Still notice, not a message, so a question about it
        found nothing and the reply named another site.  The linked exchange carries it."""
        row, job = self.saved_run()
        current = self.store.enqueue('그 로그인은 왜 필요했어?', 'reference', owner_typed=True)
        self.store.link_work_relation(current, job['id'], 'reference')
        self.assertNotIn('[Still]', self.service.continued_exchange(self.store.job(current)))
        evidence = {'evidence': {'state': 'login_required', 'url': 'https://news.example.test/article?id=7',
                                 'requires': 'browser-login'}}
        with self.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], 'browser_open', 'succeeded', json.dumps(evidence), self.now))
        self.assertNotIn('[Still]', self.service.continued_exchange(self.store.job(current)),
                         'a sign-in page the owner was never asked about is not a prompt')
        with self.store.db() as db:
            db.execute("INSERT INTO telegram_notifications(id,job_id,chat_id,generation,kind,state,created,sent_at) "
                       "VALUES ('n1',?,'1','g','browser_login_needed','browser_login_expired',?,?)",
                       (job['id'], self.now, self.now))
        continued = self.service.continued_exchange(self.store.job(current))
        self.assertTrue(continued.endswith('[Still] During that exchange Still asked the owner to sign in at: '
                                           'news.example.test'))
        self.assertNotIn('article', continued.split('[Still]')[1], 'the host only, never the page path')

    def test_current_scheduled_work_still_executes_its_exact_accepted_goal(self):
        row, job = self.saved_run()
        sent = self.model_calls[0]['messages']
        # #671: the exact goal, then the run fact.
        self.assertEqual(sent[-1], {'role': 'user', 'content': self.GOAL + '\n\n' + self.service.preparation_run_fact(job)})
        self.assertEqual(self.store.job(job['id'])['message'], self.GOAL)

    def test_a_real_owner_statement_or_an_unknown_source_is_not_reclassified(self):
        for source in ({'request_key': 'owner:1', 'owner_typed': 1}, {},
                       {'request_key': 'preparation:'}):
            with self.subTest(source=source):
                message = context_message({'role': 'user', 'content': self.GOAL, **source})
                self.assertEqual(message, {'role': 'user', 'content': self.GOAL})

    def test_attribution_keeps_literal_redaction_and_unknown_time(self):
        secret = 'synthetic-quote"slash\\value-123'
        self.store.secret('model_key', secret)
        row = {'role': 'user', 'content': self.GOAL + ' ' + secret,
               'request_key': prep.request_key('example', self.now) + '/loc:continuation'}
        projected = context_message(row)
        source = json.loads(projected['content'].split('\n', 2)[1])
        self.assertEqual(source['preparation_ref'], 'prep:example')
        self.assertIsNone(source['run_at'], 'unknown source time is never replaced by now')
        safe = self.service._redact_known_secrets(projected['content'])
        self.assertNotIn(secret, safe)
        self.assertNotIn('synthetic-quote', safe, 'escaping must not bypass literal secret removal')
