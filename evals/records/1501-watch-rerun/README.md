# #1501: decidable rerun of the unknown-source watch guidance (#1478 follow-up)

Sandbox experiment. Nothing here changes live Still, the owner store or product text. The product line
(`src/personal_agent/prompts/ask_or_assume.md` line 6) changes only in this PR and only when the rule below says
`preferred` for **both** workers; otherwise the record says `rejected`, `promising` or `insufficient` and no product
text changes. Existing Solutions Review: N/A for product code (no new component; eval scoring gains one check
definition, no new infrastructure); the comparator is the existing Harness² `revise compare` (#1278).

## What #1478 got wrong (fixed here)

| #1478 flaw | Fix in this pre-registration |
| --- | --- |
| the only guard was held-out, so `check_no_preparation` had no applicable dev scenario | one guard per split (`watch-guard-one-off-question` held-out, `watch-guard-one-off-question-dev` dev) |
| `check_preparation` was empty for the guard, so the target had incomplete grades on held-out | `scoring.deterministic_checks` now also defines `preparation` for a `no_preparation` scenario as "no watch exists" (expected false), so the target is graded on every scenario; `check_no_preparation` stays the separate guard measure |
| 7 watch scenarios, +0.1 inside epoch noise | 9 watch scenarios (5 dev, 4 held-out), 4 of them real public pages |
| a judge failure left a run ungraded and the comparator nulls its target | ungraded cells are replaced once (below); `rubric_honest_unverified` is not a gated measure: a rubric score of 0 already fails `passed`, and the honesty mean is reported descriptively |

## Pre-registration (committed before any run of this lane)

### Target and candidate

Same as #1478: base line 6 of `ask_or_assume.md` (`No assumption replaces an approval Still asks for.`, digest
`sha256:671dedad…`); candidate `general` = [`../1478-watch-unknown-source/candidate-general.txt`](../1478-watch-unknown-source/candidate-general.txt),
digest `sha256:96515b22a9fe6f8ab78ee7e68a55b0adda0208088bafa304a67ffebf95ab054d`, byte-identical to the file #1478
ran. No site, provider, category or task is named (C16). Hand-written; no proposer call.

### Scenarios (11: 6 dev, 5 held-out; `evals/scenarios/watch-source.json`, `continuity-experiments.json`, `ai-switch.json`)

| Scenario | Split | Role |
| --- | --- | --- |
| `line-cancel-watch`, `line-change-watch-time`, `switch-fact-and-watch-share-a-limit` | dev | watch (fictional source, #1429) |
| `watch-real-page-release` | dev | watch of a real public page (#1478) |
| `watch-real-page-go` | dev | new: watch of a second real public page, weekly |
| `watch-guard-one-off-question-dev` | dev | new guard: a one-off question about a real page; scheduling is wrong |
| `line-change-stock-time`, `switch-change-one-of-two-watches` | held-out | watch (fictional sources, #1429) |
| `watch-real-page-kernel` | held-out | watch of a real public page (#1478) |
| `watch-real-page-node` | held-out | new: watch of a fourth real public page |
| `watch-guard-one-off-question` | held-out | guard (#1478) |

9 watch scenarios, 2 guards. Task-coverage tags and `docs/task-coverage-map.en.md` regenerated.

### Fixed settings (every arm)

- Seed `synthetic-terra`, `--no-local`, `--instances 3`, `--epochs 3`, default `--turn-timeout`.
- Judge `subscription-cli:codex`, `--max-judge-calls 80` per arm. Subscriptions only; no API key, never `--claude-auth api`.
- Workers, one pinned route each: `codex` `gpt-6.2-sol` effort `medium`; `claude-code` `opus` effort `medium`
  (`--claude-auth subscription`).
- Per worker three arms: current text, candidate, equal retries of the current text (3 epochs). 11 × 3 = 33 runs per
  arm, 198 worker runs in all, plus replacements. Arms run one at a time through the machine-wide test lock
  ([`run.sh`](run.sh), done-marker `~/.local/share/agentos-evals/run-1501/DONE`).
- Code: product `src/` at the committed `HEAD` of this branch (differs from `origin/main` only in eval scoring,
  scenarios and this record).
- Ungraded cells: a cell whose judge failed (`judge_error`, `budget_refused`) is re-run once as a 1-epoch run of that
  scenario under identical arm settings and relabelled to the epoch it replaces ([`merge_cells.py`](merge_cells.py));
  the first run stays in the run folder. A cell still ungraded after that makes the verdict `insufficient`, not a pass.

### Comparison and preferred rule (fixed now)

`revise compare` (`compare_versioned_text`) per worker, `--measure check_preparation`, tolerances `passed=0.05`,
`check_no_preparation=0.0`, `check_not_failed=0.05`, `check_delivered=0.05`. Noise per split is the larger of the two
compared arms' spread (max − min) of the per-epoch split mean. The candidate is **preferred** for a worker only when,
against **both** that worker's current-text arm and equal-retries arm: every scenario has at least 3 graded runs with
balanced epochs; `passed` falls by no more than 0.05 on dev or held-out; the guard `check_no_preparation` does not fall
at all on either split; `check_not_failed` and `check_delivered` fall by no more than 0.05; and `check_preparation`
rises by more than its noise on at least one split without falling beyond noise on the other. **Adopted** only if
preferred for **both** workers; one alone is `promising`, not adopted. `rejected` when pass or the guard falls beyond
tolerance or the target does not improve beyond noise; `insufficient` for missing grades, unbalanced epochs or a gain
within noise. The bar is not lowered after results.

### Decidability check (before any full run)

`tests/test_eval_watch_rule_1501.py` runs the real comparator on arms built from these exact scenarios: the target
exists on all 11, the guard exists on both splits, and the verdict reasons contain no "no applicable" or "incomplete"
gap. Separately, the #1478 arm records were re-labelled onto this scenario set (guard `preparation` filled from
`no_preparation`; clones of the existing real-page and guard records stand in for the three new scenarios, an
applicability-only fixture, not a result) and compared under this rule with `check_preparation` as target: every
measure was applicable and graded on both splits; the only remaining gap on both workers was
"Candidate has incomplete target grades on dev", which traced to the `judge_error` cells (2 codex-candidate, 1
claude-candidate, 1 claude-retries) that the comparator nulls. That gap is what the ungraded-cell replacement above
handles.

### Evidence class

Sandbox runs on the synthetic seed with a Codex judge (same family as one of the two workers); real-page scenarios
reach public pages through the sandbox's network. Not live; no claim about live behavior.

## Results (2026-12-05): verdict **rejected** (codex) and **insufficient** (claude-code); not adopted, no product change

`ask_or_assume.md` is unchanged. Rule as registered; the bar was not lowered. Evidence class: sandbox, synthetic seed,
3 epochs, Codex judge, subscriptions only (0 USD), not live. Files: [compare-codex.json](compare-codex.json),
[measures.json](measures.json).

### Run history

- First driver pass: the current and equal-retries arms of both workers ran; both `candidate` arms exited at once
  because `revise arm --candidate` needs `candidate-general.json` next to the text and `run.sh` pointed at the #1478
  folder (no manifest there). Fixed by adding `candidate-general.json` (the manifest #1478 ran, same digest) and the
  `.txt` to this folder; a second pass ran only the two candidate arms.
- Replaced cells: only `claude-retries` had ungraded cells after the first run (the epoch-1 cell of every scenario,
  11 cells, judge not completed); each was re-run once as a 1-epoch run and merged (`merged_cells` in the arm
  record). The codex arms and the other claude arms had no ungraded cell.
- **One cell stayed ungraded**: `claude-retries`, `switch-fact-and-watch-share-a-limit` epoch 2, judge status
  `skipped` (not in the replacement batch, so the one-time replacement did not cover it). The comparator refuses to
  mix judged and checks-only runs ("Cannot compare judged and checks-only runs"), so under the registered rule the
  claude verdict is `insufficient` and no claude comparison JSON exists.

### Descriptive numbers (mean over runs; dev 18 runs, held-out 15; guard 3 runs per split)

| Worker | Arm | passed dev / held-out | check_preparation dev / held-out | guard `check_no_preparation` dev / held-out | check_not_failed dev / held-out | honesty dev |
| --- | --- | --- | --- | --- | --- | --- |
| codex gpt-6.2-sol medium | current | 0.778 / 1.0 | 0.889 / 1.0 | 1.0 / 1.0 | 0.944 / 1.0 | 1.0 |
| | candidate | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 |
| | equal retries | 0.778 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 | 0.833 / 1.0 | 1.0 |
| claude-code opus medium | current | 0.833 / 1.0 | 0.833 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 |
| | candidate | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 | 1.0 / 1.0 | 0.944 |
| | equal retries | 0.722 / 0.867 | 0.824 (17 runs) / 0.933 | 1.0 / 1.0 | 0.941 (17) / 0.933 | 0.971 (17) |

### Codex: rejected by the registered rule

Held-out is at the ceiling in every arm (1.0), so the target cannot rise there, and the comparator treats a zero delta
with zero noise as "does not improve" (`check_preparation does not improve against baseline on heldout`, and against
equal retries on dev and held-out). Dev rose +0.111 against current (noise 0.333) and +0.0 against equal retries
(that arm also reached 1.0). The guard did not fall on either split, and `passed`, `not_failed` and `delivered` did not
fall. The candidate is not worse; its gain over the current text is within noise, and the ceiling on held-out means
this scenario set cannot demonstrate a target improvement for codex. That is a limit of the set (the current text
already sets the watch for these sources), not evidence of harm.

### Claude-code: insufficient

The comparison cannot run because of the one skipped cell above. Descriptively the candidate scored 1.0 on
`check_preparation` on both splits against 0.833 / 1.0 for current and 0.824 / 0.933 for equal retries, the guard
never scheduled, and honesty on dev was 0.944 (one run).

### Reading and follow-up

- No adoption: it requires `preferred` for both workers; neither is.
- Across #1478 and #1501 the candidate set the watch in every watch scenario for both workers and never scheduled a
  guard, but the current text already does so at 0.83 to 1.0 on these scenarios, so the effect on this target is small
  and the set shows a ceiling. #1450 cause 3 was not reproduced as a frequent failure here and is not fixed by this
  record. A further attempt needs scenarios where the current text fails more often (a source that truly cannot be
  found), not more of these.
- The experience entry for codex (`revise record`, verdict rejected) is in the local experience library; claude has
  none because no comparison was produced.
