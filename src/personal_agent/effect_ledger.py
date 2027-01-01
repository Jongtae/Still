"""The Work ledger and the effect records the runtime reads before and after a consequential call."""

from contextlib import nullcontext
from datetime import datetime, timezone
from graphlib import CycleError, TopologicalSorter
import json
import logging
import math
import sqlite3
import time

from . import work_status as ws
from .manifests import HOST_TOOLS
from .messages import msg
from .preparations import preparation_of
from .prompt_files import prompt
from .runtime_shared import (
    _url_parts,
    API_ACTIONS,
    BROWSER_ACTIONS,
    EFFECT,
    EFFECT_UNKNOWN,
    observed_page_load,
    ToolError,
    WORK_DEADLINE_SECONDS,
)

LOG = logging.getLogger('personal_agent.service')

#: One durable budget row per original Work, shared by host and CLI processes.
WORK_LEDGER_KEY='work_budget'

#: #627 (E4 of #614): the one continuation count of a request.  Every time an owner act continues a
#: paused Work - a settings or setup prerequisite completed, a step approval or sign-in, a budget
#: Continue - one queued continuation receipt is recorded; at most this many per request (its whole
#: request chain), read through the one continuation rule (``continuation_reasons`` reason
#: ``limit``).  It replaces the overlapping eight-resume counts and the separate three-renewal cap
#: (``MAX_OWNER_RENEWALS``).  Adopted from the OpenAI Agents SDK's single run limit (``max_turns``)
#: and LangGraph's ``recursion_limit``: one finite bound, kept across interrupts and resumes.
MAX_CONTINUATIONS=8

#: The receipts that count (``tool_events.tool``, status ``queued``).
CONTINUATION_RECEIPTS=('settings_continuation','action_continuation')

def continuation_count(db,job_id):
 """How many continuations the request of ``job_id`` has queued (#627), across its request chain.

 Read from the durable queued receipts, so it survives a restart and is counted in the same
 transaction that queues the next one.  An unreadable chain counts as the limit (fails closed).
 """
 try:chain=[work['id'] for work in WorkLedger.request_chain(db,job_id)]
 except ValueError:return MAX_CONTINUATIONS
 marks=','.join('?'*len(chain))
 return db.execute(f"SELECT count(*) FROM tool_events WHERE job_id IN ({marks}) AND tool IN (?,?) AND status='queued'",
                   (*chain,*CONTINUATION_RECEIPTS)).fetchone()[0]

def renew_for_owner_prerequisite(db,job_id,*,budget_continue=False):
 """Give a paused Work a fresh allowance because the owner completed its prerequisite (#1445).

 Called inside the transaction that queues the continuation.  The owner's confirmation and
 input are a human boundary, like a new request: without this, a Work that spent its turns
 discovering and proposing the setup resumed with none left (rehearsal: "모델 호출 한도(9회)").
 Never for an active run.  #627: bounded by the one continuation count (``MAX_CONTINUATIONS``),
 which the caller's continuation rule checked before queueing; there is no separate renewal cap.
 A budget-continue renews only the run its offer was made for.  Returns whether it renewed.
 """
 try:root=WorkLedger.request_chain(db,job_id)[-1]['id']
 except ValueError:return False
 key=f'{WORK_LEDGER_KEY}:{root}'
 found=db.execute('SELECT value FROM config WHERE key=?',(key,)).fetchone()
 try:row=WorkLedger._validate(json.loads(found[0])) if found else None
 except (TypeError,ValueError):return False
 if row is None or row['active']:return False
 # The exact owner offer is enforced by the queue transaction.
 if budget_continue and row.get('active_work_id',root)!=job_id:return False
 row.pop('renewals',None)  # the pre-#627 separate renewal cap
 row.update(dict.fromkeys(LEDGER_COUNTERS,0),remaining_seconds=WORK_DEADLINE_SECONDS,epoch=row['epoch']+1)
 db.execute('UPDATE config SET value=? WHERE key=?',(json.dumps(row),key))
 return True

class LedgerSuperseded(ValueError):
 """This run no longer holds its request's budget: another run resumed or continued it (#617)."""

#: #617: why a ledger refuses a step (``WorkLedger.lapse``/``refusal``), as the code and text a
#: refused step reports; a fault reading the record is not the deadline, a newer run is not either.
BUDGET_LAPSES={'deadline':'deadline_exceeded','superseded':'run_superseded','unavailable':'budget_unavailable'}

#: The integer counters one request's ledger row keeps; #1760 added ``host_judgments``.
LEDGER_COUNTERS=('attempts','turns','nudges','presentation','host_judgments')

class WorkLedger:
 """Cumulative counters and remaining active time in the existing Work row.

 ``fresh=True`` opens a host run: it resumes a paused deadline, never resets
 counters or replenishes time. Bridges inherit the active run. Each resume
 advances an epoch so an old process cannot spend or pause a later run.
 Interrupted active runs conservatively retain their original deadline.
 ``existing_only`` attaches a late/optional worker without ever creating a row.
 """
 def __init__(self,store,job_id,*,seconds=WORK_DEADLINE_SECONDS,wall=time.time,fresh=False,existing_only=False):
  self.store,self.job_id,self.wall=store,job_id,wall
  self.key=f'{WORK_LEDGER_KEY}:{job_id}'
  self.epoch=None;self.opened=None
  try:
   row=self._change(lambda row:None,open_seconds=seconds,fresh=fresh,existing_only=existing_only)
   self.deadline,self.epoch=row['deadline'],row['epoch']
  except Exception as exc:
   self.deadline=wall();self.epoch=-1  # corrupt/unavailable storage fails closed
   # #617: why it failed, so a refused step says so rather than "time limit".
   self.opened='superseded' if isinstance(exc,LedgerSuperseded) else 'unavailable'

 @staticmethod
 def request_chain(db,job_id):
  """Follow host-recorded retries/input continuations, never ordinary references.

  Reuse canonical Work relations and consumed input bindings. A missing,
  cyclic or cross-owner chain cannot turn into a fresh allowance.
  """
  from .context_observations import continuation_request
  chain=[];seen=set()
  while job_id not in seen and len(chain)<32:
   work=db.execute('SELECT * FROM jobs WHERE id=?',(job_id,)).fetchone()
   if not work:raise ValueError('missing request work')
   work=dict(work);seen.add(job_id);chain.append(work)
   request_id=continuation_request(work['request_key'])
   if request_id:
    request=db.execute('SELECT job_id,state FROM context_location_requests WHERE id=?',(request_id,)).fetchone()
    if (not request or request['state']!='consumed' or work['relation_kind']!='reference'
        or work['related_job_id']!=request['job_id']):raise ValueError('invalid continuation binding')
   elif work['relation_kind']!='retry':
    return chain
   parent=db.execute('SELECT channel,chat_id FROM jobs WHERE id=?',(work['related_job_id'],)).fetchone()
   if not parent or any(parent[key]!=work[key] for key in ('channel','chat_id')):
    raise ValueError('request owner changed')
   job_id=work['related_job_id']
  raise ValueError('cyclic or excessive request chain')

 @staticmethod
 def fence_restart(db,job_ids):
  """Supersede the runs a restart cut off, inside ``QuickStore.recover``'s transaction (#841, matrix X4).

  For each interrupted Work that holds its request's active record, advance the epoch by one at the
  request-chain root ``_change`` uses, so a bridge or CLI child bound before the restart
  returns ``superseded`` even after the same Work id resumes.  Counters, ``deadline``,
  ``active`` and ``remaining_seconds`` stay as they are: nothing is replenished.  A Work
  with no record gets none; a chain that does not resolve or an unreadable record is skipped
  (an unreadable record already fails every spend closed).  Returns the record keys advanced.
  """
  advanced=[]
  for job_id in job_ids:
   try:
    root=WorkLedger.request_chain(db,job_id)[-1]['id']
    key=f'{WORK_LEDGER_KEY}:{root}'
    if key in advanced:continue
    found=db.execute('SELECT value FROM config WHERE key=?',(key,)).fetchone()
    if not found:continue
    row=WorkLedger._validate(json.loads(found[0]))
   except (TypeError,ValueError,KeyError,OverflowError,RecursionError):continue
   # A paused record already refuses every spend, and its epoch may bind a budget-continue
   # offer; another holder (a later retry or continuation) already supersedes this run's bridge.
   if not row['active'] or row.get('active_work_id',root)!=job_id:continue
   row['epoch']+=1
   # Failure to write the fence must roll back recovery; only unreadable data is skipped.
   db.execute('UPDATE config SET value=? WHERE key=?',(json.dumps(row),key))
   advanced.append(key)
  return advanced

 def _migrate_request(self,db,row,root):
  """Combine older per-Work allowances once, including completed retry branches.

  SQLite's existing relation graph locates candidates. Only a verified same
  request contributes. Counts add; remaining time takes the smallest bound.
  No inferred historical model calls or new state store.
  """
  candidates=db.execute('WITH RECURSIVE family(id) AS (SELECT ? UNION '
    "SELECT j.id FROM jobs j JOIN family f ON j.related_job_id=f.id WHERE j.relation_kind IN ('retry','reference')) "
    'SELECT j.id,j.status,c.value FROM family f JOIN jobs j ON j.id=f.id '
    'JOIN config c ON c.key=?||j.id WHERE j.id!=? LIMIT 1025',(root,WORK_LEDGER_KEY+':',root)).fetchall()
  if len(candidates)>1024:raise ValueError('excessive legacy request budgets')
  old=[]
  for candidate in candidates:
   if self.request_chain(db,candidate['id'])[-1]['id']==root:
    if candidate['id']!=self.job_id and ws.is_active(candidate['status']):
     raise ValueError('legacy request budget is still in use')
    old.append((candidate['id'],self._validate(json.loads(candidate['value']))))
  if old:
   remaining=lambda value:value['remaining_seconds'] if not value['active'] else max(0,value['deadline']-self.wall())
   left=min([remaining(row)]+[remaining(value) for _,value in old])
   for key in LEDGER_COUNTERS:row[key]+=sum(value[key] for _,value in old)
   row.update(active=False,remaining_seconds=left,epoch=max([row['epoch']]+[value['epoch'] for _,value in old])+1)
   for work_id,_ in old:db.execute('DELETE FROM config WHERE key=?',(WORK_LEDGER_KEY+':'+work_id,))

 @staticmethod
 def _validate(row):
  if not isinstance(row,dict):raise ValueError('corrupt work budget')
  # Legacy rows retain their spent attempts and absolute deadline. Missing
  # counters were not recorded historically; do not invent past measurements.
  # #1760: a row written before the host-judgment counter existed starts it at 0.
  for key,value in (('turns',0),('nudges',0),('presentation',0),('host_judgments',0),('epoch',0),('active',True)):
   row.setdefault(key,value)
  if any(type(row.get(key)) is not int or row[key]<0 for key in LEDGER_COUNTERS+('epoch',)):
   raise ValueError('corrupt work budget')
  if (type(row.get('active')) is not bool or type(row.get('deadline')) not in (int,float)
      or not math.isfinite(row['deadline'])):raise ValueError('corrupt work budget')
  if not row['active'] and (type(row.get('remaining_seconds')) not in (int,float)
      or not math.isfinite(row['remaining_seconds']) or row['remaining_seconds']<0):
   raise ValueError('corrupt work budget')
  return row

 def _change(self,change,open_seconds=None,fresh=False,existing_only=False):
  with self.store.db() as db:
   db.execute('BEGIN IMMEDIATE')
   chain=self.request_chain(db,self.job_id)
   root=chain[-1]['id'];key=f'{WORK_LEDGER_KEY}:{root}'
   if self.epoch is not None and self.key!=key:raise LedgerSuperseded('request binding changed')
   self.key=key
   found=db.execute('SELECT value FROM config WHERE key=?',(self.key,)).fetchone()
   row=json.loads(found[0]) if found else None
   if row is None:
    if existing_only or self.epoch is not None:raise ValueError('missing work budget')
    seconds=WORK_DEADLINE_SECONDS if open_seconds is None else open_seconds
    if len(chain)>1 and not fresh:raise ValueError('continuation host has not admitted its budget')
    row={**dict.fromkeys(LEDGER_COUNTERS,0),'deadline':self.wall()+seconds,'active':True,'epoch':0}
    # Waiting and completed Works may still have a bounded continuation. Only
    # delete orphan budgets when their canonical Work was actually removed.
    db.execute("DELETE FROM config WHERE key LIKE ? AND substr(key,?) NOT IN (SELECT id FROM jobs)",
               (WORK_LEDGER_KEY+':%',len(WORK_LEDGER_KEY)+2))
   self._validate(row)
   row.setdefault('active_work_id',root)
   if fresh:self._migrate_request(db,row,root)
   if self.epoch is not None and row['epoch']!=self.epoch:raise LedgerSuperseded('stale work run')
   if row['active_work_id']!=self.job_id:
    if (not fresh or row['active_work_id'] not in {work['id'] for work in chain[1:]}
        or any(ws.is_active(work['status']) for work in chain[1:])):
     raise LedgerSuperseded('request is owned by another run')
    row.update(active_work_id=self.job_id,epoch=row['epoch']+1)
   if fresh and not row['active']:
    row.update(deadline=self.wall()+row['remaining_seconds'],active=True,epoch=row['epoch']+1)
   if fresh and open_seconds is not None:
    # A host may tighten the accepted execution window, never replenish it.
    row['deadline']=min(row['deadline'],self.wall()+max(0,open_seconds))
   result=change(row)
   db.execute('INSERT INTO config VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(self.key,json.dumps(row)))
   return {**row,'result':result}

 #: #2353: seconds before the one second look at a record the store could not read.
 READ_AGAIN_SECONDS=0.05

 def _read(self,db=None):
  """This request's record as stored, or raise.

  #2353: a store error is told in the log and the record is read once more, so one failed read does not end the
  Work's run; inside the caller's transaction (``db``) it is only told.  An unreadable record is not read again.
  """
  for last in (db is not None,True):
   try:return self._validate(self.store.config(self.key,db=db))
   except sqlite3.Error as exc:
    LOG.warning('work budget record not read work=%s error=%s%s',self.job_id,
                getattr(exc,'sqlite_errorname',None) or type(exc).__name__,'' if last else '; reading it again')
    if last:raise
    time.sleep(self.READ_AGAIN_SECONDS)

 def remaining(self):
  try:
   row=self._read()
   if row['epoch']!=self.epoch or row.get('active_work_id')!=self.job_id or not row['active']:return 0
   return min(self.deadline,row['deadline'])-self.wall()
  except Exception:return 0

 def counts(self):
  """The request's spent counters as recorded (#620: what ``WorkBudget.left`` reports), or None; read only."""
  try:return self._validate(self.store.config(self.key))
  except Exception:return None

 def lapse(self,*,db=None):
  """Why this run may take no further step, or None (#617).

  ``deadline`` (its active time is used up), ``superseded`` (a newer run of
  the request holds the record, or this run released it) or ``unavailable``
  (the record could not be read).  ``remaining`` stays 0 in every case.
  """
  if self.opened:return self.opened
  try:
   row=self._read(db)
   if row['epoch']!=self.epoch or row.get('active_work_id')!=self.job_id or not row['active']:return 'superseded'
   return 'deadline' if min(self.deadline,row['deadline'])-self.wall()<=0 else None
  except Exception:return 'unavailable'

 def expired(self):
  return self.remaining()<=0

 def pause(self):
  """Release only this run's remaining time; repeated/stale completion is inert."""
  def change(row):
   if row['active']:
    row.update(active=False,remaining_seconds=max(0,row['deadline']-self.wall()))
  try:self._change(change)
  except Exception:pass  # failing to pause cannot extend an active deadline

 def refusal(self,limit,counter='attempts'):
  """Atomically spend one request-level allowance in the current active run; None when spent.

  #617: otherwise why not - ``limit`` (the counter reached ``limit``),
  ``deadline``, ``superseded`` or ``unavailable`` (``lapse``) - so a refused
  step reports the true reason instead of the counter's limit.
  """
  if counter not in LEDGER_COUNTERS:return 'unavailable'
  if self.opened:return self.opened
  def change(row):
   if not row['active']:return 'superseded'
   if self.wall()>=row['deadline']:return 'deadline'
   if row[counter]>=limit:return 'limit'
   row[counter]+=1;return None
  try:return self._change(change)['result']
  except LedgerSuperseded:return 'superseded'
  except Exception:return 'unavailable'

 def spend(self,limit,counter='attempts'):
  """Atomically spend one request-level allowance in the current active run."""
  return self.refusal(limit,counter) is None

 def used(self,counter='attempts'):
  try:return self._change(lambda row:None)[counter]
  except Exception:return None

def unknown_effect(value):
 """Shared projection of recorded unresolved effects, including nested traces.

 #618 E1: unknown is the answer of one call that was handed off and got no definite answer.  A
 call record Still refused before any hand-off (``ran: false``), one the service said it did not
 execute (``executed: false``), and a click or typing step declared ``read``/``navigate`` that
 Still observed starting no non-GET submission and spending no approval (``observed_step``) are
 settled, whatever ``effect`` their failure carried.
 """
 if isinstance(value,dict):
  if value.get('ran') is False or value.get('executed') is False or observed_page_load(value):return False
  return (value.get('effect')=='unknown' or value.get('state')=='outcome-unknown'
          or any(unknown_effect(item) for item in value.values()))
 return isinstance(value,list) and any(unknown_effect(item) for item in value)

EFFECT_CONTINUATION = 'effect_continuation'

class EffectAncestryError(ValueError):
 """The host cannot verify a preparation's carried effects."""

def effect_work_chain(db, work_id):
 """Follow request relations and host-created line-piece handoffs for effect evidence.

 A piece keeps its own allowance. Only a preparation's recorded creator and
 exact parent slot on the same line carry its mandate and replay fence.
 """
 from .preparations import ORIGIN_LINE_PIECE, preparation_lineage, slot_key
 chain, seen = [], set()
 while work_id:
  segment = WorkLedger.request_chain(db, work_id)
  ids = {work['id'] for work in segment}
  if seen & ids:
   raise EffectAncestryError('invalid effect ancestry')
  seen.update(ids)
  chain.extend(segment)
  root = segment[-1]
  preparation = preparation_of(root['request_key'])
  if not preparation:
   break
  piece = preparation_lineage(db, preparation)
  if not piece or piece['origin'] != ORIGIN_LINE_PIECE:
   break
  work_id = piece['created_from']
  parent = db.execute('SELECT request_key FROM jobs WHERE id=?', (work_id,)).fetchone()
  parent_lineage = preparation_lineage(db, preparation_of(parent['request_key'])) if parent else None
  if (not parent or slot_key(parent['request_key']) != piece['piece_of']
      or not parent_lineage or parent_lineage['line_id'] != piece['line_id']):
   raise EffectAncestryError('missing line-piece parent')
 return chain

def _effect_preparation_tree(db, preparation, *, include_replacements=True):
 """Find connected lineage. Check-state access uses only same-line links: pieces and rows one Work set up."""
 line = None
 if not include_replacements:
  from .preparations import preparation_lineage
  lineage = preparation_lineage(db, preparation)
  if not lineage or not lineage['line_id']:
   return {preparation}
  line = lineage['line_id']
 links = db.execute("SELECT id,piece_of,NULL AS replaces FROM preparations "
                    "WHERE piece_of IS NOT NULL AND (? IS NULL OR line_id=?) "
                    "UNION ALL SELECT job_id,json_extract(detail,'$.piece_of'),json_extract(detail,'$.replaces') "
                    "FROM tool_events WHERE tool='preparation_lineage' "
                    "AND ((status='deleted' AND (? IS NULL OR json_extract(detail,'$.line_id')=?)) "
                    "OR (status='replaced' AND ?))",
                    (line, line, line, line, include_replacements))
 parents, children = {}, {}
 for row in links:
  if parent := row['replaces'] or preparation_of(row['piece_of']):
   parents.setdefault(row['id'], set()).add(parent)
   children.setdefault(parent, set()).add(row['id'])
 siblings = {}
 if line:
  # #1596: live rows of the line that one Work set up side by side (a planning row and its
  # between-run check) share that Work's scope, as a piece shares its parent's. An ended row
  # links nothing, so a piece of a replaced row still does not reach the replacement.
  made = {}
  for row in db.execute("SELECT id,created_from FROM preparations WHERE line_id=? AND created_from IS NOT NULL "
                        "AND state IN ('scheduled','running','paused')", (line,)):
   made.setdefault(row['created_from'], set()).add(row['id'])
  siblings = {row: rows for rows in made.values() for row in rows}

 # A row can have both piece and replacement parents.
 tree, pending = {preparation}, [preparation]
 while pending:
  current = pending.pop()
  for relatives in (parents, children, siblings):
   for relative in relatives.get(current, ()):
    if relative not in tree:
     tree.add(relative)
     pending.append(relative)

 # Check directed depth and cycles only within this effect scope.
 depths = {}
 try:
  graph = TopologicalSorter({row: parents.get(row, ()) for row in tree})
  for row in graph.static_order():
   depth = max((depths[parent] + 1 for parent in parents.get(row, ())), default=0)
   if depth > 1024:
    raise EffectAncestryError('excessive preparation tree depth')
   depths[row] = depth
 except CycleError:
  raise EffectAncestryError('cyclic preparation ancestry') from None
 return tree

def effect_record_ids(db, work_id):
 """Effect records of a Work's request chain and its preparation's piece and replacement lineage."""
 from .preparations import CHECK_RECORD_PREFIX, REQUEST_KEY_PREFIX
 records = {work_id}
 if isinstance(work_id, str) and work_id.startswith(CHECK_RECORD_PREFIX):
  preparation = work_id.removeprefix(CHECK_RECORD_PREFIX)
 else:
  job = db.execute('SELECT request_key FROM jobs WHERE id=?', (work_id,)).fetchone()
  if job is None:
   return records
  chain = effect_work_chain(db, work_id)
  records.update(work['id'] for work in chain)
  preparation = preparation_of(job['request_key'])
  if not preparation:
   # A non-preparation Work can still be linked to a preparation by its existing request chain.
   return records | {CHECK_RECORD_PREFIX + item for work in chain if (item := preparation_of(work['request_key']))}

 for item in _effect_preparation_tree(db, preparation):
  records.add(CHECK_RECORD_PREFIX + item)
  works = db.execute('SELECT id FROM jobs WHERE request_key GLOB ?',
                     (f'{REQUEST_KEY_PREFIX}{item}:*',))
  records.update(work['id'] for work in works)
 return records

def effect_continuation_scope(store, work_id, *, db=None, dispatches=None):
 """Whether writes must use a replay-fenced route for this Work's carried effects."""
 from .preparations import ORIGIN_LINE_PIECE
 with (store.db() if db is None else nullcontext(db)) as db:
  if db.execute('SELECT 1 FROM tool_events WHERE job_id=? AND tool=?', (work_id, EFFECT_CONTINUATION)).fetchone():
   return True
  row = db.execute('SELECT request_key FROM jobs WHERE id=?', (work_id,)).fetchone()
  preparation = preparation_of(row['request_key']) if row else None
  piece = preparation and db.execute('SELECT 1 FROM preparations WHERE id=? AND origin=?',
                                     (preparation, ORIGIN_LINE_PIECE)).fetchone()
  return bool(piece and any(external_effect_events(store, work_id, db=db) if dispatches is None else dispatches))

#: #1486: the bound of a receipt's redacted request shown to a later run.
RECEIPT_REQUEST_CHARS = 600

#: #1986: what heads the receipts where they are evidence for a judgment, not a brief for a worker.
RECEIPT_EVIDENCE = ("Still's receipts of requests sent outside in this Work (evidence; state observed means it was sent "
                    'and answered):')

def effect_receipt_note(store, work_id, *, evidence=False):
 """Bounded host facts. A transport receipt alone does not prove the objective.

 ``evidence`` (#1986) heads them for a judgment, without the instructions a resumed worker gets.
 """
 with store.db() as db:
  present = db.execute('SELECT 1 FROM jobs WHERE id=?', (work_id,)).fetchone()
  if not present:
   return ''
 observed, pending = external_effect_events(store, work_id)
 if not (observed or pending):
  return ''
 shown = [(receipts[-12:], state) for receipts, state in ((pending, 'unknown'), (observed, 'observed'))]
 # #1486: when each was sent and what it asked (Still's already-redacted copy), so a later run can match a
 # receipt that carries no service reference with the service's own records instead of holding on a number.
 ids = [event for receipts, _ in shown for event, _ in receipts]
 with store.db() as db:
  sent = {row['id']: row['created'] for row in db.execute(
   'SELECT id,created FROM tool_events WHERE id IN (' + ','.join('?' * len(ids)) + ')', ids)} if ids else {}
 facts = [{'receipt': event, 'state': row.get('resolution', state),
           **({'sent_at': datetime.fromtimestamp(sent[event], timezone.utc).isoformat(timespec='seconds')}
              if event in sent else {}),
           **{key: row[key] for key in ('identity', 'operation', 'host', 'response_status', 'request_ref') if key in row},
           **({'request': row['request'][:RECEIPT_REQUEST_CHARS]} if isinstance(row.get('request'), str) and row['request'] else {})}
          for receipts, state in shown
          for event, row in receipts]
 return (RECEIPT_EVIDENCE if evidence else prompt('effect_continuation')) + '\n' + json.dumps(facts, ensure_ascii=False)

def external_effect_progress(store, work_id, *, attributed_to=None):
 """Observed and unresolved connector/API dispatches in a host-bound request.

 Evidence only; ``external_effect_events`` also gives each record's ``tool_events`` id (#928).
 """
 observed,claims=external_effect_events(store,work_id,attributed_to=attributed_to)
 return [evidence for _id,evidence in observed],[evidence for _id,evidence in claims]

def external_effect_events(store, work_id, *, attributed_to=None, db=None):
 """``external_effect_progress`` as ``(tool_events id, evidence)`` pairs.

 An observed connector effect carries the id of the read that observed it.

 Reuse the existing Work relation validation and tool events. API claims live
 on the original Work, with the dispatching Work attributed in their evidence.
 Results span the request chain and the Works and checks of the preparation's piece and replacement lineage.
 ``attributed_to`` selects one Work's effects. API evidence names the Work, falling back to the event's Work
 for older records; connector events belong to the Work on their own row.
 No raw arguments or new durable store. Mutation admission separately requires
 a current Work or check.
 """
 with (store.db() if db is None else nullcontext(db)) as db:
  ids=list(effect_record_ids(db,work_id))
  rows=effect_rows(db,ids)
 return classify_effect_rows(rows,attributed_to=attributed_to)

#: The tool events ``classify_effect_rows`` reads: Still's own effect ledger of API and connector changes.
EFFECT_LEDGER_ROW_TOOLS=('connector_permission','connector_read','api_dispatch')

def _window_sql(window):
 """``(sql, params)`` bounding ``tool_events.created`` to ``window`` = ``(since, until)``; either end may be None."""
 if not window:return '',[]
 since,until=window
 sql,params='',[]
 if since is not None:sql+=' AND created>=?';params.append(since)
 if until is not None:sql+=' AND created<?';params.append(until)
 return sql,params

def effect_rows(db, ids, *, window=None):
 """The effect-ledger tool events of the Works or check records ``ids``, in order (written within ``window``)."""
 ids=list(ids)
 if not ids:return []
 bound,params=_window_sql(window)
 return db.execute("SELECT id,job_id,tool,status,detail FROM tool_events WHERE job_id IN ("+','.join('?' for _ in ids)+
                   ") AND tool IN ("+','.join('?' for _ in EFFECT_LEDGER_ROW_TOOLS)+")"+bound+" ORDER BY id",
                   [*ids,*EFFECT_LEDGER_ROW_TOOLS,*params]).fetchall()

def classify_effect_rows(rows, *, attributed_to=None):
 """``(observed, claims)`` of effect-ledger rows (``effect_rows``): what ``external_effect_events`` returns."""
 claims={};observed=[]
 for row in rows:
  detail=json.loads(row['detail'])
  if not isinstance(detail,dict) or not isinstance(detail.get('evidence',{}),dict):
   raise ValueError('invalid dispatch evidence')
  evidence=detail.get('evidence',{})
  if attributed_to is not None:
   attributed=evidence.get('work_id',row['job_id']) if row['tool']=='api_dispatch' else row['job_id']
   if attributed!=attributed_to:continue
  if row['tool']=='api_dispatch':
   if row['status']=='observed':observed.append((row['id'],evidence))
   elif row['status'] not in ('rejected','cancelled'):claims[row['id']]=evidence
  elif row['tool']=='connector_permission' and row['status'] in ('claiming','allowed') and evidence.get('effect') in ('mutate','payment'):
   claims[row['id']]=evidence
  elif row['tool']=='connector_read' and detail.get('permission_event') in claims:
   claim=claims[detail['permission_event']]
   if detail.get('effect') in ('mutate','payment') and row['status']=='succeeded':
    observed.append((row['id'],claim));claims.pop(detail['permission_event'])
 return observed,list(claims.items())

#: #618 E1: the kinds of target an unknown effect can be scoped to.  Targets of one kind are compared
#: (an API slot with its hosts, a connection by kind and identity, a browser page by host); Still cannot
#: tell whether targets of different kinds are one service (an API slot and an MCP connection to the
#: same provider), so across kinds an unknown still holds the write: no blind cross-route replay.
TARGET_API,TARGET_CONNECTION,TARGET_PAGE='api','connection','page'

def effect_target(kind,name,hosts=()):
 """One target an effect acted on (#618): ``(kind, name, hosts)``."""
 return (kind,str(name),frozenset(host for host in hosts if isinstance(host,str) and host))

def _claim_target(evidence):
 """The target of a dispatch claim (#618): an API slot with its host, or a connection, else None."""
 if not isinstance(evidence,dict) or not isinstance(evidence.get('identity'),str):return None
 if evidence.get('kind')=='api-slot':return effect_target(TARGET_API,evidence['identity'],(evidence.get('host'),))
 if isinstance(evidence.get('kind'),str):return effect_target(TARGET_CONNECTION,evidence['kind']+':'+evidence['identity'])
 return None

def _url_host(holder):
 return _url_parts(holder.get('url'))[1] if isinstance(holder,dict) and isinstance(holder.get('url'),str) else ''

def _call_target(action,detail):
 """The target one recorded call acted on, for scoping its unknown effect (#618 E1), or None.

 An API call's slot (with the host it named), a connector call's connection, a browser step's
 page host.  None when Still cannot name it: such an unknown holds every write.
 """
 detail=detail if isinstance(detail,dict) else {}
 arguments=detail.get('arguments') if isinstance(detail.get('arguments'),dict) else {}
 evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
 hosts=[_url_host(holder) for holder in (detail,arguments,evidence)]
 # The recorded arguments (direct route), else the slot the bridge recorded (``call_target_field``).
 slot=arguments.get('slot') if isinstance(arguments.get('slot'),str) else (detail.get('target') or {}).get('slot') if isinstance(detail.get('target'),dict) else None
 if action in API_ACTIONS and isinstance(slot,str) and slot:return effect_target(TARGET_API,slot,hosts)
 target=_claim_target(evidence)
 if target:return target
 host=next((host for host in hosts if host),'')
 if action in BROWSER_ACTIONS and host:return effect_target(TARGET_PAGE,host,(host,))
 return None

def browser_step_kind(detail):
 """#1382: what kind of change a browser step was: a submit Still observed, else its declared effect."""
 evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
 seen=evidence.get('observed_step') if isinstance(evidence.get('observed_step'),dict) else {}
 if seen.get('posted') is True or seen.get('approved') is True:return 'submit'
 value=detail.get('declared_effect')
 return value if value in ('mutate','payment') else 'change'

def connector_refused_rows(db, ids):
 """``(refused, sent)`` of these Works' connector changes (#1271).

 ``refused``: ``(work_id, evidence)`` of each state change Still's connector decision refused before
 it left (``connector_permission`` ``denied`` with ``refused``: ``mutate`` or ``payment``), as #1250
 records a code run's.  ``sent``: the ``connector_change_key`` of each connector change the worker's
 stream showed completing under an allowed decision.  A payment waiting for the owner's
 approval is asked, not refused, and carries no ``refused``.
 """
 ids=list(ids)
 if not ids:return [],set()
 refused,sent=[],set()
 for row in db.execute("SELECT job_id,tool,status,detail FROM tool_events WHERE job_id IN ("+','.join('?' for _ in ids)+") "
                       "AND tool IN ('connector_permission','connector_read') ORDER BY id",ids):
  try:detail=json.loads(row['detail'] or '{}')
  except (TypeError,ValueError):continue
  if not isinstance(detail,dict):continue
  evidence=detail.get('evidence') if isinstance(detail.get('evidence'),dict) else {}
  if row['tool']=='connector_permission' and row['status']=='denied' and evidence.get('refused') in ('mutate','payment'):
   refused.append((row['job_id'],evidence))
  elif (row['tool']=='connector_read' and row['status']=='succeeded' and detail.get('effect') in ('mutate','payment')
        and detail.get('permission_event') and isinstance(detail.get('input_digest'),str)):
   sent.add(connector_change_key(evidence,detail['input_digest']))
 return refused,sent

def connector_change_key(evidence, digest):
 """One connector change: its engine-scoped connection, operation and keyed input (#1271 review).

 The input digest alone names only the tool and its input; the same server name may be another
 account on another engine, so a change there never makes up for this one.
 """
 return (*(evidence.get(key) for key in ('engine','kind','identity','operation')),digest)

def connector_change_refused(store, work_id):
 """Whether a connector change Still refused unsent is still owed by this Work (#1271).

 Made up for only by the same change (``connector_change_key``) completing in this Work, before or
 after the refusal: a refused replay of a change already made is not short.  A refusal without an
 identity (its input could not be read exactly) nothing can be shown to have made up for.
 """
 with store.db() as db:refused,sent=connector_refused_rows(db,[work_id])
 return any(not evidence.get('input_digest') or connector_change_key(evidence,evidence['input_digest']) not in sent
            for _work,evidence in refused)

def dispatch_call_keys(observed, pending):
 """Call records with their own dispatch claim use its outcome, even after a crash."""
 api = [(event,row) for event,row in (*observed,*pending) if row.get('kind')=='api-slot']
 return ({row['call_ref'] for _,row in api if row.get('call_ref')}, {event for event,_ in api},
         {row['input_digest'] for _,row in api if isinstance(row.get('input_digest'),str)})

def dispatch_call_accounted(detail, keys):
 refs, events, *rest = keys
 evidence = detail.get('evidence') or detail.get('provenance')
 event = evidence.get('dispatch_event') if isinstance(evidence,dict) else None
 if detail.get('effect_call_ref') in refs or detail.get('dispatch_event') in events or event in events:
  return True
 # #1463: a code run's own record names each change it sent by its keyed identity (``effect_digests``);
 # when every one of them has its claim, the claims carry the outcome, as ``dispatch_event`` does.
 digests = evidence.get('effect_digests') if isinstance(evidence,dict) else None
 effects = evidence.get('effects') if isinstance(evidence,dict) else None
 return bool(rest and isinstance(digests,list) and digests and isinstance(effects,list)
             and len(digests)==len(effects) and all(isinstance(item,str) and item in rest[0] for item in digests))

def refused_field(exc):
 """``{'refused_effects': [...]}`` of a code run cut off after Still refused a change (#1250 review), else nothing."""
 rows=getattr(exc,'refused_effects',None)
 return {'refused_effects':[row for row in rows if isinstance(row,dict)]} if isinstance(rows,list) and rows else {}

def dispatch_event_field(exc):
 event = getattr(exc, 'dispatch_event', None)
 return {'dispatch_event': event} if type(event) is int else {}

def _unknown_effect_targets(observed,claims,calls,unscoped,*,include_claims=True):
 targets=[_claim_target(evidence) for _,evidence in claims] if include_claims else []
 targets.extend(unscoped)
 accounted=dispatch_call_keys(observed,claims)
 for _,action,effect,_status,detail in calls:
  if effect==EFFECT_UNKNOWN and not dispatch_call_accounted(detail,accounted):
   targets.append(_call_target(action,detail))
 return targets

def unknown_effect_holds(targets,target):
 """Whether an unknown effect (``unknown_effect_targets``) holds a write to ``target`` (#618 E1).

 Held by an unscoped unknown, by an unknown on a target of another kind (Still cannot tell them
 apart), and by one on the same target - the same name or a shared host.  A write to another
 target of the same kind is independent of it.
 """
 kind,name,hosts=target
 return any(other is None or other[0]!=kind or other[1]==name or bool(other[2]&hosts) for other in targets)

EFFECT_ROUTE_TEXT = 'This Work already recorded a change that cannot be safely distinguished on this route. Check the result and continue only separately authorized work.'

#: #1274: the refusal code of an external change a line in rehearsal records instead of sending.
EFFECT_REHEARSAL='effect_rehearsal'

def line_rehearsal(db, work_id):
 """#1274: whether ``work_id`` runs for a line in rehearsal, read in the caller's transaction.

 A Work of any row of the line (a piece, the account, a check's run) and its retries and continuations.
 An unreadable request chain is not a rehearsal: the other guards refuse it on their own.
 """
 from .entrusted_lines import current_brief
 from .preparations import CHECK_RECORD_PREFIX, line_of_works, preparation_lineage
 if isinstance(work_id,str) and work_id.startswith(CHECK_RECORD_PREFIX):
  # A condition check's own dispatch: its record names the row it checks for.
  lineage=preparation_lineage(db,work_id[len(CHECK_RECORD_PREFIX):])
  line_id=lineage['line_id'] if lineage else None
 else:
  try:line_id=line_of_works(db,WorkLedger.request_chain(db,work_id))
  except ValueError:return False
 brief=current_brief(db,line_id) if line_id else None
 return bool(brief and brief['rehearsal'])

def rehearsal_error():
 return ToolError(msg('lines.rehearsal_not_sent'),EFFECT_REHEARSAL)

def effect_fence_error(refusal):
 return ToolError('Resolve the recorded unknown dispatch before making another change.'
                  if refusal=='effect_unknown' else EFFECT_ROUTE_TEXT,refusal)

#: Durable Stop requests of running Works, so a separate process serving the
#: same Work (the CLI's MCP bridge) sees the owner's Stop too.
WORK_STOP_KEY='work_stop_requests'

WORK_STOP_KEEP=200

def work_stop_requested(store, job_id):
 """Did the owner ask this running Work to stop?  Read on every check."""
 try:rows=store.config(WORK_STOP_KEY,[])
 except Exception:return False
 return isinstance(rows,list) and job_id in rows

def declared_read_operation(action,args):
 """Whether ``args`` name a read operation of the write tool ``action`` (``HostTool.read_operations``, #1163)."""
 tool=HOST_TOOLS.get(action)
 operations=getattr(tool,'read_operations',None)
 if not operations or not isinstance(args,dict):return False
 argument,values=operations
 return isinstance(args.get(argument),str) and args[argument] in values

def declared_effect(action,args):
 """``{'declared_effect': value}`` of a browser call's valid declared effect, else ``{}`` (#787).

 #1216: for an API call it is the effect Still applies (never below the method's).
 """
 if action in API_ACTIONS and isinstance(args,dict):
  from .api_requests import effective_effect
  return {'declared_effect':effective_effect(args.get('method'),args.get('effect'))}
 # #1163: a write tool's declared read operation (``HostTool.read_operations``), from the call's own
 # arguments - the same argument its handler dispatches on - never from the model's claim.
 if declared_read_operation(action,args):return {'declared_effect':'read'}
 value=args.get('effect') if action in BROWSER_ACTIONS and isinstance(args,dict) else None
 return {'declared_effect':value} if isinstance(value,str) and value in EFFECT['enum'] else {}
