# Development Governance — Contract-First Delivery

## Purpose

Still uses contract-first delivery with automated quality gates. It is designed to keep development fast, repeatable, and independent of a person manually exercising every feature or third-party service on every change.

## Incremental delivery

Follow [Incremental Delivery and Merge Handoff](incremental-delivery.en.md). Ship small useful increments; fix concrete defects in enabled behavior without turning each PR into an unbounded hardening program. Explicitly transfer deferred criteria to linked follow-ups; never relabel a known defect fixed or a partial checkpoint as the whole goal.

Implementation verification, GitHub integration and actual owner operation have separate states. External review/check/permission waits produce a bounded `integration_pending` receipt when safe work is exhausted, not an invented implementation failure, repeated preparation cycle, or false completion. Required checks still apply; escalated review applies only when the Development Constitution's material security/authority escalation criteria are met. Native auto-merge is optional and disabled auto-merge does not rule out normal merge. Neither this document nor the helper changes native repository settings.

## Execution status ownership

GitHub Issues, Pull Requests, merge state, and required Checks are authoritative for execution status. Planning and governance artifacts such as `delivery-plan.yaml`, `TASKS.md`, `docs/roadmap.md`, and ledgers express selected goals, sequencing, dependencies, authority, acceptance, durable decisions, and historical evidence; they are not a second database of GitHub status.

Do not create a follow-up commit or pull request solely to mirror an Issue/PR transition, merge SHA, or Check result into those files. Update them when their own plan or decision content changes—for example scope, ordering, dependency, authority, acceptance, milestone, activation, re-scope, blocker/disposition, or next-goal selection—or when an active contract explicitly requires substantive evidence that GitHub-native state cannot represent. Existing historical closeout rows remain valid historical evidence and need not be normalized.

## Method

The governance combines five complementary practices:

1. **Contract-first development.** Every capability defines its user outcome, boundary, inputs, outputs, failure states, data classification, and non-goals before implementation.
2. **Consumer-driven contract testing.** An Still adapter is tested against versioned fixtures and test doubles that represent the precise external request/response contract it consumes.
3. **Test-pyramid automation.** Most coverage is focused unit and component testing; a smaller set verifies local integration and end-to-end product flows. UI or manual broad-stack testing is never the default release gate.
4. **Continuous-integration quality gates.** Every pull request runs deterministic formatting, canonical-document existence, local-link, contract-fixture, and relevant automated tests before it can merge. Historical translations must link to their English canonical source; translation parity is not a merge gate.
5. **Reuse-first implementation selection.** Before non-trivial implementation introduces or replaces a component, abstraction, integration, dependency, or framework, perform the Existing Solutions Review of [C15](development-constitution.en.md#c15-reuse-first-adopt--adapt--build): look outside first (standards, standard-library/platform facilities, official/reference implementations, mature maintained OSS), then at existing Still code, which counts as reuse only when it already follows the external solution. Custom Build is the final option and requires a documented contract mismatch. The same review is required before a design, contract, architecture element, loop, component or framework adoption is proposed.

## Verification depth

This is the one home for how much to test (owner direction #612 in `Jongtae/agentos`, 2026-09-25; consolidated 2026-12-10, #1799). The [Goal Execution Contract](goal-execution-contract.en.md#verification-budget-and-stable-head-review) keeps the stable-head budget for review and remediation cycles.

- Normal development uses focused unit tests with injected model/tool transports, fake clocks and temporary stores. Add a small model-free integration test when a changed serializer, broker, process or resume boundary needs it; do not mock away that boundary. Reserve mutations and counterexamples for load-bearing authority, idempotency or reachability checks.
- On success report a short summary; inspect only the relevant failure diagnostics.
- No routine live-model requests, duplicate judge calls or per-answer model verification. Real-model checks are opt-in, change-triggered and explicitly budgeted: select the affected cases or profiles, not the whole matrix. A model, prompt or tool-description change, an unexplained model-dependent defect or a scoped quality claim can justify a small sample. Live samples run within the owner's subscription limits.
- The release procedure's re-run of affected owner flows on real models (#1212, [release procedure](release.en.md) step 3) is budgeted: selected scenarios only, once each.
- Missing live authorization does not prevent development closure; it prevents claims of unobserved live behavior. Relevant known regressions must still pass.

Before merging a change to authority, orders or stewardship, replay the latest recorded days on the [live twin](../evals/live_twin/README.md). The replay must have zero silently blocked effects.

### Concrete reuse

Reuse means naming the existing symbol or supported package API, the thin Still glue, and the duplicate implementation removed or avoided. Inspect only changed requirements/versions of prior reviews. New capability/step/result names in a design are conceptual mappings, not mandates to build new classes, stores or frameworks. Ownership of Grants, Memory and effects does not require owning commodity SDK internals. Dependency attack surface and actual runtime network authority are separate reviews; neither library installation nor model output grants authority. A custom Build needs a concrete unsupported contract after a small compatibility test, not preference or dependency count alone.

## Development completion rule

The [Goal Execution Contract](goal-execution-contract.en.md) defines how an active plan/issue becomes an executable goal, how it remains active or becomes blocked, and the audit required before completion.

A development increment is implementation-verified when its issue and pull request record:

- a documented contract and threat/data-boundary decision;
- versioned success, denial, timeout, malformed-response, and recovery fixtures where applicable;
- automated tests that exercise the product code against those fixtures or mocks;
- required repository checks passing in CI; and
- known limitations and the exact distinction between mock evidence and operating evidence.

Full iteration completion additionally requires normal merge, the required exact-PR-head validation, any substantive plan/governance update required because the plan itself changed, and an escalated review artifact only when the change crosses the Development Constitution's material security/authority escalation boundary. GitHub-native execution status does not require tracker/roadmap/ledger mirroring. Final completion alone is not a review trigger. A successful merge does not require re-running the same heavy suite on `main`; `main` receives a fast merged-tree integrity pass, while scheduled/manual full validation is the repository-wide backstop. An integration-pending session handoff is not full iteration completion. No person is required to perform a routine manual acceptance test, log in to a third-party provider, or create a provider token to complete a development iteration. The escalated (Codex) review, followed by the owner's merge, is reserved for material product/security boundary changes; it is not a recurring test gate.

## External integrations and agents

MCP servers, A2A peers, runtimes, OAuth providers, and external action APIs are implemented behind Still-owned adapters. Their development contracts must state allowed scopes, request and response schemas, timeouts, cancellation, idempotency, redaction, approval behavior, error mapping, and disconnect/recovery behavior.

Development uses local mock peers and fixtures only. It never requires live credentials, a live URL, a real provider account, or a real action. A mock must reject undeclared requests so an adapter cannot accidentally grow an unreviewed dependency.

## Operating-mode deployment

Production operating-mode deployment remains separately owner-authorized under its active deployment contract. The owner may also explicitly select a narrow experimental local smoke test before the entire long-term roadmap is complete. Such a test declares the exact revision, fresh data scope, provider/destination and budget approval; it is not production deployment, blanket private-data permission or retroactive acceptance of all capabilities. See the early-access runbook.

The deployed runtime must use automated startup and health checks, fail closed on missing or invalid configuration, redact secrets from evidence, and retain a machine-readable deployment report. An operating connection may be described as configured only when its automated health check succeeds. Mock evidence remains labelled as development evidence and never as proof that the external service is live.

## Governance controls

- One GitHub issue, a purpose-named `<type>/<issue>-<slug>` branch (Conventional Commits type such as `feat`, `fix`, `docs`, `refactor`, `test`, `chore`; never an AI-tool name), focused commits, and a PR are required for every iteration. Historical branch names with the `codex/` prefix remain valid records. The one current exception is a release branch, `release/<issue>-vX.Y.Z`, which the [release procedure](release.en.md) and its workflow require.
- CI blocks merge on failed automated gates; it does not wait for a person to carry out a routine live test. Owner decision 2026-10-23 (#234), replacing the 2026-10-08 focused-only amendment: the always-required exact-head `validate` check runs the fast structural/governance checks, the focused README/governance test set and the whole test suite on Linux, in parallel; since #1150 the suite, and the tests a text or release scope selects, run as three whole-file shards at once (`scripts/ci/test_shard.py`), and `validate` passes only when every shard and the integrity checks passed. Owner decision 2026-10-23 (#260): a pull request whose every changed path is repository text (`docs/`, Markdown, `delivery-plan.yaml`, issue templates) runs the test files that read repository text instead of the whole suite. Owner decision 2026-10-31 (#508): a pull request that only swaps release identifiers (a version, a date, a commit SHA or an archive SHA-256) in the release data the release workflow writes runs the release tests. Any other change, and every push to `main`, runs the whole suite (`scripts/ci/test_scope.py`, taken from the protected base revision). Contributors still run focused tests for the changed contracts while editing and record their commands, results and limits in the PR. The scheduled/manual `full-validate` workflow adds the macOS runs, including the real-WebKit classes that skip on Linux; macOS or real-WebKit evidence still needs a nightly or dispatched `full-validate`, and an active scope may require it on a final head. A cancelled run is not passing evidence.
- A `validate` run that fails on `main` is rerun once by `rerun-main` (#2361), which files each failed test as an issue whether or not the rerun passes. A pull request is never rerun by it. Close such an issue when its cause is fixed, not because a rerun passed.
- Every PR must carry a structured Existing Solutions Review. For non-trivial implementation this records external candidates (standards, platform, official SDKs, maintained OSS) first, then internal repository candidates and search evidence, and the final Adopt / Adapt / Build decision (#612). Adding a case to existing Still machinery is Build. `N/A` is allowed only with a concrete reason that no new component, abstraction, integration, dependency, or framework is introduced and no case is added to existing machinery. The required `validate` check rejects a missing or incomplete record. Write the PR body from [`.github/pull_request_template.md`](../.github/pull_request_template.md); the reuse decision and evidence usually carry over from the issue's own reuse section. `decision:` holds only `Adopt`, `Adapt`, `Build` or `N/A`, with the reasoning in the other fields. Before opening the PR, check the body locally with `python3 scripts/verify_reuse_review.py body.md` (or `PR_BODY="$(cat body.md)" python3 scripts/verify_reuse_review.py`), then open it with `gh pr create --body-file body.md`. `gh pr create --body` does not apply the template.
- A contract change requires its fixture and mock suite to change in the same PR. In the other direction, shipped behavior is described in its canonical contract no later than the PR that ships it (owner decision 2026-12-10, #1799). Research and design notes are not that contract; see the [research status ladder](research/README.md#status-ladder).
- New scopes, external writes, credentials, data classes, or recovery semantics require a contract and threat-model update before implementation.
- Tests must be deterministic, hermetic where possible, and safe to run without personal data or external credentials.
- A capability is described as *development-complete* only after its full declared development contract, merge, required CI, and requirement-to-evidence audit. Planning documents are updated only for substantive plan/decision changes, not to duplicate GitHub execution status. It is described as *operating-configured* only after the relevant automated health check succeeds. Use narrower implementation-verified or experimental-checkpoint labels where appropriate.

### Repository lifecycle invariants

- create the Issue and a matching purpose-named branch `<type>/<issue>-<slug>` (Conventional Commits type, e.g. `docs/1378-branch-naming`; not an AI-tool name) before changing implementation or documentation;
- use one worktree per concurrent session; never mutate the owner's main working copy from a session worktree;
- GitHub Issues/PRs/Checks own execution status; root `delivery-plan.yaml` owns current goal selection/order/scope/dependencies/authority;
- do not mirror GitHub status into roadmap/ledger/planning files unless their own plan/decision/evidence meaning changes;
- required CI/exact-head validation always applies; escalated review applies only for the Constitution's material security/authority escalation boundaries;
- English internal development documents are canonical; public README locale parity remains required;
- after merge, remove only your own worktree/branch and leave other sessions' worktrees alone.

### AgentPackage / runtime issue requirements

A package/runtime/distribution issue must explicitly state where applicable:

- exact package/runtime identity/revision or schema version;
- requested filesystem/data scopes;
- external network destinations;
- secrets/connector boundary;
- Memory read and write-candidate behavior;
- Event/background subscriptions;
- consequential actions and required approvals;
- budgets/timeouts/resources;
- install/update/rollback/uninstall semantics;
- supply-chain/signature/provenance evidence;
- negative tests for undeclared/excess authority;
- evidence class that will support completion.

Use the dedicated issue templates when available.

### Sources of the development sequence

This process borrows the Constitution/Specify/Plan/Tasks/Implement/Converge discipline associated with GitHub Spec Kit, relevant standards/context injection ideas associated with BuilderMethods Agent OS, and explicit role/state/authority/receipt patterns seen in Open Still-style governance. Those are development patterns only. Ruflo remains a possible product Runtime Adapter, not the repository governance system or Still kernel.

## Non-goals

This policy does not claim that mocks prove vendor availability, account entitlement, network reachability, or real-world provider behavior. It also does not allow undocumented external calls, arbitrary runtime installation, or bypassing approval and local-first data boundaries.

## AI-native community participation (GOV-CONTRIB-01)

The public [Contributing Guide](../.github/CONTRIBUTING.md), [Governance](../GOVERNANCE.md) and [AI Review Contract](governance/ai-contribution-review.en.md) describe role-specific AI assistance and contributor accountability. They do not replace this document's CI, risk-based review or exact-head verification. Independence depends on the human authorship relationship, not on running a second model; a Constitution-triggered escalated review is therefore a Codex review, recorded as such and not as independent review (#195). The [Release Policy](governance/release-policy.en.md) adds version/readiness/authorization decisions; merge and release remain separate. No mandatory paid model or AI resource profile is imposed.
