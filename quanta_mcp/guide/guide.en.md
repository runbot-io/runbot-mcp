<!-- runbot-mcp method guide, English. Served by the free tool quanta_guide; the legal notice
     (quanta_mcp/legal/notice.en.md) is put at its head when served. Rules (tests pin them): every line of a
     section starts "- Suggested:" or "- Engine fact:"; no indicator is named; every "Engine fact" line is
     checked against the engine constant it states, by a test on the engine side. -->
# Method guide for agents using Runbot

This guide is optional: these are suggestions to help, nothing in it is mandatory and nothing in it is a
promise of results. A "Suggested" line is method; an "Engine fact" line is how the engine works. It names no
indicator: which ones to use is the user's choice. The legal notice of this service (`quanta_legal`) applies
to all of it.

<!-- section: build -->
## Build a strategy

- Suggested: combine 2 to 3 indicators from different families in one strategy; it widens what a search can find.
- Suggested: run about 3 backtests to settle the fundamentals (the indicators and their triggers), then a short optimization. A backtest does not need to be positive before you optimize: making it positive is what the optimizer is for.
- Suggested: start with a 5-minute optimization (15 minutes when the strategy has many indicators and rules, for example more than 3 indicators and 6 triggers).
- Suggested: if the result is negative or weak, revise the fundamentals (add, remove or change rules and triggers), then run another 5-minute or 15-minute optimization.
- Suggested: when the fundamentals hold, or the result is already decent, run a 60-minute optimization to push the strategy further; it helps most when the strategy already has several indicators and triggers.
- Engine fact: an optimization runs for 2, 5, 15 or 60 minutes (duration_secs 120, 300, 900 or 3600).
- Suggested: run what-if backtests around the parameters you keep: the neighbours should stay good (a plateau); when only the exact values work, the result is probably over-fitted.
- Suggested: test the triggers of an indicator one at a time on a fixed core, not only the first one.
- Suggested: use the signal logic as a lever: majority or unanimity, the number of signals required, and stop vetoes as regime filters.
- Suggested: on short contracts, try computing the indicators early (an offset before the candle closes).
- Suggested: try risky ideas on working copies and carry over what works; give each copy a new name so it is never mistaken for the original.

<!-- section: validate -->
## Validate

- Suggested: keep a training period and a hidden period right after it; build and optimize on the training period only, and end every optimization before the hidden period starts.
- Suggested: on perpetuals, train on 275 days and keep the next 90 days hidden; on Polymarket and GLGL, train on 60 days and keep the next 15 days hidden (the split Runbot uses for its own searches).
- Suggested: read the hidden period at most 3 times per candidate and note what changed between two reads; every extra read weakens the test, because the candidate gets partly fitted to it.
- Suggested: check both halves of the training period: a strategy that earns in one half only is fragile.
- Suggested: reference points, softer than an expert's: a return to drawdown ratio around 5, no negative month, a PnL curve as straight as possible.
- Suggested: aim for at least 200 trades a month on Polymarket and at least 200 bets a month on GLGL (there the unit is the settled bet); at a similar ratio prefer the variant that trades more.
- Suggested: count a candidate as holding up when its pace on the hidden period (PnL per day) reaches at least 25 % of its training pace; when they differ, propose both the biggest PnL on the hidden period and the best pace, and let the user choose.
<!-- Pending legal review (#3389 Q10): the next line was softened from the original (no advice to raise the stake). -->
- Suggested: compare candidates on return per unit of drawdown rather than on annual return (APR) alone, and explain that ratio to the user: return and drawdown both scale linearly with the stake, so the ratio does not depend on it. The stake is the user's decision: a larger stake raises the return and the drawdown together and, on leveraged perpetuals, the risk of liquidation. Show the APR at the user's current stake.

<!-- section: report -->
## Bank and report

- Suggested: bank a candidate as a frozen copy that is never edited again, named with its training and hidden-period stats.
- Suggested: deliver each banked strategy with its PnL curve and what the user needs to find it again (its name and id).
- Suggested: notify the user as soon as a candidate passes the hidden period, with its name and id, its stats, its correlation with the strategies already banked (from their daily PnL) and its PnL curve.
- Suggested: present every number as a result on past data, never as a forecast.

<!-- section: expeditions account -->
## Expeditions

- Suggested: an Expedition runs this method for the user end to end (scouts, rounds, a sealed hidden period); launch one when the user wants the whole search done for them.
- Engine fact: an Expedition on perpetuals trains on 275 days and keeps the next 90 days hidden (at least 60).
- Engine fact: an Expedition on Polymarket or GLGL trains on 60 days and keeps the next 15 days hidden.
- Engine fact: on perpetuals, an Expedition's judge asks for at least 30 trades in each half of the training period and 20 on the hidden period.
- Engine fact: on Polymarket, an Expedition's judge asks for at least 60 trades on 5-minute contracts and 30 on 15-minute contracts, in each half of the training period and on the hidden period.
- Engine fact: on GLGL, an Expedition's judge asks for at least 300 settled bets in each half of the training period and 300 on the hidden period.
