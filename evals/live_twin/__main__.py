"""Run a live twin command from the Still checkout."""
import argparse
import importlib

from .config import add_data_option

COMMANDS = {
    'seed': ('seed', 'Restore a private seed at a window cutoff'),
    'replay': ('replay', 'Replay a recorded window'),
    'score': ('score', 'Summarize a replay using aggregate JSON'),
    'accept': ('acceptance', 'Judge a replayed window against its must-act or must-not-act expectation'),
    'selftest': ('selftest', 'Check the recorded inputs, clock and broker offline'),
    'trading': ('trading', 'Report regime and method per round, signals against orders, and net results'),
    'fetch-bars': ('fetch_bars', 'Fetch read-only market bars into the private data directory'),
}


def main():
    parser = argparse.ArgumentParser(prog='python -m evals.live_twin')
    add_data_option(parser)
    subparsers = parser.add_subparsers(dest='command', required=True)
    for command, (module, help_text) in COMMANDS.items():
        sub = subparsers.add_parser(command, help=help_text)
        add_data_option(sub, default=argparse.SUPPRESS)
        importlib.import_module(f'.{module}', __package__).configure(sub)
    args = parser.parse_args()
    return args.run(args)


if __name__ == '__main__':
    raise SystemExit(main())
