"""Work presence: acknowledgements, reactions, progress drafts and reply controls, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import time

from .quickstart_service import (CLEAR_REACTION, CLOSING_CANDIDATES, CONTROL_RETRY, DONE_REACTIONS, LOG,
                                 NO_STEP_LINE, PRESENCE_REACT, PRESENCE_TYPING, RECEIVED_CANDIDATES,
                                 RECEIVED_REACTION, WAIT_CHAT_ACTION, WAIT_DRAFT, WROTE_REACTION, WaitState, ai_text,
                                 copy_read_checkpoint_context, draft_frame, draft_step, masked_step, outcome_reaction,
                                 progress_step, ws)


class WorkPresence:
    """Owner-facing presence of running Work over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def acknowledge_long_work(self, now=None):
        """Acknowledge Work the owner is waiting on, with the smallest native surface.

        Short Work answers in a single bubble. Running Work and queued owner
        Work get the surface's standard waiting state (`present_waiting_work`,
        #581, #970 D6), never a processing card. The owner
        withdraws a queued Work in words (`cancel_focused_work`) or with
        Telegram's native Stop (`ingest_stop`).  Runs on its own thread, so
        a blocking model call cannot suppress it.  Returns the ids of queued
        Work that got its 👀 on this call.

        #212: per paired conversation surface; what is shown follows the
        surface's declared capabilities (``conversation_surface``).
        """
        service=self.service
        paired=[(surface,surface.pairing()) for surface in service.surfaces]
        paired=[(surface,pairing) for surface,pairing in paired if pairing is not None]
        if not paired:return []
        acknowledged=[]
        for surface,pairing in paired:
            with service.store.db() as db:
                rows=db.execute("SELECT id,message FROM jobs WHERE channel=? AND chat_id=? AND status='queued' ORDER BY created",
                                (pairing.channel,pairing.owner)).fetchall()
            for row in rows:
                if not service.is_natural_language(row['message']):continue
                # Under the lock terminal delivery holds while sending, so the
                # reaction can never land after a concurrent worker's answer.
                with service.lock:
                    job=service.store.job(row['id'])
                    if not job or job['status']!='queued' or not surface.owns(job):continue
                    state=service.presence.setdefault(job['id'],WaitState())
                    if service._react_received(job,state):
                        acknowledged.append(job['id'])
        service.present_waiting_work(now=now)
        return acknowledged

    def surface_of(self, job):
        """The conversation surface whose current paired conversation ``job`` came from, or None."""
        service=self.service
        return next((surface for surface in service.surfaces if surface.owns(job)),None)

    def _presence_anchor(self, job):
        """``(surface, message)``: the surface holding the owner's message this Work answers, or ``(None, None)``."""
        service=self.service
        for surface in service.surfaces:
            source=surface.source_message(job['id'])
            if source is not None:return surface,source
        return None,None

    def _surface_work(self, job):
        """Whether ``job`` came from a conversation surface's current paired conversation (#213: any surface)."""
        service=self.service
        return service.surface_of(job) is not None

    def _presence_call(self, surface, action, *args):
        """One best-effort presence call through ``surface`` (``conversation_surface.PRESENCE_*``); True when shown."""
        service=self.service
        return surface.present(action,*args)[0]

    def present_turn(self, job):
        """React to the owner's message when its Work starts (#835, #858).

        Every natural-language owner turn gets 👀 at once, with nothing read
        from its words.  Then, once per run and off the worker thread (#969:
        the Work never waits for it), the owner's Judgment AI chooses the
        emoji that fits the message (`ConversationJudgments.turn_reaction`,
        `RECEIVED_CANDIDATES`) and it replaces the 👀; an unavailable or
        unconfident judgment keeps 👀.  At delivery, the outcome truth gate
        decides whether a closing judgment is allowed; other terminal
        outcomes clear the reaction, and parked work keeps it.
        `present_waiting_work` usually shows the 👀 first, as soon as the
        Work runs; this call is idempotent with that.
        """
        service=self.service
        surface=service.surface_of(job)
        if surface is None or not surface.capabilities.reactions or not service.is_natural_language(job.get('message')):return
        state=service.presence.setdefault(job['id'],WaitState())
        service._react_received(job,state)
        if state.reaction is None or state.reaction_asked:return
        state.reaction_asked=True
        service._spawn_turn_reaction(job,state)

    def _spawn_turn_reaction(self, job, state):
        """Judge the chosen start emoji off the worker, so the Work never waits for it (#969).

        The judgment is linked to this Work on its own thread (#826 audit);
        `_react_chosen` keeps every guard, so a late choice is dropped once
        the Work has ended or shown a progress stage.  A seam that cannot
        start a thread judges in line, as before.
        """
        service=self.service
        work_id=job['id']
        budget=service.inherited_work_budget(work_id,presentation=True)

        def judge_and_apply():
            with service.work_decision_scope(work_id,budget):
                try:service._react_chosen(job,state)
                except Exception as exc:  # presentation only
                    LOG.info('telegram turn reaction skipped: %s',type(exc).__name__)

        context=copy_read_checkpoint_context()
        target=lambda:context.run(judge_and_apply)
        try:service.turn_reaction_spawn(target)
        except Exception as exc:
            LOG.info('telegram turn reaction dispatch runs in line: %s',type(exc).__name__)
            target()

    def _react_chosen(self, job, state):
        """Replace the 👀 by the Judgment AI's choice for this message (#858, #969).

        The judgment runs on its own thread, outside the lock (it may take a
        model round trip); the send is under `self.lock` and only while the
        Work is still running with its presence state, so it can never
        follow the outcome reaction of a Work that finished meanwhile.
        Best-effort like every presence call.
        """
        service=self.service
        try:
            emoji=service.decision_judge.turn_reaction(job.get('message'),RECEIVED_CANDIDATES)
        except Exception as exc:  # presentation only
            LOG.info('telegram turn reaction judgment skipped: %s',type(exc).__name__)
            return
        if not emoji or emoji==state.reaction or emoji not in RECEIVED_CANDIDATES:return
        with service.lock:
            current=service.store.job(job['id'])
            if not current or current['status']!='running' or service.presence.get(job['id']) is not state:return
            surface,source=service._presence_anchor(job)
            if surface is None or not surface.capabilities.reactions:return
            with service.store.db() as db:
                service.store.require_read_checkpoint_writer(db)
            if service._presence_call(surface,PRESENCE_REACT,job['chat_id'],source,emoji):
                state.reaction=emoji

    def _react_received(self, job, state):
        """Set 👀 once per Work run; True when a surface call was made.

        A resumed Work (it already answered once, for example with parked
        connection guidance) keeps the 👀 it still has.  A surface without
        reactions shows none (#212).
        """
        service=self.service
        if state.reacted:return False
        state.reacted=True
        if service._answered_before(job['id']):return False
        surface,source=service._presence_anchor(job)
        if surface is None or not surface.capabilities.reactions:return False
        if service._presence_call(surface,PRESENCE_REACT,job['chat_id'],source,RECEIVED_REACTION):
            state.reaction=RECEIVED_REACTION
        return True

    def _clear_queued_presence(self, job):
        """A queued Work was cancelled: take its 👀 off the owner's message and forget its state (#958).

        Queued Work has no delivery turn, so the outcome path that clears the
        reaction for a cancelled Work (`_present_outcome`) never runs for it.
        Best-effort like every presence call; the cancellation is already
        durable.
        """
        service=self.service
        if not job:return
        state=service.presence.pop(job['id'],None)
        if state is None or state.reaction is None:return
        surface,source=service._presence_anchor(job)
        if surface is not None and surface.capabilities.reactions:
            service._presence_call(surface,PRESENCE_REACT,job['chat_id'],source,CLEAR_REACTION)

    def _present_outcome(self, job, *, delivered, blocked, awaiting_owner=False):
        """Replace 👀 by the outcome reaction, after the answer was sent (#835).

        Called by `deliver_one` under `self.lock` once the Work's outcome is
        decided and its one reply was sent (or its delivery became unknown).
        The deterministic truth gate (`outcome_reaction`) allows the Judgment AI
        to choose a closing emoji only for `succeeded` with a delivered,
        non-blocked reply and nothing left for the owner to approve
        (``awaiting_owner``: pending memory candidates; a pending approval
        prompt; a draft awaiting approval in the events). Otherwise the
        reaction is removed. A non-terminal (parked) Work keeps its reaction.
        The closing decision is attributed to this Work for the #826
        information-use audit.
        Best-effort like every presence call: a failure here never changes
        Work or its delivery.
        """
        service=self.service
        try:
            if not service.is_natural_language(job.get('message')):return
            surface,source=service._presence_anchor(job)
            if surface is None or not surface.capabilities.reactions:return
            awaiting_owner=awaiting_owner or any(
                row['kind'] in service.APPROVAL_NOTIFICATIONS and row['state'] in ('queued','sent')
                for row in service.store.task_notifications(job['id']))
            emoji=outcome_reaction(job.get('status'),service.store.task_events(job['id']),delivered=delivered,
                                   blocked=blocked,awaiting_owner=awaiting_owner)
            state=service.presence.get(job['id'])
            if emoji in DONE_REACTIONS:
                # #858: only when the truth rule already allows a closing emoji,
                # the Judgment AI chooses which; unavailable keeps 👌 / ✍.
                # #826: delivery happens outside run_one's Work context, so
                # attribute this decision audit row to the source Work here.
                with service.work_decision_scope(job['id'],service.inherited_work_budget(job['id'],presentation=True)):
                    try:
                        chosen=service.decision_judge.closing_reaction(job.get('message'),CLOSING_CANDIDATES,
                                                                  wrote=emoji==WROTE_REACTION)
                    except Exception as exc:
                        # A failed optional judgment keeps the truth-gated,
                        # deterministic completion reaction.
                        LOG.info('telegram closing reaction judgment skipped: %s',type(exc).__name__)
                        chosen=None
                if chosen in CLOSING_CANDIDATES:emoji=chosen
            if state is not None and emoji==state.reaction:
                emoji=None
        except Exception as exc:  # presentation only
            LOG.info('telegram presence outcome reaction skipped: %s',type(exc).__name__)
            return
        if emoji is not None:
            if service._presence_call(surface,PRESENCE_REACT,job['chat_id'],source,emoji) and state is not None:
                state.reaction=emoji

    def present_waiting_work(self, now=None):
        """Show 👀, `typing…` and a Stop-able draft; /dev adds the worker (#477).

        #212: each part only where the surface declares it (``reactions``,
        ``typing``, ``live_drafts``, ``wait_status``); a one-line status uses
        the same lock and observed step redaction, independently of drafts. Without drafts the wait shows `typing…`.

        The surface is chosen from elapsed time only (`PresenceTiming`); no
        sleep is ever added.  `typing…` is refreshed every
        `chat_action_refresh` for as long as the Work runs, a draft shown or
        not (#835).  The draft advances its dots every `dots_refresh`.  The
        re-check and the send happen under `self.lock`, the lock terminal
        delivery holds while sending, so a stale `typing…` or draft can never
        follow the final answer.  That is deliberate: releasing the lock for
        the call would let a draft land after the answer and show the dots for
        up to 30 s.  The cost is bounded by TELEGRAM_PRESENCE_TIMEOUT (4 s)
        per call, and at most one presence call is made per Work per tick: a
        due draft edit first, a due `typing…` on the next tick (a tick is
        0.25 s, a draft edit at most one per 1.5 s).

        No explicit draft clear is needed: per the Bot API `sendMessageDraft`
        docs the draft disappears when the bot sends a message (and after a
        short time), and the final answer is that message.
        """
        service=self.service
        now=time.time() if now is None else now
        shown=[]
        timing=service.presence_timing
        for conversation in service.surfaces:
            pairing=conversation.pairing()
            if pairing is None:continue
            capabilities=conversation.capabilities
            with service.store.db() as db:
                rows=db.execute("SELECT id,message FROM jobs WHERE channel=? AND chat_id=? "
                                "AND (status='running' OR (status='queued' AND owner_typed=1)) ORDER BY created",
                                (pairing.channel,pairing.owner)).fetchall()
            for row in rows:
                if not service.is_natural_language(row['message']):continue
                with service.lock:
                    job=service.store.job(row['id'])
                    if not job or not ws.is_active(job['status']) or not conversation.owns(job):continue
                    state=service.presence.setdefault(job['id'],WaitState())
                    if state.stopped:continue
                    # #835: 👀 as soon as the Work runs, before its first decision.
                    if service._react_received(job,state):continue
                with service.lock:
                    job=service.store.job(row['id'])
                    if not job or not ws.is_active(job['status']) or not conversation.owns(job):continue
                    state=service.presence.get(job['id'])
                    if state is None or state.stopped:continue
                    if capabilities.wait_status:
                        # #477: no words of Still's own; '' is the surface's standard loading state.
                        if conversation.show_wait_status(job,state,service._draft_step_text(job,state),now):
                            shown.append((job['id'],'wait_status'))
                        continue
                    surface=timing.wait_surface(now-job['created'],
                                                draft_available=capabilities.live_drafts and not state.draft_failed)
                    if surface not in (WAIT_CHAT_ACTION,WAIT_DRAFT):continue
                    if surface==WAIT_DRAFT:
                        # #477: approval waits suppress the draft; /dev gates the worker line.
                        line=service._draft_step_text(job,state)
                        if line is None:
                            continue  # a payment/approval step: the approval prompt is the only surface
                        if state.draft_at is None or now-state.draft_at>=timing.dots_refresh:
                            text=draft_frame(line,state.dots_frame)
                            # #978: the same text again only to outlive the draft preview; a re-send
                            # restarts the client's reveal of the text.  #518: a message the Work sent
                            # ended the draft; it comes back at once, below that message.
                            said=service.store.interim_count(job['id'])
                            if text!=state.draft_text or now-state.draft_at>=timing.draft_keepalive or said!=state.said:
                                state.said=said
                                if conversation.show_draft(job,state,text):
                                    state.draft_at=now
                                    state.draft_text=None if state.rich_draft_retry else text
                                    state.dots_frame+=1
                                    state.shown.add(WAIT_DRAFT)
                                    shown.append((job['id'],WAIT_DRAFT))
                                    continue
                                # Unsupported/rejected draft: fall back to typing for this Work.
                                state.draft_failed=True
                    if not capabilities.typing:continue
                    if state.chat_action_at is None or now-state.chat_action_at>=timing.chat_action_refresh:
                        state.chat_action_at=now
                        if service._presence_call(conversation,PRESENCE_TYPING,job['chat_id']):
                            state.shown.add(WAIT_CHAT_ACTION)
                            shown.append((job['id'],WAIT_CHAT_ACTION))
        return shown

    def _draft_step_text(self, job, state):
        """The launched worker in /dev mode, otherwise the first plan's wait line if present.

        None during approval/payment waits: the prompt is the only surface.
        Worker Evidence is recorded independently of this presentation gate.
        """
        service=self.service
        if any(row['kind'] in service.APPROVAL_NOTIFICATIONS and row['state'] in ('queued','sent')
               for row in service.store.task_notifications(job['id'])):
            return None
        _text,approval=draft_step(service.store.task_events(job['id']),service.live_steps.get(job['id']))
        if approval:return None
        if not service.developer_mode():
            line=service.live_acknowledgements.get(job['id'])
            return ai_text(line) if line else NO_STEP_LINE
        # #458/#477: with /dev on, the bubble names the launched worker, never a per-tool step.
        line=service.live_workers.get(job['id']) or NO_STEP_LINE
        # #460: the worker's sub-agents at work, by the description it gave them.
        agents=list((service.live_agents.get(job['id']) or {}).values())
        return f"{line} › {', '.join(agents[:2])}" if line and agents else line

    def _observe_cli_step(self, job_id, step):
        """Keep the CLI's own streamed step for Work status (#445); presentation only.

        The query is redacted exactly as the durable event later records it
        (`record_cli_native_searches`) and bounded like any step target.  A
        completion closes only the step it names.
        """
        service=self.service
        if not isinstance(step,dict):return
        if step.get('state') in ('agent_running','agent_done'):
            service._observe_sub_agent(job_id,step)
            return
        if step.get('state')=='running':
            # #819: redacted once, by ``progress_step`` (which also bounds it).
            query=str(step.get('query') or '')[:2000]
            service.live_steps[job_id]={'at':time.time(),'running':True,'id':step.get('id'),
                                     'step':progress_step('web_search',{'query':query} if query.strip() else {},None,service._redact_provenance)}
        else:
            live=service.live_steps.get(job_id)
            if live and live.get('running') and live.get('id')==step.get('id'):
                service.live_steps[job_id]={**live,'at':time.time(),'running':False}

    def _observe_sub_agent(self, job_id, step):
        """The worker's sub-agents running now, by the description it gave each (#460); presentation only.

        Redacted like any Work text; a description that would keep a masking mark is not shown.
        """
        service=self.service
        agents=service.live_agents.setdefault(job_id,{})
        if step.get('state')=='agent_done':
            agents.pop(step.get('id'),None)
            return
        try:text=' '.join(service.scrub_work_text(job_id,str(step.get('description') or '')).split())
        except Exception:return  # never show a line that could not be redacted
        if text and not masked_step(text):agents[step.get('id')]=text[:60]

    def reply_anchor(self, job):
        """The owner message to anchor this reply to, when it clarifies anything.

        A reply that directly follows its request needs no quote.  It is
        anchored when the turn did not simply succeed (failure/recovery),
        when a card or draft sat in between, or when the owner has already
        sent a newer message.
        """
        service=self.service
        source=service.telegram_turns.source(job['id'])
        if not isinstance(source,int):return None
        state=service.presence.get(job['id'])
        retried_from_control=str(job.get('request_key') or '').startswith('tgr:')
        if (job.get('status')!='succeeded' or retried_from_control or service.store.task_card(job['id'])
                or (state and WAIT_DRAFT in state.shown)):
            return source
        with service.store.db() as db:
            newer=db.execute('SELECT 1 FROM jobs WHERE channel=? AND chat_id=? AND created>? AND id!=? LIMIT 1',
                             (job['channel'],job['chat_id'],job['created'],job['id'])).fetchone()
        return source if newer else None

    def reply_controls(self, job, blocked):
        """Bounded recovery controls for a reply that did not simply succeed."""
        service=self.service
        status=job.get('status')
        # Owner direction 2026-09-30: no 상세 button.  It read an in-memory turn
        # record, so after a restart it did nothing; the reply itself says what happened.
        if ws.ended_abnormally(status,service.unresumed_owner_wait(job.get('id'))) and not blocked:
            allowed,_reason=service.safe_retry(job)
            return (CONTROL_RETRY,) if allowed else ()
        # Never a retry for an unknown effect: the owner checks first.
        return ()
