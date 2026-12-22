"""Portable, secret-free owner-state export and restore."""

from . import work_status as ws
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import tarfile
import tempfile
import os

from .chrome_history import GRANTS_KEY as CHROME_HISTORY_GRANTS_KEY
from .manifests import validate

FORMAT = "agentos-owner-state-v1"
ROOT = "agentos-owner-state"
DB_RELATIVE = "private/quickstart.db"
#: #2139: each messenger's pairing. iMessage keeps no token, so its row alone made a restored copy look
#: paired. Only the owner's work-mode approval survives, as a disconnect keeps it.
_PAIRING_CONFIG = ("imessage", "slack", "mattermost", "terminal")
#: Runtime-bound rows a portable copy never carries, including each messenger's status row and the retired
#: copy of family settings drafts (confirmation material, #2139).
_RESET_CONFIG = ("telegram", "telegram_status", "imessage_status", "slack_status", "mattermost_status",
                 "terminal_status", "retired_family_657", "model", "model_test", "model_draft_test", "subscription_engine", "tool_run", "file_roots", "file_workspace", "file_workspace_document_jobs", "capability_registry", "connector_contract_state", "connector_pending_work", "a2a_peers", CHROME_HISTORY_GRANTS_KEY)

def _unpair(db):
    """Remove runtime-bound rows; on export and again on restore, so an archive made before a key was listed is cleaned too."""
    db.executemany("DELETE FROM config WHERE key=?", ((key,) for key in _RESET_CONFIG))
    for key in _PAIRING_CONFIG:
        row = db.execute("SELECT value FROM config WHERE key=?", (key,)).fetchone()
        if row is None:
            continue
        try: approved = json.loads(row[0]).get("company_approved") is True
        except (AttributeError, TypeError, ValueError): approved = False
        if approved: db.execute("UPDATE config SET value=? WHERE key=?", (json.dumps({"company_approved": True}), key))
        else: db.execute("DELETE FROM config WHERE key=?", (key,))

def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""): digest.update(chunk)
    return digest.hexdigest()

def _portable_db(source, target, redaction=((), None)):
    """Snapshot SQLite then remove data which can authenticate or target a host."""
    try:
        _portable_db_scrub(source, target, redaction)
    finally:
        # #1526: the copy left WAL for rollback mode, which moved every page into the file; SQLite keeps an
        # empty shared-memory index beside it, which is not part of the portable state.
        for suffix in ("-wal", "-shm"):
            Path(str(target) + suffix).unlink(missing_ok=True)

def _portable_db_scrub(source, target, redaction):
    with closing(sqlite3.connect(source)) as original, closing(sqlite3.connect(target)) as copy:
        original.backup(copy)
        # #1526: the backup carries the live store's WAL mode; the portable copy is one self-contained file,
        # so every scrub and the final VACUUM land in it, not in a -wal file beside it.
        copy.execute("PRAGMA journal_mode=DELETE")
        tables = {row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"auth", "sessions", "config"} <= tables: raise ValueError("Still owner database has an unsupported schema.")
        # #258 (Codex review): the export carries no secrets, so a secret the owner typed into a
        # conversation - current, or since replaced or removed - leaves the transcript here.
        _redact_transcript(copy, tables, redaction)
        _mask_diagnostic_paths(copy, tables, Path(source).resolve().parents[1])
        copy.execute("DELETE FROM auth");copy.execute("DELETE FROM sessions")
        # #570: developer-mode provenance is owner-local diagnostics, not portable state.
        if 'turn_provenance' in tables:copy.execute("DELETE FROM turn_provenance")
        # Work-local staging and representation validators cannot resume in a portable restore.
        if 'work_read_checkpoints' in tables:copy.execute("DELETE FROM work_read_checkpoints")
        if 'work_read_judgments' in tables:copy.execute("DELETE FROM work_read_judgments")
        if 'work_read_results' in tables:copy.execute("DELETE FROM work_read_results")
        # #307: the page index's segments are rebuilt from its (now empty) rows, so no term remains.
        if 'read_pages_search' in tables:copy.execute("INSERT INTO read_pages_search(read_pages_search) VALUES('rebuild')")
        _unpair(copy)
        # Grants and result paths are valid only in the original runtime. Keep
        # durable result IDs/provenance as owner work evidence, but detach each
        # path so a restored runtime must reconnect folders before it can read
        # or write anything at the old location.
        if "file_workspace_results" in tables:
            copy.execute("UPDATE file_workspace_results SET path=NULL, workspace_id=NULL, state='detached'")
        # A portable restore is a new runtime boundary. Work which had not
        # reached a terminal state before export must require a new owner
        # request after restore; preserving it as queued/running would replay
        # an external action when the restored service starts.
        if "jobs" in tables:
            copy.execute(f"""UPDATE jobs
                            SET status='interrupted',
                                error='Restored work was quarantined; submit a new request to retry.',
                                delivery=CASE WHEN delivery IN ('sending','pending') THEN 'unknown' ELSE delivery END
                            WHERE status IN {ws.sql_in(ws.ACTIVE | {'peer-running'})}""")
        # #651: retain conversations, but a portable copy carries no peer authority.
        copy.execute("DELETE FROM config WHERE key LIKE 'a2a_tasks:%'")
        if 'a2a_turns' in tables:
            copy.execute("UPDATE a2a_turns SET state='failed',answer='peer_interrupted' WHERE state='working'")
        if 'a2a_owner_items' in tables:
            copy.execute("UPDATE a2a_owner_items SET state='cancelled' WHERE state='pending'")
        if "memory_approvals" in tables:
            # Approval tokens are runtime-secret-bound and cannot survive a
            # portable boundary. Quarantine every outstanding row, and remove
            # the raw owner memory label from *all* approval rows: a consumed
            # or expired row keeps no useful function after restore, while its
            # memory_key is a plaintext owner label.
            copy.execute("UPDATE memory_approvals SET state='revoked' WHERE state='issued'")
            copy.execute("UPDATE memory_approvals SET memory_key=''")
        row = copy.execute("SELECT value FROM config WHERE key='a2a_delegations'").fetchone()
        if row:
            try: delegations = json.loads(row[0])
            except ValueError: delegations = {}
            if isinstance(delegations, dict):
                safe = {ident: {key: item[key] for key in ('id','state','peer','skill','created_at','updated_at','error') if key in item}
                        for ident, item in delegations.items() if isinstance(item, dict)}
                copy.execute("UPDATE config SET value=? WHERE key='a2a_delegations'", (json.dumps(safe, sort_keys=True),))
        row = copy.execute("SELECT value FROM config WHERE key='calendar_create'").fetchone()
        if row:
            try: drafts = json.loads(row[0])
            except ValueError: drafts = {}
            if isinstance(drafts, dict):
                # Approval IDs, event contents, owners, and idempotency material
                # never leave the owner runtime.  Keep only recovery-safe state.
                safe = {}
                for ident, item in drafts.items():
                    if not isinstance(item, dict):
                        continue
                    record = {key: item[key] for key in ('id', 'state', 'hash', 'error_class', 'action', 'recovery') if key in item}
                    if isinstance(item.get('result'), dict) and isinstance(item['result'].get('id'), str):
                        record['result'] = {'id': item['result']['id']}
                    safe[ident] = record
                copy.execute("UPDATE config SET value=? WHERE key='calendar_create'", (json.dumps(safe, sort_keys=True),))
        # Selected Drive content and approvals are owner-local, one-use context.
        copy.execute("DELETE FROM config WHERE key='drive_excerpt_approvals'")
        # Settings previews carry owner/channel binding and confirmation
        # material. Restores preserve only terminal, redacted audit evidence.
        copy.execute("DELETE FROM config WHERE key='settings_change_drafts'")
        row = copy.execute("SELECT value FROM config WHERE key='settings_audit'").fetchone()
        if row:
            try: audit = json.loads(row[0])
            except ValueError: audit = []
            if isinstance(audit, list):
                safe = [{key: item[key] for key in ('at','draft_ref','target','before','after','terminal','error_class') if key in item}
                        for item in audit if isinstance(item, dict)]
                copy.execute("UPDATE config SET value=? WHERE key='settings_audit'", (json.dumps(safe, sort_keys=True),))
        row = copy.execute("SELECT value FROM config WHERE key='personal_knowledge_audit'").fetchone()
        if row:
            try: audit = json.loads(row[0])
            except ValueError: audit = []
            if isinstance(audit, list):
                safe = [{key: item[key] for key in ('at','categories','terminal','error_class','recovery') if key in item}
                        for item in audit if isinstance(item, dict)]
                copy.execute("UPDATE config SET value=? WHERE key='personal_knowledge_audit'", (json.dumps(safe, sort_keys=True),))
        copy.commit();copy.execute("VACUUM")

#: Columns that hold identifiers, states and keys rather than owner content: never rewritten (Codex review on
#: #259 - a secret that equals a status word must not turn ``jobs.status`` into ``[redacted]``).
_STRUCTURAL_COLUMNS = frozenset({"id", "key", "status", "state", "role", "channel", "kind", "type", "delivery",
                                 "provider", "model", "generation", "fingerprint", "action", "tool", "mode"})
_STRUCTURAL_SUFFIXES = ("_id", "_key", "_ref", "_digest", "_hash", "_state", "_status", "_kind")


def _owner_content_column(name):
    name = str(name).lower()
    return name not in _STRUCTURAL_COLUMNS and not name.endswith(_STRUCTURAL_SUFFIXES)


#: #819: the failure and step texts the owner reads with their real paths on this machine.  Before #819 they
#: were path-masked when written (or carried a fixed tool error text); the export, which leaves this machine,
#: still masks them: the Work's failure columns, the tool events (a tool's error text now reaches the
#: worker and its record as written) and the browser step requests' labels.
_DIAGNOSTIC_COLUMNS = {"jobs": ("error", "owner_cause", "owner_note"), "tool_events": ("detail",),
                       "work_intake_sources": ("detail",)}
_DIAGNOSTIC_CONFIG = ("browser_step_requests",)


def _mask_diagnostic_paths(copy, tables, data_root):
    from .bounded_execution import mask_owner_paths
    roots = (str(data_root),)

    def mask(table, column, where="", args=()):
        rows = copy.execute(f'SELECT rowid, "{column}" FROM "{table}" WHERE typeof("{column}")=\'text\'{where}',
                            args).fetchall()
        for rowid, text in rows:
            clean = mask_owner_paths(text, roots)
            if clean != text:
                copy.execute(f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?', (clean, rowid))
    for table, columns in _DIAGNOSTIC_COLUMNS.items():
        if table not in tables:
            continue
        present = {row[1] for row in copy.execute(f'PRAGMA table_info("{table}")')}
        for column in columns:
            if column in present:
                mask(table, column)
    if "config" in tables:
        for key in _DIAGNOSTIC_CONFIG:
            mask("config", "value", " AND key=?", (key,))


def _redact_owner_text(text, values, ledger):
    """``text`` with known and retired secret values replaced, inside JSON too (#271).

    A value holding a character JSON escapes (``"``, ``\\``, a control character, or non-ASCII text under
    ``ensure_ascii``) is not a substring of a JSON-encoded column, and a retired digest cannot match its
    escaped form, so a JSON object or array is parsed, its strings are redacted (a JSON text inside a
    string the same way) and it is serialised again.  Only a changed document is serialised again.
    """
    from .quickstart_store import QuickStore
    if text.lstrip()[:1] in ("{", "["):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, (dict, list)):
            clean = _redact_json(parsed, values, ledger)
            if clean != parsed:
                text = json.dumps(clean)
    return QuickStore.redact_secret_spans(text, values, ledger)


def _redact_json(item, values, ledger):
    if isinstance(item, str):
        return _redact_owner_text(item, values, ledger)
    if isinstance(item, list):
        return [_redact_json(value, values, ledger) for value in item]
    if isinstance(item, dict):
        return {_redact_json(key, values, ledger): _redact_json(value, values, ledger) for key, value in item.items()}
    return item


def _redact_transcript(copy, tables, redaction):
    """Every text column of every exported table, with known and retired secret values replaced.

    Codex review on #259: owner content outside the transcript (notes, Memory, candidates, ...) can hold
    a value too.  FTS tables are skipped: their triggers follow the content rows they index.
    """
    from .quickstart_store import QuickStore
    values, ledger = redaction
    if not values and not ledger:
        return
    virtual = {row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%'")}
    shadow = {name for name in tables for base in virtual if name.startswith(base + "_")}
    for table in sorted(tables - virtual - shadow):
        if table.startswith("sqlite_"):
            continue
        columns = [row[1] for row in copy.execute(f'PRAGMA table_info("{table}")')
                   if ((row[2] or "").upper() in ("", "TEXT") or "CHAR" in (row[2] or "").upper())
                   and _owner_content_column(row[1])]
        for column in columns:
            try:
                rows = copy.execute(f'SELECT rowid, "{column}" FROM "{table}" WHERE typeof("{column}")=\'text\'').fetchall()
            except sqlite3.OperationalError:
                continue  # a WITHOUT ROWID table: none in the owner schema today
            for rowid, text in rows:
                clean = _redact_owner_text(text, values, ledger)
                if clean != text:
                    copy.execute(f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?', (clean, rowid))
    # #271: an FTS5 delete only marks the old terms; their text stays in the index segments, so each index is
    # rebuilt from its redacted rows.  A rebuild that fails stops the export rather than keep those terms.
    for (table,) in copy.execute("SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%USING fts5%'").fetchall():
        copy.execute(f'INSERT INTO "{table}"("{table}") VALUES (\'rebuild\')')

def export_owner_state(data, archive):
    data, archive = Path(data).expanduser().resolve(), Path(archive).expanduser().resolve()
    database = data / DB_RELATIVE
    if not database.is_file(): raise ValueError("Still owner database does not exist.")
    archive = archive if archive.name.endswith(".tar.gz") else archive.with_name(archive.name + ".tar.gz")
    with tempfile.TemporaryDirectory() as temporary:
        staging = Path(temporary) / ROOT;(staging / "private").mkdir(parents=True, mode=0o700)
        from .quickstart_store import QuickStore
        # The same decryption-aware source the runtime redaction uses; an unreadable value stops the export.
        # Codex review on #259: the material is read before and after the snapshot; a secret rotated
        # meanwhile repeats the snapshot with the newer material (bounded), else nothing is exported.
        portable_db = staging / DB_RELATIVE
        def material():
            try:
                return QuickStore(data).secret_redaction_material()
            except Exception as exc:
                raise ValueError("Still could not read the secrets it must remove from the export; nothing was exported.") from exc
        redaction = material()
        for _attempt in range(3):
            if portable_db.exists(): portable_db.unlink()
            _portable_db(database, portable_db, redaction)
            after = material()
            if after == redaction: break
            redaction = after
        else:
            raise ValueError("Secrets kept changing during the export; nothing was exported.")
        portable_db.chmod(0o600)
        files = {DB_RELATIVE: _sha256(portable_db)}
        plugins = data / "plugins"
        if plugins.is_dir():
            for source in sorted(plugins.glob("*.json")):
                manifest = validate(json.loads(source.read_text()))
                relative = "plugins/" + source.name;target = staging / relative;target.parent.mkdir(mode=0o700, exist_ok=True)
                shutil.copyfile(source, target);target.chmod(0o600);files[relative] = _sha256(target)
                # #961: a skill declaration travels with its pinned content (plugins/skills/<digest>/<name>/),
                # read through the same link/size checks a Work's read uses.
                for skill in manifest.get("skills") or ():
                    from .skills import SkillError, _walk
                    folder = plugins / "skills" / skill["digest"] / skill["name"]
                    try: content = _walk(folder)
                    except SkillError: continue  # missing content: the declaration restores as unloadable, as it was
                    for name, body in content.items():
                        relative = f"plugins/skills/{skill['digest']}/{skill['name']}/{name}";target = staging / relative
                        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        target.write_bytes(body);target.chmod(0o600);files[relative] = _sha256(target)
        manifest = {"format": FORMAT, "files": files, "connections_included": False,
                    "restore_notice": "Claim this runtime and reconnect engines, Telegram, models, and local folders."}
        (staging / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))
        archive.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, "w:gz") as bundle:
            for path in sorted(staging.rglob("*")): bundle.add(path, arcname=str(Path(ROOT) / path.relative_to(staging)), recursive=False)
    return archive

def _safe_members(bundle):
    members = bundle.getmembers()
    for member in members:
        path = Path(member.name)
        if member.issym() or member.islnk() or path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] != ROOT: raise ValueError("Unsafe owner-state archive.")
    return members

def restore_owner_state(archive, data):
    archive, data = Path(archive).expanduser().resolve(), Path(data).expanduser().resolve()
    if not archive.is_file(): raise ValueError("Owner-state archive does not exist.")
    if data.exists() and any(data.iterdir()): raise ValueError("Restore target must be empty.")
    # Stage on the target filesystem so the final rename is atomic. Validation
    # finishes before the empty destination is touched, preventing a malformed
    # archive or copy failure from leaving a partly restored runtime.
    data.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as bundle, tempfile.TemporaryDirectory(
            dir=data.parent, prefix=".agentos-restore-") as temporary:
        bundle.extractall(temporary, members=_safe_members(bundle), filter="data");staged = Path(temporary) / ROOT
        try: manifest = json.loads((staged / "manifest.json").read_text())
        except (OSError, ValueError) as exc: raise ValueError("Invalid owner-state archive.") from exc
        files = manifest.get("files") if isinstance(manifest, dict) else None
        if manifest.get("format") != FORMAT or not isinstance(files, dict) or DB_RELATIVE not in files: raise ValueError("Unsupported owner-state archive.")
        expected = set(files) | {"manifest.json"};actual = {str(path.relative_to(staged)) for path in staged.rglob("*") if path.is_file()}
        if actual != expected or any(not isinstance(name, str) or not isinstance(digest, str) for name, digest in files.items()): raise ValueError("Invalid owner-state archive contents.")
        for name, digest in files.items():
            path = staged / name
            if Path(name).is_absolute() or ".." in Path(name).parts or _sha256(path) != digest: raise ValueError("Owner-state archive integrity check failed.")
            # Declarations are the direct plugins/*.json; skill content below plugins/skills/ is data (#961).
            if name.startswith("plugins/") and name.count("/") == 1: validate(json.loads(path.read_text()))
        with closing(sqlite3.connect(staged / DB_RELATIVE)) as db, db:
            # #1526: an archived file may carry WAL mode; the restore's deletions and VACUUM must land in the file itself.
            db.execute("PRAGMA journal_mode=DELETE")
            if not db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='config'").fetchone(): raise ValueError("Invalid owner-state database.")
            _unpair(db)
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='work_read_results'").fetchone():
                if db.execute("DELETE FROM work_read_results").rowcount:
                    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='read_pages_search'").fetchone():
                        db.execute("INSERT INTO read_pages_search(read_pages_search) VALUES('rebuild')")
                    db.commit()
                    db.execute("VACUUM")
        for suffix in ("-wal", "-shm"):
            Path(str(staged / DB_RELATIVE) + suffix).unlink(missing_ok=True)
        if data.exists():
            # rmdir is deliberately race-safe: if anything appeared after the
            # initial emptiness check, restoration refuses instead of merging.
            try: data.rmdir()
            except OSError as exc: raise ValueError("Restore target must remain empty.") from exc
        os.replace(staged, data)
    (data / "private").chmod(0o700);(data / DB_RELATIVE).chmod(0o600)
    return data
