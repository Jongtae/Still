# 2276: the first result of a check, and news about what the owner will get

Status: **closed; adopted.** [#2276](https://github.com/Jongtae/Still/issues/2276). Class 6 at most: `gpt-6-luna` low on the subscription route, synthetic Korean and English cases, 0 USD.

| | should be told | should stay quiet, told |
| --- | --- | --- |
| Before, first 16 development cases, 1 trial | 2 of 7 | 0 of 9 |
| Adopted, 43 development cases, 1 trial | 19 of 19 | 2 of 24 |
| **Adopted, held-out, 3 trials** | **15 of 15** | **3 of 15** |

The three held-out misses are single trials: one repeated price rise, and two first results of a check whose offer said the owner hears nothing until something happens. Each costs one extra message; a first result is told once.

## Tried and not kept

Both cases as clauses of `watch_notify`. The one question then traded one case for another: an announced payment was told again every day it had not arrived (3 of 3), and after a rewording checks every 10 to 15 minutes reported a first "nothing yet". Code already knows whether anything reached the owner and how often a check runs, so that part became a separate, narrow question asked once per check.

## Limits

- No bound was registered before the held-out run.
- Not observed live. The author of the questions wrote the cases.
