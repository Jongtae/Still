# #1680 lens screen, round 2: pre-registration (2026-12-08)

Committed before round 2 runs. Round 1 (`README.md`, `result.md`) did not measure the lens: its lexical rubric matched
no lens in either arm, and its plan route was `gpt-5.6-terra`, not the live model. Round 2 changes only those two
things. Counts only: no owner text and no lens text.

## Same as round 1

- Points: the same selection and seed (1680) over `/tmp/o1619/n.db`: 20 signal + 20 control points (populations 48 / 37).
- Input rebuild through the production builders on a scratch copy; arms A (`brief.lens` paragraph of `origin/main`
  2757bbd2) and B (this branch's paragraph, unchanged since round 1); one plan call per point per arm.
- Pass criteria: B labelled advising on ≥ 60% of signal points **and** ≥ 30 pp over A; B labelled executing on ≥ 80%
  of control points. A failed or fallback plan, a failed label call, or an empty lens counts as not passing.

## Changed

- **Route**: the live plan/judgment route. The store copy's `decision_route` is `subscription_cli` / Codex
  `gpt-6-luna` (policy `fastest_qualified`, effort low), so the plan call and the label call run on the seed
  `synthetic-luna-codex-judge` (Codex `gpt-6-luna` set explicitly, effort low), as #1619 round 2 did.
- **Reading the lens**: one label judgment per returned non-empty lens through the shipped decision engine of the same
  route (`engine.choose`, candidates `advises` / `executes`), with the fixed question:

  > A plan names the professional practice whose standards frame the report a worker gives its owner. Does the
  > practice this lens names give a report that explains or advises (the reasons, the risk and the fit to the owner's
  > goals and situation, a recommendation), or one that executes or monitors orders and tasks? Choose advises or
  > executes. This judgment does not authorize any action.

  Signal point passes on `advises`; control point passes on `executes`.
- **Calls**: 80 plan calls + at most 80 label calls = at most 160, plus the seed's qualification; hard cap 160.
  Codex weekly use read first (< 60% required); run under the parallel-lanes test lock.
- Command: `python3 ~/.claude/skills/parallel-lanes/testlock.py -- env PYTHONPATH=src:evals python3 -m agentos_eval.lens_replay /tmp/o1619/n.db --judge-seed synthetic-luna-codex-judge --label --max-calls 160`

## If it passes

The rule ships: the #921 recall plan recordings this prompt change invalidates are re-recorded if that is the
required path (call count stated first, ≤ 130), CI fixed, auto-merge enabled. If it fails, PR #1686 stays open with
the record.
