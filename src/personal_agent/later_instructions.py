"""Whether the owner's later words replaced what a prepared notice says or offers (#2123).

A Work prepares its memory ask, its rule-change notice and its terms confirmation from the instruction it
was given.  They are sent after its reply, and an ask waits for a press for up to a day, so the owner may
have said something newer by then.  The rows they are bound to cannot show that: the newer message's own
Work has often not changed anything yet.

The owner's AI judges it from the owner's words (``ConversationJudgments.later_words_replace``), once per
item and message, and only when such a message exists:

- **before a notice is sent** (``held``): off the delivery loop, while other notices go out.  A replaced
  memory proposal is withdrawn and replaced terms are not offered.  A replaced rule change waits until the
  newer message's Work ended and then tells only what is still in force, so a change is never left untold.
  Without a verdict the notice goes out as prepared: it is a notice, and its press is checked again.
- **before a yes is applied** (``state``): replaced content is never stored or confirmed by it, and content
  no verdict covers yet is not applied; the ask stays open.

No, undo and stop never need a verdict: none of them brings an instruction back.
"""
import hmac
import json
import time

from . import entrusted_lines as el
from . import work_status as ws
from .agent_runtime import MEMORY_OWNER
from .conversation_handoff import JUDGMENT_NO, JUDGMENT_YES
from .quickstart_service import LOG, MEMORY_PROMPT_KINDS

EVENT = 'later_instruction'
CLEAR, REPLACED, UNCHECKED = 'clear', 'replaced', 'unchecked'
#: The owner's later words one judgment reads; more are judged in further calls, oldest first.
WORDS_CHARS = 12000
#: How long one notice may wait for its judgment before it goes out as prepared.
HOLD_SECONDS = 45
#: How far back a records-page proposal looks for the Work that made it.
ORIGIN_SECONDS = 86400


def memory_item(row):
    return {'key': 'memory:' + row['id'], 'text': row['content'], 'at': row['created'], 'candidate': row}


class LaterInstructions:
    def __init__(self, service):
        self.service = service
        #: Notices being judged, and those judged without a verdict: ``(notification id, item, messages)``.
        self.flight, self.tried = {}, set()

    # -- the owner's words since ----------------------------------------------------------------------------
    def messages(self, job, at, *, exclude=None):
        """The owner's own messages since ``job`` began that it had not read when it wrote something at ``at``.

        Any conversation counts, since there is one owner.  ``exclude`` is the Work of the message that is
        itself the answer being applied.
        """
        service = self.service
        with service.store.db() as db:
            rows = [dict(row) for row in db.execute(
                'SELECT * FROM jobs WHERE created>? AND owner_typed=1 AND id!=? ORDER BY created', (job['created'], job['id']))]
            read = {row['source_job_id'] for row in db.execute(
                'SELECT source_job_id FROM work_steers WHERE job_id=? AND delivered_at IS NOT NULL AND delivered_at<=?',
                (job['id'], at))}
        return [row for row in rows if row['id'] not in read and row['id'] != exclude and service.owner_typed_work(row)
                and not service.store.work_request_forgotten(row['id'])]

    def _recorded(self, job, key):
        """``(replacing messages, judged messages)`` recorded for one item."""
        with self.service.store.db() as db:
            rows = db.execute("SELECT status,detail FROM tool_events WHERE job_id=? AND tool=? AND json_extract(detail,'$.item')=?",
                              (job['id'], EVENT, key)).fetchall()
        replacing, judged = set(), set()
        for row in rows:
            messages = json.loads(row['detail'])['messages']
            judged.update(messages)
            if row['status'] == REPLACED:
                replacing.update(messages)
        return replacing, judged

    def state(self, job, item, *, exclude=None):
        """``clear``, ``replaced`` or ``unchecked`` from what is recorded; asks no model."""
        replacing, judged = self._recorded(job, item['key'])
        if replacing:
            return REPLACED
        return CLEAR if all(row['id'] in judged for row in self.messages(job, item['at'], exclude=exclude)) else UNCHECKED

    def judge(self, job, item, *, exclude=None):
        """``state`` after asking the owner's AI about the messages no verdict covers.  Never under ``service.lock``."""
        service = self.service
        replacing, judged = self._recorded(job, item['key'])
        if replacing:
            return REPLACED
        pages = [[]]
        for row in self.messages(job, item['at'], exclude=exclude):
            if row['id'] in judged:
                continue
            if pages[-1] and sum(len(other['message']) for other in pages[-1]) + len(row['message']) > WORDS_CHARS:
                pages.append([])
            pages[-1].append(row)
        asked = service.owner_request_words(job) if service.owner_typed_work(job) else ''
        for page in filter(None, pages):
            words = '\n\n'.join(service._redact_known_secrets(row['message']) for row in page)
            try:
                outcome = service.decision_judge.later_words_replace(item['text'], asked, words, work_id=job['id']).outcome
            except Exception as exc:  # noqa: BLE001 - no verdict; the caller decides what that means
                LOG.warning('later instruction judgment failed work=%s kind=%s', job['id'], type(exc).__name__)
                return UNCHECKED
            if outcome not in (JUDGMENT_YES, JUDGMENT_NO):
                return UNCHECKED
            status = REPLACED if outcome == JUDGMENT_YES else CLEAR
            with service.store.db() as db:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job['id'], EVENT, status, json.dumps({'item': item['key'], 'messages': [row['id'] for row in page]}),
                            time.time()))
            LOG.info('later instruction work=%s item=%s verdict=%s', job['id'], item['key'].split(':')[0], status)
            if status == REPLACED:
                return REPLACED
        return CLEAR

    # -- memory proposals -----------------------------------------------------------------------------------
    def check_memory(self, job, *, exclude=None, only=None):
        """Judge ``job``'s pending proposals and withdraw the replaced ones; returns the ids still unchecked."""
        unchecked = set()
        for row in self.service.store.memory_candidates(MEMORY_OWNER, job['id'], limit=101):
            if only is not None and row['id'] not in only:
                continue
            item = memory_item(row)
            found = self.judge(job, item, exclude=exclude)
            if found == REPLACED:
                self.withdraw(job, row)
            elif found == UNCHECKED:
                unchecked.add(row['id'])
        return unchecked

    def withdraw(self, job, row):
        """End one proposal the owner's later words replaced; an answered one stays as answered."""
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM memory_approvals WHERE subject_id=?', (row['id'],))
            return db.execute("UPDATE memory_candidates SET state='retracted',decided=? WHERE id=? AND state='pending'",
                              (time.time(), row['id'])).rowcount == 1

    def origin(self, candidate):
        """The Work that made a proposal the owner opened on the records page, or None (an import has none)."""
        store = self.service.store
        key = str(candidate.get('work_ref') or '').removeprefix('workref:')
        with store.db() as db:
            ids = [row['id'] for row in db.execute('SELECT id FROM jobs WHERE created<=? AND created>=? ORDER BY created DESC',
                                                   (candidate['created'], candidate['created'] - ORIGIN_SECONDS))]
        return next((store.job(work_id) for work_id in ids if hmac.compare_digest(store._work_binding(work_id), key)), None)

    # -- terms ----------------------------------------------------------------------------------------------
    def terms_item(self, fingerprint):
        """What confirming exactly ``fingerprint`` would put in force, or None when it is no longer open."""
        terms = self.service.preparations_service.terms_service
        with self.service.store.db() as db:
            found = terms.open_offer(fingerprint, db)
        text = terms.notice_text({'fingerprint': fingerprint}) if found else None
        return {'key': 'terms:' + fingerprint, 'text': text, 'at': found[1]['saved']} if text else None

    # -- before a notice is sent ----------------------------------------------------------------------------
    def items(self, notification):
        """What one queued notice says or offers from its Work's instruction; [] for a notice of another kind."""
        service, kind = self.service, notification['kind']
        if kind in MEMORY_PROMPT_KINDS:
            return [memory_item(row) for row in service.pending_memory_candidates(notification['job_id'])[0]]
        if kind.startswith(el.NOTICE_TERMS):
            item = self.terms_item(notification.get('fingerprint') or '')
            return [item] if item else []
        if kind.startswith(el.NOTICE_RULE):
            line_id, _sep, versions = str(notification.get('fingerprint') or '').partition(':')
            told = el.rule_notice_range(versions)
            text = service.preparations_service.line_notice_text(notification)
            version = service.lines.version(line_id, told[1]) if told and text else None
            return [{'key': f"rule:{notification['fingerprint']}", 'text': text, 'at': version['saved']}] if version else []
        return []

    def held(self, notification):
        """Whether this queued notice waits for now: for its judgment, or for the Work that replaces its rules."""
        kind = notification['kind']
        if not (kind in MEMORY_PROMPT_KINDS or kind.startswith((el.NOTICE_TERMS, el.NOTICE_RULE))):
            return False
        service = self.service
        job = service.store.job(notification.get('job_id'))
        if not job:
            return False
        since = self.flight.get(notification['id'])
        if since is not None:
            return time.monotonic() - since < HOLD_SECONDS
        open_items, waiting = [], False
        for item in self.items(notification):
            found = self.state(job, item)
            if found == UNCHECKED:
                messages = tuple(row['id'] for row in self.messages(job, item['at']))
                mark = (notification['id'], item['key'], messages)
                if mark not in self.tried:
                    open_items.append((item, mark))
            elif found == REPLACED and kind.startswith(el.NOTICE_RULE):
                waiting = waiting or self._replacing_work_active(job, item)
        if not open_items:
            return waiting

        def judge():
            try:
                for item, mark in open_items:
                    found = self.judge(job, item)
                    if found == REPLACED and 'candidate' in item:
                        self.withdraw(job, item['candidate'])
                    elif found == UNCHECKED:
                        self.tried.add(mark)
            except Exception as exc:  # noqa: BLE001 - a background check never keeps a notice
                LOG.warning('later instruction check failed work=%s kind=%s', job['id'], type(exc).__name__)
                self.tried.update(mark for _item, mark in open_items)
            finally:
                self.flight.pop(notification['id'], None)
        self.flight[notification['id']] = time.monotonic()
        try:
            service.steer_spawn(judge)
        except Exception:
            self.flight.pop(notification['id'], None)
            return False
        # Judged already when the seam ran it inline.
        return True if notification['id'] in self.flight else self.held(notification)

    def _replacing_work_active(self, job, item):
        """Whether the Work of a replacing message, or the Work it was handed to, has not ended yet."""
        ids = sorted(self._recorded(job, item['key'])[0])
        marks = ','.join('?' * len(ids))
        with self.service.store.db() as db:
            return db.execute(f"SELECT 1 FROM jobs WHERE status IN {ws.sql_in(ws.ACTIVE)} AND id!=? AND (id IN ({marks}) OR id IN "
                              f"(SELECT job_id FROM work_steers WHERE source_job_id IN ({marks}))) LIMIT 1",
                              (job['id'], *ids, *ids)).fetchone() is not None

    def next_notice(self, surface):
        """The next queued notice of ``surface`` that need not wait, or None."""
        service, waiting = self.service, []
        while True:
            notification = service.store.next_notification(surface, service.lane_work_ids(), waiting)
            if not notification or not self.held(notification):
                return notification
            waiting.append(notification['id'])
