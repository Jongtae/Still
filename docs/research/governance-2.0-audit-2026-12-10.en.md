# Governance 2.0 — audit and reformation proposal (2026-12-10)

## Nature and scope

- **What this is.** A proposal written for issue [#1799](https://github.com/Jongtae/Still/issues/1799), at the owner's request of 2026-12-10.
- **What it changes.** Nothing. It does not amend the Constitution, edit or replace any canonical contract, change `delivery-plan.yaml`, activate a goal or open implementation issues. It stops at the owner decision gate in §12.
- **What it was checked against.** Repository HEAD `29683977` (#1792 merged) and GitHub state on 2026-12-10. File:line references are from that revision. A few line numbers reported by an inspection pass were off by one or two lines. Those are cited by section, not by line.
- **Evidence class (C6).** Document and code reading only. No tests, models or accounts were run for the findings. The research directions named in the request are treated as **research hypotheses**, not adopted requirements: Durable Cognition, Belief Revision, Decision Lifecycle, Adaptive Deliberation, Bounded Autonomy, Durable Execution, Continuous Presence, Recursive Harness and Adopt / Abstract / Own.

> **Later state (2026-12-10).** The owner accepted D1–D8 on #1799 and the migration was applied by #1804, #1808, #1809, #1812 and the M6 PR. One finding was wrong: §2.5 says `docs/product-status.en.md`'s "update the Korean edition in the same change" conflicts with the translation rule. It does not. `product-status` is in the public README parity set that `scripts/verify_readme_localization.py --check-git-diff` enforces, so it was left unchanged. In M2 the verification-depth home became `development-governance.en.md` *Verification depth*, and the stable-head budget stayed in the Goal Execution Contract. D7 was overtaken the same day: #1796 was implemented and merged by PR #1802 (14:22 UTC) in a parallel session before D7 was applied, with a design note but no canonical-contract text. Under rule 3 of §6.2 it needed an owner decision; the owner adopted it, and effect compensation (#1787, PR #1794), on 2026-12-10, and #1820 added both to the canonical contracts. The body below is kept as written (C12).

## 1. Executive summary

The substance of Still's governance holds together. C1–C17 do not contradict one another, owner authority is consistent from C14 through C17 and #1703, and goal selection is guarded in several places.

The problem is **replication**. The same rules are restated in up to seventeen places, the copies have drifted, and a reader cannot tell which copy wins. Four of these drifts change what a contributor would do:

1. **Where the reuse search starts.** C15 says to look outside first (#612, 2026-11-03). Four places still say to start inside the repository (§2.6).
2. **Who merges.** Three documents say an AI never merges. Two contracts and one skill tell the AI to merge non-escalated PRs (§2.6).
3. **What triggers escalated review.** The trigger list has widened in one document and reverted to pre-#195 "independent review" in another (§2.6).
4. **Shipped behavior with no contract.** #1785 premise-change notes are merged code (`src/personal_agent/premise_changes.py`), but no canonical contract describes them (§2.3).

CI makes this worse. `scripts/verify_master_plan_docs.py:41-56` requires phrases from C15 to appear in AGENTS.md as well as in the Constitution. The checks pin the duplication in place.

**Recommendation: consolidate, don't add.**

- Each of the six responsibility areas already has a natural canonical home (§2). No new governance document is needed.
- AGENTS.md shrinks from about 4,430 words to a router of about 1,200 (§8).
- The five vendor adapter files shrink to pointers.
- Research governance becomes a status ladder inside the existing `docs/research/README.md` (§6).
- No constitutional article is needed for Durable Cognition, Revisable Decisions or Adaptive Deliberation. Each is already covered by C1, C5, C8, C12, C16 and C17, or belongs in a contract, or is still research (§7).
- The only constitutional edits proposed are clarifications that weaken nothing.

## 2. Current governance map

### 2.1 Vision and Philosophy

- **Canonical:** `docs/VISION.md` ("Why Still Exists" plus "The concept on one page"). The explanation lives in `docs/concepts/` (Korean, seven chapters), which says of itself that it "do[es] not create policy" (`docs/README.md:15`).
- **Owner decisions:** C16 (#712), C17 (#817).
- **Drift:**
  - VISION "Few protections, each one real" says "each payment needs the owner's approval". That predates payment autonomy (C14, #662) and owner roots (C17, #1703).
  - VISION points to the Secretary Agency Contract for the pilot posture. AGENTS.md (*Pilot posture*) and C17 also state it, so the posture has two homes.
  - `docs/concepts/README.md` routes "memory" to `secretary-agency-contract.en.md`. `docs/README.md` (*Current contracts by responsibility*) routes it to `docs/engineering/contracts/memory.en.md`.
- **Missing:** a one-paragraph research stance, i.e. that Still is also an open research project. The request's framing ("an open research and engineering project") appears nowhere canonical. VISION's "Why open source" comes closest.
- **Complexity:** low. VISION is 99 lines.

### 2.2 Constitution and Invariants

- **Canonical:** `docs/development-constitution.en.md` (C1–C17, *Escalated review*, *Change policy*). It calls itself canonical (line 5), and CLAUDE.md imports it.
- **Drift:**
  - The *Cross-role specification review rule* still says "under existing C1–C16" (line 230).
  - AGENTS.md *Truthfulness and safety* says "the canonical process is development governance plus this Constitution", but AGENTS.md is not the Constitution (a copy artifact).
- **Duplication:**
  - AGENTS.md *Reuse-first engineering* (720 words) is a near-copy of C15. Its proposal-time paragraph is byte-identical to C15's.
  - AGENTS.md *AI is the engine* restates C16 but omits the #1783 option ("adding a general-purpose assisting tool"). Its keep-list also omits Work/Event/Evidence and recovery.
- **Missing:** nothing constitutional. See §7.

### 2.3 Architecture and Technology Ownership

- **Canonical:** `docs/personal-agentos-architecture.en.md` (kernel primitives, durable state versus replaceable workers), plus the per-responsibility table in `docs/README.md` (*Current contracts by responsibility*).
- **Names that mislead:**
  - `docs/decision-layer.en.md` governs **judgment providers and orchestration** (routes, qualification, re-delegation, §*Orchestration*), not decision validity.
  - `docs/goal-execution-contract.en.md` governs **development-agent goals**, not owner goals.
  - Mapping the request's "Decision validity" or "Owner goals" to these documents by name would wrongly count them as adopted.
- **Shipped without a contract:**
  - #1785 premise-change notes: `premise_changes.py`, wired at `preparations.py:2630` and `preparations_service.py:1752`, design note `docs/design/premise-change-1785.en.md`.
  - Neither `docs/engineering/contracts/memory.en.md` nor `docs/current-context-contract.en.md` mentions premises (0 matches).
- **Stale "current":** `docs/README.md` lists the "Frontier development program" (`frontier-delivery.en.md`) under current contracts. That document still has a "M1 wave 2 (current)" heading, but FRONTIER-01 is closed (`delivery-plan.yaml:2353-2357`).
- **Missing:** an explicit technology-ownership statement (what Still adopts, wraps or owns). It exists only piecemeal, in per-contract reuse sections and `docs/acknowledgements.en.md`. See §5.

### 2.4 Research and Evaluation

- **Canonical:**
  - `docs/research/README.md`: "Publication here does not activate implementation or amend current canonical contracts."
  - `evals/README.md` (770 lines, the runnable evaluation loop).
  - `evals/records/*` (dated results).
  - `docs/design/*` (pre-code design notes).
- **Working well:** the non-activation rule is clear and was followed. The Durable Cognition map (#1786, `docs/research/durable-cognition-2026-12-10.ko.md`) labels its names as working names.
- **Drift:** the Durable Cognition map went stale within hours.
  - It calls #1785 "open, before design" (§9 and §10) and PR #1789 "open"; both are merged.
  - Its 0/2 baseline (§8) disagrees with the merged record's 0/3 (`evals/records/1785-premise-change/README.md:23`).
  - It understates CC-D07: withdrawn context is already refused at later dispatch (`current_context.py` `withdrawn_strings`, `agent_runtime.py` `withdrawn_context`).
  - Nothing tells the reader which statements are superseded.
- **Missing:**
  - **No stage vocabulary.** A reader cannot tell a hypothesis from a measured result from an adopted decision without reading the prose.
  - **No point where research becomes a contract.** #1795 (SPAB harness) and #1796 (decision contract, a new runtime concept) were opened from the map on the same day. Opening issues is allowed, because open is not active. But nothing records whether the owner adopted the *concept* before #1796 is implemented.
- **Complexity:** `evals/README.md` mixes the operating manual, history and reuse reviews (for example the #42 reuse paragraph at line 549).

### 2.5 Product and Delivery

- **Canonical:**
  - Root `delivery-plan.yaml` `next_goal` (selection).
  - GitHub Issues, PRs and Checks (execution status; `docs/development-governance.en.md` *Execution status ownership*).
  - `docs/product-status.en.md` and `docs/release-manifest.json` (coverage).
  - `docs/roadmap.md` (direction only).
  - `docs/TASKS.md` (compatibility pointer).
- **Working well:** roadmap and TASKS were already reduced to pointers (#35), and `next_goal` is unambiguous (`id: null`, `complete`).
- **Drift:**
  - Backlog index #44 was last refreshed 2026-11-25 and still lists #822 and closed children.
  - `docs/product-status.en.md:129` requires updating the Korean edition "in the same change". AGENTS.md (*Required lifecycle*) and `development-governance.en.md` (*Method* §4) say translation parity is not a merge gate. Only README parity is required.
- **Historical versus current:** `delivery-plan.yaml` is 2,358 lines, nearly all history. Its `next_goal` sits at line 2,353.

### 2.6 Contribution and Operations

This is the area with the most duplication and the only real conflicts.

- **Sources:**
  - Contracts: `development-governance.en.md`, `goal-execution-contract.en.md`, `incremental-delivery.en.md`, and the verification parts of `assistant-execution-contract.en.md` and `assistant-execution-delivery.en.md`.
  - Root files: `GOVERNANCE.md`, `.github/CONTRIBUTING.md`, `docs/governance/ai-contribution-review.en.md`, `docs/governance/release-policy.en.md`, `docs/release.en.md`.
  - Enforcement: `.github/pull_request_template.md` (about 110 lines), `scripts/verify_reuse_review.py`, `.github/workflows/validate.yml`.
  - Skills: `.agents/skills/*`.

**Conflicts:**

| # | Rule | Says A | Says B |
|---|---|---|---|
| K1 | Reuse search order | C15 and #612: outside first | `development-governance.en.md` *Method* item 5 ("starts with reusable Still code already in the repository"; the same file says external-first under *Governance controls*); `.github/CONTRIBUTING.md:45`; `.windsurf/rules/agentos-governance.md:13`; `assistant-execution-contract.en.md` §*Concrete reuse decisions* ("Internal first", dated 2026-09-25 but still routed to by AGENTS.md) |
| K2 | Who merges | `GOVERNANCE.md` *Decision rights*; `ai-contribution-review.en.md:29`; `CONTRIBUTING.md:60` ("Do not give an AI unattended merge … authority") | `incremental-delivery.en.md:61-64` (agent attempts one merge; the owner merges escalated PRs); `goal-execution-contract.en.md` *Autonomous delivery-cycle delegation*; `.agents/skills/prompt-text-revision/SKILL.md` (`gh pr merge --auto --squash`) |
| K3 | Escalated review triggers | Constitution *Escalated review* (recovery triggers only via a listed boundary; Memory is not listed) | `ai-contribution-review.en.md:34` (adds "memory or recovery boundary" and "external effects"); `goal-execution-contract.ko.md` (independent review for security, recovery and final completion, which is pre-#195/#264) |
| K4 | Reviewer identity | Constitution: the escalated review is the Codex review (#195) | `goal-execution-contract.en.md:57`: "Astra high when … escalated review", a stale model-role label |
| K5 | Mirroring status | No mirroring (`development-governance.en.md` *Execution status ownership*, `incremental-delivery.en.md`) | PR template *Evidence and completion audit* asks for "tracker/roadmap/ledger closeout"; `goal-execution-contract.ko.md` requires it |
| K6 | Live-model checks | AGENTS.md *Unit-test-first*: no routine live-model requests, explicitly budgeted | `docs/release.en.md:121-133` (#1212): re-run affected owner flows on real models at each release, with no budget stated and no cross-reference |
| K7 | Release branch name | `<type>/<issue>-<slug>` with a Conventional Commits type | `release/<issue>-vX.Y.Z` (`release-policy.en.md`, `release.en.md`, enforced by `release.yml`), never reconciled with the rule |

- **Verification depth has three homes:** AGENTS.md routes it to `goal-execution-contract.en.md` *Verification budget* and also to `assistant-execution-*` (#600-era, the "two-child limit"). `assistant-execution-delivery.en.md:3` calls itself authoritative.
- **Evidence classes have no single taxonomy.** C6, AGENTS.md *Truthfulness*, the PR template, CONTRIBUTING, `incremental-delivery` and `release.en.md` each use their own list. `release.en.md`'s "sandbox-world" class appears nowhere else.
- **Issue-number ambiguity:**
  - AGENTS.md says bare numbers "in older contracts" are `Jongtae/agentos` issues, yet uses bare #612 for two different issues: agentos#612 (verification, 2026-09-25) and Still#612 (C15, 2026-11-03).
  - AGENTS.md *Human + AI contributors* cites "GOV-CONTRIB-01 / #1267", but Still#1267 is an unrelated fix PR.
- **Broken anchors:** `CONTRIBUTING.md:49` and `contributor-onboarding.en.md:79` link `#c16-ai-is-the-engine-agentos-orchestrates-…`. The heading now reads "Still orchestrates".
- **Broken pointer:** `CLAUDE.md:11` says "Open is not active: see *Autonomous goal execution* in AGENTS.md". That section does not say so. `docs/TASKS.md` and `CONTRIBUTING.md` do.
- **Korean companions** (`development-governance.ko.md`, `goal-execution-contract.ko.md`) are labelled historical but are still linked as if current, and carry the pre-#195/#264 rules.

## 3. Source-of-truth and precedence matrix

### 3.1 Proposed precedence

When two texts disagree, this order decides:

1. **A recorded owner decision.** An issue or PR naming the owner decision and its date. It takes effect through the canonical text it amends, so the gap between decision and text is itself a defect to fix.
2. **The Development Constitution** (C1–C17 and *Escalated review*).
3. **The canonical contract for the responsibility area** (table below).
4. **AGENTS.md** as a router. It states no rule that is not in 2 or 3, except the Codex *Review guidelines*, which the review tool requires there.
5. **Tool adapters** (CLAUDE.md, GEMINI.md, Copilot, Cursor, Windsurf files) and skills. Pointers only.
6. **Concepts, research, design notes, history.** Explanatory or dated. Never a source of a current rule.

GitHub settings, CI and branch protection enforce. Text alone configures nothing (`GOVERNANCE.md`, last paragraph). A restatement that disagrees with its canonical source is a defect in the restatement, never an exception.

### 3.2 Canonical homes

| Area | Canonical home (one per question) | Explanatory / secondary |
|---|---|---|
| 1 Vision and Philosophy | `docs/VISION.md` | `docs/concepts/*`, `docs/whitepapers/*` |
| 2 Constitution and Invariants | `docs/development-constitution.en.md` | — |
| 3 Architecture and Technology Ownership | `docs/personal-agentos-architecture.en.md` plus the per-topic contracts in `docs/README.md` (Memory, Current Context, Decision Layer, Assistant Execution, Presence, Owner Control, Connection and Delegation) | `docs/design/*` (pre-code design) |
| 4 Research and Evaluation | `docs/research/README.md` (status ladder, §6); `evals/README.md` (how to run); `evals/records/*` (results) | research documents themselves |
| 5 Product and Delivery | `delivery-plan.yaml` `next_goal`; GitHub; `docs/product-status.en.md`; `docs/governance/release-policy.en.md` | `docs/roadmap.md`, `docs/TASKS.md`, #44 |
| 6 Contribution and Operations | `docs/development-governance.en.md` (issue/branch/PR, CI, verification depth); `docs/goal-execution-contract.en.md` (autonomous goals only); `docs/incremental-delivery.en.md` (merge and handoff); `docs/governance/ai-contribution-review.en.md` (roles); `docs/release.en.md` (mechanics) | CONTRIBUTING, onboarding, skills, PR template |

## 4. Keep / Change / Consolidate / Retire

| Item | Action | Reason / evidence |
|---|---|---|
| C1–C17 substance | **Keep** | Coherent. No contradictions found among the articles. |
| `delivery-plan.yaml` `next_goal` as the sole selector | **Keep** | Stated consistently and enforced by `tests/delivery_state_invariants.py`. |
| Risk-based escalated review, advisory Codex review (#195, #264) | **Keep** (one trigger list) | Sound. Only the copies drifted (K3, K4). |
| `docs/README.md` documentation map | **Keep**, fix one row | Good router. Remove "Frontier development program" from current contracts. |
| AGENTS.md *Review guidelines* | **Keep in place** | Read by the automatic Codex review (#264). It is the one rule text that must live in AGENTS.md. |
| VISION pilot line | **Change** | Align with C14/#662 and C17/#1703 by linking instead of restating. |
| `development-governance.en.md` *Method* item 5, "four practices" | **Change** | K1 search order; the list has five items. |
| CONTRIBUTING reuse sentence and C16 anchor | **Change** | K1; broken anchor. |
| `goal-execution-contract.en.md:57` model labels | **Change** | K4: name roles, not model brands. |
| PR template "tracker/roadmap/ledger closeout" | **Change** | K5. |
| `release.en.md` real-model re-run | **Change** | K6: link the AGENTS/#612 budget rule and state the release run as its budgeted exception. |
| Release branch naming | **Change** | K7: state `release/` as the named exception in `development-governance.en.md`. |
| Merge authority | **Change after owner decision D2** | K2: needs a decision, not an editorial fix. |
| Durable Cognition map | **Change** (status line only) | Add a dated "later state" note: #1785 merged, #1789 merged, 0/3 record. Do not rewrite the dated body (C12). |
| AGENTS.md *Reuse-first engineering*, *AI is the engine*, *Product priority*, *Useful outcomes*, *Product and package invariants*, *Truthfulness and safety*, *Development constitution* | **Consolidate** into the Constitution, Architecture and Owner Control (links only in AGENTS.md) | About 2,900 of 4,430 words are restatements (§8). |
| GEMINI.md, `.github/copilot-instructions.md`, `.cursor/rules/agentos-governance.mdc`, `.windsurfrules`, `.windsurf/rules/agentos-governance.md` | **Consolidate** into a three-line pointer each | They violate `ai-contribution-review.en.md:20` ("do not duplicate normative policy in … vendor files"). One has the stale search order. |
| CLAUDE.md rules 3–6 | **Consolidate** | Move CLAUDE.md's unique rule to AGENTS.md first, then reduce CLAUDE.md to imports. The unique rule: an owner-requested change is not recorded in `delivery-plan.yaml` unless the owner asks for a tracked program. |
| Evidence-class lists (C6, AGENTS.md, PR template, CONTRIBUTING, release) | **Consolidate** | One list under C6. Others link to it. |
| Escalated-review trigger list (Constitution, `goal-execution-contract.en.md`, AGENTS.md, PR template, `ai-contribution-review.en.md`) | **Consolidate** | One list in the Constitution. The PR template keeps a checkbox that links to it. |
| Verification depth (`goal-execution`, `assistant-execution-*`, AGENTS.md) | **Consolidate** | One section in `development-governance.en.md`. |
| `assistant-execution-delivery.en.md` | **Retire** from the current reading path | Finished #600–#608 work breakdown. Keep it as history and route AGENTS.md elsewhere. |
| `frontier-delivery.en.md` | **Retire** to history (pointer) | FRONTIER-01 is closed (#822). |
| `development-governance.ko.md`, `goal-execution-contract.ko.md` | **Retire**, or pin to a revision with a banner | They carry superseded rules. Translation parity is not a gate. |
| `.cursor`/`.windsurf` "agentos-governance" filenames | **Keep the paths** (tool consumers), shrink the content | A rename has consumers; see `docs/README.md` *Editing rules*. |

## 5. Adopt / Abstract / Own matrix

### 5.1 Vocabulary

The request's **Abstract** corresponds to C15's **Adapt**: a mature external implementation behind a narrow Still-owned adapter. Introducing a second vocabulary would create the duplication this audit is trying to remove.

**Proposal:** keep C15's Adopt / Adapt / Build for *implementation* choices. Add one orthogonal column, *semantic and policy owner*, which is either **Still** or **External**.

"Own" in the request means that Still owns the meaning and the policy. It does not mean that Still writes the code. C15 already says this in its last paragraph ("Reuse-first does not delegate Still sovereignty"). See owner decision **D4**.

### 5.2 Matrix

| Area | Semantic/policy owner | Implementation today | C15 decision today | Status | Evidence |
|---|---|---|---|---|---|
| Agent identity and continuity | Still | Presentation rule; no identity store (`decision_routes.py` keeps the Still identity separate from the Work route) | Build (thin) | **Partial**: shipped as a presentation rule; no combined switch-and-restart test (SPAB-08) | `presence-experience-contract.en.md` *Identity and worker changes*; `tests/test_presence_eval_matrix.py` |
| Owner goals and intent | Still | `owner_roots.py` (`command_root`, `set_standing`), `owner_acts.py`; per-Work verdict `goal_reached` | Build | **Adopted** as authority roots and per-Work goal verdicts. **Research**: durable goal state and goal staleness | C17/#1703; `docs/design/owner-root-delegation-1704.en.md` |
| Memory semantics and belief validity | Still | `quickstart_store.py` `_save_memory` (append + invalidate) on stdlib `sqlite3`; `.mem` interchange via `portable-memory` 0.3.0 | Build semantics; Adopt storage; Adapt interchange | **Adopted** (Memory, Current Context). **Shipped but uncontracted**: #1785 premise notes | `engineering/contracts/memory.en.md` §3; `premise_changes.py` |
| Decision validity and dependencies | Still | Line decisions (`line_decisions.py`, settlement lifecycle only); `preparation_lineage`; carried-key links (#1785) | Build (partial) | **Research hypothesis** for a general decision lifecycle (#1796 open, not adopted) | Durable Cognition map §3; #1796 |
| Authority and delegation | Still | `owner_roots.py`, `payment_authority.py`, `trust_record.py`, `folder_grants.py`; OAuth via `oauthlib` | Build semantics; Adopt OAuth | **Adopted and shipped** | C4, C14, C17; `connection-delegation-contract.en.md` |
| Work and external effects | Still | `jobs` and `tool_events` tables; `api_requests.py` dispatch states and Idempotency-Key; Temporal and LangGraph considered and rejected | Build on stdlib (Adopt pattern) | **Adopted** (dispatch, receipts, unknown effects). **Design only**: compensation (#1787) | `recovery-matrix.en.md`; `design/effect-compensation-1787.en.md` |
| Evidence and truthful outcomes | Still | `information_use.py`, `turn_provenance`, `recorded_effects` / `record_contradictions` | Build | **Adopted and shipped** | `owner-control-contract.en.md` *Execution receipt*; C6 |
| Presence and owner experience | Still | `conversation_projection.py`, `steer_service.py`; transports via `slack_sdk`, `httpx2`, `rich`, `prompt_toolkit` | Build semantics; Adopt transports | **Adopted and shipped** | `presence-experience-contract.en.md` |
| Adaptive deliberation | Still (orchestration, C16) | The plan picks worker, model and effort (`orchestrator.py` `plan_schema`); no depth controller | Build (thin) | **Research**: the #1788 baseline does not justify a controller | `evals/records/1788-deliberation-baseline/` |
| Durable execution substrate | Still semantics, external substrate | stdlib `sqlite3` (WAL, `BEGIN IMMEDIATE`), threads, `dateutil.rrulestr` | Adopt (stdlib) | Shipped | `recovery-matrix.en.md` *Existing solutions review* |
| Agent protocols (MCP, ACP, A2A) | External semantics, Still policy | `mcp`/`mcp-types`, `agent-client-protocol`, `a2a-sdk` behind `mcp_bridge.py`, `acp_client.py`, `a2a_transport.py` | Adapt | Shipped | `pyproject.toml` |
| Model API transports | External | `providers.py` hand-rolled on `urllib` (no official SDK, no httpx) | **Build** | Shipped. **C15 tension**: official SDKs and httpx cover this; not re-audited here | `providers.py:12-14` |
| The work itself (search, browse, write) | External (the owner's AI) | Codex, Claude Code, model APIs | Adopt (C16) | Adopted | C16 |

### 5.3 Reading the matrix

- Every **semantic** row Still should own already has a canonical owner except two: **decision validity**, which is research, and **#1785 premise notes**, which are shipped but uncontracted.
- No row calls for new custom infrastructure.
- The one implementation that leans against C15 is the urllib model transport. It is listed for the reuse audit, not proposed for change here.
- No row introduces domain-specific workflow (C16).

## 6. Research governance proposal

**Adopt** the existing infrastructure. Add **one table column and one header line**, not a new document or process.

### 6.1 Status ladder

Recorded in `docs/research/README.md` per document and in a one-line header inside each research document:

| Stage | Meaning | Where it lives today |
|---|---|---|
| R0 Question | An owner or contributor question | Issue |
| R1 Hypothesis | A stated, falsifiable claim with working names | Research document (for example the Durable Cognition map §1) |
| R2 Review | Literature and C15 existing-solution review, with the scope actually read | Research document (map §5, §11) |
| R3 Prototype / experiment | Code or eval that does not change product behavior | `evals/*`, `evals/records/*`, scratch branches |
| R4 Result | Dated measurement with sample size and evidence class | `evals/records/*/README.md` |
| A Adoption decision | The owner adopts a concept as a requirement | Issue or PR recording the owner decision **and** the canonical-contract edit in the same PR |
| I Authorized implementation | Work under a direct owner request or `next_goal` | Issue → branch → PR |

### 6.2 Rules

These restate existing rules. Only rules 3 and 4 are new.

1. Publishing at R0–R4 never activates work, amends a contract or expands authority. This is already in `docs/research/README.md` and C13.
2. An issue may be opened at any stage, because open is not active. An issue that introduces a **new runtime concept** (for example #1796) states which concept-adoption decision (A) it depends on, or that it is itself asking for one.
3. **Contract before or with code.** Shipped behavior must be described in its canonical contract no later than the PR that ships it. This closes the #1785 gap and is how `docs/development-governance.en.md` already reads ("A contract change requires its fixture and mock suite to change in the same PR"), applied in the other direction.
4. A dated research document is not rewritten (C12). When its statements are overtaken, its README row and header line get a "later state" note with the date and the superseding PR.

## 7. Constitution impact assessment

### 7.1 Research directions against the Constitution

| Direction | Already covered by | Recommended level |
|---|---|---|
| Durable Cognition (durable decision state) | C1 (durable owner state), C5 (Context is not automatic Memory), C8 (recoverable Work), C12 (supersede, don't rewrite) | **Research only** until an adoption decision. A later contract section (Memory contract, or a Decision contract if #1796 is adopted) |
| Belief revision | C5; Memory contract §3 (currentness, invalidation); CC-D07 | **Contract clarification**: add the shipped #1785 behavior to `engineering/contracts/memory.en.md` (§6.2 rule 3) |
| Revisable decisions and effect compensation | C8 (no duplicated effects), C12, C14/C17 case 2 (money and irreversible effects need approval or standing autonomy; a revision invalidates non-covering approval) | **Contract level** if adopted (#1787 is design only). Compensation as a *new* effect under an owner root needs no new article. Its implementation touches approval semantics and is an escalated-review trigger |
| Adaptive deliberation | C16 (the decision model chooses tool, model and effort) | **Research only**. The #1788 baseline found no justification for a controller |
| Bounded autonomy | C14, C17 (owner roots, payment autonomy) | Covered; no change |
| Durable execution | C8; recovery matrix | Covered |
| Continuous presence | Presence contract; VISION | Covered |
| Recursive harness | C16 orchestration; decision-layer *Evaluation and bounded revision* (`MAX_REDELEGATIONS`) | Covered at the current scope; deeper recursion is research |
| Adopt / Abstract / Own | C15 plus its sovereignty paragraph | Vocabulary decision D4; no new article |

### 7.2 Clarifications proposed (none weakens an invariant)

- **CL1.** *Cross-role specification review rule*: "C1–C16" → "C1–C17".
- **CL2.** C6 becomes the single evidence-class list (consolidating the six variants in §2.6), with "sandbox world" placed explicitly.
- **CL3.** *Escalated review* becomes the only trigger list. Every other document links to it.
- **CL4 (optional; owner decision D5).** A short note under C12 states §6.2 rules 3–4 (contract with code; dated research is annotated, not rewritten). The other home would be `development-governance.en.md`. Contract-level placement is preferred because it is process, not invariant.

**Not proposed:** any new article, and any change to C3, C4, C14 or C17 authority, recovery, portability or release requirements.

## 8. AGENTS.md simplification proposal

**Today:** 248 lines and about 4,430 words in 20 sections.

**Pure restatement of the Constitution and contracts (about 2,900 words):**

| Section | Words |
|---|---|
| Reuse-first engineering | 720 |
| Useful outcomes | 433 |
| Truthfulness and safety | 393 |
| Product priority | 331 |
| Pilot posture | 309 |
| Product and package invariants | 301 |
| AI is the engine | 271 |
| Development constitution | 191 |

**Why it stays this way:** CI requires part of the duplication. `scripts/verify_master_plan_docs.py:41-56` pins three C15 phrases in AGENTS.md, and `tests/test_governance_contract.py` pins AGENTS.md headings and their order (for example C16 before *Unit-test-first verification*).

**Proposed structure (about 1,200 words):**

1. **What Still is.** Three sentences linking VISION and the Architecture.
2. **Precedence and where rules live.** The §3 tables.
3. **Before you start.** `next_goal` and "open is not active"; issue → `<type>/<issue>-<slug>` branch → PR; one worktree per session; `core.hooksPath`; `PYTHONPATH=src`. Plus CLAUDE.md's unique rule on owner-requested changes and `delivery-plan.yaml`.
4. **Five questions every change answers**, each one sentence and a link:
   - C15: Existing Solutions Review; look outside first; adding a case is Build.
   - C16: which AI does the work; blocker, orchestration, general tool, or scripting.
   - C17: does a new restriction name one of the three cases.
   - C6: which evidence class supports the claim.
   - *Escalated review*: is a listed boundary changed.
5. **Verification budget.** One paragraph linking the consolidated section.
6. **Contributors, review, release.** Links to GOVERNANCE, ai-contribution-review and release-policy.
7. **Licensing and marks.** Unchanged.
8. **Review guidelines.** Kept verbatim; the Codex reviewer reads them here.

**Test migration:**

- Replace AGENTS.md phrase pins with **pointer pins**: AGENTS.md links the C15 anchor, the Constitution holds the phrases.
- Keep the adapter check in `verify_master_plan_docs.py:58-64`, which already accepts a short pointer containing "repository", "Existing Solutions Review" and "Build".

**Adapters:**

- CLAUDE.md keeps only `@AGENTS.md`, `@docs/development-constitution.en.md` and the "adapter, not policy" sentence.
- GEMINI, Copilot, Cursor and Windsurf files become the same three-line pointer.

**Unchanged:** goal selection, human approval, review, CI and release authority. Only where they are written changes.

## 9. Document migration plan

Each step is one docs-only PR (plus test-pin edits where named). The text-reading tests run automatically (`scripts/ci/test_scope.py`, #260).

| Step | Content | Depends on | Policy change? |
|---|---|---|---|
| M1 Editorial fixes | K1 order in four places; K4 labels; K5 template line; CL1; broken C16 anchors; CLAUDE.md:11 pointer; `docs/README.md` Frontier row; concepts README memory pointer; VISION pilot line → links; "four practices"; dated "later state" note on the Durable Cognition map | — | No: each aligns a copy with its canonical source |
| M2 Single lists | CL2 evidence classes; CL3 trigger list (removes the K3 widening); verification-depth section consolidated; K6 cross-reference; K7 exception note | D3 (K3 direction) | No, if D3 confirms the Constitution's list |
| M3 Adapters and AGENTS router | §8; test pins moved | M1, M2, D1 | No |
| M4 Research ladder | §6 column, header line and rules 3–4 | D5 | Process only |
| M5 Contract the shipped behavior | #1785 premise notes described in `engineering/contracts/memory.en.md` | D6 | Records adopted behavior |
| M6 Retire to history | `assistant-execution-delivery.en.md`, `frontier-delivery.en.md`, Korean governance companions (pinned-revision banners); #44 refresh | M3 | No |
| M7 Technology ownership | §5 matrix as a short section in the Architecture document | D4 | No new authority |
| — Merge authority | K2 reconciled to the owner's choice | D2 | Yes, the owner decides |

## 10. Existing issue overlap analysis

| Issue | Overlap | Recommendation |
|---|---|---|
| #35 (closed) docs restructure | Same consolidation aim for product docs; established "one canonical home" (`docs/README.md` *Editing rules*) | Reuse its rules; this proposal extends them to governance text |
| #44 backlog index | Stale since 2026-11-25 | Refresh in M6; no change to its role |
| #612 (Still) C15 outside-first | K1 drift is unfinished #612 propagation | M1 completes it |
| #195, #264 escalated and advisory review | K3/K4 drift | M2 |
| #1703 owner roots | VISION pilot line predates it | M1 |
| #1783 C16 general tools | AGENTS.md C16 summary omits it | M3 (AGENTS.md stops restating C16) |
| #1786 / PR #1791 Durable Cognition map | Stale statements | M1 "later state" note |
| #1785 / PR #1792 premise notes | Shipped without a contract | M5 (D6) |
| #1787 effect compensation (design) | Research → adoption boundary | No action; an adoption decision is needed before implementation; escalated review then applies |
| #1788 deliberation baseline | Research result (R4) | No action |
| #1795 SPAB harness (open) | Evaluation infrastructure from research | Fits R3/R4; no conflict |
| #1796 decision contract (open) | A new runtime concept opened before any adoption decision | D7: the owner decides whether to adopt the concept before it is implemented |
| #1646 service split refactor | None (code) | — |

No existing issue already covers governance consolidation. #1799 is the single tracking issue. Per the request, no further issues are opened until the owner decides.

## 11. Proposed phased implementation plan

- **Phase A (no owner decision needed beyond approving this plan):** M1. One PR. Every change makes a copy agree with its canonical source.
- **Phase B (after D1–D3):** M2, then M3. Two PRs. AGENTS.md becomes a router and adapters become pointers.
- **Phase C (after D4–D7):** M4, M5, M7. Up to three PRs.
- **Phase D:** M6 retirement and the #44 refresh. One PR.

Each phase is bounded, docs-only, uses existing CI, and needs no escalated review. It changes no authority boundary, with one exception: if D2 changes who merges, that PR touches approval semantics for the repository, so the owner merges it.

## 12. Explicit owner decision points

| ID | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Approve the precedence order (§3.1) and "AGENTS.md is a router; adapters are pointers" | Approve / amend | Approve |
| D2 | Merge authority (K2) | (a) an AI may merge non-escalated PRs after required CI, and the owner merges escalated PRs (matches current practice and `incremental-delivery.en.md`); (b) only the human maintainer merges (matches GOVERNANCE.md and CONTRIBUTING text) | (a), with GOVERNANCE.md and CONTRIBUTING updated to say so |
| D3 | Escalated-review triggers (K3) | Constitution list only / add Memory and recovery as triggers | Constitution list only (it already covers canonical owner-state ownership) |
| D4 | Vocabulary | Keep Adopt / Adapt / Build plus a "semantic owner" column / introduce Adopt / Abstract / Own | Keep C15 terms; "Abstract" = Adapt |
| D5 | Research ladder and rules 3–4 (§6) | Adopt in `docs/research/README.md` and `development-governance.en.md` / leave as is | Adopt |
| D6 | Record #1785 premise-change notes in the Memory contract | Adopt as current behavior / keep as experiment (then mark the code path experimental) | Adopt: it is merged and live once deployed |
| D7 | Decision lifecycle (#1796) | Adopt the concept now / keep as research until SPAB (#1795) measures arms B and C | Keep as research until #1795 measures it |
| D8 | Korean governance companions | Delete with pinned-revision pointer / keep with a banner | Pointer to the pinned revision |

## 13. Risks and unresolved questions

- **Test pins.** `tests/test_governance_contract.py` has 21 tests reading governance text. Moving text will break pins that encode wording, not behavior. Each pin needs replacing with a link or anchor check, not deleting. This is the main cost of M3.
- **Tool consumers.** AGENTS.md is read by Codex (local and review), and CLAUDE.md imports it. A router that is too thin could lose rules a tool never follows into linked files. Mitigation: keep the five questions and the review guidelines inline, and spot-check one session with each tool after M3. That check is an observation, not evidence of general compliance.
- **Losing the reason with the restatement.** Some AGENTS.md restatements carry owner-decision dates that the canonical text lacks. Before deleting a copy, M3 must move any decision reference that exists only in AGENTS.md.
- **Issue-number ambiguity** (agentos versus Still) is not fully fixable editorially. Proposed convention: always write `agentos#N` for predecessor numbers in current documents. That is an owner preference question, folded into D1.
- **The urllib model transport** leans against C15. Out of scope here. A reuse-audit candidate, not a finding of defect.
- **Unresolved:** whether `evals/README.md` (770 lines) should split its run manual from its history. Not needed for coherence; left to the evaluation owner.
- **Unresolved:** whether the request's open-research framing should appear in VISION. Proposed as a VISION wording question, not a constitutional one. It is not in M1.
- **Evidence limit.** The duplication counts and section word counts come from a read-only inspection pass and spot checks. Restatement counts are approximate, and the conflicts listed in §2.6 were each verified by opening the cited text.
