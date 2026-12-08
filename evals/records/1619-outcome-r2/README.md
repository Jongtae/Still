# #1619 outcome goal, round 2: pre-registration (2026-12-08 17:40 KST)

Committed before any measurement. Targets fixed by the owner (`evals/records/1619-outcome/`). Round 1 result:
`evals/records/1619-outcome-r1/` (R1c1-c3 adopted and live since 17:20; R1a not adopted on a haiku judge).

Profile (store copy 2026-12-08 17:20 KST): weekday group-days of commanded groups, 14 days: 20 → placed effect 6,
decision only 2, reported only 12. The dominant line: 12-03 109 runs, no effect, no decision; 12-07 / 12-08 43 / 83
runs, decisions 39 / 40, no effect. A line run is told the line's effects only while one is open, and the judgment
sees none.

| Lane | Issue | Screen | Preliminary pass | Final |
|---|---|---|---|---|
| R2a line task in the judgment, live judge | #1667 (switch from #1668) | Judgment-point replay (`commitment_judge_replay`), same population and reconstruction as R1a, sample 60 silent (≤ 15 per row, seed 1619) + all effect runs; judge = the live judgment route (subscription CLI, Codex, the live model); arms A (as reconstructed) and B (+ line task) | B ≥ 40% `not_reached` on silent and ≥ 25 pp over A; effect runs: B adds ≤ 1 `not_reached` over A | Live `alternate`: O5 = 0 on on-days, O1 up, G unchanged |
| R2b line outcome fact | #1676 | Same replay, arm C = B + the line's effects sent that day before the run and the time of its last sent effect (from the ledger at the run's time) | C ≥ 50% `not_reached` on silent and ≥ 10 pp over B; effect runs: C adds ≤ 1 over A | Live: O1 effect days and O5 on on-days vs off-days |

Calls: (60 + effect runs ≤ 15) × 3 arms ≤ 225, hard cap 225, one call per run per arm; Codex weekly meter read
before the run (32% used at 17:20, reset in 150 h), the run stops if it passes 60%. Engine: Claude writes and runs
everything. A lane that passes its preliminary screen is implemented at once behind the `STILL_LINE_TASK_JUDGMENT`
switch (C extends what `on`/`alternate` add; the worker-input part of R2b ships unswitched only if C passes).
