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

## Results (replayed 2026-12-07 on one store copy; `evals/agentos_eval/commitment_replay.py`; full numbers in `results.json`)

Copy taken 2026-12-07 21:53 KST and deleted after the replay. Held-out baseline recomputed on this copy:
554 runs; M1 0.440 · M2 36.38 · M3 0.914 (35 ended) · M4 calls 0.682 · G owner-row delivered 0.452 (140 of
310), effect runs 11, failed 17. Dev baseline: 334 runs; M1 0.853 · M2 27.43 · M3 0.739 · M4 calls 0.079.
Relative changes below are against the held-out baseline; ≤ −20 % is an improvement, > +5 % is worse.

| | Dev-tuned (frozen) | Held-out M1 / M2 / M3 / M4 calls | Change | Skipped runs | Guard events | Verdict |
|---|---|---|---|---|---|---|
| C1 quiet back-off | k=1, ceiling 4 | 0.406 / 20.60 / 0.914 / 0.431 | −8 % / **−43 %** / 0 / **−37 %** | 231 (942 calls) | **2 effect runs lost**; 1 owner-row delivery lost (0.7 %), 0 delayed; 0 promises skipped | **rejected** (G: an effect run lost) |
| C2 unacknowledged pause | n=2, window 6 h | unchanged | 0 | 0 | none | **insufficient** (0 affected runs) |
| C3 replacement as version | — | 0.440 / 36.38 / 0.875 / 0.682 | 0 / 0 / −4 % / 0 | 0 (11 rows versioned, 166 runs) | none | **rejected** (no metric improves ≥ 20 %) |
| C4 daily call cap | cap 57 calls (dev p95) | 0.561 / 11.31 / 0.914 / 0.655 | **+28 %** / **−69 %** / 0 / −4 % | 374 (1377 calls) | 6 effect runs lost; 86 owner-row deliveries lost (61 %); 1 promise skipped; 1 owner row silenced | **rejected** (M1 worse, G, rule 3) |

Notes per candidate (counts only):
- **C1.** The two lost effect runs are order runs of one owner-requested row: earlier runs of that row were
  quiet, so the back-off skipped the slot that placed an order. Everything else held: owner-row delivered
  share rose to 0.724 because skipped quiet runs leave the denominator. Dev had few quiet runs (9 skipped),
  so the dev grid barely separated parameters; every k=1 and k=2 setting held on dev.
- **C2.** Engagement was read from owner-typed Works in the same chat, reactions and button acts. On held-out
  only 48 of 223 self-set runs delivered (175 ran on the web surface, which records no delivery), and all 48
  had an owner message in the same chat within 6 h (33 within 1 h). On dev 233 of 260 delivered and 228 were
  engaged within 6 h. The owner is in the chat often enough that "any owner message in the same chat"
  almost always counts as engagement.
- **C3.** 11 held-out rows were replaced by an owner instruction with the same schedule (4 on dev). Taking
  them out of the ended set moves M3 from 0.914 to 0.875: most recurring rows that ended were cancelled
  for other reasons, not by replacement.
- **C4.** Dev's owner-accepted rows ran few calls (dev p95 = p99 = max = 57 calls per row-day); held-out
  owner-accepted rows reach 526. No dev cap held the guards, so the cap was chosen by the most metrics improved.

### Combination
No candidate was adopted, so there is no adopted combination to replay. For information only (not a
decision), all four together on held-out: M1 0.473 (target ≤ 0.30), M2 9.17 (≤ 12), M3 0.875 (≤ 0.40),
M4 calls 0.570 (≤ 0.20); 404 runs skipped; 5 effect runs and 87 owner-row deliveries lost; rejected.

### Deviations (the rule above is unchanged; these say what could not be computed as written)
1. **Held-out end.** The copy was taken at 2026-12-07 21:53 KST, so held-out ends there, about 2 h short of
   2026-12-08 00:00.
2. **Tuning objective.** The pre-registration says "tuned on dev" without an objective. Fixed in code before
   the first replay: guards and rule 3 hold on dev, then most M1–M4 improved ≥ 20 %, then the largest summed
   relative improvement, then the fewest skipped runs. Every grid point is in `results.json` (`dev_grid`).
3. **Same commitment (guard events).** A skipped delivery or effect is delayed when the next kept run of the
   same *row* (or its C3 version chain) starts within one cadence of it. Another row of the same line does
   not carry the skipped row's result, so the M2 group is not used here. Cadence: `every_seconds`, else the
   recurrence period, else the row's median run gap.
4. **Counterfactual carry.** A delayed delivery or effect is credited to that next kept run (with
   `when_needed` delivery the change would surface there); a lost one is not.
5. **C1 quiet.** For the back-off, a run is quiet when it delivered nothing and placed no effect, failed or
   not; M4's quiet excludes failed runs, as `commitment_metrics` defines.
6. **C2 engagement.** A button act has no stored time (`telegram_notifications` keeps only the final state),
   so an owner-settled state on a run's notification counts as engagement within any window. Owner-typed
   Works match on channel and chat (the web surface has no chat id); iMessage reactions
   (`imessage_pending_acts`) are not linked to runs, and no preparation run used iMessage. A resume after a
   pause cannot be observed, so a paused row stays paused for the rest of the period.
7. **C3 sufficiency and matching.** C3 skips no runs; its affected runs are the runs of rows in a qualifying
   version chain. Replacement linkage is the `preparation_lineage` event written when a replacement cancels
   the row it replaces. Same schedule: same `recurrence`, `every_seconds` and `window_terms.recurrence`.
   Owner instruction: the replacement came from an owner-typed Work or was accepted by an owner act.
8. **C4 cap.** The percentile is over owner-accepted rows' calls per row and owner-local day on dev, as
   written; the cap applies per commitment (line, or row with its pieces) per day, including self-set ones.
9. **Report promises.** No stored promise field exists (#1615 is not implemented). Detected: runs whose
   recorded settlement reason was `promised-report-due` or `window-closed-report`, and the first run after
   each `window_terms.report_seconds` boundary (5 rows, all in held-out). Promises stated only in
   conversation text are not detected; the replay reads no text.
10. **Dev/held-out shift.** Dev's quiet share (0.075) and owner-row runs (49) are far below held-out (0.596,
    310), so dev tuning carried little information for C1 and C4.

Round-2 inputs (not decided here): C1 failed only on effect-capable runs, so a back-off that never skips a
row that can place an effect is a natural candidate; C2 needs an engagement signal tied to the result
(a reply to that message, a reaction or a button on it) rather than any owner message in the chat; C4 needs
a cap that is not tuned on a week with few owner-accepted runs.
