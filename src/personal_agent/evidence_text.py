"""Summarize tool evidence and render what recorded results support."""

import json
from collections import namedtuple

from . import work_status as ws
from .messages import msg
from .runtime_shared import (
    API_ACTIONS,
    BROWSER_ACTIONS,
    CALENDAR_UNCONFIGURED,
    CODE_ACTIONS,
    DELEGATE_FAILED,
    DELEGATE_INCOMPLETE,
    DRIVE_ACTIONS,
    DRIVE_UNCONNECTED,
    MAIL_ACTIONS,
    MAIL_ID_CHARS,
    MAIL_UNCONNECTED,
    MEMORY_REFUSALS,
    PREPARATION_PROPOSED,
    SEARCH_BACKED_ACTIONS,
    SETTINGS_PENDING,
    SKILL_ACTIONS,
    SKILL_EVIDENCE_KEYS,
    listed_digests,
    memory_proposal,
)


#: An effect a tool declined or deferred, whether the call still advanced
#: this Work, and (#690) whether it waits for a step only the owner can take
#: (a sign-in, a connection).  See ``withheld_effect``.
Withheld=namedtuple('Withheld','reason advanced owner_step',defaults=(False,))

def withheld_effect(name,result):
 """Why a tool that returned normally did not do the thing it was asked to do.

 A tool declines or defers in two ways.  Raising is already handled: the
 loop marks the turn failed and the reason reaches the owner.  The other
 way is to *return* a dict describing what was withheld - a held memory
 candidate, a settings draft awaiting confirmation - and that was invisible.
 The call was counted successful, the turn reported ``succeeded``, and the
 renderer #476 added is correct for a succeeded turn, so it handed the
 owner the model's "I remembered that" / "I scheduled that" unchallenged
 (#488).

 #818: a held memory candidate is since a recorded proposal the owner
 confirms (one Telegram tap or 내 기록), not a withheld effect; a write that
 raised still fails the call.

 Returns a ``Withheld``, or ``None`` when the tool did what was asked.  An
 empty search and an empty calendar window are
 *not* withheld effects: nothing was declined and the result already says
 what it found.

 ``advanced`` separates the two shapes this covers.  A held memory write
 delivered nothing the owner asked for, so a turn whose only call was that
 one is ``failed`` - claiming '일부 단계만 완료했습니다' when no step
 completed is the same unobserved claim one level down.  A settings draft
 and a partly finished specialist report are real, inspectable work with a
 step remaining, which is what ``partial`` already means.

 ``owner_step`` (#690): a missing connection or a page that needs the owner's
 sign-in advanced nothing either, but it waits for a step only the owner can
 take, so its Work is ``partial`` (waiting for the owner), never ``failed``
 (``withheld_partial``), on both routes.
 """
 if not isinstance(result,dict):return None
 # #818: a pending MemoryCandidate is a proposal the owner confirms, not a withheld effect.
 if memory_proposal(name,result):return None
 if name=='calendar_query' and result.get('needs_setup') is True:
  # #606 T5: nothing was read, so a model's schedule claim is unsupported.
  return Withheld(result.get('next_step') or CALENDAR_UNCONFIGURED,advanced=False,owner_step=True)
 if name in DRIVE_ACTIONS and result.get('needs_setup') is True:
  return Withheld(result.get('next_step') or DRIVE_UNCONNECTED,advanced=False,owner_step=True)
 if name in MAIL_ACTIONS and result.get('needs_setup') is True:
  return Withheld(result.get('next_step') or MAIL_UNCONNECTED,advanced=False,owner_step=True)
 if name in BROWSER_ACTIONS and result.get('state')=='login_required':
  # #656: the profile holds no session for this page; nothing was acted on.
  return Withheld(result.get('next_step') or msg('agent_runtime.this_page_needs_a_sign_in'),advanced=False,owner_step=True)
 if result.get('refused_because'):
  return Withheld(MEMORY_REFUSALS.get(result['refused_because'],
                                      msg('agent_runtime.memory_confirmation_required')),
                  advanced=False)
 # Keyed on the tool, not on the shape alone: a future connector returning
 # this shape with a remote ``next_step`` would otherwise push that text to
 # Telegram, where `_redact_reason` is the only guard.
 if name=='schedule_preparation' and result.get('requires_owner_acceptance'):
  # #659: proposed, not scheduled; real work with the owner's yes remaining.
  return Withheld(result.get('next_step') or PREPARATION_PROPOSED,advanced=True)
 if name=='settings_change' and result.get('applied') is False and result.get('requires_owner_confirmation'):
  # #814: drafted, not applied; real work with the owner's confirmation remaining.
  return Withheld(result.get('next_step') or SETTINGS_PENDING,advanced=True)
 if ws.has_incomplete_result(result.get('outcome')):
  # A nested run's own typed outcome.  A partly finished specialist report
  # is real work with a step remaining (`partial`); a specialist that
  # accomplished nothing advanced nothing, so a turn whose only call was
  # that one is `failed` - claiming '일부 단계만 완료했습니다' there is the
  # unobserved claim the memory case above already rejects (#493/#494).
  # Its report is not discarded: the stored response stays inspectable
  # behind the failed card without upgrading the outcome.
  partial=result['outcome']=='partial'
  return Withheld(DELEGATE_INCOMPLETE if partial else DELEGATE_FAILED,advanced=partial)
 return None

#: Result-level flags any tool may return that change what its result means
#: (#494).  A result carrying one is not a complete answer: "no files found"
#: after a capped or unconfigured search is not "there are no such files".
#: Keyed on the result shape, never on the tool, so a new tool that sets the
#: flag is covered without a branch of its own.
EVIDENCE_QUALIFIER_FLAGS=(('needs_setup','setup-required'),('truncated','truncated'),
                          # #1216: general response-truth flags (``api_requests.provenance``).
                          ('partial','partial'),('inconsistent','inconsistent'),('stale','stale'),('as_of_unknown','as-of-unknown'))

def evidence_qualifiers(result):
 """The typed qualifiers a tool result carries; ``[]`` for a complete result."""
 if not isinstance(result,dict):return []
 found=[label for key,label in EVIDENCE_QUALIFIER_FLAGS if result.get(key) is True]
 if isinstance(result.get('read_failures'),list) and result['read_failures']:found.append('partial')
 if ws.has_incomplete_result(result.get('outcome')) and result['outcome'] not in found:found.append(result['outcome'])
 # #630 review P1: a write that returned normally yet says it wrote nothing and nothing was written
 # before (a detached, missing, changed or unverifiable earlier result) did not do what it was asked.
 if result.get('saved') is False and result.get('already_saved') is False:found.append('not-done')
 return found

#: Qualifiers that make a call that ran count as incomplete for the Work outcome.
#: #752: ``truncated`` (a bounded view of a long page or result list) is not
#: one: whether the part read was enough is the goal judgment's; it stays an
#: Evidence qualifier.
INCOMPLETE_QUALIFIERS=('partial',
                       # #1216: data that does not add up, is older than asked, or has no known reference
                       # time does not answer a request for the current state; the owner is told why.
                       'inconsistent','stale','as-of-unknown',
                       # #630 review P1: the call's own result says it did not do the write.
                       'not-done')

#: What Still says in its own voice about a qualified result it summarises.
QUALIFIER_NOTES={
 'setup-required':msg('agent_runtime.a_needed_connection_isn_t_set'),
 'truncated':msg('agent_runtime.searching_or_reading_stopped_at_its'),
 'partial':msg('agent_runtime.partial_data'),
 'inconsistent':msg('agent_runtime.inconsistent_data'),
 'stale':msg('agent_runtime.stale_data'),
 'as-of-unknown':msg('agent_runtime.unknown_data_time'),
 'failed':msg('agent_runtime.step_incomplete'),
 'not-done':msg('agent_runtime.step_incomplete'),
}

#: #1216: response-truth qualifiers Still always tells the owner, whatever the outcome or the judgment.
DISCLOSED_QUALIFIERS=('stale','inconsistent','partial','as-of-unknown')
DISCLOSURE_TEXT=msg('agent_runtime.disclosure')

def work_disclosures(rows):
 """Still's own sentences for the response-truth qualifiers one Work's tool events recorded (#1216).

 ``rows`` are ``(tool, status, detail)`` tool events.  Keyed on the recorded
 Evidence shape (a provenance record carries ``freshness``), never on the
 tool, so any result with these semantics is covered; other qualified
 results keep their existing outcome rendering.
 """
 # #1329: one line per qualifier and reference time, naming every source that shares it.
 grouped={}
 lines=[]
 for _tool,status,detail in rows:
  try:data=json.loads(detail or '{}')
  except (TypeError,ValueError):continue
  evidence=data.get('evidence') if isinstance(data,dict) else None
  if _tool=='connector_read' and isinstance(evidence,dict) and evidence.get('trust_record_unavailable'):
   line=msg('agent_runtime.trust_record_capacity')
   if line not in lines:lines.append(line)
  if _tool=='connector_read' and status=='failed' and isinstance(evidence,dict) and evidence.get('trust_rung'):
   from .settings_orchestrator import TRUST_RUNG_LABELS
   rung=TRUST_RUNG_LABELS.get(evidence['trust_rung'])
   if rung:
    line=msg('agent_runtime.trust_rung_lowered', service=evidence.get('service', msg('agent_runtime.connection_label')), rung=rung)
    if line not in lines:lines.append(line)
  if status!='succeeded':continue
  if not isinstance(evidence,dict) or 'freshness' not in evidence:continue
  source=evidence.get('source') if isinstance(evidence.get('source'),dict) else {}
  where=f"{source.get('host') or ''}{source.get('path') or ''}" or msg('agent_runtime.unknown_label')
  for label in evidence.get('qualifiers') or ():
   if label in DISCLOSED_QUALIFIERS:
    sources=grouped.setdefault((label,evidence.get('as_of') or msg('agent_runtime.unknown_label')),[])
    if where not in sources:sources.append(where)
 return lines+[DISCLOSURE_TEXT.format(note=QUALIFIER_NOTES[label],source=', '.join(sources),as_of=as_of)
         for (label,as_of),sources in grouped.items()]

def evidence_summary(name,result):
 """Persist useful proof without duplicating private tool payloads in traces.

 Every summary also keeps the result's typed qualifiers, so the durable
 record of an unconfigured or capped read cannot read as a complete one.
 """
 if not isinstance(result,dict):return {'kind':'invalid-result'}
 summary=_evidence_detail(name,result)
 # #182 review: the declared authority a setup-required result names (it grants nothing), so a
 # call the bridge ran can park its Work as the direct route does (``recorded_local_authority_need``).
 if isinstance(summary,dict) and result.get('needs_setup') is True and isinstance(result.get('requires'),str):
  summary={**summary,'requires':result['requires'][:80]}
 # #899: what Still observed of a browser input or released submit (no payload).
 seen=result.get('observed_step') if name in BROWSER_ACTIONS else None
 if isinstance(seen,dict):summary={**summary,'observed_step':{'posted':seen.get('posted') is True,'approved':seen.get('approved') is True}}
 qualifiers=evidence_qualifiers(result)
 if qualifiers:summary['qualifiers']=qualifiers
 return summary

def _read_fields(result):
 """#1325: which fields a fixed-shape read returned, so a judgment can tell what was not read."""
 fields=result.get('read_fields')
 if not isinstance(fields,list):return {}
 out={'read_fields':[str(field)[:40] for field in fields[:24]]}
 if result.get('unread'):out['unread_via']='api_request'
 return out

def _evidence_detail(name,result):
 if name in CODE_ACTIONS:
  # #1380: what ran and where it went; never the code, its output or a request body.
  from .code_run import evidence
  return evidence(result)
 if name in API_ACTIONS:
  # #1216: provenance only; the response payload and the key are never recorded.
  from .api_requests import evidence
  return evidence(result)
 if name=='public_download':
  return {key:result[key] for key in ('artifact','received','total','revision','offset','stop_code') if key in result}
 if name in ('web_search','public_page_read','weather'):
  summary={'sources':result.get('sources',[])[:8],'result_count':len(result.get('results',[])),'retrieved_at':result.get('retrieved_at')}
  if name=='public_page_read' and result.get('kept_from_work'):
   summary['read_page_refs']=[{'work_id':result['kept_from_work'],'url':result['url']}]
  # #655: which configured provider answered this search, and the selectors sent.
  if name in SEARCH_BACKED_ACTIONS and result.get('provider'):
   summary['provider']=result['provider']
   if result.get('locale'):summary['locale']=result['locale']
   # #678: the connected AI's own search - its route and the queries it ran.
   # Its answer text is model-generated and never part of the Evidence.
   if isinstance(result.get('route'),str) and result['route']:summary['route']=result['route']
   if isinstance(result.get('search_queries'),list):
    summary['search_queries']=[str(query)[:200] for query in result['search_queries'][:5]]
  # #605: the owner-visible record says the call was composed by a separate
  # public task, not from the arguments the proposing worker wrote.
  if result.get('composed_by')=='agentos-public-task':
   # A count, never the dropped words themselves.
   summary.update(composed_by='agentos-public-task',excluded_terms=int(result.get('excluded_terms') or 0))
   # #826: what left, for the Work's information-use audit: the composed text
   # (stored secrets already removed), never coordinates.
   sent=result.get('sent') if isinstance(result.get('sent'),dict) else {}
   shown={key:str(sent[key])[:200] for key in ('query','city','country','mode') if isinstance(sent.get(key),str)}
   if shown:summary['sent']=shown
  # #627: which admitted source a location ref stood for; never coordinates.
  if isinstance(result.get('location_source'),dict):
   summary['location_source']={key:result['location_source'].get(key) for key in ('ref','kind','freshness')}
  return summary
 if name=='schedule_preparation':
  # #659: which preparation, its state and slot; never the goal text.
  return {key:result.get(key) for key in ('preparation_id','kind','state','scheduled','requires_owner_acceptance',
                                          'due','recurrence','delivery','accepted_by','every_minutes','until','max_runs')} | (
   {'check':result['check']} if 'check' in result else {})
 if name=='update_check_state':return {key:result[key] for key in ('keys','bytes','state','reason') if key in result}
 if name=='entrusted_line':
  # #798: which line, its version and state; never the brief's text.
  # #1767: a today-scope rule save leaves the version alone; its evidence is the day and a count, never the rule text.
  today=result.get('today_rules') if isinstance(result.get('today_rules'),list) else None
  return {key:result.get(key) for key in ('line_id','version','state','restated','changed','money_rules','receipt','read_back','line_record','pace','terms_state') if key in result}|(
   {'today_rules':len(today),'today_rule_day':result.get('day'),'changed':True} if today is not None else {})|(
   {'lines':len(result.get('lines') or [])} if 'lines' in result else {})
 if name=='tell_owner':return {'sent':bool(result.get('sent')),'channel':result.get('channel')}
 if name=='ask_location':return {'requested':bool(result.get('requested')),'channel':result.get('channel'),
                                 **({'with_answer':True} if result.get('with_answer') else {})}
 # #814: which settings were read / which draft waits; never a value beyond the fixed choices.
 if name=='capability_search':return {key:result.get(key) for key in ('source','sent','provider','sources','result_count','retrieved_at','contacted','cached','state','completeness')}
 if name=='settings_read':return {'category':result.get('category'),'settings':sorted(result.get('settings') or {})}
 if name=='information_use':
  # #826 review: which categories of the earlier Work's audit this Work read (names and a count, never items).
  audit=result.get('audit') if isinstance(result.get('audit'),dict) else {}
  lookups=(audit.get('sent_to') or {}).get('lookups') if isinstance(audit.get('sent_to'),dict) else None
  return {'work_id':result.get('work_id'),'recorded':bool(result.get('recorded')),
          'categories':[str(row.get('category'))[:40] for row in audit.get('used') or () if isinstance(row,dict)][:12],
          'lookup_count':len(lookups) if isinstance(lookups,list) else 0}
 if name=='settings_change':
  # #619: ``unattended``: a scheduled run checked the change and drafted nothing.
  return {key:result.get(key) for key in ('draft_id','category','setting','before','after','requires_owner_confirmation','applied',
                                           'unattended','undo_of') if (key not in ('unattended','undo_of') or result.get(key) is True
                                           or key=='undo_of' and result.get(key))}
 # #961: which exact skill revision (and file) this Work read; never its text.  #32: whether only its
 # usage header was read, and an advisory method-gap note.
 if name in SKILL_ACTIONS:return {key:result.get(key) for key in SKILL_EVIDENCE_KEYS if result.get(key)}
 if name=='propose_current_state':
  # #627: whether the hypothesis was recorded and why not; not its value.
  return {'recorded':bool(result.get('recorded')),'state_ref':result.get('state_ref'),'predicate':result.get('predicate'),
          'kind':result.get('kind'),'reason':result.get('reason'),'superseded':result.get('superseded')}
 if name=='find_files':
  return {'file_count':len(result.get('files',[])),'files':[{'root_id':f.get('root_id'),'path':f.get('path')} for f in result.get('files',[])[:12] if isinstance(f,dict)],
          # #151: whether the search stopped before every match was listed, and which items it listed.
          'truncated':bool(result.get('truncated')),
          'item_digests':listed_digests({'root_id':f.get('root_id'),'path':f.get('path')} for f in result.get('files',[]) if isinstance(f,dict))}
 if name=='drive_search':
  return {**_read_fields(result),'file_count':len(result.get('files',[])),'files':[{'file_id':str(f.get('file_id') or '')[:200],'name':str(f.get('name') or '')[:120]} for f in result.get('files',[])[:12] if isinstance(f,dict)],
          'item_digests':listed_digests({'file_id':str(f.get('file_id') or '')[:200]} for f in result.get('files',[]) if isinstance(f,dict)),
          'truncated':bool(result.get('truncated')),'needs_setup':bool(result.get('needs_setup'))}
 if name=='drive_read':
  return {'file_id':str(result.get('file_id') or '')[:200],'name':str(result.get('name') or '')[:120],'kind':result.get('kind'),
          'characters':len(result.get('content','')),'truncated':bool(result.get('truncated')),'needs_setup':bool(result.get('needs_setup'))}
 if name=='browser_history_search':
  return {key:result[key] for key in ('query','after','before') if key in result} | {
   'profiles':[{key:row[key] for key in ('profile','row_count','status') if key in row}
               for row in result.get('profiles',())]}
 if name=='mail_search':
  # #150: ids and a count only; subject, sender and date are private mail metadata.
  return {'message_count':len(result.get('messages',[])),'message_ids':[str(m.get('message_id') or '')[:MAIL_ID_CHARS] for m in result.get('messages',[])[:20] if isinstance(m,dict)],
          'item_digests':listed_digests(str(m.get('message_id') or '')[:MAIL_ID_CHARS] for m in result.get('messages',[]) if isinstance(m,dict)),
          'truncated':bool(result.get('truncated')),'needs_setup':bool(result.get('needs_setup'))}
 if name=='mail_read':
  return {'message_id':str(result.get('message_id') or '')[:MAIL_ID_CHARS],'mime_type':str(result.get('mime_type') or '')[:80],
          'characters':len(result.get('content','')),'truncated':bool(result.get('truncated')),'needs_setup':bool(result.get('needs_setup'))}
 if name=='read_file':
  return {'root_id':result.get('root_id'),'path':result.get('path'),'kind':result.get('kind'),'locations':result.get('locations',[])[:12],'characters':len(result.get('content','')),'truncated':bool(result.get('truncated')),
          # #182: a reference read's identity and content version (no content), for a later save's sources.
          **({'citation':result['citation']} if isinstance(result.get('citation'),dict) else {})}
 if name=='save_note':return {'saved':bool(result.get('saved')),'id':result.get('id')}
 # #182: the new result file's name and the reference paths it cites; never its content.
 if name=='save_result':return {'saved':bool(result.get('saved')),'id':result.get('id'),'path':result.get('path'),
                                'cited':[str(path)[:200] for path in result.get('cited') or ()][:20],
                                'needs_setup':bool(result.get('needs_setup')),'requires':result.get('requires')}
 # #794: the receipt only - never the forgotten content (list results are counted, not copied).
 if name=='forget_record':return ({key:result.get(key) for key in ('action','receipt','operation','kind','state','items','counts','undo_until','code',
                                                                  # #380: content-free scope, so the judgment can check the reply's account.
                                                                  'local_scope_only','outside_scope') if result.get(key) is not None}
                                 # #380: a kept forget (#367) can be undone at any time; a deletion never.
                                 |({'can_undo':result.get('state')=='forgotten'} if result.get('action') in ('forget','delete') else {})
                                 |({'undoable':len(result['undoable'])} if isinstance(result.get('undoable'),list) else {})
                                 # #367: a find records how many candidates it showed, never their text.
                                 |({'found':len(result['messages'])} if isinstance(result.get('messages'),list) else {}))
 if name=='save_memory':return {'saved':result.get('state')=='current','id':result.get('id'),'memory_key':result.get('memory_key'),'supersedes':result.get('supersedes'),'state':result.get('state'),'refused_because':result.get('refused_because'),
                                 # #918 slice (a): the owner's worker saved it at once (told afterwards, with undo).
                                 'auto_saved':bool(result.get('auto_saved')),
                                 # #794 phase 3: the previous value was wrong (corrected), not outdated.
                                 **({'correction':True} if result.get('correction') is True else {})}
 if name=='list_memory':
  # #826: the keys of the rows read (references for the information-use audit), never their values.
  rows=[row for row in result.get('memories',[]) if isinstance(row,dict)]
  return {'memory_count':len(result.get('memories',[])),'memory_keys':[str(row.get('memory_key') or '')[:80] for row in rows[:20]]}
 if name=='search_conversation':
  from .memory_service import conversation_refs
  refs=conversation_refs(result.get('exchanges') or [])
  return {'exchange_count':len(refs),'exchange_refs':refs,'budget_exhausted':bool(result.get('budget_exhausted')),
          'read_chars':int(result.get('read_chars') or 0),
          'read_result_work_ids':result.get('read_result_work_ids') or [],
          'read_result_count':result.get('read_result_count') or 0,
          'read_page_refs':[{'work_id':page['work_id'],'url':str(page['url'])[:200],
                             **({'signed_in':True} if page.get('signed_in') is True else {})}
                            for page in result.get('read_pages') or () if isinstance(page,dict)]}
 if name=='search_memory':
  rows=[row for row in result.get('memories',[]) if isinstance(row,dict)]
  refs=[]
  for row in rows[:20]:
   created=row.get('created')
   try:
    from datetime import datetime, timezone
    saved_at=datetime.fromtimestamp(float(created),timezone.utc).isoformat(timespec='seconds') if created is not None else None
   except (TypeError,ValueError,OverflowError,OSError):saved_at=None
   refs.append({'id':str(row.get('id') or '')[:80],'memory_key':str(row.get('memory_key') or '')[:80],
                'work_ref':str(row.get('work_ref') or '')[:80] or None,'saved_at':saved_at})
  return {'memory_count':len(rows),'memory_keys':[str(row.get('memory_key') or '')[:80] for row in rows[:20]],
          'query_terms':[str(term)[:40] for term in result.get('query_terms',[])[:12]],
          'memory_refs':refs,
          'search_mode':result.get('search_mode'),'truncated':bool(result.get('truncated'))}
 if name=='calendar_query':
  # #826: which entries were read - title and start only (credential shapes removed), never descriptions.
  from .bounded_execution import SECRET_PATTERN
  events=[row for row in result.get('events',[]) if isinstance(row,dict)]
  def start(row):
   value=row.get('start')
   return str((value.get('dateTime') or value.get('date')) if isinstance(value,dict) else value or '')[:25]
  # #1325: what was read comes before the items, so a bounded observation line keeps it.
  return {**_read_fields(result),'event_count':len(events),'events':[{'id':str(row.get('id') or '')[:80],'title':SECRET_PATTERN.sub('[redacted]',str(row.get('summary') or ''))[:60],
                                              'start':start(row)} for row in events[:12]]}
 if name=='list_roots':
  return {'root_count':len(result.get('roots',[])),'roots':[str(row.get('name') or '')[:60] for row in result.get('roots',[])[:12] if isinstance(row,dict)]}
 if name=='list_notes':return {'note_count':len(result.get('notes',[]))}
 if name=='delegate_agent':return {'agent_id':result.get('agent_id'),'model':result.get('model'),'report_characters':len(result.get('report',''))}
 if name=='list_agents':return {'agent_count':len(result.get('agents',[]))}
 if name in BROWSER_ACTIONS:
  # #656: the mediated page state only, without its text: a URL without
  # query/fragment, the title, the element count and what was redacted.
  summary={'state':result.get('state'),'url':result.get('url'),'title':result.get('title'),
           'element_count':len(result.get('elements',[])),'characters':len(result.get('text','')),
           'redacted_values':int(result.get('redacted_values') or 0),'found':result.get('found')}
  if result.get('layout')=='desktop':summary['layout']='desktop'   # #572
  presentation=result.get('presentation')
  if isinstance(presentation,dict):
   summary['presentation']={key:presentation[key] for key in ('requested','applied','unsupported','observed')
                            if key in presentation}
  if result.get('link_opened') is True:summary['link_opened']=True   # #971: a press run as opening the link's address
  signed=result.get('provider_sign_in')
  if isinstance(signed,dict) and signed.get('state') in ('available','returned','unconfirmed'):
   # #636: the site and the provider host a re-sign-in went through (hosts only), for the receipt and the audit.
   summary['provider_sign_in']={key:str(signed.get(key) or '')[:120] for key in ('site','provider','state')}
   if isinstance(signed.get('chain'),list):summary['provider_sign_in']['chain']=[str(host)[:120] for host in signed['chain'][:8]]
  loaded=result.get('loaded')
  if isinstance(loaded,dict):
   # #11: the load-more operation and its outcome, never the loaded text.
   summary['loaded']={'rounds':loaded.get('rounds'),'stopped':loaded.get('stopped'),'new_content':loaded.get('new_content') is True,
                      'characters':len(str(loaded.get('text') or '')),
                      # Partial text (more appeared than the read returns) and a navigation the page
                      # tried while loading more, cancelled, stay visible to an audit (#11 review).
                      'text_truncated':loaded.get('text_truncated') is True,
                      'navigation_refused':loaded.get('navigation_refused') is True}
  return summary
 return {'keys':sorted(result)[:10]}

#: Still's own words when a tool ran and nothing describes its result.  It
#: reports that a tool ran; it never characterises the request as done (#490).
FALLBACK_UNDESCRIBED=msg('agent_runtime.the_tools_finished_but_i_didn')

#: Results that are another model's prose, not an observed fact.
UNVERIFIABLE_RESULTS=('delegate_agent','a2a_message')
