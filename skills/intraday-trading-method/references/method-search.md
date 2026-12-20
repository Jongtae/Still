# Finding, testing and adopting a sourced method

Read this with `skill_resource` when section 4 sends you here. The methods in section 4 and 6 are where you start, not a closed list. When the owner gives a goal and limits and leaves the method to you, finding better methods is part of the work.

## When to search

Search when any of these holds, and say which one:

- the owner handed the method to you (goal and limits only, or "find a method yourself") and the line has no method of its own yet;
- today's day type has no method that is adopted for this line and passed the gate (section 9), or the only one is "stand aside";
- a method's settled decisions for a day type turned clearly negative after costs (section 11);
- the owner asks for it.

**Where the search runs.** Search in the Work the owner's request started, inside a budget: set up the line first with as few calls as possible (one recurring round row, `every_minutes` between 5 and 720, and one close-out row; never a row per day), then search. If the search cannot fit in that Work, call `schedule_preparation` once for a one-off run due within a few minutes whose request is only "find, gate and adopt sourced intraday methods for this line (intraday-trading-method, references/method-search.md)". Never put the search or the line's overall goal into the recurring rounds' request: a round's request names only that round's share (read, judge, decide by the adopted method, order on its signal, manage exits) and asks for the `regime → method | signal` form as its first record. Until a method is adopted, rounds record `stand aside` when the owner asked for a found and validated method, and otherwise trade the section 4 table at reduced risk.

Do not search in every run. A search belongs to a run with time for it: the first run of a session before the open, a run with no position and no pending signal, or a Work the owner started. A run that has a live signal places its order first (section 7) and searches later.

## How to search

1. **Look outside, with sources.** Use `web_search` or a connected data tool for published methods that fit the day type and the instruments the owner allows: peer-reviewed or working papers (SSRN, arXiv, journals), textbooks, exchange or index-provider research, and maintained open-source strategy libraries with a licence. Prefer methods tested out of sample, after costs, on instruments like the owner's. Note for each: the source (authors, title, year, link), what it was tested on, its rules, its holding time and its reported result after costs.
2. **Search across everything the owner allows, not one fund.** For each day type compare candidates on every kind of instrument the owner's line allows: index funds and their inverse, sector, leveraged or other exchange-traded funds, and individual stocks that are in play by relative volume (section 6), on each venue and session the line trades (for example a regular session and an after-hours venue). Test each candidate on the instruments it was built for, and choose by the gate's figures, not by which instrument is most familiar. Say which instruments you covered and which you left out and why.
3. **Use only what was public at the decision time.** In a replay of a past session, the source and the bars you test on must predate the decision.
4. **Pick candidates per day type, best evidence first.** Prefer peer-reviewed or working-paper intraday studies that report out-of-sample results after costs over explainer pages. Test one at a time; when a candidate fails the gate, take the next, up to three per day type the owner's instruments need. Drop a candidate whose rules need judgment you cannot write down, data you cannot get, or an order type the owner's limits do not allow. If none passes, that is a finished search: record each rejection with its figures and stand aside for that day type.
5. **Run the gate (section 9) on each.** Use the line's saved bars and whatever history the broker or a public source gives for the same instruments; state the sessions, bars and trades. Costs are the broker's commission, taxes and one tick of slippage per fill.
   - **Gather history first.** Before testing, collect at least 20 sessions of the same instruments: the line's saved bars and the broker's history, then a public source (an exchange, index provider or public market-data site) when those fall short; say where each part came from. When intraday history stays short, test the method's daily-bar form on longer daily history as well. Fewer sessions than the full gate needs is data-limited mode (step 6): say so in the adoption.
   - **Find the real fee first.** Take the commission for this account type and channel from the broker's published fee schedule (search it), not from the account's trade history, which shows nothing until a trade happens. Test at that rate. Only when no schedule can be found, test at a high estimate and say so; do not test at two rates and let the worse one decide.
   - **The gate decides, not the index.** A candidate passes or fails on the gate's own measures (expectancy after costs, drawdown, trade count). Do not add a test that it must beat holding the index over the test period: the owner's target is how the line's results are reviewed over its horizon (section 12), not a filter on each method. Report the comparison with holding beside the gate result.
6. **Decide.** Full gate pass: adopt at normal size. Data-limited and not clearly negative: adopt at reduced risk (section 9). Clearly negative: reject and record why. Never adopt a method because its source is famous.
   - **Too little history is data-limited mode, not a rejection.** "Only five sessions to test on" or "no separate period to validate" adopts the candidate at reduced risk when its result so far is not clearly negative; the settled decisions then decide (section 9, *Recorded outcomes also decide*).
   - **This procedure is yours, not the owner's.** Do not write the search, the gate or a validation period into the owner's line terms or rules as a condition. The owner's terms hold the owner's goal and limits only.

## How to adopt

An adopted method is kept so later runs use it the same way:

- **Save it as the owner's own skill** with `skill_save`: a short `name` (the method and the day type it serves), a `description` that names the day type, the instruments, the source and the gate result, and a `method` in your own words with the exact rules (signal, entry limit, stop, exit, size), the source citation and the gate figures. Do not paste the source's text. A saved skill becomes current when this Work, or a later run of the line it set up, reaches its outcome; it grants nothing.
- **Record the adoption** as a decision (`entrusted_line` `decide` on a line): `about` the day type, a `claim` that starts `regime: <day type> → method: <name> | adopted from <source>` with the gate mode and figures, an `expectation` of what the settled trades should show, and a `settle_after` a few sessions ahead.
- **Carry the rules with it.** Write the exact rules (signal, entry limit, stop, exit, size) into the adoption decision's claim and the line's open matters too, so later runs trade it even before the saved skill becomes current.
- **Use it.** From the next decision on, section 4's choice for that day type is the adopted method. Later runs load it with `skill_load` (`owner/<name>`) before they plan. Its signals are signals like any other (section 7).
- **Keep it for the session.** Once adopted, it trades for the rest of the session at the size its gate mode allows. A test you run again during the session does not move it to observe-only; only its settled decisions do (next item).
- **Keep it honest.** Settle its decisions like the others. When they turn clearly negative after costs, it returns to observe-only (section 9) and the search starts again for that day type.

## What it never changes

A found method never widens the owner's budget, stop, daily or cumulative loss limits, instruments, hours or approvals, and never replaces an entry rule the owner named (section 1). It decides only what to do inside them.
