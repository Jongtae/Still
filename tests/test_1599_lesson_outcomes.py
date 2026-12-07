"""#1599: each working lesson keeps observed helpful/harmful counts from the Works whose brief carried it.

Evidence class: model-free unit tests. Real ``QuickStore`` rows, the real ``WorkingLessons`` and
``Upkeep.run_dream`` with a scripted dream answer. Counts come only from Work status, typed
correction/retry/cancel links and the recorded brief references; no model judges helpfulness.
"""
import time
import unittest

from personal_agent import owner_model as om

from test_owner_model_dream import Dream, dream


class Outcomes(Dream):
    def setUp(self):
        super().setUp()
        self.lessons = om.WorkingLessons(self.store)
        self.lessons.migrated()
        self.lessons.apply(
            [{'op': 'add', 'id': '', 'text': text, 'why': 'w', 'reason': ''} for text in ('lesson one', 'lesson two')],
            'start', None, origin=om.ORIGIN_DREAM)
        by_text = {lesson['text']: lesson['id'] for lesson in self.lessons.current()}
        self.one, self.two = by_text['lesson one'], by_text['lesson two']
        with self.store.db() as db:  # saved before every Work below
            db.execute("UPDATE memories SET created=created-1000 WHERE memory_key LIKE 'lesson.%'")

    def carrying(self, *ids, status='succeeded', link=None, reviewed=False, relation=None):
        job = self.settled('a request', status=status)
        keys = [om.LESSONS_PREFIX + ident for ident in ids]
        self.service.record_turn_provenance(job, owner_information={'profile_keys': keys})
        if link:
            follow = self.settled('follow up')
            with self.store.db() as db:
                db.execute('UPDATE jobs SET relation_kind=?,related_job_id=? WHERE id=?', (link, job, follow))
        if relation:
            with self.store.db() as db:
                db.execute('UPDATE jobs SET relation_kind=? WHERE id=?', (relation, job))
        if reviewed:
            om.enqueue_self_review(self.store, job, om.REVIEW_REACTION, 'owner reaction on the answer')
        return job

    def counts(self):
        return self.lessons.outcome_counts()


class Counting(Outcomes):
    def test_a_lesson_never_carried_has_zero_counts(self):
        self.assertEqual(self.counts(), {self.one: {'helpful': 0, 'harmful': 0}, self.two: {'helpful': 0, 'harmful': 0}})

    def test_good_and_bad_outcomes_count_only_for_the_lessons_the_brief_carried(self):
        self.carrying(self.one)
        self.carrying(self.one, link='correction')
        self.carrying(self.one, link='retry')
        self.carrying(self.one, link='cancel')
        self.carrying(self.one, status='failed')
        self.assertEqual(self.counts()[self.one], {'helpful': 1, 'harmful': 4})
        self.assertEqual(self.counts()[self.two], {'helpful': 0, 'harmful': 0}, 'a Work that did not carry it never counts')

    def test_unsettled_reviewed_and_follow_up_works_are_not_helpful(self):
        self.carrying(self.one, status='running')
        self.carrying(self.one, reviewed=True)
        self.carrying(self.one, relation='correction')
        self.assertEqual(self.counts()[self.one], {'helpful': 0, 'harmful': 0})

    def test_a_revised_lesson_starts_fresh(self):
        self.carrying(self.one, link='correction')
        with self.store.db() as db:
            db.execute("UPDATE memories SET created=? WHERE memory_key=?", (time.time() + 60, om.LESSONS_PREFIX + self.one))
        self.assertEqual(self.counts()[self.one], {'helpful': 0, 'harmful': 0})

    def test_the_brief_lists_observed_counts_beside_a_lesson_that_has_them(self):
        self.carrying(self.one)
        self.carrying(self.one, link='correction')
        block = self.lessons.block('')
        [line] = [line for line in block.splitlines() if 'lesson one' in line]
        self.assertIn('[observed outcomes: 1 helpful, 1 harmful]', line)
        [other] = [line for line in block.splitlines() if 'lesson two' in line]
        self.assertNotIn('observed outcomes', other)


class LookBack(Outcomes):
    def look_back(self, data):
        anchor = self.settled('anchor')
        self.dreams = [data]
        return self.upkeep.run_dream(self.store.job(anchor), {}, self.service._owner_model_judgments(anchor),
                                     turns=[('t1', 'tonight words', 'answer', '2026-11-04 10:00', 'done')], profile='',
                                     clock='2026-11-05 03:00', diary_date='2026-11-04', ends_after=time.time(),
                                     source_works={'t1': anchor})

    def test_the_look_back_reads_the_counts_beside_each_lesson(self):
        self.carrying(self.one)
        self.carrying(self.one, link='correction')
        self.look_back(dream())
        text = self.asked[0][0].facts['working_lessons']
        self.assertIn(f'[{self.one}] lesson one (outcomes: 1 helpful, 1 harmful)', text)
        self.assertIn(f'[{self.two}] lesson two (outcomes: 0 helpful, 0 harmful)', text)

    def test_repeated_harm_with_no_help_lets_the_look_back_remove_with_a_reason(self):
        self.carrying(self.one, link='correction')
        self.carrying(self.one, status='failed')
        removal = {'op': 'remove', 'id': self.one, 'text': '', 'why': '', 'reason': 'its Works were corrected and failed'}
        _state, _calls, _status, detail = self.look_back(dream(lessons=[removal], change='removed a harmful lesson'))
        self.assertEqual([lesson['id'] for lesson in self.lessons.current()], [self.two])
        self.assertEqual(detail['lessons_evidence']['rule'], 'outcomes')

    def test_one_harm_or_any_help_does_not_remove_without_the_usual_evidence(self):
        self.carrying(self.one, link='correction')
        self.carrying(self.two, link='correction')
        self.carrying(self.two, link='correction')
        self.carrying(self.two)
        for ident in (self.one, self.two):
            removal = {'op': 'remove', 'id': ident, 'text': '', 'why': '', 'reason': 'poor record'}
            self.look_back(dream(lessons=[removal], change='removed'))
        self.assertEqual({lesson['id'] for lesson in self.lessons.current()}, {self.one, self.two})


class Record(unittest.TestCase):
    def test_poor_record_needs_repeated_harm_and_no_help(self):
        self.assertFalse(om.lesson_outcome_poor(None))
        self.assertFalse(om.lesson_outcome_poor({'helpful': 0, 'harmful': 1}))
        self.assertFalse(om.lesson_outcome_poor({'helpful': 1, 'harmful': 5}))
        self.assertTrue(om.lesson_outcome_poor({'helpful': 0, 'harmful': 2}))


if __name__ == '__main__':
    unittest.main()
