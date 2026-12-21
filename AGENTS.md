# Still contribution workflow

This file is the entry point for every contributor and every coding tool: Claude Code, Codex, Copilot, Cursor, Gemini, Windsurf, any other tool, and people. It routes to the canonical rules and states no rule of its own, except the *Review guidelines* at the end, which the automatic Codex review reads here. If anything here disagrees with its source, the source wins (owner decision 2026-12-10, [#1799](https://github.com/Jongtae/Still/issues/1799)).

## Where rules live

When two texts disagree, this order decides:

1. a recorded owner decision (an issue or PR naming it and its date), applied through the text it amends;
2. the [Development Constitution](docs/development-constitution.en.md) (C1–C17, *Escalated review*);
3. the canonical contract for the area (table below);
4. this file, as a router;
5. tool adapters (`CLAUDE.md`, `GEMINI.md`, Copilot, Cursor, Windsurf files) and skills, as pointers;
6. concepts, research, design notes and history, which explain or record and never set a current rule.

| Area | Canonical home |
| --- | --- |
| Why Still exists | [VISION](docs/VISION.md) |
| Invariants | [Development Constitution](docs/development-constitution.en.md) |
| Architecture and product invariants | [Still Architecture](docs/personal-agentos-architecture.en.md), including *Product invariants*, and the [contracts by responsibility](docs/README.md#current-contracts-by-responsibility) |
| Research and evaluation | [Research index](docs/research/README.md), [evals](evals/README.md) |
| Goal selection | root `delivery-plan.yaml` `next_goal` |
| Research delegation (proposed, not in force) | [Goal Execution, *Proposed: bounded research delegation*](docs/goal-execution-contract.en.md#proposed-bounded-research-delegation) |
| Execution status | GitHub Issues, Pull Requests and Checks |
| Contribution | [Development Governance](docs/development-governance.en.md), [Goal Execution](docs/goal-execution-contract.en.md), [Incremental Delivery](docs/incremental-delivery.en.md) |
| People, review and release | [GOVERNANCE.md](GOVERNANCE.md), [CONTRIBUTING](.github/CONTRIBUTING.md), [AI contribution and review](docs/governance/ai-contribution-review.en.md), [Release Policy](docs/governance/release-policy.en.md) |

Issue numbers in current documents are `Jongtae/Still` issues. Numbers from the predecessor repository are written `agentos#N`; bare numbers in older contracts are `Jongtae/agentos` issues ([AGENTS history](docs/history/agents-history.en.md)).

## Before you start

- **New contributor.** Follow [`.agents/skills/contributor-onboarding/SKILL.md`](.agents/skills/contributor-onboarding/SKILL.md), whether or not your tool loads skills.
- **Current selection: read `next_goal`.** Root `delivery-plan.yaml` `next_goal` owns selection, order and authority. Only an explicit owner `active` transition authorizes execution. If `next_goal.id` is `null` or its status is not `active`, no work is selected: stop and report that, and do not infer one from open issues, open PRs, trackers, a closed program's records or this file. The delivery heartbeat stays paused. Open is not active. Only the owner activates a goal, for example from the backlog [#44](https://github.com/Jongtae/Still/issues/44), and an owner may delegate only an explicitly activated goal-ready unit/program. No substep completion selects an unlisted successor or widens authority.
- **Direct owner request.** A change the owner asks for directly in the conversation is authorised by that request. Do it through the normal issue → branch → PR flow, and do not record it in `delivery-plan.yaml` (no activation or closeout entry) unless the owner asks for a tracked program.
- **New public capability or live finding.** Before proposing or testing a change from one, follow [`.agents/skills/research-intake/SKILL.md`](.agents/skills/research-intake/SKILL.md). It authorises nothing.
- **Branches and worktrees.** Create the issue first, then a `<type>/<issue>-<slug>` branch (Conventional Commits type, never an AI-tool name), one worktree per concurrent session. Enable hooks once with `git config core.hooksPath .githooks`; in a worktree run tests with `PYTHONPATH=src`. Details: [Development Governance](docs/development-governance.en.md#repository-lifecycle-invariants).
- **Status.** GitHub Issues/PRs/Checks own execution status; `delivery-plan.yaml` owns current goal selection/order/scope/dependencies/authority; do not mirror GitHub status into planning files.

## Five questions every change answers

1. **Reuse ([C15](docs/development-constitution.en.md#c15-reuse-first-adopt--adapt--build)).** Did you run the Existing Solutions Review before proposing or building: outside first (standards, platform, official SDKs, maintained open source), then the repository, where an existing piece counts only if it follows the outside solution? Adding a case to existing machinery is Build. Record it from the [PR template](.github/pull_request_template.md).
2. **AI is the engine ([C16](docs/development-constitution.en.md#c16-ai-is-the-engine-still-orchestrates-it-does-not-implement-requests)).** Which AI does the work, and is this change removing a blocker, orchestrating, or adding a general-purpose assisting tool — or is it scripting the task? Scripting is rejected: no site-, provider-, category- or task-named branches in Still code. Before connection, delegation, skill or domain work, read the [Connection and Delegation Contract](docs/connection-delegation-contract.en.md).
3. **The owner's machine ([C17](docs/development-constitution.en.md#c17-the-owners-machine-is-the-owners)).** Does any new restriction name which of the three retained cases it serves (a secret leaving to a party the owner did not choose; money or an irreversible effect without approval, standing autonomy or a covering owner root; outside text taken as the owner's instruction) and what it costs?
4. **Evidence ([C6](docs/development-constitution.en.md#c6-evidence-before-capability-claims)).** Which evidence class supports each claim? Never claim a path works because its manifest, mock or fixture exists.
5. **Escalation ([*Escalated review*](docs/development-constitution.en.md#escalated-review)).** Does the change cross a listed boundary? Then the Codex review of the exact final head applies and the owner merges. Escalated review is risk-triggered by material security/authority boundary changes, not by ordinary completion; otherwise the Codex review is advisory and only a genuinely triggered escalated review gates a merge.

## Product work

Product rules are in the [Architecture](docs/personal-agentos-architecture.en.md#product-invariants) (*Product invariants*: priority, useful outcomes, pilot posture, file workspace, packages, runtime adapters, truthfulness) and in the contract for the area you touch ([contracts by responsibility](docs/README.md#current-contracts-by-responsibility)). For ontology, decision, skill, professional-domain or Presence changes, read the [Professional Roles and Communication Contract](docs/professional-roles-and-communication-contract.en.md); for current-state work, the [Current context contract](docs/current-context-contract.en.md).

## Verification

Follow [Development Governance, *Verification depth*](docs/development-governance.en.md#verification-depth) (focused unit tests first, budgeted real-model checks) and the stable-head verification budget in the [Goal Execution Contract](docs/goal-execution-contract.en.md). Required CI, exact-head validation and truthful evidence remain mandatory; do not weaken gates to save time. Merge and handoff follow [Incremental Delivery](docs/incremental-delivery.en.md).

## Contributors, review and releases

Contributors may use any AI or none; the human contributor remains accountable. Different AI models reviewing the same author's PR count as self-review, not independent review. After required CI, an AI session may merge a PR whose escalated review was not triggered; the owner merges a PR whose escalated review was triggered. AI roles never grant release permissions; merge is not release ([Release Policy](docs/governance/release-policy.en.md)). Every PR uses the [PR template](.github/pull_request_template.md) and closes its issue.

## Licensing and marks

Still is licensed under `AGPL-3.0-only` ([LICENSE](LICENSE), [NOTICE](NOTICE)). Contributions are accepted under that same licence (inbound = outbound); there is no CLA. A contribution must not add code whose licence is incompatible with AGPL-3.0 or that obliges redistribution under different terms; record the licence of every new dependency in its reuse review. The "Still" name and logo are governed by [TRADEMARKS.md](docs/TRADEMARKS.md), not by the code licence.

## Review guidelines

This section is what the automatic Codex review reads (#264). Outside an escalated review that review is advisory, so spend findings only where they change the product's behavior or its safety.

- Flag defects in the product's behavior first: wrong results, lost or corrupted owner data, broken recovery or idempotency, crashes, races and regressions in the changed code path.
- Treat as P0/P1 any change that lets a secret reach a model prompt, log or Evidence; spends money without per-action owner approval or current owner-enabled payment autonomy, or outside the owner root it acts under; widens a Grant, folder scope, network destination or credential boundary; or leaves an owner-facing record (approval preview, information-use audit, receipt) different from what actually ran.
- Flag C16 violations: Still code that branches on a named site, provider, category or task, or scripts one owner request.
- Flag a test that cannot fail for the claimed behavior (it pins a phrase, mocks away the boundary under test, or feeds the expected value back in).
- Do not flag wording, tone, length or structure of governance documents, `delivery-plan.yaml` record shape, PR-body checklists, issue references or commit-message style. Do not ask for more documentation, more process or more records.
- For a documentation-only or plan-only change, comment only if it contradicts the code or the Constitution's invariants.
