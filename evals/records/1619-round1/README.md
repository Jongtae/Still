# #1619 round 1: standing-work control candidates, counterfactual replay (pre-registered)

Written and committed before any replay result. Targets are fixed on #1619 (owner confirmed 2026-12-07) and
measured by `evals/agentos_eval/commitment_metrics.py`. Records are counts only; no owner text.

## Data and split
One `.backup` copy of the owner store. Window: 14 days to 2026-12-08 00:00 KST.
- **Dev** (parameters may be tuned here): 2026-11-24 → 2026-12-01.
- **Held-out** (decides adoption; parameters frozen before it is read): 2026-12-01 → 2026-12-08.

## Candidates (round 1)
Kept owner decisions: maximum autonomy, a proactive assistant, a line's own scheduling. No candidate removes
the AI's ability to set up work.

- **C1 — quiet back-off (Kinny & Georgeff: reconsideration rate matched to change).** A recurring or window
  row whose last *k* runs reached the owner with nothing and placed no effect skips slots, doubling its
  interval up to a ceiling; the first run that notifies or acts resets it. A slot carrying a stated report
  promise is never skipped. Parameters *k* and ceiling tuned on dev.
- **C2 — unacknowledged self-set work pauses (ChatGPT scheduled tasks pause on inactivity; prospective
  memory: monitoring kept only while it is still wanted).** A row the owner did not accept by an owner act
  (`preparations.SELF_SET`) keeps running while the owner engages with its results (a reply, reaction,
  button or any owner message in the same chat within a window after a delivered result); after *n*
  delivered results with no engagement it pauses and the owner is told once with a resume button. Rows the
  owner accepted never pause this way. *n* and the window tuned on dev.
- **C3 — change of method is a new version, not a new row (workflow versioning; per-task edit in
  scheduled-task products).** A replacement of a recurring row from a new owner instruction with the same
  schedule becomes a version of the same commitment, so it does not end as `cancelled`. Owner stops stay
  cancellations.
- **C4 — call-unit cap per commitment per day (budgets in the unit that costs).** Each commitment's
  unattended engine calls per owner-local day are capped; a capped slot is skipped and counted. Cap tuned
  on dev as a high percentile of owner-accepted rows' daily calls.

Combinations of adopted candidates are replayed together before implementation.

## Replay rules
Each candidate is a policy over the recorded runs: a run is kept, skipped or moved. A skipped run's calls
and tokens are removed. A skipped run that recorded a delivery or effect is a **guard event**: it counts as
delayed if the policy's next kept run of the same commitment is within one original cadence, else as lost.
Owner engagement (C2) is read from owner-typed messages and button events in the same chat after a
delivered result.

## Adoption rule (fixed now)
A candidate is **adopted** only when, on held-out:
1. at least one of M1–M4 improves by ≥ 20 % relative to the held-out baseline, and none gets worse by more
   than 5 % relative;
2. **G holds:** no effect run is lost; lost deliveries of owner-accepted rows ≤ 2 % of their delivered runs;
   delayed deliveries ≤ 10 %; no stated report promise skipped;
3. it removes no kept owner decision (owner-accepted rows still run; the AI can still set up work).
Otherwise it is **rejected** or **insufficient** (held-out has fewer than 20 affected runs). The rule is not
changed after results. M5 is structural (a call-unit cap and the #1618 fix) and is checked after
implementation, not by replay.

## Budget
Replay is local computation on the copy: no model calls, 0 USD.
