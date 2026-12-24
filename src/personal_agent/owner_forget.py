"""Exact forget, complete deletion and undo of owner state (#794 phase 3, #918 option B).

The owner asks in conversation; the owner's AI identifies the item (``memory:<id>``
from ``list_memory``/``search_memory``, ``state:<id>`` or ``obs:<id>`` from the
current context) and calls ``forget_record``.  This module only enforces owner
scope, the exact item and version, the state transitions and a truthful,
content-free receipt; it recognises no phrase, site or task (C16).

* ``forget``: the item - for Memory its whole supersession chain - leaves current
  use at once (state ``forgotten``).  #367 (owner decision 2026-10-28, the #220
  append + invalidate principle): Still keeps the record that the owner chose to
  forget it and never purges it; it stays undoable.  A transcript row
  (``message:<id>[,<id>...]``) is listed in ``forgotten_messages`` and every AI
  reader leaves it out; the owner's own view still shows it, marked.
* ``delete``: the same exclusion and an erasure in one transaction; no undo.  A
  transcript row is blanked in place (its search index follows by trigger), and
  so are the Work's ``jobs.message`` / ``jobs.response`` copies.
* ``undo``: restores exactly the receipt's items to the states they had, once,
  unless a later value for the same Memory key, claim or observation source
  exists (a later correction is never overwritten), the item was deleted since,
  or the receipt belongs to another owner.

* ``migrate`` (#19): Still itself moves a Memory row into the working-notes
  document (``owner_model.WorkingNotes.migrate``).  The row leaves current use
  exactly like a forget, under a receipt of its own operation, and stays
  undoable for the same ``UNDO_SECONDS`` before the purge.

Receipts keep operation, kind, item ids, time, state and counts - never content.
Forgetting a Memory value also records its digest so owner-model upkeep never
re-saves it from a source Work (``is_forgotten``); the owner stating it again
through their AI clears that guard (``restated``).

Scope: the local store.  Copies already sent to a model provider, exported
bundles and backups are outside it, and the result says so.
"""

from . import work_status as ws
import contextlib
import json
import os
import time
import uuid

from .messages import msg
from .memory_terms import cleared_meta


#: #918 option B kept a forgotten item undoable for a week, then purged it.  #367: a forget is
#: never purged; receipts written before #367 may still carry an ``undo_until``, which no
#: longer limits undo.  Kept for readers of those receipts.
UNDO_SECONDS = 7 * 86400
MEMORY_PREFIX, CLAIM_PREFIX, OBSERVATION_PREFIX = 'memory:', 'state:', 'obs:'
#: #367: ``message:<id>[,<id>...]``, transcript rows the owner's AI found with ``find``.
MESSAGE_PREFIX = 'message:'
#: At most this many transcript rows under one receipt.
MESSAGE_REFS = 20
#: A Work in one of these states no longer runs on its own; a transcript row of any other Work is refused.
FINISHED_WORK = ws.TERMINAL
#: #1486: ``procedure:<id>``, one saved version of a secret set's function library (``procedures``).
#: #798: ``line:<id>``, one entrusted line: every version of its brief (``entrusted_lines``).
KINDS = {MEMORY_PREFIX: 'memory', CLAIM_PREFIX: 'claim', OBSERVATION_PREFIX: 'observation', 'trust:': 'trust',
         'procedure:': 'procedure', MESSAGE_PREFIX: 'message', 'line:': 'line'}
FORGOTTEN = 'forgotten'
#: #19: the receipt operation of a Memory row Still moved into the working notes (undone like a forget).
MIGRATE = 'migrate'
UNDOABLE_OPERATIONS = ('forget', MIGRATE)
#: #1833 (review fix 6 on #1848): a deleted line's receipt count while its workspace waits to be erased after commit.
WORKSPACE_PENDING = 'workspace_erase_pending'
#: Task 5 on #1848: the settle that is erasing a deleted line's workspace now, and how long its claim holds.
WORKSPACE_CLAIM, WORKSPACE_CLAIM_SECONDS = 'workspace_erase_claim', 300
#: What a result says about copies outside this store (never claimed erased).
OUTSIDE_SCOPE = ('the Telegram app\'s own copy of the conversation, copies already sent to an AI provider, '
                 'Work records and read results already kept by other Works that quoted it, '
                 'exports and backups are not affected')


def workspace_erase_pending(db, line_id):
    """Whether a deletion of ``line_id`` committed and its workspace still waits to be erased (review r5 on #1848)."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_state_receipts'").fetchone() is None:
        return False
    rows = db.execute("SELECT items_json FROM owner_state_receipts WHERE kind='line' AND state='deleted' "
                      'AND counts_json LIKE ?', ('%' + WORKSPACE_PENDING + '%',)).fetchall()
    for row in rows:
        try:
            if json.loads(row['items_json']).get('line') == line_id:
                return True
        except (TypeError, ValueError, AttributeError):
            continue
    return False

DDL = '''
CREATE TABLE IF NOT EXISTS owner_state_receipts(
  id TEXT PRIMARY KEY, owner_key TEXT NOT NULL, operation TEXT NOT NULL, kind TEXT NOT NULL,
  items_json TEXT NOT NULL, state TEXT NOT NULL, counts_json TEXT NOT NULL DEFAULT '{}',
  created REAL NOT NULL, undo_until REAL, settled REAL, work_id TEXT);
CREATE INDEX IF NOT EXISTS owner_state_receipts_due ON owner_state_receipts(state, undo_until);
CREATE TABLE IF NOT EXISTS forgotten_values(
  owner_key TEXT NOT NULL, digest TEXT NOT NULL, receipt_id TEXT NOT NULL, created REAL NOT NULL,
  PRIMARY KEY(owner_key, digest, receipt_id));
CREATE TABLE IF NOT EXISTS forgotten_messages(message_id INTEGER PRIMARY KEY, receipt_id TEXT NOT NULL, created REAL NOT NULL);
'''


class ForgetError(ValueError):
    """A refused forget/delete/undo; ``code`` is typed, the message is owner-facing Korean."""

    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def _refuse(code):
    return ForgetError({
        'bad_ref': msg('owner_forget.bad_ref'),
        'stale': msg('owner_forget.stale'),
        'no_receipt': msg('owner_forget.missing_receipt'),
        'expired': msg('owner_forget.undo_expired'),
        'running': msg('owner_forget.active_request'),
        'later_value': msg('owner_forget.newer_value'),
        'settled': msg('owner_forget.deleted'),
        'authority_confirmation': msg('owner_forget.authority_restore'),
    }[code], code)


class OwnerForget:
    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock
        from .entrusted_lines import EntrustedLines
        self.lines = EntrustedLines(store, clock)
        with store.db() as db:
            db.executescript(DDL)

    # -- refs ----------------------------------------------------------------
    @staticmethod
    def parse(ref):
        if isinstance(ref, str):
            for prefix, kind in KINDS.items():
                if ref.startswith(prefix) and len(ref) > len(prefix) and len(ref) <= 200:
                    return kind, ref[len(prefix):]
        raise _refuse('bad_ref')

    # -- forget / delete -----------------------------------------------------
    def forget(self, owner_id, ref, *, delete=False, work_id=None, expected_revision=None):
        """Exclude one item from current use now; ``delete`` also purges it now (no undo)."""
        kind, item_id = self.parse(ref)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if kind == 'trust' and expected_revision is not None:
                _data, current = self._trust_row(db, item_id)
                if current.get('revision', '') != expected_revision:
                    raise _refuse('later_value')
            receipt = self.forget_in(db, owner_id, ref, operation='delete' if delete else 'forget', work_id=work_id)
        return self._after_commit(receipt)

    def _after_commit(self, receipt):
        """Review fix 6 on #1848: once the deletion committed, a deleted line's files go."""
        if receipt.get('kind') == 'line' and receipt.get('state') == 'deleted':
            self.settle_workspaces(receipt['receipt'])
            with self.store.db() as db:
                receipt = self._receipt(db.execute('SELECT * FROM owner_state_receipts WHERE id=?',
                                                   (receipt['receipt'],)).fetchone())
        return receipt

    def forget_in(self, db, owner_id, ref, *, operation='forget', work_id=None):
        """``forget`` inside the caller's open transaction; ``operation`` is ``forget``, ``delete`` or ``migrate``."""
        if operation not in ('forget', 'delete', MIGRATE):
            raise ValueError('forget operation')
        self.store.require_read_checkpoint_writer(db)
        kind, item_id = self.parse(ref)
        owner_key = self.store._memory_binding(owner_id)
        now = self.clock()
        receipt_id = str(uuid.uuid4())
        delete = operation == 'delete'
        items = getattr(self, f'_exclude_{kind}')(db, owner_key, item_id, receipt_id, now)
        db.execute('INSERT INTO owner_state_receipts(id,owner_key,operation,kind,items_json,state,created,undo_until,work_id) '
                   'VALUES (?,?,?,?,?,?,?,?,?)',
                   (receipt_id, owner_key, operation, kind, json.dumps(items), FORGOTTEN, now,
                    None, work_id if isinstance(work_id, str) else None))
        if delete:
            self._purge(db, receipt_id, now, final='deleted')
        return self._receipt(db.execute('SELECT * FROM owner_state_receipts WHERE id=?', (receipt_id,)).fetchone())

    def _exclude_memory(self, db, owner_key, memory_id, receipt_id, now):
        current = db.execute("SELECT * FROM memories WHERE id=? AND owner_key=? AND state='current'",
                             (memory_id, owner_key)).fetchone()
        if current is None:
            raise _refuse('stale')
        chain, cursor = [], current
        while cursor is not None:
            chain.append(cursor)
            cursor = (db.execute('SELECT * FROM memories WHERE id=? AND owner_key=?', (cursor['supersedes'], owner_key)).fetchone()
                      if cursor['supersedes'] else None)
        items = []
        for row in chain:
            if row['state'] == FORGOTTEN:
                continue
            items.append({'table': 'memories', 'id': row['id'], 'prior': row['state']})
            db.execute('UPDATE memories SET state=?,retrieval_terms=NULL,retrieval_terms_meta=? WHERE id=?',
                       (FORGOTTEN, cleared_meta(row['retrieval_terms_meta'], at=now), row['id']))
            db.execute('INSERT OR IGNORE INTO forgotten_values VALUES (?,?,?,?)',
                       (owner_key, row['content_digest'], receipt_id, now))
        # A pending candidate holding a forgotten value would bring it back once accepted.
        digests = {row['content_digest'] for row in chain}
        for candidate in db.execute("SELECT id,memory_key,content,state FROM memory_candidates WHERE owner_key=? AND state='pending'",
                                    (owner_key,)).fetchall():
            if self.store.memory_digest(candidate['memory_key'], candidate['content']) in digests:
                items.append({'table': 'memory_candidates', 'id': candidate['id'], 'prior': candidate['state']})
                db.execute('UPDATE memory_candidates SET state=? WHERE id=?', (FORGOTTEN, candidate['id']))
        # An approval issued against the key must not re-apply the value later.
        db.execute("UPDATE memory_approvals SET state='revoked',memory_key='' WHERE owner_key=? AND memory_key=? AND state='issued'",
                   (owner_key, current['memory_key']))
        return {'rows': items}

    def _context_scope(self, db, owner_key=None):
        """Claims belong to the owner context; observations retain their source pairing.

        That context belongs to this installation's one owner; any other owner
        id has no claims or observations here (review P2).
        """
        from .agent_runtime import MEMORY_OWNER
        from .current_context import _owner_scope
        if owner_key is not None and owner_key != self.store._memory_binding(MEMORY_OWNER):
            raise _refuse('stale')
        return tuple(_owner_scope(db))

    @staticmethod
    def _claim_id(value):
        """A claim's ``supersedes`` is stored as ``state:<id>`` (``current_context``)."""
        value = str(value or '')
        return value[len(CLAIM_PREFIX):] if value.startswith(CLAIM_PREFIX) else value

    def _exclude_claim(self, db, owner_key, claim_id, receipt_id, now):
        scope = self._context_scope(db, owner_key)
        current = db.execute("SELECT * FROM current_state_claims WHERE id=? AND owner_key=? AND generation=? AND state='current'",
                             (claim_id, *scope)).fetchone()
        if current is None:
            raise _refuse('stale')
        items, cursor = [], current
        while cursor is not None:
            if cursor['state'] != FORGOTTEN:
                items.append({'table': 'current_state_claims', 'id': cursor['id'], 'prior': cursor['state']})
                db.execute('UPDATE current_state_claims SET state=? WHERE id=?', (FORGOTTEN, cursor['id']))
            cursor = (db.execute('SELECT * FROM current_state_claims WHERE id=? AND owner_key=? AND generation=?',
                                 (self._claim_id(cursor['supersedes']), *scope)).fetchone() if cursor['supersedes'] else None)
        return {'rows': items, 'scope': list(scope), 'predicate': current['predicate']}

    def _exclude_observation(self, db, owner_key, observation_id, receipt_id, now):
        scope = self._context_scope(db, owner_key)
        from .context_observations import ContextObservations
        predicate, identities = ContextObservations._source_filter(db)
        row = db.execute(f"SELECT * FROM context_observations WHERE id=? AND ({predicate}) "
                         "AND state NOT IN ('invalidated',?)", (observation_id, *identities, FORGOTTEN)).fetchone()
        if row is None:
            raise _refuse('stale')
        db.execute('UPDATE context_observations SET state=? WHERE id=?', (FORGOTTEN, observation_id))
        return {'rows': [{'table': 'context_observations', 'id': observation_id, 'prior': row['state'],
                          'revision': row['source_revision']}], 'scope': list(scope)}

    @staticmethod
    def _trust_row(db, identity):
        from . import trust_record
        try:
            trust_record.connection(*identity.split('|'))
        except (TypeError, ValueError):
            raise _refuse('bad_ref') from None
        found = db.execute('SELECT value FROM config WHERE key=?', (trust_record.KEY,)).fetchone()
        data = json.loads(found['value']) if found else {}
        row = (data.get('hands') or {}).get(identity)
        if not isinstance(row, dict):
            raise _refuse('stale')
        return data, row

    @staticmethod
    def _save_trust(db, data):
        from .trust_record import KEY
        db.execute('UPDATE config SET value=? WHERE key=?', (json.dumps(data), KEY))

    def _exclude_trust(self, db, owner_key, identity, receipt_id, now):
        scope = self._context_scope(db, owner_key)
        data, row = self._trust_row(db, identity)
        if row.get('state') == FORGOTTEN:
            raise _refuse('stale')
        revision = uuid.uuid4().hex
        row.update(state=FORGOTTEN, revision=revision, epoch=revision, forget_receipt=receipt_id)
        self._save_trust(db, data)
        # Pending confirmations predate this revocation; restoring the hand never restores them.
        found = db.execute("SELECT value FROM config WHERE key='settings_change_drafts'").fetchone()
        if found:
            drafts = json.loads(found['value'])
            for draft in drafts.values():
                matches = str(draft.get('after', '')).startswith(identity + '|')
                if draft.get('setting') == 'connect':
                    try:
                        setup = json.loads(draft.get('after', ''))
                        matches = (isinstance(setup, dict) and
                                   [setup.get('engine'), 'owner-mcp', setup.get('name')] == identity.split('|'))
                    except (TypeError, ValueError):
                        matches = False
                if (draft.get('category') == 'ai_connections'
                        and (draft.get('state') in ('awaiting-confirmation', 'applying') or
                             (draft.get('continuation') and draft.get('state') in ('applied', 'satisfied')))
                        and matches):
                    # The forgetting draft itself is applying but has no suffix;
                    # only earlier changes, including JSON setup, for this exact identity are revoked.
                    draft.update(state='cancelled', terminal='cancelled', settled_at=now, trust_revoked=True)
                    if draft.get('continuation') and draft.get('work_id'):
                        db.execute("UPDATE jobs SET status='cancelled',error='trust-forgotten' WHERE id=? "
                                   f"AND status IN {ws.sql_in(ws.QUEUED_CONNECTION)}", (draft['work_id'],))
            db.execute("UPDATE config SET value=? WHERE key='settings_change_drafts'", (json.dumps(drafts),))
        return {'rows': [{'table': 'config', 'id': identity, 'revision': revision}], 'scope': list(scope)}

    def _exclude_procedure(self, db, owner_key, version_id, receipt_id, now):
        """#1486: one saved library version leaves use; forgetting the current one puts the newest kept one back."""
        from .procedures import CURRENT, KEPT, NOTES_SLOT
        row = db.execute('SELECT id,slot,version,state,digest FROM procedure_versions WHERE id=? AND state IN (?,?)',
                         (version_id, CURRENT, KEPT)).fetchone()
        if row is None:
            raise _refuse('stale')
        db.execute('UPDATE procedure_versions SET state=? WHERE id=?', (FORGOTTEN, row['id']))
        if row['slot'] == NOTES_SLOT:
            # #19 review P2: a content-free tombstone that outlives the purge, so the self-review never
            # saves the exact document the owner forgot again; the undo removes it with the receipt.
            db.execute('INSERT OR IGNORE INTO forgotten_values VALUES (?,?,?,?)', (owner_key, row['digest'], receipt_id, now))
        restored = None
        if row['state'] == CURRENT:
            restored = db.execute('SELECT id,version FROM procedure_versions WHERE slot=? AND state=? ORDER BY version DESC LIMIT 1',
                                  (row['slot'], KEPT)).fetchone()
            if restored is not None:
                db.execute('UPDATE procedure_versions SET state=? WHERE id=?', (CURRENT, restored['id']))
        return {'rows': [{'table': 'procedure_versions', 'id': row['id'], 'prior': row['state']}],
                'slot': row['slot'], 'version': row['version'],
                'restored_version': restored['version'] if restored is not None else None}

    def _exclude_line(self, db, owner_key, line_id, receipt_id, now):
        """#798: every brief version of one entrusted line leaves every later context; its runs stop."""
        from .entrusted_lines import slot
        from .procedures import CURRENT, KEPT
        rows = db.execute('SELECT id,state FROM procedure_versions WHERE slot=? AND state IN (?,?) ORDER BY version',
                          (slot(line_id), CURRENT, KEPT)).fetchall()
        if not rows:
            raise _refuse('stale')
        # #1838: the line's terms versions leave with its brief, and come back with it on undo.
        from .line_terms import slot as terms_slot
        rows = [*rows, *db.execute('SELECT id,state FROM procedure_versions WHERE slot=? AND state IN (?,?) ORDER BY version',
                                   (terms_slot(line_id), CURRENT, KEPT)).fetchall()]
        for row in rows:
            db.execute('UPDATE procedure_versions SET state=? WHERE id=?', (FORGOTTEN, row['id']))
        self.lines.suppress_pending_bundles(line_id, db)
        # #938 (D4): the line's pieces that have not started are cancelled in this transaction.  They are
        # not receipt items: an undo puts the brief versions back, and the owner restarts the work by asking.
        from . import preparations as prep
        from .condition_checks import clear_line_plans
        clear_line_plans(self.store, db, line_id)
        # #1833: its workspace leaves use with the line (kept for an undo, erased by a delete).
        db.execute(f"UPDATE preparations SET state=?,updated_at=? WHERE line_id=? AND origin=? "
                   f"AND state IN ({','.join('?' * len(prep.PIECE_PENDING_STATES))})",
                   (prep.STATE_CANCELLED, now, line_id, prep.ORIGIN_LINE_PIECE, *prep.PIECE_PENDING_STATES))
        db.execute('UPDATE preparations SET state=?,updated_at=? WHERE line_id=? AND origin=? AND state=?',
                   (prep.STATE_CANCELLED, now, line_id, prep.ORIGIN_LINE_RESUME, prep.STATE_PROPOSED))
        db.execute('UPDATE preparations SET state=?,updated_at=? WHERE line_id=? AND check_spec IS NOT NULL '
                   'AND state IN (?,?,?,?)', (prep.STATE_CANCELLED, now, line_id, *prep.ACTIVE_STATES))
        prep.Preparations._clear_closed_budget_skips(db)
        db.execute(f'DELETE FROM work_read_results WHERE job_id IN ('
                   f'SELECT id FROM jobs WHERE {prep.line_works_sql("request_key", include_deleted=True)})',
                   (line_id, line_id))
        return {'rows': [{'table': 'procedure_versions', 'id': row['id'], 'prior': row['state']} for row in rows],
                'line': line_id}

    def _exclude_message(self, db, owner_key, ids, receipt_id, now):
        """#367: transcript rows leave every AI reader now; the row and its text stay (append + invalidate)."""
        self._context_scope(db, owner_key)   # only this installation's owner has a transcript here
        parts = ids.split(',')
        if not 1 <= len(parts) <= MESSAGE_REFS or not all(part.isdigit() and len(part) <= 18 for part in parts):
            raise _refuse('bad_ref')
        items = []
        for message_id in dict.fromkeys(int(part) for part in parts):
            row = db.execute("SELECT m.id,m.content,m.job_id,j.status FROM messages m LEFT JOIN jobs j ON j.id=m.job_id "
                             "WHERE m.id=? AND m.role IN ('user','assistant')", (message_id,)).fetchone()
            if row is None or not (row['content'] or '') or db.execute(
                    'SELECT 1 FROM forgotten_messages WHERE message_id=?', (message_id,)).fetchone():
                raise _refuse('stale')
            # #367 review P1: only a finished Work's turn; a queued, running or parked one could still run.
            if row['status'] is not None and not ws.is_terminal(row['status']):
                raise _refuse('running')
            db.execute('INSERT INTO forgotten_messages(message_id,receipt_id,created) VALUES (?,?,?)',
                       (message_id, receipt_id, now))
            db.execute('DELETE FROM work_read_results WHERE job_id=?', (row['job_id'],))
            items.append({'table': 'messages', 'id': message_id, 'prior': 'current'})
            # #1601: the replays that asked this request again carry its words and answers: forgotten with it,
            # under the same receipt (one undo restores both).
            from .owner_replay import replay_messages
            for copy in replay_messages(db, row['job_id']):
                db.execute('INSERT OR IGNORE INTO forgotten_messages(message_id,receipt_id,created) VALUES (?,?,?)',
                           (copy, receipt_id, now))
                items.append({'table': 'messages', 'id': copy, 'prior': 'current'})
        return {'rows': items}

    # -- undo ----------------------------------------------------------------
    def undo(self, owner_id, receipt_id, *, confirmed_authority=False):
        """Restore exactly what one forget excluded, once, within its window."""
        owner_key = self.store._memory_binding(owner_id)
        now = self.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            receipt = db.execute('SELECT * FROM owner_state_receipts WHERE id=? AND owner_key=?',
                                 (str(receipt_id or ''), owner_key)).fetchone()
            if receipt is None or receipt['operation'] not in UNDOABLE_OPERATIONS:
                raise _refuse('no_receipt')
            if receipt['kind'] == 'trust' and not confirmed_authority:
                raise _refuse('authority_confirmation')
            if receipt['state'] == 'undone':
                return self._receipt(receipt)   # a repeated undo changes nothing
            if receipt['state'] != FORGOTTEN:
                raise _refuse('settled')
            # #367: a forget no longer expires; a receipt written before #367 is undoable as well.
            items = json.loads(receipt['items_json'])
            rows = items.get('rows') or []
            self._refuse_later_value(db, owner_key, receipt['kind'], items, rows)
            if receipt['kind'] == 'trust':
                data, row = self._trust_row(db, rows[0]['id'])
                row.update(state='active', revision=uuid.uuid4().hex)
                row.pop('forget_receipt', None)
                self._save_trust(db, data)
            elif receipt['kind'] == 'message':
                db.execute('DELETE FROM forgotten_messages WHERE receipt_id=?', (receipt['id'],))
            else:
                if receipt['kind'] == 'procedure' and rows and rows[0]['prior'] == 'current':
                    # #1486: the version put back in its place steps aside again.
                    db.execute("UPDATE procedure_versions SET state='kept' WHERE slot=? AND state='current'", (items.get('slot'),))
                for row in rows:
                    db.execute(f"UPDATE {row['table']} SET state=? WHERE id=? AND state=?", (row['prior'], row['id'], FORGOTTEN))
            db.execute('DELETE FROM forgotten_values WHERE receipt_id=?', (receipt['id'],))
            db.execute("UPDATE owner_state_receipts SET state='undone',settled=? WHERE id=?", (now, receipt['id']))
            return self._receipt(db.execute('SELECT * FROM owner_state_receipts WHERE id=?', (receipt['id'],)).fetchone())

    def delete_forgotten(self, owner_id, receipt_id):
        """#367 review P2: erase what an open forget kept, when the owner asks to delete it completely; no undo.

        A forget is never purged now, so this is the way to erase an item that is already out of use
        (the AI finds the receipt with ``undoable``); it never puts the item back in use first.
        """
        owner_key = self.store._memory_binding(owner_id)
        now = self.clock()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            receipt = db.execute('SELECT * FROM owner_state_receipts WHERE id=? AND owner_key=?',
                                 (str(receipt_id or ''), owner_key)).fetchone()
            if receipt is None or receipt['operation'] not in UNDOABLE_OPERATIONS:
                raise _refuse('no_receipt')
            if receipt['state'] != FORGOTTEN:
                raise _refuse('settled')
            self._purge(db, receipt['id'], now, final='deleted')
            result = self._receipt(db.execute('SELECT * FROM owner_state_receipts WHERE id=?', (receipt['id'],)).fetchone())
        return self._after_commit(result)

    def _refuse_later_value(self, db, owner_key, kind, items, rows):
        ids = [row['id'] for row in rows]
        # A re-paired or disconnected Telegram owner is another context owner: never restored for them.
        if items.get('scope') is not None and list(self._context_scope(db, owner_key)) != items['scope']:
            raise _refuse('no_receipt')
        if kind == 'trust':
            _data, current = self._trust_row(db, rows[0]['id'])
            if current.get('state') != FORGOTTEN or current.get('revision') != rows[0]['revision']:
                raise _refuse('later_value')
            return
        if kind == 'message':
            for row in rows:
                found = db.execute('SELECT m.content FROM messages m JOIN forgotten_messages f ON f.message_id=m.id '
                                   'WHERE m.id=?', (row['id'],)).fetchone()
                if found is None or not (found['content'] or ''):
                    raise _refuse('settled')
            return
        if kind == 'memory':
            current = [row for row in rows if row['table'] == 'memories' and row['prior'] == 'current']
            if current:
                key = db.execute('SELECT memory_key FROM memories WHERE id=?', (current[0]['id'],)).fetchone()
                if key is None or db.execute("SELECT 1 FROM memories WHERE owner_key=? AND memory_key=? AND state='current'",
                                             (owner_key, key['memory_key'])).fetchone():
                    raise _refuse('later_value')
        elif kind == 'procedure':
            # #1486: a version saved after the forget wins; undo never replaces it.
            if db.execute("SELECT 1 FROM procedure_versions WHERE slot=? AND version>? AND state IN ('current','kept')",
                          (items.get('slot'), items.get('version') or 0)).fetchone():
                raise _refuse('later_value')
        elif kind == 'claim':
            # Review P1: a later statement of the same kind is a new, independent claim (the forgotten one
            # was out of use, so nothing supersedes it); either way the newer claim wins.
            scope = items.get('scope') or []
            if db.execute("SELECT 1 FROM current_state_claims WHERE owner_key=? AND generation=? AND predicate=? AND state='current'",
                          (*scope, items.get('predicate'))).fetchone():
                raise _refuse('later_value')
        for row in rows:
            found = db.execute(f"SELECT state{', source_revision' if row['table'] == 'context_observations' else ''} "
                               f"FROM {row['table']} WHERE id=?", (row['id'],)).fetchone()
            if found is None:
                raise _refuse('settled')
            if found['state'] != FORGOTTEN or (row.get('revision') is not None and found['source_revision'] != row['revision']):
                raise _refuse('later_value')

    # -- purge ---------------------------------------------------------------
    def purge_due(self, now=None):
        """#367: a forget is never purged (append + invalidate), so nothing is due; kept for the scheduler.

        Before #367 this deleted a forgotten item's payload once its 7-day undo window ended.  Only
        ``delete`` erases now, at once.
        """
        return 0

    def _purge(self, db, receipt_id, now, *, final):
        receipt = db.execute('SELECT * FROM owner_state_receipts WHERE id=?', (receipt_id,)).fetchone()
        rows = json.loads(receipt['items_json']).get('rows') or []
        counts = {}
        for row in rows:
            table = row['table']
            if receipt['kind'] == 'trust':
                data, current = self._trust_row(db, row['id'])
                if current.get('state') == FORGOTTEN and current.get('revision') == row['revision']:
                    # The minimum revocation marker remains: deleting it would revive seed permissions.
                    data['hands'][row['id']] = {key: current[key] for key in
                                               ('engine', 'kind', 'identity', 'name', 'state', 'revision', 'epoch') if key in current}
                    self._save_trust(db, data)
                    counts['trust_payloads'] = 1
                continue
            if table == 'messages':
                # #367: the row stays (its Work keeps its shape), its words go; the search index follows by
                # trigger, and the Work's own copies of the same turn are blanked with it.
                found = db.execute('SELECT job_id,role FROM messages WHERE id=?', (row['id'],)).fetchone()
                counts['messages'] = counts.get('messages', 0) + db.execute(
                    "UPDATE messages SET content='' WHERE id=?", (row['id'],)).rowcount
                if found is not None and found['job_id']:
                    column = 'message' if found['role'] == 'user' else 'response'
                    counts['work_copies'] = counts.get('work_copies', 0) + db.execute(
                        f"UPDATE jobs SET {column}='' WHERE id=? AND {column}<>''", (found['job_id'],)).rowcount
                    # #1601: the replays that asked this request again held copies of its words and their answers.
                    from .owner_replay import purge_source
                    replayed = purge_source(db, found['job_id'])
                    if replayed:
                        counts['replay_copies'] = counts.get('replay_copies', 0) + replayed
                continue
            # Only a row still forgotten: one a new location point revived is current information again.
            counts[table] = counts.get(table, 0) + db.execute(f'DELETE FROM {table} WHERE id=? AND state=?',
                                                              (row['id'], FORGOTTEN)).rowcount
            if table == 'memories':
                counts['memory_approvals'] = counts.get('memory_approvals', 0) + db.execute(
                    'DELETE FROM memory_approvals WHERE subject_id=? OR result_id=?', (row['id'], row['id'])).rowcount
            ref = {'current_state_claims': CLAIM_PREFIX, 'context_observations': OBSERVATION_PREFIX}.get(table)
            if ref:
                # Strings this item exposed to earlier Works are a derived copy of it.
                counts['exposures'] = counts.get('exposures', 0) + db.execute(
                    'DELETE FROM current_context_exposures WHERE source_ref=?', (ref + row['id'],)).rowcount
        if receipt['kind'] == 'line':
            line_id = json.loads(receipt['items_json']).get('line')
            protective_orders = db.execute('DELETE FROM line_protective_orders WHERE line_id=?', (line_id,)).rowcount
            if protective_orders:
                counts['line_protective_orders'] = protective_orders
            # #2138: the ledger keeps every read of a line, so deleting the line deletes them and its settled days.
            for table in ('line_ledger_reads', 'line_ledger_days', 'line_ledger_owner_flows'):
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                    deleted = db.execute(f'DELETE FROM {table} WHERE line_id=?', (line_id,)).rowcount
                    if deleted:
                        counts[table] = deleted
            # #1833: deleting a line erases its workspace and installed packages.  Review fix 6 on #1848: only once
            # this transaction has committed (``settle_workspaces``), so a delete that rolls back erases nothing and a
            # line whose files are gone is never undoable (its receipt is settled ``deleted`` first).
            counts[WORKSPACE_PENDING] = 1
        db.execute('UPDATE owner_state_receipts SET state=?,settled=?,counts_json=? WHERE id=?',
                   (final, now, json.dumps(counts, sort_keys=True), receipt_id))

    def _swap_counts(self, receipt_id, expected, counts):
        """Write ``counts`` only while the receipt's counts are still ``expected`` (as read); whether it was written."""
        with self.store.db() as db:
            return db.execute('UPDATE owner_state_receipts SET counts_json=? WHERE id=? AND counts_json=?',
                              (json.dumps(counts, sort_keys=True), receipt_id, expected)).rowcount == 1

    def settle_workspaces(self, receipt_id=None):
        """Erase the workspace of each deleted line whose deletion committed; the receipts settled.

        Runs after the delete's transaction (and again at service start and on the sweep, for a stop in between),
        outside any transaction.  What cannot be erased stays pending and is counted on the receipt, never counted
        as erased.  Task 5 on #1848: each receipt is first claimed by a conditional update on its pending counts,
        so of two settles at once only one erases and records the count; a claim older than
        ``WORKSPACE_CLAIM_SECONDS`` (its settle was cut off) is taken over.
        """
        from .line_workspace import WorkspaceNotErased, line_lock, remove
        with self.store.db() as db:
            query = "SELECT id,items_json,counts_json FROM owner_state_receipts WHERE kind='line' AND state='deleted' " \
                    'AND counts_json LIKE ?'
            args = ['%' + WORKSPACE_PENDING + '%']
            if receipt_id is not None:
                query += ' AND id=?'
                args.append(receipt_id)
            rows = db.execute(query, args).fetchall()
        settled = 0
        for row in rows:
            counts = json.loads(row['counts_json'] or '{}')
            if not counts.get(WORKSPACE_PENDING):
                continue
            line_id = json.loads(row['items_json']).get('line')
            # Review r5 on #1848: the claim and the erase hold the line's lock, under which a run of the line checks
            # the line and makes its workspace, so no run brings the files back between the two.
            with line_lock(self.store, line_id) if isinstance(line_id, str) else contextlib.nullcontext():
                settled += self._settle_workspace(row, counts, line_id, remove, WorkspaceNotErased)
        return settled

    def _forget_line_envs(self, line_id):
        import sqlite3
        try:
            with self.store.db() as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='line_workspace_envs'").fetchone():
                    db.execute('DELETE FROM line_workspace_envs WHERE line_id=?', (line_id,))
        except sqlite3.OperationalError as exc:
            raise OSError(str(exc)) from None   # the claim is released; a later settle tries again

    def _settle_workspace(self, row, counts, line_id, remove, not_erased):
        claim = counts.get(WORKSPACE_CLAIM)
        now = self.clock()
        if isinstance(claim, dict) and now - float(claim.get('at') or 0) < WORKSPACE_CLAIM_SECONDS:
            return 0
        claimed = {**counts, WORKSPACE_CLAIM: {'by': uuid.uuid4().hex, 'at': now}}
        if not self._swap_counts(row['id'], row['counts_json'], claimed):
            return 0
        held = json.dumps(claimed, sort_keys=True)
        final = {key: value for key, value in counts.items() if key != WORKSPACE_CLAIM}
        # Review r8 on #1848: what an earlier settle erased and recorded before it was cut off (the record of the
        # line's environments busy, say) is added to, never overwritten by what is left to erase now.
        earlier = int(counts.get('workspace_entries') or 0)
        try:
            final['workspace_entries'] = earlier + remove(self.store, line_id)
            # Review r6 on #1848: folders another process made while this erase went (which a run's check inside a
            # write transaction should exclude) are erased again; a run that checks later sees the erase pending.
            from .line_workspace import LINE_ID, ROOT
            valid = isinstance(line_id, str) and LINE_ID.match(line_id)
            base = os.path.join(os.path.realpath(self.store.root), ROOT, line_id) if valid else None
            for _again in range(3):
                if base is None or not os.path.lexists(base):
                    break
                final['workspace_entries'] += remove(self.store, line_id)
            else:
                if base is not None and os.path.lexists(base):
                    raise OSError('the workspace came back while it was erased')
            # Review r7 on #1848: the erased line's package environments leave the record too (a late install of
            # the line records nothing once its workspace is gone, ``Workspace.adopt``).
            if valid:
                self._forget_line_envs(line_id)
            final.pop(WORKSPACE_PENDING, None)
            final.pop('workspace_entries_left', None)
        except not_erased as exc:
            # Truthful: the receipt says what is left; the line stays out of use and unreachable.
            final['workspace_entries'] = int(final.get('workspace_entries') or 0) + exc.erased
            final['workspace_entries_left'] = exc.left
        except OSError:
            pass   # the claim is released; a later settle tries again
        return int(self._swap_counts(row['id'], held, final) and WORKSPACE_PENDING not in final)

    # -- reads ---------------------------------------------------------------
    def undoable(self, owner_id, limit=20, *, kind=None):
        """Forgets the owner can still undo, newest first, with what each covers (a private read for the AI)."""
        owner_key = self.store._memory_binding(owner_id)
        now = self.clock()
        out = []
        if int(limit) <= 0:
            return out
        with self.store.db() as db:
            # #367: every forget stays undoable (no window); a delete has no receipt in this state.
            query = 'SELECT * FROM owner_state_receipts WHERE owner_key=? AND state=? AND operation IN (?,?) '
            args = [owner_key, FORGOTTEN, *UNDOABLE_OPERATIONS]
            if kind is not None:
                query += 'AND kind=? '
                args.append(kind)
            # Apply the bound to eligible records, not newer unrelated or stale receipts.
            for receipt in db.execute(query + 'ORDER BY created DESC', args):
                entry = self._receipt(receipt)
                head = (json.loads(receipt['items_json']).get('rows') or [{}])[0]
                if receipt['kind'] == 'memory' and head.get('id'):
                    found = db.execute('SELECT memory_key,content FROM memories WHERE id=?', (head['id'],)).fetchone()
                    if found:
                        entry['item'] = {'memory_key': found['memory_key'], 'content': found['content']}
                elif receipt['kind'] == 'claim' and head.get('id'):
                    found = db.execute('SELECT predicate,value_json FROM current_state_claims WHERE id=?', (head['id'],)).fetchone()
                    if found:
                        entry['item'] = {'predicate': found['predicate'], 'value': json.loads(found['value_json']).get('value', '')}
                elif receipt['kind'] == 'procedure':
                    from .procedures import NOTES_SLOT, SKILL_PREFIX
                    items = json.loads(receipt['items_json'])
                    slot = str(items.get('slot') or '')
                    entry['item'] = ({'working_notes_version': items.get('version')} if slot == NOTES_SLOT
                                     # #1600: one version of an owner skill.
                                     else {'owner_skill': slot[len(SKILL_PREFIX):], 'version': items.get('version')}
                                     if slot.startswith(SKILL_PREFIX)
                                     else {'set': items.get('slot'), 'version': items.get('version')})
                elif receipt['kind'] == 'trust' and head.get('id'):
                    items = json.loads(receipt['items_json'])
                    try:
                        self._refuse_later_value(db, owner_key, 'trust', items, items['rows'])
                        _data, current = self._trust_row(db, head['id'])
                    except ForgetError:
                        continue
                    from . import trust_record
                    record = trust_record._normalised_hand(trust_record.connection(*head['id'].split('|')),
                                                           {**current, 'state': 'active'})
                    entry['item'] = {'ref': 'trust:' + head['id'], 'requires_owner_confirmation': True,
                                     'authority': {key: record[key] for key in ('money', 'rung', 'operations', 'seed_allowed')},
                                     'summary': trust_record.describe(record)}
                elif receipt['kind'] == 'message':
                    entry['item'] = {'messages': len(json.loads(receipt['items_json']).get('rows') or [])}
                elif receipt['kind'] == 'line':
                    entry['item'] = {'line': json.loads(receipt['items_json']).get('line'),
                                     'versions': len(json.loads(receipt['items_json']).get('rows') or [])}
                elif head.get('id'):
                    found = db.execute('SELECT source_kind FROM context_observations WHERE id=?', (head['id'],)).fetchone()
                    if found:
                        entry['item'] = {'kind': found['source_kind']}
                out.append(entry)
                if len(out) >= int(limit):
                    break
        return out

    def is_forgotten(self, owner_id, memory_key, content):
        """Whether this exact Memory value was forgotten (upkeep must not re-save it from a source Work)."""
        digest = self.store.memory_digest(memory_key, content)
        with self.store.db() as db:
            return db.execute('SELECT 1 FROM forgotten_values WHERE owner_key=? AND digest=?',
                              (self.store._memory_binding(owner_id), digest)).fetchone() is not None

    def restated(self, owner_id, memory_key, content):
        """The owner stated a forgotten value again through their AI: it is no longer withheld from upkeep."""
        digest = self.store.memory_digest(memory_key, content)
        with self.store.db() as db:
            db.execute('DELETE FROM forgotten_values WHERE owner_key=? AND digest=?', (self.store._memory_binding(owner_id), digest))

    def _receipt(self, row):
        rows = json.loads(row['items_json']).get('rows') or []
        return {'receipt': row['id'], 'operation': row['operation'], 'kind': row['kind'], 'state': row['state'],
                'items': len(rows), 'at': row['created'], 'undo_until': row['undo_until'], 'settled_at': row['settled'],
                'counts': json.loads(row['counts_json'] or '{}'), 'local_scope_only': True, 'outside_scope': OUTSIDE_SCOPE}
