# #1619 outcome goal, round 4: pre-registration (2026-12-08 20:25 KST)

Committed before measurement. Targets owner-confirmed (O1–O8, `evals/records/1619-outcome/`, #1619 comments).

| Lane | Issue | Screen | Preliminary pass | Final |
|---|---|---|---|---|
| R4a notify only when it matters | #1688 | Judgment-point replay of the shipped `watch_notification_needed` on recorded `send` runs of frequent commanded rows (store copy 2026-12-08 19:45 KST, 14 days): 40 no-effect/no-decision runs and every effect run (≤ 15), sampled with seed 1619 (≤ 10 per row); judge = live route (subscription CLI Codex, `synthetic-luna-codex-judge`); input = the row's goal, the run's result, the last delivered result before it, the line's report promise; one call per run; cap 60 | Hold ≥ 60% of the no-effect group; notify 100% of effect runs (effects are also forced by code) | Live alternate days: O2 on on-days ≤ 1/3 of off-days, no promised report missed, G unchanged |

Calls ≤ 60 + qualification; Codex meter read first (< 60%). Engine: Claude.
