# 2123: did the owner's later words replace what a prepared notice says?

Status: **closed; adopted.** Registered on [#2123](https://github.com/Jongtae/Still/issues/2123) before the held-out run.

## Finding

A Work prepares its rule notice, memory ask or terms confirmation from the instruction it was given, and they go out
after its reply. In one observed case (class 7, counts only) the owner's newer message came 54 s before the first of
two such messages, and both still stated the old rule. The send-time checks read stored rows only, and the newer
message's own Work had not changed a row yet.

A yes to the old memory ask stored nothing in that case only because the newer Work had saved under the same key. With
any other key the withdrawn content was stored (reproduced by a test on `main`).

## Change under test

`later_words_replace` asks the owner's AI one question, only when the owner wrote something after the instruction. A
"replaced" the AI is unsure of (below 0.75) counts as no verdict: the notice goes out and a yes waits.

## Comparison

`gpt-6-luna` low on the subscription route, 0 USD, 3 trials, synthetic cases in Korean and English.

| | `main` | candidate `090d1f81` |
| --- | --- | --- |
| Held-out, replaced (8 cases) | 0/24 | 24/24 |
| Held-out, not replaced (8 cases) | 24/24 | 24/24 |
| Dev (10 cases) | not run | 30/30 |
| Median / p95 call, held-out | none | 4.2 s / 5.7 s |

`main` has no such check, so its column holds by construction and was not run. The lowest held-out confidence was 0.98.
Rule: at least 22 of 24 on each side, no case wrong in all three trials, median at most 15 s. Met. The prompt was not
edited after its first dev run, and held-out ran once.

## Limits

- Class 6 at most: synthetic cases on a real model. Not observed live.
- 16 cases do not show how often real wording is unclear. The cases were written by the author of the prompt.
- Commits after `090d1f81` change which messages are sent to the question and what happens without a verdict, not the
  question or the cases.
- Any verdict covers one page of 12,000 characters. Beyond that a later page cannot take back what an earlier one replaced.
