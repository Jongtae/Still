# 2277: a run that placed orders is told

Status: **closed; adopted, then withdrawn (below).** [#2277](https://github.com/Jongtae/Still/issues/2277). Class 6 at most: subscription route, 0 USD. The rule for choosing and the bar for the second check were written on the issue before each run.

The notify judgment, same text, on recorded scheduled runs of a private local store copy (counts only): 10 runs that sent an order and 20 quiet rounds drawn by seed, two trials each.

| | Order runs told | Quiet rounds told |
| --- | --- | --- |
| `gpt-6-luna`, the route's model | 18 of 20 | 1 of 40 |
| **`gpt-6.2-sol`, adopted** | **20 of 20** | **0 of 40** |

On the synthetic cases of [2276](../2276-first-check-result/README.md), three held-out trials, both models tell 15 of 15 and hold 15 of 15. One development case is told by both; the replay asked it the first-result question, which the product does not ask of a check that runs this often.

## Tried and not kept

A code rule instead of a judgment. The one frequent rows use (`judged_send_forced`, #1688) also counts what a run changes in Still itself: 962 of 1,408 recorded quiet runs would have been told. Narrowed to runs that sent a payment it told exactly the four that had been held back. It was not needed once the judgment met the condition set beforehand.

## Limits

- Nine more order runs could not be rebuilt: their schedule rows are gone.
- The wording change of #2276 already tells the run that opened the issue. The one the small model still holds back is an order cancelled unfilled.
- Ten order runs are few, all from one owner and one kind of work. Not observed live.

## Withdrawn, 2026-12-30 ([#2318](https://github.com/Jongtae/Still/issues/2318))

Live, the larger model sent an hourly round that had found no change. Replayed on that day's ten hourly rounds, five trials each, it judged 18 of 50 worth telling; the small model 3 of 50. The quiet rounds of the comparison above named no figures, so they did not show this. The judgment is back on the route's model, and the narrowed code rule tells the runs that sent an order.
