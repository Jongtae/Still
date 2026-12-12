# What the replays showed

Aggregate results behind section 11 of the method. Each is **local deterministic** evidence: recorded broker minute and daily bars of exchange-traded funds on one exchange, replayed with fills at the next bar's open one tick against the trade and with commission and taxes. None is evidence of live returns, and the long history replayed was a period in which equity markets rose strongly. Use them as reasons for the method's defaults, not as expected results, and replay the owner's own instruments in the line's research workspace before relying on any of them.

## Intraday rules

- **Sample:** 248 sessions of minute bars; 84 intraday rules; one pair of index funds on each of two broad indices of the exchange.
- **Result:** 0 of 84 rules beat costs on the first pair, and 1 of 84 on the second.
- **Decision latency:** removing the delay between a closed bar and the decision changed results little, except for breakout rules, which depend on acting at the break.
- **Lesson:** fixed intraday rules on index funds are not a core strategy. They belong in a small, recorded exploration budget.

## Picking each instrument's best rule

- **Sample:** 38 funds; rolling selection of the best (fund, rule) pairs on a training window, traded in the next window; 129 out-of-sample sessions.
- **Result:** a total loss over the out-of-sample sessions, with 41% of days up. Of 56 selected (fund, rule) pairs, 20 were positive in the next window. The correlation between a pair's training and test results was 0.14.
- **Lesson:** past winners did not persist. Prefer one rule across instruments, and count every pair searched (selection bias).

## Daily trend

- **Sample:** 8 funds, daily bars over about ten years, split into two halves; trading only when the signal changes.
- **Result:** lookbacks of 20 sessions or more gave a median Sharpe ratio of about 0.55 to 0.69 in both halves. A 5-session lookback was weak.
- **Volatility:** volatility targeting or a volatility filter kept returns similar and cut the maximum drawdown, for example from −36% to −30% (sizing) and from −42% to −21% (filter).
- **Lesson:** the core layer is daily trend with a lookback of 20 sessions or more, sized by volatility.

## Targets as risk

- **Sample:** mixes of 6 funds, daily bars over about nine years.
- **Result:** a conservative mix returned about 9% a year with a −18% maximum drawdown. Mixes averaging 20–24% a year had maximum drawdowns of −50% to −65%, a losing year about one year in five, and a 35–48% chance that any given year reached 20%.
- **Lesson:** a target return is a choice of risk. Show the risk a target implies before the owner confirms it.

## Behaviour seen in live runs

- **Sample:** one live session of an entrusted trading line (81 decisions).
- **Result:** an entry gate that needed 4–5 conditions at once left the line in cash for 56 of 81 decisions, holding a position for about 3% of the session. Same-time volume multiples were used as an entry gate. Reward-to-risk measured to the nearest resistance blocked entries on low-priced funds whose price moves mostly in single ticks.
- **Lesson:** filters set the size, not a refusal; relative volume picks candidates only; cost is checked against the expected move over the holding time.
