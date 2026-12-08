"""Owner-model upkeep: nightly dream, judgments and the owner replay runs, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import json

from .quickstart_service import (CLOCK_KEYS, FOLLOWUP_CANCEL, FOLLOWUP_CORRECTION, FOLLOWUP_RETRY, JUDGMENT_NO,
                                 JUDGMENT_YES, LOG, ConversationJudgments, continuation_request,
                                 current_context_render, om, prep, ws)


class OwnerModelUpkeep:
    """Owner-model upkeep and replay runs over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def _terms_engine_available(self):
        """Cheap local preflight of the same active engine upkeep uses; no judgment."""
        service=self.service
        from .decision import (DecisionEngine, FixtureDecisionEngine, ModelDecisionEngine, RoutedDecisionEngine,
                               UnavailableDecisionEngine)
        from .decision_adapters import SubscriptionCliDecisionEngine, CLI_BINARIES
        from .providers import validate_model
        try:
            if not service.owner_model.settings()['enabled']:return False
            engine=service.decision_judge.engine
            if isinstance(engine,RoutedDecisionEngine):engine=engine.resolve()
            # #1502: the no-route engine now answers structured() with its reason; it is still no engine.
            if isinstance(engine,UnavailableDecisionEngine):return False
            if type(engine).structured is DecisionEngine.structured:return False
            if isinstance(engine,FixtureDecisionEngine):return engine._structured is not None
            if isinstance(engine,ModelDecisionEngine):
                resolved=engine.route() if engine.route else None
                if not resolved:return False
                validate_model(resolved[0])
            if isinstance(engine,SubscriptionCliDecisionEngine):
                if engine.guard and engine.guard():return False
                if not engine.execution.finder(CLI_BINARIES[engine.engine_id]):return False
                if engine.engine_id=='codex' and engine.codex_disabled_features is None:return False
            return True
        except Exception:
            return False

    def run_owner_model_upkeep(self, now=None):
        """One idle tick: arm eligible terms, claim at most one run and execute it off-thread.

        With nothing eligible, no model is called. Paused, over
        the rolling cap, or with a Work queued or running, it waits.  The run
        is single-flight: while one is in flight nothing else is claimed, and
        the work thread never waits on its judgment calls (#805 review).
        """
        service=self.service
        if not service.owner_model_flight.acquire(blocking=False):return False
        try:
            upkeep=service.owner_model
            now=upkeep.clock() if now is None else now
            # Only with no run in flight can a still-claimed row be a crash's leftover.
            upkeep.expire_interrupted(now)
            # #402: once a day, when it is due, a look back over the day's requests joins the queue.
            try:upkeep.enqueue_dream_if_due(now,service._owner_local_hour(now))
            except Exception as exc:  # noqa: BLE001 - never stop the upkeep tick
                LOG.warning('owner-model dream check failed kind=%s',type(exc).__name__)
            # #1601: with replay off, nothing stays held; with it on, nothing waits longer than its hold.
            try:service.release_replay_candidates()
            except Exception as exc:  # noqa: BLE001 - never stop the upkeep tick
                LOG.warning('replay release failed kind=%s',type(exc).__name__)
            available=service._terms_engine_available()
            upkeep.arm_terms(now=now,available=available)
            row=upkeep.claim_due(now,terms_available=available,redact=service._owner_model_judgments(None).redact)
            if row is None:
                service.owner_model_flight.release()
                return False
            service.owner_model_spawn(lambda:service._owner_model_run(row,now))
        except Exception as exc:  # noqa: BLE001 - never stop the work loop
            LOG.warning('owner-model upkeep failed kind=%s',type(exc).__name__)
            service._release_owner_model_flight()
            return False
        return True

    def _owner_model_clock(self):
        """The clock part of the current context, rendered for an owner-model judgment ('' when unavailable)."""
        service=self.service
        try:
            return current_context_render({key:value for key,value in (service.current_state.snapshot() or {}).items()
                                           if key in CLOCK_KEYS})
        except Exception:
            return ''

    def _owner_model_judgments(self, work_id):
        """Owner-model judgments with the stored-secret pass on every fact."""
        service=self.service
        return ConversationJudgments(service.decision_judge.engine,policy=service.decision_judge.policy,
                                     redactor=service._redact_known_secrets)

    def _owner_model_dream(self, row, job, now):
        """One claimed dream (#402): read the requests since the last one, then ``Upkeep.run_dream``.

        The turns are the settled requests a worker AI answered in the period, each scrubbed with its
        stored-secret pass; what upkeep never reads is left out by the same typed markers
        (rule/command replies, preparation runs, location continuations, Works where the owner managed
        what Still keeps, forgotten requests).  What is kept is attributed to the anchor Work and its
        one saved-memory notice tells the owner, with an undo.
        """
        service=self.service
        upkeep=service.owner_model
        work_id=row['job_id']
        kind=om.KIND_DREAM
        if not job:
            upkeep.finish(work_id,om.STATE_GONE,0,om.EVENT_UNAVAILABLE,{'reason':'work-not-finished'},now,kind=kind)
            return
        try:since=float(row.get('reason'))
        except (TypeError,ValueError):since=now-om.DREAM_WINDOW_SECONDS
        candidates=upkeep.dream_works(since-om.DREAM_EARLIER_DAYS*86400,now,limit=None)
        works=[work for work in candidates if work['created']>since][-om.DREAM_TURNS:]
        tonight={work['id'] for work in works}
        turns=[]
        misses=[]
        successes=[]
        source_works={}
        way_notes={}
        for work in candidates:
            ident=work['id']
            current=ident in tonight
            if work['created']>since and not current:continue
            outcome=om.turn_outcome(work['status'],work['linked_kinds'])
            if not current and outcome not in om.MISS_OUTCOMES:
                if (outcome!='done' or work['status']!='succeeded' or FOLLOWUP_CANCEL in work['linked_kinds']
                        or work['reviewed']
                        or work['relation_kind'] in (FOLLOWUP_CORRECTION,FOLLOWUP_RETRY,FOLLOWUP_CANCEL)):
                    continue
            key=work.get('request_key')
            if (work.get('provider') in (None,'builtin') or prep.preparation_of(key) is not None
                    or continuation_request(key) is not None or service.store.managed_owner_state(ident)):
                continue
            owner=service.scrub_work_text(ident,work.get('message') or '')
            if not owner.strip():continue
            answer=service.scrub_work_text(ident,work.get('response') or '')
            when=service._owner_local_time(work.get('created'))
            notes=[service.scrub_work_text(ident,note) for note in work['way_notes']]
            if current:
                ref=f"t{len(turns)+1}"
                source_works[ref]=ident
                turns.append((ref,owner,answer,when,outcome))
                if notes:way_notes[ref]=notes
            elif outcome in om.MISS_OUTCOMES:
                correction=work['correction']
                words=(service.scrub_work_text(correction['id'],correction['message'] or '') if correction else '')
                misses.append(((owner,answer,when,outcome,words[:om.DREAM_CORRECTION_CHARS]),
                               (ident,correction['id'] if correction else None),notes))
            else:
                successes.append(((owner,answer,when,outcome,''),(ident,None),notes))
        # Prefer noted successes, then restore chronological order for the refs.
        ranked=sorted(range(len(successes)),key=lambda index:(bool(successes[index][2]),index),reverse=True)
        successes=[successes[index] for index in sorted(ranked[:om.DREAM_EARLIER_SUCCESSES])]
        earlier=[]
        earlier_works={}
        for prefix, block, cap in (('m',misses,om.DREAM_EARLIER_MISSES),('s',successes,om.DREAM_EARLIER_SUCCESSES)):
            for index,(turn,pair,notes) in enumerate(block[-cap:],1):
                ref=f'{prefix}{index}'
                earlier.append((ref,*turn))
                earlier_works[ref]=pair
                if notes:way_notes[ref]=notes
        period={'works':len(works),'turns':len(turns)}
        if not turns:
            upkeep.finish(work_id,om.STATE_GONE,0,om.EVENT_UNAVAILABLE,{'reason':'nothing-to-review','period':period},now,kind=kind)
            return
        from .current_context import owner_today
        try:
            line_input,line_refs=service.preparations_service.line_judgment_input(now,refs=True,exclude=tonight)
            shown_proposals=tuple(item['id'] for item in json.loads(line_input)['proposals'])
        except Exception as exc:  # noqa: BLE001 - optional context must not stop the look back
            LOG.warning('look-back lines input unavailable kind=%s',type(exc).__name__)
            line_input,line_refs,shown_proposals='',{},()
        deadline=upkeep.clock()+om.DREAM_RUN_SECONDS
        state,calls,status,detail=upkeep.run_dream(
            job,row,service._owner_model_judgments(work_id),turns=turns,earlier=earlier,source_works=source_works,
            earlier_works=earlier_works,way_notes=way_notes,read_scope=service.judgments_read,
            profile=lambda:service.owner_profile_snapshot(None,notes=False,ids=True),clock=service._owner_model_clock(),
            diary_date=owner_today(service.store,works[-1]['created']),ends_after=now,
            cancelled=lambda:service.stop.is_set() or upkeep.clock()>deadline,
            # #583: the active preparations by name, so the look back does not suggest one again.
            preparations='\n'.join('- '+title for title in service.preparations.active_titles(om.DREAM_PREPARATIONS_SHOWN)),
            suggest=lambda items,judgments:service.suggest_preparations(work_id,items,judgments),
            lines=line_input,line_refs=line_refs,
            line_read=lambda text:service.preparations_service.record_line_judgment_reads(work_id,text),
            stand=lambda items,judgments:service.apply_line_actions(work_id,items,judgments,shown_proposals=shown_proposals))
        detail['period']=period
        upkeep.finish(work_id,state,calls,status,detail,upkeep.clock(),kind=kind)
        # #1601: the night's replay check follows the look back, never on its late path.
        try:service.enqueue_replay_night(work_id,now)
        except Exception as exc:  # noqa: BLE001 - optional; the look back is done
            LOG.warning('replay night not queued kind=%s',type(exc).__name__)
        LOG.info('owner-model dream work=%s state=%s calls=%s turns=%s applied=%s lessons=%s diary=%s',work_id,state,calls,
                 len(turns),len(detail.get('applied') or ()),len((detail.get('lessons') or {}).get('applied') or ()),bool(detail.get('diary')))

    def _release_owner_model_flight(self):
        service=self.service
        try:service.owner_model_flight.release()
        except RuntimeError:pass

    def release_replay_candidates(self):
        """Let held candidates through when replay is off or one waited too long (upkeep paused: they wait)."""
        service=self.service
        from .owner_replay import OwnerReplay
        if not service.owner_model.settings()['enabled']:return 0
        return OwnerReplay(service.store,service.owner_model.clock).release_due(replay_on=service.owner_model.replay_on())

    def enqueue_replay_night(self, anchor, now):
        """One replay row after tonight's look back: replay on, a candidate held, inside the night hours."""
        service=self.service
        from .owner_replay import OwnerReplay
        if not service.owner_model.replay_on():return False
        if service._owner_local_hour(now) not in om.DREAM_NIGHT_HOURS:return False
        if not OwnerReplay(service.store,service.owner_model.clock).held():return False
        return service.owner_model.enqueue(None,anchor,now,kind=om.KIND_REPLAY)

    def replay_should_stop(self, job):
        """A replay Work stops when the owner starts a Work, switches replay off, or the night ends."""
        service=self.service
        from .owner_replay import is_replay
        if not is_replay(job):return False
        settings=service.owner_model.settings()
        if not (settings['enabled'] and settings['replay']):return True
        if service._owner_local_hour(service.owner_model.clock()) not in om.DREAM_NIGHT_HOURS:return True
        # #1601 review: every judgment checks this before it is sent (``WorkBudget.interrupted``), and each
        # one is charged as it is recorded (``record_decision``), so a replay never passes the daily cap.
        if service.owner_model.allowance(service.owner_model.clock())[0]<1:return True
        with service.store.db() as db:
            # Only while its night is in flight: a replay left over from a stopped runner never runs on its own.
            if not db.execute('SELECT 1 FROM owner_model_upkeep WHERE kind=? AND state=? LIMIT 1',
                              (om.KIND_REPLAY,om.STATE_CLAIMED)).fetchone():
                return True
            return db.execute(f"SELECT 1 FROM jobs WHERE owner_typed=1 AND status IN {ws.sql_in(ws.ACTIVE)} LIMIT 1").fetchone() is not None

    def _replay_cancelled(self, deadline):
        service=self.service
        upkeep=service.owner_model
        if service.stop.is_set() or upkeep.clock()>deadline:return True
        # Every judgment a replay Work or its grading makes counts in the owner's daily calls.
        if upkeep.allowance(upkeep.clock())[0]<1:return True
        settings=upkeep.settings()
        if not (settings['enabled'] and settings['replay']):return True
        if service._owner_local_hour(upkeep.clock()) not in om.DREAM_NIGHT_HOURS:return True
        with service.store.db() as db:
            return db.execute(f"SELECT 1 FROM jobs WHERE owner_typed=1 AND status IN {ws.sql_in(ws.ACTIVE)} LIMIT 1").fetchone() is not None

    def _replay_run_work(self, message, key, cancelled):
        """Create one replay Work and wait for it (the work loop runs it).

        Returns its status, answer, observed cost and the judgment calls it made; ``stopped`` when the
        night stopped it first.  A replay that parks (waiting for a connection, a sign-in or the owner)
        is cancelled at once: nothing can resume it later, outside the night.
        """
        service=self.service
        from .owner_replay import CHANNEL, RUN_SECONDS
        work_id=service.store.enqueue(message,key,CHANNEL,None)
        until=service.owner_model.clock()+RUN_SECONDS
        stopped=False
        while True:
            job=service.store.job(work_id) or {}
            status=job.get('status')
            if ws.is_terminal(status):break
            if not ws.is_active(status):
                service._stop_replay_work(work_id)   # parked: it would otherwise resume outside the night
                job=service.store.job(work_id) or {}
                stopped=not ws.is_terminal(job.get('status'))
                break
            if cancelled() or service.owner_model.clock()>until:
                service._stop_replay_work(work_id)
                stopped=True
                break
            service.replay_sleep(service.REPLAY_POLL_SECONDS)
        usage=service._replay_usage(work_id)
        return {'work_id':work_id,'status':job.get('status'),'response':job.get('response') or '','stopped':stopped,**usage}

    def _replay_usage(self, work_id):
        """The observed cost and the Judgment AI calls of one replay Work, from its information-use record."""
        service=self.service
        from .information_use import work_information_use
        try:
            audit=work_information_use(service.store,work_id,compare_held_values=False) or {}
        except Exception:
            return {'cost_usd':None,'judgment_calls':0}
        totals=(audit.get('usage') or {}).get('totals') or {}
        calls=((audit.get('sent_to') or {}).get('judgment_ai') or {}).get('calls') or 0
        return {'cost_usd':totals.get('cost_usd'),'judgment_calls':int(calls)}

    def replay_sleep(self, seconds):
        service=self.service
        service.stop.wait(seconds)

    def _stop_replay_work(self, work_id):
        """A replay Work that is not running (queued or parked) is cancelled; a running one stops at its next step."""
        service=self.service
        from .agent_runtime import WORK_STOP_KEEP, WORK_STOP_KEY
        with service.store.db() as db:
            db.execute(f"UPDATE jobs SET status='cancelled',delivery='none' WHERE id=? AND status<>'running' "
                       f"AND status NOT IN {ws.sql_in(ws.TERMINAL)}",(work_id,))
        try:service.store.append_config_list(WORK_STOP_KEY,work_id,WORK_STOP_KEEP)
        except Exception:pass

    def _owner_model_replay(self, row, now):
        """One claimed replay night (#1601): check the oldest held candidate within the owner's budgets."""
        service=self.service
        from .owner_replay import OwnerReplay
        upkeep=service.owner_model
        anchor=row['job_id']
        kind=om.KIND_REPLAY
        settings=upkeep.settings()
        if not (settings['replay'] and settings['replay_runs']>0) or service._owner_local_hour(now) not in om.DREAM_NIGHT_HOURS:
            upkeep.finish(anchor,om.STATE_GONE,0,om.EVENT_UNAVAILABLE,{'reason':'replay-off'},now,kind=kind)
            return
        judgments=service._owner_model_judgments(anchor)
        calls=[1]   # the claim counted one
        deadline=upkeep.clock()+om.REPLAY_NIGHT_SECONDS
        cancelled=lambda:service._replay_cancelled(deadline)
        def judge(source,response,split):
            if upkeep.allowance(upkeep.clock())[0]<1 or cancelled():return None,False
            service.current_work_id=anchor
            # The grade reads the source request, its answer and the owner's follow-up: each of those Works'
            # information-use records names the call (#818), not only the anchor's.
            with service.judgments_read([source['id'],source.get('correction_id')]):
                verdict,decision=judgments.replay_grade(source['message'],source['response'],source['correction'],response,
                                                        kept=split=='kept',work_id=anchor,cancelled=cancelled)
            sent=om.call_sent(decision)
            if sent:
                calls[0]=upkeep.add_calls(anchor,1,kind)
            return ({JUDGMENT_YES:True,JUDGMENT_NO:False}.get(verdict.outcome),sent)
        def run_work(message,key,split,arm):
            # The replay Work's own routing and outcome judgments were charged to this night as each was
            # recorded (``_charge_replay_judgment``); read the total back.
            work=service._replay_run_work(message,key,cancelled)
            calls[0]=upkeep.add_calls(anchor,0,kind)
            return work
        # The whole round is checked against what is left before the first run (``OwnerReplay.fit``).
        left=upkeep.allowance(upkeep.clock())[0]
        summary=OwnerReplay(service.store,upkeep.clock).run_night(
            anchor,runs_left=settings['replay_runs'],judgments_left=left,
            run_work=run_work,
            judge=judge,cancelled=cancelled)
        calls[0]=upkeep.add_calls(anchor,0,kind)   # a stopped replay Work may have recorded one more
        upkeep.finish(anchor,om.STATE_DONE,calls[0],om.EVENT_RECORDED,{'replay':summary},upkeep.clock(),kind=kind)
        LOG.info('owner-model replay anchor=%s verdict=%s runs=%s judgments=%s',anchor,summary.get('verdict'),
                 summary.get('runs'),summary.get('judgments'))
