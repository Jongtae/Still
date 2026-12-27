"""Orchestration steps: effort timing, early plans, CLI attempt observation and evaluation, and one orchestration step, extracted from AgentService (#21, #1646).

AgentService remains the composition root and owns all mutable state. Each
entry point forwards here; calls within the moved code still go through the
service so existing callers and method patches retain their behavior.
"""

import json
import time

from .quickstart_service import (FINAL_JUDGMENT_SECONDS, LOG, NOT_JUDGED, NOT_REACHED, ORCHESTRATION_EVENT,
                                 OWNER_NEEDED, REACHED, STALLED, TOOL_INCOMPLETE, TOOL_INCOMPLETE_TEXT, UNJUDGED,
                                 WORKER_FAILED, incomplete_bridge_calls, native_observation_line,
                                 observations_with_pages, prep, ws)
from .owner_acts import KIND_STEP


def unobserved_actions_text(host_actions, redact):
    """#2189: the judgment's line for what a trusted-local CLI ran with its own tools (``cli_host_actions``)."""
    names=', '.join(dict.fromkeys(str(redact(name) or '')[:80] for name in (host_actions or ())[:20]))
    return ("- not observed by Still: the worker's CLI "
            + (f'also used tools of its own ({names})' if names else 'may have used tools of its own')
            + '; no record here shows what they did or returned')


class OrchestrationSteps:
    """Orchestration steps over one owning service's existing state."""

    def __init__(self, service):
        self.service = service

    def effort_timing_text(self):
        """The median worker-turn time each planned effort level took here recently, one line (#410).

        Read from this Work history's own ``orchestrator`` plans and ``subscription_engine`` turns; ''
        when nothing is recorded.  Cached per refresh window, so the early plan and the Work's own plan
        read the same text.
        """
        service=self.service
        return service._effort_timing_read()[1]

    def effort_turn_medians(self):
        """#1430: ``{planned effort level: median worker-turn seconds}`` behind ``effort_timing_text``."""
        service=self.service
        return dict(service._effort_timing_read()[0])

    def engine_turn_medians(self):
        """#1443: ``{engine: {planned effort level: median worker-turn seconds}}``, the same records keyed by engine too."""
        service=self.service
        service._effort_timing_read()
        return {engine:dict(levels) for engine,levels in service._effort_timing[3].items()}

    def _effort_timing_read(self):
        """``(medians, text)`` of the observed effort timing, cached per refresh window (#410, #1430)."""
        service=self.service
        window=int(time.time()//service.EFFORT_TIMING_REFRESH)
        cached=getattr(service,'_effort_timing',None)
        if cached and cached[0]==window:return cached[1:3]
        since=time.time()-service.EFFORT_TIMING_DAYS*86400
        try:
            with service.store.db() as db:
                rows=db.execute("SELECT job_id,tool,status,detail,created FROM tool_events WHERE created>? AND "
                                "tool IN (?,'subscription_engine') ORDER BY id",(since,ORCHESTRATION_EVENT)).fetchall()
        except Exception:
            rows=[]
        planned,started,turns,engine_turns={},{},{},{}
        for row in rows:
            try:detail=json.loads(row['detail'] or '{}')
            except (TypeError,ValueError):continue
            if not isinstance(detail,dict):continue
            if row['tool']==ORCHESTRATION_EVENT:
                if row['status']=='planned':planned[row['job_id']]=str(detail.get('effort') or 'default')
            elif row['status']=='running':
                started[row['job_id']]=(row['created'],str(detail.get('engine') or ''))
            elif row['status'] in ('succeeded','failed') and row['job_id'] in planned and row['job_id'] in started:
                began,engine=started.pop(row['job_id'])
                elapsed=row['created']-began
                # #1430: a turn Still stopped for no progress ended at Still's window, not on its own.
                if detail.get('failure_class')==STALLED:continue
                turns.setdefault(planned[row['job_id']],[]).append(elapsed)
                if engine:engine_turns.setdefault(engine,{}).setdefault(planned[row['job_id']],[]).append(elapsed)
        by_engine={engine:{level:sorted(times)[len(times)//2] for level,times in levels.items()
                           if len(times)>=service.EFFORT_TIMING_MIN_TURNS} for engine,levels in engine_turns.items()}
        order=('default','minimal','low','medium','high','xhigh','max')
        medians={level:sorted(times)[len(times)//2] for level,times in turns.items()
                 if len(times)>=service.EFFORT_TIMING_MIN_TURNS}
        parts=[f"{level} {round(medians[level])} s ({len(turns[level])} turns)"
               for level in sorted(medians,key=lambda level:(order.index(level) if level in order else 99,level))]
        text=(f"median worker-turn time by planned effort on this installation, last {service.EFFORT_TIMING_DAYS} days: "
              +', '.join(parts)) if parts else ''
        service._effort_timing=(window,medians,text,by_engine)
        return medians,text

    def previous_work_route(self, job, rows):
        """Route of the linked Work, or latest earlier Work in this conversation; no new selection."""
        service=self.service
        current=service.store.job(job['id']) or job
        related=current.get('related_job_id')
        if not related:
            related=next((row.get('job_id') for row in reversed((rows or [])[:-1])
                          if row.get('job_id') and row['job_id']!=job['id']),None)
        if not related:return ''
        with service.store.db() as db:
            row=db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool=? AND status='planned' ORDER BY id DESC LIMIT 1",
                           (related,ORCHESTRATION_EVENT)).fetchone()
        planned=json.loads(row['detail']) if row else {}
        workers=(service.store.turn_provenance(related) or {}).get('workers') or []
        worker=workers[-1] if workers else {}
        if not planned and not worker:return ''
        return json.dumps({'work_id':related,'worker':planned.get('worker') or worker.get('engine') or worker.get('provider'),
                           'model':worker.get('model') or planned.get('model') or 'default (not recorded)',
                           'effort':planned.get('effort') or 'default',
                           'reason':planned.get('reason') or 'not recorded'},ensure_ascii=False)

    def awaiting_in_conversation(self, job):
        """#240: what already waits for the owner's own decision in ``job``'s conversation; '' when nothing.

        Each open item (``owner_acts.open_items``) as its kind and when it was shown, measured from
        this Work's own message so the text stays the same while the Work runs.  Kinds and times
        only, never what was shown.  #2120: an approval that lapsed unanswered is named as such, so the
        turn can say that nothing ran.  A failure leaves the fact out.
        """
        service=self.service
        try:
            items=[(item,'waiting') for item in service.owner_acts.open_items(job)]
            items+=[({'kind':KIND_STEP,'shown_at':at},'lapsed unanswered, nothing ran')
                    for at in service.owner_acts.lapsed_approvals(job)]
        except Exception:
            LOG.info('open items unavailable job=%s',job.get('id'))
            return ''
        at=float(job.get('created') or 0)
        def shown(item):
            moment=float(item.get('shown_at') or 0)
            if not moment or not at:return 'shown at an unknown time'
            if moment>at:return 'shown after this message'
            minutes=int((at-moment)//60)
            return 'shown just before this message' if minutes<1 else f'shown {minutes} minutes before this message'
        return '; '.join(f"{item['kind']} ({shown(item)}, {state})" for item,state in items)

    def early_work_plan(self, job, prompt, budget=None):
        """#1261: the Work's first plan call, asked while routing runs, over the inputs the
        ordinary path builds for a new request (``Orchestration.early_plan``); None when the
        Work would not be orchestrated. The host supplies the same durable budget
        used by its worker. A standalone caller opens and pauses its own lease."""
        service=self.service
        stored=service.history_for_models(service.preparation_history(job) if prep.preparation_of(job.get('request_key'))
                                       else service.store.history(through=job['id'])[-16:])
        document_jobs=set(service.store.config('file_workspace_document_jobs',[]))
        recall=service.profile_recall_enabled(job)
        query,_=service.recall_selector(job.get('message'),recall=recall)
        profile,items=service.profile_section(query,recall=recall,consume=False)
        sections={'profile':profile,'profile_items':items,'current_context':service.current_context_text(job),
                  'prepared':service.prepared_text(job)}
        own_budget=budget is None
        budget=service.work_budget(job['id']) if own_budget else budget
        try:
            orchestration=service.work_orchestration(job,prompt,list(stored),sections,budget,document_jobs=document_jobs,
                                                  can_ask_location=service.location_requester(job) is not None)
            early=orchestration.early_plan() if orchestration else None
            if orchestration and getattr(orchestration,'context_sent',False):
                # Codex review on #227/#259: the early plan sent these sections even when the Work is parked
                # before its worker turn records them; recorded only once the plan call actually went out.
                # Only what the plan's context carries (profile and current context; prepared answers are a
                # count there), so the audit names nothing the Judgment AI did not receive.
                # Codex review on #259: from the exact (bounded) facts the plan sent, not the whole sections.
                # #279: merged with what other calls recorded (``record_turn_provenance``), never replaced.
                # #275: and how many earlier turns the plan's bounded conversation window carried.
                sent=getattr(orchestration,'sent_sections',None) or {}
                service.record_turn_provenance(job['id'],owner_information=service.owner_information_refs(sent),
                                            plan_context_messages=getattr(orchestration,'sent_turns',0))
            return early
        finally:
            if own_budget and budget.ledger is not None:budget.ledger.pause()

    def record_budget_stop(self, run, scope, code, reason):
        """Record one budget stop of this Work with its #617 code and reason (#627), as ``run_agent`` does.

        The owner's task view and the budget Continue offer (``_attempt_stop_codes``) read it.
        """
        service=self.service
        run.record('model','stopped',json.dumps({'scope':scope,'code':code,'reason':reason},ensure_ascii=False))

    def cli_shortfall(self, job_id, since, request, evaluation, gap='', note=None, code=None):
        """``(outcome, report)`` of an attempt the one outcome judgment found short or could not judge (#710 review, #820).

        Not reached: ``partial`` when the attempt observed a successful tool
        result, else ``failed``; unjudged: ``partial``.  The report states the
        unknown the way the direct route's completion rule does (#657).  The
        reply itself is delivered either way (#820).  #1451: a not-reached
        verdict's ``gap`` (what the reply left unserved) replaces the generic
        unknown and closes the answer.  #1459: the owner reads the judgment's ``note``
        instead - written to the owner in the shared voice - and nothing
        when the note is empty (the reply already said it); ``gap`` stays internal.  Only
        an engine that gave no note falls back to the gap.  #627: an attempt not judged because the
        Work's budget stopped it (``code``, a #617 budget code) says that reason, never that the
        completion check was unavailable.
        """
        service=self.service
        from .agent_runtime import GOAL_NOT_SHOWN, GOAL_UNJUDGED, agency_report
        with service.store.db() as db:
            rows=db.execute("SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? AND status IN ('running','succeeded','failed')",
                            (job_id,since or 0)).fetchall()
        rows=[row for row in rows if row['tool'] not in service.LOCAL_NON_TOOL_EVENTS|{'subscription_engine'}]
        observed=any(row['status']=='succeeded' for row in rows)
        if evaluation in (UNJUDGED,NOT_JUDGED):
            from .orchestrator import budget_stop_text
            return 'partial',agency_report(request,[],[],[budget_stop_text(code) if code else GOAL_UNJUDGED],None)
        report=agency_report(request,[],[],[] if isinstance(note,str) else [gap or GOAL_NOT_SHOWN],None)
        if isinstance(note,str):report['note']=note
        elif gap:report['gap']=gap
        return ('partial' if observed else 'failed'),report

    def close_incomplete_bridge_calls(self, job_id, since, record):
        """Record each bridge call of this attempt that started and never completed (#729).

        Typed ``tool_incomplete`` (transient).  The effect of an action outside
        the effect-free reads is unknown: the call may have acted before the
        connection closed, so it is never repeated blindly (C8).
        """
        service=self.service
        from .agent_runtime import EFFECT_FREE_READS
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? ORDER BY id',(job_id,since or 0)).fetchall()
        for tool,action in incomplete_bridge_calls([(row['tool'],row['status'],row['detail']) for row in rows]):
            record(tool,'failed',json.dumps({'scope':'subscription-mcp-bridge','host_action':action,'code':TOOL_INCOMPLETE,
                                             'retry':'transient','effect':'none' if action in EFFECT_FREE_READS else 'unknown',
                                             'error':TOOL_INCOMPLETE_TEXT},ensure_ascii=False))

    def attempt_tool_rows(self, rows):
        """``(tool, status, detail)`` of the tool calls among ``tool_events`` rows, for the effect classifier."""
        service=self.service
        tool_rows=[]
        for row in rows:
            if row['tool'] in service.LOCAL_NON_TOOL_EVENTS|{'subscription_engine'} or row['status'] not in ('running','succeeded','failed'):
                continue
            try:data=json.loads(row['detail'] or '{}')
            except (TypeError,ValueError):data={}
            tool_rows.append((row['tool'],row['status'],data if isinstance(data,dict) else {}))
        return tool_rows

    def attempt_observations(self, orchestration, rows, *, pages=()):
        """Build judgment evidence from supplied Work-scoped host events only.

        Callers own event selection; this helper never reads conversation or owner history.
        """
        service=self.service
        from .agent_runtime import failed_steps_text, read_state_text, recorded_effects, trail_steps
        # #2249: loaded skill text is the worker's method, never evidence of what it did; it took the room of results.
        pages=[page for page in pages if not str(page[0]).startswith('skill_')]
        observed=[]
        # #729: the factual summary the next plan call reads (names and codes only).
        called,failed_codes,incomplete,sourceless=[],[],[],0
        tool_rows=service.attempt_tool_rows(rows)
        # The owner is told an action ran only for a recorded change; an unknown one is said as such.
        for row in rows:
            if row['tool'] in service.LOCAL_NON_TOOL_EVENTS|{'subscription_engine'} or row['status'] not in ('running','succeeded','failed'):
                continue
            try:data=json.loads(row['detail'] or '{}')
            except (TypeError,ValueError):data={}
            data=data if isinstance(data,dict) else {}
            if row['tool'] not in called:called.append(row['tool'])
            if row['status']=='succeeded':
                evidence=data.get('evidence') if isinstance(data.get('evidence'),dict) else {}
                if data.get('scope')=='cli-native':
                    # #1308, #621: the worker's own search or page open, as its CLI reported it.
                    if not evidence.get('sources'):sourceless+=1
                    observed.append(native_observation_line(row['tool'],data,evidence))
                else:
                    observed.append(f"- {row['tool']}: {json.dumps(evidence,ensure_ascii=False)[:600]}")
            elif row['status']=='failed':
                if data.get('code')==TOOL_INCOMPLETE:incomplete.append(row['tool'])
                else:failed_codes.append(f"{row['tool']} ({data.get('code') or 'failed'})")
        # #14: the judgment reads every unsettled call with what Still observed about it: whether a later
        # call redid it or routed around it, or whether its effect is unknown.
        steps=trail_steps(tool_rows)
        failed_steps=failed_steps_text(steps)
        # #674: the calls Still recorded as having made their change; they bound the judgment's verdict and line.
        effects=recorded_effects(steps)
        # #151: which listed items this attempt opened and read through, from the recorded evidence;
        # kept whole at the end of the bounded observations, so no number of step lines drops it.
        read_state=read_state_text([(tool,data.get('evidence')) for tool,status,data in tool_rows if status=='succeeded'])
        read_state=('- '+str(orchestration._redact(read_state) or '')) if read_state else ''
        observations=observations_with_pages(observed,pages,orchestration._redact,last=read_state)
        summary='; '.join(part for part in (
            f"tools called: {', '.join(called) or 'none'}",
            f"failed: {', '.join(failed_codes)}" if failed_codes else '',
            f"started but never completed (tool_incomplete): {', '.join(incomplete)}" if incomplete else '',
            f"own web searches that reported no source URL: {sourceless}" if sourceless else '') if part)
        return observations, failed_steps, effects, summary

    def evaluate_cli_attempt(self, orchestration, answer, observations, failed_steps, *,
                             owner_needed=False, effect=False, unknown=False, outcome=None, effects=(),
                             reply_source='worker', reply_delivery='to_owner', grants=()):
        """Use the same reserved/final judgment rules for owner and peer CLI Work."""
        service=self.service
        if owner_needed:
            evaluation=OWNER_NEEDED
        elif effect or not orchestration.budget_allows(reserve=True):
            # Nothing may follow an effect, or the Work's time is short (#1418: the
            # judgment's own held turn counts here; a re-plan is checked in ``next``).  #752: the goal
            # judgment decides completion after a known effect, including an otherwise
            # successful reply. It can end the Work, never authorize replay.
            # #1445 rehearsal: a correct final answer on the last turns was left unjudged and the Work
            # ended partial; the judgment's held turn now decides a reply that looks complete too, when
            # the time left can carry one call (review P2-3: no call is started once time is short).
            budget=orchestration.budget
            try:time_left=budget.remaining() if budget is not None else FINAL_JUDGMENT_SECONDS
            except Exception:time_left=0
            evaluation=(orchestration.evaluate_answer(answer,observations,failed_steps,final=True,effects=effects,
                            reply_source=reply_source,reply_delivery=reply_delivery,grants=grants)
                        if not unknown and orchestration.may_judge()
                        and (effect or ws.has_incomplete_result(outcome) or time_left>=FINAL_JUDGMENT_SECONDS)
                        else NOT_JUDGED)
        else:
            evaluation=orchestration.evaluate_answer(answer,observations,failed_steps,effects=effects,
                reply_source=reply_source,reply_delivery=reply_delivery,grants=grants)
        return evaluation

    def _step_answered(self, orchestration, job_id, answer):
        """#2110: withdraw this Work's held press when the reply served the request without it."""
        signin=self.service.browser_signin
        row=signin.withdrawable_step(job_id)
        if row is None:return False
        from .quickstart_service import split_approval_preview
        label=row.get('label') or ''
        # #2125: the judgment reads the exact step, not what the AI that asked says about its own request.
        if orchestration.reply_needs_step(answer,split_approval_preview(label)[1] or label):return False
        return signin.withdraw_step(job_id,row)

    def orchestration_step(self, orchestration, attempt, job_id, since, *, result=None, answer='', outcome=None,
                           owner_needed=False, failed=None, unmediated=False, engine_meta=None, pages=(), reply_source='worker',
                           stall=None, local_need=False, step_pending=False):
        """Evaluate one attempt and return the next one, or None (#710).

        Direct route: the run's own #657 completion judgment, no new call.
        CLI route: one ``goal_reached`` judgment over the final answer and the
        tool evidence Still recorded for this attempt.  A raised worker
        failure is ``worker_failed``. An observed effect permits re-delegation
        only when remaining work can use replay-fenced routes (C8).
        Unknown effects and unobserved native actions cannot establish success or
        permit re-delegation.  #787: a ``browser_open`` counts as a read only
        when the call declared ``read``
        or ``navigate`` (``page_load_only``); a click, typing, a declared
        ``mutate``/``payment`` or an undeclared open stays an effect.
        #795: ``unmediated`` is an attempt whose CLI ran on the trusted-local
        profile, where Still does not confine the CLI's own tools (the same
        reason ``safe_retry`` refuses a Work recorded ``ENGINE_UNMEDIATED``).
        It is a possible effect unless the CLI's own report (``engine_meta``)
        shows it ran no host action (``cli_host_actions``).  An attempt
        Still ran confined (strict-isolated) or on the
        direct route is evaluated from its tool events alone, as before.
        #1282: ``pages`` are the attempt's latest mediated browser pages
        and bounded read results (``Capabilities.take_browser_pages``); their text joins
        the observations (``observations_with_pages``) so a reply's details
        can be checked against what the page showed.
        #1430: ``stall`` (with ``failed``) is what was observed of an attempt Still stopped for no
        progress: evaluated ``stalled``, not judged, and re-planned through ``Orchestration.next``.
        #1453: ``local_need`` is an attempt whose tool found a local authority (a folder grant)
        missing.  The judgment reads those calls as typed facts (``missing_grants``).  The attempt
        stops for the owner only when that judgment names one of them as its gap (``grant_gap``,
        recorded as ``judged``) or gave no verdict; any other verdict follows the normal path
        (delivered when reached, re-planned or delivered short when not).
        #2110: ``step_pending`` is a step approval this Work waits for, an owner prerequisite like
        ``owner_needed``.  When it is the only one and the reply is judged to serve the request, a held press
        that only looks is withdrawn if the request no longer depends on it (``_step_answered``).
        """
        service=self.service
        if orchestration is None or attempt is None or not orchestration.orchestrated:return None
        orchestration.read_snapshot = service.read_checkpoint_snapshot(job_id)
        reply_delivery=service.work_reply_delivery(service.store.job(job_id))
        if result is not None:reply_source=getattr(result,'reply_source','worker')
        # #428: a correction the owner sent while this attempt ran reaches the judgment and any re-plan,
        # not only the running worker; a steer still being judged is waited for (bounded) first.
        corrected=getattr(orchestration,'owner_corrected',None)
        if callable(corrected):
            service._await_steer_judgments(job_id)
            corrected(service.store.work_steer_texts(job_id))
        # #466: what this attempt already told the owner, so a further attempt does not say it again.
        told=getattr(orchestration,'owner_told',None)
        if callable(told):told(service.store.sent_updates(job_id))
        with service.store.db() as db:
            rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? AND id>? ORDER BY id',(job_id,since or 0)).fetchall()
        # #618 E2: the one continuation rule.  #795: a trusted-local CLI attempt whose own report shows
        # host actions ran something Still could not observe (``unaccounted``).  #170/#366: an attempt
        # that left a draft, a proposal or a missing connection waiting for the owner stops for the owner.
        host_actions=service.cli_host_actions(engine_meta) if unmediated else ()
        unaccounted=host_actions!=()
        reasons=service.continuation_reasons(job_id,'redelegate',since=since,unaccounted=unaccounted)
        unknown=ws.is_effect_unknown(outcome) or 'unknown' in reasons
        if 'owner' in reasons:owner_needed=True
        only_step=step_pending and not owner_needed
        owner_needed=owner_needed or step_pending
        from .memory_service import recalled_tool_exchanges
        recalled=service.conversation_block_for_work(job_id,recalled_tool_exchanges(service.store,job_id),budget=9000)
        from .orchestrator import EFFECT_UNKNOWN_STOP
        # #2189: an action Still could not observe also stops re-delegation, but not the outcome judgment, which
        # only ends the Work (#752) and is told of it below.
        effect=EFFECT_UNKNOWN_STOP if unknown or 'unaccounted' in reasons else 'changed' if 'effect' in reasons else False
        observations,failed_steps,effects,summary=service.attempt_observations(orchestration,rows,pages=pages)
        # #1453: only an attempt that found a local grant missing gives its judgment that fact.
        if local_need:
            from .agent_runtime import missing_grants, trail_steps
            grants=missing_grants(trail_steps(service.attempt_tool_rows(rows)))
        else:grants=()
        if read_checkpoint := service.read_checkpoint_note({'id': job_id}, include_fresh=True):
            orchestration.read_progress = read_checkpoint
            observations=read_checkpoint+'\n'+observations[:max(0,16000-len(read_checkpoint)-1)]
        if recalled:observations=recalled+'\n'+observations[:max(0,16000-len(recalled)-1)]
        # The verdict is recorded, but never makes the Work succeeded (``_settle_worker_outcome``).
        orchestration.unobserved='unaccounted' in reasons
        if orchestration.unobserved:
            unobserved=unobserved_actions_text(host_actions,orchestration._redact)
            observations=unobserved+'\n'+observations[:max(0,16000-len(unobserved)-1)]
        receipt_note = service.effect_progress_note({'id': job_id})
        effect_ledger = None
        if receipt_note:
            # #1986: the judgment reads the receipts as facts; the instructions beside them are the next worker's.
            receipts = service.effect_progress_note({'id': job_id}, evidence=True)
            observations = receipts+'\n'+observations[:max(0,16000-len(receipts)-1)]
            ledger = getattr(service.current_decision_budget(),'ledger',None)
            if (effect == 'changed' and not owner_needed and not unaccounted and ledger is not None
                    and not ledger.lapse() and service.may_continue(job_id,'effect-resume')[0]):
                # Carry the receipts into the replacement brief and fence its routes before dispatch.
                effect_ledger = ledger
                effect = False
                orchestration.continues = receipt_note

        reply_judged=served=False
        if failed is not None:
            # #1430: an attempt Still stopped for no progress is not a worker that cannot run.
            evaluation=STALLED if stall is not None else WORKER_FAILED
            failed_steps='; '.join(part for part in (failed_steps,service._redact_reason(failed) or '') if part)
            summary+='; the worker itself failed: '+(service._redact_reason(failed) or 'failed')[:200]
        elif result is not None:
            reply_judged=getattr(result,'judgment',None) is not None
            served=getattr(result,'goal_judgment',None)=='yes'
            # #820: the direct route's own outcome judgment (#657) is the one judgment.  A run that
            # asked none (ordinary conversation: no external tool ran) gets it here, as a CLI attempt
            # does (#820 review).  Only a verdict that the reply did not serve changes the run's own
            # outcome; an unavailable one keeps it.
            evaluation=orchestration.evaluate_run(result,owner_needed=owner_needed)
            # #618 E2: a question the worker asked is no owner prerequisite by itself; the one outcome
            # judgment decides whether the question serves the message (as on the CLI route).
            asked=bool((getattr(result,'report',None) or {}).get('question')) and evaluation!=OWNER_NEEDED
            if (evaluation==REACHED or asked) and getattr(result,'judgment',None) is None and not effect \
                    and orchestration.budget_allows(reserve=True):
                judged=orchestration.evaluate_answer(answer,observations,failed_steps,effects=effects,
                    reply_source=reply_source,reply_delivery=reply_delivery,grants=grants)
                reply_judged=True
                served=judged==REACHED
                if evaluation==REACHED:
                    if judged==NOT_REACHED:evaluation=NOT_REACHED
                else:evaluation=judged
        else:
            evaluation=service.evaluate_cli_attempt(orchestration,answer,observations,failed_steps,
                owner_needed=owner_needed,effect=effect,unknown=unknown,outcome=outcome,effects=effects,
                reply_source=reply_source,reply_delivery=reply_delivery,grants=grants)
        # #618 E2: an attempt that stops for a recorded owner prerequisite is still judged once (the
        # one outcome judgment always runs); the judgment is recorded, the stop stays the owner's.
        judged=None
        #: #1559: whether this attempt stops for the missing grant itself (the Work parks for it), not for
        #: another owner prerequisite it also left.  Only read when ``local_need``.
        orchestration.grant_stop=orchestration.grant_served=False
        # #1453: a direct run's success no judgment confirmed (no time left to ask) is not served.
        if local_need and evaluation==REACHED and result is not None and not reply_judged:
            evaluation=UNJUDGED
        # #1453: the missing grant is the owner's prerequisite only when the judgment named it as the
        # gap (a typed id in its ``not_done``) or gave no verdict; a shortfall for another reason
        # follows the normal path, so the owner is never asked for a folder that was not the gap.
        if local_need and (evaluation in (UNJUDGED,NOT_JUDGED)
                           or (evaluation==NOT_REACHED and ((gaps:=getattr(orchestration,'grant_gap',())) is None or gaps
                                                            # a direct run that fell short with no verdict
                                                            or (result is not None and not reply_judged)))):
            judged=NOT_REACHED if evaluation==NOT_REACHED else None
            evaluation=OWNER_NEEDED
            orchestration.grant_stop=True
        elif evaluation==OWNER_NEEDED:
            own=getattr(result,'judgment',None) if result is not None else None
            if not unknown and orchestration.may_judge() and own is None:
                # #1559: the judgment also reads the missing grants, so it can say whether one is the gap.
                judged=orchestration.evaluate_answer(answer,observations,failed_steps,final=True,effects=effects,
                    reply_source=reply_source,reply_delivery=reply_delivery,grants=grants)
            if local_need:
                # #1559: the attempt stops for another owner prerequisite (a draft, an approval, a sign-in).
                # The missing grant is also the owner's stop only on the #1453 terms: the judgment named it
                # (or gave no verdict).  A run's own judgment (direct route: ``yes``/``no``/``unavailable``,
                # #632 ``goal_judgment``) already set ``grant_gap`` (``evaluate_run``).
                ran=getattr(result,'goal_judgment',own) if own is not None else None
                verdict=judged if judged is not None else REACHED if ran=='yes' else NOT_REACHED if ran=='no' else None
                gaps=getattr(orchestration,'grant_gap',())
                orchestration.grant_stop=(verdict not in (REACHED,NOT_REACHED)
                                          or (verdict==NOT_REACHED and (gaps is None or bool(gaps))))
                orchestration.grant_served=verdict==REACHED
        # #2110: on either route, a direct run already judged complete (``REACHED``) included, the one held
        # press a judged reply did without is withdrawn.
        if (only_step and not local_need and not unknown and failed is None and evaluation in (REACHED,OWNER_NEEDED)
                and (served or judged==REACHED) and self._step_answered(orchestration,job_id,answer)):
            evaluation,judged=REACHED,None
        # #1184: give the next owner worker a bounded draft without enlarging plan history.
        following = orchestration.next(attempt,evaluation,answer=str(answer or '')[:600],
                                       failed=summary,effect=effect,judged=judged,draft=str(answer or ''),
                                       **({'stall':stall} if stall is not None else {}))
        if following is not None and effect_ledger is not None:
            from .agent_runtime import EFFECT_CONTINUATION, effect_continuation_scope
            if not effect_continuation_scope(service.store, job_id):
                with service.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if effect_ledger.lapse(db=db):
                        return None
                    detail = json.dumps({'epoch': effect_ledger.epoch})
                    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                               (job_id, EFFECT_CONTINUATION, 'claimed', detail, time.time()))
        return following
