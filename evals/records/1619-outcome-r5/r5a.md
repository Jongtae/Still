# #1619 outcome goal, round 5, lane R5a (#1692): pre-registration (2026-12-08 KST)

Committed before measurement. Records carry counts only, never owner text.

Change under test: behind the live switch `STILL_CHECK_HIT_ACT` (`off` default / `on` / `alternate` by even KST
date, read at call time), (1) a line's check list in the plan-then-execute guidance carries each check's recorded
counts (wakes today and in total, plan requests sent), and a check that woke and sent nothing is pointed at the
guidance's existing branch (prove a script that sends the plan's calls when its condition is met, then replace the
check); (2) a run woken by a check while that check's current plan has calls gets one host sentence: this wake is
the moment to act on the current plan's calls. Payment path unchanged (CheckApprovals, payment autonomy).

## Screen 1: deterministic (store copy `/tmp/o1619/w.db`, 2026-12-08 20:41 KST, read-only)

Every `condition_check` `woken` handoff created on 2026-12-08 KST. Count: woken runs; of those, runs whose check
row had a plan with `calls` written before the wake (latest `update_check_state` evidence keys of the row's line
before the wake; the sealed state itself is not read); runs where the new sentence would be added under `on`
(production predicate, plan presence approximated by that evidence); and `off` adds nothing (unit test).

Pass: the sentence would be added to >= 80% of the 12-08 woken runs whose check had a plan with calls, and to none
under `off`.

## Screen 2: judgment-point replay (live route)

Points: the 12-08 woken runs of Screen 1, sampled with seed 1692, at most 24. Each point's first-plan inputs are
rebuilt through the production builders on a scratch copy (as `lens_replay.py`), and the shipped
`Orchestration.first()` is asked once per arm: A = current input (switch off), B = input + the new sentence(s)
(switch on, plan presence forced for the point). Each returned plan's brief (notes and lens) is read by one label
judgment: does the brief direct the worker to act now on the current plan's calls (send the planned requests in
this run), or to re-plan / watch / report only? Labels `acts` / `replans`.

Judge = live route, subscription CLI Codex seed `synthetic-luna-codex-judge` (no API key, no USD). Planned calls:
24 points x 2 arms x (1 plan + 1 label) = 96, cap 100 (plus qualification). Codex weekly meter read first: 32% (< 60%).

Pass: B directs acting on >= 60% of points and >= 30 pp over A.

Final (live, after merge): alternate days, O1/O5 on on-days: woken runs with a current plan that make an effect
attempt, compared with off-days. Engine: Claude.

## Amendment before any model call (same day)

A model-free rebuild of 2 points showed the plan call never reads the woken run's handoff: its request is the
run's message plus the run fact (`work_orchestration`), and the handoff and the new sentence reach only the
worker's own envelope (`preparation_history`). So the sentence is also added to the plan's request of a woken run
(`check_hit_fact`, the way #1667's `line_task_fact` adds the line's task), under the same switch. Screen, points,
arms, calls and pass criteria are unchanged; arm B's input is "input + the new sentence" for the plan as well.

## Result (2026-12-08 KST): screen 1 passes, screen 2 fails; not adopted (record only)

Measured at commit `d6bd6e03` (PR branch `fix/1692-check-hit-acts`; the implementation, tests and
`evals/agentos_eval/check_hit_replay.py` stay in the PR's commits and are reverted from the merged tree).

Screen 1 (deterministic): 32 woken handoffs on 12-08 (2 rows, both on a line, all with a check); the production
`handoff_event` finds 32/32; 32/32 had a plan with `calls` written the same day before the wake; the sentence would
be added to 32/32 under `on` (100% >= 80%). `off` adds nothing (unit tests). Pass.

Screen 2 (judgment-point replay, 24 points, seed 1692): the sentence reached the plan's request in B 24/24 and in
A 0/24. Plans: 48 asked, B 1 unplanned, B 1 empty brief; 46 labels, all `replans`. B directs acting 0/24 (0%),
A 0/24 (0%), +0 pp. Fail (needs >= 60% and >= 30 pp).

Calls: 94 admitted of the cap 100 (48 plan + 46 label), plus 12 judge requalification calls. Judge: subscription
CLI Codex (`codex-cli 0.172.0`, `gpt-6-luna`, effort low, explicit). Codex weekly meter 32% before, 38% after.

Reading: one host sentence in the request does not change what the planner writes for the worker; its briefs for
these runs keep framing judgment and re-planning. Screen 2 reads the plan's brief only; the worker also reads the
sentence directly after the check's handoff, which this screen did not measure. A next screen, if any, should read
the worker's first tool choice on the woken run (effect attempt or not) rather than the plan's brief.
