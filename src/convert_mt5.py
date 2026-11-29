"""
Convert MT5 "Export Bars" CSV files into the clean format the backtester uses.

MT5 export (tab or comma separated):
  <DATE>  <TIME>  <OPEN>  <HIGH>  <LOW>  <CLOSE>  <TICKVOL>  <VOL>  <SPREAD>
  2015.01.02  01:00:00  1.20944 ...
 - timestamps are in the broker's SERVER time, not UTC. Most MT5 servers use
   "New York close" time: 00:00 server = 17:00 New York (UTC+2 in winter, UTC+3 in
   US summer). We verify this against a UTC reference file when one is available.
 - <SPREAD> is in points (EURUSD 5-digit: 10 points = 1 pip).

Usage:
  python3 convert_mt5.py EURUSD_H1.csv GBPUSD_H1.csv ... --out data_mt5 [--reference data/EURUSD_H1.csv]
Outputs <SYMBOL>_H1.csv (UTC) and spreads.csv (median spread per UTC hour, price units).
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd


def read_mt5(path: Path) -> pd.DataFrame:
    head = path.read_text(errors="ignore").splitlines()[0]
    sep = "\t" if "\t" in head else ","
    df = pd.read_csv(path, sep=sep)
    df.columns = [re.sub(r"[<>]", "", c).strip().lower() for c in df.columns]
    ts = pd.to_datetime(df["date"].astype(str) + " " + df["time"].astype(str), format="%Y.%m.%d %H:%M:%S")
    out = pd.DataFrame({"open": df["open"], "high": df["high"], "low": df["low"], "close": df["close"],
                        "volume": df.get("tickvol", 0), "spread_pts": df.get("spread", np.nan)})
    out.index = ts
    return out[~out.index.duplicated()].sort_index()


def ny_close_to_utc(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Server time on 'New York close' servers -> UTC (handles US daylight saving)."""
    ny = (idx - pd.Timedelta(hours=7)).tz_localize("America/New_York", ambiguous="NaT",
                                                     nonexistent="shift_forward")
    return ny.tz_convert("UTC")


def fixed_offset_to_utc(idx: pd.DatetimeIndex, hours: int) -> pd.DatetimeIndex:
    return (idx - pd.Timedelta(hours=hours)).tz_localize("UTC")


def best_alignment(server: pd.DataFrame, ref: pd.DataFrame) -> tuple[str, float]:
    """Pick the time conversion whose closes match the UTC reference best."""
    cands = {"ny_close": ny_close_to_utc(server.index)}
    for h in range(-3, 5):
        cands[f"fixed_{h:+d}h"] = fixed_offset_to_utc(server.index, h)
    scores = {}
    for name, utc_idx in cands.items():
        s = pd.Series(server["close"].to_numpy(), index=utc_idx)
        s = s[s.index.notna()]
        s = s[~s.index.duplicated()]
        j = pd.concat([s.rename("a"), ref["close"].rename("b")], axis=1, join="inner").dropna()
        if len(j) < 500:
            continue
        scores[name] = float((j.a - j.b).abs().median())
    best = min(scores, key=scores.get)
    return best, scores[best]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("--out", default="data_mt5")
    ap.add_argument("--reference", default=None, help="UTC hourly CSV (e.g. Dukascopy EURUSD) to verify the clock")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    frames = {}
    for f in a.files:
        p = Path(f)
        sym = re.match(r"([A-Za-z]+)", p.stem).group(1).upper()
        frames[sym] = read_mt5(p)

    method = "ny_close"
    if a.reference and "EURUSD" in frames:
        ref = pd.read_csv(a.reference, parse_dates=["time"]).set_index("time")
        method, err = best_alignment(frames["EURUSD"], ref)
        print(f"Clock check vs reference: best = {method} (median close difference {err:.6f})")
    conv = ny_close_to_utc if method == "ny_close" else (
        lambda idx: fixed_offset_to_utc(idx, int(method.split("_")[1].rstrip("h"))))

    spread_rows, report = [], []
    for sym, df in frames.items():
        idx = conv(df.index)
        df = df.set_axis(idx)
        df = df[df.index.notna()]
        df = df[~df.index.duplicated()]
        df[["open", "high", "low", "close", "volume"]].to_csv(out / f"{sym}_H1.csv", index_label="time",
                                                              date_format="%Y-%m-%dT%H:%M:%SZ")
        # spread points -> price units (point = smallest price increment seen in the data)
        decimals = int(pd.Series(df["close"].astype(str).str.split(".").str[-1].str.len()).median())
        point = 10.0 ** -decimals
        sp = df["spread_pts"] * point
        recent = sp[sp.index >= sp.index.max() - pd.Timedelta(days=730)]
        for h, v in recent.groupby(recent.index.hour).median().items():
            spread_rows.append(dict(symbol=sym, hour_utc=h, median_spread=v))
        report.append(dict(symbol=sym, first=df.index.min(), last=df.index.max(), bars=len(df),
                           point=point, session_spread=float(recent[(recent.index.hour >= 6) &
                                                                    (recent.index.hour < 17)].median())))
    pd.DataFrame(spread_rows).to_csv(out / "spreads.csv", index=False)
    print(pd.DataFrame(report).to_string(index=False))


if __name__ == "__main__":
    main()
