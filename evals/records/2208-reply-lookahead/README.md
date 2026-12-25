# 2208: does simulating the owner's meaning and reaction before replying catch poor replies?

Status: **negative; not adopted.** The rule fixed before the run (6fc78c18) says stop, so no owner blind pick followed.

One call per item reads the conversation and a reply Still really sent, and says `send` or `revise`. `plain` decides
directly, `readings` first lists what the owner may have meant, `reactions` also lists the owner's likely next messages.

## Result (counts only)

36 items the owner labelled, 3 trials, majority vote:

| Arm | Odd replies caught (12) | Fine replies passed (24) | Balanced accuracy |
| --- | --- | --- | --- |
| plain | 12 | 2 | 0.542 |
| readings | 11 | 3 | 0.521 |
| reactions | 12 | 2 | 0.542 |

Needed: 0.10 above `plain`. Neither arm gained anything. Every arm wanted to rewrite nearly every reply, 21 or 22 of the 24
the owner called fine. As a check before sending, any of them would rework almost everything.

Predicted next message (first trial, 72 items with an answer): the owner's real next message was among the two to four
predictions in 10, and was the first one in 4. Another item's message matched in 0. The matcher was strict: reading the
pairs by hand, about four more say the same thing. Even so, about one in five is predicted.
The hits are mostly the owner repeating a point the reply had missed. New topics and new facts were not predicted.

The 37 automatically labelled items decide nothing. There the balanced accuracy was 0.688, 0.813 and 0.773, on 12 fine
items and one trial.

## What this does not show

- The judge was the owner's configured judgment route, `gpt-6-luna` at low effort. A stronger model was not tried and may
  read the owner better.
- It tests a check on a finished draft. It does not test looking ahead while the work is planned, or whether to ask.
- `odd` is not the same as "needs a revision". The owner called some replies fine and still disliked how they were
  written, so some `revise` answers on fine items may be fair.
- With nearly every reply marked `revise`, the arms had little room to differ on odd replies.
- The check saw no tool results, and 36 items is a small set.

## Do not repeat unless

the draft check has a base that passes most fine replies, or the step moves to where the request is read, with cases whose
right reading is known. Do not tune the wording on these 36 items.

Evidence class: local operating observation of past replies, judged by a real model offline; no live effect was observed.
435 decision calls and 72 matching calls on the owner's Codex subscription (codex-cli 0.172.0); 5 answers had no decision and were left out.
Rows and conversations stay in the local eval home.
