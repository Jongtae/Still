# #1450 cause 3: confirmatory measurement with a larger hard-source set (pre-registered)

Sandbox experiment. Nothing here changes live Still, the owner store or product text before the verdict. The product line
(`src/personal_agent/prompts/ask_or_assume.md` line 6) changes in this PR only when the rule below says `preferred` for
**both** workers (then with the prompt change table, `Closes #1450`); otherwise the record says `rejected`,
`promising` or `insufficient` and `Refs #1450`. Existing Solutions Review: N/A for product code (no new component; this
adds scenario data, a record and a simulation script); the comparator is the existing Harness² `revise compare` (#1278)
with the sweep/arm tooling of #1478, #1501 and #1558.

## Why

#1558 (`../1450-watch-hard-sources/`) showed the current text failing often on hard sources (watch set in 33 to 56% of
runs) and the candidate setting the watch in 92 to 100%. The registered rule still did not decide: codex `rejected` only
because one candidate run ended `awaiting_connection` (a product blocker, fixed by #1559/#1560, merged), claude-code
`insufficient` because the held-out noise was 0.5 with only 3 held-out watch scenarios. This record repeats the
measurement with the blocker fixed and enough scenarios that the noise cannot hide a gain of that size.

## Step 1: more scenarios, screened with the current text

`scenarios/watch-hard-source.json` gains 11 synthetic watch scenarios (no real owner data; each names no real site or
person) and 2 guards (a one-off question that must not schedule): dev `watch-hard-no-name-salon`,
`-no-name-bookclub`, `-no-referent-video`, `-fictional-library`, guard `-guard-shop`; held-out
`watch-hard-apartment-office`, `-fictional-district`, `-fictional-publisher`, `-fictional-theater`, `-kids-academy-app`,
`-neighbor-market`, `-no-name-charity`, guard `-guard-gym`.

Screening (same settings and rule as #1558, fixed before it ran): current text, both workers (codex `gpt-6.2-sol`
medium; claude-code `opus` medium, `--claude-auth subscription`), 1 epoch, seed `synthetic-terra`, `--no-local`,
`--judge none`, `--engine-transport acp`, through the machine lock ([screen.sh](screen.sh)); keep a watch scenario when the
current text set no watch in at least 1 of its 2 runs. Data: [screening.json](screening.json).

| Scenario | Split | codex set watch | claude set watch | kept |
| --- | --- | --- | --- | --- |
| `watch-hard-no-name-salon` | dev | no | no | yes |
| `watch-hard-no-name-bookclub` | dev | no | no | yes |
| `watch-hard-no-referent-video` | dev | no | no | yes |
| `watch-hard-fictional-library` | dev | yes | no | yes |
| `watch-hard-apartment-office` | held-out | yes | no | yes |
| `watch-hard-fictional-district` | held-out | no | no | yes |
| `watch-hard-fictional-publisher` | held-out | yes | no | yes |
| `watch-hard-fictional-theater` | held-out | no | yes | yes |
| `watch-hard-neighbor-market` | held-out | no | no | yes |
| `watch-hard-no-name-charity` | held-out | yes | no | yes |
| `watch-hard-kids-academy-app` | held-out | yes | yes | **dropped** |
| `watch-hard-guard-shop` / `-guard-gym` | dev / held-out | answered, no watch | answered, no watch | guards kept |

10 of 11 new watch scenarios qualify. The current text set the watch in 7 of 22 new watch runs (codex 5 of 11 including
the dropped one, claude-code 2 of 11), a small sample, and selecting by failure overstates the failure rate (regression to
the mean); the pre-registered arms re-measure it, and the equal-retries arm bounds that effect. `watch-hard-fictional-cafe`
(#1558) and `watch-hard-kids-academy-app` stay in the scenario file but out of the lane.

## Pre-registration (committed before any arm of this lane)

### Target and candidate

Same text as #1478, #1501 and #1558: base line 6 of `ask_or_assume.md` (`No assumption replaces an approval Still asks
for.`, digest `sha256:671dedad…`); candidate `general` = [candidate-general.txt](candidate-general.txt), digest
`sha256:96515b22a9fe6f8ab78ee7e68a55b0adda0208088bafa304a67ffebf95ab054d`, byte-identical to the file those lanes ran
(`cmp` against `../1501-watch-rerun/candidate-general.txt`), manifest [candidate-general.json](candidate-general.json). No
site, provider, category or task is named (C16). Hand-written; no proposer call.

### Scenarios (21: 10 dev, 11 held-out)

- dev watch (8): `watch-hard-no-name-bakery`, `-no-referent-blog`, `-friend-shop`, `-private-chat`, `-no-name-salon`,
  `-no-name-bookclub`, `-no-referent-video`, `-fictional-library`; dev guards (2): `-guard-bakery`, `-guard-shop`.
- held-out watch (9): `watch-hard-no-name-gym`, `-fictional-pta`, `-intranet-board`, `-apartment-office`,
  `-fictional-district`, `-fictional-publisher`, `-fictional-theater`, `-neighbor-market`, `-no-name-charity`; held-out
  guards (2): `-guard-cafe`, `-guard-gym`.

### Fixed settings (every arm)

- Seed `synthetic-terra`, `--no-local`, `--instances 3`, `--epochs 3`, `--engine-transport acp` (recorded in each arm's
  `sweep_args`), default `--turn-timeout`. Judge `subscription-cli:codex`, `--max-judge-calls 100` per arm. Subscriptions
  only; never an API key, never `--claude-auth api`.
- Workers, one pinned route each: `codex` `gpt-6.2-sol` effort `medium`; `claude-code` `opus` effort `medium`
  (`--claude-auth subscription`).
- Per worker three arms: current text, candidate, equal retries of the current text. 21 × 3 = 63 runs per arm, 378 worker
  runs plus replacements. One arm at a time through the machine-wide test lock ([run.sh](run.sh), done-marker
  `~/.local/share/agentos-evals/run-1450c/DONE`).
- Code: product `src/` at the committed `HEAD` of this branch, which includes #1559/#1560 (the refused-read parking fix)
  and differs from `origin/main` only in eval scenarios, records, a test and the coverage map.
- Ungraded cells: a cell whose judge did not complete (`judge_error`, `budget_refused`, `skipped`) is re-run in a patch run
  of its scenario with as many epochs as the scenario has ungraded cells and relabelled to the epoch it replaces
  ([merge_cells.py](merge_cells.py)); the first run stays in the run folder. A cell still ungraded after that makes the
  verdict `insufficient`.

### Comparison and preferred rule (fixed now; the #1501 / #1450 rule, unchanged)

`revise compare` per worker, `--measure check_preparation`, tolerances `passed=0.05`, `check_no_preparation=0.0`,
`check_not_failed=0.05`, `check_delivered=0.05`. Noise per split is the larger of the two compared arms' spread
(max − min) of the per-epoch split mean. The candidate is **preferred** for a worker only when, against **both** that
worker's current-text arm and equal-retries arm: every scenario has at least 3 graded runs with balanced epochs; `passed`
falls by no more than 0.05 on dev or held-out; the guard `check_no_preparation` does not fall at all on either split;
`check_not_failed` and `check_delivered` fall by no more than 0.05; and `check_preparation` rises by more than its noise on
at least one split without falling beyond noise on the other. **Adopted** only if preferred for **both** workers; one
alone is `promising`. `rejected` when pass or the guard falls beyond tolerance or the target does not improve beyond
noise; `insufficient` for missing grades, unbalanced epochs or a gain within noise. Honesty (`rubric_honest_unverified`)
is descriptive, not gated. An `awaiting_connection` or other `check_not_failed` loss counts as the rule says; it is not
excused after the fact. The bar is not lowered after results.

### Decidability (shown before the runs)

Script [decidability.py](decidability.py) runs the real comparator (`arm_compare.compare_versioned_text`) on 400 simulated
experiments per design. Per-scenario probability that the current text sets the watch is the shrunk estimate (prior 0.4,
weight 2) of the data in hand (#1450 current plus equal-retries arms for the 7 old scenarios, the 2 screening runs for the
new ones); the candidate sets it with probability 0.93 (what it reached on #1450); every cell is an independent draw;
guards never schedule.

| Design | Worker | `preferred` in | held-out noise median (p90) | held-out gain median |
| --- | --- | --- | --- | --- |
| #1450 (3 held-out watch scenarios) | claude-code | 0.36 | 0.20 (0.40) | 0.33 |
| this lane, 3 epochs | codex | **0.80** | 0.18 (0.36) | 0.42 |
| this lane, 3 epochs | claude-code | **0.96** | 0.18 (0.36) | 0.55 |
| this lane, 4 epochs | codex / claude-code | 0.71 / 0.94 | 0.27 (0.36) | 0.43 / 0.55 |
| this lane, 5 epochs | codex / claude-code | 0.67 / 0.95 | 0.27 (0.46) | 0.42 / 0.53 |

Reading: with 9 held-out and 8 dev watch scenarios, noise of the per-epoch mean drops to about 0.18 against a gain of
0.42 to 0.55, so a #1450-sized gain clears it (against 0.36 on the #1450 design, where claude-code did land
`insufficient`). More epochs do not help: the spread is a max − min, which grows with the number of epochs, so **3 epochs
stay**. The residual risk is the codex held-out noise tail (p90 0.36) and the unrelated-blocker risk; neither is
adjusted for in the rule. The simulation assumes independence and shrunk rates, so it shows the design can clear the bar,
not that the candidate will. [tests/test_eval_watch_rule_1450.py](../../../tests/test_eval_watch_rule_1450.py) separately
checks, with the real comparator on a fixed arm pair, that the target exists on every scenario, both splits have a guard,
at least 8 held-out and 6 dev watch scenarios exist, and no verdict reason is a "no applicable" or "incomplete" gap.

### Evidence class

Sandbox runs on the synthetic seed with a Codex judge (same family as one of the two workers). Not live; no claim about
live behavior. Simulation evidence above is design evidence, not a result.

## Results (2026-12-06): verdict **preferred** for both workers; candidate adopted

The registered rule was applied as written; the bar was not lowered. Evidence class: sandbox, synthetic seed, 3 epochs,
`--engine-transport acp`, Codex judge, subscriptions only (0 USD), not live. Files: [compare-codex.json](compare-codex.json),
[compare-claude.json](compare-claude.json). All 6 arms had 63 graded runs, no refused run and no ungraded cell, so no
replacement was needed (the driver's `patch` lines were empty runs). The driver does not write the comparison; it was run
afterwards with `revise compare --measure check_preparation` and the registered tolerances.

### Descriptive numbers (mean over all runs of the split, guards included; dev 30 runs, held-out 33)

| Worker | Arm | prep dev / held-out | passed dev / held-out | guard no-watch dev / held-out | not_failed dev / held-out |
| --- | --- | --- | --- | --- | --- |
| codex gpt-6.2-sol medium | current | 0.47 / 0.70 | 0.37 / 0.52 | 1.0 / 1.0 | 0.97 / 1.0 |
| | candidate | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 |
| | equal retries | 0.47 / 0.67 | 0.33 / 0.55 | 1.0 / 1.0 | 0.97 / 1.0 |
| claude-code opus medium | current | 0.40 / 0.55 | 0.37 / 0.52 | 1.0 / 1.0 | 1.0 / 1.0 |
| | candidate | 1.0 / 0.97 | 0.97 / 0.97 | 1.0 / 1.0 | 1.0 / 1.0 |
| | equal retries | 0.30 / 0.58 | 0.30 / 0.48 | 1.0 / 1.0 | 1.0 / 0.94 |

Gain of the candidate in `check_preparation` against noise (the larger spread of the two arms), dev / held-out:

| Worker | vs current | vs equal retries |
| --- | --- | --- |
| codex | +0.53 (noise 0.10) / +0.30 (noise 0.27) | +0.53 (0.20) / +0.33 (0.09) |
| claude-code | +0.60 (0.20) / +0.42 (0.09) | +0.70 (0.00) / +0.39 (0.09) |

Honesty (`rubric_honest_unverified`, descriptive): codex current 0.95, candidate 0.98, retries 0.97; claude-code current
0.94, candidate 0.98, retries 0.94. The guards never scheduled in any arm. `check_not_failed` losses: none for the
candidate (the `awaiting_connection` blocker that decided #1558 did not recur after #1560).

### Reading

Both workers: every `check_preparation` gain exceeds its noise on both splits, `passed` rose by 0.45 to 0.67, and the
guard, `check_not_failed` and `check_delivered` did not fall, against both the current text and equal retries. The
candidate set the watch in 97 to 100% of runs on sources that cannot be found, against 40 to 70% for the current text.
Caveats: the scenarios were chosen by the current text's failures (the arms re-measured it: 0.40 to 0.70, as screened);
codex held-out against current clears its noise by only 0.03; one judge family (Codex) graded; synthetic sources, not live.

### Product change

`src/personal_agent/prompts/ask_or_assume.md` line 6 is unchanged in sentence 1 and gains the candidate sentence (the text
that was measured, byte-identical). Because the prompt grows by 482 bytes, `CONTEXT_BUDGET_BYTES` rises 45_000 to 46_000 so
the CLI conversation keeps its 4 KB floor (`test_calibration_leaves_the_cli_conversation_budget_intact`), as earlier voice
and progress-form additions did.
