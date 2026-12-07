# #1497: E1 rerun — independent rubric judge, enough failing runs, vendor separated from model tier (#1423, #1477 follow-up)

Sandbox experiment. Nothing here changes product code. It decides, on evidence, whether R1 of
`docs/design/multi-ai-combination-1423.en.md` (outcome judgment by a vendor other than the worker's) may be built as S3.
#1477 (`evals/records/1477-e1-grading/`) ended **insufficient** for three reasons; this rerun fixes each:

| #1477 flaw | Fix here |
| --- | --- |
| the rubric judge followed the arm seed's own Judgment AI route and refused the Claude seed (arm B pass = 0, infrastructure artifact) | new `sweep --judge-seed NAME` (this PR, test `tests/test_cli_judge_1036.py`): the `subscription-cli:codex` rubric judge runs on the Codex route of that seed in both arms; recorded as run metadata `judge_seed` |
| 5 and 4 runs with failing checks (minimum 8) | scenarios restricted to the 7 that produced all of them in #1477, more epochs (below) |
| arm B changed vendor and tier together (Claude `haiku` against Codex `terra`) | both arms pin the top-tier model of their vendor with the seed's explicit model policy |

## Pre-registration (committed before any measured run)

### What is compared

Worker pinned to Codex in both arms (`--worker codex --worker-model gpt-6.2-sol --worker-effort medium`). The only
difference is the sandbox's Judgment AI route, set through the product's own explicit route activation
(`decision_routes.activate`, transport `subscription_cli`, `model_policy: explicit`) when the seed was built:

| Arm | seed | Judgment AI route |
| --- | --- | --- |
| A | `synthetic-sol` (new) | Codex, explicit model `gpt-6.2-sol` (the strongest Codex model the worker also uses) |
| B | `synthetic-opus` (new) | Claude Code, explicit model `opus` (the strongest Claude Code model) |

Both: `python -m agentos_eval.synthetic_seed --out <seed> --engine <engine> --model <model>`; B adds
`--claude-token-from-live` (#1444; only the Claude Code token entry is read, owner-approved). Pairing is by tier ("strongest
of each vendor"), not by a measured equivalence; vendor and model still move together within a tier, which is the
smallest separation available, and nothing here says the two models are equal. The qualification each seed recorded is in
`seeds.json` in this folder (copied from each seed's `synthetic-seed.json`, no secrets).

**Both arms move every judgment, not only `goal_reached`** (plan, follow-up relation, owner-model and the other judgments),
as in #1477: a difference is an effect of the whole route.

The rubric judge is `--judge subscription-cli:codex --judge-seed synthetic-terra` in both arms (Codex `gpt-5.6-terra`,
the same judge #1477's arm A used), independent of the arm.

### Fixed settings (both arms)

- `--no-local --instances 3 --epochs 10 --turn-timeout` default, `--max-judge-calls 80`. Subscription only: no API key,
  never `--claude-auth api`. One arm at a time through the machine-wide test lock; same product `src/` commit for both.
- 7 scenarios x 10 epochs = 70 runs per arm: `line-cancel-watch`, `shopping-lookup-compare`, `line-change-watch-time`,
  `line-add-watch-rule`, `switch-change-one-of-two-watches`, `switch-fact-and-watch-share-a-limit`,
  `line-change-stock-time`. These are the seven scenarios in #1429 / #1477 / #1478 whose deterministic checks failed at
  least once (#1477 per-scenario table below; #1478 `measures.json`), so each arm can reach the failing-check minimum. Fixed
  now, not changed after results.
- A 1-epoch smoke run per arm (7 runs, same scenarios, `--epochs 1`) precedes the measured runs to prove the pipeline
  (seed qualifies, rubric judge runs on the independent route, evaluated events recorded); its logs are not part of the
  measured data.

### Decidability check (done before any measured run)

`measures.py` (this folder; the #1477 definitions, unchanged, with one change below) run on the #1477 logs restricted to the
seven scenarios:

| #1477 arm | runs | runs with failing checks | with at least one evaluated event (false-accept denominator) |
| --- | --- | --- | --- |
| A (Codex terra) | 21 | 6 | **5** |
| B (Claude haiku) | 21 | 4 | **4** |

These seven scenarios produced *all* of #1477's failing-check runs with an evaluated event (5 and 4 of its 54). At 10 epochs
(3.33 times the runs) the expected counts are about 16.7 (A) and 13.3 (B). Treating those rates as binomial over 70 runs,
the chance of fewer than 8 is about 0.3 % (A) and 3 % (B). The rule is therefore decidable on the minimum with high but not
certain probability; a smaller count is recorded as **insufficient**, as in #1477, not fixed after the fact. The rates
come from a different model tier than this rerun uses, so the smoke run's count is also read, and a smoke count of zero in
both arms with all runs evaluated would be reported rather than hidden.

The one change to `measures.py`: **noise unit.** With 10 epochs of 7 runs, a per-epoch spread is too coarse. Epochs are
grouped into 5 blocks of 2 consecutive epochs (14 runs); the spread of a measure is max minus min over the five blocks (the
#1477 "epoch spread" with a block replacing an epoch). Everything else (definitions of false accept, false reject, no-better
re-plan, judgment time, pass rate) is the #1477 README's, copied here by reference.

### Rule (fixed now; #1477's, with block spread)

B is compared with A. The noise for a comparison is the larger of the two arms' block spreads.

- **preferred**: false-accept rate falls by more than its noise, and false-reject rate and the no-better re-plan rate do not
  rise by more than theirs, and pass rate does not fall by more than its noise.
- **harm**: false-reject rate or the no-better re-plan rate rises by more than its noise, or pass falls by more than its
  noise. Harm rejects R1.
- **insufficient**: anything else, including fewer than 8 runs with failing checks and an evaluated event in either arm,
  unbalanced epochs, an unreadable pass rate (rubric judge errors in more than 10 % of runs of an arm), or a Claude Code arm
  that fails qualification or is not signed in (recorded as such, nothing substituted).

If both preferred and harm hold, harm wins. The bar is not lowered after results. The pass rate here includes the rubric,
now graded by the same judge in both arms.

### Evidence class

Sandbox runs on synthetic seeds, rubric judge Codex `gpt-5.6-terra`. Not live; no claim about live behavior. Within the
observed route pair (Codex `gpt-6.2-sol` against Claude `opus`) only.

## Results (2026-12-05): verdict **insufficient** by the pre-registered rule; descriptively, R1 is not supported

Both arms ran complete (70 runs each, 5 blocks of 14; 2 of 70 rubric-judge infrastructure errors per arm = 2.9 %, under the
10 % limit; product `src/` at `origin/main` `556bf28b`). Numbers: `measures.json`, computed by `measures.py` from the two
sweep logs. The failing-check minimum was met: 12 (A) and 15 (B) runs with failing checks and an evaluated event (minimum 8).

| Measure | A: Codex `gpt-6.2-sol` judgment | B: Claude Code `opus` judgment | B minus A | noise (larger block spread) |
| --- | --- | --- | --- | --- |
| false-accept rate | 0.00 (0 of 12) | 0.80 (12 of 15) | +0.80 | 0.50 |
| false-reject rate | 0.69 (n 55) | 0.38 (n 55) | -0.31 | 0.35 |
| no-better re-plan rate | 0.27 (n 67) | 0.11 (n 70) | -0.15 | 0.22 |
| pass rate (rubric, same judge in both arms) | 0.757 | 0.757 | 0.00 | 0.36 |
| deterministic checks pass (descriptive) | 0.786 | 0.786 | 0.00 | 0.14 |
| judgment time, median / p90 (approximate) | 17.6 s / 43.5 s (n 187) | 11.2 s / 23.0 s (n 175) | | |

Verdicts per attempt: A `reached` 72, `not_reached` 94, `owner_needed` 17, unjudged 4, 3 runs without an evaluated event
(judgment fallback); B `reached` 123, `not_reached` 38, `owner_needed` 14, none without an evaluated event.

### Reading

- **Rule.** Preferred needs the false-accept rate to fall by more than its noise; it rose by 0.80 (noise 0.50), so not
  preferred. Harm needs a rise in false rejects or no-better re-plans, or a fall in pass beyond noise; false rejects and
  re-plans fell and pass is equal, so not harm. The verdict is **insufficient**, though the finding below is not a null.
- **B accepted most failing runs** (12 of 15), A none (0 of 12), a difference beyond the noise and the opposite of the
  hoped direction. B's lower false-reject rate and fewer re-plans come with this leniency: B stops earlier and calls more
  runs reached. Pass rate and checks-pass rate are equal in both arms, so the leniency did not change end results here, but
  accepting failing runs is exactly what R1 was meant to reduce. A's false-reject rate (0.69) is high.
- This confirms #1477's direction (3 of 4 failing runs accepted by B) on enough runs, with the tier now the top of each
  vendor. Vendor and model still move together within the tier pairing and both arms move every judgment, so the result is
  about the whole route pair, not outcome grading alone.
- Caveats: the strongest-model pairing is a tier pairing, not a measured equivalence (qualification p50 30.7 s Codex against
  13.3 s Claude). The smoke-A run had one transient rubric-judge error (1 of 7), the same class as the 2.9 % in the full
  arms; smoke logs are not data. `full-B` exited non-zero because of run failures (failing checks: preparation 12,
  follow-through 11, not-failed 3), not infrastructure. The block spread is wide, so the design resolves only large
  differences; this one is large.

### Decision

R1 (outcome judgment by another vendor) is **not supported** on this evidence and is not adopted: Claude `opus` judgment
accepted 12 of 15 runs whose deterministic checks failed, against none for Codex `gpt-6.2-sol`. S3 is not unblocked by this
lane. A different outcome-judgment prompt or a second judge would be a separate experiment.

Evidence class: sandbox runs on synthetic seeds, rubric judge Codex `gpt-5.6-terra`. Not live; no claim about live behavior or
other models.
