# #1758: one batched scheduling-authority judgment per Work — replay

Question: when every row one Work set up is judged in one structured call over the shared owner command (B), are the answers as good as the per-row call #1757 ships (A)?

## Method

`PYTHONPATH=evals:src python3 -m agentos_eval.scheduling_authority_replay --rows --judge-seed synthetic-luna-codex-judge --max-calls 40`, run through the parallel-lanes test lock.

- Judge: the shipped `ConversationJudgments` on the seed's route: `subscription_cli` codex, `gpt-6-luna`, effort low, codex-cli 0.172.0. This is the live judgment route and model. No USD.
- Arm A: `scheduling_authority` (#1757), one call per row. Arm B: `scheduling_authority_rows` (#1758), one call per Work.
- Cases: `evals/judgments/cases-1758-scheduling-authority-rows.json`. Five synthetic Works in Korean and English, 13 rows, no owner data. Each Work mixes rows the owner asked for with rows the owner's AI added on its own, so a batch that leaks one row's answer into another would show. `expect` lists only fields with a clear answer.
- Two runs of 18 calls each (13 A, 5 B).
- Pass rule, set before the runs:
  - an unanswered field is never agreement;
  - B says yes to no field expected no;
  - B matches expectations at least as often as A.
  - Agreement with A is reported but not required, since #1757's record showed A disagrees with itself.

## Results

| run | A vs B agreement | A matches expected | B matches expected | A yes where expected no | B yes where expected no | B unanswered | pass |
|---|---|---|---|---|---|---|---|
| 1 | 34/41 | 19/23 | 21/23 | 3 | 0 | 0 | yes |
| 2 | 37/41 | 20/23 | 21/23 | 2 | 0 | 0 | yes |

Run-to-run self-agreement (run 1 vs run 2): **A 36/41, B 41/41.**

- B is stable and never said yes where no was expected.
- A, the per-row call that ships today, said yes in both runs for rows the owner's message did not ask for:
  - a daily schedule unrelated to the trading plan (`commanded`);
  - a second line the owner did not name (`line_today`, and `commanded` in run 1).
  - Judged alone, a row loses the contrast with its siblings. Judged together, the rows the owner asked for and the rows the AI added are read side by side.
- B's two misses, the same in both runs, are no where yes was expected:
  - the pre-market comparison step of a commanded trading plan (`commanded`);
  - the request field of the standing stop-loss watch (`requested`; A missed this one too).
  - Both fail closed (no root). For the stop-loss watch, B still answered `commanded: yes, until_stopped`, so the row gets its command root.

Evidence class: model-dependent replay on synthetic cases, two samples per cell. This is not a live observation.
