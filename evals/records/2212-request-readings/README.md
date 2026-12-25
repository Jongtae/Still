# 2212: does listing the readings of a request first lead to fewer misreadings?

Status: **negative on both models; not adopted.** The case set and the go rule were fixed before any arm ran.

A model sees a real conversation up to an owner message and states what it will do, directly (`plain`) or after listing
the plausible readings with the cost of a wrong guess (`readings`). A grader compares that statement with what the owner
meant, without knowing the arm.

## Result (counts only; 3 trials, majority)

| Model | Arm | Misread cases served (45) | of them by asking | Controls served (45) | Controls asked needlessly |
| --- | --- | --- | --- | --- | --- |
| `gpt-6-luna` low | plain | 22 | 4 | 37 | 4 |
| | readings | 22 | 6 | 36 | 5 |
| `gpt-6.2-sol` medium | plain | 26 | 3 | 43 | 3 |
| | readings | 26 | 8 | 43 | 6 |

Needed: 7 more misread cases served than `plain`. The gain was 0 on both models. Listing moved some answers from acting to asking,
which did not serve more cases. The stronger model did better than the light one in either arm (4 misread, 6 or 7 controls).

## Why it did not help

Exploratory, read by the author of the experiment: the 22 misread cases that failed at least once with `readings` on the stronger model.

- In about 14 the right reading was **never listed**. Often nothing in the conversation shown pointed to it: whose cart, which
  shop, where the owner was that day, a brand name remembered wrongly.
- In about 4 it was listed and another was chosen, mostly remarks that carried a complaint or a wish.
- In about 4 the statement was close and the grader was strict, or it covered both readings.

So most misses came from missing knowledge about the owner, not from skipping a step. One pattern stood out:
"tomorrow" said within the first hour after midnight, where the owner meant the day that had just begun. Three cases, two arms, two
models: 1 of 36 trials was right. The arms did not carry Still's own prompts, which have a rule about dates, so this is no evidence about
the installed product.

## Limits

- The arms saw the last 16 messages of 6 hours, without saved facts, tools or Still's own instructions. The installed product has them.
- The cases were proposed by a model and checked by the agent that wrote the experiment, not by the owner. They are the
  owner's corrections, so they over-represent hard messages.
- The grader is a model and was stricter than a person in some cases, for both arms alike.
- 45 misread cases can miss a small gain; they would show the 0.15 the rule asked for only if it were real and even.

## Do not repeat unless

the step brings new knowledge (saved facts, place, time, the owner's earlier corrections of the same kind) and not only another
instruction. With #2208 this closes "simulate first" as a wording change.

Evidence class: local operating observation of past conversations, answered by real models offline; no live effect was observed.
122 mining, 1,080 answer and 1,077 grading calls on the owner's Codex subscription (codex-cli 0.172.0); 3 answers held no plan
and count as not served. Case file sha256 `8d46026540f8dad5`. Conversations, cases and rows stay in the local eval home.
