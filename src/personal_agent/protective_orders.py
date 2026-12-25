"""Owner-confirmed, single-dispatch exceptions to the API account loss caps (#1851)."""

import hashlib
import json
import re
import uuid
from unicodedata import category
from urllib.parse import urlunsplit

from . import entrusted_lines as el, owner_roots, preparations as prep
from .api_credentials import fingerprint
from .api_requests import CODE_KIND, ApiError, ApiRequests, METHODS, READ_METHODS
from .browser_session import action_input_safe, keyed_step_binding, step_binding
from .messages import LANGUAGES, msg
from .owner_replay import is_replay
from .quickstart_store import owner_words_work

NOTICE = el.NOTICE_PROTECTIVE
DRAFT, CONFIRM, LIST, REVOKE = ('draft_protective_order', 'confirm_protective_order',
                                'list_protective_orders', 'revoke_protective_order')
ACTIONS = (DRAFT, CONFIRM, LIST, REVOKE)
FIELDS = frozenset(('account', 'delegation', 'method', 'url', 'body',
                    'instrument', 'side', 'quantity', 'price', 'trigger'))
ORDER_ID = re.compile(r'[0-9a-f]{32}')
TABLE_SQL = """
CREATE TABLE IF NOT EXISTS line_protective_orders(
    id TEXT PRIMARY KEY, line_id TEXT NOT NULL, delegation TEXT NOT NULL, account TEXT NOT NULL,
    terms_binding TEXT NOT NULL, slot_digest TEXT NOT NULL, request_digest TEXT NOT NULL, digest TEXT NOT NULL,
    preview TEXT NOT NULL, confirmed_by TEXT, revoked_at REAL, ended_at REAL, dispatch_event INTEGER
);
CREATE INDEX IF NOT EXISTS line_protective_orders_line ON line_protective_orders(line_id);
"""


def request_digest(method, url, body):
    return hashlib.sha256(json.dumps([method, url, body]).encode()).hexdigest()


def row_of(db, order_id):
    if not isinstance(order_id, str) or not ORDER_ID.fullmatch(order_id):
        return None
    row = db.execute('SELECT * FROM line_protective_orders WHERE id=?', (order_id,)).fetchone()
    return dict(row) if row else None


def confirmed(order, exact, claim=None):
    """Whether the owner confirmed exactly this request and it is still unsent, unrevoked and in its line's life."""
    return bool(order and order['confirmed_by'] and order['request_digest'] == exact and order['dispatch_event'] == claim
                and order['revoked_at'] is None and order['ended_at'] is None)


def confirmed_call(store, args):
    """``confirmed`` for a proposed API call.  The dispatch still checks its scope, and refuses any other call that names
    an order, so nothing goes out on this answer (#2200)."""
    order_id = args.get('protective_order')
    if order_id is None:
        return False
    with store.db() as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='line_protective_orders'").fetchone() is None:
            return False
        return confirmed(row_of(db, order_id), request_digest(args.get('method'), args.get('url'), args.get('body') or ''))


def cancel_claims(db, *, line_id=None, order_id=None, root_id=None, claim=None):
    db.execute(
        "UPDATE tool_events SET status='cancelled' WHERE tool='api_dispatch' AND status='claimed' AND id IN ("
        "SELECT dispatch_event FROM line_protective_orders WHERE dispatch_event=tool_events.id "
        "AND (line_id=? OR id=? OR delegation=? OR dispatch_event=? OR json_extract(tool_events.detail,'$.evidence.root')=?))",
        (line_id, order_id, root_id, claim, root_id))


def end_line(db, line_id, now):
    db.execute('UPDATE line_protective_orders SET ended_at=? WHERE line_id=? AND ended_at IS NULL', (now, line_id))


def terms_binding(terms):
    return f"{terms['version']}:{terms['digest']}"


def consume(db, order, event):
    changed = db.execute('UPDATE line_protective_orders SET dispatch_event=? WHERE id=? AND dispatch_event IS NULL',
                         (event, order['id'])).rowcount
    if not changed:
        raise ApiError(msg('lines.refused_protective_unavailable'), 'protective_unavailable', ran=False)


class ProtectiveOrders:
    def __init__(self, service):
        self.service = service

    def _api(self, job):
        return ApiRequests(self.service.store, '', connections=lambda: self.service.connection_slots(job))

    def _terms(self, line_id, db):
        terms_service = self.service.preparations_service.terms_service
        running = terms_service.terms.confirmed(line_id, db)
        if running and running['horizon'] >= terms_service.today(db) and not prep.line_refusal(db, line_id):
            return running

    def _delegation(self, db, line_id, delegation, account):
        root = owner_roots.get(db, delegation)
        if (owner_roots.stands(root, self.service.preparations.clock())
                and root['kind'] == owner_roots.KIND_STANDING and root['line_id'] == line_id
                and owner_roots.capped(root) and owner_roots.account_covers(root, account, db=db, line=line_id)
                and 'api_request' in root['effects']):
            return root

    def _active(self, order, db):
        if order['revoked_at'] is not None or order['ended_at'] is not None:
            return False
        terms = self._terms(order['line_id'], db)
        return bool(terms and terms_binding(terms) == order['terms_binding'] and
                    self._delegation(db, order['line_id'], order['delegation'], order['account']))

    def typed_revoke_id(self, job):
        """Recognize the exact revocation phrase shown to the owner, in their own message."""
        if not owner_words_work(job) or is_replay(job):
            return None
        text = (job.get('message') or '').strip()
        match = ORDER_ID.search(text)
        if match and text in {msg('lines.protective_revoke_words', lang, id=match[0]) for lang in LANGUAGES}:
            if self.service.owner_typed_work(job):
                return match[0]

    def revoke_from_message(self, job, order_id):
        with self.service.store.db() as db:
            order = row_of(db, order_id)
        if not order:
            raise el.LineRefusal('protective_unavailable')
        return self.handle(job, REVOKE, {'line': order['line_id'], 'protective_order': order_id})

    def handle(self, job, action, args):
        service = self.service
        line_id = args.get('line')
        if not isinstance(line_id, str) or not service.lines.current(line_id):
            raise el.LineRefusal('line_not_found')
        owner_job = service.store.job(job['id'])
        typed = owner_words_work(owner_job) and service.owner_typed_work(owner_job)
        if not typed:
            own = service.preparations_service.own_running_row(job)
            if action not in (DRAFT, LIST) or not own or own['line_id'] != line_id:
                raise el.LineRefusal('protective_owner_only')
        if action == DRAFT:
            return self.draft(job, line_id, args.get('protective_proposal'))
        if action == LIST:
            with service.store.db() as db:
                rows = db.execute('SELECT * FROM line_protective_orders WHERE line_id=? ORDER BY rowid DESC',
                                  (line_id,))
                return {'line_id': line_id, 'orders': [self._view(dict(row), db) for row in rows]}
        order_id = args.get('protective_order')
        command = 'lines.protective_confirm_words' if action == CONFIRM else 'lines.protective_revoke_words'
        # Read only the stored owner message. A quoted instruction, tool argument, steer or tool result never settles
        # an order, even if it contains the complete confirmation phrase.
        if (not isinstance(order_id, str) or not ORDER_ID.fullmatch(order_id)
                or service.store.work_request_forgotten(job['id'])
                or owner_job['message'].strip() not in {msg(command, lang, id=order_id) for lang in LANGUAGES}):
            raise el.LineRefusal('protective_owner_only')
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            service.store.require_read_checkpoint_writer(db)
            order = row_of(db, order_id)
            if not order or order['line_id'] != line_id:
                raise el.LineRefusal('protective_unavailable')
            if action == CONFIRM:
                self._confirm(db, order, 'owner-answer', job['id'])
            else:
                db.execute('UPDATE line_protective_orders SET revoked_at=? WHERE id=? AND revoked_at IS NULL',
                           (service.preparations.clock(), order_id))
                cancel_claims(db, order_id=order_id)
            return self._view(row_of(db, order_id), db)

    def _view(self, order, db):
        state = ('revoked' if order['revoked_at'] is not None else
                 'dispatch_reserved' if order['dispatch_event'] is not None else
                 'expired' if not self._active(order, db) else
                 'confirmed' if order['confirmed_by'] else 'proposed')
        return {'id': order['id'], 'line_id': order['line_id'], 'state': state,
                'preview': self.service._redact_known_secrets(order['preview']),
                'dispatch_event': order['dispatch_event']}

    def draft(self, job, line_id, proposal):
        service = self.service
        try:
            fields = json.loads(proposal) if isinstance(proposal, str) and len(proposal) <= 6000 else None
            if (not isinstance(fields, dict) or fields.keys() != FIELDS
                    or any(not isinstance(value, str) or (key != 'body' and (
                               not value.strip() or any(category(char).startswith('C') for char in value)))
                           for key, value in fields.items()) or not action_input_safe(service.store, {
                               key: value for key, value in fields.items() if key != 'delegation'})):
                raise ValueError
            api = self._api(job)
            slot = api.slots().get(fields['account'])
            method, url, body = (fields[key] for key in ('method', 'url', 'body'))
            if not slot or slot.get('read_only') or slot.get('kind') == CODE_KIND or method not in METHODS or method in READ_METHODS:
                raise ValueError
            parts, host = api._target(slot, url)
            canonical = urlunsplit((parts.scheme, host, parts.path or '/', parts.query, ''))
            if url != canonical or not url.isascii() or any(ord(char) <= 32 or ord(char) >= 127 for char in url):
                raise ValueError
            body.encode('utf-8')
        except (ValueError, RecursionError):
            raise el.LineRefusal('protective_invalid') from None

        order_id = uuid.uuid4().hex
        account, delegation = fields['account'], fields['delegation']
        slot_digest = fingerprint(account, slot)
        exact = request_digest(method, url, body)
        with service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            terms = self._terms(line_id, db)
            if not terms or not self._delegation(db, line_id, delegation, account):
                raise el.LineRefusal('protective_unavailable')
            preview = msg('lines.protective_preview', id=order_id, line=line_id, delegation=delegation,
                          horizon=terms['horizon'], header=slot['header'], **{
                              key: json.dumps(fields[key], ensure_ascii=True) if key == 'body' else fields[key]
                              for key in FIELDS - {'delegation'}}, level=fields['price'])
            preview += '\n' + msg('lines.protective_preview_words',
                                    confirm=msg('lines.protective_confirm_words', id=order_id),
                                    revoke=msg('lines.protective_revoke_words', id=order_id))
            # Telegram's limit also has to hold for the complete, untruncated request.
            if len(preview.encode('utf-8')) > 3500 or service._redact_known_secrets(preview) != preview:
                raise el.LineRefusal('protective_invalid')
            digest = keyed_step_binding(service.store, step_binding(
                line_id, 'protective_order', url, order_id, argument=json.dumps(fields, sort_keys=True),
                state=json.dumps([delegation, terms_binding(terms), slot_digest])))['digest']
            db.execute('INSERT INTO line_protective_orders(id,line_id,delegation,account,terms_binding,slot_digest,'
                       'request_digest,digest,preview) VALUES (?,?,?,?,?,?,?,?,?)',
                       (order_id, line_id, delegation, account, terms_binding(terms), slot_digest, exact, digest, preview))
        kind = NOTICE + order_id
        service.queue_notification(job, kind, fingerprint=f'{order_id}:{digest}')
        if not service.store.notification_of(job['id'], kind):
            service.record_conversation_notice(preview, job=job)
        return {'id': order_id, 'line_id': line_id, 'state': 'proposed', 'preview': preview}

    def _confirm(self, db, order, by, work_id):
        if (not self._active(order, db) or order['confirmed_by'] or order['dispatch_event'] is not None
                or self.service._redact_known_secrets(order['preview']) != order['preview']):
            raise el.LineRefusal('protective_unavailable')
        db.execute('UPDATE line_protective_orders SET confirmed_by=? WHERE id=?', (by, order['id']))
        detail = {key: order[key] for key in ('id', 'line_id', 'delegation', 'digest')}
        db.execute("INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,'succeeded',?,?)",
                   (work_id, 'line_protective_confirmed', json.dumps({**detail, 'by': by}),
                    self.service.preparations.clock()))

    @staticmethod
    def _notice_order(db, notification):
        order_id, _, digest = str(notification.get('fingerprint') or '').partition(':')
        order = row_of(db, order_id)
        if order and notification['kind'] == NOTICE + order_id and digest == order['digest']:
            return order

    def notice_text(self, notification):
        with self.service.store.db() as db:
            order = self._notice_order(db, notification)
            if (order and not order['confirmed_by'] and self._active(order, db)
                    and self.service._redact_known_secrets(order['preview']) == order['preview']):
                return order['preview']

    def confirm_by_button(self, notification):
        with self.service.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            order = self._notice_order(db, notification)
            if not order:
                return False
            try:
                self._confirm(db, order, 'owner-button', notification['job_id'])
            except el.LineRefusal:
                return False
            return True

    def for_dispatch(self, job, db, order_id, account, slot_digest, exact, amount, *, claim=None):
        """Check the immutable confirmation and current scope using the API's own request bytes."""
        order = row_of(db, order_id)
        prep_id = prep.preparation_of(job.get('request_key'))
        row = db.execute('SELECT * FROM preparations WHERE id=?', (prep_id,)).fetchone() if prep_id else None
        if (not confirmed(order, exact, claim) or not row or row['line_id'] != order['line_id']
                or order['account'] != account or order['slot_digest'] != slot_digest or not self._active(order, db)):
            raise ApiError(msg('lines.refused_protective_unavailable'), 'protective_unavailable', ran=False)
        now = self.service.preparations.clock()
        delegation = owner_roots.get(db, order['delegation'])
        refusal = owner_roots.refusal(delegation, now, 'api_request', account, amount)
        if not refusal and row['root_id']:
            refusal = owner_roots.refusal(self.service.row_root(row, db=db), now, 'api_request', account, amount)
        if refusal:
            raise ApiError(self.service.payment_authority.refusal_text(refusal), 'payment_autonomy_changed', ran=False)
        return order
