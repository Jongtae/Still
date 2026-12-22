"""Best-effort Telegram reactions, typing, reply controls and formatting.

Receipt reactions can use the owner's Judgment AI (#858). After delivery,
the decided outcome and observed record writes determine the closing reaction.
This module also supplies the observed step and waiting text used by other surfaces.
"""

from . import work_status as ws
from .messages import msg
from .telegram_locale import Text, ai_text
import html
import re
import time
from dataclasses import dataclass

from .orchestrator import EVENT_TOOL, PLANNED

# --- typed presentation vocabulary -------------------------------------------

WAIT_NONE = 'none'
WAIT_CHAT_ACTION = 'chat_action'

#: Waiting dots used by the iMessage wait status.
DOTS_FRAMES = ('· · ·',)
#: No observed step in flight.
NO_STEP_LINE = ''
_TRAILING_ELLIPSIS = re.compile(r'(?:\s*(?:…|\.{2,}))+\s*$')


def draft_frame(line, frame):
    """Dots frame ``frame`` with an optional line.

    A trailing ellipsis on the line is dropped, since the dots replace it.
    Never empty.
    """
    dots = DOTS_FRAMES[frame % len(DOTS_FRAMES)]
    model = isinstance(line, Text)
    line = _TRAILING_ELLIPSIS.sub('', str(line or '')).strip()
    if model:
        line = ai_text(line)
    return line + ' ' + dots if line else dots


# --- live step lines (SEC-PROGRESS-01 / #718) ----------------------------------
#
# While a tool call of the running Work is observed in flight (its ``running``
# tool event, or a CLI's own streamed search item), its line is available to
# waiting surfaces. The wording is the model's own ``status``
# (validated, bounded and redacted in ``agent_runtime.progress_step``); without
# one, a generic line keyed only on the tool kind plus the host or query taken
# from the observed arguments.  Nothing here names a site, provider or task
# (Constitution C16), and no line is shown for a call that was not observed.

#: Any other tool kind.
DEFAULT_STEP_TEXT = msg('step.default')
#: #710: the orchestrator's planned-attempt event (``orchestrator.EVENT_TOOL`` /
#: ``PLANNED``).  #740: a re-delegated attempt is announced with this line
#: only; the plan's worker, model and reason stay in the Work's Evidence
#: (작업 현황), never in the conversation.  The first attempt announces
#: nothing.
ORCHESTRATION_TOOL = EVENT_TOOL
ORCHESTRATION_PLANNED = PLANNED
RETRY_STEP_TEXT = msg('step.retry')
#: Host action -> (line with the observed target, line without one).  The
#: target placeholder is ``{host}`` or ``{query}``.
#: #1280: soft everyday wording (해요체), not tool labels; still keyed only on the tool kind.
FALLBACK_STEP_LINES = {
    'web_search': (msg('step.web.query'), msg('step.web')),
    'public_page_read': (msg('step.page_open.host'), msg('step.page_open')),
    'public_download': (msg('step.public_download.host'), msg('step.public_download')),
    'browser_open': (msg('step.page_open.host'), msg('step.page_open')),
    'browser_read': (msg('step.page_read.host'), msg('step.page_read')),
    'browser_find': (msg('step.page_find.host'), msg('step.page_find')),
    'browser_click': (msg('step.page_click.host'), msg('step.page_click')),
    'browser_type': (msg('step.page_type.host'), msg('step.page_type')),
    'browser_sign_in': (msg('step.sign_in.host'), msg('step.sign_in')),
    'weather': (None, msg('step.weather')),
    'calendar_query': (None, msg('step.calendar_query')),
    'list_roots': (None, msg('step.roots')),
    'find_files': (None, msg('step.find_files')),
    'read_file': (None, msg('step.read_file')),
    'drive_search': (None, msg('step.drive_search')),
    'drive_read': (None, msg('step.drive_read')),
    'browser_history_search': (None, msg('step.browser_history_search')),
    'mail_search': (None, msg('step.mail_search')),
    'mail_read': (None, msg('step.mail_read')),
    'a2a_message': (None, 'Contacting a registered counterpart'),
    'api_request': (None, msg('step.api')),
    'code_run': (None, msg('step.code_run')),
    'list_notes': (None, msg('step.list_notes')),
    'save_note': (None, msg('step.save_note')),
    'save_result': (None, msg('step.save_result')),
    'list_memory': (None, msg('step.list_memory')),
    'search_memory': (None, msg('step.list_memory')),
    'search_conversation': (None, '이전 대화를 찾아보고 있어요.'),
    'save_memory': (None, msg('step.save_memory')),
    'forget_record': (None, msg('step.forget')),
    'list_agents': (None, msg('step.list_agents')),
    'delegate_agent': (None, msg('step.delegate')),
    'propose_current_state': (None, msg('step.current_state')),
    'schedule_preparation': (None, msg('step.schedule')),
    'update_check_state': (None, msg('step.update_check_state')),
    'entrusted_line': (None, msg('step.schedule')),
    'ask_location': (None, msg('step.ask_location')),
    'tell_owner': (None, msg('step.tell_owner')),
    'settings_read': (None, msg('step.settings_read')),
    'information_use': (None, msg('step.information_use')),
    'settings_change': (None, msg('step.settings_change')),
    'capability_search': (None, msg('step.capability_search')),
    'skill_load': (None, msg('step.skill')),
    'skill_resource': (None, msg('step.skill')),
    'method_gap': (None, msg('step.skill')),
    'skill_save': (None, msg('step.skill')),
}


#: #881: the masking marks redaction leaves in a text (``browser_session.REDACTED``,
#: ``[가림: N자]``, ``[경로 가림]``, ``[redacted]``, ``[Still data]``, ``[turn folder]``).
#: #819: a step line carrying one is shown with the rest of its words; only the mark
#: stands where the credential was.
MASK_MARK = re.compile(r'\[(?:가림(?::[^\]]*)?|경로 가림|redacted|Still data|turn folder)\]', re.IGNORECASE)


def masked(text):
    """Whether ``text`` carries a masking mark (#881)."""
    return isinstance(text, str) and MASK_MARK.search(text) is not None


def step_line(step, last_host=None, clean=None):
    """The line for one observed running step, or None for an approval step.

    ``step`` is the recorded ``progress_step`` dict.  The model's ``status``
    wins; otherwise the generic line for its tool kind with the observed
    host (the call's own, else ``last_host`` - the page an earlier observed
    call of this Work opened) or query.  ``clean`` is an optional display-time
    redaction; the recorded step was already redacted once when it was recorded
    (#819).  A line ``clean`` could not redact gives way to the next plainer one -
    status, then the line with its target, then the bare line; if none is left,
    NO_STEP_LINE (the dots).  #819: a line carrying a masking mark is shown with
    the rest of its words.
    """
    if not isinstance(step, dict) or step.get('approval'):
        return None
    with_target, bare = FALLBACK_STEP_LINES.get(step.get('action'), (None, DEFAULT_STEP_TEXT))
    host = step.get('host') or last_host
    values = {'host': host if isinstance(host, str) else '',
              'query': step.get('query') if isinstance(step.get('query'), str) else ''}
    targeted = None
    if with_target:
        needed = 'host' if '{host}' in with_target else 'query'
        if values[needed]:
            targeted = with_target.format(**values)
    lines = [step.get('announce'), step.get('status'), targeted, bare]
    for line in lines:
        if not isinstance(line, str) or not line.strip():
            continue
        try:
            shown = ' '.join(str(clean(line.strip()) if clean is not None else line.strip()).split())
        except Exception:
            continue  # never show a line that could not be redacted
        if shown:
            return ai_text(shown) if line in (step.get('announce'), step.get('status')) else shown
    return NO_STEP_LINE


def draft_step(events, live=None, clean=None):
    """``(text, approval)`` for one running Work, from observed events only (#445).

    ``events`` are the Work's tool events in order (``QuickStore.task_events``
    shape).  The step in flight is the latest ``running`` event carrying a
    ``step`` that no later terminal event of the same tool and call has
    closed.  ``live`` is the CLI's own streamed step, ``{'at', 'running',
    'id', 'step'}``, or None; it counts only when not older than that event.
    ``approval`` is true while the step in flight is a payment step: then
    the only surface is the existing approval prompt and ``text`` is None.
    With no step in flight ``text`` is NO_STEP_LINE.  #477: Presence uses
    the approval gate before its developer-mode worker line.
    """
    text, approval, _identity = draft_step_details(events, live, clean)
    return text, approval


def draft_step_details(events, live=None, clean=None):
    """Return ``(text, approval, identity)`` for the current observed step.

    ``identity`` is present only for a real running tool/CLI step and remains
    stable across wait polls. Presentation can therefore react once per
    observed transition instead of once per refresh.
    """
    current = None          # (created, tool, call_id, step, host, identity)
    last_host = None
    for event in events or ():
        trace = event.get('trace') if isinstance(event.get('trace'), dict) else {}
        step = trace.get('step')
        if event.get('tool') == ORCHESTRATION_TOOL:
            # #710/#718/#740: a re-delegated attempt announces itself until its
            # first observed step, without the plan's reasoning.
            attempt = trace.get('attempt')
            if event.get('status') == ORCHESTRATION_PLANNED and isinstance(attempt, int):
                # #753: attempt 1 closes any earlier step's line (for example a preflight).
                current = ((event.get('created') or 0, ORCHESTRATION_TOOL, None, {'announce': RETRY_STEP_TEXT}, last_host, None)
                           if attempt > 1 else None)
            continue
        if event.get('status') == 'running' and isinstance(step, dict):
            created = event.get('created') or 0
            tool = event.get('tool')
            call_id = trace.get('call_id')
            identity = (event.get('id'), created, tool, call_id)
            current = (created, tool, call_id, step, step.get('host') or last_host, identity)
            if step.get('host'):
                last_host = step['host']
        elif (event.get('status') != 'running' and current is not None and event.get('tool') == current[1]
              and trace.get('call_id') == current[2]):
            current = None
    if isinstance(live, dict) and isinstance(live.get('step'), dict):
        if live.get('at', 0) >= (current[0] if current else float('-inf')):
            identity = ('live', live.get('id')) if live.get('id') is not None else ('live', live.get('at'))
            current = (live.get('at', 0), None, None, live['step'], last_host, identity) if live.get('running') else None
    if current is not None:
        if current[3].get('approval'):
            return None, True, current[5]
        return step_line(current[3], current[4], clean), False, current[5]
    return NO_STEP_LINE, False, None

CONTROL_RETRY = 'retry'

# --- reactions (PRESENCE-TG-02 / #835) -------------------------------------------

#: ``ReactionTypeEmoji.emoji`` values documented by Bot API 10.3, verbatim.
#: Bots may set only these (or a custom emoji already on the message, which
#: this module never uses); paid reactions are unavailable to bots.
TELEGRAM_REACTION_EMOJI = frozenset((
    '❤', '👍', '👎', '🔥', '🥰', '👏', '😁', '🤔', '🤯', '😱', '🤬', '😢', '🎉', '🤩', '🤮', '💩', '🙏', '👌',
    '🕊', '🤡', '🥱', '🥴', '😍', '🐳', '❤‍🔥', '🌚', '🌭', '💯', '🤣', '⚡', '🍌', '🏆', '💔', '🤨', '😐',
    '🍓', '🍾', '💋', '🖕', '😈', '😴', '😭', '🤓', '👻', '👨‍💻', '👀', '🎃', '🙈', '😇', '😨', '🤝', '✍',
    '🤗', '🫡', '🎅', '🎄', '☃', '💅', '🤪', '🗿', '🆒', '💘', '🙉', '🦄', '😘', '💊', '🙊', '😎', '👾',
    '🤷‍♂', '🤷', '🤷‍♀', '😡',
))

#: On the owner's message when the Work starts: "looking at it".  Not "done".
RECEIVED_REACTION = '👀'
#: ``succeeded``: done.
DONE_REACTION = '👌'
#: ``succeeded`` and this Work observably saved a note or a Memory item.
WROTE_REACTION = '✍'
#: Remove the bot's reaction (an empty ``setMessageReaction`` list).
CLEAR_REACTION = ''
#: Every emoji this module sets.  Each must be in TELEGRAM_REACTION_EMOJI
#: (pinned by a test).
PRESENCE_REACTIONS = (RECEIVED_REACTION, DONE_REACTION, WROTE_REACTION)

# --- Judgment-AI-chosen reactions (PRESENCE-TG-03 / #858) -------------------------
#
# Owner direction 2026-09-29: the reaction should vary with the message, and
# the owner's Judgment AI picks it (model-first; no cue list ever maps words
# to an emoji here).  Still keeps only the policy: which emoji may be used
# at all (documented reactions, curated so that nothing rude, mocking or
# dismissive can land on the owner's own message). The candidates are a
# subset of TELEGRAM_REACTION_EMOJI.

#: Offered when the Work starts, over the owner's message: acknowledgements
#: that fit a question, a request, news, a plan or a feeling.
RECEIVED_CANDIDATES = (
    '👀', '🤔', '👍', '🫡', '🤗', '😁', '🙏', '🔥', '🤩', '😎', '🤓', '👨\u200d💻', '❤', '🥰', '🎉', '😢',
    '😱', '🤯', '💯', '⚡', '😴', '🤝', '😇', '😍', '☃', '🎄', '🎃', '🍓', '🍌', '🌚', '🕊', '🦄',
)
#: Decided outcomes that end a Work.  Anything else (queued, running, parked
#: for a connection, Drive or context) is not decided yet and keeps 👀.
TERMINAL_OUTCOMES = ws.TERMINAL_OUTCOME
#: Tool kinds whose ``succeeded`` event with ``evidence.saved`` true is an
#: owner record actually written (a pending MemoryCandidate is not ``saved``).
#: The same kinds as ``AgentService.RETAINED_TOOLS``.
RECORD_WRITE_TOOLS = frozenset({'save_note', 'save_memory'})


def wrote_record(events):
    """Did this Work observably save a note or Memory item?  From tool events only."""
    for event in events or ():
        trace = event.get('trace') if isinstance(event.get('trace'), dict) else {}
        evidence = trace.get('evidence') if isinstance(trace.get('evidence'), dict) else {}
        tool = trace.get('host_action') or event.get('tool')
        if tool in RECORD_WRITE_TOOLS and event.get('status') == 'succeeded' and evidence.get('saved') is True:
            return True
    return False


#: Typed flags a tool result carries while its effect waits for the owner's
#: decision (a settings draft, a proposed preparation),
#: unless ``applied`` is true.  The same fields ``agent_runtime.event_trail``
#: and ``withheld_effect`` read.
OWNER_DECISION_FLAGS = ('requires_owner_approval', 'requires_owner_confirmation', 'requires_owner_acceptance')


def awaits_owner(events):
    """Does an observed tool event of this Work still wait for the owner's approval?"""
    for event in events or ():
        trace = event.get('trace') if isinstance(event.get('trace'), dict) else {}
        evidence = trace.get('evidence') if isinstance(trace.get('evidence'), dict) else {}
        for record in (trace, evidence):
            if record.get('applied') is not True and any(record.get(flag) for flag in OWNER_DECISION_FLAGS):
                return True
    return False


def outcome_reaction(outcome, events=(), *, delivered=True, blocked=False, awaiting_owner=False):
    """The reaction that replaces 👀 once the answer was sent, or None to leave it.

    Deterministic from the decided ``outcome`` (the Work status) and the
    Work's observed tool ``events`` (``QuickStore.task_events`` shape):

    * not a terminal outcome -> None: the Work is parked and will resume, so
      👀 stays;
    * ``succeeded``, answer ``delivered``, not a ``blocked`` projection and
      nothing awaiting the owner -> WROTE_REACTION when a note or Memory
      write was observed, else DONE_REACTION;
    * every other terminal case (``partial``, ``failed``, ``unknown``,
      ``cancelled``, ``interrupted``, a blocked reply, an answer whose
      delivery is uncertain, or a succeeded Work whose effect or proposal
      still waits for the owner's approval - ``awaiting_owner`` or
      ``awaits_owner(events)``) -> CLEAR_REACTION.  No emoji at all rather
      than a neutral one: the reply states the truth, and any gesture there
      could be read as success (a 👌 under a settings confirmation would
      read as "applied").
    """
    if not ws.is_terminal_outcome(outcome):
        return None
    if not ws.is_succeeded(outcome) or blocked or not delivered or awaiting_owner or awaits_owner(events):
        return CLEAR_REACTION
    return WROTE_REACTION if wrote_record(events) else DONE_REACTION


# --- timing -------------------------------------------------------------------

@dataclass(frozen=True)
class PresenceTiming:
    """Wait-surface thresholds in seconds since the request."""

    chat_action_after: float = 1.0
    draft_after: float = 5.0
    chat_action_refresh: float = 4.0

    def wait_surface(self, elapsed):
        """Return the typing indicator once the wait threshold is reached."""
        if elapsed < self.chat_action_after:
            return WAIT_NONE
        return WAIT_CHAT_ACTION


@dataclass
class WaitState:
    """In-memory presentation state for one running Work (never persisted)."""

    reacted: bool = False
    #: #858: the emoji currently on the owner's message (None: none set by
    #: this run), and whether the Judgment AI was already asked for it.
    reaction: str = None
    reaction_asked: bool = False
    chat_action_at: float = None
    wait_status_at: float = None
    wait_status_text: str = None
    stopped: bool = False


# --- durable reply controls -----------------------------------------------------

RETRY_LABEL = msg('button.retry')
RETRY_CONSUMED_LABEL = msg('telegram_presence.retry_requested')


def reply_controls_markup(work_id, controls, consumed=(), route_options=()):
    """Inline keyboard for the durable reply; consumed controls are disabled.

    ``route_options`` are existing signed-in subscription engines offered only
    after a typed usage-limit failure. Their callbacks remain bound to this
    exact reply and Work in the service.
    """
    row = []
    for control in controls:
        if control == CONTROL_RETRY:
            if CONTROL_RETRY in consumed:
                row.append({'text': RETRY_CONSUMED_LABEL, 'disabled': {}})
            else:
                row.append({'text': RETRY_LABEL, 'callback_data': f'p7r:{work_id}'})
    rows = [row] if row else []
    for option in route_options:
        engine_id, name = option.get('id'), option.get('name')
        if not isinstance(engine_id, str) or not isinstance(name, str) or not engine_id or not name:
            continue
        rows.append([{'text': f'{name}로 전환', 'callback_data': f'p7e:{work_id}:{engine_id}'}])
    return {'inline_keyboard': rows} if rows else None


def without_consumed(markup):
    """The same keyboard with disabled buttons dropped (fallback edit)."""
    rows = []
    for row in (markup or {}).get('inline_keyboard', []):
        kept = [button for button in row if 'disabled' not in button]
        if kept:
            rows.append(kept)
    return {'inline_keyboard': rows}


# --- formatting -------------------------------------------------------------------

_FENCE = re.compile(r'```[^\n`]*\n(.*?)```', re.S)
_HEADING = re.compile(r'^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$')
_BULLET = re.compile(r'^([ \t]*)[*+-][ \t]+(.*)$')
_CODE = re.compile(r'`([^`\n]+)`')
_LINK = re.compile(r'\[([^\]\n]+)\]\((https?://[^\s()"<>]+)\)')
#: ``**`` is a delimiter only where it cannot be arithmetic or an identifier:
#: never next to an ASCII letter/digit/``*`` outside the span.  Korean
#: particles directly after a closing ``**`` ("**갈비탕**을") stay allowed.
#: ``__`` is never a delimiter: ``__init__`` and snake_case are content.
_BOLD = re.compile(r'(?<![A-Za-z0-9*])\*\*(?=[^\s*])(.+?)(?<=[^\s*])\*\*(?![A-Za-z0-9*])')
_ITALIC = re.compile(r'(?<![A-Za-z0-9*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![A-Za-z0-9*])')


def _escape(text):
    return html.escape(text, quote=False)


#: Telegram nesting rule (Bot API "Formatting options"): bold and italic may
#: contain links, but no entity may contain ``code``/``pre`` or sit inside one.
#: Code and link spans are therefore cut out first and replaced by
#: placeholders, so emphasis delimiters around them still pair up (#581 live
#: discrepancy: ``**[title](url)**`` and ``**`cmd`**`` used to leak ``**``).
_SPAN_OPEN, _SPAN_CLOSE = '\ue000', '\ue001'
_SPAN_REF = re.compile(_SPAN_OPEN + r'(\d+)' + _SPAN_CLOSE)
_EMPTY_EMPHASIS = re.compile(r'<(b|i)></\1>')


def _leaf(text, spans=(), stack=()):
    """Escape a text leaf and put back its code/link spans.

    ``stack`` is the emphasis open around this leaf.  A code span closes it
    and reopens it afterwards, because Telegram rejects emphasis containing
    code.  An unmatched marker is left as written: a literal ``**`` is
    better than silently changing what the answer says.
    """
    out, pos = [], 0
    for match in _SPAN_REF.finditer(text):
        out.append(_escape(text[pos:match.start()]))
        kind, value = spans[int(match.group(1))]
        if kind == 'code':
            out.append(''.join(f'</{tag}>' for tag in reversed(stack)) + '<code>' + _escape(value) + '</code>'
                       + ''.join(f'<{tag}>' for tag in stack))
        else:
            label, url = value
            # A link may not contain a code entity, so code inside its label
            # is restored as plain text.
            label = _SPAN_REF.sub(lambda ref: spans[int(ref.group(1))][1], label)
            out.append('<a href="' + html.escape(url, quote=True) + '">' + _escape(label) + '</a>')
        pos = match.end()
    out.append(_escape(text[pos:]))
    return ''.join(out)


def _italic(text, spans, stack):
    out, pos = [], 0
    for match in _ITALIC.finditer(text):
        out.append(_leaf(text[pos:match.start()], spans, stack))
        if 'i' in stack:
            out.append(_leaf(match.group(1), spans, stack))
        else:
            out.append('<i>' + _leaf(match.group(1), spans, stack + ('i',)) + '</i>')
        pos = match.end()
    out.append(_leaf(text[pos:], spans, stack))
    return ''.join(out)


def _bold(text, spans, stack):
    out, pos = [], 0
    for match in _BOLD.finditer(text):
        out.append(_italic(text[pos:match.start()], spans, stack))
        # Telegram entities of one type are not nested: inside an already
        # bold span (a heading) the delimiters are consumed without a tag.
        if 'b' in stack:
            out.append(_italic(match.group(1), spans, stack))
        else:
            out.append('<b>' + _italic(match.group(1), spans, stack + ('b',)) + '</b>')
        pos = match.end()
    out.append(_italic(text[pos:], spans, stack))
    return ''.join(out)


def _spans(text, in_bold=False):
    """Inline code, links and emphasis for one line, as valid Telegram HTML."""
    spans = []

    def cut(kind):
        def replace(match):
            if kind == 'link' and _SPAN_REF.search(match.group(2)):
                return match.group(0)  # code inside a URL: not a link
            spans.append((kind, match.group(1) if kind == 'code' else (match.group(1), match.group(2))))
            return f'{_SPAN_OPEN}{len(spans) - 1}{_SPAN_CLOSE}'
        return replace

    # Strip the placeholder characters from the source so a model can never
    # forge a span reference; they are private-use code points with no text.
    text = text.replace(_SPAN_OPEN, '').replace(_SPAN_CLOSE, '')
    text = _CODE.sub(cut('code'), text)
    text = _LINK.sub(cut('link'), text)
    return _bold(text, spans, ('b',) if in_bold else ())


#: #848: a Markdown table row and its header/body separator (``|---|:--:|---:|``).
#: Telegram has no tables; each data row becomes one line of cells joined
#: with ``TABLE_CELL_JOIN`` and the header row is kept as one bold line.
_TABLE_ROW = re.compile(r'^[ \t]*\|.*\|[ \t]*$')
_TABLE_SEPARATOR = re.compile(r'^[ \t]*\|(?:[ \t]*:?-+:?[ \t]*\|)+[ \t]*$')
#: The tokens that matter in a row: a run of backslashes, or a pipe.  Only an
#: odd run right before a pipe escapes it (``\|`` is content, ``\\|`` is a
#: cell ending in a backslash then a delimiter); a fixed-width lookbehind
#: cannot count the run (#852).  Each run is matched once, so a long run
#: (a pathological model response) scans in linear time (#872 review P2).
_TABLE_TOKEN = re.compile(r'\\+|\|')
TABLE_CELL_JOIN = ' · '


def _table_cells(line):
    """The cells of one row: the text between unescaped pipes, an escaped pipe unescaped."""
    line = line.strip()
    cells, start, run_len, run_end = [], 0, 0, -1
    for match in _TABLE_TOKEN.finditer(line):
        if match.group()[0] == '\\':
            run_len, run_end = len(match.group()), match.end()
            continue
        if run_end == match.start() and run_len % 2:
            continue  # an odd run of backslashes: the pipe is cell content
        cells.append(line[start:match.start()])
        start = match.end()
    cells.append(line[start:])
    return [cell.strip().replace('\\|', '|') for cell in cells][1:-1]


def _table_lines(rows):
    """One line per row: the header in bold, then each data row's cells joined."""
    rendered = []
    header = _table_cells(rows[0])
    if any(header):
        rendered.append('<b>' + _spans(TABLE_CELL_JOIN.join(cell for cell in header if cell), in_bold=True) + '</b>')
    for row in rows[2:]:
        cells = [cell for cell in _table_cells(row) if cell]
        if cells:
            rendered.append(_spans(TABLE_CELL_JOIN.join(cells)))
    return rendered


def _lines(text):
    rendered = []
    lines = text.split('\n')
    index = 0
    while index < len(lines):
        line = lines[index]
        if _TABLE_ROW.match(line) and index + 1 < len(lines) and _TABLE_SEPARATOR.match(lines[index + 1]):
            end = index + 2
            while end < len(lines) and _TABLE_ROW.match(lines[end]):
                end += 1
            rendered.extend(_table_lines(lines[index:end]))
            index = end
            continue
        index += 1
        heading = _HEADING.match(line)
        if heading:
            rendered.append('<b>' + _spans(heading.group(1), in_bold=True) + '</b>')
            continue
        bullet = _BULLET.match(line)
        if bullet:
            line = bullet.group(1) + '• ' + bullet.group(2)
        rendered.append(_spans(line))
    return '\n'.join(rendered)


def render_telegram_html(text):
    """Render reply text for Telegram ``parse_mode='HTML'``.

    Handles the Markdown a model commonly emits - ``**bold**``, ``*italic*``, inline code,
    fenced code, headings, bullets, http(s) links and tables (one line per
    row, #848).  Every text leaf is
    HTML-escaped and every tag is emitted as a balanced, properly nested
    pair, so the result is always valid Telegram HTML: a send rejected for
    bad entities cannot be told apart from a lost response and would leave
    delivery ``unknown``, so validity is a correctness property here, not a
    cosmetic one.
    """
    if isinstance(text, Text):
        return Text(tuple((render_telegram_html(part), fixed) for part, fixed in text.parts))
    text = str(text or '')
    out, pos = [], 0
    for match in _FENCE.finditer(text):
        out.append(_lines(text[pos:match.start()]))
        out.append('<pre>' + _escape(match.group(1).rstrip('\n')) + '</pre>')
        pos = match.end()
    out.append(_lines(text[pos:]))
    rendered = ''.join(out)
    # Closing emphasis around a code span can leave empty pairs; drop them.
    while True:
        cleaned = _EMPTY_EMPHASIS.sub('', rendered)
        if cleaned == rendered:
            return rendered
        rendered = cleaned


# --- Telegram addressing ----------------------------------------------------------

class TelegramTurnAddressing:
    """Which Telegram messages belong to one Work - transport addressing only.

    ``source_message_id`` is the owner's message (reaction target and reply
    anchor); ``reply_message_id`` is the durable reply carrying controls, so
    a control tap is honoured only from that exact message.  ``reply_to_message_id``
    is the message the owner's own message replied to (Telegram reply-to, #172),
    so the owner's answer binds to what that message showed.  This is not a
    conversation store: no text, no outcome and no Evidence is kept here;
    Work state stays in ``jobs``.
    """

    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS telegram_turns(job_id TEXT PRIMARY KEY, chat_id INTEGER NOT NULL, '
                       'source_message_id INTEGER, reply_message_id INTEGER, created REAL NOT NULL, '
                       'reply_to_message_id INTEGER)')
        store.add_missing_columns('telegram_turns', (('reply_to_message_id', 'INTEGER'),))

    def record_source(self, job_id, chat_id, message_id, db=None, reply_to=None):
        if not isinstance(message_id, int) or not isinstance(chat_id, int):
            return
        reply_to = reply_to if isinstance(reply_to, int) and not isinstance(reply_to, bool) else None
        statement = ('INSERT INTO telegram_turns(job_id,chat_id,source_message_id,created,reply_to_message_id) '
                     'VALUES (?,?,?,?,?) ON CONFLICT(job_id) DO NOTHING')
        if db is not None:
            db.execute(statement, (job_id, chat_id, message_id, time.time(), reply_to))
            return
        with self.store.db() as conn:
            conn.execute(statement, (job_id, chat_id, message_id, time.time(), reply_to))

    def reply_to(self, job_id):
        """The message the owner's message for this Work replied to, or None (#172)."""
        row = self.get(job_id)
        return row.get('reply_to_message_id') if row else None

    def record_reply(self, job_id, chat_id, message_id, db=None):
        if not isinstance(message_id, int):
            return
        statement = ('INSERT INTO telegram_turns(job_id,chat_id,reply_message_id,created) VALUES (?,?,?,?) '
                     'ON CONFLICT(job_id) DO UPDATE SET reply_message_id=excluded.reply_message_id')
        values = (job_id, chat_id, message_id, time.time())
        if db is not None:
            db.execute(statement, values)
            return
        with self.store.db() as conn:
            conn.execute(statement, values)

    def get(self, job_id):
        with self.store.db() as db:
            row = db.execute('SELECT * FROM telegram_turns WHERE job_id=?', (job_id,)).fetchone()
        return dict(row) if row else None

    def source(self, job_id):
        row = self.get(job_id)
        return row['source_message_id'] if row else None
