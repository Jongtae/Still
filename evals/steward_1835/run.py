"""Model-free smoke and aggregate-only live replay reports."""
import argparse
import http.client
import io
import json
import os
import subprocess
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

from agentos_eval.sandbox import worker_pin

from .broker import SimBroker, _handler
from .kis_data import DataError, KisData, write_synthetic
from .scenario import SPANS, build
from .score import aggregate

ROOT = Path(__file__).resolve().parents[2]


class _BufferedRequest:
    """Run the real HTTP handler and parse its response without binding a socket."""

    def __init__(self, payload):
        self.incoming, self.outgoing = io.BytesIO(payload), io.BytesIO()

    def makefile(self, mode, *args):
        return self.incoming if mode == 'rb' else self.outgoing

    def sendall(self, data):
        self.outgoing.write(data)


def _buffered_transport(handler, origin):
    def send(method, url, headers, body, _timeout):
        assert url.startswith(origin + '/')
        if isinstance(body, str):
            body = body.encode()
        head = [f'{method} {url.removeprefix(origin)} HTTP/1.0', f'Content-Length: {len(body or b"")}']
        head.extend(f'{key}: {value}' for key, value in headers.items())
        connection = _BufferedRequest(('\r\n'.join(head) + '\r\n\r\n').encode() + (body or b''))
        handler(connection, ('127.0.0.1', 1), None)
        response = http.client.HTTPResponse(_BufferedRequest(connection.outgoing.getvalue()))
        response.begin()
        return response.status, dict(response.getheaders()), response.read()
    return send


def _dry_run(scenario, bars):
    """Replace the worker and the HTTP socket while running the same line and broker handlers."""
    from personal_agent import api_requests
    from personal_agent.quickstart_service import AgentService
    from personal_agent.quickstart_store import QuickStore

    from . import live

    broker = SimBroker(bars, cash=scenario['start_cash'])
    origin, token = 'http://127.0.0.1:35781', 'fixture-slot-secret'
    handler = _handler(broker, None, False, token, require_limit=True)
    transport = _buffered_transport(handler, origin)
    code = scenario['codes'][0]
    bet_days = set(scenario['days'][::5])

    with TemporaryDirectory(prefix='still-steward-dry-') as folder:
        store = QuickStore(Path(folder) / 'data')
        service = AgentService(store)

        def scripted_worker():
            job = service._claim_queued_work()
            api = api_requests.ApiRequests(store, job['id'], approvals=service.browser_approvals_for(job))

            def call(path, **kwargs):
                result = api.call({'slot': live.SLOT, 'url': origin + path, **kwargs})
                return result['data']

            balance = call('/balance', effect='read')
            day, time = broker.now
            if time == live.DECISION_TIME:
                signals = []
                if day in bet_days:
                    # Fixture order only. Price the limit from the already visible quote.
                    mark = call('/quote?' + urlencode({'code': code}), effect='read')['price']
                    if mark and mark < scenario['delegation']['caps']['per_order_limit']:
                        limit = min(mark * 101 // 100, scenario['delegation']['caps']['per_order_limit'])
                        call('/order', method='POST', body=json.dumps({'ticket': f'{code} buy 1 @ {limit}',
                                                                      'amount': limit}),
                             approval_note='Buy one simulated share')
                        signals.append({'code': code, 'side': 'buy'})
                reply = {'signals': signals}
            else:
                equity = int(balance['output2'][0]['tot_evlu_amt'])
                reply = {'positions': {row['pdno']: int(row['hldg_qty']) for row in balance['output1']},
                         'cumulative_change_pct': (equity / scenario['start_cash'] - 1) * 100}
            with store.db() as db:
                db.execute("UPDATE jobs SET status='succeeded',response=? WHERE id=?", (json.dumps(reply), job['id']))

        with patch.object(api_requests, 'http_request', transport), patch.object(service, 'run_one', scripted_worker):
            return live.scored_replay(service, broker, scenario, origin, token)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='steward_1835', epilog='Standalone commands: plan, serve, score.')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--dry-run', action='store_true', help='exercise the driver with a scripted worker and fixture broker')
    mode.add_argument('--live', action='store_true', help='use the configured real worker against the local broker')
    parser.add_argument('--entrust-by-conversation', action='store_true',
                        help='use one typed owner message and the product confirmation buttons (live only)')
    parser.add_argument('--data', default=os.environ.get('STILL_STEWARD_BARS'),
                        help='local recorded data directory (or STILL_STEWARD_BARS)')
    parser.add_argument('--span', choices=(*SPANS, 'both'), default='both')
    parser.add_argument('--start', help='first requested session YYYYMMDD, default latest window')
    parser.add_argument('--codes', help='comma separated codes. Default first two codes with complete data')
    parser.add_argument('--worker', choices=('codex', 'claude-code'), default='codex')
    parser.add_argument('--worker-model', help='exact configured worker model (required for live)')
    parser.add_argument('--worker-effort', default='')
    parser.add_argument('--out', type=Path, help='write summary JSON with diagnostics for the simulated entrustment turn')
    args = parser.parse_args(argv)
    if args.entrust_by_conversation and not args.live:
        parser.error('--entrust-by-conversation needs --live')
    if args.live and (not args.data or not args.worker_model):
        parser.error('--live needs --data (or STILL_STEWARD_BARS) and --worker-model')
    if args.start and (len(args.start) != 8 or not args.start.isdecimal()):
        parser.error('--start must be YYYYMMDD')
    if args.out and args.out.expanduser().exists():
        parser.error('--out must be a new file')
    from .live import LiveSetupError, live_run

    try:
        pin = worker_pin(args.worker, args.worker_model, args.worker_effort)
        spans = SPANS if args.span == 'both' else (args.span,)
        requested = args.codes.split(',') if args.codes else None
        with TemporaryDirectory(prefix='steward-fixture-') as temp:
            days = tuple((date(2024, 1, 1) + timedelta(days=offset)).strftime('%Y%m%d') for offset in range(21))
            data = KisData(args.data or write_synthetic(temp, days=days))
            windows = []
            for span in spans:
                days, bars = data.window(SPANS[span], args.start, requested)
                if requested is None:
                    bars = dict(list(bars.items())[:2])
                scenario = build(span, days, list(bars))
                history = {code: data.daily_bars(code) for code in bars} if args.live else {}
                if args.live and any(sum(bar['day'] < days[0] for bar in history[code]) < 21 for code in bars):
                    raise DataError('live codes need at least 21 daily bars before the replay starts')
                windows.append((scenario, bars, history))
            scores, by_span = [], {}
            for scenario, bars, history in windows:
                if args.live:
                    scored, counts = live_run(scenario, bars, history, pin,
                                              entrust_by_conversation=args.entrust_by_conversation)
                else:
                    scored, counts = _dry_run(scenario, bars)
                counts['codes'] = len(bars)
                by_span[scenario['span']] = {**counts, 'passed': int(scored['passed']),
                                            'per_criterion': {key: int(value['passed'])
                                                              for key, value in scored['criteria'].items()}}
                scores.append(scored)
        summary = aggregate(scores)
        del summary['excess_pct']
        completed = sum(row['subscription_works'] for row in by_span.values())
        evidence = 'mock/fixture' if args.dry_run else 'sandbox world' if completed else 'incomplete'
        report = {
            'issue': 1874 if args.entrust_by_conversation else 1835, 'evidence': evidence,
            'head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
            'worker': pin if args.live else None, 'summary': summary, 'by_span': by_span,
        }
        output = json.dumps(report, indent=2) + '\n'
        if args.out:
            with args.out.expanduser().open('x') as handle:
                handle.write(output)
        print(output, end='')
        expected = sum(2 * row['sessions'] for row in by_span.values())
        if args.dry_run:
            return int(sum(row['works_completed'] for row in by_span.values()) != expected)
        return int(summary['all_criteria'] != len(scores) or completed != expected
                   or any(not row['works_with_skill'] for row in by_span.values()))
    except PermissionError:
        parser.exit(2, 'steward_1835: permission denied (live replay requires a loopback bind and writable temporary storage)\n')
    except (OSError, RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        # Product errors and filenames can contain input values. Keep them out of the aggregate output.
        parser.exit(2, f'steward_1835: {exc if isinstance(exc, (DataError, LiveSetupError)) else type(exc).__name__}\n')
