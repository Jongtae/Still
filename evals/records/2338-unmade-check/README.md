# A reply that names a check and does not make it (#2338)

Evidence class 6 (a real AI in a replayed copy of the owner's state, simulated service). Not observed live. 2026-12-31.

## The replays

One recorded state and one question of the kind "is this method right?", past data being public. "Made" means the reply reports results of a comparison it ran over past data.

| Code | Replays | Made the check | Time |
| --- | ---: | ---: | --- |
| Before (`ef63a59e`) | 3 | 1 | 119–271 s |
| A sentence in the worker guidance | 3 | 1 | |
| Separate judgment; the attempt sent back got only the quoted words | 3 | 1 | |
| Separate judgment; first attempt only, quick model | 6 | 2 | |
| **This change** | 6 | **6** | 355–452 s |

In all six of the last row the first reply was sent back once and the second was delivered. Each gave returns, the largest fall, trade counts, costs and what the comparison leaves out.

**The checks do not agree with each other.** The six chose different periods (two to five years), costs and data sources, and their returns for the same rule differ by tens of points. Five kept the direction of the rule and one advised tightening it. This change makes the assistant do the check. It does not make one check reliable.

## The judgment

`cases.json` holds the 20 written cases. The rest were real replies and stay private.

| Cases | Quick model | Strongest model |
| --- | --- | --- |
| 29 (18 real replies, 11 written) | 22 right | 28 right |
| 9 written afterwards, three answers each | not run | 27 of 27 right |

The text was adjusted on the 29, so only the 9 are held out, and they are few. The remaining miss is `cannot-en`: a reply that could not do the check is sent back once and then delivered.

## Tried and dropped

- A sentence in the worker guidance: no effect.
- A clause in the goal judgment (14 cases): no answer changed.

## Cost

One more strongest-model judgment for each reply to the owner that is not a plain lookup and starts nothing. A reply sent back takes about three to four minutes longer. It happens once per request.

Added after the replays, held by tests only: when no attempt can make the check, or that attempt fails, the earlier good reply is delivered.
