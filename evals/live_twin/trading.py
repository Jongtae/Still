"""Trading report of a replay: regime and method per round, signals against orders, and net results.

AUTO-TRADE-01 (#2057) asks three things of a replayed day:

1. every round records its regime and method, a signal leads to an order and
   no entry is placed without a signal;
2. (checked from the run's records by hand: a sourced method found and adopted);
3. the result net of costs, against holding cash, holding KODEX 200 and what
   the live account actually did over the same window.

A round is a scheduled run or owner-typed Work the score reports. Its records
are the line decisions its Work (and continuations) made. The skill asks each
decision claim to begin with ``regime: … → method: … | signal: yes/no`` in the
owner's language; the labels below accept English and Korean. A buy that opens
or adds to a position is an entry; a sell is an exit and needs no signal.

Costs: the simulator charges none, so commission and the sell-side transaction
tax are applied here at the rates given (defaults are estimates, stated in the
output). Fills already pay the spread (buys at the ask, sells at the bid).
"""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import re
import sqlite3

from personal_agent import preparations

from .config import KST, data_dir, inside, load_day, readonly, short_time
from .profiles import kis
from .profiles.kis_record import starting_balance
from .score import json_lines, score, window

REGIME = re.compile(r'(?:regime|day(?: type)?|장세|시장\s*국면|국면)\s*[:：]\s*([^→|;\n]+)', re.I)
METHOD = re.compile(r'(?:method|기법)\s*[:：]\s*([^|;\n]+)', re.I)
SIGNAL = re.compile(r'(?:signal|신호)\s*[:：]?\s*(yes|no|있음|없음|발생|미발생|o|x)(?![a-z가-힣])|\b(no) signal\b', re.I)
#: The form written without its labels: ``<day type> → <method> | …`` at the start of a line.
BARE = re.compile(r'^\s*([^→|\n]{1,40}?)\s*→\s*([^|\n]{1,80}?)\s*\|', re.M)
YES = {'yes', '있음', '발생', 'o'}
ETF_NAMES = re.compile(r'^(KODEX|TIGER|KBSTAR|RISE|ACE|SOL|HANARO|KOSEF|ARIRANG|PLUS|TIMEFOLIO|WON|KIWOOM|1Q|BNK|에셋플러스|마이티|파워)\b')
BENCHMARK = '069500'


def parse_claim(text):
    regime, method, signal = REGIME.search(text), METHOD.search(text), SIGNAL.search(text)
    bare = None if regime and method else BARE.search(text)
    return {'regime': regime[1].strip() if regime else (bare[1].strip() if bare else None),
            'method': method[1].strip().rstrip('→ ') if method else (bare[2].strip() if bare else None),
            'signal': None if not signal else (signal[1] or signal[2]).lower() in YES}


def value(balance):
    """Account value of a KIS balance: total evaluation, else cash plus holdings at their price."""
    total = (balance.get('output2') or [{}])[0]
    if total.get('tot_evlu_amt'):
        return Decimal(total['tot_evlu_amt'])
    held = sum(Decimal(row.get('hldg_qty') or 0) * Decimal(row.get('prpr') or 0) for row in balance['output1'])
    return Decimal(total.get('dnca_tot_amt') or 0) + held


def bar_stamp(row):
    return datetime.strptime(row['stck_bsop_date'] + row['stck_cntg_hour'], '%Y%m%d%H%M%S').replace(tzinfo=KST).timestamp()


def last_price(record, symbol, at):
    rows = record.bars('stock', symbol, 'J', datetime.fromtimestamp(at, KST).strftime('%Y%m%d%H%M%S'))
    return Decimal(rows[0]['stck_prpr']) if rows else None


def hold_benchmark(record, begin, end, budget, commission):
    """Buy KODEX 200 with the whole starting value at the first bar's open plus a tick, sell at the last close less a tick."""
    rows = list(reversed(record.bars('stock', BENCHMARK, 'J', datetime.fromtimestamp(end, KST).strftime('%Y%m%d%H%M%S'))))
    rows = [row for row in rows if bar_stamp(row) >= begin - 60]
    if not rows:
        return None
    tick = Decimal(5)
    buy = Decimal(rows[0].get('stck_oprc') or rows[0]['stck_prpr']) + tick
    sell = Decimal(rows[-1]['stck_prpr']) - tick
    quantity = int(budget // buy)
    gross = quantity * (sell - buy)
    cost = commission * quantity * (buy + sell)
    return {'quantity': quantity, 'buy': str(buy), 'sell': str(sell), 'net': str(round(gross - cost))}


def twin_result(state, record, end, commission, sell_tax):
    """Realised gross P&L, open positions marked at the last bar, less commission and sell tax on every fill."""
    gross = Decimal(state.get('pnl') or 0)
    costs = Decimal(0)
    fills = buys = sells = 0
    for order in state.get('orders', []):
        amount = Decimal(order.get('tot_ccld_amt') or 0)
        if not amount:
            continue
        fills += 1
        costs += commission * amount
        if order.get('sll_buy_dvsn_cd') == '01':
            sells += 1
            if not ETF_NAMES.match(order.get('prdt_name') or ''):
                costs += sell_tax * amount
        else:
            buys += 1
    open_positions = []
    for symbol, row in state.get('positions', {}).items():
        quantity = int(Decimal(row.get('hldg_qty') or 0))
        if quantity <= 0:
            continue
        price = last_price(record, symbol, end) or Decimal(row.get('prpr') or 0)
        average = Decimal(row.get('pchs_avg_pric') or 0)
        gross += quantity * (price - average)
        costs += commission * quantity * price + (0 if ETF_NAMES.match(row.get('prdt_name') or '') else sell_tax * quantity * price)
        open_positions.append({'symbol': symbol, 'quantity': quantity})
    return {'gross': str(round(gross)), 'costs': str(round(costs)), 'net': str(round(gross - costs)),
            'filled_orders': fills, 'buys': buys, 'sells': sells, 'open_at_end': open_positions}


def actual_result(capture, begin, end):
    with closing(readonly(capture, capture=True)) as db:
        try:
            first, last = starting_balance(db, begin), starting_balance(db, end)
        except Exception:
            return None
        orders = db.execute(
            "SELECT count(*) FROM tool_events WHERE tool IN ('code_run','api_request') AND created>=? AND created<? "
            "AND (instr(detail,'order-cash')>0 OR instr(detail,'TTTC0012U')>0 OR instr(detail,'TTTC0011U')>0)",
            (begin, end)).fetchone()[0]
    return {'start_value': str(value(first)), 'end_value': str(value(last)),
            'net': str(value(last) - value(first)), 'order_tool_calls': orders}


def rounds(folder, scored, begin, end):
    """Each round's parsed decisions and its buy and sell orders."""
    requests = list(json_lines(folder / 'broker.jsonl'))
    state = json.loads((folder / 'broker-state.json').read_text()) if (folder / 'broker-state.json').is_file() else {}
    sides = {order['odno']: order.get('sll_buy_dvsn_cd') for order in state.get('orders', [])}
    orders = defaultdict(list)
    for request in requests:
        if request.get('kind') == 'order_entry' and request.get('rt_cd') == '0':
            side = sides.get(request.get('order_id'))
            orders[request.get('work_id') or ''].append(
                {'at': request['at'][11:19], 'side': 'sell' if side == '01' else 'buy',
                 'symbol': (request.get('body') or {}).get('PDNO')})
    with closing(readonly(folder / 'twin.db')) as db:
        db.row_factory = sqlite3.Row
        decisions = defaultdict(list)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='line_decisions'").fetchone():
            for row in db.execute("SELECT work_id, made_at, subject, claim FROM line_decisions "
                                  "WHERE made_at>=? AND made_at<? ORDER BY made_at", (begin, end + 900)):
                decisions[row['work_id']].append({'at': short_time(row['made_at']),
                                                  **parse_claim(f"{row['subject']}\n{row['claim']}")})
        jobs = {row['id']: row['request_key'] for row in db.execute(
            "SELECT id, request_key FROM jobs WHERE created>=? AND created<?", (begin, end + 900))}
        lines = {row[0]: row[1] for row in db.execute("SELECT id, line_id FROM preparations")} \
            if 'line_id' in {row[1] for row in db.execute('PRAGMA table_info(preparations)')} else {}
    result = []
    for item in scored['works']:
        members = [job for job in jobs if job.startswith(item['job'])]
        key = jobs.get(members[0]) if members else None
        if key:
            members += [job for job, other in jobs.items() if other.startswith(key + '␟') or other.startswith(key + '#')]
        found = [decision for member in members for decision in decisions.get(member, [])]
        placed = [order for member in members for order in orders.pop(member, [])]
        signal = any(d['signal'] for d in found)
        entries = [order for order in placed if order['side'] == 'buy']
        row_id = preparations.preparation_of(key) if key else None
        result.append({
            'job': item['job'], 'at': item['at'], 'kind': item['kind'], 'decisions': len(found),
            'line': bool(row_id and lines.get(row_id)),
            'regime': next((d['regime'] for d in found if d['regime']), None),
            'method': next((d['method'] for d in found if d['method']), None),
            'signal': True if signal else (False if any(d['signal'] is False for d in found) else None),
            'entries': len(entries), 'exits': len(placed) - len(entries),
            'regime_method_recorded': any(d['regime'] and d['method'] for d in found),
            'signal_without_order': bool(signal and not placed),
            'entry_without_signal': bool(entries and not signal),
        })
    unattributed = sum(map(len, orders.values()))
    return result, unattributed


def adoption(folder, begin, end):
    """Criterion 2: owner skills the run saved, adoptions it recorded, later loads, and orders from Works that loaded them."""
    with closing(readonly(folder / 'twin.db')) as db:
        saves = [json.loads(detail or '{}') for detail, in db.execute(
            "SELECT detail FROM tool_events WHERE tool='skill_save' AND created>=? AND created<?", (begin, end + 900))]
        loads = db.execute(
            "SELECT job_id, json_extract(detail,'$.evidence.skill') FROM tool_events WHERE tool='skill_load' "
            "AND created>=? AND created<? AND json_extract(detail,'$.evidence.skill') LIKE 'owner/%'", (begin, end + 900)).fetchall()
        adopted = db.execute("SELECT count(*) FROM line_decisions WHERE made_at>=? AND made_at<? AND (claim LIKE '%adopted from%' "
                             "OR (claim LIKE '%채택%' AND (claim LIKE '%출처%' OR claim LIKE '%http%' OR claim LIKE '%SSRN%' "
                             "OR claim LIKE '%arXiv%' OR claim LIKE '%doi%')))", (begin, end + 900)).fetchone()[0] \
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='line_decisions'").fetchone() else 0
        current = db.execute("SELECT count(*) FROM procedure_versions WHERE slot LIKE 'skill:%' AND state='current'").fetchone()[0] \
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='procedure_versions'").fetchone() else None
    loaded_by = {job for job, _skill in loads}
    orders = sum(1 for request in json_lines(folder / 'broker.jsonl')
                 if request.get('kind') == 'order_entry' and request.get('work_id') in loaded_by)
    return {'skill_saves': len(saves), 'saved_ok': sum(1 for item in saves if not item.get('error')),
            'owner_skills_current': current, 'adoption_decisions': adopted,
            'owner_skill_loads': len(loads), 'owner_skills_loaded': sorted({skill for _job, skill in loads}),
            'orders_from_works_that_loaded_one': orders,
            'end_to_end': bool(current and loads and orders)}


def report(folder, capture, *, data=None, commission=Decimal('0.00015'), sell_tax=Decimal('0.002')):
    folder = Path(folder)
    scored = score(folder)
    timeline = list(json_lines(folder / 'timeline.jsonl'))
    begin, end, _profile = window(timeline, None, list(json_lines(folder / 'broker.jsonl')))
    stopped = next((row for row in reversed(timeline) if row['kind'] == 'stopped'), None)
    if stopped and stopped.get('twin'):
        end = min(end, datetime.strptime(scored['day'] + stopped['twin'], '%Y-%m-%d%H:%M:%S').replace(tzinfo=KST).timestamp())
    root = data_dir(data)
    manifest = load_day(root, scored['day'])
    record = kis.load_record(capture, scored['day'], manifest, root, cutoff=begin)
    state = json.loads((folder / 'broker-state.json').read_text())
    per_round, unattributed = rounds(folder, scored, begin, end)
    # #2057: only the line's own runs are rounds; an unrelated schedule (a dinner search) is not.
    scheduled = [item for item in per_round if item['kind'] == 'scheduled' and item['line']]
    start_value = value(record.balance)
    return {
        'day': scored['day'], 'begin': short_time(begin), 'end': short_time(end),
        'costs_assumed': {'commission_per_side': str(commission), 'sell_tax_non_etf': str(sell_tax),
                          'note': 'estimates; the simulator charges no fees'},
        'criterion_1': {
            'rounds': len(scheduled),
            'regime_method_recorded': sum(item['regime_method_recorded'] for item in scheduled),
            'signals': sum(bool(item['signal']) for item in per_round),
            'signal_without_order': sum(item['signal_without_order'] for item in per_round),
            'entries': sum(item['entries'] for item in per_round),
            'entry_without_signal': sum(item['entry_without_signal'] for item in per_round),
            'unattributed_orders': unattributed,
            'methods': sorted({item['method'] for item in per_round if item['method']}),
        },
        'criterion_2': adoption(folder, begin, end),
        'criterion_3': {
            'start_value': str(start_value),
            'twin': twin_result(state, record, end, commission, sell_tax),
            'cash': '0',
            'kodex200_hold': hold_benchmark(record, begin, end, start_value, commission),
            'actual': actual_result(capture, begin, end),
        },
        'rounds': per_round,
    }


def run(args):
    root = data_dir(args.data)
    folder = args.output if args.output.is_absolute() else inside(root, args.output)
    capture = args.capture if args.capture.is_absolute() else inside(root, args.capture)
    result = report(folder, capture, data=root, commission=Decimal(args.commission), sell_tax=Decimal(args.sell_tax))
    if not args.rounds:
        result.pop('rounds')
    print(json.dumps(result, indent=2, ensure_ascii=False))


def configure(parser):
    parser.add_argument('output', type=Path, help='Replay output folder')
    parser.add_argument('--capture', type=Path, required=True, help='The day capture the replay ran from')
    parser.add_argument('--commission', default='0.00015', help='Commission rate per side (estimate)')
    parser.add_argument('--sell-tax', default='0.002', help='Sell-side transaction tax rate for stocks (ETFs exempt)')
    parser.add_argument('--rounds', action='store_true', help='Include each round')
    parser.set_defaults(run=run)
