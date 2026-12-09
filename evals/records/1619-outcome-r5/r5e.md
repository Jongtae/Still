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

## Result (after patch, 2026-12-08)

64 rows classified from the labels: 33 all values check out, 31 not (24 legacy labels with a summary number
the request lacks or no checkable number, 7 with a described value not found).
- ok rows: 0 of 33 leak at count 1 and at the recorded count (was 58 of 64 leaking before, any class).
- mismatch rows: 31 of 31 keep the exact request in the notice, 0 not saying plainly that a value differs or
  could not be checked.
- Stored notices (136) are history and are not rewritten (baseline shape: 53 `실제로 보낼 요청`, 49 `[redacted]`,
  49 `{"`, 42 hex12, 39 `원문`).
Verdict: PASS on all three criteria (criterion 3 by unit tests, including the receipt of a checked code run).
Limitation: when the description does not name fields the request carries, the notice counts them and the
receipt keeps them; the raw request is no longer printed in that case.
