"""DecisionEngine route adapters beyond the direct API (DECISION-ROUTE-01 / #580).

Two adapters implement the Still-owned ``DecisionEngine`` contract from
``decision.py``:

* ``SubscriptionCliDecisionEngine`` - one bounded, tool-less judgment through
  an authenticated official subscription CLI (Codex or Claude Code).  It
  reuses the #533/#571 isolation of ``BoundedExecutionAdapter`` (fresh empty
  per-call directory as HOME, minimal PATH, no inherited environment, the
  owner's Codex user config ignored, Claude Code's own token passed only as
  ``CLAUDE_CODE_OAUTH_TOKEN``) and adds the decision-specific restriction
  that the CLI gets **no** tools at all: no Still MCP bridge, no shell, no
  plugins/apps.  Model selection uses only the CLI's own documented flag.
* ``JevDecisionEngine`` - TypeSafe AI's documented System One HTTP API
  (``POST https://api.typesafe.ai/v1/systemone``), reached through the
  repository's existing bounded ``request_json`` transport.  Jev's
  ``noul``/``choice``/``score`` vocabulary is translated here and never
  leaves this module.

Callers never see CLI or Jev types: every adapter answers with the same
``BinaryDecision``/``SelectionDecision``/``ScoreDecision`` envelopes and the
same explicit non-answer outcomes.  No adapter falls back to another route.

Verified capability sources (recorded, not assumed; see
docs/decision-layer.en.md "DecisionEngine routes"):

* Codex CLI 0.153.4 ``codex exec --help``: ``--json``, ``--ignore-user-config``,
  ``--ephemeral``, ``--output-schema FILE``, ``-m/--model``,
  ``--disable FEATURE``, ``-c key=value`` (the #616 permissions profile and
  ``model_reasoning_effort``); ``codex debug models [--bundled]`` (#679, #1406).
* Claude Code 2.1.280 ``claude --help``: ``-p``, ``--output-format json``,
  ``--json-schema``, ``--tools ""``, ``--strict-mcp-config``,
  ``--no-session-persistence``, ``--system-prompt``, ``--model``, ``--effort``.
* TypeSafe HTTP API reference (docs.typesafe.ai/api): request
  ``{state, model, questions}``, answers keyed by question id, response
  ``model`` reports the versioned model that answered.

Whether a given *account* accepts a model is never inferred from these
flags; it is established only by an explicit owner-triggered probe.
#673 owner decision: subscription judgments for peer Work additionally require
the peer qualification and exclude ambient owner instructions with auth-only homes.
"""
from .messages import msg
import json
from contextlib import ExitStack
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from .bounded_execution import (EngineInterrupted, ExecutionError, bounded_run, classify_failure, cli_metadata, failure_details, model_turn_observed, is_not_signed_in, is_usage_limited,  # noqa: F401
                                _peer_codex_auth_lock, jsonl_lines,
                                kill_process_group, strict_launch_arguments, unsupported_model)
from .codex_app_server import AppServerError
from .decision import (DECISION_SYSTEM, MAX_CONTEXT_CHARS, NO_CANDIDATE, OUTCOME_CANCELLED,
                       OUTCOME_DECIDED, OUTCOME_MALFORMED, OUTCOME_REJECTED, OUTCOME_TIMEOUT,
                       OUTCOME_UNAVAILABLE, ROUTE_JEV, ROUTE_SUBSCRIPTION_CLI, BinaryDecision,
                       DecisionConfidence, DecisionEngine, SchemaDecisionEngine, ScoreDecision,
                       SelectionDecision, audit_record)
from .providers import DELIVERY_NOT_SENT, DELIVERY_RECEIVED, DELIVERY_UNKNOWN, ProviderError, delivery_of, request_json

LOG = logging.getLogger('personal_agent.decision')

#: Upper bound for one CLI judgment.  A decision is a small question; a CLI
#: that needs longer is reported as a timeout, never retried elsewhere.
CLI_DECISION_TIMEOUT_SECONDS = 90
MAX_CLI_OUTPUT_BYTES = 400_000

CLI_BINARIES = {'codex': 'codex', 'claude-code': 'claude', 'grok': 'grok'}
#: #1404: a judgment through a CLI's one-shot headless mode, as data from the CLI's own
#: ``--help`` (Grok Build 1.0.92, observed 2026-11-30): the fixed flags that leave it no tool,
#: memory, sub-agent, plan or web search and one model turn, and where the schema, the system
#: prompt, the model and the effort go.  ``answer`` is the key of the structured answer in the
#: one JSON object it prints.
HEADLESS_JUDGMENT = {
    'grok': {
        'fixed': ('--output-format', 'json', '--tools', '', '--disable-web-search', '--no-memory', '--no-subagents',
                  '--no-plan', '--max-turns', '1', '--permission-mode', 'dontAsk'),
        'schema_flag': '--json-schema', 'system_flag': '--system-prompt-override',
        'model_flag': '--model', 'effort_flag': '--reasoning-effort', 'answer': 'structuredOutput',
    },
}

#: A model identifier the owner may type.  It is passed as one argv element
#: (never a shell), so this only bounds its shape.
MODEL_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}$')

# --- Codex tool surface (#580 review F2) ----------------------------------------
# An allowlist, not a denylist: at capability-check time Still reads the
# CLI's own `codex features list` (a local listing, no model call) and every
# feature that is enabled by default and not listed here is disabled for
# decision calls.  After disabling, the listing is read again and activation
# is refused unless only these remain enabled.  Unknown stages fail closed; an
# unknown `--disable` name makes the CLI itself fail (observed on 0.153.4).
CODEX_ALLOWED_ENABLED_FEATURES = frozenset({
    # request/transport/rendering behaviour, not tools
    'auth_elicitation', 'compaction_image_budget', 'content_item_kinds', 'enable_request_compression',
    'remote_compaction_v2', 'unbounded_connection_retries', 'personality',
})
#: Disabled whenever the CLI lists them, even when off by default (memories,
#: sub-agents and web search must never be switched on for a judgment).
CODEX_ALWAYS_DISABLE = ('memories', 'multi_agent', 'multi_agent_v2', 'web_search_request', 'web_search_cached',
                        'standalone_web_search', 'external_agent_memory_import', 'chronicle')
CODEX_FEATURE_STAGES = ('stable', 'under development', 'experimental', 'deprecated', 'removed')
#: Official `-c key=value` overrides for decision calls: no web search, no
#: project docs, no skills/apps/permissions/environment/collaboration
#: instructions in the model-visible input, no plan tool.  The prompt-input
#: effect of these was checked locally with `codex debug prompt-input` (no
#: model call); the resulting *tool* list is not observable locally.
#: Not covered (#624, observed on 0.153.4): `project_doc_max_bytes=0` limits
#: project docs only; the global `$CODEX_HOME/AGENTS.override.md` or
#: `AGENTS.md` still reaches the model, and no official override stops it.
#: That content is owner-authored, untracked, untrusted input.
CODEX_DECISION_CONFIG = (
    ('web_search', '"disabled"'), ('project_doc_max_bytes', '0'), ('skills.include_instructions', 'false'),
    ('include_environment_context', 'false'), ('include_permissions_instructions', 'false'),
    ('include_collaboration_mode_instructions', 'false'), ('include_apps_instructions', 'false'),
    ('tools.update_plan.enabled', 'false'),
)
#: Claude Code: no user/project/local settings files, no CLAUDE.md discovery
#: up from the working directory, no auto-memory.  The env names are the
#: CLI's own (read from the 2.1.280 binary, not from docs); their effect was
#: not run-verified.
CLAUDE_DECISION_ENV = {'CLAUDE_CODE_DISABLE_CLAUDE_MDS': '1', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1'}

_FEATURE_LINE = re.compile(r'^(\S+)\s+(stable|under development|experimental|deprecated|removed|\S.*?\S)\s+(true|false)\s*$')


def parse_codex_features(text):
    """``[(name, stage, enabled)]`` from ``codex features list``; ValueError on anything unexpected."""
    rows = []
    for line in (text or '').splitlines():
        if not line.strip():
            continue
        match = _FEATURE_LINE.match(line.strip())
        if not match or match.group(2) not in CODEX_FEATURE_STAGES:
            raise ValueError(f'unrecognised feature line: {line.strip()[:80]}')
        rows.append((match.group(1), match.group(2), match.group(3) == 'true'))
    if not rows:
        raise ValueError('empty feature list')
    return rows


def codex_disable_plan(rows, allowed=CODEX_ALLOWED_ENABLED_FEATURES):
    """The ``--disable`` names for decision calls: **every** listed, non-removed
    feature outside the allowlist, whatever its default in the listing.

    So correctness does not depend on the empty-profile listing matching the
    call-time profile (a feature that is off here but on under the owner's
    profile is still disabled).  ``removed`` features are no-ops and are not
    passed.  ``CODEX_ALWAYS_DISABLE`` names are covered by the same rule.
    """
    return sorted(name for name, stage, _enabled in rows
                  if stage != 'removed' and name not in allowed)


def codex_still_enabled(rows, allowed=CODEX_ALLOWED_ENABLED_FEATURES):
    """Enabled, non-removed features outside the allowlist (must be empty).

    ``allowed`` defaults to the decision-call allowlist; the strict-isolated
    Work profile (#616) passes its own, slightly larger one.
    """
    return sorted(name for name, stage, enabled in rows
                  if enabled and stage != 'removed' and name not in allowed)


def codex_answer_complete():
    """#469: a stdout-line predicate for ``bounded_run``: True at ``turn.completed`` after a final agent message.

    ``codex exec --json`` reports the turn's last ``agent_message`` item and
    then ``turn.completed``; the CLI itself exits about 0.46 s later (0.164.0,
    observed).  Whether the message is a valid answer is still decided by
    ``_structured`` and the schema check, never here.
    """
    seen = {'message': False}

    def answered(line):
        try:
            record = json.loads(line)
        except ValueError:
            return False
        if not isinstance(record, dict):
            return False
        item = record.get('item')
        if (record.get('type') == 'item.completed' and isinstance(item, dict) and item.get('type') == 'agent_message'
                and isinstance(item.get('text'), str) and item['text'].strip()):
            seen['message'] = True
        return record.get('type') == 'turn.completed' and seen['message']
    return answered


def valid_model_id(value):
    # fullmatch: `$` alone would also accept a trailing newline (review P3).
    return isinstance(value, str) and bool(MODEL_ID.fullmatch(value))


#: Reasoning-effort names either CLI accepts (#679): Claude Code 2.1.280
#: ``--effort`` lists low, medium, high, xhigh, max; Codex's bundled model
#: metadata (``codex debug models --bundled``, 0.153.4) lists the same names
#: plus ``ultra`` for some models.  Which level a *model* supports is checked
#: by the route (decision_routes.supported_efforts) before one is passed.
EFFORT_LEVELS = ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')


def valid_effort(value):
    return value in EFFORT_LEVELS


class SubscriptionCliDecisionEngine(SchemaDecisionEngine):
    """One judgment per isolated, tool-less subscription-CLI invocation.

    ``execution`` is the service's ``BoundedExecutionAdapter`` (for its
    ``finder``, ``runner``, ``runtime_root`` and isolated ``environment``).
    ``model`` is ``None`` for ``engine_default``: then no model flag is sent
    and the CLI's own default for this isolated invocation answers - with
    the owner's user configuration ignored, so it is not a user-configured
    default.  ``guard`` is an optional callable returning a failure label
    (for example a changed CLI binary after qualification) or ``''``.
    """

    route_label = ROUTE_SUBSCRIPTION_CLI

    def __init__(self, execution, engine_id, *, model=None, model_policy='engine_default',
                 timeout=CLI_DECISION_TIMEOUT_SECONDS, audit=None, now=time.time, guard=None,
                 codex_disabled_features=None, effort=None, expected_cloud=None, strongest=None,
                 app_server=None, app_server_route=None):
        super().__init__(audit=audit, now=now)
        if engine_id not in CLI_BINARIES:
            raise ValueError(msg('quickstart_service.select_subscription_engine'))
        if model is not None and not valid_model_id(model):
            raise ValueError('모델 이름 형식을 확인하세요.')
        if effort is not None and not valid_effort(effort):
            raise ValueError(msg('decision_routes.invalid_effort'))
        self.execution, self.engine_id, self.model, self.effort = execution, engine_id, model, effort
        self.model_policy, self.timeout, self.guard = model_policy, timeout, guard
        # #211: the cloud profile identity the route was qualified on (``subscription`` or
        # ``<provider>:<revision>``); None for a qualification probe, which binds what it observes.
        self.expected_cloud = expected_cloud
        #: ``() -> (model, effort) | None``: the engine's strongest model now, from its own catalogue,
        #: for a context that asks for it (``DecisionContext.strongest``).
        self.strongest = strongest
        self.app_server, self.app_server_route = app_server, app_server_route
        # Codex fails closed without the disable plan from a capability check.
        self.codex_disabled_features = (tuple(codex_disabled_features) if codex_disabled_features is not None
                                        else None)
        self.last_failure = ''
        #: #1417: the requested model when the CLI's own failure said it cannot run that model, else ''.
        self.refused_model = ''

    def argv(self, binary, prompt, schema_path, schema, cloud=None, choice=None, disabled_features=None):
        model, effort = choice or (self.model, self.effort)
        if self.engine_id == 'codex':
            # #679: a judgment runs under the #616 strict-isolated launch
            # arguments, reused as-is: the Codex permissions profile (the
            # platform `:minimal` set and the per-call directory, read-only; no
            # network for sandboxed commands; the store, home and CODEX_HOME
            # denied) replaces `--sandbox read-only`, which could read the home
            # folder (TRUSTED_LOCAL_LIMITATION).  It also carries
            # --ignore-rules (no CODEX_HOME execpolicy rule can allow a command
            # outside the sandbox, #616 review P1 / #624), the decision-route
            # instruction overrides (CODEX_DECISION_CONFIG) and one --disable
            # per non-allowlisted feature from the verified plan.  An empty or
            # unverified plan raises ExecutionError (no judgment runs).
            argv = [binary, 'exec', '--json', *strict_launch_arguments('codex', self.codex_disabled_features
                                                                    if disabled_features is None else disabled_features),
                    '--skip-git-repo-check', '--ignore-user-config', '--ephemeral', '--output-schema', str(schema_path)]
            if effort:
                # Official config key; the level was checked against the
                # model's bundled metadata by the route.
                argv += ['-c', f'model_reasoning_effort="{effort}"']
            if model:
                argv += ['--model', model]
            if cloud is not None:
                # #211: the owner's cloud provider (documented model_providers keys) and its key withheld from
                # any shell command (the strict profile offers none; the exclusion is the second layer).
                from .owner_mcp import shell_exclusion
                argv += [*cloud.codex_arguments(), *shell_exclusion(cloud.withheld())]
            return argv + [prompt]
        if self.engine_id in HEADLESS_JUDGMENT:
            spec = HEADLESS_JUDGMENT[self.engine_id]
            return [binary, '-p', prompt, *spec['fixed'], spec['schema_flag'], json.dumps(schema),
                    spec['system_flag'], DECISION_SYSTEM,
                    *((spec['model_flag'], model) if model else ()), *((spec['effort_flag'], effort) if effort else ())]
        argv = [binary, '-p', prompt, '--output-format', 'json', '--json-schema', json.dumps(schema),
                # --restricted (listed by 2.1.280 --help): no code-running tools or
                # WebFetch unless --tools names them, and no user/project/local
                # settings; --tools "" names none.  Checked via --help only.
                '--tools', '', '--restricted', '--strict-mcp-config', '--setting-sources', '', '--no-session-persistence',
                '--system-prompt', DECISION_SYSTEM]
        if model:
            argv += ['--model', model]
        if effort:
            argv += ['--effort', effort]
        return argv

    def _strongest_choice(self, context, cloud):
        """``(model, effort)`` for a context that asks for the strongest model, or None (the route model).

        Not on a cloud provider profile: the CLI's own catalogue does not describe that provider's models.
        """
        if not getattr(context, 'strongest', False) or self.strongest is None or cloud is not None:
            return None
        try:
            choice = self.strongest()
        except Exception:  # noqa: BLE001 - an unreadable catalogue leaves the route model
            return None
        if not choice or not valid_model_id(choice[0]) or (choice[1] is not None and not valid_effort(choice[1])):
            return None
        return tuple(choice)

    def _identity(self):
        return dict(provider=self.engine_id, engine=self.engine_id, model=self.model or '',
                    route=self.route_label, model_policy=self.model_policy)

    def _ask(self, context, kind, question, schema, valid, *, deadline=None):
        began = time.monotonic()
        started = self.now()
        identity = self._identity()
        self.last_failure = self.refused_model = ''
        # #469: ``answered_s`` - Still took a Codex answer at ``turn.completed`` without waiting for the exit.
        cli_timing = {'spawn_s': None, 'first_event_s': None, 'answered_s': None, 'exit_s': None}

        def observed(moment):
            if cli_timing[moment] is None:
                cli_timing[moment] = round(self.now() - started, 3)

        def done(outcome, data=None, confidence=None, failure='', diagnostics=None, sent=False, delivery=None,
                 usage=None):
            self.last_failure = failure
            return self._done(context, kind, outcome, data or {}, confidence or DecisionConfidence(**identity),
                              started, failure, diagnostics, sent=sent, timing=cli_timing, usage=usage,
                              delivery=delivery)

        if self.guard:
            blocked = self.guard()
            if blocked:
                return done(OUTCOME_UNAVAILABLE, failure=blocked)
        if context.is_cancelled():
            return done(OUTCOME_CANCELLED)
        rendered = context.render()
        if context.too_large(rendered):
            return done(OUTCOME_REJECTED)
        if self.engine_id == 'codex' and self.codex_disabled_features is None:
            return done(OUTCOME_UNAVAILABLE, failure='capability-unchecked')
        binary = self.execution.finder(CLI_BINARIES[self.engine_id])
        if not binary:
            return done(OUTCOME_UNAVAILABLE, failure='cli-not-found')
        # A CLI that takes the system prompt as its own flag does not get it again in the prompt.
        prompt = (('' if self.engine_id == 'claude-code' or self.engine_id in HEADLESS_JUDGMENT else DECISION_SYSTEM + '\n\n')
                  + f'Purpose: {context.purpose}\n{rendered}\n\n{question}\n\n'
                  'Reply with only one JSON object that matches the required schema.')
        root = self.execution.runtime_root
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        peer_root = getattr(context, 'peer_store_root', None)
        if peer_root is not None:
            self.execution.cleanup_stale_turns()
        # #469: not a context manager - an early answer leaves the CLI exiting in this
        # directory, so bounded_run's ``on_reaped`` removes it once the CLI is gone.
        folder = tempfile.mkdtemp(dir=root, prefix='turn-peer-decision-' if peer_root is not None else 'decision-')
        launched = False
        auth_scope = ExitStack()
        exec_auth = ExitStack()

        def reaped():
            exec_auth.close()
            shutil.rmtree(folder, ignore_errors=True)

        try:
            run_dir = Path(folder)
            schema_path = run_dir / 'decision-schema.json'
            schema_path.write_text(json.dumps(schema), encoding='utf-8')
            # #211: the Judgment AI runs on the engine's current cloud provider profile too.
            resolve = getattr(self.execution, 'cloud_profile', None)
            try:
                cloud = resolve(self.engine_id) if callable(resolve) else None
            except ExecutionError as exc:
                return done(OUTCOME_UNAVAILABLE, failure=exc.failure_class or 'cloud-not-configured')
            # The exact snapshot that launches must be the one the route was qualified on; a save
            # racing the guard above cannot let an earlier qualification authorize another account.
            if self.expected_cloud is not None and (cloud.identity() if cloud is not None else 'subscription') != self.expected_cloud:
                return done(OUTCOME_UNAVAILABLE, failure='requalification-needed')
            if cloud is not None:
                # The audit names the cloud provider, destination and profile revision (no values).
                identity.update(provider=cloud.provider, destination=cloud.destination(), cloud_profile=cloud.identity())
            if peer_root is not None:
                # #673 owner decision: peer-derived plans must never import
                # the owner's global CLI instructions either. No API fallback.
                if cloud is not None:
                    return done(OUTCOME_UNAVAILABLE, failure='peer-cloud-not-qualified')
                peer_interrupted = lambda: 'stopped' if context.is_cancelled() else None
                peer_deadline = time.monotonic() + min(self.timeout, context.timeout or self.timeout)
                qualified = self.execution.qualified_identity(self.engine_id, binary, peer_root, purpose='peer',
                    deadline=peer_deadline,
                    interrupted=peer_interrupted)
                if not qualified.get('qualified'):
                    return done(OUTCOME_UNAVAILABLE, failure='peer-launch-not-qualified')
            try:
                env = (auth_scope.enter_context(self.execution.peer_environment_scope(self.engine_id, binary, run_dir,
                           store_root=peer_root, work_id=context.work_id, interrupted=peer_interrupted,
                           deadline=peer_deadline)) if peer_root is not None else
                       self.execution.environment(self.engine_id, binary, run_dir, cloud=cloud) if cloud is not None
                       else self.execution.environment(self.engine_id, binary, run_dir))
            except ExecutionError as exc:
                return done(OUTCOME_UNAVAILABLE, failure=exc.reason or 'auth')
            if self.engine_id == 'claude-code':
                env = {**env, **CLAUDE_DECISION_ENV}
            choice = self._strongest_choice(context, cloud)
            if choice:
                identity.update(model=choice[0], model_policy='strongest')
            try:
                argv = self.argv(binary, prompt, schema_path, schema, cloud=cloud, choice=choice,
                    **({'disabled_features': qualified.get('disabled_features') or ()} if peer_root is not None else {}))
                if peer_root is not None:
                    if self.engine_id == 'codex':
                        argv[2:2] = ['-c', 'cli_auth_credentials_store="file"']
                    if self.execution._strict_binary_identity(self.engine_id, binary) != qualified.get('identity'):
                        return done(OUTCOME_UNAVAILABLE, failure='peer-binary-changed')
            except ExecutionError:
                # The strict launch refused the stored feature plan.
                return done(OUTCOME_UNAVAILABLE, failure='capability-unchecked')
            if cloud is not None:
                # The cloud cap is admitted before the Work's turn allowance, so a spent cap costs the
                # Work nothing; a spent cap launches nothing and falls back nowhere.
                try:
                    self.execution.admit_cloud(cloud)
                except ExecutionError as exc:
                    return done(OUTCOME_UNAVAILABLE, failure=exc.failure_class or 'cloud-budget')
            # Spend the allowance at dispatch. A fallback before the first write can reuse
            # the admission, while a refused strongest model spends another turn on retry.
            admitted = None

            def admit():
                nonlocal admitted
                if admitted is None:
                    admitted = context.admit()
                return admitted

            app_server = (self.app_server if self.engine_id == 'codex' and peer_root is None
                          and cloud is None and deadline is None else None)
            interrupted = None
            timeout = max(self.timeout, context.timeout) if getattr(context, 'timeout', None) else self.timeout
            if app_server is not None:
                deadline = began + timeout
                interrupted = lambda: 'stopped' if context.is_cancelled() else None
                model, effort = choice or (self.model, self.effort)

                def retry_route():
                    nonlocal admitted, model
                    admitted = None
                    LOG.warning('decision call: strongest model refused engine=%s purpose=%s; using the route model',
                                self.engine_id, context.purpose)
                    identity.update(model=self.model or '', model_policy=self.model_policy)
                    model = self.model
                    return model, self.effort

                try:
                    answer = app_server.run(binary, self.codex_disabled_features, self.app_server_route,
                                            run_dir, prompt, schema, deadline=deadline, interrupted=interrupted,
                                            admit=admit, model=model, effort=effort, observe=observed,
                                            retry=retry_route if choice else None)
                except AppServerError as exc:
                    if exc.code == 'stopped':
                        return done(OUTCOME_CANCELLED, failure=getattr(context, 'refused', None) or 'stopped', sent=exc.sent)
                    if exc.code == 'timeout':
                        return done(OUTCOME_TIMEOUT, failure='timeout', sent=exc.sent)
                    self.refused_model = (model or '') if exc.code == 'model-not-found' else unsupported_model(
                        self.engine_id, model, exc.detail)
                    return done(OUTCOME_UNAVAILABLE, failure=exc.failure, sent=exc.sent,
                                diagnostics={'exit_code': None, 'provider_status': exc.status,
                                             'error_source': 'provider-error' if exc.detail else 'none'},
                                delivery=DELIVERY_RECEIVED if exc.status is not None else DELIVERY_UNKNOWN)
                if answer is not None:
                    raw, usage = answer
                    return self._answer(done, identity, _json_object(raw), valid, usage=usage or None,
                                        delivery=DELIVERY_RECEIVED)
                cli_timing = dict.fromkeys(cli_timing)
                # Recheck exec admission after app-server setup could have raced a CLI or route update.
                blocked = self.guard() if self.guard else ''
                if blocked:
                    return done(OUTCOME_UNAVAILABLE, failure=blocked)
            if deadline is not None:
                interrupted = lambda: 'stopped' if context.is_cancelled() else None
                if deadline <= time.monotonic():
                    return done(OUTCOME_TIMEOUT, failure='timeout')
                if interrupted():
                    return done(OUTCOME_CANCELLED)
            if admitted is False:
                return done(OUTCOME_CANCELLED, failure=getattr(context, 'refused', None) or 'stopped')
            if self.engine_id == 'codex' and peer_root is None and cloud is None:
                auth_deadline = deadline if deadline is not None else time.monotonic() + timeout
                try:
                    exec_auth.enter_context(_peer_codex_auth_lock(
                        lambda: 'stopped' if context.is_cancelled() else None,
                        auth_deadline, shared=True, work_id=context.work_id))
                except ExecutionError as exc:
                    if exc.failure_class == 'stopped':
                        return done(OUTCOME_CANCELLED, failure='stopped')
                    return done(OUTCOME_TIMEOUT, failure='timeout')
            if not admit():
                # The Work refused the turn (cancelled or out of turns): the cloud call is given back.
                if cloud is not None:
                    try:self.execution.release_cloud(cloud)
                    except Exception:pass
                return done(OUTCOME_CANCELLED, failure=getattr(context, 'refused', None) or '')
            try:
                if deadline is not None:
                    timeout = deadline - time.monotonic()
                    if timeout <= 0:
                        return done(OUTCOME_TIMEOUT, failure='timeout')
                answer_seen = codex_answer_complete() if self.engine_id == 'codex' and peer_root is None else None

                def answered(line):
                    if answer_seen(line):
                        observed('answered_s')
                        return True
                    return False
                launched = True
                completed = bounded_run(self.execution.runner, argv, cwd=run_dir, env=env, timeout=timeout,
                                        on_spawn=lambda: observed('spawn_s'),
                                        on_line=lambda _line: observed('first_event_s'),
                                        on_exit=lambda: observed('exit_s'),
                                        answered=answered if answer_seen else None,
                                        **({'interrupted': peer_interrupted} if peer_root is not None else
                                           {'interrupted': interrupted} if interrupted is not None else {}),
                                        on_reaped=reaped if peer_root is None else None)
            except EngineInterrupted:
                if interrupted is None:
                    raise
                return done(OUTCOME_CANCELLED, failure='stopped', sent=cli_timing['spawn_s'] is not None)
            except subprocess.TimeoutExpired:
                return done(OUTCOME_TIMEOUT, failure='timeout', sent=True)
            except OSError:
                # An injected batch runner is observed at invocation time; an
                # OSError means it never actually started a process.
                cli_timing['spawn_s'] = None
                return done(OUTCOME_UNAVAILABLE, failure='start-failed')
        finally:
            # Peer judgments wait for process exit: persist rotated auth before
            # removing the copy, on every return/exception/cancellation path.
            auth_scope.close()
            if peer_root is not None or not launched:
                reaped()
        stdout = (completed.stdout or '')[-MAX_CLI_OUTPUT_BYTES:]
        stderr = getattr(completed, 'stderr', '') or ''
        reported = cli_metadata(self.engine_id, stdout)
        observed = reported.get('reported_model') or ''
        # #1745: the token counts the CLI itself reported for this call, kept as the API route's ``api_usage``.
        usage = reported.get('usage') or None
        identity_seen = DecisionConfidence(observed_model=observed, **identity)
        # #1425: received only when the output shows the model answered (``model_turn_observed``),
        # never on an init record or a model name alone.
        turn_seen = DELIVERY_RECEIVED if model_turn_observed(self.engine_id, stdout) else DELIVERY_UNKNOWN
        if completed.returncode != 0:
            status, reason = failure_details(self.engine_id, stdout, stderr)
            self.refused_model = unsupported_model(self.engine_id, (choice or (self.model,))[0], reason, stderr)
            # #1431: one classifier for every transport (#1421), not a copy that lags it.
            shared = classify_failure(self.engine_id, status, ' '.join((reason or '', stderr[-4000:])))[0]
            if shared in ('auth', 'usage-limit'):
                failure = shared
            elif (isinstance(status, int) and 400 <= status < 500) or '[claude-code:unrecognized_model]' in stderr:
                # Codex reports the provider's structured 4xx; Claude Code 2.1.x
                # tags an unknown/inaccessible --model on stderr (observed locally).
                # Includes a model this account/CLI refused.  Reported as a
                # refusal, never retried with another model.
                failure = 'request-rejected'
            else:
                failure = 'engine-failed'
            if choice and failure == 'request-rejected':
                # The catalogue lists a model, not what this account may use: the route model answers instead.
                LOG.warning('decision call: strongest model refused engine=%s purpose=%s; using the route model',
                            self.engine_id, context.purpose)
                context.strongest = False
                return self._ask(context, kind, question, schema, valid, deadline=deadline)
            diagnostics = self._failure_diagnostics(completed.returncode, status, stdout, stderr, env)
            # #819: structured fields only; the reason may quote the judged text, so it is neither logged nor kept.
            LOG.warning('decision call failed engine=%s kind=%s purpose=%s exit_code=%s class=%s status=%s '
                        'source=%s duration=%.1fs', self.engine_id, kind, context.purpose,
                        completed.returncode, failure, status, diagnostics['error_source'], self.now() - started)
            # A provider status the CLI reports is the provider's own response.
            return done(OUTCOME_UNAVAILABLE, confidence=identity_seen, failure=failure, diagnostics=diagnostics, sent=True, usage=usage,
                        delivery=DELIVERY_RECEIVED if isinstance(status, int) and not isinstance(status, bool) else turn_seen)
        return self._answer(done, identity, self._structured(stdout), valid, observed=observed,
                            usage=usage, delivery=turn_seen)

    def _answer(self, done, identity, data, valid, *, observed='', usage=None, delivery=None):
        if data is None:
            return done(OUTCOME_MALFORMED, confidence=DecisionConfidence(observed_model=observed, **identity),
                        failure='invalid-output', sent=True, delivery=delivery, usage=usage)
        confidence = DecisionConfidence(data.get('confidence') if isinstance(data, dict) else None,
                                        observed_model=observed, **identity)
        outcome = self._checked(data, confidence, valid)
        return done(outcome, data if outcome == OUTCOME_DECIDED else {}, confidence,
                    '' if outcome == OUTCOME_DECIDED else 'invalid-output', sent=True, delivery=DELIVERY_RECEIVED,
                    usage=usage)

    def _failure_diagnostics(self, exit_code, status, stdout, stderr, env):
        """#797: structured exit/status/source diagnostics for the audit and log.

        Provider and stderr text may quote owner input; neither is retained.
        Scrub carried credentials before inspecting the provider error source.
        """
        # #211: and every cloud provider credential the call carried (by its documented name).
        from .cloud_engines import PROVIDERS
        names = {'CLAUDE_CODE_OAUTH_TOKEN', *(name for provider in PROVIDERS.values() for name in provider.secrets)}
        values = [value for name, value in (env or {}).items()
                  if name in names and isinstance(value, str) and len(value) >= 8]

        def scrub(text):
            text = text or ''
            for value in values:
                text = text.replace(value, '[redacted]')
            return text
        stdout, stderr = scrub(stdout), scrub(stderr)
        source = ('provider-error' if failure_details(self.engine_id, stdout, '')[1]
                  else 'stderr' if stderr.strip() else 'none')
        return {'exit_code': exit_code, 'provider_status': status if isinstance(status, int) else None,
                'error_source': source}

    def _structured(self, stdout):
        """The CLI's structured answer as a dict, or None.

        Claude Code's ``json`` result record carries ``structured_output``
        when ``--json-schema`` is used (``result`` text as a fallback);
        Codex ``exec --json`` ends with the last ``agent_message`` whose text
        is the ``--output-schema`` answer.  Anything else is malformed.
        """
        if self.engine_id in HEADLESS_JUDGMENT:
            # One JSON object, printed over several lines.
            try:
                record = json.loads(stdout)
            except ValueError:
                return None
            answer = record.get(HEADLESS_JUDGMENT[self.engine_id]['answer']) if isinstance(record, dict) else None
            return answer if isinstance(answer, dict) else None
        lines = jsonl_lines(stdout)
        records = []
        for line in lines:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                records.append(value)
        if self.engine_id == 'claude-code':
            record = records[-1] if records else None
            if not isinstance(record, dict) or record.get('is_error') is True:
                return None
            if isinstance(record.get('structured_output'), dict):
                return record['structured_output']
            return _json_object(record.get('result'))
        for record in reversed(records):
            item = record.get('item')
            if isinstance(item, dict) and item.get('type') == 'agent_message':
                return _json_object(item.get('text'))
        return None


def _json_object(text):
    if not isinstance(text, str):
        return None
    text = text.strip()
    if text.startswith('```'):
        text = text.strip('`')
        text = text[text.find('{'):] if '{' in text else text
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# --- Jev (TypeSafe System One) ------------------------------------------------
JEV_ENDPOINT = 'https://api.typesafe.ai/v1/systemone'
#: #609: the official model listing (typesafe-sdk-js ``client.models.list()``:
#: ``GET /v1/models`` answering ``{"models": [{name, description,
#: release_date}]}``), same Bearer key as System One.
JEV_MODELS_ENDPOINT = 'https://api.typesafe.ai/v1/models'
JEV_DESTINATION = 'api.typesafe.ai'
#: The documented alias.  It moves with new releases, so the response's
#: versioned ``model`` is what provenance records as observed.
JEV_DEFAULT_MODEL = 'jev-latest'
#: Levels used to express a numeric Still scale as a Jev Score rubric
#: (the API accepts 2-10 ordered levels).
JEV_SCORE_LEVELS = 5
_QUESTION = 'q'


class JevDecisionEngine(DecisionEngine):
    """The contract over TypeSafe's documented System One HTTP API.

    ``credential`` returns the owner's TypeSafe API key or ``''``; with no
    key no request is made and every judgment is unavailable.  ``transport``
    defaults to the repository's bounded ``request_json`` (no redirects,
    size-limited, credential-free error text).

    Mapping at this boundary only:

    * ``judge`` -> one ``noul``; ``answer`` is ``noul >= 0.5`` and the
      reported probability is that of the chosen side.
    * ``choose`` -> one ``choice`` whose criteria are the declared candidates
      plus ``none-of-these``; Jev's own ``confidence`` is kept.
    * ``score`` -> one ``score`` over evenly spaced levels of the Still
      scale; the probability-weighted level is mapped back onto the scale.
    """

    route_label = ROUTE_JEV

    def __init__(self, credential, *, model=JEV_DEFAULT_MODEL, transport=request_json, timeout=20.0,
                 audit=None, now=time.time):
        self.credential, self.model, self.transport = credential, model or JEV_DEFAULT_MODEL, transport
        self.timeout, self.audit, self.now = timeout, audit, now
        self.last_failure = ''

    # -- contract -----------------------------------------------------------
    def judge(self, context, proposition):
        outcome, answer, confidence = self._ask(context, 'judge', {'type': 'noul', 'instructions': proposition},
                                                self._noul)
        value = answer.get('answer') if outcome == OUTCOME_DECIDED else None
        return BinaryDecision(outcome, value, confidence)

    def choose(self, context, candidates, question):
        options = [*dict.fromkeys(str(c) for c in candidates)]
        criteria = {option: None for option in options}
        criteria[NO_CANDIDATE] = 'None of the other options fits, or the answer is unclear.'
        outcome, answer, confidence = self._ask(
            context, 'choose', {'type': 'choice', 'instructions': question, 'criteria': criteria},
            lambda a: self._choice(a, [*options, NO_CANDIDATE]))
        return SelectionDecision(outcome, answer.get('choice'), candidates, confidence)

    def score(self, context, question, scale=(0, 1)):
        low, high = float(scale[0]), float(scale[1])
        step = (high - low) / (JEV_SCORE_LEVELS - 1)
        levels = [f'{low + index * step:g}' + (' (lowest)' if index == 0 else ' (highest)'
                                               if index == JEV_SCORE_LEVELS - 1 else '')
                  for index in range(JEV_SCORE_LEVELS)]
        outcome, answer, confidence = self._ask(
            context, 'score', {'type': 'score', 'instructions': question, 'criteria': levels},
            lambda a: self._score(a, low, step))
        return ScoreDecision(outcome, answer.get('score'), (low, high), confidence)

    # -- Jev answer shapes --------------------------------------------------
    @staticmethod
    def _number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    def _noul(self, answer):
        value = answer.get('noul')
        if answer.get('type') != 'noul' or not self._number(value) or not 0 <= value <= 1:
            return None
        yes = value >= 0.5
        return {'answer': yes}, (value if yes else 1 - value)

    def _choice(self, answer, options):
        choice, confidence = answer.get('choice'), answer.get('confidence')
        if answer.get('type') != 'choice' or choice not in options or not self._number(confidence) \
                or not 0 <= confidence <= 1:
            return None
        return {'choice': choice}, confidence

    def _score(self, answer, low, step):
        value, confidence = answer.get('score'), answer.get('confidence')
        if answer.get('type') != 'score' or not self._number(value) or not 0 <= value <= JEV_SCORE_LEVELS - 1 \
                or not self._number(confidence) or not 0 <= confidence <= 1:
            return None
        return {'score': round(low + value * step, 6)}, confidence

    # -- one request ----------------------------------------------------------
    def _ask(self, context, kind, question, parse):
        started = self.now()
        identity = dict(provider='typesafe', engine='jev', model=self.model, route=self.route_label)
        self.last_failure = ''

        def done(outcome, data=None, confidence=None, failure='', sent=False, delivery=None):
            confidence = confidence or DecisionConfidence(**identity)
            confidence.elapsed_seconds = round(self.now() - started, 3)
            confidence.sent = sent
            confidence.delivery = delivery if sent else DELIVERY_NOT_SENT
            self.last_failure = failure
            if self.audit:
                self.audit(audit_record(context, kind, outcome, data or {}, confidence, self.now(), failure))
            return outcome, data or {}, confidence

        key = self.credential() if self.credential else ''
        if not isinstance(key, str) or not key:
            return done(OUTCOME_UNAVAILABLE, failure='not-configured')
        if context.is_cancelled():
            return done(OUTCOME_CANCELLED)
        if context.too_large():
            return done(OUTCOME_REJECTED)
        body = {'state': {'purpose': context.purpose, **context.facts}, 'model': self.model,
                'questions': {_QUESTION: question}}
        if not context.admit():return done(OUTCOME_CANCELLED, failure=getattr(context, 'refused', None) or '')
        try:
            reply = self.transport(JEV_ENDPOINT, body, {'Authorization': 'Bearer ' + key}, self.timeout)
        except ProviderError as exc:
            delivery = delivery_of(exc)
            if exc.status == 'timeout':
                return done(OUTCOME_TIMEOUT, failure='timeout', sent=True, delivery=delivery)
            if exc.status in (401, 403):
                return done(OUTCOME_UNAVAILABLE, failure='auth', sent=True, delivery=delivery)
            if exc.status in (413, 422):
                return done(OUTCOME_REJECTED, failure='request-rejected', sent=True, delivery=delivery)
            if exc.status in (429, 529):
                return done(OUTCOME_UNAVAILABLE, failure='usage-limit', sent=True, delivery=delivery)
            return done(OUTCOME_UNAVAILABLE, failure='provider-error', sent=True, delivery=delivery)
        observed = reply.get('model') if isinstance(reply, dict) else None
        seen = DecisionConfidence(observed_model=observed[:120] if isinstance(observed, str) else '', **identity)
        answers = reply.get('answers') if isinstance(reply, dict) else None
        answer = answers.get(_QUESTION) if isinstance(answers, dict) else None
        parsed = parse(answer) if isinstance(answer, dict) else None
        if not parsed:
            return done(OUTCOME_MALFORMED, confidence=seen, failure='invalid-output', sent=True, delivery=DELIVERY_RECEIVED)
        data, probability = parsed
        seen.probability = probability
        return done(OUTCOME_DECIDED, data, seen, sent=True, delivery=DELIVERY_RECEIVED)


def cli_fingerprint(binary):
    """A local identity of the CLI binary Still would run (no subprocess).

    Used to invalidate a qualification when the engine changes: resolved
    path, size, nanosecond mtime, inode and device. ``''`` when absent.
    """
    if not binary:
        return ''
    try:
        path = os.path.realpath(binary)
        info = os.stat(path)
    except OSError:
        return ''
    return f'{path}|{info.st_size}|{info.st_mtime_ns}|{info.st_ino}|{info.st_dev}'
