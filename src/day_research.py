"""
Day-trading research: every trade opens and closes on the same day.

Rules are FIXED HERE BEFORE ANY RESULTS ARE SEEN (written 30 Nov 2026).
Data: 1-hour bars (UTC). Session times use local clocks, so daylight saving is handled.

  Trading day   = London calendar date.
  End of day    = every open trade is closed at the open of the 16:00 New York bar
                  (one hour before the FX day ends, before rollover spreads widen).
  Trend filter  = previous completed New-York-close day: close > SMA200 and 126-day return > 0
                  -> longs only; mirror for shorts; otherwise no trade (same as v2).
  Costs         = spread + commission per round trip (research.cost_for), charged on every trade.
  Fills         = next bar open; stop checked inside each bar; if a bar hits the stop and the
                  target, the stop is assumed first. One trade per market per day.

  A  Asian-range breakout
     Range      : high/low of the bars starting 00:00-06:00 London time (needs >= 5 bars).
     Signal     : the first bar starting 07:00-10:00 London that CLOSES above the range high
                  (buy) or below the range low (sell) -> enter at the next bar's open.
     Stop       : the other side of the range.  Exit: stop or end of day.
     Skip       : ranges wider than 1 x daily ATR(20) (the day's move is probably used up).

  B  London-to-New-York momentum
     Signal     : return from the 08:00 London open to the 08:00 New York open.
     Entry      : at the 08:00 New York bar's open, in the direction of that return,
                  only if the move was at least 0.25 x daily ATR(20).
     Stop       : 0.5 x daily ATR(20).  Exit: stop or end of day.

  Variants (4):  A1 = A,  A2 = A + trend filter,  B1 = B,  B2 = B + trend filter.
  Selection     : the variant with the highest t-statistic of R on 2015-2021 (pooled over
                  markets) is chosen. Only that variant is then run on 2022-2026, once.

  python3 day_research.py data/clean select
  python3 day_research.py data/clean A2        # out-of-sample check of the chosen variant
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import regime_pullback as rp  # noqa: E402
import research as rs  # noqa: E402

IS_END = pd.Timestamp("2021-12-31 23:59", tz="UTC")
NO_SPREADS = pd.DataFrame(columns=["symbol", "hour_utc", "median_spread"])


@dataclass(frozen=True)
class Var:
    kind: str            # "A" or "B"
    trend: bool


VARIANTS = {"A1": Var("A", False), "A2": Var("A", True), "B1": Var("B", False), "B2": Var("B", True)}


def daily_context(h1: pd.DataFrame) -> pd.DataFrame:
    """Trend regime and daily ATR known BEFORE each London trading day starts."""
    key = (h1.index.tz_convert("America/New_York") + pd.Timedelta(hours=7)).tz_localize(None).normalize()
    d = h1.groupby(key).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                            close=("close", "last"), n=("close", "size"))
    d = d[d.n >= 12]
    sma, roc, datr = d.close.rolling(200).mean(), d.close.pct_change(126), rp.atr(d, 20)
    reg = np.where((d.close > sma) & (roc > 0), 1, np.where((d.close < sma) & (roc < 0), -1, 0))
    ctx = pd.DataFrame({"regime": reg, "datr": datr}, index=d.index)
    ctx.loc[sma.isna() | roc.isna(), "regime"] = np.nan
    # the NY-close day labelled D ends at 17:00 New York on D-1 ... i.e. it is complete before
    # London day D starts; shift by one so a London day only sees days that have fully closed
    return ctx.shift(1)


def simulate(h1: pd.DataFrame, v: Var, cost: float) -> pd.DataFrame:
    ctx = daily_context(h1)
    lon = h1.index.tz_convert("Europe/London")
    ny = h1.index.tz_convert("America/New_York")
    df = h1.assign(lday=lon.tz_localize(None).normalize(), lh=lon.hour, nyh=ny.hour)
    trades = []
    for day, g in df.groupby("lday"):
        if day not in ctx.index or np.isnan(ctx.at[day, "datr"]):
            continue
        datr, reg = ctx.at[day, "datr"], ctx.at[day, "regime"]
        if v.trend and (np.isnan(reg) or reg == 0):
            continue
        O, H, L, C = (g[c].to_numpy() for c in ("open", "high", "low", "close"))
        lh, nyh, t = g.lh.to_numpy(), g.nyh.to_numpy(), g.index
        eod = np.flatnonzero(nyh == 16)
        if len(eod) == 0:
            continue
        eod = eod[0]
        entry_i, direction, stop = None, 0, np.nan
        if v.kind == "A":
            rng = (lh >= 0) & (lh <= 6)
            if rng.sum() < 5:
                continue
            hi, lo = H[rng].max(), L[rng].min()
            if hi - lo > datr:
                continue
            for i in np.flatnonzero((lh >= 7) & (lh <= 10)):
                if i + 1 >= eod:
                    break
                if C[i] > hi:
                    direction, stop = 1, lo
                elif C[i] < lo:
                    direction, stop = -1, hi
                if direction:
                    entry_i = i + 1
                    break
        else:
            a, b = np.flatnonzero(lh == 8), np.flatnonzero(nyh == 8)
            if len(a) == 0 or len(b) == 0 or b[0] <= a[0] or b[0] >= eod:
                continue
            move = O[b[0]] - O[a[0]]
            if abs(move) < 0.25 * datr:
                continue
            direction, entry_i = int(np.sign(move)), b[0]
            stop = O[entry_i] - direction * 0.5 * datr
        if not direction or (v.trend and direction != reg):
            continue
        entry = O[entry_i]
        risk = direction * (entry - stop)
        if risk <= 0:                      # gapped through the stop before entry
            continue
        exit_px, why, exit_i = O[eod], "end of day", eod
        for j in range(entry_i, eod):
            if (direction == 1 and L[j] <= stop) or (direction == -1 and H[j] >= stop):
                exit_px = min(stop, O[j]) if direction == 1 else max(stop, O[j])
                why, exit_i = "stop", j
                break
        r = (direction * (exit_px - entry) - cost) / risk
        trades.append((t[entry_i], t[exit_i], direction, entry, exit_px, risk, why, r))
    return pd.DataFrame(trades, columns=["entry_time", "exit_time", "dir", "entry", "exit", "risk", "reason", "r"])


def run_all(data: Path, v: Var) -> pd.DataFrame:
    out = []
    for s in rs.ALL_SYMBOLS:
        f = data / f"{s}_H1.csv"
        if not f.exists():
            continue
        h1 = rp.load_tv_csv(str(f))
        t = simulate(h1, v, rs.cost_for(s, NO_SPREADS, float(h1.close.median())))
        t["symbol"] = s
        out.append(t)
    return pd.concat(out, ignore_index=True)


def main(data_dir: str, stage: str):
    data = Path(data_dir)
    if stage == "select":
        rows = []
        for name, v in VARIANTS.items():
            t = run_all(data, v)
            ins = t[t.exit_time <= IS_END]
            per = ins.groupby("symbol").r.mean()
            weeks = (ins.exit_time.max() - ins.exit_time.min()).days / 7
            rows.append(dict(variant=name, **rs.stats(ins), trades_per_week=round(len(ins) / weeks, 1),
                             per_market=" ".join(f"{k}:{x:+.2f}" for k, x in per.items())))
        print("IN-SAMPLE ONLY (2015-2021), costs included")
        print(pd.DataFrame(rows).to_string(index=False))
    else:
        v = VARIANTS[stage.upper()]
        t = run_all(data, v)
        oos = t[t.exit_time > IS_END]
        weeks = (oos.exit_time.max() - oos.exit_time.min()).days / 7
        print(f"OUT-OF-SAMPLE (2022-2026), variant {stage.upper()}: {rs.stats(oos)}, "
              f"{len(oos) / weeks:.1f} trades/week")
        print(" by market:", {k: round(x, 3) for k, x in oos.groupby("symbol").r.mean().items()},
              "| trades:", oos.groupby("symbol").size().to_dict())
        yr = oos.groupby([oos.exit_time.dt.year, "symbol"]).r.sum().unstack().fillna(0).round(1)
        yr["ALL"] = yr.sum(axis=1)
        print(" R by year:\n", yr.to_string())
        print(" exits:", oos.reason.value_counts().to_dict())
        for risk in (0.5, 1.0):
            sims = rs.portfolio_challenges(oos, risk_pct=risk, target=8.0, max_days=365)
            print(f" challenge sim (+8% target, -5% daily, -10% max), risk {risk}%:",
                  sims.status.value_counts().to_dict())
        t.to_csv(data / f"day_{stage.upper()}_trades.csv", index=False)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/clean", sys.argv[2] if len(sys.argv) > 2 else "select")
