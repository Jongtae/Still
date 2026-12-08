# #1619 outcome goal, round 1: pre-registration (2026-12-08 16:30 KST)

Committed before any candidate is measured. Targets are fixed by the owner (`evals/records/1619-outcome/`).
Profile: store copy 2026-12-08 16:09 KST, counts only (comment on #1619).

| Lane | Issue | Metric | Profile evidence | Screen (cheap, first) | Preliminary pass | Final |
|---|---|---|---|---|---|---|
| R1a line task in the judgment | #1667 / PR #1668 | O5, O1 | 187 able runs silent and judged `reached` (14 d), all from 7 owner-requested `when_needed` rows; the judgment never sees the line task | Judgment-point replay: the recorded `goal-reached` input of up to 30 silent-reached runs (at most 8 per row) and every able run that placed an effect (15), each judged once with arm A (as recorded) and arm B (+ line task); ≤ 90 judge calls on the no-USD CLI judge route | B judges ≥ 40% of the silent group `not_reached` and ≥ 25 pp more than A; on effect runs B adds at most 1 `not_reached` over A | Live alternate days (switch `alternate`): O5 = 0 and O1 up on on-days, G unchanged |
| R1c1 secret-set names up front | #1669 | O4 | 25 `code_run:needs_setup`, all a guessed set name | Unit tests; the recorded refused names are all absent from the listed names | Tests pass; the schema/description carries the existing names | Live: `needs_setup` per run ≤ 20% of baseline |
| R1c2 check target from context | #1670 | O4 | 27 `check_outside_preparation_tree` + 26 empty required argument | Deterministic replay of recorded refused calls where arguments are recorded; unit tests | ≥ 50% of the replayable refusals would be accepted, wrong ids still refused | Live: these two codes per run ≤ 30% of baseline |
| R1c3 idempotent settle | #1671 | O4 | 27 `line_decision_settled` + 18 `unsettleable` with outcome | Deterministic replay of the recorded refused calls; unit tests | ≥ 80% of these refusals become accepted no-ops or reasons; no decision state is overwritten | Live: these codes per run ≤ 20% of baseline |

Rules: a lane that passes its preliminary screen is implemented without waiting for the final. Live switch for R1a only
(judgment change): off by default, `alternate` turns it on for even KST dates. R1c lanes remove refusals without changing
authority. Round 1 is adopted per lane; together the R1c lanes cover about 123 of 172 refusals (7 d, 489 runs): O4
0.35 → about 0.10. O3 needs no candidate this round: unable runs fell to about 1 per day since 12-04 (#1568); it is
re-measured live. Engine: Claude writes and runs everything (owner 2026-12-08).
