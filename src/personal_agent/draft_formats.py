"""One declaration of a format the AI writes and Still validates (HARDEN-GENERIC-01 #1445 part 3).

The JSON Schema the AI reads (``settings_read``'s ``format``) and the validator that accepts or
refuses its draft are the same pydantic model, so a rule cannot live in the validator and be
missing from the format text (three live #1380 defects were exactly that).  Only mechanical
differences are normalized before validation (name case and separators, a host given with a
scheme, a missing label or use); anything that needs a judgment is refused with the exact item
and reason, so the AI can correct its draft.

pydantic is already in the base install through ``mcp-types`` (MIT); this module adds no
dependency closure.  It owns formats only: secret redaction and authority checks stay with
their callers.
"""
import json
import re
from typing import Annotated, Literal

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, ValidationInfo, field_validator,
                      model_serializer, model_validator)

from . import api_requests
from .api_credentials import FIELD, MAX_FIELDS, MAX_VALUE_CHARS

#: Longest owner-visible label of one secret-set value.
MAX_FIELD_LABEL = 80
FIELD_NAME = f'^{FIELD.pattern}$'
HOST_PATTERN = r'^[a-z0-9][a-z0-9.-]{0,252}(:[0-9]{1,5})?$'
READ_PATTERN = r'^(POST|PUT|PATCH) [a-z0-9.-]{1,253}(:[0-9]{1,5})?/[^\s?#]{0,300}$'


class FormatError(ValueError):
    """A draft that does not match its format; the message names each item and reason."""


def _read_text(item):
    if not isinstance(item, str):
        return item
    text = re.sub(r'\s+https?://', ' ', ' '.join(item.split()), count=1)
    method, _, rest = text.partition(' ')
    return f'{method.upper()} {rest}'


def _hosts(value):
    items = [part for part in re.split(r'[\s,]+', value) if part] if isinstance(value, str) else value
    if not isinstance(items, list):
        return items
    out = []
    for item in items:
        host = re.sub(r'^[a-z]+://', '', item.strip().lower()).split('/', 1)[0] if isinstance(item, str) else item
        if host not in out:
            out.append(host)
    return out


def _public(hosts):
    for host in hosts:
        if not api_requests.public_host(host):
            raise ValueError(f'호스트 {host}: 내부 주소나 IP 주소는 쓸 수 없어요. 서비스의 공개 도메인을 주세요.')
    return hosts


Host = Annotated[str, Field(pattern=HOST_PATTERN, max_length=259)]


#: #2365: what the input page tells the owner about one value, beside its label.
GUIDE_KEYS = ('help', 'example', 'url', 'show')


class FieldGuide(BaseModel):
    """How the owner finds one value, written by the AI from the service's own documentation; public text only."""
    model_config = ConfigDict(strict=True, extra='forbid')

    help: str = Field(default='', max_length=200,
                      description='always give it: what this value is and the exact menu path where the owner finds or '
                                  "issues it, in the owner's language, from the service's documentation")
    example: str = Field(default='', max_length=60, description='made-up value showing the shape, never a real one')
    url: str = Field(default='', max_length=200, description='https page where it is found or issued; no query')
    show: bool = Field(default=False, description='true only when the value is not secret, such as an account number: '
                                                  'it stays readable while typed')

    @field_validator('help', 'example', mode='before')
    @classmethod
    def _one_line(cls, value):
        return ' '.join(value.split()) if isinstance(value, str) else value

    @field_validator('url')
    @classmethod
    def _public_page(cls, value):
        from .mcp_setup import remote_url
        return remote_url(value) if value else value

    @model_serializer(mode='wrap')
    def _without_empty_guide(self, handler):
        # A field without guidance keeps its earlier canonical form (and draft digest).
        data = handler(self)
        return {key: value for key, value in data.items() if value or key not in GUIDE_KEYS}


class SecretField(FieldGuide):
    """One value the owner enters on the one-time input page; code_run sees it as ``<SET>_<NAME>``."""
    model_config = ConfigDict(strict=True, extra='ignore')

    name: str = Field(pattern=FIELD_NAME, description='UPPER_SNAKE value name; a lower-case or hyphenated one is upper-cased')
    label: str = Field(default='', max_length=MAX_FIELD_LABEL,
                       description='what the owner enters, shown on the input page; defaults to the name')
    use: Literal[api_requests.FIELD_USES] = Field(
        default='header_or_body',
        description="header_or_body: masked; Still substitutes it only in headers and bodies sent to the set's hosts. "
                    'in_code: the real value inside the sandbox, for URL queries or signing; the run may then reach '
                    'only these hosts')

    @model_validator(mode='before')
    @classmethod
    def _mechanical(cls, item):
        if isinstance(item, str):
            item = {'name': item}
        if not isinstance(item, dict) or not isinstance(item.get('name'), str):
            return item
        name = re.sub(r'[\s-]+', '_', item['name'].strip()).upper()
        return {'name': name, 'label': ' '.join(str(item.get('label') or name).split()),
                'use': item.get('use') or 'header_or_body',
                **{key: item[key] for key in GUIDE_KEYS if item.get(key) is not None}}


#: #1831: the figures a ledger read may name; ``executions`` counts the records its path reaches.
LEDGER_VALUES = ('total_value', 'cash', 'realised_pnl', 'open_pnl', 'executions', 'net_external_flow')
MAX_LEDGER_READS, MAX_LEDGER_PARAMS = 4, 24
LEDGER_PATH = r'^/[^\s?#]{0,300}$'
LEDGER_PARAM = r'^[A-Za-z0-9_.-]{1,64}$'


def _json_path(value):
    if isinstance(value, str):
        try:
            api_requests.parse_path(value)
        except api_requests.ApiError as exc:
            raise ValueError(str(exc)) from None
    return value


class LedgerEndpoint(BaseModel):
    """The exact GET destination and fixed query the owner reviews."""

    model_config = ConfigDict(strict=True, extra='forbid')

    host: str = Field(pattern=HOST_PATTERN, max_length=259, description="one of the set's hosts")
    path: str = Field(pattern=LEDGER_PATH, description='the GET path, without the query')
    params: dict[Annotated[str, Field(pattern=LEDGER_PARAM)], Annotated[str, Field(max_length=200)]] = Field(
        default_factory=dict, max_length=MAX_LEDGER_PARAMS,
        description='query parameters the GET must carry with exactly these values; "{{ENV}}" stands for a value of '
                    'this set (one whose use is in_code) by its code_run name')


class LedgerRead(LedgerEndpoint):
    """An owner-reviewed balance GET and the JSON paths of its figures."""

    values: dict[Literal[LEDGER_VALUES], Annotated[str, BeforeValidator(_json_path)]] = Field(
        min_length=1, description='JSONPath ($, .name, [n], [*]) of each figure in the response; executions counts '
                                  'the records its path reaches. realised_pnl and net_external_flow are '
                                  'cumulative; net_external_flow is deposits minus withdrawals. Map these figures '
                                  'in the same response as the account value for share caps.')


class BalanceHeader(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    field: str = Field(pattern=r'^[A-Z][A-Z0-9_]{0,39}$')
    scheme: str = Field(default='', pattern=r'^[A-Za-z]{0,20}$')


BalanceHeaderName = Annotated[str, Field(pattern=r'^[A-Za-z0-9-]{1,60}$')]
ExchangeFieldName = Annotated[str, Field(pattern=LEDGER_PARAM)]


class BalanceExchangeField(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')

    key: ExchangeFieldName
    field: str = Field(pattern=FIELD_NAME, description='Existing in-code credential field name')


class BalanceExchange(BaseModel):
    """Bind a connection's already reviewed token read to a balance GET."""

    model_config = ConfigDict(strict=True, extra='forbid')

    read: str = Field(pattern=READ_PATTERN, description='Exact existing POST rule from this connection’s reads')
    fields: list[BalanceExchangeField] = Field(
        min_length=1, max_length=MAX_FIELDS, description='JSON body keys and the in-code fields they reference')
    fixed: dict[ExchangeFieldName, Annotated[str, Field(max_length=200)]] = Field(
        default_factory=dict, max_length=8, description='Public fixed JSON body parameters')
    response_path: Annotated[str, BeforeValidator(_json_path)] = Field(
        description='JSONPath of the one token string in the response')
    header: BalanceHeaderName = 'Authorization'
    scheme: str = Field(default='Bearer', pattern=r'^[A-Za-z]{0,20}$')

    @model_validator(mode='after')
    def _one_token(self):
        keys = {item.key for item in self.fields}
        if not self.read.startswith('POST ') or len(keys) != len(self.fields) or keys & self.fixed.keys():
            raise ValueError('Use one reviewed POST and distinct JSON body keys.')
        if api_requests.WILDCARD in api_requests.parse_path(self.response_path):
            raise ValueError('The exchange must select one token string.')
        return self


class BalanceLookup(LedgerEndpoint):
    """Documented balance GET the host can repeat with this connection's credentials."""

    headers: dict[BalanceHeaderName, BalanceHeader] = Field(
        default_factory=dict, max_length=8, description='Request header to connection field name and optional scheme')
    exchange: BalanceExchange | None = Field(
        default=None, description='Optional token recipe using an existing owner-reviewed POST read')

    @model_validator(mode='after')
    def _header_names(self):
        headers = [*self.headers, *([self.exchange.header] if self.exchange else [])]
        names = {header.lower() for header in headers}
        if len(names) != len(headers) or names & {'host', 'connection', 'content-length', 'transfer-encoding',
                                                 'proxy-authorization', 'proxy-connection', 'te', 'trailer',
                                                 'upgrade', 'keep-alive'}:
            raise ValueError('Use distinct, end-to-end connection headers.')
        return self

    @model_serializer(mode='wrap')
    def _without_empty_exchange(self, handler):
        data = handler(self)
        if data.get('exchange') is None:
            data.pop('exchange', None)
        return data


MAX_ORDER_FIELDS = 8
ORDER_METHODS = ('POST', 'PUT', 'PATCH', 'DELETE')


def _concrete_path(value):
    """A JSONPath that reaches one member: ``$``, ``.name`` and ``[n]`` only, never ``[*]``."""
    value = _json_path(value)
    if isinstance(value, str) and (api_requests.WILDCARD in api_requests.parse_path(value) or value == '$'):
        raise ValueError(f'가격·수량 경로는 값 하나를 가리켜야 합니다([*] 없이): {value[:60]}')
    return value


class OrderFields(BaseModel):
    """#1832 (D3 B): which sent fields of one state-changing request are its price and its quantity.

    Owner-reviewed data in the connection settings: Still computes one order's amount as price × quantity from
    exactly the body it sends, before sending, and checks it against a standing delegation's amount limit.  A body
    that does not carry each field as exactly one number is not computed (the order is not covered by a limit).
    """
    model_config = ConfigDict(strict=True, extra='forbid')

    method: Literal[ORDER_METHODS]
    host: str = Field(pattern=HOST_PATTERN, max_length=259)
    path: str = Field(pattern=LEDGER_PATH, description='exact path, no query')
    price: Annotated[str, BeforeValidator(_concrete_path)] = Field(description='JSONPath of the unit price')
    quantity: Annotated[str, BeforeValidator(_concrete_path)] = Field(description='JSONPath of the quantity')


class CodeValues(BaseModel):
    """The values and reviewed reads of a code-run secret set, checked against the set's hosts."""
    model_config = ConfigDict(strict=True, extra='ignore')

    fields: list[SecretField] = Field(
        min_length=1, max_length=MAX_FIELDS,
        description='every value the requests need that only the owner can give, not only secrets: keys and the '
                    "owner's own identifiers the requests carry; to add one to an existing set, draft that set again "
                    'with its hosts, money flag and fields unchanged plus the new one, and the owner enters only the '
                    'new value. '
                    f'Each value is 1-{MAX_VALUE_CHARS} characters on one line; a value shorter than 8 characters '
                    'is not redacted from output')
    reads: list[Annotated[str, Field(pattern=READ_PATTERN), BeforeValidator(_read_text)]] = Field(
        default_factory=list, max_length=api_requests.MAX_READ_REQUESTS,
        description='"METHOD host/path" (POST, PUT or PATCH, no query) of non-GET requests that only read, for '
                    "example a token request; each host is one of the set's hosts; the owner reviews them on "
                    'confirmation')
    ledger_reads: list[LedgerRead] = Field(
        default_factory=list, max_length=MAX_LEDGER_READS,
        description="balance reads an entrusted line's ledger takes its figures from (#1831): Still sends its own "
                    "copy of a line run's matching GET and reads the figures from the service's answer; each figure "
                    'in one read only; the owner reviews them on confirmation')
    balance_lookup: BalanceLookup | None = Field(
        default=None, description='Optional owner-reviewed GET from the account documentation, for fetching '
                                  'the balance before a ledger field map exists')
    order_fields: list[OrderFields] = Field(
        default_factory=list, max_length=MAX_ORDER_FIELDS,
        description="where an order's price and quantity are in the JSON body sent; Still checks price x quantity "
                    "against a standing delegation's amount limit; the owner reviews them")

    @model_serializer(mode='wrap')
    def _without_empty_ledger(self, handler):
        # #1831: a set without ledger reads keeps its earlier canonical form (and draft digest); #1832 the same
        # for order fields.
        data = handler(self)
        if isinstance(data, dict):
            for key in ('ledger_reads', 'order_fields', 'balance_lookup'):
                if not data.get(key):
                    data.pop(key, None)
        return data

    def _checked(self, hosts):
        names = [item.name for item in self.fields]
        if len(set(names)) != len(names):
            raise ValueError('fields의 name이 서로 달라야 합니다.')
        for index, item in enumerate(self.reads):
            host = item.split(' ', 1)[1].split('/', 1)[0]
            if not api_requests.covers(hosts, host):
                raise ValueError(f'reads[{index}]: 호스트 {host}가 이 묶음의 hosts에 없습니다.')
        self.reads = sorted(set(self.reads))
        # #1843: a fixed parameter's ``{{ENV}}`` names an ``in_code`` value, the only kind a run's query carries
        # as the value itself (a masked value is a placeholder there, which would never match).
        named, envs = set(), {f'{{{{{api_requests.env_name(getattr(self, "name", "") or "", item.name)}}}}}'
                              for item in self.fields if item.use == 'in_code'}
        for index, read in enumerate(self.ledger_reads):
            if not api_requests.covers(hosts, read.host):
                raise ValueError(f'ledger_reads[{index}]: 호스트 {read.host}가 이 묶음의 hosts에 없습니다.')
            if named & set(read.values):
                raise ValueError(f'ledger_reads[{index}]: 같은 값을 두 조회에서 읽을 수 없습니다.')
            named |= set(read.values)
            for key, value in read.params.items():
                if '{{' in value and getattr(self, 'name', None) and value not in envs:
                    raise ValueError(f'ledger_reads[{index}].params.{key}: {{{{ENV}}}}는 이 묶음의 in_code 값 이름이어야 합니다.')
        if self.balance_lookup:
            lookup = self.balance_lookup
            name = getattr(self, 'name', None)
            if (not api_requests.covers(hosts, lookup.host) or any(value.field not in names for value in lookup.headers.values())
                    or name and any('{{' in value and value not in envs for value in lookup.params.values())):
                raise ValueError('The balance lookup must use this connection’s host and credential fields.')
            if lookup.exchange and (lookup.exchange.read not in self.reads
                                    or {item.field for item in lookup.exchange.fields} - {
                                        item.name for item in self.fields if item.use == 'in_code'}):
                raise ValueError('The exchange must use an existing reviewed POST and this connection’s in-code fields.')
        seen = set()
        for index, order in enumerate(self.order_fields):
            if not api_requests.covers(hosts, order.host):
                raise ValueError(f'order_fields[{index}]: 호스트 {order.host}가 이 묶음의 hosts에 없습니다.')
            if (order.method, order.host, order.path) in seen:
                raise ValueError(f'order_fields[{index}]: 같은 요청에 가격·수량 위치를 두 번 둘 수 없습니다.')
            if order.price == order.quantity:
                raise ValueError(f'order_fields[{index}]: 가격과 수량은 서로 다른 필드여야 합니다.')
            seen.add((order.method, order.host, order.path))
        return self

    @model_validator(mode='after')
    def _against_hosts(self, info: ValidationInfo):
        if type(self) is CodeValues:
            return self._checked((info.context or {}).get('hosts') or ())
        return self


class CodeSetDraft(CodeValues):
    """A code-run secret set (#1380): named values the owner enters, used only by code_run."""
    model_config = ConfigDict(strict=True, extra='forbid')

    name: str = Field(pattern=api_requests.NAME.pattern, max_length=40,
                      description='lower-case letters, digits and hyphens; spaces and underscores become hyphens')
    hosts: list[Host] = Field(min_length=1, max_length=8,
                              description='public domain names with an optional port; no IP address, localhost or '
                                          'private name; a scheme or path is dropped')
    money: bool = Field(default=True, description='whether money can move through this connection')
    note: str = Field(default='', max_length=api_requests.MAX_NOTE_CHARS)

    @model_validator(mode='before')
    @classmethod
    def _mechanical(cls, data):
        if not isinstance(data, dict):
            return data
        data = dict(data)
        if isinstance(data.get('name'), str):
            data['name'] = re.sub(r'[\s_]+', '-', data['name'].strip().lower())
        if 'hosts' in data:
            data['hosts'] = _hosts(data['hosts'])
        return data

    @model_validator(mode='after')
    def _against_own_hosts(self):
        _public(self.hosts)
        return self._checked(self.hosts)


def _location(loc):
    out = ''
    for part in loc:
        out += f'[{part}]' if isinstance(part, int) else (f'.{part}' if out else str(part))
    return out


def refusal(model, exc):
    """One line per problem of a ``ValidationError``, naming the item; unknown keys list the allowed ones."""
    lines, extra = [], []
    for error in exc.errors(include_url=False):
        if error['type'] == 'extra_forbidden' and len(error['loc']) == 1:
            extra.append(str(error['loc'][0]))
            continue
        message = re.sub(r'^Value error, ', '', error['msg'])
        where = _location(error['loc'])
        value = error.get('input')
        shown = f' "{str(value)[:40]}"' if isinstance(value, (str, int, float)) and error['type'] != 'value_error' else ''
        lines.append(f'{where}{shown}: {message}' if where else message)
    if extra:
        lines.insert(0, f'쓸 수 없는 키: {", ".join(sorted(extra))} ({", ".join(model.model_fields)}만 씁니다)')
    return '; '.join(lines)


def validate(model, data, **context):
    """``model`` validated from ``data``, or ``FormatError`` naming every problem."""
    try:
        return model.model_validate(data, context=context or None)
    except ValidationError as exc:
        raise FormatError(refusal(model, exc)) from None


def schema_text(model):
    """The compact JSON Schema of ``model`` the AI reads as the format (titles dropped)."""
    def strip(node):
        if isinstance(node, dict):
            return {key: strip(value) for key, value in node.items() if key != 'title'}
        return [strip(item) for item in node] if isinstance(node, list) else node
    return json.dumps(strip(model.model_json_schema()), ensure_ascii=False, separators=(',', ':'))
