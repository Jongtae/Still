"""#717/#744: owner-owned non-payment authority for self-set and marked Works.

Uses the existing Settings drafts, exact step tokens and SQLite Work events.
No provider/tool name decides reversibility. A permission receipt is not proof
of success: the transport observer writes the after-notice separately.
"""
import hashlib
import json
import re
import time

from .agent_runtime import ToolError, base_label, not_run
from .messages import catalog, msg
from .refusal_resolutions import mark_refusal

KEY = 'write_allowances'
ACTION = 'self_set_write'


def connections(service):
    from . import api_requests, trust_record, owner_mcp
    rows = {}
    for key, hand in trust_record.hands(service.store).items():
        if hand['state'] == 'active' and hand.get('engine'):
            rows['connector:' + key] = {'label': hand['name'], 'connection_revision': json.dumps([hand['revision'],hand['epoch'],
                owner_mcp.server_revision(service.store,hand['engine'],hand['identity']) if hand['kind']=='owner-mcp' else ''])}
    for engine in owner_mcp.ENGINES:
        for name in owner_mcp.confirmed(service.store, engine):
            key = f'connector:{engine}|owner-mcp|{name}'
            rows.setdefault(key, {'label': name, 'connection_revision': json.dumps(['','',owner_mcp.server_revision(service.store,engine,name)])})
    for name, slot in {**service.connection_slots({}), **api_requests.slots(service.store)}.items():
        revision = str(slot.get('revision', ''))
        # Separate write grants carry authority too; preserve legacy identities when absent.
        if slot.get('write_grant_revisions'):
            revision = json.dumps([revision, slot['write_grant_revisions']], sort_keys=True)
        rows['slot:' + name] = {'label': name, 'connection_revision': revision}
    for key, peer in service.a2a_peers.rows().items():
        if not peer.get('removed') and not peer.get('blocked'):
            rows['peer:' + key] = {'label': peer.get('card', {}).get('name', key),
                                  'connection_revision': peer['revision']}
    return rows


def allowance(service, connection, *, db=None):
    row = service.store.config(KEY, {}, db=db).get(connection, {})
    return {'enabled': row.get('enabled') is True, 'revision': row.get('revision', 0),
            'connection_revision': row.get('connection_revision'),
            'authorized_by': row.get('authorized_by'), 'authorized_at': row.get('authorized_at')}


def settings(service):
    rows=[]
    for key,row in connections(service).items():
        mode=allowance(service,key)
        rows.append({'connection':key,**mode,**row,
                     'enabled':mode['enabled'] and mode['connection_revision']==row['connection_revision'],
                     'reason':msg('write_allowances.invalidated') if mode['enabled'] and mode['connection_revision']!=row['connection_revision'] else ''})
    return {'label': msg('write_allowances.label'), 'note': msg('write_allowances.risk'),
            'enable': msg('write_allowances.enable'), 'disable': msg('write_allowances.disable'),
            'confirm': msg('write_allowances.confirm'),
            'connections': rows}


def set_allowance(service, connection, enabled, revision, owner, *, connection_revision=None):
    if not isinstance(connection,str) or type(enabled) is not bool or type(revision) is not int:
        raise ValueError(msg('write_allowances.changed'))
    current = connections(service).get(connection)
    if enabled and (current is None or connection_revision is not None and current['connection_revision'] != connection_revision):
        raise ValueError(msg('write_allowances.changed'))
    with service.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        rows = service.store.config(KEY, {}, db=db)
        old = allowance(service, connection, db=db)
        if enabled and old['revision'] != revision:
            raise ValueError(msg('write_allowances.changed'))
        record = {'enabled': enabled, 'revision': old['revision'] + 1, **(current or {'connection_revision': old['connection_revision']}),
                  'authorized_by': owner, 'authorized_at': time.time()}
        rows[connection] = record
        service.store.put(KEY, rows, db=db)
        history = service.store.config(KEY + '_history', [], db=db)
        service.store.put(KEY + '_history', history + [{'connection': connection, **record}], db=db)


def scoped_binding(binding):
    return {**binding, 'action': ACTION, 'source_action': binding['action'],
            'state_digest': hashlib.sha256(json.dumps([binding['action'],binding['state_digest']]).encode()).hexdigest()}


def submit_state(service, job, binding):
    """``step_state`` of the held submit ``binding`` names."""
    return step_state(service, job, service._browser_step_keys(scoped_binding(binding))['digest'])


def pending_submit(service, job, binding, *, issued=False):
    """Until when this held submit's approval can be answered or spent (``issued``: only spent), else 0."""
    if service.work_stopped(job['id']):
        return 0
    state, until = submit_state(service, job, binding)
    return until if state in (('approved',) if issued else ('waiting', 'approved')) else 0


def step_state(service, job, digest):
    """``(state, time)``: what is known of one step or held submit of this Work; the one read every rule uses (#2206).

    ``made`` (it went out), ``unknown`` (it may have), ``approved`` or ``waiting`` (until the time), ``declined`` (at the
    time), ``ended`` (held, not sent, and no answer stands), or None.  A step that set off a held submit names it in its
    receipt and is what that submit is, told apart as ``sent`` and ``held`` for ``made`` and ``waiting``.
    """
    with service.store.db() as db:
        rows = [(row['status'], json.loads(row['detail']), row['created']) for row in db.execute(
            "SELECT status,detail,created FROM tool_events WHERE job_id=? AND tool=? AND json_extract(detail,'$.digest')=? "
            "AND status NOT IN ('not_run','rejected') ORDER BY id", (job['id'], ACTION, digest))]
    known = {status for status, _detail, _at in rows}
    submit = next((detail.get('submit') for status, detail, _at in reversed(rows) if status == 'held'), None)
    if 'observed' in known:
        return 'made', None
    if known - {'held', 'declined'} or 'held' in known and not submit:
        return 'unknown', None
    if submit and submit != digest:
        state, at = step_state(service, job, submit)
        return {'made': 'sent', 'waiting': 'held'}.get(state, state), at
    standing = service.browser_signin.standing_request(job, digest)
    if standing:
        return standing
    declined_at = max((at for status, _detail, at in rows if status == 'declined'), default=None)
    return ('declined', declined_at) if declined_at else ('ended', None) if known else (None, None)


def submits_asked(service, job):
    """Whether the owner was asked about a held submit of this Work: its page then hands every submit to the gate."""
    with service.store.db() as db:
        return db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool=? AND status='held' LIMIT 1",
                          (job['id'], ACTION)).fetchone() is not None


def _hold_submit(service, job, digest, press):
    """Record a submit once, before the owner is asked about it, and in the receipt of the step (ticket ``press``) that set it off."""
    with service.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) SELECT ?,?,'held',?,? WHERE NOT EXISTS ("
                   "SELECT 1 FROM tool_events WHERE job_id=? AND tool=? AND status='held' AND json_extract(detail,'$.digest')=?)",
                   (job['id'], ACTION, json.dumps({'digest': digest, 'submit': digest}), time.time(), job['id'], ACTION, digest))
        if press:
            db.execute("UPDATE tool_events SET status='held',detail=json_set(detail,'$.submit',?) WHERE id=? AND job_id=? "
                       "AND tool=? AND status IN ('dispatching','observed')", (digest, press['event'], job['id'], ACTION))


def declined(service, job_id, items):
    """Record the owner's no to each of these requested changes (#2206, #2293)."""
    with service.store.db() as db:
        for item in items:
            if item.get('action') == ACTION:
                db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                           (job_id, ACTION, 'declined', json.dumps({'digest': item['digest']}), time.time()))


def was_declined(service, job, digest):
    """Whether the owner ever said no to this step in this Work, also while a newer request for it waits (#2293)."""
    with service.store.db() as db:
        return db.execute("SELECT 1 FROM tool_events WHERE job_id=? AND tool=? AND status='declined' "
                          "AND json_extract(detail,'$.digest')=? LIMIT 1", (job['id'], ACTION, digest)).fetchone() is not None


def declined_step(service, job, binding):
    """``was_declined`` of the step ``binding`` names."""
    return was_declined(service, job, service._browser_step_keys(scoped_binding(binding))['digest'])


def _asked_for_since(service, job, since, operation, target, names, values):
    """Whether what the owner typed after their no asks for this very step.  It allows a new request, never the step."""
    store, whole = service.store, json.dumps(values, ensure_ascii=False)
    said = [row['message'] for row in store.newer_owner_messages(job['id'], at=since, relayed=False)
            if (store.job(row['id']) or {}).get('created', 0) > since]
    if not said or len(whole) > PRESS_REQUESTED_VALUES_LIMIT:
        return False
    try:
        from .browser_session import page_reference
        from .conversation_handoff import JUDGMENT_YES
        return service.decision_judge.press_requested(
            '\n'.join(said), operation, tuple(names), job['id'], page=service._redact_known_secrets(page_reference(target)),
            values=service._redact_known_secrets(whole)).outcome == JUDGMENT_YES
    except Exception:
        return False


#: #2206: what a step made again is told, by ``step_state``: ``(message, code)``.
REPEATED = {'made': ('replayed', 'effect_replayed'), 'sent': ('replayed', 'effect_replayed'),
            'unknown': ('unknown', 'effect_replayed'), 'declined': ('declined', 'owner_declined'),
            'held': ('submit_held', 'approval_required')}


def recheck(service, job, ticket, *, db=None):
    """Final dispatch check, like the payment ticket recheck; never creates authority."""
    if not ticket:
        return
    if db is None:
        try:
            with service.store.db() as db:
                # #1849: the cap is judged in the dispatch's own write transaction, after every recorded ledger read.
                db.execute('BEGIN IMMEDIATE')
                return recheck(service, job, ticket, db=db)
        except ToolError:
            release(service, job, ticket)
            raise
        finally:
            flush = getattr(getattr(service, 'payment_authority', None), 'flush_cap_trips', None)
            if callable(flush):
                flush()
    row = db.execute('SELECT status,detail FROM tool_events WHERE id=? AND job_id=? AND tool=?',
                     (ticket['event'], job['id'], ACTION)).fetchone()
    current = bool(row and row['status'] == 'dispatching' and json.loads(row['detail']).get('digest') == ticket['digest'])
    if ticket['allowance']:
        known = connections(service)
        for key, revision in ticket['allowances'].items():
            mode = allowance(service, key, db=db)
            current = current and mode['enabled'] and mode['revision'] == revision and key in known and (
                mode['connection_revision'] == known[key]['connection_revision'] == ticket.get('connection_revisions', {}).get(key))
    if current and ticket.get('authorized_by') == 'owner-request':
        # #1158: the owner's request stood as the approval; a correction since then voids it.
        current = db.execute('SELECT count(*) FROM work_steers WHERE job_id=?', (job['id'],)).fetchone()[0] == ticket.get('owner_steers')
    if not current or service.work_stopped(job['id']):
        raise not_run(ToolError(msg('write_allowances.changed'), 'allowance_changed'))
    cap_recheck(service, job, ticket, db)


def _effect_replayed(db, work_id, digest):
    # Only a pre-dispatch release, a definitive refusal or a held submit proves no effect happened.
    # All other outcomes (including unknown and dispatching) block replay.
    return any(json.loads(row['detail']).get('digest') == digest for row in db.execute(
        "SELECT detail FROM tool_events WHERE job_id=? AND tool=? AND status NOT IN ('not_run','rejected','held','declined')",
        (work_id, ACTION)))


#: #932: URLs listed per source group in an approval label; the rest are counted.
SOURCE_URLS_SHOWN = 3
SOURCE_GROUPS_SHOWN = 5
_SOURCE_UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', re.IGNORECASE)


def marked_lines(sources, values, label):
    """The readable lines a marked Work's approval label adds (#932, #744).

    Group by readable source kind, even when the same kind entered through several
    recalled Works. The Work's information-use record keeps the full detail.
    Parameters already shown verbatim in ``label`` are not repeated.
    """
    groups = {}
    for source in sources:
        source = source if isinstance(source, dict) else {}
        key = 'write_allowances.source.' + base_label(source.get('category'))
        kind = msg(key if key in catalog() else 'write_allowances.source.outside-content')
        urls = groups.setdefault(kind, {})
        url = source.get('url')
        if isinstance(url, str) and url and url.isprintable():
            urls[_SOURCE_UUID.sub('…', url)] = None
    lines = [msg('write_allowances.sources', count=len(groups))]
    for kind, urls in list(groups.items())[:SOURCE_GROUPS_SHOWN]:
        lines.append(f'- {kind}')
        lines += [f'  {url}' for url in list(urls)[:SOURCE_URLS_SHOWN]]
        if len(urls) > SOURCE_URLS_SHOWN:
            lines.append('  ' + msg('write_allowances.sources_more', count=len(urls) - SOURCE_URLS_SHOWN))
    if len(groups) > SOURCE_GROUPS_SHOWN:
        lines.append(msg('write_allowances.sources_more', count=len(groups) - SOURCE_GROUPS_SHOWN))
    lines += [line for line in value_lines(values).splitlines() if line.partition(': ')[2] not in label]
    return '\n'.join(lines)


def value_lines(values):
    """``values`` as ``name: value`` lines an owner can read (#945).

    A one-line string is shown as is. Any other value or name stays exact JSON, including an
    empty string or one with a line break, control character or edge space, so no value can
    pass as another line and an empty value is still shown.
    """
    lines = []
    for name in sorted(values or {}):
        value = values[name]
        lines.append(f'{_plain_or_json(name)}: {_plain_or_json(value)}')
    return '\n'.join(lines)


def _plain_or_json(value):
    """A non-empty one-line string without edge spaces as is; anything else as exact JSON."""
    if isinstance(value, str) and value and value == value.strip() and value.isprintable():
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def cap_account(connection, target, browser_press):
    """#1849 (D11): the account a state change goes through, as a delegation's loss caps name it, or None (unknown).

    One connection names it (a secret set without its ``slot:`` prefix); several leave it unknown.  A browser press
    goes through its page's site origin.
    """
    if browser_press:
        from .browser_session import site_origin
        return site_origin(target)
    keys = list(connection) if isinstance(connection, (list, tuple)) else [connection] if connection else []
    return str(keys[0]).removeprefix('slot:') if len(keys) == 1 else None


def cap_accounts(connection, target, browser_press, operation='', values=None, form_method=''):
    """#1849: every account a state change goes through (``cap_account``), the first its own.

    A browser press goes through its page's site origin and, when the pressed or typed-in element is in a form (or
    the step is a held form submit), through that form's action origin (``values['action']``): a form on one site can
    post to another, and the press is held when either account is.  A GET form submit is a navigation (coordinator
    decision 2026-12-13, as a link follow or an open): its action origin is read, not changed, and is not added.
    """
    accounts = [cap_account(connection, target, browser_press)]
    method = str((values or {}).get('method') or form_method or '').lower() if isinstance(values, dict) else ''
    if browser_press and isinstance(values, dict) and values.get('action') and method != 'get':
        from .browser_session import site_origin
        action = site_origin(values.get('action'))
        if action and action not in accounts:
            accounts.append(action)
    return accounts


def _judge_press(service, job, operation, target, names, form_method):
    """The press-effect judgment of one browser press (#1063), or None when it gives no answer."""
    from urllib.parse import urlsplit
    try:
        page = urlsplit(target)
        return service.decision_judge.connector_effect(f'{operation} @ {page.scheme}://{page.netloc}', sorted(names), '',
                                                       job['id'], target=tuple(names), form_method=form_method)
    except Exception:
        return None


def cap_recheck(service, job, ticket, db):
    """#1849: the dispatch-time loss-cap check of a write ticket, in the dispatch's own transaction.

    A ticket the owner's exact per-action approval authorized passes (the owner's own act), as does the owner's own
    typed Work; any other is refused when a cap on its account refuses now (a ledger read since the ticket was issued
    may have reached it).
    """
    authority = getattr(service, 'payment_authority', None)
    if authority is None or ticket.get('authorized_by') == 'owner-step':
        return
    accounts = (ticket.get('accounts') or [ticket.get('account')] if 'account' in ticket
                else [cap_account(ticket.get('connection'), None, False)])
    code = None
    for account in accounts:  # every account the change goes through (a submit's page and action origins)
        found = authority.account_caps_refusal(job, account, db)  # every account is judged, so each reached cap latches
        code = code or found
    if code:
        raise mark_refusal(not_run(ToolError(authority.refusal_text(code), 'payment_autonomy_changed')), code)


#: #1849 review: the browser steps that press, type or submit on a page; each goes through its page's site origin.
BROWSER_PRESSES = ('browser_click', 'browser_type', 'browser_submit')


#: #1158: the largest proposed write state (as JSON) the owner-request judgment reads whole.
PRESS_REQUESTED_VALUES_LIMIT = 2000

#: #1862 review: the earlier owner turns (newest first, whole turns) the owner-request judgment reads.
OWNER_HISTORY_CHARS = 4000


def authorize(service, job, binding, connection, operation, target, names=(), *, effect=None, description=None, request=True, values=None,
              note='', require_note=False, link=False, form_method='', href='', caps_only=False, declared=None, press=None, ask_only=False):
    """``declared`` (#2110): what the step said a press does (``read`` or ``navigate``).  It decides nothing here;
    a press no judgment classified keeps it on its approval request, so an answer that did not need the step
    can withdraw the request.
    ``caps_only`` (#1849 review): the worker held this submit because a standing delegation has a cap for the Work (not a
    self-set run); only the caps are judged, and with none holding on its origins it goes ahead as before (None).
    ``link`` (#971): the browser session's own snapshot found the press target a plain
    link (``browser_session.link_address``) under no payment/commit/submit floor, and the
    step declares reading or navigating.  Where presses are narrowed the answer is then
    ``FOLLOW_LINK``: the session opens that address like ``browser_open``, unjudged.
    ``href`` (#1849): the same snapshot's plain-link address of the target, whatever the step declares.  At a
    reached cap on the page's site every link press (``link`` or ``href``) is followed, never pressed: following
    a link is a GET navigation and no page handler runs, and a navigation is a read that no cap holds.
    ``form_method`` (#1192): the method of the press's form from the same snapshot, given to the
    press-effect judgment as evidence; it decides nothing on its own.
    ``press`` (#2206): the write ticket of the step that set off a held submit.  ``ask_only``: that step was made again
    while its submit is still held, so the owner is asked if no request stands; it always raises, never a ticket."""
    scoped = scoped_binding(binding)
    digest = service._browser_step_keys(scoped)['digest']
    submit = operation == 'browser_submit'
    # #2206: a submit the owner was asked about, and any change they said no to (#2293), stays irreversible, whatever
    # is judged or lifted since: only an approval of exactly it makes it.
    asked = submit and step_state(service, job, digest)[0] is not None or was_declined(service, job, digest)
    if asked:
        effect, caps_only = 'irreversible', False
    barrier = service.__dict__.get('_native_intake_barriers', {}).get(job['id'])
    awaiting = barrier is not None and barrier.pending()
    browser_press = connection is None and operation in ('browser_click', 'browser_type')
    # #1849 review: a held form submit (``browser_submit``) goes through its page's site origin too; at a cap it is
    # always a change (no read judgment exempts it).
    cap_press = connection is None and operation in BROWSER_PRESSES
    # #1849 (D11): a standing delegation's reached (or unmeasurable) loss cap pauses every state change sent through
    # its account, whatever Work sends it (the owner's own typed Work excepted).  The account is the connection (one
    # names it; several leave it unknown) or, for a browser press, the page's site origin; a form submit goes through
    # its form's action origin as well, and is held when either is.  An account Still cannot name is taken in by
    # every capped delegation (fail closed).  Checked before any early return below.  An action the owner approves
    # exactly, through the per-action approval path, is the owner's own act and passes the cap: an attended Work asks
    # for that approval instead of sending; every unattended run is refused (one that may wait for the owner too).
    accounts = cap_accounts(connection, target, cap_press, operation, values, form_method)
    account, cap_code, prejudged = accounts[0], None, False
    authority = getattr(service, 'payment_authority', None)
    if (connection or cap_press) and authority is not None and not service.owner_typed_work(job):
        with service.store.db() as db:
            held = [item for item in accounts if authority.account_caps_hold(job, item, db)]
        holding = bool(held)
        if holding and browser_press:
            # #1849: every link press is followed (a GET navigation, no page handler runs), never pressed.  Any other
            # press is a change unless judged a read or navigation; an unanswered judgment is a change.
            if (link or href) and operation == 'browser_click' and not asked:
                from .browser_session import FOLLOW_LINK
                return FOLLOW_LINK
            if effect is None:
                effect, prejudged = _judge_press(service, job, operation, target, names, form_method), True
        if holding and not (browser_press and effect in ('read', 'navigate')):
            with service.store.db() as db:
                for item in held:
                    found = authority.account_caps_refusal(job, item, db)  # judge every account: each reached cap latches
                    cap_code = cap_code or found
            authority.flush_cap_trips()
        if cap_code and not service._exact_effect_step_ready(job, scoped_binding(binding)) and not (
                request and not service.unattended_work(job)):
            raise mark_refusal(not_run(ToolError(authority.refusal_text(cap_code), 'payment_autonomy_changed')), cap_code)
    if caps_only and not cap_code:
        return None
    if awaiting and not browser_press:
        barrier.wait()
    sources = service.store.outside_content_sources(job['id'])
    marked = bool(sources)
    if not asked and not cap_code and not marked and not awaiting and (not service.unattended_work(job) or not service.self_set_run(job)):
        return None
    from .browser_session import action_input_safe
    scopes = list(connection) if isinstance(connection, (list, tuple)) else [connection] if connection else []
    known = connections(service) if scopes else {}
    connection_labels = [known.get(key, {}).get('label', key) for key in scopes]
    # Check the original values, not their display rendering: JSON/URL escapes
    # can hide a stored secret from literal redaction. Nothing unsafe may reach
    # a judgment, approval card, ticket or the worker's continuation prompt.
    if not action_input_safe(service.store, {'connection': scopes, 'operation': operation, 'target': target,
            'names': list(names), 'description': description, 'values': values, 'connection_labels': connection_labels}):
        raise not_run(ToolError(msg('write_allowances.unrepresentable'), 'api_approval_unrepresentable'))
    # Browsing to read keeps its zero-question path. Use the existing minimized
    # judgment, never the owner's request/body, to classify a non-floor press.
    # Non-browser writes in owner Works skip this effect classification.
    if not asked and not cap_code and not prejudged and (
            (marked or awaiting) and browser_press or effect is None and service.self_set_run(job)):
        if link and connection is None and operation == 'browser_click':
            # #971: a GET navigation, opened like browser_open; no judgment and no ticket.
            from .browser_session import FOLLOW_LINK
            return FOLLOW_LINK
        try:
            metadata=operation
            if connection is None:
                from urllib.parse import urlsplit
                page=urlsplit(target)
                metadata += ' @ ' + page.scheme + '://' + page.netloc
            # #1063: a press is judged as a press, with its target's role, name and form fields in order.
            effect = service.decision_judge.connector_effect(metadata, sorted(names), '', job['id'],
                                                             **({'target': tuple(names), 'form_method': form_method} if browser_press else {}))
        except Exception:
            effect = None
    if browser_press and effect in ('read', 'navigate'):
        return None
    if awaiting:
        barrier.wait()
        sources = service.store.outside_content_sources(job['id'])
        marked = bool(sources)
        if not asked and not cap_code and not marked and (not service.unattended_work(job) or not service.self_set_run(job)):
            return None
    if effect == 'payment' and (service.unattended_work(job) or not (marked and browser_press)):
        raise not_run(ToolError(msg('write_allowances.payment'), 'unattended_run'))
    # A known state change cannot be downgraded to read by a classifier.
    # #1065 (owner decision 2026-11-21): in a Work the owner's own typed message started, the
    # owner's request covers a reversible press even after outside content was read; that
    # content only informs which one. Irreversible and payment presses still ask.
    reversible = effect == 'reversible' and (not marked or browser_press and service.owner_typed_work(job))
    # #1158/#1458/#1861: the owner's words can cover an exact non-payment write,
    # including a browser press left unclassified or a marked reversible connector write.
    write = (browser_press and effect in ('irreversible', None)
             or connection is not None and effect in ('irreversible', 'reversible', None))
    # A connection allowance the owner turned on already covers the write; it needs no judgment.
    modes = {key: allowance(service,key) for key in scopes}
    allowed = not cap_code and bool(scopes) and all(key in known and modes[key]['enabled'] and
        modes[key]['connection_revision'] == known[key]['connection_revision'] for key in scopes)
    requested, steers = False, []
    # #1159 review: the judgment sees the whole state or does not run; a cut value could hide the
    # recipient or record, so a state larger than the bound falls back to the owner's explicit approval.
    whole = json.dumps(values, ensure_ascii=False) if values is not None else ''
    if (write and not asked and not cap_code and not reversible and not allowed and len(whole) <= PRESS_REQUESTED_VALUES_LIMIT
            and not service.unattended_work(job) and service.owner_typed_work(job)):
        try:
            from .browser_session import page_reference
            from .conversation_handoff import JUDGMENT_YES
            destination = page_reference(target) if browser_press else ', '.join(connection_labels)
            if connection is not None and str(target).lower().startswith(('https://', 'http://')):
                destination += f' / {operation} {page_reference(target)}'
            # #1159 review: the owner's corrections while the Work runs are part of what they asked;
            # the ticket keeps their count so a newer correction voids it before dispatch.
            steers = service.store.work_steer_texts(job['id'])
            words = (service.store.job(job['id']) or job).get('message') or ''
            earlier = service.store.owner_fact_words(job['id'])
            if earlier and earlier[0] == words:
                earlier = earlier[1:]
            # #1862 review: earlier turns are kept whole, newest first, within an explicit budget; the
            # current request and corrections are never cut (the judgment widens its bound for them).
            kept, budget = [], OWNER_HISTORY_CHARS
            for text in earlier:
                if len(text) > budget:
                    break
                kept.append(text)
                budget -= len(text)
            earlier = kept
            if earlier:
                words = ('Earlier messages typed by the owner (oldest first):\n' + '\n'.join(reversed(earlier))
                         + '\n\nThe owner started this Work by saying:\n' + words)
            if steers:
                words += '\n\nLater, while this Work ran, the owner said (oldest first; the latest wins):\n' + \
                    '\n'.join(f'- {text}' for text in steers)
            requested = service.decision_judge.press_requested(
                words, operation, tuple(names), job['id'],
                page=service._redact_known_secrets(destination),
                values=service._redact_known_secrets(whole)).outcome == JUDGMENT_YES
        except Exception:
            requested = False
    # #1849: at a reached cap only the owner's exact per-action approval covers the action (no allowance, request
    # judgment or reversibility does); the owner is shown why they are asked.
    covered = (reversible or requested) and not cap_code
    owner_steers = len(steers) if requested and not cap_code else None
    # #2125: a press or typing step's own preview already carries its address and target; a held submit's does not.
    shown = f'{target}\n{description}' if operation == 'browser_submit' else description
    label = service._redact_known_secrets(shown if cap_press and description else
                                          f'{connection or "browser"} / {operation} / {target}' +
                                          ('\n' + description if description else ''))
    if note:
        # #953: the AI's plain words first; the exact request below them is what is approved.
        from .code_run import APPROVAL_EXACT_LABEL
        label = f'{service._redact_known_secrets(note)}\n\n{APPROVAL_EXACT_LABEL} {label}'
    if marked:
        label += '\n' + service._redact_known_secrets(marked_lines(sources, values, label))
    if cap_code:
        label += '\n\n' + authority.refusal_text(cap_code)
    ready = service._exact_effect_step_ready(job, scoped)
    if submit and request and not ask_only and not covered and not ready:
        _hold_submit(service, job, digest, press)
    state, at = step_state(service, job, digest)
    if state in REPEATED and not (
            state == 'declined' and _asked_for_since(service, job, at, operation, target, names, values)):
        told, code = REPEATED[state]
        raise not_run(ToolError(msg('write_allowances.' + ('step_made' if state == 'made' and browser_press else told)), code))
    approval = service.browser_signin._step_approval(job, scoped) if not covered and not allowed else None
    if ask_only or not covered and not allowed and not ready:
        asks = not service.unattended_work(job) or service.self_set_write_wait(job)
        if require_note and not note and asks:
            # #953 (owner choice 2026-11-17): no approval request without the AI's plain words.
            from .browser_session import STEP_WORDS_REQUIRED
            from .code_run import APPROVAL_NOTE_REQUIRED
            raise not_run(ToolError(STEP_WORDS_REQUIRED if browser_press else APPROVAL_NOTE_REQUIRED, 'approval_note_required'))
        looks = declared if effect is None and not cap_code and operation == 'browser_click' else None
        if request and not ready:service._request_browser_step(job, scoped, label, **({'declared_effect': looks} if looks else {}))
        # #2223: the worker's other changes of this kind can be confirmed on the same card, so it asks for them now.
        from .browser_signin import TOGETHER_ACTIONS
        more = request and binding['action'] in TOGETHER_ACTIONS and not service.unattended_work(job)
        raise not_run(ToolError(msg('write_allowances.submit_held' if submit else 'write_allowances.wait_together' if more
                                    else 'write_allowances.wait'), 'approval_required'))
    with service.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        if allowed and any(allowance(service,key,db=db) != mode for key,mode in modes.items()):
            raise not_run(ToolError(msg('write_allowances.changed'), 'allowance_changed'))
        if service.work_stopped(job['id']):
            raise not_run(ToolError(msg('write_allowances.replayed'), 'work_stopped'))
        if _effect_replayed(db, job['id'], digest):
            raise not_run(ToolError(msg('write_allowances.replayed'), 'effect_replayed'))
        if not covered and not allowed and not service._consume_browser_step(job, scoped, db):
            raise not_run(ToolError(msg('write_allowances.wait'), 'approval_required'))
        ticket = {'digest': digest, 'connection': connection, 'operation': operation,
                  'connection_label': service._redact_known_secrets(', '.join(connection_labels)),
                  'target': service._redact_known_secrets(str(target)), 'allowance': allowed,
                  'revision': next(iter(modes.values()))['revision'] if allowed and len(modes)==1 else None,
                  'allowances': {key: value['revision'] for key,value in modes.items()} if allowed else {},
                  'connection_revisions': {key: value['connection_revision'] for key,value in modes.items()} if allowed else {},
                  'authorized_by': ('connection-allowance' if allowed else 'reversible' if covered and reversible
                                    else 'owner-request' if covered and requested else 'owner-step'),
                  'authorized_at': time.time(), 'account': account, 'accounts': accounts,
                  **({'owner_steers': owner_steers} if owner_steers is not None else {})}
        ticket['event'] = db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
            (job['id'], ACTION, 'dispatching', json.dumps(ticket), time.time())).lastrowid
    # The token is host-local and never goes into an event/connector receipt.
    if approval:
        service.__dict__.setdefault('_self_set_unspent', {})[ticket['event']] = approval
    return ticket


def release(service, job, ticket):
    if not ticket:
        return
    approval = service.__dict__.get('_self_set_unspent', {}).pop(ticket['event'], None)
    with service.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        changed = db.execute("UPDATE tool_events SET status='not_run' WHERE id=? AND job_id=? AND tool=? AND status='dispatching'",
                             (ticket['event'], job['id'], ACTION)).rowcount
        if changed and approval:
            from .quickstart_service import BROWSER_REQUESTS_KEY
            rows = service.store.config(BROWSER_REQUESTS_KEY, {}, db=db)
            # #2223: the other requests approved with it may still be there.
            from .browser_signin import step_items, step_row
            if not step_items(rows.get(job['id']), 'requested'):
                token_hash = service.store._exact_memory_token_lookup(approval.get('token'))
                restored = db.execute("UPDATE memory_approvals SET state='issued',result_id=NULL WHERE token_hash=? AND state='consumed' AND expires>?",
                                      (token_hash, time.time())).rowcount
                if restored:
                    rows[job['id']] = step_row([*step_items(rows.get(job['id'])), approval])
                    service.store.put(BROWSER_REQUESTS_KEY, rows, db=db)


def finished(service, job, ticket, *, observed=True, rejected=False):
    if not ticket:
        return
    service.__dict__.get('_self_set_unspent', {}).pop(ticket['event'], None)
    # Use the checked snapshot; a connection's current display name may have
    # changed since authorization and has not passed the decoded-value guard.
    label = service._redact_known_secrets(ticket['connection_label'])
    text = msg('write_allowances.rejected_notice' if rejected else 'write_allowances.notice' if observed else 'write_allowances.unknown_notice', connection=label, operation=ticket['operation'], target=ticket['target'])
    notice_job = service.preparations_service.notice_job(job)
    with service.store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        changed = db.execute("UPDATE tool_events SET status=? WHERE id=? AND job_id=? AND tool=? AND status='dispatching'",
                             ('rejected' if rejected else 'observed' if observed else 'unknown', ticket['event'], job['id'], ACTION)).rowcount
        if changed and ticket['allowance']:
            service.record_conversation_notice(text, job=notice_job, db=db)
    if changed and ticket['allowance']:
        service._deliver_authority_notice(service.surface_claiming(notice_job), text)
