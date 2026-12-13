"""#1785: a fact a scheduled row or entrusted line was set up with changed since; tell its next run once.

A truth-maintenance justification link (Doyle's JTMS), adapted over records Still already keeps. A Work's
``turn_provenance`` lists the Memory keys its brief carried (``owner_information.profile_keys``). When a
row is created, that list is resolved to the exact Memory rows current then and kept as one
``premise_link`` record (``link_setup``), because ``turn_provenance`` itself keeps only recent Works.

At each run the newest link of the row (or of its line) is compared with Memory now. A premise whose
key now holds another value, or none, may be stale: the run is told once, old -> new, with when Still
learned it. The owner's AI judges whether it matters (C16). The run's own link then records the values
it was told, so the same change is not told again, and an undo before the run (the old value current
again) is simply no change. A fact the owner deleted is never shown.

#1796: the owner's AI may *declare* what a row or decision rests on (``declare``). A declared link holds the
exact Memory rows current when it was declared (an ATMS-style label). In a scope with a declared link only the
declared keys are premises, and the keys the setting-up Work merely carried are ignored; a scope without one
keeps the carried keys. A declared link of a decision the AI later superseded or invalidated no longer counts.

Nothing here cancels, re-plans or edits a row, its schedule, its owner root or its payment state, and
recorded effects are not touched. The only writes are ``premise_link`` tool events (keys and Memory ids,
never values).
"""
import hashlib
import json
import re
import sqlite3

from . import work_status as ws

from . import preparations as prep
from .messages import msg
from .owner_forget import FORGOTTEN

#: The link record: ``{'evidence': {'scope', 'premises': {key: memory id}, 'stale': [keys told]}}``.
EVENT = 'premise_link'
#: The most changes one run is told of, the most characters of each value shown, the most premises kept.
MAX_CHANGES, VALUE_CHARS, MAX_PREMISES = 8, 200, 60
#: Keys that are the AI's own working lessons (``owner_model.LESSONS_PREFIX``), revised by upkeep and
#: given fresh to every run; they are not facts a piece of work was set up on.
LESSON_PREFIX = 'lesson.'
OWNER = 'local-owner'
#: #1796: the declaration that a row or decision rests on no Memory fact.
NONE = 'none'


def _owner_key():
    # The same binding as ``QuickStore._memory_binding`` for the single local owner.
    return hashlib.sha256(OWNER.encode()).hexdigest()


def scope_of(row):
    """The row's line when it has one (a line is one piece of work), else the row itself."""
    return 'line:' + row['line_id'] if row.get('line_id') else 'row:' + row['id']


def _carried_keys(db, work_id):
    """The profile keys the Work's brief carried because its request's search matched them (#1876).

    The newest-first fill that pads a brief to its budget is not about the request, so it is no premise. A
    turn record from before #1876 has no ``profile_matched`` and keeps every carried key.
    """
    found = db.execute('SELECT record FROM turn_provenance WHERE job_id=?', (work_id,)).fetchone()
    try:
        information = (json.loads(found['record']).get('owner_information') or {}) if found else {}
        keys = information['profile_matched'] if 'profile_matched' in information else information.get('profile_keys')
        keys = keys or ()
    except (TypeError, ValueError, AttributeError):
        return []
    return [key for key in keys if isinstance(key, str) and key and ' ' not in key and not key.startswith(LESSON_PREFIX)]


def _current_ids(db, keys):
    """``{key: id of its current Memory row}`` for the keys that hold a value now."""
    if not keys:
        return {}
    return {item['memory_key']: item['id'] for item in db.execute(
        "SELECT memory_key,id FROM memories WHERE owner_key=? AND state='current' "
        "AND memory_key IN (SELECT value FROM json_each(?)) ORDER BY created", (_owner_key(), json.dumps(list(keys))))}


def _write(db, work_id, scope, premises, now, stale=(), **declared):
    db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
               (work_id, EVENT, 'succeeded', json.dumps({'evidence': {
                   'scope': scope, 'premises': premises,
                   **({'stale': list(stale)} if stale else {}), **declared}}), now))


def resolve(db, names):
    """#1796: ``(label, unknown)`` for the premises the owner's AI named.

    ``names`` is Memory keys or Memory row ids separated by commas or spaces, or ``none``. ``label`` is
    ``{key: id of the row current now}``, the exact environment the decision is made under; ``unknown`` the
    names that hold no current value (lesson keys included: they are the AI's own method, not a premise).
    Returns ``(None, [])`` when nothing was declared.
    """
    text = names.strip() if isinstance(names, str) else ''
    if not text:
        return None, []
    if text.lower() == NONE:
        return {}, []
    wanted = list(dict.fromkeys(re.findall(r'[^,\s]+', text)))[:MAX_PREMISES]
    by_id = {item['id']: item['memory_key'] for item in db.execute(
        "SELECT id,memory_key FROM memories WHERE owner_key=? AND state='current' "
        'AND id IN (SELECT value FROM json_each(?))', (_owner_key(), json.dumps(wanted)))}
    keys = {name: by_id.get(name, name) for name in wanted}
    current = _current_ids(db, [key for key in keys.values() if not key.startswith(LESSON_PREFIX)])
    label = {keys[name]: current[keys[name]] for name in wanted if keys[name] in current}
    return label, [name for name in wanted if keys[name] not in current]


def declare(db, scope, work_id, names, now, decision=None):
    """Inside the caller's transaction: record the declared premises of ``scope``; ``(label, unknown)``.

    Nothing is written when nothing was declared. An empty declaration (``none``) is written: the scope then
    rests on no Memory fact, so no carried key is told to it.
    """
    label, unknown = resolve(db, names)
    if label is not None and work_id:
        _write(db, work_id, scope, label, now, declared=True, **({'decision': decision} if decision else {}))
    return label, unknown


def changed_keys(db, label, as_of):
    """#1796: the keys of ``label`` that no longer hold the same value as Still knew it ``as_of``.

    Point in time (bitemporal read): only Memory rows Still had by ``as_of`` count, so a back-test sees no later
    knowledge. A restated equal value is no change. A premise the owner forgot is reported by key only, as in the
    #1785 note (#1797); one whose old row was deleted is never reported. Only keys are returned, never values.
    """
    changed = []
    for key, old_id in (label or {}).items():
        old = db.execute('SELECT content_digest,state FROM memories WHERE id=? AND owner_key=?', (old_id, _owner_key())).fetchone()
        if old is None:
            continue
        if old['state'] == 'forgotten':  # #1797: the premise is named, its value never shown
            changed.append(key)
            continue
        held = db.execute(
            "SELECT m.id,m.content_digest FROM memories m WHERE m.owner_key=? AND m.memory_key=? AND m.created<=? "
            "AND m.state IN ('current','superseded','corrected') AND (m.invalidated_at IS NULL OR m.invalidated_at>?) "
            'AND NOT EXISTS (SELECT 1 FROM memories n WHERE n.owner_key=m.owner_key AND n.supersedes=m.id '
            "AND n.created<=? AND n.state<>'retracted') "
            'ORDER BY m.created DESC,m.id DESC LIMIT 1', (_owner_key(), key, as_of, as_of, as_of)).fetchone()
        if held is None or (held['id'] != old_id and held['content_digest'] != old['content_digest']):
            changed.append(key)
    return changed


def _ended_decisions(db, ids):
    """The decision ids among ``ids`` that no longer stand: superseded or invalidated by the owner's AI
    (``line_decisions.validity``), or rotated out of the line's records."""
    if not ids:
        return set()
    try:
        active = {item[0] for item in db.execute("SELECT id FROM line_decisions WHERE validity='active' "
                                                 'AND id IN (SELECT value FROM json_each(?))', (json.dumps(list(ids)),))}
    except sqlite3.OperationalError:  # no decision table, or one from before #1796
        return set()
    return set(ids) - active


def link_setup(db, row, work_id, now):
    """Inside a new row's transaction: the facts the setting-up Work carried, as exact Memory ids."""
    if not work_id or row.get('origin') == prep.ORIGIN_DREAM:
        return
    premises = dict(list(_current_ids(db, _carried_keys(db, work_id)).items())[:MAX_PREMISES])
    if premises:
        _write(db, work_id, scope_of(row), premises, now)


def _scope_works(db, row, extra=()):
    """The Work ids of the row's scope: its runs and its setting-up Works."""
    if row.get('line_id'):
        # Rows of the line deleted since (#1697) keep their Works and setting-up Works through their lineage.
        ids = [item['id'] for item in db.execute(
            f"SELECT id FROM jobs WHERE {prep.line_works_sql('request_key', include_deleted=True)}",
            (row['line_id'], row['line_id']))]
        setup = [value for item in db.execute(
            'SELECT created_from,accepted_from FROM preparations WHERE line_id=?', (row['line_id'],))
            for value in (item['created_from'], item['accepted_from'])]
        setup += [item[0] for item in db.execute(
            "SELECT json_extract(detail,'$.created_from') FROM tool_events WHERE tool='preparation_lineage' "
            "AND status='deleted' AND json_extract(detail,'$.line_id')=?", (row['line_id'],))]
    else:
        ids = [item['id'] for item in db.execute(
            'SELECT id FROM jobs WHERE request_key LIKE ?', (prep.REQUEST_KEY_PREFIX + row['id'] + ':%',))]
        setup = [row.get('created_from'), row.get('accepted_from')]
    return list(dict.fromkeys([*ids, *(value for value in (*setup, *extra) if value)]))


def _premises(db, works, scope, job_id):
    """``{key: memory id}``: per key, the newest link of the scope, the run ``job_id``'s own link excluded.

    A run's link counts only once that run delivered a result: a run that failed, was cancelled or has not
    ended yet may never have reached the owner's AI, so the next run is told again.
    """
    links = []
    for item in db.execute('SELECT e.job_id,e.detail,j.status,j.request_key FROM tool_events e LEFT JOIN jobs j ON j.id=e.job_id '
                           'WHERE e.tool=? AND (e.job_id IN (SELECT value FROM json_each(?)) '
                           # #1796: a declaration names its scope, whichever Work made it (an owner Work deciding on a line).
                           "OR (json_extract(e.detail,'$.evidence.declared')=1 AND json_extract(e.detail,'$.evidence.scope')=?)) "
                           'ORDER BY e.created,e.id', (EVENT, json.dumps(works), scope)):
        if item['job_id'] == job_id:
            continue
        try:
            evidence = json.loads(item['detail']).get('evidence') or {}
        except (TypeError, ValueError, AttributeError):
            continue
        if evidence.get('scope') != scope or not isinstance(evidence.get('premises'), dict):
            continue
        # #1796: a declaration stands even when its run did not deliver; the decision was recorded.
        if (not evidence.get('declared') and prep.preparation_of(item['request_key'])
                and not ws.has_delivered_result(item['status'])):
            continue
        links.append(evidence)
    ended = _ended_decisions(db, [link['decision'] for link in links if link.get('declared') and link.get('decision')])
    declared = [link for link in links if link.get('declared') and link.get('decision') not in ended]
    keys = {key for link in declared for key in link['premises']} if declared else None
    premises = {}
    for link in links:
        if link.get('declared') and link.get('decision') in ended:
            continue
        for key, memory_id in link['premises'].items():
            if keys is None or key in keys:
                premises[key] = memory_id
    return premises


def stale_premises(store, row, job, *, setup_works=()):
    """``(changes, scope, premises)`` for the run ``job`` of ``row``.

    ``changes`` are the premises whose key now holds another value, or none: ``{'key', 'old_id', 'new_id',
    'old', 'new', 'learned_at'}``, at most ``MAX_CHANGES``. ``premises`` is the run's own link: every
    premise with the told ones moved to their current value. ``setup_works`` adds Works outside the
    request-key lineage (a line's brief edits).
    """
    scope = scope_of(row)
    with store.db() as db:
        works = _scope_works(db, row, setup_works)
        premises = _premises(db, works, scope, job.get('id'))
        if not premises:
            return [], scope, {}
        current = _current_ids(db, premises)
        changes, linked = [], dict(premises)
        for key, old_id in premises.items():
            new_id = current.get(key)
            if new_id == old_id or len(changes) >= MAX_CHANGES:
                continue
            old = db.execute('SELECT content,content_digest,invalidated_at,state FROM memories WHERE id=? AND owner_key=?',
                             (old_id, _owner_key())).fetchone()
            new = db.execute('SELECT content,content_digest,created FROM memories WHERE id=?', (new_id,)).fetchone() if new_id else None
            if old is None:
                # The owner deleted the old fact: it is never shown again, and the run starts from now.
                if new_id:
                    linked[key] = new_id
                else:
                    linked.pop(key)
                continue
            # #1797: forget keeps the row with its content; a value the owner asked to forget is never shown.
            forgotten = old['state'] == FORGOTTEN
            if new is not None and not forgotten and new['content_digest'] == old['content_digest']:
                linked[key] = new_id
                continue
            learned = new['created'] if new is not None else old['invalidated_at']
            changes.append({'key': key, 'old_id': old_id, 'new_id': new_id, 'old': None if forgotten else old['content'],
                            'new': new['content'] if new is not None else None, 'learned_at': learned,
                            **({'forgotten': True} if forgotten else {})})
            if new_id:
                linked[key] = new_id
            else:
                linked.pop(key)
    return changes, scope, (linked if linked != premises else None)


def _clip(text):
    text = ' '.join(str(text).split())
    return text if len(text) <= VALUE_CHARS else text[:VALUE_CHARS - 1] + '…'


def note_text(changes, timezone_name=None, redact=str):
    """The run-input note for ``changes``: a neutral lead, then one line per changed fact."""
    if not changes:
        return ''
    lines = [msg('preparations.premise_changed_lead')]
    for change in changes:
        learned = (prep.local_text(change['learned_at'], timezone_name) if change['learned_at'] is not None
                   else msg('agent_runtime.unknown_label'))
        # Redacted whole, then clipped: a cut would leave a fragment of a secret the redaction no longer matches.
        old = (msg('preparations.premise_value_forgotten') if change.get('forgotten')
               else _clip(redact(change['old'])))
        lines.append(msg('preparations.premise_changed_item', key=change['key'], old=old,
                         new=(_clip(redact(change['new'])) if change['new'] is not None
                              else msg('preparations.premise_no_value')),
                         learned=learned))
    return '\n'.join(lines)


def record_run(store, job_id, scope, premises, changes, now):
    """The run's own link after it was told ``changes``; one per Work (a retried build reuses it)."""
    if premises is None or not job_id:
        return
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        store.require_read_checkpoint_writer(db)
        if db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool=? AND json_extract(detail,'$.evidence.scope')=?",
                      (job_id, EVENT, scope)).fetchone():
            return
        _write(db, job_id, scope, premises, now, stale=[change['key'] for change in changes])
