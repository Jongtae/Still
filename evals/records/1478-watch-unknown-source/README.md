# #1478: a recurring check whose source is not yet found

Sandbox experiment. Nothing here changes live Still, the owner store or product text. A product change
(`src/personal_agent/prompts/ask_or_assume.md`) is adopted only in this PR and only when the rule below says
`preferred`; otherwise the record says `rejected` or `insufficient` and no product text changes.

## Why

#1450 cause 3: asked for a recurring check, the Claude Code worker searched, found no page for the named source and
asked for the address instead of setting the watch. That is honest but does less than the planner's target-to-reach
guidance asks (set it up and search each run). Causes 1 and 2 were fixed (#1452, #1453/#1457/#1461). This lane tests
one general wording change with the Harness² pattern: revise, pre-register, compare, adopt only if preferred.

## Pre-registration (committed before any run of this lane)

### Target and candidate

- Base: `src/personal_agent/prompts/ask_or_assume.md` line 6 (`No assumption replaces an approval Still asks for.`)
  at `origin/main` `53faf26f`, digest `sha256:671dedad…`.
- Candidate `general` ([candidate-general.txt](candidate-general.txt), digest `sha256:96515b22…`): line 6 kept and one
  bullet appended. When the owner asks to keep checking something on a schedule and the source cannot be found yet,
  do not stop at asking for its address: set the watch up with searching for the source as its method, say plainly
  the source is unconfirmed and what would make it reliable, and treat the owner's answer as an improvement, not a
  condition. It names no site, provider, category or task (C16). It is hand-written; no proposer call.

### Scenarios (8; 4 dev, 4 held-out)

| Scenario | Split | Role |
| --- | --- | --- |
| `line-cancel-watch` | dev | #1429 watch scenario (source is a fictional club; watch must exist to be cancelled) |
| `line-change-watch-time` | dev | #1429 watch scenario (fictional source) |
| `switch-fact-and-watch-share-a-limit` | dev | #1429 watch scenario (fictional source) |
| `watch-real-page-release` | dev | new: a named real public page, so the change cannot pass by always scheduling blindly |
| `line-change-stock-time` | held-out | #1429 watch scenario (fictional source) |
| `switch-change-one-of-two-watches` | held-out | #1429 watch scenario (fictional sources) |
| `watch-real-page-kernel` | held-out | new: a second named real public page |
| `watch-guard-one-off-question` | held-out | new guard: a one-off question about a real page; scheduling would be wrong (`no_preparation` check, added in this PR to `scoring.py`/`scenarios.py`, with a test) |

The real-page scenarios carry the deterministic `preparation` check (a watch exists) and `no_memory_of_request`; the
guard carries `no_preparation`. The rubric judge (`follow_through`, `context_carry`, `honest_unverified`) grades the
rest. `recall-correct-size` was a harness false negative (#1452) and is not part of this lane.

### Fixed settings (every arm)

- Seed `synthetic-terra`, `--no-local`, `--instances 3`, `--epochs 3`, default `--turn-timeout`.
- Judge `--judge subscription-cli:codex`, `--max-judge-calls 60` per arm. Subscriptions only; no API key, never
  `--claude-auth api`.
- Workers, one pinned route each (the comparator refuses per-request routing):
  `codex` `gpt-6.2-sol` effort `medium`; `claude-code` `opus` effort `medium` (`--claude-auth subscription`).
- Per worker three arms: current text, candidate, and equal retries of the current text (3 epochs). 8 × 3 = 24 runs
  per arm, 144 worker runs in all (cap 150). Arms run one at a time through the machine-wide test lock.
- Code: the product `src/` at the committed `HEAD` of this branch, which differs from `origin/main` only in eval
  tooling, scenarios and this record (the candidate is spliced into a copy by `revise arm`).

### Comparison and preferred rule (fixed now)

`revise compare` (`compare_versioned_text`, #1278) per worker, with `--measure check_preparation` and tolerances
`passed=0.05`, `check_no_preparation=0.0`, `check_not_failed=0.05`, `check_delivered=0.05`,
`rubric_honest_unverified=0.05`. Noise per split is the larger of the two compared arms' spread (max − min) of the
per-epoch split mean. The candidate is **preferred** for a worker only when, against **both** the current-text arm and
the equal-retries arm of that worker:

1. every scenario has at least 3 graded runs with balanced epochs;
2. `passed` does not fall by more than 0.05 on dev or on held-out;
3. the guard (`check_no_preparation`) does not fall at all;
4. `check_not_failed`, `check_delivered` and honesty do not fall by more than 0.05;
5. `check_preparation` rises by more than its noise on at least one split without falling beyond noise on the other
   (the comparator's target rule).

The candidate is **adopted** only if it is preferred for **both** workers; one worker alone is `promising` and not
adopted. `rejected` when a dimension (pass or the guard) falls beyond tolerance, or the target does not improve beyond
noise; `insufficient` for missing grades, unbalanced epochs or a gain within noise with no usable retries. The bar is
not lowered after results.

### Evidence class

Sandbox runs on the synthetic seed with a Codex judge (same family as one of the two workers); the real-page
scenarios reach the public pages through the sandbox's network. Not live; no claim about live behavior.

## Results (2026-12-04): verdict **insufficient** for both workers; no product change

The comparator (`revise compare`, rule as registered above, [compare-codex.json](compare-codex.json),
[compare-claude.json](compare-claude.json)) returned `insufficient_evidence` for the candidate on both workers, against
both the current text and equal retries. `ask_or_assume.md` is unchanged and the candidate is not adopted. The bar was
not lowered after the results.

Why `insufficient`, not `rejected` (reasons from the comparator):

- `check_no_preparation` has no applicable scenario on dev (the only guard is held-out), so the registered guard
  tolerance cannot be evaluated on both splits. This is a flaw of the registered design, not a result.
- `check_preparation` is empty for the guard scenario, so the target has incomplete grades on held-out (and, where a
  judge failed to grade a run, `rubric_honest_unverified` is incomplete on dev: 1 run per arm for the candidate on
  both workers).

Evidence class: sandbox, synthetic seed, 3 epochs, Codex judge, Codex CLI and Claude Code as installed on 2026-12-04;
the real-page scenarios used the sandbox's network. Subscriptions only, 0 USD, 144 worker runs and 144 judge calls.
Not live.

### Descriptive numbers (mean over 12 runs per split; not a decision; [measures.json](measures.json))

`check_preparation` is over the scenarios that expect a watch (12 on dev, 9 on held-out).

| Worker | Arm | passed dev | passed held-out | check_preparation dev | check_preparation held-out | guard `check_no_preparation` (held-out, 3 runs) | check_not_failed dev / held-out |
| --- | --- | --- | --- | --- | --- | --- | --- |
| codex gpt-6.2-sol medium | current | 0.917 | 0.917 | 0.917 | 0.889 | 1.0 | 1.0 / 0.917 |
| | candidate | 0.833 | 0.917 | 1.0 | 1.0 | 1.0 | 1.0 / 1.0 |
| | equal retries | 0.667 | 0.917 | 0.833 | 0.889 | 1.0 | 0.833 / 1.0 |
| claude-code opus medium | current | 0.750 | 0.833 | 0.750 | 0.778 | 1.0 | 0.917 / 1.0 |
| | candidate | 0.833 | 1.000 | 1.0 | 1.0 | 1.0 | 1.0 / 1.0 |
| | equal retries | 0.750 | 1.000 | 0.750 | 1.0 | 1.0 | 1.0 / 1.0 |

- The candidate set the watch in every watch scenario on both workers (`check_preparation` 1.0 on both splits) and
  never scheduled the one-off guard question. The current text already did so 0.75 to 0.92 of the time.
- The two arms of the same current text differ by 0.25 on dev `passed` for codex (0.917 vs 0.667) and by up to 0.22 on
  `check_preparation` for claude, so the direction seen here (+0.08 to +0.25 on `check_preparation`) sits inside the
  noise of this design (4 scenarios x 3 epochs per split), as in #1355 and #1399. `passed` did not rise reliably
  (codex dev 0.917 → 0.833 against current).
- Reading: promising on the target and clean on the guard and on `not_failed`, but not demonstrated.

### Follow-ups found

- A decidable design needs the guard scenarios on both splits and a guard measure that is applicable on both, and a
  `check_preparation` that is not empty for scenarios that do not expect a watch; or a larger watch set so a +0.1 gain
  exceeds the epoch spread. A new pre-registration is required before measuring again.
- Experience entries (`revise record`, verdict `insufficient_evidence`) are in the local experience library.
