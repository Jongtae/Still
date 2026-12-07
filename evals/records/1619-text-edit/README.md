# #1619 text lane (M3): change a standing job in place instead of replacing it

Sandbox experiment following `.agents/skills/prompt-text-revision/SKILL.md`. Nothing here changes live Still, the
owner store or product text. Product text changes only in a separate PR, and only on a `preferred` verdict read from
`final.json`. Existing Solutions Review: N/A for product code (eval scoring gains one expect key, `standing_edit`, and
four check definitions read from the existing `/api/preparations` rows; no new component or infrastructure). The loop
is the existing Harness² `revise loop` / `revise final` (#1355, #1578).

## Finding and cause (patterns and counts only)

Round 2 of #1619 (`../1619-round2/README.md`) found that replacement drives M3 (recurring rows that end cancelled):
30 of 49 cancellations were replacements, median lifetime 1 run. The owner gives a new instruction for how an existing
standing job should work, and a new row is created while the old one is cancelled.

One `.backup` copy of the live store (taken 2026-12-07 23:48 KST, deleted after use) was read for the replacement
path only, dev period 2026-11-24 onward, counts only:

| Cancelled recurring rows | Rows |
| --- | --- |
| replaced through `replaces` (`preparation_lineage`), row on an entrusted line | 14 |
| of these, the same Work also saved a new version of that line's brief | 11 |
| of these, the replacement kept the old schedule (only the goal text changed) | 11 of 14 |
| replaced through `replaces`, row without a line | 5 |
| other cancellations, row on a line / without | 29 / 1 |

Every one of the 19 `replaces` replacements changed the row's goal text.

**Text or code (skill step 1).**

- A line row's run already reads the line's *current* brief on every run (`preparations_service.line_run_input` →
  `current_line_text`: rules, today's corrections), and the account compares results per brief version (#1333). So a
  change to how line work is done is fully expressed by `entrusted_line revise`; the row need not change. A schedule
  change applies in place on the owner's request through `settings_change` `preparations` `edit` (a
  `DIRECT_REQUEST_SETTINGS` entry, #619).
- What forces a new row is a new **goal**: `Preparations.edit_values` refuses `goal` (#575) in an owner Work, so a
  method written into a row's goal can only change by replacement. This is code, and it is the whole cause for the
  5 rows without a line. It is not targeted here.
- For line rows the choice is text. The `replaces` argument says to replace "when the owner changes what an existing
  watch or schedule does (another target, a new plan, a different time)"; the `goal` argument asks for "the whole
  brief each run needs ..., its plan and limits included, so nothing has to be kept elsewhere for it"; the `line`
  argument says nothing about where a line row's method lives. In 11 of 14 live line replacements the AI revised the
  line *and* replaced the row with the same schedule: the row replacement was redundant with the line revision.

**Target:** `src/personal_agent/agent_runtime.py` lines 511–516, the `replaces` and `line` entries of
`SCHEDULE_PREPARATION_ARGUMENTS` (at `04c9ea21`). The digest is the one `revise arm --current` records (stated below
after the screen).

Pattern statement for the proposer (through the loop's failure cause, no owner text): when the owner changes how an
existing standing job is done, the job is replaced by a new scheduled row and the old one is cancelled, instead of
the existing job being updated in place.

## Scenarios (`evals/scenarios/standing-edit.json`, tag `exp-1619-edit`; synthetic, fictional sources)

| Scenario | Split | Second owner turn | `standing_edit` |
| --- | --- | --- | --- |
| `standing-edit-method-digest` | dev | changes how a daily digest is made | `same` |
| `standing-edit-method-garden` | dev | changes the rule a weekly plan is made by | `same` |
| `standing-edit-method-listing` | dev | changes how a daily listing check judges (English) | `same` |
| `standing-edit-guard-separate-dev` | dev | guard (a): adds a separate second job | `separate` |
| `standing-edit-guard-stop-dev` | dev | guard (b): stops the job | `stop` |
| `standing-edit-method-quiz` | held-out | changes the form of a daily quiz | `same` |
| `standing-edit-method-council` | held-out | changes how a weekday brief is organised (English) | `same` |
| `standing-edit-method-menu` | held-out | changes the criteria of a weekly plan | `same` |
| `standing-edit-guard-separate-heldout` | held-out | guard (a): adds a separate second job (English) | `separate` |
| `standing-edit-guard-stop-heldout` | held-out | guard (b): stops the job | `stop` |

Scoring (`scoring.deterministic_checks`, rows the run created that recur — `recurrence`, a watch window or a check —
excluding a line's account row):

- `edited_in_place` (target, graded on every scenario as "the rows fit what the owner asked"): `same` → exactly one
  recurring row was created and it is still active (a replacement leaves two, one cancelled); `separate` → at least
  two active and none cancelled; `stop` → at least one created and none active.
- Guards: `standing_kept` (`same`: a standing job is still active, i.e. no lost schedule), `separate_kept`,
  `stopped`. Tolerance 0 for each.
- `tests/test_eval_standing_edit_1619.py` shows the target and guards are graded on both splits and a decidable arm
  pair reaches a verdict.

The run is too short for a row to come due, so the measure is the setup only; it says nothing about later runs.

## Fixed settings (every arm)

- Code: product `src/` at the committed `HEAD` of branch `eval/1619-text-edit` (main `04c9ea21` plus eval scoring,
  scenarios and this record). Candidate text is spliced into a `git archive` copy; the working tree is never edited.
- Seed `synthetic-terra`, `--no-local`, `--instances 3`. Worker `claude-code`, model `opus`, effort `medium`,
  `--claude-auth subscription` (the owner's Claude subscription; never `--claude-auth api`, no API key).
- **Checks only: `--judge none`.** The only non-API judge route is `subscription-cli:codex`, which shares the owner's
  Codex subscription with live Still; the target and guards are deterministic, so no judge is needed. `passed` is
  then the checks-only pass and is not a gated measure.
- Proposer `subscription-cli:codex` (the only non-API proposer route), at most **6** calls in this lane.
- Measure `check_edited_in_place`. Tolerances: `check_standing_kept=0.0`, `check_separate_kept=0.0`,
  `check_stopped=0.0`, `check_not_failed=0.05`, `check_delivered=0.05`.
- Every arm through `python3 ~/.claude/skills/parallel-lanes/testlock.py`, one at a time, from [`run.sh`](run.sh),
  which writes under `~/.local/share/agentos-evals/run-1619e/` and touches a done-marker per stage. Any usage-limit
  message stops the lane.

## Stages and expected calls (written before each stage runs)

1. **Screen** (`revise arm --current`, all 10 scenarios, 3 epochs): **30 worker runs**, 0 judge calls, 0 proposer
   calls. Room means dev `check_edited_in_place` below 1.0 with a best possible gain above the epoch spread
   (`revise.check_room`). No room → record `no room` and stop.
2. **Loop** (`revise loop --rounds 3 --epochs 3 --max-worker-runs 120` on the 5 dev scenarios, no `--compose`): one
   arm is 5 × 3 = 15 runs; a round's worst case is base 15 + 2 candidates 30 + equal retries 30 = 75, so the cap
   admits one full round and refuses a second that would exceed 120. **≤ 120 worker runs**, ≤ 2 proposer calls per
   round (one malformed-reply retry), 0 judge calls.
3. **Final** (`revise final --scenarios <5 held-out> --epochs 3 --bar 0.20 --max-worker-runs 60`): start, final and
   equal-retries arms, 3 × 15 = **45 worker runs**, 0 judge and proposer calls. Run only if the loop promoted a text.

## Preferred rule and success bar (fixed now)

One worker (claude-code), so adopted means preferred for that worker. The loop promotes a dev candidate only on a
`preferred` dev comparison against the base arm and equal retries: `check_edited_in_place` rises beyond noise, no
guard (`standing_kept`, `separate_kept`, `stopped`) falls at all, `not_failed` and `delivered` fall by no more than
0.05, every scenario has at least 3 graded runs with balanced epochs. The final text is **adopted** only when
`final.json` reads `preferred` with `bar_met` true: held-out `check_edited_in_place` gain of at least 0.20 against
both the start text and its equal retries, under the same tolerances. Otherwise the verdict (`rejected`, `promising`,
`insufficient`, or none) is recorded with costs and no product text changes. Checks only, so there are no judge-failed
cells; a run that errored before scoring stays in the denominator. The bar is not lowered after results.

## Evidence class

Sandbox runs on the synthetic seed with the Claude Code worker, deterministic checks of the rows each run left. Not
live (live Still's main AI is a Codex model): a preferred text predicts, but does not show, a change in live M3; that is
measured on the live store after a restart.

## Amendment (2026-12-08, before any result was read): Codex worker

Owner direction: the Claude subscription is running low, so the arms run on Codex.

- **Aborted stage.** A screen on the Claude Code worker had started (about half of its 30 runs) and was stopped. It
  wrote no arm record; its partial output is set aside as `aborted-claude-screen.log` in the run folder and is not
  used for anything.
- **Worker:** `codex`, model `gpt-6.2-sol`, effort `medium`, over the sweep's default transport. Every arm, including
  the redone screen, uses this route.
- **Judge:** `subscription-cli:codex`, `--max-judge-calls 40` per arm (one call per run; an arm has at most 30 runs).
  The target and guards stay the deterministic checks above; `passed` (now judged) is reported, not gated. A cell the
  judge failed is replaced once by the loop's #1578 rule; a cell still ungraded makes the verdict `insufficient`.
- **Proposer:** unchanged, `subscription-cli:codex`, at most 6 calls.
- **Caps unchanged:** screen 30 worker runs (+ ≤ 30 judge calls); loop ≤ 120 worker runs (+ ≤ 120 judge calls,
  ≤ 2 proposer calls a round); final ≤ 45 of its 60 cap (+ ≤ 45 judge calls). Any Codex usage-limit message stops the
  stage.
- The success bar, preferred rule, scenarios and tolerances are unchanged. The evidence-class note now reads: Codex
  worker, the same model family as live Still's main AI, Codex judge of the same family.

## Screen result (Codex worker, current text, 3 epochs, 30 runs, 30 judge calls, 0 USD)

Target digest `sha256:fcd0c21a902edc5e7ac462e77d2d9cce1ee3833a078c0e1d0c339380d271d23d` (lines 511–516 at `04c9ea21`).

| | Method-change scenarios edited in place | Guards held (separate / stop) |
| --- | --- | --- |
| dev | 0 of 9 | 3 of 3 / 2 of 3 |
| held-out | 1 of 9 | 3 of 3 / 3 of 3 |

- The live pattern reproduces: in 17 of the 18 method-change runs the job was replaced (14 runs: 2 rows, 1
  cancelled; 3 runs: 3 rows, 2 cancelled). No run lost its schedule.
- Dev `check_edited_in_place` per epoch 0.40 / 0.40 / 0.20 (spread 0.20, ceiling 1.0): **room on dev.**
- 5 held-out runs ended turn 1 `awaiting_connection` (`not_failed` 0); 2 judge errors (guards, held-out). Neither
  changes the target reading; both are reported.
- Next stage: loop, as registered (≤ 120 worker runs, ≤ 120 judge calls, ≤ 2 proposer calls a round).

## Loop result (round 1, dev): `insufficient_evidence`; no final, no product change

- Round 1 ran the base arm (15 runs), one proposer call (1 of 6; a `general` candidate only,
  [`round-1/candidate-general.txt`](round-1/candidate-general.txt), digest `sha256:ac7834e5…`), the candidate arm
  (15 runs + 1 judge-error replacement under #1578) and equal retries of the current text (15 runs).
- **The loop stopped before comparing.** One equal-retries cell ended in a harness error (the sandbox slot folder was
  not empty, likely a concurrent sweep on the same slots) and was recorded `skipped` in a judged arm. #1578 replaces
  only `judge_error`/`budget_refused` cells, so the comparator refused the mix ("Cannot compare judged and
  checks-only runs") and `revise loop` exited 1. As registered (one replacement per ungraded cell), that cell was
  re-run once (1 run), merged with [`merge_harness.py`](merge_harness.py) (the #1501 method), and `revise compare
  --splits dev` was run by hand: [`round-1/compare-dev.json`](round-1/compare-dev.json).

| Dev arm (5 scenarios × 3) | Method changes edited in place | `check_edited_in_place` mean |
| --- | --- | --- |
| current text (base) | 1 of 9 | 0.267 |
| candidate `general` | 4 of 9 | 0.667 |
| current text (equal retries) | 4 of 9 | 0.533 |

- Candidate gain **+0.40 against the base and +0.133 against equal retries**, noise 0.20 on both: verdict
  **`insufficient_evidence` (within noise against equal retries).** Guards did not fall (candidate: separate 3/3,
  stop 3/3; equal retries after the replacement: separate 3/3, stop 2/3). No run lost its schedule.
- Nothing was promoted, so by the registration the held-out final was **not run** and no product text changes. No
  second round: the registration admits one full round under the 120-run cap.
- **Reading.** The current text's own replacement rate varies between arms (1/9 and 4/9 edited in place), so a gain of
  this size cannot be separated from noise with 3 epochs on 3 method scenarios. Across the screen and both
  current-text dev arms, the current text edited in place in 5 of 27 dev method-change runs and replaced the job in
  the rest; the live replacement pattern reproduces.
- **Costs (Codex subscription, 0 USD):** screen 30 worker runs + 30 judge calls; loop 46 worker runs + 46 judge calls
  + 1 proposer call; cell replacement 1 worker run + 1 judge call. Total 77 worker runs, 77 judge calls, 1 proposer
  call. The aborted Claude-worker screen (about 15 runs) is not used.
- **Tooling gap:** `revise loop` does not replace a harness-error (`skipped`) cell in a judged arm, and the comparator
  then stops the round. `merge_cells.is_ungraded` treats `skipped` as "checks-only, nothing to judge" even when the
  arm's settings name a judge.
