"""Work source provenance, owner-lookup text limits and the held-value comparison of outbound text."""

import json
import re
import unicodedata

from . import chrome_history
from . import work_status as ws
from .messages import msg
from .runtime_shared import (
    _MEMORY_DIGITS,
    _MEMORY_WORD,
    _url_parts,
    API_ACTIONS,
    BROWSER_ACTIONS,
    CONTEXT_MESSAGES,
    DRIVE_ACTIONS,
    MAIL_ACTIONS,
    OUTBOUND_MATCH_ACTIONS,
    owner_said,
    PRIVATE_WRITE_PROVENANCE,
)

PRIVATE_PROVENANCE={'find_files':'connected-document','read_file':'connected-document',
                    'list_notes':'personal-space','list_memory':'owner-memory',
                    'search_memory':'owner-memory',
                    'search_conversation':'owner-conversation',
                    'save_memory':'owner-memory','list_roots':'owner-folder-names',
                    # #794: list shows forgotten items the owner can still undo.
                    'forget_record':'owner-memory',
                    'calendar_query':'owner-calendar',
                    **{action:'owner-drive' for action in DRIVE_ACTIONS},
                    **{action:'owner-mail' for action in MAIL_ACTIONS},
                    'browser_history_search':chrome_history.PROVENANCE,
                    # #1216: a response read with the owner's API credential.
                    **{action:'owner-api' for action in API_ACTIONS},
                    **{action:'owner-browser-session' for action in BROWSER_ACTIONS}}

UNATTRIBUTED_PROVENANCE='unattributed-tool-evidence'

# #826 (owner decision 2026-09-28): these labels no longer close a public
# destination.  They record which owner sources entered a Work's context, for
# its information-use audit and its turn record (``record_turn_sent``).
DELEGATED_PREFIX='delegated:'

# --- Per-Work source provenance (#605) --------------------------------------
#
# The history-window source used to be decided from the message *role* on the
# CLI route (any earlier assistant answer closed public egress, so a greeting
# did) and from the file-workspace job list on the API route (so an earlier
# `/notes` answer stayed open and its text could be put in a search query).
# Neither is provenance.  Every Work now records, before model use, the
# sources that entered its context -- this turn's spliced/read sources and the
# sources of every earlier Work whose messages it was shown -- and a later Work
# reads those records for exactly the messages it is shown.  Because a reply is
# labelled with everything its worker saw, a summary, repetition or paraphrase
# of private material keeps the label across later turns and restarts.
#
# A Work with no record (every Work before #605, or one whose record could not
# be written) is `unrecorded`.  Migration never guesses that old material was
# public.  Owner-typed conversation is recorded as `owner-conversation`.
# #826: a record for the turn record and the information-use audit, not a gate.
HISTORY_PREFIX='history:'

OWNER_CONVERSATION='owner-conversation'

UNRECORDED_PROVENANCE='unrecorded'

WORK_SOURCES_KEY='work_source_provenance'

WORK_SOURCES_LIMIT=400

def base_label(label):
 """A provenance label without its delegated/history route prefixes."""
 label=str(label)
 while True:
  for prefix in (DELEGATED_PREFIX,HISTORY_PREFIX):
   if label.startswith(prefix):label=label[len(prefix):];break
  else:return label

class _HostOnlyResult(dict):
 """A result constructed entirely by Still at a no-content return site.

 Never wrap a provider result or decide this from provider-supplied flags.
 This Python type is not representable by a worker's JSON tool result.
 """

def recorded_private_sources(store, job_id, tools=None):
 """Private-source labels a Work's own successful tool events already carry.

 Every successful private read is a durable ``tool_events`` row, so this
 survives a restart and a second MCP bridge process.  Labels are keyed on the
 *host action*: the recorded ``host_action`` and the tool id's declared action
 in ``tools`` (any one suffices), so a package alias of a private read taints
 exactly like the built-in.
 """
 with store.db() as db:
  rows=db.execute("SELECT tool, detail FROM tool_events WHERE job_id=? AND status='succeeded'",(job_id,)).fetchall()
 labels=set()
 for tool,detail in rows:
  try:parsed=json.loads(detail or '{}')
  except ValueError:parsed=None
  parsed=parsed if isinstance(parsed,dict) else {}
  recorded=parsed.get('host_action')
  # #182 review: a result save that found a folder grant missing wrote and read nothing.
  evidence=parsed.get('evidence') if isinstance(parsed.get('evidence'),dict) else {}
  if 'save_result' in (recorded,tool) and evidence.get('saved') is False:continue
  # A setup-required file read or search read nothing either.
  if {'read_file','find_files'}&{recorded,tool} and 'setup-required' in (evidence.get('qualifiers') or ()):continue
  # Union, not precedence: any reading that names a private read taints.
  for action in (recorded,(tools or {}).get(tool,{}).get('host_action'),tool):
   if not isinstance(action,str):continue
   # A private-store *write* labels its Work too (#605 N2): a CLI's
   # `save_note` runs in the bridge process, and only this durable event
   # tells a later Work that the owner row it saved is not public context.
   label=PRIVATE_PROVENANCE.get(action) or PRIVATE_WRITE_PROVENANCE.get(action)
   if label:labels.add(label)
 return labels

def work_source_records(store):
 rows=store.config(WORK_SOURCES_KEY,{})
 return rows if isinstance(rows,dict) else {}

def work_sources(store, job_id, tools=None, records=None, document_jobs=()):
 """Base source labels of one Work, or ``{'unrecorded'}`` when it has no record.

 The stored record (written before model use) is unioned with the Work's
 durable tool events and the file-workspace document-job list, so a record
 can only be widened by what actually happened, never narrowed.
 """
 records=work_source_records(store) if records is None else records
 if not isinstance(job_id,str) or not job_id or not isinstance(records.get(job_id),list):
  labels={UNRECORDED_PROVENANCE}
 else:
  labels={base_label(label) for label in records[job_id]}|recorded_private_sources(store,job_id,tools)
 if store.outside_content_sources(job_id):labels.add('outside-content')
 if job_id in set(document_jobs or ()):labels.add('connected-document')
 return labels

def history_provenance(store, rows, tools=None, document_jobs=()):
 """History-window labels for exactly the earlier messages a Work is shown."""
 records=work_source_records(store);labels=set()
 for row in rows:
  labels|=work_sources(store,row.get('job_id'),tools,records,document_jobs)
 return {HISTORY_PREFIX+label for label in labels}

# -- #701: deterministic provenance for Works recorded before #605 -------------
#
# Every Work before #605 is `unrecorded`, and every later Work shown one of its
# messages carries `history:unrecorded`, so one old conversation kept
# Still-composed public egress closed for good (and, until #705, the CLI's
# own web search too).  The backfill below
# derives a legacy Work's sources from what it durably left behind -- never
# from a judgment about its text -- and records them once, so every later turn
# agrees.  A legacy Work is clean only when every signal below is absent; any
# private signal, or a Work whose reply did not come from a model turn (a
# rule-handled `/notes`, settings or knowledge reply leaves no tool event),
# stays unrecorded.
WORK_SOURCES_BACKFILL_KEY='work_source_backfill'

#: 2 (#703): the window reaches a Work's last message (a parked Work that resumed,
#: or a queued one, was shown later messages), and a Work a connector file splice
#: could have reached without a trace stays unknown.  A store that ran version 1
#: is corrected by widening only.
WORK_SOURCES_BACKFILL_VERSION=2

#: The notes-summary commands whose prompt splices every note (the service's own literal check).
NOTES_SUMMARY_COMMANDS=('/summarize','메모 요약')

#: Turn-provenance labels that are record-only and never mean a private store was read:
#: the owner profile, current context and prepared answers sections (#658/#627/#659),
#: the CLI's unmediated-read note, unknown history, and the pre-#605
#: `conversation-history` flag (set whenever earlier conversation was shown, the
#: #603 finding).  What earlier conversation carried is resolved through the window.
_RECORD_ONLY_LABELS=frozenset({'owner-memory','owner-current-context','owner-preparations',OWNER_CONVERSATION,
                               'engine-unmediated-read',UNRECORDED_PROVENANCE,'conversation-history'})

#: Tool events that show the reply came from a model or CLI turn.
_MODEL_TURN_TOOLS=('model','subscription_engine')

def legacy_splice_possible(store, job_id, splice_chats=()):
 """Whether a connector file splice could have reached a Work that left no trace of one (#703).

 Before #570 a turn could have the owner's selected connector files spliced
 into its prompt without any durable record.  That was possible only for a
 chat the connector had been set up for, so ``splice_chats`` -- supplied by
 the service from durable connector state, never from message text -- names
 them.  A Work with a #570 turn record is judged by that record instead.
 """
 chats={chat for chat in (splice_chats or ()) if isinstance(chat,int) and not isinstance(chat,bool)}
 if not chats:return False
 chat=(store.job(job_id) or {}).get('chat_id')
 if chat not in chats:return False
 return not (callable(getattr(store,'turn_provenance',None)) and isinstance(store.turn_provenance(job_id),dict))

def legacy_work_sources(store, job_id, tools=None, document_jobs=(), splice_chats=()):
 """The base source labels of a Work that has no source record, or None when it stays private (#701).

 Deterministic signals only: its successful private tool events, the
 file-workspace document-job list, a context-inbox attachment, a note saved
 under its id, the notes-summary command, its turn-provenance record (#570)
 and whether a model or CLI produced its reply.  Clean is
 ``{owner-conversation}`` plus ``engine-unmediated-read`` for a subscription
 CLI turn (its CLI could read host files Still never labels, #605 F1).
 A Work a connector file splice could have reached without a trace
 (``legacy_splice_possible``, #703) also carries ``unrecorded``: its sources
 are unknown, so it is private, not clean.
 """
 if not isinstance(job_id,str) or not job_id:return None
 job=store.job(job_id)
 if not job or ws.is_active(job.get('status')):return None
 if job_id in set(document_jobs or ()):return None
 if recorded_private_sources(store,job_id,tools):return None
 if str(job.get('message') or '').strip() in NOTES_SUMMARY_COMMANDS:return None
 with store.db() as db:
  if db.execute('SELECT 1 FROM context_job_attachments WHERE job_id=?',(job_id,)).fetchone():return None
  if db.execute('SELECT 1 FROM notes WHERE id=?',(job_id,)).fetchone():return None
  tools_seen={row['tool'] for row in db.execute('SELECT DISTINCT tool FROM tool_events WHERE job_id=?',(job_id,))}
 if not tools_seen&set(_MODEL_TURN_TOOLS):
  # A rule-handled reply is clean only for the owner-explicit greeting form
  # (`/start`, `/help`), read with Still's own deterministic parser; every
  # other rule reply (notes, settings, knowledge, ...) may carry a store.
  from .conversation_handoff import INTENT_GREETING, IntentClassifier
  explicit=IntentClassifier().explicit(str(job.get('message') or '').strip())
  if getattr(explicit,'intent',None)!=INTENT_GREETING:return None
  return {OWNER_CONVERSATION}
 record=store.turn_provenance(job_id) if callable(getattr(store,'turn_provenance',None)) else None
 if isinstance(record,dict):
  seen={base_label(label) for label in [*(record.get('prompt_withheld') or []),*(record.get('egress_taint') or [])]}
  if seen-_RECORD_ONLY_LABELS:return None
 labels={OWNER_CONVERSATION}
 if 'subscription_engine' in tools_seen:labels.add(ENGINE_UNMEDIATED)
 # #703: unknown, not clean -- and the known labels are kept beside it.
 if legacy_splice_possible(store,job_id,splice_chats):labels.add(UNRECORDED_PROVENANCE)
 return labels

def backfill_work_sources(store, tools=None, document_jobs=(), keep_messages=100, window=None, corrected_before=None,
                          splice_chats=()):
 """``{job_id: labels}`` to record so pre-#605 history stops reading as private (#701).

 Walks the transcript in order of each Work's first message.  Each Work is
 resolved from its own record, or -- when it has none and is older than every
 recorded Work -- from ``legacy_work_sources``.

 The history a Work was shown is approximated by its *span*: the ``window``
 messages before its first message (the size ``turn_context`` packs, and no
 smaller) through its own last message (#703).  Every run of a Work is shown
 the newest window when it starts (``store.history()[-16:]``), so a Work that
 parked and resumed -- or waited queued behind later requests -- was shown
 messages after its first one; the span covers every run.  A Work in the span
 that is not resolved yet (it began later) counts as unknown, so a resumed
 Work with interleaved messages keeps ``history:unrecorded`` instead of being
 narrowed from the window before its first message only.

 A legacy Work inherits its span's sources as ``history:`` labels, and a
 recorded Work's ``history:unrecorded`` is replaced by them once every Work in
 its span is resolved.  A Work that stays private keeps closing everything
 shown after it.

 ``corrected_before`` is the time a version-1 backfill ran on this store, if
 one did.  Version 1 read only the window before a Work's first message and
 did not know which Works a connector file splice could have reached, so a
 record of a Work created before then (or whose Work row is gone) may be too
 narrow.  Each such record is widened -- never narrowed -- by its span's
 history labels and, where ``legacy_splice_possible``, ``unrecorded``; later
 Works then inherit the widened labels through the same walk.

 Only Works among the last ``keep_messages`` messages (what
 ``QuickStore.history`` can show) are returned for recording.
 """
 window=CONTEXT_MESSAGES if window is None else window
 records=work_source_records(store)
 with store.db() as db:
  messages=[row['job_id'] for row in db.execute('SELECT job_id FROM messages ORDER BY id')]
  recorded=[job for job in records if isinstance(job,str)]
  earliest=None
  for start in range(0,len(recorded),500):
   chunk=recorded[start:start+500]
   row=db.execute(f"SELECT MIN(created) AS created FROM jobs WHERE id IN ({','.join('?'*len(chunk))})",chunk).fetchone()
   if row and row['created'] is not None:earliest=row['created'] if earliest is None else min(earliest,row['created'])
 first={};last={}
 for index,job in enumerate(messages):
  if isinstance(job,str) and job:
   first.setdefault(job,index);last[job]=index
 keep=set(job for job in messages[-keep_messages:] if isinstance(job,str) and job)
 from .preparations import preparation_of
 resolved={};updates={}
 for job,index in sorted(first.items(),key=lambda item:item[1]):
  # The span, without this Work's own messages (#703).
  in_window=[other for other in messages[max(0,index-window):last[job]+1] if other!=job]
  shown={other for other in in_window if isinstance(other,str) and other}
  inherited=set()
  # A message without a valid Work id (older than the job_id column) is never
  # dropped: its provenance is unknown, so it counts as `unrecorded`.
  if any(not isinstance(other,str) or not other for other in in_window):inherited.add(UNRECORDED_PROVENANCE)
  for other in shown:inherited|=resolved.get(other,{UNRECORDED_PROVENANCE})
  history={HISTORY_PREFIX+label for label in inherited}
  work=store.job(job) or {}
  raw=records.get(job)
  if isinstance(raw,list):
   labels={str(label) for label in raw};original=set(labels)
   # A preparation's Work is shown its origin Work's owner request, not the
   # recent window (#659): its history is never resolved or widened from it.
   preparation=preparation_of(work.get('request_key'))
   if HISTORY_PREFIX+UNRECORDED_PROVENANCE in labels and not preparation:
    # Resolved: the unknown is replaced by what the span carried.  Not
    # resolved: it stays, and the span's known labels are added beside it.
    if UNRECORDED_PROVENANCE not in inherited:labels=(labels-{HISTORY_PREFIX+UNRECORDED_PROVENANCE})|history
    else:labels|=history
   created=work.get('created')
   if (corrected_before is not None and not preparation
       and not (isinstance(created,(int,float)) and created>=corrected_before)):
    # #703: a record version 1 may have written or narrowed; widen only.
    labels|=history
    if legacy_splice_possible(store,job,splice_chats):labels.add(UNRECORDED_PROVENANCE)
   if labels!=original and job in keep:updates[job]=sorted(labels)
   resolved[job]={base_label(label) for label in labels}|recorded_private_sources(store,job,tools)
   continue
  created=work.get('created')
  legacy=earliest is None or (isinstance(created,(int,float)) and created<earliest)
  derived=legacy_work_sources(store,job,tools,document_jobs,splice_chats) if legacy else None
  if derived is None:
   resolved[job]={UNRECORDED_PROVENANCE}
   continue
  labels=derived|history
  resolved[job]={base_label(label) for label in labels}
  if job in keep:updates[job]=sorted(labels)
 return updates

#: #605 D1: the explicit owner command whose typed query is sent as typed
#: (a convenience since #654; an ordinary request needs no command).
EXPLICIT_SEARCH_PREFIX='/search '

#: A trusted-local CLI can read host files Still never labels (#604/#616).
#: Its reply is therefore recorded with this history-window label (the bridge
#: skips it on rehydration).
ENGINE_UNMEDIATED='engine-unmediated-read'

#: Hangul compared on jamo (#605 owner scope): at least this many jamo, so a
#: jamo-level match spans more than one bare syllable.
LOOKUP_JAMO_MIN=5

#: The provider's own limit for one query string (LocalTools.search); a
#: longer composed query drops trailing words.  No other length, word-count
#: or per-Work lookup cap applies since #654 (the #607 budget bounds turns).
LOOKUP_QUERY_MAX=500

#: #605 P1-A: the only non-whitespace characters a clean-context separator may
#: keep (search operators and ordinary punctuation), per separator and in total.
LOOKUP_SEPARATOR_CHARS=frozenset('.-+#:/"\'(),&')

#: Before the first and after the last kept token only an opening/closing
#: quote or parenthesis may stay.
LOOKUP_LEADING_CHARS=frozenset('"\'(')

LOOKUP_TRAILING_CHARS=frozenset('"\')')

LOOKUP_SEPARATOR_MAX=3

LOOKUP_SEPARATOR_TOTAL=12

_DIGIT_SEPARATOR=re.compile(r'(?<=\d)[\W_]+(?=\d)')

#: #605 P3-E: stroke letters and ligatures without a canonical decomposition,
#: folded like diacritics before comparison.
_LETTER_FOLD=str.maketrans({'Ł':'L','ł':'l','Ø':'O','ø':'o','Đ':'D','đ':'d','Ħ':'H','ħ':'h','ı':'i','ß':'ss',
                            'ẞ':'SS','Æ':'AE','æ':'ae','Œ':'OE','œ':'oe','Þ':'TH','þ':'th','Ŀ':'L','ŀ':'l',
                            'Ð':'D','ð':'d','Ŧ':'T','ŧ':'t','Ɨ':'I','ɨ':'i','Ƚ':'L','ƚ':'l','Ȼ':'C','ȼ':'c'})

def lookup_norm(text):
 """The comparison form of lookup text (#605 N4, P1-C and the owner scope).

 NFKD with combining marks (Mn/Me) removed, then NFKC; every character with a
 Unicode digit value (Nd and No: ``١`` ``१`` ``❶`` ``➀`` Kharoshthi ``𐩁``) as
 its ASCII digit; stroke letters and ligatures folded (``Ł`` ``Ø`` ``Æ``, P3-E);
 casefolded.  Full-width, compatibility, case, digit-script
 and diacritic variants compare equal.  Only for comparison: what is sent is
 the worker's (NFKC) text.
 """
 text=unicodedata.normalize('NFKD',str(text or ''))
 text=unicodedata.normalize('NFKC',''.join(ch for ch in text if unicodedata.category(ch) not in ('Mn','Me')))
 # Letters whose stroke or ligature has no Unicode decomposition (P3-E).
 text=text.translate(_LETTER_FOLD)
 out=[]
 for ch in text:
  value=unicodedata.digit(ch,None)
  out.append(str(value) if value is not None else ch)
 return ''.join(out).casefold()

_JONG_TO_CHO={}
for _code in range(0x11A8,0x1200):
 _name=unicodedata.name(chr(_code),'')
 if not _name.startswith('HANGUL JONGSEONG '):continue
 # A cluster final (``ᆰ`` RIEUL-KIYEOK) is its component consonants (P3-D);
 # a single final is its leading-consonant form.
 try:_JONG_TO_CHO[chr(_code)]=''.join(unicodedata.lookup('HANGUL CHOSEONG '+part)
                                      for part in _name[len('HANGUL JONGSEONG '):].split('-'))
 except KeyError:pass

def jamo_key(text):
 """Hangul of ``text`` as one jamo sequence (#605 owner scope).

 Syllables are decomposed, compatibility jamo (``ㄱ``) and trailing
 consonants fold to the leading consonant form and cluster finals (``ᆰ``,
 ``ㄺ``) to their component consonants, so ``김철수``, ``기ᄆ처ᄅ수``,
 ``김처ᄅ수`` and ``ㄱㅣㅁㅊㅓㄹㅅㅜ`` share one key and ``닭`` equals ``ㄷㅏㄹㄱ``.
 Non-Hangul is dropped.
 """
 out=[]
 for ch in unicodedata.normalize('NFKD',lookup_norm(text)):
  if 0x1100<=ord(ch)<=0x11FF:out.append(_JONG_TO_CHO.get(ch,ch))
 return ''.join(out)

def lookup_words(text):
 return _MEMORY_WORD.findall(lookup_norm(text))

def value_digit_runs(texts):
 """Digit runs of values, with separators between digit groups removed.

 ``M1234-5678``, ``M1234 5678`` and ``m12345678`` all give ``12345678``, so
 a reformatted or split identifier is still recognised (#605 N4).
 """
 runs=set()
 for text in texts:
  runs.update(_MEMORY_DIGITS.findall(_DIGIT_SEPARATOR.sub('',lookup_norm(text))))
 return runs

#: A partial digit run shorter than this is not treated as part of a value
#: (#605 R7): ``3`` of ``3일`` is not a piece of ``12345678``.
MIN_PARTIAL_DIGITS=4

def _digits_inside(word,runs):
 """A digit run of ``word`` (normalised, P1-C) is part of one of ``runs``.

 The run must be the whole value or at least MIN_PARTIAL_DIGITS long.
 """
 word=lookup_norm(word)
 return any(run in value and (run==value or len(run)>=MIN_PARTIAL_DIGITS)
            for run in _MEMORY_DIGITS.findall(word) for value in runs)

def select_lookup_words(value, excluded):
 """Still's selection of the outbound tokens of one lookup value (#654 pilot posture).

 Returns ``(kept, dropped)``: every token of ``value`` (read after NFKC, so
 spans index the string ``rebuild_lookup_value`` reads) in the worker's own
 order and spelling, minus a token that matches an excluded value -- a saved
 private value or a value this Work wrote to a private store -- or whose
 digit run is part of one, in any spelling (#605 N4).  Nothing else is
 judged, reordered, deduplicated or capped.
 """
 excluded_words=[word for text in excluded for word in lookup_words(text)]
 excluded_runs=value_digit_runs(excluded)
 kept=[];dropped=0
 for match in _MEMORY_WORD.finditer(unicodedata.normalize('NFKC',str(value or ''))):
  shown=match.group(0);word=lookup_norm(shown)
  if (excluded_words and owner_said(word,excluded_words)) or _digits_inside(word,excluded_runs):
   dropped+=1;continue
  kept.append({'word':shown,'span':match.span()})
 return kept,dropped

def rebuild_lookup_value(value, kept):
 """The worker's string with only kept tokens and admissible separators (#605 P2-1, P1-A, P2-B).

 ``value`` is read after NFKC.  Kept tokens are emitted in their send form
 (a truncation, N1).  Separators follow LOOKUP_SEPARATOR_CHARS: whitespace
 (collapsed to one space) and a small ASCII operator allowlist, at most
 LOOKUP_SEPARATOR_MAX operator characters per separator and
 LOOKUP_SEPARATOR_TOTAL in the whole value.  Every other character --
 format/private-use/unassigned (Cf/Co/Cn, e.g. TAG or zero-width
 characters), symbols (So/Sk/Sm/Sc) and non-allowlisted punctuation -- is
 dropped.  Before the first and after the last kept token only an
 opening/closing quote or parenthesis may stay.  Two tokens are never glued: when
 a removed token or a dropped separator stood between two kept tokens, one
 space separates them, keeping only the punctuation attached to the kept
 sides (``-deno``, ``"강좌"``).
 """
 value=unicodedata.normalize('NFKC',str(value or ''))
 forms={row['span']:row['word'] for row in kept}
 tokens=[match.span() for match in _MEMORY_WORD.finditer(value)]
 kept_index=[index for index,span in enumerate(tokens) if span in forms]
 if not kept_index:return ''
 gaps=[value[(tokens[index-1][1] if index else 0):tokens[index][0]] for index in range(len(tokens))]
 tail=value[tokens[-1][1]:]
 budget=[LOOKUP_SEPARATOR_TOTAL]
 def clean(gap,inner,allowed=LOOKUP_SEPARATOR_CHARS):
  out=[];used=0
  for ch in gap:
   if ch.isspace():
    if not out or out[-1]!=' ':out.append(' ')
   elif ch in allowed and used<LOOKUP_SEPARATOR_MAX and budget[0]>0:
    out.append(ch);used+=1;budget[0]-=1
  text=''.join(out)
  # Never glue two tokens: an emptied inner separator becomes one space.
  return text if text or not inner else ' '
 first,last=kept_index[0],kept_index[-1]
 parts=[clean(gaps[first] if first==0 else _right_attached(gaps[first]),False,LOOKUP_LEADING_CHARS)]
 for a,b in zip(kept_index,kept_index[1:]):
  parts.append(forms[tokens[a]])
  sep=gaps[b] if b==a+1 else _left_attached(gaps[a+1])+' '+_right_attached(gaps[b])
  parts.append(clean(sep,True))
 parts.append(forms[tokens[last]])
 parts.append(clean(tail if last==len(tokens)-1 else _left_attached(gaps[last+1]),False,LOOKUP_TRAILING_CHARS))
 return re.sub(r' {2,}',' ',''.join(parts)).strip()

def _left_attached(gap):
 """Punctuation attached to the token on the left of ``gap`` (up to its first whitespace)."""
 spaces=[index for index,ch in enumerate(gap) if ch.isspace()]
 return gap[:spaces[0]] if spaces else ''

def _right_attached(gap):
 """Punctuation attached to the token on the right of ``gap`` (after its last whitespace)."""
 spaces=[index for index,ch in enumerate(gap) if ch.isspace()]
 return gap[spaces[-1]+1:] if spaces else ''

#: Longest joined span (characters) compared against withheld/written words.
LOOKUP_SPAN_MAX=32

def _script_class(ch):
 """Coarse script of one normalised character, for splitting mixed tokens (``kim철수``)."""
 if ch.isdigit():return 'd'
 code=ord(ch)
 if 0xAC00<=code<=0xD7AF or 0x1100<=code<=0x11FF or 0x3130<=code<=0x318F:return 'h'
 if 0x3040<=code<=0x30FF:return 'k'
 if 0x3400<=code<=0x9FFF or 0xF900<=code<=0xFAFF:return 'c'
 return 'l'

def lookup_pieces(text):
 """``[(token, piece)]`` of a string: each normalised token split into same-script runs."""
 out=[]
 for token in lookup_words(text):
  start=0
  for index in range(1,len(token)+1):
   if index==len(token) or _script_class(token[index])!=_script_class(token[start]):
    out.append((token,token[start:index]));start=index
 return out

def _contain_min(ch):
 return 2 if _script_class(ch) in ('h','c','k') else 3

def lookup_text_violations(text, excluded):
 """Tokens of an outbound string that match a written or saved private value (#605).

 ``text`` is compared in ``lookup_norm`` form.  A token is withheld when:

 * it matches an excluded word (``owner_said``) or its digit run is part of
   one (N4/R7);
 * it takes part in a run of adjacent same-script pieces -- joined with no
   separator, up to LOOKUP_SPAN_MAX characters, 2+ characters, not digits
   only -- that is a substring of an excluded word, also after NFC
   recomposition of spaced jamo (``ㅇ ㅣ ㅅ ㅜ`` is ``이수``) and on the jamo
   key (``ㄱㅣㅁㅊㅓㄹㅅㅜ``) with at least LOOKUP_JAMO_MIN jamo (P2-D, P2-C);
 * an excluded value (2+ Hangul/CJK/kana or 3+ other characters) occurs
   INSIDE the pieces joined without separators, or its jamo key
   (LOOKUP_JAMO_MIN+ jamo) inside their jamo key: ``김철수님``,
   ``mrkimchulsoo``, ``기ᄆ처ᄅ수님`` (P1-A, P2-B).  Only the pieces that
   overlap the occurrence are withheld.

 This over-blocks: an outbound word of 2+ characters inside an excluded
 word, and an outbound word containing one, are withheld too.  The digit
 runs of the whole string with separators removed are checked as well
 (``M123 456 78``).  Returns ``(bad tokens, digits_joined)``.
 """
 excluded_words=[word for value in excluded for word in lookup_words(value)]
 excluded_jamo=[key for key in (jamo_key(word) for word in excluded_words) if len(key)>=LOOKUP_JAMO_MIN]
 contained=[word for word in excluded_words if word and not word.isdigit() and len(word)>=_contain_min(word[0])]
 runs=value_digit_runs(excluded)
 bad=set()
 for word in lookup_words(text):
  if (excluded_words and owner_said(word,excluded_words)) or _digits_inside(word,runs):
   bad.add(word)
 pieces=lookup_pieces(text)
 if excluded_words:
  for start in range(len(pieces)):
   joined=''
   for end in range(start,len(pieces)):
    joined+=pieces[end][1]
    if len(joined)>LOOKUP_SPAN_MAX:break
    if len(joined)<2 or joined.isdigit():continue
    composed=unicodedata.normalize('NFC',joined)
    if any(form in word for form in {joined,composed} for word in excluded_words):
     bad.update(token for token,_piece in pieces[start:end+1]);continue
    key=jamo_key(joined)
    if len(key)>=LOOKUP_JAMO_MIN and all(_script_class(ch)=='h' for ch in joined) \
       and any(key in word_key for word_key in excluded_jamo):
     bad.update(token for token,_piece in pieces[start:end+1])
  # A value inside the outbound pieces (joined without separators).
  concat='';owner=[];jamo='';jamo_owner=[]
  for index,(_token,piece) in enumerate(pieces):
   concat+=piece;owner.extend([index]*len(piece))
   key=jamo_key(piece);jamo+=key;jamo_owner.extend([index]*len(key))
  def mark(where,first,last):
   bad.update(pieces[index][0] for index in set(where[first:last]))
  for word in contained:
   at=concat.find(word)
   while at>=0:mark(owner,at,at+len(word));at=concat.find(word,at+1)
  for word_key in excluded_jamo:
   at=jamo.find(word_key)
   while at>=0:mark(jamo_owner,at,at+len(word_key));at=jamo.find(word_key,at+1)
 joined_runs=value_digit_runs([text])
 digits_joined=any(len(value)>=MIN_PARTIAL_DIGITS and value in run for run in joined_runs for value in runs) \
     or any(len(run)>=MIN_PARTIAL_DIGITS and run in value for run in joined_runs for value in runs)
 return bad,digits_joined

def finalize_lookup_text(value, kept, excluded, *, max_length=LOOKUP_QUERY_MAX):
 """Build the outbound string (``rebuild_lookup_value``) and re-check it; withhold whatever still matches.

 A token that matches is removed and the string rebuilt; when only a
 cross-token digit run matches, every digit-bearing token is removed.
 Returns ``(text, removed)``; ``text`` is '' when nothing admissible remains.
 """
 rows=list(kept);removed=0
 # The worker's own string is checked first: a word removed earlier must not
 # hide the neighbour it was split from (``김 철수`` -> ``김``, P2-D).
 bad,digits_joined=lookup_text_violations(value,excluded)
 if bad or digits_joined:
  keep=[row for row in rows if lookup_norm(row['word']) not in bad
        and not (digits_joined and _MEMORY_DIGITS.search(row['word']))]
  removed+=len(rows)-len(keep);rows=keep
 for _ in range(4):
  text=rebuild_lookup_value(value,rows)
  if not text:return '',removed
  if len(text)>max_length:
   # The provider's query length: drop trailing words until it fits.
   while rows and len(rebuild_lookup_value(value,rows))>max_length:
    rows=rows[:-1];removed+=1
   continue
  bad,digits_joined=lookup_text_violations(text,excluded)
  if not bad and not digits_joined:return text,removed
  keep=[row for row in rows if lookup_norm(row['word']) not in bad
        and not (digits_joined and _MEMORY_DIGITS.search(row['word']))]
  removed+=len(rows)-len(keep);rows=keep
 return '',removed+len(rows)

def explicit_search_query(message):
 """The query of an owner-typed ``/search <query>`` message, or None (#605 D1)."""
 text=str(message or '').strip()
 if not text.startswith(EXPLICIT_SEARCH_PREFIX):return None
 query=text[len(EXPLICIT_SEARCH_PREFIX):].strip()
 return query or None

PROFILE_PREFIX='profile.'

def owner_stated_profile(memory_key, result):
 """Whether a save_memory result is a ``profile.`` fact saved as current Memory (#804; #918: the owner's worker saves directly)."""
 return (str(memory_key or '').startswith(PROFILE_PREFIX) and isinstance(result,dict)
         and result.get('state')=='current' and not result.get('requires_owner_approval'))

def work_saved_values(store, job_id):
 """Audit input, never a redaction set: this Work's saved candidates, memories and notes."""
 import hashlib
 with store.db() as db:
  # Accepted profile facts are covered by the current-Memory audit query.
  written=[row['content'] for row in db.execute('SELECT content,memory_key,state FROM memory_candidates WHERE work_key=?',(store._work_binding(job_id),))
           if not (row['state']=='accepted' and str(row['memory_key'] or '').startswith(PROFILE_PREFIX))]
  # Retain every state: superseded/retracted values can still occur in outbound text.
  written.extend(row['content'] for row in db.execute("SELECT content,memory_key FROM memories WHERE work_key=?",(store._work_binding(job_id),))
                 if not str(row['memory_key'] or '').startswith(PROFILE_PREFIX))
  # A note this Work saved: `/note` stores it under the Work id, `save_note`
  # under sha256(Work id + content).  Survives a restarted bridge (#605 N2).
  for row in db.execute('SELECT id,content FROM notes'):
   if row['id']==job_id or row['id']==hashlib.sha256((job_id+str(row['content'])).encode()).hexdigest():written.append(row['content'])
  return written

def lookup_sources(store, job_id):
 """Check a running Work binding and return its current request; raise if it stopped."""
 job=store.job(job_id) if isinstance(job_id,str) and job_id else None
 if not job or job.get('status')!='running':
  raise ValueError(msg('agent_runtime.work_no_longer_running'))
 return {'current':job.get('message') or ''}

# --- AUDIT-OUTBOUND-01 (#167, #28 option A): held values seen in outbound text --
#
# Detect and show only.  After an outbound call Still mediates has run, its
# outbound text is compared with the values Still holds for the owner, using
# the #605 matcher (``lookup_text_violations``).  A match is recorded on the
# information-use view as labels only - where the value is kept (a Memory key, or
# "this Work's own writes"), the tool and the destination host.  Neither the
# value nor the outbound text is stored, and nothing is blocked or rewritten:
# the comparison runs when the owner opens the information-use audit (#820).

#: Bounds: match labels kept per call, Memory rows compared, and characters of one outbound text compared
#: (the matcher's cost grows with text length times held words: about a second for 1,000 characters
#: against 500 Memory rows, when the audit opens).
OUTBOUND_MATCHES_MAX=12

HELD_MEMORY_MAX=500

OUTBOUND_TEXT_MAX=1000

#: The source label of a value this Work wrote to a private store that is not current Memory (audit only, #818).
WRITTEN_SOURCE='work_write'

#: #245: the comparison bounds a call's Evidence names when it was cut off by them, so the
#: information-use view can say what was not compared (``outbound_comparison_cut``).
COMPARISON_CUT_MEMORY='memory_rows'

COMPARISON_CUT_TEXT='text_chars'

#: #245: when an overlap the #605 matcher finds counts as carrying a held value.  The #605 matcher
#: withholds any shared 2+ character span, which is right for keeping a value out of a lookup but
#: names everyday words (``생일``, ``저녁``, ``marathon``) as held values in the information-use
#: view.  Lengths are in normalised characters: a shared digit run (or a whole held one of
#: MIN_PARTIAL_DIGITS+), a span inside a held identifier, one Hangul/Han/kana span or several
#: shorter ones, a whole capitalised word of a cased script, or most of the held value.
HELD_SHARED_DIGITS=6

HELD_IDENTIFIER_SPAN=5

HELD_UNCASED_SPAN=3

HELD_OTHER_UNCASED_SPAN=5

HELD_UNCASED_TOTAL=5

HELD_MARKED_WORD=4

HELD_COVERAGE=0.8

HELD_JAMO_SPAN=7

_HELD_JOINED=re.compile(r'[^\W_][-_.@/][^\W_]|_')

#: #1875: the characters that join the parts of one name (``jhlee-dev``, ``jh.lee@x.example``, ``__jhlee__``).
_NAME_JOINERS='-_.@/+'

def _held_names(chunk):
 """The joined names in one held chunk, as written: split only at punctuation, symbols and spaces that
 are not joiners (Unicode categories, so a name's combining marks stay in it), joiners other than ``_``
 trimmed from the ends (``jhlee-dev.``), and only pieces that still contain a joiner."""
 pieces,piece=[],''
 for ch in chunk:
  if ch not in _NAME_JOINERS and unicodedata.category(ch)[0] in 'PSZ':
   pieces.append(piece);piece=''
  else:piece+=ch
 pieces.append(piece)
 return [piece for piece in (piece.strip('-.@/+') for piece in pieces)
         if any(ch in _NAME_JOINERS for ch in piece) and any(ch.isalnum() for ch in piece)]

def _held_name_forms(run):
 """``run`` itself, and without a tail of another script on its last part (``report로``: a particle
 written onto a name).  A last part wholly in another script (``abcd-東京``) is part of the name, never cut."""
 last=re.split(r'[-_.@/+]+',run)[-1]
 scripts=[_script_class(ch) for ch in last if ch.isalpha()]
 if not scripts or scripts[-1]==scripts[0]:return (run,)
 keep=len(last)
 while keep and last[keep-1].isalpha() and _script_class(last[keep-1])!=scripts[0]:keep-=1
 return (run,run[:len(run)-len(last)+keep])

_BARE_JAMO=re.compile('[\u1100-\u11ff\u3130-\u318f]')

def _held_words(text):
 """``[(word, marked)]`` of one text for the #245 comparison: normalised words without digits.

 ``marked`` is a cased-script word with a capital other than only the first letter of the text's
 first word (``Thompson``, ``GitHub``, not ``Training`` opening a sentence): a name, not vocabulary.
 """
 out=[]
 for index,match in enumerate(_MEMORY_WORD.finditer(unicodedata.normalize('NFKC',str(text or '')))):
  shown=match.group(0)
  capitals=[at for at,ch in enumerate(shown) if ch.isupper()]
  word=''.join(ch for ch in ''.join(lookup_words(shown)) if not ch.isdigit())
  if word:out.append((word,bool(capitals) and not (index==0 and capitals==[0])))
 return out

def _longest_shared(a,b):
 from difflib import SequenceMatcher
 if not a or not b:return 0
 return SequenceMatcher(None,a,b,autojunk=False).find_longest_match(0,len(a),0,len(b)).size

def _shared_spans(held_words,text_words):
 """``[(span, word index, offset)]``: 2+ character spans a held text shares with an outbound text.

 Longest first, each character used once on either side, never across a word boundary.
 """
 from difflib import SequenceMatcher
 held=list('\x00'.join(held_words));text=list('\x01'.join(text_words))
 where=[(index,offset) for index,word in enumerate(held_words) for offset in range(len(word)+1)]
 spans=[]
 while True:
  # The held text is the matcher's indexed side: it is the short one.
  found=SequenceMatcher(None,text,held,autojunk=False).find_longest_match(0,len(text),0,len(held))
  if found.size<2:return spans
  spans.append((''.join(held[found.b:found.b+found.size]),*where[found.b]))
  held[found.b:found.b+found.size]=['\x02']*found.size
  text[found.a:found.a+found.size]=['\x03']*found.size

def outbound_view(text):
 """The outbound side of ``carries_held_value``, computed once per text (#245).  Held for one comparison only."""
 shown=unicodedata.normalize('NFKC',str(text or ''))
 words=lookup_words(shown)
 return {'runs':value_digit_runs([shown]),'words':set(words),'joined':''.join(words),
         'held_words':[word for word,_marked in _held_words(shown)],
         'jamo':[key for key in map(jamo_key,words) if key] if _BARE_JAMO.search(shown) else None}

def carries_held_value(text,value,view=None):
 """Whether outbound ``text`` carries the held ``value`` rather than sharing an everyday word with it (#245).

 For the information-use view only: the #605 lookup and browser exclusions keep their wider match,
 and a value this passes is confirmed by the #605 matcher (``held_value_matches``).  Generic: digits,
 identifiers, Unicode script and case, never a language's vocabulary.  ``view`` is
 ``outbound_view(text)`` when the caller compares one text with many values.
 """
 view=view or outbound_view(text)
 held_runs=value_digit_runs([value])
 if any(run in view['runs'] for run in held_runs if len(run)>=MIN_PARTIAL_DIGITS) \
    or any(_longest_shared(run,other)>=HELD_SHARED_DIGITS for run in held_runs for other in view['runs']):
  return True
 # A date or amount of two numbered words (``3월 14일``).
 if len({word for word in lookup_words(value) if _MEMORY_DIGITS.search(word)}&view['words'])>=2:return True
 for chunk in unicodedata.normalize('NFKC',str(value or '')).split():
  ident=''.join(lookup_words(chunk))
  mixed=_MEMORY_DIGITS.search(ident) and any(ch.isalpha() for ch in ident)
  if mixed and len(ident)>=HELD_IDENTIFIER_SPAN and _longest_shared(ident,view['joined'])>=HELD_IDENTIFIER_SPAN:
   return True
  # #1875: a letters-only joined name (``jhlee-dev``, ``jh.lee@greenfactory.example``) is carried whole,
  # delimiters ignored, or by a whole side of an ``@``/``/`` - as exact data match does - never by one
  # of its words (``build`` of ``nightly-build-report``), which the word rules above already judge.
  if not mixed and _HELD_JOINED.search(chunk.strip('\'"()[]{}.,;:!?')):
   for run in _held_names(chunk):
    for whole in {part for form in _held_name_forms(run) for part in (form,*re.split('[@/]+',form))}:
     whole=''.join(lookup_words(whole))
     if len(whole)>=HELD_IDENTIFIER_SPAN and whole in view['joined']:return True
 held=_held_words(value);words=[word for word,_marked in held]
 spans=_shared_spans(words,view['held_words'])
 uncased=[]
 for span,index,offset in spans:
  if any(ch.lower()!=ch.upper() for ch in span):
   if held[index][1] and span==words[index] and len(span)>=HELD_MARKED_WORD:return True
   continue
  # Hangul is written with spaces between words: a span starting inside one is a fragment of it.
  if _script_class(span[0])=='h' and offset and _script_class(words[index][offset-1])=='h':continue
  uncased.append(span)
  if len(span)>=(HELD_UNCASED_SPAN if _script_class(span[0]) in ('h','k','c') else HELD_OTHER_UNCASED_SPAN):return True
 if len(uncased)>=2 and sum(map(len,uncased))>=HELD_UNCASED_TOTAL:return True
 if view['jamo']:
  # Hangul spelled in bare jamo (``기ᄆ처ᄅ수``): compared on jamo keys, a span of more than two syllables.
  keys=[key for key in map(jamo_key,lookup_words(value)) if key]
  if any(len(span)>=HELD_JAMO_SPAN for span,_index,_offset in _shared_spans(keys,view['jamo'])):return True
 letters=sum(map(len,words))
 return letters>=3 and sum(len(span) for span,_index,_offset in spans)>=HELD_COVERAGE*letters

def outbound_texts(action,args,result):
 """``[(text, destination)]``: what one mediated outbound call carried, and where (#167).

 Read for the held-value comparison only and never stored.  A lookup's text
 is what Still sent (``sent``) when it composed the call, else the call's
 arguments; a URL contributes its path and query (and the landed URL after a
 redirect to another host); typed browser text goes to
 the page it was typed into; an API request carries its URL and body; a code
 run, the paths of the requests its sandbox let out. The audit cannot
 recover the runner's in-memory query, body or header values (#820).
 """
 args=args if isinstance(args,dict) else {}
 result=result if isinstance(result,dict) else {}
 out=[]
 if action in ('web_search','weather'):
  sent=result.get('sent') if isinstance(result.get('sent'),dict) else None
  source=sent or args
  if action=='web_search':destination=str(result.get('provider') or args.get('provider') or '')
  else:
   # A city (and country code) goes to the geocoding search; coordinates carry no text.
   from .local_tools import GEOCODING_SEARCH
   destination=_url_parts(GEOCODING_SEARCH)[1]
  out.extend((source[key],destination) for key in ('query','city','country') if isinstance(source.get(key),str))
 elif action in ('public_page_read','public_download','browser_open'):
  out.append(_url_parts(args.get('url')))
  # A redirect to another host sends the landed request there too: its own path and query, as returned.
  landed=_url_parts(result.get('url'))
  if landed[1] and landed[1]!=out[-1][1]:out.append(landed)
 elif action=='browser_type':
  out.append((args.get('text'),_url_parts(result.get('url'))[1]))
 elif action=='api_request':
  text,host=_url_parts(args.get('url'))
  body=args.get('body')
  if body is not None and not isinstance(body,str):body=json.dumps(body,ensure_ascii=False,default=str)
  out.append((' '.join(part for part in (text,body) if part),host))
 elif action=='code_run':
  for row in result.get('requests') or ():
   if isinstance(row,dict) and row.get('allowed'):
    out.append((_url_parts('http://h'+str(row.get('path') or ''))[0],str(row.get('host') or '')))
 return [(str(text),str(destination)[:253]) for text,destination in out if isinstance(text,str) and text.strip()]

def held_value_matches(texts,held):
 """The held values ``texts`` carry, as labels: ``[{'source', 'key', 'destination'}]`` (#167).

 ``held`` is ``[(source, key, value)]``.  A value matches when the #605
 matcher (``lookup_text_violations``) finds it in a text in any spelling it
 covers (spacing, digit runs, jamo) and the overlap carries the value rather
 than an everyday word it shares (``carries_held_value``, #245).  Only the
 first OUTBOUND_TEXT_MAX characters of a text are compared
 (the information-use view names the cut and applies its smaller view budget).  The result holds no value and no text.
 """
 matches=[]
 for text,destination in texts:
  text=text[:OUTBOUND_TEXT_MAX]
  # #245: the values the text carries rather than shares an everyday word with (cheap, per value);
  # the #605 matcher then confirms them.  Every rule of that matcher is "any excluded value", so a
  # group that does not match holds no matching value: halving finds the few that do.
  view=outbound_view(text)
  carried=[row for row in held if carries_held_value(text,row[2],view)]
  groups=[carried] if carried else []
  while groups:
   rows=groups.pop()
   bad,digits=lookup_text_violations(text,[value for _source,_key,value in rows])
   if not bad and not digits:continue
   if len(rows)>1:
    groups.extend((rows[len(rows)//2:],rows[:len(rows)//2]));continue
   source,key,_value=rows[0]
   row={'source':source,'key':key,'destination':destination}
   if row not in matches:matches.append(row)
   if len(matches)>=OUTBOUND_MATCHES_MAX:return matches
 return matches

def outbound_evidence(capabilities,action,args,result):
 """Cheap destination receipt; #820 compares retained text only when the audit opens.

 The marker distinguishes new records (including an empty comparison) from
 legacy call-time match labels. No owner values or outbound payloads are read.
 """
 if action not in OUTBOUND_MATCH_ACTIONS:return {}
 args=args if isinstance(args,dict) else {}
 result=result if isinstance(result,dict) else {}
 out={'outbound_comparison':'deferred'}
 if action=='public_download':
  hosts=result.get('destinations',[])
  if hosts:out.update(contacted=True,sources=hosts)
 if action=='browser_open':
  hosts=list(dict.fromkeys(host for host in (_url_parts((args or {}).get('url'))[1],_url_parts((result or {}).get('url'))[1]) if host))
  if hosts:out['destination']=hosts[0][:253]
  if len(hosts)>1:out['landed']=hosts[1][:253]
 return out

class EvidenceLog(list):
 """Tool evidence that records the provenance of everything put into it.

 A list subclass rather than a ``record_evidence`` method because ``run_agent``
 appends to ``capabilities.evidence`` directly, and so would any future call
 site.  Provenance must not depend on every caller remembering to declare it,
 so the label is taken at the point of storage.  An entry whose tool is not a
 recognised private source is labelled ``unattributed-tool-evidence`` rather
 than ignored: no known-public result is ever put in this list, so an
 unrecognised one is an unreviewed source, not a safe one.
 """
 def __init__(self,provenance):
  super().__init__();self.provenance=provenance;self._hold=None
 def append(self,item):
  held=getattr(self._hold,'held',None)
  if held is not None:
   held.append((self.append,(item,),{}));return
  super().append(item)
  self.provenance.add(PRIVATE_PROVENANCE.get(item.get('tool') if isinstance(item,dict) else None,UNATTRIBUTED_PROVENANCE))
 def extend(self,items):
  for item in items:self.append(item)
