"""Contextual API secret input over Settings, PhoneInput and the common queue.

Only public connection metadata goes through the AI. This module mediates the
owner's input and readiness; the chosen AI still performs the original request.
"""
import hashlib
import json
import threading
import time

from . import api_requests, phone_input, secret_miniapp, work_mode
from .api_requests import ApiError
from .current_context import redact_known_secrets
from .mcp_setup import remote_url, SECRET_PATTERN, SENSITIVE
from .messages import msg
from .providers import ProviderError


def reviewed_endpoints(text):
    """#1926: the hosts and paths a draft's balance reads name, which its preview shows the owner in full."""
    try:
        data = json.loads(text)
    except ValueError:
        return ()
    if not isinstance(data, dict):
        return ()
    reads = data.get('ledger_reads')
    endpoints = [*(reads if isinstance(reads, list) else ()), data.get('balance_lookup')]
    return tuple(item[key] for item in endpoints if isinstance(item, dict)
                 for key in ('host', 'path') if isinstance(item.get(key), str) and item[key])


def value(store, text):
    """Canonical non-secret draft; unsupported credential shapes stay explicit."""
    if not isinstance(text, str) or len(text) > 4000:
        raise ValueError(msg('api_input.public_json'))
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(msg('api_input.public_json')) from None
    fields = {'name', 'hosts', 'header', 'scheme', 'money', 'note', 'subject_field', 'subject_value', 'probe'}
    public = reviewed_endpoints(text)
    if redact_known_secrets(store, text, public=public) != text or SECRET_PATTERN.search(text) or SENSITIVE.search(text):
        raise ValueError(msg('api_input.public_only'))
    if isinstance(data, dict) and 'fields' in data:
        # #1380: a code-run secret set; #1445 part 3: its format is one model (``draft_formats``).
        from .draft_formats import CodeSetDraft, FormatError, validate
        try:
            draft = validate(CodeSetDraft, data)
        except FormatError as exc:
            raise ValueError(str(exc)) from None
        canonical = json.dumps(draft.model_dump(), sort_keys=True, ensure_ascii=False, separators=(',', ':'))
        if draft.balance_lookup and draft.balance_lookup.exchange and redact_known_secrets(store, canonical, public=public) != canonical:
            raise ValueError(msg('api_input.public_only'))
        return canonical
    if not isinstance(data, dict) or set(data) - {'oauth', 'guide'} != fields:
        raise ValueError(msg('api_input.connection_keys'))
    if not isinstance(data['name'], str) or not api_requests.NAME.fullmatch(data['name']) or len(data['name']) > 40:
        raise ValueError(msg('api_input.connection_name'))
    data['hosts'] = api_requests._normal_hosts(data['hosts'])
    for key in ('header', 'scheme'):
        if not isinstance(data[key], str) or not (key == 'scheme' and not data[key] or api_requests.HEADER.fullmatch(data[key])):
            raise ValueError(msg('api_input.auth_header'))
    if not isinstance(data['money'], bool):
        raise ValueError(msg('api_input.money_flag'))
    if not isinstance(data['note'], str) or len(data['note']) > api_requests.MAX_NOTE_CHARS:
        raise ValueError(msg('api_input.description_limit'))
    if data['subject_field'] is not None or data['subject_value'] is not None:
        api_requests.parse_path(data['subject_field'])
        if not isinstance(data['subject_value'], str) or not data['subject_value'] or len(data['subject_value']) > 200:
            raise ValueError(msg('api_input.target_fields'))
    probe = data['probe']
    if not isinstance(probe, dict) or set(probe) != {'url', 'required_fields'}:
        raise ValueError(msg('api_input.read_check'))
    # #209: a probe on a declared intranet host verifies an intranet API like any other.
    from . import intranet
    probe['url'] = remote_url(probe['url'], lambda v: redact_known_secrets(store, v),
                              lambda host, port: intranet.declared(store, host, port))
    fields = probe['required_fields']
    if not isinstance(fields, list) or not 1 <= len(fields) <= api_requests.MAX_CHECKS:
        raise ValueError(msg('api_input.response_fields'))
    for field in fields:
        api_requests.parse_path(field)
    if 'oauth' in data:
        from .api_oauth import configuration
        data['oauth'] = configuration(data['oauth'])
        if data['header'] != 'Authorization' or data['scheme'] != 'Bearer':
            raise ValueError(msg('api_input.oauth_bearer'))
    if 'guide' in data:
        from .draft_formats import FieldGuide, FormatError, validate
        if not isinstance(data['guide'], dict) or not set(data['guide']) <= set(value_names(data)):
            raise ValueError(msg('api_input.guide_names', names=', '.join(value_names(data))))
        try:
            data['guide'] = {name: validate(FieldGuide, guide).model_dump() for name, guide in data['guide'].items()}
        except FormatError as exc:
            raise ValueError(str(exc)) from None
    api_requests.ApiRequests(store, '')._target({'name': data['name'], 'hosts': data['hosts']}, probe['url'])
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def value_names(data):
    """What the owner enters for a draft that is not a code-run set."""
    return ('client_id', 'client_secret') if data.get('oauth') else ('secret',)


def asked_fields(data, kept, lang):
    """#2365: every value one input page asks for, with its label and the draft's guidance."""
    from .draft_formats import GUIDE_KEYS
    if code_draft(data):
        return [{key: item[key] for key in ('name', 'label', *GUIDE_KEYS) if item.get(key)}
                for item in data['fields'] if item['name'] not in kept]
    labels = {'secret': 'api_key'}
    return [{'name': name, 'label': msg('phone_input.' + labels.get(name, name), lang=lang),
             **(data.get('guide') or {}).get(name, {})} for name in value_names(data)]


def stored_fields(data):
    """The code-run fields a connection keeps: guidance belongs to the input page, not to the stored set."""
    return [{key: item[key] for key in ('name', 'label', 'use')} for item in data['fields']]


def code_draft(data):
    """Whether a canonical draft is a code-run secret set (#1380)."""
    return 'fields' in data


def refuse_probe_in_work_mode(service, data):
    """#208 review: a non-code input is verified by a request to its API, which work mode refuses.

    A code-run set only stores the values (its probe is the Work's own code run, refused there
    too), so its page still opens on this Mac.
    """
    from .intranet import destination
    probe = data.get('probe') if isinstance(data.get('probe'), dict) else {}
    # #209: a probe to a declared intranet host may go out in work mode.
    refused = work_mode.refusal(service.store, 'api_request', destination(probe.get('url')))
    if refused and not code_draft(data):
        raise ValueError(refused)


def kept_fields(store, data):
    """Names of an existing code-run set's values that a draft keeps while only adding values (#1566).

    Live #1380: the first set lacked an identifier only the owner holds, and adding it re-asked
    for every key already saved.  A draft that keeps the set's hosts, money flag and every
    stored field (same name and use) and adds at least one field asks only for the added
    values; the stored ones stay inside the host.  Any other change asks for every value.
    """
    if not code_draft(data):
        return frozenset()
    slot = api_requests.slots(store).get(data['name'])
    if not isinstance(slot, dict) or slot.get('kind') != api_requests.CODE_KIND or not slot.get('credential_ref'):
        return frozenset()
    stored = {item['name']: item['use'] for item in slot['fields']}
    drafted = {item['name']: item['use'] for item in data['fields']}
    if (sorted(slot['hosts']) != sorted(data['hosts']) or bool(slot.get('money')) != bool(data['money'])
            or len(drafted) == len(stored) or any(drafted.get(name) != use for name, use in stored.items())):
        return frozenset()
    return frozenset(stored)


def row_digest(row):
    if isinstance(row, dict):
        row = {key: item for key, item in row.items() if key != 'token_cache'}
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


def before(store, text):
    name = json.loads(text)['name']
    return row_digest(store.config(api_requests.SLOTS_KEY, {}).get(name))


def kept_values(store, name, slot, expected_before):
    """``(values, row)``: a code-run set's stored values and the exact stored row they belong to (#1843).

    The row must still be the one the owner's draft was made against (``expected_before``) and the one ``slot``
    was read from; ``save_slot(_expected=row)`` then publishes only while it is still stored, in the same
    transaction as the receipt, so a set removed or re-saved meanwhile is refused, never resurrected.
    """
    from .api_credentials import ApiCredentials
    row = store.config(api_requests.SLOTS_KEY, {}).get(name)
    if (not isinstance(row, dict) or not isinstance(slot, dict) or not row.get('credential_ref')
            or row.get('credential_ref') != slot.get('credential_ref') or row.get('revision') != slot.get('revision')
            or row_digest(row) != expected_before):
        raise ValueError(msg('api_input.connection_changed'))
    try:
        values = ApiCredentials(store).read(name, slot)
    except ValueError:
        raise ValueError(msg('api_input.connection_changed')) from None
    return values, row


def guard(service, draft):
    job = service.store.job(draft.get('work_id')) if draft.get('work_id') else None
    stopped = (service.preparations_service.ledger_service.observation_work_stopped(draft, job)
               if draft.get('ledger_observation') else job and service.work_stopped(job['id']))
    if not job or service.settings_owner(job) != draft['owner'] or job['channel'] != draft['channel'] or stopped:
        raise ValueError(msg('api_input.work_state'))
    owner_id = service.issuer_owner_id(job)
    # #213: a Work from a conversation surface is held to that surface's paired owner.
    surface = service.surface_claiming(job)
    if surface is not None and not surface.paired_owner(job['chat_id']):
        raise ValueError(msg('api_input.work_chat'))
    return {'generation': service._owner_generation(owner_id),
            'request': hashlib.sha256(job['message'].encode()).hexdigest()}


def current(service, draft, session=None):
    row = service.settings_orchestrator._drafts().get(draft['id']) or {}
    if (row.get('digest') != draft['digest'] or row.get('digest') != service.settings_orchestrator._digest(row)
            or row.get('state') not in ('applying', 'awaiting-input')
            or guard(service, row) != row.get('setup_guard')
            or before(service.store, row['after']) != row['before']
            or session is not None and not session.code_ok(session.code)):
        raise ValueError(msg('api_input.input_expired'))
    return row


def propose_observed_ledger_read(service, job, name, read, observation):
    """Offer a map backed by a host sample through the existing owner-reviewed connection draft."""
    draft = service.settings_orchestrator.propose(
        service.settings_owner(job), job['channel'], 'api_connections', 'connect',
        json.dumps({'name': name, 'ledger_reads': [read]}), work_id=job['id'],
        _ledger_observation=observation)
    service.queue_settings_confirmation(job)
    return draft


def expand_ledger_update(store, text):
    """Expand a map-only edit against one prior connection revision, without accepting credentials."""
    if not isinstance(text, str) or len(text) > 4000:
        return text, None
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return text, None
    if not isinstance(data, dict) or set(data) not in ({'name', 'ledger_reads'}, {'name', 'balance_lookup'}):
        return text, None
    name = data['name']
    if not isinstance(name, str) or ('ledger_reads' in data and (
            not isinstance(data['ledger_reads'], list) or not data['ledger_reads'])) or (
            'balance_lookup' in data and not isinstance(data['balance_lookup'], dict)):
        raise ValueError(msg('api_input.ledger_update_fields'))
    prior = row_digest(store.config(api_requests.SLOTS_KEY, {}).get(name))
    slot = api_requests.slots(store).get(name)
    if not slot or slot.get('kind') != api_requests.CODE_KIND or not slot.get('credential_ref'):
        raise ValueError(msg('api_input.ledger_update_fields'))
    updated = {key: slot[key] for key in ('name', 'hosts', 'money', 'note', 'fields', 'reads')}
    for key in ('order_fields', 'ledger_reads', 'balance_lookup'):
        if key in slot:
            updated[key] = slot[key]
    updated.update(data)
    canonical = value(store, json.dumps(updated, ensure_ascii=False))
    if not reviewed_reads_update(slot, json.loads(canonical)):
        raise ValueError(msg('api_input.ledger_update_fields'))
    return canonical, prior


def reviewed_reads_update(slot, data):
    if not code_draft(data) or not isinstance(slot, dict) or slot.get('kind') != api_requests.CODE_KIND:
        return False
    return (sorted(slot['hosts']) == sorted(data['hosts']) and bool(slot.get('money')) == bool(data['money'])
            and [(item['name'], item['use']) for item in slot['fields']] == [(item['name'], item['use']) for item in data['fields']]
            and (sorted(slot['reads']), slot.get('ledger_reads') or [], slot.get('order_fields') or [], slot.get('balance_lookup'))
            != (sorted(data['reads']), data.get('ledger_reads') or [], data.get('order_fields') or [], data.get('balance_lookup')))


def reads_update(service, draft):
    """A confirmed code-run draft that changes only an existing set's reviewed reads: applied in place, or False.

    Live 2026-10-14: a request that changes nothing (a hash, a signature) needed adding to the
    set's reviewed reads, and re-saving the set would ask the owner to type every key again.
    The owner's confirmation of the draft is the review; the stored values, hosts, fields and
    money flag stay as they are.  The receipt binds the draft to the new revision, so the
    original Work continues as after an input page.

    #1831: the set's ledger reads (``ledger_reads``) are reviewed the same way: a draft that changes only
    them, or them and the reads, is applied in place on the owner's confirmation.  #1832: so is the set's order
    map (``order_fields``, where an order's price and quantity are in the body sent).
    """
    data = json.loads(draft['after'])
    if not code_draft(data):
        return False
    confirmed = current(service, draft)
    slot = api_requests.slots(service.store).get(data['name'])
    observation = confirmed.get('ledger_observation')
    ledger = service.preparations_service.ledger_service if observation else None
    if observation:
        from .api_credentials import fingerprint
        if not slot or fingerprint(slot['name'], slot) != observation['connection'] or slot.get('ledger_reads'):
            raise ValueError(msg('owner_roots.ledger_sample_expired'))
        ledger.ledger  # Create the ledger schema before the atomic connection publication.
    if not reviewed_reads_update(slot, data):
        return False
    orchestrator = service.settings_orchestrator
    # #1831: the stored values are sealed to the set's exact metadata (``fingerprint``), reads included, so the
    # set is saved again with the same values under the new metadata, as an add-only redraft is (#1566); writing
    # the reads into the row alone left the values unreadable.  #1843: only while the stored row is still the one
    # the owner confirmed against, checked again inside the publishing transaction (``_expected``).
    values, row = kept_values(service.store, data['name'], slot, confirmed['before'])

    def publish(db, candidate):
        found = db.execute("SELECT value FROM config WHERE key='settings_change_drafts'").fetchone()
        drafts = json.loads(found['value']) if found else {}
        latest = drafts.get(draft['id']) or {}
        if latest.get('state') != 'applying' or latest.get('digest') != draft['digest'] \
                or orchestrator._digest(latest) != draft['digest']:
            raise ValueError(msg('api_input.confirmation_changed'))
        if ledger:
            ledger.record_confirmed_setup(db, latest, candidate, data['ledger_reads'][0])
        latest['api_receipt'] = {'reference': candidate['credential_ref'], 'revision': candidate['revision'],
                                 'readiness': {'stored': True}}
        db.execute("UPDATE config SET value=? WHERE key='settings_change_drafts'", (json.dumps(drafts),))

    try:
        api_requests.save_slot(service.store, data['name'], data['hosts'], values, note=data['note'],
                               money=data['money'], encrypted=True, _publish=publish, _expected=row,
                               code={'fields': stored_fields(data), 'reads': data['reads'],
                                     'ledger_reads': data.get('ledger_reads') or [],
                                     'order_fields': data.get('order_fields') or [],
                                     'balance_lookup': data.get('balance_lookup')})
    except ApiError as exc:
        if exc.code == 'api_slot_changed':
            raise ValueError(msg('api_input.connection_changed')) from None
        raise
    return True


def miniapp_available(service):
    check = getattr(service, 'secret_miniapp_available', None)
    return check() if check is not None else secret_miniapp.available(store=service.store)


def send_miniapp(service, session, offer='api_input.miniapp_offer'):
    """Offer the same fields as the Mac page with a new in-memory key."""
    data = json.loads(session.api_draft['after'])
    lang = phone_input.owner_language(service.store) or 'ko'
    label = msg('api_input.connection_label', lang=lang, name=data['name'])
    fields = asked_fields(data, session.api_kept, lang)
    texts = {name: msg('api_input.miniapp_' + name, lang=lang)
             for name in ('too_long', 'unknown', 'open', 'example', 'expired', 'reopen')}
    texts['no_bridge'] = msg('api_input.miniapp_open_from_button', lang=lang)
    texts['save'] = msg('phone_input.save_continue' if code_draft(data) else 'phone_input.check_connection', lang=lang)
    key = secret_miniapp.OneTimeKey()
    spec = {'v': 2, 'kid': key.kid, 'k': key.spki_b64u(), 'title': label, 'lang': lang, 'text': texts,
            'draft': session.api_draft['id'], 'exp': int(session.expires)}

    def page(fields):
        encoded = json.dumps({**spec, 'fields': fields}, ensure_ascii=False, separators=(',', ':')).encode()
        return f'{secret_miniapp.PAGE_URL}?s={secret_miniapp.b64u(encoded)}'
    link = page(fields)
    job = service.store.job(session.api_draft['work_id'])
    if work_mode.active(service.store) or not service.telegram_surface.owns(job):
        key.destroy()
        raise ValueError(phone_input.NOT_PAIRED_TEXT) from None
    session.start_miniapp(link, key)
    minutes = max(1, int((session.expires - session.clock() + 59) // 60))
    text = msg(offer, lang=lang, label=label, minutes=minutes)

    def send(text, link):
        service.telegram.call('sendMessage', {'chat_id': job['chat_id'], 'text': text,
            'reply_markup': {'keyboard': [[{'text': msg('api_input.miniapp_button', lang=lang), 'web_app': {'url': link}}]],
                             'one_time_keyboard': True, 'resize_keyboard': True}})
    guided = [item for item in fields if item.get('help') or item.get('url')]
    try:
        send(text, link)
    except ProviderError as exc:
        # The guidance makes the button's address longer, and Telegram may refuse it: the same guidance then goes
        # in the message and the page keeps the labels.  Anything but a refused request is not sent twice.
        if not guided or exc.status != 400:
            raise
        session.link = page([{key: item[key] for key in ('name', 'label', 'show') if key in item} for item in fields])
        send('\n'.join([text, '', *(' '.join(filter(None, (f"{item['label']}:", item.get('help'), item.get('url'))))
                                    for item in guided)]), session.link)
    return msg('api_input.link_sent', lang=lang)


def draft_for_page(service, draft_id, channel, chat_id):
    """The draft an input page names, when this exact conversation owns it; else None."""
    row = service.settings_orchestrator._drafts().get(draft_id)
    job = service.store.job(row['work_id']) if isinstance(row, dict) and row.get('work_id') else None
    if (not job or row.get('category') != 'api_connections' or row.get('channel') != channel
            or job.get('channel') != channel or job.get('chat_id') != chat_id
            or row.get('owner') != service.settings_owner(job)):
        return None
    return row


def open_session(service, row):
    """The live input session of ``row``, or None."""
    session = service.phone_input_session()
    if (session is None or session.expired() or row.get('state') != 'awaiting-input'
            or getattr(session, 'api_draft', {}).get('id') != row['id']):
        return None
    return session


def resend(service, session, offer):
    """A fresh button and full time for the same open request, within the page's re-arm cap."""
    if session.miniapp_rearms >= 3 or not miniapp_available(service):
        return False
    session.extend()
    send_miniapp(service, session, offer)
    return True


def help_question(service, row):
    """#2365: the owner's "I don't know" as the question it is, naming what the page asked for."""
    data = json.loads(row['after'])
    lang = phone_input.owner_language(service.store) or 'ko'
    return msg('api_input.help_question', lang=lang, name=data['name'],
               labels=', '.join(item['label'] for item in asked_fields(data, kept_fields(service.store, data), lang)))


def reopen(service, row):
    """The owner's tap on an expired page: the same confirmed change, offered again through its usual renewal."""
    session = open_session(service, row)
    if session is not None:
        return None if resend(service, session, 'api_input.miniapp_offer') else msg('api_input.miniapp_closed')
    if row.get('state') != 'expired':
        return msg('api_input.miniapp_closed')
    # No ``notify``: this already runs off the poll thread, and a later "checking" line would take the new button away.
    result = service.settings_orchestrator.settle_pending(row['owner'], row['channel'], [row], True)
    # A page that opened already told the owner with its button.
    return None if result['state'] == 'awaiting-input' else result['response']


def start(service, draft):
    current(service, draft)
    data = json.loads(draft['after'])
    refuse_probe_in_work_mode(service, data)
    orchestrator = service.settings_orchestrator
    attempts = [row for row in orchestrator._drafts().values() if isinstance(row, dict)
                and row.get('work_id') == draft['work_id'] and row.get('category') == 'api_connections'
                and 'applying_at' in row]
    if len(attempts) > 3:
        raise ValueError(msg('api_input.link_limit'))

    def ended(reason):
        if reason not in ('done', 'cancelled'):
            orchestrator._settle(draft['id'], 'expired', 'expired', settled_at=orchestrator.now())
            service.resume_settings_work()

    with service.lock:
        if service.phone_input_session() is not None:
            raise ValueError(phone_input.BUSY_TEXT)
        session = phone_input.PhoneInput(phone_input.API_SLOT, msg('api_input.connection_label', name=data['name']), store=service.store, on_end=ended,
                                        clock=getattr(service, 'phone_input_clock', time.time))
        session.api_draft = dict(draft)
        session.api_kept = kept_fields(service.store, data)
        session.submit_lock = threading.Lock()
        service._phone_input = session
        service._phone_input_started = True
    try:
        # #208: in work mode the one-time page opens on this Mac only.
        job = service.store.job(draft['work_id'])
        if isinstance(job.get('chat_id'), int) and not work_mode.active(service.store):
            if not service.telegram_surface.owns(job):
                raise ValueError(phone_input.NOT_PAIRED_TEXT)
            if miniapp_available(service):
                return send_miniapp(service, session)
            # #520: the same one-time page on this Mac, with the reason.
            if not session.code_ok(session.code):
                raise ValueError(msg('api_input.input_expired'))
            session.start_local(service.local_server_port)
            lang = phone_input.owner_language(service.store) or 'ko'
            return msg('api_input.phone_link_unavailable', lang=lang, link=session.link,
                       reason=msg('api_input.miniapp_unavailable', lang=lang))
        session.start_local(service.local_server_port)
        return msg('api_input.enter_credentials') + '\n' + session.link
    except (ValueError, phone_input.PhoneInputError) as exc:
        # #520: the reason is already the owner's words (not paired, no port); a generic "try again" hid it.
        session.finish('failed')
        raise ValueError(str(exc)) from None
    except Exception:
        session.finish('failed')
        raise ValueError(msg('api_input.link_failed')) from None


def published(service, draft):
    """A still-current publication can wait for its key/cleanup to recover."""
    receipt = draft.get('api_receipt') or {}
    try:
        if guard(service, draft) != draft.get('setup_guard'):
            return None
        name = json.loads(draft['after'])['name']
        slot = api_requests.slots(service.store).get(name) or {}
        if (not receipt.get('reference') or receipt['reference'] != slot.get('credential_ref')
                or receipt.get('revision') != slot.get('revision')):
            return None
        return name, slot
    except (ValueError, KeyError, TypeError):
        return None


def ready(service, draft, *, cleanup=False):
    try:
        binding = published(service, draft)
        if binding is None:
            return False
        name, slot = binding
        from .api_credentials import ApiCredentials
        ApiCredentials(service.store).read(name, slot)
        if cleanup:
            api_requests.finish_slot_cleanup(service.store, name, slot['credential_ref'], slot['revision'])
        return not service.store.secret(api_requests.SECRET_PREFIX + name)
    except (ValueError, KeyError, TypeError):
        return False


def reconcile(service, orchestrator=None):
    """Recover input waits and committed receipts without repeating an API call."""
    orchestrator = orchestrator or service.settings_orchestrator
    for row in list(orchestrator._drafts().values()):
        if not isinstance(row, dict) or row.get('category') != 'api_connections':
            continue
        if row.get('state') == 'awaiting-input':
            session = service.phone_input_session()
            if session is None or getattr(session, 'api_draft', {}).get('id') != row['id'] or session.expired():
                orchestrator._settle(row['id'], 'expired', 'expired', settled_at=orchestrator.now())
        elif row.get('state') in ('applying', 'unknown') and row['id'] not in orchestrator._in_flight:
            if not row.get('api_receipt'):
                # Publication and receipt are atomic. A missing receipt means
                # no connection was installed; a read probe can be retried only
                # through a fresh owner input page, within the same attempt cap.
                orchestrator._settle(row['id'], 'expired', 'expired', settled_at=orchestrator.now())
                continue
            if row.get('state') == 'applying':
                row = orchestrator._settle(row['id'], 'unknown', 'unknown', 'interrupted', settled_at=orchestrator.now())
            if row.get('api_receipt') and ready(service, row, cleanup=True):
                orchestrator._settle(row['id'], 'applied', 'applied',
                                    expected={'state': 'unknown', 'digest': row['digest']})


def submit(service, session, body):
    """Secret input boundary. One in-flight submission per input page."""
    if session.kind != phone_input.API_SLOT or not isinstance(body, dict):
        raise ValueError(msg('api_input.check_input'))
    data = json.loads(session.api_draft['after'])
    kept = getattr(session, 'api_kept', frozenset())
    expected = {item['name'] for item in data['fields']} - kept if code_draft(data) else set(value_names(data))
    if set(body) != expected:
        raise ValueError(msg('api_input.check_input'))
    refuse_probe_in_work_mode(service, data)
    if not session.submit_lock.acquire(blocking=False):
        raise ValueError(msg('api_input.checking_input'))
    orchestrator = service.settings_orchestrator
    draft = session.api_draft
    try:
        current(service, draft, session)
        with orchestrator._confirming:
            row = orchestrator._settle(draft['id'], 'applying', None,
                expected={'state': 'awaiting-input', 'digest': draft['digest']})
            orchestrator._in_flight.add(draft['id'])
        data = json.loads(row['after'])
        api = api_requests.ApiRequests(service.store, row['work_id'],
                                      transport=getattr(service, 'api_input_transport', None),
                                      clock=getattr(service, 'api_input_clock', time.time))
        observed = {}

        def verify(candidate):
            observed.update(api.check_connection(candidate,
                {'url': data['probe']['url'], 'required_fields': json.dumps(data['probe']['required_fields'])},
                current=lambda: current(service, draft, session)))

        def publish(db, candidate):
            # The transaction already contains the candidate slot; validate the
            # input/owner here without comparing it to the old slot again.
            found = db.execute("SELECT value FROM config WHERE key='settings_change_drafts'").fetchone()
            drafts = json.loads(found['value']) if found else {}
            latest = drafts.get(draft['id']) or {}
            if (latest.get('state') != 'applying' or latest.get('digest') != draft['digest']
                    or orchestrator._digest(latest) != draft['digest'] or not session.code_ok(session.code)
                    or guard(service, latest) != latest.get('setup_guard')):
                raise ValueError(msg('api_input.work_changed'))
            latest['api_receipt'] = {'reference': candidate['credential_ref'], 'revision': candidate['revision'],
                                     'readiness': observed}
            db.execute("UPDATE config SET value=? WHERE key='settings_change_drafts'", (json.dumps(drafts),))

        if code_draft(data):
            # #1380: no probe can know the API's shape; the stored values are the readiness,
            # and the original Work's own code run shows whether they work.
            observed['stored'] = True
            values, expected = dict(body), None
            if kept:
                # current() above proved the stored set unchanged since the draft; #1843: the kept values are
                # published only while their exact row is still stored, in the same transaction.
                stored, expected = kept_values(service.store, data['name'],
                                               api_requests.slots(service.store).get(data['name']), row['before'])
                values.update({name: stored[name] for name in kept})
            api_requests.save_slot(service.store, data['name'], data['hosts'], values,
                note=data['note'], money=data['money'], encrypted=True, _publish=publish, _expected=expected,
                code={'fields': stored_fields(data), 'reads': data['reads'], 'ledger_reads': data.get('ledger_reads') or [],
                      'order_fields': data.get('order_fields') or [],
                                     'balance_lookup': data.get('balance_lookup')})
            response = msg('api_input.values_saved')
        else:
            api_requests.save_slot(service.store, data['name'], data['hosts'], body if data.get('oauth') else body['secret'],
                header=data['header'], scheme=data['scheme'], note=data['note'], money=data['money'],
                subject_field=data['subject_field'], subject_value=data['subject_value'], encrypted=True,
                _verify=verify, _publish=publish, oauth=data.get('oauth'))
            response = msg('api_input.read_verified')
        orchestrator._settle(draft['id'], 'applied', 'applied',
                            expected={'state': 'applying', 'digest': draft['digest']})
        session.finish_later('done')
        service.resume_settings_work()
        return {'ok': True, 'response': response}
    except Exception as exc:
        latest = orchestrator._drafts().get(draft['id']) or {}
        # Publication with incomplete cleanup is explicitly uncertain; never
        # invite a blind replacement or claim that nothing changed.
        if latest.get('state') == 'applying':
            state = 'unknown' if latest.get('api_receipt') else 'awaiting-input'
            orchestrator._settle(draft['id'], state, state, settled_at=orchestrator.now())
        from .settings_orchestrator import SettingsError
        message = str(exc) if isinstance(exc, (ApiError, SettingsError)) else msg('api_input.input_failed')
        raise ValueError(message) from None
    finally:
        orchestrator._in_flight.discard(draft['id'])
        session.submit_lock.release()
