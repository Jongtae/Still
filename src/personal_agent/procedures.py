"""PROC-MEM-01 (#1482, #1486): procedural memory as code, a verified function library per code-run secret set.

What worked once on a connection runs fast the next time.  The owner's AI saves
the functions it used in a ``code_run`` that served the request; the next request
that names the same secret set finds them listed in its context and importable in
its run (``code_run``), so the AI calls them instead of re-reading the vendor's
documentation.  This module stores, gates and lists them and never reads what they
are for.  Core code knows four facts only: a connection has a function library,
functions take arguments and build requests, state changes are approved per request
(``code_run``), and a save is outcome-gated: a Work's candidate becomes the set's
next version only when that Work reached its outcome (``settle``).

A function is a method, never a permission.  Every state-changing request it makes
still needs the owner's approval of exactly that request.

States: ``candidate`` (one Work's proposal, used only inside that Work),
``current`` (at most one per set), ``kept`` (earlier versions, the rollback targets)
and ``forgotten`` (removed by the owner through ``forget_record``; ``owner_forget``
owns the undo window and the purge).

STEADY-NOTES-01 (#19): one reserved owner-level slot, ``NOTES_SLOT``, keeps the
legacy versions of the owner's working-notes document. The #19 profile move
can still create its first version. Forgetting the current legacy version
through ``owner_forget`` puts the previous one back. No
secret set can name it (set names never hold ``:``), so no ``code_run`` imports it.

#798: the reserved prefix ``LINE_PREFIX`` holds the brief versions of entrusted lines
(``entrusted_lines``), saved through ``commit`` the same way and never proposed.

#1600: the reserved prefix ``SKILL_PREFIX`` holds the versions of the owner's own skills
(``owner_skills``): proposed by a Work (``propose(..., owner_skill=True)``) and saved by the
same ``settle`` when that Work ends with an answer, whatever its goal judgment (#2183): a method can be learned
well by a Work that did not meet its request.

#1616: the reserved prefix ``COMMITMENT_PREFIX`` holds the brief versions of a standing commitment
(``commitment_briefs``): one version per revision of the preparation rows that carry it, saved through
``commit_version`` inside the revision's own transaction and never proposed.

#1838: the reserved prefix ``TERMS_PREFIX`` holds the terms versions of an entrusted line (``line_terms``),
saved through ``commit_version`` and never proposed.
"""
import ast
import hashlib
import json
import re
import sqlite3
import time
import uuid

DDL = '''
CREATE TABLE IF NOT EXISTS procedure_versions(
  id TEXT PRIMARY KEY, slot TEXT NOT NULL, version INTEGER, state TEXT NOT NULL,
  source TEXT NOT NULL, digest TEXT NOT NULL, functions_json TEXT NOT NULL DEFAULT '[]',
  stats_json TEXT NOT NULL DEFAULT '{}', work_id TEXT, created REAL NOT NULL, saved REAL);
CREATE INDEX IF NOT EXISTS procedure_versions_slot ON procedure_versions(slot, state);
'''
CANDIDATE, CURRENT, KEPT = 'candidate', 'current', 'kept'
#: The bound of one library module, as the AI passes it to ``code_run``.
MAX_SOURCE_BYTES = 32 * 1024
#: Public functions one library may hold, and how many the context line names.
MAX_FUNCTIONS = 24
LISTED_FUNCTIONS = 12
#: The context line's bound per secret set.
LISTING_CHARS = 900
#: A candidate whose Work never reached its outcome is dropped after this long.
CANDIDATE_SECONDS = 7 * 86400
REF_PREFIX = 'procedure:'
#: #19: the reserved owner-level slot of the working-notes document (``api_requests.NAME`` never matches it).
NOTES_SLOT = 'owner:working-notes'
#: #798: the reserved prefix of an entrusted line's brief versions (``entrusted_lines.SLOT_PREFIX``).
LINE_PREFIX = 'line:'
#: #1600: the reserved prefix of an owner skill's versions (``owner_skills``); no secret set name holds ``:``.
SKILL_PREFIX = 'skill:'
#: #1616: the reserved prefix of a standing commitment's brief versions (``commitment_briefs``).
COMMITMENT_PREFIX = 'commitment:'
#: #1838: the reserved prefix of an entrusted line's terms versions (``line_terms``).
TERMS_PREFIX = 'terms:'
IDENTIFIER = re.compile(r'^[A-Za-z][A-Za-z0-9_]{0,63}$')


#: Runs in a row in which a function only failed before the listing flags it (the remote side may have changed).
RECENT_FAILURES = 2


def add_counts(previous, done, failed):
    """``[succeeded, failed]`` plus, while it lasts, the runs in a row in which the function only failed."""
    ok, bad, streak = (list(previous or []) + [0, 0, 0])[:3]
    ok, bad = ok + min(done, 10_000), bad + min(failed, 10_000)
    streak = 0 if done else streak + 1 if failed else streak
    return [ok, bad, streak] if streak else [ok, bad]


def is_counts(value):
    """#1600: whether a stats value is a function's call counts (``[succeeded, failed]`` and an optional streak)."""
    return (isinstance(value, list) and 2 <= len(value) <= 3
            and all(isinstance(item, int) and not isinstance(item, bool) for item in value))


def module_name(slot):
    """The importable module name of one secret set's library: ``lib_<set>``."""
    return 'lib_' + re.sub(r'[^a-z0-9]', '_', str(slot).lower())


def digest(source):
    return hashlib.sha256(source.encode('utf-8')).hexdigest()


def clean_functions(rows):
    """The listed functions of a library report: names, signatures and first docstring lines, bounded."""
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get('name'), str) or not IDENTIFIER.match(row['name']):
            continue
        out.append({'name': row['name'], 'signature': ' '.join(str(row.get('signature') or '()').split())[:200],
                    'doc': ' '.join(str(row.get('doc') or '').split())[:160]})
        if len(out) >= MAX_FUNCTIONS:
            break
    return out


def continued_work(db, work_id):
    """#764: the Work whose request ``work_id`` continues as a run of a preparation it set up, or None.

    A watch or follow-up the owner's AI set up runs under its own Work id, but it serves the same
    request, so the library that request proposed is its library too.  A look-back suggestion
    (``ORIGIN_DREAM``) was not made from its anchor's request and continues nothing.
    """
    from .preparations import ORIGIN_DREAM, preparation_of
    try:
        job = db.execute('SELECT request_key FROM jobs WHERE id=?', (work_id,)).fetchone()
        preparation_id = preparation_of(job['request_key']) if job else None
        row = (db.execute('SELECT created_from, origin FROM preparations WHERE id=?', (preparation_id,)).fetchone()
               if preparation_id else None)
    except sqlite3.OperationalError:  # a store without Works or preparations
        return None
    if row is None or not row['created_from'] or row['created_from'] == work_id or row['origin'] == ORIGIN_DREAM:
        return None
    return row['created_from']


def dropped(before, after):
    """#7: the function names of library ``before`` that library ``after`` no longer has, in ``before``'s order.

    A submitted library replaces the whole module (no merge).  #2330: one that leaves a function out without
    naming it as removed is not saved (``left_out``); the earlier version stays kept as the rollback target.
    """
    kept = {item['name'] for item in (after or {}).get('functions') or []}
    return [item['name'] for item in (before or {}).get('functions') or [] if item['name'] not in kept]


def removed_names(source):
    """#2330: the functions a library module says it drops on purpose: its literal ``REMOVED = ["name", ...]``."""
    try:
        body = ast.parse(source).body
    except (SyntaxError, ValueError, TypeError, RecursionError):
        return set()
    names = set()
    for node in body:
        if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'REMOVED' for target in node.targets) \
                and isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
            names = {item.value for item in node.value.elts if isinstance(item, ast.Constant) and isinstance(item.value, str)}
    return names


def left_out(before, after):
    """#2330: the functions library ``after`` drops from ``before`` without saying so (``removed_names``)."""
    named = removed_names((after or {}).get('source') or '')
    return [name for name in dropped(before, after) if name not in named]


def commit_version(db, slot, source, *, now, work_id=None, stats=None):
    """Save ``source`` as ``slot``'s next current version inside the caller's transaction ``db``; the previous
    current one is kept.  Returns the saved row (``ProcedureLibrary._row``)."""
    row_id = str(uuid.uuid4())
    version = ProcedureLibrary._next_version(db, slot)
    db.execute("UPDATE procedure_versions SET state=? WHERE slot=? AND state=?", (KEPT, slot, CURRENT))
    db.execute('INSERT INTO procedure_versions(id,slot,version,state,source,digest,functions_json,stats_json,work_id,created,saved) '
               'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
               (row_id, slot, version, CURRENT, source, digest(source), '[]', json.dumps(stats or {}, sort_keys=True),
                work_id, now, now))
    return ProcedureLibrary._row(db.execute('SELECT * FROM procedure_versions WHERE id=?', (row_id,)).fetchone())


class ProcedureLibrary:
    def __init__(self, store, clock=time.time):
        self.store, self.clock = store, clock
        with store.db() as db:
            db.executescript(DDL)

    @staticmethod
    def _row(row):
        if row is None:
            return None
        return {'id': row['id'], 'slot': row['slot'], 'version': row['version'], 'state': row['state'],
                'source': row['source'], 'digest': row['digest'], 'functions': json.loads(row['functions_json'] or '[]'),
                'stats': json.loads(row['stats_json'] or '{}'), 'work_id': row['work_id'], 'saved': row['saved']}

    def current(self, slot, db=None):
        if db is None:
            with self.store.db() as db:
                return self.current(slot, db)
        return self._row(db.execute("SELECT * FROM procedure_versions WHERE slot=? AND state=?", (slot, CURRENT)).fetchone())

    def for_run(self, slot, work_id):
        """What a run of ``work_id`` imports for ``slot``: this Work's own candidate, else the candidate of the
        Work whose preparation it runs (#764), else the current version."""
        with self.store.db() as db:
            row = db.execute("SELECT * FROM procedure_versions WHERE slot=? AND state=? AND work_id=? ORDER BY created DESC",
                             (slot, CANDIDATE, work_id)).fetchone()
            current = self.current(slot, db)
            return self._row(row) or self._inherited(db, slot, work_id, current) or current

    def _inherited(self, db, slot, work_id, current):
        """#764: the candidate of the Work ``work_id`` continues, unless a newer version was saved since."""
        origin = continued_work(db, work_id)
        row = origin and db.execute("SELECT * FROM procedure_versions WHERE slot=? AND state=? AND work_id=?",
                                    (slot, CANDIDATE, origin)).fetchone()
        if not row or current is not None and (current['saved'] or 0) >= row['created']:
            return None
        return self._row(row)

    def propose(self, work_id, slot, source, functions, *, stats=None, owner_skill=False):
        """Keep ``source`` as this Work's candidate for ``slot`` (replacing an earlier one); returns its id.

        ``owner_skill`` (#1600): ``slot`` is an owner skill's (``SKILL_PREFIX``), and only then may it be;
        ``stats`` is the candidate's small metadata (an owner skill's provenance).
        """
        if (slot == NOTES_SLOT or str(slot).startswith(LINE_PREFIX) or str(slot).startswith(COMMITMENT_PREFIX)
                or str(slot).startswith(TERMS_PREFIX) or str(slot).startswith(SKILL_PREFIX) != owner_skill):
            raise ValueError('reserved procedure slot')
        now = self.clock()
        row_id = str(uuid.uuid4())
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            db.execute("DELETE FROM procedure_versions WHERE state=? AND created<?", (CANDIDATE, now - CANDIDATE_SECONDS))
            db.execute("DELETE FROM procedure_versions WHERE state=? AND slot=? AND work_id=?", (CANDIDATE, slot, work_id))
            db.execute('INSERT INTO procedure_versions(id,slot,version,state,source,digest,functions_json,stats_json,work_id,created) '
                       'VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (row_id, slot, None, CANDIDATE, source, digest(source), json.dumps(clean_functions(functions)),
                        json.dumps(stats or {}, sort_keys=True), work_id, now))
        return row_id

    def record_calls(self, row_id, calls):
        """Add one run's per-function ``[succeeded, failed]`` call counts to a version's stats."""
        if not isinstance(calls, dict) or not calls:
            return
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            found = db.execute('SELECT stats_json FROM procedure_versions WHERE id=?', (row_id,)).fetchone()
            if found is None:
                return
            stats = json.loads(found['stats_json'] or '{}')
            for name, counts in list(calls.items())[:MAX_FUNCTIONS]:
                if not isinstance(name, str) or not IDENTIFIER.match(name) or not isinstance(counts, list) or len(counts) != 2:
                    continue
                done, failed = (max(0, int(value)) if isinstance(value, int) and not isinstance(value, bool) else 0
                                for value in counts)
                stats[name] = add_counts(stats.get(name), done, failed)
            db.execute('UPDATE procedure_versions SET stats_json=? WHERE id=?', (json.dumps(stats, sort_keys=True), row_id))

    def settle(self, work_id, reached, *, hold_skills=False):
        """Commit the candidates of ``work_id``, which ended with an answer; returns the newly saved versions.

        #2183: its owner skills are committed whether or not it ``reached`` its outcome.  Its function
        libraries are committed only when it did; otherwise they stay usable by a
        continuation of the same Work (an approval, a sign-in, a run of a preparation it set up)
        and are dropped after ``CANDIDATE_SECONDS``.  A preparation run that reached its outcome
        also commits the candidates of the Work that set it up, for the sets it has none of its
        own (#764).  A candidate identical to the current version only adds its counts.
        ``hold_skills`` (#1601, owner replay on): this Work's owner skill candidates stay candidates
        for the night's replay check, which later saves one with ``settle_candidate``.
        """
        now = self.clock()
        saved = []
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            candidates = [self._row(row) for row in db.execute(
                "SELECT * FROM procedure_versions WHERE state=? AND work_id=? ORDER BY created", (CANDIDATE, work_id))
                if reached or row['slot'].startswith(SKILL_PREFIX)]
            origin = continued_work(db, work_id) if reached else None
            if origin:
                # ``propose`` keeps one candidate per Work and set; this run's own one wins.
                own = {row['slot'] for row in candidates}
                for slot in [row['slot'] for row in db.execute("SELECT DISTINCT slot FROM procedure_versions "
                                                               "WHERE state=? AND work_id=?", (CANDIDATE, origin))]:
                    # An owner skill is saved by its own Work's end (#2183), never by a run that continues it.
                    inherited = None if slot in own or slot.startswith(SKILL_PREFIX) else self._inherited(db, slot, work_id, self.current(slot, db))
                    if inherited:
                        candidates.append(inherited)
            for candidate in candidates:
                if hold_skills and candidate['slot'].startswith(SKILL_PREFIX):
                    continue
                row = self._commit(db, candidate, now)
                if row:
                    saved.append(row)
        return saved

    def _commit(self, db, candidate, now):
        """Make ``candidate`` its slot's current version (the earlier one kept); returns the saved row or None."""
        current = self.current(candidate['slot'], db)
        if current is not None and current['digest'] == candidate['digest']:
            stats = current['stats']
            for name, counts in candidate['stats'].items():
                if not is_counts(counts):   # #1600: provenance metadata, not call counts
                    continue
                stats[name] = add_counts(stats.get(name), counts[0], counts[1])
            db.execute('UPDATE procedure_versions SET stats_json=? WHERE id=?', (json.dumps(stats, sort_keys=True), current['id']))
            db.execute('DELETE FROM procedure_versions WHERE id=?', (candidate['id'],))
            return None
        if left_out(current, candidate):
            # #2330: another request saved a function since this module was checked; it stays a candidate and nothing is lost.
            return None
        version = self._next_version(db, candidate['slot'])
        db.execute("UPDATE procedure_versions SET state=? WHERE slot=? AND state=?", (KEPT, candidate['slot'], CURRENT))
        db.execute('UPDATE procedure_versions SET state=?,version=?,saved=? WHERE id=?', (CURRENT, version, now, candidate['id']))
        return {'slot': candidate['slot'], 'version': version, 'ref': REF_PREFIX + candidate['id'],
                'functions': [item['name'] for item in candidate['functions']],
                'dropped': dropped(current, candidate)}

    def candidate(self, row_id, db=None):
        """#1601: one candidate row by id, or None when it is no longer a candidate."""
        if db is None:
            with self.store.db() as db:
                return self.candidate(row_id, db)
        return self._row(db.execute('SELECT * FROM procedure_versions WHERE id=? AND state=?', (row_id, CANDIDATE)).fetchone())

    def settle_candidate(self, row_id):
        """#1601: save one held owner-skill candidate as current (replay's verdict); returns the saved row or None."""
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            candidate = self.candidate(row_id, db)
            if candidate is None:
                return None
            return self._commit(db, candidate, self.clock())

    @staticmethod
    def _next_version(db, slot):
        return (db.execute('SELECT MAX(version) AS v FROM procedure_versions WHERE slot=?', (slot,)).fetchone()['v'] or 0) + 1

    def commit(self, slot, source, *, work_id=None, stats=None, db=None):
        """#19: save ``source`` as ``slot``'s next current version at once; the previous current one is kept.

        For a slot whose revisions the host has already validated (``NOTES_SLOT``): no candidate
        stage.  ``stats`` is the version's small metadata (for the notes, the one-line change).
        Inside the caller's transaction when ``db`` is given.  Returns the saved row.
        """
        if db is None:
            with self.store.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return self.commit(slot, source, work_id=work_id, stats=stats, db=conn)
        return commit_version(db, slot, source, now=self.clock(), work_id=work_id, stats=stats)

    def forgotten_digest(self, slot, value_digest):
        """Whether a version of ``slot`` with this digest was forgotten and not yet purged (never re-saved by the host)."""
        with self.store.db() as db:
            return db.execute('SELECT 1 FROM procedure_versions WHERE slot=? AND digest=? AND state=?',
                              (slot, value_digest, 'forgotten')).fetchone() is not None

    def remove_slot(self, slot):
        """A removed secret set keeps no library."""
        with self.store.db() as db:
            db.execute('DELETE FROM procedure_versions WHERE slot=?', (slot,))

    def listing(self, slot):
        """The context text of a set's current library, or ''."""
        try:
            current = self.current(slot)
        except Exception:
            return ''
        if current is None:
            return ''
        parts, docs = [], []
        for item in current['functions'][:LISTED_FUNCTIONS]:
            done, failed, streak = (list(current['stats'].get(item['name']) or []) + [0, 0, 0])[:3]
            counts = f' [{done} ok, {failed} failed]' if done or failed else ''
            if streak >= RECENT_FAILURES:
                # A remote API that changed shows here before the worker relies on the function again.
                counts += f' [failed in the last {streak} runs in a row: check the documentation and fix it before relying on it]'
            parts.append(f"{item['name']}{item['signature']}{counts}")
            docs.append(f" - {item['doc']}" if item['doc'] else '')
        more = len(current['functions']) - LISTED_FUNCTIONS
        # Live 2026-10-14: a worker read the saved functions (one lookup) as all the set can do and told the
        # owner orders were not possible.  They are what worked before, not a limit.
        head = (f"saved functions v{current['version']} (import {module_name(slot)}; ref {REF_PREFIX}{current['id']}; "
                "what worked before, not a limit on what this set can do - write code for anything else): ")
        tail = f'; and {more} more' if more > 0 else ''
        # #1513: every listed function's name and signature first; descriptions only in the room left, in
        # order.  Cutting the joined text dropped the later functions' signatures, and a worker called one
        # without its required argument in every attempt.
        room = LISTING_CHARS - len(head + '; '.join(parts) + tail)
        for index, doc in enumerate(docs):
            if doc and len(doc) <= room:
                parts[index] += doc
                room -= len(doc)
        text = head + '; '.join(parts) + tail
        return text if len(text) <= LISTING_CHARS else text[:LISTING_CHARS - 1] + '…'
