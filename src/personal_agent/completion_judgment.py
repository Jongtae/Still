"""The completion check of a Work: the finish action, the goal judgment the DecisionEngine makes on the observations, and the owner report."""

import json

from .conversation_projection import clip_keeping_links, earlier_turns_in
from .evidence_text import evidence_summary
from .memory_service import PROFILE_SECTION_CHARS
from .messages import msg
from .runtime_shared import (
    _item_ref,
    _ref_digest,
    CONTEXT_MESSAGES,
    SETTLED_STATES,
    STRING,
)
from .turn_prompt import CONTEXT_BUDGET_BYTES

def grant_gap(grants, not_done):
 """The ``missing_grants`` ids a judgment's ``not_done`` names (#1453): typed ids only, never wording.

 None when the judgment gave no ``not_done`` (an engine that does not report it): it did not
 answer whether a missing grant is the gap, so the caller keeps the earlier park.
 """
 if not isinstance(not_done,(list,tuple)):return None
 known={entry[0] for entry in grants or ()}
 return tuple(dict.fromkeys(item for item in (str(entry).strip().lower() for entry in not_done if isinstance(entry,str))
                            if item in known))

def second_judgment_allowed(judgments, budget):
 """Whether the one re-judgment (#674) may be asked now, spending its turn when the engine does not.

 The same allowance as any judgment that can only end the Work (``Orchestration.may_judge``): the
 Work is neither stopped nor past its deadline.  The turn is spent as the first judgment's was: by
 the engine when it carries this budget, else here (reserved).  Any budget error says no.
 """
 if budget is None:return True
 try:
  if budget.interrupted() is not None or budget.remaining()<=0:return False
  if getattr(getattr(judgments,'engine',None),'work_budget',None) is not budget:budget.spend_turn(reserve=True)
  return True
 except Exception:return False

#: #151: the outcome judgment's ``read_state`` line - which items this attempt listed, opened and read through.
READ_STATE_CHARS=600

READ_STATE_IDS=6

READ_STATE_REF_CHARS=120

def read_state_text(calls, limit=READ_STATE_CHARS):
 """What the attempt's reads covered (#151), from Still's recorded evidence only, or ''.

 ``calls`` are ``(tool, evidence)`` of the attempt's succeeded calls (``evidence_summary``).  A
 listing names items (``message_ids``, ``files``); an opened item is a read of one named item whose
 evidence counts the ``characters`` it returned (a page or tool without an item id is not counted).  The line says which listed items no read opened, which opened
 items were returned only in part (``truncated``) or with no text, and which listings were cut
 short - or, when there is none of that, that every listed item was opened and read through.  It is
 a structural fact for the one outcome judgment (an answer that says the asked value was not found
 while material stayed unread does not serve the message); the reply's wording never decides it,
 and nothing here names a request, service or value.
 """
 listed,opened,cut=[],[],[];unnamed=0;hidden=set();best={}
 for tool,evidence in calls or ():
  if not isinstance(evidence,dict):continue
  items=[*(evidence.get('message_ids') or ()),*(evidence.get('files') or ())]
  for item in items:
   ref=_item_ref(item)
   if ref and ref not in listed:listed.append(ref)
  # Codex review: the evidence keeps the first few ids of a longer listing; the rest were listed too.
  # Its digests of every listed identity name the rest; only beyond them is an item truly unnamed.
  named={_ref_digest(ref) for ref in (_item_ref(item) for item in items) if ref}
  hidden.update(digest for digest in evidence.get('item_digests') or () if isinstance(digest,str) and digest not in named)
  counts=[evidence.get(key) for key in ('message_count','file_count') if isinstance(evidence.get(key),int)]
  known=len(items)+len([digest for digest in evidence.get('item_digests') or () if digest not in named])
  if items and counts:unnamed+=max(0,sum(counts)-known)
  # Codex review: a listing that stopped early is cut short even when it found nothing yet.
  listing='message_ids' in evidence or 'files' in evidence
  if listing and evidence.get('truncated') and 'characters' not in evidence and tool not in cut:cut.append(str(tool)[:60])
  ref=_item_ref(evidence) if 'characters' in evidence else ''
  if not ref:continue
  if ref not in opened:opened.append(ref)
  # Codex review: each item keeps its best read, so a complete reread clears an earlier partial one.
  rank=0 if not evidence.get('characters') else 1 if (evidence.get('truncated') or evidence.get('text_truncated')) else 2
  best[ref]=max(best.get(ref,0),rank)
 partial=[ref for ref in opened if best[ref]==1];empty=[ref for ref in opened if best[ref]==0]
 if not (listed or opened or cut):return ''
 unopened=[ref for ref in listed if ref not in opened]
 # Listed items the record names only by digest: a read settles one only when it is that very item
 # (Codex review: an unrelated read never stands in for a listed one).
 unseen=hidden-{_ref_digest(ref) for ref in opened}
 total=len(listed)+len(hidden)+unnamed
 def ids(refs):
  # #204: the kind prefix keeps identities apart; the line shows the id or path itself.
  shown=', '.join(ref.split(':',1)[1][:READ_STATE_REF_CHARS] for ref in refs[:READ_STATE_IDS])
  return shown+(f' and {len(refs)-READ_STATE_IDS} more' if len(refs)>READ_STATE_IDS else '')
 parts=[]
 if unopened or unseen:
  shown=f' ({ids(unopened)}' + (f' and {len(unseen)} not named in the record)' if unseen and unopened else ')') if unopened else ''
  parts.append(f'listed but never opened: {len(unopened)+len(unseen)} of {total} listed{shown}')
 if unnamed:parts.append(f'listed without an id in the record, so not known to be opened: {unnamed} of {total} listed')
 if partial:parts.append(f'opened but returned only in part (truncated): {ids(partial)}')
 if empty:parts.append(f'opened but returned no readable text: {ids(empty)}')
 if cut:parts.append(f'search stopped before it had checked or listed everything, so more items may exist: {", ".join(cut)}')
 if not parts:parts.append(f'every listed item was opened and read through ({len(opened)} opened)' if listed
                           else f'every opened item was read through ({len(opened)} opened)')
 return ('read_state (Still\'s record of which items this attempt opened and read through): '+'; '.join(parts))[:limit]

# --- SEC-LOOP-01 (#657): alternatives and evidence-based completion ----------
#
# The model chooses paths and claims completion; this code only (1) refuses
# the same path with the same input, (2) turns a failed path into one explicit
# "try a different path" turn, (3) checks that a completion claim names
# observations that exist and did not fail, and (4) asks the DecisionEngine
# whether those observations satisfy the owner's request.  Nothing here names
# a site, provider or kind of request.

#: The loop-internal action a model ends a tool-using request with.  It is not
#: a host tool: it is never offered to a CLI bridge and never executes anything.
FINISH_ACTION='finish'

FINISH_STATUSES=('done','partial','needs_owner')

FINISH_DEFINITION={'type':'function','function':{'name':FINISH_ACTION,
 'description':('End the current request once any tool has run: call this instead of a plain final reply. '
                'status is done only when the tool results you list in evidence_refs show that the request is fulfilled '
                '(a tool finishing without an error is not fulfilment: the result itself must show it, for example the page '
                'listing the item or the result naming the thing asked for); partial when only some of it is shown; '
                'needs_owner when you need one specific answer, a login or an approval from the owner. evidence_refs are the '
                'ref values of the tool results (their tool call ids) that show what you claim. summary is your answer to the owner in the owner\'s language. '
                'failed and unknown list what did not work and what you could not verify; next is the concrete step you propose '
                'when not done. Before finishing short of done, try a different path: another provider, a rewritten query, '
                'the site\'s own search, another result or another route. Repeat a read only to check for a changed result. '
                'Never repeat a state-changing call once it was sent.'),
 'parameters':{'type':'object','properties':{
  'status':{'type':'string','enum':list(FINISH_STATUSES)},
  'evidence_refs':{'type':'array','items':{'type':'string'}},
  'summary':STRING,
  'failed':{'type':'array','items':{'type':'string'}},
  'unknown':{'type':'array','items':{'type':'string'}},
  'next':STRING},
  'required':['status','evidence_refs','summary'],'additionalProperties':False}}}

COMPLETION_CHECK=('Completion check: tools have run for this request but no completion was claimed. Call finish now: status done '
                  'only if the results you name in evidence_refs show the request fulfilled; otherwise partial or needs_owner '
                  'with what failed, what is unknown and the next step. If a different path could still reach the goal, take it first.')

#: What Still states when completion could not be established.
GOAL_NOT_CLAIMED=msg('agent_runtime.goal_not_claimed')

#: #173 slice C: truth floors, said only when the outcome judgment gave no gap of its own.
GOAL_NOT_SHOWN=msg('agent_runtime.goal_not_shown')

GOAL_UNJUDGED=msg('agent_runtime.goal_unjudged')

#: Completion judgments per run: one, plus one after a "not shown" answer.
GOAL_JUDGMENTS=2

#: Bounds of the facts one completion judgment is asked over besides the
#: owner's request, which is never cut (`goal_reached` widens its bound by it).
GOAL_OBSERVATION_CHARS=16000  # #1451: as the CLI route's ``OBSERVATION_CHARS``

EARLIER_READ_OBSERVATION_MIN_CHARS=GOAL_OBSERVATION_CHARS//4

GOAL_FAILURE_CHARS=600

#: #1451: the judgment's gap sentence (what the reply left unserved).
GOAL_GAP_CHARS=300

#: #820: the reply and the recent conversation the outcome judgment reads.  The reply is
#: whole: this is the delivered answer's own cap, so no claim is hidden from the judgment.
GOAL_REPLY_CHARS=24000

#: #202: the plan's rejectable reading of the request, shared by both outcome-judgment routes.
MAX_PLAN_READING_CHARS=300

GOAL_CONVERSATION_CHARS=CONTEXT_BUDGET_BYTES+CONTEXT_MESSAGES*64  # selected text plus earlier-Work labels

#: #804/#829/#833: the owner model the plan call and the outcome judgment read (redacted, then cut):
#: the profile and current-context sections the worker was given in this run.
#: #217: the profile bound is the section's own, so the plan and the judgment never see less than the worker.
PROFILE_FACT_CHARS=PROFILE_SECTION_CHARS

#: #1582: the snapshot's fixed preamble and the day's running note used most of 1200, so a saved place
#: (anchor) the plan needs to judge 'answer on an assumption or ask first' was cut away.
CURRENT_CONTEXT_FACT_CHARS=2400

REPORT_ITEM_CHARS=200

REPORT_ITEMS=3

def check_claim(args,observations):
 """``(claim, reason)`` for one ``finish`` call (#657).

 ``observations`` maps tool call ids to ``(name, action, state, result)``.
 ``reason`` is None for an accepted claim, else ``invalid_claim``,
 ``no_evidence`` (done without refs), ``unknown_ref`` or ``failed_ref``.
 A done claim must name only observations that ran and succeeded; a
 partial or needs_owner claim keeps only the refs that did.
 """
 if not isinstance(args,dict) or set(args)-set(FINISH_DEFINITION['function']['parameters']['properties']):return None,'invalid_claim'
 status,refs,summary=args.get('status'),args.get('evidence_refs'),args.get('summary')
 lists=[args.get(key,[]) for key in ('failed','unknown')]
 if (status not in FINISH_STATUSES or not isinstance(refs,list) or any(not isinstance(ref,str) for ref in refs)
     or not isinstance(summary,str) or not summary.strip() or not isinstance(args.get('next',''),str)
     or any(not isinstance(items,list) or any(not isinstance(item,str) for item in items) for items in lists)):
  return None,'invalid_claim'
 refs=list(dict.fromkeys(refs))
 claim={'status':status,'evidence_refs':refs,'summary':summary.strip(),
        # #709: a bounded item never cuts a public link the model wrote in half.
        'failed':[clip_keeping_links(item.strip(),REPORT_ITEM_CHARS) for item in lists[0] if item.strip()][:REPORT_ITEMS],
        'unknown':[clip_keeping_links(item.strip(),REPORT_ITEM_CHARS) for item in lists[1] if item.strip()][:REPORT_ITEMS],
        'next':clip_keeping_links((args.get('next') or '').strip(),REPORT_ITEM_CHARS)}
 if status!='done':
  claim['evidence_refs']=[ref for ref in refs if ref in observations and observations[ref][2]=='succeeded']
  return claim,None
 if not refs:return claim,'no_evidence'
 if any(ref not in observations for ref in refs):return claim,'unknown_ref'
 if any(observations[ref][2] not in SETTLED_STATES for ref in refs):return claim,'failed_ref'
 return claim,None

CLAIM_REJECTIONS={
 'invalid_claim':'finish 인수가 올바르지 않습니다. status, evidence_refs(도구 호출 id 목록), summary를 지정하세요.',
 'no_evidence':'완료(done)에는 요청이 끝났음을 보여 주는 도구 호출 id가 evidence_refs에 하나 이상 필요합니다. 도구가 필요 없는 대화라면 finish 없이 바로 답하세요.',
 'unknown_ref':'evidence_refs에 이 작업에서 실행되지 않은 도구 호출 id가 있습니다. 실제로 실행된 호출 id만 지정하세요.',
 'failed_ref':'evidence_refs에 실패했거나 보류·미완료된 결과가 있습니다. 실패한 관찰은 완료의 근거가 될 수 없습니다.',
 'goal_not_observed':'지정한 관찰 결과가 요청의 완료를 보여 주지 않습니다. 다른 경로로 목표를 확인하거나, 끝낼 수 없다면 partial 또는 needs_owner로 마치세요.',
}

#: Result fields that are model prose, not something the environment showed
#: (#678: a native search's answer).  The completion judgment never reads them.
MODEL_TEXT_FIELDS=('answer',)

def observed_part(result):
 """A tool result without its model-generated fields (#678)."""
 if not isinstance(result,dict):return result
 return {key:value for key,value in result.items() if key not in MODEL_TEXT_FIELDS}

def _observation_text(ref,name,result):
 """One referenced observation, as the completion judgment reads it.

 One observed value per line.
 A native search's answer is model text and is left out (#678): only its
 cited sources are observations.
 """
 result=observed_part(result)
 try:body=json.dumps(result,ensure_ascii=False,default=str,indent=1)
 except (TypeError,ValueError):body=str(result)
 return f'[{ref}] {name}:\n{body}'

def owner_context_fact(sections,clean):
 """The ``owner_context`` fact of the outcome judgment (#829, #833): the owner profile and
 current-context snapshot the worker was given in this run, each passed through ``clean``
 (secrets redacted) and then cut to its fact bound.  ``sections`` is any mapping with
 ``profile`` / ``current_context`` text (a turn context or the orchestration sections);
 a missing section reads ``none``.  Shared by the direct route and the orchestrator so
 both judgments see the same owner model."""
 sections=sections if isinstance(sections,dict) else {}
 def fact(name,limit):return str(clean(sections.get(name) or '') or '')[:limit] or 'none'
 # #937: the entrusted-work line is its own fact, so a long snapshot never cuts it off.
 current,entrusted=split_entrusted(str(clean(sections.get('current_context') or '') or ''))
 return (f"owner_profile: {fact('profile',PROFILE_FACT_CHARS)}\n"
         f"current_context: {current[:CURRENT_CONTEXT_FACT_CHARS] or 'none'}\n"
         f"entrusted_work: {entrusted or 'none'}")

def split_entrusted(text):
 """#937: ``(text without the entrusted-work line, that line)`` of a current-context section."""
 from .entrusted_lines import HELD_CHARS,HELD_PREFIX
 lines=str(text or '').split('\n')
 held=[line for line in lines if line.startswith(HELD_PREFIX)]
 return '\n'.join(line for line in lines if not line.startswith(HELD_PREFIX)),'\n'.join(held)[:HELD_CHARS]

class GoalVerdict(str):
 """``yes`` / ``no`` / ``unavailable`` plus, for ``no``, the judgment's ``gap`` (#1451):
 one owner-facing sentence naming what the reply left unserved ('' when none was given)."""
 gap=''
 #: #1459: the line the owner reads ('' when the reply already says it; None when none was given).
 note=None
 retry_warranted=None
 #: #674: ``Judgment.record_check`` of the outcome judgment, or None.
 record_check=None
 #: #1453: the ``missing_grants`` ids a no names as its gap (``grant_gap``), None when it did not
 #: say; () otherwise.
 grant_gap=()
 #: #1163: for ``unavailable``, a short code saying why no verdict came (``GOAL_UNAVAILABLE_REASONS``,
 #: or ``error:<exception type>``), recorded on the run's ``concluded`` event; None otherwise.
 reason=None

#: #1163: why the outcome judgment gave no verdict: no judgment route; the Work budget refused its turn;
#: the read checkpoint admission declined it (a stale, stopped or spent writer); the judgment answered
#: neither yes nor no; the Work's read input changed again while it was judged.
GOAL_UNAVAILABLE_REASONS=('no_judgments','budget','read_checkpoint','undecided','input_changed')

def goal_verdict(outcome,gap='',note=None,retry_warranted=None,reason=None):
 verdict=GoalVerdict(outcome);verdict.gap=gap if outcome=='no' else ''
 verdict.reason=reason if outcome=='unavailable' else None
 # #631: a yes can still leave steps unfinished.
 verdict.note=note if outcome in ('yes','no') and isinstance(note,str) else None
 verdict.retry_warranted=retry_warranted if outcome=='no' else False
 return verdict

def steps_read_state(steps):
 """#151: ``read_state_text`` over the direct route's observed steps (their recorded evidence shape).

 A step left ``incomplete`` (a truncated listing or read) ran and returned results, so it counts
 (Codex review); failed and unrun calls returned nothing and do not."""
 return read_state_text([(tool,evidence_summary(action,detail)) for tool,action,state,detail,_reason in steps or ()
                         if state in ('succeeded','incomplete') and isinstance(detail,dict)])

def work_schedule_text(capabilities):
 """#1270: Still's record of the schedule this Work is a run of or set up, as its goal judgment reads it.

 Read at judgment time from the reader the service bound to this Work (``work_schedule``), so a schedule
 the Work set up during this attempt is named; '' when none is bound, none exists or it is unreadable."""
 reader=getattr(capabilities,'work_schedule',None)
 try:return str(reader() or '') if callable(reader) else ''
 except Exception:return ''

#: #1760: the bound on the record of the state changes Still recorded for a Work (``work_recorded_changes``):
#: the rows listed one by one, and the characters of the whole record, past which only counts are given.
RECORDED_CHANGES_ROWS=16

RECORDED_CHANGES_CHARS=3000

def work_recorded_changes_text(capabilities):
 """#1760: the state changes Still recorded for this Work, as its goal judgment reads them; '' when none or unreadable.

 Read at judgment time from the reader the service bound to this Work (``work_recorded_changes``)."""
 reader=getattr(capabilities,'work_recorded_changes',None)
 try:return str(reader() or '')[:RECORDED_CHANGES_CHARS] if callable(reader) else ''
 except Exception:return ''

def work_awaiting_owner_text(capabilities):
 """#240: this Work's typed "awaiting the owner" items as its goal judgment reads them; '' when none or unreadable.

 Read from the Work's recorded tool events at judgment time (``owner_model.work_awaiting_owner``),
 the same items the self-review reads; names and counts only."""
 from .owner_model import AWAITING_OWNER_CHARS,awaiting_owner_text,work_awaiting_owner
 try:return awaiting_owner_text(work_awaiting_owner(capabilities.store,capabilities.job_id))[:AWAITING_OWNER_CHARS]
 except Exception:return ''

def goal_judgment(judgments,goal,claim,observations,failures,work_id=None,redact=None,conversation='',owner_context=None,*,budget=None,attachments='',read_state='',awaiting='',conversation_turns=None,effects=(),reply_source='worker',reply_delivery='to_owner',plan_reading='',continues='',read_snapshot=None,retry_on_read_change=False,effect_facts='',earlier_reads=(),schedule='',grants=(),recorded_changes=''):
 """``yes`` / ``no`` / ``unavailable``: did the reply serve the owner's message ``goal``?

 The one outcome judgment (#657, #820): one ``ConversationJudgments.goal_reached``
 call over the owner's message, the recent ``conversation``, the reply
 (``claim['summary']`` with its typed source and delivery facts), the referenced
 observed results, the Work's failed steps and (#833) the owner context the
 worker was given - ``owner_context`` is the turn context's ``profile`` /
 ``current_context`` sections, rendered by ``owner_context_fact``.  #151: ``read_state``
 (``steps_read_state``) says which listed items the run opened and read through.  #240: ``awaiting``
 (``work_awaiting_owner_text``) is what this Work showed for the owner's own approval.  #674: ``effects``
 (``recorded_effects``) are the calls whose own record shows them completed; a judgment denying one is asked once more.
 #1453: ``grants`` (``missing_grants``) are the calls that found a local grant missing; a no whose
 ``not_done`` names one sets ``grant_gap``.  #1760: ``recorded_changes`` (``work_recorded_changes_text``)
 is Still's own record of the state changes this Work made.  No judgments, an engine error or a non-answer is
 ``unavailable``, which never yields ``succeeded``.  ``redact(text)``
 (``Capabilities.judgment_text``) runs on every fact before it is
 bounded, so a cut can never leave part of a secret; the owner's request is
 passed whole and only its stored-secret values are replaced.  #826 (owner
 decision): every fact gets the secrets-only pass; the
 Work's saved private values are no longer masked from the owner's Judgment AI.
 """
 if judgments is None or not hasattr(judgments,'goal_reached'):return goal_verdict('unavailable',reason='no_judgments')
 clean=(lambda text:redact(text)) if redact else (lambda text:str(text or ''))
 refs=claim['evidence_refs']
 # #151: which listed items were opened and read through comes first, in room of its own, so it
 # neither is cut nor cuts the referenced observations (Codex review: their share is what is left).
 state=(str(clean(read_state) or '')[:READ_STATE_CHARS]+'\n') if read_state else ''
 # The checkpoint is Still's observation of this same Work, separate from the
 # owner's request and from source text that the checkpoint never certifies.
 continuation=str(clean(continues) or '')[:1200] if continues else ''
 if continuation:state=continuation+'\n'+state
 room=GOAL_OBSERVATION_CHARS-len(state)
 share=max(300,room//max(1,len(refs)))
 observed=state+'\n'.join(clean(_observation_text(ref,observations[ref][0],observations[ref][3]))[:share] for ref in refs)[:room]
 # #14: the direct route passes ``failed_steps_text`` (recovered and unknown-effect calls marked); a list is read as before.
 failed=clean(failures if isinstance(failures,str) else '; '.join(f'{tool}: {reason or "failed"}' for tool,reason in failures))[:GOAL_FAILURE_CHARS]
 reply=clean(claim.get('summary') or '')[:GOAL_REPLY_CHARS]
 recent=clean(conversation or '')[-GOAL_CONVERSATION_CHARS:]
 count=earlier_turns_in([clean(turn) for turn in conversation_turns],recent) if conversation_turns is not None else None
 owner=owner_context_fact(owner_context,clean)
 reading=clean(plan_reading or '').strip()[:MAX_PLAN_READING_CHARS]
 from .memory_service import conversation_block
 exchanges=[]
 for row in observations.values():
  if row[1]=='search_conversation' and row[2]=='succeeded':
   exchanges.extend(row[3].get('exchanges') or [])
 exchanges=list({tuple(turn['id'] for turn in row['turns']):row for row in exchanges}.values())
 recalled=conversation_block(exchanges,budget=9000)
 if recalled:observed=recalled+'\n'+observed[:max(0,GOAL_OBSERVATION_CHARS-len(recalled)-1)]
 if effect_facts:
  facts=clean(effect_facts)[:4800]
  observed=facts+'\n'+observed[:max(0,GOAL_OBSERVATION_CHARS-len(facts)-1)]
 if earlier_reads:
  from .orchestrator import _observations_with_pages
  # Give earlier reads a fair split of the unused room, with a minimum even when citations fill it.
  room=max(EARLIER_READ_OBSERVATION_MIN_CHARS,GOAL_OBSERVATION_CHARS-len(observed)-bool(observed))
  earlier=_observations_with_pages([],earlier_reads,clean,bound=room)
  if earlier:
   observed='\n'.join(filter(None,(observed[:GOAL_OBSERVATION_CHARS-len(earlier)-1],earlier)))
 admission={}
 try:
  if budget is not None and getattr(getattr(judgments,'engine',None),'work_budget',None) is not budget:
   from .conversation_handoff import ConversationJudgments
   if continuation and isinstance(judgments,ConversationJudgments):
    # The reserve belongs to a dispatch after checkpoint registration.
    admission['admit']=lambda:budget.spend_turn(reserve=True)
   else:budget.spend_turn(reserve=True)
 except Exception:return goal_verdict('unavailable',reason='budget')
 try:judged=judgments.goal_reached(clean(goal),observed,failed,work_id=work_id,answer=reply,conversation=recent,
                                   **admission,
                                   **({'reply_source':reply_source} if reply_source!='worker' else {}),
                                   **({'reply_delivery':reply_delivery} if reply_delivery!='to_owner' else {}),
                                   owner_context=owner,**({'conversation_messages':count} if count is not None else {}),
                                   **({'plan_reading':reading} if reading else {}),
                                   **({'continues':continuation, 'read_snapshot':read_snapshot} if continuation else {}),
                                   **({'retry_on_read_change':True} if continuation and retry_on_read_change else {}),
                                   **({'attachments':attachments} if attachments else {}),
                                   **({'awaiting_owner':clean(awaiting)} if awaiting else {}),
                                   **({'schedule':clean(schedule)} if schedule else {}),
                                   **({'recorded_changes':str(recorded_changes)[:RECORDED_CHANGES_CHARS]} if recorded_changes else {}),
                                   **({'recorded_effects':tuple(effects),
                                       'may_rejudge':lambda:second_judgment_allowed(judgments,budget)} if effects else {}),
                                   **({'missing_grants':tuple(grants)} if grants else {}))
 except Exception as exc:return goal_verdict('unavailable',reason='error:'+type(exc).__name__)
 if retry_on_read_change:
  from .work_download import INPUT_CHANGED
  if judged is INPUT_CHANGED:return INPUT_CHANGED
 outcome=getattr(judged,'outcome',None)
 if outcome not in ('yes','no'):
  from .conversation_handoff import READ_CHECKPOINT_SOURCE
  source=getattr(judged,'source',None)
  return goal_verdict('unavailable',reason='budget' if getattr(judged,'refused',None) else
                      'read_checkpoint' if source==READ_CHECKPOINT_SOURCE else 'undecided')
 note=getattr(judged,'note',None)
 note=clean(' '.join(note.split()))[:GOAL_GAP_CHARS] if isinstance(note,str) else None
 verdict=goal_verdict(outcome,clean(' '.join(str(getattr(judged,'value',None) or '').split()))[:GOAL_GAP_CHARS],note,getattr(judged,'retry_warranted',None))
 verdict.record_check=getattr(judged,'record_check',None) # #674
 gaps=getattr(judged,'grant_gap',())
 verdict.grant_gap=(None if gaps is None else tuple(gaps)) if outcome=='no' else () # #1453
 return verdict

def agency_report(goal,verified,failures,unknown,next_step,question=None):
 """The typed owner report of one run: requested / observed / failed / unknown / next.

 ``observed`` is Still's rendering of observed results (#598 H1), never
 model prose; ``failed`` are the typed failures of this run; ``unknown`` and
 ``next`` are bounded statements of what was not verified and the proposed
 step; ``question`` is the one question a ``needs_owner`` finish asks.  None
 of them says a step completed.  The service renders it
 (``conversation_projection.report_statement``).
 """
 return {'requested':str(goal or '')[:300],'observed':list(verified),
         'failed':[[tool,reason] for tool,reason in failures],
         'unknown':list(dict.fromkeys(item for item in unknown if item))[:REPORT_ITEMS+2],
         'next':next_step or None,'question':clip_keeping_links(question or '',600) or None}
