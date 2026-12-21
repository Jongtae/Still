"""Loopback HTTPS server for recorded broker profiles."""
import argparse
from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatchcase
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import ssl
import threading
import time
import traceback
from urllib.parse import parse_qs, urlsplit

from ..config import KST, load_day


@dataclass(frozen=True)
class Endpoint:
    method: str
    path: str
    tr_id: str
    kind: str


def endpoint_list(path):
    return tuple(Endpoint(**row) for row in json.loads(path.read_text()))


def match_endpoint(endpoints, method, path, tr_id):
    return next((route for route in endpoints if route.method == method and route.path == path
                 and fnmatchcase(tr_id, route.tr_id)), None)


def atomic_json(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False) + '\n')
    tmp.replace(path)


def session_open(intervals, now):
    clock = now.strftime('%H%M%S')
    return now.weekday() < 5 and any(start <= clock < end for start, end in intervals)


def limit_fill(price, limit, *, buying):
    if buying:
        return min(price, limit) if price <= limit else None
    return max(price, limit) if price >= limit else None


class Broker:
    def __init__(self, profile, ledger, log_path):
        self.profile = profile
        self.ledger = ledger
        self.log_path = log_path
        self.lock = threading.Lock()

    def request(self, method, path, params, body, tr_id, work, now):
        route = match_endpoint(self.profile.ENDPOINTS, method, path, tr_id)
        with self.lock:
            if now is None:
                status, result = 503, self.profile.refusal('TWIN_CLOCK_UNAVAILABLE', 'Twin clock unavailable')
            elif body is None:
                status, result = 400, self.profile.refusal('TWIN_BAD_REQUEST', 'Malformed JSON body')
            elif route is None:
                status, result = 404, self.profile.refusal('TWIN_ENDPOINT', 'Unrecorded broker endpoint')
            else:
                try:
                    status, result = 200, self.ledger.dispatch(route, params, body, tr_id, now)
                except (TypeError, ValueError, ArithmeticError):
                    status, result = 400, self.profile.refusal('TWIN_BAD_REQUEST', 'Invalid broker request')
                except Exception:  # The simulator's own fault must be in the log, not only a dropped connection.
                    traceback.print_exc()
                    status, result = 500, self.profile.refusal('TWIN_ERROR', 'Simulated broker error')
            record = {'at': now.isoformat() if now is not None else None, 'method': method,
                      'path': route.path if route else None, 'tr_id': tr_id if route else None,
                      'kind': route.kind if route else None, 'work_id': work, 'http': status,
                      **self.profile.log_fields(result, params, body or {}, route)}
            with self.log_path.open('a') as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + '\n')
            return status, result


def handle(broker, offset_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def date_time_string(self, timestamp=None):
            # The broker's own clock: a run compares the Date header with the time it was started at.
            try:
                offset = float(offset_path.read_text())
            except (OSError, ValueError):
                offset = 0
            return super().date_time_string(time.time() + offset if timestamp is None else timestamp)

        def service(self):
            url = urlsplit(self.path)
            query = {k.upper(): v[-1] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
            body = {}
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 <= size <= 1_000_000:
                    raise ValueError
                if size:
                    value = json.loads(self.rfile.read(size))
                    if not isinstance(value, dict):
                        raise ValueError
                    body = {k.upper(): v for k, v in value.items()}
            except (ValueError, TypeError):
                body = None
            try:
                offset = float(offset_path.read_text())
                now = datetime.fromtimestamp(time.time() + offset, KST)
            except (OSError, ValueError, OverflowError):
                now = None
            status, result = broker.request(self.command, url.path, query, body, self.headers.get('tr_id', ''),
                                            self.headers.get('X-Twin-Work'), now)
            self.reply(status, json.dumps(result, ensure_ascii=False).encode())

        def reply(self, status, payload):
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(payload)))
            for name, value in broker.profile.RESPONSE_HEADERS.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = service

    return Handler


def main():
    from ..profiles import MissingStartingBalance, load_profile

    parser = argparse.ArgumentParser()
    for option in ('--port-file', '--clock-offset-file', '--state', '--log', '--record', '--data', '--certs'):
        parser.add_argument(option, type=Path, required=True)
    parser.add_argument('--day', required=True)
    parser.add_argument('--cutoff', type=float, required=True, help='Replay start as a Unix timestamp')
    args = parser.parse_args()
    manifest = load_day(args.data, args.day)
    profile = load_profile(manifest['profile'])
    try:
        record = profile.load_record(args.record, args.day, manifest, args.data, cutoff=args.cutoff)
    except MissingStartingBalance as exc:
        atomic_json(args.port_file, {'error': str(exc)})
        raise SystemExit(str(exc)) from None
    broker = Broker(profile, profile.Ledger(record, args.state), args.log)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(args.certs / 'server.pem', args.certs / 'server.key')
    with ThreadingHTTPServer(('127.0.0.1', 0), handle(broker, args.clock_offset_file)) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        atomic_json(args.port_file, server.server_port)
        server.serve_forever()


if __name__ == '__main__':
    main()
