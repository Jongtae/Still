"""Select the scheduled runs that end a replay early."""
import re

from personal_agent.preparations import preparation_of, slot_key


def scheduled_runs(db, start, end):
    rows = db.execute(
        "SELECT id, created, status, request_key FROM jobs "
        "WHERE request_key LIKE 'preparation:%' AND created>=? AND created<? ORDER BY created,id",
        (start, end),
    ).fetchall()
    preparations = {row[0]: row[1:] for row in db.execute("SELECT id,created_at,goal_text FROM preparations")}
    return [(*row[:3], ident, *preparations.get(ident, (None, None)))
            # A continuation shares its slot; only the slot's own Work is a scheduled run. The replay
            # still waits for continuations because it stops only when no Work is busy.
            for row in rows if slot_key(row[3]) == row[3] and (ident := preparation_of(row[3]))]


def relevant_runs(rows, start, sample):
    ids = set(sample.get('row_ids', []))
    successor = re.compile(sample['successor_pattern'], re.IGNORECASE) if sample.get('successor_pattern') else None
    return [row for row in rows if row[3] in ids or (
        successor and row[4] is not None and row[4] >= start and successor.search(row[5] or '')
    )][:sample.get('runs', 2)]
