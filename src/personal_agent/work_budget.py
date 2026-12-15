"""One Work's shared loop budget: turn, attempt and deadline limits, the wind-down, and the budget objects that spend them."""

import threading
import time

from .effect_ledger import BUDGET_LAPSES
from .messages import msg
from .runtime_shared import ToolError, WORK_DEADLINE_SECONDS

# --- One Work's shared loop budget (#606 T1, #607 AX-10) --------------------
#
# The same counters bound the direct-API loop, a delegated specialist (which
# shares its parent's budget object) and the CLI broker, because attempts are
# spent inside `Capabilities.execute`, which every route calls.  #607: the
# counters and active deadline are kept in one durable per-Work row
# (`WorkLedger`), so the host and a separate CLI bridge process spend ONE
# budget, and `bounded_execution` kills the CLI process group on Stop or at
# the deadline.
#: #601: a plan, a worker run and an outcome judgment per attempt, for every attempt
#: ``MAX_REDELEGATIONS`` allows after a Work's opening judgments; a runaway guard, not a quality bound.
#: #717: 15 left a fourth attempt no room; 24 carries every attempt with room for the opening judgments.
WORK_MODEL_TURNS=24
#: #353: a click, a typed field or an API call is one attempt, so browser and API Works
#: need many; the deadline and model turns still bound a runaway Work.
WORK_TOOL_ATTEMPTS=200
#: #1418: one turn of a request's allowance is held for the outcome judgment, so the
#: worker, a plan or a reaction can never leave the last answer unjudged.
WORK_JUDGMENT_RESERVE=1
#: #1418: optional start/progress/closing reaction judgments of one request spend their
#: own small counter in the same ledger row, never the work turns.
WORK_PRESENTATION_TURNS=6
#: #1760: Still's own authority and bookkeeping judgments made while serving a tool call (whether a
#: scheduled row is the owner's request or command, whether a line change follows the owner's words)
#: spend their own counter in the same ledger row, as #1418's reaction judgments do, never the
#: work turns.  48 covers a Work that sets up sixteen rows on an engine that answers each of a row's
#: three scheduling questions alone (one structured call per row otherwise, #1757), plus line changes;
#: an exhausted counter leaves the judgment unavailable, which every reader treats as no.
WORK_HOST_JUDGMENT_TURNS=48
WORK_STOPPED=msg('agent_runtime.work_stopped')
WORK_DEADLINE=msg('agent_runtime.work_deadline')
WORK_TURNS_EXHAUSTED=msg('agent_runtime.model_turns_exhausted', count=WORK_MODEL_TURNS)
WORK_ATTEMPTS_EXHAUSTED=msg('agent_runtime.tool_attempts_exhausted', count=WORK_TOOL_ATTEMPTS)
PRESENTATION_TURNS_EXHAUSTED=msg('agent_runtime.presentation_turns_exhausted', count=WORK_PRESENTATION_TURNS)
HOST_JUDGMENTS_EXHAUSTED=msg('agent_runtime.host_judgments_exhausted', count=WORK_HOST_JUDGMENT_TURNS)
#: #617: the text of each reason a run may take no further step (``WorkBudget.check``).
BUDGET_LAPSE_TEXTS={'deadline_exceeded':WORK_DEADLINE,'run_superseded':msg('agent_runtime.run_superseded'),
                    'budget_unavailable':msg('agent_runtime.budget_unavailable')}
#: Codes that end the Work's remaining steps; never a recoverable read failure.
#: ``deadline`` is the pre-#607 spelling kept for older events.
#: #620: ``browser_step_budget`` is the pre-#620 spelling of a browser step refused by the
#: separate browser step counter (now the Work's one ``attempt_budget``), kept for older events.
BUDGET_CODES=frozenset({'stopped','deadline','deadline_exceeded','turn_budget','attempt_budget','run_superseded','budget_unavailable',
                        'browser_step_budget'})
#: #627: the one text of each budget code, what the owner and the model read for every budget stop
#: (a refused tool step, a refused model turn, the orchestrator's stop).
BUDGET_TEXTS={'stopped':WORK_STOPPED,'deadline':WORK_DEADLINE,'deadline_exceeded':WORK_DEADLINE,
              'turn_budget':WORK_TURNS_EXHAUSTED,'attempt_budget':WORK_ATTEMPTS_EXHAUSTED,
              'browser_step_budget':WORK_ATTEMPTS_EXHAUSTED,**BUDGET_LAPSE_TEXTS}

def budget_stop_code(exc):
 """The #617 budget code a refusal carries (``ToolError.code`` in ``BUDGET_CODES``), else None (#627)."""
 code=getattr(exc,'code',None)
 return code if code in BUDGET_CODES else None
#: #620 (LangGraph ``RemainingSteps``): below these the run is told to wind down - finish with what
#: is done and say what remains - before a limit stops it.
WIND_DOWN_STEPS=10
WIND_DOWN_SECONDS=60
#: #910: a CLI turn's closing answer takes 60-90 s and its tool calls come tens of seconds apart, so a
#: budget bounded by the turn deadline (#908) is told to wind down earlier.
CLI_TURN_WIND_DOWN_SECONDS=150
WIND_DOWN_TEXT=('Little of this Work\'s budget is left: do not start new paths; finish now with what is done '
                'and say what remains.')
#: #620 (OpenAI Agents SDK ``max_turns`` with a controlled final output): the system turn the last
#: model turn of a run gets, so the run ends with the model's own answer rather than a cut.
LAST_TURN_TEXT=('Budget check: this is your last model turn for this Work. Do not call tools. Give the final answer now: '
                'what was done, with what the results showed, and what remains undone.')

class WorkBudget:
 """Model turns, tool attempts, a deadline and the owner's Stop for one Work.

 ``clock`` is injectable (tests use a fake); ``stop`` is a zero-argument
 callable answering whether the owner stopped or cancelled this Work.  An
 optional ``ledger`` (``WorkLedger``) keeps tool attempts, host-visible model
 turns and active time across processes and resumptions.
 It does not measure model calls or token costs hidden inside a vendor CLI.

 #620 (one Work budget): one deadline, the model turns and one step counter
 (``attempts``) that every tool call spends - a browser step included, which
 had its own duplicate counter of the same calls.  ``left`` shows what remains
 (LangGraph ``RemainingSteps``), so the model can wind down before a limit.
 """
 def __init__(self,*,turns=WORK_MODEL_TURNS,attempts=WORK_TOOL_ATTEMPTS,seconds=WORK_DEADLINE_SECONDS,clock=time.monotonic,stop=None,ledger=None,turn_deadline=None,wall=time.time):
  self.turns,self.attempts,self.clock,self.stop,self.ledger=turns,attempts,clock,stop,ledger
  self.turn_deadline,self.wall=turn_deadline,wall
  # #16: reads of one model turn may spend from several threads; each spend is one step.
  self._spending=threading.RLock()
  self.deadline=clock()+seconds;self.turns_used=0;self.attempts_used=0;self.host_judgments_used=0
  if ledger is not None:
   self.turns_used=ledger.used('turns')
   self.attempts_used=ledger.used()
   if self.turns_used is None:self.turns_used=turns
   if self.attempts_used is None:self.attempts_used=attempts
 def interrupted(self):
  """``'stopped'``, ``'deadline_exceeded'`` or None, without raising (polled while a CLI runs)."""
  if self.stop is not None:
   try:stopped=bool(self.stop())
   except Exception:stopped=False
   if stopped:return 'stopped'
  if self.clock()>=self.deadline:return 'deadline_exceeded'
  if self.ledger is not None:
   # #617: a newer run or an unreadable record is not the deadline.
   lapse=self.ledger.lapse() if callable(getattr(self.ledger,'lapse',None)) else ('deadline' if self.ledger.expired() else None)
   if lapse:return BUDGET_LAPSES.get(lapse,'budget_unavailable')
  return None
 def remaining(self):
  """Seconds left before the Work's (shared) deadline."""
  left=self.deadline-self.clock()
  if self.ledger is not None:left=min(left,self.ledger.remaining())
  return left
 def check(self):
  reason=self.interrupted()
  if reason=='stopped':raise ToolError(WORK_STOPPED,'stopped')
  if reason:raise ToolError(BUDGET_LAPSE_TEXTS.get(reason,WORK_DEADLINE),reason)
 def _refused(self,limit,counter,text,code):
  """Spend one ``counter`` allowance on the ledger, or raise the true reason it was refused (#617)."""
  if self.ledger is None:return
  refused=self.ledger.refusal(limit,counter) if callable(getattr(self.ledger,'refusal',None)) else (
   None if self.ledger.spend(limit,counter) else 'limit')
  if refused=='limit':raise ToolError(text,code)
  if refused:
   reason=BUDGET_LAPSES.get(refused,'budget_unavailable')
   raise ToolError(BUDGET_LAPSE_TEXTS[reason],reason)
 def turn_limit(self,reserve=False):
  """The turns a call may reach: all of them for the outcome judgment, one fewer otherwise (#1418).

  An allowance of one turn keeps it for whichever call comes first.
  """
  if reserve:return self.turns
  return self.turns-min(WORK_JUDGMENT_RESERVE,max(0,self.turns-1))
 def spend_turn(self,reserve=False):
  self.check()
  with self._spending:
   limit=self.turn_limit(reserve)
   if self.turns_used>=limit:raise ToolError(WORK_TURNS_EXHAUSTED,'turn_budget')
   self._refused(limit,'turns',WORK_TURNS_EXHAUSTED,'turn_budget')
   self.turns_used+=1
 def spend_host_judgment(self):
  """#1760: one of Still's own authority/bookkeeping judgments, from its own counter, never the work turns.

  Its Stop, deadline and run are the Work's; only the counter differs (#1418's pattern).  A
  refusal keeps its code, so the judgment is unavailable and its reader answers no.
  """
  self.check()
  with self._spending:
   if self.host_judgments_used>=WORK_HOST_JUDGMENT_TURNS:raise ToolError(HOST_JUDGMENTS_EXHAUSTED,'host_judgment_budget')
   self._refused(WORK_HOST_JUDGMENT_TURNS,'host_judgments',HOST_JUDGMENTS_EXHAUSTED,'host_judgment_budget')
   self.host_judgments_used+=1
 def spend_attempt(self):
  self.check()
  with self._spending:
   if self.attempts_used>=self.attempts:raise ToolError(WORK_ATTEMPTS_EXHAUSTED,'attempt_budget')
   self._refused(self.attempts,'attempts',WORK_ATTEMPTS_EXHAUSTED,'attempt_budget')
   self.attempts_used+=1
 def left(self):
  """What this Work may still spend (#620, LangGraph ``RemainingSteps``); never raises.

  ``turns`` (model turns before the outcome judgment's reserve), ``steps``
  (tool calls) and ``seconds``, read from the shared ledger when there is one
  (the host and a CLI bridge spend one budget), else from this object.
  ``turn_deadline`` caps reported seconds using the wall clock, without
  changing the Work's enforcement or remaining shared time (#908).
  """
  turns,steps=self.turns_used,self.attempts_used
  counts=self.ledger.counts() if self.ledger is not None and callable(getattr(self.ledger,'counts',None)) else None
  if isinstance(counts,dict):turns,steps=max(turns,counts['turns']),max(steps,counts['attempts'])
  try:
   seconds=max(0,int(self.remaining()))
   if self.turn_deadline is not None:seconds=min(seconds,max(0,int(self.turn_deadline-self.wall())))
  except Exception:seconds=0
  return {'turns':max(0,self.turn_limit()-turns),'steps':max(0,self.attempts-steps),'seconds':seconds}

def remaining_budget(budget,turns=True):
 """The compact remaining budget a tool result carries to the model (#620), or None.

 ``{'steps': n, 'seconds': n}`` (and ``turns`` on a route where each model turn
 is Still's), with ``note`` when little is left: LangGraph's ``RemainingSteps``,
 so the run winds down with its own answer instead of being cut at the limit.
 """
 left=getattr(budget,'left',None)
 if not callable(left):return None
 try:value=dict(left())
 except Exception:return None
 if not turns:value.pop('turns',None)
 margin=CLI_TURN_WIND_DOWN_SECONDS if getattr(budget,'turn_deadline',None) is not None else WIND_DOWN_SECONDS
 if (value.get('steps',WIND_DOWN_STEPS+1)<=WIND_DOWN_STEPS or value.get('seconds',margin+1)<=margin
     or value.get('turns',2)<=1):value['note']=WIND_DOWN_TEXT
 return value

class PresentationBudget(WorkBudget):
 """A Work's optional reaction judgments (#1418): its Stop, deadline and run, its own counter.

 Attribution (#826) and the request-level bound (#1301) are unchanged; only
 the counter differs, so an emoji never takes a turn the plan, the worker or
 the outcome judgment needs.  Without a ledger nothing is admitted.
 """
 def spend_turn(self,reserve=False):
  self.check()
  # #617: its own allowance and its own words, not the request's model-call limit.
  if self.ledger is None:raise ToolError(PRESENTATION_TURNS_EXHAUSTED,'presentation_budget')
  self._refused(WORK_PRESENTATION_TURNS,'presentation',PRESENTATION_TURNS_EXHAUSTED,'presentation_budget')
