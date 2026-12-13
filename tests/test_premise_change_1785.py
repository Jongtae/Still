"""#1785: a fact that work was set up with changes; the work's next run is told once, and nothing else changes.

Evidence class: model-free. A temporary store, a fake clock and a scripted model (``test_preparations._Case``);
the runs' input is read from ``preparation_history``, the request a run's worker receives.
"""
import json

from personal_agent import premise_changes
from personal_agent import preparations as prep
from personal_agent.messages import msg

from test_preparations import SECRET, _Case

KEY = 'profile.trip'
LEAD = msg('preparations.premise_changed_lead')


class PremiseChangeTests(_Case):
    def work(self, keys, text='맡아 줘'):
        """An owner Work whose brief carried the Memory ``keys``, as its provenance records."""
        self.message_id += 1
        job = self.store.enqueue(text, f'web-{self.message_id}', owner_typed=True)
        self.store.put_turn_provenance(job, {'owner_information': {'profile_keys': list(keys)}})
        return job

    def row(self, work, goal, line_id=None):
        return self.service.preparations.create(
            kind='prepare', goal=goal, due_at=self.now + 60, timezone='Asia/Seoul', recurrence='daily', channel='web',
            created_from=work, state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_REQUEST, line_id=line_id)

    def run_input(self, row, status='succeeded'):
        """The worker request of ``row``'s next run, which then ends with ``status``."""
        self.now += 60
        job = self.store.enqueue(row['goal_text'], prep.request_key(row['id'], self.now))
        content = self.service.preparation_history(self.store.job(job))[-1]['content']
        with self.store.db() as db:
            db.execute('UPDATE jobs SET status=? WHERE id=?', (status, job))
        return content

    def test_exactly_the_dependent_row_is_told_once_with_old_new_and_when(self):
        self.store.save_memory(KEY, '다음 달 도쿄 3일 여행')
        dependent = self.row(self.work([KEY, 'profile.home']), '여행 준비물 정리')
        unrelated = self.row(self.work(['profile.home']), '관심 목록 정리')
        never = self.row(self.work([]), '읽을거리 정리')
        changed = self.store.save_memory(KEY, '다음 달 오사카 3일 여행')

        first = self.run_input(dependent)
        self.assertIn(LEAD, first)
        self.assertIn(msg('preparations.premise_changed_item', key=KEY, old='다음 달 도쿄 3일 여행',
                          new='다음 달 오사카 3일 여행',
                          learned=prep.local_text(changed['created'], 'Asia/Seoul')), first)
        self.assertNotIn(LEAD, self.run_input(dependent))
        self.assertNotIn(LEAD, self.run_input(unrelated))
        self.assertNotIn(LEAD, self.run_input(never))

    def test_only_the_facts_the_request_matched_are_premises_not_the_padding(self):
        """#1876: a brief also carries newest-first rows that pad it to its budget; they are no premise."""
        self.store.save_memory(KEY, '도쿄')
        self.store.save_memory('profile.coffee', '라떼')
        self.message_id += 1
        work = self.store.enqueue('맡아 줘', f'web-{self.message_id}', owner_typed=True)
        self.store.put_turn_provenance(work, {'owner_information': {
            'profile_keys': [KEY, 'profile.coffee'], 'profile_matched': [KEY]}})
        dependent = self.row(work, '여행 준비')
        padded = self.row(self.work([KEY, 'profile.coffee']), '오래된 기록의 준비')  # a record from before #1876
        self.store.save_memory('profile.coffee', '아메리카노')
        self.assertNotIn(LEAD, self.run_input(dependent))
        self.assertIn(LEAD, self.run_input(padded))
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(dependent))

    def test_the_turn_record_lists_the_matched_profile_rows(self):
        from personal_agent import information_use
        items = [{'kind': 'profile', 'matched': True, 'line': f'{KEY}: 도쿄 (saved 2026-12-01)'},
                 {'kind': 'profile', 'matched': False, 'line': 'profile.coffee: 라떼 (saved 2026-12-13)'},
                 {'kind': 'record', 'matched': True, 'line': 'diary.2026-12-01: 기록'}]
        refs = information_use.section_references(f'{KEY}: 도쿄 (saved 2026-12-01)\nprofile.coffee: 라떼 (saved 2026-12-13)',
                                                  profile_items=items)
        self.assertEqual(refs['profile_matched'], [KEY])
        self.assertEqual(refs['profile_keys'], [KEY, 'profile.coffee'])
        self.assertNotIn('profile_matched', information_use.section_references('profile.coffee: 라떼'))
        self.assertEqual(information_use.merge_references(refs, {'profile_matched': ['profile.home']})['profile_matched'],
                         [KEY, 'profile.home'])

    def test_an_undo_before_the_run_drops_the_note(self):
        self.store.save_memory(KEY, '도쿄')
        dependent = self.row(self.work([KEY]), '여행 준비')
        changed = self.store.save_memory(KEY, '오사카')
        self.store.retract_memory('local-owner', changed['id'], changed['content_digest'])
        self.assertNotIn(LEAD, self.run_input(dependent))

    def test_a_restated_same_value_and_a_lesson_change_are_not_changes(self):
        self.store.save_memory(KEY, '도쿄')
        self.store.save_memory('lesson.reports', '짧게 쓰기')
        dependent = self.row(self.work([KEY, 'lesson.reports']), '여행 준비')
        self.store.save_memory(KEY, '도쿄')
        self.store.save_memory('lesson.reports', '표로 쓰기')
        self.assertNotIn(LEAD, self.run_input(dependent))

    def test_an_ended_fact_says_no_value_holds_and_a_deleted_one_is_never_shown(self):
        first = self.store.save_memory(KEY, '도쿄')
        self.store.save_memory('profile.budget', '50만 원')
        dependent = self.row(self.work([KEY, 'profile.budget']), '여행 준비')
        self.store.save_memory('profile.plans', '여행 취소', invalidates=[(first['id'], '여행 취소')])
        with self.store.db() as db:
            db.execute("DELETE FROM memories WHERE memory_key='profile.budget'")
        text = self.run_input(dependent)
        ended = self.store.memory(first['id'], current_only=False)
        self.assertIn(msg('preparations.premise_changed_item', key=KEY, old='도쿄', new=msg('preparations.premise_no_value'),
                          learned=prep.local_text(ended['invalidated_at'], 'Asia/Seoul')), text)
        self.assertNotIn('50만 원', text)

    def test_a_line_is_one_scope_its_other_rows_are_told_and_only_once(self):
        self.store.save_memory(KEY, '도쿄')
        opener = self.work([KEY])
        line = self.service.lines.open(opener, task='여행 준비를 맡아 하기', report_promise='정리해 알려 드려요')
        carried = self.row(opener, '여행 준비 점검', line_id=line['line_id'])
        later = self.row(self.work([]), '여행 짐 목록 확인', line_id=line['line_id'])
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(later))
        self.assertNotIn(LEAD, self.run_input(carried))

    def test_a_change_never_alters_the_row_its_schedule_root_or_payment_state(self):
        self.store.save_memory(KEY, '도쿄')
        dependent = self.row(self.work([KEY]), '여행 준비')
        before = self.service.preparations.get(dependent['id'])
        with self.store.db() as db:
            roots = [dict(item) for item in db.execute('SELECT * FROM owner_roots')]
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(dependent))
        self.assertEqual(self.service.preparations.get(dependent['id']), before)
        with self.store.db() as db:
            self.assertEqual([dict(item) for item in db.execute('SELECT * FROM owner_roots')], roots)
            tools = {item['tool'] for item in db.execute('SELECT DISTINCT tool FROM tool_events')}
        self.assertLessEqual(tools - {'preparation_lineage'}, {premise_changes.EVENT})

    def test_a_forgotten_value_is_never_shown_the_key_is_named_as_no_longer_kept(self):
        """#1797: forget keeps the row and its content; the note names the key and never shows that value."""
        from personal_agent.owner_forget import OwnerForget
        old = self.store.save_memory(KEY, '잊어 줄 도쿄 일정')
        ended = self.row(self.work([KEY]), '여행 준비')
        OwnerForget(self.store).forget('local-owner', 'memory:' + old['id'])
        text = self.run_input(ended)
        self.assertNotIn('잊어 줄 도쿄 일정', text)
        self.assertIn(LEAD, text)
        self.assertIn(KEY, text)
        self.assertIn(msg('preparations.premise_value_forgotten'), text)

        replaced = self.store.save_memory(KEY, '잊어 줄 오사카 일정')
        moved = self.row(self.work([KEY]), '여행 짐 정리')
        OwnerForget(self.store).forget('local-owner', 'memory:' + replaced['id'])
        self.store.save_memory(KEY, '교토')
        text = self.run_input(moved)
        self.assertNotIn('잊어 줄 오사카 일정', text)
        self.assertIn('교토', text)

    def test_a_stored_secret_in_the_old_value_is_not_shown(self):
        self.store.save_memory(KEY, f'예약 코드 {SECRET}')
        dependent = self.row(self.work([KEY]), '여행 준비')
        self.store.save_memory(KEY, '오사카')
        text = self.run_input(dependent)
        self.assertIn(LEAD, text)
        self.assertNotIn(SECRET, text)

    def test_the_link_keeps_ids_only_and_survives_provenance_pruning(self):
        self.store.save_memory(KEY, '도쿄 비밀 아님')
        work = self.work([KEY])
        dependent = self.row(work, '여행 준비')
        with self.store.db() as db:
            db.execute('DELETE FROM turn_provenance')
            [detail] = [item['detail'] for item in db.execute('SELECT detail FROM tool_events WHERE tool=?',
                                                               (premise_changes.EVENT,))]
        self.assertNotIn('도쿄', detail)
        self.assertEqual(set(json.loads(detail)['evidence']['premises']), {KEY})
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(dependent))

    def test_a_run_that_did_not_deliver_does_not_use_up_the_note(self):
        self.store.save_memory(KEY, '도쿄')
        dependent = self.row(self.work([KEY]), '여행 준비')
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(dependent, status='failed'))
        self.assertIn(LEAD, self.run_input(dependent, status='cancelled'))
        self.assertIn(LEAD, self.run_input(dependent))
        self.assertNotIn(LEAD, self.run_input(dependent))

    def test_a_secret_past_the_clip_is_redacted_before_the_cut(self):
        self.store.save_memory(KEY, '가' * 190 + ' ' + SECRET)
        dependent = self.row(self.work([KEY]), '여행 준비')
        self.store.save_memory(KEY, '오사카')
        text = self.run_input(dependent)
        self.assertIn(LEAD, text)
        self.assertNotIn(SECRET[:8], text)

    def test_a_deleted_finished_row_keeps_the_line_told_once(self):
        self.store.save_memory(KEY, '도쿄')
        opener = self.work([KEY])
        line = self.service.lines.open(opener, task='여행 준비를 맡아 하기', report_promise='정리해 알려 드려요')
        first = self.row(opener, '여행 준비 점검', line_id=line['line_id'])
        self.store.save_memory(KEY, '오사카')
        self.assertIn(LEAD, self.run_input(first))
        with self.store.db() as db:
            db.execute('UPDATE preparations SET state=? WHERE id=?', (prep.STATE_DELIVERED, first['id']))
        self.service.preparations.delete(first['id'], finished_only=True)
        self.assertIsNone(self.service.preparations.get(first['id']))
        later = self.row(self.work([]), '여행 짐 목록 확인', line_id=line['line_id'])
        self.assertNotIn(LEAD, self.run_input(later))
        self.store.save_memory(KEY, '교토')
        self.assertIn('교토', self.run_input(later))
