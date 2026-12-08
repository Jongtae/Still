"""#1667 (#1619 O5): a run of a line's row is judged against the task the owner gave the line.

Model-free, as ``test_entrusted_lines_798``: scripted model, fixture decision engine, fake clock; the real
store, service and orchestration run unchanged.  It reads the request the Work's orchestration judges against.
"""
from personal_agent.messages import msg

from test_entrusted_lines_798 import TASK, _LineCase


class LineRunJudgedTaskTests(_LineCase):
    def test_a_line_runs_judgment_reads_the_lines_task(self):
        brief, _work = self.open_line()
        [row] = self.work_rows(brief['line_id'])
        self.run_line(row)
        [run] = self.runs(row['id'])
        run = self.store.job(run['id'])
        planned = self.service.work_orchestration(run, run['message'], [], {}, None)
        # The judgment reads the run's record and then the line's task.
        self.assertTrue(planned.request.endswith(
            self.service.preparation_run_fact(run) + '\n' + msg('lines.judged_task', task=TASK)))
        self.assertEqual(self.service.preparations_service.line_task_fact(run), msg('lines.judged_task', task=TASK))

    def test_a_row_outside_a_line_and_an_owner_work_carry_no_line_task(self):
        brief, work = self.open_line()
        # The owner's own Work that opened the line is no preparation run.
        self.assertEqual(self.service.preparations_service.line_task_fact(self.store.job(work)), '')
        self.assertEqual(self.service.preparations_service.line_task_fact(
            {'id': 'x', 'request_key': 'preparation:missing:1'}), '')
