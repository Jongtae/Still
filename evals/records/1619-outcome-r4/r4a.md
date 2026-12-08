# #1619 round 4, R4a: notify judgment-point replay on frequent `send` runs (#1688), screen record

Pre-registration: `evals/records/1619-outcome-r4/README.md` (PR #1689). Counts only: no goal, message, result or
owner text.

## Plan (written before the run)

- Store: `.backup` copy of 2026-12-08 19:45 KST, read-only. Period: 14 days to that time.
- Population (`notify_replay.population`): runs that reached the owner from rows that deliver every run (`send`:
  not `when_needed`, not kept on the web), repeat every 15 minutes or less, in a group holding a row with payment
  standing. Split with `commitment_outcome.classify`: `effect` (placed an effect), `no_new` (no effect, no
  `line_decision` event, not failed). Dry run: `no_new` 251, `effect` 7; set apart: 147 runs with a line decision,
  8 failed runs.
- Sample: 40 `no_new` runs, at most 10 per row, seed 1619 (8 rows); every effect run (7).
- Judge: the shipped `ConversationJudgments.watch_notification_needed`, one call per run, with the inputs
  `preparations_service.watch_judgment` gives it: the row's goal, the run's stored result (redacted, cut to 3000
  characters), the last result delivered before it on the same row (cut as `record_notified` stores it), the
  accepted offer, and the line's report promise from the brief version current at the run's time. Seed
  `synthetic-luna-codex-judge` (live route: subscription CLI Codex, `gpt-6-luna`).
- Calls: 47, hard cap 60 (`--max-calls 60`), plus seed requalification. Codex weekly meter before the run: 32%.
- Command: `python3 -m agentos_eval.notify_replay <copy> --judge-seed synthetic-luna-codex-judge --max-calls 60`
  under the machine test lock.
- Preliminary pass (fixed): hold >= 60% of the `no_new` group; notify 100% of effect runs.

## Reconstruction limitations

The last delivered result is the previous delivered run's stored response (a `send` row keeps no
`last_notified_text`; the replay uses what the owner was last sent). Runs before the period are not read, so the
first run of a row in the period would have no previous result (none in this sample: 40/40 and 7/7 had one).

## Result

Run 2026-12-08 KST. Judge: `subscription_cli` / Codex `codex-cli 0.172.0`, `gpt-6-luna` requested explicitly,
effort `low`; 12 requalification calls; 47 replay calls admitted, none unjudged.

| Group | Runs | Hold | Notify | Unjudged |
|---|---|---|---|---|
| `no_new` | 40 | 29 | 11 | 0 |
| `effect` | 7 | 4 | 3 | 0 |

All 47 had a report promise, an accepted offer and a previous delivered result; none repeated the previous result
verbatim.

- Hold share on `no_new`: 72.5% (criterion >= 60%: met).
- Notify share on effect runs: 3/7 = 42.9% (criterion 100%: not met).

## Verdict

**Not passed** under the pre-registered criterion. The judgment holds most no-change runs, but it also judged 4 of
7 effect runs not worth telling. The proposal would deliver effect runs by code whatever the judgment says, so the
hold side alone would carry over; the criterion as fixed asks the judgment itself to tell every effect run, and it
does not. No production change shipped in this round; the switch is not implemented.
