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
| screen (`screen.sh current 3 subscription-cli:codex`, 10 scenarios × 3 epochs) | 2026-12-07 | 30 | ≤ 30 (cap 80) | 0 | pending |
