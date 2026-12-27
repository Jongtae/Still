"""The service side of an entrusted line's terms (#1838; Secretary Agency Contract, *Entrusted stewardship*).

Who may do what:

- **Draft or propose** (``draft_terms``): the owner's AI in a Work the owner typed, or a run of the same line
  (an amendment it proposes, for example at review).  A draft never runs.
- **Confirm** (``confirm_terms`` or the confirmation notice's button): only through the authenticated
  owner-interaction path of C17.  The button is bound to the exact version and digest
  (``confirm_by_button``); typed words count when the owner's own message in a Work the owner typed is judged
  to ask for exactly that version (the existing ``explicit_line_change_request`` judgment).  An unattended run,
  a continuation or the AI on its own is refused.
- **Order a change** (#2182, owner decision 2026-12-23): when terms already run and the owner's own typed message
  in this Work is judged to order the change ``draft_terms`` saves, that version is confirmed in the same step, and
  the reply tells it with its undo.  Ended terms, a changed loss limit, a run's proposal and a judgment that is
  not a clear yes keep waiting for the confirmation.
- **Order the work** (#2258, owner decision 2026-12-27): a line's first terms are confirmed in the same step when the
  owner's own typed message in this Work is judged to order that work and to leave them nothing to decide.
- **Answer a review with continue** (``continue_terms``): the owner's own words, judged the same way.
- **Stop**: the line's existing stop (one owner message); the reply asks about unwinding, never assumes it.

Code reads terms only to schedule reviews (the line's periodic account follows the review cadence) and to report
the lifecycle.  Nothing here touches Grants, approvals, owner roots, payment autonomy or a row's acceptance.
"""
import json

from . import condition_checks as checks
from . import entrusted_lines as el
from . import line_terms as lt
from . import preparations as prep
from .agent_runtime import ToolError, not_run
from .conversation_handoff import JUDGMENT_YES
from .conversation_projection import TELEGRAM_RESULT_PREVIEW_CHARS
from .later_instructions import CLEAR, REPLACED, UNCHECKED
from .messages import msg
from .quickstart_service import LOG
from .quickstart_store import owner_words_work

ACTIONS = ('draft_terms', 'confirm_terms', 'continue_terms')
#: The terms a reply shows the owner, in this order (``lines.terms_item_*``).
OFFER_FIELDS = ('target', 'largest_loss', 'horizon', 'review_every_days', 'constraints', 'defaults')
REPLY_OFFER_EVENT = 'line_terms_reply_offer'
# #1913 review: a remote reply's offer is confirmable once that reply was sent with the exact terms in it.
OFFER_PUBLISHED, OFFER_DELIVERED, OFFER_BY_NOTICE = 'succeeded', 'delivered', 'notice'
#: #1920: an offer that tells a rule change (``line:first[:last]``) rather than terms to confirm.
RULE_OFFER = 'rule'
#: #2182: an offer that tells a terms change already in force (``line:before:after``).
APPLIED_OFFER = 'terms_applied'
#: The AI was told once in this Work that its text goes beyond the owner's order.
REWRITE_EVENT = 'line_terms_rewrite_asked'
#: How a changed field is named to the judgment of the owner's words.
CHANGED = {'target': 'Target', 'horizon': 'End date', 'review_every_days': 'Review every (days)', 'constraints': 'Constraints'}
# What a chat reply keeps for the AI's own explanation beside the exact terms.
REPLY_ROOM_CHARS = 600
#: Refusal codes of the terms format, each about one argument.
FIELD_OF = {'terms_invalid_target': 'target', 'terms_invalid_loss': 'largest_loss', 'terms_invalid_horizon': 'horizon',
            'terms_invalid_review': 'review_every_days', 'terms_invalid_constraints': 'constraints',
            'terms_invalid_defaults': 'defaults', 'terms_invalid_summary': 'summary',
            'terms_invalid_rule_change': 'method_rule'}


def refusal(exc):
    """A ``LineRefusal`` for a ``TermsRefusal``, so the line handler reports it the same way."""
    if exc.code == 'terms_invalid_rule_change':
        return el.LineRefusal('terms_invalid', fields=('method_rule', 'drop_rule', 'expected_version'),
                              message='lines.method_rule_form', values={'limit': lt.RULE_CHARS})
    if exc.code in FIELD_OF:
        return el.LineRefusal('terms_invalid', fields=(FIELD_OF[exc.code],))
    if exc.code in ('terms_version_conflict', 'terms_stale'):
        return el.LineRefusal(exc.code, message='lines.refused_' + exc.code, values={'detail': str(exc)})
    return el.LineRefusal('terms_invalid' if exc.code in ('terms_invalid', 'terms_unknown_field') else exc.code)


class TermsService:
    def __init__(self, preparations_service):
        self.ps = preparations_service
        self.service = preparations_service.service

    @property
    def terms(self):
        service = self.service
        return lt.LineTerms(service.store, lambda: service.preparations.clock())

    def today(self, db=None):
        return self.service.preparations.budget_day(self.service.preparations.clock(), db)

    def status(self, line_id, db=None):
        """The line's terms status (``LineTerms.status``), or None when it has none."""
        if db is None:
            with self.service.store.db() as db:
                return self.status(line_id, db)
        brief = self.service.lines.readable(line_id, db)
        terms = lt.LineTerms(self.service.store, self.service.preparations.clock, ensure=False)
        return terms.status(line_id, db, today=self.today(db),
                            line_active=bool(brief and brief['state'] == el.STATE_ACTIVE))

    # -- the tool --------------------------------------------------------------------------------------------

    def handle(self, job, action, args):
        service = self.service
        line_id = args.get('line')
        brief = service.lines.current(line_id) if isinstance(line_id, str) and line_id else None
        if brief is None:
            raise el.LineRefusal('line_not_found')
        try:
            if action == 'draft_terms':
                return self.draft(job, brief, args)
            if not (owner_words_work(job) and service.owner_typed_work(job)):
                # C17: only the owner confirms or answers; a run, a continuation or the AI on its own may propose.
                raise el.LineRefusal('terms_owner_only')
            if action == 'confirm_terms':
                return self.confirm_by_words(job, brief, args)
            return self.continue_by_words(job, brief)
        except lt.TermsRefusal as exc:
            raise refusal(exc) from None

    def draft(self, job, brief, args):
        service = self.service
        line_id = brief['line_id']
        if not service.owner_typed_work(job):
            own = self.ps.own_running_row(job)
            if not own or own.get('line_id') != line_id:
                raise not_run(ToolError(msg('lines.refused_unattended_run'), 'unattended_run'))
        if brief['state'] != el.STATE_ACTIVE:
            raise el.LineRefusal('line_stopped')
        fields = {key: service._redact_known_secrets(args[key]) if isinstance(args.get(key), str) else args.get(key)
                  for key in lt.FIELDS if args.get(key) not in (None, '')}
        if any(args.get(key) not in (None, '') for key in ('method_rule', 'drop_rule')):
            version = self.ps.read_version(job, args, 'expected_version', 'version')
            if version != brief['version']:
                raise el.LineConflict(brief['version'])
            index = el.whole_days(args.get('drop_rule'))
            if not index or index > len(brief['rules']) or not isinstance(args.get('method_rule'), str):
                raise lt.TermsRefusal('terms_invalid_rule_change')
            fields['rule_change'] = {'line_version': version, 'before': brief['rules'][index - 1]['text'],
                                     'after': service._redact_known_secrets(args['method_rule'])}
        version = args.get('terms_version')
        expected = el.whole_days(version)
        if version not in (None, '', '0', 0) and expected is None:
            raise el.LineRefusal('terms_invalid', fields=('terms_version',))
        terms = self.terms
        cadence_missing = 'review_every_days' not in fields
        with service.store.db() as db:
            if version in (None, ''):
                read = self.ps._line_read(job['id'], line_id=line_id, db=db, terms=True)
                own = db.execute('SELECT MAX(version) FROM procedure_versions WHERE slot=? AND work_id=? AND state IN (?,?)',
                                 (lt.slot(line_id), job['id'], lt.CURRENT, lt.KEPT)).fetchone()[0]
                # Without a baseline only a first draft can pass the zero-version fence.
                expected = max(read['terms_version'] if read else 0, own or 0)
            running = terms.confirmed(line_id, db)
            latest = terms.latest(line_id, db)
        # '-' takes standing constraints away, since an amendment that leaves them out keeps them.
        fields.update({key: '' for key in ('constraints', 'defaults') if str(fields.get(key, '')).strip() == '-'})
        if running:
            # #2018: an amendment is a patch on the terms that run now, as JSON Merge Patch (RFC 7396) reads a partial
            # document: a field left out did not change, so the owner is never shown it reworded as a change.
            fields = {**{key: running[key] for key in lt.CARRIED}, **fields}
            if 'rule_change' not in fields and all(lt.same_field(key, fields[key], running[key]) for key in lt.OWNER_FIELDS):
                if expected is not None and expected != latest['version']:
                    raise lt.TermsRefusal('terms_version_conflict', str(latest['version']))
                # What the AI fills in itself needs no confirmation (#1994), so there is nothing to offer.
                if args.get('entrust') == 'yes':
                    self.ps.entrust_line_root(job, line_id)
                return {'line_id': line_id, 'terms_unchanged': True, 'terms_state': self.status(line_id)['state'],
                        'next_step': msg('lines.terms_unchanged_next')}
        elif cadence_missing:
            words = service.owner_request_words(job)
            if words:
                fields['review_every_days'] = service.decision_judge.line_review_cadence(words, work_id=job['id'])
        verdict = self.ordered(job, brief, running, fields) if running else self.first_ordered(job, brief, latest, fields)
        if verdict is not None and verdict.outcome == JUDGMENT_YES:
            return self.apply_ordered(job, brief, running, expected, fields, entrust=args.get('entrust') == 'yes')
        if verdict is not None and verdict.value and self.ask_rewrite_once(job, line_id):
            status = self.status(line_id)   # None while a line has no terms at all
            return {'line_id': line_id, 'terms_saved': False, 'terms_state': status['state'] if status else None,
                    'next_step': msg('lines.terms_rewrite_next' if running else 'lines.first_terms_rewrite_next',
                                     detail=service._redact_known_secrets(verdict.value))}
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            saved = terms.draft(line_id, job['id'], expected, fields, db)
        untold = self.queue_confirmation(job, brief, saved)
        if args.get('entrust') == 'yes':
            self.ps.entrust_line_root(job, line_id)
        LOG.info('line terms drafted id=%s version=%s work=%s', line_id, saved['version'], job['id'])
        next_step = msg('lines.terms_drafted_next', version=saved['version'])
        if untold:
            next_step = msg('lines.say_in_reply', text=untold)
        return {'line_id': line_id, 'terms': lt.public_terms(saved), 'terms_state': self.status(line_id)['state'],
                'next_step': next_step}

    def ordered(self, job, brief, running, fields):
        """#2182: the judgment whether the owner's own words in this Work order the change ``fields`` make to ``running``.

        Only a change the owner may order this way is judged: the terms still run and the loss limit is as it was.
        None when it is not such a change.  Anything but a yes leaves the confirmation to ask.
        """
        service = self.service
        if (not (owner_words_work(job) and service.owner_typed_work(job)) or running['horizon'] < self.today()
                or not lt.same_field('largest_loss', fields['largest_loss'], running['largest_loss'])):
            return None
        fields = lt.validate(fields)   # a malformed change is refused before a model is asked
        change = f'change the running terms of the entrusted line {el.line_name(brief)!r} at these places, and nothing else:'
        for key, name in CHANGED.items():
            if fields[key] != running[key]:
                change += f"\n{name}: now {running[key] or 'none'} -> changed to {fields[key] or 'none'}"
        if fields.get('rule_change'):
            change += (f"\nStanding method rule: now {fields['rule_change']['before']} -> "
                       f"changed to {fields['rule_change']['after']}")
        return service.decision_judge.terms_change_ordered(
            service.owner_request_words(job), change, service.preparation_conversation(job),
            written_on=self.today(), work_id=job['id'])

    def first_ordered(self, job, brief, latest, fields):
        """#2258: the judgment whether the owner's own words in this Work order the work ``fields`` describe.

        None when these are not first terms this Work writes on the owner's words: an earlier Work's open draft is
        an offer the owner answers.
        """
        service = self.service
        if (not (owner_words_work(job) and service.owner_typed_work(job)) or fields.get('rule_change')
                or latest is not None and latest['written_in'] != job['id']):
            return None
        fields = lt.validate(fields)   # malformed terms are refused before a model is asked
        text = '\n'.join((f'Work: {el.line_name(brief)}', f"Target: {fields['target']}",
                          f"Largest accepted loss: {fields['largest_loss']}", f"End date: {fields['horizon']}",
                          f"Review every (days): {fields['review_every_days']}", f"Constraints: {fields['constraints'] or 'none'}",
                          f"What the assistant filled in: {fields['defaults'] or 'none'}"))
        return service.decision_judge.first_terms_ordered(
            service.owner_request_words(job), text, service.preparation_conversation(job),
            written_on=self.today(), work_id=job['id'])

    def ask_rewrite_once(self, job, line_id):
        """Whether the AI is asked, once per Work and line, to put right what its text changes beyond the order (#2182).

        The AI writes a term anew and can drop a limit the owner never lifted.  Told what, it restores it; a second
        text that still differs goes to the owner's confirmation instead of round again.
        """
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.service.store.require_read_checkpoint_writer(db)
            if db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool=? AND json_extract(detail,'$.line_id')=? LIMIT 1",
                          (job['id'], REWRITE_EVENT, line_id)).fetchone():
                return False
            self.terms.record(db, REWRITE_EVENT, line_id, job['id'])
        return True

    def apply_ordered(self, job, brief, running, expected, fields, *, entrust):
        """Save and confirm what the owner ordered in one transaction, then tell it (#2182, first terms #2258)."""
        line_id = brief['line_id']
        before = running['version'] if running else 0

        def save(db):
            current = self.terms.confirmed(line_id, db)
            if (current['version'] if current else 0) != before:
                # What was judged is the change from exactly those terms.
                raise lt.TermsRefusal('terms_version_conflict', str(self.terms.latest(line_id, db)['version']))
            return self.terms.draft(line_id, job['id'], expected, fields, db)
        saved, _changed = self.confirm(line_id, None, None, by=lt.BY_REQUEST, job=job, save=save)
        untold = self.tell_applied(job, line_id, before, saved)
        if entrust:
            self.ps.entrust_line_root(job, line_id)
        LOG.info('line terms applied as ordered id=%s version=%s work=%s', line_id, saved['version'], job['id'])
        next_step = msg('lines.terms_applied_next' if running else 'lines.first_terms_applied_next', version=saved['version'])
        if untold:
            next_step += '\n' + msg('lines.say_in_reply', text=untold)
        return {'line_id': line_id, 'terms': lt.public_terms(saved), 'terms_state': self.status(line_id)['state'],
                'next_step': next_step}

    def tell_applied(self, job, line_id, before, terms):
        """Tell a change already in force in the reply, else by its notice; '' or the text to say.

        Changes one Work makes in a row are one set: told as one, and one undo puts back what ran before it.
        """
        service = self.service
        from .telegram_locale import owner_language
        with service.store.db() as db:
            service.store.require_read_checkpoint_writer(db)
            for row in db.execute("SELECT id,detail FROM tool_events WHERE job_id=? AND tool=? AND status='queued'",
                                  (job['id'], REPLY_OFFER_EVENT)).fetchall():
                detail = json.loads(row['detail'])
                if detail.get(APPLIED_OFFER, '').startswith(f'{line_id}:') and detail[APPLIED_OFFER].endswith(f':{before}'):
                    before = int(detail[APPLIED_OFFER].split(':')[1])
                    db.execute('UPDATE tool_events SET detail=? WHERE id=?',
                               (json.dumps({**detail, APPLIED_OFFER: f"{line_id}:{before}:{terms['version']}"}), row['id']))
                    return ''
        found = f"{line_id}:{before}:{terms['version']}"
        surface = service.surface_of(job)
        if surface is not None and surface.name == 'telegram' or self.local_reply(job):
            # A chat reply that cannot carry it whole falls back to the notice (``mark_delivered``).
            self.offer_in_reply(job, {APPLIED_OFFER: found, 'lang': owner_language(service.store, job['id'])}, terms['saved'])
            return ''
        kind = f"{el.NOTICE_TERMS_APPLIED}{line_id}:{terms['version']}"
        service.queue_notification(job, kind, fingerprint=found)
        return '' if service.store.notification_of(job['id'], kind) else self.applied_notice_text(
            {'fingerprint': found, 'job_id': job['id']}) or ''

    def applied(self, found, db):
        """``(brief, before, after)`` while ``found`` (``line:before:after``) is still what runs; else None.

        ``before`` is None for a line's first terms (#2258, version 0), which have nothing to put back.
        A newer draft that waits for the owner does not run, so it leaves the change told and undoable.
        """
        line_id, _sep, versions = str(found or '').partition(':')
        first = versions.startswith('0:')
        told = el.rule_notice_range(versions.removeprefix('0:'))
        brief = self.service.lines.readable(line_id, db) if told else None
        if brief is None or brief['state'] != el.STATE_ACTIVE:
            return None
        terms = self.terms
        before, running = None if first else terms.version(line_id, told[0], db), terms.confirmed(line_id, db)
        if before is None and not first or running is None or running['version'] != told[1]:
            return None
        return brief, before, running

    def applied_text(self, detail, db):
        """What the owner is told of a change they ordered: each term that is different now, and its new value."""
        found = self.applied(detail.get(APPLIED_OFFER), db)
        if found is None:
            return None
        brief, before, running = found
        lang = detail.get('lang') or 'ko'
        items = '\n'.join(msg(f'lines.terms_item_{name}', lang, value=running[name] or msg('label.none', lang))
                          for name in OFFER_FIELDS if before is None or running[name] != before[name])
        # A change of the method rule alone is told by the rule's own restatement.
        return self.service._redact_known_secrets(msg(
            'lines.terms_applied_in_reply' if before else 'lines.first_terms_applied_in_reply', lang,
            title=el.line_name(brief), items=items)) if items else None

    def applied_notice_text(self, notification):
        from .telegram_locale import owner_language
        with self.service.store.db() as db:
            return self.applied_text({APPLIED_OFFER: notification.get('fingerprint'),
                                      'lang': owner_language(self.service.store, notification.get('job_id'))}, db)

    def reply_applied_terms(self, work_id, db):
        """Terms changes ``work_id``'s sent reply told that still run and can be undone: ``[(line:before:after, shown text)]``."""
        told = [json.loads(row['detail']) for row in db.execute(
            'SELECT detail FROM tool_events WHERE job_id=? AND tool=? AND status=? ORDER BY id',
            (work_id, REPLY_OFFER_EVENT, OFFER_DELIVERED)).fetchall()]
        return [(detail[APPLIED_OFFER], text) for detail in told if APPLIED_OFFER in detail and self.undoable(detail)
                for text in (self.applied_text(detail, db),) if text is not None]

    @staticmethod
    def undoable(detail):
        """Whether an offer tells a change with an undo; first terms (#2258) are changed or stopped by saying so."""
        return RULE_OFFER in detail or APPLIED_OFFER in detail and ':0:' not in detail[APPLIED_OFFER]

    def undo_applied(self, found, job, rule_ranges=()):
        """Put back the terms that ran before an ordered change, while it still runs; whether it did (#2182).

        The caller is the owner-interaction path.  They come back as a new confirmed version, so history stays.
        The method rules that order changed go back in the same transaction: those its terms replaced, and the
        ``rule_ranges`` of this line told with it.  They are matched by their text, not by the brief's version, which
        a new review cadence in the same Work moves on.
        """
        changes = self.order_rule_changes(found, rule_ranges)

        def save(db):
            still = self.applied(found, db)
            if still is None or still[1] is None:
                raise lt.TermsRefusal('terms_stale')
            brief, before, running = still
            rules = self.rules_before(brief['rules'], changes)
            if rules != brief['rules']:
                self.service.lines.write(running['line_id'], job.get('id'), None, 'undo',
                                         lambda current: {**current, 'rules': rules}, db=db)
                checks.clear_line_plans(self.service.store, db, running['line_id'])
            # A draft still waiting was written on top of this change, so it goes with it.
            return self.terms.draft(running['line_id'], job.get('id'), self.terms.latest(running['line_id'], db)['version'],
                                    {key: before[key] for key in lt.FIELDS}, db)
        try:
            self.confirm(str(found).partition(':')[0], None, None, by=lt.BY_UNDO, job=job, save=save)
        except (lt.TermsRefusal, el.LineRefusal):
            return False
        return True

    def order_rule_changes(self, found, rule_ranges):
        """The method rules one ordered change replaced, oldest first: ``[(rule before, rule after)]``, None for none."""
        line_id, _sep, versions = str(found or '').partition(':')
        told, changes = el.rule_notice_range(versions), []
        with self.service.store.db() as db:
            for version in range(told[0] + 1, told[1] + 1) if told else ():
                change = (self.terms.version(line_id, version, db) or {}).get('rule_change')
                earlier = self.service.lines.version(line_id, change['line_version'], db=db) if change else None
                # The rule as it was, with the owner's words it came from.
                changes += [(rule, {'text': change['after']}) for rule in (earlier or {}).get('rules', ())
                            if rule['text'] == change['before']]
        for first, last in rule_ranges:
            changes += self.ps.rule_changes(line_id, first, last)
        return changes

    @staticmethod
    def rules_before(rules, changes):
        """``rules`` with each of ``changes`` taken back, newest first, where what it wrote still stands."""
        rules = list(rules)
        for before, after in reversed(changes):
            at = next((index for index, rule in enumerate(rules) if after and rule['text'] == after['text']), None)
            if after and at is None:
                continue
            put = [before] if before and all(rule['text'] != before['text'] for rule in rules) else []
            at = len(rules) if at is None else at
            rules[at:at + bool(after)] = put
        return rules

    def queue_confirmation(self, job, brief, terms):
        """Offer exactly this version; '' when the reply or a surface carries it, else its text to say.

        #1913: in a Work the owner typed, the offer is the AI's own reply, which Still closes with the
        exact terms (``publish_reply_offers``); no separate notice or button follows it.  A run's draft
        has no conversation to answer in, so it keeps the confirmation notice.
        """
        service = self.service
        kind = f"{el.NOTICE_TERMS}{brief['line_id']}:{terms['version']}"
        fingerprint = f"{brief['line_id']}:{terms['version']}:{terms['digest']}"
        surface = service.surface_of(job)
        # Only a surface that records the sent reply (``mark_delivered``) and binds owner acts to it offers
        # terms in the reply; any other surface keeps the confirmation notice (Codex review of #1917).
        if service.owner_typed_work(job) and surface is not None and surface.name == 'telegram':
            from .telegram_locale import owner_language
            offer = {'fingerprint': fingerprint, 'lang': owner_language(service.store, job['id'])}
            with service.store.db() as db:
                shown = self.reply_text(offer, db)
            # Terms too long for one chat preview keep the confirmation notice, so they can still be confirmed.
            if shown is not None and len(shown) <= TELEGRAM_RESULT_PREVIEW_CHARS - REPLY_ROOM_CHARS:
                self.offer_in_reply(job, offer, terms['saved'])
                return ''
        service.queue_notification(job, kind, fingerprint=fingerprint)
        if service.store.notification_of(job['id'], kind):
            return ''
        preview = self.notice_text({'fingerprint': fingerprint})
        if preview and self.local_reply(job):
            self.offer_in_reply(job, {'fingerprint': fingerprint}, terms['saved'])
            return ''
        return preview or ''

    def offer_in_reply(self, job, offer, saved):
        """Record an offer the reply will carry; ``offer`` is its fingerprint and the language it is shown in."""
        with self.service.store.db() as db:
            self.service.store.require_read_checkpoint_writer(db)
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], REPLY_OFFER_EVENT, 'queued', json.dumps(offer), saved))

    def local_reply(self, job):
        return not job.get('chat_id') and self.service.surface_claiming(job) is None

    def publish_reply_offers(self, job, response, published_at, db):
        """Bind offers to the final reply, which closes with the exact terms each one would confirm."""
        offers = db.execute("SELECT id,detail FROM tool_events WHERE job_id=? AND tool=? AND status='queued' ORDER BY id",
                            (job['id'], REPLY_OFFER_EVENT)).fetchall()
        shown_all, undo_in = [], None
        # In a chat, what one preview can carry whole: an offer past it stays queued, and its delivery
        # falls back to its notice (``mark_delivered``), so the reply never shows a set cut short.
        room = TELEGRAM_RESULT_PREVIEW_CHARS - REPLY_ROOM_CHARS if job.get('chat_id') else None
        for offer in offers:
            detail = json.loads(offer['detail'])
            shown = self.offer_text(detail, job['id'], db)
            if shown is None:
                continue
            if shown not in response:
                if room is not None and len(shown) + 2 > room:
                    continue
                if room is not None:
                    room -= len(shown) + 2
                shown_all.append(shown)
            if self.undoable(detail):
                undo_in = detail.get('lang') or 'ko'
            # The text as published: a later change elsewhere can change what it would say now (#1920).
            db.execute("UPDATE tool_events SET status=?,created=?,detail=? WHERE id=?",
                       (OFFER_PUBLISHED, published_at, json.dumps({**detail, 'shown': shown}), offer['id']))
        if not shown_all:
            return response
        if undo_in:
            # #1920: one line on how to undo the rule changes, after all of them.
            # A local reply takes no answer of its own: the owner says it in the conversation (#2182).
            shown_all.append(msg('lines.rules_undo_in_reply' if job.get('chat_id') else 'lines.terms_undo_by_asking', undo_in))
        terms = '\n\n'.join(shown_all)
        if job.get('chat_id') and response and len(response) + len(terms) + 2 > TELEGRAM_RESULT_PREVIEW_CHARS:
            # A chat preview is cut at its end, so the explanation gives way and the exact terms are kept whole.
            # A strict cut: a link kept whole could push the terms past the preview's end.
            room = max(0, TELEGRAM_RESULT_PREVIEW_CHARS - len(terms) - 4)
            response = response[:room].rstrip() + ' …'
        return '\n\n'.join((response, terms)) if response else terms

    def mark_delivered(self, job, sent_text, delivered_at, db):
        """A remote reply settled: offers whose exact terms it carried become confirmable.

        An open offer it did not carry (cut off, a reply that was not sent, or a Work that ended
        before publishing it) gets its confirmation notice instead, queued in the same transaction
        as the delivery, so a restart can never leave it with neither.
        """
        work_id = job['id']
        generation = str(job.get('channel') or '').removeprefix('telegram:')
        # A queued offer was never published: its Work ended without a reply that could carry it.
        offers = db.execute("SELECT id,status,detail FROM tool_events WHERE job_id=? AND tool=? AND status IN ('queued',?)",
                            (work_id, REPLY_OFFER_EVENT, OFFER_PUBLISHED)).fetchall()
        missing = []
        for offer in offers:
            detail = json.loads(offer['detail'])
            shown = self.offer_text(detail, work_id, db)
            if shown is None:
                continue
            if offer['status'] == OFFER_PUBLISHED and sent_text and detail.get('shown', shown) in sent_text:
                db.execute("UPDATE tool_events SET status=?,created=? WHERE id=?",
                           (OFFER_DELIVERED, delivered_at, offer['id']))
            else:
                if RULE_OFFER in detail:
                    # #1920: the rule notice with its Undo button, for the whole set the reply would have told.
                    line_id, _sep, versions = detail[RULE_OFFER].partition(':')
                    kind, fingerprint = f"{el.NOTICE_RULE}{line_id}:{versions.split(':')[0]}", detail[RULE_OFFER]
                elif APPLIED_OFFER in detail:
                    line_id, _before, version = detail[APPLIED_OFFER].split(':')
                    kind, fingerprint = f'{el.NOTICE_TERMS_APPLIED}{line_id}:{version}', detail[APPLIED_OFFER]
                else:
                    line_id, version, _digest = detail['fingerprint'].split(':')
                    kind, fingerprint = f'{el.NOTICE_TERMS}{line_id}:{version}', detail['fingerprint']
                self.service.store.telegram.queue_notification(
                    work_id, job['chat_id'], generation, kind, fingerprint, surface='telegram', db=db)
                db.execute("UPDATE tool_events SET status=? WHERE id=?", (OFFER_BY_NOTICE, offer['id']))
                missing.append(fingerprint)
        return missing

    def reply_offers(self, work_id, db, *, state=OFFER_DELIVERED):
        """Terms still open that ``work_id``'s reply showed when it was sent: ``[(fingerprint, shown text)]``."""
        offers = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool=? AND status=? ORDER BY id",
                            (work_id, REPLY_OFFER_EVENT, state)).fetchall()
        shown = []
        for offer in offers:
            detail = json.loads(offer['detail'])
            if 'fingerprint' not in detail:
                continue
            text = self.reply_text(detail, db=db)
            if text is not None and all(detail['fingerprint'] != seen for seen, _text in shown):
                shown.append((detail['fingerprint'], text))
        return shown

    def reply_rule_changes(self, work_id, db):
        """Rule changes ``work_id``'s sent reply told that are still in force (#1920): ``[(range, shown text)]``."""
        offers = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool=? AND status=? ORDER BY id",
                            (work_id, REPLY_OFFER_EVENT, OFFER_DELIVERED)).fetchall()
        shown = []
        for offer in offers:
            detail = json.loads(offer['detail'])
            if RULE_OFFER in detail:
                text = self.offer_text(detail, work_id, db)
                if text is not None:
                    shown.append((detail[RULE_OFFER], text))
        return shown

    def rule_in_reply(self, job, line_id, version, rules_only_by):
        """#1920: the reply of the owner's Work tells this rule change; one set per line, as #1227's notice."""
        service = self.service
        from .telegram_locale import owner_language
        with service.store.db() as db:
            service.store.require_read_checkpoint_writer(db)
            rows = db.execute("SELECT id,detail FROM tool_events WHERE job_id=? AND tool=? AND status='queued' ORDER BY id DESC",
                              (job['id'], REPLY_OFFER_EVENT)).fetchall()
            for row in rows:
                detail = json.loads(row['detail'])
                held, _sep, versions = str(detail.get(RULE_OFFER) or '').partition(':')
                if held != line_id:
                    continue
                first = int(versions.split(':')[0])
                if first < version and rules_only_by(job, line_id, first, version):
                    db.execute('UPDATE tool_events SET detail=? WHERE id=?',
                               (json.dumps({**detail, RULE_OFFER: f'{line_id}:{first}:{version}'}), row['id']))
                    return
                break
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], REPLY_OFFER_EVENT, 'queued',
                        json.dumps({RULE_OFFER: f'{line_id}:{version}', 'lang': owner_language(service.store, job['id'])}),
                        service.preparations.clock()))

    def offer_text(self, detail, work_id, db):
        """What the reply closes with for one offer: exact terms, a rule change (#1920) or an applied change (#2182)."""
        if APPLIED_OFFER in detail:
            return self.applied_text(detail, db)
        if RULE_OFFER not in detail:
            return self.reply_text(detail, db=db)
        line_id, _sep, versions = detail[RULE_OFFER].partition(':')
        told = self.ps.line_notice_text({'kind': f"{el.NOTICE_RULE}{line_id}:{versions.split(':')[0]}",
                                         'fingerprint': detail[RULE_OFFER], 'job_id': work_id})
        return told

    def judged(self, job, brief, change, *, words=None):
        service = self.service
        words = service.owner_request_words(job) if words is None else words
        if not words:
            return False
        verdict = service.decision_judge.explicit_line_change_request(
            words, change, self.ps.line_owner_rules(brief), service.preparation_conversation(job), work_id=job['id'])
        return verdict.outcome == JUDGMENT_YES

    def accepted(self, job, brief, terms, words):
        """#1959: whether the owner's ``words``, written after it, accept the offer of exactly ``terms``.

        While that version is the latest, unconfirmed one, the question is only whether they say yes to what they
        were shown; otherwise there is no pending offer and the words must ask for the whole change.
        """
        with self.service.store.db() as db:
            offer = self.reply_text({'fingerprint': f"{terms['line_id']}:{terms['version']}:{terms['digest']}"}, db)
        if offer is None:
            return self.judged(job, brief, self.change_text(brief, terms), words=words)
        return self.service.decision_judge.offer_accepted(
            words, f"{el.line_name(brief)} (version {terms['version']})", offer, work_id=job['id']).outcome == JUDGMENT_YES

    @classmethod
    def change_text(cls, brief, terms):
        text = (f"confirm the terms of the entrusted line {el.line_name(brief)!r}, version {terms['version']}, exactly as "
                f"follows. Summary: {terms['summary']} Target: {terms['target']}. Largest accepted loss: "
                f"{terms['largest_loss']}. Horizon: {terms['horizon']}. Review every {terms['review_every_days']} days. "
                f"Constraints: {terms['constraints'] or 'none'}. Defaults: {terms['defaults'] or 'none'}.")

        return text + cls.rule_change_text(terms)

    @staticmethod
    def rule_change_text(terms, lang=None):
        change = terms.get('rule_change')
        return ('\n' + msg('lines.terms_rule_change', lang or 'ko', before=change['before'], after=change['after'])
                if change else '')

    def confirm_by_words(self, job, brief, args):
        version = el.whole_days(args.get('terms_version'))
        if version is None:
            raise el.LineRefusal('terms_invalid', fields=('terms_version',))
        with self.service.store.db() as db:
            terms = self.terms.version(brief['line_id'], version, db)
        if terms is None:
            raise el.LineRefusal('terms_not_found')
        # #1951: only what the owner wrote after seeing the offer can answer it, also when it joined a running Work.
        words = '\n'.join(text for source, text in self.service.owner_request_messages(job)
                          if self.offer_precedes_message(source, terms))
        if not words or not self.accepted(job, brief, terms, words):
            raise el.LineRefusal('terms_owner_only')
        confirmed, changed = self.confirm(brief['line_id'], version, terms['digest'], by=lt.BY_WORDS, job=job)
        return {'line_id': brief['line_id'], 'terms': lt.public_terms(confirmed), 'terms_state': self.status(brief['line_id'])['state'],
                'changed': changed, 'next_step': msg('lines.terms_confirmed_next', version=confirmed['version'],
                                                     days=confirmed['review_every_days'])}

    def offer_precedes_message(self, job, terms):
        service = self.service
        fingerprint = f"{terms['line_id']}:{terms['version']}:{terms['digest']}"
        surface = service.surface_of(job)
        spoke = job.get('source_at')
        if surface is not None:
            kind = f"{el.NOTICE_TERMS}{terms['line_id']}:{terms['version']}"
            notice = service.store.notification_of(terms['written_in'], kind)
            if (notice and notice['state'] == 'sent' and notice.get('sent_at')
                    and notice['surface'] == surface.name and notice['chat_id'] == job.get('chat_id')
                    and notice['generation'] == surface.owner_generation() and notice['fingerprint'] == fingerprint):
                delivered = notice['sent_at']
            else:
                # #1913: the reply of the Work that drafted it, in this same conversation and pairing.
                delivered = self.reply_offered_at(terms['written_in'], job, fingerprint, same_chat=True)
            if spoke is None and surface.name == 'terminal':
                spoke = job['created']
        elif self.local_reply(job):
            delivered = self.reply_offered_at(terms['written_in'], job, fingerprint)
            if spoke is None:
                spoke = job['created']
        else:
            return False
        # A remote clock can be ahead of the host. Ingestion is an upper bound
        # on when the owner could have written a message already queued here.
        return delivered is not None and spoke is not None and delivered < min(spoke, job['created'])

    def reply_offered_at(self, work_id, job, fingerprint, *, same_chat=False):
        """When ``work_id``'s published reply in ``job``'s conversation showed this exact version, or None."""
        chat = ' AND j.chat_id IS ?' if same_chat else ''
        # A remote reply counts from when it was sent; a local one from when it was published.
        state = OFFER_DELIVERED if same_chat else OFFER_PUBLISHED
        with self.service.store.db() as db:
            offer = db.execute(
                "SELECT MIN(e.created) AS delivered FROM tool_events e JOIN jobs j ON j.id=e.job_id "
                "WHERE e.job_id=? AND e.tool=? AND e.status=? AND j.channel=? "
                "AND json_extract(e.detail,'$.fingerprint')=?" + chat,
                (work_id, REPLY_OFFER_EVENT, state, job['channel'], fingerprint,
                 *((job.get('chat_id'),) if same_chat else ()))).fetchone()
        return offer['delivered']

    def continue_by_words(self, job, brief):
        line_id = brief['line_id']
        status = self.status(line_id)
        if not status or status['state'] not in (lt.RUNNING, lt.REVIEW):
            raise el.LineRefusal('terms_not_running')
        running = status['running']
        change = (f"keep the confirmed terms of the entrusted line {el.line_name(brief)!r} (version {running['version']}) "
                  f"unchanged and continue")
        if not self.judged(job, brief, change):
            raise el.LineRefusal('terms_owner_only')
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.service.store.require_read_checkpoint_writer(db)
            self.terms.record(db, lt.ANSWERED_EVENT, line_id, job['id'], version=running['version'], answer='continue')
        return {'line_id': line_id, 'terms': lt.public_terms(running), 'terms_state': self.status(line_id)['state'],
                'next_step': msg('lines.terms_continued_next', version=running['version'])}

    # -- the owner-interaction path -------------------------------------------------------------------------

    def confirm(self, line_id, version, terms_digest, *, by, job, save=None):
        """Record the owner's confirmation and schedule reviews from the confirmed cadence.

        ``by`` is the owner-interaction path that called it.  The line's periodic account follows the review
        cadence from here (``account_every_days``), and is set up if the line has none.  ``save`` (#2182) writes
        the version to confirm in the same transaction, so an ordered change is never left waiting.
        """
        service = self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            brief = service.lines.current(line_id, db)
            if brief is None:
                raise el.LineRefusal('line_not_found')
            if brief['state'] != el.STATE_ACTIVE:
                raise el.LineRefusal('line_stopped')
            if save is not None:
                saved = save(db)
                version, terms_digest = saved['version'], saved['digest']
            terms, changed = self.terms.confirm(line_id, version, terms_digest, by=by, work_id=job['id'] if job else None, db=db)
            before = after = brief
            change = terms.get('rule_change') if changed else None
            if change:
                baseline = service.lines.version(line_id, change['line_version'], db=db)
                if (baseline is None or baseline['rules'] != brief['rules']
                        or not any(rule['text'] == change['before'] for rule in brief['rules'])):
                    raise lt.TermsRefusal('terms_stale', str(version))
            if changed and brief['account_every_days'] != terms['review_every_days']:
                before, after = service.lines.write(
                    line_id, job['id'] if job else None, None, 'revised',
                    lambda current: {**current, 'account_every_days': terms['review_every_days']}, db=db)
            if change:
                work_id = job['id'] if job else None
                now = service.preparations.clock()

                def replace_rule(current):
                    rules = [{'text': change['after'], 'from': work_id, 'at': now}
                             if rule['text'] == change['before'] else rule for rule in current['rules']]
                    return {**current, 'rules': rules}

                _prior, after = service.lines.write(line_id, work_id, after['version'], 'rule', replace_rule, db=db)
                checks.clear_line_plans(service.store, db, line_id)
        if change and job is not None and by in (lt.BY_BUTTON, lt.BY_REQUEST):
            # #1913: confirmed by words or a reaction, the answer to that act says the new rule.
            untold = self.ps.line_rule_notice(job, line_id, after['version'], in_reply=by == lt.BY_REQUEST)
            if untold:
                with service.store.db() as db:
                    service.record_conversation_notice(untold, job=job, db=db)
        if after['account_every_days'] != before['account_every_days']:
            self.ps.retime_line_account(before, after)
        if changed and job is not None and self.ps.line_account_row(line_id) is None:
            try:
                self.ps.ensure_line_account(job, after)
            except prep.PreparationRefusal as exc:
                LOG.warning('line review not scheduled id=%s code=%s', line_id, exc.code)
        LOG.info('line terms confirmed id=%s version=%s by=%s changed=%s', line_id, terms['version'], by, changed)
        return terms, changed

    def confirm_by_button(self, notification):
        """The confirmation notice's button: exactly the version and digest the notice was bound to.

        Returns the confirmed terms, or None when the notice no longer applies (a newer version, a stopped line).
        """
        parts = str(notification.get('fingerprint') or '').split(':')
        if len(parts) != 3 or not parts[1].isdecimal():
            return None
        line_id, version, terms_digest = parts
        if self.later_words(notification['fingerprint'], notification.get('job_id')) != CLEAR:
            return None
        job = self.service.store.job(notification['job_id']) if notification.get('job_id') else None
        try:
            terms, _changed = self.confirm(line_id, int(version), terms_digest, by=lt.BY_BUTTON, job=job)
        except (lt.TermsRefusal, el.LineRefusal):
            return None
        return terms

    def confirm_offered(self, fingerprint, work_id, *, by):
        """Confirm the exact version a reply showed (#1913); the confirmed terms, or None when it no longer applies."""
        parts = str(fingerprint or '').split(':')
        if len(parts) != 3 or not parts[1].isdecimal():
            return None
        line_id, version, terms_digest = parts
        if self.later_words(fingerprint, work_id) != CLEAR:
            return None
        job = self.service.store.job(work_id) if work_id else None
        try:
            terms, _changed = self.confirm(line_id, int(version), terms_digest, by=by, job=job)
        except (lt.TermsRefusal, el.LineRefusal):
            return None
        return terms

    def later_words(self, fingerprint, work_id):
        """Whether the owner's words since these terms were written replaced them (#2123); no model call."""
        later = self.service.later_instructions
        job, item = self.service.store.job(work_id) if work_id else None, later.terms_item(fingerprint)
        return later.state(job, item) if job and item else CLEAR

    def not_confirmed_text(self, notification):
        """Why a confirm press applied nothing."""
        found = self.later_words(notification.get('fingerprint'), notification.get('job_id'))
        return msg({UNCHECKED: 'notice.later_words_unchecked', REPLACED: 'notice.later_words_replaced'}.get(
            found, 'lines.terms_stale_button'))

    def open_offer(self, fingerprint, db):
        """``(brief, latest, running)`` while ``fingerprint`` names the latest, unconfirmed version; else None."""
        parts = str(fingerprint or '').split(':')
        if len(parts) != 3 or not parts[1].isdecimal():
            return None
        line_id, version, terms_digest = parts
        brief = self.service.lines.readable(line_id, db)
        if brief is None or brief['state'] != el.STATE_ACTIVE:
            return None
        terms = self.terms
        latest = terms.latest(line_id, db)
        running = terms.confirmed(line_id, db)
        if (latest is None or latest['version'] != int(version) or latest['digest'] != terms_digest
                or running and running['version'] == latest['version']):
            return None
        return brief, latest, running

    def reply_text(self, offer, db):
        """The exact terms a reply closes with (#1913), while that version is still the latest, unconfirmed one."""
        found = self.open_offer(offer.get('fingerprint'), db)
        if found is None:
            return None
        brief, latest, running = found
        # #1917 review: in the owner's language, decided once when offered, since AI text is not translated later.
        lang = offer.get('lang') or 'ko'
        previous = msg('lines.terms_previous_applies' if running else 'lines.terms_none_applies', lang)
        # #1953: a change shows only what differs from the terms that run now; the version itself is internal.
        changed = [name for name in OFFER_FIELDS if not running or latest[name] != running[name]]
        items = '\n'.join(msg(f'lines.terms_item_{name}', lang, value=latest[name] or msg('label.none', lang))
                          for name in changed or OFFER_FIELDS)
        return self.service._redact_known_secrets(msg(
            'lines.terms_change_in_reply' if running and changed else 'lines.terms_in_reply', lang,
            title=el.line_name(brief), items=items, previous=previous) + self.rule_change_text(latest, lang))

    def notice_text(self, notification, db=None):
        """The confirmation notice's text while its version is still the latest, unconfirmed one; else None."""
        service = self.service
        parts = str(notification.get('fingerprint') or '').split(':')
        if len(parts) != 3 or not parts[1].isdecimal():
            return None
        if db is None:
            with service.store.db() as conn:
                return self.notice_text(notification, db=conn)
        found = self.open_offer(notification.get('fingerprint'), db)
        if found is None:
            return None
        brief, latest, running = found
        previous = msg('lines.terms_previous_applies' if running else 'lines.terms_none_applies')
        return service._redact_known_secrets(msg(
            'lines.terms_notice', title=el.line_name(brief), summary=latest['summary'],
            target=latest['target'], loss=latest['largest_loss'], horizon=latest['horizon'],
            days=latest['review_every_days'], constraints=latest['constraints'] or msg('label.none'),
            defaults=latest['defaults'] or msg('label.none'), previous=previous) + self.rule_change_text(latest))

    # -- what runs, reads and stops are told -----------------------------------------------------------------

    def read_part(self, line_id):
        """``entrusted_line`` read: the terms status and its text, or {} for a line without terms."""
        status = self.status(line_id)
        if status is None:
            return {}
        return {'terms': lt.public_status(status), 'terms_text': self.text(status)}

    @staticmethod
    def terms_line(terms):
        return msg('lines.terms_running', version=terms['version'], target=terms['target'], loss=terms['largest_loss'],
                   horizon=terms['horizon'], days=terms['review_every_days'],
                   constraints=terms['constraints'] or msg('label.none'), defaults=terms['defaults'] or msg('label.none'))

    @staticmethod
    def pending_line(terms):
        # #1994: the method the AI filled in is its own judgment, so a run reads it and does not wait for the draft.
        return msg('lines.terms_pending', version=terms['version'], defaults=terms['defaults'] or msg('label.none'))

    def text(self, status):
        parts = []
        if status['running'] is not None:
            parts.append(self.terms_line(status['running']))
        if status['state'] == lt.ENDED:
            parts.append(msg('lines.terms_ended', horizon=status['running']['horizon']))
        if status['pending'] is not None:
            parts.append(self.pending_line(status['pending']))
        return '\n'.join(parts)

    def run_text(self, job, row):
        """What a run of the line reads about its terms; an account run with running terms is also the review.

        A review is opened once per run; the previous review's missing answer is told once.
        """
        line_id = row['line_id']
        service = self.service
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            brief = service.lines.readable(line_id, db)
            status = self.terms.status(line_id, db, today=self.today(db),
                                       line_active=bool(brief and brief['state'] == el.STATE_ACTIVE))
            if status is None:
                return ''
            text = self.text(status)
            if row.get('origin') == prep.ORIGIN_LINE_ACCOUNT and status['running'] is not None:
                text += '\n' + msg('lines.terms_review')
                if status['state'] != lt.ENDED and self.terms.open_review_once(line_id, job['id'],
                                                                               status['running']['version'], db):
                    text += '\n' + msg('lines.terms_unanswered', version=status['running']['version'])
        return text

    def stop_note(self, line_id):
        """After a stop of a line with confirmed terms: ask about unwinding what is open, never assume it."""
        status = self.status(line_id)
        return msg('lines.terms_stop_unwind') if status and status['running'] is not None else ''
