#property strict
#property version   "1.00"
#property description "KDJ demo using built-in iStochastic (MQL5)"

#include <Trade/Trade.mqh>

input string InpSymbol = "XAUUSDm";
input ENUM_TIMEFRAMES InpTF = PERIOD_M5;
input int InpKPeriod = 9;
input int InpDPeriod = 3;
input int InpSlowing = 3;
input ENUM_MA_METHOD InpMA = MODE_SMA;
input ENUM_STO_PRICE InpPriceField = STO_LOWHIGH;
input double InpLots = 0.01;
input int InpDeviationPoints = 30;
input int InpSLPoints = 600;
input int InpTPPoints = 1200;
input long InpMagic = 20260414;
input bool InpOnePositionOnly = true;

CTrade trade;
int g_stoch_handle = INVALID_HANDLE;
datetime g_last_bar_time = 0;

bool IsNewBar()
{
   MqlRates rates[];
   if(CopyRates(InpSymbol, InpTF, 0, 2, rates) < 2)
      return false;

   if(g_last_bar_time != rates[0].time)
   {
      g_last_bar_time = rates[0].time;
      return true;
   }
   return false;
}

bool GetKDJ(double &k_prev, double &d_prev, double &j_prev, double &k_cur, double &d_cur, double &j_cur)
{
   double k_buf[3]; // Stochastic main line = K
   double d_buf[3]; // Stochastic signal line = D

   ArraySetAsSeries(k_buf, true);
   ArraySetAsSeries(d_buf, true);

   // buffer 0: MAIN_LINE(K), buffer 1: SIGNAL_LINE(D)
   int c1 = CopyBuffer(g_stoch_handle, 0, 0, 3, k_buf);
   int c2 = CopyBuffer(g_stoch_handle, 1, 0, 3, d_buf);
   if(c1 < 3 || c2 < 3)
      return false;

   // 用已完成K线做信号: [2] -> 上一根已完成, [1] -> 当前刚完成
   k_prev = k_buf[2];
   d_prev = d_buf[2];
   j_prev = 3.0 * k_prev - 2.0 * d_prev;

   k_cur = k_buf[1];
   d_cur = d_buf[1];
   j_cur = 3.0 * k_cur - 2.0 * d_cur;

   return true;
}

bool HasPositionByMagic()
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(!PositionSelectByTicket(ticket)) continue;

      string sym = PositionGetString(POSITION_SYMBOL);
      long mg = PositionGetInteger(POSITION_MAGIC);
      if(sym == InpSymbol && mg == InpMagic)
         return true;
   }
   return false;
}

void OpenBySignal(const bool buy_signal, const bool sell_signal)
{
   if(InpOnePositionOnly && HasPositionByMagic())
      return;

   MqlTick tick;
   if(!SymbolInfoTick(InpSymbol, tick))
      return;

   int digits = (int)SymbolInfoInteger(InpSymbol, SYMBOL_DIGITS);
   double point = SymbolInfoDouble(InpSymbol, SYMBOL_POINT);

   trade.SetExpertMagicNumber(InpMagic);
   trade.SetDeviationInPoints(InpDeviationPoints);

   if(buy_signal)
   {
      double sl = NormalizeDouble(tick.ask - InpSLPoints * point, digits);
      double tp = NormalizeDouble(tick.ask + InpTPPoints * point, digits);
      trade.Buy(InpLots, InpSymbol, 0.0, sl, tp, "KDJ_Buy");
   }
   else if(sell_signal)
   {
      double sl = NormalizeDouble(tick.bid + InpSLPoints * point, digits);
      double tp = NormalizeDouble(tick.bid - InpTPPoints * point, digits);
      trade.Sell(InpLots, InpSymbol, 0.0, sl, tp, "KDJ_Sell");
   }
}

int OnInit()
{
   g_stoch_handle = iStochastic(InpSymbol, InpTF, InpKPeriod, InpDPeriod, InpSlowing, InpMA, InpPriceField);
   if(g_stoch_handle == INVALID_HANDLE)
   {
      Print("iStochastic handle create failed. err=", GetLastError());
      return INIT_FAILED;
   }

   Print("KDJ demo started. symbol=", InpSymbol, ", tf=", EnumToString(InpTF));
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   if(g_stoch_handle != INVALID_HANDLE)
   {
      IndicatorRelease(g_stoch_handle);
      g_stoch_handle = INVALID_HANDLE;
   }
}

void OnTick()
{
   if(!IsNewBar())
      return;

   double k_prev, d_prev, j_prev, k_cur, d_cur, j_cur;
   if(!GetKDJ(k_prev, d_prev, j_prev, k_cur, d_cur, j_cur))
      return;

   // 简单示例信号：J 上穿 K 且 K<20 视作超卖反转买；J 下穿 K 且 K>80 视作超买反转卖
   bool buy_signal = (j_prev <= k_prev && j_cur > k_cur && k_cur < 20.0);
   bool sell_signal = (j_prev >= k_prev && j_cur < k_cur && k_cur > 80.0);

   PrintFormat("KDJ: K=%.2f D=%.2f J=%.2f | buy=%s sell=%s", k_cur, d_cur, j_cur, (buy_signal ? "Y" : "N"), (sell_signal ? "Y" : "N"));

   OpenBySignal(buy_signal, sell_signal);
}
