"""
Crypto day-trading research (BTCUSDT, ETHUSDT). Rules fixed 30 Nov 2026 before any results were seen.

Data: Binance 1-hour bars (UTC), Aug 2017 - Nov 2026, from the public market-data API.
Trading day = UTC calendar day, Monday-Friday only. Every trade is closed at the open of the
23:00 UTC bar at the latest. One trade per coin per day.
Costs per round trip = 0.065% commission (FTMO, 0.0325% per side) + 0.04% spread, of the entry price.
Trend filter = previous UTC day close > 200-day SMA and 126-day return > 0 -> longs only (mirror for shorts).
Fills at the next bar's open; stop checked inside each bar; stop assumed hit first.

  C1 Asian-range breakout: range = 00:00-07:59 UTC bars (>= 7 bars); the first bar starting 08:00-13:00 UTC
     that closes outside it -> enter at the next open; stop = other side; skip if range > 1 x daily ATR(20).
  C2 = C1 + trend filter.
  C3 US-open momentum: move = open of the 14:00 UTC bar - open of the 00:00 UTC bar; if |move| >= 0.25 x
     daily ATR, enter at the 14:00 UTC open in that direction; stop 0.5 x daily ATR.
  C4 = C3 + trend filter.
Selection: highest t-statistic of R on 2017-2021 (BTC + ETH pooled); only that variant is run on 2022-2026.

  python3 crypto_day_research.py download data/crypto      # fetch the hourly bars
  python3 crypto_day_research.py select data/crypto        # in-sample comparison
  python3 crypto_day_research.py C1 data/crypto            # out-of-sample check of one variant
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

COST_FRAC = 0.00065 + 0.0004
IS_END = pd.Timestamp("2021-12-31 23:59", tz="UTC")
SYMBOLS = ["BTCUSDT", "ETHUSDT"]
VARIANTS = {"C1": ("A", False), "C2": ("A", True), "C3": ("B", False), "C4": ("B", True)}


def download(out: Path):
    import requests
    out.mkdir(parents=True, exist_ok=True)
    hour = 3_600_000
    for sym in SYMBOLS:
        rows, start, now = [], 1502928000000, int(time.time() * 1000)
        while start < now:
            r = requests.get("https://data-api.binance.vision/api/v3/klines",
                             params={"symbol": sym, "interval": "1h", "startTime": start, "limit": 1000}, timeout=20)
            r.raise_for_status()
            rows += r.json()
            start += 1000 * hour
        df = pd.DataFrame([k[:6] for k in rows], columns=["t", "open", "high", "low", "close", "volume"])
        df = df.drop_duplicates("t").sort_values("t")
        df["time"] = pd.to_datetime(df.t, unit="ms", utc=True)
        df[["time", "open", "high", "low", "close", "volume"]].to_csv(out / f"{sym}_H1.csv", index=False)
        print(sym, len(df), "bars")


def rma(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False).mean()


def load(data: Path, sym: str):
    df = pd.read_csv(data / f"{sym}_H1.csv", parse_dates=["time"]).set_index("time")
    df[["open", "high", "low", "close"]] = df[["open", "high", "low", "close"]].astype(float)
    d = df.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    tr = pd.concat([d.high - d.low, (d.high - d.close.shift()).abs(), (d.low - d.close.shift()).abs()], axis=1).max(axis=1)
    sma, roc = d.close.rolling(200).mean(), d.close.pct_change(126)
    ctx = pd.DataFrame({"datr": rma(tr, 20),
                        "regime": np.where((d.close > sma) & (roc > 0), 1, np.where((d.close < sma) & (roc < 0), -1, 0))},
                       index=d.index)
    ctx.loc[sma.isna() | roc.isna(), "regime"] = np.nan
    return df, ctx.shift(1)          # day D only sees days up to D-1


def simulate(df: pd.DataFrame, ctx: pd.DataFrame, kind: str, trend: bool) -> pd.DataFrame:
    trades = []
    for day, g in df.groupby(df.index.floor("D")):
        if day.dayofweek >= 5 or day not in ctx.index or np.isnan(ctx.at[day, "datr"]):
            continue
        datr, reg = ctx.at[day, "datr"], ctx.at[day, "regime"]
        if trend and (np.isnan(reg) or reg == 0):
            continue
        hrs = g.index.hour.to_numpy()
        O, H, L, C = (g[c].to_numpy() for c in ["open", "high", "low", "close"])
        eodi = np.flatnonzero(hrs == 23)
        if len(eodi) == 0:
            continue
        eod, d, ei, stop = eodi[0], 0, None, np.nan
        if kind == "A":
            rng = hrs <= 7
            if rng.sum() < 7:
                continue
            hi, lo = H[rng].max(), L[rng].min()
            if hi - lo > datr:
                continue
            for i in np.flatnonzero((hrs >= 8) & (hrs <= 13)):
                if C[i] > hi:
                    d, stop = 1, lo
                elif C[i] < lo:
                    d, stop = -1, hi
                if d:
                    ei = i + 1
                    break
        else:
            a, b = np.flatnonzero(hrs == 0), np.flatnonzero(hrs == 14)
            if len(a) == 0 or len(b) == 0:
                continue
            mv = O[b[0]] - O[a[0]]
            if abs(mv) < 0.25 * datr:
                continue
            d, ei = int(np.sign(mv)), b[0]
            stop = O[ei] - d * 0.5 * datr
        if not d or ei is None or ei >= eod or (trend and d != reg):
            continue
        e = O[ei]
        risk = d * (e - stop)
        if risk <= 0:
            continue
        xp, why, xi = O[eod], "eod", eod
        for j in range(ei, eod):
            if (d == 1 and L[j] <= stop) or (d == -1 and H[j] >= stop):
                xp = min(stop, O[j]) if d == 1 else max(stop, O[j])
                why, xi = "stop", j
                break
        trades.append((g.index[ei], g.index[xi], d, e, xp, risk, why, (d * (xp - e) - COST_FRAC * e) / risk))
    return pd.DataFrame(trades, columns=["entry_time", "exit_time", "dir", "entry", "exit", "risk", "reason", "r"])


def stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0}
    s = t.r.std(ddof=1)
    return dict(trades=len(t), win_rate=round((t.r > 0).mean() * 100, 1), avg_r=round(t.r.mean(), 3),
                t_stat=round(t.r.mean() / (s / np.sqrt(len(t))), 2), total_r=round(t.r.sum(), 1),
                pf=round(t.r[t.r > 0].sum() / -t.r[t.r <= 0].sum(), 2))


def run(data: Path, name: str) -> pd.DataFrame:
    kind, trend = VARIANTS[name]
    return pd.concat([simulate(*load(data, s), kind, trend).assign(symbol=s) for s in SYMBOLS], ignore_index=True)


def main(stage: str, data_dir: str):
    data = Path(data_dir)
    if stage == "download":
        download(data)
    elif stage == "select":
        rows = [dict(variant=n, **stats(run(data, n).query("exit_time <= @IS_END"))) for n in VARIANTS]
        print("IN-SAMPLE ONLY (Aug 2017 - 2021), costs included")
        print(pd.DataFrame(rows).to_string(index=False))
    else:
        t = run(data, stage.upper())
        oos = t[t.exit_time > IS_END]
        print(f"OUT-OF-SAMPLE 2022-2026, {stage.upper()}:", stats(oos))
        print(" by coin:", {k: stats(g) for k, g in oos.groupby("symbol")})
        yr = oos.groupby([oos.exit_time.dt.year, "symbol"]).r.sum().unstack().round(1)
        yr["ALL"] = yr.sum(axis=1)
        print(yr.to_string())


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "select", sys.argv[2] if len(sys.argv) > 2 else "data/crypto")
