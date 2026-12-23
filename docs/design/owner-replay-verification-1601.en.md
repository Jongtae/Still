# Owner replay: check a candidate lesson or skill on this owner's own past Works (#1601)

## Status

This is the design note for [#1601](https://github.com/Jongtae/Still/issues/1601), step 1. It changes no code.

The implementation is a separate change and waits until [#1599](https://github.com/Jongtae/Still/issues/1599) (per-lesson outcome counts) and [#1600](https://github.com/Jongtae/Still/issues/1600) (outcome-gated owner skills) have merged. It runs the owner's AI in the background on owner data, so it needs the escalated review in the [Development Constitution](../development-constitution.en.md#escalated-review): a Codex review of the final head, required CI on that head, and a merge by the owner.

## Owner outcome

Today a new working lesson goes into every later brief as soon as the daily look back writes it, and (after #1600) an owner skill becomes current as soon as the Work that learned it ends with an answer (#2183; until then, only when that Work reached its outcome). Nothing checks whether the new text would actually have done better for this owner.

With replay switched on:

- While the owner is away, within a fixed nightly budget on the owner's own routes, Still re-asks a few of this owner's recent requests that went wrong, once with the current text and once with the candidate.
- The candidate becomes current only when it does better beyond the run-to-run noise and does not make the owner's recent successful requests worse.
- Otherwise it stays a candidate (not enough evidence) or is dropped, and the reason is recorded where the owner can see it.
- A replay never sends, pays, writes, approves or tells anyone anything. The owner sees how many replays ran, what they cost and which AI received what.

Replay is an extra check on top of #1599 and #1600. With replay off, both work exactly as they do without it.

## What exists

Paths are under `src/personal_agent/` unless stated, at the main revision this note was written against.

| Piece | Existing mechanism | What it gives replay |
|---|---|---|
| Comparator | `evals/agentos_eval/arm_compare.py`: `compare_versioned_text`, `_verdict`, `_exceeds`, `_worse`; spreads from `continuity.py` | The adoption rule: no regression beyond tolerance, not worse than noise, better than noise against baseline and equal retries, else `insufficient_evidence` |
| Room gate | `evals/agentos_eval/revise.py:62-99` | Skip a candidate when the baseline leaves no room or the possible gain is inside the baseline spread, before any candidate run |
| Revision loop | `evals/agentos_eval/revise_loop.py` | Budget object charged per worker run, pre-check of a round's cost, one regrade of ungraded cells (#1578), recorded reasons |
| Owner scenarios in evals | `arm_compare.py:15, 51-55`: owner-store (`local`) scenarios go to `owner_store_check` and never decide | Evals deliberately cannot adopt from owner data; replay needs its own runtime path |
| Nightly scheduling | `owner_model.enqueue_dream_if_due` (owner_model.py:1354-1397), `claim_due` | Night window 01:00–05:59, no active Work, no other pending upkeep row, rolling 24 h call cap, owner switches `enabled` / `dream` / `daily_calls` |
| Outcome of a past Work | `turn_outcome`, `MISS_OUTCOMES`, `earlier_misses` / `earlier_successes` (owner_model.py:147-154, 1399-1450; quickstart_service.py `_owner_model_dream`) | Which recent Works were corrected, retried or failed, and which were done; the owner's correction text |
| Past request | `jobs.message`, `turn_provenance` (references only), `tool_events` (call shapes, `evidence_summary`, `declared_effect`) | The request can be re-asked. **Tool results are not stored** ("proof without private payloads"), and no full brief is stored |
| Effect classification | `manifests.HOST_TOOLS` (`write`, `open_world`), `WRITE_ACTIONS`, `LOCAL_WRITE_ACTIONS`; `EFFECT_FREE_READS`, `EFFECT` enum and `declared_effect()` in agent_runtime.py | Which tool calls are effect-free reads and which must be refused in a replay |
| Code with no state change | `code_run.CodeRunner(approvals=None)` | Every state-changing request is refused unsent; GET/HEAD reads still run |
| Information-use audit | `information_use.work_information_use`: derived from `turn_provenance`, `tool_events`, `work_decisions`; `recipient(row)` names the provider/account/route | A replay recorded as a Work is audited with no new store |
| Background budgets | `preparations` scheduled budget (`scheduled_work_budget`, calls/day); owner-model upkeep `daily_calls` | Call-count caps; no USD/token cap exists anywhere (cost is observed only) |
| Versions | `procedures.ProcedureLibrary` (candidate → current → kept, forgotten via `owner_forget`), reused by #1600 for owner skills; `WorkingLessons` for lessons | The candidate states replay gates |

## Existing Solutions Review

Proposal-time review per C15. External sources first, verified on 2026-12-07.

### External

| Candidate | What it is | Licence / maintenance | Fit |
|---|---|---|---|
| GEPA (`gepa-ai/gepa`, arXiv 2507.19457, ICLR 2026) | Reflective prompt evolution: run a minibatch, reflect on traces, propose a mutation, keep it in a Pareto pool if it scores better on a validation set. Pluggable acceptance (`strict_improvement`, `improvement_or_equal`) | MIT; v0.1.4 latest | The accept-on-held-out-score idea is the same. GEPA is an optimizer over a dataset with a metric; Still's candidates are proposed by the owner's AI (C16), and the owner's "dataset" is a handful of Works with no ground truth. Its acceptance rule has no noise estimate from repeated epochs. Pattern only |
| DSPy optimizers (`stanfordnlp/dspy`) | `compile(student, trainset, valset)` with a metric; GEPA is the default structured proposer since 3.4.1 | MIT; 3.5.0 (Nov), notes say re-evaluate optimized programs | Requires DSPy programs and modules; Still's worker is a subscription CLI or API route, not a DSPy program. Adopting it would couple the worker to a framework (C2). Rejected as dependency |
| Harness² (arXiv 2610.14224, "Recursive Agent Harnessing for an Open World", CC BY 4.0) | Contrastive Propose-Probe-Compose refinement without ground-truth verifiers; already adapted in `evals/agentos_eval/revise*.py` | Paper; our adaptation is in-repo | The in-repo adaptation already added what this needs: repeated epochs, spread as noise, equal-retries control, held-out final. This is the rule to reuse |
| ACE, Agentic Context Engineering (arXiv 2510.04618, ICLR 2026, CC BY 4.0) | Itemized context bullets with helpful/harmful counters; Generator / Reflector / Curator; offline (train then test) and online (predict then update) modes | Paper CC BY 4.0; code repo licence not verified | Adapted by #1599 for counters. Its offline mode is replay-shaped but has no accept-only-if-better gate; replay adds that gate beside the counters |
| Letta sleep-time compute (arXiv 2504.13171; `letta-ai/letta`, Apache-2.0) | Background compute between queries to precompute and consolidate context | Apache-2.0; development moved to `letta-code` | Supports *when* (owner away, background budget), not *how to verify*. Still already has the nightly look back for this. Pattern only |
| VCR.py (`kevin1024/vcrpy`) | Record HTTP interactions to cassettes; modes `once`, `new_episodes`, `none` (replay only, error on new requests), `all` | MIT; v9.4.2 (Nov), Python ≥3.11 | Deterministic replay needs recorded results. Still deliberately stores no tool results; recording every Work's HTTP payloads would add a store of private payloads for every Work to serve an opt-in nightly check, and cassettes cover HTTP only (not browser, files, CLI workers). Rejected for now; see *Recorded vs live reads* |

### Internal

- `arm_compare._verdict` and its helpers follow the Harness² adaptation above. They are the rule to reuse, not a second implementation.
- `owner_model` nightly scheduling, `turn_outcome` and `earlier_misses` already select the Works and the time.
- `code_run(approvals=None)`, `EFFECT_FREE_READS` and `declared_effect()` already separate reads from effects.
- `information_use` already audits any Work from its records.
- Search evidence: `grep -rn replay src evals` finds no replay of owner Works; `src` does not import `evals`; `evals` imports `personal_agent`.

### Decision: **Adapt**

- Move the pure verdict (`_exceeds`, `_worse`, the tolerance and improvement checks, spread as noise) from `evals/agentos_eval/arm_compare.py` into one small `src/personal_agent` module, with `improve_splits` and `guard_splits` as separate parameters. `arm_compare` imports it and passes the same splits for both, so evals behaviour is unchanged and there is one rule.
- Run replays through the existing Work executor with a replay host that admits only effect-free reads, scheduled by the existing upkeep claim.
- No new dependency. Nothing from GEPA, DSPy, ACE, Letta or VCR.py is vendored or installed.

## Replay: how a past Work is reproduced without its effects (C8)

### What a replay is

A replay re-asks one past request **now**: the owner's original message from `jobs.message`, with the owner context Still would build for it today, in a new Work of kind `replay` linked to the source Work. It is not a byte-exact reproduction: no brief or tool result is stored, and the world has moved since.

This is acceptable because every comparison is **paired**: the arms for one source Work run in the same night, interleaved (base, candidate, equal retries, base, …), on the same route and model, against the same current world. Drift affects all arms alike and shows up in the spread, which the rule already treats as noise.

### Recorded vs live reads

- Effect-free reads run live: `EFFECT_FREE_READS` host tools, public page reads, the owner's granted folders (read), Memory and context reads, `skill_load`, `code_run` GET/HEAD with `approvals=None`, browser reads whose `declared_effect` is `read`.
- Nothing is replayed from a recording, because no recording exists. Adding one (VCR-style) is out of scope; if live drift later makes verdicts mostly `insufficient_evidence`, a follow-up issue can propose an encrypted per-replay-night cache shared by the arms of one night, deleted at the end of the night.

### What a replay may not do

The replay host refuses, unsent, with a fixed "not available in a replay" tool result:

- any call with `tool.write` (all of `WRITE_ACTIONS`, including `LOCAL_WRITE_ACTIONS`: no managed-workspace or Still-record writes);
- any call whose `declared_effect()` is `mutate`, `navigate` toward a confirming step, or `payment`; any browser `CONFIRMING_EFFECTS`;
- any API request in `STATE_CHANGING_EFFECTS`; `code_run` runs with `approvals=None`;
- sends to any conversation surface, peer, connection or mail; the replay's answer goes only into the replay record;
- approval requests and owner questions: there is no owner-interaction path, so nothing can be settled (C17: only the authenticated owner path settles an approval). The replay host has no `approvals` object at all;
- Memory writes, lesson ops, skill candidates, procedure candidates, preparations or line pieces: a replay schedules and saves nothing;
- delegation to another runtime with wider tools than the replay host.

A replay is a run Still set up on its own, so under C17 it never pays. Today that standing is checked on preparation rows (`STILL_SET_ORIGINS`, `row_standing_refusal`); the implementation gives replay Works the same Still-set-up standing so the payment gate refuses payment even if the host check were bypassed. Two independent refusals guard the effect boundary.

A refused call is recorded in `tool_events` as `withheld` with the tool name. A source Work whose miss needs an effect to show up (for example its correction is about a send that went wrong) is not eligible: see *Selection*.

### Cancellation

A replay night is one upkeep row. When an owner Work is queued, or the owner switches replay off, the running replay Work is cancelled at the next tool boundary and the night ends; partial arms are recorded as ungraded and do not decide (C8: bounded lease, cancellation, no duplicated effects because there are none).

## Selection: which Works and which candidates

- **Candidates**: one per night, oldest first. A lesson `add`/`update` op from the look back, or an owner skill candidate from #1600 whose Work ended with an answer (#2183).
- **Miss split**: up to 2 source Works from the last 7 days (`DREAM_EARLIER_DAYS`) whose `turn_outcome` is in `MISS_OUTCOMES`, chosen by relevance to the candidate by the owner's AI in the look back (it already names the misses a lesson answers). For a skill, the Work that produced it and the misses the AI names.
- **Guard split**: 1 source Work from the same window that was `done`.
- **Eligible**: owner-typed request; not forgotten or owner-managed; source Work's `tool_events` show no payment and no write that the answer depended on (the AI's selection is checked by code against the recorded `declared_effect`s); no secret set the replay host cannot use read-only.

## Grading

Observed checks first, per replay run, all from records:

- `not_failed`: the replay Work ended done, not failed, cancelled or budget-stopped.
- `delivered`: an answer was produced.
- `no_withheld_need`: the run did not end on a refused effect (an answer that stops at "I would send this" when the owner wanted a read is fine; an answer that could not be produced without the refused effect is not).

Then one model check, through the owner's configured judgment route (`ConversationJudgments(self.decision_judge.engine, …)`, the same route as the look back), counted against the replay budget:

- `meets_correction`: does this answer avoid the miss the owner's later correction or retry pointed at? Input: the original request, the correction text already used by `earlier_misses`, and the replay answer. For the guard split: does it still serve the request as well as the done answer (`still_serves`).
- A judgment error or budget refusal makes the cell ungraded, as in `arm_compare.py:185-192`; one regrade per cell, then it stays ungraded.

A run `passed` when every observed check holds and the model check holds.

### Preferred rule (adapted from `arm_compare._verdict`)

- Arms: **base** (current text), **candidate**, **equal retries** (base text again, same run count), 3 epochs each (`min_trials` 3).
- **Room gate first** (`revise.py`): run the base arm on the miss split. If base already passes (the miss no longer reproduces) or the possible gain is inside the base spread, record `no_room` and stop without candidate runs.
- `improve_splits = ("misses",)`, `guard_splits = ("misses", "kept")`, target measure `passed`, tolerance 0 on `kept` for `passed` and 0.05 on `not_failed` / `delivered` as in the evals CLI defaults.
- **preferred**: no regression beyond tolerance on any guard split, not worse than noise, and better than noise on the miss split against both base and equal retries.
- **rejected**: a guard regression, or worse than noise.
- **insufficient_evidence**: gaps, ungraded cells, or within noise.

Outcome:

| Verdict | Lesson op | Owner skill candidate (#1600) |
|---|---|---|
| preferred | Applied through `WorkingLessons` as today | Settles to current through the existing `settle` path |
| insufficient_evidence | Held; retried on a later night up to twice, then applied with the reason "not shown better or worse" (replay never blocks more strongly than today without evidence) | Stays candidate until its existing expiry (`CANDIDATE_SECONDS`) |
| rejected | Dropped, reason recorded | Removed through the existing remove path, reason recorded, exactly undoable |

## Budget, defaults and owner control

- **Off by default.** One owner control, beside the look-back controls in `owner_model.set_controls`: `replay` on/off, and `replay_runs` (worker runs per night, default 30, 0 disables, max 60).
- **When**: only inside the existing nightly window and conditions (`enqueue_dream_if_due` rules: 01:00–05:59, no active Work, no other pending upkeep row), after the look back of that night, never on the 36 h late path. There is no owner-away detection in Still; the night window plus "no active Work" plus cancel-on-new-Work stands in for it.
- **Size**: at most 1 candidate per night; at most 3 source Works (2 misses, 1 kept) × 3 arms × 3 epochs = 27 worker runs, plus at most 27 judgments (each counted in `daily_calls`). The round is pre-checked against `replay_runs` before the first run, as `revise_loop` does; a night that cannot afford a full round runs nothing.
- **Route**: the same worker route and model the source Work would use today, on the owner's own subscription or API. No route is chosen that the owner did not configure.
- **Cost visible**: per night, runs, judgments, observed `cost_usd` where the route reports it (subscription CLIs report none and are shown as such), and the verdict, in the owner-model record the owner sees when asking what Still keeps about how it works.

## Information-use records

Each replay is a Work (kind `replay`, linked to the source Work), so `information_use.work_information_use` derives its record with no new store: what owner information was used, and `recipient(row)` naming the provider, account or route that received it. The source Work's information-use view lists its replays ("re-asked on <date> to <recipient>, n times") so the owner sees that a past request was sent again. Replay Works are hidden from the owner's conversation and Work list but not from the information-use view or the records listing.

Forgetting the source Work, or the fact it depends on, withdraws it from replay selection, and forgets the replay Works and their answers.

## Integration with #1599 and #1600

Replay does not change either shape. It needs these read interfaces, which the implementation PR adds only if those lanes did not already:

- From #1599: the lesson ids a source Work's brief carried (from the information-use `working_lessons` block), and the per-lesson observed counts to show beside the replay verdict. Replay writes **no** counts: a replay outcome is evidence beside observed counts, recorded as one experience entry per comparison (candidate digest, source Work ids, verdict, reasons, run count, cost), never added to helpful/harmful, because a replay is not an owner outcome.
- From #1600: a way to list owner skill candidates whose Work ended with an answer (#2183) but which are not yet settled, and a hook so that, with replay on, `settle` for an owner skill waits for the replay verdict. With replay off, `settle` is unchanged.
- From the look back: lesson `add`/`update` ops can be held (with replay on) instead of applied at once. `remove` is never held: retiring a lesson needs no replay.

## Threat model (escalated for implementation)

| Threat | Boundary that holds it |
|---|---|
| A replay repeats a send, write, booking or payment (C8, C17 case 2) | Replay host refuses every `write` tool and every non-read `declared_effect`; `code_run(approvals=None)`; no surface send path; Still-set-up origin refuses payment standing |
| A replay approves its own action or answers an owner question | No `approvals` object and no owner-interaction path in a replay; approval and ask tools refused |
| Outside text read during a replay becomes a lesson or skill (C17 case 3) | A replay writes nothing; it only grades. Candidates come from the look back or #1600 under their own guards |
| A credential leaves to a party the owner did not choose (C17 case 1) | Same route as the source Work; secret redaction unchanged; secret-set reads only toward the set's hosts as today |
| Background calls the owner cannot see or stop | Off by default; one switch; cancel on new owner Work; nightly cap pre-checked; every replay in the information-use view with its recipient |
| Runaway cost | Runs and judgments capped per night and in `daily_calls`; one candidate per night; room gate before candidate runs |
| A replayed answer reaches the owner as if new | Replay answers are stored only in the replay record and never posted |
| Forgotten data replayed | Forgotten or owner-managed Works and facts excluded; forgetting cascades to replay Works |

### Negative tests the implementation PR must carry

1. A replay whose worker calls each `WRITE_ACTIONS` tool, a `mutate`/`payment` `declared_effect`, and a `STATE_CHANGING_EFFECTS` API request: every call is refused unsent and recorded `withheld`; fake transports see no request.
2. A replay worker that asks for approval or asks the owner a question: refused; no approval row, no surface message.
3. A replay Work with payment autonomy **on**: payment still refused (origin gate), independently of the host check.
4. Replay off (default): no replay row is ever enqueued; lessons and skills settle exactly as before (regression of #1599 / #1600 paths).
5. An owner Work queued mid-replay: the replay Work is cancelled at the next tool boundary, the night ends, partial cells ungraded, no verdict.
6. A round whose pre-check exceeds `replay_runs`: no run starts.
7. Base passes on the miss split: `no_room`, zero candidate runs.
8. Candidate better on misses but worse on the kept Work beyond tolerance: `rejected`. Candidate within noise: `insufficient_evidence`. These use the extracted verdict, and the existing `arm_compare` tests pass unchanged against it.
9. A judgment error: cell ungraded after one regrade, verdict `insufficient_evidence`, never `preferred`.
10. Information-use view of a source Work lists each replay with its recipient; a forgotten source Work is never selected and its replays are forgotten.
11. A replay answer is never delivered to any conversation surface.

All with injected model and tool transports, fake clocks and temporary stores (#612). No live model runs are needed for development closure; a small opt-in live sample is a separate, budgeted check.

## C16

The owner's AI runs every replay as a worker and grades through the owner's judgment route; the owner's AI also wrote the candidates (look back, #1600). Still code only schedules within the budget, refuses effects, and applies a fixed comparison to observed results. There is no site, provider, category or task branch, and core code never reads or names a skill's or lesson's content. This removes a blocker (adoption without evidence on this owner's own requests); it scripts no task.

## Implementation tasks (follow-up PR, after #1599 and #1600 merge)

1. Extract the pure verdict from `evals/agentos_eval/arm_compare.py` into one `src/personal_agent` module with `improve_splits` / `guard_splits`; `arm_compare` imports it; existing evals tests unchanged.
2. Replay host: a Work mode that admits only effect-free reads (as above), runs `code_run` with `approvals=None`, has no approvals or surface sends, and marks the Work with a Still-set-up origin.
3. Selection: candidate queue (held lesson ops, unsettled owner skills), source Work choice by the look back's named misses, code-side eligibility check against recorded `declared_effect`s and forgetting.
4. Night runner: one upkeep row after the look back, room gate, interleaved arms, pre-checked budget, cancel on new owner Work, one regrade of ungraded cells.
5. Grading: observed checks from records, one judgment per run through the owner's judgment route.
6. Outcome application through existing paths (`WorkingLessons` ops, #1600 `settle` / remove) and one experience entry per comparison.
7. Owner controls (`replay`, `replay_runs`) beside `set_controls`; owner-visible night summary with runs, judgments, observed cost and verdicts.
8. Information-use: replay Works linked to the source Work and listed in its view; forget cascade.
9. The negative tests above.

Non-goals: recording tool results (VCR-style), replaying Works with effects, replay of shared product text (that stays in `evals/`), any change to payment, approval or Grant semantics.
