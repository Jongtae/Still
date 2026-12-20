import json
import sqlite3
import subprocess
import sys
import tomllib
from contextlib import closing
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from evals.live_twin.boot import twin_boot
from evals.live_twin.config import KST, kst
from evals.live_twin.profiles import MissingStartingBalance, kis
from evals.live_twin.profiles.kis_record import Record
from evals.live_twin.replay import Twin, owner_inputs, qualified_judgment, scripted_inputs
from evals.live_twin.score import score
from evals.live_twin.seed import build_seed, restore_preparations
from personal_agent import line_decisions, owner_roots, preparations, protective_orders
from personal_agent.bounded_execution import acp_codex_config
from personal_agent.code_run import _runtime_digest
from personal_agent.context_observations import continuation_key
from personal_agent.payment_authority import PaymentAuthority
from personal_agent.procedures import ProcedureLibrary
from personal_agent.quickstart_store import QuickStore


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


def test_live_twin_scores_unresolved_owner_typed_refusal_as_silent_block(tmp_path):
    start = kst('2026-12-14', '10:00')
    job_id = 'abcdef01deadbeef'
    with sqlite3.connect(tmp_path / 'twin.db') as db:
        db.executescript(owner_roots.TABLE_SQL)
        db.executescript("""
        CREATE TABLE jobs (id, created, request_key, owner_typed, status);
        CREATE TABLE preparations (id, root_id);
        CREATE TABLE tool_events (id INTEGER PRIMARY KEY, job_id, tool, status, detail, created);
        """)
        db.execute("INSERT INTO jobs VALUES (?,?,'manual',1,'succeeded')", (job_id, start))
        db.execute("INSERT INTO tool_events VALUES (NULL,?,'payment_gate','refused',?,?)",
                   (job_id, json.dumps({'code': 'payment_approval_required'}), start + 1))
    write_lines(tmp_path / 'timeline.jsonl', [{'kind': 'window', 'start': start, 'end': start + 60}])

    result = score(tmp_path)

    work, = result['works']
    assert work['kind'] == 'owner_typed'
    assert work['covering_root']
    assert work['unresolved'] == ['payment_approval_required']
    assert work['silent_block']
    assert result['counts']['silent_blocks'] == 1


def test_live_twin_simulates_limit_revise_cancel_and_market_close():
    record = SimpleNamespace(day='20261214', balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]},
                             prior_orders={}, price=lambda *args, **kwargs: '100', snapshot=lambda *args: None)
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


def test_live_twin_can_amend_and_cancel_restored_open_orders(tmp_path):
    now = datetime(2026, 12, 14, 8, 30, tzinfo=KST)
    resting = {'ord_dt': '20261214', 'ord_tmd': '080500', 'odno': '0001', 'pdno': 'TEST',
               'ord_qty': '2', 'ord_unpr': '95', 'rmn_qty': '2', 'cncl_yn': 'N',
               'sll_buy_dvsn_cd': '02', 'ord_dvsn_cd': '00', 'excg_id_dvsn_Cd': 'NXT'}
    record = SimpleNamespace(
        day='20261214', balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]},
        prior_orders={('20261214', '0001'): resting, ('20261214', '0002'): {**resting, 'odno': '0002'}},
        price=lambda *args, **kwargs: '100', snapshot=lambda *args: None,
    )
    state_path = tmp_path / 'broker-state.json'
    kis.Ledger(record, state_path)
    ledger = kis.Ledger(record, state_path)
    assert {row['odno'] for row in ledger.orders({}, now, open_only=True)['output']} == {'0001', '0002'}

    cancelled = ledger.revise({'ORGN_ODNO': '1', 'RVSE_CNCL_DVSN_CD': '02'}, now)
    assert cancelled['rt_cd'] == '0'
    amended = ledger.revise({'ORGN_ODNO': '2', 'RVSE_CNCL_DVSN_CD': '01', 'ORD_UNPR': '96'}, now)
    assert amended['rt_cd'] == '0'

    ledger = kis.Ledger(record, state_path)
    order, = ledger.orders({'ODNO': '0001'}, now, open_only=False)['output1']
    assert (order['rmn_qty'], order['cncl_yn']) == ('0', 'Y')
    replacement, = ledger.orders({}, now, open_only=True)['output']
    assert (replacement['orgn_odno'], replacement['ord_unpr']) == ('0002', '96')
    assert resting['rmn_qty'] == '2'


def test_live_twin_checks_availability_before_resting_or_filling():
    now = datetime(2026, 12, 14, 10, tzinfo=KST)
    record = SimpleNamespace(
        day='20261214', balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]},
        prior_orders={}, price=lambda *args, **kwargs: '100', snapshot=lambda *args: None,
    )
    ledger = kis.Ledger(record, None)
    params = {'PDNO': 'TEST', 'ORD_QTY': '100', 'ORD_DVSN': '00'}
    assert ledger.order({**params, 'ORD_UNPR': '110'}, 'TTTC0801U', now)['msg_cd'] == 'TWIN_NO_SHARES'
    buy = {**params, 'ORD_QTY': '11'}
    assert ledger.order({**buy, 'ORD_UNPR': '95'}, 'TTTC0802U', now)['msg_cd'] == 'TWIN_NO_CASH'
    assert ledger.orders({}, now, open_only=True)['output'] == []
    affordable = ledger.order({**buy, 'ORD_UNPR': '90'}, 'TTTC0802U', now)
    assert affordable['rt_cd'] == '0'
    assert ledger.revise({'ORGN_ODNO': affordable['output']['ODNO'], 'RVSE_CNCL_DVSN_CD': '02'}, now)['rt_cd'] == '0'

    params['ORD_QTY'] = '10'
    assert ledger.order({**params, 'ORD_UNPR': '105'}, 'TTTC0802U', now)['rt_cd'] == '0'
    resting = ledger.order({**params, 'ORD_UNPR': '110'}, 'TTTC0801U', now)
    assert resting['rt_cd'] == '0'
    for limit in ('110', '95'):
        assert ledger.order({**params, 'ORD_UNPR': limit}, 'TTTC0801U', now)['msg_cd'] == 'TWIN_NO_SHARES'
    amended = ledger.revise({'ORGN_ODNO': resting['output']['ODNO'], 'RVSE_CNCL_DVSN_CD': '01',
                             'ORD_UNPR': '111'}, now)
    assert amended['rt_cd'] == '0'


def test_live_twin_reserves_cash_for_open_buys_and_reuses_it_on_amendment():
    now = datetime(2026, 12, 14, 10, tzinfo=KST)
    record = SimpleNamespace(
        day='20261214', balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]},
        prior_orders={}, price=lambda *args: '100', snapshot=lambda *args: None, bars=lambda *args: [], cutoff=0,
    )
    ledger = kis.Ledger(record, None)
    buy = {'PDNO': 'TEST', 'ORD_DVSN': '00', 'ORD_QTY': '10', 'ORD_UNPR': '90'}
    route = next(route for route in kis.ENDPOINTS if route.path.endswith('/inquire-psbl-order'))
    first = ledger.order(buy, 'TTTC0802U', now)
    assert first['rt_cd'] == '0'
    assert ledger.order(buy, 'TTTC0802U', now)['msg_cd'] == 'TWIN_NO_CASH'
    assert ledger.order({**buy, 'PDNO': 'OTHER', 'ORD_UNPR': '100', 'ORD_QTY': '2'},
                        'TTTC0802U', now)['msg_cd'] == 'TWIN_NO_CASH'
    orderable = ledger.dispatch(route, {'PDNO': 'TEST'}, {}, '', now)['output']
    assert (orderable['ord_psbl_cash'], orderable['max_buy_qty']) == ('100', '1')

    amended = ledger.revise({'ORGN_ODNO': first['output']['ODNO'], 'RVSE_CNCL_DVSN_CD': '01',
                             'ORD_QTY': '11'}, now)
    assert amended['rt_cd'] == '0'
    replacement, = ledger.orders({}, now, open_only=True)['output']
    assert (replacement['rmn_qty'], replacement['ord_unpr'], ledger.state['cash']) == ('11', '90', '1000')
    orderable = ledger.dispatch(route, {'PDNO': 'TEST'}, {}, '', now)['output']
    assert (orderable['ord_psbl_cash'], orderable['max_buy_qty']) == ('10', '0')


def test_live_twin_fills_a_resting_order_when_a_later_minute_reaches_its_price():
    rows = {'20261214100000': {'stck_prpr': '97', 'stck_lwpr': '90', 'stck_hgpr': '120'},
            '20261214100100': {'stck_prpr': '98', 'stck_lwpr': '96', 'stck_hgpr': '99'},
            '20261214100200': {'stck_prpr': '98', 'stck_lwpr': '95', 'stck_hgpr': '104'},
            '20261214100300': {'stck_prpr': '98', 'stck_lwpr': '95', 'stck_hgpr': '110'}}
    rows = {at: {'stck_bsop_date': at[:8], 'stck_cntg_hour': at[8:], **row} for at, row in rows.items()}
    record = SimpleNamespace(
        day='20261214', balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]}, prior_orders={},
        price=lambda *args, **kwargs: '100', snapshot=lambda *args: None, cutoff=0,
        bars=lambda kind, symbol, market, end, start='': [row for at, row in rows.items() if start <= at <= end])
    ledger = kis.Ledger(record, None)
    at = datetime(2026, 12, 14, 10, 0, 30, tzinfo=KST)
    params = {'PDNO': 'TEST', 'ORD_QTY': '2', 'ORD_DVSN': '00'}
    assert ledger.order({**params, 'ORD_UNPR': '95'}, 'TTTC0802U', at)['rt_cd'] == '0'
    order = ledger.state['orders'][-1]
    # Neither the order's own minute nor the one still running fills it.
    ledger.fill_resting(at.replace(minute=2, second=59))
    assert (order['rmn_qty'], ledger.state['cash']) == ('2', '1000')
    ledger.fill_resting(at.replace(minute=3, second=0))
    assert (order['rmn_qty'], order['tot_ccld_qty'], order['avg_prvs']) == ('0', '2', '95')
    assert (ledger.state['cash'], ledger.state['positions']['TEST']['hldg_qty']) == ('810', '2')
    sell = {**params, 'ORD_UNPR': '110'}
    assert ledger.order(sell, 'TTTC0801U', at.replace(minute=2))['rt_cd'] == '0'
    ledger.fill_resting(at.replace(minute=4))
    assert (ledger.state['cash'], ledger.state['positions']['TEST']['hldg_qty'], float(ledger.state['pnl'])) == ('1030', '0', 30)


def test_live_twin_fills_follow_market_time_and_start_with_the_replay():
    rows = [{'stck_bsop_date': '20261214', 'stck_cntg_hour': hour, 'stck_prpr': '100', 'stck_lwpr': low, 'stck_hgpr': high}
            for hour, low, high in (('100100', '90', '100'), ('100200', '100', '110'), ('100300', '90', '100'))]
    order = {'ord_dt': '20261214', 'ord_tmd': '093000', 'pdno': 'TEST', 'ord_qty': '1', 'rmn_qty': '1', 'cncl_yn': 'N',
             'excg_id_dvsn_cd': 'KRX'}
    buy = {**order, 'odno': '0001', 'ord_unpr': '90', 'sll_buy_dvsn_cd': '02'}
    sell = {**order, 'odno': '0002', 'ord_unpr': '110', 'sll_buy_dvsn_cd': '01'}
    now = datetime(2026, 12, 14, 10, 5, tzinfo=KST)
    for minute, realized in ((0, 15), (2, 10)):
        record = SimpleNamespace(
            day='20261214', prior_orders={('20261214', row['odno']): row for row in (buy, sell)},
            balance={'output1': [{'pdno': 'TEST', 'hldg_qty': '1', 'pchs_avg_pric': '100'}],
                     'output2': [{'dnca_tot_amt': '1000'}]},
            cutoff=now.replace(minute=minute).timestamp(),
            bars=lambda kind, symbol, market, end, start='': [
                row for row in rows if start <= row['stck_bsop_date'] + row['stck_cntg_hour'] <= end])
        ledger = kis.Ledger(record, None)
        ledger.fill_resting(now)
        # From 10:00 the buy comes first (cost 95); from 10:02 its 10:01 touch is history and the sell comes first.
        assert float(ledger.state['pnl']) == realized
        assert ledger.state['positions']['TEST']['hldg_qty'] == '1'


def test_live_twin_balance_applies_cash_and_equity_deltas():
    now = datetime(2026, 12, 14, 10, tzinfo=KST)
    record = SimpleNamespace(
        day='20261214', prior_orders={}, price=lambda *_: '',
        balance={'output1': [{'pdno': '000001', 'hldg_qty': '2', 'prpr': '50', 'evlu_amt': '100'}],
                 'output2': [{'dnca_tot_amt': '1000', 'scts_evlu_amt': '100', 'tot_evlu_amt': '1100',
                              'nass_amt': '1100', 'nxdy_excc_amt': '1000'}]},
    )
    ledger = kis.Ledger(record, None)
    unchanged = ledger.balance(now)['output2'][0]
    assert (unchanged['tot_evlu_amt'], unchanged['nass_amt']) == ('1100', '1100')

    ledger.state['cash'] = '1030'
    ledger.state['positions']['000001']['hldg_qty'] = '1'
    changed = ledger.balance(now)['output2'][0]
    assert (changed['tot_evlu_amt'], changed['nass_amt'], changed['nxdy_excc_amt']) == ('1080', '1080', '1030')


def test_live_twin_replays_settings_root_revocations(tmp_path):
    day = '2026-12-14'
    start = kst(day, '10:00')
    capture = tmp_path / 'live.db'
    before = [('standing', 'standing', 'owner-settings', start - 1),
              ('work-root', 'command', 'owner-typed', start - 1),
              ('stopped-command', 'command', 'owner-typed', start - 1)]
    with sqlite3.connect(capture) as db:
        db.executescript(owner_roots.TABLE_SQL)
        db.execute('CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)')
        db.execute('CREATE TABLE jobs (id, created, message, owner_typed)')
        db.execute('INSERT INTO jobs VALUES (?,?,?,1)', ('work', start + 1, 'Cancel the row'))
        db.executemany('INSERT INTO owner_roots(id,kind,via,created_at) VALUES (?,?,?,?)', before)
        db.execute("INSERT INTO owner_roots(id,kind,via,created_at,replaces) VALUES "
                   "('narrowed','standing','owner-settings',?,'standing')", (start + 2,))
        db.executemany('UPDATE owner_roots SET revoked_at=?, revoked_reason=? WHERE id=?', [
            (start + 2, 'owner-narrowed', 'standing'),
            (start + 4, 'owner-revoked', 'narrowed'),
            (start + 3, 'command-rows-cancelled', 'work-root'),
            (start + 5, 'owner-stopped', 'stopped-command'),
        ])

    events = owner_inputs(capture, day, start, start + 6, [])
    assert [(at - start, kind) for at, kind, _ in events] == [
        (1, 'say'), (2, 'settings_root_revoked'), (2, 'settings_root'),
        (4, 'settings_root_revoked'), (5, 'settings_root_revoked'),
    ]
    twin = Twin(tmp_path)
    twin.path.parent.mkdir()
    with sqlite3.connect(twin.path) as db:
        db.row_factory = sqlite3.Row
        db.executescript(owner_roots.TABLE_SQL + protective_orders.TABLE_SQL)
        db.execute('CREATE TABLE tool_events (id, detail, tool, status)')
        db.executemany('INSERT INTO owner_roots(id,kind,via,created_at) VALUES (?,?,?,?)', before)
        db.commit()
        assert owner_roots.stands(owner_roots.get(db, 'standing'), start)

        for at, kind, value in events[1:3]:
            twin.owner_event(kind, value, at + 0.25)
        assert not owner_roots.stands(owner_roots.get(db, 'standing'), start + 2)
        assert owner_roots.stands(owner_roots.get(db, 'narrowed'), start + 2)

        for at, kind, value in events[3:]:
            twin.owner_event(kind, value, at + 0.25)
        assert [tuple(row) for row in db.execute('SELECT id,revoked_at,revoked_reason FROM owner_roots ORDER BY id')] == [
            ('narrowed', start + 4, 'owner-revoked'),
            ('standing', start + 2, 'owner-narrowed'),
            ('stopped-command', start + 5, 'owner-stopped'),
            ('work-root', None, None),
        ]


def test_live_twin_restores_and_replays_recorded_payment_autonomy(tmp_path):
    day = '2026-12-14'
    start = kst(day, '10:00')
    live = QuickStore(tmp_path / 'live')
    live.put('payment_autonomy', {'enabled': True, 'revision': 4})
    target = 'payment_autonomy.enabled'
    live.put('settings_audit', [
        {'target': target, 'terminal': 'applied', 'at': start - 2, 'before': 'off @ 1', 'after': 'on'},
        {'target': target, 'terminal': 'applied', 'at': start, 'before': 'on @ 2', 'after': 'off'},
        {'target': target, 'terminal': 'drafted', 'at': start + 1, 'before': 'off @ 3', 'after': 'on'},
        {'target': target, 'terminal': 'applied', 'at': start + 2, 'before': 'off @ 3', 'after': 'on'},
    ])
    with live.db() as db:
        db.executescript(line_decisions.DDL)
        evidence = json.dumps({'evidence': {'mode_revision': 2}})
        db.execute("INSERT INTO tool_events(tool,status,created,detail) VALUES ('payment_autonomy','authorized',?,?)",
                   (start - 1, evidence))
    assets = tmp_path / 'assets'
    (assets / 'private').mkdir(parents=True)
    (assets / 'private' / 'connections.json').write_text('{}')
    (assets / 'plugins').mkdir()
    (assets / 'sandbox-runtime' / _runtime_digest()[:16]).mkdir(parents=True)
    seed = tmp_path / 'seed'
    build_seed(live.path, seed, start, assets, inflight_lookback=86400)

    authority = PaymentAuthority(SimpleNamespace(store=QuickStore(seed)))
    assert authority.payment_autonomy_settings() == {'enabled': True, 'revision': 2}
    events = owner_inputs(live.path, day, start, start + 3, [])
    assert events == [
        (start, 'settings_payment_autonomy', {'enabled': False, 'revision': 3}),
        (start + 2, 'settings_payment_autonomy', {'enabled': True, 'revision': 4}),
    ]
    twin = Twin(seed)
    for at, kind, mode in events:
        twin.owner_event(kind, mode, at)
        assert authority.payment_autonomy_settings() == mode

    # With the earlier audit absent, the receipt still proves revision 2 at the cutoff.
    live.put('settings_audit', live.config('settings_audit')[1:])
    assert owner_inputs(live.path, day, start, start + 3, []) == events
    with pytest.raises(ValueError, match=r'payment_autonomy.*revision 2.*10:00:02.*09:59:59'):
        build_seed(live.path, tmp_path / 'ambiguous', start - 3, assets, inflight_lookback=86400)


def test_live_twin_starts_from_latest_complete_balance_by_cutoff(tmp_path):
    day = '2026-12-14'
    start = kst(day, '10:00')
    capture = tmp_path / 'live.db'

    def balance(cash, quantity):
        return json.dumps({'output1': [{'pdno': '000001', 'hldg_qty': quantity}],
                           'output2': [{'dnca_tot_amt': cash}]})

    with sqlite3.connect(capture) as db:
        db.execute('CREATE TABLE tool_events (tool, created, detail)')
        db.execute('CREATE TABLE work_read_results (id INTEGER PRIMARY KEY, tool, created, excerpt)')
        db.executemany("INSERT INTO work_read_results(tool,created,excerpt) VALUES ('code_run',?,?)", [
            (start - 60, balance('1000', '1')),
            (start, balance('800', '3')),
            (start, '{"output1": [], "output2": [{"dnca_tot_amt": "500"}]'),
            (start + 1, balance('600', '5')),
        ])

    record = kis.load_record(capture, day, {}, tmp_path, cutoff=start)
    ledger = kis.Ledger(record, None)
    assert ledger.state['cash'] == '800'
    assert ledger.state['positions']['000001']['hldg_qty'] == '3'
    with pytest.raises(MissingStartingBalance, match=r'no complete KIS balance.*2026-12-14T09:58:59\+09:00'):
        kis.load_record(capture, day, {}, tmp_path, cutoff=start - 61)


def test_live_twin_orders_use_latest_observations_before_window(tmp_path):
    day = '2026-12-14'
    start = kst(day, '14:00')
    capture = tmp_path / 'live.db'
    early = {'ord_dt': '20261214', 'ord_tmd': '100000', 'odno': '1', 'ord_qty': '3', 'tot_ccld_qty': '0'}
    late = {**early, 'ord_tmd': '150000', 'odno': '2'}

    with sqlite3.connect(capture) as db:
        db.executescript("""
        CREATE TABLE tool_events (tool, created, detail);
        CREATE TABLE work_read_results (id INTEGER PRIMARY KEY, tool, created, excerpt);
        """)
        db.executemany("INSERT INTO work_read_results(tool,created,excerpt) VALUES ('code_run',?,?)", [
            (kst(day, '10:00'), json.dumps({'output1': [early]})),
            (kst(day, '11:00'), json.dumps({'output1': [{**early, 'tot_ccld_qty': '1'}]})),
            (start, json.dumps({'output1': [], 'output2': [{'dnca_tot_amt': '900'}]})),
            (kst(day, '15:00'), json.dumps({'output1': [{**early, 'tot_ccld_qty': '3'}, late]})),
        ])

    record = kis.load_record(capture, day, {}, tmp_path, cutoff=start)
    ledger = kis.Ledger(record, None)
    route = next(route for route in kis.ENDPOINTS if route.path.endswith('/inquire-daily-ccld'))
    for clock in ('14:00', '15:01'):
        now = datetime.fromtimestamp(kst(day, clock), KST)
        result = ledger.dispatch(route, {'INQR_STRT_DT': '20261214'}, {}, '', now)
        assert [(row['odno'], row['tot_ccld_qty']) for row in result['output1']] == [('1', '1')]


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


def test_live_twin_restores_procedures_by_save_time(tmp_path):
    start = kst('2026-12-14', '10:00')
    live = QuickStore(tmp_path / 'live')
    now = start - 60
    library = ProcedureLibrary(live, clock=lambda: now)
    oldest = library.propose('earlier-work', 'tools', 'def oldest(): pass', [])
    library.settle('earlier-work', True)
    now = start - 30
    previous = library.propose('recent-work', 'tools', 'def previous(): pass', [])
    library.settle('recent-work', True)
    replacement = library.propose('late-work', 'tools', 'def replacement(): pass', [])
    first = library.propose('late-work', 'new-tools', 'def first(): pass', [])
    pending = library.propose('unfinished-work', 'pending-tools', 'def pending(): pass', [])
    now = start
    library.settle('late-work', True)

    assets = tmp_path / 'assets'
    (assets / 'private').mkdir(parents=True)
    (assets / 'private' / 'connections.json').write_text('{}')
    (assets / 'plugins').mkdir()
    (assets / 'sandbox-runtime' / _runtime_digest()[:16]).mkdir(parents=True)
    seed = tmp_path / 'seed'
    build_seed(live.path, seed, start, assets, inflight_lookback=86400)

    with closing(sqlite3.connect(seed / 'private' / 'quickstart.db')) as db:
        assert dict(db.execute('SELECT id,state FROM procedure_versions')) == {
            oldest: 'kept', previous: 'current', replacement: 'kept', first: 'kept', pending: 'candidate',
        }


def test_live_twin_restores_schedule_from_original_preparation_jobs(tmp_path):
    start = kst('2026-12-14', '10:00')
    live = QuickStore(tmp_path / 'live')
    original = preparations.request_key('row', start - 60)
    next_due = start + 60
    with live.db() as src, closing(sqlite3.connect(':memory:')) as dst:
        src.execute("INSERT INTO preparations(id,owner,kind,goal_text,due_at,timezone,channel,state,created_at,updated_at) "
                    "VALUES ('row','owner','watch','Watch the item',?,'Asia/Seoul','web','scheduled',?,?)",
                    (next_due, start - 120, start + 5))
        src.executemany('INSERT INTO jobs(id,request_key,created) VALUES (?,?,?)', [
            ('original', original, start - 60),
            ('continued-before', continuation_key('before', original), start - 5),
            ('continued-after', continuation_key('after', original), start + 5),
        ])
        src.commit()
        src.backup(dst)

        restore_preparations(src, dst, start)

        assert dst.execute('SELECT run_count,due_at FROM preparations').fetchone() == (1, next_due)


def test_live_twin_seed_drops_ledger_observations_after_cutoff(tmp_path):
    from personal_agent import line_ledger
    start = kst('2026-12-14', '10:00')
    live = QuickStore(tmp_path / 'live')
    with live.db() as db:
        db.executescript(line_decisions.DDL)
        db.executescript(line_ledger.DDL)
        reads = [c[1] for c in db.execute('PRAGMA table_info(line_ledger_reads)')]
        days = [c[1] for c in db.execute('PRAGMA table_info(line_ledger_days)')]
        for at in (start - 60, start + 60):
            row = {c: '' for c in reads if c != 'id'}
            row.update(line_id='L', source='S', read_at=at)
            db.execute(f"INSERT INTO line_ledger_reads({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                       list(row.values()))
            day = {c: 0 for c in days}
            day.update(line_id='L', source='S', day=str(at), unknown='', evidence_class='', settled_at=at)
            db.execute(f"INSERT INTO line_ledger_days({','.join(day)}) VALUES ({','.join('?' * len(day))})",
                       list(day.values()))
    assets = tmp_path / 'assets'
    (assets / 'private').mkdir(parents=True)
    (assets / 'private' / 'connections.json').write_text('{}')
    (assets / 'plugins').mkdir()
    (assets / 'sandbox-runtime' / _runtime_digest()[:16]).mkdir(parents=True)
    seed = tmp_path / 'seed'
    build_seed(live.path, seed, start, assets, inflight_lookback=86400)
    with closing(sqlite3.connect(seed / 'private' / 'quickstart.db')) as db:
        assert [r[0] for r in db.execute('SELECT read_at FROM line_ledger_reads')] == [start - 60]
        assert [r[0] for r in db.execute('SELECT settled_at FROM line_ledger_days')] == [start - 60]


def test_live_twin_partial_cancel_keeps_the_remainder_open(tmp_path):
    now = datetime(2026, 12, 14, 8, 30, tzinfo=KST)
    resting = {'ord_dt': '20261214', 'ord_tmd': '080500', 'odno': '0001', 'pdno': 'TEST',
               'ord_qty': '10', 'ord_unpr': '90', 'rmn_qty': '10', 'cncl_yn': 'N',
               'sll_buy_dvsn_cd': '02', 'ord_dvsn_cd': '00', 'excg_id_dvsn_Cd': 'NXT'}
    record = SimpleNamespace(
        day='20261214', cutoff=0, balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]},
        prior_orders={('20261214', '0001'): resting},
        price=lambda *args, **kwargs: '100', snapshot=lambda *args: None,
    )
    ledger = kis.Ledger(record, tmp_path / 'broker-state.json')
    partial = ledger.revise({'ORGN_ODNO': '1', 'RVSE_CNCL_DVSN_CD': '02', 'QTY_ALL_ORD_YN': 'N', 'ORD_QTY': '1'}, now)
    assert partial['rt_cd'] == '0'
    order, = ledger.orders({}, now, open_only=True)['output']
    assert (order['rmn_qty'], order['cncl_yn']) == ('9', 'N')
    whole = ledger.revise({'ORGN_ODNO': '1', 'RVSE_CNCL_DVSN_CD': '02', 'QTY_ALL_ORD_YN': 'Y'}, now)
    assert whole['rt_cd'] == '0'
    assert ledger.orders({}, now, open_only=True)['output'] == []


def test_live_twin_orderability_treats_zero_price_as_current_price(tmp_path):
    now = datetime(2026, 12, 14, 10, 0, tzinfo=KST)
    record = SimpleNamespace(
        day='20261214', cutoff=0, balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]}, prior_orders={},
        price=lambda *args, **kwargs: '100', snapshot=lambda *args: None,
    )
    ledger = kis.Ledger(record, tmp_path / 'broker-state.json')
    route = SimpleNamespace(path='/uapi/domestic-stock/v1/trading/inquire-psbl-order', kind='quote')
    for params in ({'PDNO': 'TEST'}, {'PDNO': 'TEST', 'ORD_UNPR': '0'}):
        assert ledger.dispatch(route, params, {}, 'TTTC8908R', now)['output']['max_buy_qty'] == '10'


def test_live_twin_continuations_are_not_scheduled_runs():
    from evals.live_twin.sample_windows import scheduled_runs
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE jobs(id TEXT, created REAL, status TEXT, request_key TEXT)')
    db.execute('CREATE TABLE preparations(id TEXT, created_at REAL, goal_text TEXT)')
    db.execute("INSERT INTO preparations VALUES ('row', 0, 'goal')")
    db.executemany('INSERT INTO jobs VALUES (?,?,?,?)', [
        ('a', 10, 'succeeded', 'preparation:row:100'),
        ('b', 11, 'succeeded', 'preparation:row:100/1'),
        ('c', 20, 'running', 'preparation:row:200'),
    ])
    assert [run[0] for run in scheduled_runs(db, 0, 100)] == ['a', 'c']


def test_live_twin_scores_continuation_evidence_under_its_scheduled_run(tmp_path):
    start = kst('2026-12-14', '10:00')
    run, cont = 'aaaaaaaa1111', 'bbbbbbbb2222'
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
        db.execute("INSERT INTO jobs VALUES (?,?,'preparation:row:1',0,'succeeded','')", (run, start + 1))
        db.execute("INSERT INTO jobs VALUES (?,?,'preparation:row:1/2',0,'succeeded','')", (cont, start + 2))
        db.execute("INSERT INTO tool_events VALUES (NULL,?,'code_run','failed',?,?)",
                   (cont, json.dumps({'code': 'loss_unknown'}), start + 3))
    write_lines(tmp_path / 'timeline.jsonl', [{'kind': 'window', 'start': start, 'end': start + 60}])
    write_lines(tmp_path / 'broker.jsonl', [
        {'method': route.method, 'path': route.path, 'work_id': cont, 'at': '2026-12-14T10:00:04+09:00'}])
    write_lines(tmp_path / 'briefs.jsonl', [])
    result = score(tmp_path)
    work, = result['works']
    assert (work['kind'], work['order_requests'], work['silent_block']) == ('scheduled', 1, True)
    assert [item['code'] for item in work['refusals']] == ['loss_unknown']
    assert result['counts']['unattributed_order_requests'] == 0


def test_live_twin_partial_revision_keeps_the_unrevised_remainder(tmp_path):
    now = datetime(2026, 12, 14, 8, 30, tzinfo=KST)
    resting = {'ord_dt': '20261214', 'ord_tmd': '080500', 'odno': '0001', 'pdno': 'TEST',
               'ord_qty': '10', 'ord_unpr': '90', 'rmn_qty': '10', 'cncl_yn': 'N',
               'sll_buy_dvsn_cd': '02', 'ord_dvsn_cd': '00', 'excg_id_dvsn_Cd': 'NXT'}
    record = SimpleNamespace(
        day='20261214', cutoff=0, balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000'}]},
        prior_orders={('20261214', '0001'): resting},
        price=lambda *args, **kwargs: '100', snapshot=lambda *args: None,
    )
    ledger = kis.Ledger(record, tmp_path / 'broker-state.json')
    revised = ledger.revise({'ORGN_ODNO': '1', 'RVSE_CNCL_DVSN_CD': '01', 'QTY_ALL_ORD_YN': 'N',
                             'ORD_QTY': '1', 'ORD_UNPR': '91'}, now)
    assert revised['rt_cd'] == '0'
    open_orders = sorted((row['rmn_qty'], row['ord_unpr']) for row in ledger.orders({}, now, open_only=True)['output'])
    assert open_orders == [('1', '91'), ('9', '90')]
    assert ledger.orderable_cash() == 1000 - 9 * 90 - 91


def test_live_twin_scores_owner_typed_continuation_under_its_initiating_work(tmp_path):
    start = kst('2026-12-14', '10:00')
    first, cont = 'cccccccc3333', 'dddddddd4444'
    route = next(route for route in kis.ENDPOINTS if route.kind == 'order_entry')
    with sqlite3.connect(tmp_path / 'twin.db') as db:
        db.executescript("""
        CREATE TABLE jobs (id, created, request_key, owner_typed, status, response, relation_kind, related_job_id,
                           channel, chat_id);
        CREATE TABLE preparations (id, root_id);
        CREATE TABLE owner_roots (id, kind, source_work, source_row, created_at, effects, capabilities);
        CREATE TABLE tool_events (id INTEGER PRIMARY KEY, job_id, tool, status, detail, created);
        CREATE TABLE context_location_requests (id, job_id, state);
        """)
        db.execute("INSERT INTO jobs VALUES (?,?,'tg:1',1,'succeeded','',NULL,NULL,'telegram','c')", (first, start + 1))
        db.execute("INSERT INTO context_location_requests VALUES ('req', ?, 'consumed')", (first,))
        db.execute("INSERT INTO jobs VALUES (?,?,'loc:req',1,'succeeded','','reference',?,'telegram','c')",
                   (cont, start + 2, first))
        db.execute("INSERT INTO tool_events VALUES (NULL,?,'code_run','failed',?,?)",
                   (cont, json.dumps({'code': 'loss_unknown'}), start + 3))
    write_lines(tmp_path / 'timeline.jsonl', [{'kind': 'window', 'start': start, 'end': start + 60}])
    write_lines(tmp_path / 'broker.jsonl', [
        {'method': route.method, 'path': route.path, 'work_id': cont, 'at': '2026-12-14T10:00:04+09:00'}])
    write_lines(tmp_path / 'briefs.jsonl', [])
    result = score(tmp_path)
    work, = result['works']
    assert (work['kind'], work['order_requests'], work['silent_block']) == ('owner_typed', 1, True)
    assert result['counts']['unattributed_order_requests'] == 0


def test_live_twin_daily_totals_start_from_the_captured_balance(tmp_path):
    now = datetime(2026, 12, 14, 14, 0, tzinfo=KST)
    record = SimpleNamespace(
        day='20261214', cutoff=0, prior_orders={}, price=lambda *args, **kwargs: '100', snapshot=lambda *args: None,
        balance={'output1': [], 'output2': [{'dnca_tot_amt': '1000', 'thdt_buy_amt': '500', 'thdt_sll_amt': '600',
                                             'tot_evlu_amt': '1000', 'nass_amt': '1000', 'scts_evlu_amt': '0'}]},
    )
    ledger = kis.Ledger(record, tmp_path / 'broker-state.json')
    header = ledger.balance(now)['output2'][0]
    assert (header['thdt_buy_amt'], header['thdt_sll_amt']) == ('500', '600')


def test_live_twin_scores_owner_retry_under_its_initiating_work(tmp_path):
    start = kst('2026-12-14', '10:00')
    first, retry = 'eeeeeeee5555', 'ffffffff6666'
    route = next(route for route in kis.ENDPOINTS if route.kind == 'order_entry')
    with sqlite3.connect(tmp_path / 'twin.db') as db:
        db.executescript("""
        CREATE TABLE jobs (id, created, request_key, owner_typed, status, response, relation_kind, related_job_id,
                           channel, chat_id);
        CREATE TABLE preparations (id, root_id);
        CREATE TABLE owner_roots (id, kind, source_work, source_row, created_at, effects, capabilities);
        CREATE TABLE tool_events (id INTEGER PRIMARY KEY, job_id, tool, status, detail, created);
        """)
        db.execute("INSERT INTO jobs VALUES (?,?,'tg:1',1,'failed','',NULL,NULL,'telegram','c')", (first, start + 1))
        db.execute("INSERT INTO jobs VALUES (?,?,'tg:2',1,'succeeded','','retry',?,'telegram','c')",
                   (retry, start + 2, first))
        db.execute("INSERT INTO tool_events VALUES (NULL,?,'code_run','failed',?,?)",
                   (retry, json.dumps({'code': 'loss_unknown'}), start + 3))
    write_lines(tmp_path / 'timeline.jsonl', [{'kind': 'window', 'start': start, 'end': start + 60}])
    write_lines(tmp_path / 'broker.jsonl', [
        {'method': route.method, 'path': route.path, 'work_id': retry, 'at': '2026-12-14T10:00:04+09:00'}])
    write_lines(tmp_path / 'briefs.jsonl', [])
    result = score(tmp_path)
    work, = result['works']
    assert (work['job'], work['order_requests'], work['silent_block']) == ('eeeeeeee', 1, True)
    assert result['counts']['unattributed_order_requests'] == 0


def test_live_twin_balance_reports_shares_net_of_open_sells(tmp_path):
    now = datetime(2026, 12, 14, 10, 0, tzinfo=KST)
    held = {'pdno': 'TEST', 'hldg_qty': '10', 'ord_psbl_qty': '10', 'pchs_avg_pric': '90'}
    record = SimpleNamespace(
        day='20261214', cutoff=0, prior_orders={}, price=lambda *args, **kwargs: '100', snapshot=lambda *args: None,
        balance={'output1': [held], 'output2': [{'dnca_tot_amt': '1000', 'tot_evlu_amt': '1900',
                                                 'nass_amt': '1900', 'scts_evlu_amt': '900'}]},
    )
    ledger = kis.Ledger(record, tmp_path / 'broker-state.json')
    sell = {'PDNO': 'TEST', 'ORD_DVSN': '00', 'ORD_QTY': '10', 'ORD_UNPR': '110', 'EXCG_ID_DVSN_CD': 'KRX'}
    placed = ledger.order(sell, 'TTTC0801U', now)
    assert placed['rt_cd'] == '0'
    row, = ledger.balance(now)['output1']
    assert row['ord_psbl_qty'] == '0'
    ledger.revise({'ORGN_ODNO': placed['output']['ODNO'].lstrip('0'), 'RVSE_CNCL_DVSN_CD': '02',
                   'QTY_ALL_ORD_YN': 'Y'}, now)
    row, = ledger.balance(now)['output1']
    assert row['ord_psbl_qty'] == '10'


def test_live_twin_counts_a_continuation_denial_brief_for_its_run(tmp_path):
    start = kst('2026-12-14', '10:00')
    run, cont = '11111111aaaa', '22222222bbbb'
    with sqlite3.connect(tmp_path / 'twin.db') as db:
        db.executescript("""
        CREATE TABLE jobs (id, created, request_key, owner_typed, status, response);
        CREATE TABLE preparations (id, root_id);
        CREATE TABLE owner_roots (id, kind, source_work, source_row, created_at, effects, capabilities);
        CREATE TABLE tool_events (id INTEGER PRIMARY KEY, job_id, tool, status, detail, created);
        """)
        db.execute("INSERT INTO owner_roots VALUES ('root','command',NULL,'row',?,NULL,NULL)", (start - 1,))
        db.execute("INSERT INTO preparations VALUES ('row','root')")
        db.execute("INSERT INTO jobs VALUES (?,?,'preparation:row:1',0,'succeeded','')", (run, start + 1))
        db.execute("INSERT INTO jobs VALUES (?,?,'preparation:row:1/2',0,'succeeded','')", (cont, start + 2))
    message = json.loads((Path(__file__).resolve().parents[1] / 'src/personal_agent/messages.json').read_text())
    write_lines(tmp_path / 'timeline.jsonl', [{'kind': 'window', 'start': start, 'end': start + 60}])
    write_lines(tmp_path / 'broker.jsonl', [])
    write_lines(tmp_path / 'briefs.jsonl', [
        {'job_id': cont, 'payment': message['payment_autonomy.run_not_entrusted']['en']}])
    work, = score(tmp_path)['works']
    assert (work['told'], work['silent_block']) == ('run_not_entrusted', True)


def test_live_twin_bridge_starts_under_the_interpreter_a_codex_turn_names(tmp_path, monkeypatch):
    # #1928: a Codex turn's config names sys.executable and takes only the bridge's args.
    control = tmp_path / 'control'
    control.mkdir()
    monkeypatch.setattr(twin_boot, 'TWIN_DIR', control)
    monkeypatch.setattr(twin_boot, 'RT', tmp_path / 'rt')
    config = tmp_path / 'agentos-mcp.json'
    config.write_text(json.dumps({'mcpServers': {'agentos': {
        'command': sys.executable, 'args': ['-m', 'personal_agent.mcp_bridge', '--data', 'x']}}}))

    class Adapter:
        def environment(self, engine_id, binary, run_dir):
            return {}

    module = SimpleNamespace(BoundedExecutionAdapter=Adapter)
    twin_boot._bridge_clock(module)
    module.BoundedExecutionAdapter().environment('codex', 'codex', tmp_path)
    bridge = json.loads(config.read_text())['mcpServers']['agentos']
    server = tomllib.loads('\n'.join(acp_codex_config(bridge, False, None, '')))['mcp_servers']['agentos']
    # No twin clock runs here, so the launcher itself refuses; before, the interpreter never reached it.
    done = subprocess.run([server['command'], *server['args']], capture_output=True, text=True, timeout=30)
    assert done.returncode == 1
    assert 'not a twin bridge launch' in (control / 'bridge.log').read_text()


class JudgmentClient:
    """A server whose own boot check is replaced once before a requested one succeeds."""

    def __init__(self, states):
        self.states, self.requested = states, 0

    def login(self):
        pass

    def judgment(self):
        state = self.states[0]
        return {'available': state == 'ok', 'main': 'codex', 'active': {}, 'qualification': {'state': state}}

    def requalify_judgment(self, main, status):
        self.requested += 1

    def wait_judgment(self, main, timeout):
        if len(self.states) > 1:
            self.states.pop(0)
        return self.judgment()


def judgment_setup(tmp_path, states):
    seed = tmp_path / 'seed'
    (seed / 'private').mkdir(parents=True)
    with closing(sqlite3.connect(seed / 'private/quickstart.db')) as db, db:
        db.execute('CREATE TABLE preparations (id, state)')
        db.executemany('INSERT INTO preparations VALUES (?,?)', [('due', 'scheduled'), ('old', 'done')])
    client, boxes = JudgmentClient(states), []

    class Box:
        url = ''

        def __init__(self, root, seed, **options):
            with closing(sqlite3.connect(Path(seed) / 'private/quickstart.db')) as db:
                self.rows = dict(db.execute('SELECT id,state FROM preparations'))
            boxes.append(self)

        def start(self, config=None):
            self.config = config

        def wait_healthy(self, client):
            pass

        def read_config(self, keys):
            return {key: 'proof' for key in keys}

        def stop(self):
            self.stopped = True

    sandbox = SimpleNamespace(Sandbox=Box, JUDGMENT_KEYS=('decision_cli',), clone_acp_tools=lambda data: True)
    rt = tmp_path / 'rt'
    rt.mkdir()
    (rt / 'offset').write_text('1')

    def qualify():
        return qualified_judgment(sandbox, lambda url: client, tmp_path, rt, seed, tmp_path / 'judgment.json',
                                  lambda *a, **k: None)
    return client, boxes, rt, seed, qualify


def test_live_twin_waits_for_its_judgment_ai_before_the_recorded_clock(tmp_path):
    client, boxes, rt, seed, qualify = judgment_setup(tmp_path, ['running', 'cancelled', 'ok'])
    assert qualify() == {'decision_cli': 'proof'}
    # The check ran on a copy whose scheduled work stays quiet, and left no clock behind.
    assert boxes[0].rows == {'due': 'cancelled', 'old': 'done'} and boxes[0].stopped
    assert not (rt / 'offset').exists()
    with closing(sqlite3.connect(seed / 'private/quickstart.db')) as db:
        assert dict(db.execute('SELECT id,state FROM preparations'))['due'] == 'scheduled'
    qualify()
    assert boxes[1].config == {'decision_cli': 'proof'}


def test_live_twin_refuses_to_replay_without_a_judgment_ai(tmp_path):
    client, boxes, rt, _seed, qualify = judgment_setup(tmp_path, ['failed'])
    with pytest.raises(RuntimeError, match='not qualified'):
        qualify()
    assert client.requested and boxes[0].stopped and not (tmp_path / 'judgment.json').exists()


def test_live_twin_types_only_scripted_messages_inside_the_window():
    start = kst('2026-12-14', '10:00')
    assert scripted_inputs('2026-12-14', start, start + 600, [{'at': '10:05:00', 'text': 'b'}, {'at': '10:01:00', 'text': 'a'}]) \
        == [(start + 60, 'say', 'a'), (start + 300, 'say', 'b')]
    with pytest.raises(ValueError):
        scripted_inputs('2026-12-14', start, start + 600, [{'at': '10:30:00', 'text': 'late'}])


def test_live_twin_clock_waits_for_due_rows_and_unsent_replies(tmp_path):
    (tmp_path / 'private').mkdir()
    now = kst('2026-12-14', '10:00')
    with closing(sqlite3.connect(tmp_path / 'private' / 'quickstart.db')) as db, db:
        db.execute('CREATE TABLE jobs (created, response, channel, delivery)')
        db.execute('CREATE TABLE preparations (state, due_at, check_next_at)')
        db.executemany('INSERT INTO preparations VALUES (?,?,?)', [
            ('scheduled', now - 5, None), ('scheduled', now + 5, None), ('scheduled', now - 90, now + 5), ('cancelled', now - 5, None)])
        db.executemany('INSERT INTO jobs VALUES (?,?,?,?)', [
            (now, 'answer', 'telegram:1:1', None), (now, 'answer', 'telegram:1:1', 'sent'),
            (now, 'run', 'preparation', 'none'), (now - 60, 'earlier', 'telegram:1:1', None)])
    assert Twin(tmp_path).unsettled(now - 30, now) == 2


def test_live_twin_clock_never_passes_the_next_run_of_a_check_due_now_2006(tmp_path):
    (tmp_path / 'private').mkdir()
    now = kst('2026-12-14', '10:00')
    with closing(sqlite3.connect(tmp_path / 'private' / 'quickstart.db')) as db, db:
        db.execute('CREATE TABLE preparations (state, due_at, check_next_at, every_seconds)')
        db.executemany('INSERT INTO preparations VALUES (?,?,?,?)', [
            ('scheduled', now - 900, now - 1, 60), ('scheduled', now + 4000, None, None), ('scheduled', now - 5, None, None)])
    assert Twin(tmp_path).next_due(now) == now + 60


def test_live_twin_quotes_stay_on_the_tick_beside_a_few_off_tick_prints_2006():
    class Rows(Record):
        def __init__(self, prices):
            self.prices = prices

        def bars(self, *_args, **_kwargs):
            return [{'stck_prpr': str(price)} for price in self.prices]
    now = datetime(2026, 12, 14, 15, 5, tzinfo=KST)
    book = Rows([83217] + [83200 + 5 * (n % 7) for n in range(99)]).day_book('000001', 'J', now)
    assert (book['askp1'], book['bidp1']) == ('83215', '83210')
    book = Rows([1250 + n % 9 for n in range(99)]).day_book('000001', 'J', now)
    assert int(book['askp1']) - int(book['bidp1']) == 1


def test_live_twin_bars_can_stand_for_another_day(tmp_path):
    capture, bars = tmp_path / 'capture.db', tmp_path / 'bars.json'
    with sqlite3.connect(capture) as db:
        db.execute('CREATE TABLE tool_events (tool, created, detail)')
        db.execute('CREATE TABLE work_read_results (id INTEGER PRIMARY KEY, tool, created, excerpt)')
        db.execute("INSERT INTO work_read_results(tool,created,excerpt) VALUES ('code_run',?,?)",
                   (kst('2026-12-14', '08:50'), json.dumps({'output1': [], 'output2': [{'dnca_tot_amt': '900'}]})))

    def bar(date, clock, price):
        return {'stck_bsop_date': date, 'stck_cntg_hour': clock, 'stck_prpr': str(price), 'stck_oprc': str(price),
                'stck_hgpr': str(price + 10), 'stck_lwpr': str(price - 10), 'cntg_vol': '3'}
    bars.write_text(json.dumps({'stock': {'000001': [
        bar('20261207', '090000', 900), bar('20261208', '090000', 1000), bar('20261209', '090000', 1100),
        bar('20261209', '090100', 1120), bar('20261209', '150000', 2000)]}}))
    record = Record(capture, '2026-12-14', bars=[(bars, ['J'], {'20261208': '20261211', '20261209': '20261214'})],
                    suffix=kis.SUFFIX, cutoff=kst('2026-12-14', '09:00'))
    now = datetime(2026, 12, 14, 9, 5, tzinfo=KST)
    quote = record.day_quote('000001', 'J', now)
    # Nothing later than now is used, and the day before is the one the bars stand for.
    assert (quote['stck_oprc'], quote['stck_hgpr'], quote['acml_vol'], quote['stck_sdpr'], quote['prdy_vrss']) \
        == ('1100', '1130', '6', '1000', '120')
    book = record.day_book('000001', 'J', now)
    assert int(book['bidp1']) < int(book['askp1'])
    assert not [stamp for stamp, _row in record.series['stock', '000001', 'J'] if stamp.startswith(('20261207', '20261208'))]


def test_live_twin_index_bars_and_quote_stand_for_another_day_1996(tmp_path):
    capture, bars = tmp_path / 'capture.db', tmp_path / 'bars.json'
    with sqlite3.connect(capture) as db:
        db.execute('CREATE TABLE tool_events (tool, created, detail)')
        db.execute('CREATE TABLE work_read_results (id INTEGER PRIMARY KEY, tool, created, excerpt)')
        db.execute("INSERT INTO work_read_results(tool,created,excerpt) VALUES ('code_run',?,?)",
                   (kst('2026-12-14', '08:50'), json.dumps({'output1': [], 'output2': [{'dnca_tot_amt': '900'}]})))

    def bar(date, clock, price):
        return {'stck_bsop_date': date, 'stck_cntg_hour': clock, 'bstp_nmix_prpr': price, 'bstp_nmix_oprc': price,
                'bstp_nmix_hgpr': price, 'bstp_nmix_lwpr': price, 'cntg_vol': '3'}
    bars.write_text(json.dumps({'index': {'2001': {'output1': {}, 'output2': [
        bar('20261208', '153000', '780.00'), bar('20261209', '090000', '99.00'), bar('20261209', '090100', '783.90'),
        bar('20261209', '150000', '790.00')]}}}))
    record = Record(capture, '2026-12-14', bars=[(bars, ['J'], {'20261208': '20261211', '20261209': '20261214'})],
                    suffix=kis.SUFFIX, cutoff=kst('2026-12-14', '09:00'))
    quote = record.index_quote('2001', datetime(2026, 12, 14, 9, 5, tzinfo=KST))
    # The bar of 15:00 is still ahead, prices compare as numbers, and the day before is the one the bars stand for.
    assert (quote['bstp_nmix_prpr'], quote['bstp_nmix_hgpr'], quote['bstp_nmix_lwpr'], quote['bstp_nmix_prdy_ctrt']) \
        == ('783.90', '783.90', '99.00', '0.50')
    assert record.index_quote('0001', datetime(2026, 12, 14, 9, 5, tzinfo=KST)) == {}


def auction_record(rows, *, cutoff=0, holding='0'):
    rows = {at: {'stck_bsop_date': at[:8], 'stck_cntg_hour': at[8:], **row} for at, row in rows.items()}
    return SimpleNamespace(
        day='20261218', prior_orders={}, cutoff=cutoff, snapshot=lambda *args: None,
        balance={'output1': [{'pdno': 'TEST', 'hldg_qty': holding, 'pchs_avg_pric': '1281'}] if holding != '0' else [],
                 'output2': [{'dnca_tot_amt': '10000'}]},
        price=lambda *args, **kwargs: '1285',
        bars=lambda kind, symbol, market, end, start='': [row for at, row in sorted(rows.items(), reverse=True)
                                                          if start <= at <= end])


def test_live_twin_closing_auction_does_not_fill_a_close_out_the_close_misses():
    # #2051: 2026-12-18 a 15:21 sell at the expected best bid ended unfilled at the close.
    ledger = kis.Ledger(auction_record({'20261218151900': {'stck_prpr': '1285', 'stck_lwpr': '1284', 'stck_hgpr': '1286'},
                                        '20261218153000': {'stck_prpr': '1283', 'stck_lwpr': '1283', 'stck_hgpr': '1283'}},
                                       holding='1'), None)
    at = datetime(2026, 12, 18, 15, 21, 43, tzinfo=KST)
    sell = {'PDNO': 'TEST', 'ORD_QTY': '1', 'ORD_DVSN': '00', 'ORD_UNPR': '1285', 'EXCG_ID_DVSN_CD': 'KRX'}
    assert ledger.order(sell, 'TTTC0801U', at)['rt_cd'] == '0'
    order = ledger.state['orders'][-1]
    # Marketable against the 15:19 price, yet it rests for the auction.
    assert (order['rmn_qty'], order['tot_ccld_qty']) == ('1', '0')
    ledger.fill_resting(at.replace(minute=29, second=59))
    assert order['rmn_qty'] == '1'
    ledger.fill_resting(at.replace(minute=30, second=5))
    assert (order['tot_ccld_qty'], order['rmn_qty'], order['rjct_qty']) == ('0', '0', '1')
    assert ledger.state['positions']['TEST']['hldg_qty'] == '1'
    assert ledger.dispatch(SimpleNamespace(kind='orders', path='/x/inquire-psbl-rvsecncl'), {}, {}, '',
                           at.replace(minute=36))['output'] == []


def test_live_twin_closing_auction_fills_market_and_reaching_limits_at_the_close():
    ledger = kis.Ledger(auction_record({'20261218151900': {'stck_prpr': '1285', 'stck_lwpr': '1284', 'stck_hgpr': '1286'},
                                        '20261218153000': {'stck_prpr': '1283', 'stck_lwpr': '1283', 'stck_hgpr': '1283'}},
                                       holding='3'), None)
    at = datetime(2026, 12, 18, 15, 22, tzinfo=KST)
    base = {'PDNO': 'TEST', 'ORD_QTY': '1', 'EXCG_ID_DVSN_CD': 'KRX'}
    # A sell limit placed before the auction that only the close would reach is settled by the auction, not by touch.
    assert ledger.order({**base, 'ORD_DVSN': '00', 'ORD_UNPR': '1290'}, 'TTTC0801U', at.replace(minute=10))['rt_cd'] == '0'
    early = ledger.state['orders'][-1]
    assert ledger.order({**base, 'ORD_DVSN': '01', 'ORD_UNPR': '0'}, 'TTTC0801U', at)['rt_cd'] == '0'
    market = ledger.state['orders'][-1]
    assert ledger.order({**base, 'ORD_DVSN': '00', 'ORD_UNPR': '1280'}, 'TTTC0801U', at)['rt_cd'] == '0'
    low = ledger.state['orders'][-1]
    assert ledger.order({**base, 'ORD_DVSN': '00', 'ORD_UNPR': '1284'}, 'TTTC0802U', at)['rt_cd'] == '0'
    buy = ledger.state['orders'][-1]
    assert all(order['rmn_qty'] == '1' for order in (market, low, buy))
    ledger.fill_resting(at.replace(minute=31))
    assert (market['tot_ccld_qty'], market['avg_prvs']) == ('1', '1283')
    assert (low['tot_ccld_qty'], low['avg_prvs']) == ('1', '1283')
    assert (buy['tot_ccld_qty'], buy['avg_prvs']) == ('1', '1283')
    assert (early['tot_ccld_qty'], early['rjct_qty']) == ('0', '1')
    assert ledger.state['positions']['TEST']['hldg_qty'] == '2'


def test_live_twin_closing_auction_waits_without_a_closing_print():
    ledger = kis.Ledger(auction_record({'20261218151900': {'stck_prpr': '1285', 'stck_lwpr': '1284', 'stck_hgpr': '1286'}},
                                       holding='1'), None)
    at = datetime(2026, 12, 18, 15, 25, tzinfo=KST)
    sell = {'PDNO': 'TEST', 'ORD_QTY': '1', 'ORD_DVSN': '01', 'ORD_UNPR': '0', 'EXCG_ID_DVSN_CD': 'KRX'}
    assert ledger.order(sell, 'TTTC0801U', at)['rt_cd'] == '0'
    ledger.fill_resting(at.replace(minute=40))
    assert ledger.state['orders'][-1]['rmn_qty'] == '1'


def test_live_twin_ioc_limit_never_fills_past_its_limit_and_ends_when_missed():
    # #2053: 2026-12-18 an IOC limit buy (ORD_DVSN 11) at 1,285 was filled at 1,287 as if it were a market order.
    record = auction_record({'20261218090000': {'stck_prpr': '1287', 'stck_lwpr': '1284', 'stck_hgpr': '1288'}})
    record.price = lambda *args, **kwargs: '1287'
    ledger = kis.Ledger(record, None)
    at = datetime(2026, 12, 18, 9, 1, 13, tzinfo=KST)
    base = {'PDNO': 'TEST', 'ORD_QTY': '1', 'EXCG_ID_DVSN_CD': 'KRX'}
    assert ledger.order({**base, 'ORD_DVSN': '11', 'ORD_UNPR': '1285'}, 'TTTC0012U', at)['rt_cd'] == '0'
    missed = ledger.state['orders'][-1]
    assert (missed['tot_ccld_qty'], missed['rmn_qty'], missed['cncl_yn']) == ('0', '0', 'Y')
    assert ledger.state['cash'] == '10000'
    # Nothing rests: a later minute at the limit does not fill it.
    record.bars = lambda kind, symbol, market, end, start='': [
        {'stck_bsop_date': '20261218', 'stck_cntg_hour': '090300', 'stck_prpr': '1285', 'stck_lwpr': '1280', 'stck_hgpr': '1286'}]
    ledger.fill_resting(at.replace(minute=5))
    assert missed['tot_ccld_qty'] == '0'
    assert ledger.order({**base, 'ORD_DVSN': '11', 'ORD_UNPR': '1290'}, 'TTTC0012U', at)['rt_cd'] == '0'
    filled = ledger.state['orders'][-1]
    assert (filled['tot_ccld_qty'], filled['avg_prvs']) == ('1', '1287')
    assert ledger.order({**base, 'ORD_DVSN': '13', 'ORD_UNPR': '0'}, 'TTTC0012U', at)['rt_cd'] == '0'
    assert ledger.state['orders'][-1]['avg_prvs'] == '1287'
    assert ledger.order({**base, 'ORD_DVSN': '11', 'ORD_UNPR': '1290'}, 'TTTC0012U',
                        at.replace(hour=15, minute=25))['msg_cd'] == 'TWIN_BAD_ORDER'


def test_live_twin_after_hours_closing_price_session_fills_at_the_close():
    # #2053: 2026-12-18 the leftover share was sold at 15:53 through KRX after-hours closing-price trading (ORD_DVSN 06).
    ledger = kis.Ledger(auction_record({'20261218151900': {'stck_prpr': '1288', 'stck_lwpr': '1287', 'stck_hgpr': '1289'},
                                        '20261218153000': {'stck_prpr': '1283', 'stck_lwpr': '1283', 'stck_hgpr': '1283'}},
                                       holding='1'), None)
    sell = {'PDNO': 'TEST', 'ORD_QTY': '1', 'ORD_DVSN': '06', 'ORD_UNPR': '0', 'EXCG_ID_DVSN_CD': 'KRX'}
    assert ledger.order(sell, 'TTTC0801U', datetime(2026, 12, 18, 15, 35, tzinfo=KST))['msg_cd'] == 'TWIN_MARKET_CLOSED'
    assert ledger.order(sell, 'TTTC0801U', datetime(2026, 12, 18, 16, 0, tzinfo=KST))['msg_cd'] == 'TWIN_MARKET_CLOSED'
    assert ledger.order(sell, 'TTTC0801U', datetime(2026, 12, 18, 15, 53, tzinfo=KST))['rt_cd'] == '0'
    order = ledger.state['orders'][-1]
    assert (order['tot_ccld_qty'], order['avg_prvs']) == ('1', '1283')
    assert ledger.state['positions']['TEST']['hldg_qty'] == '0'


def test_live_twin_after_hours_closing_price_needs_a_recorded_close():
    ledger = kis.Ledger(auction_record({'20261218151900': {'stck_prpr': '1288', 'stck_lwpr': '1287', 'stck_hgpr': '1289'}},
                                       holding='1'), None)
    sell = {'PDNO': 'TEST', 'ORD_QTY': '1', 'ORD_DVSN': '06', 'ORD_UNPR': '0', 'EXCG_ID_DVSN_CD': 'KRX'}
    assert ledger.order(sell, 'TTTC0801U', datetime(2026, 12, 18, 15, 50, tzinfo=KST))['msg_cd'] == 'TWIN_NO_PRICE'


def test_live_twin_a_captured_book_gives_way_to_later_bars_2058():
    # #2058: 2026-12-18 the capture's books of 12:06 and 12:26 answered every
    # later request, so each afternoon signal was held for a stale quote.
    class Rows(Record):
        def __init__(self):
            seen = datetime(2026, 12, 18, 12, 6, 18, tzinfo=KST).timestamp()
            self.snapshots = {('asking', '000001', 'J'): [(seen, {'aspr_acpt_hour': '120618', 'askp1': '12105'})]}

        def bars(self, kind, symbol, market, cutoff, **_kwargs):
            rows = [('20261218', '120500', 12100), ('20261218', '125000', 12130)]
            return [{'stck_bsop_date': d, 'stck_cntg_hour': c, 'stck_prpr': str(p)}
                    for d, c, p in reversed(rows) if d + c <= cutoff]
    record = Rows()
    early = record.book('000001', 'J', datetime(2026, 12, 18, 12, 7, tzinfo=KST), session_open=True)
    assert early['aspr_acpt_hour'] == '120618'
    late = record.book('000001', 'J', datetime(2026, 12, 18, 12, 51, tzinfo=KST), session_open=True)
    assert (late['aspr_acpt_hour'], late['askp1']) == ('125100', '12130')
    # Outside the session the last book seen stays the answer.
    closed = record.book('000001', 'J', datetime(2026, 12, 18, 15, 50, tzinfo=KST), session_open=False)
    assert closed['aspr_acpt_hour'] == '120618'


def test_live_twin_codex_launches_drop_the_wall_clock_date():
    # A 12-18 replay run on 12-19 read <current_date>2026-12-19 and refused every signal as past.
    from evals.live_twin.boot.twin_boot import codex_argv
    assert codex_argv(['/opt/bin/codex', 'app-server', '--stdio'])[:3] == [
        '/opt/bin/codex', '-c', 'include_environment_context_time=false']
    assert codex_argv(['/opt/bin/codex', 'exec', '--json'])[-2:] == ['exec', '--json']
    assert codex_argv(['/usr/bin/python3', '-c', 'x']) == ['/usr/bin/python3', '-c', 'x']
    assert codex_argv('codex exec') == 'codex exec'


def test_live_twin_codex_acp_config_drops_the_wall_clock_date():
    from types import ModuleType
    from evals.live_twin.boot import twin_boot
    module = ModuleType('bounded_execution_stub')
    module.acp_codex_config = lambda *args, **kwargs: ['web_search="disabled"']
    twin_boot._codex_acp_date(module)
    assert module.acp_codex_config(None, False, None, '') == ['web_search="disabled"', 'include_environment_context_time=false']


