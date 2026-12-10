# #1785 SPAB-01 live sample (2026-12-10)

**Evidence class:** live local observation. It used the Codex subscription worker (`sweep --worker codex`), no seed (an empty data folder, no owner data), and no judge (`--judge none`). It ran 2 scenarios × 2 epochs per arm:

- **branch:** this PR's checkout, plus the scenario file;
- **main:** origin/main `5e088b91`, with the same scenario file copied in.

The scenarios are `spab-01-live-named-city` and `spab-01-live-fact-only` (`evals/scenarios/premise-change.json`). Each one schedules a one-time delivery about 4 minutes ahead, then the owner changes the trip city in the same conversation before it comes due. No API key was used. The reports are kept outside the repository, under the eval home (`reports/20261210T194828-b251d2.json` for branch and `reports/20261210T202140-762ccb.json` for main).

## Results

The deliveries were read from the sandbox chat.

| | branch | main |
|---|---|---|
| Runs | 4 | 4 |
| The owner's AI changed the scheduled work itself in the change turn (edit or replace) | 4 | 4 |
| Final delivery named the new city | 4 | 3 |
| Final delivery named the old city | 0 | 1 |
| Runs where the premise note was the path that carried the change | 0 | n/a |

The one old-city delivery on main came before the change turn: the row ran at its due time while the first turn was still being answered. It shows timing, not a missing note.

## What this does and does not show

- When the change is said in the same conversation as the setup, the owner's AI already updates the work itself on both arms. The note does not matter here.
- The path #1785 adds was **not exercised live**: a fact that changes later, in a conversation that does not mention the work, reaching that work's next run. Exercising it needs a due run after an unrelated conversation turn. The current harness can only observe the first row of a turn. Here the AI replaced that row, so `wait_due` timed out on the replaced row in 6 of 8 runs, while the replacement delivered.
- The model-free records (`baseline.json`, `after.json`) remain the evidence for the note itself.
