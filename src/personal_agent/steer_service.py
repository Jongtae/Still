"""Owner corrections to running Work (steer) and side answers, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import json
import math
import time

from .quickstart_service import (DONE_REACTION, FOLLOWUP_CANCEL, JUDGMENT_NO, JUDGMENT_YES, LANE_COMMAND, LOG, MEMORY_OWNER,
                                 OUTCOME_DECIDED, PRESENCE_REACT, SIDE_ANSWER_DELIVERY_PASSES, STEER_EVENT,
                                 STEER_FOLDED_TEXT, STEER_JUDGMENT_WAIT_SECONDS, STEER_NOT_APPLIED, STEER_NOT_APPLIED_REASONS,
                                 STEER_ROUTING_ONLY_REASONS, STEER_SECOND_PASS_TEXT, VOICE_PREFERENCE_KEY,
                                 ExecutionError, MemoryService, WorkLedger, context_message, continuation_request,
                                 information_use, msg, prompt, ws)


class SteerService:
    """Steer judgments and side answers over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def consider_steer(self, task_id, text):
        """Judge steer/beside/wait off the poll thread, reserving the message (#970 D6)."""
        service=self.service
        # ``current_work_id`` is per thread (#826) and this runs on the poll thread, so the
        # running Work is read from the store.  #970: several Works may run, each in its own
        # lane; a command Still answers itself is never steered, nor steered into (D2a).
        job=service.store.job(task_id)
        if not job or job.get('owner_typed')!=1:return False
        if (service.intent_classifier.has_local_candidate(job.get('message'))
                or service.preparations_service.protective_orders.typed_revoke_id(job)):return False
        commands=service.lane_work_ids(LANE_COMMAND)
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            current=db.execute("SELECT status FROM jobs WHERE id=?",(task_id,)).fetchone()
            if not current or current['status']!='queued':return False
            rows=db.execute("SELECT id FROM jobs WHERE status='running' AND chat_id IS ? AND channel=? AND id!=? ORDER BY created DESC",
                            (job.get('chat_id'),job.get('channel'),task_id)).fetchall()
            running=[row['id'] for row in rows if row['id'] not in commands][:service.work_lanes]
            if not running:return False
            with service.side_answer_lock:
                if task_id in service.steer_messages:return False
                service.steer_messages.add(task_id)
            # #308 S1: each running Work's finish guard waits (bounded) for this judgment.
            with service.steer_judged:
                for work_id in running:service.steer_judging[work_id]+=1
        def judge():
            try:
                started=time.monotonic()
                # #2233: with several here the message goes its way first, exactly as without this; then the owner is asked.
                relation=(service.start_early_judgment(task_id,service.continuity_relation,text,current_work_id=task_id,keep=True)
                          if len(running)>1 and service.stop_choices.candidates(job) else None)
                if not service.judge_steer(running if service.work_lanes>1 else running[0],task_id,text):
                    # #2205: given to no Work, so a Work of this chat reads it before its next change.
                    with service.store.db() as db:
                        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                                   (task_id,STEER_EVENT,'waits','{}',time.time()))
                if relation and 'beside' not in service._steer_events(task_id):self.stop_in_chat(relation,running,task_id,text,started)
            finally:
                with service.side_answer_lock:service.steer_messages.discard(task_id)
                for work_id in running:service._steer_judgment_done(work_id)
        try:service.steer_spawn(judge)
        except Exception:
            with service.side_answer_lock:service.steer_messages.discard(task_id)
            for work_id in running:service._steer_judgment_done(work_id)
            raise
        return True

    def _steer_judgment_done(self, running_id):
        service=self.service
        with service.steer_judged:
            service.steer_judging[running_id]-=1
            if service.steer_judging[running_id]<=0:del service.steer_judging[running_id]
            service.steer_judged.notify_all()

    def judge_steer(self, running_id, task_id, text):
        service=self.service
        try:
            shown=service.store.replied_message(task_id)
            replied={'replied_to':shown} if shown else {}
            if isinstance(running_id,list):
                running=[job for work_id in running_id if (job:=service.store.job(work_id)) and job['status']=='running']
                if not running:return False
                started=time.monotonic()
                # #2219: only while one Work runs in the chat, the owner's; with several everything goes on as without it.
                relation=(service.start_early_judgment(task_id,service.continuity_relation,text,current_work_id=task_id,keep=True)
                          if len(running)==1 and running[0].get('owner_typed')==1 else None)
                judged=service.decision_judge.steers_running_work([
                    {'id':job['id'],'message':job['message'],'shown_plan':service.store.shown_preview(job['id'])}
                    for job in running],text,**replied)
                if relation and self.stop_in_chat(relation,[running[0]['id']],task_id,text,started):return True
                if judged.outcome=='beside':
                    with service.store.db() as db:
                        db.execute('BEGIN IMMEDIATE')
                        source=db.execute('SELECT status,owner_typed FROM jobs WHERE id=?',(task_id,)).fetchone()
                        if not source or source['status']!='queued' or source['owner_typed']!=1:return False
                        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                                   (task_id,STEER_EVENT,'beside','{}',time.time()))
                    return True
                if judged.outcome!='steer' or judged.value not in {job['id'] for job in running}:return False
                # #2324: a steer carries words only; the photo would be lost, so the message keeps its own turn.
                if service.store.telegram_photo_file_ids(task_id):return False
                running_id=judged.value
            else:
                job=service.store.job(running_id)
                if not job or job.get('status')!='running':return False
                judged=service.decision_judge.steers_running_work(job.get('message') or '',text,
                                                               shown_plan=service.store.shown_preview(running_id),**replied)
                if judged.outcome==JUDGMENT_NO:
                    return service.start_side_answer(job,task_id)
                if judged.outcome!=JUDGMENT_YES or service.store.telegram_photo_file_ids(task_id):return False
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                # #308 S1: read under the write lock the finish guard closes with, so a steer is
                # either seen by the guard or refused and run as its own Work, never lost.
                if running_id in service.steer_closed:
                    # #308 S4: judged to steer it, but its reply was already decided.
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (task_id,STEER_EVENT,STEER_NOT_APPLIED,json.dumps({'reason':'finished'}),time.time()))
                    return False
                if not service.store.add_steer(running_id,task_id,text,db=db):return False
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (running_id,STEER_EVENT,'received',json.dumps({'source_work_id':task_id}),time.time()))
            LOG.info('owner steer recorded work=%s source=%s',running_id,task_id)
            return True
        except Exception as exc:
            LOG.warning('owner steer judgment failed (%s)',type(exc).__name__)
            return False

    def stop_in_chat(self, relation, running, task_id, text, started):
        """#2219: whether the message stops the one running Work of its chat; then it is answered and is not a steer.
        #2233: with several ``running`` nothing is ended here, so the owner is asked which one.

        The follow-up judgment names that Work itself, as for a stop from another chat (#2214).  A message that answers
        something waiting for the owner is that answer.  Otherwise nothing changes, also when the follow-up judgment
        fails or takes longer than the finish guard leaves to record a steer.
        """
        service=self.service
        until=min([started+STEER_JUDGMENT_WAIT_SECONDS,*(service.steer_waits.get(work,math.inf) for work in running)])
        try:found=relation.result(timeout=max(0,until-1-time.monotonic())) or {}
        except Exception:return False
        if found.get('relation')!=FOLLOWUP_CANCEL or len(running)==1 and found['previous']['id']!=running[0]:return False
        job=service.store.job(task_id)
        surface=service.surface_of(job)
        if service.owner_acts.read(job,text,target=surface.reply_to(task_id) if surface else None,
                                   before=job.get('source_at') or job.get('created')):return False
        if len(running)>1:return service.stop_choices.ask(job,found['previous']['id'])
        return bool(service.continuity._stop_owner_work(running[0],message=job))

    def start_side_answer(self, running, task_id):
        """Reserve one queued, independent owner turn on the single-lane rollback path."""
        service=self.service
        if service.work_lanes!=1:return False
        # Lock order matches claim: SQLite first, then the in-memory reservation.
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM jobs WHERE id=?',(task_id,)).fetchone()
            job=dict(row) if row else None
            if (not job or job['status']!='queued' or job.get('owner_typed')!=1
                    or service.store.telegram_photo_file_ids(task_id)
                    or service.intent_classifier.explicit(job['message']) is not None
                    or continuation_request(job.get('request_key')) is not None):return False
            try:
                if len(WorkLedger.request_chain(db,task_id))!=1:return False
            except ValueError:return False
            photo_record=service.store.turn_provenance(task_id) or {}
            if photo_record.get('telegram_photo_attached') or photo_record.get('photo_inputs') or photo_record.get('photo_input'):return False
            if service.owner_acts.open_items(job):return False
            with service.side_answer_lock:
                if service.side_answer_flight:return False
                service.side_answer_flight.add(task_id)
        try:
            # A separate spawn lets the running Work's finish guard stop waiting
            # for the steer judgment as soon as it has answered no.
            service.steer_spawn(lambda:service._side_answer(running,job))
        except Exception:
            with service.side_answer_lock:service.side_answer_flight.discard(task_id)
            raise
        return True

    def _document_history_rows(self, rows, config, subscription, document_jobs):
        """The earlier rows the side lane is shown, as a worker is: all of them, on every route (#820).

        Earlier document Works stay in the history: the configured model reads the
        owner's documents without a separate sharing consent.  Only the Judgment AI's
        plan call leaves their excerpts out (``planner_history``, #826).
        """
        service=self.service
        return list(rows)

    def _side_answer_event(self, task_id, status, db=None):
        service=self.service
        if db is None:
            with service.store.db() as conn:return service._side_answer_event(task_id,status,conn)
        db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                   (task_id,'side_answer',status,'{}',time.time()))

    def _side_answer(self, running, job):
        """One tool-less Main AI call and a queued-only atomic reply commit (#17).

        No owner-item settlement, capabilities, upkeep or worker phases.
        Only the voice preference from Memory accompanies the conversation.
        A declined attempt pauses the same ledger the eventual worker resumes.
        """
        service=self.service
        task_id=job['id'];budget=None
        try:
            with service.store.db() as db:
                current=db.execute('SELECT status FROM jobs WHERE id=?',(task_id,)).fetchone()
            if not current or current['status']!='queued':
                service._side_answer_event(task_id,'discarded');return
            if service.owner_acts.open_items(job):
                service._side_answer_event(task_id,'declined');return
            with service.lock:
                engine=service.side_answer_engine_factory()
                config=dict(service.store.config('model',{}) or {})
                subscription=dict(service.store.config('subscription_engine',{}) or {})
                model=service.main_ai.subscription_model(subscription.get('id')) if subscription.get('id') else config.get('model')
            if engine is None:
                service._side_answer_event(task_id,'unavailable');return
            # The worker's 16-row window includes its newly claimed owner row.
            rows=service.history_for_models(service.store.history()[-15:])
            document_jobs=set(service.store.config('file_workspace_document_jobs',[]))
            rows=service._document_history_rows(rows,config,subscription,document_jobs)
            # Each text is redacted before serialization: JSON escaping would hide a stored secret's literal value.
            history=[{**message,'content':service._redact_known_secrets(message['content'])} if isinstance(message.get('content'),str)
                     else message for message in map(context_message,rows)]
            memory=MemoryService(service.store,private_read_sink=MemoryService.NO_EGRESS_GUARD)
            snapshot=memory.profile_snapshot(MEMORY_OWNER)
            voice=(service._redact_known_secrets(snapshot['text'].split('\n',1)[0])
                   if snapshot['entries'] and snapshot['entries'][0]['memory_key']==VOICE_PREFERENCE_KEY else '')
            context=service.decision_judge._context('side-answer',
                {'owner_message':job['message'], 'another_task_in_progress':running.get('message') or '',
                 'conversation':json.dumps(history,ensure_ascii=False),
                 **({'owner_voice_preference':voice} if voice else {})},
                uncut=('owner_message','another_task_in_progress','conversation')+(('owner_voice_preference',) if voice else ()),work_id=task_id)
            budget=service.work_budget(task_id)
            context.admission=budget.spend_turn
            context.cancelled=lambda:bool(budget.interrupted())
            schema={'type':'object','properties':{'answered':{'type':'boolean'},'reply':{'type':'string'}},
                    'required':['answered','reply'],'additionalProperties':False}
            def valid(data):
                return (isinstance(data,dict) and set(data)=={'answered','reply'}
                        and type(data['answered']) is bool and isinstance(data['reply'],str))
            # #211: a CLI on a cloud provider profile sends the conversation there, so the
            # information-use record names that provider and destination (no values).
            cloud=None
            if subscription.get('id'):
                resolve=getattr(service.execution_adapter,'cloud_profile',None)
                try:cloud=resolve(subscription['id']) if callable(resolve) else None
                except ExecutionError:
                    service._side_answer_event(task_id,'unavailable');return
            provider=cloud.provider if cloud is not None else subscription.get('id') or config.get('provider')
            destination=(cloud.destination() if cloud is not None else subscription['id'] if subscription.get('id')
                         else config.get('endpoint'))
            audit={'route':'subscription_cli' if subscription.get('id') else 'direct_api',
                   'engine':subscription.get('id'), 'provider':provider,
                   'requested_model':model,'context_messages':len(history),
                   'owner_information':information_use.section_references(profile=voice,spliced=[
                       {'kind':msg('quickstart_service.conversation_label'),'ref':running['id'],'label':msg('quickstart_service.other_running_request')}]),
                   'workers':[{'route':'subscription_cli' if subscription.get('id') else 'direct_api',
                               'engine':subscription.get('id'),'provider':provider,
                               'model':model,'destination':destination,'own_web_search':False}],
                   **(cloud.record() if cloud is not None else {})}
            # Also retain attempted egress when the AI declines or fails. The
            # successful reply merges this same record inside its CAS transaction.
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                current=db.execute('SELECT status FROM jobs WHERE id=?',(task_id,)).fetchone()
                if not current or current['status']!='queued':
                    service._side_answer_event(task_id,'discarded',db);return
                service.store.merge_turn_provenance(task_id,audit,combine=service._combine_turn_record,db=db)
            decision=engine.structured(context,
                'Answer the owner message as the Main AI. Another task is in progress; do not answer that task. '
                'You have no tools in this turn. Set answered=false unless you can fully answer from the '
                'conversation and general knowledge. Anything needing lookup, current information, files, '
                'accounts or any action must have answered=false. If answered=true, put the full answer in reply.\n\n'
                + prompt('voice'),
                schema,valid)
            data=getattr(decision,'data',None)
            # The dispatch resolved the cloud profile again; its reported recipient is the one recorded.
            sent=getattr(decision,'confidence',None)
            if subscription.get('id') and getattr(sent,'destination',''):
                audit['provider']=audit['workers'][0]['provider']=sent.provider or provider
                audit['workers'][0]['destination']=sent.destination
            if decision.outcome!=OUTCOME_DECIDED:
                service._side_answer_event(task_id,'unavailable');return
            if not valid(data):
                service._side_answer_event(task_id,'malformed');return
            if not data['answered'] or not data['reply'].strip():
                service._side_answer_event(task_id,'declined');return
            if budget.interrupted():
                service._side_answer_event(task_id,'discarded');return
            reply=service._redact_known_secrets(data['reply'].strip())
            with service.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                if service.owner_acts.open_items(job):
                    service._side_answer_event(task_id,'declined',db);return
                changed=db.execute("UPDATE jobs SET status='succeeded',response=?,provider=?,model=?,delivery=? WHERE id=? AND status='queued'",
                    (reply,'subscription' if subscription.get('id') else audit['provider'],
                     subscription.get('id') or model,'pending' if job['chat_id'] else 'none',task_id)).rowcount
                if not changed:
                    service._side_answer_event(task_id,'discarded',db);return
                for role,content in (('user',job['message']),('assistant',reply)):
                    db.execute('INSERT INTO messages(role,content,channel,created,workspace_id,job_id) VALUES (?,?,?,?,?,?)',
                               (role,content,job['channel'],time.time(),job.get('workspace_id'),task_id))
                service.store.merge_turn_provenance(task_id,audit,combine=service._combine_turn_record,db=db)
                # An answer exposed to document history keeps that boundary on
                # later turns too, just as a worker that read private material.
                if any(row.get('job_id') in document_jobs for row in rows):
                    service.record_file_workspace_document_job(task_id,db=db)
                service._side_answer_event(task_id,'answered',db)
            service.presence.pop(task_id,None)
            surface,source=service._presence_anchor(job)
            if job.get('chat_id') and surface is not None and surface.capabilities.reactions:
                service._presence_call(surface,PRESENCE_REACT,job['chat_id'],source,DONE_REACTION)
            # The side reply is delivered here at once (#970: the work loop's dispatcher delivers too);
            # each surface claims a pending reply atomically, so the loop's own delivery never sends
            # it twice.  An older pending reply on the same surface goes first.
            for _ in range(SIDE_ANSWER_DELIVERY_PASSES):
                if (service.store.job(task_id) or {}).get('delivery')!='pending':break
                service.deliver_one()
        except Exception as exc:
            service._side_answer_event(task_id,'exception')
            LOG.warning('side answer unavailable work=%s kind=%s',task_id,type(exc).__name__)
        finally:
            if budget is not None:budget.ledger.pause()
            with service.side_answer_lock:service.side_answer_flight.discard(task_id)

    def fold_delivered_steer(self, job):
        """Settle a queued message its running Work already received (#999); True when folded.

        The owner's words stay in the conversation (the caller already stored
        them); no second answer is made, and the 👀 on the owner's message
        becomes 👌.
        """
        service=self.service
        # #2221: a message that already started as its own Work goes on as that Work (its own approval may
        # be what queued it again), whatever the Work it once steered replied since.
        if 'read_checkpoint_resume' in job or service.store.work_starts(job['id'])>1:return False
        if not self.steer_settled(job):return False
        steered=service.store.job(job['related_job_id'])
        # #308 S4: applied in the reply being written, or by the one second pass (S1).
        events=service._steer_events(steered['id'])
        text=STEER_SECOND_PASS_TEXT if 'continued' in events and 'continuation_failed' not in events else STEER_FOLDED_TEXT
        with service.store.db() as db:
            service.store.require_read_checkpoint_writer(db)
            db.execute("UPDATE jobs SET status='succeeded',response=?,delivery='none' WHERE id=?",(text,job['id']))
        service.presence.pop(job['id'],None)
        surface,source=service._presence_anchor(job)
        if job.get('chat_id') and surface is not None and surface.capabilities.reactions:
            service._presence_call(surface,PRESENCE_REACT,job['chat_id'],source,DONE_REACTION)
        return True

    def steer_settled(self, job):
        """Whether a delivered reply of the Work queued ``job`` steered already covered it (#999)."""
        service=self.service
        # #308 S1: only a steer a delivered reply answered; one handed to a worker whose reply
        # was dropped or never made runs as its own Work.
        if not service.store.steer_answered(job['id']):return False
        # A steered Work that then failed or ended unknown may never have read the steer
        # (claimed, then the process or provider failed): the message runs as its own Work.
        steered=service.store.job(job.get('related_job_id')) if job.get('relation_kind')=='steer' else None
        if not steered or not ws.has_delivered_result(steered.get('status')):return False
        # #1170: the outcome judgment read this message with the request (``evaluate_answer``) and found
        # the reply did not serve them, so nothing shows it was handled: it runs as its own Work, which
        # says why first (``steer_disposition_notice``), instead of being settled as applied.
        return steered.get('goal_outcome')!=ws.GOAL_NOT_REACHED

    def _steer_events(self, work_id):
        """``{status: detail}`` of the content-free ``owner_steer`` events recorded on ``work_id`` (latest wins)."""
        service=self.service
        with service.store.db() as db:
            rows=db.execute('SELECT status,detail FROM tool_events WHERE job_id=? AND tool=? ORDER BY id',(work_id,STEER_EVENT)).fetchall()
        events={}
        for row in rows:
            try:detail=json.loads(row['detail'] or '{}')
            except (TypeError,ValueError):detail={}
            events[row['status']]=detail if isinstance(detail,dict) else {}
        return events

    def steer_disposition_notice(self, job):
        """#308 S4: why a message judged to steer a running Work runs as its own Work, as an owner line, or ''.

        Read from the recorded steer state, never guessed: this message's own
        refusal (judged after that Work's reply was decided), the reason that
        Work's finish guard recorded, a failed second pass, or how that Work
        ended.  A message judged to be a new request gets no line: its own
        reply is its disposition.  No engine, site or task is consulted.
        """
        service=self.service
        # #2221: a message's own refusal is only ever 'finished' (``judge_steer``). Any other reason on this Work is
        # the one its finish guard recorded for messages that steered it, not for this one.
        own=(service._steer_events(job['id']).get(STEER_NOT_APPLIED) or {}).get('reason')
        reason=own if own=='finished' else None
        steered=service.store.job(job.get('related_job_id')) if not reason and job.get('relation_kind')=='steer' else None
        if steered:
            events=service._steer_events(steered['id'])
            reason=(events.get(STEER_NOT_APPLIED) or {}).get('reason')
            if not reason and 'continuation_failed' in events:reason='failed'
            # #1170: its reply, which had this message, was judged not to serve the request (``fold_delivered_steer``).
            if not reason and steered.get('goal_outcome')==ws.GOAL_NOT_REACHED:reason='short'
            if not reason:
                status=str(steered.get('status') or '')
                reason=('unknown' if ws.is_effect_unknown(status) else 'owner' if status.startswith('awaiting_')
                        else 'failed' if ws.has_failed_steer(status) else 'new_request')
        if reason in STEER_ROUTING_ONLY_REASONS:return ''
        return msg(STEER_NOT_APPLIED_REASONS[reason]) if reason in STEER_NOT_APPLIED_REASONS else ''
