# Regime-Aware Trend Pullback: systematic strategy research for prop-firm rules

This project designs, backtests and stress-tests a rules-based FX and gold trading strategy built for
prop-firm evaluation rules (FTMO-style: +10% target, −5% daily loss limit, −10% maximum loss).
The version that survives is then deployed as an MQL5 Expert Advisor for forward-testing on a demo account.

**Headline result.** The first version (v1) **lost money with statistical confidence** over 12 years of data.
Diagnosing *why* led to v2, which is **positive out-of-sample but not yet statistically significant**. It is
being forward-tested on a demo account rather than traded with real money.

![Cumulative R of v1 vs v2, 2015–2026](results/v1_vs_v2_cumulative_r.png)

## What this project covers

- **Data engineering.** A decoder for Dukascopy's LZMA-compressed `.bi5` candle files, and a converter for MetaTrader 5
  exports. The converter detects the broker's server clock ("New York close", UTC+2/UTC+3) and verifies it against an
  independent UTC source: median difference 0.2 pips over 48,671 overlapping hours.
- **Backtesting engine.** An event-driven Python backtester that mirrors TradingView's order rules: fills at the next
  bar's open, a pessimistic stop-before-target rule when both are hit in the same bar, and spread plus commission on
  every trade.
- **Prop-firm risk layer.** Daily and total loss guards, a "headroom" rule that blocks any trade whose full stop-out could
  breach a limit, and a **challenge simulator** that starts a fresh evaluation every month to estimate pass and fail rates.
- **Research discipline.** In-sample 2015–2021 and out-of-sample 2022–2026. Variants and the selection rule were fixed
  before looking at results, and every result reports t-statistics on per-trade R multiples.
- **Deployment.** A Pine Script v6 strategy for TradingView (v1) and an MQL5 Expert Advisor for MetaTrader 5 (v2), with
  the same rules and risk guards as the research code.

## The strategy idea

1. **Read the room (daily regime).** BULL if the close is above its 200-day SMA *and* the 6-month return is positive;
   BEAR is the mirror image; anything else means no new trades.
2. **Enter on pullbacks** in the regime's direction only: price dips to the 20 EMA, then closes back through it above the
   prior bar's high (below its low for shorts).
3. **Risk** a fixed percentage per trade, with the position sized by ATR.

## Results

1-hour data for EURUSD, GBPUSD, USDJPY and XAUUSD, January 2015 to November 2026, with spread and commission included.
"R" is profit divided by the amount risked on the trade.

| Version | Trades | Avg R / trade | t-stat | Verdict |
|---|---:|---:|---:|---|
| **v1**: 1H entries, stop 1.5 × 1H ATR, 2R target | 1,931 | −0.07 | −2.46 | Loses money; statistically clear |
| Textbook daily trend (Donchian 20/10 + SMA200) | 287 | −0.03 | −0.39 | No edge on these markets |
| **v2**, in-sample 2015–2021 (selected variant) | 420 | +0.03 | 0.31 | Marginal |
| **v2**, out-of-sample 2022–2026 | 362 | **+0.08** | 0.66 | Positive, not yet significant |

v2 by market, out-of-sample (R per trade): XAUUSD +0.79, USDJPY +0.05, EURUSD −0.09, GBPUSD −0.29.

Challenge simulator for v2 at 1% risk, with a new challenge started every month from 2022: **30 passed, 21 failed**,
8 unfinished after a year.

## What the data showed

1. **The regime filter was right; the exits were wrong.** In 2022 the filter classified EURUSD as a bear market with zero
   bullish hours. v1 still lost because its 1-hour stops were only about 31% of a normal day's range, so ordinary bounces
   inside the trend stopped trades out.
2. **Fixing the exits changed the result's sign.** v2 uses 4-hour entries, a stop of 1 × daily ATR and a trailing exit
   (best close − 2.5 × daily ATR). That took the same idea from −0.07R to +0.08R per trade on data it had never seen.
3. **The edge is concentrated, which is a warning.** Most of v2's out-of-sample profit came in 2022 and from gold, while
   GBPUSD lost in every version tested. One market's bull run is not proof of skill.
4. **Breadth beats tuning.** With about 30–40 trades per market per year, confirming a 0.1R edge takes roughly 500 or more
   trades. Adding markets (indices, commodities) is a better next step than adjusting parameters.

## Repository layout

```
src/
  regime_pullback.py    v1 rules + event-driven backtester + challenge logic
  research.py           costs, statistics, component tests, portfolio challenge simulator
  v2_daily_trend.py     textbook daily trend benchmark (Donchian 20/10 + SMA200)
  v2_research.py        v2 engine (daily regime, 4H entries, daily-ATR stops, trailing exits)
  convert_mt5.py        MT5 "Export Bars" -> clean UTC CSV, with clock verification
  decode_dukascopy.py   Dukascopy .bi5 (LZMA) hourly candles -> CSV
mt5/RATP_v2.mq5         MetaTrader 5 Expert Advisor (v2) for demo forward-testing
tradingview/ratp_v1.pine  TradingView strategy (v1)
results/                derived statistics and charts (no raw price data)
RULEBOOK.md             plain-English rules, settings and setup notes
data/README.md          how to get the price data
```

## Reproducing the results

```bash
pip install -r requirements.txt
# 1. export 1-hour bars from MT5 into data/raw/ (see data/README.md)
python3 src/convert_mt5.py data/raw/*.csv --out data/clean
# 2. v1 baseline, component tests and challenge simulator (in-sample ends 2021-12-31)
python3 src/research.py data/clean 2021-12-31
# 3. daily trend benchmark
python3 src/v2_daily_trend.py data/clean
# 4. v2: compare variants on 2015-2021, then one out-of-sample check of the chosen variant
python3 src/v2_research.py data/clean select
python3 src/v2_research.py data/clean C
```

## Limitations

- Four markets is a narrow universe, and every v2 t-statistic is below 1.
- Costs are estimates (about 0.3 pip spread plus $5 per lot commission on FX). Swap and overnight financing are not modelled.
- The challenge simulator books each trade's result on its exit day, so it understates intraday drawdowns.
- Hourly bars cannot show which of stop or target was hit first within a bar; the backtester assumes the stop (pessimistic).

---
Built with AI-assisted development (Anthropic's Claude). Research and educational use only; not financial advice.
