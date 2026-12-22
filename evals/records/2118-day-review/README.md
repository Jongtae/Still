# 2118: reviewing one real day of the owner's conversation

Status: **the review command is added; the one product change tried here is not adopted.** Counts and patterns only: the
reports hold owner data and stay on the owner's machine.

## The review

`probe day` turns every assistant message the owner saw on one day into an item for the calibrated oddness judge (#1864),
with what came before it, what kind of message it was and which owner message it answers. A flag is a lead.
Each one is then checked against Still's own records.

One day (35 messages, 3 trials each, `gpt-6-luna` through the subscription CLI, 0 USD):

| Judge input | Flagged | Seen |
| --- | --- | --- |
| Context and message only | 28 | early notices flagged for not being the answer; replies judged against a later, unrelated message |
| Plus the owner message it answers, and the reply that followed | 23 | an early notice that named the wrong thing was excused by the correct reply after it |
| Plus the owner message it answers only (kept) | 23 | that notice is flagged again in 3 of 3 |

A separate reader (another model, given the records and told not to rely on the judge) then checked all 35 messages:

| | Fault supported by the records | No fault |
| --- | --- | --- |
| Flagged (23) | 10 | 13 |
| Not flagged (12) | 3 | 9 |

So 10 of 23 flags held (43 %) and 10 of 13 faults were flagged (77 %), on one day, with one reader whose verdicts are themselves
a model's. For four of the ten the judge's stated reason was not the actual fault. Of the 13 wrong flags, 7 blamed an early or
progress message for not being the final answer; most of the others compared a reply with a different, interleaved request, and
one judged the transcript row that records the owner's own button press. The three misses: a wrong explanation of what an
approval would do, an unneeded approval request, and a lapsed approval answered with "continuing".
The review finds places to look. It does not measure how good a day was, and its input was tuned on this same day.
The judged run used the code before the review fixes below; the day's 35 items and their kinds are identical after them.

## What the day showed

| Fault, confirmed in the records | Where it went |
| --- | --- |
| A yes to a lapsed approval resumed an old, unrelated Work | #2120 |
| A running scheduled Work acted after the owner said to stop | #2117 (already open) |
| Notices prepared from instructions the owner had just replaced | #2123 |
| Approval requests that do not say what approving does | #2125 |
| Plans that promise an effect in a direct reply (seen in replays) | #2124 |
| Asking the owner to confirm rules they had just ordered (2 answers) | recorded here only |
| An answer that did not take up what the owner said while it was being written | recorded here only |
| An early notice about an old matter instead of the current one | below |

## An old matter named in a current answer

Frequency: 4 of 126 early notices since 2026-12-11, read by hand.

Cause: the recent conversation is the last 16 transcript rows, and rows of scheduled runs whose result stays in Still count.
On a day with a run every few minutes the exchange the owner is answering falls out, and an older recalled exchange is what is left.

Two changes were compared: `W`, those runs do not count (the newest is kept); `T`, recalled exchanges carry a local date.

| Input | Measure | `A` now | `W` | `T` | `WT` |
| --- | --- | --- | --- | --- | --- |
| The failing request, 24 trials | names the right matter | 0 | 11 | 0 | 16 |
| | names another matter (registered primary, `A` vs `WT` p = 0.23) | 3 | 0 | 9 | 0 |
| 12 unseen requests, 72 trials | about what the owner meant | 66 | 67 | | 71 |
| 4 requests that need the lost exchange, 24 trials | about what the owner meant | 18 | | | 19 |
| | about another matter | 3 | | | 0 |

**Not adopted.** Neither registered bar was met. Only 4 of 56 screened requests needed the lost exchange, fewer than the 6 the
registration asked for. The change helps the failing request and no arm with it named another matter, but a general gain is not shown.
It is kept on the branch `fix/2118-chat-window`. Dates alone did not help and are dropped.

## Mistakes in the measurement, kept for the next reader

- The first two baselines were void: records written after the request (a schedule row, then the day summary) already held the answer.
- The first four-arm run was void for `W`: the replay tool had its own copy of the window. Each arm's input is now checked before a run.
- Requests the plan answers directly crashed the replay and were rerun whole, since dropping them would have biased the counts.
- A first hand count of the matching flags said 11. The full check against the records says 10.

## Review fixes

A blind review of the change found that forgotten messages were not left out, one failed call lost the whole review, bundled
briefings and jobless notices counted as chat replies, and a store outside the default folder kept its secrets unredacted.
All are fixed with tests. No forgotten message was in the reviewed day. One limit stays: a notice kept only as a `web` record
is not in a review limited to another channel.
