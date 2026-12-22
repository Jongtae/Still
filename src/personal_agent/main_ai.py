"""The owner's Main AI (기본 AI) route and per-provider API keys (#619).

Settings › AI 연결 shows one card: the **Main AI** that runs Work and, as a
subordinate line, the **Judgment AI** (DecisionEngine, #580) that follows it
by default.  This module owns only the Main AI side:

* a fixed-order chooser model (subscription CLIs, then API providers);
* per-provider API keys in the existing local secret store
  (``api_key:<provider>``), with a one-time migration of the former single
  ``model_key`` slot into the slot of the provider it belonged to;
* one explicit **확인하고 사용** action that probes the candidate route and
  switches only when the probe passes (the #580 probe-and-commit pattern),
  and a separate **확인** that re-probes the current route without switching.

``model_key`` stays the *active* Work key read by the runtime; it is written
only by a successful switch (or cleared when the owner removes the active
provider's key), so saving a key never changes where Work goes.

Invariants (tests/test_main_ai_routes.py):

* reading the status runs no subprocess and calls no model;
* saving or removing a key never switches the Main AI;
* a failed probe leaves the Main AI *and* the Judgment AI unchanged;
* a CLI switch never leaves a model the CLI refuses: a named one refuses the
  switch, a saved one is removed (#1417);
* key values are never returned, only ``saved_at``;
* the Judgment AI follows the new Main AI only when its mode is
  ``follow_main``; a failed judgment probe leaves it needing attention and
  never falls back to another route or key (``decision_routes.follow``);
* #1425: "use connected AIs together" is off by default; turning it on
  refuses, with the reason, a CLI that is not connected, signed out or not
  installed (tests/test_combined_ai_1425.py).
"""
from .messages import msg
import threading
import time

from .providers import validate_model

SUBSCRIPTION_ROUTES = ('codex', 'claude-code', 'grok')
#: API routes offered in the chooser.  Ollama/local is deliberately absent
#: (owner decision 2026-09-26); an existing Ollama config still renders.
API_ROUTES = {
    'openai': {'name': 'OpenAI', 'provider': 'openai', 'endpoint': 'https://api.openai.com/v1',
               'model': 'gpt-6.2-sol', 'destination': 'api.openai.com'},
    'anthropic': {'name': 'Anthropic', 'provider': 'anthropic', 'endpoint': 'https://api.anthropic.com',
                  'model': 'claude-opus-5-5', 'destination': 'api.anthropic.com'},
    'openrouter': {'name': 'OpenRouter', 'provider': 'compatible', 'endpoint': 'https://openrouter.ai/api/v1',
                   'model': 'openrouter/auto', 'destination': 'openrouter.ai'},
    # #1386: xAI's API is OpenAI-compatible (https://docs.x.ai/developers/rest-api-reference);
    # grok-4.7 is the model its own documentation names as the most capable (checked 2026-11-30).
    # #1394: `effort_field` is the Chat Completions field the provider documents for effort
    # (https://docs.x.ai/developers/rest-api-reference/inference/chat-completions.md).
    'xai': {'name': 'xAI', 'provider': 'compatible', 'endpoint': 'https://api.x.ai/v1',
            'model': 'grok-4.7', 'destination': 'api.x.ai', 'effort_field': 'reasoning_effort'},
}
#: The chooser order.  Fixed: switching never re-sorts it (AC2).
CHOOSER_ORDER = (*SUBSCRIPTION_ROUTES, *API_ROUTES)
ENGINE_NAMES = {'codex': 'Codex', 'claude-code': 'Claude Code', 'grok': 'Grok'}
ENGINE_DESTINATIONS = {'codex': msg('decision_routes.openai_codex_subscription_account'), 'claude-code': msg('decision_routes.anthropic_claude_code_subscription_account'),
                      'grok': msg('decision_routes.xai_grok_subscription_account')}
KEY_META = 'api_keys'
MIGRATED = 'api_keys_migrated'
CHECKS = 'main_ai_checks'
#: #679: the owner's Main AI model per subscription CLI (absent: the CLI's own
#: default).  The Work route runs each CLI with its user configuration ignored
#: (Codex `--ignore-user-config`, Claude Code `--setting-sources`/isolated
#: HOME), so a model set in `~/.codex/config.toml` never reaches Work; this is
#: the owner's explicit choice instead, passed as the CLI's `--model`.
SUBSCRIPTION_MODELS = 'subscription_engine_models'
MAIN_AI_CHOICES = 'main_ai_model_choices'
#: Owner-visible note for the Codex model row.
CODEX_CONFIG_NOTE = (msg('main_ai.agentos_isolates_your_personal_codex_settings'))
#: The isolated sidecar deployment has a closed request contract (prompt,
#: engine, bearer, task id; `isolated_engine_sidecar._validate`) and a pinned
#: CLI image, so it takes no model: the setting is hidden and refused there
#: instead of being silently ignored (#679 review).
ISOLATED_MODEL_NOTE = msg('main_ai.the_isolated_runtime_deployment_does_not')
#: #701: owner-facing reasons of the per-route agency line (Settings › AI 연결).
ISOLATED_AGENCY_TEXT = msg('main_ai.the_isolated_runtime_deployment_offers_neither')
STRICT_BROWSER_TEXT = msg('main_ai.the_strict_isolated_profile_does_not')
CLI_SEARCH_NOTE = msg('main_ai.turned_off_only_for_a_task')
CLI_NOT_INSTALLED_TEXT = msg('main_ai.the_cli_was_not_found_on')
CLI_SIGNED_OUT_TEXT = msg('main_ai.the_cli_is_not_signed_in')


#: #1425 (#1423 S1): the owner's "use connected AIs together" choice, off by default:
#: ``{'enabled': bool, 'routes': [subscription route ids]}``.  The Main AI is always included.
TOGETHER = 'combined_ai'
#: #1425: the owner-facing reason a CLI cannot be ticked.
TOGETHER_REASONS = {'isolated': msg('main_ai.together_isolated'), 'not_installed': CLI_NOT_INSTALLED_TEXT,
                    'signed_out': CLI_SIGNED_OUT_TEXT, 'not_connected': msg('main_ai.together_not_connected')}


#: #710: the probe fields ``model_ready`` reads; no response text is kept.
VERIFIED_TEST_FIELDS = ('ok', 'tools_ok', 'fingerprint', 'time', 'provider', 'model', 'runtime_model')


def verified_test(record):
    """The content-free part of a successful Work-route probe (#710)."""
    return {key: record.get(key) for key in VERIFIED_TEST_FIELDS if isinstance(record, dict) and key in record}


def key_slot(provider_id):
    return f'api_key:{provider_id}'


def api_route_of(config):
    """The chooser API route a stored ``model`` config belongs to, or ''."""
    if not isinstance(config, dict):
        return ''
    endpoint = str(config.get('endpoint', '')).rstrip('/')
    for route_id, preset in API_ROUTES.items():
        if config.get('provider') == preset['provider'] and endpoint == preset['endpoint']:
            return route_id
    return ''


class MainAiError(ValueError):
    """An owner-facing refusal; the current Main AI and Judgment AI stay."""


class MainAiRoutes:
    def __init__(self, service, clock=time.time):
        self.service, self.store, self.clock = service, service.store, clock
        self._switching = threading.Lock()

    # -- per-provider keys ------------------------------------------------------
    def _meta(self):
        rows = self.store.config(KEY_META, {})
        return dict(rows) if isinstance(rows, dict) else {}

    def migrate(self):
        """Move the single ``model_key`` into its provider's slot, once.

        The flag is written even when there is nothing to move, so a later
        key typed into the legacy form is never re-attributed.  An existing
        slot is never overwritten.
        """
        if self.store.config(MIGRATED, False):
            return False
        with self.service.lock:
            if self.store.config(MIGRATED, False):
                return False
            route_id = api_route_of(self.store.config('model', {}))
            key = self.store.secret('model_key') or ''
            moved = False
            if route_id and key and not self.store.secret(key_slot(route_id)):
                self.store.secret(key_slot(route_id), key)
                meta = self._meta()
                meta[route_id] = {'saved_at': self.clock(), 'source': 'migrated'}
                self.store.put(KEY_META, meta)
                moved = True
            self.store.put(MIGRATED, True)
            return moved

    def save_key(self, body):
        """Store or remove one provider key.  Never switches the Main AI."""
        if not isinstance(body, dict) or body.get('provider') not in API_ROUTES:
            raise MainAiError('키를 저장할 API를 선택하세요.')
        route_id, key = body['provider'], body.get('key')
        if not isinstance(key, str) or len(key) > 4096 or any(ch.isspace() for ch in key.strip()):
            raise MainAiError(msg('decision_routes.paste_api_key'))
        self.migrate()
        key = key.strip()
        with self.service.lock:
            self.store.secret(key_slot(route_id), key)
            meta = self._meta()
            if key:
                meta[route_id] = {'saved_at': self.clock(), 'source': 'owner'}
            else:
                meta.pop(route_id, None)
                if self.current() == route_id:
                    # The active route loses its key: it now needs attention.
                    # Nothing else is selected in its place (no fallback).
                    self.store.secret('model_key', '')
                    self.store.put('model_test', None)
            self.store.put(KEY_META, meta)
        return self.status()

    def store_slot_key(self, config, key):
        """Keep a Main AI key typed outside the chooser (first setup) in its provider's slot as well."""
        route_id = api_route_of(config)
        if route_id not in API_ROUTES or not key:
            return
        with self.service.lock:
            self.store.secret(key_slot(route_id), key)
            meta = self._meta()
            meta[route_id] = {'saved_at': self.clock(), 'source': 'owner'}
            self.store.put(KEY_META, meta)

    def store_openrouter_key(self, key):
        """OpenRouter PKCE result: saved into its slot, never activated."""
        return self.save_key({'provider': 'openrouter', 'key': key})

    # -- read model (no subprocess, no model call) ------------------------------
    def current(self):
        selected = (self.store.config('subscription_engine', {}) or {}).get('id', '')
        if selected:
            return selected
        model = self.store.config('model', {}) or {}
        if not model.get('model'):
            return ''
        return api_route_of(model) or 'other'

    def _checks(self):
        rows = self.store.config(CHECKS, {})
        return dict(rows) if isinstance(rows, dict) else {}

    def subscription_model(self, route_id):
        """The owner's Work model for one CLI, or '' for the CLI's own default (#679)."""
        from .decision_adapters import valid_model_id
        rows = self.store.config(SUBSCRIPTION_MODELS, {})
        model = rows.get(route_id) if isinstance(rows, dict) else None
        return model if valid_model_id(model) else ''

    def _choice(self, route_id):
        rows = self.store.config(MAIN_AI_CHOICES, {})
        row = rows.get(route_id, {}) if isinstance(rows, dict) else {}
        if row:
            return dict(row)
        if route_id in SUBSCRIPTION_ROUTES:
            pinned = bool(self.subscription_model(route_id))
        else:
            config = self.store.config('model', {}) or {}
            pinned = api_route_of(config) == route_id and config.get('model') != API_ROUTES[route_id]['model']
        return {'mode': 'pinned' if pinned else 'auto', 'effort': ''}

    def subscription_effort(self, route_id):
        from .decision_adapters import valid_effort
        effort = self._choice(route_id).get('effort', '')
        return effort if valid_effort(effort) else ''

    def _save_choice(self, route_id, mode, effort):
        with self.service.lock:
            rows = dict(self.store.config(MAIN_AI_CHOICES, {}) or {})
            rows[route_id] = {'mode': mode, 'effort': effort}
            self.store.put(MAIN_AI_CHOICES, rows)

    def _record_check(self, route_id, record):
        with self.service.lock:
            rows = self._checks()
            rows[route_id] = {**record, 'checked_at': self.clock()}
            self.store.put(CHECKS, rows)
            if record.get('state') == 'ok':
                # #1426: a passing Settings check ends the route's usage-limit cooldown.
                from .orchestrator import clear_usage_limit
                clear_usage_limit(self.store, route_id)

    def agency(self, route_id, isolated, saved_key=False, engine=None):
        """#701: whether this route's own web search and the browser tools are available, and why not.

        Read-only: stored configuration and remembered observations only, no
        subprocess and no model call.  A CLI's own search that is available can
        still be off for a single Work whose prompt carries private material
        (the per-turn gate); ``note`` says so.  ``engine`` is the CLI's row
        from ``subscription_engine_status`` (installed, login): a CLI that is
        not installed or is signed out cannot run, so neither is available.
        """
        from .bounded_execution import BOUNDED_PROFILE
        from .search_providers import NATIVE_DESTINATIONS, NATIVE_REASONS, ProviderRegistry
        profile = getattr(self.service, 'browser_profile', None)
        browser_reason = None
        try:
            browser_reason = profile.unavailable_reason() if profile is not None else 'platform'
        except Exception:
            browser_reason = 'platform'
        browser_text = profile.unavailable_message() if browser_reason and profile is not None else ''

        def row(available, reason='', text='', note=''):
            return {'available': bool(available), 'reason': '' if available else reason,
                    'reason_text': '' if available else text, 'note': note if available else ''}
        registry = ProviderRegistry.from_store(self.store)
        if route_id in SUBSCRIPTION_ROUTES:
            host_profile = self.service.subscription_isolation()['profile'] if hasattr(self.service, 'subscription_isolation') \
                else BOUNDED_PROFILE
            if isolated:
                return {'search': row(False, 'isolated', ISOLATED_AGENCY_TEXT), 'browser': row(False, 'isolated', ISOLATED_AGENCY_TEXT)}
            engine = engine if isinstance(engine, dict) else {}
            if not engine.get('installed'):
                return {'search': row(False, 'not_installed', CLI_NOT_INSTALLED_TEXT),
                        'browser': row(False, 'not_installed', CLI_NOT_INSTALLED_TEXT)}
            if (engine.get('login') or {}).get('state') == 'signed-out':
                return {'search': row(False, 'signed_out', CLI_SIGNED_OUT_TEXT),
                        'browser': row(False, 'signed_out', CLI_SIGNED_OUT_TEXT)}
            if host_profile != BOUNDED_PROFILE:
                return {'search': row(False, 'strict_profile', NATIVE_REASONS['strict_profile']),
                        'browser': row(False, 'strict_profile', STRICT_BROWSER_TEXT)}
            # #211: a cloud provider turn uses Still's own search (Bedrock has no WebSearch).
            clouds = getattr(self.service, 'cloud_engines', None)
            if clouds is not None and clouds.provider(route_id) != 'subscription':
                return {'search': row(False, 'cloud_provider', NATIVE_REASONS['cloud_provider']),
                        'browser': row(browser_reason is None, browser_reason or '', browser_text)}
            recorded = registry.recorded_native(route_id, route_id) or {}
            refused = recorded.get('state') == 'unavailable'
            search = row(not refused, recorded.get('reason') or 'refused',
                         NATIVE_REASONS.get(recorded.get('reason') or 'refused', ''), CLI_SEARCH_NOTE)
            return {'search': search, 'browser': row(browser_reason is None, browser_reason or '', browser_text)}
        preset = API_ROUTES.get(route_id) or {}
        if route_id not in NATIVE_DESTINATIONS:
            # #1386: the same rule the runtime applies (``search_providers.native_route``).
            search = row(False, 'no_native_search', NATIVE_REASONS['no_native_search'])
        elif not saved_key:
            search = row(False, 'no_api_key', NATIVE_REASONS['no_api_key'])
        else:
            fingerprint = registry.fingerprint(route_id, {'endpoint': preset.get('endpoint', ''),
                                                          'model': preset.get('model', '')})
            status = registry.native_status()
            recorded = status if status.get('route') == route_id else (registry.recorded_native(route_id, fingerprint) or {})
            refused = recorded.get('state') == 'unavailable'
            search = row(not refused, recorded.get('reason') or 'rejected', NATIVE_REASONS.get(recorded.get('reason') or 'rejected', ''))
        return {'search': search, 'browser': row(browser_reason is None, browser_reason or '', browser_text)}

    def status(self):
        self.migrate()
        current = self.current()
        model = self.store.config('model', {}) or {}
        meta, checks = self._meta(), self._checks()
        engines = {item['id']: item for item in self.service.subscription_engine_status()['engines']}
        isolated = bool(getattr(self.service, 'isolated_engine_adapter', None))
        model_test = self.store.config('model_test')
        routes = []
        for route_id in CHOOSER_ORDER:
            check = checks.get(route_id)
            choice = self._choice(route_id)
            if route_id in SUBSCRIPTION_ROUTES:
                engine = engine_row = engines.get(route_id) or {}
                login = engine.get('login') or {'state': 'unchecked'}
                # #211: the engine's cloud provider profile; its destination replaces the subscription account's.
                clouds = getattr(self.service, 'cloud_engines', None)
                # #1404: only the engines that have cloud provider profiles show that form.
                from .cloud_engines import ENGINES as CLOUD_ENGINES
                cloud = clouds.status(route_id) if clouds is not None and route_id in CLOUD_ENGINES else None
                destination = (cloud.get('destination') or cloud['provider']) if cloud and cloud['provider'] != 'subscription' \
                    else ENGINE_DESTINATIONS[route_id]
                routes.append({'id': route_id, 'kind': 'subscription', 'name': ENGINE_NAMES[route_id],
                               'destination': destination, 'cloud': cloud, 'installed': bool(engine_row.get('installed')),
                               'login': login, 'credential': bool(engine.get('credential')), 'check': check,
                               # #679: '' means the CLI's own default.
                               # Shown even when isolated, so a refused Work names it;
                               # 확인하고 사용 there clears it.
                               'model': self.subscription_model(route_id),
                               'model_mode': choice['mode'], 'default_model': '', 'effort': choice['effort'],
                               'model_selectable': not isolated,
                               'model_note': ISOLATED_MODEL_NOTE if isolated
                               else CODEX_CONFIG_NOTE if route_id == 'codex' else '',
                               'agency': self.agency(route_id, isolated, engine=engine),
                               # The isolated deployment runs its sidecar, never either transport.
                               **({} if isolated else self._transport(route_id, cloud))})
                continue
            preset = API_ROUTES[route_id]
            saved = bool(self.store.secret(key_slot(route_id)))
            active_key = current == route_id and saved and \
                self.store.secret(key_slot(route_id)) == (self.store.secret('model_key') or '')
            routes.append({'id': route_id, 'kind': 'api', 'name': preset['name'], 'destination': preset['destination'],
                           'model': model.get('model') if current == route_id else (checks.get(route_id, {}).get('config') or {}).get('model', preset['model']),
                           'model_mode': choice['mode'], 'default_model': preset['model'], 'effort': choice['effort'],
                           'key': {'saved': saved, 'saved_at': (meta.get(route_id) or {}).get('saved_at') if saved else None,
                                   # A replaced key of the current route is used only after 확인하고 사용.
                                   'pending': bool(current == route_id and saved and not active_key)},
                           'check': check, 'agency': self.agency(route_id, isolated, saved)})
        last = None
        if current in SUBSCRIPTION_ROUTES:
            login = (engines.get(current) or {}).get('login') or {}
            last = {'state': login.get('state', 'unchecked'), 'checked_at': login.get('checked_at')}
        elif current:
            ready = self.service.model_ready(model, model_test)
            tested = model_test if isinstance(model_test, dict) else {}
            last = {'state': 'ok' if ready else 'failed' if tested.get('time') else 'unchecked',
                    'checked_at': tested.get('time'), 'error': tested.get('error', '') if not ready else ''}
        other = None
        if current == 'other':
            other = {'provider': model.get('provider', ''), 'model': model.get('model', ''),
                     'destination': str(model.get('endpoint', ''))}
        return {'current': current, 'routes': routes, 'last_check': last, 'other': other,
                'order': list(CHOOSER_ORDER), 'together': self._together(routes, current, isolated)}

    def _transport(self, route_id, cloud=None):
        """#1554: how this subscription AI's Work turns reach it, for a read-only Settings line.

        ``engine_transport`` is ``acp`` or ``cli`` for an engine with a pinned ACP adapter (absent
        otherwise).  ``transport_kept`` says why its turns keep the CLI path: ``setting`` (the owner
        stored it), ``profile`` (the strict-isolated or an unrecognised profile), ``cloud`` (a cloud provider profile) or ``ai_connections`` (the owner's AI
        connections are on), the same conditions ``BoundedExecutionAdapter._execute`` applies.
        ``transport_fallback`` is the reason its last ACP turn ran on the CLI path instead, until a
        turn runs over ACP again.  Read from the store only.
        """
        from .bounded_execution import ACP_ADAPTERS, ENGINE_TRANSPORT_FALLBACK, engine_transport
        if route_id not in ACP_ADAPTERS:
            return {}
        transport, kept = engine_transport(self.store, route_id), ''
        if transport == 'cli':
            kept = 'setting'
        elif not self._trusted_local():
            transport, kept = 'cli', 'profile'
        elif cloud and cloud.get('provider') not in (None, 'subscription'):
            transport, kept = 'cli', 'cloud'
        elif self._ai_connections_on():
            transport, kept = 'cli', 'ai_connections'
        told = self.store.config(ENGINE_TRANSPORT_FALLBACK, {})
        fallback = told.get(route_id) if isinstance(told, dict) and transport == 'acp' else None
        return {'engine_transport': transport, 'transport_kept': kept,
                'transport_fallback': fallback if isinstance(fallback, str) else ''}

    def prepare_acp_adapters(self, prepare=None):
        """#1566: at start, install the pinned ACP adapters in the background when an engine runs over ACP.

        So the first Work after an adapter update need not take the CLI path.  #1572: any engine with a
        pinned adapter counts, the Main AI or a worker, when its CLI is installed and its turns would run
        over ACP (the conditions ``_transport`` reads); installs nothing otherwise.  One install covers
        every adapter.  Returns whether an install was started.
        """
        from .bounded_execution import ACP_ADAPTERS
        if getattr(self.service, 'isolated_engine_adapter', None):
            return False
        current = self.current()
        installed = {row['id'] for row in self.service.subscription_engine_status()['engines'] if row.get('installed')}
        clouds = getattr(self.service, 'cloud_engines', None)
        from .cloud_engines import ENGINES as CLOUD_ENGINES

        def over_acp(route_id):
            cloud = clouds.status(route_id) if clouds is not None and route_id in CLOUD_ENGINES else None
            return self._transport(route_id, cloud).get('engine_transport') == 'acp'
        if not any((route_id == current or route_id in installed) and over_acp(route_id) for route_id in ACP_ADAPTERS):
            return False
        from . import acp_adapters
        if acp_adapters.ready(self.store.root):
            return False
        return bool((prepare or acp_adapters.prepare_in_background)(self.store.root))

    def _trusted_local(self):
        """Whether Work turns run the trusted-local profile, the only one an ACP turn runs (fails closed)."""
        from .bounded_execution import BOUNDED_PROFILE
        isolation = getattr(self.service, 'subscription_isolation', None)
        try:
            return callable(isolation) and isolation().get('profile') == BOUNDED_PROFILE
        except Exception:
            return False

    def _ai_connections_on(self):
        enabled = getattr(self.service, 'ai_connections_enabled', None)
        try:
            return bool(enabled()) if callable(enabled) else False
        except Exception:
            return False

    # -- #1425 (#1423 S1): use connected AIs together -----------------------------
    def _together_stored(self):
        row = self.store.config(TOGETHER, {})
        row = row if isinstance(row, dict) else {}
        routes = row.get('routes') if isinstance(row.get('routes'), list) else []
        return {'enabled': row.get('enabled') is True, 'routes': [item for item in SUBSCRIPTION_ROUTES if item in routes]}

    @staticmethod
    def _joinable(row, current, isolated):
        """'' when the CLI ``row`` may join the Main AI, else the reason it may not (#1425).

        The rule the worker catalogue applies to a route other than the Main AI
        (#710): installed, not last seen signed out, and connected once with
        확인하고 사용 (its check passed).  The isolated deployment runs only the
        Main AI's engine.  Read from the status row only: no subprocess, no model.
        """
        if row['id'] == current:
            return 'main_ai'
        if isolated:
            return 'isolated'
        if not row.get('installed'):
            return 'not_installed'
        if (row.get('login') or {}).get('state') == 'signed-out':
            return 'signed_out'
        if (row.get('check') or {}).get('state') != 'ok':
            return 'not_connected'
        return ''

    def _together(self, routes, current, isolated):
        stored = self._together_stored()
        candidates = []
        for row in routes:
            if row['kind'] != 'subscription':
                continue
            reason = self._joinable(row, current, isolated)
            candidates.append({'id': row['id'], 'name': row['name'], 'destination': row.get('destination') or '',
                               'ticked': row['id'] in stored['routes'], 'joinable': not reason, 'reason': reason,
                               'reason_text': TOGETHER_REASONS.get(reason, '')})
        return {**stored, 'candidates': candidates}

    def together_members(self):
        """The CLIs ticked to work with the Main AI while the setting is on, else ``()`` (#1425).

        A stored-configuration read only; whether each can run now is the
        worker catalogue's own availability (``Catalogue.combined``).
        """
        stored = self._together_stored()
        return tuple(stored['routes']) if stored['enabled'] else ()

    def set_together(self, body):
        """Turn "use connected AIs together" on or off and choose its AIs (#1425).

        ``{'enabled': bool, 'routes': [ids]}``; ``routes`` left out keeps the
        ticked ones.  Turning it on refuses, with the reason and changing
        nothing, an AI that is not connected, signed out or not installed, and
        a choice with no AI besides the Main AI.  Turning it off is always
        allowed.  Nothing is probed: the status read runs no subprocess.
        """
        if not isinstance(body, dict) or not isinstance(body.get('enabled'), bool):
            raise MainAiError(msg('main_ai.together_unknown', listed=', '.join(SUBSCRIPTION_ROUTES)))
        chosen = self.together_choice(body['enabled'], body.get('routes'))
        with self.service.lock:
            self.store.put(TOGETHER, {'enabled': body['enabled'], 'routes': chosen})
        return {'main_ai': self.status()}

    def together_choice(self, enabled, routes=None, status=None):
        """The CLIs a ``set_together`` would store, or a ``MainAiError`` naming the AI and why (#1425).

        ``routes`` None keeps the ticked ones.  The Main AI itself is dropped:
        it is always included.  The Settings card and the conversation's
        settings request (``SettingsOrchestrator``) both check with this rule.
        """
        status = status or self.status()
        together = status['together']
        routes = together['routes'] if routes is None else routes
        if not isinstance(routes, list) or any(item not in SUBSCRIPTION_ROUTES for item in routes):
            raise MainAiError(msg('main_ai.together_unknown', listed=', '.join(SUBSCRIPTION_ROUTES)))
        chosen = [item for item in SUBSCRIPTION_ROUTES if item in routes and item != status['current']]
        if enabled:
            rows = {row['id']: row for row in together['candidates']}
            for item in chosen:
                if not rows[item]['joinable']:
                    raise MainAiError(msg('main_ai.together_refused', name=rows[item]['name'],
                                          reason=rows[item]['reason_text']))
            if not chosen:
                raise MainAiError(msg('main_ai.together_empty'))
        return chosen

    # -- explicit owner actions --------------------------------------------------
    def activate(self, body):
        """확인하고 사용: probe the chosen route, switch only if it passes.

        Then, when the Judgment AI follows the Main AI, re-resolve it for the
        new Main AI (its own probe; failure leaves it needing attention).
        """
        if not self._switching.acquire(blocking=False):
            raise MainAiError('이미 기본 AI를 확인하고 있습니다. 끝난 뒤 다시 시도하세요.')
        try:
            route_id = body.get('route') if isinstance(body, dict) else None
            if route_id not in CHOOSER_ORDER:
                raise MainAiError('사용할 기본 AI를 선택하세요.')
            # #1051: Auto (the route's default model) or Pinned, and an effort.
            # Checked before anything changes.  A field the body leaves out keeps
            # the saved value, so `/ai <route>` alone never clears a choice.
            from .decision_adapters import valid_effort, valid_model_id
            unchanged = ' 현재 기본 AI와 판단 AI는 그대로입니다.'
            saved = self._choice(route_id)
            model = body.get('model')
            if isinstance(model, str):
                model = model.strip()
            mode = body.get('model_mode')
            isolated = route_id in SUBSCRIPTION_ROUTES and bool(getattr(self.service, 'isolated_engine_adapter', None))
            effort = body.get('effort') if 'effort' in body else ('' if isolated else saved.get('effort', ''))
            if 'model_mode' in body and mode not in ('auto', 'pinned'):
                raise MainAiError('모델 방식은 자동 또는 고정 중에서 고르세요.' + unchanged)
            if not isinstance(effort, str) or (effort and not valid_effort(effort)):
                raise MainAiError('추론 수준을 목록에서 고르세요.' + unchanged)
            if mode == 'pinned' and not valid_model_id(model):
                raise MainAiError('고정할 모델을 목록에서 고르세요.' + unchanged)
            if model and not valid_model_id(model):
                raise MainAiError('모델 이름 형식을 확인하세요.' + unchanged)
            if isolated and (mode == 'pinned' or model or effort):
                raise MainAiError(ISOLATED_MODEL_NOTE + unchanged)
            if mode == 'auto':
                model = '' if route_id in SUBSCRIPTION_ROUTES else API_ROUTES[route_id]['model']
            self.migrate()
            notice = None
            if route_id in SUBSCRIPTION_ROUTES:
                # None keeps the saved model (an old body without one), if the route can run it (#1417).
                notice = self._activate_subscription(route_id, model)
                mode = mode or ('pinned' if self.subscription_model(route_id) else 'auto')
            else:
                self._activate_api(route_id, model, effort)
                mode = mode or ('pinned' if self.store.config('model', {}).get('model') != API_ROUTES[route_id]['model']
                                else 'auto')
            self._save_choice(route_id, mode, effort)
            judgment = self.service.decision_routes.follow_main_switched(route_id)
            return {'main_ai': self.status(), 'decision_route': self.service.decision_routes.status(),
                    'judgment': judgment, 'model_notice': notice}
        finally:
            self._switching.release()

    def _check_model(self, route_id, model):
        """Whether the route can run ``model`` (#1417): ``answered``, ``refused`` or ``unverified``.

        A model the route itself lists (the Codex account catalog, else the documented names) and
        has not refused is taken as listed, with no call; any other pin is run once on the CLI.
        """
        from .decision_routes import DOCUMENTED_MODELS
        from .orchestrator import refused_models, remember_model_refusal
        if model not in refused_models(self.store).get(route_id, set()):
            listed = DOCUMENTED_MODELS.get(route_id)
            if route_id == 'codex':
                try:
                    listed = self.service.decision_routes.bundled_models(route_id)
                except Exception:  # noqa: BLE001 - no readable catalog: the model is run instead
                    listed = None
            if model in (listed or ()):
                return 'answered'
        verdict = self.service.decision_routes.try_cli_model(route_id, model)
        if verdict == 'refused':
            remember_model_refusal(self.store, route_id, model)
        return verdict

    def _activate_subscription(self, route_id, model_name=None):
        """Switch to one CLI; the owner-facing ``{'text', 'values'}`` about its model, or None.

        The model the route will use (the named one, else the saved pin) is checked before
        anything changes (#1417): a named model the CLI refuses refuses the switch, and a saved
        one it refuses is removed, so a switch never leaves a model that cannot run.
        """
        # #679: an explicit Work model for this CLI ('' clears it to the CLI
        # default); checked for shape before anything else changes.
        from .decision_adapters import valid_model_id
        isolated = bool(getattr(self.service, 'isolated_engine_adapter', None))
        if model_name is not None:
            model_name = model_name.strip() if isinstance(model_name, str) else model_name
            if model_name and not valid_model_id(model_name):
                raise MainAiError('모델 이름 형식을 확인하세요. 현재 기본 AI와 판단 AI는 그대로입니다.')
            if model_name and isolated:
                raise MainAiError(ISOLATED_MODEL_NOTE + ' 현재 기본 AI와 판단 AI는 그대로입니다.')
        name = ENGINE_NAMES[route_id]
        used = self.subscription_model(route_id) if model_name is None else model_name
        verdict = ''
        if used and not isolated:
            verdict = self._check_model(route_id, used)
            if verdict == 'refused' and model_name is not None:
                raise MainAiError(msg('main_ai.model_refused', name=name, model=used))
        # The isolated sidecar takes no model, and every Work with a saved one is refused.
        stale = bool(used) and model_name is None and (isolated or verdict == 'refused')
        try:
            # The owner's 확인하고 사용 is the login attestation; the CLI's own
            # login check runs first and a known sign-out refuses the switch.
            # `activate` re-points a following Judgment AI itself, once, below.
            self.service.connect_subscription_engine({'engine': route_id, 'officially_authenticated': True},
                                                     follow=False)
        except ValueError as exc:
            self._record_check(route_id, {'state': 'failed', 'failure': str(exc)[:300]})
            raise MainAiError(f'{exc} 현재 기본 AI와 판단 AI는 그대로입니다.') from None
        if model_name is not None or stale:
            with self.service.lock:
                rows = self.store.config(SUBSCRIPTION_MODELS, {})
                rows = dict(rows) if isinstance(rows, dict) else {}
                if model_name:
                    rows[route_id] = model_name
                else:
                    rows.pop(route_id, None)
                self.store.put(SUBSCRIPTION_MODELS, rows)
        self._record_check(route_id, {'state': 'ok'})
        if stale:
            return {'text': msg('main_ai.saved_model_removed'), 'values': {'name': name, 'model': used}}
        if verdict == 'unverified':
            return {'text': msg('main_ai.model_unverified'), 'values': {'model': used}}
        return None

    def _activate_api(self, route_id, model_name, effort=''):
        preset = API_ROUTES[route_id]
        key = self.store.secret(key_slot(route_id)) or ''
        if not key:
            self._record_check(route_id, {'state': 'failed', 'failure': 'not-configured'})
            raise MainAiError(f'{preset["name"]} API 키가 저장되어 있지 않습니다. 키를 먼저 저장하세요. '
                              '현재 기본 AI와 판단 AI는 그대로입니다.')
        current = self.store.config('model', {}) or {}
        if not isinstance(model_name, str) or not model_name.strip():
            model_name = current.get('model') if api_route_of(current) == route_id else preset['model']
        try:
            config = validate_model({'provider': preset['provider'], 'endpoint': preset['endpoint'],
                                     'model': model_name.strip(), 'effort': effort})
        except ValueError as exc:
            raise MainAiError(str(exc)) from None
        record = self.service.probe_model(config, key)
        if not record['ok']:
            self._record_check(route_id, {'state': 'failed', 'failure': record.get('error', '')[:300]})
            # #10: one catalog template, so the browser, Telegram and terminal
            # seams translate it with the catalogued provider error inside.
            raise MainAiError(msg('main_ai.api_check_failed', name=preset['name'],
                                  error=record.get('error') or msg('main_ai.no_response')))
        with self.service.lock:
            self.store.put('model', config)
            self.store.secret('model_key', key)
            self.store.put('model_test', record)
            self.store.put('model_draft_test', None)
            self.store.put('subscription_engine', {})
        # #710: the verified config and its tool-call probe stay with this
        # route's check, so the orchestrator may offer the route as a worker
        # after the owner switches the Main AI elsewhere (key unchanged since).
        self._record_check(route_id, {'state': 'ok', 'config': config, 'test': verified_test(record)})

    # -- owner-typed /ai (#1017): the same switch with no model in between --------
    @staticmethod
    def _switchable(row):
        """A route a switch can be tried on now; ``activate`` still checks it first.

        #1389: a CLI last observed signed out is still listed.  That record may
        predate a new sign-in, and the switch re-runs the CLI's login check.
        """
        if row['kind'] == 'subscription':
            return row['installed']
        return row['key']['saved']

    @staticmethod
    def _listed(row):
        signed_out = row['kind'] == 'subscription' and (row.get('login') or {}).get('state') == 'signed-out'
        return f"{row['name']} (/ai {row['id']}{', 마지막 확인 때 로그아웃 상태' if signed_out else ''})"

    @staticmethod
    def _compact(text):
        return ''.join(ch for ch in str(text).casefold() if ch.isalnum())

    def command(self, argument):
        """``/ai`` lists the Main AI and its switch targets; ``/ai <route> [model]`` is 확인하고 사용.

        No model is asked anything: the AI being replaced may be the one that
        cannot answer (usage limit, signed out).  A refusal raises
        ``MainAiError`` and changes nothing.
        """
        status = self.status()
        routes, current = status['routes'], status['current']
        names = {row['id']: row['name'] for row in routes}
        words = (argument or '').split()
        if not words:
            ready = [row for row in routes if row['id'] != current and self._switchable(row)]
            lines = [f"기본 AI: {names.get(current) or ('기타 연결' if current else '없음')}",
                              '바꿀 수 있는 AI: ' + (', '.join(self._listed(row) for row in ready)
                                                   if ready else '지금은 없음. 연결은 설정 › AI에서 합니다.')]
            judgment = self.service.decision_routes.status()
            if judgment['active'].get('source') == 'fallback':
                lines.append(judgment['effective']['text'])
            return '\n'.join(lines)
        keys = {row['id']: (self._compact(row['id']), self._compact(row['name'])) for row in routes}
        # #1215: a listed name can be several words ("Claude Code"); the longest leading words that name
        # exactly one AI are its name, and only a word after them is a model.
        found, used = [], 0
        for count in range(len(words), 0, -1):
            wanted = self._compact(''.join(words[:count]))
            exact = [row for row in routes if wanted in keys[row['id']]]
            if len(exact) == 1:
                found, used = exact, count
                break
        if not found:
            wanted = self._compact(words[0])
            found = [row for row in routes if wanted and any(key.startswith(wanted) for key in keys[row['id']])]
            used = 1
        if len(found) != 1:
            raise MainAiError(f"'{words[0]}'에 맞는 AI를 하나로 찾지 못했어요. 다음 중 하나를 적어 주세요: "
                              f"{', '.join(row['id'] for row in routes)}. 기본 AI는 그대로입니다.")
        rest = words[used:]
        if len(rest) > 1:
            raise MainAiError('/ai 다음에 AI 이름과, 필요하면 모델 하나만 적어 주세요. 기본 AI는 그대로입니다.')
        row = found[0]
        if row['id'] == current and not rest:
            return f"기본 AI는 이미 {row['name']}입니다. 바꿀 것이 없습니다."
        result = self.activate({'route': row['id'], **({'model': rest[0]} if rest else {})})
        model = next((item.get('model') for item in result['main_ai']['routes'] if item['id'] == row['id']), '')
        # #1417: "확인을 통과했고" only when the check covered the model the route uses.
        notice = result.get('model_notice')
        unchecked = bool(notice) and notice['text'] == msg('main_ai.model_unverified')
        lines = [f"기본 AI를 {row['name']}{f' · {model}' if model else ''}(으)로 바꿨어요. "
                 f"{'로그인 확인은 통과했고' if unchecked else '확인을 통과했고'}, 다음 요청부터 적용됩니다.",
                 f"작업 내용 전송처: {row['destination']}"]
        if notice:
            lines.append(notice['text'].format(**notice['values']))
        judgment = result.get('judgment') or {}
        if judgment.get('state') == 'queued':
            lines.append(f"판단 AI도 {row['name']}에 맞춰 확인하는 중이에요(1분쯤 걸려요). "
                         f"그동안 보내신 요청은 {row['name']}이(가) 바로 처리합니다.")
        elif judgment.get('message'):
            lines.append(judgment['message'])
        return '\n'.join(lines)

    def check(self):
        """확인: re-probe the current Main AI.  Never switches."""
        current = self.current()
        if not current:
            raise MainAiError('확인할 기본 AI가 없습니다. 변경에서 하나를 고르세요.')
        if current in SUBSCRIPTION_ROUTES:
            login = self.service.check_engine_login(current)
            self._record_check(current, {'state': 'failed' if login.get('state') == 'signed-out' else 'ok',
                                         'login': login.get('state')})
        else:
            result = self.service.test_model()
            if current in API_ROUTES:
                record = {'state': 'ok' if result['ok'] else 'failed', 'failure': (result.get('error') or '')[:300]}
                # #710 review: a passing recheck keeps the verified config and the
                # probe's content-free fields, so the route stays offerable as a
                # worker after a later Main AI switch.  Only when the probed key is
                # the route's saved key: a replaced key waiting for 확인하고 사용 is
                # not the one that passed.
                config, test = self.store.config('model', {}) or {}, self.store.config('model_test')
                probed = self.store.secret('model_key') or ''
                if result['ok'] and api_route_of(config) == current and isinstance(test, dict) \
                        and probed and self.store.secret(key_slot(current)) == probed:
                    record.update(config=dict(config), test=verified_test(test))
                self._record_check(current, record)
        return {'main_ai': self.status()}
