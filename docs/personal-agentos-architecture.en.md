# Still Architecture

## Status and purpose

Still is a personal agent installed on an owner-controlled machine. It keeps the owner's memory, open work, permissions and results while the AI and tools doing the work can change. This document defines those responsibility boundaries. It is not a list of shipped integrations or a claim that the proposed package ecosystem is complete.

Read [product status](product-status.en.md) for release coverage and observations, [the concepts](concepts/README.md) for the reasoning, and [contributor onboarding](contributor-onboarding.en.md) for development. The detailed contracts linked below define behavior within their scope. The v0.1 [core/package specification](core-primitives-agentpackage-v0.1.en.md) and its schemas retain their versioned authority; this edit does not migrate records.

This consolidation uses revision `99fad1598b75837cf4428cfa43ad810266e5dff7`. The [earlier architecture](https://github.com/Jongtae/Still/blob/99fad1598b75837cf4428cfa43ad810266e5dff7/docs/personal-agentos-architecture.en.md) preserves the original program chronology and design wording.

## Product identity

**The product is the continuing personal agent, not whichever model, CLI or framework currently performs a task.** Its state and authority must remain independent of those workers.

“Operating environment” or “Personal AgentOS” describes this persistent AI layer. Still does not replace macOS or Linux, control the host kernel, or make a compromised host trustworthy. Local installation alone is neither isolation proof nor a guarantee that inference happens locally.

Assistant/secretary work is a starting role, not an exclusive product domain. Research, purchasing and other professional lenses can use the same owner context and work records. A role does not grant professional status or permission to act. Coding harnesses and repository delivery automation build or assist Still; they are not its product identity.

The long-term distribution direction remains an owner-authoritative personal AI core with an open agent/capability ecosystem. A useful assistant and observable owner control come before marketplace scale. Package discovery, third-party execution and marketplace commerce must be described separately from capabilities already supported by current code.

## Architecture thesis

Separate what the owner retains from the workers that can be replaced, and separate semantic judgment from permission and result truth.

```text
owner request, correction or decision
                  |
        conversation / necessary input
                  |
        owner state and current authority
                  |
          judgment and execution
                  |
       bounded model / CLI / tool / peer
                  |
         recorded observations and result
                  |
       useful answer / retained artifact
```

The arrows are responsibility and information flow, not a request to build another set of services. A worker can propose a plan or result; it does not become the source of truth for Memory, Grants, Work transitions or external effects. A page and a conversation are views of that state, not competing lifecycle stores. Owner corrections must feed back into work rather than only changing the final wording.

| Responsibility | Canonical definition |
| --- | --- |
| Owner rights and limits | [Owner Control](owner-control-contract.en.md) |
| Durable facts, learning and correction | [Memory](engineering/contracts/memory.en.md) and [Current Context](current-context-contract.en.md) |
| Meaning, roles and mandates | [Professional Roles and Communication](professional-roles-and-communication-contract.en.md) |
| Semantic planning and qualification | [Decision Layer](decision-layer.en.md) |
| Invocation, effects, recovery and result truth | [Assistant Execution](assistant-execution-contract.en.md) |
| Connections, skills and peer delegation | [Connection and Delegation](connection-delegation-contract.en.md) |
| Conversation and collaboration | [Presence](presence-experience-contract.en.md) |
| Future package/distribution design | [Platform Foundation](agent-distribution-platform-foundation.en.md) and the versioned package specification |

## Kernel primitives

These ten terms distinguish responsibilities. They are not ten mandatory databases or ten newly implemented services.

### Owner

The human principal whose state and choices are protected: identity, preferences, policies and trusted configuration. A provider, package or marketplace does not become that principal.

### Context

Attributable information assembled for a particular Work. Its task scope, source and lifetime are distinct from durable Memory.

### Memory

Owner knowledge kept with provenance, stated/inferred status, currentness, replacement, retention and correction semantics. The owner's direct-save path and a third party's candidate path remain different.

### Artifact

A retained result, file or document with provenance and ownership independent of the worker that produced it. A link or success sentence without a usable result is not an Artifact completion claim.

### Capability

An ability understood at the policy boundary, distinct from the particular tool or runtime implementing it. Listing or describing an ability does not prove it is reachable or authorized on this installation.

### Runtime

A bounded execution environment or adapter: a model route, subscription CLI, local tool, connector or delegated runtime. Replacement changes the worker, not ownership of the retained state.

### Grant

Authority over a resource, action, scope, destination and applicable limits. A model, role, package declaration or event cannot issue itself a Grant.

### Work

The durable unit of requested work, with the applicable context, permissions, execution identity, budgets, approvals, outcome and recovery records. A user message and an external effect are not automatically the same Work state.

### Event

A recorded trigger or transition. It can lead to policy evaluation or Work creation; it is not permission to execute an action.

### Evidence

An attributable record of what was requested, attempted, observed and left unknown, including relevant identity, authority and result information. Product execution records and development validation have different scopes. Model prose is not an independent observation.

## Observable owner control

The six owner rights remain inspection (OC-01), data choice (OC-02), destination visibility/control (OC-03), bounded actions (OC-04), stop/revoke (OC-05), and retained/portable state across worker replacement (OC-06). The [control contract](owner-control-contract.en.md) supplies enforcement and acceptance requirements. This architecture does not turn those requirements into claims that every current path is fully hardened.

Apply the current action-specific policy, including the [pilot rules](secretary-agency-contract.en.md). Public reading, cart/session mutation, personal-data entry, sending, reservation and payment are different effect classes. Where approval is required, it must cover the actual target and parameters; a change invalidates non-covering approval. Connecting or logging in does not grant every action the service could technically perform. Neither every write nor every Memory writer has the same confirmation rule.

Stop/revoke prevents new unauthorized work and stale queued replay through the supported boundary. It does not undo a completed external action or establish that an in-flight remote action stopped. Preserve unknown outcomes and the no-duplicate-effect rule. Useful allowed work and effective denial of unauthorized work are joint acceptance requirements.

Receipts distinguish configured, launched and observed model/runtime identity; unknown telemetry stays unknown. Preserve redacted targets, destinations, permissions and effects without making hidden reasoning, secrets or unrestricted raw payloads a transparency requirement.

## Execution location and data limits

Local code can use a local model or an external model. In the latter case, permitted context is sent to the selected destination; local-first does not mean local-only. A remote connector or peer does not place the remote service's internals, retention or deletion under Still's control.

Disconnecting a connection, revoking a Grant, removing a package, forgetting a fact and deleting data have different scopes. Account for local copies, rebuildable indexes, retained artifacts, backups and unresolved remote copies. A replacement does not inherit new authority merely because the old worker had it. Removing a worker must not silently erase the owner's results.

## Context and Memory boundary

A Work uses authorized, attributable context. Conversation history is not automatically a set of durable owner facts. Keep temporary conditions, lasting facts, working methods and dated retrieval aids distinct under the [Memory contract](engineering/contracts/memory.en.md).

A third-party worker proposes a MemoryCandidate through its declared writer path. The owner's own AI uses the separately adopted direct-save and notice/undo rules. Neither case gives the external runtime ownership of the canonical store. Revoked or deleted sources must not be reintroduced through stale context or indexes. Permission to retrieve locally is not, by itself, permission for a new external destination.

### Facts and role interpretations

A sourced fact and a role's interpretation are different records. In a hypothetical account, total balance and immediately available funds can differ without contradicting one another. Match the account, measure, unit, scope, time and source before comparing values; retain a genuine source conflict rather than silently choosing the convenient number.

A spending plan and an investment analysis can use that same account record for different judgments. They must not overwrite the source fact or infer transaction authority from a professional role. The [ontology chapter](concepts/ontology-and-roles.ko.md) and roles contract explain the distinctions; these examples do not advertise a financial service.

## Capability and Runtime contract

One capability can have several runtime implementations, and a runtime can expose several capabilities. The versioned semantic boundary covers capability discovery/preparation/invocation/cancellation/health; Work creation, lease/checkpoint/report/transition; effective-Grant evaluation/escalation; and attributable Evidence/result output. These conceptual operations are not a claim that a universal public API already implements them all.

A runtime receives Work-scoped context and effective authority. It can request escalation or propose an output, not mint Grants, rewrite sealed history or self-certify an unobserved external result. Nested workers cannot exceed their parent's applicable authority. Result, Artifact and MemoryCandidate outputs retain provenance and cancellation/idempotency limits. A reroute needs covering destination, data and budget authority.

### Provider-independent decision layer

Model-backed semantic interpretation is the normal boundary for language, reference, relevance and planning. Exact security, protocol and effect invariants remain deterministic. Test doubles are not a semantic keyword fallback. Providers implement Still's interface; provider-specific names do not become kernel concepts.

An implemented optional adapter is not necessarily qualified for every operation. For example, a typed judgment route is not automatically an arbitrary-schema planner. The [Decision Layer](decision-layer.en.md) owns route activation, model selection, qualification and bounded fallback; this architecture does not repeat a dated model list.

### Ruflo's place

Ruflo remains a possible bounded delegated runtime, not a required component or an implemented-runtime claim. Its own agents and memory would remain runtime-local. Retained owner state and any candidate proposals stay under the same authority rules as other third-party execution.

## Local service code boundaries

The existing local implementation uses named modules rather than a new framework. The module descriptions below explain code responsibilities, not independent services to deploy.

| Boundary | Existing responsibility |
| --- | --- |
| `quickstart_service.AgentService` | Composition root for the store, connectors, orchestrators, surfaces and queue worker. |
| `preparations_service.PreparationsService` | Preparation scheduling, suggestions, watch results, proposals and management over the service's existing state, with forwarding service entry points; `preparations.Preparations` retains persistence. |
| `work_execution.WorkRun` | State carried between one Work's execution phases. |
| `work_executor.WorkExecutor` via `AgentService.work_executor` | Claim, route, prepare, execute, settle and finish/fail one Work, including judgment/budget settlement and post-work handling. The extraction does not create another state owner. |
| `memory_prompts.MemoryPrompts` via `AgentService.memory_prompts` | Memory candidate prompts, including binding, decisions and expiry, with service forwarding entry points over the same state and unchanged approval, delivery and recovery semantics, and `retract_saved`, the one exact undo of a direct save that asking and the records screen share (the #918 saved notices were retired by #962 after #955). |
| `settings_continuation.SettingsContinuation` via `AgentService.settings_continuation_service` | MCP setup and Settings prerequisite readiness/Work continuation over existing service state, with forwarding entry points and unchanged authority, approval, budget, recovery and transaction semantics. |
| `browser_signin.BrowserSignin` | Browser sign-in windows, provider sign-in records and exact step approvals, with forwarding service entry points over the same owner state. |
| `tunnel_sessions.TunnelSessions` via `AgentService.tunnel_sessions` | Phone input and remote login sessions over a temporary HTTPS tunnel, including sending and retiring their links, with forwarding service entry points over the same state. |
| `local_folder_authority.LocalFolderAuthority` via `AgentService.local_folder_authority` | Folder requests a parked Work makes, the owner's selection and exact grant on this computer, denial and resume, with forwarding service entry points and unchanged grant, transaction and recovery semantics. |
| `owner_model_upkeep.OwnerModelUpkeep` via `AgentService.owner_model_upkeep` | Owner-model upkeep (the nightly dream and its judgments) and the owner replay runs, with forwarding service entry points over the same state. |
| `steer_service.SteerService` via `AgentService.steer_service` | The owner's corrections to running Work (steer judgment, folding and notices) and side answers to an independent question while a Work runs, with forwarding service entry points. |
| `turn_records.TurnRecords` via `AgentService.turn_records` | Per-turn Work records: turn provenance, sent turns, attempt input, owner information references, worker and observed tools, with forwarding service entry points; secret redaction stays on the service. |
| `work_presence.WorkPresence` via `AgentService.work_presence` | Owner-facing presence of running Work: long-work acknowledgement, reactions, progress drafts, outcome presentation and reply controls, with forwarding service entry points. |
| `continuity.Continuity` via `AgentService.continuity` | Follow-up continuity (intent classification, follow-up candidates and context, focused-Work cancel), safe retries with their effect notes and failed-attempt reports, and plan previews, with forwarding service entry points and unchanged retry-refusal semantics. |
| `engine_setup.EngineSetup` via `AgentService.engine_setup` | Subscription CLI execution profile and isolation, engine login and credentials, onboarding, AI route and usage-limit recovery, and model save/probe/test, with forwarding service entry points. |
| `workspace_sources.WorkspaceSources` via `AgentService.workspace_sources` | File workspace roots and configuration, Chrome history settings, and the per-Work lookup-sources record and its legacy backfill, with forwarding service entry points and unchanged folder-grant checks. |
| `work_facts.WorkFacts` via `AgentService.work_facts` | Read-side facts about a Work (stop and budget, rule intents, goal and effect state, owner refusals and waits, planner and judgment history, linked Works), with forwarding service entry points. |
| `orchestration_steps.OrchestrationSteps` via `AgentService.orchestration_steps` | Effort timing, early Work plans, CLI attempt observation and evaluation, and one orchestration step; `work_orchestration` itself stays on the service. |
| `payment_authority.PaymentAuthority` via `AgentService.payment_authority` | Payment autonomy setting, standing delegations, the payment root of a Work, payment-autonomy authorization, receipts and closing notices, and scheduled payment refusals, with forwarding service entry points; `set_standing_delegation`, the only standing-delegation writer, stays on the service. |
| `continuation_offers.ContinuationOffers` via `AgentService.continuation_offers` | Queued action continuations, retiring unattended waits, resuming action Work, budget-continue offers and decisions, and read-checkpoint notes; `read_checkpoint_judgment` stays on the service. |
| `connector_authority.ConnectorAuthority` via `AgentService.connector_authority` | Connector input checks, approval-note lookup, configuration records, authority state and binding, effect claims, turn accounting and connector call records; `connector_permission` and `connector_approval_note` stay on the service. |
| `connector_handoffs.ConnectorHandoffs` via `AgentService.connector_handoffs` | Connector write and read needs, parking Work for a connector, superseding and settling handoffs, and resuming or denying connector and native Work. |
| `orchestrator` and `settings_orchestrator` | Typed work planning/evaluation and bound setting drafts on existing state. |
| `google_connections.GoogleConnections` | Google OAuth connection and saved-client lifecycle, revocation and status rows over the service's existing state, with forwarding service entry points. |
| `conversation_handoff` and `conversation_surface` | Contextual continuation and the shared owner pairing, ingestion, delivery and presence interface. |
| `telegram_delivery.TelegramDelivery` via `AgentService.telegram_delivery` | Telegram connection lifecycle, callback authorization and task-card/result helpers, receive-failure logging, and delivery coordination across the existing surfaces, with service forwarding entry points and no additional state owner. |
| `telegram_surface.TelegramSurface` | Telegram-specific ingestion, callbacks and delivery, with forwarding service entry points; it does not own a second store. |
| `conversation_projection` and `telegram_presence` | Truth-qualified owner-facing output and best-effort transient signals. |
| `telegram_store.TelegramStore` via `QuickStore.telegram` | Telegram tables in the owner's existing SQLite database, including send-state reads, notice cancellation and recovery task-card queries, preserving caller transaction participation and recovery boundaries. |

`SurfaceCapabilities` declares reactions, typing, live drafts, buttons and native stop. Core presentation follows capabilities rather than a named-channel branch. Existing adapters and terminal/browser entry points retain their actual support limits; [Presence](presence-experience-contract.en.md) and [onboarding](contributor-onboarding.en.md) provide the behavior and code map. Sharing a conversation boundary is not evidence that all surfaces support identical widgets.

## AgentPackage

**This section and the distribution sections below define an extension design, not a shipped arbitrary-code marketplace.** The full manifest and lifecycle rules live in the [v0.1 specification](core-primitives-agentpackage-v0.1.en.md) and [platform foundation](agent-distribution-platform-foundation.en.md).

A package declares identity/version, capabilities and runtime requirements, requested data/destinations and secret references, Memory/event behavior, budgets, approvals, artifact interfaces, dependencies, isolation, lifecycle and provenance. The declaration describes requested potential authority; effective authority is resolved for each Work. A declaration-only or instruction-only package must not be advertised as evidence of arbitrary executable support.

## Package lifecycle and authority

`downloaded != installed != enabled != connected != authorized-for-action`.

The designed lifecycle distinguishes discovery, inspection, verification, staging and health checks from installed-disabled state, separate enabling/connection/grants, execution, update/rollback, quarantine and removal. Installation and health checks grant no implicit owner-data, paid-provider or action authority.

An update that expands data, destinations, Memory behavior, background events, budget, dependency or effect scope needs new applicable review/approval. Failed health checks cannot activate; failed updates preserve or restore supported known-good state. Rollback cannot restore revoked authority. Disable/quarantine/removal revoke the package's authority while preserving owner results and Evidence under retention policy. Actual isolation needs implementation evidence, not merely a valid schema.

## Distribution plane

### Package Manager

Local exact-revision validation, staging, health, installation, enabling, update, rollback, quarantine and removal. It coordinates lifecycle without creating authority.

### Registry

Publisher namespace, immutable versions/digests, compatibility, signatures, provenance, advisories and revocation. It is not a store for private owner Context, Memory or Work.

### Marketplace / discovery

Discovery, ranking, reviews, curation and possible commerce. Use minimized capability descriptions rather than private owner prompts. Popularity, payment and ranking cannot override a revoked release, quarantine or the owner's policy.

### Trust is multidimensional

Identity, integrity, build provenance, policy checks, behavioral evidence, requested permissions, incident history and popularity answer different questions. A signature or installation count is not a safety result. A verification label must name what was checked.

## Compatibility and ecosystem strategy

Reuse supported formats and interfaces only where metadata, licensing, authority and lifecycle semantics can be mapped explicitly. Unknown hooks or hidden authority are refused or labelled unsupported/partial, not silently accepted. MCP and peer-agent compatibility are interfaces, not delegated ownership. The current [connection contract](connection-delegation-contract.en.md) defines actual connection and peer control levels separately from this future distribution design.

## Useful bootstrap/reference agents

Prioritize a capable assistant and reusable tools that complete useful work. Measure source-grounded outcomes, continuity, latency/friction and denial/recovery behavior before adding orchestration or more packages. A future reference package must use the same public authority boundary as another author's package; hidden privilege is not a successful demonstration.

The older Files/USE-01/OBS-01 program order is historical, not the current queue. A benchmark seed is not an executed result. [Default Agent Usefulness](default-agent-usefulness.en.md) retains its scoped acceptance requirements; [delivery-plan.yaml](../delivery-plan.yaml) and current issues govern selected work.

## Autonomous acquisition

The design distinguishes manual installation, recommendation, an exact owner-approved install plan, standing low-risk acquisition and a package requesting another capability through the core. The latter acquisition levels are not implied current scope. Acquisition and action authority remain independent. They cannot silently accept a new destination, terms, payment, permissions or a human-only authentication step.

## Durable state versus replaceable workers

Retain the supported owner identity/policy, Context/Memory, permissions and connection references, open Work, results and provenance, approval/effect/recovery records and exact package/capability bindings. Models, CLIs, tools, connectors and experience surfaces are replaceable workers or views.

Portability must preserve meaning and ongoing-work limits, not just export bytes. Credentials, sessions and grants excluded from an export must be reconnected or separately authorized; an import is not permission to replay old work. Backups and rebuildable indexes have their own retention and integrity rules.

## Services and development harness

Research, files, communication and scheduling share owner state and authority rather than becoming independent agent silos. The current file-workspace evidence supports its own scope, not every future service.

Repository issues, branches, PRs, CI and handoff procedures are development infrastructure. They do not demonstrate an end-user agent running autonomously. Governance patterns are not mandatory runtime frameworks.

## Current implementation boundary

Read [product status](product-status.en.md), the [release manifest](release-manifest.json), named tests and dated operating observations together. The current code, a published build and a successful live task are different claims. Platform diagrams, schemas and catalogue entries do not erase this distinction.

The prior account of FILE-WORKSPACE-01, D-AP-01, DOGFOOD-01 and the unactivated USE-01 sequence is preserved in the [pinned architecture](https://github.com/Jongtae/Still/blob/99fad1598b75837cf4428cfa43ad810266e5dff7/docs/personal-agentos-architecture.en.md#current-implementation-boundary). It describes those historical scopes, not today's activation or support status. No deferred program is reopened by this consolidation.

## Design invariants

Owner state and authority remain independent of workers. Installation is not action authorization. Local-first is not local-only. Nested execution remains bounded. Memory writers retain their different dispositions. Outcome and recovery records survive supported replacement without duplicate effects. Evidence is attributable and truthful about uncertainty. Trust signals remain distinct. Useful permitted work and real enforcement must both be demonstrated.

These invariants refine acceptance without silently widening a runtime, changing a schema version or migrating a stored record. Refer to the responsible contract for exact limits rather than copying a second mutable policy here.

## Professional lenses across the owner-centered architecture (design direction)

Compose sourced world facts, relevant domain concepts, professional standards, owner context and a scoped mandate before deciding on execution. Role/ontology explains meaning; mandate describes objectives and constraints; Grant/approval controls what may actually happen. Skills supply expertise without becoming a domain-specific kernel router. Presence carries meaningful feedback and owner corrections throughout the work. This is a design direction with separately evidenced implementation, not a claim that every professional role is shipped.

<a id="current-execution-refinement"></a>
The historical execution refinement is now read through the current [execution](assistant-execution-contract.en.md) and [delivery/ownership](assistant-execution-delivery.en.md) contracts. Capability parity requires actual qualified invocations, not matching declarations or prompts.



## Technology ownership

Owner decision 2026-12-10 (D4 on [#1799](https://github.com/Jongtae/Still/issues/1799)). Implementation choices use C15's Adopt / Adapt / Build. Separately, each layer has a semantic and policy owner: Still owns the meaning and the policy even where it adopts the code (C15, last paragraph). This table records today's choices; it changes no implementation.

| Layer | Meaning and policy | Implementation (C15) | Status |
| --- | --- | --- | --- |
| The work itself: search, browse, write | the owner's AI (C16) | Adopt: Codex, Claude Code, configured model APIs | Shipped |
| Agent identity and continuity | Still | Build (thin): a presentation rule in the [Presence contract](presence-experience-contract.en.md); no identity store | Partial |
| Owner goals and intent | Still | Build: owner roots and per-Work goal verdicts (C17, #1703) | Shipped; durable goal state is research |
| Memory and belief validity | Still | Build on stdlib `sqlite3`; Adapt `portable-memory` for interchange ([Memory contract](engineering/contracts/memory.en.md)) | Shipped, including premise changes (#1785) |
| Decision validity | Still | Build: declared premises and a validity state on line decisions ([#1796](https://github.com/Jongtae/Still/issues/1796), PR #1802) | Shipped; adopted in the [Secretary Agency Contract](secretary-agency-contract.en.md#decisions-declared-premises-and-validity-1796) |
| Authority and delegation | Still | Build; Adopt `oauthlib` for OAuth | Shipped |
| Work and external effects | Still | Build on stdlib `sqlite3` (receipt pattern, [recovery matrix](recovery-matrix.en.md)) | Shipped, including linked compensation ([Owner Control](owner-control-contract.en.md#effects-and-approvals), #1793) |
| Evidence and truthful outcomes | Still | Build | Shipped |
| Presence | Still | Build; Adopt terminal and chat transports (`rich`, `prompt_toolkit`, `slack_sdk`, `httpx2`) | Shipped |
| Adaptive deliberation | Still (orchestration, C16) | Build (thin): the plan chooses worker, model and effort | Depth control is research (#1788) |
| Agent protocols: MCP, ACP, A2A | the protocol; Still keeps policy | Adapt: `mcp`, `agent-client-protocol`, `a2a-sdk` behind Still adapters | Shipped |
| Model API transport | the provider | Build: `urllib` clients in `providers.py`; official SDKs and `httpx` are candidates for a reuse audit | Shipped |

## Product invariants

Moved here unchanged in meaning from `AGENTS.md` (owner decision 2026-12-10, [#1799](https://github.com/Jongtae/Still/issues/1799)), so each rule has one home. Bare issue numbers below keep the meaning they had there; numbers from before the 2026-10-17 import are `Jongtae/agentos` issues.

### Product priority

Still is a local-first, owner-installed personal AI operating environment for one person. Its long-term product contract is **Personal AI Kernel + Agent Distribution Platform**. The product owns durable personal state and policy across conversations, packages and engine changes: Context/Memory authority, owner material/workspace, Grants, approvals, Work/Event state, Artifacts, Evidence, recovery, and capability/runtime boundaries.

A connected Codex, Claude Code, model provider, local model, MCP server, AgentPackage, or delegated runtime such as Ruflo is a bounded worker/capability, not the owner of that state. See the canonical [Still Architecture](personal-agentos-architecture.en.md) and [Agent Distribution Platform Foundation](agent-distribution-platform-foundation.en.md). For owner-facing conversation, recovery, Settings, model-route and contextual capability-handoff work, also follow the canonical [Presence Experience Contract](presence-experience-contract.en.md), grounded in the preserved [2026-09-23 Presence research](research/presence-and-settings-ux.ko.md).

The repository's issue/branch/PR workflow, Goal Execution Contract, CI, delivery heartbeat, and state-driven implementer/reviewer handoff are **development infrastructure used to build Still**. Do not treat those repository mechanics as an end-user Still feature, an OS runtime dependency, or evidence of live autonomous product operation. A coding harness may be a service or development aid; it is not the product identity.

The first usable product slice is owner files and folders as the material foundation with conversation/work as the experience. The active top-level goal is recorded only in `delivery-plan.yaml` `next_goal`.

Every active task must advance one or more durable outcomes:

- owner-controlled memory, context, tools, packages, permissions and approvals;
- transparent execution evidence and recoverable failures;
- lower setup and operating burden without broad host access;
- preserve owner originals while creating reusable, portable Artifacts;
- keep personal state independent of replaceable models/agents/runtimes;
- allow reviewed third-party capabilities to be installed/updated/removed without implicit authority expansion;
- make external data destinations and consequential actions explicit;
- preserve truthful evidence boundaries between design, fixture, local operation and live external operation;
- complete useful research/file/continuity tasks with accurate, substantive outputs and less unnecessary owner work.

Do not expand Kubernetes, appliance, cosmetic task-card/UI work, marketplace commerce, or infrastructure complexity unless an explicitly activated goal shows how it advances these outcomes.

### Useful outcomes and observable owner control

Follow [Owner Control Contract](owner-control-contract.en.md) and [Default Agent Usefulness](default-agent-usefulness.en.md) for relevant successor work. These requirements do not themselves activate product implementation.

- Few bundles is acceptable; intentionally weak basic functionality is not. Start with a capable default assistant and reliable tools, then justify extra agents/frameworks by task evidence.
- Measure actual task outcomes: source-supported comparisons, substantive artifacts, unchanged originals, successful restart/reuse, and relevant denied unauthorized attempts. Schema counts, test counts, reassuring prose and a file's mere existence are not usefulness scores.
- The 24-case evaluation seed and its static tests are specification evidence only. A runnable evaluator, repeated trials and calibrated outcome graders are separately required before reporting agent performance.
- Progress and action receipts must derive from observed Work/broker/tool events. Separate requested, observed, failed and unknown states. Never invent an ETA, tool execution, model identity or successful external effect.
- Owner-inspectable redacted parameters/destinations/approval/effects do not require hidden reasoning, raw system prompts, secrets or unrestricted payload logging. Apply redaction and retention before persistence and export. Redaction means stored secret values and credential shapes (#817, C17): the owner's own data, paths and error reasons reach the owner and the owner's AI as they are, while exports and agent-to-agent payloads still mask paths.
- A public read, cart/hold mutation, identity entry, reservation, send and payment are different effects. Default research does not authorize checkout/cart actions. Parameter or authority changes invalidate non-covering approval.
- Private-document transmission/search guards were removed for the pilot by owner decision on 2026-09-28 (#826) and replaced by each Work's information-use audit. Folder grants and owner scope still bound every read. Since #817 (2026-11-14) the configured direct-API model reads the owner's documents without a separate consent, public page reads take any public address (local and private destinations refused, redirects rechecked, addresses carrying a stored secret or credential shape refused on every hop), and the outbound-versus-Memory comparison is computed when the information-use view opens, labelled as a later comparison. Review precise data/egress semantics before widening any other boundary; utility is not authority to remove a safety boundary.
- Local install is not local-only processing. Remote connectors do not place remote services under local control. Disconnect, revoke, remove and forget/delete have different scopes.
- Escalated review is a risk-based escalation mechanism, not a default product-change gate. Require it when a change materially alters owner authority, security/privacy boundaries, consequential-action approval semantics, sandbox/isolation, private-data egress, package/supply-chain trust, canonical owner-state ownership, or weakens a declared safety invariant. Routine product-facing changes use the normal acceptance/evidence audit and required CI. Existing historical areas need re-audit only when a concrete dependency or contradiction requires it.

### Pilot posture and no scenario-specific code

**Pilot posture.** One owner, own machine, own accounts. Enforced at request time: secrets never enter a model prompt, log or Evidence; payment needs per-action owner approval by default; an owner-turned-on payment autonomy mode replaces it while on (#662). Order and payment authority comes only from an owner root, an owner command or an owner standing delegation; work Still or the owner's AI creates acts with its root's authority, and work Still starts on its own pays only under a standing delegation that covers it (C17, #1703). Per-request sensitivity judgments, re-asks, per-provider gating and the "no cart authority" rule are removed from the request path and deferred to a separately activated hardening program. Owner decision 2026-09-28 (#826): the separation between private reads and web search (census class g) is removed; instead each Work shows an information-use audit of which owner information it used and where it went. Folder grants, owner scope, secrets, default per-action payment approval (replaced by owner-enabled payment autonomy while on), no replay and Memory authority are unchanged.

**No scenario-specific code.** Probes (book → cart, calendar reminder, lunch with allergies, one held-out) are observation windows, not completion criteria. Decision/runtime code must not branch on a named site, provider or question category; every PR states whether it generalizes the loop or only makes a probe pass. A skill package may carry site know-how as content (#974); core code still never branches on it. Skill content written to make one probe pass is rejected like such code.

**Pages.** Management happens in conversation; pages exist only for results that text cannot carry and inputs that conversation cannot safely carry (#880, Presence Experience Contract, *Pages*). Merged owner-directed follow-ups are regression inputs.

### Current context

For single-owner current-state work, read the [Current context contract](current-context-contract.en.md) and the [Implementer playbook](current-context-implementation.en.md). Source-time, retention, inference/disclosure defaults and migration/test details are canonical there. No extra evaluator or per-tick model calls. A graph store is no longer ruled out (owner decision 2026-12-10, [#1781](https://github.com/Jongtae/Still/issues/1781)); proposing one follows C15.

### Product and package invariants

#### Owner state

Still remains authoritative for Owner, Context, canonical Memory, Artifact ownership/provenance, Capability/Runtime registration, Grants, Work, Event and Evidence. A package/runtime/marketplace may request or describe authority but cannot grant itself authority.

#### File workspace

File-workspace changes preserve this boundary: connected reference folders are read-only by default; managed-workspace writes stay inside explicit owner scope; originals, derived material, drafts and final records remain distinguishable; rebuildable indexes stay separate from durable task/approval/evidence/recovery/auth state. A broad folder such as the home folder is granted as a read folder only after the owner's confirmation in Settings on this computer; a folder a Work asks for and the result folder are never broad, and credential and system locations are always refused (#817). A folder grant never implies arbitrary shell execution, overwrite/delete/bulk-move, or external transmission.

#### AgentPackage lifecycle

For package/distribution work:

`downloaded != installed != enabled != connected != authorized-for-action`.

- installing/updating/discovering a package never issues or widens a Grant;
- exact package/runtime revision and digest are attributable where applicable;
- permission, owner-data scope, network destination, Memory behavior, Event/background behavior, budgets and consequential-action deltas are reviewed on updates;
- failed health checks do not activate a package;
- failed updates define a known-good rollback/recovery path where supported;
- disable/quarantine/uninstall revokes package-scoped active authority while preserving owner Artifacts and retained Evidence according to policy;
- package/runtime-local memory is not canonical owner Memory; third-party durable writes are MemoryCandidates by default;
- package signatures/provenance establish identity/integrity, not behavioral safety;
- Registry/Marketplace popularity or review scores never create execution authority.

#### Runtime adapters

Runtimes receive Work-scoped Context and effective Grants only. A Runtime may request escalation but cannot mint/widen a Grant, directly mutate canonical Memory, rewrite sealed Evidence, or declare final completion without Still validation. Nested agent/tool authority is a subset of the parent Work authority.

### Truthfulness and safety

The canonical process is [development governance](development-governance.en.md) plus this Constitution. Older Master Plan contracts continue to govern their historical scopes; successor Agent Distribution Platform work uses its newly activated contract when selected.

- Tests, mocks, schema validation, connection checks, local operating observations and live external observations are different evidence classes and must be named separately.
- Still retains ownership of personal state when an external execution engine, AgentPackage or delegated framework is selected.
- The owner's machine is the owner's ([Constitution C17](development-constitution.en.md), owner decision 2026-11-14, [#817](https://github.com/Jongtae/Still/issues/817)). The owner's chosen AI works with what the owner connected and granted; a restriction on the owner's own data or request exists only for a credential or secret leaving to a party the owner did not choose, money or another irreversible external effect without the owner's approval or standing autonomy setting, or outside text being taken as the owner's instruction. A new restriction names which of the three it serves and what it costs.
- Disclosure to a remote configured AI is owner-authorized and is still reported as a fact: the information-use record names the actual recipient and route.
- Each owner's state stays separate from other owners' runtimes, and the worker CLI and code-run sandboxes keep their limits. Packages, connectors, delegated runtimes and other people's agents receive only declared Still tools/Grants (C4); do not give them arbitrary shell access, unapproved folders, host mounts, Docker socket access, external writes or broad network access without a dedicated authority/threat design and acceptance suite.
- Context capture is opt-in and local-first. What the owner saves reaches the owner's chosen AI as written; stored secret values are kept out of text. Context is shared with any other party only under current policy.
- Registry/Marketplace/discovery requests must not leak raw private owner Context when structured/minimised capability metadata is sufficient.
- The managed control plane must not persist message bodies, personal history, documents, tool payloads, provider credentials or Telegram bot tokens unless a separately reviewed product contract explicitly changes that boundary.
- Secrets are referenced/mediated, not embedded in package manifests, logs or Evidence.
- Never claim a Codex/Claude/Ruflo/MCP/Registry/Marketplace/package/connector path works merely because its manifest, adapter, mock or fixture exists. The exact operating path must be configured and observed before making that claim.
- Historical closed/deferred contracts remain evidence of their original scope. Add successor references instead of retroactively widening them.

[Documentation map](README.md)
