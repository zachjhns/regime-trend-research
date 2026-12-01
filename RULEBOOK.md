# Regime-Aware Trend Pullback (RATP) v1

A rules-based strategy for prop-firm challenges (FTMO 2-Step defaults). It
uses no news: everything comes from price. Each day it decides which market
"room" it is in, and on the 1-hour chart it only takes pullback entries in
that direction.

## The rulebook

### 1. Read the room (daily chart, yesterday's finished candle)
| Regime | Condition | What we do |
|---|---|---|
| BULL TREND | close > 200 EMA, 6-month return > 0, ADX >= 20 | longs only |
| BEAR TREND | close < 200 EMA, 6-month return < 0, ADX >= 20 | shorts only |
| RANGE | anything else (mixed signals or ADX < 20) | no trades |
| HIGH VOL | daily ATR(14) / ATR(100) >= 1.4 | half position size |
| SHOCK | that ratio >= 2.0 (crash or panic) | stand aside |

Why this works: trend following ("time-series momentum") is one of the most
documented effects in markets, including currencies. The 200 EMA plus
6-month return is the classic way to define the trend. ADX and the volatility
ratio keep you out of choppy ranges and panic markets, which is where trend
systems lose the most.

### 2. Entry (1-hour chart, 2pm-1am Singapore time)
**LONG** (BULL regime only):
1. 20 EMA is above the 50 EMA, and price is above the 50 EMA.
2. Price has pulled back to touch the 20 EMA within the last 5 bars.
3. A green candle closes back above the 20 EMA **and** above the previous candle's high.
4. That close is no more than 1 ATR above the 20 EMA (don't chase).

**SHORT** (BEAR regime only): the mirror image.

### 3. Exits and risk
- **Risk:** 0.5% of equity per trade (half that in HIGH VOL). Position size = risk ÷ (1.5 × ATR).
- **Stop:** 1.5 × ATR. **Target:** 2R (3 × ATR).
- **Breakeven:** once the trade is +1R, move the stop to the entry price.
- **Regime flip:** if the daily regime flips against the trade, close it.
- **Weekend:** be flat by Friday 19:00 UTC (3am Saturday in Singapore).

### 4. Prop-firm guards
| Guard | Default | FTMO limit |
|---|---|---|
| Daily loss: stop for the day | -2% | -5% |
| Total loss: stop completely | -8% | -10% |
| Headroom: skip a trade if a full loss would cross either guard | on | — |
| Max new trades per day | 3 | — |
| Stop at profit target | +10% | +10% (Phase 1) |

## Files
- `tradingview/ratp_v1.pine`: TradingView strategy (Pine Script v6). It shows the regime background, the signals and a status panel, and sends alerts.
- `src/regime_pullback.py`: Python version of the same rules, with a challenge simulator.

## How to use it in TradingView
1. Open Pine Editor, paste `tradingview/ratp_v1.pine`, then click "Add to chart".
2. Use a **1-hour** chart of EURUSD, GBPUSD, USDJPY or XAUUSD.
3. Open "Strategy Tester" to see the backtest. Set realistic costs in the
   settings: spread is about 1-2 pips on majors and 20-30 cents on gold.
4. Create an alert ("Any alert() function call") to get a phone
   notification on every signal. Then **you** check the chart and place the trade.

## How to use the Python version
Export 1H data from TradingView (chart menu, then "Export chart data"). You need 1.5+ years.

```
python3 src/regime_pullback.py EURUSD_1H.csv --pnl usd_quote --cost 0.00008
python3 src/regime_pullback.py USDJPY_1H.csv --pnl usd_base  --cost 0.012
python3 src/regime_pullback.py XAUUSD_1H.csv --pnl usd_quote --cost 0.25 --risk 0.75
```
It prints a full-history backtest and a **challenge simulator**: it starts
a fresh $10K challenge every month and reports how many passed, how many
failed, and the median number of days to pass.

## What to check before you trust it
- **Trade count:** at least 30 trades, preferably 100+. Fewer than that is noise.
- **Expectancy:** average R above about +0.15R after costs.
- **Several markets:** it should work on at least 2-3 instruments, not just one.
- **Out-of-sample:** tune it on 2022-2024, then check 2025-2026 *without*
  changing anything. If it only works on the period you tuned it on, it's curve-fit.
- **Losing streaks:** the longest losing streak at your risk % must stay well
  inside the 2% daily and 8% total guards.

## v2 (Nov 29 2026): what changed after 12 years of testing
Testing v1 on 2015–2026 MT5 data (EURUSD, GBPUSD, USDJPY, XAUUSD, with costs) showed it **loses money**
(1,931 trades, −0.07R per trade, t = −2.46). The regime filter was right, but the stops were too tight:
1-hour stops were about 31% of a normal day's range, so normal bounces knocked trades out.

v2 keeps the regime filter and fixes the exits (files `src/v2_research.py`, `mt5/RATP_v2.mq5`):
- Regime from the previous daily bar: close vs 200-day SMA plus 6-month momentum (no ADX).
- Entries on **4-hour** pullbacks to the 20 EMA, in the regime's direction only.
- Stop = **1 × daily ATR(20)**; **trailing stop** = best 4H close − 2.5 × daily ATR; exit if the regime flips.
- Trades are held overnight and over weekends (median about 8 days).

Results (costs included), variant chosen on 2015–2021 only and then checked once on 2022–2026:
- 2015–2021: +0.03R per trade (420 trades). 2022–2026: +0.08R per trade (362 trades, t = 0.66).
- Almost all the profit is gold (+0.79R per trade out-of-sample); EURUSD and GBPUSD lost.
- Simulated challenges starting each month from 2022, at 1% risk: 30 passed, 21 failed, 8 unfinished.
- **Verdict: better than v1, still unproven.** Forward-test it on a free trial before risking a fee.

### Running RATP_v2 on the FundingPips free trial (you switch it on; it trades the demo account)
1. In MT5 logged into the trial, click **IDE** (MetaEditor) → File → New → Expert Advisor (template) →
   name it `RATP_v2` → Finish. Select all the template text and replace it with the contents of `RATP_v2.mq5`.
2. Press **Compile** (F7). It should say "0 errors". If not, double-click the first error to jump to the line it points to.
3. Back in MT5: open charts for XAUUSD, USDJPY and EURUSD. From the Navigator (Expert Advisors), drag
   RATP_v2 onto each chart. In its settings set *Starting balance* = 50000, *Risk per trade* = 0.5.
4. Turn on the **Algo Trading** button in the toolbar. Each chart shows the regime and status in the top-left.
5. MT5 must stay open (and the Mac awake) for the EA to trade. Check the Journal / Experts tab for its log.
Paid challenges have their own EA rules; check them before using any EA on a paid account.

## Honest limitations
- Trend systems win less than half their trades. They make money on a few big
  winners, so expect losing streaks of 8-12 trades.
- At 0.5% risk you need about +20R to pass Phase 1. That can take weeks or
  months, but FTMO has no time limit. Raising risk to 1% speeds it up and
  doubles every loss.
- TradingView's daily candle for forex closes at 5pm New York time, while the
  Python version uses UTC midnight. Regimes can differ by a few hours.
- Nothing here guarantees future results. Run it on FTMO's free trial before
  paying for a challenge.
