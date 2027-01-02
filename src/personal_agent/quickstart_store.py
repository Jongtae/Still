"""Private, single-owner persistence for the quickstart."""

from . import work_status as ws
from .messages import msg
from .memory_terms import cleared_meta
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar, copy_context
from functools import cached_property
import datetime
import fcntl
import hashlib
import hmac
import json
import logging

import math
import os
import re
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import traceback
import unicodedata
import uuid

from .conversation_projection import qualify_transcript, turn_qualifier

LOG = logging.getLogger(__name__)

#: #367: the transcript rows the owner forgot; every AI reader of ``messages`` leaves them out.
FORGOTTEN_MESSAGE_IDS='SELECT message_id FROM forgotten_messages'
#: #452: what a Memory row rests on (NULL: unknown, every row written before).
MEMORY_BASES=('owner_said','inferred','observed')
MEMORY_EVIDENCE_CHARS=300
#: #380: the ``forget_record`` actions that change what Still keeps about the owner.
#: #955 review: revert (undoing a save by asking) is the owner managing what Still keeps, too.
OWNER_STATE_ACTIONS=('forget','delete','undo','revert')

READ_RESULT_EXCERPT_CHARS = 4000
HOST_LEDGER_RESULT_CHARS = 32768
READ_RESULTS_PER_WORK = 24
READ_RESULT_RETENTION_SECONDS = 30 * 86400
#: #307: address-bearing public reads and mediated browser views of HTTP(S) pages,
#: including signed-in views. Browser action receipts and owner-private rows stay out.
READ_PAGE_BROWSER_VIEW_SQL = """(
    {row}.tool IN ('browser_open','browser_read','browser_find')
    AND (lower({row}.page_url) GLOB 'http://[^/?#:@ ]*'
         OR lower({row}.page_url) GLOB 'https://[^/?#:@ ]*')
)"""
READ_PAGE_ROW_SQL = ("(({row}.source_kind='public' AND {row}.page_url IS NOT NULL) OR "
                     "({row}.source_kind='outside' AND " + READ_PAGE_BROWSER_VIEW_SQL + "))")
READ_PAGES_FOUND = 5
_ANY_READ_RESULT_EPOCH = object()
_READ_CHECKPOINT_WRITER = ContextVar('read_checkpoint_writer', default=None)


def copy_read_checkpoint_context():
    """Capture the current run's epoch before dispatching work to another thread."""
    fence = _READ_CHECKPOINT_WRITER.get()
    if fence is None or not callable(fence[2]):
        return copy_context()
    store, work_id, epoch, terminal = fence
    with store.read_checkpoint_writer(work_id, epoch(), terminal=terminal):
        return copy_context()


def fts_prefix_expression(query):
    """An FTS5 MATCH expression for ``query``: up to 12 quoted prefix terms, Hangul ones also two shorter prefixes."""
    terms=list(dict.fromkeys(re.findall(r'[^\W_]+',query,flags=re.UNICODE)))[:12]
    terms=[term[:64] for term in terms if len(term)>1]
    prefixes=[]
    for term in terms:
        prefixes.append(term)
        if re.fullmatch('[가-힣]+',term):
            prefixes.extend(term[:n] for n in range(len(term)-1,max(1,len(term)-3),-1))
    return ' OR '.join('"'+term+'"*' for term in dict.fromkeys(prefixes))


#: #423: the Works whose text is the owner's own words, which owner-model upkeep, the dream and recall of
#: owner words may learn from (``j`` is the jobs alias): typed by the owner on a conversation surface, or an
#: API request whose caller declared it the owner's words.  A bare API request (``channel`` 'web', e.g. a
#: developer's verification call) is still answered, with its owner authority, but never learned from.
#: #1601: ``owner_replay.CHANNEL``, the channel of a replay Work (kept out of every transcript reader).
REPLAY_CHANNEL='replay'
OWNER_WORDS_SQL="(j.owner_typed=1 AND (j.channel<>'web' OR j.owner_words=1))"

#: #1754: Works Still started for a preparation (``preparations.REQUEST_KEY_PREFIX``; a #774 continuation
#: keeps the prefix).  Their request turn is a brief Still wrote, never the owner's words.
STILL_STARTED_PREFIX='preparation:'
STILL_STARTED_SQL="(j.request_key LIKE 'preparation:%')"
#: #1754: a retry of an owner request answers that request (its text is the owner's request again).
OWNER_RETRY_SQL=("(j.relation_kind='retry' AND j.related_job_id IN (SELECT o.id FROM jobs o "
                 "WHERE o.owner_typed=1 AND (o.channel<>'web' OR o.owner_words=1)))")
#: #1754: what the owner's AI may search in its own log (``search_conversation(sources='all')``).
RECALL_SOURCES_SQL=f"({OWNER_WORDS_SQL} OR {OWNER_RETRY_SQL} OR {STILL_STARTED_SQL})"
#: #1754: finite bounds of one log search; a Work's total is bounded in ``agent_runtime``.
CONVERSATION_LIMIT_MAX=10
CONVERSATION_TURN_CHARS=400
CONVERSATION_WORK_TURN_CHARS=4000
CONVERSATION_CALL_BYTES=24000
CONVERSATION_SCAN_ROWS=10000
CONVERSATION_REOPEN_IDS=60
#: #1754: the exchanges and characters one Work may read through ``search_conversation`` in total.
CONVERSATION_WORK_EXCHANGES=80
CONVERSATION_WORK_CHARS=120000


def query_term_groups(query):
    """#1754: casefolded query terms (at most 12, two characters or more), each with the same shorter Hangul
    prefix variants ``fts_prefix_expression`` uses, for substring matching."""
    terms=list(dict.fromkeys(re.findall(r'[^\W_]+',query.casefold(),flags=re.UNICODE)))[:12]
    groups=[]
    for term in (term[:64] for term in terms if len(term)>1):
        variants=[term]
        if re.fullmatch('[가-힣]+',term):
            variants.extend(term[:n] for n in range(len(term)-1,max(1,len(term)-3),-1))
        groups.append(variants)
    return groups


def row_value(row, key):
    """A column of a sqlite3.Row, or None when this store's schema lacks it."""
    try:
        return row[key]
    except (IndexError, KeyError):
        return None


# #744: current request plus recent owner turns. Sixteen owner turns cover at
# least the worker's 16-message conversation window, without a lifetime scan.
OWNER_FACT_TURNS = 16


def owner_words_work(job):
    """Whether one Work row's text is the owner's own words (#423; ``OWNER_WORDS_SQL`` for one row)."""
    return bool(job) and job.get('owner_typed')==1 and (job.get('channel')!='web' or job.get('owner_words')==1)


def forgotten_turn(role, work='jobs.id'):
    """#367: SQL true when a ``role`` transcript row of the Work ``work`` was forgotten.

    ``jobs.message`` / ``jobs.response`` copy those rows, so a reader of the copy withholds it too.
    """
    return (f"EXISTS (SELECT 1 FROM messages fm JOIN forgotten_messages ff ON ff.message_id=fm.id "
            f"WHERE fm.job_id={work} AND fm.role='{role}')")
from .telegram_store import TelegramStore
from .preparations import TABLE_SQL as PREPARATIONS_TABLE_SQL, migrate as migrate_preparations
from .owner_model import TABLE_SQL as OWNER_MODEL_TABLE_SQL


_SECRET_STATE_LOCK = threading.RLock()
#: #1470: the non-browser actions whose exact request the owner approves once (step approval).
#: One list: the store mints their approvals and the service shows and resumes them.
REQUEST_APPROVAL_ACTIONS = frozenset({'api_request', 'connector_call', 'code_run', 'self_set_write'})


#: #1526: a store connection open this long is logged with the code that held it.
HOLD_WARN_SECONDS = 3.0

#: #262: how often one statement is prepared again after a concurrent schema change hid it.
VTABLE_RECONNECT_ATTEMPTS = 5


class _StoreConnection(sqlite3.Connection):
    """A store connection that prepares a statement again when a concurrent schema change interrupted it (#262).

    Preparing a statement that reaches an FTS5 table (``messages_search``, ``memories_search``,
    directly or through their triggers) connects the virtual table, which reads its own
    ``%_config`` table.  When another connection changed the schema in between (a module
    creating its table on first use, or another process opening the store), that nested read
    meets ``SQLITE_SCHEMA``.  SQLite prepares a statement again on ``SQLITE_SCHEMA`` by itself,
    but FTS5 reports this one as "vtable constructor failed", so the retry never happens.  The
    statement failed before it ran, so preparing it again is what SQLite would have done.
    """

    def execute(self, sql, parameters=(), /):
        for attempt in range(VTABLE_RECONNECT_ATTEMPTS):
            try:
                return super().execute(sql, parameters)
            except sqlite3.OperationalError as error:
                if not str(error).startswith('vtable constructor failed') or attempt+1==VTABLE_RECONNECT_ATTEMPTS:
                    raise
                time.sleep(0.005*(attempt+1))


#: #407: the transcript row of a plan preview the owner read before the worker ran (``messages.delivery_projection``).
PREVIEW_PROJECTION = 'preview'
#: #407: the transcript row of an interim message the worker sent the owner while the Work ran (``tell_owner``).
UPDATE_PROJECTION = 'update'
#: Rows a Work showed the owner before its reply; none of them is the reply.
INTERIM_PROJECTIONS = (PREVIEW_PROJECTION, UPDATE_PROJECTION)
#: #1853: the transcript row of a notice a surface delivered to the owner (``messages.notification_id``).
NOTICE_PROJECTION = 'notice'
#: Rows a Work's transcript holds that are not its reply.
NON_REPLY_PROJECTIONS = (*INTERIM_PROJECTIONS, NOTICE_PROJECTION)


class QuickStore:
    @cached_property
    def telegram(self):
        """The Telegram tables' interface (``telegram_store``, #21 slice 3): same file, same connections."""
        return TelegramStore(self)

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.private = self.root/'private'
        self.private.mkdir(exist_ok=True, mode=0o700)
        self.private.chmod(0o700)
        self.path = self.private/'quickstart.db'
        self.bootstrap = self.private/'bootstrap'
        self.secret_path = self.private/'connections.json'
        self.secret_lock_path = self.private/'connections.lock'
        self.secret_lock = _SECRET_STATE_LOCK
        #: #1729: the current thread's shared read connection while a ``reading()`` scope is open.
        self._reads = threading.local()
        self.memory_search_available = False
        self._adopt_wal()
        with self.schema_transaction() as db:
            #664: trigger mirrors ws.is_terminal and ws.is_resumable_continuation; keep SQL literal.
            db.executescript('''
            CREATE TABLE IF NOT EXISTS auth(id INTEGER PRIMARY KEY CHECK(id=1), salt TEXT, password TEXT);
            CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, expires REAL);
            CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT, content TEXT, channel TEXT, created REAL);
            -- #367: transcript rows the owner chose to forget (owner_forget ``message:<id>``); no AI reader sees them.
            CREATE TABLE IF NOT EXISTS forgotten_messages(message_id INTEGER PRIMARY KEY, receipt_id TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, request_key TEXT UNIQUE, message TEXT, channel TEXT, chat_id INTEGER, status TEXT, response TEXT, error TEXT, delivery TEXT, provider TEXT, model TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS tool_events(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, tool TEXT, status TEXT, detail TEXT, created REAL);
            -- #1237: the effect scope reads preparation lineage on every effect check; keep that read off a full scan.
            CREATE INDEX IF NOT EXISTS tool_events_preparation_lineage ON tool_events(status) WHERE tool='preparation_lineage';
            CREATE INDEX IF NOT EXISTS tool_events_job ON tool_events(job_id,id);
            -- #1696: decision rotation reads the observed dispatches inside its write transaction.
            CREATE INDEX IF NOT EXISTS tool_events_api_dispatch ON tool_events(status) WHERE tool='api_dispatch';
            CREATE TABLE IF NOT EXISTS work_read_checkpoints(
                job_id TEXT PRIMARY KEY, epoch INTEGER NOT NULL, value TEXT NOT NULL,
                resume_pending INTEGER NOT NULL DEFAULT 0, resume_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS work_read_results(
                id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, tool_event_id INTEGER,
                call_id TEXT, tool TEXT NOT NULL, epoch INTEGER, created REAL NOT NULL,
                source_kind TEXT NOT NULL, full_length INTEGER NOT NULL, excerpt TEXT NOT NULL,
                page_url TEXT, page_title TEXT, page_etag TEXT, page_last_modified TEXT, page_signed_in INTEGER
            );
            CREATE INDEX IF NOT EXISTS work_read_results_job ON work_read_results(job_id,id);
            CREATE TABLE IF NOT EXISTS work_read_judgments(
                job_id TEXT NOT NULL, input_digest TEXT NOT NULL, epoch INTEGER NOT NULL,
                result TEXT, PRIMARY KEY(job_id,input_digest)
            );
            -- Intake is authority state, never a dispatched tool or an effect receipt.
            CREATE TABLE IF NOT EXISTS work_intake_sources(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, detail TEXT NOT NULL, created REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS work_intake_sources_job ON work_intake_sources(job_id,id);
            CREATE TABLE IF NOT EXISTS turn_provenance(job_id TEXT PRIMARY KEY, record TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS work_decisions(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, record TEXT NOT NULL, created REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS work_decisions_job ON work_decisions(job_id, id);
            CREATE TABLE IF NOT EXISTS notes(id TEXT PRIMARY KEY, content TEXT, created REAL);
            CREATE TABLE IF NOT EXISTS memories(id TEXT PRIMARY KEY, memory_key TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL, supersedes TEXT, state TEXT NOT NULL DEFAULT 'current');
            CREATE INDEX IF NOT EXISTS memories_key_state ON memories(memory_key, state, created DESC);
            CREATE TABLE IF NOT EXISTS memory_candidates(id TEXT PRIMARY KEY, job_id TEXT, memory_key TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL, state TEXT NOT NULL DEFAULT 'pending');
            CREATE TABLE IF NOT EXISTS memory_approvals(token_hash TEXT PRIMARY KEY, owner_key TEXT NOT NULL, work_key TEXT NOT NULL, action TEXT NOT NULL, subject_id TEXT NOT NULL, memory_key TEXT NOT NULL, source_digest TEXT NOT NULL, content_digest TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL DEFAULT 'issued', result_id TEXT, expected_memory_id TEXT, expected_memory_digest TEXT);
            CREATE TABLE IF NOT EXISTS telegram_task_cards(job_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, message_id INTEGER NOT NULL, state TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS telegram_photo_attachments(job_id TEXT PRIMARY KEY, file_id TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS work_steers(source_job_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, content TEXT NOT NULL, created REAL NOT NULL, delivered_at REAL, answered_at REAL);
            CREATE INDEX IF NOT EXISTS work_steers_job ON work_steers(job_id, delivered_at);
            CREATE TABLE IF NOT EXISTS telegram_photo_albums(job_id TEXT PRIMARY KEY, generation TEXT NOT NULL, chat_id INTEGER NOT NULL, media_group_id TEXT NOT NULL, last_received REAL NOT NULL, caption TEXT NOT NULL DEFAULT '', UNIQUE(generation,chat_id,media_group_id));
            CREATE TABLE IF NOT EXISTS telegram_notifications(id TEXT PRIMARY KEY, job_id TEXT NOT NULL, chat_id INTEGER NOT NULL, generation TEXT NOT NULL, kind TEXT NOT NULL, fingerprint TEXT, state TEXT NOT NULL, message_id INTEGER, created REAL NOT NULL, UNIQUE(job_id, kind));
            CREATE TABLE IF NOT EXISTS context_events(id TEXT PRIMARY KEY, captured_at REAL NOT NULL, source_kind TEXT NOT NULL, content TEXT NOT NULL, content_hash TEXT NOT NULL, expires_at REAL NOT NULL, sharing_state TEXT NOT NULL, source_app TEXT NOT NULL, source_domain TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS context_events_expiry ON context_events(expires_at);
            CREATE TABLE IF NOT EXISTS context_sharing_policies(assistant_id TEXT PRIMARY KEY, approved INTEGER NOT NULL, approved_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS context_job_attachments(job_id TEXT PRIMARY KEY, event_ids TEXT NOT NULL, assistant_id TEXT NOT NULL, approved INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS context_location_requests(
              id TEXT PRIMARY KEY, job_id TEXT NOT NULL, chat_id INTEGER NOT NULL, generation TEXT NOT NULL,
              context_epoch INTEGER NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL);
            DROP TRIGGER IF EXISTS telegram_photo_terminal_cleanup;
            CREATE TRIGGER telegram_photo_terminal_cleanup AFTER UPDATE OF status ON jobs
              WHEN NEW.status IN ('succeeded','failed','partial','cancelled','interrupted','unknown','blocked')
               AND NOT (
                 (NEW.status IN ('failed','partial') AND (
                   EXISTS (
                     SELECT 1 FROM config, json_each(CASE WHEN json_valid(config.value) THEN config.value ELSE '{}' END)
                     WHERE config.key IN ('browser_login_requests','browser_step_requests')
                       AND json_each.key=NEW.id
                       AND (
                         (config.key='browser_login_requests' AND json_extract(json_each.value,'$.state') IN ('requested','opening','offered','closing','resuming'))
                         OR (config.key='browser_step_requests' AND json_extract(json_each.value,'$.state') IN ('requested','issued'))
                       )
                   )
                   OR EXISTS (SELECT 1 FROM context_job_attachments WHERE job_id=NEW.id AND approved=0)
                   OR EXISTS (SELECT 1 FROM config WHERE config.key='budget_continue:'||NEW.id AND json_valid(config.value)
                                AND json_extract(config.value,'$.state') IN ('pending','offered'))
                 ))
                 OR EXISTS (SELECT 1 FROM context_location_requests WHERE job_id=NEW.id AND state='pending'
                              AND expires>CAST(strftime('%s','now') AS REAL))
               )
              BEGIN
                DELETE FROM telegram_photo_attachments WHERE job_id=NEW.id;
                DELETE FROM telegram_photo_albums WHERE job_id=NEW.id;
              END;
            CREATE TABLE IF NOT EXISTS telegram_context_choices(token TEXT PRIMARY KEY, job_id TEXT NOT NULL, event_id TEXT NOT NULL, chat_id INTEGER NOT NULL, generation TEXT NOT NULL, message_id INTEGER, state TEXT NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY, title TEXT NOT NULL, purpose TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active', created REAL NOT NULL, updated REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS workspace_results(id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, job_id TEXT NOT NULL, content TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '', created REAL NOT NULL, UNIQUE(workspace_id, job_id));
            CREATE INDEX IF NOT EXISTS workspace_results_workspace ON workspace_results(workspace_id, created DESC);
            ''')
            # #921: derived columns must precede the external-content FTS setup.
            memory_columns = {row['name'] for row in db.execute('PRAGMA table_info(memories)')}
            for name in ('retrieval_terms', 'retrieval_terms_meta'):
                if name not in memory_columns:
                    db.execute(f'ALTER TABLE memories ADD COLUMN {name} TEXT')
            self._setup_memory_search(db)
            # #221: the same rebuildable FTS5 pattern over the transcript, so a request can recall
            # the owner's own earlier words; ``messages`` stays the only source of truth.
            try:
                fts_existed = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages_search'").fetchone()
                db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS messages_search USING fts5(content, content='messages', content_rowid='id', tokenize='unicode61')")
                db.executescript('''
                    CREATE TRIGGER IF NOT EXISTS messages_search_ai AFTER INSERT ON messages BEGIN
                      INSERT INTO messages_search(rowid,content) VALUES(new.id,new.content);
                    END;
                    CREATE TRIGGER IF NOT EXISTS messages_search_ad AFTER DELETE ON messages BEGIN
                      INSERT INTO messages_search(messages_search,rowid,content) VALUES('delete',old.id,old.content);
                    END;
                    CREATE TRIGGER IF NOT EXISTS messages_search_au AFTER UPDATE OF content ON messages BEGIN
                      INSERT INTO messages_search(messages_search,rowid,content) VALUES('delete',old.id,old.content);
                      INSERT INTO messages_search(rowid,content) VALUES(new.id,new.content);
                    END;
                ''')
                if not fts_existed:
                    db.execute("INSERT INTO messages_search(messages_search) VALUES('rebuild')")
                self.messages_search_available = True
            except sqlite3.OperationalError:
                self.messages_search_available = False
            # SEC-ATTN-01 (#659): owner-accepted preparations, one indexed tick query.
            db.executescript(PREPARATIONS_TABLE_SQL)
            # #719: the watch window and silent-unless-needed columns, among others.
            migrate_preparations(db)
            # #805: the durable post-Work owner-model upkeep queue; #998: keyed by (Work, kind).
            db.executescript(OWNER_MODEL_TABLE_SQL)
            # #744: move pre-merge marks out of the call ledger atomically. Keep
            # every source and its order, including across concurrent openers.
            for row in db.execute("SELECT job_id,detail,created FROM tool_events WHERE tool='outside_content' ORDER BY id").fetchall():
                detail = self._outside_content_detail(json.loads(row['detail']))
                self._insert_intake_source(db, row['job_id'], detail, row['created'])
            db.execute("DELETE FROM tool_events WHERE tool='outside_content'")
            # #188: when a prompt's send completed, the time the owner could first have seen it.
            # Nullable and never backfilled: a prompt sent before this column existed has none.
            columns={row['name'] for row in db.execute('PRAGMA table_info(telegram_notifications)')}
            if 'sent_at' not in columns: db.execute('ALTER TABLE telegram_notifications ADD COLUMN sent_at REAL')
            # #213: the owner's Mattermost post each Work answers, Still's reply post, and what it replied to.
            db.execute('CREATE TABLE IF NOT EXISTS mattermost_turns(job_id TEXT PRIMARY KEY, owner TEXT NOT NULL, '
                       'source_post_id TEXT, reply_post_id TEXT, reply_to_post_id TEXT, created REAL NOT NULL)')
            # #1141: iMessage GUIDs and sends awaiting a Messages echo.
            db.execute('CREATE TABLE IF NOT EXISTS imessage_turns(job_id TEXT PRIMARY KEY, owner TEXT NOT NULL, '
                       'source_post_id TEXT, reply_post_id TEXT, reply_to_post_id TEXT, created REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS imessage_events(guid TEXT PRIMARY KEY, created REAL NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS imessage_sends(id TEXT PRIMARY KEY, job_id TEXT, notification_id TEXT, '
                       'generation TEXT NOT NULL, handle TEXT NOT NULL, text_digest TEXT NOT NULL, '
                       'state TEXT NOT NULL, created REAL NOT NULL, settled REAL, echo_guid TEXT)')
            if 'echo_guid' not in {row['name'] for row in db.execute('PRAGMA table_info(imessage_sends)')}:
                db.execute('ALTER TABLE imessage_sends ADD COLUMN echo_guid TEXT')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS imessage_sends_echo ON imessage_sends(echo_guid) '
                       'WHERE echo_guid IS NOT NULL')
            # A tapback owner act stays here until its owner-act worker finishes, so a restart replays it.
            db.execute('CREATE TABLE IF NOT EXISTS imessage_pending_acts(guid TEXT PRIMARY KEY, target TEXT NOT NULL, '
                       'emoji TEXT NOT NULL, generation TEXT NOT NULL, created REAL NOT NULL)')
            # #214: the same for Slack (message ts), and the Socket Mode events and button presses already taken.
            db.execute('CREATE TABLE IF NOT EXISTS slack_turns(job_id TEXT PRIMARY KEY, owner TEXT NOT NULL, '
                       'source_post_id TEXT, reply_post_id TEXT, reply_to_post_id TEXT, created REAL NOT NULL)')
            turn_columns={row['name'] for row in db.execute('PRAGMA table_info(slack_turns)')}
            for column, declaration in (('thread_ts', 'TEXT'), ('status_failed', 'INTEGER NOT NULL DEFAULT 0')):
                if column not in turn_columns:
                    db.execute(f'ALTER TABLE slack_turns ADD COLUMN {column} {declaration}')
            db.execute('CREATE TABLE IF NOT EXISTS slack_events(key TEXT PRIMARY KEY, created REAL NOT NULL)')
            if 'act' not in {row['name'] for row in db.execute('PRAGMA table_info(slack_events)')}:
                db.execute('ALTER TABLE slack_events ADD COLUMN act TEXT')
            # #438: the same for the terminal conversation (line ids within one terminal session).
            db.execute('CREATE TABLE IF NOT EXISTS terminal_turns(job_id TEXT PRIMARY KEY, owner TEXT NOT NULL, '
                       'source_post_id TEXT, reply_post_id TEXT, reply_to_post_id TEXT, created REAL NOT NULL)')
            # #213: the conversation surface whose delivery claims a notice; every earlier row is Telegram's.
            if 'surface' not in columns:
                db.execute("ALTER TABLE telegram_notifications ADD COLUMN surface TEXT NOT NULL DEFAULT 'telegram'")
            read_result_columns = {row['name'] for row in db.execute('PRAGMA table_info(work_read_results)')}
            for column, declaration in (('page_url', 'TEXT'), ('page_title', 'TEXT'), ('page_etag', 'TEXT'),
                                        ('page_last_modified', 'TEXT'), ('page_signed_in', 'INTEGER')):
                if column not in read_result_columns:
                    db.execute(f'ALTER TABLE work_read_results ADD COLUMN {column} {declaration}')
            self._setup_read_pages_search(db)
            columns={row['name'] for row in db.execute('PRAGMA table_info(messages)')}
            if 'workspace_id' not in columns: db.execute('ALTER TABLE messages ADD COLUMN workspace_id TEXT')
            if 'job_id' not in columns: db.execute('ALTER TABLE messages ADD COLUMN job_id TEXT')
            # #1523: the line-bundle flush checks each part's messages inside its transaction; without this
            # index that check scanned every message per part and held the store for seconds on every tick.
            db.execute('CREATE INDEX IF NOT EXISTS messages_job ON messages(job_id)')
            if 'delivery_projection' not in columns: db.execute('ALTER TABLE messages ADD COLUMN delivery_projection TEXT')
            # #1853: a delivered notice's row names its notification, so a resend or retry records it once.
            if 'notification_id' not in columns: db.execute('ALTER TABLE messages ADD COLUMN notification_id TEXT')
            db.execute('CREATE UNIQUE INDEX IF NOT EXISTS messages_notification ON messages(notification_id) '
                       'WHERE notification_id IS NOT NULL')
            columns={row['name'] for row in db.execute('PRAGMA table_info(jobs)')}
            if 'workspace_id' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN workspace_id TEXT')
            if 'relation_kind' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN relation_kind TEXT')
            if 'related_job_id' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN related_job_id TEXT')
            # #598: what the owner's terminal bubble reads for a failed/partial/
            # unknown Work.  ``error`` stays the technical cause (tool ids) for
            # Task detail; ``owner_cause`` is the same cause in owner words and
            # ``owner_verified`` the portion the Work's typed Evidence supports.
            # Neither is ever sent to a model: they are not transcript rows.
            if 'owner_cause' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN owner_cause TEXT')
            if 'owner_verified' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN owner_verified TEXT')
            # #847: the one closing note after a delivered answer (no tool names).
            if 'owner_note' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN owner_note TEXT')
            # #626: the owner's own source time/identity, separate from
            # ``created`` (local persistence time).  Nullable and never
            # backfilled: an unknown source time stays unknown.
            if 'source_at' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN source_at REAL')
            if 'source_edited_at' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN source_edited_at REAL')
            if 'source_message_key' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN source_message_key TEXT')
            db.execute('CREATE INDEX IF NOT EXISTS jobs_source_message_key ON jobs(source_message_key)')
            # #814: 1 only for a Work whose message the owner typed (web chat, Telegram text);
            # NULL for everything Still enqueues (preparations, continuations, retries, checks).
            if 'owner_typed' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN owner_typed INTEGER')
            # #423: 1 only for an API Work whose caller declared the message the owner's own words (an eval
            # playing the owner); NULL otherwise.  See ``OWNER_WORDS_SQL``.
            if 'owner_words' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN owner_words INTEGER')
            # #2200: every change a running Work makes asks what the owner typed since (``newer_owner_messages``).
            db.execute('CREATE INDEX IF NOT EXISTS jobs_owner_typed ON jobs(created,status) WHERE owner_typed=1')
            # #632: nullable Work facts; legacy rows stay unrecorded.
            # Only worker-run endings write them, with no backfill.
            if 'goal_outcome' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN goal_outcome TEXT')
            if 'effect_state' not in columns: db.execute('ALTER TABLE jobs ADD COLUMN effect_state TEXT')
            # #308 S1: a steer is answered only when a reply its Work delivered was made after the
            # worker was handed it; a steer handed over before this column folded as it did then.
            if 'answered_at' not in {row['name'] for row in db.execute('PRAGMA table_info(work_steers)')}:
                db.execute('ALTER TABLE work_steers ADD COLUMN answered_at REAL')
                db.execute("UPDATE work_steers SET answered_at=delivered_at WHERE delivered_at IS NOT NULL AND job_id IN "
                           f"(SELECT id FROM jobs WHERE status IN {ws.sql_in(ws.DELIVERED_RESULT)})")
            memory_columns={row['name'] for row in db.execute('PRAGMA table_info(memories)')}
            # #220: append + invalidate: which save ended a row, why and when; and the last day a fact holds.
            for name,kind in (('owner_key','TEXT'),('work_key','TEXT'),('content_digest','TEXT'),('candidate_id','TEXT'),
                              ('invalidated_by','TEXT'),('invalidation_reason','TEXT'),('invalidated_at','REAL'),
                              ('valid_until','TEXT'),
                              # #425: who wrote a row when it was not a request's own save ('dream': the look back).
                              ('origin','TEXT'),
                              # #443: cited Work ids as JSON; NULL keeps the legacy anchor lookup.
                              ('source_works','TEXT'),
                              # #452: what the row rests on - the owner's own words, an inference - its quoted
                              # evidence and the owner's message it was found in; NULL is unknown (older rows).
                              ('basis','TEXT'),('evidence','TEXT'),('evidence_message','TEXT')):
                if name not in memory_columns: db.execute(f'ALTER TABLE memories ADD COLUMN {name} {kind}')
            candidate_columns={row['name'] for row in db.execute('PRAGMA table_info(memory_candidates)')}
            for name,kind in (('owner_key','TEXT'),('work_key','TEXT'),('content_digest','TEXT'),('decided','REAL'),('resulting_memory_id','TEXT'),('source','TEXT')):
                if name not in candidate_columns: db.execute(f'ALTER TABLE memory_candidates ADD COLUMN {name} {kind}')
            approval_columns={row['name'] for row in db.execute('PRAGMA table_info(memory_approvals)')}
            for name in ('expected_memory_id','expected_memory_digest'):
                if name not in approval_columns: db.execute(f'ALTER TABLE memory_approvals ADD COLUMN {name} TEXT')
            default_owner=self._memory_binding('local-owner')
            for row in db.execute('SELECT id,memory_key,content,owner_key,content_digest FROM memories'):
                db.execute('UPDATE memories SET owner_key=?,content_digest=? WHERE id=?',
                           (row['owner_key'] or default_owner,row['content_digest'] or self.memory_digest(row['memory_key'],row['content']),row['id']))
            for row in db.execute('SELECT id,job_id,memory_key,content,owner_key,work_key,content_digest FROM memory_candidates'):
                db.execute('UPDATE memory_candidates SET job_id=NULL,owner_key=?,work_key=?,content_digest=? WHERE id=?',
                           (row['owner_key'] or default_owner,row['work_key'] or self._memory_binding(row['job_id'] or 'legacy-work'),
                            row['content_digest'] or self.memory_digest(row['memory_key'],row['content']),row['id']))
            # #657: retain old records as inert history, never as active sharing authority.
            retired = dict(self.config('retired_family_657', {}, db=db) or {})
            changed = 0
            for key in ('family_setups', 'family_shared_sites', 'shared_sites'):
                row = db.execute('SELECT value FROM config WHERE key=?', (key,)).fetchone()
                if row:
                    retired.setdefault(key, row['value'])
                    db.execute('DELETE FROM config WHERE key=?', (key,))
                    changed += 1
            drafts = self.config('settings_change_drafts', {}, db=db)
            if isinstance(drafts, dict):
                family_drafts = {key: row for key, row in drafts.items()
                                 if isinstance(row, dict) and row.get('category') == 'family'}
                if family_drafts:
                    retired.setdefault('settings_change_drafts', {}).update(family_drafts)
                    self.put('settings_change_drafts', {key: row for key, row in drafts.items()
                                                       if key not in family_drafts}, db=db)
                    changed += len(family_drafts)
            telegram = self.config('telegram', {}, db=db)
            if isinstance(telegram, dict) and 'pair_user_id' in telegram:
                retired.setdefault('pair_user_id', telegram.pop('pair_user_id'))
                self.put('telegram', telegram, db=db)
                changed += 1
            if changed:
                self.put('retired_family_657', retired, db=db)
                LOG.info('family sharing retired (#657): config records=%s; owner data retained', changed)
            self._retire_family_files()
            # #739: removed connector records are inert history; credentials are removed.
            prefix = '_'.join(('drive', 'web', 'oauth')) + '_'
            retired = dict(self.config('retired_drive_739', {}, db=db) or {})
            changed = 0
            for suffix in ('pending', 'tokens', 'status', 'selected_files', 'picker_grant'):
                key = prefix + suffix
                row = db.execute('SELECT value FROM config WHERE key=?', (key,)).fetchone()
                if row:
                    # Only lifecycle/selection metadata is historical evidence, never credentials.
                    if suffix in ('status', 'selected_files'):
                        retired.setdefault(suffix, json.loads(row['value']))
                    db.execute('DELETE FROM config WHERE key=?', (key,))
                    changed += 1
            # Every legacy selected-file wait lost its continuation, including
            # ones stranded by an earlier retirement or overwritten handoff.
            settled = 0
            for row in db.execute("SELECT id FROM jobs WHERE status='awaiting_drive'").fetchall():
                settled += self.fail_waiting_work(row['id'], msg('quickstart_store.drive_connection_retired'),
                                                 waiting_status='awaiting_drive', db=db)
            removed = sum(self.remove_secret(key) for key in self.secret_items('encrypted:' + prefix))
            files_removed = 0
            for name in ('drive-localhost-cert.pem', 'drive-localhost-key.pem'):
                path = self.private / name
                try:
                    path.unlink()
                except FileNotFoundError:
                    continue
                files_removed += 1
            if changed or removed or files_removed or settled:
                self.put('retired_drive_739', retired, db=db)
                LOG.info('removed Drive connector retired (#739): config=%s secrets=%s files=%s settled_work=%s; owner data retained',
                         changed, removed, files_removed, settled)
        self.path.chmod(0o600)
        if not self.claimed() and not self.bootstrap.exists():
            self.write_private(self.bootstrap, secrets.token_urlsafe(32))

    def _retire_family_files(self):
        """Retire only the removed feature's secrets/files, restart-safe (#657).

        Owner sessions, original instance directories, Work and conversation records stay.
        Hard-link before unlink avoids overwriting an archive if startup is interrupted.
        """
        removed = sum(self.remove_secret(key) for key in self.secret_items('family_handoff.'))
        moved = 0
        for name in ('family-setup.json', 'owner-link.secret'):
            path = self.private / name
            archive = self.private / (name + '.retired-657')
            if not path.exists():
                continue
            try:
                os.link(path, archive, follow_symlinks=False)
            except FileExistsError:
                # A previous startup may have linked it but not yet removed the active name.
                if not os.path.samestat(path.lstat(), archive.lstat()):
                    LOG.warning('family retirement archive conflict (#657); both files retained')
                    continue
            path.unlink()
            moved += 1
        if removed or moved:
            LOG.info('family sharing retired (#657): secrets=%s files=%s; owner data retained', removed, moved)

    @staticmethod
    def _probe_memory_search(db):
        """Probe FTS5 without changing any durable index or its triggers."""
        db.execute('CREATE VIRTUAL TABLE temp.memory_search_probe USING fts5(probe)')
        db.execute('DROP TABLE temp.memory_search_probe')

    @staticmethod
    def _memory_search_mode(db):
        """The actual usable index mode, also after a rolled-back migration."""
        table = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='memories_search'").fetchone()
        if not table or 'using fts5' not in table['sql'].lower():
            return 0
        columns = {row['name'] for row in db.execute('PRAGMA table_info(memories_search)')}
        if not {'memory_key', 'content'} <= columns:
            return 0
        has_meta = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_search_meta'").fetchone()
        meta = db.execute('SELECT version FROM memory_search_meta LIMIT 1').fetchone() if has_meta else None
        return 2 if meta and meta['version'] == 2 and 'retrieval_terms' in columns else 1

    def _setup_memory_search(self, db):
        # Already inside schema_transaction: SAVEPOINT preserves the real prior
        # mode on failure, rather than committing a partially replaced index.
        self.memory_search_version = 0
        self.memory_search_available = False
        try:
            self._probe_memory_search(db)
        except sqlite3.OperationalError:
            return
        self.memory_search_version = self._memory_search_mode(db)
        if self.memory_search_version != 2:
            db.execute('SAVEPOINT memory_search_v2')
            try:
                for trigger in ('memories_search_ai', 'memories_search_ad', 'memories_search_au'):
                    db.execute(f'DROP TRIGGER IF EXISTS {trigger}')
                db.execute('DROP TABLE IF EXISTS memories_search')
                db.execute("CREATE VIRTUAL TABLE memories_search USING fts5(memory_key, content, retrieval_terms, content='memories', content_rowid='rowid', tokenize='unicode61')")
                db.executescript('''
                    CREATE TRIGGER memories_search_ai AFTER INSERT ON memories BEGIN
                      INSERT INTO memories_search(rowid,memory_key,content,retrieval_terms)
                        VALUES(new.rowid,new.memory_key,new.content,new.retrieval_terms);
                    END;
                    CREATE TRIGGER memories_search_ad AFTER DELETE ON memories BEGIN
                      INSERT INTO memories_search(memories_search,rowid,memory_key,content,retrieval_terms)
                        VALUES('delete',old.rowid,old.memory_key,old.content,old.retrieval_terms);
                    END;
                    CREATE TRIGGER memories_search_au AFTER UPDATE OF memory_key,content,retrieval_terms ON memories BEGIN
                      INSERT INTO memories_search(memories_search,rowid,memory_key,content,retrieval_terms)
                        VALUES('delete',old.rowid,old.memory_key,old.content,old.retrieval_terms);
                      INSERT INTO memories_search(rowid,memory_key,content,retrieval_terms)
                        VALUES(new.rowid,new.memory_key,new.content,new.retrieval_terms);
                    END;
                ''')
                db.execute("INSERT INTO memories_search(memories_search) VALUES('rebuild')")
                db.execute('CREATE TABLE IF NOT EXISTS memory_search_meta(version INTEGER NOT NULL)')
                db.execute('DELETE FROM memory_search_meta')
                db.execute('INSERT INTO memory_search_meta(version) VALUES(2)')
            except Exception:
                db.execute('ROLLBACK TO memory_search_v2')
                db.execute('RELEASE memory_search_v2')
                # Do not log the exception: SQLite diagnostics can carry row text.
                LOG.warning('memory-search-migration-failed')
            else:
                db.execute('RELEASE memory_search_v2')
            self.memory_search_version = self._memory_search_mode(db)
        self.memory_search_available = self.memory_search_version > 0

    @contextmanager
    def schema_transaction(self):
        """The schema setup and migrations as one ``BEGIN IMMEDIATE`` transaction.

        #142: two processes opening the same store (the service and an MCP
        bridge, #605 R9) ran these statements interleaved, so one opener's
        ``CREATE TRIGGER`` met the other's and failed with "already exists"
        (an ``ALTER TABLE ADD COLUMN`` on upgrade can race the same way).
        Holding the write lock for the whole setup serializes openers; the
        later one sees the finished schema.  ``autocommit=True`` keeps
        ``executescript`` from committing midway.  #2137: every other module
        that creates or alters its own tables when it is built uses this too.
        """
        with self.db() as db:
            db.autocommit = True
            db.execute('BEGIN IMMEDIATE')
            try:
                yield db
            except BaseException:
                if db.in_transaction:
                    db.execute('ROLLBACK')
                raise
            db.execute('COMMIT')

    def add_missing_columns(self, table, columns):
        """#2137: add the ``(name, definition)`` columns an older store's ``table`` lacks.

        A module that keeps its own table migrates it when it is built, often in a process other than the one
        that opened the store first.  The check reads without a lock; a missing column is added under
        ``schema_transaction``, which checks again, so two openers never race the same ``ALTER``.
        """
        def missing(db):
            have = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
            return [(name, definition) for name, definition in columns if name not in have]
        with self.db() as db:
            if not missing(db):
                return
        with self.schema_transaction() as db:
            for name, definition in missing(db):
                db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')

    @contextmanager
    def read_checkpoint_writer(self, work_id, epoch, *, terminal=False):
        """Bind indirect writers to the run, never to the latest epoch in the store."""
        previous = _READ_CHECKPOINT_WRITER.set((self, work_id, epoch, terminal))
        try:
            yield
        finally:
            _READ_CHECKPOINT_WRITER.reset(previous)

    def read_checkpoint_writer_bound(self, work_id=None):
        fence = _READ_CHECKPOINT_WRITER.get()
        return fence is not None and fence[0] is self and (work_id is None or fence[1] == work_id)

    def require_read_checkpoint_writer(self, db, *, terminal=False):
        """Admit this publication under the bound epoch while holding its write lock.

        A caller that supplies an open transaction must already hold the write lock.
        """
        fence = _READ_CHECKPOINT_WRITER.get()
        if fence is None or fence[0] is not self:
            return
        _, work_id, epoch, tail = fence
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        if not self.read_checkpoint_can_settle(work_id, epoch() if callable(epoch) else epoch,
                                               db=db, terminal=terminal or tail):
            from .agent_runtime import LedgerSuperseded
            raise LedgerSuperseded('superseded read checkpoint writer')

    def _adopt_wal(self):
        """#1526: WAL, so a reader never blocks the writer nor the writer a reader (https://sqlite.org/wal.html).

        Persistent in the file once set.  Switching needs the file to itself for a moment; when another
        connection holds it, the store keeps its current mode and the next open tries again.
        """
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            mode = conn.execute('PRAGMA journal_mode=WAL').fetchone()[0]
            if str(mode).lower() != 'wal':
                LOG.warning('store journal mode stays %s; WAL not adopted', mode)
        except sqlite3.OperationalError as exc:
            LOG.warning('store journal mode unchanged (%s)', type(exc).__name__)
        finally:
            conn.close()

    @staticmethod
    def _holder():
        """#1526: the code that held a long store connection, as file:line function (no SQL or data)."""
        frames = [frame for frame in traceback.extract_stack()[:-3]
                  if not frame.filename.endswith(('quickstart_store.py', 'contextlib.py'))]
        return ' < '.join(f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in reversed(frames[-3:]))

    def _connect(self, **options):
        conn = sqlite3.connect(self.path, timeout=10, factory=_StoreConnection, **options)
        conn.row_factory = sqlite3.Row
        conn.create_function(
            'unicode_search_key', 1,
            lambda value: unicodedata.normalize('NFKC', str(value or '')).casefold(),
            deterministic=True,
        )
        return conn

    @contextmanager
    def reading(self):
        """#1729: one read connection for the ``config()`` reads of one view, on this thread.

        A view such as the settings page reads ~150 config keys; a connection
        each parses the schema again every time.  This is the per-request
        connection pattern.  The connection is autocommit, so it holds no read
        transaction between statements: each read sees the latest committed
        value and no writer waits on it.  Writes keep their own connections.
        """
        if getattr(self._reads, 'conn', None) is not None:
            yield
            return
        conn = self._connect(isolation_level=None)
        self._reads.conn = conn
        try:
            yield
        finally:
            self._reads.conn = None
            conn.close()

    @contextmanager
    def db(self):
        started = time.monotonic()
        conn = self._connect()
        try:
            with conn:
                yield conn
        except sqlite3.OperationalError as exc:
            if 'locked' in str(exc):self.count_locked()
            raise
        finally:
            wrote = conn.total_changes > 0
            conn.close()
            held = time.monotonic() - started
            if held >= HOLD_WARN_SECONDS:
                # #1526: name the holder of a long connection, which a busy timeout elsewhere only shows as its victims.
                LOG.warning('store connection held %.1fs wrote=%s by %s', held, wrote, self._holder())

    #: #970 D8: ``database is locked`` errors this process met, the evidence for adopting WAL.
    locked_errors = 0
    _locked_count_lock = threading.Lock()

    def count_locked(self):
        with self._locked_count_lock:
            QuickStore.locked_errors += 1
            count = QuickStore.locked_errors
        LOG.warning('store busy: database is locked count=%s', count)

    @staticmethod
    def write_private(path, content):
        tmp = path.with_name(path.name+'.tmp-'+secrets.token_hex(6))
        fd = os.open(tmp, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'w') as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            if tmp.exists(): tmp.unlink()

    def claimed(self):
        with self.db() as db:
            return db.execute('SELECT 1 FROM auth').fetchone() is not None

    def claim(self, code, password, local_access=False):
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise ValueError('사용할 비밀번호를 12~256자로 입력하세요.')
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM auth').fetchone():
                raise ValueError('이미 초기 설정이 완료되었습니다. 로그인하세요.')
            if not self.bootstrap.exists() or not hmac.compare_digest(str(code), self.bootstrap.read_text()):
                raise ValueError('초기 설정 링크가 올바르지 않습니다. 실행한 터미널에서 다시 여세요.')
            salt = secrets.token_hex(16)
            digest = hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt),n=16384,r=8,p=1).hex()
            db.execute('INSERT INTO auth VALUES (1,?,?)',(salt,digest))
            db.execute('INSERT INTO config VALUES (?,?)',('local_access',json.dumps(local_access)))
        self.bootstrap.unlink(missing_ok=True)

    def login(self, password):
        if not isinstance(password,str) or len(password)>256: return None
        with self.db() as db:
            row = db.execute('SELECT * FROM auth').fetchone()
            if not row: return None
            digest = hashlib.scrypt(password.encode(),salt=bytes.fromhex(row['salt']),n=16384,r=8,p=1).hex()
            if not hmac.compare_digest(digest,row['password']): return None
            token = secrets.token_urlsafe(32)
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            db.execute('INSERT INTO sessions VALUES (?,?)',(hashlib.sha256(token.encode()).hexdigest(),time.time()+86400))
            return token

    def local_session(self):
        token=secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE expires<?',(time.time(),))
            db.execute('INSERT INTO sessions VALUES (?,?)',(hashlib.sha256(token.encode()).hexdigest(),time.time()+86400))
        return token

    def session(self, token):
        with self.db() as db:
            return db.execute('SELECT 1 FROM sessions WHERE token=? AND expires>?',(hashlib.sha256(token.encode()).hexdigest(),time.time())).fetchone() is not None

    def logout(self, token):
        with self.db() as db:
            db.execute('DELETE FROM sessions WHERE token=?',(hashlib.sha256(token.encode()).hexdigest(),))

    def config(self, key, default=None, *, db=None):
        if db is None:
            shared = getattr(getattr(self, '_reads', None), 'conn', None)
            if shared is not None:
                return self.config(key, default, db=shared)
            with self.db() as connection:
                return self.config(key, default, db=connection)
        row = db.execute('SELECT value FROM config WHERE key=?',(key,)).fetchone()
        return json.loads(row['value']) if row else default

    def put(self, key, value, *, db=None):
        if db is None:
            with self.db() as connection:
                return self.put(key, value, db=connection)
        self.require_read_checkpoint_writer(db)
        db.execute('INSERT INTO config VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,json.dumps(value)))

    def append_config_list(self, key, item, limit, *, db=None):
        """Append one item to a list-valued config row, keeping the last ``limit``.

        One immediate transaction, so two processes sharing the store (the
        service and an MCP bridge, #605 R9) cannot lose each other's rows.
        """
        if db is None:
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                return self.append_config_list(key, item, limit, db=db)
        try:
            rows = self.config(key, [], db=db)
        except (TypeError, ValueError):
            rows = []
        rows = rows if isinstance(rows, list) else []
        self.put(key, [*rows, item][-limit:], db=db)

    def secret(self, key, value=None, create=None):
        if value is not None and create is not None:raise ValueError('secret value and factory are mutually exclusive')
        with self.secret_lock:
            lock_fd=os.open(self.secret_lock_path,os.O_RDWR|os.O_CREAT,0o600)
            try:
                fcntl.flock(lock_fd,fcntl.LOCK_EX)
                values=json.loads(self.secret_path.read_text()) if self.secret_path.exists() else {}
                if value is not None:
                    if values.get(key)!=value:self._retire_locked(values,values.get(key),key)
                    values[key]=value
                    self.write_private(self.secret_path,json.dumps(values))
                elif create is not None and not values.get(key):
                    values[key]=create()
                    self.write_private(self.secret_path,json.dumps(values))
                return values.get(key,'')
            finally:
                fcntl.flock(lock_fd,fcntl.LOCK_UN)
                os.close(lock_fd)

    def remove_secret(self, key):
        """Delete one secret slot entirely; True when it existed (#678 retired providers)."""
        with self.secret_lock:
            lock_fd=os.open(self.secret_lock_path,os.O_RDWR|os.O_CREAT,0o600)
            try:
                fcntl.flock(lock_fd,fcntl.LOCK_EX)
                values=json.loads(self.secret_path.read_text()) if self.secret_path.exists() else {}
                if key not in values:return False
                self._retire_locked(values,values.pop(key),key)
                self.write_private(self.secret_path,json.dumps(values))
                return True
            finally:
                fcntl.flock(lock_fd,fcntl.LOCK_UN)
                os.close(lock_fd)

    #: #221 (Codex review): a replaced or removed secret leaves only a keyed digest of its value and its
    #: length, never the value, so recall can still keep an old message that holds it away from a model.
    #: Kept in its own owner-only file next to the secrets, so the secrets file itself is unchanged.

    @property
    def retired_secrets_path(self):
        return self.secret_path.with_name('retired-secret-marks.json')

    def _read_retired(self):
        """The retirement ledger, None when none was ever written; raises when it exists but cannot be read
        (Codex review on #259: an unreadable ledger must withhold model-bound text, not pass as empty)."""
        try:
            text=self.retired_secrets_path.read_text()
        except FileNotFoundError:
            return None
        ledger=json.loads(text)
        if (not isinstance(ledger,dict) or not isinstance(ledger.get('key'),str) or not isinstance(ledger.get('marks'),list)
                or any(not isinstance(mark,list) or len(mark)!=3 for mark in ledger['marks'])):
            raise ValueError('the retired-secret ledger is unreadable')
        bytes.fromhex(ledger['key'])
        return ledger

    @staticmethod
    def _redacted_secret_key(key):
        """Whether the redaction knows values under ``key`` (``stored_secret_values``): only those are retired.

        Rotating tokens (OAuth, run state) are not owner-typed and are not tracked (Codex review on #259).
        """
        from .current_context import is_redacted_secret_key
        return is_redacted_secret_key(key)

    def _retire_locked(self, values, old, key=None):
        """Record one retired secret value as ``[length, hmac]`` (caller holds the secrets lock)."""
        if self._redacted_secret_key(key):self._retire_values_locked([old])

    #: Characters of a retired value whose digest locates candidate spans (every retired value is longer).
    RETIRED_PREFIX_CHARS=8

    #: #778 (Codex P1 on #787): the ledger's digests that only a run state retired, the one origin a
    #: later ``plain`` declaration may release.  A value any other secret also retired is never in it.
    STATE_MARKS='state_marks'

    def _retire_values_locked(self, olds, origin=None):
        """Record each retired value as ``[length, digest, prefix digest]`` (caller holds the secrets lock).

        The prefix digest lets a scan locate candidates with one HMAC per position, however many values
        and lengths are retired (Codex review on #259); the full digest confirms a match.  ``origin``
        ``'state'`` (#778) records a run state's value as releasable unless another origin retired it too.
        """
        olds=[old for old in olds or () if isinstance(old,str) and len(old)>=self.RETIRED_PREFIX_CHARS]
        if not olds:return
        olds=[*olds,*(form for old in olds for form in self.json_escaped_forms(old))]
        ledger=self._read_retired() or {'key':secrets.token_hex(32),'marks':[]}
        key=bytes.fromhex(ledger['key'])
        marks=[item for item in ledger.get('marks') or () if isinstance(item,list) and len(item)==3]
        state=set(ledger.get(self.STATE_MARKS) or ())
        for old in olds:
            mark=[len(old),hmac.digest(key,old.encode(),'sha256').hex(),
                  hmac.digest(key,old[:self.RETIRED_PREFIX_CHARS].encode(),'sha256').hex()]
            known=any(item[1]==mark[1] for item in marks)
            if origin!='state':state.discard(mark[1])
            elif not known:state.add(mark[1])
            marks=[item for item in marks if item[1]!=mark[1]]+[mark]
        # Kept for as long as a message can be recalled (Codex review on #259): never evicted.
        ledger['marks']=marks
        if state:ledger[self.STATE_MARKS]=sorted(state)
        else:ledger.pop(self.STATE_MARKS,None)
        self.write_private(self.retired_secrets_path,json.dumps(ledger))

    @classmethod
    def _retired_spans(cls, text, ledger, keep=None):
        """``[(start, end)]`` of non-overlapping retired values in ``text``, longest first at each position.

        A match ``keep`` calls public (#1926) is no match: another retired value inside it is still found."""
        if not ledger or not ledger.get('marks'):return []
        key=bytes.fromhex(ledger['key'])
        by_prefix={}
        for length,digest,prefix in ledger['marks']:by_prefix.setdefault(prefix,[]).append((int(length),digest))
        for candidates in by_prefix.values():candidates.sort(reverse=True)
        spans,start,width=[],0,cls.RETIRED_PREFIX_CHARS
        while start<=len(text)-width:
            candidates=by_prefix.get(hmac.digest(key,text[start:start+width].encode(),'sha256').hex())
            matched=next((length for length,digest in candidates or ()
                          if start+length<=len(text)
                          and hmac.digest(key,text[start:start+length].encode(),'sha256').hex()==digest
                          and not (keep is not None and keep(text[start:start+length]))),None)
            if matched:
                spans.append((start,start+matched));start+=matched
            else:
                start+=1
        return spans

    def _release_values_locked(self, values):
        """Drop the run-state retirement marks of ``values`` (caller holds the secrets lock; #778).

        Only for text a writer declared not secret (a run state's ``plain`` values), and only marks
        that a run state alone retired (Codex P1 on #787): a credential's mark, or one recorded
        before origins were kept, stays.  A value still stored stays redacted by the stored-value pass.
        """
        values=[value for value in values or () if isinstance(value,str) and len(value)>=self.RETIRED_PREFIX_CHARS]
        ledger=self._read_retired() if values else None
        if not ledger or not ledger.get('marks'):return
        key=bytes.fromhex(ledger['key'])
        forms=[*values,*(form for value in values for form in self.json_escaped_forms(value))]
        state=set(ledger.get(self.STATE_MARKS) or ())
        digests={hmac.digest(key,form.encode(),'sha256').hex() for form in forms}&state
        marks=[item for item in ledger['marks'] if item[1] not in digests]
        if len(marks)==len(ledger['marks']):return
        ledger['marks']=marks
        if state-digests:ledger[self.STATE_MARKS]=sorted(state-digests)
        else:ledger.pop(self.STATE_MARKS,None)
        self.write_private(self.retired_secrets_path,json.dumps(ledger))

    def swap_secret(self, key, value, retire, release=(), origin=None):
        """Replace (or with ``value`` None remove) one secret, retiring ``retire(old)``'s plaintexts first,
        all under the cross-process secrets lock (Codex review on #259: concurrent writers cannot slip a
        value past retirement).  ``retire`` raising leaves the secret unchanged.  ``release`` (#778):
        values the new secret declares not secret, whose run-state retirement marks are dropped under the
        same lock; ``origin`` is the retired values' origin (``'state'`` for a run state)."""
        with self.secret_lock:
            lock_fd=os.open(self.secret_lock_path,os.O_RDWR|os.O_CREAT,0o600)
            try:
                fcntl.flock(lock_fd,fcntl.LOCK_EX)
                values=json.loads(self.secret_path.read_text()) if self.secret_path.exists() else {}
                old=values.get(key)
                if old:self._retire_values_locked(retire(old),origin)
                self._release_values_locked(release)
                if value is None:
                    if key not in values:return False
                    values.pop(key)
                else:
                    values[key]=value
                self.write_private(self.secret_path,json.dumps(values))
                return True
            finally:
                fcntl.flock(lock_fd,fcntl.LOCK_UN)
                os.close(lock_fd)

    def retire_secret_values(self, olds, origin=None):
        """Record retired plaintext values another layer decrypted (encrypted API credentials; a run state's with
        ``origin`` ``'state'``)."""
        with self.secret_lock:
            lock_fd=os.open(self.secret_lock_path,os.O_RDWR|os.O_CREAT,0o600)
            try:
                fcntl.flock(lock_fd,fcntl.LOCK_EX)
                self._retire_values_locked(olds,origin)
            finally:
                fcntl.flock(lock_fd,fcntl.LOCK_UN)
                os.close(lock_fd)

    def retired_secret_ledger(self):
        """The retired-secret digests (or None), for redacting spans of values no longer stored (#258)."""
        with self.secret_lock:
            return self._read_retired()

    def secret_redaction_material(self):
        """``(values, ledger)`` for a secret-free export (#258): every value the runtime redaction knows -
        decrypted API credentials and cloud credentials included - and the retired digests.  Raises
        when a value cannot be read, so an export fails closed rather than keep a secret."""
        from .current_context import stored_secret_values
        values=set(stored_secret_values(self))
        values=sorted(values|{form for value in values for form in self.json_escaped_forms(value)},key=len,reverse=True)
        with self.secret_lock:
            ledger=self._read_retired()
        return values,ledger

    @staticmethod
    def json_escaped_forms(value):
        """How ``value`` reads inside a JSON string when it differs from ``value`` (#271): ``"``, ``\\`` and
        control characters are escaped, and non-ASCII text too under ``ensure_ascii``."""
        return {form for form in (json.dumps(value)[1:-1],json.dumps(value,ensure_ascii=False)[1:-1]) if form!=value}

    @classmethod
    def redact_secret_spans(cls, text, values, ledger, keep=None):
        """``text`` with every current value and every span matching a retired digest replaced by ``[redacted]``.

        ``keep(span)`` (#1926): whether a matched span is known public text, left as it is."""
        text=str(text or '')
        for value in values:text=text.replace(value,'[redacted]')
        out,last=[],0
        for start,end in cls._retired_spans(text,ledger,keep):
            out.append(text[last:start]+'[redacted]');last=end
        return ''.join(out)+text[last:]

    def holds_retired_secret(self, text):
        """Whether ``text`` contains any retired secret value, by its keyed digest (#221)."""
        with self.secret_lock:
            ledger=self._read_retired()
        return bool(self._retired_spans(str(text or ''),ledger))

    def secret_items(self, prefix):
        """Host-only snapshot for namespaced secret redaction, never a model tool."""
        if not isinstance(prefix, str) or not prefix:
            raise ValueError('a secret namespace is required')
        with self.secret_lock:
            # write_private publishes by atomic replace; readers see a complete
            # old or new file even when another process is writing.
            values=json.loads(self.secret_path.read_text()) if self.secret_path.exists() else {}
            return {key: value for key, value in values.items() if key.startswith(prefix)}

    def enqueue(self, message, request_key, channel='web', chat_id=None, workspace_id=None, db=None, owner_typed=False,
                owner_words=False):
        if not isinstance(message,str) or not message.strip() or len(message)>12000:
            raise ValueError('메시지는 1~12,000자로 입력하세요.')
        if not isinstance(request_key,str) or not 1<=len(request_key)<=160:
            raise ValueError('요청 식별자가 필요합니다.')
        if db is None:
            with self.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.enqueue(message,request_key,channel,chat_id,workspace_id,conn,owner_typed,owner_words)
        if workspace_id is not None and not self.workspace(workspace_id, db=db):
            raise ValueError(msg('quickstart_service.workspace_missing'))
        old=db.execute('SELECT * FROM jobs WHERE request_key=?',(request_key,)).fetchone()
        if old:
            if old['message']!=message or old['channel']!=channel or old['chat_id']!=chat_id or old['workspace_id']!=workspace_id:
                raise ValueError('같은 요청 식별자를 다른 메시지에 사용할 수 없습니다.')
            return old['id']
        if db.execute(f"SELECT count(*) FROM jobs WHERE status IN {ws.sql_in(ws.ACTIVE)}").fetchone()[0]>=100:
            raise ValueError('대기 중인 작업이 많습니다. 잠시 후 다시 시도하세요.')
        task_id=str(uuid.uuid4())
        db.execute('INSERT INTO jobs(id,request_key,message,channel,chat_id,status,response,error,delivery,provider,model,created,workspace_id,owner_typed,owner_words) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(task_id,request_key,message,channel,chat_id,'queued',None,None,'none',None,None,time.time(),workspace_id,1 if owner_typed is True else None,1 if owner_typed is True and owner_words is True else None))
        return task_id

    def add_steer(self, job_id, source_job_id, content, db=None):
        """Hand a queued owner message to the running Work it steers (#999).

        Only while ``job_id`` is still running and ``source_job_id`` is still
        queued behind it; otherwise nothing changes and the message runs as its
        own Work.  Returns True when the steer was recorded.
        """
        if db is None:
            with self.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.add_steer(job_id,source_job_id,content,db=conn)
        running=db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(job_id,)).fetchone()
        queued=db.execute("SELECT 1 FROM jobs WHERE id=? AND status='queued'",(source_job_id,)).fetchone()
        if not running or not queued or not isinstance(content,str) or not content.strip():return False
        from .condition_checks import clear_line_plans
        from .entrusted_lines import READ_EVENT
        from .preparations import preparation_lineage, preparation_of
        created = db.execute('INSERT OR IGNORE INTO work_steers(source_job_id,job_id,content,created) VALUES (?,?,?,?)',
                             (source_job_id,job_id,content,time.time())).rowcount
        source = db.execute('SELECT owner_typed,owner_words,channel FROM jobs WHERE id=?', (source_job_id,)).fetchone()
        if created and owner_words_work(dict(source)):
            target = db.execute('SELECT request_key FROM jobs WHERE id=?', (job_id,)).fetchone()
            row = preparation_lineage(db, preparation_of(target['request_key']))
            if row:
                clear_line_plans(self, db, row['line_id'])
            else:
                # An owner Work can be steered too. Reuse its explicit line read when
                # it identifies one line; a Work comparing several still has to ask.
                lines = db.execute("SELECT DISTINCT json_extract(detail,'$.evidence.line_id') AS line_id "
                                   "FROM tool_events WHERE job_id=? AND tool=? AND "
                                   "json_extract(detail,'$.evidence.held')=1 LIMIT 2", (job_id, READ_EVENT)).fetchall()
                if len(lines)==1:
                    clear_line_plans(self, db, lines[0]['line_id'])
        self.link_work_relation(source_job_id,job_id,'steer',db=db)
        return True

    #: #2322: how much of the message the owner replied to goes with theirs.
    REPLIED_TO_CHARS=800

    def replied_message(self, job_id, db=None):
        """#2322: the text of the assistant's message the owner's message ``job_id`` replied to, or None.

        Found by the message id the reply names, among this chat's replies and sent notices.  A forgotten one is None.
        """
        if db is None:
            with self.db() as conn:return self.replied_message(job_id,db=conn)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='telegram_turns'").fetchone():return None
        turn=db.execute('SELECT chat_id,reply_to_message_id AS target FROM telegram_turns WHERE job_id=?',(job_id,)).fetchone()
        if not turn or turn['target'] is None:return None
        # Another pairing of this bot may have used the same message id, so the conversation must match too.
        found=db.execute('SELECT t.job_id FROM telegram_turns t JOIN jobs j ON j.id=t.job_id JOIN jobs o ON o.id=? '
                         'WHERE t.chat_id=? AND t.reply_message_id=? AND j.channel=o.channel ORDER BY t.created DESC LIMIT 1',
                         (job_id,turn['chat_id'],turn['target'])).fetchone()
        if not found:
            notice=db.execute("SELECT n.id,n.job_id,n.kind FROM telegram_notifications n JOIN jobs o ON o.id=? WHERE n.surface='telegram' "
                              "AND n.chat_id=? AND n.message_id=? AND o.channel='telegram:'||n.generation ORDER BY n.created DESC LIMIT 1",
                              (job_id,turn['chat_id'],turn['target'])).fetchone()
            if not notice:return None
            # #2328: a notice is its own text.  A scheduled run's result is not kept twice: its notice is that reply.
            sent=db.execute(f'SELECT content,id IN ({FORGOTTEN_MESSAGE_IDS}) AS forgotten FROM messages WHERE notification_id=?',
                            (notice['id'],)).fetchone()
            if sent:return None if sent['forgotten'] else self.shown_excerpt(sent['content'])
            from .preparations import NOTIFY_KIND
            if notice['kind']!=NOTIFY_KIND:return None
            found=notice
        reply=self.last_reply(found['job_id'],db=db)
        return self.shown_excerpt(reply['content']) if reply else None

    @classmethod
    def shown_excerpt(cls, text):
        text=str(text or '').strip()
        return (text if len(text)<=cls.REPLIED_TO_CHARS else text[:cls.REPLIED_TO_CHARS-1]+'…') or None

    def _steers_with_replied(self, rows, db):
        """The steers as a worker reads them: each with the message it replied to.  Never what the owner is held to have said."""
        from .agent_runtime import replied_to_note
        out=[]
        for row in rows:
            shown=self.replied_message(row['source_job_id'],db=db)
            out.append(row['content']+('\n'+replied_to_note(shown) if shown else ''))
        return out

    def claim_steers(self, job_id, *, ledger=None):
        """The owner messages for running Work ``job_id`` not yet handed to its worker, marked handed (#999)."""
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # Check in the claim transaction: recovery may have fenced this
            # worker since its last tool result, even if the Work is running again.
            if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(job_id,)).fetchone():return []
            if ledger is not None and ledger.lapse(db=db) in ('superseded','unavailable'):return []
            rows=db.execute('SELECT source_job_id,content FROM work_steers WHERE job_id=? AND delivered_at IS NULL ORDER BY created',
                            (job_id,)).fetchall()
            if rows:
                db.execute('UPDATE work_steers SET delivered_at=? WHERE job_id=? AND delivered_at IS NULL',(time.time(),job_id))
            return self._steers_with_replied(rows,db)

    #: Seconds under which a call cannot be a worker's answer to words it was just handed (a model turn takes longer).
    NEWER_WORDS_TURN_SECONDS=0.25

    def newer_owner_messages(self, job_id, db=None, *, at=None, relayed=True, at_dispatch=False, planned_at=None):
        """The rows (``id``, ``message``) of what the owner typed that Work ``job_id`` has not read, oldest first.

        The one answer to that question (#2200): the pre-change hold and the payment dispatch check ask it of a
        running Work, the later-words check asks it of something the Work prepared ``at`` a time.  They are the
        owner's own words in any conversation, typed since the Work was set going, not withdrawn and not forgotten.
        Read are the steers it was handed and the words its attempt was handed (``claim_newer_owner_messages``);
        without ``relayed`` the latter are not, for an item another writer than that worker may have prepared.

        For a running Work, a steer still on its way is not listed: it reaches the worker as a steer (#999).
        ``at_dispatch``, where an approval is spent or a payment is sent, it is (#2205): the call began without it.
        A scheduled run is outside every conversation (#2117), so an earlier message a Work is still handling counts
        too, since the run's own instructions may not carry its change yet, but not ``at_dispatch``.  A Work the
        owner started is newer than those, and messages of its own conversation stay with the steer judgment until
        it gave them to no Work (``'waits'``, #2205).  A peer agent's Work and a replay are never handed the owner's
        words.
        ``planned_at`` is when a call reached Still: words handed over after it are unread for that call, since the
        worker sent it without them.  An approval exempts nothing: an approved step waits once too, still approved.
        """
        if db is None:
            with self.db() as conn:
                return self.newer_owner_messages(job_id,db=conn,at=at,relayed=relayed,at_dispatch=at_dispatch,planned_at=planned_at)
        from .owner_replay import is_replay_key
        from .preparations import preparation_of
        run=db.execute('SELECT request_key,created,channel,chat_id FROM jobs WHERE id=?',(job_id,)).fetchone()
        if run is None:return []
        until=math.inf if at is None else at
        known=(until if planned_at is None else planned_at)-self.NEWER_WORDS_TURN_SECONDS
        if at_dispatch:
            steers=[dict(row) for row in db.execute('SELECT source_job_id AS id,content AS message FROM work_steers WHERE job_id=? '
                                                    'AND (delivered_at IS NULL OR delivered_at>?) ORDER BY created',(job_id,known))]
            if steers:return steers
        active,where,values=False,'',()
        if at is None:
            # A message judged to steer this very run reaches it as a steer (#999).
            where,values=' AND NOT EXISTS (SELECT 1 FROM work_steers s WHERE s.source_job_id=jobs.id AND s.job_id=?)',(job_id,)
            if preparation_of(run['request_key']) is not None:
                active=not at_dispatch
            elif is_replay_key(run['request_key']) or str(run['channel'] or '').startswith('a2a-peer:'):
                return []
            else:
                where,values=where+(" AND NOT (channel=? AND chat_id IS ? AND NOT EXISTS (SELECT 1 FROM tool_events e WHERE "
                                     "e.job_id=jobs.id AND e.tool='owner_steer' AND e.status='waits'))"),(job_id,run['channel'],run['chat_id'])
        rows=[dict(row) for row in db.execute(
            f"SELECT id,message,owner_typed,owner_words,channel FROM jobs WHERE owner_typed=1 AND id!=? "
            f"AND (created>?{f' OR status IN {ws.sql_in(ws.ACTIVE)}' if active else ''}) AND status!='cancelled' "
            f"AND NOT {forgotten_turn('user')}{where} ORDER BY created,rowid",(job_id,run['created'],*values))]
        rows=[row for row in rows if owner_words_work(row) and (row['message'] or '').strip()]
        if not rows:return []
        read={row['source_job_id'] for row in db.execute('SELECT source_job_id FROM work_steers WHERE job_id=? AND delivered_at<=?',
                                                         (job_id,until))}
        # A new attempt is a new worker: what an earlier one was handed is unread again.
        attempt=db.execute("SELECT max(id) FROM tool_events WHERE job_id=? AND tool='orchestrator' AND status='planned' AND created<=?",
                           (job_id,until)).fetchone()[0] or 0
        for event in db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='owner_steer' AND status='relayed' "
                                'AND id>? AND created<=?',(job_id,attempt,known)) if relayed else ():
            read.update(json.loads(event['detail'])['source_work_ids'])
        return [row for row in rows if row['id'] not in read]

    def claim_newer_owner_messages(self, job_id, *, ledger=None, planned_at=None):
        """``newer_owner_messages``' texts, recorded as handed to the run's worker; each reaches an attempt once.

        A call sent before the handover (``planned_at``) gets them again in its place.
        """
        # Read first, so a call with nothing waiting takes no write lock.
        if not self.newer_owner_messages(job_id,planned_at=planned_at):return []
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='running'",(job_id,)).fetchone():return []
            if ledger is not None and ledger.lapse(db=db) in ('superseded','unavailable'):return []
            found=self.newer_owner_messages(job_id,db=db,planned_at=planned_at)
            if found:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job_id,'owner_steer','relayed',json.dumps({'source_work_ids':[row['id'] for row in found]}),time.time()))
        return [row['message'] for row in found]

    def work_steer_texts(self, job_id):
        """#428: every owner message judged to steer Work ``job_id`` so far, oldest first, claimed or not."""
        with self.db() as db:
            return [row['content'] for row in db.execute('SELECT content FROM work_steers WHERE job_id=? ORDER BY created',(job_id,))]

    def steers_carried(self, job_id, at):
        """#428: every unanswered steer of Work ``job_id`` reached the attempt that started at ``at`` in its brief.

        That attempt's reply answers them, so the #308 S1 finish guard does not run them again.
        """
        with self.db() as db:
            self.require_read_checkpoint_writer(db)
            db.execute('UPDATE work_steers SET delivered_at=? WHERE job_id=? AND answered_at IS NULL',(at,job_id))

    def steer_delivered(self, source_job_id, db=None):
        """True when this queued message already reached the Work it steered (#999)."""
        if db is None:
            with self.db() as conn:return self.steer_delivered(source_job_id,db=conn)
        row=db.execute('SELECT delivered_at FROM work_steers WHERE source_job_id=?',(source_job_id,)).fetchone()
        return bool(row and row['delivered_at'] is not None)

    # #308 S1: a steer goes judged (inserted) -> claimed (``delivered_at``: handed to the worker)
    # -> answered (``answered_at``: a delivered reply was made after the claim) -> folded (its
    # queued Work settled by ``fold_delivered_steer``).  ``since`` is when the attempt whose reply
    # is delivered started: a steer claimed before it reached an attempt whose reply was dropped.
    def unanswered_steers(self, job_id, since, db=None):
        """The steers of Work ``job_id`` its last attempt (started at ``since``) did not see (#308 S1)."""
        if db is None:
            with self.db() as conn:return self.unanswered_steers(job_id,since,db=conn)
        return [row['content'] for row in db.execute(
            'SELECT content FROM work_steers WHERE job_id=? AND answered_at IS NULL AND (delivered_at IS NULL OR delivered_at<?) '
            'ORDER BY created',(job_id,since))]

    def claim_unanswered_steers(self, job_id, since, db=None):
        """Every unanswered steer of Work ``job_id``, for the continuation about to start (#308 S1).

        The ones its last attempt (started at ``since``) did not see are claimed
        again; one that attempt already had keeps its claim, so the reply it is
        answered by is either attempt's.
        """
        if db is None:
            with self.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.claim_unanswered_steers(job_id,since,db=conn)
        self.require_read_checkpoint_writer(db)
        if not self.unanswered_steers(job_id,since,db=db):return []
        db.execute('UPDATE work_steers SET delivered_at=? WHERE job_id=? AND answered_at IS NULL AND (delivered_at IS NULL OR delivered_at<?)',
                   (max(time.time(),since),job_id,since))
        return self._steers_with_replied(db.execute('SELECT source_job_id,content FROM work_steers WHERE job_id=? AND answered_at IS NULL '
                                                    'ORDER BY created',(job_id,)).fetchall(),db)

    def answer_steers(self, job_id, since, db):
        """Mark answered the steers claimed by the attempt (started at ``since``) whose reply is delivered (#308 S1)."""
        db.execute('UPDATE work_steers SET answered_at=? WHERE job_id=? AND answered_at IS NULL AND delivered_at>=?',
                   (time.time(),job_id,since))

    def release_steers(self, job_id, since, db):
        """Unclaim the unanswered steers handed over since ``since``: that attempt's reply is not delivered (#308 S1)."""
        db.execute('UPDATE work_steers SET delivered_at=NULL WHERE job_id=? AND answered_at IS NULL AND delivered_at>=?',(job_id,since))

    def work_starts(self, job_id, db=None):
        """How often Work ``job_id`` was claimed to run: each claim stores the owner's message once."""
        if db is None:
            with self.db() as conn:return self.work_starts(job_id,db=conn)
        return db.execute("SELECT count(*) FROM messages WHERE job_id=? AND role='user'",(job_id,)).fetchone()[0]

    def close_unread_steer(self, source_job_id):
        """#2221: this message runs as its own Work now, so the Work it was meant for is not handed it later too.

        Not fenced: it runs before the Work's budget epoch is bound, and it holds whichever run of the message does it.
        """
        with self.db() as db:
            db.execute('DELETE FROM work_steers WHERE source_job_id=? AND delivered_at IS NULL',(source_job_id,))

    def steer_answered(self, source_job_id):
        """True when a reply the steered Work delivered was made after its worker had this message (#308 S1)."""
        with self.db() as db:
            row=db.execute('SELECT answered_at FROM work_steers WHERE source_job_id=?',(source_job_id,)).fetchone()
        return bool(row and row['answered_at'] is not None)

    #: Stored turns joined with the outcome of the Work that produced them, so
    #: every reader can qualify unverified text (#494).  Read-time only: the
    #: stored message text and schema are unchanged.
    TRANSCRIPT_COLUMNS=('m.id,m.role,m.content,m.channel,m.created,m.workspace_id,m.job_id,j.request_key,'
                        # #1853: a delivered notice is Still's own text, not its Work's claim or reply.
                        f"CASE WHEN m.delivery_projection='{NOTICE_PROJECTION}' THEN NULL ELSE j.status END AS work_outcome,"
                        f"CASE WHEN m.delivery_projection='{NOTICE_PROJECTION}' THEN NULL ELSE j.error END AS work_error,"
                        # #997: whether the reply reached the owner's Telegram (what they saw).
                        f"CASE WHEN m.delivery_projection='{NOTICE_PROJECTION}' THEN NULL ELSE j.delivery END AS work_delivery,"
                        f"(COALESCE(m.delivery_projection,'')='{NOTICE_PROJECTION}') AS notice,"
                        # #626: the owner turn's source time, if known.
                        "CASE WHEN m.role='user' THEN j.source_at END AS source_at,"
                        "CASE WHEN m.role='user' THEN j.source_edited_at END AS source_edited_at,"
                        # #1647: when the owner turn was queued; its message row is written when the Work starts.
                        "CASE WHEN m.role='user' THEN j.created END AS work_created")

    def history(self, through=None, *, include_forgotten=False):
        """The newest transcript rows; with ``through`` (a Work id), ending at that Work's latest owner row.

        #17: a side answer may be recorded while a Work runs, so a running Work
        reads its window up to its own request rather than the transcript tail.
        #367: rows the owner forgot are left out, so no AI reader sees them;
        ``include_forgotten`` (the owner's own view) keeps them, marked ``forgotten``.
        """
        with self.db() as db:
            bound=(db.execute("SELECT MAX(id) AS id FROM messages WHERE job_id=? AND role='user'",(through,)).fetchone()['id']
                   if through is not None else None)
            # #1601: a replay of a past request is never part of the owner's conversation; its own Work reads the
            # conversation as it stood before the request it repeats (not the owner's later correction), then itself.
            source=self._replay_source_bound(db,through) if through is not None else None
            if source is not None:
                window=[f"((id<? AND COALESCE(channel,'')<>'{REPLAY_CHANNEL}') OR job_id IS ?)"]
                params=(source,through)
            else:
                window=[*(['id<=?'] if bound is not None else []),f"(COALESCE(channel,'')<>'{REPLAY_CHANNEL}' OR job_id IS ?)"]
                params=((bound,) if bound is not None else ())+(through,)
            where=[*window,*([] if include_forgotten else [f'id NOT IN ({FORGOTTEN_MESSAGE_IDS})'])]
            marked=(f', (m.id IN ({FORGOTTEN_MESSAGE_IDS})) AS forgotten' if include_forgotten else '')
            rows=qualify_transcript(db.execute(
                f'SELECT {self.TRANSCRIPT_COLUMNS}{marked} '
                f'FROM (SELECT * FROM messages WHERE {" AND ".join(where)} ORDER BY id DESC LIMIT 100) m '
                'LEFT JOIN jobs j ON j.id=m.job_id ORDER BY m.id',params))
            if include_forgotten:
                for row in rows:row['forgotten']=bool(row.get('forgotten'))
            return rows

    @staticmethod
    def _replay_source_bound(db, work_id):
        """#1601: for a replay Work, the transcript row of the request it repeats (None for any other Work)."""
        try:
            row=db.execute("SELECT r.source_work FROM jobs j JOIN owner_replay_runs r ON r.request_key=j.request_key "
                           "WHERE j.id=? AND j.channel=?",(work_id,REPLAY_CHANNEL)).fetchone()
        except sqlite3.OperationalError:   # a store from before replay
            return None
        if row is None:return None
        found=db.execute("SELECT MIN(id) AS id FROM messages WHERE job_id=? AND role='user'",(row['source_work'],)).fetchone()
        return found['id'] if found and found['id'] is not None else None

    def last_reply(self, job_id, *, with_created=False, db=None):
        """#367: a Work's last assistant transcript row an AI reader may see (``None`` when absent or forgotten)."""
        with (self.db() if db is None else nullcontext(db)) as db:
            # #407: a plan preview or an interim message the owner was shown is not the Work's reply (#1853: nor a notice).
            return db.execute(f"SELECT content{',created' if with_created else ''} FROM messages WHERE job_id=? AND role='assistant' "
                              f"AND COALESCE(delivery_projection,'') NOT IN ({','.join('?' * len(NON_REPLY_PROJECTIONS))}) "
                              f"AND id NOT IN ({FORGOTTEN_MESSAGE_IDS}) "
                              "ORDER BY id DESC LIMIT 1",(job_id,*NON_REPLY_PROJECTIONS)).fetchone()

    def record_delivered_notice(self, db, notification_id, text, channel):
        """#1853: a notice a surface delivered, as one assistant row of that surface's conversation.

        Called in the transaction that marks the send delivered, so only a confirmed send is recorded.
        The row names its notification, so a resend or retry adds nothing.  A notice that mostly repeats
        a row its Work (or the notice's own record) already has in the transcript, forgotten or not,
        adds nothing either.  Stored secrets are redacted as for any transcript row.  Returns the row id
        or None.
        """
        from .current_context import redact_known_secrets
        said = str(text or '').strip()
        if not said or not channel:
            return None
        notice = db.execute('SELECT job_id,fingerprint FROM telegram_notifications WHERE id=?',
                            (notification_id,)).fetchone()
        if notice is None:
            return None
        redacted = redact_known_secrets(self, said).strip()
        owners = [key for key in dict.fromkeys((notice['job_id'], notice['fingerprint'])) if key]
        for row in db.execute(f"SELECT content FROM messages WHERE role='assistant' "
                              f"AND job_id IN ({','.join('?' * len(owners))})", owners):
            kept = str(row['content'] or '').strip()
            if kept and any(kept in candidate and 2 * len(kept) >= len(candidate) for candidate in (said, redacted)):
                return None
        self.require_read_checkpoint_writer(db)
        cursor = db.execute('INSERT OR IGNORE INTO messages(role,content,channel,created,job_id,delivery_projection,'
                            'notification_id) VALUES (?,?,?,?,?,?,?)',
                            ('assistant', redacted, channel, time.time(), notice['job_id'], NOTICE_PROJECTION,
                             notification_id))
        return cursor.lastrowid if cursor.rowcount else None

    def shown_preview(self, job_id):
        """#407: the plan preview this Work showed the owner before its worker ran ("" when none or forgotten)."""
        with self.db() as db:
            row=db.execute(f"SELECT content FROM messages WHERE job_id=? AND role='assistant' AND delivery_projection=? "
                           f"AND id NOT IN ({FORGOTTEN_MESSAGE_IDS}) ORDER BY id LIMIT 1",(job_id,PREVIEW_PROJECTION)).fetchone()
        return row['content'] if row else ''

    def sent_updates(self, job_id):
        """#466: the interim messages this Work sent the owner so far, oldest first (forgotten ones left out)."""
        with self.db() as db:
            rows=db.execute(f"SELECT content FROM messages WHERE job_id=? AND role='assistant' AND delivery_projection=? "
                            f"AND id NOT IN ({FORGOTTEN_MESSAGE_IDS}) ORDER BY id",(job_id,UPDATE_PROJECTION)).fetchall()
        return [row['content'] for row in rows]

    def managed_owner_state(self, job_id):
        """#380: whether this Work, or a correction or retry linked to it, forgot, deleted or undid owner state.

        Read from the recorded ``forget_record`` outcomes (``evidence.action``), never from words. Such a
        Work is the owner managing what Still keeps; no lesson or fact is drawn from it.
        """
        with self.db() as db:
            works=[job_id,*(row['id'] for row in db.execute(
                "SELECT id FROM jobs WHERE related_job_id=? AND relation_kind IN ('correction','retry') AND id<>?",(job_id,job_id)))]
            rows=db.execute(f"SELECT detail FROM tool_events WHERE tool='forget_record' AND status='succeeded' "
                            f"AND job_id IN ({','.join('?'*len(works))})",works).fetchall()
        for row in rows:
            try:detail=json.loads(row['detail'] or '{}')
            except ValueError:continue
            evidence=detail.get('evidence') if isinstance(detail,dict) else None
            if isinstance(evidence,dict) and evidence.get('action') in OWNER_STATE_ACTIONS:return True
        return False

    def work_turn_forgotten(self, job_id):
        """#367: whether the owner forgot any transcript row of this Work."""
        with self.db() as db:
            return db.execute(f"SELECT 1 FROM messages WHERE job_id=? AND id IN ({FORGOTTEN_MESSAGE_IDS}) LIMIT 1",
                              (job_id,)).fetchone() is not None

    def work_request_forgotten(self, job_id):
        """#367: whether the owner forgot the request row of this Work (its ``jobs.message`` copy is then withheld too)."""
        with self.db() as db:
            return db.execute(f"SELECT 1 FROM messages WHERE job_id=? AND role='user' AND id IN ({FORGOTTEN_MESSAGE_IDS}) LIMIT 1",
                              (job_id,)).fetchone() is not None

    def projected_delivery_reply(self, job_id, projection):
        """Recover an explicitly Still-authored delivery projection."""
        with self.db() as db:
            row=db.execute("SELECT content FROM messages WHERE job_id=? AND role='assistant' AND delivery_projection=? ORDER BY id DESC LIMIT 1",
                           (job_id,projection)).fetchone()
            return row['content'] if row else None

    def blocked_delivery_reply(self, job_id):
        """Recover the owner-facing blocked-turn projection from its transcript row."""
        return self.projected_delivery_reply(job_id,'blocked-turn')

    # The newest Works the owner's Activity view lists (#1073: the home attention state reads the same window).
    JOBS_WINDOW = 40

    def jobs(self):
        # #1601: a replay of a past request is not one of the owner's Works; its record is in information use.
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM jobs WHERE substr(COALESCE(request_key,''),1,7)<>'replay:' "
                                                'ORDER BY created DESC LIMIT ?', (self.JOBS_WINDOW,))]

    def job(self, job_id):
        with self.db() as db:
            row=db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
            return dict(row) if row else None

    def fail_waiting_work(self, work_id, text, *, status='failed', waiting_status='awaiting_connection', db=None):
        """Commit a truthful terminal result only if the original Work still waits.

        The native-handoff settlement path also serves startup retirement inside
        its existing transaction; the expected waiting status pins the transition.
        """
        if db is None:
            with self.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.fail_waiting_work(work_id, text, status=status, waiting_status=waiting_status, db=conn)
        changed=db.execute("UPDATE jobs SET status=?,error=?,response=?, "
                           "delivery=CASE WHEN delivery='pending' THEN 'cancelled' ELSE delivery END "
                           "WHERE id=? AND status=?",(status,text,text,work_id,waiting_status)).rowcount==1
        if changed:
            job=db.execute('SELECT channel,workspace_id FROM jobs WHERE id=?',(work_id,)).fetchone()
            db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id) VALUES (?,?,?,?,?,?)',
                       ('assistant',text,job['channel'],time.time(),job['workspace_id'],work_id))
        return changed

    def link_work_relation(self, job_id, related_job_id, relation_kind, db=None):
        """Bind one Work to an earlier Work without copying either request.

        With ``db`` the link joins the caller's transaction (#607).
        """
        if relation_kind not in {'retry','reference','cancel','correction','steer'}:
            raise ValueError('작업 관계를 확인하세요.')
        if not isinstance(job_id,str) or not isinstance(related_job_id,str) or job_id==related_job_id:
            raise ValueError('연결할 작업을 확인하세요.')
        if db is None:
            with self.db() as conn:
                return self.link_work_relation(job_id,related_job_id,relation_kind,db=conn)
        current=db.execute('SELECT id FROM jobs WHERE id=?',(job_id,)).fetchone()
        related=db.execute('SELECT id FROM jobs WHERE id=?',(related_job_id,)).fetchone()
        if not current or not related:
            raise ValueError('연결할 작업을 찾을 수 없습니다.')
        db.execute('UPDATE jobs SET relation_kind=?,related_job_id=? WHERE id=?',
                   (relation_kind,related_job_id,job_id))
        return {'relation_kind':relation_kind,'related_job_id':related_job_id}

    def notes(self):
        with self.db() as db:
            return [dict(r) for r in db.execute('SELECT * FROM notes ORDER BY created DESC LIMIT 50')]

    @staticmethod
    def _memory_binding(value):
        if not isinstance(value,str) or not value.strip() or len(value)>200: raise ValueError('소유자 또는 작업 식별을 확인하세요.')
        return hashlib.sha256(value.encode()).hexdigest()

    @staticmethod
    def _work_binding(value):
        if isinstance(value,str) and value.startswith('workref:') and len(value)==72:
            digest=value[8:]
            if all(character in '0123456789abcdef' for character in digest):return digest
        return QuickStore._memory_binding(value)

    @staticmethod
    def _memory_value(memory_key, content):
        if not isinstance(memory_key,str) or not 2<=len(memory_key.strip())<=160: raise ValueError('기억 항목의 이름을 확인하세요.')
        if not isinstance(content,str) or not content.strip() or len(content)>4000: raise ValueError('기억할 내용을 확인하세요.')
        return memory_key.strip(),content.strip()

    @staticmethod
    def memory_digest(memory_key, content):
        memory_key,content=QuickStore._memory_value(memory_key,content)
        return hashlib.sha256(json.dumps({'memory_key':memory_key,'content':content},sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()).hexdigest()

    @staticmethod
    def _memory_row(row):
        if not row:return None
        value=dict(row)
        return {key:value[key] for key in ('id','memory_key','content','created','supersedes','state','content_digest','candidate_id',
                                           'valid_until','invalidated_by','invalidation_reason','invalidated_at','origin',
                                           'basis','evidence','evidence_message')
                if key in value and (key not in ('origin','basis','evidence','evidence_message') or value[key] is not None)}

    #: #220: at most this many earlier rows one save may end.
    MAX_INVALIDATES=3
    INVALIDATION_REASON_CHARS=200
    _VALID_UNTIL=re.compile(r'\d{4}-\d{2}-\d{2}')

    @classmethod
    def memory_end_terms(cls, invalidates=(), valid_until=None):
        """``(pairs, valid_until)`` checked (#220): ``(id, reason)`` pairs and an ISO date or None; ValueError otherwise."""
        pairs=[]
        for item in invalidates or ():
            if not (isinstance(item,(list,tuple)) and len(item)==2):raise ValueError('끝낼 기억을 확인하세요.')
            memory_id,reason=item
            reason=' '.join(str(reason or '').split())
            if not isinstance(memory_id,str) or not memory_id or not reason or len(reason)>cls.INVALIDATION_REASON_CHARS:
                raise ValueError('끝낼 기억을 확인하세요.')
            if memory_id not in {pair[0] for pair in pairs}:pairs.append((memory_id,reason))
        if len(pairs)>cls.MAX_INVALIDATES:raise ValueError('끝낼 기억이 너무 많습니다.')
        if valid_until in (None,''):return pairs,None
        try:
            if not (isinstance(valid_until,str) and cls._VALID_UNTIL.fullmatch(valid_until)):raise ValueError
            datetime.date.fromisoformat(valid_until)
        except ValueError:
            raise ValueError('기억이 끝나는 날짜를 확인하세요.') from None
        return pairs,valid_until

    def _save_memory(self, db, memory_key, content, owner_key, work_key=None, candidate_id=None,
                     preserve_correction_token=None, corrected=False, invalidates=(), valid_until=None, origin=None, source_works=None,
                     basis=None, evidence=None, evidence_message=None, retrieval_terms=None, retrieval_terms_meta=None,
                     saved_at=None):
        if basis is not None and basis not in MEMORY_BASES:
            raise ValueError('기억의 근거를 확인하세요.')
        if evidence is not None and (not isinstance(evidence, str) or len(evidence) > MEMORY_EVIDENCE_CHARS):
            raise ValueError('기억의 근거 문장을 확인하세요.')
        if evidence_message is not None and not isinstance(evidence_message, (str, int)):
            raise ValueError('기억의 근거 메시지를 확인하세요.')
        if source_works is not None:
            if not isinstance(source_works, (list, tuple)) or any(not isinstance(work, str) or not work for work in source_works):
                raise ValueError('기억 출처를 확인하세요.')
            source_works=json.dumps(list(dict.fromkeys(source_works)))
        memory_id=str(uuid.uuid4());digest=self.memory_digest(memory_key,content)
        # ``valid_until`` None keeps the replaced row's last day; '' says the fact has none.
        keep_last_day=valid_until is None
        invalidates,valid_until=self.memory_end_terms(invalidates,valid_until)
        previous=db.execute("SELECT id,valid_until FROM memories WHERE owner_key=? AND memory_key=? AND state='current' ORDER BY created DESC LIMIT 1",(owner_key,memory_key)).fetchone()
        if valid_until is None and keep_last_day and previous and previous['valid_until']:
            # #220 (Codex review): a same-key save that says nothing about the last day keeps it while it
            # still holds; an elapsed one is not carried onto a fact the owner states again.
            from .current_context import owner_today
            if str(previous['valid_until'])>=owner_today(self):valid_until=previous['valid_until']
        ended=[]
        for ended_id,reason in invalidates:
            # #220: a save may end earlier current profile rows under any key, each named by id with a reason.
            # Only this owner's current ``profile.`` rows; anything else refuses the whole save.
            row=db.execute("SELECT id,memory_key FROM memories WHERE id=? AND owner_key=? AND state='current'",(ended_id,owner_key)).fetchone()
            if not row or not str(row['memory_key']).startswith('profile.') or str(row['memory_key']).startswith('profile.working.'):
                raise ValueError('끝낼 기억을 다시 확인하세요.')
            if previous and row['id']==previous['id']:continue  # the same key is superseded below anyway
            ended.append((row,reason))
        if previous:
            # #794 phase 3: a value that was wrong is ``corrected``; one that became outdated is ``superseded``.
            db.execute("UPDATE memories SET state=? WHERE id=? AND owner_key=?",('corrected' if corrected else 'superseded',previous['id'],owner_key))
            if preserve_correction_token is None:
                db.execute("""UPDATE memory_approvals SET state='revoked',memory_key=''
                              WHERE owner_key=? AND action='correct-memory'
                                AND subject_id=? AND state='issued'""",
                           (owner_key,previous['id']))
            else:
                db.execute("""UPDATE memory_approvals SET state='revoked',memory_key=''
                              WHERE owner_key=? AND action='correct-memory'
                                AND subject_id=? AND token_hash<>? AND state='issued'""",
                           (owner_key,previous['id'],preserve_correction_token))
        # Comparing the expected and current row cannot see an absent -> present
        # -> absent sequence, so a stale token could still overwrite a later
        # owner choice. Every canonical write invalidates the other approvals
        # issued against this key.
        db.execute("""UPDATE memory_approvals SET state='revoked',memory_key=''
                      WHERE owner_key=? AND memory_key=? AND state='issued'
                        AND (? IS NULL OR token_hash<>?)""",
                   (owner_key,memory_key,preserve_correction_token,preserve_correction_token))
        now=time.time() if saved_at is None else saved_at
        for row,reason in ended:
            db.execute("""UPDATE memories SET state='superseded',invalidated_by=?,invalidation_reason=?,invalidated_at=?
                          WHERE id=? AND owner_key=?""",(memory_id,reason,now,row['id'],owner_key))
            db.execute("""UPDATE memory_approvals SET state='revoked',memory_key=''
                          WHERE owner_key=? AND memory_key=? AND state='issued'""",(owner_key,row['memory_key']))
        db.execute('INSERT INTO memories(id,memory_key,content,created,supersedes,state,owner_key,work_key,content_digest,candidate_id,valid_until,origin,source_works,basis,evidence,evidence_message,retrieval_terms,retrieval_terms_meta) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (memory_id,memory_key,content,now,previous['id'] if previous else None,'current',owner_key,work_key,digest,candidate_id,valid_until,origin,source_works,
                    basis,evidence,None if evidence_message is None else str(evidence_message),retrieval_terms,retrieval_terms_meta))
        return self._memory_row(db.execute('SELECT * FROM memories WHERE id=?',(memory_id,)).fetchone())

    #: A lesson notice's state while it waits for the Work's reply to be delivered.
    NOTICE_HELD='held'
    #: Delivery states after which a Work's reply is no longer awaited: a held notice may go out.
    DELIVERY_SETTLED=('sent','unknown','cancelled')

    def save_memory(self, memory_key, content, owner_id='local-owner', work_id=None, corrected=False,
                    invalidates=(), valid_until=None, origin=None, source_works=None, basis=None, evidence=None,
                    evidence_message=None, retrieval_terms=None, retrieval_terms_meta=None):
        """Write one current Memory row (#918 slice a); the reply that saved it says so, not a notice (#955, #962)."""
        memory_key,content=self._memory_value(memory_key,content);owner_key=self._memory_binding(owner_id)
        work_key=self._work_binding(work_id) if work_id is not None else None
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_read_checkpoint_writer(db)
            row=self._save_memory(db,memory_key,content,owner_key,work_key,corrected=corrected is True,
                                  invalidates=invalidates,valid_until=valid_until,origin=origin,source_works=source_works,
                                  basis=basis,evidence=evidence,evidence_message=evidence_message,
                                  retrieval_terms=retrieval_terms,retrieval_terms_meta=retrieval_terms_meta)
            return row

    def held_notifications(self, kind):
        return self.telegram.held_notifications(kind)

    def _outside_content_detail(self, source):
        # Browser source references follow the browser's existing retention
        # contract. Authentication query/fragment/userinfo stay in the window,
        # never in durable intake, including marks migrated from the call log.
        if source.get('category') == 'owner-browser-session' and 'url' in source:
            from .browser_session import page_reference
            source = {**source, 'url': page_reference(source['url'])}
        from .current_context import redact_known_secrets
        return redact_known_secrets(self, json.dumps(source, ensure_ascii=False, sort_keys=True))

    def mark_outside_content(self, work_id, source):
        """Host-only, monotone Work state, committed before a result reaches a worker.

        Separate from the call ledger and bounded/best-effort turn audit. The
        same SQLite store serves bridge processes and retries; no model setter.
        """
        detail = self._outside_content_detail(source)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_read_checkpoint_writer(db)
            self._insert_intake_source(db, work_id, detail, time.time())

    @staticmethod
    def _insert_intake_source(db, work_id, detail, created):
        # Caller holds the write transaction. Display text cannot be a UNIQUE
        # key: portable redaction can make distinct source paths identical.
        if not db.execute('SELECT 1 FROM work_intake_sources WHERE job_id=? AND detail=?',
                          (work_id, detail)).fetchone():
            db.execute('INSERT INTO work_intake_sources(job_id,detail,created) VALUES (?,?,?)',
                       (work_id, detail, created))

    def outside_content_sources(self, work_id):
        with self.db() as db:
            return [json.loads(row['detail']) for row in db.execute(
                'SELECT detail FROM work_intake_sources WHERE job_id=? ORDER BY id',
                (work_id,))]

    def inherit_outside_content(self, work_id, source_work_ids, operation):
        """Carry explicit host marks of recalled Works before exposing their content.

        Generic private-source labels also describe writes, so only the durable
        intake records qualify. A failed read or commit must withhold the recall.
        """
        if not work_id:return
        for source_work_id in dict.fromkeys(source_work_ids):
            if not source_work_id or source_work_id == work_id:continue
            for source in self.outside_content_sources(source_work_id):
                self.mark_outside_content(work_id, {
                    'category': source.get('category', 'outside-content'),
                    'operation': operation, 'source_work_id': source_work_id})

    def owner_fact_words(self, work_id):
        """#744: bounded authenticated owner words, newest first, never model output.

        Only this conversation through this Work; forgotten turns and assistant
        messages cannot authorize a save. At most OWNER_FACT_TURNS recent owner
        turns are normalized, including the current request. Quoted owner text
        is a documented limit.
        """
        job = self.job(work_id)
        if not job:
            return []
        with self.db() as db:
            rows = db.execute(
                f"SELECT j.message FROM jobs j WHERE {OWNER_WORDS_SQL} AND j.channel=? "
                f"AND j.chat_id IS ? AND j.workspace_id IS ? AND j.created<=? "
                f"AND NOT {forgotten_turn('user', 'j.id')} "
                "AND j.rowid<=(SELECT rowid FROM jobs WHERE id=?) "
                "ORDER BY j.created DESC,j.rowid DESC LIMIT ?",
                (job['channel'], job['chat_id'], job['workspace_id'], job['created'],
                 work_id, OWNER_FACT_TURNS)).fetchall()
        return [row['message'] for row in rows]

    def delivered_owner_steers(self, work_id):
        """#2137: the owner's typed messages that reached this running Work's worker, newest first.

        A fact typed while the Work ran is as much the owner's words as the request (#1951); forwarded or
        quoted messages, forgotten turns and messages not yet handed to the worker are left out.
        """
        with self.db() as db:
            rows = db.execute(
                f"SELECT j.message FROM work_steers s JOIN jobs j ON j.id=s.source_job_id "
                f"WHERE s.job_id=? AND s.delivered_at IS NOT NULL AND {OWNER_WORDS_SQL} "
                f"AND NOT {forgotten_turn('user', 'j.id')} ORDER BY s.created DESC LIMIT ?",
                (work_id, OWNER_FACT_TURNS)).fetchall()
        return [row['message'] for row in rows]

    def owner_stated_value(self, work_id, value):
        """Literal containment uses the same owner-only window as the paraphrase judgment."""
        from .owner_model import normalized
        value = normalized(value)
        return bool(value) and any(value in normalized(words) for words in
                                   (*self.delivered_owner_steers(work_id), *self.owner_fact_words(work_id)))

    def save_memory_candidate(self, job_id, memory_key, content, owner_id='local-owner', work_id=None, *, source=None):
        """Propose one value for the owner to confirm; a Work's newer proposal takes the place of its open one (#2199).

        A key holds one value, so two attempts of one Work that word the same key differently are one question.
        An import (no ``job_id``) keeps every value of its bundle.
        """
        memory_key,content=self._memory_value(memory_key,content)
        work_id=job_id if work_id is None else work_id
        owner_key,work_key=self._memory_binding(owner_id),self._work_binding(work_id)
        candidate_id=str(uuid.uuid4());digest=self.memory_digest(memory_key,content)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_read_checkpoint_writer(db)
            if job_id is not None:
                earlier=(owner_key,work_key,memory_key)
                db.execute("DELETE FROM memory_approvals WHERE subject_id IN (SELECT id FROM memory_candidates "
                           "WHERE owner_key=? AND work_key=? AND memory_key=? AND state='pending')",earlier)
                db.execute("UPDATE memory_candidates SET state='retracted',decided=? "
                           "WHERE owner_key=? AND work_key=? AND memory_key=? AND state='pending'",(time.time(),*earlier))
            db.execute('INSERT INTO memory_candidates(id,job_id,memory_key,content,created,state,owner_key,work_key,content_digest,source) VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (candidate_id,None,memory_key,content,time.time(),'pending',owner_key,work_key,digest,json.dumps(source) if source else None))
        return {'id':candidate_id,'memory_key':memory_key,'content':content,'content_digest':digest,'state':'pending','saved':False}

    def memory_candidate(self, candidate_id, owner_id='local-owner', work_id=None):
        if not isinstance(candidate_id,str) or not candidate_id:return None
        owner_key=self._memory_binding(owner_id)
        with self.db() as db:
            if work_id is None:
                row=db.execute('SELECT * FROM memory_candidates WHERE id=? AND owner_key=?',(candidate_id,owner_key)).fetchone()
            else:
                row=db.execute('SELECT * FROM memory_candidates WHERE id=? AND owner_key=? AND work_key=?',
                               (candidate_id,owner_key,self._work_binding(work_id))).fetchone()
        if not row:return None
        value=dict(row)
        result={key:value[key] for key in ('id','memory_key','content','created','state','content_digest','decided','resulting_memory_id')}
        result['source']=json.loads(value['source']) if value.get('source') else None
        result['work_ref']='workref:'+value['work_key']
        return result

    def memory_candidates(self, owner_id=None, work_id=None, include_decided=False, limit=50, offset=0):
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=101:raise ValueError('기억 후보 조회 범위를 확인하세요.')
        if isinstance(offset,bool) or not isinstance(offset,int) or offset<0:raise ValueError('기억 후보 조회 위치를 확인하세요.')
        clauses=[];parameters=[]
        if owner_id is not None:clauses.append('owner_key=?');parameters.append(self._memory_binding(owner_id))
        if work_id is not None:clauses.append('work_key=?');parameters.append(self._work_binding(work_id))
        if not include_decided:clauses.append("state='pending'")
        where=(' WHERE '+' AND '.join(clauses)) if clauses else ''
        with self.db() as db:
            rows=db.execute('SELECT id,job_id,memory_key,content,created,state,content_digest,decided,resulting_memory_id,work_key,source FROM memory_candidates'+where+' ORDER BY created DESC,id DESC LIMIT ? OFFSET ?',(*parameters,limit,offset))
            results=[]
            for row in rows:
                value=dict(row);value['source']=json.loads(value['source']) if value.get('source') else None;value['work_ref']='workref:'+value.pop('work_key');results.append(value)
            return results

    def current_memory(self, memory_key, owner_id='local-owner'):
        """The current Memory row under ``memory_key`` (the one an approval's expected-current check names), or None (#818)."""
        with self.db() as db:
            row=db.execute("SELECT * FROM memories WHERE owner_key=? AND memory_key=? AND state='current' ORDER BY created DESC LIMIT 1",
                           (self._memory_binding(owner_id),memory_key)).fetchone()
            return self._memory_row(row) if row else None

    def memory(self, memory_id, owner_id='local-owner', current_only=True):
        if not isinstance(memory_id,str) or not memory_id:return None
        query='SELECT * FROM memories WHERE id=? AND owner_key=?'+(" AND state='current'" if current_only else '')
        with self.db() as db:
            return self._memory_row(db.execute(query,(memory_id,self._memory_binding(owner_id))).fetchone())

    def memories(self, owner_id=None, limit=50, offset=0, key_prefix=None, holding_on=None):
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=101:raise ValueError('기억 조회 범위를 확인하세요.')
        if isinstance(offset,bool) or not isinstance(offset,int) or offset<0:raise ValueError('기억 조회 위치를 확인하세요.')
        where="state='current'";parameters=[]
        if owner_id is not None:where+=" AND owner_key=?";parameters.append(self._memory_binding(owner_id))
        if key_prefix is not None:
            # #658: a key namespace (for example ``profile.``) is an ordinary
            # prefix on the existing key column, not a second table.
            if not isinstance(key_prefix,str) or not key_prefix.strip():raise ValueError('기억 조회 범위를 확인하세요.')
            escaped=key_prefix.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            where+=" AND memory_key LIKE ? ESCAPE '\\'";parameters.append(escaped+'%')
        if holding_on is not None:
            # #220: what a model may read leaves out rows past their last day, before the limit.
            where+=' AND (valid_until IS NULL OR valid_until>=?)';parameters.append(str(holding_on))
        with self.db() as db:
            return [self._memory_row(r) for r in db.execute('SELECT * FROM memories WHERE '+where+' ORDER BY created DESC,id DESC LIMIT ? OFFSET ?',(*parameters,limit,offset))]

    def comparison_legacy_kept(self, owner_id, key, at, *, db=None):
        """A legacy key-only label is kept only while its version is provable.

        Personal Space deletion leaves no key-attributed tombstone. For an
        older superseded version we cannot distinguish a retained version
        from a pointer rewired past a deleted one. Suppress that *key's* label
        with a view cut; unrelated table gaps must never affect this check.
        The audit supplies one shared connection and its deadline/display bounds.
        """
        if db is None:
            with self.db() as connection:
                return self.comparison_legacy_kept(owner_id,key,at,db=connection)
        owner=self._memory_binding(owner_id)
        return bool(db.execute("""SELECT 1 FROM memories m WHERE m.owner_key=? AND m.memory_key=?
            AND m.created<=? AND m.state='current'
            AND NOT EXISTS (SELECT 1 FROM memories f WHERE f.owner_key=m.owner_key
              AND f.memory_key=m.memory_key AND f.created<=? AND f.state IN ('forgotten','retracted'))
            LIMIT 1""",(owner,key,at,at)).fetchone())

    def comparison_memories(self, owner_id, at, limit):
        """Bounded retained Memory current at ``at``; forgetting always wins (#820).

        Successors include forgotten/retracted rows: dropping them would revive
        their predecessors. Undo cannot be reconstructed from these columns;
        the view explicitly names that historical limitation.
        """
        with self.db() as db:
            owner=self._memory_binding(owner_id)
            # Undo mutates states in place (including clearing invalidated_at).
            # When it can affect this time window, do not claim reconstruction.
            uncertain=db.execute("SELECT 1 FROM memories WHERE owner_key=? AND state='retracted' AND created<=? LIMIT 1",(owner,at)).fetchone()
            if not uncertain and db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_state_receipts'").fetchone():
                uncertain=db.execute("SELECT 1 FROM owner_state_receipts WHERE owner_key=? AND kind='memory' AND settled IS NOT NULL AND created<=? LIMIT 1",(owner,at)).fetchone()
            if db.execute('SELECT COALESCE(MAX(rowid),0)>COUNT(*) FROM memories').fetchone()[0]:
                uncertain=True
            if uncertain:
                return [dict(row, comparison='later_memory') for row in db.execute(
                    "SELECT memory_key,content FROM memories WHERE owner_key=? AND state='current' ORDER BY created DESC,id DESC LIMIT ?",
                    (owner,limit))]
            return [dict(row) for row in db.execute("""
                SELECT m.id,m.memory_key,m.content FROM memories m
                WHERE m.owner_key=? AND m.created<=?
                  AND m.state IN ('current','superseded','corrected')
                  AND (m.invalidated_at IS NULL OR m.invalidated_at>?)
                  AND NOT EXISTS (SELECT 1 FROM memories n
                    WHERE n.owner_key=m.owner_key AND n.supersedes=m.id AND n.created<=?)
                ORDER BY m.created DESC,m.id DESC LIMIT ?
                """,(self._memory_binding(owner_id),at,at,at,limit))]

    def comparison_work_writes(self, owner_id, work_id, limit):
        """Recover existing private writes, never create a comparison snapshot.

        Notes have no Work foreign key (save_note uses a content-derived id),
        so only a bounded recent window is inspected. Caller labels these as a
        later comparison, and names omitted/inherited/pending writes as a gap.
        """
        owner=self._memory_binding(owner_id);work=self._work_binding(work_id)
        with self.db() as db:
            rows=[r['content'] for r in db.execute("""SELECT content FROM memory_candidates c
                WHERE owner_key=? AND work_key=? AND state NOT IN ('forgotten','retracted')
                AND NOT (state='accepted' AND substr(memory_key,1,8)='profile.')
                AND (resulting_memory_id IS NULL OR EXISTS
                  (SELECT 1 FROM memories m WHERE m.id=c.resulting_memory_id AND m.state<>'forgotten'))
                ORDER BY created DESC LIMIT ?""",(owner,work,limit))]
            rows.extend(r['content'] for r in db.execute("""SELECT content FROM memories
                WHERE owner_key=? AND work_key=? AND state IN ('current','superseded','corrected')
                AND substr(memory_key,1,8)<>'profile.' ORDER BY created DESC LIMIT ?""",(owner,work,max(0,limit-len(rows)))))
            for row in db.execute('SELECT id,content FROM notes ORDER BY created DESC LIMIT ?', (max(0,limit-len(rows)),)):
                if row['id'] in (work_id,hashlib.sha256((work_id+str(row['content'])).encode()).hexdigest()):
                    rows.append(row['content'])
        return rows[:limit]

    def _work_digests(self, db):
        """``{sha256(work id): work id}`` for every retained Work, kept incrementally.

        Memory keeps its Work only as this digest.  Work rows are only ever
        added, so each call digests just the rows after the last one seen
        (by rowid) instead of rescanning the whole history (#794 review).
        """
        state=self.__dict__.setdefault('_work_digest_state',{'lock':threading.Lock(),'rowid':0,'index':{}})
        with state['lock']:
            for row in db.execute('SELECT rowid,id FROM jobs WHERE rowid>? ORDER BY rowid',(state['rowid'],)):
                state['index'][hashlib.sha256(str(row['id']).encode()).hexdigest()]=row['id']
                state['rowid']=row['rowid']
            return state['index']

    def memory_sources(self, memory_ids):
        """Retained source Works, with legacy anchor lookup when no sources were recorded.

        The first retained Work keeps the existing source fields. Recorded citations also
        carry ``sources`` with every retained Work in citation order. Raw request text must
        be redacted by the caller before reaching a model, as for the legacy anchor.
        """
        ids=[value for value in memory_ids if isinstance(value,str) and value][:101]
        if not ids:return {}
        with self.db() as db:
            rows=db.execute(
                f"SELECT id,work_key,source_works FROM memories WHERE id IN ({','.join('?'*len(ids))})",ids).fetchall()
            index=self._work_digests(db) if any(row['source_works'] is None and row['work_key'] for row in rows) else {}
            keyed={}
            for row in rows:
                if row['source_works'] is not None:
                    keyed[row['id']]=json.loads(row['source_works'])
                else:
                    work=index.get(row['work_key'])
                    keyed[row['id']]=[work] if work else []
            work_ids=sorted({work for values in keyed.values() for work in values})
            works={row['id']:row for row in db.execute(
                f"SELECT id,CASE WHEN {forgotten_turn('user')} THEN '' ELSE message END AS message,created,source_at,owner_typed "
                f"FROM jobs WHERE id IN ({','.join('?'*len(work_ids))})",work_ids)} if work_ids else {}
        sources={}
        for row in rows:
            found=[{'work_id':work['id'],'requested_at':work['source_at'] or work['created'],
                    'text':work['message'] or '', 'owner_typed':bool(work['owner_typed'])}
                   for work_id in keyed[row['id']] if (work:=works.get(work_id)) is not None]
            if found:
                sources[row['id']]={**found[0], **({'sources':found} if row['source_works'] is not None else {})}
        return sources

    def search_memories(self, owner_id, terms, *, limit=10, include_mode=False, key_prefix=None, holding_on=None):
        """Search current owner Memory with a rebuildable FTS index or safe LIKE fallback.

        ``terms`` are already normalized literal tokens, never raw FTS syntax.
        The returned rows are always joined back to the authoritative Memory
        table and owner/state filtered there. Internal callers may rank a whole
        bounded namespace; MemoryService still bounds the public search page.
        """
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=101:
            raise ValueError('기억 검색 범위를 확인하세요.')
        if not isinstance(terms,(list,tuple)) or not terms or any(not isinstance(t,str) or not t for t in terms):
            return {'memories': [], 'search_mode': 'fts5' if self.memory_search_available else 'bounded-like'} if include_mode else []
        prefix_clause='';prefix_parameters=[]
        if key_prefix is not None:
            if not isinstance(key_prefix,str) or not key_prefix.strip():raise ValueError('기억 조회 범위를 확인하세요.')
            escaped=key_prefix.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            prefix_clause=" AND m.memory_key LIKE ? ESCAPE '\\'"
            prefix_parameters.append(escaped+'%')
        if holding_on is not None:
            # #220: rows past their last day are left out before the limit, so they cannot crowd out a holding match.
            prefix_clause+=' AND (m.valid_until IS NULL OR m.valid_until>=?)';prefix_parameters.append(str(holding_on))
        owner_key=self._memory_binding(owner_id)
        terms=list(dict.fromkeys(terms))[:12]
        def result_rows(rows, mode):
            memories=[]
            for row in rows:
                value=self._memory_row(row)
                work_key=row['work_key']
                value['work_ref']='workref:'+work_key if work_key else None
                memories.append(value)
            return {'memories':memories,'search_mode':mode} if include_mode else memories
        with self.db() as db:
            if self.memory_search_available:
                # Each token is quoted and escaped before it enters MATCH. The
                # worker may expand synonyms in its query, but cannot inject
                # FTS operators or alter the owner/state filter.
                # #1876: a minimum prefix length, as Lucene's prefix_length: a one- or two-digit term is an
                # exact token, since its prefix matches the year, month and day of nearly every row.
                match=' OR '.join('"'+term.replace('"','""')+'"'+('' if term.isdigit() and len(term)<=2 else '*')
                                  for term in terms)
                rank = 'bm25(memories_search, 1.0, 1.0, 0.5)' if self.memory_search_version == 2 else 'bm25(memories_search)'
                try:
                    rows=db.execute('''SELECT m.* FROM memories_search
                        JOIN memories AS m ON m.rowid=memories_search.rowid
                        WHERE memories_search MATCH ? AND m.owner_key=? AND m.state='current' '''+prefix_clause+'''
                        ORDER BY '''+rank+''',m.created DESC,m.id DESC LIMIT ?''',
                        (match,owner_key,*prefix_parameters,limit))
                    return result_rows(rows, 'fts5')
                except sqlite3.OperationalError:
                    # An existing but incompatible index must not make Memory
                    # inaccessible; the bounded fallback below stays owner-scoped.
                    pass
            clauses=[];parameters=[]
            for term in terms:
                clauses.append('(memory_key LIKE ? ESCAPE \'\\\' OR content LIKE ? ESCAPE \'\\\' OR retrieval_terms LIKE ? ESCAPE \'\\\')')
                needle='%'+term.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
                parameters.extend((needle,needle,needle))
            where='('+' OR '.join(clauses)+')'
            rows=db.execute('SELECT * FROM memories AS m WHERE owner_key=? AND state=? AND '+where+prefix_clause+
                            ' ORDER BY created DESC,id DESC LIMIT ?',
                            (owner_key,'current',*parameters,*prefix_parameters,limit))
            return result_rows(rows, 'bounded-like')

    def write_retrieval_terms(self, owner_id, memory_id, *, terms, meta, expected_meta, content_digest, today):
        """Commit only to the still-current, still-holding row and exact meta read."""
        with self.db() as db:
            result = db.execute('''UPDATE memories SET retrieval_terms=?, retrieval_terms_meta=?
                WHERE id=? AND owner_key=? AND state='current' AND content_digest=?
                  AND (valid_until IS NULL OR valid_until>=?)
                  AND retrieval_terms_meta IS ?''',
                (terms, meta, memory_id, self._memory_binding(owner_id), content_digest, today, expected_meta))
            return result.rowcount == 1

    def issue_candidate_memory_approval(self, owner_id, work_id, candidate_id, content_digest,
                                        ttl=600, now=None):
        """Validate a pending candidate and insert its approval in one transaction."""
        if not isinstance(candidate_id,str) or not candidate_id:raise ValueError('승인 대상을 확인하세요.')
        if not isinstance(content_digest,str) or len(content_digest)!=64:raise ValueError('승인 내용을 확인하세요.')
        if isinstance(ttl,bool) or not isinstance(ttl,(int,float)) or not 1<=ttl<=900:raise ValueError('승인 유효 시간을 확인하세요.')
        created=time.time() if now is None else float(now);token=secrets.token_urlsafe(32)
        owner_key=self._memory_binding(owner_id);work_key=self._work_binding(work_id)
        token_hash=self._exact_memory_token_hash(token)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            candidate=db.execute(
                "SELECT memory_key,content_digest,state FROM memory_candidates WHERE id=? AND owner_key=? AND work_key=?",
                (candidate_id,owner_key,work_key),
            ).fetchone()
            if not candidate or candidate['state']!='pending' or not hmac.compare_digest(str(candidate['content_digest']),content_digest):
                raise ValueError('기억 후보를 다시 확인하세요.')
            current=db.execute(
                "SELECT id,content_digest FROM memories WHERE owner_key=? AND memory_key=? AND state='current' ORDER BY created DESC LIMIT 1",
                (owner_key,candidate['memory_key']),
            ).fetchone()
            value=(token_hash,owner_key,work_key,'accept-candidate',candidate_id,candidate['memory_key'],
                   content_digest,content_digest,created,created+ttl,'issued',None,
                   current['id'] if current else None,current['content_digest'] if current else None)
            db.execute('''INSERT INTO memory_approvals
                          (token_hash,owner_key,work_key,action,subject_id,memory_key,source_digest,
                           content_digest,created,expires,state,result_id,expected_memory_id,expected_memory_digest)
                          VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',value)
        return {'approval_token':token,'action':'accept-candidate','subject_id':candidate_id,
                'memory_key':candidate['memory_key'],'source_digest':content_digest,
                'content_digest':content_digest,'expires_at':created+ttl,'state':'issued'}

    def _exact_memory_token_hash(self, token):
        secret=self.secret('memory_exact_approval_secret',create=lambda:secrets.token_hex(32))
        return hmac.new(secret.encode(),token.encode(),hashlib.sha256).hexdigest()

    def _exact_memory_token_lookup(self, approval_token):
        """Hash an approval token before any write transaction opens.

        ``secret()`` reads the secret file under an inter-process ``flock`` and
        may fsync a first-use write.  Doing that while holding a
        ``BEGIN IMMEDIATE`` SQLite write lock would hold the database lock for
        the duration of unrelated file I/O, so every caller hashes first, as
        the issuing paths already do.
        """
        if not isinstance(approval_token,str) or not approval_token:raise ValueError('정확한 승인이 필요합니다.')
        return self._exact_memory_token_hash(approval_token)

    def _exact_approval(self, db, token_hash, owner_id, work_id, action, subject_id,
                        memory_key, source_digest, content_digest, now):
        row=db.execute('SELECT * FROM memory_approvals WHERE token_hash=?',(token_hash,)).fetchone()
        if not row:raise ValueError('정확한 승인이 필요합니다.')
        if row['state']=='revoked':
            # A revoked row no longer carries its memory key, so the full
            # binding check below cannot run.  Explaining *why* a revoked token
            # stopped working would mean comparing the caller-supplied
            # owner/work/action/subject against the stored row and reporting a
            # distinguishable error, which is an oracle telling a token holder
            # whether its guessed binding matched.  Revocation is therefore
            # reported exactly like any unusable token; the owner surface
            # re-reads current Memory state to explain what changed.
            raise ValueError('정확한 승인이 필요합니다.')
        expected=(self._memory_binding(owner_id),self._work_binding(work_id),action,subject_id,memory_key,source_digest,content_digest)
        observed=tuple(row[key] for key in ('owner_key','work_key','action','subject_id','memory_key','source_digest','content_digest'))
        if any(not hmac.compare_digest(str(left),str(right)) for left,right in zip(expected,observed)):
            raise ValueError('정확한 승인이 필요합니다.')
        if row['state']=='consumed':return row
        if row['state']!='issued' or float(row['expires'])<=now:
            if row['state']=='issued':
                db.execute("UPDATE memory_approvals SET state='expired' WHERE token_hash=?",(row['token_hash'],))
                db.commit()
            raise ValueError('승인이 만료되었습니다.')
        return row

    def accept_memory_candidate(self, owner_id, work_id, candidate_id, content_digest, approval_token, now=None):
        observed=time.time() if now is None else float(now);owner_key=self._memory_binding(owner_id);work_key=self._work_binding(work_id)
        token_hash=self._exact_memory_token_lookup(approval_token)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_read_checkpoint_writer(db)
            candidate=db.execute('SELECT * FROM memory_candidates WHERE id=? AND owner_key=? AND work_key=?',(candidate_id,owner_key,work_key)).fetchone()
            if not candidate or candidate['content_digest']!=content_digest:raise ValueError('기억 후보를 다시 확인하세요.')
            approval=self._exact_approval(db,token_hash,owner_id,work_id,'accept-candidate',candidate_id,
                                          candidate['memory_key'],candidate['content_digest'],candidate['content_digest'],observed)
            if approval['state']=='consumed':
                result=self._memory_row(db.execute('SELECT * FROM memories WHERE id=?',(approval['result_id'],)).fetchone())
                if result:return result
                raise ValueError('승인 결과를 확인할 수 없습니다.')
            if candidate['state']!='pending':raise ValueError('이미 결정된 기억 후보입니다.')
            current=db.execute(
                "SELECT id,content_digest FROM memories WHERE owner_key=? AND memory_key=? AND state='current' ORDER BY created DESC LIMIT 1",
                (owner_key,candidate['memory_key']),
            ).fetchone()
            expected_state=(approval['expected_memory_id'],approval['expected_memory_digest'])
            current_state=(current['id'],current['content_digest']) if current else (None,None)
            if expected_state!=current_state:
                db.execute("UPDATE memory_approvals SET state='revoked',memory_key='' WHERE token_hash=? AND state='issued'",
                           (approval['token_hash'],))
                db.commit()
                raise ValueError('승인 이후 현재 기억이 변경되었습니다.')
            result=self._save_memory(db,candidate['memory_key'],candidate['content'],owner_key,work_key,candidate_id,
                                     preserve_correction_token=approval['token_hash'])
            db.execute("UPDATE memory_candidates SET state='accepted',decided=?,resulting_memory_id=? WHERE id=? AND state='pending'",(observed,result['id'],candidate_id))
            db.execute("UPDATE memory_approvals SET state='consumed',result_id=? WHERE token_hash=? AND state='issued'",(result['id'],approval['token_hash']))
            db.execute("""UPDATE memory_approvals SET state='revoked',memory_key=''
                          WHERE owner_key=? AND work_key=? AND action='accept-candidate'
                            AND subject_id=? AND token_hash<>? AND state='issued'""",
                       (owner_key,work_key,candidate_id,approval['token_hash']))
            return result

    # -- browser step approvals (SEC-BROWSER-01 #656) ------------------------
    #
    # The same exact-approval row and check as Memory candidates
    # (`_exact_approval`): one token, hashed at rest, bound to this owner,
    # this Work, the action, the page URL digest (source_digest) and the
    # target element digest (subject_id), consumed once.  The token itself
    # stays in the owner's private store row the service keeps; the model
    # never receives it.
    BROWSER_STEP_ACTION='browser-step'

    def issue_browser_step_approval(self, owner_id, work_id, action, page_digest, target_digest, step_digest,
                                    ttl=600, now=None, on_issue=None):
        """Mint the one-time approval of one guarded browser step for this owner and Work."""
        return self.issue_browser_step_approvals(
            owner_id,work_id,[(action,page_digest,target_digest,step_digest)],ttl,now,
            on_issue and (lambda db,issued:on_issue(db,issued[0])))[0]

    def issue_browser_step_approvals(self, owner_id, work_id, steps, ttl=600, now=None, on_issue=None, keep=()):
        """Mint one one-time approval for each exact step the owner approved together (#2223), all or none.

        Each step is ``(action, page_digest, target_digest, step_digest)``: keyed digests (the step's
        arguments and the page state it was refused on) the service computes; no page text or typed
        value reaches a row.  ``keep``: tokens of this Work the owner approved earlier for other steps,
        unspent, which an approval for the same target does not replace.
        """
        # #1216: an authenticated API call above read is approved through the same one-time step approval;
        # #1456/#1470: so is a code run's state-changing request (``REQUEST_APPROVAL_ACTIONS``).
        if not steps:raise ValueError('승인 대상을 확인하세요.')
        for action,*digests in steps:
            if not isinstance(action,str) or not (action.startswith('browser_') or action in REQUEST_APPROVAL_ACTIONS):raise ValueError('승인 대상을 확인하세요.')
            if len(digests)!=3 or any(not isinstance(value,str) or len(value)!=64 for value in digests):raise ValueError('승인 내용을 확인하세요.')
        if isinstance(ttl,bool) or not isinstance(ttl,(int,float)) or not 1<=ttl<=900:raise ValueError('승인 유효 시간을 확인하세요.')
        created=time.time() if now is None else float(now)
        owner_key=self._memory_binding(owner_id);work_key=self._work_binding(work_id)
        issued=[]
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            # One live approval per (owner, Work, target): a fresh decision replaces an unspent one.  Steps approved
            # in this one decision may share a target (several records added at one address).
            kept=[self._exact_memory_token_lookup(token) for token in keep]
            for target_digest in {step[2] for step in steps}:
                db.execute("UPDATE memory_approvals SET state='revoked',memory_key='' WHERE owner_key=? AND work_key=? AND action=? AND subject_id=? AND state='issued' "
                           f"AND token_hash NOT IN ({','.join('?'*len(kept))})",
                           (owner_key,work_key,self.BROWSER_STEP_ACTION,target_digest,*kept))
            for action,page_digest,target_digest,step_digest in steps:
                token=secrets.token_urlsafe(32)
                issued.append({'approval_token':token,'action':action,'page_digest':page_digest,'target_digest':target_digest,
                               'step_digest':step_digest,'expires_at':created+ttl,'state':'issued'})
                db.execute('''INSERT INTO memory_approvals
                              (token_hash,owner_key,work_key,action,subject_id,memory_key,source_digest,
                               content_digest,created,expires,state,result_id)
                              VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                           (self._exact_memory_token_hash(token),owner_key,work_key,self.BROWSER_STEP_ACTION,target_digest,action,page_digest,
                            step_digest,created,created+ttl,'issued',None))
            # The owner surface may atomically bind these tokens to their exact
            # pending requests and durable queue claim. A stale surface rolls
            # back both this issue and any earlier-token revocation.
            if on_issue is not None and on_issue(db,issued) is not True:
                raise ValueError('승인 대기 중인 실행 내용이 달라졌습니다.')
        return issued

    def consume_browser_step_approval(self, owner_id, work_id, action, page_digest, target_digest, step_digest,
                                      approval_token, now=None, db=None):
        """Spend the approval of exactly this step once; any mismatch is the same refusal."""
        if db is None:
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                return self.consume_browser_step_approval(owner_id,work_id,action,page_digest,target_digest,step_digest,
                                                          approval_token,now,db)
        observed=time.time() if now is None else float(now)
        token_hash=self._exact_memory_token_lookup(approval_token)
        self.require_read_checkpoint_writer(db)
        approval=self._exact_approval(db,token_hash,owner_id,work_id,self.BROWSER_STEP_ACTION,target_digest,
                                      action,page_digest,step_digest,observed)
        if approval['state']=='consumed':raise ValueError('이미 사용한 승인입니다.')
        db.execute("UPDATE memory_approvals SET state='consumed',result_id=? WHERE token_hash=? AND state='issued'",
                   (work_id,approval['token_hash']))
        return {'consumed':True,'action':action}

    def browser_step_approval_stands(self, approval_token, db=None):
        """Whether a step approval is issued, unspent and unexpired; reads only."""
        if db is None:
            with self.db() as db:return self.browser_step_approval_stands(approval_token,db)
        try:token_hash=self._exact_memory_token_lookup(approval_token)
        except ValueError:return False
        return db.execute("SELECT 1 FROM memory_approvals WHERE token_hash=? AND state='issued' AND expires>?",
                          (token_hash,time.time())).fetchone() is not None

    def reject_memory_candidate(self, owner_id, work_id, candidate_id, content_digest, now=None):
        owner_key=self._memory_binding(owner_id);work_key=self._work_binding(work_id)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_read_checkpoint_writer(db)
            row=db.execute('SELECT * FROM memory_candidates WHERE id=? AND owner_key=? AND work_key=?',
                           (candidate_id,owner_key,work_key)).fetchone()
            if not row or not hmac.compare_digest(str(row['content_digest']),str(content_digest)):raise ValueError('기억 후보를 다시 확인하세요.')
            if row['state']=='rejected':
                return {key:row[key] for key in ('id','memory_key','content','created','state','content_digest','decided','resulting_memory_id')}
            if row['state']!='pending':raise ValueError('이미 결정된 기억 후보입니다.')
            db.execute('DELETE FROM memory_approvals WHERE owner_key=? AND work_key=? AND subject_id=?',
                       (owner_key,work_key,candidate_id))
            db.execute("UPDATE memory_candidates SET state='rejected',decided=?,memory_key='',content='' WHERE id=? AND state='pending'",(time.time() if now is None else float(now),candidate_id))
            result=db.execute('SELECT * FROM memory_candidates WHERE id=?',(candidate_id,)).fetchone()
            return {key:result[key] for key in ('id','memory_key','content','created','state','content_digest','decided','resulting_memory_id')}

    def _settle_memory_key(self, db, owner_key, memory_key, predecessor=None):
        """Make the newest live candidate under ``memory_key`` current; returns it when it became current (#220).

        Candidates: rows already current, ``predecessor`` (the undone row's own previous value), and
        rows ended by a save that has been undone (``invalidated_by`` a ``retracted`` row).  When the
        newest of them is ended by a save that still stands, nothing older comes back in front of it.
        Other history (forgotten, retracted, or older values no undo reaches) is never brought back.
        """
        rows=db.execute('''SELECT m.*,(m.state='superseded' AND ender.id IS NOT NULL AND ender.state<>'retracted') AS held
                             FROM memories m LEFT JOIN memories ender ON ender.id=m.invalidated_by
                             WHERE m.owner_key=? AND m.memory_key=? AND (m.state='current'
                               OR (m.id=? AND m.state IN ('superseded','corrected'))
                               OR (m.state='superseded' AND ender.id IS NOT NULL))
                             ORDER BY m.created DESC,m.id DESC''',(owner_key,memory_key,predecessor)).fetchall()
        if not rows:return None
        winner=rows[0]
        if winner['held']:
            # The newest value is ended by a save that still stands: nothing older comes back in front of it.
            for loser in rows[1:]:
                if loser['state']=='current':
                    db.execute("UPDATE memories SET state='superseded' WHERE id=? AND owner_key=?",(loser['id'],owner_key))
            return None
        for loser in rows[1:]:
            if loser['state']=='current':
                db.execute("UPDATE memories SET state='superseded' WHERE id=? AND owner_key=?",(loser['id'],owner_key))
        if winner['state']=='current':return None
        db.execute('''UPDATE memories SET state='current',invalidated_by=NULL,invalidation_reason=NULL,invalidated_at=NULL
                      WHERE id=? AND owner_key=?''',(winner['id'],owner_key))
        return dict(winner)

    def retract_memory(self, owner_id, memory_id, content_digest, now=None, record=None):
        """Undo one direct save (#918 slice a): retract exactly that current row, restore what it superseded.

        Bound to the owner, the row id and its content digest, so a stale undo
        never retracts a value the owner was not shown.  The row becomes
        ``retracted`` (kept as history, never current again); the row it
        superseded, if still ``superseded``, becomes current again.  Issued
        approvals against the key are revoked, as every canonical write does.
        Fails closed with ``ValueError`` when the row is not current with that
        content (already undone, superseded, corrected or deleted since).

        ``record`` (#918 review P2): ``{'job_id', 'tool', 'status', 'detail'}``
        of the Evidence event the caller promises for this undo; it is
        inserted into ``tool_events`` in the same transaction, so a retraction
        is never durable without its record (``detail`` may name the restored
        row through ``{restored_id}``).
        """
        if not isinstance(memory_id,str) or not memory_id:raise ValueError('되돌릴 기억을 확인하세요.')
        if not isinstance(content_digest,str) or len(content_digest)!=64:raise ValueError('되돌릴 내용을 확인하세요.')
        owner_key=self._memory_binding(owner_id)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_read_checkpoint_writer(db)
            row=db.execute("SELECT * FROM memories WHERE id=? AND owner_key=? AND state='current'",(memory_id,owner_key)).fetchone()
            if not row or not hmac.compare_digest(str(row['content_digest']),content_digest):raise ValueError('되돌릴 기억을 다시 확인하세요.')
            db.execute("UPDATE memories SET state='retracted',retrieval_terms=NULL,retrieval_terms_meta=? WHERE id=? AND owner_key=?",
                       (cleared_meta(row['retrieval_terms_meta'],at=time.time() if now is None else float(now)),memory_id,owner_key))
            # #220 (Codex review): each key this undo touches is settled again instead of patching links:
            # its newest live candidate becomes current - a row already current, the undone row's own
            # predecessor, or a row a now-undone save had ended.  A row ended by a save that still stands
            # is never a candidate, so undos in any order end at the right historical value.
            restored=self._settle_memory_key(db,owner_key,row['memory_key'],predecessor=row['supersedes'])
            other_keys=[r['memory_key'] for r in db.execute(
                "SELECT DISTINCT memory_key FROM memories WHERE owner_key=? AND invalidated_by=? AND memory_key<>?",
                (owner_key,memory_id,row['memory_key']))]
            ended=[winner['id'] for winner in (self._settle_memory_key(db,owner_key,key) for key in other_keys) if winner]
            if restored:restored=self._memory_row(db.execute('SELECT * FROM memories WHERE id=?',(restored['id'],)).fetchone())
            db.execute("""UPDATE memory_approvals SET state='revoked',memory_key=''
                          WHERE owner_key=? AND memory_key=? AND state='issued'""",(owner_key,row['memory_key']))
            if row['candidate_id']:
                db.execute("UPDATE memory_candidates SET state='retracted',decided=? WHERE id=? AND owner_key=? AND state='accepted'",
                           (time.time() if now is None else float(now),row['candidate_id'],owner_key))
            if record is not None:
                detail=dict(record['detail']) if isinstance(record.get('detail'),dict) else {}
                evidence=dict(detail.get('evidence') or {});evidence['restored_id']=restored['id'] if restored else None
                detail['evidence']=evidence
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (record['job_id'],record['tool'],record['status'],json.dumps(detail,ensure_ascii=False),
                            time.time() if now is None else float(now)))
        return {'retracted':True,'id':memory_id,'memory_key':row['memory_key'],'content':row['content'],
                'content_digest':row['content_digest'],'restored':restored,'restored_ended':ended}

    def ended_by(self, owner_id, memory_id):
        """The rows one save ended under other keys and that are still ended by it, oldest first (#220)."""
        with self.db() as db:
            rows=db.execute("SELECT * FROM memories WHERE owner_key=? AND invalidated_by=? AND state='superseded' ORDER BY created,id",
                            (self._memory_binding(owner_id),memory_id)).fetchall()
            return [self._memory_row(row) for row in rows]

    def owner_words(self, text, *, skip_recent=16, limit=3, reader=None):
        """Compatibility entry point; earlier exchanges replace owner-only fragments (#205)."""
        return self.search_conversation(text, skip_recent=skip_recent, limit=min(limit,3), reader=reader)

    def search_conversation(self, query='', *, work_id=None, before=None, after=None, limit=3, skip_recent=16, message_ids=None,
                            reader=None, sources='owner', order='relevance', offset=0, turn_chars=None):
        """Bounded source history, never Memory.

        ``sources`` 'owner' (the injected recall, #205/#221): owner-typed Works only, FTS5 unicode61/BM25
        prefix queries (at most 12 tokens, at most two shorter Hangul prefixes per token), at most 30 hits
        inspected, three Works returned, short turns.  Unchanged by #1754.

        ``sources`` 'all' (#1754, the owner's AI searching its log): owner-typed Works, retries of them, and
        Works Still started for a preparation (#659), each exchange labelled with its ``source``; the
        request turn of a Still-started Work is ``still-written`` (a brief Still wrote, never the owner's
        words).  A query matches substrings (``instr``, so Korean words match inside longer words; the same
        Hangul prefix variants) and ranks by how many query terms a turn holds, then recency, or by
        ``order`` 'newest'/'oldest' (the newest 10,000 matching rows are ranked; 'oldest' starts from the first);
        an empty query with ``after``/``before`` lists that window.  Case folds for ASCII only (SQLite
        ``lower``).  Dates are message times.  ``offset`` pages over Works.  Turns are clipped to
        ``turn_chars`` (marked ``truncated``; a query result shows the text around the first matched term,
        ``snippet_from``) instead of dropped; a read past the payload bound keeps the
        request turn and the newest turns (``earlier_turns_omitted``).  A substring scan over this single owner's log is milliseconds
        at its size, so no second full-text index (and no index copy of retired text) is added.

        Both: only adjacent turns of one Work per exchange; a query excludes the recent window every
        reader already sees, a window listing and ``work_id``/``message_ids`` do not.  The reading Work
        itself, document Works (#826), replay rows (#1601), forgotten rows (#367) and rows holding a
        retired secret are left out; current secrets are redacted before clipping.  Delivery is
        true/false only with a transport receipt; otherwise unknown.  With ``work_id``, return
        {outcome, exchanges}: that Work's turns (every turn for 'all'); ``message_ids`` reopens exactly
        those recorded turn ids (#921 section 4).
        """
        if sources not in ('owner','all'):raise ValueError('Invalid conversation sources')
        wide=sources=='all'
        if not isinstance(query,str) or len(query)>500:raise ValueError('Invalid conversation query')
        if work_id is not None and (not isinstance(work_id,str) or not work_id.strip()):raise ValueError('Invalid conversation work_id')
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=(CONVERSATION_LIMIT_MAX if wide else 3):
            raise ValueError('Invalid conversation limit')
        if order not in ('relevance','newest','oldest'):raise ValueError('Invalid conversation order')
        if isinstance(offset,bool) or not isinstance(offset,int) or not 0<=offset<=1000:raise ValueError('Invalid conversation offset')
        for value in (before,after):
            if value is not None and (isinstance(value,bool) or not isinstance(value,(int,float)) or not -1e12<=value<=1e12 or not math.isfinite(value)):
                raise ValueError('Conversation dates must be finite Unix timestamps')
        from .memory_service import OWNER_WORDS_LINE_CHARS
        if turn_chars is None:
            turn_chars=(CONVERSATION_WORK_TURN_CHARS if work_id is not None else CONVERSATION_TURN_CHARS) if wide else OWNER_WORDS_LINE_CHARS
        call_bytes=CONVERSATION_CALL_BYTES if wide else 2600
        listing=wide and work_id is None and message_ids is None and not query.strip()
        groups=[]
        if work_id is None and message_ids is None:
            if listing:
                if before is None and after is None:raise ValueError('Invalid conversation query')
            elif wide:
                groups=query_term_groups(query)
                if not groups:return []
            else:
                if not getattr(self,'messages_search_available',False):return []
                expression=fts_prefix_expression(query)
                if not expression:return []
        from .current_context import redact_known_secrets
        documents=set(self.config('file_workspace_document_jobs',[]) or [])
        scope=RECALL_SOURCES_SQL if wide else OWNER_WORDS_SQL
        with self.db() as db:
            columns=("m.id,m.job_id,m.role,m.content,m.created,m.delivery_projection,j.created AS work_created,j.source_at,"
                     "j.delivery,j.channel,j.owner_typed,j.owner_words,j.request_key")
            # #1601 review: a replay reads the conversation as it stood before the request it repeats.
            upto=self._replay_source_bound(db,reader) if reader is not None else None
            before_row=f"(? IS NULL OR m.id<?) AND COALESCE(m.channel,'')<>'{REPLAY_CHANNEL}'"
            cutoff=None
            if work_id is not None:
                if not db.execute(f'SELECT 1 FROM jobs j WHERE j.id=? AND {scope}',(work_id,)).fetchone():
                    return {'outcome':'not_found','exchanges':[]}
                if work_id in documents:return {'outcome':'document_work','exchanges':[]}
                roles="('user','assistant')" if wide else "('user')"
                turns_of=db.execute(f"SELECT m.id, m.id IN ({FORGOTTEN_MESSAGE_IDS}) AS forgotten "
                                    f"FROM messages m WHERE m.job_id=? AND m.role IN {roles} ORDER BY m.id",(work_id,)).fetchall()
                if not turns_of:return {'outcome':'not_found','exchanges':[]}
                if all(row['forgotten'] for row in turns_of):return {'outcome':'forgotten','exchanges':[]}
                matched_id=next(row['id'] for row in turns_of if not row['forgotten'])
                if upto is not None and matched_id>=upto:return {'outcome':'not_found','exchanges':[]}
                hits=db.execute(f'SELECT {columns} FROM messages m JOIN jobs j ON j.id=m.job_id WHERE m.id=?',(matched_id,)).fetchall()
            elif message_ids is not None:
                ids=[v for v in message_ids[:CONVERSATION_REOPEN_IDS] if isinstance(v,int) and not isinstance(v,bool)]
                if not ids:return []
                hits=db.execute(f"SELECT {columns} FROM messages m JOIN jobs j ON j.id=m.job_id WHERE m.id IN ({','.join('?' for _ in ids)}) AND {scope} AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) AND {before_row} ORDER BY m.id",(*ids,upto,upto)).fetchall()
            else:
                if not listing:
                    # The recent window every reader already sees (#367: without forgotten rows).
                    newest=db.execute(f'SELECT id FROM messages WHERE id NOT IN ({FORGOTTEN_MESSAGE_IDS}) ORDER BY id DESC LIMIT 1 OFFSET ?',(max(0,int(skip_recent)-1),)).fetchone()
                    if newest is None:return []
                    cutoff=newest['id']
                if wide:
                    when="(? IS NULL OR m.created<?) AND (? IS NULL OR m.created>=?)"
                    matches=' OR '.join('instr(lower(m.content),?)>0' for group in groups for _ in group)
                    variants=[variant for group in groups for variant in group]
                    direction='ASC' if order=='oldest' else 'DESC'
                    hits=db.execute(f"""SELECT {columns} FROM messages m JOIN jobs j ON j.id=m.job_id
                        WHERE m.role IN ('user','assistant') AND {scope} AND (? IS NULL OR m.id<?) AND m.job_id<>?
                        AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) AND {before_row} AND {when}
                        {('AND ('+matches+')') if matches else ''} ORDER BY m.id {direction} LIMIT ?""",
                        (cutoff,cutoff,reader or '',upto,upto,before,before,after,after,*variants,CONVERSATION_SCAN_ROWS)).fetchall()
                    if groups and order=='relevance':
                        def score(row):
                            text=(row['content'] or '').lower()
                            return sum(any(variant in text for variant in group) for group in groups)
                        hits=sorted(hits,key=lambda row:(-score(row),-row['id']))
                else:
                    hits=db.execute(f"""SELECT {columns} FROM messages_search
                        JOIN messages m ON m.id=messages_search.rowid JOIN jobs j ON j.id=m.job_id
                        WHERE messages_search MATCH ? AND m.role IN ('user','assistant') AND {OWNER_WORDS_SQL} AND m.id<?
                        AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) AND {before_row}
                        AND (? IS NULL OR COALESCE(j.source_at,j.created)<?)
                        AND (? IS NULL OR COALESCE(j.source_at,j.created)>=?)
                        ORDER BY bm25(messages_search),m.id LIMIT 30""",
                        (expression,cutoff,upto,upto,before,before,after,after)).fetchall()
            result=[];seen=set();used=0;skipped=0;lineage={}
            for hit in hits:
                if hit['job_id'] in seen or hit['job_id'] in documents:continue
                seen.add(hit['job_id'])
                if work_id is not None:
                    if wide:
                        rows=db.execute(f"SELECT {columns} FROM messages m JOIN jobs j ON j.id=m.job_id WHERE m.job_id=? AND m.role IN ('user','assistant') AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) AND {before_row} ORDER BY m.id",(hit['job_id'],upto,upto)).fetchall()
                    else:
                        rows=db.execute(f"SELECT {columns} FROM messages m JOIN jobs j ON j.id=m.job_id WHERE m.job_id=? AND m.role IN ('user','assistant') AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) AND {before_row} ORDER BY ABS(m.id-?),m.id LIMIT 3",(hit['job_id'],upto,upto,hit['id'])).fetchall()
                elif message_ids is not None:
                    rows=db.execute(f"SELECT {columns} FROM messages m JOIN jobs j ON j.id=m.job_id WHERE m.job_id=? AND m.id IN ({','.join('?' for _ in ids)}) AND m.role IN ('user','assistant') AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) AND {before_row} ORDER BY m.id",(hit['job_id'],*ids,upto,upto)).fetchall()
                else:
                    rows=db.execute(f"SELECT {columns} FROM messages m JOIN jobs j ON j.id=m.job_id WHERE m.job_id=? AND (? IS NULL OR m.id<?) AND m.role IN ('user','assistant') AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) AND {before_row} ORDER BY ABS(m.id-?),m.id LIMIT 3",(hit['job_id'],cutoff,cutoff,upto,upto,hit['id'])).fetchall()
                rows=sorted(rows,key=lambda row:row['id'])
                if not rows:continue
                # The injected recall keeps dropping an oversized turn (#205); a log read clips it (#1754).
                if not wide and any(len(row['content'] or '')>16000 for row in rows):continue
                # Preserve the existing retired-secret exclusion; redact current
                # secrets before clipping, so partial credentials cannot escape.
                if any(self.holds_retired_secret(row['content'] or '') for row in rows):continue
                if offset and skipped<offset:
                    skipped+=1;continue
                source='still_started' if (row_value(hit,'request_key') or '').startswith(STILL_STARTED_PREFIX) else 'owner_request'
                turns=[];owner_contents=set()
                for row in rows:
                    # Continuations repeat the request for history(through=work).
                    # In recall only, retain its earliest selected row, before
                    # redaction/clipping can make distinct owner words look alike.
                    if row['role']=='user':
                        if row['content'] in owner_contents:continue
                        owner_contents.add(row['content'])
                    full=' '.join(redact_known_secrets(self,row['content'] or '').split())
                    # #1754: a log read tells a preview projection from a delivered reply; the injected recall is unchanged.
                    projection=row_value(row,'delivery_projection') if wide and row['role']=='assistant' else None
                    turn={'id':row['id'],'work_id':row['job_id'],'role':row['role'],
                          'created':row['work_created'] if row['role']=='user' else row['created'],
                          'source_at':row['source_at'] if row['role']=='user' else None,
                          'delivered':(None if projection else True if row['delivery']=='sent' else False if row['delivery'] in ('pending','cancelled','failed') else None) if row['role']=='assistant' else None,
                          'delivery':(projection or row['delivery']) if row['role']=='assistant' else None,
                          'kind':'model-stated' if row['role']=='assistant' else 'still-written' if source=='still_started' else 'owner-stated',
                          'content':full[:turn_chars]}
                    if len(full)>turn_chars:
                        turn.update(truncated=True,chars=len(full))
                        if groups and work_id is None:
                            # #1754: a search result shows the text around the first matched term (a snippet);
                            # reading the Work by ``work_id`` gives the whole turn.
                            folded=full.lower()
                            at=min((folded.find(variant) for group in groups for variant in group if variant in folded),default=-1)
                            if at>turn_chars//4:
                                start=min(at-turn_chars//4,len(full)-turn_chars)
                                turn.update(content='…'+full[start:start+turn_chars],snippet_from=start)
                    turns.append(turn)
                omitted=0
                if wide and len(json.dumps(turns,ensure_ascii=False).encode())>call_bytes:
                    # #1754: keep the first turn (the request) and the newest turns, so the latest state of a
                    # long Work is what is read; the earlier turns left out are counted.
                    kept=[];size=len(json.dumps(turns[0],ensure_ascii=False).encode())
                    for turn in reversed(turns[1:]):
                        size+=len(json.dumps(turn,ensure_ascii=False).encode())
                        if size>call_bytes:break
                        kept.append(turn)
                    omitted=len(turns)-1-len(kept)
                    turns=[turns[0],*reversed(kept)]
                exchange={'matched_id':hit['id'],'work_id':hit['job_id'],'turns':turns}
                if wide:
                    exchange['source']=source
                    if source=='still_started':
                        if hit['job_id'] not in lineage:
                            from .preparations import preparation_lineage, preparation_of
                            prep=preparation_of(row_value(hit,'request_key'))
                            found=preparation_lineage(db,prep) if prep else None
                            lineage[hit['job_id']]=(dict(found).get('created_from') if found is not None else None)
                        if lineage[hit['job_id']]:exchange['started_from']=str(lineage[hit['job_id']])[:80]
                    if omitted:exchange['earlier_turns_omitted']=omitted
                size=len(json.dumps(exchange,ensure_ascii=False).encode())
                if used+size>call_bytes and (result or not wide):break
                result.append(exchange);used+=size
                if len(result)>=limit:break
        return {'outcome':'found' if result else 'not_found','exchanges':result} if work_id is not None else result

    def find_messages(self, query, *, limit=20, include_documents=False, receiving_work_id=None):
        """#367: transcript rows the owner may ask to forget, newest first, as ``message:<id>`` refs.

        Unlike ``search_conversation`` (recall), this includes the recent window and every
        Work, since the owner's AI picks what to forget; already forgotten rows are left out.
        Excerpts are short and redacted; the AI chooses the rows, code judges nothing.  Rows of
        file-workspace document Works are left out unless ``include_documents`` (the reader may see
        connected documents), as ``search_conversation`` and the document boundary do.
        """
        if not isinstance(query,str) or not query.strip() or len(query)>500:raise ValueError('Invalid conversation query')
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=20:raise ValueError('Invalid conversation limit')
        expression=fts_prefix_expression(query)
        if not expression or not getattr(self,'messages_search_available',False):return []
        from .current_context import redact_known_secrets
        documents=[] if include_documents else [value for value in (self.config('file_workspace_document_jobs',[]) or [])
                                                  if isinstance(value,str)]
        withheld=f"AND COALESCE(m.job_id,'') NOT IN ({','.join('?'*len(documents))}) " if documents else ''
        with self.db() as db:
            rows=db.execute(f"""SELECT m.id,m.job_id,m.role,m.content,m.created FROM messages_search JOIN messages m ON m.id=messages_search.rowid
                WHERE messages_search MATCH ? AND m.role IN ('user','assistant') AND m.content<>''
                AND COALESCE(m.channel,'')<>'{REPLAY_CHANNEL}'
                AND m.id NOT IN ({FORGOTTEN_MESSAGE_IDS}) {withheld}ORDER BY m.id DESC LIMIT ?""",(expression,*documents,limit)).fetchall()
        # A row holding a retired secret is left out, as ``search_conversation`` does; current secrets are
        # redacted before clipping.
        rows=[row for row in rows if not self.holds_retired_secret(row['content'] or '')]
        result=[{'ref':f"message:{row['id']}",'role':'owner' if row['role']=='user' else 'assistant','created':row['created'],
                 'excerpt':' '.join(redact_known_secrets(self,row['content'] or '').split())[:160]}
                for row in rows]
        self.inherit_outside_content(receiving_work_id, (row['job_id'] for row in rows), 'forget_record.find')
        return result

    def work_memories(self, owner_id, work_id, limit=101):
        """The current Memory rows one Work wrote, oldest first (#918: what its notice shows).

        #425: what a dream wrote under the Work (``origin`` 'dream') is not the Work's own save and is never
        in its notice: the look back is quiet, and 내 기록 lists it.
        """
        if isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=101:raise ValueError('기억 조회 범위를 확인하세요.')
        with self.db() as db:
            rows=db.execute("SELECT * FROM memories WHERE owner_key=? AND work_key=? AND state='current' "
                            "AND origin IS NOT 'dream' ORDER BY created,id LIMIT ?",
                            (self._memory_binding(owner_id),self._work_binding(work_id),limit)).fetchall()
            return [self._memory_row(row) for row in rows]

    def _delete_memory_chain(self, owner_key, memory_id):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.require_read_checkpoint_writer(db)
            current=db.execute("SELECT id,supersedes,memory_key FROM memories WHERE id=? AND owner_key=? AND state='current'",(memory_id,owner_key)).fetchone()
            if not current:return {'deleted':False,'id':memory_id,'kind':'memory','deleted_memory_count':0,'deleted_candidate_count':0,'deleted_approval_count':0,'retained_private_copies':'unknown_outside_store','external_archives_affected':False}
            memory_ids=[];cursor=current
            while cursor:
                memory_ids.append(cursor['id'])
                cursor=(db.execute('SELECT id,supersedes FROM memories WHERE id=? AND owner_key=?',(cursor['supersedes'],owner_key)).fetchone()
                        if cursor['supersedes'] else None)
            marks=','.join('?' for _ in memory_ids)
            candidates=[row['id'] for row in db.execute(
                f'SELECT id FROM memory_candidates WHERE owner_key=? AND state=\'accepted\' AND resulting_memory_id IN ({marks})',
                (owner_key,*memory_ids))]
            approval_subjects=memory_ids+candidates
            approval_deleted=0
            if approval_subjects:
                approval_marks=','.join('?' for _ in approval_subjects)
                approval_deleted=db.execute(
                    f'DELETE FROM memory_approvals WHERE owner_key=? AND (subject_id IN ({approval_marks}) OR result_id IN ({approval_marks}))',
                    (owner_key,*approval_subjects,*approval_subjects)).rowcount
            # An approval issued against this key must not survive the delete
            # and re-apply once the key is absent again.
            approval_deleted+=db.execute(
                "DELETE FROM memory_approvals WHERE owner_key=? AND memory_key=? AND state='issued'",
                (owner_key,current['memory_key'])).rowcount
            candidate_deleted=0
            if candidates:
                candidate_marks=','.join('?' for _ in candidates)
                candidate_deleted=db.execute(f'DELETE FROM memory_candidates WHERE owner_key=? AND id IN ({candidate_marks})',(owner_key,*candidates)).rowcount
            memory_deleted=db.execute(f'DELETE FROM memories WHERE owner_key=? AND id IN ({marks})',(owner_key,*memory_ids)).rowcount
        return {'deleted':bool(memory_deleted),'id':memory_id,'kind':'memory','deleted_memory_count':memory_deleted,
                'deleted_candidate_count':candidate_deleted,'deleted_approval_count':approval_deleted,
                'retained_private_copies':'unknown_outside_store','external_archives_affected':False}

    def personal_space(self, *, evidence=True):
        """The owner's kept items; ``evidence`` False leaves out the count over every tool event (#2367)."""
        now=time.time()
        with self.db() as db:
            db.execute('DELETE FROM context_events WHERE expires_at<=?',(now,))
            memories=[dict(r) for r in db.execute('SELECT id,content,created FROM notes ORDER BY created DESC LIMIT 50')]
            memories.extend(dict(r) for r in db.execute("SELECT id,content,created,origin FROM memories WHERE state='current' ORDER BY created DESC LIMIT 50"))
            for memory in memories:
                if memory.get('origin') is None:memory.pop('origin',None)
            memories=sorted(memories,key=lambda row:row.get('created',0),reverse=True)[:50]
            results=[dict(r) for r in db.execute('SELECT id,workspace_id,job_id,content,created FROM workspace_results ORDER BY created DESC LIMIT 50')]
            context=[dict(r) for r in db.execute('SELECT id,captured_at,source_kind,expires_at,sharing_state,source_app,source_domain FROM context_events ORDER BY captured_at DESC LIMIT 100')]
            counted={'evidence':[dict(r) for r in db.execute("SELECT tool,status,COUNT(*) AS count FROM tool_events WHERE tool!='model' GROUP BY tool,status ORDER BY tool,status")]} if evidence else {}
            candidates=[dict(r) for r in db.execute("SELECT id,job_id,memory_key,content,created,state FROM memory_candidates WHERE state='pending' ORDER BY created DESC LIMIT 50")]
        return {'memories':memories,'memory_count':len(memories),'memory_candidates':candidates,'memory_candidate_count':len(candidates),'results':results,'result_count':len(results),'context':context,'context_count':len(context),**counted}

    def personal_records(self, query='', record_filter='all', limit=100, offset=0):
        if not isinstance(query,str) or len(query)>160:
            raise ValueError('기록 검색어를 확인하세요.')
        if record_filter not in ('all','saved','note','memory','temporary','artifact'):
            raise ValueError('기록 유형을 확인하세요.')
        if (isinstance(limit,bool) or not isinstance(limit,int) or not 1<=limit<=100 or
                isinstance(offset,bool) or not isinstance(offset,int) or not 0<=offset<=2_147_483_647):
            raise ValueError('기록 페이지 범위를 확인하세요.')
        now=time.time()
        union='''
            SELECT id,'note' AS type,'메모' AS label,'' AS memory_key,content,created,
                   NULL AS expires_at,'' AS sharing_state,'' AS source_kind,'' AS source_app,
                   '' AS workspace_id,'' AS job_id,'memories' AS deleteKind,NULL AS origin FROM notes
            UNION ALL
            SELECT id,'memory','기억',memory_key,content,created,NULL,'','','','','','memories',origin
              FROM memories WHERE state='current'
            UNION ALL
            SELECT id,'temporary','임시 자료','',source_kind||' · '||source_app||' · '||sharing_state,
                   captured_at,expires_at,sharing_state,source_kind,source_app,'','','',NULL
              FROM context_events WHERE expires_at>?
            UNION ALL
            SELECT id,'artifact','저장된 결과','',content,created,NULL,'','','',workspace_id,job_id,'results',NULL
              FROM workspace_results
        '''
        escaped=unicodedata.normalize('NFKC',query).casefold().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
        needle=f'%{escaped}%'
        where='''
            WHERE (?='all' OR (?='saved' AND type IN ('note','memory')) OR type=?)
              AND (?='' OR unicode_search_key(coalesce(memory_key,'')||' '||content||' '||source_kind||' '||source_app)
                   LIKE ? ESCAPE '\\')
        '''
        params=(now,record_filter,record_filter,record_filter,query,needle)
        with self.db() as db:
            db.execute('DELETE FROM context_events WHERE expires_at<=?',(now,))
            rows=[dict(row) for row in db.execute(
                f'SELECT * FROM ({union}) {where} ORDER BY created DESC,id DESC LIMIT ? OFFSET ?',
                (*params,limit,offset),
            )]
            match_count=db.execute(f'SELECT COUNT(*) FROM ({union}) {where}',params).fetchone()[0]
            counts={
                'note':db.execute('SELECT COUNT(*) FROM notes').fetchone()[0],
                'memory':db.execute("SELECT COUNT(*) FROM memories WHERE state='current'").fetchone()[0],
                'temporary':db.execute('SELECT COUNT(*) FROM context_events WHERE expires_at>?',(now,)).fetchone()[0],
                'artifact':db.execute('SELECT COUNT(*) FROM workspace_results').fetchone()[0],
            }
        for row in rows:
            if row['origin'] is None:row.pop('origin')
        return {'items':rows,'counts':counts,'match_count':match_count,'offset':offset,'limit':limit,
                'has_more':offset+len(rows)<match_count}

    def delete_personal_space_item(self, kind, item_id):
        if kind not in ('memories','memory_candidates','results') or not isinstance(item_id,str) or not item_id:
            raise ValueError('삭제할 Personal Space 항목을 확인하세요.')
        if kind=='memories':
            with self.db() as db: memory=db.execute("SELECT owner_key FROM memories WHERE id=? AND state='current'",(item_id,)).fetchone()
            if memory:
                result=self._delete_memory_chain(memory['owner_key'],item_id)
                return {**result,'kind':'memories'}
        with self.db() as db:
            workspace_id=None
            if kind=='results':
                row=db.execute('SELECT workspace_id FROM workspace_results WHERE id=?',(item_id,)).fetchone()
                workspace_id=row['workspace_id'] if row else None
                deleted=db.execute('DELETE FROM workspace_results WHERE id=?',(item_id,)).rowcount
                if deleted:db.execute('UPDATE workspaces SET updated=? WHERE id=?',(time.time(),workspace_id))
            elif kind=='memory_candidates':
                db.execute('BEGIN IMMEDIATE')
                candidate=db.execute("SELECT owner_key FROM memory_candidates WHERE id=? AND state IN ('pending','rejected')",(item_id,)).fetchone()
                deleted_approvals=(db.execute('DELETE FROM memory_approvals WHERE owner_key=? AND subject_id=?',(candidate['owner_key'],item_id)).rowcount
                                   if candidate else 0)
                deleted=(db.execute("DELETE FROM memory_candidates WHERE id=? AND owner_key=? AND state IN ('pending','rejected')",(item_id,candidate['owner_key'])).rowcount
                         if candidate else 0)
            else:
                # A current memory is already routed through the approval-aware
                # chain above, so only a superseded row, or a note sharing the
                # Personal Space 'memories' bucket, can reach this path. Keep
                # the owner predicate, remove approvals bound to the row, and
                # splice the row out of the supersession chain: leaving a
                # dangling 'supersedes' pointer would stop a later chain delete
                # early and orphan the remaining ancestors while reporting an
                # untruthful deleted_memory_count.
                db.execute('BEGIN IMMEDIATE')
                superseded=db.execute("SELECT owner_key,supersedes FROM memories WHERE id=? AND state IN ('superseded','corrected')",(item_id,)).fetchone()
                if superseded:
                    owner_key=superseded['owner_key']
                    deleted_approvals=db.execute('DELETE FROM memory_approvals WHERE owner_key=? AND (subject_id=? OR result_id=?)',
                                                 (owner_key,item_id,item_id)).rowcount
                    db.execute('UPDATE memories SET supersedes=? WHERE supersedes=? AND owner_key=?',
                               (superseded['supersedes'],item_id,owner_key))
                    # Mirror _delete_memory_chain: the accepted candidate holds a
                    # plaintext copy of the same value, so it must not outlive it.
                    deleted_candidates=db.execute("DELETE FROM memory_candidates WHERE owner_key=? AND state='accepted' AND resulting_memory_id=?",
                                                  (owner_key,item_id)).rowcount
                    memory_deleted=db.execute('DELETE FROM memories WHERE id=? AND owner_key=?',(item_id,owner_key)).rowcount
                else:
                    memory_deleted=deleted_candidates=0
                deleted=memory_deleted or db.execute('DELETE FROM notes WHERE id=?',(item_id,)).rowcount
        result={'deleted':bool(deleted),'id':item_id,'kind':kind,'workspace_id':workspace_id}
        if kind=='memory_candidates':
            result.update(deleted_approval_count=deleted_approvals,
                          retained_private_copies='unknown_outside_store',external_archives_affected=False)
        elif kind=='memories' and memory_deleted:
            result.update(deleted_memory_count=memory_deleted,deleted_candidate_count=deleted_candidates,
                          deleted_approval_count=deleted_approvals,
                          retained_private_copies='unknown_outside_store',external_archives_affected=False)
        return result

    def workspaces(self, include_archived=False):
        query='SELECT * FROM workspaces'+('' if include_archived else " WHERE status='active'")+' ORDER BY updated DESC LIMIT 100'
        with self.db() as db:return [dict(row) for row in db.execute(query)]

    def workspace(self, workspace_id, db=None):
        if not isinstance(workspace_id,str) or not workspace_id:return None
        if db is None:
            with self.db() as conn:return self.workspace(workspace_id, conn)
        row=db.execute('SELECT * FROM workspaces WHERE id=?',(workspace_id,)).fetchone()
        return dict(row) if row else None

    def attach_telegram_photo(self, job_id, file_id, db=None):
        return self.telegram.attach_telegram_photo(job_id, file_id, db)

    def mark_telegram_photo_attached(self, job_id, db=None):
        """Persist that the owner's request had an image before any worker can start or crash."""
        if db is None:
            with self.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.mark_telegram_photo_attached(job_id,conn)
        row=db.execute('SELECT record FROM turn_provenance WHERE job_id=?',(job_id,)).fetchone()
        try:record=json.loads(row['record']) if row else {}
        except (TypeError,ValueError):record={}
        if not isinstance(record,dict):record={}
        record['telegram_photo_attached']=True
        db.execute('INSERT INTO turn_provenance VALUES (?,?,?) ON CONFLICT(job_id) DO UPDATE SET record=excluded.record,created=excluded.created',
                   (job_id,json.dumps(record,ensure_ascii=False),time.time()))

    def telegram_photo_file_id(self, job_id):
        return self.telegram.telegram_photo_file_id(job_id)

    def telegram_photo_file_ids(self, job_id):
        return self.telegram.telegram_photo_file_ids(job_id)

    def remove_telegram_photo(self, job_id):
        return self.telegram.remove_telegram_photo(job_id)

    def transfer_telegram_photo(self, source_job_id, target_job_id, db=None):
        return self.telegram.transfer_telegram_photo(source_job_id, target_job_id, db)

    def create_workspace(self, title, purpose=''):
        if not isinstance(title,str) or not 1<=len(title.strip())<=120:raise ValueError('작업공간 이름은 1~120자로 입력하세요.')
        if not isinstance(purpose,str) or len(purpose)>1000:raise ValueError('작업공간 설명을 확인하세요.')
        now=time.time();workspace_id=str(uuid.uuid4())
        with self.db() as db:
            db.execute('INSERT INTO workspaces VALUES (?,?,?,?,?,?)',(workspace_id,title.strip(),purpose.strip(),'active',now,now))
        return self.workspace(workspace_id)

    def update_workspace(self, workspace_id, title=None, purpose=None, archive=None):
        current=self.workspace(workspace_id)
        if not current:raise ValueError(msg('quickstart_service.workspace_missing'))
        next_title=current['title'] if title is None else title
        next_purpose=current['purpose'] if purpose is None else purpose
        next_status=current['status'] if archive is None else ('archived' if archive else 'active')
        if not isinstance(next_title,str) or not 1<=len(next_title.strip())<=120:raise ValueError('작업공간 이름은 1~120자로 입력하세요.')
        if not isinstance(next_purpose,str) or len(next_purpose)>1000:raise ValueError('작업공간 설명을 확인하세요.')
        with self.db() as db:db.execute('UPDATE workspaces SET title=?,purpose=?,status=?,updated=? WHERE id=?',(next_title.strip(),next_purpose.strip(),next_status,time.time(),workspace_id))
        return self.workspace(workspace_id)

    def save_workspace_result(self, workspace_id, job_id):
        workspace=self.workspace(workspace_id)
        if not workspace:raise ValueError(msg('quickstart_service.workspace_missing'))
        with self.db() as db:
            job=db.execute(f"SELECT * FROM jobs WHERE id=? AND status IN {ws.sql_in(ws.DELIVERED_RESULT)}",(job_id,)).fetchone()
            if not job:raise ValueError('저장할 완료 결과를 찾을 수 없습니다.')
            detail=db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool!='model' AND status='succeeded' ORDER BY id DESC LIMIT 8",(job_id,)).fetchall()
            evidence=json.dumps([row['detail'][:500] for row in detail],ensure_ascii=False)
            inserted=db.execute('INSERT INTO workspace_results VALUES (?,?,?,?,?,?) ON CONFLICT(workspace_id,job_id) DO NOTHING',(str(uuid.uuid4()),workspace_id,job_id,job['response'] or '',evidence,time.time())).rowcount
            if not inserted:raise ValueError('이미 프로젝트에 저장된 완료 결과입니다.')
            db.execute('UPDATE workspaces SET updated=? WHERE id=?',(time.time(),workspace_id))
        return self.workspace_detail(workspace_id)

    def workspace_detail(self, workspace_id):
        workspace=self.workspace(workspace_id)
        if not workspace:return None
        with self.db() as db:
            # A saved partial result keeps its Work outcome, like the transcript.
            workspace['results']=[{key:row[key] for key in ('id','job_id','content','created')}|{'qualifier':turn_qualifier(row['work_outcome'],row['work_error'])}
                                  for row in db.execute('SELECT r.id,r.job_id,r.content,r.created,j.status AS work_outcome,j.error AS work_error FROM workspace_results r LEFT JOIN jobs j ON j.id=r.job_id WHERE r.workspace_id=? ORDER BY r.created DESC LIMIT 30',(workspace_id,))]
            workspace['result_count']=db.execute('SELECT COUNT(*) FROM workspace_results WHERE workspace_id=?',(workspace_id,)).fetchone()[0]
            workspace['saved_job_ids']=[row['job_id'] for row in db.execute('SELECT job_id FROM workspace_results WHERE workspace_id=? AND job_id IN (SELECT id FROM jobs ORDER BY created DESC LIMIT 40)',(workspace_id,))]
            # #367: the owner's own project view keeps forgotten rows, marked.
            workspace['messages']=qualify_transcript(db.execute(f'SELECT {self.TRANSCRIPT_COLUMNS}, (m.id IN ({FORGOTTEN_MESSAGE_IDS})) AS forgotten FROM messages m LEFT JOIN jobs j ON j.id=m.job_id WHERE m.workspace_id=? ORDER BY m.id DESC LIMIT 100',(workspace_id,)))[::-1]
            for row in workspace['messages']:row['forgotten']=bool(row.get('forgotten'))
        return workspace

    def attach_context(self, job_id, event_ids, assistant_id, db=None):
        if (not isinstance(job_id,str) or not isinstance(event_ids,list) or not event_ids
                or len(event_ids)>20 or any(not isinstance(item,str) or not item for item in event_ids)
                or not isinstance(assistant_id,str) or not assistant_id):
            raise ValueError('연결할 컨텍스트를 확인하세요.')
        encoded=json.dumps(event_ids)
        if db is None:
            with self.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.attach_context(job_id,event_ids,assistant_id,conn)
        db.execute('INSERT INTO context_job_attachments VALUES (?,?,?,?,?) ON CONFLICT(job_id) DO NOTHING',
                   (job_id,encoded,assistant_id,0,time.time()))

    def create_telegram_context_choice(self, job_id, event_id, chat_id, generation):
        return self.telegram.create_telegram_context_choice(job_id, event_id, chat_id, generation)

    def save_telegram_context_choice_message(self, tokens, message_id):
        return self.telegram.save_telegram_context_choice_message(tokens, message_id)

    def telegram_context_choice(self, token):
        return self.telegram.telegram_context_choice(token)

    def telegram_context_choice_for_job(self, job_id):
        return self.telegram.telegram_context_choice_for_job(job_id)

    def select_telegram_context_choice(self, token):
        return self.telegram.select_telegram_context_choice(token)

    def context_attachment(self, job_id):
        with self.db() as db:
            row=db.execute('SELECT * FROM context_job_attachments WHERE job_id=?',(job_id,)).fetchone()
        if not row:return None
        item=dict(row)
        try:item['event_ids']=json.loads(item['event_ids'])
        except (TypeError,ValueError):return None
        return item

    def approve_context_attachment(self, job_id):
        with self.db() as db:
            db.execute('UPDATE context_job_attachments SET approved=1 WHERE job_id=?',(job_id,))

    def worker_attempt_events(self, limit):
        """#473: newest terminal CLI attempts with their start and preceding plan, one bounded read."""
        with self.db() as db:
            return [dict(row) for row in db.execute("""
                WITH terminal AS (
                    SELECT id,job_id,detail,created FROM tool_events
                    WHERE tool='subscription_engine' AND status IN ('succeeded','failed')
                    ORDER BY id DESC LIMIT ?
                )
                SELECT t.detail,t.created,s.detail AS start_detail,s.created AS started,
                       p.detail AS plan_detail
                FROM terminal t
                LEFT JOIN tool_events s ON s.id=(
                    SELECT MAX(id) FROM tool_events WHERE job_id=t.job_id
                    AND tool='subscription_engine' AND id<t.id
                ) AND s.status='running'
                LEFT JOIN tool_events p ON p.id=(
                    SELECT MAX(id) FROM tool_events WHERE job_id=t.job_id
                    AND tool='orchestrator' AND status='planned' AND id<s.id
                )
                ORDER BY t.id DESC
                """, (limit,))]

    def recent_tool_events(self):
        with self.db() as db:
            rows=[dict(r) for r in db.execute("SELECT id,job_id,tool,status,detail,created FROM tool_events WHERE tool!='model' ORDER BY id DESC LIMIT 30")]
        events=[]
        for row in rows:
            try:trace=json.loads(row.pop('detail'))
            except (TypeError,ValueError):trace={'error':'실행 근거를 읽을 수 없습니다.'}
            events.append({**row,'trace':trace if isinstance(trace,dict) else {'error':'실행 근거 형식이 올바르지 않습니다.'}})
        return events

    TURN_PROVENANCE_KEEP=50

    def put_turn_provenance(self, job_id, record):
        """Keep the redacted execution record of one Work (#570); newest 50 only."""
        with self.db() as db:
            self.require_read_checkpoint_writer(db)
            db.execute('INSERT INTO turn_provenance VALUES (?,?,?) ON CONFLICT(job_id) DO UPDATE SET record=excluded.record,created=excluded.created',
                       (job_id,json.dumps(record,ensure_ascii=False),time.time()))
            db.execute('DELETE FROM turn_provenance WHERE job_id NOT IN (SELECT job_id FROM turn_provenance ORDER BY created DESC LIMIT ?)',
                       (self.TURN_PROVENANCE_KEEP,))

    def merge_turn_provenance(self, job_id, fields, combine=None, db=None, *, terminal=False):
        """Merge ``fields`` into one Work's record in a single transaction (Codex review on #259: two writers
        - the early plan's thread and the worker turn - never drop each other's fields).

        ``combine(current, fields)`` (#279), read inside the same transaction, returns the fields to write."""
        if db is None:
            with self.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.merge_turn_provenance(job_id, fields, combine, db=conn, terminal=terminal)
        self.require_read_checkpoint_writer(db, terminal=terminal)
        row=db.execute('SELECT record FROM turn_provenance WHERE job_id=?',(job_id,)).fetchone()
        current=json.loads(row['record']) if row else {}
        record={**current,**(combine(current,fields) if combine else fields)}
        db.execute('INSERT INTO turn_provenance VALUES (?,?,?) ON CONFLICT(job_id) DO UPDATE SET record=excluded.record,created=excluded.created',
                   (job_id,json.dumps(record,ensure_ascii=False),time.time()))
        db.execute('DELETE FROM turn_provenance WHERE job_id NOT IN (SELECT job_id FROM turn_provenance ORDER BY created DESC LIMIT ?)',
                   (self.TURN_PROVENANCE_KEEP,))
        return record

    def turn_provenance(self, job_id):
        with self.db() as db:
            row=db.execute('SELECT record FROM turn_provenance WHERE job_id=?',(job_id,)).fetchone()
        return json.loads(row['record']) if row else None

    WORK_DECISIONS_KEEP=200

    def add_work_decision(self, job_id, record):
        """Keep one Judgment AI record under its Work for as long as the Work (#794).

        One INSERT per call, so a second process sharing the store (an MCP
        bridge, #605 R9) cannot lose rows.  A runaway Work keeps its newest 200.
        """
        with self.db() as db:
            self.require_read_checkpoint_writer(db)
            db.execute('INSERT INTO work_decisions(job_id,record,created) VALUES (?,?,?)',
                       (job_id,json.dumps(record,ensure_ascii=False),time.time()))
            db.execute('DELETE FROM work_decisions WHERE job_id=? AND id NOT IN '
                       '(SELECT id FROM work_decisions WHERE job_id=? ORDER BY id DESC LIMIT ?)',
                       (job_id,job_id,self.WORK_DECISIONS_KEEP))

    def work_decisions(self, job_id):
        """The Judgment AI records of one Work, oldest first (#794).

        Judgments made before #794 exist only in the old global
        ``decision_audit`` list (newest 100).  They come first, and a record
        written to both places since #794 is listed once.
        """
        with self.db() as db:
            rows=db.execute('SELECT record FROM work_decisions WHERE job_id=? ORDER BY id',(job_id,)).fetchall()
        records=[]
        for row in rows:
            try:value=json.loads(row['record'])
            except (TypeError,ValueError):continue
            if isinstance(value,dict):records.append(value)
        journal={json.dumps(record,sort_keys=True,ensure_ascii=False) for record in records}
        audit=self.config('decision_audit',[])
        legacy=[row for row in (audit if isinstance(audit,list) else ())
                if isinstance(row,dict) and row.get('work_id')==job_id
                and json.dumps(row,sort_keys=True,ensure_ascii=False) not in journal]
        return legacy+records

    def task_events(self, job_id):
        with self.db() as db:
            rows=[dict(r) for r in db.execute("SELECT id,job_id,tool,status,detail,created FROM tool_events WHERE job_id=? AND tool NOT IN ('model','response_timing') ORDER BY id",(job_id,))]
        events=[]
        for row in rows:
            try:trace=json.loads(row.pop('detail'))
            except (TypeError,ValueError):trace={'error':'실행 근거를 읽을 수 없습니다.'}
            events.append({**row,'trace':trace if isinstance(trace,dict) else {'error':'실행 근거 형식이 올바르지 않습니다.'}})
        return events

    def model_turn_traces(self, job_id):
        """#1139: the recorded details of this Work's direct-API model turns that reported usage."""
        with self.db() as db:
            rows=db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='model' AND status='responded' "
                            "AND detail LIKE '%\"usage\"%' ORDER BY id",(job_id,)).fetchall()
        traces=[]
        for (detail,) in rows:
            try:trace=json.loads(detail)
            except (TypeError,ValueError):continue
            if isinstance(trace,dict):traces.append(trace)
        return traces

    def task_artifacts(self, job_id):
        with self.db() as db:
            artifacts=[dict(row) for row in db.execute('SELECT id,workspace_id,job_id,created FROM workspace_results WHERE job_id=? ORDER BY created DESC',(job_id,))]
            tables={row['name'] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'file_workspace_results' in tables:
                artifacts.extend(dict(row) for row in db.execute('SELECT id,workspace_id,request_id AS job_id,path,created,state FROM file_workspace_results WHERE request_id=? ORDER BY created DESC',(job_id,)))
        return artifacts

    def task_notifications(self, job_id):
        return self.telegram.task_notifications(job_id)

    def evidence_summary(self, job_id):
        """Return categories and counts only; never expose tool payloads."""
        with self.db() as db:
            rows=db.execute("SELECT tool,detail FROM tool_events WHERE job_id=? AND status='succeeded'",(job_id,)).fetchall()
        counts={}
        qualifiers=[]
        for row in rows:
            # The typed Evidence qualifiers the runtime recorded (#494).  A
            # setup-required read consulted nothing, so it is not counted as
            # a source; a truncated or partial one is counted and says so.
            try:detail=json.loads(row['detail'] or '{}')
            except (TypeError,ValueError):detail={}
            evidence=detail.get('evidence') if isinstance(detail,dict) else None
            found=evidence.get('qualifiers') if isinstance(evidence,dict) else None
            found=[label for label in found if isinstance(label,str)] if isinstance(found,list) else []
            qualifiers.extend(label for label in found if label not in qualifiers)
            if 'setup-required' in found:continue
            counts[row['tool']]=counts.get(row['tool'],0)+1
        labels=[]
        if counts.get('web_search'):labels.append(f"공개 웹 {counts['web_search']}곳 참고")
        documents=counts.get('read_file',0)
        if documents:labels.append(f'내 컴퓨터의 문서 {documents}개 사용')
        elif counts.get('find_files'):labels.append('내 컴퓨터의 자료 확인')
        notes=counts.get('list_notes',0)+counts.get('save_note',0)
        if notes:labels.append(f'내 기록 {notes}개 사용')
        labels.extend(self.EVIDENCE_QUALIFIER_LABELS[label] for label in qualifiers if label in self.EVIDENCE_QUALIFIER_LABELS)
        return labels

    #: Owner-facing words for a typed Evidence qualifier; one entry per type,
    #: not per tool.
    EVIDENCE_QUALIFIER_LABELS={'setup-required':'연결 설정이 필요해 확인하지 못한 자료 있음',
                               'truncated':'한도에 걸려 일부만 확인함',
                               'partial':'일부 자료를 읽지 못함',
                               'failed':'완료되지 않은 단계 있음'}

    def notification_of(self, job_id, kind):
        return self.telegram.notification_of(job_id, kind)

    def rebind_notification(self, job_id, kind, fingerprint):
        return self.telegram.rebind_notification(job_id, kind, fingerprint)

    def notification(self, notification_id):
        return self.telegram.notification(notification_id)

    def queue_notification(self, job_id, chat_id, generation, kind, fingerprint=None, surface='telegram'):
        return self.telegram.queue_notification(job_id, chat_id, generation, kind, fingerprint, surface=surface)

    def next_notification(self, surface='telegram', busy=(), waiting=()):
        return self.telegram.next_notification(surface, busy, waiting)

    def update_notification(self, notification_id, state, message_id=None, fingerprint=None, delivered=False,
                            said=None, channel=None):
        return self.telegram.update_notification(notification_id, state, message_id, fingerprint, delivered=delivered,
                                                 said=said, channel=channel)

    def record_read_result(self, job_id, *, tool, text, source_kind, epoch=None, call_id=None,
                           tool_event_id=None, now=None, db=None, page_url=None, page_title=None,
                           page_etag=None, page_last_modified=None, page_signed_in=None, public=()):
        """Keep one worker-visible excerpt locally, redacted before it can be cut.

        ``public`` (#1926) is as in ``redact_known_secrets``."""
        from .current_context import redact_known_secrets
        from .entrusted_lines import line_state
        from .local_tools import page_validator
        from .preparations import preparation_lineage, preparation_of

        redacted = redact_known_secrets(self, text, public=public)
        limit = HOST_LEDGER_RESULT_CHARS if source_kind == 'host-ledger' else READ_RESULT_EXCERPT_CHARS
        excerpt = redacted[:limit]
        kept_url = redact_known_secrets(self, page_url)[:512] if page_url else None
        etag = last_modified = None
        # A redacted or shortened address cannot identify the same representation.
        if kept_url and kept_url == page_url and excerpt == redacted == text:
            etag = page_validator(page_etag)
            last_modified = page_validator(page_last_modified)
            if etag and redact_known_secrets(self, etag) != etag:
                etag = None
            if last_modified and redact_known_secrets(self, last_modified) != last_modified:
                last_modified = None
        page_title = redact_known_secrets(self, page_title)[:512] if page_title else None
        with (self.db() if db is None else nullcontext(db)) as conn:
            if not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            if epoch is not None and self.read_checkpoint_writer_bound():
                ledger = self._read_checkpoint_ledger(conn, job_id)
                if not ledger or ledger['epoch'] != epoch:
                    return None
            self.require_read_checkpoint_writer(conn)
            job = conn.execute(
                f"SELECT request_key FROM jobs WHERE id=? AND NOT EXISTS ("
                f"SELECT 1 FROM messages WHERE job_id=jobs.id AND id IN ({FORGOTTEN_MESSAGE_IDS}))",
                (job_id,),
            ).fetchone()
            if job is None:
                return None
            preparation = preparation_of(job['request_key'])
            lineage = preparation_lineage(conn, preparation) if preparation else None
            if lineage and lineage['line_id'] and line_state(conn, lineage['line_id']) is None:
                return None
            row_id = conn.execute(
                'INSERT INTO work_read_results(job_id,tool_event_id,call_id,tool,epoch,created,source_kind,'
                'full_length,excerpt,page_url,page_title,page_etag,page_last_modified,page_signed_in) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (job_id, tool_event_id, call_id, tool, epoch, time.time() if now is None else now,
                 source_kind, len(text), excerpt, kept_url, page_title, etag, last_modified, page_signed_in),
            ).lastrowid
            conn.execute('DELETE FROM work_read_results WHERE id IN ('
                         'SELECT id FROM work_read_results WHERE job_id=? ORDER BY id DESC LIMIT -1 OFFSET ?)',
                         (job_id, READ_RESULTS_PER_WORK))
            return row_id

    @staticmethod
    def _setup_read_pages_search(db):
        """#307: an FTS5 index of the pages a Work read, so a later Work can find one by what it said.

        Adopts the #221 FTS5 pattern, with the index holding its own copy of the already redacted
        address, title and excerpt (not external content). A
        delete of any ``work_read_results`` row (cap, expiry, forget, export, restore) deletes its
        entry by rowid.  Without FTS5 the lookup finds nothing.  The portable copy and restore also
        rebuild the index after dropping the rows (``portable_state``).
        """
        db.execute('SAVEPOINT read_pages_search_upgrade')
        try:
            existed = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='read_pages_search'").fetchone()
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS read_pages_search USING fts5("
                       "page_title, page_url, excerpt, tokenize='unicode61')")
            # A deleted row's terms leave the index too (FTS5 secure-delete, SQLite 3.42+), so a
            # forgotten or expired page is gone from the file, not only from results.
            try:
                db.execute("INSERT INTO read_pages_search(read_pages_search,rank) VALUES('secure-delete',1)")
            except sqlite3.OperationalError:
                pass
            db.executescript('''
                CREATE TRIGGER IF NOT EXISTS read_pages_search_ad AFTER DELETE ON work_read_results BEGIN
                  DELETE FROM read_pages_search WHERE rowid=old.id;
                END;
            ''')
            db.execute('CREATE TABLE IF NOT EXISTS read_pages_search_meta(version INTEGER PRIMARY KEY)')
            upgraded = db.execute('SELECT 1 FROM read_pages_search_meta WHERE version=3').fetchone()
            if not existed or not upgraded:
                # The pre-#1219 writer used the browser's private provenance as
                # the row's kind. Only existing views from browser read tools
                # move to the outside-content kind.
                db.execute("UPDATE work_read_results AS r SET source_kind='outside' "
                           "WHERE r.source_kind='owner-private' AND r.page_signed_in IS NULL AND "
                           + READ_PAGE_BROWSER_VIEW_SQL.format(row='r'))
                db.executescript(f'''
                    DROP TRIGGER IF EXISTS read_pages_search_ai;
                    CREATE TRIGGER read_pages_search_ai AFTER INSERT ON work_read_results
                    WHEN {READ_PAGE_ROW_SQL.format(row='new')} BEGIN
                      INSERT INTO read_pages_search(rowid,page_title,page_url,excerpt)
                      VALUES(new.id,COALESCE(new.page_title,''),new.page_url,new.excerpt);
                    END;
                ''')
                db.execute("INSERT INTO read_pages_search(rowid,page_title,page_url,excerpt) "
                           "SELECT id,COALESCE(page_title,''),page_url,excerpt FROM work_read_results r "
                           f"WHERE {READ_PAGE_ROW_SQL.format(row='r')} "
                           "AND NOT EXISTS (SELECT 1 FROM read_pages_search s WHERE s.rowid=r.id)")
                db.execute('INSERT OR IGNORE INTO read_pages_search_meta(version) VALUES(3)')
        except sqlite3.OperationalError:
            db.execute('ROLLBACK TO read_pages_search_upgrade')
        finally:
            db.execute('RELEASE read_pages_search_upgrade')

    def find_read_pages(self, query, *, exclude_work_id=None, before=None, after=None, limit=READ_PAGES_FOUND, now=None):
        """#307: pages earlier owner-typed Works read, best match first, newest match per address.

        Pointers only (Work, address, title, when it was read and session label); the excerpt stays behind
        ``search_conversation(work_id=...)``.  Unexpired rows of followable Works only.
        """
        expression = fts_prefix_expression(query) if isinstance(query, str) else ''
        if not expression:
            return []
        cutoff = (time.time() if now is None else now) - READ_RESULT_RETENTION_SECONDS
        from .current_context import redact_known_secrets

        documents = self.config('file_workspace_document_jobs', []) or []
        try:
            with self.db() as db:
                hits = db.execute(f"""WITH matches AS MATERIALIZED (
                    SELECT r.id,r.job_id,r.page_url,r.page_title,r.created,r.page_signed_in,r.source_kind,
                           bm25(read_pages_search) AS score FROM read_pages_search s
                    JOIN work_read_results r ON r.id=s.rowid JOIN jobs j ON j.id=r.job_id
                    WHERE read_pages_search MATCH ? AND r.created>? AND {OWNER_WORDS_SQL}
                    AND (? IS NULL OR r.job_id<>?) AND (? IS NULL OR r.created<?) AND (? IS NULL OR r.created>=?)
                    AND r.job_id NOT IN (SELECT value FROM json_each(?) WHERE type='text')
                ), ranked AS (
                    SELECT *, row_number() OVER (PARTITION BY page_url ORDER BY created DESC,id DESC) AS newest
                    FROM matches
                )
                SELECT * FROM ranked WHERE newest=1 ORDER BY score,id DESC LIMIT ?""",
                    (expression, cutoff, exclude_work_id, exclude_work_id, before, before, after, after,
                     json.dumps(documents), limit)).fetchall()
        except sqlite3.OperationalError:
            return []
        return [{'work_id': hit['job_id'], 'url': redact_known_secrets(self, hit['page_url']),
                 'title': redact_known_secrets(self, hit['page_title']), 'read_at': hit['created'],
                 'signed_in': hit['source_kind'] == 'outside' and hit['page_signed_in'] != 0}
                for hit in hits]

    def revalidation_row(self, url, *, now=None):
        """The newest eligible whole page with a validator for this address."""
        cutoff = (time.time() if now is None else now) - READ_RESULT_RETENTION_SECONDS
        with self.db() as db:
            documents = set(self.config('file_workspace_document_jobs', [], db=db) or [])
            rows = db.execute(f"""SELECT r.id,r.job_id,r.page_url,r.page_title,r.excerpt,r.created,
                        r.page_etag,r.page_last_modified
                    FROM work_read_results r JOIN jobs j ON j.id=r.job_id
                    WHERE r.tool='public_page_read' AND r.source_kind='public' AND r.page_url IS NOT NULL
                    AND r.page_url=? AND r.created>? AND {OWNER_WORDS_SQL}
                    AND (r.page_etag IS NOT NULL OR r.page_last_modified IS NOT NULL)
                    ORDER BY r.created DESC,r.id DESC""", (url, cutoff))
            return next((dict(row) for row in rows if row['job_id'] not in documents), None)

    def read_results(self, job_id, *, epoch=_ANY_READ_RESULT_EPOCH, after_id=0, now=None):
        """Unexpired result rows, newest first. An explicit None matches only ledgerless reads."""
        cutoff = (time.time() if now is None else now) - READ_RESULT_RETENTION_SECONDS
        sql = "SELECT * FROM work_read_results WHERE job_id=? AND id>? AND created>? AND source_kind!='host-ledger'"
        params = (job_id, after_id, cutoff)
        if epoch is not _ANY_READ_RESULT_EPOCH:
            sql += ' AND epoch IS ?'
            params += (epoch,)
        with self.db() as db:
            return [dict(row) for row in db.execute(sql + ' ORDER BY id DESC', params)]

    def sweep_read_results(self, now=None):
        cutoff = (time.time() if now is None else now) - READ_RESULT_RETENTION_SECONDS
        with self.db() as db:
            return db.execute('DELETE FROM work_read_results WHERE created<=?', (cutoff,)).rowcount

    @staticmethod
    def _move_read_results(db, work_id, prior_epoch, epoch):
        db.execute('UPDATE work_read_results SET epoch=? WHERE job_id=? AND epoch=?',
                   (epoch, work_id, prior_epoch))

    @staticmethod
    def _read_checkpoint_value(value):
        """Validate only host-owned progress and representation identity fields."""
        if not isinstance(value, dict) or not set(value) <= {
            'artifact', 'received', 'total', 'revision', 'etag', 'source_digest', 'digest', 'url_digest', 'source_url',
        }:
            return None
        artifact = value.get('artifact')
        if not isinstance(artifact, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', artifact):
            return None
        if any(type(value.get(key)) is not int or not 0 <= value[key] <= 2**63-1
               for key in ('received', 'total', 'revision')):
            return None
        if not value['revision'] or value['received'] > value['total'] or (not value['received'] and value['total']):
            return None
        for key in ('etag', 'source_digest', 'digest', 'url_digest'):
            if key in value and (not isinstance(value[key], str) or not 0 < len(value[key]) <= 1024):
                return None
        if 'source_url' in value and (not isinstance(value['source_url'], str) or not 0 < len(value['source_url']) <= 8192):
            return None
        return value

    @staticmethod
    def _read_checkpoint_ledger(db, work_id):
        from .agent_runtime import WORK_LEDGER_KEY, WorkLedger
        try:
            root = WorkLedger.request_chain(db, work_id)[-1]['id']
            row = db.execute('SELECT value FROM config WHERE key=?', (f'{WORK_LEDGER_KEY}:{root}',)).fetchone()
            if row:
                ledger = WorkLedger._validate(json.loads(row['value']))
                if ledger['active'] and ledger.get('active_work_id', root) == work_id:
                    return ledger
        except (TypeError, ValueError, KeyError, OverflowError, RecursionError):
            pass
        return None

    @staticmethod
    def _read_checkpoint_stopped(db, work_id):
        from .agent_runtime import WORK_STOP_KEY
        row = db.execute('SELECT value FROM config WHERE key=?', (WORK_STOP_KEY,)).fetchone()
        try:
            stopped = json.loads(row['value']) if row else []
        except (TypeError, ValueError):
            return True
        return not isinstance(stopped, list) or work_id in stopped

    def read_checkpoint(self, work_id, *, db=None):
        """Host-only. Project the public artifact, coverage and revision explicitly."""
        if db is None:
            with self.db() as db:
                return self.read_checkpoint(work_id, db=db)
        row = db.execute('SELECT * FROM work_read_checkpoints WHERE job_id=?', (work_id,)).fetchone()
        if row is None:
            return None
        try:
            value = self._read_checkpoint_value(json.loads(row['value']))
        except (TypeError, ValueError):
            value = None
        if (value is None or type(row['epoch']) is not int or row['epoch'] < 0
                or type(row['resume_count']) is not int or row['resume_count'] < 0
                or row['resume_pending'] not in (0, 1)):
            return None
        return {
            **value, 'epoch': row['epoch'], 'resume_pending': bool(row['resume_pending']),
            'resumed': row['resume_count'] > 0,
        }

    def record_read_checkpoint(self, work_id, checkpoint, *, epoch, db=None):
        """Publish verified progress under the active WorkLedger epoch."""
        value = self._read_checkpoint_value(checkpoint)
        if value is None or type(epoch) is not int:
            return False
        if db is None:
            with self.db() as db:
                db.execute('BEGIN IMMEDIATE')
                return self.record_read_checkpoint(work_id, value, epoch=epoch, db=db)
        if not db.in_transaction:
            raise ValueError('checkpoint publication requires a write transaction')
        row = db.execute('SELECT status,owner_typed FROM jobs WHERE id=?', (work_id,)).fetchone()
        ledger = self._read_checkpoint_ledger(db, work_id)
        if (not row or row['status'] != 'running' or row['owner_typed'] != 1
                or not ledger or ledger['epoch'] != epoch or ledger['deadline'] <= time.time()
                or self._read_checkpoint_stopped(db, work_id)):
            return False
        prior = self.read_checkpoint(work_id, db=db)
        if prior is None and db.execute('SELECT 1 FROM work_read_checkpoints WHERE job_id=?', (work_id,)).fetchone():
            return False
        if prior:
            if prior['resume_pending'] or any(prior.get(key) != value.get(key)
                                              for key in ('artifact', 'total', 'etag', 'source_digest', 'url_digest', 'source_url')):
                return False
            if prior['received'] == value['received']:
                return all(prior.get(key) == value.get(key) for key in
                           ('artifact', 'received', 'total', 'revision', 'etag', 'source_digest', 'digest', 'url_digest', 'source_url'))
            if value['received'] < prior['received'] or value['revision'] <= prior['revision']:
                return False
        db.execute('INSERT INTO work_read_checkpoints(job_id,epoch,value) VALUES (?,?,?) '
                   'ON CONFLICT(job_id) DO UPDATE SET epoch=excluded.epoch,value=excluded.value',
                   (work_id, epoch, json.dumps(value)))
        return True

    def rebind_read_checkpoint(self, work_id, *, epoch):
        """Move verified progress to the claimed owner continuation's epoch."""
        if type(epoch) is not int:
            return False
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if (not self.read_checkpoint_can_settle(work_id, epoch, db=db)
                    or self._read_checkpoint_stopped(db, work_id)):
                return False
            prior = db.execute('SELECT epoch FROM work_read_checkpoints WHERE job_id=?', (work_id,)).fetchone()
            changed = db.execute(
                'UPDATE work_read_checkpoints SET epoch=? WHERE job_id=? AND resume_pending=0 AND epoch<?',
                (epoch, work_id, epoch),
            ).rowcount
            if changed:
                self._move_read_results(db, work_id, prior['epoch'], epoch)
            return bool(changed)

    def _read_checkpoint_ready(self, db, work_id, checkpoint, predicate, *, expected_epoch, for_judgment=False):
        """Check eligibility and spending limits. Judgments spend only model turns."""
        from .agent_runtime import WORK_MODEL_TURNS, WORK_TOOL_ATTEMPTS
        ledger = self._read_checkpoint_ledger(db, work_id)
        if (not predicate or not ledger or ledger['epoch'] != expected_epoch
                or ledger['deadline'] <= time.time() or self._read_checkpoint_stopped(db, work_id)
                or ledger['turns'] >= WORK_MODEL_TURNS
                or (not for_judgment and ledger['attempts'] >= WORK_TOOL_ATTEMPTS)):
            return False
        try:
            return predicate(work_id, checkpoint) is True
        except Exception:
            LOG.warning('read checkpoint eligibility unavailable work=%s', work_id)
            return False

    @staticmethod
    def read_checkpoint_pending(db, work_id):
        return db.execute('SELECT 1 FROM work_read_checkpoints WHERE job_id=? AND resume_pending=1',
                          (work_id,)).fetchone() is not None

    def claim_read_checkpoint(self, db, work_id, predicate, *, delivery):
        """Claim a queued continuation under the restart fence, inside the queue transaction."""
        checkpoint = self.read_checkpoint(work_id, db=db)
        epoch = checkpoint['epoch'] + 1 if checkpoint else None
        if checkpoint and self._read_checkpoint_ready(db, work_id, checkpoint, predicate, expected_epoch=epoch):
            claimed = db.execute('UPDATE work_read_checkpoints SET resume_pending=0, resume_count=resume_count+1, '
                                 'epoch=? WHERE job_id=? AND resume_pending=1', (epoch, work_id)).rowcount
            if claimed:
                self._move_read_results(db, work_id, checkpoint['epoch'], epoch)
                return epoch
        db.execute('UPDATE work_read_checkpoints SET resume_pending=0 WHERE job_id=?', (work_id,))
        db.execute("UPDATE jobs SET status='interrupted',error=?,delivery=? "
                   "WHERE id=? AND status='queued' AND delivery='none'",
                   ('실행 중 재시작되었습니다. 자동으로 재호출하지 않습니다.', delivery, work_id))
        return None

    @staticmethod
    def pending_effect_recovery(db, work_id):
        from .agent_runtime import EFFECT_CONTINUATION
        return db.execute("SELECT id,detail FROM tool_events WHERE job_id=? AND tool=? AND status='queued'",
                          (work_id, EFFECT_CONTINUATION)).fetchone()

    def claim_effect_recovery(self, db, work_id, predicate, *, delivery):
        pending = self.pending_effect_recovery(db, work_id)
        recovery = json.loads(pending['detail'])
        epoch = recovery['epoch']
        admitted = self._read_checkpoint_ready(db, work_id, None, predicate, expected_epoch=epoch)
        db.execute('UPDATE tool_events SET status=? WHERE id=?',
                   ('claimed' if admitted else 'held', pending['id']))
        if admitted:
            checkpoint = self.read_checkpoint(work_id, db=db)
            db.execute('UPDATE work_read_checkpoints SET epoch=? WHERE job_id=? AND resume_pending=0 AND epoch<?',
                       (epoch, work_id, epoch))
            # Use the last active ledger epoch captured before the restart fence.
            # Older queue records can fall back to the checkpoint they are advancing.
            prior = recovery.get('prior_epoch', checkpoint['epoch'] if checkpoint else None)
            if type(prior) is int and 0 <= prior < epoch:
                self._move_read_results(db, work_id, prior, epoch)
            return epoch
        db.execute("UPDATE jobs SET status='interrupted',error=?,delivery=? WHERE id=? AND status='queued'",
                   (msg('effects.pending_retained_interrupted'), delivery, work_id))
        return None

    def work_has_recovery_fence(self, work_id, *, db=None):
        from .agent_runtime import EFFECT_CONTINUATION
        if db is None:
            with self.db() as db:
                return self.work_has_recovery_fence(work_id, db=db)
        return bool(db.execute('SELECT 1 FROM work_read_checkpoints WHERE job_id=?', (work_id,)).fetchone()
                    or db.execute('SELECT 1 FROM tool_events WHERE job_id=? AND tool=?',
                                  (work_id, EFFECT_CONTINUATION)).fetchone())

    def read_checkpoint_can_settle(self, work_id, epoch, *, db=None, terminal=False):
        """A superseded checkpoint run cannot publish a terminal result."""
        if db is None:
            with self.db() as db:
                return self.read_checkpoint_can_settle(work_id, epoch, db=db, terminal=terminal)
        if not self.work_has_recovery_fence(work_id, db=db):
            return True
        ledger = self._read_checkpoint_ledger(db, work_id)
        row = db.execute('SELECT status FROM jobs WHERE id=?', (work_id,)).fetchone()
        if terminal and row and row['status'] in ws.TERMINAL:
            # The successful run pauses before its tail. Pausing does not change
            # its epoch; recovery or another claimant does.
            from .agent_runtime import WORK_LEDGER_KEY, WorkLedger
            try:
                root = WorkLedger.request_chain(db, work_id)[-1]['id']
                ledger = WorkLedger._validate(self.config(f'{WORK_LEDGER_KEY}:{root}', {}, db=db))
                return ledger['epoch'] == epoch and ledger.get('active_work_id', root) == work_id
            except (TypeError, ValueError, KeyError):
                return False
        return bool(row and row['status'] == 'running' and ledger and ledger['epoch'] == epoch)

    def recover(self, reply_prefixes=(), *, can_resume_checkpoint=None, can_resume_effect=None):
        """Settle what a restart cut off, in one transaction (#841, matrix X4/X9).

        Running Works become ``interrupted`` and their ledgers are fenced (a bridge from
        before the restart can no longer spend or take steers); running Works on a surface
        in ``reply_prefixes`` with no delivery get their one interrupted reply queued in
        the same commit, so a stop inside recovery leaves both or neither.  Returns those
        Work ids. Eligible checkpoints and dispatch receipts can queue remaining work.
        """
        from .agent_runtime import (EFFECT_CONTINUATION, MAX_CONTINUATIONS, WorkLedger,
                                    continuation_count, external_effect_events, unknown_effect_targets)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            running=[row['id'] for row in db.execute("SELECT id FROM jobs WHERE status='running'")]
            # #1601: a replay belongs to the night runner that queued it, which a restart ends.
            db.execute(f"UPDATE jobs SET status='cancelled',delivery='none' WHERE status='queued' AND channel=?",(REPLAY_CHANNEL,))
            replies=self.telegram.running_awaiting_recovery_reply(db,tuple(reply_prefixes))
            resumes=[]
            if can_resume_checkpoint is not None:
                for row in db.execute("SELECT c.job_id,c.resume_count FROM work_read_checkpoints c "
                                      "JOIN jobs j ON j.id=c.job_id WHERE j.status='running' "
                                      "AND j.owner_typed=1 AND j.response IS NULL AND j.delivery='none'"):
                    work_id = row['job_id']
                    checkpoint = self.read_checkpoint(work_id, db=db)
                    if not checkpoint or row['resume_count'] + continuation_count(db, work_id) >= MAX_CONTINUATIONS:
                        continue
                    if self._read_checkpoint_ready(
                            db, work_id, checkpoint, can_resume_checkpoint, expected_epoch=checkpoint['epoch']):
                        resumes.append(work_id)
            effect_resumes = {}
            effect_states = {}
            if can_resume_effect is not None:
                for work_id in running:
                    try:
                        observed, pending = external_effect_events(self, work_id)
                    except ValueError:
                        continue
                    if not (observed or pending):
                        continue
                    applied = any(row.get('resolution')!='not-applied' for _, row in observed)
                    unknown = bool(pending or unknown_effect_targets(self,work_id))
                    effect_states[work_id] = ws.effect_state_of(unknown=unknown,withheld=False,applied=applied)
                    ledger = self._read_checkpoint_ledger(db, work_id)
                    used = db.execute('SELECT count(*) FROM tool_events WHERE job_id=? AND tool=?',
                                      (work_id, EFFECT_CONTINUATION)).fetchone()[0]
                    if (work_id not in resumes and ledger and used + continuation_count(db, work_id) < MAX_CONTINUATIONS
                            and self._read_checkpoint_ready(db, work_id, None, can_resume_effect,
                                                             expected_epoch=ledger['epoch'])):
                        effect_resumes[work_id] = {'epoch': ledger['epoch'] + 1, 'prior_epoch': ledger['epoch']}
            interrupted=db.execute("UPDATE jobs SET status='interrupted',error='실행 중 재시작되었습니다. 자동으로 재호출하지 않습니다.' WHERE status='running'").rowcount
            WorkLedger.fence_restart(db,running)
            for work_id in resumes:
                db.execute("UPDATE jobs SET status='queued',error=NULL WHERE id=?", (work_id,))
                db.execute('UPDATE work_read_checkpoints SET resume_pending=1 WHERE job_id=?', (work_id,))
            for work_id, state in effect_states.items():
                db.execute('UPDATE jobs SET effect_state=? WHERE id=? AND status=?',
                           (state, work_id, 'interrupted'))
            for work_id, recovery in effect_resumes.items():
                db.execute("UPDATE jobs SET status='queued',error=NULL WHERE id=?", (work_id,))
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (work_id, EFFECT_CONTINUATION, 'queued', json.dumps(recovery), time.time()))
            resumes.extend(effect_resumes)
            if resumes:
                replies=[work_id for work_id in replies if work_id not in resumes]
                interrupted-=len(resumes)
            uncertain=db.execute("UPDATE jobs SET delivery='unknown' WHERE delivery='sending'").rowcount
            notifications=db.execute("UPDATE telegram_notifications SET state='unknown' WHERE state='sending'").rowcount
            db.execute("UPDATE imessage_sends SET state='unknown',settled=? WHERE state='sending'", (time.time(),))
            for work_id in replies:
                db.execute("UPDATE jobs SET delivery='pending' WHERE id=? AND status='interrupted' AND delivery='none'",(work_id,))
            # #90: what this restart cut off, apart from older interrupted rows still in the history.
            self.put('last_recovery',{'interrupted_jobs':interrupted,'uncertain_deliveries':uncertain,
                                      'uncertain_notifications':notifications},db=db)
        return replies

    def last_recovery(self):
        """Counts of what the latest restart cut off; zeros before the first one."""
        found=self.config('last_recovery',{}) or {}
        return {key:int(found.get(key) or 0) for key in ('interrupted_jobs','uncertain_deliveries','uncertain_notifications')}

    def recovery_summary(self, *, recent=False):
        """Return counts only; recovery guidance must never reveal task content.

        ``recent`` counts only the Works in the Activity window (``jobs()``), so a
        state derived from it names only rows the owner can open (#1073).
        """
        # #842: an uncertainty the owner was told about in the conversation (its Work's
        # ``delivery_unknown`` notice sent) is settled for the owner; a cut-off prompt offered
        # again is no longer ``unknown``.  The rows themselves keep ``unknown``.
        told="NOT EXISTS (SELECT 1 FROM telegram_notifications t WHERE t.job_id=%s AND t.kind='delivery_unknown' AND t.state='sent')"
        window=f" AND {{column}} IN (SELECT id FROM jobs ORDER BY created DESC LIMIT {int(self.JOBS_WINDOW)})" if recent else ''
        with self.db() as db:
            interrupted=db.execute("SELECT count(*) FROM jobs WHERE status='interrupted'"+window.format(column='jobs.id')).fetchone()[0]
            uncertain=db.execute("SELECT count(*) FROM jobs WHERE delivery='unknown' AND "+told%'jobs.id'+window.format(column='jobs.id')).fetchone()[0]
            notifications=db.execute("SELECT count(*) FROM telegram_notifications n WHERE n.state='unknown' AND "
                                     +told%'n.job_id'+window.format(column='n.job_id')).fetchone()[0]
        return {'interrupted_jobs':interrupted, 'uncertain_deliveries':uncertain,
                'uncertain_notifications':notifications}
