//+------------------------------------------------------------------+
//|                                                     RATP_v2.mq5  |
//|  Regime-Aware Trend Pullback v2 - for FORWARD-TESTING on a demo  |
//|  / free-trial account.                                           |
//|                                                                  |
//|  Attach one copy to a chart of each market you want to test      |
//|  (suggested: XAUUSD, USDJPY, EURUSD). Any chart timeframe works; |
//|  the EA reads the D1 and H4 data itself.                         |
//|                                                                  |
//|  Rules (same as the Python research, variant C):                 |
//|   Regime (previous completed D1 bar):                            |
//|     BULL = close > SMA200 and 126-day return > 0                 |
//|     BEAR = close < SMA200 and 126-day return < 0                 |
//|   Entry (on each new H4 bar, using the bar that just closed):     |
//|     BULL: an H4 low touched EMA20 within the last 4 bars, and    |
//|           the bar closed above EMA20 and above the prior high    |
//|     BEAR: mirror image                                           |
//|   Stop: 1.0 x ATR(20) on D1.  No fixed target.                   |
//|   Trail: best H4 close since entry - 2.5 x D1 ATR(20)            |
//|   Exit early if the regime flips against the trade.              |
//|   Guards: daily loss, total loss, profit target, headroom check. |
//|                                                                  |
//|  Research result (2015-2026, 4 markets): unproven. Positive      |
//|  out-of-sample mostly thanks to gold. Use on demo/trial only.    |
//+------------------------------------------------------------------+
#property copyright "Zachary Johanes - research tool, demo accounts only"
#property version   "2.00"

#include <Trade\Trade.mqh>

input group "Account / prop rules"
input double InpInitialBalance = 50000.0;  // Starting balance of the account
input double InpRiskPct        = 0.5;      // Risk per trade, % of equity
input double InpDailyGuardPct  = 2.0;      // Stop for the day at this loss % (firm limit is usually 5%)
input double InpTotalGuardPct  = 8.0;      // Stop completely at this loss % (firm limit is usually 10%)
input double InpTargetPct      = 8.0;      // Stop trading once this profit % is reached (FundingPips phase 1 = 8%)

input group "Strategy"
input int    InpSmaLen     = 200;   // Regime: daily SMA length
input int    InpRocLen     = 126;   // Regime: momentum lookback in days (~6 months)
input int    InpEmaLen     = 20;    // Entry: H4 EMA length
input int    InpPullback   = 3;     // Entry: EMA touch must be within this many earlier bars
input int    InpAtrLen     = 20;    // Daily ATR length
input double InpStopAtr    = 1.0;   // Initial stop = x daily ATR
input double InpTrailAtr   = 2.5;   // Trailing stop = best close - x daily ATR
input bool   InpExitOnFlip = true;  // Close if the daily regime turns against the trade
input bool   InpAllowLong  = true;
input bool   InpAllowShort = true;
input long   InpMagic      = 260529; // Magic number (identifies this EA's trades)

CTrade trade;
int    hSma = INVALID_HANDLE, hEma = INVALID_HANDLE, hAtr = INVALID_HANDLE;
datetime lastH4 = 0;
int    curDay = -1;
double dayStartEquity = 0.0;
bool   dayLocked = false, halted = false;
string haltReason = "";

//+------------------------------------------------------------------+
int OnInit()
{
   trade.SetExpertMagicNumber((ulong)InpMagic);
   trade.SetDeviationInPoints(20);
   trade.SetTypeFillingBySymbol(_Symbol);   // use the order filling mode this broker supports
   hSma = iMA(_Symbol, PERIOD_D1, InpSmaLen, 0, MODE_SMA, PRICE_CLOSE);
   hEma = iMA(_Symbol, PERIOD_H4, InpEmaLen, 0, MODE_EMA, PRICE_CLOSE);
   hAtr = iATR(_Symbol, PERIOD_D1, InpAtrLen);
   if(hSma == INVALID_HANDLE || hEma == INVALID_HANDLE || hAtr == INVALID_HANDLE)
   {
      Print("RATP v2: could not create indicators");
      return(INIT_FAILED);
   }
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   IndicatorRelease(hSma);
   IndicatorRelease(hEma);
   IndicatorRelease(hAtr);
   Comment("");
}

//+------------------------------------------------------------------+
//| Helpers                                                          |
//+------------------------------------------------------------------+
double Buf(int handle, int shift)
{
   double v[];
   if(CopyBuffer(handle, 0, shift, 1, v) != 1) return(EMPTY_VALUE);
   return(v[0]);
}

// +1 bull, -1 bear, 0 no trade, 99 = data not ready
int Regime()
{
   if(Bars(_Symbol, PERIOD_D1) < MathMax(InpSmaLen, InpRocLen) + 5) return(99);
   double c1   = iClose(_Symbol, PERIOD_D1, 1);
   double cOld = iClose(_Symbol, PERIOD_D1, 1 + InpRocLen);
   double sma  = Buf(hSma, 1);
   if(c1 <= 0 || cOld <= 0 || sma == EMPTY_VALUE) return(99);
   double roc = c1 / cOld - 1.0;
   if(c1 > sma && roc > 0) return(1);
   if(c1 < sma && roc < 0) return(-1);
   return(0);
}

// our position on this symbol: returns ticket (0 if none) and its direction
ulong OurPosition(int &dir)
{
   dir = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      if(PositionGetInteger(POSITION_MAGIC) != InpMagic) continue;
      dir = (PositionGetInteger(POSITION_TYPE) == POSITION_TYPE_BUY) ? 1 : -1;
      return(t);
   }
   return(0);
}

void CloseOurs(string why)
{
   int dir;
   ulong t = OurPosition(dir);
   if(t != 0)
   {
      if(trade.PositionClose(t)) PrintFormat("RATP v2 %s: closed position (%s)", _Symbol, why);
      else PrintFormat("RATP v2 %s: close failed (%s), error %d", _Symbol, why, GetLastError());
   }
}

double LotsForRisk(double riskMoney, double stopDist)
{
   double tickSize  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   double tickValue = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double step      = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double vmin      = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax      = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(tickSize <= 0 || tickValue <= 0 || step <= 0 || stopDist <= 0) return(0.0);
   double lossPerLot = stopDist / tickSize * tickValue;
   double lots = MathFloor((riskMoney / lossPerLot) / step) * step;
   if(lots < vmin) return(0.0);          // too small: skip rather than risk more than planned
   return(MathMin(lots, vmax));
}

//+------------------------------------------------------------------+
//| Guards: run on every tick                                        |
//+------------------------------------------------------------------+
void UpdateGuards()
{
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   double eq  = AccountInfoDouble(ACCOUNT_EQUITY);
   double bal = AccountInfoDouble(ACCOUNT_BALANCE);
   if(dt.day_of_year != curDay)
   {
      curDay = dt.day_of_year;
      dayStartEquity = MathMax(eq, bal);   // prop firms use the higher of balance / equity
      dayLocked = false;
   }
   double dayPct   = (eq - dayStartEquity) / dayStartEquity * 100.0;
   double totalPct = (eq - InpInitialBalance) / InpInitialBalance * 100.0;
   if(!dayLocked && dayPct <= -InpDailyGuardPct)
   {
      dayLocked = true;
      CloseOurs("daily loss guard");
   }
   if(!halted && totalPct <= -InpTotalGuardPct)
   {
      halted = true; haltReason = "total loss guard";
      CloseOurs(haltReason);
   }
   if(!halted && totalPct >= InpTargetPct)
   {
      halted = true; haltReason = "profit target reached";
      CloseOurs(haltReason);
   }
}

//+------------------------------------------------------------------+
//| Main logic: once per new H4 bar                                  |
//+------------------------------------------------------------------+
void OnNewH4()
{
   int regime = Regime();
   double datr = Buf(hAtr, 1);
   if(regime == 99 || datr == EMPTY_VALUE || datr <= 0) return;

   int dir;
   ulong ticket = OurPosition(dir);

   // ---- manage an open position
   if(ticket != 0)
   {
      if(InpExitOnFlip && regime == -dir) { CloseOurs("regime flip"); return; }
      if(!PositionSelectByTicket(ticket)) return;
      datetime opened = (datetime)PositionGetInteger(POSITION_TIME);
      double sl = PositionGetDouble(POSITION_SL);
      double tp = PositionGetDouble(POSITION_TP);
      int shift = iBarShift(_Symbol, PERIOD_H4, opened, false);
      if(shift < 1) return;                         // no completed H4 bar since entry yet
      double closes[];
      if(CopyClose(_Symbol, PERIOD_H4, 1, shift, closes) != shift) return;
      double best = closes[ArrayMaximum(closes)];
      if(dir < 0) best = closes[ArrayMinimum(closes)];
      double trail = NormalizeDouble(best - dir * InpTrailAtr * datr, _Digits);
      bool better = (dir > 0) ? (trail > sl + _Point) : (sl == 0 || trail < sl - _Point);
      if(better) trade.PositionModify(ticket, trail, tp);
      return;
   }

   // ---- look for a new entry
   if(halted || dayLocked || regime == 0) return;
   if((regime == 1 && !InpAllowLong) || (regime == -1 && !InpAllowShort)) return;

   double ema[], hi[], lo[], cl[];
   int n = InpPullback + 2;                         // bars 1..n (1 = just closed)
   if(CopyBuffer(hEma, 0, 1, n, ema) != n) return;
   if(CopyHigh(_Symbol, PERIOD_H4, 1, n, hi) != n) return;
   if(CopyLow(_Symbol, PERIOD_H4, 1, n, lo) != n) return;
   if(CopyClose(_Symbol, PERIOD_H4, 1, n, cl) != n) return;
   // arrays are oldest -> newest; last element = bar 1 (just closed), the one before = bar 2
   int k = n - 1;
   bool touchedL = false, touchedS = false;
   for(int j = k - InpPullback; j <= k; j++)
   {
      if(lo[j] <= ema[j]) touchedL = true;
      if(hi[j] >= ema[j]) touchedS = true;
   }
   bool longSig  = touchedL && cl[k] > ema[k] && cl[k] > hi[k - 1];
   bool shortSig = touchedS && cl[k] < ema[k] && cl[k] < lo[k - 1];
   int want = (regime == 1 && longSig) ? 1 : (regime == -1 && shortSig) ? -1 : 0;
   if(want == 0) return;

   // headroom: a full stop-out must not cross the guards
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   double dayPct   = (eq - dayStartEquity) / dayStartEquity * 100.0;
   double totalPct = (eq - InpInitialBalance) / InpInitialBalance * 100.0;
   if(dayPct - InpRiskPct <= -InpDailyGuardPct || totalPct - InpRiskPct <= -InpTotalGuardPct)
   {
      PrintFormat("RATP v2 %s: signal skipped, not enough room under the loss guards", _Symbol);
      return;
   }

   double stopDist = InpStopAtr * datr;
   double lots = LotsForRisk(eq * InpRiskPct / 100.0, stopDist);
   if(lots <= 0) { PrintFormat("RATP v2 %s: position too small for the minimum lot, skipped", _Symbol); return; }

   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   bool ok;
   if(want == 1)
      ok = trade.Buy(lots, _Symbol, 0.0, NormalizeDouble(ask - stopDist, _Digits), 0.0, "RATP v2 long");
   else
      ok = trade.Sell(lots, _Symbol, 0.0, NormalizeDouble(bid + stopDist, _Digits), 0.0, "RATP v2 short");
   PrintFormat("RATP v2 %s: %s %.2f lots, stop %.1f x daily ATR -> %s", _Symbol, want == 1 ? "BUY" : "SELL",
               lots, InpStopAtr, ok ? "sent" : "FAILED");
}

//+------------------------------------------------------------------+
void OnTick()
{
   UpdateGuards();
   datetime t = iTime(_Symbol, PERIOD_H4, 0);
   if(t != 0 && t != lastH4)
   {
      bool firstRun = (lastH4 == 0);
      lastH4 = t;
      if(!firstRun) OnNewH4();       // skip the bar the EA was attached on
      else
      {  // still manage an existing position straight away
         int d; if(OurPosition(d) != 0) OnNewH4();
      }
   }
   int r = Regime();
   string rs = (r == 1) ? "BULL - longs only" : (r == -1) ? "BEAR - shorts only" : (r == 0) ? "RANGE - no new trades" : "loading data";
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   Comment(StringFormat("RATP v2 | %s\nRegime: %s\nToday: %.2f%% | Total: %.2f%%\nStatus: %s",
           _Symbol, rs, (eq - dayStartEquity) / dayStartEquity * 100.0,
           (eq - InpInitialBalance) / InpInitialBalance * 100.0,
           halted ? haltReason : dayLocked ? "done for today" : "active"));
}
//+------------------------------------------------------------------+
