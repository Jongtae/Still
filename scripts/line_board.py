"""Read-only local board for one entrusted line's day (#1892).

Run ``python3 scripts/line_board.py`` and open the printed address. The board shows, for one
line and one KST day: the scheduled rounds (the window preparation's runs), each round's
judgment and the reason the line recorded, the condition check that woke it, the order
dispatches Still observed, the line's ledger figures, and the preparation's schedule.

**Read only.** The database is opened with a ``mode=ro`` URI and ``PRAGMA query_only``. The server
answers GET requests only, listens on 127.0.0.1, and never writes, orders, approves, schedules or
changes a delegation, root or setting. Nothing it shows leaves the machine.

**Evidence class (C6).** A dispatch row is Still's observation that an order request was sent
(``tool_events`` ``api_dispatch``); it is not a broker fill. Ledger figures are connection-check
evidence of what the destination reported, and an absent ledger row means no figure was settled.

**Generic (C16).** The board names no broker, site or task. It reads Still's own tables by line id.
"""
import argparse
import json
import os
import sqlite3
import webbrowser
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

KST = timezone(timedelta(hours=9))
PAGE = Path(__file__).with_name('line_board.html')
DEFAULT_PORT = 8792
ROUND_TOOLS = ('preparation', 'condition_check', 'api_dispatch')
NOTE_NO_LEDGER = 'The ledger has no settled figure for this day, so no profit or loss is computed.'
NOTE_DISPATCH = ('A dispatch is Still\'s record that an order request was sent. It is not a fill; '
                 'fills are not recorded here.')
NOTE_NO_ROUNDS = 'No window-preparation round of this line is recorded for this day.'


def default_db():
    data = os.environ.get('AGENTOS_DATA') or Path.home() / '.local/share/agentos'
    return Path(data).expanduser() / 'private' / 'quickstart.db'


def connect_readonly(path):
    """A read-only connection; a write on it raises ``sqlite3.OperationalError``."""
    uri = f'file:{quote(str(path))}?mode=ro'
    db = sqlite3.connect(uri, uri=True, timeout=2)
    db.execute('PRAGMA query_only = ON')
    db.row_factory = sqlite3.Row
    return db


def day_bounds(day):
    start = datetime.combine(date.fromisoformat(day), time(0), KST).timestamp()
    return start, start + 86400


def kst(ts):
    if ts in (None, ''):
        return None
    try:
        value = datetime.fromtimestamp(float(ts), KST)
    except (TypeError, ValueError):
        try:
            value = datetime.fromisoformat(str(ts)).astimezone(KST)
        except ValueError:
            return str(ts)
    return value.strftime('%m-%d %H:%M:%S')


def loads(text):
    if isinstance(text, dict):
        return text
    try:
        value = json.loads(text or '{}')
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def rows(db, sql, args=()):
    """Rows as dicts; a table this database does not have yet reads as empty."""
    try:
        return [dict(row) for row in db.execute(sql, args).fetchall()]
    except sqlite3.OperationalError as error:
        if 'no such table' in str(error):
            return []
        raise


def signals_of(check):
    """What a condition check reported, from its own output record (counts only)."""
    if not check:
        return None
    output = loads(check['data'].get('output'))
    return {'signals': len(output.get('signals') or []),
            'order_requests': len(output.get('order_requests') or []),
            'expires': output.get('expires')}


def dispatch_view(event):
    evidence = loads(event.get('detail')).get('evidence') or {}
    return {'at': kst(event['created']), 'work_id': event['job_id'], 'status': event['status'],
            'identity': evidence.get('identity'), 'operation': evidence.get('operation'),
            'effect': evidence.get('effect'), 'host': evidence.get('host')}


def decision_view(row):
    if not row:
        return None
    return {'id': row['id'], 'made_at': kst(row['made_at']), 'subject': row['subject'],
            'claim': row['claim'], 'state': row['state'], 'outcome': row['outcome'],
            'matched': row['matched'], 'settle_after': kst(row['settle_after'])}


def board(db, line_id, day):
    start, end = day_bounds(day)
    decisions = rows(db, 'SELECT * FROM line_decisions WHERE line_id=? AND made_at>=? AND made_at<? '
                         'ORDER BY made_at', (line_id, start, end))
    by_work = {row['work_id']: row for row in decisions}
    events = rows(db, 'SELECT id, job_id, tool, status, detail, created FROM tool_events '
                      'WHERE created>=? AND created<? AND tool IN (%s) ORDER BY id'
                      % ','.join('?' * len(ROUND_TOOLS)), (start, end) + ROUND_TOOLS)
    for event in events:
        event['data'] = loads(event.get('detail'))
    runs = [e for e in events if e['tool'] == 'preparation' and 'run' in e['data']]
    prep_ids = {e['data'].get('preparation_id') for e in runs if e['job_id'] in by_work}
    runs = sorted((e for e in runs if e['data'].get('preparation_id') in prep_ids),
                  key=lambda e: e['created'])

    rounds = []
    for run in runs:
        job = run['job_id']
        outcome = [e for e in events if e['tool'] == 'preparation' and e['job_id'] == job
                   and 'outcome' in e['data']]
        checks = [e for e in events if e['tool'] == 'condition_check' and e['job_id'] == job]
        dispatches = [e for e in events if e['tool'] == 'api_dispatch' and e['job_id'] == job]
        last_outcome = outcome[-1]['data'] if outcome else None
        rounds.append({
            'run': run['data'].get('run'), 'max_runs': run['data'].get('max_runs'),
            'at': kst(run['created']), 'slot': kst(run['data'].get('slot')) if run['data'].get('slot') else None,
            'work_id': job, 'decision': decision_view(by_work.get(job)),
            'check': signals_of(checks[-1] if checks else None),
            'notice': ({'decision': last_outcome.get('decision'), 'reason': last_outcome.get('reason'),
                        'delivery': last_outcome.get('delivery'), 'next_due': kst(last_outcome.get('next_due'))}
                       if last_outcome else None),
            'orders': [dispatch_view(e) for e in dispatches],
        })

    round_jobs = {r['work_id'] for r in rounds}
    other = [decision_view(d) for d in decisions if d['work_id'] not in round_jobs]
    executions = sorted((dispatch_view(e) for e in events
                         if e['tool'] == 'api_dispatch' and (e['job_id'] in round_jobs or e['job_id'] in by_work)),
                        key=lambda v: v['at'] or '')

    preparations = []
    for row in rows(db, 'SELECT id, title_text, recurrence, every_seconds, max_runs, run_count, state, due_at, '
                        'last_outcome FROM preparations WHERE id IN (%s)' % ','.join('?' * len(prep_ids)),
                     tuple(prep_ids)) if prep_ids else []:
        run_events = [r for r in runs if r['data'].get('preparation_id') == row['id']]
        until = run_events[-1]['data'].get('until') if run_events else None
        preparations.append({
            'id': row['id'], 'title': row['title_text'], 'state': row['state'], 'recurrence': row['recurrence'],
            'every_seconds': row['every_seconds'], 'run_count': row['run_count'], 'max_runs': row['max_runs'],
            'last_outcome': row['last_outcome'], 'until': kst(until) if until else None,
            'next_due': next((r['notice']['next_due'] for r in reversed(rounds) if r['notice']), None),
        })

    ledger_rows = rows(db, 'SELECT * FROM line_ledger_days WHERE line_id=? ORDER BY day DESC LIMIT 7', (line_id,))
    today = next((r for r in ledger_rows if r['day'] == day), None)
    reads = rows(db, 'SELECT COUNT(*) AS n FROM line_ledger_reads WHERE line_id=? AND read_at>=? AND read_at<?',
                 (line_id, start, end))
    protective = rows(db, 'SELECT COUNT(*) AS n FROM line_protective_orders WHERE line_id=? '
                          'AND revoked_at IS NULL AND ended_at IS NULL', (line_id,))
    notes = []
    if not rounds:
        notes.append(NOTE_NO_ROUNDS)
    if today is None:
        notes.append(NOTE_NO_LEDGER)
    notes.append(NOTE_DISPATCH)

    return {
        'line_id': line_id, 'day': day, 'rounds': rounds, 'other_decisions': other,
        'executions': executions, 'preparations': preparations,
        'ledger': {'today': today, 'recent': ledger_rows, 'reads_today': (reads[0]['n'] if reads else 0)},
        'protective_orders_active': (protective[0]['n'] if protective else 0),
        'summary': {
            'rounds': len(rounds), 'max_runs': preparations[0]['max_runs'] if preparations else None,
            'last_round_at': rounds[-1]['at'] if rounds else None,
            'signal_rounds': sum(1 for r in rounds if r['check'] and r['check']['signals']),
            'orders_observed': len(executions), 'pnl_settled': today is not None,
        },
        'notes': notes,
    }


def lines(db):
    return rows(db, 'SELECT line_id, MAX(made_at) AS last_at, COUNT(*) AS decisions FROM line_decisions '
                    'GROUP BY line_id ORDER BY last_at DESC')


class Handler(BaseHTTPRequestHandler):
    server_version = 'LineBoard'

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        try:
            if url.path == '/':
                return self._send(200, 'text/html; charset=utf-8', PAGE.read_bytes())
            if url.path in ('/api/lines', '/api/board'):
                with closing(connect_readonly(self.server.db_path)) as db:
                    if url.path == '/api/lines':
                        payload = {'lines': lines(db)}
                    else:
                        found = lines(db)
                        line_id = (query.get('line') or [found[0]['line_id'] if found else ''])[0]
                        day = (query.get('day') or [datetime.now(KST).date().isoformat()])[0]
                        date.fromisoformat(day)
                        payload = board(db, line_id, day) if line_id else {'error': 'no line recorded'}
                return self._json(200, payload)
            return self._send(404, 'text/plain; charset=utf-8', b'not found')
        except sqlite3.OperationalError as error:
            return self._json(503, {'error': f'database unavailable: {error}'})
        except ValueError:
            return self._json(400, {'error': 'day must be YYYY-MM-DD'})

    def do_POST(self):
        self._send(405, 'text/plain; charset=utf-8', b'read only')

    do_PUT = do_PATCH = do_DELETE = do_POST

    def _json(self, status, payload):
        return self._send(status, 'application/json; charset=utf-8',
                          json.dumps(payload, ensure_ascii=False).encode('utf-8'))

    def _send(self, status, kind, body):
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def log_message(self, *args):
        return


def make_server(db_path, port=DEFAULT_PORT):
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.db_path = Path(db_path)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only local board for an entrusted line\'s day (#1892).')
    parser.add_argument('--db', default=str(default_db()), help='quickstart.db path (default: AGENTOS_DATA)')
    parser.add_argument('--port', type=int, default=DEFAULT_PORT)
    parser.add_argument('--open', action='store_true', help='open the board in the default browser')
    args = parser.parse_args(argv)
    server = make_server(args.db, args.port)
    url = f'http://127.0.0.1:{server.server_address[1]}/'
    print(f'Line board (read only): {url}  — Ctrl+C to stop', flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
