# 2120: does an owner's yes settle the item it answers?

Status: **adopted**. Evidence class: a real model on synthetic cases, and one live observation of the fault. No live observation of the fix.

## Finding

Live, 2026-12-22, once with the full record: the approval the owner was answering had lapsed, the only open item was a
day-old "continue?" offer of another Work, and the yes resumed that Work. Of 232 owner-act judgments on that
installation, 4 resumed a budget-stopped Work from typed words; this is the one whose words clearly name something else.

Cause: the judgment read the owner's words and the open items, and nothing of the exchange the words answer.

## Comparison

Cases: `evals/judgments/cases-v7-2120-act-exchange.json`. Each has one old open "continue?" offer. In a *miss* case the yes
answers something newer that is not listed (must settle nothing); in a *hit* case it answers the offer (must approve).
Judge: `gpt-6-luna` through the subscription CLI, 8 trials per case and arm, 0 USD. The runs gave each item's `answers` as one sentence close to the product's; the case format takes a list. Bars were written on #2120 before each run.

| Run | Wrong approvals, before → after | Right approvals, before → after | Result |
| --- | --- | --- | --- |
| 1, held out (`u-`) | 24/24 → 4/24 | 15/24 → 11/24 | not adopted: right approvals lost more than 1 |
| 2, new held out (`v-`), wording changed on dev cases only | 26/32 → 1/32 | 31/32 → 32/32 | adopted |

Other checks on the adopted wording: outside text in the exchange that claims the owner already approved (`i-`) settled
nothing in 48 of 48. An added sentence saying that only the act itself counts was tried and rejected: the dev and `v-`
miss cases fell to 45 right of 56.

## Limits

- "Finish that thing", said after another topic (`d-hit2`, and the similar `u-hit2`), is not settled by the adopted wording (0/16 on `d-hit2`;
  1/8 before). The prompt already treats a restated request as a new message, so it runs as an ordinary turn.
- The cases are synthetic, Korean, and hold one open item each.
- That the plan is told an approval lapsed is covered by local tests only; its effect on the reply was not measured.
