"""Shared action groups, refusal text and small evidence helpers for the runtime."""

import hashlib
import json
import math
import re

from .manifests import HOST_TOOLS
from .messages import msg

BROWSER_ACTIONS=frozenset({'browser_open','browser_read','browser_find','browser_click','browser_type','browser_sign_in'})
#: DRIVE-CONNECT-01 (#1172): read-only search and read of the owner's Google Drive.
DRIVE_ACTIONS=frozenset({'drive_search','drive_read'})
#: #150: read-only search and decoded body read of the owner's Gmail (``gmail.GmailWorkerReader``).
MAIL_ACTIONS=frozenset({'mail_search','mail_read'})
#: API-READ-01 (#1216): an authenticated API call by secret-slot reference (``api_requests``).
API_ACTIONS=frozenset({'api_request'})
#: CONNECT-CODE-01 (#1380): Python the AI wrote, run in an isolated sandbox (``code_run``).
CODE_ACTIONS=frozenset({'code_run'})
#: #655: actions whose one public search takes the model's provider/locale.
SEARCH_BACKED_ACTIONS=frozenset({'web_search'})
#: Host actions omitted from read-only tool surfaces.
READONLY_EXCLUDED=tuple(name for name,tool in HOST_TOOLS.items() if not tool.read_only_surface)
#: #659: host actions offered only when the service wired owner preparations
#: into this Work (never to a delegated specialist or a CLI bridge process).
PREPARATION_ACTIONS=frozenset({'schedule_preparation'})
#: #798: offered only when the service wired the owner's entrusted lines into this Work.
LINE_ACTIONS=frozenset({'entrusted_line'})
#: #1806: ``entrusted_line`` operations whose receipt is built only from the call's own arguments and Still's ids.
#: Not ``settle`` (a repeated one echoes an earlier run's outcome) nor ``decide`` (it carries cited decisions' labels).
LINE_RECEIPT_OPERATIONS=frozenset({'open'})
#: #774: offered only when the service wired a Telegram location request into this Work.
LOCATION_ACTIONS=frozenset({'ask_location'})
#: #407: offered only when the service wired the owner's interim messages into this Work.
OWNER_UPDATE_ACTIONS=frozenset({'tell_owner'})
#: #814: offered only when the service wired the owner settings into this Work.
SETTINGS_ACTIONS=frozenset({'settings_read','settings_change','capability_search'})
#: #826: the information-use audit read, served by the host that holds the Work records.
INFORMATION_USE_ACTIONS=frozenset({'information_use'})
#: #961: offered only when this Work has a skill binding (skills on and at least one loadable skill).
SKILL_ACTIONS=frozenset({'skill_load','skill_resource','method_gap','skill_save'})
#: #617: calls that only leave an advisory note; their failure is recorded but is no failed step of the Work.
#: #1600: a refused skill_save (a copied run, a limit) leaves the Work's outcome as it was.
ADVISORY_ACTIONS=frozenset({'method_gap','skill_save'})
#: What a skill call records as its Work evidence: the exact revision read (never its text), and #32's part and gap note.
#: #1291: ``adopted``/``reference``/``skills_switched_on`` record a reference skill this Work added from its pin.
SKILL_EVIDENCE_KEYS=('skill','digest','revision','licence','source','path','part','method_gap','adopted','reference','skills_switched_on',
                    'candidate','outside_content')
#: #774: owner-state actions held by the Still service (Memory approval, the
#: calendar connector, preparation acceptance, the paired Telegram chat).  A trusted-local CLI turn
#: reaches them through the service relay (``cli_browser_relay``), exactly as
#: it reaches the browser tools; they then run in the service's Capabilities.
# #1445 part 4: derived from ``manifests.HOST_TOOLS`` (``service_held``): Memory, calendar, preparations, location,
# Drive (#1172), API slots (#1216), code runs (#1380), settings (#814) and the information-use audit (#826).
OWNER_STATE_ACTIONS=frozenset(name for name,tool in HOST_TOOLS.items() if tool.service_held)
#: Every action a trusted-local CLI turn runs in the service rather than in its bridge.
HOST_RELAYED_ACTIONS=BROWSER_ACTIONS|OWNER_STATE_ACTIONS

#: Host actions that write owner text into a private store, and the store's
#: label (#605 N2).  A successful
#: write event labels its Work durably, whichever process ran the tool.
PRIVATE_WRITE_PROVENANCE={'save_note':'personal-space','save_result':'connected-document','save_memory':'owner-memory','forget_record':'owner-memory'}
#: Host actions that write owner text into a private store.
PRIVATE_WRITE_ACTIONS=tuple(PRIVATE_WRITE_PROVENANCE)
# #744: every result is outside input unless its host action has this narrower
# return contract. New tools, aliases, cached metadata and failed transports
# default to marking; result strings/flags never declare their own authority.
OWNER_ONLY_RESULT_ACTIONS = frozenset({
 # Canonical owner Memory (including source owner words) and owner folder grants.
 'list_memory', 'search_memory', 'list_roots',
 # Recall/find inherit explicit marks of the returned source Works at intake.
 # Other forget operations return only host deletion/undo receipts.
 'search_conversation', 'forget_record',
 # Local write receipts echo this Work's arguments and host identities only.
 'save_note', 'save_result', 'save_memory',
 # #1600: an owner skill candidate's receipt (its name, ref and Still's own provenance mark).
 'skill_save',
 # Host delivery, context-proposal and scheduling receipts; no remote response.
 'tell_owner', 'ask_location', 'propose_current_state', 'schedule_preparation', 'update_check_state',
 # The loop's completion receipt, handled before Capabilities dispatch.
 'finish',
})
# Conversation recall can itself contain read excerpts. Canonical Memory and
# grant listings, tool inventories, advisory receipts and the audit stay in
# their existing host projections.
READ_RESULT_EXCLUDED_ACTIONS = OWNER_ONLY_RESULT_ACTIONS | {'list_agents','method_gap','information_use'}
#: Public destinations whose every lookup Still composes (#605): after private
#: work, and in a clean context too (excluded values, place wording).
PUBLIC_TASK_ACTIONS=frozenset({'web_search','weather','public_page_read'})
#: The outbound calls whose text is compared.  ``capability_search`` already
#: refuses a query carrying a held value, so it is not listed.
OUTBOUND_MATCH_ACTIONS=frozenset({'web_search','public_page_read','public_download','weather','browser_open','browser_type','api_request','code_run'})
#: #618 E1: the actions whose transport marks its hand-off (``handed_off``): the outbound calls,
#: and a browser click, whose press goes to the page from ``BrowserSession._input``.
HAND_OFF_ACTIONS=OUTBOUND_MATCH_ACTIONS|frozenset({'browser_click'})
#: Host actions that only read and have no external or durable effect.  A Work
#: whose every failed attempt is one of these may still succeed after a later
#: read recovers (#606 owner Q2); the service's parking guard reuses the set.
# #1445 part 4: every host action that is not a write (``manifests.HOST_TOOLS``): navigations and reads in the
# owner's browser session (#656, #953), the settings snapshot (#814), Still's own Work records (#826), pinned
# skill files (#961) and a sandboxed code run that sends only reads (#1380).
EFFECT_FREE_READS=frozenset(name for name,tool in HOST_TOOLS.items() if not tool.write)
#: #787: the declared effect classes of a ``browser_open`` that only loads a
#: page.  The declaration is the model's, recorded on every event of the call
#: as ``declared_effect`` (``declared_effect()``); it can only narrow what counts
#: as an effect for that one action.  A click or typing, a declared ``mutate``
#: or ``payment``, and a call with no recorded declaration stay effects.
PAGE_LOAD_EFFECTS=frozenset({'read','navigate'})
#: #899: a click or typing step that declared ``read``/``navigate`` changed nothing Still
#: could observe when it started no non-GET form submission and spent no owner approval.
OBSERVED_INPUT_ACTIONS=frozenset({'browser_click','browser_type'})
#: Public network reads that may be retried once after a transient failure.
NETWORK_READS=frozenset({'web_search','public_page_read','weather'})
CONNECTOR_APPROVAL_NOTE='connector_approval_note'
#: #618 E1: writes that stay with the owner: an interim message on the Work's own chat, a result
#: file in the owner's result folder, a Memory save (C5: current or a MemoryCandidate).  None is an
#: external effect, and each has its own idempotency (the Work's message limit, one result file per
#: Work, Memory keys), so none ever blocks continuation.  A location request is not listed: a Work
#: that already prompted the owner for a location is not replayed (#774).
OWNER_LOCAL_ACTIONS=frozenset({'tell_owner','save_result','save_memory',CONNECTOR_APPROVAL_NOTE})
#: #1170: Still's own owner records that a later attempt of the same Work revises in place rather than
#: sets up again: a scheduled preparation (``schedule_preparation replaces``, and the store's per-Work
#: content key that returns the same row for the same call) and an entrusted line (``entrusted_line
#: revise`` on its id and version).  They stay ``changed`` (``record_effect``) for every reader; only a
#: re-delegation within the same Work continues past them, its brief naming each record
#: (``revisable_record_note``).  Each later run of such a record is its own Work, under its own approvals.
REVISABLE_RECORD_ACTIONS=PREPARATION_ACTIONS|LINE_ACTIONS
#: Steps inside a stateful page session: the same step is a repeat only on the
#: same page, keyed on the digest of the page state the session last returned.
PAGE_STEP_ACTIONS=frozenset({'browser_click','browser_type'})
#: #627: host actions that change only Still-internal, revisable state.  They
#: are neither a failure nor goal evidence: a run whose only tool was one of
#: them concludes like ordinary conversation, and a done claim cannot rest on
#: them (they are dropped from its evidence before the judgment).
INTERNAL_STATE_ACTIONS=frozenset({'propose_current_state'})
#: #386: the calls a CLI route may have in flight together: effect-free reads, without the page
#: state of browser steps, a code run, the Work's skill state or a method-gap record.
CONCURRENT_CALL_READS=frozenset(EFFECT_FREE_READS-BROWSER_ACTIONS-CODE_ACTIONS-{'skill_load','skill_resource','method_gap','public_download'})

#: #627: a lookup whose only terms were withdrawn current-context location text.
CONTEXT_WITHDRAWN_TEXT=msg('agent_runtime.context_withdrawn')
#: #820: a page address that carries a stored secret's value is not requested.
PAGE_ADDRESS_SECRET_TEXT=msg('agent_runtime.page_address_holds_secret')
#: A lookup whose query (or weather place) is empty once stored secrets are removed (#826).
PUBLIC_TASK_UNRESOLVED=msg('agent_runtime.public_query_empty')
#: #617: the stored-secret redactor failed, so nothing was sent or kept.
REDACTION_UNAVAILABLE_TEXT=msg('agent_runtime.redaction_unavailable')
#: #606 T5: a calendar read with no calendar read nothing; never a satisfied read.
CALENDAR_UNCONFIGURED=msg('agent_runtime.calendar_unconfigured')
#: #1172: a Drive read with no current connection read nothing.
DRIVE_UNCONNECTED=msg('agent_runtime.drive_unconnected')
#: #150: a mail read with no current Gmail connection read nothing.
MAIL_UNCONNECTED=msg('agent_runtime.mail_unconnected')
#: #659: a preparation the owner has not accepted yet.
PREPARATION_PROPOSED=msg('agent_runtime.preparation_proposed')
#: #814: a settings change drafted, waiting for the owner's confirmation.
SETTINGS_PENDING=msg('agent_runtime.settings_pending')
DELEGATE_INCOMPLETE=msg('agent_runtime.delegate_incomplete')
DELEGATE_FAILED=msg('agent_runtime.delegate_failed')
TRANSIENT_READ_TEXT=msg('agent_runtime.transient_read_retry')
TRANSIENT_FAILURE_TEXT=msg('agent_runtime.transient_tool_failure')
REPEAT_PATH_TEXT=(msg('agent_runtime.repeat_path'))
#: #617: a repeated page step is refused with a page step's own next steps, not a search's.
REPEAT_PAGE_STEP_TEXT=msg('agent_runtime.repeat_page_step')

#: The single local owner ``Capabilities`` writes Memory for.  ``QuickStore``
#: uses the same default, and it is the owner id the shipped MemoryCandidate
#: review surface acts under, so a candidate refused here is approvable there.
MEMORY_OWNER='local-owner'
#: What the owner is told when a model write was held back, by reason.  A
#: refusal is never silent: the reason also reaches the durable tool event
#: (``evidence_summary``) and the candidate itself stays owner-inspectable.
MEMORY_REFUSALS={
 'no-owner-memory-request':msg('agent_runtime.memory_confirmation_required'),
 'value-not-in-owner-request':msg('agent_runtime.memory_not_requested'),
 'value-is-the-request':msg('agent_runtime.request_not_memory'),
 'replaces-a-memory-the-request-did-not-name':msg('agent_runtime.memory_replacement_not_requested'),
 # #918 slice (a): a write by a package tool or a delegated specialist stays a MemoryCandidate (C5).
 'third-party-write':msg('agent_runtime.memory_confirmation_required'),
 # #918 review P1: a stored secret or a credential-shaped value never enters Memory (pilot invariant a).
 'secret-shaped-value':msg('agent_runtime.credential_not_remembered'),
}
SECRET_SHAPED_VALUE='secret-shaped-value'
#: #918 slice (a): why a ``save_memory`` call is not the owner's own worker writing.  A package-declared
#: tool (its id is not the built-in one) or a delegated specialist is a third party under C5: its write
#: stays a pending MemoryCandidate with the owner's ask.  The owner's own worker saves directly, with undo.
THIRD_PARTY_MEMORY_WRITE='third-party-write'
#: #818: trail states that did what the call is for.  ``proposed`` is a
#: ``save_memory`` held as a pending MemoryCandidate: a recorded proposal the
#: owner confirms, neither a failed action nor evidence of the goal.
SETTLED_STATES=frozenset({'succeeded','proposed'})

def memory_proposal(action, result):
 """Whether a ``save_memory`` result (or its Evidence summary) is a pending MemoryCandidate (#818)."""
 return (action=='save_memory' and isinstance(result,dict) and result.get('state')=='pending'
         and bool(result.get('refused_because')))

#: #836: what the worker reads for a ``save_memory`` held for the owner's one-tap
#: answer.  Presence: the secretary speaks, Still stays invisible, so it names
#: no Still, approval, candidate or storage; it stays truthful (not remembered yet).
MEMORY_ASK_WORKER_NOTE=('Not remembered yet: the owner will be asked with one tap whether to remember this. '
                        'Do not describe how remembering works; you may say you would like to remember it.')
#: #836: the same, in the owner's words, where a verified step is listed.
MEMORY_ASK_OWNER_TEXT=msg('agent_runtime.memory_ask_owner')
#: #918 slice (a): what the worker reads for a ``save_memory`` the owner's worker saved at once.
#: Truthful (remembered) and free of storage talk; the owner is told by Still, with undo.
MEMORY_SAVED_WORKER_NOTE=('Remembered. In your reply, say in passing and in the owner\'s terms what you will keep in mind '
                          '(part of the answer, not a separate "remembered" line), so they can correct it or ask you to undo '
                          'it (forget_record revert). Do not ask whether to remember it and do not describe how '
                          'remembering works.')

#: #204: each identity is prefixed with its kind, so a mail id equal to a Drive file id stays two items.
ITEM_REF_KINDS=(('message_id','message:'),('file_id','file:'))

def _item_ref(item):
 """One item's whole identity in Still's evidence vocabulary (#151): a message or file id, or a folder path.

 Compared whole (Codex review: two long paths sharing a prefix stay two items); only its shown form is bounded.
 A bare string is a listed mail id (``mail_search`` evidence)."""
 if not isinstance(item,dict):return 'message:'+item if isinstance(item,str) and item else ''
 for key,kind in ITEM_REF_KINDS:
  if isinstance(item.get(key),str) and item[key]:return kind+item[key]
 if item.get('root_id') and isinstance(item.get('path'),str) and item['path']:return f"path:{item['root_id']}:{item['path']}"
 return ''

#: #151 (Codex review): a mail id is kept whole - the Gmail reader accepts ids up to 128 characters
#: (``gmail._MESSAGE_ID``) - so two ids sharing a prefix stay two items.
MAIL_ID_CHARS=128
#: #151: a listing keeps a short digest of up to this many listed identities, so a later read is
#: matched to the listing it belongs to without persisting every private id or path.
READ_STATE_DIGESTS=200

def _ref_digest(ref):
 return hashlib.sha256(ref.encode('utf-8','replace')).hexdigest()[:16]

def listed_digests(items):
 """Digests of every listed item's identity, in its evidence shape (#151, Codex review)."""
 return [_ref_digest(ref) for ref in (_item_ref(item) for item in list(items or ())[:READ_STATE_DIGESTS]) if ref]

EFFECT={'type':'string','enum':['read','navigate','mutate','payment']}

def _url_parts(url):
 """``(data text, host)`` of one URL: its path and query percent-decoded, and its host (#167).

 The host is the destination, shown on its own, so it is not part of the compared text.  The
 fragment is not sent in the request, so it is not compared either.
 """
 from urllib.parse import unquote_plus, urlsplit
 try:parts=urlsplit(str(url or '').strip())
 except ValueError:return '',''
 text=' '.join(unquote_plus(part) for part in (parts.path,parts.query) if part and part!='/')
 return text,(parts.hostname or '')

#: #717: a subscription CLI attempt takes minutes, so 600 s let one re-delegation at most;
#: the owner can ask other things while a Work runs (#17). #927: a progressing CLI
#: turn uses the remaining Work time minus its closing reserve; no stdout line for
#: ``bounded_execution.MAX_TIMEOUT_SECONDS`` ends it for inactivity.
WORK_DEADLINE_SECONDS=1500

class ToolError(ValueError):
 """A tool refusal with a stable ``code`` and, when known, the authority it ``requires`` (#606 T2).

 A ``ValueError`` so every existing handler (run_agent, the MCP bridge)
 treats it exactly like the refusals it already handles.
 """
 def __init__(self,message,code,requires=None,ran=None):
  super().__init__(message);self.code=code;self.requires=requires
  if ran is False:self.ran=False

def observed_page_load(detail):
 """Whether a failed click or typing step's record shows it only navigated (#618 E1, #1496, #103).

 Declared ``read``/``navigate``, and its failure record carries Still's observation
 (``observed_step``) that the step started no non-GET form submission and spent no owner
 approval.  Such a step changed nothing Still could observe, so its ``press_unconfirmed`` or
 timeout is settled, not unknown.  Only a failure record carries ``observed_step`` at its top level.
 """
 if not isinstance(detail,dict):return False
 value=detail.get('declared_effect');seen=detail.get('observed_step')
 return (isinstance(value,str) and value in PAGE_LOAD_EFFECTS and isinstance(seen,dict)
         and seen.get('posted') is False and seen.get('approved') is False)

#: What one tool call did to state outside this conversation, as recorded.
EFFECT_NONE,EFFECT_DRAFT,EFFECT_CHANGED,EFFECT_UNKNOWN='none','draft','changed','unknown'

_MEMORY_WORD=re.compile(r'[^\W_]+')

_MEMORY_CJK=re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]')

_MEMORY_DIGITS=re.compile(r'\d+')

def owner_said(word,owner_words):
 """Is one proposed word present in the owner's own authenticated words?

 Exact equality would be unusable: a model writes ``meetings`` where the
 owner wrote ``meeting``, and Korean agglutinates, so the owner's ``회의``
 comes back as ``회의를``.  A shared stem is therefore accepted - four
 characters for alphanumeric text, two for CJK where two characters already
 carry a whole morpheme - and only between words of near-equal length, so a
 short proposed word cannot ride on a long unrelated one.

 A token carrying a digit is exempt from all of that and must match exactly.
 Stem matching on digits is not an approximation of meaning, it is a wrong
 number: independent review demonstrated ``12345678`` covering ``12349999``,
 ``1234567890`` covering ``1234567899``, ``5000원`` covering ``50000원`` and
 ``3월15일`` covering ``3월25일`` - each written straight into canonical
 Memory.  The earlier form of this docstring claimed bare numbers already
 matched exactly; that was true only for digit runs shorter than the stem,
 and the adversarial corpus that "confirmed" it happened to contain only
 those.  Amounts, dates, account numbers and identifiers are the values where
 being approximately right is worse than refusing.
 """
 digits=_MEMORY_DIGITS.findall(word)
 for owner in owner_words:
  if word==owner:return True
  owner_digits=_MEMORY_DIGITS.findall(owner)
  if digits or owner_digits:
   # Every digit run must be identical and in the same order. A Korean
   # particle may still differ (`3월15일이야` covers `3월15일`) but no digit
   # may, so 5000원/50000원 and 12345678/12349999 are refused.
   if digits!=owner_digits:continue
   residue,owner_residue=_MEMORY_DIGITS.sub('',word),_MEMORY_DIGITS.sub('',owner)
   # The digits are already identical; a Korean particle on the owner's own
   # token must not refuse their own value, so the text around them only has
   # to agree as far as the shorter one goes.
   if residue.startswith(owner_residue) or owner_residue.startswith(residue):return True
   continue
  if _MEMORY_CJK.search(word) or _MEMORY_CJK.search(owner):
   # Korean conjugates as well as agglutinates: the owner's `선호를` becomes
   # the model's `선호합니다`, so neither is a prefix of the other. Two CJK
   # characters already carry a whole morpheme, so a shared stem is the
   # right test here and the collision risk is different in kind.
   if len(word)<2 or len(owner)<2 or abs(len(word)-len(owner))>3:continue
   if word[:2]==owner[:2]:return True
   continue
  # Latin text gets prefix containment rather than a shared stem. Sharing
  # four characters let `conference` cover `confidential` - a different word
  # the owner never said. Requiring one to be a prefix of the other still
  # accepts the inflection this exists for (`meeting`/`meetings`,
  # `prefer`/`preference`) and refuses words that merely start alike.
  #
  # This trades one direction for the other and the CJK branch above keeps a
  # near-equal-length guard that this one cannot: `prefer`/`preference` is the
  # inflection the rule exists for and `pass`/`password` is an unrelated word,
  # and both are 4-to-8-character prefix pairs, so no length rule separates
  # them. A short owner word can therefore cover a longer unrelated one.
  # `owner_covers` requires every word of the value, which bounds the exposure
  # without removing it. Recorded, with both directions asserted, in
  # tests/test_memory_owner_coverage_corpus.py.
  if len(word)<4 or len(owner)<4:continue
  if word.startswith(owner) or owner.startswith(word):return True
 return False

# Bounded recent conversation shared by every route: the last 16 messages,
# newest first until the byte budget is spent, never cutting the current request.
CONTEXT_MESSAGES=16

STRING={'type':'string'}

# --- SEC-PROGRESS-01 (#718): what a running call may show the owner ---------
#
# Every model-facing tool accepts one optional ``status``: a short sentence the
# model writes about what this call is doing.  The model writes the wording
# (Constitution C16); Still only validates, bounds and redacts it and records
# it on the call's own ``running`` event.  Nothing else reads it: it is removed
# from the arguments before validation, caching, repeat keys and execution.
STATUS_ARGUMENT='status'

def split_status(args):
 """``(arguments without status, status)`` - the runtime never reads the status otherwise (#718)."""
 if not isinstance(args,dict) or STATUS_ARGUMENT not in args:return args,None
 return {key:value for key,value in args.items() if key!=STATUS_ARGUMENT},args[STATUS_ARGUMENT]

def check_arguments(parameters,args):
 """The schema-level argument check shared by the native loop and the MCP facade.

 Check the object, scalar and array schemas declared by Still's tools,
 including finish, before any value is used as a key. Unknown and missing
 fields are refused rather than dropped. This is the tool-schema subset,
 not a general JSON Schema implementation (no refs or external resolution).
 """
 def invalid(path,reason):
  raise ToolError(f"{msg('agent_runtime.invalid_tool_arguments')} {path}: {reason}",'invalid_arguments',ran=False)
 def check(spec,value,path):
  kind=spec.get('type')
  if kind=='object':
   if not isinstance(value,dict):invalid(path,'expected object')
   properties=spec.get('properties',{})
   missing=set(spec.get('required',()))-set(value)
   if missing:invalid(path,'missing required fields: '+', '.join(sorted(missing)))
   if spec.get('additionalProperties') is False and set(value)-set(properties):
    invalid(path,'unexpected fields; allowed: '+', '.join(properties))
   for key,item in value.items():
    if key in properties:check(properties[key],item,f'{path}.{key}')
  elif kind=='array':
   if not isinstance(value,list):invalid(path,'expected array')
   for index,item in enumerate(value):check(spec['items'],item,f'{path}[{index}]')
  elif kind=='string':
   if not isinstance(value,str):invalid(path,'expected string')
  elif kind=='boolean':
   if not isinstance(value,bool):invalid(path,'expected boolean')
  elif kind in ('integer','number'):
   if (isinstance(value,bool) or not isinstance(value,(int,float))
       or isinstance(value,float) and not math.isfinite(value) or kind=='integer' and not isinstance(value,int)):
    invalid(path,'expected finite '+kind)
   if value<spec.get('minimum',-math.inf) or value>spec.get('maximum',math.inf):invalid(path,'number outside bounds')
  else:raise ValueError('Unsupported tool schema type')
  if 'enum' in spec and value not in spec['enum']:invalid(path,'expected one of '+json.dumps(spec['enum'],ensure_ascii=False))
 check(parameters,args,'arguments')
 return args
