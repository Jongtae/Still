# #1619 round 5, lane R5f (#1696): skill v10 reaches live runs; placed orders keep their basis rows

Pre-registration, committed before measurement (2026-12-08). Counts only; no owner text.

Target: O8 (every placed order keeps a decision record with its basis).

## Change under test

1. `skill_references.json` pins every reference skill at `32dd951f` (v10 of
   `intraday-trading-method`, digest `265fb726…`). An installed, enabled package
   whose source is the reference's repository folder at another revision is offered
   again as the pinned reference, so the existing install/update path
   (`SkillLibrary._install`, which keeps the owner's on/off choice) moves it to the
   pin on the next load. A disabled or declined package is never moved.
2. `line_decisions` rotation never deletes a row whose Work has an observed
   `api_dispatch` (`line_decisions.work_id` = `api_dispatch` `evidence.work_id`).

## Deterministic screen (no model calls; planned calls = 0)

Store copy `/tmp/o1619/w.db` opened read-only (`mode=ro&immutable=1`).

- S1: `line_decision` events whose Work has an observed `api_dispatch`: number whose
  row still exists in the copy (old retention, as recorded) vs number the new
  retention keeps (simulated: replay every line's decision events in order with the
  new rule, cap 100 per line; observed-dispatch rows are never rotation candidates).
- S2: `skill_load` events of `intraday-trading-method` in the copy, by digest; the
  number that come from the reference repository folder at a non-pinned digest,
  that is, loads that would resolve to v10 after the pin through the re-adoption.

Pass: S1 new-rule kept = all observed-dispatch decision events (100%), and new > old;
S2: every reference-sourced load at a non-v10 digest resolves to the v10 pin under
the new `adoptable` rule (unit-tested: an installed enabled v8 is replaced by the
pinned v10, on/off kept; a disabled one stays).

Final (live, not this lane): O8 share of order Works with a kept decision row.

## Result

Measured 2026-12-08 on the store copy (read-only), 0 model calls.

- S1: 318 `line_decision` events, 101 rows present. 65 Works with an observed
  `api_dispatch`; 7 of them recorded a decision (7 events). Old retention kept 1 of 7;
  the new retention keeps 7 of 7 (100%). No line exceeds 100 rows under the new rule.
  Query cost: the rotation's dispatch read uses a partial index
  (`tool_events_api_dispatch`), 0.27 s → 0.011 s on the copy (96,407 events).
- S2: 134 `intraday-trading-method` loads, all from the reference repository folder at
  non-pinned digests (4 older revisions: 59, 49, 19, 7). Under the new `adoptable`
  rule each such enabled install is offered as the v10 pin, so all 134 load paths
  would resolve to v10 (unit tests cover the move, the kept on/off choice, the
  switched-off package and a withdrawn update).

Verdict: screen passed. Side finding (not this lane): only 7 of 65 Works that sent an
order recorded a decision at all; that is the skill text's job (v10 content), so its
reach to live runs is what this lane unblocks.
