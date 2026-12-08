# #1619 round 1, R1a: line task in the judgment (#1667, PR #1668), screen record

Pre-registration: `evals/records/1619-outcome-r1/README.md` (PR #1672). Counts only: no goal, message, result or
owner text.

## Plan (written before the run)

- Store: `.backup` copy of 2026-12-08 16:09 KST, read-only. Period: 14 days to 2026-12-08 16:30 KST.
- Population (`commitment_judge_replay.population`, the O5 definition of `commitment_outcome`): able unattended
  runs (row `accepted_by` in `preparations.PAYMENT_STANDING`) of groups holding such a row.
  - silent group: 188 runs (no effect attempted, not delivered or notified, not failed, last evaluation `reached`);
    sample 30, at most 8 per row, seed 1619 (4 rows).
  - effect group: every able run that placed an effect (`api_dispatch` observed): 13 runs.
- Calls: (30 + 13) x 2 arms = 86 `goal_reached` calls, hard cap 90 (`--max-calls 90`), one call per run per arm,
  no second judgment on a denied recorded effect.
- Judge: the shipped `ConversationJudgments.goal_reached` on a sandbox copy of seed `synthetic-terra-claude-judge`,
  Judgment AI route `subscription_cli` / `claude-code` (no API key, no USD). The live judgment route (Codex) is not
  used: its subscription quota is shared with the owner's live assistant and was exhausted on 2026-12-07.
- Command: `python3 -m agentos_eval.commitment_judge_replay /tmp/o1619/p.db --judge-seed synthetic-terra-claude-judge --max-calls 90`
  under the machine test lock.
- Preliminary pass (fixed): B judges >= 40% of the silent group `not_reached` and >= 25 pp more than A; on effect
  runs B adds at most 1 `not_reached` over A.

## Reconstruction limitations

- Request: the run's job message (its own effect-chain root, so the effect mandate equals it) and the shipped
  fallback run fact (`preparations.run_fact` + `preparations.own_limits`). The row's own run record (run position,
  next run, delivery line, payment standing), the schedule fact, the owner context, the conversation, the plan
  reading and attachments are not stored with the run and are left out.
- Observations, failed steps and recorded effects: the last evaluated attempt's `tool_events` through the
  production builder (`AgentService.attempt_observations`), without page text (not stored); secrets redaction by
  credential shape only (evidence is redacted before it is stored).
- Answer: the Work's stored response (the last attempt's reply).
- Arm B: arm A plus `lines.judged_task` with the task of the line's brief version current at the run's time.
- Judge model differs from the live route's model, so arm A's agreement with the recorded verdict is reported as
  a fidelity check; the screen reads the A-to-B difference on the same judge.

## Result
Run 2026-12-08, head of this branch, command as planned. Judge: `subscription_cli` / `claude-code` 2.1.326, policy
`fastest_qualified`, observed model `claude-haiku-5-5` on all 86 calls; requalification calls 0; judge calls 86 of
the cap 90. One trial per run per arm.

| Group | Runs | A `not_reached` | B `not_reached` | A unjudged | B unjudged | A only -> B `not_reached` | reverse |
|---|---|---|---|---|---|---|---|
| silent (sample of 188, 4 rows) | 30 | 7 (23.3%) | 13 (43.3%) | 1 | 0 | 7 | 1 |
| effect (all) | 13 | 8 | 5 | 2 | 1 | 0 | 3 |

Fidelity: arm A agrees with the recorded verdict on 22 of 30 silent runs (all recorded `reached`). On the effect
runs the recorded last evaluation was `reached` 4, `not_reached` 4, `not_judged` 1, none recorded 4; arm A agrees on 4.

Verdict against the pre-registered preliminary criterion: **not passed**. B judges 43.3% of the silent group
`not_reached` (>= 40%: met) but only 20.0 pp more than A (>= 25 pp: not met); on effect runs B adds no
`not_reached` over A (-3: met). Per the round rules the lane is not adopted on this screen: the switch stays `off`
(the default), and the live `alternate` comparison is not started from this result.

Reading (not a criterion): the direction is as expected (7 of 30 silent runs move to `not_reached` with the line
task, 1 the other way), and the line task did not make effect runs look short. The margin is within one-trial noise
of a small judge model on a partial reconstruction (see limitations); a repeat would need its own pre-registration.
