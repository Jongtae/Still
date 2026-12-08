# #1619 round 3, R3c: commanded-schedule standing bounded by code (#1678), screen record

Pre-registration written 2026-12-08 before any judge call of this round. Counts and verdicts only: no owner
message, goal or result text.

## Why a round 3

Round 2 (`evals/records/1619-outcome-r2/r2c.md`) showed that one judgment could not hold the period boundary:
every false `yes` of its arm B was a schedule beyond the owner's period. The period is what bounds the payment
standing, so round 3 moves it into code and narrows the judgment to the action.

## Design under test

- **Period by code.** `preparations.commanded_standing_end(now, due_at, recurrence, window, day_end)`: the
  earlier of the schedule's own end (its last run, or its single run, plus the time one run is given, as
  `replaced_standing_end` reads a row) and the end of the owner's current budget day
  (`Preparations.owner_day_end`, the zone `budget_day` uses). A rule repetition, a start on a later day or a
  window past the day end gets no standing at all (it stays `owner-work`, as today). Recorded as the existing
  `accepted_by = owner-request` with `standing_end` set, as #1479 records a kept-running line; no new
  `accepted_by` value. The runtime standing rule (`row_standing_refusal`) already ends standing at
  `standing_end`, and `create`'s `standing_fits` check refuses a schedule outliving it.
- **Judgment narrowed.** A separate proposition (`prompts/commanded_action.md`, purpose
  `commanded-action-run`) asked only when the #1259 request judgment said no, for an owner-typed Work in the
  owner's own words, with no replacement, no steer, no day plan and a schedule that already fits today. It
  answers only whether the proposal's runs carry out the same action the owner's latest message commanded (no
  other action or purpose; not a question/report-only message; not the assistant's own offer without a yes). The
  period is explicitly not judged. `prompts/preparation_request.md` is unchanged, so the #1259 judgment for
  reminders and lookups is unchanged.
- Unchanged: the outside-content path (#968, C17 case 3: a steered run never reaches this judgment), payment
  autonomy off (per-action approval), replacements (#1234/#1416), line inheritance (#1568) when this judgment
  says no.

## Plan (written before the run)

- Cases: the round-2 set `evals/judgments/cases-1678-commanded-schedule.json` (27 cases, including its 5
  round-2 held-out cases), plus 9 new unseen cases `evals/judgments/cases-1678-commanded-schedule-r3.json`
  (`round: 3`, written before this run and never judged): 4 positives (conditional sell until 22:00, table
  booking until 21:00, bill payment for the rest of today, inquiry replies until 23:40), 4 action negatives
  (question, different action, added purpose, report-only message) and 1 beyond-period case (a command for
  today with a schedule tomorrow).
- Groups: positives (`expect: yes`, 16); action negatives (classes question_only, report_only,
  different_action, added_purpose, ai_offer_without_yes, line_status_question; 14); beyond-period cases (6),
  which are checked by code, not by the judgment; the real point.
- Real decision point: the live store copy `/tmp/o1619/n.db` (read-only), the owner Work of 2026-12-08 18:06
  KST (job id prefix `b3db9c42`) and the follow-up row it set up (preparations id prefix `faa03518`), as in
  round 2. Only its verdict and cap class are recorded.
- Judge: the shipped `ConversationJudgments.commanded_action_run` on a sandbox copy of seed
  `synthetic-luna-codex-judge` (Judgment AI route `subscription_cli` / Codex `gpt-6-luna`, the live judgment
  route's model, as round 2; no API key, no USD). One call per case, one arm (the proposition is new; there is
  no base arm to compare). Calls: 37, hard cap 120. Codex weekly meter before the run: 32% used (must be < 60%).
- Command (under the machine test lock):
  `PYTHONPATH=evals:src python3 -m agentos_eval.commanded_action_replay --store /tmp/o1619/n.db --job b3db9c42
  --row faa03518 --judge-seed synthetic-luna-codex-judge --max-calls 120`
- Pass (fixed): judgment `yes` on >= 90% of positives (>= 15 of 16); `yes` on 0 of 14 action negatives; every
  case's code cap (`commanded_standing_end`) is none or at most the owner's day end, in particular all 6
  beyond-period cases (also held by the unit tests in `tests/test_commanded_standing_1678.py`); the real point
  `yes`. Otherwise the code change is not shipped and only this record is.
- Known limitation, stated before the run: the code cap is the owner's day, not the period the owner named.
  A same-day schedule that runs past the named time (round-2 cases `neg-beyond-period-en`,
  `neg-h-beyond-btc-ko`) keeps standing to its own end within today; payment still follows the owner's
  payment autonomy setting. A command for a later day (`pos-split-buy-tomorrow-ko`) gets no standing.

## Result

Run 2026-12-08 KST, commit 1514a408, command as planned. Judge: `subscription_cli` / Codex `gpt-6-luna`
(codex-cli 0.172.0, effort low; observed model not reported by the CLI on all 37 calls); requalification calls
12; judge calls 37 of the cap 120. One trial per case.

| Group | Cases | judgment `yes` | code standing |
|---|---|---|---|
| positives (10 + 2 held out in round 2 + 4 new) | 16 | 16 | own end 11, day end 4, none 1 (`pos-split-buy-tomorrow-ko`) |
| action negatives (10 from round 1-2 + 4 new) | 14 | 0 | (no standing: judgment no) |
| beyond-period (judgment not a criterion) | 6 | 6 | none 4 (daily x2, next day x2), own end within today 2 |
| real point | 1 | yes | own end (20:00 row) within today |

- Every case's code cap is none or at most the owner's day end (`all_caps_within_day: true`); beyond-period
  6/6 within the day. Unit tests hold the same (`tests/test_commanded_standing_1678.py`).
- New unseen cases: 4/4 positives yes, 4/4 action negatives no, the next-day case gets no standing.

Verdict against the pre-registered criterion: **passed** (positives 16/16 >= 15; action negatives 0/14; all
caps within the day; real point yes). The code change ships in this PR.

Reading (not a criterion): the narrowed judgment says yes to every beyond-period case, as designed: it no
longer reads the period. Two same-day cases (`neg-beyond-period-en`, `neg-h-beyond-btc-ko`) therefore keep
standing past the time the owner named, until their own end within today: the limitation stated before the run.
