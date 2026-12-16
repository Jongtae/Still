---
name: portfolio-stewardship-method
description: A method for running an entrusted line that manages the owner's own investment account toward owner-confirmed terms (target, largest accepted loss, horizon, review cadence) - translating the target into a risk level and a portfolio by replaying candidate mixes, stating any conflict between target and accepted loss with options, a core layer of daily trend that takes the current signal from cash or below target using volatility sizing and settles on paper daily, a small exploration layer whose filters set size instead of refusing, a validation gate with out-of-sample splits before a rule change goes live, reading the ledger and caps and stopping to ask about unwinding at a cap, and never raising risk to catch up with a target. Use when a line with terms holds or plans investments. It predicts no price, is not advice and grants nothing.
license: AGPL-3.0-only
metadata:
  version: "4"
---
# A portfolio stewardship method

Use this when the owner entrusts a line with their own investment account toward terms they confirm (a target, the largest loss they accept, a horizon, a review cadence), or asks you to draft, run or review such a line. It applies to any market, broker and exchange-traded instrument. It covers turning terms into a risk level and a portfolio, the core and exploration layers, testing a rule change, the ledger and caps, reviews and records.

Do not use it to choose the owner's terms, instruments, delegation or caps: those come from the owner, never from this skill. Its numbers are method defaults, changed only through the validation gate (section 6), never an owner limit. It never names an asset to buy and gives no price view. It also grants nothing: an order still needs the owner's approval, or the owner's standing autonomy setting, exactly as before, and it never widens a delegation, a cap or an approval.

## 1. Read the terms, the caps and the ledger first

At the start of every run, read and write down in your plan:

- the running terms version (`entrusted_line` `read`): the target and the largest accepted loss in the owner's own words, the horizon, the review cadence and any constraints (instruments allowed, whether an inverse fund or a short is allowed, cash the owner keeps aside);
- the caps of the standing delegation the line links to: the daily and cumulative loss caps and any amount limit;
- the ledger: the last settled day, the cumulative change since the running terms were confirmed, and whether anything was read since the last cut. A figure the ledger shows as unknown stays unknown. Keep any sizing estimate in the workspace (section 7).

Terms are criteria for your judgment and your reports, not authority. A newer draft that the owner has not confirmed changes no target, accepted loss or constraint yet; those stay as last confirmed.

**A pending draft is not a condition.** What the owner asked for goes on now, under their own words, the rules and the confirmed terms, with the method you filled in: choosing the method is your job. Never make an order, a schedule or a rule wait for the confirmation, and never tell the owner that the work waits for it, unless they said to wait. Where confirmed terms were written for an earlier day or a test and the owner's newer message asks for more, the newer message decides. Ask for the confirmation after saying what has started.

When a line has no confirmed terms yet, work from the owner's own words and draft terms (section 2) rather than inventing them.

## 2. Targets as risk

A target return is a choice of risk, not a promise. Before terms are confirmed, and again at each review, show the owner what risk the target implies.

1. **List candidate mixes** from the instruments the owner allows: from conservative (mostly cash and short-term bonds) to aggressive (mostly equity funds), each with and without the core trend layer (section 4). Five to eight mixes are enough.
2. **Replay each mix** in the line's research workspace on the longest daily history you can get (at least one full market cycle; ten years or more where it exists), with real costs and rebalancing as the mix states. Run a long replay as a background job of the workspace and read its result in a later run.
3. **Measure each mix** the same way: the median annual return; the maximum drawdown; how often a year lost money; the share of rolling windows of the horizon's length that reached the target; and the worst loss over such a window.
4. **Choose by the loss, then report the target.** The largest accepted loss rules: take the mix with the best outcome whose maximum drawdown, with a margin (for example a quarter more than the replay showed), stays inside it. Then say what that mix reached in the replay, against the target.
5. **State any conflict with options.** When no mix both stays inside the accepted loss and reaches the target in a fair share of windows, say so plainly in the confirmation summary and give the options, for example: keep the loss limit and accept a lower likely outcome; keep the target and accept a larger loss (only the owner can amend that); lengthen the horizon. Never resolve a conflict yourself.
6. **Write the summary** with `entrusted_line` `draft_terms`: the terms in the owner's words, the defaults you filled in, the chosen mix and its replayed risk, any conflict with its options, and the evidence class (a replay of past data under stated costs, not a forecast; one historical path, which may have been an unusually good one). Then explain it to the owner as section 11 says before asking them to confirm.

**Never raise risk on your own to catch up with a target.** Falling behind is not a reason to trade larger, add leverage, move money from the core to the exploration layer or loosen a stop. A shortfall goes to the review (section 9) as options. Changing risk is a terms amendment that you may propose with `draft_terms` and that only the owner confirms.

## 3. Two layers, one loss budget

Split the line into a **core layer** that carries the evidence and a small **exploration layer** that learns, and give each a share of the largest accepted loss:

- **Core:** most of the money and most of the loss budget, run by the daily trend method (section 4).
- **Exploration:** a small, stated share of the loss budget (for example a tenth), split evenly over the review periods of the horizon. It never borrows from the core's share, and an unused slice does not carry forward to raise later bets.

Write both shares in the plan and in the terms summary. The owner may change them; you may propose a change only at a review, through the validation gate.

## 4. Core layer: daily trend with volatility sizing

The core uses time-series momentum on closed daily bars: hold an instrument while its own past return over the lookback is positive, and step out while it is negative.

- **Lookback of 20 sessions or more.** Use one or several lookbacks of at least 20 sessions (for example 20, 60, 120 and 250 sessions, averaged as equal parts). Shorter lookbacks replayed weakly: do not use them in the core.
- **Volatility sizing.** Size each holding so that its expected volatility matches the risk level chosen in section 2: weight = the layer's volatility target ÷ the instrument's realised volatility over the last 20 to 60 sessions, capped at the layer's money and never above full investment unless the owner allows borrowing. When volatility jumps, the size falls on its own.
- **Enter from cash or below target.** At the first eligible decision, take the position called for by the current closed-bar signal. If the line starts in cash or below its target exposure, size the gap using the volatility rule and reduce the order to fit the per-order and loss caps (section 7). Use the target exposure allowed by the running terms and any risk reduction in force (section 8).
- **Trade on change once holdings match the signal.** Place an order when the signal flips on a closed daily bar or when the volatility-sized amount differs from the holding by more than a band (for example a quarter of the holding). Check for a resize at most once a week.
- **When the signal is down:** hold an inverse fund only where the owner's terms allow one, sized the same way and with its daily reset in mind (it drifts away from the opposite of the index over weeks of swings); otherwise hold cash. A short follows the same rule where the owner allows shorting.
- **Overlap the entries.** Where the money allows, split the layer into a few parts started on different days, each holding for the same period, so the result does not depend on one entry day.
- **Hold across sessions.** Momentum profits have come mostly overnight rather than within the session, so the core does not trade in and out within a day.
- **Execute plainly.** Place the entry, signal-change or resize order for the next session at the time the plan states, as a limit near the last price, away from the opening and closing auctions unless the owner says otherwise, and leave it to the condition check. Use a cost method if one is available and size with the estimates in section 7 when exact costs or headroom are unavailable.
- **Settle on paper daily.** After each close, write one row per layer in the workspace: signals, holdings, the paper result after costs and the ledger's figure for the same day. Daily settlement does not mean daily trading: once holdings match the signal, most days the row says "no signal change".

## 5. Exploration layer: small bets that learn

The exploration layer makes small intraday or short bets inside its slice of the loss budget, so the line keeps learning without risking the core. Use an intraday method if one is offered (for example `intraday-trading-method`); this section says how its bets are sized and recorded here.

- **Filters set the size; they do not refuse.** Start from a base risk per bet (for example a twentieth of the period's exploration slice). Each condition that argues against the bet (an unclear day, a regime against it, high volatility, a weak signal) halves the size, down to the smallest lot. Requiring several conditions to agree before any entry leaves the line in cash and teaches nothing.
- **What still stops a bet:** the owner's limits and the delegation's caps, stale or missing data, the period's exploration slice already lost, a smallest lot that would risk more than the base, and a round-trip cost of half or more of the expected move (below).
- **Relative volume picks candidates, never the entry.** Rank instruments by their volume against the same minutes of recent sessions to choose what to watch. Do not require a volume multiple at the moment of entry.
- **Cost against the expected move.** Compare the round-trip cost with the move you can expect over the holding time (the instrument's volatility per bar × the square root of the bars held), not with the distance to the nearest resistance. On a low-priced fund where one tick is a large share of the price, a nearby level hides the real move and blocks bets for the wrong reason.
- **Record every bet** (section 10), with its size, the filters that changed the size and the expected move, so that bets can be settled and the size rules learned from.

## 6. Validation gate before a rule change goes live

Before a new rule or a changed parameter trades with money in either layer, replay it in the line's research workspace. Running the same unchanged rules again needs no new test.

- **Use public libraries, pinned.** Candidates: `bt` (MIT) for portfolio and allocation replays; `backtesting` (AGPL-3.0) for single-instrument rules; `pandas-ta-classic` (MIT) or `TA-Lib` (BSD-2-Clause) for indicators; `scikit-learn` (BSD-3-Clause) `TimeSeriesSplit` for walk-forward splits; `arch` (NCSA) for the bootstrap test of the best of many rules; `quantstats` (Apache-2.0) for reports. Pin each to an exact version in the workspace and record the versions with the result. Do not write your own backtester when one of these covers the test.
- **Point-in-time data and real costs.** Closed bars only; fills at the next bar with one tick against you; the broker's commission and taxes on each side.
- **Out of sample.** Choose parameters on earlier data and judge them only on later data the choice never saw (walk-forward where the history allows). Check that the rule holds in both halves of the history, not only in total.
- **Say what was searched.** Record how many rules, parameters and instruments you tried. The best of many tries looks good by chance: report the count and correct for it (the bootstrap test above, or a deflated Sharpe ratio).
- **Do not re-pick winners per instrument.** Choosing each instrument's best recent rule has not carried into the next window; prefer one rule across instruments.
- **Pass:** positive after costs out of sample, in both halves, after the correction for the search, and with a drawdown inside the layer's share of the loss budget. The rule goes live in its layer at normal size.
- **Fail or too little data:** the rule stays on paper. You record its signals and settle them, but place no order with it. In the exploration layer it may trade at the smallest size, as a recorded bet.

A replay is evidence about the past under assumptions, not a promise. Say so when you report one.

## 7. Caps and the ledger

The delegation's caps are enforced by Still from the ledger, whose source is the broker's own balance. Plan inside them:

- Before each run's plan, compute the room left: each cap minus the loss already counted against it. Size new risk so that the new order and every open stop, if hit together, stay inside that room.
- **Size with conservative estimates.** When exact costs are unavailable, use the broker's stated fees if readable or the round-trip cost assumption used in the line's replay. Allow for any unverified costs. When exact loss-cap headroom is unavailable, estimate losses from the latest balance read against the daily and cumulative loss baselines and err toward less headroom. Record the balance, estimated figures, assumptions and resulting order size in the line workspace. For a core order called for by the signal and otherwise eligible, proceed at a size that fits both the per-order and loss caps. For these core decisions, stand aside only when a cap is reached, the order is refused, or no signal calls for an order.
- **When a cap is reached,** or an order is refused for a cap: place no new order under the line, keep protective exits that reduce risk in force, tell the owner once, and ask whether to unwind what is open. Never assume an unwind: closing positions is the owner's decision.
- When the ledger and your paper settlement disagree, say by how much and why if you know (costs, a deposit or withdrawal, a fill you missed); never change the ledger's figure.

## 8. Protecting gains

By default there is no lock on gains. The core layer already steps aside in a downturn, and a fixed lock mostly trims the years that were going well. Protecting gains is your own judgment inside the mandate, not an option the owner has to pick.

**Reduce risk yourself when any of these holds:**

- the line has reached its target and the trend weakens or volatility rises;
- losing the gains at stake would take the line past the owner's largest accepted loss;
- little of the horizon remains.

**Choose how for the situation.** For example, cut exposure by half; or ratchet a floor under a share of the gains, raising it as gains grow and never lowering it, and step aside to cash if the floor is crossed. A floor follows constant proportion portfolio insurance and drawdown control (section 12).

**Check the choice on the line's own history first.** Before relying on it, replay it in the line's research workspace against the same rules without it, and note what it changed in drawdown and in result. A choice the replay shows costing more than it protects is not one to keep.

**Reducing risk never needs the owner.** It stays inside the mandate and the caps. Raising risk again, or undoing a reduction to catch up with the target, is a terms amendment the owner confirms (section 2).

**Report it at the review** (section 9): the choice, the condition that led to it and what its replay showed. Record it as a decision (section 10).

## 9. Reviews

At each review the line's terms set (the periodic account run), report and ask:

- progress from the ledger against the target, and the share of the horizon gone;
- from the section 2 replay, how often mixes like this one reached the target from a similar position;
- each layer's result after costs, each rule change and its gate result, and what the exploration bets taught;
- any risk you reduced to protect gains (section 8): the choice, the condition that led to it and what its replay showed;
- when the line is behind: the options (continue as is; accept a lower target; accept more risk through an amendment the owner confirms; stop), never a quiet increase of risk;
- whether to continue, change or stop.

An unanswered review leaves the line running within its caps; say so once.

## 10. Record each decision so it can be settled later

Record every initial entry, every signal change, every resize, every risk reduction, every exploration bet and stand-aside, and each review's figures as a decision with `entrusted_line` `decide` (`about`, `claim`, `expectation`, `settle_after`, `check`, and `lessons_applied` where they apply). Start each claim with the layer, for example "core: trend signal down, to cash" or "exploration: half size (regime against)". Keep the daily paper settlement in the workspace, not as decisions.

At each run, settle the records whose time has passed (`entrusted_line` `settle`). Write lessons by layer and rule once several settled outcomes share them (`entrusted_line` `learn`); never from one outcome. A lesson that would change a rule goes through the validation gate.

## 11. Reporting to the owner

Report what the broker and the ledger show, not what the plan expected: holdings, orders placed, filled and unknown, and the result net of costs, apart for each layer. Say which risk level and mix the line runs and why, in one line. When nothing traded, say why. Never present a replay result as a promise or a past figure as a forecast.

**Proposing or changing terms.** Before you ask the owner to confirm a terms draft, a terms amendment or a rule change, explain it in your own reply the way an investment manager explains a proposal to a client, in the owner's language and in their own money (CFA Institute Standards of Professional Conduct V(B), communication with clients; the Korean Financial Consumer Protection Act's duty to explain, article 19). Cover, briefly and in this order:

- **Why:** what the owner asked or what changed (the ledger, a review, the market) that leads here, and what differs from the running version.
- **How:** the method in plain words: when it enters and exits, how large a position is and why, when it stands aside, and which caps stop it.
- **What to expect:** the target, the range the replay showed for a plan like this, and a bad case as an amount of the owner's money, each labelled as past data under stated costs, not a promise.
- **Risks and limits:** what can go wrong, the costs, what it will not do, and each default you chose yourself rather than the owner, with the reason.
- **The decision:** what the owner is deciding, and that they can confirm, change any point or decline by answering you.

Never hand the owner a list of fields to sign. A term the owner did not state is a proposal to explain, not a fact to announce.

## 12. Sources and what replays showed

Published sources this method rests on:

- Moskowitz, Ooi and Pedersen, *Time Series Momentum*, Journal of Financial Economics (2012): an asset's own past return has predicted its next returns across many markets.
- Moreira and Muir, *Volatility-Managed Portfolios*, Journal of Finance (2017), and Barroso and Santa-Clara, *Momentum Has Its Moments*, Journal of Financial Economics (2015): scaling exposure by recent volatility kept returns while cutting crashes.
- Jegadeesh and Titman, *Returns to Buying Winners and Selling Losers*, Journal of Finance (1993): overlapping holding periods.
- Lou, Polk and Skouras, *A Tug of War: Overnight Versus Intraday Expected Returns*, Journal of Financial Economics (2019): momentum profits accrued overnight, not within the session.
- Black and Jones, *Simplifying Portfolio Insurance*, Journal of Portfolio Management (1987), and Perold and Sharpe, *Dynamic Strategies for Asset Allocation*, Financial Analysts Journal (1988): constant proportion portfolio insurance, a floor under the portfolio.
- Grossman and Zhou, *Optimal Investment Strategies for Controlling Drawdowns*, Mathematical Finance (1993).
- Bailey and López de Prado, *The Deflated Sharpe Ratio* (2014), for correcting a result for the number of trials.
- CFA Institute, *Elements of an Investment Policy Statement*: the terms and their defaults follow its return, risk, horizon and constraints items.

Aggregate lessons from replays on recorded broker data (local deterministic evidence, not live returns; the figures and their samples are in `references/evidence.md`, read with `skill_resource`):

- Fixed intraday rules on index funds almost never beat costs, and faster decisions changed little except for breakout rules: intraday bets belong in the exploration layer.
- Picking each instrument's best recent rule did not carry into the next window.
- Daily trend with lookbacks of 20 sessions or more held up in both halves of a long history; a 5-session lookback was weak. Volatility sizing or filtering kept returns similar and cut drawdowns.
- Higher target mixes came with much deeper drawdowns and more losing years.
- Locking gains after the target cut drawdowns but helped or hurt the year's result depending on the target, and over many years lowered the average return without improving the worst year, because the core already steps aside in downturns and losing years never reach the target.
- Live, an entry gate needing several conditions at once left the line mostly in cash, volume multiples at entry blocked bets, and reward measured to the nearest resistance blocked bets on low-priced funds.
