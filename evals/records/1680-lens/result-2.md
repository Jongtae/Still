# #1680 lens screen, round 2: result (2026-12-08)

Run as pre-registered in `README-2.md` (committed first, 7edd2476). Counts only.

- Command as planned (`--judge-seed synthetic-luna-codex-judge --label --max-calls 160`), under the test lock.
- Route: subscription CLI Codex `gpt-6-luna`, effort low, codex-cli 0.172.0 (observed model not reported by the CLI).
  12 qualification calls of the seed route, then 152 admitted calls: 80 plan calls (none failed or fell back) and 72
  label calls (8 empty lenses were not labelled). Codex weekly use before the run: 32%.
- Labels: 36 `advises`, 24 `executes`, 12 no label (no confident choice or a failed call; counted as not passing).
- Points: the round 1 sample, 20 signal + 20 control.

| Group | Points | A pass | B pass | A empty | B empty | B pass, A not | A pass, B not |
|---|---|---|---|---|---|---|---|
| signal (`advises`) | 20 | 7 | 9 | 4 | 2 | 6 | 4 |
| control (`executes`) | 20 | 7 | 8 | 1 | 1 | 4 | 3 |

## Verdict

**Not passed.** Signal: B 45% vs A 35% (+10 pp; needs ≥ 60% and ≥ 30 pp). Control: B 40% (needs ≥ 80%).

The label reading now separates lenses (36 / 24), but B's gain on signal points is small and within the discordant
noise (6 vs 4 pairs), and on control points both arms are mostly read as advising or unlabelled (A 35%, B 40%
`executes`), so the control criterion fails for both arms alike. The pre-registered rule is not shipped: PR #1686 stays
open with both records, not auto-merged, and the #921 recall plans are not re-recorded.

O6 baseline (owner-confirmed metric, #1619): arm A 7/20 = 35% on signal points, live route gpt-6-luna.
