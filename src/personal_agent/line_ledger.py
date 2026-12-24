"""The ledger of an entrusted line (#1831; Secretary Agency Contract, *Entrusted stewardship*, *Line ledger*).

**Source.** A ledger figure is only ever what the destination itself answered to Still's own read: a code-run
secret set carries owner-reviewed ``ledger_reads`` (``draft_formats.LedgerRead``: a GET's host, path and fixed
parameters, and the JSONPath of each figure), and when a run of the line sends a matching GET, Still sends its own
copy (``ApiRequests.code_own_read``) and takes the figures from the response it received (``record``).  Nothing
the owner's AI writes, says or returns is read as a figure; this module has no writer that takes one.

**Unknown.** A figure the response does not carry as exactly one number is recorded as unknown (``None``), never
estimated or carried over from another read.

**Settlement.** The reads of each window between two daily cuts settle into one row per line, source and day:
opening and closing value (the first and last reported total value in the window), and the last reported cash,
realised and open P&L and executions count.  The cut is a time of day the service derives from the line's review
(the periodic account the terms' cadence sets), else the owner's midnight.  A settled row is keyed by line, source
and day and written with ``INSERT OR IGNORE``, so a restart or rerun settles the same day once (C8).

**Evidence class.** Rows are connection-check evidence (C6) of what the destination reported; they never claim
that an action had its intended effect.  The ledger reads through an already-granted connection only, and adds no
Grant, secret, destination or approval semantics.

**Money the owner moved (#2196).** A map with no realised P&L or flow figure cannot tell a withdrawal from a loss.
``money_steps`` finds the steps that look like money moved: value and cash changed by one same amount that open P&L
does not explain.  Only the owner's own answer makes one a flow (``line_ledger_owner_flows``), with the amount the
ledger observed; ``_measure`` then leaves it out of the loss.

``losses`` is the read MANDATE (#1832) uses for loss caps; nothing here enforces a cap.
"""
import json
import re
import unicodedata
from datetime import datetime, time as dt_time, timedelta
from decimal import Decimal, InvalidOperation

from .api_requests import MISSING, WILDCARD, content_digest, decimal_of, parse_path, select

VALUE, CASH, REALISED, OPEN_PNL, EXECUTIONS = 'total_value', 'cash', 'realised_pnl', 'open_pnl', 'executions'
NET_EXTERNAL_FLOW = 'net_external_flow'
FIGURES = (VALUE, CASH, REALISED, OPEN_PNL, EXECUTIONS, NET_EXTERNAL_FLOW)
#: C6: what a ledger row is evidence of.
EVIDENCE_CLASS = 'connection-check'
#: #2196: a step smaller than this share of the value before it is not asked about (interest, a fee).
MIN_STEP_SHARE = Decimal('0.01')
#: More digits than this come from a division, not from a destination.
REPORTED_DIGITS = 20
#: #2196: what the owner said of a step: they moved the money, or they did not.
FLOW_OWNER, FLOW_NOT_OWNER = 'owner', 'not_owner'
#: A bound on the windows one settlement call writes (a long gap leaves the rest to the next call).
MAX_SETTLE_WINDOWS = 400

DDL = '''
CREATE TABLE IF NOT EXISTS line_ledger_reads(
  id INTEGER PRIMARY KEY AUTOINCREMENT, line_id TEXT NOT NULL, source TEXT NOT NULL, work_id TEXT,
  read_at REAL NOT NULL, spec_digest TEXT NOT NULL, content_digest TEXT NOT NULL, host TEXT NOT NULL,
  path TEXT NOT NULL, figures TEXT NOT NULL, evidence_class TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS line_ledger_reads_line ON line_ledger_reads(line_id, source, read_at);
CREATE TABLE IF NOT EXISTS line_ledger_owner_baselines(
  root_id TEXT NOT NULL, window_start REAL NOT NULL, work_id TEXT NOT NULL, value TEXT NOT NULL,
  PRIMARY KEY(root_id, window_start));
CREATE TABLE IF NOT EXISTS line_ledger_owner_flows(
  line_id TEXT NOT NULL, source TEXT NOT NULL, before_read INTEGER NOT NULL, after_read INTEGER NOT NULL,
  amount TEXT NOT NULL, state TEXT NOT NULL, work_id TEXT NOT NULL, created REAL NOT NULL,
  released TEXT NOT NULL DEFAULT '[]',
  PRIMARY KEY(line_id, after_read));
CREATE TABLE IF NOT EXISTS line_ledger_days(
  line_id TEXT NOT NULL, source TEXT NOT NULL, day TEXT NOT NULL,
  window_start REAL NOT NULL, window_end REAL NOT NULL, reads INTEGER NOT NULL,
  opening_value TEXT, closing_value TEXT, cash TEXT, realised_pnl TEXT, open_pnl TEXT, executions TEXT,
  first_read INTEGER, source_read INTEGER, source_digest TEXT, spec_digest TEXT,
  unknown TEXT NOT NULL, evidence_class TEXT NOT NULL, settled_at REAL NOT NULL,
  PRIMARY KEY(line_id, source, day));
'''


def figure(data, name, path):
    """One figure of a response as a decimal string, or None when the response does not carry it as one number.

    ``executions`` is a count: the length of the one list ``path`` reaches, or the number of records a ``[*]``
    path reaches.  Anything else is unknown.
    """
    if data is None:
        return None
    try:
        found = select(data, path)
    except Exception:
        return None
    if name == EXECUTIONS:
        if len(found) == 1 and isinstance(found[0], list):
            return str(len(found[0]))
        if WILDCARD in parse_path(path) and MISSING not in found:
            return str(len(found))
        return None
    values = [value for value in found if value is not MISSING]
    if len(values) != 1 or len(found) != 1:
        return None
    number = decimal_of(values[0])
    return str(number) if number is not None else None


def figures(read, data):
    """Every figure ``read`` names, from ``data`` (the response Still received); unnamed figures are absent."""
    return {name: figure(data, name, path) for name, path in read['values'].items()}


def spec_digest(read):
    return content_digest(read)


def matching_reads(slot, host, path):
    """The set's ledger reads a GET to ``host`` and ``path`` matches (host and exact path)."""
    return [read for read in slot.get('ledger_reads') or () if read['host'] == host and read['path'] == path]


def _cut(moment, cut, *, after):
    """The daily cut (``(tzinfo, hour, minute)``) strictly after, or at or before, ``moment``."""
    tz, hour, minute = cut
    local = datetime.fromtimestamp(moment, tz) if tz is not None else datetime.fromtimestamp(moment).astimezone()
    tz = local.tzinfo
    candidate = datetime.combine(local.date(), dt_time(hour, minute), tzinfo=tz)
    if after:
        while candidate.timestamp() <= moment:
            candidate = datetime.combine(candidate.date() + timedelta(days=1), dt_time(hour, minute), tzinfo=tz)
    else:
        while candidate.timestamp() > moment:
            candidate = datetime.combine(candidate.date() - timedelta(days=1), dt_time(hour, minute), tzinfo=tz)
    return candidate.timestamp()


def cut_after(moment, cut):
    return _cut(moment, cut, after=True)


def cut_at_or_before(moment, cut):
    return _cut(moment, cut, after=False)


def _day(window_end, cut):
    tz = cut[0]
    moment = window_end - 1
    local = datetime.fromtimestamp(moment, tz) if tz is not None else datetime.fromtimestamp(moment).astimezone()
    return local.date().isoformat()


def _decimal(text):
    try:
        return Decimal(text) if text is not None else None
    except InvalidOperation:
        return None


def moved_any(rows, flows):
    """Whether one of ``flows`` falls between the first and the last of ``rows``."""
    return bool({row['id'] for row in rows[1:]} & {flow['after_read'] for flow in flows})


class LineLedger:
    """The ledger rows of one owner store.  No model and no network: reads come in already observed."""

    def __init__(self, store, clock, *, ensure=True):
        self.store, self.clock = store, clock
        if ensure:
            with store.db() as db:
                db.executescript(DDL)

    # -- the one writer of figures -----------------------------------------------------------------------------

    def record(self, line_id, source, read, data, provenance, *, work_id=None, read_at=None, db=None):
        """Record the figures of one response Still itself received for ``read``; returns the row id.

        ``data`` and ``provenance`` are ``ApiRequests.code_own_read``'s, never a value the AI passed.
        """
        if db is None:
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                return self.record(line_id, source, read, data, provenance, work_id=work_id, read_at=read_at, db=db)
        found = figures(read, data)
        cursor = db.execute(
            'INSERT INTO line_ledger_reads(line_id,source,work_id,read_at,spec_digest,content_digest,host,path,figures,'
            'evidence_class) VALUES (?,?,?,?,?,?,?,?,?,?)',
            (line_id, source, work_id, self.clock() if read_at is None else read_at, spec_digest(read), provenance.get('content_digest') or '',
             read['host'], read['path'], json.dumps(found, sort_keys=True), EVIDENCE_CLASS))
        return cursor.lastrowid

    # -- reads ---------------------------------------------------------------------------------------------------

    def reads(self, line_id, db, *, source=None, since=None, until=None):
        sql, args = 'SELECT * FROM line_ledger_reads WHERE line_id=?', [line_id]
        if source is not None:
            sql, args = sql + ' AND source=?', [*args, source]
        if since is not None:
            sql, args = sql + ' AND read_at>=?', [*args, since]
        if until is not None:
            sql, args = sql + ' AND read_at<?', [*args, until]
        return [{**dict(row), 'figures': json.loads(row['figures'])} for row in db.execute(sql + ' ORDER BY read_at,id', args)]

    def sources(self, line_id, db):
        return [row[0] for row in db.execute('SELECT DISTINCT source FROM line_ledger_reads WHERE line_id=? ORDER BY source',
                                             (line_id,))]

    def days(self, line_id, db, *, source=None, limit=7):
        sql, args = 'SELECT * FROM line_ledger_days WHERE line_id=?', [line_id]
        if source is not None:
            sql, args = sql + ' AND source=?', [*args, source]
        rows = db.execute(sql + ' ORDER BY window_end DESC LIMIT ?', [*args, limit]).fetchall()
        return [{**dict(row), 'unknown': json.loads(row['unknown'])} for row in rows]

    # -- money the owner moved (#2196) ---------------------------------------------------------------------------

    @staticmethod
    def money_steps(rows):
        """``(before, after, amount)`` of each pair of neighbouring reads that looks like money moved in or out.

        Value and cash changed by the same amount, once a change in open P&L is taken out of the value.  A loss on
        something held moves value and not cash; a purchase or sale moves cash and not value.  A map with no cash
        figure, or with its own flow figures, has none.
        """
        found = []
        rows = [row for row in rows if _decimal(row['figures'].get(VALUE)) is not None]
        for before, after in zip(rows, rows[1:]):
            first, last = before['figures'], after['figures']
            if before['spec_digest'] != after['spec_digest'] or REALISED in last or NET_EXTERNAL_FLOW in last:
                continue
            cash = LineLedger._delta(first, last, (CASH,))
            open_pnl = LineLedger._delta(first, last, (OPEN_PNL,)) if OPEN_PNL in last else Decimal(0)
            if not cash or open_pnl is None:
                continue
            opening, closing = _decimal(first[VALUE]), _decimal(last[VALUE])
            if closing - opening - open_pnl == cash and abs(cash) >= max(opening, closing) * MIN_STEP_SHARE:
                found.append((before, after, cash))
        return found

    @staticmethod
    def owner_flows(line_id, db, *, state=None):
        """What the owner said of the line's money steps, oldest first."""
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_ledger_owner_flows'").fetchone() is None:
            return []
        rows = db.execute('SELECT * FROM line_ledger_owner_flows WHERE line_id=? ORDER BY after_read', (line_id,)).fetchall()
        return [dict(row) for row in rows if state is None or row['state'] == state]

    @staticmethod
    def _capital(rows, flows):
        """``[(basis, moved)]`` at each of ``rows``: what is still invested, and the money the owner moved so far.

        Average cost, as for a holding: a deposit adds itself, a withdrawal takes out its share of the capital and so
        of the gain or loss.  Neither changes the loss as a share of the capital, and taking out gains never leaves
        a line without a basis.
        """
        amounts = {flow['after_read']: _decimal(flow['amount']) for flow in flows}
        basis, moved, out = _decimal(rows[0]['figures'][VALUE]), Decimal(0), []
        for index, row in enumerate(rows):
            amount = amounts.get(row['id'], Decimal(0)) if index else Decimal(0)
            if amount > 0:
                basis += amount
            elif amount < 0:
                value = _decimal(row['figures'][VALUE])
                basis = basis * value / (value - amount)
            moved += amount
            out.append((basis, moved))
        return out

    @classmethod
    def ever_reached(cls, rows, flows, *, day, fixed, pct):
        """Whether a limit was reached at any of ``rows``, a window's reads, with the owner's flows left out.

        True as well when this cannot tell: the window holds no owner flow, so none explains the breach, or
        ``_measure`` would judge some of its reads by reported results or not at all, and not by value as here.
        """
        if (not moved_any(rows, flows) or len({row['spec_digest'] for row in rows}) != 1
                or any(name in row['figures'] for row in rows for name in (REALISED, NET_EXTERNAL_FLOW))):
            return True
        rows = [row for row in rows if _decimal(row['figures'].get(VALUE)) is not None]
        opening = _decimal(rows[0]['figures'][VALUE])
        for row, (basis, moved) in zip(rows, cls._capital(rows, flows)):
            value = _decimal(row['figures'][VALUE])
            loss = opening + moved - value
            if fixed is not None and loss >= Decimal(str(fixed)):
                return True
            if pct is not None:
                capital, part = (opening, loss) if day else (basis, basis - value)
                if part > 0 and part >= capital * Decimal(str(pct)) / 100:
                    return True
        return False

    # -- settlement ----------------------------------------------------------------------------------------------

    @staticmethod
    def summary(reads):
        """Opening and closing figures of one window's reads; a figure no read reported is unknown."""
        def known(name):
            return [(row['id'], row['figures'][name]) for row in reads if row['figures'].get(name) is not None]
        values = known(VALUE)
        out = {'opening_value': values[0][1] if values else None, 'closing_value': values[-1][1] if values else None}
        for name in (CASH, REALISED, OPEN_PNL, EXECUTIONS):
            found = known(name)
            out[name] = found[-1][1] if found else None
        named = set().union(*(row['figures'] for row in reads)) if reads else set(FIGURES)
        out['unknown'] = sorted(name for name in FIGURES if name in named and not known(name)) if reads else sorted(FIGURES)
        return out

    def settle(self, line_id, cut, *, now=None):
        """Settle every closed window of the line's reads not settled yet; returns the number of rows written."""
        now = self.clock() if now is None else now
        written = 0
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            for source in self.sources(line_id, db):
                last = db.execute('SELECT window_end FROM line_ledger_days WHERE line_id=? AND source=? '
                                  'ORDER BY window_end DESC LIMIT 1', (line_id, source)).fetchone()
                if last is not None:
                    start = last['window_end']
                else:
                    first = db.execute('SELECT MIN(read_at) FROM line_ledger_reads WHERE line_id=? AND source=?',
                                       (line_id, source)).fetchone()[0]
                    start = cut_at_or_before(first, cut)
                for _ in range(MAX_SETTLE_WINDOWS):
                    end = cut_after(start, cut)
                    if end > now:
                        break
                    rows = self.reads(line_id, db, source=source, since=start, until=end)
                    summary = self.summary(rows)
                    closing = rows[-1] if rows else None
                    cursor = db.execute(
                        'INSERT OR IGNORE INTO line_ledger_days(line_id,source,day,window_start,window_end,reads,'
                        'opening_value,closing_value,cash,realised_pnl,open_pnl,executions,first_read,source_read,'
                        'source_digest,spec_digest,unknown,evidence_class,settled_at) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (line_id, source, _day(end, cut), start, end, len(rows), summary['opening_value'],
                         summary['closing_value'], summary[CASH], summary[REALISED], summary[OPEN_PNL],
                         summary[EXECUTIONS], rows[0]['id'] if rows else None, closing['id'] if closing else None,
                         closing['content_digest'] if closing else None, closing['spec_digest'] if closing else None,
                         json.dumps(summary['unknown']), EVIDENCE_CLASS, now))
                    written += cursor.rowcount
                    start = end
        return written

    # -- the read MANDATE (#1832) uses -----------------------------------------------------------------------

    def losses(self, line_id, cut, *, since=None, now=None, db=None, day_opening=None):
        """Each source's settlement-day and cumulative loss, adjusted for external flows when possible.

        The cumulative amount and share are both measured from ``since``.
        A window with one complete observation starts at zero loss.
        A supplied day opening is an account value for this settlement window. It has no source counters.
        """
        if db is None:
            with self.store.db() as db:
                db.execute('BEGIN')
                return self.losses(line_id, cut, since=since, now=now, db=db, day_opening=day_opening)
        now = self.clock() if now is None else now
        window = cut_at_or_before(now, cut)
        # ``db`` may be the dispatch's own transaction so a cap is measured where the order is reserved.
        sources = self.sources(line_id, db)
        if not sources and day_opening is not None:
            return {'owner': {'day': self._measure([], day=True, start=window, supplied_opening=day_opening),
                              'cumulative': self._measure([], day=False, start=since)}}
        out = {}
        # #2138: every read is kept, so each window is measured from complete data; only the windows' reads load.
        lower = None if since is None else min(since, window)
        flows = self.owner_flows(line_id, db, state=FLOW_OWNER)
        for source in sources:
            rows = self.reads(line_id, db, source=source, since=lower)

            def measure(start, *, day=False):
                selected = [row for row in rows if (start is None or row['read_at'] >= start) and row['read_at'] <= now]
                if day and day_opening is not None:
                    # A single owner value cannot be attributed to several ledger sources.
                    if len(sources) != 1:
                        return self._measure([], day=True, start=start)
                    return self._measure(selected, day=True, start=start, supplied_opening=day_opening, flows=flows)
                return self._measure(selected, day=day, start=start, flows=flows)

            out[source] = {'day': measure(window, day=True), 'cumulative': measure(since)}
        return out

    @staticmethod
    def _delta(first, last, names):
        """Change in the sum of the named figures, when both endpoints report them."""
        opening = [_decimal(first.get(name)) for name in names]
        closing = [_decimal(last.get(name)) for name in names]
        return sum(closing) - sum(opening) if None not in opening and None not in closing else None

    @classmethod
    def _measure(cls, rows, *, day, start, supplied_opening=None, flows=()):
        has_reads = bool(rows)
        names = (VALUE, REALISED, OPEN_PNL, NET_EXTERNAL_FLOW)
        rows = [row for row in rows if any(name in row['figures'] for name in names)]
        # Skip reads that cannot open an observed valuation or P&L series.
        for index, row in enumerate(rows):
            figures = row['figures']
            if _decimal(figures.get(VALUE)) is not None or cls._delta(figures, figures, (REALISED, OPEN_PNL)) is not None:
                rows = rows[index:]
                break
        else:
            rows = []
        opening = basis = supplied_opening
        latest = change = None
        flows_unadjusted, share_loss = False, None
        if supplied_opening is not None and not has_reads:
            latest, change = supplied_opening, Decimal(0)
        comparable = rows and all(row['spec_digest'] == rows[0]['spec_digest'] for row in rows)
        if comparable and supplied_opening is None:
            first, last = rows[0]['figures'], rows[-1]['figures']
            opening = _decimal(first.get(VALUE))
            latest = _decimal(last.get(VALUE))
            flow = cls._delta(first, last, (NET_EXTERNAL_FLOW,))
            change = cls._delta(first, last, (REALISED, OPEN_PNL))
            if opening is not None and latest is not None:
                if change is not None and flow is None:
                    # Change in value equals change in P&L plus external flow.
                    flow = latest - opening - change
                elif change is None and flow is not None:
                    change = latest - opening - flow
            if opening is not None:
                # A share of cumulative capital includes flows; a share of the day's opening does not.
                basis = opening if day else opening + flow if flow is not None else None
        # Value-only maps keep the original series, even across an edit of the value path.
        # A window spanning an adjustment-map change still needs comparable observations.
        value_only = all(not any(name in row['figures'] for name in names[1:]) for row in rows)
        if change is None and (comparable or value_only):
            known = [row for row in rows if _decimal(row['figures'].get(VALUE)) is not None]
            if known:
                rows = known
                opening = basis = (supplied_opening if supplied_opening is not None
                                   else _decimal(rows[0]['figures'][VALUE]))
                latest = _decimal(rows[-1]['figures'][VALUE])
                # #2196: money the owner said they moved is no gain or loss; another flow may still be in the change.
                capital, moved = cls._capital(rows, flows)[-1]
                change = latest - opening - moved
                if not day and moved_any(rows, flows):
                    basis, share_loss = capital, max(Decimal(0), capital - latest)
                flows_unadjusted = True
        return {'since': rows[0]['read_at'] if rows and not day else start,
                ('opening' if day else 'baseline'): opening, 'latest': latest, 'basis': basis,
                'change': change, 'loss': max(Decimal(0), -change) if change is not None else None,
                'unknown': change is None, 'flows_unadjusted': flows_unadjusted,
                # The loss on what is still invested, which a share of it is judged by; an amount limit keeps ``loss``.
                **({'share_loss': share_loss} if share_loss is not None else {})}


# -- progress against the terms ------------------------------------------------------------------------------

#: A number followed by the percent sign; no words of any language (C16).
_PERCENT = re.compile(r'(\d[\d,]*(?:\.\d+)?)\s*%')


def percent(words):
    """The one percentage the owner's words state, as a positive ``Decimal``, or None.

    Only words with exactly one number written with a percent sign parse (other numbers, such as a duration,
    are words; a full-width sign is normalized).  An amount, a unit or several percentages stay the owner's
    words: the ledger shows figures beside them but no numeric progress, and the terms are never rewritten.
    """
    if not isinstance(words, str):
        return None
    found = _PERCENT.findall(unicodedata.normalize('NFKC', words))
    if len(found) != 1:
        return None
    try:
        value = Decimal(found[0].replace(',', ''))
    except InvalidOperation:
        return None
    return value if value > 0 else None


def progress(terms, cumulative):
    """Numeric progress of the cumulative change against the running terms, where their words parse.

    ``{'change_percent', 'target_percent', 'target_share', 'loss_percent', 'loss_share'}``; a part is None when
    its number is unknown or its words do not parse.
    """
    baseline, change = cumulative.get('baseline'), cumulative.get('change')
    moved = (change / baseline * 100) if baseline and change is not None else None
    target, loss = percent(terms.get('target')), percent(terms.get('largest_loss'))
    return {'change_percent': moved, 'target_percent': target, 'loss_percent': loss,
            'target_share': moved / target * 100 if moved is not None and target else None,
            'loss_share': max(Decimal(0), -moved) / loss * 100 if moved is not None and loss else None}


def amount(value):
    """A figure as text: the reported number unchanged, or None.

    A share of the capital left after a withdrawal rarely ends; only its text is rounded, never what a limit is judged by.
    """
    if isinstance(value, Decimal) and len(value.as_tuple().digits) > REPORTED_DIGITS:
        value = value.quantize(Decimal('0.01')) if abs(value) >= 1 else Decimal(f'{value:.6g}')
    return None if value is None else format(value, 'f') if isinstance(value, Decimal) else str(value)


def rounded(value, places=2):
    return None if value is None else format(value.quantize(Decimal(1).scaleb(-places)), 'f')
