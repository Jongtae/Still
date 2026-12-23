"""Terms of an entrusted line (#1838, Secretary Agency Contract, *Entrusted stewardship*, #1829).

A line (#798) may carry **terms**: a target, the largest accepted loss, a horizon and a review cadence, in the
owner's words and units, plus optional constraints and the defaults the owner's AI filled in for the other
items of an investment policy statement, and the one-screen summary it wrote for the owner.

Terms are versions in the existing ``procedure_versions`` store under the reserved slot prefix ``terms:``
(``procedures.TERMS_PREFIX``), saved through ``commit_version`` with an expected-version check, as a line's brief
is.  A version is a **draft** until the owner confirms that exact version (its number and digest) through the
authenticated owner-interaction path (C17): a supported button bound to it, the owner's own typed words judged
to ask for exactly it, or, for a change to terms that already run, the typed message judged to order it (#2182).
The confirmation is an Evidence row (``CONFIRMED_EVENT``); only ``confirm`` writes it, and the service calls
``confirm`` only from those paths.  The previous confirmed version applies until a newer one
is confirmed, so an amendment never runs before the owner confirms it.

Terms grant nothing.  They have no authority, rung, Grant or amount field that code reads (an unknown field is
refused); the loss and target are the owner's words, never parsed. Code reads the horizon and review cadence
for reporting and scheduling, and carries the exact standing-rule replacement the owner may confirm.  No authorizing path imports this
module.
"""
import json
from datetime import date

from .entrusted_lines import RULE_CHARS
from .procedures import CURRENT, KEPT, TERMS_PREFIX, ProcedureLibrary, commit_version

SLOT_PREFIX = TERMS_PREFIX
#: The whole terms format.  Nothing here names a subject, an authority or an amount code reads.
FIELDS = ('target', 'largest_loss', 'horizon', 'review_every_days', 'constraints', 'defaults', 'summary')
OPTIONAL_FIELDS = ('rule_change',)
#: What the owner decides, and what an amendment that leaves a field out carries over from the running terms (#2018).
OWNER_FIELDS = ('target', 'largest_loss', 'horizon', 'review_every_days', 'constraints')
CARRIED = OWNER_FIELDS + ('defaults',)
REQUIRED = ('target', 'largest_loss', 'horizon', 'review_every_days', 'summary')
WORDS_CHARS, NOTE_CHARS, SUMMARY_CHARS = 300, 1000, 2000
#: The review cadence uses the bounds of a line's periodic account (``entrusted_lines.account_rule``).
MIN_REVIEW_DAYS, MAX_REVIEW_DAYS = 1, 84
CHANGES = ('drafted', 'amended')

#: Evidence rows (``tool_events``): the owner confirmed a version; a review opened; the owner answered one;
#: the owner was told once that a review went unanswered.
CONFIRMED_EVENT = 'line_terms_confirmed'
REVIEW_EVENT = 'line_terms_review'
ANSWERED_EVENT = 'line_terms_review_answered'
UNANSWERED_EVENT = 'line_terms_review_unanswered_told'
#: How the owner confirmed: a supported button bound to the exact version, or the owner's own typed words.
# #1913: a reaction on the reply that showed the exact version is the owner's act on that message, like its button.
BY_BUTTON, BY_WORDS, BY_REACTION = 'owner-button', 'owner-answer', 'owner-reaction'
# #2182: the owner's own typed message ordered this change to terms that already run, or undid one it was told.
BY_REQUEST, BY_UNDO = 'owner-request', 'owner-undo'
CONFIRMED_BY = (BY_BUTTON, BY_WORDS, BY_REACTION, BY_REQUEST, BY_UNDO)

#: Lifecycle states (contract: draft -> confirmed -> running -> review -> amended -> ended).
DRAFT, RUNNING, REVIEW, AMENDED, ENDED = 'draft', 'running', 'review', 'amended', 'ended'


class TermsRefusal(ValueError):
    def __init__(self, code, detail=''):
        super().__init__(detail or code)
        self.code = code


def slot(line_id):
    return SLOT_PREFIX + str(line_id)


def _text(value, limit, code, required=False):
    if value is None:
        value = ''
    if not isinstance(value, str):
        raise TermsRefusal(code)
    value = ' '.join(value.split())
    if required and not value or len(value) > limit:
        raise TermsRefusal(code)
    return value


def review_days(value):
    """A review cadence in whole days within the account bounds, or None."""
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not MIN_REVIEW_DAYS <= value <= MAX_REVIEW_DAYS or value > 12 and value % 7:
        return None
    return value


def validate(terms):
    """The normalised terms, or a ``TermsRefusal``: every field typed and bounded, nothing unknown."""
    if not isinstance(terms, dict):
        raise TermsRefusal('terms_invalid')
    unknown = set(terms) - set(FIELDS + OPTIONAL_FIELDS)
    if unknown:
        raise TermsRefusal('terms_unknown_field', ', '.join(sorted(unknown)))
    horizon = terms.get('horizon')
    try:
        if not isinstance(horizon, str) or date.fromisoformat(horizon).isoformat() != horizon:
            raise ValueError
    except ValueError:
        raise TermsRefusal('terms_invalid_horizon') from None
    days = review_days(terms.get('review_every_days'))
    if days is None:
        raise TermsRefusal('terms_invalid_review')
    rule_change = terms.get('rule_change')
    extra = {}
    if rule_change is not None:
        if not isinstance(rule_change, dict) or set(rule_change) != {'line_version', 'before', 'after'}:
            raise TermsRefusal('terms_invalid_rule_change')
        version = rule_change['line_version']
        before = _text(rule_change['before'], RULE_CHARS, 'terms_invalid_rule_change', True)
        after = _text(rule_change['after'], RULE_CHARS, 'terms_invalid_rule_change', True)
        if type(version) is not int or version <= 0 or before == after:
            raise TermsRefusal('terms_invalid_rule_change')
        extra['rule_change'] = {'line_version': version, 'before': before, 'after': after}
    return {'target': _text(terms.get('target'), WORDS_CHARS, 'terms_invalid_target', True),
            'largest_loss': _text(terms.get('largest_loss'), WORDS_CHARS, 'terms_invalid_loss', True),
            'horizon': horizon, 'review_every_days': days,
            'constraints': _text(terms.get('constraints'), NOTE_CHARS, 'terms_invalid_constraints'),
            'defaults': _text(terms.get('defaults'), NOTE_CHARS, 'terms_invalid_defaults'),
            'summary': _text(terms.get('summary'), SUMMARY_CHARS, 'terms_invalid_summary', True), **extra}


def same_field(key, value, current):
    """Whether ``value`` states the saved ``current``; an invalid value differs, so ``validate`` refuses it."""
    if key == 'review_every_days':
        return review_days(value) == current
    return isinstance(value, str) and ' '.join(value.split()) == ' '.join(current.split())


def encode(terms):
    return json.dumps(validate(terms), ensure_ascii=False, sort_keys=True)


def decode(row):
    if row is None:
        return None
    try:
        terms = validate(json.loads(row['source']))
    except (TermsRefusal, TypeError, ValueError):
        return None
    stats = row['stats'] if isinstance(row.get('stats'), dict) else {}
    return {'line_id': row['slot'][len(SLOT_PREFIX):], 'version': row['version'], 'digest': row['digest'],
            'saved': row['saved'], 'change': stats.get('change'), 'written_in': row.get('work_id'), **terms}


class LineTerms:
    """The terms versions and their confirmations, in one owner store.  No model, no network."""

    def __init__(self, store, clock, *, ensure=True):
        self.store, self.clock = store, clock
        if ensure:
            ProcedureLibrary(store, clock=clock)

    # -- reads ------------------------------------------------------------------------------------------------

    def version(self, line_id, version, db):
        row = db.execute('SELECT * FROM procedure_versions WHERE slot=? AND version=? AND state IN (?,?)',
                         (slot(line_id), int(version), CURRENT, KEPT)).fetchone()
        return decode(ProcedureLibrary._row(row))

    def latest(self, line_id, db):
        return decode(ProcedureLibrary._row(db.execute(
            'SELECT * FROM procedure_versions WHERE slot=? AND state=?', (slot(line_id), CURRENT)).fetchone()))

    def _events(self, db, tool, line_id, after=0.0):
        return [{**json.loads(row['detail']), 'at': row['created'], 'job_id': row['job_id']} for row in db.execute(
            "SELECT job_id,detail,created FROM tool_events WHERE tool=? AND status='succeeded' "
            "AND json_extract(detail,'$.line_id')=? AND created>=? ORDER BY id", (tool, line_id, after))]

    def confirmed(self, line_id, db):
        """The newest confirmed version still kept (the one that applies), or None."""
        for event in reversed(self._events(db, CONFIRMED_EVENT, line_id)):
            terms = self.version(line_id, event['version'], db)
            if terms is not None and terms['digest'] == event.get('digest'):
                return {**terms, 'confirmed_at': event['at'], 'confirmed_by': event.get('by')}
        return None

    def open_review(self, line_id, db):
        """The newest review of the running terms with no owner answer since, or None."""
        reviews = self._events(db, REVIEW_EVENT, line_id)
        if not reviews:
            return None
        last = reviews[-1]
        answered = (self._events(db, ANSWERED_EVENT, line_id, last['at'])
                    or self._events(db, CONFIRMED_EVENT, line_id, last['at']))
        return None if answered else last

    def status(self, line_id, db, *, today, line_active):
        """What a read, a run and the owner are told about the line's terms, or None when it has none.

        ``state`` follows the contract's lifecycle.  ``running`` names the version that applies; a newer
        unconfirmed version is a draft or an amendment and does not run.
        """
        latest = self.latest(line_id, db)
        if latest is None:
            return None
        running = self.confirmed(line_id, db)
        if running is None:
            state = DRAFT
        elif not line_active or running['horizon'] < today:
            state = ENDED
        elif latest['version'] > running['version']:
            state = AMENDED
        elif self.open_review(line_id, db):
            state = REVIEW
        else:
            state = RUNNING
        pending = latest if running is None or latest['version'] > running['version'] else None
        return {'state': state, 'running': running, 'pending': pending}

    # -- writes -----------------------------------------------------------------------------------------------

    def draft(self, line_id, work_id, expected_version, terms, db):
        """Save a new terms version, unconfirmed, only while ``expected_version`` is still the latest.

        Any writer the service allows (the owner's AI, or a run of the line proposing an amendment) may draft;
        a draft never runs.  Returns the saved version.
        """
        source = encode(terms)
        latest = self.latest(line_id, db)
        current = latest['version'] if latest else 0
        if expected_version is not None and int(expected_version) != current or expected_version is None and latest:
            raise TermsRefusal('terms_version_conflict', str(current))
        change = 'amended' if self.confirmed(line_id, db) else 'drafted'
        row = commit_version(db, slot(line_id), source, now=self.clock(), work_id=work_id, stats={'change': change})
        return decode(row)

    def confirm(self, line_id, version, terms_digest, *, by, work_id, db):
        """Record the owner's confirmation of exactly ``version`` with ``terms_digest``.

        Refused when it is not the latest version (stale), its digest changed, or it is already confirmed.
        The caller is the authenticated owner-interaction path only (``by``).
        """
        if by not in CONFIRMED_BY:
            raise TermsRefusal('terms_owner_only')
        latest = self.latest(line_id, db)
        if latest is None:
            raise TermsRefusal('terms_not_found')
        if int(version) != latest['version'] or terms_digest != latest['digest']:
            raise TermsRefusal('terms_stale', str(latest['version']))
        running = self.confirmed(line_id, db)
        if running and running['version'] == latest['version']:
            return latest, False
        detail = {'line_id': line_id, 'version': latest['version'], 'digest': latest['digest'], 'by': by}
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work_id, CONFIRMED_EVENT, 'succeeded', json.dumps(detail), self.clock()))
        return latest, True

    def record(self, db, tool, line_id, work_id, **detail):
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (work_id, tool, 'succeeded', json.dumps({'line_id': line_id, **detail}), self.clock()))

    def open_review_once(self, line_id, work_id, version, db):
        """Open a review for this run; returns whether the previous review went unanswered and is told now.

        An unanswered review is told once: not again until the owner answers a later review.
        """
        unanswered = self.open_review(line_id, db)
        told = False
        if unanswered is not None and unanswered.get('job_id') != work_id:
            answers = [*self._events(db, ANSWERED_EVENT, line_id), *self._events(db, CONFIRMED_EVENT, line_id)]
            last_answer = max((event['at'] for event in answers), default=0.0)
            told = not self._events(db, UNANSWERED_EVENT, line_id, last_answer)
            if told:
                self.record(db, UNANSWERED_EVENT, line_id, work_id, review_at=unanswered['at'])
        if not db.execute('SELECT 1 FROM tool_events WHERE job_id=? AND tool=? LIMIT 1', (work_id, REVIEW_EVENT)).fetchone():
            self.record(db, REVIEW_EVENT, line_id, work_id, version=version)
        return told


def public_terms(terms):
    return {key: terms[key] for key in ('version', *FIELDS, *OPTIONAL_FIELDS) if key in terms} if terms else None


def public_status(status):
    """A status as a tool result shows it."""
    if status is None:
        return None
    return {'state': status['state'], 'running': public_terms(status['running']),
            'pending': public_terms(status['pending'])}
