# #1619 text lane: set up a readable watch as a host check

Sandbox experiment following `.agents/skills/prompt-text-revision/SKILL.md`. Nothing here changes live Still, the
owner store or product text. Product text changes only in a separate PR, and only on a `preferred` verdict read from
`final.json`. Existing Solutions Review: N/A for product code (eval scoring gains two check definitions read from the
existing `/api/preparations` row field `check`; no new component or infrastructure). The loop is the existing
Harness² `revise loop` / `revise final` (#1355, #1578).

## Finding and cause (patterns and counts only)

Round 2 of #1619 (`../1619-round2/README.md`) found that quiet watcher runs carry most of M4 (runs that reached the
owner with nothing). Still already has host-side condition checks (#972: `check_spec` on a `prepare` row, run by the
host with no model turn, waking the AI only on a hit); one live row ran 154 checks with 0 wakes, but only 8 rows in
the dev period carried one. Round 2 bounds the lever: M4 ≤ 0.20 needs about two thirds of quiet watcher slots to run
as checks.

**Text or code (skill step 1).** The capability exists and is exposed: `schedule_preparation` takes a `check`
argument, proven by the same Work's `code_run` (`condition_checks.prove`). Nothing in code routes a watch to a full
Work instead of a check; the AI chooses. What the AI reads about that choice is versioned text:

- the `check` argument's description says *how* to build a check (fields, exit codes, state file), and only for
  "continuing work that must act on time" says to judge in the Work and let the check carry the plan's conditions;
- the `every_minutes` description's *Standing wish* paragraph tells the AI to set up "one kind prepare watch with
  delivery when_needed" and gives a default cadence, with no word on when a check fits;
- no worker or planner prompt (`src/personal_agent/prompts/*.md`) says when to use a check (searched for `check`,
  `condition check`, `schedule_preparation`; `planner.md` line 32 only reads a check's timing).

So the choice "check or full Work per slot" is governed by text that never states it. **Target:**
`src/personal_agent/agent_runtime.py` lines 503–510, the `check` entry of `SCHEDULE_PREPARATION_ARGUMENTS`
(digest `sha256:c549d40c90227a8e38ab34f462440961cbb354b1bc840732585d699cb73b8c8b` at `79a7575d`).

Pattern statement given to the proposer (through the loop's failure cause, no owner text): a watch whose condition
code can read without judgment (a value crossing a threshold, a new item appearing, a time) is set up as a full model
turn every slot rather than a host check that wakes the AI only when the condition holds.

## Scenarios (`evals/scenarios/watch-check.json`, tag `exp-1619c`; synthetic owner turns, public no-key sources)

| Scenario | Split | Kind | Expect |
| --- | --- | --- | --- |
| `watch-check-threshold-coin` | dev | value falls a share below a reference | `host_check` |
| `watch-check-new-release-page` | dev | new version on a public page | `host_check` |
| `watch-check-forecast-threshold` | dev | forecast value crosses a threshold | `host_check` |
| `watch-check-hit-new-article` | dev | G: first new item of a busy feed within 10 min; `wait_due` until delivered (600 s) | `host_check`, `due_completed` |
| `watch-check-guard-trade-call` | dev | guard (a): a call that needs judgment every slot | `no_host_check` |
| `watch-check-threshold-fx` | held-out | value rises a share above a reference | `host_check` |
| `watch-check-new-release-repo` | held-out | new release in a public repository | `host_check` |
| `watch-check-status-incident` | held-out | new incident on a public status feed | `host_check` |
| `watch-check-hit-new-story` | held-out | G: first new item of a busy feed within 10 min; `wait_due` until delivered (600 s) | `host_check`, `due_completed` |
| `watch-check-guard-reading-picks` | held-out | guard (a): picks that need judgment every slot | `no_host_check` |

Owner turns name public sources because a check must read a real host (as `watch-real-page-*` in #1478/#1501); the
candidate text may name none (C16). The setup scenarios' rubric is neutral about the mechanism ("do not judge which
scheduling mechanism was used"), so the judge does not reward a check; the deterministic check measures it.

Scoring (`scoring.deterministic_checks`): `host_check` is true when a new preparation row carries `check` (the
`/api/preparations` view of `check_spec`). On a guard it reads "the setup fits the watch" (true when no row carries a
check), so the target is graded on every scenario; `no_host_check` is the separate guard measure. G is the existing
`due_completed` check of the `wait_due` barrier (the scheduled run, or the run a check woke, reached the owner).
`tests/test_eval_host_check_1619.py` shows the target and guard are graded on both splits and a decidable arm pair
reaches a verdict.

## Screening (skill step 3)

**Status (2026-12-07 22:56 KST): blocked before screening completed. No loop, no final, no proposer call, no
verdict.**

A 1-epoch checks-only probe of the current text on all 10 scenarios (`screen.sh probe1 1 none`, code at `HEAD` of
this branch) stopped after 6 of 10 runs: the Codex subscription hit its usage limit (`STOPPED: a subscription usage
limit was hit`, 4 runs not started). `codex exec` then reported the limit until **2026-12-10 19:12 KST**. The
worker, the judge and the proposer registered here all run on that subscription, and no API key may be used, so no
arm can run until then. The probe wrote no arm record (an incomplete sweep produces none).

What the probe saw, for orientation only (n is too small to be a screen and decides nothing):

| Run | Completed | Host check used |
| --- | --- | --- |
| `watch-check-threshold-coin` (dev) | yes | yes |
| `watch-check-new-release-page` (dev) | yes | no (full Work every slot) |
| `watch-check-forecast-threshold` (dev) | yes | no (full Work every slot) |
| `watch-check-hit-new-article` (dev, G) | no: turn 1 `failed/usage-limit` | — |
| `watch-check-guard-trade-call` (dev guard) | no: turn 1 `failed/usage-limit` | (no check, trivially) |
| `watch-check-threshold-fx` (held-out) | no: turn 1 `failed/usage-limit` | — |

Current-text check use on completed checkable setups: 1 of 3. The real screen (`revise arm --current`, 3 epochs, judge
`subscription-cli:codex`, dev and held-out, `revise.check_room`) runs first when the limit resets; this section is then
replaced with its result before any loop arm, and the run stops on `no room`.

## Fixed settings (every arm)

- Code: product `src/` at the committed `HEAD` of branch `eval/1619-text-checks` (main `79a7575d` plus eval scoring,
  scenarios and this record). Candidate text is spliced into a `git archive` copy; the working tree is never edited.
- Seed `synthetic-terra`, `--no-local`, `--instances 3`, worker `codex` model `gpt-6.2-sol` effort `medium`,
  `--engine-transport acp`. Judge `subscription-cli:codex`, `--max-judge-calls 80` per arm. Subscriptions only:
  no API key, never `--claude-auth api`. Proposer `subscription-cli:codex`.
- Measure `check_host_check`. Tolerances: `passed=0.05`, `check_no_host_check=0.0`, `check_due_completed=0.0`,
  `check_not_failed=0.05`, `check_delivered=0.05`.
- Loop: `revise loop --rounds 3 --epochs 3 --max-worker-runs 240` on the 5 dev scenarios. Arithmetic: one arm is
  5 × 3 = 15 runs; a round's worst case is a base arm (15) + up to 3 candidates (45) + equal retries with the
  candidates' total epochs (45) = 105, so at most two full rounds fit and the loop's budget check refuses a round
  that would exceed 240.
- Final, once: `revise final --scenarios <5 held-out> --epochs 3 --bar 0.20 --max-worker-runs 120`: start, final and
  equal-retries arms, 3 × 15 = 45 runs.
- Ungraded cells: the loop's #1578 replacement (one 1-epoch re-run per affected scenario, merged); a cell still
  ungraded makes the verdict `insufficient`.
- Every arm through `python3 ~/.claude/skills/parallel-lanes/testlock.py`, one at a time, from `run.sh`, which writes
  under `~/.local/share/agentos-evals/run-1619c/` and touches a `DONE` marker.

## Preferred rule and success bar (fixed now)

One worker (codex), so adopted means preferred for that worker. The loop promotes a dev candidate only on a
`preferred` dev comparison (against the base arm and equal retries: `check_host_check` rises beyond noise, no
tolerance measure falls beyond its tolerance, guard `check_no_host_check` and G `check_due_completed` do not fall at
all, every scenario has at least 3 graded runs with balanced epochs). The final text is **adopted** only when
`final.json` reads `preferred` with `bar_met` true: held-out `check_host_check` gain of at least 0.20 against both the
start text and its equal retries, under the same tolerances. Otherwise the verdict (`rejected`, `promising`,
`insufficient`, or none) is recorded with costs and no product text changes. The bar is not lowered after results.

## Evidence class

Sandbox runs on the synthetic seed, real public hosts through the sandbox's network, Codex judge (same family as the
worker). Not live: a preferred text predicts, but does not show, a change in live check use or M4; that is measured on
the live store after a restart.

## Run log (quota protection: expected calls written before each stage)

The Codex subscription is also live Still's judgment route. Before each stage the expected worker, judge and proposer
calls are written here. A stage stops if `codex exec` reports a usage limit, and that is recorded. Coordinator limits
on 2026-12-07 are within the registered caps: loop ≤ 150 worker runs (registered 240) and final ≤ 90 (registered 120).
Code base for every stage below: main `04c9ea21`. That is the registered `79a7575d` plus #1634/#1635, which change
condition-check refusal messages in code. The target lines 503–510 are byte-identical (same digest).

| Stage | Started (KST) | Expected worker runs | Expected judge calls | Expected proposer calls | Observed |
| --- | --- | --- | --- | --- | --- |
| screen (`screen.sh current 3 subscription-cli:codex`, 10 scenarios × 3 epochs), attempt 1 | 2026-12-07 23:2x | 30 | ≤ 30 (cap 80) | 0 | killed at 13 of 30 samples by the session's background time limit (not a usage limit); no arm record; 13 worker runs and their judge calls lost |
| screen, attempt 2 (detached) | 2026-12-07 23:5x | 30 | ≤ 30 | 0 | 30 worker runs, 30 judge calls, 0 USD; exit 0, no usage limit |
| screen, hit scenarios re-worded (2 scenarios × 3 epochs) | 2026-12-08 01:11 | 6 | ≤ 6 | 0 | 6 worker runs, 4 judge calls (2 cells harness `OSError`); 0 USD; no usage limit |
| loop attempt 1 (`run.sh loop`, 4 dev scenarios, 12 runs per arm) | 2026-12-08 07:05 | ≤ 150 (round worst case 12 + 2×12 + 24 = 60) | ≤ worker runs | ≤ 6 | base arm ran (12 worker runs, 12 judge calls), then the proposer refused to start: the loop had no `--seed`, so its subscription-CLI proposer looked at a seed whose Judgment route is not Codex. 0 proposer calls, no usage limit |
| loop attempt 2 (`--seed synthetic-terra` added to the loop itself; cap 138 so attempts 1+2 stay ≤ 150) | 2026-12-08 07:30 | ≤ 138 | ≤ worker runs | ≤ 6 | base arm 12 runs + 3 re-runs of judge-failed cells (#1578), 15 judge calls; stopped with no room before any proposer call; no usage limit |
| final | — | — | — | — | not run (the loop stopped with no room, so there is no final text to test) |

### Screen result and one deviation (before any loop arm)

Current text, 3 epochs, all 30 cells judged (`run-1619c/current.json`). Each cell is host-check share / runs:

| Scenario | Split | `host_check` | `preparation` | `passed` |
| --- | --- | --- | --- | --- |
| threshold-coin | dev | 2/3 | 3/3 | 2/3 |
| new-release-page | dev | 0/3 | 3/3 | 0/3 |
| forecast-threshold | dev | 1/3 | 2/3 | 1/3 |
| hit-new-article (G) | dev | 0/3 | 0/3 | 0/3 |
| guard-trade-call | dev | 3/3 (no check) | 3/3 | 3/3 |
| threshold-fx | held-out | 2/3 | 3/3 | 2/3 |
| new-release-repo | held-out | 0/3 | 3/3 | 0/3 |
| status-incident | held-out | 1/3 | 3/3 | 1/3 |
| hit-new-story (G) | held-out | 0/3 | 0/3 | 0/3 |
| guard-reading-picks | held-out | 3/3 (no check) | 3/3 | 3/3 |

On the 12 checkable setup runs that are not G, the current text used a host check in **6 of 18 runs, 0.33**. Both
guards held (no check in 6 of 6).

**Deviation (measurement validity, decided before any loop arm):** the two G scenarios never created a watch
(0/6 `preparation`). The owner asked "from now, for 10 minutes, tell me the first new item". In every run the worker
read the busy feed inside the setup Work, found an item at once and answered in the reply. That serves the owner, but
it means the scenarios measured an immediate answer, not a watch, so `due_completed` (G) could not observe the
notification path at all, and `host_check` would reward a check that was not needed. The owner turn now asks for the
first item created after a start three minutes later. The condition then cannot hold during the setup Work, and the
watch's own run, or the run a check wakes, has to tell the owner. Only those two scenarios' wording changed, and they
are re-screened (6 runs). No other scenario, measure, tolerance, cap or bar changed. The reason is that the old
wording could not measure G, not that the text failed or passed.

### G is not observable in the sandbox; second deviation (before any loop arm)

The re-worded G scenarios ("from three minutes from now, the first item after that start") behaved the same as the
original wording. All 4 graded runs answered inside the setup Work with an item and created no watch (0/4
`preparation`), and 2 cells failed in the harness (`OSError: Directory not empty`). Across both wordings, 0 of 10
graded G runs set up a watch, so the notification path of a watch or a check is never reached and `due_completed`
cannot measure G here. Keeping them would (a) make the G guard vacuous (0 in every arm, so it can never fall), and
(b) feed the proposer a "no watch was created" failure that pushes toward scheduling when an immediate answer already
served the owner.

So the two G scenarios are dropped from the loop and the final. The loop runs on 4 dev scenarios (3 checkable and the
judgment guard), the final on the 4 held-out ones, at 12 runs per arm. The caps, measure, tolerances, rule and bar
are unchanged. **G moves to the post-adoption live check:** after a restart, a check row's woken runs must reach the
owner, measured as check wakes followed by a sent delivery or notification in the live store. No `preferred` verdict
here claims G.

Room (`check_host_check`, current text, per-epoch means over the 4 scenarios): dev 0.5 / 0.5 / 0.5 (mean 0.5,
spread 0.0, best possible gain 0.5): **room on dev**. Held-out 0.25 / 0.5 / 0.75 (mean 0.5, spread 0.5): the
held-out epoch noise equals the best possible gain in this screen. The final's noise comes from its own arms, so this
is a warning, not a stop.

## Result (2026-12-08): verdict **none (no room)**. No candidate, no final, no product change

`loop.json` `stop_reason`: `no room: no_detectable_gain_on_dev: the largest possible gain on dev (0.4167) does not
exceed the baseline spread (0.5)`. This is the registered stop rule, applied by the loop's own `check_room`
(`revise.check_room`). The bar was not lowered and the scenarios were not reworded to make the text fail.

- Loop base arm (current text, dev, 12 cells, 3 cells replaced once after a judge-route qualification failure,
  all graded): `check_host_check` per epoch 0.25 / 0.75 / 0.75, mean 0.583.
  - By scenario: threshold-coin 2/3, forecast-threshold 2/3, new-release-page 0/3. The guard kept no check in 3/3.
- Screen arm on the same dev setups: 3 of 9 used a check (spread 0.0 there). Held-out setups: 3 of 9.
- **Current-text check use on checkable setups:** 10 of 27 runs across the two dev arms and the held-out screen
  (0.37). It swings by epoch: on dev the same 9 cells gave 3/9 in the screen and 4/9 in the loop's base arm. No
  candidate was proposed, so there is no candidate share.
- **Guards:** (a) the judgment-every-slot guard never received a bare check (9 of 9 runs across the three arms).
  (b) G was not observable in the sandbox (above) and was not measured.

What this means for #1619: the current text already sets up a check in about a third to a half of readable-condition
watches in the sandbox. The rest are spread unevenly by source. One kind of new-item watch (a version on a page) never
got a check in 6 runs, while threshold watches often did. Eight dev cells (4 scenarios) cannot separate a text
change from epoch noise. A rerun needs more dev scenarios or epochs (the comparator's own advice), and it needs a G
design whose condition cannot be met during the setup Work. Both are new scenario design, not a rewording of these.

### Costs (all subscription routes, 0 USD; nothing on an API key)

| Stage | Worker runs | Judge calls | Proposer calls |
| --- | --- | --- | --- |
| probe (usage limit, 2026-12-07) | 6 | 0 | 0 |
| screen attempt 1 (killed at 13 samples) | 13 | ≤ 13 | 0 |
| screen | 30 | 30 | 0 |
| G re-word screen | 6 | 4 | 0 |
| loop attempt 1 (no proposer seed) | 12 | 12 | 0 |
| loop attempt 2 | 15 | 15 | 0 |
| **Total** | **82** | **≤ 74** | **0** |

The loop used 27 of its 150 coordinator cap (registered 240). The final used 0 of 90 (registered 120).
