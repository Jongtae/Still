"""Conversation-first settings read model over the authoritative connections.

PRESENCE-SETTINGS-01 #506 retired the legacy ``CapabilityRegistry`` as a
Settings control plane.  That registry had no production execution caller:
pausing or disconnecting ``google-drive-read`` there changed a config row
while the real connector credential and execution path stayed usable, so the
owner could be told a capability was stopped while Still could still call it.

This object therefore reads connection state only from the authoritative
boundaries the owning service supplies (Telegram pairing, ``ConnectorRegistry``
status for Gmail/Calendar/Drive), and it offers no lifecycle
mutation whose backend would not actually change the represented authority.
It never accepts credentials, OAuth artifacts, arbitrary setting names, or a
provider endpoint.  HTTP, Telegram, and the local companion view call this same
object.

Historical ``capability_registry`` rows, ``retired_capability_evidence`` and
the redacted ``settings_audit`` stay in the store untouched as evidence; they
are not read as current authority.

OWNER-SETTINGS-01 #814: with the owning service supplied, the same object also
reads and changes a few owner settings that already exist in the service -
current context (on/off, time zone), the Judgment AI (mode, model) and the
Main AI (route, model) - through the service's own setters only.  A change is
a digest-bound draft; nothing applies until the owner confirms it (the
적용 button on Telegram or the web, a plain yes typed in the same conversation
judged by the DecisionEngine - OWNER-SETTINGS-02 #855 - or the HTTP
``confirm``).  No command is ever shown to the owner (#855).  Values are fixed-choice or a validated time zone; a credential,
key, token or endpoint is never accepted (those stay in Settings).
"""
from .messages import msg
from . import work_mode
import hashlib
import hmac
import json
import re
import threading
import time
import uuid


class SettingsError(ValueError):
    """A fail-closed settings request error safe to show to an owner."""


class ChoiceUnavailable(SettingsError):
    """#1240: the target, read now, no longer offers the value as a choice (a finished reservation, say)."""


# Owner-visible words for the connection contract states.  An unknown value is
# reported as needing a check rather than guessed as connected.
STATE_LABELS = {
    "connected": msg('label.connected'),
    "disconnected": msg('settings_orchestrator.not_connected'),
    "reauth_required": msg('settings_orchestrator.sign_in_again'),
    "blocked": msg('label.blocked'),
    "pending": msg('label.needs_attention'),
    # #1204: a saved credential is setup, not a connection or a grant.
    "configured": msg('settings_orchestrator.configured'),
    "not_configured": msg('settings_orchestrator.not_set_up'),
}
UNKNOWN_STATE_LABEL = msg('label.needs_attention')

RETIRED_CONTROL_MESSAGE = (
    msg('settings_orchestrator.retired_control')
)
#: #183: what disconnecting a Google connection does, and what it leaves alone.  The same effects
#: ``GoogleConnectionRevoker.preview`` states; forgetting or deleting records is a separate request.
DISCONNECT_NOTE = msg('settings_orchestrator.disconnect_note')


def state_label(state):
    return STATE_LABELS.get(state, UNKNOWN_STATE_LABEL)


def next_action(row):
    """The one truthful owner action for a connection row, as plain text."""
    state = row.get("state")
    if state == "blocked":
        return msg('settings_orchestrator.not_available_under_the_current_policy')
    if row.get("id") == "telegram":
        if state == "connected":
            return msg('settings_orchestrator.telegram_connected_action')
        if state == "pending":
            return msg('settings_orchestrator.telegram_pending_action')
        return msg('settings_orchestrator.telegram_connect_action')
    if not row.get("connectable"):
        if state == "connected":
            return msg('settings_orchestrator.no_further_action')
        return row.get("connect_hint") or msg('settings_orchestrator.cannot_start_connection')
    if state == "connected":
        return msg('settings_orchestrator.connected_action')
    # #1207: name the loopback start address when this install offers one.
    url = row.get("connect_url")
    where = msg('settings_orchestrator.connection_location_url', url=url) if url else msg('settings_orchestrator.connection_location')
    if state == "reauth_required":
        return msg('settings_orchestrator.reconnect_action', where=where)
    if state == "disconnected":
        return msg('settings_orchestrator.connect_action', where=where)
    return msg('settings_orchestrator.check_connection_action')


#: #814: owner-visible names of the categories and settings the conversation may read/change.
CATEGORY_LABELS = {"scheduled_work": msg("scheduled_budget.label"), "write_allowances": msg("write_allowances.label"), "payment_autonomy": msg("payment_autonomy.label"), "standing_delegations": msg("owner_roots.standing_label"), "connections": msg('label.external_connections'), "current_context": msg('label.current_context'), "judgment_ai": msg('label.judgment_ai'), "main_ai": msg('label.main_ai'),
                   "owner_model": msg('settings_orchestrator.owner_model_label'), "skills": msg('settings_orchestrator.skills_label'),
                   "phone_link": msg('settings_orchestrator.phone_link_label'), "ai_connections": msg('settings_orchestrator.ai_connections_label'), "api_connections": msg('settings_orchestrator.api_connections_label'),
                   "preparations": msg('settings_orchestrator.preparations_label'), "browser": msg('settings_orchestrator.browser_label'),
                   "developer_mode": msg('conversation_handoff.developer_mode')}
SETTINGS = {"scheduled_work": ("daily_calls",), "write_allowances": ("allow", "revoke"), "payment_autonomy": ("enabled",), "standing_delegations": ("add", "change", "narrow", "revoke"), "current_context": ("enabled", "timezone"), "judgment_ai": ("mode", "model"),
            # #1425: "together" is the owner's "use connected AIs together" (off, or the ticked CLIs).
            "main_ai": ("route", "model", "together"),
            # #805 owner-model upkeep: its pause switch and rolling 24-hour call cap.
            # #402: the once-a-day look back over recent requests has its own switch.
            # #1601: re-asking past requests at night to check a candidate lesson or skill, and its run budget.
            "owner_model": ("enabled", "daily_calls", "dream", "replay", "replay_runs"),
            # #961: optional skill know-how: the switch, adding one pinned GitHub skill, removing one.
            "skills": ("enabled", "add", "remove"),
            # #1213: a one-time phone link for an input only a page can take (own Google client, Google consent).
            "phone_link": ("send",), "api_connections": ("connect",),
            # #1455: the owner's reservations (#659), seen and managed in the conversation first.
            "preparations": ("cancel", "accept", "pause", "resume", "restore", "edit", "run_now"),
            # #1572: close one exact login window that holds the browser while the owner will not sign in.
            # #636: signing back in through the provider the owner used (every site, or one site).
            "browser": ("close_login", "use_mobile", "provider_sign_in"),
            # #477/#705: whether the waiting line names the launched AI and model (also ``/dev on|off``).
            "developer_mode": ("enabled",),
            # #1197: Works may use the owner's AI-side connections (claude.ai connectors), read-only.
            # #1297: which of the owner's MCP servers load, and the owner's trust record per connection.
            "ai_connections": ("enabled", "connect", "servers", "review", "money", "rung", "undo", "forget", "restore"),
            # #183: disconnect one Google connection (``GoogleConnectionRevoker``), confirmed like any draft.
            # #438: connect a place to talk (Telegram) from the terminal conversation; its token is typed there, hidden.
            "connections": ("disconnect", "connect_chat")}
SETTING_LABELS = {"allow": msg("write_allowances.enable"), "revoke": msg("write_allowances.disable"), "enabled": msg('label.use'), "timezone": msg('label.time_zone'), "mode": msg('settings_orchestrator.mode_label'), "model": msg('label.model'), "route": msg('settings_orchestrator.route_label'), "together": msg('main_ai.together_label'),
                  "daily_calls": msg('settings_orchestrator.daily_calls_label'), "dream": msg('settings_orchestrator.dream_label'), "add": msg('settings_orchestrator.add_label'),
                  "replay": msg('settings_orchestrator.replay_label'), "replay_runs": msg('settings_orchestrator.replay_runs_label'),
                  "remove": msg('label.remove'), "send": msg('settings_orchestrator.send_label'), "servers": msg('settings_orchestrator.servers_label'), "review": msg('settings_orchestrator.review_label'), "money": msg('settings_orchestrator.money_label'),
                  "connect": msg('settings_orchestrator.connect_label'), "rung": msg('settings_orchestrator.rung_label'), "undo": msg('settings_orchestrator.undo_label'), "forget": msg('settings_orchestrator.forget_label'), "restore": msg('settings_orchestrator.restore_label'),
                  "cancel": msg('label.cancel'), "accept": msg('button.accept'), "disconnect": msg('settings_orchestrator.disconnect_label'), "close_login": msg('settings_orchestrator.close_login_label'),
                  "use_mobile": msg('settings_orchestrator.use_mobile_label'),
                  "provider_sign_in": msg('settings_orchestrator.provider_sign_in_label'),
                  "connect_chat": msg('settings_orchestrator.connect_chat_label'),
                  **{operation: msg('settings_orchestrator.label_preparations_' + operation)
                     for operation in ('pause', 'resume', 'restore', 'edit', 'run_now')}}
_CATEGORY_LINE_IDS = {
    'scheduled_work': 'scheduled_budget.category_line',
    'payment_autonomy': 'payment_autonomy.category_line',
    'standing_delegations': 'owner_roots.standing_category_line',
    'write_allowances': 'write_allowances.category_line',
    'connections': 'settings_orchestrator.category_line_connections',
    'current_context': 'settings_orchestrator.category_line_current_context',
    'judgment_ai': 'settings_orchestrator.category_line_judgment_ai',
    'main_ai': 'settings_orchestrator.category_line_main_ai',
    'owner_model': 'settings_orchestrator.category_line_owner_model',
    'skills': 'settings_orchestrator.category_line_skills',
    'phone_link': 'settings_orchestrator.category_line_phone_link',
    'ai_connections': 'settings_orchestrator.category_line_ai_connections',
    'api_connections': 'settings_orchestrator.category_line_api_connections',
    'preparations': 'settings_orchestrator.category_line_preparations',
    'browser': 'settings_orchestrator.category_line_browser',
    'developer_mode': 'developer_mode.category_line',
}
# Catalog ids for whole setting/value pairs; unknown labels retain their original rendering.
_SETTING_VALUE_IDS = {
    SETTING_LABELS['enabled']: 'settings_orchestrator.setting_value_enabled',
    SETTING_LABELS['timezone']: 'settings_orchestrator.setting_value_timezone',
    SETTING_LABELS['mode']: 'settings_orchestrator.setting_value_mode',
    SETTING_LABELS['model']: 'settings_orchestrator.setting_value_model',
    SETTING_LABELS['route']: 'settings_orchestrator.setting_value_route',
    SETTING_LABELS['together']: 'settings_orchestrator.setting_value_together',
    SETTING_LABELS['daily_calls']: 'settings_orchestrator.setting_value_daily_calls',
    SETTING_LABELS['dream']: 'settings_orchestrator.setting_value_dream',
    SETTING_LABELS['add']: 'settings_orchestrator.setting_value_add',
    SETTING_LABELS['remove']: 'settings_orchestrator.setting_value_remove',
    SETTING_LABELS['send']: 'settings_orchestrator.setting_value_send',
    SETTING_LABELS['servers']: 'settings_orchestrator.setting_value_servers',
    SETTING_LABELS['review']: 'settings_orchestrator.setting_value_review',
    SETTING_LABELS['money']: 'settings_orchestrator.setting_value_money',
    SETTING_LABELS['connect']: 'settings_orchestrator.setting_value_connect',
    SETTING_LABELS['rung']: 'settings_orchestrator.setting_value_rung',
    SETTING_LABELS['undo']: 'settings_orchestrator.setting_value_undo',
    SETTING_LABELS['forget']: 'settings_orchestrator.setting_value_forget',
    SETTING_LABELS['restore']: 'settings_orchestrator.setting_value_restore',
    SETTING_LABELS['cancel']: 'settings_orchestrator.setting_value_cancel',
    SETTING_LABELS['accept']: 'settings_orchestrator.setting_value_accept',
    SETTING_LABELS['disconnect']: 'settings_orchestrator.setting_value_disconnect',
    SETTING_LABELS['close_login']: 'settings_orchestrator.setting_value_close_login',
    SETTING_LABELS['use_mobile']: 'settings_orchestrator.setting_value_use_mobile',
    SETTING_LABELS['provider_sign_in']: 'settings_orchestrator.setting_value_provider_sign_in',
    SETTING_LABELS['connect_chat']: 'settings_orchestrator.setting_value_connect_chat',
    msg('settings_orchestrator.new_api_connection'): 'settings_orchestrator.setting_value_new_api',
}
# Whole compound labels let the surface translate multiword category names unambiguously.
_CHANGE_LABELS = {('scheduled_work', 'daily_calls'): msg('scheduled_budget.label'), ("write_allowances", "allow"): msg("write_allowances.enable"), ("write_allowances", "revoke"): msg("write_allowances.disable"), ("payment_autonomy", "enabled"): msg("payment_autonomy.label"),
    **{('standing_delegations', op): msg('owner_roots.standing_' + op) for op in SETTINGS['standing_delegations']},
    ('current_context', 'enabled'): msg('settings_orchestrator.label_current_context_enabled'),
    ('current_context', 'timezone'): msg('settings_orchestrator.label_current_context_timezone'),
    ('judgment_ai', 'mode'): msg('settings_orchestrator.label_judgment_ai_mode'),
    ('judgment_ai', 'model'): msg('settings_orchestrator.label_judgment_ai_model'),
    ('main_ai', 'route'): msg('settings_orchestrator.label_main_ai_route'),
    ('main_ai', 'model'): msg('settings_orchestrator.label_main_ai_model'),
    ('main_ai', 'together'): msg('settings_orchestrator.label_main_ai_together'),
    ('owner_model', 'enabled'): msg('settings_orchestrator.label_owner_model_enabled'),
    ('owner_model', 'daily_calls'): msg('settings_orchestrator.label_owner_model_daily_calls'),
    ('owner_model', 'dream'): msg('settings_orchestrator.label_owner_model_dream'),
    ('owner_model', 'replay'): msg('settings_orchestrator.label_owner_model_replay'),
    ('owner_model', 'replay_runs'): msg('settings_orchestrator.label_owner_model_replay_runs'),
    ('skills', 'enabled'): msg('settings_orchestrator.label_skills_enabled'),
    ('skills', 'add'): msg('settings_orchestrator.label_skills_add'),
    ('skills', 'remove'): msg('settings_orchestrator.label_skills_remove'),
    ('phone_link', 'send'): msg('settings_orchestrator.label_phone_link_send'),
    ('api_connections', 'connect'): msg('settings_orchestrator.label_api_connections_connect'),
    ('preparations', 'cancel'): msg('button.cancel_reservation'),
    ('preparations', 'accept'): msg('settings_orchestrator.label_preparations_accept'),
    **{('preparations', operation): msg('settings_orchestrator.label_preparations_' + operation)
       for operation in ('pause', 'resume', 'restore', 'edit', 'run_now')},
    ('browser', 'close_login'): msg('settings_orchestrator.label_browser_close_login'),
    ('browser', 'use_mobile'): msg('settings_orchestrator.label_browser_use_mobile'),
    ('browser', 'provider_sign_in'): msg('settings_orchestrator.label_browser_provider_sign_in'),
    ('ai_connections', 'enabled'): msg('settings_orchestrator.label_ai_connections_enabled'),
    ('ai_connections', 'connect'): msg('settings_orchestrator.label_ai_connections_connect'),
    ('ai_connections', 'servers'): msg('settings_orchestrator.label_ai_connections_servers'),
    ('ai_connections', 'review'): msg('settings_orchestrator.label_ai_connections_review'),
    ('ai_connections', 'money'): msg('settings_orchestrator.label_ai_connections_money'),
    ('ai_connections', 'rung'): msg('settings_orchestrator.label_ai_connections_rung'),
    ('ai_connections', 'undo'): msg('settings_orchestrator.label_ai_connections_undo'),
    ('ai_connections', 'forget'): msg('settings_orchestrator.label_ai_connections_forget'),
    ('ai_connections', 'restore'): msg('settings_orchestrator.label_ai_connections_restore'),
    ('connections', 'disconnect'): msg('settings_orchestrator.label_connections_disconnect'),
    ('connections', 'connect_chat'): msg('settings_orchestrator.label_connections_connect_chat'),
    ('developer_mode', 'enabled'): msg('developer_mode.label_enabled'),
}
#: #1297: trust values include "<engine>|<kind>|<stable identity>|..." so a
#: decision cannot cross engines or connection kinds.
TRUST_SETTINGS = frozenset({("ai_connections", "servers"), ("ai_connections", "review"), ("ai_connections", "money"),
                            ("ai_connections", "rung"), ("ai_connections", "undo"), ("ai_connections", "forget"),
                            ("ai_connections", "restore")})
TRUST_CLASS_LABELS = {"reversible": msg("write_allowances.reversible"), "irreversible": msg("write_allowances.irreversible"), "read": msg('settings_orchestrator.read_class'), "mutate": msg('label.change'), "payment": msg('settings_orchestrator.payment_class'), "refused": msg('settings_orchestrator.refused_class')}
TRUST_RUNG_LABELS = {"report": msg('settings_orchestrator.report_rung'), "propose": msg('settings_orchestrator.propose_rung'), "approve": msg('settings_orchestrator.approve_rung'), "mandate": msg('settings_orchestrator.mandate_rung')}
VALUE_LABELS = {"on": msg('label.on'), "off": msg('label.off'), "follow_main": msg('settings_orchestrator.follow_main_ai'), "explicit": msg('label.separate_configuration')}
JUDGMENT_MODE_LABELS = {"off": msg('settings_orchestrator.not_used')}
UNKNOWN_SETTING_MESSAGE = msg('settings_orchestrator.unknown_setting')
CREDENTIAL_VALUE_MESSAGE = msg('settings_orchestrator.credential_value')
UNAVAILABLE_MESSAGE = msg('settings_orchestrator.unavailable')
MAX_VALUE_CHARS = 200
#: #2209: how much of a run's brief the owner's AI sees per reservation in the list; the rest is read by id.
RESERVATION_BRIEF_CHARS = 160
MAX_REASON_CHARS = 300
#: #814 review: settings whose setter probes or qualifies an AI (seconds to minutes).
#: With a follow-up channel they are applied off the caller's thread, one at a time.
SLOW_SETTINGS = frozenset({("judgment_ai", "model"), ("main_ai", "route"), ("main_ai", "model"),
                           # #961: adding a skill downloads and inspects one pinned GitHub folder.
                           ("skills", "add"), ("ai_connections", "connect"), ('api_connections', 'connect'),
                           # #1213/#523: opening a phone link starts a tunnel (up to ~30 seconds; the first quick tunnel also downloads cloudflared).
                           ("phone_link", "send"),
                           # #183: a disconnect asks Google to revoke the credential (one network call).
                           ("connections", "disconnect")})
#: #961: what adding a skill does, shown with the draft.
SKILL_ADD_NOTE = msg('settings_orchestrator.skill_add_note')
#: #438: what connecting Telegram from the terminal conversation does, shown with the draft.
CONNECT_CHAT_NOTE = msg('settings_orchestrator.connect_chat_note')
CONNECT_CHAT_TERMINAL_ONLY = msg('settings_orchestrator.connect_chat_terminal_only')
#: How long a confirmation waits for another apply of the same category (#814 review).
APPLY_WAIT_SECONDS = 5
#: #814 review: a draft left ``applying`` by a restart: its setter may or may not have committed.
IN_DOUBT_MESSAGE = msg('settings_orchestrator.in_doubt')
#: #814 review P1: text confirmation needs a message the owner typed, not one Still ran.
NOT_OWNER_TYPED_MESSAGE = msg('settings_orchestrator.not_owner_typed')
BUSY_MESSAGE = msg('settings_orchestrator.busy')
STALE_MESSAGE = msg('settings_orchestrator.stale')
WORKER_START_MESSAGE = msg('settings_orchestrator.apply_not_started')
FOLLOW_REQUESTED_MESSAGE = msg('settings_orchestrator.follow_requested')


def canonical_timezone(name):
    """The IANA spelling of a zone ``valid_timezone`` accepted (#814 review): ``asia/seoul`` -> ``Asia/Seoul``."""
    from zoneinfo import available_timezones
    if not name:
        return name
    return next((zone for zone in sorted(available_timezones()) if zone.lower() == name.lower()), name)


RECOVERY_DECLINED_MESSAGE = msg('settings_orchestrator.recovery_declined')

#: #619 (owner decision 2026-11-03): an owner's direct request is its own approval, except payment.
#: The settings a Work the owner's own typed message started may apply without a second
#: confirmation, once the ``explicit-settings-request`` judgment says that message asked for exactly
#: this change.  Only changes that add no authority, no data destination and no external send:
#: a new connection, server, trust level, skill, phone link, Telegram pairing, AI route or
#: Judgment AI keeps the owner's confirmation of Still's exact preview.
#: The standing-delegation settings that write a scope: the owner's typed words ask for it and the owner confirms it.
STANDING_SCOPE_SETTINGS = ('add', 'change', 'narrow')
DIRECT_REQUEST_SETTINGS = frozenset({
    ('scheduled_work', 'daily_calls'),
    ('current_context', 'enabled'), ('current_context', 'timezone'),
    ('owner_model', 'enabled'), ('owner_model', 'daily_calls'), ('owner_model', 'dream'),
    # #1601: turning replay off or lowering its runs only removes background calls; turning it on keeps the preview.
    ('owner_model', 'replay', 'off'), ('owner_model', 'replay_runs'),
    ('main_ai', 'model'), ('skills', 'remove'), ('write_allowances', 'revoke'), ('payment_autonomy', 'enabled', 'off'),
    ('standing_delegations', 'revoke'),
    # #1425: turning "use together" off only removes recipients; turning it on keeps the confirmation.
    ('main_ai', 'together', 'off'),
    *(('preparations', operation) for operation in ('cancel', 'accept', 'pause', 'resume', 'restore', 'edit', 'run_now')),
    ('browser', 'close_login'), ('browser', 'use_mobile'), ('connections', 'disconnect'),
    # #705: a presentation preference only.
    ('developer_mode', 'enabled')})
#: #36: changes whose exact prior value one later ``settings_change`` with ``undo`` can restore: one switch or
#: value, set back through its own setter.  A disconnect, removal, reservation operation or trust decision has
#: its own reversal path (or none) and is not undone here.
UNDOABLE_SETTINGS = frozenset({
    ('scheduled_work', 'daily_calls'), ('current_context', 'enabled'), ('current_context', 'timezone'),
    ('owner_model', 'enabled'), ('owner_model', 'daily_calls'), ('owner_model', 'dream'),
    ('owner_model', 'replay'), ('owner_model', 'replay_runs'),
    ('main_ai', 'model'), ('judgment_ai', 'model'), ('developer_mode', 'enabled'),
    ('payment_autonomy', 'enabled'), ('skills', 'enabled'), ('browser', 'provider_sign_in')})
#: #717: what a scheduled run may do to its own preparation: cancel, pause, or narrow its schedule.
SELF_NARROWING = frozenset({("preparations", "cancel"), ("preparations", "pause"), ("preparations", "edit")})
#: #619: what the worker reads when a scheduled run (no owner present) asks for a settings change.
UNATTENDED_SETTINGS_TEXT = ('No owner is present in this scheduled run, so no settings change was proposed and '
                            'nothing waits for the owner. Say in your answer what you found and the change you would '
                            'make; the owner can ask for it in the conversation.')


#: #619: the timezone an edit's wall-clock values were resolved in, bound in its draft (not an edit).
BOUND_TIMEZONE = "bound_timezone"
#: #619: what each preparation operation authorizes, and so what its draft binds (Codex P1 on #626).
_PREPARATION_IDENTITY = ('id', 'kind', 'goal_text')
_PREPARATION_RUN = (*_PREPARATION_IDENTITY, 'title_text', 'offer_text', 'delivery_mode', 'channel')
_PREPARATION_SCHEDULE = (*_PREPARATION_RUN, 'due_at', 'timezone', 'recurrence', 'rule_start', 'every_seconds',
                         'window_end', 'max_runs')
PREPARATION_BINDINGS = {'cancel': _PREPARATION_IDENTITY, 'pause': _PREPARATION_IDENTITY, 'edit': _PREPARATION_IDENTITY,
                        'run_now': _PREPARATION_RUN, 'accept': _PREPARATION_SCHEDULE, 'resume': _PREPARATION_SCHEDULE, 'restore': (*_PREPARATION_SCHEDULE, 'updated_at', 'run_count')}
#: #619: settings whose apply resolves the route from current state; their drafts bind that route.
MODEL_SETTINGS = frozenset({("main_ai", "model"), ("judgment_ai", "model")})
MODEL_ROUTE_SEP = " @ "


def _grouped(value):
    """A figure with thousands separators, its digits otherwise unchanged; other text as it is."""
    match = re.fullmatch(r'(-?)(\d+)(\.\d+)?', str(value))
    return f"{match[1]}{int(match[2]):,}{match[3] or ''}" if match else str(value)


def direct_request_setting(category, setting, after):
    """Whether this change may apply on the owner's own request without a second confirmation (#619)."""
    return (category, setting) in DIRECT_REQUEST_SETTINGS or (category, setting, after) in DIRECT_REQUEST_SETTINGS or (category, setting, after) == ('skills', 'enabled', 'off')


class SettingsOrchestrator:
    #: #619 (owner decision 2026-11-03): a settings change is never a payment, so its draft waits
    #: until the owner settles it or its Work is cancelled (None: no expiry).  A draft made before
    #: carries its own ``expires_at`` and keeps it.
    TTL_SECONDS = None
    _CATEGORIES = ("connections",)

    def __init__(self, store, now=time.time, connections=None, service=None):
        self.store, self.now = store, now
        # A callable returning owner-visible connection rows derived from the
        # authoritative boundaries.  With none supplied there are no
        # connections to report, never a guessed one.
        self.connections = connections or (lambda: [])
        # #814: the owning service whose existing setters are the only mutation
        # path for the owner settings below; None offers only ``connections``.
        self.service = service
        if service is not None:
            self._CATEGORIES = tuple(dict.fromkeys(("connections", *SETTINGS)))
        # One confirmation moves a draft out of awaiting at a time (exactly once);
        # every read-modify-write of the draft rows holds it (re-entrant).
        self._confirming = threading.RLock()
        # #814 review P2-3: slow applies run in order on one background worker.
        self._queue, self._worker_running = [], False
        self.thread = None
        # #814 review: one compare-and-apply per category at a time (the stale ``before``
        # check and the setter under one lock, handed to the off-thread apply).
        self._category_locks = {name: threading.Lock() for name in SETTINGS}
        # Drafts this process is applying; any other ``applying`` draft is in doubt.
        self._in_flight = set()

    def _drafts(self):
        rows = self.store.config("settings_change_drafts", {})
        return rows if isinstance(rows, dict) else {}

    def expired(self, row, now=None):
        """Whether ``row`` ran out of time; a draft with no ``expires_at`` never does (#619)."""
        if row.get("expires_at") is None:
            return False
        return float(row.get("expires_at") or 0) < (self.now() if now is None else now)

    def _work_cancelled(self, row):
        """#619: a draft's Work the owner stopped or cancelled ends what it left waiting."""
        stopped = getattr(self.service, 'work_stopped', None)
        if not row.get("work_id") or not callable(stopped):
            return False
        # #1935: ``work_stopped`` is also true while the service shuts down, which ends no draft: its
        # queued message was cancelled for good by a restart.
        stopping = getattr(self.service, 'stop', None)
        if stopping is not None and stopping.is_set():
            return False
        try:
            if row.get('ledger_observation'):
                ledger = self.service.preparations_service.ledger_service
                return ledger.observation_work_stopped(row, self.store.job(row['work_id']))
            return bool(stopped(row["work_id"]))
        except Exception:
            return False

    def _put_drafts(self, rows):
        # OwnerForget can revoke drafts through another store instance. A stale
        # settings snapshot must never overwrite that terminal revocation.
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            found = db.execute("SELECT value FROM config WHERE key='settings_change_drafts'").fetchone()
            current = json.loads(found['value']) if found else {}
            for key, row in rows.items():
                if not (current.get(key) or {}).get('trust_revoked'):
                    current[key] = row
            db.execute('INSERT INTO config VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                       ('settings_change_drafts', json.dumps(current)))
        return current

    def _rows(self):
        rows = []
        for row in self.connections() or []:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            item = {"id": str(row["id"]), "service": str(row.get("service") or row["id"]),
                    "state": str(row.get("state") or "unknown")}
            item["state_label"] = state_label(item["state"])
            item["next_action"] = next_action(row)
            # #183: settings_change connections disconnect takes this id.
            if row.get("disconnectable"):
                item["disconnectable"] = True
            rows.append(item)
        return rows

    def _activity(self):
        from . import condition_checks as checks
        from .api_credentials import CredentialError

        audit = self.store.config("settings_audit", [])
        if not isinstance(audit, list):
            return []
        activity = [{key: item[key] for key in ("at", "target", "before", "after", "terminal", "error_class") if key in item}
                    for item in audit[-20:] if isinstance(item, dict) and item.get("terminal") != "drafted"]
        for item in activity:
            if item.get('target') == 'preparations.check':
                for side in ('before', 'after'):
                    if not (item.get(side) or {}).get('check_spec'):
                        # #1259: a first check's before side is the row's timed runs.
                        item[side] = {'check': None, 'every_seconds': (item.get(side) or {}).get('every_seconds')}
                        continue
                    try:
                        item[side] = {'check': checks.spec_summary(self.store, json.loads(item[side]['check_spec']))}
                    except CredentialError:
                        item[side] = {'check': '[redacted]'}
        return activity

    @staticmethod
    def _summary(rows):
        if not rows:
            return msg('settings_orchestrator.no_connections')
        return "\n".join(msg('settings_orchestrator.connection_summary', service=row['service'], state=row['state_label'])
                         if row['state'] == 'connected' else
                         msg('settings_orchestrator.connection_action_summary', service=row['service'],
                             state=row['state_label'], action=row['next_action']) for row in rows)

    def read(self, owner, category=None, *, listed=False, reservation=None):
        """The settings as the owner's surfaces read them.

        #2209: ``listed`` is the owner's AI reading: each reservation once (``_reservations``), with the whole
        brief only of the one ``reservation`` names.
        """
        if not isinstance(owner, str) or not owner:
            raise SettingsError(msg('settings_orchestrator.check_owner'))
        if category is not None and category not in self._CATEGORIES:
            raise SettingsError(msg('settings_orchestrator.select_category'))
        self.reconcile()
        rows = self._rows() if category in (None, "connections") else []
        result = {"state": "read", "category": category or "all", "connections": rows,
                  "response": self._summary(rows), "activity": self._activity()}
        # #2365: an owner who asked for help got more time; the open session holds the current end.
        page = self.service.phone_input_session() if self.service is not None else None
        page_ends = {page.api_draft['id']: page.expires} if getattr(page, 'api_draft', None) else {}
        result['input_requests'] = [
            {**{key: row.get(key) for key in ('id', 'work_id', 'state', 'effect')},
             'input_expires_at': page_ends.get(row['id'], row.get('input_expires_at'))}
            for row in self._drafts().values() if isinstance(row, dict) and row.get('owner') == owner
            and row.get('category') == 'api_connections' and row.get('state') in ('awaiting-input', 'unknown')
            and category in (None, 'api_connections')]
        channels = {row.get('channel') for row in self._drafts().values()
                    if isinstance(row, dict) and row.get('owner') == owner}
        result['pending_changes'] = [
            {**{key: row.get(key) for key in ('id', 'work_id', 'category', 'effect', 'expires_at')},
             'renewable': row.get('state') in ('expired','failed','unknown') or self.expired(row),
             'state': row.get('state'), 'setup_failure': row.get('setup_failure'),
             'recovery_mode': 'observe-only' if row.get('state')=='unknown' else 'retry' if row.get('state')=='failed' else None}
            for channel in sorted(channels, key=str) for row in self.pending_or_renewable(owner, channel)
            if category in (None, row.get('category'))]
        result['setup_failures'] = [
            {**{key:row.get(key) for key in ('id','work_id','state','effect','setup_failure')},
             'retryable': row.get('state')=='failed' and self.service is not None and self.service.mcp_setup_recoverable(row),
             'recoverable': self.service is not None and self.service.mcp_setup_recoverable(row),
             'recovery_mode': 'observe-only' if row.get('state')=='unknown' else 'retry'}
            for row in self._drafts().values() if isinstance(row,dict) and row.get('owner')==owner
            and row.get('state') in ('failed','unknown') and (row.get('category'),row.get('setting'))==('ai_connections','connect')
            and category in (None,row.get('category'))]
        if self.service is None:
            return result
        # #814: the owner settings, redacted: values, labels and allowed choices only.
        # #183: connections keep their own rows (and line) below; their disconnect draft needs no snapshot here.
        settings = {name: self._snapshot(name) for name in SETTINGS if category in (None, name) and name != "connections"
                    and not (listed and name == "preparations")}
        lines = [self._category_line(name, row) for name, row in settings.items()]
        if listed and category in (None, "preparations"):
            settings["preparations"] = self._reservations(reservation)
            if settings["preparations"].get("unavailable"):
                lines.append(self._category_line("preparations", settings["preparations"]))
        lines += [IN_DOUBT_MESSAGE.format(effect=row["effect"]) for row in self.in_doubt()
                  if category in (None, row.get("category"))]
        if category in (None, "connections"):
            lines.append(msg('settings_orchestrator.connections_read', connections=result['response']) if category is None else result["response"])
        if category is None:
            # #208: shown, never offered as a change; only Settings on the Mac switches it.
            on = work_mode.state(self.store)["enabled"]
            work = {"enabled": on, "label": msg('work_mode.label'),
                    "value_label": msg('label.on' if on else 'label.off'), "changeable": False}
            lines.append(msg('work_mode.read_line', state=work["value_label"]))
            # #705: the exact commands the owner can type, from the parser's own list.
            from .conversation_handoff import owner_commands
            return {**result, "settings": settings, "work_mode": work, "owner_commands": owner_commands(),
                    "response": "\n".join(lines)}
        return {**result, "settings": settings, "response": "\n".join(lines)}

    # -- #814 owner settings ------------------------------------------------------
    def _snapshot(self, category):
        """``{setting: {value, value_label, label, options}}`` of one category, or ``{unavailable}``."""
        try:
            return getattr(self, "_" + category)()
        except Exception:
            return {"unavailable": UNAVAILABLE_MESSAGE}

    def _write_allowances(self):
        data=self.service.write_allowance_settings()
        return {op: self._row(op, '', msg('write_allowances.label'),
                [{'value': row['connection'], 'label': row['label']} for row in data['connections']],
                note=data['note'], connections=data['connections']) for op in ('allow','revoke')}

    def _payment_autonomy(self):
        mode = self.service.payment_autonomy_settings()
        value = 'on' if mode['enabled'] else 'off'
        return {'enabled': self._row('enabled', value, VALUE_LABELS[value], self._options(('on', 'off')),
                                     revision=mode['revision'], note=msg('payment_autonomy.risk'))}

    def _standing_delegations(self):
        data = self.service.standing_delegations(settings_view=True)
        rows = data['delegations']
        options = [{'value': root['id'], 'label': self._standing_scope_text(root)} for root in rows]
        def row(setting, value_label, options, **extra):
            # The labels are this category's own: ``revoke`` here is not a write allowance's.
            return {**self._row('revoke', '', value_label, options, **extra), 'label': msg('owner_roots.standing_' + setting)}
        return {
            'add': row('add', msg('owner_roots.standing_add_help'), [],
                       effects=data['effect_kinds'], capabilities=data['capabilities'], revision=data['revision']),
            'narrow': row('narrow', msg('owner_roots.standing_narrow_help'), options, delegations=rows),
            'change': row('change', msg('owner_roots.standing_change_help'), options),
            'revoke': row('revoke', msg('owner_roots.standing_revoke_help'), options),
        }

    def _standing_scope_text(self, scope):
        from . import preparations as prep
        try:
            end = prep.iso(scope['ends_at'], self.service.home_zone(), timespec='auto')
        except (ValueError, OverflowError, OSError):
            end = str(scope['ends_at'])
        amount = scope['amount_limit']
        text = msg('owner_roots.standing_scope', effects=', '.join(scope['effects']),
                   capabilities=', '.join(scope['capabilities'] or ()) or msg('owner_roots.standing_any'),
                   amount=amount if amount is not None else msg('owner_roots.standing_any'),
                   end=end, note=scope.get('note') or msg('label.none'))
        if scope.get('line_id'):
            text += '\n' + self.service.payment_authority.loss_scope_text(scope)
        return text

    def _standing_value(self, setting, value, row):
        from . import owner_roots
        from .current_context import redact_known_secrets
        now = self.service.preparations.clock()
        try:
            if setting == 'revoke':
                if value not in {item['id'] for item in row['narrow']['delegations']}:
                    raise owner_roots.RootRefusal('standing_not_found')
                return value
            body = json.loads(value)
            if not isinstance(body, dict):
                raise ValueError
            if setting in ('narrow', 'change'):
                root_id = body.get(setting, body.get('id'))
                if 'id' in body and body['id'] != root_id:
                    raise ValueError
                current = next((root for root in row['narrow']['delegations'] if root['id'] == root_id), None)
                root = {**current, 'kind': owner_roots.KIND_STANDING} if current else None
                scope = {setting: root_id, **(owner_roots.narrower_scope if setting == 'narrow'
                                              else owner_roots.changed_scope)(root, now, body)}
            else:
                scope = owner_roots.validated_scope(body)
            if scope['ends_at'] <= now:
                raise owner_roots.RootRefusal('standing_end')
        except owner_roots.RootRefusal as exc:
            refusal = msg('owner_roots.refused', code=exc.code)
            raise SettingsError(f"{refusal} {row[setting]['value_label']}") from None
        except (ValueError, RecursionError):
            refusal = msg('owner_roots.standing_invalid')
            raise SettingsError(f"{refusal} {row[setting]['value_label']}") from None
        canonical = json.dumps(scope, sort_keys=True, ensure_ascii=False)
        if redact_known_secrets(self.store, canonical) != canonical:
            raise SettingsError(CREDENTIAL_VALUE_MESSAGE)
        return canonical

    def _api_connections(self):
        # #1445 part 3: the code-run set format is the validator's own JSON Schema.
        from . import api_requests
        from .draft_formats import CodeSetDraft, schema_text
        store = getattr(self, 'store', None)
        slots = api_requests.slots(store) if store is not None else {}
        code_sets = [{key: value for key, value in api_requests.describe(slot).items()
                      if key in ('slot', 'hosts', 'env', 'reads', 'ledger_reads', 'balance_lookup')}
                     for slot in slots.values() if slot.get('kind') == api_requests.CODE_KIND]
        return {'connect': self._row('connect', '', msg('settings_orchestrator.connection_request'), [],
            label=msg('settings_orchestrator.new_api_connection'),
            note=msg('settings_orchestrator.api_input_note'),
            code_sets=code_sets,
            format='For an existing connection’s ledger, open the line with entrusted_line read and send the '
                   'documented balance GET through code_run using the existing set. Still can capture its own response '
                   'and offer a field map for owner confirmation. To draft a map from documentation, supply only name '
                   'and ledger_reads (the complete map with endpoint, fixed query and JSON paths). To save a reviewed '
                   'GET for host lookup, supply only name and balance_lookup. The lookup can reference existing fields '
                   'and a POST already listed in reads using exchange. Use field names or aliases in the draft. '
                   'Report what the ledger actually recorded before saying the caps can be measured. '
                   'For a new connection, JSON: name, hosts, header, scheme, money(boolean), note, subject_field/subject_value(null or strings), '
                   'probe: {url: public HTTPS read URL, required_fields: nonempty JSONPath array}. '
                   'Optional oauth: {token_url: public HTTPS URL, client_auth: basic or body, scope: string array}. '
                   'OAuth client id and secret are each 8-4096 characters and entered only on the input page. '
                   'Always add guide, an object keyed by each value asked (secret, or client_id and client_secret), each '
                   '{help, example, url, show} as the fields of the schema below describe: the owner sees only the label otherwise. '
                   'Or, for an API you will call with code_run (#1380), JSON matching this JSON Schema; code_run sees each '
                   'value as <NAME>_<FIELD> (name upper-cased, - as _); readiness is the stored values, and your code run '
                   'shows whether they work: ' + schema_text(CodeSetDraft))}

    @staticmethod
    def _options(values, labels=None):
        return [{"value": value, "label": (labels or {}).get(value) or VALUE_LABELS.get(value) or value} for value in values]

    @staticmethod
    def _row(setting, value, value_label, options, **extra):
        return {"label": SETTING_LABELS[setting], "value": value, "value_label": value_label, "options": options, **extra}

    def _current_context(self):
        settings = self.service.context_observations.settings()
        enabled = "on" if settings.get("enabled") else "off"
        zone = settings.get("timezone") or ""
        return {"enabled": self._row("enabled", enabled, VALUE_LABELS[enabled], self._options(("on", "off"))),
                "timezone": self._row("timezone", zone, zone or msg('settings_orchestrator.default_timezone'), None,
                                      format=msg('settings_orchestrator.timezone_format'))}

    def _scheduled_work(self):
        from .preparations import MAX_SCHEDULED_DAILY_CALLS
        cap = str(self.service.preparations.budget_settings()['daily_calls'])
        return {'daily_calls': self._row('daily_calls', cap, msg('scheduled_budget.value', value=cap), None,
                                        format=msg('scheduled_budget.format', limit=MAX_SCHEDULED_DAILY_CALLS))}

    def _owner_model(self):
        from .owner_model import MAX_DAILY_CALLS
        settings = self.service.owner_model.settings()
        enabled = "on" if settings.get("enabled") else "off"
        cap = str(settings.get("daily_calls"))
        dream = "on" if settings.get("dream") else "off"
        replay = "on" if settings.get("replay") else "off"
        runs = str(settings.get("replay_runs"))
        from .owner_model import MAX_REPLAY_RUNS
        return {"enabled": self._row("enabled", enabled, VALUE_LABELS[enabled], self._options(("on", "off"))),
                "dream": self._row("dream", dream, VALUE_LABELS[dream], self._options(("on", "off"))),
                "replay": self._row("replay", replay, VALUE_LABELS[replay], self._options(("on", "off"))),
                "replay_runs": self._row("replay_runs", runs, msg('settings_orchestrator.replay_runs_value', value=runs), None,
                                         format=msg('settings_orchestrator.replay_runs_format', limit=MAX_REPLAY_RUNS)),
                "daily_calls": self._row("daily_calls", cap, msg('settings_orchestrator.call_count', value=cap), None,
                                         format=msg('settings_orchestrator.daily_calls_format', limit=MAX_DAILY_CALLS))}


    def _developer_mode(self):
        enabled = "on" if self.service.developer_mode() else "off"
        return {"enabled": self._row("enabled", enabled, VALUE_LABELS[enabled], self._options(("on", "off")),
                                     note=msg('developer_mode.note'))}

    def _ai_connections(self):
        """#1197: whether Works may use the owner's AI-side connections."""
        status = self.service.ai_connections_status()
        if not status["available"]:
            return {"unavailable": status["note"]}
        enabled = "on" if status["enabled"] else "off"
        # #1297: the owner's servers per AI (names only) and the trust record per connection.
        from . import owner_mcp, trust_record
        available = self.service.owner_mcp_available()
        confirmed = {engine_id: owner_mcp.confirmed(self.store, engine_id) for engine_id in owner_mcp.ENGINES}
        servers = " · ".join(f"{engine_id}: {', '.join(names) or msg('label.none')}" for engine_id, names in confirmed.items())
        hands = trust_record.hands(self.store)
        recorded = " / ".join(trust_record.describe(row) for row in hands.values()) or msg('label.not_recorded')
        from .agent_runtime import MEMORY_OWNER
        from .owner_forget import OwnerForget
        restores = OwnerForget(self.store).undoable(MEMORY_OWNER, limit=trust_record.MAX_HANDS, kind='trust')
        undoable = []
        for name, record in hands.items():
            try:
                previous = trust_record.undo_snapshot(record, record['revision'])
            except ValueError:
                continue
            undoable.append({'value': name + '|' + record['revision'],
                             'label': trust_record.describe({**record, **previous})})
        return {"enabled": self._row("enabled", enabled, VALUE_LABELS[enabled], self._options(("on", "off")),
                                     note=status["note"]),
                "connect": self._row("connect", "", msg('settings_orchestrator.server_review_on_request'), None,
                                     format="JSON: engine, name, url, source, publisher, licence, required_tools, read_tools, money",
                                     note=msg('settings_orchestrator.mcp_connect_note')),
                "servers": self._row("servers", "", servers, None, format=msg('settings_orchestrator.servers_format'),
                                     note=msg('settings_orchestrator.servers_note'),
                                     available=available, confirmed=confirmed),
                "review": self._row("review", "", recorded, None,
                                    format=msg('settings_orchestrator.review_format'),
                                    note=msg('settings_orchestrator.review_note'),
                                    hands={name: {key: row[key] for key in ('money', 'rung', 'operations', 'state', 'revision', 'history')}
                                           for name, row in hands.items()}),
                "money": self._row("money", "", recorded, None, format=msg('settings_orchestrator.money_format'),
                                   note=msg('settings_orchestrator.money_note')),
                "rung": self._row("rung", "", recorded, None, format=msg('settings_orchestrator.rung_format'),
                                  note=msg('settings_orchestrator.rung_note')),
                "undo": self._row("undo", "", "", undoable,
                                  note=msg('settings_orchestrator.undo_note')),
                "forget": self._row("forget", "", "", self._options(tuple(name for name, record in hands.items()
                                                                                 if record['state'] == 'active')),
                                    note=msg('settings_orchestrator.forget_note')),
                "restore": self._row("restore", "", "", [
                    {'value': row['item']['ref'][6:] + '|' + row['receipt'], 'label': row['item']['summary']}
                    for row in restores], note=msg('settings_orchestrator.restore_note'))}

    def _phone_link(self):
        """#1213: what a one-time phone link can be opened for on this install now (``send``'s options)."""
        kinds = self.service.phone_input_kinds()
        return {"send": self._row("send", "", "", self._options(tuple(kinds), kinds),
                                  note=msg('settings_orchestrator.phone_link_note'))}

    def _preparation_states(self):
        from . import preparations as prep
        return {prep.STATE_PROPOSED: msg('settings_orchestrator.awaiting_acceptance'), prep.STATE_SCHEDULED: msg('settings_orchestrator.scheduled'), prep.STATE_RUNNING: msg('settings_orchestrator.running'), prep.STATE_PAUSED: msg('settings_orchestrator.paused'), prep.STATE_CANCELLED: msg('state.cancelled')}

    def _preparation_state(self, row):
        """The state as it is read: #1984, a run that only waits to start is not a running one."""
        from . import preparations as prep
        if row['state'] == prep.STATE_RUNNING and row.get('last_status') == 'queued':
            return msg('settings_orchestrator.waiting_line' if row.get('line_id') else 'settings_orchestrator.waiting_start')
        return self._preparation_states().get(row['state'], row['state'])

    def _preparation_label(self, row, full=True, home_zone=..., brief=True):
        """One reservation as the owner reads it: the full summary, or (#904) its title and schedule.

        #1614: ``brief`` False leaves out the run's brief (the AI's instruction) for text the owner reads;
        the model-facing listing keeps it so the owner's AI can answer what a reservation does.
        """
        from . import preparations as prep
        from .current_context import redact_known_secrets
        home_zone = self.service.home_zone() if home_zone is ... else home_zone  # None is a valid zone
        text = (prep.proposal_summary(row, home_zone, brief=brief) if full
                else ' · '.join((prep.owner_title(row), prep.schedule_text(row, home_zone))))
        label = f"{redact_known_secrets(self.store, text)} ({self._preparation_state(row)})"
        if full and row.get('state') in prep.ACTIVE_STATES and row.get('kind') == prep.KIND_PREPARE:
            # #1262: whether its runs may pay, by the same rule the payment gate applies.
            label += ' ' + self.service.row_payment_text(row)
        if full and brief and row.get('check_spec'):
            label += ' ' + self._check_status_text(row, home_zone)
        if full and (under := self._preparation_under(row)):
            label += ' ' + under
        return label

    def _preparation_under(self, row):
        """The owner's command or line this reservation works under, as text; '' when none is recorded."""
        from .current_context import redact_known_secrets
        parts = []
        if row.get('root_id') or row.get('line_id'):
            from . import owner_roots
            with self.store.db() as db:
                root_id = self.service.preparations.display_roots([row], db=db).get(row['id'])
                root = owner_roots.get(db, root_id)
                if root:
                    name = owner_roots.label(db, root, redact=lambda value: redact_known_secrets(self.store, value))
                    name = name or msg('preparations.root_unnamed_' + root['kind'])
                    parts.append(msg('owner_roots.display_under', name=name))
                    # #1765: a row a later command revised names the earlier command whose work it was.
                    earlier = self.service.preparations.revised_roots([{**row, 'root_id': root_id}], db=db).get(row['id'], ())
                    for earlier_id in earlier:
                        if earlier_root := owner_roots.get(db, earlier_id):
                            earlier_name = owner_roots.label(db, earlier_root, redact=lambda value: redact_known_secrets(self.store, value))
                            parts.append(msg('owner_roots.display_revised', earlier=earlier_name or msg('preparations.root_unnamed_' + earlier_root['kind'])))
        return ' '.join(parts)

    def _check_status_text(self, row, home_zone):
        """#2130: a condition check's recorded runs, so the owner's AI reads whether it runs instead of asking later."""
        from . import condition_checks as checks
        from .api_credentials import CredentialError
        preparations = self.service.preparations
        try:
            view = checks.owner_view(self.store, row, preparations.budget_day(preparations.clock()), home_zone)
        except CredentialError:
            return ''
        status = view['status']
        text = msg('settings_orchestrator.check_status', seconds=view['every_seconds'], runs=status['runs'],
                   wakes=status['wakes'], cap=view['daily_wakes'], at=status['last_run_local'] or msg('label.none'),
                   result=msg('checks.result_' + (status['last_result'] or 'none')))
        return text + (' ' + msg('settings_orchestrator.check_paused') if status['paused'] else '')

    def _preparation_named(self, value, allowed):
        """#1097: a reservation the owner names as its notice does, resolved to the one id it fits.

        Only among the rows this operation offers now; a name two of them share is refused
        with both listed, so the owner says which (or uses the notice's button).
        """
        from . import preparations as prep
        rows = [row for row in (self.service.preparations.get(item) for item in dict.fromkeys(allowed)) if row]
        matches = prep.named(rows, value, self.service.home_zone())
        if len(matches) == 1:
            return matches[0]['id']
        if len(matches) > 1:
            listed = '; '.join(f"{self._preparation_label(row, full=False)} = {row['id']}" for row in matches)
            raise SettingsError(msg('settings_orchestrator.preparation_name_ambiguous', listed=listed))
        return value

    def _preparation_operations(self):
        """``(rows, {operation: ids})``: the reservations shown now and what each may be asked to do."""
        from . import preparations as prep
        undoable = prep.Preparations.self_undoable
        states = self._preparation_states()
        rows = [row for row in self.service.preparations.rows() if row.get("state") in states
                or any(undoable(row, change) for change in ("edit", "goal", "check"))]
        operations = {"cancel": prep.ACTIVE_STATES, "accept": (prep.STATE_PROPOSED,), "pause": (prep.STATE_SCHEDULED,),
                      "resume": (prep.STATE_PAUSED,), "restore": (prep.STATE_CANCELLED,),
                      "run_now": (prep.STATE_SCHEDULED, prep.STATE_PAUSED),
                      "edit": (prep.STATE_PROPOSED, prep.STATE_SCHEDULED, prep.STATE_PAUSED)}
        return rows, {operation: tuple(
            row["id"] for row in rows if row["state"] in states_
            or operation == 'restore' and any(undoable(row, change) for change in prep.SELF_CHANGE_OPERATIONS)
            or operation == 'resume' and undoable(row, 'pause')) for operation, states_ in operations.items()}

    @staticmethod
    def _preparation_formats():
        return {"cancel": msg('settings_orchestrator.cancel_reservation_format'),
                "accept": msg('settings_orchestrator.accept_reservation_format'),
                "edit": msg('settings_orchestrator.preparation_edit_format')}

    def _preparations(self):
        """Active reservations and owner schedule operations (#1455, #575)."""
        rows, operations = self._preparation_operations()
        home_zone = self.service.home_zone()  # #1389: read once per snapshot, not once per label
        labels = {row["id"]: self._preparation_label(row, full=False, home_zone=home_zone) for row in rows}
        # #904: the complete reservation list belongs only on cancel, not every operation/option.
        listed = "\n".join(self._preparation_label(row, home_zone=home_zone) for row in rows) or msg('label.none')
        formats = self._preparation_formats()
        result = {}
        for operation, ids in operations.items():
            shown = listed if operation == "cancel" else ", ".join(labels[item] for item in ids) or msg('label.none')
            result[operation] = self._row(operation, "", shown, self._options(ids, labels), format=formats.get(operation))
        return result

    def _reservations(self, reservation=None):
        """#2209: the reservations as the owner's AI reads them: each one once, or one with its whole brief.

        What several reservations share (the operations' formats, the payment texts) is written once.
        """
        try:
            rows, operations = self._preparation_operations()
            home_zone = self.service.home_zone()
            if reservation:
                reservation = self._preparation_named(str(reservation).strip(), [row['id'] for row in rows])
                rows = [row for row in rows if row['id'] == reservation]
                if not rows:
                    raise SettingsError(msg('settings_orchestrator.reservation_unknown'))
            payments = {}
            entries = [self._reservation_entry(row, operations, payments, home_zone, whole=bool(reservation)) for row in rows]
        except SettingsError:
            raise
        except Exception:
            return {"unavailable": UNAVAILABLE_MESSAGE}
        formats = self._preparation_formats()
        return {'reservations': entries, 'payment_texts': {key: text for text, key in payments.items()},
                'operations': {name: {'label': SETTING_LABELS[name], **({'format': formats[name]} if name in formats else {})}
                               for name in operations if any(name in entry['can'] for entry in entries)},
                **({} if reservation else {'note': msg('settings_orchestrator.reservations_note')})}

    def _reservation_entry(self, row, operations, payments, home_zone, *, whole):
        from . import preparations as prep
        from .current_context import redact_known_secrets
        def clean(text):
            return redact_known_secrets(self.store, str(text or ''))
        # Redacted before the cut, so a cut never leaves half a secret unrecognised.
        brief = clean(row.get('goal_text'))
        name = clean(prep.owner_title({**row, 'goal_text': brief}))
        if not whole and len(brief) > RESERVATION_BRIEF_CHARS:
            brief = brief[:RESERVATION_BRIEF_CHARS] + '…'
        entry = {'id': row['id'], 'name': name, 'kind': row['kind'], 'when': clean(prep.schedule_text(row, home_zone)),
                 'state': self._preparation_state(row), 'can': [op for op, ids in operations.items() if row['id'] in ids]}
        if not whole and row['state'] not in prep.ACTIVE_STATES:
            return entry  # An ended one is listed only for what may still be undone; its details are read by id.
        entry.update(offer=clean(row.get('offer_text')), brief=brief, under=self._preparation_under(row))
        if row['state'] in prep.ACTIVE_STATES and row['kind'] == prep.KIND_PREPARE:
            # #1262: whether its runs may pay, by the same rule the payment gate applies.
            entry['payment'] = payments.setdefault(self.service.row_payment_text(row), f'p{len(payments) + 1}')
        if row.get('check_spec'):
            entry['check'] = self._check_status_text(row, home_zone)
        return {key: value for key, value in entry.items() if value or key == 'can'}

    def _connections(self):
        """#183: the Google connections that can be disconnected now, by connector id."""
        labels = {row["id"]: f"{row['label']} ({state_label(row['state'])})"
                  for row in self.service.connection_disconnect_options()}
        telegram = msg("label.connected" if self.service.store.config("telegram", {}).get("enabled")
                       else "settings_orchestrator.not_connected")
        return {"disconnect": self._row("disconnect", "", ", ".join(labels.values()) or msg('label.none'),
                                        self._options(tuple(labels), labels), format=msg('settings_orchestrator.disconnect_format'),
                                        note=DISCONNECT_NOTE),
                "connect_chat": self._row("connect_chat", "", f"Telegram: {telegram}",
                                          self._options(("telegram",), {"telegram": "Telegram"}), note=CONNECT_CHAT_NOTE)}

    def _browser(self):
        """Browser occupancy, waiting login windows and kept desktop sites (names only)."""
        sites = self.service.browser_profile.desktop_sites()
        windows = self.service.open_login_windows()
        occupancy = {"none": msg('settings_orchestrator.browser_idle'), "login": msg('settings_orchestrator.browser_login'), "keepalive": msg('settings_orchestrator.browser_keepalive'),
                     "work": msg('settings_orchestrator.browser_other_work')}[self.service.browser_profile.occupancy()]
        return {"close_login": self._row("close_login", "", msg('settings_orchestrator.browser_occupancy', browser_occupancy=occupancy),
                                         self._options(tuple(windows), windows), format=msg('settings_orchestrator.close_login_format'),
                                         note=msg('settings_orchestrator.close_login_note')),
                "use_mobile": self._row("use_mobile", "", ", ".join(sites) or msg('label.none'),
                                        self._options(sites, {site: site for site in sites})),
                "provider_sign_in": self._provider_sign_in()}

    def _provider_sign_in(self):
        """#636: the switch for signing back in through the provider the owner used, and each recorded site."""
        current = self.service.provider_signin_settings()
        state = "on" if current["enabled"] else "off"
        off = set(current["off_sites"])
        listed = [msg('settings_orchestrator.provider_sign_in_site', site=site, provider=provider,
                      state=VALUE_LABELS["off" if site in off else "on"]) for site, provider in current["sites"].items()]
        values = ["on", "off"]
        labels = {}
        for site in current["sites"]:
            for choice in ("on", "off"):
                values.append(f"{site}|{choice}")
                labels[f"{site}|{choice}"] = msg('settings_orchestrator.provider_sign_in_site_option', site=site,
                                                 state=VALUE_LABELS[choice])
        return self._row("provider_sign_in", state, " · ".join([VALUE_LABELS[state], *listed]), self._options(values, labels),
                         format=msg('settings_orchestrator.provider_sign_in_format'),
                         note=msg('settings_orchestrator.provider_sign_in_note'))

    def _skills(self):
        """#961: the switch, and the installed skills for ``add`` / ``remove`` (names and pinned sources only)."""
        status = self.service.skills_status()
        enabled = "on" if status.get("enabled") else "off"
        rows = status.get("skills") or []
        listed = ", ".join((f"{row['skill']} ({row['source']})" if row.get('enabled') else msg('settings_orchestrator.skill_disabled', skill=row['skill'], source=row['source'])) for row in rows) or msg('label.none')
        # #1600: an owner skill is named by its full id, so it never reads as an installed skill of the same name.
        removable = [row["skill"] if row.get("owner_skill") else row["skill"].split("/", 1)[1]
                     for row in rows if not row["skill"].startswith("agentos/")]
        # #963: Still's published reference skills, listed even while skills are off, addable by name.
        available = [{key: row[key] for key in ("name", "description", "address", "installed")}
                     for row in status.get("available") or ()]
        return {"enabled": self._row("enabled", enabled, VALUE_LABELS[enabled], self._options(("on", "off")),
                                    required_skills=[item['skill']+'@'+item['digest'] for item in rows if item.get('enabled') and item.get('digest')]),
                "add": self._row("add", "", listed, None,
                                 format=msg('settings_orchestrator.skill_source_format'),
                                 note=SKILL_ADD_NOTE, available=available),
                "remove": self._row("remove", "", ", ".join(removable) or msg('label.none'), None, format=msg('settings_orchestrator.skill_name_format'),
                                    installed=removable)}


    def _model_lists(self):
        rows = self.store.config("decision_model_lists", {})
        return rows if isinstance(rows, dict) else {}

    def _judgment_ai(self):
        from .decision_routes import ROUTE_NAMES, known_models
        status = self.service.decision_routes.status()
        active, mode = status.get("active") or {}, status.get("mode")
        route = active.get("engine") if active.get("transport") == "subscription_cli" else (
            active.get("provider") if active.get("transport") == "direct_api" else "")
        model = active.get("requested_model") or ""
        models = known_models(route, self._model_lists()) if route else []
        return {"mode": self._row("mode", mode, JUDGMENT_MODE_LABELS.get(mode) or VALUE_LABELS.get(mode, mode or "-"),
                                  self._options(("follow_main", "off"), JUDGMENT_MODE_LABELS)),
                "model": self._row("model", model, model or msg('label.default_model'), self._options(models),
                                   route=ROUTE_NAMES.get(route, route or "-"),
                                   note=msg('settings_orchestrator.judgment_model_note') if mode == "follow_main" else ""),
                "effective": (status.get("effective") or {}).get("text") or ""}

    @staticmethod
    def _ready_route(row):
        """A Main AI route already connected and checked: the only switch targets (#814)."""
        if (row.get("check") or {}).get("state") != "ok":
            return False
        if row.get("kind") == "subscription":
            return bool(row.get("installed")) and (row.get("login") or {}).get("state") != "signed-out"
        return bool((row.get("key") or {}).get("saved"))

    def _main_ai(self):
        from .decision_routes import known_models
        from .main_ai import API_ROUTES, SUBSCRIPTION_ROUTES
        status = self.service.main_ai.status()
        current, routes = status.get("current") or "", status.get("routes") or []
        names = {row["id"]: row["name"] for row in routes}
        options = [{"value": row["id"], "label": row["name"], "destination": row.get("destination") or ""}
                   for row in routes if self._ready_route(row)]
        row = next((item for item in routes if item["id"] == current), {})
        model = row.get("model") or ""
        selectable = (current in SUBSCRIPTION_ROUTES and row.get("model_selectable")) or current in API_ROUTES
        models = known_models(current, self._model_lists()) if selectable else []
        return {"route": self._row("route", current, names.get(current) or (msg('label.other_connection') if current else msg('label.none')), options,
                                   note=msg('settings_orchestrator.main_route_note')),
                # #36 review: a subscription CLI's own default ('') is a choice too, so undo can return to it.
                "model": self._row("model", model, model or msg('label.default_model'),
                                   ([{"value": "", "label": msg('label.default_model')}] if current in SUBSCRIPTION_ROUTES
                                    and selectable else []) + self._options(models)),
                "together": self._together_row(status.get("together") or {}, names)}

    def _together_row(self, together, names):
        """#1425: "use connected AIs together": ``off``, or the ticked CLIs' ids joined by commas.

        Options are ``off`` and each CLI that may join now; ``unavailable`` names
        each one that may not, with the reason, so the AI can tell the owner why.
        """
        value = ",".join(together.get("routes") or ()) if together.get("enabled") else "off"
        label = (msg('main_ai.together_on', names=', '.join(names.get(item, item) for item in together.get("routes") or ()))
                 if value != "off" else VALUE_LABELS["off"])
        candidates = [row for row in together.get("candidates") or () if row.get("reason") != "main_ai"]
        options = self._options(("off",)) + [{"value": row["id"], "label": row["name"], "destination": row["destination"]}
                                             for row in candidates if row["joinable"]]
        return self._row("together", value, label, options, note=msg('main_ai.together_note'),
                         unavailable=[{"value": row["id"], "label": row["name"], "reason": row["reason_text"]}
                                      for row in candidates if not row["joinable"]])

    def _together_value(self, value):
        """The canonical ``together`` value, or a refusal naming the AI and why (#1425).

        ``off``; ``on`` (the ticked AIs again); or AI ids or names, comma separated.
        """
        from .main_ai import MainAiError
        if value.casefold() == "off":
            return "off"
        main_ai = self.service.main_ai
        status = main_ai.status()
        rows = (status.get("together") or {}).get("candidates") or []
        if value.casefold() == "on":
            wanted = None
        else:
            names = {key: item["id"] for item in rows for key in (item["id"].casefold(), item["name"].casefold())}
            parts = [part.strip().casefold() for part in value.split(",") if part.strip()]
            if not parts or any(part not in names for part in parts):
                raise SettingsError(msg('main_ai.together_unknown', listed=", ".join(item["id"] for item in rows)))
            wanted = [names[part] for part in parts]
        try:
            return ",".join(main_ai.together_choice(True, wanted, status))
        except MainAiError as exc:
            raise SettingsError(str(exc)) from None

    @staticmethod
    def _category_line(category, row):
        if row.get("unavailable"):
            return msg(_CATEGORY_LINE_IDS[category], details=row['unavailable'])
        parts = [(msg(_SETTING_VALUE_IDS[item['label']], value=item['value_label'])
                  if item['label'] in _SETTING_VALUE_IDS else f"{item['label']}: {item['value_label']}") for item in row.values() if isinstance(item, dict)]
        line = msg(_CATEGORY_LINE_IDS[category], details=' · '.join(parts))
        return msg(_CATEGORY_LINE_IDS[category] + '_effective', details=' · '.join(parts), effective=row['effective']) if row.get('effective') else line

    def _normalized(self, category, setting, value, *, work_id=None, snapshots=None):
        """The canonical allowed value, or a fail-closed ``SettingsError`` (#814).

        ``snapshots`` is one read-only sweep's category snapshots, so a sweep over many drafts reads each
        category once (#2130); without it the current state is read.
        """
        if not isinstance(category, str) or not isinstance(setting, str):
            raise SettingsError(UNKNOWN_SETTING_MESSAGE)
        if category == "connections" and setting not in ("disconnect", "connect_chat"):
            raise SettingsError(RETIRED_CONTROL_MESSAGE)
        # #208: work mode is switched only by the owner in Settings on the Mac, never by a proposal.
        if category == "work_mode":
            raise SettingsError(msg('work_mode.local_only'))
        if category not in SETTINGS or setting not in SETTINGS[category] or self.service is None:
            raise SettingsError(UNKNOWN_SETTING_MESSAGE)
        if isinstance(value, bool) and setting == "enabled":
            value = "on" if value else "off"
        if isinstance(value, int) and not isinstance(value, bool) and setting in ("daily_calls", "replay_runs"):
            value = str(value)
        max_chars = (8192 if category == 'standing_delegations' else 4000
                     if setting == 'connect' and category in ('ai_connections','api_connections')
                     or (category, setting) == ('preparations', 'edit') else MAX_VALUE_CHARS)
        if not isinstance(value, str) or len(value) > max_chars:
            raise SettingsError(msg('settings_orchestrator.invalid_value'))
        value = value.strip()
        from .api_input import reviewed_endpoints
        from .current_context import redact_known_secrets
        public = reviewed_endpoints(value) if (category, setting) == ('api_connections', 'connect') else ()
        if redact_known_secrets(self.store, value, public=public) != value:
            raise SettingsError(msg('api_input.public_only') if (category, setting) == ('api_connections', 'connect')
                                else CREDENTIAL_VALUE_MESSAGE)
        row = snapshots.get(category) if snapshots is not None else None
        if row is None:
            row = self._snapshot(category)
            if snapshots is not None:
                snapshots[category] = row
        if row.get("unavailable"):
            raise SettingsError(row["unavailable"])
        if category == 'standing_delegations':
            return self._standing_value(setting, value, row), row
        if (category, setting) == ('preparations', 'edit'):
            from . import preparations as prep
            try:
                changes = json.loads(value)
            except (ValueError, TypeError):
                raise prep.PreparationRefusal('invalid_edit') from None
            if not isinstance(changes, dict) or not isinstance(changes.get('id'), str):
                raise prep.PreparationRefusal('invalid_edit')
            current = self.service.preparations.get(changes['id'])
            if current is None:
                raise prep.PreparationRefusal('not_found')
            if current['state'] == prep.STATE_RUNNING:
                raise prep.PreparationRefusal('already_running')
            if current['state'] not in (prep.STATE_PROPOSED, prep.STATE_SCHEDULED, prep.STATE_PAUSED):
                raise prep.PreparationRefusal('invalid_state')
            # #619 (Codex on #626): the draft binds the preparation's identity, not its schedule, so
            # what an edit would otherwise resolve from the current row at apply time is fixed here.  A
            # wall-clock time (an offset-free ``due`` or ``until``, a rule or a recurrence) is read in a
            # timezone: the one it was resolved in is bound beside the change (``BOUND_TIMEZONE``, in
            # the digest), never passed on as a requested timezone edit, so a recurrence-only edit keeps
            # its stored ``due_at`` as before.  A timezone changed since makes the draft stale here, when
            # it is applied, and nothing applies.  ``due_at`` stays unbound: a watch run advancing it
            # does not make the draft stale.
            bound = changes.get(BOUND_TIMEZONE)
            if bound is not None and bound != current['timezone']:
                raise SettingsError(STALE_MESSAGE)
            requested = {k: v for k, v in changes.items() if k not in ('id', BOUND_TIMEZONE)}
            if bound is None and 'timezone' not in requested and set(requested) & {'due', 'until', 'rrule', 'recurrence'}:
                changes[BOUND_TIMEZONE] = current['timezone']
            edited = self.service.preparations.preview_edit(current, requested, self.service.preparations.clock())
            if current['recurrence'] == prep.RECURRENCE_WINDOW:
                # Bind the resolved count the owner will see, including when
                # max_runs was omitted or empty. A later re-derivation is stale.
                changes['max_runs'] = edited['max_runs']
            return json.dumps(changes, sort_keys=True, ensure_ascii=False), row
        if (category, setting) == ('api_connections', 'connect'):
            from .api_input import value as api_value
            return api_value(self.store, value), row
        if (category, setting) == ("ai_connections", "connect"):
            try:
                return self.service.mcp_setup_value(value), row
            except ValueError as exc:
                raise SettingsError(str(exc)) from None
        if (category, setting) == ("main_ai", "together"):
            return self._together_value(value), row
        if (category, setting) == ("current_context", "timezone"):
            from .context_observations import valid_timezone
            try:
                return valid_timezone(canonical_timezone(value)), row
            except ValueError as exc:
                raise SettingsError(msg('settings_orchestrator.error_unchanged', exc=exc)) from None
        if (category, setting) in TRUST_SETTINGS:
            return self._trust_value(setting, value, row), row
        if (category, setting) in (("skills", "add"), ("skills", "remove")):
            from .skills import SkillError
            try:
                return self.service.skill_setting_value(setting, value), row
            except SkillError as exc:
                raise SettingsError(msg('settings_orchestrator.error_unchanged', exc=exc)) from None
        if setting == "replay_runs":
            from .owner_model import MAX_REPLAY_RUNS
            if not value.isascii() or not value.isdigit() or not 0 <= int(value) <= MAX_REPLAY_RUNS:
                raise SettingsError(msg('settings_orchestrator.invalid_replay_runs', limit=MAX_REPLAY_RUNS))
            return str(int(value)), row
        if setting == "daily_calls":
            from .owner_model import MAX_DAILY_CALLS
            if category == 'scheduled_work':
                from .preparations import MAX_SCHEDULED_DAILY_CALLS as MAX_DAILY_CALLS
            if not value.isascii() or not value.isdigit() or not 0 <= int(value) <= MAX_DAILY_CALLS:
                raise SettingsError(msg('settings_orchestrator.invalid_daily_calls', limit=MAX_DAILY_CALLS))
            return str(int(value)), row
        allowed = [option["value"] for option in row[setting]["options"] or ()]
        if (category, setting) == ('preparations', 'pause') and work_id:
            preparations = self.service.preparations
            if preparations.owns_running(preparations.get(value), self.store.job(work_id)):
                allowed.append(value)
        if category == 'preparations' and value not in allowed:
            value = self._preparation_named(value, allowed)
        if value not in allowed:
            # #1241: reservation ids are internal; the owner reads what could not be changed and why.
            if category == 'preparations':
                names = {option["value"]: option["label"] for option in row[setting]["options"] or ()}
                listed = "; ".join(dict.fromkeys(names[item] for item in allowed if item in names))
                key = 'settings_orchestrator.choice_gone_listed' if listed else 'settings_orchestrator.choice_gone'
                raise ChoiceUnavailable(msg(key, label=_CHANGE_LABELS[category, setting], listed=listed))
            listed = ", ".join(allowed) or msg('settings_orchestrator.none_available_now')
            raise ChoiceUnavailable(msg('settings_orchestrator.invalid_choice', label=_CHANGE_LABELS[category, setting], listed=listed))
        return value, row

    def _trust_value(self, setting, value, row):
        """#1297: the canonical scoped trust value, or a fail-closed error.

        Trust drafts name the engine, connection kind and stable identity so a
        confirmation for one hand cannot be replayed on another hand with the
        same display name.
        """
        from . import owner_mcp, trust_record
        parts = [part.strip() for part in value.split("|")]
        if setting == "servers":
            if len(parts) != 2 or parts[0] not in owner_mcp.ENGINES:
                raise SettingsError(msg('settings_orchestrator.invalid_servers_format'))
            names = [name.strip() for name in parts[1].split(",") if name.strip()]
            offered = set(row["servers"]["available"].get(parts[0]) or ())
            missing = [name for name in names if name not in offered]
            if missing:
                raise SettingsError(msg('settings_orchestrator.unknown_servers', engine=parts[0], missing=', '.join(missing), available=', '.join(sorted(offered)) or msg('label.none')))
            if not all(owner_mcp.valid_name(name) for name in names) or len(set(names)) > owner_mcp.MAX_SERVERS:
                raise SettingsError(msg('settings_orchestrator.invalid_server_names', limit=owner_mcp.MAX_SERVERS))
            if names == row["servers"]["confirmed"].get(parts[0]):
                raise SettingsError(msg('settings_orchestrator.servers_unchanged', engine=parts[0]))
            return f"{parts[0]}|{','.join(dict.fromkeys(names))}"
        if len(parts) < 3 or parts[0] not in trust_record.ENGINES or parts[1] not in trust_record.KINDS \
                or not trust_record.valid_hand(parts[2]):
            raise SettingsError(msg('settings_orchestrator.invalid_connection_name'))
        try:
            target = trust_record.connection(parts[0], parts[1], parts[2], parts[2])
        except ValueError:
            raise SettingsError(msg('settings_orchestrator.invalid_connection_scope')) from None
        current = trust_record.hand(self.store, target)
        if setting in ("undo", "forget", "restore"):
            offered = {option['value'] for option in row[setting].get('options') or ()}
            if '|'.join(parts) not in offered:
                raise SettingsError(msg('settings_orchestrator.trust_record_unavailable'))
        elif setting == "review":
            if len(parts) != 5 or not trust_record.valid_operation(parts[3]) or parts[4] not in trust_record.CLASSES:
                raise SettingsError(msg('settings_orchestrator.invalid_review_format'))
            if (current.get("operations") or {}).get(parts[3]) == parts[4]:
                raise SettingsError(msg('settings_orchestrator.operation_unchanged'))
        elif setting == "money":
            if len(parts) != 4 or parts[3] not in ("on", "off"):
                raise SettingsError(msg('settings_orchestrator.invalid_money_format'))
            if bool(current.get("money")) == (parts[3] == "on"):
                raise SettingsError(msg('settings_orchestrator.money_unchanged'))
        else:
            if len(parts) != 4 or parts[3] not in trust_record.RUNGS:
                raise SettingsError(msg('settings_orchestrator.invalid_rung_format'))
            if parts[3] == "mandate" and current.get("money"):
                raise SettingsError(msg('settings_orchestrator.money_mandate_refused'))
            if (current.get("rung") or trust_record.default_rung(bool(current.get("money")))) == parts[3]:
                raise SettingsError(msg('settings_orchestrator.rung_unchanged'))
        return "|".join(parts)

    def _trust_summary(self, setting, after):
        parts = after.split("|")
        if setting == "servers":
            return (msg('settings_orchestrator.servers_summary', engine=parts[0], servers=parts[1].replace(',', ', ')) if parts[1]
                    else msg('settings_orchestrator.servers_disable_summary', engine=parts[0]))
        if setting == "review":
            return msg(
                'settings_orchestrator.review_summary',
                connection=parts[2],
                engine=parts[0],
                kind=parts[1],
                operation=parts[3],
                action_class=TRUST_CLASS_LABELS[parts[4]],
            )
        if setting == "money":
            return msg(
                'settings_orchestrator.money_mark_summary' if parts[3] == 'on' else 'settings_orchestrator.money_unmark_summary',
                connection=parts[2],
                engine=parts[0],
                kind=parts[1],
            )
        if setting == 'undo':
            from . import trust_record
            current = trust_record.hand(self.store, trust_record.connection(*parts[:3]))
            previous = trust_record.undo_snapshot(current, parts[3])
            return msg('settings_orchestrator.undo_summary', record=trust_record.describe({**current, **previous}))
        if setting == 'restore':
            option = next(item for item in self._ai_connections()['restore']['options'] if item['value'] == after)
            return msg('settings_orchestrator.restore_summary', record=option['label'])
        if setting == 'forget':
            return msg('settings_orchestrator.forget_summary', connection=parts[2], engine=parts[0], kind=parts[1])
        return msg('settings_orchestrator.rung_summary', connection=parts[2], engine=parts[0], kind=parts[1], rung=TRUST_RUNG_LABELS[parts[3]])

    def _trust_before(self, setting, after):
        """Current value for the exact scoped trust target in a draft."""
        from . import owner_mcp, trust_record
        parts = after.split("|")
        if setting == "servers":
            return f"{parts[0]}|{','.join(owner_mcp.confirmed(self.store, parts[0]))}"
        target = trust_record.connection(parts[0], parts[1], parts[2], parts[2])
        current = trust_record.hand(self.store, target)
        # Every authority revision invalidates old drafts, including an ABA change or forget/restore.
        return current['revision'] + ':' + current['state'] + ':' + current['epoch']

    def _before(self, category, setting, value, row):
        if category == 'write_allowances':
            from .self_set_writes import allowance, connections
            return json.dumps({'allowance': allowance(self.service,value), 'connection': connections(self.service).get(value)}, sort_keys=True)
        if category == 'payment_autonomy':
            return row[setting]['value'] + MODEL_ROUTE_SEP + str(row[setting]['revision'])
        if category == 'standing_delegations':
            return row['add']['revision']
        if (category, setting) == ('api_connections', 'connect'):
            from .api_input import before
            return before(self.store, value)
        if (category, setting) == ("ai_connections", "connect"):
            return self.service.mcp_setup_before(value)
        if (category, setting) == ("connections", "connect_chat"):
            # #438: bound to whether Telegram is connected, so a connect from Settings since makes it stale.
            return f"telegram:{'connected' if self.service.store.config('telegram', {}).get('enabled') else 'disconnected'}"
        if category == "connections":
            # #183: bound to the connection's state and revision, so a reconnect or disconnect since makes it stale.
            return self.service.connection_disconnect_before(value)
        if (category, setting) == ("browser", "use_mobile"):
            return self.service.browser_profile.layout_for(value)
        if (category, setting) == ("browser", "provider_sign_in"):
            # #636: the switch the value names, as it is now (every site, or the one site).
            current = self.service.provider_signin_settings()
            site, sep, _state = value.rpartition("|")
            if not sep:
                return "on" if current["enabled"] else "off"
            return f"{site}|{'off' if site in current['off_sites'] else 'on'}"
        if category == "browser":
            # #1572: bound to the login's state; the value already names the exact window.
            work_id = value.partition("|")[0]
            return f"{value}:{(self.service._browser_login(work_id) or {}).get('state')}"
        if category == "preparations":
            # #619 (owner decision 2026-11-03): an approval binds to the exact action, never unrelated state.
            # Each operation binds what it authorizes (``PREPARATION_BINDINGS``): cancel, pause and edit the
            # preparation's identity (id, kind, goal; an edit's resolved change is ``after``), so a run
            # advancing its next due time does not make them stale; run_now also what one run uses; accept
            # and resume the whole schedule the owner was shown (a proposal or a paused one has no runs to
            # advance it), so a schedule change since makes them stale (Codex P1 on #626).  Whether the
            # operation still applies is the operation's own check when it runs.  Digest only.
            preparation_id = json.loads(value)['id'] if setting == 'edit' else value
            current = self.service.preparations.get(preparation_id) or {}
            bound = {key: current.get(key) for key in PREPARATION_BINDINGS[setting]}
            if setting == 'restore':
                # #1616: restoring a revised-away row stops the row that revised it; the draft binds that row too.
                successor = self.service.preparations.revised_by(preparation_id)
                if successor:
                    bound['revised_by'] = {key: successor.get(key) for key in ('id', 'goal_text', 'updated_at')}
            return hashlib.sha256(json.dumps(bound, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if (category, setting) in MODEL_SETTINGS:
            # #619 (Codex P1 on #626): a model change is applied on the route current at apply time, so
            # the route it was proposed on is bound too; a route switch before the owner confirms makes
            # the draft stale instead of setting that model on another provider.
            return row[setting]["value"] + MODEL_ROUTE_SEP + self._model_route(category)
        return self._trust_before(setting, value) if (category, setting) in TRUST_SETTINGS else row[setting]["value"]

    def _model_route(self, category):
        """The route a ``model`` change of ``category`` would be applied on now (#619)."""
        if category == "main_ai":
            return str(self.service.main_ai.current() or "")
        active = self.service.decision_routes.status().get("active") or {}
        return f"{active.get('transport') or ''}:{active.get('engine') or active.get('provider') or ''}"

    @staticmethod
    def _shown_before(category, setting, before):
        """The current value a draft's ``before`` names, without what it is only bound to (#619)."""
        return before.split(MODEL_ROUTE_SEP, 1)[0] if (category, setting) in MODEL_SETTINGS or category == "payment_autonomy" else before

    def _describe(self, category, setting, value, row):
        options = {option["value"]: option["label"] for option in row[setting].get("options") or ()}
        # #675: preparation values are identities/JSON, never an owner-facing fallback.
        if category == "preparations":
            if setting == "edit":
                return self._edit_summary(value)
            from . import preparations as prep
            from .current_context import redact_known_secrets
            current = self.service.preparations.get(value)
            # #904: the draft the owner confirms names the reservation in full, not its short option label.
            # #1612: a cancel or pause only has to identify it (title and schedule); accept, resume, run_now
            # and restore add its offer and payment standing.  #1614: never the run's brief (the AI's
            # instruction): the owner read it folded in the proposal, and the draft still binds it.
            if current and value in options:
                label = self._preparation_label(current, full=setting not in ('cancel', 'pause'), brief=False)
                successor = self.service.preparations.revised_by(value) if setting == 'restore' else None
                if successor:
                    # #1616: the preview names the row that stops, so the owner confirms exactly what runs.
                    label += ' ' + msg('settings_orchestrator.restore_in_place_of',
                                       title=redact_known_secrets(self.store, prep.owner_title(successor)))
                return label
            return options.get(value) or (redact_known_secrets(self.store, prep.owner_title(current))
                                          if current else msg('settings_orchestrator.value_not_set'))
        if category == 'scheduled_work':
            return msg('scheduled_budget.value', value=value)
        if (category, setting) == ("main_ai", "together") and value != "off":
            # #1425: the AIs a ticked choice names, never their ids.
            names = {item["id"]: item["name"] for item in (self.service.main_ai.status().get("together") or {}).get("candidates") or ()}
            return msg('main_ai.together_on', names=', '.join(names.get(item, item) for item in value.split(',')))
        if setting == "daily_calls":
            return msg('settings_orchestrator.call_count', value=value)
        if setting == "replay_runs":
            return msg('settings_orchestrator.replay_runs_value', value=value)
        return options.get(value) or VALUE_LABELS.get(value) or value or msg('settings_orchestrator.value_not_set')

    def _edit_summary(self, after):
        """A schedule edit in the owner's words: its name, the schedule now and after (never the draft's JSON)."""
        from . import preparations as prep
        from .current_context import redact_known_secrets
        changes = json.loads(after)
        current = self.service.preparations.get(changes['id'])
        requested = {key: value for key, value in changes.items() if key not in ('id', BOUND_TIMEZONE)}
        edited = {**current, **self.service.preparations.preview_edit(current, requested, self.service.preparations.clock())}
        if 'max_runs' in requested and edited['max_runs'] != requested['max_runs']:
            raise SettingsError(STALE_MESSAGE)
        home_zone = self.service.home_zone()
        return msg('settings_orchestrator.preparation_edit_summary',
                   title=redact_known_secrets(self.store, prep.owner_title(current)),
                   before=prep.schedule_text(current, home_zone), after=prep.schedule_text(edited, home_zone))

    def _preparation_receipt(self, setting, after):
        """#701: what an applied reservation operation did, in the owner's words, never its question."""
        from . import preparations as prep
        from .current_context import redact_known_secrets
        current = self.service.preparations.get(json.loads(after)['id'] if setting == 'edit' else after)
        if not current:
            return None
        title = redact_known_secrets(self.store, prep.owner_title(current))
        if setting == 'edit':
            return msg('settings_orchestrator.preparation_edit_receipt', title=title,
                       after=prep.schedule_text(current, self.service.home_zone()))
        receipt = msg('settings_orchestrator.preparation_receipt_' + setting, reservation=title)
        stopped = self.service.preparations.undo_stopped(current['id']) if setting == 'restore' else None
        if stopped:
            receipt += ' ' + msg('settings_orchestrator.restore_in_place_of',
                                 title=redact_known_secrets(self.store, prep.owner_title(stopped)))
        return receipt

    @staticmethod
    def _digest(row):
        body = {key: row.get(key) for key in ("id", "owner", "channel", "category", "setting", "before", "after", "expires_at")}
        if row.get('category') in ('payment_autonomy','write_allowances','standing_delegations'):
            body.update(work_id=row.get('work_id'), effect=row.get('effect'), note=row.get('note'))
        if row.get('category') == 'standing_delegations' and row.get('setting') in STANDING_SCOPE_SETTINGS:
            # Older previews omitted expiry precision, the narrowed root or ledger setup.
            body['scope_preview_version'] = 2
        if "setup_guard" in row:
            body.update(work_id=row.get("work_id"), setup_guard=row["setup_guard"])
        if "continue_work" in row:
            body["continue_work"] = row["continue_work"]
        if "required_skill" in row:
            body["required_skill"] = row["required_skill"]
        if "recovery_of" in row:
            body["recovery_of"] = row["recovery_of"]
        if "observe_only" in row:
            body["observe_only"] = row["observe_only"]
        if "undo_of" in row:
            body["undo_of"] = row["undo_of"]
        if 'ledger_observation' in row:
            body.update(ledger_observation=row['ledger_observation'], effect=row['effect'])
        if "continuation" in row:
            body.update(work_id=row.get("work_id"), continuation=row["continuation"])
        return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    @staticmethod
    def _api_exact(data, masked, in_code):
        """Every authority detail of a code-run connection draft, shown whole under its plain summary (#1940)."""
        lines = [msg('settings_orchestrator.api_exact_hosts', hosts=', '.join(data['hosts']))]
        if masked:
            lines.append(msg('settings_orchestrator.api_values_masked', labels=masked))
        if in_code:
            lines.append(msg('settings_orchestrator.api_values_in_code', labels=in_code))
        if data['reads']:
            lines.append(msg('settings_orchestrator.api_reads', reads=', '.join(data['reads'])))
        for read in data.get('ledger_reads') or ():
            # #1831: the owner reviews where a line's ledger takes its figures from.
            lines.append(msg('settings_orchestrator.api_ledger_read', read=f"GET {read['host']}{read['path']}",
                             params=', '.join(f'{key}={value}' for key, value in read['params'].items()) or '-',
                             values=', '.join(f'{key} {path}' for key, path in read['values'].items())))
        lookup = data.get('balance_lookup')
        if lookup:
            lines.append(msg('owner_roots.ledger_lookup_preview', url=f"https://{lookup['host']}{lookup['path']}",
                             params=', '.join(f'{key}={value}' for key, value in lookup['params'].items()) or '-',
                             headers=', '.join(f"{key} ({value['scheme']} {value['field']})"
                                               for key, value in lookup['headers'].items()) or '-'))
            if exchange := lookup.get('exchange'):
                body = {**exchange['fixed'], **{item['key']: '{{' + item['field'] + '}}'
                                                for item in exchange['fields']}}
                lines.append(msg('owner_roots.ledger_exchange_preview', read=exchange['read'],
                                 fields=', '.join(f'{key}={value}' for key, value in body.items()),
                                 path=exchange['response_path'], header=exchange['header'],
                                 scheme=exchange['scheme'] or '-'))
        for order in data.get('order_fields') or ():
            # #1832: the owner reviews where an order's price and quantity are read from.
            lines.append(msg('settings_orchestrator.api_order_fields',
                             request=f"{order['method']} {order['host']}{order['path']}",
                             price=order['price'], quantity=order['quantity']))
        return '\n'.join(lines)

    def propose(self, owner, channel, category, setting, value, reason=None, work_id=None, *, continue_work=False, _recovery_of=None, _observe_only=False, required_skill=None, _undo_of=None, _ledger_observation=None):
        """A digest-bound draft of one owner setting change; applies nothing (#814)."""
        if not isinstance(owner, str) or not owner or not isinstance(channel, str) or not channel:
            raise SettingsError(msg('settings_orchestrator.check_owner_channel'))
        if reason is not None and not isinstance(reason, str):
            raise SettingsError(msg('settings_orchestrator.invalid_reason'))
        if not isinstance(continue_work, bool):
            raise SettingsError(msg('settings_orchestrator.invalid_continue_work'))
        if continue_work and (not work_id or not (
                category == "skills" and (setting == "add" or setting == "enabled" and value == "on")
                or setting == 'connect' and category in ('ai_connections', 'api_connections'))):
            raise SettingsError(msg('settings_orchestrator.resume_unsupported'))
        ledger_before = None
        if (category, setting) == ('api_connections', 'connect'):
            from .api_input import expand_ledger_update
            value, ledger_before = expand_ledger_update(self.store, value)
        after, row = self._normalized(category, setting, value, work_id=work_id)
        if category == 'standing_delegations' and setting in STANDING_SCOPE_SETTINGS and work_id:
            from .quickstart_store import owner_words_work
            job = self.store.job(work_id) or {}
            if not owner_words_work(job) or self.service.owner_settings_request(job) is None:
                raise SettingsError(msg('owner_roots.standing_owner_only'))
        if (category == 'payment_autonomy' and after == 'on' or category == 'write_allowances' and setting == 'allow') and work_id:
            job = self.store.job(work_id) or {}
            if self.service.owner_settings_request(job) is None:
                raise SettingsError(msg('write_allowances.owner_only' if category=='write_allowances' else 'payment_autonomy.owner_only'))
        if (category, setting) == ("connections", "connect_chat"):
            # #438: the token is typed in the terminal that asked; no other conversation can show that prompt.
            if not self.service.terminal_surface.in_conversation(channel):
                raise SettingsError(CONNECT_CHAT_TERMINAL_ONLY)
            if self.service.store.config("telegram", {}).get("enabled"):
                raise SettingsError(msg('settings_orchestrator.telegram_already_connected'))
        if continue_work and setting == "enabled":
            if not isinstance(required_skill, str) or required_skill not in row["enabled"].get("required_skills", []):
                raise SettingsError(msg('settings_orchestrator.select_required_skill'))
        elif required_skill is not None:
            raise SettingsError(msg('settings_orchestrator.unexpected_required_skill'))
        if continue_work and (category, setting) == ("ai_connections", "connect") and not json.loads(after)["required_tools"]:
            raise SettingsError(msg('settings_orchestrator.missing_required_tools'))
        before = self._before(category, setting, after, row)
        if ledger_before is not None and ledger_before != before:
            raise SettingsError(STALE_MESSAGE)
        if after == self._shown_before(category, setting, before):
            raise SettingsError(msg('settings_orchestrator.setting_unchanged', label=_CHANGE_LABELS[category, setting], value=self._describe(category, setting, after, row)))
        exact_values = ''
        exact_catalog = False  # whether ``exact_values`` is Still's own catalog lines
        if (category, setting) == ("skills", "add"):
            from .skills import SkillError
            try:
                candidate = self.service.skill_candidate(after)
            except SkillError as exc:
                raise SettingsError(msg('settings_orchestrator.error_unchanged', exc=exc)) from None
            if not candidate['supported']:
                raise SettingsError(msg('skills.not_added', reasons=' / '.join(candidate['refused'])))
            skills = self.service.skills_status()
            name = candidate['name']
            replacing = any(row["skill"].split("/", 1)[-1] == name and not row["skill"].startswith("agentos/")
                            for row in skills.get("skills") or ())
            summary = (msg('owner_skills.switch_on_summary', name=name) if candidate.get('owner_skill') else msg(
                'settings_orchestrator.skill_replace_summary' if replacing else 'settings_orchestrator.skill_add_summary',
                name=name,
                licence=self.service._redact_known_secrets(candidate['licence']),
            ))
            exact_values = after
            if not skills.get("enabled"):
                summary = msg('settings_orchestrator.skill_enable_summary', summary=summary)

        elif (category, setting) == ("skills", "remove"):
            summary = msg('settings_orchestrator.skill_remove', after=after)
        elif (category, setting) == ("connections", "connect_chat"):
            summary = msg('settings_orchestrator.connect_chat_summary')
        elif category == "connections":
            summary = msg('settings_orchestrator.disconnect_summary', connection=self._describe(category, setting, after, row))
        elif (category, setting) == ("browser", "use_mobile"):
            summary = msg('settings_orchestrator.use_mobile_summary', site=after)
        elif (category, setting) == ("browser", "provider_sign_in"):
            summary = msg('settings_orchestrator.provider_sign_in_summary', choice=self._describe(category, setting, after, row))
        elif category == "browser":
            summary = (msg('settings_orchestrator.close_login_summary', window=self._describe(category, setting, after, row)))
        elif (category, setting) == ("preparations", "edit"):
            summary = self._edit_summary(after)
        elif category == "preparations":
            summary = (msg('settings_orchestrator.cancel_reservation_summary', reservation=self._describe(category, setting, after, row)) if setting == "cancel"
                       else msg('settings_orchestrator.accept_reservation_summary', reservation=self._describe(category, setting, after, row)) if setting == "accept"
                       else msg('settings_orchestrator.preparation_change_summary', reservation=self._describe(category, setting, after, row),
                                operation=_CHANGE_LABELS[category, setting]))
        elif (category, setting) == ('api_connections', 'connect'):
            data = json.loads(after)
            if 'fields' in data:
                # #1380: a code-run secret set; the owner sees what each value is and how code uses it.
                # #519: in the owner's words, one fact per line; every authority detail the draft carries
                # (destinations, which values code sees, the requests sent without approval, money) is kept.
                from . import api_requests
                from .api_input import kept_fields, reviewed_reads_update
                reads_only = reviewed_reads_update(api_requests.slots(self.store).get(data['name']), data)
                kept = kept_fields(self.service.store, data)

                def labels(items):
                    return ', '.join(item['label'] for item in items)
                asked = [item for item in data['fields'] if item['name'] not in kept]
                masked = [item for item in data['fields'] if item['use'] == 'header_or_body']
                in_code = [item for item in data['fields'] if item['use'] == 'in_code']
                # #1940: the body says what changes in plain words; every exact detail (paths, parameters, value
                # paths) is in the same message as ``exact_values``, folded where the surface can fold.
                ledger_reads = data.get('ledger_reads') or ()
                if ledger_before is not None:
                    lines = [msg('settings_orchestrator.api_ledger_update' if ledger_reads
                                 else 'settings_orchestrator.api_lookup_update', name=data['name'])]
                else:
                    lines = [msg('settings_orchestrator.api_code_title', name=data['name'], hosts=', '.join(data['hosts']))]
                    if asked and not reads_only:
                        lines.append(msg('settings_orchestrator.api_values_to_enter', labels=labels(asked)))
                    if kept:
                        lines.append(msg('settings_orchestrator.api_values_kept',
                                         labels=labels(item for item in data['fields'] if item['name'] in kept)))
                    if masked:
                        lines.append(msg('settings_orchestrator.api_values_masked', labels=labels(masked)))
                    if in_code:
                        lines.append(msg('settings_orchestrator.api_values_in_code', labels=labels(in_code)))
                    if data['reads']:
                        lines.append(msg('settings_orchestrator.api_reads_plain', count=len(data['reads'])))
                # One catalog line per figure: a surface translates whole lines only.
                if _ledger_observation is not None:
                    lines.append(msg('owner_roots.ledger_sample_preview'))
                    lines.extend(msg('line_ledger.figure_value_' + key, value=_grouped(value))
                                 for key, value in _ledger_observation['figures'].items())
                elif ledger_reads:
                    lines.append(msg('settings_orchestrator.api_ledger_figures'))
                    lines.extend(msg('line_ledger.figure_' + key)
                                 for key in dict.fromkeys(key for read in ledger_reads for key in read['values']))
                if ledger_before is not None:
                    lines.append(msg('settings_orchestrator.api_ledger_hosts', hosts=', '.join(data['hosts'])))
                if data.get('order_fields'):
                    lines.append(msg('settings_orchestrator.api_order_plain'))
                if ledger_reads and data['money']:
                    lines.append(msg('settings_orchestrator.api_ledger_orders'))
                lines.append(msg('settings_orchestrator.api_money' if data['money'] else 'settings_orchestrator.api_no_money'))
                summary = '\n'.join(lines)
                exact_values = self._api_exact(data, labels(masked), labels(in_code))
                exact_catalog = True
            else:
                summary = msg('settings_orchestrator.api_short', name=data['name'])
                summary += '\n' + msg('settings_orchestrator.api_money' if data['money'] else 'settings_orchestrator.api_no_money')
                exact_values = json.dumps(data, ensure_ascii=False, indent=2)
        elif (category, setting) == ("ai_connections", "connect"):
            data = json.loads(after)
            summary = msg('settings_orchestrator.mcp_connect_summary', name=data['name'])
            exact_values = '\n'.join((
                msg('settings_orchestrator.mcp_connect_line', engine=data['engine'], name=data['name'], url=data['url']),
                msg('settings_orchestrator.mcp_connect_source', source=data['source'], publisher=data['publisher'],
                    licence=data['licence']),
                msg('settings_orchestrator.mcp_connect_required_tools',
                    required_tools=', '.join(data['required_tools']) or msg('label.none')),
                msg('settings_orchestrator.mcp_connect_read_tools', read_tools=', '.join(data['read_tools']) or msg('label.none'),
                    money=msg('settings_orchestrator.yes') if data['money'] else msg('settings_orchestrator.no'))))
        elif category == 'write_allowances':
            summary = _CHANGE_LABELS[category,setting] + ': ' + self._describe(category,setting,after,row)
        elif category == 'standing_delegations':
            scope = (next(root for root in row['narrow']['delegations'] if root['id'] == after)
                     if setting == 'revoke' else json.loads(after))
            summary = _CHANGE_LABELS[category, setting]
            if setting in ('narrow', 'change'):
                summary += f" ({scope[setting]})"
            if setting == 'change':
                # A change may widen: the owner sees what stands now beside what they would confirm.
                current = next(root for root in row['narrow']['delegations'] if root['id'] == scope['change'])
                summary += '\n' + msg('owner_roots.standing_before_after', before=self._standing_scope_text(current),
                                      after=self._standing_scope_text(scope))
            else:
                summary += '\n' + self._standing_scope_text(scope)
            if setting in STANDING_SCOPE_SETTINGS and work_id:
                # C17: a delegation drafted in a Work needs the owner's own typed words to ask for exactly this
                # change (the owner-request judgment over the owner's message and this preview), and then the
                # owner's exact confirmation.  Outside text the AI read never stands in for the owner's words.
                asked = self.service.owner_settings_request(self.store.job(work_id) or {})
                if asked is None:
                    raise SettingsError(msg('owner_roots.standing_owner_only'))
                if not asked(summary):
                    raise SettingsError(msg('owner_roots.standing_scope_not_requested'))
        elif (category, setting) in TRUST_SETTINGS:
            summary = self._trust_summary(setting, after)
        elif (category, setting) == ("phone_link", "send"):
            summary = msg('settings_orchestrator.phone_link_summary', link=self._describe(category, setting, after, row))
        else:
            summary = (msg(
                'settings_orchestrator.change_summary',
                label=_CHANGE_LABELS[category, setting],
                before=self._describe(category, setting, self._shown_before(category, setting, before), row),
                after=self._describe(category, setting, after, row),
            ))
        note = row[setting].get("note") or ""
        if category == 'standing_delegations' and setting in STANDING_SCOPE_SETTINGS:
            note = self.service.payment_authority.loss_setup_notice(scope)
        elif ledger_before is not None:
            note = ''
        if (category, setting) == ("main_ai", "route"):
            destination = next((option.get("destination") for option in row["route"]["options"] if option["value"] == after), "")
            note = msg('settings_orchestrator.route_destination_note', destination=destination) if destination else note
        elif (category, setting) == ("main_ai", "together") and after != "off":
            # #1425: the confirmation names every added recipient of Work content.
            destinations = {option["value"]: option.get("destination") or option["label"] for option in row["together"]["options"]}
            note = msg('main_ai.together_destination_note',
                       destinations=', '.join(destinations.get(item, item) for item in after.split(',')))
        reason = reason.strip()[:MAX_REASON_CHARS] if isinstance(reason, str) else ""
        from .current_context import redact_known_secrets
        now = self.now()
        replaced = None
        draft = {"id": uuid.uuid4().hex[:12], "owner": owner, "channel": channel, "category": category, "setting": setting,
                 "target": f"{category}.{setting}", "before": before, "after": after, "effect": summary, "note": note,
                 "reason": redact_known_secrets(self.store, reason), "work_id": work_id if isinstance(work_id, str) else None,
                 "created_at": now, "expires_at": now + self.TTL_SECONDS if self.TTL_SECONDS else None,
                 "state": "awaiting-confirmation"}
        if _ledger_observation is not None:
            draft['ledger_observation'] = _ledger_observation
        elif work_id is not None and _recovery_of is None and (category, setting) == ('api_connections', 'connect'):
            replaced = self._waiting_ledger_draft(draft)
            # A draft that does not continue the Work cannot stand in for one that promises to.
            if (replaced is not None and replaced['after'] == draft['after']
                    and (not continue_work or replaced.get('continue_work'))):
                return self._proposal(replaced)
        if exact_values:
            draft['exact_values'] = exact_values
            if exact_catalog:
                draft['exact_catalog'] = True
        if _recovery_of is not None:
            draft['recovery_of'] = _recovery_of
        if _observe_only:
            draft['observe_only'] = True
        if _undo_of is not None:
            draft['undo_of'] = _undo_of
            draft['effect'] = summary = msg('settings_orchestrator.undo_change_summary', effect=summary)
        if self.service is not None:
            if (category, setting) == ('api_connections', 'connect'):
                from .api_input import guard, before as api_before
                draft['setup_guard'] = guard(self.service, draft)
                if api_before(self.store, after) != before:
                    raise SettingsError(STALE_MESSAGE)
            if (category, setting) == ("ai_connections", "connect"):
                draft["setup_guard"] = self.service.mcp_setup_guard(draft)
                if self.service.mcp_setup_before(after) != before:
                    raise SettingsError(STALE_MESSAGE)
            if continue_work:
                draft["continue_work"] = True
                if required_skill is not None:
                    draft["required_skill"] = required_skill
                    skill, _, version = required_skill.partition('@')
                    draft["note"] = (msg('settings_orchestrator.required_skill_note', note=draft['note'], skill=skill, version=version[:8]) if draft['note'] else ' ' + msg('settings_orchestrator.required_skill_note_only', skill=skill, version=version[:8]))
                draft["note"] = (msg('settings_orchestrator.continue_work_note', note=draft['note']) if draft['note'] else ' ' + msg('settings_orchestrator.continue_work_note_only'))
            continuation = self.service.settings_continuation(draft)
            if continuation is not None:
                draft["continuation"] = continuation
            elif continue_work:
                raise SettingsError(msg('settings_orchestrator.resume_owner_unknown'))
        note = draft["note"]
        draft["digest"] = self._digest(draft)
        with self._confirming:
            self._put_drafts({draft["id"]: draft})
            self._audit(draft, "drafted")
            if replaced is not None:
                self._supersede(replaced, 'replaced')
        return self._proposal(draft)

    @staticmethod
    def _proposal(draft):
        """What a proposer is told about ``draft``."""
        response = draft['effect'] + (f"\n{draft['note']}" if draft['note'] else "")
        if draft.get('exact_values'):
            response += f"\n\n{msg('notice.exact_values')}\n{draft['exact_values']}"
        return {"state": "awaiting-confirmation", "draft_id": draft["id"], "digest": draft["digest"],
                "category": draft["category"], "setting": draft["setting"], "before": draft["before"],
                "after": draft["after"], "summary": draft["effect"],
                "note": draft["note"], "expires_at": draft["expires_at"], "requires_owner_confirmation": True, "applied": False,
                "continues_work": bool(draft.get("continuation")),
                "response": response + "\n" + msg('settings_orchestrator.confirmation_required')}

    def _waiting_ledger_draft(self, draft):
        """This Work's waiting draft that maps the same endpoint on the same connection, or None (#1935).

        Only one of two such drafts can apply: the first makes the second stale, and the owner was told the
        connection they had just made failed.  The same map is the same offer; a different one replaces it.
        """
        def parts(row):
            data = json.loads(row['after'])
            reads = data.pop('ledger_reads', None) or []
            return data, [(read['host'], read['path']) for read in reads]
        wanted = parts(draft)
        return next((row for row in self.pending_for_work(draft['work_id'])
                     if row['category'] == draft['category'] and row['setting'] == draft['setting']
                     and row['before'] == draft['before']
                     and (row['owner'], row['channel']) == (draft['owner'], draft['channel'])
                     and wanted[1] and parts(row) == wanted), None)

    def _continuation_withheld(self, row):
        """Whether the Work this draft belongs to was already settled as not going on after it."""
        with self.store.db() as db:
            receipts = db.execute("SELECT detail FROM tool_events WHERE job_id=? AND tool='settings_continuation' "
                                  "AND status='withheld'", (row.get('work_id'),)).fetchall()
        return any(row['id'] in json.loads(receipt['detail']).get('draft_ids', ()) for receipt in receipts)

    def _apply(self, row):
        """Run the service's own setter; ``applied``, or ``requested`` when it only queued the change."""
        category, setting, after = row["category"], row["setting"], row["after"]
        if category == 'write_allowances':
            from .self_set_writes import set_allowance
            set_allowance(self.service,after,setting=='allow',json.loads(row['before'])['allowance']['revision'],row['owner'],
                          connection_revision=json.loads(row['before'])['connection']['connection_revision'])
        elif category == 'payment_autonomy':
            self.service._set_payment_autonomy(after == 'on', int(row['before'].split(MODEL_ROUTE_SEP)[1]))
        elif category == 'standing_delegations':
            body = {'revoke': after} if setting == 'revoke' else json.loads(after)
            self.service.set_standing_delegation(body, expected_revision=row['before'])
        elif category == 'api_connections':
            from .api_input import reads_update, start
            if reads_update(self.service, row):
                # Live 2026-10-14: only the set's reviewed reads changed; no keys are asked for again.
                # #1940: say the Work goes on only when it can; a withheld receipt already settled that it does not.
                self.__dict__.setdefault('_apply_text', {})[row['id']] = msg(
                    'owner_roots.ledger_sample_saved' if row.get('ledger_observation')
                    else 'settings_orchestrator.reads_saved' if not row.get('continuation')
                    else 'settings_orchestrator.reads_saved_not_resumed' if self._continuation_withheld(row)
                    else 'settings_orchestrator.reads_added')
                return 'applied'
            self.__dict__.setdefault('_apply_text', {})[row['id']] = start(self.service, row)
            return 'awaiting-input'
        elif category == "developer_mode":
            self.service.set_developer_mode(after == "on")
        elif category == "current_context":
            self.service.set_current_context({"enabled": after == "on"} if setting == "enabled" else {"timezone": after})
        elif (category, setting) in TRUST_SETTINGS:
            result = self.service.apply_trust_setting(setting, after, expected_revision=row['before'].partition(':')[0])
            if isinstance(result, dict) and result.get('response'):
                self.__dict__.setdefault("_apply_text", {})[row["id"]] = result['response']
        elif (category, setting) == ("ai_connections", "connect"):
            result = self.service.apply_mcp_setup(row)
            self.__dict__.setdefault("_apply_text", {})[row["id"]] = result["response"]
        elif category == "ai_connections":
            self.service.set_ai_connections({"enabled": after == "on"})
        elif category == "phone_link":
            # #1213: the link goes to the paired Telegram chat; its text is the answer.
            self.__dict__.setdefault("_apply_text", {})[row["id"]] = self.service.start_phone_input(after)
        elif (category, setting) == ("connections", "connect_chat"):
            # #438: the terminal shows its hidden token prompt; the token goes from there to ``connect_telegram``.
            if not self.service.terminal_surface.request_input(after):
                raise ValueError(CONNECT_CHAT_TERMINAL_ONLY)
            self.__dict__.setdefault("_apply_text", {})[row["id"]] = msg('settings_orchestrator.connect_chat_opened')
            return "requested"
        elif category == "connections":
            # #183: the same disconnect as Settings (local stop, credential delete, Google revocation request).
            receipt = self.service.apply_connection_disconnect(row)
            self.__dict__.setdefault("_apply_text", {})[row["id"]] = (receipt or {}).get("message")
        elif (category, setting) == ("browser", "use_mobile"):
            self.service.browser_profile.set_layout(after, "mobile")
        elif (category, setting) == ("browser", "provider_sign_in"):
            self.service.set_provider_signin(after)
        elif category == "browser":
            # #1572: the prompt's own 건너뛰기 settlement for exactly this window; its text is the answer.
            self.__dict__.setdefault("_apply_text", {})[row["id"]] = self.service.close_login_window_by_owner(after)
        elif category == "preparations":
            # #1455: the same operations as the Settings list (#659), confirmed by the owner in the conversation.
            from . import preparations as prep
            # The bound timezone was checked above; the displayed window count
            # must also survive any intervening run/edit until the atomic write.
            if setting == 'pause' and self.service.preparations.owns_running(
                    self.service.preparations.get(after), self.store.job(row.get('work_id'))):
                self.service.preparations.pause(after, work_id=row.get('work_id'))
            else:
                parameters = ({k: v for k, v in json.loads(after).items() if k != BOUND_TIMEZONE}
                              if setting == "edit" else {"id": after})
                if setting == 'restore':
                    # #1746: the live row this restore stops, read after the binding check above and checked
                    # again inside the restore's own transaction: a revision landing in between refuses it.
                    successor = self.service.preparations.revised_by(after)
                    self._check_current(row)
                    parameters['expected_successor'] = (
                        {key: successor[key] for key in ('id', 'updated_at')} if successor else None)
                if setting == 'cancel':
                    parameters['by_work'] = row.get('work_id')   # #2203: a run ending its own schedule still finishes
                if setting == 'edit' and 'max_runs' in parameters:
                    parameters['expected_max_runs'] = parameters['max_runs']
                try:
                    self.service.preparation_request({"operation": setting, **parameters})
                except prep.PreparationRefusal as exc:
                    if exc.code == 'invalid_edit' and 'expected_max_runs' in parameters:
                        raise SettingsError(STALE_MESSAGE) from None
                    raise
            self.__dict__.setdefault("_apply_text", {})[row["id"]] = self._preparation_receipt(setting, after)
        elif category == "skills":
            # #961: the service's own setters; adding returns the installed identity as the answer.
            receipt = self.service.apply_skill_setting(setting, after)
            self.__dict__.setdefault("_apply_text", {})[row["id"]] = (receipt or {}).get("response")
        elif category == 'scheduled_work':
            self.service.preparations.set_budget(int(after))
        elif category == "owner_model":
            self.service.owner_model_request({"operation": "set", **({setting: after == "on"} if setting in ("enabled", "dream", "replay")
                                                                      else {setting: int(after)})})
        elif (category, setting) == ("judgment_ai", "mode"):
            self.service.activate_decision_route({"transport": after})
            # #814 review P2-1: following the Main AI queues a background qualification
            # (#685/#760); the Judgment AI changes only when it passes.
            if after == "follow_main":
                return "requested"
        elif category == "judgment_ai":
            active = self.service.decision_routes.status().get("active") or {}
            if active.get("transport") == "subscription_cli":
                self.service.activate_decision_route({"transport": "subscription_cli", "engine": active.get("engine"),
                                                      "model_policy": "explicit", "model": after})
            else:
                self.service.activate_decision_route({"transport": "direct_api", "model": after})
        elif (category, setting) == ("main_ai", "together"):
            # #1425: off keeps the ticked AIs for the next time it is turned on.
            self.service.main_ai.set_together({"enabled": after != "off", **({"routes": after.split(",")} if after != "off" else {})})
        elif setting == "route":
            notice = self.service.activate_main_ai({"route": after}).get('model_notice')
            if notice:
                # #1417: the receipt says what the switch's model check did.
                self.__dict__.setdefault("_apply_text", {})[row["id"]] = (
                    notice['text'].format(**notice['values']) + '\n'
                    + msg('settings_orchestrator.changed_receipt', effect=row['effect']))
        else:
            self.service.activate_main_ai({"route": self.service.main_ai.current(), "model": after})
        return "applied"

    def _settle(self, draft_id, state, terminal, error_class=None, *, expected=None, **fields):
        """Update only this draft, with conditional admission/cancellation across processes."""
        with self._confirming:
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                found = db.execute("SELECT value FROM config WHERE key='settings_change_drafts'").fetchone()
                rows = json.loads(found['value']) if found else {}
                row = rows.get(draft_id)
                if expected is not None and (not row or row.get('trust_revoked')
                        or any(row.get(key) != value for key, value in expected.items())
                        or state != 'canceled' and 'digest' in expected and self._digest(row) != row.get('digest')):
                    raise SettingsError(STALE_MESSAGE)
                allowed = {
                    'applying': ('awaiting-confirmation', 'awaiting-input'),
                    'awaiting-input': ('applying',),
                    'expired': ('awaiting-confirmation', 'awaiting-input'),
                    'satisfied': ('awaiting-confirmation',),
                    'superseded': ('awaiting-confirmation', 'expired'),
                    'renewed': ('awaiting-confirmation', 'expired', 'failed', 'unknown'),
                    'canceled': ('awaiting-confirmation', 'awaiting-input', 'expired', 'failed', 'unknown'),
                    'cancelled': ('awaiting-confirmation', 'awaiting-input', 'expired'),
                    'applied': ('applying',), 'requested': ('applying',),
                    'unknown': ('applying',),
                    'failed': ('awaiting-confirmation', 'applying', 'expired'),
                }
                if row and row.get('category') == 'api_connections' and row.get('api_receipt'):
                    allowed['applied'] = ('applying', 'unknown')
                if row and row.get('category') == 'api_connections' and not row.get('api_receipt'):
                    allowed['expired'] = (*allowed['expired'], 'applying', 'unknown')
                if row and not row.get('trust_revoked') and row.get('state') in allowed.get(state, ()):
                    if state == 'applying' and row.get('category') == 'api_connections' and row.get('state') == 'awaiting-input':
                        attempts = sum(item.get('api_attempts', 0) for item in rows.values()
                                       if isinstance(item, dict) and item.get('work_id') == row.get('work_id'))
                        if attempts >= 3:
                            raise SettingsError(msg('settings_orchestrator.api_attempt_limit'))
                        fields['api_attempts'] = row.get('api_attempts', 0) + 1
                    if (state=='applying' and (row.get('category'),row.get('setting'))==('ai_connections','connect')
                            and sum(1 for item in rows.values() if isinstance(item,dict)
                                    and item.get('work_id')==row.get('work_id') and 'applying_at' in item
                                    and (item.get('category'),item.get('setting'))==('ai_connections','connect'))>=3):
                        raise SettingsError(msg('settings_orchestrator.connection_attempt_limit'))
                    row.update(state=state, **fields)
                    db.execute('UPDATE config SET value=? WHERE key=?',
                               (json.dumps(rows), 'settings_change_drafts'))
            if row and terminal:
                self._audit(row, row['state'], error_class)
            return row

    def reconcile(self):
        """#814 review: a draft ``applying`` that this process is not applying was cut off (a restart).

        Its setter may or may not have committed, so it is settled ``unknown``
        (audited ``interrupted``), never ``applied`` or ``failed``, and never
        re-applied; ``read`` tells the owner to check the current value.  Run
        at service start, on every read and before every confirm.
        """
        with self._confirming:
            if self.service is not None:
                from .api_input import reconcile
                reconcile(self.service, self)
            for row in list(self._drafts().values()):
                if isinstance(row, dict) and row.get("state") == "applying" and row.get("id") not in self._in_flight:
                    self._settle(row["id"], "unknown", "unknown", "interrupted", settled_at=self.now())

    def in_doubt(self, within=24 * 3600):
        """Drafts whose outcome a restart left unknown in the last day, oldest first."""
        now = self.now()
        rows = [row for row in self._drafts().values() if isinstance(row, dict) and row.get("state") == "unknown"
                and now - float(row.get("settled_at") or 0) <= within]
        return sorted(rows, key=lambda row: row.get("settled_at") or 0)

    def _finish(self, row):
        """Apply one checked draft and settle it; the owner-facing result, or ``SettingsError``."""
        try:
            outcome = self._apply(row)
        except Exception as exc:
            from .mcp_setup import SetupFailure
            setup = isinstance(exc, SetupFailure) and (row.get('category'),row.get('setting'))==('ai_connections','connect')
            state = exc.settled_state if setup else 'failed'
            fields = ({'setup_failure': {'phase':exc.phase,'state':exc.observed_state,'retryable':exc.retryable},
                       'settled_at':self.now()} if setup else {'settled_at': self.now()} if row.get('category') == 'api_connections' else {})
            self._settle(row["id"], state, state, type(exc).__name__, **fields)
            if setup and self.service is not None:
                self.service.resume_settings_work()
            message = str(exc) if isinstance(exc, ValueError) and str(exc) else msg('settings_orchestrator.apply_failed_fallback')
            raise SettingsError(message) from None
        outcome_fields = {}
        if outcome == 'awaiting-input':
            session = self.service.phone_input_session()
            outcome_fields['input_expires_at'] = session.expires if session is not None else None
        settled = self._settle(row["id"], outcome, outcome, **outcome_fields)
        if settled.get('trust_revoked'):
            self.__dict__.get('_apply_text', {}).pop(row['id'], None)
            return {'state': 'cancelled', 'draft_id': row['id'], 'applied': False,
                    'response': msg('settings_orchestrator.trust_revoked_receipt')}
        if settled.get('state') != outcome:
            self.__dict__.get('_apply_text', {}).pop(row['id'], None)
            raise SettingsError(IN_DOUBT_MESSAGE.format(effect=row['effect']))
        if outcome in ('applied', 'requested'):
            # #675: another change drafted from the same prior state of this target is settled when this one
            # lands: stale by the usual check, or, when the binding cannot tell this change apart (an
            # identity-bound edit), superseded by it, so approving it later never overwrites this change.
            # The same change asked again (another Work's request) and a still-covered commuting change
            # keep their own path.
            with self._confirming:
                for other in list(self._drafts().values()):
                    if not (isinstance(other, dict) and other.get('id') != row['id'] and 'setup_guard' not in other
                            and other.get('state') in ('awaiting-confirmation', 'expired')
                            and other.get('target') == row['target'] and other.get('before') == row['before']
                            and other.get('after') != row['after']):
                        continue
                    try:
                        current = self._current_before(other)
                    except Exception as exc:
                        if isinstance(exc, SettingsError) and str(exc) == STALE_MESSAGE:
                            self._supersede(other, 'stale')
                        continue
                    if current is None:
                        self._supersede(other, 'stale')
                    elif current == other['before']:
                        self._supersede(other, 'superseded-by:' + row['id'])
        if self.service is not None:
            self.service.resume_settings_work()
        response = (FOLLOW_REQUESTED_MESSAGE
                    if outcome == "requested" else msg('settings_orchestrator.changed_receipt', effect=row['effect']))
        response = self.__dict__.get("_apply_text", {}).pop(row["id"], None) or response
        if row['category'] == 'standing_delegations' and row['setting'] in STANDING_SCOPE_SETTINGS and outcome == 'applied':
            setup = self.service.payment_authority.loss_setup_notice(json.loads(row['after']))
            if setup:
                response += '\n' + setup
        undoable = outcome == 'applied' and self.undoable(row)
        if undoable:
            response += ' ' + msg('settings_orchestrator.undo_offer')
        return {"state": outcome, "draft_id": row["id"], "target": row["target"], "before": row["before"],
                "after": row["after"], "response": response, "undoable": undoable}

    @staticmethod
    def undoable(row):
        """#36: whether an applied change can be set back exactly (an undo itself is not undone again)."""
        return (row.get('category'), row.get('setting')) in UNDOABLE_SETTINGS and 'undo_of' not in row

    def _mark_undo(self, draft_id, undo_id):
        """Record on the applied draft which draft sets it back (one at a time)."""
        with self._confirming:
            with self.store.db() as db:
                db.execute('BEGIN IMMEDIATE')
                found = db.execute("SELECT value FROM config WHERE key='settings_change_drafts'").fetchone()
                rows = json.loads(found['value']) if found else {}
                if draft_id in rows:
                    rows[draft_id]['undone_by'] = undo_id
                    db.execute('UPDATE config SET value=? WHERE key=?', (json.dumps(rows), 'settings_change_drafts'))

    def undo(self, owner, channel, draft_id, reason=None, work_id=None):
        """#36: a draft that sets one applied change of this conversation back to its exact prior value.

        It is an ordinary draft (digest, stale check, audit, receipt) whose ``before`` is the applied
        value: a later change of the same setting makes it stale instead of being overwritten.  The
        first undo of a change is the only one; asking again returns that undo, never a second draft.
        """
        if not isinstance(draft_id, str) or not draft_id:
            raise SettingsError(msg('settings_orchestrator.undo_unavailable'))
        with self._confirming:
            original = self._owned(owner, channel, draft_id)
            if original.get('state') != 'applied' or not self.undoable(original):
                raise SettingsError(msg('settings_orchestrator.undo_unavailable'))
            earlier = self._drafts().get(original.get('undone_by') or '')
            category, setting = original['category'], original['setting']
            prior = self._shown_before(category, setting, original['before'])
            _after, row = self._normalized(category, setting, prior, work_id=work_id)
            now_before = self._before(category, setting, prior, row)
            now_shown = self._shown_before(category, setting, now_before)
            if earlier and earlier.get('state') == 'unknown' and now_shown in (prior, original['after']):
                # A restart cut the undo off: the value now says whether it landed.
                earlier = earlier if now_shown == prior else None
                if earlier:
                    return {'state': 'already_undone', 'draft_id': earlier['id'], 'applied': True,
                            'idempotent': True, 'response': msg('settings_orchestrator.undo_already')}
            if earlier and earlier.get('state') == 'applied':
                return {'state': 'already_undone', 'draft_id': earlier['id'], 'applied': True,
                        'idempotent': True, 'response': msg('settings_orchestrator.undo_already')}
            if earlier and earlier.get('state') in ('applying', 'requested', 'unknown'):
                # #36 review P1: no second undo runs, and the receipt says only what was observed.
                return {'state': earlier['state'], 'draft_id': earlier['id'], 'applied': False, 'idempotent': True,
                        'response': IN_DOUBT_MESSAGE.format(effect=earlier['effect']) if earlier['state'] == 'unknown'
                        else msg('settings_orchestrator.undo_applying')}
            if earlier and earlier.get('state') == 'awaiting-confirmation' and not self.expired(earlier):
                return {'state': 'awaiting-confirmation', 'draft_id': earlier['id'], 'digest': earlier['digest'],
                        'category': earlier['category'], 'setting': earlier['setting'], 'before': earlier['before'],
                        'after': earlier['after'], 'summary': earlier['effect'], 'note': earlier.get('note') or '',
                        'requires_owner_confirmation': True, 'applied': False, 'idempotent': True,
                        'continues_work': False, 'undo_of': draft_id,
                        'response': earlier['effect'] + '\n' + msg('settings_orchestrator.confirmation_required')}
            # Only the value this change set is set back: a later change since is the owner's and stays.
            changed_since = now_shown != original['after']
            if (category, setting) in MODEL_SETTINGS:
                changed_since = changed_since or now_before.split(MODEL_ROUTE_SEP, 1)[1:] != original['before'].split(MODEL_ROUTE_SEP, 1)[1:]
            if changed_since:
                raise SettingsError(msg('settings_orchestrator.undo_changed_since'))
            draft = self.propose(owner, channel, category, setting, prior, reason, work_id, _undo_of=draft_id)
            self._mark_undo(draft_id, draft['draft_id'])
        return {**draft, 'undo_of': draft_id}

    def _admit(self, row, digest):
        """Check one draft is still confirmable and move it to ``applying``, in flight (exactly once)."""
        with self._confirming:
            row = self._drafts().get(row["id"]) or row
            if row.get("state") in ("applied", "requested"):
                raise SettingsError(msg('settings_orchestrator.draft_already_applied'))
            if row.get("state") == "superseded":
                raise SettingsError(STALE_MESSAGE)
            if row.get("state") == "unknown":
                raise SettingsError(IN_DOUBT_MESSAGE.format(effect=row["effect"]))
            if row.get("state") != "awaiting-confirmation":
                raise SettingsError(msg('settings_orchestrator.draft_no_longer_confirmable'))
            if not hmac.compare_digest(str(row.get("digest") or ""), digest) or self._digest(row) != row.get("digest"):
                raise SettingsError(msg('settings_orchestrator.draft_digest_mismatch'))
            if self.expired(row):
                self._settle(row["id"], "expired", "expired")
                raise SettingsError(msg('settings_orchestrator.draft_expired'))
            if self._work_cancelled(row):
                self._settle(row["id"], "canceled", "canceled", "work-cancelled")
                raise SettingsError(msg('settings_orchestrator.draft_no_longer_confirmable'))
            if self.service is not None and 'setup_guard' not in row:
                try:
                    self._current_before(row)
                except ChoiceUnavailable:
                    # #1240: the target no longer takes this change; the draft is withdrawn, never applied.
                    self._supersede(row, 'target-unavailable')
                    raise SettingsError(STALE_MESSAGE) from None
                except Exception:
                    pass  # #675: other refusals are the apply's own compare-and-apply check
            if ((row.get('category'),row.get('setting'))==('ai_connections','connect')
                    and self.service.mcp_setup_attempts(row.get('work_id'))>=3):
                self._settle(row['id'],'failed','failed','setup-attempt-budget')
                raise SettingsError(msg('settings_orchestrator.connection_attempt_limit'))
            row = self._settle(row["id"], "applying", None,
                               expected={'state': 'awaiting-confirmation', 'digest': digest}, applying_at=self.now())
            if row.get('trust_revoked'):
                raise SettingsError(msg('settings_orchestrator.trust_revoked_confirmation'))
            self._in_flight.add(row["id"])
            return row

    def _before_covered(self, row, current_before):
        """Exact prior state, or the sole commuting-new-read exception, for apply and renewal."""
        if row['category'] == 'write_allowances' and row['setting'] == 'revoke':
            return True
        if current_before == row['before']:
            return True
        if row['category'] != 'ai_connections' or row['setting'] != 'review':
            return False
        from . import trust_record
        parts = row['after'].split('|')
        previous, observed = row['before'].split(':'), current_before.split(':')
        if len(previous) != 3 or previous[1:] != observed[1:] or parts[-1] != 'read':
            return False
        record = trust_record.hand(self.store, trust_record.connection(*parts[:3]))
        return trust_record.read_revision_covers(record, previous[0], parts[3])

    def _current_standing_preview(self, row):
        return (row.get('category') != 'standing_delegations' or row.get('setting') not in STANDING_SCOPE_SETTINGS
                or self._digest(row) == row.get('digest'))

    def _current_before(self, row, snapshots=None):
        """The target's ``before`` now when it still covers ``row``, else None; read-only (#675)."""
        if not self._current_standing_preview(row):
            raise ChoiceUnavailable(STALE_MESSAGE)
        after, current = self._normalized(row["category"], row["setting"], row["after"], work_id=row.get('work_id'),
                                          snapshots=snapshots)
        if after != row["after"]:
            return None
        before = self._before(row["category"], row["setting"], after, current)
        return before if self._before_covered(row, before) else None

    def _check_current(self, row, snapshots=None):
        """The same read-only binding check for admission and pending-card withdrawal (#675)."""
        if self._current_before(row, snapshots) is None:
            raise SettingsError(STALE_MESSAGE)

    def _supersede(self, row, reason):
        try:
            self._settle(row['id'], 'superseded', 'superseded', reason,
                         expected={'state': row['state'], 'digest': row.get('digest')})
        except SettingsError:
            pass  # #675: a concurrent settlement already withdrew this authority.

    def _supersede_stale(self):
        """Withdraw stale-bound drafts; return the ids whose target no longer offers the change (#1240).

        Those are left out of every offer here, read-only: this runs where drafts are gathered,
        sometimes under a caller's write transaction, so their withdrawal is recorded where a
        confirmation would admit them (``_admit``), before anything is applied.
        """
        unavailable = set()
        # #2130: this sweep applies nothing, so its drafts share one snapshot per category; a confirmation
        # and an apply read the current state themselves.
        snapshots = {}
        with self._confirming:
            if self.service is None or getattr(self, '_checking_stale', False):
                return unavailable
            self._checking_stale = True
            try:
                for row in self._drafts().values():
                    # #675: a timed-out draft stays on the renewal path, which answers the owner's yes as stale;
                    # a setup draft (``setup_guard``) keeps its own wait-and-recovery lifecycle.
                    if (not isinstance(row, dict) or row.get('state') != 'awaiting-confirmation' or self.expired(row)
                            or 'setup_guard' in row):
                        continue
                    try:
                        self._check_current(row, snapshots)
                    except ChoiceUnavailable:
                        # #1240: the target was read and no longer offers this value (its own option
                        # list, the same check an apply makes), so the change can no longer be made;
                        # the draft is never offered to an owner's answer.
                        unavailable.add(row['id'])
                    except Exception as exc:
                        # #675: unavailable snapshots and operation refusals do not prove a stale binding.
                        if isinstance(exc, SettingsError) and str(exc) == STALE_MESSAGE:
                            self._supersede(row, 'stale')
            finally:
                self._checking_stale = False
        return unavailable

    def _checked_apply(self, row):
        """Compare-and-apply (#814 review): re-check ``before``, then the setter.  The caller holds the category lock."""
        try:
            try:
                if ((row.get('category'), row.get('setting')) == ('ai_connections', 'connect')
                        and self.service.satisfy_admitted_mcp_setup(row)):
                    self.service.resume_settings_work()
                    return {'state': 'satisfied', 'draft_id': row['id'], 'applied': False,
                            'response': msg('settings_orchestrator.connection_ready_elsewhere')}
                self._check_current(row)
            except Exception as exc:
                self._settle(row["id"], "failed", "failed", type(exc).__name__)
                message = str(exc) if isinstance(exc, ValueError) and str(exc) else msg('settings_orchestrator.apply_failed_fallback')
                raise SettingsError(message) from None
            return self._finish(row)
        finally:
            with self._confirming:
                self._in_flight.discard(row["id"])

    def _worker(self):
        """The one background worker: queued slow drafts, in order, each compare-and-apply under its category lock."""
        while True:
            with self._confirming:
                if not self._queue:
                    self._worker_running = False
                    return
                row, notify = self._queue.pop(0)
            with self._category_locks[row["category"]]:
                try:
                    text = self._checked_apply(row)["response"]
                except Exception as exc:
                    text = (msg('settings_orchestrator.apply_failed', label=self.short_label(row), reason=exc)
                            if isinstance(exc, SettingsError) and str(exc)
                            else msg('settings_orchestrator.apply_failed_plain', label=self.short_label(row)))
            try:
                notify(text)
            except Exception:
                pass

    def _enqueue(self, row, notify):
        """Queue one admitted slow draft on the background worker; start it when idle."""
        with self._confirming:
            self._queue.append((row, notify))
            start = not self._worker_running
            self._worker_running = True
        if start:
            thread = threading.Thread(target=self._worker, daemon=True, name="agentos-settings-apply")
            try:
                thread.start()
            except Exception:
                # #814 review P3: nothing ran; every queued draft fails and nothing stays in flight.
                with self._confirming:
                    items, self._queue, self._worker_running = self._queue, [], False
                    for item, _notify in items:
                        self._in_flight.discard(item["id"])
                        self._settle(item["id"], "failed", "failed", "worker-start")
                raise SettingsError(WORKER_START_MESSAGE) from None
            self.thread = thread
        return {"state": "applying", "draft_id": row["id"], "target": row["target"], "before": row["before"],
                "after": row["after"],
                "response": msg('settings_orchestrator.applying', label=self.short_label(row))}

    def _confirm_owner_setting(self, row, digest, notify=None):
        """Apply one awaiting draft exactly once, after re-checking it is still current (#814).

        With ``notify`` (a follow-up to the confirming conversation) a slow
        setter is queued on the one background worker and ``notify`` gets its
        result; the caller is answered at once.  Otherwise the stale check and
        the setter run here under the category lock.
        """
        if notify is not None and not row.get("ledger_observation") and (row.get("category"), row.get("setting")) in SLOW_SETTINGS:
            return self._enqueue(self._admit(row, digest), notify)
        category_lock = self._category_locks.get(row.get("category"))
        if category_lock is None or not category_lock.acquire(timeout=APPLY_WAIT_SECONDS):
            raise SettingsError(BUSY_MESSAGE)
        try:
            return self._checked_apply(self._admit(row, digest))
        finally:
            category_lock.release()

    def pending_drafts(self):
        """Every draft still awaiting the owner (not expired, its Work not cancelled), oldest first."""
        unavailable = self._supersede_stale()
        now = self.now()
        rows = [row for row in self._drafts().values() if isinstance(row, dict)
                and row.get("state") == "awaiting-confirmation" and not self.expired(row, now)
                and row["id"] not in unavailable and not self._work_cancelled(row)]
        return sorted(rows, key=lambda row: (row.get("created_at") or 0, row["id"]))

    def settle_pending(self, owner, channel, rows, apply, notify=None):
        """Confirm (``apply``) or cancel every offered draft of one conversation; one owner-facing result (#855).

        The same path as the 적용 / 바꾸지 않음 buttons: each draft goes through
        ``confirm`` (digest, TTL, stale check, audit) or ``cancel``.
        """
        lines, states = [], []
        prepared = []
        # Renew the complete offered set before any setter can reconcile its
        # Work. Otherwise the first apply consumes the other expired waits.
        with self._confirming:
            for row in rows:
                try:
                    if apply and (row.get("state") != "awaiting-confirmation" or self.expired(row)):
                        row = self._renew(owner, channel, row)
                    prepared.append((row, None))
                except SettingsError as exc:
                    prepared.append((row, exc))
        for row, error in prepared:
            try:
                if error is not None:
                    raise error
                if not apply and self._owned(owner, channel, row['id']).get('state') == 'superseded':
                    result = self.cancel(owner, channel, row['id'])
                    states.append(result['state'])
                    lines.append(msg('settings_orchestrator.the_settings_change_was_canceled_nothing'))
                    continue
                if row.get("state") != "awaiting-confirmation" or self.expired(row):
                    # Only time ran out: the owner's answer carries the exact change forward (or declines it).
                    if not apply:
                        with self._confirming:
                            current = self._owned(owner, channel, row['id'])
                            if (current.get('state') not in ('awaiting-confirmation', 'expired', 'failed', 'unknown')
                                    or current.get('digest') != row.get('digest')):
                                raise SettingsError(STALE_MESSAGE)
                            self._settle(row["id"], "canceled", "canceled",
                                         expected={'state': current['state'], 'digest': row['digest']})
                        states.append("canceled")
                        lines.append(RECOVERY_DECLINED_MESSAGE
                                     if current.get('setup_failure') or current.get('recovery_of') or current.get('state')=='unknown' else msg('settings_orchestrator.the_settings_change_was_canceled_nothing'))
                        continue
                    row = self._renew(owner, channel, row)
                result = (self.confirm(owner, channel, row["id"], row.get("digest", ""), notify) if apply
                          else self.cancel(owner, channel, row["id"]))
                states.append(result.get("state"))
                lines.append(result.get("response") or msg('service.done'))
            except SettingsError as exc:
                states.append("failed")
                lines.append(f"{self.short_label(row)}: {exc}")
        return {"state": states[0] if len(states) == 1 else ("mixed" if len(set(states)) > 1 else states[0]),
                "drafts": [row["id"] for row in rows], "response": "\n".join(lines)}

    def pending_for_work(self, work_id):
        """This Work's drafts still awaiting the owner, oldest first (#814)."""
        return [row for row in self.pending_drafts() if row.get("work_id") == work_id]

    #: How long after its time ran out a draft can still be carried forward by the owner's own yes / 적용.
    RENEW_GRACE_SECONDS = 60 * 60

    def _timed_out(self, owner, channel, work_id=None):
        now = self.now()
        def deadline(row):
            return float(row.get('settled_at') or 0) if row.get('category') == 'api_connections' and row.get('state') == 'expired' else float(row.get('expires_at') or 0)
        return sorted((row for row in self._drafts().values() if isinstance(row, dict)
                       and (row.get("expires_at") is not None or row.get("state") == "expired")
                       and row.get("owner") == owner and row.get("channel") == channel
                       and (work_id is None or row.get("work_id") == work_id)
                       and (row.get("state") == "expired" or row.get("state") == "awaiting-confirmation")
                       and deadline(row) <= now
                       and now - deadline(row) <= self.RENEW_GRACE_SECONDS and self._current_standing_preview(row)),
                      key=lambda row: (row.get("created_at") or 0, row["id"]))

    def pending_or_renewable(self, owner, channel, work_id=None):
        """Awaiting, recently expired and recoverable failed drafts, oldest first.

        An owner's yes / 적용 carries the second kind forward (``settle_pending``);
        nothing here applies anything by itself.
        """
        rows = [row for row in self.pending_drafts() if row.get("owner") == owner and row.get("channel") == channel
                and (work_id is None or row.get("work_id") == work_id)]
        failed = [row for row in self._drafts().values() if isinstance(row,dict)
                  and row.get('owner')==owner and row.get('channel')==channel
                  and (work_id is None or row.get('work_id')==work_id)
                  and 0 <= self.now()-float(row.get('settled_at') or 0) <= self.RENEW_GRACE_SECONDS
                  and self._recoverable(row)]
        return sorted([*rows, *self._timed_out(owner, channel, work_id), *failed], key=lambda row: (row.get("created_at") or 0, row["id"]))

    def _recoverable(self, row):
        if self.service is None:
            return False
        if row.get('category') == 'api_connections':
            if row.get('state') != 'failed' or row.get('api_receipt'):
                return False
            from .api_input import guard, before
            try:
                attempts = [item for item in self._drafts().values() if isinstance(item, dict)
                            and item.get('work_id') == row.get('work_id') and item.get('category') == 'api_connections']
                return (sum('applying_at' in item for item in attempts) < 3
                        and sum(item.get('api_attempts', 0) for item in attempts) < 3
                        and guard(self.service, row) == row.get('setup_guard')
                        and before(self.store, row['after']) == row['before'])
            except (ValueError, KeyError, TypeError):
                return False
        return self.service.mcp_setup_recoverable(row)

    def _renew(self, owner, channel, row):
        """Renew exact expiry/failure, or bind unknown setup to observation only."""
        with self._confirming:
            current = self._owned(owner, channel, row['id'])
            retry = current.get('state') in ('failed','unknown') and self._recoverable(current)
            if ((current.get('state') not in ('awaiting-confirmation', 'expired') and not retry)
                    or current.get('digest') != row.get('digest') or not self._current_standing_preview(current)):
                raise SettingsError(STALE_MESSAGE)
            draft = self.propose(owner, channel, row["category"], row["setting"], row["after"], row.get("reason"), row.get("work_id"),
                                 continue_work=row.get("continue_work", False), required_skill=row.get("required_skill"),
                                 _recovery_of=row['id'] if retry else row.get('recovery_of'),
                                 _observe_only=current['state']=='unknown' if retry else row.get('observe_only',False),
                                 _ledger_observation=current.get('ledger_observation'))
            fresh=self._drafts()[draft['draft_id']]
            if (not self._before_covered(row, draft['before'])
                    or (row.get('category'), row.get('setting')) == ('preparations', 'edit')
                    and json.loads(row['after']).get('max_runs') != json.loads(fresh['after']).get('max_runs')
                    or (retry or row.get('category') == 'api_connections') and fresh.get('setup_guard')!=row.get('setup_guard')):
                # The owner approved the change from the value they saw; a later value is not covered.
                self._settle(draft["draft_id"], "canceled", None)
                self._settle(row["id"], "failed", "failed", "stale")
                raise SettingsError(STALE_MESSAGE)
            try:
                self._settle(row["id"], "renewed", None,
                             expected={'state': current['state'], 'digest': row['digest']})
            except SettingsError:
                self._settle(draft["draft_id"], "canceled", None)
                raise
            return self._drafts()[draft["draft_id"]]

    def renew_expired(self, owner, channel, work_id, fingerprint):
        """Fresh drafts of the changes a tapped message offered, when they are exactly the offered set and only timed out.

        The message showed the exact effects and the tap approves those values; each new
        draft still passes the stale-state check when confirmed.  A superseded, settled
        or canceled draft is never revived.
        """
        rows = self.pending_or_renewable(owner, channel, work_id)
        if rows and self.drafts_digest(rows) == fingerprint:
            return [self._renew(owner, channel, row) if self.expired(row) or row['state'] == 'expired' else row
                    for row in rows]
        return []

    @staticmethod
    def short_label(row):
        """The draft named in a few words, for the lines after its confirmation (#519).

        The full ``effect`` is shown once, with the confirmation; the progress
        and result lines name it only, so a long summary is never repeated.
        """
        if (row.get("category"), row.get("setting")) == ("api_connections", "connect"):
            try:
                return msg('settings_orchestrator.api_short', name=json.loads(row["after"])["name"])
            except (KeyError, TypeError, ValueError):
                pass
        return str(row.get("effect") or "").split("\n", 1)[0]

    @staticmethod
    def drafts_digest(rows):
        """The fingerprint of exactly these drafts (ids and digests) a confirmation message offers (#814)."""
        body = [[row["id"], row.get("digest")] for row in rows]
        return hashlib.sha256(json.dumps(body).encode()).hexdigest()

    @staticmethod
    def confirmation_text(rows, *, folded=False):
        from html import escape
        from .quickstart_service import approval_exact_html, approval_exact_text

        text = msg('settings_orchestrator.this_settings_change_was_requested_in')
        for row in rows:
            # #511: catalog lines, so each surface shows them in its language.
            # #675: keep multiline catalog blocks intact so surfaces can translate the whole template.
            note = str(row.get('note') or '').strip()
            multiline = '\n' in row['effect']
            line = (row['effect'] if multiline else
                         msg('settings_orchestrator.draft_line_with_note', effect=row['effect'], note=note)
                         if note else msg('settings_orchestrator.draft_line', effect=row['effect']))
            if multiline and note:  # #1940: a note never trails a block of lines in parentheses
                line += '\n' + note
            text += '\n' + (escape(line, quote=False) if folded else line)
            if row.get("reason"):
                reason = "  " + msg('settings_orchestrator.draft_reason', reason=row['reason'])
                text += '\n' + (escape(reason) if folded else reason)
            if row.get('exact_values'):
                exact, own = row['exact_values'], row.get('exact_catalog') is True
                text += '\n' + (approval_exact_html(exact, catalog=own) if folded
                                else approval_exact_text(exact, catalog=own))
        return text

    def work_tools(self, owner, channel, work_id, telegram=False, *, unattended=False, owner_request=None,
                   own_preparation=None, own_goal=None):
        """``settings_read`` / ``settings_change`` bound to one Work (#814).

        A change is only a draft bound to this conversation; the model gets
        no digest and no way to confirm.  The owner confirms in the same
        conversation: the 적용 button, or a plain yes (#855).  ``telegram`` is
        kept for callers; the wording no longer differs by channel.

        #619 (owner decision 2026-11-03): ``unattended`` (a scheduled run, no
        owner present) checks the change and drafts nothing: nothing is left
        waiting, and the worker says what it would change.  ``owner_request``
        (``summary -> bool``, the service's judgment over the owner's own
        typed message) lets a ``DIRECT_REQUEST_SETTINGS`` change apply at once
        through the same ``confirm`` path (digest, stale check, audit, receipt).

        #717: ``own_preparation`` is the preparation a scheduled run belongs to; that run may cancel or
        pause or narrow it atomically with its audit and owner notice, without leaving a draft.
        #968: ``own_goal(row, before, after) -> bool`` says whether that run may also rewrite the
        preparation's goal (an ``edit`` with ``goal``), asked when the run applies it.

        ``draft_only`` leaves settings application to the owner while an external effect is fenced.
        """
        def call(action, args, *, draft_only=False):
            args = args if isinstance(args, dict) else {}
            if action == "capability_search":
                return self.service.search_capabilities(work_id, args)
            if action == "settings_read":
                category = args.get("category") or None
                reservation = args.get("reservation") or None
                if reservation and category is None:
                    category = "preparations"
                elif category != "preparations":
                    reservation = None  # #2309: it means nothing there; the category asked for is what is read.
                result = self.read(owner, category, listed=True, reservation=reservation)
                return {key: result[key] for key in ("category", "settings", "connections", "pending_changes", "response") if key in result}
            if args.get("continue_work", "no") not in ("yes", "no"):
                raise SettingsError(msg('settings_orchestrator.invalid_continue_work_option'))
            if unattended:
                if not draft_only and own_preparation and (args.get('category'), args.get('setting')) in SELF_NARROWING:
                    return self._apply_own_run(owner, channel, work_id, args, own_preparation, own_goal)
                return {"state": "not_proposed", "unattended": True, "category": args.get("category"),
                        "setting": args.get("setting"), "applied": False,
                        "next_step": UNATTENDED_SETTINGS_TEXT}
            if args.get("undo"):
                # #36: the exact prior value of one change applied in this conversation, never a value the model names.
                draft = self.undo(owner, channel, args.get("undo"), args.get("reason"), work_id)
                if draft.get("state") != "awaiting-confirmation":
                    return {key: value for key, value in draft.items() if key != "digest"}
            elif not draft_only and (own := self._own_proposal_edit(args, work_id)) is not None:
                return own
            else:
                draft = self.propose(owner, channel, args.get("category"), args.get("setting"), args.get("value"),
                                     args.get("reason"), work_id, continue_work=args.get("continue_work") == "yes", required_skill=args.get("required_skill"))
            if (not draft_only and callable(owner_request) and args.get("continue_work", "no") == "no"
                    and direct_request_setting(draft["category"], draft["setting"], draft["after"])):
                applied = self._apply_owner_request(owner, channel, draft, owner_request)
                if applied is not None:
                    return applied
            how = ("소유자에게 이 대화에서 확인을 요청합니다: 적용 버튼을 누르거나 그렇게 하라고 답하면 적용되고, "
                   "아니라고 답하면 취소됩니다. 소유자가 답하거나 이 작업이 취소될 때까지 기다립니다.")
            next_step = f"{draft['summary']} 변경은 소유자 확인을 기다립니다. {how} 확인 전에는 아무것도 바뀌지 않았습니다."
            if draft['category'] == 'standing_delegations' and draft['note']:
                next_step += '\n' + draft['note']
            return {**{key: value for key, value in draft.items() if key not in ("digest", "response", "expires_at")},
                    "next_step": next_step}
        return call

    def _apply_own_run(self, owner, channel, work_id, args, own_preparation, own_goal=None):
        """#717: current-slot state, audit and notice commit together; no confirm authority.

        An ``edit`` may instead carry only ``goal`` (#968) or ``check`` (#972).
        """
        from . import preparations as prep
        from . import condition_checks as checks
        from .code_run import MAX_CODE_BYTES
        refused = {"state": "not_proposed", "unattended": True, "category": args.get('category'),
                   "setting": args.get('setting'), "applied": False,
                   "next_step": msg('preparations.self_change_refused')}
        value = args.get('value')
        # JSON escapes can take up to six characters per byte of source.
        if not isinstance(value, str) or len(value) > 6 * MAX_CODE_BYTES + 8192:
            return refused
        from .current_context import redact_known_secrets
        try:
            operation = args['setting']
            changes = json.loads(value) if operation == 'edit' else {}
            if not isinstance(changes, dict):
                return refused
            target = changes.pop('id', None) if operation == 'edit' else value
            if target != own_preparation:
                return refused
            if 'check' in changes:
                if set(changes) != {'check'}:
                    return refused
                operation = 'check'
            elif len(value) > 4000 + prep.BRIEF_MAX_CHARS or redact_known_secrets(self.store, value) != value:
                return refused
            row = self.service.preparations.get(target)
            if not row:
                return refused
            notices = self.service.preparations_service
            destination = notices.self_change_destination(row)
            reason = redact_known_secrets(self.store, str(args.get('reason') or '')[:2000])
            goal = changes.pop('goal', None)
            if goal is None:
                if operation != 'check' and len(value) > 4000:
                    return refused
                event = self.service.preparations.change_own(target, work_id, operation,
                                                           changes if args['setting'] == 'edit' else None,
                                                           reason=reason, notify_to=destination)
            else:
                # The goal is its own change: one receipt, never half of a mixed edit.
                if changes:
                    return refused
                goal = prep.normalize_goal(goal if isinstance(goal, str) else None, prep.BRIEF_MAX_CHARS, prep.KIND_PREPARE)
                # JSON escapes and whitespace normalization can reveal a secret absent from value.
                if redact_known_secrets(self.store, goal) != goal:
                    return refused
                if not (callable(own_goal) and own_goal(row, row['goal_text'], goal)):
                    return {**refused, "next_step": msg('preparations.self_change_goal_refused')}
                event = self.service.preparations.change_own(target, work_id, 'goal', {'goal': goal},
                                                           reason=reason, notify_to=destination)
        except prep.PreparationRefusal as exc:
            if operation == 'check' and exc.code != 'self_change_refused':
                return {**refused, "code": exc.code, "next_step": str(exc)}
            return refused
        except (ValueError, TypeError, RecursionError):
            return refused
        after = event['after']
        note = ''
        if operation == 'check':
            from .api_credentials import CredentialError
            note = checks.printed_note(self.store, work_id, json.loads(after['check_spec']))
            try:
                # #1693: the digest stays internal; update_check_state defaults to the run's own current one.
                after = {'check': {key: value for key, value in checks.spec_summary(
                    self.store, json.loads(after['check_spec'])).items() if key != 'digest'}}
            except CredentialError:
                after = {'check': '[redacted]'}
        return {"state": "applied", "draft_id": event['draft_ref'], "category": "preparations",
                "setting": args['setting'], "after": after, "applied": True, "own_run": True,
                "next_step": ' '.join(filter(None, (msg('preparations.self_change_applied'), note)))}

    def _own_proposal_edit(self, args, work_id):
        """#702: apply a schedule edit of a reservation this Work proposed and has not offered yet, or None.

        Nothing the owner has read or accepted changes: the reservation never runs before the owner's
        yes, and its one proposal (bound to its digest) is offered only when the Work ends.  The edit
        itself is limited to a still-proposed row in its own transaction, so an owner's accept landing
        after this check leaves the change as an owner-confirmed draft instead (Codex P1 on #704).
        """
        from . import preparations as prep
        if (args.get("category"), args.get("setting")) != ("preparations", "edit") or not work_id or self.service is None:
            return None
        after, _row = self._normalized("preparations", "edit", args.get("value"))
        changes = json.loads(after)
        row = self.service.preparations.get(changes["id"])
        if not (row and row["state"] == prep.STATE_PROPOSED and row.get("created_from") == work_id
                and self.service.store.notification_of(work_id, "preparation_proposed") is None):
            return None
        requested = {key: value for key, value in changes.items() if key not in ("id", BOUND_TIMEZONE)}
        try:
            self.service.preparations.edit(row["id"], states=(prep.STATE_PROPOSED,), **requested)
        except prep.PreparationRefusal as exc:
            if exc.code == "invalid_state":
                return None
            raise SettingsError(str(exc)) from None
        self._audit({"id": "own-proposal:" + row["id"], "target": "preparations.edit", "before": None, "after": after},
                    "own-proposal")
        return {"state": "applied", "category": "preparations", "setting": "edit", "after": after,
                "applied": True, "own_proposal": True, "response": self._preparation_receipt("edit", after),
                "next_step": ("This reservation is still this Work's own proposal and the owner has not been shown it, so "
                              "Still applied the edit directly. The owner accepts the reservation once, as it now reads; "
                              "do not ask them to confirm the edit separately.")}

    def _apply_owner_request(self, owner, channel, draft, owner_request):
        """Apply a draft the owner's own typed message asked for exactly (#619), or None to leave it waiting.

        The judgment (``owner_request``) reads the owner's message against Still's exact preview;
        no, unavailable or a refused apply leaves the draft waiting for the owner as before.
        """
        try:
            asked = bool(owner_request(draft["summary"]))
        except Exception:
            asked = False
        if not asked:
            return None
        try:
            result = self.confirm(owner, channel, draft["draft_id"], draft["digest"])
        except SettingsError as exc:
            current = self._drafts().get(draft["draft_id"]) or {}
            if current.get("state") == "awaiting-confirmation":
                return None
            raise exc
        self._audit({"id": draft["draft_id"], "target": f"{draft['category']}.{draft['setting']}",
                     "before": draft["before"], "after": draft["after"]}, "owner-request")
        state = result.get("state")
        undo = (f" If the owner asks to undo it, call settings_change with undo=\"{draft['draft_id']}\": Still sets back "
                "exactly the prior value." if result.get("undoable") else "")
        return {"state": state, "draft_id": draft["draft_id"], "category": draft["category"],
                "setting": draft["setting"], "before": draft["before"], "after": draft["after"],
                "summary": draft["summary"], "applied": state == "applied", "owner_request": True,
                "response": result.get("response"), "undoable": bool(result.get("undoable")),
                "next_step": ("The owner's own message asked for exactly this change, so Still applied it without a "
                              "second confirmation. Tell the owner what changed, in their terms." + undo
                              + (self._restarted_instruction(draft) if state == "applied" else ""))}

    def _restarted_instruction(self, draft):
        """#2012: the instruction a row the owner restarted will run, so a wait the AI once wrote into it is seen now."""
        if draft["category"] != "preparations" or draft["setting"] not in ("restore", "resume"):
            return ""
        row = self.service.preparations.get(draft["after"])
        if not row or not row.get("goal_text"):
            return ""
        return (" It runs the instruction written before it stopped, below. The owner asked for this work to run now: where "
                "that text makes it wait for something the owner has not said to wait for (a draft's confirmation, say), or "
                "no longer fits, replace the row now with schedule_preparation (replaces: " + row["id"] + ") and a corrected "
                "goal, then reply. Schedule again what the work needs beside it, such as its closing step.\n"
                "Instruction: " + self.service._redact_known_secrets(row["goal_text"]))

    def _audit(self, row, terminal, error_class=None):
        with self._confirming:
            event = {"at": self.now(), "draft_ref": row["id"], "target": row.get("target"),
                     "before": row.get("before"), "after": row.get("after"), "terminal": terminal}
            if error_class: event["error_class"] = error_class
            self.store.append_config_list("settings_audit", event, 100)

    def _owned(self, owner, channel, draft_id):
        row = self._drafts().get(draft_id)
        if not row or row.get("owner") != owner or row.get("channel") != channel:
            raise SettingsError(msg('settings_orchestrator.draft_not_found'))
        return row

    def confirm(self, owner, channel, draft_id, digest, notify=None):
        """A draft made by the retired control plane can never apply."""
        if not isinstance(draft_id, str) or not isinstance(digest, str):
            raise SettingsError(msg('settings_orchestrator.draft_confirmation_required'))
        row = self._owned(owner, channel, draft_id)
        if row.get("category") in SETTINGS and self.service is not None:
            self.reconcile()
            return self._confirm_owner_setting(row, digest, notify)
        with self._confirming:
            row = self._drafts().get(draft_id) or row
            if row.get("state") == "awaiting-confirmation":
                self._settle(draft_id, "failed", "failed", "retired-control")
        raise SettingsError(RETIRED_CONTROL_MESSAGE)

    def cancel(self, owner, channel, draft_id):
        with self._confirming:
            row = self._owned(owner, channel, draft_id)
            if row["state"] in ("canceled", "superseded"): return {"state": row['state'], "idempotent": True}
            if row["state"] not in ('awaiting-confirmation', 'awaiting-input'): raise SettingsError(msg('settings_orchestrator.draft_cannot_cancel'))
            self._settle(draft_id, "canceled", "canceled",
                         expected={'state': row['state'], 'digest': row['digest']})
            if row.get('category') == 'api_connections' and self.service is not None:
                session = self.service.phone_input_session()
                if session is not None and getattr(session, 'api_draft', {}).get('id') == draft_id:
                    session.finish('cancelled')
                self.service.resume_settings_work()
        return {"state": "canceled", "idempotent": False,
                "response": RECOVERY_DECLINED_MESSAGE if row.get('recovery_of') else msg('settings_orchestrator.the_settings_change_was_canceled_nothing')}

    def handle_text(self, owner, channel, text, owner_typed=True, notify=None):
        """``owner_typed`` (#814 review P1): False for a message Still ran on the owner's
        behalf (a preparation goal, a continuation, a retry); it can never confirm or cancel.

        The ``확인 <id>`` / ``취소 <id>`` forms are kept for compatibility only;
        they are never shown to the owner (#855).

        RULES-OUT-01 (#173): this is the explicit ``/settings`` command, and its
        free text is never re-read for a phrase.  Anything but an id form is the
        read: every connection row already carries its one truthful next action.
        A settings request in the owner's own words reaches the worker, whose
        ``settings_read`` / ``settings_change`` tools read or draft it, including a
        connection disconnect (#183); pausing a connection does not exist."""
        if not isinstance(text, str): raise SettingsError(msg('settings_orchestrator.check_request'))
        value = text.strip()
        match = re.fullmatch(r"(?:confirm|확인)\s+([A-Za-z0-9_-]+)", value, re.I)
        if match:
            if owner_typed is not True: raise SettingsError(NOT_OWNER_TYPED_MESSAGE)
            row = self._owned(owner, channel, match.group(1))
            return self.confirm(owner, channel, row["id"], row.get("digest", ""), notify)
        match = re.fullmatch(r"(?:cancel|취소)\s+([A-Za-z0-9_-]+)", value, re.I)
        if match:
            if owner_typed is not True: raise SettingsError(NOT_OWNER_TYPED_MESSAGE)
            return self.cancel(owner, channel, match.group(1))
        return self.read(owner)
