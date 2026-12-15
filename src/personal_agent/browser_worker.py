"""Embedded macOS system WebKit browser worker (SEC-BROWSER-02 #680).

Run as ``python -P -m personal_agent.browser_worker --profile <id>``.  The
worker owns the process's main thread and the Cocoa run loop (AppKit and
WebKit objects may only be created and used there); a reader thread hands
every command to the main thread with ``AppHelper.callAfter``.  It speaks JSON
lines: one request per stdin line, one response per stdout line.

Request:  ``{"id": 7, "op": "navigate", "timeout": 20, ...arguments}``
Response: ``{"id": 7, "ok": true, ...result}`` or ``{"id": 7, "ok": false, "error": "<code>"}``
Events:   ``{"event": "ready" | "hidden" | "unavailable"}`` (no ``id``).

Ops: ``navigate``, ``settle``, ``snapshot``, ``click``, ``type``, ``release_submit``,
``show``, ``hide``, ``state``, ``cookies_export``, ``cookies_import``, ``cookies_delete``,
``cookies_clear``, ``quit``.  Every op carries a deadline; the worker answers
``timeout`` when it passes.  Errors are Still codes, never library text,
and every line is ASCII JSON (a page's lone surrogate cannot break the pipe).

Session material: the web view uses ``WKWebsiteDataStore.nonPersistentDataStore()``
so WebKit keeps cookies in memory only and never writes a cookie file.  The
parent exports cookies over the pipe and keeps them in the encrypted jar
(``browser_jar``); the worker writes nothing to disk.

Page scripts run in ``WKContentWorld.defaultClientWorld()`` (the page cannot replace
the DOM functions they call).  Input is native and bound to one element:
``LOCATE`` resolves the element by index, checks the descriptor the payment
guard classified (tag, type, autocomplete, name, form membership, whether its
form holds a payment field), hit-tests it and keeps a handle; the native
press is followed by ``VERIFY_CLICK`` (a capture-phase guard in the same
world, registered at document start, cancels every trusted press event that
lands elsewhere; only a click on the held element confirms the press, #103) or
``INSERT`` (the held element must be the focused one and still match, then
``insertText`` runs in that same script turn).  The element is never resolved a
second time.  A press that reached the page without a click on the target is
reported ``pressed``: its effect is unknown and it is never replayed.

Submit guard (#698): for a page's whole life, from document start, a
capture-phase ``submit`` listener in the client world cancels a submit of any
form holding a card, CVC, card-expiry, one-time-code or password field,
whatever triggered it and whenever: a label forwarding a press, a scripted
click, ``requestSubmit``, a timer or an async-validation callback after the
step answered.  ``form.submit()`` fires no ``submit`` event, so a page-world
user script wraps ``HTMLFormElement.prototype.submit`` at document start to
signal the same listener (see ``PAGE_WRAP_USER_SCRIPT`` for its limits).  A
native ``submit`` neither sees (saved from another realm, such as a fresh
iframe's prototype) still starts a main-frame form-submission navigation,
which is refused while the guard is armed when it targets a payment form's
action (``FORM_NAVIGATION_SCRIPT``, #700).  The owner's login window turns the
guard off while shown.

Approvals (#700): a step the parent sends with ``approved`` lets a submit of
its target's payment form through (``LOCATE_SCRIPT`` names which), during the
step and for ``SUBMIT_WINDOW_SECONDS`` after it, for that form's own deferred
submit.  A cancelled submit is recorded with its form (position, method,
action, page) and the digest of what it would send, and held in the page: a
step answers ``approval_required``, one cancelled between steps is reported by
the next snapshot (``cancelled_submit``) or step, and ``release_submit`` makes
exactly that held submit again once the owner approved that form in that state.

Destinations: every navigation (typed, redirect, form, ``window.open``, frame)
passes ``decidePolicyForNavigationAction``: only http(s) to public addresses,
after DNS resolution, reusing ``local_tools``' denied names and its
private-network table (``local_host``).  Loopback, private, link-local and ``.local`` hosts
(the Still UI included) are refused.  Tests may allow one exact fixture
origin with ``--test-allow-origin``, an argument only a test constructor sets.

Reuse: Apple's WebKit (``WKWebView``) through PyObjC (MIT) is the adopted
engine; ``WKWebsiteDataRecord.displayName`` is WebKit's own per-site
(registrable domain) grouping.  No site, provider or category is named here.
"""
import argparse
import base64
import hashlib
import ipaddress
import json
import math
import os
import platform
import plistlib
import re
import socket
import sys
import threading
import time
import uuid
from urllib.parse import parse_qsl, urlsplit

#: Appended to the user agent.  Still's own HTTP server refuses every
#: request that carries it, so a page in the embedded browser can never use
#: the owner's Still UI or API (#680 review P1-2).
EMBEDDED_UA_TOKEN = 'Still-Embedded/1'
#: #930: where the worker window waits, ordered in but off every screen.
PARK_ORIGIN = -30000
#: #936: the most page dialogs one step records, and how much of each it keeps.
DIALOG_RECORDS = 5
DIALOG_TEXT_LIMIT = 200
#: #174: the declared step effects under which a page's own non-payment confirmation is accepted.
CONFIRMING_EFFECTS = ('mutate', 'payment')

#: #1082: how long a navigate answer waits for the page's presentation read; past it the values are null.
PRESENTATION_READ_SECONDS = 1.0
PRESENTATION_READ_MARGIN = 0.2
PRESENTATION_FIELDS = ('navigator_language', 'intl_locale', 'intl_timezone')
PRESENTATION_SCRIPT = """
const options = Intl.DateTimeFormat().resolvedOptions();
return JSON.stringify({
    navigator_language: navigator.language,
    intl_locale: options.locale,
    intl_timezone: options.timeZone,
});
"""

#: ``index`` is an element's position in ``document.querySelectorAll(SELECTOR)``.
SELECTOR = ('a[href], button, input, select, textarea, summary, [role="button"], [role="link"], [role="textbox"], '
            '[role="searchbox"], [role="checkbox"], [role="radio"], [role="combobox"], [role="menuitem"], [role="tab"], '
            # #12: an editing area or search widget is a field the model can type into.
            '[contenteditable=""], [contenteditable="true"], [contenteditable="plaintext-only"]')

#: The cancelable event the page-world ``form.submit()`` wrapper dispatches on
#: the form so the client-world submit guard can refuse it (#698).
SUBMIT_SIGNAL = 'agentos-guarded-submit'
#: #1181: set on an element whose press-handler property a page script assigns.  An
#: attribute, not an event: it is visible from the client world whether or not the
#: element is connected yet or sits in a shadow tree.
PRESS_MARK = 'data-agentos-press'
#: The press handlers ``scripted`` checks (the JS ``PRESS_HANDLERS`` in ``PRELUDE``).
PRESS_HANDLER_KEYS = ('onclick', 'onmousedown', 'onmouseup', 'onpointerdown', 'onpointerup', 'onauxclick',
                      'ontouchstart', 'ontouchend', 'onkeydown', 'onkeyup', 'onkeypress', 'onsubmit')
#: The client-world message handler a cancelled submit is reported through.
GUARD_HANDLER = 'agentosGuard'
#: ``autocomplete`` field names of a payment form (with ``password`` inputs).
#: ``browser_session.PAYMENT_AUTOCOMPLETE`` is this same set.
PAYMENT_TOKENS = ('cc-csc', 'cc-exp', 'cc-exp-month', 'cc-exp-year', 'cc-number', 'one-time-code')
#: ``autocomplete`` field names whose values never leave the page, not even
#: inside a submitted form's state (#700).  ``browser_session.GUARDED_AUTOCOMPLETE``
#: is this same set.
SECRET_TOKENS = frozenset({'current-password', 'new-password', 'one-time-code', 'cc-number', 'cc-csc', 'cc-exp',
                           'cc-exp-month', 'cc-exp-year', 'cc-name'})
#: #700: how long an approval's allowance outlives its step (or the release of a
#: held submit), for that same form's own deferred submit (async validation, then
#: ``form.submit()``).  A later click or type step ends it at once.
SUBMIT_WINDOW_SECONDS = 15
#: #700: how long a payment-form submit the guard let through keeps the navigation
#: it starts (and that navigation's redirects) from being refused.
VETTED_SECONDS = 30
#: #700: the longest a form-submission navigation waits for the page to answer
#: which form it submits; no answer is a refusal.
FORM_CHECK_SECONDS = 2.0
#: #103: the longest a click or typing step waits, after its native press, for the
#: guard to see the release (and the click that follows it); no release is unknown.
PRESS_RELEASE_SECONDS = 1
#: #103: how long the locate step lets a scroll it caused settle (the page's own
#: ``scroll`` handlers run) before it hit-tests the target.
SCROLL_SETTLE_MS = 120

#: Helpers every page script shares.  Strings leaving the page are well-formed
#: UTF-16 and cut at code-point boundaries.  ``describe`` mirrors the guard's
#: classification in ``browser_session`` (the payment tokens are passed in).
PRELUDE = r"""
const SELECTOR = %(selector)s;
const well = (value) => { const s = String(value == null ? '' : value);
  return typeof s.toWellFormed === 'function' ? s.toWellFormed()
    : s.replace(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g, '�'); };
const cut = (value, n) => { let s = well(value); if (s.length <= n) return s; s = s.slice(0, n);
  return /[\uD800-\uDBFF]$/.test(s) ? s.slice(0, -1) : s; };
const visible = (el) => {
  if (el.type === 'hidden') return false;
  const style = getComputedStyle(el);
  if (style.visibility === 'hidden' || style.display === 'none') return false;
  const rect = el.getBoundingClientRect();
  return rect.width > 0 || rect.height > 0;
};
// #1575: a listed control no scroll can bring on screen, which a press refuses as hidden (LOCATE_SCRIPT):
// thinner than 1px, placed left of or above the page, or off screen in a fixed layer (a closed
// off-canvas menu).  Measured where it is now, without scrolling.  A fixed layer that is itself on
// screen (an open panel that scrolls) brings its controls in view, so only a layer wholly off screen counts.
const onScreen = (r) => r.right > 0 && r.left < window.innerWidth && r.bottom > 0 && r.top < window.innerHeight;
const offscreen = (el) => {
  const r = el.getBoundingClientRect();
  if (r.width < 1 || r.height < 1) return true;
  if (r.right + window.scrollX <= 0 || r.bottom + window.scrollY <= 0) return true;
  if (onScreen(r)) return false;
  for (let a = el; a; a = a.parentElement) {
    if (getComputedStyle(a).position === 'fixed') return !onScreen(a.getBoundingClientRect());
  }
  return false;
};
const clean = (text) => cut(String(text || '').replace(/\s+/g, ' ').trim(), 160);
// The element's <label> without touching ``el.labels``: reading a label through
// that list on password-form pages left WebKit (macOS 26) unable to evaluate any
// further script in the document.
const labelOf = (el) => { const wrapping = el.closest('label');
  if (wrapping) return wrapping.innerText;
  const id = el.getAttribute('id');
  const target = id ? document.querySelector('label[for="' + CSS.escape(id) + '"]') : null;
  return target ? target.innerText : ''; };
// ``aria-labelledby`` names an element first (accname): the referenced elements' text.
const labelledBy = (el) => (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean)
  .map((id) => { const node = document.getElementById(id); return node ? (node.innerText || node.textContent || '') : ''; })
  .join(' ').trim();
const nameOf = (el) => {
  const tag = el.tagName.toLowerCase();
  const label = labelledBy(el) || el.getAttribute('aria-label') || labelOf(el) ||
    el.getAttribute('placeholder') || el.getAttribute('title') || el.getAttribute('alt') ||
    ((tag === 'input' && (el.type === 'submit' || el.type === 'button')) ? el.value : '') ||
    el.innerText || el.textContent || (tag === 'input' ? el.name : '') || '';
  return clean(label);
};
const typeOf = (el) => { const tag = el.tagName.toLowerCase();
  return tag === 'input' ? (el.type || 'text').toLowerCase() : (tag === 'button' ? (el.type || 'submit').toLowerCase() : ''); };
const autocompleteOf = (el) => (el.getAttribute('autocomplete') || '').toLowerCase().trim();
const fieldToken = (el) => { const tokens = autocompleteOf(el).split(/\s+/).filter(Boolean);
  if (tokens.length && tokens[tokens.length - 1] === 'webauthn') tokens.pop(); return tokens.length ? tokens[tokens.length - 1] : ''; };
const formOf = (el) => el.form || el.closest('form');
// The control a <label> forwards a press to, for the label ``el`` is or sits in,
// when that control is another element (#698): HTML's ``label.control`` (the
// ``for`` target, else the first labelable descendant), resolved without ``el.labels``.
const LABELABLE = 'button, input:not([type="hidden"]), meter, output, progress, select, textarea';
const labelControl = (el) => { const label = el.closest('label'); if (!label) return null;
  const id = label.getAttribute('for');
  const control = id !== null ? document.getElementById(id) : label.querySelector(LABELABLE);
  return control && control !== el ? control : null; };
const paymentField = (el, tokens) => typeOf(el) === 'password' || tokens.includes(fieldToken(el));
const formHolds = (form, tokens) => !!form &&
  Array.from(document.querySelectorAll(SELECTOR)).some((other) => formOf(other) === form && visible(other) && paymentField(other, tokens));
const paymentForm = (el, tokens) => { if (formHolds(formOf(el), tokens)) return true;
  const control = labelControl(el); return !!control && formHolds(formOf(control), tokens); };
// #758: the name of the control a label forwards a press to, and whether that
// control is one a press on which can commit (``browser_session.commit_control``).
// A control's own text (its content or button value) besides its accessible name:
// a ``<label for>`` can give a pay button a neutral name.
// Besides its accessible name: its text, its descendants' image alt, svg title and
// aria-label, and a button input's value (never another input's value), bounded at
// 600 characters, not the name's 160.
const BUTTON_INPUTS = ['submit', 'button', 'image', 'reset'];
const ownText = (el) => { const tag = el.tagName.toLowerCase(), parts = [el.innerText || ''];
  if (tag === 'input' && BUTTON_INPUTS.includes(typeOf(el))) parts.push(el.value || '', el.getAttribute('alt') || '');
  Array.from(el.querySelectorAll('img[alt], svg title, [aria-label]')).slice(0, 12).forEach((node) =>
    parts.push(node.tagName.toLowerCase() === 'img' ? node.getAttribute('alt') : node.tagName.toLowerCase() === 'title'
      ? node.textContent : node.getAttribute('aria-label')));
  return cut(parts.join(' ').replace(/\s+/g, ' ').trim(), 600); };
// A control a press on which can do something: anything the selector lists but a
// field that takes a value (text, select, checkbox, radio and the like).
const VALUE_ROLES = ['textbox', 'searchbox', 'combobox', 'listbox', 'checkbox', 'radio', 'switch', 'slider', 'spinbutton'];
const buttonish = (el) => { const tag = el.tagName.toLowerCase();
  const roles = (el.getAttribute('role') || '').toLowerCase().split(/\s+/).filter(Boolean);
  // The tag decides first: a role attribute never makes a button or a link a field.
  if (tag === 'button' || tag === 'summary' || (tag === 'a' && el.hasAttribute('href'))) return true;
  if (tag === 'input') return BUTTON_INPUTS.includes(typeOf(el));
  if (tag === 'select' || tag === 'textarea') return false;
  return !roles.some((role) => VALUE_ROLES.includes(role)); };
// A link that goes somewhere (a styled ``href="#"`` or ``javascript:`` link runs a script instead).
// #899: only a non-empty http(s) address, no press handler the DOM exposes (any ``on*``
// attribute, or a handler property set by script), and no ``role=button``: pressing
// it can only open a page.  A listener added with addEventListener is not visible.
const PRESS_HANDLERS = ['onclick', 'onmousedown', 'onmouseup', 'onpointerdown', 'onpointerup', 'onauxclick',
  'ontouchstart', 'ontouchend', 'onkeydown', 'onkeyup', 'onkeypress', 'onsubmit'];
// #1181: a handler property a page script sets lives in the page world and reads as
// null here; the page-world wrapper (``PAGE_WRAP_USER_SCRIPT``) marks the element instead.
const scripted = (el) => el.getAttributeNames().some((name) => /^on/i.test(name) || name === %(mark)s) ||
  PRESS_HANDLERS.some((key) => typeof el[key] === 'function');
const navLink = (el) => el.tagName.toLowerCase() === 'a' && el.hasAttribute('href') &&
  !/^\s*(?:$|#|javascript:)/i.test(el.getAttribute('href') || '') && /^https?:/i.test(el.href || '') &&
  !(el.getAttribute('role') || '').toLowerCase().split(/\s+/).includes('button') && !scripted(el);
const commitText = (el) => nameOf(el) + ' | ' + ownText(el);
const labelName = (el) => { const control = labelControl(el); return control && buttonish(control) ? commitText(control) : ''; };
// The nearest pressable ancestor a press on ``el`` also activates (a trusted click bubbles).
const PRESSABLE = 'button, a[href], a[onclick], summary, input[type="submit"], input[type="image"], input[type="button"], ' +
  '[role~="button"], [role~="link"], [role~="menuitem"], [onclick]';
// Up to three pressable ancestors (a neutral wrapper can sit between it and a pay
// control); never ``body`` or ``html``.
const ancestorText = (el) => { const texts = []; let node = el.parentElement;
  while (node && texts.length < 3) {
    const up = node.closest(PRESSABLE);
    if (!up || up === document.body || up === document.documentElement) break;
    if (buttonish(up)) texts.push(commitText(up));
    node = up.parentElement;
  }
  return texts.join(' || '); };
// What is around it (a product and its price), for the owner's approval prompt and binding.
const contextOf = (el) => { let node = el.parentElement; const own = (el.innerText || '').length;
  for (let depth = 0; node && depth < 4; depth += 1, node = node.parentElement) {
    const text = (node.innerText || '').replace(/\s+/g, ' ').trim();
    if (text.length > own + 12) return cut(text, 300);
  }
  return ''; };
// #899 review P2-2: whether it navigates and is pressable is part of what the guard
// classified, so a page that rewrites the link or adds a handler after the snapshot
// is refused (target_changed) rather than pressed.
const describe = (el, tokens) => ({tag: el.tagName.toLowerCase(), type: typeOf(el), autocomplete: autocompleteOf(el), name: nameOf(el),
  own_text: ownText(el), label_name: labelName(el), ancestor_text: ancestorText(el), in_form: !!formOf(el),
  payment_form: paymentForm(el, tokens), nav_link: navLink(el), pressable: buttonish(el),
  href: el.tagName.toLowerCase() === 'a' ? cut(el.href, 2000) : ''});
const same = (actual, expect) => !!expect && ['tag', 'type', 'autocomplete', 'name', 'own_text', 'label_name', 'ancestor_text',
  'in_form', 'payment_form', 'nav_link', 'pressable', 'href']
  .every((key) => key in expect && actual[key] === expect[key]);
// #1395: what covers ``el`` at the point ``hit`` came from - the outermost ancestor of
// the hit that does not hold the target (an overlay or banner) and the listed controls
// inside it - so the model can close or move it instead of retrying the same press.
const coverOf = (hit, el) => {
  let layer = hit;
  while (layer && layer.parentElement && !layer.parentElement.contains(el)) layer = layer.parentElement;
  if (layer && layer.contains(el)) layer = null;   // a hit on the target's own ancestor names no cover
  const controls = [];
  if (layer) Array.from(document.querySelectorAll(SELECTOR)).forEach((c, i) => {
    if (controls.length < 8 && layer.contains(c) && visible(c)) controls.push({index: i, name: cut(nameOf(c), 80)});
  });
  return {text: layer ? cut(layer.innerText || '', 160) : '', controls};
};
const holds = (hit, el) => !!hit && (hit === el || el.contains(hit) || hit.control === el);
// #102: why a trusted press the guard saw land elsewhere missed ``el``, from what is at
// the press point now: the target gone, something over it (named like a locate-time
// cover), the target moved off the point, or - when none of that is visible any more,
// say a layer that already went away - an honest "covered or moved".
const pressMiss = (g, el) => {
  if (!el || !el.isConnected) return {error: 'target_missing'};
  const rect = el.getBoundingClientRect();
  const over = g.x >= rect.left && g.x <= rect.right && g.y >= rect.top && g.y <= rect.bottom;
  const hit = document.elementFromPoint(g.x, g.y);
  if (over && hit && !holds(hit, el)) return {error: 'target_obscured', cover: coverOf(hit, el)};
  if (!over) return {error: 'target_moved'};
  return {error: 'press_missed'};
};
// #103: what one native press did, from the press guard's record.  Only a click on the
// target confirms it.  A press whose first down event the guard cancelled before any
// page listener (``early``), and that caused no hover or move event (whose handlers
// would have run, #120 review), ran no page handler: not pressed.  Any other miss
// reached the page (``pressed``): its effect is unknown, and it is never replayed.
const pressOutcome = (g, el, early) => {
  if (g.hit) return {ok: true};
  const miss = pressMiss(g, el), cover = miss.cover ? {cover: miss.cover} : {};
  if (!g.released) return {error: 'press_unconfirmed', pressed: true, ...cover};
  if (early && g.first === false && !g.down && !g.moved) return {...miss, pressed: false};
  if (g.bad) return {...miss, pressed: true};
  return {error: 'press_no_click', pressed: true, ...cover};
};
const state = () => (window.__agentos = window.__agentos || {targets: new Map(), guard: null, listening: false,
  early: false, off: false, allow: null, cancelled: null, held: null, vetted: [], submitListening: false});
// #103: the press guard.  ``client_guard_user_script`` arms it at document start, so no
// page listener on ``window`` runs before it (``early``); ``LOCATE_SCRIPT`` arms it late
// only where that script did not run.  While a step holds a target (``s.guard``), it
// records which trusted press events reached the target and cancels every one that
// lands elsewhere, so the press runs no page handler off the target (adapted from
// Playwright's hit-target interception).  ``click`` follows the release in the same
// task, so the record is whole one task after it (``released``); the press is reported
// to the worker too, which reads it when the page went away before VERIFY could.
const PRESS_EVENTS = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'];
// Events a press can cause before its down (the pointer arriving at the point): not
// cancelled, but a page handler on them may have run, so the press is not "not pressed".
const MOVE_EVENTS = ['pointerover', 'pointerenter', 'mouseover', 'mouseenter', 'pointermove', 'mousemove'];
const pressReport = (g) => {
  try { window.webkit.messageHandlers[%(handler)s].postMessage({press: g.nonce, hit: g.hit}); }
  catch (error) { /* VERIFY reads the record in the page */ } };
const armPressGuard = (early) => { const s = state(); if (s.listening) return; s.listening = true; s.early = early === true;
  const watch = (event) => { const g = state().guard;
    if (!g || !event.isTrusted || Date.now() > g.until) return;
    const ref = state().targets.get(g.nonce), target = ref && ref.deref();
    const type = event.type, down = type === 'pointerdown' || type === 'mousedown';
    let on = false;
    // The target, inside it, its label, or - for the click its label forwards - the label's
    // control (the form the classification and an approval already cover, #698).
    try { on = !!target && (event.target === target || target.contains(event.target) || event.target.control === target ||
      (type === 'click' && event.target === labelControl(target))); }
    catch (error) { on = false; }   // fail closed: cancelled like a stray event
    if (down && g.first === null) g.first = on;
    if (down && on) g.down = true;
    if (type === 'click' && on) g.hit = true;
    if (!on) { g.bad = true; event.preventDefault(); event.stopImmediatePropagation(); }
    if ((type === 'pointerup' || type === 'mouseup') && !g.settling) {
      g.settling = true;
      setTimeout(() => { g.released = true; pressReport(g); if (g.wake) g.wake(); }, 0);
    }
    if (type === 'click') pressReport(g); };
  PRESS_EVENTS.forEach((type) => window.addEventListener(type, watch, true));
  const moved = (event) => { const g = state().guard;
    if (g && event.isTrusted && Date.now() <= g.until) g.moved = true; };
  MOVE_EVENTS.forEach((type) => window.addEventListener(type, moved, true)); };
// Wait, bounded, until the guard's press was released (its click, if any, dispatched).
const pressSettled = (g, ms) => g.released ? Promise.resolve() : new Promise((resolve) => {
  g.wake = resolve; setTimeout(resolve, ms); });
// A form's named controls shadow its own properties (``<input name="action">`` is
// ``form.action``), so forms are read through the prototype getters (#700).
const FORM = HTMLFormElement.prototype, own = (proto, key) => Object.getOwnPropertyDescriptor(proto, key);
const formControls = own(FORM, 'elements').get, formAction = own(FORM, 'action').get, formMethod = own(FORM, 'method').get;
const documentForms = own(Document.prototype, 'forms').get, textOf = own(HTMLElement.prototype, 'innerText').get;
const qsa = (node, selector) => Element.prototype.querySelectorAll.call(node, selector);
const attr = (node, name) => Element.prototype.getAttribute.call(node, name);
// The submit guard (#698, #700), armed for the page's whole life: a submit of a form
// holding a payment field (any field, shown or not) is cancelled whatever triggered it
// and whenever -- a trusted or scripted click, a label, ``requestSubmit``, Enter, a
// timer, an async callback, or ``form.submit()`` through the page-world signal.  Only
// an approval's allowance lets one through: ``allow`` names the forms (position,
// method, action) and lasts until ``until``.  The owner's login window sets ``off``.
// A cancelled submit is held, so an approval of exactly it can release it.
const GUARD_TOKENS = %(tokens)s;
const SECRET_TOKENS = %(secret)s;
const WINDOW_MS = %(window)d, VETTED_MS = %(vetted)d, ORDINARY_MS = 2000;
const formFields = (form) => { const seen = new Set(Array.from(formControls.call(form)));
  qsa(form, SELECTOR).forEach((el) => seen.add(el)); return Array.from(seen); };
const holdsPayment = (form) => formFields(form).some((field) => paymentField(field, GUARD_TOKENS));
// Which form: its position among the document's forms, its method and resolved action.
const formRecord = (form) => ({dom: Array.prototype.indexOf.call(documentForms.call(document), form),
  method: cut(String(formMethod.call(form) || 'get').toLowerCase(), 16),
  action: cut(String(formAction.call(form) || location.href), 2000)});
const sameForm = (a, b) => !!a && !!b && a.dom === b.dom && a.method === b.method && a.action === b.action;
// What a submit of the form sends (#700): the name and value of every control the
// submission includes (hidden inputs too, whole values), in order, JSON-encoded so no
// two payloads read the same, then the form's visible text.  A credential, card or
// code value is never part of it, only its name.
const secretField = (el) => typeOf(el) === 'password' || SECRET_TOKENS.includes(fieldToken(el));
const NOT_SENT = ['submit', 'image', 'reset', 'button'];
const controlRows = (form, submitter) => { const rows = [];
  for (const el of Array.from(formControls.call(form))) {
    const name = attr(el, 'name'), tag = el.tagName.toLowerCase(), type = typeOf(el);
    if (!name || !['input', 'select', 'textarea', 'button'].includes(tag) || el.matches(':disabled')) continue;
    if (tag === 'button' || NOT_SENT.includes(type)) {
      if (el === submitter) rows.push([well(name), well(el.value), 'submitter']);
      continue;
    }
    if ((type === 'checkbox' || type === 'radio') && !el.checked) continue;
    const value = secretField(el) ? ['<guarded>'] : type === 'file' ? ['<file>']
      : tag === 'select' ? Array.from(el.selectedOptions).map((option) => well(option.value)) : well(el.value);
    rows.push([well(name), value, type === 'hidden' ? 'hidden' : 'shown']);
  }
  return rows; };
const formState = (form, submitter) =>
  JSON.stringify({controls: controlRows(form, submitter), text: cut(textOf.call(form) || '', 6000)});
// What an approval's allowance holds a form to (#700 review): the values the owner saw
// (every shown control) and every hidden value that was already set.  A hidden value
// the page fills in later (a payment token) is not part of it; a changed amount is.
const approvedState = (form) => { const rows = controlRows(form, null);
  return {shown: JSON.stringify(rows.filter((row) => row[2] === 'shown')),
    fixed: rows.filter((row) => row[2] === 'hidden' && row[1] !== '').map((row) => JSON.stringify(row))}; };
const keeps = (entry, form) => { const now = approvedState(form);
  return now.shown === entry.state.shown && entry.state.fixed.every((row) => now.fixed.includes(row)); };
// An allowance names forms, each with the state it is held to, and ends at ``until``
// or after the first submit of one of them that goes ahead (``spent``).
const allowFor = (forms, until) => ({forms: forms.map((form) => ({record: formRecord(form), state: approvedState(form)})),
  until, spent: false});
const allows = (g, form, destination = formRecord(form)) => { const a = g.allow; if (!a || a.spent || Date.now() > a.until) return null;
  if (a.nonPayment && holdsPayment(form)) return null;
  if (a.paymentScope && ((a.paymentScope.hold_posts && destination.method !== 'get') ||
      !a.paymentScope.origins.includes(new URL(destination.action).origin))) return null;
  const record = formRecord(form);
  return a.forms.some((entry) => sameForm(entry.record, record) && keeps(entry, form)) ? a : null; };
// A submit the guard let through (``payment``: of a payment form, by an allowance):
// the form-submission navigation it starts is not refused.  ``effective`` is where
// the submit goes: a submitter's ``formaction``/``formmethod`` override the form's.
const vet = (g, record, payment = true) => { const entry = {...record, payment, t: Date.now()};
  g.vetted = (g.vetted || []).concat([entry]).slice(-8); return entry; };
const effective = (form, submitter) => { const record = formRecord(form);
  if (submitter && submitter.hasAttribute('formaction')) record.action = cut(String(submitter.formAction), 2000);
  if (submitter && submitter.hasAttribute('formmethod')) record.method = cut(String(submitter.formMethod).toLowerCase(), 16);
  return record; };
// A held submit is recorded where it would go (the submitter's overrides included).
const hold = (g, form, submitter, kind) => {
  const record = {...effective(form, submitter), id: Math.random().toString(36).slice(2) + Date.now().toString(36),
    page: cut(location.href, 2000), state: formState(form, submitter), basis: formState(form, null), payment: holdsPayment(form),
    fieldNames: formFields(form).map((field) => String(attr(field, 'name') || ''))};
  g.held = {id: record.id, form: new WeakRef(form), submitter: submitter ? new WeakRef(submitter) : null, kind,
    payment: record.payment, state: record.state, record: {dom: record.dom, method: record.method, action: record.action}};
  g.cancelled = record;
  try { window.webkit.messageHandlers[%(handler)s].postMessage(record); } catch (error) { /* read by the next script */ }
  return record; };
const armSubmitGuard = () => { const s = state(); if (s.submitListening) return; s.submitListening = true;
  const cancel = (event) => { const g = state(); if (g.off) return;
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    try {
      const submitter = event.submitter || null;
      const destination = effective(form, submitter);
      if (!holdsPayment(form) && !(g.selfSetWrites && destination.method !== 'get')) { vet(g, destination, false); return; }
      const allowance = allows(g, form, destination);
      if (allowance) {
        const entry = vet(g, destination);
        // Spent once the submit goes ahead: at once for ``form.submit()``, after the
        // event for a ``submit`` event no page handler prevented.  A prevented one
        // vouches for no navigation either (#758 item 10).
        if (event.type === %(signal)s) allowance.spent = true;
        else setTimeout(() => { if (!event.defaultPrevented) allowance.spent = true;
          else g.vetted = (g.vetted || []).filter((v) => v !== entry); }, 0);
        return;
      }
      event.preventDefault(); event.stopImmediatePropagation();
      hold(g, form, submitter, event.type === %(signal)s ? 'signal' : 'event');
    } catch (error) { event.preventDefault(); event.stopImmediatePropagation(); } };   // fail closed
  window.addEventListener('submit', cancel, true);
  window.addEventListener(%(signal)s, cancel, true); };
const takeCancelled = () => { const s = state(), c = s.cancelled; s.cancelled = null; return c; };
const RELEASE_MS = %(release)d, SCROLL_SETTLE_MS = %(settle)d;
""" % {'selector': json.dumps(SELECTOR), 'signal': json.dumps(SUBMIT_SIGNAL), 'handler': json.dumps(GUARD_HANDLER),
       'release': PRESS_RELEASE_SECONDS * 1000, 'settle': SCROLL_SETTLE_MS,
       'mark': json.dumps(PRESS_MARK),
       'tokens': json.dumps(list(PAYMENT_TOKENS)), 'secret': json.dumps(sorted(SECRET_TOKENS)),
       'window': SUBMIT_WINDOW_SECONDS * 1000, 'vetted': VETTED_SECONDS * 1000}

#: The snapshot: elements the model can act on and the fields the guard
#: reasons about.  Plain data only (no node handles, no HTML).
SNAPSHOT_SCRIPT = PRELUDE + r"""
const roleOf = (el) => {
  const role = el.getAttribute('role');
  if (role) return role;
  const tag = el.tagName.toLowerCase();
  if (tag === 'a') return 'link';
  if (tag === 'button' || tag === 'summary') return 'button';
  if (tag === 'select') return 'combobox';
  if (tag === 'textarea' || el.isContentEditable) return 'textbox';
  if (tag === 'input') {
    const type = typeOf(el);
    if (['submit', 'button', 'image', 'reset'].includes(type)) return 'button';
    if (type === 'checkbox' || type === 'radio') return type;
    return 'textbox';
  }
  return tag;
};
const NO_VALUE = ['submit', 'button', 'image', 'reset', 'checkbox', 'radio', 'file', 'password', 'hidden'];
const LANDMARK_ROLES = ['banner', 'complementary', 'contentinfo', 'form', 'main', 'navigation', 'region', 'search'];
const LANDMARK_TAGS = ['aside', 'main', 'nav', 'search'];
const SECTIONING = 'article, aside, main, nav, section, [role="article"], [role="complementary"], [role="main"], [role="navigation"], [role="region"]';
const containerOf = (el) => {
  const dialog = el.parentElement?.closest('dialog, [role~="dialog"], [role~="alertdialog"], [aria-modal="true"]');
  if (dialog) return dialog;
  for (let node = el.parentElement; node; node = node.parentElement) {
    const role = (attr(node, 'role') || '').trim().split(/\s+/)[0];
    const tag = node.localName;
    const named = () => labelledBy(node) || (attr(node, 'aria-label') || '').trim() || (attr(node, 'title') || '').trim();
    if (role) {
      if (LANDMARK_ROLES.includes(role) && (!['form', 'region'].includes(role) || named())) return node;
    } else if (LANDMARK_TAGS.includes(tag) || (tag === 'section' && named()) ||
        (['header', 'footer'].includes(tag) && !node.parentElement?.closest(SECTIONING))) return node;
  }
  return null;
};
const forms = new Map();
const containers = new Map();
const idOf = (nodes, node) => { if (!node) return null;
  if (!nodes.has(node)) nodes.set(node, nodes.size + 1); return nodes.get(node); };
const elements = [];
Array.from(document.querySelectorAll(SELECTOR)).forEach((el, index) => {
  if (!visible(el)) return;
  const tag = el.tagName.toLowerCase();
  const form = formOf(el);
  const formId = idOf(forms, form);
  const container = form || elements.length >= 300 ? null : containerOf(el);
  const control = labelControl(el);
  const type = typeOf(el);
  const takesValue = (tag === 'input' && !NO_VALUE.includes(type)) || tag === 'textarea' || tag === 'select';
  elements.push({index, fieldName: attr(el, 'name'), role: well(roleOf(el)), name: nameOf(el), href: tag === 'a' ? cut(el.href, 2000) : null, tag, type: well(type),
    autocomplete: well(autocompleteOf(el)), value: takesValue ? cut(el.value || '', 200) : null, form: formId,
    container: idOf(containers, container), label_form: idOf(forms, control ? formOf(control) : null),
    own_text: ownText(el), label_name: labelName(el),
    ancestor_text: ancestorText(el), pressable: buttonish(el), nav_link: navLink(el), context: contextOf(el),
    disabled: !!el.disabled, offscreen: offscreen(el)});
});
return JSON.stringify({url: cut(location.href, 4000), title: cut(document.title, 400),
  text: cut(document.body ? document.body.innerText : '', 20000), elements: elements.slice(0, 300),
  forms: Array.from(forms.entries()).map(([form, id]) => ({id, text: cut(textOf.call(form) || '', 6000), ...formRecord(form),
    basis: formState(form, null), payment: holdsPayment(form)})),
  containers: Array.from(containers, ([node, id]) => ({id, text: cut(node.innerText || '', 6000)})),
  cancelled: takeCancelled()});
"""

# Read-only control metadata, using the snapshot's visibility and form helpers.
# No values, page text, guard state or popup actions leave this inspection.
POPUP_INPUT_SCRIPT = PRELUDE + r"""
const forms = new Map();
const idOf = (form) => { if (!form) return null;
  if (!forms.has(form)) forms.set(form, forms.size + 1); return forms.get(form); };
return JSON.stringify(Array.from(document.querySelectorAll(SELECTOR))
  .filter((el) => visible(el) && !offscreen(el) && !el.disabled && !el.readOnly)
  .map((el) => ({tag: el.tagName.toLowerCase(), type: typeOf(el),
    autocomplete: autocompleteOf(el), form: idOf(formOf(el)), editable: el.isContentEditable})));
"""

#: Arguments: index, expect, tokens, nonce, approved, lasts.  Resolve once,
#: check, hit-test, keep the handle and arm the click guard for it.  An approved
#: step lets a submit of its target's payment form through (#700): the target's
#: own form or the form its label forwards to when either holds a payment
#: field, else the forms with a shown payment field (the ones whose state the
#: approval's binding covered); for at most ``lasts`` ms, which
#: ``STEP_END_SCRIPT`` shortens to ``WINDOW_MS``.  Any other step ends an
#: earlier allowance, and every step forgets earlier let-through submits.
LOCATE_SCRIPT = PRELUDE + r"""
const el = document.querySelectorAll(SELECTOR)[index];
if (!el) return JSON.stringify({error: 'target_missing'});
if (!same(describe(el, tokens), expect)) return JSON.stringify({error: 'target_changed'});
const was = el.getBoundingClientRect();
el.scrollIntoView({block: 'center', inline: 'center'});
const moved = el.getBoundingClientRect();
if (moved.top !== was.top || moved.left !== was.left) {
  // #103: the page's ``scroll`` handlers run (a layer they add is a cover now, before
  // anything is pressed), then the target is checked again.
  await new Promise((resolve) => { let done = false; const end = () => { if (!done) { done = true; resolve(); } };
    requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(end, 0))); setTimeout(end, SCROLL_SETTLE_MS); });
  if (!el.isConnected) return JSON.stringify({error: 'target_missing'});
  if (!same(describe(el, tokens), expect)) return JSON.stringify({error: 'target_changed'});
}
const rect = el.getBoundingClientRect();
const top = Math.max(rect.top, 0), bottom = Math.min(rect.bottom, window.innerHeight);
const left = Math.max(rect.left, 0), right = Math.min(rect.right, window.innerWidth);
if (right - left < 1 || bottom - top < 1) return JSON.stringify({error: 'target_hidden'});
const x = (left + right) / 2, y = (top + bottom) / 2;
const hit = document.elementFromPoint(x, y);
if (!holds(hit, el)) return JSON.stringify({error: 'target_obscured', cover: coverOf(hit, el)});
const s = state();
s.targets.clear();
s.targets.set(nonce, new WeakRef(el));
// #103: the press guard's record of this step's press (``armPressGuard``); it holds
// for at most the step and its allowance window, even if VERIFY never runs.
s.guard = {nonce, x, y, until: Date.now() + lasts, first: null, down: false, hit: false, bad: false,
  moved: false, settling: false, released: false, wake: null};
armPressGuard(false);   // a page the document-start script did not reach: armed late
armSubmitGuard();
s.allow = null;
s.vetted = [];
if (approved === true) {
  const control = labelControl(el);
  let forms = [formOf(el), control ? formOf(control) : null].filter((form) => form instanceof HTMLFormElement && holdsPayment(form));
  // Else the forms whose state the approval covered: those of a shown payment field
  // among the elements a snapshot lists (the first 300 shown, as SNAPSHOT_SCRIPT).
  if (!forms.length) {
    const shown = Array.from(document.querySelectorAll(SELECTOR)).filter(visible).slice(0, 300);
    forms = Array.from(new Set(shown.filter((field) => paymentField(field, GUARD_TOKENS)).map(formOf)))
      .filter((form) => form instanceof HTMLFormElement);
  }
  s.allow = allowFor(forms, Date.now() + lasts);
  s.allow.paymentScope = typeof paymentSubmitScope === 'undefined' ? null : paymentSubmitScope;
}
const tag = el.tagName.toLowerCase();
// #12: a text-entry widget (role textbox/searchbox) may become editable only once it
// has focus, so it is pressed too; INSERT_SCRIPT then types only if it is editable.
const textRole = !['input', 'textarea', 'select', 'button', 'a', 'summary'].includes(tag) &&
  (attr(el, 'role') || '').toLowerCase().split(/\s+/).some((role) => role === 'textbox' || role === 'searchbox');
return JSON.stringify({x, y, editable: el.isContentEditable || tag === 'textarea' || textRole ||
  (tag === 'input' && !['submit', 'button', 'image', 'reset', 'checkbox', 'radio', 'file', 'hidden', 'range', 'color'].includes(typeOf(el)))});
"""

#: Arguments: nonce.  Did the press land on the held element?  #103: only a click on
#: it says so; the script waits, bounded, for the release first.  ``lost``: this
#: document never held the press (the press replaced the page).
VERIFY_CLICK_SCRIPT = PRELUDE + r"""
const s = state(), g = s.guard;
if (!g) return JSON.stringify({lost: true});
if (g.nonce !== nonce) return JSON.stringify({error: 'target_changed', pressed: true});
await pressSettled(g, RELEASE_MS);
if (s.guard === g) s.guard = null;
const ref = s.targets.get(nonce);
return JSON.stringify(pressOutcome(g, ref && ref.deref(), s.early));   // #102: why the press missed
"""

#: The end of a click/type step: an approval's allowance lasts ``WINDOW_MS``
#: more, for the same form's own deferred submit, then the guard is whole again
#: (#700); a submit the guard cancelled is reported (#698).
STEP_END_SCRIPT = PRELUDE + r"""
const s = state();
if (s.allow) s.allow.until = Math.min(s.allow.until, Date.now() + WINDOW_MS);
return JSON.stringify({cancelled: takeCancelled()});
"""

#: Arguments: off.  The owner's login window turns the guard off, and back on.
GUARD_SWITCH_SCRIPT = PRELUDE + r"""
armSubmitGuard();
const s = state();
s.guard = null;   // #103: the owner's own presses are never held to a step's target
s.off = off === true;
s.allow = null;
s.held = null;
return JSON.stringify({ok: true});
"""

#: Arguments: id.  #700: the owner approved exactly the held submit ``id`` (its
#: form and the state it would send).  The same form must still be connected, at
#: the same position with the same method and action, and would send the same
#: state; then its allowance is opened for ``WINDOW_MS`` (the same form's own
#: deferred submit included) and the submit is made again as it was made: a
#: ``submit`` event (``requestSubmit`` with its submitter, so the page's own
#: handlers run) or the native ``submit()`` (this world's unwrapped one).
RELEASE_SCRIPT = PRELUDE + r"""
armSubmitGuard();
const s = state(), h = s.held;
if (s.off || !h || h.id !== id) return JSON.stringify({error: 'submit_changed'});
const form = h.form.deref(), submitter = h.submitter ? h.submitter.deref() : null;
if (h.payment === false && form && holdsPayment(form)) return JSON.stringify({error: 'submit_changed'});
if (!form || !form.isConnected) return JSON.stringify({error: 'submit_changed'});
const use = h.kind === 'event' && submitter && submitter.isConnected && submitter.form === form ? submitter : null;
if (h.submitter && !use) return JSON.stringify({error: 'submit_changed'});
if (!sameForm(effective(form, use), h.record) || formState(form, use) !== h.state)
  return JSON.stringify({error: 'submit_changed'});
s.held = null;
s.allow = allowFor([form], Date.now() + WINDOW_MS);
s.allow.nonPayment = h.payment === false;
if (h.kind === 'event') {
  FORM.requestSubmit.call(form, use || undefined);
} else {
  vet(s, effective(form, null));
  s.allow.spent = true;
  FORM.submit.call(form);
}
return JSON.stringify({ok: true});
"""

#: Arguments: url, method, frame (true when it goes into a subframe).  #700: a
#: form-submission navigation (``WKNavigationTypeFormSubmitted``) from or into
#: the main frame while the guard is armed.  The page's payment forms that
#: submit to that URL (origin and path) with that method are the candidates;
#: none, and it proceeds.  It also proceeds when the guard let a submit of one
#: of them through (``vetted``) or an allowance covers one.  Otherwise the
#: submit bypassed the ``submit`` event and the wrapped ``form.submit`` (a
#: native ``submit`` taken from another realm, such as a fresh iframe's
#: prototype): it is refused, and the candidate aimed where it goes is held.
FORM_NAVIGATION_SCRIPT = PRELUDE + r"""
armSubmitGuard();
const s = state();
if (s.off) return JSON.stringify({allow: true});
const bare = (value) => { try { const u = new URL(String(value), location.href); return u.origin + u.pathname; } catch (error) { return ''; } };
const verb = String(method || 'get').toLowerCase(), target = bare(url);
const forms = Array.from(documentForms.call(document)).filter((form) => { const record = formRecord(form);
  return record.method === verb && bare(record.action) === target && (holdsPayment(form) || s.selfSetWrites && verb !== 'get'); });
// An unidentifiable self-set non-GET submit cannot be approved against an exact form.
if (!forms.length) return JSON.stringify({allow: !(s.selfSetWrites && verb !== 'get')});
const now = Date.now();
// A submit the guard let through to this place just before: a payment form's (used
// once), or an ordinary form's.
const passed = (s.vetted || []).find((v) => v.method === verb && bare(v.action) === target &&
  now - v.t <= (v.payment ? VETTED_MS : ORDINARY_MS));
if (passed) {
  if (passed.payment) s.vetted = s.vetted.filter((v) => v !== passed);
  return JSON.stringify({allow: true});
}
const covered = forms.find((form) => allows(s, form));
if (covered) { allows(s, covered).spent = true; return JSON.stringify({allow: true}); }
// Hold the form most likely submitted: one aimed where the navigation goes (a frame or not).
const aimed = (form) => { const t = String(attr(form, 'target') || '').toLowerCase();
  const own = !t || ['_self', '_top', '_parent', '_blank'].includes(t); return frame === true ? !own : own; };
const likely = forms.filter(aimed).concat(forms.filter((form) => !aimed(form)));
return JSON.stringify({allow: false, cancelled: hold(s, likely[0], null, 'native')});
"""


def client_guard_user_script(off=False, self_set_writes=False):
    """Client world, at document start of every main-frame page: the guards are
    registered before any page script can add its own capture listener on
    ``window``: the press guard (#103) and the submit guard, armed (or off while
    the owner's login window shows)."""
    return ('(() => {\n' + PRELUDE + '\nstate().off = ' + ('true' if off else 'false') +
            ';\nstate().selfSetWrites = ' + ('true' if self_set_writes else 'false') + ';\narmPressGuard(true);\narmSubmitGuard();\n})();')


#: Page world, at document start of every main-frame page (#698).
#: ``form.submit()`` fires no ``submit`` event (HTML: the method skips it) and
#: the client world cannot wrap the page's own prototype, so the page's
#: ``HTMLFormElement.prototype.submit`` is wrapped before any page script runs:
#: it dispatches the signal on the form with the ``dispatchEvent``,
#: ``CustomEvent`` and ``defaultPrevented`` captured at that moment, and the
#: client-world guard cancels it for a payment form.  The prototype of another
#: realm (a new iframe's ``HTMLFormElement.prototype.submit`` called on this
#: page's form) is not wrapped: that submit is refused as a navigation instead
#: (``FORM_NAVIGATION_SCRIPT``, #700).  A page can detect the wrapper
#: (``toString``), so it is not installed while the owner's login window shows
#: (#700); ``fetch``/XHR posts are not form submits at all.
#: Page world, at document start of every frame, in every guard state (#13, adapted from
#: the predecessor's #1548): ``navigator.platform`` says ``iPhone`` like the phone user
#: agent (#1183), not ``MacIntel``.  Device emulation in Playwright and Chrome DevTools
#: sets the two together for the same reason.  Touch support is deliberately not
#: claimed (``maxTouchPoints`` stays 0, no ``ontouchstart``): presses are native mouse
#: events, and a page that believed it had touch could listen for touch events only.
PHONE_PLATFORM_USER_SCRIPT = r"""(() => {
  const proto = Navigator.prototype, desc = Object.getOwnPropertyDescriptor(proto, 'platform');
  if (!desc || !desc.configurable) return;
  Object.defineProperty(proto, 'platform', {...desc, get: function () { return 'iPhone'; }});
})();
"""


PAGE_WRAP_USER_SCRIPT = r"""(() => {
  const proto = HTMLFormElement.prototype, original = proto.submit;
  if (typeof original !== 'function') return;
  const dispatch = EventTarget.prototype.dispatchEvent, Signal = CustomEvent, apply = Reflect.apply;
  const prevented = Object.getOwnPropertyDescriptor(Event.prototype, 'defaultPrevented').get;
  const submit = function submit() {
    const event = new Signal(%s, {cancelable: true});
    apply(dispatch, this, [event]);
    if (apply(prevented, event, [])) return undefined;
    return apply(original, this, arguments);
  };
  Object.defineProperty(proto, 'submit', {value: submit, writable: true, enumerable: true, configurable: true});
})();
(() => {
  // #1181: a press handler a page assigns as a property (``el.onclick = f``) is only
  // visible in the page world, so its setter marks the element with an attribute the
  // client world reads (connected or not, in a shadow tree or not).  This is a best-effort
  // signal for ordinary pages, not a barrier against a hostile one: such a page can still
  // hide a handler (``addEventListener``, a saved setter, or removing the mark), which
  // leaves it where it was before #1181.  Forging a mark only asks for approval more often.
  const mark = Element.prototype.setAttribute, apply = Reflect.apply;
  for (const proto of [HTMLElement.prototype, Element.prototype, SVGElement.prototype]) {
    for (const key of %s) {
      const desc = Object.getOwnPropertyDescriptor(proto, key);
      if (!desc || typeof desc.set !== 'function' || !desc.configurable) continue;
      const set = desc.set;
      Object.defineProperty(proto, key, {...desc, set: function (value) {
        apply(set, this, [value]);
        if (typeof value === 'function') apply(mark, this, [%s, '']);
      }});
    }
  }
})();""" % (json.dumps(SUBMIT_SIGNAL), json.dumps(list(PRESS_HANDLER_KEYS)), json.dumps(PRESS_MARK))

#: Arguments: nonce, expect, tokens, text.  Once the focusing press was released
#: (#103), the held element must be the focused one and still match the classified
#: descriptor; the text is then inserted in that same turn (no page script runs in
#: between).
INSERT_SCRIPT = PRELUDE + r"""
const s = state(), g = s.guard, ref = s.targets.get(nonce), el = ref && ref.deref();
if (!g || g.nonce !== nonce) { s.guard = null; return JSON.stringify({error: 'target_changed', pressed: true}); }
await pressSettled(g, RELEASE_MS);   // #103: the focusing press is released first
if (s.guard === g) s.guard = null;
// #102, #103: the focusing press was never released, or its first down event missed the
// field.  Once the down reached the field, the focus (checked next), not a click, says
// whether the press took: a release the page moved elsewhere does not matter.
if (!g.released || g.first === false) { const outcome = pressOutcome(g, el, s.early);
  if (outcome.error) return JSON.stringify(outcome); }
if (!el || !el.isConnected || document.activeElement !== el) {
  // #12: say where the press left the focus, so the model can target that field in a
  // new, separately checked step.  Nothing is typed into it here.
  const now = document.activeElement;
  if (now && now !== el && now !== document.body && now !== document.documentElement) {
    return JSON.stringify({error: 'focus_moved', focused: {name: cut(nameOf(now), 80)}});
  }
  return JSON.stringify({error: el && el.isConnected ? 'not_focusable' : 'target_missing'});
}
if (!same(describe(el, tokens), expect)) return JSON.stringify({error: 'target_changed'});
if (typeof el.select === 'function') { el.select(); }
else { const range = document.createRange(); range.selectNodeContents(el);
  const selection = window.getSelection(); selection.removeAllRanges(); selection.addRange(range); }
const done = text ? document.execCommand('insertText', false, text) : document.execCommand('delete', false);
if (!done) return JSON.stringify({error: 'not_typable'});
return JSON.stringify({ok: true});
"""

#: #709: how much rendered content a page shows now (no text leaves the page).
RENDER_PROBE_SCRIPT = r"""
const body = document.body;
return JSON.stringify({text: body ? (body.innerText || '').length : 0,
  nodes: document.getElementsByTagName('*').length, ready: document.readyState});
"""

#: #11: loading more of a page whose list adds rows only when scrolled.  The
#: observer keeps the elements the page adds, or whose text it adds or rewrites,
#: from now on (at most ``limit``); scrolling is the only thing done to the page:
#: nothing is pressed, and a navigation it starts meanwhile is cancelled.
LOAD_MORE_BEGIN_SCRIPT = r"""
const old = window.__agentosMore;
if (old && old.observer) old.observer.disconnect();
const more = window.__agentosMore = {added: [], seen: new Set(), total: 0, capped: false, observer: null};
// An element added, or one whose text the page added or rewrote (a list that reuses
// its rows), counts once per collection.
const note = (node) => {
  const el = node && (node.nodeType === 1 ? node : node.parentElement);
  // The bound applies per collection (#11 review): a big round does not blind later ones.
  if (!el || more.seen.has(el)) return;
  if (more.added.length >= limit) { more.capped = true; return; }   // reported, never silent (#11 review)
  more.seen.add(el); more.added.push(el); more.total++;
};
more.observer = new MutationObserver((records) => {
  for (const record of records) {
    if (record.type === 'characterData') note(record.target);
    else for (const node of record.addedNodes) note(node);
  }
});
more.observer.observe(document.body || document.documentElement, {childList: true, subtree: true, characterData: true});
return JSON.stringify({ok: true});
"""

#: Scroll the document and the page's largest scrolling boxes (a list in its own
#: scroll container) to their end.  Answers how many elements were noted so far.
LOAD_MORE_SCROLL_SCRIPT = r"""
const doc = document.scrollingElement || document.documentElement;
doc.scrollTop = doc.scrollHeight;
const boxes = [];
const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_ELEMENT);
for (let node = walker.nextNode(), seen = 0; node && seen < 5000; node = walker.nextNode(), seen++) {
  if (node.scrollHeight <= node.clientHeight + 4 || node.clientHeight < 50) continue;
  const overflow = getComputedStyle(node).overflowY;
  if (overflow === 'auto' || overflow === 'scroll' || overflow === 'overlay') boxes.push(node);
}
boxes.sort((a, b) => b.clientWidth * b.clientHeight - a.clientWidth * a.clientHeight);
boxes.slice(0, 3).forEach((box) => { box.scrollTop = box.scrollHeight; });
const more = window.__agentosMore;
return JSON.stringify({added: more ? more.total : 0});
"""

#: Arguments: none.  The noted count and the render measure, polled while a round waits.
LOAD_MORE_PROBE_SCRIPT = r"""
const more = window.__agentosMore, body = document.body;
return JSON.stringify({added: more ? more.total : 0, text: body ? (body.innerText || '').length : 0,
  nodes: document.getElementsByTagName('*').length});
"""

#: Arguments: limit, end.  The visible text of the elements noted since the last
#: collection that are still on the page (outermost first, nested ones once),
#: bounded, and how many of them showed text (``kept``): only those are
#: progress, so a loading placeholder that came and went is not.  A round's rows
#: are collected before a list can reuse them.  ``end`` also stops observing.
LOAD_MORE_COLLECT_SCRIPT = PRELUDE + r"""
const more = window.__agentosMore;
if (!more) return JSON.stringify({added: 0, text: ''});
if (end) { more.observer.disconnect(); window.__agentosMore = null; }
const noted = more.added, set = new Set(noted), parts = [];
more.added = []; more.seen = new Set();
const capped = more.capped;
more.capped = false;
let length = 0, kept = 0;
// Every row still shown with text is progress; only the returned text is bounded (#11 review).
for (const node of noted) {
  if (!node.isConnected || !node.getClientRects().length) continue;
  let parent = node.parentElement, nested = false;
  while (parent && !nested) { nested = set.has(parent); parent = parent.parentElement; }
  if (nested) continue;
  const text = (node.innerText || '').trim();
  if (!text) continue;
  kept++;
  if (length < limit) { parts.push(text); length += text.length + 1; }
}
return JSON.stringify({added: more.total, kept, capped, text: cut(parts.join('\n'), limit)});
"""

#: #939: typing from the phone goes into whatever element the page has focused;
#: ``execCommand`` fires the real ``beforeinput``/``input`` events a framework
#: listens for.  ``not_focused`` when nothing editable in the main frame has
#: focus (the worker then tries the native text input path).
REMOTE_INSERT_SCRIPT = r"""
const el = document.activeElement;
if (!el || el === document.body || el === document.documentElement || el.tagName === 'IFRAME') {
  return JSON.stringify({error: 'not_focused'});
}
// #602: the phone's input box replaces what the field holds: its content is selected first, so the
// insert below takes its place (the same insertText path, so the page sees ordinary input events).
if (replace) {
  if (typeof el.select === 'function') el.select(); else document.execCommand('selectAll', false, null);
}
const done = document.execCommand('insertText', false, text);
return JSON.stringify(done ? {ok: true} : {error: 'not_typable'});
"""

#: #293: what the focused element of the login view is, for the phone keyboard: ``text``,
#: ``password``, ``frame`` (a frame whose inside this world cannot see) or null.  Only the
#: kind is read, never a value: the phone page raises its keyboard for an editable element
#: and uses a password input for ``password``/``frame``.
REMOTE_FOCUS_SCRIPT = r"""
const TEXT_TYPES = ['text', 'email', 'tel', 'url', 'search', 'number'];
let el = document.activeElement;
for (let depth = 0; el && depth < 8; depth++) {
  if (el.shadowRoot && el.shadowRoot.activeElement) { el = el.shadowRoot.activeElement; continue; }
  if (el.tagName === 'IFRAME' || el.tagName === 'FRAME') {
    let inner = null;
    try { inner = el.contentDocument && el.contentDocument.activeElement; } catch (e) { inner = null; }
    if (!inner || inner === el.contentDocument.body) return JSON.stringify({focus: 'frame'});
    el = inner;
    continue;
  }
  break;
}
const kindOf = (node) => {
  if (!node || node.disabled || node.readOnly) return null;
  if (node.tagName === 'INPUT') {
    const type = (node.getAttribute('type') || 'text').toLowerCase();
    return type === 'password' ? 'password' : (TEXT_TYPES.includes(type) ? 'text' : null);
  }
  return node.tagName === 'TEXTAREA' || node.isContentEditable ? 'text' : null;
};
const focus = kindOf(el);
// #596: where the visible editable fields of the main document are, as fractions of the viewport, so a
// tap on a plain text field opens the phone's own (Korean) keyboard inside the tap's gesture.
const fields = [];
const W = window.innerWidth, H = window.innerHeight;
const round = (v) => Math.round(v * 10000) / 10000;
if (W > 0 && H > 0 && document.querySelectorAll) {
  for (const node of document.querySelectorAll('input, textarea, [contenteditable]')) {
    if (fields.length >= 40) break;
    const kind = kindOf(node);
    if (!kind) continue;
    const r = node.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0 || r.right <= 0 || r.bottom <= 0 || r.left >= W || r.top >= H) continue;
    fields.push({kind, x: round(r.left / W), y: round(r.top / H), w: round(r.width / W), h: round(r.height / H)});
  }
}
return JSON.stringify({focus, fields});
"""
REMOTE_FOCUS_KINDS = ('text', 'password', 'frame')
#: #596: the field kinds a frame names for the phone keyboard, and at most how many fields.
REMOTE_FIELD_KINDS = ('text', 'password')
REMOTE_FIELDS_LIMIT = 40
#: #596: at most how many links of QR codes shown in the login window a frame carries, and how long each.
QR_LINKS_LIMIT = 3
QR_LINK_CHARS = 2048


def _box(item):
    """#596: ``{'x', 'y', 'w', 'h'}`` of ``item`` as fractions of the frame (rounded), or None when it is not one."""
    try:
        box = [float(item[key]) for key in ('x', 'y', 'w', 'h')]
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(number) and -1.0 <= number <= 2.0 for number in box) or box[2] <= 0 or box[3] <= 0:
        return None
    return {key: round(number, 4) for key, number in zip(('x', 'y', 'w', 'h'), box)}


def remote_fields(value):
    """#596: the editable fields a frame names (``REMOTE_FOCUS_SCRIPT``): at most ``REMOTE_FIELDS_LIMIT`` of
    ``{'kind', 'x', 'y', 'w', 'h'}``, a kind of ``REMOTE_FIELD_KINDS`` and a box as fractions of the
    viewport.  Never a value or a name; anything else is dropped."""
    fields = []
    for item in value[:REMOTE_FIELDS_LIMIT] if isinstance(value, list) else ():
        if not isinstance(item, dict) or item.get('kind') not in REMOTE_FIELD_KINDS:
            continue
        box = _box(item)
        if box is not None:
            fields.append({'kind': item['kind'], **box})
    return fields


def _http_link(url):
    """#596: ``url`` when it is an ``http(s)`` link of bounded length with a host, no userinfo and no
    whitespace or control character; else None."""
    if not isinstance(url, str) or not 0 < len(url) <= QR_LINK_CHARS:
        return None
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return None
    try:
        parts = urlsplit(url)
        host, user = parts.hostname, parts.username
    except ValueError:
        return None
    return url if parts.scheme.lower() in ('http', 'https') and host and user is None else None


def qr_links(value):
    """#596/#602: at most ``QR_LINKS_LIMIT`` QR codes with distinct ``http(s)`` links, as ``{'url'}`` plus the
    code's box in the frame (``x``, ``y``, ``w``, ``h`` as fractions) when it is known; anything else is dropped.

    A QR code shown in the login window is there for the owner's phone to scan, which the owner signing in
    from that phone cannot do: the phone page opens its link instead, as the camera would, when the owner
    taps the code in the picture or its link under it."""
    links = []
    for item in value if isinstance(value, (list, tuple)) else ():
        url = _http_link(item.get('url') if isinstance(item, dict) else None)
        if url is None or any(link['url'] == url for link in links):
            continue
        box = _box(item)
        links.append({'url': url, **(box or {})})
        if len(links) >= QR_LINKS_LIMIT:
            break
    return links


_VISION = []


def read_qr_codes(Foundation, data):
    """#596/#602: the QR codes in an image (``data``: JPEG bytes) as ``{'url': payload, 'x', 'y', 'w', 'h'}``
    (the box as fractions of the image, top-left origin), or [].

    macOS Vision's ``VNDetectBarcodesRequest`` (a system framework since macOS 10.13), loaded at its first
    use through ``NSBundle`` and the Objective-C runtime: no extra package.  Synchronous, a few
    milliseconds for a frame; any failure is no codes."""
    try:
        if not _VISION:
            import objc
            bundle = Foundation.NSBundle.bundleWithPath_('/System/Library/Frameworks/Vision.framework')
            _VISION.append((objc.lookUpClass('VNDetectBarcodesRequest'), objc.lookUpClass('VNImageRequestHandler'))
                           if bundle is not None and bundle.load() else None)
        if _VISION[0] is None:
            return []
        request_class, handler_class = _VISION[0]
        request = request_class.alloc().init()
        request.setSymbologies_(['VNBarcodeSymbologyQR'])
        image = Foundation.NSData.dataWithBytes_length_(data, len(data))
        handler = handler_class.alloc().initWithData_options_(image, Foundation.NSDictionary.dictionary())
        done = handler.performRequests_error_([request], None)
        if not (done[0] if isinstance(done, tuple) else done):
            return []
        codes = []
        for found in list(request.results() or [])[:QR_LINKS_LIMIT * 4]:
            payload = found.payloadStringValue()
            if payload is None:
                continue
            code = {'url': str(payload)}
            try:
                # Vision's box is normalized with its origin at the bottom left.
                rect = found.boundingBox()
                x, y, w, h = (float(rect.origin.x), float(rect.origin.y), float(rect.size.width),
                              float(rect.size.height))
                code.update({'x': x, 'y': 1.0 - y - h, 'w': w, 'h': h})
            except Exception:
                pass
            codes.append(code)
        return codes
    except Exception:
        return []
#: #254: in a phone session, how wide the main view's document is laid out and how wide its
#: viewport is (CSS px).  Layout widths only: nothing of the page's content is read.
PAGE_WIDTH_SCRIPT = r"""
const root = document.scrollingElement || document.documentElement;
// Document-local state: owner input/scrolling wins even while a measurement is in flight.
let state = window.__stillPhoneFraming;
if (!state) {
  state = window.__stillPhoneFraming = {interacted: !!(window.scrollX || window.scrollY)};
  for (const kind of ['wheel', 'touchstart', 'pointerdown', 'keydown', 'scroll'])
    window.addEventListener(kind, () => { state.interacted = true; }, {capture: true, passive: true});
}
const visible = el => {
  const r = el.getBoundingClientRect(), style = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && style.visibility === 'visible' && style.display !== 'none';
};
const passwords = [...document.querySelectorAll('input[type="password"]')];
let field = passwords.find(visible);
if (!field) {
  const active = document.activeElement;
  if (active && active.matches('input:not([type]), input[type="text"], input[type="email"], input[type="tel"], input[type="url"], input[type="search"], input[type="number"], textarea')
      && visible(active)) field = active;
}
const regions = [];
if (field) {
  let region = field.closest('form') || field.parentElement || field;
  if (region.getBoundingClientRect().width > 600) region = field.parentElement || field;
  if (region.getBoundingClientRect().width > 600) region = field;
  // Include adjacent actions outside the form, without swallowing a desktop page or unrelated column.
  for (let parent = region.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
    const r = parent.getBoundingClientRect();
    if (r.width > 600 || r.height > region.getBoundingClientRect().height + 320) break;
    const actions = [...parent.querySelectorAll('button, a[href], input[type="submit"], input[type="button"]')];
    if (actions.some(el => !region.contains(el) && visible(el))) { region = parent; break; }
  }
  const r = region.getBoundingClientRect();
  regions.push({x: r.left + window.scrollX, y: r.top + window.scrollY, width: r.width, height: r.height});
}
return JSON.stringify({page: root ? root.scrollWidth : 0, inner: window.innerWidth,
  regions, interacted: state.interacted, scrollX: window.scrollX, scrollY: window.scrollY});
"""

PHONE_CENTER_SCRIPT = r"""
const state = window.__stillPhoneFraming;
if (state && !state.interacted && window.scrollX === beforeX && window.scrollY === beforeY) {
  window.scrollTo({left: x - window.innerWidth / 2, top: y - window.innerHeight / 2, behavior: 'instant'});
}
return JSON.stringify({});
"""

#: #939: the phone's view of the login window: a JPEG no wider than this, at this quality.
FRAME_MAX_WIDTH = 900
FRAME_JPEG_QUALITY = 0.6
#: #939: the keys the phone page offers, as macOS virtual key codes with their characters.
REMOTE_KEYS = {'Enter': ('\r', 36), 'Backspace': ('\x7f', 51), 'Tab': ('\t', 48)}
REMOTE_NAV_ACTIONS = ('back', 'reload')

#: #1183: pages load as their mobile version by default: phone-sized, with a mobile Safari user agent
#: (``mobile_user_agent``).  Mobile pages are usually simpler (fewer hover menus, overlays and desktop-only
#: widgets), so the owner's AI acts on them more reliably.  #572: a site that sends a phone away from the page
#: asked for loads as its desktop version (``desktop_user_agent``, ``DESKTOP_SIZE``) once the AI asks.
WIDTH, HEIGHT = 390, 844
SETTLE_QUIET_SECONDS = 0.4
#: #736: after a click, how long a navigation it may start (a script handler, a
#: timer, a new-window request loaded into this view) is given to begin, and
#: the longest the worker waits for a started navigation to commit.
CLICK_NAVIGATION_GRACE_SECONDS = 1.0
CLICK_SETTLE_SECONDS = 8.0
#: #709: a client-rendered page is read once its visible content stops
#: changing for ``RENDER_QUIET_SECONDS`` (and shows some text), or when
#: ``RENDER_SETTLE_SECONDS`` have passed, whichever comes first.
# #899 (live, Work 4a2b6d1c): a search page whose results arrive by a request
# after load stayed quiet for 0.5 s between its shell and its product list, so the
# quiet window is longer.  Only rendered state counts as change: background
# polling or analytics requests must not keep a stable page "unsettled" (#900 review).
RENDER_QUIET_SECONDS = 1.2
RENDER_SETTLE_SECONDS = 6.0
#: #11: one ``load_more`` request scrolls at most ``LOAD_MORE_ROUNDS`` times and
#: lasts at most ``LOAD_MORE_SECONDS``.  A round that adds nothing within
#: ``LOAD_MORE_WAIT_SECONDS`` ends the request (no progress); a round that adds
#: rows waits until the page is quiet again, for at most ``RENDER_SETTLE_SECONDS``.
LOAD_MORE_ROUNDS = 5
LOAD_MORE_SECONDS = 15.0
LOAD_MORE_WAIT_SECONDS = 2.5
LOAD_MORE_NODE_LIMIT = 2000
LOAD_MORE_TEXT_LIMIT = 20000
POLL_SECONDS = 0.05
FOCUS_SECONDS = 0.1
RESOLVE_SECONDS = 3.0
#: #5: the longest a new worker waits for its web view's first (empty) document
#: before it reports ready; the content process starts then, not in a step's deadline.
WARM_SECONDS = 10.0


def safari_application_name():
    """``Version/<n> Safari/605.1.15`` from this Mac's Safari, plus the embedded marker.

    WebKit's default user agent lacks the ``Version/... Safari/...`` part and
    some sites refuse it.  The version is read from the installed Safari's
    bundle (a platform fact); without it, the macOS major version (Safari's
    version follows it from macOS 26) or a conservative default is used.
    """
    version = ''
    try:
        with open('/Applications/Safari.app/Contents/Info.plist', 'rb') as handle:
            version = str(plistlib.load(handle).get('CFBundleShortVersionString') or '')
    except (OSError, ValueError, plistlib.InvalidFileException):
        version = ''
    if not version:
        major = (platform.mac_ver()[0] or '').split('.')[0]
        version = f'{major}.0' if major.isdigit() and int(major) >= 26 else '17.0'
    return f'Version/{version} Safari/605.1.15 {EMBEDDED_UA_TOKEN}'


#: #955: the phone-sized window (points), the default since #1183.
MOBILE_SIZE = (float(WIDTH), float(HEIGHT))
DESKTOP_SIZE = (1280.0, 900.0)
LAYOUTS = ('mobile', 'desktop')


#: #13: the OS token Safari on iOS 26 and later sends.  Apple's Safari 26.0 and 26.2
#: release notes: "Safari now reports a frozen OS version in its user agent string on
#: iOS 26 and iPadOS 26, showing the last version released before iOS 26" (156170132).
#: Safari 26.0 shipped it as ``18_6`` (WebKit bug 298717, iOS 26.0 23A340); WebKit then
#: revised it to ``18_6_2``, the last iOS before 26, and called the freeze permanent
#: (bug 298473, 299765@main).  Later Safari versions keep that value.
FROZEN_IOS_TOKEN = '18_6_2'
FROZEN_IOS_TOKEN_SAFARI_26_0 = '18_6'


def ios_os_token(version):
    """The ``CPU iPhone OS <token>`` an iPhone with this Safari version sends (#13).

    Safari before 26 reports the real iOS version, which matches its own
    ``<major>_<minor>``; from 26 the OS token is frozen (``FROZEN_IOS_TOKEN``).
    A token no real iPhone sends (``26_0``, ``27_0``) is an easy bot signal.
    """
    parts = [int(part) for part in str(version or '').split('.')[:2] if part.isdigit()]
    if not parts:
        return FROZEN_IOS_TOKEN
    major, minor = parts[0], (parts[1] if len(parts) > 1 else 0)
    if major < 26:
        return f'{major}_{minor}'
    return FROZEN_IOS_TOKEN_SAFARI_26_0 if (major, minor) == (26, 0) else FROZEN_IOS_TOKEN


def mobile_user_agent():
    """A mobile Safari user agent of this Safari's version, still carrying the embedded marker (#680)."""
    version = safari_application_name().split()[0].split('/', 1)[-1]
    return (f'Mozilla/5.0 (iPhone; CPU iPhone OS {ios_os_token(version)} like Mac OS X) AppleWebKit/605.1.15 '
            f'(KHTML, like Gecko) Version/{version} Mobile/15E148 Safari/604.1 {EMBEDDED_UA_TOKEN}')


def desktop_user_agent():
    """This Mac's desktop Safari user agent with the embedded marker (#572)."""
    return ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 '
            '(KHTML, like Gecko) ' + safari_application_name())


def user_agent_for(layout):
    """The Safari user agent for a supported view layout (#572)."""
    return {'mobile': mobile_user_agent, 'desktop': desktop_user_agent}[layout]()


def _host(url):
    try:
        return (urlsplit(str(url or '')).hostname or '').lower()
    except ValueError:
        return ''


#: #636: the parameters that make a navigation an OAuth 2.0 authorization request (RFC 6749 §4.1.1;
#: OIDC Core §3.1.2.1 adds ``scope=openid`` to the same request).  Only their names are compared.
AUTHORIZATION_PARAMETERS = frozenset({'response_type', 'client_id'})
#: #636: how many authorization-request hosts one worker keeps (in order; hosts only).
AUTHORIZATIONS_KEPT = 16


def authorization_host(url):
    """The host of ``url`` when it carries an OAuth 2.0 authorization request, else None (#636).

    The query's parameter names are compared with ``AUTHORIZATION_PARAMETERS``;
    no value is returned or kept, and no provider is named. RFC 6749 permits
    redirect_uri to be omitted; such requests still need a policy decision.
    """
    try:
        parts = urlsplit(str(url or ''))
        host = (parts.hostname or '').lower().rstrip('.')
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not host:
        return None
    names = {name for name, _value in parse_qsl(parts.query, keep_blank_values=True)}
    return host if AUTHORIZATION_PARAMETERS <= names else None


def authorization_blocked(url, policy):
    """Apply Work switches to the request's client endpoint (RFC 6749 §§3.1.2, 4.1.1).

    Query values are parsed only in memory, never retained in policy or evidence.
    Missing, ambiguous or unusable endpoints fail closed whenever any switch is off.
    """
    if authorization_host(url) not in policy.get('protected_hosts', ()):
        return False
    enabled = policy.get('enabled', True)
    off_sites = policy.get('off_sites', ())
    if not enabled:
        return True
    if not off_sites:
        return False
    from .browser_session import registrable_domain
    host = authorization_redirect_host(url)
    return host is None or registrable_domain(host) in off_sites


def authorization_redirect_host(url):
    """The unambiguous client endpoint's host, parsed in memory; retain no redirect URI value."""
    try:
        redirects = [value for name, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)
                     if name == 'redirect_uri']
        if len(redirects) != 1:
            return None
        endpoint = urlsplit(redirects[0])
        host = endpoint.hostname
        # urlsplit is intentionally permissive; require an absolute usable client endpoint.
        if not endpoint.scheme or not host or endpoint.username is not None or endpoint.fragment \
                or any(char.isspace() or char in '%\\' for char in host):
            return None
        endpoint.port  # Validate a supplied port without retaining it.
        return host
    except ValueError:
        return None


def origin_key(url):
    """``host:port`` of an http(s) URL (default ports filled), or ''."""
    try:
        parts = urlsplit(str(url or ''))
        port = parts.port or (443 if parts.scheme == 'https' else 80)
    except ValueError:
        return ''
    host = (parts.hostname or '').lower()
    return f'{host}:{port}' if host and parts.scheme in ('http', 'https') else ''


def local_host(host):
    """True when ``host`` names this computer or a private network by name or literal address.

    Reuses the public-page guard's tables (``local_tools``): the denied names
    (localhost, metadata hosts), suffixes (``.localhost``, ``.local``,
    ``.internal``, ``.home.arpa``) and the private/loopback/link-local/
    reserved/multicast address check.
    """
    from .local_tools import DENIED_PUBLIC_HOST_SUFFIXES, DENIED_PUBLIC_HOSTS, _denied_address
    host = str(host or '').strip('[]').casefold().rstrip('.')
    if not host or host in DENIED_PUBLIC_HOSTS or host.endswith(DENIED_PUBLIC_HOST_SUFFIXES):
        return True
    try:
        return _denied_address(ipaddress.ip_address(host.split('%')[0]))
    except ValueError:
        return False


def local_url(url, allowed_origins=(), intranet=()):
    """True when an http(s) ``url`` names a local/private host (no DNS); False for anything allowed.

    ``intranet`` (#209): the ``host:port`` keys of the owner's declared intranet
    destinations; such a host may have a private name (its addresses are
    checked by ``destination_refusal``).
    """
    key = origin_key(url)
    if key and (key in set(allowed_origins or ()) or key in set(intranet or ())):
        return False
    try:
        parts = urlsplit(str(url or ''))
        host = parts.hostname or ''
    except ValueError:
        return True
    return parts.scheme not in ('http', 'https') or local_host(host)


#: #932: NSURLErrorCannotFindHost - the name has no DNS record.
URL_ERROR_CANNOT_FIND_HOST = -1003
#: #942: the name resolves but no site answers there: timed out, cannot connect or connection lost.
URL_ERRORS_UNREACHABLE = frozenset({-1001, -1004, -1005})
#: #1890: the site answers but its certificate or secure connection fails (-1200 secure connection
#: failed, -1201 bad date, -1202 untrusted, -1203 unknown root, -1204 not yet valid, -1205/-1206 client cert).
#: A property of the site's TLS setup, not of reaching it, so it is not ``host_unreachable``.
URL_ERRORS_TLS = frozenset({-1200, -1201, -1202, -1203, -1204, -1205, -1206})


def navigation_error_code(error):
    """The failed navigation's code: ``host_not_found`` for a name with no DNS record (#932)."""
    try:
        if str(error.domain()) == 'NSURLErrorDomain' and int(error.code()) == URL_ERROR_CANNOT_FIND_HOST:
            return 'host_not_found'
        if str(error.domain()) == 'NSURLErrorDomain' and int(error.code()) in URL_ERRORS_UNREACHABLE:
            return 'host_unreachable'
        if str(error.domain()) == 'NSURLErrorDomain' and int(error.code()) in URL_ERRORS_TLS:
            return 'tls_failed'
    except Exception:
        pass
    return 'navigation_failed'


def destination_refusal(url, allowed_origins=(), resolver=None, intranet=()):
    """None when ``url`` may be loaded, else ``blocked_destination``.

    Only http(s).  The name or literal is checked with ``local_host``; a name
    is then resolved and refused when any address it resolves to is local or
    private (a public name pointing at 127.0.0.1 included).  A resolution
    error is not a refusal (WebKit cannot load it either).
    ``allowed_origins`` is a test-only exact ``host:port`` allowance.
    ``intranet`` (#209): declared intranet ``host:port`` keys; such a name may
    resolve to private-use space, never to loopback, link-local or metadata
    addresses (``intranet.address_admitted``).
    """
    from .intranet import address_admitted
    from .local_tools import _denied_address
    key = origin_key(url)
    if key and key in set(allowed_origins or ()):
        return None
    declared = bool(key) and key in set(intranet or ())
    if local_url(url, intranet=intranet):
        return 'blocked_destination'
    parts = urlsplit(str(url))
    host = (parts.hostname or '').rstrip('.')
    try:
        ipaddress.ip_address(host)
        return None   # a literal was already checked
    except ValueError:
        pass
    resolver = resolver or socket.getaddrinfo
    try:
        records = resolver(host, parts.port or (443 if parts.scheme == 'https' else 80), type=socket.SOCK_STREAM)
    except (OSError, UnicodeError, ValueError):
        return None
    for record in records or []:
        try:
            address = ipaddress.ip_address(str(record[4][0]).split('%')[0])
        except (ValueError, IndexError, TypeError):
            continue
        if (not address_admitted(address)) if declared else _denied_address(address):
            return 'blocked_destination'
    return None


#: #596: the smallest page zoom a phone session fits a wide page with: a page laid out wider than
#: ``WIDTH / MIN_PHONE_ZOOM`` CSS px is still cut, less.
MIN_PHONE_ZOOM = 0.25


def phone_fit_zoom(page, inner, zoom, fitted):
    """#254/#596: the login view's next page zoom in a phone session, ``'phone'`` to go back to 1,
    or None to keep it.  Pure; the worker asks it after each phone frame.

    A desktop-only page (its layout follows ``pointer: fine``, which a Mac always matches, or a
    fixed minimum width) is laid out wider than the phone-sized window, so the phone saw it cut
    off at the right edge.  #254 widened the window to the page, which showed the phone a short,
    wide picture; the page is now zoomed out until its layout fits the phone-sized window (a
    zoom, never a reload or a user-agent change, #1183/#13), so the frame stays phone-shaped and
    taps still map back by the frame's own size in view points.  ``page`` and ``inner`` are the
    document's and the viewport's widths (CSS px) at the current ``zoom``; ``fitted`` is the page
    width the view last zoomed out for on this page (None: not yet).  A page that grew with the
    viewport is not a wider layout but overflow tied to the viewport (an off-canvas panel):
    ``'phone'``.
    """
    try:
        page, inner, zoom = float(page), float(inner), float(zoom)
    except (TypeError, ValueError):
        return None
    if not (page > inner > 0 and zoom > 0):
        return None
    if fitted is not None and page > fitted:
        return 'phone'
    # Rounded down, so the zoomed viewport is never a fraction of a pixel narrower than the page.
    target = max(MIN_PHONE_ZOOM, math.floor(zoom * inner / page * 1000) / 1000)
    return target if target < zoom else None


def phone_region_target(measurements, zoom, fitted=None):
    """#707: next zoom and document CSS centre, or the existing fit decision and no centre.

    Rectangles wider than 600 CSS px are not bounded control regions. The margin is
    12 view points on either side; the native frame width is innerWidth * pageZoom.
    No field values, labels or provider/site identities participate.
    """
    fit = phone_fit_zoom(measurements.get('page'), measurements.get('inner'), zoom, fitted)
    if fit == 'phone':
        return fit, None
    try:
        zoom, inner = float(zoom), float(measurements.get('inner'))
        lower = zoom if fit is None else fit
        if not (math.isfinite(inner) and inner > 0 and math.isfinite(zoom) and zoom > 0):
            return fit, None
        for region in measurements.get('regions') or []:
            x, y, width, height = (float(region[key]) for key in ('x', 'y', 'width', 'height'))
            if not all(math.isfinite(v) for v in (x, y, width, height)) or not (0 < width <= 600 and height > 0):
                continue
            target = min(1.0, max(lower, (inner * zoom - 24) / width))
            return target, (x + width / 2, y + height / 2)
    except (TypeError, ValueError, KeyError):
        pass
    return fit, None


def click_settled(elapsed, quiet, loading, started, landed, deciding=False):
    """Whether a click's effects have landed (#736).  Pure; the worker polls it.

    ``elapsed``: seconds since the press; ``quiet``: seconds the view has not
    been loading (None while loading); ``started``: a main-frame navigation
    was allowed since the press; ``landed``: such a navigation committed or
    failed since then; ``deciding``: a main-frame navigation policy decision
    is still pending (its destination is being resolved, up to
    ``RESOLVE_SECONDS``).  A pending decision or a started navigation is
    waited for until it lands; a click that starts none is given
    ``CLICK_NAVIGATION_GRACE_SECONDS`` to start one.  ``CLICK_SETTLE_SECONDS``
    bounds every wait.
    """
    if elapsed >= CLICK_SETTLE_SECONDS:
        return True
    if deciding or loading or quiet is None or quiet < SETTLE_QUIET_SECONDS:
        return False
    if started:
        return landed
    return elapsed >= CLICK_NAVIGATION_GRACE_SECONDS


def site_of(domain, sites):
    """The site (registrable domain from WebKit's data records) a cookie domain belongs to."""
    domain = str(domain or '').lower().lstrip('.')
    for site in sorted(sites, key=len, reverse=True):
        if domain == site or domain.endswith('.' + site):
            return site
    return domain


class Worker:
    """The main-thread state: one hidden window, one web view, one in-memory store."""

    def __init__(self, profile, emit, allowed_origins=(), locale=None, unsupported_presentation=()):
        import AppKit
        import Foundation
        import WebKit
        from PyObjCTools import AppHelper
        self.AppKit, self.Foundation, self.WebKit, self.AppHelper = AppKit, Foundation, WebKit, AppHelper
        self.profile, self.emit = profile, emit
        self.locale, self.timezone = locale, None
        self.unsupported_presentation = tuple(unsupported_presentation)
        self.allowed_origins = frozenset(allowed_origins)
        self.provider_sign_in_policy = {}
        self.pending = {}          # op id -> True while the op has not answered
        self.navigation = None     # (id, WKNavigation) the navigate op waits for
        self.blocked = 0           # main-frame navigation failures (app-link cancellations excluded)
        self.blocked_reason = None  # #615: why the latest one was refused
        self.refused_submits = 0   # form navigations refused with no page form to hold (#700 review)
        self.step_refused = 0      # ``refused_submits`` when the current step began
        self.posted_submits = 0    # #899: non-GET form submissions the page started so far
        self.step_posted = 0       # ``posted_submits`` when the current step began
        self._step_ident = None   # #791: observed until the reply, including step cleanup
        self.reported_refused = 0  # ``refused_submits`` last reported (step answer or snapshot, #758)
        self.hosts = set()         # hosts of committed main-frame navigations in this worker's life
        #: #636: hosts of allowed navigations that carried an OAuth 2.0 authorization request (hosts only,
        #: the last ``AUTHORIZATIONS_KEPT``), and how many there were in this worker's life.
        self.authorizations = []
        self.authorization_count = 0
        self.login_return = None   # latest owner-window start; consumed at most once
        self.login_return_pending = None  # only the latest settle-time return may run
        self.work_popup = None
        self.popup_results = []
        self.popups = []           # #914: (view, window, delegate) of sign-in popups while the owner signs in
        self.main_navigations = 0  # main-frame navigations allowed so far (#736)
        #: #11: while a ``load_more`` read runs, a main-frame navigation the page starts is
        #: cancelled and counted here: loading more of a page never leaves it.
        self.reading = False
        self.read_navigations = 0
        #: #244: the ``load_more`` requests the owner's Stop asked to end (``op_load_more_stop``).
        self.stopping = set()
        self.landed = 0            # main-frame navigations committed or failed so far (#736)
        self.deciding = 0          # main-frame policy decisions still resolving their destination (#736 review)
        self.resolved = {}         # url origin -> refusal code or None (this worker's life)
        #: #209: the owner's declared intranet ``host:port`` keys, sent with every command.
        self.intranet = frozenset()
        self.warming = None        # #5: (WKNavigation, done) of the start-up empty document
        self.app = AppKit.NSApplication.sharedApplication()
        self.app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)   # no Dock icon
        config = WebKit.WKWebViewConfiguration.alloc().init()
        # In-memory only: WebKit never writes a cookie or storage file.
        self.store = WebKit.WKWebsiteDataStore.nonPersistentDataStore()
        config.setWebsiteDataStore_(self.store)
        config.setApplicationNameForUserAgent_(safari_application_name())
        # #930: the parked window counts as shown, so no page plays sound or video on
        # the owner's Mac on its own; a press in the page can still start it.
        config.setMediaTypesRequiringUserActionForPlayback_(WebKit.WKAudiovisualMediaTypeAll)
        # The client world: shares the DOM, not the page's JavaScript globals, so a
        # page cannot replace the functions these scripts call.  (A named world
        # stopped answering after repeated password-form pages on macOS 26.)
        self.world = WebKit.WKContentWorld.defaultClientWorld()
        # Only the ``form.submit()`` wrapper runs in the page world (#698).
        self.page_world = WebKit.WKContentWorld.pageWorld()
        delegate_class = _delegate_class()
        self.delegate = delegate_class.alloc().init()
        self.delegate.worker = self
        # The submit guard (#698): document-start scripts, and the client-world
        # handler a cancelled submit is reported through (never the page world).
        self.guard_off = False
        self.self_set_writes = False
        self.cancelled = None      # the last cancelled submit not yet reported
        self.reported = []         # ids of cancelled submits already reported
        self.held = None           # the last reported one: what an approval may release (#700)
        self.press_seen = None     # #103: the press guard's report of the current step's press
        self.dialog_step = None    # #936: the click/type in progress, for page dialogs
        self.remote = False        # #939: a phone drives the login window (``op_remote_begin``)
        self.held_dialog = None    # #939: a page dialog waiting for the phone's (or the Mac's) answer
        from .browser_network import NetworkCaps
        from .browser_network_webkit import NETWORK_HANDLER

        self.network_caps = False
        self.network_cap_requests = NetworkCaps(self)
        self.network_frames = {}
        self.network_redirects_held = False
        self.controller = config.userContentController()
        self.controller.addScriptMessageHandlerWithReply_contentWorld_name_(
            self.delegate, self.page_world, NETWORK_HANDLER)
        self._install_guard_scripts()
        self.controller.addScriptMessageHandler_contentWorld_name_(self.delegate, self.world, GUARD_HANDLER)
        self.view = WebKit.WKWebView.alloc().initWithFrame_configuration_(Foundation.NSMakeRect(0, 0, WIDTH, HEIGHT), config)
        # #1183: default to mobile; switch to desktop only at the AI's request (#572).
        self.layout = 'mobile'
        self.view.setCustomUserAgent_(mobile_user_agent())
        self.view.setNavigationDelegate_(self.delegate)
        self.view.setUIDelegate_(self.delegate)
        style = (AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable |
                 AppKit.NSWindowStyleMaskMiniaturizable | AppKit.NSWindowStyleMaskResizable)
        self.window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            Foundation.NSMakeRect(0, 0, WIDTH, HEIGHT), style, AppKit.NSBackingStoreBuffered, False)
        self.window.setContentView_(self.view)
        self.window.setReleasedWhenClosed_(False)
        self.window.setDelegate_(self.delegate)
        self.window.setTitle_('Still')
        #: Whether the owner can see the window (the login window, #709); the
        #: window itself is always ordered in, parked off-screen (#930).
        self.owner_visible = False
        try:
            # #930: WebKit treats a covered or off-screen window as hidden and stops
            # requestAnimationFrame there, so pages that render with it (React lists
            # and the like) never draw.  WKWebView SPI, used only when present.
            self.view._setWindowOcclusionDetectionEnabled_(False)
        except Exception:
            pass
        self.park()

    def js_dialog(self, kind, message):
        """Answer a page's own alert/confirm/prompt (#936); the confirm's answer, else None.

        WebKit answers ``confirm()`` with false when nothing handles it, so a site's
        "삭제하시겠습니까?" silently undid the AI's click.  While the owner's login
        window shows, the owner answers.  During a click/type the AI made, a
        confirmation is accepted when the owner approved this very press, or when
        the question is not a purchase or payment question on a page without a
        payment field.  #619 (owner decision 2026-11-03): a step's declared effect
        no longer decides it; a non-payment confirmation follows the pilot posture
        (no per-action approval).  A declined one is recorded on the step.
        Outside a step nothing is confirmed.
        """
        text = ' '.join(str(message or '').split())[:DIALOG_TEXT_LIMIT]
        if self.owner_visible:
            return self.ask_owner(kind, text)
        step = self.dialog_step
        answer = None
        if kind == 'confirm':
            from .browser_session import commit_question
            if step is None:
                answer, outcome = False, 'declined'
            elif step['approved']:
                # The owner approved this very press (a purchase control); its confirmation is part of it.
                answer, outcome = True, 'accepted'
            elif commit_question(text) or not step.get('confirm_ok'):
                # #937 review: a payment question, or any question on a page that shows a payment field.
                answer, outcome = False, 'declined_payment'
            else:
                answer, outcome = True, 'accepted'
        else:
            outcome = 'shown' if kind == 'alert' else 'dismissed'
        if step is not None and len(step['dialogs']) < DIALOG_RECORDS:
            step['dialogs'].append({'kind': kind, 'message': text, 'outcome': outcome})
        return answer

    def ask_owner(self, kind, text):
        """The owner's own login window: show the page's question to the owner (#936)."""
        AppKit = self.AppKit
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(text or ' ')
        alert.addButtonWithTitle_('확인')
        if kind == 'confirm':
            alert.addButtonWithTitle_('취소')
        response = alert.runModal()
        if self.dialog_step is not None and len(self.dialog_step['dialogs']) < DIALOG_RECORDS:
            self.dialog_step['dialogs'].append({'kind': kind, 'message': text, 'outcome': 'owner'})
        return response == AppKit.NSAlertFirstButtonReturn if kind == 'confirm' else None

    # -- a page dialog while the phone drives the window (#939) ----------------------
    def hold_dialog(self, kind, message, handler):
        """While a phone drives the login window, hold a page dialog for its answer; True when held.

        The phone's page shows the question (``op_frame`` reports it) and
        answers it (``op_remote_dialog``); the Mac shows the same question as
        a sheet on the window, so whoever is there answers first.  Without a
        phone session the #936 rule (``js_dialog``) applies unchanged.  A
        second dialog while one is held gets the cancel answer at once.
        """
        if not (self.remote and self.owner_visible):
            return False
        text = ' '.join(str(message or '').split())[:DIALOG_TEXT_LIMIT]
        if self.held_dialog is not None:
            _answer_dialog_handler(kind, handler, False)
            return True
        self.held_dialog = {'kind': kind, 'text': text, 'handler': handler, 'sheet': None}
        try:
            self.show_dialog_sheet(kind, text)
        except Exception:
            pass
        return True

    def show_dialog_sheet(self, kind, text):
        """The same question on the Mac, as a sheet on the frontmost login window (never modal: the worker keeps answering)."""
        AppKit = self.AppKit
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(text or ' ')
        alert.addButtonWithTitle_('확인')
        if kind == 'confirm':
            alert.addButtonWithTitle_('취소')
        view = self.front_view()
        window = view.window() if view is not self.view and view.window() is not None else self.window
        self.held_dialog['sheet'] = (alert, window)
        alert.beginSheetModalForWindow_completionHandler_(
            window, lambda response: self.answer_dialog(response == AppKit.NSAlertFirstButtonReturn, from_sheet=True))

    def answer_dialog(self, ok, from_sheet=False):
        """Answer the held dialog once: ``ok`` is 확인 (a confirm's true); False is 취소.  True when one was held."""
        held, self.held_dialog = self.held_dialog, None
        if held is None:
            return False
        sheet = held.get('sheet')
        if sheet is not None and not from_sheet:
            try:
                sheet[1].endSheet_(sheet[0].window())
            except Exception:
                pass
        if self.dialog_step is not None and len(self.dialog_step['dialogs']) < DIALOG_RECORDS:
            self.dialog_step['dialogs'].append({'kind': held['kind'], 'message': held['text'], 'outcome': 'owner'})
        _answer_dialog_handler(held['kind'], held['handler'], ok)
        return True

    def end_remote(self):
        """The phone session ended (or the window hid): a held dialog is cancelled, nothing more is held."""
        self.remote = False
        self.last_frame = None   # never shown to a later session
        self.qr_cache = None
        self.answer_dialog(False)
        try:
            self.leave_mobile()
        except Exception:
            pass

    def park(self):
        """Keep the window ordered in but off every screen and out of the owner's way (#930).

        An ordered-out window is a hidden page to WebKit: no animation frames,
        so client-rendered content never appears.  Parked, the page renders as
        if shown while nothing reaches the owner's screen or input.
        """
        self.fail_work_popup()
        self.park_window(self.window)
        if self.app.isActive():
            self.app.deactivate()

    def park_window(self, window):
        """Order a window in off-screen without making it key or accepting input."""
        AppKit, Foundation = self.AppKit, self.Foundation
        window.setIgnoresMouseEvents_(True)
        window.setCollectionBehavior_(AppKit.NSWindowCollectionBehaviorTransient |
                                      AppKit.NSWindowCollectionBehaviorIgnoresCycle)
        window.setExcludedFromWindowsMenu_(True)
        # #931 review P1: drop keyboard focus first (ordering out resigns key status;
        # ordering back alone would not), so nothing the owner types reaches the page.
        window.makeFirstResponder_(None)
        window.orderOut_(None)
        window.setFrameOrigin_(Foundation.NSMakePoint(PARK_ORIGIN, PARK_ORIGIN))
        window.orderBack_(None)

    # -- plumbing ------------------------------------------------------------
    def presentation(self):
        return {'locale': self.locale, 'timezone': self.timezone, 'unsupported': list(self.unsupported_presentation)}

    def reply_navigation(self, ident, url, view=None):
        if ident not in self.pending:
            return
        layout = self.layout
        answered = False
        # The read never costs a page that loaded in time its answer: it ends before the op's own deadline.
        now = time.monotonic()
        deadline = getattr(self, 'expiry', {}).get(ident) or getattr(self, 'action_deadline', None)
        budget = PRESENTATION_READ_SECONDS
        if deadline is not None:
            budget = min(budget, deadline - now - PRESENTATION_READ_MARGIN)
        expires = now + budget

        def finish(value=None, error=None):
            nonlocal answered
            if answered or ident not in self.pending:
                return
            answered = True
            if error is not None or not isinstance(value, dict) or time.monotonic() >= expires:
                value = {}
            observed = {}
            for name in PRESENTATION_FIELDS:
                field = value.get(name)
                observed[name] = field if isinstance(field, str) and field else None
            self.reply(ident, url=url, layout=layout, presentation_observed=observed)

        if budget <= 0:
            return finish()
        self.AppHelper.callLater(budget, finish)
        try:
            self.run(PRESENTATION_SCRIPT, {}, finish, view=view)
        except Exception:
            finish()

    def reply(self, ident, ok=True, **fields):
        self.pending.pop(ident, None)
        self.emit({'id': ident, 'ok': ok, **fields})
        if getattr(self, '_step_ident', None) == ident:
            self._step_ident = None

    def fail(self, ident, code, **fields):
        self.reply(ident, False, error=code, **fields)

    def deadline(self, ident, seconds, on_timeout=None, observed=None):
        """Answer ``timeout`` if the op is still pending when its deadline passes.

        ``observed`` (#1496): what the timed-out step is known to have done, added to the answer.
        """
        self.failed_popup_origin = None
        self.action_popup_failures = []
        self.action_deadline = time.monotonic() + max(0.5, float(seconds))
        def expire():
            if ident in self.pending:
                self.fail_work_popup()
                popup_origin = getattr(self, 'failed_popup_origin', None)
                fields = {}
                if observed is not None:
                    try:
                        fields = observed()
                    except Exception:
                        fields = {}
                if on_timeout is not None:
                    try:
                        on_timeout()
                    except Exception:
                        pass
                if popup_origin:
                    fields['work_popup_origin'] = popup_origin
                    # This timeout delivers the hand-off; a later snapshot must not repeat it.
                    failures = getattr(self, 'action_popup_failures', [])
                    self.popup_results = [result for result in getattr(self, 'popup_results', [])
                                          if not any(result is failure for failure in failures)]
                self.fail(ident, 'timeout', **fields)
        self.pending[ident] = True
        self.AppHelper.callLater(max(0.5, float(seconds)), expire)

    def run(self, body, arguments, done, world=None, view=None):
        """Run ``body`` (returns a JSON string) in the client world (or ``world``); ``done(value_or_None, error_or_None)``.

        ``view``: another web view than the main one (a sign-in popup, #939).
        """
        def handler(result, error):
            if error is not None:
                done(None, 'script_failed')
                return
            try:
                done(json.loads(str(result)) if result is not None else None, None)
            except (TypeError, ValueError, UnicodeError):
                done(None, 'script_failed')
        (view or self.view).callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_(
            body, arguments or {}, None, world or self.world, handler)

    def settle_click(self, ident, finish, baseline=None):
        """After a click: wait, bounded, for any navigation it started to land, then for quiet (#736).

        ``finish(navigated)`` is called once; ``navigated`` is True when a
        main-frame navigation (a same-view new-window load included) started
        after the press, or after ``baseline`` (``(main_navigations, landed)``
        read before the action).
        """
        started_at = time.monotonic()
        navigations, landed = baseline or (self.main_navigations, self.landed)
        quiet_since = [None]

        def poll():
            if ident not in self.pending:
                return
            now = time.monotonic()
            if self.wait_work_popup():
                quiet_since[0] = None
                self.AppHelper.callLater(POLL_SECONDS, poll)
                return
            loading = bool(self.view.isLoading())
            if loading:
                quiet_since[0] = None
            elif quiet_since[0] is None:
                quiet_since[0] = now
            started = self.main_navigations > navigations
            quiet = None if quiet_since[0] is None else now - quiet_since[0]
            if click_settled(now - started_at, quiet, loading, started, self.landed > landed, self.deciding > 0):
                finish(started)
                return
            self.AppHelper.callLater(POLL_SECONDS, poll)
        self.AppHelper.callLater(POLL_SECONDS, poll)

    def settle(self, ident, finish):
        """Wait until no navigation is loading or being decided for a short quiet period, then ``finish``.

        #899 review P1: a pending policy decision (a form submission being
        checked) counts as not quiet, as it does for a click (``click_settled``),
        so a typing step never answers ``posted: False`` while its submit is
        still being decided.
        """
        quiet_since = [None]

        def poll():
            if ident not in self.pending:
                return
            if self.wait_work_popup() or self.view.isLoading() or self.deciding > 0:
                quiet_since[0] = None
            elif quiet_since[0] is None:
                quiet_since[0] = time.monotonic()
            elif time.monotonic() - quiet_since[0] >= SETTLE_QUIET_SECONDS:
                finish()
                return
            self.AppHelper.callLater(POLL_SECONDS, poll)
        self.AppHelper.callLater(POLL_SECONDS, poll)

    # -- the submit guard (#698) ----------------------------------------------
    def _install_guard_scripts(self):
        """The document-start scripts: the client-world guard (armed, or off while
        the owner's login window shows) and, only while armed, the page-world
        ``form.submit`` wrapper (a page's bot detection must not see it while the
        owner signs in, #700).  The phone platform holds in every state and every
        frame, the login window included (#13)."""
        WebKit = self.WebKit
        start = WebKit.WKUserScriptInjectionTimeAtDocumentStart
        self.controller.removeAllUserScripts()
        scripts = [(client_guard_user_script(self.guard_off, getattr(self,'self_set_writes',False)), self.world, True)]
        if not self.guard_off:
            scripts.append((PAGE_WRAP_USER_SCRIPT, self.page_world, True))
        scripts.append((PHONE_PLATFORM_USER_SCRIPT, self.page_world, False))
        if getattr(self, 'network_caps', False):
            from .browser_network_webkit import NETWORK_SCRIPT
            scripts.append((NETWORK_SCRIPT, self.page_world, False))
        for source, world, main_only in scripts:
            self.controller.addUserScript_(
                WebKit.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_inContentWorld_(
                    source, start, main_only, world))

    def live_network_view(self, view):
        return view is self.view or any(view is entry[0] for entry in self.popups)

    def enable_network_caps(self, *, redirects_held):
        enabled = getattr(self, 'network_caps', False)
        changed = redirects_held != getattr(self, 'network_redirects_held', False)
        self.network_caps, self.network_redirects_held = True, redirects_held
        if not enabled:
            self._install_guard_scripts()
        if not enabled or changed:
            self.push_network_state()

    def push_network_state(self, view=None):
        """The main frame and registered live child frames, including cross-origin frames."""
        from .browser_network_webkit import NETWORK_SCRIPT, NETWORK_STATE_SCRIPT

        views = [view] if view is not None else [self.view, *(entry[0] for entry in self.popups)]

        def push(target, frame, *, install=False):
            source = NETWORK_SCRIPT + '\n' if install and self.network_caps else ''
            target.callAsyncJavaScript_arguments_inFrame_inContentWorld_completionHandler_(
                source + NETWORK_STATE_SCRIPT, {'held': self.network_redirects_held}, frame, self.page_world, lambda *_: None)

        for target in views:
            push(target, None, install=True)
            for frame in self.network_frames.get(id(target), ()):
                push(target, frame)

    def receive_network_script(self, message, reply):
        from .browser_network import METHOD, request_identity

        view, body = message.webView(), message.body()
        if not self.live_network_view(view):
            return reply(None, 'Browser view closed')
        if body.get('frame') is True:
            frame = message.frameInfo()
            if not frame.isMainFrame():
                frames = self.network_frames.setdefault(id(view), [])
                # WKFrameInfo is a snapshot. Drop stale frame references as the list turns over.
                frames.append(frame)
                del frames[:-256]
            return reply('manual' if self.network_redirects_held else 'allow', None)
        url, method = body.get('url'), body.get('method')
        if (not isinstance(url, str) or len(url) > 16384 or not isinstance(method, str)
                or not METHOD.fullmatch(method) or method == 'GET'):
            return reply(None, 'Invalid browser write')
        if not self.network_caps:
            return reply('allow', None)
        digest = body.get('digest')
        exact = request_identity(url, method, digest if isinstance(digest, str) else None)
        self.network_cap_requests.check(
            url, lambda manual: reply('manual' if manual or self.network_redirects_held else 'allow', None),
            lambda: reply(None, 'Browser network write refused'), exact=exact, script=True,
            current=lambda: self.live_network_view(view))

    def check_network_navigation(self, view, request, url, method, proceed, refuse):
        from .browser_network import request_identity

        body = request.HTTPBody()
        # WKNavigationAction can omit the body even when the request has one.
        # In that case it can be refused but cannot be approved as an empty write.
        exact = request_identity(url, method, hashlib.sha256(bytes(body)).hexdigest()) if body is not None else None
        self.network_cap_requests.check(url, lambda _: proceed(), refuse, exact=exact,
                                        current=lambda: self.live_network_view(view))

    def handle_network_cap(self, command):
        op = command.get('op')
        if op == 'network_cap_decision':
            self.network_cap_requests.decide(command)
        elif op == 'network_cap_release':
            released = self.network_cap_requests.release(command.get('nonce'), command.get('approved'))
            self.reply(command.get('id'), released=released)
        else:
            return False
        return True

    def set_guard_off(self, off):
        """The owner's login window: the guard is off while it shows, for this page and the next ones."""
        self.guard_off = bool(off)
        self.held = None
        self._install_guard_scripts()
        self.run(GUARD_SWITCH_SCRIPT, {'off': self.guard_off}, lambda *_: None)

    def receive_press(self, record):
        """#103: the press guard's report of a step's press (client-world message handler).

        Read only when the page went away before ``VERIFY_CLICK_SCRIPT`` could answer:
        whether a click reached the step's target.
        """
        record = _press_record(record)
        if record is not None:
            self.press_seen = record

    def receive_cancelled(self, record):
        """A cancelled submit, reported by the client-world guard (message handler or a script result)."""
        record = _form_record(record)
        if record is not None and record['id'] not in self.reported:
            self.cancelled = record

    def take_cancelled(self, record=None):
        """The cancelled submit not yet reported, once; ``record`` is one a script just read."""
        if getattr(self, '_held_until', float('inf')) <= time.monotonic():
            self.held = None
        if record is not None:
            self.receive_cancelled(record)
        found, self.cancelled = self.cancelled, None
        if found is None:
            return None
        self.reported = (self.reported + [found['id']])[-64:]
        self.held = found
        self._held_until = time.monotonic() + 600 if found.get('payment') is False else float('inf')
        return {key: found[key] for key in ('dom', 'method', 'action', 'page', 'state', 'basis', 'payment', 'fieldNames')
                if key in found}

    def check_form_navigation(self, url, method, then, into_frame=False):
        """A form-submission navigation from or into the main frame while the guard is armed (#700).

        ``then(allowed)``; ``into_frame``: it goes into a subframe of the page.

        The page answers which of its payment forms that navigation submits
        (``FORM_NAVIGATION_SCRIPT``); a refused one is held and reported as a
        cancelled submit.  No answer in ``FORM_CHECK_SECONDS`` (or a script
        error) refuses a non-GET submission with nothing held, answered
        ``submit_refused``.  #619: the same unknown lets a GET submission (a
        search form) through to the destination check, but only during an AI
        step on a page the step saw with no payment field (``confirm_ok``):
        there the page's answer could only have been "no payment form", so the
        unknown changes nothing.  Outside a step, or on a page that shows a
        payment field, it is refused as before (Codex P1 on #626: fail-closed).
        """
        step = self.dialog_step if isinstance(getattr(self, 'dialog_step', None), dict) else {}
        get = str(method or 'GET').upper() == 'GET' and step.get('confirm_ok') is True
        answered = []
        self.deciding += 1   # a click waits for this decision (#736)
        self.report_step()

        def answer(allowed, record=None):
            if answered:
                return
            answered.append(True)
            self.deciding -= 1
            if not allowed:
                if isinstance(record, dict):
                    self.receive_cancelled(record)   # held: an approval of it can release it
                else:
                    self.refused_submits += 1        # nothing held: a typed refusal, never an approval request
            then(allowed)

        def done(value, error):
            page_answered = error is None and isinstance(value, dict)
            if page_answered and value.get('allow') is True:
                return answer(True)
            # A page that answered with a held form refuses it; no answer refuses only a non-GET post.
            answer(get and not page_answered, value.get('cancelled') if page_answered else None)
        try:
            self.run(FORM_NAVIGATION_SCRIPT, {'url': url, 'method': str(method or 'GET'), 'frame': into_frame is True}, done)
            self.AppHelper.callLater(FORM_CHECK_SECONDS, lambda: answered or answer(get))
        except Exception:
            # #1579 review: a check that could not start is a refusal; the pending count goes back down.
            if not answered:
                answered.append(True)
                self.deciding -= 1
                self.refused_submits += 1
            raise

    def end_step(self, done=None):
        """End a click/type step: the approval's allowance ends; ``done(cancelled record or None)``.

        A script error (the page navigated away) reads nothing from the page;
        a submit that page's guard cancelled still arrived through the handler.
        """
        # #937 review P2: a step's dialog rule ends with the step, a timed-out one included.
        self.dialog_step = None
        def ended(value, error):
            record = value.get('cancelled') if error is None and isinstance(value, dict) else None
            if record is not None:
                self.receive_cancelled(record)
            if done is not None:
                done(self.take_cancelled())
        self.run(STEP_END_SCRIPT, {}, ended)

    def report_step(self):
        """#791: flush the observation before a policy decision can let the step act."""
        ident = getattr(self, '_step_ident', None)
        if ident is not None:
            self.emit({'event': 'step', 'id': ident, **self.step_posted_field()})

    def step_posted_field(self):
        """#1496: ``posted`` of a click or typing step that timed out, as a finished step answers it.

        Whether the page started a non-GET form submission since the step began; a guard
        decision still pending counts as one (#899 review P1: unknown is not "none").
        """
        return {'posted': self.posted_submits > self.step_posted or self.deciding > 0}

    def finish_input(self, ident, blocked_before=None, error=None, navigated=False, cover=None, focused=None,
                     pressed=False):
        """Answer a click/type once its approval's allowance ended.

        A payment-form submit the guard cancelled answers ``approval_required``
        with its form (#698), before any other error; then ``error``; then a
        navigation the step caused that was blocked.  #103: an ``error`` after the
        native press reached the page (``pressed``) says so, with ``navigated`` and
        ``posted`` as a finished step answers them: its effect is unknown.
        """
        def answer(cancelled):
            if ident not in self.pending:
                if cancelled is not None and self.held is not None:
                    # Reported by the next snapshot, under the page's own hold id so
                    # an approval of it can still be released (#700 review).
                    self.cancelled = self.held
                return
            if cancelled is not None:
                return self.reply(ident, False, error='approval_required', form=cancelled)
            if error:
                seen = {'pressed': True, **({'navigated': True} if navigated else {}), **self.step_posted_field()} if pressed else {}
                return self.fail(ident, error, **({'cover': cover} if cover else {}), **({'focused': focused} if focused else {}),
                                 **seen)
            if self.refused_submits > self.step_refused:
                self.reported_refused = self.refused_submits
                return self.fail(ident, 'submit_refused')
            if blocked_before is not None and self.blocked > blocked_before:
                # #610: the press ran; whether it started a form post decides its effect, as on a timeout.
                # #615: the step answers why its navigation was refused, not always "private network".
                return self.fail(ident, self.blocked_reason or 'blocked_destination', **self.step_posted_field())
            dialogs = (step or {}).get('dialogs') or []
            app_link = (step or {}).get('app_link') is True
            # #899: whether the page started a non-GET form submission during this step; a decision
            # still pending when the step answers counts as one (review P1: unknown is not "none").
            self.reply(ident, **({'navigated': True} if navigated else {}), **({'dialogs': dialogs} if dialogs else {}),
                       **({'app_link': True} if app_link else {}), **self.step_posted_field())
        step, self.dialog_step = getattr(self, 'dialog_step', None), None
        self.end_step(answer)

    def note_authorization(self, url):
        """#636: count an allowed navigation that carries an OAuth 2.0 authorization request; its host only."""
        host = authorization_host(url)
        if host:
            self.authorization_count += 1
            self.authorizations = (self.authorizations + [host])[-AUTHORIZATIONS_KEPT:]

    # -- destinations ----------------------------------------------------------
    def decide(self, url, main_frame, decision):
        """Allow or refuse one navigation; ``decision(bool)`` may be called later (after DNS)."""
        scheme = str(urlsplit(url).scheme or '').lower() if url else ''
        if scheme == 'about' and url in ('about:blank', 'about:srcdoc'):
            return decision(True)
        if scheme in ('data', 'blob') and not main_frame:
            return decision(True)
        if scheme not in ('http', 'https'):
            return decision(False, 'unsupported_navigation')
        if main_frame and authorization_blocked(url, getattr(self, 'provider_sign_in_policy', {})):
            return decision(False, 'provider_sign_in_off')
        key = origin_key(url)
        if key in self.resolved:
            return decision(self.resolved[key] is None, self.resolved[key])
        answered = []
        # #736 review: a click waits while a main-frame decision is resolving
        # its destination, so a slow resolver is never mistaken for "no navigation".
        if main_frame:
            self.deciding += 1
            self.report_step()

        def answer(refusal):
            if answered:
                return
            answered.append(True)
            if main_frame:
                self.deciding -= 1
            # A slow resolver is unknown, not evidence of a private address.
            # Refuse this navigation but do not poison the origin cache (#615: nor with a failed check).
            if refusal not in ('destination_check_timeout', 'destination_check_failed'):
                self.resolved[key] = refusal
            # #1579: this runs later on the main loop, outside the delegate's own guard.
            try:
                decision(refusal is None, refusal)
            except Exception as exc:
                self.delegate_failed('navigation_answer', exc)
                try:
                    decision(False, 'destination_check_failed')
                except Exception:
                    pass

        def resolve():
            try:
                refusal = destination_refusal(url, self.allowed_origins, intranet=self.intranet)
            except Exception:
                refusal = 'destination_check_failed'   # #615: a fault is not a private address
            self.AppHelper.callAfter(answer, refusal)
        try:
            threading.Thread(target=resolve, name='agentos-browser-resolve', daemon=True).start()
            # A resolver that does not answer in time is a refusal (never a guess).
            self.AppHelper.callLater(RESOLVE_SECONDS, lambda: answered or answer('destination_check_timeout'))
        except Exception:
            # #1579 review: a check that could not start leaves no decision pending; the caller refuses.
            if not answered:
                answered.append(True)
                if main_frame:
                    self.deciding -= 1
            raise

    def delegate_failed(self, where, exc, answered=None):
        """#1579: a WebKit callback failed: tell the parent the place, the exception type and whether
        its navigation had already been answered (True), is now refused (False) or may have been
        answered before the failure (None).  Never a URL or page text; stderr is discarded by design."""
        self.emit({'event': 'delegate_error', 'where': str(where)[:40], 'error': type(exc).__name__[:60],
                   'answered': answered if isinstance(answered, bool) else None})

    def navigation_refused(self, main_frame, reason='blocked_destination'):
        if not main_frame:
            return
        if reason == 'unsupported_navigation' and self.navigation is None:
            # Policy cancellation keeps the document. Only explicit opens fail.
            step = getattr(self, 'dialog_step', None)
            if isinstance(step, dict):
                step['app_link'] = True
            return
        self.blocked += 1
        self.blocked_reason = reason
        if self.navigation is not None:
            ident, _ = self.navigation
            self.navigation = None
            if ident in self.pending:
                self.fail(ident, reason)

    # -- native input --------------------------------------------------------
    def press(self, x, y, view=None):
        """A native left click at viewport point (x, y): trusted, never needs the window shown.

        ``view``: the web view to press in (a sign-in popup, #939); the main one by default.
        Phone coordinates already use the frame's native view points. WebKit hit testing
        applies pageZoom and document scrolling; converting to CSS pixels here would apply them twice.
        """
        AppKit, Foundation = self.AppKit, self.Foundation
        view = view if view is not None else self.view
        window = view.window() if view is not self.view and view.window() is not None else self.window
        height = view.frame().size.height
        point = Foundation.NSMakePoint(float(x), float(height) - float(y))
        for kind, send in ((AppKit.NSEventTypeLeftMouseDown, view.mouseDown_),
                           (AppKit.NSEventTypeLeftMouseUp, view.mouseUp_)):
            event = AppKit.NSEvent.mouseEventWithType_location_modifierFlags_timestamp_windowNumber_context_eventNumber_clickCount_pressure_(
                kind, point, 0, AppKit.NSProcessInfo.processInfo().systemUptime(), window.windowNumber(), None, 0, 1, 1.0)
            send(event)

    def key(self, name, view=None):
        """A native key press (down and up) of one of ``REMOTE_KEYS`` in ``view`` (#939)."""
        AppKit, Foundation = self.AppKit, self.Foundation
        view = view if view is not None else self.view
        window = view.window() if view is not self.view and view.window() is not None else self.window
        characters, code = REMOTE_KEYS[name]
        for kind, send in ((AppKit.NSEventTypeKeyDown, view.keyDown_), (AppKit.NSEventTypeKeyUp, view.keyUp_)):
            event = AppKit.NSEvent.keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_characters_charactersIgnoringModifiers_isARepeat_keyCode_(
                kind, Foundation.NSMakePoint(0, 0), 0, AppKit.NSProcessInfo.processInfo().systemUptime(),
                window.windowNumber(), None, characters, characters, False, code)
            send(event)

    # -- ops -----------------------------------------------------------------
    def set_intranet(self, keys):
        """#209: the declared intranet keys of the latest command; a change forgets every judged origin."""
        keys = frozenset(str(key) for key in keys) if isinstance(keys, list) else frozenset()
        if keys != self.intranet:
            self.intranet = keys
            self.resolved.clear()

    def handle(self, command):
        ident = command.get('id')
        op = command.get('op')
        timeout = command.get('timeout') or 20
        try:
            if self.handle_network_cap(command):
                return
            if command.get('check_network_caps') is True and command.get('network_cap_exempt') is not True:
                self.enable_network_caps(redirects_held=command.get('network_redirects_held') is not False)
            if 'provider_sign_in_policy' in command:
                self.provider_sign_in_policy = command['provider_sign_in_policy']
            if 'intranet' in command:
                self.set_intranet(command['intranet'])
            method = getattr(self, 'op_' + str(op), None)
            if method is None:
                return self.fail(ident, 'unknown_op')
            method(ident, command, timeout)
        except Exception:
            self.fail(ident, 'worker_error')

    def op_navigate(self, ident, command, timeout, view=None):
        self.fail_work_popup()
        view = self.view if view is None else view
        layout = command.get('layout')
        if layout is None:
            layout = self.layout
        if layout not in LAYOUTS:
            return self.fail(ident, 'bad_layout')
        url = str(command.get('url') or '')
        if urlsplit(url).scheme not in ('http', 'https'):
            return self.fail(ident, 'bad_url')
        if layout != self.layout:
            for target in [self.view] + [entry[0] for entry in self.popups]:
                target.setCustomUserAgent_(user_agent_for(layout))
            if getattr(self, 'mobile_restore', None) is None:
                size = DESKTOP_SIZE if layout == 'desktop' else MOBILE_SIZE
                self.window.setContentSize_(self.Foundation.NSMakeSize(*size))
            self.layout = layout
        request = self.Foundation.NSURLRequest.requestWithURL_(self.Foundation.NSURL.URLWithString_(url))
        self.navigation_view = view
        self.deadline(ident, timeout, on_timeout=lambda: self.navigation_view.stopLoading())
        self.navigation = (ident, None)
        navigation = view.loadRequest_(request)
        if self.navigation is not None and self.navigation[0] == ident:
            self.navigation = (ident, navigation)

    def warm(self, then, seconds=WARM_SECONDS):
        """Load an empty document once, then ``then()`` (#5); bounded by ``seconds``.

        WebKit starts a view's content and network processes on its first load.
        That start counted against the first navigate op's deadline: with a
        short deadline (a nearly spent Work budget) on a busy Mac the requested
        page had not committed when the deadline stopped the load, so no
        document was left to read.  The empty document (``about:blank``, never
        a web page) and the in-memory store's (empty) record list start both
        processes before the worker reports ready.
        """
        finished = []

        def done():
            if finished:
                return
            finished.append(True)
            self.warming = None
            then()

        def loaded():
            self.warming = None
            try:
                self.store.fetchDataRecordsOfTypes_completionHandler_(
                    self.WebKit.WKWebsiteDataStore.allWebsiteDataTypes(), lambda records: done())
            except Exception:
                done()
        self.warming = (self.view.loadHTMLString_baseURL_('', None), loaded)
        self.AppHelper.callLater(max(0.5, float(seconds)), done)

    def navigation_finished(self, navigation, error=None):
        """Answer the navigate op only for the navigation it started (P3)."""
        warming = self.warming
        if warming is not None and navigation is not None and warming[0] is not None and (
                navigation is warming[0] or navigation.isEqual_(warming[0])):
            return warming[1]()
        if self.navigation is None:
            return
        ident, expected = self.navigation
        if expected is None or navigation is None or not (navigation is expected or navigation.isEqual_(expected)):
            return
        self.navigation = None
        if ident not in self.pending:
            return
        if error is not None:
            return self.fail(ident, navigation_error_code(error))
        def answer():
            view = getattr(self, 'navigation_view', self.view)
            url = view.URL()
            self.reply_navigation(ident, str(url.absoluteString()) if url else '', view=view)
        if getattr(self, 'work_popup', None):
            return self.settle(ident, answer)
        answer()

    def op_snapshot(self, ident, command, timeout):
        self.deadline(ident, timeout)

        def done(value, error):
            if error:
                return self.fail(ident, error)
            self.reply(ident, page=value)
        self._snapshot_page(ident, done)

    def _snapshot_page(self, ident, then):
        """The page state ``SNAPSHOT_SCRIPT`` reads, with what the guard did since the last report: ``then(page, error)``.

        Nothing happens once ``ident`` is no longer pending (its deadline answered):
        a cancelled submit or refused post stays to be reported by the next snapshot
        instead of being taken by an answer nobody receives (#11 review).
        """
        def done(value, error):
            if ident not in self.pending:
                return
            if error or not isinstance(value, dict):
                return then(None, error or 'script_failed')
            # #1849 review: each form's state (``formState`` with no submitter) leaves the worker only as its digest,
            # comparable with a held submit's ``basis``.
            for form in value.get('forms') or []:
                if isinstance(form, dict) and 'basis' in form:
                    form['basis'] = form_basis(form.get('basis'))
            # A payment-form submit cancelled since the last report (#698).
            cancelled = self.take_cancelled(value.pop('cancelled', None))
            if cancelled is not None:
                value['cancelled_submit'] = cancelled
            # A form post refused with nothing to hold since the last report (#758 item 9).
            if self.refused_submits > self.reported_refused:
                self.reported_refused = self.refused_submits
                value['refused_submit'] = True
            self.fail_work_popup()
            if getattr(self, 'popup_results', []):
                value['work_popup_results'] = self.popup_results
                self.popup_results = []
            then(value, None)
        self.run(SNAPSHOT_SCRIPT, {}, done)

    def op_settle(self, ident, command, timeout):
        """Wait, bounded, until the page's rendered content stops changing (#709).

        Client-rendered pages finish their navigation long before their
        content exists.  The probe measures only the length of the visible
        text and the element count; the page is settled once that measure and
        the loading state stayed unchanged for ``RENDER_QUIET_SECONDS`` with
        some text shown, and in any case after ``seconds`` (at most
        ``RENDER_SETTLE_SECONDS``).  Always answers ``ok`` with ``settled``;
        the snapshot that follows reads whatever the page shows then.
        """
        try:
            cap = float(command.get('seconds') or RENDER_SETTLE_SECONDS)
        except (TypeError, ValueError):
            cap = RENDER_SETTLE_SECONDS
        cap = max(0.0, min(cap, RENDER_SETTLE_SECONDS, float(timeout)))
        self.deadline(ident, cap + 2)
        started = time.monotonic()
        last, since = [None], [started]

        def measured(value, error):
            if ident not in self.pending:
                return
            now = time.monotonic()
            if self.wait_work_popup():
                last[0], since[0] = None, now
                self.AppHelper.callLater(POLL_SECONDS, lambda: self.run(RENDER_PROBE_SCRIPT, {}, measured))
                return
            measure = (value.get('text'), value.get('nodes'), value.get('ready')) \
                if error is None and isinstance(value, dict) else None
            if measure != last[0] or self.view.isLoading():
                last[0], since[0] = measure, now
            elif now - since[0] >= RENDER_QUIET_SECONDS and measure and isinstance(measure[0], int) and measure[0] > 0:
                return self.reply(ident, settled=True, waited=round(now - started, 2))
            if now - started >= cap:
                return self.reply(ident, settled=False, waited=round(now - started, 2))
            self.AppHelper.callLater(POLL_SECONDS * 2, lambda: self.run(RENDER_PROBE_SCRIPT, {}, measured))
        self.run(RENDER_PROBE_SCRIPT, {}, measured)

    def op_load_more(self, ident, command, timeout):
        """Scroll to the page's end up to ``rounds`` times, bounded, to load rows a list adds when scrolled (#11).

        Each round scrolls the document and its largest scrolling boxes to their
        end, then waits: a round that adds no element within
        ``LOAD_MORE_WAIT_SECONDS`` ends the request (``no_progress``); one that
        adds some waits until the page stayed quiet for ``RENDER_QUIET_SECONDS``.
        The request also ends at ``rounds`` (``bound``) or after ``seconds``
        (``time``).  A round whose added elements are all gone or textless once
        the page is quiet (a loading placeholder) is no progress either.
        The page state is captured before the navigation hold ends and rides
        along (``page``).  Answers the rounds run, why it stopped, how many added or rewritten
        elements were still shown with text, that text (bounded), and how many main-frame navigations the page started
        meanwhile, each cancelled.  No control is pressed and no input is sent:
        only the page's scroll positions change, and the read never leaves the page.
        A ``load_more_stop`` for this request ends it at its next probe (``stopped``, #244).
        """
        try:
            rounds = int(command.get('rounds'))
        except (TypeError, ValueError):
            return self.fail(ident, 'bad_rounds')
        if not 1 <= rounds <= LOAD_MORE_ROUNDS:
            return self.fail(ident, 'bad_rounds')
        try:
            cap = float(command.get('seconds') or LOAD_MORE_SECONDS)
        except (TypeError, ValueError):
            cap = LOAD_MORE_SECONDS
        cap = max(1.0, min(cap, LOAD_MORE_SECONDS, float(timeout) - 1.0))

        def expired():
            self.reading = False
            self.run(LOAD_MORE_COLLECT_SCRIPT, {'limit': 0, 'end': True}, lambda value, error: None)
        self.deadline(ident, cap + 2, on_timeout=expired)
        started = time.monotonic()
        state = {'round': 0, 'added': 0, 'kept': 0, 'last_kept': 0, 'texts': [], 'length': 0, 'capped': False}
        self.reading, self.read_navigations = True, 0

        def collect(end, then):
            """Keep the text of the rows noted since the last collection (bounded in total)."""
            def collected(value, error):
                value = value if error is None and isinstance(value, dict) else {}
                text = str(value.get('text') or '')
                if text and state['length'] < LOAD_MORE_TEXT_LIMIT:
                    state['texts'].append(text)
                    state['length'] += len(text) + 1
                state['added'] = max(state['added'], int(value.get('added') or 0))
                state['last_kept'] = int(value.get('kept') or 0)
                state['capped'] = state['capped'] or value.get('capped') is True
                state['kept'] += state['last_kept']
                then()
            self.run(LOAD_MORE_COLLECT_SCRIPT, {'limit': max(0, LOAD_MORE_TEXT_LIMIT - state['length']), 'end': end},
                     collected)

        def halted():
            return ident in self.stopping

        def finish(stopped):
            self.stopping.discard(ident)

            def captured(page, error):
                # #11 review: the page state is read while navigation is still held, so the read
                # returns the page it scrolled; the guard ends only after this snapshot.  Without
                # that page the read fails rather than reading again after the hold.
                self.reading = False
                if error or page is None:
                    return self.fail(ident, error or 'script_failed')
                self.reply(ident, rounds=state['round'], stopped=stopped, added=state['kept'],
                           text='\n'.join(state['texts'])[:LOAD_MORE_TEXT_LIMIT], navigation_refused=self.read_navigations,
                           capped=state['capped'], page=page)

            def released():
                # The deadline answered meanwhile: end the hold anyway.
                if ident not in self.pending:
                    self.reading = False
                    return
                self._snapshot_page(ident, captured)
            collect(True, released)

        def next_round():
            if ident not in self.pending:
                return
            if halted():
                return finish('stopped')
            if state['round'] >= rounds:
                return finish('bound')
            if time.monotonic() - started >= cap:
                return finish('time')
            state['round'] += 1
            self.run(LOAD_MORE_SCROLL_SCRIPT, {}, scrolled)

        def scrolled(value, error):
            if ident not in self.pending:
                return
            if halted():
                return finish('stopped')
            if error or not isinstance(value, dict):
                return finish('no_progress')
            began, base = time.monotonic(), state['added']
            last, since = [None], [began]

            def probed(value, error):
                if ident not in self.pending:
                    return
                if halted():
                    return finish('stopped')
                now = time.monotonic()
                value = value if error is None and isinstance(value, dict) else {}
                added = int(value.get('added') or 0)
                measure = (added, value.get('text'), value.get('nodes'))
                if measure != last[0] or self.view.isLoading():
                    last[0], since[0] = measure, now
                if now - started >= cap:
                    state['added'] = added
                    return finish('time')
                if added > base:
                    if now - since[0] >= RENDER_QUIET_SECONDS or now - began >= RENDER_SETTLE_SECONDS:
                        state['added'] = added
                        # Progress is rows still shown with text once the page is quiet (#11 review).
                        return collect(False, lambda: next_round() if state['last_kept'] else finish('no_progress'))
                elif now - began >= LOAD_MORE_WAIT_SECONDS:
                    return finish('no_progress')
                self.AppHelper.callLater(POLL_SECONDS * 2, lambda: self.run(LOAD_MORE_PROBE_SCRIPT, {}, probed))
            self.run(LOAD_MORE_PROBE_SCRIPT, {}, probed)

        def begun(value, error):
            if ident not in self.pending:
                self.reading = False
                return
            if error or not isinstance(value, dict):
                self.reading = False
                return self.fail(ident, 'script_failed')
            next_round()
        self.run(LOAD_MORE_BEGIN_SCRIPT, {'limit': LOAD_MORE_NODE_LIMIT}, begun)

    def op_load_more_stop(self, ident, command, timeout):
        """End the running ``load_more`` request ``target`` at its next probe: the owner stopped the Work (#244)."""
        target = command.get('target')
        if target in self.pending:
            self.stopping.add(target)
        self.reply(ident)

    def _locate(self, ident, command, then):
        index = command.get('index')
        expect = command.get('expect')
        tokens = [str(token) for token in command.get('tokens') or [] if isinstance(token, str)]
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            return self.fail(ident, 'bad_target')
        if not isinstance(expect, dict):
            return self.fail(ident, 'target_changed')   # never press an element nobody classified
        nonce = uuid.uuid4().hex
        self.press_seen = None   # #103: what the press guard reports of this step's press
        self.step_refused = self.refused_submits
        self.step_posted = self.posted_submits
        # #936: a page's own alert/confirm/prompt during this step is answered by its rule.
        # #174: with the step's own declared effect (absent or unknown confirms nothing).
        effect = command.get('effect')
        self.dialog_step = {'approved': command.get('dialog_approved') is True,
                            'confirm_ok': command.get('confirm_ok') is True,
                            'effect': effect if effect in CONFIRMING_EFFECTS else None, 'dialogs': []}
        self._step_ident = ident
        self.report_step()   # #791: before any page script or native input
        # Only a step the parent consumed an owner approval for may let a
        # payment-form submit through (#698); its allowance ends by itself even
        # if the step's end never reaches the page (#700 review).
        approved = command.get('approved') is True
        try:
            lasts = max(1.0, float(command.get('timeout') or 20)) + SUBMIT_WINDOW_SECONDS
        except (TypeError, ValueError):
            lasts = 20.0 + SUBMIT_WINDOW_SECONDS

        def located(value, error):
            if ident not in self.pending:
                return
            if error or not isinstance(value, dict):
                return self.finish_input(ident, error=error or 'script_failed')
            if value.get('error'):
                return self.finish_input(ident, error=value['error'], cover=value.get('cover'))
            then(value, nonce, expect, tokens)
        self.run(LOCATE_SCRIPT, {'index': index, 'expect': expect, 'tokens': tokens, 'nonce': nonce,
                                 'approved': approved, 'paymentSubmitScope': command.get('payment_submit_scope'),
                                 'lasts': int(lasts * 1000)}, located)

    def op_click(self, ident, command, timeout):
        self.deadline(ident, timeout, on_timeout=self.end_step, observed=self.step_posted_field)

        def click(point, nonce, expect, tokens):
            blocked_before = self.blocked
            self.press(point['x'], point['y'])

            def verified(value, error):
                if ident not in self.pending:
                    return
                if error is None and isinstance(value, dict) and value.get('error'):
                    return self.finish_input(ident, blocked_before, value['error'], cover=value.get('cover'),
                                             pressed=value.get('pressed') is True)
                # A script error (or a page that never held the press) means the press
                # already navigated away: the page and its guards are gone, which the
                # guards allowed.  #736: a navigation the press started (now or a moment
                # later) lands first.  #103: it was a click only if the guard reported
                # one on the target before the page went.
                confirmed = error is None and isinstance(value, dict) and not value.get('lost')
                seen = getattr(self, 'press_seen', None) or {}
                if not confirmed and seen.get('nonce') == nonce:
                    confirmed = seen['hit']
                self.settle_click(ident, lambda navigated: self.finish_input(
                    ident, blocked_before, None if confirmed else 'press_unconfirmed', navigated=navigated,
                    pressed=not confirmed))
            self.run(VERIFY_CLICK_SCRIPT, {'nonce': nonce}, verified)
        self._locate(ident, command, click)

    def op_type(self, ident, command, timeout):
        text = command.get('text')
        if not isinstance(text, str):
            return self.fail(ident, 'bad_text')
        self.deadline(ident, timeout, on_timeout=self.end_step, observed=self.step_posted_field)

        def focus(point, nonce, expect, tokens):
            if not point.get('editable'):
                return self.finish_input(ident, error='not_typable')
            blocked_before = self.blocked
            self.press(point['x'], point['y'])

            def inserted(value, error):
                if ident not in self.pending:
                    return
                if error or not isinstance(value, dict):
                    # #103: after the focusing press, a page that went away is a press of unknown effect.
                    return self.finish_input(ident, blocked_before, 'press_unconfirmed', pressed=True)
                if value.get('error'):
                    return self.finish_input(ident, blocked_before, value['error'], cover=value.get('cover'),
                                             focused=value.get('focused'), pressed=value.get('pressed') is True)
                self.settle(ident, lambda: self.finish_input(ident, blocked_before))
            self.AppHelper.callLater(FOCUS_SECONDS, lambda: self.run(
                INSERT_SCRIPT, {'nonce': nonce, 'expect': expect, 'tokens': tokens, 'text': text}, inserted))
        self._locate(ident, command, focus)

    def op_self_set_writes(self, ident, command, timeout):
        self.self_set_writes = command.get('enabled') is True
        self._install_guard_scripts()
        self.run(PRELUDE + 'state().selfSetWrites = enabled; return JSON.stringify({ok:true});',
                 {'enabled': self.self_set_writes}, lambda value,error: self.fail(ident,'browser_failed') if error else self.reply(ident))

    def op_release_submit(self, ident, command, timeout):
        """Release the held payment-form submit an owner approval covers exactly (#700).

        ``form`` must be the cancelled submit this worker last reported (form
        position, method, action, page and the digest of what it would send);
        the page then checks the same form would still send the same state
        and makes the submit again (``RELEASE_SCRIPT``).  Answers like a
        click: ``navigated``, or ``approval_required`` for another cancelled
        submit, or ``submit_changed``.
        """
        form = command.get('form') if isinstance(command.get('form'), dict) else {}
        if getattr(self, '_held_until', float('inf')) <= time.monotonic():
            self.held = None
        held = self.held
        if held is None or any(str(form.get(key)) != str(held.get(key)) for key in ('dom', 'method', 'action', 'page', 'state')):
            return self.fail(ident, 'submit_changed')
        self.held = None   # released at most once
        self.step_refused = self.refused_submits
        self.step_posted = self.posted_submits
        # #937 review P2: the owner approved exactly this submit, so its own confirmation may be answered.
        self.dialog_step = {'approved': True, 'confirm_ok': True, 'dialogs': []}
        self.deadline(ident, timeout, on_timeout=self.end_step, observed=self.step_posted_field)
        blocked_before, baseline = self.blocked, (self.main_navigations, self.landed)

        def released(value, error):
            if ident not in self.pending:
                return
            if error is None and isinstance(value, dict) and value.get('error'):
                return self.finish_input(ident, blocked_before, value['error'])
            # A script error here means the submit already navigated away.
            self.settle_click(ident, lambda navigated: self.finish_input(ident, blocked_before, navigated=navigated),
                              baseline)
        self.run(RELEASE_SCRIPT, {'id': held['id']}, released)

    def op_show(self, ident, command, timeout):
        self.fail_work_popup()
        url = command.get('url')
        self.login_return = (object(), url or (str(self.view.URL().absoluteString()) if self.view.URL() else None))
        # The owner signs in by hand: the guard is off while the window shows (#698).
        self.set_guard_off(True)
        self.owner_visible = True
        self.window.setIgnoresMouseEvents_(False)
        self.window.setCollectionBehavior_(self.AppKit.NSWindowCollectionBehaviorDefault)
        self.window.setExcludedFromWindowsMenu_(False)
        self.window.center()
        self.window.makeKeyAndOrderFront_(None)
        self.app.activateIgnoringOtherApps_(True)
        if url:
            return self.op_navigate(ident, command, timeout)
        self.reply(ident)

    def fail_work_popup(self):
        popup = getattr(self, 'work_popup', None)
        if popup:
            popup['needs_owner'] = True
            self.close_popup(view=popup['view'])

    def work_popup_allowed(self):
        """#696: whether the main page's site may keep a Work popup (``provider_sign_in_policy['popup_sites']``)."""
        from .browser_session import registrable_domain
        url = self.view.URL() if getattr(self, 'view', None) is not None else None
        host = _host(str(url.absoluteString())) if url is not None else ''
        sites = getattr(self, 'provider_sign_in_policy', {}).get('popup_sites', ())
        return bool(host) and registrable_domain(host) in sites

    def wait_work_popup(self):
        """Keep the action pending through the opener hand-back, within its existing deadline."""
        if not getattr(self, 'work_popup', None):
            return False
        # Leave enough of the action budget to settle and answer from the main document.
        if time.monotonic() >= getattr(self, 'action_deadline', 0) - 1.0:
            self.fail_work_popup()
            return False
        return True

    def work_popup_navigation(self, view, url, method, form, top, then):
        """Work-only popup policy. Native submissions fail closed, in every frame.

        No popup form enters the main document's approval/release path. In particular,
        an unwrapped submit from a fresh iframe cannot bypass the payment guard.
        """
        popup = getattr(self, 'work_popup', None)
        if not popup or popup['view'] is not view:
            return then(False)
        if top and self.hold_read_navigation():
            then(False)
            self.close_popup(view=view, record=False)
            return
        if top and urlsplit(url).scheme in ('data', 'blob'):
            then(False)
            self.fail_work_popup()
            return
        if form or str(method or 'GET').upper() != 'GET':
            then(False)
            self.fail_work_popup()
            return
        if authorization_blocked(url, getattr(self, 'provider_sign_in_policy', {})):
            then(False)
            self.fail_work_popup()
            if top:
                self.navigation_refused(True, 'provider_sign_in_off')   # told as in the main view
            return
        def checked(allowed, reason=None):
            if getattr(self, 'work_popup', None) is not popup:
                return then(False)
            if allowed and top and self.hold_read_navigation():
                then(False)
                self.close_popup(view=view, record=False)
                return
            if not allowed and top:
                # A refused popup destination is the step's refusal, as when it loaded in the main view.
                then(False)
                self.fail_work_popup()
                self.navigation_refused(True, reason or 'blocked_destination')
                return
            if allowed and top:
                host = authorization_host(url)
                protected = getattr(self, 'provider_sign_in_policy', {}).get('protected_hosts', ())
                if host in protected:
                    popup['hosts'].append(host)
                parts = urlsplit(url)
                if any(k == 'error' for k, _ in parse_qsl(parts.query + '&' + parts.fragment, keep_blank_values=True)):
                    popup['oauth_error'] = True
                self.note_authorization(url)
            then(allowed)
            if not allowed:
                self.fail_work_popup()
        self.decide(url, False, checked)

    def hold_read_navigation(self):
        """Apply the same main-document navigation hold at every entry point."""
        if getattr(self, 'reading', False):
            self.read_navigations += 1
            return True
        return False

    def work_popup_committed(self, view, navigation=None):
        popup = getattr(self, 'work_popup', None)
        if not popup or popup['view'] is not view:
            return
        url = str(view.URL().absoluteString()) if view.URL() else ''
        if _blank(view.URL()):
            return  # a reservation is decided by its first real navigation
        if not popup['hosts']:
            if self.hold_read_navigation():
                self.close_popup(view=view, record=False)
                return
            # Keep the committed document: replaying its request could consume a
            # single-use URL twice. The supplied configuration already carries
            # the main view's guard scripts, message handler and content worlds.
            old = self.view
            entry = next(entry for entry in self.popups if entry[0] is view)
            self.popups.remove(entry)
            getattr(self, 'network_frames', {}).pop(id(old), None)
            self.work_popup = None
            if getattr(self, 'navigation_view', None) is old:
                self.navigation_view = view
                if self.navigation is not None:
                    self.navigation = (self.navigation[0], navigation)
            old.setNavigationDelegate_(None)
            old.setUIDelegate_(None)
            old.stopLoading()
            self.view = view
            self.controller = view.configuration().userContentController()
            view.setNavigationDelegate_(self.delegate)
            view.setUIDelegate_(self.delegate)
            view.setCustomUserAgent_(user_agent_for(getattr(self, 'layout', 'mobile')))
            entry[1].setDelegate_(None)
            entry[1].orderOut_(None)
            entry[1].setContentView_(None)
            self.window.setContentView_(view)
            old.loadHTMLString_baseURL_('', None)
            self.last_frame = None
            self._remote_view = None
            self.login_return_pending = None
            self.main_navigations += 1
            try:
                self.phone_navigated(committed=False)
            except Exception:
                pass
            # Reuse commit bookkeeping (landed, hosts, title and phone state).
            self.delegate.webView_didCommitNavigation_(view, None)
        elif _host(url) in getattr(self, 'provider_sign_in_policy', {}).get('protected_hosts', ()):
            # Loading and quiet do not imply owner input: asynchronous hand-backs
            # keep their existing budget. Inspect controls without acting in this view.
            document = popup['document'] = object()
            def current_document():
                current = str(view.URL().absoluteString()) if view.URL() else ''
                return (getattr(self, 'work_popup', None) is popup
                        and popup.get('document') is document and current == url)
            def inspected(elements, error):
                if not current_document():
                    return
                from .browser_session import login_form_present, USERNAME_TYPES
                if not error and isinstance(elements, list) and (
                        login_form_present(elements, redirected=True)
                        or any((el.get('tag') == 'input' and el.get('type') in (USERNAME_TYPES | {'password'}))
                               or el.get('tag') in ('textarea', 'select') or el.get('editable')
                               or (el.get('form') is not None and el.get('tag') == 'input'
                                   and el.get('type') not in ('hidden', 'submit', 'button', 'reset', 'image'))
                               for el in elements)):
                    self.fail_work_popup()
                else:
                    self.AppHelper.callLater(SETTLE_QUIET_SECONDS, waiting)
            def waiting():
                if not current_document():
                    return
                self.run(POPUP_INPUT_SCRIPT, {}, inspected, view=view)
            self.AppHelper.callLater(SETTLE_QUIET_SECONDS, waiting)

    def open_popup(self, config):
        """#914/#696: a popup (``window.open``) in its own window while the owner signs in by hand.

        A social sign-in opens the provider in a popup and hands its result back
        to the page that opened it (``window.opener``).  Loading the popup in the
        login window itself destroyed that page, so the provider signed the owner
        in while the site never did.  The popup is a separate web view built from
        WebKit's own configuration (same data store, opener kept); its navigations
        pass the same destination check. Work candidates stay hidden until their
        first committed page decides whether to keep the opener or fold into the main view.
        """
        work = not (self.guard_off and self.owner_visible)
        if work and getattr(self, 'work_popup', None):
            return None  # at most one Work popup; nested windows cannot widen it
        AppKit, Foundation, WebKit = self.AppKit, self.Foundation, self.WebKit
        rect = Foundation.NSMakeRect(0, 0, WIDTH, HEIGHT)
        if getattr(self, 'network_caps', False):
            config.setUserContentController_(self.controller)
        view = WebKit.WKWebView.alloc().initWithFrame_configuration_(rect, config)
        delegate = _popup_delegate_class().alloc().init()
        delegate.worker = self
        delegate.main_at_open = self.main_navigations
        view.setNavigationDelegate_(delegate)
        view.setUIDelegate_(delegate)
        try:
            view.setCustomUserAgent_(user_agent_for(getattr(self, 'layout', 'mobile')))   # #572: match the page
        except Exception:
            pass
        style = (AppKit.NSWindowStyleMaskTitled | AppKit.NSWindowStyleMaskClosable | AppKit.NSWindowStyleMaskResizable)
        window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(rect, style, AppKit.NSBackingStoreBuffered, False)
        window.setContentView_(view)
        window.setReleasedWhenClosed_(False)
        window.setDelegate_(delegate)
        window.setTitle_('Still · 로그인')
        if work:
            try:
                view._setWindowOcclusionDetectionEnabled_(False)
            except Exception:
                pass
            self.park_window(window)
            self.work_popup = {'view': view, 'origin': str(self.view.URL().absoluteString()) if self.view.URL() else '',
                               'hosts': [], 'oauth_error': False, 'needs_owner': False}
            popup = self.work_popup
            remaining = max(0, getattr(self, 'action_deadline', time.monotonic() + 20) - time.monotonic() - 1)
            self.AppHelper.callLater(min(20, remaining), lambda: self.fail_work_popup() if getattr(self, 'work_popup', None) is popup else None)
        else:
            window.center()
            window.makeKeyAndOrderFront_(None)
        self.popups.append((view, window, delegate))
        if getattr(self, 'network_caps', False):
            self.push_network_state(view)
        return view

    def close_popup(self, view=None, window=None, record=True):
        """Close one popup (by its view or window), or every popup when neither is given."""
        for entry in list(self.popups):
            if (view is None and window is None) or entry[0] is view or entry[1] is window:
                self.popups.remove(entry)
                getattr(self, 'network_frames', {}).pop(id(entry[0]), None)
                popup = getattr(self, 'work_popup', None)
                if popup and popup['view'] is entry[0]:
                    self.work_popup = None
                    if record:
                        results = getattr(self, 'popup_results', [])
                        result = {k: v for k, v in popup.items() if k not in ('view', 'document')}
                        self.popup_results = (results + [result])[-8:]
                        if (popup.get('needs_owner') or popup.get('oauth_error')) and getattr(self, 'pending', {}):
                            self.failed_popup_origin = popup['origin']
                            self.action_popup_failures = getattr(self, 'action_popup_failures', []) + [result]
                # Detach before blanking: a removed view's policy must not cancel teardown.
                entry[0].setNavigationDelegate_(None)
                entry[0].setUIDelegate_(None)
                entry[0].stopLoading()
                entry[1].orderOut_(None)
                # Tear down the closed document so hidden scripts cannot keep running.
                entry[0].loadHTMLString_baseURL_('', None)

    def return_from_login(self, delay=0):
        """Only the latest start may return, and a later main navigation wins."""
        reference = getattr(self, 'login_return', None)
        baseline = self.main_navigations
        pending = self.login_return_pending = object()
        def finish():
            if (not self.owner_visible or not reference or not reference[1] or self.login_return is not reference
                    or self.login_return_pending is not pending or self.main_navigations != baseline):
                return
            self.login_return_pending = None
            self.login_return = None
            request = self.Foundation.NSURLRequest.requestWithURL_(self.Foundation.NSURL.URLWithString_(reference[1]))
            self.view.loadRequest_(request)
        if delay:
            self.AppHelper.callLater(delay, finish)
        else:
            finish()

    def op_hide(self, ident, command, timeout):
        self.fail_work_popup()
        self.end_remote()
        self.close_popup()
        self.owner_visible = False
        self.park()
        self.set_guard_off(False)
        self.reply(ident)

    def window_closed_by_owner(self):
        self.fail_work_popup()
        self.end_remote()
        self.close_popup()
        self.owner_visible = False
        self.park()
        self.set_guard_off(False)
        self.emit({'event': 'hidden'})

    # -- the phone's view of the login window (#939) ------------------------------
    # Allowed only while the owner's login window shows (``op_show``); a parked
    # window answers ``not_shown``.  Nothing here reads the page's content: a
    # tap, a key or text goes in, an image and the focused element's kind
    # (#293, never its value) come out.  The frontmost view is a sign-in
    # popup when one is open (#914), else the main view.

    def front_view(self):
        return self.popups[-1][0] if self.popups else self.view

    def _remote_allowed(self, ident):
        if not self.owner_visible:
            self.fail(ident, 'not_shown')
            return False
        return True

    def remote_view(self):
        """The current native view and its opaque frame identity."""
        view = self.front_view()
        current = getattr(self, '_remote_view', None)
        if current is None or current[0] is not view:
            current = self._remote_view = (view, uuid.uuid4().hex)
        return current

    def _remote_input_allowed(self, ident, command):
        if not self._remote_allowed(ident):
            return False
        if command.get('view_id') != self.remote_view()[1]:
            self.fail(ident, 'stale_view')
            return False
        return True

    def op_frame(self, ident, command, timeout):
        """A JPEG of the frontmost login view (base64), that view's size in points, and what kind of
        element has focus in it (``REMOTE_FOCUS_SCRIPT``, #293)."""
        if not self._remote_allowed(ident):
            return
        view, view_id = self.remote_view()
        held = self.held_dialog
        last = getattr(self, 'last_frame', None)
        if held is not None and last is not None and last[4] == view_id:
            # A page waiting on its own dialog renders nothing until it is answered, so a
            # snapshot would never complete: the phone gets the last frame and the question.
            # Its scripts are blocked too, so no focus is asked: nothing can be typed now.
            return self.reply(ident, jpeg=last[0], width=last[1], height=last[2],
                              dialog={'kind': held['kind'], 'text': held['text']}, focus=None, fields=[], links=last[3],
                              view_id=view_id, layout=getattr(self, 'layout', 'mobile'))
        size = view.frame().size
        width, height = float(size.width), float(size.height)
        config = self.WebKit.WKSnapshotConfiguration.alloc().init()
        # #596: a page zoomed out to fit is drawn at its layout width, so its text stays legible on the phone.
        config.setSnapshotWidth_(min(FRAME_MAX_WIDTH, width / self.page_zoom(view)))
        config.setAfterScreenUpdates_(True)
        self.deadline(ident, timeout)

        def done(image, error):
            if ident not in self.pending:
                return
            if self.remote_view() != (view, view_id):
                return self.fail(ident, 'stale_view')
            data = _jpeg_bytes(self.AppKit, image) if error is None and image is not None else None
            if data is None:
                return self.fail(ident, 'frame_failed')
            encoded = base64.b64encode(data).decode('ascii')
            links = self.frame_links(data)
            self.last_frame = (encoded, width, height, links, view_id)

            def focused(value, error):
                if ident not in self.pending:
                    return
                if self.remote_view() != (view, view_id):
                    return self.fail(ident, 'stale_view')
                answer = value if error is None and isinstance(value, dict) else {}
                kind = answer.get('focus')
                held = self.held_dialog
                dialog = {'kind': held['kind'], 'text': held['text']} if held is not None else None
                self.reply(ident, jpeg=encoded, width=width, height=height, dialog=dialog,
                           focus=kind if kind in REMOTE_FOCUS_KINDS else None, fields=remote_fields(answer.get('fields')),
                           links=links, view_id=view_id, layout=getattr(self, 'layout', 'mobile'))
                self.fit_phone_page()   # #254: the next frame shows a wide page whole
            if self.held_dialog is not None:
                return focused(None, 'held')
            self.run(REMOTE_FOCUS_SCRIPT, {}, focused, view=view)
        view.takeSnapshotWithConfiguration_completionHandler_(config, done)

    def frame_links(self, data):
        """#596: the links of the QR codes in a phone frame (``qr_links``), read again only when the image
        changed; none outside a phone session.  Neither the image nor its codes are kept beyond the last one."""
        if not getattr(self, 'remote', False):
            return []
        digest = hashlib.sha256(data).digest()
        cached = getattr(self, 'qr_cache', None)
        if cached is not None and cached[0] == digest:
            return list(cached[1])
        links = qr_links(read_qr_codes(self.Foundation, data))
        self.qr_cache = (digest, links)
        return list(links)

    def op_remote_tap(self, ident, command, timeout):
        """A native press at ``(x, y)`` in view points of the frontmost view."""
        if not self._remote_input_allowed(ident, command):
            return
        view = self.front_view()
        size = view.frame().size
        try:
            x, y = float(command.get('x')), float(command.get('y'))
        except (TypeError, ValueError):
            return self.fail(ident, 'bad_point')
        if not (0 <= x <= float(size.width) and 0 <= y <= float(size.height)):
            return self.fail(ident, 'bad_point')
        self.phone_focus = True   # owner input cancels pending and future automatic framing
        self.press(x, y, view)
        self.reply(ident)

    def op_remote_text(self, ident, command, timeout):
        """Insert ``text`` into the element the page has focused: the ``insertText`` path
        ``op_type`` uses, then the native text-input path when nothing in the main frame
        has focus (a field inside a frame).  ``replace`` (#602) selects the field's content first,
        in the main frame only.  The text is never kept or echoed."""
        if not self._remote_input_allowed(ident, command):
            return
        text = command.get('text')
        if not isinstance(text, str) or not text:
            return self.fail(ident, 'bad_text')
        view = self.front_view()
        self.deadline(ident, timeout)

        def inserted(value, error):
            if ident not in self.pending:
                return
            if not self._remote_input_allowed(ident, command):
                return
            if error is None and isinstance(value, dict) and value.get('ok'):
                return self.reply(ident)
            try:
                view.insertText_replacementRange_(text, self.Foundation.NSMakeRange(self.Foundation.NSNotFound, 0))
            except Exception:
                return self.fail(ident, (value or {}).get('error') if error is None and isinstance(value, dict) else 'not_typable')
            self.reply(ident)
        self.run(REMOTE_INSERT_SCRIPT, {'text': text, 'replace': command.get('replace') is True}, inserted, view=view)

    def op_remote_key(self, ident, command, timeout):
        if not self._remote_input_allowed(ident, command):
            return
        name = command.get('key')
        if name not in REMOTE_KEYS:
            return self.fail(ident, 'bad_key')
        self.key(name, self.front_view())
        self.reply(ident)

    def op_remote_nav(self, ident, command, timeout):
        if not self._remote_input_allowed(ident, command):
            return
        action = command.get('action')
        if action not in REMOTE_NAV_ACTIONS:
            return self.fail(ident, 'bad_action')
        view = self.front_view()
        if action == 'back':
            view.goBack()
        else:
            view.reload()
        self.reply(ident)

    def op_remote_bind(self, ident, command, timeout):
        """Default to mobile once per login window, only when the phone actually binds."""
        if not self._remote_allowed(ident):
            return
        if getattr(self, 'phone_bound', False):
            return self.reply(ident)
        self.phone_bound = True
        if self.layout != 'mobile':
            return self.reload_layout(ident, 'mobile', timeout)
        self.reply(ident)

    def op_remote_layout(self, ident, command, timeout):
        if not self._remote_input_allowed(ident, command):
            return
        layout = command.get('layout')
        if not isinstance(layout, str) or layout not in LAYOUTS:
            return self.fail(ident, 'bad_layout')
        return self.reload_layout(ident, layout, timeout)

    def reload_layout(self, ident, layout, timeout):
        # Reuse navigation's UA/size selection on the same view and cookie store.
        view = self.front_view()
        url = str(view.URL().absoluteString()) if view.URL() else ''
        self.phone_navigated()   # #707: this reload starts a new page's centring
        return self.op_navigate(ident, {'url': url, 'layout': layout}, timeout, view=view)

    def op_remote_begin(self, ident, command, timeout):
        """A phone session starts: page dialogs are held for its answer (``hold_dialog``)."""
        if not self._remote_allowed(ident):
            return
        self.remote = True
        try:
            self.enter_mobile()
        except Exception:
            pass   # the desktop page still works from the phone, only smaller
        self.reply(ident)

    def enter_mobile(self):
        """#955: phone-sized for the phone session; keep the selected user agent (#572)."""
        if getattr(self, 'mobile_restore', None) is not None:
            return
        # #956 review: the whole frame (origin and title bar included) is restored as it was.
        self.mobile_restore = self.window.frame()
        self.phone_fit = None
        self.phone_focus = False
        self.phone_page = object()
        self.window.setContentSize_(self.Foundation.NSMakeSize(*MOBILE_SIZE))
        if self.owner_visible:
            self.window.center()

    def leave_mobile(self):
        """Restore the pre-phone frame; keep the selected user agent (#572)."""
        restore = getattr(self, 'mobile_restore', None)
        if restore is None:
            return
        self.mobile_restore = None
        self.phone_fit = None
        self.set_page_zoom(1.0)
        self.window.setFrame_display_(restore, True)

    def page_zoom(self, view=None):
        """#596: the page zoom of ``view`` (the main view by default); 1 when it cannot say."""
        try:
            zoom = float((view or self.view).pageZoom())
        except Exception:
            return 1.0
        return zoom if math.isfinite(zoom) and zoom > 0 else 1.0

    def set_page_zoom(self, zoom):
        """#596: zoom the main view's page (WKWebView ``pageZoom``, macOS 11+): its layout viewport becomes
        ``1 / zoom`` times as wide while the window keeps its phone size."""
        try:
            if self.page_zoom() != zoom:
                self.view.setPageZoom_(float(zoom))
        except Exception:
            pass

    def fit_phone_page(self):
        """#254/#596: in a phone session, a main-view page laid out wider than the window is zoomed out
        to fit it (``phone_fit_zoom``).  Asked after each phone frame, so a page that becomes wide once
        its scripts ran is caught too. A bounded control region is enlarged and centred once
        (#707), then owner input wins. ``phone_navigated`` starts each new page at zoom 1."""
        if not (getattr(self, 'remote', False) and self.owner_visible) or getattr(self, 'mobile_restore', None) is None:
            return
        if self.held_dialog is not None or self.front_view() is not self.view:
            return   # a page blocked on its dialog runs no script; a sign-in popup keeps its own window
        if getattr(self, 'phone_focus', False) or self.view.isLoading():
            return
        page = getattr(self, 'phone_page', None)
        fitted = getattr(self, 'phone_fit', None)
        if fitted == 'phone':
            return   # this page's overflow follows the window: kept phone-sized until the next page
        if fitted == 'loading':
            if self.view.isLoading():
                return   # the page being left is not measured; the next one is, once it loads
            fitted = self.phone_fit = None   # it never committed (or stayed in the same document)

        def measured(value, error):
            if error is not None or not isinstance(value, dict) or not self.remote or not self.owner_visible:
                return
            if (getattr(self, 'mobile_restore', None) is None or getattr(self, 'phone_fit', None) != fitted
                    or getattr(self, 'phone_page', None) is not page or getattr(self, 'phone_focus', False)):
                return   # the session ended or a new page started while this was measured
            try:
                if value.get('interacted'):
                    self.phone_focus = True
                    return
                zoom, centre = phone_region_target(value, self.page_zoom(), fitted)
            except Exception:
                return
            if zoom == 'phone':
                self.phone_fit = 'phone'
                self.set_page_zoom(1.0)
            elif zoom is not None:
                self.phone_fit = float(value['page'])
                self.set_page_zoom(zoom)
                if centre is not None:
                    self.phone_focus = True   # exactly once; later frames cannot undo owner scrolling
                    self.run(PHONE_CENTER_SCRIPT, {'x': centre[0], 'y': centre[1],
                             'beforeX': value.get('scrollX', 0), 'beforeY': value.get('scrollY', 0)},
                             lambda value, error: None)
        self.run(PAGE_WIDTH_SCRIPT, {}, measured)

    def phone_navigated(self, committed=True):
        """#254: a main-view, main-frame navigation was allowed (``committed`` False) or committed.

        In a phone session the next page starts at zoom 1 (the phone width): the zoom is reset when the
        navigation is allowed, before the next document's scripts can read a widened viewport, and
        the page is measured again once that document committed (or the load ended without one)."""
        self.phone_focus = False
        self.phone_page = object()
        fitted, self.phone_fit = getattr(self, 'phone_fit', None), (None if committed else 'loading')
        if isinstance(fitted, float) and getattr(self, 'mobile_restore', None) is not None:
            self.set_page_zoom(1.0)

    def op_remote_end(self, ident, command, timeout):
        self.end_remote()
        self.reply(ident)

    def op_remote_dialog(self, ident, command, timeout):
        """The phone's answer to the held page dialog: ``answer`` is ``ok`` or ``cancel``."""
        if not self._remote_allowed(ident):
            return
        answer = command.get('answer')
        if answer not in ('ok', 'cancel'):
            return self.fail(ident, 'bad_answer')
        self.reply(ident, answered=self.answer_dialog(answer == 'ok'))

    def op_state(self, ident, command, timeout):
        # #765: ``navigations`` is a count of main-frame navigations (never a URL).
        # #636: ``authorizations`` the hosts of OAuth 2.0 authorization requests (never a query value).
        self.reply(ident, visible=bool(self.owner_visible), navigations=self.landed,
                   authorizations=list(self.authorizations), authorization_count=self.authorization_count)

    def _all_types(self):
        return self.WebKit.WKWebsiteDataStore.allWebsiteDataTypes()

    def _records(self, types, done):
        self.store.fetchDataRecordsOfTypes_completionHandler_(types, lambda records: done(list(records or [])))

    def op_cookies_export(self, ident, command, timeout):
        """Every cookie of the in-memory store, grouped by WebKit's per-site record name."""
        self.deadline(ident, timeout)

        def with_records(records):
            sites = {str(record.displayName()).lower() for record in records if record.displayName()}

            def with_cookies(cookies):
                if ident not in self.pending:
                    return
                grouped = {}
                for cookie in cookies or []:
                    row = _cookie_row(cookie)
                    grouped.setdefault(site_of(row['domain'], sites), []).append(row)
                self.reply(ident, sites=grouped, hosts=sorted(self.hosts))
            self.store.httpCookieStore().getAllCookies_(with_cookies)
        self._records(self.Foundation.NSSet.setWithObject_(self.WebKit.WKWebsiteDataTypeCookies), with_records)

    def op_cookies_import(self, ident, command, timeout):
        rows = [row for row in command.get('cookies') or [] if isinstance(row, dict)]
        self.deadline(ident, timeout)
        cookies = [cookie for cookie in (_cookie_object(self.Foundation, row) for row in rows) if cookie is not None]
        if not cookies:
            return self.reply(ident, imported=0)
        remaining = [len(cookies)]

        def one_done():
            remaining[0] -= 1
            if remaining[0] == 0 and ident in self.pending:
                self.reply(ident, imported=len(cookies))
        store = self.store.httpCookieStore()
        for cookie in cookies:
            store.setCookie_completionHandler_(cookie, one_done)

    def op_cookies_delete(self, ident, command, timeout):
        """Remove every kind of website data of one site (WebKit's own per-site records), then any cookie of it."""
        site = str(command.get('site') or '').lower()
        if not site:
            return self.fail(ident, 'bad_site')
        self.deadline(ident, timeout)
        types = self._all_types()

        def with_records(records):
            matched = [record for record in records if str(record.displayName() or '').lower() == site]

            def then_cookies():
                def with_cookies(cookies):
                    hits = [cookie for cookie in cookies or [] if site_of(str(cookie.domain()), {site}) == site]
                    if not hits:
                        return self.reply(ident, deleted=len(matched))
                    remaining = [len(hits)]

                    def one_done():
                        remaining[0] -= 1
                        if remaining[0] == 0 and ident in self.pending:
                            self.reply(ident, deleted=len(matched) + len(hits))
                    for cookie in hits:
                        self.store.httpCookieStore().deleteCookie_completionHandler_(cookie, one_done)
                self.store.httpCookieStore().getAllCookies_(with_cookies)
            if matched:
                self.store.removeDataOfTypes_forDataRecords_completionHandler_(types, matched, then_cookies)
            else:
                then_cookies()
        self._records(types, with_records)

    def op_cookies_clear(self, ident, command, timeout):
        self.deadline(ident, timeout)
        self.store.removeDataOfTypes_modifiedSince_completionHandler_(
            self._all_types(), self.Foundation.NSDate.distantPast(), lambda: self.reply(ident))

    def op_quit(self, ident, command, timeout):
        self.fail_work_popup()
        self.close_popup()
        self.reply(ident)
        self.AppHelper.stopEventLoop()


def _answer_dialog_handler(kind, handler, ok):
    """Call a WebKit dialog completion handler the way its kind expects, once and never raising."""
    try:
        if kind == 'confirm':
            handler(bool(ok))
        elif kind == 'prompt':
            handler(None)
        else:
            handler()
    except Exception:
        pass


def _jpeg_bytes(AppKit, image, quality=FRAME_JPEG_QUALITY):
    """JPEG bytes of an ``NSImage`` snapshot, or None.  The bytes leave the worker once and are never kept (#939)."""
    try:
        tiff = image.TIFFRepresentation()
        rep = AppKit.NSBitmapImageRep.imageRepWithData_(tiff) if tiff is not None else None
        data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypeJPEG,
                                                       {AppKit.NSImageCompressionFactor: float(quality)}) if rep is not None else None
        return bytes(data) if data is not None and len(data) else None
    except Exception:
        return None


def _press_record(value):
    """#103: the press guard's report ``{press: nonce, hit}``, from page data, or None."""
    try:
        get = value.get if isinstance(value, dict) else value.objectForKey_
        nonce = get('press')
        if not isinstance(nonce, str) or not nonce:
            return None
        return {'nonce': str(nonce)[:64], 'hit': bool(get('hit'))}
    except Exception:
        return None


def form_basis(text):
    """#1849 review: the digest of a form's state with no submitter (``formState(form, null)``).

    A snapshot's form and a held submit carry it, so the session can tell whether the submit the worker held is the
    form, in the state, of the press the owner approved; the values themselves stop inside the worker.
    """
    return hashlib.sha256(str(text or '').encode('utf-8', 'replace')).hexdigest()


def _form_record(value):
    """A cancelled submit's form, from page data, or None.

    ``{id, dom, method, action, page, state, basis}`` of bounded plain values (``basis``: ``form_basis``).
    ``state`` is the SHA-256 of what the submit would have sent (#700); the
    field values themselves stop here, inside the worker.
    """
    try:
        get = value.get if isinstance(value, dict) else value.objectForKey_
        dom, method, action, ident = get('dom'), get('method'), get('action'), get('id')
        page, state, basis = get('page'), get('state'), get('basis')
        return {'id': str(ident or '')[:64] or uuid.uuid4().hex, 'dom': int(dom) if dom is not None else -1,
                'method': str(method or '')[:16], 'action': str(action or '')[:2000], 'page': str(page or '')[:2000],
                'state': hashlib.sha256(str(state or '').encode('utf-8', 'replace')).hexdigest(),
                **({'basis': form_basis(basis)} if basis is not None else {}),
                **({'payment': get('payment'), 'fieldNames': [str(name)[:200] for name in (get('fieldNames') or [])[:100]]}
                   if isinstance(get('payment'),bool) else {})}
    except Exception:
        return None


def _cookie_row(cookie):
    expires = cookie.expiresDate()
    same_site = None
    try:
        same_site = cookie.sameSitePolicy()
    except AttributeError:
        same_site = None
    return {'name': str(cookie.name()), 'value': str(cookie.value()), 'domain': str(cookie.domain()),
            'path': str(cookie.path() or '/'), 'expires': float(expires.timeIntervalSince1970()) if expires is not None else None,
            'secure': bool(cookie.isSecure()), 'http_only': bool(cookie.isHTTPOnly()),
            'same_site': str(same_site) if same_site else None}


def _cookie_object(Foundation, row):
    """An ``NSHTTPCookie`` from a jar row, or None when the row is unusable or expired."""
    try:
        name, value, domain = str(row['name']), str(row['value']), str(row['domain'])
    except (KeyError, TypeError):
        return None
    expires = row.get('expires')
    if isinstance(expires, (int, float)) and expires <= time.time():
        return None
    properties = {Foundation.NSHTTPCookieName: name, Foundation.NSHTTPCookieValue: value,
                  Foundation.NSHTTPCookieDomain: domain, Foundation.NSHTTPCookiePath: str(row.get('path') or '/')}
    if isinstance(expires, (int, float)):
        properties[Foundation.NSHTTPCookieExpires] = Foundation.NSDate.dateWithTimeIntervalSince1970_(float(expires))
    if row.get('secure'):
        properties[Foundation.NSHTTPCookieSecure] = 'TRUE'
    if row.get('http_only'):
        properties['HttpOnly'] = 'TRUE'
    if row.get('same_site') and hasattr(Foundation, 'NSHTTPCookieSameSitePolicy'):
        properties[Foundation.NSHTTPCookieSameSitePolicy] = str(row['same_site'])
    return Foundation.NSHTTPCookie.cookieWithProperties_(properties)


_DELEGATE = []
_POPUP_DELEGATE = []


def _blank(url):
    """``window.open('')`` / ``window.open('about:blank')``: a popup reserved before its address is set (#915 review)."""
    if url is None:
        return True
    text = str(url.absoluteString() or '')
    return text in ('', 'about:blank')


def guarded_policy(worker, where, handler, cancel, body):
    """#1579: run one navigation-policy decision so it answers WebKit exactly once and never raises into it.

    An exception in a PyObjC delegate becomes an Objective-C exception nothing catches, and ``abort()``
    ends the whole worker (live 2026-10-17: the owner's login window vanished while they signed in).
    ``body(answer)`` decides; any exception refuses that one navigation and is reported by type only.
    """
    answered = []

    def answer(policy):
        if not answered:
            answered.append(policy)
            handler(policy)

    try:
        body(answer)
    except Exception as exc:
        try:
            worker.delegate_failed(where, exc, answered=bool(answered))
        except Exception:
            pass
        answer(cancel)


def _popup_delegate_class():
    """#914/#696: owner popup navigation and bounded, non-interactive Work popup policy."""
    if _POPUP_DELEGATE:
        return _POPUP_DELEGATE[0]
    import Foundation
    import WebKit
    import objc

    class AgentOSPopupDelegate(Foundation.NSObject):
        worker = objc.ivar()

        def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, handler):
            worker = self.worker

            def body(handler):
                request = action.request()
                url = str(request.URL().absoluteString()) if request is not None and request.URL() is not None else ''
                frame = action.targetFrame()
                top = frame is None or bool(frame.isMainFrame())
                work = not (worker.guard_off and worker.owner_visible)
                caps = getattr(worker, 'network_caps', False)
                method = str(request.HTTPMethod() or 'GET') if request is not None and (work or caps) else 'GET'

                def proceed():
                    if work:
                        kind = action.navigationType()
                        form = kind in (WebKit.WKNavigationTypeFormSubmitted, WebKit.WKNavigationTypeFormResubmitted)
                        return worker.work_popup_navigation(view, url, method, form, top, lambda allowed: handler(
                            WebKit.WKNavigationActionPolicyAllow if allowed else WebKit.WKNavigationActionPolicyCancel))
                    if top and str(urlsplit(url).scheme or '').lower() in ('data', 'blob'):
                        return handler(WebKit.WKNavigationActionPolicyCancel)
                    # main_frame=False: a popup's navigations never touch the login window's navigation counters.
                    # #1579: ``decide`` answers ``(allowed, reason)``; a one-argument callback raised here.
                    def decision(allowed, reason=None):
                        if allowed and top:
                            # #636: a popup exists only while the owner signs in by hand (``open_popup``): its
                            # authorization request's host is recorded like the window's own, never a value.
                            worker.note_authorization(url)
                        handler(WebKit.WKNavigationActionPolicyAllow if allowed else WebKit.WKNavigationActionPolicyCancel)
                    worker.decide(url, False, decision)

                if caps and not work and method.upper() != 'GET':
                    return worker.check_network_navigation(view, request, url, method, proceed,
                                                           lambda: handler(WebKit.WKNavigationActionPolicyCancel))
                return proceed()
            guarded_policy(worker, 'popup_navigation', handler, WebKit.WKNavigationActionPolicyCancel, body)

        def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(self, view, message, frame, handler):
            if not self.worker.owner_visible:
                handler()
                self.worker.fail_work_popup()
                return
            # #936: answered by the worker's rule; never left to WebKit's silent default.
            if self.worker.hold_dialog('alert', message, handler):
                return   # #939: the phone (or the Mac's sheet) answers
            try:
                self.worker.js_dialog('alert', message)
            finally:
                handler()

        def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(self, view, message, frame, handler):
            if not self.worker.owner_visible:
                handler(False)
                self.worker.fail_work_popup()
                return
            if self.worker.hold_dialog('confirm', message, handler):
                return   # #939: the phone (or the Mac's sheet) answers
            answer = False
            try:
                answer = bool(self.worker.js_dialog('confirm', message))
            finally:
                handler(answer)

        def webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_(
                self, view, prompt, default, frame, handler):
            if not self.worker.owner_visible:
                handler(None)
                self.worker.fail_work_popup()
                return
            if self.worker.hold_dialog('prompt', prompt, handler):
                return   # #939: the phone (or the Mac's sheet) answers
            try:
                self.worker.js_dialog('prompt', prompt)
            finally:
                handler(None)

        def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(self, view, config, action, features):
            request = action.request()
            url = request.URL() if request is not None else None
            scheme = str(url.scheme() or '').lower() if url is not None else ''
            if self.worker.guard_off and self.worker.owner_visible and (scheme in ('http', 'https') or _blank(url)):
                return self.worker.open_popup(config)
            return None

        def webView_didCommitNavigation_(self, view, navigation):
            self.worker.work_popup_committed(view, navigation)
            url = view.URL()
            host = _host(url.absoluteString()) if url is not None else ''
            if host:
                for entry in self.worker.popups:
                    if entry[0] is view:
                        entry[1].setTitle_(f'Still · 로그인 · {host}')

        def webView_didFinishNavigation_(self, view, navigation):
            self.worker.navigation_finished(navigation)

        def webView_didFailNavigation_withError_(self, view, navigation, error):
            self.worker.navigation_finished(navigation, error)

        def webView_didFailProvisionalNavigation_withError_(self, view, navigation, error):
            self.worker.navigation_finished(navigation, error)

        def webViewDidClose_(self, view):
            # The page closed its own popup (window.close()), as a finished sign-in does.
            self.worker.close_popup(view=view)
            if self.worker.owner_visible and self.worker.main_navigations == self.main_at_open:
                self.worker.return_from_login(2)

        def windowShouldClose_(self, window):
            self.worker.close_popup(window=window)
            return False

    _POPUP_DELEGATE.append(AgentOSPopupDelegate)
    return AgentOSPopupDelegate


def _delegate_class():
    """The navigation/UI/window delegate, defined once per process (Objective-C classes are global)."""
    if _DELEGATE:
        return _DELEGATE[0]
    import Foundation
    import WebKit
    import objc

    class AgentOSBrowserDelegate(Foundation.NSObject, protocols=[objc.protocolNamed('WKScriptMessageHandler'),
                                                    objc.protocolNamed('WKScriptMessageHandlerWithReply')]):
        worker = objc.ivar()

        def userContentController_didReceiveScriptMessage_(self, controller, message):
            # Registered for the client world only: the page world cannot post here (#698).
            try:
                body = message.body()
                source = message.webView() if hasattr(message, 'webView') else self.worker.view
                if source is not self.worker.view:
                    popup = getattr(self.worker, 'work_popup', None)
                    if popup and source is popup['view']:
                        self.worker.fail_work_popup()
                    return
                if _press_record(body) is not None:
                    self.worker.receive_press(body)   # #103: the press guard's report
                else:
                    self.worker.receive_cancelled(body)
            except Exception:
                pass

        def userContentController_didReceiveScriptMessage_replyHandler_(self, controller, message, reply):
            answered = False

            def once(value, error):
                nonlocal answered
                if not answered:
                    answered = True
                    reply(value, error)

            try:
                self.worker.receive_network_script(message, once)
            except Exception:
                once(None, 'Browser network write refused')

        def webView_decidePolicyForNavigationAction_decisionHandler_(self, view, action, handler):
            # Every navigation: typed, redirect, form, window.open, frame.
            worker = self.worker

            def body(handler):
                request = action.request()
                url = str(request.URL().absoluteString()) if request is not None and request.URL() is not None else ''
                frame = action.targetFrame()
                main_frame = frame is None or bool(frame.isMainFrame())
                if main_frame and worker.hold_read_navigation():
                    return handler(WebKit.WKNavigationActionPolicyCancel)

                def decision(allowed, reason=None):
                    # #11 review: a destination check that finishes after a load-more read
                    # began is held to the read, like a navigation that starts during it.
                    if allowed and main_frame and worker.hold_read_navigation():
                        return handler(WebKit.WKNavigationActionPolicyCancel)
                    # Record the typed refusal before cancellation can synchronously
                    # report a generic navigation failure through WebKit's delegate.
                    if not allowed:
                        worker.navigation_refused(main_frame, reason or 'blocked_destination')
                    elif main_frame:
                        worker.login_return_pending = None
                        worker.main_navigations += 1   # a click waits for it to land (#736)
                        worker.note_authorization(url)   # #636: a host, only when the URL is an authorization request
                        try:
                            worker.phone_navigated(committed=False)   # #254: the next page loads phone-sized
                        except Exception:
                            pass
                    handler(WebKit.WKNavigationActionPolicyAllow if allowed else WebKit.WKNavigationActionPolicyCancel)
                # #700: a form submission from or into the main frame while the guard is
                # armed is checked against the page's payment forms first (a native
                # ``submit`` that no ``submit`` event or wrapper saw); a refusal is a
                # cancelled submit, not a blocked destination.  A resubmitted POST (a
                # reload or back of one) is never an agent step's: refused.
                source = action.sourceFrame()
                source_main = source is not None and bool(source.isMainFrame())
                kind = action.navigationType()
                form = (main_frame or source_main) and not worker.guard_off and kind in (
                    WebKit.WKNavigationTypeFormSubmitted, WebKit.WKNavigationTypeFormResubmitted)
                caps = getattr(worker, 'network_caps', False)
                method = str(request.HTTPMethod() or 'GET') if request is not None and (form or caps) else 'GET'

                def proceed():
                    if form:
                        if method.upper() != 'GET':
                            worker.posted_submits += 1   # #899: counted when started, whatever the guard decides
                            worker.report_step()   # #791: before the navigation handler can allow it
                        if kind == WebKit.WKNavigationTypeFormResubmitted and method.upper() != 'GET':
                            worker.refused_submits += 1
                            return handler(WebKit.WKNavigationActionPolicyCancel)

                        def checked(allowed):
                            # #1579: may run later, outside the delegate's guard; a failure refuses.
                            try:
                                if allowed:
                                    return worker.decide(url, main_frame, decision)
                            except Exception as exc:
                                worker.delegate_failed('form_navigation', exc)
                            handler(WebKit.WKNavigationActionPolicyCancel)
                        return worker.check_form_navigation(url, method, checked, into_frame=not main_frame)
                    worker.decide(url, main_frame, decision)

                # The initial main-frame form already has its exact submit gate.
                first_form = main_frame and not worker.guard_off and kind == WebKit.WKNavigationTypeFormSubmitted
                if caps and method.upper() != 'GET' and not first_form:
                    return worker.check_network_navigation(view, request, url, method, proceed,
                                                           lambda: handler(WebKit.WKNavigationActionPolicyCancel))
                return proceed()
            guarded_policy(worker, 'navigation', handler, WebKit.WKNavigationActionPolicyCancel, body)

        def webView_didCommitNavigation_(self, view, navigation):
            self.worker.landed += 1
            try:
                self.worker.phone_navigated()
            except Exception:
                pass
            url = view.URL()
            host = _host(url.absoluteString()) if url is not None else ''
            if host:
                self.worker.hosts.add(host)
                # The owner sees which host a login window shows (no address bar).
                scheme = str(url.scheme() or '')
                self.worker.window.setTitle_(f'Still · {scheme}://{host}')

        def webView_didFinishNavigation_(self, view, navigation):
            self.worker.navigation_finished(navigation)

        def webView_didFailNavigation_withError_(self, view, navigation, error):
            self.worker.navigation_finished(navigation, error)

        def webView_didFailProvisionalNavigation_withError_(self, view, navigation, error):
            self.worker.landed += 1   # a navigation that never commits has landed too (#736)
            self.worker.navigation_finished(navigation, error)

        def webView_runJavaScriptAlertPanelWithMessage_initiatedByFrame_completionHandler_(self, view, message, frame, handler):
            # #936: answered by the worker's rule; never left to WebKit's silent default.
            if self.worker.hold_dialog('alert', message, handler):
                return   # #939: the phone (or the Mac's sheet) answers
            try:
                self.worker.js_dialog('alert', message)
            finally:
                handler()

        def webView_runJavaScriptConfirmPanelWithMessage_initiatedByFrame_completionHandler_(self, view, message, frame, handler):
            if self.worker.hold_dialog('confirm', message, handler):
                return   # #939: the phone (or the Mac's sheet) answers
            answer = False
            try:
                answer = bool(self.worker.js_dialog('confirm', message))
            finally:
                handler(answer)

        def webView_runJavaScriptTextInputPanelWithPrompt_defaultText_initiatedByFrame_completionHandler_(
                self, view, prompt, default, frame, handler):
            if self.worker.hold_dialog('prompt', prompt, handler):
                return   # #939: the phone (or the Mac's sheet) answers
            try:
                self.worker.js_dialog('prompt', prompt)
            finally:
                handler(None)

        def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(self, view, config, action, features):
            # A link that asks for a new window opens in this one: one page, one
            # session.  The load still passes the navigation policy above; only
            # http(s) is handed to it at all.  #914: while the owner signs in by
            # hand (the login window shows), a popup gets its own window so a
            # social sign-in can hand its result back to the page that opened it.
            request = action.request()
            url = request.URL() if request is not None else None
            scheme = str(url.scheme() or '').lower() if url is not None else ''
            if self.worker.guard_off and self.worker.owner_visible and (scheme in ('http', 'https') or _blank(url)):
                # A blank popup (window.open('') / 'about:blank') is a sign-in flow reserving its
                # window before it sets the address; that later navigation is checked like any other.
                return self.worker.open_popup(config)
            if (scheme in ('http', 'https') or _blank(url)) and not getattr(self.worker, 'work_popup', None) \
                    and self.worker.work_popup_allowed():
                # #696: a page of a site with a recorded provider keeps its opener for a provider sign-in.
                return self.worker.open_popup(config)
            if scheme not in ('http', 'https'):
                return None
            self.worker.fail_work_popup()
            view.loadRequest_(request)
            return None

        def webViewDidClose_(self, view):
            if view is self.worker.view and self.worker.owner_visible:
                self.worker.return_from_login()

        def windowShouldClose_(self, window):
            # Closing the login window hides it; the parent then exports the session.
            self.worker.window_closed_by_owner()
            return False

    _DELEGATE.append(AgentOSBrowserDelegate)
    return AgentOSBrowserDelegate


def make_emit(stream):
    """ASCII JSON lines; step observations must flush successfully before a navigation proceeds (#791)."""
    lock = threading.Lock()

    def emit(message):
        try:
            line = json.dumps(message, ensure_ascii=True)
        except (TypeError, ValueError):
            line = json.dumps({'id': message.get('id') if isinstance(message, dict) else None, 'ok': False,
                               'error': 'encode_failed'}) if isinstance(message, dict) and 'id' in message else None
        if line is None:
            return
        with lock:
            try:
                stream.write(line + '\n')
                stream.flush()
            except (OSError, ValueError):
                if message.get('event') == 'step':
                    raise   # #791: a lost observation must never release a submission
    return emit


def parse_worker_args(parser, argv):
    parser.add_argument('--locale')
    parser.add_argument('--timezone')
    argv = list(sys.argv[1:] if argv is None else argv)
    # Treat a single-dash value such as "-ja" as a value so it reaches the
    # presentation validator instead of becoming an argparse option error.
    for index in range(len(argv) - 2, -1, -1):
        flag, value = argv[index:index + 2]
        if flag in ('--locale', '--timezone') and value.startswith('-') and not value.startswith('--'):
            argv[index:index + 2] = [f'{flag}={value}']
    return parser.parse_args(argv)


def valid_presentation(locale, timezone):
    """Validate launch option syntax. Engine support is checked separately."""
    for value, pattern in (
        (locale, r'[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*'),
        (timezone, r'[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+)*'),
    ):
        if value is not None and (len(value) > 64 or re.fullmatch(pattern, value) is None):
            return False
    return True


def set_apple_languages(locale):
    """Set the worker's process-local language preference before AppKit and WebKit start."""
    try:
        import Foundation
        defaults = Foundation.NSUserDefaults.standardUserDefaults()
        domain_name = Foundation.NSArgumentDomain
        domain = dict(defaults.volatileDomainForName_(domain_name) or {})
        domain['AppleLanguages'] = [locale]
        defaults.setVolatileDomain_forName_(domain, domain_name)
    except Exception:
        return False
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog='personal_agent.browser_worker')
    parser.add_argument('--profile', default='default')
    # Test-only: an exact fixture origin (host:port) the destination policy
    # allows.  Only a test constructor passes it; no config or environment does.
    parser.add_argument('--test-allow-origin', action='append', default=[])
    args = parse_worker_args(parser, argv)
    emit = make_emit(sys.stdout)
    if not valid_presentation(args.locale, args.timezone):
        emit({'event': 'unavailable', 'error': 'bad_presentation'})
        return 2
    if sys.platform != 'darwin':
        emit({'event': 'unavailable', 'error': 'unsupported_platform'})
        return 2
    locale = None
    unsupported = []
    if args.locale is not None:
        if set_apple_languages(args.locale):
            locale = args.locale
        else:
            unsupported.append('locale')
    if args.timezone is not None:
        unsupported.append('timezone')  # The worker's time zone does not reach WebContent.
    try:
        from PyObjCTools import AppHelper
    except ImportError:
        emit({'event': 'unavailable', 'error': 'missing_dependency'})
        return 2
    state = {}

    def setup():
        try:
            worker = Worker(args.profile, emit, allowed_origins=args.test_allow_origin,
                            locale=locale, unsupported_presentation=unsupported)
        except Exception:
            emit({'event': 'unavailable', 'error': 'webkit_failed'})
            AppHelper.stopEventLoop()
            return

        def ready():
            if 'worker' in state:
                return
            state['worker'] = worker
            emit({'event': 'ready', 'profile': args.profile, 'pid': os.getpid(), 'presentation': worker.presentation()})
        try:
            worker.warm(ready)
        except Exception:
            ready()   # an unwarmed view still works; its first load is only slower

    def dispatch(command):
        worker = state.get('worker')
        if worker is None:
            emit({'id': command.get('id'), 'ok': False, 'error': 'not_ready'})
            return
        worker.handle(command)

    def reader():
        for line in sys.stdin:
            try:
                command = json.loads(line)
            except ValueError:
                continue
            if isinstance(command, dict):
                AppHelper.callAfter(dispatch, command)   # every WebKit call hops to the main thread
        # The parent went away: never outlive it.
        AppHelper.callAfter(AppHelper.stopEventLoop)

    AppHelper.callAfter(setup)
    threading.Thread(target=reader, name='agentos-browser-worker-reader', daemon=True).start()
    AppHelper.runEventLoop(installInterrupt=False)
    return 0


if __name__ == '__main__':
    sys.exit(main())
