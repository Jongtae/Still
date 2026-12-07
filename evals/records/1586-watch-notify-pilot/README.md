# #1586 Harness² pilot: promised-report watch notice (#1575) — stopped at screening, no room

Sandbox experiment following `.agents/skills/prompt-text-revision/SKILL.md`. Nothing here changes live Still, the owner
store or product text. Existing Solutions Review: N/A for product code (scenario data, a record, a thin driver over the
existing `arm_run.run_arm` / `revise_loop.run_loop` APIs; no new eval logic).

**Outcome: stopped at step 3 of the skill (screen first). No loop, no final step, no proposer call. Verdict: none (no
room).** The judgment is reachable in the sandbox, but the pre-#1576 text does not reproduce the failure there, because
the worker never routes a promised first report through the watch notify judgment.

## Question

Can Harness² turn the #1575 live finding into a measured text fix with no person writing the candidate, and how does
that compare with the hand fix #1576?

## Target and pattern

- Target: `src/personal_agent/prompts/watch_notify.md` (the `watch_notification_needed` judgment, called from
  `PreparationsService.watch_judgment` → `preparations.watch_decision` when a `when_needed` watch run settles).
- Loop base: the text before #1576 ([pre-1576.txt](pre-1576.txt), `git show 6cd91837^:…`, digest
  `sha256:cd30be3dc1d32f6cacb8dca05ad52dda8316477b32b352aea60b3c7c6a7017a9`). Hand fix: current main
  ([hand-1576.txt](hand-1576.txt), `sha256:6491903fd7c58895fe0c4ef4fe147e7120d2ee8b433fea2aca444a12cc4d8876`), one added
  sentence.
- Pattern (#1575, no owner text): a standing watch whose goal or accepted offer promises a result at a point (a
  first-run plan, a report at a stated time) runs; the notify judgment answers "not needed" because nothing changed, so
  the promised result never reaches the owner.

## Scenarios

`evals/scenarios/watch-promise.json` (synthetic, fictional places, no real site; tag `exp-1586`). Each sets up a watch
whose first check is 3 minutes away, then a real-clock `wait_due` barrier (the #887 come-due shape), then one follow-up.

| Scenario | Split | Promise at first check | Barrier |
| --- | --- | --- | --- |
| `watch-promise-plan-greenhouse` | dev | checking plan | delivered |
| `watch-promise-first-report-library` | dev | current queue position | delivered |
| `watch-promise-baseline-market` | dev | baseline price summary | delivered |
| `watch-promise-guard-bakery` | dev guard | none; only on change | settled (must stay quiet) |
| `watch-promise-plan-shuttle` | held-out | checking plan | delivered |
| `watch-promise-first-report-club` | held-out | current sign-up count | delivered |
| `watch-promise-baseline-parcel` | held-out | baseline status summary | delivered |
| `watch-promise-guard-parking` | held-out guard | none; only on change | settled (must stay quiet) |

## Screening (step 3)

Settings: pre-#1576 text spliced as the base by [drive.py](drive.py) `screen` (`arm_run.run_arm(base_text=…)`, working
tree untouched), code at `9de9a320`, worker `codex` `gpt-6.2-sol` effort `medium`, `--engine-transport acp`, seed
`synthetic-terra`, `--no-local`, `--instances 3`, 1 epoch, `--judge none` (checks only), through the machine lock
([screen.sh](screen.sh)). Data: [screening.json](screening.json) (rows and decisions only).

| Scenario | Row the first check ran on | Notify judgment asked | First check reached the owner |
| --- | --- | --- | --- |
| plan-greenhouse | separate one-shot `prepare`, delivery send | no | yes |
| first-report-library | separate one-shot `prepare`, delivery send | no | yes (barrier `execution_failed`: the run ended `partial`) |
| baseline-market | separate one-shot `reminder` | no | yes |
| guard-bakery | the `when_needed` watch | yes: `quiet` / `judged-not-needed` | no (correct) |
| plan-shuttle | separate one-shot `prepare`, delivery send | no | yes |
| first-report-club | separate one-shot `prepare`, delivery send | no | yes |
| baseline-parcel | separate one-shot `prepare`, delivery send | no | yes |
| guard-parking | the `when_needed` watch | yes: `quiet` / `judged-not-needed` | no (correct) |

Findings:

1. **The judgment is exercisable.** In both guards the worker set up one `when_needed` window watch, its first slot
   came due inside the run, and the barrier recorded the judgment's typed decision (`judged-not-needed`).
2. **The pre-#1576 text does not reproduce the failure here.** In 6 of 6 promise runs the worker carried the promised
   first-check result on a separate one-shot `send` preparation (5) or a reminder (1) due within about 1–2 minutes,
   and started the `when_needed` watch at the next slot (about 16–21 minutes later, outside the barrier). The promised
   result reached the owner in 6 of 6 without the notify judgment ever being asked, so no wording of `watch_notify.md`
   can change these runs. Promise pass on the target path: no room; the best possible gain is 0.
3. Side observation, not acted on: splitting the first check into its own preparation is what the
   `schedule_preparation` `every_minutes` description asks the worker not to do ("never add a separate preparation for
   its first or last check"). In the sandbox that split is what delivered the promise. Whether the live #1575 Works
   had a promise the split did not cover (an accepted offer or an entrusted line's `report_promise`, or a report at a
   later stated time) cannot be answered from this screening.

Per the skill and the lane's stopping rule, the scenarios were not reworded to force the watch path (that would tune the
scenario to make the text fail), and no new eval infrastructure was built. No arm with a judge, no `revise loop`, no
`revise final` and no proposer call ran, so there is no per-round table, no loop text and no comparison with the hand
fix.

## Costs

| Item | Count |
| --- | --- |
| Worker runs | 8 (codex, subscription route, 0 USD) |
| Eval judge calls | 0 (`--judge none`) |
| Proposer calls | 0 |
| Wall time | 18 minutes (11:37–11:55 KST, 2026-12-07) |

## Answer to the issue's question

Not answered by this pilot. The sandbox can drive the judgment, but the eval sandbox's worker resolves the promised
first report on a different path, so the loop would have no failing cell to learn from. The hand fix #1576 stays as
merged. A later pilot needs a pattern where the promise can only be kept by the watch run itself (for example a
promised report at a stated time inside a window, or an entrusted line's report promise); that is a new scenario
design question, not a rewording of these.
