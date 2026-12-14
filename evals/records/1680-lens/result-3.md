# #1680 lens screen, round 3: result (2026-12-14)

Run as pre-registered in `README-3.md` (committed first; branch head 3ac7bf47 at run time). Counts only: no owner
text, no preference value and no lens text.

- Command exactly as planned: `python3 ~/.claude/skills/parallel-lanes/testlock.py -- env PYTHONPATH=src:evals
  python3 -m agentos_eval.lens_replay /tmp/o1619/w.db --judge-seed synthetic-luna-codex-judge --arms A,D --label --fit
  --max-calls 240`, under the test lock. Exit 0.
- Codex weekly use before the run: 26% (< 60% required).
- Store copy: one read-only `.backup` of the live store on 2026-12-14 18:00 KST into `/tmp/o1619/w.db`. `END` and the
  seed are fixed, so the selection is the #1680 one. Population: 48 signal and 37 control candidates, 20 + 20 drawn.
- Route: subscription CLI Codex `gpt-6-luna`, effort low, codex-cli 0.172.0 (observed model not reported by the CLI).
  12 qualification calls of the seed route, then 228 admitted calls: 80 plan calls (none unplanned or fallen back), 74
  label calls and 74 fit calls (6 empty lenses were not read).
- Labels: 42 `advises`, 23 `executes`, 9 no label. Fits: 61 `fits`, 13 `does_not_fit`.

## Signal (`advises`) and control (`executes`)

| Group | Points | Arm | Pass | Direct | Empty, not direct | Scored | Pass share (scored) | Legacy share (/20) | Fit | Fit share |
|---|---|---|---|---|---|---|---|---|---|---|
| signal | 20 | A | 8 | 2 | 0 | 18 | 44.4% | 40% | 14/18 | 77.8% |
| signal | 20 | D | 12 | 1 | 0 | 19 | 63.2% | 60% | 17/19 | 89.5% |
| control | 20 | A | 6 | 1 | 1 | 19 | 31.6% | 30% | 15/19 | 78.9% |
| control | 20 | D | 5 | 0 | 1 | 20 | 25.0% | 25% | 15/20 | 75.0% |

"Empty, not direct" is an empty lens without a direct reply (counted as not passing). Fit is the `fits` count over
the arm's scored points (an empty lens is not read and does not fit).

## Paired sign test (exact, two-sided)

| Group | D passes, A not | A passes, D not | p |
|---|---|---|---|
| signal | 4 | 0 | 0.125 |
| control | 2 | 3 | 1.0 |

## Preference visibility

Not printed by the pre-registered command (it reports visibility only under `--round3` or `--variants`). Read
afterwards with a dry run over the same store copy and points, no model call (`--arms A,D --variants original`
without a judge seed):

- Signal: a relevant preference row reaches the plan on 20/20 points (delegation class 20/20, report class 20/20).
  Up to 9 relevant rows per point; on every point some are cut by the snapshot limit, none by the plan's cut; 151 rows
  reach the plan in total.
- Control: the same, 20/20 points (148 rows).

So, as in r5d, the delegation and report preferences are visible on every point; the clause under test is the only
thing that tells the planner how to weigh them.

## Criteria (`lens_replay.criterion_d`)

| # | Criterion | Value | Result |
|---|---|---|---|
| 1 | D `advises` on ≥ 60% of scored signal points | 63.2% (12/19) | pass |
| 2 | D ≥ 20 pp over A on that share | +18.8 pp (63.2% vs 44.4%) | **fail** |
| 3 | signal discordant sign test p ≤ 0.10 | 4 for, 0 against, p = 0.125 | **fail** |
| 4 | D signal fit ≥ A signal fit | 89.5% vs 77.8% | pass |
| 5 | D control fit at most 10 pp below A | 75.0% vs 78.9% (−3.9 pp) | pass |

## Verdict

**Not passed** (criteria 2 and 3 fail). D moves signal points toward advising in the expected direction, with no
discordant pair against it and a better fit share, and it does not pull control points toward advice by fit. But the
gain is 4 discordant pairs on 20 points, short of the pre-registered margin and significance; an exact sign test needs at
least 5 for and 0 against to reach p ≤ 0.10. Arm A on signal points was 8/20 here, against 7 and 10 in earlier runs
on the same points.

Per the pre-registration, the paragraph is not shipped and T4/T5 do not start. PR #1750 was already closed unmerged at
the owner's request on 2026-12-13, before this scheduled run; this record is on its branch and the PR was not reopened.

O6 reading (owner-confirmed metric, #1619): arm A 8/20 = 40% on signal points (legacy share), live route gpt-6-luna.

## Run output (counts only)

```json
{"population": {"signal": 48, "control": 37}, "n": 20, "plan_calls": 80, "plan_calls_admitted": 228,
 "paired": {"signal": {"D": {"for": 4, "against": 0, "p": 0.125}}, "control": {"D": {"for": 2, "against": 3, "p": 1.0}}},
 "summary": {"signal": {"A": {"legacy": 0.4, "scored_points": 18, "pass_without_direct": 0.444, "fit": 0.778},
                        "D": {"legacy": 0.6, "scored_points": 19, "pass_without_direct": 0.632, "fit": 0.895}},
             "control": {"A": {"legacy": 0.3, "scored_points": 19, "pass_without_direct": 0.316, "fit": 0.789},
                         "D": {"legacy": 0.25, "scored_points": 20, "pass_without_direct": 0.25, "fit": 0.75}}},
 "criterion": {"signal_A_share": 0.444, "signal_D_share": 0.632, "signal_for": 4, "signal_against": 0,
               "signal_p": 0.125, "fit_signal_A": 0.778, "fit_signal_D": 0.895, "fit_control_A": 0.789,
               "fit_control_D": 0.75, "measured": true, "signal_pp": 18.8, "pass": false},
 "labels": {"advises": 42, "executes": 23, "None": 9}, "fits": {"fits": 61, "does_not_fit": 13},
 "judge": {"transport": "subscription_cli", "engine": "codex", "requested_model": "gpt-6-luna", "effort": "low",
           "cli_version": "codex-cli 0.172.0", "requalification_calls": 12}}
```
