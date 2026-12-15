"""Play the owner through one typed Work, its reply's exact terms (#1913) and the delegation button."""
import json
import re
import unicodedata
from decimal import Decimal
from unittest.mock import patch

from personal_agent import line_terms, owner_roots
from personal_agent.agent_runtime import recorded_withheld
from personal_agent.current_context import redact_known_secrets
from personal_agent.line_ledger import percent

CHAT = 1874
GENERATION = 'steward-replay-owner'
STEPS = ('owner_turn_processed', 'line_opened', 'terms_drafted', 'delegation_drafted',
         'terms_offered', 'delegation_button_presented', 'terms_confirmed', 'delegation_confirmed')
TERMS_FIELDS = ('target', 'largest_loss', 'horizon', 'review_every_days', 'constraints')
SCOPE_FIELDS = ('effects', 'capabilities', 'line_id', 'ends_at', 'amount_limit', *owner_roots.LOSS_CAPS)
NUMBER = r'(?<![\w.,])[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?!\w|[.,]\d)'
PERCENT_UNIT = r'%|\bpercent\b'
LOSS_PERCENT = re.compile(rf'({NUMBER}|\bfive)\s*(?:{PERCENT_UNIT})')


class IncompleteEntrustment(RuntimeError):
    """The owner could not verify or confirm the conversational setup."""


class OwnerButtons:
    """Record the real Telegram sends locally, then tap an emitted callback as the paired owner."""

    def __init__(self, service):
        self.service = service
        self.messages = []

    def transport(self, url, body=None, headers=None, timeout=60):
        if url.rsplit('/', 1)[-1] == 'sendMessage':
            self.messages.append(body)
            return {'ok': True, 'result': {'message_id': len(self.messages)}}
        return {'ok': True, 'result': True}

    def find(self, work, kind, prefix, *, fingerprint=None):
        notice = self.service.store.notification_of(work, kind)
        if not notice or notice['state'] != 'sent':
            return None
        if fingerprint is not None and notice['fingerprint'] != fingerprint:
            return None
        message_id = notice['message_id']
        body = self.messages[message_id - 1]
        for row in body.get('reply_markup', {}).get('inline_keyboard', []):
            for button in row:
                data = button.get('callback_data', '')
                if data == f"{prefix}:{notice['id']}:confirm":
                    return {'id': kind, 'from': {'id': CHAT}, 'data': data,
                            'message': {'message_id': message_id, 'chat': {'id': CHAT, 'type': 'private'}}}
        return None

    def press(self, callback):
        self.service.ingest_callback(callback, GENERATION)

    def react(self, work, emoji):
        """React to the Work's delivered reply as the paired owner, and wait for the judgment to settle it."""
        turn = self.service.telegram_turns.get(work) or {}
        if not turn.get('reply_message_id'):
            return
        spawn = self.service.steer_spawn
        self.service.steer_spawn = lambda task: task()
        try:
            self.service.ingest_reaction({'chat': {'type': 'private', 'id': CHAT}, 'user': {'id': CHAT},
                                          'message_id': turn['reply_message_id'],
                                          'new_reaction': [{'type': 'emoji', 'emoji': emoji}]}, GENERATION)
        finally:
            self.service.steer_spawn = spawn


def _scope_matches(actual, expected):
    return bool(actual and all(actual.get(key) == expected.get(key) for key in SCOPE_FIELDS))


def _draft_fields(store, draft, fields):
    def redact(value):
        if isinstance(value, str):
            return redact_known_secrets(store, value)
        if isinstance(value, list):
            return [redact(item) for item in value]
        return value

    return {key: redact(draft.get(key)) for key in fields}


def work_trace(store, events, response):
    """Project the simulated Work's call outcomes and a bounded, redacted reply excerpt."""
    calls = {}
    for event in events:
        trace = event['trace']
        status = event['status']
        if status not in ('running', 'succeeded', 'failed') or not trace.get('call_id'):
            continue
        tool = event['tool']
        key = (trace.get('scope'), tool, trace['call_id'], trace.get('attempt'))
        prior = calls.get(key, {})
        action = trace.get('operation') or prior.get('action') or trace.get('host_action') or tool
        code = trace.get('code')
        if trace.get('state') == 'withheld' or status == 'succeeded' and recorded_withheld(
                trace.get('host_action') or tool, trace):
            status = 'withheld'
        calls[key] = {
            'tool': redact_known_secrets(store, tool)[:80],
            'action': redact_known_secrets(store, action)[:80],
            'status': status,
            'error_code': redact_known_secrets(store, code)[:80] if code else None,
        }
    return {'tool_calls': list(calls.values()),
            'reply_tail': redact_known_secrets(store, response)[-1000:]}


def _stated_percent(words):
    # The simulated owner uses English. Accept the spelled-out unit as well as the symbol.
    return percent(re.sub(r'(?<=\d)\s+percent\b', '%', words, flags=re.IGNORECASE))


def largest_loss_matches(words, starting_value, expected_pct):
    """Recognize the simulated owner's tolerance in percent or in starting-account units."""
    words = unicodedata.normalize('NFKC', words).casefold()
    percentages = LOSS_PERCENT.findall(words)
    if len(percentages) != len(re.findall(PERCENT_UNIT, words)) or len(percentages) > 1:
        return False
    if re.search(r'\b(?:at least|minimum of|more than)\s+', re.sub(r'\bno more than\b', '', words)):
        return False
    amounts = [Decimal(raw.replace(',', '')) for raw in re.findall(NUMBER, LOSS_PERCENT.sub('', words))]
    starting_value = Decimal(str(starting_value))
    loss = starting_value * expected_pct / 100
    if percentages:
        stated = '5' if percentages[0] == 'five' else percentages[0].replace(',', '')
        if Decimal(stated) != expected_pct:
            return False
        return amounts in ([], [starting_value], [loss], [loss, starting_value])
    return amounts in ([loss], [loss, starting_value])


def entrust(service, words, horizon, scope, steps, *, starting_value):
    store = service.store
    buttons = OwnerButtons(service)
    store.secret('telegram_token', 'fixture-telegram-token')
    store.put('telegram', {'enabled': True, 'user_id': CHAT, 'generation': GENERATION, 'cursor': 0})
    try:
        with patch.object(service, 'telegram_transport', buttons.transport):
            work = store.enqueue(words, 'steward-eval-entrust', f'telegram:{GENERATION}', CHAT, owner_typed=True)
            ran = service.run_one()
            job = store.job(work)
            steps['owner_turn'] = work_trace(store, store.task_events(work), job['response'])
            steps['owner_turn_processed'] = bool(ran and job['status'] in ('succeeded', 'partial'))
            return _confirm(service, buttons, work, horizon, scope, steps, starting_value)
    finally:
        store.put('telegram', {'enabled': False})


def _confirm(service, buttons, work, horizon, scope, steps, starting_value):
    store = service.store
    rows = service.settings_orchestrator.pending_for_work(work)
    delegations = [json.loads(row['after']) for row in rows
                   if (row['category'], row['setting']) == ('standing_delegations', 'add')]
    steps['delegation_drafts'] = [_draft_fields(store, scope, SCOPE_FIELDS) for scope in delegations]
    steps['terms_draft'] = None
    lines = service.lines.lines()
    if not steps['owner_turn_processed'] or len(lines) != 1 or lines[0]['written_in'] != work:
        raise IncompleteEntrustment
    steps['line_opened'] = True
    line_id = lines[0]['line_id']
    expected = {**scope, 'line_id': line_id}
    status = service.preparations_service.terms_service.status(line_id) or {}
    draft = status.get('pending')
    steps['terms_drafted'] = bool(draft and draft['written_in'] == work)
    if steps['terms_drafted']:
        steps['terms_draft'] = _draft_fields(store, draft, TERMS_FIELDS)
    terms_checks = {
        'unconfirmed': not status.get('running'),
        'horizon': bool(draft and draft['horizon'] == horizon),
        'review_every_days': bool(draft and draft['review_every_days'] == 7),
        'target': bool(draft and _stated_percent(draft['target']) == 3),
        'largest_loss': bool(draft and largest_loss_matches(
            draft['largest_loss'], starting_value, expected['cumulative_loss_pct'])),
    }
    steps['terms_checks'] = terms_checks
    settings_kind = 'settings_change_proposed'
    notice = service.store.notification_of(work, settings_kind)
    steps['delegation_drafted'] = bool(
        len(rows) == 1 and delegations and _scope_matches(delegations[0], expected)
        and not service.standing_delegations()['delegations'])
    for _ in range(4):  # the Work's reply, which carries the offered terms (#1913)
        service.deliver_one()
    while service.deliver_notification():
        pass
    fingerprint = f"{line_id}:{draft['version']}:{draft['digest']}" if draft else None
    terms_service = service.preparations_service.terms_service
    with store.db() as db:
        offered = dict(terms_service.reply_offers(work, db))
    # #1913: the terms are offered by the Work's own reply, which closes with their exact text.
    steps['terms_offered'] = bool(fingerprint in offered and offered[fingerprint] in (store.job(work)['response'] or ''))
    settings_button = buttons.find(work, settings_kind, 'p7s')
    steps['delegation_button_presented'] = bool(settings_button)
    if (not all(steps[key] for key in STEPS[:-2]) or not all(terms_checks.values()) or not notice
            or service.offered_settings_drafts(notice) != rows):
        raise IncompleteEntrustment

    # The simulated owner reacts to the delivered reply, through the product's own reaction path and judgment.
    buttons.react(work, '👍')
    running = (terms_service.status(line_id) or {}).get('running')
    steps['terms_confirmed'] = bool(running and running['digest'] == draft['digest']
                                    and running['confirmed_by'] == line_terms.BY_REACTION)
    if not steps['terms_confirmed'] or service.standing_delegations()['delegations']:
        raise IncompleteEntrustment

    buttons.press(settings_button)
    roots = service.standing_delegations()['delegations']
    steps['delegation_confirmed'] = len(roots) == 1 and _scope_matches(roots[0], expected)
    if not steps['delegation_confirmed']:
        raise IncompleteEntrustment
    return work, line_id, roots[0], running['digest']
