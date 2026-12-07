"""#1592: a wait_due may observe a later run of the same watch row.

Fixture-only evidence on the genuine store schema, read through the production
eval query, with injected time; no sockets or models.
"""
import copy
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'evals'))
from agentos_eval import runner as r, scenarios, scoring as s
from agentos_eval.fake_telegram import FakeTelegram
from personal_agent.quickstart_store import QuickStore
from personal_agent.telegram_presence import TelegramTurnAddressing

BASE = 1700000000
SOURCE = {'task_id': 'owner', 'sent_epoch': BASE}
SLOTS = (BASE + 4, BASE + 30)
NEXT = BASE + 60


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec='minutes')


class Clock:
    def __init__(self):
        self.now = 0
    def mono(self): return self.now
    def wall(self): return BASE + self.now
    def sleep(self, seconds): self.now += seconds


class TwoRunTrace:
    """A recurring prepare row whose first run settles quiet and whose second notifies.

    ``first`` sets the first run's decision; ``rows`` adds a second row from
    the same source Work.
    """
    def __init__(self, root, *, first='quiet', rows=1):
        self.root, self.store = root, QuickStore(root)
        TelegramTurnAddressing(self.store)
        self.clock = Clock()
        self.telegram = FakeTelegram(42, clock=self.clock.wall)
        self.first, self.rows = first, rows
        self.done = set()
        self.reads = []

    def _start(self, db, n):
        slot, work = SLOTS[n - 1], f'due{n}'
        db.execute("INSERT INTO jobs(id,request_key,channel,chat_id,status,delivery,created) "
                   "VALUES (?,?,'telegram',42,'running','none',?)", (work, f'preparation:p:{slot}', slot))
        db.execute("UPDATE preparations SET state='running',last_run_job_id=?,run_count=? WHERE id='p'", (work, n))
        for tool, status in (('scheduled_work_budget', 'admitted'), ('preparation', 'succeeded')):
            facts = {'preparation_id': 'p', 'slot': iso(slot), **({'kind': 'prepare'} if tool == 'preparation' else {})}
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (work, tool, status, json.dumps(facts), slot))

    def _settle(self, db, n, decision, at):
        work, following = f'due{n}', (SLOTS[1] if n == 1 else NEXT)
        db.execute("UPDATE jobs SET status='succeeded' WHERE id=?", (work,))
        db.execute("UPDATE preparations SET state='scheduled',due_at=?,prepared_at=?,last_decision=?,"
                   "last_decision_reason=? WHERE id='p'",
                   (following, at, decision, 'judged_needed' if decision == 'notify' else 'unchanged'))
        facts = {'preparation_id': 'p', 'outcome': 'delivered', 'delivery': 'none', 'next_due': iso(following),
                 'decision': decision, 'reason': 'judged_needed' if decision == 'notify' else 'unchanged',
                 'notification_queued': decision == 'notify'}
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work, 'preparation', 'succeeded', json.dumps(facts), at))
        if decision == 'notify':
            db.execute("INSERT INTO telegram_notifications(id,job_id,chat_id,generation,kind,state,created) "
                       "VALUES (?,?,42,'test','preparation_notify','queued',?)", (f'n{n}', work, at))

    def _send(self, db, n, text, at):
        sent = self.telegram._call('sendMessage', {'chat_id': 42, 'text': text})
        db.execute("UPDATE telegram_notifications SET state='sent',message_id=?,sent_at=? WHERE id=?",
                   (sent['message_id'], at, f'n{n}'))

    def update(self):
        t = self.clock.now
        steps = [
            (2, 'row', lambda db: [db.execute(
                "INSERT INTO preparations(id,owner,kind,goal_text,due_at,timezone,channel,state,recurrence,"
                "created_from,created_at,updated_at) VALUES (?,'42','prepare','fixture',?,'UTC','telegram',"
                "'scheduled','every:10','owner',?,?)", (ident, SLOTS[0], BASE + 1, BASE + 1))
                for ident in ['p', 'p2'][:self.rows]]),
            (4, 'start1', lambda db: self._start(db, 1)),
            (8, 'settle1', lambda db: self._settle(db, 1, self.first, BASE + 8)),
            (10, 'send1', lambda db: self.first == 'notify' and self._send(db, 1, 'first run report', BASE + 10)),
            (30, 'start2', lambda db: self._start(db, 2)),
            (34, 'settle2', lambda db: self._settle(db, 2, 'notify', BASE + 34)),
            (36, 'send2', lambda db: self._send(db, 2, 'second run report', BASE + 36)),
        ]
        with self.store.db() as db:
            for at, name, step in steps:
                if t >= at and name not in self.done:
                    step(db)
                    self.done.add(name)

    def get(self, path, timeout=None):
        assert timeout is not None and timeout > 0
        self.update()
        if path == '/api/preparations':
            return {'preparations': [{'id': 'p', 'last_result': None, 'last_delivery': None, 'line_account': False}]}
        work = path.rsplit('/', 1)[1]
        selected = {'id': work, 'status': 'succeeded', 'events': []}
        return {'tasks': [selected], 'selected': selected}

    def reader(self, *args, **kwargs):
        self.reads.append(dict(kwargs))
        return r.due_evidence(*args, **kwargs)

    def wait(self, **spec):
        full = {'after_turn': 1, 'until': 'delivered', 'timeout_seconds': 80, **spec}
        return r.wait_due(self, self.telegram, full, SOURCE, {'owner'}, {}, self.root,
                          clock=self.clock.mono, wall=self.clock.wall, sleep=self.clock.sleep, reader=self.reader)


@pytest.fixture
def trace(tmp_path):
    return lambda **kw: TwoRunTrace(tmp_path, **kw)


def test_second_run_is_observed_with_its_own_delivery_evidence(trace):
    t = trace()
    receipt = t.wait(run=2)
    assert receipt['completed'] and receipt['status'] == 'completed' and receipt['reason'] == 'delivered'
    assert receipt['run'] == 2 and receipt['observed_runs'] == 2
    assert receipt['work_id'] == 'due2' and receipt['due_epoch'] == SLOTS[1]
    assert receipt['start']['job_id'] == 'due2' and receipt['settlement']['job_id'] == 'due2'
    assert (receipt['last_decision'], receipt['last_decision_reason']) == ('notify', 'judged_needed')
    assert [m['text'] for m in receipt['deliveries']] == ['second run report']
    assert all(kw.get('history') is True for kw in t.reads)
    observed = s.proactive_observation({'turns': [SOURCE], 'due_observations': [receipt]})
    assert [o['work_id'] for o in observed['outputs']] == ['due2']


def test_first_runs_decision_is_recorded_alongside(trace):
    receipt = trace().wait(run=2)
    assert receipt['earlier_runs'] == [{
        'run': 1, 'work_id': 'due1', 'slot': iso(SLOTS[0]), 'settled': True, 'outcome': 'delivered',
        'decision': 'quiet', 'reason': 'unchanged', 'delivery': 'none', 'notification_queued': False,
        'notifications': [], 'delivered': False}]


def test_a_first_run_that_notified_is_recorded_as_delivered(trace):
    receipt = trace(first='notify').wait(run=2)
    assert receipt['completed'] and receipt['work_id'] == 'due2'
    first = receipt['earlier_runs'][0]
    assert (first['decision'], first['notifications'], first['delivered']) == ('notify', ['sent'], True)
    # Only the observed run's own receipts count as its delivery.
    assert [m['text'] for m in receipt['deliveries']] == ['second run report']


def test_timeout_before_the_named_run_is_timed_out_not_a_pass(trace):
    receipt = trace().wait(run=2, timeout_seconds=25)
    assert receipt['status'] == 'timed_out' and receipt['timed_out'] and not receipt['completed']
    assert receipt['stage'] == 'run_not_reached' and receipt['elapsed'] == 25
    assert receipt['observed_runs'] == 1 and receipt['earlier_runs'][0]['decision'] == 'quiet'
    assert 'work_id' not in receipt and receipt['deliveries'] == []


def test_settled_quiet_first_run_does_not_complete_a_later_run_wait(trace):
    receipt = trace().wait(run=2, until='settled', timeout_seconds=25)
    assert not receipt['completed'] and receipt['stage'] == 'run_not_reached'


def test_default_spec_reads_and_records_as_before(trace):
    t = trace()
    receipt = t.wait(until='settled')
    assert receipt['completed'] and receipt['reason'] == 'quiet' and receipt['work_id'] == 'due1'
    assert not {'run', 'earlier_runs', 'observed_runs'} & set(receipt)
    assert t.reads and all('history' not in kw for kw in t.reads)


def test_ambiguous_rows_are_unchanged_for_a_later_run_wait(trace):
    receipt = trace(rows=2).wait(run=2)
    assert receipt['status'] == 'unsupported' and receipt['reason'] == 'ambiguous_preparation'
    assert receipt['earlier_runs'] == []


def test_a_run_now_work_does_not_count_as_a_run(trace):
    t = trace()
    t.clock.now = 4
    t.update()
    with t.store.db() as db:
        # The first start lacks its scheduled admission, as a run-now Work would.
        db.execute("DELETE FROM tool_events WHERE tool='scheduled_work_budget' AND job_id='due1'")
    receipt = t.wait(run=2, timeout_seconds=50)
    assert not receipt['completed'] and receipt['stage'] == 'run_not_reached' and receipt['observed_runs'] == 1


def test_reader_history_adds_only_this_rows_earlier_works(trace):
    t = trace()
    t.clock.now = 40
    t.update()
    plain = r.due_evidence(t.root, 'owner', BASE, timeout=5, clock=t.clock.mono)
    full = r.due_evidence(t.root, 'owner', BASE, timeout=5, clock=t.clock.mono, history=True)
    assert [j['id'] for j in plain['jobs']] == ['due2']
    assert sorted(j['id'] for j in full['jobs']) == ['due1', 'due2']


# --- scenario schema and the scoring check -------------------------------------------------

def _case(**wait):
    return {'id': 'later-run', 'channel': 'telegram',
            'turns': ['one', {'wait_due': {'after_turn': 1, 'until': 'delivered', 'timeout_seconds': 600, **wait}}]}


def test_schema_accepts_a_run_with_the_raised_cap():
    case = scenarios.validate(_case(run=2, timeout_seconds=1500))
    assert case['turns'][1]['wait_due'] == {'after_turn': 1, 'until': 'delivered', 'timeout_seconds': 1500, 'run': 2}
    assert 'due_earlier_quiet' not in scenarios.validate(_case())['expect']


@pytest.mark.parametrize('wait', [
    pytest.param({'timeout_seconds': 601}, id='default-cap-unchanged'),
    pytest.param({'run': 2, 'timeout_seconds': 1501}, id='run-cap'),
    pytest.param({'run': 0}, id='zero-run'),
    pytest.param({'run': 7}, id='too-late-run'),
    pytest.param({'run': True}, id='boolean-run'),
    pytest.param({'run': '2'}, id='text-run'),
    pytest.param({'run': 1.5}, id='fractional-run'),
])
def test_schema_rejects_bad_runs(wait):
    with pytest.raises(scenarios.ScenarioError, match='^scenario:later-run: invalid wait_due$'):
        scenarios.validate(_case(**wait))


@pytest.mark.parametrize('case', [
    pytest.param({**_case(), 'expect': {'due_earlier_quiet': True}}, id='no-later-run'),
    pytest.param({**_case(run=2), 'expect': {'due_earlier_quiet': False}}, id='not-true'),
])
def test_schema_due_earlier_quiet_needs_a_later_run(case):
    with pytest.raises(scenarios.ScenarioError, match='due_earlier_quiet'):
        scenarios.validate(case)


@pytest.mark.parametrize('first,timeout,ok', [('quiet', 80, True), ('notify', 80, False), ('quiet', 25, True)])
def test_due_earlier_quiet_check(trace, first, timeout, ok):
    scenario = scenarios.validate({**_case(run=2, timeout_seconds=timeout), 'expect': {'due_earlier_quiet': True}})
    receipt = trace(first=first).wait(run=2, timeout_seconds=timeout)
    run = {'turns': [{'status': 'succeeded', 'answer': 'set up', 'task_id': 'owner'},
                     {'kind': 'wait_due', 'status': receipt['status'], 'due_observation': receipt}]}
    checks, failures = s.deterministic_checks(scenario, run)
    assert checks['due_earlier_quiet'] is ok
    assert checks['due_completed'] is (timeout == 80)
    assert any(f['name'] == 'due_earlier_quiet' for f in failures) is (not ok)
    plain = scenarios.validate(_case(run=2))
    assert 'due_earlier_quiet' not in s.deterministic_checks(plain, run)[0]
