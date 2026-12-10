"""#1806: opening an entrusted line does not mark the owner's conversation as outside content.

The receipt of ``entrusted_line`` ``open`` holds only the call's own arguments and Still's ids (#744's owner-only contract, per operation), so a fact the owner states in a later turn is saved as
current Memory by the owner's AI (C5) and the line's next run is told of the change (#1785).  Every other operation
(a listing, a read, a repeated settle) can echo what earlier runs wrote, and still marks the Work.

Evidence class: model-free, fixture transports (``test_entrusted_lines_798._LineCase``); no live model.
"""
from test_entrusted_lines_798 import _LineCase
from test_preparations import call

KEY = 'profile.trip'


class LineReceiptsAreNotOutsideContent(_LineCase):
    def save_in_owner_turn(self, value):
        self.script = [{'content': None, 'tool_calls': [call('m', 'save_memory', memory_key=KEY, content=value)]},
                       {'content': '알겠어요.'}]
        return self.receive('참, 내 상황이 바뀌었어.')

    def current(self):
        return [row['content'] for row in self.store.memories(limit=50) if row['memory_key'] == KEY]

    def candidates(self):
        with self.store.db() as db:
            return db.execute("SELECT count(*) FROM memory_candidates WHERE state='pending'").fetchone()[0]

    def test_opening_a_line_leaves_the_owners_next_save_current(self):
        self.store.save_memory(KEY, '다음 달 도쿄 3일 여행')
        _brief, work = self.open_line()
        self.assertEqual(self.store.outside_content_sources(work), [], 'the open receipt is not outside input')
        later = self.save_in_owner_turn('다음 달 오사카 3일 여행')
        self.assertEqual(self.store.outside_content_sources(later), [])
        self.assertEqual(self.current(), ['다음 달 오사카 3일 여행'])
        self.assertEqual(self.candidates(), 0)

    def test_a_line_listing_still_marks_the_work(self):
        self.open_line(schedule=False)
        self.line_call('맡긴 일 뭐 있지?', action='list')
        listed = self.jobs_by_message('맡긴 일 뭐 있지?')
        self.assertTrue(self.store.outside_content_sources(listed), 'a listing can echo what runs wrote')

    def jobs_by_message(self, text):
        with self.store.db() as db:
            return db.execute('SELECT id FROM jobs WHERE message=? ORDER BY created DESC', (text,)).fetchone()['id']

    def test_every_other_line_operation_still_marks(self):
        """Only ``open`` is host-only; a settle that repeats an earlier one echoes that run's outcome text."""
        from personal_agent import agent_runtime as runtime
        self.assertEqual(runtime.LINE_RECEIPT_OPERATIONS, frozenset({'open'}))
        store, job = self.store, self.store.enqueue('x', 'k-1806')
        for action in ('decide', 'settle', 'list', 'read', 'revise', 'learn'):
            caps = runtime.Capabilities(store, None, {}, '', job, lambda *args: None, allowed_tools=['entrusted_line'])
            caps.lines = lambda args: {'line_id': 'l', 'recorded_outcome': 'text an earlier run wrote'}
            with self.subTest(action=action):
                result = caps.execute('entrusted_line', {'action': action, 'line': 'l'})
                self.assertIs(type(result), dict)
        self.assertTrue(store.outside_content_sources(job))
