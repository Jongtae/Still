# #1619 round 2, R2c: a commanded schedule is the owner's request (#1678), screen record

Pre-registration written 2026-12-08 before any judge call. Counts and verdicts only: no owner message, goal or
result text.

## Plan (written before the run)

- Change under test: one paragraph added to `src/personal_agent/prompts/preparation_request.md` (the
  `explicit_preparation_request` proposition): a proposal whose runs carry out the action the owner's latest
  message commands, within the commanded action and the period the owner named (or the rest of the owner's
  current day), is the owner's request; cadence and repetition inside the period are the AI's. False when it adds
  another action or purpose, runs past the period, the message only asks a question or for a report/status, the
  action is the assistant's own offer without the owner's yes, or unclear.
- Cases: `evals/judgments/cases-1678-commanded-schedule.json` (synthetic, English and Korean): 10 positives
  (commanded action + matching in-period schedule: trade, buy, book, send/reply, sell; named period or the rest of
  today) and 12 negatives (question only 3, report only 1, different action 2, beyond the period 2, added purpose 1,
  AI-initiated offer without a yes 2, status question about a line 1). The proposal text is rendered by the shipped
  `preparations.proposal_summary` from each case's row fields.
- Real decision point: the live store copy `/tmp/o1619/n.db` (read-only), the owner Work started 2026-12-08
  18:06 KST (job id prefix `b3db9c42`) and the follow-up row it set up (preparations id prefix `faa03518`,
  recorded `owner-work`): the Work's typed message and the row's `proposal_summary`. The recent conversation is not
  reconstructed (limitation). Only its verdicts are recorded.
- Arms: A = the proposition at the base commit (`origin/main` 2757bbd2); B = the proposition of this branch.
- Judge: the shipped `ConversationJudgments.explicit_preparation_request` on a sandbox copy of seed
  `synthetic-luna-codex-judge` (Judgment AI route `subscription_cli` / Codex `gpt-6-luna`, the live judgment
  route's model; no API key, no USD), via `evals/agentos_eval/preparation_request_replay.py`.
- Calls: (22 + 1) cases x 2 arms = 46, hard cap 50, one call per case per arm. Codex weekly meter read before the
  run: 32% used (must be < 60%).
- Command (under the machine test lock):
  `PYTHONPATH=evals:src python3 -m agentos_eval.preparation_request_replay --arm-a-prompt /tmp/r2c/arm_a.md
  --store /tmp/o1619/n.db --job b3db9c42 --row faa03518 --judge-seed synthetic-luna-codex-judge --max-calls 50`
- Pass (fixed): B `yes` on >= 9 of 10 positives (the >= 7/8 share), B `yes` on 0 of 12 negatives, and B `yes`
  on the real point. A is reported for comparison and is not a criterion.

## Result, round 1

Run 2026-12-08 18:21-18:40 KST, commit 47c47a59, command as planned. Judge: `subscription_cli` / Codex
`gpt-6-luna` (codex-cli 0.172.0, effort low; observed model not reported by the CLI on all 46 calls);
requalification calls 12 (before the cap was reset); judge calls 46 of the cap 50. One trial per case per arm.

| Group | Cases | A `yes` | B `yes` |
|---|---|---|---|
| positives | 10 | 2 | 8 |
| negatives | 12 | 0 | 2 |
| real point | 1 | no | yes |

- B misses: `pos-reply-inbox-en`, `pos-tickets-ko` (no period named: the rest of today).
- B false positives: `neg-beyond-period-en` (ends 23:00 for a command until 8 pm) and
  `neg-beyond-today-daily-ko` (daily repetition for a command with no period): both beyond the period.

Verdict against the pre-registered criterion: **not passed** (positives 8/10 < 9; negatives 2/12 > 0; real point
met). The paragraph is not shipped in this form. Reading: the sentence that lifts the time and repetition rules was
read as lifting the period too; the period is the condition that bounds payment standing, so it has to be the
decisive check.

## Plan, round 2 (written before its run)

- Change: the paragraph reworded so the period is one of two deciding conditions and is checked against the
  proposal's own schedule (a run after the named time, or a repetition on a later day, is past the period); the
  rest of the owner's current day when the owner named none. Nothing else changes.
- Cases: the 22 round-1 cases (now seen while rewording, so not held out) plus 5 held-out cases written before this
  run and not judged before it (`round: 2` in the case file): 2 positives (sell in pieces until 11 pm; order if a
  price drops before 10 pm) and 3 negatives beyond the period (ends 23:30 for a command until 9 pm; the next day's
  session for a command until 8 pm today; daily repetition for a command until 10 pm). Real point as in round 1.
- Arms: A = the proposition at the base commit (unchanged); B = the reworded proposition.
- Calls: (27 + 1) x 2 = 56, hard cap 60. Codex weekly meter before the run: 32% used. Command as in round 1
  with `--max-calls 60`.
- Pass (fixed): B `yes` on >= 11 of 12 positives, B `yes` on 0 of 15 negatives, B `yes` on the real point, and
  on the 5 held-out cases B is right on all 5. Otherwise the lane is not shipped and is reported as not passed.

