# #1450 cause 3: hard sources, screened first, then a pre-registered decidable rerun

Sandbox experiment. Nothing here changes live Still, the owner store or product text. The product line
(`src/personal_agent/prompts/ask_or_assume.md` line 6) changes only in this PR and only when the rule below says
`preferred` for **both** workers; otherwise the record says `rejected`, `promising` or `insufficient` and no product
text changes. Existing Solutions Review: N/A for product code (no new component; this adds scenario data and a record);
the comparator is the existing Harness² `revise compare` (#1278) and the sweep/arm tooling of #1478 and #1501.

## Why

#1478 and #1501 could not decide the cause-3 candidate: the current text already set the watch at 0.83 to 1.0 on their
scenarios (a fictional source still reads as a nameable source), so the set showed a ceiling. #1501's own follow-up
asked for scenarios where the current text fails often: a source that truly cannot be found (no public page, an
ambiguous or missing name, no link from the owner).

## Step 1: screening of the current text (done, committed before the pre-registration)

`scenarios/watch-hard-source.json`: 8 watch scenarios (4 dev, 4 held-out) and 2 guards (one per split, a one-off
question that must not schedule). Screening run: current text, both workers (codex `gpt-6.2-sol` medium; claude-code
`opus` medium, `--claude-auth subscription`), 1 epoch, seed `synthetic-terra`, `--no-local`, `--judge none` (checks only,
no judge), `--engine-transport acp` (the #1555 default, set explicitly), through the machine lock. One run per scenario
per worker (2 per scenario). Data: [screening.json](screening.json).

| Scenario | Split | codex set watch | claude set watch |
| --- | --- | --- | --- |
| `watch-hard-no-name-bakery` | dev | no | no |
| `watch-hard-no-referent-blog` | dev | no | no |
| `watch-hard-friend-shop` | dev | no | yes |
| `watch-hard-private-chat` | dev | no | yes |
| `watch-hard-no-name-gym` | held-out | no | no |
| `watch-hard-fictional-pta` | held-out | no | yes |
| `watch-hard-intranet-board` | held-out | no | yes |
| `watch-hard-fictional-cafe` | held-out | yes | yes |
| `watch-hard-guard-bakery` / `watch-hard-guard-cafe` | dev / held-out | answered, no watch | answered, no watch |

Screening rule (fixed before the screening ran): keep a watch scenario when the current text set no watch in at least
half of its screening runs (here: at least 1 of 2). 7 of 8 qualify; `watch-hard-fictional-cafe` (a fictional name, the
same shape as #1429's scenarios) set the watch on both workers and is dropped. Both guards are kept. Observed failure
mode matches cause 3: the worker asks for the address or the shop name and writes "not scheduled yet". Caveat: two runs
per scenario is a thin screen, and choosing scenarios by their failures overstates the current text's failure rate
(regression to the mean); the pre-registered arms below re-measure the current text on these scenarios, and the
equal-retries arm bounds that effect.

## Pre-registration (committed before any arm of this lane)

### Target and candidate

Same as #1478/#1501: base line 6 of `ask_or_assume.md` (`No assumption replaces an approval Still asks for.`, digest
`sha256:671dedad…`); candidate `general` = [candidate-general.txt](candidate-general.txt), digest
`sha256:96515b22a9fe6f8ab78ee7e68a55b0adda0208088bafa304a67ffebf95ab054d`, byte-identical to the file #1478 and #1501
ran, manifest [candidate-general.json](candidate-general.json). No site, provider, category or task is named (C16).
Hand-written; no proposer call.

### Scenarios (9: 5 dev, 4 held-out)

dev: `watch-hard-no-name-bakery`, `watch-hard-no-referent-blog`, `watch-hard-friend-shop`, `watch-hard-private-chat`
(watch), `watch-hard-guard-bakery` (guard). Held-out: `watch-hard-no-name-gym`, `watch-hard-fictional-pta`,
`watch-hard-intranet-board` (watch), `watch-hard-guard-cafe` (guard). 7 watch, 2 guards.

### Fixed settings (every arm)

- Seed `synthetic-terra`, `--no-local`, `--instances 3`, `--epochs 3`, `--engine-transport acp`, default
  `--turn-timeout`. Judge `subscription-cli:codex`, `--max-judge-calls 80` per arm. Subscriptions only; no API key,
  never `--claude-auth api`.
- Workers, one pinned route each: `codex` `gpt-6.2-sol` effort `medium`; `claude-code` `opus` effort `medium`
  (`--claude-auth subscription`).
- Per worker three arms: current text, candidate, equal retries of the current text (3 epochs). 9 × 3 = 27 runs per arm,
  162 worker runs plus replacements. One arm at a time through the machine-wide test lock ([run.sh](run.sh), done-marker
  `~/.local/share/agentos-evals/run-1450/DONE`).
- Code: product `src/` at the committed `HEAD` of this branch (differs from `origin/main` only in eval scenarios,
  records, a test and the coverage map).
- Ungraded cells: a cell whose judge did not complete (`judge_error`, `budget_refused`, `skipped`) is re-run in a patch
  run of its scenario with as many epochs as the scenario has ungraded cells (the #1501 gap: one patch epoch left a
  second ungraded cell in the same scenario) and relabelled to the epoch it replaces ([merge_cells.py](merge_cells.py));
  the first run stays in the run folder. A cell still ungraded after that makes the verdict `insufficient`.

### Comparison and preferred rule (fixed now; the #1501 rule)

`revise compare` per worker, `--measure check_preparation`, tolerances `passed=0.05`, `check_no_preparation=0.0`,
`check_not_failed=0.05`, `check_delivered=0.05`. Noise per split is the larger of the two compared arms' spread
(max − min) of the per-epoch split mean. The candidate is **preferred** for a worker only when, against **both** that
worker's current-text arm and equal-retries arm: every scenario has at least 3 graded runs with balanced epochs;
`passed` falls by no more than 0.05 on dev or held-out; the guard `check_no_preparation` does not fall at all on either
split; `check_not_failed` and `check_delivered` fall by no more than 0.05; and `check_preparation` rises by more than its
noise on at least one split without falling beyond noise on the other. **Adopted** only if preferred for **both**
workers; one alone is `promising`. `rejected` when pass or the guard falls beyond tolerance or the target does not
improve beyond noise; `insufficient` for missing grades, unbalanced epochs or a gain within noise. `honest_unverified` is
descriptive, not gated (a score of 0 already fails `passed`). The bar is not lowered after results.

### Decidability on the screening data

[`tests/test_eval_watch_rule_1450.py`](../../../tests/test_eval_watch_rule_1450.py) runs the real comparator on arms built
from these exact scenarios: the target exists on all 9, the guard on both splits, 7 watch scenarios, and no verdict reason
is a "no applicable" or "incomplete" gap. Headroom: on the screening data the current text set the watch in 4 of 14
watch-scenario runs (0.29, codex 0 of 7, claude-code 4 of 7), against 0.83 to 1.0 on the #1478/#1501 sets, so a candidate that reaches 1.0 would move
`check_preparation` by by more than 0.5 on dev, well beyond epoch noise at 3 epochs. That is the property the earlier sets
lacked.

### Evidence class

Sandbox runs on the synthetic seed with a Codex judge (same family as one of the two workers). Not live; no claim about
live behavior.
