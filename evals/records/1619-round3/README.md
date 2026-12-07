# #1619 round 3: portfolio replay on top of R2A (pre-registration)

Written and committed before any round-3 number is computed. Targets stay as fixed on #1619 (M1 ≤ 0.30,
M2 ≤ 12, M3 ≤ 0.40, M4 quiet-call share ≤ 0.20, G owner-row delivered share ≥ 0.524). Counts only; no
owner text. Code: `evals/agentos_eval/commitment_round3.py`, which replays with `commitment_replay` and the
round-2 policies (`commitment_round2`); nothing is copied.

Owner direction 2026-12-07: stop testing one candidate at a time; replay a broad portfolio in one shot and
accept some waste. R2A (effect-safe back-off, k=1, ceiling 16) was adopted in round 2 and is being
implemented (#1636). **Every round-3 variant is measured as R2A + variant, against R2A alone.**

## Portfolio (every variant is named; parameters are a fixed grid, nothing is tuned)

Policy order in a replay: versioner (M3) first, then R2A, then the named skip policy.

### M3 — replacement as version, widened (target metric M3)
Round 2's R2D, with a wider window and a looser match. A recurring row cancelled and followed by a
recurring row created from an owner-typed Work within *W* minutes after the cancellation (from 2 minutes
before) is a version of it, when the two rows share a line **or** share a channel (R2D required the same
line when either had one). The schedule may differ. `preparation_lineage` replacements count as in R2D.
Owner stops stay cancellations.
- `M3-W30`, `M3-W60`, `M3-W120`: *W* = 30, 60, 120 min.

### M1 — lifetime bound for AI-set rows (target metric M1)
A row set by the owner's AI or by Still (`preparations.SELF_SET`) stops running *D* days after it was
created, unless the owner acted on one of its results before then (acted-on as in round 2: a follow-up
Work linked to that run, a Telegram reply to it, a reaction or a button on it). Exempt: rows with payment
standing (`PAYMENT_STANDING`) and rows that already placed an effect. A stated report promise slot still
runs (the row keeps a promise it made). An expired row is not relabelled for M3 (conservative).
- `M1-L1d`, `M1-L2d`, `M1-L3d`: *D* = 1, 2, 3 days.

### M1/M2 — cadence floor for AI-chosen cadences (target metrics M1 or M2)
A row whose cadence the creating owner message did not state (round 2's `ai_chosen_cadence`) runs at most
once per floor, whether or not its results are answered (round 2's R2B with no engagement gate).
Effect-capable rows (payment standing or a past effect) are exempt; promise slots are never skipped.
- `M2-F15`, `M2-F30`: floor 15 and 30 min.

### M4 — off-hours skip (target metric M4)
For each recurring row, its *daily active span* is learned from the row's first *N* days of recorded runs
(from its first run): the KST hours of its runs that delivered or placed an effect, as the range from the
earliest to the latest such hour, widened by *m* hours each side. A row with no such run in its first *N*
days, or whose span covers 20 hours or more, has no span and is never skipped. After the learning days,
a slot outside the span is skipped. Effect-capable rows are included the same way: only slots outside their
own span are skipped. Promise slots are never skipped. Runs in the learning days are never skipped.
- `M4-N1m0`, `M4-N1m1`, `M4-N2m0`, `M4-N2m1`, `M4-N3m0`, `M4-N3m1`: *N* = 1, 2, 3 days; *m* = 0, 1 h.

### No extra variants
The round-2 decomposition does not point to another replayable lever. The remaining unexplained M3 share
(cancellations with no recorded cause) is what the widened window tests; the main M4 lever (check-first
watchers) is structural and not replayable; the concurrent-sibling dedupe touches at most ~11 % of runs and
was ruled out in round 2. So the two optional slots stay unused.

## Data
One new `.backup` copy, read once and deleted. The period is **all history read so far**:
2026-10-27 00:00 KST → copy time. All of it has been seen in rounds 1–2, so this is **preliminary
selection, not held-out**; the bar is stricter for that reason. Delivered counts notifications (round 2's
corrected definition).

## Shortlist rule (preliminary, fixed now)
Against R2A alone on the same period, a variant (R2A + variant) is **shortlisted** when all hold:
1. its target metric improves by **≥ 30 %** relative (for `M2-F*`: M1 or M2);
2. no other of M1–M4 gets worse by more than 5 % relative;
3. guards with **zero** additional losses against R2A alone: effect runs lost, owner-row deliveries lost,
   results the owner acted on lost, report promises skipped; and no owner-accepted row silenced.
   Delayed (not lost) deliveries are reported, not counted as losses.

## Best combination (fixed now)
From the shortlist, one variant per family: the largest target-metric improvement, ties broken by fewest
skipped runs. They are replayed together with R2A, in the policy order above (M3 versioner, R2A, M1
lifetime, cadence floor, off-hours). Reported: projected M1–M4 and G against the targets, and the same
guards against R2A alone. If a family has no shortlisted variant it is left out.

## Final adoption (fixed now)
Adoption is not decided here. A shortlisted variant (or the best combination) is adopted only on the unseen
window **2026-12-08 00:00 → 2026-12-15 00:00 KST**, read after it closes from one new `.backup` copy, with the
parameters above unchanged and the round-2 adoption rule (≥ 20 % improvement on one of M1–M4, none worse
than 5 %, no effect run lost, owner-row deliveries lost ≤ 2 % and delayed ≤ 10 %, acted-on results lost
≤ 2 %, no report promise skipped, owner-accepted rows still run, ≥ 20 affected runs), measured as R2A +
variant against R2A alone; then the 3-day live check after implementation.

## Budget
Local computation on one store copy, parallel processes, no model calls, 0 USD.
