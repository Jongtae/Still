"""#2233: buttons for the Works a stop could also have meant.

A stop that ends a Work ends it at once; the answer names it and offers the others.  Where nothing is ended, because several
Works run in the chat the stop was typed in, the same buttons ask which one.  Both are one ``telegram_notifications`` row
(kind ``stop_choice``) on the stop message; ``fingerprint`` holds ``works``, in the order shown, and ``base``, what was
already said ('' for a question).  Only a press settles it: a typed answer was measured and read wrongly too often
(``evals/records/2233-which-to-stop``).
"""
import json
import time

from . import preparations as prep
from . import work_status as ws
from .entrusted_lines import excerpt
from .messages import msg
from .quickstart_service import BROWSER_REQUESTS_KEY, LANE_COMMAND

KIND = 'stop_choice'
#: How long the buttons can be pressed.
OPEN_SECONDS = 600


class StopChoices:
    def __init__(self, service):
        self.service = service

    def candidates(self, message):
        """The Works a stop typed as ``message`` could mean, oldest first: the owner's own, running or waiting for an approval;
        none in a chat that cannot show the buttons."""
        if not getattr(self.service.surface_of(message), 'asks_which_to_stop', False):
            return []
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

    def after(self, message, ended, text):
        """``(works, base)`` to answer a stop that ended ``ended`` with: ``text`` alone when nothing else could be meant."""
        others = [work['id'] for work in self.candidates(message) if work['id'] != ended]
        return others, text + (f"\n\n{msg('stop_choice.which', ended=self.name(ended))}" if others else '')

    def stopped(self, message, ended, text):
        """End the turn of a stop that was carried out."""
        works, base = self.after(message, ended, text)
        if not works:
            return self.service.complete_continuity_turn(message, text)
        return self.answer(message, works, base)

    def ask(self, message, work_id):
        """``message`` was read as a stop of ``work_id`` while several Works run in its chat; whether the owner was asked."""
        works = [work['id'] for work in self.candidates(message)]
        return work_id in works and self.answer(message, works, '')

    def answer(self, message, works, base):
        with self.service.lock, self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            said = self.say(db, message, works, base)
        if said:    # the notice, sent or not, never clears the waiting reaction as a reply does
            self.service._clear_queued_presence(message)
        return said

    def say(self, db, message, works, base):
        """Answer ``message`` in the caller's transaction, with buttons when ``works``; False when it was handled meanwhile."""
        service, text = self.service, self.text(works, base)
        status = db.execute('SELECT status FROM jobs WHERE id=?', (message['id'],)).fetchone()['status']
        if not ws.is_active(status):
            return False
        if status == 'queued':      # answered before its own turn, which would have kept the owner's words
            db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id) VALUES (?,?,?,?,?,?)',
                       ('user', message['message'], message['channel'], time.time(), message.get('workspace_id'), message['id']))
        service.continuity.complete_continuity_turn(message, text, db=db)
        if works:
            # One set of buttons is open.  What a carried-out stop still has to say is sent, without its buttons.
            db.execute(f"UPDATE telegram_notifications SET fingerprint=json_set(fingerprint,'$.works',json('[]')) WHERE kind='{KIND}' "
                       "AND state IN ('queued','sending') AND json_extract(fingerprint,'$.base')!=''")
            db.execute(f"UPDATE telegram_notifications SET state='cancelled' WHERE kind='{KIND}' AND (state IN ('sent','unknown') "
                       "OR state IN ('queued','sending') AND json_extract(fingerprint,'$.base')='')")
            surface = service.surface_of(message)
            service.store.telegram.queue_notification(message['id'], message['chat_id'], surface.owner_generation(), KIND,
                                                      json.dumps({'works': works, 'base': base}), surface.name, db=db)
            db.execute("UPDATE jobs SET delivery='none' WHERE id=?", (message['id'],))      # the notice carries the answer
        return True

    def text(self, works, base):
        listed = '\n'.join(f'{number}. {self.name(work)}' for number, work in enumerate(works, 1))
        if not base:
            return msg('stop_choice.ask', works=listed) if works else msg('stop_choice.unsent')
        return base + (f"\n\n{msg('stop_choice.also', works=listed)}" if works else '')

    def read(self, notification):
        """``(works, base)`` of the row now; no works once they can no longer be chosen."""
        row = json.loads(notification['fingerprint'])
        return row['works'] if time.time() < notification['created'] + OPEN_SECONDS else [], row['base']

    def buttons(self, works, base):
        """``(answer, label)`` per button: one per Work, all of them, and for a question none."""
        return [*((str(number), f'{number}. {self.name(work)}') for number, work in enumerate(works, 1)),
                *([('all', msg('stop_choice.button_all'))] if len(works) > 1 else []),
                *([('none', msg('stop_choice.button_none'))] if works and not base else [])]

    def end(self, work_id):
        """End a listed Work, also one that is queued or parked for the owner; False only when it has ended."""
        service, job = self.service, self.service.store.job(work_id)
        if service.continuity.cancel_focused_work(job, service.issuer_owner_id(job))[0]:
            return True
        login = (service._browser_login(work_id) or {}).get('state') in ('requested', 'opening', 'offered', 'closing')
        if not (ws.is_waiting_prerequisite(job['status']) or ws.is_resumable_interrupted(job['status']) and (
                login or service.work_waits_for_owner(job) or service.budget_continue_current(job, service.budget_continue_offer(work_id)))):
            return False
        with service.store.db() as db:      # every way to continue it refuses a cancelled Work
            return db.execute("UPDATE jobs SET status='cancelled',error=? WHERE id=? AND status=?",
                              (msg('quickstart_service.cancelled_followup'), work_id, job['status'])).rowcount == 1

    def settle(self, notification_id, answer):
        """A press: end exactly the Work numbered ``answer``, ``all`` listed or ``none``, once; what the owner is told."""
        service = self.service
        with service.lock:
            notification = service.store.notification(notification_id)
            works, _base = self.read(notification)
            if notification['state'] not in ('sent', 'unknown') or not works:
                return msg('stop_choice.stale')
            stopped, ended = [], []
            for number, work in enumerate(works, 1):
                if answer in ('all', str(number)):
                    (stopped if self.end(work) else ended).append('· ' + self.name(work))
            # Last: a press cut off before every stop was kept can be pressed again, and a repeated stop changes nothing.
            service.store.update_notification(notification_id, 'stop_choice_answered')
        if answer == 'none':
            return msg('stop_choice.none')
        return '\n'.join([msg('stop_choice.stopped'), *stopped] * bool(stopped) + [msg('stop_choice.ended'), *ended] * bool(ended))
