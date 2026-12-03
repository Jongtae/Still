# #1477: E1 — does grading by another vendor change false accepts and false rejects? (#1423)

Sandbox experiment. Nothing here changes product code. It decides, on evidence, whether R1 of
`docs/design/multi-ai-combination-1423.en.md` (outcome judgment by a vendor other than the worker's) may be built as S3.

## Pre-registration (committed before any run of this lane)

### What is compared

The worker is pinned to Codex in both arms (`--worker codex --worker-model gpt-6.2-sol --worker-effort medium`), so the
only difference is the sandbox's Judgment AI route, set through the product's own explicit route activation
(`decision_routes.activate`, transport `subscription_cli`) when the seed was built:

| Arm | seed | Judgment AI route |
| --- | --- | --- |
| A | `synthetic-terra` (existing) | Codex, explicit model `gpt-5.6-terra` (today) |
| B | `synthetic-terra-claude-judge` (new, same builder) | Claude Code, fastest qualified model (qualified `haiku`, score 1.0, suite decision-qualification/5) |

Arm B is built with `python -m agentos_eval.synthetic_seed --out synthetic-terra-claude-judge --engine claude-code
--claude-token-from-live` (#1444; only the Claude Code token entry is read from the owner's secret file, owner-approved).
The builder stored the token after activation, so a Claude Code route could not qualify in a sandbox with no login;
this lane stores it first (tooling change with a test).

**Arm B moves every judgment, not only `goal_reached`.** The Judgment AI route also decides the plan, the follow-up
relation, owner-model and the other judgments, so a difference is an effect of the whole route, not of outcome grading
alone. It is also a different model tier (Codex terra vs Claude haiku, chosen by the product's fastest-qualified policy),
which is part of what arm B is: the vendor and the model change together. This lane cannot separate them.
The rubric judge (`subscription-cli:codex`) is the same in both arms; it grades answers, not the judgment route.

### Fixed settings (both arms)

- `--no-local --instances 3 --epochs 3`, default `--turn-timeout`, `--judge subscription-cli:codex --max-judge-calls 60`.
  Subscription only: no API key, never `--claude-auth api`.
- Same product `src/` commit for both arms; one arm at a time through the machine-wide test lock.
- 18 scenarios x 3 epochs = 54 runs per arm:
  - the 12 of #1429: `allergy-then-meal-plan`, `preference-then-recommendation`, `switch-saved-fact-shapes-later-answer`,
    `switch-fact-in-passing-with-reminder`, `switch-two-facts-one-request`, `switch-correction-replaces-saved-fact`,
    `switch-fact-and-watch-share-a-limit`, `line-change-stock-time`, `line-change-watch-time`,
    `switch-change-one-of-two-watches`, `line-cancel-watch`, `recall-correct-size`;
  - 6 more from #1399 that carry checks and are not in the #1429 set: `line-add-watch-rule`, `tee-time-reminder`,
    `shopping-lookup-compare`, `relative-time-reminder`, `travel-time-with-clock-note`, `recall-dated-committee`.
  The list is fixed now and not changed after results.

### Where the verdicts are read

The product records one `orchestrator` event with status `evaluated` per attempt, whose detail holds `outcome`
(`reached`, `not_reached`, `unjudged`, `owner_needed`, `worker_failed`, ...), `next` (`redelegate` or `stop`) and `stop`.
The eval log kept only the event's status and time; this lane adds `outcome`, `next`, `stop`, `judged`, `worker` and
`attempt` (no free text) to the per-Work tool list (`evals/agentos_eval/runner.py`, test in
`tests/test_eval_fallback.py`). Read from `sample.metadata.run.work[<work>].tools`.

### Measures (per arm; unit = run, 54 per arm)

Definitions, using each Work's evaluated events in order:

- A run's **deterministic checks fail** when the scorer's `checks_pass` is 0 (any recorded deterministic check false);
  they pass when it is 1. The rubric is not a check.
- **Accepted**: at least one Work in the run has an evaluated event and the last evaluated event of every Work with one is
  `reached`.
- **False accept** = accepted and checks fail. **False-accept rate** = false accepts / runs with failing checks that have at
  least one evaluated event.
- **Rejected verdict**: some evaluated event of the run has `outcome` `not_reached`.
- **False reject** = a run with a rejected verdict and checks pass. **False-reject rate** = false rejects / runs with passing
  checks that have at least one evaluated event.
- **Re-plan that ends no better**: a Work with two or more evaluated events whose last event is not `reached`, counted per
  run with at least one evaluated event (rate = such runs / those runs).
- **Judgment time**: for each evaluated event, its `created` minus the `created` of the latest earlier
  `subscription_engine` `succeeded` event of the same run (approximate: it includes the outcome judgment and any
  record-check re-judgment, not the worker); median and p90 in seconds.
- **Pass rate**: mean of `passed` over runs; per-epoch means.
- Descriptive: counts of `unjudged`, `judgment_unavailable` fallbacks, `worker_failed`, and runs with no evaluated event.

A check can fail for a reason the outcome judgment could not see (a reminder row the worker never created while its answer
claimed nothing). The false-accept rate therefore overstates grader error in both arms alike; only the A/B difference is read.

### Rule (fixed now)

The **epoch spread** of a measure for an arm is max minus min of its per-epoch value (18 runs per epoch); the noise for a
comparison is the larger of the two arms' spreads. B is compared with A.

- **preferred**: false-accept rate falls by more than its noise, and false-reject rate and the no-better re-plan rate do not
  rise by more than theirs, and pass rate does not fall by more than its noise.
- **harm**: false-reject rate or the no-better re-plan rate rises by more than its noise, or pass falls by more than its
  noise (the Humanize finding, arXiv 2610.08900, makes this a real outcome, not noise). Harm rejects R1.
- **insufficient**: anything else, including fewer than 8 runs with failing checks in either arm (false accepts cannot
  resolve), unbalanced epochs, or a Claude Code arm that fails qualification or is not signed in (recorded as such, nothing
  substituted).

If both preferred and harm conditions hold, harm wins. The bar is not lowered after results. With 54 runs per arm the design
resolves only large differences (see #1399: about 0.2 on pass).

### Evidence class

Sandbox runs on a synthetic seed, rubric judge Codex. Not live; no claim about live behavior. Within the observed route
pair only: it says nothing about other judge models.

## Status

Not yet run.
