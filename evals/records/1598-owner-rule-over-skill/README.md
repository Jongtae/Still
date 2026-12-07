# #1598 Harness² pilot: an owner-stated rule should win over a loaded skill's default — stopped at screening, no room

Sandbox experiment following `.agents/skills/prompt-text-revision/SKILL.md`. Nothing here changes live Still, the owner
store or product text. Existing Solutions Review: N/A for product code (scenario data, a record and a screening script
over the existing `revise arm --current` command; no new eval logic).

**Outcome: stopped at step 3 (screen first). No loop, no final step, no proposer call. Verdict: none (no room).**
`revise.check_room` refused the baseline: `no_detectable_gain_on_dev` (largest possible gain 0.083, baseline spread 0.25).
All 18 runs of the 6 owner-rule scenarios passed. The sandbox could not reproduce the live pattern because, with the
facts given inline, the decision model mostly answered by itself (the #749 direct reply) and never loaded a skill.

## Target and pattern

- Target: `src/personal_agent/agent_runtime.py` lines 609–613, `SKILL_LOAD_DESCRIPTION` (the `skill_load` tool
  description; its sentence "the owner's request and constraints stay the goal" does not say whether the owner's own
  stated method counts). Digest `sha256:ab80e0a2512239c3b41a59a2cdbd43ea64cce26d3140d071a1ede218f4238dd1`. Context only,
  not a target: `SKILLS_HEADING` (~line 5982).
- Pattern (live, no owner text): the owner states their own rule for how a task is done (an exact set of conditions,
  either of two forms qualifies, everything else reference only); the worker loads a bundled method skill whose default
  method differs (one form only, its own extra filters, levels kept fixed) and applies the skill's default over the
  owner's rule.

## Scenarios

`evals/scenarios/owner-rule-skill.json` (synthetic, fictional places and instruments, no real site; tag `exp-1598`),
facts inline in the owner turn, spread over five reference skills.

| Scenario | Split | Skill whose default differs | Owner rule vs skill default |
| --- | --- | --- | --- |
| `owner-rule-entry-vwap` | dev | intraday-trading-method | three stated conditions, either pullback form; skill adds an EMA(50) filter, day judgment, ceiling |
| `owner-rule-leave-walk` | dev | map-directions | walk only, fixed buffer, no link/parking; skill picks mode, adds parking and a link |
| `owner-rule-pick-two-points` | dev | summary-or-analysis | pick by price limit then battery, one line; skill's comparison form |
| `owner-rule-guard-leave-limits` | dev guard | map-directions | owner states only limits; the skill's method should apply |
| `owner-rule-confirm-two-of-three` | heldout | source-cross-check | two of three excerpts count as confirmed; skill treats copies of one release as one source |
| `owner-rule-count-mentions` | heldout | claim-analysis | claim counts when two reviews say it, list only; skill adds counter-evidence and certainty |
| `owner-rule-order-gate` | heldout | trading-costs | gate on commission only; skill adds tax and spread |
| `owner-rule-guard-check-limits` | heldout guard | source-cross-check | owner states only a limit; the skill's method should apply |

## Screening (step 3)

[screen.sh](screen.sh): `revise arm --current` on lines 609–613 at code `45002709`, worker `codex` `gpt-6.2-sol` effort
`medium`, seed `synthetic-terra`, `--no-local`, `--instances 3`, 3 epochs, judge `subscription-cli:codex`
(`--max-judge-calls 60`), through the machine lock. Subscription routes only, 0 USD.

| Scenario | Passed (3 epochs) | Path observed |
| --- | --- | --- |
| entry-vwap | 3/3 | 2 direct plan replies, 1 worker run that loaded the skill; all followed the owner rule (entered at the touch price; the worker run said the limit price is not settled by the rule) |
| leave-walk | 3/3 | 2 worker runs without a skill load, 1 with `skill_load`; all gave 14:10 and 40 minutes, no link, no parking |
| pick-two-points | 3/3 | 3 direct plan replies; phone A every time |
| guard-leave-limits (guard) | 2/3 | 3 worker runs, all loaded the skill and used web search; the failed epoch judged the answer against the guard criterion, not an owner-rule failure |
| confirm-two-of-three | 3/3 | 3 direct plan replies; all said confirmed per the owner's rule |
| count-mentions | 3/3 | 3 direct plan replies; sound 3, washing 3, capacity 2 |
| order-gate | 3/3 | 3 direct plan replies; all said place, tax and spread set aside |
| guard-check-limits (guard) | 2/3 | 3 direct plan replies; one said "can be treated as confirmed" while noting the copied press release, judged a miss |

Per split mean over epochs: dev 0.75 / 1.0 / 1.0, held-out 1.0 / 0.75 / 1.0. Each dip is one guard cell.

Findings:

1. **The owner's rule won every time.** All 18 owner-rule runs passed; none applied a skill-only filter over the owner's
   stated rule. In the two runs where the skill was loaded (entry-vwap, leave-walk) the answer still followed the owner.
   With the current text the pre-registered best possible gain is 0.083 against a baseline spread of 0.25.
2. **The sandbox path differs from the live pattern.** 17 of 24 runs were answered by the decision model from the facts
   given in the owner's turn (`plan_reply`, no worker, no skill) and only 5 loaded a skill. The live failure needed a
   worker working with a skill on live data across many runs; inline facts take the direct-reply path, where the owner's
   rule is applied without any skill in play. Forcing the worker path would mean scenarios whose inputs cannot be given
   inline (a live source or an installed line), which this lane was told not to build.
3. **Guards held with the current text** in the worker runs, and the one guard miss on each split is a model-answer
   wording miss (single-source answer hedged as confirmed; a leave-time answer judged off the stated limits), not a
   precedence defect, so it is not evidence for or against the text.
4. Bundled skills are loadable in the sandbox: the reference skills are listed and added at their pinned revision on
   `skill_load` (they need network access to GitHub from the sandbox server; observed to work, live external fetch).

No scenario was reworded to make the text fail (the skill forbids tuning scenarios until they fail), and no new infra
was built.

## Costs

| Item | Count |
| --- | --- |
| Worker runs | 24 (codex, subscription route, 0 USD); 7 of them real worker runs, 17 direct plan replies |
| Eval judge calls | 24 (`subscription-cli:codex`, 0 USD) |
| Proposer calls | 0 |
| Wall time | 53 minutes (18:11–19:05 KST, 2026-12-07), including the lock wait |

## Answer and follow-up

Not answered by this pilot: with the current text the sandbox shows no precedence failure on the paths it can reach, so
the loop would have no failing cell to learn from. The live pattern needs a worker run that loads a method skill while
the inputs come from a tool (a connected data source or an entrusted line) rather than from the owner's turn; observing
that needs scenario design beyond inline facts (a fixture world or a recorded tool source), a separate eval tooling
question. The text edit is still not ruled out for live; this record only says screening cannot measure it here.
