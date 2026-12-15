"""Decision records and outcome-backed working lessons for entrusted lines (#1284).

The run reports the outcome and proposes the lesson. Still stores the reports
and checks their citations. Lesson content and undo remain in canonical Memory.

#1696: a decision row is the basis of the orders its Work sent. The link is the
Work id: ``line_decisions.work_id`` equals the ``work_id`` in the evidence of that
Work's ``api_dispatch`` events; there is no separate order field.

#1796: a decision may declare what it rests on (``premises``: exact Memory rows, an ATMS-style label), when it
holds (``valid_while``) and when to look at it again (``review_when``). Its validity is a separate axis from its
settlement: ``active``; ``stale``, computed when a declared premise no longer holds (never stored, so an undo
restores ``active``); ``superseded`` or ``invalidated``, stored only by a later ``decide`` of the owner's AI that
cites it (ADR status rule). Still never sets those on its own, and no validity state touches a row, a schedule,
an owner root, an approval, payment state or an effect.
"""

import json
import math
import re
import sqlite3
import uuid
from datetime import datetime, timezone

from . import owner_model as om
from . import premise_changes
from .entrusted_lines import LineRefusal, excerpt
from .messages import msg

PENDING, SETTLED, UNSETTLEABLE = 'pending', 'settled', 'unsettleable'
#: #1796: a decision with no expectation to settle (it only cites an earlier one).
RECORDED = 'recorded'
#: #1796: validity, separate from settlement. ``STALE`` is computed, never stored.
ACTIVE, STALE, INVALIDATED, SUPERSEDED = 'active', 'stale', 'invalidated', 'superseded'
CITES = (('supersedes', SUPERSEDED), ('invalidates', INVALIDATED))
VALIDITY_CHARS = 300
RECALL_STALE, STALE_KEYS = 5, 5
MATCHED = ('yes', 'no', 'unclear')
MAX_RUN_DECISIONS = 10
MAX_LINE_DECISIONS = 100
SETTLE_ATTEMPTS = 3
SUBJECT_CHARS, CLAIM_CHARS, EXPECTATION_CHARS = 120, 600, 300
CHECK_CHARS, OUTCOME_CHARS, REASON_CHARS = 600, 600, 300
ADD_STRENGTH = 2
RECALL_DUE, RECALL_SETTLED, RECALL_CROSS, RECALL_CHARS = 5, 5, 3, 3000
#: #1384: how many pending decision ids a refused ``settle`` names.
PENDING_SHOWN = 5
ORIGIN_LINE_OUTCOMES = 'line-outcomes'

DDL = '''
CREATE TABLE IF NOT EXISTS line_decisions(
  id TEXT PRIMARY KEY, line_id TEXT NOT NULL, work_id TEXT NOT NULL,
  made_at REAL NOT NULL, subject TEXT NOT NULL, claim TEXT NOT NULL, expectation TEXT NOT NULL,
  settle_after REAL NOT NULL, check_plan TEXT NOT NULL, lessons_applied TEXT NOT NULL,
  state TEXT NOT NULL, outcome TEXT, matched TEXT, resolved_at REAL, settled_at REAL,
  settle_work_id TEXT, reason TEXT, attempts INTEGER NOT NULL DEFAULT 0,
  premises TEXT, valid_while TEXT, review_when TEXT, validity TEXT NOT NULL DEFAULT 'active',
  validity_by TEXT, validity_at REAL);
CREATE INDEX IF NOT EXISTS line_decisions_state ON line_decisions(line_id, state, made_at);
CREATE TABLE IF NOT EXISTS lesson_strength(
  lesson_key TEXT PRIMARY KEY, strength INTEGER NOT NULL, line_id TEXT NOT NULL,
  decisions TEXT NOT NULL, updated REAL NOT NULL);
'''


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _refusal(code, key, **values):
    """A refusal whose text names the field and the rule, so one retry can fix the call (#1309)."""
    return LineRefusal(code, message='lines.refused_' + key, values=values)


def _invalid(key, **values):
    return _refusal('line_decision_invalid', key, **values)


def _required(action, fields):
    missing = [name for name, value in fields if not value]
    if missing:
        raise _invalid('decision_required', action=action, fields=', '.join(missing))


def _iso(stamp, rounded=math.floor):
    try:
        return datetime.fromtimestamp(rounded(stamp), timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return str(stamp)


def _timestamp(value, field):
    try:
        stamp = float(_text(value))
    except ValueError:
        try:
            moment = datetime.fromisoformat(_text(value))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            stamp = moment.timestamp()
        except (ValueError, OverflowError, OSError):
            raise _invalid('decision_time', field=field) from None
    if not math.isfinite(stamp):
        raise _invalid('decision_time', field=field)
    return stamp


def _missing_columns(db):
    """``(name, definition)`` of the DDL's ``line_decisions`` columns a store made before them lacks (#1796).

    The DDL is the one source: it is read back from an in-memory database, so a new column needs no second list.
    """
    have = {item[1] for item in db.execute('PRAGMA table_info(line_decisions)')}
    model = sqlite3.connect(':memory:')
    try:
        model.executescript(DDL)
        columns = model.execute('PRAGMA table_info(line_decisions)').fetchall()
    finally:
        model.close()
    return [(name, kind + (' NOT NULL' if notnull else '') + (f' DEFAULT {default}' if default is not None else ''))
            for _cid, name, kind, notnull, default, _pk in columns if name not in have]


def _row(row):
    if not row:
        return None
    premises = row['premises'] if 'premises' in row.keys() else None
    return {**row, 'lessons_applied': json.loads(row['lessons_applied']),
            'premises': json.loads(premises) if premises is not None else None}


class LineDecisions:
    def __init__(self, store, clock):
        self.store, self.clock = store, clock
        with store.db() as db:
            db.executescript(DDL)
            for name, definition in _missing_columns(db):
                try:
                    db.execute(f'ALTER TABLE line_decisions ADD COLUMN {name} {definition}')
                except sqlite3.OperationalError:
                    # Another instance may have added it first; anything else is a real failure.
                    if name not in {item[1] for item in db.execute('PRAGMA table_info(line_decisions)')}:
                        raise

    def get(self, decision_id):
        with self.store.db() as db:
            return _row(db.execute('SELECT * FROM line_decisions WHERE id=?', (decision_id,)).fetchone())

    def line_rows(self, line_id):
        with self.store.db() as db:
            return [_row(row) for row in db.execute(
                'SELECT * FROM line_decisions WHERE line_id=? ORDER BY made_at,rowid', (line_id,))]

    def strength(self, lesson_key):
        with self.store.db() as db:
            row = db.execute('SELECT strength FROM lesson_strength WHERE lesson_key=?', (lesson_key,)).fetchone()
            return row['strength'] if row else None

    def lesson_line(self, lesson_key):
        with self.store.db() as db:
            row = db.execute('SELECT line_id FROM lesson_strength WHERE lesson_key=?', (lesson_key,)).fetchone()
            return row['line_id'] if row else None

    @staticmethod
    def _record(db, work_id, tool, now, **evidence):
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work_id, tool, 'succeeded', json.dumps({'evidence': evidence}), now))

    def validity(self, decision_id, as_of):
        """#1796: ``{'state'}`` of one decision ``as_of``; a stale one names its ``changed`` keys, an ended one ``by``."""
        with self.store.db() as db:
            row = _row(db.execute('SELECT * FROM line_decisions WHERE id=?', (decision_id,)).fetchone())
            if row is None:
                return None
            return self._validity(db, row, as_of)

    @staticmethod
    def _validity(db, row, as_of):
        ended = row['validity'] != ACTIVE and row['validity_at'] is not None and row['validity_at'] <= as_of
        if ended:
            return {'state': row['validity'], 'by': row['validity_by']}
        changed = premise_changes.changed_keys(db, row['premises'], as_of)
        return {'state': STALE, 'changed': changed} if changed else {'state': ACTIVE}

    @staticmethod
    def _cited(db, line_id, args, redact):
        """``[(id, validity)]`` the call cites; each an active decision of this line, never the same id twice."""
        cited = [(_text(args.get(name)), state) for name, state in CITES if _text(args.get(name))]
        ids = [ref for ref, _state in cited]
        for ref in ids:
            row = db.execute('SELECT validity FROM line_decisions WHERE id=? AND line_id=?', (ref, line_id)).fetchone()
            if row is None or row['validity'] != ACTIVE or ids.count(ref) > 1:
                raise _refusal('line_decision_cited', 'line_decision_cited', sent=excerpt(redact(', '.join(ids)), 120))
        return cited

    def decide(self, line_id, work_id, args, redact):
        subject, claim, expectation, check, valid_while, review_when = (
            redact(_text(args.get(field)))[:limit] for field, limit in (
                ('about', SUBJECT_CHARS), ('claim', CLAIM_CHARS),
                ('expectation', EXPECTATION_CHARS), ('check', CHECK_CHARS),
                ('valid_while', VALIDITY_CHARS), ('review_when', VALIDITY_CHARS)))
        # #1384: ``about`` is only a short label, so a call without one takes the start of its claim.
        defaulted = not subject and bool(claim)
        if defaulted:
            subject = excerpt(claim, SUBJECT_CHARS)
        # #1796: a decision that only cites an earlier one (it was wrong, or still holds) may have nothing to settle.
        citing = any(_text(args.get(name)) for name, _state in CITES)
        recorded = citing and not expectation and not _text(args.get('settle_after'))
        _required('decide', (('claim', claim),) if recorded else (
            ('claim', claim), ('expectation', expectation), ('settle_after', _text(args.get('settle_after')))))
        settle_after = None if recorded else _timestamp(args.get('settle_after'), 'settle_after')

        refs = re.findall(r'[^,\s]+', _text(args.get('lessons_applied')))
        lessons = om.WorkingLessons(self.store, self.clock) if refs else None
        decision = str(uuid.uuid4())
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            now = self.clock()
            normalized = settle_after is not None and settle_after <= now
            if normalized:
                settle_after = math.floor(now) + 1
            # The Evidence survives row rotation, so the Work's budget does too.
            count = db.execute("SELECT COUNT(*) FROM tool_events WHERE job_id=? AND tool='line_decision'",
                               (work_id,)).fetchone()[0]
            if count >= MAX_RUN_DECISIONS:
                raise LineRefusal('line_decision_limit')
            by_ref = {lesson[key]: lesson['id'] for lesson in lessons.current(db)
                      for key in ('ref', 'key', 'id')} if lessons else {}
            applied = list(dict.fromkeys(by_ref[ref] for ref in refs if ref in by_ref))
            cited = self._cited(db, line_id, args, redact)
            names = args.get('premises')
            if not _text(names):
                # A decision that replaces one keeps resting on what it rested on, re-linked to the current values.
                carried = [key for ref, validity in cited if validity == SUPERSEDED
                           for key in json.loads(db.execute('SELECT premises FROM line_decisions WHERE id=?',
                                                            (ref,)).fetchone()['premises'] or 'null') or {}]
                names = ', '.join(dict.fromkeys(carried)) if carried else names
            label, unknown = premise_changes.declare(db, 'line:' + line_id, work_id, names, now,
                                                     decision=decision)
            state = RECORDED if recorded else PENDING
            db.execute(
                'INSERT INTO line_decisions(id,line_id,work_id,made_at,subject,claim,expectation,settle_after,'
                'check_plan,lessons_applied,state,premises,valid_while,review_when) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (decision, line_id, work_id, now, subject, claim, expectation, now if recorded else settle_after,
                 check, json.dumps(applied), state, None if label is None else json.dumps(label),
                 valid_while or None, review_when or None))
            for ref, validity in cited:
                db.execute("UPDATE line_decisions SET validity=?,validity_by=?,validity_at=? WHERE id=? AND validity='active'",
                           (validity, decision, now, ref))
            # #1618: only a decision still waiting for its check time is kept out of rotation. An
            # overdue one rotates by age like a closed one; keeping every pending row let the
            # unsettled ones fill the line and push out the settled outcomes learning cites.
            # #1696: nor is a decision whose Work placed an order Still observed sent: its row is that
            # order's basis. The link is the shared Work id (``api_dispatch`` evidence ``work_id``).
            # The cap counts only the rows that can rotate, so kept rows never shrink the room left
            # for the settled outcomes learning cites.
            rotatable = ('FROM line_decisions WHERE line_id=? AND NOT (state=? AND settle_after>?) AND work_id NOT IN ('
                         "SELECT json_extract(detail,'$.evidence.work_id') FROM tool_events "
                         "WHERE tool='api_dispatch' AND status='observed' "
                         "AND json_extract(detail,'$.evidence.work_id') IS NOT NULL)")
            excess = db.execute(f'SELECT COUNT(*) {rotatable}', (line_id, PENDING, now)).fetchone()[0]
            if excess > MAX_LINE_DECISIONS:
                db.execute(f'DELETE FROM line_decisions WHERE id IN (SELECT id {rotatable} ORDER BY made_at,rowid LIMIT ?)',
                           (line_id, PENDING, now, excess - MAX_LINE_DECISIONS))
            self._record(db, work_id, 'line_decision', now, line_id=line_id,
                         decision=decision, lessons_applied=applied,
                         **{name: ref for (ref, validity) in cited for name, state in CITES if state == validity})
        notes = []
        if defaulted:
            notes.append(msg('lines.decide_about_defaulted', about=subject))
        if normalized:
            notes.append(msg('lines.decision_settle_after_normalized', when=_iso(settle_after)))
        return {'decision': decision, 'state': state,
                **({'premises_unknown': unknown} if unknown else {}),
                **({'settle_after': settle_after, 'settle_after_normalized': True} if normalized else {}),
                **({'note': ' '.join(notes)} if notes else {})}

    @staticmethod
    def _pending_ids(db, line_id):
        """The ids a ``settle`` can still use, earliest check time first, each with that time."""
        rows = db.execute('SELECT id,settle_after FROM line_decisions WHERE line_id=? AND state=? '
                          'ORDER BY settle_after,rowid LIMIT ?', (line_id, PENDING, PENDING_SHOWN))
        return ', '.join(f'{row["id"]} ({_iso(row["settle_after"], math.ceil)})' for row in rows) or msg('label.none')

    def settle(self, line_id, work_id, args, redact):
        decision = _text(args.get('decision'))
        outcome = redact(_text(args.get('outcome')))[:OUTCOME_CHARS]
        reason = redact(_text(args.get('unsettleable')))[:REASON_CHARS]
        matched = args.get('matched')
        _required('settle', (('decision', decision),))
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            now = self.clock()
            row = db.execute('SELECT * FROM line_decisions WHERE id=? AND line_id=?',
                             (decision, line_id)).fetchone()
            if row is None:
                raise _refusal('line_decision_unknown', 'line_decision_unknown',
                               sent=excerpt(redact(decision), 60), pending=self._pending_ids(db, line_id))
            if row['state'] != PENDING:
                # Idempotent (RFC 9110 9.2.2): repeating a completed settle returns the recorded state, writes nothing.
                return {'decision': decision, 'state': row['state'], 'already_settled': True,
                        'recorded_outcome': row['outcome'] or row['reason'] or '', 'recorded_matched': row['matched'],
                        'note': msg('lines.settle_already_recorded', sent=row['id'], state=row['state'],
                                    at=_iso(row['settled_at']) if row['settled_at'] is not None else '-',
                                    pending=self._pending_ids(db, line_id))}
            if now < row['settle_after']:
                raise _refusal('line_decision_not_due', 'line_decision_not_due',
                               due=_iso(row['settle_after'], math.ceil))
            if reason:
                if outcome:  # the outcome text the run wrote is its reason; matched/observed_at are ignored
                    reason = f'{reason} ({outcome})' if outcome not in reason else reason
                    reason = reason[:REASON_CHARS]
                attempts = row['attempts'] + 1
                state = UNSETTLEABLE if attempts >= SETTLE_ATTEMPTS else PENDING
                db.execute('UPDATE line_decisions SET state=?,reason=?,attempts=?,settled_at=?,settle_work_id=? '
                           'WHERE id=?', (state, reason, attempts, now if state == UNSETTLEABLE else None,
                                          work_id, decision))
            else:
                _required('settle', (('outcome', outcome), ('matched', matched)))
                if matched not in MATCHED:
                    raise _invalid('decision_matched')
                observed = args.get('observed_at')
                resolved_at = now if observed in (None, '') else _timestamp(observed, 'observed_at')
                if not row['made_at'] <= resolved_at <= now:
                    raise _invalid('decision_observed_window',
                                   made=_iso(row['made_at'], math.ceil), now=_iso(now))
                state = SETTLED
                db.execute('UPDATE line_decisions SET state=?,outcome=?,matched=?,resolved_at=?,settled_at=?,'
                           'settle_work_id=?,reason=NULL WHERE id=?',
                           (state, outcome, matched, resolved_at, now, work_id, decision))
            self._record(db, work_id, 'line_settlement', now, line_id=line_id, decision=decision, state=state)
        return {'decision': decision, 'state': state}

    @staticmethod
    def _lesson_ops(raw):
        def invalid(key, **values):
            return _refusal('line_lesson_invalid', 'lesson_' + key, **values)
        try:
            ops = json.loads(raw)
        except (TypeError, ValueError, RecursionError):
            raise invalid('json') from None
        if not isinstance(ops, list):
            raise invalid('json')
        if not 0 < len(ops) <= om.MAX_LESSON_OPS:
            raise invalid('count', max=om.MAX_LESSON_OPS)
        for index, item in enumerate(ops):
            if not isinstance(item, dict):
                raise invalid('object', index=index)
            op = item.get('op')
            if op not in ('add', 'edit', 'agree', 'downvote'):
                raise invalid('op', index=index)
            if op != 'add' and not _text(item.get('id')):
                raise invalid('id', index=index)
            if op in ('add', 'edit') and not 0 < len(_text(item.get('text'))) <= om.POINT_CHARS:
                raise invalid('text', index=index, max=om.POINT_CHARS)
            if 'why' in item and (not isinstance(item['why'], str) or len(item['why']) > om.CHANGE_CHARS):
                raise invalid('why', index=index, max=om.CHANGE_CHARS)
        return ops

    @staticmethod
    def _citations(db, line_id, ops):
        settled = dict(db.execute('SELECT id,settle_work_id FROM line_decisions WHERE line_id=? AND state=?',
                                  (line_id, SETTLED)))
        for index, item in enumerate(ops):
            cited = item.get('decisions')
            if (not isinstance(cited, list) or not cited
                    or any(not isinstance(ref, str) or ref not in settled for ref in cited)):
                raise _refusal('line_lesson_uncited', 'line_lesson_uncited', index=index)
        return settled

    def learn(self, line_id, work_id, args):
        ops = self._lesson_ops(args.get('lessons'))
        with self.store.db() as db:
            self._citations(db, line_id, ops)
        lessons = om.WorkingLessons(self.store, self.clock)
        if not lessons.migrated():
            lessons.migrate()

        applied, dropped, strengths = [], [], {}
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.store.require_read_checkpoint_writer(db)
            settled = self._citations(db, line_id, ops)
            now = self.clock()
            for item in ops:
                change, refused, strength = self._apply_lesson(db, lessons, line_id, work_id, item, settled, now)
                if change:
                    applied.append(change)
                    strengths[change['id']] = strength
                else:
                    dropped.extend(refused)
            if not applied:
                reasons = ', '.join(dict.fromkeys(item['reason'] for item in dropped))
                raise LineRefusal('line_lesson_refused', message='lines.refused_line_lesson_refused',
                                  values={'detail': reasons})
            self._record(db, work_id, 'line_lesson', now, line_id=line_id,
                         decisions=list(dict.fromkeys(ref for item in ops for ref in item['decisions'])),
                         lessons=applied)
        return {'applied': applied, 'dropped': dropped, 'strength': strengths}

    @staticmethod
    def _apply_lesson(db, lessons, line_id, work_id, item, settled, now):
        op = item['op']
        ident = '' if op == 'add' else _text(item['id'])
        current = {lesson['id']: lesson for lesson in lessons.current(db)}
        target = current.get(ident)
        strength = ADD_STRENGTH
        if op != 'add':
            if target is None:
                return None, [om._lesson_drop(op, 'lesson-changed')], None
            prior = db.execute('SELECT strength FROM lesson_strength WHERE lesson_key=?',
                               (target['key'],)).fetchone()
            strength = prior['strength'] if prior else ADD_STRENGTH
            if op == 'downvote':
                strength -= 3 if len(current) >= om.LESSONS_MAX else 1
            else:
                strength += 1

        decisions = list(dict.fromkeys(item['decisions']))
        memory_op = {'add': 'add', 'edit': 'update'}.get(op)
        # Outcomes may rewrite or end only the lessons they wrote. A lesson saved another way
        # (owner feedback, self-review) only gathers its strength count here.
        outcome_lesson = target is None or target.get('origin') == ORIGIN_LINE_OUTCOMES
        if op == 'edit' and not outcome_lesson:
            return None, [om._lesson_drop(op, 'lesson-not-from-outcomes')], None
        if strength <= 0:
            strength = 0
            memory_op = 'remove' if outcome_lesson else None
        if memory_op:
            removing = memory_op == 'remove'
            operation = {'op': memory_op, 'id': ident,
                         'text': '' if removing else _text(item.get('text')),
                         'why': '' if removing else _text(item.get('why')),
                         'reason': msg('lines.lesson_outcomes_contradicted') if removing else ''}
            result = lessons.apply([operation], work_id, origin=ORIGIN_LINE_OUTCOMES,
                                   sources=[settled[ref] for ref in decisions], db=db, saved_at=now)
            if not result['applied']:
                return None, result['dropped'], None
            [change] = result['applied']
        else:
            change = {'op': op, 'id': ident, 'memory_id': target['memory_id']}

        key = om.LESSONS_PREFIX + change['id']
        if memory_op == 'remove':
            db.execute('DELETE FROM lesson_strength WHERE lesson_key=?', (key,))
        else:
            db.execute('INSERT INTO lesson_strength(lesson_key,strength,line_id,decisions,updated) VALUES (?,?,?,?,?) '
                       'ON CONFLICT(lesson_key) DO UPDATE SET strength=excluded.strength,line_id=excluded.line_id,'
                       'decisions=excluded.decisions,updated=excluded.updated',
                       (key, strength, line_id, json.dumps(decisions), now))
        return change, [], max(0, strength)

    def recall_text(self, line_id, as_of):
        with self.store.db() as db:
            pending = db.execute(
                'SELECT * FROM line_decisions WHERE line_id=? AND made_at<=? AND '
                '(state=? OR (state=? AND resolved_at>?) OR (state=? AND settled_at>?)) ORDER BY made_at,rowid',
                (line_id, as_of, PENDING, SETTLED, as_of, UNSETTLEABLE, as_of)).fetchall()
            settled = db.execute(
                'SELECT * FROM line_decisions WHERE line_id=? AND state=? AND made_at<=? AND resolved_at<=? '
                'ORDER BY resolved_at DESC,settled_at DESC,rowid DESC LIMIT ?',
                (line_id, SETTLED, as_of, as_of, RECALL_SETTLED)).fetchall()
            has_records = pending or settled or db.execute(
                'SELECT 1 FROM line_decisions WHERE line_id=? AND made_at<=? LIMIT 1', (line_id, as_of)).fetchone()
            # #1796: active decisions whose declared premise no longer holds, newest first; shown on every run
            # until the owner's AI supersedes or invalidates them. Information only: nothing is blocked.
            stale = []
            # Only decisions still open (pending, or a recorded review): a settled one is done.
            for row in db.execute('SELECT * FROM line_decisions WHERE line_id=? AND made_at<=? AND premises IS NOT NULL '
                                  'AND state IN (?,?) '
                                  "AND (validity='active' OR validity_at>?) ORDER BY made_at DESC,rowid DESC",
                                  (line_id, as_of, PENDING, RECORDED, as_of)):
                found = self._validity(db, _row(row), as_of)
                if found['state'] == STALE:
                    keys = found['changed']
                    stale.append(msg('lines.decisions_stale', decision=row['id'], about=row['subject'],
                                     keys=', '.join(keys[:STALE_KEYS]) + (f' (+{len(keys) - STALE_KEYS})'
                                                                          if len(keys) > STALE_KEYS else '')))
                    if len(stale) >= RECALL_STALE:
                        break
            strengths = {row['lesson_key']: row for row in db.execute(
                'SELECT * FROM lesson_strength WHERE updated<=? ORDER BY strength DESC,updated DESC,lesson_key',
                (as_of,))}
        lessons = {lesson['key']: lesson for lesson in om.WorkingLessons(self.store, self.clock).current()
                   if lesson['saved'] <= as_of} if strengths else {}
        own, cross = [], []
        for key, row in strengths.items():
            if key in lessons:
                line_lessons = own if row['line_id'] == line_id else cross
                line_lessons.append(msg('lines.decisions_lesson', strength=row['strength'], **lessons[key]))

        # #1618: the most recently due first. Oldest-first showed the same few stale decisions to
        # every run while the ones a run could still check never surfaced, so none settled.
        due = sorted((row for row in pending if row['settle_after'] <= as_of),
                     key=lambda row: row['settle_after'], reverse=True)
        waiting = len(pending) - len(due)
        how = msg('lines.decisions_how')
        if not (has_records or own or cross):
            return how
        lines = []
        if due:
            lines.append(msg('lines.decisions_settle_due', line=line_id))
        lines.append(msg('lines.decisions_heading'))
        waiting_text = msg('lines.decisions_waiting', count=waiting) if waiting else ''
        remaining = RECALL_CHARS - sum(len(line) + 1 for line in lines) - len(how)
        if waiting_text:
            remaining -= len(waiting_text) + 1
        groups = ([msg('lines.decisions_due', **row, made=_iso(row['made_at']),
                       due=_iso(row['settle_after'], math.ceil)) for row in due[:RECALL_DUE]],
                  # #1796: after the due ones, so a review never pushes a due decision out of the run input.
                  stale,
                  [msg('lines.decisions_settled', **row) for row in settled],
                  own + cross[:RECALL_CROSS])
        for index, items in enumerate(groups):
            for item in items:
                if len(item) + 1 <= remaining:
                    lines.append(item)
                    remaining -= len(item) + 1
            if index == 0 and waiting_text:
                lines.append(waiting_text)
        return '\n'.join([*lines, how])
