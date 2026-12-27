"""#2233: a stop that could mean more than one Work is asked about, never guessed.

The question is one ``telegram_notifications`` row (kind ``stop_choice``) on the owner's stop message, so its buttons, its
delivery and its typed answer are the existing ones (``owner_acts``, an open item with numbered entries).  ``fingerprint``
holds the listed Works in the order shown.  One question is open at a time; it says nothing and stops nothing by itself.
"""
import json
import time

from . import preparations as prep
from . import work_status as ws
from .entrusted_lines import excerpt
from .messages import msg
from .owner_acts import KIND_STOP, WEB
from .quickstart_service import BROWSER_REQUESTS_KEY, LANE_COMMAND

KIND = 'stop_choice'
#: How long the question can be answered; the Works run on meanwhile.
OPEN_SECONDS = 600


class StopChoices:
    def __init__(self, service):
        self.service = service

    def candidates(self, message):
        """The Works a stop typed as ``message`` could mean, oldest first: the owner's own, running or waiting for an approval."""
        service, waiting = self.service, list(self.service.store.config(BROWSER_REQUESTS_KEY, {}) or {})
        with service.store.db() as db:
            rows = [dict(row) for row in db.execute(
                "SELECT * FROM jobs WHERE owner_typed=1 AND id!=? AND (status='running' OR id IN (%s) AND status IN %s) "
                'ORDER BY created' % (','.join('?' * len(waiting)), ws.sql_in(('queued', *ws.RESUMABLE_CONTINUATION))),
                (message['id'], *waiting))]
        commands = service.lane_work_ids(LANE_COMMAND)
        return [row for row in rows if row['id'] not in commands
                and (row['channel'] == prep.CHANNEL_WEB or service.surface_of(row) is not None)
                and (row['status'] == 'running' or service.step_approval_pending(row['id']))]

    def unclear(self, message, works):
        """Whether more than one Work could be meant; a run Still started in the same chat counts, though it is not offered."""
        with self.service.store.db() as db:
            here = db.execute("SELECT id FROM jobs WHERE status='running' AND channel=? AND chat_id IS ? AND id!=?",
                              (message['channel'], message['chat_id'], message['id'])).fetchall()
        return len({work['id'] for work in works} | {row['id'] for row in here}) > 1

    def name(self, work_id):
        """A Work in the owner's own words, short and redacted."""
        store = self.service.store
        return (msg('stop_choice.forgotten') if store.work_request_forgotten(work_id)
                else excerpt(self.service._redact_known_secrets(store.job(work_id)['message']), 60))

    def consider(self, work_id, message):
        """The follow-up judgment read ``message`` as a stop of ``work_id``: ask when another could be meant; whether it was asked."""
        works = self.candidates(message)
        return work_id in {work['id'] for work in works} and self.unclear(message, works) and self.ask(message, works)

    def read(self, message_id, text):
        """The judged answer of a typed message to the question open in its conversation, or None; no question, no judgment."""
        acts, message = self.service.owner_acts, self.service.store.job(message_id)
        if not any(item['kind'] == KIND_STOP for item in acts.open_items(message)):
            return None
        surface = self.service.surface_of(message)
        answer = acts.read(message, text, target=surface.reply_to(message_id) if surface else None,
                           before=message.get('source_at') or message.get('created'))
        return answer if answer and answer['item']['kind'] == KIND_STOP else None

    def answer(self, message_id, answer):
        """Settle a typed answer at once, beside the Works that run, instead of in the message's own turn."""
        message = self.service.store.job(message_id)
        said = self.service.owner_acts.settle(answer, message)['text'] + ('\n' + msg('stop_choice.rest') if answer['rest'] else '')
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            return self.service.continuity.answer_message(message, said, db)

    def ask(self, message, works):
        """Answer ``message`` with the question, in one transaction; False when the message was handled meanwhile."""
        service, listed, now = self.service, [work['id'] for work in works], time.time()
        surface = service.surface_of(message)
        text, by = self.text(listed), surface or WEB
        with service.lock, service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not service.continuity.answer_message(message, text, db):
                return False
            db.execute(f"UPDATE telegram_notifications SET state='replaced' WHERE kind='{KIND}' AND state IN ('queued','sending','sent')")
            row = service.store.telegram.queue_notification(message['id'], message['chat_id'] or 0, surface.owner_generation() if surface else '',
                                                            KIND, json.dumps(listed), by.name, db=db)
            if surface:     # the notice carries the question
                db.execute("UPDATE jobs SET delivery='none' WHERE id=?", (message['id'],))
            else:
                db.execute("UPDATE telegram_notifications SET state='sent',sent_at=? WHERE id=?", (now, row['id']))
        service._clear_queued_presence(message)
        return True

    def buttons(self, listed):
        """``(answer, label)`` per button: one per Work, all of them, none."""
        return [*((str(number), f'{number}. {self.name(work)}') for number, work in enumerate(listed, 1)),
                *([('all', msg('stop_choice.button_all'))] if len(listed) > 1 else []), ('none', msg('stop_choice.button_none'))]

    def text(self, listed):
        return msg('stop_choice.ask', works='\n'.join(f'{number}. {self.name(work)}' for number, work in enumerate(listed, 1)))

    def open(self, notification):
        """The Works ``notification`` lists while it can still be answered and one of them has not ended, else None."""
        listed = json.loads(notification['fingerprint'])
        alive = [work for work in listed if (self.service.store.job(work) or {}).get('status') == 'running'
                 or self.service.step_approval_pending(work)]
        return listed if alive and time.time() < notification['created'] + OPEN_SECONDS else None

    def item(self, notification, base):
        """The question as an open item for the owner-act judgment, or None."""
        listed = self.open(notification)
        return listed and {**base, 'kind': KIND_STOP, 'shown_text': self.text(listed), 'entries': len(listed),
                           'shown_at': notification['sent_at'], 'expires_at': notification['created'] + OPEN_SECONDS}

    def settle(self, notification_id, picked):
        """End exactly the Works numbered in ``picked`` (all when empty, none when None), once; what the owner is told."""
        service = self.service
        with service.lock:
            notification = service.store.notification(notification_id)
            if notification['state'] != 'sent' or time.time() >= notification['created'] + OPEN_SECONDS:
                return msg('stop_choice.stale')
            service.store.update_notification(notification_id, 'stop_choice_answered')
            if picked is None:
                return msg('stop_choice.none')
            listed, stopped, ended = json.loads(notification['fingerprint']), [], []
            for number, work in enumerate(listed, 1):
                if not picked or number in picked:
                    (stopped if service.continuity._stop_owner_work(work) else ended).append('· ' + self.name(work))
        return '\n'.join([msg('stop_choice.stopped'), *stopped] * bool(stopped) + [msg('stop_choice.ended'), *ended] * bool(ended))
