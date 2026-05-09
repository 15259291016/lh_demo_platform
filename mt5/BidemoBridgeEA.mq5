#property strict
#property version   "1.07"
#property description "Bidemo EA-Python bridge (FILE_COMMON) Day7 final"

input string BridgeSubdir = "bidemo_mt5_bridge";
input int PollMs = 300;

// Session filter (server time)
input bool EnableSessionFilter = false;
input int TradeStartHour = 8;   // inclusive
input int TradeEndHour   = 23;  // exclusive

// Risk defaults
input int DefaultDeviation = 20;

string g_commands_dir;
string g_results_dir;
string g_bridge_version = "1.07";
string g_build_tag = "day7_sltp_v2";

string JsonEscape(const string s)
{
   string out = s;
   StringReplace(out, "\\", "\\\\");
   StringReplace(out, "\"", "\\\"");
   StringReplace(out, "\r", "");
   StringReplace(out, "\n", "\\n");
   return out;
}

string ReadTextFileCommon(const string rel_path)
{
   int h = FileOpen(rel_path, FILE_READ | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE)
      return "";

   string content = "";
   while(!FileIsEnding(h))
      content += FileReadString(h);

   FileClose(h);
   return content;
}

bool WriteTextFileCommon(const string rel_path, const string content)
{
   string tmp = rel_path + ".tmp";
   int h = FileOpen(tmp, FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_COMMON);
   if(h == INVALID_HANDLE)
      return false;

   FileWriteString(h, content);
   FileClose(h);

   FileDelete(rel_path, FILE_COMMON);
   return FileMove(tmp, FILE_COMMON, rel_path, FILE_COMMON);
}

string JsonGetString(const string json, const string key)
{
   string k = "\"" + key + "\"";
   int p = StringFind(json, k);
   if(p < 0) return "";

   int c = StringFind(json, ":", p);
   if(c < 0) return "";

   int q1 = StringFind(json, "\"", c);
   if(q1 < 0) return "";
   int q2 = StringFind(json, "\"", q1 + 1);
   if(q2 < 0) return "";

   return StringSubstr(json, q1 + 1, q2 - q1 - 1);
}

double JsonGetNumber(const string json, const string key, const double defv)
{
   string k = "\"" + key + "\"";
   int p = StringFind(json, k);
   if(p < 0) return defv;

   int c = StringFind(json, ":", p);
   if(c < 0) return defv;

   int s = c + 1;
   while(s < (int)StringLen(json))
   {
      ushort ch = StringGetCharacter(json, s);
      if(ch!=' ' && ch!='\t' && ch!='\r' && ch!='\n') break;
      s++;
   }

   int e = s;
   while(e < (int)StringLen(json))
   {
      ushort ch = StringGetCharacter(json, e);
      if(!((ch>='0'&&ch<='9') || ch=='.' || ch=='-' || ch=='+')) break;
      e++;
   }

   if(e <= s) return defv;
   return StringToDouble(StringSubstr(json, s, e - s));
}

string BuildResult(const string command_id,
                   const bool ok,
                   const int retcode,
                   const long order_id,
                   const double price,
                   const string message,
                   const string where = "")
{
   return StringFormat(
      "{\"command_id\":\"%s\",\"ok\":%s,\"retcode\":%d,\"order\":%I64d,\"price\":%.5f,\"message\":\"%s\",\"where\":\"%s\",\"bridge_version\":\"%s\",\"ts\":%I64d}",
      command_id,
      (ok ? "true" : "false"),
      retcode,
      order_id,
      price,
      JsonEscape(message),
      JsonEscape(where),
      g_bridge_version,
      (long)TimeCurrent()
   );
}

bool IsTradingHour()
{
   if(!EnableSessionFilter)
      return true;

   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   int hour = dt.hour;

   if(TradeStartHour < TradeEndHour)
      return (hour >= TradeStartHour && hour < TradeEndHour);

   if(TradeStartHour > TradeEndHour)
      return (hour >= TradeStartHour || hour < TradeEndHour);

   return true; // equal => full day
}

bool SendWithFillFallback(MqlTradeRequest &req, MqlTradeResult &res)
{
   ENUM_ORDER_TYPE_FILLING fills[3] = { ORDER_FILLING_RETURN, ORDER_FILLING_IOC, ORDER_FILLING_FOK };
   bool sent = false;

   for(int i = 0; i < 3; i++)
   {
      req.type_filling = fills[i];
      sent = OrderSend(req, res);
      if(sent && (res.retcode == TRADE_RETCODE_DONE || res.retcode == TRADE_RETCODE_PLACED))
         return true;
   }

   return false;
}

bool HandlePlaceOrder(const string command_id, const string raw)
{
   string symbol = JsonGetString(raw, "symbol");
   string side = JsonGetString(raw, "side");
   StringToUpper(side);

   double lot = JsonGetNumber(raw, "lot", 0.01);
   int sl_points = (int)JsonGetNumber(raw, "sl_points", 300);
   int tp_points = (int)JsonGetNumber(raw, "tp_points", 600);
   int deviation = (int)JsonGetNumber(raw, "deviation", DefaultDeviation);
   long magic = (long)JsonGetNumber(raw, "magic", 0);
   string comment = JsonGetString(raw, "comment");

   if(symbol == "" || (side != "BUY" && side != "SELL"))
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, -1, 0, 0.0, "invalid payload", "HandlePlaceOrder"));

   if(!SymbolSelect(symbol, true))
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, -2, 0, 0.0, "symbol select failed", "HandlePlaceOrder"));

   MqlTick tick;
   if(!SymbolInfoTick(symbol, tick))
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, -3, 0, 0.0, "tick failed", "HandlePlaceOrder"));

   double point = SymbolInfoDouble(symbol, SYMBOL_POINT);
   int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

   // Day4: minimal stop distance protection
   int stops_level = (int)SymbolInfoInteger(symbol, SYMBOL_TRADE_STOPS_LEVEL);
   int freeze_level = (int)SymbolInfoInteger(symbol, SYMBOL_TRADE_FREEZE_LEVEL);

   // 基础最小距离 = stops_level + 缓冲
   int min_stop_points = stops_level + 20;

   // 对黄金/指数这类波动大品种给更大保底（经验值）
   if(min_stop_points < 100) min_stop_points = 100;

   // 若 freeze_level 更大，也要考虑
   if(min_stop_points < freeze_level + 10) min_stop_points = freeze_level + 10;

   // 金属品种（XAU/XAG）额外放大最小 stops，降低 10016 概率
   string s = symbol;
   StringToUpper(s);
   if(StringFind(s, "XAU") >= 0 || StringFind(s, "XAG") >= 0)
      min_stop_points = (int)(min_stop_points * 2);

   // 自动抬高用户传入值
   if(sl_points < min_stop_points) sl_points = min_stop_points;
   if(tp_points < min_stop_points) tp_points = min_stop_points;

   Print("stops adapt: symbol=", symbol,
         ", stops_level=", stops_level,
         ", freeze_level=", freeze_level,
         ", min_stop_points=", min_stop_points,
         ", use_sl_points=", sl_points,
         ", use_tp_points=", tp_points);

   MqlTradeRequest req;
   MqlTradeResult res;
   ZeroMemory(req);
   ZeroMemory(res);

   req.action = TRADE_ACTION_DEAL;
   req.symbol = symbol;
   req.volume = lot;
   req.deviation = deviation;
   req.magic = magic;
   req.comment = comment;
   req.type_time = ORDER_TIME_GTC;

   // 先裸单成交（不带 SL/TP），规避部分券商在开仓时附带 stops 返回 10016
   if(side == "BUY")
   {
      req.type = ORDER_TYPE_BUY;
      req.price = NormalizeDouble(tick.ask, digits);
   }
   else
   {
      req.type = ORDER_TYPE_SELL;
      req.price = NormalizeDouble(tick.bid, digits);
   }

   bool ok = SendWithFillFallback(req, res);
   if(!ok)
   {
      string msg_fail = "OrderSend failed or unsupported filling";
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, (int)res.retcode, (long)res.order, res.price, msg_fail, "HandlePlaceOrder.deal"));
   }

   // 成交后再补 SL/TP
   long pos_ticket = (long)res.order;
   if(PositionSelect(symbol))
      pos_ticket = (long)PositionGetInteger(POSITION_TICKET);

   double filled_price = res.price;

   bool sltp_ok = false;
   int sltp_ret = 0;
   string sltp_comment = "";

   int sl_pad_candidates[3] = {0, 100, 300};
   for(int k = 0; k < 3; k++)
   {
      int pad = sl_pad_candidates[k];
      int use_sl_points = sl_points + pad;
      int use_tp_points = tp_points + pad;

      double sl = 0.0;
      double tp = 0.0;
      if(side == "BUY")
      {
         sl = NormalizeDouble(filled_price - use_sl_points * point, digits);
         tp = NormalizeDouble(filled_price + use_tp_points * point, digits);
      }
      else
      {
         sl = NormalizeDouble(filled_price + use_sl_points * point, digits);
         tp = NormalizeDouble(filled_price - use_tp_points * point, digits);
      }

      MqlTradeRequest sreq;
      MqlTradeResult sres;
      ZeroMemory(sreq);
      ZeroMemory(sres);

      sreq.action = TRADE_ACTION_SLTP;
      sreq.symbol = symbol;
      sreq.position = pos_ticket;
      sreq.sl = sl;
      sreq.tp = tp;

      bool sent_sltp = OrderSend(sreq, sres);
      sltp_ret = (int)sres.retcode;
      sltp_comment = sres.comment;
      if(sent_sltp && (sres.retcode == TRADE_RETCODE_DONE || sres.retcode == TRADE_RETCODE_PLACED))
      {
         sltp_ok = true;
         break;
      }
   }

   string msg = sltp_ok ? "filled-then-sltp" : StringFormat("filled-sltp-failed:%d:%s", sltp_ret, sltp_comment);

   return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                              BuildResult(command_id, true, (int)res.retcode, (long)res.order, res.price, msg, "HandlePlaceOrder"));
}

bool HandleClosePosition(const string command_id, const string raw)
{
   long ticket = (long)JsonGetNumber(raw, "ticket", 0);
   if(ticket <= 0)
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, -10, 0, 0.0, "invalid ticket", "HandleClosePosition"));

   if(!PositionSelectByTicket((ulong)ticket))
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, -11, 0, 0.0, "position not found", "HandleClosePosition"));

   string symbol = PositionGetString(POSITION_SYMBOL);
   double volume = PositionGetDouble(POSITION_VOLUME);
   long ptype = PositionGetInteger(POSITION_TYPE);

   MqlTick tick;
   if(!SymbolInfoTick(symbol, tick))
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, -12, 0, 0.0, "tick failed", "HandleClosePosition"));

   int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

   MqlTradeRequest req;
   MqlTradeResult res;
   ZeroMemory(req);
   ZeroMemory(res);

   req.action = TRADE_ACTION_DEAL;
   req.symbol = symbol;
   req.volume = volume;
   req.position = ticket;
   req.deviation = 50;
   req.type_time = ORDER_TIME_GTC;

   if(ptype == POSITION_TYPE_BUY)
   {
      req.type = ORDER_TYPE_SELL;
      req.price = NormalizeDouble(tick.bid, digits);
   }
   else
   {
      req.type = ORDER_TYPE_BUY;
      req.price = NormalizeDouble(tick.ask, digits);
   }

   bool ok = SendWithFillFallback(req, res);
   string msg = ok ? res.comment : "OrderSend failed or unsupported filling";

   return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                              BuildResult(command_id, ok, (int)res.retcode, (long)res.order, res.price, msg, "HandleClosePosition"));
}

bool HandleCloseAllBySymbol(const string command_id, const string raw)
{
   string symbol = JsonGetString(raw, "symbol");
   if(symbol == "")
      return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                                 BuildResult(command_id, false, -20, 0, 0.0, "invalid symbol", "HandleCloseAllBySymbol"));

   int total = PositionsTotal();
   int closed = 0;
   int failed = 0;
   int last_retcode = 0;
   string closed_tickets_json = "[";
   string failed_tickets_json = "[";
   bool first_ticket = true;
   bool first_failed = true;

   for(int i = total - 1; i >= 0; i--)
   {
      ulong uticket = PositionGetTicket(i);
      if(uticket == 0)
         continue;

      if(!PositionSelectByTicket(uticket))
         continue;

      string psymbol = PositionGetString(POSITION_SYMBOL);
      if(psymbol != symbol)
         continue;

      long ticket = (long)uticket;
      double volume = PositionGetDouble(POSITION_VOLUME);
      long ptype = PositionGetInteger(POSITION_TYPE);

      MqlTick tick;
      if(!SymbolInfoTick(symbol, tick))
      {
         failed++;
         continue;
      }

      int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);

      MqlTradeRequest req;
      MqlTradeResult res;
      ZeroMemory(req);
      ZeroMemory(res);

      req.action = TRADE_ACTION_DEAL;
      req.symbol = symbol;
      req.volume = volume;
      req.position = ticket;
      req.deviation = 50;
      req.type_time = ORDER_TIME_GTC;

      if(ptype == POSITION_TYPE_BUY)
      {
         req.type = ORDER_TYPE_SELL;
         req.price = NormalizeDouble(tick.bid, digits);
      }
      else
      {
         req.type = ORDER_TYPE_BUY;
         req.price = NormalizeDouble(tick.ask, digits);
      }

      bool ok_one = SendWithFillFallback(req, res);
      last_retcode = (int)res.retcode;
      if(ok_one)
      {
         closed++;
         if(!first_ticket) closed_tickets_json += ",";
         closed_tickets_json += (string)ticket;
         first_ticket = false;
      }
      else
      {
         failed++;
         if(!first_failed) failed_tickets_json += ",";
         failed_tickets_json += StringFormat("{\"ticket\":%I64d,\"retcode\":%d,\"comment\":\"%s\"}", (long)ticket, (int)res.retcode, JsonEscape(res.comment));
         first_failed = false;
      }
   }

   closed_tickets_json += "]";
   failed_tickets_json += "]";

   bool ok = (failed == 0);
   string msg = StringFormat("close_all_by_symbol done: symbol=%s, closed=%d, failed=%d", symbol, closed, failed);

   string result_json = StringFormat(
      "{\"command_id\":\"%s\",\"ok\":%s,\"retcode\":%d,\"order\":0,\"price\":0.00000,\"message\":\"%s\",\"where\":\"%s\",\"bridge_version\":\"%s\",\"closed_tickets\":%s,\"failed_tickets\":%s,\"ts\":%I64d}",
      command_id,
      (ok ? "true" : "false"),
      last_retcode,
      JsonEscape(msg),
      "HandleCloseAllBySymbol",
      g_bridge_version,
      closed_tickets_json,
      failed_tickets_json,
      (long)TimeCurrent()
   );

   return WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json", result_json);
}

void ProcessOneFile(const string fname)
{
   string full_rel = g_commands_dir + "\\" + fname;
   string raw = ReadTextFileCommon(full_rel);
   if(raw == "")
      return;

   string command_id = JsonGetString(raw, "command_id");
   string action = JsonGetString(raw, "action");

   if(command_id == "" || action == "")
   {
      FileDelete(full_rel, FILE_COMMON);
      return;
   }

   bool ok = false;
   if(action == "PLACE_ORDER")
      ok = HandlePlaceOrder(command_id, raw);
   else if(action == "CLOSE_POSITION")
      ok = HandleClosePosition(command_id, raw);
   else if(action == "CLOSE_ALL_BY_SYMBOL")
      ok = HandleCloseAllBySymbol(command_id, raw);
   else
      ok = WriteTextFileCommon(g_results_dir + "\\" + command_id + ".json",
                               BuildResult(command_id, false, -100, 0, 0.0, "unsupported action", "ProcessOneFile"));

   if(ok)
      FileDelete(full_rel, FILE_COMMON);
}

void ScanCommands()
{
   string pattern = g_commands_dir + "\\*.json";
   string name;
   long h = FileFindFirst(pattern, name, FILE_COMMON);
   if(h == INVALID_HANDLE)
      return;

   while(true)
   {
      ProcessOneFile(name);
      if(!FileFindNext(h, name))
         break;
   }
   FileFindClose(h);
}

int OnInit()
{
   g_commands_dir = BridgeSubdir + "\\commands";
   g_results_dir = BridgeSubdir + "\\results";

   EventSetMillisecondTimer(PollMs);
   Print("BidemoBridgeEA(FILE_COMMON) started, build=", g_build_tag,
         ", subdir=", BridgeSubdir,
         ", poll=", PollMs,
         ", session_filter=", (EnableSessionFilter ? "on" : "off"),
         ", allowed=", TradeStartHour, "-", TradeEndHour,
         ", common_path=", TerminalInfoString(TERMINAL_COMMONDATA_PATH));
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("BidemoBridgeEA stopped, reason=", reason);
}

void OnTimer()
{
   if(!IsTradingHour())
      return;

   ScanCommands();
}

void OnTradeTransaction(const MqlTradeTransaction &trans,
                        const MqlTradeRequest &request,
                        const MqlTradeResult &result)
{
   // Day7: minimal execution audit log
   Print("OnTradeTransaction: type=", trans.type,
         ", order=", trans.order,
         ", deal=", trans.deal,
         ", symbol=", trans.symbol,
         ", price=", trans.price,
         ", volume=", trans.volume,
         ", req_action=", request.action,
         ", res_retcode=", result.retcode);
}
