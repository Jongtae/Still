---
name: prompt-text-revision
description: Turn a live finding whose cause is versioned text a worker is given (src/personal_agent/prompts/*.md, bundled skill content, a tool description) into a pre-registered Harness² revision run, and on a `preferred` verdict into a product-text PR and, where permitted, its live observation. Use when a session diagnoses a live failure, a goal check hands one off, or someone asks to improve a prompt or bundled skill from run evidence. Development process only; not Still runtime code.
---

# Prompt-text revision (Harness², #1579)

Thin process skill. The tooling and its exact CLI are in `evals/README.md`, sections "Versioned-text revision candidates" and "Automatic revision loop" (code: `evals/agentos_eval/revise.py`, `revise_loop.py`). Read them before running anything and follow them where they differ from this file. Models and judges run on subscription routes (0 USD): never an API key, never `--claude-auth api`. Report what you observed; never claim a verdict you did not read from `final.json` or a comparison file.

This skill grants no authority. The owner's request or the active goal covers the run and its call budget; merge, restart and live observation are separate ([Goal Execution, *Five separate authorities*](../../../docs/goal-execution-contract.en.md#proposed-bounded-research-delegation)). Without a covered call budget, stop after step 2 and hand over.

Records to copy the shape from: `evals/records/1355-auto-loop/README.md` (bar fixed before results; why it ended "none": no held-out room, arm noise, an ungraded cell), `evals/records/1501-watch-rerun/` and `evals/records/1450-watch-confirm/` (pre-registration, preferred rule for both workers, ungraded-cell replacement, `run.sh` with lock and done-marker), `evals/records/1399-route-choice/README.md`.

## 1. Text or code?

Read the failing Work's tool events and the text the worker was given. It is a text cause only when the worker had the capability and the facts and the shipped wording led it wrong (missing, ambiguous or contradicting sentence). A missing tool, wrong routing, a blocked path, a bug or stale state is code: stop here and use the normal issue, branch, PR fix path. Name the exact target.

`revise` accepts one existing UTF-8 file under `src/`, optionally one line range, and never the adoption rule `src/personal_agent/arm_verdict.py`. A candidate may change Markdown, only the string literals of a Python file, or only the wording in `src/personal_agent/messages.json`. The loop runs bundled dev scenarios only, and refuses world sweeps and `--worker both`. Root `skills/`, governance text, code behavior, owner replay and the live twin are outside it: use the normal fix path or the live twin's own procedure ([evals/live_twin](../../../evals/live_twin/README.md)) instead of forcing them through. Evals, scenarios, judges and tolerances are never a target.

## 2. Scenarios

Write synthetic scenarios in `evals/scenarios/*.json` (copy the format of a neighbouring file) that reproduce the pattern: at least 3 dev and 3 held-out, plus one guard per split that an over-broad fix would break. Held-out reproduces the same pattern with different surface details. The repository is public: never copy owner messages, names, sources or Work ids; use patterns and counts only. C16: no scenario, cause statement or candidate text names a site, provider, category or task; the revised text must be a general method. Check they load with `PYTHONPATH=src:evals python -m agentos_eval scenarios`, and regenerate the task-coverage doc if the repo requires it.

## 3. Screen first

Run `revise arm --current` on dev and held-out (same pinned `--worker-model` and `--worker-effort` for every arm, at least 3 epochs). `revise.check_room` must show room on dev. If the current text already sits at the ceiling, or the best possible gain is within the epoch spread, stop: add scenarios or trials, choose another target, or record `no room` and close. Never weaken scenarios until the text fails.

## 4. Pre-register, then commit

Create `evals/records/<issue>-<slug>/README.md` before any real arm: target and digest, cause (pattern statement, no owner text), scenario table with splits, fixed settings (seed, workers, models, effort, judge `subscription-cli:codex`, instances, epochs, judge caps), a worker-run cap with its arithmetic, the success bar with the question it answers, the `preferred` rule (per worker, against both current and equal-retries arms; pass, guard and tolerance limits; adopted only when preferred for every worker used) and the ungraded-cell rule. Commit it before any arm runs. The bar is never lowered after results.

Choose the bar for this question. The +20 points (`--bar 0.20`) of #1355 decided one thing: whether to propose a runtime self-revision mode. It is not a general adoption threshold, and #1355's verdict stands as recorded. An ordinary text fix needs `preferred` on held-out, plus any minimum gain the record states and justifies before the run.

## 5. Run

- Background only, one arm at a time, through the machine-wide lock: `python3 ~/.claude/skills/parallel-lanes/testlock.py -- <command>`, from a `run.sh` that writes under `~/.local/share/agentos-evals/run-<issue>/` and touches a `DONE` marker (see the #1501 `run.sh`). Wait on the marker with one background wait, not tight polling.
- Loop: `revise loop --target ... --scenarios <dev ids> --rounds 3 --epochs 3 --max-worker-runs <cap> --proposer subscription-cli:codex ... --out <folder> -- <sweep args>`. Then once: `revise final --loop <folder>/loop.json --scenarios <held-out ids> --epochs 3 --bar <registered bar> --max-worker-runs <cap>`. Pass `--bar` to `loop` too: only a bar fixed there can give `final_claim`, and `final` refuses a lower one. Pass `--bar` explicitly (the default is still 0.20); it only sets `bar_met`, and the verdict is separate. State the worker-run cap in the record; a run over cap is not started.
- A judge-failed cell (`judge_error`, `budget_refused`) or a malformed proposer reply must not decide the verdict. The loop asks a malformed proposer once more and re-runs ungraded cells once (#1578). `revise final` does not: re-run those cells once and merge them with `agentos_eval/merge_cells.py`. That does not update `final.json`: run `revise compare --splits heldout` on the merged arms with the loop's measure and tolerances, take the verdict from that file, and check the registered bar against its gains. A cell still ungraded makes the verdict `insufficient_evidence`.
- Never edit the working tree's product text during the run. Do not touch the owner's main checkout or `~/.local/share/agentos`.

## 6. Verdict

Read the verdict as pre-registered.

- **Claim**: check `comparability`, `heldout` and `final_claim` too ([evaluation integrity](../../../evals/README.md#evaluation-integrity-2091)). Arms on different or unrecorded versions, and held-out cases already looked at, are not a promotion.
- **Not preferred** (`rejected`, `insufficient_evidence`, a route comparison's `promising` or `insufficient`, or no promoted text): commit the record (verdict, costs, reasons) and stop. No product change.
- **Preferred**: open a product-text PR (own issue and branch) carrying the record, a change table (`file | sentence | change | origin`) and the contradiction pass the PR template asks for (worker, planner, judgment, relevant skill, contract). A verdict is evidence, not authority: merge under the current [decision rights](../../../GOVERNANCE.md#decision-rights) and [*Escalated review*](../../../docs/development-constitution.en.md#escalated-review). Text that changes authority, approval, payment or secret semantics is escalated. Otherwise, after required CI, auto-merge (`gh pr merge --auto --squash`) may be used.
- **After merge**: merging installs nothing. The local restart tool `~/.local/bin/still-restart`, where it exists, fast-forwards the owner's main checkout to all of `origin/main` and restarts the live Still, so it applies every merged change, not only this one. Run it only with the owner's permission for that step (this request, the active goal, or a standing instruction). Without it, hand over with the next actor and action. After a permitted restart, check that the running revision holds the text, then check the next live Works that used it for the original pattern. No eligible Work is "not observed", not success.
- **Evidence for each stage**: [`application.evaluate`](../../../evals/README.md#application-evidence-agentos_evalapplicationpy-2093) says what is established and names one next step; put its table in the issue or pull request and store it with `record_application`. Look at the actual state before repeating a pull request or an installation (`once`). On a recurrence or a failed guard, stop and check `rollback` first.

## 7. Cost and handoff

Expect hours: #1399 ran 289 worker runs in about 11 hours; #1501 about 200 plus replacements. Plan the session around the background run and work other lanes meanwhile. A session's goal check that finds a text-cause finding may hand it here with the finding's pattern and counts only.
