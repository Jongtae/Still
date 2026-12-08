# #1619 round 5, lane r5d (#1694): lens from a saved preference, pre-registration (2026-12-08)

Committed before anything is measured. Counts only: no owner text, no preference value, no lens text.

## Change under test

Arm C adds one generic clause to `brief.lens` in `src/personal_agent/prompts/planner.md`: "An owner-saved preference
in owner_profile about how they want to be advised or reported to in this kind of matter settles the practice the lens
takes." Pattern adopted: `prompts/voice.md` (a saved `profile.preference.voice` overrides the defaults). No site,
provider or task branch (C16); no authority change (C17).

## Screen 3

- **Points**: the #1680 selection and seed (1680, same `END`, 14 days): 20 signal + 20 control owner-typed Works, over
  the store copy `/tmp/o1619/w.db` (opened `mode=ro&immutable=1`; a scratch backup is rebuilt for the production
  builders). The population counts are reported so a drift from the #1680 copy is visible.
- **Arms**: A = `brief.lens` of `origin/main` (`lens_replay.LENS_A`), C = this branch's paragraph. One plan call per
  point per arm through the shipped `Orchestration.first()`.
- **Route**: live plan/judgment route, the seed `synthetic-luna-codex-judge` (subscription CLI Codex `gpt-6-luna`,
  effort low), as #1680 round 2.
- **Label**: one live-route label call per non-empty lens with the #1680 round 2 question (`LABEL_QUESTION`,
  `advises` / `executes`). Signal point passes on `advises`; control point passes on `executes`. A failed or fallback
  plan, an empty lens or no label counts as not passing.
- **Visibility, read first** (no model call): per point, the current `profile.preference.*` rows whose key names how
  the owner wants answers, advice or reports (`lens_replay.PREFERENCE_KEY`) are counted in the first-plan profile
  snapshot (its size limit) and after the plan's `owner_profile` cut (`cut_profile_fact`). Points where none reaches
  the plan are "cut points"; passes are reported for visible and cut points separately. If most signal points are cut,
  visibility is the defect to fix first and the clause is not shipped from this screen.
- **Calls**: 80 plan + at most 80 label = at most 160 admitted calls (hard cap 160), plus the seed's qualification
  calls reported separately. Codex weekly use read first: 32% (< 60% required). Run under the parallel-lanes test lock.
- Command: `python3 ~/.claude/skills/parallel-lanes/testlock.py -- env PYTHONPATH=src:evals python3 -m
  agentos_eval.lens_replay /tmp/o1619/w.db --round3 --label --judge-seed synthetic-luna-codex-judge --max-calls 160`

## Pass criteria (`lens_replay.criterion3`)

1. C labelled `advises` on ≥ 60% of signal points, **and**
2. C ≥ 25 pp over A on signal points, **and**
3. Controls: on control points with no relevant preference reaching the plan (all control points if none is such a
   point), |C − A| in points labelled `executes` ≤ the A-vs-A noise, taken as max(2, |A now − A in #1680 round 2| on
   the signal group, the same on the control group); round 2's A was 7 and 7 on these points and this route. The
   discordant control pairs are reported as well.

## If it passes

The clause ships: the #921 recall plan recordings this prompt change invalidates are re-recorded only if CI requires it
(call count stated first, ≤ 130), CI made green, auto-merge enabled. If it fails, `planner.md` is reverted and only this
record and the replay tooling ship.
