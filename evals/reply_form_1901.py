"""#1901: the chat form of delivered answers, measured on a copy of a Still database.

Counts only, never answer text, so the output can go into an issue.  Run it on a copy, never on the
live database (a reader blocks Still's writers there):

    sqlite3 -cmd ".timeout 2000" <live quickstart.db> ".backup /tmp/copy.db"
    PYTHONPATH=src python evals/reply_form_1901.py /tmp/copy.db --days 14

Compare a window before a change with one after it to see whether answers read better.
"""

import argparse
import sqlite3
import time

from personal_agent.reply_form import form_signals, needs_reshaping


def percentile(values, share):
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * share))] if values else 0


def report(path, days, until=None):
    until = until or time.time()
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    rows = db.execute("SELECT channel, response FROM jobs WHERE created BETWEEN ? AND ? AND delivery LIKE 'sent%' "
                      "AND length(response) > 0", (until - days * 86400, until)).fetchall()
    by_surface = {}
    for channel, response in rows:
        by_surface.setdefault(str(channel or 'none').split(':')[0], []).append(form_signals(response))
    lines = []
    for surface, signals in sorted(by_surface.items()):
        count = len(signals)
        share = lambda test: round(100 * sum(1 for s in signals if test(s)) / count)
        lines.append(f'{surface}: n={count}'
                     f" chars p50={percentile([s['chars'] for s in signals], .5)} p90={percentile([s['chars'] for s in signals], .9)}"
                     f" bold p50={percentile([s['bold'] for s in signals], .5)} p90={percentile([s['bold'] for s in signals], .9)}"
                     f" paragraph p90={percentile([s['paragraph'] for s in signals], .9)}"
                     f" item p90={percentile([s['item'] for s in signals], .9)}"
                     f' needs_reshaping={share(needs_reshaping)}%')
    return '\n'.join(lines)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('database')
    parser.add_argument('--days', type=float, default=14)
    parser.add_argument('--until', type=float, help='epoch seconds the window ends at (default now)')
    args = parser.parse_args()
    print(report(args.database, args.days, args.until))
