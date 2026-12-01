#!/usr/bin/env python3
"""#1427: weekly usage trends from a Still store: counts and ratios only.

Opens the store read-only (sqlite3 ``mode=ro`` URI, short timeout) and runs a
fixed handful of aggregate queries exactly once.  No loops over rows, no
polling: the live store uses journal_mode=delete, so a long read blocks
Still's writers.  Output never contains message text, memory values, names or
paths; the only strings printed are week labels, worker vendor identifiers
(``jobs.provider``, a configured route name) and metric names.
"""
import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

WEEK = 7 * 86400
# 1970-01-01 was a Thursday: shifting by 3 days makes integer division bucket Monday..Sunday.
SHIFT = 3 * 86400

UNSUPPORTED = {
    'reasks': 'no table or column records a re-ask',
    'memory_undo_time': 'a retracted memory keeps no undo timestamp; undo is counted in the week the row was saved',
}


def default_store():
    data = os.environ.get('AGENTOS_DATA', str(Path.home() / '.local/share/agentos'))
    return Path(data) / 'private' / 'quickstart.db'


def week_label(bucket):
    monday = datetime.fromtimestamp(bucket * WEEK - SHIFT, timezone.utc)
    iso = monday.isocalendar()
    return f'{iso[0]}-W{iso[1]:02d}'


def _bucket(col):
    return f'CAST(({col}+{SHIFT})/{WEEK} AS INTEGER)'


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _columns(db, table):
    return {r[1] for r in db.execute(f'PRAGMA table_info({table})')}


def collect(path):
    """Return ``{'weeks': {label: {metric: number}}, 'unsupported': {...}}`` from the store at ``path``."""
    db = sqlite3.connect(f'file:{Path(path)}?mode=ro', uri=True, timeout=2)
    try:
        tables = _tables(db)
        weeks = {}
        unsupported = dict(UNSUPPORTED)

        def put(bucket, metric, value):
            weeks.setdefault(bucket, {})[metric] = value

        jobs_cols = _columns(db, 'jobs') if 'jobs' in tables else set()
        if {'owner_typed', 'created', 'goal_outcome'} <= jobs_cols:
            for b, n, judged, no, na in db.execute(
                    f'SELECT {_bucket("created")},COUNT(*),SUM(goal_outcome IS NOT NULL),'
                    "SUM(goal_outcome='not_reached'),SUM(goal_outcome='not_judged') "
                    'FROM jobs WHERE owner_typed=1 GROUP BY 1'):
                put(b, 'owner_typed_works', n)
                put(b, 'outcome_judged', judged or 0)
                put(b, 'outcome_no', no or 0)
                put(b, 'outcome_unavailable', na or 0)
                put(b, 'outcome_no_share', round((no or 0) / judged, 4) if judged else None)
                put(b, 'outcome_unavailable_share', round((na or 0) / judged, 4) if judged else None)
        else:
            unsupported['outcome_judgment'] = 'jobs.goal_outcome is absent in this store'
        if {'owner_typed', 'created', 'provider'} <= jobs_cols:
            vendors = {}
            for b, vendor, n in db.execute(
                    f'SELECT {_bucket("created")},COALESCE(provider,\'(none)\'),COUNT(*) '
                    'FROM jobs WHERE owner_typed=1 GROUP BY 1,2'):
                vendors.setdefault(b, {})[vendor] = n
            for b, counts in vendors.items():
                total = sum(counts.values())
                put(b, 'vendor_share', {v: round(n / total, 4) for v, n in sorted(counts.items())})
        else:
            unsupported['vendor_share'] = 'jobs.provider is absent in this store'
        if 'work_steers' in tables:
            for b, n in db.execute(f'SELECT {_bucket("created")},COUNT(*) FROM work_steers GROUP BY 1'):
                put(b, 'owner_corrections_while_running', n)
        else:
            unsupported['owner_corrections_while_running'] = 'work_steers is absent in this store'
        mem_cols = _columns(db, 'memories') if 'memories' in tables else set()
        if {'state', 'created'} <= mem_cols:
            for b, n in db.execute(
                    f'SELECT {_bucket("created")},COUNT(*) FROM memories WHERE state=\'retracted\' GROUP BY 1'):
                put(b, 'memory_undo', n)
        else:
            unsupported['memory_undo'] = 'memories is absent in this store'
        if {'state', 'created', 'origin', 'invalidated_at'} <= mem_cols:
            for b, saved, undone, invalidated in db.execute(
                    f'SELECT {_bucket("created")},COUNT(*),SUM(state IN (\'retracted\',\'forgotten\')),'
                    "SUM(invalidated_at IS NOT NULL OR state='superseded') "
                    "FROM memories WHERE origin='dream' GROUP BY 1"):
                put(b, 'dream_saved', saved)
                put(b, 'dream_undone_or_forgotten', undone or 0)
                put(b, 'dream_invalidated', invalidated or 0)
        else:
            unsupported['dream_facts'] = 'memories.origin / invalidated_at are absent in this store'
        if 'owner_state_receipts' in tables:
            for b, n in db.execute(
                    f'SELECT {_bucket("created")},COUNT(*) FROM owner_state_receipts '
                    "WHERE operation IN ('forget','delete') GROUP BY 1"):
                put(b, 'memory_forget', n)
        else:
            unsupported['memory_forget'] = 'owner_state_receipts is absent in this store'
        return {'weeks': {week_label(b): weeks[b] for b in sorted(weeks)}, 'unsupported': unsupported}
    finally:
        db.close()


def render(report):
    metrics = ('owner_typed_works', 'outcome_no_share', 'outcome_unavailable_share',
               'owner_corrections_while_running', 'memory_undo', 'memory_forget',
               'dream_saved', 'dream_undone_or_forgotten', 'dream_invalidated', 'vendor_share')
    lines = ['week\t' + '\t'.join(metrics)]
    for label, row in report['weeks'].items():
        lines.append(label + '\t' + '\t'.join(
            json.dumps(row.get(m), sort_keys=True) if m in row else '-' for m in metrics))
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--store', default=str(default_store()), help='path to quickstart.db (read-only)')
    parser.add_argument('--json', action='store_true', help='print JSON instead of a table')
    args = parser.parse_args(argv)
    report = collect(args.store)
    print(json.dumps(report, indent=2, sort_keys=True) if args.json else render(report))
    return 0


if __name__ == '__main__':
    sys.exit(main())
