# r5c: update_check_state refusals made actionable (#1693, refs #1619)

Deterministic screen, no model calls. Store copy /tmp/o1619/w.db, read-only, counts only.

Pre-registered before the change: count update_check_state tool events by refusal code over the last 7 days of the copy, and name which the change turns into accepted calls or actionable refusals.

Pass criterion: check_inactive and check_digest_mismatch refusals carry the live target list (or the creation path), the settings_change result no longer shows a digest, and an id outside the tree still refuses with no target leak (unit tests).

Counts (last 7 days of the copy): 118 started, 57 succeeded, 61 failed
- check_outside_preparation_tree 27 (unchanged, deliberately no leak)
- invalid_arguments 26 (unchanged)
- check_inactive 7 -> refusal now lists live targets or names the creation path
- check_digest_mismatch 1 -> refusal now lists live targets with current digests
- digest shown in settings_change result: removed, so a model can no longer copy the 12-character prefix as check_digest.

Affected by the change: 8 of 61 failures become actionable; none become silent acceptances.
