# Regime-Aware Trading Strategies Under Prop-Firm Rules

Systematic research into whether a rules-based strategy, built only from public price data, can pass a prop-firm
evaluation (+8–10% target, −5% daily loss limit, −10% maximum loss) after realistic trading costs.

Five strategy families were tested in sequence, each one designed from what the previous one got wrong. Every rule set
was written down before testing, chosen on 2015–2021 data only, and then run once on 2022–2026.

**Headline result.** A day-trading rule, trading the breakout of the Asian session's range at the London open in the
direction of the daily trend, earns **+0.074R per trade on 1,468 out-of-sample trades (t = 2.41)** across EURUSD,
GBPUSD, USDJPY and gold. That is promising but not yet proven, and it is being forward-tested on a demo account. The
hourly trend system that came first loses money with statistical confidence, and the same breakout fails on crypto.

![Cumulative R of v1, v2 and the day-trading breakout, 2015–2026](results/all_strategies_cumulative_r.png)

## Strategy history

| # | Strategy | What it does | Out-of-sample result | Verdict |
|---|---|---|---|---|
| 1 | **v1** hourly pullback | Daily regime filter; enter 1-hour pullbacks to the 20 EMA; stop 1.5 × hourly ATR, 2R target | −0.07R, t = −2.46 (1,931 trades, 2015–2026) | Rejected |
| 2 | Daily breakout benchmark | Textbook Donchian 20/10 with a 200-day filter, untuned | +0.02R (128 trades); −0.03R overall | No edge |
| 3 | **v2** four-hour pullback | Same regime filter; 4-hour entries; stop 1 × daily ATR; trailing exit at 2.5 × daily ATR | +0.08R, t = 0.66 (362 trades) | Positive, weak, gold-driven |
| 4 | **RATP day (A2)** | Asian-range breakout at the London open, with the daily trend; flat by 16:00 New York | **+0.074R, t = 2.41 (1,468 trades)** | Supported, being forward-tested |
| 5 | Crypto day trading (C1–C4) | The same session ideas on BTCUSDT and ETHUSDT, with FTMO crypto costs | C1 −0.024R, t = −0.78; none of four passed | Rejected |

"R" is profit divided by the amount risked on the trade, after spread and commission.

## The current strategy: RATP day (A2)

1. **Read the room.** The trend is UP if yesterday's close is above its 200-day average and the 6-month return is
   positive; DOWN is the mirror image; otherwise no trades.
2. **Mark the Asian range:** the high and low of the 1-hour bars from 00:00 to 06:00 London time. Skip the day if the
   range is wider than one daily ATR.
3. **Trade the first breakout.** The first 1-hour bar between 07:00 and 10:00 London that closes outside the range is
   the signal. Take it only if it agrees with the trend.
4. **Stop** at the other side of the range, no target, and close the trade by 16:00 New York time at the latest.

Out of sample (2022–2026): every market profitable (EURUSD +0.060R, GBPUSD +0.044R, USDJPY +0.085R, gold +0.125R),
four of five years positive, still positive with costs doubled (+0.047R). At 0.5% risk per trade that is about 11% a
year with a Sharpe ratio of 0.90, but the worst drawdown was −40.8R, so an evaluation started at the wrong time fails.
Simulated evaluations with an 8% target: 39 of 59 passed at 0.5% risk, 46 of 59 at 1%.

## What the data showed

1. **The regime filter was right; v1's exits were wrong.** Hourly stops were about 31% of a normal day's range, so
   ordinary noise stopped trades out. Wider, daily-ATR stops turned the same idea positive (v2).
2. **Timing matters more than the entry signal.** Breakouts only pay when they come from the quiet Asian session into the
   London open, when there is enough movement to beat costs. Costs are about 3% of each trade's risk for A2.
3. **Edges fade.** The crypto breakout earned +0.076R per trade (t = 2.80) in 2017–2021 and lost money after that.
4. **Proving a small edge takes time.** With a standard deviation of 1.17R per trade, confirming +0.074R at t = 2 needs
   about 1,000 trades. The forward test checks that live trading matches the backtest rather than proving the edge.

## Repository layout

```
src/
  regime_pullback.py      v1 rules, event-driven backtester, challenge logic
  research.py             costs, statistics, component tests, challenge simulator
  v2_daily_trend.py       daily breakout benchmark (Donchian 20/10 + SMA200)
  v2_research.py          v2 four-hour pullback, variants A-D
  day_research.py         day trading on forex and gold, variants A1, A2, B1, B2
  crypto_day_research.py  day trading on BTC and ETH, variants C1-C4 (includes the data download)
  convert_mt5.py          MT5 "Export Bars" -> clean UTC CSV, with clock verification
  decode_dukascopy.py     Dukascopy .bi5 (LZMA) hourly candles -> CSV
mt5/
  RATP_v2.mq5             MetaTrader 5 Expert Advisor, v2 (swing)
  RATP_day.mq5            MetaTrader 5 Expert Advisor, day-trading version (A2)
tradingview/
  ratp_v1.pine            TradingView strategy, v1
  ratp_day.pine           TradingView indicator, day-trading version, with alerts
results/                  summary statistics and charts (no raw price data)
RULEBOOK.md               plain-English rules and setup notes for v1 and v2
data/README.md            how to get the price data
```

## Reproducing the results

```bash
pip install -r requirements.txt
# forex and gold: export 1-hour bars from MT5 into data/raw/ (see data/README.md)
python3 src/convert_mt5.py data/raw/*.csv --out data/clean
python3 src/research.py data/clean 2021-12-31        # v1 and its component tests
python3 src/v2_daily_trend.py data/clean             # daily benchmark
python3 src/v2_research.py data/clean select         # v2 variants, 2015-2021
python3 src/v2_research.py data/clean C              # v2 out-of-sample check
python3 src/day_research.py data/clean select        # day-trading variants, 2015-2021
python3 src/day_research.py data/clean A2            # A2 out-of-sample check
# crypto
python3 src/crypto_day_research.py download data/crypto
python3 src/crypto_day_research.py select data/crypto
python3 src/crypto_day_research.py C1 data/crypto
```

## Limitations

- About 20 rule configurations were tried in total, so one t = 2.4 result could still be luck; a stricter bar is t ≈ 3.
- A2 lost money in-sample (mainly 2015–2019) and has worked since 2020, which suggests it depends on volatile markets.
- Costs are estimates; swaps, slippage at the London open and news-related spread widening are not modelled.
- Hourly bars cannot show whether a stop or target was hit first within a bar; the backtester assumes the stop.
- Funded prop accounts restrict trading around high-impact news; the live versions still need a news filter.

---
Built with AI-assisted development (Anthropic's Claude). Research and educational use only; not financial advice.
