"""
Decode the Dukascopy bundle (dukascopy_h1_2015-2026.json) into clean hourly CSVs.

Bundle format: {"EURUSD|BID|2015|0": "<base64 of the .bi5 file>", ...}
 - month index is 0-based (0 = January), as in Dukascopy's URLs
 - each .bi5 file is LZMA ("alone" format); decompressed it is a list of
   24-byte big-endian records: time (s since month start, UTC), open, close,
   low, high (integers in price points), volume (float32)

Outputs (in --out):
  <SYMBOL>_H1.csv     time (ISO UTC), open, high, low, close, volume   [BID prices,
                      weekend / holiday flat candles with zero volume removed]
  spreads.csv         median ask-bid spread per symbol and UTC hour (from the ASK months)

Usage: python3 decode_dukascopy.py dukascopy_h1_2015-2026.json --out data/
"""
from __future__ import annotations

import argparse
import base64
import json
import lzma
import struct
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

POINT = {"EURUSD": 1e5, "GBPUSD": 1e5, "AUDUSD": 1e5, "USDCAD": 1e5,
         "USDJPY": 1e3, "XAUUSD": 1e3}
REC = struct.Struct(">5if")


def decode_month(b64: str, sym: str, year: int, month0: int) -> pd.DataFrame:
    raw = base64.b64decode(b64)
    if not raw:
        return pd.DataFrame()
    data = lzma.decompress(raw, format=lzma.FORMAT_ALONE)
    n = len(data) // REC.size
    arr = np.array([REC.unpack_from(data, i * REC.size) for i in range(n)], dtype=float)
    if arr.size == 0:
        return pd.DataFrame()
    base = pd.Timestamp(year=year, month=month0 + 1, day=1, tz="UTC")
    p = POINT[sym]
    df = pd.DataFrame({
        "time": base + pd.to_timedelta(arr[:, 0], unit="s"),
        "open": arr[:, 1] / p, "close": arr[:, 2] / p,
        "low": arr[:, 3] / p, "high": arr[:, 4] / p, "volume": arr[:, 5],
    })
    return df


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle")
    ap.add_argument("--out", default="data")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    bundle = json.loads(Path(a.bundle).read_text())
    parts = defaultdict(list)
    for key, b64 in bundle.items():
        sym, side, y, m = key.split("|")
        df = decode_month(b64, sym, int(y), int(m))
        if not df.empty:
            parts[(sym, side)].append(df)

    report = []
    spread_rows = []
    for sym in sorted({s for s, _ in parts}):
        bid = pd.concat(parts[(sym, "BID")]).sort_values("time").drop_duplicates("time")
        bid = bid.set_index("time")
        live = bid[bid["volume"] > 0]
        bad = ((live["low"] > live[["open", "close"]].min(axis=1)) |
               (live["high"] < live[["open", "close"]].max(axis=1))).sum()
        live[["open", "high", "low", "close", "volume"]].to_csv(out / f"{sym}_H1.csv", index_label="time",
                                                                date_format="%Y-%m-%dT%H:%M:%SZ")
        # spreads from the months where we also have ASK candles
        if parts.get((sym, "ASK")):
            ask = pd.concat(parts[(sym, "ASK")]).sort_values("time").drop_duplicates("time").set_index("time")
            j = live.join(ask[["open", "close"]], rsuffix="_ask", how="inner")
            sp = (j["open_ask"] - j["open"]).clip(lower=0)
            by_hour = sp.groupby(sp.index.hour).median()
            for h, v in by_hour.items():
                spread_rows.append(dict(symbol=sym, hour_utc=h, median_spread=v))
            sess = sp[(sp.index.hour >= 6) & (sp.index.hour < 17)]
            sess_med = float(sess.median())
        else:
            sess_med = float("nan")
        report.append(dict(symbol=sym, first=live.index[0], last=live.index[-1], bars=len(live),
                           bad_ohlc=int(bad), median_close=float(live["close"].median()),
                           session_spread=sess_med))
    pd.DataFrame(spread_rows).to_csv(out / "spreads.csv", index=False)
    rep = pd.DataFrame(report)
    print(rep.to_string(index=False))
    rep.to_csv(out / "data_report.csv", index=False)


if __name__ == "__main__":
    main()
