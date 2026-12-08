# R5e (#1695): plain after-the-fact payment-autonomy notice

Pre-registered before measuring. Counts only; no owner text. Deterministic: no live model call, no Codex usage.

Screen (`r5e_screen.py`, read-only store copy): re-render every recorded `payment_autonomy` receipt label
(64 rows in the copy) with `payment_autonomy_notice` at count 1 and at count 2 (the status form), and count
outputs containing host vocabulary: `실제로 보낼 요청`, `보낼 요청:`, `[redacted]`, `{"`, a 12+ hex run, `원문`.
Also count the 136 stored notice-shaped messages by the same markers (baseline shape only).

Baseline (before the patch): 64 rows; 58 outputs leak at either count (30 labels with no checked-values block
show the raw request; 28 show it because unnamed fields exist or the check line itself says
`실제로 보낼 요청`), 6 leak through the check line alone.

Pass:
1. Rows whose described values all check out (no warning line, or numbers all matched): 0 leaks, both counts.
2. Rows where a described value does not check out, or nothing could be checked: the exact request is still in
   the notice (reachable) and the notice says plainly that a value differs / could not be checked.
3. Receipt label and evidence unchanged (unit tests); no stored secret value in any notice.
