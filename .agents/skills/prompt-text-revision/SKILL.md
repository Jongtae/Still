---
name: prompt-text-revision
description: Turn a live finding whose cause is versioned text a worker is given (src/personal_agent/prompts/*.md, bundled skill content, a tool description) into a pre-registered Harness² revision run, and on a `preferred` verdict into a product-text PR and a live restart. Use when a session diagnoses a live failure, a goal check hands one off, or someone asks to improve a prompt or bundled skill from run evidence. Development process only; not Still runtime code.
---

# Prompt-text revision (Harness², #1579)

Thin process skill. The tooling and its exact CLI are in `evals/README.md`, sections "Versioned-text revision candidates" and "Automatic revision loop" (code: `evals/agentos_eval/revise.py`, `revise_loop.py`). Read them before running anything and follow them where they differ from this file. Models and judges run on subscription routes (0 USD): never an API key, never `--claude-auth api`. Report what you observed; never claim a verdict you did not read from `final.json` or a comparison file.

Records to copy the shape from: `evals/records/1355-auto-loop/README.md` (bar fixed before results; why it ended "none": no held-out room, arm noise, an ungraded cell), `evals/records/1501-watch-rerun/` and `evals/records/1450-watch-confirm/` (pre-registration, preferred rule for both workers, ungraded-cell replacement, `run.sh` with lock and done-marker), `evals/records/1399-route-choice/README.md`.

## 1. Text or code?

Read the failing Work's tool events and the text the worker was given. It is a text cause only when the worker had the capability and the facts and the shipped wording led it wrong (missing, ambiguous or contradicting sentence). A missing tool, wrong routing, a blocked path, a bug or stale state is code: stop here and use the normal issue, branch, PR fix path. Name the exact target (one file under `src/`, optionally a line range). Evals, scenarios, judges and tolerances are never a target.

## 2. Scenarios

Write synthetic scenarios in `evals/scenarios/*.json` (copy the format of a neighbouring file) that reproduce the pattern: at least 3 dev and 3 held-out, plus one guard per split that an over-broad fix would break. Held-out reproduces the same pattern with different surface details. The repository is public: never copy owner messages, names, sources or Work ids; use patterns and counts only. C16: no scenario, cause statement or candidate text names a site, provider, category or task; the revised text must be a general method. Check they load with `PYTHONPATH=src:evals python -m agentos_eval scenarios`, and regenerate the task-coverage doc if the repo requires it.

## 3. Screen first

Run `revise arm --current` on dev and held-out (same pinned `--worker-model` and `--worker-effort` for every arm, at least 3 epochs). `revise.check_room` must show room on dev. If the current text already sits at the ceiling, or the best possible gain is within the epoch spread, stop: add scenarios or trials, choose another target, or record `no room` and close. Never weaken scenarios until the text fails.

## 4. Pre-register, then commit

Create `evals/records/<issue>-<slug>/README.md` before any real arm: target and digest, cause (pattern statement, no owner text), scenario table with splits, fixed settings (seed, workers, models, effort, judge `subscription-cli:codex`, instances, epochs, judge caps), a worker-run cap with its arithmetic, the success bar, the `preferred` rule (per worker, against both current and equal-retries arms; pass, guard and tolerance limits; adopted only when preferred for every worker used) and the ungraded-cell rule. Commit it before any arm runs. The bar is never lowered after results.

## 5. Run

- Background only, one arm at a time, through the machine-wide lock: `python3 ~/.claude/skills/parallel-lanes/testlock.py -- <command>`, from a `run.sh` that writes under `~/.local/share/agentos-evals/run-<issue>/` and touches a `DONE` marker (see the #1501 `run.sh`). Wait on the marker with one background wait, not tight polling.
- Loop: `revise loop --target ... --scenarios <dev ids> --rounds 3 --epochs 3 --max-worker-runs <cap> --proposer subscription-cli:codex ... --out <folder> -- <sweep args>`. Then once: `revise final --loop <folder>/loop.json --scenarios <held-out ids> --epochs 3 --bar 0.20 --max-worker-runs <cap>`. State the worker-run cap in the record; a run over cap is not started.
- A judge-failed cell (`judge_error`, `budget_refused`) or a malformed proposer reply must not decide the verdict. #1578 adds proposer retry and ungraded-cell replacement into the loop. If it is not merged (`gh issue view 1578`), re-run those cells once and merge them as `evals/records/1501-watch-rerun/merge_cells.py` does; a cell still ungraded makes the verdict `insufficient`.
- Never edit the working tree's product text during the run. Do not touch the owner's main checkout or `~/.local/share/agentos`.

## 6. Verdict

Read the verdict as pre-registered.

- **Not preferred** (`rejected`, `promising`, `insufficient`, none): commit the record (verdict, costs, reasons) and stop. No product change.
- **Preferred**: open a product-text PR (own issue and branch) carrying the record, a change table (`file | sentence | change | origin`) and the contradiction pass the PR template asks for (worker, planner, judgment, relevant skill, contract). Text that changes authority, approval, payment or secret semantics is escalated: Codex review of the exact final head, and the owner merges (no AI merge). Otherwise it is not escalated: `gh pr merge --auto --squash`. After merge, restart live Still only through `~/.local/bin/still-restart`, then check the next live Works for the original pattern.

## 7. Cost and handoff

Expect hours: #1399 ran 289 worker runs in about 11 hours; #1501 about 200 plus replacements. Plan the session around the background run and work other lanes meanwhile. A session's goal check that finds a text-cause finding may hand it here with the finding's pattern and counts only.
