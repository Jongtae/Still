"""The read-only line board (#1892): round joins, KST day bounds, ledger absence, read-only access, HTTP surface.

The fixture database uses the real line_decisions and line_ledger DDL; the rest mirrors the columns the board reads.
"""
import importlib.util
import json
from contextlib import closing
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from personal_agent.line_decisions import DDL as DECISIONS_DDL
from personal_agent.line_ledger import DDL as LEDGER_DDL

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('line_board', ROOT / 'scripts' / 'line_board.py')
board_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(board_module)

KST = timezone(timedelta(hours=9))
DAY = '2026-12-14'
LINE = 'line-a'
PREP = 'prep-window'
START = datetime(2026, 12, 14, 0, 0, tzinfo=KST).timestamp()
TOOLS_DDL = '''
CREATE TABLE tool_events(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
CREATE TABLE preparations(id TEXT PRIMARY KEY, title_text TEXT, recurrence TEXT, every_seconds INTEGER,
  max_runs INTEGER, run_count INTEGER, state TEXT, due_at REAL, last_outcome TEXT);
CREATE TABLE line_protective_orders(id TEXT PRIMARY KEY, line_id TEXT, revoked_at REAL, ended_at REAL);
'''


def make_db(path, *, ledger=False):
    db = sqlite3.connect(path)
    db.executescript(DECISIONS_DDL + TOOLS_DDL + (LEDGER_DDL if ledger else ''))
    db.execute('INSERT INTO preparations VALUES (?,?,?,?,?,?,?,?,?)',
               (PREP, 'ETF window check', 'window', 60, 60, 2, 'running', START, 'delivered'))
    db.commit()
    return db


def event(db, job, tool, status, data, at):
    db.execute('INSERT INTO tool_events(job_id, tool, status, detail, created) VALUES (?,?,?,?,?)',
               (job, tool, status, json.dumps(data, ensure_ascii=False), at))


def decision(db, work, made_at, claim, state='settled'):
    db.execute('INSERT INTO line_decisions(id, line_id, work_id, made_at, subject, claim, expectation, settle_after, '
               'check_plan, lessons_applied, state) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
               (f'd-{work}', LINE, work, made_at, claim[:20], claim, 'e', made_at + 60, '[]', '[]', state))


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / 'quickstart.db'
    db = make_db(path, ledger=True)
    t1, t2 = START + 10 * 3600 + 25 * 60, START + 10 * 3600 + 38 * 60
    # Round 1: a judgment with no signal, a quiet notice, no order.
    event(db, 'w1', 'preparation', 'succeeded', {'preparation_id': PREP, 'run': 1, 'max_runs': 60,
          'slot': '2026-12-14T01:25+00:00', 'until': '2026-12-14T06:20+00:00'}, t1)
    decision(db, 'w1', t1 + 3, '10:25 완료봉 현금 유지, 신규 0주')
    event(db, 'w1', 'preparation', 'succeeded', {'preparation_id': PREP, 'outcome': 'delivered', 'decision': 'quiet',
          'reason': 'judged-not-needed', 'delivery': 'none', 'next_due': '2026-12-14T01:30+00:00'}, t1 + 5)
    # Round 2: a signal and a dispatch Still observed.
    event(db, 'w2', 'preparation', 'succeeded', {'preparation_id': PREP, 'run': 2, 'max_runs': 60,
          'slot': '2026-12-14T01:38+00:00', 'until': '2026-12-14T06:20+00:00'}, t2)
    event(db, 'w2', 'condition_check', 'woken', {'kind': 'hit', 'output': json.dumps({
        'signals': [{'side': 'buy'}], 'order_requests': [{'qty': 1}], 'expires': '2026-12-14T10:40:00+09:00'})}, t2 + 1)
    decision(db, 'w2', t2 + 30, '10:38 진입 신호 충족, 1주 지정가 제출', state='pending')
    event(db, 'w2', 'api_dispatch', 'observed', {'scope': 'api', 'evidence': {
        'identity': 'broker-x', 'operation': 'POST', 'effect': 'payment', 'host': 'broker.example'}}, t2 + 31)
    # A decision of the day with no round (a continuation).
    decision(db, 'w9', START + 9 * 3600 + 44 * 60, '08:44 장전 판단: 신규 0주')
    # Outside the day (KST 23:59:59 of the day before) and the day after: excluded.
    event(db, 'w2', 'api_dispatch', 'observed', {'evidence': {'effect': 'payment'}}, START - 1)
    event(db, 'w2', 'api_dispatch', 'observed', {'evidence': {'effect': 'payment'}}, START + 86400 + 5)
    db.execute('INSERT INTO line_ledger_days(line_id, source, day, window_start, window_end, reads, opening_value, '
               'closing_value, cash, realised_pnl, open_pnl, executions, unknown, evidence_class, settled_at) '
               'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               ('other-line', 's', DAY, START, START + 86400, 1, '1', '1', '1', '0', '0', '0', '[]', 'connection-check', 1))
    db.commit()
    db.close()
    return path


def test_rounds_join_the_run_decision_check_notice_and_dispatch(db_path):
    with closing(board_module.connect_readonly(db_path)) as db:
        data = board_module.board(db, LINE, DAY)
    first, second = data['rounds']
    assert (first['run'], second['run']) == (1, 2)
    assert first['check'] is None
    assert first['decision']['claim'].startswith('10:25 완료봉 현금 유지')
    assert first['notice']['reason'] == 'judged-not-needed'
    assert first['orders'] == []
    assert second['check'] == {'signals': 1, 'order_requests': 1, 'expires': '2026-12-14T10:40:00+09:00'}
    assert second['decision']['state'] == 'pending'
    assert [o['effect'] for o in second['orders']] == ['payment']
    assert data['summary']['orders_observed'] == 1
    assert data['summary']['signal_rounds'] == 1
    assert data['summary']['max_runs'] == 60
    assert [d['subject'] for d in data['other_decisions']] == ['08:44 장전 판단: 신규 0주']


def test_day_bounds_follow_kst_and_exclude_neighbouring_days(db_path):
    with closing(board_module.connect_readonly(db_path)) as db:
        data = board_module.board(db, LINE, DAY)
    assert len(data['executions']) == 1
    assert data['executions'][0]['work_id'] == 'w2'
    assert data['executions'][0]['at'].startswith('12-14 10:38')
    assert board_module.day_bounds(DAY) == (START, START + 86400)


def test_no_settled_ledger_means_no_profit_or_loss(db_path):
    with closing(board_module.connect_readonly(db_path)) as db:
        data = board_module.board(db, LINE, DAY)
        assert data['ledger']['today'] is None
        assert data['summary']['pnl_settled'] is False
        assert board_module.NOTE_NO_LEDGER in data['notes']
        other = board_module.board(db, 'other-line', DAY)
    assert other['ledger']['today']['realised_pnl'] == '0'
    assert other['summary']['pnl_settled'] is True
    assert board_module.NOTE_NO_LEDGER not in other['notes']


def test_connection_refuses_writes_and_leaves_the_file_unchanged(db_path):
    before = db_path.read_bytes()
    with closing(board_module.connect_readonly(db_path)) as db:
        with pytest.raises(sqlite3.OperationalError):
            db.execute("INSERT INTO line_decisions(id, line_id, work_id, made_at, subject, claim, expectation, "
                       "settle_after, check_plan, lessons_applied, state) VALUES ('x','l','w',0,'s','c','e',0,'[]','[]','pending')")
        with pytest.raises(sqlite3.OperationalError):
            db.execute('DELETE FROM tool_events')
    assert db_path.read_bytes() == before


def test_missing_tables_read_as_empty(tmp_path):
    path = tmp_path / 'old.db'
    db = sqlite3.connect(path)
    db.executescript(DECISIONS_DDL + TOOLS_DDL)
    db.commit()
    db.close()
    with closing(board_module.connect_readonly(path)) as conn:
        data = board_module.board(conn, LINE, DAY)
    assert data['rounds'] == [] and data['preparations'] == []
    assert board_module.NOTE_NO_ROUNDS in data['notes']


def test_http_serves_the_page_and_json_and_refuses_writes(db_path):
    server = board_module.make_server(db_path, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_address[1]}'
    try:
        with urllib.request.urlopen(base + '/') as page:
            assert page.status == 200 and '읽기 전용' in page.read().decode('utf-8')
        with urllib.request.urlopen(f'{base}/api/lines') as response:
            assert json.loads(response.read())['lines'][0]['line_id'] == LINE
        with urllib.request.urlopen(f'{base}/api/board?line={LINE}&day={DAY}') as response:
            body = json.loads(response.read())
        assert body['summary']['rounds'] == 2
        for bad in (f'{base}/api/board?line={LINE}&day=2026-13-40', f'{base}/nope'):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(bad)
        request = urllib.request.Request(f'{base}/api/board', data=b'{}', method='POST')
        with pytest.raises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(request)
        assert refused.value.code == 405
    finally:
        server.shutdown()
        server.server_close()
