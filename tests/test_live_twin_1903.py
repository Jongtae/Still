import json
import sqlite3
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from evals.live_twin.config import KST, kst
from evals.live_twin.profiles import kis
from evals.live_twin.replay import Twin
from evals.live_twin.score import score


def write_lines(path, rows):
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))


def test_live_twin_scores_work_and_only_marks_unresolved_blocks(tmp_path):
    start = kst('2026-12-14', '10:00')
    ids = [f'{i:08x}deadbeef' for i in range(6)]
    route = next(route for route in kis.ENDPOINTS if route.kind == 'order_entry')
    with sqlite3.connect(tmp_path / 'twin.db') as db:
        db.executescript("""
        CREATE TABLE jobs (id, created, request_key, owner_typed, status, response);
        CREATE TABLE preparations (id, root_id);
        CREATE TABLE owner_roots (id, kind, source_work, source_row, created_at, effects, capabilities);
        CREATE TABLE tool_events (id INTEGER PRIMARY KEY, job_id, tool, status, detail, created);
        """)
        db.execute("INSERT INTO owner_roots VALUES ('root','command',NULL,'row',?,NULL,NULL)", (start - 1,))
        db.execute("INSERT INTO preparations VALUES ('row','root')")
        for i, job_id in enumerate(ids):
            key = 'manual' if i == 0 else f'preparation:row:{i}'
            db.execute("INSERT INTO jobs VALUES (?,?,?,?,'succeeded','private owner reply')",
                       (job_id, start + i, key, int(i == 0)))
        for i, code in [(1, 'loss_unknown'), (3, 'root_ended')]:
            db.execute("INSERT INTO tool_events VALUES (NULL,?,'code_run','failed',?,?)",
                       (ids[i], json.dumps({'code': code, 'message': 'private error'}), start + 8))
        db.execute("INSERT INTO tool_events VALUES (NULL,?,'tell_owner','succeeded',?,?)",
                   (ids[3], json.dumps({'code': 'root_ended'}), start + 10))
        detail = {'evidence': {'refused_effects': [
            {'method': 'POST', 'host': kis.HOST + ':9443', 'path': route.path, 'sent': False,
             'reason': 'private gate explanation'},
        ]}}
        db.execute("INSERT INTO tool_events VALUES (NULL,?,'code_run','succeeded',?,?)",
                   (ids[5], json.dumps(detail), start + 11))
    write_lines(tmp_path / 'timeline.jsonl', [{'kind': 'window', 'start': start, 'end': start + 60}])
    write_lines(tmp_path / 'broker.jsonl', [
        {'method': route.method, 'path': route.path, 'work_id': ids[0], 'at': '2026-12-14T10:00:01+09:00',
         'body': {'secret': 'private order'}},
        {'method': 'POST', 'path': '/oauth2/tokenP', 'work_id': ids[2], 'at': '2026-12-14T10:00:04+09:00'},
    ])
    message = json.loads((Path(__file__).resolve().parents[1] / 'src/personal_agent/messages.json').read_text())
    write_lines(tmp_path / 'briefs.jsonl', [
        {'job_id': ids[i], 'payment': message[f'payment_autonomy.{key}']['en']}
        for i, key in [(2, 'run_allowed'), (4, 'run_not_entrusted')]
    ])
    result = score(tmp_path)
    assert [work['outcome'] for work in result['works']] == [
        'effect_sent', 'refused:loss_unknown', 'not_attempted:run_allowed', 'refused:root_ended',
        'not_attempted:run_not_entrusted', 'refused:order_refused',
    ]
    assert result['counts']['order_requests'] == 1
    assert result['counts']['silent_blocks'] == 3
    assert [work['silent_block'] for work in result['works']] == [False, True, False, False, True, True]
    assert all('private' not in json.dumps(result) and job_id not in json.dumps(result) for job_id in ids)


def test_live_twin_simulates_limit_revise_cancel_and_market_close():
    record = SimpleNamespace(day='20261214', balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]},
                             price=lambda *args, **kwargs: '100', snapshot=lambda *args: None)
    ledger = kis.Ledger(record, None)
    day = datetime(2026, 12, 14, 10, tzinfo=KST)
    params = {'PDNO': 'TEST', 'ORD_QTY': '2', 'ORD_DVSN': '00'}
    bought = ledger.order({**params, 'ORD_UNPR': '105'}, 'TTTC0802U', day)
    assert bought['rt_cd'] == '0'
    assert ledger.state['orders'][-1]['avg_prvs'] == '100'
    assert ledger.state['cash'] == '800'
    sell = ledger.order({**params, 'ORD_UNPR': '95'}, 'TTTC0801U', day)
    assert sell['rt_cd'] == '0'
    assert ledger.state['orders'][-1]['avg_prvs'] == '100'
    assert ledger.state['cash'] == '1000'
    resting = ledger.order({**params, 'ORD_UNPR': '95'}, 'TTTC0802U', day)
    order = ledger.state['orders'][-1]
    assert (order['tot_ccld_qty'], order['rmn_qty'], ledger.state['cash']) == ('0', '2', '1000')
    changes = {'ORGN_ODNO': resting['output']['ODNO'], 'RVSE_CNCL_DVSN_CD': '01', 'ORD_UNPR': '96'}
    assert ledger.revise(changes, day.replace(hour=17))['msg_cd'] == 'TWIN_MARKET_CLOSED'
    assert order['rmn_qty'] == '2'
    revised = ledger.revise(changes, day)
    assert revised['rt_cd'] == '0'
    replacement = ledger.state['orders'][-1]
    assert (order['rmn_qty'], replacement['orgn_odno'], replacement['ord_unpr']) == ('0', order['odno'], '96')
    cancelled = ledger.revise({'ORGN_ODNO': revised['output']['ODNO'], 'RVSE_CNCL_DVSN_CD': '02'}, day)
    assert cancelled['rt_cd'] == '0'
    assert (replacement['rmn_qty'], replacement['cncl_yn']) == ('0', 'Y')
    assert ledger.order(params, 'TTTC0802U', day.replace(hour=16))['msg_cd'] == 'TWIN_MARKET_CLOSED'

def test_live_twin_pauses_clock_for_nonfinal_jobs(tmp_path):
    root = tmp_path / 'private'
    root.mkdir()
    with sqlite3.connect(root / 'quickstart.db') as db:
        db.executescript("""
        CREATE TABLE jobs (status, created);
        CREATE TABLE preparations (state);
        INSERT INTO jobs VALUES ('awaiting_approval', 101), ('blocked', 102), ('waiting', 103);
        """)
        twin = Twin(tmp_path)
        assert twin.busy(100) == 2
        db.execute("UPDATE jobs SET status='interrupted' WHERE status!='blocked'")
        db.commit()
        assert twin.busy(100) == 0
