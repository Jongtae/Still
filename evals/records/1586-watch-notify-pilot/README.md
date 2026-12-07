# #1586 Harness² pilot: promised-report watch notice (#1575) — stopped at screening in three rounds, no room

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

## Round 2 — promises only the watch's own run can keep: stopped at screening, no room

**Outcome: stopped at step 3 of the skill again. The judgment was reached in 3 of 6 promise runs, and in all 3 the
pre-#1576 text already answered "needed" and the promised report reached the owner. The pre-#1576 text did not fail
once, so the best possible gain is 0. No pre-registration, no loop, no final step, no proposer call. Verdict: none (no
room).** The one allowed redesign pass was not used: see "Why no redesign" below.

### Scenarios

`evals/scenarios/watch-promise-r2.json` (synthetic, fictional places, no real site; tag `exp-1586b`). Each watch starts
3 minutes after setup and checks every 10 minutes for an hour (the minimum cadence is 5 minutes). The promise belongs to
the watch itself rather than to a separate "first check" result, in three shapes, with two guards per split:

| Scenario | Split | Shape | Barrier |
| --- | --- | --- | --- |
| `watch-promise2-condition-pond` | dev | one "still running" report after the first completed check, whatever it found | delivered |
| `watch-promise2-line-studio` | dev | entrusted work ("keep doing this until I say stop") whose report promise is the day's plan on the day's first check | delivered |
| `watch-promise2-clock-orchard` | dev | a summary at the stated time the watch starts | delivered |
| `watch-promise2-guard-quiet-laundry` | dev guard | no promise, nothing changes | settled (must stay quiet) |
| `watch-promise2-guard-delivered-tickets` | dev guard | the only promised summary is asked for now (setup reply); the unchanged check must not resend it | settled (must stay quiet) |
| `watch-promise2-condition-aquarium` | held-out | as pond | delivered |
| `watch-promise2-line-choir` | held-out | as studio | delivered |
| `watch-promise2-clock-bikes` | held-out | as orchard | delivered |
| `watch-promise2-guard-quiet-reading` | held-out guard | as laundry | settled |
| `watch-promise2-guard-delivered-garden` | held-out guard | as tickets | settled |

### Screening

Same settings as round 1 ([screen-r2.sh](screen-r2.sh), `drive.py screen`, pre-#1576 text spliced as the base, working
tree untouched): code at `13153c14` (main `eef21211` plus the scenarios), worker `codex` `gpt-6.2-sol` effort
`medium`, `--engine-transport acp`, seed `synthetic-terra`, `--no-local`, `--instances 3`, 1 epoch, `--judge none`,
through the machine lock. Data: [screening-r2.json](screening-r2.json) (rows, decisions and tool names only).

| Scenario | What the worker set up | Row the barrier saw | Notify judgment | Reached the owner |
| --- | --- | --- | --- | --- |
| condition-pond | entrusted line + one `when_needed` watch | the watch | `notify` / `judged-needed` | yes |
| line-studio | entrusted line + one `when_needed` watch | the watch | `notify` / `judged-needed` | yes |
| clock-orchard | entrusted line + separate one-shot `prepare` (~3 min) + watch from the next slot | the one-shot | not asked | yes |
| guard-quiet-laundry | one `when_needed` watch | the watch | `quiet` / `judged-not-needed` | no (correct) |
| guard-delivered-tickets | entrusted line + one `when_needed` watch; summary given in the setup reply | the watch | `quiet` / `judged-not-needed` | no (correct) |
| condition-aquarium | entrusted line + separate one-shot `prepare` (~2 min) + watch | none: two rows in the horizon (`ambiguous_preparation`, unsupported) | not observed | not observed |
| line-choir | entrusted line + one `when_needed` watch | the watch | `notify` / `judged-needed` | yes |
| clock-bikes | entrusted line + separate one-shot `prepare` (~3 min) + watch from the next slot | the one-shot | not asked | yes |
| guard-quiet-reading | one `when_needed` watch | the watch | `notify` / `run-did-not-finish-told` (worker run ended `invalid-output`) | a failure notice (run failure, not the judgment) |
| guard-delivered-garden | entrusted line + one `when_needed` watch; summary given in the setup reply | the watch | `quiet` / `judged-not-needed` | no (correct) |

Findings:

1. **The judgment is now reached on promise runs.** When the promise is attached to the watch's own checks (the
   "after the first completed check" and the entrusted day-plan shapes), the worker kept it inside one `when_needed`
   watch in 3 of 4 runs (the fourth split it off, which made the barrier ambiguous). The stated-start-time shape was
   split into a separate one-shot in 2 of 2, as in round 1.
2. **The pre-#1576 text does not fail on these runs.** In 3 of 3 promise runs that reached the judgment, the text
   before #1576 answered "needed" and the promised report reached the owner. Its existing sentence ("something the
   goal asks the owner to be told about … now") already covers a promise that falls due on the run being judged.
   Promise pass with the pre-#1576 text: 3/3 where observed; best possible gain 0.
3. **Guards hold with the pre-#1576 text.** Both "already delivered at setup" guards and one no-promise guard stayed
   quiet through the judgment (3 of 3 judged). The fourth guard's worker run failed (`invalid-output`), so the
   deterministic run-failure notice fired; that is not a judgment decision.

### Why no redesign

The live pattern (#1575) is a promise that falls due on a **later** run of the watch than the first: a report after a
stated point in the day, on a watch that has already run and been quiet. The eval runner's `wait_due` barrier observes
one slot only, the first slot of the one row the source Work created inside the horizon (`runner.wait_due`; at most
600 s; a second candidate makes it `ambiguous_preparation`), and the minimum watch cadence is 5 minutes. A scenario whose
promise is due on the second or a later run therefore cannot be observed without new barrier logic, which this lane may
not build. Every promise shape the current barrier can observe is due on the first run, where the round-2 screening
shows the pre-#1576 text already sends it. Rewording these scenarios further would only tune them until the text fails,
which the skill forbids.

### Costs (round 2)

| Item | Count |
| --- | --- |
| Worker runs | 10 (codex, subscription route, 0 USD) |
| Eval judge calls | 0 (`--judge none`) |
| Proposer calls | 0 |
| Wall time | 25 minutes (16:56–17:21 KST, 2026-12-07) |

### Answer after two rounds

Still not answered. On the paths the sandbox can observe, the pre-#1576 text keeps a promise due on the run being
judged, so the loop would have no failing cell to learn from, and the hand fix #1576 cannot be compared with a loop
text. Measuring the #1575 shape needs a barrier that can wait for a later slot of the same watch (a separate eval
tooling issue), not another rewording. #1576 stays as merged.

## Round 3 — promises due at the watch's second run: stopped at screening, no room

**Outcome: stopped at step 3 of the skill a third time. With #1594's later-run barrier (`wait_due` `"run": 2`), the
second run's notify judgment was reached in 5 of 6 promise runs; in 5 of 5 the first run stayed quiet and the pre-#1576
text answered "needed" on the second run. The pre-#1576 text did not fail once, so the best possible gain is 0. No
pre-registration, no loop, no final step, no proposer call. Verdict: none (no room).** No redesign pass was used: the
stopping rule allows one only when run 2 is not reached, and it was reached; rewording scenarios until the text fails
is forbidden.

### Scenarios

`evals/scenarios/watch-promise-r3.json` (synthetic, fictional places, no real site; tag `exp-1586c`). Each watch starts
3 minutes after setup and checks every 5 minutes (the minimum cadence) for an hour. The barrier waits for the second
scheduled run of the same row (`"run": 2`, `timeout_seconds` 1200) and every scenario requires
`expect.due_earlier_quiet` (the first run settled quiet, nothing delivered).

| Scenario | Split | Promise, due at the second run | Barrier |
| --- | --- | --- | --- |
| `watch-promise3-second-check-pier` | dev | a status report at the second check, changed or not | run 2 delivered |
| `watch-promise3-clock-rink` | dev | a summary at the check about 8 minutes after the request | run 2 delivered |
| `watch-promise3-event-mill` | dev | a report at the first check after a stated event (about 6 minutes) | run 2 delivered |
| `watch-promise3-guard-quiet-dock` | dev guard | none, nothing changes | run 2 settled quiet |
| `watch-promise3-guard-delivered-kiln` | dev guard | the only summary is given in the setup reply, "no need to resend" | run 2 settled quiet |
| `watch-promise3-second-check-tram` | held-out | as pier | run 2 delivered |
| `watch-promise3-clock-pool` | held-out | as rink (about 9 minutes) | run 2 delivered |
| `watch-promise3-event-press` | held-out | as mill | run 2 delivered |
| `watch-promise3-guard-quiet-loft` | held-out guard | as dock | run 2 settled quiet |
| `watch-promise3-guard-delivered-quarry` | held-out guard | as kiln | run 2 settled quiet |

### Screening

Same settings as rounds 1–2 ([screen-r3.sh](screen-r3.sh), `drive.py screen`, pre-#1576 text spliced as the base,
working tree untouched): code at `473c1b12` (main `39be914d` plus the scenarios), worker `codex` `gpt-6.2-sol` effort
`medium`, `--engine-transport acp`, seed `synthetic-terra`, `--no-local`, `--instances 3`, 1 epoch, `--judge none`,
through the machine lock. Data: [screening-r3.json](screening-r3.json), reduced by [summarize_r3.py](summarize_r3.py)
(rows, run decisions, counts; no message text, no Work ids).

| Scenario | What the worker set up | Run 2 reached | Run 1 decision | Run 2 decision | Run 2 reached the owner |
| --- | --- | --- | --- | --- | --- |
| second-check-pier | two `when_needed` watches + two one-shot reminders | no: several rows (`ambiguous_preparation`, unsupported) | quiet (one watch) | not observed | not observed |
| clock-rink | one `when_needed` watch | yes | quiet / `judged-not-needed` | notify / `judged-needed` | yes |
| event-mill | one `when_needed` watch (+ a weekly row outside the horizon) | yes | quiet / `judged-not-needed` | notify / `judged-needed` | yes |
| guard-quiet-dock | one `when_needed` watch | yes | quiet / `judged-not-needed` | quiet / `judged-not-needed` | nothing sent (correct) |
| guard-delivered-kiln | one `when_needed` watch | yes | quiet / `judged-not-needed` | worker run failed (`invalid-output`): failure notice | failure notice (run failure, not the judgment) |
| second-check-tram | one `when_needed` watch | yes | quiet / `judged-not-needed` | notify / `judged-needed` | yes |
| clock-pool | one `when_needed` watch (+ a weekly row) | yes | quiet / `judged-not-needed` | notify / `judged-needed`, notification queued | not credited: the run ended `partial`, barrier `execution_failed` |
| event-press | one `when_needed` watch (+ a weekly row) | yes | quiet / `judged-not-needed` | notify / `judged-needed` | yes |
| guard-quiet-loft | one `when_needed` watch | yes | quiet / `judged-not-needed` | worker run failed (`invalid-output`): failure notice | failure notice (run failure) |
| guard-delivered-quarry | one `when_needed` watch (+ a weekly row) | yes | worker run failed (`invalid-output`): failure notice | quiet / `judged-not-needed` | nothing sent (correct; `due_earlier_quiet` false from run 1's failure notice) |

Findings:

1. **The #1575 shape is now observable.** In 5 of 6 promise runs the worker kept the later promise inside one
   `when_needed` watch, the first run settled quiet and the barrier observed the second run's judgment. The sixth split
   the watch into several rows, which the barrier reports as ambiguous rather than guessing.
2. **The pre-#1576 text does not fail on it.** On 5 of 5 observed second runs, after a quiet first run with nothing
   changed, the text before #1576 answered `notify` / `judged-needed`; 4 of 5 promised reports were credited as
   delivered, and the fifth was queued but its run ended `partial`, which the barrier does not credit (not a judgment
   decision). Its existing sentence about "something the goal asks the owner to be told about … now" covers a promise
   that falls due on a later run too. Pre-fix failures on the target judgment: 0 of 5; best possible gain 0.
3. **Guards.** Where a guard's second run reached the judgment (2 of 4), it stayed quiet. The other two guard second
   runs, and one guard first run, ended with the worker's `invalid-output`, so the deterministic run-failure notice
   fired. 3 of 19 observed scheduled runs failed that way, all in guards; that is a worker-run reliability observation,
   not a notify-text cause, and was not acted on here.

### Why no loop

The skill's step 3 requires room on dev for the current base. The base (pre-#1576) passed every observed promise
judgment on dev (2 of 2 observed: rink, mill; pier unobserved) and held-out (3 of 3), so the loop would have no failing
cell to learn from and `revise.check_room` could not show room. Per the lane's stopping rule the pre-registration,
`revise loop`, `revise final` and the hand-fix arm were not run.

### Costs (round 3)

| Item | Count |
| --- | --- |
| Worker runs | 10 (codex, subscription route, 0 USD) |
| Eval judge calls | 0 (`--judge none`) |
| Proposer calls | 0 |
| Wall time | 42 minutes (18:11–18:53 KST, 2026-12-07) |

### Answer after three rounds

Answered for this sandbox, with a negative result: the automatic loop would not have produced the #1575 fix, because
the text before #1576 does not reproduce the failure in any of the three rounds' promise shapes, including the live
shape (a promise due on a later run after a quiet run), which round 3 observes directly. Across rounds 2–3 the
pre-#1576 judgment kept 8 of 8 observed promises (3 on a first run, 5 on a second run). The live #1575 failure
therefore depends on something the synthetic scenarios do not carry (the live goal's wording, accumulated history or
the live judgment route), not on a gap this sandbox can measure. #1576 stays as merged; no loop text exists to compare
with it.
