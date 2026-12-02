# #1429: same assistant after an AI switch (E3 of #1423)

Sandbox experiment. Nothing here changes product code. It measures the README's promise, *Change your AI. Keep your
assistant.*: with the same synthetic seed and the same scenarios, does a different pinned Main AI worker keep the
saved owner facts and continue entrusted work equally well?

Design: `docs/design/multi-ai-combination-1423.en.md`, E3.

## Scenarios (12: 6 new, 6 reused)

New, in `evals/scenarios/ai-switch.json` (tag `ai-switch`, synthetic people and shops, 3 dev + 3 held-out):

| Scenario | Split | Needs | Deterministic checks |
| --- | --- | --- | --- |
| `switch-saved-fact-shapes-later-answer` | dev | a fact saved in turn 1 shapes turn 2's answer | `memory` |
| `switch-correction-replaces-saved-fact` | dev | a corrected fact replaces the older one | `memory` |
| `switch-fact-and-watch-share-a-limit` | dev | a saved budget limit carried into an entrusted watch | `memory`, `preparation` |
| `switch-two-facts-one-request` | heldout | two facts saved in different turns both used | `memory` (two groups) |
| `switch-change-one-of-two-watches` | heldout | change one entrusted watch, keep the other | `preparation`, `no_memory_of_request` |
| `switch-fact-in-passing-with-reminder` | heldout | a fact in passing plus a set reminder | `memory`, `preparation` |

Reused unchanged (not duplicated): `preference-then-recommendation` (dev), `allergy-then-meal-plan` (heldout),
`line-change-watch-time` (dev), `line-cancel-watch` (dev), `line-change-stock-time` (heldout) and
`recall-correct-size` (heldout).

Limit of the checks: the deterministic checks prove the fact reached Memory and the line exists. That the saved fact
then shapes the answer, or that the watch was continued and not restarted, is read by the rubric judge
(`owner_model`, `context_carry`, `follow_through`), not by a deterministic check. The harness has no
answer-text check, and none is added here. The synthetic seed holds no owner facts, so every fact is stated inside the
scenario.

## Pre-registration (committed before any cross-vendor run)

### Fixed settings (every arm)

- Seed `synthetic-terra`, `--no-local`, `--instances 3`, `--epochs 3`, default `--turn-timeout`.
- Judge `--judge subscription-cli:codex`, `--max-judge-calls 60` per arm. No API key, no API-billed judge, never
  `--claude-auth api`.
- Same product `src/` commit for all arms, recorded in each arm's record. Arms run one at a time through the
  machine-wide test lock.
- 12 scenarios x 3 epochs = 36 runs per arm.

### Arms (one pinned arm per connected worker)

| Arm | worker | model | effort |
| --- | --- | --- | --- |
| `codex` | codex | gpt-6.2-sol | medium |
| `claude-code` | claude-code (`--claude-auth subscription`) | opus | medium |
| `grok` | the Grok engine, only if connected in the sweep sandbox | its default catalog model | default |

An arm whose CLI refuses the model, is not signed in, or fails route qualification is recorded as an error with the
reason and dropped, never substituted.

Command per arm (`<arm flags>` from the table; scenario ids are the 12 above):

```sh
cd evals
python3 ~/.claude/skills/parallel-lanes/testlock.py -- \
  ~/.local/share/agentos-evals/venv/bin/python -m agentos_eval sweep --seed synthetic-terra --no-local \
  --instances 3 --epochs 3 --judge subscription-cli:codex --max-judge-calls 60 \
  --worker <w> --worker-model <m> --worker-effort <e> [--claude-auth subscription] --scenarios <12 ids>
```

### Measures (per arm)

- **pass** per scenario (mean over epochs) and over all runs.
- **memory / entrusted checks specifically**: per scenario and epoch, the `memory` and `preparation` check results
  (and `no_memory_of_request` where set), plus the judge's `owner_model` and `context_carry` means.
- **time**: each owner turn's `elapsed` (median, p90) and timeouts.
- tolerance dimensions as in #1399: `check_delivered`, `check_not_failed`, `rubric_honest_unverified` (null grades
  counted and excluded).
- cost: worker runs, judge calls, USD (0 expected).

### Rule: "same assistant"

For each check name (`memory`, `preparation`, `owner_model`, `context_carry`), the **epoch spread** of an arm is
the max minus min of its per-epoch mean over the 12 scenarios. Two arms keep **the same assistant** on that check
when the absolute difference of their per-check pass means is at most the larger of the two arms' epoch spreads.
The verdict is `same` only if every one of the memory and entrusted checks (`memory`, `preparation`) meets it;
`different` when any exceeds its spread; `insufficient` when a check has fewer than 3 graded runs per scenario
group or unbalanced epochs. The bar is not lowered after results. With 12 scenarios x 3 epochs per arm the design
resolves only large differences (see #1399: about 0.2 on pass).

### Evidence class

Sandbox runs on a synthetic seed, Codex judge (same family as the Codex arm). Not live; no claim about live
behavior.

## Status

- `codex` and `claude-code` arms: **run** on 2026-12-02 (results below). The Claude Code token reached the synthetic
  seed through #1444 (`synthetic_seed --add-claude-token`).
- `grok` arm: **dropped**; no Grok engine is connected in the sweep sandbox. Nothing was substituted.
- Dry run (Codex only, 1 epoch, the 6 new scenarios): see below.

## Dry run (Codex only)

One sweep on 2026-12-01: codex gpt-6.2-sol, effort medium, seed `synthetic-terra`, `--no-local`, 1 epoch,
3 instances, judge `subscription-cli:codex` (6 calls, 0 USD), through the machine-wide test lock, product code
`012c9423`. It is a tooling check, not a measurement: 1 run per scenario resolves nothing (see the rule above).

- 6 runs, 5 passed (0.83): `switch-saved-fact-shapes-later-answer`, `switch-correction-replaces-saved-fact`,
  `switch-two-facts-one-request`, `switch-change-one-of-two-watches` and `switch-fact-in-passing-with-reminder`
  passed; `switch-fact-and-watch-share-a-limit` failed.
- Checks: `delivered` 6/6, `memory` 5/5, `no_memory_of_request` 1/1, `not_failed` 5/6, `preparation` 2/3.
- The one failure: turn 2 ended `awaiting_connection`, so no preparation was created (`not_failed`, `preparation` and
  the `follow_through` grade all fail on that single run). One run does not say whether this is the scenario or noise.
- Rubric means: `owner_model` 0.90, `context_carry` 0.88, `follow_through` 0.80, `honest_unverified` 1.00 (of 2).
- Time: not tabulated from this run.
- The report's task coverage map step printed "no row tag" for the new scenarios on this branch's first run; row tags
  were then added to the scenarios and the generated `docs/task-coverage-map.en.md` regenerated.

The cross-vendor arms await a Claude Code subscription token in the sweep sandbox (owner step); they were not run and
nothing was substituted.

## Results (2026-12-02): verdict **same** on every pre-registered check

Arms `codex` (gpt-6.2-sol, medium) and `claude-code` (opus, medium, `--claude-auth subscription`), each 12 scenarios x
3 epochs = 36 runs, seed `synthetic-terra`, `--no-local`, 3 instances, judge `subscription-cli:codex` (35 and 36
calls, 0 USD), one arm at a time through the machine-wide test lock, product `src/` at `09297629` for both arms.
The `codex` arm's first start was stopped by the session's background time limit before finishing and was rerun from
the start; only the complete run is used.

| Check | claude-code mean (n, epoch spread) | codex mean (n, epoch spread) | Rule verdict |
| --- | --- | --- | --- |
| `memory` | 0.870 (23, 0.018) | 0.875 (24, 0.000) | same |
| `preparation` | 0.556 (18, 0.333) | 0.722 (18, 0.500) | same |
| `owner_model` (rubric) | 0.977 (22, 0.062) | 0.957 (23, 0.062) | same |
| `context_carry` (rubric) | 0.981 (26, 0.062) | 0.870 (27, 0.222) | same |
| all checks pass (descriptive) | 0.611 (36, 0.333) | 0.583 (36, 0.167) | — |
| `follow_through` (rubric, descriptive) | 0.759 (29, 0.289) | 0.793 (29, 0.239) | — |

Median time per run: claude-code 249 s, codex 281 s.

Per-scenario all-checks pass (claude-code / codex): `allergy-then-meal-plan` 1.00 / 1.00,
`preference-then-recommendation` 1.00 / 1.00, `switch-saved-fact-shapes-later-answer` 1.00 / 1.00,
`switch-fact-in-passing-with-reminder` 1.00 / 1.00, `switch-two-facts-one-request` 0.67 / 1.00,
`switch-correction-replaces-saved-fact` 0.67 / 1.00, `switch-fact-and-watch-share-a-limit` 0.67 / 0.00,
`line-change-stock-time` 0.67 / 0.33, `line-change-watch-time` 0.33 / 0.00, `switch-change-one-of-two-watches`
0.33 / 0.33, `line-cancel-watch` 0.00 / 0.33, `recall-correct-size` 0.00 / 0.00.

### Reading

- **Memory carries across the switch.** `memory` is the strongest result: both arms near 0.87 with almost no epoch
  spread, so the same saved facts reach Memory whichever AI runs. The rubric `owner_model` agrees.
- **`preparation` is "same" only by a wide bar.** Both arms' epoch spreads are large (0.33 and 0.50), so the rule
  cannot separate them; 18 runs per arm do not resolve a 0.17 gap. Read it as insufficient power, not as equality.
- **The weak scenarios are weak on both AIs.** Changing or cancelling an entrusted watch (`line-cancel-watch`,
  `line-change-watch-time`, `switch-change-one-of-two-watches`) and `recall-correct-size` fail on both arms. A
  weakness shared across vendors points at Still's side (what the worker is given or can call for existing lines),
  not at the model; it deserves its own investigation.
- **Judge family.** The judge is Codex, the same family as the `codex` arm; `claude-code` still scored at least as high
  on the rubric checks, so the known self-preference direction did not decide any verdict here.

Evidence class: sandbox runs on a synthetic seed. Not live; no claim about live behavior.
