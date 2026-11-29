"""
Regime-Aware Trend Pullback (RATP) v1 - Python backtester
=========================================================
Same rules as tradingview/ratp_v1.pine, so you can test the strategy outside
TradingView and study the code.

Data: export 1-hour candles from TradingView
  (chart -> ... menu -> "Export chart data", ISO time) and pass the CSV here.
  You need roughly 1.5+ years of 1H data: the daily 200-EMA and 6-month
  momentum need ~10 months of history before the first trade.

Usage:
  python3 regime_pullback.py EURUSD_1H.csv --pnl usd_quote --cost 0.00008
  python3 regime_pullback.py USDJPY_1H.csv --pnl usd_base  --cost 0.012
  python3 regime_pullback.py XAUUSD_1H.csv --pnl usd_quote --cost 0.25

  --pnl usd_quote : pairs quoted in USD (EURUSD, GBPUSD, AUDUSD, XAUUSD, US indices)
  --pnl usd_base  : pairs with USD as the base (USDJPY, USDCAD, USDCHF)
  --cost          : round-trip spread + commission per unit, in price units

Outputs: summary in the terminal, trades.csv, equity.png, challenges.csv
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field

import numpy as np
import pandas as pd


# --------------------------------------------------------------------------
# Parameters (defaults match the Pine script)
# --------------------------------------------------------------------------
@dataclass
class Params:
    # regime
    ema_trend_len: int = 200
    roc_len: int = 126
    adx_len: int = 14
    adx_min: float = 20.0
    vol_fast: int = 14
    vol_slow: int = 100
    vol_caution: float = 1.4
    vol_shock: float = 2.0
    # entry
    fast_len: int = 20
    slow_len: int = 50
    pb_lookback: int = 5
    max_ext_atr: float = 1.0
    session_utc: tuple = (6, 17)          # entries allowed 06:00-16:59 UTC
    allow_long: bool = True
    allow_short: bool = True
    # risk
    risk_pct: float = 0.5
    atr_len: int = 14
    stop_atr: float = 1.5
    rr: float = 2.0
    use_be: bool = True
    exit_on_flip: bool = True
    # prop guards
    daily_stop: float = 2.0
    max_loss_stop: float = 8.0
    max_trades_day: int = 3
    stop_at_target: bool = True
    target_pct: float = 10.0
    flat_weekend: bool = True
    fri_hour_utc: int = 19
    day_tz: str = "Europe/Prague"
    # execution
    pnl_mode: str = "usd_quote"
    cost: float = 0.0                     # round trip, price units
    # research switches
    use_regime: bool = True               # False = ignore the daily regime layer (for testing its value)


# --------------------------------------------------------------------------
# Indicators
# --------------------------------------------------------------------------
def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rma(s: pd.Series, n: int) -> pd.Series:
    """Wilder's moving average (what TradingView uses inside ATR/ADX)."""
    return s.ewm(alpha=1.0 / n, adjust=False).mean()


def atr(df: pd.DataFrame, n: int) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    return rma(tr, n)


def adx(df: pd.DataFrame, n: int) -> pd.Series:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr_n = atr(df, n)
    plus_di = 100 * rma(pd.Series(plus_dm, index=df.index), n) / tr_n
    minus_di = 100 * rma(pd.Series(minus_dm, index=df.index), n) / tr_n
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return rma(dx.fillna(0), n)


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
def load_tv_csv(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df.columns = [c.strip().lower() for c in df.columns]
    t = df["time"]
    if pd.api.types.is_numeric_dtype(t):
        idx = pd.to_datetime(t, unit="s", utc=True)
    else:
        idx = pd.to_datetime(t, utc=True)
    out = df[["open", "high", "low", "close"]].astype(float)
    out.index = idx
    out = out[~out.index.duplicated()].sort_index()
    return out


# --------------------------------------------------------------------------
# Signals
# --------------------------------------------------------------------------
def build_features(df: pd.DataFrame, p: Params) -> pd.DataFrame:
    df = df.copy()

    # ----- Layer 1: daily regime from the previous CLOSED day (no lookahead)
    d = df.resample("1D").agg({"open": "first", "high": "max",
                               "low": "min", "close": "last"}).dropna()
    reg = pd.DataFrame(index=d.index)
    reg["r_close"] = d["close"]
    reg["r_ema"] = ema(d["close"], p.ema_trend_len)
    reg["r_roc"] = d["close"].pct_change(p.roc_len) * 100
    reg["r_adx"] = adx(d, p.adx_len)
    reg["r_vol"] = atr(d, p.vol_fast) / atr(d, p.vol_slow)
    warm = max(p.ema_trend_len, p.roc_len, p.vol_slow)
    reg.iloc[:warm] = np.nan                 # not enough history yet -> no regime
    reg = reg.shift(1)                       # only yesterday's finished values
    day_key = df.index.floor("D")
    df = df.join(reg.reindex(day_key).set_axis(df.index))

    trending = df["r_adx"] >= p.adx_min
    bull = (df["r_close"] > df["r_ema"]) & (df["r_roc"] > 0) & trending
    bear = (df["r_close"] < df["r_ema"]) & (df["r_roc"] < 0) & trending
    shock = df["r_vol"] >= p.vol_shock
    df["regime"] = np.where(shock, 0, np.where(bull, 1, np.where(bear, -1, 0)))
    df["risk_mult"] = np.where(df["r_vol"] >= p.vol_caution, 0.5, 1.0)
    if not p.use_regime:
        # research baseline: trade any pullback in the entry-timeframe trend direction
        ef, es = ema(df["close"], p.fast_len), ema(df["close"], p.slow_len)
        warm_ok = df["r_ema"].notna()             # keep the same start date for a fair comparison
        df["regime"] = np.where(warm_ok, np.where(ef > es, 1, -1), 0)
        df["risk_mult"] = 1.0

    # ----- Layer 2: entry-timeframe signals
    df["ema_f"] = ema(df["close"], p.fast_len)
    df["ema_s"] = ema(df["close"], p.slow_len)
    df["atr"] = atr(df, p.atr_len)

    def touched_within(cond: pd.Series, n: int) -> pd.Series:
        # True if cond happened on this bar or any of the previous n bars
        return cond.astype(int).rolling(n + 1, min_periods=1).max().astype(bool)

    touched_l = touched_within(df["low"] <= df["ema_f"], p.pb_lookback)
    touched_s = touched_within(df["high"] >= df["ema_f"], p.pb_lookback)
    c, o, f = df["close"], df["open"], df["ema_f"]
    df["long_sig"] = ((f > df["ema_s"]) & (c > df["ema_s"]) & touched_l &
                      (c > f) & (c > df["high"].shift(1)) & (c > o) &
                      ((c - f) <= p.max_ext_atr * df["atr"]))
    df["short_sig"] = ((f < df["ema_s"]) & (c < df["ema_s"]) & touched_s &
                       (c < f) & (c < df["low"].shift(1)) & (c < o) &
                       ((f - c) <= p.max_ext_atr * df["atr"]))

    hr = df.index.hour
    df["in_sess"] = (hr >= p.session_utc[0]) & (hr < p.session_utc[1])
    df["fri_late"] = p.flat_weekend & (df.index.dayofweek == 4) & (hr >= p.fri_hour_utc)
    df["trade_day"] = df.index.tz_convert(p.day_tz).date
    return df


# --------------------------------------------------------------------------
# Execution engine (bar by bar, mirrors TradingView's order timing)
#   - orders decided at a bar's close fill at the NEXT bar's open
#   - stop/target are live from the fill bar; if both are hit inside one
#     bar we assume the STOP hit first (pessimistic)
# --------------------------------------------------------------------------
@dataclass
class Result:
    trades: pd.DataFrame
    equity: pd.Series
    status: str
    days_to_finish: float | None
    worst_day_pct: float
    max_dd_pct: float
    day_pnl: pd.Series = field(default=None)


def run(df: pd.DataFrame, p: Params, start: int = 0, capital: float = 10_000.0,
        max_days: int | None = None) -> Result:
    O, H, L, C = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    A = df["atr"].to_numpy()
    REG = df["regime"].to_numpy()
    RM = df["risk_mult"].to_numpy()
    LS, SS = df["long_sig"].to_numpy(), df["short_sig"].to_numpy()
    SESS, FRI = df["in_sess"].to_numpy(), df["fri_late"].to_numpy()
    DAY = df["trade_day"].to_numpy()
    idx = df.index

    half_cost = p.cost / 2.0
    cash = capital
    pos = 0                      # +1 long, -1 short, 0 flat
    qty = entry_px = stop = tgt = risk_dist = 0.0
    entry_time = None
    pending = None               # ("open", dir, qty, stop_dist) or ("close", reason)
    day_start_eq, cur_day, trades_today = capital, None, 0
    day_locked = halted = False
    status = "running"
    finish_time = None
    trades, eq_curve = [], []
    start_time = idx[start]

    def pnl_usd(direction, q, px_in, px_out):
        raw = direction * q * (px_out - px_in)
        return raw if p.pnl_mode == "usd_quote" else raw / px_out

    def close_pos(i, px, reason):
        nonlocal cash, pos
        exit_px = px - pos * half_cost
        pl = pnl_usd(pos, qty, entry_px, exit_px)
        cash += pl
        r_mult = pl / (risk_dist * qty if p.pnl_mode == "usd_quote" else risk_dist * qty / exit_px)
        trades.append(dict(entry_time=entry_time, exit_time=idx[i], side="long" if pos > 0 else "short",
                           qty=qty, entry=entry_px, exit=exit_px, pnl=pl, r=r_mult, reason=reason))
        pos = 0

    for i in range(start, len(df)):
        # ---- new trading day
        if DAY[i] != cur_day:
            cur_day = DAY[i]
            day_start_eq = cash + (pnl_usd(pos, qty, entry_px, O[i]) if pos else 0.0)
            trades_today, day_locked = 0, False

        # ---- fills at the open
        if pending is not None:
            if pending[0] == "close" and pos:
                close_pos(i, O[i], pending[1])
            elif pending[0] == "open" and not pos and not halted:
                _, d, q, sd = pending
                pos, qty, risk_dist = d, q, sd
                entry_px = O[i] + d * half_cost
                stop = entry_px - d * sd
                tgt = entry_px + d * sd * p.rr
                entry_time = idx[i]
            pending = None

        # ---- intrabar stop / target (stop first if both)
        stop_label = "breakeven" if pos and abs(stop - entry_px) < 1e-12 else "stop"
        if pos == 1:
            if L[i] <= stop:
                close_pos(i, min(stop, O[i]), stop_label)
            elif H[i] >= tgt:
                close_pos(i, max(tgt, O[i]), "target")
        elif pos == -1:
            if H[i] >= stop:
                close_pos(i, max(stop, O[i]), stop_label)
            elif L[i] <= tgt:
                close_pos(i, min(tgt, O[i]), "target")

        # ---- mark to market at the close
        equity = cash + (pnl_usd(pos, qty, entry_px, C[i]) if pos else 0.0)
        eq_curve.append((idx[i], equity))
        day_pct = (equity - day_start_eq) / day_start_eq * 100
        total_pct = (equity - capital) / capital * 100

        # ---- guards (decided at close, executed next open)
        if not day_locked and day_pct <= -p.daily_stop:
            day_locked = True
            if pos:
                pending = ("close", "daily loss guard")
        if not halted and total_pct <= -p.max_loss_stop:
            halted, status, finish_time = True, "failed (loss guard)", idx[i]
            if pos:
                pending = ("close", "total loss guard")
        if not halted and p.stop_at_target and total_pct >= p.target_pct:
            halted, status, finish_time = True, "passed", idx[i]
            if pos:
                pending = ("close", "target reached")
        if FRI[i] and pos and pending is None:
            pending = ("close", "weekend flat")

        if halted and not pos and pending is None:
            break
        if max_days is not None and (idx[i] - start_time).days >= max_days and not halted:
            status, finish_time = "unfinished", idx[i]
            if pos:
                close_pos(i, C[i], "time limit")
            break

        # ---- position management at close
        if pos and pending is None:
            if p.use_be:
                if pos == 1 and H[i] >= entry_px + risk_dist:
                    stop = max(stop, entry_px)
                if pos == -1 and L[i] <= entry_px - risk_dist:
                    stop = min(stop, entry_px)
            if p.exit_on_flip and REG[i] == -pos:
                pending = ("close", "regime flip")

        # ---- new entries
        # headroom: a full stop-out on the next trade must not cross either guard
        next_risk = p.risk_pct * RM[i]
        headroom = (day_pct - next_risk > -p.daily_stop) and (total_pct - next_risk > -p.max_loss_stop)
        can = (not halted and not day_locked and SESS[i] and not FRI[i] and pos == 0
               and pending is None and trades_today < p.max_trades_day and REG[i] != 0
               and headroom and not np.isnan(A[i]) and A[i] > 0)
        if can:
            d = 0
            if REG[i] == 1 and LS[i] and p.allow_long:
                d = 1
            elif REG[i] == -1 and SS[i] and p.allow_short:
                d = -1
            if d:
                sd = A[i] * p.stop_atr
                risk_cash = equity * p.risk_pct / 100 * RM[i]
                q = risk_cash / sd if p.pnl_mode == "usd_quote" else risk_cash * C[i] / sd
                pending = ("open", d, q, sd)
                trades_today += 1

    eq = pd.Series(dict(eq_curve)).sort_index()
    tr = pd.DataFrame(trades)
    daily_eq = eq.groupby(eq.index.tz_convert(p.day_tz).date).last()
    prev = daily_eq.shift(1).fillna(capital)
    day_pnl = (daily_eq - prev) / prev * 100
    # worst intraday drop vs day start (closer to how FTMO measures it)
    eq_day = eq.groupby(eq.index.tz_convert(p.day_tz).date)
    intraday_worst = min(((g.min() - s) / s * 100 for (_, g), s in zip(eq_day, prev.values)), default=0.0)
    dd = (eq / eq.cummax() - 1).min() * 100 if len(eq) else 0.0
    days = (finish_time - start_time).total_seconds() / 86400 if finish_time is not None else None
    if status == "running":
        status = "unfinished"
    return Result(tr, eq, status, days, float(intraday_worst), float(dd), day_pnl)


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------
def summarize(res: Result, capital: float) -> str:
    tr = res.trades
    lines = []
    if tr.empty:
        return "No trades. Need more history (about 10 months warm-up) or the regime never trended."
    wins = tr[tr.pnl > 0]
    losses = tr[tr.pnl <= 0]
    pf = wins.pnl.sum() / abs(losses.pnl.sum()) if len(losses) and losses.pnl.sum() != 0 else float("inf")
    ret = (res.equity.iloc[-1] / capital - 1) * 100
    lines += [
        f"Trades            : {len(tr)}  (long {sum(tr.side == 'long')}, short {sum(tr.side == 'short')})",
        f"Win rate          : {len(wins) / len(tr) * 100:.1f}%",
        f"Avg R per trade   : {tr.r.mean():+.2f}R   (expectancy)",
        f"Profit factor     : {pf:.2f}",
        f"Total return      : {ret:+.2f}%",
        f"Max drawdown      : {res.max_dd_pct:.2f}%",
        f"Worst intraday day: {res.worst_day_pct:.2f}%   (FTMO limit -5%)",
        f"Longest loss run  : {longest_streak(tr.pnl <= 0)} trades",
        f"Exit reasons      : {tr.reason.value_counts().to_dict()}",
    ]
    if len(tr) < 30:
        lines.append("WARNING: under 30 trades - too few to trust any of these numbers.")
    return "\n".join(lines)


def longest_streak(mask: pd.Series) -> int:
    best = cur = 0
    for m in mask:
        cur = cur + 1 if m else 0
        best = max(best, cur)
    return best


def challenge_sim(df: pd.DataFrame, p: Params, capital: float, max_days: int = 90) -> pd.DataFrame:
    """Start a fresh challenge on the first bar of every month that has a
    valid regime, run until pass / fail / max_days. FTMO has no time limit,
    the cap just measures speed."""
    first_valid = df["r_ema"].first_valid_index()
    if first_valid is None:
        return pd.DataFrame()
    sub = df.loc[first_valid:]
    month_starts = sub.groupby(sub.index.tz_localize(None).to_period("M")).head(1).index
    rows = []
    for t in month_starts:
        i = df.index.get_loc(t)
        r = run(df, p, start=i, capital=capital, max_days=max_days)
        rows.append(dict(start=t.date(), status=r.status,
                         days=None if r.days_to_finish is None else round(r.days_to_finish, 1),
                         trades=len(r.trades), worst_day_pct=round(r.worst_day_pct, 2),
                         final_pct=round((r.equity.iloc[-1] / capital - 1) * 100, 2)))
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description="RATP v1 backtest")
    ap.add_argument("csv")
    ap.add_argument("--pnl", choices=["usd_quote", "usd_base"], default="usd_quote")
    ap.add_argument("--cost", type=float, default=0.0, help="round-trip cost per unit in price units")
    ap.add_argument("--risk", type=float, default=0.5, help="risk per trade in %% of equity")
    ap.add_argument("--capital", type=float, default=10_000.0)
    ap.add_argument("--no-target-stop", action="store_true", help="keep trading after +10%% (full-history view)")
    ap.add_argument("--plot", default="equity.png")
    a = ap.parse_args()

    p = Params(pnl_mode=a.pnl, cost=a.cost, risk_pct=a.risk, stop_at_target=not a.no_target_stop)
    df = build_features(load_tv_csv(a.csv), p)

    # Full-history run without the target stop, to judge the edge itself
    full = run(df, Params(**{**p.__dict__, "stop_at_target": False, "max_loss_stop": 1e9}), capital=a.capital)
    print("=== Full-history backtest (no target stop) ===")
    print(summarize(full, a.capital))
    full.trades.to_csv("trades.csv", index=False)

    sims = challenge_sim(df, p, a.capital)
    if not sims.empty:
        sims.to_csv("challenges.csv", index=False)
        n = len(sims)
        passed = (sims.status == "passed").sum()
        failed = sims.status.str.startswith("failed").sum()
        print("\n=== Challenge simulator: fresh $%.0f challenge started each month ===" % a.capital)
        print(f"Starts: {n} | passed: {passed} ({passed / n * 100:.0f}%) | failed: {failed} | "
              f"unfinished after 90 days: {n - passed - failed}")
        if passed:
            print(f"Median days to pass: {sims.loc[sims.status == 'passed', 'days'].median():.0f}")
        print(f"Worst single day across all starts: {sims.worst_day_pct.min():.2f}%")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(10, 4))
        ax.plot(full.equity.index, full.equity.values, lw=1.2)
        ax.axhline(a.capital, color="gray", lw=0.8, ls="--")
        ax.set_title("RATP v1 equity (full history, no target stop)")
        ax.set_ylabel("Equity (USD)")
        fig.tight_layout()
        fig.savefig(a.plot, dpi=120)
        print(f"\nSaved {a.plot}, trades.csv, challenges.csv")
    except Exception as e:  # plotting is optional
        print(f"(plot skipped: {e})")


if __name__ == "__main__":
    main()
