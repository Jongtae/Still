"""Whether the owner's later words replaced what a prepared notice says or offers (#2123).

A Work prepares its memory ask, its rule-change notice and its terms confirmation from the instruction it
was given.  They are sent after its reply, and an ask waits for a press for up to a day, so the owner may
have said something newer by then.  The rows they are bound to cannot show that: the newer message's own
Work has often not changed anything yet.

The owner's AI judges it from the owner's words (``ConversationJudgments.later_words_replace``), once per
item and set of messages, and only when such a message exists:

- **before a notice is sent** (``held``): off the delivery loop, while other notices go out.  A replaced
  memory proposal is withdrawn and replaced terms are not offered.  A replaced rule change waits until the
  newer message's Work ended and then tells only what is still in force, so a change is never left untold.
  Without a verdict the notice goes out as prepared: it is a notice, and its press is checked again.
- **before a yes is applied** (``state``): replaced content is never stored or confirmed by it, and content
  no verdict covers yet is not applied; the ask stays open.  The records page is not checked: there the
  owner reads the exact text and approves it in two steps, which is their newest word.

No, undo and stop never need a verdict: none of them brings an instruction back.
"""
import json
import threading
import time
from contextlib import contextmanager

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


def memory_item(row):
    return {'key': 'memory:' + row['id'], 'text': row['content'], 'at': row['created'], 'candidate': row}


class LaterInstructions:
    def __init__(self, service):
        self.service = service
        #: Notices being judged, and those judged without a verdict: ``(notification id, item, messages)``.
        self.flight, self.tried = {}, set()
        self.answer = threading.local()

    @contextmanager
    def answering(self, work_id):
        """While this thread applies one answer, its own message alone is no later instruction."""
        self.answer.work_id = work_id
        try:
            yield
        finally:
            self.answer.work_id = None

    # -- the owner's words since ----------------------------------------------------------------------------
    def messages(self, job, at):
        """The owner's own messages since ``job`` began that it had not read when it wrote something at ``at``.

        Any conversation counts, since there is one owner.  The message that is itself
        the answer being applied (``answering``) is left out when it is the only one; after others it is the
        owner's newest word and may take their change back.
        """
        service = self.service
        with service.store.db() as db:
            rows = [dict(row) for row in db.execute(
                'SELECT * FROM jobs WHERE created>? AND owner_typed=1 AND id!=? ORDER BY created', (job['created'], job['id']))]
            read = {row['source_job_id'] for row in db.execute(
                'SELECT source_job_id FROM work_steers WHERE job_id=? AND delivered_at IS NOT NULL AND delivered_at<=?',
                (job['id'], at))}
        found = [row for row in rows if row['id'] not in read and service.owner_typed_work(row)
                and not service.store.work_request_forgotten(row['id'])]
        return [] if [row['id'] for row in found] == [getattr(self.answer, 'work_id', None)] else found

    def _recorded(self, job, key, messages):
        """The verdict recorded for one item and exactly these ``messages``, or None."""
        with self.service.store.db() as db:
            rows = db.execute("SELECT status,detail FROM tool_events WHERE job_id=? AND tool=? AND json_extract(detail,'$.item')=? "
                              "ORDER BY id DESC", (job['id'], EVENT, key)).fetchall()
        ids = {row['id'] for row in messages}
        return next((row['status'] for row in rows if set(json.loads(row['detail'])['messages']) == ids), None)

    def replaced(self, job, item):
        """Whether the item is not to be sent as current: replaced by the last verdict that exists, even when a
        message since then could not be judged."""
        found = self.state(job, item)
        if found != UNCHECKED:
            return found == REPLACED
        ids = {row['id'] for row in self.messages(job, item['at'])}
        with self.service.store.db() as db:
            rows = db.execute("SELECT status,detail FROM tool_events WHERE job_id=? AND tool=? AND json_extract(detail,'$.item')=? "
                              "ORDER BY id DESC", (job['id'], EVENT, item['key'])).fetchall()
        return next((row['status'] for row in rows if set(json.loads(row['detail'])['messages']) <= ids), None) == REPLACED

    def state(self, job, item):
        """``clear``, ``replaced`` or ``unchecked`` from what is recorded; asks no model."""
        messages = self.messages(job, item['at'])
        return (self._recorded(job, item['key'], messages) or UNCHECKED) if messages else CLEAR

    def judge(self, job, item):
        """``state`` after asking the owner's AI when no verdict covers these messages.  Never under ``service.lock``.

        A newer message is judged together with the earlier ones, so words that take a change back count too
        (within one page of ``WORDS_CHARS``; beyond it any replaced page decides).
        """
        service = self.service
        messages = self.messages(job, item['at'])
        found = self._recorded(job, item['key'], messages) if messages else CLEAR
        if found:
            return found
        pages = [[]]
        for row in messages:
            if pages[-1] and sum(len(other['message']) for other in pages[-1]) + len(row['message']) > WORDS_CHARS:
                pages.append([])
            pages[-1].append(row)
        request = service.owner_request_messages(job) if service.owner_typed_work(job) else []
        asked, status = '\n'.join(text for _source, text in request), CLEAR
        for page in pages:
            words = '\n\n'.join(service._redact_known_secrets(row['message']) for row in page)
            try:
                # Each Work whose words this reads lists the call in its information-use record too.
                with service.judgments_read([job['id'], *(source['id'] for source, _text in request), *(row['id'] for row in page)]):
                    outcome = service.decision_judge.later_words_replace(item['text'], asked, words, work_id=job['id']).outcome
            except Exception as exc:  # noqa: BLE001 - no verdict; the caller decides what that means
                LOG.warning('later instruction judgment failed work=%s kind=%s', job['id'], type(exc).__name__)
                return UNCHECKED
            if outcome == JUDGMENT_YES:
                status = REPLACED
                break
            if outcome != JUDGMENT_NO:
                return UNCHECKED
        with service.store.db() as db:
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'], EVENT, status, json.dumps({'item': item['key'], 'messages': [row['id'] for row in messages]}),
                        time.time()))
        LOG.info('later instruction work=%s item=%s verdict=%s', job['id'], item['key'].split(':')[0], status)
        return status

    # -- memory proposals -----------------------------------------------------------------------------------
    def check_memory(self, job, *, only=None):
        """Judge ``job``'s pending proposals and withdraw the replaced ones; returns the ids still unchecked."""
        unchecked = set()
        for row in self.service.store.memory_candidates(MEMORY_OWNER, job['id'], limit=101):
            if only is not None and row['id'] not in only:
                continue
            item = memory_item(row)
            found = self.judge(job, item)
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
        if since is not None and time.monotonic() - since < HOLD_SECONDS:
            return True
        open_items, waiting = [], False
        for item in self.items(notification):
            found = self.state(job, item)
            if found == UNCHECKED and since is None:
                messages = tuple(row['id'] for row in self.messages(job, item['at']))
                mark = (notification['id'], item['key'], messages)
                if mark not in self.tried:
                    open_items.append((item, mark))
                    continue
            if self.replaced(job, item) and kind.startswith(el.NOTICE_RULE):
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
        ids = [row['id'] for row in self.messages(job, item['at'])]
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
