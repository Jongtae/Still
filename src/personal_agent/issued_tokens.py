"""#2034: the access tokens services issued to a secret set's runs, used again while they are valid.

An OAuth client looks in its token cache before it asks for a token (MSAL, google-auth).  Code the
owner's AI writes anew for each run often does not, and a service that limits how often it issues one
then refuses the run although the last token is still good.  Still keeps that cache for the runs:

* only for a request the owner reviewed as a read, with OAuth's ``grant_type`` (RFC 6749 4.x), on a
  host of exactly one named set; the key is that set's exact metadata and the exact sign-in request,
  so a token returns only to the request it was issued for;
* only a standard token response (RFC 6749 5.1: ``access_token`` and ``expires_in``) is kept;
* in this process's memory only, never in a record, a prompt or a file.
"""
from collections import OrderedDict
import hashlib
import json
import threading
import time
from urllib.parse import parse_qsl

#: A token is asked for again after this long even if it is valid, so one the service withdrew early is replaced.
FRESH_SECONDS = 30 * 60
#: What is left of a token's life must cover the run that receives it.
MARGIN_SECONDS = 3 * 60
MAX_ENTRIES = 32
MAX_RESPONSE_BYTES = 64 * 1024
TOKEN_FIELDS = ('access_token', 'refresh_token', 'id_token')


def sign_in_fields(body):
    """The fields of a token request (a form or JSON with ``grant_type``), or None for any other body."""
    try:
        fields = json.loads(body or '')
    except ValueError:
        fields = parse_qsl(body or '', keep_blank_values=True)
        fields = dict(fields) if len(dict(fields)) == len(fields) else None
    return fields if isinstance(fields, dict) and 'grant_type' in fields else None


def request_key(binding, message):
    """What one sign-in is: the set's binding, its destination, its fields and any client credentials header."""
    fields = sign_in_fields(message.get('bodyText'))
    if fields is None or not message.get('headersComplete'):
        return None
    sent = sorted(str(pair[1]) for pair in message.get('headers') or () if str(pair[0]).lower() == 'authorization')
    exact = json.dumps([binding, message.get('protocol'), message.get('host'), message.get('port'), message.get('path'),
                        message.get('query'), fields, sent], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(exact.encode()).hexdigest()


def token_values(body):
    """The tokens in a response, to keep out of a run's output."""
    try:
        reply = json.loads(body or '')
    except ValueError:
        return set()
    return {reply[name] for name in TOKEN_FIELDS if isinstance(reply.get(name), str) and len(reply[name]) >= 8} \
        if isinstance(reply, dict) else set()


class IssuedTokens:
    def __init__(self, clock=time.time):
        self.clock, self._entries, self._lock = clock, OrderedDict(), threading.Lock()

    def keep(self, key, body):
        """Remember a token response; False when it is not one that says how long its token lives."""
        try:
            reply = json.loads(body or '')
            life = int(reply['expires_in'])
            kept = isinstance(reply['access_token'], str) and bool(reply['access_token']) and life > MARGIN_SECONDS
        except (ValueError, TypeError, KeyError, OverflowError):
            return False
        if kept:
            with self._lock:
                now = self.clock()
                self._entries[key] = (now, now + life, reply)
                self._entries.move_to_end(key)
                while len(self._entries) > MAX_ENTRIES:
                    self._entries.popitem(last=False)
        return kept

    def forget(self, key):
        with self._lock:
            self._entries.pop(key, None)

    def held(self, key):
        """``(response body, fresh)`` of the token held for a sign-in, its ``expires_in`` counted from now; or None."""
        with self._lock:
            entry = self._entries.get(key)
            now = self.clock()
            if entry is None or now < entry[0] or entry[1] - now <= MARGIN_SECONDS:
                self._entries.pop(key, None)
                return None
            issued, expires, reply = entry
            return json.dumps({**reply, 'expires_in': int(expires - now)}), now - issued < FRESH_SECONDS


#: One cache per Still process: a round's run and the next round's share it.
ISSUED = IssuedTokens()
