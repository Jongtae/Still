"""#2360: a prepared answer is read by the plan, which may reply from one it names.

Evidence class: local deterministic - a temporary store, fixture decisions and workers, no model or CLI.
"""
import json
from unittest import mock

from personal_agent import preparations as prep
from personal_agent.orchestrator import PREPARED_QUESTION, plan_schema
from personal_agent.prompt_files import prompt
from test_921_reply_gate import reply
from test_orchestrator import Harness


class AnswerFromPrepared(Harness):
    ANSWER = '아이젠을 챙기세요. 그늘진 길이 얼었어요.'

    def prepared(self, answer=None, title='산행 준비'):
        """One delivered preparation, as a finished run leaves it; its ref."""
        now = self.service.preparations.clock()
        row = self.service.preparations.create(kind='prepare', goal='등산로 결빙 확인', due_at=now + 60, timezone='Asia/Seoul',
                                               recurrence=None, channel='web', created_from=None, title=title,
                                               state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_DAY_PLAN)
        job = self.store.enqueue('등산로 결빙 확인', 'prepared-run-' + row['id'])
        with self.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response='x' WHERE id=?", (job,))
            db.execute('UPDATE preparations SET state=?,prepared_result_ref=?,prepared_at=?,prepared_text=? WHERE id=?',
                       (prep.STATE_DELIVERED, job, now - 60, answer or self.ANSWER, row['id']))
        return 'prep:' + row['id']

    def planned(self, job):
        return next(json.loads(event['detail']) for event in self.events(job)
                    if event['tool'] == 'orchestrator' and event['status'] == 'planned')

    def events(self, job):
        with self.store.db() as db:
            return [dict(row) for row in db.execute('SELECT * FROM tool_events WHERE job_id=? ORDER BY id', (job,))]

    def test_the_plan_reads_the_answer_and_replies_from_the_one_it_names(self):
        ref = self.prepared()
        self.script([dict(reply(), owner_situation=True, prepared_ref=ref)])
        job, row = self.run_work('오늘 산에 아이젠 챙겨야 해?')
        self.assertEqual(row['response'], 'DIRECT')
        self.assertEqual(self.engine.turns, [], 'no worker looks the same thing up again')
        facts = self.asked_plans[0][0].facts
        self.assertIn(self.ANSWER, facts['prepared'])
        self.assertEqual(self.planned(job)['prepared_ref'], ref)
        self.assertIn(ref, self.store.turn_provenance(job)['owner_information']['prepared'],
                      'the information-use record names what the plan was sent')

    def test_a_reply_on_the_owners_situation_needs_a_prepared_answer_still_offered(self):
        """Negative: none named, or one Still did not offer, goes to a worker as before."""
        self.prepared()
        for named in ('', 'prep:made-up'):
            with self.subTest(prepared_ref=named):
                self.script([dict(reply(), owner_situation=True, prepared_ref=named)], goals=[True])
                job, row = self.run_work('오늘 산에 아이젠 챙겨야 해?', key='ask-' + named)
                self.assertEqual(row['response'], 'cli answer')
                self.assertNotIn('prepared_ref', self.planned(job))

    def test_a_named_prepared_answer_never_lets_the_plan_answer_work(self):
        """Negative: an account change, something to do or technical work still needs a worker."""
        ref = self.prepared()
        for flag in ('account_change', 'needs_doing', 'technical_work'):
            with self.subTest(flag=flag):
                self.script([dict(reply(), owner_situation=True, prepared_ref=ref, **{flag: True})], goals=[True])
                _, row = self.run_work('그 일정 취소해 줘', key='do-' + flag)
                self.assertEqual(row['response'], 'cli answer')

    def test_an_old_record_does_not_discard_a_prepared_reply_but_a_new_fact_about_the_owner_does(self):
        """A live run threw a ready answer away for one old diary row that shared a word (#921's gate)."""
        from personal_agent.agent_runtime import MEMORY_OWNER
        ref = self.prepared()
        plan = dict(reply('needle'), owner_situation=True, prepared_ref=ref)
        self.store.save_memory('diary.2000-01-01', 'needle\nAn old record.', owner_id=MEMORY_OWNER)
        self.script([plan])
        _, row = self.run_work('오늘 산에 아이젠 챙겨야 해?', key='old-record')
        self.assertEqual(row['response'], 'DIRECT')
        prepare = self.service._prepare_worker_turn

        def prepared(run):
            result = prepare(run)
            self.store.save_memory('profile.control', 'needle owner fact', owner_id=MEMORY_OWNER)
            return result
        self.script([plan], goals=[True])
        with mock.patch.object(self.service, '_prepare_worker_turn', side_effect=prepared):
            _, row = self.run_work('오늘 산에 아이젠 챙겨야 해?', key='new-fact')
        self.assertEqual(row['response'], 'cli answer')

    def test_the_outcome_judgment_sees_the_prepared_answer(self):
        self.prepared()
        self.script([dict(reply(), reply='', owner_situation=True, prepared_ref='')], goals=[True])
        self.run_work('오늘 산에 아이젠 챙겨야 해?')
        self.assertIn(self.ANSWER, self.asked_goals[0].facts['owner_context'])

    def test_a_plan_with_nothing_prepared_asks_exactly_as_before(self):
        self.script([reply()])
        self.run_work('request')
        self.assertNotIn('prepared', self.asked_plans[0][0].facts)
        worker = [{'id': 'codex'}]
        self.assertNotIn('prepared_ref', plan_schema(worker)['properties'])
        self.assertEqual(plan_schema(worker, prepared=('prep:a',))['properties']['prepared_ref']['enum'], ['', 'prep:a'])
        self.assertIn(prompt('planner_prepared'), PREPARED_QUESTION)


class SectionTests(Harness):
    def rows(self, *sizes):
        return [{'id': f'p{i}', 'goal_text': '목표', 'timezone': 'Asia/Seoul', 'recurrence': None, 'prepared_at': 1000.0,
                 'status': 'succeeded', 'response': '가' * size} for i, size in enumerate(sizes)]

    def refs(self, *sizes):
        text = prep.render_prepared(self.rows(*sizes), 2000.0)
        return [item['ref'] for item in json.loads(text.split('\n')[-1])['items']]

    def test_several_whole_answers_fit_and_one_too_long_does_not_push_out_the_rest(self):
        self.assertEqual(self.refs(700, 700, 700), ['prep:p0', 'prep:p1', 'prep:p2'])
        self.assertEqual(self.refs(1300, 1300, 1300, 100), ['prep:p0', 'prep:p3'])

    def test_the_section_does_not_change_with_the_clock(self):
        rows = self.rows(100)
        self.assertEqual(prep.render_prepared(rows, 2000.0), prep.render_prepared(rows, 2090.0))

    def test_an_item_names_the_dates_its_today_and_tomorrow_meant(self):
        """Live model runs read a prepared "tomorrow 17:00" as today's deadline."""
        rows = self.rows(10)
        rows[0]['prepared_at'] = 1798668120.0  # 2026-12-31 07:02 in Seoul
        text = prep.render_prepared(rows, rows[0]['prepared_at'] + 3600)
        [item] = json.loads(text.split('\n')[-1])['items']
        self.assertEqual(item['its_days'], {'today': '2026-12-31 Thu', 'tomorrow': '2027-01-01 Fri'})
