"""
Research harness for RATP on 1-hour data (MT5 or Dukascopy, 2015-2026).

  python3 research.py data/clean 2021-12-31

1. Costs per market = measured median spread in the entry session + FTMO commission
2. Baseline v1 on every market, full history, plus R by year
3. In-sample (2015-2021) vs out-of-sample (2022-2026) split
4. Component tests on IN-SAMPLE ONLY (so 2022-2026 stays untouched for later)
5. Challenge simulator: one $10K account trading all markets together
"""
from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
import regime_pullback as rp  # noqa: E402

ALL_SYMBOLS = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "AUDUSD", "USDCAD"]
# typical session spreads (price units) used only when no ASK data was downloaded for a market
FALLBACK_SPREAD = {"EURUSD": 0.00003, "GBPUSD": 0.00006, "USDJPY": 0.004, "XAUUSD": 0.15,
                   "AUDUSD": 0.00005, "USDCAD": 0.00008}
PNL_MODE = {"USDJPY": "usd_base", "USDCAD": "usd_base"}
IS_END = "2021-12-31"   # overridden by the 2nd CLI argument
FX_COMMISSION_PER_UNIT_USD = 5.0 / 100_000      # ~$5 per standard lot round turn (conservative)
METAL_COMMISSION_PCT_RT = 0.0028 / 100          # 0.0014% per side


def cost_for(sym: str, spreads: pd.DataFrame, median_px: float) -> float:
    s = spreads[(spreads.symbol == sym) & (spreads.hour_utc.between(6, 16))].median_spread.median()
    if not np.isfinite(s):
        s = FALLBACK_SPREAD[sym]
    if sym == "XAUUSD":
        comm = METAL_COMMISSION_PCT_RT * median_px
    elif PNL_MODE.get(sym) == "usd_base":
        comm = FX_COMMISSION_PER_UNIT_USD * median_px      # USD commission expressed in quote units
    else:
        comm = FX_COMMISSION_PER_UNIT_USD
    return float(s) + comm


def stats(tr: pd.DataFrame) -> dict:
    if tr.empty:
        return dict(trades=0)
    w = tr[tr.r > 0]
    gross_loss = -tr.loc[tr.r <= 0, "r"].sum()
    t_stat = tr.r.mean() / (tr.r.std(ddof=1) / np.sqrt(len(tr))) if len(tr) > 2 and tr.r.std() > 0 else 0.0
    return dict(trades=len(tr), win_rate=round(len(w) / len(tr) * 100, 1),
                avg_r=round(float(tr.r.mean()), 3), t_stat=round(float(t_stat), 2),
                total_r=round(float(tr.r.sum()), 1),
                pf=round(w.r.sum() / gross_loss, 2) if gross_loss > 0 else np.inf,
                worst_streak=rp.longest_streak(tr.r <= 0))


def run_full(df_feat: pd.DataFrame, p: rp.Params) -> pd.DataFrame:
    q = replace(p, stop_at_target=False, max_loss_stop=1e9)
    return rp.run(df_feat, q).trades


def portfolio_challenges(trades: pd.DataFrame, risk_pct: float = 0.5, target: float = 10.0,
                         max_loss: float = 10.0, daily_limit: float = 5.0, max_days: int = 180) -> pd.DataFrame:
    """Approximation: every trade risks `risk_pct` of the starting balance, P&L is booked on the
    exit day (CE(S)T), positions in different markets may overlap. Starts a fresh challenge on the
    first trading day of every month."""
    t = trades.sort_values("exit_time").copy()
    t["day"] = t.exit_time.dt.tz_convert("Europe/Prague").dt.date
    t["pct"] = t.r * risk_pct
    daily = t.groupby("day").pct.sum()
    days = pd.Series(daily.index)
    starts = pd.Series(pd.to_datetime(days)).groupby(pd.to_datetime(days).dt.to_period("M")).min()
    rows = []
    for st in starts:
        seg = daily[(pd.to_datetime(daily.index) >= st) &
                    (pd.to_datetime(daily.index) < st + pd.Timedelta(days=max_days))]
        eq, status, n_days = 0.0, "unfinished", None
        for d, pct in seg.items():
            if pct <= -daily_limit:
                status, n_days = "failed (daily)", (pd.Timestamp(d) - st).days
                break
            eq += pct
            if eq <= -max_loss:
                status, n_days = "failed (max loss)", (pd.Timestamp(d) - st).days
                break
            if eq >= target:
                status, n_days = "passed", (pd.Timestamp(d) - st).days
                break
        rows.append(dict(start=st.date(), status=status, days=n_days, final_pct=round(eq, 2)))
    return pd.DataFrame(rows)


def main(data_dir: str):
    data = Path(data_dir)
    spreads = pd.read_csv(data / "spreads.csv")
    if spreads.empty:
        spreads = pd.DataFrame(columns=["symbol", "hour_utc", "median_spread"])
    global SYMBOLS
    SYMBOLS = [s for s in ALL_SYMBOLS if (data / f"{s}_H1.csv").exists()
               and sum(1 for _ in open(data / f"{s}_H1.csv")) > 2 * 6000]   # need 2+ years
    print("Markets with 2+ years of data:", SYMBOLS, "| in-sample ends", IS_END)
    base = rp.Params()

    print("=" * 78)
    print("COSTS (round trip, price units) = measured session spread + FTMO commission")
    feats, costs = {}, {}
    for sym in SYMBOLS:
        raw = rp.load_tv_csv(str(data / f"{sym}_H1.csv"))
        costs[sym] = cost_for(sym, spreads, float(raw.close.median()))
        p = replace(base, pnl_mode=PNL_MODE.get(sym, "usd_quote"), cost=costs[sym])
        feats[sym] = (raw, p)
        print(f"  {sym}: {costs[sym]:.5f}")

    # ---------- 1. Baseline v1 ----------
    print("\n" + "=" * 78)
    print("BASELINE v1 (0.5% risk, costs included), full history")
    all_trades, rows, by_year = [], [], {}
    for sym, (raw, p) in feats.items():
        f = rp.build_features(raw, p)
        tr = run_full(f, p)
        tr["symbol"] = sym
        all_trades.append(tr)
        rows.append(dict(symbol=sym, **stats(tr),
                         is_avg_r=stats(tr[tr.exit_time <= IS_END]).get("avg_r"),
                         oos_avg_r=stats(tr[tr.exit_time > IS_END]).get("avg_r")))
        by_year[sym] = tr.groupby(tr.exit_time.dt.year).r.sum().round(1)
    all_tr = pd.concat(all_trades, ignore_index=True)
    base_tbl = pd.DataFrame(rows)
    print(base_tbl.to_string(index=False))
    print("\nPOOLED:", stats(all_tr), "| in-sample avg R:", stats(all_tr[all_tr.exit_time <= IS_END]).get("avg_r"),
          "| out-of-sample avg R:", stats(all_tr[all_tr.exit_time > IS_END]).get("avg_r"))
    yr = pd.DataFrame(by_year).fillna(0)
    yr["ALL"] = yr.sum(axis=1)
    print("\nTotal R by year (1R = 0.5% of the account):")
    print(yr.to_string())
    print("\nExit reasons:", all_tr.reason.value_counts().to_dict())

    # ---------- 2. Component tests, in-sample only ----------
    print("\n" + "=" * 78)
    print(f"COMPONENT TESTS - IN-SAMPLE ONLY (to {IS_END}), pooled over all markets")
    variants = {
        "v1 baseline": {},
        "no regime filter": {"use_regime": False},
        "no breakeven": {"use_be": False},
        "target 3R": {"rr": 3.0},
        "no BE + 3R": {"use_be": False, "rr": 3.0},
        "ADX >= 25": {"adx_min": 25.0},
        "no regime-flip exit": {"exit_on_flip": False},
    }
    comp = []
    for name, ch in variants.items():
        trs = []
        for sym, (raw, p) in feats.items():
            q = replace(p, **ch)
            f = rp.build_features(raw[:IS_END], q)
            t = run_full(f, q)
            trs.append(t)
        t = pd.concat(trs, ignore_index=True)
        comp.append(dict(variant=name, **stats(t)))
    print(pd.DataFrame(comp).to_string(index=False))

    # ---------- 3. Challenge simulator ----------
    print("\n" + "=" * 78)
    print(f"CHALLENGE SIMULATOR - one account trading {', '.join(SYMBOLS)}, +10% target, -10% max loss, -5% daily")
    for risk in (0.5, 1.0):
        sims = portfolio_challenges(all_tr, risk_pct=risk)
        vc = sims.status.value_counts()
        passed = sims[sims.status == "passed"]
        print(f"  risk {risk}%/trade: {len(sims)} monthly starts | " +
              ", ".join(f"{k}: {v}" for k, v in vc.items()) +
              (f" | median days to pass: {passed.days.median():.0f}" if len(passed) else ""))
        sims.to_csv(data / f"challenge_sim_risk{risk}.csv", index=False)

    all_tr.to_csv(data / "baseline_trades.csv", index=False)
    yr.to_csv(data / "baseline_r_by_year.csv")
    base_tbl.to_csv(data / "baseline_by_market.csv", index=False)


if __name__ == "__main__":
    if len(sys.argv) > 2:
        IS_END = sys.argv[2]
    main(sys.argv[1] if len(sys.argv) > 1 else "data/clean")
