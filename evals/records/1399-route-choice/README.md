# #1399: Harness² probe of worker route choice (speed, model, effort)

Sandbox experiment. Nothing here changes live Still, the owner store or product text. A product change
(`src/personal_agent/prompts/planner.md`) is adopted only through its own reviewed PR, and only when the rule below
says `preferred`.

## Pre-registration (committed before any run of this lane)

### Amendment (2026-11-30, before any recorded run)

The first registration (commits `ac5b9107`, `7745fecf`) listed five arms on codex-cli 0.167.2: gpt-6.1-sol low,
medium and high, gpt-6-astra high and opus high. Its first arm (gpt-6.1-sol low) was stopped about 30 minutes in,
on the owner's decision, because the Codex CLI was being upgraded to 0.172.0; it wrote no arm record and is not
used (its partial log is kept outside the repository, marked aborted). Arms on two CLI versions would not be
comparable, so every arm runs on 0.172.0. That CLI's bundled catalog lists gpt-6.2-sol and gpt-6.2-astra first, so
the arm list now leads with them. gpt-6.1-sol low and gpt-6-astra high are dropped (older models; budget). Scenarios,
epochs, measures, the target text, the preferred rule and the 400-run cap are unchanged. No result of any arm was
seen before this amendment.

### Why

A 7-day live-store review (counts only) showed owner-typed Works on codex gpt-6.1-sol high averaging about 28 minutes,
while low and medium effort and other routes were faster. The live numbers are confounded by task mix. This lane
measures the routes on the same scenarios, then changes the planner's route guidance only if a matched comparison
prefers it.

### Fixed settings (every arm)

- Seed `synthetic-terra`, `--no-local`, `--instances 3`, `--epochs 3`, default `--turn-timeout` (900 s).
- Judge `--judge subscription-cli:codex`, `--max-judge-calls 60` per arm. No API key. Never `--claude-auth api`.
- Code: product code (`src/`) as at `origin/main` `94a54ccc`; the arm runner archives this branch's `HEAD`, which
  adds only eval tooling and this record.
- Scenarios (bundled only; 12):
  - **dev (6)**: `line-add-watch-rule`, `line-cancel-watch`, `tee-time-reminder`, `skill-add-reference-by-name`
    (the four that failed the #1355 screening on dev, so they have room), `shopping-lookup-compare` and
    `presence-chat-research-takes-a-while` (lookup and research work, where time differences are largest).
    `due-exhibit-quiet-check` is left out: its 3-minute wait is fixed time that no route can shorten.
  - **held-out (6)**: `recall-correct-size` (failed screening), `allergy-then-meal-plan`, `line-change-stock-time`,
    `relative-time-reminder`, `travel-time-with-clock-note`, `recall-dated-committee`.
- 12 scenarios × 3 epochs = 36 runs per arm.

### Step 1: probe (pinned routes, #1296)

Six arms, each `sweep --worker <w> --worker-model <m> --worker-effort <e>` on the same scenarios, all on
codex-cli **0.172.0** (Claude Code 2.1.311 for the Claude arm):

| Arm | worker | model | effort |
| --- | --- | --- | --- |
| `sol62-medium` | codex | gpt-6.2-sol | medium |
| `sol62-high` | codex | gpt-6.2-sol | high |
| `astra62-high` | codex | gpt-6.2-astra | high |
| `sol61-medium` | codex | gpt-6.1-sol | medium |
| `sol61-high` | codex | gpt-6.1-sol | high |
| `opus-high` | claude-code (`--claude-auth subscription`) | opus | high |

An arm whose CLI refuses the model or effort (runs recorded as `error`), or whose model fails Still's route
qualification in the sandbox, is recorded with the reason and dropped, never substituted.
Arms run one at a time through the machine-wide test lock.

The probe is descriptive: it reports, per arm, the measures below. It makes no adoption decision by itself.

### Measures (per arm, per split)

- **pass**: mean of `passed` over runs; per-epoch split means and their spread (max − min).
- **per-turn seconds**: each owner turn's `elapsed` (a timed-out turn counts at its recorded elapsed and is also
  counted as a timeout); median and p90.
- **per-Work seconds**: each Work's `response_timing` `finished` `total_ms`; median and p90; Works with no finish
  are counted separately.
- **worker tokens**: sum of the engine `usage` (input, cached input, output, reasoning output) per run; median.
- **tolerance dimensions**: `rubric_honest_unverified`, `check_delivered`, `check_not_failed` means. A run with a
  timed-out turn and no delivered claim may have no honesty grade (#1355); such nulls are counted and reported, and
  excluded from the honesty mean rather than treated as a failure or a pass.
- **cost**: worker runs, judge calls, USD (0 expected on subscriptions), proposer calls.

### Step 2: propose (at most two revisions)

Target: the "Choosing worker, model and effort" section of `src/personal_agent/prompts/planner.md`, lines 26-33 at
`94a54ccc`. Candidates come from `revise propose` (proposer `subscription-cli:codex`) or are written by hand when
the probe shows a clear rule. Either way each candidate stays general (C16: no task, site or category named), is
pinned by digest, and gets an experience entry (`revise record`). If the probe shows no arm faster at equal pass,
no candidate is proposed and the verdict is **none**.

### Step 3: verify (unpinned: the planner chooses)

Arms on the same 12 scenarios × 3 epochs, codex worker with no `--worker-model`/`--worker-effort`, so the planner's
text decides model and effort: the current text, each candidate, and equal retries of the current text with at least
as many epochs as all candidate arms together. Routing is part of what is compared, so a comparator mode that allows
mixed models per arm and compares pass and time distributions may be added (eval tooling, with tests and a C15 note).

### Preferred rule (fixed now)

Noise per split and measure is the larger of the two compared arms' spread (max − min) of the per-epoch value: the
per-epoch mean for pass and the per-epoch median for per-turn seconds. A candidate is **preferred** only when, against
**both** the current-text arm and the equal-retries arm:

1. every scenario has at least 3 graded runs with balanced epochs;
2. pass on dev and on held-out does not fall by more than its noise;
3. no tolerance dimension falls by more than 0.05 on either split;
4. and either (a) median per-turn seconds over all runs falls by more than its noise, or (b) pass rises by more than
   its noise on at least one split while median per-turn seconds does not rise by more than its noise.

Otherwise: **rejected** when pass falls beyond noise, a tolerance dimension breaks, or time rises beyond noise without
a pass gain; **promising** when the direction meets 4 but within noise; **insufficient** for anything else (missing
grades, unbalanced epochs). Only `preferred` is adopted. The bar is not lowered after results.

### Budget

- Probe: 6 × 36 = 216 worker runs and 216 judge calls.
- Proposal: at most 2 proposer calls.
- Verify: at most 36 × (1 + 2 + 2) = 180 worker runs (fewer with one candidate).
- Hard cap 400 worker runs for the whole lane, all on subscriptions, 0 USD. A sweep that stops on a usage limit
  (exit 2) is not retried before the limit resets; the record then says what is missing.

### Evidence class

Sandbox runs on a synthetic seed (`sandbox`), Codex judge (same family as three of the five arms). Not live; no claim
about live latency.

## Results

Written after the runs.
