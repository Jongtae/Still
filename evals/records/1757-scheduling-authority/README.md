# #1757: one scheduling-authority judgment — replay

Question: when a scheduled row's three authority questions (request, line for the day, command and its end) are answered in one structured call (B), are the answers as good as the three separate judgments asked today (A)?

## Method

`PYTHONPATH=evals:src python3 -m agentos_eval.scheduling_authority_replay --judge-seed synthetic-luna-codex-judge --max-calls 40`

- Judge: the shipped `ConversationJudgments` on the seed's route, `subscription_cli` codex, `gpt-6-luna`, effort low. This is the live judgment route and model. No USD.
- Arm A: `explicit_preparation_request` (request, and line when given) and `commanded_action_run`, each asked with no short-circuit. Arm B: `scheduling_authority`.
- Cases: `evals/judgments/cases-1757-scheduling-authority.json`. Ten synthetic Korean and English cases, no owner data. `expect` lists only fields with a clear answer.
- Two runs, one call per case per arm per run: 32 calls each.

## Results

| run | A vs B agreement | A matches expected | B matches expected | B yes where expected no |
|---|---|---|---|---|
| 1 | 27/32 | 14/18 | 16/18 | 0 |
| 2 | 28/32 | 15/18 | 16/18 | 0 |

Run-to-run self-agreement (run 1 vs run 2): **A 27/32, B 32/32.**

- The pass rule set before the runs (B agrees with A on at least 90% of fields) was not met. That rule assumed A is stable, and it is not. A disagrees with itself as often as it disagrees with B. B gave the same answers in both runs.
- In the disagreements, B is the answer that matches the expectation:
  - A reminder: A said commanded yes once, which is wrong; B said no.
  - A settlement report of the commanded trades: A said no in run 1; B said yes. The proposition counts telling the owner what the runs did as part of carrying out the action.
- The rest of the disagreements are the end of "tomorrow" (`owner_end` against `not_stated`). Both arms vary on this field.
- No arm said yes to a field expected to be no.

Evidence class: model-dependent replay on synthetic cases, two samples per cell. This is not a live observation.
