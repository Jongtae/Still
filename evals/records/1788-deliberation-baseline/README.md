# #1788 Deliberation baseline: plan depth vs outcome, time and owner correction

Counts and patterns only; no owner text, memory text or plan reasons are quoted. Raw tables: [`counts.md`](counts.md),
regenerated with `python3 -I evals/deliberation_baseline_1788.py <copy of quickstart.db>` (read-only, no model call).

## Data and window

- One read-only `.backup` copy of the owner's store taken 2026-12-10; the copy was analysed and deleted.
- Works with an orchestrator plan or fallback: 3,016 (2026-09-27 to 2026-12-10). The plan's `effort` is recorded only from
  2026-10-12, so every effort table uses the **2,695 Works since then; 2,443 have a plan** (252 are fallback-only).
- Scopes are kept apart: **owner-typed** (`jobs.owner_typed=1`): 861 delegated, 45 direct plan replies, 91 fallback;
  **not owner-typed** (scheduled, line, automatic): 1,537 delegated, 161 fallback.
- Intervals are Wilson 95%. "Reached" is the last attempt's goal-judgment outcome. A Work that ends `effect` (151 owner-typed, 482 other) usually *was* judged, as not reached
  (`STOP_EFFECT` is set when the attempt was not reached and an effect was recorded), so `reached / judged` counts them as misses; `owner` stops
  and unjudged ones drop out of it. Both rates are lower bounds on success, since an effect is not a failure.
  `owner_typed=1` is the stored flag and is broader than the store's own owner-words test (many web rows have `owner_words` NULL).

## What the fields mean (checked in code)

`planned.model` is the model **after** the #947/#1008/#1380 floor; `lifted_from` is set only when the floor replaced the plan's
pick (14 Works). `account_change`, `owner_situation`, `technical_work` are the plan model's own booleans. `response_timing`:
`routed` is claimed-to-routing-done, recorded **before** the plan call (`work_executor.py`: `record_stage(...'routed')` precedes `orchestration.first`), so it is **not** planning time; `finished` is claimed-to-terminal, `plan_reply` is claimed-to-direct-reply.

## Findings

1. **The records cannot separate planning time from worker time.** `routed` (median 12 s on direct-reply plans, 1 s on delegated ones) is recorded
   before the plan call, and the plan is asked partly in parallel (`_plan_again_early` documents a ~19 s inline plan call), so no stage measures what a
   deliberation step costs. Observed: a direct plan reply finishes in a median 24 s (n=45), owner-typed delegated Works in 126 s, all delegated 148 s.
2. **Deeper effort costs 2 to 3 times the time and does not buy a better judged outcome, once the plan's own flag is held fixed.**
   Owner-typed delegated, reached / judged: situation flag low 90% (n=67), medium 89% (129), high 79% (62); account flag low 78% (9),
   medium 56% (57), high 51% (100); no flag low 91% (81), medium 86% (58), high 90% (10). Median finished, situation: 87 s, 126 s, 211 s;
   account medium vs high: 133 s vs 244 s. Same worker and model, effort varied (codex gpt-6.1-sol, owner-typed; here `reached / all`, which counts effect and owner stops
   as misses and does not hold the flags fixed): 88% low (n=56), 74% medium (153), 50% high (103); median finished 82 s, 113 s, 274 s. Owner correction/retry after: situation high 17% [10–28]
   against 6–8% at low/medium, also 23% for gpt-6.2-astra high (12/53) and 3/10 for claude-code sonnet high; small samples, but deep rows are the ones with higher correction.
   **This is not causal**: the plan picks high effort for work it judges harder, so higher effort stands in for unobserved difficulty
   (selection). It shows the choice is not buying outcome on the records' measures; it does not show high effort is wasted.
3. **Under-deliberation is not visible as a cheap-start penalty.** Owner-typed first attempts at low or medium effort: 477, re-delegated 19%
   [16–23]; deep (high or above): 251, re-delegated 23% [18–28]. Owner correction/retry afterwards, re-delegated Works only: cheap 10/92 = 11% [6–19], deep 7/57 = 12% [6–23]: a miss draws a
   similar correction rate at either depth. Re-delegation mostly keeps the same depth (all delegated Works, owner-typed or not, since
   2026-10-12: 324 same, 121 deeper, 13 shallower); Works that went deeper ended reached 59/121 (49%) against 181/324 (56%) for same depth. Deeper retries are
   probably chosen after worse misses, so this is selection, not evidence that deepening fails. The cheapest model class (`gpt-5.6-luna`, mostly low effort) re-delegates most (19/47, 40%) yet reaches 81% (all efforts; low alone 32/39 = 82%, median 43 s). Time to finish after a miss was not measured separately.
4. **Extra attempts are where time goes, and first-attempt depth does not predict them.** Works with more than one plan row: 441 of 2,443, median
   268 s against 129 s for single-attempt Works (extra attempts include re-plans and steers). Owner-typed delegated, 4 or more attempts: reached 17%
   (n=30, median 622 s). Stop codes `limit` and `budget` are 100% and 90% re-delegated: loops that ran out, not first choices that were wrong.
5. **The floor is a very small natural experiment**: 14 lifted Works (re-delegated 2, reached 9). Too few to say anything about forcing depth.
6. **Direct reply vs delegate**: 45 owner-typed direct plan replies, corrected afterwards 3/45 (7%, [2–18]), no re-delegation by construction. Fallback
   (default AI ran the raw request, plan unavailable): 91 owner-typed, corrected 1/91 and finished in a median 38 s, but fallback is caused by
   judgment outages and has no evaluation, so it is not a comparison group.
7. **Scheduled and line runs** (1,537) differ from owner-typed: owner correction/retry 3% [2–3] vs 9% [7–11]. They are mostly plan-flagged account-changing (1,082 of
   1,537), which makes the flag a weak proxy for impact and reversibility here: it does not separate routine from consequential.

## Where the records cannot answer

- **Counterfactual quality.** No Work ran twice at different depth, so "cheaper would have done the same" is untested. Findings 2 and 3 are associations.
- **Owner correction is a thin signal.** correction/retry follow-ups are 9% of owner-typed delegated Works (steer 6%, reference 28% are other relations); silence is not satisfaction, and an owner who
  corrects in prose without a recorded relation is missed. A Work that costs 220 s and satisfies nobody looks the same as one that satisfied.
- **"Reached" is partial.** `owner` stops (71 owner-typed) and unjudged ones carry no verdict, and an `effect` stop counts as a miss though the
  effect may be the goal. In the account stratum at high effort 100 of 156 Works were judged (64%), and the 51% includes effect stops.
- **Turn counts** are tool-step rows (no per-turn count is stored; `turn_provenance` holds 49 records); token and money cost are not recorded for most Works.
- **Uncertainty, novelty, value of information** are not recorded anywhere. Impact/reversibility exist only as the three plan booleans and `effect_state`.
- Model names change over the window (gpt-5.6 to gpt-6.x), so model-level rows mix generations; effort rows are the cleaner axis.

## Recommendation

**Not yet: a controller is not warranted from this baseline, and the records cannot say what a better one would gain.**
Observed: deep effort costs 2 to 3 times the time inside a flag stratum with no better judged outcome. Not observable: what the plan step itself costs
(finding 1), whether cheaper effort would have given the same result (no counterfactual), and quality beyond the thin correction signal. A controller
trained or validated on this data would learn plan-selected difficulty, not the benefit of depth.

Smallest next step the records support: measure before building. (a) Record a plan-start timestamp so planning time is separable. (b) If the owner
wants the counterfactual, run a small budgeted opt-in A/B (same request class, low vs high effort) under the live-model budget rule. (c) Ask the plan for
a stated uncertainty and keep `account_change` etc. as the impact/reversibility proxy. Of the six signals the records supply today: **impact and
reversibility** (weakly: three plan booleans, `effect_state`; the account flag marks 1,082 of 1,537 scheduled Works, so it barely discriminates there) and
**time sensitivity** (queue/stage timings; no deadline field). They cannot supply **uncertainty, novelty or value of information**.

Source basis. The argument for estimating the value of a computation before spending it, and stopping when its expected gain falls below its time
cost, is Russell & Wefald, *Principles of metareasoning*, Artificial Intelligence 49 (1991), and *Do the Right Thing* (MIT Press, 1991); cited from the
bibliography, not re-read for this record. Current adaptive-compute work, read at abstract level only (arXiv abstract pages, 2026-12-10): Snell et al. 2024
(2408.03314: effectiveness of test-time compute varies with prompt difficulty; compute-optimal allocation per prompt); Ong et al. 2024 RouteLLM (2406.18665:
routers trained on human preference data); Chen, Zaharia, Zou 2023 FrugalGPT (2305.05176: learned cascades); Chen et al. 2024 (2412.21187: overthinking, effort
spent on easy problems with little benefit). The relevant point from these: each learns or estimates difficulty from labeled outcomes, which is the input this
store lacks (conclusion above); none of the abstracts states a calibration requirement, so that reading comes from the learning setup, not a quoted claim.
