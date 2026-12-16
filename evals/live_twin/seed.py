"""Restore a local twin seed to a cutoff in a recorded day."""
import json
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from personal_agent.preparations import slot_key
from personal_agent.procedures import CURRENT, KEPT
from personal_agent.work_status import TERMINAL

from .config import KST, data_dir, inside, kst, load_day, readonly
#: Config rows dropped: every real channel or outside binding (Telegram is paired to the fake Bot API afterwards).
DROP_CONFIG = ('file_roots', 'file_workspace', 'ai_mcp_servers', 'ai_connections', 'trust_record',
               'browser_step_requests', 'telegram_token', 'telegram_status', 'slack_status', 'imessage_status',
               'api_keys', 'browser_login_requests', 'browser_keepalive', 'chrome_history_grants',
               'browser_owner_signins', 'allow_public_tunnel')
#: Kept secret names (model routes the twin's AI needs); everything else in connections.json is dropped.
KEEP_SECRETS = ('claude_code_token', 'model_key', 'lookup_state_key', 'memory_approval_secret', 'browser_step_secret')
KEEP_PREFIXES = ('decision_', 'search_key:')
#: The store's keyed digests of values it no longer holds (``QuickStore.retired_secrets_path``).
RETIRED_MARKS = 'retired-secret-marks.json'


def payment_autonomy_at(db, cutoff):
    config = {key: json.loads(value) for key, value in db.execute(
        "SELECT key,value FROM config WHERE key IN ('payment_autonomy','settings_audit')")}
    saved = config.get('payment_autonomy', {})
    mode = {'enabled': saved.get('enabled') is True, 'revision': int(saved.get('revision', 0))}
    applied = {}
    for event in config.get('settings_audit', []):
        if event.get('target') != 'payment_autonomy.enabled' or event.get('terminal') != 'applied':
            continue
        before = re.fullmatch(r'(on|off) @ (\d+)', event.get('before') or '')
        if before and event.get('after') in ('on', 'off') and isinstance(event.get('at'), (int, float)):
            applied[int(before[2]) + 1] = (event['at'], before[1] == 'on', event['after'] == 'on')

    # Only a contiguous chain from the captured revision can establish changes after the cutoff.
    later = []
    while mode['revision'] > 0:
        revision = mode['revision']
        change = applied.get(revision)
        if change and change[2] == mode['enabled'] and (not later or change[0] <= later[-1][0]):
            at, was_enabled, _ = change
            if at < cutoff:
                break
            later.append((at, mode))
            mode = {'enabled': was_enabled, 'revision': revision - 1}
            continue

        # The direct Settings switch can leave no audit entry. An authorization receipt
        # proves that its revision was already enabled when the receipt was recorded.
        observed = None
        if mode['enabled']:
            observed = db.execute(
                "SELECT min(created) FROM tool_events WHERE tool='payment_autonomy' "
                "AND status IN ('authorized','not_run') AND json_valid(detail) "
                "AND json_extract(detail,'$.evidence.mode_revision')=?", (revision,)
            ).fetchone()[0]
        if observed is not None and observed < cutoff:
            break

        def when(stamp):
            return datetime.fromtimestamp(stamp, KST).isoformat()

        timing = []
        last_change = max((at for at, _, _ in applied.values()), default=None)
        if last_change is not None:
            timing.append(f'last recorded change at {when(last_change)}')
        if observed is not None:
            timing.append(f'revision first observed at {when(observed)}')
        detail = f' ({", ".join(timing)})' if timing else ''
        raise ValueError(f'Cannot restore payment_autonomy at {when(cutoff)}: '
                         f'change time for revision {revision} is missing or inconsistent{detail}')
    return mode, list(reversed(later))


def restore_preparations(src, dst, start):
    restored = []
    for row_id, state, old_due, created, check_spec, check_next in dst.execute(
        "SELECT id,state,due_at,created_at,check_spec,check_next_at FROM preparations "
        "WHERE updated_at>=? AND state IN ('cancelled','delivered','expired','failed','running','scheduled')", (start,)
    ).fetchall():
        jobs = src.execute(
            "SELECT id,created,request_key FROM jobs WHERE request_key GLOB ? ORDER BY created,id",
            (f'preparation:{row_id}:*',),
        ).fetchall()
        runs = [at for _, at, key in jobs if key == slot_key(key)]
        run_count = sum(at < start for at in runs)
        following = next((at for at in runs if at >= start), None)
        due = following if following is not None else old_due
        # When no subsequent run was recorded, the surviving due date is the only evidence.
        # A due date already in the past would invent a run at startup.
        if following is None and due < start:
            continue
        # The continuation can still hold the last run's settlement receipt.
        last_job, updated = next(((job, at) for job, at, _ in reversed(jobs) if at < start), (None, created))
        outcome = None
        if last_job:
            receipt = src.execute(
                "SELECT detail, created FROM tool_events WHERE job_id=? AND tool='preparation' "
                "AND json_valid(detail) AND json_extract(detail,'$.outcome') IS NOT NULL AND created<? "
                "ORDER BY id DESC LIMIT 1", (last_job, start)
            ).fetchone()
            if receipt:
                value, updated = receipt
                outcome = json.loads(value)['outcome']
        changed_check = src.execute(
            "SELECT json_extract(detail,'$.before') FROM tool_events WHERE tool='preparation_self_change' "
            "AND status='succeeded' AND created>=? AND json_valid(detail) "
            "AND json_extract(detail,'$.preparation_id')=? "
            "AND json_extract(detail,'$.target')='preparations.check' ORDER BY created,id LIMIT 1",
            (start, row_id),
        ).fetchone()
        if changed_check:
            before = json.loads(changed_check[0])
            check_spec = before['check_spec']
            if isinstance(check_spec, dict):
                check_spec = json.dumps(check_spec)
            dst.execute("UPDATE preparations SET check_spec=?,every_seconds=?,slot_seconds=?,self_change=NULL "
                        "WHERE id=?", (check_spec, before['every_seconds'], before['slot_seconds'], row_id))
        dst.execute(
            "UPDATE preparations SET state='scheduled', due_at=?, check_next_at=?, "
            "run_count=?, last_run_job_id=?, last_outcome=?, updated_at=?, "
            "run_return_state=NULL, quiet_backoff=NULL, check_status=NULL, "
            "prepared_result_ref=CASE WHEN prepared_at<? THEN prepared_result_ref END, "
            "prepared_text=CASE WHEN prepared_at<? THEN prepared_text END, "
            "prepared_at=CASE WHEN prepared_at<? THEN prepared_at END, "
            "last_notified_text=CASE WHEN last_notified_at<? THEN last_notified_text END, "
            "last_notified_digest=CASE WHEN last_notified_at<? THEN last_notified_digest END, "
            "last_notified_at=CASE WHEN last_notified_at<? THEN last_notified_at END WHERE id=?",
            (due, (due if following is not None else check_next) if check_spec else None, run_count, last_job,
             outcome, updated, *([start] * 6), row_id),
        )
        restored.append({'id': row_id, 'from': state, 'due_at': due, 'recorded_next_run': following is not None})
    return restored


def build_seed(source, target, start, assets, *, inflight_lookback):
    (target / 'private').mkdir(parents=True, mode=0o700)
    db_path = target / 'private' / 'quickstart.db'
    with closing(readonly(source, capture=True)) as src, closing(sqlite3.connect(db_path)) as dst:
        src.backup(dst)
        autonomy, later_autonomy = payment_autonomy_at(dst, start)
        if later_autonomy:
            dst.execute("UPDATE config SET value=? WHERE key='payment_autonomy'", (json.dumps(autonomy),))
        report = {}
        tables = [r[0] for r in dst.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        for table in tables:
            cols = {r[1] for r in dst.execute(f'PRAGMA table_info("{table}")')}
            column = next((c for c in ('created', 'created_at') if c in cols), None)
            if column is None or table == 'config':
                continue
            try:
                n = dst.execute(f'DELETE FROM "{table}" WHERE "{column}">=?', (start,)).rowcount
            except sqlite3.DatabaseError:
                if not table.endswith(('_content', '_config', '_data', '_docsize', '_idx')):
                    raise
                continue
            if n:
                report[f'deleted {table}'] = n
        # Tables whose time column is not created/created_at; a capture may predate some of them.
        for table, column in (('line_decisions', 'made_at'), ('line_ledger_reads', 'read_at'),
                              ('line_ledger_days', 'settled_at')):
            if column not in {r[1] for r in dst.execute(f'PRAGMA table_info("{table}")')}:
                continue
            n = dst.execute(f'DELETE FROM {table} WHERE {column}>=?', (start,)).rowcount
            if n:
                report[f'deleted {table}'] = n
        report['restored preparations'] = restore_preparations(src, dst, start)
        # Roll back future revocations. The replay will apply Settings changes
        # at their recorded times and send the owner messages that drive Work.
        report['restored owner roots'] = dst.execute(
            "UPDATE owner_roots SET revoked_at=NULL, revoked_reason=NULL WHERE revoked_at>=?", (start,)
        ).rowcount
        # Keep earlier owner inputs. When later tool activity proves the job was still
        # working at the cutoff, its eventual response is future information.
        inflight = src.execute(
            "SELECT DISTINCT j.id FROM jobs j JOIN tool_events t ON t.job_id=j.id "
            "WHERE j.created>=? AND j.created<? AND t.created>=?", (start - inflight_lookback, start, start)
        ).fetchall()
        dst.executemany("UPDATE jobs SET status='interrupted',response=NULL,error=NULL,delivery=NULL,"
                        "goal_outcome=NULL,effect_state=NULL WHERE id=?", inflight)
        report['interrupted pre-cutoff jobs with later tool activity'] = len(inflight)
        changed_after = dst.execute('SELECT count(*) FROM preparations WHERE updated_at>=?', (start,)).fetchone()[0]
        report['preparations still showing a later update (state may differ from the day start)'] = changed_after
        marks = ','.join('?' for _ in TERMINAL)
        dst.execute(f"UPDATE jobs SET status='interrupted' WHERE status NOT IN ({marks})", tuple(TERMINAL))
        for key in DROP_CONFIG:
            dst.execute('DELETE FROM config WHERE key=?', (key,))
        for key in ('calendar_connected', 'drive_connected', 'gmail_connected'):
            dst.execute("UPDATE config SET value='false' WHERE key=?", (key,))
        for key in ('slack', 'imessage', 'telegram'):
            row = dst.execute('SELECT value FROM config WHERE key=?', (key,)).fetchone()
            if row:
                value = json.loads(row[0] or '{}')
                for secret in [k for k in value if any(w in k.lower() for w in ('token', 'secret', 'key', 'signing'))]:
                    value.pop(secret)
                value['enabled'] = False
                dst.execute('UPDATE config SET value=? WHERE key=?', (json.dumps(value), key))
        row = dst.execute("SELECT value FROM config WHERE key='api_slots'").fetchone()
        if row:
            slots = json.loads(row[0])
            report['api slots kept as shapes (values re-saved fake at boot)'] = sorted(slots)
        dst.execute("DELETE FROM telegram_notifications WHERE state IN ('queued','sent')")
        # Committing a candidate sets saved and leaves created at proposal time.
        dst.execute('UPDATE procedure_versions SET state=? WHERE state=? AND saved>=?', (KEPT, CURRENT, start))
        report['procedure slots given back their current version'] = dst.execute(
            'UPDATE procedure_versions SET state=? WHERE rowid IN ('
            'SELECT (SELECT previous.rowid FROM procedure_versions previous '
            'WHERE previous.slot=p.slot AND previous.state=? AND previous.saved<? '
            'ORDER BY previous.saved DESC,previous.version DESC LIMIT 1) '
            'FROM procedure_versions p WHERE p.state IN (?,?) GROUP BY p.slot HAVING sum(p.state=?)=0)',
            (CURRENT, KEPT, start, CURRENT, KEPT, CURRENT),
        ).rowcount
        dst.commit()
    secrets = json.loads((assets / 'private' / 'connections.json').read_text())
    kept = {k: v for k, v in secrets.items() if k in KEEP_SECRETS or k.startswith(KEEP_PREFIXES)}
    (target / 'private' / 'connections.json').write_text(json.dumps(kept))
    (target / 'private' / 'connections.json').chmod(0o600)
    # #1926: values the live store retired stay known by keyed digest only; a gate that reads them acts as it does live.
    marks = assets / 'private' / RETIRED_MARKS
    if marks.is_file():
        shutil.copy2(marks, target / 'private' / RETIRED_MARKS)
        (target / 'private' / RETIRED_MARKS).chmod(0o600)
    report['retired secret marks kept'] = marks.is_file()
    report['secrets kept'] = sorted(kept)
    report['secrets dropped'] = len(secrets) - len(kept)
    shutil.copytree(assets / 'plugins', target / 'plugins')
    # The pinned runtime can be copied without triggering npm or copying its
    # neighbouring installation logs, credentials or Work directories.
    from personal_agent.code_run import _runtime_digest
    runtime = _runtime_digest()[:16]
    shutil.copytree(assets / 'sandbox-runtime' / runtime, target / 'sandbox-runtime' / runtime)
    return report


def run(args):
    data = data_dir(args.data)
    manifest = load_day(data, args.day)
    target = inside(data, args.target)
    assets = inside(data, args.assets or manifest['assets'])
    if target == assets or target in assets.parents or assets in target.parents:
        raise ValueError('seed destination overlaps the archived assets')
    source = args.source.expanduser().resolve()
    if target == source or target in source.parents:
        raise ValueError('seed destination overlaps the database capture')
    at = args.at
    if not re.fullmatch(r'\d\d:\d\d:\d\d', at):
        raise ValueError('--at requires HH:MM:SS')
    start = kst(args.day, at)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.seed-', dir=target.parent) as folder:
        staged = Path(folder) / 'store'
        previous = Path(folder) / 'previous'
        report = build_seed(source, staged, start, assets,
                            inflight_lookback=manifest.get('restore', {}).get('inflight_lookback_seconds', 86400))
        (staged / 'SEED.json').write_text(json.dumps({
            'day': args.day, 'at': at, 'start': start, 'assets': str(assets.relative_to(data)), 'report': report,
        }, ensure_ascii=False, indent=1))
        if target.exists():
            target.rename(previous)
        try:
            staged.rename(target)
        except OSError:
            if previous.exists():
                previous.rename(target)
            raise
    print(json.dumps(report, ensure_ascii=False, indent=1))


def configure(parser):
    parser.add_argument('source', type=Path, help='Read-only database capture')
    parser.add_argument('day')
    parser.add_argument('target', type=Path, help='Seed destination under --data')
    parser.add_argument('--at', default='00:00:00')
    parser.add_argument('--assets', type=Path, help='Archived seed folder under --data')
    parser.set_defaults(run=run)
