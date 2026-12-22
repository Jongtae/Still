# A condition check that sends the stop exit

For section 10 of the method, when a position is open. A condition check is code Still runs between
runs. It acts under the same owner authority, caps and payment setting as the work it belongs to, and
it is refused where they do not allow the order. It gives nothing new.

## What the code does, in order

1. Leave quietly outside the sessions in which the instrument can trade.
2. Read the holding and the open orders from the account. No holding: print nothing.
3. An open sell order for the instrument, or a sell this check already sent for this holding (kept in
   the check's own state): do not send another. Print it if it is still not filled after a minute or two, so that a run
   can re-price or cancel it.
4. Read the price that can be sold at now, from the venue that is open now: the best bid, not the last
   trade of another venue. A missing, zero or old quote is a failure, not a pass.
5. Compare it with the recorded stop price, and a recorded level with the last closed bar. Not
   met: print nothing.
6. Met: write the attempt to the state first, then send one sell of the quantity held, never more. Use
   the order type the venue takes: a limit a few ticks under the best bid fills at once at the
   best price there. A limit at the last price can be left behind by a falling market.
7. Print the order number, the quantity, the limit and the reason. That output wakes a run, which
   confirms the fill from the account and records it.

If the answer to the order is lost, the order may still be live. Keep the attempt in the state, print it, and let the
run read the account. Never send again on a guess.

## Setting it up

- Prove the code with `code_run` while the stop is not met. A proving run that orders is refused. Test
  the comparison and the order's fields on made-up values, without sending.
- Put the stop price, the quantity and the instrument in the check's code or state from the fill, not from the
  plan. Read the average price from the account when the owner's stop is measured from it.
- Add it to this work's own row (`settings_change`, category `preparations`, setting `edit`), or give it
  as `check` with `schedule_preparation` when the work sets up its rows. Use the interval the owner
  named, else a minute.
- If the plan uses the state's `calls`, the check may send only those requests until `expires`. The
  sell must be among them, and `expires` must reach the next run, or the stop is held.
- Then read the schedule once. It lists the check's runs and last result.
- When the position is closed, the check finds no holding and stays quiet. Leave it, or end it with the work.

A check that only prints is right for things that need judgment, such as whether a news item changes the
plan. A stop needs none.
