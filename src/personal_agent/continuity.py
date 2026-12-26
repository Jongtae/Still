"""Follow-up continuity, safe retries and failure reports, and plan previews, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import json
import time

from .quickstart_service import (ALREADY_RETRIED_REFUSAL, EFFECT_RETRY_REFUSAL, ENGINE_UNMEDIATED,
                                 FAILED_NEXT_RETRY, FAILED_NEXT_REVIEW, FAILED_NEXT_SETUP, FOLLOWUP_CANCEL,
                                 FOLLOWUP_CORRECTION, FOLLOWUP_RECENT_WORKS, FOLLOWUP_REFERENCE, FOLLOWUP_RETRY,
                                 JUDGMENT_UNAVAILABLE, JUDGMENT_YES, LOG, ORCHESTRATION_EVENT, OWNER_CONVERSATION, OWNER_LOCAL_ACTIONS,
                                 PREVIEW_PROJECTION, RETRY_EFFECT_NOTE_HEAD, RETRY_EFFECT_NOTE_TAIL,
                                 RETRY_REFUSED_RAN_CURRENT, UNKNOWN_EFFECT_RETRY_REFUSAL, UPDATE_PROJECTION,
                                 ai_text, answerable_work, ConversationFocus, eligible_for_followup_judgment,
                                 LedgerSuperseded, msg, om, owner_cause, prep, preview_text, ProviderError,
                                 report_statement, ToolError, tried_statement, work_source_records,
                                 worker_directed_refusal, ws)
from .entrusted_lines import excerpt
from .agent_runtime import WORK_STOP_KEEP, WORK_STOP_KEY, work_stop_requested


class Continuity:
    """Follow-up, retry and plan-preview operations over one owning service's existing state."""

    def __init__(self, service):
        self.service = service
        #: #2219: message id -> the follow-up judgment already asked beside the steer judgment, with what it read.
        self.asked = {}

    def classify_intent(self, prompt, model_suggestion=None):
        """Decide where one owner utterance goes, before anything is invoked.

        The decision is Still's.  Since PRESENCE-DEC-01 / #417 bounded
        semantic questions are asked of the configured DecisionEngine
        (unsupported capability boundary, parked-request withdrawal, and
        short follow-up relation), and a
        provider's answer can only select among candidates Still declared,
        under Still thresholds; it never mints an intent, argument or
        authority.  ``model_suggestion`` remains the one constrained way a
        free-form model opinion could narrow an ambiguity Still already
        found.  No call site in this service supplies one.

        An owner's answer to an open item is settled before this (``owner_acts``
        in ``_route_work``, #172), so no pending-item state reaches the classifier.
        """
        service=self.service
        return service.intent_classifier.classify(prompt, model_suggestion=model_suggestion,
                                               focus=service.conversation_focus.current())

    def continuity_relation(self, prompt, connector_owner=None, current_work_id=None, *, keep=False):
        """Resolve a short follow-up against the recent Works of this chat, if any (#1087).

        RULES-OUT-01 (#173 slice B): no lexical skip decides whether a message
        is a follow-up; the follow-up judgment reads it with each candidate's
        request and reply, their times and what still waits for the owner
        (``followup_context``).  #1087: the candidates are the last few Works of
        the same chat plus the focused Work, and the judgment chooses the Work
        and the relation together, so a message about a topic two turns back
        in an interleaved chat can link to it (this replaces the #1519
        open-question special case).  Explicit commands keep their own state machines.
        ``keep`` (#2219): the message's own turn uses this answer while the facts it was asked over are the same.
        """
        service=self.service
        if not eligible_for_followup_judgment(prompt):
            return None
        if service.intent_classifier.has_local_candidate(prompt):
            return None
        candidates=service.followup_candidates(current_work_id)
        if not candidates:
            return None
        works,awaiting=service.followup_context(candidates,current_work_id)
        facts=(prompt.strip(),awaiting,[(work['id'],{key:value for key,value in entry.items() if not key.endswith('_at')})
                                        for work,entry in zip(candidates,works)])
        kept,judged=self.asked.pop(current_work_id,(None,None))
        if kept!=facts:judged=service.decision_judge.followup_relation(prompt,works,awaiting_owner=awaiting)
        if keep and judged.outcome!=JUDGMENT_UNAVAILABLE:
            self.asked={**dict(list(self.asked.items())[-20:]),current_work_id:(facts,judged)}
        if judged.outcome!=JUDGMENT_YES or judged.value not in {
            FOLLOWUP_RETRY,FOLLOWUP_REFERENCE,FOLLOWUP_CANCEL,FOLLOWUP_CORRECTION,
        } or not isinstance(judged.work,int) or not 0<=judged.work<len(candidates):
            return None
        previous=candidates[judged.work]
        if judged.value==FOLLOWUP_CANCEL and previous.get('relation_kind')=='steer':
            # #2219: what the owner added to a running Work is part of it, so stopping it means that Work.
            steered=service.store.job(previous['related_job_id'])
            if steered and steered['status']=='running':previous=steered
        return {'relation':judged.value,'previous':previous,'source':judged.source}

    def followup_candidates(self, current_work_id):
        """The Works a short follow-up may continue, most recent first (#1087).

        The last ``FOLLOWUP_RECENT_WORKS`` Works of the current Work's chat made
        within ``ConversationFocus.TTL_SECONDS`` before it, and the focused Work
        when it is not among them.  The current Work is never its own candidate.
        A failure leaves the chat's Works out; the focused Work is still offered.
        """
        service=self.service
        focus=service.conversation_focus.current()
        found={}
        focused=focus.get('work_id')
        if isinstance(focused,str) and focused!=current_work_id:
            work=service.store.job(focused)
            if work:
                found[work['id']]=dict(work,intent=focus.get('intent'))
        current=service.store.job(current_work_id) if isinstance(current_work_id,str) else None
        if current and current.get('channel') and current.get('created') is not None:
            try:
                with service.store.db() as db:
                    rows=db.execute('SELECT id FROM jobs WHERE channel=? AND chat_id IS ? AND id!=? AND created<=? '
                                    'AND created>=? ORDER BY created DESC LIMIT ?',
                                    (current['channel'],current.get('chat_id'),current['id'],current['created'],
                                     float(current['created'])-ConversationFocus.TTL_SECONDS,
                                     FOLLOWUP_RECENT_WORKS)).fetchall()
                for row in rows:
                    if row['id'] not in found:
                        work=service.store.job(row['id'])
                        if work:found[work['id']]=work
            except Exception:
                LOG.info('follow-up candidates unavailable job=%s',current_work_id)
        return sorted(found.values(),key=lambda work:float(work.get('created') or 0),reverse=True)

    def followup_context(self, candidates, current_work_id):
        """What the follow-up judgment reads besides the message (#173 slice B, #1087).

        For each candidate Work: its request and last reply (the judgment bounds
        and redacts both), when each was made, its status, and which candidate it
        was linked to; and the kinds of the items still waiting for the owner in
        this conversation (``owner_acts.open_items``; kinds only, no content).
        Read from stores; a failure leaves a fact out.
        """
        service=self.service
        now=time.time()
        labels={work['id']:f'w{number}' for number,work in enumerate(candidates,1)}
        works=[]
        for work in candidates:
            # #367: a request or reply the owner forgot is not read back to the judgment.
            entry={'request':'' if service.store.work_request_forgotten(work['id']) else work.get('message') or '',
                   'request_at':service._minutes_ago(now,work.get('created')),
                   'status':work.get('status') or '','intent':work.get('intent') or '',
                   'linked_to':labels.get(work.get('related_job_id')),
                   # #1261: a run Still started for a scheduled preparation is not the owner's own request.
                   'started_by':'a scheduled preparation' if prep.preparation_of(work.get('request_key')) else 'owner'}
            try:
                reply=service.store.last_reply(work['id'],with_created=True)
                if reply:
                    entry.update(reply=reply['content'] or '',reply_at=service._minutes_ago(now,reply['created']))
            except Exception:
                LOG.info('follow-up reply unavailable job=%s',work.get('id'))
            works.append(entry)
        awaiting=()
        current=service.store.job(current_work_id) if isinstance(current_work_id,str) else None
        if current:
            try:
                awaiting=tuple(item['kind'] for item in service.owner_acts.open_items(current))
            except Exception:
                LOG.info('open items unavailable job=%s',current_work_id)
        return works,awaiting

    def _work_has_unknown_effect(self, work_id):
        """True when a call of this Work has no definite answer (#618 E1), as the one rule reads it.

        The Work's outcome is ``unknown`` exactly when its continuation is held for ``unknown``
        (``continuation_reasons``): an unresolved dispatch claim, or a call ``record_effect``
        classifies ``unknown``.  A call Still refused before hand-off, one the service did not
        execute and a navigate step Still observed changing nothing are not unknown.
        """
        service=self.service
        return 'unknown' in service.continuation_reasons(work_id,'retry')

    def _already_retried(self, work_id, current_work_id=None):
        """True when another Work already replayed this failed Work.

        One failed Work is retried at most once, whichever path asks (the
        #581 다시 시도 control or a conversational "다시 해줘", #511); a
        refused retry does not count.  A second retry is still possible
        from the retry's own failure, which is a different Work.
        """
        service=self.service
        with service.store.db() as db:
            rows=db.execute("SELECT j.id,e.detail FROM jobs j JOIN tool_events e ON e.job_id=j.id "
                            "WHERE j.related_job_id=? AND j.relation_kind IN ('retry','reference') AND j.id!=? "
                            "AND e.tool='conversation_continuity'",
                            (work_id,current_work_id or '')).fetchall()
        for row in rows:
            try:detail=json.loads(row['detail'])
            except (TypeError,ValueError):continue
            if not isinstance(detail,dict) or detail.get('related_work_id')!=work_id:continue
            # #730 review: a refused retry that ran the owner's current message
            # instead is this Work's retry attempt too (same once-only guard).
            if (detail.get('relation')=='retry' and detail.get('executed')) or detail.get('relation')==RETRY_REFUSED_RAN_CURRENT:
                return True
        return False

    def _refused_retry_parent(self, work_id):
        """The earlier Work id when ``work_id`` ran as a refused retry (``retry-refused-ran-current``), else None."""
        service=self.service
        for event in service.store.task_events(work_id):
            trace=event.get('trace') or {}
            if event.get('tool')=='conversation_continuity' and trace.get('relation')==RETRY_REFUSED_RAN_CURRENT:
                return trace.get('related_work_id')
        return None

    def retry_effect_note(self, previous, head=RETRY_EFFECT_NOTE_HEAD, ignore=()):
        """The factual note for a refused retry whose earlier Work called effect tools (#730 review).

        Lists the effect tools the earlier Work called - names and hosts only,
        never arguments or results - and whether each outcome was observed
        (succeeded or failed) or is unknown, from its recorded tool events.
        None when that Work called none.  Generic: no task, site or category.
        #774: a location continuation passes its own ``head`` and ignores the
        ``ask_location`` call its answer already resolved.
        """
        service=self.service
        calls={}
        events=service.store.task_events(previous['id'])
        changed=service.effect_call_names(events)
        for event in events:
            trace=event.get('trace') if isinstance(event.get('trace'),dict) else {}
            name=trace.get('host_action') or event.get('tool')
            if name in ignore or name in OWNER_LOCAL_ACTIONS:continue
            unknown=service._unknown_effect(trace)
            if name not in changed and not unknown:continue
            key=(str(name),service._event_host(trace))
            state=calls.setdefault(key,set())
            state.add('unknown' if unknown else event.get('status'))
        if not calls:return None
        lines=[]
        for (name,host),states in calls.items():
            outcome=('unknown' if 'unknown' in states or not states&{'succeeded','failed'}
                     else 'observed: succeeded' if 'succeeded' in states else 'observed: failed')
            lines.append(f'- {name}'+(f' (host: {host})' if host else '')+f': outcome {outcome}')
        return '\n'.join([head,*lines,RETRY_EFFECT_NOTE_TAIL])

    def failed_attempt_report(self, job, failure):
        """The owner report of a Work whose last worker attempt failed and nothing followed (#787), or None.

        Built only from this Work's own recorded events, never model prose:
        the failed steps and the worker failure in owner words
        (``owner_cause``), the ledger's sent changes and unconfirmed claims
        (counts, effect classes and hosts only), the steps its workers tried
        and whether each was observed to complete (``tried_statement``), why
        Still handed the request to no other worker (the orchestrator's last recorded
        evaluation text), and a next step (``report_statement``): a typed
        setup/approval need, else what ``safe_retry`` allows.  None when no
        worker attempt was recorded.  Generic: no request, site or category.
        """
        service=self.service
        from .agent_runtime import agency_report, external_effect_events
        events=service.store.task_events(job['id'])
        with service.store.db() as db:
            ran=db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool IN ('subscription_engine','model') LIMIT 1",
                           (job['id'],)).fetchone() is not None
        if not ran:return None
        failures,tried,stopped,setup=[],[],None,False
        for index,event in enumerate(events):
            trace=event.get('trace') if isinstance(event.get('trace'),dict) else {}
            tool,status=event.get('tool'),event.get('status')
            if tool==ORCHESTRATION_EVENT:
                if status=='evaluated' and isinstance(trace.get('text'),str):stopped=trace['text']
                continue
            # Still's own bookkeeping, not a step a worker tried.
            if tool in ('local_authority','conversation_continuity'):continue
            if status=='failed':
                # #769: a refusal meant only for the worker never brings its text; a later success of
                # the same tool means the worker corrected its call, so it is not named at all.
                if worker_directed_refusal(trace):
                    if not any(later.get('tool')==tool and later.get('status')=='succeeded' for later in events[index+1:]):
                        failures.append((tool,''))
                else:failures.append((tool,service._redact_reason(trace.get('error') or trace.get('code')) or ''))
                if trace.get('requires'):setup=True
            if tool!='subscription_engine' and status in ('succeeded','failed'):
                host=service._event_host(trace) or ''
                tried.append((tool,host[:80],status))
        if not any(tool=='subscription_engine' for tool,_reason in failures):
            failures.append(('model',service._redact_reason(failure) or ''))
        allowed,_reason=service.safe_retry({**job,'status':'failed'})
        step=FAILED_NEXT_SETUP if setup else FAILED_NEXT_RETRY if allowed else FAILED_NEXT_REVIEW
        # Keep consequential dispatches out of the capped tried-step list. Only
        # the ledger's effect class, host and count belong in this summary.
        effects={}
        labels={'payment':msg('quickstart_service.failed_effect_payment'),
                'mutate':msg('quickstart_service.failed_effect_mutate')}
        last_effect=0
        for state,records in enumerate(external_effect_events(service.store,job['id'],attributed_to=job['id'])):
            for event_id,evidence in records:
                effect=evidence.get('effect')
                if effect not in labels:continue
                counts=effects.setdefault((effect,evidence.get('host') or ''),[0,0])
                counts[state]+=1
                last_effect=max(last_effect,event_id)
        sent=[]
        for (effect,host),counts in effects.items():
            for state,count in enumerate(counts):
                if count:
                    key='quickstart_service.failed_effect_unconfirmed' if state else 'quickstart_service.failed_effect_sent'
                    sent.append(msg(key,effect=labels[effect],host=f' ({host})' if host else '',count=count))
        # #928: a message the worker sent the owner after the last of those changes is named, by its
        # time only (never its text), so the line does not read as if the owner had been told nothing.
        told=[event for event in events if event.get('tool')=='tell_owner' and event.get('status')=='succeeded'
              and (event['trace'].get('evidence') or {}).get('sent') is True and event['id']>last_effect]
        when=service._owner_local_time(told[-1].get('created'))[-5:] if sent and told else ''
        effect_line=(msg('quickstart_service.failed_effects_told',effects=' · '.join(sent),time=when) if when else
                     msg('quickstart_service.failed_effects',effects=' · '.join(sent)) if sent else None)
        parts=(owner_cause(failures),effect_line,tried_statement(tried),stopped,
               report_statement(agency_report(job.get('message') or '',[],[],[],step)))
        return '\n'.join(part for part in parts if part) or None

    def safe_retry(self, previous, current_work_id=None):
        """Whether replaying this Work's original request is demonstrably safe."""
        service=self.service
        # #618 E2: the one continuation rule decides the effects.  Unknown external effect is the
        # strongest reason to refuse, and the one the owner must act on (check the real result), so
        # it is named before any weaker reason such as the Work's status (#598 I1).
        _ok,blocker=service.may_continue(previous['id'],'retry')
        if blocker in ('unknown','unaccounted'):
            return False,UNKNOWN_EFFECT_RETRY_REFUSAL
        if not ws.ended_abnormally(previous.get('status'),service.unresumed_owner_wait(previous['id'])):
            return False,msg('quickstart_service.retry_not_failed')
        # #730 review: a Work that itself ran as a refused retry is part of a retry
        # chain; its retry attempt was already spent, so it is not retried again.
        if service._already_retried(previous['id'],current_work_id) or service._refused_retry_parent(previous['id']):
            return False,ALREADY_RETRIED_REFUSAL
        if previous.get('delivery')=='unknown':
            return False,msg('quickstart_service.retry_delivery_unknown')
        photo_record=service.store.turn_provenance(previous['id']) or {}
        if (photo_record.get('telegram_photo_attached') or photo_record.get('photo_inputs')
                or photo_record.get('photo_input')):
            return False,msg('quickstart_service.retry_photo')
        if service.store.context_attachment(previous['id']):
            return False,msg('quickstart_service.retry_private_context')
        if previous['id'] in set(service.store.config('file_workspace_document_jobs',[])):
            return False,msg('quickstart_service.retry_private_document')
        if service.store.task_artifacts(previous['id']):
            return False,msg('quickstart_service.retry_saved_result')
        # #594 item 1 (#607): a settings change, or a trusted-local CLI turn
        # that could act outside Still's mediated tools, may have changed
        # state that no tool event records; it is never replayed blindly.
        sources=work_source_records(service.store).get(previous['id'])
        if isinstance(sources,list) and ({'owner-settings',ENGINE_UNMEDIATED}&set(sources)):
            return False,msg('quickstart_service.retry_unmediated_action')
        # AgentPackage tool ids may alias an Still write through trace.host_action; the one rule
        # classifies each call by its host action (``record_effect``), never the public tool id.
        if blocker=='effect':
            return False,EFFECT_RETRY_REFUSAL
        return True,None

    def _settle_procedures(self, work_id, response, reached):
        """#1486: commit what this ended Work proposed, and say so: its function libraries once it ``reached``
        its outcome, its owner skills either way (#2183).

        Act, then tell (#918): the owner reads what was saved under the reply and can have it
        forgotten (``forget_record`` ``procedure:<id>``).  A failure here never fails the Work.
        """
        service=self.service
        from .owner_replay import OwnerReplay, is_replay
        if is_replay(service.store.job(work_id)):
            # #1601: a replay saves nothing; its candidates are its own Work's and expire unsaved.
            return response
        held = []
        try:
            from .procedures import ProcedureLibrary
            replay_on = service.owner_model.replay_on()
            saved = ProcedureLibrary(service.store).settle(work_id, reached, hold_skills=replay_on)
            if replay_on:
                # #1601: with replay on, an owner skill waits for the night's check on earlier requests.
                held = OwnerReplay(service.store).hold_skills(work_id)
        except Exception as exc:
            LOG.warning('procedure settle failed work=%s kind=%s', work_id, type(exc).__name__)
            return response
        # Live 2026-10-14 (owner): no internal connection or function names, and no promise beyond "faster".
        # #1600: an owner skill saved by the same settle is named, so the owner can switch it off or forget it.
        from .owner_skills import saved_line
        from .procedures import SKILL_PREFIX
        lines = [saved_line(row) or msg('procedures.saved', count=len(row['functions'])) for row in saved]
        lines += [msg('owner_skills.held', name=slot[len(SKILL_PREFIX):]) for slot in held]
        return response.rstrip() + '\n\n' + '\n'.join(lines) if lines else response

    def _with_disclosures(self, work_id, response):
        """``response`` followed by the Work's response-truth disclosures (``agent_runtime.work_disclosures``)."""
        service=self.service
        from .agent_runtime import work_disclosures
        try:
            with service.store.db() as db:
                rows=[(row['tool'],row['status'],row['detail']) for row in
                      db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? ORDER BY id',(work_id,))]
        except Exception:
            return response
        lines=[line for line in work_disclosures(rows) if line not in str(response or '')]
        return '\n\n'.join(part for part in (str(response or '').strip(),'\n'.join(lines)) if part) if lines else response

    def canonical_retry_source(self, previous):
        """Return the original Work request behind a retry chain.

        The semantic DecisionEngine decides *that* the latest owner turn is a
        retry. From there, following already-recorded Work relations is a
        deterministic integrity operation, not another semantic judgment.
        Each retry still links to the immediately previous Work for
        attribution, while execution reuses the oldest canonical request so a
        second "retry that" can never replay the first follow-up phrase.
        """
        service=self.service
        current=previous
        seen=set()
        for _ in range(32):
            work_id=current.get('id')
            if not isinstance(work_id,str) or work_id in seen:
                return None
            seen.add(work_id)
            if current.get('relation_kind')!='retry':
                # #367: a request the owner forgot is never replayed by a retry.
                return None if service.store.work_request_forgotten(work_id) else current
            parent_id=current.get('related_job_id')
            if not isinstance(parent_id,str):
                return None
            parent=service.store.job(parent_id)
            if not parent:
                return None
            current=parent
        return None

    def record_continuity(self, job_id, previous_id, relation, *, executed=False, reason=None, source_work_id=None, db=None,
                          link_kind=None):
        """Link this Work to the previous one and record the continuity Evidence.

        ``link_kind`` is the stored Work relation when it differs from the
        recorded ``relation`` (#730: ``retry-refused-ran-current`` is stored
        as a ``reference``, since the new message ran and nothing replayed).
        """
        service=self.service
        detail={'relation':relation,'related_work_id':previous_id,'executed':bool(executed)}
        if source_work_id and source_work_id!=previous_id:
            detail['source_work_id']=source_work_id
        if reason:detail['reason']=reason
        if db is None:
            with service.store.db() as conn:
                conn.execute('BEGIN IMMEDIATE')
                return service.record_continuity(job_id,previous_id,relation,executed=executed,reason=reason,
                                              source_work_id=source_work_id,db=conn,link_kind=link_kind)
        service.store.require_read_checkpoint_writer(db)
        stored=link_kind or relation
        service.store.link_work_relation(job_id,previous_id,stored,db=db)
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (job_id,'conversation_continuity','succeeded',json.dumps(detail,ensure_ascii=False),time.time()))
        # #998: a correction or retry the continuity judgment linked is a typed miss of the earlier Work;
        # one self-review of it joins this transaction (idempotent per Work, under the same pause switch).
        if stored in (FOLLOWUP_CORRECTION,FOLLOWUP_RETRY):
            om.enqueue_self_review(service.store,previous_id,stored,db=db)

    def cancel_focused_work(self, previous, connector_owner):
        """Cancel only the focused Work through an existing safe boundary."""
        service=self.service
        work_id=previous['id']
        if previous.get('status')=='awaiting_connection' and service.issuer_owner_id(previous)==connector_owner:
            orchestrator=service.settings_orchestrator
            with orchestrator._confirming:
                drafts=[row for row in orchestrator._drafts().values() if isinstance(row,dict)
                        and row.get('work_id')==work_id and row.get('continuation')
                        and row.get('owner')==service.settings_owner(previous)]
                if drafts:
                    with service.store.db() as db:
                        service.store.require_read_checkpoint_writer(db)
                        changed=db.execute("UPDATE jobs SET status='cancelled',error=?,delivery='cancelled' "
                                           f"WHERE id=? AND status IN {ws.sql_in(ws.QUEUED_CONNECTION)}",
                                           (msg('quickstart_service.cancelled_followup'),work_id)).rowcount
                    if changed:
                        for row in drafts:
                            if row['state']=='awaiting-confirmation':orchestrator.cancel(row['owner'],row['channel'],row['id'])
                        return True,msg('quickstart_service.cancelled_settings')
        if previous.get('status')=='awaiting_connection' and service.resume_index:
            dropped=service.resume_index.supersede(owner_id=connector_owner,work_id=work_id)
            if dropped:
                cancelled=service.cancel_superseded_work(dropped,notify=False)
                return bool(cancelled),msg('quickstart_service.cancelled_connection')
        if previous.get('status')=='queued':
            with service.store.db() as db:
                service.store.require_read_checkpoint_writer(db)
                changed=db.execute("UPDATE jobs SET status='cancelled',error=?,delivery='cancelled' WHERE id=? AND status='queued'",
                                   (msg('quickstart_service.cancelled_followup'),work_id)).rowcount
            if changed:
                if service.context_observations.cancel_work_requests(work_id):service.store.remove_telegram_photo(work_id)
                service._clear_queued_presence(service.store.job(work_id))
                return True,msg('quickstart_service.cancelled_request')
        if not ws.is_active(previous.get('status')) and service.context_observations.cancel_work_requests(work_id):
            # #774: a finished Work that asked for a location continues only on its
            # answer; cancelling it withdraws the request, so the answer continues nothing.
            service.store.remove_telegram_photo(work_id)
            return True,msg('quickstart_service.cancelled_location')
        return self._stop_owner_work(work_id) or (False,msg('service.the_previous_request_is_already_running'))

    def _stop_owner_work(self, work_id, message=None, *, named=False):
        """#2214: end a Work the owner started that is running, or that waits for an approval; ``(stopped, what the owner is told)``, or None.

        One transaction reads the Work's state and settles it, so a Work that ended meanwhile is left as it ended.  A
        running one gets the durable Stop its next step, its CLI and its finish read; one waiting for an approval is
        cancelled, which voids that request.  Nothing is approved, sent or undone.
        ``message`` (#2219): the owner's queued message in the Work's own chat, answered in the same transaction.  While
        several Works run in that chat, one the steer judgment did not name too (``named``) is not guessed: the owner is
        asked which one, nothing is stopped and ``stopped`` is None.
        """
        service=self.service
        with service.lock:
            waiting,ended=service._browser_request(work_id) or {},self.stopped_text(work_id)
            stopping=msg('continuity.stopping_work')+(ended.removeprefix(msg('continuity.stopped_here')) if message else self.changes_stay(work_id))
            asker=message or service.store.job(service.current_work_id) or {}
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                job=db.execute('SELECT status,owner_typed,delivery,channel,chat_id FROM jobs WHERE id=?',(work_id,)).fetchone()
                running=bool(job) and job['status']=='running'
                # An approval pressed a moment before queued the Work again: the stop is the newer word.
                waits=bool(job) and bool(waiting) and (job['status']=='queued' or ws.is_resumable_continuation(job['status']))
                if not job or job['owner_typed']!=1 or not (running or waits):return None
                here=[] if named or (asker.get('channel'),asker.get('chat_id'))!=(job['channel'],job['chat_id']) else db.execute(
                    "SELECT message FROM jobs WHERE status='running' AND channel=? AND chat_id IS ? AND id!=? ORDER BY created",
                    (job['channel'],job['chat_id'],asker['id'])).fetchall()
                unclear=running and len(here)>1
                if unclear:stopping=msg('continuity.which_to_stop',works='\n'.join('· '+excerpt(row['message'],80) for row in here))
                if message:
                    if not running or not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='queued'",(message['id'],)).fetchone():return None
                    db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id) VALUES (?,?,?,?,?,?)',
                               ('user',message['message'],message['channel'],time.time(),message.get('workspace_id'),message['id']))
                    self.record_continuity(message['id'],work_id,FOLLOWUP_CANCEL,executed=not unclear,db=db)
                    self.complete_continuity_turn(message,stopping,db=db)
                if unclear:return None,stopping
                # Also for a waiting Work: the tail of the run that just ended still reads it.
                service.store.append_config_list(WORK_STOP_KEY,work_id,WORK_STOP_KEEP,db=db)
                if running:
                    # What the owner had added to it ends with it, and does not run as a request of its own.
                    db.execute("UPDATE jobs SET status='cancelled',error=?,delivery='cancelled' WHERE status='queued' "
                               "AND relation_kind='steer' AND related_job_id=?",(msg('quickstart_service.cancelled_followup'),work_id))
                else:
                    db.execute("UPDATE jobs SET status='cancelled',error=? WHERE id=?",(msg('quickstart_service.cancelled_followup'),work_id))
                    if job['delivery']=='pending':
                        # Its answer, which asks for the approval, was not sent yet: the owner reads the stop instead.
                        db.execute('UPDATE jobs SET response=? WHERE id=?',(ended,work_id))
                        db.execute("UPDATE messages SET content=?,delivery_projection='system' WHERE id=(SELECT max(id) FROM messages "
                                   "WHERE job_id=? AND role='assistant' AND COALESCE(delivery_projection,'') IN ('','system','blocked-turn'))",
                                   (ended,work_id))
            if waiting:service._put_browser_request(work_id,None,expected=waiting)
        return True,stopping if running else msg('continuity.stopped_waiting_work')+self.changes_stay(work_id)

    def changes_stay(self, work_id):
        """#2214: the line that a stopped Work's finished changes stay, or ''; a step held as well does not hide them."""
        return ' '+msg('continuity.stopped_changes_stay') if 'effect' in self.service.continuation_reasons(work_id,'retry') else ''

    def stopped_text(self, work_id):
        """#2214: what a stopped Work says in its own chat, from its own records."""
        return self.service._with_payment_autonomy_closing(work_id,msg('continuity.stopped_here')+self.changes_stay(work_id),name=True)

    def end_stopped(self, db, job, delivery, effect):
        """#2214: end a stopped Work with that one line, inside the caller's transaction; returns it.

        #2219: stopped from its own chat, the answer to the stop is that line.  What the Work's end adds joins it while
        it is unsent; after that a line of its own goes out only for something not told yet.
        """
        text,head=self.stopped_text(job['id']),msg('continuity.stopping_work')
        more=text.removeprefix(msg('continuity.stopped_here'))
        told=db.execute("SELECT id,response,delivery FROM jobs WHERE related_job_id=? AND relation_kind='cancel' AND model='continuity' "
                        "AND channel=? AND chat_id IS ? AND substr(response,1,?)=?",
                        (job['id'],job['channel'],job['chat_id'],len(head),head)).fetchone()
        if told and told['delivery']=='pending':
            db.execute('UPDATE jobs SET response=? WHERE id=?',(head+more,told['id']))
            db.execute("UPDATE messages SET content=? WHERE job_id=? AND role='assistant'",(head+more,told['id']))
        if told and (told['delivery']=='pending' or more in told['response']):delivery='none'
        db.execute("UPDATE jobs SET status='cancelled',response=?,error=?,delivery=?,effect_state=? WHERE id=?",
                   (text,msg('quickstart_service.cancelled_followup'),delivery,effect,job['id']))
        db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id,delivery_projection) VALUES (?,?,?,?,?,?,?)',
                   ('assistant',text,job['channel'],time.time(),job.get('workspace_id'),job['id'],'system'))
        return text

    def end_stopped_by_restart(self, work_id):
        """#2214: a Work the owner had stopped when a restart cut it off ends as stopped, not as interrupted.

        An outcome Still could not confirm keeps the restart's own account.
        """
        job=self.service.store.job(work_id)
        if not job or job['status']!='interrupted' or not self.stopped_by_owner(job) or self.service._work_has_unknown_effect(work_id):return
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self.end_stopped(db,job,job['delivery'],job.get('effect_state'))
        self.service._put_browser_request(work_id,None)

    def stopped_by_owner(self, job):
        """#2214: whether the owner stopped this Work of theirs, however it then ended."""
        return job.get('owner_typed')==1 and (job.get('status')=='cancelled' or work_stop_requested(self.service.store,job['id']))

    def can_preview(self, job):
        """#407: whether this Work's first plan may write a preview the owner reads before it runs.

        Only a Work from the paired Telegram chat the owner is reading; a
        scheduled preparation run speaks only through its own notice.
        """
        service=self.service
        return answerable_work(job) and not prep.preparation_of(job.get('request_key'))

    def show_plan_preview(self, job, orchestration, attempt):
        """Send the first plan's preview once, before the worker starts (#407).

        The owner reads what was understood, how it will be handled and the
        steps, as one durable message they can answer to correct it.  Best
        effort: a failed send never fails or delays the Work, and the worker
        is then not told a preview was shown.  The row is the transcript's
        (``delivery_projection='preview'``), never the Work's reply.
        """
        service=self.service
        preview=getattr(attempt,'preview',None)
        if not preview or attempt.number!=1 or orchestration is None:return False
        cfg=service.store.config('telegram',{})
        if (not cfg.get('enabled') or not service.can_preview(job) or job.get('chat_id')!=cfg.get('user_id')):return False
        # Pilot boundary 1: a stored secret never reaches the chat or the transcript.
        text=service._redact_known_secrets(preview_text(preview))
        try:
            reply_to=service.telegram_turns.source(job['id'])
            with service.store.db() as db:
                service.store.require_read_checkpoint_writer(db)
            service.telegram.send_message(job['chat_id'],ai_text(text),reply_to=reply_to)
            with service.store.db() as db:
                service.store.require_read_checkpoint_writer(db)
                db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id,delivery_projection) VALUES (?,?,?,?,?,?,?)',
                           ('assistant',text,job['channel'],time.time(),job.get('workspace_id'),job['id'],PREVIEW_PROJECTION))
        except LedgerSuperseded:
            return False
        except Exception as exc:  # presentation never fails or delays the Work
            LOG.info('plan preview not sent job=%s kind=%s',job['id'],type(exc).__name__)
            return False
        orchestration.preview_shown(attempt,text)
        return True

    def owner_updater(self, job):
        """The ``tell_owner`` handler bound to one Work (#407), or None (the tool is not offered).

        Only a Work that showed the owner a plan preview: the owner was told
        it would take a while, so the worker may speak up while it works, as a
        message in the conversation rather than a changing status line.  At
        most ``OWNER_UPDATES_PER_WORK``; a failed send is a typed refusal the
        worker reads, and the Work goes on.
        """
        service=self.service
        if not service.can_preview(job) or not service.store.shown_preview(job['id']):
            return None
        def tell(text):
            with service.store.db() as db:
                service.store.require_read_checkpoint_writer(db)
                sent=db.execute("SELECT COUNT(*) AS n FROM messages WHERE job_id=? AND delivery_projection=?",
                                (job['id'],UPDATE_PROJECTION)).fetchone()['n']
                if sent>=service.OWNER_UPDATES_PER_WORK:
                    raise ToolError('이번 요청에서는 이미 충분히 알렸어요. 남은 내용은 답에 담아 주세요.','owner_update_limit')
                cfg=service.store.config('telegram',{},db=db)
                if not cfg.get('enabled') or job.get('chat_id')!=cfg.get('user_id'):
                    raise ToolError('지금은 대화로 메시지를 보낼 수 없어요. 답에 담아 주세요.','owner_update_unavailable')
            # Pilot boundary 1: a stored secret never reaches the chat or the transcript.
            text=service._redact_known_secrets(text)
            try:
                service.telegram.send_message(job['chat_id'],ai_text(text))
            except ProviderError:
                raise ToolError('메시지를 보내지 못했어요. 답에 담아 주세요.','owner_update_not_sent') from None
            with service.store.db() as db:
                service.store.require_read_checkpoint_writer(db)
                db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id,delivery_projection) VALUES (?,?,?,?,?,?,?)',
                           ('assistant',text,job['channel'],time.time(),job.get('workspace_id'),job['id'],UPDATE_PROJECTION))
            return True
        return tell

    def plan_asked_location(self, job, attempt, claimed_at, route=None):
        """Ask for the owner's current position the plan judged missing, and end this Work (#1293).

        The same ``ask_location`` the worker has (#774), sent before any worker
        starts: the owner's answer queues the continuation that runs the request
        with the position (``continue_located_work``), so a worker run now could
        only ask the same question.  The question is this Work's reply, already
        in the chat, so nothing more is delivered.  False when it could not be
        asked; the planned worker then runs as before and keeps the tool.
        """
        service=self.service
        ask=service.location_requester(job,route)
        if ask is None:
            return False
        try:
            ask(attempt.ask_location,attempt.location_button or None)
        except ToolError as exc:
            LOG.info('plan location request not sent job=%s code=%s',job['id'],getattr(exc,'code',None))
            return False
        question=service._redact_known_secrets(attempt.ask_location)
        with service.store.db() as db:
            service.store.require_read_checkpoint_writer(db)
            db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                       (job['id'],'ask_location','succeeded',
                        json.dumps({'scope':'orchestrator','evidence':{'requested':True,'channel':'telegram'}}),time.time()))
            db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id) VALUES (?,?,?,?,?,?)',
                       ('assistant',question,job['channel'],time.time(),job.get('workspace_id'),job['id']))
            db.execute("UPDATE jobs SET status='succeeded',response=?,error=NULL,provider='builtin',model='orchestration',"
                       "delivery='none' WHERE id=?",(question,job['id']))
            service.record_stage(job['id'],'finished',claimed_at,db=db,terminal=True,
                              total_ms=int((time.time()-(job.get('created') or claimed_at))*1000))
        # The owner's answer is awaited: 👀 is cleared as for any reply awaiting the owner (#835).
        with service.lock:
            service._present_outcome(service.store.job(job['id']) or job,delivered=True,blocked=False,awaiting_owner=True)
            service.presence.pop(job['id'],None)
        return True

    def complete_continuity_turn(self, job, response, db=None):
        # Still-authored continuity text read from no private store (#605).
        service=self.service
        if db is None:
            with service.store.db() as conn:
                conn.execute('BEGIN IMMEDIATE');return self.complete_continuity_turn(job,response,conn)
        service.record_work_sources(job['id'],{OWNER_CONVERSATION},db=db)
        service.store.require_read_checkpoint_writer(db)
        db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id,delivery_projection) VALUES (?,?,?,?,?,?,?)',
                   ('assistant',response,job['channel'],time.time(),job.get('workspace_id'),job['id'],'system'))
        db.execute("UPDATE jobs SET status='succeeded',response=?,error=NULL,provider='builtin',model='continuity',delivery=? WHERE id=?",
                   (response,'pending' if job['chat_id'] else 'none',job['id']))
        return True
