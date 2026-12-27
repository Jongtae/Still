"""The channel-neutral owner conversation surface (#212, a #21 follow-up).

A *conversation surface* is where the owner talks to Still away from the local
web page: today Telegram, later Mattermost (#213) and Slack (#214).  This module
names what such a surface does for Still, so a second one is built against a
Still-owned boundary instead of against ``TelegramSurface``:

* **pairing** - exactly one owner identity per surface (``pairing``,
  ``owns``): a Work belongs to the surface's paired conversation, nothing else
  is answered;
* **ingestion** - ``receive`` reads the surface's updates and turns one owner
  message into Work;
* **delivery** - ``deliver_reply`` sends the terminal reply, ``queue_notification``
  / ``deliver_notification`` the queued notices and approval prompts, and
  ``deliver_conversation_notice`` one conversation notice;
* **presence** - ``source_message`` and ``present`` carry best-effort reactions and typing;
* **owner acts** - approvals, declines and reactions are settled through
  the existing OWNER-ACT-01 judgment (``owner_acts``, #172); a surface only
  reports the act and the message it names.

What a surface can show differs, so the optional parts are declared as
``SurfaceCapabilities`` and core Presence branches on those, never on a
surface's name.  A capability is presentation only: declaring or lacking one
never grants, widens or removes authority, and a presence call that fails
never changes Work, delivery or Evidence.

This is a narrow base class, not a plugin framework: ``AgentService`` stays the
composition root and builds each surface itself (``AgentService.surfaces``).
"""
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from .refusal_resolutions import INPUT_NOTICE_KIND, input_notice_current, input_notice_text


#: Presence actions ``ConversationSurface.present`` carries.
PRESENCE_REACT = 'react'
PRESENCE_TYPING = 'typing'


@dataclass(frozen=True)
class SurfaceCapabilities:
    """The optional presentation one surface supports; all off by default.

    * ``reactions`` - an emoji reaction on the owner's message (receipt and outcome, #581/#835/#858);
    * ``typing`` - a refreshed typing indicator while the Work runs;
    * ``buttons`` - tappable controls on a sent message, answered on the
      surface (approve, decline, retry);
    * ``action_approvals`` - the owner may answer an exact one-use action approval
      (a payment or another step Still cannot run on pilot authority) here.  A
      surface without it never settles one: its prompt says to approve at the Mac
      (#213, owner decision 2026-10-25).  Unlike the others this one narrows what
      an act on the surface can settle; it never widens anything.
    """
    reactions: bool = False
    typing: bool = False
    buttons: bool = False
    action_approvals: bool = False
    #: A one-line, best-effort wait status.
    wait_status: bool = False


@dataclass(frozen=True)
class SurfacePairing:
    """The one paired owner conversation of a surface: its ``jobs.channel`` value and owner identity."""
    channel: str
    owner: object


class ConversationSurface(ABC):
    """The Still-owned boundary every owner conversation surface implements.

    A surface holds no state of its own: it reads and writes through the
    owning service, so authority, approvals, budgets and database semantics are
    the service's.
    """

    #: Short stable name of the surface (log and prompt wording, never a branch).
    name = ''
    capabilities = SurfaceCapabilities()
    #: Optional destination disclosed in a Work's information-use record.
    information_route = None
    #: #213: the prefix of every ``jobs.channel`` value this surface creates (any pairing generation).
    #: A surface claims, delivers and cancels only Work on its own channels, never another surface's.
    channel_prefix = ''
    #: Seconds between two ``receive`` passes on the service's shared surface poll, or None when the
    #: surface runs its own receive loop (Telegram's long poll).
    poll_seconds = None
    #: Whether recovery may reoffer an owner prompt whose delivery is unknown.
    reoffer_unknown_notices = True

    def claims_channel(self, channel):
        """Whether ``channel`` is one of this surface's (current or earlier pairing)."""
        return bool(self.channel_prefix) and isinstance(channel, str) and channel.startswith(self.channel_prefix)

    # -- pairing ---------------------------------------------------------------
    @abstractmethod
    def pairing(self):
        """The current paired owner conversation (``SurfacePairing``), or None while unpaired."""

    @abstractmethod
    def owns(self, job):
        """Whether ``job`` came from this surface's current paired owner conversation."""

    # -- owner identity (#213) ------------------------------------------------------
    def claims(self, job):
        """Whether ``job`` came from this surface at all, in its current pairing or an earlier one.

        A claimed Work keeps this surface's connector identity and is held to its
        pairing by every guard, even after the pairing changed.
        """
        return bool(job) and self.claims_channel(job.get('channel')) and job.get('chat_id') is not None

    def connector_owner(self, job):
        """The issuer identity of a Work this surface claims; credentials belong to the local owner."""
        return f"{self.name}:{job.get('chat_id')}"

    def owns_connector_owner(self, owner_id):
        """Whether ``owner_id`` (a ``connector_owner`` value) names this surface."""
        return isinstance(owner_id, str) and owner_id.startswith(f'{self.name}:')

    @abstractmethod
    def reply_to(self, work_id):
        """The message the owner's message for ``work_id`` replied to (its owner-act target, #172), or None."""

    @abstractmethod
    def reply_message(self, work_id, owner):
        """The id of Still's reply to ``work_id`` in ``owner``'s conversation, or None."""

    @abstractmethod
    def paired_connector_owner(self, enabled_only=True):
        """The connector owner identity of the paired owner (whatever the work mode), or None.

        ``enabled_only`` False also names an owner whose pairing is switched off but still recorded.
        """

    @abstractmethod
    def owner_generation(self):
        """The current pairing's generation (a handoff is bound to it), or '' while unpaired."""

    @abstractmethod
    def paired_owner(self, owner):
        """Whether the surface is paired now and ``owner`` (an identity in ``SurfacePairing.owner`` form) is its owner."""

    @abstractmethod
    def send_owner(self, text, reply_to=None, owner=None, generation=None):
        """Best effort: ``text`` to the paired owner now; True when it was sent.  Never raises.

        ``owner`` / ``generation`` (#299 review): the conversation the text answers.  When given, it
        is sent only while that is still the current pairing, never retargeted to a newly paired owner.
        """

    # -- ingestion -------------------------------------------------------------
    @abstractmethod
    def receive(self, now=None):
        """One receive pass: owner messages become Work, owner acts go to their settle paths."""

    # -- delivery --------------------------------------------------------------
    @abstractmethod
    def deliver_reply(self):
        """Send one pending terminal reply; an uncertain send is never replayed."""

    @abstractmethod
    def queue_notification(self, job, kind, fingerprint=None):
        """Queue one notice or approval prompt for ``job``'s owner conversation."""

    @abstractmethod
    def deliver_notification(self):
        """Send one queued notice or approval prompt; True when one was handled."""

    @abstractmethod
    def cancel_pending_deliveries(self):
        """Cancel this surface's pending replies and queued notices (work mode goes on); returns the counts."""

    @abstractmethod
    def deliver_conversation_notice(self, text):
        """Best effort: one conversation notice to the paired owner."""

    def show_wait_status(self, job, state, text, now):
        """Best effort wait line, or None to suppress it. Called under the delivery lock."""
        return False

    # -- presence (best effort; only what ``capabilities`` declares is asked) -------
    @abstractmethod
    def source_message(self, work_id):
        """The owner's message a Work answers on this surface (the reaction target), or None."""

    @abstractmethod
    def present(self, action, *args):
        """One best-effort presence call (``PRESENCE_REACT``, ``PRESENCE_TYPING``).

        Returns ``(sent, refused)``; ``refused`` only when the surface answered
        that it will not show it (a timeout or lost connection is not a
        refusal).  Never raises.
        """

#: #213: the owner conversation surfaces Still composes, by ``name`` (and so by ``channel_prefix``).
#: #438: the terminal where the owner started Still.
SURFACE_NAMES = ('telegram', 'mattermost', 'slack', 'terminal', 'imessage')


def registered_surface_classes():
    """The registered implementations, without constructing any surfaces."""
    from .telegram_surface import TelegramSurface
    from .mattermost_surface import MattermostSurface
    from .slack_surface import SlackSurface
    from .terminal_surface import TerminalSurface
    from .imessage_surface import IMessageSurface
    return (TelegramSurface, MattermostSurface, SlackSurface, TerminalSurface, IMessageSurface)


def registered_surfaces(service):
    """The registered surface implementations for a service or store-only context reader."""
    return tuple(surface(service) for surface in registered_surface_classes())


def surface_conversation(channel, chat_id):
    """``(surface name, pairing generation)`` of a Work on a surface's channel with an owner, else None (web, local).

    For a module that holds no service (the store, the owner model): a notice it queues
    for such a Work belongs to that surface's queue.
    """
    if not isinstance(channel, str) or chat_id is None:
        return None
    name, sep, generation = channel.partition(':')
    return (name, generation) if sep and generation and name in SURFACE_NAMES else None


# -- notices (#213) ------------------------------------------------------------------
#
# Every surface shows the same queued notices.  Whether a notice is still to be shown,
# what it is bound to and what it says are decided here once; each surface only adds
# what it can (Telegram's buttons) and sends.

#: #962/#1910: earlier versions queued these saves. Changes are now told in answers.
RETIRED_NOTICE_KINDS = ('memory_saved', 'memory_saved_upkeep', 'working_notes_saved', 'working_lessons_restored')


def contains_quote_entities(entities):
    """Recognize quoted content in flat or nested rich-text metadata."""
    pending = list(entities) if isinstance(entities, list) else []
    while pending:
        entity = pending.pop()
        if not isinstance(entity, dict):
            continue
        if entity.get('type') in ('quote', 'blockquote', 'expandable_blockquote', 'rich_text_quote'):
            return True
        children = entity.get('elements')
        if isinstance(children, list):
            pending.extend(children)
    return False


def notice_binding(service, notification):
    """What a queued notice is bound to now (``{}`` when nothing), or None when it is no longer to be shown."""
    from . import entrusted_lines, preparations as prep
    from .quickstart_service import MEMORY_PROMPT_KINDS, prepared_ids
    kind = notification['kind']
    if (kind in (*OWNER_PROMPT_KINDS, *MEMORY_PROMPT_KINDS)
            or kind.startswith((entrusted_lines.NOTICE_TERMS, entrusted_lines.NOTICE_PROTECTIVE))):
        # #2214: a Work its owner stopped asks nothing, whenever it queued the question.  Both this and the stop hold
        # ``service.lock``.  What only tells something that happened still goes out.
        job = service.store.job(notification.get('job_id'))
        if job and service.continuity.stopped_by_owner(job):
            return None
    if kind == DELIVERY_UNKNOWN_KIND:
        # #842: told while its Work is still there to tell about.
        job = service.store.job(notification.get('job_id'))
        return {'delivery_unknown_text': delivery_unknown_text(job)} if job else None
    if kind == INPUT_NOTICE_KIND:
        job = service.store.job(notification.get('job_id'))
        return {'input_text': input_notice_text(service.store, job)} if input_notice_current(service, job) else None
    if kind == 'approval_needed':
        # #820: the document-sharing consent was removed; a prompt an earlier version queued is not shown.
        return None
    if kind == 'context_approval_needed':
        attachment = service.store.context_attachment(notification.get('job_id'))
        model = service.store.config('model', {})
        # The offer must still match the v1c handler's attachment and model; tap
        # identity, generation and message checks remain in that handler.
        return {} if (attachment and not attachment['approved']
                      and attachment['assistant_id'] == service.context_assistant_id(model)
                      and service.external_model(model)) else None
    if kind == 'browser_approval_needed':
        pending = service._browser_request(notification.get('job_id'))
        if not pending or pending.get('state') != 'requested' or pending.get('offer_digest') != notification.get('fingerprint'):
            return None
        # #842: past its approval window the step cannot be approved, so its prompt is not shown.
        if not service.step_approval_pending(notification.get('job_id')):
            return None
        return {}
    if kind == 'budget_continue':
        row = service.budget_continue_offer(notification.get('job_id'))
        job = service.store.job(notification.get('job_id'))
        return row if service.budget_continue_current(job, row) and row.get('nonce') == notification.get('fingerprint') else None
    if kind == 'browser_login_needed':
        # #709: only while this Work's login is still offered with this nonce.
        row = service._browser_login(notification.get('job_id'))
        if not row or row.get('state') != 'offered' or row.get('nonce') != notification.get('fingerprint'):
            return None
        return {}
    if kind == 'preparation_scheduled':
        text = service.scheduled_notice_text(prepared_ids(notification))
        return None if text is None else {'scheduled_text': text}
    if kind == 'preparation_proposed':
        # #659: the exact proposals of one Work; changed since -> not offered.
        proposals, remaining = service.offered_proposals(notification)
        return {'proposals': proposals, 'remaining': remaining} if proposals else None
    if kind in MEMORY_PROMPT_KINDS:
        # #818: bound now to the queued candidates still pending; none left -> not offered.
        memory_prompt = service.bind_memory_prompt(notification, time.time())
        return {'memory_prompt': memory_prompt} if memory_prompt else None
    if kind in RETIRED_NOTICE_KINDS:
        return None
    if kind == 'stop_choice':
        listed = service.stop_choices.open(notification)
        return listed and {'stop_choice': listed}
    if kind == 'settings_change_proposed':
        # #814: the exact drafts of one Work; changed or expired since -> not offered.
        drafts = service.offered_settings_drafts(notification)
        return {'settings_drafts': drafts} if drafts else None
    if kind in (prep.EXPIRED_NOTICE_KIND, prep.SCHEDULED_BUDGET_NOTICE) or kind.startswith(prep.BLOCKED_NOTICE_PREFIX):
        text = service.preparations_service.status_notice_text(notification)
        return None if text is None else {'preparation_status_text': text}
    if kind == prep.NOTIFY_KIND:
        # #719: one watch run the owner needs.
        watch_text = service.watch_notification_text(notification)
        return None if watch_text is None else {'watch_text': watch_text}
    if kind.startswith(entrusted_lines.NOTICE_TERMS):
        # #2123: terms the owner's later words replaced are not offered.
        later = service.later_instructions
        job, item = service.store.job(notification.get('job_id')), later.terms_item(notification.get('fingerprint') or '')
        if job and item and later.replaced(job, item):
            return None
    if entrusted_lines.is_notice(kind):
        # #798: told once per line event, while it still applies (a superseded rule is not restated).
        line_text = service.preparations_service.line_notice_text(notification)
        return None if line_text is None else {'line_text': line_text}
    return {}


def notice_text(service, notification, bound):
    """The text a notice shows, from what ``notice_binding`` bound."""
    from . import preparations as prep
    from .quickstart_service import MEMORY_PROMPT_KINDS
    kind = notification['kind']
    if kind == 'preparation_proposed':
        return prep.proposal_text(bound['proposals'], bound['remaining'], service.home_zone())
    if kind == 'preparation_scheduled':
        return bound['scheduled_text']
    if kind == 'stop_choice':
        return service.stop_choices.text(bound['stop_choice'])
    if kind in MEMORY_PROMPT_KINDS:
        return service.memory_prompt_text(notification['job_id'], bound['memory_prompt'])
    if kind == 'settings_change_proposed':
        return service.settings_orchestrator.confirmation_text(bound['settings_drafts'])
    if kind in (prep.EXPIRED_NOTICE_KIND, prep.SCHEDULED_BUDGET_NOTICE) or kind.startswith(prep.BLOCKED_NOTICE_PREFIX):
        return bound['preparation_status_text']
    if kind == prep.NOTIFY_KIND:
        return bound['watch_text']
    if 'line_text' in bound:
        return bound['line_text']
    if kind == 'browser_approval_needed':
        return service.browser_step_prompt(notification.get('job_id'))
    if kind == 'budget_continue':
        return bound['text']
    if kind == INPUT_NOTICE_KIND:
        return bound['input_text']
    if kind == 'browser_login_needed':
        return service.browser_login_prompt(notification.get('job_id'))
    if kind == DELIVERY_UNKNOWN_KIND:
        return bound['delivery_unknown_text']
    return service.notification_text(kind)


# -- cut-off deliveries (#842) -------------------------------------------------------
#
# A send cut off by a restart (``sending`` -> ``unknown``) or answered by an uncertain
# response may or may not have reached the owner, so it is never resent blindly.  A prompt
# that waits for the owner's answer is offered once more on the same row: the row keeps its
# binding (what an answer covers) and loses its message id, so only the new message can
# answer it, and its delivery path decides again whether it is still to be shown.  Anything
# else whose delivery is unknown is told to the owner once, in the Work's conversation.

#: Notices that wait for the owner's answer.  ``approval_needed`` is listed so a cut-off
#: one settles: ``notice_binding`` no longer shows it (#820), so its re-offer is cancelled.
OWNER_PROMPT_KINDS = ('approval_needed', 'context_approval_needed', 'browser_approval_needed', 'budget_continue',
                      'browser_login_needed', 'settings_change_proposed', 'preparation_proposed')
#: The one notice per Work that says one of its messages may not have arrived.
DELIVERY_UNKNOWN_KIND = 'delivery_unknown'
#: Config key: the prompts already offered once more, by notification id -> the binding offered.
REOFFERED_KEY = 'reoffered_prompts'
#: Shared Work-age limit for prompt re-offers and notices; older uncertainties stay web counts.
DELIVERY_UNKNOWN_TELL_SECONDS = 24 * 3600
#: How much of the owner's request the notice quotes, so the owner can tell which reply it means.
DELIVERY_UNKNOWN_QUOTE_CHARS = 60


def delivery_unknown_text(job):
    from .messages import msg
    request = ' '.join(str(job.get('message') or '').split())
    if len(request) > DELIVERY_UNKNOWN_QUOTE_CHARS:
        request = request[:DELIVERY_UNKNOWN_QUOTE_CHARS - 1].rstrip() + '…'
    return msg('notice.delivery_unknown', request=request)


def settle_unknown_deliveries(service, now=None):
    """Offer each cut-off prompt once more and queue the owner's one notice per uncertain Work.

    Returns ``(reoffered, told)`` counts.  Holds ``service.lock``, which every claim and
    callback takes, so a tap cannot interleave with a row moving from ``unknown`` to ``queued``.
    A delivery stays ``unknown`` (a reply is never resent and its Work's retry stays refused);
    only the prompt row moves, and the web counts leave out what the owner was told.
    """
    now = time.time() if now is None else now
    store = service.store
    since = now - DELIVERY_UNKNOWN_TELL_SECONDS
    reoffered, told = 0, 0
    with service.lock:
        no_reoffer = {surface.name for surface in service.surfaces if not surface.reoffer_unknown_notices}
        marks = dict(store.config(REOFFERED_KEY, {}) or {})
        kept = dict(marks)
        with store.db() as db:
            rows = [dict(row) for row in db.execute(
                "SELECT n.id,n.job_id,n.kind,n.fingerprint,n.surface FROM telegram_notifications n "
                "JOIN jobs j ON j.id=n.job_id WHERE n.state='unknown' AND j.created>=?", (since,))]
            tell = set()
            for row in rows:
                binding = row['fingerprint'] or ''
                if (row['surface'] not in no_reoffer and row['kind'] in OWNER_PROMPT_KINDS
                        and marks.get(row['id']) != binding):
                    if store.telegram.reoffer_unknown(row['id'], db):
                        marks[row['id']] = binding
                        reoffered += 1
                elif row['kind'] != DELIVERY_UNKNOWN_KIND:
                    tell.add(row['job_id'])
            # #1913: a reply whose settlement never committed may not have carried its terms; they
            # are offered by their confirmation notice, in this transaction, so they stay confirmable.
            from .line_terms_service import OFFER_PUBLISHED, REPLY_OFFER_EVENT
            terms = service.preparations_service.terms_service
            for (job_id,) in db.execute(
                    "SELECT DISTINCT e.job_id FROM tool_events e JOIN jobs j ON j.id=e.job_id "
                    "WHERE j.delivery='unknown' AND e.tool=? AND e.status IN ('queued',?)",
                    (REPLY_OFFER_EVENT, OFFER_PUBLISHED)).fetchall():
                terms.mark_delivered(dict(db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()),
                                     None, now, db)
            tell.update(job_id for (job_id,) in db.execute(
                "SELECT id FROM jobs WHERE delivery='unknown' AND created>=?", (since,)))
            tell -= {job_id for (job_id,) in db.execute(
                'SELECT job_id FROM telegram_notifications WHERE kind=?', (DELIVERY_UNKNOWN_KIND,))}
            if marks:
                present = {key for (key,) in db.execute(
                    "SELECT id FROM telegram_notifications WHERE state IN ('queued','sending','unknown')")}
                marks = {key: value for key, value in marks.items() if key in present}
            if marks != kept:
                store.put(REOFFERED_KEY, marks, db=db)
        for job_id in sorted(job_id for job_id in tell if job_id):
            job = store.job(job_id)
            if not job or float(job.get('created') or 0) < since:
                continue
            service.queue_notification(job, DELIVERY_UNKNOWN_KIND)
            told += store.notification_of(job_id, DELIVERY_UNKNOWN_KIND) is not None
    return reoffered, told
