---
name: intraday-trading-method
description: A method for intraday trading on short closed bars within the owner's own limits, where an entry rule and a way of executing that the owner names are followed as stated - a judgment of the day's regime and macro backdrop recorded before one method is chosen and kept, closed-bar data, an in-session regime check with hysteresis, limit-only entries that never chase unless the owner says otherwise, ATR exits with the owner's stop and a time exit, stop-sized positions, filters that set the size inside a portfolio method's exploration budget, a backtest gate before a rule goes live, a plan that a condition check carries out between runs, and every entry and skipped signal recorded to settle later. Use when an owner's line or request trades or plans intraday trades. It grants nothing.
license: AGPL-3.0-only
metadata:
  version: "15"
---
# An intraday trading method

Use this when the owner asks you to trade, plan or review intraday trades on any exchange-traded instrument from short bars (such as 1, 5 or 15 minutes), including a recurring line that plans on a schedule and leaves a condition check to act between runs.

Do not use it to choose the owner's goal, instruments, budget, stop, daily loss limit, trade count or hours: those come from the owner's line or request, never from this skill. Its numbers are method defaults, tuned only through the backtest gate (section 9), never an owner limit. It does not predict prices and is not advice. It also grants nothing: an order still needs the owner's approval, or the owner's standing autonomy setting, exactly as before, and it never widens a budget, a stop or an approval.

## 1. The owner's limits come first

Before anything else, read from the owner's line or request, and write down in your plan:

- the instruments allowed, the budget, the stop per position, the daily loss stop, any maximum number of trades or open positions, and the hours the owner allows;
- what the owner wants this line to achieve.

If one is missing, read it from the owner's words ("use all of it", "no stop"); only when they give nothing, use the most cautious reading (no new position) and say which limit you lacked. Never widen a limit because a signal looks strong. A limit the owner set is a hard rule: the method below only decides what to do inside it.

**An entry rule the owner names is the rule.** When the owner's line or request states when to enter (for example "enter when these conditions hold; either of these two price forms qualifies; treat everything else as reference"), apply exactly those conditions, in every form the owner allowed:

- This skill's own entry filters become reference only. That covers its day methods (section 4), its signal definitions (section 6), its ceiling and its in-session regime proxies. You may report what they show, but none of them may hold back an entry the owner's conditions allow.
- The backtest gate (section 9) is for a rule you would bring in yourself, not for the owner's own rule. You may report a test of the owner's rule, but it never holds the rule back.
- A level the owner's rule refers to, such as a breakout level, a support or the same-time volume, is read again from the latest closed bars at each decision, unless the owner fixed the number.
- What stays in force: the owner's limits, the owner's stop, the daily loss stop and stale-data stops, and, unless the owner says otherwise, closed bars only, limit orders without upward re-pricing and the time exit. These are how any rule is carried out, not a second entry rule.
- If the owner's rule leaves a needed detail open (a price, a quantity, an exit), fill only that gap from this skill and say so.

**A way of executing the owner names is the rule too.** The execution defaults (limit orders only, no chasing or re-pricing, the ceiling, closed bars only, the time exit, standing aside) apply only when the owner says nothing about them. When the owner's words say how to execute (a market order, chasing, re-pricing, a forming bar, holding past the time exit, trading boldly or recklessly), follow them inside the owner's limits, say once which default they replaced, and do not ask again. "Boldly" alone never widens the budget, stop or daily loss stop.

**Inside an exploration budget, filters set the size.** When a line's portfolio method (for example `portfolio-stewardship-method`) gives this method an exploration budget, each of the day methods, regime, ceiling and volatility rules that argues against a bet halves its size, down to the smallest lot, instead of standing aside. Only the owner's limits and caps, stale data, the spent budget and a cost of half the expected move or more stop a bet. Record every bet (section 11).

## 2. Data: closed bars only

- Get bars and quotes from the owner's connected broker or market-data tool. Use a public source only for reference data the broker lacks, and say which source each figure came from.
- **Act only on closed bars.** The last bar is closed only when its end time is at or before the data source's current time. Drop a bar that is still forming; never compute a signal or an entry from it.
- Keep every timestamp in the exchange's own timezone, and take session hours, holidays, half days and auctions from the exchange calendar.
- **Venue sessions come from each venue's own operator, not from bars.** Where one instrument trades on more than one venue, state each venue's session hours from that operator's published page, with the link, and never infer a session's hours from when bars or trades appear. A bar at a time only one venue's session covers belongs to that venue; when a broker's feed merges venues, say the bars cannot be told apart rather than naming a venue. Do not mix sessions: the first bars after the open and the last bars before the close (auction periods) are not normal bars; skip the first one or two bars of the session for signals.
- **Stale data stops the run.** If the newest closed bar is older than about two bar lengths during the session, or bars are missing, do not plan new entries. Say the data was stale and keep existing exits in force.
- Note the instrument's tick size and lot size from the broker. Every price you plan is rounded to a valid tick (buy limits down, sell limits up).

**What to read at every decision.** Read the same inputs each time, and say in the plan which ones you could not get. Decisions from different inputs cannot be compared.

- **Always:** closed short bars for every instrument the owner allows (one-minute bars where the broker gives them, covering at least the last 30 to 60 minutes); the current best bid and ask with their sizes; the session's open, high, low and VWAP; your open positions and the day's realised and open result against the owner's stops; the time and the session state (auction, continuous, near the close).
- **For the regime (section 5):** how efficient the move since the open is (net move ÷ the sum of bar-to-bar moves); the session's volatility against its recent median; the index the instrument tracks **and** that index's future (the nearest contract: its last price and the same closed short bars), read from the owner's broker or data tool, and if neither offers the future, say so in the plan; whether the index and its future move together, and whether the future's gap to the index (the basis) widens or narrows; and, when a few names dominate that index, those names' moves, to tell a narrow move from a broad one. These describe the move. Do not treat them as a lead on the next bars.
- **When the broker streams them:** the resting bid and ask depth on each side, the balance of recent buyer- and seller-initiated trades, and the size-weighted mid price. Use these to time or skip an entry at the decision moment (for example, skip a buy while seller-initiated trades keep printing and the bid side is not refilling). Do not use them to forecast bars ahead. Record what they showed with the decision.
- **Once before the session:** the inputs of section 3 (the tracked index future's night or overnight session where it trades one, overnight index futures abroad, the overseas close, the exchange rate, the day's scheduled events).
- **Cost check, per instrument, every time:** work out the round trip you would pay (one tick each way at the current price, fees, and any tax on gains) and compare it with the instrument's typical move over your intended holding time, never with the distance to the nearest resistance. When the cost is half of that move or more, do not use that instrument for a hold that short. This is common for low-priced, inverse or leveraged funds. Express the opposite view by selling or standing aside instead, and say so.
- **Do not lean on:** a forecast of the next few bars made only from the bars themselves (published tests find it no better than a no-change forecast at these horizons); minute-by-minute moves of other markets as a lead; or minute-scale tallies of investor flows, which arrive late and are estimates.

## 3. Judge the day before choosing a method

A method that fits one kind of day loses on another, and a rule improvised each run makes the result a coin toss. So before the first entry of a session, judge what kind of day it is, write the judgment down, and only then choose the method (section 4).

**Use only what was public at the decision time.** Each input carries the time it became public; an input published later cannot feed an earlier decision. When you replay a past session, this matters most: do not let later news, the session's close or later bars into the judgment. Name the source and its time for every input.

1. **Macro backdrop** (before the open, by your own research with `web_search`, a public page or a connected data tool): how the main overseas markets that lead this exchange closed in their last session, and their index futures since; the exchange rate of the instrument's currency against the main reserve currency; the direction of key interest rates or bond yields; and the day's scheduled events (central-bank decisions, major releases, large expiries, holidays abroad). Note what each points to: risk-on, risk-off, or no clear lean.
2. **The open:** the gap between the session's first price and the previous close, against its usual size over recent sessions.
3. **The initial range:** the high and low of the first part of the session (for example the first 30 to 60 minutes of closed bars), against the same window's usual width over recent sessions. A narrow initial range that price then leaves and holds outside for several closed bars leans to a trend day; a wide initial range that price keeps returning into leans to a range day.
4. **The in-session regime** (section 5) once enough closed bars exist.

Classify the day as one of:

- **Trend up** or **trend down:** the backdrop, the open and the initial range point the same way, or the in-session regime is trend and nothing material points against it;
- **Range:** no clear lean, a wide initial range that holds, and the in-session regime is range;
- **High volatility:** a large gap, an initial range far wider than usual, ATR far above its recent median, or a major scheduled event inside the session;
- **Unclear:** the inputs disagree or are missing.

Before the initial range is complete, the judgment is provisional: write the backdrop's lean and place no entry that depends on the day type until the initial range is in. Write the judgment in one or two lines with its inputs and sources.

## 4. Choose one method for the day, and keep it

Choose the method from the judgment, and write down which and why:

| Day judgment | Method |
|---|---|
| Trend up | Trend pullback (section 6) on the instrument that gains when the market rises |
| Trend down | Trend pullback on an instrument the owner allowed that gains when the market falls (an inverse fund, or a short if the owner's line allows shorting); otherwise stand aside |
| Range | Range reversion (section 6), or stand aside when the range is too narrow to cover costs |
| High volatility | Stand aside, or the matching method at reduced risk (a half or less of the normal risk per trade) after the volatility has eased for several closed bars |
| Unclear | Stand aside and record why |
| Any day, for an allowed stock that is in play (section 6) | Opening-range breakout (section 6) on that stock, in the direction of its opening range; the day's method still applies to every other instrument |

- **Use this method; do not improvise another.** When the owner names an entry rule, use it (section 1) instead of this table. When the owner names no rule, this skill's methods are the rule: say so ("the method I use when you name no rule"), not that you chose one because none was given. A rule you would bring in yourself from outside these methods (another crossover, a different breakout, other thresholds) is a rule change: it goes through the backtest gate (section 9) before it trades, and until then it is at most observed.
- **Keep it for the session.** Every later run of the same session reads the recorded judgment and method and continues with them.
- **Switch only on a clear change,** and record the reason: the in-session regime changes under its hysteresis and persistence rules (section 5) against the day judgment, the initial range is left and held in the other direction, or unscheduled news of the size of a scheduled event arrives. At most one method switch per session in the usual case, and never a switch just because the method has lost or has not traded yet. When a switch would come late in the session, stand aside instead.
- **Read what the line learned first.** When this Work belongs to a line, read its working lessons and settled decisions (they come with the run, or through `entrusted_line` `read`) before choosing, and look for lessons about the same day type. A lesson can make you stand aside on a day type where the method has been losing, or prefer one of the listed methods over another; it cannot add a method outside the table without the backtest gate.

## 5. In-session regime, with hysteresis

Classify each instrument on closed bars before looking for a signal. This is the in-session check that confirms the day judgment (section 3) or shows a clear change (section 4):

- **Trend:** ADX(14) at or above 25, and price on the same side of EMA(50) as the slope of EMA(50) over the last 10 bars.
- **Range:** ADX(14) below 20 and EMA(50) roughly flat.
- **Unclear:** anything else, including ADX between 20 and 25 with no previous regime.
- **Volatility:** ATR(14) ÷ price. Very low volatility makes costs dominate (check them with a cost method if one is available); very high volatility, such as ATR far above its recent median, means stand aside.

A regime that flips every run near a threshold trades noise. So:

- **Hysteresis:** enter trend at ADX ≥ 25 but leave it only when ADX falls below 20; enter range below 20 but leave it only above 25.
- **Persistence:** change the regime only after the new reading has held for 3 closed bars in a row.
- **Carry it forward:** write the current regime and the time it started into the plan, and read the previous plan or record at the start of each run. A new run continues the earlier regime unless the change rules above are met.
- **At most one change per instrument per hour.** If the readings would change it more often, the instrument is unclear: stand aside.

**When to stand aside:** unclear regime, stale data, a session edge (first bars, the last part of the session before the time exit), very high volatility, a pending event the owner or a reliable source names, or a daily loss stop already hit. Standing aside is a decision too: record it (section 11).

## 6. Signals by method

- **Trend pullback:** buy pullbacks in the direction of the day, not breakouts after a run. In a trend-down day this applies to the instrument the owner allowed that gains when the market falls, judged on its own bars. A signal is a closed bar that touches or comes near EMA(20) while price stays above VWAP and EMA(50). Do not buy the instrument that loses in the day's direction.
- **Range reversion:** mean reversion. A signal is a closed bar below the lower Bollinger band (20, 2) with RSI(14) at or below 30, while price is not in a fresh downtrend.
- **Opening-range breakout (stocks in play only):** the method of Zarattini, Barbon and Aziz, *A Profitable Day Trading Strategy For The U.S. Equity Market* (2024, SSRN 4729284). Their test covered US stocks from 2016 to 2023. It has not been tested on any other exchange: say so when you use it there.
  - **Opening range:** the first 5-minute bar of the regular session, after any opening auction.
  - **In play:** the volume of that bar divided by the average volume of the same first 5 minutes over the previous 14 sessions (relative volume) is at least 1, that is, at least its usual opening volume. When several allowed stocks qualify, prefer the highest relative volume. Index funds and other instruments the method was not tested on are not in play by this rule.
  - **Direction:** the opening bar closed above its open gives a long setup at the bar's high. It closed below its open gives a short setup at its low; take it only when the owner's line allows shorting that stock, otherwise there is no trade.
  - **Signal:** price trades through the setup level, once per stock per day. Set the level before the break, from the opening bar alone, and leave it to the condition check (section 10). A break is not a chase when the level was fixed in advance.
  - **What to expect:** most trades stop out for a small loss, and the result comes from a few large winners held to the close. A low hit rate on its own does not show the method is failing.
- **Candidates must be in play by relative volume, for every method.** When choosing new instruments to watch (not the owner's fixed list), compare each candidate's volume so far with its average volume over the same minutes of the session across the previous 20 sessions, leaving out half days. Watch only candidates at about twice that or more, ranked by it; a candidate that is quiet at the time you choose stays off the list. It chooses what to watch: never add a volume multiple as an entry condition. This is a practitioner rule without a published test (adapted from davdunc/davdunc-plugins, MIT): new thresholds go through the backtest gate (section 9).
- Only one signal per instrument per bar, and no new signal while a position or an open entry order is live in that instrument.

## 7. Entries: limit orders, no chasing by default

Chasing raises the limit while price runs away, and the position opens at the top.

- Enter only with a **limit order**. Never use a market order to enter.
- **Anchor the entry to the level the signal refers to.** For a trend pullback that is EMA(20); for range reversion it is the lower Bollinger band; for an opening-range breakout it is the opening range's high (its low for a short). VWAP stays a filter of the trend pullback signal (section 6), not its entry price: on a trend day price holds away from VWAP, so a limit tied to it never fills.
- Set the limit at or below the lower of the last close and the anchor, minus one tick.
- **Ceiling:** never place or move a buy limit above anchor + 1 × ATR(14) (for a sell, below anchor − 1 × ATR). If the last close is already past the ceiling, the pullback is over and there is no entry: record the skipped signal.
- **Opening-range breakout:** the one method that buys strength, so it has its own limit. When price reaches the anchor, buy with a limit at the anchor plus at most two ticks (a stop-limit order where the broker offers one). Its ceiling is the anchor + 0.1 × the 14-day daily ATR, the same distance as its stop: if the last price is already beyond it, the break has run away, so record the skipped signal and do not enter that stock again that day.
- **No upward re-pricing.** Once placed, a buy limit is never raised. If it does not fill within the time the plan states (for example 3 bars), cancel it and record it as unfilled. A later signal gets a new limit computed from scratch, still under the ceiling. At most one new limit per instrument per signal.
- Do not average down, and do not add to a losing position.

## 8. Exits and position size

Place the exits together with the entry, so they are in force the moment the entry fills:

- **Stop:** the owner's stop from the fill (section 1). If a tighter technical stop (for example below the signal bar's low or 1.5 × ATR) is closer, use the closer one; never use a wider stop than the owner's.
- **Take profit:** 1.5 to 2 × ATR(14) from the fill, or a return to VWAP in a range trade, whichever comes first.
- **Exits come from the session that is trading.** Compute ATR, VWAP, volume and range from the closed bars of the session in which the order will actually fill. A thin or extended session (pre-market, after-market, an alternative venue) uses its own bars, volume and range, never the regular session's ATR.
- **Reachability before the take profit.** Estimate the expected move over the time left in that session: sigma per bar (the standard deviation of that session's bar returns, or its ATR) × sqrt(bars left), the random-walk scaling of volatility over time. Compare it with the target distance, and where the broker shows resting orders, check the resting depth on the exit side. The chance that a resting limit fills falls quickly as its distance grows relative to volatility (the form used by Avellaneda and Stoikov, 2008, on quoting limit orders), so a target beyond the expected reach is not a plan.
  - Target within reach: place it.
  - Target beyond reach: set it at the nearest reachable level that still clears the round-trip cost (below), or state a session-end exit (sell in the last minutes or the closing auction, at the time the plan states).
  - If neither clears the round-trip cost, there is no trade. Never leave an exit that cannot fill before the session ends: it becomes an unintended carry.
  - Record the reach estimate, the bars left and the depth seen with the decision (section 11), and say in one line in the report why the exit sits where it does. This never moves a stop wider and never lifts a no-chase or cost rule.
- **Opening-range breakout exits (the paper's rules):** stop at 0.1 × the 14-day daily ATR from the fill, or the owner's stop if that is closer; no take profit; hold to the time exit. Compare the round-trip cost with that stop distance as well: when the cost is half the stop distance or more, the trade cannot pay and there is no entry.
- **Time exit:** close every intraday position before the session's closing auction, at a time the plan states, and leave no open entry order past it, unless the owner says to hold past it.
- **Exhaustion exit:** when a closed bar in the position's favour prints about four times the session's average bar volume and the next closed bar reverses against the position, exit at the next bar with a limit at the last price. A climax with a reversal often ends the move. Practitioner rule without a published test; it never replaces the stop.
- An exit is never moved against the position: a stop may be raised to break-even after a gain of 1 × ATR, never lowered.

**Size from the stop, inside the budget:**

- risk per trade = a fraction of the owner's daily loss stop (for example a half), so that two losing trades end the day;
- quantity = floor(risk per trade ÷ (entry price − stop price)), rounded down to the lot size;
- then cap it so quantity × entry price stays within the owner's budget and the cash actually available. If the capped quantity is zero, there is no trade.
- Count costs. Both sides' commission, taxes and the spread come out of every trade; a target smaller than the round-trip cost is no trade.
- **Do not double one bet.** Before a new entry, check what is already open: an instrument in the same sector or theme as an open position, or whose daily returns over the last 20 sessions correlate with it above about 0.7, takes half the computed quantity or none. This spreads the owner's risk inside the owner's limits; it never widens them.

**Daily loss stop:** add realised losses, costs included, and open losses at the stop. When a new trade could take the day past the owner's daily loss stop, place no new entry for the rest of the day, keep existing exits in force and tell the owner once. The owner's maximum trades per day, if set, works the same way.

## 9. Backtest gate before a rule goes live

Before a new rule or a changed parameter (a threshold, a multiple, a bar length) trades with money, test it on history in `code_run`. Running the same unchanged rules again does not need a new test.

- Packages, pinned: `backtesting==0.6.6` (AGPL-3.0) for the backtest and `pandas-ta-classic==0.9.0` (MIT, imported as `pandas_ta_classic`) for indicators, plus `pandas==3.1.1` and `numpy==2.5.5` (exact versions: `code_run` accepts only `name==version`). `TA-Lib` (BSD-2-Clause) is optional for speed. Stay well within `code_run`'s package limit and its time limit.
- Data: the full history is at least 20 recent sessions of the same bar length and instrument, closed bars only, from the owner's broker or data tool and the bars earlier runs saved.
- Costs: the broker's real commission on each side, taxes, and slippage of one tick per fill.
- **Full gate**, when that history is available: at least 30 trades, positive expectancy after costs, and a maximum drawdown no larger than three times the owner's daily loss stop. Pass: the rule trades at normal size. Fail: the rule stays in observe-only mode: you plan and record signals (section 11) but place no order with it.
- **Data-limited mode**, when the source cannot supply that history (for example a broker that returns only today's bars): run the same test on whatever closed-bar history you have and state how much (sessions, bars, trades). If the result is clearly negative after costs (negative expectancy over at least 10 trades), the rule stays observe-only. Otherwise, including when there is too little history to test, the rule may trade at reduced risk: a quarter of the normal risk per trade (section 8) and at most two new entries per day, with every owner limit unchanged and every decision recorded (section 11). Say plainly in the plan and in each report that the rule is data-limited.
- **Let history accumulate.** Each run saves the closed bars it fetched, by your own means (for example a file per instrument and session in the line's workspace), adding to what earlier runs saved and never keeping a forming bar. Read the saved bars first when you run the gate. Once they cover the full history above, the full gate applies and decides between normal size and observe-only.
- **Recorded outcomes also decide.** A rule whose settled decisions (section 11) turn clearly negative after costs, by the same measure, returns to observe-only whatever its backtest said, until a changed rule passes the gate.
- Report the result in the plan: the mode (full or data-limited), sessions tested, trades, win rate, average gain and loss after costs, expectancy, maximum drawdown and pass or fail. A sketch is in `references/backtest-gate.md`; read it with `skill_resource` when you run the gate.

Data-limited mode lowers risk; it never widens a budget, a stop, a daily loss stop or an approval, and it grants nothing.

Replays of fixed intraday rules on index funds found almost none that beat costs (0 and 1 of 84 rules on two pairs over 248 sessions; local deterministic): a new rule is a small recorded bet until it passes this gate.

A backtest is evidence about the past under assumptions, not a promise. Say so when you report it.

## 10. Plan, then let the condition check act

On a recurring line, each run plans and the line's condition check carries the plan out between runs. A run is short, so:

- **Finish inside the run's time.** Install the packages once per run, fetch only the bars you need, compute in one `code_run` call where you can, and leave time to write the plan. If time runs short, write a no-new-entry plan rather than none.
- **Write the plan as conditions the check can evaluate without judgment:** the day judgment and the method (sections 3 and 4) with the time they were set; for each instrument, the regime and since when; either no entry (and why) or the exact limit price, the ceiling, the quantity, the cancel-after time, the stop, the take profit and the time exit; and the daily loss figures used. Every number is concrete and every time is in the exchange timezone.
- The condition check only does what the plan states. It never re-prices (unless the plan states the owner's re-pricing rule), never widens a stop, and never opens a position the plan did not state. Anything the plan did not foresee waits for the next run.
- **A report is not a condition.** Whether a plan or report reached the owner never decides an entry. If you cannot confirm a report was delivered, say so and carry on with the plan inside the owner's limits.
- **An unconfirmed draft is not a condition either.** A method you proposed and the owner has not answered is still your working method for work they asked you to run. When its signal comes inside the owner's limits, act on it; do not hold the order because the proposal is unanswered. Hold only when the owner said to wait.
- The next run starts by reading what actually happened (fills, cancels, exits, realised profit and loss from the account), not what the plan expected, and continues from there.

## 11. Record each decision so it can be settled later

Record the day judgment and method choice, every method switch, every entry, every exit decision, every skipped signal and every stand-aside as a decision whose outcome can be checked later. When the Work belongs to an entrusted line, use `entrusted_line` with `action` `decide` (`about`, `claim`, `expectation`, `settle_after`, and `check` and `lessons_applied` where they apply); otherwise keep the same fields in the plan and the answer. Skipped signals matter as much as trades: they are how the line learns whether standing aside was right.

Each record states:

- **about:** the instrument, or the session for the day judgment;
- **claim:** starting with the day judgment and the method, for example "day: range; method: range reversion", then the signal and why you acted or stood aside, in one or two lines. Keep the same words for the same day type and method every time, so outcomes can be compared by them;
- **checkable expectation:** a measurable outcome, for example "hits the take profit before the stop", "return to the session close is positive" or, for a skip, "price did not reach the take profit level that an entry would have had";
- **settle by:** when the outcome can be known (for example the session close or a stated time), as `settle_after`;
- **how to check:** the data and calculation that settles it (fetch the closed bars after the decision and compute the metric), as `check`;
- **lessons used:** any earlier lesson or settled outcome you relied on, as `lessons_applied`.

For the day judgment itself, the expectation is what the day type predicts, for example "the session closes outside the initial range in the judged direction" for a trend day or "the session closes inside the initial range" for a range day, settled at the close.

When a run starts, settle the records whose settle-by time has passed, by checking the data, before planning (`entrusted_line` `settle` on a line). State each one plainly as met, not met or unknown, and use what was learned when you plan.

**Settle each entry plan by what the bars show.** For every planned entry, after the session, classify it from the closed one-minute bars as one of: not filled, stopped, target reached, or time exit. When the stop and the target fall in the same bar and finer bars are not available, record the order as unknown rather than guessing. The mix guides the next plan: mostly not filled means the limit was too far from the price that traded; mostly stopped means the entry was against the move or the stop sat inside normal noise. A change to the plan's numbers this suggests still goes through the backtest gate. (Adapted from aidalong/hk-intraday-trading, MIT-0.)

**Check that stronger signals do better.** When signals carry a strength (relative volume, distance from the anchor, a score), compare the settled outcomes of the stronger half with the weaker half once each half has at least 20 settled decisions. If the stronger half does not do better after costs, the strength is not telling you anything: stop ranking by it and say so in the lesson.

**Learn by day type and method.** After settling, when several settled decisions share a day type and method, write or update a short lesson that names both and what the settled outcomes showed, with the decisions it rests on (`entrusted_line` `learn` on a line). Do not write a lesson from one outcome. Read these lessons before choosing the next method (section 4). A lesson that would change a rule's thresholds or add a method goes through the backtest gate first.

## 12. Reporting to the owner

Say in passing which day judgment and method you used, and why you switched if you did. Report what was observed, not what was planned: fills, exits, cancels and profit and loss net of costs from the account. Keep planned, placed, filled and unknown apart. When nothing was traded, say what you wait for and what would make you act. Never claim an order was placed or filled without the broker's result.

**Proposing a rule or terms.** Before the owner confirms one, explain it as `portfolio-stewardship-method` section 11 says: why, how, what to expect (the tested range and a bad case in the owner's money, as past data), risks and costs, and what the owner decides. Never a list of fields to sign.
