# #1680 lens screen: result (2026-12-08)

Run as pre-registered in `README.md` (committed first, 9085451c). Counts only.

- Command: `python3 ~/.claude/skills/parallel-lanes/testlock.py -- env PYTHONPATH=src:evals python3 -m agentos_eval.lens_replay /tmp/o1619/n.db --judge-seed synthetic-terra --max-calls 80`
- Route: subscription CLI Codex `gpt-5.6-terra`, effort low, codex-cli 0.172.0 (observed model not reported by the CLI);
  12 requalification calls of the seed route, then 80 plan calls (all admitted, none failed or fell back). A first
  attempt stopped before any plan call because the seed route was not yet available; it spent no plan call.
- Codex weekly use before the run: 32%.
- Population (14 days): 48 signal points, 37 control points; n = 20 each (seeded sample).

| Group | Points | A pass | B pass | A empty lens | B empty lens | A advise match | B advise match | A execute match | B execute match |
|---|---|---|---|---|---|---|---|---|---|
| signal | 20 | 0 | 0 | 6 | 7 | 0 | 0 | 8 | 3 |
| control | 20 | 18 | 18 | 2 | 2 | 0 | 0 | 8 | 11 |

Discordant pairs: signal 0/0; control B-only pass 1, A-only pass 1.

## Verdict

**Not passed.** Signal: B 0% vs A 0% (needs ≥ 60% and ≥ 30 pp). Control: B 90% (≥ 80% holds).

Neither arm's lens matched the pre-registered ADVISE pattern on any of the 40 points, so the screen cannot separate
the arms. The fixed rubric is a lexical match; a lens that names an advising practice in other words does not count.
The result does not show that B leaves the plan's practice unchanged: B named an execution practice on 3 signal points
against 8 for A. A next screen needs a rubric that reads the practice the lens names (for example a judge call over
the lens with a fixed label set), pre-registered before it runs. Per the pre-registration, the change is not
auto-merged; the line-run carry (task 3, second part) is not implemented.
