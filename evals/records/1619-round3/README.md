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

## Preliminary results
Computed after the pre-registration commit (`f7e7b3d4`). One `.backup` copy, taken 2026-12-07 23:50 KST,
switched from WAL to `journal_mode=delete` (no content change) and deleted after use. Period: 2026-10-27
00:00 → 2026-12-07 23:50 KST (41.99 days, 1426 unattended runs). Numbers: `preliminary.json`. Code:
`python -m agentos_eval.commitment_round3 <copy> --start … --end …` (4 processes, about 2 s).

**Reference points.**

| | M1 | M2 | M3 | M4 calls | G delivered | Effects | Skipped |
|---|---|---|---|---|---|---|---|
| No policy | 0.606 | 23.89 | 0.798 (99 ended) | 0.426 | 0.577 | 17 | — |
| **R2A alone (the base)** | 0.495 | 17.16 | 0.798 | 0.316 | 0.577 | 17 | 313 |
| Target | ≤ 0.30 | ≤ 12 | ≤ 0.40 | ≤ 0.20 | ≥ 0.524 | | |

R2A alone on all history loses 0 effects, 0 owner-row deliveries and 0 acted-on results (1 delayed).

**Variants (R2A + variant against R2A alone).** Change is relative; "extra losses" counts effect runs,
owner-row deliveries and acted-on results lost and promises skipped beyond R2A alone.

| Variant | Target change | Other M worse > 5 % | Extra losses | Skipped (R2A: 313) | Shortlisted |
|---|---|---|---|---|---|
| M3-W30 | M3 −18.7 % (42 rows versioned) | — | 0 | 313 | no (< 30 %) |
| M3-W60 | M3 −21.1 % (45) | — | 0 | 313 | no (< 30 %) |
| M3-W120 | M3 −21.1 % (45) | — | 0 | 313 | no (< 30 %) |
| M1-L1d | M1 −1.4 % | — | 0 | 328 | no |
| M1-L2d | M1 −1.4 % | — | 0 | 328 | no |
| M1-L3d | M1 −1.0 % | — | 0 | 324 | no |
| M2-F15 | M1 −18.6 %, M2 −17.1 % | M4 +13.6 % | 17 acted-on lost | 485 | no |
| M2-F30 | M1 −24.6 %, M2 −21.5 % | M4 +18.7 % | 21 acted-on lost | 530 | no |
| M4-N1m0 | M4 −0.9 % | — | 1 owner-row delivery, 1 acted-on lost | 319 | no |
| M4-N1m1 | M4 −1.3 % | — | 1 owner-row delivery, 1 acted-on lost | 318 | no |
| M4-N2m0 | M4 −0.9 % | — | 0 | 317 | no |
| M4-N2m1 | M4 −0.9 % | — | 0 | 316 | no |
| M4-N3m0 | M4 −0.9 % | — | 0 | 316 | no |
| M4-N3m1 | M4 −0.9 % | — | 0 | 315 | no |

**Shortlist: none.** So there is no best combination, and nothing goes to the 2026-12-08 → 12-15 window
from this round.

For information only (not a shortlist), the largest-gain variant of each family together with R2A
(M3-W60 + R2A + M1-L1d + M2-F30 + M4-N1m1): M1 0.364 · M2 13.24 · M3 0.630 · M4 0.363 · G 0.580; no target met
except G; it loses 21 acted-on results and 1 owner-row delivery more than R2A alone.

**Why the families fall short (counts from the same copy).**
- **M1 lifetime:** 759 of 818 self-set runs (93 %) happen within a day of their row's creation; only 7
  self-set rows run past a day (day plan, dream and a few owner-work rows), and most of those runs belong to
  rows with an owner act. Self-set load is many short-lived rows, not long-lived ones, so a lifetime bound
  cannot move M1.
- **M4 off-hours:** almost no runs happen outside the day already (none between 22:00 and 05:59 KST;
  quiet runs peak 13:00–18:00, inside the hours that also deliver). There is little off-hours load to skip.
- **M2 cadence floor:** it is the only lever that moves M1 and M2 by about 20–25 %, but without the
  engagement gate it drops results the owner acted on (17–21), as R2B did in round 2, and it raises M4
  (it removes delivering runs, so the quiet share rises).
- **M3 widened versions:** the wider window and match add versions (from 42 to 45 rows), but the gain
  saturates at −21 % by 60 minutes; the remaining cancellations are not replacements by a later owner Work.

What this points to (not decided here): M1 needs fewer short-lived self-set rows at creation, not a bound on
how long they live; M4 still needs the structural check-first path (round 2: about two thirds of quiet
watcher slots as host checks).
