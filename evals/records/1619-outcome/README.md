# #1619 outcome baseline (owner reframing 2026-12-08)

The owner's problem is that a commanded action does not happen and notifications arrive instead.
`evals/agentos_eval/commitment_outcome.py` measures that outcome over a `.backup` copy of the store;
definitions are in its docstring. Counts only; no goal, message or result text.

Measured on a store copy taken 2026-12-08 14:53 KST (live main `250694f7`, #1657 and #1664 live since
13:57). Population: unattended runs of the groups (line or row tree) that contain a row with payment
standing. Command: `PYTHONPATH=src:evals python -m agentos_eval.commitment_outcome <copy> --days N --end <iso>`.

| Metric | 14 days to 12-08 | 7 days to 12-01 | 7 days to 12-08 | Proposed target |
|---|---|---|---|---|
| Commanded groups / runs | 5 / 847 | 3 / 340 | 4 / 507 | |
| O1 group-days with a placed effect | 6/26 | 4/12 | 2/15 | every active group-day ends with a placed effect or a reported reasoned no-action; placed-effect days at least 3x baseline |
| O1 placed effects (runs) | 15 | 5 | 10 | |
| O2 runs that reached the owner per effect | 34.4 | 67.2 | 18.0 | 3 or fewer |
| O3 runs on rows unable to act | 366 (43.2%) | 254 (74.7%) | 112 (22.1%) | 5% or less |
| O4 Still refusals per run | 0.69 | 1.21 | 0.34 | 0.1 or less |
| O4 runs with a Still refusal | 28.3% | 44.4% | 17.6% | |
| O5 able runs with no attempt | 451 of 481 | 67 of 86 | 384 of 395 | |
| O5 silent inaction judged `reached` | 187 (38.9%) | 0 | 187 (47.3%) | 0 |
| G effect without an authority record | 0 | 0 | 0 | 0 |
| G failed or rejected dispatch | 0 | 0 | 0 | not above baseline |

Top Still refusals over 14 days: `code_run_argument_invalid` 178, `line_decision_invalid` 84,
`code_run:needs_setup` 68, `update_check_state:invalid_arguments` 35, `line_decision_settled` 34,
`check_outside_preparation_tree` 28, `line_invalid_open` 21, `offer_required` 19.

Placed effects by day (all channels): none since 12-04; the store's unattended runs on 12-07 and 12-08
(50 and 82 to 14:53) placed none.

Targets are proposals until the owner confirms them once (handoff 2026-12-08). Effects are counted from
`api_dispatch` observed events; an effect placed by another path would be missed.
