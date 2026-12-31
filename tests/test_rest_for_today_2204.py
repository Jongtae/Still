"""#2204: a repeating run that established its work cannot be done today leaves out the rest of the day.

Evidence class: local deterministic, on the real store, claim and settle boundary with a fake clock; the judgment is
scripted.  How a live model answers on recorded runs is measured apart (``evals/records/2204-rest-for-today``).
"""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from personal_agent import preparations as prep
from personal_agent.conversation_handoff import (JUDGMENT_NO, JUDGMENT_UNAVAILABLE, JUDGMENT_YES, ConversationJudgments,
                                                 Judgment)
from test_condition_checks_972 import case  # noqa: F401
from test_continuous_line_1218 import open_line, owner

SEOUL = ZoneInfo('Asia/Seoul')
QUOTE = 'open today: no'
EVERY = 600


class Day:
    """One line with a ten-minute weekday window from 08:00 to 20:00, driven slot by slot."""

    def __init__(self, case, **columns):
        self.case, self.preps, self.service = case, case.preps, case.service
        self.line = open_line(case, 'Account')
        start = datetime.fromtimestamp(case.clock[0], SEOUL).replace(hour=8, minute=0, second=0, microsecond=0).timestamp() + 7 * 86400
        while datetime.fromtimestamp(start, SEOUL).weekday() != 2:   # a Wednesday, so the next day is a run day too
            start += 86400
        case.clock[0] = start - 60
        self.start = start
        self.row = self.preps.create(**{**dict(
            kind='prepare', goal='Watch the account', due_at=start, timezone='Asia/Seoul', recurrence=None, channel='web',
            created_from=None, state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK,
            window=(EVERY, start + 12 * 3600, 73), delivery_mode=prep.DELIVERY_WHEN_NEEDED, line_id=self.line), **columns})
        with case.store.db() as db:
            db.execute("UPDATE preparations SET window_terms=? WHERE id=?", (json.dumps({'end_time': '20:00:00', 'recurrence': 'weekdays'}),
                                                                             self.row['id']))
        self.asked, self.runs = 0, []

    def get(self):
        return self.preps.get(self.row['id'])

    def slot(self, quote=None, acted=False):
        """Reach the next slot; the Work that ran there, or None when it was left out."""
        case, due = self.case, self.get()['due_at']
        case.clock[0] = max(case.clock[0], due)
        work = self.preps.start(self.get(), channel='web', chat_id=None, now=case.clock[0])
        if not work:
            return None
        self.runs.append(due)
        with case.store.db() as db:
            db.execute("UPDATE jobs SET status='succeeded',response='nothing changed',delivery='none',created=? WHERE id=?",
                       (case.clock[0], work))   # as in production, where both follow one clock
            if acted:
                effect(db, work, case.clock[0])
        case.clock[0] += 30

        def rest(_row, _answer):
            self.asked += 1
            return quote
        self.preps.settle(next(r for r in self.preps.due(case.clock[0], limit=200) if r['id'] == self.row['id']), case.clock[0],
                          decide=lambda *_: 'no', rest=rest)
        return work

    def finish_day(self):
        """Every remaining slot of this day; the local times that ran."""
        day, before = prep.local_day(self.row, self.case.clock[0]), len(self.runs)
        for _ in range(200):
            if prep.local_day(self.row, self.get()['due_at']) != day:
                return [clock(run) for run in self.runs[before:]]
            self.slot()
        raise AssertionError('the day never ended')


def clock(moment):
    return datetime.fromtimestamp(moment, SEOUL).strftime('%a %H:%M')


def effect(db, work, moment, kind='payment'):
    db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'api_dispatch','observed',?,?)",
               (work, json.dumps({'evidence': {'effect': kind, 'identity': 'fixture'}}), moment))


@pytest.fixture
def day(case):
    return Day(case)


def next_check(day):
    with day.case.store.db() as db:
        return prep.rest_next_check(day.get(), day.case.clock[0], db)


def test_a_closed_day_is_checked_once_and_the_next_day_runs_again(day):
    day.slot(QUOTE)
    assert day.finish_day() == ['Wed 20:00'], 'only the last run of the day, which may close it with a report'
    assert day.slot() and clock(day.runs[-1]) == 'Thu 08:00'
    assert len(day.finish_day()) == 72, 'one closed day says nothing of the next'


def test_without_the_words_every_run_stays(day):
    day.slot(None)
    assert len(day.finish_day()) == 72


def test_a_skipped_slot_starts_no_work_and_charges_no_allowance(day):
    day.slot(QUOTE)
    with day.case.store.db() as db:
        works = db.execute('SELECT count(*) FROM jobs').fetchone()[0]
        admitted = db.execute("SELECT count(*) FROM tool_events WHERE tool='scheduled_work_budget'").fetchone()[0]
    assert [day.slot() for _ in range(3)] == [None] * 3
    with day.case.store.db() as db:
        assert db.execute('SELECT count(*) FROM jobs').fetchone()[0] == works
        assert db.execute("SELECT count(*) FROM tool_events WHERE tool='scheduled_work_budget'").fetchone()[0] == admitted
        assert db.execute("SELECT count(*) FROM tool_events WHERE status='rested'").fetchone()[0] == 3


def test_a_day_with_an_order_never_rests_whoever_sent_it(day):
    day.slot(None, acted=True)
    day.slot(QUOTE)
    assert day.asked == 0 and len(day.finish_day()) == 71


def test_an_order_another_run_of_the_line_sends_ends_the_rest(day):
    day.slot(QUOTE)
    assert day.slot() is None
    other = day.preps.create(kind='prepare', goal='Another part', due_at=day.case.clock[0] + 5, timezone='Asia/Seoul', recurrence=None,
                             channel='web', created_from=None, state=prep.STATE_SCHEDULED, accepted_by=prep.ACCEPTED_OWNER_WORK,
                             line_id=day.line)
    day.case.clock[0] += 5
    work = day.preps.start(day.preps.get(other['id']), channel='web', chat_id=None, now=day.case.clock[0])
    with day.case.store.db() as db:
        effect(db, work, day.case.clock[0])
    assert day.slot(), 'the row looks after what was just sent'


@pytest.mark.parametrize('change', ['rule', 'day_rule', 'decision'])
def test_what_the_line_learns_wakes_the_row_at_its_next_slot(day, change):
    day.slot(QUOTE)
    from personal_agent.line_decisions import LineDecisions
    LineDecisions(day.case.store, lambda: day.case.clock[0])
    assert day.slot() is None
    day.case.clock[0] += 5
    job, lines = owner(day.case, 'Something new', 'news'), day.service.lines
    with day.case.store.db() as db:
        if change == 'rule':
            db.execute("INSERT INTO procedure_versions(id,slot,version,state,source,digest,functions_json,stats_json,work_id,created,saved) "
                       "SELECT 'v-new',slot,version+1,'kept',source,'d',functions_json,stats_json,?,?,? FROM procedure_versions "
                       "WHERE slot=? ORDER BY version DESC LIMIT 1", (job['id'], day.case.clock[0], day.case.clock[0], 'line:' + day.line))
        elif change == 'day_rule':
            db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'line_day_rule','succeeded',?,?)",
                       (job['id'], json.dumps({'line_id': day.line}), day.case.clock[0]))
        else:
            db.execute("INSERT INTO line_decisions(id,line_id,work_id,made_at,subject,claim,expectation,settle_after,check_plan,"
                       "lessons_applied,state) VALUES ('d',?,?,?,'s','c','e',0,'','[]','pending')", (day.line, job['id'], day.case.clock[0]))
    assert lines.readable(day.line)
    assert day.slot()


def test_what_changed_while_the_run_worked_wakes_the_row(day):
    from personal_agent.line_decisions import LineDecisions
    LineDecisions(day.case.store, lambda: day.case.clock[0])
    work, job = day.slot(QUOTE), owner(day.case, 'Meanwhile', 'meanwhile')
    with day.case.store.db() as db:
        began = db.execute('SELECT created FROM jobs WHERE id=?', (work,)).fetchone()[0]
        db.execute("INSERT INTO line_decisions(id,line_id,work_id,made_at,subject,claim,expectation,settle_after,check_plan,"
                   "lessons_applied,state) VALUES ('d',?,?,?,'s','c','e',0,'','[]','pending')", (day.line, job['id'], began + 10))
    assert prep.rest_state(day.get())['at'] <= began
    assert day.slot()


def test_its_own_records_do_not_wake_it(day):
    from personal_agent.line_decisions import LineDecisions
    LineDecisions(day.case.store, lambda: day.case.clock[0])
    work = day.slot(QUOTE)
    with day.case.store.db() as db:
        db.execute("INSERT INTO line_decisions(id,line_id,work_id,made_at,subject,claim,expectation,settle_after,check_plan,"
                   "lessons_applied,state) VALUES ('d',?,?,?,'s','c','e',0,'','[]','pending')", (day.line, work, day.case.clock[0] + 1))
    assert day.slot() is None


def test_the_owners_edit_and_run_now_are_never_held_back(day):
    day.slot(QUOTE)
    work = day.preps.run_now(day.row['id'], channel='web', chat_id=None)
    assert work
    with day.case.store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded',response='x',delivery='none' WHERE id=?", (work,))
    day.preps.settle(next(r for r in day.preps.due(day.case.clock[0], limit=200) if r['id'] == day.row['id']), day.case.clock[0],
                     decide=lambda *_: 'no', rest=lambda *_: QUOTE)
    day.slot(QUOTE)
    assert day.slot() is None
    day.preps.edit(day.row['id'], every_minutes=20)
    assert prep.rest_state(day.get()) is None and day.slot()


@pytest.mark.parametrize('columns', [{'delivery_mode': None}])
def test_a_row_that_sends_every_result_keeps_its_runs(case, columns):
    day = Day(case, **columns)
    day.slot(QUOTE)
    assert day.asked == 0 and prep.rest_state(day.get()) is None


def test_a_restart_keeps_the_rest_and_the_owner_reads_it(day):
    day.slot(QUOTE)
    again = prep.Preparations(day.case.store, clock=lambda: day.case.clock[0])
    row = again.get(day.row['id'])
    assert clock(next_check(day)) == 'Wed 20:00'
    assert again.start(row, channel='web', chat_id=None, now=row['due_at']) is None
    status = day.service.preparations_service.preparations_status()
    listed = next(item for item in (status['preparations'] if isinstance(status, dict) else status) if item['id'] == day.row['id'])
    assert QUOTE in listed['backed_off']['en'] and '20:00' in listed['backed_off']['ko']


def test_an_ordinary_day_is_asked_a_few_times_and_again_after_a_change(day):
    for _ in range(3):
        day.slot()
    assert day.asked == 2, 'the first and the second run'
    owner(day.case, 'New rule', 'news')
    with day.case.store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES ('w','line_day_rule','succeeded',?,?)",
                   (json.dumps({'line_id': day.line}), day.case.clock[0] + 1))
    day.slot()
    assert day.asked == 3
    day.finish_day()
    assert day.asked < 12


@pytest.mark.parametrize('job_id,tool,status,evidence', [
    ('check:other-row', 'api_dispatch', 'observed', {'effect': 'payment'}),
    ('typed-in-chat', 'api_dispatch', 'dispatching', {'effect': 'payment'}),
    ('w', 'connector_permission', 'allowed', {'effect': 'mutate'})])
def test_an_order_from_a_check_a_message_or_a_connector_counts_too(day, job_id, tool, status, evidence):
    """The stop-loss check records its orders under its own id, and a deleted row leaves no line to look up."""
    def send():
        with day.case.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job_id, tool, status, json.dumps({'evidence': evidence}), day.case.clock[0]))
    day.slot(QUOTE)
    assert day.slot() is None
    day.case.clock[0] += 5
    send()
    assert next_check(day) is None, 'the owner is not told it rests when its next slot will run'
    assert day.slot(QUOTE), 'woken'
    assert day.slot(QUOTE), 'and not rested again that day'


def uses(day, work, name):
    """The run named this secret set, as ``code_run`` records it."""
    with day.case.store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,'code_run','succeeded',?,?)",
                   (work, json.dumps({'evidence': {'secrets': [name]}}), day.case.clock[0]))


@pytest.mark.parametrize('kind,identity,rests', [
    ('mutate', 'calendar', True),      # a connection the line never used
    ('mutate', 'account', False),      # the one it works with
    ('payment', 'calendar', False),    # money moved, through any connection
    ('mutate', None, False)])          # which connection cannot be told
def test_only_a_change_elsewhere_that_is_no_payment_lets_the_day_rest_2334(day, kind, identity, rests):
    uses(day, day.slot(), 'account')
    with day.case.store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES ('typed','api_dispatch','observed',?,?)",
                   (json.dumps({'evidence': {'effect': kind, **({'identity': identity} if identity else {})}}), day.case.clock[0]))
    day.slot(QUOTE)
    assert (day.slot() is None) is rests


@pytest.mark.parametrize('tool', ['calendar_query', 'mail_search', 'drive_read', 'connector_read', 'delegate_agent', 'browser_open'])
def test_a_change_counts_when_a_run_read_a_service_without_naming_its_connection_2336(day, tool):
    work = day.slot()
    uses(day, work, 'account')
    with day.case.store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,'succeeded','{}',?)", (work, tool, day.case.clock[0]))
        effect(db, 'typed', day.case.clock[0], kind='mutate')
    day.slot(QUOTE)
    assert day.slot(), 'the change may be in what this row reads'


def test_a_change_counts_while_the_rows_connections_are_unknown_2334(day):
    day.slot()
    with day.case.store.db() as db:
        effect(db, 'typed', day.case.clock[0], kind='mutate')
    day.slot(QUOTE)
    assert day.slot(), 'no run has named a connection yet'


def test_a_refused_order_changes_nothing(day):
    day.slot(QUOTE)
    with day.case.store.db() as db:
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES ('w','api_dispatch','rejected',?,?)",
                   (json.dumps({'evidence': {'effect': 'payment'}}), day.case.clock[0]))
    assert day.slot() is None


def test_the_owners_pause_and_resume_or_cancel_and_restore_end_the_rest(day):
    for stop, go in ((day.preps.pause, day.preps.resume), (day.preps.cancel, day.preps.restore)):
        day.slot(QUOTE)
        assert day.slot() is None
        stop(day.row['id'])
        go(day.row['id'])
        assert prep.rest_state(day.get()) is None and day.slot()


def test_a_run_that_ends_after_midnight_rests_neither_day(case):
    day = Day(case)
    with case.store.db() as db:   # one window over several days, so slots are left after midnight
        db.execute('UPDATE preparations SET window_terms=NULL,due_at=?,until_at=?,window_end=?,max_runs=288 WHERE id=?',
                   (day.start + 15.9 * 3600, day.start + 47 * 3600, day.start + 48 * 3600, day.row['id']))
    case.clock[0] = day.get()['due_at']
    work = day.preps.start(day.get(), channel='web', chat_id=None, now=case.clock[0])
    with case.store.db() as db:
        db.execute("UPDATE jobs SET status='succeeded',response='x',delivery='none',created=? WHERE id=?", (case.clock[0], work))
    case.clock[0] += 720
    asked = []
    day.preps.settle(next(r for r in day.preps.due(case.clock[0], limit=200) if r['id'] == day.row['id']), case.clock[0],
                     decide=lambda *_: 'no', rest=lambda *_: asked.append(1) or QUOTE)
    assert not asked and prep.rest_state(day.get()) is None


# -- the judgment and its evidence ------------------------------------------------------------------------------

FACTS = {'now': 'n', 'row_request': 'r', 'owner_rules': 'none', 'this_run_records': 'code_run: {"opnd_yn":  "N"}',
         'this_run_answer': 'Closed.', 'earlier_answers': 'closed all week'}


@pytest.mark.parametrize('answer,quote,outcome', [
    ('yes', '{"opnd_yn": "N"}', JUDGMENT_YES), ('yes', 'closed all week', JUDGMENT_NO), ('yes', 'the market is shut', JUDGMENT_NO),
    ('yes', 'N', JUDGMENT_NO), ('yes', '', JUDGMENT_NO), ('no', '{"opnd_yn": "N"}', JUDGMENT_NO)])
def test_a_yes_needs_words_this_run_or_the_owner_really_said(answer, quote, outcome):
    from types import SimpleNamespace

    class Engine:
        def structured(self, _context, _question, _schema, shape):
            data = {'closed_today': answer, 'quote': quote}
            assert shape(data)
            return SimpleNamespace(data=data, outcome='decided', confidence=SimpleNamespace(provider='fixture', engine='fixture'))
    judgments = ConversationJudgments(Engine())
    judgments.policy = SimpleNamespace(structured=lambda decision: decision.data)
    judged = judgments.closed_for_today(FACTS)
    assert judged.outcome == outcome and (judged.value is not None) == (outcome == JUDGMENT_YES)


def test_the_service_judges_by_what_the_run_read_and_an_outage_rests_nothing(day):
    seen = []
    work = day.slot(None)
    day.case.store.record_read_result(work, tool='code_run', text='holdings [] ' + QUOTE, source_kind='private')

    def closed_for_today(facts, work_id=None):
        seen.append((facts, work_id))
        return Judgment(JUDGMENT_YES, value=QUOTE)
    ledger = day.service.preparations_service
    day.service.decision_judge.closed_for_today = closed_for_today
    row = {**day.get(), 'last_run_job_id': work}
    assert ledger.rest_judgment(row, 'nothing changed') == QUOTE
    assert QUOTE in seen[0][0]['this_run_records'] and seen[0][1] == work
    for reply in (Judgment(JUDGMENT_NO), Judgment(JUDGMENT_UNAVAILABLE)):
        day.service.decision_judge.closed_for_today = lambda facts, work_id=None, reply=reply: reply
        assert ledger.rest_judgment(row, 'x') is None
    day.service.decision_judge.closed_for_today = lambda facts, work_id=None: 1 / 0
    assert ledger.rest_judgment(row, 'x') is None


def test_the_replay_knows_only_what_was_sent_before_each_run(tmp_path):
    """The gate must not look ahead: an order later that day excuses no earlier question."""
    import sqlite3
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'evals'))
    from agentos_eval import rest_replay
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript("""CREATE TABLE preparations(id,line_id,goal_text); CREATE TABLE jobs(id,request_key,status,created,response,error);
        CREATE TABLE tool_events(id INTEGER PRIMARY KEY,job_id,tool,status,detail,created); CREATE TABLE line_decisions(work_id,line_id,made_at,claim);
        CREATE TABLE procedure_versions(slot,source,saved,work_id); CREATE TABLE work_read_results(id INTEGER PRIMARY KEY,job_id,tool,excerpt);
        CREATE TABLE telegram_notifications(job_id,kind,state); INSERT INTO preparations VALUES ('row1','line1','watch');""")
    noon = datetime(2026, 3, 4, 12).timestamp()
    for index in range(4):
        db.execute('INSERT INTO jobs VALUES (?,?,?,?,?,NULL)', (f'w{index}', f'preparation:row1:{index}', 'succeeded', noon + index * 600, 'x'))
    effect_at = noon + 2 * 600 + 5
    db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES ('w2','api_dispatch','observed',?,?)",
               (json.dumps({'evidence': {'effect': 'payment'}}), effect_at))
    assert rest_replay.replay(db, 'row1', lambda facts: None)['asked'] == 2, 'the two runs before the order'
    out = rest_replay.replay(db, 'row1', lambda facts: 'closed', judgment_alone=True)
    assert out['lost'] and out['lost'][0]['effect'] == 1, 'a wrong yes is counted as a loss'
