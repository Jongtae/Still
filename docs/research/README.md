# Research and concept sources

This directory preserves owner-facing research, concept proposals and their review records. Publication here does not activate implementation or amend current canonical contracts. Read [AGENTS.md](../../AGENTS.md) and the [Development Constitution](../development-constitution.en.md) for current contribution rules. Historical sources may contain recommendations superseded by later owner decisions.

## Status ladder

Owner decision 2026-12-10 (D5 on [#1799](https://github.com/Jongtae/Still/issues/1799)). Each document below carries one stage. A stage describes the evidence, not permission to build.

| Stage | Meaning | Where it lives |
| --- | --- | --- |
| R0 Question | An owner or contributor question | Issue |
| R1 Hypothesis | A stated, falsifiable claim with working names | Research document |
| R2 Review | Literature and existing-solution review (C15), with the scope actually read | Research document |
| R3 Experiment | Code or evaluation that does not change product behavior | `evals/`, `evals/records/`, scratch branches |
| R4 Result | A dated measurement with sample size and evidence class (C6) | `evals/records/*/README.md` |
| A Adopted | The owner adopted the concept; the canonical contract was amended in the same PR | The contract, linked from here |
| I Implemented | Work under a direct owner request or `next_goal` | Issue → branch → PR |

Rules:

1. A document at R0–R4 never activates work, amends a contract or expands authority.
2. An issue may be opened at any stage, because open is not active. An issue that introduces a new runtime concept states which adoption decision (A) it depends on, or asks for one.
3. Shipped behavior is described in its canonical contract no later than the PR that ships it ([Development Governance](../development-governance.en.md#governance-controls)).
4. A dated document is not rewritten (C12). When it is overtaken, its row here and a note at its top record the later state, with the date and the superseding PR.

## Source documents

| Document | Purpose / status |
| --- | --- |
| [Embedding retrieval spike (#403)](embedding-spike-403.en.md) | **Stage:** R4. Closed no-go; the condition for reopening. |
| [Presence and Settings UX](presence-and-settings-ux.ko.md) | **Stage:** R2; adopted parts in the Presence contract (A). Preserved Korean research source, not a statement of current shipped behavior. |
| [Secretary agency specification — 2026-09-26](secretary-agency-spec-2026-09-26.ko.md) | **Stage:** R1–R2; adopted parts in the Secretary Agency Contract (A). Preserved owner-facing source; consult current canonical contracts for adopted scope. |
| [Owner model and decision journal — 2026-09-28](owner-model-and-decision-journal-2026-09-28.ko.md) | **Stage:** R1–R2. Preserved research and concept source. |
| [Skill supply and execution — 2026-10-01](skill-supply-and-execution-2026-10-01.ko.md) | **Stage:** R2. Historical research; current implementation was separately inspected for the new concept paper. |
| [Role ontology and mandate — v0.3](role-ontology-and-mandate-2026-10-05.ko.md) | **Stage:** R1–R2. Owner-centered multi-role concept proposal revised through rounds 11–20. Practical reuse, not novelty, is the objective. No runtime activation or canonical-contract replacement. |
| [Memory telling — 2026-10-30](memory-telling-2026-10-30.ko.md) | **Stage:** R4; adopted (A). Evidence behind #422: how memory is told, ended and shown in use; adopted rules live in the Secretary Agency Contract #422 amendment. |
| [Memory and dream experiments — 2026-10-22 to 11-05](memory-and-dream-experiments-2026-10-22-to-11-05.ko.md) | **Stage:** R3–R4. Aggregate results of the offline replays M1–M5 and m7–m11 behind #205 D2, #217, #402, #416, #442, #495 and #496; the owner's data, test sets and judgments stay private on the owner's machine. |
| [First conversation and context gathering — 2026-10-31](first-conversation-design-2026-10-31.ko.md) | **Stage:** R1–R2. Codex-drafted design with Claude's review: first-conversation flow, context slots, question budget, Korean phrasing, a `SKILL.md` draft and success metrics. Not activated; the draft skill is not installed (#846). |
| [Reuse and reference register — v0.2](role-ontology-reuse-2026-10-05.ko.md) | **Stage:** R2. Twenty-one source records and ten adoption/adaptation/deferral decisions, including current code seams and explicit evidence limits. |
| [Durable Cognition map — 2026-12-10](durable-cognition-2026-12-10.ko.md) | **Stage:** R1–R2; later state noted at its top (#1785 adopted in the Memory contract, A; #1796 and #1787 adopted 2026-12-10 (#1820, A)). Research map (#1786): Still's decision, belief and effect layers against TMS, metareasoning and sagas, with file:line evidence, SPAB coverage and roadmap. Working names only; selects nothing and adds no runtime concept. |
| [Entrusted stewardship — 2026-12-12](entrusted-stewardship-2026-12-12.ko.md) | **Stage:** R1–R2, with aggregate R3–R4 replay results from the owner's machine (#1826); adopted (A) in the [Secretary Agency Contract](../secretary-agency-contract.en.md#entrusted-stewardship-terms-confirmation-lifecycle-and-ledger-1829) (#1829). Proposal: an entrusted line with owner-confirmed terms (target, benchmark, horizon, review) linked to a standing delegation whose loss caps code enforces, so the owner states outcomes and the owner's AI designs, runs, settles and learns; asset management is the reference case. Builds on the Mandate research's case B. Adds no runtime concept and selects nothing. |
| [Governance 2.0 audit — 2026-12-10](governance-2.0-audit-2026-12-10.en.md) | **Stage:** Decided: D1–D8 accepted 2026-12-10 and applied by #1804, #1808, #1809, #1812 and the M6 PR. Proposal (#1799): governance map in six areas, precedence, Keep/Change/Consolidate/Retire, Adopt/Adapt/Build ownership matrix, research status ladder and owner decision points D1–D8. Amends nothing and activates nothing until the owner decides. |
| [Training memory and experience into a local model — 2027-01-02](local-parameter-training-2027-01-02.ko.md) | **Stage:** R2–R3. Plain-Korean explanation (#2358, part of #2348) of the ordinary LoRA baseline run on the owner's Mac: material, settings, tests, failures, limits and steps to repeat, plus untested methods beyond LoRA and what the GPT and Claude services offer. The runs had no result when it was written. Activates nothing. |

## Editorial resources

[Writing Review Agent Pack v0.2](writing-review-agents.en.md) contains eight reusable perspectives, substantive reuse gate V7 and practical-application gate E6. Definitions are writing content, not installed independent agents.

The [instruction-only writing-review example](examples/writing-review/SKILL.md) packages the same personas and review criteria into one skill with three text resources. It is stored here as a documentation example; it was not installed, enabled or tested in the Still runtime. There are no executable scripts or tool/permission declarations.

The [second-cycle review record](role-ontology-review-cycle-2-2026-10-05.ko.md) records ten additional actual revisions, F29–F48, resolution of the substantive reuse omission F28, and two final persona verdicts against one manuscript/source/adoption/criteria bundle. Execution was one model performing sequential role-separated review, not independent professional or multi-model review.

The [first-cycle record](role-ontology-review-2026-10-05.ko.md) is preserved as historical evidence. Its v0.2 publication-ready approval was reopened after F28 and must not be treated as current approval. Use the second-cycle record for the v0.3 editorial decision.

The owner-delivered v0.3 archive preserves the input documents, prior v0.2 archive, all additional snapshots/diffs/findings, reference and adoption JSON, individual persona prompts, Word export, static checks and exact approved-bundle manifest. This repository retains the final text, reference register, reusable content and compact review records rather than every intermediate snapshot or binary Word export.

Editorial approval, repository checks, merge status and observed product operation are different evidence classes. Issue #1019 and PR #1020 are the source of publication status. No active goal, delivery plan, account operation, runtime dependency or authority boundary is changed by these documents.
