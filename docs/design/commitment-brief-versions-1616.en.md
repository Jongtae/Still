# Commitment brief versions and carried report promises (#1616)

Status: design and implementation note for issue [#1616](https://github.com/Jongtae/Still/issues/1616), narrowed by the
owner on 2026-12-08 to what [#1704](https://github.com/Jongtae/Still/issues/1704) does not cover. It sits on #1704's owner
root and reconcile model ([owner-root-delegation-1704.en.md](owner-root-delegation-1704.en.md)). It does not activate a goal
and does not change `delivery-plan.yaml`.

## Where versions sit

#1704 keeps authority on the **owner root**. A command is one root; the preparation rows that carry it out hang
under it. When a later Work changes how that work is done, #1710's reconcile (or an explicit `replaces`) inserts a
new row and cancels the old one with the new row as its successor, in one transaction. The root and its end are
unchanged, and the old row's root acceptance moves to the new row.

#1616 adds one thing to that step: the **brief** of each row in the chain is kept as a version of the commitment.

| Concept | Where it lives | Who changes it |
|---|---|---|
| Authority, end, payment standing | `owner_roots` plus the row's `root_id` and `standing_end` (#1704) | the owner only |
| Schedule, run state | the active `preparations` row | the scheduler, owner edits |
| Brief (kind, goal, title, offer) | `procedure_versions`, slot `commitment:<first row id>` | each revision, the owner's undo |
| Report promises (#1627) | the active row's `window_terms` and `last_report_at` | carried at each revision |

A brief version grants nothing. No authorizing path reads `procedure_versions`. The version write does not touch
`root_id`, `standing_end`, `accepted_by` or `accepted_from`. A test pins this, and another pins that an undo leaves
the root's end and revocation as they were.

## State

The brief versions reuse the store, states and `commit` that already keep entrusted-line briefs (`line:`) and the
legacy working notes. There is no new table.

- **Slot:** `commitment:<id of the first row that was versioned>`. Every later row of the chain adds a version to that
  slot.
- **Version stats:** `{"preparation_id": <row>, "change": "opened" | "revised" | "undo"}`. This maps a row to its version
  (`commitment_briefs.version_of`). It holds no owner text.
- **Source:** the row's `kind`, `goal_text`, `title_text` and `offer_text`, as sorted JSON. An undo version therefore
  has the same digest as the version it returns to.
- **States:** `current` for the newest version, `kept` for the earlier ones. `procedures.propose` refuses the reserved
  prefix, so no Work's candidate can write to it.

Both revision paths call `Preparations.revised(db, previous, following_id, ...)` inside the revision's transaction:
#1710's reconcile in `Preparations.create`, and an explicit `replaces` in the schedule tool. The scheduling result
then includes `brief_version` and `previous_brief_version`. Its next step tells the owner's AI which earlier version
is kept and how to return to it.

## Undo

The owner asks in conversation to go back to the earlier way. The owner's AI uses the existing restore of the
revised-away row (`settings_change` preparations `restore`, or the Settings and Telegram undo). When a cancelled row
has an active successor named by the newest `preparation_lineage` event, `Preparations.restore` treats the restore as
the exact undo of that revision, in one transaction:

1. The successor is cancelled. If both rows share the root, the acceptance moves back to the restored row, the same
   way the revision moved it.
2. The earlier row resumes at a future slot through the ordinary `_resume` path. Its own brief, root and standing end
   are unchanged. `_resume`'s existing rules still apply: a root revoked for another reason stays revoked, and an
   expired window refuses.
3. A lineage event records the swap, and an `undo` version records the earlier brief again.

Restoring the successor afterwards redoes the revision the same way. The chain never has two active rows. Before
#1616, restoring a revised-away row brought it back alongside its successor.

The successor is the commitment's live tip, not only the row that revised it directly (#1746). The commitment is every
row its lineage `replaced` events connect, in either direction (revisions, undos and redos), so restoring A after
A → B → C stops C, and so does restoring A after an ordinary restore brought B back outside the newest edges. Undo and
redo leave cycles in the lineage, so each row is visited once. When every row of the chain is stopped, the restore is
the ordinary one and brings back only the row asked for.

The owner's confirmed restore draft binds the live tip it names (#1616). The restore checks that tip again inside its
own transaction: a revision that lands between the draft and the confirmation refuses the stale draft instead of
stopping a row the owner was never shown. A notice's receipt-bound undo of the earlier row's own run never brings that
row back beside its live revision. The restore grants nothing: the row returns with its own root and standing end, and
a root revoked or expired since stays so.

## Report promises carried over

A revision changes the method. It does not take back a report the owner was promised. `carried_promises` decides
each promise on its own, the clock times (`report_times`) and the interval (`report_seconds`):

| The revising Work | Clock times | Interval |
|---|---|---|
| states no promise | carried | carried if the new cadence fits it (a multiple of the check interval); otherwise not carried, and the scheduling result says so (`report_interval_not_carried`) |
| states the same promise (also the owner's undo) | continues | continues |
| states a different promise | replaced: starts from its own row | replaced: starts from its own row |

A promise that continues brings its boundaries with it:

- `promises_from`, for clock times: when the earlier version started. `window_report_reason` counts a promised time
  from then instead of from the new row's `created_at`. A promise already due at the revision, and not yet
  reported, still arrives at the new row's first settled run.
- `report_from`, for an interval: the earlier version's anchor. Interval deadlines are counted from it, so repeated
  revisions never postpone the next report.
- `last_report_at`: the later of the two rows' values. A promise already kept is not sent twice.

A replaced promise inherits none of these. An owner edit that keeps the schedule's start keeps the carried anchors;
moving the start drops them, as it already resets `last_report_at`. Only a watch that reports when needed has
promises. A watch that reports after every run keeps them anyway. `test_carried_promises_every_combination`
covers each combination.

The replay test (`test_replay_of_lost_evening_reports_counts_them_carried`) builds the issue's pattern on a local
fixture. Each of 8 commitments promises an evening report and is revised before that time by a Work that does not
restate it. With the carry, all 8 reports are still owed at their time. With the carry disabled, all 8 are lost.
The test records counts only and never reads the live store.

## Migration of existing rows

There is no backfill. Rows from before #1616 have no versions. The first revision of such a row saves the row as it
stands as version 1 (`opened`), then saves the revision as version 2, in the same transaction. Revisions that
happened before #1616 keep their `preparation_lineage` events and stay without versions. `migrate` creates the
`procedure_versions` table in a store that has not opened the procedure library yet.

## Known limits

- One-shot and non-window recurring rows carry no promise: their promise is their own due time, which the revising
  Work sets. A revision that moves an evening one-shot later moves its report later.
- If the earlier row's run is still settling when the revision lands and that run sends the promised report, the
  carried `last_report_at` was read before the send. The new row can send that report once more. It is duplicated,
  never lost.
- The brief versions record method text only. Schedule changes stay on the row, as #1704 and #1710 define them.

## Reuse review

**Adapt.** The `procedure_versions` store and its `commit`, `kept` and `current` states already version line briefs
(#798). This change adds a reserved slot prefix and lifts `commit` into `procedures.commit_version`, so the revision's
own transaction can call it. It adds no store, scheduler or judgment.

External references:

- Temporal workflow versioning: a running workflow's new code path is a version, and the history stays readable.
- Per-task edit in ChatGPT and Claude scheduled tasks: editing a task's prompt keeps its schedule and history.

Both keep one task identity across a method change, which is the shape adopted here. Neither is a dependency.

C16: no code reads what a commitment is about, and no site, provider, category or task is branched on.
