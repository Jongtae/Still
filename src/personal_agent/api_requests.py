"""API-READ-01 (#1216): an authenticated API call by secret-slot reference, with response provenance.

C16: the owner's AI does the work - it picks the call, reads the data and
writes the answer.  Still removes one blocker (the AI must call an API that
needs a key it may never hold) and keeps the invariants an AI must not own:

* **Slot.** The owner registers a named slot: its secret (stored with
  ``QuickStore.secret`` like every other owner API key, so
  ``current_context.redact_known_secrets`` covers it), the hosts it may be
  sent to, the header it goes in and, optionally, the subject the key belongs
  to.  The AI passes only the slot name; Still inserts the value.  A
  redirect is never followed, so the credential never leaves a bound host.
* **Effect.** The declared ``agent_runtime.EFFECT`` is never trusted to be
  lower than the method: anything but GET/HEAD is at least ``mutate``.
  Connected nonpayment mutations use pilot authority; payment needs exact
  one-use approval through ``browser_approvals_for``. Both acquire a durable
  Work dispatch claim before sending. Only reads retry (once on transient
  failure). A crash or uncertain response leaves a claim unresolved; changing
  workers or connection revision never licenses replay. Idempotency-Key is
  additional remote assistance, not a universal exactly-once guarantee.
* **Provenance.** Every result separates the raw response from what Still
  computed, and says where it came from, when it was retrieved, what time the
  data is as of (a declared field, ``Last-Modified``, or ``unknown``), whether
  it is fresh, and whether it is complete (``partial``) and self-consistent
  (``inconsistent``).  A response for a subject other than the slot's is
  withheld.  These are general Evidence semantics: nothing here knows what
  the API is about.

Field references use the RFC 9535 JSONPath syntax, only the subset ``$``,
``.name``, ``[n]`` and ``[*]``.
"""

from . import work_status as ws
from .refusal_resolutions import mark_refusal
import email.utils
import hashlib
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import time
import threading
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from collections import OrderedDict
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from urllib.parse import parse_qsl, unquote, unquote_plus, urlencode, urlsplit, urlunsplit

#: Owner config row: ``{name: slot}`` (never the secret).
SLOTS_KEY = 'api_slots'
#: ``QuickStore.secret`` key prefix of a slot's value.
SECRET_PREFIX = 'api_slot:'
MAX_SLOTS = 16
NAME = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
HEADER = re.compile(r'^[A-Za-z0-9-]{1,64}$')
HOST = re.compile(r'^[a-z0-9.-]{1,253}(:[0-9]{1,5})?$')
READ_METHODS = ('GET', 'HEAD')
METHODS = ('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE')
#: #1380: a code-run secret set holds named values for ``code_run`` only; ``api_request`` never sends it.
CODE_KIND = 'code'
#: Where the code uses a value: masked and substituted on egress in headers/bodies, or the real value inside the run.
FIELD_USES = ('header_or_body', 'in_code')
#: Owner-reviewed non-GET requests that only read (``draft_formats.READ_PATTERN``).
MAX_READ_REQUESTS = 8
#: #1380: refusal codes ``ApiRequests`` raises only before anything is sent (no dispatch claim, no
#: transport).  A sent request leaves an ``api_dispatch`` record of its own; ``needs_setup`` and
#: response-time codes are not here because they can follow a dispatch.
PRE_DISPATCH_CODES = frozenset({'api_slot_code_only', 'api_slot_unknown', 'api_slot_invalid', 'api_argument_invalid',
                                'api_path_invalid', 'api_path_refused', 'api_body_refused', 'api_read_only', 'api_approval_unrepresentable', 'approval_required', 'approval_note_required',
                                'api_effect_replayed', 'api_work_inactive', 'effect_route_unavailable',
                                # #1793: a call naming the effect it compensates, refused before its claim.
                                'compensation_target_unknown', 'compensation_target_not_applied',
                                'compensation_not_contraction', 'compensation_exists', 'compensation_outside_root'})
#: #1445: the pre-dispatch refusals of a call that could not be made as written (the wrong tool for a
#: set, an unknown slot, a malformed argument or path).  Like a click on a target that was not on the
#: page (#1276) no effect asked of the service was refused; an authority refusal is not here.
UNUSABLE_CALL_CODES = frozenset({'api_slot_code_only', 'api_slot_unknown', 'api_slot_invalid', 'api_argument_invalid',
                                 'api_path_invalid'})
#: ``agent_runtime.EFFECT`` in increasing order; read and navigate change nothing.
EFFECT_ORDER = ('read', 'navigate', 'mutate', 'payment')
STATE_CHANGING_EFFECTS = ('mutate', 'payment')
#: The same 15 minutes ``current_context`` uses for a stale observation.
DEFAULT_MAX_AGE = 15 * 60
MAX_AGE_LIMIT = 31 * 86400
#: A reference time this far ahead of retrieval is not believed.
CLOCK_SKEW = 5 * 60
TIMEOUT = 15
MAX_TRANSPORT_ATTEMPTS = 2  # reads only; writes remain single-attempt/no-replay
RETRY_SLEEP_SECONDS = 1
MAX_RESPONSE_BYTES = 1_000_000
#: #1446: the redacted request a code-run claim keeps as its reconciliation reference.
MAX_RECORDED_REQUEST_CHARS = 4000
MAX_BODY_BYTES = 64 * 1024
MAX_CHECKS = 8
MAX_PATH_CHARS = 200
#: The owner's short description of a slot's API (endpoints, fields), shown to the AI: content, not code.
MAX_NOTE_CHARS = 400

APPROVAL_TEXT = ('이 API 호출은 결제 요청이라 소유자 승인이 필요합니다. '
                 '소유자가 이 단계를 승인하면 이 요청을 한 번만 이어서 처리합니다.')
SENT_UNREADABLE_TEXT = '변경 요청은 접수됐지만 응답을 읽지 못해 실제 결과는 확인되지 않았습니다. 상대 서비스에서 확인해 주세요.'
UNKNOWN_EFFECT_TEXT = ('상태를 바꾸는 API 요청이 응답 없이 끝나 실제로 반영됐는지 알 수 없습니다. '
                       '다시 보내지 않았습니다. 상대 서비스에서 결과를 먼저 확인해 주세요.')


#: #1793: a compensation's ``reason_ref`` is a record id (a decision or Work record), never free text.
REASON_REF = re.compile(r'[A-Za-z0-9][A-Za-z0-9:._-]{0,79}')
COMPENSATION_TEXT = {
    'compensation_target_unknown': ('되돌리려는 원래 요청(영수증 {receipt})의 결과가 아직 확정되지 않아 보내지 않았습니다. '
                                    '먼저 그 영수증을 서비스의 상태 조회로 확정하세요(reconcile_receipt). 적용됐으면 그때 되돌리고, '
                                    '적용되지 않았으면 되돌릴 것이 없습니다.'),
    'compensation_target_not_applied': ('원래 요청(영수증 {receipt})은 적용되지 않은 것으로 기록돼 있어 되돌릴 것이 없습니다. '
                                        '보내지 않았습니다.'),
    'compensation_not_contraction': ('되돌리기는 원래 요청(영수증 {receipt})과 같은 연결(같은 등록)·호스트·효과여야 하고, 금액은 이미 보낸 '
                                     '되돌리기와 합쳐 원래 금액을 넘을 수 없습니다. 보내지 않았습니다. 새로운 주문이나 변경이면 '
                                     'compensates 없이 보내세요. 그러면 일반 요청으로 판단됩니다.'),
    'compensation_exists': ('원래 요청(영수증 {receipt})에는 이미 보냈거나 결과를 모르는 되돌리기가 있어 다시 보내지 않았습니다. '
                            '그 되돌리기의 결과를 먼저 확인하세요.'),
    'compensation_outside_root': ('이 실행이 지금 따르는 소유자 권한으로는 원래 요청(영수증 {receipt})을 되돌리기로 연결할 수 '
                                  '없어 보내지 않았습니다({reason}). 이 실행의 권한 안에서 새 요청으로 보낼 수 있으면 compensates '
                                  '없이 보내고, 아니면 소유자에게 되돌리기를 제안하세요.'),
}


def compensation_args(args, effect):
    """#1793: the ``compensates`` link of one call, or None; ApiError when it cannot be a link."""
    receipt, reason = args.get('compensates'), args.get('reason_ref')
    if receipt in (None, ''):
        if reason not in (None, ''):
            raise ApiError('reason_ref는 compensates와 함께만 씁니다.', 'api_argument_invalid')
        return None
    if (effect not in STATE_CHANGING_EFFECTS or not isinstance(receipt, str) or not receipt.isascii()
            or not receipt.isdecimal() or len(receipt) > 18):
        raise ApiError('compensates는 상태를 바꾸는 요청에만, 되돌리는 원래 요청의 영수증 번호로 씁니다.', 'api_argument_invalid')
    if reason not in (None, '') and not (isinstance(reason, str) and REASON_REF.fullmatch(reason)):
        raise ApiError('reason_ref는 기록 id입니다(영문·숫자와 : . _ -, 80자 이하).', 'api_argument_invalid')
    return {'receipt': int(receipt), 'reason_ref': reason or None}


def compensation_link(original, url, body):
    """#1793: ``verified`` when the compensation's own request carries the original's request reference (the
    Idempotency-Key Still sent with it), else ``declared``.

    Values the service returned are not used: a returned value cannot be told apart from shared metadata (a date,
    a venue code, an echoed label) without naming fields, so it never verifies a link (Codex review on #1794).
    """
    reference = original.get('request_ref')
    if isinstance(reference, str) and len(reference) >= 16 and (reference in url or reference in (body or '')):
        return 'verified'
    return 'declared'


def _confirmed(evidence):
    """Whether a status read established that a sent change took effect (not only that it was answered)."""
    read_back = evidence.get('read_back') if isinstance(evidence.get('read_back'), dict) else {}
    return evidence.get('resolution') == 'applied' or read_back.get('outcome') == 'applied'


def _live(status, evidence):
    """Whether a dispatch record may still have changed something: not refused, not reconciled not-applied,
    and not read back as not in effect by a later status read (review on #1793)."""
    read_back = evidence.get('read_back') if isinstance(evidence.get('read_back'), dict) else {}
    return (status not in ('cancelled', 'rejected') and evidence.get('resolution') != 'not-applied'
            and read_back.get('outcome') != 'not-applied')


def compensation_view(db, receipt):
    """#1793: the derived compensation state of one ``api_dispatch`` record, or None when it has none.

    Never written on the original (design §1): ``compensated`` only when a linked compensation was sent and
    answered and a status read of the original itself then read it back not in effect, or when a ``verified`` linked compensation was confirmed applied by a status read
    (all of the original's amount, where amounts are checkable).  A compensation the service only answered is
    ``compensation-sent``: an HTTP answer is not a confirmed reversal (Codex review on #1794).  An unknown or
    failed compensation leaves the original in effect, and says so.
    """
    from .owner_roots import checkable_amount
    row = db.execute("SELECT status,detail FROM tool_events WHERE id=? AND tool='api_dispatch'", (receipt,)).fetchone()
    if row is None:
        return None
    original = json.loads(row['detail']).get('evidence') or {}
    rows = db.execute("SELECT id,status,detail,created FROM tool_events WHERE tool='api_dispatch' AND "
                      "json_extract(detail,'$.evidence.compensates')=? ORDER BY id", (receipt,)).fetchall()
    links = [(item['id'], item['status'], json.loads(item['detail']).get('evidence') or {}) for item in rows]
    sent_at = {item['id']: item['created'] for item in rows}
    read_back = original.get('read_back') if isinstance(original.get('read_back'), dict) else {}
    if not links:
        # A status read finding the original never took effect is its own outcome, not a reversal (Codex P1 on #1794).
        return None
    applied = [evidence for _id, status, evidence in links if status == 'observed' and _live(status, evidence)]
    # Codex P1 on #1794: only a snapshot taken no earlier than a sent compensation can show it reversed anything.
    first_sent = min((sent_at[ident] for ident, status, evidence in links
                      if status == 'observed' and _live(status, evidence)), default=None)
    read_at = read_back.get('at')
    verified = [evidence for evidence in applied if evidence.get('link') == 'verified' and _confirmed(evidence)]
    base = original.get('amount')
    if (read_back.get('outcome') == 'not-applied' and first_sent is not None
            and isinstance(read_at, (int, float)) and read_at >= first_sent):
        # A linked compensation was sent and answered, and the original itself now reads back as not in effect.
        state = 'compensated'
    elif verified:
        amounts = [evidence.get('amount') for evidence in verified]
        partial = (checkable_amount(base) and all(checkable_amount(amount) for amount in amounts)
                   and sum(Decimal(str(amount)) for amount in amounts) < Decimal(str(base)))
        state = 'partially-compensated' if partial else 'compensated'
    elif any(status == 'dispatching' for _id, status, _evidence in links):
        state = 'compensation-unknown'
    elif applied:
        state = 'compensation-sent'
    else:
        state = 'compensation-failed'
    return {'state': state, 'compensations': [{'receipt': ident, 'status': status, 'link': evidence.get('link')}
                                              for ident, status, evidence in links]}


class ApiError(ValueError):
    """A refusal with a stable ``code``; ``agent_runtime`` turns it into a ``ToolError``."""

    def __init__(self, message, code, requires=None, effect=None, executed=None, *, ran=None):
        super().__init__(message)
        self.code, self.requires, self.effect = code, requires, effect
        # #618 E1: ``False`` when the service answered that it did not execute the request
        # (``REFUSED_STATUSES``); ``agent_runtime.not_executed`` carries it to the call's record.
        self.executed = executed
        if ran is False:
            self.ran = False


# -- slots ----------------------------------------------------------------------------

def covers(hosts, host):
    """Whether a code-run set listing ``hosts`` covers ``host`` (``name[:port]``) (#1922).

    A bare host covers every port of that host, as sandbox-runtime's allowedDomains and
    ``CodeRunner._decide`` already let the run reach it; a host listed with a port covers only that port.
    """
    host = str(host or '').lower()
    return host in hosts or re.sub(r':\d{1,5}$', '', host) in hosts


def public_destination(store):
    """#1926: the test for text that is only a registered connection's own address, so never a secret.

    A run state holds whatever the owner's AI wrote, and Still cannot tell a token from other long text
    (#778).  It can tell this much: ``host[:port]``, with or without ``https://``, of a host the owner
    registered is where the connection goes, which the owner reviewed.  Nothing with a path, a query or
    user information qualifies.
    """
    try:
        rows = store.config(SLOTS_KEY, {})
    except Exception:
        rows = {}
    hosts = {str(host).lower() for row in (rows.values() if isinstance(rows, dict) else ()) if isinstance(row, dict)
             for host in (row.get('hosts') if isinstance(row.get('hosts'), (list, tuple)) else ())}

    def public(text):
        name = re.sub(r'^https?://', '', str(text).lower())
        return bool(hosts and HOST.fullmatch(name) and covers(hosts, name))

    public.hosts = frozenset(hosts)  # the redaction cache's key
    return public


def _normal_hosts(hosts):
    out = []
    for host in hosts if isinstance(hosts, (list, tuple)) else ():
        host = str(host or '').strip().lower()
        if not HOST.match(host) or host.startswith(('.', '-')):
            raise ApiError(f'허용 호스트 형식이 아닙니다: {host[:60]}', 'api_slot_invalid')
        if host not in out:
            out.append(host)
    if not 1 <= len(out) <= 8:
        raise ApiError('슬롯에는 허용 호스트가 1~8개 있어야 합니다.', 'api_slot_invalid')
    return out




#: Name suffixes that never denote a public destination.
PRIVATE_SUFFIXES = ('.local', '.localhost', '.internal', '.lan', '.home.arpa')


def public_host(host):
    """Whether ``host`` (``name[:port]``) names a public destination: no IP literal, localhost or private name."""
    name = re.sub(r':\d{1,5}$', '', str(host or '').strip().lower())
    try:
        ipaddress.ip_address(name.strip('[]'))
        return False
    except ValueError:
        pass
    return '.' in name and name != 'localhost' and not name.endswith(PRIVATE_SUFFIXES)


def code_set(value, hosts):
    """``{'fields', 'reads'}`` of a code-run secret set, normalized and validated against its hosts (#1380).

    #1445 part 3: the format is ``draft_formats.CodeValues``, the same model whose JSON Schema
    the AI reads, so the rules cannot drift from the format text.
    """
    from .draft_formats import CodeValues, FormatError, validate
    # #1445: a set's values reach code that may call its hosts; a local or private address
    # would let that code reach services on the owner's Mac (Still itself included).
    for host in hosts:
        if not public_host(host):
            raise ApiError(f'호스트 {host}: 내부 주소나 IP 주소는 쓸 수 없어요. 서비스의 공개 도메인을 주세요.',
                           'api_slot_invalid')
    try:
        checked = validate(CodeValues, value if isinstance(value, dict) else {}, hosts=list(hosts))
    except FormatError as exc:
        raise ApiError(str(exc), 'api_slot_invalid') from None
    out = {'fields': [item.model_dump() for item in checked.fields], 'reads': checked.reads}
    if checked.ledger_reads:
        # #1831: the owner-reviewed balance reads of an entrusted line's ledger, as data.
        out['ledger_reads'] = [item.model_dump() for item in checked.ledger_reads]
    if checked.balance_lookup:
        out['balance_lookup'] = checked.balance_lookup.model_dump()
    if checked.order_fields:
        # #1832: the owner-reviewed price and quantity fields of the set's orders, as data.
        out['order_fields'] = [item.model_dump() for item in checked.order_fields]
    return out


#: #1843: a masked value's placeholder as a code run sees it (``{{ENV}}``).
PLACEHOLDER = re.compile(r'\{\{[A-Za-z0-9_]+\}\}')


def env_name(set_name, field):
    """The environment variable a code run sees for one value of one secret set (#1380)."""
    return re.sub(r'[^A-Z0-9]', '_', set_name.upper()) + '_' + field


def slots(store, *, db=None):
    """The configured slots, validated; a malformed row is skipped, never repaired."""
    try:
        rows = store.config(SLOTS_KEY, {}) if db is None else store.config(SLOTS_KEY, {}, db=db)
    except Exception:
        return {}
    out = {}
    for name, slot in (rows.items() if isinstance(rows, dict) else ()):
        if not isinstance(name, str) or not NAME.match(name) or not isinstance(slot, dict):
            continue
        if not isinstance(slot.get('money', False), bool):
            continue
        if 'credential_ref' in slot:
            from .api_credentials import REFERENCE
            if not isinstance(slot['credential_ref'], str) or not REFERENCE.fullmatch(slot['credential_ref']):
                continue
        try:
            hosts = _normal_hosts(slot.get('hosts'))
        except ApiError:
            continue
        header = slot.get('header') if isinstance(slot.get('header'), str) and HEADER.match(slot['header']) else 'Authorization'
        subject = slot.get('subject') if isinstance(slot.get('subject'), dict) else None
        if subject is not None and not (isinstance(subject.get('field'), str) and isinstance(subject.get('value'), str)):
            subject = None
        max_age = slot.get('max_age_seconds')
        note = ' '.join(str(slot.get('note') or '').split())[:MAX_NOTE_CHARS]
        out[name] = {'note': note, 'name': name, 'hosts': hosts, 'header': header, 'money': slot.get('money', True),
                     'scheme': slot.get('scheme') if isinstance(slot.get('scheme'), str) else '',
                     'subject': subject, 'revision': int(slot.get('revision') or 1),
                     'max_age_seconds': max_age if isinstance(max_age, int) and 0 < max_age <= MAX_AGE_LIMIT else DEFAULT_MAX_AGE}
        if 'credential_ref' in slot:
            out[name]['credential_ref'] = slot['credential_ref']
        if 'registration_id' in slot:
            out[name]['registration_id'] = slot['registration_id']
        if slot.get('kind') == CODE_KIND:
            try:
                if 'credential_ref' not in slot or 'oauth' in slot:
                    raise ValueError
                out[name].update({'kind': CODE_KIND, **code_set(slot, hosts)})
            except (ApiError, ValueError):
                out.pop(name, None)
            continue
        if 'oauth' in slot:
            from .api_oauth import configuration
            try:
                out[name]['oauth'] = configuration(slot['oauth'])
                if not slot.get('credential_ref') or header != 'Authorization' or slot.get('scheme') != 'Bearer':
                    raise ValueError
                if 'token_cache' in slot:
                    out[name]['token_cache'] = dict(slot['token_cache'])
            except (ValueError, TypeError):
                out.pop(name, None)
    return out


def dispatch_slot_matches(slot, receipt):
    """A matching revision cannot carry a receipt across a slot recreation."""
    return (slot['revision'] == receipt.get('revision')
            and slot.get('registration_id') == receipt.get('registration_id'))


def save_slot(store, name, hosts, secret, *, header='Authorization', scheme='Bearer', subject_field=None,
              subject_value=None, max_age_seconds=None, note='', money=None, encrypted=False,
              _verify=None, _publish=None, oauth=None, code=None, _expected=None):
    """Register or replace one slot; returns its owner-readable summary (no secret).

    Host-only hooks let the contextual input path check a staged credential and
    commit its exact Settings receipt in the metadata transaction. Neither hook
    is a tool parameter. Verification publishes no slot and returns no payload.
    ``code`` (#1380) makes the slot a code-run secret set: ``{'fields', 'reads'}``
    with ``secret`` an encrypted ``{FIELD: value}`` mapping of exactly those fields.
    ``_expected`` (#1843, host-only) is the exact stored row a caller read kept values from: the
    metadata transaction publishes only while that row is still the stored one, so a set removed
    or re-saved in between is never brought back with the earlier values.
    """
    if not isinstance(name, str) or not NAME.match(name) or len(name) > 40:
        raise ApiError('슬롯 이름은 소문자·숫자·하이픈 40자 이하입니다.', 'api_slot_invalid')
    if code is not None:
        from .api_credentials import credential_values
        if oauth is not None or not encrypted or not isinstance(secret, dict):
            raise ApiError('코드 실행용 비밀값 묶음은 암호화된 입력 경로로만 저장합니다.', 'api_slot_invalid')
        code = code_set(code, _normal_hosts(hosts))
        if set(secret) != {item['name'] for item in code['fields']}:
            raise ApiError('입력한 값이 이 묶음의 항목과 맞지 않습니다.', 'api_slot_invalid')
        try:
            credential_values(secret)
        except ValueError:
            raise ApiError('각 값은 비어 있지 않은 4096자 이하 한 줄이어야 합니다.', 'api_slot_invalid') from None
    elif oauth is None:
        if not isinstance(secret, str) or not 8 <= len(secret.strip()) <= 4096 or any(ch in secret for ch in '\r\n'):
            raise ApiError('비밀값은 8자 이상 한 줄이어야 합니다.', 'api_slot_invalid')
        secret = secret.strip()
    else:
        from .api_credentials import credential_values
        from .api_oauth import configuration
        oauth = configuration(oauth)
        if not encrypted or not isinstance(secret, dict) or header != 'Authorization' or scheme != 'Bearer':
            raise ApiError('OAuth 연결은 암호화된 키 쌍과 Bearer 방식을 사용합니다.', 'api_slot_invalid')
        credential_values(secret)
    if not isinstance(header, str) or not HEADER.match(header):
        raise ApiError('헤더 이름 형식이 아닙니다.', 'api_slot_invalid')
    if not isinstance(scheme, str) or scheme and not HEADER.fullmatch(scheme):
        raise ApiError('인증 방식 이름 형식이 아닙니다.', 'api_slot_invalid')
    subject = None
    if subject_field or subject_value:
        if not (isinstance(subject_value, str) and subject_value):
            raise ApiError('대상 필드와 값은 함께 주세요.', 'api_slot_invalid')
        parse_path(subject_field)
        subject = {'field': subject_field, 'value': subject_value}
    if max_age_seconds is not None and not (isinstance(max_age_seconds, int) and 0 < max_age_seconds <= MAX_AGE_LIMIT):
        raise ApiError('최대 허용 경과 시간은 1초~31일입니다.', 'api_slot_invalid')
    rows = store.config(SLOTS_KEY, {})
    rows = rows if isinstance(rows, dict) else {}
    if name not in rows and len(rows) >= MAX_SLOTS:
        raise ApiError(f'슬롯은 {MAX_SLOTS}개까지입니다.', 'api_slot_invalid')
    previous = rows.get(name) if isinstance(rows.get(name), dict) else {}
    if _expected is not None:
        if not encrypted or not isinstance(_expected, dict) or not _expected.get('credential_ref'):
            raise ApiError('API 연결이 그사이 바뀌어 저장하지 않았습니다.', 'api_slot_changed')
        # The compare-and-swap below then holds the stored row to the one the kept values came from.
        previous = _expected
    if not isinstance(encrypted, bool) or previous.get('credential_ref') and not encrypted:
        raise ApiError('암호화된 API 인증 정보는 비밀 입력 경로로만 바꿀 수 있습니다.', 'api_slot_invalid')
    if (_verify is not None or _publish is not None) and not encrypted:
        raise ApiError('입력 확인은 암호화된 인증 정보에만 적용합니다.', 'api_slot_invalid')
    if money is not None and not isinstance(money, bool):
        raise ApiError('돈이 오갈 수 있는 연결인지 참 또는 거짓으로 표시하세요.', 'api_slot_invalid')
    if not isinstance(previous.get('money', False), bool):
        raise ApiError('기존 슬롯의 돈 표시를 확인할 수 없어 바꾸지 않았습니다.', 'api_slot_invalid')
    if previous.get('money') is True and money is False:
        raise ApiError('기존 돈 표시를 새 슬롯 등록으로 낮출 수 없습니다.', 'api_slot_invalid')
    # Missing legacy classification must not silently become nonpayment.
    money = previous.get('money', bool(previous)) if money is None else money
    note = ' '.join(str(note or '').split())
    private_values = [secret] if isinstance(secret, str) else list(secret.values())
    if len(note) > MAX_NOTE_CHARS or any(value in note for value in private_values):
        raise ApiError(f'API 설명은 {MAX_NOTE_CHARS}자 이하이고 비밀값을 담지 않아야 합니다.', 'api_slot_invalid')
    row = {'note': note, 'hosts': _normal_hosts(hosts), 'header': header, 'scheme': scheme or '', 'subject': subject, 'money': money,
           'revision': int(previous.get('revision') or 0) + 1, 'registration_id': secrets.token_hex(16), 'saved_at': time.time()}
    if max_age_seconds is not None:
        row['max_age_seconds'] = max_age_seconds
    if code is not None:
        row.update({'kind': CODE_KIND, **code})
    if oauth is not None:
        row['oauth'] = oauth
    if encrypted:
        from .api_credentials import ApiCredentials
        credentials = ApiCredentials(store)
        reference = credentials.stage(name, row, secret)
        candidate = {**row, 'name': name, 'credential_ref': reference,
                     'max_age_seconds': row.get('max_age_seconds', DEFAULT_MAX_AGE)}
        try:
            if _verify is not None:
                _verify(candidate)
            if oauth is not None and candidate.get('token_cache'):
                row['token_cache'] = candidate['token_cache']
            with store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                found = db.execute('SELECT value FROM config WHERE key=?', (SLOTS_KEY,)).fetchone()
                current = json.loads(found['value']) if found else {}
                current_config = {k: v for k, v in current.get(name, {}).items() if k != 'token_cache'}
                previous_config = {k: v for k, v in previous.items() if k != 'token_cache'}
                if current_config != previous_config or name not in current and len(current) >= MAX_SLOTS:
                    raise ApiError('API 연결이 그사이 바뀌어 저장하지 않았습니다.', 'api_slot_changed')
                db.execute('INSERT INTO config VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           (SLOTS_KEY, json.dumps({**current, name: {**row, 'credential_ref': reference}})))
                if _publish is not None:
                    _publish(db, candidate)
        except Exception:
            credentials.discard(reference)
            if candidate.get('token_cache'):
                credentials.discard(candidate['token_cache']['reference'])
            raise
        # A successful migration must not leave the old plaintext slot value.
        # If cleanup fails the new encrypted metadata remains published, so the
        # caller must not report that nothing changed or resume as fully ready.
        finish_slot_cleanup(store, name, reference, row['revision'])
    else:
        store.secret(SECRET_PREFIX + name, secret.strip())
        store.put(SLOTS_KEY, {**rows, name: row})
    return describe(slots(store)[name])


def finish_slot_cleanup(store, name, reference, revision):
    """Finish a published migration only while its exact revision is current.

    Reuse the config transaction and secret-file lock; a recovery receipt must
    never remove a later connection's legacy credential. No API call is replayed.
    """
    try:
        with store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            found = db.execute('SELECT value FROM config WHERE key=?', (SLOTS_KEY,)).fetchone()
            current = (json.loads(found['value']) if found else {}).get(name, {})
            if current.get('credential_ref') != reference or current.get('revision') != revision:
                raise ValueError('connection changed')
            store.remove_secret(SECRET_PREFIX + name)
    except Exception:
        raise ApiError('암호화된 연결은 저장됐지만 이전 인증 정보 정리를 마치지 못했습니다.',
                       'api_secret_cleanup_pending') from None


def remove_slot(store, name):
    # #258 (Codex review on #259): the slot's credential and run-state plaintexts are retired before its
    # metadata goes, so an unreadable credential (owner-held key unavailable) stops here with the slot - and
    # its credential reference - intact for a later retry.
    from .api_credentials import ApiCredentials, STATE_PREFIX
    previous_slot = slots(store).get(name)
    credentials = ApiCredentials(store)
    references = []
    if isinstance(previous_slot, dict):
        references.append(previous_slot.get('credential_ref'))
        cache = previous_slot.get('token_cache')
        # Codex review on #259: the OAuth token cache is a ciphertext of its own; it is checked here too.
        references.append(cache.get('reference') if isinstance(cache, dict) else None)
    for reference in (item for item in references if isinstance(item, str) and item):
        token = store.secret_items(reference).get(reference)
        if token:
            store.retire_secret_values(credentials.values({reference: token}))
    state = store.secret_items(STATE_PREFIX + name).get(STATE_PREFIX + name)
    if state:
        store.retire_secret_values(credentials._state_strings(state), origin='state')
    with store.db() as db:
        db.execute('BEGIN IMMEDIATE')
        found = db.execute('SELECT value FROM config WHERE key=?', (SLOTS_KEY,)).fetchone()
        rows = json.loads(found['value']) if found else {}
        rows = rows if isinstance(rows, dict) else {}
        previous = rows.pop(name, None)
        db.execute('INSERT INTO config VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                   (SLOTS_KEY, json.dumps(rows)))
    if isinstance(previous, dict) and previous.get('credential_ref'):
        from .api_credentials import ApiCredentials
        ApiCredentials(store).discard(previous['credential_ref'])
        if previous.get('token_cache'):
            ApiCredentials(store).discard(previous['token_cache']['reference'])
    from .api_credentials import ApiCredentials
    ApiCredentials(store).discard_state(name)  # #1380: a removed set keeps no run state; #258: its values retired
    from .procedures import ProcedureLibrary
    ProcedureLibrary(store).remove_slot(name)  # #1486: nor its function library
    return store.remove_secret(SECRET_PREFIX + name) or previous is not None


def secret_names(store, strict=False):
    """``QuickStore.secret`` keys of every configured slot, for the stored-secret redactor.

    ``strict`` (#819, the redaction cache): a configuration read that fails raises instead of reading as
    no slots, so the caller withholds rather than redacts without those slots' values.
    """
    try:
        rows = store.config(SLOTS_KEY, {})
    except Exception:
        if strict:
            raise
        return ()
    return tuple(SECRET_PREFIX + name for name in rows if isinstance(name, str) and NAME.match(name)) if isinstance(rows, dict) else ()


# Serialize misses too: concurrent judgments must not each read the Keychain.
_REDACTION_LOCK = threading.Lock()
#: #819: whether this thread's last ``encrypted_secret_values`` reads left a value undecrypted.
REDACTION_STATE = threading.local()
_REDACTION_REVISIONS = 4


def encrypted_credential_values(store):
    """#1265: the encrypted API credentials' values alone, without any run or check state's."""
    from .api_credentials import ApiCredentials, CredentialError, PREFIX
    reader = getattr(store, 'secret_items', None)
    records = reader(PREFIX) if callable(reader) else {}
    if not records:
        return ()
    credentials = ApiCredentials(store)
    try:
        cipher = credentials._cipher()
    except Exception:
        raise CredentialError() from None
    return tuple(credentials.values(records, cipher))


def encrypted_secret_values(store, *, fresh=False):
    """Encrypted slot values for the existing secret redaction boundary.

    An unreadable encrypted slot must not silently skip redaction. The caller
    withholds context until the owner-held key is available again.
    Response callers require a fresh read to detect key loss after dispatch.
    """
    from .api_credentials import ApiCredentials, CredentialError, PREFIX, STATE_PREFIX
    reader = getattr(store, 'secret_items', None)
    records = reader(PREFIX) if callable(reader) else {}
    # #972 review: a condition check's state exists without any API credential, so states are read either way.
    states = reader(STATE_PREFIX) if callable(reader) else {}
    if not records and not states:
        return ()
    with _REDACTION_LOCK:
        credentials = ApiCredentials(store)
        provider = getattr(store, 'api_slot_key', None)
        # Default providers are constructed per call; their type/account/service
        # identify the owner-held key. Injected providers keep object identity.
        identity = (type(credentials.key), credentials.key.location,
                    credentials.key.account, credentials.key.service) if provider is None else None
        cached = getattr(store, '_redaction_secret_values', None)
        if cached is None or cached[0] is not provider or cached[1] != identity:
            cached = (provider, identity, OrderedDict())
            store._redaction_secret_values = cached
        cache = cached[2]
        revision = (tuple(records.items()), tuple(states.items()))
        if not fresh and revision in cache:
            cache.move_to_end(revision)
            return cache[revision]
        try:
            cipher = credentials._cipher()
        except Exception:
            raise CredentialError() from None
        values = list(credentials.values(records, cipher))
        complete = True
        # Best effort per state (an unreadable one is skipped), but never memoize a
        # partial result: an unreadable state must be retried next pass.
        for token in states.values():
            try:
                values.extend(credentials._state_strings(token, cipher))
            except Exception:
                complete = False
        values = tuple(values)
        # #819: ``redaction_material`` caches by secrets revision; a partial result must not be kept there
        # either.  Per thread: another thread's read never clears this one's flag.
        REDACTION_STATE.partial = getattr(REDACTION_STATE, 'partial', False) or not complete
        if complete:
            cache[revision] = values
            if len(cache) > _REDACTION_REVISIONS:
                cache.popitem(last=False)
        return values


def describe(slot):
    """What the owner and the AI may see of a slot: never the value."""
    described = {'slot': slot['name'], 'hosts': list(slot['hosts']), 'note': slot['note'], 'subject_bound': slot['subject'] is not None,
                 'max_age_seconds': slot['max_age_seconds'], 'money': slot.get('money', False)}
    if slot.get('kind') == CODE_KIND:
        # #1380: the names a code run sees and the owner-reviewed reads; never a value.
        described.update({'kind': CODE_KIND, 'reads': list(slot['reads']),
                          'env': {env_name(slot['name'], item['name']): item['use'] for item in slot['fields']}})
        if slot.get('ledger_reads'):
            described['ledger_reads'] = [f"GET {read['host']}{read['path']}" for read in slot['ledger_reads']]
        if lookup := slot.get('balance_lookup'):
            described['balance_lookup'] = f"GET {lookup['host']}{lookup['path']}"
        if slot.get('order_fields'):
            described['order_fields'] = [order_text(order) for order in slot['order_fields']]
    return described


def order_text(order):
    """#1832: one reviewed order map as the owner and the AI read it."""
    return f"{order['method']} {order['host']}{order['path']}: price {order['price']} x quantity {order['quantity']}"


#: The current-context line naming the registered slots (names and hosts only).
CONTEXT_LINE = 'API slots (api_request; Still inserts the credential, never shown): '
#: #983: code-run secret sets have their own line, headed for the tool that uses them.  Listed under
#: the api_request header, a worker sent a set through api_request until each call was refused.
CODE_RUN_LINE = 'Code-run secret sets (code_run secrets, not api_request; Still inserts the values, never shown): '
#: Every current-context line ``context_line`` writes, for readers that take them out whole.
CONTEXT_LINE_PREFIXES = (CONTEXT_LINE, CODE_RUN_LINE)


def context_line(store, connections=None):
    """The context lines naming the registered and connection slots and their hosts, or None.

    True API slots are listed after ``CONTEXT_LINE`` and code-run secret sets after ``CODE_RUN_LINE``
    (#983), one line each; a kind with nothing registered has no line."""
    listed = {**(connections or {}), **slots(store)}
    if not listed:
        return None
    library = None
    if any(slot.get('kind') == CODE_KIND for slot in listed.values()) and callable(getattr(store, 'db', None)):
        from .procedures import ProcedureLibrary
        try:
            library = ProcedureLibrary(store)
        except Exception:
            library = None
    def entry(name, slot):
        text = f"{name} ({', '.join(slot['hosts'])}{': ' + slot['note'] if slot['note'] else ''})"
        if slot.get('kind') != CODE_KIND:
            return text
        # Live 2026-10-14: a worker read a set's setup note ("reads only, orders blocked", written before
        # #1456) as the rule and refused an owner's order.  The note is the AI's description at setup;
        # what Still enforces is stated next to it.
        # #1504 (live again): the worker still believed such a note and told the owner orders were not
        # supported.  A setup-time description goes stale when what Still enforces changes, so a
        # worker reads only what Still states; the note stays for the owner.
        text = f"{name} ({', '.join(slot['hosts'])})"
        # #1380: a code-run secret set: environment names and owner-reviewed reads, for code_run only.
        env = ', '.join(f"{env_name(name, item['name'])} [{item['use']}]" for item in slot['fields'])
        # The AI was told it may keep a token in the state, never that one was there: its own code signed in
        # again and the service refused the second token within a minute.
        from .api_credentials import ApiCredentials
        held = ApiCredentials(store).state_names(name, slot)
        env += f"; {env_name(name, 'STATE_FILE')} now holds: {', '.join(held)}" if held else ''
        reads = f"; reviewed reads: {', '.join(slot['reads'])}" if slot['reads'] else ''
        # #1566: an add-only redraft keeps the stored values only with the same money flag.
        if slot.get('ledger_reads'):
            # #1831: a line run's GET here is copied by Still for the line's ledger.
            reads += '; ledger reads: ' + ', '.join(f"GET {read['host']}{read['path']}" for read in slot['ledger_reads'])
        if slot.get('order_fields'):
            # #1832: Still computes these orders' amount itself for a standing delegation's amount limit.
            reads += '; order amount from: ' + ', '.join(order_text(order) for order in slot['order_fields'])
        reads += f"; money: {'true' if slot.get('money') else 'false'}"
        # #1486: the functions saved from earlier requests that this set's runs can import.
        saved = library.listing(name) if library is not None else ''
        return (f"{text} [code_run secrets only: {env}{reads}; any other request to these hosts (an order, a change) "
                f"is sent once after the owner approves that exact request, or under current owner-enabled payment autonomy{'; ' + saved if saved else ''}]")
    lines = []
    for header, code in ((CONTEXT_LINE, False), (CODE_RUN_LINE, True)):
        entries = [entry(name, slot) for name, slot in sorted(listed.items()) if (slot.get('kind') == CODE_KIND) == code]
        if entries:
            lines.append(header + '; '.join(entries))
    return '\n'.join(lines)


def effective_effect(method, declared):
    """The effect Still applies: the declaration, never lower than the method implies."""
    declared = declared if declared in EFFECT_ORDER else 'mutate'
    floor = 'read' if str(method or 'GET').upper() in READ_METHODS else 'mutate'
    return max(declared, floor, key=EFFECT_ORDER.index)


# -- RFC 9535 JSONPath subset -----------------------------------------------------------

MISSING = object()
WILDCARD = object()
_SEGMENT = re.compile(r'\.([A-Za-z_][A-Za-z0-9_-]*)|\[(\*|\d{1,6})\]')


def parse_path(path):
    if not isinstance(path, str) or not path.startswith('$') or len(path) > MAX_PATH_CHARS:
        raise ApiError(f'필드 경로는 $로 시작하는 JSONPath여야 합니다: {str(path)[:60]}', 'api_path_invalid')
    segments, pos, rest = [], 0, path[1:]
    while pos < len(rest):
        match = _SEGMENT.match(rest, pos)
        if not match:
            raise ApiError(f'지원하는 JSONPath는 $, .이름, [번호], [*]입니다: {path[:60]}', 'api_path_invalid')
        name, index = match.groups()
        segments.append(name if name is not None else (WILDCARD if index == '*' else int(index)))
        pos = match.end()
    return segments


def select(data, path):
    """Every value ``path`` reaches; ``MISSING`` where a branch has no such member."""
    values = [data]
    for segment in parse_path(path):
        out = []
        for value in values:
            if value is MISSING:
                out.append(MISSING)
            elif segment is WILDCARD:
                members = value if isinstance(value, list) else list(value.values()) if isinstance(value, dict) else None
                out.extend(members if members is not None else [MISSING])
            elif isinstance(segment, int):
                out.append(value[segment] if isinstance(value, list) and segment < len(value) else MISSING)
            else:
                out.append(value[segment] if isinstance(value, dict) and segment in value else MISSING)
        values = out
    return values


_NUMBER = re.compile(r'^-?\d+(\.\d+)?([eE][-+]?\d+)?$')


def cap_account_of(slot, check_request=None):
    """#1849 (D11): the account a request's loss caps are judged on: the one set a code-run request goes through
    (``check_request[0]``, None when it goes through several: every capped delegation takes it in), else the set."""
    return check_request[0] if check_request is not None else slot['name']


def order_amount(candidates, method, host, path, body, query=''):
    """#1832 (D3 B): the amount one state-changing request carries, computed only from what is sent, or None.

    ``candidates`` are the secret sets (or slots) the request may go through.  When one of them has an
    owner-reviewed order map (``order_fields``) for exactly this method, host and path, the amount is the sent
    body's price times its quantity, each read at its mapped path as exactly one number (price at least 0,
    quantity above 0).  A body that does not match the map that way, or a request two sets could map, gives
    None: the order is not covered by a delegation's amount limit (fail closed).  Without a map the #1709 rule
    stands (``owner_roots.action_amount``).  Nothing the AI declares is read; an ``amount`` beside a mapped
    price and quantity is ignored.  Generic: the map is data, and code names no field, site or provider (C16).
    """
    from .owner_roots import action_amount, checkable_amount
    candidates = [slot for slot in candidates or () if isinstance(slot, dict)]
    # #1923: ``host`` may be ``(destination, set host)``: a map on a bare set host covers every port of it.
    hosts = set(host) if isinstance(host, (tuple, list, set, frozenset)) else {host}
    maps = [order for slot in candidates for order in slot.get('order_fields') or ()
            if order.get('method') == method and order.get('host') in hosts and order.get('path') == path]
    if maps and (len(maps) != 1 or len(candidates) != 1):
        return None
    # #1849: the body is read once, strictly, on both branches (``_order_body``): a repeated key, a key repeated after
    # case or Unicode folding, or a query key colliding with a body or mapped key gives no amount.
    body = _order_body(body, query, _mapped_keys(maps[0]) if maps else set())
    if body is _UNREADABLE:
        return None
    if not maps:
        return action_amount(body)
    if not isinstance(body, dict):
        return None

    def one(path):
        try:
            found = select(body, path)
        except ApiError:
            return None
        if len(found) != 1 or found[0] is MISSING:
            return None
        return decimal_of(found[0])
    price, quantity = one(maps[0]['price']), one(maps[0]['quantity'])
    if price is None or quantity is None or price < 0 or quantity <= 0:
        return None
    try:
        amount = float(price * quantity)
    except (OverflowError, InvalidOperation):
        return None
    return amount if checkable_amount(amount) else None


def decimal_of(value):
    """An exact ``Decimal`` of a JSON number or numeric string, else None (bools are not numbers)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            return None
        return number if number.is_finite() else None
    if isinstance(value, str) and _NUMBER.match(value.strip()):
        return Decimal(value.strip())
    return None


def time_of(value):
    """An aware UTC datetime of an RFC 3339 string or epoch seconds/milliseconds; None otherwise.

    A time without an offset is ambiguous and is not believed.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        seconds = value / 1000 if value > 1e12 else value
        try:
            return datetime.fromtimestamp(seconds, timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    return None


def _reported_time_quantum(source, data, read_exact=None):
    """The service's timestamp resolution in seconds, when it reports one."""
    if source == 'header:last-modified':
        return Decimal(1)
    if not source.startswith('field:'):
        return None
    path = source.removeprefix('field:')
    value, = (value for value in select(data, path) if value is not MISSING)
    if isinstance(value, (int, float)):
        digits = 3 if value > 1e12 else 0  # Same epoch units as time_of.
        if isinstance(value, float):
            if read_exact is None:
                return None
            # JSON's default float decoder loses trailing zeroes, including .000.
            try:
                exact, = (v for v in select(read_exact(), path) if v is not MISSING)
            except (InvalidOperation, ValueError):
                return None
            if not isinstance(exact, Decimal) or float(exact) != value:
                return None
            digits += max(0, -exact.as_tuple().exponent)
    else:
        stamp = re.fullmatch(r'\d{4}-?\d{2}-?\d{2}.\d{2}:?\d{2}:?\d{2}(?:[.,](\d+))?(?:Z|[+-]\d{2}(?::?\d{2})?)',
                             value.strip())
        if stamp is None:
            return None
        digits = len(stamp[1] or '')
    return Decimal(1).scaleb(-min(digits, 6))  # datetime resolves microseconds.


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z') if moment else None


def content_digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()[:32]


def _json_list(text, label):
    if text in (None, ''):
        return []
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        raise ApiError(f'{label}는 JSON 목록이어야 합니다.', 'api_argument_invalid') from None
    if not isinstance(value, list) or len(value) > MAX_CHECKS:
        raise ApiError(f'{label}는 {MAX_CHECKS}개 이하의 JSON 목록이어야 합니다.', 'api_argument_invalid')
    return value


def _unique_keys(pairs, *, folded=False):
    """``json.loads`` hook refusing a repeated key: Python keeps the last one, a provider may keep the first.

    ``folded`` (#1849, the order map's amount): keys equal after Unicode NFKC normalisation and case folding
    count as repeated too (``qty`` and ``QTY``), since a provider may match keys that way.
    """
    result, seen = {}, set()
    for key, value in pairs:
        name = _fold(key) if folded else key
        if key in result or name in seen:
            raise ValueError('duplicate key')
        seen.add(name)
        result[key] = value
    return result


def _folded_keys(value, depth=0):
    """Every key of a parsed body at any depth, folded (``_fold``)."""
    if depth > 64:
        return set()
    if isinstance(value, dict):
        return {_fold(key) for key in value}.union(*(_folded_keys(member, depth + 1) for member in value.values()))
    if isinstance(value, list):
        return set().union(*(_folded_keys(member, depth + 1) for member in value))
    return set()


def _mapped_keys(order):
    """The folded last member names of an order map's price and quantity paths."""
    names = set()
    for field in ('price', 'quantity'):
        try:
            segments = [segment for segment in parse_path(order[field]) if isinstance(segment, str)]
        except (ApiError, KeyError, TypeError):
            continue
        if segments:
            names.add(_fold(segments[-1]))
    return names


def _fold(key):
    if not isinstance(key, str):
        return key
    return unicodedata.normalize('NFKC', unicodedata.normalize('NFKC', key).casefold())


#: ``_order_body``'s answer for a body (or query) whose amount Still cannot read unambiguously.
_UNREADABLE = object()


def _order_body(body, query, mapped):
    """#1849: the sent body as the amount is read from it, or ``_UNREADABLE``.

    The body is read with a repeated key refused at any depth, keys that differ only by case or Unicode form counted
    as repeated (``_unique_folded_keys``): Python keeps the last of two, a provider may act on the first or match keys
    case-insensitively, so the amount Still checks could differ from the order sent.  A provider may also read an
    order field from the query: a query key that folds equal to any body key or to a ``mapped`` key, whole or by its
    first bracket or dot segment (``order[price]``, ``price[]``, ``order.price``), gives no amount either, and so does
    any query with a digit anywhere, in a key or a value (the query is split on ``&`` and ``;``).  A body that is not JSON (form-encoded, say) is returned as it was sent; it carries no amount.
    """
    if isinstance(body, (str, bytes)):
        try:
            body = json.loads(body, object_pairs_hook=_unique_folded_keys)
        except (TypeError, ValueError, RecursionError):
            return _UNREADABLE
    elif not _folded_unique(body):
        return _UNREADABLE
    if query:
        from .owner_roots import _carries_number
        if isinstance(query, bytes):
            query = query.decode('utf-8', 'replace')
        # #1849 review: a digit anywhere in the query (a key, a value, a value carrying JSON or a word with a number
        # in it), as sent or once percent-decoded and NFKC-normalized, may be what the provider acts on: no amount.
        if any(re.search(r'\d', unicodedata.normalize('NFKC', text))
               for text in (str(query), unquote_plus(str(query)))):
            return _UNREADABLE
        sent = set()
        # #1849 review: a provider may split the query on ``;`` as well as ``&``; both are read as separators.
        pairs = [pair for piece in re.split(r'[&;]', str(query)) for pair in parse_qsl(piece, keep_blank_values=True)]
        for key, value in pairs:
            # A number sent in the query may be the quantity or price the provider acts on: the order map gives
            # no amount, and without a map the #1709 rule holds (anything else sent that is a number: no amount).
            if _carries_number(value):
                return _UNREADABLE
            sent.add(_fold(key))
            sent.add(_fold(re.split(r'[\[.]', key, maxsplit=1)[0]))
        if sent & (_folded_keys(body) | set(mapped)):
            return _UNREADABLE
    return body


def _unique_folded_keys(pairs):
    return _unique_keys(pairs, folded=True)


def _folded_unique(value, depth=0):
    """#1849: an already parsed body has no two keys equal after NFKC and case folding, at any depth."""
    if depth > 64:
        return False
    if isinstance(value, dict):
        names = [_fold(key) for key in value]
        return len(set(names)) == len(names) and all(_folded_unique(member, depth + 1) for member in value.values())
    if isinstance(value, list):
        return all(_folded_unique(member, depth + 1) for member in value)
    return True


def body_refusal(rules, method, path, query, body):
    """The reason a slot's ``write_body_refuse`` rule refuses this mutation, or None (#502).

    A rule is ``(method, path_pattern, key_path, reason)``: the exact JSON body that would be sent may
    not hold ``key_path`` (any value, null included).  A body that cannot be checked - not JSON, not an
    object, or with a repeated key at any depth - is refused too, and the field may not be set through a
    query parameter either (some provider APIs read body fields from the query string).
    """
    for allowed, pattern, keys, reason in rules or ():
        if method != allowed or not re.fullmatch(pattern, path):
            continue
        if any(keys[-1] in name.split('.') for name, _value in parse_qsl(query, keep_blank_values=True)):
            return reason
        if body is None:
            continue
        try:
            value = json.loads(body, object_pairs_hook=_unique_keys)
        except (TypeError, ValueError, RecursionError):
            return reason
        if not isinstance(value, dict):
            return reason
        for key in keys:
            if not isinstance(value, dict) or key not in value:
                break
            value = value[key]
        else:
            return reason
    return None


def provenance(data, *, status, headers, retrieved_at, as_of_field=None, max_age_seconds=DEFAULT_MAX_AGE,
               checks=(), required_fields=(), live=False):
    """Reference time, freshness, completeness and Still-derived values of one response.

    ``derived`` holds only what Still computed from the raw data (an exact
    decimal sum compared with a reported total); the raw data is never
    rewritten.  ``live`` (#1329) is a slot that reads the owner's own records
    from the provider's live API: with no reference time asked for or sent,
    the response is those records as they are at retrieval.
    """
    as_of, as_of_source = None, 'unknown'
    if as_of_field:
        values = [value for value in select(data, as_of_field) if value is not MISSING]
        as_of = time_of(values[0]) if len(values) == 1 else None
        as_of_source = f'field:{as_of_field}' if as_of else f'field-unreadable:{as_of_field}'
    if as_of is None and headers.get('last-modified'):
        try:
            modified = email.utils.parsedate_to_datetime(headers['last-modified'])
        except (TypeError, ValueError):
            modified = None
        if modified is not None and modified.tzinfo is not None:
            as_of, as_of_source = modified.astimezone(timezone.utc), 'header:last-modified'
    if as_of is None and live and not as_of_field:
        as_of, as_of_source = retrieved_at, 'live-record'
    age = None
    if as_of is not None and (as_of - retrieved_at).total_seconds() > CLOCK_SKEW:
        as_of, as_of_source = None, 'future-time-not-believed'
    if as_of is not None:
        age = max(0, int((retrieved_at - as_of).total_seconds()))
    freshness = 'unknown' if age is None else ('fresh' if age <= max_age_seconds else 'stale')
    missing = []
    for path in required_fields:
        if not isinstance(path, str):
            raise ApiError('required_fields는 JSONPath 문자열 목록입니다.', 'api_argument_invalid')
        values = select(data, path)
        if not values or any(value is MISSING or value is None for value in values):
            missing.append(path)
    derived = []
    for check in checks:
        if not isinstance(check, dict) or set(check) != {'sum', 'equals'}:
            raise ApiError('checks 항목은 {"sum": 경로, "equals": 경로}입니다.', 'api_argument_invalid')
        parts = [decimal_of(value) for value in select(data, check['sum'])]
        reported = [decimal_of(value) for value in select(data, check['equals'])]
        row = {'expression': f"sum({check['sum']})", 'compared_to': check['equals']}
        if not parts or None in parts or len(reported) != 1 or reported[0] is None:
            row.update({'matches': None, 'reason': 'missing-or-not-a-number'})
            missing.append(check['sum'] if not parts or None in parts else check['equals'])
        else:
            total = sum(parts, Decimal(0))
            row.update({'value': str(total), 'reported': str(reported[0]), 'matches': total == reported[0],
                        'difference': str(total - reported[0])})
        derived.append(row)
    inconsistent = any(row.get('matches') is False for row in derived)
    partial = status == 206 or bool(missing)
    completeness = 'inconsistent' if inconsistent else ('partial' if partial else 'complete')
    return {'retrieved_at': _iso(retrieved_at), 'as_of': _iso(as_of), 'as_of_source': as_of_source,
            'age_seconds': age, 'max_age_seconds': max_age_seconds, 'freshness': freshness,
            'completeness': completeness, 'missing_fields': list(dict.fromkeys(missing))[:MAX_CHECKS],
            'derived': derived, 'content_digest': content_digest(data)}


# -- transport --------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A credential is bound to its hosts: a redirect is answered as the 3xx it is."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def http_request(method, url, headers, body, timeout):
    """``(status, lower-cased headers, body bytes)`` of one request, bounded; the default transport."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        response = urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        data = response.read(MAX_RESPONSE_BYTES + 1)
        status = getattr(response, 'status', None) or response.code
        return status, {key.lower(): value for key, value in response.headers.items()}, data


#: Statuses that say the service did not carry out the request: authentication and authorization
#: refusals, and (#432) a request refused as invalid (400), against a changed version (412) or as
#: unprocessable (422).  A refused change is settled as rejected, not unknown; anything else stays unknown.
#: #618 E1: and a conflict with the target's current state (409, RFC 9110 §15.5.10) or a rate limit
#: (429, RFC 6585 §4): neither applies the request (Stripe treats both as not executed).  Each
#: such refusal is recorded ``executed: false`` and classified ``none``.
REFUSED_STATUSES = frozenset({400, 401, 403, 409, 412, 422, 429})
#: #432: the most of a provider's own error reason handed back to the AI.
MAX_PROVIDER_REASON_CHARS = 400


def provider_reason(raw, private, secret):
    """The provider's own words for a refused call, bounded and redacted, or ''.

    The AI corrects its request from this reason (#432): an error that says
    only its status leaves the AI nothing to go on. JSON error bodies (Google's
    ``error.message`` and ``error.errors[].reason``, OAuth's ``error`` and
    ``error_description``, a top-level ``message``) come back as those fields;
    any other body as a short excerpt.
    """
    text = (raw or b'')[:MAX_RESPONSE_BYTES].decode('utf-8', 'replace')
    try:
        data, _ = scrub_json(text, private, short_substrings=(secret,), allow_text=True)
    except (ValueError, RecursionError):
        return ''
    parts = []
    if isinstance(data, dict):
        error = data.get('error')
        if isinstance(error, dict):
            parts.append(error.get('message'))
            parts.extend(row.get('reason') for row in error.get('errors') or () if isinstance(row, dict))
        else:
            parts.extend((error, data.get('error_description')))
        parts.append(data.get('message'))
        parts = [part for part in dict.fromkeys(parts) if isinstance(part, str) and part.strip()]
    elif isinstance(data, str):
        parts = [data]
    elif data is not None:
        parts = [json.dumps(data, ensure_ascii=False)]
    reason = ' '.join(' / '.join(parts).split())
    if not reason:
        return ''
    return reason if len(reason) <= MAX_PROVIDER_REASON_CHARS else reason[:MAX_PROVIDER_REASON_CHARS - 1] + '…'


def _loopback(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_GROUPED_NUMBER = re.compile(r'[+-]?\d+(?:\.\d+){2,}(?:[eE][+-]?\d+)?')
_NORMALIZABLE_NUMBER = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?')
_NUMERIC_SEPARATORS = re.compile(r"[,\s_'’]|(?<=\d)-(?=\d)")


def _numeric_forms(text):
    compact = _NUMERIC_SEPARATORS.sub('', text)
    if _GROUPED_NUMBER.fullmatch(compact):
        compact = compact.replace('.', '')
    if not _NORMALIZABLE_NUMBER.fullmatch(compact):
        return None, ()
    number = Decimal(compact)
    mantissa = compact.lower().partition('e')[0]
    forms = {text, compact, mantissa.replace('.', '')}
    # Bound fixed-point expansion of short lexemes with arbitrary exponents.
    if abs(number.adjusted()) > 16_384 or number.as_tuple().exponent < -16_384:
        raise InvalidOperation
    fixed = format(number, 'f')
    forms.update((fixed, fixed.replace('.', '')))
    return number, forms


def protected_number_checker(secrets, *, min_substring_chars=1, redact=None):
    """Match credentials in numeric values and strings, including their exact decimal forms.

    A caller can require a whole form match for short credentials so an account
    code like "01" doesn't hide an unrelated balance like 10123.
    """
    private = {secret for secret in secrets if secret}
    numbers = set()
    for secret in private:
        try:
            number, _ = _numeric_forms(secret)
        except InvalidOperation:
            continue
        if number is not None:
            numbers.add(number)
    substrings = tuple(secret for secret in private if len(secret) >= min_substring_chars)

    def contains(value, *, numeric_lexeme=False):
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            return False
        try:
            text = str(value)
            number, forms = _numeric_forms(text)
        except InvalidOperation:
            return True
        if number is None and not numeric_lexeme:
            return False
        return (
            number in numbers or any(form in private or any(secret in form for secret in substrings)
                                     or (redact is not None and redact(form) != form) for form in forms or (text,))
        )

    return contains


LEDGER_PROTECTED_NUMBER = 'ledger_observation_protected_number'


def scrub_json(text, secrets, *, short_substrings=(), parse_float=float, allow_text=False,
               redact_unknown=False):
    """Decode host data and withhold credential echoes before any consumer can use it."""
    from .bounded_execution import SECRET_PATTERN

    private = {secret for secret in secrets if isinstance(secret, str) and secret}
    substrings = {secret for secret in private if len(secret) >= _min_redacted_chars()}
    substrings.update(secret for secret in short_substrings if secret)
    ordered = sorted(private, key=lambda s: (-len(s), s))
    patterns = [re.escape(secret) if secret in substrings else rf'(?<!\w){re.escape(secret)}(?!\w)'
                for secret in ordered]
    pattern = re.compile('|'.join(patterns)) if patterns else None
    protected_number = protected_number_checker(private, min_substring_chars=_min_redacted_chars())
    withheld = '<redacted>' if redact_unknown else '[redacted]'
    hidden_number = object()
    codes = []

    def decode_number(lexeme, convert):
        # Check the original digits before float conversion can round them away.
        return hidden_number if protected_number(lexeme, numeric_lexeme=True) else convert(lexeme)

    def clean(value):
        if value is hidden_number or protected_number(value):
            if not codes:
                codes.append(LEDGER_PROTECTED_NUMBER)
            return None
        if isinstance(value, str):
            if value in private or (redact_unknown and SECRET_PATTERN.search(value)):
                return withheld
            if _NUMBER.fullmatch(value.strip()):
                return value
            return pattern.sub(withheld, value) if pattern else value
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            cleaned = {}
            for key, item in value.items():
                shown_key = clean(key)
                shown_item = clean(item)
                if (redact_unknown and isinstance(shown_item, str)
                        and SECRET_PATTERN.search(json.dumps({key: item}, ensure_ascii=False))):
                    shown_item = withheld
                cleaned[withheld if shown_key is None else shown_key] = shown_item
            if len(cleaned) != len(value):
                raise ValueError('Redacted JSON members collide.')
            return cleaned
        if isinstance(value, bool) and json.dumps(value) in private:
            return withheld
        return value

    try:
        data = json.loads(text, parse_int=lambda lexeme: decode_number(lexeme, int),
                          parse_float=lambda lexeme: decode_number(lexeme, parse_float),
                          parse_constant=lambda lexeme: decode_number(lexeme, float)) if text.strip() else None
    except json.JSONDecodeError:
        if not allow_text:
            raise
        data = text
    return clean(data), codes


def _transient(exc):
    return isinstance(exc, (TimeoutError, ConnectionError, urllib.error.URLError)) or \
        (isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError))


def refuse_in_work_mode(store, url=None):
    """#208 review: ``ApiError('work_mode')`` while work mode is on; nothing has been sent.

    #209: a request to a declared intranet ``url`` may go out in work mode.
    """
    from . import intranet, work_mode
    refused = work_mode.refusal(store, 'api_request', intranet.destination(url) if url is not None else None)
    if refused:
        raise ApiError(refused, 'work_mode')


def intranet_addresses(store, url, resolver):
    """#209: the checked addresses of ``url`` when its destination is a declared intranet host, else None.

    A declared host may resolve to private-use space, never to this Mac,
    link-local or a metadata address (``intranet.address_admitted``); any such
    answer refuses the request unsent (#284 review).
    """
    from . import intranet
    found = intranet.destination(url)
    if found is None or not intranet.declared(store, *found):
        return None
    try:
        records = resolver(found[0], found[1], type=socket.SOCK_STREAM, timeout=TIMEOUT)
    except (OSError, ValueError, TimeoutError):
        raise ApiError('API 주소를 확인하지 못해 보내지 않았습니다.', 'api_host_not_allowed') from None
    addresses = []
    for record in records or ():
        try:
            address = ipaddress.ip_address(str(record[4][0]).split('%')[0])
        except (ValueError, IndexError, TypeError):
            address = None
        if address is None or not intranet.address_admitted(address):
            raise ApiError('사내 주소가 이 컴퓨터나 메타데이터 주소로 연결되어 보내지 않았습니다.', 'api_host_not_allowed')
        if str(address) not in addresses:
            addresses.append(str(address))
    if not addresses:
        raise ApiError('API 주소를 확인하지 못해 보내지 않았습니다.', 'api_host_not_allowed')
    return addresses


class _PinnedConnection(http.client.HTTPSConnection):
    """An HTTPS connection to one checked address, verified for the URL's own host name (#209)."""

    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self):
        raw = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class _PinnedPlainConnection(http.client.HTTPConnection):
    def __init__(self, host, port, address, timeout):
        super().__init__(host, port, timeout=timeout)
        self._address = address

    def connect(self):
        self.sock = socket.create_connection((self._address, self.port), self.timeout)


def pinned_http_request(method, url, headers, body, timeout, addresses):
    """``http_request`` connected to an address ``intranet_addresses`` checked: no second resolution, no proxy."""
    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    path = urlunsplit(('', '', parts.path or '/', parts.query, ''))
    kind = _PinnedConnection if parts.scheme == 'https' else _PinnedPlainConnection
    last = None
    for address in addresses:
        connection = kind(parts.hostname, port, address, timeout)
        try:
            connection.connect()
        except OSError as exc:
            connection.close()
            last = exc
            continue
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read(MAX_RESPONSE_BYTES + 1)
            return response.status, {key.lower(): value for key, value in response.getheaders()}, data
        finally:
            connection.close()
    raise last or OSError('no address')


def _work_mode_guarded(store, transport, resolver=None, pins=None):
    """``transport`` that asks work mode first, so every request (OAuth token, probe, call) is refused unsent.

    #209 (#284 review): a request to a declared intranet host goes only to an
    address ``intranet_addresses`` checked, which ``pins`` may already hold
    for ``url``; the production transport connects to exactly that address.
    """
    from .local_tools import _bounded_system_resolver
    resolver = resolver or _bounded_system_resolver
    pins = {} if pins is None else pins

    def send(method, url, headers, body, timeout):
        refuse_in_work_mode(store, url)
        addresses = (pins() if callable(pins) else pins).pop(url, None) or intranet_addresses(store, url, resolver)
        if addresses is not None and transport is http_request:
            return pinned_http_request(method, url, headers, body, timeout, addresses)
        return transport(method, url, headers, body, timeout)
    return send


class ApiRequests:
    """One Work's authenticated API calls.  ``approvals`` has ``consume(binding)``/``request(binding, text)``."""

    def __init__(self, store, work_id, *, approvals=None, transport=None, clock=time.time, sleep=time.sleep,
                 connections=None, resolver=None, ledger=None, reconcile=None):
        self.store, self.work_id, self.approvals = store, work_id, approvals
        from .local_tools import _bounded_system_resolver
        #: #209: resolves a declared intranet host before its request (a test seam).
        self.resolver = resolver or _bounded_system_resolver
        #: #209: ``{url: addresses}`` a call checked before handing off, for the transport to connect to.
        self._local = threading.local()
        self.transport = _work_mode_guarded(store, transport or http_request, self.resolver, lambda: self._pins)
        self.clock, self.sleep = clock, sleep
        #: CONN-API: ``() -> {name: slot}`` of Still-held connections (``connection_slots.build``).
        self.connections = connections
        self.ledger, self.reconcile = ledger, reconcile

    @property
    def _pins(self):
        if not hasattr(self._local, 'pins'):
            self._local.pins = {}
        return self._local.pins

    @property
    def _payment_ticket(self):
        return getattr(self._local, 'payment_ticket', None)

    @_payment_ticket.setter
    def _payment_ticket(self, ticket):
        self._local.payment_ticket = ticket

    def slots(self):
        """Owner-registered slots, plus Still-held connections; an owner slot of the same name wins."""
        try:
            held = self.connections() if callable(self.connections) else {}
        except Exception:
            held = {}
        return {**(held if isinstance(held, dict) else {}), **slots(self.store)}

    def _target(self, slot, url):
        parts = urlsplit(str(url or '').strip())
        host = (parts.hostname or '').lower()
        if parts.username or parts.password or not host:
            raise ApiError('주소에 사용자 정보 없이 호스트가 있어야 합니다.', 'api_host_not_allowed')
        if parts.scheme != 'https' and not (parts.scheme == 'http' and _loopback(host)):
            raise ApiError('API 주소는 https여야 합니다(이 컴퓨터 안의 주소만 http 허용).', 'api_host_not_allowed')
        try:
            port = parts.port
        except ValueError:
            raise ApiError('주소의 포트를 확인하세요.', 'api_host_not_allowed') from None
        named = f'{host}:{port}' if port else host
        # #1922: a code-run set's bare host covers every port, as the sandbox lets the run reach it.
        if not (covers(slot['hosts'], named) if slot.get('kind') == CODE_KIND else named in slot['hosts']):
            raise ApiError(f"슬롯 '{slot['name']}'은 {', '.join(slot['hosts'])}에만 보낼 수 있어 보내지 않았습니다.",
                           'api_host_not_allowed')
        # CONN-API: a connection's token reaches only its own provider API on a shared host.
        paths = slot.get('paths')
        if paths:
            # Review P3: no dot segment or encoded separator may walk out of the prefix.
            from urllib.parse import unquote
            decoded = unquote(parts.path or '/')
            if any(segment in ('.', '..') for segment in decoded.split('/')) or '\\' in decoded or decoded != unquote(decoded) \
                    or '%2f' in (parts.path or '').lower() or '%5c' in (parts.path or '').lower():
                raise ApiError(f"연결 '{slot['name']}'의 경로를 확인할 수 없어 보내지 않았습니다.", 'api_host_not_allowed')
        if paths and not any((parts.path or '/').startswith(prefix) for prefix in paths):
            raise ApiError(f"연결 '{slot['name']}'은 {', '.join(paths)} 경로에만 쓸 수 있어 보내지 않았습니다.",
                           'api_host_not_allowed')
        return parts, named

    def _approve(self, slot, method, url, body, effect, named, path, binding, note='', compensates=None,
                 check_request=None, protective=None):
        """Find the owner's approval of exactly this call, or request it and refuse; the reservation spends it."""
        from .browser_session import binding_digest, action_input_safe
        if not action_input_safe(self.store, {'connection': slot['name'], 'url': url, 'body': body or ''}):
            raise ApiError('실행 내용을 비밀값 없이 온전히 확인할 수 없어 승인을 요청하지 않았습니다.',
                           'api_approval_unrepresentable')
        approvals = self.approvals
        query = urlsplit(url).query
        sent = ' '.join(part for part in (f'?{query}' if query else '', str(body or '')) if part)
        label = f"{method} {path} {sent} → {named} ({slot['name']}, {effect})"
        if compensates is not None:
            # #1793: the owner sees which earlier request this one reverses (the link is the AI's claim).
            label += f" [AI가 영수증 {compensates}의 되돌리기로 연결한 요청]"
        if note:
            # #953: the AI's plain words first; the exact request below is what is approved.
            from .code_run import APPROVAL_EXACT_LABEL
            from .current_context import redact_known_secrets
            label = f"{redact_known_secrets(self.store, note)}\n\n{APPROVAL_EXACT_LABEL} {label}"
        if len(label) > 8000:
            raise ApiError('실행 내용을 비밀값 없이 온전히 확인할 수 없어 승인을 요청하지 않았습니다.',
                           'api_approval_unrepresentable')
        mode = getattr(approvals, 'payment_autonomy', None)
        scope = {'capability': slot['name'], 'amount': order_amount([slot], method, named, path, body, query)}
        if protective:
            scope['cap_exception'] = (protective['account'], protective['delegation'])
        ticket = mode(binding, label, **scope) if callable(mode) else None
        if protective and not ticket:
            from .messages import msg
            raise ApiError(msg('lines.refused_protective_payment'), 'payment_autonomy_changed', ran=False)
        self._payment_ticket = (binding, label, ticket, scope) if ticket else None
        exact = not ticket and self._exact_step_ready(binding, 'payment')
        if ticket or exact:
            return binding_digest(binding)[:32], bool(exact)
        unattended = getattr(approvals, 'unattended', None)
        if not note and not (callable(unattended) and unattended()):
            # #953: a run that cannot ask the owner keeps its own refusal (#619) from request().
            from .code_run import APPROVAL_NOTE_REQUIRED
            raise ApiError(APPROVAL_NOTE_REQUIRED, 'approval_note_required')
        if approvals is not None:
            # #1849 review: while a loss cap holds on the request's account, the card names it: the same account the
            # gate judges (``cap_account_of``; a request through several sets has none known, so every capped
            # delegation's cap is named).
            cap_text = getattr(approvals, 'cap_text', None)
            held = cap_text(cap_account_of(slot, check_request)) if callable(cap_text) else ''
            approvals.request(binding, f'{label}\n\n{held}' if held else label)
        raise ApiError(APPROVAL_TEXT, 'approval_required', requires='api-step-approval')

    def _offer_unknown_loss(self, binding, slot, method, url, body):
        """Offer only the exact request that was refused, with readable non-secret input."""
        from .browser_session import action_input_safe
        from .code_run import APPROVAL_EXACT_LABEL, APPROVAL_CONTENT_LABEL
        from .messages import msg
        offer = getattr(self.approvals, 'request_unknown_loss', None)
        if not callable(offer) or not action_input_safe(self.store, [slot['name'], url, body or '']):
            return
        label = f"{msg('owner_roots.exact_unknown_order')}\n\n{APPROVAL_EXACT_LABEL} {method} {url}"
        if body:
            label += f"\n{APPROVAL_CONTENT_LABEL} {body}"
        if len(label) <= 8000:
            offer(binding, label)

    def _attempt_key(self, key, replay_keys):
        """#1203 review: a retry after an authoritative not-applied gets its own Idempotency-Key.

        A service that keeps each key's result would answer the original key with the original
        failure instead of trying again.  The request digest still fences replay; only the attempt
        key changes, once per earlier attempt the service reported not applied.
        """
        from .agent_runtime import external_effect_events
        with self.store.db() as db:
            observed, pending = external_effect_events(self.store, self.work_id, db=db)
            keys = replay_keys(db, [*observed, *pending])
        attempts = sum(1 for _, receipt in observed if receipt.get('input_digest') in keys
                       and receipt.get('resolution') == 'not-applied' and receipt.get('read_digest'))
        if not attempts:
            return key
        return hashlib.sha256(f'{key}|attempt-{attempts + 1}'.encode()).hexdigest()[:32]

    def _effect_identities(self, slot, method, url, body):
        """Use the request root for new claims and recognize all roots in the effect scope."""
        from .browser_session import keyed_step_binding, step_binding
        from .agent_runtime import WorkLedger, effect_record_ids
        if callable(getattr(self.approvals, 'api_effect_evidence', None)):
            # A host-managed check keeps its own receipt ID across runs.
            root = self.work_id
        else:
            with self.store.db() as db:
                try:
                    root = WorkLedger.request_chain(db, self.work_id)[-1]['id']
                except ValueError:
                    raise ApiError('현재 작업을 확인할 수 없어 실행하지 않았습니다.', 'api_work_inactive') from None

        def digest(work_id, slot_name):
            binding = step_binding(work_id, 'api_dispatch', '', json.dumps([slot_name, method, url]), argument=body or '')
            return keyed_step_binding(self.store, binding)['digest']

        def replay_keys(db, receipts):
            # Use the historical slot names as well, even if a slot was removed.
            # They label the credential registration, not the HTTP request.
            names = {row['identity'] for _, row in receipts
                     if row.get('kind') == 'api-slot' and isinstance(row.get('identity'), str)}
            if not names:
                return set()
            return {digest(work_id, name) for work_id in effect_record_ids(db, self.work_id) for name in names}

        return digest(root, slot['name']), replay_keys

    def _exact_step_ready(self, binding, effect):
        from .self_set_writes import scoped_binding
        ready = getattr(self.approvals, 'exact_step_ready', None)
        return callable(ready) and ready(binding if effect == 'payment' else scoped_binding(binding))

    def _current_effect_run(self, db):
        from .agent_runtime import WorkLedger, effect_work_chain, work_stop_requested
        current = getattr(self.approvals, 'api_effect_current', None)
        # #1101: an unreadable Work relation (``request_chain``/``EffectAncestryError``) is the same
        # typed refusal on every caller: the guard, the pre-dispatch recheck and reconciliation.
        try:
            chain = WorkLedger.request_chain(db, self.work_id)
            inactive = (not ws.is_active(chain[0]['status']) or any(ws.is_active(work['status']) for work in chain[1:])
                        or any(work_stop_requested(self.store, work['id']) for work in effect_work_chain(db, self.work_id))
                        or self.ledger is not None and (chain[0]['status'] != 'running' or self.ledger.lapse(db=db))
                        or callable(current) and not current())
        except ValueError:
            raise ApiError('현재 작업을 확인할 수 없어 실행하지 않았습니다.', 'api_work_inactive', ran=False) from None
        if inactive:
            raise ApiError('중단되었거나 실행 중이 아닌 작업이라 요청을 보내지 않았습니다.', 'api_work_inactive', ran=False)
        return chain

    def _effect_run_current(self):
        try:
            with self.store.db() as db:
                self._current_effect_run(db)
        except ApiError:
            return False
        return True

    def _effect_root(self, db, binding, slot, amount, **kwargs):
        """#1793: the authority this call acts under (``effect_root`` of the owner's surface), or None."""
        hook = getattr(self.approvals, 'effect_root', None)
        if binding is None or not callable(hook):
            return None
        return hook(binding, capability=slot['name'], amount=amount, db=db, **kwargs)

    def _compensation_check(self, db, compensation, acting, slot):
        """#1793: refuse a linked compensation the design does not allow; else ``(link, original's root)``.

        Reads the original's own record by its receipt id, whichever Work wrote it (design §3), and the
        compensations already linked to it in every Work.  The link adds no authority: the call still passes
        every gate an unlinked call does; this only refuses more, and never edits the original.
        """
        from . import owner_roots as roots
        receipt = compensation['receipt']

        def refuse(code, reason=''):
            raise ApiError(COMPENSATION_TEXT[code].format(receipt=receipt, reason=reason), code, ran=False)

        row = db.execute("SELECT status,detail FROM tool_events WHERE id=? AND tool='api_dispatch'", (receipt,)).fetchone()
        original = (json.loads(row['detail']).get('evidence') or {}) if row is not None else {}
        if row is None or row['status'] not in ('observed', 'rejected'):
            # Not found, or still a claim (sent with no settled outcome, R2/U3): reconcile it first.
            refuse(roots.COMPENSATION_TARGET_UNKNOWN)
        read_back = original.get('read_back') if isinstance(original.get('read_back'), dict) else {}
        if not _live(row['status'], original) or read_back.get('outcome') == 'not-applied':
            refuse(roots.COMPENSATION_TARGET_NOT_APPLIED)
        # Who may link (design §2): the owner's own typed Work acts with the owner's own standing (rule 3);
        # any other run only under its own standing root, and only for an effect placed under that root.
        if acting is None:
            refuse(roots.COMPENSATION_OUTSIDE_ROOT, 'root_ended')
        if not acting.get('owner_typed'):
            reason = acting.get('refused') or roots.compensation_refusal(
                acting.get('object'), original.get('root'), acting.get('now'), roots.effect_kind('api_request'),
                slot['name'], compensation['amount'])
            if reason:
                refuse(roots.COMPENSATION_OUTSIDE_ROOT, reason)
        # A contraction of the original (rule 2): the same slot, host and effect, never a compensation of a
        # compensation, and no more than the original's amount where both are checkable.
        base, amount = original.get('amount'), compensation['amount']
        if (original.get('compensates') is not None or original.get('kind') != 'api-slot'
                or original.get('identity') != slot['name'] or original.get('host') != compensation['host']
                # Codex P1 on #1794: the same registration, as reconciliation requires; a slot saved again
                # (another account's credentials on the same host) never reverses the old account's change.
                or not dispatch_slot_matches(slot, original)
                or original.get('effect') != compensation['effect']
                or roots.checkable_amount(base) and roots.checkable_amount(amount) and amount > base):
            refuse(roots.COMPENSATION_NOT_CONTRACTION)
        # C8 across Works: one live compensation per original, or partial ones within its amount.
        live = [evidence.get('amount') for status, evidence in (
            (item['status'], json.loads(item['detail']).get('evidence') or {}) for item in db.execute(
                "SELECT status,detail FROM tool_events WHERE tool='api_dispatch' "
                "AND json_extract(detail,'$.evidence.compensates')=?", (receipt,))) if _live(status, evidence)]
        if live:
            if not (roots.checkable_amount(base) and roots.checkable_amount(amount)
                    and all(roots.checkable_amount(value) for value in live)):
                refuse(roots.COMPENSATION_EXISTS)
            if sum(Decimal(str(value)) for value in (*live, amount)) > Decimal(str(base)):
                refuse(roots.COMPENSATION_NOT_CONTRACTION)
        return compensation_link(original, compensation['url'], compensation['body']), original.get('root')

    def _effect_guard(self, slot, identity, replay_keys, **kwargs):
        """``_guard_and_reserve``, then (committed or rolled back) the latches its gate noted (#1832).

        A standing delegation's loss cap reached inside the reservation's transaction is latched and told once
        that transaction has ended, so a refused dispatch still leaves a durable latch (Codex P1 on #1845).
        """
        try:
            return self._guard_and_reserve(slot, identity, replay_keys, **kwargs)
        except ApiError as exc:
            if not getattr(exc, 'refusal_code', None):
                mark_refusal(exc)
            raise
        finally:
            flush = getattr(self.approvals, 'flush_cap_trips', None)
            if callable(flush):
                flush()

    def _guard_and_reserve(self, slot, identity, replay_keys, *, method=None, effect=None, destination=None,
                           request_ref=None, approved_next=False, check_request=None, binding=None, amount=None,
                           compensation=None, protective_request=None, spend=None):
        """Recheck current authority and atomically reserve an exact dispatch.

        The preflight (no method) also refuses replay before requesting payment
        approval. Reservation is after credentials/currentness and immediately
        before transport. A crash after reservation is conservatively unknown.
        ``spend`` is the binding of the owner's exact approval: spent in this transaction, so a refusal spends nothing.
        """
        from .agent_runtime import (EFFECT_REHEARSAL, EFFECT_ROUTE_TEXT, TARGET_API, current_effect_call_ref,
                                    effect_mutation_refusal, effect_target, external_effect_events, line_rehearsal, not_run)
        from .messages import msg
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            effect_evidence = getattr(self.approvals, 'api_effect_evidence', None)
            if callable(effect_evidence):
                evidence = effect_evidence(db, effect, check_request)
                receipt_id = self.work_id
            else:
                evidence = {}
                receipt_id = self._current_effect_run(db)[-1]['id']
            self._require_current_slot(slot)
            target = effect_target(TARGET_API, slot['name'], slot.get('hosts') or ())
            dispatches = external_effect_events(self.store, self.work_id, db=db)
            refusal = effect_mutation_refusal(db, self.store, self.work_id, target,
                                             replay_keys=replay_keys(db, [*dispatches[0], *dispatches[1]]),
                                             dispatches=dispatches, approved_next=approved_next,
                                             logical_action=evidence.get('logical_action_digest'))
            if refusal == 'effect_unknown':
                raise ApiError(UNKNOWN_EFFECT_TEXT, 'effect_unknown', effect='unknown', ran=False)
            if refusal == 'effect_replayed':
                raise ApiError('이미 보낸 API 동작이라 반복 실행하지 않았습니다. 기존 결과와 남은 일을 확인하세요.',
                               'api_effect_replayed', ran=False)
            if refusal:
                raise ApiError(EFFECT_ROUTE_TEXT, refusal, ran=False)
            # #1274: a line in rehearsal records the change instead of sending it, before any approval is asked.
            if line_rehearsal(db, self.work_id):
                raise ApiError(msg('lines.rehearsal_not_sent'), EFFECT_REHEARSAL, ran=False)
            # #1849 (D11): a standing delegation's reached (or unmeasurable) loss cap pauses every state change sent
            # through its account, mutate and payment alike, whatever Work sends it; the owner's own typed Work
            # excepted (the hook says).  The account is the one set the request goes through; a request through
            # several sets has none known, and every capped delegation applies (fail closed).  The owner's exact
            # per-action approval of this request (``approved_next``: consumed at the dispatch, issued at the
            # preflight) is the owner's own act and passes; an autonomy ticket never sets it.  An attended Work's
            # preflight leaves the cap to the approval gate after it, which asks the owner for exactly this request;
            # the dispatch is judged again either way.
            protective = None
            cap_scope = {}
            if protective_request is not None:
                protective = self._protective_order(db, slot, protective_request, amount)
                cap_scope['cap_exception'] = (protective['account'], protective['delegation'])
            account_caps = getattr(self.approvals, 'account_cap_refusal', None)
            unattended = getattr(self.approvals, 'unattended', None)
            asks = method is None and callable(unattended) and not unattended()
            if callable(account_caps) and not approved_next and not asks:
                reason = account_caps(cap_account_of(slot, check_request), db, request=check_request, **cap_scope)
                if reason:
                    raise ApiError(reason, 'payment_autonomy_changed', ran=False)
            acting = self._effect_root(db, binding, slot, amount, **cap_scope)
            link = self._compensation_check(db, compensation, acting, slot) if compensation is not None else None
            if method is None:
                return protective
            # #208 review: asked in the reservation's own transaction, so work mode switched on
            # before it reserves nothing (the switch's write waits for this transaction).
            try:
                refuse_in_work_mode(self.store, f'https://{destination}' if destination else None)
            except ApiError as exc:
                raise not_run(exc)
            authorization = self._payment_ticket
            receipt = None
            if authorization:
                ticket_binding, label, ticket, scope = authorization
                try:
                    receipt = self.approvals.payment_autonomy(ticket_binding, label, ticket=ticket,
                                                              dispatch=not protective, db=db, **scope)
                except ValueError as exc:
                    raise ApiError(str(exc), 'payment_autonomy_changed', ran=False) from None
            elif spend is not None:
                try:
                    spent = self.approvals.consume(spend, db)
                except ValueError as exc:
                    raise ApiError(str(exc), exc.code, ran=False) from None
                if not spent:
                    raise ApiError(APPROVAL_TEXT, 'approval_required', ran=False)
            # #1793: every claim records the authority it was sent under (design §1): the payment gate's root,
            # a per-action approval, the owner's own typed Work, or the run's own standing root.
            from .browser_session import keyed_step_binding
            from .owner_roots import APPROVAL_PREFIX, checkable_amount
            if isinstance(receipt, dict) and receipt.get('root'):
                root = receipt['root']
            elif approved_next and binding is not None:
                root = APPROVAL_PREFIX + keyed_step_binding(self.store, binding)['digest'][:32]
            else:
                root = (acting or {}).get('root')
            detail = {'scope': 'api', 'evidence': {**evidence, 'engine': 'agentos', 'kind': 'api-slot',
                      'identity': slot['name'], 'operation': method, 'effect': effect, 'host': destination,
                      'input_digest': identity, 'revision': slot['revision'], 'registration_id': slot.get('registration_id'),
                      'work_id': self.work_id,
                      'call_ref': current_effect_call_ref(), 'request_ref': request_ref,
                      'root': root, 'amount': amount if checkable_amount(amount) else None}}
            if protective:
                detail['evidence'].update(protective_order=protective['id'],
                                          protective_observation=protective_request[2])
            if compensation is not None:
                detail['evidence'].update(compensates=compensation['receipt'], compensation_of_root=link[1],
                                          link=link[0], reason_ref=compensation['reason_ref'])
            status = 'claimed' if protective else 'dispatching'
            return db.execute('INSERT INTO tool_events(job_id,tool,status,detail,created) VALUES (?,?,?,?,?)',
                              (receipt_id, 'api_dispatch', status, json.dumps(detail), self.clock())).lastrowid

    def _require_current_slot(self, slot):
        from .api_credentials import fingerprint
        name = slot['name']
        current = self.slots().get(name)
        if current is None or fingerprint(name, current) != fingerprint(name, slot):
            raise ApiError('API 연결이 바뀌어 요청을 보내지 않았습니다.', 'needs_setup',
                           requires=f'api-slot:{name}', ran=False)

    def _protective_order(self, db, slot, request, amount, *, claim=None):
        from .api_credentials import fingerprint
        from .messages import msg
        validate = getattr(self.approvals, 'api_protective_order', None)
        if not callable(validate):
            raise ApiError(msg('lines.refused_protective_unavailable'), 'protective_unavailable', ran=False)
        order_id, exact, _observation = request
        return validate(db, (order_id, slot['name'], fingerprint(slot['name'], slot), exact), amount, claim=claim)

    def _claim_protective_order(self, slot, request, amount, claim):
        """Reserve the confirmation once before it can be handed off."""
        from .protective_orders import consume
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._current_effect_run(db)
            self._require_current_slot(slot)
            order = self._protective_order(db, slot, request, amount)
            consume(db, order, claim)

    def _handoff_protective_order(self, slot, request, amount, claim):
        """Serialize hand-off with the owner's stops and revocations."""
        from .messages import msg
        try:
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                self._current_effect_run(db)
                self._require_current_slot(slot)
                self._protective_order(db, slot, request, amount, claim=claim)
                # At this transition the claim is committed to sending. Only claims still waiting
                # for hand-off can be cancelled. An interruption from here leaves the outcome unknown.
                if not db.execute(
                        "UPDATE tool_events SET status='dispatching' "
                        "WHERE id=? AND tool='api_dispatch' AND status='claimed'", (claim,)).rowcount:
                    raise ApiError(msg('lines.refused_protective_unavailable'), 'protective_unavailable', ran=False)
                binding, label, ticket, scope = self._payment_ticket
                return self.approvals.payment_autonomy(binding, label, ticket=ticket, dispatch=True, db=db,
                                                       protective_observation=request[2], **scope)
        except ApiError:
            raise
        except ValueError as exc:
            raise ApiError(str(exc), 'payment_autonomy_changed', ran=False) from None

    def _release_effect(self, claim, *, protective=False):
        """Release the pre-transport reservation, retaining any linked protective claim."""
        if claim is None:
            return
        with self.store.db() as db:
            if protective:
                from .protective_orders import cancel_claims
                db.execute('BEGIN IMMEDIATE')
                cancel_claims(db, claim=claim)
            db.execute("DELETE FROM tool_events WHERE id=? AND tool='api_dispatch' AND status=?",
                       (claim, 'claimed' if protective else 'dispatching'))

    def _settle_effect(self, claim, status, response_status):
        try:
            if claim is not None:
                with self.store.db() as db:
                    db.execute('BEGIN IMMEDIATE')
                    row = db.execute("SELECT detail FROM tool_events WHERE id=? AND tool='api_dispatch' AND status='dispatching'", (claim,)).fetchone()
                    if row is None:
                        raise ApiError('API 실행 기록을 확인할 수 없어 결과를 확정하지 않았습니다.', 'effect_unknown', effect='unknown')
                    detail = json.loads(row['detail'])
                    detail['evidence']['response_status'] = response_status
                    db.execute('UPDATE tool_events SET status=?,detail=? WHERE id=?', (status, json.dumps(detail), claim))
        except Exception:
            raise ApiError(UNKNOWN_EFFECT_TEXT, 'effect_unknown', effect='unknown') from None

    def _line_sent_receipt(self, receipt):
        """#1273: a sent receipt of another row of this Work's line, as the line's account names it, or None.

        Only for a read-back: it settles nothing and releases nothing, and the slot, host, request-reference
        and current-run checks below apply to it the same way.
        """
        from .agent_runtime import WorkLedger, classify_effect_rows, effect_rows
        from .preparations import line_effect_record_ids, line_of_works
        with self.store.db() as db:
            try:
                line_id = line_of_works(db, WorkLedger.request_chain(db, self.work_id))
            except ValueError:
                return None
            if not line_id:
                return None
            works, checks = line_effect_record_ids(db, line_id)
            observed, _ = classify_effect_rows(effect_rows(db, [*works, *checks]))
        return dict(observed).get(receipt)

    def _linkable_receipt(self, receipt):
        """#1793: ``(status, evidence)`` of another Work's ``api_dispatch`` record this Work may read back, or None.

        Exactly the Works that may link a compensation to it (design §2): the owner's own typed Work, or a run
        whose own standing root is the root the claim was placed under.  Settlement still needs the same
        authoritative read, request reference, slot and host as for the Work's own claim.
        """
        from . import owner_roots as roots
        from .browser_session import step_binding
        with self.store.db() as db:
            row = db.execute("SELECT status,detail FROM tool_events WHERE id=? AND tool='api_dispatch' "
                             "AND status IN ('dispatching','observed')", (receipt,)).fetchone()
            if row is None:
                return None
            evidence = json.loads(row['detail']).get('evidence') or {}
            if not isinstance(evidence.get('identity'), str):
                return None
            # Codex P2 on #1794: checked with the claim's own recorded amount, so a root with an amount limit
            # that covered the claim recognizes it.
            acting = self._effect_root(db, step_binding(self.work_id, 'api_request', '', 'reconcile'),
                                       {'name': evidence['identity']}, evidence.get('amount')) or {}
        root = acting.get('object')
        if acting.get('owner_typed') or (root and roots.same_root(root.get('id'), evidence.get('root'))):
            return row['status'], evidence
        return None

    def _reconcile_dispatch(self, slot, receipt, ref_field, data, record, quantum):
        """Settle only the claim the authoritative response identifies, under the current epoch."""
        from .agent_runtime import external_effect_events
        from .api_credentials import fingerprint
        if (self.ledger is None or not callable(self.reconcile) or record['status'] != 200
                or record['freshness'] != 'fresh' or record['completeness'] != 'complete'
                or record['age_seconds'] is None):
            return False
        observed, pending = external_effect_events(self.store, self.work_id)
        claim = dict(pending).get(receipt)
        # #1273: a dispatch already observed sent may have an outcome the service settles later (accepted,
        # pending, under review).  The same status read records what it read back on that receipt, beside
        # its status; it never changes the receipt's resolution, so it never releases a replay hold.
        sent = claim is None and (dict(observed).get(receipt) or self._line_sent_receipt(receipt))
        if claim is None and not sent:
            # #1793 (Codex P2 on #1794): a compensation's original may be another Work's.  A Work that may link
            # to it may also read it back: settle it while unknown, or record a read-back once it was sent.
            linked = self._linkable_receipt(receipt)
            if linked is not None:
                if linked[0] == 'dispatching':
                    claim = linked[1]
                else:
                    sent = linked[1]
        # #1793 (Codex P2 on #1794): a receipt reconciled applied may still be read back later (a compensation
        # reversed it); as for any read-back, its resolution and replay hold stay as they are.
        if sent and sent.get('resolution') in (None, 'applied'):
            claim = sent
        else:
            sent = None
        # #1446: a claim with a service-visible request reference (an Idempotency-Key) is matched by it, as
        # payment APIs reconcile.  A code-run claim has none: the sandbox's request carried no key Still
        # set.  It is matched as an order API without a client order id is: by the dispatched request
        # itself (``request``, redacted and bounded when its run ended), which the judgment compares with
        # the records the service returns.  Only Still's own status read (``code_status_read``) passes no
        # reference field; an ``api_request`` read must still name one.
        reference = claim.get('request_ref') if claim else None
        if reference:
            matched = ref_field is not None and list(select(data, ref_field)) == [reference]
        else:
            reference = claim.get('request') if claim else None
            matched = ref_field is None and isinstance(reference, str) and bool(reference)
        if (not claim or not matched
                or claim.get('kind') != 'api-slot' or claim.get('identity') != slot['name']
                or claim.get('host') != record['source']['host'] or not dispatch_slot_matches(slot, claim)):
            return False
        # Outside-content provenance applies before this read (or judgment) can carry authority.
        self.store.mark_outside_content(self.work_id, {'operation': 'api_request', 'category': 'owner-api'})
        proof = json.dumps(data, ensure_ascii=False)
        # #1101: a read that came back after the Work stopped still returns its result; the claim stays
        # unknown, and no judgment is spent on a Work that can no longer settle it.
        if len(proof) > 12000 or not self._effect_run_current():
            return False
        resolution = self.reconcile(self.work_id, reference, proof,
                                    source=record['source'], operation=claim['operation'])
        if resolution not in ('applied', 'not-applied') and not (sent and resolution == 'unknown'):
            return False
        as_of = time_of(record['as_of'])
        if as_of is None:
            return False
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            try:
                self._current_effect_run(db)
            except ApiError:
                return False
            current = self.slots().get(slot['name'])
            if current is None or fingerprint(slot['name'], current) != fingerprint(slot['name'], slot):
                return False
            row = db.execute("SELECT detail,created FROM tool_events WHERE id=? AND tool='api_dispatch' AND status=?",
                             (receipt, 'observed' if sent else 'dispatching')).fetchone()
            if row is None:
                return False
            detail = json.loads(row['detail'])
            if detail.get('evidence') != claim:
                return False
            # A status from the bucket containing the dispatch can describe its outcome.
            dispatched = Decimal(str(row['created']))
            if quantum is not None:
                dispatched = dispatched.quantize(quantum, rounding=ROUND_FLOOR)
            if Decimal(str(as_of.timestamp())) < dispatched:
                return False
            if sent:
                # A snapshot older than the read-back already recorded never replaces it (#1273 review).
                previous = detail['evidence'].get('read_back')
                if isinstance(previous, dict) and as_of.timestamp() < float(previous.get('at') or 0):
                    return False
                detail['evidence']['read_back'] = {'outcome': resolution, 'read_digest': record['content_digest'],
                                                   'at': float(as_of.timestamp())}
            else:
                detail['evidence'].update(resolution=resolution, read_digest=record['content_digest'])
            db.execute("UPDATE tool_events SET status='observed',detail=? WHERE id=?", (json.dumps(detail), receipt))
        return True

    def record_request(self, claim, text):
        """#1446: keep a code-run claim's dispatched request, already redacted, as its reconciliation reference.

        Written once, on a claim that has neither a request reference nor a recorded request.  It changes
        no status, so it never settles or releases anything on its own.
        """
        # A cut request could match another record, so a longer one is not kept and its claim stays held.
        if claim is None or not isinstance(text, str) or not text or len(text) > MAX_RECORDED_REQUEST_CHARS:
            return
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT detail FROM tool_events WHERE id=? AND tool='api_dispatch'", (claim,)).fetchone()
            if row is None:
                return
            detail = json.loads(row['detail'])
            evidence = detail.get('evidence')
            if not isinstance(evidence, dict) or evidence.get('request_ref') or evidence.get('request'):
                return
            evidence['request'] = text
            db.execute('UPDATE tool_events SET detail=? WHERE id=?', (json.dumps(detail), claim))

    def code_status_read(self, slot, receipt, url, headers, *, host, extra_values=(), covering=()):
        """#1446: Still's own copy of a code run's status GET, to reconcile that run's set's unknown claim.

        The sandbox shows Still each request, never its response, so a code run's own read cannot
        settle anything.  Still sends the same GET itself (``headers`` as the run sent them, with each
        masked value filled in as the sandbox fills it for this set's hosts), to the claim's own set and
        host only, and reads the answer as ``api_request`` reads a status GET: redacted, with
        provenance, then ``_reconcile_dispatch`` under the current Work and slot.  The response is
        the service's records at retrieval (``live``), since Still asked for it just now.  Returns
        whether the claim was settled; nothing is returned to the run or the AI but that outcome.

        ``host`` is the set's host the run's request went under, as its receipt names it: a set's bare
        host covers every port of it, as in the sandbox (``CodeRunner._decide``).  The GET goes only
        to addresses the sandbox would also reach: a declared intranet host's checked addresses, else
        public addresses only, pinned for the connection (#1446 review).  ``covering`` is every other set the
        run named on that host: the sandbox filled their masked values for it as well, so Still does too.
        """
        read = self.code_own_read(slot, url, headers, host=host, extra_values=extra_values, covering=covering)
        if read is None:
            return False
        data, record = read
        quantum = _reported_time_quantum(record['as_of_source'], data)
        return self._reconcile_dispatch(slot, int(receipt), None, data, record, quantum)

    def code_balance_lookup(self, slot, *, eligible=lambda: True):
        """Run one owner-reviewed GET with the connection's current, host-held credentials."""
        from .api_credentials import ApiCredentials
        lookup = slot.get('balance_lookup')
        if not lookup:
            return None
        self._require_balance_eligible(slot, eligible)
        values, _finish = ApiCredentials(self.store).resolve(slot['name'], slot)
        in_code = {'{{' + env_name(slot['name'], item['name']) + '}}': values[item['name']]
                   for item in slot['fields'] if item['use'] == 'in_code'}
        if any('{{' in value and value not in in_code for value in lookup['params'].values()):
            raise ApiError('The reviewed balance query refers to an unavailable connection field.',
                           'ledger_candidate_query_fields')
        query = urlencode({key: in_code.get(value, value) for key, value in lookup['params'].items()})
        url = urlunsplit(('https', lookup['host'], lookup['path'], query, ''))
        headers = [(header, ' '.join(part for part in (recipe['scheme'], values[recipe['field']]) if part))
                   for header, recipe in lookup['headers'].items()]
        private = tuple(values.values())
        if exchange := lookup.get('exchange'):
            token = self._balance_exchange(slot, exchange, values, eligible)
            headers.append((exchange['header'], ' '.join(part for part in (exchange['scheme'], token) if part)))
            private += (token,)
        if not headers and not any(value in in_code for value in lookup['params'].values()):
            raise ApiError('The reviewed balance lookup has no connection credential.',
                           'ledger_candidate_credentials')
        endpoint = {key: lookup[key] for key in ('host', 'path', 'params')}
        return self._read_ledger_sample(slot, url, headers, endpoint, private, eligible)

    def _require_balance_eligible(self, slot, eligible):
        if not eligible():
            raise ApiError('The line no longer qualifies for a balance read.', 'ledger_candidate_ineligible')
        self._require_current_slot(slot)

    def _balance_exchange(self, slot, exchange, values, eligible):
        """Stage one reviewed JSON token read. The response token stays in this call."""
        from .api_credentials import credential_values

        def refuse():
            raise ApiError('The reviewed balance credential exchange did not return a usable token.',
                           'ledger_exchange_unavailable')

        method, target = exchange['read'].split(' ', 1)
        if method != 'POST' or exchange['read'] not in slot['reads']:
            refuse()
        url = 'https://' + target
        parts, _host = self._target(slot, url)
        if parts.query or parts.fragment:
            refuse()
        body = json.dumps({**exchange['fixed'], **{item['key']: values[item['field']]
                                                   for item in exchange['fields']}}).encode()
        if len(body) > MAX_BODY_BYTES:
            refuse()
        refuse_in_work_mode(self.store, url)
        checked = self._code_read_addresses(url, parts)
        if checked is None:
            refuse()
        self._require_balance_eligible(slot, eligible)
        self._pins[url] = checked
        try:
            status, _headers, raw = self.transport(method, url, {'Content-Type': 'application/json'}, body, TIMEOUT)
            if status != 200 or len(raw) > MAX_RESPONSE_BYTES:
                refuse()
            [token] = select(json.loads(raw, object_pairs_hook=_unique_keys), exchange['response_path'])
            if not isinstance(token, str):
                refuse()
            credential_values(token)
            # A token becomes a header value. Restrict it to visible ASCII without whitespace.
            if any(not 33 <= ord(char) <= 126 for char in token):
                refuse()
        except Exception:
            raise ApiError('The reviewed balance credential exchange did not return a usable token.',
                           'ledger_exchange_unavailable') from None
        self._require_balance_eligible(slot, eligible)
        return token

    def code_ledger_candidate(self, slot, url, headers, *, host, extra_values=(), eligible=lambda: True):
        """Host-owned balance candidate, with the exact query pinned for owner review."""
        from .api_credentials import ApiCredentials
        from .browser_session import action_input_safe
        from .draft_formats import FormatError, LedgerRead, MAX_LEDGER_PARAMS, validate
        def refuse(code):
            raise ApiError('The host could not capture this balance read.', code)

        parts = urlsplit(url)
        try:
            port = parts.port
        except ValueError:
            refuse('ledger_candidate_destination')
        name = (parts.hostname or '').lower()
        # #1922: the endpoint keeps the exact port the run used (a bare set host covers every port, as in the
        # sandbox), so the owner reviews, and Still later sends to, the real destination.
        destination = f'{name}:{port}' if port and port != 443 else name
        # #1926: the owner reviews this path before it is used, so a run state that also names it does not make
        # it a secret; a credential in it still does.
        path = unquote(parts.path)
        if (host not in (destination, name) or parts.fragment
                or not action_input_safe(self.store, path, public=(path,))):
            refuse('ledger_candidate_destination')
        host = destination
        self._require_current_slot(slot)
        values, _finish = ApiCredentials(self.store).resolve(slot['name'], slot)
        private = (*values.values(), *(value for value in extra_values if value != path))
        if any(secret and secret in path for secret in private):
            refuse('ledger_candidate_protected_path')
        aliases = {}
        for item in slot['fields']:
            if item['use'] == 'in_code':
                marker = '{{' + env_name(slot['name'], item['name']) + '}}'
                aliases.setdefault(values[item['name']], []).append(marker)
        params = {}
        own_headers = {'{{' + env_name(slot['name'], item['name']) + '}}'
                       for item in slot['fields'] if item['use'] == 'header_or_body'}
        own_values = own_headers | aliases.keys()
        has_credential = any(value in own_values or value.split(' ', 1)[-1] in own_values
                             for _header, value in headers)
        try:
            pairs = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=MAX_LEDGER_PARAMS)
        except ValueError:
            refuse('ledger_candidate_query_limit')
        for key, value in pairs:
            if key in params or key in private or not action_input_safe(self.store, key):
                refuse('ledger_candidate_query_fields')
            if value in aliases:
                if len(aliases[value]) != 1:
                    refuse('ledger_candidate_ambiguous_field')
                has_credential = True
                params[key] = aliases[value][0]
            elif not action_input_safe(self.store, {key: value}) or any(secret and secret in value for secret in private):
                refuse('ledger_candidate_protected_query')
            else:
                params[key] = value
        if not has_credential:
            refuse('ledger_candidate_credentials')
        # Validate the endpoint and parameters before the host sends a copy.
        endpoint = {'host': host, 'path': parts.path or '/', 'params': params}
        try:
            validate(LedgerRead, {**endpoint, 'values': {'total_value': '$.value'}})
        except FormatError:
            refuse('ledger_candidate_endpoint_format')
        return self._read_ledger_sample(slot, url, headers, endpoint, private, eligible)

    def _read_ledger_sample(self, slot, url, headers, endpoint, private, eligible):
        from .api_credentials import fingerprint
        data, record = self.code_own_read(slot, url, headers, host=endpoint['host'],
                                          required_query=endpoint['params'], extra_values=private,
                                          redact_short=True, eligible=eligible)
        if not isinstance(data, (dict, list)):
            raise ApiError('The balance response did not contain a JSON object or list.',
                           'ledger_candidate_response_shape')
        self._require_balance_eligible(slot, eligible)
        return {'slot': slot['name'], 'connection': fingerprint(slot['name'], slot), 'endpoint': endpoint, 'data': data,
                'content_digest': record['content_digest'],
                **({'redaction_codes': record['redaction_codes']} if record.get('redaction_codes') else {})}

    def _code_read_addresses(self, url, parts):
        """Resolve the addresses that a code-set host may reach, for a pinned host read."""
        from . import intranet
        checked = intranet_addresses(self.store, url, self.resolver)
        if checked is not None:
            return checked
        try:
            records = self.resolver(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM, timeout=TIMEOUT)
            checked = list(dict.fromkeys(str(record[4][0]).split('%')[0] for record in records or ()))
            if checked and all(intranet.address_admitted(ipaddress.ip_address(address))
                               and not intranet.private_use(ipaddress.ip_address(address)) for address in checked):
                return checked
        except (OSError, ValueError, TimeoutError, IndexError, TypeError):
            return None

    def code_own_read(self, slot, url, headers, *, host, extra_values=(), covering=(), required_query=None,
                      redact_short=False, eligible=lambda: True, refusals=None):
        """Still's own copy of a code run's GET to a set's host: ``(data, provenance)``, or None.

        #1446 sent it to reconcile a claim (``code_status_read``); #1831 sends it for a line's ledger.  The
        sandbox shows Still each request, never its response, so only this copy is a response Still itself
        received.  ``required_query`` (#1831) is the owner-reviewed fixed parameters Still sends, where
        ``{{ENV}}`` stands for one of the set's ``in_code`` values.  ``refusals`` collects why no copy counted.

        #1843: a ledger copy (``required_query`` given) measures only the set's own pinned account.  Still sends
        exactly those parameters and nothing of the run's own query (#1942: the run may ask for another view of
        the same read, and is never told the parameters); only this set's masked values are filled, and a header that carries another set's placeholder or
        value refuses the copy.  A status read (#1446) is unchanged.
        """
        def refuse(code):
            if redact_short:
                raise ApiError('The host could not capture this balance read.', code)
            if refusals is not None:
                refusals.append(code)
            return None

        from .api_credentials import ApiCredentials
        if slot.get('kind') != CODE_KIND or not covers(slot['hosts'], host):
            return refuse('ledger_candidate_destination')
        parts = urlsplit(url)
        try:
            port = parts.port
        except ValueError:
            return refuse('ledger_candidate_destination')
        name = (parts.hostname or '').lower()
        named = f'{name}:{port}' if port else name
        if parts.scheme != 'https' or parts.username or parts.password or host not in (named, name):
            return refuse('ledger_candidate_destination')
        refuse_in_work_mode(self.store, url)
        fills, values = [], {}
        for each in (slot, *(other for other in covering if other.get('name') != slot['name'])):
            if each.get('kind') != CODE_KIND or not ({named, name} & set(each.get('hosts') or ())):
                return refuse('ledger_candidate_destination')
            try:
                found, _finish = ApiCredentials(self.store).resolve(each['name'], each)
            except Exception:
                return refuse('ledger_candidate_credentials')
            values.update({f"{each['name']}:{key}": value for key, value in found.items()})
            fills.extend(('{{' + env_name(each['name'], item['name']) + '}}', found[item['name']])
                         for item in each['fields'] if item['use'] != 'in_code')
        others = []
        if required_query is not None:
            own = {'{{' + env_name(slot['name'], item['name']) + '}}': values[f"{slot['name']}:{item['name']}"]
                   for item in slot['fields'] if item['use'] == 'in_code'}
            expected = []
            for key, wanted in required_query.items():
                if wanted in own:
                    wanted = own[wanted]
                elif '{{' in wanted:
                    return refuse('ledger_candidate_query_fields')
                expected.append((key, wanted))
            # Exactly the pinned parameters, each once: the run's own could name another account.
            url = urlunsplit(('https', parts.netloc, parts.path or '/', urlencode(expected), ''))
            parts = urlsplit(url)
            placeholders = {'{{' + env_name(slot['name'], item['name']) + '}}' for item in slot['fields']}
            fills = [(placeholder, secret) for placeholder, secret in fills if placeholder in placeholders]
            # A value this set also holds (an application key shared by two accounts' sets) is its own, not
            # another set's (#1843 Codex review).
            mine = sorted({value for key, value in values.items() if key.startswith(slot['name'] + ':')
                           and isinstance(value, str) and value}, key=len, reverse=True)
            others = [value for key, value in values.items() if not key.startswith(slot['name'] + ':')
                      and isinstance(value, str) and len(value) >= _min_redacted_chars() and value not in mine]
        filled = {}
        for header, value in headers:
            for placeholder, secret in fills:
                value = value.replace(placeholder, secret)
            if required_query is not None:
                rest = value
                for own in mine:
                    rest = rest.replace(own, '')
                if PLACEHOLDER.search(value) or any(other in rest for other in others):
                    # #1843: a header that names another set's value would measure another account.
                    return refuse('ledger_candidate_header_authority')
            filled[header] = value
        checked = self._code_read_addresses(url, parts)
        if checked is None:
            return refuse('ledger_candidate_address')
        if required_query is not None:
            self._require_balance_eligible(slot, eligible)
        self._pins[url] = checked
        try:
            status, response_headers, raw = self.transport('GET', url, filled, None, TIMEOUT)
        except Exception:
            return refuse('ledger_candidate_transport')
        if status != 200:
            return refuse('ledger_candidate_response_status')
        if len(raw) > MAX_RESPONSE_BYTES:
            return refuse('ledger_candidate_response_size')
        try:
            # A bearer used by the run can be echoed even when it was never saved.
            authorization = [value.split(' ', 1)[-1] for name, value in filled.items()
                             if name.lower() == 'authorization']
            header_values = (*authorization, *filled.values())
            private = (*encrypted_secret_values(self.store, fresh=True), *values.values(),
                       *extra_values, *header_values)
        except Exception:
            return refuse('ledger_candidate_redaction')
        try:
            data, redaction_codes = scrub_json(raw.decode('utf-8', 'replace'), private,
                                               short_substrings=private if redact_short else (),
                                               redact_unknown=redact_short)
        except (ValueError, RecursionError):
            return refuse('ledger_candidate_response_json')
        retrieved = datetime.fromtimestamp(self.clock(), timezone.utc)
        record = provenance(data, status=status, headers=response_headers, retrieved_at=retrieved,
                            max_age_seconds=slot['max_age_seconds'], live=True)
        if redaction_codes:
            record['redaction_codes'] = redaction_codes
        record.update({'source': {'slot': slot['name'], 'host': host, 'path': parts.path or '/', 'method': 'GET',
                                  **({'query': parts.query[:200]} if parts.query and required_query is None else {})},
                       'status': status, 'effect': 'read'})
        return data, record

    def call(self, args):
        slot = self.slots().get(args.get('slot'))
        if slot is None:
            names = ', '.join(sorted(self.slots())) or '없음'
            raise ApiError(f'등록된 API 슬롯이 아닙니다. 쓸 수 있는 슬롯: {names}.', 'api_slot_unknown')
        self._local.dispatch_event = None
        try:
            return self._call_slot(args, slot)
        except ApiError as exc:
            if exc.effect == 'unknown':
                exc.dispatch_event = self._local.dispatch_event
            raise
        finally:
            self._local.dispatch_event = None

    def check_connection(self, candidate, args, *, current=lambda: None):
        """Host-only readiness of an unpublished encrypted input candidate.

        Reuse the ordinary transport, response/subject checks and redaction, but
        never resolve a same-named active slot or allow a mutation. The caller
        owns the current owner/Work/draft check and atomic publication afterwards.
        Only bounded readiness evidence escapes; the response is not task output.
        """
        from .api_credentials import ApiCredentials
        if (not isinstance(args, dict) or args.get('method', 'GET') not in READ_METHODS
                or args.get('effect', 'read') != 'read' or args.get('body') is not None):
            raise ApiError('연결 확인에는 읽기 요청만 사용할 수 있습니다.', 'api_read_only')
        current()
        if candidate.get('oauth'):
            from .api_oauth import resolve
            secret, finish = resolve(self.store, candidate['name'], candidate, transport=self.transport,
                                     clock=self.clock, current=current, staged=True)
        else:
            secret = ApiCredentials(self.store).read(candidate['name'], candidate)
            finish = lambda _status: current()
        probe = {**candidate, 'read_only': True,
                 'token': lambda: (secret, finish)}
        probe.pop('credential_ref', None)
        result = self._call_slot({**args, 'slot': candidate['name']}, probe, before_send=current)
        current()
        if (not 200 <= result['provenance']['status'] < 300 or result['data'] is None
                or result['partial'] or result['inconsistent'] or result['stale']):
            raise ApiError('필요한 응답을 확인하지 못해 연결을 저장하지 않았습니다.', 'api_not_ready')
        return evidence(result)

    @staticmethod
    def _write_refusal(slot, method, grant, address):
        """A change refused for a missing write connection: the slot's own (CONN-API) or one path's (#502)."""
        text = (f"연결 '{slot['name']}'은 읽기 전용이라 {method} 요청을 보내지 않았습니다." if slot.get('read_only') else
                f"연결 '{slot['name']}'의 이 변경 경로는 별도 연결이 필요해 {method} 요청을 보내지 않았습니다.")
        if grant:
            # #363: the Work parks for this connection after the turn; the AI need not find another way.
            text += (f" 변경에는 소유자의 '{grant}' 연결이 필요합니다. Still이 대화에서 연결을 안내하고, 연결되면 이 요청을 한 번 이어서 처리합니다."
                     # #372: a Still-owned connection comes before the browser (connection contract §3).
                     " 이 변경을 브라우저 로그인 등 다른 방법으로 우회하지 말고, 지금까지 확인한 내용과 연결 안내로 이 턴을 마치세요.")
            if address:
                # #366: the AI cannot open this loopback page itself; the owner opens it on the PC.
                text += f" 소유자가 Still이 실행 중인 PC에서 열 연결 주소: {address}"
        return ApiError(text, 'api_read_only', requires=grant)

    def _call_slot(self, args, slot, *, before_send=None):
        """Run the same bounded transport for active calls and input readiness."""
        self._payment_ticket = None
        if slot.get('kind') == CODE_KIND:
            # #983: name the next step, so the worker goes to code_run instead of retrying here.
            from .procedures import module_name
            raise ApiError(f"'{slot['name']}'은 코드 실행(code_run) 전용 비밀값 묶음이라 api_request로 보내지 않았습니다. "
                           f"code_run의 secrets에 '{slot['name']}'을 넣어 실행하세요. 이 묶음의 저장된 함수는 "
                           f"그 실행에서 packages에 넣지 않고 import {module_name(slot['name'])}로 가져옵니다. "
                           "외부 패키지가 필요하면 packages에 name==1.2.3 형식으로 넣으세요.",
                           'api_slot_code_only')
        method = str(args.get('method') or 'GET').upper()
        if method not in METHODS:
            raise ApiError('지원하는 메서드는 ' + ', '.join(METHODS) + '입니다.', 'api_argument_invalid')
        if slot.get('read_only') and method not in READ_METHODS:
            # CONN-API: a read grant never authorizes a mutation.
            raise self._write_refusal(slot, method, slot.get('write_requires'), slot.get('write_connect_url'))
        raw_url = str(args.get('url') or '')
        url = raw_url.strip()
        try:
            parts, named = self._target(slot, url)
        except ApiError:
            if method not in READ_METHODS and slot.get('write_paths') is not None:
                raise ApiError('연결의 변경 주소를 허용할 수 없어 보내지 않았습니다.', 'api_path_refused') from None
            raise
        path = parts.path or '/'
        matched = None
        getter = None
        body = args.get('body') or None
        # #355: match exactly what HTTP sends, before a token, approval or effect claim.
        if method not in READ_METHODS and slot.get('write_paths') is not None:
            path = urlsplit(urlunsplit((parts.scheme.lower(), named, path, parts.query, ''))).path
            matched = next((entry for entry in slot['write_paths']
                            if method == entry[0] and re.fullmatch(entry[1], path)), None)
            if matched is None:
                raise ApiError(f"연결 '{slot['name']}'에서 허용하지 않은 변경 경로입니다.", 'api_path_refused')
        # #502: the exact outgoing body (and query) against the slot's declared body rules, before authority is spent.
        if method not in READ_METHODS and slot.get('write_body_refuse'):
            reason = body_refusal(slot['write_body_refuse'], method, path, parts.query, body)
            if reason:
                raise ApiError(reason, 'api_body_refused')
        # #502: a path that needs its own opt-in grant spends only that grant's token, never the slot's.
        if matched is not None and len(matched) == 3:
            grant = matched[2]
            getter = slot.get('write_tokens', {}).get(grant)
            if not callable(getter):
                raise self._write_refusal(slot, method, grant, slot.get('write_connect_urls', {}).get(grant))
        query = parts.query
        if method not in READ_METHODS and slot.get('write_query'):
            # #432: a connection's fixed parameters replace whatever the AI sent for them (the calendar
            # sends no attendee email), before the dispatch identity is taken from the URL.
            forced = slot['write_query']
            query = urlencode([(key, value) for key, value in parse_qsl(query, keep_blank_values=True)
                               if key not in forced] + list(forced.items()))
        # Fragments never reach HTTP; they cannot create a fresh dispatch identity.
        url = urlunsplit((parts.scheme.lower(), named, path, query, ''))
        # CONN-API: a read grant used with GET/HEAD (enforced above) cannot change anything.
        effect = 'read' if slot.get('read_only') else effective_effect(method, args.get('effect'))
        if slot.get('money') is True and effect in STATE_CHANGING_EFFECTS:
            effect = 'payment'
        protective_request = None
        if 'protective_order' in args:
            from .messages import msg
            from .browser_session import action_input_safe
            from .protective_orders import request_digest
            # Compare before urllib can normalize the authority or the target. A caller cannot supply extra
            # HTTP headers, and a connection's credential header is pinned by its registration fingerprint.
            if (args.get('method') != method or raw_url != url or effect != 'payment'
                    or 'headers' in args or not isinstance(args.get('body', ''), str)):
                raise ApiError(msg('lines.refused_protective_unavailable'), 'protective_unavailable', ran=False)
            observation = args.get('protective_observation')
            if (not isinstance(observation, str) or not observation.strip() or len(observation) > 1000
                    or not action_input_safe(self.store, observation)):
                raise ApiError(msg('lines.refused_protective_observation'), 'protective_observation_required', ran=False)
            protective_request = (args['protective_order'], request_digest(method, url, body or ''), observation.strip())
        if body is not None and (method in READ_METHODS or len(body.encode()) > MAX_BODY_BYTES):
            raise ApiError('본문은 GET/HEAD가 아닌 요청에만, 64KB 이하로 보낼 수 있습니다.', 'api_argument_invalid')
        checks = _json_list(args.get('checks'), 'checks')
        required = _json_list(args.get('required_fields'), 'required_fields')
        if args.get('as_of_field'):
            parse_path(args['as_of_field'])
        max_age = slot['max_age_seconds']
        if args.get('max_age_seconds'):
            text = str(args['max_age_seconds']).strip()
            if not text.isdigit() or not 0 < int(text) <= MAX_AGE_LIMIT:
                raise ApiError('max_age_seconds는 1~2678400 사이 정수입니다.', 'api_argument_invalid')
            # The AI may only tighten the slot's freshness bound, never widen it (review P1).
            max_age = min(int(text), max_age)
        receipt, ref_field = args.get('reconcile_receipt'), args.get('receipt_ref_field')
        if receipt is not None or ref_field is not None:
            if (method != 'GET' or effect != 'read' or not isinstance(receipt, str) or not receipt.isascii()
                    or not receipt.isdecimal() or len(receipt) > 18 or not ref_field):
                raise ApiError('Use a status GET with a receipt number and a response reference field.', 'api_argument_invalid')
            parse_path(ref_field)
        identity = binding = protective = None
        exact_payment = exact_cap = False
        compensation = compensation_args(args, effect)
        if compensation is not None and compensation['reason_ref']:
            # Codex P1 on #1794: a credential never reaches Evidence through the reference (C17 case 1).
            from .current_context import redact_credentials
            if redact_credentials(self.store, compensation['reason_ref']) != compensation['reason_ref']:
                raise ApiError('reason_ref에 인증 정보로 보이는 값이 있어 보내지 않았습니다. 기록 id만 넘기세요.',
                               'api_argument_invalid')
        amount = order_amount([slot], method, named, path, body, query) if effect in STATE_CHANGING_EFFECTS else None
        if compensation is not None:
            compensation.update(effect=effect, host=named, url=url, body=body, amount=amount)
        if effect in STATE_CHANGING_EFFECTS:
            from .browser_session import step_binding
            state = (f"api-payment-v2|{slot['name']}@{slot['revision']}|{effect}"
                     if effect == 'payment' else str(slot.get('revision', '')))
            if compensation is not None:
                # #1793 review: an approval shown as reversing one receipt is bound to that link.
                state += f"|compensates={compensation['receipt']}"
            binding = step_binding(self.work_id, 'api_request', url, f"{slot['name']}|{method}|{url}",
                                   argument=body or '', state=state)
            from .api_credentials import fingerprint
            cap_binding = step_binding(self.work_id, 'api_request', url, f"{slot['name']}|{method}|{url}",
                                       argument=body or '', state=f"{state}|loss-unknown|{fingerprint(slot['name'], slot)}")
            ready = getattr(self.approvals, 'unknown_loss_ready', None)
            replay = getattr(self.approvals, 'unknown_loss_replay', None)
            exact_cap = protective_request is None and callable(ready) and ready(cap_binding)
            if callable(replay) and replay() and not exact_cap:
                raise ApiError(APPROVAL_TEXT, 'approval_required', ran=False)
            identity, replay_keys = self._effect_identities(slot, method, url, body)
            try:
                protective = self._effect_guard(
                    slot, identity, replay_keys, approved_next=exact_cap or self._exact_step_ready(binding, effect),
                    binding=binding, amount=amount, compensation=compensation, protective_request=protective_request)
            except ApiError as exc:
                if exc.code == 'loss_unknown' and protective_request is None:
                    self._offer_unknown_loss(cap_binding, slot, method, url, body)
                raise
            if exact_cap:
                binding = cap_binding
        from .code_run import approval_note_text
        note = approval_note_text(args.get('approval_note'))
        if effect == 'payment' and not exact_cap:
            idempotency, exact_payment = self._approve(slot, method, url, body, effect, named, path, binding, note,
                                                       compensates=(compensation or {}).get('receipt'), protective=protective)
        else:
            idempotency = identity[:32] if identity else None
        if identity and idempotency:
            idempotency = self._attempt_key(idempotency, replay_keys)
        write_ticket=None
        claim = protective_receipt = None
        finish = None
        if slot.get('credential_ref') and getter is None:
            from .api_credentials import ApiCredentials
            try:
                if slot.get('oauth'):
                    from .api_oauth import resolve
                    secret, finish = resolve(self.store, slot['name'], slot, transport=self.transport, clock=self.clock,
                        current=lambda: ApiCredentials(self.store).assert_current(slot['name'], slot))
                else:
                    secret, finish = ApiCredentials(self.store).resolve(slot['name'], slot)
            except Exception:
                raise ApiError('API 인증 정보를 사용할 수 없어 호출하지 않았습니다.', 'needs_setup',
                               requires=f"api-slot:{slot['name']}") from None
        elif callable(getter) or callable(slot.get('token')):
            # CONN-API: the connector resolves, renews and checks the token for this one call.
            try:
                # #432: a change spends the connection's separate write grant when it has one.
                getter = getter or (slot['write_token'] if method not in READ_METHODS and callable(slot.get('write_token')) else slot['token'])
                secret = getter()
                if isinstance(secret, tuple):
                    secret, finish = secret
            except Exception:
                raise ApiError(f"연결 '{slot['name']}'을 지금 쓸 수 없어 호출하지 않았습니다. 연결을 다시 확인해 주세요.",
                               'needs_setup', requires=f"connection:{slot['name']}") from None
        else:
            secret = self.store.secret(SECRET_PREFIX + slot['name'])
        if not secret:
            raise ApiError(f"슬롯 '{slot['name']}'의 비밀값이 없어 호출하지 않았습니다. 먼저 등록해 주세요.", 'needs_setup',
                           requires=f"api-slot:{slot['name']}")
        headers = {slot['header']: f"{slot['scheme']} {secret}".strip() if slot['scheme'] else secret,
                   'Accept': 'application/json', 'User-Agent': 'personal-agentos'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        if idempotency:
            headers['Idempotency-Key'] = idempotency
        tries = MAX_TRANSPORT_ATTEMPTS if effect not in STATE_CHANGING_EFFECTS else 1
        attempts = 0
        while True:
            if before_send is not None:
                before_send()
            if slot.get('credential_ref'):
                try:
                    ApiCredentials(self.store).assert_current(slot['name'], slot)
                except Exception:
                    raise ApiError('API 연결이 바뀌어 요청을 보내지 않았습니다.', 'needs_setup',
                                   requires=f"api-slot:{slot['name']}") from None
            # Judgment/approval follows credential resolution but precedes the
            # final authority reservation: a connection can change while the AI judges.
            gate=getattr(self.approvals,'self_set_write',None)
            if effect=='mutate' and not exact_cap and callable(gate):
                try:
                    from .current_context import redact_known_secrets
                    write_ticket=gate(binding,'slot:'+slot['name'],method,url,('body',) if body else (),description=body,
                                      values={'connection': slot['name'], 'url': url, 'body': body or ''},
                                      note=redact_known_secrets(self.store, note),require_note=True)
                except ValueError as exc:
                    error = ApiError(str(exc),getattr(exc,'code','approval_required'))
                    if getattr(exc, 'ran', None) is False:
                        from .agent_runtime import not_run
                        not_run(error)
                    raise error from None
            if identity:
                try:
                    claim = self._effect_guard(slot, identity, replay_keys, method=method, effect=effect,
                                               destination=named, request_ref=idempotency, approved_next=(
                                                   exact_cap or exact_payment or bool(write_ticket and write_ticket.get('authorized_by') == 'owner-step')),
                                               binding=binding, amount=amount, compensation=compensation,
                                               protective_request=protective_request,
                                               spend=binding if exact_cap or exact_payment else None)
                    self._local.dispatch_event = claim
                except Exception as exc:
                    if write_ticket:self.approvals.self_set_write_release(write_ticket)
                    if isinstance(exc, ApiError) and exc.code == 'loss_unknown' and protective_request is None:
                        self._offer_unknown_loss(cap_binding, slot, method, url, body)
                    raise
            attempts += 1
            # #208 review: work mode switched on during this call (a retry, or after the token
            # exchange) refuses before anything is handed off; a reservation made for this
            # attempt is released, since nothing left.
            from .agent_runtime import handed_off
            from .direct_message_surface import reserve_outbound, cancel_outbound, observe_outbound, _release_live_reservations
            reservations = []
            try:
                refuse_in_work_mode(self.store, url)
                # #209 (#284 review): a declared intranet host's answers are checked before anything
                # is handed off; the transport connects to exactly these addresses.
                checked = intranet_addresses(self.store, url, self.resolver)
                if checked is not None:
                    self._pins[url] = checked
                if identity:
                    # Commit the echo reservation before transport, then check authority
                    # again. The reservation can wait behind a competing SQLite writer.
                    reservations = reserve_outbound(self.store, self.work_id, url)
                    refuse_in_work_mode(self.store, url)
                if self._payment_ticket and protective_request is None:
                    binding, label, ticket, scope = self._payment_ticket
                    try:
                        self.approvals.payment_autonomy(binding, label, ticket=ticket, **scope)
                    except ValueError as exc:
                        raise ApiError(str(exc), 'payment_autonomy_changed') from None
                if write_ticket:
                    try:self.approvals.self_set_write_check(write_ticket)
                    except ValueError as exc:raise ApiError(str(exc), 'allowance_changed') from None
                if protective_request is not None:
                    self._claim_protective_order(slot, protective_request, amount, claim)
                    protective_receipt = self._handoff_protective_order(slot, protective_request, amount, claim)
                elif identity:
                    with self.store.db() as db:
                        self._current_effect_run(db)
                    self._require_current_slot(slot)
            except Exception:
                try:
                    cancel_outbound(self.store, reservations)
                finally:
                    try:
                        if write_ticket:self.approvals.self_set_write_release(write_ticket)
                    finally:
                        self._release_effect(claim, protective=protective_request is not None)
                        if protective_request is not None:
                            self.approvals.flush_cap_trips()
                raise
            try:
                handed_off()   # #233: the request leaves Still's own checks here
                try:
                    status, response_headers, raw = self.transport(method, url, headers, body.encode() if body else None, TIMEOUT)
                except Exception as exc:
                    # This attempt is over even when the response was lost. Its
                    # provenance window never keeps the owner's conversation held.
                    if reservations:
                        observe_outbound(self.store, reservations, url, None, b'')
                    if write_ticket:self.approvals.self_set_write_finished(write_ticket,observed=False)
                    if identity:
                        raise ApiError(UNKNOWN_EFFECT_TEXT, 'effect_unknown', effect='unknown') from None
                    if not _transient(exc):
                        raise ApiError('API 요청을 보내지 못했습니다.', 'api_unavailable') from None
                    if attempts < tries:
                        self.sleep(RETRY_SLEEP_SECONDS)
                        continue
                    raise ApiError(f'API가 응답하지 않았습니다({attempts}회 시도). 잠시 후 다시 시도해 주세요.', 'api_unavailable') from None
                if reservations:
                    try:
                        observe_outbound(self.store, reservations, url, status, raw)
                    except Exception:
                        if write_ticket:self.approvals.self_set_write_finished(write_ticket,observed=False)
                        raise ApiError(UNKNOWN_EFFECT_TEXT, 'effect_unknown', effect='unknown') from None
                if write_ticket:
                    self.approvals.self_set_write_finished(write_ticket,observed=200<=status<300,rejected=400<=status<500)
                if (status >= 500 or status == 429) and attempts < tries:
                    self.sleep(RETRY_SLEEP_SECONDS)
                    continue
            finally:
                # Even an interruption before observation ends this attempt;
                # a surviving worker thread must not keep its registry entry live.
                _release_live_reservations(self.store, reservations)
                if protective_receipt is not None:
                    self.approvals.flush_cap_trips()
            break
        response_refused = status in REFUSED_STATUSES or bool(write_ticket) and 400 <= status < 500
        if identity and response_refused:
            # HTTP authentication/authorization refusal is not an accepted change, and neither is a
            # request the service refused as invalid (#432), so the AI may correct it and send again.
            # Settle before token invalidation; never retry this transport here.
            self._settle_effect(claim, 'rejected', status)
        if callable(finish):
            # CONN-API review P2: a 401 marks the connection for reauthentication; a connection that
            # changed while the call was in flight leaves the response unused.
            try:
                finish(status)
            except Exception:
                raise ApiError(f"연결 '{slot['name']}'이 그사이 바뀌어 응답을 쓰지 않았습니다. 연결을 다시 확인해 주세요.",
                               'needs_setup', requires=f"connection:{slot['name']}",
                               effect='unknown' if identity and not response_refused else None,
                               executed=False if response_refused else None) from None
        if identity and not response_refused:
            from .api_credentials import fingerprint
            current = self.slots().get(slot['name'])
            if current is None or fingerprint(slot['name'], current) != fingerprint(slot['name'], slot):
                raise ApiError('API 연결이 그사이 바뀌어 응답을 쓰지 않았습니다.', 'needs_setup',
                               requires=f"api-slot:{slot['name']}", effect='unknown')
        retrieved = datetime.fromtimestamp(self.clock(), timezone.utc)
        said = ''
        if status >= 400:
            # #432: the provider's own reason, redacted like a response body; none when redaction cannot be checked.
            try:
                private_values = encrypted_secret_values(self.store, fresh=True)
            except Exception:
                private_values = None
            if private_values is not None:
                reason = provider_reason(raw, (*private_values, secret), secret)
                said = f' 서비스 응답: {reason}' if reason else ''
        if 300 <= status < 400:
            raise ApiError('API가 다른 주소로 보내려 해 따라가지 않았습니다(키는 허용 호스트에만 보냅니다).', 'api_redirect_refused',
                           effect='unknown' if identity else None)
        if status in (401, 403):
            raise ApiError(f"API가 인증을 거절했습니다(HTTP {status}). 슬롯 '{slot['name']}'의 키나 권한을 확인해 주세요." + said,
                           'api_unauthorized', requires=f"api-slot:{slot['name']}", executed=False)
        if status >= 400:
            refused = response_refused
            raise ApiError(f'API가 오류로 답했습니다(HTTP {status}, {method} {path}).'
                           + (' 이 경로가 없습니다. 슬롯 설명의 경로를 확인하세요.' if status == 404 else '')
                           + (' 서비스가 이 요청을 처리하지 않아 바뀐 것은 없습니다. 이유를 보고 요청을 고쳐 보내세요.' if refused and identity else '')
                           + said, 'api_error', effect='unknown' if identity and not refused else None,
                           executed=False if refused else None)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ApiError('응답이 너무 커서 읽지 않았습니다.' + (' ' + SENT_UNREADABLE_TEXT if effect in STATE_CHANGING_EFFECTS else ''),
                           'api_response_too_large', effect='unknown' if effect in STATE_CHANGING_EFFECTS else None)
        text = raw.decode('utf-8', 'replace')
        try:
            private_values = (*encrypted_secret_values(self.store, fresh=True), secret)
        except Exception:
            raise ApiError('API 응답의 인증 정보 가림을 확인할 수 없어 응답을 쓰지 않았습니다.',
                           'api_redaction_unavailable', effect='unknown' if effect in STATE_CHANGING_EFFECTS else None) from None
        try:
            data, _ = scrub_json(text, private_values, short_substrings=(secret,))
        except (ValueError, RecursionError):
            raise ApiError('응답이 JSON이 아니어서 쓰지 않았습니다.' + (' ' + SENT_UNREADABLE_TEXT if effect in STATE_CHANGING_EFFECTS else ''),
                           'api_not_json', effect='unknown' if effect in STATE_CHANGING_EFFECTS else None) from None
        # A read for another subject is withheld.  A sent change already happened, so it is not
        # reported as a failure; its response body is withheld instead when it is not the
        # slot's subject (review P1: another account's data must not reach the AI either way).
        subject = slot['subject']
        subject_verified = False
        if subject is not None:
            found = [value for value in select(data, subject['field']) if value is not MISSING]
            subject_verified = len(found) == 1 and str(found[0]) == subject['value']
            if not subject_verified and effect not in STATE_CHANGING_EFFECTS:
                raise ApiError(f"응답이 슬롯 '{slot['name']}'에 묶인 대상의 것인지 확인되지 않아 쓰지 않았습니다.",
                               'api_subject_mismatch')
            if not subject_verified:
                data = None
        record = provenance(data, status=status, headers=response_headers, retrieved_at=retrieved,
                            as_of_field=args.get('as_of_field') or None, max_age_seconds=max_age,
                            checks=checks, required_fields=required, live=slot.get('live') is True)
        record.update({'source': {'slot': slot['name'], 'host': named, 'path': path, 'method': method,
                                  **({'connection': slot['connection']} if slot.get('connection') else {}),
                                  # The owner can tell which resource was asked for (the key is never in a URL).
                                  **({'query': parts.query[:200]} if parts.query else {})},
                       'status': status, 'effect': effect, 'attempts': attempts,
                       'subject_verified': subject_verified})
        if claim is not None:
            record['dispatch_event'] = claim
        if claim is not None and (status == 202 or subject is not None and not subject_verified):
            record.update(state='outcome-unknown', completeness='partial')
        else:
            self._settle_effect(claim, 'observed', status)
        if receipt is not None:
            def read_exact():
                exact, _ = scrub_json(text, private_values, short_substrings=(secret,), parse_float=Decimal)
                return exact

            quantum = _reported_time_quantum(record['as_of_source'], data, read_exact)
            if self._reconcile_dispatch(slot, int(receipt), ref_field, data, record, quantum):
                record['reconciled_receipt'] = int(receipt)
        return {'data': data, 'provenance': record, 'sources': [f'{parts.scheme}://{named}{path}'],
                # Typed Evidence qualifiers (``agent_runtime.EVIDENCE_QUALIFIER_FLAGS``).
                'stale': record['freshness'] == 'stale', 'as_of_unknown': record['freshness'] == 'unknown',
                'partial': record['completeness'] == 'partial', 'inconsistent': record['completeness'] == 'inconsistent'}


def reviewed_balance_sample(store, work_id, eligible_slots, *, eligible):
    """Read one unambiguous owner-reviewed recipe using the pinned account transport."""
    lookups = [slot for slot in eligible_slots if slot.get('balance_lookup')]
    if len(lookups) == 1:
        slot = lookups[0]
        return ApiRequests(store, work_id).code_balance_lookup(slot, eligible=lambda: eligible(slot['name']))
    return None


def _min_redacted_chars():
    from .current_context import MIN_REDACTED_CHARS
    return MIN_REDACTED_CHARS


def evidence(result):
    """The durable record of one call: provenance only, never the payload or the key."""
    record = result.get('provenance') if isinstance(result.get('provenance'), dict) else {}
    keep = ('source', 'status', 'effect', 'attempts', 'retrieved_at', 'as_of', 'as_of_source', 'age_seconds',
            'max_age_seconds', 'freshness', 'completeness', 'missing_fields', 'content_digest', 'subject_verified', 'dispatch_event', 'state', 'reconciled_receipt')
    out = {key: record[key] for key in keep if key in record}
    out['derived'] = [{key: row[key] for key in ('expression', 'compared_to', 'matches', 'reason') if key in row}
                      for row in record.get('derived') or ()]
    out['sources'] = list(result.get('sources') or ())[:4]
    return out
