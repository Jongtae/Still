"""#1667 (#1619 O5): a run of a line's row is judged against the task the owner gave the line.

Model-free, as ``test_entrusted_lines_798``: scripted model, fixture decision engine, fake clock; the real
store, service and orchestration run unchanged.  It reads the request the Work's orchestration judges against.
The fact is behind the ``LINE_TASK_JUDGMENT`` live switch (#1619 R1a): off by default, ``on``, or
``alternate`` (on for even KST dates of the preparations clock).
"""
import os
from datetime import datetime
from unittest.mock import patch

from personal_agent import preparations_service as ps
from personal_agent.messages import msg

from test_entrusted_lines_798 import TASK, _LineCase

SWITCH = ps.LINE_TASK_JUDGMENT


def at_kst(day):
    return datetime(2026, 12, day, 10, 0, tzinfo=ps.LINE_TASK_JUDGMENT_ZONE).timestamp()


class LineRunJudgedTaskTests(_LineCase):
    def line_run(self):
        brief, _work = self.open_line()
        [row] = self.work_rows(brief['line_id'])
        self.run_line(row)
        [run] = self.runs(row['id'])
        return self.store.job(run['id'])

    def test_a_line_runs_judgment_reads_the_lines_task_when_switched_on(self):
        run = self.line_run()
        with patch.dict(os.environ, {SWITCH: 'on'}):
            planned = self.service.work_orchestration(run, run['message'], [], {}, None)
            # The judgment reads the run's record and then the line's task.
            self.assertTrue(planned.request.endswith(
                self.service.preparation_run_fact(run) + '\n' + msg('lines.judged_task', task=TASK)))
            self.assertEqual(self.service.preparations_service.line_task_fact(run), msg('lines.judged_task', task=TASK))

    def test_off_by_default_leaves_the_judged_request_unchanged(self):
        run = self.line_run()
        environ = {k: v for k, v in os.environ.items() if k != SWITCH}
        for value in (None, 'off', 'unknown'):
            with self.subTest(value=value), patch.dict(os.environ, environ if value is None else {**environ, SWITCH: value},
                                                       clear=True):
                self.assertEqual(self.service.preparations_service.line_task_fact(run), '')
                planned = self.service.work_orchestration(run, run['message'], [], {}, None)
                self.assertTrue(planned.request.endswith(self.service.preparation_run_fact(run)))
                self.assertNotIn(msg('lines.judged_task', task=TASK), planned.request)

    def test_alternate_follows_the_kst_date_of_the_preparations_clock(self):
        run = self.line_run()
        preparations = self.service.preparations
        with patch.dict(os.environ, {SWITCH: 'alternate'}):
            for day, on in ((8, True), (9, False), (10, True), (31, False)):
                with self.subTest(day=day), patch.object(preparations, 'clock', lambda day=day: at_kst(day)):
                    expected = msg('lines.judged_task', task=TASK) if on else ''
                    self.assertEqual(self.service.preparations_service.line_task_fact(run), expected)
        # 23:30 UTC on the 8th is the 9th in KST: the KST date decides, not UTC.
        late = datetime(2026, 12, 8, 23, 30, tzinfo=ps.timezone.utc).timestamp()
        self.assertFalse(ps.line_task_judgment_on(late, {SWITCH: 'alternate'}))
        self.assertTrue(ps.line_task_judgment_on(late, {SWITCH: ' ON '}))
        self.assertFalse(ps.line_task_judgment_on(late, {}))

    def test_a_row_outside_a_line_and_an_owner_work_carry_no_line_task(self):
        brief, work = self.open_line()
        with patch.dict(os.environ, {SWITCH: 'on'}):
            # The owner's own Work that opened the line is no preparation run.
            self.assertEqual(self.service.preparations_service.line_task_fact(self.store.job(work)), '')
            self.assertEqual(self.service.preparations_service.line_task_fact(
                {'id': 'x', 'request_key': 'preparation:missing:1'}), '')
