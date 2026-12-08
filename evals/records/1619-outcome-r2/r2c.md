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

## Result

(filled after the run)
