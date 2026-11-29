"""
Exploratory test: does trend following work at its natural (daily) horizon on our data?

Rules are the textbook "Donchian breakout + 200-day filter" - fixed in advance, NOT tuned here:
  Regime     : long only if close > SMA(200); short only if close < SMA(200)
  Entry      : daily close above the prior 20-day high (long) / below the prior 20-day low (short)
               -> enter at the next day's open
  Stop       : 2 x ATR(20) from entry
  Exit       : close below the prior 10-day low (long) / above the prior 10-day high (short)
               -> exit at the next day's open; or the stop if hit first
  Risk       : R = distance to the initial stop; costs = spread + commission per round trip
Daily bars use the FX "New York close" (17:00 New York) day boundary.

  python3 v2_daily_trend.py data/clean
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import regime_pullback as rp  # noqa: E402
import research as rs  # noqa: E402

IS_END = pd.Timestamp("2021-12-31")


def to_daily(h1: pd.DataFrame) -> pd.DataFrame:
    ny = h1.index.tz_convert("America/New_York") + pd.Timedelta(hours=7)   # 17:00 NY -> 00:00
    day = ny.tz_localize(None).normalize()
    d = h1.groupby(day).agg(open=("open", "first"), high=("high", "max"),
                            low=("low", "min"), close=("close", "last"), n=("close", "size"))
    return d[d.n >= 12].drop(columns="n")          # drop tiny holiday/Sunday stubs


def backtest(d: pd.DataFrame, cost: float, usd_base: bool) -> pd.DataFrame:
    sma = d.close.rolling(200).mean()
    atr = rp.atr(d, 20)
    hi20, lo20 = d.high.rolling(20).max().shift(1), d.low.rolling(20).min().shift(1)
    hi10, lo10 = d.high.rolling(10).max().shift(1), d.low.rolling(10).min().shift(1)
    O, H, L, C = d.open.values, d.high.values, d.low.values, d.close.values
    trades, pos, pending = [], 0, None
    entry = stop = risk = 0.0
    t_in = None
    for i in range(len(d)):
        if pending is not None:                    # fills at today's open
            kind, val = pending
            pending = None
            if kind == "open":
                pos, entry, risk = val[0], O[i], val[1]
                stop, t_in = entry - pos * risk, d.index[i]
            elif kind == "close" and pos:
                trades.append((t_in, d.index[i], pos, entry, O[i], risk))
                pos = 0
        if pos == 1 and L[i] <= stop:
            trades.append((t_in, d.index[i], pos, entry, min(stop, O[i]), risk)); pos = 0
        elif pos == -1 and H[i] >= stop:
            trades.append((t_in, d.index[i], pos, entry, max(stop, O[i]), risk)); pos = 0
        if np.isnan(sma.iloc[i]) or np.isnan(atr.iloc[i]) or np.isnan(lo20.iloc[i]):
            continue
        if pos == 1 and C[i] < lo10.iloc[i]:
            pending = ("close", None)
        elif pos == -1 and C[i] > hi10.iloc[i]:
            pending = ("close", None)
        elif pos == 0:
            if C[i] > sma.iloc[i] and C[i] > hi20.iloc[i]:
                pending = ("open", (1, 2 * atr.iloc[i]))
            elif C[i] < sma.iloc[i] and C[i] < lo20.iloc[i]:
                pending = ("open", (-1, 2 * atr.iloc[i]))
    t = pd.DataFrame(trades, columns=["entry_time", "exit_time", "dir", "entry", "exit", "risk"])
    t["r"] = (t.dir * (t.exit - t.entry) - cost) / t.risk      # cost in price units, same scale as risk
    t["side"] = np.where(t.dir > 0, "long", "short")
    t["days"] = (t.exit_time - t.entry_time).dt.days
    return t


def main(data_dir: str):
    data = Path(data_dir)
    syms = [s for s in rs.ALL_SYMBOLS if (data / f"{s}_H1.csv").exists()]
    allt, rows = [], []
    for s in syms:
        h1 = rp.load_tv_csv(str(data / f"{s}_H1.csv"))
        cost = rs.cost_for(s, pd.DataFrame(columns=["symbol", "hour_utc", "median_spread"]), float(h1.close.median()))
        t = backtest(to_daily(h1), cost, rs.PNL_MODE.get(s) == "usd_base")
        t["symbol"] = s
        allt.append(t)
        ins, oos = t[t.exit_time <= IS_END], t[t.exit_time > IS_END]
        rows.append(dict(symbol=s, **rs.stats(t), is_avg_r=rs.stats(ins).get("avg_r"),
                         oos_avg_r=rs.stats(oos).get("avg_r"), median_days=int(t.days.median())))
    t = pd.concat(allt, ignore_index=True)
    print("DAILY TREND (Donchian 20/10 + SMA200, 2xATR stop), costs included")
    print(pd.DataFrame(rows).to_string(index=False))
    ins, oos = t[t.exit_time <= IS_END], t[t.exit_time > IS_END]
    print("\nPOOLED:", rs.stats(t))
    print("  2015-2021:", rs.stats(ins))
    print("  2022-2026:", rs.stats(oos))
    yr = t.groupby([t.exit_time.dt.year, "symbol"]).r.sum().unstack().fillna(0).round(1)
    yr["ALL"] = yr.sum(axis=1)
    print("\nTotal R by year:\n", yr.to_string())
    tt = t.copy()
    tt["exit_time"] = tt.exit_time.dt.tz_localize("UTC")
    for risk in (0.5, 1.0):
        sims = rs.portfolio_challenges(tt, risk_pct=risk, max_days=365)
        vc = sims.status.value_counts().to_dict()
        p = sims[sims.status == "passed"]
        print(f"Challenge sim, risk {risk}%: {len(sims)} starts | {vc}" +
              (f" | median days to pass {p.days.median():.0f}" if len(p) else ""))
    t.to_csv(data / "v2_daily_trades.csv", index=False)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/clean")
