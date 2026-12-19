"""Extract attributable KIS observations from the read-only Still record."""
import collections
from contextlib import closing
from decimal import Decimal
from datetime import datetime
import json
import re
from urllib.parse import urlsplit

from ..config import KST, readonly
from ..sim.objparse import objects, walk
from . import MissingStartingBalance

SYMBOL = re.compile(r'(?<![A-Z0-9])(?:[0-9]{6}|[0-9]{4}|[A-Z][A-Z0-9]{5,7}|10[01][A-Z][0-9]{3,4})(?![A-Z0-9])')
LABEL = re.compile(
    r"(?:^|[\n,\[\{])\s*['\"]?([0-9]{6}|[0-9]{4}|[A-Z][A-Z0-9]{5,7}|10[01][A-Z][0-9]{3,4})"
    r"['\"]?\s*(?=[:,'\"\[{ (])", re.MULTILINE
)
QUOTE_MARKET = re.compile(r'^\s*(\d{6})\s+(NX|J|UN)\s', re.MULTILINE)
PRIVATE_KEYS = {'cano', 'acnt_prdt_cd', 'appkey', 'appsecret', 'app_key', 'app_secret', 'access_token',
                'authorization', 'token', 'hash', 'ordr_empno'}


def clean(value):
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()
                if k.casefold() not in PRIVATE_KEYS and not k.startswith('ctx_area_')}
    if isinstance(value, list):
        return [clean(v) for v in value]
    return value


def classify(data):
    keys = data.keys()
    if 'stck_cntg_hour' in keys:
        if 'futs_prpr' in keys:
            return 'futures'
        if 'bstp_nmix_prpr' in keys:
            return 'index'
        if 'stck_prpr' in keys:
            return 'stock'
    if 'stck_bsop_date' in keys and 'stck_clpr' in keys:
        return 'daily'
    if {'askp1', 'bidp1'} & keys:
        return 'asking'
    if 'mksc_shrn_iscd' in keys and 'data_rank' in keys:
        return 'rank'
    if 'stck_prpr' in keys:
        return 'quote'
    if 'bstp_nmix_prpr' in keys:
        return 'index_quote'
    if any(k in keys for k in ('frgn_ntby_qty', 'orgn_ntby_qty')):
        return 'investor'
    if 'trad_dt' in keys and {'fee', 'sll_amt'} <= keys:
        return 'profit'
    if 'stnd_iscd' in keys and 'prdt_name' in keys:
        return 'info'
    return None


def symbol_from(text, pos, parents, data, kind, names):
    for key in ('stck_shrn_iscd', 'futs_shrn_iscd', 'mksc_shrn_iscd', 'pdno', 'symbol', 'sym'):
        symbol = data.get(key)
        if isinstance(symbol, str) and SYMBOL.fullmatch(symbol):
            return symbol
    for parent in reversed(parents):
        if SYMBOL.fullmatch(parent):
            return parent
    if data.get('hts_kor_isnm') in names:
        return names[data['hts_kor_isnm']]
    # The assistant often prints a symbol on the same line as the JSON, then a
    # long (possibly truncated) array of bars. Date/price numerals inside the
    # array do not change the scope.
    left = text[:pos]
    lines = left.split('\n')
    for line in reversed(lines):
        match = LABEL.match(line)
        if match:
            code = match[1]
            if kind in ('index', 'index_quote') and len(code) != 4:
                continue
            if kind == 'futures' and code.isdigit() and not code.startswith(('100', '101')):
                continue
            if kind in ('stock', 'asking', 'daily', 'quote', 'investor') and not (
                len(code) == 6 and code.isdigit()
            ):
                continue
            return code
        quoted = re.match(r"\s*\[\s*['\"](\d{6})(?::\d{8})?['\"]", line)
        if quoted and kind in ('stock', 'quote', 'asking', 'daily', 'investor'):
            return quoted[1]
        # An older labeled line cannot safely identify a new labeled dataset.
        if re.match(r'^\s*(?:sector|spot|future|index|bars|minute_bars|cash|open)\b', line) and (
            '{' in line or '[' in line
        ):
            break
    return None


def is_balance(raw):
    output1 = raw.get('output1')
    output2 = raw.get('output2')
    return (isinstance(output1, list) and isinstance(output2, list) and bool(output2)
            and isinstance(output2[0], dict) and 'dnca_tot_amt' in output2[0]
            and all(isinstance(row, dict) and 'pdno' in row for row in output1))


def starting_balance(db, cutoff):
    for excerpt, in db.execute(
        "SELECT excerpt FROM work_read_results WHERE tool='code_run' AND created<=? "
        "AND instr(excerpt, 'dnca_tot_amt')>0 ORDER BY created DESC,id DESC", (cutoff,),
    ):
        balances = [raw for _, item in objects(excerpt) for _, raw in walk(item) if is_balance(raw)]
        if balances:
            latest = balances[-1]
            return clean({'output1': latest['output1'], 'output2': latest['output2']})
    start = datetime.fromtimestamp(cutoff, KST).isoformat()
    raise MissingStartingBalance(f'no complete KIS balance at or before replay window start {start}')


class Record:
    def __init__(self, db_path, day, *, bars, suffix, cutoff):
        self.day = day.replace('-', '')
        start = datetime.fromisoformat(day).replace(tzinfo=KST).timestamp()
        self.series = collections.defaultdict(dict)
        self.snapshots = collections.defaultdict(dict)
        self.prior_orders = {}
        self.cutoff = cutoff
        self.endpoints = collections.Counter()
        self.unattributed = collections.Counter()
        with closing(readonly(db_path, capture=True)) as db:
            self.balance = starting_balance(db, cutoff)
            for detail, in db.execute(
                "SELECT detail FROM tool_events WHERE tool='code_run' AND created>=? AND created<?",
                (start, start + 86400),
            ):
                for request in json.loads(detail or '{}').get('evidence', {}).get('requests', []):
                    host = urlsplit('//' + request.get('host', '')).hostname or ''
                    if host == suffix or host.endswith('.' + suffix):
                        self.endpoints[request['path'].rsplit('/', 1)[-1]] += 1
            excerpts = db.execute(
                "SELECT id, created, excerpt FROM work_read_results WHERE tool='code_run' "
                "AND created>=? AND created<? ORDER BY created,id", (start, start + 86400)
            ).fetchall()
        names = {}
        for _, at, excerpt in excerpts:
            extracted = list(objects(excerpt))
            # A completed header can identify the symbol of following bars
            # even when stdout was cut in the middle of output2.
            future_codes = {data['futs_shrn_iscd'] for _, item in extracted for _, data in walk(item)
                            if isinstance(data.get('futs_shrn_iscd'), str)}
            future = next(iter(future_codes)) if len(future_codes) == 1 else None
            for pos, item in extracted:
                self.ingest(at, excerpt, pos, item, names, future, cutoff=cutoff)
        for path, markets, days in bars:
            recorded = json.loads(path.read_text())
            for code, data in recorded.get('index', {}).items():
                for row in data.get('output2', ()):
                    if date := (days.get(row['stck_bsop_date']) if days else row['stck_bsop_date']):
                        self.series[('index', code, 'J')][date + row['stck_cntg_hour']] = dict(row, stck_bsop_date=date)
            for symbol, rows in recorded.get('stock', {}).items():
                if not rows:
                    continue
                for market in markets:
                    series = self.series[('stock', symbol, market)]
                    for row in rows:
                        if date := (days.get(row['stck_bsop_date']) if days else row['stck_bsop_date']):
                            series[date + row['stck_cntg_hour']] = dict(row, stck_bsop_date=date)
        self.derive_daily()
        self.series = {key: sorted(values.items()) for key, values in self.series.items()}
        self.snapshots = {key: sorted(values.items()) for key, values in self.snapshots.items()}

    def derive_daily(self):
        """Daily bars for days the minute bars cover and the record holds no daily row for."""
        for (kind, symbol, market), rows in list(self.series.items()):
            if kind != 'stock':
                continue
            days = collections.defaultdict(list)
            for stamp, row in sorted(rows.items()):
                days[stamp[:8]].append(row)
            for date, part in days.items():
                highs, lows = ([int(r.get(key) or r['stck_prpr']) for r in part] for key in ('stck_hgpr', 'stck_lwpr'))
                self.series['daily', symbol, market].setdefault(date + '153000', {
                    'stck_bsop_date': date, 'stck_oprc': part[0].get('stck_oprc') or part[0]['stck_prpr'],
                    'stck_hgpr': str(max(highs)), 'stck_lwpr': str(min(lows)), 'stck_clpr': part[-1]['stck_prpr'],
                    'acml_vol': str(sum(int(r.get('cntg_vol') or 0) for r in part))})

    def day_quote(self, symbol, market, now):
        """The current-price fields the day's minute bars support, or {}."""
        cutoff = now.strftime('%Y%m%d%H%M%S')
        rows = self.bars('stock', symbol, market, cutoff)
        if not rows:
            return {}
        price = int(rows[0]['stck_prpr'])
        quote = {'stck_oprc': rows[-1].get('stck_oprc') or rows[-1]['stck_prpr'],
                 'stck_hgpr': str(max(int(r.get('stck_hgpr') or r['stck_prpr']) for r in rows)),
                 'stck_lwpr': str(min(int(r.get('stck_lwpr') or r['stck_prpr']) for r in rows)),
                 'acml_vol': str(sum(int(r.get('cntg_vol') or 0) for r in rows))}
        prior = [r for r in self.bars('daily', symbol, market, cutoff, include_prior=True)
                 if r['stck_bsop_date'] < cutoff[:8]]
        if prior:
            base = int(prior[0]['stck_clpr'])
            quote.update(stck_sdpr=str(base), prdy_vrss=str(price - base), prdy_ctrt=f'{100 * (price - base) / base:.2f}')
        return quote

    def book(self, symbol, market, now, *, session_open):
        """The captured book, unless a later minute bar has traded since it was seen.

        A live capture holds books only when a run asked for one, so the last one
        can be hours old by the replayed minute (2026-12-18: books of 12:06 and
        12:26 answered every request until the close, and each signal was held as
        stale). A book older than the newest bar is replaced by one around that bar.
        """
        seen = None
        for stamp, row in reversed(self.snapshots.get(('asking', symbol, market), ())):
            if stamp <= now.timestamp():
                seen = (stamp, row)
                break
        rows = self.bars('stock', symbol, market, now.strftime('%Y%m%d%H%M%S'))
        if rows and session_open:
            last = datetime.strptime(rows[0]['stck_bsop_date'] + rows[0]['stck_cntg_hour'],
                                     '%Y%m%d%H%M%S').replace(tzinfo=KST).timestamp()
            if seen is None or seen[0] < last:
                return self.day_book(symbol, market, now)
        return seen[1] if seen else {}

    def day_book(self, symbol, market, now):
        """A one-tick book around the last minute bar's price; the size is nominal."""
        rows = self.bars('stock', symbol, market, now.strftime('%Y%m%d%H%M%S'))
        if not rows:
            return {}
        prices = [int(r['stck_prpr']) for r in rows]
        # #2006: a day's bars can hold a few prints off the tick (trades at an average price); they do not set it.
        tick = 5 if len(prices) < 6 else max(t for t in (1, 5, 10, 50, 100, 500, 1000)
                                             if t == 1 or sum(p % t == 0 for p in prices) >= 0.95 * len(prices))
        price = prices[0] - prices[0] % tick
        book = {'aspr_acpt_hour': now.strftime('%H%M%S')}
        for level in range(1, 6):
            book.update({f'askp{level}': str(price + tick * (level - 1)), f'bidp{level}': str(price - tick * level),
                         f'askp_rsqn{level}': '10000', f'bidp_rsqn{level}': '10000'})
        return book

    def ingest(self, at, excerpt, pos, item, names, future, *, cutoff):
        for parents, raw in walk(item):
            if is_balance(raw):
                for row in raw['output1']:
                    if name := row.get('prdt_name'):
                        names[name] = row['pdno']
                    self.snapshots['balance_price', row['pdno'], 'J'][at] = clean(row)
            if (at <= cutoff and {'ord_dt', 'ord_tmd', 'odno', 'ord_qty'} <= raw.keys()
                    and str(raw['ord_dt']) <= self.day):
                self.prior_orders[raw['ord_dt'], raw['odno']] = clean(raw)
            kind = classify(raw)
            if not kind:
                continue
            row = clean(raw)
            symbol = symbol_from(excerpt, pos, parents, row, kind, names)
            if not symbol and kind == 'futures':
                symbol = future
            if not symbol and kind in ('rank', 'profit'):
                symbol = str(row.get('pdno') or '')
            if not symbol:
                self.unattributed[kind] += 1
                continue
            name = raw.get('hts_kor_isnm') or raw.get('prdt_name')
            if name:
                names[name] = symbol
            market = 'J'
            for label in QUOTE_MARKET.finditer(excerpt, 0, pos):
                if label[1] == symbol:
                    market = label[2]
            if kind == 'asking' and (
                '080000' <= str(row.get('aspr_acpt_hour', '')) < '085000'
                or '154000' <= str(row.get('aspr_acpt_hour', '')) < '200000'
            ):
                # A streamed book with a current timestamp outside the KRX
                # continuous session is the recorded extended-session quote.
                market = 'NX'
            if kind == 'profit' and row.get('trad_dt', '') >= self.day:
                continue
            if kind in ('stock', 'index', 'futures', 'daily'):
                date = str(row.get('stck_bsop_date') or self.day)
                clock = str(row.get('stck_cntg_hour') or '153000').zfill(6)
                if re.fullmatch(r'\d{8}', date) and re.fullmatch(r'\d{6}', clock):
                    row['stck_bsop_date'] = date
                    self.series[kind, symbol, market][date + clock] = row
            else:
                subkey = row.get('trad_dt', '') if kind == 'profit' else ''
                dedup = (at, subkey)
                self.snapshots[kind, symbol, market][dedup if subkey else at] = row

    def bars(self, kind, symbol, market, cutoff, start='', end='', include_prior=False):
        date = cutoff[:8]
        end = min(end or cutoff, cutoff)
        rows = self.series.get((kind, symbol, market), ())
        return [row for stamp, row in reversed(rows) if start <= stamp <= end
                and (include_prior or stamp[:8] == date)]

    def snapshot(self, kind, symbol, market, at):
        for stamp, row in reversed(self.snapshots.get((kind, symbol, market), ())):
            if stamp <= at:
                return row
        return None

    def index_quote(self, code, now):
        """The index quote of the minute bars so far, with its change from the day before, or {}."""
        rows = self.bars('index', code, 'J', now.strftime('%Y%m%d%H%M%S'), include_prior=True)
        if not rows:
            return {}
        today = [row for row in rows if row['stck_bsop_date'] == rows[0]['stck_bsop_date']]
        quote = {'bstp_nmix_prpr': today[0]['bstp_nmix_prpr'], 'bstp_nmix_oprc': today[-1]['bstp_nmix_oprc'],
                 'bstp_nmix_hgpr': max((row['bstp_nmix_hgpr'] for row in today), key=Decimal),
                 'bstp_nmix_lwpr': min((row['bstp_nmix_lwpr'] for row in today), key=Decimal)}
        if len(today) < len(rows):
            before = Decimal(rows[len(today)]['bstp_nmix_prpr'])
            change = Decimal(quote['bstp_nmix_prpr']) - before
            quote.update(prdy_nmix=str(before), bstp_nmix_prdy_vrss=str(change),
                         bstp_nmix_prdy_ctrt=str(round(100 * change / before, 2)))
        return quote

    def price(self, symbol, market, now, side=None):
        cutoff = now.strftime('%Y%m%d%H%M%S')
        current = []
        for kind in ('quote', 'asking', 'balance_price'):
            for stamp, row in reversed(self.snapshots.get((kind, symbol, market), ())):
                if stamp <= now.timestamp():
                    value = row.get('stck_prpr') or row.get('prpr')
                    if not value and kind == 'asking' and side:
                        value = row.get('askp1' if side == '02' else 'bidp1')
                    if value:
                        current.append((stamp, value))
                        break
        bars = self.bars('stock', symbol, market, cutoff, include_prior=True)
        if bars:
            date = bars[0]['stck_bsop_date']
            clock = bars[0]['stck_cntg_hour']
            stamp = datetime.strptime(date + clock, '%Y%m%d%H%M%S').replace(tzinfo=KST).timestamp()
            current.append((stamp, bars[0]['stck_prpr']))
        return str(max(current, default=(0, ''))[1])
