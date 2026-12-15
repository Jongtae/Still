"""Owner-selectable DecisionEngine routes (DECISION-ROUTE-01 / #580).

The DecisionEngine route answers bounded semantic questions ("is this a
retry of the failed Work?").  It is a third role, distinct from the
Still assistant identity and from the Work-execution route
(#504, ``subscription_engine`` / ``model`` config).  This module owns only
the decision route:

* ``decision_route`` config row - the *active* route, written only by an
  explicit owner activation that passed its probe/qualification.  When the
  row is absent the #417 default applies (OpenAI ``gpt-6-luna`` when an
  OpenAI key is already the owner's choice for that destination).
* ``decision_route_checks`` - the last explicit check per route option,
  content free.
* ``decision_cli_capabilities`` - what each installed CLI's own ``--help``
  declared, recorded on explicit owner action.

Invariants (tested in tests/test_decision_routes.py):

* reading the status (Settings) runs no subprocess and calls no model;
* saving a credential never activates a route;
* a failed activation leaves the previous route unchanged;
* activating a decision route never writes the Work-execution rows, and the
  legacy Work route selection never writes ``decision_route``; only the #619
  Main AI switch re-resolves a Judgment AI whose mode is ``follow_main``
  (its own probe; #988 keeps orchestration on a qualified active route when
  the followed route has no qualified candidate, with an owner-visible notice);
* explicit routes never fall back to another route;
* ``lowest_qualified`` selects only among declared candidates (the owner's,
  or the ranked cheapest-first list below, #679) that pass the versioned
  qualification suite in order; none passing is an explicit failure, never a
  jump to another model or route;
* ``fastest_qualified`` (#472, the default) selects among the same declared
  candidates: every one runs the suite and the fastest that passes is used
  (``pick_fastest``); none passing is the same explicit failure;
* listing models (#679) runs only on the owner's explicit 모델 목록 새로고침,
  never on opening Settings; a listed model is not a verified model;
* the Main AI switch never waits for the Judgment AI qualification (#685):
  it queues one ``decision_qualification_jobs`` row per follow route, the
  service work loop dispatches it, and the ``decision_route`` row changes
  only when that qualification passes (a failed or cancelled job leaves it).
"""
from .messages import msg
import json
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .decision import (DEFAULT_DECISION_MODEL, DEFAULT_DECISION_PROVIDER, OUTCOME_DECIDED,
                       ROUTE_DIRECT_API, ROUTE_JEV, ROUTE_SUBSCRIPTION_CLI, DecisionContext,
                       ModelDecisionEngine, UnavailableDecisionEngine, valid_api_effort)
import re
import threading

from .decision_adapters import (CLI_BINARIES, JEV_DEFAULT_MODEL, JEV_DESTINATION, JEV_MODELS_ENDPOINT, JevDecisionEngine,
                                SubscriptionCliDecisionEngine, bounded_run, cli_fingerprint, codex_disable_plan,
                                codex_still_enabled, parse_codex_features, valid_effort, valid_model_id)
from .bounded_execution import (ExecutionError, _peer_codex_auth_lock, bounded_run, parse_cli_version,
                                strict_allowed_features)
from .codex_app_server import APP_SERVER_SETTING, CodexJudgmentServer
from .cloud_engines import SUBSCRIPTION
from .decision_qualification import CASE_IDS, SUITE_VERSION, qualify
from .main_ai import API_ROUTES, CHOOSER_ORDER, api_route_of, key_slot
from .providers import ProviderError, request_json

ROUTE_OFF = 'off'
TRANSPORTS = (ROUTE_DIRECT_API, ROUTE_JEV, ROUTE_SUBSCRIPTION_CLI, ROUTE_OFF)
POLICY_ENGINE_DEFAULT = 'engine_default'
POLICY_EXPLICIT = 'explicit'
POLICY_LOWEST_QUALIFIED = 'lowest_qualified'
#: #472: owner direction 2026-10-31 - choose the Judgment model by speed and
#: quality, not price.  The default in follow and separate mode.
POLICY_FASTEST_QUALIFIED = 'fastest_qualified'
MODEL_POLICIES = (POLICY_ENGINE_DEFAULT, POLICY_EXPLICIT, POLICY_LOWEST_QUALIFIED, POLICY_FASTEST_QUALIFIED)
#: Policies that choose among several candidates.
CANDIDATE_POLICIES = (POLICY_LOWEST_QUALIFIED, POLICY_FASTEST_QUALIFIED)
#: #472/#470: runs of a case that answered but failed, for ``fastest_qualified``;
#: the case passes on a majority of them (2 of 3).
FASTEST_TRIALS = 3
#: #472: a qualified candidate whose p95 is above this multiple of the best
#: qualified p95 ranks behind every candidate within it (a slow tail).
P95_GUARD_FACTOR = 1.5
#: #472: p50s within this ratio of the fastest count as the same speed; among
#: them the higher pass rate, then score, then the ranked order decides.
LATENCY_TIE_RATIO = 1.10
MAX_CANDIDATES = 3
#: #619: the Judgment AI follows the Main AI (default for a fresh install and
#: for owners on the #417 implicit default).  A follow row records the Main AI
#: it was resolved for; once the Main AI differs it answers unavailable until
#: it is re-resolved, so a judgment never goes to a destination the owner did
#: not see next to the current Main AI.
MODE_FOLLOW = 'follow_main'

# --- Judgment models (SEC-JUDGE-01 / #679) -------------------------------------
#: Ranked, cheapest-first Judgment model candidates per route.  Data, not a
#: component: ``fastest_qualified`` (the default in follow and separate mode,
#: #472) qualifies all of them and activates the fastest that passes; the order
#: is only its last tie-break.  ``lowest_qualified`` activates the first that
#: passes ``qualify()``.  Being listed here claims nothing about an account;
#: only the qualification does.
RANKED_MODELS = {
    # Codex subscription.  Sources, checked 2026-09-27 (#679/#677):
    # https://developers.openai.com/codex/models and the installed codex-cli
    # 0.153.4 `codex debug models --bundled` (local, no network), which lists
    # gpt-5.6-luna and gpt-5.6-terra but not gpt-6-luna (`-m gpt-6-luna` warns
    # "Model metadata ... not found" on 0.153.4).  The list is filtered by the
    # CLI's model catalog (#1406) at activation; a catalog that lists
    # gpt-6-luna makes it first (after requalification).
    'codex': ('gpt-6-luna', 'gpt-5.6-luna', 'gpt-5.6-terra'),
    # Claude Code aliases.  Sources, checked 2026-09-27:
    # https://docs.anthropic.com/en/docs/claude-code/model-config and
    # `claude --help` 2.1.280 (`--model` accepts haiku/sonnet/opus or a full
    # name; there is no machine-readable model list).
    'claude-code': ('haiku', 'sonnet'),
    # OpenAI Responses API models: https://developers.openai.com/api/docs/models
    'openai': (DEFAULT_DECISION_MODEL, 'gpt-6.1-terra'),
    # Anthropic API.  Source, checked 2026-11-20: Anthropic's current model
    # table (Claude Haiku 5.5, $0.10/$0.50 per MTok up to 100K-token prompts,
    # the cheapest current model).  Haiku 4.5 stays as the fallback for a key
    # whose model list does not include Haiku 5.5 (#1047).  Sonnet 5.5
    # ($2/$10 per MTok) is the next tier, as Claude Code's list has sonnet
    # after haiku, so a key whose Haiku models fail the suite still gets a
    # qualified judgment model instead of none (#1067).
    'anthropic': ('claude-haiku-5-5', 'claude-haiku-4-5', 'claude-sonnet-5-5'),
    'openrouter': ('openai/gpt-6-luna', 'anthropic/claude-haiku-5-5', 'anthropic/claude-sonnet-5-5'),
    # Grok subscription CLI (#1404).  Source, checked 2026-11-30: `grok models` on Grok Build
    # 1.0.92 with a subscription login lists grok-4.7, grok-4.7-build-fast, grok-4.6, grok-4.5.
    'grok': ('grok-4.5', 'grok-4.7'),
    # xAI API (#1386).  Source, checked 2026-11-30: https://docs.x.ai/developers/models
    # (grok-4.3 $1.25/$2.50 per MTok, the lowest listed; grok-4.7 $2/$6).
    'xai': ('grok-4.3', 'grok-4.7'),
}
# OpenAI's model list has no capability fields. Use the documented levels.
# https://developers.openai.com/api/docs/models
# https://developers.openai.com/api/docs/guides/reasoning
_REASONING_LEVELS = ('low', 'medium', 'high', 'xhigh', 'max')
# Luna and Terra also accept `none` and `minimal`, but the shared adapter sends
# only low..max (``providers.validate_model``), so only those are offered.
OPENAI_EFFORTS = {
    'gpt-6-luna': _REASONING_LEVELS,
    'gpt-6.1-terra': _REASONING_LEVELS,
    'gpt-6.2-sol': _REASONING_LEVELS,
    'gpt-6.2-astra': _REASONING_LEVELS,
}
DOCUMENTED_API_EFFORTS = {'openai': OPENAI_EFFORTS}
#: The default reasoning effort for a judgment, sent only where the model
#: supports it (``supported_efforts``).
DEFAULT_EFFORT = 'low'
#: Claude Code ``--effort`` levels per alias (2.1.280 --help lists low, medium,
#: high, xhigh, max).  Claude Haiku 4.5 rejects the effort setting (Anthropic
#: model documentation), so no ``--effort`` is sent for ``haiku``.
CLAUDE_CODE_MODELS = {'haiku': (), 'sonnet': ('low', 'medium', 'high', 'xhigh', 'max'),
                      'opus': ('low', 'medium', 'high', 'xhigh', 'max')}
#: #710: models a route documents without a machine-readable list (the
#: aliases above, from smallest to largest), offered to the orchestrator's
#: worker catalogue in capability order, strongest first.
#: #1404: the Grok subscription models and the effort levels xAI documents for each
#: (https://docs.x.ai/docs/guides/reasoning, checked 2026-11-30), smallest first.
GROK_MODELS = {'grok-4.5': ('low', 'medium', 'high'), 'grok-4.6': ('low', 'medium', 'high', 'xhigh'),
               'grok-4.7': ('low', 'medium', 'high', 'xhigh')}
#: CLI routes whose models and effort levels come from the vendor's documentation, not a listing.
DOCUMENTED_CLI_MODELS = {'claude-code': CLAUDE_CODE_MODELS, 'grok': GROK_MODELS}
DOCUMENTED_MODELS = {route: tuple(reversed(models)) for route, models in DOCUMENTED_CLI_MODELS.items()}
#: The documented Claude Code alias of its most capable family; the CLI resolves it to the newest version.
CLAUDE_CODE_STRONGEST = 'opus'
#: Each documented route's most capable model.
DOCUMENTED_STRONGEST = {'claude-code': CLAUDE_CODE_STRONGEST, 'grok': 'grok-4.7'}
#: The CLI's own effort flag, sent only when its `--help` declares it.
CLI_EFFORT_FLAGS = {'claude-code': '--effort', 'grok': '--reasoning-effort'}
#: The reasoning level a strongest-model judgment asks for when the model declares it.
STRONGEST_EFFORT = 'high'


def strongest_qualified(route):
    """#1071: the most capable model that passed ``route``'s qualification, or None.

    The qualification compares its candidates cheapest first (``RANKED_MODELS``, then the owner's
    listed models), so the last qualified one is the most capable; None when only the route's own
    model qualified or nothing was compared.  Read from the stored record: no new call.
    """
    compared = ((route or {}).get('qualification') or {}).get('compared') or ()
    qualified = [row.get('model') for row in compared if isinstance(row, dict) and row.get('qualified') is True
                 and isinstance(row.get('model'), str) and row.get('model')]
    return qualified[-1] if qualified and qualified[-1] != (route or {}).get('requested_model') else None


def known_models(route_id, listed=None):
    """The models the worker catalogue lists for one route (#710): documented
    aliases in capability order, cheapest-first Judgment candidates and the owner's last
    explicit 모델 목록 새로고침 listing (``decision_model_lists``), in that
    order, without duplicates.  Data only: a listed model is not verified.
    """
    rows = ((listed or {}).get(route_id) or {}).get('models') if isinstance(listed, dict) else None
    ids = [row.get('id') for row in rows or () if isinstance(row, dict)]
    return [model for model in dict.fromkeys([*DOCUMENTED_MODELS.get(route_id, ()), *RANKED_MODELS.get(route_id, ()), *ids])
            if valid_model_id(model)]


#: Owner-visible label of a listed model: a listing is not a qualification.
LISTED_LABEL = msg('decision_routes.listed_unverified')
#: Official model-list endpoints for the API routes (explicit refresh only).
ANTHROPIC_CONFIG = {'provider': 'anthropic', 'endpoint': 'https://api.anthropic.com', 'model': 'claude-haiku-5-5'}
API_BASES = {api: {field: config[field] for field in ('provider', 'endpoint')}
             for api, config in (('openai', DEFAULT_DECISION_PROVIDER), ('anthropic', ANTHROPIC_CONFIG),
                                 ('openrouter', API_ROUTES['openrouter']), ('xai', API_ROUTES['xai']))}


def _anthropic_efforts(row):
    capabilities = row.get('capabilities')
    effort = capabilities.get('effort') if isinstance(capabilities, dict) else None
    if not isinstance(effort, dict) or effort.get('supported') is not True:
        return ()
    return tuple(level for level in _REASONING_LEVELS if isinstance(effort.get(level), dict)
                 and effort[level].get('supported') is True)


def _openrouter_efforts(row):
    reasoning = row.get('reasoning')
    if not isinstance(reasoning, dict) or 'supported_efforts' not in reasoning:
        return ()
    levels = reasoning['supported_efforts']
    if levels is None:
        return ('low', 'medium', 'high')
    return tuple(dict.fromkeys(level for level in levels if valid_api_effort(level))) if isinstance(levels, list) else ()


def _xai_efforts(row):
    capabilities = row.get('capabilities')
    levels = capabilities.get('reasoning_effort') if isinstance(capabilities, dict) else None
    return tuple(dict.fromkeys(level for level in levels if valid_api_effort(level))) if isinstance(levels, list) else ()


API_MODEL_LISTS = {
    'openai': {'url': API_BASES['openai']['endpoint'] + '/models', 'key_header': 'Authorization', 'key_prefix': 'Bearer ',
               'efforts': lambda row: OPENAI_EFFORTS.get(row['id'], ())},
    # https://platform.claude.com/docs/en/api/models/list
    'anthropic': {'url': API_BASES['anthropic']['endpoint'] + '/v1/models', 'key_header': 'x-api-key',
                  'headers': {'anthropic-version': '2023-06-01'}, 'efforts': _anthropic_efforts,
                  'page_limit': 1000, 'max_pages': 5, 'dated_aliases': True},
    # https://openrouter.ai/docs/api/api-reference/models/get-models
    'openrouter': {'url': API_BASES['openrouter']['endpoint'] + '/models', 'key_header': 'Authorization',
                   'key_prefix': 'Bearer ',
                   'efforts': _openrouter_efforts},
    # https://docs.x.ai/developers/rest-api-reference/inference/models (#1386, #1394): each
    # model declares its levels under `capabilities.reasoning_effort`.
    'xai': {'url': API_BASES['xai']['endpoint'] + '/models', 'key_header': 'Authorization', 'key_prefix': 'Bearer ',
            'efforts': _xai_efforts},
    # #609: TypeSafe's own listing for the Jev decision route.  Every listed
    # name is offered (no Still catalogue); `jev-latest` stays the default.
    ROUTE_JEV: {'url': JEV_MODELS_ENDPOINT},
}
MODEL_LIST_ROUTES = ('codex', 'claude-code', 'grok', *API_MODEL_LISTS)
#: Bounds for the secondary, technical metadata a Jev listing may carry.
JEV_LIST_TEXT_LIMIT = 200

#: Built-in Judgment candidates per Main AI route.  Direct API routes use the
#: Main AI's own saved provider key; the subscription CLIs use their own login.
#: Every entry runs ``fastest_qualified`` over its ranked list (#472; #679 ran
#: ``lowest_qualified``).
FOLLOW_CANDIDATES = {
    **{api: {'transport': ROUTE_DIRECT_API, 'config': {**base, 'model': RANKED_MODELS[api][0]},
             'model_policy': POLICY_FASTEST_QUALIFIED, 'candidates': list(RANKED_MODELS[api])}
       for api, base in API_BASES.items()},
    'claude-code': {'transport': ROUTE_SUBSCRIPTION_CLI, 'engine': 'claude-code', 'model_policy': POLICY_FASTEST_QUALIFIED,
                    'candidates': list(RANKED_MODELS['claude-code'])},
    'codex': {'transport': ROUTE_SUBSCRIPTION_CLI, 'engine': 'codex', 'model_policy': POLICY_FASTEST_QUALIFIED,
              'candidates': list(RANKED_MODELS['codex'])},
    'grok': {'transport': ROUTE_SUBSCRIPTION_CLI, 'engine': 'grok', 'model_policy': POLICY_FASTEST_QUALIFIED,
             'candidates': list(RANKED_MODELS['grok'])},
}

ENGINE_NAMES = {'codex': 'Codex', 'claude-code': 'Claude Code', 'grok': 'Grok'}
#: Where each subscription engine sends the judgment.  Owner-visible so a
#: route switch never hides a destination change.
CLI_DESTINATIONS = {'codex': msg('decision_routes.openai_codex_subscription_account'), 'claude-code': msg('decision_routes.anthropic_claude_code_subscription_account'),
                    'grok': msg('decision_routes.xai_grok_subscription_account')}

#: Flags a CLI's own help must declare before Still will run a judgment
#: through it: the isolation/no-tools flags are mandatory, the model flag
#: decides whether ``explicit`` / ``lowest_qualified`` can be offered.
REQUIRED_FLAGS = {
    # #679: no `--sandbox` - a judgment runs under the #616 strict permissions
    # profile, passed through `--config` (-c), with `--ignore-rules`.
    'codex': ('--json', '--ignore-user-config', '--ignore-rules', '--ephemeral', '--output-schema', '--disable',
              '--skip-git-repo-check', '--config'),
    'claude-code': ('--output-format', '--json-schema', '--tools', '--strict-mcp-config', '--no-session-persistence',
                    '--system-prompt', '--setting-sources', '--restricted'),
    # #1404: every flag ``decision_adapters.HEADLESS_JUDGMENT`` sends.
    'grok': ('--output-format', '--json-schema', '--tools', '--disable-web-search', '--no-memory', '--no-subagents',
             '--no-plan', '--max-turns', '--permission-mode', '--system-prompt-override'),
}
MODEL_FLAG = '--model'
#: Codex CLI versions whose CODEX_HOME instruction-file behaviour was re-checked
#: with the no-model harness (tests/test_strict_isolation.py::
#: CodexDecisionInstructionFiles) *and* whose limitation below is accepted for
#: a decision route (#624).  #679: 0.153.4 is listed under the owner's pilot
#: relaxation (#677 item 5).  The harness observed on exactly this version
#: which file reaches the prompt (`$CODEX_HOME/AGENTS.override.md`, else
#: `AGENTS.md`); the owner accepts it as owner-authored, untracked input to an
#: advisory judgment.  Activation checks only the *size* of those two files (a
#: stat, never their content) and shows a warning when one is non-empty.
#: Local runtime checks now decide admission for every installed identity (#346).
# #1561: 0.162.1 passed the same model-free sandbox and instruction-file probes.
# #344: 0.164.0 passed the same probes (2026-10-26).
# Historical manual observations only; local checks govern admission (#346).
CODEX_INSTRUCTION_FILES_QUALIFIED = frozenset({'0.153.4', '0.162.1', '0.164.0'})
#: The global instruction files Codex loads from CODEX_HOME (#624), in precedence order.
CODEX_INSTRUCTION_FILES = ('AGENTS.override.md', 'AGENTS.md')
#: Owner-visible limitation for the Codex route (#624, observed on 0.153.4).
CODEX_INSTRUCTION_FILES_LIMITATION = (msg('decision_routes.codex_instruction_files_limitation'))


#: Main AI routes the Judgment AI cannot follow, with the owner-visible reason.
#: #679: Codex is followable (strict-isolated judgments, 0.153.4 qualified).
FOLLOW_UNAVAILABLE = {
    'other': msg('decision_routes.follow_model_undefined'),
}
ROUTE_NAMES = {'codex': 'Codex', 'claude-code': 'Claude Code', 'grok': 'Grok', 'openai': 'OpenAI API', 'anthropic': 'Anthropic API',
               'openrouter': 'OpenRouter', 'xai': 'xAI API', 'other': msg('label.other_connection')}
API_CHECK_OPTIONS = {api: f'{ROUTE_DIRECT_API}:{api}' for api in API_BASES}
API_CHECK_OPTIONS['openai'] = ROUTE_DIRECT_API
API_DECISION_KEY_SLOTS = {'openai': 'decision_model_key'}


def _api_label(route):
    return ROUTE_NAMES.get(route.get('api') or route.get('main')
                           or {'openai': 'openai'}.get(route.get('provider')), 'API')


#: #1406: which command answered the Codex model catalog, recorded with the listing.
CODEX_REFRESHED_SOURCE = 'codex debug models'
CODEX_BUNDLED_SOURCE = 'codex debug models --bundled'
#: The plain command takes no ``--ignore-user-config``; Still's Codex turns do, so the
#: listing names the provider those turns use, whatever the owner's config.toml selects.
CODEX_CATALOG_ARGUMENTS = ('debug', 'models', '-c', 'model_provider="openai"')
#: A refresh can happen on a Work's path (once a day), so it waits less than a local check.
CODEX_REFRESH_SECONDS = 10
#: One refresh at a time: Works that meet an expired cache together read it once.
_CATALOG_LOCK = threading.Lock()


def supported_efforts(engine_id, model, capability=None):
    """Effort levels one model supports, from the CLI's own metadata (#679).

    Codex: the model's ``supported_reasoning_levels`` in the CLI's model
    catalog (#1406, recorded at the capability check).  Claude Code:
    the documented per-alias levels.  ``()`` when unknown, so nothing is sent.
    """
    if engine_id in DOCUMENTED_CLI_MODELS:
        return tuple(DOCUMENTED_CLI_MODELS[engine_id].get(model or '', ()))
    if engine_id == 'codex':
        for row in (capability or {}).get('bundled_models') or ():
            if row.get('id') == model:
                return tuple(level for level in row.get('efforts') or () if valid_effort(level))
    return ()


def parse_bundled_models(text):
    """``[{id, efforts, visible}]`` from ``codex debug models [--bundled]``; ValueError otherwise.

    Any unexpected shape (a non-list level set, a non-object row) is a clean
    ValueError, never a TypeError from deep inside the listing (review P3).
    """
    try:
        data = json.loads(text or '')
    except (TypeError, ValueError) as exc:
        raise ValueError('unreadable bundled model listing') from exc
    rows = data.get('models') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ValueError('unexpected bundled model listing')
    models = []
    for row in rows:
        slug = row.get('slug') if isinstance(row, dict) else None
        if not valid_model_id(slug):
            continue
        levels = row.get('supported_reasoning_levels')
        if not isinstance(levels, list):
            levels = []
        efforts = [level.get('effort') for level in levels if isinstance(level, dict)]
        priority = row.get('priority')
        models.append({'id': slug, 'efforts': [level for level in efforts if valid_effort(level)],
                       'visible': row.get('visibility') == 'list',
                       # #1439: what the CLI itself says the model is for, and its listing order.
                       'description': ' '.join(str(row.get('description') or '').split())[:160],
                       'priority': priority if type(priority) is int else None})
    # #1439: the CLI's own order (lower priority first); unordered rows keep their place after them.
    models.sort(key=lambda row: (row['priority'] is None, row['priority'] or 0))
    if not models:
        raise ValueError('empty bundled model listing')
    return models


def has_flag(help_text, flag):
    """Whole-flag match in help text (``--model`` is not ``--model-provider``)."""
    return re.search(rf'(?<![\w-]){re.escape(flag)}(?![\w-])', help_text or '') is not None

#: A synthetic judgment used to verify a route on explicit owner action.
#: It carries no owner content.
PROBE_CONTEXT = {'owner_message': '다시 해봐', 'previous_intent': 'research', 'previous_status': 'failed'}


def pick_fastest(rows):
    """Index of the candidate ``fastest_qualified`` uses among qualified ``rows`` (#472).

    ``rows`` are content-free candidate rows in ranked order, each with
    ``p50_seconds``, ``p95_seconds``, ``pass_rate`` and ``score``.  A row
    whose p95 is above ``P95_GUARD_FACTOR`` times the best p95 is used only
    when every row is.  Among the rest, the rows whose p50 is within
    ``LATENCY_TIE_RATIO`` of the fastest are the same speed; the higher pass
    rate, then score, then the ranked order decides.  A row without a
    measurement ranks last.
    """
    unmeasured = float('inf')
    p95 = [row.get('p95_seconds', unmeasured) for row in rows]
    best_p95 = min(p95)
    guarded = [index for index in range(len(rows)) if p95[index] <= P95_GUARD_FACTOR * best_p95] or list(range(len(rows)))
    p50 = {index: rows[index].get('p50_seconds', unmeasured) for index in guarded}
    fastest = min(p50.values())
    tied = [index for index in guarded if p50[index] <= fastest * LATENCY_TIE_RATIO]
    return min(tied, key=lambda index: (-rows[index].get('pass_rate', 0), -rows[index].get('score', 0), index))


def observed_of(tried, model):
    """The observed identity of the candidate that was chosen, not of the last one tried (#472)."""
    return next((row.get('observed_model') or 'not reported' for row in tried if row.get('model') == model), 'not reported')


class DecisionRouteError(ValueError):
    """An owner-facing refusal; the previous route stays active."""


class QualificationCancelled(Exception):
    """A background qualification job stopped at a checkpoint (#685)."""


def _spawn_thread(target):
    threading.Thread(target=target, name='agentos-judgment-qualification', daemon=True).start()


#: #685: background Judgment AI qualification jobs, one row per follow route.
QUALIFICATION_JOBS = 'decision_qualification_jobs'
JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING = 'queued', 'running', 'cancelling'
JOB_PASSED, JOB_FAILED, JOB_CANCELLED = 'passed', 'failed', 'cancelled'
JOB_OPEN = (JOB_QUEUED, JOB_RUNNING, JOB_CANCELLING)
#: A job interrupted by a restart is queued again at most this many times;
#: after that it fails with ``interrupted`` instead of looping.
MAX_REQUEUES = 1
JOB_HISTORY = 5
#: Owner-visible reason of a job that ended without passing (Settings translates it).
JOB_FAILURE_TEXT = {
    'interrupted': msg('decision_routes.interrupted'), 'cancelled': msg('state.cancelled'), 'superseded': msg('decision_routes.superseded'),
    'no-qualified-candidate': msg('decision_routes.no_qualified_model'), 'not-configured': msg('decision_routes.setup_required'), 'auth': msg('decision_routes.auth_failed'),
    'cli-not-found': msg('decision_routes.cli_missing'), 'strict-profile-unqualified': msg('decision_routes.strict_isolation_failed'), 'timeout': msg('decision_routes.timeout'),
    'usage-limit': msg('decision_routes.usage_limit'), 'follow-unsupported': msg('decision_routes.follow_unsupported'), 'probe-failed': msg('decision_routes.check_failed'),
    # #211: the engine's cloud provider profile refused the call before launch.
    'cloud-budget': msg('decision_routes.cloud_daily_limit'), 'cloud-not-configured': msg('decision_routes.cloud_setup_required'),
}


class DecisionRoutes:
    """The decision route read model, resolver and explicit owner actions.

    ``service`` supplies the store, the model adapter, the isolated CLI
    execution adapter, the #417 default resolver (``decision_route``), the
    CLI login check (#571) and the decision audit sink.  ``jev_transport``
    is the HTTP transport for Jev (tests inject a fixture).
    """

    def __init__(self, service, *, jev_transport=None, models_transport=None, clock=time.time, spawn=None,
                 timer=time.monotonic):
        self.service, self.clock = service, clock
        #: #472: times each qualification run (latency, not a timestamp).
        self.timer = timer
        # #685: how a claimed qualification job runs off the work loop thread
        # (tests pass a synchronous runner).
        self.spawn = spawn or _spawn_thread
        #: The running job's checkpoint (progress + cancellation), or None.
        self._checkpoint = None
        self._candidate_position = {}  # #1067: which candidate of how many a running check is on
        #: Whether the running job may still commit (checked under service.lock), or None.
        self._job_live = None
        #: True while a background job (not an explicit activation) holds
        #: ``_activating``; written under ``service.lock``.
        self._job_holds_lock = False
        self.jev_transport = jev_transport
        # The bounded HTTP transport for the explicit API model-list refresh.
        self.models_transport = models_transport or request_json
        self.store = service.store
        self._activating = threading.Lock()
        self.codex_judgment_server = CodexJudgmentServer(
            service.execution_adapter, self.store.root, enabled=lambda: self.store.config(APP_SERVER_SETTING) is True)
        self.codex_instruction_qualified = CODEX_INSTRUCTION_FILES_QUALIFIED

    # -- configuration rows -------------------------------------------------
    def active(self):
        row = self.store.config('decision_route', None)
        return dict(row) if isinstance(row, dict) and row.get('transport') in TRANSPORTS else None

    def _checks(self):
        rows = self.store.config('decision_route_checks', {})
        return dict(rows) if isinstance(rows, dict) else {}

    def _record_check(self, option, record):
        with self.service.lock:
            rows = self._checks()
            rows[option] = {**record, 'checked_at': self.clock()}
            self.store.put('decision_route_checks', rows)
        return rows[option]

    def _capabilities(self):
        rows = self.store.config('decision_cli_capabilities', {})
        return dict(rows) if isinstance(rows, dict) else {}

    # -- engines ------------------------------------------------------------
    def _direct_engine(self, audit, route=None, *, resolve=None):
        return ModelDecisionEngine(self.service.adapter, resolve or (lambda: self._direct_resolve(route)), audit=audit,
                                   strongest_model=strongest_qualified(route))

    def _direct_resolve(self, route):
        """Resolve an API choice with its live key, or use the legacy #417 binding."""
        route = route or {}
        if 'api' in route:
            api = route['api']
            if api not in API_BASES:
                return None
            key = self._api_key(api)
            return (self._api_config(API_BASES[api], route.get('requested_model'), route.get('effort')), key) if key else None
        resolved = self.service.decision_route()
        if not resolved:
            return None
        config, key = resolved
        model = route.get('requested_model')
        if model and route.get('provider') == config.get('provider') and valid_model_id(model):
            config = {**config, 'model': model}
        return config, key

    def _jev_engine(self, model, audit):
        kwargs = {'transport': self.jev_transport} if self.jev_transport else {}
        return JevDecisionEngine(lambda: self.store.secret('decision_jev_key') or '', model=model,
                                 audit=audit, **kwargs)

    def _cli_engine(self, engine_id, model, policy, audit, guard=None, codex_disabled_features=None, effort=None,
                    expected_cloud=None, app_server=None, app_server_route=None):
        return SubscriptionCliDecisionEngine(self.service.execution_adapter, engine_id, model=model,
                                             model_policy=policy, audit=audit, guard=guard,
                                             codex_disabled_features=codex_disabled_features, effort=effort,
                                             expected_cloud=expected_cloud, app_server=app_server,
                                             app_server_route=app_server_route,
                                             strongest=lambda: self.strongest_choice(engine_id))

    def strongest_choice(self, engine_id):
        """``(model, effort)`` of the engine's strongest model now, or None (#420).

        Never a pinned name: Codex - the first model its catalog lists
        (``bundled_models``, #1406, sorted by the CLI's own priority, so a newer top model arrives
        with the account's catalog); Claude Code - its documented top alias, which the CLI
        resolves to the newest version.  Only when the installed CLI accepts a model flag.  The effort
        is ``STRONGEST_EFFORT`` when that model declares it, else the model's own default.
        """
        if (self._capabilities().get(engine_id) or {}).get('model_override') is not True:
            return None
        if engine_id in DOCUMENTED_STRONGEST:
            top = DOCUMENTED_STRONGEST[engine_id]
            levels = DOCUMENTED_CLI_MODELS[engine_id].get(top) or ()
            return top, (STRONGEST_EFFORT if STRONGEST_EFFORT in levels else None)
        if engine_id != 'codex':
            return None
        models = self.bundled_models('codex')
        if not models:
            return None
        top = models[0]
        return top, (STRONGEST_EFFORT if STRONGEST_EFFORT in (self.bundled_efforts('codex').get(top) or ()) else None)

    def engine(self):
        """The engine for the next judgment, including a qualified follow fallback."""
        audit = self.service.record_decision
        fallback = self._fallback_route()
        route = fallback or self.active()
        if self._follow_failed() and not fallback:
            check = self._checks().get(f'{MODE_FOLLOW}:{self.service.main_ai.current()}') or {}
            failure = check.get('failure') or check.get('reason') or 'unknown'
            return UnavailableDecisionEngine(f'follow-check-failed:{failure}')
        if fallback:
            notice = self._fallback_text(fallback)
            audit = lambda record: self.service.record_decision({**record, **(
                {'route_fallback': notice} if record.get('outcome') == OUTCOME_DECIDED else {})})
        if route is not None and route.get('mode') == MODE_FOLLOW:
            if not fallback and route.get('main') != self.service.main_ai.current():
                # Resolved for a previous Main AI: no stale destination.
                return UnavailableDecisionEngine('follow-route-stale')
            if route['transport'] == ROUTE_DIRECT_API:
                return ModelDecisionEngine(self.service.adapter, lambda: self._follow_resolve(route), audit=audit,
                                           strongest_model=strongest_qualified(route))
        if route is None or route['transport'] == ROUTE_DIRECT_API:
            return self._direct_engine(audit, route)
        if route['transport'] == ROUTE_OFF:
            return UnavailableDecisionEngine('judgment-off')
        if route['transport'] == ROUTE_JEV:
            return self._jev_engine(route.get('requested_model') or JEV_DEFAULT_MODEL, audit)
        return self._qualified_cli_engine(route, audit, judgment=True)

    def _fallback_route(self, engines=None):
        """Newest usable qualification after a failed follow check (#988).

        Resolve only: keep the owner's follow choice and its background job
        revision intact. Availability reuses the normal credential/isolation
        checks; a listed model or a successful connection probe is insufficient.
        """
        route, main, checks = self.active(), self.service.main_ai.current(), self._checks()
        if not self._follow_failed():
            return None
        if engines is None:
            engines = [{**item, 'login': (item.get('login') or {}).get('state', 'unchecked'),
                        'isolated_deployment': bool(self.service.isolated_engine_adapter)}
                       for item in self.service.subscription_engine_status()['engines']]
        def qualified_at(item):
            check = item[1]
            qualification = (check.get('route') or {}).get('qualification') or {}
            return qualification.get('at') or check.get('checked_at') or 0

        for option, check in sorted(checks.items(), key=qualified_at, reverse=True):
            if check.get('state') != 'active':
                continue
            candidate = check.get('route')
            if not candidate and route:
                # Pre-#988 checks did not retain a route snapshot. Reuse the
                # still-persisted route, including its strict isolation binding.
                route_option = (f"{ROUTE_SUBSCRIPTION_CLI}:{route.get('engine')}"
                                if route['transport'] == ROUTE_SUBSCRIPTION_CLI
                                else API_CHECK_OPTIONS.get(route.get('api'), route['transport']))
                if option in (route_option, f"{MODE_FOLLOW}:{route.get('main')}"):
                    candidate = route
            if not candidate:
                candidate = self._legacy_checked_cli(option, check)
            if not candidate or (candidate.get('qualification') or {}).get('suite_version') != SUITE_VERSION:
                continue
            if candidate.get('mode') == MODE_FOLLOW and candidate.get('main') == main:
                continue
            transport = candidate.get('transport')
            if transport == ROUTE_SUBSCRIPTION_CLI:
                available = self._cli_active(candidate, engines)['available']
            elif transport == ROUTE_DIRECT_API:
                resolved = (self._follow_resolve(candidate) if candidate.get('mode') == MODE_FOLLOW
                            else self._direct_resolve(candidate))
                available = bool(resolved and resolved[0].get('provider') == candidate.get('provider'))
            else:
                available = False
            if available:
                return dict(candidate)
        return None

    def _follow_failed(self):
        # #1498: any failed check of the new Main AI (no qualified model, a strict-profile timeout, a probe
        # error) leaves the follow choice without a route; the newest still-qualified route answers meanwhile,
        # as the failure notice tells the owner, instead of every judgment becoming unavailable.
        check = self._checks().get(f'{MODE_FOLLOW}:{self.service.main_ai.current()}') or {}
        return self.mode() == MODE_FOLLOW and check.get('state') == 'failed'

    def _legacy_checked_cli(self, option, check):
        """Read old CLI checks with their recorded capability evidence, without probing."""
        if not option.startswith(f'{ROUTE_SUBSCRIPTION_CLI}:'):
            return None
        engine = option.split(':', 1)[1]
        capability = self._capabilities().get(engine) or {}
        model = check.get('requested_model')
        qualified = next((row for row in check.get('candidates') or ()
                          if row.get('model') == model and row.get('qualified')), None)
        if (not qualified or not capability.get('isolation_flags')
                or (capability.get('checked_at') or 0) > (check.get('checked_at') or 0)):
            return None
        return {'transport': ROUTE_SUBSCRIPTION_CLI, 'engine': engine,
                'model_policy': check.get('model_policy'), 'requested_model': model, 'effort': check.get('effort'),
                'fingerprint': capability.get('fingerprint'),
                'qualification': {'suite_version': check.get('suite_version'), 'model': model,
                                  'score': qualified.get('score'), 'at': check.get('checked_at')}}

    def _fallback_params(self, route):
        label = (_api_label(route) if route['transport'] == ROUTE_DIRECT_API
                 else ENGINE_NAMES.get(route.get('engine')) or route.get('provider') or route['transport'])
        return {'main': ROUTE_NAMES.get(self.service.main_ai.current(), self.service.main_ai.current()),
                'label': label, 'model': route.get('requested_model') or '-'}

    def _fallback_text(self, route):
        return msg('decision_routes.qualified_fallback_used', **self._fallback_params(route))

    def _qualified_cli_engine(self, route, audit, *, judgment=False):
        """Reuse the recorded isolation qualification, including its dispatch guard."""
        engine_id, policy = route.get('engine'), route.get('model_policy')
        if engine_id not in CLI_BINARIES or policy not in MODEL_POLICIES:
            return UnavailableDecisionEngine('route-invalid')
        model = None if policy == POLICY_ENGINE_DEFAULT else route.get('requested_model')

        def guard():
            # The isolation-flag check, the Codex tool-surface plan and any
            # verified model describe the CLI binary they were checked
            # against; a changed binary needs a new check, for every policy.
            if self.service.isolated_engine_adapter:
                return 'isolated-deployment'
            if self._cli_requalify(route):
                self._queue_cli_update(route)
                return 'requalification-needed'
            if engine_id == 'codex' and not self._codex_strict_recorded(route):
                self._queue_cli_update(route)
                return 'strict-profile-unqualified'
            if engine_id == 'codex' and not self._codex_instructions_qualified(route):
                self._queue_cli_update(route)
                return 'instruction-files-unqualified'
            if engine_id == 'codex' and self._codex_strict_stale(route):
                self._queue_cli_update(route)
                return 'requalification-needed'
            return ''

        effort = route.get('effort') if valid_effort(route.get('effort')) else None
        app_server = None
        if judgment and engine_id == 'codex':
            if self.store.config(APP_SERVER_SETTING) is True:
                app_server = self.codex_judgment_server
            else:
                self.codex_judgment_server.retire()
        return self._cli_engine(engine_id, model, policy, audit, guard,
                                route.get('codex_disabled_features') if engine_id == 'codex' else None, effort,
                                expected_cloud=route.get('cloud_profile') or 'subscription',
                                app_server=app_server,
                                app_server_route=(route.get('activated_at'), policy, model, effort))

    def main_answer_engine(self):
        """A tool-less snapshot of the Main AI; never qualify or fall back here.

        CLI isolation evidence currently lives only on an activated decision
        route. Without matching evidence the side lane remains unavailable.
        Its answer model is always the Main AI model, not the judgment model.
        """
        with self.service.lock:
            main = self.service.main_ai.current()
            if main in CLI_BINARIES:
                route = self.active() or {}
                if route.get('transport') != ROUTE_SUBSCRIPTION_CLI or route.get('engine') != main:
                    return None
                model = self.service.main_ai.subscription_model(main)
                engine = self._qualified_cli_engine({**route, 'requested_model': model or None,
                    'model_policy': POLICY_EXPLICIT if model else POLICY_ENGINE_DEFAULT, 'effort': None}, None)
                if not isinstance(engine, SubscriptionCliDecisionEngine) or engine.guard():
                    return None
                return engine
            if main not in API_ROUTES and main != 'other':
                # #1404: any other Main AI (a subscription engine without a tool-less judgment
                # path) has no side lane; the retained API configuration below is not its route.
                return None
            config = dict(self.store.config('model', {}) or {})
            key = self.store.secret('model_key')
            if not config or not self.service.model_ready(config):
                return None
            return self._direct_engine(None, resolve=lambda: (config, key))

    def _main_key(self, main_id):
        """The Main AI's own probed Work key (``model_key``), only while ``main_id`` is it.

        Not the provider slot: a newly saved, not yet probed key in the slot
        must not reach judgments before 확인하고 사용 (#643 review P2-1), and
        the Work and the Judgment AI always use the same account.
        """
        # One consistent snapshot: a Main AI switch writes `model` and
        # `model_key` under the same lock, so a key never pairs with another
        # provider's endpoint mid-switch (#643 review).
        with self.service.lock:
            if self.service.main_ai.current() != main_id or api_route_of(self.store.config('model', {})) != main_id:
                return ''
            return self.store.secret('model_key') or ''

    def _follow_resolve(self, route):
        """``(config, key)`` of a follow row: the Main AI's probed key, read live.

        A removed key makes the route unavailable; nothing falls back.
        """
        key = self._main_key(route.get('main', ''))
        base = {'provider': route.get('provider'), 'endpoint': route.get('endpoint')}
        config = self._api_config(base, route.get('requested_model'), route.get('effort'))
        return (config, key) if key else None

    def _follow_pins(self):
        pins = self.store.config('decision_follow_pins', {})
        return dict(pins) if isinstance(pins, dict) else {}

    def mode(self, route=None):
        route = self.active() if route is None else route
        if route is None or route.get('mode') == MODE_FOLLOW:
            return MODE_FOLLOW
        return ROUTE_OFF if route['transport'] == ROUTE_OFF else 'explicit'

    def follow_preview(self, main_id, *, pins=None):
        """What following ``main_id`` would resolve to.  No call, no subprocess."""
        candidate = FOLLOW_CANDIDATES.get(main_id)
        pin = (self._follow_pins() if pins is None else pins).get(main_id)
        preview = {'main': main_id, 'pinned': bool(pin)}
        if not candidate:
            return {**preview, 'available': False,
                    'reason': FOLLOW_UNAVAILABLE.get(main_id, FOLLOW_UNAVAILABLE['other'])}
        policy = POLICY_EXPLICIT if pin else candidate['model_policy']
        if candidate['transport'] == ROUTE_DIRECT_API:
            candidates = [pin['model']] if pin else list(candidate['candidates'])
            return {**preview, 'available': True, 'transport': ROUTE_DIRECT_API,
                    'model': candidates[0], 'candidates': candidates, 'model_policy': policy,
                    'destination': urlsplit(candidate['config']['endpoint']).hostname}
        if self.service.isolated_engine_adapter:
            return {**preview, 'available': False,
                    'reason': msg('decision_routes.isolated_judgment_unavailable')}
        candidates = [pin['model']] if pin else self._ranked(candidate['engine'])
        return {**preview, 'available': True, 'transport': ROUTE_SUBSCRIPTION_CLI,
                'model': candidates[0] if candidates else '', 'candidates': candidates,
                'model_policy': policy, 'destination': self._cli_destination(candidate['engine'])}

    def _ranked(self, engine_id, capability=None):
        """The ranked candidates for one CLI, filtered by what its model catalog lists.

        Codex: only models the recorded catalog (#1406) marks visible (no
        listing recorded yet: the whole ranked list, and the qualification
        decides).  No subprocess here.
        """
        ranked = list(RANKED_MODELS.get(engine_id, ()))
        if engine_id != 'codex':
            return ranked
        capability = self._capabilities().get('codex') if capability is None else capability
        bundled = (capability or {}).get('bundled_models')
        if not bundled:
            return ranked
        listed = {row.get('id') for row in bundled if row.get('visible')}
        return [model for model in ranked if model in listed]

    def follow_main_switched(self, main_id):
        """Called after a successful Main AI switch.  Never raises, never waits (#685).

        An explicit or ``off`` Judgment AI is left exactly as it was.  A
        following Judgment AI gets a queued qualification job for the new
        Main AI; the service work loop runs it (``run_due_qualification``).
        The ``decision_route`` row is not touched here: it changes only when
        that qualification passes. A no-qualified-candidate failure can use
        another active qualified route without changing this choice (#988).
        """
        if self.mode() != MODE_FOLLOW:
            return {'state': 'unchanged', 'mode': self.mode()}
        try:
            job = self.queue_qualification(main_id)
        except Exception:  # never report a committed Main AI switch as failed
            return {'state': 'attention', 'failure': 'probe-failed',
                    'message': msg('decision_routes.check_start_failed')}
        return {'state': 'queued', 'job': job}

    # -- background qualification jobs (#685) --------------------------------
    # Adopted, not a new scheduler: the job is a config row like the other
    # decision rows, and the existing service work loop claims it each tick.
    # It runs off that thread only so owner Work is not blocked for minutes.
    def _jobs(self):
        rows = self.store.config(QUALIFICATION_JOBS, {})
        if not isinstance(rows, dict):
            return {}
        return {key: dict(row) for key, row in rows.items() if isinstance(row, dict)}

    def _put_jobs(self, rows):
        # Open jobs are always kept; finished ones only the newest few.
        rev = self._route_rev()
        # A failed automatic attempt is also the no-retry marker for the active
        # identity. History trimming must not make that identity retry itself.
        finished = sorted((key for key, row in rows.items() if row.get('state') not in JOB_OPEN
                           and not (row.get('target_identity') is not None and row.get('route_rev') == rev)),
                          key=lambda key: rows[key].get('finished_at') or 0, reverse=True)
        for key in finished[JOB_HISTORY:]:
            rows.pop(key, None)
        self.store.put(QUALIFICATION_JOBS, rows)

    def _update_job(self, option, job_id, expect=None, **fields):
        """Update one job row while it is still ``job_id`` (in state ``expect``); the updated row, or None."""
        with self.service.lock:
            rows = self._jobs()
            row = rows.get(option)
            if not row or row.get('id') != job_id or (expect is not None and row.get('state') != expect):
                return None
            row.update(fields)
            rows[option] = row
            self._put_jobs(rows)
            return dict(row)

    def _route_rev(self):
        """The current ``decision_route`` row's revision (its ``activated_at``), or None."""
        row = self.active()
        return row.get('activated_at') if row else None

    def queue_qualification(self, main_id, explicit=False):
        """At most one open job per follow route; an older Main AI's open job is superseded.

        ``route_rev`` records the Judgment AI row the job was queued against:
        any other owner choice made before the job runs (or commits)
        supersedes it (#760).  ``explicit`` marks an owner 기본 AI 따라가기
        request, which may be queued while the Judgment AI is off or chosen.
        """
        option = f'{MODE_FOLLOW}:{main_id}'
        now = self.clock()
        with self.service.lock:
            rev = self._route_rev()
            rows = self._jobs()
            for key, row in rows.items():
                if key == option or row.get('state') not in JOB_OPEN:
                    continue
                if row['state'] == JOB_QUEUED:
                    row.update(state=JOB_CANCELLED, failure='superseded', finished_at=now)
                else:
                    row.update(state=JOB_CANCELLING, failure='superseded')
            current = rows.get(option)
            if current and current.get('state') == JOB_QUEUED:
                # Not started yet: it reads the Main AI's key and CLI when it runs.
                current.update(route_rev=rev, explicit=bool(current.get('explicit') or explicit))
                rows[option] = current
                self._put_jobs(rows)
                return dict(current)
            # A running or stopping job of this route is replaced (review P1):
            # it may have captured the previous key or login of this same
            # route.  Its next checkpoint - including the one right before the
            # commit - sees another id and stops without writing.
            job = {'id': f'{option}@{uuid.uuid4().hex}', 'option': option, 'main': main_id, 'state': JOB_QUEUED,
                   'queued_at': now, 'requeued': 0, 'route_rev': rev, 'explicit': bool(explicit)}
            rows[option] = job
            self._put_jobs(rows)
            return dict(job)

    def _cli_update_identity(self, route):
        engine = route['engine']
        execution = self.service.execution_adapter
        binary = execution.finder(CLI_BINARIES[engine])
        # Include the native identity (including inode/device) behind a launcher.
        identify = getattr(execution, '_strict_binary_identity', None)
        return {'fingerprint': cli_fingerprint(binary), 'cloud_profile': self._cloud_identity(engine),
                'binary_identity': json.loads(json.dumps(identify(engine, binary))) if callable(identify) else None}

    def _queue_cli_update(self, route):
        """One automatic attempt per route revision and installed identity, durable across restarts.

        Reuse the existing jobs, checkpoint/commit guard, progress and failure
        status. A failed identity stays failed until it changes or the owner
        explicitly requests another qualification. No notification on success.
        """
        with self.service.lock:
            active = self.active()
            if (not active or active.get('activated_at') != route.get('activated_at')
                    or active.get('engine') != route.get('engine')
                    or active.get('engine') not in CLI_BINARIES or self.service.isolated_engine_adapter
                    or (active.get('mode') == MODE_FOLLOW and active.get('main') != self.service.main_ai.current())):
                return
            # The Main AI side lane overrides model/policy/effort for its
            # answer engine. Only the persisted Judgment choice may be queued.
            route = active
            identity = self._cli_update_identity(route)
            option = f"update:{route['engine']}"
            rows = self._jobs()
            # A queued follow choice will qualify the new binary itself.
            follow = rows.get(f'{MODE_FOLLOW}:{self.service.main_ai.current()}') or {}
            if follow.get('state') in (JOB_QUEUED, JOB_RUNNING) and self._job_current(follow):
                return
            current = rows.get(option) or {}
            if current.get('route_rev') == route.get('activated_at') and current.get('target_identity') == identity:
                return
            now = self.clock()
            rows[option] = {'id': f'{option}@{uuid.uuid4().hex}', 'option': option, 'main': self.service.main_ai.current(),
                            'state': JOB_QUEUED, 'queued_at': now, 'requeued': 0,
                            'route_rev': route.get('activated_at'), 'route': route, 'target_identity': identity}
            self._put_jobs(rows)

    def run_due_qualification(self):
        """One work-loop tick (#685): claim the oldest queued job and run it off-thread.

        Only a config read when nothing is queued: no model call, no
        subprocess.  One qualification (or explicit activation) runs at a
        time; while one does, a queued job waits for a later tick.
        """
        route = self.active()
        if route and route.get('transport') == ROUTE_SUBSCRIPTION_CLI and self._cli_requalify(route):
            self._queue_cli_update(route)
        with self.service.lock:
            queued = sorted((row for row in self._jobs().values() if row.get('state') == JOB_QUEUED),
                            key=lambda row: row.get('queued_at') or 0)
        if not queued or not self._activating.acquire(blocking=False):
            return False
        with self.service.lock:
            self._job_holds_lock = True
        try:
            # Only a job still queued is claimed: a cancel between the read
            # above and this update wins (review P2).
            claimed = self._update_job(queued[0]['option'], queued[0]['id'], expect=JOB_QUEUED, state=JOB_RUNNING,
                                       started_at=self.clock(), step=None)
            if not claimed:
                self._release_job_lock()
                return False
            self.spawn(lambda: self._run_job(claimed))
        except BaseException:
            self._release_job_lock()
            raise
        return True

    def _job_current(self, row):
        """Whether a job still matches the owner's latest decision (#760).

        Its Main AI is current and the Judgment AI row is the one it was
        queued against (a job stored before #760 has no revision: it still
        needs the follow mode).
        """
        if row.get('target_identity') is not None:
            route = self.active()
            return bool(route and self._route_rev() == row.get('route_rev')
                        and self._cli_update_identity(route) == row['target_identity']
                        and (route.get('mode') != MODE_FOLLOW
                             or route.get('main') == self.service.main_ai.current()))
        if self.service.main_ai.current() != row.get('main'):
            return False
        if 'route_rev' in row:
            return self._route_rev() == row.get('route_rev')
        return self.mode() == MODE_FOLLOW

    def _release_job_lock(self):
        with self.service.lock:
            self._job_holds_lock = False
        self._release_quietly()

    def _release_quietly(self):
        try:
            self._activating.release()
        except RuntimeError:  # already released by the job itself
            pass

    def _job_checkpoint(self, job, model, case_id, index):
        """Record progress; stop when the owner cancelled or a newer switch replaced the job."""
        # #1067: which candidate of how many, so a later candidate's cases never read as the chosen model's.
        row = self._update_job(job['option'], job['id'],
                               step={'model': model, 'case': case_id, 'index': index + 1, 'cases': len(CASE_IDS),
                                     **self._candidate_position})
        if row is None or row.get('state') == JOB_CANCELLING or not self._job_current(row):
            raise QualificationCancelled()

    def _run_job(self, job):
        """Run one claimed job.  It holds ``_activating``, which is released here."""
        option, main_id = job['option'], job['main']

        def finish(state, **fields):
            self._update_job(option, job['id'], state=state, finished_at=self.clock(), **fields)

        try:
            if not self._job_current(job):
                # The owner chose another Judgment AI, or switched again, meanwhile.
                return finish(JOB_CANCELLED, failure='superseded')
            self._checkpoint = lambda model, case_id, index: self._job_checkpoint(job, model, case_id, index)

            def live():
                row = self._jobs().get(option) or {}
                return row.get('id') == job['id'] and row.get('state') == JOB_RUNNING and self._job_current(row)
            self._job_live = live
            try:
                # keep_previous: the decision_route row changes only on a pass.
                if job.get('target_identity') is not None:
                    route = job['route']
                    body = {'engine': route['engine'], 'model_policy': route.get('model_policy'),
                            'model': route.get('requested_model'), 'effort': route.get('effort')}
                    if route.get('mode') == MODE_FOLLOW and route.get('main') in FOLLOW_CANDIDATES:
                        pin = self._follow_pins().get(route['main'])
                        body = self._follow_cli_body(FOLLOW_CANDIDATES[route['main']], pin)
                    elif body['model_policy'] in CANDIDATE_POLICIES and 'declared_candidates' in route:
                        body['candidates'] = route['declared_candidates']
                    extra = {key: route[key] for key in ('mode', 'main') if key in route}
                    self._activate_cli(body, extra=extra)
                else:
                    self._follow(main_id, keep_previous=True)
            except QualificationCancelled:
                row = self._jobs().get(option) or {}
                return finish(JOB_CANCELLED, failure=row.get('failure') or 'cancelled')
            except DecisionRouteError as exc:
                failure = ((self._checks().get(f"{ROUTE_SUBSCRIPTION_CLI}:{job['route']['engine']}") or {}).get('failure')
                           if job.get('target_identity') is not None else self._latest_failure(main_id)) or 'probe-failed'
                self._record_check(option, {'state': 'failed', 'failure': failure})
                message = str(exc)[:300]
                if job.get('target_identity') is not None:
                    message = message.removesuffix(msg('decision_routes.failure_unchanged', message=''))
                    message = msg('decision_routes.previous_route_unavailable', message=message)
                return finish(JOB_FAILED, failure=failure, message=message,
                              result={'state': 'attention', 'failure': failure, 'message': message})
            except Exception as exc:  # noqa: BLE001 - reported as a failure, never a pass
                self._record_check(option, {'state': 'failed', 'failure': 'probe-failed'})
                message = (msg('decision_routes.check_error', error_type=type(exc).__name__))
                if job.get('target_identity') is not None:
                    message = (msg('decision_routes.auto_check_error', error_type=type(exc).__name__))
                return finish(JOB_FAILED, failure='probe-failed', message=message,
                              result={'state': 'attention', 'failure': 'probe-failed', 'message': message})
            return finish(JOB_PASSED, result={'state': 'active'})
        finally:
            self._checkpoint = self._job_live = None
            self._release_job_lock()

    def _latest_failure(self, main_id):
        """The failure code the qualification just recorded (follow or CLI check row)."""
        checks = self._checks()
        options = [f'{MODE_FOLLOW}:{main_id}']
        engine = (FOLLOW_CANDIDATES.get(main_id) or {}).get('engine')
        if engine:
            options.append(f'{ROUTE_SUBSCRIPTION_CLI}:{engine}')
        rows = [checks[key] for key in options
                if isinstance(checks.get(key), dict) and checks[key].get('state') == 'failed']
        rows.sort(key=lambda row: row.get('checked_at') or 0, reverse=True)
        return (rows[0].get('failure') if rows else '') or 'probe-failed'

    def cancel_qualification(self, main_id=None):
        """Owner cancellation: a queued job stops now, a running one at its next checkpoint."""
        main_id = main_id or self.service.main_ai.current()
        option = f'{MODE_FOLLOW}:{main_id}'
        with self.service.lock:
            rows = self._jobs()
            update = f"update:{(self.active() or {}).get('engine')}"
            if (rows.get(update) or {}).get('state') in JOB_OPEN:
                option = update
            row = rows.get(option)
            if not row or row.get('state') not in JOB_OPEN:
                raise DecisionRouteError(msg('decision_routes.no_check_to_cancel'))
            if row['state'] == JOB_QUEUED:
                row.update(state=JOB_CANCELLED, failure='cancelled', finished_at=self.clock())
            else:
                row.update(state=JOB_CANCELLING, failure='cancelled')
            rows[option] = row
            self._put_jobs(rows)
        return self.status()

    def recover_qualification(self):
        """Restart recovery (#685): a job that was running is requeued once, else ``failed: interrupted``.

        A job is requeued only while its Main AI is current and the Judgment
        AI still follows it; a job that was being cancelled ends cancelled.
        Returns ``[(option, new_state)]``.
        """
        now = self.clock()
        changed = []
        with self.service.lock:
            rows = self._jobs()
            for option, row in rows.items():
                if row.get('state') not in (JOB_RUNNING, JOB_CANCELLING):
                    continue
                requeue = (row['state'] == JOB_RUNNING and (row.get('requeued') or 0) < MAX_REQUEUES
                           and self._job_current(row))
                if requeue:
                    row.update(state=JOB_QUEUED, requeued=(row.get('requeued') or 0) + 1, recovered_at=now, step=None)
                elif row['state'] == JOB_CANCELLING:
                    row.update(state=JOB_CANCELLED, finished_at=now, recovered_at=now)
                else:
                    row.update(state=JOB_FAILED, failure='interrupted', finished_at=now, recovered_at=now,
                               message=msg('decision_routes.check_interrupted'))
                changed.append((option, row['state']))
            if changed:
                self._put_jobs(rows)
        return changed

    def qualifying(self):
        """Whether the current Main AI's Judgment AI check is queued or running (#1227).  Read-only."""
        row = self.qualification()
        return bool(row and row.get('state') in JOB_OPEN)

    def qualification(self, main_id=None):
        """The current Main AI's follow job, content free, or None.  Read-only."""
        if main_id is None:
            active = self.active() or {}
            update = self._jobs().get(f"update:{active.get('engine')}")
            if update and update.get('route_rev') == active.get('activated_at'):
                return dict(update)
        main_id = self.service.main_ai.current() if main_id is None else main_id
        row = self._jobs().get(f'{MODE_FOLLOW}:{main_id}') if main_id else None
        return dict(row) if row else None

    def _follow(self, main_id, keep_previous):
        option = f'{MODE_FOLLOW}:{main_id}'

        def failed(failure, message, **extra):
            if keep_previous:
                self._fail(option, failure, message, **extra)
            self._record_check(option, {'state': 'failed', 'failure': failure, **extra})
            with self.service.lock:
                self.store.put('decision_route', {'mode': MODE_FOLLOW, 'main': main_id, 'transport': ROUTE_OFF,
                                                  'failure': failure, 'activated_at': self.clock()})
            self.codex_judgment_server.retire()
            return {'state': 'attention', 'failure': failure, 'message': message}

        candidate = FOLLOW_CANDIDATES.get(main_id)
        if not candidate:
            return failed('follow-unsupported', FOLLOW_UNAVAILABLE.get(main_id, FOLLOW_UNAVAILABLE['other']))
        follow = {'mode': MODE_FOLLOW, 'main': main_id}
        pin = self._follow_pins().get(main_id)
        if candidate['transport'] == ROUTE_DIRECT_API:
            key = self._main_key(main_id)
            if not key:
                return failed('not-configured', msg('decision_routes.main_key_missing'))
            base = API_BASES[main_id]
            policy = POLICY_EXPLICIT if pin else candidate['model_policy']
            candidates = [pin['model']] if pin else candidate['candidates']
            configs = {name: self._api_config(base, name, pin['effort'] if pin else self._auto_api_effort(main_id, name))
                       for name in candidates}
            model, result, tried = self._first_qualified(
                candidates,
                lambda name, audit: ModelDecisionEngine(self.service.adapter,
                                                        lambda: (configs[name], key), audit=audit), policy)
            if not model:
                return failed('no-qualified-candidate',
                              msg('decision_routes.follow_candidates_failed', candidates=", ".join(candidates), suite_version=SUITE_VERSION), candidates=tried, suite_version=SUITE_VERSION)
            effort = configs[model].get('effort')
            self._commit(option, {**follow, 'transport': ROUTE_DIRECT_API, **base,
                                  'requested_model': model, 'key_source': 'main', 'effort': effort,
                                  'model_policy': policy,
                                  'qualification': self._qualification_record(model, result, tried=tried)},
                         {'model_policy': policy, 'requested_model': model, 'candidates': tried,
                          'suite_version': result['suite_version'], 'observed_model': observed_of(tried, model)})
            return {'state': 'active'}
        try:
            # No candidates: the ranked list, filtered by the capability check
            # that activation itself runs (#679).
            self._activate_cli(self._follow_cli_body(candidate, pin), extra=follow)
        except DecisionRouteError as exc:
            if keep_previous:
                raise
            self._record_check(option, {'state': 'failed', 'failure': 'probe-failed'})
            with self.service.lock:
                self.store.put('decision_route', {**follow, 'transport': ROUTE_OFF, 'failure': 'probe-failed',
                                                  'activated_at': self.clock()})
            self.codex_judgment_server.retire()
            return {'state': 'attention', 'failure': 'probe-failed', 'message': str(exc)}
        self._record_check(option, {'state': 'active', 'route': self.active()})
        return {'state': 'active'}

    @staticmethod
    def _follow_cli_body(candidate, pin):
        return {'engine': candidate['engine'], 'model_policy': POLICY_EXPLICIT if pin else candidate['model_policy'],
                **(pin or {})}

    def _codex_instructions_qualified(self, route):
        checks = (route.get('strict_profile') or {}).get('checks') or ()
        return all(f'instruction-files-{index}' in checks for index in range(3))

    @staticmethod
    def _codex_strict_recorded(route):
        strict = route.get('strict_profile')
        return (isinstance(strict, dict) and strict.get('platform') == sys.platform
                and isinstance(strict.get('binding'), dict))

    def _codex_strict_stale(self, route):
        """Why a stored strict qualification no longer describes this judgment, or [].

        Exactly the checks the strict Work route runs before each turn
        (``BoundedExecutionAdapter.execute``, #616 review N2): the binding
        (platform, resolved launcher and native binary with their
        fingerprints, home, engine runtime root, owner store, CODEX_HOME), the
        launcher and native sha256 digests, and the version the CLI reports
        for ``--version`` in the Still environment (one local, model-free
        subprocess on a binary-identity memo miss), which must be equal to the locally
        qualified observation (not a version allowlist).
        """
        from .bounded_execution import CLI_PROFILES, STRICT_PROFILE
        execution = self.service.execution_adapter
        strict = route.get('strict_profile') or {}
        declared = CLI_PROFILES[STRICT_PROFILE]['runtimes']['codex']
        binary = execution.finder(CLI_BINARIES['codex'])
        check = getattr(execution, 'strict_binding_mismatch', None)
        if not binary or not callable(check):
            return ['binding']
        stale = list(check('codex', strict, self.store.root, binary))
        if stale:
            return stale
        def read_version():
            execution.runtime_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(dir=execution.runtime_root, prefix='decision-version-') as folder:
                try:
                    return execution.runtime_version('codex', binary, Path(folder))
                except Exception:  # noqa: BLE001 - any failure is "not the qualified version"
                    return None

        stale, version = execution.strict_observation(
            'codex', binary, strict, None, self.codex_instruction_qualified,
            check_version=sys.platform in declared['tested_platforms'], read_version=read_version)
        if stale:
            return stale
        if sys.platform not in declared['tested_platforms']:
            return ['platform']
        if version is None or version != strict.get('version'):
            return ['version']
        return []

    def _first_qualified(self, candidates, make_engine, policy=None):
        """Run ``qualify()`` on candidates; ``(model, result, tried)``.

        ``lowest_qualified`` and ``explicit`` stop at the first candidate in
        order that passes.  ``fastest_qualified`` (#472) runs every
        candidate, repeating a case that answered but failed
        (``FASTEST_TRIALS``), and returns the one ``pick_fastest`` chooses.
        ``tried`` is content free.  ``(None, None, tried)`` when none passed;
        no other model is tried.
        """
        fastest = policy == POLICY_FASTEST_QUALIFIED
        tried, passed = [], []
        # #685: a background job records progress and can stop between cases.
        job_checkpoint = self._checkpoint
        for position, model in enumerate(candidates, 1):
            seen = []  # content-free records of the qualification calls, for observed identity only
            engine = make_engine(model, seen.append)
            starts = {}  # case id -> index of its first call in ``seen``

            self._candidate_position = {'candidate': position, 'candidates': len(candidates)}

            def checkpoint(case_id, index, model=model, seen=seen, starts=starts):
                starts[case_id] = len(seen)
                if job_checkpoint is not None:
                    job_checkpoint(model, case_id, index)
            def call_failed(engine=engine, seen=seen):
                # Every adapter audits its calls; a direct API engine has no ``last_failure``.
                last = seen[-1] if seen else {}
                return bool(getattr(engine, 'last_failure', '') or last.get('failure')
                            or (last and last.get('outcome') != OUTCOME_DECIDED))
            result = qualify(engine, checkpoint=checkpoint, trials=FASTEST_TRIALS if fastest else 1, timer=self.timer,
                             call_failed=call_failed)
            observed = sorted({row.get('observed_model') for row in seen
                               if row.get('observed_model') and row.get('observed_model') != 'not reported'})
            failures = [row.get('failure') for row in seen if row.get('failure')]
            row = {'model': model, 'qualified': result['qualified'], 'score': result['score'],
                   'ran': result['ran'], 'failure': getattr(engine, 'last_failure', '') or
                   (failures[-1] if failures else ''),
                   'observed_model': ', '.join(observed) or 'not reported', 'pass_rate': result['pass_rate'],
                   **({'p50_seconds': result['latency']['p50'], 'p95_seconds': result['latency']['p95']}
                      if result['latency'] else {})}
            retried = [{'case': case['case'], 'trials': case['trials'], 'passes': case['passes']}
                       for case in result['results'] if 'trials' in case]
            if retried:
                row['retried'] = retried
            failed = next((case for case in result['results'] if not case['passed']), None)
            if failed:
                # #470: name the failed case and what the engine answered there.  The
                # answer is a declared candidate, bool or number and the cases are
                # synthetic, so the record stays content free.
                calls = seen[starts.get(failed['case'], len(seen)):]
                row.update(failure=row['failure'] or 'case-failed', failed_case=failed['case'],
                           failed_outcome=failed['outcome'],
                           failed_answer=calls[-1].get('answer') if calls else None,
                           failed_confidence=calls[-1].get('confidence') if calls else None)
            tried.append(row)
            if result['qualified']:
                passed.append((model, result, row))
                if not fastest:
                    break
        if not passed:
            return None, None, tried
        model, result, row = passed[pick_fastest([row for _m, _r, row in passed])] if fastest else passed[0]
        if fastest:
            row['selected'] = True
        if job_checkpoint is not None:
            # A cancellation that arrived during the last case wins over the commit.
            job_checkpoint(model, 'commit', len(CASE_IDS) - 1)
        return model, result, tried

    def _qualification_record(self, model, result, capability=None, tried=None):
        record = {'suite_version': result['suite_version'], 'model': model, 'score': result['score'],
                  'at': self.clock()}
        if capability:
            record.update(cli_version=capability['version'], fingerprint=capability['fingerprint'])
        if result.get('latency'):
            # #472: why this model - its measured speed, pass rate and what it was compared with.
            record.update(p50_seconds=result['latency']['p50'], p95_seconds=result['latency']['p95'],
                          pass_rate=result['pass_rate'])
        if tried and len(tried) > 1:
            record['compared'] = [{key: row[key] for key in ('model', 'qualified', 'p50_seconds', 'p95_seconds',
                                                             'failed_case') if key in row} for row in tried]
        return record

    def _cli_requalify(self, route):
        # Same check as the runtime guard (a local stat, no subprocess), for
        # every policy: the checked isolation/tool surface belongs to the
        # binary it was checked against.
        return (route.get('engine') in CLI_BINARIES
                and ((route.get('fingerprint') or '') != cli_fingerprint(
                    self.service.execution_adapter.finder(CLI_BINARIES[route['engine']]))
                     or (route.get('cloud_profile') or 'subscription') != self._cloud_identity(route['engine'])
                     or ('binary_identity' in route and route['binary_identity'] !=
                         self._cli_update_identity(route)['binary_identity'])))

    def _cli_destination(self, engine_id):
        """#211: where a CLI judgment is sent: the engine's cloud profile when one is selected, else its subscription account."""
        clouds = getattr(self.service, 'cloud_engines', None)
        cloud = clouds.destination(engine_id) if clouds is not None and engine_id in CLI_DESTINATIONS else None
        return cloud or CLI_DESTINATIONS.get(engine_id, '')

    def _cloud_identity(self, engine_id):
        """#211: the engine's cloud provider profile a qualification is bound to (``subscription`` when none)."""
        clouds = getattr(self.service, 'cloud_engines', None)
        return clouds.identity(engine_id) if clouds is not None else 'subscription'

    def _cli_active(self, route, engines, stale=False):
        engine = next((e for e in engines if e['id'] == route.get('engine')), None)
        requalify = self._cli_requalify(route)
        codex = route.get('engine') == 'codex'
        unqualified = codex and not self._codex_instructions_qualified(route)
        strict_missing = codex and not self._codex_strict_recorded(route)
        if codex and not strict_missing and not requalify:
            # Local stats only (no subprocess, no hashing): the binding the
            # judgment-time guard also checks.
            check = getattr(self.service.execution_adapter, 'strict_binding_mismatch', None)
            requalify = bool(callable(check) and check('codex', route.get('strict_profile'), self.store.root))
        strict = route.get('strict_profile')
        shown = ({key: strict.get(key) for key in ('version', 'platform', 'checked_at', 'checks')}
                 if isinstance(strict, dict) else strict)
        return dict(destination=self._cli_destination(route.get('engine')), strict_profile=shown,
                    requalification_needed=requalify, instruction_files_unqualified=unqualified,
                    strict_profile_unqualified=strict_missing,
                    available=bool(engine and engine['installed'] and engine['login'] != 'signed-out'
                                   and not engine['isolated_deployment'] and not requalify and not unqualified
                                   and not strict_missing and not stale))

    # -- read model (no subprocess, no model call) ---------------------------
    def status(self):
        route = self.active()
        resolved = self.service.decision_route()
        # Retained launch bindings are internal qualification evidence.
        checks = {key: ({k: v for k, v in row.items() if k != 'route'} if isinstance(row, dict) else row)
                  for key, row in self._checks().items()}
        capabilities = self._capabilities()
        direct_config = resolved[0] if resolved else None
        model_lists = self._model_lists()
        apis = []
        for api, base in API_BASES.items():
            key, source = self._api_credentials(api)
            efforts = self._api_efforts(api, model_lists)
            ranked = list(RANKED_MODELS[api])
            apis.append({'id': api, 'name': ROUTE_NAMES[api], 'configured': bool(key), 'key_source': source,
                         **({'has_decision_key': source == 'decision'} if api in API_DECISION_KEY_SLOTS else {}),
                         'ranked_models': ranked, 'destination': urlsplit(base['endpoint']).hostname,
                         'model_efforts': {model: list(efforts.get(model, ()))
                                           for model in dict.fromkeys([*ranked, *efforts])},
                         'check': checks.get(API_CHECK_OPTIONS[api])})
        openai = next(item for item in apis if item['id'] == DEFAULT_DECISION_PROVIDER['provider'])
        explicit_direct = route and route.get('transport') == ROUTE_DIRECT_API and route.get('mode') != MODE_FOLLOW
        direct_resolved = self._direct_resolve(route) if explicit_direct else resolved
        legacy_config = direct_config or DEFAULT_DECISION_PROVIDER
        direct_base = legacy_config
        direct_model = legacy_config['model']
        if explicit_direct:
            if route.get('api') == openai['id']:
                direct_base = API_BASES[openai['id']]
                direct_model = route['requested_model']
            elif 'api' not in route:
                if direct_resolved:
                    direct_model = direct_resolved[0]['model']
                elif valid_model_id(route.get('requested_model')):
                    direct_model = route['requested_model']
        direct = {'transport': ROUTE_DIRECT_API, 'configured': openai['configured'],
                  'provider': direct_base['provider'], 'model': direct_model,
                  'destination': urlsplit(direct_base['endpoint']).hostname,
                  'key_source': openai['key_source'], 'has_decision_key': openai['has_decision_key'],
                  'ranked_models': openai['ranked_models'], 'check': openai['check']}
        jev_config = self.store.config('decision_jev', {})
        jev = {'transport': ROUTE_JEV, 'configured': bool(self.store.secret('decision_jev_key')),
               'model': (jev_config.get('model') if isinstance(jev_config, dict) else None) or JEV_DEFAULT_MODEL,
               'destination': JEV_DESTINATION, 'check': checks.get(ROUTE_JEV)}
        engines = []
        for item in self.service.subscription_engine_status()['engines']:
            engine_id = item['id']
            if engine_id not in CLI_BINARIES:
                continue
            capability = capabilities.get(engine_id) or {}
            ranked = self._ranked(engine_id, capability)
            engines.append({'id': engine_id, 'name': ENGINE_NAMES[engine_id], 'installed': bool(item.get('installed')),
                            'login': (item.get('login') or {}).get('state', 'unchecked'),
                            'isolated_deployment': bool(self.service.isolated_engine_adapter),
                            'capabilities': capability or None,
                            'model_selection': ('supported' if capability.get('model_override') is True
                                                else 'unsupported' if capability.get('model_override') is False
                                                else 'unchecked'),
                            # A refused tool surface is shown with its reason.
                            'tool_surface': capability.get('tool_surface'),
                            'tool_surface_detail': capability.get('tool_surface_detail') or '',
                            'destination': self._cli_destination(engine_id),
                            'instruction_files': CODEX_INSTRUCTION_FILES_LIMITATION if engine_id == 'codex' else '',
                            # #679: cheapest-first defaults and the efforts each supports.
                            'ranked_models': ranked,
                            'model_efforts': {model: list(supported_efforts(engine_id, model, capability))
                                              for model in ranked},
                            'check': checks.get(f'{ROUTE_SUBSCRIPTION_CLI}:{engine_id}')})
        main = self.service.main_ai.current()
        pins = self._follow_pins()
        follow = self.follow_preview(main, pins=pins) if main else {'main': '', 'available': False, 'pinned': False,
                                                                   'reason': msg('decision_routes.main_missing')}
        if route is not None and route.get('mode') == MODE_FOLLOW:
            stale = route.get('main') != main
            active = {**{k: v for k, v in route.items() if k not in ('fingerprint', 'binary_identity', 'declared_candidates')}, 'source': 'follow', 'stale': stale}
            if route['transport'] == ROUTE_DIRECT_API:
                active.update(destination=urlsplit(route.get('endpoint') or '').hostname,
                              available=bool(self._follow_resolve(route)) and not stale)
            elif route['transport'] == ROUTE_SUBSCRIPTION_CLI:
                active.update(self._cli_active(route, engines, stale))
            else:
                active.update(available=False)
        elif route is None:
            active = ({'transport': ROUTE_DIRECT_API, 'source': 'default', 'provider': direct['provider'],
                       'requested_model': direct['model'], 'destination': direct['destination'], 'available': True}
                      if resolved else {'transport': 'none', 'source': 'default'})
        else:
            active = {**{k: v for k, v in route.items() if k not in ('fingerprint', 'binary_identity', 'declared_candidates')}, 'source': 'owner'}
            if route['transport'] == ROUTE_DIRECT_API:
                if 'api' in route:
                    base = API_BASES.get(route['api'], {})
                    active.update(destination=urlsplit(base.get('endpoint', '')).hostname,
                                  available=bool(direct_resolved))
                else:
                    active.update(provider=direct['provider'], requested_model=direct['model'],
                                  destination=direct['destination'], available=bool(direct_resolved))
            elif route['transport'] == ROUTE_JEV:
                active.update(destination=JEV_DESTINATION, available=jev['configured'])
            elif route['transport'] == ROUTE_SUBSCRIPTION_CLI:
                active.update(self._cli_active(route, engines))
        follow_check = checks.get(f'{MODE_FOLLOW}:{main}') if main else None
        fallback = self._fallback_route(engines)
        if fallback:
            active = {**{k: v for k, v in fallback.items()
                         if k not in ('fingerprint', 'binary_identity', 'declared_candidates')},
                      'source': 'fallback', 'available': True, 'stale': False}
            if fallback['transport'] == ROUTE_SUBSCRIPTION_CLI:
                active.update(self._cli_active(fallback, engines))
            else:
                if fallback.get('mode') == MODE_FOLLOW:
                    endpoint = fallback.get('endpoint') or ''
                elif fallback.get('api') in API_BASES:
                    endpoint = API_BASES[fallback['api']]['endpoint']
                else:
                    endpoint = legacy_config['endpoint']
                active['destination'] = urlsplit(endpoint).hostname
        elif self._follow_failed():
            active = {'transport': 'none', 'source': 'follow', 'available': False}
        # #685: the background qualification for the current Main AI, if any.
        # #760: an explicit 기본 AI 따라가기 job is shown while the row it was
        # queued against is still current, even when the mode is off/explicit.
        qualification = self.qualification()
        if qualification and self.mode(route) != MODE_FOLLOW and not (
                (qualification.get('explicit') or qualification.get('target_identity') is not None)
                and qualification.get('route_rev') == (route or {}).get('activated_at')):
            qualification = None
        return {'active': active, 'direct_api': direct, 'apis': apis, 'jev': jev, 'subscription_cli': engines,
                'suite_version': SUITE_VERSION, 'mode': self.mode(route), 'main': main, 'follow': follow,
                'codex_app_server_enabled': self.store.config(APP_SERVER_SETTING) is True,
                'follow_pin': pins.get(main),
                'follow_candidates': {route_id: self.follow_preview(route_id, pins=pins) for route_id in CHOOSER_ORDER},
                'follow_check': follow_check, 'qualification': ({k: v for k, v in qualification.items()
                    if k not in ('target_identity', 'route')} if qualification else None),
                'effective': self.effective(active, route, main, follow, follow_check, qualification),
                'model_lists': model_lists}

    def effective(self, active, route, main, follow, follow_check=None, qualification=None):
        """What answers the next judgment, in words the owner can check (#679).

        ``state`` is ``active`` (a route is in use), ``fallback`` (the #417
        default OpenAI API answers although the Judgment AI is meant to follow
        the Main AI - said out loud, never silent), ``attention`` (nothing
        answers until the owner acts), ``checking`` (a background
        qualification runs, #685) or ``off``.  ``template``/``params``
        (and ``reason_template``/``reason_params``) let Settings translate
        the sentence; ``text`` is the Korean rendering.  Read-only; no call.
        """
        main_name = ROUTE_NAMES.get(main, main or '-')
        model = active.get('requested_model') or ''

        def said(state, template, reason=('', {}), **params):
            reason_template, reason_params = reason
            reason_text = reason_template.format(**reason_params) if reason_template else ''
            return {'state': state, 'transport': active.get('transport') or 'none', 'model': model,
                    'destination': active.get('destination') or '', 'template': template, 'params': params,
                    'reason_template': reason_template, 'reason_params': reason_params, 'reason': reason_text,
                    'text': template.format(**params, reason=reason_text)}

        verified = msg('decision_routes.verified') if active.get('qualification') else msg('decision_routes.checked')
        # #685: a background qualification for the current Main AI.  Until it
        # passes, whatever answered before still answers (or nothing does).
        # #760: this includes an explicit 기본 AI 따라가기 while the Judgment
        # AI is off or explicitly chosen.
        job = qualification or {}
        if active.get('source') == 'fallback':
            return said('checking' if job.get('state') in JOB_OPEN else 'fallback',
                        msg('decision_routes.qualified_fallback'), **self._fallback_params(active))
        if job.get('state') in JOB_OPEN:
            step = job.get('step') or {}
            # #1067: a multi-candidate step goes out as its template and values too,
            # so the page translates the template before filling it in.
            progress_template = (msg('decision_routes.check_progress_candidate')
                                 if job['state'] == JOB_RUNNING and step.get('model') and (step.get('candidates') or 1) > 1
                                 else '')
            progress_params = {key: step.get(key) for key in ('candidate', 'candidates', 'model', 'index', 'cases')}
            progress = (msg('decision_routes.cancelling') if job['state'] == JOB_CANCELLING
                        else progress_template.format(**progress_params) if progress_template
                        else f'{step.get("model")} {step.get("index")}/{step.get("cases")}'
                        if job['state'] == JOB_RUNNING and step.get('model') else msg('state.queued'))
            template = msg('decision_routes.checking_keep_route' if active.get('available') else 'decision_routes.checking_skip')
            result = said('checking', template, progress=progress)
            if progress_template:
                result.update(progress_template=progress_template, progress_params=progress_params)
            return result
        job_reason = None
        if job.get('state') in (JOB_FAILED, JOB_CANCELLED) and not (
                active.get('source') == 'follow' and active.get('available') and route.get('main') == main):
            job_reason = (msg('decision_routes.follow_check_incomplete'),
                          {'main': main_name, 'detail': (job.get('message') if job.get('target_identity') is not None else None)
                           or JOB_FAILURE_TEXT.get(job.get('failure'), msg('decision_routes.check_failed'))})

        def noted(result):
            # #760: an off / explicitly chosen Judgment AI keeps its sentence;
            # an explicit 기본 AI 따라가기 that did not pass is added as a note.
            if job_reason:
                template, params = job_reason
                result.update(note_template=template, note_params=params, note=template.format(**params))
            return result

        if route is not None and route.get('transport') == ROUTE_OFF and route.get('mode') != MODE_FOLLOW:
            return noted(said('off', msg('decision_routes.off')))
        if active.get('source') == 'default':
            if job_reason:
                reason = job_reason
            elif follow.get('available') and follow.get('transport') == ROUTE_SUBSCRIPTION_CLI:
                reason = (msg('decision_routes.subscription_follow_unchecked'),
                          {'main': main_name})
            elif follow.get('available'):
                reason = (msg('decision_routes.follow_unchecked'), {'main': main_name})
            else:
                reason = (follow.get('reason') or msg('decision_routes.cannot_follow'), {})
            if active.get('transport') != ROUTE_DIRECT_API:
                return said('attention', msg('decision_routes.unavailable_skip'), reason)
            template = (msg('decision_routes.subscription_fallback') if main in CLI_BINARIES
                        else msg('decision_routes.unchecked_fallback'))
            return said('fallback', template, reason, model=model)
        if active.get('source') == 'follow':
            if active.get('available'):
                return said('active', msg('decision_routes.following'),
                            main=main_name, model=model or '-', verified=verified)
            if job_reason:
                reason = job_reason
            elif active.get('stale'):
                reason = (msg('decision_routes.main_changed'), {'main': main_name})
            elif active.get('transport') == ROUTE_OFF:
                reason = (msg('decision_routes.follow_check_failed'), {'main': main_name})
            elif active.get('requalification_needed'):
                reason = (msg('decision_routes.cli_changed'), {})
            else:
                reason = (msg('decision_routes.judgment_unavailable'), {})
            return said('attention', msg('decision_routes.attention'), reason)
        # Explicitly chosen (따로 지정).
        transport = active.get('transport')
        label = ({ROUTE_DIRECT_API: _api_label(active), ROUTE_JEV: 'Jev (TypeSafe)',
                  ROUTE_SUBSCRIPTION_CLI: ENGINE_NAMES.get(active.get('engine'), active.get('engine') or '-')}
                 .get(transport, transport or '-'))
        if active.get('available') is False:
            reason = ((msg('decision_routes.cli_changed') if active.get('requalification_needed')
                       else msg('decision_routes.strict_verification_required') if active.get('strict_profile_unqualified')
                       else msg('decision_routes.connection_check_required')), {})
            return noted(said('attention', msg('decision_routes.separate_attention'),
                              reason, label=label))
        return noted(said('active', msg('decision_routes.separate_active'), label=label,
                          model=model or msg('label.default_model'), verified=verified))

    def _model_lists(self):
        rows = self.store.config('decision_model_lists', {})
        return dict(rows) if isinstance(rows, dict) else {}

    # -- explicit owner actions ---------------------------------------------
    def save_credential(self, body):
        """Store (or remove) a decision-route credential.  Never activates."""
        if not isinstance(body, dict):
            raise DecisionRouteError(msg('decision_routes.check_connection_details'))
        transport, key = body.get('transport'), body.get('key')
        if transport == ROUTE_JEV and key is None and 'model' in body:
            # #609: choose a (discovered) Jev model without re-entering the
            # key.  Stored only; the active route keeps its own model until
            # the owner presses 사용 again.
            model = body.get('model') or JEV_DEFAULT_MODEL
            if not valid_model_id(model):
                raise DecisionRouteError(msg('decision_routes.invalid_jev_model'))
            with self.service.lock:
                self.store.put('decision_jev', {'model': model})
            return self.status()
        if not isinstance(key, str) or len(key) > 4096 or any(ch.isspace() for ch in key.strip()):
            raise DecisionRouteError(msg('decision_routes.paste_api_key'))
        key = key.strip()
        if transport == ROUTE_JEV:
            model = body.get('model') or JEV_DEFAULT_MODEL
            if not valid_model_id(model):
                raise DecisionRouteError(msg('decision_routes.invalid_jev_model'))
            with self.service.lock:
                self.store.secret('decision_jev_key', key)
                self.store.put('decision_jev', {'model': model})
        elif transport == ROUTE_DIRECT_API:
            # Only the key (#580 review F1).  `decision_model` - which the
            # #417 resolver treats as a configured provider - is written only
            # by a successful activation, so saving a key never starts egress.
            with self.service.lock:
                self.store.secret('decision_model_key', key)
        else:
            raise DecisionRouteError(msg('decision_routes.route_cannot_save_key'))
        return self.status()

    def check_cli_capabilities(self, engine_id):
        """Read what the installed CLI's own help declares.  Local only: no
        login, no model request, no owner configuration read."""
        if engine_id not in CLI_BINARIES:
            raise DecisionRouteError(msg('quickstart_service.select_subscription_engine'))
        execution = self.service.execution_adapter
        binary = execution.finder(CLI_BINARIES[engine_id])
        if not binary:
            raise DecisionRouteError(msg('decision_routes.cli_not_found', name=ENGINE_NAMES[engine_id]))
        help_argv = [binary, 'exec', '--help'] if engine_id == 'codex' else [binary, '--help']
        record = self._with_local_run(engine_id, binary,
                                      lambda run: self._capability_record(engine_id, binary, help_argv, run))
        with self.service.lock:
            rows = self._capabilities()
            rows[engine_id] = record
            self.store.put('decision_cli_capabilities', rows)
        return record

    def _with_local_run(self, engine_id, binary, action):
        """Call ``action(run)`` with a local, model-free CLI runner.

        An empty per-call HOME / CODEX_HOME: listings show the CLI's own
        defaults, which is what `--ignore-user-config` runs with, and nothing
        the CLI caches lands in the owner's profile.
        """
        execution = self.service.execution_adapter
        name = ENGINE_NAMES[engine_id]
        execution.runtime_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=execution.runtime_root, prefix='capability-') as folder:
            env = {'HOME': folder, 'CODEX_HOME': folder, 'PATH': f'{Path(binary).parent}:/usr/bin:/bin',
                   'LANG': 'C.UTF-8'}

            def run(argv):
                try:
                    done = bounded_run(execution.runner, argv, cwd=folder, env=env, timeout=20)
                except (subprocess.TimeoutExpired, OSError) as exc:
                    raise DecisionRouteError(msg('decision_routes.cli_check_failed', name=name, error_type=type(exc).__name__)) from None
                return done.returncode, (done.stdout or ''), (getattr(done, 'stderr', '') or '')

            return action(run)

    def _capability_record(self, engine_id, binary, help_argv, run):
        _code, help_out, help_err = run(help_argv)
        _code, version_out, _err = run([binary, '--version'])
        help_text = help_out + '\n' + help_err
        missing = [flag for flag in REQUIRED_FLAGS[engine_id] if not has_flag(help_text, flag)]
        record = {'version': ' '.join(version_out.split())[:80], 'isolation_flags': not missing,
                  'missing_flags': missing, 'model_override': has_flag(help_text, MODEL_FLAG),
                  # Claude Code's own `--effort` flag (Codex uses its `-c` config key).
                  'effort_flag': has_flag(help_text, CLI_EFFORT_FLAGS[engine_id]) if engine_id in CLI_EFFORT_FLAGS else None,
                  'fingerprint': cli_fingerprint(binary), 'checked_at': self.clock(), 'source': 'cli --help'}
        if engine_id == 'codex' and not missing:
            record.update(self._codex_tool_surface(run, binary))
        if engine_id == 'codex':
            record['bundled_models'], record['models_source'] = self._codex_catalog(binary)
        return record

    #: #735: the Codex catalog's listed models, keyed by the installed binary's fingerprint.
    BUNDLED_CACHE = 'codex_bundled_models'
    #: #1406: how long one catalog read is reused before the account's is asked again.
    CATALOG_SECONDS = 24 * 60 * 60

    def try_cli_model(self, engine_id, model):
        """Whether the installed CLI can run ``model`` now (#1417): ``answered``, ``refused`` or ``unverified``.

        One synthetic, tool-less judgment on that model; it carries no owner content.  ``refused``
        is only the CLI's own unsupported-model signal (``bounded_execution.unsupported_model``);
        a sign-out, usage limit, timeout or unchecked CLI proves nothing about the model.
        """
        execution = self.service.execution_adapter
        if not all(hasattr(execution, name) for name in ('finder', 'runner', 'runtime_root')):
            return 'unverified'
        try:
            disabled = None
            if engine_id == 'codex':
                capability = self.check_cli_capabilities(engine_id)
                if capability.get('tool_surface') == 'allowlisted-features-only':
                    disabled = capability.get('codex_disabled_features')
            engine = self._cli_engine(engine_id, model, POLICY_EXPLICIT, None, codex_disabled_features=disabled)
            answered, _decision = self._probe(engine)
        except (DecisionRouteError, ExecutionError, OSError, ValueError):
            return 'unverified'
        return 'refused' if engine.refused_model else 'answered' if answered else 'unverified'

    def bundled_models(self, engine_id):
        """The model ids the CLI's catalog lists, or None when unknown (#735).

        Codex only: ``_codex_catalog`` (#1406: the account's refreshed
        catalog, else the one compiled into the binary), visible models only,
        cached per binary fingerprint for ``CATALOG_SECONDS``, so requests do
        not each refresh it.  Other engines have no machine-readable listing
        (None).
        """
        if engine_id != 'codex' or self.service.isolated_engine_adapter:
            return None
        binary = self.service.execution_adapter.finder(CLI_BINARIES['codex'])
        fingerprint = cli_fingerprint(binary)
        if not fingerprint:
            return None
        cached = self._bundled_cache(fingerprint)
        if cached is None:
            with _CATALOG_LOCK:
                cached = self._bundled_cache(fingerprint)
                if cached is None:
                    rows, _source = self._codex_catalog(binary)
                    return None if rows is None else [row['id'] for row in rows if row.get('visible')]
        # A listing that failed for this binary is not retried per Work (#735 review).
        return list(cached['models']) if isinstance(cached.get('models'), list) else None

    def _codex_catalog(self, binary):
        """Read the Codex model catalog now: ``(rows or None, source)``, and cache it (#1406).

        The CLI's own ``codex debug models`` refreshes the catalog from the
        owner's account.  When it fails, times out, lists nothing visible, or a
        cloud profile is selected (#211: the account's list is not that
        provider's), the bundled catalog (``--bundled``, no network) is used.
        """
        cloud = self._codex_on_cloud()
        rows, source = None if cloud else self._codex_refreshed_models(binary), CODEX_REFRESHED_SOURCE
        if rows is None:
            source = CODEX_BUNDLED_SOURCE
            try:
                rows = self._with_local_run('codex', binary, lambda run: self._codex_bundled_models(run, binary))
            except DecisionRouteError:
                rows = None
        fingerprint = cli_fingerprint(binary)
        if fingerprint:
            listed = None if rows is None else [row for row in rows if row.get('visible')]
            with self.service.lock:
                self.store.put(self.BUNDLED_CACHE, {
                    'fingerprint': fingerprint, 'source': source, 'cloud': cloud, 'checked_at': self.clock(),
                    'failed': listed is None, 'models': None if listed is None else [row['id'] for row in listed],
                    # #1434: the effort levels each listed model declares, for the worker plan.
                    'efforts': None if listed is None else {row['id']: list(row.get('efforts') or ()) for row in listed},
                    # #1439: what the CLI says each listed model is for.
                    'notes': None if listed is None else {row['id']: row.get('description') or '' for row in listed}})
        return rows, source

    def _codex_on_cloud(self):
        cloud = getattr(self.service.execution_adapter, 'cloud', None)
        return cloud is not None and cloud.provider('codex') != SUBSCRIPTION

    def _codex_refreshed_models(self, binary):
        """The account's catalog as the CLI refreshes it, or None (#1406).

        ``codex debug models`` under the same environment a Codex turn runs
        with: the CLI reads its own login in its official profile and keeps
        its own ``models_cache.json`` there.  Still reads no credential.
        """
        execution = self.service.execution_adapter
        execution.runtime_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.TemporaryDirectory(dir=execution.runtime_root, prefix='capability-') as folder:
            try:
                env = execution.environment('codex', binary, Path(folder))
                deadline = time.monotonic() + CODEX_REFRESH_SECONDS
                with _peer_codex_auth_lock(deadline=deadline, shared=True):
                    done = bounded_run(execution.runner, [binary, *CODEX_CATALOG_ARGUMENTS], cwd=folder, env=env,
                                       timeout=max(0, deadline - time.monotonic()))
                rows = parse_bundled_models(done.stdout) if done.returncode == 0 else None
            except (subprocess.TimeoutExpired, OSError, ExecutionError, ValueError):
                return None
        return rows if rows and any(row['visible'] for row in rows) else None

    def _bundled_cache(self, fingerprint):
        """The still-current cached listing for this binary, or None.

        A row from before #1434 (no efforts) or #1406 (no source), one older
        than ``CATALOG_SECONDS``, or one read under the other cloud setting is
        read again.
        """
        cached = self.store.config(self.BUNDLED_CACHE, {})
        if not isinstance(cached, dict) or cached.get('fingerprint') != fingerprint or not cached.get('source'):
            return None
        checked = cached.get('checked_at')
        if not isinstance(checked, (int, float)) or not 0 <= self.clock() - checked < self.CATALOG_SECONDS:
            return None
        if cached.get('cloud') != self._codex_on_cloud():
            return None
        if isinstance(cached.get('models'), list) and not (isinstance(cached.get('efforts'), dict)
                                                           and isinstance(cached.get('notes'), dict)):
            return None
        return cached

    def bundled_notes(self, engine_id):
        """``{model: description}`` the CLI's catalog gives its listed models, or ``{}`` (#1439).

        Claude Code has no listing; its aliases are described as what they are.
        """
        if engine_id == 'claude-code':
            return {alias: f'alias: the newest {alias.capitalize()} model the installed Claude Code knows'
                    for alias in CLAUDE_CODE_MODELS}
        if engine_id != 'codex' or self.bundled_models('codex') is None:
            return {}
        binary = self.service.execution_adapter.finder(CLI_BINARIES['codex'])
        notes = (self._bundled_cache(cli_fingerprint(binary)) or {}).get('notes')
        return {model: text for model, text in (notes or {}).items() if isinstance(text, str) and text}

    def bundled_efforts(self, engine_id):
        """``{model: [effort, ...]}`` the CLI's catalog declares, or ``{}`` (#1434).

        Codex: ``supported_reasoning_levels`` from the same cached
        listing as ``bundled_models``.  Claude Code: the documented per-alias
        levels.  Anything else: none, so no effort is offered.
        """
        if engine_id in DOCUMENTED_CLI_MODELS:
            return {model: list(levels) for model, levels in DOCUMENTED_CLI_MODELS[engine_id].items() if levels}
        if engine_id != 'codex' or self.bundled_models('codex') is None:
            return {}
        binary = self.service.execution_adapter.finder(CLI_BINARIES['codex'])
        cached = self._bundled_cache(cli_fingerprint(binary)) or {}
        efforts = cached.get('efforts')
        return {model: [level for level in levels if valid_effort(level)]
                for model, levels in (efforts or {}).items() if isinstance(levels, list)}

    @staticmethod
    def _codex_bundled_models(run, binary):
        """The installed binary's own model catalogue, or None (#679).

        ``codex debug models --bundled``: the catalogue compiled into the
        binary, no network; ``run`` uses an empty CODEX_HOME.  The fallback of
        ``_codex_catalog`` (#1406).  Listed is not account-supported.
        """
        code, out, _err = run([binary, 'debug', 'models', '--bundled'])
        if code != 0:
            return None
        try:
            return parse_bundled_models(out)
        except ValueError:
            return None

    @staticmethod
    def _codex_tool_surface(run, binary):
        """Plan and verify the Codex feature set for decision calls (allowlist).

        Reads ``codex features list`` (local, no model call), disables every
        enabled feature outside the allowlist, reads the listing again with
        those disables and records whether only allowlisted features remain.
        Anything unparsable or still enabled fails closed.  #679: the
        allowlist is the #616 strict profile's (``strict_allowed_features``):
        ``unified_exec`` may stay listed as enabled because ``shell_tool`` is
        disabled (no command tool is offered) and the strict permissions
        profile would still confine a command.
        """
        allowed = strict_allowed_features()
        code, out, err = run([binary, 'features', 'list'])
        try:
            if code != 0:
                raise ValueError((err or out).strip()[:120] or f'exit {code}')
            plan = codex_disable_plan(parse_codex_features(out), allowed)
            argv = [binary, 'features', 'list']
            for feature in plan:
                argv += ['--disable', feature]
            code, out, err = run(argv)
            if code != 0:
                raise ValueError((err or out).strip()[:120] or f'exit {code}')
            remaining = codex_still_enabled(parse_codex_features(out), allowed)
        except ValueError as exc:
            return {'tool_surface': 'unverified', 'tool_surface_detail': str(exc)[:160], 'codex_disabled_features': None}
        if remaining:
            return {'tool_surface': 'tool-features-enabled', 'tool_surface_detail': ', '.join(remaining)[:160],
                    'codex_disabled_features': None}
        return {'tool_surface': 'allowlisted-features-only', 'codex_disabled_features': plan}

    def _probe(self, engine):
        """One synthetic judgment; ``(ok, decision)``."""
        decision = engine.choose(DecisionContext('decision-route-probe', PROBE_CONTEXT),
                                 ('retry', 'reference', 'cancel', 'correction'),
                                 'How does the owner message relate to the previous Work? This judgment authorizes nothing.')
        return decision.outcome == OUTCOME_DECIDED, decision

    def _fail(self, option, failure, message, **extra):
        self._record_check(option, {'state': 'failed', 'failure': failure, **extra})
        raise DecisionRouteError(msg('decision_routes.failure_unchanged', message=message))

    def _commit(self, option, route, check):
        route = {**route, 'activated_at': self.clock()}
        with self.service.lock:
            # #685: a background job commits only while it is still the
            # route's current, uncancelled job (checked under the same lock
            # a replacing switch or a cancel writes under).
            if self._job_live is not None and not self._job_live():
                raise QualificationCancelled()
            if route.get('transport') == ROUTE_SUBSCRIPTION_CLI and self._cli_requalify(route):
                self._fail(option, 'requalification-needed', msg('decision_routes.connection_changed_during_check'))
            self._record_check(option, {'state': 'active', **check, 'route': route})
            # Only the decision route row.  The Work-execution rows
            # (`subscription_engine`, `model`) are never written here.
            self.store.put('decision_route', route)
        self.codex_judgment_server.retire()
        return self.status()

    def activate(self, body):
        """Make one route the active DecisionEngine route after it proves it can answer.

        Explicit owner action only.  Any failure raises and leaves the
        previous route exactly as it was.  One activation runs at a time; a
        concurrent request is refused rather than racing the route row.
        An explicit 기본 AI 따라가기 queues the background qualification
        instead (#760).
        """
        if isinstance(body, dict) and body.get('transport') == MODE_FOLLOW:
            return self._request_follow(body)
        if not self._activating.acquire(blocking=False):
            raise DecisionRouteError(msg('decision_routes.check_in_progress'))
        try:
            return self._activate(body)
        finally:
            self._activating.release()

    def _request_follow(self, body):
        """Explicit owner choice of 기본 AI 따라가기 (#760): returns at once.

        Refusals that need no call stay synchronous.  Otherwise the #685
        background job is queued (one per route, cancellable, restart
        recovered); the previous Judgment AI stays exactly as it was until
        the job passes, and any other owner choice made meanwhile
        supersedes it.
        """
        model, effort = body.get('model'), body.get('effort')
        # Review (#761): an explicit activation still running would commit
        # after this request and supersede it, so it is refused like every
        # other concurrent activation.  A background job holding the lock is
        # fine: the request queues (a same-route running job is replaced).
        with self.service.lock:
            main = self.service.main_ai.current()
            if not main:
                raise DecisionRouteError(msg('decision_routes.no_main_to_follow'))
            if main not in FOLLOW_CANDIDATES:
                self._fail(f'{MODE_FOLLOW}:{main}', 'follow-unsupported',
                           FOLLOW_UNAVAILABLE.get(main, FOLLOW_UNAVAILABLE['other']))
            if model is not None and not valid_model_id(model):
                raise DecisionRouteError(msg('decision_routes.invalid_model'))
            valid = valid_api_effort if main in API_BASES else valid_effort
            if effort is not None and (model is None or not valid(effort)):
                raise DecisionRouteError(msg('decision_routes.invalid_effort'))
            acquired = self._activating.acquire(blocking=False)
            if not acquired and not self._job_holds_lock:
                raise DecisionRouteError(msg('decision_routes.check_in_progress'))
            try:
                pins = self._follow_pins()
                if model is None:
                    pins.pop(main, None)
                else:
                    pins[main] = {'model': model, 'effort': effort}
                self.store.put('decision_follow_pins', pins)
                self.queue_qualification(main, explicit=True)
            finally:
                if acquired:
                    self._activating.release()
        return self.status()

    def _activate(self, body):
        if not isinstance(body, dict) or body.get('transport') not in TRANSPORTS:
            raise DecisionRouteError(msg('decision_routes.select_route'))
        transport = body['transport']
        if transport == ROUTE_OFF:
            return self._commit(ROUTE_OFF, {'transport': ROUTE_OFF}, {})
        if transport == ROUTE_DIRECT_API:
            return self._activate_direct(body)
        if transport == ROUTE_JEV:
            if not self.store.secret('decision_jev_key'):
                self._fail(ROUTE_JEV, 'not-configured', msg('decision_routes.jev_key_missing'))
            config = self.store.config('decision_jev', {})
            model = (config.get('model') if isinstance(config, dict) else None) or JEV_DEFAULT_MODEL
            engine = self._jev_engine(model, None)
            ok, decision = self._probe(engine)
            if not ok:
                self._fail(ROUTE_JEV, engine.last_failure or decision.outcome, msg('decision_routes.jev_probe_failed'))
            return self._commit(ROUTE_JEV, {'transport': ROUTE_JEV, 'provider': 'typesafe', 'requested_model': model},
                                {'observed_model': decision.confidence.observed_model or 'not reported'})
        return self._activate_cli(body)

    def _activate_direct(self, body):
        """Qualify a separate API route's ranked models or the owner's pinned choice."""
        api = body.get('api', 'openai')
        if not isinstance(api, str) or api not in API_BASES:
            raise DecisionRouteError(msg('decision_routes.select_api'))
        option, base = API_CHECK_OPTIONS[api], API_BASES[api]
        key, source = self._api_credentials(api)
        if not key:
            self._fail(option, 'not-configured', msg('decision_routes.api_key_missing', name=ROUTE_NAMES[api]))

        model, effort = body.get('model'), body.get('effort')
        if model is not None and not valid_model_id(model):
            raise DecisionRouteError(msg('decision_routes.invalid_model'))
        if effort is not None:
            if model is None or not valid_api_effort(effort):
                raise DecisionRouteError(msg('decision_routes.invalid_effort'))
            if effort not in self.api_model_efforts(api, model):
                raise DecisionRouteError(msg('decision_routes.model_effort_unverified', model=model,
                                             requested_effort=effort))
        policy, candidates = (POLICY_EXPLICIT, [model]) if model else (POLICY_FASTEST_QUALIFIED, RANKED_MODELS[api])
        configs = {name: self._api_config(base, name, effort if model else self._auto_api_effort(api, name))
                   for name in candidates}
        chosen, result, tried = self._first_qualified(
            candidates, lambda name, audit: ModelDecisionEngine(self.service.adapter,
                                                                lambda: (configs[name], key), audit=audit),
            policy)
        if not chosen:
            self._fail(option, 'model-not-verified' if model else 'no-qualified-candidate',
                       msg('decision_routes.api_candidates_failed', name=ROUTE_NAMES[api], candidates=", ".join(candidates),
                           suite_version=SUITE_VERSION), candidates=tried, suite_version=SUITE_VERSION,
                       **({'requested_model': model} if model else {}))
        config = configs[chosen]
        effort_field = {'effort': config['effort']} if 'effort' in config else {}
        with self.service.lock:
            if self._api_credentials(api) != (key, source):
                self._fail(option, 'requalification-needed', msg('decision_routes.connection_changed_during_check'))
            if source == 'decision':
                # Preserve the legacy default binding only after this key proved it could answer.
                self.store.put('decision_model', {**base, 'model': chosen})
            return self._commit(option, {'transport': ROUTE_DIRECT_API, 'api': api, **base, **effort_field,
                                         'requested_model': chosen, 'model_policy': policy,
                                         'qualification': self._qualification_record(chosen, result, tried=tried),
                                         'key_source': source},
                                {'observed_model': observed_of(tried, chosen), 'model_policy': policy, **effort_field,
                                 'requested_model': chosen, 'candidates': tried, 'suite_version': result['suite_version']})

    def _codex_strict_profile(self, option, binary):
        """The #616 strict-isolated qualification, reused for Codex judgments (#679).

        ``BoundedExecutionAdapter.qualified_identity`` (scripted loopback model only): tested platform
        and observed CLI version, an engine runtime root outside the paths Codex's
        baseline keeps readable, Codex's own sandbox runner under the exact
        permissions profile refusing the owner store, the home folder, the
        login profile and a sibling turn directory while the turn directory
        stays readable, and the strict feature plan leaving only allowlisted
        features.  Any failure refuses activation; nothing falls back to the
        read-only sandbox.
        """
        qualify_local = getattr(self.service.execution_adapter, 'qualified_identity', None)
        if not callable(qualify_local):
            self._fail(option, 'strict-profile-unqualified',
                       msg('decision_routes.codex_isolation_unverifiable'))
        # Background qualification already tracks cancellation/replacement.
        # Let the local probes and their shared lock wait obey it as well.
        live = getattr(self, '_job_live', None)
        interrupted = (lambda: None if live() else 'stopped') if live is not None else None
        from .bounded_execution import EngineInterrupted
        try:
            result = qualify_local('codex', binary, self.store.root, purpose='judgment', interrupted=interrupted)
        except EngineInterrupted:
            if interrupted is not None:
                raise QualificationCancelled() from None
            raise
        if not result.get('qualified') or not result.get('disabled_features'):
            from .cli_qualification import failure_message
            self._fail(option, 'strict-profile-unqualified',
                       failure_message(result),
                       detail=str(result.get('reason') or '')[:160])
        # The complete record, as the strict Work route stores it
        # (quickstart_service.select_subscription_isolation): the binding and
        # both digests are re-checked before every judgment.
        return {'version': result.get('version'), 'platform': sys.platform, 'checked_at': self.clock(),
                'checks': [check.get('check') for check in result.get('checks') or ()],
                'binding': result.get('binding'), 'binary_sha256': result.get('binary_sha256'),
                'native_sha256': result.get('native_sha256'), 'identity': result.get('identity'),
                'disabled_features': list(result['disabled_features'])}

    def _codex_instruction_files(self):
        """Non-empty global instruction files in CODEX_HOME, by name and size only (#624/#679).

        A ``stat``; Still never opens, reads or records their content.
        """
        profile = getattr(self.service.execution_adapter, '_login_profile', None)
        home = Path(profile()) if callable(profile) else None
        present = []
        for name in CODEX_INSTRUCTION_FILES:
            try:
                size = (home / name).stat().st_size if home else 0
            except OSError:
                continue
            if size > 0:
                present.append({'file': name, 'bytes': size})
        return present

    def _activate_cli(self, body, extra=None):
        engine_id, policy = body.get('engine'), body.get('model_policy') or POLICY_FASTEST_QUALIFIED
        if engine_id not in CLI_BINARIES:
            raise DecisionRouteError(msg('quickstart_service.select_subscription_engine'))
        if policy not in MODEL_POLICIES:
            raise DecisionRouteError(msg('decision_routes.select_model_policy'))
        requested_effort = body.get('effort') or None
        if requested_effort is not None and not valid_effort(requested_effort):
            raise DecisionRouteError(msg('decision_routes.invalid_effort'))
        option = f'{ROUTE_SUBSCRIPTION_CLI}:{engine_id}'
        name = ENGINE_NAMES[engine_id]
        if self.service.isolated_engine_adapter:
            self._fail(option, 'isolated-deployment', msg('decision_routes.isolated_interpretation_unavailable'))
        execution = self.service.execution_adapter
        binary = execution.finder(CLI_BINARIES[engine_id])
        if not binary:
            self._fail(option, 'cli-not-found', msg('decision_routes.cli_not_found', name=name))
        login = self.service.check_engine_login(engine_id)
        if login.get('state') == 'signed-out':
            self._fail(option, 'auth', msg('decision_routes.not_signed_in', name=name))
        capability = self.check_cli_capabilities(engine_id)
        if not capability['isolation_flags']:
            self._fail(option, 'isolation-flags-missing',
                       msg('decision_routes.cli_isolation_unsupported', name=name),
                       missing_flags=capability['missing_flags'])
        disabled = capability.get('codex_disabled_features') if engine_id == 'codex' else None
        if engine_id == 'codex' and capability.get('tool_surface') != 'allowlisted-features-only':
            # Fail closed: the tool-bearing feature set could not be reduced to
            # the allowlist on this CLI version (#580 review F2).
            self._fail(option, 'tool-surface-unverified',
                       msg('decision_routes.cli_tools_unverified', name=name),
                       detail=capability.get('tool_surface_detail') or capability.get('tool_surface') or '')
        codex_extra = {}
        if engine_id == 'codex':
            strict = self._codex_strict_profile(option, binary)
            # The strict qualification's own verified plan is what a judgment launches with.
            disabled = strict.pop('disabled_features')
            codex_extra = {'codex_disabled_features': disabled, 'strict_profile': strict,
                           'instruction_files_present': self._codex_instruction_files()}
        base = {'transport': ROUTE_SUBSCRIPTION_CLI, 'engine': engine_id, 'model_policy': policy,
                'fingerprint': capability['fingerprint'], 'cli_version': capability['version'],
                'binary_identity': self._cli_update_identity({'engine': engine_id})['binary_identity'],
                'cloud_profile': self._cloud_identity(engine_id),
                **codex_extra, **(extra or {})}
        warning = {'instruction_files_present': codex_extra['instruction_files_present']} if codex_extra else {}
        # Claude Code gets `--effort` only when its own --help declares it
        # (review P2-3); otherwise nothing is sent and the reason is recorded.
        effort_omitted = engine_id in CLI_EFFORT_FLAGS and not capability.get('effort_flag')
        if effort_omitted:
            base['effort_note'] = warning['effort_note'] = 'effort-flag-missing'

        def effort_for(model):
            if effort_omitted:
                return None
            levels = supported_efforts(engine_id, model, capability)
            wanted = requested_effort or DEFAULT_EFFORT
            return wanted if wanted in levels else None

        if policy == POLICY_ENGINE_DEFAULT and self._job_live is not None:
            _model, result, tried = self._first_qualified(
                [None], lambda model, audit: self._cli_engine(engine_id, None, policy, audit,
                                                             codex_disabled_features=disabled,
                                                             expected_cloud=base['cloud_profile']))
            if not result:
                self._fail(option, 'not-qualified', msg('decision_routes.auto_judgment_failed', name=name))
            return self._commit(option, {**base, 'requested_model': None, 'effort': None,
                                'qualification': self._qualification_record(None, result, capability)},
                                {'model_policy': policy, 'candidates': tried, **warning})
        if policy == POLICY_ENGINE_DEFAULT:
            engine = self._cli_engine(engine_id, None, policy, None, codex_disabled_features=disabled,
                                      expected_cloud=base['cloud_profile'])
            ok, decision = self._probe(engine)
            if not ok:
                self._fail(option, engine.last_failure or decision.outcome, msg('decision_routes.probe_no_answer', name=name))
            return self._commit(option, {**base, 'requested_model': None, 'effort': None},
                                {'observed_model': decision.confidence.observed_model or 'not reported',
                                 'model_policy': policy, **warning})
        if not capability['model_override']:
            self._fail(option, 'model-selection-unsupported',
                       msg('decision_routes.cli_model_unsupported', name=name))
        if policy == POLICY_EXPLICIT:
            model = body.get('model')
            if not valid_model_id(model):
                raise DecisionRouteError(msg('providers.enter_model_name'))
            if requested_effort and not effort_omitted and effort_for(model) != requested_effort:
                raise DecisionRouteError(msg('decision_routes.model_effort_unverified', model=model, requested_effort=requested_effort))
            candidates = [model]
        else:
            candidates = body.get('candidates')
            candidates_declared = candidates not in (None, '', [])
            if not candidates_declared:
                # #679: the ranked list, filtered by what this binary bundles
                # (checked just above).
                candidates = self._ranked(engine_id, capability)
                if not candidates:
                    self._fail(option, 'no-qualified-candidate',
                               msg('decision_routes.cli_no_default_candidates', name=name))
            if isinstance(candidates, str):
                candidates = [part.strip() for part in candidates.split(',') if part.strip()]
            if not isinstance(candidates, list) or not 1 <= len(candidates) <= MAX_CANDIDATES \
                    or not all(valid_model_id(item) for item in candidates) or len(set(candidates)) != len(candidates):
                raise DecisionRouteError(msg('decision_routes.enter_candidates', max_candidates=MAX_CANDIDATES))
            if candidates_declared:
                # Keep the full validated declaration, including untried models.
                # Without it, later CLI updates continue to use the fresh ranking.
                base['declared_candidates'] = list(candidates)
        chosen, result, tried = self._first_qualified(
            candidates, lambda model, audit: self._cli_engine(engine_id, model, policy, audit,
                                                              codex_disabled_features=disabled,
                                                              effort=effort_for(model), expected_cloud=base['cloud_profile']),
            policy)
        if not chosen:
            if policy == POLICY_EXPLICIT:
                model = candidates[0]
                rejected = tried[0]['failure'] == 'request-rejected'
                self._fail(option, 'model-not-verified' if rejected else 'not-qualified',
                           (msg('decision_routes.model_rejected', name=name, model=model) if rejected else msg('decision_routes.model_unqualified', name=name, model=model, suite_version=SUITE_VERSION)),
                           requested_model=model, candidates=tried, suite_version=SUITE_VERSION)
            self._fail(option, 'no-qualified-candidate',
                       msg('decision_routes.candidates_unqualified', suite_version=SUITE_VERSION),
                       candidates=tried, suite_version=SUITE_VERSION)
        return self._commit(option, {**base, 'requested_model': chosen, 'effort': effort_for(chosen),
                                     'qualification': self._qualification_record(chosen, result, capability, tried)},
                            {'model_policy': policy, 'requested_model': chosen, 'candidates': tried,
                             'observed_model': observed_of(tried, chosen), 'effort': effort_for(chosen),
                             'suite_version': result['suite_version'], **warning})

    # -- model lists (explicit owner action only, #679) ------------------------
    def _api_credentials(self, api):
        """One snapshot of a separate API choice's credential and its provenance."""
        with self.service.lock:
            decision_slot = API_DECISION_KEY_SLOTS.get(api)
            key = self.store.secret(decision_slot) if decision_slot else ''
            if key:
                return key, 'decision'
            key = self.store.secret(key_slot(api))
            if key:
                return key, 'slot'
            if api_route_of(self.store.config('model', {})) == api:
                key = self.store.secret('model_key')
                if key:
                    return key, 'main'
        return '', ''

    def _api_key(self, api):
        return self._api_credentials(api)[0]

    def _api_efforts(self, api, model_lists):
        rows = (model_lists.get(api) or {}).get('models') or ()
        efforts = {row['id']: tuple(level for level in row.get('efforts') or () if valid_api_effort(level))
                   for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)}
        # Older model-list records predate effort metadata.
        efforts.update(DOCUMENTED_API_EFFORTS.get(api, {}))
        return efforts

    def api_model_efforts(self, api, model):
        return self._api_efforts(api, self._model_lists()).get(model, ())

    def _auto_api_effort(self, api, model):
        return DEFAULT_EFFORT if DEFAULT_EFFORT in self.api_model_efforts(api, model) else None

    @staticmethod
    def _api_config(base, model, effort):
        return {**base, 'model': model, **({'effort': effort} if effort is not None else {})}

    def _list_api_models(self, api, ranked):
        key, spec = self._api_key(api), API_MODEL_LISTS[api]
        if not key:
            raise DecisionRouteError(msg('decision_routes.list_key_missing', name=ROUTE_NAMES[api]))
        headers = {spec['key_header']: spec.get('key_prefix', '') + key, **spec.get('headers', {})}
        url, limit = spec['url'], spec.get('page_limit')
        query = {'limit': limit} if limit else {}
        models = {}
        seen_cursors = set()
        max_pages = spec.get('max_pages', 1)
        for page in range(max_pages):
            try:
                reply = self.models_transport(url + ('?' + urlencode(query) if query else ''), None, headers, 15)
            except ProviderError as exc:
                raise DecisionRouteError(msg('decision_routes.list_failed', name=ROUTE_NAMES[api],
                                             status=exc.status or msg('decision_routes.connection_error'))) from None
            rows = reply.get('data') if isinstance(reply, dict) else None
            if not isinstance(rows, list):
                raise DecisionRouteError(msg('decision_routes.api_list_invalid', name=ROUTE_NAMES[api]))
            for row in rows:
                model = row.get('id') if isinstance(row, dict) else None
                if isinstance(model, str) and model:
                    models[model] = list(spec['efforts'](row))
            if not limit or page + 1 == max_pages or not reply.get('has_more'):
                break
            cursor = reply.get('last_id')
            if not isinstance(cursor, str) or not cursor or cursor in seen_cursors:
                raise DecisionRouteError(msg('decision_routes.api_list_invalid', name=ROUTE_NAMES[api]))
            seen_cursors.add(cursor)
            query['after_id'] = cursor
        if spec.get('dated_aliases'):
            # Keep all versions and synthesize a recommended alias only if it was omitted.
            # Use the newest dated row for the alias's capabilities.
            listed = sorted(models, reverse=True)
            for alias in ranked:
                dated = next((model for model in listed if re.fullmatch(re.escape(alias) + r'-[0-9]{8}', model)), None)
                if dated:
                    models.setdefault(alias, models[dated])
        return [{'id': model, 'efforts': efforts} for model, efforts in models.items()]

    def _jev_models(self):
        """#609: TypeSafe's ``GET /v1/models`` with the saved Jev key.

        Every provider-listed name is offered as-is (no Still catalogue,
        no ranking); description/release date stay secondary technical text.
        A failure raises before anything is stored, so the active route and
        the configured Jev model are untouched.
        """
        key = self.store.secret('decision_jev_key') or ''
        if not key:
            raise DecisionRouteError(msg('decision_routes.jev_list_key_missing'))
        try:
            reply = self.models_transport(API_MODEL_LISTS[ROUTE_JEV]['url'], None,
                                          {'Authorization': 'Bearer ' + key}, 15)
        except ProviderError as exc:
            raise DecisionRouteError(msg('decision_routes.jev_list_failed', status=exc.status or msg('decision_routes.connection_error'))) from None
        rows = reply.get('models') if isinstance(reply, dict) else None
        if not isinstance(rows, list):
            raise DecisionRouteError(msg('decision_routes.jev_list_invalid'))
        models, seen = [], set()
        for row in rows:
            name = row.get('name') if isinstance(row, dict) else None
            if not valid_model_id(name) or name in seen:
                continue
            seen.add(name)
            entry = {'id': name, 'efforts': []}
            for field in ('description', 'release_date'):
                value = row.get(field)
                if isinstance(value, str) and value.strip():
                    entry[field] = value.strip()[:JEV_LIST_TEXT_LIMIT]
            models.append(entry)
        return models

    def list_models(self, route_id):
        """모델 목록 새로고침: what one route lists, labelled 목록에 있음(검증 전).

        Codex: the visible models of ``_codex_catalog`` (#1406), with the
        command that answered as the record's ``source``.  Claude Code: the documented
        aliases (no machine-readable list exists).  APIs: the provider's
        official model list with the key that route would use. Ranked entries
        are recommended, and every other entry is listed after them.
        Choosing an entry is a separate activation that runs ``qualify()``.
        """
        if route_id not in MODEL_LIST_ROUTES:
            raise DecisionRouteError(msg('decision_routes.select_list_route'))
        ranked = [JEV_DEFAULT_MODEL] if route_id == ROUTE_JEV else list(RANKED_MODELS[route_id])
        if route_id == ROUTE_JEV:
            models, source = self._jev_models(), 'GET /v1/models'
        elif route_id in DOCUMENTED_CLI_MODELS:
            models, source = [{'id': alias, 'efforts': list(levels)}
                              for alias, levels in DOCUMENTED_CLI_MODELS[route_id].items()], 'documented-aliases'
        elif route_id == 'codex':
            if self.service.isolated_engine_adapter:
                raise DecisionRouteError(msg('decision_routes.isolated_list_unavailable'))
            binary = self.service.execution_adapter.finder(CLI_BINARIES['codex'])
            if not binary:
                raise DecisionRouteError(msg('decision_routes.codex_missing'))
            rows, source = self._codex_catalog(binary)
            if rows is None:
                raise DecisionRouteError(msg('decision_routes.codex_list_failed'))
            models = [{'id': row['id'], 'efforts': row['efforts']} for row in rows if row['visible']]
        else:
            models, source = self._list_api_models(route_id, ranked), 'GET /v1/models'
        rank = {model: index for index, model in enumerate(ranked)}
        models.sort(key=lambda row: (rank.get(row['id'], len(ranked)), row['id'] if route_id in API_BASES else ''))
        record = {'route': route_id, 'source': source, 'checked_at': self.clock(), 'ranked': ranked,
                  'models': [{**row, 'rank': rank.get(row['id']), 'recommended': row['id'] in rank,
                              'label': LISTED_LABEL} for row in models]}
        with self.service.lock:
            rows = self._model_lists()
            rows[route_id] = record
            self.store.put('decision_model_lists', rows)
        return record
