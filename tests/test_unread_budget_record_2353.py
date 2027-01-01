"""#2353: one failed read of a Work's budget record does not cost the Work its outcome judgment.

Before, any error while reading the record ended the run's allowance without a word, so right work was recorded as
partly done.

Evidence class: model-free; the real store, ledger, budget and Work executor with a scripted engine and judgment.
"""
import logging
import sqlite3
from unittest import mock

import pytest

from personal_agent.agent_runtime import WorkBudget, WorkLedger
from personal_agent.decision import BinaryDecision, OUTCOME_DECIDED, fixture_confidence
from personal_agent.quickstart_store import QuickStore
from test_orchestrator import GoalDecidesOutcome, Harness, plan


def failing(store, times, key=None):
    """The store's own ``config`` read, failing ``times`` times for the budget record."""
    real, left = store.config, [times]

    def config(name, default=None, *, db=None):
        if str(name).startswith('work_budget:') and left[0] > 0 and armed[0]:
            left[0] -= 1
            raise sqlite3.OperationalError('disk I/O error')
        return real(name, default, db=db)
    armed = [key is None]
    return mock.patch.object(store, 'config', config), armed, left


@pytest.fixture
def ledger(tmp_path):
    store = QuickStore(tmp_path / 'state')
    work = store.enqueue('compare offers', 'w1')
    return store, WorkLedger(store, work)


def test_one_failed_read_is_told_and_read_again(ledger, caplog):
    store, record = ledger
    for ask, fine in ((record.lapse, lambda value: value is None), (record.remaining, lambda value: value > 0),
                      (WorkBudget(ledger=record).interrupted, lambda value: value is None)):
        caplog.clear()
        patched, _armed, left = failing(store, 1)
        with patched, caplog.at_level(logging.WARNING, 'personal_agent.service'):
            assert fine(ask()) and left == [0]
        [line] = [row.getMessage() for row in caplog.records]
        assert record.job_id in line and 'OperationalError' in line and 'reading it again' in line


def test_a_record_that_stays_unreadable_still_refuses(ledger, caplog):
    store, record = ledger
    patched, _armed, left = failing(store, 99)
    with patched, caplog.at_level(logging.WARNING, 'personal_agent.service'):
        assert record.lapse() == 'unavailable' and record.remaining() == 0
        assert WorkBudget(ledger=record).interrupted() == 'budget_unavailable'
    assert 99 - left[0] == 6, 'two reads each, never more'


def test_a_corrupt_or_superseded_record_is_not_read_twice(ledger, caplog):
    store, record = ledger
    good = store.config(record.key)
    for value, lapse in (({'turns': -1}, 'unavailable'), ({**good, 'epoch': good['epoch'] + 1}, 'superseded')):
        store.put(record.key, value)
        with mock.patch.object(WorkLedger, '_validate', side_effect=WorkLedger._validate) as reads:
            assert record.lapse() == lapse and reads.call_count == 1
    assert not caplog.records


def test_a_read_inside_a_transaction_is_not_repeated(ledger):
    store, record = ledger
    patched, _armed, left = failing(store, 1)
    with patched, store.db() as db:
        assert record.lapse(db=db) == 'unavailable' and left == [0]


class ClosingJudgment(Harness):
    """The case that failed in CI: a read fails just before the one judgment that ends the Work."""

    NOTE = 'The example draft could not be saved.'

    def finish(self, failures):
        def work(tools):
            GoalDecidesOutcome.step(tools, 'browser_read', 'succeeded', evidence={})
            GoalDecidesOutcome.step(tools, 'browser_type', 'failed', code='tool_failed', effect='none')
            armed[0] = True   # the worker is done; what is read next is read for the judgment
        self.engine.before = work
        self.engine.answers = ['Please send the example value.']
        engine, asked = self.script([plan('codex', 'Answer.')]), []

        def judge(context, _proposition):
            if context.purpose != 'goal-reached':
                return None
            asked.append(context)
            return BinaryDecision(OUTCOME_DECIDED, True, fixture_confidence(), note=self.NOTE)
        engine._judge = judge
        patched, armed, left = failing(self.store, failures, key='after the worker')
        with patched, mock.patch.object(self.service, 'step_approval_pending', return_value=True):
            job, row = self.run_work('Compare example drafts.')
        self.assertLess(left[0], failures, 'the record was read after the worker')
        return row, asked, self.events(job, 'evaluated')[-1][1]

    def test_one_failed_read_keeps_the_judgment(self):
        row, asked, event = self.finish(1)
        self.assertEqual((len(asked), row['owner_note']), (1, self.NOTE))
        self.assertNotIn('judgment_refused', event)

    def test_a_judgment_that_was_not_asked_says_why(self):
        _row, asked, event = self.finish(99)
        self.assertEqual((len(asked), event['judgment_refused']), (0, 'budget_unavailable'))
