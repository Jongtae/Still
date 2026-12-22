"""The Telegram surface: receiving updates, owner taps and notification delivery (#21 slice 2).

This module sits beside the channel projection modules (``conversation_projection``
for what a Work's reply says, ``telegram_presence`` for how it is shown).  It
holds what used to live inside ``AgentService``:

* **ingestion** - ``poll_telegram`` / ``receive_telegram`` read ``getUpdates``;
  ``ingest_update`` turns one owner message into Work, ``ingest_reaction`` and
  ``ingest_stop`` handle reactions and Stop;
* **callbacks** - ``ingest_callback``, ``ingest_settings_callback`` and
  ``ingest_engine_recovery_callback`` settle the owner's taps;
* **delivery** - ``queue_notification`` / ``deliver_notification`` send the
  queued notices, ``deliver_one`` the terminal reply, ``update_task_card`` and
  ``task_progress_text`` the task card, ``deliver_conversation_notice`` one
  conversation notice.

#212: ``TelegramSurface`` is the first implementation of the channel-neutral
``conversation_surface.ConversationSurface``: its pairing (``pairing``,
``owns``), its declared capabilities and the presence primitives the core
Presence code calls through the boundary (``source_message``, ``present``,
``show_draft``) live here, so that code branches on capabilities rather than
on Telegram.

``AgentService`` stays the composition root.  It keeps one entry point per
moved method (each forwards here through ``AgentService.telegram_surface``), so
callers and tests see the same service methods.  The channel holds no state of
its own: every read and write goes through the owning service (``self.service``)
exactly as before the move, so authority checks, approvals, budgets and database
semantics are unchanged.  The constants these methods share with the rest of
the service are still defined in ``quickstart_service``.
"""

from . import work_status as ws
from .telegram_locale import ai_text

import hashlib
import hmac
import json
import threading
import time

from .telegram_presence import (CONTROL_RETRY, WaitState, draft_frame, draft_id_for, render_telegram_html, reply_controls_markup,
                                rich_draft_blocks, without_consumed)
from .providers import ProviderError
from .conversation_handoff import TELEGRAM_UNSENT_BACKOFF_FIRST, TELEGRAM_UNSENT_BACKOFF_MAX, TelegramNotSent, TelegramRejected, transient_failure
from .conversation_surface import (PRESENCE_REACT, PRESENCE_TYPING, ConversationSurface, SurfaceCapabilities, SurfacePairing,
                                   contains_quote_entities, notice_binding, notice_text)
from .agent_runtime import MEMORY_OWNER, WORK_STOP_KEEP, WORK_STOP_KEY
from .messages import msg
from .direct_message_surface import steer_if_owner_typed
from . import owner_model as om
from . import entrusted_lines
from . import preparations as prep
from . import remote_login
from . import work_mode
from .later_instructions import CLEAR, memory_item
from .quickstart_service import (APPROVE_BUTTON, BROWSER_LOGIN_PHONE_ALERT, BROWSER_LOGIN_PHONE_LABEL, BROWSER_LOGIN_REOPENED_TEXT,
                                 BROWSER_LOGIN_REOPENING_TEXT, BROWSER_LOGIN_SKIP_LABEL,
                                 DENY_BUTTON, LOG, MAX_OWNER_MESSAGE_CHARS,
                                 MEMORY_CANDIDATES_EXPIRED_TEXT, MEMORY_CANDIDATES_OUTDATED_TEXT, MEMORY_PROMPT_KINDS,
                                 REACTION_EVENT, TELEGRAM_PHOTO_ALBUM_SETTLE_SECONDS,
                                 TELEGRAM_RECEIVE_GRACE_SECONDS, PREPARED_IDS_PREFIX, prepared_ids, truncated_owner_message)

#: Buttons that only show a Work's details; a tap on them is not an owner act (#762).
VIEW_CONTROLS = ('p7v:', 'p7d:')


def tapped_label(message, data):
    """The label of the button carrying ``data`` on the tapped ``message`` ('' when not shown)."""
    markup = message.get('reply_markup') if isinstance(message, dict) else None
    rows = markup.get('inline_keyboard') if isinstance(markup, dict) else None
    for row in rows if isinstance(rows, list) else ():
        for button in row if isinstance(row, list) else ():
            if isinstance(button, dict) and button.get('callback_data') == data:
                return str(button.get('text') or '')
    return ''


class TelegramSurface(ConversationSurface):
    """Telegram ingestion, callbacks and delivery for one ``AgentService``."""

    name = 'telegram'
    channel_prefix = 'telegram:'
    #: Telegram shows a reaction on the owner's message, ``typing…`` and inline buttons.  #1593 (owner
    #: decision 2026-12-07): no live draft while Work runs.  Telegram clients hold or block the owner's
    #: own send while a bot draft is up (intended behavior, bugs.telegram.org/c/62189), so a long Work kept
    #: the owner's messages on the clock icon.  The draft's Stop goes with it; a message still stops Work.
    capabilities = SurfaceCapabilities(reactions=True, typing=True, live_drafts=False, buttons=True, native_stop=False,
                                       action_approvals=True)

    #: The Bot API client method behind each presence action.
    PRESENCE_METHODS = {PRESENCE_REACT: 'set_message_reaction', PRESENCE_TYPING: 'send_chat_action'}

    def __init__(self, service):
        self.service = service

    # -- the ConversationSurface boundary (#212) ------------------------------------
    def pairing(self):
        """The paired private chat of the current bot generation, or None while unpaired.

        #208: None while work mode is on, so presence (👀, typing, drafts) is not attempted.
        """
        if work_mode.active(self.service.store):return None
        cfg=self.service.store.config('telegram',{})
        if not (cfg.get('enabled') and isinstance(cfg.get('user_id'),int)):return None
        return SurfacePairing(f"telegram:{cfg.get('generation')}",cfg['user_id'])

    def owns(self, job):
        """Whether ``job`` came from the paired chat in the current bot generation."""
        cfg=self.service.store.config('telegram',{})
        return bool(job and cfg.get('enabled') and job.get('channel')==f"telegram:{cfg.get('generation')}"
                    and isinstance(job.get('chat_id'),int) and job.get('chat_id')==cfg.get('user_id'))

    # -- owner identity (#213) ------------------------------------------------------
    def claims(self, job):
        """A Work with a Telegram chat id, whatever its bot generation (the identity before #213)."""
        return bool(job) and isinstance(job.get('chat_id'),int)

    def owns_connector_owner(self, owner_id):
        return isinstance(owner_id,str) and owner_id.startswith('telegram:') and owner_id[len('telegram:'):].isdigit()

    def reply_to(self, work_id):
        return self.service.telegram_turns.reply_to(work_id)

    def reply_message(self, work_id, owner):
        """The message id of Still's reply to ``work_id`` in ``owner``'s chat, or None."""
        turn=self.service.telegram_turns.get(work_id)
        return turn['reply_message_id'] if turn and turn['chat_id']==owner else None

    def paired_connector_owner(self, enabled_only=True):
        cfg=self.service.store.config('telegram',{})
        if (not isinstance(cfg,dict) or not isinstance(cfg.get('user_id'),int) or isinstance(cfg.get('user_id'),bool)
                or enabled_only and not cfg.get('enabled')):return None
        return f"telegram:{cfg['user_id']}"

    def owner_generation(self):
        generation=self.service.store.config('telegram',{}).get('generation')
        return generation if isinstance(generation,str) else ''

    def paired_owner(self, owner):
        cfg=self.service.store.config('telegram',{})
        return bool(cfg.get('enabled')) and owner is not None and str(owner)==str(cfg.get('user_id'))

    def send_owner(self, text, reply_to=None, owner=None, generation=None):
        cfg=self.service.store.config('telegram',{})
        if not (cfg.get('enabled') and isinstance(cfg.get('user_id'),int)):return False
        # #299 review: a result for a captured conversation is sent only while it is still the pairing.
        if owner is not None and str(owner)!=str(cfg['user_id']):return False
        if generation is not None and generation!=cfg.get('generation'):return False
        try:
            self.service.telegram.send_message(cfg['user_id'],text,**({'reply_to':reply_to} if reply_to is not None else {}))
        except Exception as exc:  # best effort: a lost bubble never changes durable state
            LOG.warning('owner message not delivered (%s)',type(exc).__name__)
            return False
        return True

    def receive(self, now=None):
        return self.service.receive_telegram(now)

    def deliver_reply(self):
        return self.deliver_one()

    def source_message(self, work_id):
        """The owner's Telegram message this Work answers (#581), or None."""
        source=self.service.telegram_turns.source(work_id)
        return source if isinstance(source,int) else None

    def present(self, action, *args):
        """One best-effort reaction (``chat, message_id, emoji``) or ``typing…`` (``chat``)."""
        if action==PRESENCE_TYPING:args=(*args,'typing')
        return self._attempt(self.PRESENCE_METHODS[action],*args)

    def _attempt(self, method, *args, **kwargs):
        """``(sent, refused)``: ``refused`` only when Telegram answered ``ok: false`` (``TelegramRejected``).

        A timeout or a lost connection is not a refusal (#908).  Presentation
        only: a failure is swallowed here and never changes Work status,
        delivery or Evidence, and nothing is retried in a way that could send
        a second durable bubble.
        """
        try:
            getattr(self.service.telegram,method)(*args,**kwargs)
            return True,False
        except Exception as exc:  # presentation only
            # INFO, so the owner-private log can tell a Telegram refusal of a
            # reaction/typing/draft apart from code that never sent it (#581
            # live discrepancy).  Only the method, error class and Telegram
            # status code are logged - never the description, text or token.
            LOG.info('telegram presence %s failed: %s status=%s',method,type(exc).__name__,getattr(exc,'status',None))
            # Only Telegram's own ok:false answer is a refusal; the transport's timeout
            # (status='timeout') or a lost connection is not (#909 review).
            return False,isinstance(exc,TelegramRejected)

    def show_draft(self, job, state, text):
        """One Stop-able draft edit: the dots after any step line (#718/#835/#858).

        First Telegram's animated thinking block (`sendRichMessageDraft`,
        `rich_draft_blocks`: the thinking block holds `text`).  Once that is refused for
        this Work (`state.rich_draft_failed`) the plain `sendMessageDraft`
        carries the same text; a refusal there too is the caller's fallback
        to typing.  The text is never empty (an empty draft is a blank bubble
        on the owner's iOS client, #581).  The same `draft_id` maps Stop back
        to the Work either way (``ingest_stop``, the ``native_stop`` capability).
        """
        text=ai_text(text or draft_frame('',0))
        draft_id=draft_id_for(job['id'],state.said)
        can_stop=self.capabilities.native_stop
        if not state.rich_draft_failed:
            sent,refused=self._attempt('send_rich_message_draft',job['chat_id'],draft_id,rich_draft_blocks(text),can_stop=can_stop)
            state.rich_draft_retry=not sent and not refused
            if sent:
                return True
            # #908 (live 2026-09-30 22:58): the first draft after a restart timed out and the
            # whole Work fell back to the plain draft.  Only Telegram refusing the rich draft
            # retires it for this Work; a timeout falls back this once and the next edit retries.
            if refused:state.rich_draft_failed=True
        return self._attempt('send_message_draft',job['chat_id'],draft_id,text,can_stop=can_stop)[0]

    def consume_control(self, chat_id, message_id, markup):
        """Make a used inline control visibly inert; fall back to removing it."""
        if self._attempt('edit_message_reply_markup',chat_id,message_id,markup)[0]:return
        self._attempt('edit_message_reply_markup',chat_id,message_id,without_consumed(markup))

    def ingest_stop(self, stopped, generation):
        """Reconcile Telegram's Stop on a draft with real Work state.

        Stop ends further drafts at once.  Whether anything was *cancelled*
        is decided by the existing `cancel_focused_work` state machine: queued
        Work is cancelled and that is said; running Work is not cancellable
        mid-turn, so the owner is told it continues - never that it stopped.
        Finished Work gets nothing, because its one reply is the answer.
        """
        service=self.service
        with service.lock:
            cfg=service.store.config('telegram',{})
            chat=stopped.get('chat',{}) if isinstance(stopped,dict) else {}
            draft_id=stopped.get('draft_id') if isinstance(stopped,dict) else None
            if not (cfg.get('enabled') and cfg.get('generation')==generation and isinstance(chat,dict)
                    and chat.get('type')=='private' and isinstance(chat.get('id'),int)
                    and chat.get('id')==cfg.get('user_id') and isinstance(draft_id,int)):
                return None
            with service.store.db() as db:
                rows=db.execute(f"SELECT * FROM jobs WHERE channel=? AND chat_id=? AND status IN {ws.sql_in(ws.ACTIVE)}",
                                (f"telegram:{generation}",chat['id'])).fetchall()
            # #518: the draft id changes after each message the Work sent; any of them stops it.
            job=next((dict(row) for row in rows
                      if draft_id in {draft_id_for(row['id'],said) for said in range(service.store.interim_count(row['id'])+1)}),None)
            if not job:return 'finished'
            state=service.presence.setdefault(job['id'],WaitState())
            # A repeated Stop update (double tap, redelivery) says nothing twice.
            if state.stopped:return 'duplicate'
            state.stopped=True
            cancelled,_reason=service.cancel_focused_work(job,service.issuer_owner_id(job))
            current=service.store.job(job['id'])
            if cancelled:
                service.presence.pop(job['id'],None)
                text=service.STOP_CANCELLED_TEXT
            elif current and current['status']=='running':
                # #606 T1: durable, so the CLI's separate MCP bridge process
                # refuses its next call too, not only this process's loop.
                service.store.append_config_list(WORK_STOP_KEY,job['id'],WORK_STOP_KEEP)
                # #774: a stopped Work's location request continues nothing.
                if service.context_observations.cancel_work_requests(job['id']):service.store.remove_telegram_photo(job['id'])
                text=service.STOP_RUNNING_TEXT
            else:
                return 'finished'
            try:service.telegram.send_message(job['chat_id'],text,reply_to=service.telegram_turns.source(job['id']))
            except ProviderError:pass
            return 'cancelled' if cancelled else 'running'

    def deliver_conversation_notice(self, text):
        """The best-effort half: the same text to the paired Telegram chat."""
        service=self.service
        cfg,paired,_channel=service._notice_channel()
        if paired:
            try:service.telegram.send_message(int(cfg['user_id']),text)
            except (ProviderError,TypeError,ValueError):LOG.warning('conversation notice not delivered')

    def queue_notification(self, job, kind, fingerprint=None):
        service=self.service
        cfg=service.store.config('telegram',{})
        if not (cfg.get('enabled') and job.get('channel')==f"telegram:{cfg.get('generation')}" and job.get('chat_id')==cfg.get('user_id')):return
        service.store.queue_notification(job['id'],job['chat_id'],cfg['generation'],kind,fingerprint,surface=self.name)

    def _notice_markup(self, notification, bound, *, phone_preparing=False):
        """Telegram's buttons for a notice that is still shown (``notice_binding``), or None."""
        service,kind,nid=self.service,notification['kind'],notification['id']
        if kind=='context_approval_needed':
            return {'inline_keyboard':[[{'text':APPROVE_BUTTON,'callback_data':f"v1c:{nid}:approve"},
                                        {'text':DENY_BUTTON,'callback_data':f"v1c:{nid}:deny"}]]}
        if kind=='budget_continue':
            return {'inline_keyboard':[[{'text':msg('button.continue'),'callback_data':f"p7b:{nid}:resume"}]]}
        if kind=='browser_login_needed':
            if phone_preparing:return {'inline_keyboard':[]}
            return {'inline_keyboard':[[{'text':msg('button.signed_in'),'callback_data':f"p7l:{nid}:done"},
                                        {'text':BROWSER_LOGIN_SKIP_LABEL,'callback_data':f"p7l:{nid}:skip"}],
                                       # #939: the same login window, driven from the phone through a one-time link.
                                       [{'text':BROWSER_LOGIN_PHONE_LABEL,'callback_data':f"p7l:{nid}:phone"}]]}
        # #1907: a scheduled notice has no button; the owner's words or reaction change it.
        if kind=='preparation_proposed':
            return {'inline_keyboard':[[{'text':msg('button.preparation_accept'),'callback_data':f"p7p:{nid}:accept"},
                                        {'text':msg('button.preparation_decline'),'callback_data':f"p7p:{nid}:deny"}]]}
        if kind in MEMORY_PROMPT_KINDS:
            return service.memory_prompt_markup(nid,bound['memory_prompt'])
        if kind=='settings_change_proposed':
            return {'inline_keyboard':[[{'text':msg('button.apply'),'callback_data':f"p7s:{nid}:confirm"},
                                        {'text':msg('button.keep'),'callback_data':f"p7s:{nid}:cancel"}]]}
        if kind==prep.NOTIFY_KIND:
            return {'inline_keyboard':[[{'text':msg('button.stop_watching'),'callback_data':f"p7q:{nid}:stop"}]]}
        # #798: a line's announcement carries its stop control; a standing rule's restatement its undo.
        if kind.startswith(entrusted_lines.NOTICE_OPENED):
            return {'inline_keyboard':[[{'text':msg('button.line_stop'),'callback_data':f"p7k:{nid}:stop"}]]}
        if kind.startswith(entrusted_lines.NOTICE_RULE):
            return {'inline_keyboard':[[{'text':msg('button.undo'),'callback_data':f"p7k:{nid}:undo"}]]}
        # #1838: a terms version's confirmation, bound to that version and its digest (C17 owner path).
        if kind.startswith(entrusted_lines.NOTICE_TERMS):
            return {'inline_keyboard':[[{'text':msg('button.terms_confirm'),'callback_data':f"p7k:{nid}:confirm"}]]}
        if kind.startswith(entrusted_lines.NOTICE_PROTECTIVE):
            return {'inline_keyboard':[[{'text':msg('button.protective_confirm'),'callback_data':f"p7k:{nid}:protect"}]]}
        from .payment_authority import cap_notice_id
        # #1849: a delegation's reached loss cap asks the owner; its button continues past that one cap for that day only.
        # A notice written while the settlement day could not be measured has nothing to continue: no button.
        if kind==prep.LOSS_CAP_NOTICE_KIND and not cap_notice_id(notification).endswith(':day:unknown'):
            return {'inline_keyboard':[[{'text':msg('button.cap_continue_today'),'callback_data':f"p7k:{nid}:continue"}]]}
        # #1097: a preparation's self-change receipt carries its undo, as a line's restatement does.
        if kind.startswith(prep.SELF_CHANGE_NOTICE_PREFIX):
            return {'inline_keyboard':[[{'text':msg('button.undo'),'callback_data':f"p7k:{nid}:undo"}]]}
        if kind=='browser_approval_needed' and (self.service._browser_request(notification['job_id']) or {}).get('loss_unknown'):
            return {'inline_keyboard': [[{'text': msg('button.approve'), 'callback_data': f'p7w:{nid}:approve'}]]}
        # #1472 (owner choice 2026-10-13): a step approval has no buttons; the owner answers with a
        # reaction or a reply.  Working notes have none either (#996).
        return None

    def deliver_notification(self):
        # Persist the send intent first. An uncertain Telegram response is never
        # replayed after a restart because it might already have been delivered.
        service=self.service
        if time.monotonic()<service._unsent_retry_at:return False
        # #213: only this surface's queued notices; another surface's are never claimed or cancelled here.
        notification=service.later_instructions.next_notice(self.name)
        if not notification:return False
        with service.lock:
            # #208 review: the row was read before the lock; a switch to work mode may have cancelled
            # it since (``cancel_pending_deliveries`` holds the same lock), so a cancelled row stays cancelled.
            with service.store.db() as db:
                state=service.store.telegram.notification_state(db,notification['id'])
            if state is None or state['state']=='cancelled':return True
            cfg=service.store.config('telegram',{})
            allowed=(cfg.get('enabled') and notification['generation']==cfg.get('generation')
                     and notification['chat_id']==cfg.get('user_id') and not work_mode.was_on_since(service.store,self._notification_since(notification)))
            service.store.update_notification(notification['id'],'sending' if allowed else 'cancelled')
            if not allowed:return True
            # #213: whether it is still shown, what it binds and what it says are shared by every surface
            # (``conversation_surface.notice_binding`` / ``notice_text``); the buttons are Telegram's.
            bound=notice_binding(service,notification)
            if bound is None:
                service.store.update_notification(notification['id'],'cancelled')
                return True
            memory_prompt=bound.get('memory_prompt')
            phone_preparing=notification['kind']=='browser_login_needed' and service.AUTO_PHONE_LOGIN
            reply_markup=self._notice_markup(notification,bound,phone_preparing=phone_preparing)
            sent_part=False
            try:
                step_approval=notification['kind']=='browser_approval_needed'
                if step_approval:
                    from .telegram_locale import owner_language
                    text,folded=service.browser_step_message(notification.get('job_id'),limit=3800,
                                                             lang=owner_language(service.store))
                else:
                    text=(service.browser_login_prompt(notification.get('job_id'),preparing=True) if phone_preparing
                          else notice_text(service,notification,bound))
                # #1853: keep the notice as the owner reads it.
                said=text
                if step_approval:
                    if folded:
                        try:
                            result=service.telegram.send_message(notification['chat_id'],ai_text(folded),reply_markup,parse_mode='HTML')
                        except TelegramRejected as exc:
                            if not exc.entity_parse_error:raise
                            folded=None
                    if not folded:
                        result=service.telegram.send_message(notification['chat_id'],ai_text(text),reply_markup)
                elif notification['kind']==prep.NOTIFY_KIND:
                    # #719: a result bubble, rendered like deliver_one's (#581); a parse refusal is a definite non-delivery.
                    try:
                        result=service.telegram.send_message(notification['chat_id'],render_telegram_html(text),reply_markup,parse_mode='HTML')
                    except TelegramRejected as exc:
                        if not exc.entity_parse_error:raise
                        result=service.telegram.send_message(notification['chat_id'],text,reply_markup)
                else:
                    # #393: a proposal reads its offer first; each run's brief is folded.
                    folded=(service.preparation_proposal_html(bound)
                            if notification['kind']=='preparation_proposed' else
                            service.settings_orchestrator.confirmation_text(bound['settings_drafts'], folded=True)
                            if notification['kind']=='settings_change_proposed'
                            and any(row.get('exact_values') for row in bound['settings_drafts']) else None)
                    if folded and len(folded)<=3800:
                        try:
                            result=service.telegram.send_message(notification['chat_id'],folded,reply_markup,parse_mode='HTML')
                        except TelegramRejected as exc:
                            if not exc.entity_parse_error:raise
                            folded=None
                    else:
                        folded=None
                    if not folded:
                        if notification['kind']=='settings_change_proposed' and len(text)>1900:
                            # Only the last part carries the settings controls.
                            from .telegram_locale import owner_language, translate
                            locale=owner_language(service.store)
                            localized=translate(text, locale)
                            lang=locale or 'ko'
                            parts=[localized[offset:offset+1900] for offset in range(0,len(localized),1900)]
                            # #945: a settings draft is applied, not approved; its parts say so.
                            for index,part in enumerate(parts[:-1],1):
                                service.telegram.send_message(notification['chat_id'],ai_text(msg(
                                    'telegram_surface.settings_part', lang, index=index, total=len(parts), part=part)))
                                sent_part=True
                            text=ai_text(msg('telegram_surface.settings_final', lang, total=len(parts), part=parts[-1]))
                        elif (notification['kind'] in (prep.CHECK_DISPATCH_NOTICE_KIND, prep.LOSS_CAP_NOTICE_KIND)
                              # #1227: one Work's rule changes can be long; Undo goes on the last part.
                              or notification['kind'].startswith((prep.SELF_CHANGE_NOTICE_PREFIX,
                                                                 entrusted_lines.NOTICE_RULE, entrusted_lines.NOTICE_TERMS))):
                            # Full receipts and proposals can exceed a Telegram message.
                            # Put any confirm or undo button on the last part.
                            while len(text)>3800:
                                cut=text.rfind('\n',1,3800)+1 or 3800
                                service.telegram.send_message(notification['chat_id'],text[:cut])
                                sent_part=True
                                text=text[cut:]
                        result=service.telegram.send_message(notification['chat_id'],text,reply_markup)
                sent_part=True
                service._unsent_backoff=0
                service._unsent_retry_at=0.0
                message_id=result.get('message_id') if isinstance(result,dict) else None
                # #818 review: a memory prompt with nothing tappable is only a list ('memory_listed').
                listed=notification['kind'] in MEMORY_PROMPT_KINDS and not service.memory_open(memory_prompt)
                service.store.update_notification(notification['id'],'memory_listed' if listed else 'sent',
                                               message_id if isinstance(message_id,int) else None,
                                               json.dumps(memory_prompt) if notification['kind'] in MEMORY_PROMPT_KINDS else None,
                                               delivered=True,said=said,
                                               channel=f"{self.channel_prefix}{notification['generation']}")
                if notification['kind']=='browser_login_needed' and service.AUTO_PHONE_LOGIN:
                    # #953 (owner 2026-10-01): the person on Telegram is on their phone; the one-time
                    # link follows the prompt at once instead of waiting for 휴대폰에서 로그인.
                    started=False
                    try:
                        started=service._start_remote_login_for_work(notification.get('job_id'),notification.get('fingerprint'),
                                                                    notification['chat_id'],automatic=True)
                    except Exception as exc:
                        LOG.warning('remote login auto start skipped (%s)',type(exc).__name__)
                    if not started:
                        service._show_phone_login_prompt(notification.get('job_id'),notification.get('fingerprint'),failed=True)
                if notification['kind']==prep.NOTIFY_KIND:
                    # #719: only a confirmed send is what the owner was last told.
                    try:
                        job=service.store.job(notification['job_id'])
                        service.preparations.record_notified(notification['job_id'],notification['fingerprint'],
                                                          service.scrub_prepared_answer(job) if job else '',service.preparations.clock())
                    except Exception as exc:
                        LOG.warning('watch notification record failed work=%s kind=%s',notification['job_id'],type(exc).__name__)
            except work_mode.WorkModeRefused:
                # #208 review: refused before hand-off, so definitely not delivered (never sent later).
                service.store.update_notification(notification['id'],'cancelled')
            except TelegramNotSent:
                # A later part failing cannot make earlier accepted parts safe to replay.
                service.store.update_notification(notification['id'],'unknown' if sent_part else 'queued')
                if not sent_part:
                    service._unsent_backoff=min(TELEGRAM_UNSENT_BACKOFF_MAX,max(TELEGRAM_UNSENT_BACKOFF_FIRST,service._unsent_backoff*2))
                    service._unsent_retry_at=time.monotonic()+service._unsent_backoff
            except ProviderError:
                service.store.update_notification(notification['id'],'unknown')
        return True

    def task_progress_text(self, job_id):
        """Return safe operational evidence without request or tool payloads.

        A card is also the owner-facing recovery surface.  In particular, do
        not let a restart or a lost Telegram response look like work that is
        still running or a result that was certainly delivered.
        """
        service=self.service
        labels={'queued':msg('state.queued'),'running':msg('state.running'),'succeeded':msg('state.succeeded'),'partial':msg('label.partly_done'),
                'failed':msg('state.failed'),'cancelled':msg('state.cancelled'),'interrupted':msg('state.interrupted'),'unknown':msg('state.unknown'),
                'awaiting_connection':msg('label.waiting_for_a_connection')}
        with service.store.db() as db:
            job=db.execute('SELECT status,delivery FROM jobs WHERE id=?',(job_id,)).fetchone()
            rows=db.execute('SELECT tool,status FROM tool_events WHERE job_id=? AND tool!=? ORDER BY id LIMIT 12',(job_id,'model')).fetchall()
        if not job:return msg('service.i_can_t_find_this_task')
        lines=[msg('telegram_surface.job_status', status=labels.get(job['status'], job['status']))]
        if rows:
            lines.append(msg('telegram_surface.steps_processed', count=len(rows)))
        elif job['status']=='queued':
            lines.append(msg('service.waiting_to_run'))
        elif job['status']=='running':
            lines.append(msg('telegram_surface.agent_working'))
        elif job['status']=='interrupted':
            lines.append(msg('service.the_task_was_interrupted_by_a'))
        elif job['status']=='awaiting_connection':
            lines.append(msg('telegram_surface.waiting_connection'))
        else:
            lines.append(msg('service.see_the_full_result_in_the'))
        if job['delivery']=='unknown':
            lines.append(msg('service.telegram_delivery_could_not_be_verified'))
        elif job['delivery']=='cancelled':
            lines.append(msg('telegram_surface.delivery_cancelled'))
        return '\n'.join(lines)

    def update_task_card(self, job, state):
        """Reconcile a task card that still exists for this Work.

        Nothing sends a new card since #958 (queued Work shows only the 👀;
        running Work the draft with Stop).  Cards sent before that change may
        still sit in the owner's chat, so a state change keeps editing them
        (and `running` deletes them) exactly as before; a Work without a card
        is a no-op here.
        """
        service=self.service
        card=service.store.task_card(job['id'])
        if not card or card['message_id']<1 or card['state']==state:return
        if state=='running':
            if not service.store.mark_task_card_deleting(job['id'],card['message_id']):return
            try:
                deleted=service.telegram.delete_message(card['chat_id'],card['message_id'])
            except ProviderError:
                return
            if deleted is True:
                service.store.delete_task_card(job['id'],card['message_id'])
            return
        markup=service.task_card_markup(job['id'],state)
        try:
            with service.store.db() as db:
                service.store.require_read_checkpoint_writer(db,terminal=ws.is_terminal(state))
            service.telegram.edit_message_text(card['chat_id'],card['message_id'],
                                               service.task_card_text(job['message'],state),markup)
            service.store.save_task_card(job['id'],card['chat_id'],card['message_id'],state)
        except ProviderError:
            pass

    def ingest_settings_callback(self, callback, generation):
        """#814: the owner's apply/cancel for one Work's settings drafts.

        Exact: this notification, sent, this chat and message, the Work from
        this chat and generation, and the drafts still exactly the set the
        message offered (ids and digests).  The notification is consumed under
        the lock; the drafts are applied after it through the orchestrator's
        confirm (its own exactly-once state machine), so a slow Main/Judgment
        AI check does not hold the service lock.
        """
        service=self.service
        message=callback.get('message',{}) if isinstance(callback.get('message'),dict) else {}
        sender=callback.get('from',{}).get('id') if isinstance(callback.get('from'),dict) else None
        callback_id=callback.get('id')
        parts=str(callback.get('data') or '').split(':')
        rows,job,notification,renew_failure=[],None,None,None
        with service.lock:
            cfg=service.store.config('telegram',{})
            authorized=service._callback_authorized(cfg,generation,sender,message.get('chat',{}) if isinstance(message.get('chat'),dict) else {})
            if authorized and len(parts)==3 and parts[2] in ('confirm','cancel'):
                notification=service.store.notification(parts[1])
                job=service.store.job(notification['job_id']) if notification else None
                exact=(notification and notification['kind']=='settings_change_proposed' and notification['state']=='sent'
                       and notification['generation']==generation and notification['chat_id']==sender
                       and notification['message_id']==message.get('message_id') and job
                       and (job['channel']==f"telegram:{generation}" and job['chat_id']==sender
                            or job['channel']==prep.CHANNEL_WEB and job.get('chat_id') is None))
                rows=service.offered_settings_drafts(notification) if exact else []
                if exact and job['channel']==prep.CHANNEL_WEB:
                    # Only owner-wide ledger notices may apply a local Work's draft from this paired chat.
                    exact=bool(rows) and all(row.get('ledger_observation') for row in rows)
                    if not exact:
                        rows=[]
                if exact and not rows and parts[2]=='confirm':
                    # The tap approves the exact effects the message showed; a timeout alone is not a dead end.
                    try:rows=service.settings_orchestrator.renew_expired(service.settings_owner(job),job['channel'],job['id'],notification.get('fingerprint'))
                    except ValueError as exc:rows,renew_failure=[],str(exc)
                if rows:service.store.update_notification(notification['id'],'settings_'+parts[2]+'ing')
                elif exact and parts[2]=='cancel':
                    # Nothing left to cancel (timed out or already settled): the owner's answer is still "no change".
                    service.store.update_notification(notification['id'],'settings_canceled')
                    rows=[{'_nothing_left':True}]
        if not authorized:return
        if rows and rows[0].get('_nothing_left'):
            if isinstance(callback_id,str):
                try:service.telegram.answer_callback_query(callback_id,msg('service.nothing_was_changed'),show_alert=False)
                except ProviderError:pass
            try:service.telegram.edit_message_text(sender,notification['message_id'],msg('service.nothing_was_changed'),{'inline_keyboard':[]})
            except ProviderError:pass
            return
        # #814 review P2-3: the tap is answered first; a slow setter then runs off this poll thread.
        if isinstance(callback_id,str):
            text=(msg('service.started_applying_the_change') if rows and parts[2]=='confirm' else msg('service.done') if rows else '')
            try:service.telegram.answer_callback_query(callback_id,text,show_alert=False)
            except ProviderError:pass
        if not rows:
            # Nothing to act on: the message shows what became of it instead of leaving dead buttons.
            this_message=(notification and notification['kind']=='settings_change_proposed' and notification['chat_id']==sender
                          and notification['message_id']==message.get('message_id'))
            if this_message:
                done=renew_failure or {'settings_confirmed':msg('service.i_ve_already_applied_it'),'settings_canceled':msg('service.i_didn_t_change_it')}.get(notification['state'])
                try:
                    if done:service.telegram.edit_message_text(sender,notification['message_id'],done,{'inline_keyboard':[]})
                    else:service.telegram.edit_message_reply_markup(sender,notification['message_id'],{'inline_keyboard':[]})
                except ProviderError:pass
            elif message.get('message_id'):
                try:service.telegram.edit_message_reply_markup(sender,message['message_id'],{'inline_keyboard':[]})
                except ProviderError:pass
            return
        lines=[]
        owner,channel=service.settings_owner(job),job['channel']
        for row in rows:
            try:
                result=(service.settings_orchestrator.confirm(owner,channel,row['id'],row['digest'],
                                                           notify=lambda text,job=job:service.settings_followup(job,text))
                        if parts[2]=='confirm' else service.settings_orchestrator.cancel(owner,channel,row['id']))
                lines.append(result.get('response') or msg('service.done'))
            except ValueError as exc:
                lines.append(f"{service.settings_orchestrator.short_label(row)}: {exc}")
        LOG.info('settings drafts %s by owner button work=%s count=%s',parts[2],job['id'],len(rows))
        service.store.update_notification(notification['id'],'settings_confirmed' if parts[2]=='confirm' else 'settings_canceled')
        try:service.telegram.edit_message_text(sender,notification['message_id'],'\n'.join(lines),{'inline_keyboard':[]})
        except ProviderError:pass

    def ingest_engine_recovery_callback(self, callback, generation):
        """Select an existing alternate route from this exact usage-limit reply."""
        service=self.service
        message=callback.get('message',{}) if isinstance(callback.get('message'),dict) else {}
        chat=message.get('chat',{}) if isinstance(message.get('chat'),dict) else {}
        sender=callback.get('from',{}).get('id') if isinstance(callback.get('from'),dict) else None
        callback_id=callback.get('id')
        parts=str(callback.get('data') or '').split(':')
        selected_name=None
        selected_engine=None
        reason=''
        job=None
        with service.lock:
            cfg=service.store.config('telegram',{})
            authorized=service._callback_authorized(cfg,generation,sender,chat)
            if authorized and len(parts)==3 and parts[0]=='p7e':
                job=service.store.job(parts[1])
                turn=service.telegram_turns.get(parts[1])
                provenance=service.store.turn_provenance(parts[1]) or {}
                engine_id=provenance.get('engine')
                exact=(job and job.get('status')=='failed' and job.get('channel')==f'telegram:{generation}'
                       and job.get('chat_id')==sender and provenance.get('route')=='subscription'
                       and provenance.get('failure_class')=='usage-limit' and not provenance.get('usage_limit_recovery_selected')
                       and turn and turn.get('chat_id')==sender and turn.get('reply_message_id')==message.get('message_id'))
                options=service.usage_limit_route_options(job) if exact else []
                option=next((item for item in options if item['id']==parts[2]),None)
                if option and engine_id:
                    selected_name=option['name']
                    selected_engine=parts[2]
        if selected_engine and job and engine_id:
            try:
                service.connect_subscription_engine({'engine':selected_engine,'officially_authenticated':True,
                                                  'recovery_work_id':job['id'],'expected_current':engine_id})
            except ValueError as exc:
                reason=str(exc)
                selected_name=None
            except Exception as exc:
                LOG.warning('usage-limit route change failed work=%s kind=%s',job['id'],type(exc).__name__)
                reason=msg('telegram_surface.check_ai')
        if selected_name:
            # Keep the existing retry/details controls, but consume every route
            # choice on this one failed reply. The failed Work is never queued.
            try:
                controls=service.reply_controls(job,False)
                service.telegram.edit_message_reply_markup(sender,message.get('message_id'),
                                                        reply_controls_markup(job['id'],controls))
            except ProviderError:pass
            reason=msg('telegram_surface.switched_ai', selected_name=selected_name)
        if isinstance(callback_id,str):
            try:service.telegram.answer_callback_query(callback_id,reason,show_alert=not bool(selected_name))
            except ProviderError:pass

    def ingest_callback(self, callback, generation):
        """Accept only paired-owner, exact-message task and approval callbacks."""
        service=self.service
        if isinstance(callback.get('data'),str) and callback['data'].startswith('p7e:'):
            return service.ingest_engine_recovery_callback(callback,generation)
        if isinstance(callback.get('data'),str) and callback['data'].startswith('p7s:'):
            return service.ingest_settings_callback(callback,generation)
        # #2123: a yes to something the owner may have replaced since is judged first, off this thread and the lock.
        check=self._later_words_check(callback,generation)
        if check is None:return self._ingest_callback(callback,generation)
        def checked():
            check()
            self._ingest_callback(callback,generation)
        service.steer_spawn(checked)

    def _later_words_check(self, callback, generation):
        """The judgment a yes button waits for because the owner wrote something after what it confirms, or None (#2123)."""
        service=self.service
        parts=str(callback.get('data') or '').split(':')
        memory=len(parts)==4 and parts[0]=='p7m' and parts[3]=='accept'
        terms=len(parts)==3 and parts[0]=='p7k' and parts[2]=='confirm'
        message=callback.get('message') if isinstance(callback.get('message'),dict) else {}
        if not (memory or terms) or not service._callback_authorized(service.store.config('telegram',{}),generation,
                                                                    (callback.get('from') or {}).get('id'),message.get('chat') or {}):
            return None
        notification=service.store.notification(parts[1])
        job=service.store.job(notification['job_id']) if notification and notification['state']=='sent' else None
        if not job:return None
        later=service.later_instructions
        if memory:
            shown={item['id'] for item in (service.memory_binding(notification) or {'candidates':[]})['candidates'] if isinstance(item,dict)}
            rows=[row for row in service.store.memory_candidates(MEMORY_OWNER,job['id'],limit=101) if row['id'] in shown]
            if all(later.state(job,memory_item(row))==CLEAR for row in rows):return None
            return lambda:later.check_memory(job,only=shown)
        item=later.terms_item(notification.get('fingerprint') or '')
        if item is None or later.state(job,item)==CLEAR:return None
        return lambda:later.judge(job,item)

    def _ingest_callback(self, callback, generation):
        service=self.service
        with service.lock:
            cfg=service.store.config('telegram',{})
            sender=callback.get('from',{}).get('id')
            message=callback.get('message',{})
            chat=message.get('chat',{}) if isinstance(message,dict) else {}
            callback_id=callback.get('id')
            data=callback.get('data','')
            authorized=service._callback_authorized(cfg,generation,sender,chat)
            changed=False
            #: (text, show_alert) for this tap's answerCallbackQuery.  Detail is
            #: shown as the tap's own alert (#581) instead of a new bubble.
            alert=None
            if authorized and isinstance(data,str) and data[:4] in ('p7v:','p7d:'):
                job_id=data[4:]
                job=service.store.job(job_id)
                card=service.store.task_card(job_id) if data.startswith('p7v:') else None
                turn=service.telegram_turns.get(job_id) if data.startswith('p7d:') else None
                exact_surface=((card and card['chat_id']==sender and card['message_id']==message.get('message_id'))
                               or (turn and turn['chat_id']==sender and turn['reply_message_id']==message.get('message_id')))
                if (job and exact_surface and job['channel']==f"telegram:{generation}" and job['chat_id']==sender):
                    progress=service.task_progress_text(job_id)
                    if len(progress)<=200:
                        alert=(progress,True)
                    else:
                        # An alert holds 200 characters; never truncate a
                        # truth line (unknown delivery) - send it instead.
                        try:service.telegram.send_message(sender,progress)
                        except ProviderError:pass
                    changed=True
            elif authorized and isinstance(data,str) and data.startswith('p7r:'):
                job_id=data[4:]
                job=service.store.job(job_id)
                turn=service.telegram_turns.get(job_id)
                if (job and turn and turn['chat_id']==sender and turn['reply_message_id']==message.get('message_id')
                        and job['channel']==f"telegram:{generation}" and job['chat_id']==sender):
                    retry_id,reason=service.retry_from_control(job,generation,sender)
                    if retry_id:
                        alert=(msg('service.i_ll_try_again'),False)
                        changed=True
                        self.consume_control(sender,message.get('message_id'),
                                              reply_controls_markup(job_id,(CONTROL_RETRY,),consumed=(CONTROL_RETRY,)))
                    else:
                        alert=(reason,True)
            elif authorized and isinstance(data,str) and data.startswith('p7c:'):
                job_id=data[4:]
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    job=db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
                    card=service.store.telegram.card_row(db,job_id)
                    if (job and card and card['message_id']==-2 and isinstance(message.get('message_id'),int)
                            and card['chat_id']==sender and job['channel']==f"telegram:{generation}"
                            and job['chat_id']==sender and job['status']=='queued'):
                        service.store.telegram.confirm_unknown_card(db,job_id,message['message_id'])
                        card=service.store.telegram.card_row(db,job_id)
                    if (job and card and card['chat_id']==sender and card['message_id']==message.get('message_id')
                            and job['channel']==f"telegram:{generation}" and job['chat_id']==sender and job['status']=='queued'):
                        db.execute("UPDATE jobs SET status='cancelled',error=?,delivery='cancelled' WHERE id=? AND status='queued'",(msg('telegram_surface.cancelled_by_owner'),job_id))
                        changed=db.total_changes==1
                        job=dict(job)
                if changed:
                    if service.context_observations.cancel_work_requests(job_id):service.store.remove_telegram_photo(job_id)
                    service.update_task_card(job,'cancelled')
                    service._clear_queued_presence(job)
            elif authorized and isinstance(data,str) and data.startswith('p7x:'):
                choice=service.store.telegram_context_choice(data[4:])
                exact=(choice and choice['state']=='offered' and choice['generation']==generation
                       and choice['chat_id']==sender and choice['message_id']==message.get('message_id'))
                if exact:
                    selected=service.store.select_telegram_context_choice(choice['token'])
                    with service.store.db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        job=db.execute('SELECT * FROM jobs WHERE id=?',(selected['job_id'],)).fetchone()
                        if job and job['status']=='awaiting_context' and job['channel']==f"telegram:{generation}" and job['chat_id']==sender:
                            service.store.attach_context(selected['job_id'],[selected['event_id']],service.context_assistant_id(),db)
                            db.execute("UPDATE jobs SET status='queued',error=NULL WHERE id=?",(selected['job_id'],))
                            job=dict(job)
                        else: job=None
                    if job:
                        try:service.telegram.edit_message_text(sender,message.get('message_id'),msg('service.i_ve_attached_the_selected_context'),{'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
            elif authorized and isinstance(data,str) and data.startswith('p7n:'):
                job_id=data[4:]
                choice=service.store.telegram_context_choice_for_job(job_id)
                exact=(choice and choice['generation']==generation and choice['chat_id']==sender and choice['message_id']==message.get('message_id'))
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    job=db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
                    if exact and job and job['status']=='awaiting_context' and job['channel']==f"telegram:{generation}" and job['chat_id']==sender:
                        db.execute("UPDATE jobs SET status='queued',error=NULL WHERE id=?",(job_id,))
                        job=dict(job)
                    else:job=None
                if job:
                    try:service.telegram.edit_message_text(sender,message.get('message_id'),msg('telegram_surface.without_context'),{'inline_keyboard':[]})
                    except ProviderError:pass
                    changed=True
            elif authorized and isinstance(data,str) and data.startswith('p7w:'):
                # #656: one guarded browser step of one Work.  Exact: this
                # notification, sent, this chat and message, and the request
                # it names is still the pending one (fingerprint).
                parts=data.split(':')
                if len(parts)==3 and parts[2] in ('approve','deny'):
                    notification=service.store.notification(parts[1])
                    pending=service._browser_request(notification['job_id']) if notification else None
                    exact=(notification and notification['kind']=='browser_approval_needed' and notification['state']=='sent'
                           and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id') and pending
                           and pending.get('state')=='requested' and notification['fingerprint']==pending.get('offer_digest'))
                    if exact:
                        decision=service._decide_browser_step(notification['job_id'],parts[2]=='approve',notification['fingerprint'])
                        result_kind='browser_approved' if decision.get('approved') else 'browser_denied'
                        service.store.update_notification(notification['id'],result_kind)
                        # #1472: say what really happened (approved but not continued, or stale), never "continuing".
                        said=service.step_approval_result_text(notification['job_id'],decision,parts[2]=='approve')
                        try:service.telegram.edit_message_text(sender,notification['message_id'],said,{'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
            elif authorized and isinstance(data,str) and data.startswith('p7b:'):
                parts=data.split(':')
                notification=service.store.notification(parts[1]) if len(parts)==3 and parts[2]=='resume' else None
                exact=(notification and notification['kind']=='budget_continue' and notification['state']=='sent'
                       and notification['generation']==generation and notification['chat_id']==sender
                       and notification['message_id']==message.get('message_id'))
                if exact:
                    result=service.budget_continue_decision({'work_id':notification['job_id'],'nonce':notification['fingerprint']})
                    service.store.update_notification(notification['id'],'budget_continue_answered')
                    try:service.telegram.edit_message_text(sender,notification['message_id'],result['response'],{'inline_keyboard':[]})
                    except ProviderError:pass
                    changed=True
            elif authorized and isinstance(data,str) and data.startswith('p7l:'):
                # #709: the owner's answer to one Work's in-flow login.  Exact:
                # this notification, sent, this chat and message, and the login
                # it names is still the offered one (nonce as fingerprint).
                parts=data.split(':')
                if len(parts)==3 and parts[2]=='reopen':
                    # #1573: the expired prompt's one button; exact as below, for the expired login it named.
                    notification=service.store.notification(parts[1])
                    exact=(notification and notification['kind']=='browser_login_needed'
                           and notification['state']=='browser_login_expired'
                           and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id')
                           and service.reopen_browser_login(notification['job_id'],notification['fingerprint']))
                    if exact:
                        # #192: the old prompt sits far up the chat; it only loses its button, and the reopening
                        # is said at the bottom, where the owner is reading.
                        try:service.telegram.edit_message_text(sender,notification['message_id'],BROWSER_LOGIN_REOPENED_TEXT,{'inline_keyboard':[]})
                        except ProviderError:pass
                        # Only while still the expired prompt: the work loop may already have re-armed it, and
                        # then its new prompt is the bottom line.
                        if service.store.telegram.mark_login_reopened(notification['id']):
                            try:sent=service.telegram.send_message(sender,BROWSER_LOGIN_REOPENING_TEXT)
                            except ProviderError:sent=None
                            # A window that cannot open is then said on this bottom line (``_reopen_failed``).
                            if isinstance(sent,dict) and isinstance(sent.get('message_id'),int):
                                service.store.telegram.move_reopened_login(notification['id'],sent['message_id'])
                        changed=True
                elif len(parts)==3 and parts[2] in ('done','skip','phone'):
                    notification=service.store.notification(parts[1])
                    row=service._browser_login(notification['job_id']) if notification else None
                    exact=(notification and notification['kind']=='browser_login_needed' and notification['state']=='sent'
                           and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id') and row
                           and row.get('state')=='offered' and notification['fingerprint']==row.get('nonce'))
                    if exact and parts[2]=='phone':
                        # #939: the same window from the phone; the link goes to this (paired owner) chat only,
                        # from its own thread (the tunnel takes seconds to open).
                        started=service._start_remote_login_for_work(notification['job_id'],row['nonce'],sender)
                        alert=(BROWSER_LOGIN_PHONE_ALERT if started else remote_login.BUSY_TEXT,not started)
                        changed=started
                    elif exact:
                        # The work loop closes the window and settles it (never this poll thread).
                        decided=service._request_login_decision(notification['job_id'],row['nonce'],'resume' if parts[2]=='done' else 'skip')
                        changed=decided.get('state') is not None
            elif authorized and isinstance(data,str) and data.startswith('p7p:'):
                # #659: the owner's explicit yes/no for one Work's proposed
                # preparations.  Exact: this notification, sent, this chat
                # and message, and the proposals are still exactly the set
                # the message offered (fingerprint).
                parts=data.split(':')
                if len(parts)==3 and parts[2]=='cancel':
                    # #1455: cancel exactly the reservations this message confirmed (accepted here, or
                    # scheduled by the owner's own request); this chat and message only.
                    notification=service.store.notification(parts[1])
                    exact=(notification and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id')
                           and (notification['kind'],notification['state']) in (('preparation_proposed','preparation_accepted'),
                                                                                ('preparation_scheduled','sent')))
                    if exact:
                        cancelled={}
                        for preparation_id in prepared_ids(notification):
                            try:
                                row=service.cancel_preparation(preparation_id)
                                # #1752: the stop reaches the commitment's live row; the undo restores what it ended.
                                cancelled.update(row.get('stopped_rows') or {})
                            except prep.PreparationRefusal:continue
                        result_kind='preparation_cancelled' if cancelled else 'preparation_already_settled'
                        LOG.info('preparation cancel by owner button work=%s count=%s',notification['job_id'],len(cancelled))
                        service.store.update_notification(notification['id'],result_kind,fingerprint=json.dumps(cancelled))
                        markup=service.preparation_restore_markup(notification['id']) if cancelled else {'inline_keyboard':[]}
                        try:service.telegram.edit_message_text(sender,notification['message_id'],service.notification_text(result_kind),markup)
                        except ProviderError:pass
                        changed=True
                elif len(parts)==3 and parts[2]=='restore':
                    notification=service.store.notification(parts[1])
                    exact=(notification and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id')
                           and notification['kind'] in ('preparation_proposed','preparation_scheduled')
                           and notification['state']=='preparation_cancelled')
                    if exact:
                        try:cancelled=json.loads(notification['fingerprint'])
                        except (ValueError,TypeError):cancelled={}
                        if not isinstance(cancelled,dict):cancelled={}
                        restored=[]
                        for preparation_id,revision in cancelled.items():
                            if not isinstance(revision,(int,float)) or isinstance(revision,bool):continue
                            try:service.restore_preparation(preparation_id,cancelled_at=revision)
                            except prep.PreparationRefusal:continue
                            restored.append(preparation_id)
                        if restored:
                            result_kind='preparation_accepted' if notification['kind']=='preparation_proposed' else 'sent'
                            service.store.update_notification(notification['id'],result_kind,
                                fingerprint=PREPARED_IDS_PREFIX+','.join(restored))
                            text=service.scheduled_notice_text(restored)
                            try:service.telegram.edit_message_text(sender,notification['message_id'],text,
                                                                  service.preparation_cancel_markup(notification['id']))
                            except ProviderError:pass
                            changed=True
                elif len(parts)==3 and parts[2] in ('accept','deny'):
                    notification=service.store.notification(parts[1])
                    # Only the rows this message rendered (digest of the shown page).
                    proposals=service.offered_proposals(notification)[0] if notification else []
                    exact=(notification and notification['kind']=='preparation_proposed' and notification['state']=='sent'
                           and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id') and proposals)
                    if exact:
                        text=service.answer_preparation_proposal(notification,proposals,parts[2]=='accept')
                        changed=service.store.notification(notification['id'])['state']!='sent'
                        if not changed:alert=(text,True)
            elif authorized and isinstance(data,str) and data.startswith('p7m:'):
                # #818: the owner's yes/no for one candidate (or all open ones) of a
                # memory prompt.  Exact: this notification, sent, this chat and
                # message, within its TTL, and a candidate not yet decided here;
                # each is then re-validated against what the message showed.
                parts=data.split(':')
                if len(parts)==4 and parts[3] in ('accept','reject'):
                    notification=service.store.notification(parts[1])
                    binding=service.memory_binding(notification) if notification and notification['kind'] in MEMORY_PROMPT_KINDS else None
                    # #818 review: only a candidate the message showed complete is tappable.
                    open_=service.memory_open(binding) if binding and 'sent' in binding else []
                    targets=(open_ if parts[2]=='a' else
                             [int(parts[2])] if parts[2].isdigit() and int(parts[2]) in open_ else [])
                    exact=(targets and notification['state']=='sent'
                           and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id'))
                    if exact:
                        answered=service.answer_memory_prompt(notification,binding,targets,parts[3]=='accept')
                        if answered['expired']:
                            alert=(MEMORY_CANDIDATES_EXPIRED_TEXT,True)
                        else:
                            if answered['outdated']:alert=(MEMORY_CANDIDATES_OUTDATED_TEXT,True)
                            elif answered['unchecked']:alert=(msg('notice.later_words_unchecked'),True)
                            changed=True
            elif authorized and isinstance(data,str) and data.startswith('p7q:'):
                # #719: stop one watch from its own notification.  Exact: this
                # notification, sent, this chat and message; the same cancel
                # as Settings, so a running Work finishes as its own Work.
                parts=data.split(':')
                if len(parts)==3 and parts[2]=='stop':
                    notification=service.store.notification(parts[1])
                    job=service.store.job(notification['job_id']) if notification else None
                    preparation_id=prep.preparation_of((job or {}).get('request_key'))
                    exact=(notification and notification['kind']==prep.NOTIFY_KIND and notification['state']=='sent'
                           and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id') and preparation_id)
                    if exact:
                        try:
                            stopped=service.cancel_preparation(preparation_id)
                        except prep.PreparationRefusal:
                            stopped=None
                        if stopped is not None:
                            LOG.info('preparation cancel by owner button id=%s changed=%s',preparation_id,stopped['changed'])
                            alert=(msg('service.watching_has_stopped_no_more_updates') if stopped['changed'] else msg('telegram_surface.watch_stopped'),False)
                            try:service.telegram.edit_message_reply_markup(sender,notification['message_id'],{'inline_keyboard':[]})
                            except ProviderError:pass
                            changed=True
            elif authorized and isinstance(data,str) and data.startswith('p7k:'):
                # #798: stop a line from its announcement, or undo a standing rule from its restatement.
                # Exact: this notification, sent, this chat and message; each acts once.
                parts=data.split(':')
                notification=service.store.notification(parts[1]) if len(parts)==3 else None
                exact=(notification and notification['state']=='sent' and notification['generation']==generation
                       and notification['chat_id']==sender and notification['message_id']==message.get('message_id'))
                line_id,_sep,version=str((notification or {}).get('fingerprint') or '').partition(':')
                rule_range=(entrusted_lines.rule_notice_range(version)
                            if exact and notification['kind'].startswith(entrusted_lines.NOTICE_RULE) else None)
                if exact and parts[2]=='confirm' and notification['kind'].startswith(entrusted_lines.NOTICE_TERMS):
                    # #1838: the owner confirms exactly the terms version this notice was bound to; a newer or
                    # already confirmed version, or a stopped line, confirms nothing.
                    confirmed=service.preparations_service.terms_service.confirm_by_button(notification)
                    if confirmed is not None:
                        LOG.info('line terms confirmed by owner button id=%s version=%s',line_id,confirmed['version'])
                        service.store.update_notification(notification['id'],'terms_confirmed')
                        try:service.telegram.edit_message_text(sender,notification['message_id'],
                                                               service._redact_known_secrets(msg('lines.terms_confirmed',
                                                                   days=confirmed['review_every_days'])),
                                                               {'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
                    else:
                        alert=(service.preparations_service.terms_service.not_confirmed_text(notification),False)
                elif exact and parts[2]=='protect' and notification['kind'].startswith(entrusted_lines.NOTICE_PROTECTIVE):
                    changed = service.preparations_service.protective_orders.confirm_by_button(notification)
                    if changed:
                        service.store.update_notification(notification['id'], 'protective_confirmed')
                        try:
                            service.telegram.edit_message_reply_markup(sender, notification['message_id'],
                                                                       {'inline_keyboard': []})
                        except ProviderError:
                            pass
                        alert = (msg('lines.protective_confirmed'), False)
                    else:
                        alert = (msg('lines.refused_protective_unavailable'), False)
                elif exact and parts[2]=='continue' and notification['kind']==prep.LOSS_CAP_NOTICE_KIND:
                    # #1849 (D11, C17): the owner continues past exactly the delegation's cap this notice named, for
                    # the settlement day it was sent in; a later day, or a cap no longer reached, continues nothing.
                    continued=service.payment_authority.continue_by_button(notification)
                    if continued:
                        LOG.info('delegation cap continued by owner button caps=%s',','.join(continued['caps']))
                        service.store.update_notification(notification['id'],'cap_continued')
                        try:service.telegram.edit_message_text(sender,notification['message_id'],
                                                               service._redact_known_secrets(msg('owner_roots.cap_continued',
                                                                   account=continued['account'],delegation=continued['delegation'],caps=', '.join(
                                                                       msg('owner_roots.cap_which_'+code) for code in continued['caps']))),
                                                               {'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
                    else:
                        alert=(msg('owner_roots.cap_continue_stale'),False)
                elif exact and parts[2]=='stop' and notification['kind'].startswith(entrusted_lines.NOTICE_OPENED):
                    try:
                        brief,stopped=service.preparations_service.stop_line(line_id)
                    except entrusted_lines.LineRefusal:
                        brief=None
                    if brief is not None:
                        LOG.info('line stop by owner button id=%s changed=%s',line_id,stopped)
                        service.store.update_notification(notification['id'],'line_stopped')
                        try:service.telegram.edit_message_text(sender,notification['message_id'],
                                                               service._redact_known_secrets(msg('lines.stopped',task=entrusted_lines.line_name(brief))),
                                                               {'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
                elif exact and parts[2]=='undo' and notification['kind'].startswith(prep.SELF_CHANGE_NOTICE_PREFIX):
                    undone=service.preparations_service.undo_self_change(notification['fingerprint'])
                    LOG.info('preparation self-change undo by owner button undone=%s',undone)
                    if undone:
                        service.store.update_notification(notification['id'],'self_change_undone')
                        try:service.telegram.edit_message_text(sender,notification['message_id'],
                                                               service._redact_known_secrets(msg('preparations.self_change_undone')),
                                                               {'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
                    else:
                        alert=(msg('preparations.self_change_undo_stale'),False)
                # Keep Undo working for open-matters notices that were already sent (#1228).
                elif exact and parts[2]=='undo' and (rule_range or (
                        notification['kind'].startswith(entrusted_lines.NOTICE_PLAN) and version.isdecimal())):
                    # #1227: a rule notice of one owner Work covers ``first:last``; its undo reverts the whole set.
                    first,last=rule_range or (int(version),None)
                    try:
                        brief=service.preparations_service.undo_line_version(line_id,first,through=last)
                    except entrusted_lines.LineRefusal:
                        brief=None
                        alert=(msg('lines.undo_stale'),False)
                    if brief is not None:
                        LOG.info('line rule undone by owner button id=%s version=%s',line_id,version)
                        service.store.update_notification(notification['id'],'line_undone')
                        try:service.telegram.edit_message_text(sender,notification['message_id'],
                                                               service._redact_known_secrets(msg('lines.undone')),
                                                               {'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
            elif authorized and isinstance(data,str) and data.startswith('v1c:'):
                parts=data.split(':')
                if len(parts)==3 and parts[2] in ('approve','deny'):
                    notification=service.store.notification(parts[1])
                    attachment=service.store.context_attachment(notification['job_id']) if notification else None
                    current_model=service.store.config('model',{})
                    exact=(notification and notification['kind']=='context_approval_needed' and notification['state']=='sent'
                           and notification['generation']==generation and notification['chat_id']==sender
                           and notification['message_id']==message.get('message_id') and attachment
                           and attachment['assistant_id']==service.context_assistant_id(current_model)
                           and not attachment['approved'] and service.external_model(current_model))
                    if exact:
                        if parts[2]=='approve':
                            service.store.approve_context_attachment(notification['job_id'])
                            # This job did not run a model turn; returning it to
                            # the durable queue is a continuation of this exact
                            # owner-approved request, not a replay after failure.
                            with service.store.db() as db:
                                db.execute("UPDATE jobs SET status='queued',error=NULL,delivery='none' WHERE id=? AND status='failed'",(notification['job_id'],))
                            result_kind='approved'
                        else:
                            result_kind='denied'
                            service.store.remove_telegram_photo(notification['job_id'])
                        service.store.update_notification(notification['id'],result_kind)
                        try:service.telegram.edit_message_text(sender,notification['message_id'],
                            (msg('service.context_sharing_for_this_task_is') if parts[2]=='approve' else msg('telegram_surface.context_denied')),
                            {'inline_keyboard':[]})
                        except ProviderError:pass
                        changed=True
            if authorized and changed and isinstance(data,str) and data[:4] not in VIEW_CONTROLS:
                # #762: the owner's act enters the conversation the next turn reads.
                service.record_owner_tap(tapped_label(message,data),message.get('text') or message.get('caption'),
                                         f"telegram:{generation}")
            if authorized and isinstance(callback_id,str):
                text,show=alert or (msg('service.done') if changed else '',False)
                try:service.telegram.answer_callback_query(callback_id,text,show_alert=show)
                except ProviderError:pass
            if authorized and not changed and not alert and message.get('message_id'):
                # A tap that can no longer act removes its dead buttons rather than leaving them to be pressed again.
                try:service.telegram.edit_message_reply_markup(sender,message['message_id'],{'inline_keyboard':[]})
                except ProviderError:pass

    def _receive_secret_input(self, generation, sender, message_id, session, key, token):
        from . import api_input, phone_input, secret_miniapp
        from .telegram_locale import translate

        service = self.service
        orchestrator = service.settings_orchestrator

        def paired():
            cfg = service.store.config('telegram', {})
            return not work_mode.active(service.store) and service._callback_authorized(
                cfg, generation, sender, {'type': 'private', 'id': sender})

        try:
            # The initial keyboard can arrive before confirmation finishes settling the input wait.
            with orchestrator._category_locks['api_connections']:
                if not paired():
                    return
            reason, response = 'closed', msg('api_input.miniapp_closed')
            retry = False
            if session is not None and session.kind == phone_input.API_SLOT:
                if session.expired():
                    session.finish('expired')
                elif (key is not None and service.phone_input_session() is session and session.miniapp_key is key
                      and session.api_draft['channel'] == f'telegram:{generation}'):
                    try:
                        body = json.loads(key.open(token))
                    except secret_miniapp.SecretMiniAppError as exc:
                        reason = exc.reason
                        if reason != 'used':
                            session.finish('expired')
                    else:
                        if not paired():
                            return
                        try:
                            response = api_input.submit(service, session, body)['response']
                            reason = 'saved'
                        except ValueError as exc:
                            response = str(exc)
                            if any(value and value in response for value in body.values()):
                                response = msg('api_input.input_failed')
                            reason, retry = 'submit_failed', True
                        except Exception:
                            response = msg('api_input.input_failed')
                            reason, retry = 'submit_failed', True
            LOG.info('secret mini app input %s', reason)
            if not paired():
                return
            lang = phone_input.owner_language(service.store)
            try:
                service.telegram.call('sendMessage', {'chat_id': sender, 'text': translate(response, lang),
                                                      'reply_markup': {'remove_keyboard': True}})
            except ProviderError:
                pass
            if isinstance(message_id, int):
                try:
                    service.telegram.call('deleteMessage', {'chat_id': sender, 'message_id': message_id})
                except ProviderError:
                    pass
            if retry and service.phone_input_session() is session and not session.expired():
                row = orchestrator._drafts().get(session.api_draft['id']) or {}
                if row.get('state') == 'awaiting-input':
                    try:
                        if session.miniapp_rearms < 3 and paired() and api_input.miniapp_available(service):
                            api_input.send_miniapp(service, session)
                        else:
                            session.finish('expired')
                    except Exception:
                        session.finish('expired')
                        LOG.info('secret mini app input retry_unavailable')
        except Exception:
            # The update and decrypted values are never attached to a poll or worker exception.
            LOG.info('secret mini app input failed')

    def ingest_update(self, update, generation):
        service=self.service
        with service.lock:
            cfg=service.store.config('telegram',{})
            if not cfg.get('enabled') or cfg.get('generation')!=generation: return
            update_id=update.get('update_id')
            if not isinstance(update_id,int) or update_id<cfg.get('cursor',0): return
            # #626: an edit is a source revision of an earlier message, never
            # a new request or a pairing attempt, so its text is not a turn.
            edited=not isinstance(update.get('message'),dict) and isinstance(update.get('edited_message'),dict)
            message=update['edited_message'] if edited else update.get('message',{})
            sender=message.get('from',{}).get('id')
            chat=message.get('chat',{})
            if 'web_app_data' in message:
                cfg['cursor']=update_id+1
                service.store.put('telegram',cfg)
                if service._callback_authorized(cfg,generation,sender,chat) and not work_mode.active(service.store):
                    session=service.phone_input_session()
                    key=session.miniapp_key if session is not None else None
                    payload=message['web_app_data']
                    args=(generation,sender,message.get('message_id'),session,key,
                          payload.get('data') if isinstance(payload,dict) else None)
                    threading.Thread(target=self._receive_secret_input,args=args,
                                     name='agentos-telegram-secret-input',daemon=True).start()
                return
            photo=message.get('photo') if not edited else None
            has_photo=isinstance(photo,list) and bool(photo)
            media_group_id=message.get('media_group_id') if has_photo else None
            text='' if edited else (message.get('text') or message.get('caption',''))
            # Keep the original text available for the task, but a mixed-origin
            # message cannot provide the owner's words for an authority decision.
            # #2137: Telegram's ``quote`` (a reply quoting part of another message) is
            # not mixed origin: it is never read, and ``text`` is only what the owner typed.
            quoted = (contains_quote_entities(message.get('entities'))
                      or contains_quote_entities(message.get('caption_entities')))
            owner_typed = not (quoted or self.forwarding_origin(message))
            replied=message.get('reply_to_message') if isinstance(message.get('reply_to_message'),dict) else {}
            replied_to=replied.get('message_id') if isinstance(replied.get('message_id'),int) else None
            photo_file_id=None
            if has_photo:
                candidates=[item for item in photo if isinstance(item,dict) and isinstance(item.get('file_id'),str)
                            and item.get('file_id')]
                def photo_rank(item):
                    width=item.get('width');height=item.get('height');size=item.get('file_size')
                    pixels=(width*height if isinstance(width,int) and not isinstance(width,bool)
                            and isinstance(height,int) and not isinstance(height,bool) else 0)
                    return pixels,size if isinstance(size,int) and not isinstance(size,bool) else 0
                chosen=max(candidates,key=photo_rank) if candidates else {}
                photo_file_id=chosen.get('file_id') or 'invalid-telegram-file-id'
                if not isinstance(text,str) or not text.strip():text='[사진 첨부]'
            private=chat.get('type')=='private' and isinstance(sender,int) and chat.get('id')==sender
            authorized=private and sender==cfg.get('user_id')
            paired=False
            if private and isinstance(text,str) and text.startswith('/start ') and cfg.get('pair_code') and time.time()<cfg.get('pair_expires',0):
                if hmac.compare_digest(text[7:].strip().encode(),cfg['pair_code'].encode()):
                    cfg.update(user_id=sender,pair_code='',pair_expires=0)
                    authorized=True
                    paired=True
                    text='/start'
            if private and not authorized and isinstance(text,str) and text:
                service._log_unpaired_message()
            if paired:
                # #1344: Still welcomes the owner in their Telegram language.
                lang=message.get('from',{}).get('language_code')
                if isinstance(lang,str) and 0<len(lang)<=16:cfg['owner_language']=lang
            if authorized and isinstance(text,str) and len(text)>MAX_OWNER_MESSAGE_CHARS:
                # #832 (B14): an over-long message reaches the worker truncated,
                # with a note that says so, instead of being dropped silently.
                text=truncated_owner_message(text)
            # #173 slice B: never on keywords.  The owner's explicit ``/context <request>``
            # opens the saved-context choice here; a request in prose opens it when the
            # capability-need judgment selects ``saved-context`` (``hold_for_saved_context``).
            guided_request=service.guided_context_request(text) if authorized else None
            if guided_request is not None:text=guided_request
            guided_context_requested=guided_request is not None and bool(service.context_inbox().list())
            unqueued=[]
            # #1305: the chat whose location just continued a request; its keyboard goes at once.
            located_chat=None
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                guided_context=False
                if authorized and isinstance(text,str) and 0<len(text)<=MAX_OWNER_MESSAGE_CHARS:
                    album_key=(f'tg-album:{generation}:{sender}:{hashlib.sha256(media_group_id.encode()).hexdigest()}'
                               if isinstance(media_group_id,str) and 1<=len(media_group_id)<=128 else None)
                    album=(service.store.telegram.album(db,generation,sender,media_group_id) if album_key else None)
                    album_created=False
                    if album_key:
                        if album:
                            task_id=album['job_id']
                        else:
                            existing=db.execute('SELECT id,status,message FROM jobs WHERE request_key=?',(album_key,)).fetchone()
                            album_caption=''
                            if existing and existing['status']=='queued':
                                task_id=existing['id']
                                album_caption=existing['message'] if existing['message']!='[사진 첨부]' else ''
                            elif existing:
                                # A protocol-late album member must not mutate a Work already in flight.
                                album_key=None
                            else:
                                task_id=service.store.enqueue('[사진 첨부]',album_key,f'telegram:{generation}',sender,db=db,owner_typed=owner_typed)
                            if album_key:
                                service.store.telegram.add_album(db,task_id,generation,sender,media_group_id,album_caption)
                                album_created=True
                        if album_key:
                            current=service.store.telegram.album_caption(db,task_id)
                            captions=[part for part in (current['caption'] or '').split('\n\n') if part]
                            if text!='[사진 첨부]' and text not in captions:captions.append(text)
                            caption='\n\n'.join(captions)[:MAX_OWNER_MESSAGE_CHARS]
                            parsed_album_context=service.parse_context_request(caption)
                            if parsed_album_context:
                                event_ids,caption=parsed_album_context
                                service.store.attach_context(task_id,event_ids,service.context_assistant_id(),db)
                            elif guided_context_requested:
                                db.execute("UPDATE jobs SET status='awaiting_context' WHERE id=? AND status='queued'",(task_id,))
                                guided_context=True
                            service.store.telegram.touch_album(db,task_id,caption)
                            db.execute(f"UPDATE jobs SET message=? WHERE id=? AND status IN {ws.sql_in(ws.QUEUED_CONTEXT)}",
                                       (caption or '[사진 첨부]',task_id))
                            service.store.attach_telegram_photo(task_id,photo_file_id,db=db)
                            service.store.mark_telegram_photo_attached(task_id,db=db)
                            if album_created:
                                service.telegram_turns.record_source(task_id,sender,message.get('message_id'),db=db)
                                service.context_observations.note_text_source(db,task_id,message,generation)
                            if quoted:
                                db.execute('UPDATE jobs SET owner_typed=NULL,owner_words=NULL WHERE id=?', (task_id,))
                            self.note_forwarding(db,task_id,message)
                            text=caption or '[사진 첨부]'
                        else:
                            album_key=None
                    if not album_key:
                        parsed=service.parse_context_request(text)
                        if parsed:
                            event_ids,text=parsed
                            task_id=service.store.enqueue(text,f'tg:{generation}:{update_id}',f'telegram:{generation}',sender,db=db,owner_typed=owner_typed)
                            service.store.attach_context(task_id,event_ids,service.context_assistant_id(),db)
                        else:
                            task_id=service.store.enqueue(text,f'tg:{generation}:{update_id}',f'telegram:{generation}',sender,db=db,owner_typed=owner_typed)
                            if guided_context_requested:
                                db.execute("UPDATE jobs SET status='awaiting_context' WHERE id=?",(task_id,))
                                guided_context=True
                        if photo_file_id:
                            service.store.attach_telegram_photo(task_id,photo_file_id,db=db)
                            service.store.mark_telegram_photo_attached(task_id,db=db)
                        # #581: the owner's own message is the reaction target and reply anchor.
                        # #172: the message it replies to, if any, binds the owner's answer to what it showed.
                        service.telegram_turns.record_source(task_id,sender,message.get('message_id'),db=db,
                                                             reply_to=replied_to)
                        service.context_observations.note_text_source(db,task_id,message,generation)
                        self.note_forwarding(db,task_id,message)
                else:
                    task_id=None
                if authorized and not paired:
                    # #626: a location or an edit is recorded (or refused) in
                    # this same transaction as the cursor; it never becomes
                    # a Work, a model call or a reply - except (#774) a
                    # location answering a pending request, which continues
                    # the asking Work once.
                    answered=[]
                    service.context_observations.ingest_telegram(db,update,generation,sender,answered)
                    for answer in answered:
                        continued=service.continue_located_work(db,answer,message,generation,sender)
                        if continued is False:
                            unqueued.append(answer['job_id'])
                        elif continued:
                            located_chat=sender
                cfg['cursor']=update_id+1
                db.execute('INSERT INTO config VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('telegram',json.dumps(cfg)))
            for job_id in unqueued:
                # #774 review: told once per asking Work, after the commit; the worker sends it.
                job=service.store.job(job_id)
                if job:service.queue_notification(job,'location_not_continued')
            if paired:
                # #1344: the /start reply (Still's welcome) is the connection proof; no automatic search.
                service.store.put('telegram_status',{'state':'connected','message':msg('service.your_account_is_connected_still_sent')})
            if authorized and service.is_natural_language(text) and task_id:
                if guided_context:
                    service.offer_telegram_context_choices(task_id,sender,generation)
                # An ordinary request gets no card: short Work answers in one
                # bubble; queued Work shows only the 👀 on the owner's message
                # and running Work gets native typing/draft presence
                # (`acknowledge_long_work`, #510/#581/#958).
            if authorized and task_id and not paired and not guided_context and not has_photo \
                    and service.is_natural_language(text):
                steer_if_owner_typed(service,task_id,text)
        if located_chat is not None:
            service.withdraw_location_keyboard(located_chat)

    @staticmethod
    def forwarding_origin(message):
        """Native Bot API provenance, including legacy forward fields; never inferred from text."""
        return {key: message[key] for key in ('forward_origin', 'forward_from', 'forward_from_chat',
                'forward_sender_name', 'forward_date', 'forward_from_message_id') if key in message}

    def note_forwarding(self, db, work_id, message):
        origin = self.forwarding_origin(message)
        if not origin:
            return
        # A forwarded album member cannot lend owner authority to the album.
        db.execute('UPDATE jobs SET owner_typed=NULL,owner_words=NULL WHERE id=?', (work_id,))
        from .direct_message_surface import redact_provenance_values
        origin = redact_provenance_values(origin, self.service._redact_provenance)
        self.service.store.merge_turn_provenance(work_id, {'telegram_forwarding': {
            str(message.get('message_id')): origin}},
            combine=lambda old, new: {**old, **new, 'telegram_forwarding': {
                **old.get('telegram_forwarding', {}), **new['telegram_forwarding']}}, db=db)

    def ingest_reaction(self, reaction, generation):
        """The owner's emoji on an assistant message (#996): an observation, judged by the Judgment AI.

        #172: on a message that showed an item still waiting for the owner (a
        calendar preview, an approval prompt, a settings or memory or
        preparation proposal, a saved-memory notice), the reaction is the
        owner's act on it, read by the one owner-act judgment over the item(s)
        shown on that message; only a judged plain approve or decline settles
        one, through its own path. A reaction on an answer goes to self-review
        when it settles no item. No emoji is mapped to a
        meaning in code.  Returns what it was applied to.
        """
        service=self.service
        cfg=service.store.config('telegram',{})
        chat=reaction.get('chat') if isinstance(reaction.get('chat'),dict) else {}
        user=(reaction.get('user') or {}).get('id') if isinstance(reaction.get('user'),dict) else None
        message_id=reaction.get('message_id')
        if not (cfg.get('enabled') and cfg.get('generation')==generation and chat.get('type')=='private'
                and isinstance(user,int) and user==cfg.get('user_id') and chat.get('id')==user and isinstance(message_id,int)):
            return None
        emoji=[item.get('emoji') for item in reaction.get('new_reaction') or ()
               if isinstance(item,dict) and isinstance(item.get('emoji'),str)][:3]
        if not emoji:return None
        with service.store.db() as db:
            turn=db.execute('SELECT job_id FROM telegram_turns WHERE chat_id=? AND reply_message_id=? ORDER BY created DESC LIMIT 1',
                            (user,message_id)).fetchone()
        target=turn['job_id'] if turn else None
        if target:
            with service.store.db() as db:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (target,REACTION_EVENT,'observed',
                            json.dumps({'emoji':emoji,'on':'answer'},ensure_ascii=False),time.time()))
            LOG.info('owner reaction work=%s on=answer',target)
        # #172: a reaction on a message that showed an open item is the owner's act on that item,
        # judged off the poll thread; nothing is settled unless the judgment names it.
        def review_answer():
            # #998: the idle tick reviews the answer under the shared cap and pause.
            try:om.enqueue_self_review(service.store,target,om.REVIEW_REACTION,'owner reaction on the answer: '+' '.join(emoji))
            except ValueError as exc:LOG.info('reaction self-review not queued (%s)',type(exc).__name__)

        if service.owner_acts.bound_to(self,user,generation,message_id):
            def judge_reaction():
                if not service.owner_acts.answer_reaction(self,user,generation,message_id,emoji) and target:
                    review_answer()
            service.steer_spawn(judge_reaction)
            return 'owner_act'
        if not target:return None
        review_answer()
        return 'answer'

    def receive_telegram(self, now=None):
        """One receive poll; report a failure, except a transport failure still inside its grace (#65).

        A connection reset that the next poll recovers from is not a receiving failure: the
        owner's log and Telegram status stay quiet. A refusal (409, 401, other 4xx) is told at once.
        """
        service=self.service
        now=time.monotonic() if now is None else now
        # #208: an enabled bot stands down while work mode is on: no poll, and Settings says why.
        if work_mode.active(service.store):
            paused={'state':'paused','message':msg('work_mode.refused.telegram')}
            if service.store.config('telegram_status')!=paused:service.store.put('telegram_status',paused)
            return
        try:
            service.poll_telegram()
            service.mark_telegram_connected()
        except (ProviderError,ValueError) as exc:
            if transient_failure(exc):
                if service._receiving_unsteady_since is None:service._receiving_unsteady_since=now
                if now-service._receiving_unsteady_since<TELEGRAM_RECEIVE_GRACE_SECONDS:return
            service.store.put('telegram_status',{'state':'error','message':msg('service.check_the_telegram_connection_receiving_will')})
            service._receiving_failure=service._log_receiving_failure(exc,service._receiving_failure)
            return
        service._receiving_unsteady_since=None
        if service._receiving_failure:LOG.info('telegram: receiving again')
        service._receiving_failure=None

    def _log_unpaired_message(self):
        """#1543: say, at most every ten minutes, that an unpaired chat was ignored."""
        service=self.service
        now=time.time()
        if now-getattr(service,'_unpaired_logged_at',0)<600:return
        service._unpaired_logged_at=now
        LOG.info('telegram: a message from a chat that is not paired with this Still was ignored; '
                 'open the pairing link from setup on this computer and press Start')

    def poll_telegram(self):
        service=self.service
        with service.lock:
            cfg=service.store.config('telegram',{})
            token=service.store.secret('telegram_token')
        if not cfg.get('enabled') or not token:
            # With no active update stream this is the explicit release path;
            # a failed enabled poll below must keep the marker until a later
            # successful poll confirms the album's quiet window.
            service.settle_expired_telegram_photo_albums()
            return
        updates=service.telegram.get_updates(cfg.get('cursor',0), timeout=1)
        for update in sorted(updates,key=lambda u:u.get('update_id',0)):
            # #208 review: work mode switched on while this poll was in flight: nothing more is
            # ingested and the cursor stays, so Telegram keeps these for after work mode.
            if work_mode.active(service.store):return
            control=None
            if isinstance(update.get('callback_query'),dict):
                control=lambda:service.ingest_callback(update['callback_query'],cfg['generation'])
            elif isinstance(update.get('stopped_message_generation'),dict):
                # #581: the owner pressed Stop on a draft.
                control=lambda:service.ingest_stop(update['stopped_message_generation'],cfg['generation'])
            elif isinstance(update.get('message_reaction'),dict):
                # #996: the owner's emoji on an assistant message.
                control=lambda:service.ingest_reaction(update['message_reaction'],cfg['generation'])
            if control:
                control()
                # Callback updates must advance the durable cursor too, or
                # Telegram will resend them after every restart.
                with service.lock:
                    current=service.store.config('telegram',{})
                    if current.get('generation')==cfg['generation'] and isinstance(update.get('update_id'),int) and update['update_id']>=current.get('cursor',0):
                        current['cursor']=update['update_id']+1
                        service.store.put('telegram',current)
            else:service.ingest_update(update,cfg['generation'])
        service.settle_expired_telegram_photo_albums()

    def _notification_since(self, notification):
        """When the notification's content began: its Work's start, or its own queueing (#208 review)."""
        job=self.service.store.job(notification.get('job_id')) if notification.get('job_id') else None
        times=[value for value in ((job or {}).get('created'),notification.get('created'))
               if isinstance(value,(int,float)) and not isinstance(value,bool)]
        return min(times) if times else None

    def cancel_pending_deliveries(self):
        """#208 review: cancel every queued Telegram reply and notification as work mode goes on.

        Done at the switch, not left to the next delivery tick, so turning work
        mode off again before that tick cannot send them.  Returns the counts.
        """
        service=self.service
        with service.lock,service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            replies=db.execute("UPDATE jobs SET delivery='cancelled' WHERE delivery='pending' AND substr(channel,1,?)=?",
                               (len(self.channel_prefix),self.channel_prefix)).rowcount
            notices=service.store.telegram.cancel_pending_notifications(db,self.name)
        return replies,notices

    def settle_expired_telegram_photo_albums(self, now=None):
        """Release persisted album Works after their short update-collection window."""
        service=self.service
        cutoff=(time.time() if now is None else now)-TELEGRAM_PHOTO_ALBUM_SETTLE_SECONDS
        service.store.telegram.settle_albums(cutoff)

    def deliver_one(self):
        # Mark before send. A lost response may mean delivered; never auto-resend.
        # #123: a reply that never reached Telegram waits out its backoff before the next try.
        service=self.service
        if time.monotonic()<service._unsent_retry_at:return
        with service.lock:
            cfg=service.store.config('telegram',{})
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                # #213: only this surface's replies; another surface's pending reply is never claimed here.
                # #970: a Work still in its lane sends its reply once its tail finished.
                busy=tuple(service.lane_work_ids())
                row=db.execute("SELECT * FROM jobs WHERE delivery='pending' AND substr(channel,1,?)=? "
                               f"AND id NOT IN ({','.join('?'*len(busy))}) ORDER BY created LIMIT 1",
                               (len(self.channel_prefix),self.channel_prefix,*busy)).fetchone()
                if not row:return
                job=dict(row)
                # #208: in work mode a Telegram reply is not sent (cancelled, never sent later); the Work keeps it.
                # #208 review: nor one whose Work was under way while work mode was on.
                allowed=(cfg.get('enabled') and job['channel']==f"telegram:{cfg.get('generation')}" and job['chat_id']==cfg.get('user_id')
                         and not work_mode.was_on_since(service.store,job.get('created')))
                db.execute('UPDATE jobs SET delivery=? WHERE id=?',('sending' if allowed else 'cancelled',job['id']))
            if not allowed:return
            blocked=service.store.blocked_delivery_reply(job['id'])
            system=service.store.projected_delivery_reply(job['id'],'system')
            # The owner-language cause when one was recorded (#598 X1); the
            # technical ``error`` remains the Task-detail record.
            # #1470: a Work waiting for the owner's approval is not "unconfirmed".  #173 slice C: nor is one
            # whose drafts or proposals wait on Still's own preview, unless something else is left to say.
            # #240: the one typed waiting state (``work_waits_for_owner``) every surface reads.
            waits=service.work_waits_for_owner(job)
            text=blocked or system or service.telegram_result_text(job['response'],
                                                      job.get('owner_cause') or job['error'],job.get('status'),
                                                      verified=job.get('owner_verified'),note=job.get('owner_note'),
                                                      waiting=service.wait_explains_outcome(job,waits))
            # #659: a prepared answer arrives without an owner turn; say what it is for.
            text=service.preparation_reply_prefix(job)+text
            try:route_options=service.usage_limit_route_options(job)
            except Exception as exc:
                LOG.debug('usage-limit route recovery unavailable kind=%s',type(exc).__name__)
                route_options=[]
            provenance=service.store.turn_provenance(job['id']) or {}
            if (not blocked and provenance.get('failure_class')=='usage-limit' and not route_options):
                text+='\n' + msg('telegram_surface.other_ai')
            # #818: whether this Work left pending memory candidates; its one ask
            # follows the reply (#836: the ask is the ask, no line is appended).
            try:memory_pending=not blocked and bool(service.pending_memory_candidates(job['id'])[0])
            except Exception as exc:
                LOG.warning('memory candidate read failed work=%s kind=%s',job['id'],type(exc).__name__)
                memory_pending=False
            # #581: one durable reply, valid Telegram HTML (no leaked `**`),
            # anchored to the owner turn only when that clarifies it, with
            # bounded recovery controls only when the turn did not succeed.
            # Presentation choices are computed before the send; none of them
            # can turn a delivered reply into a second send.
            try:
                anchor=service.reply_anchor(job)
                controls=service.reply_controls(job,bool(blocked))
            except Exception as exc:  # presentation must never block the reply
                LOG.debug('telegram reply presentation failed: %s',type(exc).__name__)
                anchor,controls=None,()
            markup=reply_controls_markup(job['id'],controls,route_options=route_options)
            # #992: a reply without inline controls takes away a location keyboard whose request ended.
            # #1582: consume this Work's offer even when inline controls win.
            removal=None
            try:offer=service.location_offer_markup(job)
            except Exception as exc:
                LOG.info('location offer skipped work=%s kind=%s',job['id'],type(exc).__name__)
                offer=None
            if markup:offer=None
            if not markup:
                if offer:removal=offer
                else:
                    try:removal=service.location_keyboard_removal(job['chat_id'])
                    except Exception:removal=None
            message_id=None
            try:
                try:
                    result=service.telegram.send_message(job['chat_id'],render_telegram_html(text),markup or removal,
                                                      parse_mode='HTML',reply_to=anchor)
                except TelegramRejected as exc:
                    # Telegram answered that it could not parse the entities:
                    # a definite non-delivery, so one plain-text send cannot
                    # duplicate anything.  Every other failure stays unknown.
                    if not exc.entity_parse_error:raise
                    result=service.telegram.send_message(job['chat_id'],text,markup or removal,reply_to=anchor)
                message_id=result.get('message_id') if isinstance(result,dict) else None
                status='sent'
                service._unsent_backoff=0
                if offer:service.store.put(service.LOCATION_KEYBOARD_KEY,{'chat_id':job['chat_id']})
                elif removal:service.store.put(service.LOCATION_KEYBOARD_KEY,{})
            except TelegramNotSent:
                # #123: nothing reached Telegram, so the reply stays queued and is sent once it is
                # reachable; what follows a settled send (notices, outcome) waits for that send.
                if offer:service.restore_location_offer(job,offer)
                with service.store.db() as db:
                    db.execute("UPDATE jobs SET delivery='pending' WHERE id=? AND delivery='sending'",(job['id'],))
                service._unsent_backoff=min(TELEGRAM_UNSENT_BACKOFF_MAX,max(TELEGRAM_UNSENT_BACKOFF_FIRST,service._unsent_backoff*2))
                service._unsent_retry_at=time.monotonic()+service._unsent_backoff
                LOG.warning('telegram delivery waiting work=%s retry_in=%ss',job['id'],service._unsent_backoff)
                return
            except work_mode.WorkModeRefused:
                # #208 review: refused before hand-off, so definitely not delivered (never sent later).
                status='cancelled'
            except ProviderError as exc:
                status='unknown'
                LOG.warning('telegram delivery unknown work=%s kind=%s status=%s',job['id'],type(exc).__name__,exc.status)
            try:
                with service.store.db() as db:
                    db.execute('UPDATE jobs SET delivery=? WHERE id=?',(status,job['id']))
                    # The sent receipt and reaction/control anchor commit together.
                    if isinstance(message_id,int):
                        service.telegram_turns.record_reply(job['id'],job['chat_id'],message_id,db=db)
                    # #1913: terms this reply offered are confirmable from now, and only if it carried them whole.
                    service.preparations_service.terms_service.mark_delivered(
                        job,text if status=='sent' else None,time.time(),db)
            except Exception as exc:
                # Telegram may already have accepted the reply. Never replay it
                # if local persistence failed; a process death is covered by recovery.
                status='unknown'
                LOG.warning('telegram receipt commit failed work=%s kind=%s',job['id'],type(exc).__name__)
                try:
                    with service.store.db() as db:
                        db.execute("UPDATE jobs SET delivery='unknown' WHERE id=? AND delivery='sending'",(job['id'],))
                except Exception as fallback_exc:
                    LOG.warning('telegram uncertain receipt not saved work=%s kind=%s',job['id'],type(fallback_exc).__name__)
                # Continue through outcome presentation and presence cleanup;
                # a remaining sending row is made unknown by restart recovery.
            # #818/#836: after a reply confirmed sent (never 'unknown'), the Work's
            # one ask about its pending memory proposals.
            try:
                if memory_pending and status=='sent':service.queue_memory_candidates(job)
            except Exception as exc:
                LOG.warning('memory candidate offer failed work=%s kind=%s',job['id'],type(exc).__name__)
        # #835/#858: delivery is durable before the truth-gated outcome
        # presentation. This optional remote Judgment call runs outside the
        # service lock, so it cannot stall polling, Stop updates or work.
        service._present_outcome(job,delivered=status=='sent',blocked=bool(blocked),awaiting_owner=memory_pending)
        service.presence.pop(job['id'],None)
