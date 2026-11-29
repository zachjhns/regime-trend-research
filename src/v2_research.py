"""
RATP v2 research: same "read the room" idea, rebuilt around what the v1 diagnostics showed.

  Regime (previous completed daily bar, FX "New York close" days):
      BULL: close > SMA200 and 126-day return > 0 [and ADX(14) >= adx_min]
      BEAR: mirror image.  Otherwise: no new trades.
  Entry (4-hour bars, New-York-close aligned):
      in a BULL regime, after the 4H low touched the 4H EMA20 within the last `pb` bars,
      a 4H bar that closes above EMA20 and above the previous bar's high -> buy next bar open.
  Stop: `stop_k` x daily ATR(20)        (v1 used 1.5 x 1-hour ATR, ~31% of a day's range)
  Exit: chandelier trail = best close since entry - `trail_k` x daily ATR, checked on 4H closes,
        or a fixed target of `target_r` R (if set), or the daily regime flipping against the trade.
  Positions are held overnight and over weekends (allowed during the FTMO evaluation).

Variants are fixed in advance. Selection uses 2015-2021 only; 2022-2026 is checked once.
  python3 v2_research.py data/clean select     # in-sample comparison of variants A-D
  python3 v2_research.py data/clean C          # one out-of-sample check of the chosen variant
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import regime_pullback as rp  # noqa: E402
import research as rs  # noqa: E402

IS_END = pd.Timestamp("2021-12-31", tz="UTC")


@dataclass(frozen=True)
class V2:
    adx_min: float = 20.0
    pb: int = 3
    stop_k: float = 1.0
    trail_k: float | None = 2.5
    target_r: float | None = None
    exit_on_flip: bool = True


def ny_day_key(idx: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Shift so that 17:00 New York becomes 00:00 (standard FX day/4H alignment)."""
    return (idx.tz_convert("America/New_York") + pd.Timedelta(hours=7)).tz_localize(None)


def bars(h1: pd.DataFrame, rule: str) -> pd.DataFrame:
    key = ny_day_key(h1.index)
    grp = key.floor(rule) if rule != "1D" else key.normalize()
    agg = h1.groupby(grp).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                              close=("close", "last"), n=("close", "size"),
                              t0=("close", lambda s: s.index[0]), t1=("close", lambda s: s.index[-1]))
    return agg


def features(h1: pd.DataFrame, p: V2) -> pd.DataFrame:
    d = bars(h1, "1D")
    d = d[d.n >= 12]
    reg = pd.DataFrame(index=d.index)
    reg["sma"] = d.close.rolling(200).mean()
    reg["roc"] = d.close.pct_change(126)
    reg["adx"] = rp.adx(d, 14)
    reg["datr"] = rp.atr(d, 20)
    bull = (d.close > reg.sma) & (reg.roc > 0) & (reg.adx >= p.adx_min)
    bear = (d.close < reg.sma) & (reg.roc < 0) & (reg.adx >= p.adx_min)
    reg["regime"] = np.where(bull, 1, np.where(bear, -1, 0))
    reg.loc[reg.sma.isna() | reg.roc.isna(), "regime"] = 0
    reg = reg.shift(1)                                   # use only the previous completed day

    h4 = bars(h1, "4h")
    h4 = h4[h4.n >= 2].copy()
    day = h4.index.normalize()
    h4["regime"] = reg["regime"].reindex(day).to_numpy()
    h4["datr"] = reg["datr"].reindex(day).to_numpy()
    h4["ema"] = rp.ema(h4.close, 20)
    tl = (h4.low <= h4.ema).astype(int).rolling(p.pb + 1, min_periods=1).max().astype(bool)
    ts = (h4.high >= h4.ema).astype(int).rolling(p.pb + 1, min_periods=1).max().astype(bool)
    h4["long_sig"] = tl & (h4.close > h4.ema) & (h4.close > h4.high.shift(1))
    h4["short_sig"] = ts & (h4.close < h4.ema) & (h4.close < h4.low.shift(1))
    return h4


def backtest(h4: pd.DataFrame, p: V2, cost: float) -> pd.DataFrame:
    O, H, L, C = (h4[c].to_numpy() for c in ("open", "high", "low", "close"))
    REG, DATR = h4.regime.to_numpy(), h4.datr.to_numpy()
    LS, SS = h4.long_sig.to_numpy(), h4.short_sig.to_numpy()
    T0 = h4.t0.to_numpy()
    trades, pos, pending = [], 0, None
    entry = stop = risk = best = 0.0
    t_in = None

    def close(i, px, why):
        nonlocal pos
        trades.append((t_in, T0[i], pos, entry, px, risk, why))
        pos = 0

    for i in range(len(h4)):
        if pending is not None:
            kind, val = pending
            pending = None
            if kind == "open" and pos == 0:
                pos, risk = val
                entry = O[i]
                stop = entry - pos * risk
                best = entry
                t_in = T0[i]
            elif kind == "close" and pos:
                close(i, O[i], val)
        if pos == 1:
            if L[i] <= stop:
                close(i, min(stop, O[i]), "stop")
            elif p.target_r and H[i] >= entry + p.target_r * risk:
                close(i, max(entry + p.target_r * risk, O[i]), "target")
        elif pos == -1:
            if H[i] >= stop:
                close(i, max(stop, O[i]), "stop")
            elif p.target_r and L[i] <= entry - p.target_r * risk:
                close(i, min(entry - p.target_r * risk, O[i]), "target")
        if np.isnan(DATR[i]) or np.isnan(REG[i]):
            continue
        if pos:
            best = max(best, C[i]) if pos == 1 else min(best, C[i])
            if p.trail_k:
                trail = best - pos * p.trail_k * DATR[i]
                stop = max(stop, trail) if pos == 1 else min(stop, trail)
            if p.exit_on_flip and REG[i] == -pos:
                pending = ("close", "regime flip")
        elif REG[i] == 1 and LS[i]:
            pending = ("open", (1, p.stop_k * DATR[i]))
        elif REG[i] == -1 and SS[i]:
            pending = ("open", (-1, p.stop_k * DATR[i]))
    t = pd.DataFrame(trades, columns=["entry_time", "exit_time", "dir", "entry", "exit", "risk", "reason"])
    t["r"] = (t.dir * (t.exit - t.entry) - cost) / t.risk
    t["side"] = np.where(t.dir > 0, "long", "short")
    t["days"] = (t.exit_time - t.entry_time).dt.total_seconds() / 86400
    return t


VARIANTS = {
    "A  4H pullback, 1.0xdATR stop, 2.5xdATR trail": V2(),
    "B  same, fixed 2R target (no trail)": V2(trail_k=None, target_r=2.0),
    "C  same, no ADX filter": V2(adx_min=0.0),
    "D  same, 1.5xdATR stop, 3xdATR trail": V2(stop_k=1.5, trail_k=3.0),
}


def run_all(data: Path, syms: list[str], p: V2) -> pd.DataFrame:
    out = []
    for s in syms:
        h1 = rp.load_tv_csv(str(data / f"{s}_H1.csv"))
        cost = rs.cost_for(s, pd.DataFrame(columns=["symbol", "hour_utc", "median_spread"]), float(h1.close.median()))
        t = backtest(features(h1, p), p, cost)
        t["symbol"] = s
        out.append(t)
    return pd.concat(out, ignore_index=True)


def main(data_dir: str, stage: str):
    data = Path(data_dir)
    syms = [s for s in rs.ALL_SYMBOLS if (data / f"{s}_H1.csv").exists()]
    if stage == "select":
        print("IN-SAMPLE ONLY (2015-2021), costs included, markets:", syms)
        rows = []
        for name, p in VARIANTS.items():
            t = run_all(data, syms, p)
            ins = t[t.exit_time <= IS_END]
            per = ins.groupby("symbol").r.mean()
            rows.append(dict(variant=name, **rs.stats(ins), markets_positive=f"{(per > 0).sum()}/{len(per)}",
                             per_market=" ".join(f"{k}:{v:+.2f}" for k, v in per.items()),
                             median_days=round(ins.days.median(), 1)))
        print(pd.DataFrame(rows).to_string(index=False))
    else:
        name = next((k for k in VARIANTS if k == stage or k.split()[0] == stage.upper()), None)
        if name is None:
            raise SystemExit(f"unknown variant {stage!r}; choose one of {[k.split()[0] for k in VARIANTS]}")
        p = VARIANTS[name]
        t = run_all(data, syms, p)
        oos = t[t.exit_time > IS_END]
        print(f"OUT-OF-SAMPLE CHECK (2022-2026) for: {name}")
        print(" pooled:", rs.stats(oos))
        print(" by market:", {k: round(v, 3) for k, v in oos.groupby('symbol').r.mean().items()},
              "| trades:", oos.groupby('symbol').size().to_dict())
        yr = oos.groupby([oos.exit_time.dt.year, "symbol"]).r.sum().unstack().fillna(0).round(1)
        yr["ALL"] = yr.sum(axis=1)
        print(" R by year:\n", yr.to_string())
        for risk in (0.5, 1.0):
            sims = rs.portfolio_challenges(oos, risk_pct=risk, max_days=365)
            p_ = sims[sims.status == "passed"]
            print(f" challenge sim (2022-2026 starts), risk {risk}%: {sims.status.value_counts().to_dict()}"
                  + (f" | median days to pass {p_.days.median():.0f}" if len(p_) else ""))
        t.to_csv(data / "v2_selected_trades.csv", index=False)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/clean", sys.argv[2] if len(sys.argv) > 2 else "select")
