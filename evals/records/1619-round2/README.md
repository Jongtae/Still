# #1619 round 2: driver decomposition and pre-registration

Written and committed before the held-out week exists. Targets stay as fixed on #1619. Counts only; no
owner text. Code: `evals/agentos_eval/commitment_drivers.py` (decomposition) and
`evals/agentos_eval/commitment_round2.py` (candidates, replayed with `commitment_replay`). Numbers:
`decomposition.json`, `dev.json`.

## Data
One `.backup` copy, taken 2026-12-07 22:18 KST and deleted after use. The period covers
2026-11-24 00:00 → 2026-12-07 22:18 KST (888 unattended runs, 3338 engine calls). For round 2 this whole
period is **dev**: round 1's held-out has been seen, so it cannot decide anything here.

## 1. Decomposition (dev period)

### One commitment is most of the load
- **The biggest group is one line**, set up by the owner. It ran **749 of 888 runs (84 %)** and **2629 of
  3338 calls (79 %)**, from 80 rows over 9 active days. Its runs by who set the row: owner-work 365,
  owner-request 337, line-piece-owner 46, owner-button 1. Its window rows run every 300 s (624 runs).
  Its busiest days had 89–126 runs.
- That line by row kind (round-1 delivery definition):

  | Row kind | Rows | Runs | Calls | Quiet runs | Delivered | Effects |
  |---|---|---|---|---|---|---|
  | AI-set window rows (owner-work) | 16 | 359 | 1345 | 110 | 247 | 0 |
  | Owner-requested window rows | 12 | 337 | 1170 | 160 | 166 | 13 |
  | Line pieces | 46 | 46 | 93 | 0 | 45 | 0 |
  | Other rows | 6 | 7 | 21 | 0 | 6 | 2 |
- **Other groups are small.** Ranks 2–10 run between 4 and 25 times each. The day plan has 14 runs and
  the dream 11, all of them quiet. Three AI-set rows from owner Works ran 25, 19 and 9 times, and two of
  them were entirely quiet.
- **Concurrent sibling rows are minor.** 95 runs (11 %) had a run of another row of the same line or the
  same creating Work within half a cadence, and the line never had more than 2 rows active at once. A
  "one commitment per intent" dedupe would act on at most about 95 runs, so it is not a candidate.
- **The owner rarely states the cadence.** Counted by rows (runs in brackets):
  - the creating owner message states no cadence: 33 rows (672 runs);
  - it states the cadence the row uses: 4 rows (89 runs);
  - it states a different one: 2 rows (27 runs);
  - not created from an owner Work: 66 rows (79 runs);
  - no cadence: 11 rows (21 runs).

  Only the creating message is read. A cadence the owner gave earlier in the conversation or in the
  line's task is not seen.
- **Effects need the 5-minute watchers.** 59 rows of the line have payment standing; they ran 384 runs,
  and 8 rows placed effects. Across all rows with payment standing (405 runs), the quiet runs were 153;
  they cost 686 of the 1326 quiet calls. In those rows, 9 of 13 effects came right after a run that was not
  quiet. Two came after quiet streaks of 7 and 16, so skipping quiet slots of these rows can skip an order.
  This is why round 1's C1 lost 2 effect runs.

### M4 under-counts deliveries (a rule flaw found here)
A `when_needed` run whose judgment says the owner should hear reaches the owner as a separate
`preparation_notify` notification. The run's own `jobs.delivery` stays `none`. In this period
**48 runs reached the owner that way, but M4 and G counted them as "nothing reached the owner"**.
The corrected definition (`count_notified=True`) changes these numbers:
- M4 quiet-call share: 0.439 → 0.397;
- owner-row delivered share: 0.524 → 0.571.

M1–M3 do not change.

### M3: why recurring rows ended (58 ended, 49 cancelled)
| Reason | Rows | Of them self-set / owner-accepted / other |
|---|---|---|
| replaced: `preparation_lineage` event | 19 | 8 / 11 / 0 |
| replaced: new recurring row from the next owner Work within 30 min | 11 | 8 / 3 / 0 |
| cancelled, cause not recorded (Settings page, or none found) | 13 | 6 / 7 / 0 |
| owner button | 5 | 1 / 2 / 2 |
| Still (line self-change or settlement) | 1 | 0 / 1 / 0 |
| finished (`delivered`) | 6 | 5 / 1 / 0 |
| expired | 3 | 1 / 2 / 0 |

- **Replacement drives M3.** It accounts for 30 of the 49 cancellations (61 %); owner stops found are 5,
  plus up to 13 unattributed.
- **Who set the cancelled rows:** 23 self-set, 24 owner-accepted, 2 inherited.
- **The rows are short-lived.** Median lifetime is 1 run and 4.0 h; 18 of the 49 were cancelled within
  an hour, and 30 had at most 3 runs.
- Round 1's C3 counted only same-schedule replacements. Most replacements change the schedule.

### Engagement with the results of AI-set rows in owner Works
- **Reply-to linkage barely exists.** One owner Telegram turn in 1946 carries `reply_to_message_id`.
  The linkage that does exist is the judged follow-up link: 523 owner Works name a `related_job_id`
  (reference 344, correction 108, steer 64, cancel 7).
- **The owner acted on 32 of 281 (11 %) delivered results** of owner-work rows, through a linked
  follow-up 31 times and a reaction or button 2 times; 12 of the 22 rows with deliveries got at least
  one act. By contrast, 276 of the 281 had *some* owner message in the same chat within 6 h, which is why
  round 1's C2 signal paused nothing. Across all rows, the owner acted on 44 of 514 delivered results.

## 2. Round-2 candidates
Kept owner decisions: maximum autonomy (the AI still sets up any work), a proactive assistant, a line's
own scheduling. No candidate skips a run of a row that can place an effect, and every candidate keeps
stated report promises.

- **R2A — effect-safe back-off.** Round 1's C1 (quiet back-off, doubling to a ceiling, reset by news),
  except that a row that can place an effect is never backed off. A row can place an effect if it has
  payment standing (`PAYMENT_STANDING`) or has already placed one. Targets M4 and M2.
- **R2B — engagement-gated floor for AI-chosen cadences.** A row that can place no effect, and whose
  cadence the owner's creating message did not state, runs at most once per floor. This applies only
  while the owner has not acted on its last *u* delivered results; an owner act bound to a result
  restores the row's own cadence. Targets M1 and M2.
- **R2D — any owner-instructed replacement is a version.** A recurring row replaced on an owner
  instruction counts as a version of the same commitment, not a cancellation, whatever the new schedule.
  A replacement is either a `preparation_lineage` event, or a recurring row created from an owner-typed
  Work within 30 min after the cancellation, in the same line or, without a line, the same channel. Owner
  stops stay cancellations. Targets M3.
- **Considered and not registered: R2C**, an engagement-bound pause of self-set rows. On dev it raised M4
  by 31 % (pausing removes delivered runs, so the quiet share rises) and lost 27 results the owner had
  acted on.
- **Structural, not replayable: check-first watchers.** The `check_spec` path already runs a watcher as a
  host check and wakes the engine only when the check fires; eight rows carry a check, one of them ran
  154 checks with 0 wakes. Replay cannot know which other slots a check would cover. As a bound on dev, quiet
  recurring runs costing no engine call would move M4 calls from 0.397 to 0.027 at full coverage, and to
  0.262 at half coverage. **M4 ≤ 0.20 needs about two thirds of quiet watcher slots to run as checks.**
  This is the main M4 lever and is measured after implementation, not by replay.

## 3. Dev replay (dev, not a verdict)
Parameters were tuned on dev with round 1's order: guards and rule 3 hold, then the most metrics
improved ≥ 20 %, then the largest summed improvement, then the fewest skipped runs. They are frozen here.

Corrected dev baseline: M1 0.596 · M2 31.90 · M3 0.845 · M4 calls 0.397. Owner-row delivered runs: 205.
Results the owner acted on: 46.

| | Frozen params | Dev change M1 / M2 / M3 / M4 | Skipped | Guard on dev |
|---|---|---|---|---|
| R2A | k=1, ceiling 16 | −11 % / −14 % / 0 / −19 % | 120 | holds; 10 AI-set deliveries lost, 0 acted-on lost, 0 effects lost |
| R2B | floor 3600 s, u=2 | −21 % / −25 % / 0 / +17 % | 206 | **fails**: 18 of 46 acted-on results lost (no grid point held) |
| R2D | — | 0 / 0 / −20 % / 0 | 0 (30 rows versioned) | holds |
| R2A+R2B+R2D | as above | −31 % / −33 % / −20 % / +2 % | 277 | fails (acted-on guard) |
| R2A+R2D (for reference) | as above | −11 % / −14 % / −20 % / −19 % | 120 | holds |

On dev the registered combination reaches M1 0.412, M2 21.31, M3 0.679 and M4 0.403. Targets: M1 ≤ 0.30,
M2 ≤ 12, M3 ≤ 0.40, M4 ≤ 0.20.

## 4. Held-out and adoption rule (fixed now)
- **Held-out:** 2026-12-08 00:00 → 2026-12-15 00:00 KST. It is read only after 2026-12-15 00:00 KST,
  from one new `.backup` copy, with the parameters above unchanged. Combination order: R2D, R2A, R2B
  (only the adopted ones are combined).
- **The adoption rule is round 1's, with two changes** written here before any held-out data exists:
  1. **Delivery counts notifications.** A run counts as delivered when its own delivery was sent, or when
     its `preparation_notify` notification was sent. Reason: the decomposition found 48 owner
     deliveries counted as nothing, which mis-states M4 and the G guard. The held-out report gives both
     definitions; the verdict uses the corrected one. The targets' numbers are unchanged. Under the
     corrected definition the M4 baseline is closer to its target without any behaviour change, and the
     owner should know that.
  2. **Results the owner acted on are guarded.** Lost deliveries of results the owner acted on must be
     ≤ 2 % of such results. An act counts when it is bound to that result: a linked follow-up Work, a
     Telegram reply to it, a reaction on it or a button on it. Reason: round 1's G guarded only
     owner-accepted rows, so a policy could drop AI-set results the owner demonstrably used.
- **Unchanged from round 1:** ≥ 20 % improvement on one of M1–M4 and none worse than 5 %; no effect run
  lost; owner-row deliveries lost ≤ 2 % and delayed ≤ 10 %; no report promise skipped; owner-accepted rows
  still run; fewer than 20 affected runs is insufficient (for R2D, the runs of versioned rows).
- M5 is structural and is checked after implementation.

## Budget
Local computation on store copies: no model calls, 0 USD.

## Amendment (2026-12-07, written before any data in this window is read): earlier held-out
Owner decision: judge round 2 now on earlier, unseen history instead of waiting for 2026-12-08 → 12-15.
- **Held-out (earlier):** 2026-10-27 00:00 → 2026-11-24 00:00 KST, from one new `.backup` copy. None of this
  window was read in rounds 1–2 (round 1 and 2 used 2026-11-24 onward).
- Parameters stay frozen as registered above; candidates, combination order, adoption rule, corrected
  delivered definition and the acted-on guard are unchanged. A candidate with fewer than 20 affected runs in
  this window is `insufficient`.
- Known limit, stated now: the earlier window predates much of the current standing work (entrusted lines,
  pieces, the trading watches), so it may under-represent today's load.
- The verdict here decides adoption for implementation. The 3-day live measurement after restart (goal step 3)
  is the confirmation; the 2026-12-08 → 12-15 window is then read as a further check, not re-tuned on.

## Results (earlier held-out)
One new `.backup` copy, taken 2026-12-07 22:54 KST and deleted after use. Window: 2026-10-27 00:00 →
2026-11-24 00:00 KST (28 days). Parameters were frozen from `dev.json`: R2A k=1, ceiling 16; R2B floor
3600 s, u=2; R2D none. The verdict uses the corrected delivered definition. The round-1 definition is in
`heldout-earlier.json` and gives the same verdicts. Code: `commitment_round2.py --frozen dev.json`.

The copy had been taken in WAL mode, so it was switched to `journal_mode=delete` before being read; this
changes nothing in its content.

**Held-out baseline.** 538 unattended runs (19.2 a day).

| | Corrected definition (decides) | Round-1 definition |
|---|---|---|
| M1 self-set share | 0.623 | 0.623 |
| M2 runs per owner commitment per day | 17.66 | 17.66 |
| M3 cancelled share | 0.732 (41 ended) | 0.732 (41 ended) |
| M4 quiet-call share | 0.462 | 0.556 |
| Owner-row delivered share | 0.586 (119 of 203) | 0.512 |
| Effect runs | 2 | 2 |
| Failed runs | 20 | 20 |
| Results the owner acted on | 27 | — |

| | Change M1 / M2 / M3 / M4 | Skipped (calls) | Guard events | Verdict |
|---|---|---|---|---|
| R2A effect-safe back-off | **−33 % / −48 %** / 0 / **−32 %** | 189 (676) | 0 effects lost; 0 owner-row deliveries lost or delayed; 1 acted-on result delayed, 0 lost; 0 promises skipped; 8 AI-set deliveries lost, 3 delayed | **adopted** |
| R2B engagement-gated floor | −28 % / −44 % / 0 / −6 % | 169 (933) | **5 of 27 acted-on results lost (19 %)**; 1 effect delayed, 0 lost; 34 AI-set deliveries lost | **rejected** (acted-on guard) |
| R2D replacement as version | 0 / 0 / −15 % / 0 | 0 (12 rows versioned, 179 runs) | none | **rejected** (M3 −15 % < 20 %) |
| Registered combination R2D+R2A+R2B | −44 % / −53 % / −15 % / −21 % | 226 | 4 acted-on results lost; 1 effect delayed | **rejected** (acted-on guard) |
| Adopted combination (R2A alone) | −33 % / −48 % / 0 / −32 % | 189 | as R2A | **adopted** |

R2A projected on this window, against the targets:

| | Projected | Target | Met |
|---|---|---|---|
| M1 | 0.418 | ≤ 0.30 | no |
| M2 | 9.19 | ≤ 12 | **yes** |
| M3 | 0.732 | ≤ 0.40 | no (unchanged) |
| M4 calls | 0.314 | ≤ 0.20 | no |
| Owner-row delivered share | 0.586 | ≥ 0.524 | **yes** (unchanged) |

As the amendment stated, this window predates much of the current load: 538 runs in 28 days, against 888
in the 14 days of dev. The 3-day live check after the change is the confirmation, and 2026-12-08 → 12-15
is the further check.
