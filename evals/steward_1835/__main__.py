"""Stewardship replay CLI. Use ``--live`` or ``--dry-run`` to run both driver phases.

``plan``   prints the scenario and the run recipe as JSON (the v11 baseline plan).
``serve``  starts the simulated broker and its control face on loopback and waits; the harness POSTs ``/next`` on
           the control port to move the clock one tick, wakes the line, and reads ``/log`` at the end.
``score``  scores a finished run from the broker log and the exported Still records.
"""
import argparse
import json
import sys
import time

from .broker import Replay, SimBroker, buy_and_hold, serve
from .kis_data import KisData
from .score import aggregate, score_run
from .scenario import SPANS, build


def _window(args):
    data = KisData(args.data)
    codes = args.codes.split(',') if args.codes else None
    days, bars = data.window(SPANS[args.span], args.start, codes)
    if args.limit_codes:
        bars = {code: bars[code] for code in sorted(bars)[:args.limit_codes]}
    return days, bars


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ('plan', 'serve', 'score'):
        from .run import main as run
        return run(argv)
    parser = argparse.ArgumentParser(prog='steward_1835')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('plan', 'serve'):
        item = sub.add_parser(name)
        item.add_argument('--data', required=True, help='recorded data directory (kept outside the repository)')
        item.add_argument('--span', choices=sorted(SPANS), default='week')
        item.add_argument('--start', help='first session day YYYYMMDD; default the latest window')
        item.add_argument('--codes', help='comma separated codes; default every code recorded on all days')
        item.add_argument('--limit-codes', type=int, default=0)
        item.add_argument('--cash', type=int, default=10_000_000)
    plan = sub.choices['plan']
    plan.add_argument('--skill-version', default='v11', help='recorded in the plan; the run record must state the same')
    runner = sub.choices['serve']
    runner.add_argument('--port', type=int, default=0)
    runner.add_argument('--control-port', type=int, default=0)
    runner.add_argument('--log-out', required=True)
    score = sub.add_parser('score')
    score.add_argument('--log', required=True)
    score.add_argument('--run', required=True)
    score.add_argument('--benchmark', help='JSON of buy_and_hold output; optional')
    args = parser.parse_args(argv)
    if args.command == 'score':
        with open(args.log) as log, open(args.run) as run:
            benchmark = json.load(open(args.benchmark)) if args.benchmark else None
            print(json.dumps(score_run(json.load(log), json.load(run), benchmark), indent=2))
        return 0
    days, bars = _window(args)
    scenario = build(args.span, days, sorted(bars), args.cash)
    benchmark = buy_and_hold(bars, scenario['benchmark'], cash=args.cash) if scenario['benchmark'] else None
    if args.command == 'plan':
        print(json.dumps({'scenario': scenario, 'benchmark': benchmark, 'skill_version': args.skill_version,
                          'record': ['model', 'skill version', 'sessions', 'aggregate scores', 'evidence class']}, indent=2))
        return 0
    broker = SimBroker(bars, cash=args.cash)
    replay = Replay(broker)
    api, control = serve(broker, replay, port=args.port, control_port=args.control_port)
    print(json.dumps({'api': api.server_address[1], 'control': control.server_address[1],
                      'ticks': len(replay.ticks), 'benchmark': benchmark}), flush=True)
    try:
        while replay.position < len(replay.ticks):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        with open(args.log_out, 'w') as handle:
            json.dump(broker.log(), handle)
        api.shutdown()
        control.shutdown()
        api.server_close()
        control.server_close()
    return 0


if __name__ == '__main__':
    sys.exit(main())
