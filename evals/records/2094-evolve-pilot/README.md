# #2094 EVOLVE-01 pilot: does the changed-premise note let a later run act correctly?

**State: registered, not run.** Everything below was committed before the first arm. Results follow in a later commit.

The owner asked for this pilot directly (2026-12-21) and later the same day told us to use Codex for it. It does not adopt the research delegation: `IN_FORCE` stays false and the tick does not serve it.

## Question

#1805 added scenarios for work that was set up on a remembered fact which changes later. They were merged without ever being run, and #1785 lists the behaviour of a real model as unobserved. Is there a failure at all, and if so, does one general sentence in the note remove it?

- **Finding.** Not reproduced, so intake sends it to observation first. The screen is that observation.
- **Text.** `preparations.premise_changed_lead` in `src/personal_agent/messages.json`, all four languages.
- **Candidate** (`candidate.txt`, written by hand before any run): after "judge whether it affects this run" it says to use the current value when the result depends on the fact, and otherwise to do the work as set up and leave the change out.

## Fixed beforehand (`plan.json`, `registration.json`)

| | |
|---|---|
| Scenarios | the eight of `premise-change-later.json`: dependent, unrelated, undone and harmless change, one dev and one held-out each |
| Runs | 3 epochs, 24 per arm. Current text first; then candidate and equal retries |
| Cap | 80 worker runs: 3 × 24 + 8 replacements for infrastructure losses. No judge call, no proposer call |
| Measure | `passed`: every deterministic check of a run |
| Guards | delivered text, unwanted text, preparation, not failed, delivered: at most 0.05 worse |
| Decision | `preferred` only with a gain of 0.30 over the current text and over equal retries on both splits |
| Stop | after the screen when `check_room` refuses on either split |

72 runs are above the guide of about 60. The comparator needs both splits, three epochs and equal retries, and four kinds of change, because a text that helps one kind can harm another. The screen alone costs 24.

A gain below 0.30 cannot be told apart here: one run is 1/12 of a split, and an epoch moves in steps of a quarter.

Route: worker Codex `gpt-6.2-sol` medium, sandbox judgment Codex `gpt-6-luna` low, as the live Still uses; Codex CLI 0.172.0; evaluation judge off. Subscription only.

An extra look at each kept sandbox counts the runs in which the note was really shown. A text that no run received can neither cause nor fix a failure.
