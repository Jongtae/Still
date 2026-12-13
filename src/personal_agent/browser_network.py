"""One-use holds for the browser workers' original network requests."""
import hashlib
import itertools
import re
import time
import uuid
from urllib.parse import urlsplit

from .browser_session import FAILED_TEXT, site_origin

CHECK_SECONDS = 3
APPROVAL_SECONDS = 600
MAX_PENDING = 32
METHOD = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,32}")
SHA256 = re.compile(r'[0-9a-f]{64}')


def request_identity(url, method, body_digest):
    """The exact path for display and a digest of the full URL (query included)."""
    origin = site_origin(url)
    parts = urlsplit(url)
    path = parts.path or '/'
    if not origin or not METHOD.fullmatch(method) or method == 'GET' or not SHA256.fullmatch(body_digest or ''):
        return None
    if len(path) > 2048 or any(not 33 <= ord(c) <= 126 for c in path) or not path.startswith('/'):
        return None
    return {'method': method, 'path': path, 'body_digest': body_digest,
            'url_digest': hashlib.sha256(parts._replace(fragment='').geturl().encode()).hexdigest()}


class NetworkCaps:
    def __init__(self, worker):
        self.worker = worker
        self.ids = itertools.count(1)
        self.checks = {}
        self.held = None

    def check(self, url, proceed, refuse, *, exact=None, script=False, current=lambda: True):
        worker = self.worker
        origin = site_origin(url)

        def settle(allowed, reason=None, manual=False):
            if allowed:
                try:
                    if current():
                        proceed(manual)
                        return True
                except Exception:
                    reason = None
            try:
                refuse()
            finally:
                worker.emit({'event': 'network_cap_refused', 'text': reason or FAILED_TEXT})
            return False

        if origin is None or len(self.checks) >= MAX_PENDING:
            return settle(False)
        check = next(self.ids)
        expires = time.monotonic() + CHECK_SECONDS
        event = {'event': 'network_cap_check', 'check': check, 'origin': origin}
        if exact is not None:
            event['exact'] = exact
        if script:
            event['webkit_script'] = True
        self.checks[check] = (settle, expires, event)
        worker.deciding += 1
        try:
            worker.AppHelper.callLater(CHECK_SECONDS, self.decide, {'check': check})
            worker.emit(event)
        except Exception:
            self.decide({'check': check})

    def decide(self, command):
        check = command.get('check')
        if type(check) is not int:
            return
        pending = self.checks.pop(check, None)
        if pending is None:
            return
        self.worker.deciding -= 1
        settle, expires, event = pending
        reason = command.get('refusal')
        if time.monotonic() < expires:
            if command.get('allowed') is True:
                return settle(True, manual=command.get('manual') is True)
            if command.get('hold') is True and 'exact' in event and self.held is None:
                nonce = uuid.uuid4().hex
                expiry = time.monotonic() + APPROVAL_SECONDS
                self.held = (nonce, expiry, settle, reason)
                try:
                    self.worker.AppHelper.callLater(APPROVAL_SECONDS, self.release, nonce, False)
                    self.worker.emit({**event, 'event': 'network_cap_held', 'nonce': nonce, 'text': reason})
                    return
                except Exception:
                    self.held = None
        settle(False, reason)

    def release(self, nonce, approved):
        if self.held is None or self.held[0] != nonce:
            return False
        _, expiry, settle, reason = self.held
        self.held = None
        allowed = approved is True and time.monotonic() < expiry
        try:
            return settle(allowed, reason, manual=True)
        finally:
            self.worker.emit({'event': 'network_cap_cleared', 'nonce': nonce})
