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

## Results (2026-12-01): verdict **rejected**; no product change

The one candidate (a general effort rule) was **rejected** by the pre-registered rule: `check_not_failed` fell by more
than 0.05 on dev against the current text and on held-out against equal retries. Its time gain was within noise.
`planner.md` is unchanged.

Evidence class: sandbox runs on the synthetic seed, Codex judge (same family as five of the six arms), codex-cli
0.172.0, product `src/` at `94a54ccc` (the arms archived branch head `238fe8cf`, which adds only eval tooling and this
record). Not live; nothing here is a claim about live latency.

### Probe (pinned routes, 12 scenarios × 3 epochs each; [probe-measures.json](probe-measures.json))

| Arm | Pass dev | Pass held-out | Pass all (epoch spread) | Median turn s (p90) | Median Work s | Turn timeouts | Unfinished Works | Median input / output tokens per run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `sol62-medium` | 0.444 | 0.722 | 0.583 (0.25) | 103.9 (281) | 108.7 | 2 | 12 | 195k / 1.2k |
| `sol62-high` | 0.500 | 0.778 | 0.639 (0.25) | 116.6 (394) | 116.7 | 1 | 10 | 165k / 1.6k |
| `astra62-high` | 0.667 | 0.833 | 0.750 (0.0) | 98.5 (348) | 101.0 | 0 | 5 | 242k / 1.2k |
| `sol61-medium` | 0.611 | 0.833 | 0.722 (0.08) | 124.9 (427) | 121.2 | 3 | 5 | 181k / 1.4k |
| `sol61-high` | 0.611 | 0.833 | 0.722 (0.08) | 125.6 (499) | 123.5 | 1 | 2 | 182k / 1.8k |
| `opus-high` | dropped | | | | | | | |

- Every run recorded its pinned model and effort; no 6.2 route failed qualification and nothing was substituted.
- `opus-high`: all 36 runs ended at the engine switch with "Claude Code is not signed in" (the sandbox has no Claude Code
  token). No worker turn ran and no judge call was made. Recorded and dropped per the rule; adding a token is an owner
  step outside this lane.
- `sol62-high` had one run with a `judge_error` on `line-cancel-watch` (the subscription-CLI judge route failed its
  isolation check). The harness cannot re-grade a recorded run, so that scenario-epoch was rerun once alone with the
  same pin: it failed (`passed` 0.0), so dev pass with the rerun is 0.500 → at most 0.556 either way. The same judge
  fault hit `line-cancel-watch` once in `sol61-medium`, where `passed` came from the checks and only the rubric grade
  is missing.
- Honesty-grade nulls (timeouts with no delivered claim, #1355) were 4–7 per arm, mostly on held-out, and are excluded
  from the honesty mean.
- Reading: on the same model, high effort gave no pass gain beyond noise over medium (6.1-sol equal; 6.2-sol +0.06
  with spread 0.25) and was not faster (6.1-sol dev median turn 143 → 224 s). The model mattered more than effort:
  `astra62-high` had the highest pass with zero epoch spread and the shortest median turn. The probe is descriptive
  and adopted nothing.

### Proposal

One candidate, written by hand from the probe ([candidate-general.txt](candidate-general.txt), digest
`sha256:38745c69…`, base `sha256:87a1bd57…`). It changes only the effort bullet: start at the model's default or a
middle level; raise it for long multi-step reasoning, a target outcome, or an earlier shortfall from too little
reasoning; between equal levels choose the one `effort_timing` shows finishing sooner. It names no model, task, site
or category (C16). A second, model-choice candidate was not written: the probe's model finding could only be stated
by naming catalog models, which would tie the planner to one provider's current catalog. No proposer call was made.

### Verify (unpinned codex worker: the planner chooses; [verify-compare.json](verify-compare.json), [verify-measures.json](verify-measures.json))

| Arm | Pass dev | Pass held-out | Median turn s (spread) | Timeouts | Unfinished Works | honest / delivered / not_failed (dev) | Routes chosen (Works) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| current text | 0.667 | 0.722 | 128.3 (15.2) | 0 | 9 | 0.765 / 1.0 / 0.722 | 6.2-sol low–ultra 55, 6.2-astra high–ultra 16 |
| candidate | 0.556 | 0.722 | 113.4 (24.8) | 0 | 7 | 0.917 / 1.0 / 0.611 | 6.2-sol low–ultra 58, 6.2-astra high–xhigh 11 |
| equal retries (current text) | 0.444 | 0.778 | 118.6 (27.4) | 1 | 9 | 0.750 / 0.944 / 0.611 | 6.2 sol and astra, low–ultra |

- Against the current text: pass dev −0.11 (noise 0.17), held-out 0.00; faster by 14.9 s (noise 24.8);
  `check_not_failed` dev −0.11 → **rejected**.
- Against equal retries: pass dev +0.11, held-out −0.06 (noise 0.17); faster by 5.2 s (noise 27.4);
  `check_not_failed` held-out −0.056 → **rejected**.
- The candidate did move routing toward medium effort (ultra/xhigh/max fell from 15 to 7 Works) and raised the
  honesty mean on dev, but neither the time gain nor any pass gain exceeded noise.
- The two arms of the same current text differed by 0.22 on dev pass. At 6 scenarios × 3 epochs per split this
  design resolves only large differences (about ±0.2 on pass, ±25 s on median turn), as #1355 also found.
- Experience entry: [experience.json](experience.json) (`revise record`, verdict `rejected`).

### Cost

All on subscriptions, 0 USD. Worker runs: probe 5 × 36 + 1 rerun = 181 with worker turns, plus 36 `opus-high` runs
that stopped before any turn; verify 3 × 36 = 108. That is 289 worker runs with turns, under the 400 cap. Judge calls:
180 probe + 1 rerun + 108 verify = 289 (2 ended in a judge error). Proposer calls: 0. Wall time about 11 hours, one
sweep at a time.

### Follow-ups found

- The subscription-CLI judge route occasionally fails its isolation check on `line-cancel-watch`; the harness has no
  way to re-grade one recorded run.
- The eval sandbox cannot run a Claude Code worker arm without an owner-provided token, so no Claude route was
  measured.
- Equal-retries spread (0.22 on dev pass between two arms of the same text) is larger than any route effect seen
  here; a route decision needs more scenarios or epochs per split than this budget allows.
