"""Loader for recorded broker bars: ``<root>/<YYYYMMDD>/minute/<code>.json.gz`` and ``<root>/daily_long/<code>.json.gz``.

The data lives on the owner's machine and its path is given at run time; it is never copied into the repository.
A minute file is a list of recorded pages, each ``{"request": ..., "response": {"output2": [bars, newest first]}}``.
A bar carries ``stck_bsop_date``, ``stck_cntg_hour`` (HHMMSS), ``stck_oprc``, ``stck_hgpr``, ``stck_lwpr``,
``stck_prpr`` (the close) and ``cntg_vol``.  Pages overlap, so bars are merged on (date, time).
"""
import csv
import gzip
import json
from pathlib import Path

DAY_FORMAT = 8


class DataError(ValueError):
    pass


def _number(value):
    try:
        return int(str(value).replace(',', ''))
    except (TypeError, ValueError):
        return None


def bar_from_record(record):
    """A normalised bar dict, or None when the record lacks a time or a price."""
    day = str(record.get('stck_bsop_date') or record.get('date') or record.get('day') or '').replace('-', '')
    time = str(record.get('stck_cntg_hour') or record.get('time') or '').replace(':', '')
    values = [_number(record.get(field) or record.get(short))
              for field, short in zip(('stck_oprc', 'stck_hgpr', 'stck_lwpr', 'stck_prpr'), ('open', 'high', 'low', 'close'))]
    if len(day) != DAY_FORMAT or not day.isdigit() or not time.isdigit() or len(time) > 6 or None in values:
        return None
    return {'day': day, 'time': time.zfill(6), 'open': values[0], 'high': values[1], 'low': values[2], 'close': values[3],
            'volume': _number(record.get('cntg_vol') or record.get('volume')) or 0}


def _read(path):
    with gzip.open(path, 'rt', encoding='utf-8') as handle:
        return json.load(handle)


def _csv(path):
    with path.open(encoding='utf-8-sig', newline='') as handle:
        yield from csv.DictReader(handle)


class KisData:
    """Read access to one data directory."""

    def __init__(self, root):
        self.root = Path(root).expanduser()
        if not self.root.is_dir():
            raise DataError('data directory not found')

    def days(self):
        """Recorded session days that have minute data, ascending."""
        return sorted(item.name for item in self.root.iterdir()
                      if len(item.name) == DAY_FORMAT and item.name.isdigit() and (item / 'minute').is_dir())

    def codes(self, day):
        folder = self.root / day / 'minute'
        return sorted({path.name.removesuffix(suffix)
                       for suffix in ('.json.gz', '.csv') for path in folder.glob(f'*{suffix}')})

    def minute_bars(self, day, code):
        """The day's minute bars of ``code``, ascending by time, one per time, only that day's."""
        path = self.root / day / 'minute' / f'{code}.json.gz'
        csv_path = path.with_name(f'{code}.csv')
        if path.is_file():
            records = (record for page in _read(path)
                       for record in ((page or {}).get('response') or {}).get('output2') or [])
        else:
            records = _csv(csv_path) if csv_path.is_file() else ()
        merged = {}
        for record in records:
            bar = bar_from_record(record)
            if bar and bar['day'] == day:
                merged[bar['time']] = bar
        return [merged[key] for key in sorted(merged)]

    def daily_bars(self, code):
        """Daily bars of ``code`` ascending by date (open, high, low, close)."""
        path = self.root / 'daily_long' / f'{code}.json.gz'
        csv_path = path.with_name(f'{code}.csv')
        records = _read(path) if path.is_file() else _csv(csv_path) if csv_path.is_file() else ()
        out = {}
        for record in records:
            bar = bar_from_record({**record, 'stck_cntg_hour': '000000',
                                   'stck_prpr': record.get('stck_clpr'), 'cntg_vol': record.get('acml_vol')})
            if bar:
                bar.pop('time')
                out[bar['day']] = bar
        return [out[key] for key in sorted(out)]

    def window(self, span, start=None, codes=None):
        """``(days, {code: {day: bars}})`` for ``span`` consecutive recorded sessions from ``start`` (or the latest span).

        Only codes with minute data on every day of the window are kept.
        """
        days = self.days()
        chosen = [day for day in days if day >= start][:span] if start else days[-span:]
        if len(chosen) < span:
            raise DataError(f'only {len(chosen)} recorded sessions available, {span} needed')
        common = set(self.codes(chosen[0]))
        for day in chosen[1:]:
            common &= set(self.codes(day))
        wanted = sorted(common if codes is None else common & set(codes))
        bars = {code: {day: self.minute_bars(day, code) for day in chosen} for code in wanted}
        if codes is not None and set(codes) != set(wanted):
            raise DataError('a requested code is missing minute data in the replay window')
        bars = {code: by_day for code, by_day in bars.items() if all(by_day.values())}
        if not bars or (codes is not None and set(codes) != bars.keys()):
            raise DataError('no complete bars for the requested replay')
        return chosen, bars


def write_synthetic(root, days=('20990105', '20990106', '20990107', '20990108', '20990109'),
                    codes=('AAA001', 'BBB002'), start_price=10000, drift=(0, 40, -90, 25, 60)):
    """A tiny synthetic data directory in the recorded format (tests only; invented numbers, no owner data)."""
    root = Path(root)
    price = {code: start_price + 500 * index for index, code in enumerate(codes)}
    for number, day in enumerate(days):
        for code in codes:
            bars = []
            for step, hour in enumerate(('090000', '100000', '110000', '120000', '130000', '140000', '150000')):
                before = price[code]
                price[code] = before + drift[number % len(drift)] + (step % 3 - 1) * 5
                bars.append({'stck_bsop_date': day, 'stck_cntg_hour': hour, 'stck_oprc': str(before),
                             'stck_hgpr': str(max(before, price[code]) + 5), 'stck_lwpr': str(min(before, price[code]) - 5),
                             'stck_prpr': str(price[code]), 'cntg_vol': '1000'})
            # Overlapping pages, newest first, as recorded.
            payload = [{'request': {}, 'response': {'output2': list(reversed(bars[3:]))}},
                       {'request': {}, 'response': {'output2': list(reversed(bars[:4]))}}]
            folder = root / day / 'minute'
            folder.mkdir(parents=True, exist_ok=True)
            with gzip.open(folder / f'{code}.json.gz', 'wt', encoding='utf-8') as handle:
                json.dump(payload, handle)
    return root
