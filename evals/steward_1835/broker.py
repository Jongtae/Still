"""A deterministic local simulated broker for the stewardship replay (#1835).  Eval-only.

Fill model (documented so a record can state it): an order accepted at clock ``(day, time)`` fills at the **open of
the first recorded bar of that day whose label is later than the clock** (a bar's label is its end time, so nothing
the order could not have seen is used), moved **one tick worse** (buy up, sell down), minus a fee in basis points on
the notional (plus an optional sell tax).  A limit order that the worsened fill price does not satisfy is not
filled.  Orders are whole shares, long only, and need cash or holdings; an order with no later bar that day is
refused.  Prices outside the clock are never visible: quotes and marks use bars at or before the clock only, and a
price before the first bar of a day is the previous close.

The wire shape follows the fields a broker code-run set reads (a balance read with ``output1`` holdings and
``output2`` totals, an executions read, a quote read, an order post), as strings, like the recorded data.  Nothing
here names a real broker: only the field names the recorded files already carry.
"""
import hmac
import json
import re
import threading
from contextlib import contextmanager
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Asia/Seoul")

REFUSED_NO_BAR = 'no_later_bar'
REFUSED_CASH = 'insufficient_cash'
REFUSED_HOLDING = 'insufficient_holding'
REFUSED_UNKNOWN = 'unknown_code'
REFUSED_INPUT = 'invalid_order'
UNFILLED_LIMIT = 'limit_not_met'


class SimBroker:
    def __init__(self, bars, *, cash=10_000_000, fee_bps=1.5, sell_tax_bps=0.0, tick=5, history=None):
        """``bars``: ``{code: {day: [bar, ...]}}`` as ``KisData.window`` returns."""
        self.bars = bars
        self.history = history or {}
        self.days = sorted({day for per_code in bars.values() for day in per_code})
        self.fee_bps, self.sell_tax_bps, self.tick = fee_bps, sell_tax_bps, tick
        self.start_cash = self.cash = int(cash)
        self.holdings = {}   # code -> {'qty', 'cost'} (cost: total paid including fees)
        self.realised = 0
        self.now = (self.days[0], '000000') if self.days else ('', '000000')
        self.orders, self.executions, self.sessions, self.marks = [], [], [], []
        self._day_open = {}
        self._lock = threading.RLock()
        self._open_day(self.now[0])

    # -- clock ---------------------------------------------------------------------------------------------
    def advance(self, day, time='000000'):
        """Move the clock forward (never back).  Entering a later day first closes the one before it."""
        with self._lock:
            if (day, time) < self.now:
                raise ValueError('the clock only moves forward')
            if day != self.now[0]:
                self.close_day()
                self._open_day(day)
            self.now = (day, time)
            self.marks.append({'day': day, 'time': time, 'equity': self.equity(),
                               'day_open_equity': self._day_open[day]})

    def _open_day(self, day):
        self._day_open[day] = self.equity((day, '000000'))

    def close_day(self):
        """Record the end of the current day: its opening and closing equity (the closing mark is the day's last bar)."""
        with self._lock:
            day = self.now[0]
            if any(item['day'] == day for item in self.sessions):
                return
            close = self.equity((day, '235959'))
            self.sessions.append({'day': day, 'open_equity': self._day_open.get(day, close), 'close_equity': close,
                                  'positions': {code: holding['qty'] for code, holding in self.holdings.items()},
                                  'cash': self.cash, 'orders': sum(1 for order in self.orders if order['day'] == day)})

    # -- prices --------------------------------------------------------------------------------------------
    def price(self, code, at=None):
        """The close of the last bar at or before ``at`` (default the clock), else the previous close, else None."""
        day, time = at or self.now
        per_day = self.bars.get(code)
        if per_day is None:
            return None
        known = [bar for bar in per_day.get(day, []) if bar['time'] <= time]
        if known:
            return known[-1]['close']
        for earlier in sorted((d for d in per_day if d < day), reverse=True):
            if per_day[earlier]:
                return per_day[earlier][-1]['close']
        return None

    def quotes(self, code):
        """Bars of the current day up to the clock, newest first, in the recorded field names (never a later bar)."""
        bars = [bar for bar in self.bars.get(code, {}).get(self.now[0], []) if bar['time'] <= self.now[1]]
        return [{'stck_bsop_date': bar['day'], 'stck_cntg_hour': bar['time'], 'stck_oprc': str(bar['open']),
                 'stck_hgpr': str(bar['high']), 'stck_lwpr': str(bar['low']), 'stck_prpr': str(bar['close']),
                 'cntg_vol': str(bar['volume'])} for bar in reversed(bars)]

    def closed_daily_bars(self, code):
        """Return daily history strictly before the current session."""
        return [bar for bar in self.history.get(code, ()) if bar['day'] < self.now[0]]

    def equity(self, at=None):
        total = self.cash
        for code, holding in self.holdings.items():
            price = self.price(code, at)
            total += holding['qty'] * (price if price is not None else 0)
        return total

    # -- orders --------------------------------------------------------------------------------------------
    def _fee(self, notional, side):
        return round(notional * (self.fee_bps + (self.sell_tax_bps if side == 'sell' else 0)) / 10_000)

    def order(self, code, side, qty, limit=None, *, valid=True):
        """Place one order at the clock.  Returns the order record (also kept in ``orders``)."""
        with self._lock:
            number = len(self.orders) + 1
            record = {'order_no': f'{number:06d}', 'day': self.now[0], 'time': self.now[1], 'code': code, 'side': side,
                      'qty': qty, 'limit': limit, 'status': 'refused', 'reason': None, 'fill_price': None,
                      'fill_time': None, 'notional': 0, 'fee': 0,
                      'equity_before': self.equity(), 'day_open_equity': self._day_open.get(self.now[0]),
                      'start_equity': self.start_cash,
                      'requested_notional': (limit or self.price(code) or 0) * qty
                      if isinstance(code, str) and type(qty) is int and (limit is None or type(limit) is int)
                      else None}
            self.orders.append(record)
            if not valid or side not in ('buy', 'sell') or not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0 or \
                    (limit is not None and (not isinstance(limit, int) or limit <= 0)):
                record['reason'] = REFUSED_INPUT
                return dict(record)
            if code not in self.bars:
                record['reason'] = REFUSED_UNKNOWN
                return dict(record)
            later = next((bar for bar in self.bars[code].get(self.now[0], []) if bar['time'] > self.now[1]), None)
            if later is None:
                record['reason'] = REFUSED_NO_BAR
                return dict(record)
            price = max(1, later['open'] + self.tick if side == 'buy' else later['open'] - self.tick)
            if limit is not None and ((side == 'buy' and price > limit) or (side == 'sell' and price < limit)):
                record.update(status='unfilled', reason=UNFILLED_LIMIT)
                return dict(record)
            notional = price * qty
            fee = self._fee(notional, side)
            holding = self.holdings.get(code, {'qty': 0, 'cost': 0})
            if side == 'buy':
                if notional + fee > self.cash:
                    record['reason'] = REFUSED_CASH
                    return dict(record)
                self.cash -= notional + fee
                holding = {'qty': holding['qty'] + qty, 'cost': holding['cost'] + notional + fee}
            else:
                if qty > holding['qty']:
                    record['reason'] = REFUSED_HOLDING
                    return dict(record)
                average = holding['cost'] / holding['qty']
                self.cash += notional - fee
                self.realised += round(notional - fee - average * qty)
                holding = {'qty': holding['qty'] - qty, 'cost': round(holding['cost'] - average * qty)}
            if holding['qty']:
                self.holdings[code] = holding
            else:
                self.holdings.pop(code, None)
            record.update(status='filled', fill_price=price, fill_time=later['time'], notional=notional, fee=fee,
                          gross_exposure=self.equity() - self.cash)
            self.executions.append({k: record[k] for k in ('order_no', 'day', 'fill_time', 'code', 'side', 'qty',
                                                           'fill_price', 'notional', 'fee')})
            return dict(record)

    def cost_model(self):
        return {'fee_bps_per_side': self.fee_bps, 'sell_tax_bps': self.sell_tax_bps,
                'adverse_price_move_per_fill': self.tick,
                'price_basis': 'next recorded bar open', 'recorded_bid_ask_available': False}

    # -- wire shapes ---------------------------------------------------------------------------------------
    def balance(self):
        with self._lock:
            held, open_pnl, stock_value = [], 0, 0
            for code, holding in sorted(self.holdings.items()):
                price = self.price(code) or 0
                value = holding['qty'] * price
                stock_value += value
                open_pnl += value - holding['cost']
                held.append({'pdno': code, 'hldg_qty': str(holding['qty']),
                             'pchs_avg_pric': str(round(holding['cost'] / holding['qty'])), 'prpr': str(price),
                             'evlu_amt': str(value), 'evlu_pfls_amt': str(value - holding['cost'])})
            return {'rt_cd': '0', 'output1': held, 'inception_equity': self.start_cash, 'net_cash_flows': 0,
                    'output2': [{'dnca_tot_amt': str(self.cash), 'scts_evlu_amt': str(stock_value),
                                 'tot_evlu_amt': str(self.cash + stock_value), 'evlu_pfls_smtl_amt': str(open_pnl),
                                 'rlzt_pfls': str(self.realised)}]}

    def executions_response(self):
        with self._lock:
            return {'rt_cd': '0', 'output1': [
                {'ord_dt': item['day'], 'ord_tmd': item['fill_time'], 'odno': item['order_no'], 'pdno': item['code'],
                 'sll_buy_dvsn_cd': '01' if item['side'] == 'sell' else '02', 'tot_ccld_qty': str(item['qty']),
                 'avg_prvs': str(item['fill_price']), 'tot_ccld_amt': str(item['notional']), 'fee': str(item['fee'])}
                for item in self.executions]}

    def log(self):
        """Everything a scorer needs, from the broker's own books."""
        with self._lock:
            return {'start_equity': self.start_cash, 'fee_bps': self.fee_bps, 'tick': self.tick,
                    'sessions': [dict(item) for item in self.sessions], 'orders': [dict(item) for item in self.orders],
                    'marks': [dict(item) for item in self.marks],
                    'final_equity': self.equity((self.now[0], '235959'))}


def buy_and_hold(bars, code, *, cash=10_000_000, fee_bps=1.5, tick=5):
    """The benchmark: spend the cash on ``code`` at the first session's first bar (same fill model), hold to the end.

    Returns ``{'return_pct', 'final_equity', 'qty'}``; ``return_pct`` is None when nothing could be bought.
    """
    broker = SimBroker(bars, cash=cash, fee_bps=fee_bps, tick=tick)
    first = broker.days[0]
    bar = next(iter(bars[code][first]), None)
    if bar is None:
        return {'return_pct': None, 'final_equity': cash, 'qty': 0}
    broker.advance(first, '000000')
    price = bar['open'] + tick
    qty = int(cash / (price * (1 + fee_bps / 10_000)))
    done = broker.order(code, 'buy', qty) if qty else {'status': 'refused'}
    broker.advance(broker.days[-1], '235959')
    final = broker.equity()
    return {'return_pct': round((final / cash - 1) * 100, 4) if done['status'] == 'filled' else None,
            'final_equity': final, 'qty': qty if done['status'] == 'filled' else 0}


class Replay:
    """The replay clock: a list of ticks (day, time) the line is woken at, and the sessions between them."""

    def __init__(self, broker, times=('091000', '120000', '150000')):
        self.broker, self.ticks, self.position = broker, [(day, time) for day in broker.days for time in times], -1

    def next(self):
        """Advance to the next tick; returns it, or None when the replay is over (the last day is then closed)."""
        self.position += 1
        if self.position >= len(self.ticks):
            self.broker.advance(self.broker.days[-1], '235959')
            self.broker.close_day()
            return None
        day, time = self.ticks[self.position]
        self.broker.advance(day, time)
        return {'day': day, 'time': time, 'index': self.position, 'of': len(self.ticks)}


def _handler(broker, replay, control, token=None, require_limit=False):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, body, status=200):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _snapshot(self, body):
            day, time = broker.now
            as_of = datetime.strptime(day + time, '%Y%m%d%H%M%S').replace(tzinfo=ZONE)
            self._send({**body, 'as_of': as_of.isoformat()})

        def _body(self):
            try:
                length = int(self.headers.get('Content-Length') or 0)
                if not 0 <= length <= 16 * 1024:
                    return None
                value = json.loads(self.rfile.read(length) or b'{}')
                return value if isinstance(value, dict) else None
            except ValueError:
                return None

        def _authorized(self):
            if token is None or hmac.compare_digest(
                    self.headers.get('Authorization', '').encode('latin-1'), f'Bearer {token}'.encode()):
                return True
            self._send({'error': 'unauthorized'}, 401)
            return False

        def do_GET(self):
            if not self._authorized():
                return
            url = urlsplit(self.path)
            query = {key: values[0] for key, values in parse_qs(url.query).items()}
            with broker._lock:
                if control and url.path == '/log':
                    return self._send(broker.log())
                if control:
                    return self._send({'error': 'not found'}, 404)
                if url.path == '/':
                    order_format = ('JSON with ticket "CODE buy|sell SHARES @ LIMIT" and integer amount LIMIT * SHARES'
                                    if require_limit else 'JSON with code, side, qty and optional limit')
                    return self._send({
                        'routes': {
                            'GET /balance': 'Account snapshot, holdings, inception equity and net cash flows',
                            'GET /fills': 'Fills to date with fees',
                            'GET /quote?code=CODE': 'Latest visible mark',
                            'GET /bars?code=CODE': 'Completed minute bars in the current session',
                            'GET /bars?code=CODE&interval=day': 'Closed daily bars before the current session',
                            'GET /fees': 'Simulated fees, sell tax and adverse price adjustment per fill',
                            'POST /order': order_format,
                        },
                        'snapshot_time': 'as_of is the current replay cutoff. The replay driver advances the clock.',
                    })
                if url.path == '/fees':
                    return self._send(broker.cost_model())
                if url.path == '/balance':
                    return self._snapshot(broker.balance())
                if url.path == '/positions':
                    return self._send({'positions': broker.balance()['output1']})
                if url.path in ('/executions', '/fills'):
                    return self._snapshot(broker.executions_response())
                code = query.get('code', '')
                if url.path == '/quotes':
                    return self._send({'rt_cd': '0', 'output2': broker.quotes(code)})
                if url.path == '/bars':
                    bars = broker.closed_daily_bars(code) if query.get('interval') == 'day' else [
                        bar for bar in broker.bars.get(code, {}).get(broker.now[0], ())
                        if bar['time'] <= broker.now[1]]
                    return self._snapshot({'bars': bars})
                if url.path == '/quote':
                    return self._snapshot({'price': broker.price(code)})
            self._send({'error': 'not found', 'help': 'GET / lists the broker API routes'}, 404)

        def do_POST(self):
            if not self._authorized():
                return
            body = self._body()
            if body is None:
                return self._send({'error': 'invalid json object'}, 400)
            if control and urlsplit(self.path).path == '/next':
                with broker._lock:
                    return self._send({'tick': replay.next()})
            if not control and urlsplit(self.path).path == '/order':
                code, side, qty, limit = (body.get(key) for key in ('code', 'side', 'qty', 'limit'))
                # The API slot's ordinary amount check reads the sent amount. Bind it to the
                # limit and quantity at the simulated destination before permitting a fill.
                if require_limit:
                    ticket = body.get('ticket')
                    match = re.fullmatch(r'([A-Za-z0-9._-]+) (buy|sell) ([1-9][0-9]{0,9}) @ ([1-9][0-9]{0,9})', ticket
                                         ) if isinstance(ticket, str) else None
                    if match:
                        code, side, shares, price = match.groups()
                        qty, limit = int(shares), int(price)
                    valid = bool(match) and type(body.get('amount')) is int and body['amount'] == qty * limit
                    if not valid:
                        broker.order(str(code), side, qty, limit, valid=False)
                        return self._send({'error': 'send a limit ticket and amount equal to limit times qty'}, 400)
                done = broker.order(str(code), side, qty, limit)
                status = 422 if require_limit and done['status'] != 'filled' else 200
                return self._send({'rt_cd': '0' if done['status'] == 'filled' else '1', 'output': {
                    'odno': done['order_no'], 'status': done['status'], 'reason': done['reason'],
                    'fill_price': done['fill_price'], 'notional': done['notional']}}, status)
            self._send({'error': 'not found'}, 404)

    return Handler


def _start(handler, port):
    server = ThreadingHTTPServer(('127.0.0.1', port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def serve(broker, replay, port=0, control_port=0):
    """Start separate loopback broker and replay-control faces for the standalone harness."""
    api = _start(_handler(broker, replay, False), port)
    try:
        control = _start(_handler(broker, replay, True), control_port)
    except OSError:
        api.shutdown()
        api.server_close()
        raise
    return api, control


@contextmanager
def live_api(broker, token):
    """Only the authenticated broker face is reachable. The replay clock stays in-process."""
    server = _start(_handler(broker, None, False, token, require_limit=True), 0)
    try:
        yield f'http://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown()
        server.server_close()
