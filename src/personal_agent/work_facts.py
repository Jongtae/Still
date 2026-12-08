"""Read-side facts about a Work: stop and budget, rule intents, goal and effect state, owner refusals and waits, history and linked Works, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import json
from urllib.parse import urlsplit

from .quickstart_service import (AUTHORITY_RULE, BROWSER_LOGIN_PENDING_STATES, CALENDAR_WRITE_CONNECTOR_ID,
                                 CORRECTION_NOTE, FOLLOWUP_CORRECTION, GMAIL_CONNECTOR_ID, INTENT_CALENDAR_CREATE,
                                 INTENT_DRIVE_READ, INTENT_MAIL_SEARCH, INTENT_UNSUPPORTED, LINKABLE_KINDS, LOG,
                                 MEMORY_PENDING_WEB_NOTE, WORK_DEADLINE_SECONDS, ascii_host, ConnectorResultKind,
                                 context_message, goal_summary, outcome_from_events, prep,
                                 recorded_private_sources, work_stop_requested, WorkBudget,
                                 worker_directed_refusal, WorkLedger, ws)


class WorkFacts:
    """Work facts over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def work_stopped(self, job_id):
        """Did the owner Stop/cancel this Work, or shut down the service?"""
        service=self.service
        if service.stop.is_set():return True
        state=service.presence.get(job_id)
        if (state is not None and state.stopped) or work_stop_requested(service.store,job_id):
            return True
        job=service.store.job(job_id) or {}
        if job.get('status')=='cancelled':return True
        if service.replay_should_stop(job):return True
        with service.store.db() as db:
            refusal=service.preparations.run_refusal(db,job_id,service.preparations.clock())
        # Cancelling future slots leaves an already running Work alone, as
        # before. The accepted watch deadline still bounds active execution;
        # #798: so does stopping its entrusted line (stop wins at the next step).
        return bool(refusal and (job.get('status')!='running'
                                 or refusal in ('preparation-window-expired',prep.LINE_STOPPED,prep.LINE_UNREADABLE)))

    def work_budget(self, job_id):
        # #1301: resume the original request's counters and remaining active
        # time. The CLI bridge inherits this run; owner waiting adds no time.
        service=self.service
        seconds=WORK_DEADLINE_SECONDS
        preparation_id=prep.preparation_of((service.store.job(job_id) or {}).get('request_key'))
        row=service.preparations.get(preparation_id) if preparation_id else None
        if row and row['recurrence']==prep.RECURRENCE_WINDOW:
            seconds=min(seconds,max(0,row['window_end']-service.preparations.clock()))
        return WorkBudget(seconds=seconds,stop=lambda:service.work_stopped(job_id),
                          ledger=WorkLedger(service.store,job_id,fresh=True,seconds=seconds))

    def model_loop_available(self):
        """Whether a Work model loop can actually run: a subscription engine or a ready model route."""
        service=self.service
        if (service.store.config('subscription_engine',{}) or {}).get('id'):
            return True
        config=service.store.config('model',{})
        return bool(config) and service.model_ready(config)

    def rule_fallthrough(self, decision):
        """Whether a natural-language rule decision may fall through to the model loop.

        Only when a Work model loop can actually run: with no usable AI route
        the handler's own truthful answer is kept instead of a setup blocker.
        Explicit forms (``owner-explicit``) never fall through.
        """
        service=self.service
        if decision is None or decision.authority!=AUTHORITY_RULE:
            return False
        return service.model_loop_available()

    def rule_connector_fact(self, job, connector_id, connected):
        """The factual note for one connector a rule decision needed, or None when it is ready.

        For a capability the worker has its own tools for (the calendar): an
        unconnected connector is a note, never a park or a terminal failure.
        """
        service=self.service
        name=service.RULE_CONNECTOR_NAMES.get(connector_id,connector_id)
        if service.connector_handoff:
            if not service.connector_handoff.known(connector_id):
                return f'{name} is not available in this install.'
            result=service.connector_handoff.prerequisite(service.connector_owner_id(job),connector_id)
            if result is not None:
                if result.kind not in LINKABLE_KINDS:
                    # Blocked access is not cleared by connecting again (#834 review).
                    return f'{name} access is blocked in this install; the owner must review its access in Settings.'
                url=service.connector_connect_url(connector_id)
                state=('needs re-authentication' if result.kind is ConnectorResultKind.REAUTH_REQUIRED
                       else 'is not connected')
                return f'{name} {state} in this install' + (f' (the owner can connect it at {url}).' if url else '.')
        if not connected:
            return f'{name} is not connected in this install.'
        return None

    def rule_intent_note(self, job, decision, connector_owner, resumed=False):
        """#832 (ARCH-THIN-02): the note a rule decision falls through with, or None to keep it.

        A judged decision is a hint, not a route: the AI worker receives the
        owner's verbatim message and this note.  Kept (None): explicit forms, a
        Work resumed after its connection, no usable AI route, and a judged
        capability whose connection is offered first (Gmail, Drive) or which
        is ready.  #173: no keyword rule decision reaches here any more.
        """
        service=self.service
        if resumed or not service.rule_fallthrough(decision):
            return None
        if not decision.executes:
            # #173: only a judgment leaves a decision that does not execute: a
            # declared-unsupported capability, or several tasks in one message.
            fact=(f'Still judged this may ask for something it does not offer: {decision.clarification}'
                  if decision.intent==INTENT_UNSUPPORTED else
                  'Still judged this message to ask for more than one task, one of them needing a capability, '
                  'and ran none of them.')
            return service.RULE_INTENT_NOTE.format(fact=fact)
        if decision.intent==INTENT_CALENDAR_CREATE:
            fact=service.rule_connector_fact(job,CALENDAR_WRITE_CONNECTOR_ID,
                                          service.calendar_for_owner(connector_owner) is not None)
        elif decision.intent==INTENT_MAIL_SEARCH:
            # A connectable Gmail keeps its contextual handoff, which resumes this
            # request once; the worker then reads mail with its own mail_search /
            # mail_read (#150, #173).  Only a Gmail this install cannot offer
            # becomes a note.
            fact=(None if service.gmail is not None and (not service.connector_handoff
                                                      or service.connector_handoff.known(GMAIL_CONNECTOR_ID))
                  else 'Gmail is not available in this install.')
        elif decision.intent==INTENT_DRIVE_READ:
            # #1172: with the full-Drive connector the worker has drive_search /
            # drive_read itself, and a missing connection parks the Work there.
            fact=None if service.drive_oauth else 'Google Drive is not available in this install.'
        else:
            # Conversation and research already run in the model loop.  #173: no
            # keyword rule produces a knowledge, saved-result, settings or note
            # decision any more; those come only from explicit forms, kept above.
            fact=None
        return None if fact is None else service.RULE_INTENT_NOTE.format(fact=fact)

    def work_goal(self, job_id, capabilities, outcome):
        """Attempts versus the goal, from this Work's durable events (#607 AX-07).

        A recovered attempt is not the goal outcome: the record keeps how many
        attempts ran and failed, which tools left their part unresolved, and
        whether an effect is unknown, next to the Work's own outcome.
        """
        service=self.service
        try:
            with service.store.db() as db:
                rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? ORDER BY id',(job_id,)).fetchall()
            summary=goal_summary([(row['tool'],row['status'],row['detail']) for row in rows],
                                 getattr(capabilities,'tools',None))
            summary['outcome']=outcome
            if service._work_has_unknown_effect(job_id):summary['effect']='unknown'
            return summary
        except Exception:
            return None

    def work_effect_state(self, job_id, claimed_at=None):
        """#632: the effect fact from Still's own call records only, using the existing continuation and success-floor rules.

        ``unknown`` and ``applied`` are read over the whole Work (an unknown effect never clears).
        ``withheld`` is the #630 floor over the run that sets the status (its calls recorded at or
        after ``claimed_at``) plus the owner steps still pending now: an earlier run's sign-in
        wait the owner already resolved, which is why this run exists, does not hold this run.
        """
        service=self.service
        reasons=service.continuation_reasons(job_id,'retry')
        unknown='unknown' in reasons
        since=0
        if claimed_at is not None:
            with service.store.db() as db:
                row=db.execute('SELECT MAX(id) FROM tool_events WHERE job_id=? AND created<?',(job_id,claimed_at)).fetchone()
            since=(row[0] if row else None) or 0
        return ws.effect_state_of(unknown=unknown,withheld=not unknown and not service.goal_upgrade_allowed(job_id,since=since),
                                  applied='effect' in reasons)

    def work_steps(self, job_id, since=0):
        """The ordered ``trail_steps`` of one Work's tool events (after event id ``since``): each call with its recorded detail (#630)."""
        service=self.service
        from .agent_runtime import trail_steps
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? ORDER BY id',(job_id,since or 0)).fetchall()
        tools={tool['id']:tool for package in service.runtime_packages() for tool in package['tools']}
        return trail_steps([(row['tool'],row['status'],row['detail']) for row in rows],tools)

    def owner_jobs(self, jobs):
        """Work rows as the web reads them (#820: the AI's answer is always delivered).

        #818 review, #836: a Work with pending memory candidates carries the
        web's own short line pointing to 내 기록 (the web has no inline ask).
        """
        service=self.service
        pending=service.pending_candidate_works()
        return [{**job,'response':job['response']+'\n\n'+MEMORY_PENDING_WEB_NOTE} if job.get('response') and pending(job['id']) else job
                for job in jobs]

    def owner_messages(self, messages):
        """Transcript rows as the web reads them (#820: the AI's answer is always delivered).

        #818 review, #836: an answer of a Work with pending memory candidates
        carries the web's own short line pointing to 내 기록.
        """
        service=self.service
        pending=service.pending_candidate_works()
        def view(row):
            if row.get('role')!='assistant':return row
            if row.get('content') and pending(row.get('job_id')):return {**row,'content':row['content']+'\n\n'+MEMORY_PENDING_WEB_NOTE}
            return row
        return [view(row) for row in messages]

    def goal_upgrade_allowed(self, job_id, since=0):
        """Whether a ``reached`` goal verdict may make a partial/failed CLI Work succeeded (#752 review).

        Not while an owner approval for this Work is pending (a guarded browser
        step: approving it resumes only a failed/partial Work, C14), and not
        when a state-changing action fell short: the verdict never outranks it.
        ``since`` (an event id, #632) limits the recorded calls and sign-in requests to one run;
        the pending approval and sign-in rows are read as they are now.
        """
        service=self.service
        from .agent_runtime import work_state_change_short
        if (service._browser_request(job_id) or {}).get('state')=='requested' or service.sign_in_requested(job_id,since=since):
            return False
        return not work_state_change_short(service.store,job_id,service.work_steps(job_id,since=since))

    def sign_in_requested(self, job_id, since=0):
        """Whether this Work's worker itself asked for the owner's sign-in (#981).

        The ``explicit`` login row #978 records while it is still to be shown, or
        (#995 review) a ``browser_sign_in`` event after ``since`` that answered
        ``login_required`` even when no row was made (a refused site): the worker
        said the request waits for the owner.  Such an attempt is neither judged,
        re-delegated nor upgraded to succeeded.  A login page met in passing is
        not this: #752 lets a reached goal stand.
        """
        service=self.service
        row=service._browser_login(job_id) or {}
        if row.get('state')=='requested' and row.get('explicit'):return True
        with service.store.db() as db:
            rows=db.execute("SELECT detail FROM tool_events WHERE job_id=? AND id>? AND tool='browser_sign_in' AND status='succeeded'",
                            (job_id,since or 0)).fetchall()
        for item in rows:
            try:evidence=json.loads(item['detail'] or '{}').get('evidence') or {}
            except (TypeError,ValueError,AttributeError):continue
            if isinstance(evidence,dict) and evidence.get('state')=='login_required':return True
        return False

    def unrecovered_refusals(self, job_id, since, refusals):
        """``refusals`` without the failed calls whose own action succeeded later (#14).

        Read from this Work's tool events after ``since`` (``agent_runtime.step_recovery``).  A
        ``(tool, reason)`` pair is dropped only when a ``RECOVERED`` failure names it and no other
        failure does: a call merely routed around may be why the Work fell short, so it stays named,
        and so does a refusal that is not a recorded tool failure (a sign-in wait).  Nothing is run
        again and the failed calls stay in Evidence.
        """
        service=self.service
        from .agent_runtime import FAILED_CALL_STATES, RECOVERED, step_recovery, trail_steps
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? ORDER BY id',
                            (job_id,since or 0)).fetchall()
        steps=trail_steps((row['tool'],row['status'],row['detail']) for row in rows if row['tool'] not in service.LOCAL_NON_TOOL_EVENTS)
        marks=step_recovery(steps)
        recovered={(tool,reason) for index,(tool,_action,_state,_detail,reason) in enumerate(steps) if marks.get(index)==RECOVERED}
        held={(tool,reason) for index,(tool,_action,state,_detail,reason) in enumerate(steps)
              if state in FAILED_CALL_STATES and marks.get(index)!=RECOVERED}
        return [pair for pair in refusals if pair not in recovered or pair in held]

    def owner_refusals(self, job_id, since, refusals):
        """``refusals`` as the owner's notice names them (#769).

        Read from this Work's tool events after ``since``.  A refusal meant only for the worker
        (``worker_directed_refusal``) never brings its text: when a later call of the same action
        succeeded, the worker corrected its call and the pair is dropped; otherwise the step stays
        named without a reason ``(tool, None)``, so what did not get done is still said.  A pair
        that another failure also names keeps its reason, and so does a refusal that is not a
        recorded tool failure (a sign-in wait).  The Work's technical cause, its tool events and
        the judgment's facts keep every refusal as recorded.
        """
        service=self.service
        from .agent_runtime import FAILED_CALL_STATES, RECOVERED, step_recovery, trail_steps
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? ORDER BY id',
                            (job_id,since or 0)).fetchall()
        steps=trail_steps((row['tool'],row['status'],row['detail']) for row in rows if row['tool'] not in service.LOCAL_NON_TOOL_EVENTS)
        # #1351: "corrected" is ``step_recovery``'s mark, the one rule the cause and the judgment read too.
        marks=step_recovery(steps)
        corrected,bare,held=set(),set(),set()
        for index,(tool,action,state,detail,reason) in enumerate(steps):
            if state not in FAILED_CALL_STATES:continue
            if not worker_directed_refusal(detail):held.add((tool,reason));continue
            (corrected if marks.get(index)==RECOVERED else bare).add((tool,reason))
        named=[]
        for tool,reason in refusals:
            if (tool,reason) in held or (tool,reason) not in corrected|bare:named.append((tool,reason))
            elif (tool,reason) in bare:named.append((tool,None))
        return named

    def cli_work_outcome(self, job_id, tools, since=0):
        """``(outcome, refusals)`` of a CLI Work from its own tool events (#606 T3).

        ``since`` (#710) is the last event id before this attempt started, so
        an earlier attempt's steps do not decide this attempt's outcome.
        """
        service=self.service
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? ORDER BY id',(job_id,since or 0)).fetchall()
        return outcome_from_events([(row['tool'],row['status'],row['detail']) for row in rows],tools)

    def unresumed_owner_wait(self, job_id):
        """Whether this Work ended on a wait for the owner's own step that no automatic path resumes (#690).

        Read from either route's records (``owner_wait_steps``).  A Work whose in-flow login can still
        resume it (a login waiting for the owner, or an expired one its prompt may reopen) is re-queued
        by the owner's sign-in (``_settle_browser_login``), and a Work parked for a connection or a
        folder is ``awaiting_connection``, not ended; neither needs a retry.  Any other recorded owner
        wait (a missing connection that did not park, a login that can no longer resume the Work)
        leaves the owner only the retry (``ended_abnormally``).
        """
        service=self.service
        from .agent_runtime import owner_wait_steps
        if not isinstance(job_id,str) or not job_id:return False
        login=(service._browser_login(job_id) or {}).get('state')
        if login in (*BROWSER_LOGIN_PENDING_STATES,'resuming') or service._login_reopenable(job_id):return False
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? ORDER BY id',(job_id,)).fetchall()
        return bool(owner_wait_steps([(row['tool'],row['status'],row['detail']) for row in rows]))

    def cli_owner_waits(self, job_id, tools, since=0):
        """``[(tool, reason)]`` of this CLI attempt's calls that wait for the owner's own step (#690)."""
        service=self.service
        from .agent_runtime import owner_wait_steps
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? ORDER BY id',(job_id,since or 0)).fetchall()
        return owner_wait_steps([(row['tool'],row['status'],row['detail']) for row in rows],tools)

    def last_event_id(self, job_id):
        service=self.service
        with service.store.db() as db:
            row=db.execute('SELECT MAX(id) FROM tool_events WHERE job_id=?',(job_id,)).fetchone()
        return (row[0] if row else None) or 0

    def earlier_attempt_private_sources(self, job_id):
        """Private-store labels this Work's own earlier attempts recorded (#710 review P2-1)."""
        service=self.service
        tools={tool['id']:tool for package in service.runtime_packages() for tool in package['tools']}
        return set(recorded_private_sources(service.store,job_id,tools))

    def planner_history(self, rows, document_jobs):
        """#826: document-job excerpts stay out of the Judgment AI's plan call."""
        service=self.service
        document_jobs=set(document_jobs or ())
        return [row for row in (rows or [])[:-1]
                if row.get('role') in ('user','assistant') and row.get('job_id') not in document_jobs]

    def judgment_history(self, context, rows, document_jobs):
        """Apply #826's exclusion to the worker's selected history, without changing its window."""
        service=self.service
        shown=context['conversation']
        earlier=[row for row in (rows or [])[:-1] if row.get('role') in ('user','assistant')]
        document_jobs=set(document_jobs or ())
        return [message for row,message in zip(earlier[-len(shown):] if shown else [],shown)
                if row.get('job_id') not in document_jobs]

    def followed_up(self, job):
        """The id of the Work ``job`` was judged to continue, or None."""
        service=self.service
        related=job.get('related_job_id') if job else None
        return related if job.get('relation_kind') in service.CONTINUING_RELATIONS and isinstance(related,str) and related else None

    def linked_work_ids(self, job):
        """The Work ``job`` follows up and the chain of Works that one followed up (#1084).

        Only links the follow-up judgment already recorded are read; nothing is judged here.
        Bounded by ``LINKED_CHAIN_LIMIT`` and safe against a cycle; empty without a link.
        """
        service=self.service
        linked=set()
        try:
            current=service.store.job(job['id']) or job
            while len(linked)<service.LINKED_CHAIN_LIMIT:
                related=service.followed_up(current)
                if not related or related in linked or related==job['id']:break
                linked.add(related)
                current=service.store.job(related)
                if not current:break
        except Exception:
            LOG.info('linked Works unavailable job=%s',job.get('id'))
        return linked

    def continued_exchange(self, job):
        """The owner message and final reply of the Work this one follows up, or '' (#980).

        Only the link the follow-up judgment already recorded (``relation_kind``,
        ``related_job_id``) is read; nothing is judged here.  A cancel link
        continues nothing.
        """
        service=self.service
        try:
            current=service.store.job(job['id']) or job
            related=service.followed_up(current)
            if not related:return ''
            earlier=service.store.job(related)
            if not earlier:return ''
            # #367: what the owner forgot of that exchange is not continued.
            reply=service.store.last_reply(related)
            message=context_message({**earlier,'role':'user','content':earlier.get('message') or ''})
            who='owner' if message['role']=='user' else 'assistant'
            lines=[] if service.store.work_request_forgotten(related) else [f"[{who}] {message['content']}"]
            if reply and reply['content']:lines.append(f"[assistant] {reply['content']}")
            # #815: a login prompt is Still's own notice, not a conversation message: without this line
            # a follow-up about it cannot see what was asked.
            hosts=service.sign_in_asks(related)
            if hosts:lines.append('[Still] During that exchange Still asked the owner to sign in at: '+', '.join(hosts))
            if lines and current.get('relation_kind')==FOLLOWUP_CORRECTION:
                # #1170: last, so the bound that keeps the end of this text (``CONTINUES_CHARS``) keeps it.
                lines.append('[Still] '+CORRECTION_NOTE)
            return '\n'.join(lines)
        except Exception:
            LOG.info('continued exchange unavailable job=%s',job.get('id'))
            return ''

    def sign_in_asks(self, work_id):
        """The hosts a Work sent the owner a login prompt for, in order (names only, never a path).

        Read from the Work's own record: its sent ``browser_login_needed`` notice and the
        ``login_required`` pages its tools observed.  [] when it asked for none.
        """
        service=self.service
        note=service.store.notification_of(work_id,'browser_login_needed')
        if not note or not note.get('sent_at'):return []
        hosts=[]
        for event in service.store.task_events(work_id):
            evidence=event['trace'].get('evidence')
            if not isinstance(evidence,dict) or evidence.get('state')!='login_required':continue
            try:host=ascii_host(urlsplit(str(evidence.get('url') or '')).hostname)
            except ValueError:host=None
            if host and host not in hosts:hosts.append(host)
        return hosts
