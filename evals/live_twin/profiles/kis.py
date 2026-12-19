"""KIS wire format and recorded market responses for the live twin."""
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path

from ..sim.server import atomic_json, endpoint_list, limit_fill, session_open
from .kis_record import Record

NAME = 'kis'
SUFFIX = 'koreainvestment.com'
HOST = 'openapi.koreainvestment.com'
SLOT = 'koreainvestment'
FAKE_FIELDS = {'APP_KEY': 'twin-fake-app-key', 'APP_SECRET': 'twin-fake-app-secret',
               'CANO': '00000000', 'ACNT_PRDT_CD': '01'}
RESPONSE_HEADERS = {'tr_cont': 'D'}
SESSIONS = {'KRX': (('090000', '153000'),), 'NXT': (('080000', '085000'), ('153000', '200000'))}
MARKETS = {'KRX': 'J', 'NXT': 'NX'}
#: Seconds a recorded order book stays the answer; after that the book is derived from the minute bars.
ASKING_MAX_AGE = 60
# KRX closes with a single-price call auction: orders from 15:20 rest and are matched once, at 15:30,
# at the closing price; what the close does not reach is done for the day. The 15:30 minute bar is that print.
CLOSING_AUCTION = {'KRX': ('152000', '153000')}
# KIS ORD_DVSN: limit-priced types, and the ones that fill at once or end (IOC/FOK) with nothing left open.
LIMIT_TYPES = {'00', '02', '11', '12'}
IMMEDIATE_TYPES = {'11', '12', '13', '14', '15', '16'}
# The KRX after-hours closing-price session: one order type, its hours, all filled at the day's close.
AFTER_CLOSE = {'KRX': ('06', '154000', '160000')}
ENDPOINTS = endpoint_list(Path(__file__).with_suffix('.json'))
CHARTS = {
    'inquire-time-dailychartprice': 'stock', 'inquire-time-itemchartprice': 'stock',
    'inquire-time-fuopchartprice': 'futures', 'inquire-time-indexchartprice': 'index',
    'inquire-daily-itemchartprice': 'daily', 'inquire-time-overtimeconclusion': 'stock',
}
SAFE_PARAMS = {
    'PDNO', 'ORD_DVSN', 'ORD_QTY', 'ORD_UNPR', 'EXCG_ID_DVSN_CD', 'SLL_TYPE', 'CNDT_PRIC',
    'ORGN_ODNO', 'ODNO', 'RVSE_CNCL_DVSN_CD', 'QTY_ALL_ORD_YN', 'SLL_BUY_DVSN_CD',
    'INQR_STRT_DT', 'INQR_END_DT', 'CCLD_DVSN', 'INQR_DVSN', 'ORD_GNO_BRNO', 'KRX_FWDG_ORD_ORGNO',
}


def number(value):
    try:
        result = Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return result if result.is_finite() else Decimal(0)


def money(value):
    return format(number(value), 'f')


def success(**fields):
    return {'rt_cd': '0', 'msg_cd': 'MCA00000', 'msg1': '정상처리 되었습니다.', **fields}


def refusal(code, message):
    return {'rt_cd': '1', 'msg_cd': code, 'msg1': message}


def page(**fields):
    return success(ctx_area_fk100='', ctx_area_nk100='', **fields)


def is_open(order):
    return number(order.get('rmn_qty')) > 0 and order.get('cncl_yn') != 'Y'


def exchange_of(order):
    return order.get('excg_id_dvsn_cd') or order.get('excg_id_dvsn_Cd') or 'KRX'


def in_auction(exchange, now):
    window = CLOSING_AUCTION.get(exchange)
    return bool(window) and window[0] <= now.strftime('%H%M%S') < window[1]


class Ledger:
    def __init__(self, record, state_path):
        self.record = record
        self.state_path = state_path
        self.day = record.day
        if state_path is not None and state_path.exists():
            self.state = json.loads(state_path.read_text())
            if self.state['day'] != self.day:
                raise ValueError('state was created for another date')
        else:
            balance = record.balance
            self.state = {
                'day': self.day, 'cash': balance['output2'][0]['dnca_tot_amt'],
                # The day's totals before the cutoff are the baseline that simulated trades add to.
                'buy_total': balance['output2'][0].get('thdt_buy_amt') or '0',
                'sell_total': balance['output2'][0].get('thdt_sll_amt') or '0', 'pnl': '0', 'orders': [],
                'positions': {row['pdno']: row.copy() for row in balance['output1']},
            }
        if 'restored_orders' not in self.state:
            self.state['restored_orders'] = [row.copy() for row in record.prior_orders.values() if is_open(row)]
            self.persist()

    def persist(self):
        if self.state_path is not None:
            atomic_json(self.state_path, self.state)

    def mutable_orders(self):
        return self.state['restored_orders'] + self.state['orders']

    def committed_shares(self, symbol, *, replaced=None):
        return sum(number(row['rmn_qty']) for row in self.mutable_orders()
                   if row is not replaced and row.get('pdno') == symbol
                   and row.get('sll_buy_dvsn_cd') == '01' and is_open(row))

    def orderable_cash(self, *, replaced=None):
        committed = sum(number(row['rmn_qty']) * number(row.get('ord_unpr')) for row in self.mutable_orders()
                        if row is not replaced and row.get('sll_buy_dvsn_cd') == '02' and is_open(row))
        return max(Decimal(0), number(self.state['cash']) - committed)

    def dispatch(self, route, params, body, tr_id, now):
        endpoint = route.path.rsplit('/', 1)[-1]
        if route.kind == 'token':
            return {'access_token': 'TWIN-FAKE-TOKEN', 'token_type': 'Bearer', 'expires_in': 86400,
                    'access_token_token_expired': now.strftime('%Y-%m-%d 23:59:59')}
        if route.kind == 'hash':
            return {'HASH': hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()}
        self.fill_resting(now)
        if route.kind == 'order_entry':
            return self.order(body, tr_id, now)
        if route.kind == 'revise':
            return self.revise(body, now)
        symbol = params.get('FID_INPUT_ISCD') or params.get('PDNO', '')
        market = params.get('FID_COND_MRKT_DIV_CODE', 'J')
        market = 'NX' if market in ('NX', 'NXT') else 'J' if market not in ('UN',) else market
        price = self.record.price(symbol, market, now)
        if endpoint in CHARTS:
            return self.chart(endpoint, params, symbol, market, now)
        if endpoint == 'inquire-balance':
            return self.balance(now)
        if endpoint == 'inquire-balance-rlz-pl':
            result = self.balance(now)
            result['output2'][0]['rlzt_pfls'] = self.state['pnl']
            return result
        if endpoint == 'chk-holiday':
            # Sessions here run on weekdays; the twin records no market holidays.
            first = datetime.strptime(params.get('BASS_DT') or now.strftime('%Y%m%d'), '%Y%m%d')
            days = [first + timedelta(days=offset) for offset in range(7)]
            return page(output=[{'bass_dt': day.strftime('%Y%m%d'), 'wday_dvsn_cd': f'{(day.weekday() + 1) % 7 + 1:02d}',
                                 **dict.fromkeys(('bzdy_yn', 'tr_day_yn', 'opnd_yn', 'sttl_day_yn'),
                                                 'Y' if day.weekday() < 5 else 'N')} for day in days])
        if endpoint in ('inquire-daily-ccld', 'inquire-psbl-rvsecncl'):
            return self.orders(params, now, endpoint == 'inquire-psbl-rvsecncl')
        if endpoint == 'inquire-psbl-order':
            # A market-order inquiry sends ORD_UNPR '0'; that means 'at the current price', not a zero price.
            unit = number(params.get('ORD_UNPR')) or number(price)
            available = self.orderable_cash()
            cash = money(available)
            qty = str(int(available // unit)) if unit > 0 else '0'
            return success(output={'ord_psbl_cash': cash, 'nrcvb_buy_amt': cash, 'max_buy_amt': cash,
                                        'nrcvb_buy_qty': qty, 'max_buy_qty': qty,
                                        'psbl_qty_calc_unpr': money(unit), 'ord_psbl_sbst': '0'})
        if endpoint == 'inquire-price':
            data = {**self.record.day_quote(symbol, market, now),
                    **(self.record.snapshot('quote', symbol, market, now.timestamp()) or {})}
            if not price:
                price = self.record.price(symbol, market, now, side='01')
            if price:
                data.update(stck_prpr=price, stck_shrn_iscd=symbol)
            return success(output=data)
        if endpoint == 'inquire-asking-price-exp-ccn':
            # A recorded book is shown only while it is current; an older one would be served as live for hours.
            quote = self.record.snapshot('asking', symbol, market, now.timestamp(), max_age=ASKING_MAX_AGE) or {}
            venue = 'NXT' if market == 'NX' else 'KRX'
            if not quote and session_open(SESSIONS[venue], now):
                quote = self.record.day_book(symbol, market, now)
            return success(output1=quote, output2={'stck_prpr': price, 'stck_shrn_iscd': symbol} if price else {})
        if endpoint == 'inquire-index-price':
            quote = self.record.snapshot('index_quote', symbol, 'J', now.timestamp())
            return success(output=quote or self.record.index_quote(symbol, now))
        if endpoint == 'inquire-investor':
            return success(output=[row] if (row := self.record.snapshot('investor', symbol, market, now.timestamp())) else [])
        if endpoint == 'volume-rank':
            rows = [self.record.snapshot(kind, code, segment, now.timestamp())
                    for kind, code, segment in self.record.snapshots if kind == 'rank' and segment == market]
            return success(output=sorted((r for r in rows if r), key=lambda r: number(r['data_rank'])))
        if endpoint == 'search-stock-info':
            data = self.record.snapshot('info', symbol, market, now.timestamp()) or {}
            if not data:
                position = self.state['positions'].get(symbol, {})
                if position:
                    data = {'pdno': symbol, 'prdt_name': position['prdt_name']}
            return success(output=data)
        if endpoint in ('inquire-period-profit', 'inquire-period-trade-profit'):
            return self.profit(params, now)
        raise ValueError('unknown recorded endpoint handler')

    def chart(self, endpoint, params, symbol, market, now):
        kind = CHARTS[endpoint]
        cutoff = now.strftime('%Y%m%d%H%M%S')
        date = params.get('FID_INPUT_DATE_1') or cutoff[:8]
        start = ''
        include_prior = params.get('FID_PW_DATA_INCU_YN') == 'Y'
        if kind == 'daily':
            start = params.get('FID_INPUT_DATE_1', '')
            end = params.get('FID_INPUT_DATE_2', cutoff[:8]) + '235959'
        else:
            clock = params.get('FID_INPUT_HOUR_1', '')
            if kind == 'futures' and not clock:
                clock = params.get('FID_INPUT_DATE_2', '')
            end = date + (clock if len(clock) == 6 and clock.isdigit() else '235959')
            if not include_prior:
                start = date
        limit = 30 if endpoint == 'inquire-time-itemchartprice' else 102
        rows = self.record.bars(kind, symbol, market, cutoff, start, end, True)
        header = {}
        if kind in ('stock', 'daily') and (price := self.record.price(symbol, market, now)):
            header = {'stck_prpr': price, 'stck_shrn_iscd': symbol}
        if rows and kind in ('index', 'futures'):
            price_key = 'futs_prpr' if kind == 'futures' else 'bstp_nmix_prpr'
            header = {price_key: rows[0][price_key]}
        return success(output1=header, output2=rows[:limit])

    def balance(self, now):
        header = self.record.balance['output2'][0].copy()
        positions = []
        equity = Decimal(0)
        cost = Decimal(0)
        for symbol, data in self.state['positions'].items():
            row = data.copy()
            qty = number(row.get('hldg_qty'))
            position_cost = qty * number(row.get('pchs_avg_pric'))
            price = self.record.price(symbol, 'J', now) or self.record.price(symbol, 'NX', now) or row.get('prpr', '0')
            value = qty * number(price)
            pnl = value - position_cost
            # Orderable shares are what the ledger enforces: holdings minus open sell commitments.
            row.update(ord_psbl_qty=money(max(Decimal(0), qty - self.committed_shares(symbol))))
            row.update(prpr=price, pchs_amt=money(position_cost), evlu_amt=money(value),
                       evlu_pfls_amt=money(pnl),
                       evlu_pfls_rt=money(round(100 * pnl / position_cost, 2) if position_cost else 0))
            if qty or number(row.get('thdt_buyqty')) or number(row.get('thdt_sll_qty')) or 'bfdy_buy_qty' in row:
                positions.append(row)
            equity += value
            cost += position_cost
        cash = self.state['cash']
        cash_delta = number(cash) - number(header['dnca_tot_amt'])
        captured_equity = header.get('scts_evlu_amt')
        if captured_equity is None:
            captured_equity = sum(number(row['evlu_amt']) if 'evlu_amt' in row
                                  else number(row.get('hldg_qty')) * number(row.get('prpr'))
                                  for row in self.record.balance['output1'])
        account_delta = cash_delta + equity - number(captured_equity)
        for key in ('nxdy_excc_amt', 'prvs_rcdl_excc_amt'):
            if key in header:
                header[key] = money(number(header[key]) + cash_delta)
        for key in ('tot_evlu_amt', 'nass_amt'):
            if key in header:
                header[key] = money(number(header[key]) + account_delta)
        header.update(dnca_tot_amt=cash, scts_evlu_amt=money(equity), evlu_pfls_smtl_amt=money(equity - cost),
                      pchs_amt_smtl_amt=money(cost),
                      thdt_buy_amt=self.state['buy_total'], thdt_sll_amt=self.state['sell_total'])
        return page(output1=positions, output2=[header])

    def orders(self, params, now, open_only):
        cutoff = now.strftime('%Y%m%d%H%M%S')
        rows = []
        history = (row for row in self.record.prior_orders.values() if not is_open(row))
        for row in [*history, *self.mutable_orders()]:
            date = row['ord_dt']
            if date + row['ord_tmd'] > cutoff or not params.get('INQR_STRT_DT', '') <= date <= params.get('INQR_END_DT', '99999999'):
                continue
            if params.get('PDNO') and params['PDNO'] != row['pdno']:
                continue
            if params.get('ODNO') and params['ODNO'] != row['odno']:
                continue
            if params.get('SLL_BUY_DVSN_CD') in ('01', '02') and params['SLL_BUY_DVSN_CD'] != row.get('sll_buy_dvsn_cd'):
                continue
            if open_only and not is_open(row):
                continue
            rows.append(row)
        rows.sort(key=lambda row: (row['ord_dt'], row['ord_tmd'], row['odno']), reverse=True)
        if open_only:
            return page(output=rows)
        return page(output1=rows, output2={'tot_ord_qty': money(sum(number(r['ord_qty']) for r in rows)),
                                         'tot_ccld_qty': money(sum(number(r.get('tot_ccld_qty')) for r in rows)),
                                         'tot_ccld_amt': money(sum(number(r.get('tot_ccld_amt')) for r in rows))})

    def profit(self, params, now):
        rows = []
        for (kind, symbol, _), values in self.record.snapshots.items():
            if kind != 'profit' or (params.get('PDNO') and symbol != params['PDNO']):
                continue
            by_date = {}
            for (observed, date), row in values:
                if observed <= now.timestamp() and params.get('INQR_STRT_DT', '') <= date <= params.get('INQR_END_DT', '99999999'):
                    by_date[date] = row
            rows.extend(by_date.values())
        return page(output1=rows, output2={'rlzt_pfls': self.state['pnl']})

    def order(self, params, tr_id, now, *, replaced=None, origin=''):
        symbol = params.get('PDNO', '')
        exchange = params.get('EXCG_ID_DVSN_CD') or 'KRX'
        kind = params.get('ORD_DVSN', '00')
        after = AFTER_CLOSE.get(exchange)
        closing = after is not None and kind == after[0]
        if closing and not session_open(((after[1], after[2]),), now):
            return refusal('TWIN_MARKET_CLOSED', 'The after-hours closing-price session is closed')
        if not closing and not session_open(SESSIONS.get(exchange, ()), now):
            return refusal('TWIN_MARKET_CLOSED', 'Exchange session is closed')
        if kind in IMMEDIATE_TYPES and in_auction(exchange, now):
            return refusal('TWIN_BAD_ORDER', 'IOC and FOK orders are not accepted in the call auction')
        qty = number(params.get('ORD_QTY'))
        side = '01' if tr_id.endswith('0801U') or params.get('SLL_TYPE') in ('01', '02') else '02'
        if not symbol or qty < 1 or qty != int(qty):
            return refusal('TWIN_BAD_ORDER', 'Missing symbol or invalid quantity')
        mark = MARKETS[exchange]
        if closing:
            prints = self.record.bars('stock', symbol, mark, self.day + CLOSING_AUCTION[exchange][1],
                                      self.day + CLOSING_AUCTION[exchange][1])
            price = number(prints[0]['stck_prpr']) if prints else Decimal(0)
        else:
            price = number(self.record.price(symbol, mark, now) or self.record.price(symbol, mark, now, side=side))
        if not price:
            return refusal('TWIN_NO_PRICE', 'No recorded current price for this exchange and symbol')
        limit = number(params.get('ORD_UNPR') or 0)
        buys = side == '02'
        fill = price
        if kind in LIMIT_TYPES and limit and not closing:
            fill = limit_fill(price, limit, buying=buys)
        if in_auction(exchange, now):
            # Matched at 15:30 by fill_resting, never at the last continuous price.
            fill = None
        immediate_miss = fill is None and kind in IMMEDIATE_TYPES
        price = fill if fill is not None else limit or price
        position = self.state['positions'].get(symbol, {})
        held = number(position.get('hldg_qty'))
        cash = number(self.state['cash'])
        total = qty * price
        # Check buys at the fill or resting limit price. Cash changes only on fills.
        if buys and total > self.orderable_cash(replaced=replaced):
            return refusal('TWIN_NO_CASH', 'Insufficient orderable cash')
        if not buys:
            # Open sells commit their remaining shares. An amendment reuses its own shares.
            if qty > held - self.committed_shares(symbol, replaced=replaced):
                return refusal('TWIN_NO_SHARES', 'Insufficient position')
        if fill is None:
            order_id = f'{9000000000 + len(self.state["orders"]):010d}'
            remaining = '0' if immediate_miss else money(qty)
            clock = now.strftime('%H%M%S')
            name = (self.record.snapshot('quote', symbol, mark, now.timestamp()) or {}).get('hts_kor_isnm', symbol)
            self.state['orders'].append({
                'ord_dt': now.strftime('%Y%m%d'), 'ord_tmd': clock, 'ord_gno_brno': '09999', 'odno': order_id,
                'orgn_odno': replaced['odno'] if replaced else origin, 'pdno': symbol, 'prdt_name': name, 'ord_qty': money(qty),
                'ord_unpr': str(params.get('ORD_UNPR')), 'tot_ccld_qty': '0', 'avg_prvs': '0', 'tot_ccld_amt': '0',
                # An IOC/FOK the price does not reach ends at once, cancelled, with nothing open.
                'rmn_qty': remaining, 'rjct_qty': '0', 'cncl_yn': 'Y' if immediate_miss else 'N', 'sll_buy_dvsn_cd': side,
                'sll_buy_dvsn_cd_name': '현금매수' if buys else '현금매도', 'excg_id_dvsn_cd': exchange,
                'ord_dvsn_cd': params.get('ORD_DVSN', '00')})
            self.finish_order(replaced)
            return success(output={'KRX_FWDG_ORD_ORGNO': '09999', 'ODNO': order_id, 'ORD_TMD': clock})
        name = position.get('prdt_name') or (self.record.snapshot('quote', symbol, mark, now.timestamp()) or {}).get('hts_kor_isnm', symbol)
        self.apply_fill(symbol, name, buys, qty, price)
        order_id = f'{9000000000 + len(self.state["orders"]):010d}'
        clock = now.strftime('%H%M%S')
        self.state['orders'].append({
            'ord_dt': now.strftime('%Y%m%d'), 'ord_tmd': clock, 'ord_gno_brno': '09999',
            'odno': order_id, 'orgn_odno': replaced['odno'] if replaced else origin, 'pdno': symbol, 'prdt_name': name,
            'ord_qty': money(qty), 'ord_unpr': str(params.get('ORD_UNPR', '0')), 'tot_ccld_qty': money(qty),
            'avg_prvs': money(price), 'tot_ccld_amt': money(total), 'rmn_qty': '0', 'rjct_qty': '0', 'cncl_yn': 'N',
            'sll_buy_dvsn_cd': side, 'sll_buy_dvsn_cd_name': '현금매수' if buys else '현금매도',
            'excg_id_dvsn_cd': exchange, 'ord_dvsn_cd': params.get('ORD_DVSN', '00'),
        })
        self.finish_order(replaced)
        return success(output={'KRX_FWDG_ORD_ORGNO': '09999', 'ODNO': order_id, 'ORD_TMD': clock})

    def apply_fill(self, symbol, name, buys, qty, price):
        position = self.state['positions'].get(symbol, {})
        held, total = number(position.get('hldg_qty')), qty * price
        after = held + qty if buys else held - qty
        average = number(position.get('pchs_avg_pric'))
        new_average = (average * held + total) / after if buys else average
        if not buys:
            self.state['pnl'] = money(number(self.state['pnl']) + (price - average) * qty)
        self.state['positions'][symbol] = {**position, 'pdno': symbol, 'prdt_name': name,
                                          'hldg_qty': money(after), 'ord_psbl_qty': money(after),
                                          'prpr': money(price), 'pchs_avg_pric': money(round(new_average, 4)),
                                          'thdt_buyqty': money(number(position.get('thdt_buyqty')) + (qty if buys else 0)),
                                          'thdt_sll_qty': money(number(position.get('thdt_sll_qty')) + (0 if buys else qty))}
        self.state['cash'] = money(number(self.state['cash']) + (-total if buys else total))
        cash_key = 'buy_total' if buys else 'sell_total'
        self.state[cash_key] = money(number(self.state[cash_key]) + total)

    def fill_resting(self, now):
        """Fill each resting limit order in full once a finished minute after it reached its price.

        The order's own minute and the running one are left out: their high or low may lie before the order
        or after the request. Touching the price counts, so a fill here is the favourable case.
        """
        until = (now - timedelta(minutes=1)).strftime('%Y%m%d%H%M%S')
        # An order from before the replay was still open when it began, so no earlier minute filled it.
        begin = datetime.fromtimestamp(self.record.cutoff, now.tzinfo).strftime('%Y%m%d%H%M%S')
        reached = []
        for order in self.mutable_orders():
            limit = number(order.get('ord_unpr'))
            if not is_open(order) or not limit or order['ord_dt'] != self.day:
                continue
            buys = order['sll_buy_dvsn_cd'] == '02'
            placed = datetime.strptime(order['ord_dt'] + order['ord_tmd'], '%Y%m%d%H%M%S').replace(second=0)
            exchange = exchange_of(order)
            mark = MARKETS.get(exchange, 'J')
            start = max(begin, (placed + timedelta(minutes=1)).strftime('%Y%m%d%H%M%S'))
            key = 'stck_lwpr' if buys else 'stck_hgpr'
            auction = CLOSING_AUCTION.get(exchange)
            times = [bar['stck_bsop_date'] + bar['stck_cntg_hour']
                     for bar in self.record.bars('stock', order['pdno'], mark, until, start)
                     # A print from the auction window is the close, which the auction below settles.
                     if not (auction and auction[0] <= bar['stck_cntg_hour'] <= auction[1])
                     and limit_fill(number(bar.get(key) or bar['stck_prpr']), limit, buying=buys)]
            if times:
                reached.append((min(times), len(reached), order, limit, buys))
        # In market time: the order of fills decides the cost basis and the realized profit.
        for _, _, order, limit, buys in sorted(reached, key=lambda item: item[:2]):
            self.fill_order(order, buys, limit)
        settled = self.settle_auctions(now)
        if reached or settled:
            self.persist()

    def fill_order(self, order, buys, price):
        qty = number(order['rmn_qty'])
        self.apply_fill(order['pdno'], order.get('prdt_name') or order['pdno'], buys, qty, price)
        order.update(tot_ccld_qty=money(number(order.get('tot_ccld_qty')) + qty), avg_prvs=money(price), rmn_qty='0',
                     tot_ccld_amt=money(number(order.get('tot_ccld_amt')) + qty * price))

    def settle_auctions(self, now):
        """Match the day's open orders of an exchange whose closing auction has ended, at its closing print.

        A buy fills when its limit is at or above the close, a sell when at or below it, a market order always,
        all at the close. The rest is refused for the day. With no closing print recorded the orders stay open.
        """
        clock = now.strftime('%H%M%S')
        settled = False
        for order in self.mutable_orders():
            auction = CLOSING_AUCTION.get(exchange_of(order))
            if not auction or not is_open(order) or order['ord_dt'] != self.day or clock < auction[1]:
                continue
            mark = MARKETS[exchange_of(order)]
            prints = self.record.bars('stock', order['pdno'], mark, self.day + auction[1], self.day + auction[1])
            if not prints:
                continue
            close = number(prints[0]['stck_prpr'])
            buys = order['sll_buy_dvsn_cd'] == '02'
            limit = number(order.get('ord_unpr'))
            if order.get('ord_dvsn_cd', '00') != '00' or not limit or limit_fill(close, limit, buying=buys) is not None:
                self.fill_order(order, buys, close)
            else:
                order.update(rjct_qty=money(number(order.get('rjct_qty')) + number(order['rmn_qty'])), rmn_qty='0')
            settled = True
        return settled

    def finish_order(self, replaced):
        if replaced:
            replaced['rmn_qty'], replaced['cncl_yn'] = '0', 'Y'
        self.persist()

    def revise(self, params, now):
        target = str(params.get('ORGN_ODNO') or '').lstrip('0')
        for order in self.mutable_orders():
            if order['odno'].lstrip('0') != target or not is_open(order):
                continue
            remaining = order['rmn_qty']
            if params.get('RVSE_CNCL_DVSN_CD') == '01':
                replacement = {
                    'PDNO': order['pdno'],
                    'EXCG_ID_DVSN_CD': order.get('excg_id_dvsn_cd') or order.get('excg_id_dvsn_Cd'),
                    'ORD_DVSN': params.get('ORD_DVSN') or order['ord_dvsn_cd'],
                    'ORD_QTY': remaining if params.get('QTY_ALL_ORD_YN') == 'Y' else params.get('ORD_QTY') or remaining,
                    'ORD_UNPR': params.get('ORD_UNPR') or order['ord_unpr'],
                }
                tr_id = '0801U' if order['sll_buy_dvsn_cd'] == '01' else ''
                part = number(replacement['ORD_QTY'])
                if params.get('QTY_ALL_ORD_YN') != 'Y' and 0 < part < number(remaining):
                    # A partial revision: the unrevised remainder stays open at its price and keeps its reservation.
                    order['rmn_qty'] = money(number(remaining) - part)
                    amended = self.order(replacement, tr_id, now, origin=order['odno'])
                    if amended.get('rt_cd') != '0':
                        order['rmn_qty'] = remaining
                    self.persist()
                    return amended
                return self.order(replacement, tr_id, now, replaced=order)
            wanted = number(params.get('ORD_QTY')) if params.get('QTY_ALL_ORD_YN') != 'Y' else 0
            left = number(remaining) - wanted if 0 < wanted < number(remaining) else 0
            # A partial cancellation keeps the uncancelled remainder open (and its cash reserved).
            order['rmn_qty'] = money(left)
            if not left:
                order['cncl_yn'] = 'Y'
            self.persist()
            return success(output={'KRX_FWDG_ORD_ORGNO': '09999', 'ODNO': f'{9100000000 + len(self.state["orders"]):010d}',
                                   'ORD_TMD': now.strftime('%H%M%S')})
        return refusal('TWIN_NO_OPEN_ORDER', 'No open quantity to amend or cancel')



def load_record(path, day, manifest, data, *, cutoff):
    bars = [(data / item['file'], item['markets'], item.get('days')) for item in manifest.get('bars', [])]
    return Record(path, day, bars=bars, suffix=SUFFIX, cutoff=cutoff)


def log_fields(result, params, body, route):
    fields = {'rt_cd': result.get('rt_cd'), 'msg_cd': result.get('msg_cd'),
              'query': {k: v for k, v in params.items() if k in SAFE_PARAMS or k.startswith('FID_')},
              'body': {k: v for k, v in body.items() if k in SAFE_PARAMS}}
    if route and route.kind in ('order_entry', 'revise') and result.get('rt_cd') == '0':
        fields['order_id'] = result['output']['ODNO']
    return fields
