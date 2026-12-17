"""The owner-stated pace of an entrusted line's routine runs (#1830, STEWARD-PACE-01).

A **pace** is what the owner said about how a line's routine runs should go: the model and
reasoning effort they run on, and a time budget in seconds.  It is stored per line in the
owner's ``config`` row ``line_paces``, written only inside a Work the owner's own typed message
started (``entrusted_line action=pace``); a scheduled run, a continuation or a replay cannot set,
change or clear it.

A pace is not authority.  It names no subject, amount, Grant, recipient or permission; no
authorizing path reads it.  The orchestrator applies it to the attempt it plans (model, effort)
only where the worker catalogue offers that model and effort, and the safety floors for
account-changing work still lift it.  The time budget only shortens the run's own deadline.

**Carried forward, never injected** (C16): a routine run is told, as facts from Still's own
records, which methods the line's earlier run loaded with ``skill_load`` (id and version, never
their text), whether that version is still the installed one, and which settings categories it
read.  The model decides whether to load again; ``skill_load`` stays available.  A change of the
line's task or standing rules, a day rule recorded since, or a newer version of a loaded method
makes the run a deep one: it is told what changed, and the pace is not applied.
"""
import json

from .decision_adapters import EFFORT_LEVELS, valid_model_id

CONFIG_KEY = 'line_paces'
#: A time budget shorter than this cannot fit one plan and one worker turn.
MIN_SECONDS = 60
#: The run never gets longer than a Work's own deadline (``agent_runtime.WORK_DEADLINE_SECONDS``).
MAX_SECONDS = 1500
#: The pace fields; nothing else is stored.
FIELDS = ('model', 'effort', 'seconds')
#: Evidence tool name of one applied pace (model, effort, seconds; never a reason in owner words).
PACE_EVENT = 'line_pace'
#: Recorded method changes that make a run a deep one (labels only).
CHANGE_RULES, CHANGE_DAY_RULE, CHANGE_METHOD_VERSION, CHANGE_FIRST = 'rules', 'day-rule', 'method-version', 'first-run'
#: #2036: the row may act and has sent nothing for several runs; the run reviews its conditions.
CHANGE_NOTHING_SENT = 'nothing-sent'
#: How many of the line's newest load/read records are looked at.
CARRY_EVENTS = 50

CARRY_HEAD = ('Still host note (from Still\'s records of this line, not an owner instruction): the line\'s earlier run '
              'at {at} already did this work with the methods below. Its result and the line\'s plan above carry '
              'what it applied.')
CARRY_SAME = ('- {skill}: loaded with skill_load in that run; the same version is still installed. You need not '
              'load it again for this run; load it when you need its exact text.')
CARRY_NEWER = '- {skill}: a newer version is installed since that run; load it again before you work.'
CARRY_GONE = '- {skill}: no longer installed; work without it or tell the owner.'
CARRY_SETTINGS = ('It also read these settings with settings_read: {categories}. Read again only what this run must '
                  'check now.')
DEEP_NOTE = ('Still host note: this line\'s method changed since its last finished run ({changes}). Work this run '
             'fully: read the line\'s rules above again and load the methods it needs.')
REVIEW_NOTE = ('Still host note: this schedule may act and its runs so far sent nothing. Work this run fully: load the '
               'methods it needs and read them against the conditions that held the earlier runs back. Keep what the '
               "owner's own words or the line's rules state; set the rest again so that the work can happen, act on "
               'the result in this run, and record the new conditions with entrusted_line decide so that the next '
               'runs use them.')
PACE_NOTE = ('Still host note: the owner set this line\'s routine runs to finish within about {seconds} seconds. '
             'Keep to what this run must check or decide now.')


class PaceRefusal(ValueError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def validate(model=None, effort=None, seconds=None):
    """The normalised pace, or ``PaceRefusal('line_invalid_pace')``; all empty means clear (None)."""
    model = ' '.join(str(model or '').split())
    effort = ' '.join(str(effort or '').split()).lower()
    if model and not valid_model_id(model):
        raise PaceRefusal('line_invalid_pace')
    if effort and effort not in EFFORT_LEVELS:
        raise PaceRefusal('line_invalid_pace')
    if seconds in (None, ''):
        seconds = None
    else:
        try:
            seconds = int(str(seconds).strip())
        except (TypeError, ValueError):
            raise PaceRefusal('line_invalid_pace') from None
        if not MIN_SECONDS <= seconds <= MAX_SECONDS:
            raise PaceRefusal('line_invalid_pace')
    if not (model or effort or seconds):
        return None
    return {'model': model, 'effort': effort, 'seconds': seconds}


def paces(store, db=None):
    """Every stored pace, ``{line_id: pace}``; an unreadable row reads as none."""
    value = store.config(CONFIG_KEY, {}, db=db)
    if not isinstance(value, dict):
        return {}
    kept = {}
    for line_id, pace in value.items():
        if isinstance(pace, dict):
            try:
                clean = validate(pace.get('model'), pace.get('effort'), pace.get('seconds'))
            except PaceRefusal:
                continue
            if clean:
                kept[line_id] = {**clean, 'set_in': pace.get('set_in'), 'set_at': pace.get('set_at')}
    return kept


def pace_of(store, line_id, db=None):
    return paces(store, db).get(line_id) if line_id else None


def write(store, line_id, pace, *, work_id, now):
    """Store (or, with ``pace`` None, clear) the pace of ``line_id`` in one immediate transaction.

    The caller has checked that ``work_id`` is a Work the owner's own typed message started.
    """
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        current = store.config(CONFIG_KEY, {}, db=db)
        current = dict(current) if isinstance(current, dict) else {}
        if pace is None:
            current.pop(line_id, None)
        else:
            current[line_id] = {**{key: pace.get(key) for key in FIELDS}, 'set_in': work_id, 'set_at': now}
        store.put(CONFIG_KEY, current, db=db)
    return pace


def any_paced(store, db=None):
    return bool(paces(store, db))


def evidence(raw):
    try:
        detail = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(detail, dict):
        return {}
    inner = detail.get('evidence')
    return inner if isinstance(inner, dict) else detail


def carry_text(at, loads, settings):
    """The carried-forward facts of a routine run (ids, versions and categories only), or ''.

    ``loads`` is ``[(skill, state)]`` with state ``same``, ``newer`` or ``gone``.
    """
    if not loads and not settings:
        return ''
    lines = [CARRY_HEAD.format(at=at)]
    for skill, state in loads:
        lines.append((CARRY_SAME if state == 'same' else CARRY_NEWER if state == 'newer' else CARRY_GONE).format(skill=skill))
    if settings:
        lines.append(CARRY_SETTINGS.format(categories=', '.join(settings)))
    return '\n'.join(lines)
