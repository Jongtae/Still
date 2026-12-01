# Weekly usage trends (#1427)

```
python evals/trends/weekly_trends.py [--store PATH] [--json]
```

Default store: `$AGENTOS_DATA/private/quickstart.db` (else `~/.local/share/agentos/private/quickstart.db`).
The store is opened read-only (`mode=ro`, 2 s timeout) and a fixed set of aggregate queries runs once, with no
loop or polling, because the live store uses journal_mode=delete and a long read blocks Still's writers.
Output is counts and ratios per ISO week (UTC) only; no message text, memory values, names or paths.
Worker vendor keys are `jobs.provider` identifiers.

## Supported metrics

| metric | source |
| --- | --- |
| `owner_typed_works` | `jobs.owner_typed=1` |
| `outcome_no_share` / `outcome_unavailable_share` | `jobs.goal_outcome` `not_reached` / `not_judged` over owner-typed Works with a recorded outcome |
| `owner_corrections_while_running` | `work_steers` rows |
| `memory_undo` | `memories.state='retracted'` |
| `memory_forget` | `owner_state_receipts` operation `forget` / `delete` |
| `dream_saved`, `dream_undone_or_forgotten`, `dream_invalidated` | `memories.origin='dream'`; undone = retracted/forgotten; invalidated = `invalidated_at` set or superseded |
| `vendor_share` | `jobs.provider` share of owner-typed Works |

## Not supported by the schema

- Re-asks: nothing records them.
- Undo time: a retracted memory has no undo timestamp, so `memory_undo` and the dream columns count in the week the row was saved, not the week of the undo.
