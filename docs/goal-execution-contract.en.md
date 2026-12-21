# Goal Execution Contract

## Assistant execution closeout refinement — #612

For #600, the [execution contract](assistant-execution-contract.en.md) and [delivery policy](assistant-execution-delivery.en.md) apply unit-test-first, risk-proportionate verification. This owner amendment replaces the blanket baseline/mutation/trace bundles, repeated all-profile model trials and fixed score in #602 and older linked planning prose; selection/order/authority in the root plan are unchanged. A normal child closes with focused unit tests, necessary model-free boundary tests and required CI. Mutations and escalated review are targeted to actual risk. No routine per-answer judge or live-model evaluation. Report only changed-scope evidence and actual limits; missing live authorization prevents unsupported live claims, not safe development closure. #608 reuses existing test/diagnostic tools for optional targeted checks, not a custom certification platform. Unknown effects, permissions and truthful state remain fully enforced.

## Purpose

This contract makes an active Still work item executable as an agent goal. A goal is not a restatement of a document title: it is a bounded commitment with an authoritative source, allowed authority, observable evidence, and a truthful terminal condition.

Use this contract for every new active design, implementation, release, remediation, operating-mode deployment, or documentation iteration. Historical records remain historical; vision documents and reserved proposals are inputs, not executable goals.

## Incremental delivery and session handoff

Follow [Incremental Delivery and Merge Handoff](incremental-delivery.en.md) for owner-authorized small increments. Record implementation, integration and operating evidence separately. `implementation_verified`, `review_pending`, `integration_pending`, `merged` and `owner_validation_pending` are handoff descriptions, not new product Work states or permission to activate the heartbeat.

A pending review/check, repository merge permission, or disabled native auto-merge is not by itself failed implementation. Refresh actual gates, attempt the ordinary SHA-pinned merge only when appropriate, and use the read-only `scripts/pr_preflight.py` helper for diagnosis. Never bypass protection or invent approval. Disabled auto-merge does not prevent ordinary merge.

When only an external integration step remains, finish safe in-scope work, record the exact gate, reviewed head when review was risk-triggered, tests, unresolved findings, next actor and resume command, and end the session with `integration_pending`. Do not wait for three identical Goal turns, start another preparation cycle, poll indefinitely, or claim full completion. This narrow integration-wait rule takes precedence over the generic blocked rule below. Any risk-triggered required review, actual findings, merged evidence and truthful full-goal closeout remain mandatory. An owner-approved experimental checkpoint must preserve and explicitly transfer deferred criteria; it is not a production or private-data approval.

## Goal-ready record

Before activating a goal, its issue and source plan must identify all of the following.

| Field | Required meaning |
| --- | --- |
| Objective | One user-visible outcome, including the scope that must be true at completion. A top-level objective may name finite, ordered substeps. |
| Source of truth | The issue and governing contract define promised behavior; GitHub Issues, Pull Requests, merge state, and required Checks are authoritative for execution status. The active `delivery-plan.yaml` entry decides goal selection/order, scope, dependencies, and execution authority; it does not mirror GitHub PR/Issue status. |
| State and predecessors | `active` work has satisfied dependencies. `reserved`, `proposed`, archived, and blocked work is not silently activated. |
| Allowed authority | Files, runtime boundaries, repositories, and external systems the goal may change. Read-only inspection is allowed; new credentials, external actions, or scope expansion require an explicit contract. |
| Non-goals | Adjacent work deliberately excluded so the agent cannot substitute an easier or broader result. |
| Work units | Small ordered deliverables, each with its own observable result. Design work fixes contracts before dependent implementation begins. |
| Evidence | Exact automated checks, fixtures, risk-triggered review artifacts when applicable, and—only for operating mode—deployment health evidence. Mock and operating evidence are named separately. |
| Delegation record | For each delegated work unit: exclusive file ownership, requested model/reasoning, tool-accepted setting when available, observed result, and the reason the delegation is independent. |
| Escalated review | A review artifact only when the goal materially changes a security/authority boundary under the Development Constitution. Recovery and final completion do not trigger review by themselves. |
| Completion rule | A current requirement-to-evidence audit proving every promised artifact, state transition, merged artifact, and required CI result. Update tracker/roadmap/ledger or other planning documents only when their plan/decision content changed, or when the active contract requires a substantive evidence record not represented by GitHub-native state. |
| Blocked rule | The concrete external condition that prevents progress, recovery attempts already made, and the next authority or state change required. Integration-only waits use the bounded handoff above. |

## Execution lifecycle

1. Inspect the current repository, issue, branch, plan, and prior evidence; do not rely only on prior conversation.
2. Derive a checklist from the goal-ready record. Preserve every explicit requirement and dependency.
3. Create the required issue and purpose-named `<type>/<issue>-<slug>` branch before changing implementation or documentation. Keep commits intentional and scoped.
4. Complete the ordered work units. After each material change, test the relevant contract before moving on. Use delegation only with the recorded model, ownership, and review boundaries.
5. Run the declared complete validation set, including plan/doc parity, local-link, and full-suite checks when the source plan requires them. Do not invent a ledger/status-parity gate merely because GitHub execution state changed.
6. Create a PR that distinguishes automated evidence from operating evidence, merge it, and close genuinely completed issue scope. A program substep's own PR carries its plan record (the substep moves from `active_substeps` to `completed_substeps` as `complete-on-merge`, and the next substep becomes active); never open a separate PR after the merge only to record it (#264). Otherwise update `delivery-plan.yaml`, `TASKS.md`, `docs/roadmap.md`, ledgers, or other planning/governance documents only when the plan itself changed or the active contract requires a substantive record that GitHub-native state does not represent. Never create a follow-up commit or PR whose sole purpose is to mirror `merged`, `closed`, a merge SHA, or a Check result. If only external integration is pending, preserve a resumable handoff instead; do not falsely close the issue.
7. Perform the completion audit. Only then report the full goal complete.

## Autonomous delivery-cycle delegation

For a cycle explicitly delegated by the owner, the Agent does not wait for owner review after every small work unit. It may continue the explicitly active, goal-ready iteration, or the finite ordered substeps of an explicitly active top-level goal, through design → implementation → automated validation → PR merge → closeout.

This delegation is not authority for automatic installation, permission escalation, or an operating-mode transition. The Agent may create an issue and `<type>/<issue>-<slug>` branch only for an already enumerated, dependency-satisfied substep of the active top-level goal. It must not select an unlisted successor, start a new feature, or reactivate a reserved proposal. It must stop before credential or OAuth configuration, a new external connection/endpoint, permission or scope expansion, a consequential external action, expansion of a personal-data boundary, a security/governance boundary change, or Master Plan cycle completion unless that exact action is explicitly authorized in the active goal-ready record. If a next selection would be needed, it reports candidates and evidence instead of starting implementation.

## Proposed: bounded research delegation

> **Status: proposed, not in force** (#2089, program #2088). The owner has not adopted it. Until then C13, the enumerated-substep rule above and the on-demand eval policy ([evals](../evals/README.md)) apply unchanged, and no session may choose its own research candidate. This section is the only home of these semantics; skills, adapters and tools link here.

**What it would change.** C13 lets a session run only a goal or enumerated substep the owner activated. For research, the next candidate is not known in advance. Under this proposal the owner activates one bounded program, and the session may choose research candidates inside it without asking again for each experiment. C13 still holds: the program is what the owner activates, a finished program selects no successor, and anything outside the record is not authorised.

**The record.** A `research_delegation` object on the selected iteration in root `delivery-plan.yaml`, in the form of [`research-delegation-v1.schema.json`](../schemas/dev/research-delegation-v1.schema.json):

| Field | Meaning |
| --- | --- |
| `objective` | The one owner outcome the candidates serve. |
| `allowed.paths` | Files or directories a candidate may change. |
| `allowed.data_sources` | Named sources an experiment may read. Owner replay data is included only when named, and stays on the owner's machine. |
| `allowed.effects` | `experiment` (sandboxed runs, local records) and, when listed, `change_proposal` (issue, branch, pull request). Nothing else can be delegated here. |
| `budget` | Totals for the whole program: worker runs, other model calls, wall-clock minutes and API dollars. Set-up, screening, retries and judging count. Zero means none; unknown use is not zero. |
| `starts_at`, `expires_at`, `ends_when` | The start, the fixed end, and an optional earlier end condition. |
| `state` | `proposed`, `active`, `paused` or `revoked`, with the owner decision (`activated_by`, `paused_by`, `revoked_by`: issue, date, reason). |

**Activation takes two owner decisions, in order.**

1. *Adoption.* The owner adopts this section. One pull request marks it in force and turns on `IN_FORCE` in the check. It changes durable authority, so it takes the escalated review and the owner merges it.
2. *A program.* The owner names an objective, scope, budget and end. The plan records them on a goal-ready iteration that `next_goal` selects with status `active`.

An issue, a merged proposal, a research result, a synthetic fixture, an installed hook or an existing timer activates nothing.

**Five separate authorities.** Having one never implies another.

| Authority | Decided by |
| --- | --- |
| Implementing a change | A direct owner request or the active goal ([AGENTS](../AGENTS.md#before-you-start)) |
| Running research and spending its call budget | A direct owner request or the active goal, for the runs it covers; or, once in force, this record |
| Merging | [GOVERNANCE](../GOVERNANCE.md#decision-rights): required CI, and the owner for an escalated change |
| Installing, or restarting the live Still | The owner's own permission for that step. A merge, a verdict or a research record is not that permission |
| Observing live behavior | Allowed use of the running product, reported in its own evidence class (C6) |

A missing later authority does not hold back an earlier one. Finish the safe work and hand over the rest. Inside an active record there is no extra approval per experiment.

**Pause, revoke, expire.** The owner's word stops new steps at once, in whatever form it arrives; the plan record follows. A session may stop or narrow its own work, but only the owner resumes, widens or extends it. Expiry needs no action. After any of the three, start no new run, let nothing consequential continue, keep the evidence and write the handoff. Without an active record and remaining budget, no experiment runs on this delegation; a run the owner asks for directly is unaffected.

**Trying again.** An attempt is identified by its cause, the source revision, the digests of the code or text it depends on, and the model, tool and evaluator versions. An attempt that was rejected or deferred may be repeated only when one of these changed and could change the result; the new attempt names which. An unrelated commit, the passage of time or a new session is not a changed condition.

**Handoff.** When a step needs authority the record does not give, stop at that step and leave: the candidate and its digests, the evidence and its class, the budget used and left, the exact missing authority, who gives it, and one resume action. Use the [handoff receipt](incremental-delivery.en.md#required-handoff-receipt); do not open another status record.

**Changing the method itself.** A candidate never changes the rules that judge it: this section, its own record or budget, the evaluator, tolerances, held-out cases or a bar already fixed. A better protocol or evaluator is a separate reviewed change with its own version and evidence. It applies to experiments registered after it merges, and earlier verdicts stay as recorded (C12).

**The check.** [`scripts/dev/research_delegation.py`](../scripts/dev/research_delegation.py) answers whether one step is inside the record, without a model: `python3 -m scripts.dev.research_delegation <request.json>`. Once in force it fetches `main` from `origin` and reads the plan there, not from a working copy, so a merged pause or revocation counts at the next step. It refuses everything while this section is not in force. If the fetch fails, the answer is a refusal. It cannot tell whether a recorded owner decision is genuine, and it stops only the tools that call it. Review of the plan change covers the first; a tool that runs experiments must call it from a reviewed checkout before each consequential step.

## Delegation and escalated review

The active issue records model-routed delegation only where it makes work independently reviewable. Roles are named by job (primary worker, exploration/document inspection, bounded implementation), not by model brand; the model for each is chosen per issue. When a material security/authority boundary triggers escalated review, that review is the Codex review of the exact final head (Development Constitution, *Escalated review*). A requested model is not a claim that it was available. The record distinguishes requested, accepted, and observed settings and assigns files so two implementers do not edit the same file concurrently.

Escalated review is an escalation mechanism, not a default completion gate. It is required only when a change crosses a boundary listed in the Development Constitution's [*Escalated review*](development-constitution.en.md#escalated-review) section; that list is the only one. Ordinary recovery, final completion, UI/conversation/Settings work, non-authority bug fixes/refactors/docs, and tracker/ledger reconciliation do not trigger review by themselves. When review is triggered, the reviewer checks the current diff and evidence, names unresolved findings, and does not substitute a fake product success or routine owner manual test.

Activation never starts a scheduler, model/provider call, live account operation, package application or deployment. External issue, discussion or pull-request submission requires separate owner approval.

The single existing delivery automation reads this contract and may resume only the named active goal after checking issue, branch, plan, contract, and task state. It may advance only to an already enumerated substep, must not create another automation, and must not run concurrently with an already active task. It remains paused when there is no active top-level goal and after top-level closeout; retries require a meaningful changed condition.


## Verification budget and stable-head review

The goal lifecycle preserves required evidence while avoiding validation churn that consumes more execution context than the change itself.

### Implementation and remediation loop

1. During implementation, run the smallest focused tests that exercise the changed contract.
2. Keep related edits/remediation local to the worktree until they form a coherent checkpoint; do not push every micro-fix merely to ask CI or a reviewer the same question again.
3. When the work is review-ready, push a stable head and run the declared complete validation set required by the source plan.
4. If the work meets the material security/authority escalation criteria above, request escalated review only on that stable head. Otherwise continue without an escalated-review gate.
5. If review occurred, collect all known compatible findings from the review pass and remediate them together. Use focused tests while fixing them.
6. If review findings require remediation, keep using focused tests while fixing them, then run the required exact-head validation on the consolidated final remediation head. For an escalated review, Codex is asked once for that consolidated head, so it covers the exact final head (Constitution *Escalated review*, step 2); outside an escalated review the Codex review is advisory and nothing waits for it. An additional human or specialist review is repeated only when the remediation changes the boundary that triggered review or introduces another review-triggering boundary change; mechanical or non-boundary remediation does not automatically reopen that additional review.

### Soft verification budget

For a normal review-ready work unit, the expected broad cycle budget is:

- **cycle 1:** stable-head full validation, plus one escalated review only when the security/authority escalation criteria apply;
- **cycle 2:** one consolidated full validation when findings require changes; for an escalated review, Codex is asked once for that consolidated head; an additional human or specialist re-review is added only if that remediation changes the triggering boundary or introduces a new review-triggering change.

A third or later full-suite/re-review cycle is permitted when correctness requires it; it is not a bypassable hard limit. Before triggering that cycle, record why another broad pass is necessary, such as a newly discovered security/authority defect, changed shared contract, flaky or unknown root cause, or material cross-worktree conflict. Repeated broad cycles without a new reason are a signal to stop micro-fixing, establish the root cause, and batch remediation.

### No redundant gate work

- Do not request review again for an unchanged head.
- Do not request duplicate review while the current review is running.
- Do not repeatedly poll CI/review when no decision depends on a new state transition.
- Do not run the full suite after every narrow mechanical edit solely for reassurance; run focused tests and batch compatible changes. If those edits occur after escalated review, Codex reviews the consolidated final head; an additional human or specialist re-review is needed only when the edits changed the triggering security/authority boundary or introduced a new review-triggering change.
- The required PR-head `validate` check is authoritative merge evidence. Since the owner decision of 2026-10-23 (#234) it runs fast integrity checks, focused README/governance tests and the whole test suite on Linux in parallel (as three whole-file shards since #1150, all of which must pass); a text-only pull request runs the tests that read repository text instead (#260), and a pull request that only swaps release identifiers in release data runs the release tests (#508). Changed-contract focused tests remain part of the PR evidence. The scheduled/manual `full-validate` workflow adds the macOS runs and the real-WebKit classes that skip on Linux; an active scope may require it on a final head. Pushes to `main` run the same required checks; cancelling a run does not establish success.
- Never skip, weaken, relabel, or bypass the tests applicable to the changed surface, branch protection, exact-head validation, or a genuinely risk-triggered escalated review to save context/compute. CI scope is a declared owner evidence policy, not a per-PR discretionary bypass.

Broader validation may be run earlier whenever security, authentication/OAuth, privacy, external effects, shared contracts, replay/idempotency/recovery, or uncertain root cause makes narrow testing insufficient.

## Terminal-state discipline

- A goal is **complete** only when a current requirement-to-evidence audit proves every completion item, merged artifact, and required CI result, plus any substantive planning/governance update required because scope, order, dependency, authority, acceptance, milestone, activation, re-scope, blocker/disposition, or next-goal selection changed. GitHub-native merge/Issue/Check status does not require tracker/roadmap/ledger mirroring. A top-level goal additionally proves every enumerated substep and requirement is complete, owner-setting-only, or separately decision-required. Intent, a partial fixture, a closed issue, an unmerged branch, or a narrow test cannot prove a broader claim.
- A goal remains **active** while a safe next action exists, even if work is difficult or incomplete.
- A goal is **blocked** only after the same concrete external blocker has recurred across three goal turns and no meaningful safe progress remains. The report must name the blocker, evidence, and the smallest required next input. Integration-only waits instead end the current session with the exact `integration_pending` receipt; they do not require repeated identical turns.
- A goal never treats a routine owner manual test, real credential, or live provider as a development blocker. Those belong to the separately documented operating-mode deployment unless the active goal explicitly authorizes it.

## Design–implementation traceability

A completed design contract is evidence that an interface and acceptance boundary were specified; it is not evidence that the capability exists. Every Master Plan design entry must name its dependent implementation entry and English canonical contract. That implementation must link back to the design, declare automated evidence, and remain inactive until a goal-ready issue authorizes it.

The delivery-plan verifier rejects a design without this mapping. It also rejects a Master Plan or capability `development_complete` claim unless every declared implementation is documented complete with its mapped automated evidence. `design_complete`, `in_progress`, and `requires-goal-ready-issue` are intentionally narrower states and must never be rendered as a user-facing capability completion or operating claim.

## Document routing

| Document kind | Goal behavior |
| --- | --- |
| Vision | Supplies direction and non-goals; never activates work by itself. |
| Master Plan | Supplies phases, completion criteria, and design/implementation ordering. Its active iteration must still be selected in the delivery plan. |
| Active delivery plan | Selects the next executable iteration/order and its declared scope, dependencies, authority, and validation commands. It is planning/execution-authority state, not a mirror of GitHub PR/Issue/Check status. |
| Design contract | Becomes a design goal only when its predecessor is complete; it must define the dependent implementation's contracts and fixtures. |
| Issue | Carries the goal-ready record and PR closeout evidence. |
| Reserved/proposed proposal | Records a candidate and missing promotion evidence; it cannot create implementation work until promoted explicitly. |
| Operating-mode runbook | Is executable only after development completion and only with its explicit owner-controlled configuration authority; an experimental owner-smoke exception requires its own explicit scope and is not production deployment. |

## Goal prompt template

Use this template when activating a goal:

```text
Execute <iteration ID and user outcome> from <authoritative issue and delivery-plan entry>.

Preserve the stated predecessors, non-goals, data/permission boundaries, and operating-mode separation. Work only within the documented authority. Implement the ordered work units, then run every declared validation and perform a requirement-by-requirement completion audit against current repository and PR state.

Do not mark the full goal complete until the issue, branch, PR merge, required CI, requirement-to-evidence audit, all stated evidence, and any substantive plan change required by the active contract are current. Do not require or create a tracker/roadmap/ledger update solely to mirror GitHub execution status. Continue only this active goal; do not select a successor. Treat live credentials, real providers, and manual owner validation as out of scope unless this specific goal explicitly authorizes operating-mode work. For integration-only waits, follow incremental-delivery.en.md: diagnose once, finish safe work, and preserve an integration_pending receipt and one resume action without bypass or repeated unchanged polling. Other external implementation blockers use the three-turn blocked rule.
```

## Required final report

The final report names the supported increment, implementation state, integration state, operating evidence, PR/issue, exact validation evidence, data/security effect, known limits, and any remaining owner action. It must not claim an external capability is live when only mock-contract evidence exists, or describe a pending integration as merged/full-goal completion.
