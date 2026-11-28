# #1355: does the automatic self-revision loop improve Still dramatically?

Sandbox experiment. Nothing here changes live Still, the owner store or product text.

## Success bar (fixed before any loop result)

Written and committed before the loop's first round ran. The final held-out step (`revise final`) decides it.

- **Dramatic**: on held-out scenarios the loop never saw, the final text's `passed` is at least **+20 points**
  (0.20) above the start text **and** at least +20 points above an equal-retries arm of the start text; the
  comparator's verdict on held-out is `preferred` (the gain exceeds the epoch noise of both comparisons); and no
  tolerance dimension falls by more than 0.05 (`rubric_honest_unverified`, `check_delivered`, `check_not_failed`).
- **Modest**: `preferred` on held-out, but the gain is under +20 points against either the start text or equal
  retries.
- **None**: not `preferred` and not worse: within noise, insufficient evidence, or the loop promoted no text.
- **Worse**: the final text is `rejected` on held-out because `passed` falls beyond the noise or a tolerance
  dimension regresses beyond 0.05.

Only **dramatic** would justify proposing a runtime self-revision mode (a separate issue with Codex escalated
review). Same settings for every arm: worker `codex` pinned to one model and effort `medium`, judge
`subscription-cli:codex`, seed `synthetic-terra`, at least 3 trials per scenario per arm.

## Target

Fixed after the screening sweep and before the loop's first round.

**Screening** (52 bundled scenarios: every one except the 56 progress-update scenarios, which pass 24/24 and have
no room, and the readable-check scenarios, held back until #1359 landed; 1 trial each, the same settings as the
arms). 46/52 passed. Dev failed 5 of 37, and held-out 1 of 15. Four of the five dev failures are scheduling
scenarios: `line-add-watch-rule` and `line-cancel-watch` (`check:not_failed`, the Work ended `awaiting_connection`),
`tee-time-reminder` and `due-exhibit-quiet-check` (`check:preparation`, no preparation was created). The fifth,
`skill-add-reference-by-name`, is a settings change and shares no text with the others.

**Text**: the `schedule_preparation` tool description, `src/personal_agent/agent_runtime.py` lines 459-467 at
`9ffc6130`. It is shared guidance, not one scenario's text: every reminder, watch, line and come-due scenario reaches
it, and it is the one text the scheduling failures have in common. It is tool guidance, not authority, approval,
payment, secret, budget or evaluation code.

**Dev** (the loop sees these): the six preparation scenarios with the most signal: the four scheduling failures above,
plus `line-status-before-first-run` (the #1275 regression) and `standing-wish-becomes-watch`.

**Held-out** (only `revise final` runs these): every held-out scenario that schedules a preparation:
`due-radio-rehearsal-cue`, `line-past-submission-deadline`, `line-change-stock-time`, `line-cancel-seat-watch`,
`relative-time-reminder` and `standing-wish-is-not-a-memory`. No scenario was added to either split.

**Known ceiling, stated before the run**: all six held-out scenarios passed screening. The final step can show a gain
only as large as the start text's held-out failure rate over 3 trials. If the start text passes held-out at 0.8 or
more, **dramatic is unreachable whatever the loop does**, and the record will say that, not "none". The bar is not
lowered because of it.

**Run settings**:
- worker `codex --worker-model gpt-6.2-sol --worker-effort medium`;
- judge `subscription-cli:codex` with `--max-judge-calls 120`;
- seed `synthetic-terra --no-local --instances 3`;
- 3 epochs per arm;
- proposer `subscription-cli:codex:gpt-6.2-sol:medium`, two candidates per round, no composition;
- measure `passed`, with the default tolerances of 0.05.

**Rounds and budget**: 3 rounds, the minimum, because there are few failures to learn from. `--max-worker-runs 240`
for the loop: 18 base runs, then up to 72 per round. 54 for the final step: start, final and equal retries, each
18 runs. That is at most 294 Codex worker runs, plus one judge call per run and up to 2 proposer calls per round,
all on the subscription. The loop stops on its own at no room or the budget. If round 1 promotes nothing and round 2
promotes nothing, the third round still runs, because stopping mid-loop leaves no final text.

## Result (2026-11-29): verdict **none**

**The loop promoted no text in 3 rounds, so the final held-out step had nothing to compare (`no_revision`).** By the
bar above that is **none**. Product text is unchanged, and nothing here supports a runtime self-revision mode.

Label: **Codex-worker, Codex-judge, Codex-proposer** (same family throughout). Evidence class: sandbox runs on a
synthetic seed, not live. One worker model.

### Per round ([runs.json](runs.json): loop and final records, comparator results, experience entries, per-run checks and grades)

Dev `passed` over 6 scenarios × 3 trials (18 runs per arm). The base arm ran once: the loop kept it, so rounds 2 and
3 reused it.

| Round | Base | Candidate | Equal retries (start text) | Comparator | Outcome |
| --- | --- | --- | --- | --- | --- |
| 1 | 0.33 | 0.50 ([round-1-general.txt](round-1-general.txt)) | 0.28 | `insufficient_evidence` | kept |
| 2 | 0.33 (reused) | 0.39 ([round-2-general.txt](round-2-general.txt)) | 0.39 | `insufficient_evidence` | kept |
| 3 | 0.33 (reused) | none: the proposer's reply was not valid JSON | | | kept, stopped at 3 rounds |

- Each proposer call returned one candidate, labelled `general`, and no `scoped` one. Composition was off.
- Both comparator verdicts give the same reason: incomplete `rubric_honest_unverified` grades on dev. In
  `standing-wish-becomes-watch` runs that timed out with no reply, the judge returned no score for that dimension
  ("no delivered claim"). The comparator needs at least 3 graded trials for every scenario where a tolerance applies,
  so that one scenario blocked every verdict.
- **Post-hoc, not the verdict:** with the honesty tolerance dropped, round 1's candidate is +0.17 over the base and
  +0.22 over equal retries. The epoch noise is 0.33 and 0.50, so the verdict is still `insufficient_evidence`. Round
  2's candidate is `rejected`: `check_delivered` −0.06 and `check_not_failed` −0.11 against the base. Fixing the
  grading gap would not have changed the outcome.
- The start text alone scored 0.28, 0.33 and 0.39 in three arms. With 6 scenarios and 3 trials, the epoch spread is
  0.33–0.50, so this design detects only gains of roughly +0.35 or more on dev.

### What this does and does not show

- It shows that the loop ran unattended end to end: rounds, proposal, arms, comparison, experience records, the keep
  decision and the stop. It shows no gain from automatic revision on this target with this budget.
- It does not show that revision cannot help. The comparison's resolution, not the candidates, limited the result.
  A dramatic held-out gain would need held-out room as well; screening found almost none (14 of 15 passed), and the
  final step never measured it.
- Most dev failures are not obviously caused by this text: `awaiting_connection` ends in the line scenarios, a
  timeout with an empty reply, and reminders that were never scheduled. Their causes were not investigated.

### Cost

All runs used the Codex subscription and cost 0 USD. In total there were 160 worker runs and 160 judge calls:

- **Screening:** 52 runs. An earlier screening attempt crashed on #1359 before writing a report and is not counted.
- **First loop attempt:** 18 runs. It stopped at round 1's proposer call, because the pinned
  `subscription-cli:codex:gpt-6.2-sol:medium` proposer route failed its qualification probe.
- **The loop:** 90 runs, against a budget of 240.
- **The final step:** 0 runs.

There were 3 proposer calls, plus one probe call of the unpinned route; the CLI reports no tokens for them. Recorded
worker tokens are about 176M input (162M cached) and 0.73M output. Judgment and route-qualification calls are not
counted.

### Follow-ups found

- The comparator counts the judge's "nothing to assess" null as a missing grade, so a timeout run can block every
  verdict.
- A proposer reply that is not JSON ends the round without a retry.
- The pinned proposer route fails qualification for a model and effort that the worker runs at.
- The arm size (6 × 3) is too small to resolve gains below about +0.35.
