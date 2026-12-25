# 2204: may a repeating run leave out the rest of its day?

Status: **adopted in a narrower form.** Registered on [#2204](https://github.com/Jongtae/Still/issues/2204) before anything was built.

## Gate

Counterfactual replay on recorded runs. A policy that leaves out a run with an effect, a notice the owner needed or a new decision to act is not built.

## Rejected: the AI names the next useful time

Asked for the earliest time a further run could matter, `gpt-6-luna` did well on a market holiday (56 of 73 runs left out) and failed on trading days. On one of them it named the closing report because nothing was held, and real orders followed in between. "Nothing to do" and "cannot be done" were not told apart.

## Adopted: did the run establish that the work cannot be done today?

A yes needs exact words from what the run read or answered, or from an owner rule. Code checks that the words are there. The rest ends with the day, and with any change of the line's rules, terms or decisions or anything Still sends.

`gpt-6-luna` on the subscription route, question and facts as shipped:

| | Asked | Rested | Lost |
| --- | --- | --- | --- |
| Trading days, 8 rows, every run, effect guard off | 453 | 0 | 0 |
| Market holiday, as shipped, 3 passes | 10, 6, 7 | 1, 2, 3 | see below |
| 18 written cases outside trading, 3 passes | 54 | no wrong yes | 8 missed yes |

On the holiday 36, 60 and 55 of 73 runs were left out. Two of the runs left out had sent the owner a notice, both saying that the check was skipped for the holiday. The shipped rule still makes the later one, the day's last run.

```sh
cd evals
python3 -m agentos_eval rest-replay --store COPY.db --row ID --seed SEED [--judgment-alone]
```

## Limits

- One holiday and one kind of work were recorded. Other work is covered by written cases only, by the author of the prompt.
- How early a closure is noticed varies between passes.
- It does nothing for a day on which the work is possible and nothing comes of it. Leaving out runs there is what the rejected policy did.
- An earlier version of the replay looked ahead at the day's orders and so asked nothing on the busiest days; that result was discarded.
