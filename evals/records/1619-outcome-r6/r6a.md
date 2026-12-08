# #1619 round 6, R6a: frequent `send` runs through the notify judgment, effects forced by code (#1688)

Pre-registration, committed before measurement. Counts only: no goal, message, result or owner text.

## Why a new round

R4a (`evals/records/1619-outcome-r4/r4a.md`) held 29/40 no-change runs (72.5%) but did not pass because the
judgment itself told only 3/7 effect runs. The design (#1688) never asks the judgment about those runs: a run that
placed an effect, is waiting for the owner, falls at a promised report time or is the last run of its window is
delivered by code. Round 6 measures the two parts separately and does not reuse R4a's measured points.

## Screen (fixed before the run)

(a) Deterministic unit tests, no model: with the switch on and a fake judge that always answers "hold", a run that
placed an effect, a run waiting for the owner, a run at a promised report time and the last run of the window are
each delivered; a no-change run outside them is held. Switch off: unchanged delivery. Alternate: parity by KST date.

(b) Judgment-point replay with `evals/agentos_eval/notify_replay.py` on a fresh sample:

- Store: `.backup` copy `/tmp/o1619/w.db` (2026-12-08 20:41 KST), opened `mode=ro&immutable=1`. Period: the same
  14 days to 2026-12-08 19:45 KST as R4a (dry run: `no_new` 251, `effect` 7, set apart 147 decision and 8 failed).
- Sample: 40 `no_new` runs (no effect, no line decision, not failed) of frequent commanded `send` rows, at most 10
  per row, seed 16192, after leaving out the 40 runs R4a drew with seed 1619 (dry run: 12 rows). Effect runs are
  counted, not judged (delivered by code).
- Judge: the shipped `watch_notification_needed` with the inputs `watch_judgment` gives it; seed
  `synthetic-luna-codex-judge` (live route); one call per run; cap 45 (`--max-calls 45`) plus requalification.
  Codex weekly meter read first: 32% (stop at >= 60%).
- Command, under the machine test lock: `python3 -m agentos_eval.notify_replay /tmp/o1619/w.db --immutable
  --seed 16192 --exclude-seed 1619 --no-effect-calls --judge-seed synthetic-luna-codex-judge --max-calls 45`.

Pass: (a) all tests pass and (b) hold >= 60% of the 40 sampled runs. If it passes, the switch
`STILL_FREQUENT_NOTIFY_JUDGMENT` ships default off.

## Result

Run 2026-12-08 KST. Judge: `subscription_cli` / Codex `codex-cli 0.172.0`, `gpt-6-luna` requested explicitly,
effort `low`; 12 requalification calls; 40 replay calls admitted (cap 45), none unjudged. Codex weekly meter
before the run: 32%.

Two earlier attempts under the test lock were stopped without output (one by the session's background time limit
during requalification, one stopped by hand after 41 minutes with no result); the counted run is the third,
same command, outside the lock wrapper while no other eval ran.

(b) Fresh sample: 40 runs from 12 rows, none of R4a's 40 points (excluded 40 of the 251).

| Group | Runs | Hold | Notify | Unjudged |
|---|---|---|---|---|
| `no_new` | 40 | 29 | 11 | 0 |

All 40 had a report promise and an accepted offer; 36 had a previous delivered result; none repeated it verbatim.
The 7 effect runs were counted, not judged (delivered by code).

- Hold share: 72.5% (criterion >= 60%: met).

(a) `tests/test_frequent_notify_judgment_1688.py`: 7 passed (fake judge always "hold": effect, owner-waiting,
promised report and window's last run delivered; no-change run held; off unchanged; alternate parity).

## Verdict

**Passed** (a and b). `STILL_FREQUENT_NOTIFY_JUDGMENT` ships default off; the final criterion (live alternate
days, O2) stays in #1619.
