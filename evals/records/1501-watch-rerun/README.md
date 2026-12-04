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
