"""What each tool call of a Work did, as recorded: hand-off and refusal marks, the effect classifier, step trails, recovery and the recorded-effect facts."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import threading

from .effect_ledger import (
    _call_target,
    _claim_target,
    _unknown_effect_targets,
    _window_sql,
    connector_change_refused,
    declared_effect,
    dispatch_call_accounted,
    dispatch_call_keys,
    EFFECT_CONTINUATION,
    effect_continuation_scope,
    effect_record_ids,
    external_effect_events,
    TARGET_PAGE,
    unknown_effect,
    unknown_effect_holds,
)
from .evidence_text import (
    INCOMPLETE_QUALIFIERS,
    QUALIFIER_NOTES,
    withheld_effect,
)
from .file_workspace import FileWorkspace
from .lookup_privacy import outbound_evidence
from .manifests import HOST_TOOLS
from .prompt_files import prompt
from .providers import ProviderError
from .runtime_shared import (
    ADVISORY_ACTIONS,
    API_ACTIONS,
    BROWSER_ACTIONS,
    CODE_ACTIONS,
    EFFECT_CHANGED,
    EFFECT_DRAFT,
    EFFECT_FREE_READS,
    EFFECT_NONE,
    EFFECT_UNKNOWN,
    HAND_OFF_ACTIONS,
    INTERNAL_STATE_ACTIONS,
    LINE_ACTIONS,
    MEMORY_ASK_WORKER_NOTE,
    memory_proposal,
    MEMORY_SAVED_WORKER_NOTE,
    OBSERVED_INPUT_ACTIONS,
    observed_page_load,
    OWNER_LOCAL_ACTIONS,
    PAGE_LOAD_EFFECTS,
    PREPARATION_ACTIONS,
    PUBLIC_TASK_UNRESOLVED,
    REVISABLE_RECORD_ACTIONS,
    SETTLED_STATES,
    split_status,
)
from .tool_definitions import READ_RESULTS_BLOCK_CHARS, READ_RESULTS_HEADER
from .work_budget import BUDGET_CODES

def not_run(exc):
 """Mark a failure Still refused before the tool ran (#1484): its record says ``ran: false``.

 Only Still's own guards mark a failure, at the place they refuse; a failure
 raised once a tool has started is never marked.  ``record_effect`` trusts the
 mark instead of lists of codes.
 """
 exc.ran=False;return exc

def ran_field(exc):
 """``{'ran': False}`` for a failure marked by ``not_run``, else nothing."""
 return {'ran':False} if getattr(exc,'ran',None) is False else {}

class _WorkReferenceReader(FileWorkspace):
 """Keep the workspace's existing validation/read split in Work error receipts."""
 def _reference(self,ref_id,relative):
  # FileWorkspace.read calls this before reading any document bytes. Reuse
  # its grant/path/size checks once; parser/read errors stay outside this guard.
  try:return super()._reference(ref_id,relative)
  except ValueError as exc:raise not_run(exc)

def not_executed(exc):
 """Mark a failure the receiving service said it did not execute (#618 E1): its record says ``executed: false``.

 The request was handed to a transport (so it is not ``not_run``: what it carried left Still), and
 the service answered with a definite refusal before execution - an HTTP status the API layer
 settles as ``rejected`` (RFC 9110 §15.5: the request was not applied; Stripe's pre-execution
 failures).  Only the transport that read that answer marks it; ``record_effect`` then classifies
 the call ``none``.
 """
 exc.executed=False;return exc

def executed_field(exc):
 """``{'executed': False}`` for a failure marked by ``not_executed``, else nothing (#618)."""
 return {'executed':False} if getattr(exc,'executed',None) is False else {}

def call_target_field(action,args):
 """``{'target': {'slot': name}}`` of an API call, recorded on each of its events (#618 E1).

 The slot an unknown effect of this call is scoped to (``unknown_effect_targets``) on a route that
 records no arguments (the CLI bridge).  The slot is the owner's configured connection name, never
 a value the call carries.  Nothing for any other action.
 """
 slot=args.get('slot') if action in API_ACTIONS and isinstance(args,dict) else None
 return {'target':{'slot':slot[:120]}} if isinstance(slot,str) and slot.strip() else {}

#: #233: whether the tool call running on this thread has handed what it carries to a transport.
_HANDOFF=threading.local()

@contextmanager
def effect_call_ref(ref):
 previous = getattr(_HANDOFF, 'effect_call_ref', None)
 _HANDOFF.effect_call_ref = ref
 try:
  yield
 finally:
  _HANDOFF.effect_call_ref = previous


def current_effect_call_ref():
 return getattr(_HANDOFF, 'effect_call_ref', None)


def handed_off():
 """Mark that the call running on this thread handed what it carries to a transport (#233).

 Called where a request leaves Still's own checks, at each outbound transport:
 a public read's network request (``Capabilities._read_network``), a browser
 navigation or input step (``BrowserSession``), an API request
 (``ApiRequests``) and a code run's sandbox (``CodeRunner``).  A call of an
 outbound action (``OUTBOUND_MATCH_ACTIONS``) that fails before any hand-off
 was refused by Still itself, so ``Capabilities.execute`` marks it
 ``not_run``: its record says ``ran: false`` and nothing it would have carried
 is listed as an attempt.  Outside a call the mark is ignored.

 The mark is the safe default: anything a transport raises after it counts
 as a possible send, including from an implementation that marks nothing.
 Checks a transport makes before it sends mark their own refusals ``not_run``
 where they raise (an unavailable search provider, the public page reader's
 checks before its first request, the lookup arguments ``LocalTools`` refuses).
 """
 _HANDOFF.reached=True

def refused_before_hand_off(execute):
 """``Capabilities.execute``, marking a call refused before its transport ``not_run`` (#233, #618).

 Entering ``execute`` is not dispatch: a call of an action whose transport
 marks its hand-off (``HAND_OFF_ACTIONS``) that fails before it was handed to
 a transport (``handed_off``) - a page outside the Work's scope, no browser,
 a weather call without a place, an API call refused before sending, a code
 run that never started, a click held for an approval or refused by the step
 budget, the Work's Stop or deadline, a missing page or an invalid effect -
 was refused by Still, so its record says ``ran: false``.
 """
 def run(self,name,args):
  outbound=(self.tools.get(name) or {}).get('host_action') in HAND_OFF_ACTIONS
  previous=getattr(_HANDOFF,'reached',None);_HANDOFF.reached=False
  try:return execute(self,name,args)
  except Exception as exc:
   if outbound and not _HANDOFF.reached:not_run(exc)
   raise
  finally:_HANDOFF.reached=previous
 run.__name__,run.__qualname__,run.__doc__=execute.__name__,execute.__qualname__,execute.__doc__ or run.__doc__
 return run

#: #1600: characters of this process's outside results kept for the owner-skill copy check.
OUTSIDE_TEXT_CHARS=2_000_000

def result_strings(value):
 """Every string inside a tool result (dicts, lists and tuples walked)."""
 if isinstance(value,str):yield value
 elif isinstance(value,dict):
  for item in value.values():yield from result_strings(item)
 elif isinstance(value,(list,tuple)):
  for item in value:yield from result_strings(item)

def keep_outside_text(capabilities,result):
 """#1600: the text of a result Still marked as outside content, kept in this process (bounded, oldest first out).

 Whatever the tool (a page, a mail, a package tool, a peer agent or specialist reply), so
 ``skill_save`` can refuse a method that copies it (C17 case 3).
 """
 kept=getattr(capabilities,'_outside_texts',None)
 if not isinstance(kept,list):return
 kept.extend(text for text in result_strings(result) if text)
 while len(kept)>1 and sum(map(len,kept))>OUTSIDE_TEXT_CHARS:kept.pop(0)

def read_result_label(store,row):
 """Label a kept read with the tool, time, source kind and any address and title."""
 from .current_context import redact_known_secrets
 stamp=datetime.fromtimestamp(row['created'],timezone.utc).isoformat(timespec='seconds')
 fields=[row['tool'],stamp,row['source_kind']]
 fields.extend(' '.join(redact_known_secrets(store,value).split())
               for value in (row['page_url'],row['page_title']) if value)
 return ' · '.join(fields)

def unique_read_results(rows):
 """Keep the newest row for each tool and page address in a newest-first snapshot."""
 seen=set()
 for row in rows:
  if row['page_url']:
   key=(row['tool'],row['page_url'])
   if key in seen:continue
   seen.add(key)
  yield row

def read_result_page(row):
 tool=row['tool']
 return (row['page_url'] or f"{tool}:{row['id']}",row['page_title'] or f'{tool} result',row['excerpt'])

def earlier_read_pages(store,rows):
 """Render the earlier kept reads in the page format shared by both judgments."""
 from .current_context import redact_known_secrets
 return tuple(tuple(redact_known_secrets(store,part) for part in read_result_page(row))
              for row in unique_read_results(rows))

def read_results_block(store,rows,*,limit=READ_RESULTS_BLOCK_CHARS,header=READ_RESULTS_HEADER):
 """Bound the recalled sources, starting with the newest result."""
 from .current_context import redact_known_secrets
 block=header
 count=0
 for row in rows:
  label='\n\n- '+read_result_label(store,row)+'\n'
  room=limit-len(block)-len(label)
  if room<=0:break
  block+=label+redact_known_secrets(store,row['excerpt'])[:room]
  count+=1
 return (block,count) if count else ('',0)

def attempted_outbound(capabilities,action,args,exc):
 """A failed dispatched call's deferred-audit marker and cheap destination (#820).

 A call that failed once it was handed to a transport may have carried them
 out before the failure; a ``browser_open`` also keeps the host it was sent
 to (#233), since the browser may have contacted it.  Nothing for a call Still
 refused before anything left (``ran: false``).
 """
 if not action or ran_field(exc):return {}
 found=outbound_evidence(capabilities,action,args,{'destinations':getattr(exc,'download_destinations',[])})
 return {key:found[key] for key in ('destination','landed','outbound_comparison','contacted','sources') if found.get(key)}

def observed_field(exc):
 """``{'observed_step': ...}`` of a click or typing step that failed after Still observed it (#1496), else nothing.

 What the browser worker saw of the step (a non-GET form submission started, an owner
 approval spent), as a finished step's result carries it (``browser_session.observe_step``).
 """
 seen=observed_value(getattr(exc,'observed_step',None))
 return {'observed_step':seen} if seen else {}

def observed_value(seen):
 """A well-formed ``observed_step`` (``posted`` known, ``approved`` only when true), else None (#1496)."""
 if isinstance(seen,dict) and isinstance(seen.get('posted'),bool):
  return {'posted':seen['posted'],'approved':seen.get('approved') is True}
 return None


def browser_step_rows(db, ids, *, after=None):
 """#1382: ``[(row id, job id, action, effect class, detail, host)]`` of each browser call these Works ended succeeded.

 The call's own terminal record is its receipt; its class is the one rule (``record_effect``) and its host the
 page host Still recorded for it (``_call_target``, as an unknown browser effect is scoped), ``''`` when none
 was kept.  ``after`` keeps only records written after that row id.
 """
 ids=list(ids)
 if not ids:return []
 marks=','.join('?' for _ in BROWSER_ACTIONS)
 rows=db.execute("SELECT id,job_id,tool,detail FROM tool_events WHERE job_id IN ("+','.join('?' for _ in ids)+") "
                 "AND status='succeeded' AND id>? AND (tool IN ("+marks+") OR json_extract(detail,'$.host_action') IN ("+marks+")) "
                 "ORDER BY id",[*ids,after if isinstance(after,int) else 0,*BROWSER_ACTIONS,*BROWSER_ACTIONS]).fetchall()
 out=[]
 for row in rows:
  try:detail=json.loads(row['detail'] or '{}')
  except (TypeError,ValueError):continue
  if not isinstance(detail,dict):continue
  action=detail.get('host_action') or row['tool']
  if action not in BROWSER_ACTIONS:continue
  target=_call_target(action,detail)
  host=target[1] if target and target[0]==TARGET_PAGE else ''
  out.append((row['id'],row['job_id'],action,record_effect(action,detail,'succeeded'),detail,host))
 return out


def work_state_change_short(store, work_id, steps):
 """Account for reconciled calls before the ordinary completion judgment.

 A not-applied receipt leaves work outstanding until a later dispatch is
 observed. The goal judgment still checks what that later dispatch achieved.
 A connector change Still refused unsent (#1271) leaves it outstanding too.
 """
 if connector_change_refused(store, work_id):return True
 observed, _ = external_effect_events(store, work_id)
 not_applied = [(event,row) for event,row in observed if row.get('resolution') == 'not-applied']
 latest_change = max((event for event,row in observed if row.get('resolution') != 'not-applied'), default=0)
 if any(event > latest_change for event,_ in not_applied):
  return True
 applied = [(event,row) for event,row in observed if row.get('resolution') == 'applied']
 return state_change_short(steps, reconciled=dispatch_call_keys(applied + not_applied, ()))


def unknown_effect_targets(store, work_id, *, include_claims=True):
 """The targets in this effect scope whose effect is unknown (#618 E1).

 Unknown is scoped to the call that has no definite answer (Temporal/Restate/DBOS: uncertainty
 is per activity or step): an unresolved dispatch claim's slot or connection, and each call
 ``record_effect`` classifies ``unknown`` with its target (``_call_target``).  ``None`` stands for
 an unknown Still cannot scope (an unnamed target, or one of Still's own records carrying it).
 """
 with store.db() as db:
  observed,claims=external_effect_events(store,work_id,db=db)
  calls,unscoped=_effect_call_history(db,work_id)
 return _unknown_effect_targets(observed,claims,calls,unscoped,include_claims=include_claims)


def _effect_call_history(db,work_id):
 """Classify recorded calls once per Work, preserving running-event target fields."""
 return effect_call_history_of(db,effect_record_ids(db,work_id))

def effect_call_history_of(db,ids,*,window=None):
 """``_effect_call_history`` over the given Works and check records (#1252: every Work of one line), within ``window``."""
 ids=list(ids)
 if not ids:return [],[]
 bound,params=_window_sql(window)
 rows=db.execute("SELECT job_id,tool,status,detail FROM tool_events WHERE job_id IN ("+','.join('?' for _ in ids)+")"+bound+" ORDER BY id",
                 [*ids,*params])
 calls,arguments,unscoped={},{},[]
 for row in rows:
  try:detail=json.loads(row['detail'] or '{}')
  except (TypeError,ValueError):detail=None
  if not isinstance(detail,dict):
   unscoped.append(None);continue
  if row['tool'] in EFFECT_LEDGER_TOOLS:continue
  if not (detail.get('call_id') or detail.get('host_action')):
   # Still's own records (a CLI turn, bookkeeping): an unknown they carry cannot be scoped.
   if unknown_effect(detail):unscoped.append(None)
   continue
  key=(row['job_id'],detail.get('scope'),detail.get('call_id'))
  if row['status']=='running':
   for field in ('arguments','target'):
    if field in detail:arguments[(key,field)]=detail[field]
  else:
   detail={**{field:arguments[(key,field)] for field in ('arguments','target') if (key,field) in arguments},**detail}
  calls.setdefault(row['job_id'],[]).append((row['tool'],row['status'],detail))
 return [(job_id,*call) for job_id,rows in calls.items() for call in call_effects(rows,with_detail=True)],unscoped


def effect_mutation_refusal(db,store,work_id,target=None,*,replay_keys=(),dispatches=None,approved_next=False,logical_action=None,
                            page_load=False):
 """Fence mutations using the Work's receipts and recorded browser outcomes.

 API and code-run share the API broker's replay keys. Connectors have their own
 keys. A different key in the same namespace can proceed through its normal
 authority checks. A different namespace requires an exact owner approval
 after all unknown outcomes have been resolved.
 Browser steps have no durable replay key, so their existing step guards are
 usable only within the current browser attempt. Keyed callers check inside
 the transaction reserving their dispatch.

 #1401: ``page_load`` is a ``browser_open`` declared ``read``/``navigate`` (``BrowserSession.open``):
 a URL navigation that presses and types nothing (RFC 9110 §9.2.1 safe method).  On the page route
 it is not held by a browser change another Work of the lineage made, so a later run can read the
 site back; an unknown effect, a replay and a keyed receipt still hold it, and every press, typing,
 held or self-set submit and payment keeps this rule without ``page_load``.
 """
 observed,pending=external_effect_events(store,work_id,db=db) if dispatches is None else dispatches
 carried=effect_continuation_scope(store,work_id,db=db,dispatches=(observed,pending))
 if target is None:
  # Existing restrictions on settings drafts and other unkeyed capabilities.
  return 'effect_unknown' if pending else 'effect_route_unavailable' if carried else None
 changes=[receipt for _,receipt in observed if receipt.get('resolution')!='not-applied']
 route=target[0]
 calls,unscoped=_effect_call_history(db,work_id)
 browser_changes=[(job_id,status) for job_id,action,effect,status,_ in calls
                  if action in BROWSER_ACTIONS and effect==EFFECT_CHANGED]
 targets=_unknown_effect_targets(observed,pending,calls,unscoped)
 if (targets and (changes or carried or browser_changes or route==TARGET_PAGE)
     or unknown_effect_holds(targets,target)
     or route!=TARGET_PAGE and any(status=='running' for _,status in browser_changes)):
  return 'effect_unknown'
 # #1203 (owner decision 2026-11-25): a request the service's own status read reconciled as not applied may be
 # sent again unchanged (RFC 9110 §9.2.2: retry what is known not applied).  The retry is a dispatch of
 # its own, with its own receipt and approval; an unknown or applied receipt still holds the request.
 if any((receipt.get('input_digest') in replay_keys
         or (logical_action and receipt.get('logical_action_digest')==logical_action))
        and (old_target:=_claim_target(receipt)) and old_target[0]==route
        and not (receipt.get('resolution')=='not-applied' and receipt.get('read_digest'))
        for _,receipt in (*observed,*pending)):
  return 'effect_replayed'
 if not approved_next and any((old_target:=_claim_target(receipt)) is None or old_target[0]!=route for receipt in changes):
  return 'effect_route_unavailable'
 # A not-applied receipt clears only its own hold, even in a browser continuation.
 released=page_load and route==TARGET_PAGE
 if (any(route!=TARGET_PAGE or job_id!=work_id and not released for job_id,_ in browser_changes)
     or route==TARGET_PAGE and carried and (changes or not released and (browser_changes or not observed))):
  return 'effect_route_unavailable'
 return None


def page_load_only(action,detail,status=None):
 """Whether one recorded call only loaded a page: a ``browser_open`` declared ``read``/``navigate`` (#787).

 ``detail`` is the call's recorded event detail.  ``browser_open`` qualifies
 on its declaration: it navigates by URL and submits nothing and presses
 nothing; so does a click Still ran as opening the link's address (#971).  #899: a click or typing step qualifies on its declaration while it
 runs (``status`` ``running``), and once it ``succeeded`` only when its
 evidence shows Still observed no non-GET form submission and no spent owner
 approval (``browser_session.observe_step``); #1496: a step that timed out, on the
 same observation carried by its failure record.  An unobserved or status-less one
 stays an effect.
 """
 if not isinstance(detail,dict):return False
 value=detail.get('declared_effect')
 declared=isinstance(value,str) and value in PAGE_LOAD_EFFECTS
 if action in OBSERVED_INPUT_ACTIONS:
  if not declared:return False
  if status=='running':return True
  evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
  # #1496: a step that timed out carries the same observation on its failure record.
  # #971: a link press run as opening its address (``link_opened``) is a browser_open of it.
  if status=='succeeded' and evidence.get('link_opened') is True:return True
  seen=evidence.get('observed_step') if status=='succeeded' else detail.get('observed_step') if status=='failed' else None
  return isinstance(seen,dict) and seen.get('posted') is False and seen.get('approved') is False
 # #1216: an API call Still classified read/navigate (a GET/HEAD) changed nothing either.
 if action not in ('browser_open',*API_ACTIONS):return False
 return declared

def classify_failure(exc,action=None):
 """``(code, retry, effect)`` of one failed tool attempt (#607 AX-06).

 ``retry`` is ``transient`` (an effect-free read may be retried once within
 the shared budget), ``permanent`` (re-plan; never the same call),
 ``needs_setup`` (owner connection/grant), ``owner`` (#1660: a refusal typed ``waits_for_owner``
 that only the owner's own words lift; another attempt meets it again), ``budget`` (the Work's Stop,
 deadline or caps) or ``never`` (an effect may have happened: reconcile, do
 not replay).  ``effect`` is ``none`` or ``unknown``; a typed ``effect``
 attribute (Calendar errors) wins.  Nothing here grants a retry to a write.
 #618 E1: a call Still refused before any hand-off (``not_run``) has effect ``none`` even when
 the refusal names an earlier call's unknown effect: this call sent nothing.
 """
 code=getattr(exc,'code',None)
 if getattr(exc,'effect',None)=='unknown':
  return 'effect_unknown','never','none' if getattr(exc,'ran',None) is False else 'unknown'
 if not code and isinstance(exc,ValueError):
  # Still's own fixed #605 refusals: the owner must supply words.
  if str(exc)==PUBLIC_TASK_UNRESOLVED:code='input_required'
 if code in BUDGET_CODES:return code,'budget','none'
 if code=='needs_setup':return code,'needs_setup','none'
 if isinstance(code,str) and code and getattr(exc,'waits_for_owner',False) is True:return code,'owner','none'
 if isinstance(code,str) and code:return code,'permanent','none'
 status=getattr(exc,'status',None) if isinstance(exc,ProviderError) else None
 transient=(isinstance(exc,(TimeoutError,ConnectionError)) or (isinstance(exc,OSError) and not isinstance(exc,FileNotFoundError))
            or (isinstance(exc,ProviderError) and (status in (None,'timeout',429) or (isinstance(status,int) and status>=500))))
 if transient:
  return 'transient_failure',('transient' if action in EFFECT_FREE_READS else 'permanent'),'none'
 return ('provider_error' if isinstance(exc,ProviderError) else 'tool_failed'),'permanent','none'

def recovered(trail):
 """Whether a Work with failed attempts recovered to a fully satisfied result.

 ``trail`` is the ordered ``(host_action, state)`` of every validated
 attempt; state is ``succeeded``, ``failed``, ``missed`` (#1276, a browser
 step declared read/navigate that Still did not run), ``exhausted``,
 ``withheld`` or ``incomplete``.  True only when every failure was an effect-free read, a
 read succeeded after the last failure, and nothing was withheld, left
 incomplete or cut off by the budget (owner Q2 + refinement 3).  Failed
 attempts stay in the durable tool events either way.
 """
 failures=[index for index,(_action,state) in enumerate(trail) if state not in SETTLED_STATES]
 if not failures:return False
 if any(state in ('withheld','incomplete','exhausted') for _action,state in trail):return False
 if any(state=='failed' and action not in EFFECT_FREE_READS for action,state in trail):return False
 # #1276: a ``missed`` browser step ran nothing; it recovers like a failed read.
 return any(state=='succeeded' and action in EFFECT_FREE_READS for action,state in trail[failures[-1]+1:])

#: #999: owner messages handed to a running Work reach its worker with the next tool result.
STEER_EVENT='owner_steer'
STEER_LEAD=('The owner sent this while you are working on the current request. Give one reply that covers '
            'the whole request with this taken into account:')
#: #308 S1: the reply a steer continuation's worker reads as context; it was never sent.
STEER_DRAFT_LEAD=('Your earlier reply to this request, written before the message above and not sent to the '
                  'owner (context only; do not mention it):')
STEER_DRAFT_CHARS=6000


def steer_note(texts, draft=''):
 """The owner steers as the worker reads them, then (#308 S1) the unsent earlier reply, if any."""
 note=STEER_LEAD+'\n'+'\n'.join('- '+text for text in texts)
 draft=str(draft or '').strip()
 return note+('\n\n'+STEER_DRAFT_LEAD+'\n'+draft[:STEER_DRAFT_CHARS] if draft else '')


def claim_owner_steers(store, job_id, record=None, *, ledger=None):
 """The owner steers this Work's worker has not seen yet, as one message, or None (#999).

 Claiming marks them handed over, so each reaches the worker once; ``record``
 adds a content-free Evidence event for the handover.
 """
 claim=getattr(store,'claim_steers',None)
 if not callable(claim) or not isinstance(job_id,str):return None
 try:texts=claim(job_id,ledger=ledger)
 except Exception:return None
 if not texts:return None
 if record:record(STEER_EVENT,'delivered',json.dumps({'count':len(texts)}))
 return steer_note(texts)


#: #1801: what a call left unrun because an owner steer arrived before it returns to the worker.
STEER_FIRST_CODE='owner_steer_first'
STEER_FIRST_TEXT=('Not run: the owner sent a message (below) before this call. Read it and decide again '
                  'whether to make this call, change it or drop it.')


def steer_before_effect(store, job_id, action, args, record=None, *, ledger=None):
 """The owner steers waiting before a call that may change state, claimed as one message, or None (#1801).

 Calls that cannot change anything (``effect_free_call`` on the call's own declaration) never
 wait for a steer; they keep running and the steer rides on the next result as before (#999).
 A read-only look first, so a batch with no steer takes no write lock (as ``bounded_execution``'s
 session steering does).
 """
 if not isinstance(job_id,str) or effect_free_call(action,declared_effect(action,args if isinstance(args,dict) else {}),'running'):
  return None
 waiting=getattr(store,'unanswered_steers',None)
 try:
  if callable(waiting) and not waiting(job_id,0):return None
 except Exception:return None
 return claim_owner_steers(store,job_id,record,ledger=ledger)


def _planned_call(capabilities, function):
 """``(host_action, args)`` of an offered tool call whose arguments parse, else None (#1801).

 An unknown tool or unparseable arguments never reach a tool, so no steer waits for them.
 """
 name=function.get('name') if isinstance(function,dict) else None
 tool=capabilities.tools.get(name) if isinstance(name,str) else None
 if not isinstance(tool,dict) or not tool.get('host_action'):return None
 try:args=json.loads(function.get('arguments') or '{}')
 except (TypeError,ValueError):return None
 if not isinstance(args,dict):return None
 return tool['host_action'],split_status(args)[0]


def steer_first_result(call_id=None):
 """The tool result of a call left unrun for an owner steer (#1801): Still refused it, nothing ran."""
 return {**({'ref':call_id} if call_id else {}),'error':STEER_FIRST_TEXT,'code':STEER_FIRST_CODE,
         'retry':'permanent','effect':'none','ran':False}


def worker_result(action, result):
 """The tool result as the worker reads it (#836, #918).

 A ``save_memory`` held as a pending MemoryCandidate reaches the worker only
 as the value and ``MEMORY_ASK_WORKER_NOTE``; one the owner's worker saved at
 once (``auto_saved``) as the value, the key, whether it replaced a previous
 value and ``MEMORY_SAVED_WORKER_NOTE``.  Still keeps the full result (ids,
 digests, refusal reason) for its own Evidence and trail.  Every other
 result is unchanged.
 """
 if action in CODE_ACTIONS and isinstance(result,dict) and 'check_proof' in result:
  return {key:value for key,value in result.items() if key!='check_proof'}
 if memory_proposal(action,result):
  return {'remembered':False,'content':result.get('content'),'next':MEMORY_ASK_WORKER_NOTE}
 if action=='save_memory' and isinstance(result,dict) and result.get('auto_saved') and result.get('state')=='current':
  return {'remembered':True,'memory_key':result.get('memory_key'),'content':result.get('content'),
          'replaced_previous':bool(result.get('supersedes')),
          'next':MEMORY_SAVED_WORKER_NOTE+(' '+result['owner_notice'] if result.get('owner_notice') else '')}
 return result

#: #1276: the browser failures that mean the target could not be acted on (changed, covered or gone).
#: #1472 (live): several elements matched, so nothing was pressed either.
UNRUN_TARGET_CODES=frozenset({'target_unavailable','target_not_found','ambiguous_target'})

def unrun_page_step(action, detail):
 """Whether a failed call was a browser step declared ``read``/``navigate`` that Still refused before running (#1276).

 Only a target Still could not act on (``UNRUN_TARGET_CODES``) with
 ``effect: none``: nothing was pressed, typed or sent, so like an
 effect-free read that missed it changed nothing.  A ``mutate`` or
 ``payment`` declaration, any other effect, and every other code - an
 approval or a guard refusal above all (#752 review P1) - stay a failed
 state change.
 """
 value=detail.get('declared_effect') if isinstance(detail,dict) else None
 return (action in BROWSER_ACTIONS and isinstance(value,str) and value in PAGE_LOAD_EFFECTS
         and detail.get('effect')=='none' and detail.get('code') in UNRUN_TARGET_CODES)

# --- HARDEN-GENERIC-01 part 2 (#1445): one effect classifier --------------------------------

def revisable_preparation(store,preparation_id):
 """``{'state', 'line_piece'?}`` when the current Work can still revise this preparation in place, else None.

 It follows the scheduler's own rule (#1170 review): an inactive row is gone (a replacement cancels the
 row it replaces); a line's next piece is revised by scheduling it again (one child per run,
 ``piece_of``) while it is still scheduled, since ``schedule_piece`` refuses ``replaces``; any other row only when it was accepted
 and not set up by a daily-plan run, because ``preparation_scheduler`` refuses a replacement from a
 proposal or a plan run (``replace_not_allowed``).
 """
 from .preparations import ACTIVE_STATES,ACCEPTED_DAY_PLAN,STATE_SCHEDULED
 if not isinstance(preparation_id,str) or not preparation_id:return None
 try:
  with store.db() as db:
   row=db.execute('SELECT state,piece_of,accepted_by FROM preparations WHERE id=?',(preparation_id,)).fetchone()
 except __import__("sqlite3").OperationalError:
  return None
 if not row or row['state'] not in ACTIVE_STATES:return None
 # ``_piece_admission`` updates an existing piece only while it is still scheduled (``line_piece_exists``).
 if row['piece_of']:return {'state':row['state'],'line_piece':True} if row['state']==STATE_SCHEDULED else None
 if row['accepted_by'] in (None,ACCEPTED_DAY_PLAN):return None
 return {'state':row['state']}

def record_fact(store,action,evidence):
 """The current facts of the Still record one succeeded call named, in any state, or None (#1167).

 Still's own store is the authoritative reconciliation of its own record (RFC 9110 §9.2.2; the OpenAI
 Agents SDK's "retry only after authoritative reconciliation"), whatever became of it since: revisable,
 replaced, delivered, cancelled, stopped or deleted (``state: deleted``).  The next attempt reads that
 state in its brief; no Still record is fenced (C17: a duplicate of a cancellable Still record is none of
 its three cases; a real order or payment stays guarded at its own call).  None only for a row the Work
 has no authority to revise (``revisable_preparation``: a daily-plan row, an unaccepted proposal).
 """
 from .preparations import ACCEPTED_DAY_PLAN,iso
 from .current_context import redact_known_secrets
 evidence=evidence if isinstance(evidence,dict) else {}
 if action in LINE_ACTIONS:
  ident=evidence.get('line_id')
  if not isinstance(ident,str) or not ident:return None
  from .entrusted_lines import EntrustedLines,LineRefusal,line_id_of
  try:brief=EntrustedLines(store).current(line_id_of(ident))
  except (LineRefusal,__import__("sqlite3").OperationalError):brief=None
  if not brief:return {'line_id':ident,'state':'deleted'}
  return {'line_id':ident,'state':brief.get('state'),**({'version':brief['version']} if isinstance(brief.get('version'),int) else {}),
          **(revisable_line(store,ident) or {})}
 ident=evidence.get('preparation_id')
 if not isinstance(ident,str) or not ident:return None
 try:
  with store.db() as db:
   row=db.execute('SELECT state,piece_of,accepted_by,title_text,due_at,timezone,recurrence FROM preparations WHERE id=?',
                  (ident,)).fetchone()
 except __import__("sqlite3").OperationalError:
  row=None
 if not row:return {'preparation_id':ident,'state':'deleted'}
 if not row['piece_of'] and row['accepted_by'] in (None,ACCEPTED_DAY_PLAN):return None
 fact={'preparation_id':ident,'state':row['state'],'due':iso(row['due_at'],row['timezone']),'recurrence':row['recurrence'] or 'none'}
 # The owner-facing card title, never the run's goal (#1170): bounded and with stored secrets out.
 if row['title_text']:fact['title']=redact_known_secrets(store,str(row['title_text']))[:120]
 return {**fact,**(revisable_preparation(store,ident) or {})}

def revisable_line(store,line_id):
 """``{'state', 'version'}`` when this entrusted line can still be revised in place, else None (#1170 review).

 ``entrusted_line revise`` refuses a stopped line (``line_stopped``); restarting it is the owner's own
 separate operation, so a stopped, forgotten or unreadable line is no record to revise.
 """
 from .entrusted_lines import EntrustedLines,LineRefusal,STATE_ACTIVE,line_id_of
 if not isinstance(line_id,str) or not line_id:return None
 try:brief=EntrustedLines(store).current(line_id_of(line_id))
 except (LineRefusal,__import__("sqlite3").OperationalError):return None
 if not brief or brief.get('state')!=STATE_ACTIVE:return None
 return {'state':STATE_ACTIVE,**({'version':brief['version']} if isinstance(brief.get('version'),int) else {})}

def revising_work(service,work_id):
 """Whether ``work_id`` is a Work whose re-delegation revises its own records in place (#1170).

 Only the owner's own typed Work: there the scheduler accepts ``replaces`` and a line revision on the
 owner's words.  A scheduled run, a steered run or a line's run has narrower rules (its own row only,
 one piece per run, bookkeeping receipts), so its records keep stopping re-delegation.
 """
 try:job=service.store.job(work_id)
 except Exception:return False
 return bool(job) and bool(service.owner_typed_work(job))

def replaced_preparations(rows):
 """The preparation ids a later call of the same Work named in ``replaces`` (#1170 review).

 ``rows`` are ``(tool, status, detail)``; the argument is on the call's running record.  A replacement
 cancels the row it replaces, so that row's call is carried on by the replacing call, which is
 classified on its own.
 """
 named=set()
 for tool,_status,detail in rows:
  detail=detail if isinstance(detail,dict) else {}
  if (detail.get('host_action') or tool) not in PREPARATION_ACTIONS:continue
  arguments=detail.get('arguments') if isinstance(detail.get('arguments'),dict) else {}
  if isinstance(arguments.get('replaces'),str) and arguments['replaces']:named.add(arguments['replaces'])
 return frozenset(named)

def revisable_record(action,status,detail=None,store=None,replaced=frozenset()):
 """Whether one ``changed`` call is a record a re-delegation of the same Work carries forward (#1170, #1167).

 With ``store``, Still must hold the facts of that record (``record_fact``, any state, deleted included),
 or a later call of the same Work replaced it (``replaced``), which is judged by itself.
 """
 if action not in REVISABLE_RECORD_ACTIONS or status!='succeeded':return False
 if store is None:return True
 evidence=(detail or {}).get('evidence') if isinstance((detail or {}).get('evidence'),dict) else {}
 if action in PREPARATION_ACTIONS and evidence.get('preparation_id') in replaced:return True
 return record_fact(store,action,evidence) is not None

def revisable_record_note(store,work_id):
 """The records this Work's attempts set up, with their current facts, as host facts, or '' (#1170, #1167).

 Read from the Work's own succeeded calls and Still's store: identifiers, current states (``deleted`` for
 a record that is gone), schedules and card titles, never their goals or rules.
 """
 with store.db() as db:
  # Every call of the Work: a manifest may expose either action under another tool id, and only
  # ``call_effects`` resolves the recorded ``host_action`` (#1170 review).
  rows=db.execute('SELECT tool,status,detail FROM tool_events WHERE job_id=? ORDER BY id',(work_id,)).fetchall()
 calls=[]
 for row in rows:
  try:detail=json.loads(row['detail'] or '{}')
  except (TypeError,ValueError):continue
  calls.append((row['tool'],row['status'],detail if isinstance(detail,dict) else {}))
 facts,seen=[],set()
 for action,effect,status,detail in call_effects(calls,with_detail=True):
  if effect!=EFFECT_CHANGED or not revisable_record(action,status):continue
  evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
  fields=(('preparation_id','kind','state','due','recurrence') if action in PREPARATION_ACTIONS
          else ('line_id','version','state'))
  fact={key:evidence[key] for key in fields if isinstance(evidence.get(key),(str,int,float))}
  ident=fact.get('preparation_id') or fact.get('line_id')
  if not ident:continue
  fact={'tool':action,**fact}
  if ident in seen:facts=[item for item in facts if (item.get('preparation_id') or item.get('line_id'))!=ident]
  seen.add(ident);facts.append(fact)
 current=[]
 for fact in facts:
  now=record_fact(store,fact['tool'],fact)
  if now is None:continue
  current.append({**fact,**now})
 facts=current
 return prompt('revisable_records')+'\n'+json.dumps(facts[-12:],ensure_ascii=False) if facts else ''

def record_effect(action,detail,status):
 """The effect class of one recorded tool call (#1445, #618 E1): the one rule every consumer applies.

 In this order (RFC 9110 §9.2: retry only what is known not applied; MCP ToolAnnotations
 semantics on Still's own declaration; Stripe's pre-execution vs indeterminate failures):

 - ``none`` when the call was never handed to a transport (Still refused it: ``ran: false``),
   whatever its failure named, even an earlier call's unknown effect;
 - ``none`` for an owner-local write (``OWNER_LOCAL_ACTIONS``);
 - ``none`` when the service answered that it did not execute it (``executed: false``: a
   pre-execution refusal the API layer settles as ``rejected``);
 - ``none`` for a declared read-only action, a page load, or a click/typing step declared
   ``read``/``navigate`` that Still observed starting no submission and spending no approval;
 - ``unknown`` when it was handed off and got no definite answer - for that call only;
 - ``draft`` for a settings draft that waits for the owner's confirmation;
 - ``changed`` for anything else: a definite success or a definite failure after execution,
   and every action this rule does not know (an AgentPackage tool too).

 Every continuation (re-delegation, resume, retry, parking, steer, budget-continue) reads these
 classes through one rule (``AgentService.continuation_reasons``).
 """
 from .api_requests import PRE_DISPATCH_CODES
 detail=detail if isinstance(detail,dict) else {}
 # #1484/#618: Still refused the call before it was handed to a transport (a guard, the budget,
 # an approval wait, a closed relay): nothing left, so nothing is unknown about it.
 if status=='failed' and detail.get('ran') is False:return EFFECT_NONE
 if action in OWNER_LOCAL_ACTIONS:return EFFECT_NONE
 # #618: handed off, and the service answered that it did not execute the request.
 if status=='failed' and detail.get('executed') is False:return EFFECT_NONE
 if effect_free_call(action,detail,status):return EFFECT_NONE
 if unknown_effect(detail):return EFFECT_UNKNOWN
 if status=='failed':
  if action in API_ACTIONS and detail.get('code') in PRE_DISPATCH_CODES:return EFFECT_NONE
  if action=='settings_change' and detail.get('code')=='settings_refused' and detail.get('effect')=='none':return EFFECT_NONE
 # #182: a result save that found a folder grant missing wrote nothing; the Work may park for that grant.
 if action=='save_result' and status=='succeeded':
  evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
  # Any save that reports saved: false (setup needed, a replay, a detached or missing earlier result) wrote no file.
  if evidence.get('saved') is False:return EFFECT_NONE
 if action=='settings_change' and status in ('succeeded','failed'):
  # The direct route records a draft that stops for the owner as a failed step; the CLI route as succeeded.
  evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
  if evidence.get('applied') is False and evidence.get('requires_owner_confirmation'):return EFFECT_DRAFT
  # #619: a scheduled run's change was checked and nothing was drafted or applied.
  if evidence.get('applied') is False and evidence.get('unattended') is True:return EFFECT_NONE
 if action=='connector_read' and detail.get('effect')=='none':return EFFECT_NONE
 return EFFECT_CHANGED

def effect_free_call(action,detail,status):
 """Whether Still's own records of one call show it could change nothing, whatever it was for (#630).

 The part of ``record_effect`` that reads what the call is, not whether it ran: an effect-free
 read or internal bookkeeping (``manifests.HOST_TOOLS``), a page load (``page_load_only``: a
 ``browser_open`` by its declaration, an API call by the effect Still applies from its method), a
 click or typing step declared ``read``/``navigate`` that Still observed starting no submission and
 spending no approval, and a read-declared step whose target Still could not act on
 (``unrun_page_step``).  ``ran: false``, ``executed: false``, an owner-local write and a failure's
 ``effect: none`` are not this: a refused write records them too.  An unknown effect never is.
 """
 detail=detail if isinstance(detail,dict) else {}
 if action in OBSERVED_INPUT_ACTIONS and status=='failed' and observed_page_load(detail):return True
 if unknown_effect(detail):return False
 if action in BROWSER_ACTIONS:
  evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
  seen=detail.get('observed_step') if status=='failed' else evidence.get('observed_step')
  if isinstance(seen,dict) and (seen.get('posted') is True or seen.get('approved') is True):return False
 # A browser_open is a read only by its declaration (#787): page_load_only decides it below.
 # #1456: a code run that sent an owner-approved state-changing request changed something.
 if action in CODE_ACTIONS and isinstance(detail.get('evidence'),dict) and detail['evidence'].get('effects'):return False
 if action in EFFECT_FREE_READS-{'browser_open'} or action in INTERNAL_STATE_ACTIONS:return True
 # #1163: a listing or lookup of a write tool (``HostTool.read_operations``), as Still recorded it.
 if getattr(HOST_TOOLS.get(action),'read_operations',None) and detail.get('declared_effect')=='read':return True
 if page_load_only(action,detail,status):return True
 return status=='failed' and unrun_page_step(action,detail)

def call_effects(rows,with_detail=False):
 """``[(action, effect class, status)]``, one per tool call of recorded rows (#1445).

 ``rows`` are ``(tool, status, detail)``.  A running record and its terminal record (same
 ``scope``/``call_id``) are one call, classified by the terminal record: what the call turned out
 to be, not what it might have been while running.  A call still running is classified as it
 runs (a declared page load stays ``none``; anything else is ``changed``).  Records without a
 call id are classified one by one.  ``with_detail`` adds the classified record as a fourth item.
 """
 entries,calls=[],{}
 for tool,status,detail in rows:
  detail=detail if isinstance(detail,dict) else {}
  action=detail.get('host_action') or tool
  key=(detail.get('scope'),detail.get('call_id')) if detail.get('call_id') else None
  if key is None:
   entries.append([action,detail,status]);continue
  if key not in calls:
   calls[key]=[action,detail,status];entries.append(calls[key])
  elif status!='running':
   calls[key][:]=[action,detail,status]
 if with_detail:
  return [(action,record_effect(action,detail,status),status,detail) for action,detail,status in entries]
 return [(action,record_effect(action,detail,status),status) for action,detail,status in entries]

#: #618 E2: Still's own effect-ledger records (an API dispatch claim, a connector permission); their
#: outcome is read through ``external_effect_progress`` (observed or unresolved), never as a call.
EFFECT_LEDGER_TOOLS=frozenset({'api_dispatch','connector_permission',EFFECT_CONTINUATION})

def keyed_change(action,detail,status,observed_dispatch=()):
 """Whether a changed call is one Still's own replay key already guards (#618 E2).

 An API change whose dispatch Still observed for this Work (``dispatch_event`` in
 ``observed_dispatch``; ``api_effect_replayed`` refuses the same input again), and a connector
 change its permission claimed (``permission_event``; the input-digest claim refuses it again).
 A continuation that carries the Work's progress forward accounts for such a change instead of
 repeating it (the Idempotency-Key pattern); nothing else is keyed.
 """
 detail=detail if isinstance(detail,dict) else {}
 if status!='succeeded':return False
 if action in API_ACTIONS:
  evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
  return evidence.get('dispatch_event') in set(observed_dispatch)
 return (action=='connector_read' and detail.get('effect') in ('mutate','payment')
         and bool(detail.get('permission_event')))

def event_trail(rows, tools=None):
 """``(trail, refusals)`` of the attempts in a Work's durable tool events.

 #1445: a settings draft the owner then completed (its continuation was queued, which needs every
 draft it names applied) is ``succeeded``; a read-declared API call that could not be made as
 written (``UNUSABLE_CALL_CODES``), or any call to a code-run-only set, is ``missed``, like an
 unrun page step.
 """
 entries=trail_steps(rows,tools)
 trail=[(action,state) for _tool,action,state,_detail,_reason in entries]
 refusals=[(tool,reason) for tool,_action,state,_detail,reason in entries if state in FAILED_CALL_STATES]
 return trail,refusals

#: Trail states recorded from a ``failed`` tool event; every other state comes from one that ran.
FAILED_CALL_STATES=frozenset({'failed','missed','exhausted'})

def trail_steps(rows, tools=None):
 """``[(tool, host_action, state, detail, reason)]``, one per finished call in a Work's tool events.

 The one reading ``event_trail`` projects (#14): ``state`` is the trail state, ``detail`` the
 recorded event detail (a dict) and ``reason`` the recorded error of a failed call, the
 incompleteness note of an incomplete one, else None.  ``detail`` may be a JSON string or a dict.
 A terminal record without ``arguments`` takes the recorded arguments of its call's ``running``
 record (same ``scope``/``call_id``), so ``same_invocation`` can compare what two calls acted on.
 """
 from .api_requests import UNUSABLE_CALL_CODES
 def parsed(detail):
  if isinstance(detail,dict):return detail
  try:data=json.loads(detail or '{}')
  except (TypeError,ValueError):data={}
  return data if isinstance(data,dict) else {}
 rows=list(rows);steps=[];completed=set();arguments={}
 for tool,status,detail in rows:
  if tool=='settings_continuation' and status=='queued':
   ids=parsed(detail).get('draft_ids')
   completed|={item for item in ids if isinstance(item,str)} if isinstance(ids,list) else set()
  if status=='running':
   data=parsed(detail)
   if data.get('call_id') and 'arguments' in data:arguments[(data.get('scope'),data['call_id'])]=data['arguments']
 for tool,status,detail in rows:
  if tool in ('model','subscription_engine','local_authority','conversation_continuity') or status not in ('succeeded','failed'):continue
  data=parsed(detail)
  key=(data.get('scope'),data.get('call_id'))
  if 'arguments' not in data and data.get('call_id') and key in arguments:data={**data,'arguments':arguments[key]}
  action=data.get('host_action') or (tools or {}).get(tool,{}).get('host_action') or tool
  if status=='failed' and action in ADVISORY_ACTIONS:continue  # #617: advisory; never a failed step
  if status=='failed':
   reason=data.get('error') if isinstance(data.get('error'),str) else None
   # A read-declared API call Still could not make as written missed like an unrun page step (#1276);
   # a code-run-only set refuses every api_request, and its one path (code_run) sends only reads.
   missed=unrun_page_step(action,data) or (action in API_ACTIONS and data.get('code') in UNUSABLE_CALL_CODES
                                           and (data.get('declared_effect') in PAGE_LOAD_EFFECTS or data.get('code')=='api_slot_code_only'))
   steps.append((tool,action,'exhausted' if data.get('code') in BUDGET_CODES else 'missed' if missed else 'failed',data,reason));continue
  evidence=data.get('evidence') if isinstance(data.get('evidence'),dict) else {}
  gaps=[label for label in evidence.get('qualifiers') or () if label in INCOMPLETE_QUALIFIERS]
  withheld=recorded_withheld(action,data,completed)
  if memory_proposal(action,evidence):state='proposed'
  elif withheld:state='withheld'
  elif gaps:state='incomplete'
  else:state='succeeded'
  # #170: a withheld step waits for the owner; the judgment reads ``AWAITING_OWNER_STEP_FACT``.
  steps.append((tool,action,state,data,' '.join(QUALIFIER_NOTES[label] for label in gaps) if state=='incomplete' else None))
 return steps

def recorded_evidence(detail):
 """The Evidence summary of one recorded call, with ``needs_setup`` restored from its qualifier (#690).

 ``evidence_summary`` records a setup-required result as the ``setup-required`` qualifier (the one
 ``evidence_qualifiers`` derives from ``needs_setup``), so restoring the flag is lossless and lets
 ``withheld_effect`` read the record exactly as it reads the result.
 """
 detail=detail if isinstance(detail,dict) else {}
 evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
 return {**evidence,'needs_setup':True} if owner_wait(evidence) else evidence

def _refused_effect_rows(detail):
 detail=detail if isinstance(detail,dict) else {}
 rows=recorded_evidence(detail).get('refused_effects') or detail.get('refused_effects')
 return [row for row in rows if isinstance(row,dict)] if isinstance(rows,list) else []

def refused_rows(detail):
 """A recorded code run's refused requests: from its Evidence, or (a run cut off) its failure record (#1250).

 Not a request a line in rehearsal recorded instead of sending (``rehearsed_rows``, #1274).
 """
 return [row for row in _refused_effect_rows(detail) if not row.get('rehearsal')]

def rehearsed_rows(detail):
 """#1274: a recorded code run's requests that a line in rehearsal recorded instead of sending."""
 return [row for row in _refused_effect_rows(detail) if row.get('rehearsal')]

def refused_state_change(action, detail):
 """Whether a recorded code run had a state-changing request Still refused before sending it (#1250).

 ``refused_effects`` in its Evidence (``code_run.evidence``), or on the failure record of a run cut off
 after the refusal: the change it meant to make was not sent, so the request it served is not done.
 """
 return action in CODE_ACTIONS and bool(refused_rows(detail))

def _code_effect_keys(rows):
 """``(digests, unkeyed)`` of a code run's recorded effect rows (#1250 review).

 ``digests`` are their ``input_digest`` identities; ``unkeyed`` counts the rows without one, which
 nothing later can be shown to have made up for.
 """
 rows=[row for row in rows or () if isinstance(row,dict)]
 digests={row['input_digest'] for row in rows if isinstance(row.get('input_digest'),str) and row['input_digest']}
 return digests,sum(1 for row in rows if not (isinstance(row.get('input_digest'),str) and row['input_digest']))

def recorded_withheld(action, detail, completed=frozenset()):
 """The ``Withheld`` of a call recorded as returning normally, from its recorded Evidence, or None (#679, #690).

 The CLI route's bridge records a normal return as ``succeeded`` with the call's Evidence summary
 (``evidence_summary``), which keeps the typed fields ``withheld_effect`` reads.  The same rule then
 classifies it as the direct route classifies the result itself, for every shape it covers: a draft
 or a proposal waiting for the owner's decision, a refused write, and (#690) a wait only the owner
 can resolve (``owner_wait``: a sign-in, a missing connection).  A settings draft whose continuation
 was queued (``completed``, #1445) no longer waits.
 """
 evidence=recorded_evidence(detail)
 if action=='settings_change' and evidence.get('draft_id') in completed:return None
 return withheld_effect(action,evidence)

def owner_wait(result):
 """Whether a tool result (or its recorded Evidence summary) is setup-required and names what it requires (#690).

 The typed shape of a result that stops for the owner's own step, whatever the tool: ``needs_setup``
 naming what it ``requires`` (a sign-in, a connection, a folder grant).  Its recorded summary
 carries the same as the ``setup-required`` qualifier with ``requires``.
 """
 if not isinstance(result,dict):return False
 qualifiers=result.get('qualifiers')
 setup=result.get('needs_setup') is True or (isinstance(qualifiers,(list,tuple)) and 'setup-required' in qualifiers)
 return setup and isinstance(result.get('requires'),str) and bool(result['requires'])

def withheld_partial(withheld):
 """Whether a withheld call keeps its Work ``partial`` rather than ``failed`` (#659, #690), on both routes.

 It advanced the Work (a draft, a proposal: ``advanced``), or it waits for a step only the owner can
 take (a sign-in, a connection: ``owner_step``): a failed header would misread a Work that is
 waiting for the owner, whether or not another step advanced first.  A refused write or a
 specialist that accomplished nothing waits for nothing the owner can do, so it stays ``failed``.
 """
 return withheld is not None and (withheld.advanced or withheld.owner_step)

def _state_free_actions():
 """The actions ``state_change_short`` never holds against a Work: they change no outside state."""
 return EFFECT_FREE_READS|INTERNAL_STATE_ACTIONS|{'delegate_agent'}

#: #14: how a later call made up for a failed one (``step_recovery``).
RECOVERED,ROUTED_AROUND='recovered','routed_around'

def step_recovery(steps):
 """``{index: RECOVERED | ROUTED_AROUND}`` for the failed calls in ``steps`` a later call made up for (#14).

 ``steps`` are ``(tool, host_action, state, detail, reason)`` in order (``trail_steps``, or the
 direct route's own attempts).  ``RECOVERED``: the same action succeeded later, so the call's own
 part was done.  ``ROUTED_AROUND``: it changed nothing by its kind (an effect-free read, internal
 bookkeeping, a delegation, or a step Still never ran - ``missed``) and a later call succeeded on
 another path; whether that path served the call's purpose is the outcome judgment's to say.
 "The same action" means the same invocation (``same_invocation``): the same recorded call, or
 equal recorded arguments - a later call of that action on another target recovers nothing.
 Both are exactly failures ``state_change_short`` does not hold against the Work.  A budget-cut
 call can only recover through the same invocation.  Withheld and incomplete calls and calls
 whose effect is unknown stay open.  A call waiting for the owner (``requires``) cannot be routed
 around.  A mark records what was observed and never authorizes another call.

 #1351: a call Still refused as written before running it (``worker_directed_refusal``) is
 corrected with other arguments by definition, so its recovery is not the same invocation: it is
 ``RECOVERED`` when the next call of the same action that is not itself such a refusal succeeded
 (a retry prompt, as tool-calling frameworks treat an argument error).  A refusal followed by a
 call of its action that ran and failed, or by none, stays open.
 """
 from .conversation_projection import worker_directed_refusal
 found={};free=_state_free_actions()
 for index,(_tool,action,state,detail,_reason) in enumerate(steps):
  detail=detail if isinstance(detail,dict) else {}
  if state not in FAILED_CALL_STATES or detail.get('state')=='withheld' or unknown_effect(detail):continue
  if any(other==action and result=='succeeded' and same_invocation(detail,done)
         for _t,other,result,done,_r in steps[index+1:]):
   found[index]=RECOVERED;continue
  if state=='exhausted':continue
  if worker_directed_refusal(detail):
   corrected=next(((result,done) for _t,other,result,done,_r in steps[index+1:] if other==action and not (
    result in FAILED_CALL_STATES and worker_directed_refusal(done))),None)
   if corrected is not None and corrected[0]=='succeeded':
    found[index]=RECOVERED;continue
  unrun=state=='missed' or unrun_page_step(action,detail)
  if (unrun or action in free) and not detail.get('requires') \
     and any(result=='succeeded' and other not in INTERNAL_STATE_ACTIONS
             for _t,other,result,_d,_r in steps[index+1:]):
   found[index]=ROUTED_AROUND
 return found

def same_invocation(first, second):
 """Whether two recorded call details are the same invocation (#14).

 The same recorded call (``scope`` and ``call_id``), or both carry recorded ``arguments`` and
 they are equal.  Without either there is no evidence they acted on the same thing: False.
 #630 review P1: recorded arguments are redacted (``recorded_arguments``: typed text, an API body
 or code kept as a length), so two different values of one length record alike.  Arguments that
 carry a masking mark (``telegram_presence.MASK_MARK``) never show the same invocation; only the
 same recorded call does.  No plaintext is kept to tell them apart.
 """
 from .telegram_presence import masked
 first=first if isinstance(first,dict) else {};second=second if isinstance(second,dict) else {}
 if first.get('call_id') and (first.get('scope'),first.get('call_id'))==(second.get('scope'),second.get('call_id')):return True
 if first.get('arguments') is None or second.get('arguments') is None:return False
 recorded=json.dumps(first['arguments'],sort_keys=True,ensure_ascii=False)
 return not masked(recorded) and recorded==json.dumps(second['arguments'],sort_keys=True,ensure_ascii=False)

#: #14: what the outcome judgment reads beside a failed call a later call made up for, or whose effect is unknown.
STEP_FACTS={RECOVERED:'[recovered: the same action succeeded later]',
            ROUTED_AROUND:'[changed nothing: a later call succeeded on another path]'}
UNKNOWN_EFFECT_STEP_FACT='[effect unknown: whether this call changed something is not known]'
#: #170: a withheld step prepared something that now waits for the owner's own decision; it did not fail.
AWAITING_OWNER_STEP_FACT='awaiting the owner: prepared and shown for the owner\'s own approval; nothing applied yet'

#: #14: ``failed_steps_text`` stays inside the judgment's failure bound (``GOAL_FAILURE_CHARS``,
#: ``orchestrator.FAILURE_CHARS``) with room for redaction, and bounds each reason.
FAILED_STEPS_CHARS=520
FAILED_STEP_REASON_CHARS=160
FAILED_STEPS_MORE='{count} more failed calls not shown'

def failed_steps_text(steps, limit=FAILED_STEPS_CHARS):
 """The failed steps the one outcome judgment reads (#14), from observed calls only.

 Every call that did not settle - failed, missed, cut off, withheld or incomplete - with its
 reason (bounded), marked from ``step_recovery`` (``STEP_FACTS``) or ``UNKNOWN_EFFECT_STEP_FACT``
 when its recorded effect is unknown.  The worker's prose never decides a mark.  Calls that still
 hold the Work down come first; entries are kept whole up to ``limit`` and the rest are counted,
 so no cut ever leaves a call without its mark.
 """
 marks=step_recovery(steps);open_steps,made_up=[],[]
 for index,(tool,_action,state,detail,reason) in enumerate(steps):
  if state in SETTLED_STATES:continue
  detail=detail if isinstance(detail,dict) else {}
  default=AWAITING_OWNER_STEP_FACT if state=='withheld' else (detail.get('code') or 'failed')
  text=f"{tool}: {str(reason or default)[:FAILED_STEP_REASON_CHARS]}"
  if index in marks:made_up.append(text+' '+STEP_FACTS[marks[index]])
  else:open_steps.append(text+' '+UNKNOWN_EFFECT_STEP_FACT if unknown_effect(detail) else text)
 entries=open_steps+made_up;kept=[]
 for position,entry in enumerate(entries):
  rest=len(entries)-position-1
  tail=len('; '+FAILED_STEPS_MORE.format(count=rest)) if rest else 0
  if len('; '.join(kept+[entry]))+tail>limit:break
  kept.append(entry)
 if len(kept)<len(entries):kept.append(FAILED_STEPS_MORE.format(count=len(entries)-len(kept)))
 return '; '.join(kept)

#: #674: what the outcome judgment reads beside each call Still's own record shows completed in this
#: Work, and the ``not_done`` entry for a shortfall that is not one of them.
RECORDED_EFFECT_FACT='done: Still\'s own record of this call of this Work says {receipt}: true'
NOT_DONE_OTHER='other'
RECORDED_EFFECTS_LIMIT=12
#: #674: the explicit completion receipts tools already return (``evidence_summary``): a change applied,
#: a preparation scheduled, a note or result saved.  Only one of these, true, shows a call completed;
#: the effect classifier's ``changed`` fallback is continuation safety, not proof of completion.
COMPLETION_RECEIPTS=('applied','scheduled','saved')

def recorded_effects(steps, limit=RECORDED_EFFECTS_LIMIT):
 """``[(id, tool, receipt)]``: the calls of ``steps`` Still's own record shows completed (#674).

 ``steps`` are ``(tool, host_action, state, detail, reason)`` in order (``trail_steps``, or the
 direct route's own attempts), the same steps ``failed_steps_text`` reads.  A call is listed only
 with positive typed evidence: its trail state is ``succeeded``, its recorded result (``evidence``
 on the CLI route, the result itself on the direct route) carries a ``COMPLETION_RECEIPTS`` flag
 that is true, and nothing about it is withheld or waits for the owner (``withheld_effect``,
 ``owner_decision_record``) or has an unknown effect.  A proposal awaiting acceptance, a draft
 awaiting confirmation and a call the classifier merely could not rule out are never listed.
 The ids are the handles the outcome judgment's ``not_done`` refers to (``record_contradictions``).
 """
 from .owner_model import owner_decision_record
 done=[]
 for tool,action,state,detail,_reason in steps:
  detail=detail if isinstance(detail,dict) else {}
  record=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else detail
  receipt=next((key for key in COMPLETION_RECEIPTS if record.get(key) is True),None)
  if (state!='succeeded' or receipt is None or unknown_effect(detail) or withheld_effect(action,record) is not None
      or owner_decision_record(detail) is not None or owner_decision_record(record) is not None):continue
  done.append((f'e{len(done)+1}',str(tool),receipt))
 return done[:limit]

def recorded_effects_text(effects):
 """The outcome judgment's ``recorded_effects`` fact (#674): one line per ``recorded_effects`` entry, or ''."""
 return '\n'.join(f'{ident} {tool}: '+RECORDED_EFFECT_FACT.format(receipt=receipt) for ident,tool,receipt in effects or ())

#: #1453: what the outcome judgment reads beside each call this attempt made that found its local
#: grant missing; the judgment's ``not_done`` names its id when that missing grant is the gap.
MISSING_GRANT_FACT='this computer has no {kind} granted for this call, so it read or saved nothing'
MISSING_GRANT_KINDS={'local-folder-read':'folder','local-reference-read':'source folder',
                     'local-result-write':'result folder'}

def missing_grants(steps, limit=RECORDED_EFFECTS_LIMIT):
 """``[(id, tool, requires)]``: the calls of ``steps`` whose own typed result says a local grant is missing (#1453).

 The same ``(tool, host_action, state, detail, reason)`` steps ``recorded_effects`` reads.  Listed
 only from the typed result (``needs_setup`` or the ``setup-required`` qualifier, with ``requires``
 one of the local authorities), never from wording.  The ids (``g1``...) are the handles the outcome
 judgment's ``not_done`` names when the missing grant is what keeps the request from being served.
 """
 found=[]
 for tool,_action,state,detail,_reason in steps:
  detail=detail if isinstance(detail,dict) else {}
  record=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else detail
  requires=record.get('requires')
  if (state!='succeeded' or requires not in MISSING_GRANT_KINDS
      or not (record.get('needs_setup') is True or 'setup-required' in (record.get('qualifiers') or ()))):continue
  found.append((f'g{len(found)+1}',str(tool),requires))
 return found[:limit]

def missing_grants_text(grants):
 """The outcome judgment's ``missing_grants`` fact (#1453): one line per ``missing_grants`` entry, or ''."""
 return '\n'.join(f'{ident} {tool}: '+MISSING_GRANT_FACT.format(kind=MISSING_GRANT_KINDS[requires])
                  for ident,tool,requires in grants or ())


#: #674: the fact the one re-judgment reads when the first reported a recorded-done call as not done.
RECORD_CONTRADICTION_FACT=('Your first reading reported {ids} as not done. Still\'s own record says otherwise: {facts}. '
                           'Still\'s record stands; judge again with it as a fact.')

def record_contradiction_text(effects, contradicted):
 """The ``record_contradiction`` fact of the re-judgment (#674): each contradicted id with its recorded receipt."""
 known={ident:(tool,receipt) for ident,tool,receipt in effects or ()}
 facts='; '.join(f'{ident} {known[ident][0]} recorded {known[ident][1]}: true' for ident in contradicted if ident in known)
 return RECORD_CONTRADICTION_FACT.format(ids=', '.join(contradicted),facts=facts)

def record_contradictions(effects, not_done):
 """The ids a judgment's ``not_done`` reported as not done that Still recorded as done, in order (#674).

 Typed ids only, never wording.  An unknown id or ``NOT_DONE_OTHER`` contradicts nothing, nor does a
 missing ``not_done`` (an engine that does not report it).
 """
 if not isinstance(not_done,(list,tuple)):return ()
 done={entry[0] for entry in effects or ()}
 reported=[str(item).strip().lower() for item in not_done if isinstance(item,str) and item.strip()]
 return tuple(dict.fromkeys(item for item in reported if item in done))


def state_change_short(steps, *, reconciled=None):
 """Whether a state change fell short (#752): an answer may then claim an action that did not
 happen, and a goal verdict does not upgrade the Work.

 ``steps`` are ``(tool, host_action, state, detail, reason)`` in order (``trail_steps``, or the
 direct route's own attempts).  #630: a failed, withheld or incomplete call holds unless the same
 invocation (``same_invocation``) succeeded later and its effect is known, or Still's own records
 of a failed call classify it as ``none`` (``record_effect``, #656). A delegation's specialist's
 calls are held on their own. Withheld and incomplete calls keep their existing rules: a withheld
 call waits for the owner's decision, so only its kind clears it.
 """
 free=_state_free_actions()
 for index,(_tool,action,state,detail,_reason) in enumerate(steps):
  if refused_state_change(action,detail):
   # #1250: a code run is a read by declaration (``HOST_TOOLS``), as its sent ``effects`` are not (#1456);
   # a state change Still refused unsent is short too, unless a later code run sent that same change.
   # #1250 review: matched by the request's own keyed identity (``input_digest``: method, URL with query and
   # body), since a retry is a new call whose recorded code is masked, so neither the call id nor
   # ``same_invocation`` can match it; a change to the same endpoint with other parameters never does.
   later=set()
   for _t,other,result,done,_r in steps[index+1:]:
    if other in CODE_ACTIONS and result=='succeeded':
     later|={item for item in recorded_evidence(done).get('effect_digests') or () if isinstance(item,str) and item}
   refused,unkeyed=_code_effect_keys(refused_rows(detail))
   if unkeyed or not refused<=later:return True
   continue
  if state not in ('failed','withheld','incomplete') or action=='delegate_agent':continue
  detail=detail if isinstance(detail,dict) else {}
  if reconciled is not None and dispatch_call_accounted(detail,reconciled):continue
  if state=='failed':
   # An owner-local write that ran and failed changed nothing outside, but the change the owner
   # asked for did not happen either: it still holds (#656 review).  Refused before it ran clears.
   ran_and_failed_write=action in OWNER_LOCAL_ACTIONS and detail.get('ran') is not False
   if not ran_and_failed_write and record_effect(action,detail,'failed')==EFFECT_NONE:continue
  elif action in free if state=='withheld' else effect_free_call(action,detail,'succeeded'):continue
  if not unknown_effect(detail) and any(other==action and result=='succeeded' and same_invocation(detail,done)
                                        for _t,other,result,done,_r in steps[index+1:]):continue
  return True
 return False

def goal_summary(rows, tools=None):
 """Attempts versus obligations for one Work (#607 AX-07), from its durable tool events.

 ``attempts``/``failed_attempts`` count what ran; ``recovered`` says a later
 effect-free read made up for earlier failures; ``unresolved`` names the
 host actions whose part stayed withheld, incomplete, cut off or failed
 without recovery.  It never marks the goal satisfied by itself: the Work's
 outcome remains the caller's truthful rule.
 """
 trail,_refusals=event_trail(rows,tools)
 failed=[index for index,(_action,state) in enumerate(trail) if state not in SETTLED_STATES]
 fixed=recovered(trail)
 # A failed action stays unresolved unless the same action later succeeded.
 retried={action for index,(action,state) in enumerate(trail) if state=='failed'
          and not any(later==(action,'succeeded') for later in trail[index+1:])}
 unresolved=sorted({action for action,state in trail if state in ('withheld','incomplete','exhausted')}|
                   (set() if fixed else retried))
 return {'attempts':len(trail),'failed_attempts':len(failed),'recovered':fixed,'unresolved':unresolved,'effect':'none'}

def outcome_from_events(rows, tools=None):
 """``(outcome, refusals)`` of a Work derived from its durable tool events (#606 T3).

 Used where the worker is a CLI: its exit code says the process ended, not
 that the request was satisfied.  ``rows`` are ``(tool, status, detail)`` in
 order.  A failed call, a withheld effect or an incomplete result keeps the
 outcome down unless ``recovered`` holds; unknown effects are the caller's.
 """
 steps=trail_steps(rows,tools)
 trail=[(action,state) for _tool,action,state,_detail,_reason in steps]
 refusals=[(tool,reason) for tool,_action,state,_detail,reason in steps if state in FAILED_CALL_STATES]
 if all(state in SETTLED_STATES for _action,state in trail) or recovered(trail):return 'succeeded',refusals
 # #679, #690: a withheld call keeps the Work partial exactly as on the direct route
 # (``withheld_partial``): a draft or a proposal, or a wait the owner can resolve; a refused write does not.
 advanced=any(state in ('succeeded','incomplete') for _action,state in trail) or any(
  state=='withheld' and withheld_partial(recorded_withheld(action,detail)) for _tool,action,state,detail,_reason in steps)
 return ('partial' if advanced else 'failed'),refusals

def owner_wait_steps(rows, tools=None):
 """``[(tool, reason)]`` of the recorded calls that wait for a step only the owner can take (#690).

 The CLI route's counterpart of the direct route's withheld records: there the reason (the
 owner's next step) is the step's refusal and owner step; here the bridge recorded the call as
 returning normally, so the same ``withheld_effect`` reason is read back from its Evidence.
 The direct route's own withheld records (``failed`` with ``state: withheld``) are read too, so a
 Work of either route can tell that it ended on such a wait (``AgentService.unresumed_owner_wait``).
 """
 rows=list(rows);waits=[]
 for tool,action,state,detail,_reason in trail_steps(rows,tools):
  withheld=recorded_withheld(action,detail) if state=='withheld' else None
  if withheld is not None and withheld.owner_step:waits.append((tool,withheld.reason))
 for tool,status,detail in rows:
  if status!='failed':continue
  try:data=detail if isinstance(detail,dict) else json.loads(detail or '{}')
  except (TypeError,ValueError):continue
  if not isinstance(data,dict) or data.get('state')!='withheld':continue
  action=data.get('host_action') or (tools or {}).get(tool,{}).get('host_action') or tool
  withheld=withheld_effect(action,recorded_evidence(data))
  if withheld is not None and withheld.owner_step:waits.append((tool,withheld.reason))
 return waits
