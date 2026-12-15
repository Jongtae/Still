"""Loop helpers for one Work's tool loop: path keys and the repeat guard, the alternative nudge, concurrent reads and the read-overlap check."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import threading

from .completion_judgment import (
    FINISH_ACTION,
    FINISH_DEFINITION,
    observed_part,
)
from .lookup_privacy import EvidenceLog
from .manifests import HOST_TOOLS
from .messages import msg
from .quickstart_store import copy_read_checkpoint_context
from .runtime_shared import (
    API_ACTIONS,
    BROWSER_ACTIONS,
    check_arguments,
    CODE_ACTIONS,
    CONCURRENT_CALL_READS,
    EFFECT_FREE_READS,
    INTERNAL_STATE_ACTIONS,
    LINE_ACTIONS,
    NETWORK_READS,
    PAGE_LOAD_EFFECTS,
    PAGE_STEP_ACTIONS,
    REPEAT_PAGE_STEP_TEXT,
    REPEAT_PATH_TEXT,
    SEARCH_BACKED_ACTIONS,
    split_status,
    ToolError,
)

def repeat_path_error(action):
 """The ``repeat_path`` refusal of one repeated path (#657), worded for its kind of action (#617)."""
 return ToolError(REPEAT_PAGE_STEP_TEXT if action in PAGE_STEP_ACTIONS else REPEAT_PATH_TEXT,'repeat_path',ran=False)

ALTERNATIVE_NUDGE=('Path check: the last path did not yield the goal. Choose a different path (another provider, a rewritten '
                   'query, the site\'s own search, another result or another route) or ask the owner one specific question. '
                   'Do not repeat the same call.')

def _normalized(value):
 return ' '.join(str(value if value is not None else '').split()).casefold()

def result_page_digest(result):
 """Digest of a page state a tool returned (``state`` + ``url``), or None."""
 if not isinstance(result,dict) or not isinstance(result.get('state'),str) or 'url' not in result:return None
 view={key:result.get(key) for key in ('state','url','title','text','elements')}
 return hashlib.sha256(json.dumps(view,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()

def canonical_search_args(args,default_provider=''):
 """A search's arguments with its omitted selectors made explicit (#657).

 An omitted or blank ``provider`` is the owner's current default option and
 an omitted or blank ``locale`` is '', so ``web_search(query=x)`` and
 ``web_search(query=x, provider=<default>)`` are one path.
 """
 canon=dict(args)
 canon['provider']=str(args.get('provider') or '').strip() or str(default_provider or '')
 canon['locale']=str(args.get('locale') or '').strip()
 return canon

def path_key(action,args,page=None):
 """The identity a repeated path is checked on (#657), or None.

 A search is the same path when every argument matches after whitespace and
 case normalisation (query, provider, locale, mode); a page step is the same
 when action, target, input digests and the declared ``effect`` match on the
 same page digest (#620: a step re-declared ``payment`` after a refusal is
 another call).  Other actions keep the exact-argument ``duplicate_call`` guard.
 """
 if action in SEARCH_BACKED_ACTIONS:
  return json.dumps([action,sorted((key,_normalized(value)) for key,value in args.items())],ensure_ascii=False)
 if action in PAGE_STEP_ACTIONS and page:
  # Digests only: typed text (possibly a password or card number, #656) is
  # never held, even in memory, as part of a key.
  return json.dumps([action,sorted((key,hashlib.sha256(_normalized(value).encode()).hexdigest())
                                   for key,value in args.items()),page])
 return None

#: #620 (OpenHands StuckDetector): failures that say nothing about the call's own input - a
#: timeout, a busy browser, a destination check that could not finish, a rate limit or server
#: fault (``transient_failure``) - so the same call may run once more.
TRANSIENT_STEP_CODES=frozenset({'transient_failure','browser_timeout','browser_busy','destination_check_timeout',
                                'destination_check_failed','dns_timeout'})

#: #620: how many times the same call may run again after such a failure.
TRANSIENT_RETRIES=1

#: #620: the loop guard's own refusals; they ran nothing, so they ask for no different path.
LOOP_GUARD_CODES=frozenset({'repeat_path','duplicate_call'})

def loop_outcome(action,args,observation):
 """Settle a failed call as ``not_run``, ``transient`` or ``failed`` (#620, #1111).

 A pre-dispatch refusal leaves no attempt. A transient failure permits a
 bounded retry for a read or a page load. Unknown effects keep their attempt.
 """
 observation=observation if isinstance(observation,dict) else {}
 if observation.get('ran') is False:return 'not_run'
 if observation.get('code') not in TRANSIENT_STEP_CODES or observation.get('effect')=='unknown':return 'failed'
 declared=args.get('effect') if isinstance(args,dict) else None
 if (action in EFFECT_FREE_READS or concurrent_read(action,args)
     or action in PAGE_STEP_ACTIONS and declared in PAGE_LOAD_EFFECTS):return 'transient'
 return 'failed'

def loop_observation(action,result):
 """Digest the observed data, ignoring the read's retrieval bookkeeping (#1111)."""
 view=observed_part(result)
 if isinstance(view,dict):
  view={key:value for key,value in view.items() if key not in ('retrieved_at','contacted','cached')}
  # The call's own input echo (query, sent) is already in the canonical path key.
  if action in SEARCH_BACKED_ACTIONS:view.pop('query',None);view.pop('sent',None)
  provenance=view.get('provenance')
  if isinstance(provenance,dict):
   provenance={key:value for key,value in provenance.items() if key not in ('retrieved_at','age_seconds','attempts')}
   if provenance.get('as_of_source')=='live-record':provenance.pop('as_of',None)
   view['provenance']=provenance
 return hashlib.sha256(json.dumps(view,sort_keys=True,ensure_ascii=False,default=str).encode()).hexdigest()

def loop_keys(capabilities,guard,name,args,action,page):
 """Check admission without consuming an attempt (#657, #620, #1111).

 Return the exact key, guard keys, next attempt number, canonical args,
 read and refresh flags, and any refusal. Refreshing bypasses the memo.
 A dispatched write reserves its exact key, and browser steps use page paths.
 Source revisions and canonical search selectors stay part of the keys.
 """
 revision=capabilities.source_revision(action,args) if hasattr(capabilities,'source_revision') else None
 cache_key=json.dumps([name,args] if revision is None else [name,args,revision],sort_keys=True)
 stateful=action in BROWSER_ACTIONS
 read=not stateful and (action in EFFECT_FREE_READS or concurrent_read(action,args))
 exact=guard.scoped(cache_key,read)
 attempt=len(guard.history.get(exact,()))+1
 # Checkpoint previews are local. A sandbox run can broker writes, so it keeps its existing memo policy.
 refresh=read and action not in CODE_ACTIONS and not (action=='public_download' and args.get('operation')=='preview') and (
     action=='calendar_query' or HOST_TOOLS[action].open_world)
 keyed=canonical_search_args(args,capabilities.default_search_provider()) if action in SEARCH_BACKED_ACTIONS else args
 path=guard.scoped(path_key(action,keyed,page),read)
 refusal=None
 if guard.refused(path):refusal=repeat_path_error(action)
 elif not stateful and (guard.refused(exact) if read else attempt>1):
  refusal=ToolError(msg('agent_runtime.duplicate_tool_call'),'duplicate_call',ran=False)
 return exact,(path,exact),attempt,keyed,read,refresh,refusal

class LoopGuard:
 """One run's stuck detector (#620), adopting OpenHands' ``StuckDetector``.

 An external read may run again until two successive observations match.
 Pending calls, observed local reads and page steps on the same page remain
 guarded. Only bounded transient retries are allowed after dispatch failures.
 A refusal before dispatch releases the key and leaves read scope intact.
 A write that ran or may have run advances that scope.
 """
 def __init__(self,history=None,writes=0):
  self.history={key:list(value) for key,value in (history or {}).items()};self.writes=writes

 def copy(self):
  return LoopGuard(self.history,self.writes)

 def scoped(self,key,read):
  """``key`` scoped to the writes so far when the call is a read."""
  return json.dumps([key,self.writes]) if read and key is not None else key

 def refused(self,key):
  if key is None:return False
  seen=self.history.get(key)
  if not seen:return False
  return not (seen[-1].startswith('observation:') or
              seen[-1]=='transient' and seen.count('transient')<=TRANSIENT_RETRIES)

 def admit(self,*keys):
  for key in keys:
   if key is not None:self.history.setdefault(key,[]).append('pending')

 def settle(self,outcome,*keys,write=False,observation=None):
  """Settle pending keys and advance read scope only for a write that may have run."""
  settled=False
  for key in keys:
   seen=self.history.get(key) if key is not None else None
   if not seen or seen[-1]!='pending':continue
   settled=True
   if outcome=='not_run':
    seen.pop()
    if not seen:del self.history[key]
   elif observation is not None:
    current='observation:'+observation
    seen[-1]='seen' if seen[-2:-1]==[current] else current
   else:seen[-1]=outcome
  if settled and write and outcome!='not_run':self.wrote()

 def wrote(self):
  self.writes+=1

def alternative_kind(action,args,last_search,after_failure):
 """What kind of different path this call is, or None when it is not one.

 ``provider_switch``: the same query to another provider, or another provider
 after a failed path; ``query_rewrite``: another search input after a failed
 path; ``route_change``: another action after a failed path.
 """
 if action in SEARCH_BACKED_ACTIONS and last_search is not None:
  same_query=_normalized(args.get('query'))==_normalized(last_search.get('query'))
  if _normalized(args.get('provider'))!=_normalized(last_search.get('provider')) and (same_query or after_failure):
   return 'provider_switch'
  return 'query_rewrite' if after_failure else None
 return 'route_change' if after_failure else None

#: #1564: a line's append-only bookkeeping (a decision, its settlement, a lesson).  It changes nothing outside
#: Still and not what the line does, so a re-delegation of the same run carries it forward instead of stopping.
LINE_BOOKKEEPING=frozenset({'decide','settle','learn'})

def line_bookkeeping_call(action,status,detail):
 evidence=(detail or {}).get('evidence') if isinstance((detail or {}).get('evidence'),dict) else {}
 return action in LINE_ACTIONS and status=='succeeded' and evidence.get('line_record') in LINE_BOOKKEEPING

def _external(trail):
 # #818: a memory proposal concludes like internal bookkeeping too.
 return [row for row in trail if row[0] not in INTERNAL_STATE_ACTIONS and row[1]!='proposed']

#: #16 slice 1: at most this many reads admitted by concurrent_read (as on the CLI route) run together.
CONCURRENT_READ_LIMIT=4

def concurrent_read(action,args):
 """Whether one call changes nothing and may run while other such calls run (#386, #16 generalized).

 Keyed on the call's effect, never on a tool's service or task: an effect-free read, or an
 ``api_request`` whose effective effect (the declaration, floored by the method) is ``read``.
 """
 if action in API_ACTIONS:
  from .api_requests import effective_effect
  args=args if isinstance(args,dict) else {}
  return not args.get('reconcile_receipt') and effective_effect(args.get('method'),args.get('effect'))=='read'
 return action in CONCURRENT_CALL_READS

def reads_search_results(action):
 """Whether a read's scope includes what this Work's searches returned (#23), so it waits for searches before it (#16, #386)."""
 return action=='public_page_read'

class ReadOverlap:
 """Independent reads of one model turn, by the call's effect class (#16 slice 1).

 Admission uses ``concurrent_read``, the same predicate as the CLI route, and
 the loop's schema, duplicate, repeat and memo checks on copies of its state.
 Effects, stateful calls and ``finish`` close a group. Reads whose scope uses
 search results wait for earlier searches. The Work budget must cover every
 attempt, including a transient retry only for ``NETWORK_READS`` and two turns
 per native search. Stop and deadline are checked per read in ``execute``.

 Results, records and Evidence are replayed in call order. Each read thread
 holds records and Evidence appends in one ordered list until the walk reaches
 that call; Evidence provenance is labelled by the real append on replay.
 Already-sent reads finish on interruption; queued reads still check Stop.
 """
 def __init__(self,capabilities,specs):
  self.capabilities,self.specs=capabilities,specs
  self.started={};self.reached=set();self.sink=None;self.local=threading.local()

 def admitted(self,call,guard):
  """``(name, args)`` when the loop would send this call as an effect-free read, else None.

  The prediction advances a copy of the loop's guard with pending calls.
  """
  function=call.get('function') if isinstance(call,dict) and isinstance(call.get('function'),dict) else {}
  name=function.get('name')
  if not isinstance(name,str) or name==FINISH_ACTION:return None
  try:args=json.loads(function.get('arguments','{}'))
  except (TypeError,ValueError):return None
  args,_status=split_status(args)
  spec=self.specs.get(name)
  if not spec:return None
  try:check_arguments(spec,args)
  except (ValueError,TypeError,AttributeError):return None
  tool=self.capabilities.tools.get(name) or {}
  action=tool.get('host_action')
  if not concurrent_read(action,args):return None
  memo_key,guarded,_attempt,_keyed,_read,refresh,refusal=loop_keys(self.capabilities,guard,name,args,action,None)
  if refusal is not None or not refresh and memo_key in self.capabilities.memo:return None
  guard.admit(*guarded)
  return name,args,action

 def group(self,calls,index,guard):
  """The consecutive effect-free reads from ``index`` the loop would send, as ``(call_id, name, args)``."""
  guard=guard.copy();members=[];searched=False
  for call in calls[index:]:
   plan=self.admitted(call,guard)
   if plan is None:break
   name,args,action=plan
   if reads_search_results(action) and searched:break
   searched=searched or action in SEARCH_BACKED_ACTIONS
   members.append((call['id'],name,args,action))
  return members

 def covered(self,members):
  """Whether the Work budget covers each read and every possible transient retry."""
  budget=getattr(self.capabilities,'budget',None)
  if budget is None or budget.interrupted():return False
  need=sum(2 if action in NETWORK_READS else 1 for _id,_name,_args,action in members)
  if budget.attempts-budget.attempts_used<need:return False
  # A native search provider spends a model turn per request, and its transient retry another.
  searches=sum(1 for _id,_name,_args,action in members if action in SEARCH_BACKED_ACTIONS)
  return budget.turn_limit()-budget.turns_used>=2*searches

 def start(self,calls,index,guard):
  """At the walk's ``index``: start the group of reads that begins here, if any."""
  if index in self.reached:return
  members=self.group(calls,index,guard)
  self.reached.update(range(index,index+max(1,len(members))))
  if len(members)<2 or not isinstance(self.capabilities.evidence,EvidenceLog) or not self.covered(members):return
  if self.sink is None:
   self.sink=self.capabilities.record
   self.evidence=self.capabilities.evidence;self.evidence_hold=self.evidence._hold
   self.evidence._hold=self.local
   local,sink=self.local,self.sink
   def routed(*args,**kwargs):
    held=getattr(local,'held',None)
    if held is None:return sink(*args,**kwargs)
    held.append((sink,args,kwargs))
   self.capabilities.record=routed
  def run(name,args,held):
   self.local.held=held
   try:return self.capabilities.execute(name,args)
   finally:self.local.held=None
  pool=ThreadPoolExecutor(max_workers=min(len(members),CONCURRENT_READ_LIMIT),thread_name_prefix='still-read')
  try:
   for call_id,name,args,_action in members:
    held=[]
    self.started[call_id]=(pool.submit(copy_read_checkpoint_context().run,run,name,args,held),held,name,args)
  finally:pool.shutdown(wait=False)

 def result(self,call_id,name,args):
  """This call's read: its overlapped result when one was started for exactly it, else run now."""
  started=self.started.pop(call_id,None)
  if started is None or (started[2],started[3])!=(name,args):
   if started is not None:self._discard(started)
   return self.capabilities.execute(name,args)
  future,held,_name,_args=started
  try:return future.result()
  finally:
   for sink,args_,kwargs in held:sink(*args_,**kwargs)

 def _discard(self,started):
  try:started[0].exception()
  except Exception:pass

 def settle(self):
  """End of the turn: wait for any read the walk never reached, and restore the record sink."""
  for started in list(self.started.values()):self._discard(started)
  self.started.clear()
  if self.sink is not None:
   self.capabilities.record=self.sink;self.sink=None
   self.evidence._hold=self.evidence_hold

def loop_definitions(definitions):
 """The tool list the direct-API loop sends for ``capabilities.definitions()`` (#825 records it)."""
 # #657: the loop-internal completion claim, offered beside the host tools.
 # `finish` is reserved (manifests.RESERVED_TOOL_IDS); should a tool of that
 # name ever reach this list, the loop's own definition replaces it.
 return [*(d for d in definitions if d['function']['name']!=FINISH_ACTION),FINISH_DEFINITION]
