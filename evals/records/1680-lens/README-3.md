# #1680 lens screen, round 3: pre-registration (2026-12-09)

Committed before round 3 runs. Counts only: no owner text, no preference value and no lens text.

## Why a round 3

- Round 2 (`README-2.md`, `result-2.md`): arm B read the lens from the conversation, revised it when the owner's later
  turns asked for reasons or advice, and kept a settled lens. It reached 9/20 against A's 7/20 on signal points, within
  discordant noise (6 for, 4 against).
- #1694 (`evals/records/1619-outcome-r5/r5d.md`): a clause letting a saved preference settle the lens moved every
  discordant signal point away from advising (0 for, 5 against; sign test p = 0.0625). The relevant preferences
  reached the plan on 40/40 points. Most of them are about delegating and carrying out work.
- #1743 (PR #1744) changed how the screen is read:
  - it adds a blind fit judgment;
  - it separates direct replies (an empty lens by design) from missed lenses;
  - it reports discordant pairs with an exact sign test.

## Change under test

Arm D is this branch's `brief.lens` paragraph in `src/personal_agent/prompts/planner.md`. It is round 2's B paragraph
unchanged, plus one generic sentence:

> Saved preferences about how work is delegated, carried out, notified or reported do not by themselves decide the
> practice; a preference the owner stated for a professional approach may guide it when it fits what the owner wants
> now.

No site, provider, practice or task branch (C16). No authority change (C17): the paragraph still says the lens never
adds work, changes the goal or grants any permission.

## Screen

- **Points**: the #1680 selection and seed (1680, same `END`, 14 days), 20 signal + 20 control owner-typed Works, over
  the store copy `/tmp/o1619/w.db` used by r5d. The population is reported so drift from #1680/r5d is visible.
- **Arms**: A = `lens_replay.LENS_A` (main), D = this branch. One plan call per point per arm through the shipped
  `Orchestration.first()`.
- **Route**: the seed `synthetic-luna-codex-judge` (subscription CLI Codex `gpt-6-luna`, effort low), as in round 2
  and r5d.
- **Readings per non-empty lens**:
  - the round 2 label (`LABEL_QUESTION`, `advises` / `executes`), kept for O6 comparability;
  - the #1743 blind fit judgment (`FIT_QUESTION`, `fits` / `does_not_fit`). It reads the point's owner message and
    up to 6 earlier turns, never the arm.
- **Scoring**:
  - An empty lens with a direct reply is `direct` and leaves the scored points.
  - An empty lens without one, a failed or fallback plan, or a failed reading counts as not passing.
  - Signal points pass on `advises`, control points on `executes`.
- **Calls**: 80 plan + at most 80 label + at most 80 fit = at most 240 admitted calls, hard cap 240, plus the seed's
  qualification calls reported separately. Codex weekly use is read first and must be < 60%. The run goes under the
  parallel-lanes test lock.
- **Command**: `python3 ~/.claude/skills/parallel-lanes/testlock.py -- env PYTHONPATH=src:evals python3 -m
  agentos_eval.lens_replay /tmp/o1619/w.db --judge-seed synthetic-luna-codex-judge --arms A,D --label --fit
  --max-calls 240`

## Pass criterion (`lens_replay.criterion_d`)

D passes only if all of these hold:

1. On signal points without a direct reply, D is labelled `advises` on ≥ 60%, **and**
2. D is ≥ 20 pp over A on that share, **and**
3. the signal discordant pairs (D passes and A does not, against the reverse) give an exact two-sided sign test
   p ≤ 0.10, **and**
4. D's fit share on signal points is no lower than A's, **and**
5. D's fit share on control points is at most 10 pp lower than A's.

The control `executes` label is reported but not used as a criterion: it stayed at 35–55% for every arm in round 2
and r5d, so it measures the label question as much as the lens. Fit on control points (5) guards against D pulling
execution requests toward advice.

Arm A has moved 7 → 10 on signal points between two earlier runs on the same points. That is why criterion 3 is
paired and the totals are not read alone.

## Afterwards

- **If D passes**: T4 follows (D under `--variants`: none / delegation / report preferences on the same points,
  pre-registered separately). Then T5 repeats A and D three times. The paragraph ships only after those, so this PR
  does not merge on a single pass.
- **If D fails**: the PR stays open with the record and the paragraph is not shipped, as in rounds 1–2.

The result goes in `result-3.md`.
