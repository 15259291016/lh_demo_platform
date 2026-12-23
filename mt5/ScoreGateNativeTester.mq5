#property strict
#property description "Native strategy tester host for the Python Score Gate strategy"

input string Channel = "ScoreGateNative";
input int WaitSeconds = 45;
input int StopAfterMinutes = 0;
long sequence = 0;
long due = 0;
long first_tick = 0;
bool failed = false;

string D(double value) { return DoubleToString(value, 10); }
string I(long value) { return IntegerToString(value); }
string Key(string suffix) { return Channel + "." + suffix; }

bool Publish(string suffix, string value)
{
   string pending = Key(suffix + ".tmp");
   int handle = FileOpen(pending, FILE_WRITE | FILE_BIN | FILE_COMMON);
   if(handle == INVALID_HANDLE) return false;
   uchar bytes[];
   int size = StringToCharArray(value, bytes, 0, WHOLE_ARRAY, CP_UTF8) - 1;
   bool ok = FileWriteArray(handle, bytes, 0, size) == size;
   FileClose(handle);
   if(!ok) return false;
   ulong deadline=GetTickCount64()+2000;
   do
   {
      if(FileMove(pending, FILE_COMMON, Key(suffix), FILE_COMMON | FILE_REWRITE)) return true;
   }
   while(!IsStopped() && GetTickCount64()<deadline);
   Print("Cannot publish ", suffix, ": ", GetLastError());
   return false;
}

string Dispatch(string &p[])
{
   if(p[1] == "account")
      return D(AccountInfoDouble(ACCOUNT_BALANCE))+"\t"+D(AccountInfoDouble(ACCOUNT_EQUITY))+"\t"+D(AccountInfoDouble(ACCOUNT_MARGIN));
   if(p[1] == "symbol")
      return D(SymbolInfoDouble(_Symbol,SYMBOL_POINT))+"\t"+I(_Digits)+"\t"+
             D(SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_SIZE))+"\t"+D(SymbolInfoDouble(_Symbol,SYMBOL_TRADE_TICK_VALUE))+"\t"+
             D(SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MIN))+"\t"+D(SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_MAX))+"\t"+D(SymbolInfoDouble(_Symbol,SYMBOL_VOLUME_STEP))+"\t"+D(SymbolInfoDouble(_Symbol,SYMBOL_TRADE_CONTRACT_SIZE));
   string out = "";
   if(p[1] == "rates")
   {
      MqlRates rates[];
      int n = CopyRates(_Symbol,(ENUM_TIMEFRAMES)StringToInteger(p[2]),(int)StringToInteger(p[3]),(int)StringToInteger(p[4]),rates);
      if(n < 0) return "ERR";
      for(int j=0;j<n;j++)
         out += I(rates[j].time)+"\t"+D(rates[j].open)+"\t"+D(rates[j].high)+"\t"+D(rates[j].low)+"\t"+
                D(rates[j].close)+"\t"+I(rates[j].tick_volume)+"\t"+I(rates[j].spread)+"\t"+I(rates[j].real_volume)+"\n";
   }
   if(p[1] == "positions")
   {
      for(int j=0;j<PositionsTotal();j++)
      {
         ulong ticket=PositionGetTicket(j);
         if(ticket==0 || PositionGetString(POSITION_SYMBOL)!=_Symbol) continue;
         out += I(ticket)+"\t"+I(PositionGetInteger(POSITION_TYPE))+"\t"+D(PositionGetDouble(POSITION_VOLUME))+"\t"+
                D(PositionGetDouble(POSITION_PRICE_OPEN))+"\t"+D(PositionGetDouble(POSITION_PROFIT))+"\t"+
                D(PositionGetDouble(POSITION_SL))+"\t"+D(PositionGetDouble(POSITION_TP))+"\t"+
                I(PositionGetInteger(POSITION_TIME))+"\t"+I(PositionGetInteger(POSITION_MAGIC))+"\n";
      }
   }
   if(p[1] == "history")
   {
      if(!HistorySelect((datetime)StringToInteger(p[2]), (datetime)StringToInteger(p[3]))) return "ERR";
      for(int j=0;j<HistoryDealsTotal();j++)
      {
         ulong t = HistoryDealGetTicket(j);
         if(t==0) continue;
         out += I(t)+"\t"+I(HistoryDealGetInteger(t,DEAL_ORDER))+"\t"+I(HistoryDealGetInteger(t,DEAL_POSITION_ID))+"\t"+
                I(HistoryDealGetInteger(t,DEAL_TIME))+"\t"+I(HistoryDealGetInteger(t,DEAL_TYPE))+"\t"+I(HistoryDealGetInteger(t,DEAL_ENTRY))+"\t"+
                I(HistoryDealGetInteger(t,DEAL_MAGIC))+"\t"+D(HistoryDealGetDouble(t,DEAL_VOLUME))+"\t"+
                D(HistoryDealGetDouble(t,DEAL_PRICE))+"\t"+D(HistoryDealGetDouble(t,DEAL_PROFIT))+"\t"+
                D(HistoryDealGetDouble(t,DEAL_COMMISSION))+"\t"+D(HistoryDealGetDouble(t,DEAL_SWAP))+"\t"+D(HistoryDealGetDouble(t,DEAL_FEE))+"\n";
      }
   }
   if(p[1] == "order")
   {
      MqlTradeRequest req={};
      MqlTradeResult result={};
      req.symbol=_Symbol;
      req.action=(ENUM_TRADE_REQUEST_ACTIONS)StringToInteger(p[2]);
      if(req.action!=TRADE_ACTION_DEAL && req.action!=TRADE_ACTION_SLTP) return "ERR";
      req.position=(ulong)StringToInteger(p[3]);
      req.type=(ENUM_ORDER_TYPE)StringToInteger(p[4]);
      req.volume=StringToDouble(p[5]);
      req.price=StringToDouble(p[6]);
      req.sl=StringToDouble(p[7]);
      req.tp=StringToDouble(p[8]);
      req.deviation=(ulong)StringToInteger(p[9]);
      req.magic=(ulong)StringToInteger(p[10]);
      req.type_filling=ORDER_FILLING_IOC;
      req.comment=p[11];
      if(!OrderSend(req,result)) Print("ScoreGate tester order rejected: ",result.retcode," ",result.comment);
      return I(result.retcode)+"\t"+I(result.order)+"\t"+D(result.price)+"\t"+result.comment;
   }
   return out;
}

int OnInit()
{
   if(!MQLInfoInteger(MQL_TESTER) || MQLInfoInteger(MQL_OPTIMIZATION) || _Symbol!="XAUUSDm" ||
      AccountInfoString(ACCOUNT_CURRENCY)!="USD" || MathAbs(AccountInfoDouble(ACCOUNT_BALANCE)-500)>0.001)
      return INIT_FAILED;
   return INIT_SUCCEEDED;
}

void OnTick()
{
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol,tick) || tick.time_msc<due || failed) return;
   if(first_tick == 0) first_tick = tick.time_msc;
   if(StopAfterMinutes > 0 && tick.time_msc-first_tick >= (long)StopAfterMinutes*60000)
   {
      TesterStop();
      return;
   }
   if(!Publish("tick",I(++sequence)+"\t"+I(tick.time_msc)+"\t"+D(tick.bid)+"\t"+D(tick.ask)))
   {
      failed=true; ExpertRemove(); return;
   }
   ulong deadline=GetTickCount64()+1000*(ulong)WaitSeconds;
   while(!IsStopped() && GetTickCount64()<deadline)
   {
      int h=FileOpen(Key("request"),FILE_READ|FILE_BIN|FILE_COMMON|FILE_SHARE_READ);
      if(h!=INVALID_HANDLE)
      {
         uchar buffer[];
         FileReadArray(h,buffer);
         FileClose(h);
         FileDelete(Key("request"),FILE_COMMON);
         string p[];
         if(StringSplit(CharArrayToString(buffer,0,-1,CP_UTF8),'\t',p)<2)
            break;
         if(p[1]=="sleep")
         {
            due=tick.time_msc+(long)StringToInteger(p[2]);
            return;
         }
         if(!Publish("response",p[0]+"\n"+Dispatch(p))) break;
      }
      // Sleep() advances simulated time in MT5; keep this rendezvous on wall time.
      else
      {
         ulong pause=GetTickCount64()+1;
         while(GetTickCount64()<pause && !IsStopped()) {}
      }
   }
   Print("ScoreGate Python bridge stopped responding at cycle ",sequence);
   failed=true;
   ExpertRemove();
}

double OnTester()
{
   Publish("finished", I(sequence)+"\t"+D(TesterStatistics(STAT_PROFIT))+"\t"+
           I((long)TesterStatistics(STAT_TRADES))+"\t"+D(TesterStatistics(STAT_EQUITY_DD))+"\t"+I(failed));
   return failed ? -DBL_MAX : TesterStatistics(STAT_PROFIT);
}
