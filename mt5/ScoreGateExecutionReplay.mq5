#property strict
#property description "Tester-only execution replay of Python Score Gate trade instructions"

#include <Trade/Trade.mqh>

input string Instructions = "ScoreGateExecutionReplay.csv";
input ulong Magic = 20260411;

struct Instruction
{
   datetime at;
   long source_position;
   int entry;
   ENUM_POSITION_TYPE side;
   double volume;
};

CTrade trade;
Instruction schedule[];
long source_position = 0;
ulong position_ticket = 0;
int cursor = 0;
int failed = 0;

int OnInit()
{
   if(!MQLInfoInteger(MQL_TESTER) || MQLInfoInteger(MQL_OPTIMIZATION) ||
      AccountInfoString(ACCOUNT_CURRENCY) != "USD" ||
      MathAbs(AccountInfoDouble(ACCOUNT_BALANCE) - 500.0) > 0.001)
      return INIT_FAILED;

   const int file = FileOpen(Instructions, FILE_READ | FILE_CSV | FILE_ANSI | FILE_COMMON, ',');
   if(file == INVALID_HANDLE)
   {
      Print("Instruction file unavailable: ", GetLastError());
      return INIT_FAILED;
   }
   while(!FileIsEnding(file))
   {
      string stamp = FileReadString(file);
      if(stamp == "")
         break;
      Instruction row;
      row.at = (datetime)StringToInteger(stamp);
      row.source_position = (long)FileReadNumber(file);
      row.entry = (int)FileReadNumber(file);
      row.side = (ENUM_POSITION_TYPE)(int)FileReadNumber(file);
      row.volume = FileReadNumber(file);
      int count = ArraySize(schedule);
      if(row.at <= 0 || row.source_position <= 0 || row.volume <= 0 ||
         (row.entry != 0 && row.entry != 1) ||
         (row.side != POSITION_TYPE_BUY && row.side != POSITION_TYPE_SELL) ||
         (count > 0 && row.at < schedule[count-1].at))
      {
         FileClose(file);
         return INIT_FAILED;
      }
      ArrayResize(schedule, count+1, 256);
      schedule[count] = row;
   }
   FileClose(file);
   trade.SetExpertMagicNumber(Magic);
   trade.SetTypeFillingBySymbol(_Symbol);
   Print("ScoreGate execution replay input rows: ", ArraySize(schedule));
   return ArraySize(schedule) > 0 ? INIT_SUCCEEDED : INIT_FAILED;
}

bool Execute(const Instruction &row)
{
   bool sent;
   if(row.entry == 0)
   {
      if(position_ticket != 0)
         return false;
      sent = trade.PositionOpen(_Symbol, row.side == POSITION_TYPE_BUY ? ORDER_TYPE_BUY : ORDER_TYPE_SELL,
                                row.volume, row.side == POSITION_TYPE_BUY ? SymbolInfoDouble(_Symbol, SYMBOL_ASK)
                                                                         : SymbolInfoDouble(_Symbol, SYMBOL_BID),
                                0, 0, "ScoreGate replay");
      if(!sent || trade.ResultRetcode() != TRADE_RETCODE_DONE || !PositionSelect(_Symbol))
         return false;
      position_ticket = (ulong)PositionGetInteger(POSITION_TICKET);
      source_position = row.source_position;
      return true;
   }
   if(row.source_position != source_position || !PositionSelectByTicket(position_ticket))
      return false;
   double volume = PositionGetDouble(POSITION_VOLUME);
   if(row.volume > volume + 1e-8)
      return false;
   bool full = row.volume >= volume - 1e-8;
   sent = full ? trade.PositionClose(position_ticket) : trade.PositionClosePartial(position_ticket, row.volume);
   if(!sent || trade.ResultRetcode() != TRADE_RETCODE_DONE)
      return false;
   if(full)
   {
      position_ticket = 0;
      source_position = 0;
   }
   return true;
}

void OnTick()
{
   while(cursor < ArraySize(schedule) && TimeCurrent() >= schedule[cursor].at)
   {
      if(!Execute(schedule[cursor]))
      {
         ++failed;
         Print("Replay stopped at row ", cursor+1, ": ", trade.ResultRetcodeDescription());
         ExpertRemove();
         return;
      }
      ++cursor;
   }
}

double OnTester()
{
   PrintFormat("ScoreGate replay rows=%d/%d failed=%d balance=%.2f",
               cursor, ArraySize(schedule), failed, AccountInfoDouble(ACCOUNT_BALANCE));
   return cursor == ArraySize(schedule) && failed == 0 ? TesterStatistics(STAT_PROFIT) : -DBL_MAX;
}
