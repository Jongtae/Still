# #1506: E2 — does a cross-vendor re-plan after a shortfall help? (#1423 R2, S4 #1505)

Sandbox experiment. Nothing here changes product code. It decides, on evidence, whether R2 of
`docs/design/multi-ai-combination-1423.en.md` (a shortfall re-plan offered every combined AI, PR #1512 / #1505:
`Catalogue.combined()` when the owner's "use connected AIs together" setting, #1425, is on) is recommended on.

Why the earlier cross-vendor verdicts were insufficient (#1477, #1478, see their records): too few runs with the event the
rule needs, and the rubric judge followed the arm's own route. Both are handled here: the rule's event (a first-attempt
shortfall that is re-planned) is counted before any measured run, and the rubric judge is the same in both arms
(`--judge subscription-cli:codex --judge-seed synthetic-terra`, the #1497 option).

## Tooling (this PR)

`sweep --combined-ai claude-code` turns the sandbox's setting on through the owner's own routes once the sandbox server runs
(`AgentOSClient.combine`, called by the runner after the Judgment AI is ready): `/api/main-ai/activate` for each combined CLI
(the owner's check), `/api/main-ai/activate` for the Main AI again (restores it; the seeds' Judgment AI is explicit, so no
requalification), then `/api/main-ai/together` `{enabled, routes}`. `combined_ai` is recorded in the run metadata. Test:
`tests/test_eval_combined_ai_1506.py`. Whether the Claude Code worker is then actually offered is read from the logs (the
vendor of each re-plan), not assumed.

### Tooling finding: the first smoke gate aborted (not a verdict)

The first version of this tooling wrote the stored `main_ai.TOGETHER` row directly into the sandbox store. The smoke gate then
aborted: arm B had 13 shortfall re-plans, 0 on another vendor (`combined_ai` was recorded correctly in the log metadata and
all evaluated events were `worker: codex`; counts in `smoke-aborted-direct-row.json`). Cause, from the product code:
`worker_catalogue` marks a CLI other than the Main AI `not_connected` unless `main_ai_checks[<cli>].state == 'ok'`, the record
the owner's check ("confirm and use") writes (`orchestrator.py`: `checked = (checks.get(route_id) or {}).get('state') == 'ok'`);
`MainAi._joinable` refuses to tick such a CLI in the product's own setter, and `Catalogue.combined()` drops a worker that is
not `available`. The synthetic seed carries the Claude Code token but has no `main_ai_checks` row, and the raw row bypassed
`_joinable`. The shortfall re-plans did go through `_replan_candidates` (all `not_reached`/`redelegate`), which fell back to
`available()` because `combined()` held only the Main AI. This is not a product defect: the setting was never legitimately
on. The tooling now goes through the product's routes.

### Tooling finding 2: the second smoke gate aborted on a wrong precondition (not a verdict)

After the fix, smoke B had 10 shortfall re-plans and 0 on another vendor, and the gate aborted ("setting ineffective"). A kept
sandbox check (same seed, pin and `combine` calls) shows the setting did take effect in the product: activate Claude Code
-> `main_ai_checks['claude-code'].state` `ok`; activate Codex -> Main AI Codex, Claude Code `joinable`; together ->
`{enabled: true, routes: ['claude-code']}`, Claude Code `ticked`. `worker_catalogue` over that store gives `together =
['claude-code']`, Claude Code `available: true` (models opus, sonnet, haiku), `combined() = ['codex', 'claude-code']` and
`available() = ['codex']`. So a shortfall re-plan was offered both; the planner chose Codex each time. "No cross-vendor
re-plan" is therefore the planner's choice, a measured outcome of E2, not a tooling failure; the gate is removed. The
pre-registered rule already makes fewer than 5 cross-vendor re-plans in arm B **insufficient** (the planner never used the
offer). Smoke sweeps' exit code 1 is the report's trend-regression flag, not an error.

### Pre-registration amendment (before any full run): offered versus chosen

The orchestrator does not record which workers a re-plan was offered, only the worker it chose. "Offered" is therefore
established by construction and by the kept-sandbox probe above (`probe-combine.out`, `probe-catalogue.out` in this folder):
with the setting on and Claude Code checked, `Catalogue.combined()` is `[codex, claude-code]` and, per #1512
(`tests/test_replan_combined_ai_1505.py`), a shortfall re-plan is offered `combined()`. Arm B is therefore "offered", and the
vendor of each re-plan is what the planner **chose** (the first smoke: 10 of 10 on Codex; keeping the model is a normal
choice). The rule above is amended only in this respect: when arm B has fewer than 5 cross-vendor re-plans the verdict is
**not used** (R2's offer was available and the planner did not take it; B is then effectively a replicate of A and no
recommendation to turn R2 on follows), not insufficient and not harm. Measures and the other conditions are unchanged. The
amendment is committed before any full run.

## Pre-registration (committed before any measured run)

### Arms

Worker pinned to Codex in both arms (`--worker codex --worker-model gpt-6.2-sol --worker-effort medium`), seed
`synthetic-terra` (it carries the Claude Code token, #1444), `--no-local --instances 3`, rubric judge
`--judge subscription-cli:codex --judge-seed synthetic-terra --max-judge-calls 120`, no API key, never `--claude-auth api`.

| Arm | setting | command difference |
| --- | --- | --- |
| A | off (today; Main AI Codex alone) | none |
| B | on, Claude Code combined | `--combined-ai claude-code` |

The first attempt is the Codex Main AI's in both arms, so first-attempt shortfalls are comparable. Only the re-plan after a
shortfall can differ. The Judgment AI route is the seed's in both arms (not changed by the setting). Both arms use the same
product `src/` commit, run one at a time through the machine-wide test lock.

### Scenarios (fixed now)

The eight scenarios whose first attempt failed in the recorded logs (`shortfalls-since-1203.json`):
`line-add-watch-rule`, `line-change-watch-time`, `shopping-lookup-compare`, `travel-time-with-clock-note`,
`line-change-stock-time`, `switch-change-one-of-two-watches`, `line-cancel-watch`, `switch-fact-and-watch-share-a-limit`.

### Decidability check (done before any measured run)

`shortfalls.py` (this folder) counts, per scenario, first-attempt shortfalls and shortfall-triggered re-plans from existing
eval logs of Codex `gpt-6.2-sol` (`shortfalls.json`: all logs; `shortfalls-since-1203.json`: the logs from 2026-12-03, the
first that record the orchestrator's `evaluated` outcome; 304 runs, 67 re-plans). Re-plans per run on those logs, for the
eight scenarios: 0.52 (change-watch-time, n=25), 0.32 (stock-time, 25), 0.20 (switch-change, 25), 0.12 (cancel-watch, 25),
0.08 (switch-limit, 25), 0.85 (shopping, 13), 2.0 (add-watch-rule, only 7 runs, several Works each), 1.67 (travel, only 6).
The two thin-sample rates are cut to 0.5 and 0.8 for planning. That is 3.39 expected re-plans per epoch of eight runs per arm
(2.09 if the two thin scenarios contributed nothing). With **5 epochs** each arm expects about 17 re-plans (10.5 at the
pessimistic rate), above the 10 required. Epochs are fixed at 5 now; 8 scenarios x 5 epochs = 40 runs per arm.

A 1-epoch dry run per arm (8 runs each) precedes the measured runs. It proves the pipeline (setting applied, the rubric judge
runs on the independent route, evaluated events recorded) and, for arm B, whether the Claude Code worker is offered after a
shortfall. Its count of first-attempt shortfalls is reported below; its logs are not part of the measured data. If the dry run
shows arm B never re-plans on Claude Code although shortfalls occurred, the setting does not reach the planner in the sandbox
and no measured run is made (recorded as a tooling finding, not as a verdict).

### Measures (per arm; definitions in `measures.py`, which reads only recorded events)

1. **pass after the first shortfall**: the run's `passed` (deterministic checks and rubric), over runs with at least one Work
   whose attempt 1 was judged `not_reached`.
2. **time to pass**: median seconds from attempt 1's evaluation to the Work's last evaluation, over shortfall Works that end
   `reached` (Works that never reach are counted separately).
3. **re-plans that end no better**: shortfall Works with at least one re-plan whose last evaluation is not `reached`, over
   shortfall Works with at least one re-plan.
4. **vendor of each re-plan** (the worker of the following attempt) and **recipients** (vendors that ran an attempt, per run).

### Rule (fixed now)

B is compared with A. The noise of a comparison is the larger of the two arms' epoch spreads (max minus min over the five
epochs of the epoch's value of that measure, epochs with no value skipped).

- **preferred**: B's pass after the first shortfall is not lower than A's by more than its noise, B's time to pass and
  no-better rate are not worse by more than theirs, **and** at least one of pass-after-shortfall higher or time to pass shorter
  by more than its noise.
- **harm**: B's pass after the first shortfall is lower, or its time to pass longer, or its no-better rate higher, by more than
  its noise. Harm rejects R2 as the recommended default for opted-in owners.
- **insufficient**: anything else, including fewer than 10 shortfall re-plans in either arm, fewer than 5 cross-vendor re-plans
  in arm B (see the amendment: reported as `not used`), a rubric judge that errors in more than 10 % of the runs of an arm, an arm whose
  Claude Code route fails qualification or is not signed in (recorded as such, nothing substituted), or a measure with no value
  in either arm.

If both preferred and harm hold, harm wins. The bar is not lowered after results. With few shortfall runs per epoch the
epoch spread is wide, so the rule resolves only large differences; a tie is reported as insufficient, never as preferred.

### Evidence class

Sandbox runs on synthetic seeds, rubric judge Codex (`gpt-5.6-terra`, same family as the Main AI). Not live; no claim about
live behavior. Within the observed pair (Codex `gpt-6.2-sol` medium first attempt; Claude Code combined) only.

## Status

Tooling and pre-registration committed. Dry runs and measured runs: see Results.

## Results

(filled in when the runs finish)
