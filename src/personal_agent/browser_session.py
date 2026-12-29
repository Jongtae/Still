"""Browser action capability inside an owner-logged-in profile (SEC-BROWSER-01 #656, SEC-BROWSER-02 #680).

The owner logs in once, by hand, in a window of the embedded macOS system
WebKit engine that Still opens (no browser install, #680).  The model then
opens, reads, finds, clicks and types on pages in that profile through five
generic tools.  Two boundaries are enforced here, deterministically and
independently of anything the model says (pilot posture, #653):

* **Output mediation.**  Nothing leaves ``PageDriver.snapshot`` before
  ``mediate_snapshot``: values of ``password`` inputs and of fields whose
  ``autocomplete`` names a credential, one-time code or card field are
  dropped; the CLI prompt secret pattern redacts page text; the raw DOM, cookies,
  ``localStorage`` and storage state have no accessor at all.
* **Payment guard.**  Typing into a card-number, CVC, card-expiry, one-time
  code or password field, pressing a button of a form that contains such a
  field, and pressing an element whose ``<label>`` forwards the press to a
  control of such a form, need an owner approval bound to (Work, action, page
  URL digest, target element) and verified at execution.  The model's
  ``effect`` label can only add a requirement (``payment`` always needs
  approval), never remove one.  Every step's approval is bound to the
  target's own form, container or page state, the state of the form its label forwards
  to, and the state of every payment form on the page, each with that form's
  identity (position, method, action).  The worker also cancels, for a page's
  whole life, any submit of such a form that no approval lets through,
  whatever element, script, timer, callback or native ``submit`` triggered it
  (#698, #700).  An approved step lets only its target's payment form through,
  briefly past the step for that form's deferred submit.  A cancelled submit
  is asked of the owner bound to that form and the digest of what it would
  send (hidden amounts included); once exactly that is approved, the worker
  releases the held submit (``release_submit``).  A press whose label or
  nearby text commits a purchase (the fixed ``COMMIT_*`` floor), or that the
  worker declared ``payment``, needs approval too.  #619 (owner decision
  2026-11-03): these deterministic checks are the browser's one payment gate;
  the per-press AI judgment that used to sit beside them is removed.  Where the
  request leaves is the held non-GET payment-form submit, approved bound to the
  digest of exactly what it sends (amount and payee fields included).
* **Page confirmations.**  A page's own ``confirm()`` during a step is
  accepted unless its question is a payment question (``commit_question``) or
  the page shows a payment field; those are accepted only for a press the owner
  approved.  A declined one is returned in the step's ``dialogs`` (#174, #619).

Engine (#680): ``WebKitWorkerDriver`` drives ``personal_agent.browser_worker``,
a subprocess that owns the Cocoa run loop and a ``WKWebView`` with an
in-memory website data store.  Sign-in cookies live only in that memory and
in the encrypted jar (``browser_jar``) whose key is in the macOS Keychain.
The capability is macOS-only during the pilot; elsewhere, or without PyObjC,
it is reported unavailable (``browser_unavailable_platform``) with no
fallback engine.

Reuse: Apple's WebKit through PyObjC (MIT) for the commodity browser
mechanics; ``cryptography`` Fernet (as ``EncryptedCalendarSecretStore``) and
the macOS Keychain for the jar; ``ToolError``, the Work budget, the lookup
redactor and the exact-approval binding are the existing Still symbols.  No
site, provider or category is named anywhere in this module.
"""
from .messages import msg
import functools
import hashlib
import hmac
import unicodedata
import importlib.util
import ipaddress
import itertools
import json
import logging
import os
import queue
import shutil
import re
import secrets
import subprocess
import sys
import threading
import time
from typing import NamedTuple
import unicodedata
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit, urlunsplit, unquote_plus
from zoneinfo import available_timezones

from .agent_runtime import ToolError, WorkBudget, effect_fence_error
from .bounded_execution import SECRET_PATTERN
from .browser_jar import (JAR_NAME, SERVICE as JAR_SERVICE, CookieJar, JarError, latest_token_expiry, platform_key,
                          site_marks, store_account, unexpired)
from .browser_worker import (LAYOUTS, PAYMENT_TOKENS, SECRET_TOKENS, authorization_blocked, authorization_host,
                             authorization_redirect_host, destination_refusal, qr_links, remote_fields)
from .context_observations import valid_timezone

#: The model's declared effect class of one action.
EFFECTS = ('read', 'navigate', 'mutate', 'payment')
#: Field ``autocomplete`` tokens whose values never reach the model or Evidence.
GUARDED_AUTOCOMPLETE = frozenset(SECRET_TOKENS)   # one set, shared with the worker's submitted-state digest
#: Fields where typing (and any button of the enclosing form) needs approval.
PAYMENT_AUTOCOMPLETE = frozenset(PAYMENT_TOKENS)   # one set, shared with the worker's page-lifetime guard
TEXT_LIMIT = 6000
ELEMENT_LIMIT = 80
#: #925: the most elements one snapshot numbers (the worker reads up to 300).  The page
#: state lists the first ``ELEMENT_LIMIT``; ``browser_find`` and a click reach them all.
READ_ELEMENT_LIMIT = 300
#: #925: how much nearby text (e.g. its product card) a ``browser_find`` element match carries.
NEAR_LIMIT = 120
NAME_LIMIT = 120
VALUE_LIMIT = 200
FIND_LINES = 12
ACTION_TIMEOUT_SECONDS = 20
#: #11: a ``browser_read`` may first scroll the page to its end up to this many
#: times, within ``LOAD_MORE_SECONDS``, to load rows a list adds only when scrolled.
LOAD_MORE_ROUNDS = 5
LOAD_MORE_SECONDS = 15.0
LOAD_MORE_STOPS = frozenset({'no_progress', 'bound', 'time', 'stopped'})
#: The worker's own grace past its cap (``op_load_more``'s deadline), plus a second
#: for the snapshot after it: the part of the Work's time a load-more cannot use.
LOAD_MORE_RESERVE_SECONDS = 3.0
#: #244: how often a waiting load-more request asks whether the owner stopped the Work.
STOP_POLL_SECONDS = 0.25
LOAD_MORE_ARGUMENT_TEXT = 'load_more는 1부터 5까지의 횟수입니다.'
#: #617: said with the page it is true of: a driver without load-more still returns the current page.
LOAD_MORE_UNAVAILABLE_TEXT = msg('browser_session.load_more_unavailable')
LOGIN_WINDOW_SECONDS = 1800
WORK_BROWSER_SETTINGS_LIMIT = 256
PRESENTATION_LOCALE = re.compile(
    r'([a-z]{2,3})(?:-([a-z]{4}))?(?:-([a-z]{2}|[0-9]{3}))?'
    r'((?:-(?:[a-z0-9]{5,8}|[0-9][a-z0-9]{3}))*)', re.ASCII | re.IGNORECASE)
REDACTED = '[가림]'

CANCELLED_NOTE = '승인 없이 시도된 결제 양식 제출을 멈췄습니다'
APPROVAL_TEXT = '결제 단계는 승인이 필요합니다. 소유자가 이 단계를 승인하면 이 요청을 한 번만 이어서 처리합니다.'
#: #2125: a press or typing step that needs the owner's approval is not asked about without the AI's own words.
STEP_WORDS_REQUIRED = ('this step needs the owner\'s approval, and the owner is asked only with approval_note: one or two short '
                       'sentences in the owner\'s language saying what happens on the site if they approve, whether anything '
                       'changes, and which of their requests it is for. A label or text on the page does not say that. If you '
                       'do not know what this control does, read the page first (browser_read, browser_find) or take another '
                       'way, such as opening an address; if it stays unclear, say so in the note instead of guessing. The note '
                       'never repeats a password, card number or code. Nothing '
                       'was done and no approval was requested; call again with approval_note.')
LOGIN_REQUIRED_TEXT = '이 페이지는 로그인이 필요합니다. 설정의 브라우저 로그인 세션에서 "로그인 창 열기"로 먼저 로그인해 주세요. Still은 비밀번호를 입력하지 않습니다.'
TIMEOUT_TEXT = '브라우저 동작이 시간 안에 끝나지 않았습니다.'
DESTINATION_CHECK_TIMEOUT_TEXT = msg('browser.destination_check_timeout')
DESTINATION_CHECK_FAILED_TEXT = msg('browser.destination_check_failed')
UNSUPPORTED_NAVIGATION_TEXT = msg('browser.unsupported_navigation')
FAILED_TEXT = '브라우저 동작을 실행하지 못했습니다.'
#: #932: the address's name has no DNS record (a typo or a guessed subdomain such as www.).
HOST_NOT_FOUND_TEXT = ('이 주소의 도메인을 찾을 수 없습니다(DNS에 없는 이름). 오타나 없는 하위 도메인(예: www.)일 수 있으니, '
                       '주소를 고치거나 검색으로 정확한 주소를 확인한 뒤 다시 여세요.')
#: #942: the name exists but no site answers at that address (often a guessed domain).
HOST_UNREACHABLE_TEXT = ('이 주소의 사이트에 연결할 수 없습니다(연결 거부·보안 연결 실패·시간 초과). 주소가 맞는지 확인하거나, '
                         '로그인된 사이트 목록이나 검색으로 정확한 주소를 찾은 뒤 다시 여세요.')
#: #1890: the site answered but its certificate or secure connection failed. The text names that cause
#: and does not send the model to another address; an http:// fallback is never tried.
TLS_FAILED_TEXT = ('사이트 인증서가 이 주소와 맞지 않거나 보안 연결을 확인할 수 없어요. 사이트 쪽 인증서 문제일 수 있어서 '
                   '주소를 바꾸는 것으로 해결되지 않을 수 있어요. 안전하지 않은 http로 대신 열지 않아요.')
BUSY_TEXT = '브라우저 프로필을 다른 작업 또는 로그인 창이 사용하고 있어 지금은 실행하지 않았습니다.'
#: #1572: the refusal names what holds the profile, so the model does not retry the same unavailable resource.
BUSY_LOGIN_TEXT = ('소유자의 로그인 창이 브라우저 프로필을 쓰고 있어 지금은 실행하지 않았습니다. 같은 동작을 다시 시도하지 마세요. '
                   '소유자가 그 창에서 로그인하면 그 창을 연 요청이 이어집니다. 로그인하지 않을 거라면 settings_read(category=browser)로 '
                   '열린 로그인 창을 확인하고, settings_change(category=browser, setting=close_login)로 닫을지 소유자에게 확인받으세요.')
BUSY_WORK_TEXT = ('다른 작업이 브라우저 프로필을 쓰고 있어 지금은 실행하지 않았습니다. 그 작업이 끝나면 다시 쓸 수 있으니 같은 동작을 곧바로 '
                  '반복하지 말고, 브라우저 없이 할 수 있는 일을 하거나 그렇게 답하세요.')
NO_PAGE_TEXT = '열린 페이지가 없습니다. 먼저 browser_open으로 페이지를 여세요.'
WORKER_DELETE_FAILED_TEXT = ('저장된 로그인 세션은 지웠지만 실행 중인 브라우저에서 지우지 못했습니다. 그 브라우저를 멈췄고 '
                             '그 안의 내용은 저장하지 않습니다.')
KEY_DELETE_FAILED_TEXT = ('로그인 세션은 삭제했지만 macOS 키체인의 암호화 키는 지우지 못했습니다. 키체인 접근 앱에서 '
                          '"personal-agentos.browser-jar" 항목을 직접 삭제할 수 있습니다.')
BLOCKED_TEXT = ('이 컴퓨터나 내부 네트워크(루프백·사설·링크 로컬·.local) 주소는 브라우저로 열지 않습니다. '
                '공개 웹 주소만 열 수 있습니다.')
UNAVAILABLE_TEXT = '이 작업 경로에는 브라우저 기능이 연결되어 있지 않습니다.'
#: #636: the stable code of a press or typing step Still refused on the pages of the provider a
#: re-sign-in goes through: only a provider that returns to the site asking nothing completes it.
PROVIDER_INTERACTION_CODE = 'provider_interaction_refused'
#: #615: the worker's reason a navigation was refused, as the model reads it (OWASP SSRF: the scheme
#: is checked first, then the resolved address; a check that could not finish is not a verdict).
NAVIGATION_REFUSALS = {
    'unsupported_navigation': UNSUPPORTED_NAVIGATION_TEXT,
    'destination_check_timeout': DESTINATION_CHECK_TIMEOUT_TEXT,
    'destination_check_failed': DESTINATION_CHECK_FAILED_TEXT,
    'blocked_destination': BLOCKED_TEXT,
    'provider_sign_in_off': msg('browser.provider_sign_in_off'),
}
#: #619: said only of a non-GET form post (a GET form is a page load and goes through
#: on an unknown answer); it no longer tells the AI to ask for a payment approval.
SUBMIT_REFUSED_TEXT = ('페이지가 이 양식 전송(POST)이 결제 양식인지 제때 답하지 않아 보내지 않았습니다. 아무것도 '
                       '전송되지 않았습니다. 페이지를 다시 읽고 같은 단계를 다시 실행하세요. 결제 양식이면 Still이 그 '
                       '전송 내용 그대로 주인에게 묻습니다.')
LOGIN_WINDOW_TEXT = ('로그인 창에서 직접 로그인한 뒤 창을 닫아 주세요. Still은 입력 내용을 보지 않으며, 창을 닫으면 '
                     '로그인 세션을 암호화해 저장합니다.')
LIMITATION_TEXT = ('카드번호·CVC·일회용 코드 입력, 그 양식의 버튼, 한국어·영어·일본어·중국어의 흔한 결제·구매·주문 '
                   '표현이 이름이나 글자에 있는 버튼과 링크는 승인 없이 실행하지 않습니다. 저장된 결제수단으로 결제하는 '
                   '버튼이라도 그런 표현이 없으면(글자 없는 아이콘 버튼, “계속”, 다른 언어, 긴 링크 제목 속 단어 등) '
                   '감지하지 못하며, 예약(“예약하기”)은 결제로 보지 않습니다.')


# --- element classification (deterministic, site-independent) ---------------

def autocomplete_field(value):
    """The field-name token of an HTML ``autocomplete`` attribute.

    The attribute is a token list (HTML Living Standard, "autofill detail
    tokens"): an optional ``section-*`` token, an optional ``shipping`` or
    ``billing`` token, an optional contact token (``home``/``work``/``mobile``/
    ``fax``/``pager``), the field name, and an optional trailing ``webauthn``.
    The field name is therefore the last token once ``webauthn`` is removed:
    ``section-checkout billing cc-number`` is ``cc-number``.
    """
    tokens = str(value or '').strip().lower().split()
    if tokens and tokens[-1] == 'webauthn':
        tokens = tokens[:-1]
    return tokens[-1] if tokens else ''


def _autocomplete(element):
    return autocomplete_field(element.get('autocomplete'))


def guarded_field(element):
    """A field whose value is session or credential material: never returned."""
    return element.get('type') == 'password' or _autocomplete(element) in GUARDED_AUTOCOMPLETE


def payment_field(element):
    """A field typing into which needs the owner's per-step approval."""
    return element.get('type') == 'password' or _autocomplete(element) in PAYMENT_AUTOCOMPLETE


def button_like(element):
    return element.get('role') == 'button' or element.get('tag') == 'button'


#: #758: language-level signals that pressing a control commits a purchase or
#: a payment.  A stored payment method (one-click checkout) or a card field hosted in
#: another origin's frame leaves no card field on the page and the charge may be a
#: ``fetch``, so the press itself needs the owner's approval.  Deliberately
#: over-inclusive (a false match only asks the owner); no site, provider or task is
#: named.  ``COMMIT_PHRASES`` match anywhere; ``COMMIT_VERBS`` (a bare verb, which
#: article and search-result titles also carry) only in a short name or on a control
#: that is not a link.  Nouns naming a history, method or policy page are left out.
COMMIT_PHRASES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\bplace\s+(?:your\s+|the\s+|an\s+)?order\b",
    r"\b(?:order|buy|pay|upgrade|subscribe)\s+now\b",
    r"\b(?:confirm|complete|submit|finish)\s+(?:your\s+|the\s+)?(?:order|payment|purchase|checkout|subscription)\b",
    r"\bstart\s+(?:your\s+|a\s+|the\s+)?(?:free\s+)?(?:trial|subscription|membership)\b",
    r"\bexpress\s+checkout\b",
    r"\b(?:send|transfer)\s+(?:the\s+)?(?:money|funds|[$€£¥₩]\s*\d)",
    r"\b(?:pay|buy)\b\s*[$€£¥₩]?\s*\d",
    r"\btop\s*-?\s*up\b",
    r"(?:결제|구매|주문|구독|후원|충전|송금|이체)\s*(?:하기|진행|완료|확정|신청|시작)",
    r"(?:바로|즉시|지금)\s*(?:결제|구매|주문)|간편\s*결제|정기\s*결제",
    r"\d+\s*개\s*(?:구매|주문)",
    r"\d[\d,.]*\s*원\s*(?:결제|구매|주문)",
    r"注文(?:する|を確定|確定)|購入(?:する|手続き|確定)",
    r"立即(?:购买|購買|订购|訂購|支付|付款)|提交(?:订单|訂單)|确认(?:支付|付款)|確認(?:支付|付款)",
))
COMMIT_VERBS = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    r"\b(?:pay|buy|purchase)\b(?!\s+(?:history|methods?|options?|policy|details|guide)\b)",
    r"\b(?:subscribe|donate)\b",
    r"^\s*(?:order|renew)\b(?!\s+(?:history|status|details|tracking|summary|number|info)\b)",
    r"購入(?!履歴|方法)|支払(?!い?方法)|決済(?!方法)|寄付|送金|チャージ",
    r"支付(?!方式|方法|宝|寶)|付款(?!方式|方法)|购买(?!方式|方法|记录)|購買(?!方式|方法|紀錄)|下单|下單|订购|訂購|充值|转账|轉帳|捐款|订阅|訂閱",
))
#: #899 (owner decision 2026-09-30: judge a link by where it goes): a label *ending*
#: in a commit noun ("구매", "결제 ₩12,000").  On a control that is not a navigating
#: link this counts as before.  A navigating link - an http(s) address with no inline
#: click handler (``nav_link``, measured by the worker) - only opens a page, so there
#: it counts only when the noun is the whole label: "자주구매" or "재구매" is the name
#: of a list page.  A ``#``/``javascript:``/``onclick`` link is judged as a button.
COMMIT_NOUN_END = re.compile(r"(?:결제|구매|주문|송금|이체)\s*(?:$|[\d(₩])")
COMMIT_NOUN_ALONE = re.compile(r"^(?:결제|구매|주문|송금|이체)\s*(?:$|[\d(₩])")
#: A commit noun followed by a price ("세제 구매 ₩12,000") names a purchase wherever it
#: stands, so it counts on a navigating link too (#905 review).
COMMIT_NOUN_PRICE = re.compile(r"(?:결제|구매|주문|송금|이체)\s*[\d(₩]")
#: A name at most this long is a control's label, not an article or result title.
COMMIT_SHORT = 24
#: A pressable ancestor's text longer than this is a content wrapper, not a control (#758).
ANCESTOR_TEXT_LIMIT = 200
def _commit_text(text):
    """NFKC, without format characters (zero-width and the like a page could hide inside a word)."""
    text = unicodedata.normalize('NFKC', str(text or ''))
    return ' '.join(''.join(char for char in text if unicodedata.category(char) != 'Cf').split())


#: Letters that show nothing (the Hangul fillers), so a name made of them is no name.
_BLANK_LETTERS = frozenset(map(chr, (0x115f, 0x1160, 0x3164, 0xffa0)))


def one_line(text):
    """``text`` on one line, without control, invisible or direction characters (#2125)."""
    kept = (' ' if char.isspace() else char for char in str(text or '')
            if char.isspace() or unicodedata.category(char)[0] != 'C' and char not in _BLANK_LETTERS)
    return ' '.join(''.join(kept).split())


#: #2125: how much of a page's own words Still's line on an approval quotes; the exact request keeps all of them.
PAGE_LABEL_CHARS = 120
#: Every character that could end the quote a page's words stand in.
_DOUBLE_QUOTES = dict.fromkeys(map(ord, '"\u201c\u201d\u201e\u201f\u00ab\u00bb\u300c\u300d\u300e\u300f\u301d\u301e\u301f\uff02\u2033\u2036\u02ba\u02dd\u275d\u275e'), "'")


def page_label(text, limit=PAGE_LABEL_CHARS):
    """A page's own words as Still's approval line quotes them (#2125), or '' when they name nothing.

    The words stand inside double quotes on one bounded line and cannot close them, so a page cannot
    continue the line as if Still wrote it.
    """
    text = one_line(text).translate(_DOUBLE_QUOTES)
    if not any(char.isalnum() for char in text):
        return ''
    return text if len(text) <= limit else text[:limit - 1].rstrip() + '…'


def approval_words(args, element):
    """The AI's own words for the step it asks to run (``approval_note``, #953/#2125), or ''.

    The words only describe: they are no part of the binding.  Repeating the control's label says
    nothing about what the step does, so it counts as none.
    """
    from .code_run import approval_note_text
    words = one_line(approval_note_text(args.get('approval_note')))
    said = page_label(words).strip(" .!'").casefold()
    return words if said and said not in page_label(element.get('name'), NAME_LIMIT).casefold() else ''


def repeats_text(words, text):
    """Whether ``words`` carry the typed ``text`` (#2125), however it is spaced or punctuated.

    A number is found among the numbers of ``words`` (a short one only whole), other text of three
    letters only as a whole word, so an ordinary number or word is not taken for the typed one.
    """
    words, text = (unicodedata.normalize('NFKC', str(value or '')).casefold() for value in (words, text))
    typed = ''.join(char for char in text if char.isalnum())
    if len(typed) < 3:
        return False
    if typed.isdecimal():
        numbers = [''.join(filter(str.isdecimal, run)) for run in re.findall(r'\d(?:[^\w]{0,3}\d)*', words)]
        return typed in numbers or len(typed) > 3 and any(typed in number for number in numbers)
    if len(typed) == 3:
        return typed in re.findall(r'\w+', words)
    return typed in ''.join(char for char in words if char.isalnum())


def credential_input(element, text):
    """Whether what is typed may be a credential, a card value or a one-time code (#2125): by the field's
    markup, by its name, or by the text's own shape.  Anything else the owner reads as it is, an amount too."""
    from .context_inbox import SENSITIVE
    return bool(element['payment'] or element['guarded'] or sensitive_name(element.get('name') or '')
                or SENSITIVE.search(text))


def held_submit_line(record):
    """What approving a submit Still held does (#2125): that form is sent, to that address.  Still observed both."""
    where, _ = mediate_url(page_reference(record.get('action')))
    kind = 'browser.held_submit' if record.get('payment') is False else 'browser.held_payment_submit'
    return msg(kind, where=page_label(where, 200) or '?')


class StepInput(NamedTuple):
    """The last press or typing sent to the page: its description, exact step and write ticket."""
    description: str
    press: dict | None = None
    ticket: dict | None = None


class HeldSubmit(NamedTuple):
    """A non-payment submit the page holds for the owner, and the exact step that set it off (#2206)."""
    record: dict
    description: str
    press: dict | None


def approval_summary(words, line):
    """What an approval says before its exact request: the AI's words, then Still's own line of what runs."""
    line = ' '.join(str(line).splitlines())
    return f'{words}\n\n{line}' if words else line


def step_posted(message):
    """``{'posted': bool}`` when the worker reported whether the step started a non-GET form submission (#899)."""
    value = message.get('posted') if isinstance(message, dict) else None
    return {'posted': value} if isinstance(value, bool) else {}


def observe_step(page, answer, approved):
    """Add what Still observed of one click or typing step to its result (#899).

    ``observed_step`` exists only when the driver reported ``posted``: whether
    the page started a non-GET form submission during the step, and whether the
    step spent an owner approval (a guarded payment or commit control).  A
    ``fetch``/XHR request is not observable here (#758), so this narrows, never
    proves, what the step changed; re-delegation also requires the call's own
    declared ``read``/``navigate`` (``agent_runtime.page_load_only``).
    """
    if isinstance(answer, dict) and isinstance(answer.get('posted'), bool):
        page['observed_step'] = {'posted': answer['posted'], 'approved': bool(approved)}
    return page


def commit_name(name, link=False):
    """The text carries a purchase or payment commitment signal (#758).

    NFKC-normalised with format characters removed, so full-width letters or a
    zero-width character inside a word do not hide it.  On a link, a bare verb
    counts only in a short name (a link titled with a verb is usually an article).
    """
    text = _commit_text(name)
    if not text:
        return False
    if any(pattern.search(text) for pattern in COMMIT_PHRASES):
        return True
    if (COMMIT_NOUN_ALONE if link else COMMIT_NOUN_END).search(text) or COMMIT_NOUN_PRICE.search(text):
        return True
    return (not link or len(text) <= COMMIT_SHORT) and any(pattern.search(text) for pattern in COMMIT_VERBS)


#: #936: a site's own confirmation question that a purchase, payment or transfer hangs on.
#: Deliberately over-inclusive (a false match only leaves the question unconfirmed and says so).
#: #619 (owner decision on Codex P1, #626): the #936 table unchanged, with no exclusion of any kind;
#: it only widens: an amount of money counts, and so do any form of "order" ("reorder", "ordering") and 订单.
#: "Cancel this order?" is declined unless the owner approved the press: a false positive costs one
#: step, a missed purchase question could charge the owner.
COMMIT_QUESTION = re.compile(
    r"결제|구매|주문|송금|이체|충전|구독|후원|\b(?:pay(?:ment)?|purchase|checkout|(?:re)?order\w*|subscri\w*|donat\w*|transfer)\b"
    r"|注文|購入|支払|決済|送金|支付|付款|购买|購買|下单|下單|订购|訂購|订单|訂單|转账|轉帳"
    r"|[$€£¥₩]\s*\d|\d[\d,.]*\s*(?:원|円|元)", re.IGNORECASE)


def commit_question(text):
    """A confirmation question that may commit a purchase or payment (#936, #619)."""
    text = _commit_text(text)
    return bool(text) and (commit_name(text) or bool(COMMIT_QUESTION.search(text)))


#: #936: what a page's own alert/confirm/prompt during a step said, and how it was answered.
DIALOG_KINDS = ('alert', 'confirm', 'prompt')
DIALOG_OUTCOMES = {
    'accepted': '확인을 눌렀습니다',
    'shown': '알림을 닫았습니다',
    'declined': '취소했습니다',
    'declined_payment': '결제·주문 확인이라 주인 승인 없이 확인하지 않았습니다',
    'dismissed': '입력 창을 닫았습니다',
    'owner': '이 기기에서 주인이 답했습니다',
}
DIALOG_TEXT_LIMIT = 200


def page_shows_payment(snapshot):
    """#937 review: the page shows a payment field, so a confirmation there may commit a charge."""
    return any(row.get('payment') for row in snapshot.get('_elements') or ())


def step_dialogs(message):
    """The bounded ``[{kind, message, outcome}]`` a worker step reported (#936)."""
    rows = message.get('dialogs') if isinstance(message, dict) else None
    out = []
    for row in (rows if isinstance(rows, list) else [])[:5]:
        if not isinstance(row, dict) or row.get('kind') not in DIALOG_KINDS or row.get('outcome') not in DIALOG_OUTCOMES:
            continue
        out.append({'kind': row['kind'], 'message': str(row.get('message') or '')[:DIALOG_TEXT_LIMIT],
                    'outcome': row['outcome']})
    return out


def _text_parts(value):
    """A worker ``name | own text`` pair as its separate texts."""
    return [part for part in str(value or '').split(' | ') if part.strip()]


def commit_control(element):
    """Pressing it can commit a payment (#758).

    A pressable control (anything but a field that takes a value) whose accessible
    name or own text (content, descendant image alt/svg title/aria-label, button
    value) carries a commitment signal; or one whose ``<label>`` forwards the press
    to such a control; or one inside such a control (a press bubbles to it).
    """
    return bool(_commit_match(element))


def _is_link(element):
    """A link that goes somewhere; a styled ``href="#"``/``javascript:`` link is a button (#758)."""
    # #899 review P3-1: without the worker's measurement a link is judged as a button.
    return bool(element.get('nav_link'))


def _commit_match(element):
    """The text that makes a press a commitment (#758), or ''.

    Its own name and text (a bare verb on a navigating link only in a short name),
    the control its label forwards to, and its pressable ancestors whose text is
    control-sized (a longer one is a content wrapper).
    """
    if element.get('pressable', True):
        link = _is_link(element)
        for text in (element.get('name'), *_text_parts(element.get('own_text'))):
            if commit_name(text, link):
                return _commit_text(text)
    for text in _text_parts(element.get('label_name')):
        if commit_name(text):
            return _commit_text(text)
    for ancestor in str(element.get('ancestor_text') or '').split(' || '):
        # A pressable ancestor with a control-sized text is judged like a button; a long one
        # (an app root or content wrapper with a click handler) is content, not a control.
        parts = _text_parts(ancestor)
        if any(len(_commit_text(text)) > ANCESTOR_TEXT_LIMIT for text in parts):
            continue
        for text in parts:
            if commit_name(text):
                return _commit_text(text)
    return ''


def commit_detail(element):
    """The text that made a press a commitment and what is around it, for the owner's prompt (#758)."""
    return _commit_match(element)[:60], _commit_text(element.get('context'))[:160]


def payment_forms(elements):
    """Ids of the forms that contain a payment/credential field."""
    return {element.get('form') for element in elements if element.get('form') is not None and payment_field(element)}


def cancelled_note(record):
    """The owner-facing note naming the form whose submit was cancelled (its page, no query)."""
    if not isinstance(record, dict):
        return ''
    where, _ = mediate_url(page_reference(record.get('action')))
    return f' · {CANCELLED_NOTE}: {where[:200]}' if where else f' · {CANCELLED_NOTE}'


def forwards_to_payment_form(element, forms):
    """Its ``<label>`` forwards a press to a control of one of ``forms`` (#698).

    ``label_form`` is the form of the labeled control of the ``<label>`` the
    element is, or sits inside, when that control is another element: the
    ``for`` target, else the first labelable descendant (HTML's
    ``label.control``).  A click there activates that control, so a span inside
    ``<label for=pay>`` presses the pay button even outside the pay form.
    """
    return element.get('label_form') is not None and element['label_form'] in forms


def guarded_submit(element, elements):
    """A button of a form that contains a payment/credential field, or an element forwarding to one."""
    forms = payment_forms(elements)
    return ((button_like(element) and element.get('form') is not None and element['form'] in forms)
            or forwards_to_payment_form(element, forms))


USERNAME_TYPES = frozenset({'text', 'email', 'tel', ''})


def login_form_present(elements, redirected=False):
    """Generic login detection: a password field asking for the current password.

    True when a ``password`` input (not ``new-password``) sits in a form that
    also has a username-like text/email/tel field, or when the navigation was
    redirected to a page with such a password field.  A change-password form
    or a lone password field on an account page is not a login wall.  #2235:
    nor is a form that also takes free writing (a ``textarea``): there the
    password belongs to the post (a guest comment on a public article),
    unless the page itself declares it ``current-password``.  No site, path
    or wording is consulted.
    """
    writing = {other.get('form') for other in elements if other.get('tag') == 'textarea' and other.get('form') is not None}
    for element in elements:
        if element.get('type') != 'password' or _autocomplete(element) == 'new-password':
            continue
        form = element.get('form')
        if form in writing and _autocomplete(element) != 'current-password':
            continue
        if redirected:
            return True
        partners = [other for other in elements if other is not element and other.get('form') == form
                    and other.get('tag') == 'input' and str(other.get('type') or '').lower() in USERNAME_TYPES]
        if form is not None and partners:
            return True
        # #949: a page may leave both fields outside any <form> (a script submits them).  Only
        # the plain pair counts: one password field on the page and one formless username-like
        # field, so an account page with a search box and password changes is not a login wall.
        if form is None and len(partners) == 1 and sum(1 for other in elements if other.get('type') == 'password') == 1:
            return True
    return False


#: #971: what the self-set/marked write gate answers for a press that is a plain link:
#: the session opens the link's address as ``browser_open`` instead of pressing it.
FOLLOW_LINK = 'follow_link'
#: The worker cuts an address at this length; an address that long may be cut, so it is not followed.
LINK_ADDRESS_LIMIT = 2000


def link_address(element):
    """#971: the address a press on ``element`` would open, when it is a plain link; else ''.

    Only Still's own snapshot decides: the worker's ``nav_link`` measurement (an ``<a>``
    with a non-empty http(s) address, no ``role=button`` and no press handler the DOM
    exposes, #899), a pressable control whose ``<label>`` forwards no press, and not a
    payment field.  The page's text, the element's name and the model's words play no
    part, so page text cannot make a button read as a link.  HTML defines activating
    such a link as following it (a GET navigation to ``href``); the session then does
    exactly that by opening the address, so a handler the DOM does not expose
    (``addEventListener``) never runs on this press.  Whether it carries a payment or
    commit signal is the caller's floor and is checked before this.
    """
    href = str(element.get('href') or '')
    if (element.get('tag') != 'a' or element.get('nav_link') is not True or element.get('pressable') is False
            or element.get('label_form') is not None or element.get('payment') or element.get('guarded')
            or element.get('forwards_payment') or not href or len(href) >= LINK_ADDRESS_LIMIT):
        return ''
    try:
        parts = urlsplit(href)
    except ValueError:
        return ''
    return href if parts.scheme in ('http', 'https') and parts.netloc else ''


def target_key(element):
    """The stable descriptor an approval is bound to (not the list number, which shifts)."""
    return '|'.join(str(element.get(key) or '') for key in ('role', 'name', 'tag', 'type', 'autocomplete', 'form'))


def digest(text):
    return hashlib.sha256(str(text or '').encode()).hexdigest()


def _host(parts):
    """``host[:port]`` of a split URL, without any userinfo."""
    try:
        host, port = parts.hostname or '', parts.port
    except ValueError:
        host, port = parts.hostname or '', None
    if ':' in host:
        host = f'[{host}]'
    return f'{host}:{port}' if port else host


def page_reference(url):
    """A URL without userinfo, query and fragment: what Evidence and approvals may carry."""
    try:
        parts = urlsplit(str(url or ''))
    except ValueError:
        return ''
    return urlunsplit((parts.scheme, _host(parts), parts.path, '', ''))


def site_origin(url):
    """The HTTP(S) origin of the page bound to a payment step."""
    try:
        parts = urlsplit(str(url or ''))
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        return None
    if (parts.scheme, port) in (('http', 80), ('https', 443)):
        parts = parts._replace(netloc=f'[{parts.hostname}]' if ':' in parts.hostname else parts.hostname)
    return f'{parts.scheme}://{_host(parts)}'


def step_origins(url, action=''):
    """#1849 review: every site origin a browser step goes through, the page's first, then its form's action origin.

    On the payment floor the action origin counts whatever the form's method: a payment is no navigation.
    """
    return list(dict.fromkeys(origin for origin in (site_origin(url), site_origin(action) if action else None)
                              if origin)) or [None]


def autonomy_scope(origins):
    """The ``payment_autonomy`` keywords for ``step_origins``: the page's as ``capability``, any other as ``also``."""
    return {'capability': origins[0], **({'also': tuple(origins[1:])} if len(origins) > 1 else {})}


def login_window_url(url):
    """#340: the in-memory window address keeps its query, never userinfo."""
    try:
        parts = urlsplit(str(url or ''))
        return parts._replace(netloc=parts.netloc.rsplit('@', 1)[-1]).geturl()
    except ValueError:
        return ''


#: Binding fields, in order.  ``argument_digest`` is the normalized step
#: argument (the typed text, the clicked target, the opened URL) and
#: ``state_digest`` the relevant current page state, so an approval never
#: covers different text or a changed form (price, quantity, terms).
BINDING_FIELDS = ('work_id', 'action', 'page_digest', 'target_digest', 'argument_digest', 'state_digest')


def step_binding(work_id, action, url, element_key, argument='', state=''):
    """What one approval is bound to: Work, action, page, target, arguments and page state."""
    return {'work_id': work_id, 'action': action, 'page_digest': digest(page_reference(url)),
            'target_digest': digest(element_key), 'argument_digest': digest(argument), 'state_digest': digest(state)}


def presentation_locale(value):
    """Canonical casing for the browser's RFC 5646 language/script/region/variant subset."""
    if value is None or value == '':
        return None
    match = PRESENTATION_LOCALE.fullmatch(value) if isinstance(value, str) and len(value) <= 35 else None
    if match is None:
        raise ValueError('locale must be a BCP 47 language tag such as en-US or zh-Hans-CN.')
    language, script, region, variants = match.groups()
    subtags = [language.lower()]
    if script:
        subtags.append(script.title())
    if region:
        subtags.append(region.upper())
    return '-'.join(subtags) + variants.lower()


@functools.lru_cache(maxsize=1)
def _presentation_timezones():
    return {name.lower(): name for name in available_timezones()
            if name not in ('Factory', 'localtime', 'posixrules') and not name.startswith(('posix/', 'right/'))}


def presentation_timezone(value):
    """An IANA time zone in canonical case, or None when omitted."""
    if value is None or value == '':
        return None
    canonical = _presentation_timezones().get(value.lower()) if isinstance(value, str) else None
    validated = valid_timezone(canonical if canonical is not None else value)
    if canonical is None:
        raise ValueError('알 수 없는 시간대입니다. Asia/Seoul 같은 IANA 이름으로 입력하세요.')
    return validated


def _check_presentation(stored, requested):
    if any(value is not None and value != stored[key] for key, value in requested.items()):
        from .agent_runtime import not_run
        message = msg('browser.presentation_fixed', locale=stored['locale'] or '-', timezone=stored['timezone'] or '-')
        raise not_run(ToolError(message, 'presentation_fixed'))


def binding_digest(binding):
    return digest('|'.join(str(binding.get(key) or '') for key in BINDING_FIELDS))


def keyed_step_binding(store, binding):
    """Installation-keyed approval/effect identity; never persist guessable hashes.

    Shared with the existing browser and connector approval records. Keep the
    key and byte format stable so existing one-use approvals remain valid.
    """
    secret = store.secret('browser_step_secret', create=lambda: secrets.token_hex(32)).encode()
    keyed = lambda value: hmac.new(secret, str(value).encode(), hashlib.sha256).hexdigest()
    return {'digest': keyed(binding_digest(binding)), 'page_digest': keyed('page|' + binding['page_digest']),
            'target_digest': keyed('target|' + binding['target_digest']),
            'step_digest': keyed('step|' + binding['argument_digest'] + '|' + binding['state_digest'])}


def sensitive_name(value):
    """Whether a field's name says its value is a credential, a card value or a one-time code."""
    name=re.sub(r'[^a-z0-9가-힣]','',str(value).lower())
    return bool(any(part in name for part in
        ('password','secret','privatekey','passphrase','passwd','credential','authorization','cookie','securitycode','비밀번호','인증번호'))
        or name.endswith(('apikey','accesstoken','refreshtoken','sessiontoken','authtoken','bearertoken','idtoken'))
        or name in ('token','auth','cvv','cvc','csc','pin','pincode','otp','onetimecode','ccnumber','ccnum','cardnumber','cccsc','토큰','키'))


def action_input_safe(store, values, *, public=()):
    """Existing connector credential-structure guard, shared by API approvals.

    Inspect names, nested JSON/form input, known secrets and credential shapes
    before constructing approval cards. No masked value is silently approved.
    ``public`` (#1926) is as in ``redact_known_secrets``.
    """
    from .current_context import redact_known_secrets
    from .context_inbox import SENSITIVE
    pending=[values]
    while pending:
        value=pending.pop()
        if isinstance(value,dict):
            if any(sensitive_name(key) for key in value):return False
            fields=[(str(key).casefold(),item) for key,item in value.items()]
            if any(key=='value' for key,_ in fields) and any(sensitive_name(item) for key,item in fields if key in ('name','key','field')):return False
            pending.extend(value.values())
        elif isinstance(value,list):pending.extend(value)
        elif isinstance(value,str):
            if SENSITIVE.search(value) or redact_known_secrets(store,value,public=public)!=value:return False
            if '%' in value:
                decoded=unquote_plus(value)
                if decoded!=value:pending.append(decoded)
            if any(sensitive_name(match.group(1)) for match in re.finditer(r'([A-Za-z0-9가-힣_-]+)["\']?\s*[:=]',value)):return False
            if value.lstrip().startswith(('{','[')):
                try:pending.append(json.loads(value))
                except (ValueError,RecursionError):pass
    try:encoded=json.dumps(values,ensure_ascii=False,allow_nan=False)
    except (TypeError,ValueError,RecursionError):return False
    return not SENSITIVE.search(encoded) and redact_known_secrets(store,encoded,public=public)==encoded

# --- output mediation --------------------------------------------------------

def load_more_rounds(value):
    """``browser_read``'s ``load_more``: 0 when absent, else a count from 1 to ``LOAD_MORE_ROUNDS`` (#11)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return 0
    if isinstance(value, bool):
        raise ValueError(LOAD_MORE_ARGUMENT_TEXT)
    try:
        rounds = int(str(value).strip())
    except ValueError:
        raise ValueError(LOAD_MORE_ARGUMENT_TEXT) from None
    if not 0 <= rounds <= LOAD_MORE_ROUNDS:
        raise ValueError(LOAD_MORE_ARGUMENT_TEXT)
    return rounds


def scrub(text):
    """Redact credential-shaped tokens with the CLI prompt pattern."""
    return SECRET_PATTERN.subn(REDACTED, str(text or ''))


def mediate_url(url):
    """A model-visible URL: no userinfo, query or fragment; each path segment scrubbed.

    Returns ``(url, redacted_count)``.  A path segment that carries a
    credential-shaped token is replaced as a whole.
    """
    try:
        parts = urlsplit(str(url or ''))
    except ValueError:
        return '', 0
    removed = 0
    host, count = scrub(_host(parts))
    removed += count
    segments = []
    for segment in parts.path.split('/'):
        cleaned, count = scrub(segment)
        if count:
            removed += count
            cleaned = REDACTED
        segments.append(cleaned)
    return urlunsplit((parts.scheme, host, '/'.join(segments), '', '')), removed


def mediate_snapshot(raw, requested_url=None):
    """The only page state that may leave the driver.

    ``raw`` is a ``PageDriver.snapshot`` result.  Guarded field values are
    dropped, text and names are bounded and redacted, and the model sees a
    numbered element list ``{n, role, name, href?, value?}``.  The internal
    descriptor of each element stays in ``_elements`` for target resolution
    and the payment guard; it is never returned to the model.
    """
    raw = raw if isinstance(raw, dict) else {}
    elements = [element for element in (raw.get('elements') or []) if isinstance(element, dict)]
    text, redacted = scrub(str(raw.get('text') or '')[:TEXT_LIMIT * 2])
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    truncated = len(text) > TEXT_LIMIT
    text = text[:TEXT_LIMIT]
    redirected = bool(requested_url) and page_reference(requested_url) != page_reference(raw.get('url'))
    login_required = login_form_present(elements, redirected)
    visible = []
    internal = []
    for element in elements:
        if element.get('disabled'):
            continue
        name, count = scrub(str(element.get('name') or '')[:NAME_LIMIT])
        redacted += count
        row = {'n': len(visible) + 1, 'role': str(element.get('role') or element.get('tag') or 'element'), 'name': name}
        if element.get('href'):
            href, count = mediate_url(element['href'])
            redacted += count
            row['href'] = href[:400]
        if not guarded_field(element) and isinstance(element.get('value'), str) and element['value']:
            value, count = scrub(element['value'][:VALUE_LIMIT])
            redacted += count
            row['value'] = value
        if element.get('offscreen') is True:
            # #1575: in a closed menu or panel; a press now is refused (open the menu, or its href).
            row['offscreen'] = True
        near, count = scrub(' '.join(str(element.get('context') or '').split())[:NEAR_LIMIT])
        redacted += count
        if near:
            row['_near'] = near
        visible.append(row)
        internal.append({**{key: element.get(key) for key in ('index', 'role', 'name', 'tag', 'type', 'autocomplete', 'form',
                                                             'label_form', 'container')},
                         'n': row['n'], 'guarded': guarded_field(element), 'payment': payment_field(element),
                         'commit': commit_control(element), 'detail': commit_detail(element),
                         # #971: the worker's own measurement and the unmediated address, for ``link_address``.
                         'nav_link': element.get('nav_link') is True, 'pressable': element.get('pressable', True) is not False,
                         'href': str(element.get('href') or '') if element.get('tag') == 'a' else ''})
        if len(visible) >= READ_ELEMENT_LIMIT:
            break
    forms = payment_forms(elements)
    for row in internal:
        row['submit_guarded'] = guarded_submit(row, elements)
        row['forwards_payment'] = forwards_to_payment_form(row, forms)
    url, count = mediate_url(raw.get('url'))
    redacted += count
    title, count = scrub(str(raw.get('title') or '')[:200])
    redacted += count
    # #925: the page state lists the first ELEMENT_LIMIT rows; browser_find and a click
    # reach every numbered row (a content-heavy page fills the first ones with menus).
    listed = [{key: value for key, value in row.items() if not key.startswith('_')} for row in visible[:ELEMENT_LIMIT]]
    snapshot = {'url': url, 'title': title, 'text': text,
                'elements': listed, 'login_required': login_required, 'truncated': truncated,
                'redacted_values': redacted, 'signed_in': raw.get('_profile_signed_in') is not False}
    if len(visible) > ELEMENT_LIMIT:
        snapshot['more_elements'] = len(visible) - ELEMENT_LIMIT
    if len(elements) >= READ_ELEMENT_LIMIT or len(visible) >= READ_ELEMENT_LIMIT:
        # #926 review: the worker reads at most 300 controls; later ones are not numbered.
        snapshot['elements_capped'] = True
    snapshot['_rows'] = visible
    snapshot['_elements'] = internal
    snapshot['_form_field_names'] = {form: sorted({str(e.get('fieldName') or '') for e in elements if e.get('form') == form and e.get('fieldName')})
                                     for form in {e.get('form') for e in elements} if form is not None}
    snapshot['_form_actions'] = {form['id']: form.get('action') for form in raw.get('forms') or []
                                 if isinstance(form, dict) and 'id' in form}
    # #1192: each form's method, as the press-effect judgment's evidence (HTTP GET is safe, RFC 9110 §9.2.1).
    snapshot['_form_methods'] = {form['id']: str(form.get('method') or '').lower() for form in raw.get('forms') or []
                                 if isinstance(form, dict) and 'id' in form}
    # #1849 review: each form's record as the worker reports a held submit of it (position, method, action, and the
    # digest of its state with no submitter), so a submit held after an approved press is matched to that press's form.
    snapshot['_form_records'] = {form['id']: form_match(form) for form in raw.get('forms') or []
                                 if isinstance(form, dict) and 'id' in form}
    snapshot['_payment_forms'] = forms
    snapshot['_guarded_forms'] = forms | {form['id'] for form in raw.get('forms') or []
                                         if isinstance(form, dict) and 'id' in form and form.get('payment') is True}
    # Internal only (never returned): the unmediated page reference the
    # approval binds to, and the page state a guarded step is bound to.
    snapshot['_page'] = page_reference(raw.get('url'))
    # #340: only the login window consumes this address; public_view drops it.
    snapshot['_window_url'] = login_window_url(raw.get('url'))
    states, identities = page_states(raw, elements, text)
    snapshot['_states'] = states
    # Every payment form's identity and state (#698): part of every step's binding.
    snapshot['_payment_states'] = {identities[form_id]: states[form_id]
                                   for form_id in payment_forms(elements) if form_id in identities}
    return snapshot


def form_identity(form):
    """Which form: its position among the document's forms, its method and action page (no query)."""
    form = form if isinstance(form, dict) else {}
    return f"form {form.get('dom', '')}|{str(form.get('method') or '').lower()}|{page_reference(form.get('action'))}"


#: #1849 review: what ties a held submit to the form of an approved press (``form_match``).
FORM_MATCH_KEYS = ('dom', 'method', 'action', 'basis')


def form_match(form):
    """#1849 review: a form's position, method, action and state digest (``basis``), comparable across a snapshot's
    form and the worker's held-submit record; '' for what is missing."""
    form = form if isinstance(form, dict) else {}
    return {key: (str(form.get(key) if form.get(key) is not None else '').lower() if key == 'method'
                  else str(form.get(key) if form.get(key) is not None else '')) for key in FORM_MATCH_KEYS}


def same_held_form(approved, record):
    """#1849 review: whether the held submit ``record`` is exactly the form, in the same state, the approved press was
    in (``approved``: ``form_match`` of it).  No state digest on either side is no match (fail closed)."""
    if not isinstance(approved, dict) or not isinstance(record, dict):
        return False
    held = form_match(record)
    return bool(approved.get('basis')) and all(approved.get(key) == held[key] for key in FORM_MATCH_KEYS)


def bind_form_state(state, form):
    """Bind the worker's form identity and hidden values without putting them in the approval label."""
    if not form or not form.get('basis'):
        return state
    return state + '\n\x1e' + json.dumps(form, sort_keys=True)


def page_states(raw, elements, text):
    """Mediated page, container and form states, plus form identities.

    A form's state is its identity (``form_identity``), its mediated visible
    text (price, quantity, terms) and the mediated values of its non-guarded
    fields; guarded values (card, code, password) are never part of it.  A
    non-payment press outside any form uses its dialog or landmark's text
    when present, with the mediated page text as fallback.
    """
    forms, identities = {}, {}
    for form in raw.get('forms') or []:
        if isinstance(form, dict) and form.get('id') is not None:
            forms[form['id']] = scrub(str(form.get('text') or '')[:TEXT_LIMIT])[0]
            identities[form['id']] = form_identity(form)
    states = {None: text}
    for container in raw.get('containers') or []:
        if isinstance(container, dict) and container.get('id') is not None:
            states['container', container['id']] = scrub(str(container.get('text') or '')[:TEXT_LIMIT])[0]
    referenced = {element.get(key) for element in elements for key in ('form', 'label_form')}
    for form_id in referenced - {None}:
        identities.setdefault(form_id, f'form ?{form_id}')
        values = sorted((target_key(element), scrub(str(element.get('value') or ''))[0])
                        for element in elements if element.get('form') == form_id and not guarded_field(element))
        states[form_id] = (identities[form_id] + '\n' + forms.get(form_id, '') + '\n'
                           + '\n'.join(f'{key}={value}' for key, value in values))
    return states, identities


def public_view(snapshot):
    """The model-facing dict: everything but the internal element descriptors."""
    return {key: value for key, value in snapshot.items() if not key.startswith('_')}


#: #736: how many of the current page's elements a ``target_not_found`` names, and how long each name may be.
TARGET_HINT_ELEMENTS = 15
TARGET_HINT_NAME = 40


def element_hint(snapshot):
    """The current page's first elements as ``number name`` (mediated names, bounded), or ''.

    #736: returned with ``target_not_found`` so the model can pick a real
    element in one step instead of reading the page again.
    """
    rows = [row for row in snapshot.get('elements') or [] if isinstance(row, dict) and row.get('n') is not None]
    parts = []
    for row in rows[:TARGET_HINT_ELEMENTS]:
        name = ' '.join(str(row.get('name') or row.get('role') or '').split())[:TARGET_HINT_NAME]
        parts.append(f"{row['n']} {name}".strip())
    if not parts:
        return ''
    more = f' 외 {len(rows) - len(parts)}개' if len(rows) > len(parts) else ''
    return ' 현재 페이지의 요소: ' + ' · '.join(parts) + more + '.'


def resolve_target(snapshot, target):
    """The internal element ``target`` names: its list number or a visible-name match."""
    rows = snapshot.get('_elements') or []
    wanted = ' '.join(str(target or '').split())
    if not wanted:
        raise ToolError('target을 입력하세요: 요소 번호 또는 보이는 이름입니다.' + element_hint(snapshot), 'target_not_found')
    if wanted.isdigit():
        number = int(wanted)
        for row in rows:
            if row['n'] == number:
                return row
        raise ToolError(f'요소 번호 {number}은(는) 현재 페이지 목록에 없습니다.' + element_hint(snapshot), 'target_not_found')
    key = wanted.casefold()
    exact = [row for row in rows if ' '.join(str(row.get('name') or '').split()).casefold() == key]
    if len(exact) == 1:
        return exact[0]
    partial = exact or [row for row in rows if key in ' '.join(str(row.get('name') or '').split()).casefold()]
    if len(partial) == 1:
        return partial[0]
    if not partial:
        raise ToolError('일치하는 요소가 없습니다. 요소 목록에 있는 번호나 이름을 사용하세요.' + element_hint(snapshot),
                        'target_not_found')
    raise ToolError('여러 요소가 일치합니다: ' + ', '.join(f"{row['n']}" for row in partial[:8]) + '. 요소 번호로 지정하세요.',
                    'ambiguous_target')


def find_in_snapshot(snapshot, text):
    """Visible-text lines and elements containing ``text`` (case-insensitive)."""
    wanted = ' '.join(str(text or '').split()).casefold()
    if not wanted:
        raise ValueError('찾을 텍스트를 입력하세요.')
    lines = [line.strip() for line in str(snapshot.get('text') or '').splitlines() if wanted in line.casefold()]
    # #925: every numbered element, not only the listed ones; each match names its nearby text.
    rows = snapshot.get('_rows') or snapshot.get('elements') or []
    elements = []
    for row in rows:
        if wanted in str(row.get('name') or '').casefold() or wanted in str(row.get('_near') or '').casefold():
            match = {key: value for key, value in row.items() if not key.startswith('_')}
            if row.get('_near'):
                match['near'] = row['_near']
            elements.append(match)
    return {'url': snapshot.get('url'), 'query': text, 'lines': lines[:FIND_LINES], 'elements': elements[:FIND_LINES],
            'found': bool(lines or elements)}


# --- the session one Work drives ---------------------------------------------

class NoApprovals:
    """No owner approval surface: every guarded step is refused."""

    def consume(self, binding):
        return False

    def request(self, binding, description):
        return None


class BrowserSession:
    """One Work's page state over an injectable ``PageDriver``.

    ``driver_factory`` returns the driver on first use (the engine is started
    only when a browser tool actually runs); ``budget`` is the Work's shared
    ``WorkBudget`` (#620: a step spends one of its tool attempts, the Work's one
    step counter, only once it is handed to the browser - a step refused for an
    approval, a busy browser, a missing target or a blocked address spends none;
    without one the session keeps its own default ``WorkBudget``);
    ``approvals`` has ``consume(binding)`` and ``request(binding, text)``.
    """

    def __init__(self, driver_factory, *, work_id, budget=None, approvals=None,
                 action_seconds=ACTION_TIMEOUT_SECONDS, allowed_origins_for_tests=(), mutation_refusal=None,
                 rehearsal=None, page_load_refusal=None):
        self._factory = driver_factory
        # Test-only exact ``host:port`` allowance for a local fixture site; only
        # a test constructor sets it (never config or environment).
        self._allowed_origins = frozenset(allowed_origins_for_tests)
        #: #209: ``() -> {host:port}`` of the owner's declared intranet destinations, read per step;
        #: carried by the profile's factory (``BrowserProfile.driver_factory``).
        self._intranet = getattr(driver_factory, 'intranet', None) or frozenset
        self.driver = None
        self._presentation = None
        self.work_id = work_id
        self.budget = budget if budget is not None else WorkBudget()
        self.approvals = approvals or NoApprovals()
        self.mutation_refusal = mutation_refusal
        #: #1401: ``(url) -> refusal or None`` for an ``open`` declared ``read``/``navigate`` only; every
        #: press, typing, held or self-set submit and payment keeps ``mutation_refusal``.  None: the same rule.
        self.page_load_refusal = page_load_refusal
        #: #1274: ``() -> bool``, whether this Work's line is in rehearsal, read per changing step.
        self.rehearsal = rehearsal
        self._submit_observation = None
        self.action_seconds = action_seconds
        self.last = None
        self._navigation_error = None
        # The description of the last click/type sent to the current page: the
        # owner reads it with a payment-form submit cancelled after it answered
        # (#698).  Cleared by browser_open and a navigation (#700).
        self._last_input = None
        self._refused_pending = False   # a between-steps refused form post not yet told (#758)
        #: #636: this Work's re-sign-in through the provider the owner used for a site (``_provider_hint``):
        #: the site, the provider host, the login reference and window address, the driver's authorization
        #: count when it began, and whether a provider page or request was seen since.  None otherwise.
        self._resign = None
        self._resigned_sites = set()
        self._pending_provider_sign_in = None   # finalized at observation, delivered by run exactly once
        #: #636 (Codex P1 on #637): the provider window, derived from observed main-frame navigation only:
        #: set while the page is on a host any recorded provider chain names, or was reached from one by
        #: redirect, until the main frame is back on the site it left from (or the AI opens another page).
        #: ``{'origin': where the flow started, 'hosts': hosts visited inside it, 'current': this page's host}``
        #: (``_observe``); ``_outside`` is the last page outside it.
        self._window = None
        self._outside = None
        self._requested_origin = None
        self._auth_seen = 0   # the driver's authorization-request count already looked at

    # -- plumbing --
    def _driver(self):
        if self.driver is None:
            try:
                self.driver = self._factory()
            except ToolError:
                raise
            except Exception as exc:
                raise ToolError(FAILED_TEXT, 'browser_failed') from exc
            if self.driver is None:
                raise ToolError(UNAVAILABLE_TEXT, 'needs_setup', requires='browser-profile')
        network_check = getattr(self.approvals, 'network_cap_refusal', None)
        configure_network_check = getattr(self.driver, 'set_network_cap_check', None)
        if callable(network_check) and callable(configure_network_check):
            configure_network_check(network_check)
            configure_approval = getattr(self.driver, 'set_network_cap_approval', None)
            if callable(configure_approval):
                configure_approval(getattr(self.approvals, 'network_cap_approvable', None),
                                   getattr(self.approvals, 'network_cap_redirects_held', None),
                                   getattr(self.approvals, 'network_cap_exempt', None))
        setter=getattr(self.driver,'set_self_set_writes',None)
        if callable(setter):setter(self._submits_held())
        policy = getattr(self.driver, 'set_provider_sign_in_policy', None)
        if callable(policy):
            policy(self._provider_sign_in_policy)
        return self.driver

    def _submits_held(self):
        """Whether the worker holds every non-GET form submit for the write gate: in a self-set run (#717), and while
        a standing cap could trip for this Work (#1849), so a submit's page and action origins are judged however the
        page started it (a script, a control outside the form).

        Judged once per tool step (``run``) and reused by every driver use in it; an unreadable answer holds (fail
        closed).
        """
        cached = self.__dict__.get('_step_held')
        if cached is not None:
            return cached
        held = getattr(self.approvals, 'submits_held', None)
        if not callable(held):
            held = getattr(self.approvals, 'self_set_writes_required', lambda: False)
        try:
            answer = bool(held())
        except Exception:  # noqa: BLE001 - fail closed: the worker holds and the write gate judges every submit
            answer = True
        if self.__dict__.get('_in_step'):
            self._step_held = answer
        return answer

    def _timeout(self):
        seconds = self.action_seconds
        if self.budget is not None:
            try:
                seconds = min(seconds, self.budget.remaining())
            except Exception:
                pass
        return max(1.0, float(seconds))

    def _owner_stopped(self):
        """Whether the owner stopped this Work (#244); never raises."""
        try:
            return self.budget.interrupted() == 'stopped'
        except Exception:
            return False

    def _check(self):
        """The Work's Stop and deadline, before a step does anything (#620: nothing is spent here)."""
        self.budget.check()

    def _spend_step(self):
        """Spend one of the Work's tool attempts for a step about to reach the browser (#620).

        Called after everything that may refuse the step without running it,
        so a refused step spends nothing; ``Capabilities.execute`` does not
        spend a browser step again.
        """
        self.budget.spend_attempt()

    def _call(self, operation, *args, payment=False, write_ticket=None):
        try:
            timeout = self._timeout()
            pending = self.__dict__.pop('_autonomy_payment', None) if payment else None
            if pending:
                binding, description, ticket, origins = pending
                authorized = self.approvals.payment_autonomy(binding, description, ticket=ticket, dispatch=True,
                                                              **autonomy_scope(origins), amount=None)
                if not authorized:
                    from .agent_runtime import not_run
                    raise not_run(ToolError(msg('payment_autonomy.changed'), 'payment_autonomy_changed'))
                try:
                    self.approvals.payment_autonomy(binding, description, ticket=ticket, **autonomy_scope(origins),
                                                    amount=None)
                except ToolError:
                    # The step does not run: its receipt no longer holds it as replayed (Codex P2 on #668).
                    release = getattr(self.approvals, 'payment_autonomy_release', None)
                    if callable(release):
                        release(authorized)
                    raise
            if write_ticket:self.approvals.self_set_write_check(write_ticket)
            return operation(*args, timeout)
        except ToolError:
            raise
        except TimeoutError as exc:
            error = ToolError(TIMEOUT_TEXT, 'browser_timeout')
            error.work_popup_origin = getattr(exc, 'work_popup_origin', None)
            if isinstance(getattr(exc, 'posted', None), bool):
                error.posted = exc.posted   # #1496: the click/type step's observation, completed by ``_observed``
            raise error from exc
        except Exception as exc:
            raise ToolError(FAILED_TEXT, 'browser_failed') from exc

    @staticmethod
    def _observed(exc, approved):
        """#1496: a click or typing step that timed out after the worker observed it carries ``observed_step``.

        The same observation a finished step's result carries (``observe_step``): whether the page
        started a non-GET form submission, and whether the step spent an owner approval.  #103: a
        press that reached the page with no click on the target carries it too.  #615: any failed
        step the worker observed carries it, whatever the failure code.
        """
        if isinstance(exc, ToolError) and isinstance(getattr(exc, 'posted', None), bool):
            exc.observed_step = {'posted': exc.posted, 'approved': bool(approved)}
        return exc

    def _snapshot(self, requested_url=None):
        raw = self._call(lambda timeout: self._driver().snapshot())
        if self._navigation_error and urlsplit(str((raw or {}).get('url') or '')).scheme not in ('http', 'https'):
            self.last = None
            raise ToolError(NO_PAGE_TEXT, 'no_page')
        self.last = mediate_snapshot(raw, requested_url=requested_url)
        if registrable_domain(landed_host(self.last['_page'])) in self._resigned_sites:
            self.last['signed_in'] = True
        if isinstance(raw, dict):
            self._popup_results = getattr(self, '_popup_results', []) + list(raw.get('work_popup_results') or [])
        if isinstance(raw, dict) and raw.get('refused_submit'):
            # #758: a form post the guard refused between steps, with nothing to hold;
            # the next result the model sees says so (``run``).
            self._refused_pending = True
        cancelled = raw.get('cancelled_submit') if isinstance(raw, dict) else None
        if cancelled:
            # A payment-form submit the worker cancelled after a step answered (a
            # timer, an async callback).  Released only when the owner approved
            # exactly it; the page it led to is then read instead.
            if self._mutation_refusal(cancelled.get('page')):
                return self.last
            self._cancelled_submit(cancelled, self._last_input.description if self._last_input else '결제 양식 제출')
            self._last_input = None
            self._settle()
            return self._snapshot(requested_url)
        return self.last

    def _resume_self_set_submit(self):
        pending = getattr(self, '_self_set_submit', None)
        if pending is None:
            return None
        ready = getattr(self.approvals, 'self_set_submit_ready', None)
        if not callable(ready) or not ready(self._submit_binding(pending.record)):
            return None
        if self._mutation_refusal(pending.record.get('page')) or (self.rehearsal is not None and self.rehearsal()):
            return None
        self._check()
        self._self_set_submit = None
        try:
            answer = self._cancelled_submit(pending.record, pending.description, resuming=True)
        except ToolError as exc:
            if exc.code != 'owner_steer_first':
                raise
            # #2200: the owner typed something meanwhile.  Nothing was sent and the approval stands for a later step.
            self._self_set_submit = pending
            return None
        self._settle()
        return self._with_dialogs(observe_step(self._page_state(), answer, True), answer)

    def _submit_gate(self, record, description, **how):
        """The write gate's answer for the held submit ``record``."""
        return self.approvals.self_set_write(
            self._submit_binding(record), None, 'browser_submit', page_reference(record.get('page')), record.get('fieldNames', ()),
            description=description + cancelled_note(record), note=held_submit_line(record), values=record,
            form_method=str(record.get('method') or ''), **how)

    def _ask_for_held_submit(self, press):
        """#2206: the step ``press`` whose submit is still held is not made again: the owner is asked for that submit
        when no request for it stands.  This only asks; whatever the gate answers, nothing here releases it."""
        held = getattr(self, '_self_set_submit', None)
        if held is None or held.press != press:
            return
        self._submit_gate(held.record, held.description, ask_only=True)
        from .agent_runtime import not_run
        raise not_run(ToolError(msg('write_allowances.submit_held'), 'approval_required'))

    def _mutation_refusal(self, url):
        return self.mutation_refusal(url) if self.mutation_refusal is not None else None

    def _page_load_refusal(self, url):
        rule = getattr(self, 'page_load_refusal', None)
        return rule(url) if rule is not None else self._mutation_refusal(url)

    def _refuse_in_rehearsal(self, effect):
        """#1274: a step declared to change or pay is recorded, not pressed, while the line is in rehearsal."""
        if effect in ('mutate', 'payment') and self.rehearsal is not None and self.rehearsal():
            from .agent_runtime import not_run, rehearsal_error
            raise not_run(rehearsal_error())

    def _release_submit(self, release, record, timeout):
        from .agent_runtime import handed_off
        handed_off()
        answer = release(record, timeout)
        self._submit_observation = {'posted': bool(step_posted(answer).get('posted')), 'approved': True}
        return answer

    def _submit_binding(self, record):
        """What the approval of a cancelled payment-form submit is bound to (#700).

        That form (position, method, action page) on its page, and the digest
        of what its submit would send (every submitted control's name and
        value, hidden amounts included, card/code/password values excluded,
        and the form's visible text), read when the worker cancelled it.
        """
        page = record.get('page') or (self.last or {}).get('_page')
        return step_binding(self.work_id, 'browser_submit', page, form_identity(record), '', str(record.get('state') or ''))

    def _self_set_run(self):
        return bool(getattr(self.approvals, 'self_set_writes_required', lambda: False)())

    def _cancelled_submit(self, record, description, depth=0, *, resuming=False):
        """A payment-form submit the worker cancelled and holds (#698, #700).

        When the owner already approved exactly that form in that state, the
        worker releases the held submit and the step goes on (the answer is
        the release's); otherwise the owner is asked, bound to that form's
        submitted state rather than to the step that caused it, so the
        resumed run matches however the page changed on the way to the submit.

        #1849 review: a non-payment submit (``payment is False``: the worker held it for the write gate, in a self-set
        run or for a loss cap) is always judged by the write gate, never as a payment: it gets no payment-autonomy
        ticket or payment receipt.  One the owner was asked about goes only on an approval of exactly it (#2206).
        """
        record = record if isinstance(record, dict) else {}
        refusal = self._mutation_refusal(record.get('page'))
        if refusal:
            raise effect_fence_error(refusal)
        binding = self._submit_binding(record)
        gate=getattr(self.approvals,'self_set_write',None)
        if record.get('payment') is False and callable(gate):
            caps_only = not self._self_set_run()
            known = getattr(self.approvals, 'self_set_submit_asked', None)
            prior = getattr(self, '_input_ticket', None) or {}
            if (caps_only and prior.get('authorized_by') == 'owner-step' and not resuming
                    and same_held_form(getattr(self, '_input_form', None), record)
                    and set(step_origins(record.get('page'), record.get('action'))) <= set(prior.get('accounts') or ())
                    and not (callable(known) and known(binding))):
                # #1849 review: held only for a loss cap, this submit is the effect of the press the owner approved
                # exactly: the same form in the same state, through every origin it goes through; the owner is not
                # asked a second time.  Any other submit (another form, changed values) goes through the gate.
                release = getattr(self._driver(), 'release_submit', None)
                if not callable(release):
                    raise ToolError(FAILED_TEXT, 'browser_failed')
                return self._call(self._release_submit, release, record)
            last = self._last_input or StepInput(description)
            self._self_set_submit = None   # the page holds one submit, this one
            try:
                ticket = self._submit_gate(record, description, **({'caps_only': True} if caps_only else {}),
                                           **({'effect': 'irreversible', 'request': False} if resuming else {'press': last.ticket}))
            except ToolError as exc:
                if exc.code in ('approval_required', 'owner_declined') and not resuming:
                    self._self_set_submit = HeldSubmit(dict(record), description, last.press)
                raise
            release=getattr(self._driver(),'release_submit',None)
            if not callable(release):
                self.approvals.self_set_write_release(ticket)
                raise ToolError(FAILED_TEXT,'browser_failed')
            try:
                answer=self._call(self._release_submit,release,record,write_ticket=ticket)
            except ToolError as exc:
                if exc.code == 'target_unavailable':
                    # #2206: the page no longer has that form in that state, so nothing was sent; the approval still stands.
                    self.approvals.self_set_write_release(ticket)
                else:
                    self.approvals.self_set_write_finished(ticket,observed=False)
                raise
            self.approvals.self_set_write_finished(ticket)
            return answer
        self.__dict__.pop('_autonomy_payment', None)
        # #662: an exact owner approval is spent first; payment autonomy covers a submit with none.
        consumed = depth < 2 and self.approvals.consume(binding)
        mode = getattr(self.approvals, 'payment_autonomy', None)
        # #1849 review: a payment submit goes through its page's origin and its form's action origin.
        origins = step_origins(record.get('page') or (self.last or {}).get('_page'), record.get('action'))
        # #1849 review: a submit the worker reports as no payment never gets a payment-autonomy ticket.
        autonomous = depth < 2 and not consumed and record.get('payment') is not False and callable(mode) and mode(
            binding, description + cancelled_note(record), **autonomy_scope(origins), amount=None)
        if autonomous:
            self._autonomy_payment = (binding, description + cancelled_note(record), autonomous, origins)
        if consumed or autonomous:
            release = getattr(self._driver(), 'release_submit', None)
            if not callable(release):
                raise ToolError(FAILED_TEXT, 'browser_failed')
            try:
                return self._call(self._release_submit, release, record, payment=True)
            except ToolError as exc:
                if exc.code != 'approval_required':
                    raise
                return self._cancelled_submit(getattr(exc, 'cancelled_form', None), description, depth + 1)
        # #2125: the words given for the press do not describe the submit it set off, so Still's own line does.
        self._refuse(binding, f'{held_submit_line(record)} · {description} · {CANCELLED_NOTE}', msg(
            'browser.click_preview', url=login_window_url(record.get('page')),
            target=form_identity(record), state=record.get('state') or '',
            actions=login_window_url(record.get('action'))),
            url=record.get('page') or (self.last or {}).get('_page'), action=record.get('action'))

    def _settle(self):
        """Let a page that renders its content after load finish rendering, bounded (#709).

        Best effort and generic: a driver without ``settle`` (a test driver)
        skips it, and a settle that fails or times out is not a failed step;
        the snapshot reads whatever the page shows by then.
        """
        settle = getattr(self._driver(), 'settle', None)
        if not callable(settle):
            return
        seconds = RENDER_SETTLE_SECONDS
        if self.budget is not None:
            try:
                seconds = min(seconds, max(0.0, self.budget.remaining() - 1.0))
            except Exception:
                pass
        if seconds <= 0:
            return
        try:
            settle(seconds, self._timeout())
        except ToolError:
            raise
        except Exception:
            pass

    def _page_state(self, requested_url=None):
        snapshot = self._snapshot(requested_url)
        if self._navigation_error:
            snapshot['load_state'] = ('navigation_timeout' if self._navigation_error == 'browser_timeout'
                                      else 'navigation_interrupted')
        # #636: the provider window, from where the main frame is and how it got there (never the hint).
        inside = self._observe(snapshot, requested_url)
        if inside:
            snapshot['signed_in'] = True
        if snapshot['login_required']:
            # Generic (`login_form_present`): the profile holds no session for
            # this page.  #1269: the mediated page comes with the login request
            # (guarded values are never in it), so the owner's AI can continue
            # with an account the owner is already signed in to where the page
            # offers one; it never types a password.
            page = {**public_view(snapshot), 'state': 'login_required', 'needs_setup': True, 'requires': 'browser-login'}
            if inside:
                # #636: the provider asks for a sign-in (a password field): the owner signs in (C14);
                # nothing is typed there.
                return {**page, 'next_step': msg('browser.provider_asks', provider=self._window['current']) + ' '
                        + self._hand_off(snapshot)}
            if self._pending_provider_sign_in:
                return page   # the finalized flow supplies its receipt and owner hand-off in run
            offered = self._offer_login(snapshot['url'], window_url=snapshot['_window_url'])
            resign = self._provider_hint(snapshot)
            if resign:
                return {**page, 'next_step': msg('browser.provider_sign_in_hint', provider=resign['provider']),
                        'provider_sign_in': self._receipt('available')}
            return {**page, 'next_step': offered or LOGIN_REQUIRED_TEXT}
        page = {'state': 'page', **public_view(snapshot)}
        return page

    # -- #636: signing back in through the provider the owner already used -------------------
    def _provider_hint(self, snapshot):
        """Begin (or keep) this Work's re-sign-in for the sign-in page in ``snapshot``, or None.

        ``approvals.provider_sign_in(url)`` (optional) answers ``{site, provider}`` when
        the owner's own login window recorded that the owner signed in to the
        site through that provider host, the owner has not turned this off, and
        Still holds the provider's session.  No provider is named here.
        """
        lookup = getattr(self.approvals, 'provider_sign_in', None)
        if not callable(lookup):
            return None
        try:
            found = lookup(snapshot['_page'])
        except Exception:
            return None
        if not isinstance(found, dict) or not found.get('provider') or not found.get('site'):
            return None
        site = registrable_domain(found['site'])
        # Codex P1 on #637: every host of the chain the owner's sign-in went through (a federated sign-in:
        # the site's broker, then the broker's upstream); the first is where the site's control leads.
        chain = found.get('chain') if isinstance(found.get('chain'), (list, tuple)) and found.get('chain') else [found['provider']]
        chain = tuple(ascii_host(host) if isinstance(host, str) else '' for host in chain)
        if not site or not all(chain) or any(registrable_domain(host) == site for host in chain) \
                or registrable_domain(landed_host(snapshot['_page'])) != site:
            return None
        current = self._resign if self._resign and self._resign['site'] == site else None
        self._resign = {'site': site, 'provider': chain[0], 'chain': chain, 'reference': snapshot['url'],
                        'window_url': snapshot['_window_url'],
                        'mark': current['mark'] if current else self._authorization_mark(),
                        'cookies': current['cookies'] if current else self._site_cookies(site),
                        'seen': bool(current and current['seen'])}
        return self._resign

    def _site_cookies(self, site):
        """#636: the digests of the site's unexpired cookies in this Work's browser now (``browser_jar.site_marks``,
        the jar's own rule), or None when the browser cannot say.  Values are only hashed, in memory."""
        export = getattr(self.driver, 'cookies_export', None) if self.driver is not None else None
        if not callable(export):
            return None
        try:
            grouped = export()[0]
        except Exception:
            return None
        if not isinstance(grouped, dict):
            return None
        return unexpired(site_marks(grouped, site), time.time())

    def _sign_in_evidence(self, snapshot):
        """#636: whether the browser came back from the provider: the redirect carried no OAuth error and a
        site cookie is new or renewed since the re-sign-in began.  Unknown is not proof.

        #757: this is not proof of a sign-in.  A site whose scripts rotate cookie values on every load
        passes it signed in or not, so the page decides (the owner's AI reads it)."""
        try:
            names = {name for name, _value in parse_qsl(urlsplit(snapshot.get('_window_url') or '').query,
                                                        keep_blank_values=True)}
        except ValueError:
            return False
        if 'error' in names:
            return False
        if self._resign.get('popup_failed') or (self._resign.get('popup') and
                registrable_domain(landed_host(snapshot.get('_page'))) != self._resign['site']):
            return False
        before = self._resign.get('cookies')
        after = self._site_cookies(self._resign['site'])
        return before is not None and after is not None and bool(after - before)

    def _finalize_sign_in(self, snapshot):
        """Close the observed flow once; retain its result until a tool can deliver it."""
        if not self._resign:
            return
        resign = self._resign
        returned = self._sign_in_evidence(snapshot)
        # An observed provider flow can establish a session within this worker,
        # even if the destination had no cookies at startup. Keep uncertainty.
        if resign.get('seen') or returned or (resign.get('popup') and resign['chain']):
            self._resigned_sites.add(resign['site'])
            if registrable_domain(landed_host(snapshot['_page'])) == resign['site']:
                snapshot['signed_in'] = True
        # #757: ``returned`` says what Still observed, not that the site is signed in; the Work's login
        # request stays as it is, so the owner is still asked when the Work cannot go on.
        receipt = self._receipt('returned' if returned else 'unconfirmed')
        if snapshot['login_required'] or resign.get('popup_failed'):
            next_step = msg('browser.provider_not_returned', provider=resign['provider']) + ' ' + self._hand_off()
        elif returned:
            next_step = msg('browser.provider_returned', provider=resign['provider'])
        else:
            next_step = msg('browser.provider_unconfirmed', provider=resign['provider']) + ' ' + self._hand_off()
        self._pending_provider_sign_in = {'receipt': receipt, 'next_step': next_step}
        self._resign = None

    def _authorization_mark(self):
        answer = _authorizations(self.driver) if self.driver is not None else None
        return answer[0] if answer else None

    def _receipt(self, state):
        """#636: what a step's result (and its Evidence) says of this re-sign-in: hosts only."""
        resign = self._resign
        receipt = {'site': resign['site'], 'provider': resign['provider'], 'state': state}
        if len(resign['chain']) > 1:
            receipt['chain'] = list(resign['chain'])
        return receipt

    def _protected_hosts(self):
        """#636: every host any recorded provider chain names (``approvals.provider_hosts``): the exact hosts the
        owner's own login window saw carrying an OAuth 2.0 authorization request.  Hosts only."""
        hosts = getattr(self.approvals, 'provider_hosts', None)
        if not callable(hosts):
            return frozenset()
        try:
            return frozenset(ascii_host(host) for host in hosts() or () if isinstance(host, str) and host)
        except Exception:
            return frozenset()

    def _provider_sign_in_policy(self):
        """Work-only policy data; the worker evaluates each URL, including redirects."""
        settings = getattr(self.approvals, 'provider_signin_settings', None)
        settings = settings() if callable(settings) else {}
        enabled, off_sites = settings.get('enabled', True), sorted(settings.get('off_sites', ()))
        # #696: the sites whose own pages may open a provider sign-in popup in a Work (a recorded provider,
        # not switched off); a popup on any other site loads in the main view as before.
        sites = settings.get('sites') if isinstance(settings.get('sites'), dict) else {}
        popup_sites = sorted(site for site in sites if enabled and site not in off_sites) if enabled else []
        return {'protected_hosts': sorted(self._protected_hosts()),
                'enabled': enabled,
                'off_sites': off_sites,
                'popup_sites': popup_sites}

    def _origin(self, url):
        """The origin reference and in-memory session baseline before entering a provider window."""
        site = registrable_domain(landed_host(url))
        return {'site': site, 'url': page_reference(url), 'window_url': login_window_url(url),
                'cookies': self._site_cookies(site), 'mark': self._authorization_mark()}

    def _new_authorizations(self):
        """#636: the hosts of the authorization requests the browser sent since last looked at (main frame and sign-in popups)."""
        answer = _authorizations(self.driver) if self.driver is not None else None
        if not answer:
            return ()
        count, hosts = answer
        fresh = count - self._auth_seen
        self._auth_seen = count
        return tuple(hosts[-min(fresh, len(hosts)):]) if fresh > 0 and hosts else ()

    def _observe(self, snapshot, requested_url=None):
        """#636 (Codex on #637): whether the main frame in ``snapshot`` is inside a provider window.

        One state machine, from observed main-frame navigation only (no hint, sign-in form or
        re-sign-in is needed).  The window is ``{origin, hosts, current}``: ``origin`` is where the
        flow started (the page the AI was on, or what an explicit ``browser_open`` requested before
        any redirect), ``hosts`` every host the main frame visited inside the window.

        * Opens when the page is on a protected host (one a recorded provider chain names), or was
          reached by a redirect through one (explicitly requested, or an authorization request seen on the way)
          and is not back on the site it started from.
        * Stays open on any protected host or any host in ``hosts``, including when the AI reopens
          one (``requested_url``), and on any other host the main frame reached from inside it.
        * Clears when the main frame lands on ``origin``'s site, or when the AI opens a page whose
          requested and landed hosts are neither protected nor in ``hosts``.

        ``requested_url`` is the address an explicit ``browser_open`` asked for.  A page of a
        provider's registrable domain the AI opened directly, outside a window, is an ordinary page.
        """
        host = ascii_host(landed_host(snapshot.get('_page')) or '')
        protected = self._protected_hosts()
        hops = tuple(ascii_host(hop) for hop in self._new_authorizations() if ascii_host(hop) in protected)
        # Closed popup results carry their opener address from creation, never whichever
        # explicit navigation happened to be observed next. They cannot certify sign-in.
        results, self._popup_results = getattr(self, '_popup_results', []), []
        for popup in results:
            chain = tuple(dict.fromkeys(h for h in popup.get('hosts', ()) if h in protected))
            # Popup authorizations are disclosed separately from the main-frame window.
            remaining = list(hops)
            for h in popup.get('hosts', ()):
                if h in remaining:
                    remaining.remove(h)
            hops = tuple(remaining)
            failed = bool(popup.get('needs_owner') or popup.get('oauth_error'))
            if not chain and not failed:
                continue
            url = popup.get('origin') or ''
            site = registrable_domain(landed_host(url))
            if not site:
                continue
            origin = next((o for o in (self._requested_origin, self._outside)
                           if o and o.get('window_url') == login_window_url(url)), None)
            self._resign = {'site': site, 'provider': chain[0] if chain else '', 'chain': chain,
                            'reference': page_reference(url), 'window_url': login_window_url(url),
                            'cookies': origin.get('cookies') if origin else None, 'popup_failed': failed, 'popup': True}
            self._finalize_sign_in(snapshot)
        passed = bool(hops)
        window = self._window
        if window and self._resign:
            self._resign['chain'] = tuple(dict.fromkeys((*self._resign['chain'], *hops)))
        if not host:
            return bool(self._window)
        domain = registrable_domain(host)
        asked = ascii_host(landed_host(requested_url) or '') if requested_url else None
        entered = passed or asked in protected
        if window and asked is not None:
            known = protected | window['hosts']
            if asked not in known and host not in known:
                self._finalize_sign_in(snapshot)
                window = self._window = None   # the AI opened a page outside the window
        if window:
            origin_site = (window.get('origin') or {}).get('site')
            inside = host in protected or host in window['hosts'] or not (origin_site and domain == origin_site)
        else:
            if asked is not None:
                origin = self._requested_origin
            else:
                origin = self._outside
            # A silent redirect can open and close the provider window between snapshots.
            if origin and (host in protected or entered):
                current = self._resign if self._resign and self._resign['site'] == origin['site'] else None
                chain = tuple(dict.fromkeys((*(current['chain'] if current else ()),
                                             *(hops or (asked if asked in protected else host,)))))
                self._resign = {'site': origin['site'], 'provider': chain[0], 'chain': chain,
                                'reference': origin['url'], 'window_url': origin['window_url'],
                                'cookies': origin.get('cookies'), 'mark': origin.get('mark'), 'seen': entered}
            inside = host in protected or (entered and domain != (origin or {}).get('site'))
            if inside:
                window = self._window = {'origin': origin, 'hosts': set()}
        if inside:
            window['hosts'].add(host)
            window['current'] = host
            if self._resign:
                self._resign['seen'] = True
        else:
            if self._resign and (window or entered):
                self._finalize_sign_in(snapshot)
            self._window = None
            self._outside = self._origin(snapshot.get('_window_url') or snapshot.get('_page'))
        self._requested_origin = None
        return inside

    def _hand_off(self, snapshot=None):
        """The owner signs in (the in-flow login, asked however the Work ends): at the re-sign-in's site, else
        at the page the provider window was entered from, else at this page."""
        resign, origin = self._resign, (self._window or {}).get('origin')
        if resign:
            url, window_url = resign['reference'], resign['window_url']
        elif origin and origin.get('url'):
            url, window_url = origin['url'], origin.get('window_url')
        else:
            url, window_url = (snapshot or {}).get('url'), (snapshot or {}).get('_window_url') or (snapshot or {}).get('window_url')
        return (self._offer_login(url, explicit=True, window_url=window_url) if url else None) or LOGIN_REQUIRED_TEXT

    def _refuse_on_provider(self, snapshot):
        """#636: inside a provider window (``_observe``), a press or typing step - and so any form submit it
        could start - is refused before anything reaches the page (``ran: false``); the owner signs in."""
        if not self._observe(snapshot):
            return
        text = msg('browser.provider_interaction_refused', provider=self._window['current']) + ' ' + self._hand_off(snapshot)
        raise ToolError(text, PROVIDER_INTERACTION_CODE, ran=False)

    def _offer_login(self, url, explicit=False, *, window_url=None):
        """Ask the owner to log in during this Work (#709), when the approvals surface can.

        ``approvals.login_required(url)`` records the request; the service
        shows the login window and asks the owner once this Work's run has
        released the profile.  It returns the text the model reads instead
        of the Settings pointer, or None.  Nothing is typed and nothing is
        read from the login page.  ``explicit`` (#978): the model asked for
        this sign-in itself (``browser_sign_in``), so its answer depends on
        it and the login is offered however the Work ends.
        """
        offer = getattr(self.approvals, 'login_required', None)
        if not callable(offer):
            return None
        try:
            text = offer(url, explicit=True, window_url=window_url) if explicit else offer(url, window_url=window_url)
        except Exception:
            return None
        return text if isinstance(text, str) and text else None

    @staticmethod
    def _effect(args):
        effect = str(args.get('effect') or '').strip().lower()
        if effect not in EFFECTS:
            raise ValueError('effect는 read, navigate, mutate, payment 중 하나여야 합니다.')
        return effect

    def _guard(self, binding, description, required, *, url, autonomy=True, exact='', origins=None, words=None, shown=''):
        """Refuse a guarded step unless an exact owner approval is consumed now.

        ``required`` is Still's own classification of the target, or the
        model's ``payment`` label (which can only ADD the requirement).  The
        binding covers the step's arguments and the current page state too, so
        different text or a changed form asks again.  Returns True when an
        approval was consumed: only then does the worker let a submit of the
        target's payment form through (#700).  An unguarded step still spends
        an approval the owner gave for exactly it.  A guarded step always
        needs its own approval, even while an approval of a cancelled submit
        is issued: a press can pay by ``fetch`` without any submit (#700 review).
        #2125: ``words`` is the AI's description of the step ('' when it gave none, None when the step
        takes none) and ``shown`` the exact step when only the approval request shows it.
        """
        self.__dict__.pop('_autonomy_payment', None)
        # #662: an exact owner approval is spent first; payment autonomy covers a step with none.
        if self.approvals.consume(binding):
            return True
        mode = getattr(self.approvals, 'payment_autonomy', None)
        full_description = f'{description}\n{exact}' if exact else description
        # The autonomy ticket and approval card cover the page and all applicable form origins.
        origins = origins if origins is not None else step_origins(url)
        ticket = (mode(binding, full_description, **autonomy_scope(origins), amount=None)
                  if required and autonomy and callable(mode) else None)
        if ticket:
            self._autonomy_payment = (binding, full_description, ticket, origins)
            return True
        if required:
            self._refuse(binding, description, exact or shown, origins=origins, words=words)
        return False


    def _refuse(self, binding, description, exact='', *, url=None, action='', origins=None, words=None):
        if words == '' and not self._unattended():
            # #2125: the owner is not asked about a step nobody has put into words.
            from .agent_runtime import not_run
            raise not_run(ToolError(STEP_WORDS_REQUIRED, 'approval_note_required'))
        # #1849 review: while a loss cap holds on the page's site or on the origin its form posts to, the card says
        # so, once per held cap: the owner's exact approval is what sends this one step through the capped account.
        cap_text = getattr(self.approvals, 'cap_text', None)
        origins = origins if origins is not None else step_origins(url, action)
        held = list(dict.fromkeys(text for text in map(cap_text, origins) if text)) if callable(cap_text) else []
        if exact:
            from .code_run import APPROVAL_EXACT_LABEL
            # Page text can contain line breaks. Keep it inside the summary line,
            # where it cannot supply the delimiter for the exact values.  The cap is told above
            # them, since a surface may fold or cut the exact values.
            description = '\n\n'.join([approval_summary(words, description), *held, f'{APPROVAL_EXACT_LABEL} {exact}'])
        elif held:
            description = '\n\n'.join([description, *held])
        # #2239: a request that is refused (a scheduled run, the owner's stop) or not recorded says so itself, as on
        # the API and code-run paths; only a recorded one is waited for.
        self.approvals.request(binding, description)
        raise ToolError(APPROVAL_TEXT, 'approval_required', requires='browser-step-approval')

    def _redacted(self, text):
        """``text`` without a stored secret (#2125), taken out before any cut, which would leave part of one."""
        redact = getattr(self.approvals, 'redact', None)
        return redact(text) if callable(redact) and isinstance(text, str) else text

    def _page_label(self, text, limit=PAGE_LABEL_CHARS):
        return page_label(self._redacted(text), limit)

    def _approval_words(self, args, element):
        return approval_words({'approval_note': self._redacted(args.get('approval_note'))}, element)

    def _unattended(self):
        ask = getattr(self.approvals, 'unattended', None)
        return bool(callable(ask) and ask())

    def _input(self, operation, description, press, write_ticket=None, form=None):
        """Run one click or type; a payment-form submit the worker cancelled asks the owner (#698).

        An approved step lets a submit of its target's payment form through;
        any other one is cancelled and handled by ``_cancelled_submit`` (#700).
        """
        self._last_input = StepInput(description, press, write_ticket)
        # #233: the driver first (as for a navigation); the step's input goes to the page from the mark on.
        self._driver()
        from .agent_runtime import handed_off
        handed_off()
        # #1849 review: the approved press's ticket and its form (``form_match``), which a submit held for a cap must
        # match exactly to be released without a second card.
        self._input_ticket, self._input_form = write_ticket, form
        try:
            try:
                return self._call(operation, payment=True, write_ticket=write_ticket)
            except ToolError as exc:
                if exc.code != 'approval_required':
                    raise
                return self._cancelled_submit(getattr(exc, 'cancelled_form', None), description)
        finally:
            self._input_ticket = self._input_form = None

    # -- the tools --
    def run(self, action, args):
        # #1849 review: whether submits are held is judged once for this step (``_submits_held``).
        self._in_step, self._step_held = True, None
        try:
            return self._run_step(action, args)
        finally:
            self._in_step, self._step_held = False, None

    def _network_hold(self):
        pending = getattr(self.driver, 'network_hold', None)
        return pending() if callable(pending) else None

    def _network_binding(self, hold):
        exact = hold['exact']
        target = f"{exact['method']} {hold['origin']}{exact['path']}"
        binding = step_binding(self.work_id, 'browser_network_write', hold['origin'], target,
                               exact['body_digest'], f"{hold['nonce']}:{exact['url_digest']}")
        return binding, target

    def _network_step(self):
        hold = self._network_hold()
        if hold is None:
            return None
        from .agent_runtime import handed_off, not_run
        from .code_run import APPROVAL_EXACT_LABEL

        binding, target = self._network_binding(hold)
        self._check()
        if (self.approvals.unattended() or self._mutation_refusal(hold['origin'])
                or (self.rehearsal is not None and self.rehearsal())):
            self.driver.release_network_hold(hold['nonce'], approved=False)
            raise not_run(ToolError(hold['text'], 'browser_network_refused'))
        if self.approvals.exact_step_ready(binding):
            refusal = self.approvals.network_cap_refusal(hold['origin'])
            if refusal is not None and not self.approvals.network_cap_approvable(refusal):
                self.driver.release_network_hold(hold['nonce'], approved=False)
                raise not_run(ToolError(refusal, 'browser_network_refused'))
            if self.approvals.consume(binding):
                handed_off()
                if not self._call(self._release_network_write, hold['nonce']):
                    raise ToolError(FAILED_TEXT, 'browser_failed')
                return {'network_write_released': True}
        exact = hold['exact']
        description = (f"{hold['text']}\n\n{APPROVAL_EXACT_LABEL} {target}\n"
                       f"Body SHA-256: {exact['body_digest']}\nFull URL SHA-256: {exact['url_digest']}")
        if self.approvals.network_cap_offer(binding, description):
            raise not_run(ToolError(APPROVAL_TEXT, 'approval_required', requires='browser-step-approval'))
        self.driver.release_network_hold(hold['nonce'], approved=False)
        raise not_run(ToolError(hold['text'], 'browser_network_refused'))

    def _release_network_write(self, nonce, timeout):
        return self.driver.release_network_hold(nonce, approved=True, timeout=timeout)

    def _take_network_refusal(self):
        take = getattr(self.driver, 'take_network_refusal', None)
        return take() if callable(take) else None

    def _run_step(self, action, args):
        self._submit_observation = None
        try:
            result = self._network_step()
            if result is None:
                try:
                    result = self._run(action, args)
                except ToolError as exc:
                    if exc.code != 'approval_required':
                        self._network_step()
                    raise
                resumed = self._network_step()
                if resumed is not None:
                    result = resumed
        except ToolError as exc:
            if self._submit_observation:
                exc.observed_step = self._submit_observation
            network_refusal = self._take_network_refusal()
            if network_refusal:
                exc.args = (str(exc) + '\n' + network_refusal,)
            if getattr(exc, 'work_popup_origin', None):
                origin = exc.work_popup_origin
                offered = self._offer_login(page_reference(origin), explicit=True, window_url=login_window_url(origin))
                exc.args = (str(exc) + ' ' + (offered or LOGIN_REQUIRED_TEXT),)
            if exc.code == 'provider_sign_in_off':
                origin = self._requested_origin or self._outside or {'url': page_reference(args.get('url')),
                                                                   'window_url': login_window_url(args.get('url'))}
                exc.args = (str(exc) + ' ' + self._hand_off(origin),)
            raise
        network_refusal = self._take_network_refusal()
        if network_refusal and isinstance(result, dict):
            result = {**result, 'network_refused': network_refusal}
        if self._submit_observation and isinstance(result, dict):
            result = {**result, 'observed_step': self._submit_observation}
        if self._pending_provider_sign_in and isinstance(result, dict):
            pending = self._pending_provider_sign_in
            result = {**result, 'provider_sign_in': pending['receipt']}
            if pending['next_step']:
                result['next_step'] = pending['next_step']
            self._pending_provider_sign_in = None
        if self._refused_pending and isinstance(result, dict):
            self._refused_pending = False
            result = {**result, 'submit_refused': SUBMIT_REFUSED_TEXT}
        return result

    def _run(self, action, args):
        if action == 'browser_open':
            return self.open(args)
        if action == 'browser_read':
            return self.read(args)
        if action == 'browser_find':
            return self.find(args)
        if action == 'browser_click':
            return self.click(args)
        if action == 'browser_type':
            return self.type(args)
        if action == 'browser_sign_in':
            return self.sign_in(args)
        raise ValueError(msg('agent_runtime.tool_not_allowed'))

    def sign_in(self, args):
        """Ask the owner to sign in at ``url`` now, without a sign-in page in the session (#953, BROWSE-09).

        The model calls this when the request needs the owner's own account
        and the session is signed out there.  It is the same in-flow login a
        page with a sign-in form starts (``_page_state`` -> ``_offer_login``):
        ``approvals.login_required(url)`` records the request, the service
        shows the login window once this run released the profile and asks
        the owner (on this Mac or from the phone, #939), and the Work resumes
        once after the sign-in.  The URL is validated as ``browser_open``
        validates its own (http(s) only; never this computer or a private
        network); nothing is loaded, typed or read here, and the result is
        the ``login_required`` state ``_page_state`` returns, so every
        consumer of that state (withheld effect, the owner's text, the CLI
        relay) treats it the same way.  It is a browser step for the budget.
        """
        url = str(args.get('url') or '').strip()
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.netloc:
            raise ValueError('http 또는 https 주소만 열 수 있습니다.')
        if local_destination(url, self._allowed_origins, self._intranet()):
            raise ToolError(BLOCKED_TEXT, 'blocked_destination')
        self._spend_step()
        # The login row, Evidence and the relay's page digest carry the site reference only
        # (no query, fragment or userinfo). #340: only the window keeps the full address.
        reference = page_reference(url)
        return {'state': 'login_required', 'url': reference, 'title': None,
                'needs_setup': True, 'requires': 'browser-login',
                'next_step': self._offer_login(reference, explicit=True, window_url=login_window_url(url)) or LOGIN_REQUIRED_TEXT}

    def open(self, args):
        resumed = self._resume_self_set_submit()
        if resumed is not None:return resumed
        effect = self._effect(args)
        url = str(args.get('url') or '').strip()
        parts = urlsplit(url)
        if parts.scheme not in ('http', 'https') or not parts.netloc:
            raise ValueError('http 또는 https 주소만 열 수 있습니다.')
        asked = args.get('layout')
        if asked not in (None, '') + LAYOUTS:
            raise ValueError('layout은 mobile 또는 desktop입니다.')
        presentation = {'locale': presentation_locale(args.get('locale')),
                        'timezone': presentation_timezone(args.get('timezone'))}
        # #680 review P1-2: never this computer or its private network (the
        # Still UI included).  Name and literal here; the worker checks every
        # navigation again after DNS resolution (redirects, forms, new windows).
        if local_destination(url, self._allowed_origins, self._intranet()):
            raise ToolError(BLOCKED_TEXT, 'blocked_destination')
        if authorization_blocked(url, self._provider_sign_in_policy()):
            from .agent_runtime import not_run
            raise not_run(ToolError(msg('browser.provider_sign_in_off'), 'provider_sign_in_off'))
        self._check()
        # #1401: a navigation declared read/navigate presses and types nothing, so a browser change an
        # earlier Work of the lineage made does not hold it (``effect_mutation_refusal(page_load=True)``);
        # a held or self-set submit it sets off is released only under the full rule.  An interactive load
        # can still run page code (a fetch, a GET with a side effect) that no guard here sees.
        refusal = self._page_load_refusal(url) if effect in ('read', 'navigate') else self._mutation_refusal(url)
        if refusal:
            # An interactive load can run page code and submit without an input
            # step. Neither engine's navigation guard covers all that traffic.
            from .agent_runtime import not_run
            raise not_run(effect_fence_error(refusal))
        fix_presentation = getattr(self._factory, 'fix_presentation', None)
        if callable(fix_presentation):
            if self._presentation is not None:
                _check_presentation(self._presentation, presentation)
                presentation = {key: self._presentation[key] if value is None else value
                                for key, value in presentation.items()}
            presentation = fix_presentation(presentation)   # #1082: refused here, before anything runs
            if self._presentation is None:
                self._presentation = dict(presentation)
        locale, timezone = presentation['locale'], presentation['timezone']
        description = f'{_host(parts)} 페이지 열기'
        state = ''
        if locale or timezone:
            state = f'locale={locale or ""};timezone={timezone or ""}'
            description += ' (' + ', '.join(value for value in (locale, timezone) if value) + ')'
        binding = step_binding(self.work_id, 'browser_open', url, url, url, state=state)
        # #1849 (coordinator decision 2026-12-13): a navigation is a read; no loss cap holds an open on any origin.
        # A payment-declared open's card shows the exact address it would open (its query included).
        self._guard(binding, description, effect == 'payment', url=url, exact=login_window_url(url))
        self._last_input = None   # a submit cancelled on the new page is not that step's (#700)
        # A failed navigation must not leave old element numbers actionable.
        self.last = None
        self._navigation_error = None
        # #233: a browser that could not be started (the factory raised or gave none) received nothing,
        # so the driver is obtained before the address is handed to it.
        driver = self._driver()
        if parts.hostname in self._protected_hosts() or authorization_host(url):
            # The site being signed in to is the request's own client endpoint (RFC 6749 §3.1.2) when it
            # names one; else the page the AI came from.  Only the client host becomes a reference.
            host = authorization_redirect_host(url) if authorization_host(url) else None
            if host and host not in self._protected_hosts():
                outside = self._outside or {}
                self._requested_origin = (outside if outside.get('site') == registrable_domain(host)
                                          else self._origin('https://' + host))
            else:
                self._requested_origin = self._outside
        else:
            self._requested_origin = self._origin(url)
        self._spend_step()   # #620: after the approval and a busy browser, which spend nothing
        from .agent_runtime import handed_off
        handed_off()   # the address goes to the browser from here
        layout = self._layout(parts.hostname, asked or None)
        sent = {'layout': layout} if getattr(driver, 'takes_layout', False) else {}
        try:
            self._call(lambda timeout: driver.goto(url, timeout, **sent), payment=True)
        except ToolError as exc:
            self._navigation_error = exc.code if exc.code in ('browser_timeout', 'unsupported_navigation') else None
            raise
        self._settle()
        page = self._page_state(requested_url=url)
        if sent and layout == 'desktop':
            page['layout'] = layout
        if locale or timezone:
            applied = getattr(driver, 'presentation', None)
            page['presentation'] = {
                'requested': presentation,
                'applied': _presentation_strings(applied, ('locale', 'timezone')),
                'unsupported': list(applied.get('unsupported', [])) if isinstance(applied, dict) else [],
                'observed': getattr(driver, 'presentation_observed', None),
            }
        return page

    def _layout(self, host, asked):
        """The requested layout, kept only for this Work and its sign-in/continuation."""
        keep = getattr(self._factory, 'set_layout', None)
        if asked and callable(keep):
            try:
                keep(host, asked)
            except Exception:
                LOG.warning('browser layout not kept for this Work')
            return asked
        kept = getattr(self._factory, 'layout_for', None)
        try:
            return asked or (kept(host) if callable(kept) else 'mobile')
        except Exception:
            return 'mobile'

    def read(self, args=None):
        resumed = self._resume_self_set_submit()
        if resumed is not None:return resumed
        rounds = load_more_rounds((args or {}).get('load_more'))
        # An interrupted navigation may leave a web document. Observe it only on
        # an explicit read, with normal mediation; never replay navigation.
        if rounds or not (self.driver is not None and self._navigation_error):
            self._require_page()
        self._spend_step()
        loaded = self._load_more(rounds) if rounds else None
        if loaded is None or loaded.get('stopped') == 'unavailable':
            self._settle()
        page = self._page_state()
        if loaded is not None:
            page['loaded'] = loaded
        return page

    def _load_more(self, rounds):
        """Scroll the page to its end up to ``rounds`` times, bounded, and report what appeared (#11).

        The worker stops early when a round adds nothing; the text the page
        added is mediated like page text.  Only scroll positions change: no
        control is pressed, so no effect or approval is involved.
        """
        load = getattr(self._driver(), 'load_more', None)
        if not callable(load):
            # #617: the step is spent on a read, so the read returns the page as shown, and says why no more came.
            return {'rounds': 0, 'stopped': 'unavailable', 'new_content': False, 'text': '',
                    'note': LOAD_MORE_UNAVAILABLE_TEXT}
        seconds = LOAD_MORE_SECONDS
        if self.budget is not None:
            try:
                seconds = min(seconds, self.budget.remaining() - LOAD_MORE_RESERVE_SECONDS)
            except Exception:
                pass
        if seconds < 1.0:
            # #11 review: the Work's remaining time cannot hold a round and the worker's
            # grace, so nothing is scrolled rather than running past the Work deadline.
            return {'rounds': 0, 'stopped': 'time', 'new_content': False, 'text': ''}
        # #244: the owner's Stop ends a running load-more at its next round, not after its time bound.
        stop = self._owner_stopped if self.budget is not None else None
        answer = self._call(lambda timeout: load(rounds, min(seconds, max(1.0, timeout - LOAD_MORE_RESERVE_SECONDS)),
                                                 timeout, stop=stop))
        if stop is not None and stop():
            self.budget.check()   # stopped: the read fails as stopped and returns no page text
        answer = answer if isinstance(answer, dict) else {}
        text = scrub(str(answer.get('text') or '')[:TEXT_LIMIT * 2])[0]
        text = re.sub(r'\n{3,}', '\n\n', text).strip()
        stopped = answer.get('stopped')
        loaded = {'rounds': min(rounds, max(0, int(answer.get('rounds') or 0))),
                  'stopped': stopped if stopped in LOAD_MORE_STOPS else 'unknown',
                  'new_content': bool(answer.get('added')), 'text': text[:TEXT_LIMIT]}
        if len(text) > TEXT_LIMIT or answer.get('capped') is True:
            # More appeared than the read returns: the text cap, or a round's element cap (#11 review).
            loaded['text_truncated'] = True
        if answer.get('navigation_refused'):
            # The page tried to leave while it scrolled; the read stayed on it.
            loaded['navigation_refused'] = True
        return loaded

    def find(self, args):
        resumed = self._resume_self_set_submit()
        if resumed is not None:return resumed
        self._require_page()
        self._spend_step()
        snapshot = self._snapshot()
        return {**find_in_snapshot(snapshot, args.get('text')), 'signed_in': snapshot['signed_in']}

    def _named_cover(self, exc, snapshot):
        """``exc`` again, its covered-target refusal naming the cover in model terms (#1395).

        The worker reports the covering layer's text and its controls by raw
        index; the model knows controls by the numbers of the last page state,
        so only controls listed there are named, and the text and names are
        scrubbed like any page text.  A typing step whose press moved the focus
        elsewhere names the field that took it the same way (#12).
        """
        if getattr(exc, 'code', None) == PRESS_UNCONFIRMED_CODE:
            # #103: the cover named in model terms; the unknown effect and the observation stay.
            cover = getattr(exc, 'cover', None)
            named = self._model_cover(cover, snapshot) if isinstance(cover, dict) else None
            renamed = ToolError(press_text(named, getattr(exc, 'navigated', False)), exc.code)
            for key in ('effect', 'observed_step'):
                if getattr(exc, key, None) is not None:
                    setattr(renamed, key, getattr(exc, key))
            return renamed
        focused = getattr(exc, 'focused', None)
        if isinstance(focused, dict):
            name = scrub(str(focused.get('name') or '')[:NAME_LIMIT])[0]
            return ToolError(target_text('focus_moved', {'name': name}), exc.code)
        cover = getattr(exc, 'cover', None)
        if not isinstance(cover, dict):
            return exc
        return ToolError(target_text('target_obscured', self._model_cover(cover, snapshot)), exc.code)

    def _model_cover(self, cover, snapshot):
        """A cover the worker reported by raw index, in the model's element numbers, scrubbed (#1395)."""
        numbers = {row.get('index'): row.get('n') for row in snapshot.get('_elements') or () if isinstance(row, dict)}
        controls = []
        for item in cover.get('controls') or ():
            n = numbers.get(item.get('index')) if isinstance(item, dict) else None
            if isinstance(n, int):
                controls.append({'index': n, 'name': scrub(str(item.get('name') or '')[:NAME_LIMIT])[0]})
        return {'text': scrub(str(cover.get('text') or '')[:400])[0], 'controls': controls}

    def click(self, args):
        resumed = self._resume_self_set_submit()
        if resumed is not None:return resumed
        effect = self._effect(args)
        self._refuse_in_rehearsal(effect)
        self._require_page()
        self._check()
        snapshot = self._snapshot()
        self._refuse_on_provider(snapshot)   # #636: before the target is even resolved
        element = resolve_target(snapshot, args.get('target'))
        refusal = self._mutation_refusal(snapshot['_page'])
        if refusal:
            # A read label alone cannot make a page press read-only. Keep
            # plain navigation available without running the element's handlers.
            if effect in ('read', 'navigate') and link_address(element):
                return self._follow_link(element, snapshot)
            raise effect_fence_error(refusal)
        key = target_key(element)
        # #758: a control whose name commits a purchase needs approval whatever form it
        # is in (a stored payment method or a fetch charge leaves no card field to see).
        # #619: this deterministic floor, the payment form and the worker's ``payment``
        # declaration remain the payment floor; self-set non-payment presses also
        # receive the minimized reversibility judgment below (#717).
        required = bool(element['submit_guarded'] or element['commit'] or effect == 'payment')
        state, summary, exact = self._click_preview(snapshot, element, scope=not required)
        words = self._approval_words(args, element)
        form = self._press_form(snapshot, element)
        binding = step_binding(self.work_id, 'browser_click', snapshot['_page'], key, key, bind_form_state(state, form))
        self._ask_for_held_submit(binding)
        write_ticket=None
        gate=getattr(self.approvals,'self_set_write',None)
        if not required and callable(gate):
            # #971: a plain link the step declares as reading or navigating is a navigation;
            # in a Work whose presses are narrowed the gate answers FOLLOW_LINK for it.
            # #1849: the gate is also given any plain link's address (``href``), whatever the step declares: at a
            # loss cap on the page's site every link press is followed (a GET, no page handler), never pressed.
            href = link_address(element)
            link = bool(href) and effect in ('read', 'navigate')
            write_ticket=gate(binding,None,'browser_click',page_reference(snapshot['_page']),
                 self._write_metadata(snapshot, element),description=exact,
                 note=approval_summary(words, summary) if words else '', require_note=True,
                 values=self._press_values(snapshot, element, url=snapshot['_page'], target=key, state=state),
                 form_method=self._form_method(snapshot, element),
                 **({'link': True} if link else {}), **({'href': href} if href else {}),
                 **({'declared': effect} if effect in ('read', 'navigate') else {}))   # #2110
            if write_ticket == FOLLOW_LINK:
                return self._follow_link(element, snapshot)
        try:
            if write_ticket:
                # Judgment can yield while the page changes. Dispatch only the input
                # state the owner saw; non-payment consent never covers a new payment.
                current = self._snapshot()
                current_element = resolve_target(current, args.get('target'))
                current_key = target_key(current_element)
                current_state = bind_form_state(self._click_preview(current, current_element, scope=True)[0],
                                                self._press_form(current, current_element))
                current_binding = step_binding(self.work_id, 'browser_click', current['_page'],
                                               current_key, current_key, current_state)
                if (current_binding != binding or current_element.get('commit') or
                        current_element.get('submit_guarded')):
                    raise ToolError(TARGET_TEXT, 'target_unavailable')
                snapshot, element = current, current_element
            approved = False if write_ticket else self._guard(binding, summary, required, url=snapshot['_page'], exact=exact, words=words,
                                                              origins=self._press_payment_origins(snapshot, element))
            self._spend_step()   # #620: a press held for approval, or on a missing target, spends nothing
        except Exception:
            if write_ticket:self.approvals.self_set_write_release(write_ticket)
            raise
        before = page_reference(snapshot.get('url'))
        confirm_ok = not page_shows_payment(snapshot)
        submit_scope = self._autonomous_submit_scope()
        try:
            answer = self._input(lambda timeout: self._driver().click(element['index'], timeout, approved=approved,
                                                                      confirm_ok=confirm_ok, **submit_scope),
                                 summary, binding, write_ticket=write_ticket, form=form)
        except ToolError as exc:
            if write_ticket:self.approvals.self_set_write_finished(write_ticket,observed=False)
            raise self._named_cover(self._observed(exc, approved), snapshot) from None
        if write_ticket:self.approvals.self_set_write_finished(write_ticket)
        if isinstance(answer, dict) and answer.get('navigated'):
            self._last_input = None   # #700: the page it was sent to is gone
        # #736: the worker answers once any navigation the click started has
        # committed; the content of the page it landed on is then settled too.
        self._settle()
        page = self._page_state()
        if (isinstance(answer, dict) and answer.get('navigated')) or page_reference(page.get('url')) != before:
            page['navigated'] = True
            self._last_input = None
        return self._with_dialogs(observe_step(page, answer, approved), answer)

    def _follow_link(self, element, snapshot):
        """#971: open a plain link's address as ``browser_open`` does, instead of pressing it.

        Used only where the write gate narrows presses (a Work that read outside content,
        or a self-set unattended run).  Every check ``open`` makes applies (this computer
        and its private network, provider sign-in, the Work's budget and Stop), and no
        page handler runs, so the step can do no more than ``browser_open`` of that address.
        """
        before = page_reference(snapshot.get('url'))
        page = self.open({'url': link_address(element), 'effect': 'navigate'})
        # What ran is an address open, not a press; the step's record says so, and
        # ``agent_runtime.page_load_only`` then counts it as ``browser_open`` is counted.
        page['link_opened'] = True
        if page_reference(page.get('url')) != before:
            page['navigated'] = True
        return page

    def _click_preview(self, snapshot, element, *, scope):
        """Readable input and binding share one source, before secret redaction (#744)."""
        state = self._state_of(snapshot, element, scope=scope)
        name = str(element.get('name') or element.get('role') or '')
        # #2125: the page's words are quoted as the page's; a control with no usable name is said to have none.
        label, site = self._page_label(element.get('name')), _host(urlsplit(snapshot['_page']))
        description = msg('browser.press_step', site=site, name=label) if label else msg('browser.press_step_unnamed', site=site)
        if element.get('commit'):
            matched, context = element.get('detail') or ('', '')
            matched, context = scrub(matched)[0], scrub(context)[0]
            state += '\n\x1ecommit ' + matched + '\n' + context
            if matched and matched != name:
                description += ' · ' + msg('browser.press_payment_word', text=self._page_label(matched))
            if context:
                description += ' · ' + msg('browser.press_page_text', text=self._page_label(context, 300))
        forms = {element.get('form'), element.get('label_form')}
        forms.update(row.get('form') for row in snapshot.get('_elements', ()) if row.get('payment'))
        # Queries are readable here and bound too; page_reference alone drops them.
        exact = json.dumps({'url': snapshot.get('_window_url') or snapshot['_page'],
                            'target': target_key(element), 'state': state,
                            'form_actions': {str(form): login_window_url(action)
                                for form, action in snapshot.get('_form_actions', {}).items() if form in forms}},
                           ensure_ascii=False, sort_keys=True, indent=2)
        actions = '\n'.join(f'{form}: {login_window_url(action)}' for form, action in
                            snapshot.get('_form_actions', {}).items() if form in forms)
        return exact, description, msg('browser.click_preview', url=snapshot.get('_window_url') or snapshot['_page'],
                                       target=target_key(element), state=state, actions=actions)

    def _with_dialogs(self, page, answer):
        """#936: a page's own alert/confirm/prompt during the step, mediated like page text."""
        if isinstance(answer, dict) and answer.get('app_link'):
            page['note'] = msg('browser.app_link_not_followed')
        rows = answer.get('dialogs') if isinstance(answer, dict) else None
        if rows:
            page['dialogs'] = [{'kind': row['kind'], 'message': scrub(row['message'])[0],
                                'answer': DIALOG_OUTCOMES[row['outcome']]} for row in rows]
        return page

    @staticmethod
    def _write_metadata(snapshot, element):
        return (str(element.get('role') or ''), str(element.get('name') or ''),
                *snapshot.get('_form_field_names', {}).get(element.get('form'), ()))

    @staticmethod
    def _form_method(snapshot, element):
        """#1192: the method of the form ``element`` is in, from Still's own snapshot; '' outside a form."""
        return snapshot.get('_form_methods', {}).get(element.get('form'), '') if element.get('form') is not None else ''

    @staticmethod
    def _press_action(snapshot, element):
        """#1849 review: where the form ``element`` is in (or a label of it forwards to) posts, from Still's own
        snapshot; '' outside a form.  A press or an Enter there can submit that form."""
        form = element.get('form') if element.get('form') is not None else element.get('label_form')
        return str(snapshot.get('_form_actions', {}).get(form) or '') if form is not None else ''

    def _press_payment_origins(self, snapshot, element):
        """Page, associated form, and every payment form the worker can give this press an allowance."""
        related = (element.get('form'), element.get('label_form'))
        own = [form for form in related if form in snapshot['_guarded_forms']]
        covered = own or sorted(snapshot['_payment_forms'])
        origins = step_origins(snapshot['_page'], self._press_action(snapshot, element))
        origins.extend(site_origin(snapshot['_form_actions'].get(form)) for form in covered)
        return list(dict.fromkeys(origins))

    def _autonomous_submit_scope(self):
        # A press ticket cannot preauthorize an asynchronous POST on an account whose cap can trip.
        payment = getattr(self, '_autonomy_payment', None)
        if not payment:
            return {}
        origins = payment[3]
        held = getattr(self.approvals, 'payment_posts_held', lambda _origins: False)
        return {'payment_submit_scope': {'origins': origins, 'hold_posts': held(origins)}}

    @staticmethod
    def _press_form(snapshot, element):
        """#1849 review: the record (``form_match``) of the form ``element`` is in (or a label of it forwards to), from
        the snapshot the step was approved on; None outside a form."""
        form = element.get('form') if element.get('form') is not None else element.get('label_form')
        return snapshot.get('_form_records', {}).get(form) if form is not None else None

    def _press_values(self, snapshot, element, **values):
        """The values a press or typing step is judged on (#1849 review), with its form's action and method, so the
        step also goes through the origin that form posts to (``self_set_writes.cap_accounts``)."""
        action = self._press_action(snapshot, element)
        if action:
            form = element.get('form') if element.get('form') is not None else element.get('label_form')
            values['action'] = action
            values['method'] = snapshot.get('_form_methods', {}).get(form, '')
        return values

    def type(self, args):
        resumed = self._resume_self_set_submit()
        if resumed is not None:return resumed
        effect = self._effect(args)
        self._refuse_in_rehearsal(effect)
        self._require_page()
        text = str(args.get('text') or '')
        if len(text) > 2000:
            raise ValueError('입력 텍스트는 2000자 이하여야 합니다.')
        self._check()
        snapshot = self._snapshot()
        self._refuse_on_provider(snapshot)   # #636: nothing is typed on the provider's pages
        refusal = self._mutation_refusal(snapshot['_page'])
        if refusal:
            raise effect_fence_error(refusal)
        element = resolve_target(snapshot, args.get('target'))
        form = self._press_form(snapshot, element)
        binding = step_binding(self.work_id, 'browser_type', snapshot['_page'], target_key(element), text,
                               bind_form_state(self._state_of(snapshot, element), form))
        self._ask_for_held_submit(binding)
        name = self._page_label(element.get('name'))
        site = _host(urlsplit(snapshot['_page']))
        description = msg('browser.type_step', site=site, name=name) if name else msg('browser.type_step_unnamed', site=site)
        # Typing presses the field first, so a label forwarding that press is guarded too.
        required = element['payment'] or element.get('forwards_payment') or effect == 'payment'
        words = self._approval_words(args, element)
        # What may be a credential, card value or code is never repeated; the owner is told that it is left out.
        withheld = credential_input(element, text)
        # The note is checked as the AI wrote it: cut first, it could keep part of the typed text.
        if withheld and repeats_text(args.get('approval_note'), text):
            words = ''
        shown = msg('browser.type_preview', url=page_reference(snapshot['_page']), target=target_key(element),
                    text=msg('browser.type_text_withheld') if withheld else text)
        # insertText is not a keyboard Enter: multiline local input stays local.
        # Any page-triggered submit is separately caught by the native form guard.
        write_ticket = None
        gate = getattr(self.approvals, 'self_set_write', None)
        # #2293: typing the owner said no to goes through the gate whatever the step now declares.
        refused = getattr(self.approvals, 'self_set_declined', None)
        if not required and callable(gate) and (effect == 'mutate' or args.get('submit') or args.get('key') == 'Enter'
                                                or callable(refused) and refused(binding)):
            write_ticket = gate(binding, None, 'browser_type', page_reference(snapshot['_page']),
                                self._write_metadata(snapshot, element), description=shown,
                                note=approval_summary(words, description) if words else '', require_note=True,
                                values=self._press_values(snapshot, element, url=snapshot['_page'],
                                                          target=target_key(element), text=text,
                                                          state=self._state_of(snapshot, element)),
                                form_method=self._form_method(snapshot, element))
        try:
            if write_ticket:
                current = self._snapshot()
                current_element = resolve_target(current, args.get('target'))
                current_state = bind_form_state(self._state_of(current, current_element),
                                                self._press_form(current, current_element))
                rebound = step_binding(self.work_id, 'browser_type', current['_page'], target_key(current_element),
                                       text, current_state)
                if rebound != binding or current_element.get('payment') or current_element.get('forwards_payment'):
                    raise ToolError(TARGET_TEXT, 'target_unavailable')
                snapshot, element = current, current_element
            approved = self._guard(binding, description, required, url=snapshot['_page'], autonomy=not element['guarded'],
                                   words=words, shown=shown, origins=self._press_payment_origins(snapshot, element))
            self._spend_step()   # #620: typing held for approval, or into a missing field, spends nothing
        except Exception:
            if write_ticket:self.approvals.self_set_write_release(write_ticket)
            raise
        confirm_ok = not page_shows_payment(snapshot)
        submit_scope = self._autonomous_submit_scope()
        try:
            answer = self._input(lambda timeout: self._driver().type(element['index'], text, timeout, approved=approved,
                                                                     confirm_ok=confirm_ok, **submit_scope),
                                 description, binding, write_ticket=write_ticket, form=form)
        except ToolError as exc:
            if write_ticket:self.approvals.self_set_write_finished(write_ticket,observed=False)
            raise self._named_cover(self._observed(exc, approved), snapshot) from None
        if write_ticket:self.approvals.self_set_write_finished(write_ticket)
        return self._with_dialogs(observe_step(self._page_state(), answer, approved), answer)


    @staticmethod
    def _state_of(snapshot, element, *, scope=False):
        """The state a step on ``element`` is bound to (#698).

        Its own form's state (else its scoped container or the page text), the state of the form its
        label forwards a press to, and every payment form's state, each with
        the form's identity: a changed non-card value of the payment form, or
        a label pointed at another identical form, asks again.
        """
        states = snapshot.get('_states') or {}
        key = element.get('form')
        # A payment-floor press keeps the page binding, including amounts or terms outside its container.
        if key is None and scope and element.get('container') is not None:
            key = ('container', element['container'])
        parts = [states.get(key, states.get(None, ''))]
        if element.get('label_form') is not None:
            parts.append('label -> ' + states.get(element['label_form'], ''))
        payment = snapshot.get('_payment_states') or {}
        parts.extend(payment[identity] for identity in sorted(payment))
        return '\n\x1e'.join(parts)

    def _require_page(self):
        if self.driver is None or self.last is None:
            raise ToolError(NO_PAGE_TEXT, 'no_page')

    def close(self, *, preserve=True):
        hold = getattr(self.approvals, 'self_set_browser_hold', None)
        if preserve and callable(hold) and (getattr(self, '_self_set_submit', None) or self._network_hold()) and hold(self):
            return
        self._self_set_submit = None
        driver, self.driver = self.driver, None
        if driver is not None:
            try:
                driver.close()
            except Exception:
                pass


# --- the embedded engine (SEC-BROWSER-02 #680) ----------------------------------

#: The typed refusal when this computer cannot run the embedded engine.
UNAVAILABLE_CODE = 'browser_unavailable_platform'
PLATFORM_TEXT = ('브라우저 기능은 macOS와 Linux 데스크톱(x86_64·arm64)에서 제공됩니다. 이 컴퓨터에서는 브라우저가 '
                 '필요한 단계를 실행하지 않습니다.')
#: #34: the Linux desktop worker's own reasons (``chromium_unavailable_reason`` and its first start).
LINUX_DEPENDENCY_TEXT = ('Linux 브라우저 구성요소(playwright, secretstorage)가 없어 브라우저 기능을 사용할 수 없습니다. '
                         'Still을 다시 설치한 뒤 다시 시작하세요.')
DISPLAY_TEXT = ('브라우저 기능은 데스크톱 화면이 있는 세션에서만 동작합니다. 데스크톱에 로그인한 상태에서 Still을 '
                '시작하세요.')
DOWNLOAD_TEXT = ('Linux 브라우저용 Chromium을 내려받거나 확인하지 못했습니다. 네트워크를 확인한 뒤 다시 시도하세요. '
                 '확인되지 않은 파일은 실행하지 않습니다.')
PREPARING_TEXT = ('브라우저를 처음 쓰기 위해 Chromium(약 200MB)을 내려받아 확인하고 있습니다. 끝나면 브라우저가 필요한 '
                  '요청을 다시 해 주세요.')
LIBRARIES_TEXT = ('이 Linux 데스크톱에는 Chromium이 쓰는 시스템 라이브러리 일부가 없어 브라우저를 시작하지 못했습니다. '
                  '터미널에서 아래 명령을 한 번 실행한 뒤 다시 시도하세요. 관리자 비밀번호가 필요하며, Ubuntu 패키지 '
                  '관리자로 필요한 라이브러리만 설치합니다.')
SANDBOX_TEXT = ('Ubuntu 보안 설정 때문에 Still의 Chromium이 보호 모드(샌드박스)로 시작하지 못했습니다. 터미널에서 아래 '
                '명령을 한 번 실행한 뒤 다시 시도하세요. 관리자 비밀번호가 필요하며, Still의 Chromium 하나에만 사용자 '
                '네임스페이스를 허용합니다.')


def sandbox_text(chrome):
    """``SANDBOX_TEXT`` with the one command that lets exactly ``chrome`` start its sandbox (#34)."""
    from . import chromium_runtime
    try:
        return SANDBOX_TEXT + '\n\n' + chromium_runtime.apparmor_setup(chrome)
    except ValueError:
        return SANDBOX_TEXT
DEPENDENCY_TEXT = ('macOS 시스템 WebKit 연결 구성요소(pyobjc-framework-WebKit)가 없어 브라우저 기능을 사용할 수 '
                   '없습니다. Still을 다시 설치한 뒤 다시 시작하세요.')
GOOGLE_NOTE = 'Google 로그인은 내장 브라우저에서 지원되지 않습니다.'
TARGET_TEXT = ('대상 요소가 바뀌었거나 다른 요소에 가려져 있어 실행하지 않았습니다. browser_read로 페이지를 다시 '
               '확인하세요.')
HIDDEN_TEXT = ('대상 요소가 화면에 보이지 않아 실행하지 않았습니다. 닫힌 메뉴나 패널 안의 요소(offscreen)라면 그 메뉴를 여는 '
               '버튼을 먼저 누르거나, 링크(href)가 있으면 browser_open으로 여세요. 아니면 browser_read로 페이지를 다시 확인하세요.')
OBSCURED_TEXT = '대상 요소가 다른 요소에 가려져 있어 누르지 않았습니다.'
#: #12: why a press or typing step on a checked element did not run, one reason each.
MISSING_TEXT = '대상 요소가 페이지에서 사라져 실행하지 않았습니다. browser_read로 페이지를 다시 확인하세요.'
CHANGED_TEXT = '대상 요소가 마지막으로 확인한 뒤 바뀌어 실행하지 않았습니다. browser_read로 페이지를 다시 확인하세요.'
NOT_TYPABLE_TEXT = '대상 요소는 글자를 입력할 수 있는 입력란이 아니어서 입력하지 않았습니다. 입력란을 대상으로 다시 시도하세요.'
NOT_FOCUSED_TEXT = ('대상 입력란을 눌렀지만 입력 초점이 잡히지 않아 입력하지 않았습니다. browser_read로 페이지를 다시 '
                    '확인하세요.')
#: #102: the press reached another element: the target moved off the pressed point, or
#: (no longer visible which) something covered it or it moved meanwhile.
MOVED_TEXT = '누르는 사이 대상 요소가 자리를 옮겨 대상이 눌리지 않았습니다. browser_read로 페이지를 다시 확인하세요.'
MISSED_TEXT = ('누른 곳에 대상이 아닌 다른 요소가 있어 대상이 눌리지 않았습니다. 그 사이 대상이 가려졌거나 움직였을 수 '
               '있습니다. browser_read로 페이지를 다시 확인하세요.')
FOCUS_MOVED_TEXT = '입력란을 누르자 페이지가 입력 초점을 다른 요소로 옮겨, 확인하지 않은 그 요소에는 입력하지 않았습니다.'
#: #103: the native press reached the page, but no click on the target confirmed it (a
#: layer the page put over it during the press, a press never released, or a page that
#: went away).  Handlers the press did run may have changed something: never replayed.
PRESS_UNCONFIRMED_CODE = 'press_unconfirmed'
PRESS_UNCONFIRMED_TEXT = ('대상을 눌렀지만 대상에서 클릭이 확인되지 않았습니다. 누르기는 페이지에 전달됐으므로 그 사이 '
                          '페이지가 바뀌었을 수 있습니다.')
PRESS_NAVIGATED_TEXT = '누르는 사이 페이지가 다른 곳으로 이동했습니다.'
PRESS_CHECK_TEXT = '같은 누르기를 반복하기 전에 browser_read로 페이지를 먼저 확인하세요.'
TARGET_TEXTS = {'target_missing': MISSING_TEXT, 'target_changed': CHANGED_TEXT, 'target_hidden': HIDDEN_TEXT,
                'not_typable': NOT_TYPABLE_TEXT, 'not_focusable': NOT_FOCUSED_TEXT,
                'target_moved': MOVED_TEXT, 'press_missed': MISSED_TEXT}


def press_text(cover=None, navigated=False):
    """#103: what the model reads for a press that reached the page with no click on the target.

    It names what covers the pressed point now, as a covered-target refusal does
    (#1395), and says to read the page before pressing again: the press may have
    changed it.
    """
    parts = [PRESS_UNCONFIRMED_TEXT]
    if navigated:
        parts.append(PRESS_NAVIGATED_TEXT)
    text, controls = _cover_parts(cover)
    if text:
        parts.append(f'누른 자리를 가린 요소: “{text}”.')
    if controls:
        parts.append('그 안의 요소: ' + ' · '.join(controls) + '.')
    parts.append(PRESS_CHECK_TEXT)
    return ' '.join(parts)


def _cover_parts(cover):
    """A cover's text and its listed controls (``"<n> <name>"``), bounded (#1395)."""
    cover = cover if isinstance(cover, dict) else {}
    text = ' '.join(str(cover.get('text') or '').split())[:160]
    controls = [f"{item['index']} {' '.join(str(item.get('name') or '').split())[:80]}".strip()
                for item in (cover.get('controls') or [])[:8]
                if isinstance(item, dict) and isinstance(item.get('index'), int) and not isinstance(item.get('index'), bool)]
    return text, controls


def target_text(code, cover=None):
    """The refusal the model reads for a target the worker would not press (#1395).

    A covered target names what covers it - its text and the listed controls
    inside it, by element number - so the model can close or move it rather
    than re-reading and pressing the same element.  The press is refused the
    same way whatever the reason.
    """
    if code == 'focus_moved':
        # #12: the field that took the focus, named so the model can target it in a new step.
        name = ' '.join(str((cover or {}).get('name') or '').split())[:80] if isinstance(cover, dict) else ''
        return FOCUS_MOVED_TEXT + (f' 초점을 받은 요소: “{name}”.' if name else '') + \
            ' browser_read로 페이지를 다시 확인한 뒤 입력할 입력란을 대상으로 다시 시도하세요.'
    if code != 'target_obscured':
        return TARGET_TEXTS.get(code, TARGET_TEXT)
    text, controls = _cover_parts(cover)
    if not text and not controls:
        return OBSCURED_TEXT + ' browser_read로 페이지를 다시 확인하세요.'
    parts = [OBSCURED_TEXT]
    if text:
        parts.append(f'가린 요소: “{text}”.')
    if controls:
        parts.append('그 안의 요소: ' + ' · '.join(controls) + '.')
        parts.append('가린 요소를 닫거나 치운 뒤 다시 시도하세요.')
    else:
        # No numbered control to close it with: reading the page again is still the way on.
        parts.append('browser_read로 페이지를 다시 확인해 가린 요소를 닫을 방법을 찾으세요.')
    return ' '.join(parts)
def local_destination(url, allowed_origins=(), intranet=()):
    """True when ``url`` names this computer or a private network by name or literal address.

    ``browser_worker.local_url`` over the public-page guard's tables
    (``local_tools``): localhost, ``.local``/``.localhost``/``.internal``/
    ``.home.arpa``, loopback, private, link-local, reserved and multicast.  No
    DNS here; the worker resolves every navigation it performs.
    ``allowed_origins`` is the test-only exact ``host:port`` allowance;
    ``intranet`` (#209) the owner's declared intranet ``host:port`` keys.
    """
    from .browser_worker import local_url
    return local_url(url, allowed_origins, intranet)


LOG = logging.getLogger(__name__)


@functools.lru_cache(maxsize=1)
def _public_suffix_list():
    """The Mozilla Public Suffix List (``publicsuffixlist``'s bundled copy; never fetched), or None when absent."""
    try:
        from publicsuffixlist import PublicSuffixList
    except ImportError:
        LOG.warning('publicsuffixlist is not installed: login prompts show the whole host (pip install -e .)')
        return None
    return PublicSuffixList()


def ascii_host(host):
    """``host`` in ASCII, every non-ASCII label as its raw punycode (RFC 3492), so a lookalike is shown as spelled (#716).

    Never raw Unicode and never an IDNA2003 mapping (the stdlib ``idna``
    codec turns ``ß`` into ``ss``, another real domain, and rejects labels
    WebKit's UTS #46 processing loads).  Only the compatibility folding UTS
    #46 also applies is kept: NFKC, lowercase, the ideographic full stop as
    a dot and a dropped soft hyphen; a label is never otherwise rewritten.
    """
    host = unicodedata.normalize('NFKC', str(host or '')).replace('\u3002', '.').replace('\u00ad', '').strip().lower().rstrip('.')
    return '.'.join(label if label.isascii() else 'xn--' + label.encode('punycode').decode('ascii')
                    for label in host.split('.'))


def landed_host(url):
    """The host of the page a login window landed on (``show``/``goto``'s final URL), or None (#749).

    Only the host leaves the window: never its path, query or fragment.
    """
    try:
        parts = urlsplit(str(url or ''))
    except ValueError:
        return None
    return parts.hostname if parts.scheme in ('http', 'https') and parts.hostname else None


def registrable_domain(host):
    """The registrable domain (eTLD+1) of ``host`` by the Public Suffix List, in ASCII form (#716).

    ``accounts.example.com.lookalike.io`` -> ``lookalike.io``; ``shop.example.co.kr``
    -> ``example.co.kr``.  An IP literal, a bare public suffix, or a missing
    list gives the whole host back: never a shorter name than the list supports.
    """
    host = ascii_host(host)
    try:
        ipaddress.ip_address(host.strip('[]'))
        return host
    except ValueError:
        pass
    psl = _public_suffix_list()
    return (psl.privatesuffix(host) if psl is not None and host else None) or host


#: Environment names a worker inherits: nothing else (no provider keys, tokens
#: or Still settings).  ``PYTHONPATH`` lets a source checkout find the package.
#: #34: the Linux worker also needs the desktop session it shows its window and reads the keyring in.
WORKER_ENVIRONMENT = ('PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL', 'LC_CTYPE', 'PYTHONPATH',
                      'DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS')


def worker_environment(base=None):
    base = os.environ if base is None else base
    env = {name: base[name] for name in WORKER_ENVIRONMENT if base.get(name)}
    env.setdefault('PATH', '/usr/bin:/bin')
    if env.get('PYTHONPATH'):
        # The worker runs in the profile's folder: a relative entry would name another directory (#709 review).
        env['PYTHONPATH'] = os.pathsep.join(os.path.abspath(entry) for entry in env['PYTHONPATH'].split(os.pathsep) if entry)
    return env


#: Worker error codes that mean "the element the guard classified is not what the pointer would hit".
TARGET_ERRORS = frozenset({'target_missing', 'target_changed', 'target_hidden', 'target_obscured', 'not_typable',
                           'not_focusable', 'focus_moved', 'target_moved', 'press_missed', 'bad_target',
                           'submit_changed'})
WORKER_START_SECONDS = 30
#: #34: how long a failed Chromium download or a refused sandbox keeps the browser shown as unavailable.
START_RETRY_SECONDS = 60
WORKER_GRACE_SECONDS = 5
WORKER_QUIT_SECONDS = 5
LOGIN_OPEN_SECONDS = 45
#: Legacy filename only: existing contents are left untouched and never read.
LAYOUTS_NAME = 'layouts.json'
#: #939: the phone inputs a login window accepts, as the worker's ``remote_*`` ops.
REMOTE_INPUT_KINDS = ('tap', 'text', 'key', 'nav', 'dialog', 'layout')
#: #293: the focused-element kinds a frame may report (the worker's ``REMOTE_FOCUS_KINDS``).
REMOTE_FOCUS_KINDS = ('text', 'password', 'frame')
#: #709: how long closing a login window waits for its save and release.
LOGIN_CLOSE_SECONDS = 20
#: #709: how many closed login windows' outcomes a profile remembers.
LOGIN_WINDOWS_KEPT = 16
#: #709: the longest a ``browser_open``/``browser_read`` waits for a
#: client-rendered page's content to settle (``browser_worker.op_settle``).
RENDER_SETTLE_SECONDS = 6.0
#: #990: a site the owner signed in to through Still is kept signed in by loading one of its
#: pages in the hidden worker (saving cookies alone extends nothing): at least this often ...
KEEPALIVE_SECONDS = 3 * 3600
#: ... and this long before the earliest stored cookie of the site expires,
KEEPALIVE_LEAD_SECONDS = 600
#: but never more often than this.  Generic: no site has its own value (Constitution C16).
KEEPALIVE_MIN_GAP_SECONDS = 3600
#: #990: the profile holder name of a keep-alive, and how long another holder waits for one to finish.
KEEPALIVE_HOLDER = 'keepalive'
KEEPALIVE_YIELD_SECONDS = ACTION_TIMEOUT_SECONDS + 15
BROWSER_WAIT_SECONDS = 120
#: #1041: each refresh's interval varies by up to this fraction either way, so refreshes never come
#: at a machine-regular cadence (a regular one drew a bot-activity alert, 2026-10-06).
KEEPALIVE_JITTER = 0.2


def keepalive_interval(site, last):
    """The interval before ``site``'s next refresh after the one at ``last`` (#1041).

    ``KEEPALIVE_SECONDS`` varied by up to ``KEEPALIVE_JITTER`` either way,
    deterministic for one ``(site, last)`` so every check before the refresh
    sees the same due time.  Pure.
    """
    digest = hashlib.sha256(f'{site}|{float(last or 0):.3f}'.encode()).digest()
    fraction = int.from_bytes(digest[:4], 'big') / 0xFFFFFFFF   # 0..1
    return KEEPALIVE_SECONDS * (1 - KEEPALIVE_JITTER + 2 * KEEPALIVE_JITTER * fraction)


def keepalive_due_at(expiries, last, now, interval=KEEPALIVE_SECONDS):
    """When a signed-in site's session should next be refreshed (#990), from its cookies' expiries.

    ``last`` is the later of the sign-in and the last refresh.  A cookie that
    lived no longer than ``KEEPALIVE_LEAD_SECONDS`` past ``last`` (a token
    re-issued every few minutes anyway), one already expired, or a
    session-only one (``None``) sets no earlier time.  #1269: measured from
    ``last``, not ``now``, so the earlier time can arrive: measured from
    ``now`` a cookie left the list exactly when its refresh became due.
    ``interval`` (#1041) is this refresh's jittered cadence
    (``keepalive_interval``).  Pure.
    """
    last = float(last or 0)
    interval = float(interval or KEEPALIVE_SECONDS)
    due = last + interval
    ahead = [float(expires) - KEEPALIVE_LEAD_SECONDS for expires in expiries or ()
             if isinstance(expires, (int, float)) and float(expires) - last > KEEPALIVE_LEAD_SECONDS
             and float(expires) > now]
    if ahead:
        due = min(due, min(ahead))
    return max(due, last + min(KEEPALIVE_MIN_GAP_SECONDS, interval))


#: #1015: a keep-alive is first one plain HTTP request with the site's stored cookies (no page, no
#: browser memory); it says it is the same WebKit client the worker is (WKWebView's default agent).
KEEPALIVE_HTTP_AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)'
KEEPALIVE_HTTP_TIMEOUT = 15
#: Answers that mean the site refused a non-browser request; the refresh falls back to the browser.
KEEPALIVE_HTTP_BLOCKED = frozenset({401, 403, 429, 503})


def _cookie_from_row(row):
    import http.cookiejar
    domain = str(row.get('domain') or '')
    expires = row.get('expires') if isinstance(row.get('expires'), (int, float)) else None
    return http.cookiejar.Cookie(
        0, str(row['name']), str(row.get('value') or ''), None, False, domain, domain.startswith('.'),
        domain.startswith('.'), str(row.get('path') or '/'), True, bool(row.get('secure')),
        int(expires) if expires is not None else None, expires is None, None, None,
        {'HttpOnly': None} if row.get('http_only') else {})


def _row_from_cookie(cookie, before):
    old = before.get((cookie.name, cookie.domain, cookie.path)) or {}
    return {'name': cookie.name, 'value': cookie.value, 'domain': cookie.domain, 'path': cookie.path,
            'expires': cookie.expires, 'secure': bool(cookie.secure),
            'http_only': bool(cookie.has_nonstandard_attr('HttpOnly')) or bool(old.get('http_only')),
            'same_site': old.get('same_site')}


def http_refresh(url, rows, *, allowed_origins=(), opener=None, refusal=destination_refusal, intranet=()):
    """One GET of ``url`` with a site's stored cookie ``rows``, without a browser (#1015).

    Returns ``(state, rows_after)``: ``refreshed`` with every row the site
    still holds after the answer (rotated values and new cookies included),
    ``blocked`` when the site refused a non-browser request
    (``KEEPALIVE_HTTP_BLOCKED``), or ``failed``; ``rows_after`` is None unless
    refreshed.  ``url`` and every redirect pass ``browser_open``'s address rule
    after DNS resolution (``destination_refusal``).  Nothing of the page is read.
    """
    import http.cookiejar
    import urllib.error
    import urllib.request
    if intranet:
        # #209: a declared intranet site's session is kept alive like any other.
        refusal = (lambda check: lambda target, allowed: check(target, allowed, intranet=intranet))(refusal)
    if urlsplit(str(url or '')).scheme not in ('http', 'https') or refusal(url, allowed_origins):
        return 'failed', None
    jar = http.cookiejar.CookieJar()
    before = {}
    # A partitioned cookie (#34, Codex review on #640) belongs to one top-level site's embedded use; this
    # top-level request never sends it, and it is kept as it was.
    partitioned = [row for row in rows or () if isinstance(row, dict) and row.get('partition_key')]
    for row in rows or ():
        if isinstance(row, dict) and row.get('name') and not row.get('partition_key'):
            before[(str(row['name']), str(row.get('domain') or ''), str(row.get('path') or '/'))] = row
            jar.set_cookie(_cookie_from_row(row))

    class Guarded(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if urlsplit(newurl).scheme not in ('http', 'https') or refusal(newurl, allowed_origins):
                raise urllib.error.URLError('blocked_destination')
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    build = opener or urllib.request.build_opener
    client = build(urllib.request.HTTPCookieProcessor(jar), Guarded())
    request = urllib.request.Request(url, headers={'User-Agent': KEEPALIVE_HTTP_AGENT,
                                                   'Accept': 'text/html,application/xhtml+xml'})
    try:
        with client.open(request, timeout=KEEPALIVE_HTTP_TIMEOUT) as response:
            response.read(65536)
            status = getattr(response, 'status', 200)
    except urllib.error.HTTPError as exc:
        return ('blocked' if exc.code in KEEPALIVE_HTTP_BLOCKED else 'failed'), None
    except Exception:
        return 'failed', None
    if status in KEEPALIVE_HTTP_BLOCKED:
        return 'blocked', None
    return 'refreshed', [_row_from_cookie(cookie, before) for cookie in jar] + partitioned


def webkit_unavailable_reason(platform=None, find_spec=None):
    """None when the embedded macOS WebKit engine can run here, else ``platform`` or ``dependency``.

    Only the presence of the PyObjC modules is checked; nothing is imported
    into the server process (AppKit belongs to the worker's main thread).
    """
    platform = sys.platform if platform is None else platform
    find_spec = importlib.util.find_spec if find_spec is None else find_spec
    if platform != 'darwin':
        return 'platform'
    for module in ('objc', 'AppKit', 'WebKit', 'PyObjCTools'):
        try:
            if find_spec(module) is None:
                return 'dependency'
        except (ImportError, ValueError):
            return 'dependency'
    return None


def chromium_unavailable_reason(find_spec=None, environ=None, machine=None):
    """None when the Linux Chromium worker (#34) can run here, else ``platform``, ``dependency`` or ``display``.

    Only presence is checked: a pinned build for this machine, the
    ``playwright`` and ``secretstorage`` packages, and a desktop session.
    Nothing is downloaded or started here; the Chromium download and the
    sandbox are checked when the worker first starts.
    """
    from . import chromium_runtime
    find_spec = importlib.util.find_spec if find_spec is None else find_spec
    if chromium_runtime.pin(system='Linux', machine=machine) is None:
        return 'platform'
    for module in ('playwright', 'secretstorage'):
        try:
            if find_spec(module) is None:
                return 'dependency'
        except (ImportError, ValueError):
            return 'dependency'
    environ = os.environ if environ is None else environ
    # The worker runs Chromium on X11 (``--ozone-platform=x11``, so its window can be parked); a Wayland
    # desktop provides that through XWayland's DISPLAY (Codex review on #640).
    if not environ.get('DISPLAY'):
        return 'display'
    return None


def engine_unavailable_reason(platform=None, find_spec=None, environ=None):
    """None when this computer's browser engine can run: macOS WebKit, or Chromium on a Linux desktop (#34)."""
    platform = sys.platform if platform is None else platform
    if platform == 'darwin':
        return webkit_unavailable_reason(platform, find_spec)
    if platform.startswith('linux'):
        return chromium_unavailable_reason(find_spec, environ)
    return 'platform'


def _worker_options(allowed_origins, locale, timezone):
    options = []
    for origin in allowed_origins:
        options.extend(['--test-allow-origin', str(origin)])
    if locale:
        options.extend(['--locale', locale])
    if timezone:
        options.extend(['--timezone', timezone])
    return options


def chromium_worker_command(profile_id, chrome, allowed_origins=(), *, locale=None, timezone=None):
    """The Linux worker's command line for the pinned ``chrome`` (#34); test origins only from a test constructor."""
    command = [sys.executable, '-P', '-m', 'personal_agent.browser_worker_chromium', '--profile', str(profile_id),
               '--chromium', str(chrome)]
    return command + _worker_options(allowed_origins, locale, timezone)


def webkit_worker_command(profile_id, allowed_origins=(), *, locale=None, timezone=None):
    """The macOS worker's command line. ``-P`` keeps its working directory off the import path."""
    command = [sys.executable, '-P', '-m', 'personal_agent.browser_worker', '--profile', str(profile_id)]
    return command + _worker_options(allowed_origins, locale, timezone)


def engine_name(platform=None):
    platform = sys.platform if platform is None else platform
    return 'linux-chromium' if platform.startswith('linux') else 'macos-webkit'


def unavailable_text(reason, platform=None):
    platform = sys.platform if platform is None else platform
    if reason == 'dependency':
        return LINUX_DEPENDENCY_TEXT if platform.startswith('linux') else DEPENDENCY_TEXT
    return {'display': DISPLAY_TEXT, 'sandbox': SANDBOX_TEXT, 'download': DOWNLOAD_TEXT,
            'libraries': LIBRARIES_TEXT, 'preparing': PREPARING_TEXT}.get(reason, PLATFORM_TEXT)


class WorkerError(RuntimeError):
    """A worker op failed; ``code`` is the worker's Still code, never library or page text."""

    def __init__(self, code, detail=None):
        super().__init__(code)
        self.code = code
        #: #34: why a worker could not start (its ``unavailable`` event's ``error``), an Still code.
        self.detail = detail


def _presentation_strings(data, keys):
    """Keep a worker's named presentation fields as strings or None."""
    if not isinstance(data, dict):
        return None
    return {key: data[key] if isinstance(data.get(key), str) else None for key in keys}


CHECK_NETWORK_RELEASE_SECONDS = 3


class WebKitWorkerDriver:
    """The real ``PageDriver``: the embedded WebKit worker process (``browser_worker``).

    The worker owns its own main thread and Cocoa run loop; this object owns
    the subprocess and speaks its JSON-lines protocol.  Every request carries
    a timeout the worker enforces, and this side waits that long plus a grace
    period before it kills an unresponsive worker.  A worker that exited or
    was killed is restarted on the next call, with the jar's cookies imported
    again (``seed``); the page it had open is gone, so the next target
    lookup fails typed rather than acting on a different page.

    Clicks and typing carry the descriptor (tag, type, autocomplete) of the
    element the last snapshot listed at that index, so the worker refuses to
    press a different element than the one the payment guard classified.
    Nothing here returns HTML, and cookie rows go only to the jar.  The
    worker's stderr is discarded so no library trace can carry page or
    session text into a log.
    """

    # Transport defaults before instance setup. Live drivers use their own stdin locks.
    _stdin_lock = threading.Lock()
    _network_cap_check = None

    def __init__(self, profile_id='default', *, seed=None, command=None, start_seconds=WORKER_START_SECONDS,
                 grace_seconds=WORKER_GRACE_SECONDS, cwd=None, allowed_origins_for_tests=(), intranet=None,
                 before_start=None, locale=None, timezone=None):
        self.profile_id = str(profile_id)
        #: #209: ``() -> {host:port}``, sent with every command so a change applies from the next one.
        self._intranet = intranet or frozenset
        #: #34: ``() -> bool``, whether the engine binary may start now; asked before every start.
        self._before_start = before_start
        self._seed = seed
        self._loaded_cookie_sites = None  # Unknown until this worker acknowledges the import.
        self._command = (list(command) if command else
                         webkit_worker_command(self.profile_id, allowed_origins_for_tests,
                                               locale=locale, timezone=timezone))
        # A fixed working directory (the profile's private folder) and a minimal environment.
        self._cwd = str(cwd) if cwd else os.path.expanduser('~')
        self.start_seconds, self.grace_seconds = start_seconds, grace_seconds
        self._lock = threading.RLock()
        self._stdin_lock = threading.Lock()
        self._network_cap_approvable = self._network_cap_redirects_held = self._network_cap_exempt = None
        self._proc = None
        self._queue = None
        self._ids = itertools.count(1)
        self._visible = False
        self._expect = {}
        self.presentation = self.presentation_observed = None
        #: #11 review: the page a load_more captured under its navigation hold, for the next snapshot.
        self._held_page = None
        self.starts = 0
        with self._lock:
            self._start()

    # -- process ---------------------------------------------------------------
    def _start(self):
        self.presentation = self.presentation_observed = None
        self._loaded_cookie_sites = None
        # #34: checked before every start, a restart after a crash included (the pinned Chromium's digest).
        if self._before_start is not None and not self._before_start():
            raise WorkerError('worker_unavailable', 'chromium_changed')
        self.starts += 1
        proc = subprocess.Popen(self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding='utf-8', bufsize=1, close_fds=True, cwd=self._cwd,
                                env=worker_environment())
        messages = queue.Queue()
        observation_lock = threading.Lock()
        observations = {'alive': True, 'drained': False, 'steps': {}, 'active': set()}
        self._observation_lock, self._observations = observation_lock, observations

        def read():
            drained = False
            try:
                for line in proc.stdout:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(message, dict):
                        continue
                    if message.get('event') == 'step':
                        ident, posted = message.get('id'), message.get('posted')
                        with observation_lock:
                            if isinstance(ident, int) and ident in observations['active'] and isinstance(posted, bool):
                                observations['steps'][ident] = observations['steps'].get(ident, False) or posted
                        continue
                    if message.get('event') == 'hidden':
                        self._visible = False
                        continue
                    if message.get('event') == 'network_cap_check':
                        self._answer_network_cap(proc, message)
                        continue
                    if message.get('event') == 'network_cap_held':
                        with observation_lock:
                            observations['network_hold'] = message
                        continue
                    if message.get('event') == 'network_cap_cleared':
                        with observation_lock:
                            if (observations.get('network_hold') or {}).get('nonce') == message.get('nonce'):
                                observations.pop('network_hold', None)
                        continue
                    if message.get('event') == 'network_cap_refused':
                        with observation_lock:
                            observations['network_refusal'] = message.get('text') or FAILED_TEXT
                        continue
                    if message.get('event') == 'delegate_error':
                        # #1579: the worker survived a failing WebKit callback; say what became of its navigation.
                        outcome = {True: 'it had already been answered', False: 'that navigation was refused'}.get(
                            message.get('answered'), 'refused unless already answered')
                        LOG.warning('browser worker %s failed (%s); %s', str(message.get('where'))[:40],
                                    str(message.get('error'))[:60], outcome)
                        continue
                    messages.put(message)
                drained = True
            except (OSError, ValueError):
                pass
            finally:
                with observation_lock:
                    observations['alive'] = False
                    observations['drained'] = drained
            messages.put(None)
        self._reader = threading.Thread(target=read, name='agentos-browser-worker-pipe', daemon=True)
        self._reader.start()
        self._proc, self._queue, self._visible, self._expect = proc, messages, False, {}
        deadline = time.monotonic() + self.start_seconds
        while True:
            try:
                message = messages.get(timeout=max(0.01, deadline - time.monotonic()))
            except queue.Empty:
                message = None
            if message is None or message.get('event') == 'unavailable':
                self._kill()
                raise WorkerError('worker_unavailable', (message or {}).get('error'))
            if message.get('event') == 'ready':
                presentation = message.get('presentation')
                self.presentation = _presentation_strings(presentation, ('locale', 'timezone'))
                if self.presentation is not None:
                    unsupported = presentation.get('unsupported')
                    self.presentation['unsupported'] = ([key for key in unsupported if isinstance(key, str)]
                                                        if isinstance(unsupported, list) else [])
                break
        try:
            seed = self._seed() if self._seed is not None else ()
            rows = list(seed) if seed is not None else None
        except Exception:
            rows = None
        if rows is None:
            return
        if rows and self._send('cookies_import', ACTION_TIMEOUT_SECONDS, cookies=rows).get('imported') != len(rows):
            return
        # A timeout may leave an import running in the worker. Keep the initial
        # unknown state until the worker confirms the full import (or no rows were needed).
        self._loaded_cookie_sites = {registrable_domain(str(row.get('domain') or '').lstrip('.')) for row in rows}

    def _kill(self):
        proc, self._proc = self._proc, None
        self._held_page = None   # a page of the worker that is gone
        self._visible = False
        if proc is None:
            return False
        reader_alive = False
        try:
            with self._observation_lock:
                reader_alive = self._observations['alive']
                proc.kill()
            proc.wait(WORKER_QUIT_SECONDS)
        except Exception:
            pass
        # #791: consume every flushed observation before using a killed worker's last state.
        reader = getattr(self, '_reader', None)
        if reader is not None:
            reader.join(WORKER_QUIT_SECONDS)
        for stream in (proc.stdin, proc.stdout):
            try:
                stream.close()
            except Exception:
                pass

        return reader_alive

    def alive(self):
        return self._proc is not None and self._proc.poll() is None

    def _write_command(self, proc, command):
        with self._stdin_lock:
            proc.stdin.write(json.dumps(command, ensure_ascii=False) + '\n')
            proc.stdin.flush()

    def _answer_network_cap(self, proc, message):
        # The worker can pause a request between tool calls. Answer on the pipe
        # reader without acquiring the driver lock held by an active command.
        check = message.get('check')
        if type(check) is not int:
            return
        verdict = {'op': 'network_cap_decision', 'check': check, 'allowed': False, 'refusal': FAILED_TEXT}
        try:
            origin = message.get('origin')
            if site_origin(origin) != origin or not origin:
                raise ValueError('invalid origin')
            refusal = self._network_cap_check(origin)
            if refusal is None and message.get('webkit_script') is True:
                redirect_policy = getattr(self, '_network_cap_redirects_held', None)
                verdict['manual'] = not callable(redirect_policy) or redirect_policy()
            approvable = getattr(self, '_network_cap_approvable', None)
            if refusal and message.get('exact') and callable(approvable) and approvable(refusal):
                verdict['hold'] = True
            verdict.update(allowed=refusal is None, refusal=refusal)
        except Exception:
            pass
        self._write_command(proc, verdict)

    def _send(self, op, timeout, stop=None, **arguments):
        ident = next(self._ids)
        observation_lock, observations = self._observation_lock, self._observations
        with observation_lock:
            observations['active'].add(ident)
        try:
            return self._send_ident(op, timeout, ident, stop, **arguments)
        finally:
            with observation_lock:
                observations['active'].discard(ident)
                observations['steps'].pop(ident, None)

    def _send_ident(self, op, timeout, ident, stop, **arguments):
        proc, messages = self._proc, self._queue
        observation_lock, observations = self._observation_lock, self._observations
        timeout = max(1.0, float(timeout))
        try:
            intranet = sorted(getattr(self, '_intranet', frozenset)())
            policy = getattr(self, '_provider_sign_in_policy', dict)()
            redirects_held = exempt = None
            if self._network_cap_check is not None:
                try:
                    exempt = callable(self._network_cap_exempt) and self._network_cap_exempt()
                    redirects_held = not callable(self._network_cap_redirects_held) or self._network_cap_redirects_held()
                except Exception:
                    exempt, redirects_held = False, True
            self._write_command(proc, {'id': ident, 'op': op, 'timeout': timeout, 'intranet': intranet,
                                       'provider_sign_in_policy': policy, **arguments,
                                       'check_network_caps': self._network_cap_check is not None,
                                       'network_cap_exempt': exempt, 'network_redirects_held': redirects_held})
        except (OSError, ValueError, AttributeError):
            self._kill()
            raise WorkerError('worker_exited') from None
        deadline = time.monotonic() + timeout + self.grace_seconds
        stop_sent = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # Unresponsive: kill it; the next call starts a fresh worker.
                reader_alive = self._kill()
                error = TimeoutError('browser timeout')
                with observation_lock:
                    if reader_alive and observations['drained'] and ident in observations['steps']:
                        error.posted = observations['steps'][ident]
                raise error
            if stop is not None and not stop_sent and stop():
                # #244: the owner stopped the Work; the worker ends this request at its next probe
                # and answers it as usual.  The stop's own answer is ignored below (another id).
                stop_sent = True
                try:
                    self._write_command(proc, {'id': next(self._ids), 'op': op + '_stop', 'target': ident,
                                               'timeout': 1.0})
                except (OSError, ValueError, AttributeError):
                    pass   # the wait below still ends at the request's own deadline
            try:
                message = messages.get(timeout=min(remaining, STOP_POLL_SECONDS) if stop is not None and not stop_sent
                                       else remaining)
            except queue.Empty:
                continue
            if message is None:
                self._kill()
                raise WorkerError('worker_exited')
            if message.get('id') != ident:
                continue
            if message.get('ok'):
                return message
            code = str(message.get('error') or 'worker_error')
            if code == 'timeout':
                timeout = TimeoutError('browser timeout')
                timeout.work_popup_origin = message.get('work_popup_origin')
                # #1496: whether a click or typing step that timed out started a non-GET form submission.
                if isinstance(message.get('posted'), bool):
                    timeout.posted = message['posted']
                raise timeout
            if message.get('pressed') is True or code in ('press_no_click', PRESS_UNCONFIRMED_CODE):
                # #103: the press reached the page with no click on the target.
                navigated = message.get('navigated') is True
                exc = ToolError(press_text(navigated=navigated), PRESS_UNCONFIRMED_CODE)
                exc.effect = 'unknown'
                exc.cover = message.get('cover') if isinstance(message.get('cover'), dict) else None
                exc.focused, exc.navigated = None, navigated
                if isinstance(message.get('posted'), bool):
                    exc.posted = message['posted']   # completed by ``_observed`` (#1496)
                raise exc
            if code in TARGET_ERRORS:
                exc = ToolError(target_text(code), 'target_unavailable')
                # #1395: the session renames the cover in the model's element numbers.
                exc.cover = message.get('cover') if code == 'target_obscured' else None
                # #12: the field the page moved the focus to, named by the session the same way.
                exc.focused = message.get('focused') if code == 'focus_moved' else None
                raise exc
            refused = NAVIGATION_REFUSALS.get(code)
            if refused is not None:
                exc = ToolError(refused, code)
                if isinstance(message.get('posted'), bool):
                    exc.posted = message['posted']   # #610/#615: a step's refused navigation, completed by ``_observed``
                raise exc
            if code == 'host_not_found':
                raise ToolError(HOST_NOT_FOUND_TEXT, 'host_not_found')
            if code == 'host_unreachable':
                raise ToolError(HOST_UNREACHABLE_TEXT, 'host_unreachable')
            if code == 'tls_failed':
                raise ToolError(TLS_FAILED_TEXT, 'tls_failed')
            if code == 'submit_refused':
                # #700: a form post the guard refused with no page form to hold (a
                # resubmitted POST, or the page did not answer which form it was).
                raise ToolError(SUBMIT_REFUSED_TEXT, 'submit_refused')
            if code == 'approval_required':
                # The worker cancelled a payment-form submit no approval let through (#698).
                refusal = ToolError(APPROVAL_TEXT, 'approval_required', requires='browser-step-approval')
                refusal.cancelled_form = message.get('form') if isinstance(message.get('form'), dict) else None
                raise refusal
            raise WorkerError(code)

    def _request(self, op, timeout, stop=None, **arguments):
        with self._lock:
            if not self.alive():
                self._kill()
                self._start()   # restart after a crash, with the jar's cookies
            return self._send(op, timeout, stop=stop, **arguments)

    # -- PageDriver ------------------------------------------------------------
    #: #572: ``goto``/``show`` take the site's ``layout``; a driver without this attribute is sent none.
    takes_layout = True

    def set_provider_sign_in_policy(self, policy):
        """Work-only policy data, refreshed with each command; owner windows keep the empty default."""
        self._provider_sign_in_policy = policy

    def goto(self, url, timeout, layout=None):
        self.presentation_observed = None
        reply = self._request('navigate', timeout, url=url, **({'layout': layout} if layout else {}))
        self.presentation_observed = _presentation_strings(reply.get('presentation_observed'),
                                                           ('navigator_language', 'intl_locale', 'intl_timezone'))

    def settle(self, seconds, timeout):
        """Wait, bounded by ``seconds``, until a client-rendered page's content stops changing (#709)."""
        self._request('settle', timeout, seconds=seconds)

    def load_more(self, rounds, seconds, timeout, stop=None):
        """Scroll to the page's end up to ``rounds`` times within ``seconds`` (#11); the worker's answer.

        The worker captured the page state before it stopped holding navigation; the
        next ``snapshot`` returns that page rather than reading again, so the read
        returns the page it scrolled (#11 review).  ``stop``: a zero-argument callable
        polled while the worker scrolls; once it answers true the worker is asked to end
        the request at its next probe (#244).
        """
        with self._lock:
            message = self._request('load_more', timeout, stop=stop, rounds=rounds, seconds=seconds)
            if isinstance(message.get('page'), dict):
                self._held_page = self._profile_view(message['page'])
        return {key: message.get(key) for key in ('rounds', 'stopped', 'added', 'text', 'navigation_refused', 'capped')}

    def _profile_view(self, page):
        # Bind this to the landed page and the worker that captured it. A
        # document can remain personalized even after its cookies are cleared.
        site = registrable_domain(landed_host(page.get('url')))
        sites = self._loaded_cookie_sites
        signed_in = not site or sites is None or site in sites
        if not signed_in:
            # A redirect or an unrecorded provider can create cookies in this
            # worker after startup. Inspect the same worker, without restarting
            # it or retaining or exposing the exported cookie values.
            try:
                current = self._send('cookies_export', ACTION_TIMEOUT_SECONDS).get('sites')
            except Exception:  # unknown: labelled signed in, never anonymous
                current = None
            signed_in = not isinstance(current, dict) or any(
                rows and registrable_domain(host) == site for host, rows in current.items()
            )
        return {**page, '_profile_signed_in': signed_in}

    def snapshot(self):
        with self._lock:
            held, self._held_page = self._held_page, None
            page = held if held is not None else self._profile_view(
                self._request('snapshot', ACTION_TIMEOUT_SECONDS).get('page') or {})
        elements = [element for element in page.get('elements') or [] if isinstance(element, dict)]
        guarded_forms = payment_forms(elements)
        # The full descriptor the payment guard classified: the worker refuses
        # to press or type into an element that no longer matches it.
        self._expect = {element['index']: {'tag': str(element.get('tag') or ''), 'type': str(element.get('type') or ''),
                                           'autocomplete': str(element.get('autocomplete') or ''),
                                           'name': str(element.get('name') or ''),
                                           # #758: the name of the control its label forwards to
                                           'own_text': str(element.get('own_text') or ''),
                                           'label_name': str(element.get('label_name') or ''),
                                           'ancestor_text': str(element.get('ancestor_text') or ''),
                                           'in_form': element.get('form') is not None,
                                           'payment_form': (element.get('form') is not None and element.get('form') in guarded_forms)
                                           or forwards_to_payment_form(element, guarded_forms),
                                           # #899 review P2-2: a link rewritten or given a handler after
                                           # the snapshot no longer matches and is not pressed.
                                           'nav_link': bool(element.get('nav_link')),
                                           # #905 review: a link rewritten to another address is refused too.
                                           'href': str(element.get('href') or ''),
                                           'pressable': bool(element.get('pressable', True))}
                        for element in elements if isinstance(element.get('index'), int) and not isinstance(element.get('index'), bool)}
        return page

    def _target(self, index):
        expect = self._expect.get(index)
        if expect is None:
            raise ToolError(TARGET_TEXT, 'target_unavailable')   # never an element nobody classified
        return {'index': index, 'expect': expect, 'tokens': sorted(PAYMENT_AUTOCOMPLETE)}

    def click(self, index, timeout, approved=False, confirm_ok=False, *, payment_submit_scope=None):
        """``approved``: the session consumed an owner approval for this step.

        Only then does the worker let a submit of the target's payment form
        through, during the step and briefly after it (#700); otherwise a
        cancelled one answers ``approval_required`` with its form record.
        Returns ``{'navigated': bool}``: whether the click started a main-frame
        navigation (a same-view new-window load included) that the worker
        waited for (#736).  No URL crosses here; the next snapshot is mediated.
        """
        # #937 review: a page's confirmation counts as approved only when the approval was for
        # this press; ``confirm_ok`` is False on a page that shows a payment field.
        message = self._request('click', timeout, approved=approved is True, dialog_approved=approved is True,
                                confirm_ok=confirm_ok is True,
                                payment_submit_scope=payment_submit_scope, **self._target(index))
        return {'navigated': bool(message.get('navigated')), 'dialogs': step_dialogs(message),
                **({'app_link': True} if message.get('app_link') is True else {}), **step_posted(message)}

    def type(self, index, text, timeout, approved=False, confirm_ok=False, *, payment_submit_scope=None):
        # #937 review: an approval to type into a field never confirms a payment question.
        message = self._request('type', timeout, text=text, approved=approved is True, dialog_approved=False,
                                confirm_ok=confirm_ok is True,
                                payment_submit_scope=payment_submit_scope, **self._target(index))
        return {'dialogs': step_dialogs(message),
                **({'app_link': True} if message.get('app_link') is True else {}), **step_posted(message)}

    def set_network_cap_check(self, check):
        self._network_cap_check = check

    def set_network_cap_approval(self, approvable, redirects_held, exempt):
        self._network_cap_approvable = approvable
        self._network_cap_redirects_held = redirects_held
        self._network_cap_exempt = exempt

    def network_hold(self):
        lock = getattr(self, '_observation_lock', None)
        if lock is None:
            return None
        with lock:
            return self._observations.get('network_hold') if self._observations['alive'] else None

    def release_network_hold(self, nonce, *, approved, timeout=CHECK_NETWORK_RELEASE_SECONDS):
        with self._lock:
            if not self.alive() or (self.network_hold() or {}).get('nonce') != nonce:
                return False
            # A restart cannot reconstruct or replay the paused request.
            reply = self._send('network_cap_release', min(timeout, CHECK_NETWORK_RELEASE_SECONDS),
                               nonce=nonce, approved=approved)
            return reply.get('released') is True

    def take_network_refusal(self):
        lock = getattr(self, '_observation_lock', None)
        if lock is None:
            return None
        with lock:
            return self._observations.pop('network_refusal', None)

    def set_self_set_writes(self, enabled):
        if getattr(self,'_self_set_writes',False)==enabled:return
        self._request('self_set_writes',10,enabled=enabled)
        self._self_set_writes=enabled

    def release_submit(self, record, timeout):
        """Release the cancelled payment-form submit ``record`` names, which the owner approved (#700).

        ``record`` is the ``cancelled_form``/``cancelled_submit`` the worker
        reported (form position, method, action, page, state digest); the
        worker releases only that held submit, and only when the same form
        would still send the same state.  Answers like ``click``.
        """
        record = record if isinstance(record, dict) else {}
        form = {key: record.get(key) for key in ('dom', 'method', 'action', 'page', 'state')}
        message = self._request('release_submit', timeout, form=form)
        # #899 review P2: reported like a click; a released submit spent an approval, so it stays an effect anyway.
        return {'navigated': bool(message.get('navigated')), **step_posted(message)}

    # -- the owner's login window ---------------------------------------------------
    def show(self, url, timeout, layout=None):
        """Show the window at ``url``; returns the URL its first navigation landed on (after redirects, #749)."""
        # Visible before the request: a ``hidden`` event that arrives while the
        # request is pending (the owner closed the window at once) must win.
        self._visible = True
        try:
            message = self._request('show', timeout, url=url, **({'layout': layout} if layout else {}))
        except Exception:
            self._visible = False
            raise
        return message.get('url') if isinstance(message, dict) else None

    def navigations(self):
        """How many main-frame navigations this window committed or failed so far (#765): a count only,
        never a URL.  Nothing is read from or typed into the page."""
        count = self._request('state', ACTION_TIMEOUT_SECONDS).get('navigations')
        return count if isinstance(count, int) and not isinstance(count, bool) else None

    def authorizations(self):
        """#636: ``(count, hosts)`` of the navigations this worker allowed that carried an OAuth 2.0
        authorization request: how many, and the hosts of the latest ones.  Never a query value."""
        answer = self._request('state', ACTION_TIMEOUT_SECONDS)
        count, hosts = answer.get('authorization_count'), answer.get('authorizations')
        if not isinstance(count, int) or isinstance(count, bool) or not isinstance(hosts, list):
            return None
        return count, tuple(str(host) for host in hosts if isinstance(host, str))

    def hide(self):
        self._request('hide', ACTION_TIMEOUT_SECONDS)
        self._visible = False

    def is_open(self):
        return self.alive() and self._visible

    # -- the phone's view of the login window (#939) -----------------------------------
    # Only on the worker that shows the window: a worker that exited is never
    # restarted for these (a restart would show nothing the owner signed in to).

    def _request_shown(self, op, **arguments):
        with self._lock:
            if not self.alive() or not self._visible:
                raise WorkerError('not_shown')
            return self._send(op, ACTION_TIMEOUT_SECONDS, **arguments)

    def frame(self):
        """``{'jpeg': base64, 'width': points, 'height': points, 'dialog': {'kind', 'text'} or None, 'focus': kind
        or None, 'fields': [...], 'links': [...]}`` of the frontmost login view; never kept here.  ``dialog`` is a
        page dialog waiting for an answer; ``focus`` is what kind of element has focus (``text``, ``password`` or
        ``frame``, #293); ``fields`` where the visible editable fields are and of which kind, and ``links`` the
        links of QR codes the window shows (#596)."""
        message = self._request_shown('frame')
        dialog = message.get('dialog') if isinstance(message.get('dialog'), dict) else None
        focus = message.get('focus')
        return {'layout': message.get('layout'), 'view_id': message.get('view_id'), 'jpeg': str(message.get('jpeg') or ''), 'width': message.get('width'), 'height': message.get('height'),
                'dialog': {'kind': str(dialog.get('kind') or ''), 'text': str(dialog.get('text') or '')} if dialog else None,
                'focus': focus if focus in REMOTE_FOCUS_KINDS else None,
                'fields': remote_fields(message.get('fields')), 'links': qr_links(message.get('links'))}

    def remote_input(self, kind, **fields):
        """One phone input into the login window: ``tap`` (x, y), ``text`` (text), ``key`` (key), ``nav``
        (action) or ``dialog`` (answer)."""
        if kind not in REMOTE_INPUT_KINDS:
            raise WorkerError('bad_input')
        self._request_shown('remote_' + kind, **fields)

    def remote_begin(self):
        """A phone session starts: the worker holds page dialogs for the phone's answer (#939)."""
        self._request_shown('remote_begin')

    def remote_bind(self):
        """The authenticated phone bound to this login window."""
        self._request_shown('remote_bind')

    def remote_end(self):
        """The phone session ended: a held dialog is cancelled; dialogs go back to the Mac alone."""
        with self._lock:
            if self.alive():
                self._send('remote_end', ACTION_TIMEOUT_SECONDS)

    # -- session material: to and from the encrypted jar only ------------------------
    def cookies_export(self):
        """``({site: [cookie rows]}, [hosts opened])``: for ``CookieJar.save_export`` only."""
        message = self._request('cookies_export', ACTION_TIMEOUT_SECONDS)
        sites = message.get('sites') if isinstance(message.get('sites'), dict) else {}
        return sites, [host for host in message.get('hosts') or [] if isinstance(host, str)]

    def cookies_delete(self, site):
        return self._request('cookies_delete', ACTION_TIMEOUT_SECONDS, site=site).get('deleted', 0)

    def cookies_clear(self):
        self._request('cookies_clear', ACTION_TIMEOUT_SECONDS)

    def discard(self):
        """Stop the worker without exporting anything; the next call starts a fresh one from the jar."""
        with self._lock:
            self._kill()

    def close(self):
        with self._lock:
            if self.alive():
                try:
                    self._send('quit', WORKER_QUIT_SECONDS)
                    self._proc.wait(WORKER_QUIT_SECONDS)
                except Exception:
                    pass
            self._kill()


# --- the profile the execution environment owns --------------------------------

class BrowserProfile:
    """The one browser profile: who may hold it now, its encrypted sessions and the login window.

    One Work session or the owner's login window holds the profile at a time
    (one non-blocking lock), so two workers never race to save the jar.
    ``launcher`` is injectable (``(profile_dir, headless) -> PageDriver``);
    the default starts the embedded WebKit worker with the jar's cookies.
    When a driver closes, its cookies are exported into the jar first.
    ``profile_dir`` (under ``store.private``) holds only the encrypted jar.
    """

    def __init__(self, profile_dir, *, launcher=None, headless=True, available=None, clock=time.time, jar=None,
                 tools_dir=None, wait_clock=time.monotonic):
        self.profile_dir = Path(profile_dir)
        #: #34: where the Linux worker's pinned Chromium is kept (the store's ``tools``, beside Node and cloudflared).
        self.tools_dir = Path(tools_dir) if tools_dir is not None else self.profile_dir.parent.parent / 'tools'
        #: #34: why the last start failed on this computer (``sandbox`` / ``download``), until a start succeeds.
        self._start_blocked = None
        #: #34: the one background preparation (first Chromium download) and its lock.
        self._preparing, self._prepare_lock = None, threading.RLock()
        self.jar = jar if jar is not None else CookieJar(self.profile_dir / JAR_NAME,
                                                         platform_key(store_account(self.profile_dir)), clock)
        self.launcher = launcher or self._launch_engine
        self.headless = headless
        self._available = available if available is not None else (
            (lambda: engine_unavailable_reason() is None) if launcher is None else (lambda: True))
        self.clock = clock
        self.wait_clock = wait_clock
        self._lock = threading.Lock()
        self._jar_lock = threading.RLock()
        self._layout_lock = threading.Lock()
        self._work_layouts = {}
        self._work_presentations = {}
        self._holder = None
        self._live = None
        self._suppressed = set()
        self._login_thread = None
        # Login windows this process opened: id -> stop flag, closed event,
        # close reason and whether the final save succeeded (#709).
        self._login_windows = {}
        # What the running worker was given from the jar (#680 review P2-3):
        # sites imported, or why the import failed (then nothing is saved).
        self._imported = set()
        self._import_error = None
        self.save_error = None
        # #680 review (Codex P1): after a delete/clear the running worker could
        # not perform, nothing that worker instance holds is ever saved.
        self._unsavable = None
        #: #990: the export last written to the jar by this holder; an identical export is not re-written.
        self._save_mark = None
        # Settings reads the jar through this cache so a locked Keychain never
        # blocks a poll (#680 review P2-7).
        self._view = None
        self._view_refreshing = False
        self._allowed_origins = ()
        #: #209: ``() -> {host:port}`` of the owner's declared intranet destinations; None for none.
        self.intranet = None

    def intranet_keys(self):
        """#209: the declared intranet ``host:port`` keys now; an unreadable list declares nothing."""
        try:
            keys = self.intranet() if callable(self.intranet) else ()
            return frozenset(str(key) for key in keys)
        except Exception:
            return frozenset()

    def desktop_sites(self):
        """No site-wide choices remain; legacy layouts.json is ignored."""
        return []

    def layout_for(self, host=None, *, work_id=None):
        with self._layout_lock:
            return self._work_layouts.get(work_id, 'mobile') if work_id else 'mobile'

    def set_layout(self, host, layout, *, work_id=None):
        """Keep a layout for the Work, never for a site or a later request."""
        if layout not in LAYOUTS:
            raise ValueError(layout)
        if work_id:
            with self._layout_lock:
                self._work_layouts.pop(work_id, None)
                self._work_layouts[work_id] = layout
                while len(self._work_layouts) > WORK_BROWSER_SETTINGS_LIMIT:
                    del self._work_layouts[next(iter(self._work_layouts))]

    def presentation_for(self, work_id):
        """The Work's fixed browser presentation, if it has one."""
        with self._layout_lock:
            stored = self._work_presentations.get(work_id) if work_id else None
            return dict(stored) if stored is not None else None

    def fix_presentation(self, work_id, requested):
        """Fix the presentation once. Omitted fields on later opens keep their fixed values."""
        if not work_id:
            return dict(requested)
        with self._layout_lock:
            stored = self._work_presentations.pop(work_id, None)
            if stored is None:
                stored = dict(requested)
            self._work_presentations[work_id] = stored
            while len(self._work_presentations) > WORK_BROWSER_SETTINGS_LIMIT:
                del self._work_presentations[next(iter(self._work_presentations))]
            _check_presentation(stored, requested)
            return dict(stored)

    def forget_work(self, work_id):
        with self._layout_lock:
            self._work_layouts.pop(work_id, None)
            self._work_presentations.pop(work_id, None)

    def allow_origins_for_tests(self, *origins):
        """Test-only: exact ``host:port`` fixture origins the worker may load.  Never set by config."""
        self._allowed_origins = tuple(origins)

    def _seed(self):
        """The jar's rows for a (re)starting worker; records what was imported or why it failed."""
        try:
            sites, rows = self.jar.import_rows()
        except JarError as exc:
            self._import_error = str(exc)
            return None
        if self._suppressed:
            sites = set(sites) - self._suppressed
            rows = [row for row in rows
                    if registrable_domain(str(row.get('domain') or '').lstrip('.')) not in self._suppressed]
        self._imported |= sites
        return rows

    def _launch_engine(self, profile_dir, headless, presentation=None):
        """The worker for this computer: macOS WebKit, or the pinned Chromium on a Linux desktop (#34)."""
        command = None
        if sys.platform.startswith('linux'):
            from . import chromium_runtime
            chrome = self._prepared_chromium()
            if chromium_runtime.missing_libraries(chrome):
                # Codex review on #640: a desktop without some of Chromium's libraries gets the one command.
                self._block('libraries', chrome)
                raise ToolError(LIBRARIES_TEXT + '\n\n' + chromium_runtime.libraries_setup(), UNAVAILABLE_CODE)
            command = chromium_worker_command(self.profile_dir.name, chrome, self._allowed_origins,
                                              **(presentation or {}))
        before_start = None
        if command is not None:
            from . import chromium_runtime
            before_start = lambda: chromium_runtime.installed(self.tools_dir) == chrome
        try:
            driver = WebKitWorkerDriver(self.profile_dir.name, seed=self._seed, cwd=self.profile_dir,
                                        allowed_origins_for_tests=self._allowed_origins, intranet=self.intranet_keys,
                                        command=command, before_start=before_start, **(presentation or {}))
        except WorkerError as exc:
            if exc.detail == 'sandbox_unavailable':
                self._block('sandbox', chrome)
                raise ToolError(sandbox_text(chrome), UNAVAILABLE_CODE) from None
            raise
        with self._prepare_lock:
            self._start_blocked = None
        return driver

    def _prepared_chromium(self):
        """The checked Chromium, or a typed refusal while it is prepared in the background (#34).

        Codex review on #640: the first download (about 200 MB) never runs inside the Work that asked
        for the browser, whose deadline and Stop it would outlast.  It runs once, in its own thread;
        that Work ends at once with ``PREPARING_TEXT`` and a later use starts the browser.
        """
        from . import chromium_runtime
        try:
            found = chromium_runtime.installed(self.tools_dir)
        except OSError:
            found = None   # an unreadable build is prepared again (and a failure there is the typed refusal)
        if found:
            return found
        with self._prepare_lock:
            if self._still_blocked() == 'download':
                raise ToolError(DOWNLOAD_TEXT, UNAVAILABLE_CODE)
            if self._preparing is None or not self._preparing.is_alive():
                def prepare():
                    try:
                        chromium_runtime.ensure(self.tools_dir)
                    except (OSError, RuntimeError):
                        self._block('download')
                        return
                    with self._prepare_lock:
                        if self._start_blocked == 'preparing':
                            self._start_blocked = None
                self._preparing = threading.Thread(target=prepare, name='agentos-chromium-prepare', daemon=True)
                self._start_blocked = 'preparing'
                self._preparing.start()
        # The download may already have failed; say that rather than "preparing" (Codex review on #640).
        self._preparing.join(0.05)
        if self._still_blocked() == 'download':
            raise ToolError(DOWNLOAD_TEXT, UNAVAILABLE_CODE)
        raise ToolError(PREPARING_TEXT, UNAVAILABLE_CODE)

    def remove_legacy_profile(self):
        """Delete the pre-#680 Playwright Chromium profile (plaintext cookies) from ``profile_dir``.

        Everything in that folder except the encrypted jar is the old profile.
        Returns True when something was removed.
        """
        removed = False
        try:
            entries = list(self.profile_dir.iterdir()) if self.profile_dir.is_dir() else []
        except OSError:
            return False
        for entry in entries:
            if entry.name in (JAR_NAME, LAYOUTS_NAME) or entry.name.startswith(JAR_NAME + '.tmp-'):
                continue
            try:
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
                removed = True
            except OSError:
                continue
        return removed

    def available(self):
        try:
            return bool(self._available())
        except Exception:
            return False

    def unavailable_reason(self):
        """None, or ``platform`` / ``dependency`` (the typed refusal ``browser_unavailable_platform``)."""
        if not self.available():
            return engine_unavailable_reason() or 'platform'
        return self._still_blocked()

    def _still_blocked(self):
        """The last start failure while it may still hold (#34, Codex review on #640): a refused sandbox until
        its profile names this Chromium, a failed download for ``START_RETRY_SECONDS``.  Afterwards the
        browser shows as available again, so Settings offers the sign-in window that retries the start."""
        # One lock for every read, expiry and write of the remembered failure (Codex review on #640), so a
        # reader never clears a failure a Work or the preparing thread has just recorded.
        with self._prepare_lock:
            if not self._start_blocked:
                return None
            if self._start_blocked == 'preparing':
                # Until the background download ends; it then clears this, or leaves ``download``.
                return self._start_blocked if self._preparing is not None and self._preparing.is_alive() else None
            from . import chromium_runtime
            if (self._start_blocked == 'sandbox' and chromium_runtime.apparmor_installed(self._chrome_path())) or \
                    time.monotonic() - getattr(self, '_blocked_at', 0.0) > START_RETRY_SECONDS:
                # A library check is cheap to repeat at the next start; the profile is retried after the wait too.
                self._start_blocked = None
            return self._start_blocked

    def _block(self, reason, chrome=None):
        """Record why this start failed, under the state lock."""
        with self._prepare_lock:
            self._start_blocked, self._blocked_at = reason, time.monotonic()
            if chrome is not None:
                self._blocked_chrome = chrome

    def unavailable_message(self):
        reason = self.unavailable_reason()
        if reason == 'sandbox':
            return sandbox_text(self._chrome_path())
        if reason == 'libraries':
            from . import chromium_runtime
            return LIBRARIES_TEXT + '\n\n' + chromium_runtime.libraries_setup()
        return unavailable_text(reason) if reason else None

    def _chrome_path(self):
        """The Chromium whose sandbox was refused, else where the pinned one lives (#34)."""
        from . import chromium_runtime
        return getattr(self, '_blocked_chrome', None) or str(chromium_runtime.executable(self.tools_dir) or '')

    def status(self):
        reason = self.unavailable_reason()
        status = {'available': reason is None, 'unavailable_reason': reason, 'engine': engine_name(),
                  'message': self.unavailable_message() if reason else None,
                  'login_window_open': self._holder == 'login', 'in_use': self._holder is not None and self._holder != 'login',
                  'limitation': LIMITATION_TEXT, 'google_note': GOOGLE_NOTE, 'sessions': []}
        if reason == 'sandbox':
            from . import chromium_runtime
            try:
                status['sandbox_command'] = status['setup_command'] = chromium_runtime.apparmor_setup(self._chrome_path())
            except ValueError:
                pass
        elif reason == 'libraries':
            from . import chromium_runtime
            status['setup_command'] = chromium_runtime.libraries_setup()
        if reason is None:
            state, sessions = self._jar_view()
            status['storage'] = {'what': 'site-sign-in-cookies', 'path': str(self.jar.path),
                                 'key': getattr(self.jar.key, 'location', 'macos-keychain'), 'key_service': JAR_SERVICE,
                                 'sent_to_ai': False, 'state': state, 'save_error': self.save_error}
            status['sessions'] = sessions
        return status

    def _jar_view(self):
        """``(state, sessions)`` for Settings without blocking on the Keychain.

        No file or a jar this process already read: answered at once.  Otherwise
        the jar is decrypted on a background thread and Settings shows
        ``checking`` until it finishes; a failure is shown for a minute before
        the next attempt.
        """
        cached = self.jar.cached_sites()
        if cached is not None:
            self._view = None
            return cached
        view = self._view
        if view is not None and view[0] != 'checking' and self.clock() - view[2] < 60:
            return view[0], view[1]
        if not self._view_refreshing:
            self._view_refreshing = True
            self._view = ('checking', [], self.clock())

            def refresh():
                try:
                    state = self.jar.state()
                    self._view = (state, self.jar.sites() if state == 'stored' else [], self.clock())
                except Exception:
                    self._view = ('unreadable', [], self.clock())
                finally:
                    self._view_refreshing = False
            threading.Thread(target=refresh, name='agentos-browser-jar-view', daemon=True).start()
        view = self._view or ('checking', [], self.clock())
        return view[0], view[1]

    # -- holding the profile ---------------------------------------------------
    def occupancy(self):
        """#1572: what holds the profile now: ``login``, ``keepalive``, ``work`` or ``none`` (never a page or site)."""
        holder = self._holder
        return ('none' if holder is None else 'login' if holder == 'login'
                else 'keepalive' if holder == KEEPALIVE_HOLDER else 'work')

    def _acquire(self, holder, *, check=None, wait_seconds=BROWSER_WAIT_SECONDS):
        if check is not None:check()
        if not self._lock.acquire(blocking=False):
            current = self._holder
            # Login windows stay fail-fast. Keep-alive retains its existing bound.
            seconds = (KEEPALIVE_YIELD_SECONDS if current == KEEPALIVE_HOLDER else
                       wait_seconds if current not in (None, 'login', holder)
                       and holder not in ('login', KEEPALIVE_HOLDER) else 0)
            deadline = self.wait_clock() + seconds
            acquired = False
            while True:
                if check is not None:check()
                remaining = deadline-self.wait_clock()
                if remaining <= 0:break
                if self._lock.acquire(timeout=min(.25, remaining)):
                    acquired = True
                    break
            if not acquired:
                current = self._holder
                raise ToolError(BUSY_LOGIN_TEXT if current == 'login'
                                else BUSY_WORK_TEXT if current not in (None, KEEPALIVE_HOLDER) else BUSY_TEXT, 'browser_busy')
        try:
            if check is not None:check()
        except BaseException:
            self._lock.release()
            raise
        self._holder = holder
        self._suppressed = set()
        self._imported = set()
        self._import_error = None
        self._unsavable = None
        self._save_mark = None

    def _release(self):
        self._holder = None
        self._live = None
        try:
            self._lock.release()
        except RuntimeError:
            pass

    def _save(self, driver):
        """Export the driver's cookies into the jar (never elsewhere).  A failure keeps the old jar."""
        if not hasattr(driver, 'cookies_export') or not _alive(driver):
            return False   # a crashed worker has nothing new; never restart one just to export
        with self._jar_lock:
            if self._unsavable is not None and self._unsavable == _generation(driver):
                self.save_error = 'worker_delete_failed'
                return False
            if self._import_error:
                # The jar could not be read when this worker started (e.g. a
                # locked Keychain): saving could replace sessions it never
                # held.  Keep the jar as it is and tell the owner why.
                self.save_error = self._import_error
                return False
            try:
                sites, hosts = driver.cookies_export()
            except Exception:
                return False
            sites = {site: rows for site, rows in sites.items() if site not in self._suppressed}
            # #990: cookies that did not change since this holder's last write are not written again
            # A close right after the landing save writes nothing.
            mark = _export_mark(sites, hosts, self._imported)
            if mark == self._save_mark:
                return True
            try:
                self.jar.save_export(sites, hosts, imported=self._imported)
            except JarError as exc:
                self.save_error = str(exc)
                return False
            except Exception:
                return False
            self._save_mark = mark
            self.save_error = None
        return True


    def driver_factory(self, work_id, *, check=None, wait_seconds=BROWSER_WAIT_SECONDS):
        """A zero-argument factory a ``BrowserSession`` calls on first use, or None when unavailable."""
        if not self.available():
            return None
        def launch():
            self._acquire(work_id, check=check, wait_seconds=wait_seconds)
            try:
                self.profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                presentation = self.fix_presentation(work_id, {'locale': None, 'timezone': None})
                options = {'presentation': presentation} if any(presentation.values()) else {}
                driver = self.launcher(self.profile_dir, self.headless, **options)
            except Exception:
                self._release()
                raise
            self._live = driver
            return _ReleasingDriver(driver, self._save, self._release)
        launch.intranet = self.intranet_keys
        launch.layout_for = lambda host: self.layout_for(host, work_id=work_id)
        launch.set_layout = lambda host, layout: self.set_layout(host, layout, work_id=work_id)
        launch.presentation_for = lambda: self.presentation_for(work_id)
        launch.fix_presentation = lambda requested: self.fix_presentation(work_id, requested)
        return launch

    # -- the owner's sessions (Settings) -------------------------------------------
    def _worker_failed(self, live):
        """A running worker could not drop sessions: never save from it, and stop it.

        The worker is discarded (no export), so the Work's next step starts a
        fresh worker from the jar, which no longer holds the deleted sessions.
        """
        self._unsavable = _generation(live)
        discard = getattr(live, 'discard', None)
        if callable(discard):
            try:
                discard()
            except Exception:
                pass

    def delete_site(self, site):
        """Remove one site's sign-in data from the jar and from a running worker.

        ``deleted`` is True only when both succeeded.  When the running worker
        could not delete it, the jar entry is still removed, that worker is
        stopped without saving, and the reply says so (``running_browser``).
        """
        site = str(site or '').strip().lower()
        if not site:
            raise ValueError(msg('quickstart_service.specify_site_to_delete'))
        with self._jar_lock:
            self._save_mark = None
            live = self._live
            worker = None
            if live is not None and hasattr(live, 'cookies_delete') and _alive(live):
                try:
                    live.cookies_delete(site)
                    worker = 'deleted'
                except Exception:
                    self._suppressed.add(site)
                    self._worker_failed(live)
                    worker = 'failed'
            try:
                removed = self.jar.remove(site)
            except Exception:
                raise ValueError('저장된 로그인 세션을 읽지 못했습니다. "모두 삭제"로 초기화할 수 있습니다.') from None
        if worker == 'failed':
            return {'deleted': False, 'site': site, 'removed_from_jar': bool(removed), 'running_browser': 'failed',
                    'message': WORKER_DELETE_FAILED_TEXT}
        return {'deleted': bool(removed) or worker == 'deleted', 'site': site}

    def delete_all(self):
        """Delete the jar file, its Keychain key and the legacy profile, and clear a running worker.

        Every part is reported: a running worker that could not clear, or a
        Keychain key that could not be removed, makes ``deleted`` False with
        the reason; nothing is acknowledged that did not happen.
        """
        with self._jar_lock:
            self._save_mark = None
            live = self._live
            worker = None
            if live is not None and hasattr(live, 'cookies_clear') and _alive(live):
                try:
                    live.cookies_clear()
                    worker = 'cleared'
                except Exception:
                    self._worker_failed(live)
                    worker = 'failed'
            cleared = self.jar.clear()
            legacy = self.remove_legacy_profile()
            self.save_error = None
        result = {'all': True, 'jar_deleted': cleared['jar_deleted'] or legacy, 'key_deleted': cleared['key_deleted'],
                  'key_error': cleared['key_error'], 'running_browser': worker}
        result['deleted'] = cleared['key_error'] is None and worker != 'failed'
        if cleared['key_error']:
            result['message'] = KEY_DELETE_FAILED_TEXT
        elif worker == 'failed':
            result['message'] = WORKER_DELETE_FAILED_TEXT
        return result

    # -- the owner's login window ------------------------------------------------------
    def refresh_session_http(self, url, *, opener=None):
        """Refresh a signed-in session with one HTTP request instead of a page (#1015).

        Under the profile lock (no worker holds older cookies meanwhile), the
        site's stored rows go out with one GET (``http_refresh``); what the
        site answered replaces that site's rows only.  Returns ``{'state': refreshed | unchanged | answered
        | blocked | failed | busy}``; ``blocked`` means the site refused a
        non-browser request.  #1269: what the answer did to the session is
        stated as observed, from the site's token cookies (``latest_token_expiry``):
        ``refreshed`` only when their latest ``exp`` moved later, ``unchanged``
        when the site holds such tokens and none moved (the request cannot
        extend that session), ``answered`` when it holds none (the site answered;
        whether the session lives is not known).
        """
        parts = urlsplit(str(url or ''))
        site = registrable_domain(parts.hostname or '')
        if not site:
            return {'state': 'failed'}
        try:
            self._acquire(KEEPALIVE_HOLDER)
        except ToolError:
            return {'state': 'busy'}
        try:
            with self._jar_lock:
                rows = self.jar.site_rows(site)
            if not rows:
                return {'state': 'failed'}
            state, after = http_refresh(url, rows, allowed_origins=self._allowed_origins, opener=opener,
                                        intranet=self.intranet_keys())
            if state != 'refreshed':
                return {'state': state}
            with self._jar_lock:
                self._save_mark = None
                self.jar.save_export({site: after}, [parts.hostname], imported={site})
                before_exp, after_exp = latest_token_expiry(rows), latest_token_expiry(after)
            if before_exp is None and after_exp is None:
                return {'state': 'answered'}
            if after_exp is not None and (before_exp is None or after_exp > before_exp):
                return {'state': 'refreshed'}
            return {'state': 'unchanged'}
        except Exception as exc:
            return {'state': 'failed', 'error': type(exc).__name__}
        finally:
            self._release()

    def open_for_login(self, url, wait=False, seconds=None, on_closed=None, on_opened=None, *, work_id=None):
        """Show the worker window at ``url`` for the owner to log in by hand.

        Still navigates to ``url`` and does nothing else: no typing, no
        reading.  The window's title shows the host it is on.  Cookies are
        exported into the encrypted jar once its landing settled and when the owner
        closes it (or after ``seconds``, by default ``LOGIN_WINDOW_SECONDS``,
        or when ``close_login_window`` is called with the returned ``window``).

        #709: once the window has closed, its cookies were saved and the
        profile was released, ``on_closed(window, reason, saved)`` is called
        on the window's thread.  ``reason`` is ``owner`` (the owner closed the
        window), ``closed`` (``close_login_window``), ``timeout`` or
        ``failed``; ``saved`` is whether the final save into the jar succeeded.

        #716: with ``on_opened`` the caller does not wait for the window to
        show: the profile is taken here (``busy`` is still answered at once)
        and the result is ``opening``; ``on_opened(window, host)`` is called on
        the window's thread once it shows, and a window that never showed calls
        only ``on_closed(window, 'failed', False)``.  #749: ``host`` is the
        host its first navigation landed on after redirects (``landed_host``),
        or None when the engine did not say.  #762: the window's cookies are
        saved into the jar once before ``on_opened``, so a jar reading taken
        there is the state before the owner could sign in.
        """
        if not self.available():
            return {'state': 'unavailable', 'reason': self.unavailable_reason(), 'message': self.unavailable_message()}
        parts = urlsplit(str(url or ''))
        if parts.scheme not in ('http', 'https') or not parts.netloc:
            raise ValueError('http 또는 https 주소를 입력하세요.')
        if local_destination(url, self._allowed_origins, self.intranet_keys()):
            raise ValueError(BLOCKED_TEXT)
        try:
            self._acquire('login')
        except ToolError:
            return {'state': 'busy', 'message': BUSY_TEXT}
        opened = threading.Event()
        window_id = secrets.token_hex(8)
        # The flag a programmatic close sets before it stops the loop, so an
        # owner's close is never confused with it (#709).
        record = {'stop': threading.Event(), 'done': threading.Event(), 'reason': None, 'saved': False}
        self._login_windows[window_id] = record
        for stale in list(self._login_windows)[:-LOGIN_WINDOWS_KEPT]:
            self._login_windows.pop(stale, None)
        stop = record['stop']
        lifetime = LOGIN_WINDOW_SECONDS if seconds is None else max(1.0, min(float(seconds), LOGIN_WINDOW_SECONDS))
        failure = []
        def window():
            driver = None
            reason = 'failed'
            try:
                self.profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                presentation = self.presentation_for(work_id) if work_id else None
                options = {'presentation': presentation} if presentation and any(presentation.values()) else {}
                driver = self.launcher(self.profile_dir, False, **options)
                self._live = driver
                record['driver'] = driver   # #939: what the phone drives, while the window is open
                show = getattr(driver, 'show', None)
                # The login window shares its Work's layout, including across auth hosts.
                layout = {'layout': self.layout_for(work_id=work_id)} if getattr(driver, 'takes_layout', False) else {}
                if show is not None:
                    landed = show(url, LOGIN_OPEN_SECONDS, **layout)
                else:
                    landed = driver.goto(url, ACTION_TIMEOUT_SECONDS, **layout)
                record['landed_host'] = landed_host(landed)
                # #762: what the landing itself set (a sign-in domain's CSRF or anonymous cookies) is
                # in the jar before the owner can act, so a later change there is the owner's doing.
                record['landed_saved'] = bool(self._save(driver))
                # #765: whether the owner navigated the window after its landing is login evidence
                # alongside the cookies (a count only; Still never reads or types into the page).
                record['navigations'] = _navigations(driver)
                opened.set()
                if on_opened is not None:
                    try:
                        on_opened(window_id, record['landed_host'])
                    except Exception:
                        pass
                deadline = self.clock() + lifetime
                # #990: no periodic export while the window is open (it was every 15 s); the cookies are
                # saved once the landing settled (above) and once when the window closes (below).
                while driver.is_open() and self.clock() < deadline and not stop.is_set():
                    stop.wait(0.5)
                reason = 'closed' if stop.is_set() else 'timeout' if self.clock() >= deadline else 'owner'
            except Exception as exc:
                failure.append(type(exc).__name__)
                # #1579: a window that ends on a failure says which (type only), so the next one is diagnosable.
                LOG.warning('browser login window ended on %s', type(exc).__name__)
            finally:
                record.pop('driver', None)   # #939: nothing drives a closing window
                stored = False
                if driver is not None:
                    stored = bool(self._save(driver))
                    if not stored:
                        LOG.warning('browser login window closed without saving its session (reason %s)',
                                    'failed' if failure else 'closed')
                    # After the final save (Codex P2 on #773): a sign-in navigation that committed while
                    # the save ran is counted with the cookies that save stored.
                    after, before = _navigations(driver), record.get('navigations')
                    record['navigated'] = after is not None and before is not None and after > before
                    # #636: the hosts of the OAuth 2.0 authorization requests this window's navigations
                    # carried while the owner signed in by hand (hosts only, never a query value).
                    record['authorization_hosts'], record['authorization_complete'] = _authorization_hosts(driver)
                    try:
                        driver.close()
                    except Exception:
                        pass
                self._release()
                record['reason'], record['saved'] = reason, stored and not failure
                record['done'].set()
                opened.set()
                if on_closed is not None:
                    try:
                        on_closed(window_id, reason, record['saved'])
                    except Exception:
                        pass
        self._login_thread = threading.Thread(target=window, name='agentos-browser-login', daemon=True)
        self._login_thread.start()
        if wait:
            self._login_thread.join()
        elif on_opened is not None:
            return {'state': 'opening', 'url': page_reference(url), 'message': LOGIN_WINDOW_TEXT, 'window': window_id}
        else:
            opened.wait(LOGIN_OPEN_SECONDS + WORKER_START_SECONDS + 5)
        if failure:
            return {'state': 'failed', 'message': FAILED_TEXT}
        return {'state': 'closed' if wait else 'opened', 'url': page_reference(url), 'message': LOGIN_WINDOW_TEXT,
                'window': window_id}

    def site_cookie_marks(self, host):
        """``(marks, now)`` of ``host``'s stored sign-in cookies (``CookieJar.site_cookie_marks``), or None when unreadable (#709)."""
        try:
            with self._jar_lock:
                return self.jar.site_cookie_marks(host)
        except Exception:
            return None

    def login_window_known(self, window):
        """Whether ``window`` is a login window this process opened (a restart forgets every one)."""
        return bool(window) and window in self._login_windows

    def login_window_landed_saved(self, window):
        """Whether ``window``'s save right after its first navigation succeeded (#762 review P2-1):
        only then is a jar reading taken at ``on_opened`` a baseline after the landing."""
        record = self._login_windows.get(window) if window else None
        return bool(record and record.get('landed_saved'))

    def login_window_navigated(self, window):
        """Whether ``window``'s main frame navigated after its landing, before it closed (#765).
        False when that was not observed (a crashed worker, a driver that cannot count)."""
        record = self._login_windows.get(window) if window else None
        return bool(record and record.get('navigated'))

    def login_window_authorizations(self, window):
        """#636 (Codex P1 on #637): ``(hosts, complete)`` of the owner's login ``window`` once it closed:
        every authorization-request host in order, and whether the worker kept every hop (its list
        is bounded).  ``((), False)`` while open or unknown."""
        record = self._login_windows.get(window) if window else None
        if record is None or not record['done'].is_set():
            return (), False
        return tuple(record.get('authorization_hosts') or ()), bool(record.get('authorization_complete'))

    def login_window_outcome(self, window):
        """``(reason, saved)`` once ``window`` has closed, saved and released; None while it is open or unknown."""
        record = self._login_windows.get(window) if window else None
        if record is None or not record['done'].is_set():
            return None
        return record['reason'], bool(record['saved'])

    def login_window_driver(self, window):
        """The driver of login window ``window`` while it is open (#939), else None."""
        record = self._login_windows.get(window) if window else None
        if record is None or record['done'].is_set():
            return None
        return record.get('driver')

    def login_window_frame(self, window):
        """The phone's view of ``window``: ``WebKitWorkerDriver.frame`` of its driver, or None when the
        window is not open or its driver cannot answer (#939).  The image is returned once, never kept."""
        driver = self.login_window_driver(window)
        frame = getattr(driver, 'frame', None) if driver is not None else None
        if frame is None:
            return None
        try:
            return frame()
        except Exception:
            return None

    def login_window_remote(self, window, on):
        """Begin (``on``) or end a phone session on ``window``'s driver (#939); True when the driver accepted it."""
        driver = self.login_window_driver(window)
        method = getattr(driver, 'remote_begin' if on else 'remote_end', None) if driver is not None else None
        if method is None:
            return False
        try:
            method()
        except Exception:
            return False
        return True

    def login_window_bind(self, window):
        """Switch only the bound login window to its initial phone layout."""
        driver = self.login_window_driver(window)
        method = getattr(driver, 'remote_bind', None)
        if method is not None:
            method()

    def login_window_input(self, window, kind, **fields):
        """One phone input into ``window`` (#939); True when the driver accepted it.  ``fields`` are never logged."""
        driver = self.login_window_driver(window)
        remote_input = getattr(driver, 'remote_input', None) if driver is not None else None
        if remote_input is None:
            return False
        try:
            remote_input(kind, **fields)
        except WorkerError as exc:
            if exc.code == 'stale_view':
                raise
            return False
        except Exception:
            return False
        return True

    def close_login_window(self, window, timeout=LOGIN_CLOSE_SECONDS):
        """Close the login window ``open_for_login`` returned as ``window``, and wait for it (#709).

        Only that window: another login window is left alone.  Returns True
        only when that window has closed (now, or earlier by the owner), its
        final cookie save into the jar succeeded and the profile was
        released.  False when this process never opened it (a restart), it
        did not finish closing in ``timeout`` seconds, or the save failed.
        ``timeout=0`` only asks it to close and never waits (#716): the
        caller reads ``login_window_outcome`` later.
        """
        record = self._login_windows.get(window) if window else None
        if record is None:
            return False
        record['stop'].set()
        if not record['done'].wait(timeout):
            return False
        return bool(record['saved'])


def _export_mark(sites, hosts, imported):
    """A fingerprint of one cookie export (#990), compared in memory only and never stored or logged."""
    return hashlib.sha256(json.dumps([sites, hosts, sorted(imported or ())], sort_keys=True, ensure_ascii=False,
                                     default=str).encode()).hexdigest()


def _generation(driver):
    """Which worker process a driver runs now (a restart is a new generation)."""
    return (id(driver), getattr(driver, 'starts', 0))


def _navigations(driver):
    """The driver's main-frame navigation count (#765), or None when it cannot say."""
    count = getattr(driver, 'navigations', None)
    if count is None or not _alive(driver):
        return None
    try:
        count = count()
    except Exception:
        return None
    return count if isinstance(count, int) and not isinstance(count, bool) else None


def _authorization_hosts(driver):
    """#636: ``(hosts, complete)``: the distinct hosts of the driver's OAuth 2.0 authorization requests, in
    order, and whether every request is among them (the worker keeps the latest ``AUTHORIZATIONS_KEPT``).
    ``((), False)`` when it cannot say."""
    if not _alive(driver):
        return (), False
    answer = _authorizations(driver)
    if not answer:
        return (), False
    count, hosts = answer
    return tuple(dict.fromkeys(ascii_host(host) for host in hosts if host)), count == len(hosts)


def _authorizations(driver):
    """#636: the driver's ``(count, hosts)`` of authorization requests, or None when it cannot say."""
    read = getattr(driver, 'authorizations', None)
    if not callable(read):
        return None
    try:
        answer = read()
    except Exception:
        return None
    if not (isinstance(answer, tuple) and len(answer) == 2 and isinstance(answer[0], int)):
        return None
    return answer[0], tuple(str(host) for host in answer[1] or ())


def _alive(driver):
    alive = getattr(driver, 'alive', None)
    try:
        return bool(alive()) if callable(alive) else True
    except Exception:
        return False


class _ReleasingDriver:
    """A driver whose ``close`` saves its cookies to the jar, closes it, and releases the profile (once)."""

    def __init__(self, driver, save, release):
        self._driver, self._save, self._release = driver, save, release

    def __getattr__(self, name):
        return getattr(self._driver, name)

    def close(self):
        save, self._save = self._save, lambda driver: None
        try:
            save(self._driver)
        finally:
            try:
                self._driver.close()
            finally:
                release, self._release = self._release, lambda: None
                release()
