"""
Nasdaq 100 day trading: 30-minute opening range, 15-minute breakout, 3-minute EMA20 pullback.
Rules fixed 1 Dec 2026 before any results were seen.

Data: HistData.com NSXUSD 1-minute bars, Jan 2016 - Nov 2026. Timestamps are New York local time
(checked: the opening-bell volatility spike sits at 09:30 in both winter and summer).

  Opening range : high/low of the 1-minute bars 09:30-09:59 New York.
  Direction     : the first 15-minute candle from 10:00 that CLOSES above the range high (long)
                  or below the range low (short). One direction, one trade per day.
  Entry         : after that candle closes, the first 3-minute candle whose high-low range contains its
                  EMA(20) (EMA on the full 24-hour 3-minute series). Enter at that candle's close.
                  No new entries from 15:00.
  Exit          : stop, target (if any), or 15:55 New York at the latest. Stops are checked on 1-minute bars;
                  if a bar touches both stop and target, the stop is assumed first.
  Costs         : 0.012% of price per round trip (about 2.4 points at 20,000), charged on every trade.

  Stop and target were not part of the original rules, so four common choices are tested:
    N1  stop beyond the entry candle (its low for longs, high for shorts), target 2R
    N2  stop beyond the entry candle, hold to 15:55
    N3  stop at the other side of the opening range, target 2R
    N4  stop at the other side of the opening range, hold to 15:55
  Selection: highest t-statistic of R on 2016-2021. None of the four was positive in-sample, so none
  qualified; 2022-2026 is reported for all four for information only.

  python3 nasdaq_orb_research.py download data/nasdaq   # fetch 1-minute bars
  python3 nasdaq_orb_research.py select data/nasdaq     # in-sample comparison
  python3 nasdaq_orb_research.py N3 data/nasdaq         # out-of-sample check of one variant
"""
from __future__ import annotations

import io
import pickle
import re
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

COST_FRAC = 0.00012
IS_END_YEAR = 2021
CUTOFF, EXIT = "15:00", "15:55"
VARIANTS = {"N1": ("candle", 2.0), "N2": ("candle", None), "N3": ("range", 2.0), "N4": ("range", None)}


def download(out: Path, first: int = 2016, last: int = 2026):
    """Yearly zips from HistData.com; the current year comes month by month."""
    import requests
    out.mkdir(parents=True, exist_ok=True)
    s = requests.Session()
    s.headers["User-Agent"] = "Mozilla/5.0"

    def fetch(year: int, month: int | None = None) -> pd.DataFrame:
        page = ("https://www.histdata.com/download-free-forex-historical-data/?/ascii/1-minute-bar-quotes/nsxusd/"
                f"{year}" + (f"/{month}" if month else ""))
        tk = re.search(r'id="tk" value="([^"]+)"', s.get(page, timeout=60).text).group(1)
        r = s.post("https://www.histdata.com/get.php", headers={"Referer": page}, timeout=120,
                   data={"tk": tk, "date": str(year), "datemonth": f"{year}{month:02d}" if month else str(year),
                         "platform": "ASCII", "timeframe": "M1", "fxpair": "NSXUSD"})
        z = zipfile.ZipFile(io.BytesIO(r.content))
        name = next(n for n in z.namelist() if n.endswith(".csv"))
        return pd.read_csv(z.open(name), sep=";", header=None, names=["t", "open", "high", "low", "close", "v"])

    for y in range(first, last + 1):
        if y < last:
            parts = [fetch(y)]
        else:
            parts = []
            for m in range(1, 13):
                try:
                    parts.append(fetch(y, m))
                except Exception:          # month not published yet
                    break
        df = pd.concat(parts, ignore_index=True)
        prepare(df, out / f"sess_{y}.pkl")
        print(y, len(df), "bars")


def prepare(raw: pd.DataFrame, path: Path):
    """Keep US-session 1-minute bars per day, plus 3-minute bars with a 24-hour EMA(20)."""
    df = raw.copy()
    df.index = pd.to_datetime(df.t.astype(str), format="%Y%m%d %H%M%S")
    df = df[["open", "high", "low", "close"]].astype(float)
    df = df[~df.index.duplicated()].sort_index()
    b3 = df.resample("3min", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    b3["ema"] = b3.close.ewm(span=20, adjust=False).mean()
    m1, m3 = df.between_time("09:30", "15:59"), b3.between_time("09:30", "15:57")
    days = {d: {"m1": g, "m3": m3.loc[str(d)]} for d, g in m1.groupby(m1.index.date) if len(g) >= 300}
    pickle.dump(days, open(path, "wb"))


def day_trade(d, g1: pd.DataFrame, g3: pd.DataFrame, stop_rule: str, target_r: float | None):
    orb = g1.between_time("09:30", "09:59")
    if len(orb) < 25:
        return None
    hi, lo = orb.high.max(), orb.low.min()
    m15 = g1.between_time("10:00", "15:59").resample("15min", label="left", closed="left").agg({"close": "last"}).dropna()
    dirn, brk_end = 0, None
    for ts, row in m15.iterrows():
        dirn = 1 if row.close > hi else -1 if row.close < lo else 0
        if dirn:
            brk_end = ts + pd.Timedelta(minutes=15)
            break
    if not dirn:
        return None
    t3 = g3.index
    for ts, b in g3[(t3 >= brk_end) & (t3 < pd.Timestamp(f"{d} {CUTOFF}"))].iterrows():
        if not (b.low <= b.ema <= b.high):
            continue
        entry, et = b.close, ts + pd.Timedelta(minutes=3)
        if stop_rule == "candle":
            stop = b.low if dirn == 1 else b.high
        else:
            stop = lo if dirn == 1 else hi
        risk = dirn * (entry - stop)
        if risk <= 0:
            return {"date": d, "dir": dirn, "skip": "stop beyond entry"}
        tgt = entry + dirn * target_r * risk if target_r else None
        t1 = g1.index
        path = g1[(t1 >= et) & (t1 < pd.Timestamp(f"{d} {EXIT}"))]
        exit_px, why = (path.close.iloc[-1] if len(path) else entry), "time"
        for _, m in path.iterrows():
            if (dirn == 1 and m.low <= stop) or (dirn == -1 and m.high >= stop):
                exit_px, why = (min(stop, m.open) if dirn == 1 else max(stop, m.open)), "stop"
                break
            if tgt is not None and ((dirn == 1 and m.high >= tgt) or (dirn == -1 and m.low <= tgt)):
                exit_px, why = (max(tgt, m.open) if dirn == 1 else min(tgt, m.open)), "target"
                break
        r = (dirn * (exit_px - entry) - COST_FRAC * entry) / risk
        return {"date": d, "dir": dirn, "entry_time": et, "entry": entry, "stop": stop, "risk_pts": risk,
                "exit": exit_px, "reason": why, "r": r}
    return {"date": d, "dir": dirn, "skip": "no EMA touch"}


def run(data: Path, name: str) -> pd.DataFrame:
    stop_rule, target_r = VARIANTS[name]
    out = []
    for f in sorted(data.glob("sess_*.pkl")):
        for d, v in sorted(pickle.load(open(f, "rb")).items()):
            res = day_trade(d, v["m1"], v["m3"], stop_rule, target_r)
            if res:
                out.append(res)
    t = pd.DataFrame(out)
    t["year"] = pd.to_datetime(t.date).dt.year
    return t[t.r.notna()]


def stats(t: pd.DataFrame) -> dict:
    if t.empty:
        return {"trades": 0}
    s = t.r.std(ddof=1)
    return dict(trades=len(t), win_rate=round((t.r > 0).mean() * 100, 1), avg_r=round(t.r.mean(), 3),
                t_stat=round(t.r.mean() / (s / np.sqrt(len(t))), 2), total_r=round(t.r.sum(), 1),
                pf=round(t.r[t.r > 0].sum() / -t.r[t.r <= 0].sum(), 2), median_stop_pts=round(t.risk_pts.median(), 1))


def main(stage: str, data_dir: str):
    data = Path(data_dir)
    if stage == "download":
        download(data)
    elif stage == "select":
        rows = [dict(variant=n, **stats(run(data, n).query("year <= @IS_END_YEAR"))) for n in VARIANTS]
        print("IN-SAMPLE ONLY (2016-2021), costs included")
        print(pd.DataFrame(rows).to_string(index=False))
    else:
        t = run(data, stage.upper())
        oos = t[t.year > IS_END_YEAR]
        print(f"OUT-OF-SAMPLE 2022-2026, {stage.upper()}:", stats(oos))
        print(" R by year:", oos.groupby("year").r.sum().round(1).to_dict())
        print(" exits:", oos.reason.value_counts().to_dict())


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "select", sys.argv[2] if len(sys.argv) > 2 else "data/nasdaq")
