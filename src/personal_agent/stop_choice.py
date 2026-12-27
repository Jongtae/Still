"""#2233: a stop that could mean more than one Work is asked about with buttons, never guessed.

The question is one ``telegram_notifications`` row (kind ``stop_choice``) on the owner's stop message; ``fingerprint`` holds
the listed Works in the order shown.  Only a press settles it: a typed answer was measured and read wrongly too often
(``evals/records/2233-which-to-stop``), so it stays an ordinary message.  A chat without these buttons is not asked.
"""
import json
import time

from . import preparations as prep
from . import work_status as ws
from .entrusted_lines import excerpt
from .messages import msg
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

    def name(self, work_id):
        """A Work in the owner's own words, short and redacted."""
        store = self.service.store
        return (msg('stop_choice.forgotten') if store.work_request_forgotten(work_id)
                else excerpt(self.service._redact_known_secrets(store.job(work_id)['message']), 60))

    def asks(self, message):
        """Whether the chat ``message`` was typed in can show the buttons."""
        return getattr(self.service.surface_of(message), 'asks_which_to_stop', False)

    def consider(self, work_id, message, steered=None):
        """``message`` was read as a stop of ``work_id``: ask when another could be meant; whether it was asked.

        A run Still started in the same chat counts, though it is not offered: stopping it is not this stop's to do.
        ``steered``: the Work the steer judgment gave the message to; it gets the words too, before its next change.
        """
        works = [work['id'] for work in self.candidates(message)] if self.asks(message) else ()
        if work_id not in works:
            return False
        with self.service.store.db() as db:
            here = db.execute("SELECT id FROM jobs WHERE status='running' AND channel=? AND chat_id IS ? AND id!=?",
                              (message['channel'], message['chat_id'], message['id'])).fetchall()
        return len({*works, *(row['id'] for row in here)}) > 1 and self.ask(message, works, steered)

    def ask(self, message, listed, steered):
        """Answer ``message`` with the question, in one transaction; an open one is replaced.  False when it was handled meanwhile."""
        service, surface = self.service, self.service.surface_of(message)
        with service.lock, service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if steered:
                service.steer_service.record_steer(db, steered, message['id'], message['message'])
            if not service.continuity.answer_message(message, self.text(listed), db):
                return False
            db.execute(f"UPDATE telegram_notifications SET state='cancelled' WHERE kind='{KIND}' AND state IN ('queued','sending','sent')")
            service.store.telegram.queue_notification(message['id'], message['chat_id'], surface.owner_generation(), KIND,
                                                      json.dumps(listed), surface.name, db=db)
            db.execute("UPDATE jobs SET delivery='none' WHERE id=?", (message['id'],))      # the notice carries the question
        service._clear_queued_presence(message)
        return True

    def buttons(self, listed):
        """``(answer, label)`` per button: one per Work, all of them, none."""
        return [*((str(number), f'{number}. {self.name(work)}') for number, work in enumerate(listed, 1)),
                *([('all', msg('stop_choice.button_all'))] if len(listed) > 1 else []), ('none', msg('stop_choice.button_none'))]

    def text(self, listed):
        return msg('stop_choice.ask', works='\n'.join(f'{number}. {self.name(work)}' for number, work in enumerate(listed, 1)))

    def open(self, notification):
        """The Works ``notification`` lists while it can still be answered, else None."""
        return json.loads(notification['fingerprint']) if time.time() < notification['created'] + OPEN_SECONDS else None

    def settle(self, notification_id, answer):
        """A press: end exactly the Work numbered ``answer``, ``all`` listed or ``none``, once; what the owner is told."""
        service = self.service
        with service.lock:
            notification = service.store.notification(notification_id)
            if notification['state'] != 'sent' or time.time() >= notification['created'] + OPEN_SECONDS:
                return msg('stop_choice.stale')
            listed, stopped, ended = json.loads(notification['fingerprint']), [], []
            for number, work in enumerate(listed, 1):
                if answer in ('all', str(number)):
                    (stopped if service.continuity._stop_owner_work(work) else ended).append('· ' + self.name(work))
            # Last: a press cut off before every stop was kept can be pressed again, and a repeated stop changes nothing.
            service.store.update_notification(notification_id, 'stop_choice_answered')
        if answer == 'none':
            return msg('stop_choice.none')
        return '\n'.join([msg('stop_choice.stopped'), *stopped] * bool(stopped) + [msg('stop_choice.ended'), *ended] * bool(ended))
