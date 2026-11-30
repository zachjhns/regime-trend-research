//+------------------------------------------------------------------+
//|                                                    RATP_day.mq5  |
//|  Day-trading version: Asian-range breakout with the daily trend. |
//|  For FORWARD-TESTING on a demo / free-trial account.             |
//|                                                                  |
//|  Attach one copy to a chart of each market (XAUUSD, USDJPY,      |
//|  EURUSD, GBPUSD). Any chart timeframe works.                     |
//|                                                                  |
//|  Rules (same as src/day_research.py, variant A2):                |
//|   Trend (previous completed D1 bar): close vs SMA200 and the     |
//|     126-day return. Up = longs only, down = shorts only.         |
//|   Asian range: high/low of the H1 bars 00:00-06:00 London time.  |
//|     Skip the day if the range is wider than 1 x daily ATR(20).   |
//|   Entry: the FIRST H1 bar from 07:00-10:00 London that closes    |
//|     outside the range. Trade it only if it agrees with the trend.|
//|   Stop: the other side of the range. No fixed target.            |
//|   Exit: stop, or 16:00 New York time at the latest (flat daily). |
//|   One trade per market per day. Loss guards as in RATP_v2.       |
//+------------------------------------------------------------------+
#property copyright "Zachary Johanes - research tool, demo accounts only"
#property version   "1.00"

#include <Trade\Trade.mqh>

input group "Account / prop rules"
input double InpInitialBalance = 50000.0;  // Starting balance of the account
input double InpRiskPct        = 0.5;      // Risk per trade, % of equity
input double InpDailyGuardPct  = 2.0;      // Stop for the day at this loss %
input double InpTotalGuardPct  = 8.0;      // Stop completely at this loss %
input double InpTargetPct      = 8.0;      // Stop trading once this profit % is reached

input group "Strategy"
input bool   InpUseTrend    = true;    // Only trade breakouts in the daily trend direction
input double InpMaxRangeAtr = 1.0;     // Skip days whose Asian range is wider than x daily ATR(20)
input long   InpMagic       = 261130;  // Magic number (identifies this EA's trades)

CTrade   trade;
int      hSma = INVALID_HANDLE, hAtr = INVALID_HANDLE;
datetime lastH1 = 0, curLondonDay = 0;
bool     dayDone = false, rangeReady = false;
double   rangeHi = 0.0, rangeLo = 0.0;
string   dayNote = "";
int      curServerDay = -1;
double   dayStartEquity = 0.0;
bool     dayLocked = false, halted = false;
string   haltReason = "";

//+------------------------------------------------------------------+
//| Time helpers (London and New York clocks, daylight saving incl.) |
//+------------------------------------------------------------------+
datetime MakeDate(int y, int m, int d)
{
   MqlDateTime s;
   ZeroMemory(s);
   s.year = y; s.mon = m; s.day = d;
   return(StructToTime(s));
}

datetime NthSunday(int y, int m, int n)
{
   MqlDateTime s;
   TimeToStruct(MakeDate(y, m, 1), s);
   int first = 1 + (7 - s.day_of_week) % 7;
   return(MakeDate(y, m, first + 7 * (n - 1)));
}

datetime LastSunday(int y, int m)
{
   datetime last = ((m == 12) ? MakeDate(y + 1, 1, 1) : MakeDate(y, m + 1, 1)) - 86400;
   MqlDateTime s;
   TimeToStruct(last, s);
   return(last - s.day_of_week * 86400);
}

int YearOf(datetime t) { MqlDateTime s; TimeToStruct(t, s); return(s.year); }
int HourOf(datetime t) { MqlDateTime s; TimeToStruct(t, s); return(s.hour); }
datetime DayOf(datetime t) { long x = (long)t; return((datetime)(x - x % 86400)); }

datetime LondonTime(datetime utc)
{
   int y = YearOf(utc);
   bool dst = (utc >= LastSunday(y, 3) + 3600 && utc < LastSunday(y, 10) + 3600);
   return(utc + (dst ? 3600 : 0));
}

datetime NewYorkTime(datetime utc)
{
   int y = YearOf(utc);
   bool dst = (utc >= NthSunday(y, 3, 2) + 7 * 3600 && utc < NthSunday(y, 11, 1) + 6 * 3600);
   return(utc - (dst ? 4 : 5) * 3600);
}

// broker server time minus UTC, rounded to whole hours
int ServerOffset() { return((int)MathRound((double)(TimeTradeServer() - TimeGMT()) / 3600.0) * 3600); }

//+------------------------------------------------------------------+
int OnInit()
{
   trade.SetExpertMagicNumber((ulong)InpMagic);
   trade.SetDeviationInPoints(20);
   trade.SetTypeFillingBySymbol(_Symbol);
   hSma = iMA(_Symbol, PERIOD_D1, 200, 0, MODE_SMA, PRICE_CLOSE);
   hAtr = iATR(_Symbol, PERIOD_D1, 20);
   if(hSma == INVALID_HANDLE || hAtr == INVALID_HANDLE)
   {
      Print("RATP day: could not create indicators");
      return(INIT_FAILED);
   }
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   IndicatorRelease(hSma);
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

// +1 up trend, -1 down trend, 0 no trend, 99 = data not ready
int Trend()
{
   if(Bars(_Symbol, PERIOD_D1) < 210) return(99);
   double c1   = iClose(_Symbol, PERIOD_D1, 1);
   double cOld = iClose(_Symbol, PERIOD_D1, 127);
   double sma  = Buf(hSma, 1);
   if(c1 <= 0 || cOld <= 0 || sma == EMPTY_VALUE) return(99);
   double roc = c1 / cOld - 1.0;
   if(c1 > sma && roc > 0) return(1);
   if(c1 < sma && roc < 0) return(-1);
   return(0);
}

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
      if(trade.PositionClose(t)) PrintFormat("RATP day %s: closed position (%s)", _Symbol, why);
      else PrintFormat("RATP day %s: close failed (%s), error %d", _Symbol, why, GetLastError());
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
   double lots = MathFloor((riskMoney / (stopDist / tickSize * tickValue)) / step) * step;
   if(lots < vmin) return(0.0);
   return(MathMin(lots, vmax));
}

// did this EA already enter a trade on this market during this London day?
bool AlreadyTradedToday(datetime londonDay, int off)
{
   if(!HistorySelect(TimeCurrent() - 2 * 86400, TimeCurrent() + 3600)) return(false);
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong d = HistoryDealGetTicket(i);
      if(d == 0) continue;
      if(HistoryDealGetString(d, DEAL_SYMBOL) != _Symbol) continue;
      if(HistoryDealGetInteger(d, DEAL_MAGIC) != InpMagic) continue;
      if(HistoryDealGetInteger(d, DEAL_ENTRY) != DEAL_ENTRY_IN) continue;
      datetime utc = (datetime)HistoryDealGetInteger(d, DEAL_TIME) - off;
      if(DayOf(LondonTime(utc)) == londonDay) return(true);
   }
   return(false);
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
   if(dt.day_of_year != curServerDay)
   {
      curServerDay = dt.day_of_year;
      dayStartEquity = MathMax(eq, bal);
      dayLocked = false;
   }
   double dayPct   = (eq - dayStartEquity) / dayStartEquity * 100.0;
   double totalPct = (eq - InpInitialBalance) / InpInitialBalance * 100.0;
   if(!dayLocked && dayPct <= -InpDailyGuardPct) { dayLocked = true; CloseOurs("daily loss guard"); }
   if(!halted && totalPct <= -InpTotalGuardPct) { halted = true; haltReason = "total loss guard"; CloseOurs(haltReason); }
   if(!halted && totalPct >= InpTargetPct) { halted = true; haltReason = "profit target reached"; CloseOurs(haltReason); }
}

//+------------------------------------------------------------------+
//| Asian range of one London day; also reports whether a bar before |
//| `beforeHour` (07:00-10:00 window) already closed outside it      |
//+------------------------------------------------------------------+
bool BuildRange(datetime londonDay, int off, int beforeHour, double &hi, double &lo, bool &brokeEarlier)
{
   hi = -DBL_MAX; lo = DBL_MAX; brokeEarlier = false;
   int n = 0;
   double closes[]; int hours[];
   ArrayResize(closes, 0); ArrayResize(hours, 0);
   for(int sh = 1; sh <= 30; sh++)
   {
      datetime bt = iTime(_Symbol, PERIOD_H1, sh);
      if(bt == 0) break;
      datetime lt = LondonTime(bt - off);
      if(DayOf(lt) < londonDay) break;
      if(DayOf(lt) != londonDay) continue;
      int h = HourOf(lt);
      if(h <= 6)
      {
         hi = MathMax(hi, iHigh(_Symbol, PERIOD_H1, sh));
         lo = MathMin(lo, iLow(_Symbol, PERIOD_H1, sh));
         n++;
      }
      else if(h >= 7 && h < beforeHour)
      {
         int k = ArraySize(closes);
         ArrayResize(closes, k + 1); ArrayResize(hours, k + 1);
         closes[k] = iClose(_Symbol, PERIOD_H1, sh); hours[k] = h;
      }
   }
   if(n < 5) return(false);
   for(int k = 0; k < ArraySize(closes); k++)
      if(closes[k] > hi || closes[k] < lo) brokeEarlier = true;
   return(true);
}

//+------------------------------------------------------------------+
//| Main logic: once per new H1 bar (bar 1 = the bar that just closed)|
//+------------------------------------------------------------------+
void OnNewH1(int off, bool firstRun)
{
   datetime l1 = LondonTime(iTime(_Symbol, PERIOD_H1, 1) - off);
   datetime lday = DayOf(l1);
   int lh = HourOf(l1);
   if(lday != curLondonDay)
   {
      curLondonDay = lday;
      dayDone = AlreadyTradedToday(lday, off);
      rangeReady = false;
      dayNote = dayDone ? "already traded today" : "";
   }
   if(dayDone || lh < 7 || lh > 10) return;
   int dir;
   if(OurPosition(dir) != 0) { dayDone = true; return; }

   if(!rangeReady)
   {
      bool brokeEarlier;
      if(!BuildRange(lday, off, lh, rangeHi, rangeLo, brokeEarlier))
      { dayDone = true; dayNote = "not enough Asian-session bars"; return; }
      rangeReady = true;
      double datr = Buf(hAtr, 1);
      if(datr == EMPTY_VALUE || datr <= 0) { dayDone = true; dayNote = "daily ATR not ready"; return; }
      if(rangeHi - rangeLo > InpMaxRangeAtr * datr) { dayDone = true; dayNote = "Asian range too wide, no trade today"; return; }
      if(brokeEarlier) { dayDone = true; dayNote = "breakout happened while the EA was off"; return; }
   }

   double c1 = iClose(_Symbol, PERIOD_H1, 1);
   int want = (c1 > rangeHi) ? 1 : (c1 < rangeLo) ? -1 : 0;
   if(want == 0) return;
   dayDone = true;                                  // only the first breakout of the day counts
   if(firstRun) { dayNote = "breakout happened before the EA started"; return; }
   if(halted || dayLocked) { dayNote = "loss guard active, breakout skipped"; return; }
   int trend = Trend();
   if(InpUseTrend && trend != want) { dayNote = "breakout against the trend, skipped"; return; }

   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   double dayPct   = (eq - dayStartEquity) / dayStartEquity * 100.0;
   double totalPct = (eq - InpInitialBalance) / InpInitialBalance * 100.0;
   if(dayPct - InpRiskPct <= -InpDailyGuardPct || totalPct - InpRiskPct <= -InpTotalGuardPct)
   { dayNote = "not enough room under the loss guards, skipped"; return; }

   double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
   double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
   double entry = (want == 1) ? ask : bid;
   double stop  = NormalizeDouble((want == 1) ? rangeLo : rangeHi, _Digits);
   double stopDist = want * (entry - stop);
   double minDist = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * _Point;
   if(stopDist <= minDist) { dayNote = "price already at the stop, skipped"; return; }
   double lots = LotsForRisk(eq * InpRiskPct / 100.0, stopDist);
   if(lots <= 0) { dayNote = "position too small for the minimum lot, skipped"; return; }

   bool ok = (want == 1) ? trade.Buy(lots, _Symbol, 0.0, stop, 0.0, "RATP day long")
                         : trade.Sell(lots, _Symbol, 0.0, stop, 0.0, "RATP day short");
   dayNote = StringFormat("%s %.2f lots, stop %s -> %s", want == 1 ? "BUY" : "SELL", lots,
                          DoubleToString(stop, _Digits), ok ? "sent" : "FAILED");
   PrintFormat("RATP day %s: %s", _Symbol, dayNote);
}

//+------------------------------------------------------------------+
void OnTick()
{
   int off = ServerOffset();
   UpdateGuards();

   // end of day: flat by 16:00 New York, or as soon as the London date has changed
   int dir;
   ulong tk = OurPosition(dir);
   if(tk != 0 && PositionSelectByTicket(tk))
   {
      datetime nowUtc  = TimeGMT();
      datetime openUtc = (datetime)PositionGetInteger(POSITION_TIME) - off;
      if(HourOf(NewYorkTime(nowUtc)) >= 16 || DayOf(LondonTime(nowUtc)) != DayOf(LondonTime(openUtc)))
         CloseOurs("end of day");
   }

   datetime t = iTime(_Symbol, PERIOD_H1, 0);
   if(t != 0 && t != lastH1)
   {
      bool firstRun = (lastH1 == 0);
      lastH1 = t;
      OnNewH1(off, firstRun);
   }

   int tr = Trend();
   string ts = (tr == 1) ? "UP - longs only" : (tr == -1) ? "DOWN - shorts only" : (tr == 0) ? "NONE - no trades" : "loading data";
   string rs = rangeReady ? StringFormat("%s - %s", DoubleToString(rangeLo, _Digits), DoubleToString(rangeHi, _Digits))
                          : "waiting for London open";
   double eq = AccountInfoDouble(ACCOUNT_EQUITY);
   Comment(StringFormat("RATP day | %s (server UTC%+d)\nTrend: %s\nAsian range: %s\nToday: %.2f%% | Total: %.2f%%\nStatus: %s",
           _Symbol, off / 3600, ts, rs,
           (eq - dayStartEquity) / dayStartEquity * 100.0,
           (eq - InpInitialBalance) / InpInitialBalance * 100.0,
           halted ? haltReason : dayLocked ? "done for today (loss guard)" : (dayNote == "" ? "active" : dayNote)));
}
//+------------------------------------------------------------------+
