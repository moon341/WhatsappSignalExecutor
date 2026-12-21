//+------------------------------------------------------------------+
//|                                          SimpleSignalTrader.mq5 |
//|                     Simple file-watching signal trader example   |
//+------------------------------------------------------------------+
#property copyright "WhatsApp Signal Bridge"
#property version   "1.00"
#property strict

#include <Trade\Trade.mqh>

enum ENUM_TRADE_MODE
{
   TRADE_MODE_TRAILING = 0,   // Case 1: trailing SL + BE + TP shifting
   TRADE_MODE_BREAK_EVEN = 1, // Case 2: BE only, no trailing, fixed TP1
   TRADE_MODE_STEPWISE = 2    // Case 3: stepwise SL with TP switching
};

enum ENUM_STOP_LOSS_STRATEGY
{
   STOP_LOSS_STRATEGY_TRAILING = 0,
   STOP_LOSS_STRATEGY_STEPWISE = 1
};

input string SignalFileName = "signals.txt"; // relative to MQL5/Files or full path
input string TradeSymbol = "XAUUSD";          // symbol to trade; leave blank to use current chart symbol
input bool   EnableTrading   = true;          // true to actually send orders
input bool   EnableTrailingStop = true;        // legacy toggle: trailing stop enabled in trailing mode
input bool   EnableTpShift = true;             // enable TP advancement to the next TP level
input bool   UseMarketFallback = false;        // if no valid limit exists, use market entry instead of skipping
input ENUM_TRADE_MODE TradeMode = TRADE_MODE_TRAILING; // active stop/TP management mode
input ENUM_STOP_LOSS_STRATEGY StopLossStrategy = STOP_LOSS_STRATEGY_TRAILING; // stop-loss strategy
input double LotSize         = 0.01;
input bool   EnableTp1PartialClose = true; // open twice LotSize; close LotSize at TP1 and manage the remainder
input int    MagicNumber     = 12345;
input int    PollSeconds     = 1;              // check every second
input int    PendingOrderExpiryMinutes = 120; // 0 disables expiry; pending orders older than this are removed
input int    HoldSignalExpiryMinutes = 120;   // 0 disables expiry; queued signals older than this are removed
input int    EntryOffsetPoints = 2;           // direct price offset from entry_min/entry_max (legacy name; 0 disables offset)
input double TPShiftDistance = 1.00;           // shift TP to the next level when current TP is within this price distance
input double TrailingStopPrice = 7.00;        // fixed gold price distance in XAUUSD price units (0 disables trailing)
input double BreakEvenDistance = 7.00;         // distance required before moving SL to break-even
input double BreakEvenStepDistance = 1.00;      // extra BE step after the initial BE move

CTrade trade;
string  g_lastFileContent = "";
string  g_processedSignalIds[];
long    g_tpOrderTickets[];
string  g_tpLevelLists[];
int     g_tpIndexes[];
ulong   g_signalOrderTickets[];
string  g_signalOrderIds[];

struct PendingSignal
{
   string signalId;
   string signalLine;
   string side;
   string symbol;
   double entryMin;
   double entryMax;
   double sl;
   double tp;
   datetime createdAt;
   datetime expiryAt;
};

PendingSignal g_pendingSignals[];

void WriteEALog(const string message)
{
   int handle = FileOpen("ea_trade_log.txt", FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      handle = FileOpen("ea_trade_log.txt", FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      return;

   FileSeek(handle, 0, SEEK_END);
   string line = TimeToString(TimeCurrent(), TIME_DATE|TIME_SECONDS) + " | " + message + "\n";
   FileWriteString(handle, line);
   FileClose(handle);
}

string GetSignalHistoryFileName(const string signalId)
{
   string safeId = "";
   for(int i = 0; i < StringLen(signalId); i++)
   {
      ushort character = StringGetCharacter(signalId, i);
      bool safeCharacter = ((character >= 'a' && character <= 'z') ||
                            (character >= '0' && character <= '9') ||
                            character == '-');
      if(safeCharacter)
         safeId += StringSubstr(signalId, i, 1);
      else
         safeId += "~" + StringFormat("%04X", (int)character);
   }
   return("signal_" + safeId + ".log");
}

void WriteSignalHistory(const string signalId, const string message)
{
   if(StringLen(signalId) == 0)
      return;

   string fileName = GetSignalHistoryFileName(signalId);
   int handle = INVALID_HANDLE;
   if(FileIsExist(fileName))
      handle = FileOpen(fileName, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI);
   else
      handle = FileOpen(fileName, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      Print("SimpleSignalTrader: could not open per-signal history -> ", fileName, " error=", GetLastError());
      return;
   }

   FileSeek(handle, 0, SEEK_END);
   FileWriteString(handle, TimeToString(TimeCurrent(), TIME_DATE|TIME_SECONDS) + " | " + message + "\n");
   FileClose(handle);
}

void WriteSignalEvent(const string signalId, const string message)
{
   WriteEALog(message);
   WriteSignalHistory(signalId, message);
}

string GetSignalIdForTicket(const ulong ticket)
{
   for(int i = 0; i < ArraySize(g_signalOrderTickets); i++)
   {
      if(g_signalOrderTickets[i] == ticket)
         return(g_signalOrderIds[i]);
   }
   return("");
}

void WriteSignalHistoryForTicket(const ulong ticket, const string message)
{
   for(int i = 0; i < ArraySize(g_signalOrderTickets); i++)
   {
      if(g_signalOrderTickets[i] == ticket)
         WriteSignalHistory(g_signalOrderIds[i], message + "|signalId=" + g_signalOrderIds[i]);
   }
}

void WriteSignalEventForTicket(const ulong ticket, const string message)
{
   WriteEALog(message);
   WriteSignalHistoryForTicket(ticket, message);
}

void SaveSignalTicketMapping(const ulong ticket, const string signalId)
{
   if(ticket == 0 || StringLen(signalId) == 0)
      return;

   for(int i = 0; i < ArraySize(g_signalOrderTickets); i++)
   {
      if(g_signalOrderTickets[i] == ticket && g_signalOrderIds[i] == signalId)
         return;
   }
   int size = ArraySize(g_signalOrderTickets);
   ArrayResize(g_signalOrderTickets, size + 1);
   ArrayResize(g_signalOrderIds, size + 1);
   g_signalOrderTickets[size] = ticket;
   g_signalOrderIds[size] = signalId;

   int handle = INVALID_HANDLE;
   if(FileIsExist("signal_ticket_map.txt"))
      handle = FileOpen("signal_ticket_map.txt", FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI);
   else
      handle = FileOpen("signal_ticket_map.txt", FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      Print("SimpleSignalTrader: could not persist signal ticket mapping ticket=", ticket, " error=", GetLastError());
      WriteSignalHistory(signalId, "ticket_mapping_failed|ticket=" + IntegerToString((int)ticket));
      return;
   }

   FileSeek(handle, 0, SEEK_END);
   FileWriteString(handle, IntegerToString((int)ticket) + "|" + signalId + "\n");
   FileClose(handle);
}

void CopySignalTicketMappings(const ulong sourceTicket, const ulong targetTicket)
{
   if(sourceTicket == 0 || targetTicket == 0 || sourceTicket == targetTicket)
      return;

   int mappingCount = ArraySize(g_signalOrderTickets);
   for(int i = 0; i < mappingCount; i++)
   {
      if(g_signalOrderTickets[i] == sourceTicket)
         SaveSignalTicketMapping(targetTicket, g_signalOrderIds[i]);
   }
}

void LoadSignalTicketMappings()
{
   if(!FileIsExist("signal_ticket_map.txt"))
      return;

   int handle = FileOpen("signal_ticket_map.txt", FILE_READ | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      Print("SimpleSignalTrader: could not read signal ticket mappings error=", GetLastError());
      return;
   }

   while(!FileIsEnding(handle))
   {
      string line = FileReadString(handle);
      string parts[];
      if(StringSplit(line, '|', parts) != 2)
         continue;

      ulong ticket = (ulong)StringToInteger(parts[0]);
      string signalId = parts[1];
      if(ticket == 0 || StringLen(signalId) == 0)
         continue;

      bool found = false;
      for(int i = 0; i < ArraySize(g_signalOrderTickets); i++)
      {
         if(g_signalOrderTickets[i] == ticket && g_signalOrderIds[i] == signalId)
         {
            found = true;
            break;
         }
      }
      if(!found)
      {
         int size = ArraySize(g_signalOrderTickets);
         ArrayResize(g_signalOrderTickets, size + 1);
         ArrayResize(g_signalOrderIds, size + 1);
         g_signalOrderTickets[size] = ticket;
         g_signalOrderIds[size] = signalId;
      }
   }
   FileClose(handle);
}

void LogStopDecision(const string message, const ulong ticket = 0)
{
   Print("SimpleSignalTrader: ", message);
   if(ticket > 0 && PositionSelectByTicket(ticket))
   {
      ulong positionId = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
      CopySignalTicketMappings(positionId, ticket);
   }
   WriteSignalEventForTicket(ticket, message);
}

int FindTpRecordIndex(const long ticket)
{
   for(int i = 0; i < ArraySize(g_tpOrderTickets); i++)
   {
      if(g_tpOrderTickets[i] == ticket)
         return(i);
   }
   return(-1);
}

void SaveTpLevelsForOrder(const long ticket, const string tpField)
{
   if(ticket <= 0)
      return;

   string tpParts[];
   int tpCount = StringSplit(tpField, '/', tpParts);
   string serialized = "";
   for(int i = 0; i < tpCount; i++)
   {
      string value = tpParts[i];
      StringTrimLeft(value);
      StringTrimRight(value);
      if(StringLen(value) == 0)
         continue;
      if(StringLen(serialized) > 0)
         serialized += "/";
      serialized += value;
   }

   int idx = FindTpRecordIndex(ticket);
   if(idx >= 0)
   {
      g_tpLevelLists[idx] = serialized;
      g_tpIndexes[idx] = 0;
      return;
   }

   int size = ArraySize(g_tpOrderTickets);
   ArrayResize(g_tpOrderTickets, size + 1);
   ArrayResize(g_tpLevelLists, size + 1);
   ArrayResize(g_tpIndexes, size + 1);
   g_tpOrderTickets[size] = ticket;
   g_tpLevelLists[size] = serialized;
   g_tpIndexes[size] = 0;
}

void AdvanceTpIfCloseToMarket(const ulong ticket, const ENUM_POSITION_TYPE posType, const double currentStop, const double bid, const double ask)
{
   if(ticket == 0 || !EnableTpShift)
      return;

   if(TPShiftDistance <= 0)
      return;

   if(!PositionSelectByTicket(ticket))
      return;

   int idx = FindTpRecordIndex((long)ticket);
   if(idx < 0)
      return;

   string tpParts[];
   int tpCount = StringSplit(g_tpLevelLists[idx], '/', tpParts);
   if(tpCount <= 0)
      return;

   int activeIndex = g_tpIndexes[idx];
   if(activeIndex < 0)
      activeIndex = 0;

   // In partial-close mode TP1 is an execution milestone, not just a TP-shift
   // threshold. Wait for price to reach it before advancing to TP2.
   if(EnableTp1PartialClose && activeIndex == 0)
      return;

   if(activeIndex >= tpCount)
      return;

   double activeTarget = StringToDouble(tpParts[activeIndex]);
   double currentPrice = (posType == POSITION_TYPE_BUY) ? bid : ask;
   double distance = MathAbs(currentPrice - activeTarget);
   if(distance > TPShiftDistance)
      return;

   if(activeIndex + 1 >= tpCount)
      return;

   double nextTarget = StringToDouble(tpParts[activeIndex + 1]);
   bool ok = trade.PositionModify(ticket, currentStop, nextTarget);
   if(ok)
   {
      g_tpIndexes[idx] = activeIndex + 1;
      Print("SimpleSignalTrader: TP advanced ticket=", ticket,
            " from=", DoubleToString(activeTarget, Digits()),
            " to=", DoubleToString(nextTarget, Digits()),
            " market=", DoubleToString(currentPrice, Digits()),
            " distance=", DoubleToString(distance, Digits()));
      WriteSignalEventForTicket(ticket,
                                "tp_advanced|ticket=" + IntegerToString((int)ticket) +
                                "|from=" + DoubleToString(activeTarget, Digits()) +
                                "|to=" + DoubleToString(nextTarget, Digits()) +
                                "|market=" + DoubleToString(currentPrice, Digits()) +
                                "|distance=" + DoubleToString(distance, Digits()));
   }
   else
      WriteSignalEventForTicket(ticket,
                                "tp_advance_failed|ticket=" + IntegerToString((int)ticket) +
                                "|retcode=" + IntegerToString((int)trade.ResultRetcode()) +
                                "|comment=" + trade.ResultComment());
}

// At TP1 close one LotSize unit, then set the remaining position's TP to TP2.
// TP shifting and all stop management continue to operate on the remaining volume.
void CloseFirstLotAtTp1(const ulong ticket, const ENUM_POSITION_TYPE posType, const double bid, const double ask)
{
   if(!EnableTp1PartialClose || ticket == 0 || !PositionSelectByTicket(ticket))
      return;
   int idx = FindTpRecordIndex((long)ticket);
   if(idx < 0 || g_tpIndexes[idx] != 0)
      return;
   string levels[];
   int count = StringSplit(g_tpLevelLists[idx], '/', levels);
   if(count < 1)
      return;
   double tp1 = StringToDouble(levels[0]);
   double price = (posType == POSITION_TYPE_BUY) ? bid : ask;
   bool reached = (posType == POSITION_TYPE_BUY) ? price >= tp1 : price <= tp1;
   if(!reached)
      return;

   double volume = PositionGetDouble(POSITION_VOLUME);
   double closeVolume = LotSize > 0 ? LotSize : 0.01;
   double step = SymbolInfoDouble(PositionGetString(POSITION_SYMBOL), SYMBOL_VOLUME_STEP);
   double minVolume = SymbolInfoDouble(PositionGetString(POSITION_SYMBOL), SYMBOL_VOLUME_MIN);
   if(step <= 0) step = 0.01;
   closeVolume = MathFloor(closeVolume / step + 1e-8) * step;
   if(closeVolume < minVolume || volume - closeVolume < minVolume)
   {
      WriteSignalEventForTicket(ticket, "tp1_partial_close_skipped|reason=volume_constraints|position_volume=" + DoubleToString(volume, 2) + "|close_volume=" + DoubleToString(closeVolume, 2));
      return;
   }
   if(!trade.PositionClosePartial(ticket, closeVolume))
   {
      WriteSignalEventForTicket(ticket, "tp1_partial_close_failed|ticket=" + IntegerToString((int)ticket) + "|retcode=" + IntegerToString((int)trade.ResultRetcode()) + "|comment=" + trade.ResultComment());
      return;
   }
   g_tpIndexes[idx] = 1;
   double nextTp = (count > 1) ? StringToDouble(levels[1]) : 0.0;
   if(PositionSelectByTicket(ticket))
   {
      double stop = PositionGetDouble(POSITION_SL);
      if(!trade.PositionModify(ticket, stop, nextTp))
         WriteSignalEventForTicket(ticket, "tp1_remainder_tp_modify_failed|ticket=" + IntegerToString((int)ticket) + "|retcode=" + IntegerToString((int)trade.ResultRetcode()));
   }
   WriteSignalEventForTicket(ticket, "tp1_partial_closed|ticket=" + IntegerToString((int)ticket) + "|closed_volume=" + DoubleToString(closeVolume, 2) + "|remaining_volume=" + DoubleToString(volume-closeVolume, 2) + "|next_tp=" + DoubleToString(nextTp, Digits()));
}

void UpdateTpProgressForAllPositions()
{
   string tradeSymbol = GetTradeSymbol();
   int total = PositionsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(!PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != tradeSymbol)
         continue;

      ENUM_POSITION_TYPE posType = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      double currentStop = PositionGetDouble(POSITION_SL);
      double bid = SymbolInfoDouble(tradeSymbol, SYMBOL_BID);
      double ask = SymbolInfoDouble(tradeSymbol, SYMBOL_ASK);
      CloseFirstLotAtTp1(ticket, posType, bid, ask);
      AdvanceTpIfCloseToMarket(ticket, posType, currentStop, bid, ask);
   }
}

string GetTradeSymbol()
{
   if(StringLen(TradeSymbol) > 0)
      return(TradeSymbol);
   return(_Symbol);
}

void LogTradeSnapshot(const ulong ticket, const string symbol, const string side, const double openPrice, const double currentPrice, const double profit, const double profitPoints, const double sl, const double tp, const string status)
{
   if(ticket <= 0)
      return;

   double safeOpen = openPrice > 0 ? openPrice : currentPrice;
   double safeCurrent = currentPrice > 0 ? currentPrice : safeOpen;
   double safeProfit = profit;
   double safePoints = profitPoints;
   string event = "trade_snapshot|ticket=" + IntegerToString((int)ticket) +
                  "|symbol=" + symbol +
                  "|side=" + side +
                  "|open_price=" + DoubleToString(safeOpen, Digits()) +
                  "|current_price=" + DoubleToString(safeCurrent, Digits()) +
                  "|profit=" + DoubleToString(safeProfit, 2) +
                  "|profit_points=" + DoubleToString(safePoints, 2) +
                  "|sl=" + DoubleToString(sl, Digits()) +
                  "|tp=" + DoubleToString(tp, Digits()) +
                  "|status=" + status;
   WriteEALog(event);
}

void UpdateObservedPositionLog()
{
   static datetime lastSample = 0;
   datetime sampleTime = TimeCurrent();
   if(sampleTime == lastSample) return;
   lastSample = sampleTime;
   string tradeSymbol = GetTradeSymbol();
   static ulong lastObservedTickets[];
   ulong currentTickets[];
   int total = PositionsTotal();
   int activeCount = 0;

   for(int i = 0; i < total; i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(!PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != tradeSymbol)
         continue;

      ulong positionId = (ulong)PositionGetInteger(POSITION_IDENTIFIER);
      CopySignalTicketMappings(positionId, ticket);

      bool observedPreviously = false;
      for(int j = 0; j < ArraySize(lastObservedTickets); j++)
      {
         if(lastObservedTickets[j] == ticket)
         {
            observedPreviously = true;
            break;
         }
      }

      ArrayResize(currentTickets, activeCount + 1);
      currentTickets[activeCount] = ticket;
      activeCount++;

      ENUM_POSITION_TYPE posType = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      string side = (posType == POSITION_TYPE_BUY) ? "BUY" : "SELL";
      double openPrice = PositionGetDouble(POSITION_PRICE_OPEN);
      double currentPrice = (posType == POSITION_TYPE_BUY) ? SymbolInfoDouble(tradeSymbol, SYMBOL_BID) : SymbolInfoDouble(tradeSymbol, SYMBOL_ASK);
      double profit = PositionGetDouble(POSITION_PROFIT);
      double profitPoints = 0.0;
      double pointSize = SymbolInfoDouble(tradeSymbol, SYMBOL_POINT);
      if(pointSize > 0)
         profitPoints = ((currentPrice - openPrice) / pointSize) * ((posType == POSITION_TYPE_BUY) ? 1.0 : -1.0);

      LogTradeSnapshot(ticket, tradeSymbol, side, openPrice, currentPrice, profit, profitPoints,
                       PositionGetDouble(POSITION_SL), PositionGetDouble(POSITION_TP), "OPEN");
      if(!observedPreviously)
         WriteSignalHistoryForTicket(ticket,
                                     "position_observed_open|ticket=" + IntegerToString((int)ticket) +
                                     "|symbol=" + tradeSymbol +
                                     "|side=" + side +
                                     "|open_price=" + DoubleToString(openPrice, Digits()) +
                                     "|current_price=" + DoubleToString(currentPrice, Digits()) +
                                     "|sl=" + DoubleToString(PositionGetDouble(POSITION_SL), Digits()) +
                                     "|tp=" + DoubleToString(PositionGetDouble(POSITION_TP), Digits()));
   }

   for(int i = 0; i < ArraySize(lastObservedTickets); i++)
   {
      bool stillOpen = false;
      for(int j = 0; j < ArraySize(currentTickets); j++)
      {
         if(lastObservedTickets[i] == currentTickets[j])
         {
            stillOpen = true;
            break;
         }
      }

      if(!stillOpen)
      {
         ulong ticket = lastObservedTickets[i];
         HistorySelect(TimeCurrent() - 86400 * 30, TimeCurrent());
         double closePrice = 0.0, realized = 0.0;
         datetime closeTime = 0;
         for(int d = HistoryDealsTotal() - 1; d >= 0; d--)
         {
            ulong deal = HistoryDealGetTicket(d);
            if(deal == 0 || (ulong)HistoryDealGetInteger(deal, DEAL_POSITION_ID) != ticket) continue;
            ENUM_DEAL_ENTRY entry = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(deal, DEAL_ENTRY);
            if(entry == DEAL_ENTRY_OUT || entry == DEAL_ENTRY_OUT_BY)
            {
               datetime dt = (datetime)HistoryDealGetInteger(deal, DEAL_TIME);
               if(dt >= closeTime) { closeTime = dt; closePrice = HistoryDealGetDouble(deal, DEAL_PRICE); }
               realized += HistoryDealGetDouble(deal, DEAL_PROFIT) + HistoryDealGetDouble(deal, DEAL_SWAP) + HistoryDealGetDouble(deal, DEAL_COMMISSION);
            }
         }
         string closeEvent = "position_closed|ticket=" + IntegerToString((int)ticket) +
                             "|close_price=" + DoubleToString(closePrice, Digits()) +
                             "|realized_profit=" + DoubleToString(realized, 2) +
                             "|close_time=" + TimeToString(closeTime, TIME_DATE|TIME_SECONDS) +
                             "|status=CLOSED";
         WriteSignalEventForTicket(ticket, closeEvent);
      }
   }

   ArrayResize(lastObservedTickets, activeCount);
   for(int i = 0; i < activeCount; i++)
      lastObservedTickets[i] = currentTickets[i];
}

void UpdateBreakEvenStops()
{
   string tradeSymbol = GetTradeSymbol();
   int total = PositionsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(!PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != tradeSymbol)
         continue;

      ENUM_POSITION_TYPE posType = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      double openPrice = PositionGetDouble(POSITION_PRICE_OPEN);
      double currentStop = PositionGetDouble(POSITION_SL);
      double takeProfit = PositionGetDouble(POSITION_TP);
      double bid = SymbolInfoDouble(tradeSymbol, SYMBOL_BID);
      double ask = SymbolInfoDouble(tradeSymbol, SYMBOL_ASK);
      double currentPrice = (posType == POSITION_TYPE_BUY) ? bid : ask;
      double profitDistance = (posType == POSITION_TYPE_BUY) ? currentPrice - openPrice : openPrice - currentPrice;
      string side = (posType == POSITION_TYPE_BUY) ? "BUY" : "SELL";
      if(profitDistance <= 0)
      {
         LogStopDecision("BE|ID=" + IntegerToString((int)ticket) +
                         "|" + side +
                         "|opn=" + DoubleToString(openPrice, Digits()) +
                         "|bid=" + DoubleToString(bid, Digits()) +
                         "|ask=" + DoubleToString(ask, Digits()) +
                         "|curr_stp=" + DoubleToString(currentStop, Digits()) +
                         "|profit_dst=" + DoubleToString(profitDistance, Digits()) +
                         "|be_dst=" + DoubleToString(BreakEvenDistance, Digits()) +
                         "|be_stp_dst=" + DoubleToString(BreakEvenStepDistance, Digits()) +
                         "|dec=NO_CHANGE|reason=position_not_in_profit", ticket);
         continue;
      }

      double newStop = currentStop;
      bool beThresholdMet = (BreakEvenDistance > 0 && profitDistance >= BreakEvenDistance);
      bool stepThresholdMet = (BreakEvenStepDistance > 0 && profitDistance >= BreakEvenDistance + BreakEvenStepDistance);
      string beReason = (BreakEvenDistance <= 0) ? "disabled_by_distance" : "threshold_not_met";
      string stepReason = (BreakEvenStepDistance <= 0) ? "disabled_by_distance" : "threshold_not_met";

      if(beThresholdMet)
      {
         double bePrice = openPrice;
         if(posType == POSITION_TYPE_BUY)
         {
            if(currentStop == 0 || bePrice > currentStop)
            {
               newStop = bePrice;
               beReason = "advance_to_entry";
            }
            else
               beReason = "existing_stop_at_or_beyond_entry";
         }
         else if(currentStop == 0 || bePrice < currentStop)
         {
            newStop = bePrice;
            beReason = "advance_to_entry";
         }
         else
            beReason = "existing_stop_at_or_beyond_entry";
      }

      double stepPrice = openPrice + ((posType == POSITION_TYPE_BUY) ? BreakEvenStepDistance : -BreakEvenStepDistance);
      if(stepThresholdMet)
      {
         if(posType == POSITION_TYPE_BUY)
            newStop = MathMax(newStop, stepPrice);
         else
            newStop = MathMin(newStop, stepPrice);
         stepReason = "step_threshold_met";
      }

      if(newStop > 0 && newStop != currentStop)
      {
         LogStopDecision("BE|ID=" + IntegerToString((int)ticket) +
                         "|" + side +
                         "|opn=" + DoubleToString(openPrice, Digits()) +
                         "|bid=" + DoubleToString(bid, Digits()) +
                         "|ask=" + DoubleToString(ask, Digits()) +
                         "|curr_price=" + DoubleToString(currentPrice, Digits()) +
                         "|curr_stop=" + DoubleToString(currentStop, Digits()) +
                         "|profit_dst=" + DoubleToString(profitDistance, Digits()) +
                         "|be_dst=" + DoubleToString(BreakEvenDistance, Digits()) +
                         "|be_thr_met=" + (beThresholdMet ? "true" : "false") +
                         "|be_reas=" + beReason +
                         "|be_step_dst=" + DoubleToString(BreakEvenStepDistance, Digits()) +
                         "|step_thre=" + DoubleToString(BreakEvenDistance + BreakEvenStepDistance, Digits()) +
                         "|step_thre_met=" + (stepThresholdMet ? "true" : "false") +
                         "|step_new=" + DoubleToString(stepPrice, Digits()) +
                         "|step_reas=" + stepReason +
                         "|dec=MODIFY|proposed_stop=" + DoubleToString(newStop, Digits()), ticket);
         bool ok = trade.PositionModify(ticket, newStop, takeProfit);
         LogStopDecision("stop_modify_result|manager=BE|ticket=" + IntegerToString((int)ticket) +
                         "|success=" + (ok ? "true" : "false") +
                         "|retcode=" + IntegerToString((int)trade.ResultRetcode()) +
                         "|retcode_description=" + trade.ResultRetcodeDescription() +
                         "|requested_stop=" + DoubleToString(newStop, Digits()), ticket);
      }
      else
         LogStopDecision("BE|ID=" + IntegerToString((int)ticket) +
                         "|" + side +
                         "|opn=" + DoubleToString(openPrice, Digits()) +
                         "|curr_price=" + DoubleToString(currentPrice, Digits()) +
                         "|curr_stp=" + DoubleToString(currentStop, Digits()) +
                         "|profit_dst=" + DoubleToString(profitDistance, Digits()) +
                         "|be_dst=" + DoubleToString(BreakEvenDistance, Digits()) +
                         "|be_thr_met=" + (beThresholdMet ? "true" : "false") +
                         "|be_reas=" + beReason +
                         "|be_step_dst=" + DoubleToString(BreakEvenStepDistance, Digits()) +
                         "|step_thr=" + DoubleToString(BreakEvenDistance + BreakEvenStepDistance, Digits()) +
                         "|step_thre_met=" + (stepThresholdMet ? "true" : "false") +
                         "|step_new=" + DoubleToString(stepPrice, Digits()) +
                         "|step_reas=" + stepReason +
                         "|dec=NO_CHANGE|proposed_stop=" + DoubleToString(newStop, Digits()) +
                         "|reas=no_more_favorable_stop", ticket);
   }
}

void UpdateStepwiseStopLossManagement()
{
   string tradeSymbol = GetTradeSymbol();
   int total = PositionsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(!PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != tradeSymbol)
         continue;

      ENUM_POSITION_TYPE posType = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      double openPrice = PositionGetDouble(POSITION_PRICE_OPEN);
      double currentStop = PositionGetDouble(POSITION_SL);
      double takeProfit = PositionGetDouble(POSITION_TP);
      double bid = SymbolInfoDouble(tradeSymbol, SYMBOL_BID);
      double ask = SymbolInfoDouble(tradeSymbol, SYMBOL_ASK);
      double currentPrice = (posType == POSITION_TYPE_BUY) ? bid : ask;
      double profitDistance = (posType == POSITION_TYPE_BUY) ? currentPrice - openPrice : openPrice - currentPrice;
      string side = (posType == POSITION_TYPE_BUY) ? "BUY" : "SELL";
      double newStop = currentStop;

      bool beThresholdMet = (BreakEvenDistance > 0 && profitDistance >= BreakEvenDistance);
      bool stepThresholdMet = (BreakEvenStepDistance > 0 && profitDistance >= BreakEvenDistance + BreakEvenStepDistance);
      string beReason = (BreakEvenDistance <= 0) ? "disabled_by_distance" : "threshold_not_met";
      string stepReason = (BreakEvenStepDistance <= 0) ? "disabled_by_distance" : "threshold_not_met";
      if(beThresholdMet)
      {
         double bePrice = openPrice;
         if(posType == POSITION_TYPE_BUY)
         {
            if(currentStop == 0 || bePrice > currentStop)
            {
               newStop = bePrice;
               beReason = "advance_to_entry";
            }
            else
               beReason = "existing_stop_at_or_beyond_entry";
         }
         else if(currentStop == 0 || bePrice < currentStop)
         {
            newStop = bePrice;
            beReason = "advance_to_entry";
         }
         else
            beReason = "existing_stop_at_or_beyond_entry";
      }

      double stepPrice = openPrice + ((posType == POSITION_TYPE_BUY) ? BreakEvenStepDistance : -BreakEvenStepDistance);
      if(stepThresholdMet)
      {
         if(posType == POSITION_TYPE_BUY)
            newStop = MathMax(newStop, stepPrice);
         else
            newStop = MathMin(newStop, stepPrice);
         stepReason = "step_threshold_met";
      }

      double targetLevel = 0.0;
      bool targetLevelAvailable = false;
      bool targetLevelAdvancesStop = false;
      int idx = FindTpRecordIndex((long)ticket);
      if(idx >= 0)
      {
         string tpParts[];
         int tpCount = StringSplit(g_tpLevelLists[idx], '/', tpParts);
         if(tpCount > 1)
         {
            int activeIndex = g_tpIndexes[idx];
            if(activeIndex > 0 && activeIndex < tpCount)
            {
               targetLevel = StringToDouble(tpParts[activeIndex - 1]);
               targetLevelAvailable = true;
               if(posType == POSITION_TYPE_BUY)
               {
                  if(currentStop == 0 || targetLevel > currentStop)
                  {
                     newStop = MathMax(newStop, targetLevel);
                     targetLevelAdvancesStop = true;
                  }
               }
               else if(currentStop == 0 || targetLevel < currentStop)
               {
                  newStop = MathMin(newStop, targetLevel);
                  targetLevelAdvancesStop = true;
               }
            }
         }
      }

      if(newStop > 0 && newStop != currentStop)
      {
         LogStopDecision("stop_decision|manager=STEPWISE|ticket=" + IntegerToString((int)ticket) +
                         "|side=" + side +
                         "|open=" + DoubleToString(openPrice, Digits()) +
                         "|current_price=" + DoubleToString(currentPrice, Digits()) +
                         "|current_stop=" + DoubleToString(currentStop, Digits()) +
                         "|profit_distance=" + DoubleToString(profitDistance, Digits()) +
                         "|be_distance=" + DoubleToString(BreakEvenDistance, Digits()) +
                         "|be_threshold_met=" + (beThresholdMet ? "true" : "false") +
                         "|be_reason=" + beReason +
                         "|be_step_distance=" + DoubleToString(BreakEvenStepDistance, Digits()) +
                         "|step_threshold_met=" + (stepThresholdMet ? "true" : "false") +
                         "|step_candidate=" + DoubleToString(stepPrice, Digits()) +
                         "|step_reason=" + stepReason +
                         "|target_level_available=" + (targetLevelAvailable ? "true" : "false") +
                         "|target_level=" + DoubleToString(targetLevel, Digits()) +
                         "|target_level_advances_stop=" + (targetLevelAdvancesStop ? "true" : "false") +
                         "|decision=MODIFY|proposed_stop=" + DoubleToString(newStop, Digits()), ticket);
         bool ok = trade.PositionModify(ticket, newStop, takeProfit);
         LogStopDecision("stop_modify_result|manager=STEPWISE|ticket=" + IntegerToString((int)ticket) +
                         "|success=" + (ok ? "true" : "false") +
                         "|retcode=" + IntegerToString((int)trade.ResultRetcode()) +
                         "|retcode_description=" + trade.ResultRetcodeDescription() +
                         "|requested_stop=" + DoubleToString(newStop, Digits()), ticket);
      }
      else
         LogStopDecision("stop_decision|manager=STEPWISE|ticket=" + IntegerToString((int)ticket) +
                         "|side=" + side +
                         "|open=" + DoubleToString(openPrice, Digits()) +
                         "|current_price=" + DoubleToString(currentPrice, Digits()) +
                         "|current_stop=" + DoubleToString(currentStop, Digits()) +
                         "|profit_distance=" + DoubleToString(profitDistance, Digits()) +
                         "|be_distance=" + DoubleToString(BreakEvenDistance, Digits()) +
                         "|be_threshold_met=" + (beThresholdMet ? "true" : "false") +
                         "|be_reason=" + beReason +
                         "|be_step_distance=" + DoubleToString(BreakEvenStepDistance, Digits()) +
                         "|step_threshold_met=" + (stepThresholdMet ? "true" : "false") +
                         "|step_candidate=" + DoubleToString(stepPrice, Digits()) +
                         "|step_reason=" + stepReason +
                         "|target_level_available=" + (targetLevelAvailable ? "true" : "false") +
                         "|target_level=" + DoubleToString(targetLevel, Digits()) +
                         "|target_level_advances_stop=" + (targetLevelAdvancesStop ? "true" : "false") +
                         "|decision=NO_CHANGE|proposed_stop=" + DoubleToString(newStop, Digits()) +
                         "|reason=no_more_favorable_stop", ticket);
   }
}

void UpdatePositionManagement()
{
   // Break-even must be monitored for every active trade, even if the EA has just
   // started or the signal file is empty. This logic only depends on current price vs.
   // the open price, not on saved TP arrays or prior signal history.
   UpdateBreakEvenStops();

   if(TradeMode != TRADE_MODE_BREAK_EVEN && EnableTpShift)
      UpdateTpProgressForAllPositions();

   if(TradeMode == TRADE_MODE_TRAILING)
   {
      if(EnableTrailingStop && StopLossStrategy == STOP_LOSS_STRATEGY_TRAILING)
         UpdateTrailingStops();
   }
   else if(TradeMode == TRADE_MODE_BREAK_EVEN)
   {
   }
   else if(TradeMode == TRADE_MODE_STEPWISE)
   {
      if(StopLossStrategy == STOP_LOSS_STRATEGY_STEPWISE)
         UpdateStepwiseStopLossManagement();
   }

   UpdateObservedPositionLog();
}

bool IsSignalAlreadyProcessed(const string signalId)
{
   for(int i = 0; i < ArraySize(g_processedSignalIds); i++)
   {
      if(g_processedSignalIds[i] == signalId)
         return(true);
   }
   return(false);
}

bool IsSignalPending(const string signalId)
{
   for(int i = 0; i < ArraySize(g_pendingSignals); i++)
   {
      if(g_pendingSignals[i].signalId == signalId)
         return(true);
   }
   return(false);
}

int FindPendingSignalIndex(const string signalId)
{
   for(int i = 0; i < ArraySize(g_pendingSignals); i++)
   {
      if(g_pendingSignals[i].signalId == signalId)
         return(i);
   }
   return(-1);
}

void RemovePendingSignal(const string signalId)
{
   int idx = FindPendingSignalIndex(signalId);
   if(idx < 0)
      return;

   int last = ArraySize(g_pendingSignals) - 1;
   if(idx != last)
      g_pendingSignals[idx] = g_pendingSignals[last];
   ArrayResize(g_pendingSignals, last);
}

bool SavePendingSignal(const string signalId, const string side, const string symbol, const double entryMin, const double entryMax, const double sl, const double tp, const string signalLine)
{
   if(StringLen(signalId) == 0)
      return(false);
   if(IsSignalPending(signalId))
      return(false);

   datetime now = TimeCurrent();
   datetime expiry = 0;
   if(HoldSignalExpiryMinutes > 0)
      expiry = now + (datetime)(HoldSignalExpiryMinutes * 60);
   else if(PendingOrderExpiryMinutes > 0)
      expiry = now + (datetime)(PendingOrderExpiryMinutes * 60);

   int size = ArraySize(g_pendingSignals);
   ArrayResize(g_pendingSignals, size + 1);
   g_pendingSignals[size].signalId = signalId;
   g_pendingSignals[size].signalLine = signalLine;
   g_pendingSignals[size].side = side;
   g_pendingSignals[size].symbol = symbol;
   g_pendingSignals[size].entryMin = entryMin;
   g_pendingSignals[size].entryMax = entryMax;
   g_pendingSignals[size].sl = sl;
   g_pendingSignals[size].tp = tp;
   g_pendingSignals[size].createdAt = now;
   g_pendingSignals[size].expiryAt = expiry;

   Print("SimpleSignalTrader: waiting signal signalId=", signalId,
         " side=", side,
         " entryMin=", DoubleToString(entryMin, Digits()),
         " entryMax=", DoubleToString(entryMax, Digits()),
         " entryOffsetPoints=", EntryOffsetPoints,
         " expiresAt=", expiry > 0 ? TimeToString(expiry, TIME_DATE|TIME_MINUTES) : "never");
   return(true);
}

string GetProcessedSignalFileName()
{
   string processedFile = SignalFileName;
   int pos = StringFind(processedFile, ".txt");
   if(pos > 0)
      processedFile = StringSubstr(processedFile, 0, pos) + ".processed.txt";
   return(processedFile);
}

bool LoadProcessedSignalIdsFromFile()
{
   string processedFile = GetProcessedSignalFileName();
   if(!FileIsExist(processedFile))
   {
      Print("SimpleSignalTrader: no processed signal ledger found: ", processedFile);
      return(true);
   }

   int handle = FileOpen(processedFile, FILE_READ | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      Print("SimpleSignalTrader: could not read processed ledger -> ", processedFile, " error=", GetLastError());
      return(false);
   }

   int loadedCount = 0;
   while(!FileIsEnding(handle))
   {
      string line = FileReadString(handle);
      StringTrimLeft(line);
      StringTrimRight(line);
      if(StringLen(line) == 0)
         continue;

      string parts[];
      int partCount = StringSplit(line, '|', parts);
      string signalId = (partCount > 0) ? parts[0] : "";
      StringTrimLeft(signalId);
      StringTrimRight(signalId);
      if(StringLen(signalId) == 0 || IsSignalAlreadyProcessed(signalId))
         continue;

      int size = ArraySize(g_processedSignalIds);
      ArrayResize(g_processedSignalIds, size + 1);
      g_processedSignalIds[size] = signalId;
      loadedCount++;
   }
   FileClose(handle);

   Print("SimpleSignalTrader: loaded ", loadedCount, " processed signal IDs from ledger: ", processedFile);
   return(true);
}

void AppendProcessedSignalIdToFile(const string signalId)
{
   if(StringLen(signalId) == 0)
      return;

   string processedFile = GetProcessedSignalFileName();

   int handle = FileOpen(processedFile, FILE_READ | FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      handle = FileOpen(processedFile, FILE_WRITE | FILE_TXT | FILE_ANSI);
      if(handle == INVALID_HANDLE)
      {
         Print("SimpleSignalTrader: could not open processed ledger -> ", processedFile, " error=", GetLastError());
         return;
      }
   }

   FileSeek(handle, 0, SEEK_END);
   FileWriteString(handle, signalId + "\n");
   FileClose(handle);
   Print("SimpleSignalTrader: wrote processed signal ID to ledger: ", processedFile, " id=", signalId);
}

void MarkSignalProcessed(const string signalId)
{
   if(StringLen(signalId) == 0)
      return;

   if(IsSignalAlreadyProcessed(signalId))
      return;

   int size = ArraySize(g_processedSignalIds);
   ArrayResize(g_processedSignalIds, size + 1);
   g_processedSignalIds[size] = signalId;
   AppendProcessedSignalIdToFile(signalId);
   WriteSignalEvent(signalId, "processed_signal|signalId=" + signalId);
}

void ClearSignalFilesAtStartup()
{
   int handle = FileOpen(SignalFileName, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle != INVALID_HANDLE)
   {
      FileWriteString(handle, "");
      FileClose(handle);
      Print("SimpleSignalTrader: cleared startup signal queue: ", SignalFileName);
   }
   else
   {
      Print("SimpleSignalTrader: could not clear signal queue ", SignalFileName, " error=", GetLastError());
   }

   Print("SimpleSignalTrader: left processed ledger intact; monitor.py is responsible for clearing processed entries alongside signals.txt");
}

//+------------------------------------------------------------------+
int OnInit()
{
   Print("SimpleSignalTrader: initializing");
   WriteEALog("ea_log_test|status=active|path=ea_trade_log.txt");
   WriteEALog("ea_started|status=initializing");
   LoadSignalTicketMappings();
   WriteEALog("stop_management_config|trade_mode=" + IntegerToString((int)TradeMode) +
              "|stop_loss_strategy=" + IntegerToString((int)StopLossStrategy) +
              "|enable_trailing=" + (EnableTrailingStop ? "true" : "false") +
              "|trailing_stop_price=" + DoubleToString(TrailingStopPrice, Digits()) +
              "|zero_trailing_distance_disables=true" +
              "|break_even_distance=" + DoubleToString(BreakEvenDistance, Digits()) +
              "|break_even_step_distance=" + DoubleToString(BreakEvenStepDistance, Digits()));
   if(!LoadProcessedSignalIdsFromFile())
      return(INIT_FAILED);

   ClearSignalFilesAtStartup();

   int timerSeconds = PollSeconds;
   if(timerSeconds < 1)
      timerSeconds = 1;

   trade.SetExpertMagicNumber(MagicNumber);
   EventSetTimer(timerSeconds);
   Print("SimpleSignalTrader: watching file -> ", SignalFileName, " timerSeconds=", timerSeconds);

   // Always rescan active positions on startup so already-open trades are evaluated
   // for BE movement, even when there are no new queued signals.
   if(PositionsTotal() > 0)
   {
      Print("SimpleSignalTrader: startup scan active positions, total=", PositionsTotal());
      UpdatePositionManagement();
   }

   return(INIT_SUCCEEDED);
}

//+------------------------------------------------------------------+
void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("SimpleSignalTrader: stopped reason=", reason);
}

//+------------------------------------------------------------------+
void UpdateTrailingStops()
{
   if(!EnableTrailingStop)
      return;

   if(TrailingStopPrice <= 0)
   {
      static bool zeroDistanceLogged = false;
      if(!zeroDistanceLogged)
      {
         LogStopDecision("TRAIL|dec=DISABLED|reason=trailing_stop_price_not_positive|trailing_stop_price=" +
                         DoubleToString(TrailingStopPrice, Digits()));
         zeroDistanceLogged = true;
      }
      return;
   }

   string tradeSymbol = GetTradeSymbol();
   int total = PositionsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;

      if(!PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != tradeSymbol)
         continue;

      ENUM_POSITION_TYPE posType = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      double openPrice = PositionGetDouble(POSITION_PRICE_OPEN);
      double currentStop = PositionGetDouble(POSITION_SL);
      double takeProfit = PositionGetDouble(POSITION_TP);
      double bid = SymbolInfoDouble(tradeSymbol, SYMBOL_BID);
      double ask = SymbolInfoDouble(tradeSymbol, SYMBOL_ASK);
      double trailDistance = TrailingStopPrice;
      double newStop = currentStop;
      double profitDistance = 0.0;
      double candidate = 0.0;
      bool thresholdMet = false;
      bool candidateAdvancesStop = false;
      string side = (posType == POSITION_TYPE_BUY) ? "BUY" : "SELL";

      if(posType == POSITION_TYPE_BUY)
      {
         profitDistance = bid - openPrice;
         thresholdMet = (profitDistance > trailDistance);
         if(thresholdMet)
         {
            candidate = bid - trailDistance;
            if(currentStop == 0 || candidate > currentStop)
            {
               newStop = candidate;
               candidateAdvancesStop = true;
            }
         }
      }
      else if(posType == POSITION_TYPE_SELL)
      {
         profitDistance = openPrice - ask;
         thresholdMet = (profitDistance > trailDistance);
         if(thresholdMet)
         {
            candidate = ask + trailDistance;
            if(currentStop == 0 || candidate < currentStop)
            {
               newStop = candidate;
               candidateAdvancesStop = true;
            }
         }
      }

      if(newStop > 0 && newStop != currentStop)
      {
         LogStopDecision("TRAIL|ticket=" + IntegerToString((int)ticket) +
                         "|" + side +
                         "|opn=" + DoubleToString(openPrice, Digits()) +
                         "|bid=" + DoubleToString(bid, Digits()) +
                         "|ask=" + DoubleToString(ask, Digits()) +
                         "|cur_stp=" + DoubleToString(currentStop, Digits()) +
                         "|profit_dst=" + DoubleToString(profitDistance, Digits()) +
                         "|trail_dst=" + DoubleToString(trailDistance, Digits()) +
                         "|thr_met=" + (thresholdMet ? "true" : "false") +
                         "|new_stp=" + DoubleToString(candidate, Digits()) +
                         "|new_ad_stp=" + (candidateAdvancesStop ? "true" : "false") +
                         "|dec=MODIFY|proposed_stop=" + DoubleToString(newStop, Digits()), ticket);
         bool ok = trade.PositionModify(ticket, newStop, takeProfit);
         LogStopDecision("stop_modify_result|manager=TRAILING|ticket=" + IntegerToString((int)ticket) +
                         "|success=" + (ok ? "true" : "false") +
                         "|retcode=" + IntegerToString((int)trade.ResultRetcode()) +
                         "|retcode_description=" + trade.ResultRetcodeDescription() +
                         "|requested_stp=" + DoubleToString(newStop, Digits()), ticket);
      }
      else
         LogStopDecision("TRAIL|ID=" + IntegerToString((int)ticket) +
                         "|side=" + side +
                         "|open=" + DoubleToString(openPrice, Digits()) +
                         "|bid=" + DoubleToString(bid, Digits()) +
                         "|ask=" + DoubleToString(ask, Digits()) +
                         "|curr_stp=" + DoubleToString(currentStop, Digits()) +
                         "|profit_dst=" + DoubleToString(profitDistance, Digits()) +
                         "|trail_dst=" + DoubleToString(trailDistance, Digits()) +
                         "|thr_met=" + (thresholdMet ? "true" : "false") +
                         "|new_stp=" + DoubleToString(candidate, Digits()) +
                         "|new_ad_stp=" + (candidateAdvancesStop ? "true" : "false") +
                         "|dec=NO_CHANGE|reason=" + (thresholdMet ? "candidate_not_more_favorable" : "profit_not_above_trail_distance"), ticket);
   }
}

void RemoveExpiredPendingOrders()
{
   if(PendingOrderExpiryMinutes <= 0)
      return;

   datetime now = TimeCurrent();
   long expireSeconds = (long)PendingOrderExpiryMinutes * 60;

   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0)
         continue;

      // Use the default MQL5 overload; no SELECT_BY_TICKET / MODE_TRADES constants needed
      if(!OrderSelect(ticket))
         continue;

      long orderMagic = (long)OrderGetInteger(ORDER_MAGIC);
      if(orderMagic != (long)MagicNumber)
         continue;

      int type = (int)OrderGetInteger(ORDER_TYPE);
      if(type != ORDER_TYPE_BUY_LIMIT && type != ORDER_TYPE_SELL_LIMIT &&
         type != ORDER_TYPE_BUY_STOP && type != ORDER_TYPE_SELL_STOP)
         continue;

      datetime openedAt = (datetime)OrderGetInteger(ORDER_TIME_SETUP);
      long ageSeconds = (long)(now - openedAt);

      if(ageSeconds > expireSeconds)
      {
         bool ok = trade.OrderDelete(ticket);
         Print("SimpleSignalTrader: removed expired pending order ticket=", ticket,
               " ageSec=", ageSeconds, " success=", ok);
         string signalId = GetSignalIdForTicket(ticket);
         WriteSignalEvent(signalId, "pending_order_expiry_delete|ticket=" + IntegerToString((int)ticket) +
                          "|age_seconds=" + IntegerToString((int)ageSeconds) +
                          "|success=" + (ok ? "true" : "false") +
                          "|retcode=" + IntegerToString((int)trade.ResultRetcode()) +
                          "|comment=" + trade.ResultComment());
      }
   }
}

void CheckPendingSignals()
{
   if(ArraySize(g_pendingSignals) == 0)
      return;

   datetime now = TimeCurrent();
   string tradeSymbol = GetTradeSymbol();

   for(int i = ArraySize(g_pendingSignals) - 1; i >= 0; i--)
   {
      PendingSignal signal = g_pendingSignals[i];
      if(StringLen(signal.signalId) == 0)
      {
         RemovePendingSignal(signal.signalId);
         continue;
      }

      if(signal.expiryAt > 0 && now >= signal.expiryAt)
      {
         Print("SimpleSignalTrader: expired pending signal signalId=", signal.signalId,
               " expiredAt=", TimeToString(signal.expiryAt, TIME_DATE|TIME_MINUTES));
         WriteSignalEvent(signal.signalId, "expired_pending_signal|signalId=" + signal.signalId + "|side=" + signal.side + "|entryMin=" + DoubleToString(signal.entryMin, Digits()) + "|entryMax=" + DoubleToString(signal.entryMax, Digits()));
         WriteSignalEvent(signal.signalId, "signal_state|signalId=" + signal.signalId + "|status=EXPIRED|side=" + signal.side + "|entryMin=" + DoubleToString(signal.entryMin, Digits()) + "|entryMax=" + DoubleToString(signal.entryMax, Digits()));
         RemovePendingSignal(signal.signalId);
         continue;
      }

      string symbolForSignal = (StringLen(signal.symbol) > 0) ? signal.symbol : tradeSymbol;
      double ask = SymbolInfoDouble(symbolForSignal, SYMBOL_ASK);
      double bid = SymbolInfoDouble(symbolForSignal, SYMBOL_BID);
      bool shouldExecute = false;

      if(StringToUpper(signal.side) == "BUY" || signal.side == "LONG")
      {
         shouldExecute = (ask >= signal.entryMin && ask <= signal.entryMax);
      }
      else if(StringToUpper(signal.side) == "SELL" || signal.side == "SHORT")
      {
         shouldExecute = (bid >= signal.entryMin && bid <= signal.entryMax);
      }

      if(shouldExecute)
      {
         Print("SimpleSignalTrader: pending signal reached entry range signalId=", signal.signalId,
               " side=", signal.side,
               " ask=", DoubleToString(ask, Digits()),
               " bid=", DoubleToString(bid, Digits()),
               " entryMin=", DoubleToString(signal.entryMin, Digits()),
               " entryMax=", DoubleToString(signal.entryMax, Digits()),
               " entryOffsetPoints=", EntryOffsetPoints);
         WriteSignalEvent(signal.signalId, "pending_triggered|signalId=" + signal.signalId + "|side=" + signal.side + "|ask=" + DoubleToString(ask, Digits()) + "|bid=" + DoubleToString(bid, Digits()));
         WriteSignalEvent(signal.signalId, "signal_state|signalId=" + signal.signalId + "|status=TRIGGERED|side=" + signal.side + "|chosenEntry=" + DoubleToString((StringToUpper(signal.side) == "BUY" || signal.side == "LONG") ? ask : bid, Digits()));

         if(ProcessSignalLine(signal.signalLine, true))
            RemovePendingSignal(signal.signalId);
         else
            Print("SimpleSignalTrader: triggered signal remains queued after order failure; will retry. signalId=",
                  signal.signalId);
      }
   }
}

void OnTimer()
{
   RemoveExpiredPendingOrders();
   CheckPendingSignals();

   // Always keep monitoring existing positions, even when the signal file is empty.
   // This matters after an EA property change/restart: the trade remains active but the
   // signal queue may be empty until a new signal arrives.
   UpdatePositionManagement();

   string content = ReadSignalFileContent(SignalFileName);
   if(StringLen(content) == 0)
   {
      // Print("SimpleSignalTrader: no signal content read");
      return;
   }

   if(content != g_lastFileContent)
   {
      Print("SimpleSignalTrader: detected file update");
      g_lastFileContent = content;
      ProcessSignalFile(content);
   }
}

void OnTradeTransaction(const MqlTradeTransaction &trans,
                        const MqlTradeRequest &request,
                        const MqlTradeResult &result)
{
   if(trans.type == TRADE_TRANSACTION_DEAL_ADD && trans.deal > 0 && HistoryDealSelect(trans.deal))
   {
      ulong orderTicket = (ulong)HistoryDealGetInteger(trans.deal, DEAL_ORDER);
      string signalId = GetSignalIdForTicket(orderTicket);
      if(StringLen(signalId) > 0)
      {
         ulong positionId = (ulong)HistoryDealGetInteger(trans.deal, DEAL_POSITION_ID);
         if(positionId > 0 && positionId != orderTicket)
            SaveSignalTicketMapping(positionId, signalId);

         ENUM_DEAL_ENTRY entry = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(trans.deal, DEAL_ENTRY);
         string entryType = "OTHER";
         if(entry == DEAL_ENTRY_IN)
            entryType = "IN";
         else if(entry == DEAL_ENTRY_OUT)
            entryType = "OUT";
         else if(entry == DEAL_ENTRY_INOUT)
            entryType = "INOUT";
         else if(entry == DEAL_ENTRY_OUT_BY)
            entryType = "OUT_BY";

         WriteSignalEvent(signalId, "deal_added|order_ticket=" + IntegerToString((int)orderTicket) +
                          "|deal_ticket=" + IntegerToString((int)trans.deal) +
                          "|entry=" + entryType +
                          "|price=" + DoubleToString(HistoryDealGetDouble(trans.deal, DEAL_PRICE), Digits()) +
                          "|volume=" + DoubleToString(HistoryDealGetDouble(trans.deal, DEAL_VOLUME), 2) +
                          "|profit=" + DoubleToString(HistoryDealGetDouble(trans.deal, DEAL_PROFIT), 2));
      }
   }

   if(trans.type == TRADE_TRANSACTION_ORDER_DELETE && trans.order > 0 && HistoryOrderSelect(trans.order))
   {
      if(HistoryOrderGetInteger(trans.order, ORDER_MAGIC) != MagicNumber)
         return;

      string signalId = GetSignalIdForTicket(trans.order);
      if(StringLen(signalId) == 0)
         return;

      ENUM_ORDER_STATE state = (ENUM_ORDER_STATE)HistoryOrderGetInteger(trans.order, ORDER_STATE);
      string status = "REMOVED";
      if(state == ORDER_STATE_FILLED)
         status = "FILLED";
      else if(state == ORDER_STATE_CANCELED)
         status = "CANCELED";
      else if(state == ORDER_STATE_EXPIRED)
         status = "EXPIRED";
      else if(state == ORDER_STATE_REJECTED)
         status = "REJECTED";

      WriteSignalEvent(signalId, "order_history_update|ticket=" + IntegerToString((int)trans.order) +
                       "|status=" + status +
                       "|state=" + IntegerToString((int)state) +
                       "|reason=" + IntegerToString((int)HistoryOrderGetInteger(trans.order, ORDER_REASON)));
   }
}

//+------------------------------------------------------------------+
string ReadSignalFileContent(const string fileName)
{
   

   //Print("SimpleSignalTrader: reading signal file -> ", fileName);
   int handle = FileOpen(fileName, FILE_READ | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      Print("SimpleSignalTrader: cannot open file -> ", fileName, " error=", GetLastError());
      return("");
   }

   string content = "";
   int lineCount = 0;
   while(!FileIsEnding(handle))
   {
      string line = FileReadString(handle);
      StringTrimLeft(line);
      StringTrimRight(line);
      if(StringLen(line) > 0)
      {
         content += line + "\n";
         lineCount++;
      }
   }
   FileClose(handle);

   //Print("SimpleSignalTrader: file read complete -> ", fileName, " lines=", lineCount, " chars=", StringLen(content));
   return(content);
}

//+------------------------------------------------------------------+
void ProcessSignalFile(const string content)
{
   string lines[];
   int count = StringSplit(content, '\n', lines);
   for(int i = 0; i < count; i++)
   {
      string line = lines[i];
      StringTrimLeft(line);
      StringTrimRight(line);
      if(StringLen(line) == 0)
         continue;

      string parts[];
      int partCount = StringSplit(line, '|', parts);
      if(partCount < 1)
         continue;

      string signalId = parts[0];
      StringTrimLeft(signalId);
      StringTrimRight(signalId);
      if(StringLen(signalId) == 0)
         continue;

      if(IsSignalAlreadyProcessed(signalId))
      {
         Print("SimpleSignalTrader: already processed signalId=", signalId, " skipping queued replay.");
         WriteSignalEvent(signalId, "signal_replay_skipped|reason=already_processed");
         continue;
      }

      if(IsSignalPending(signalId))
      {
         Print("SimpleSignalTrader: signalId=", signalId, " already pending; skipping duplicate queued replay.");
         WriteSignalEvent(signalId, "signal_replay_skipped|reason=already_pending");
         continue;
      }

      Print("SimpleSignalTrader: parsing signal line -> ", line);
      ProcessSignalLine(line);
   }
}

//+------------------------------------------------------------------+
bool ProcessSignalLine(const string line, const bool executeAtMarket = false)
{
   string parts[];
   int partCount = StringSplit(line, '|', parts);
   string signalId = "";
   if(partCount > 0)
   {
      signalId = parts[0];
      StringTrimLeft(signalId);
      StringTrimRight(signalId);
   }
   if(StringLen(signalId) > 0)
      WriteSignalEvent(signalId, "signal_processing|signalId=" + signalId + "|line=" + line);

   if(partCount < 13)
   {
      Print("SimpleSignalTrader: invalid signal format, expected id|timestamp|symbol|side|entry_type|entry_min|entry_max|sl|sl_type|tps|tp_type|move_to_be|confidence|raw_text -> ", line);
      if(StringLen(signalId) > 0)
         WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=INVALID_FORMAT|field_count=" + IntegerToString(partCount));
      return(true);
   }

   string symbol   = parts[2];
   string side     = parts[3];
   StringTrimLeft(symbol);
   StringTrimRight(symbol);
   StringTrimLeft(side);
   StringTrimRight(side);

   //Print("DEBUG side=", side, " len=", StringLen(side));
   for(int i = 0; i < StringLen(side); i++)
   {
      int ch = StringGetCharacter(side, i);
      //Print("char[", i, "] = ", ch);
   }
   //Print("DEBUG CHECK side=", side, " upper=", StringToUpper(side), " rawLine=", line);

   bool isBuy = (side == "BUY" || StringToUpper(side) == "LONG");
   bool isSell = (side == "SELL" || StringToUpper(side) == "SHORT");
   if(!isBuy && !isSell)
   {
      //Print("SimpleSignalTrader: invalid side -> ", side, " rawLine=", line);
      WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=REJECTED|reason=INVALID_SIDE|side=" + side);
      return(true);
   }

   string tradeSymbol = GetTradeSymbol();
   if(StringLen(symbol) > 0 && StringLen(tradeSymbol) > 0 && symbol != tradeSymbol)
   {
      Print("SimpleSignalTrader: symbol mismatch, configured trade symbol=", tradeSymbol, " signal symbol=", symbol, " skipping.");
      WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=REJECTED|reason=SYMBOL_MISMATCH|signal_symbol=" + symbol + "|configured_symbol=" + tradeSymbol);
      return(true);
   }

   double unitVolume = LotSize > 0 ? LotSize : 0.01;
   double volume = EnableTp1PartialClose ? unitVolume * 2.0 : unitVolume;
   double entryMin = StringToDouble(parts[5]);
   double entryMax = StringToDouble(parts[6]);
   double sl = StringToDouble(parts[7]);
   double tp = 0.0;
   string entryType = parts[4];
   string normalizedEntryType = "LIMIT";
   if(StringLen(entryType) == 0)
      entryType = "LIMIT";
   Print("entryType=", entryType, " normalized=", normalizedEntryType);
   if(entryMin <= 0)
      entryMin = SymbolInfoDouble(tradeSymbol, SYMBOL_ASK);
   if(entryMax <= 0)
      entryMax = entryMin;
   if(sl <= 0)
      sl = entryMin;

   string tpField = (partCount > 9) ? parts[9] : "0";
   if(tpField != "0")
   {
      string tpParts[];
      int tpCount = StringSplit(tpField, '/', tpParts);
      if(tpCount > 0)
      {
         string firstTp = tpParts[0];
         StringTrimLeft(firstTp);
         StringTrimRight(firstTp);
         tp = StringToDouble(firstTp);
      }
   }
   if(tp <= 0)
      tp = entryMax;
   // Keep TP1 off the broker order so it cannot close the full position before
   // the EA performs its configured partial close.
   double submittedTp = (EnableTp1PartialClose ? 0.0 : tp);

   double ask = SymbolInfoDouble(tradeSymbol, SYMBOL_ASK);
   double bid = SymbolInfoDouble(tradeSymbol, SYMBOL_BID);
   double currentPrice = isBuy ? ask : bid;
   double price = currentPrice;
   bool priceInsideEntryRange = (entryMin > 0 && entryMax > 0 &&
                                 currentPrice >= entryMin && currentPrice <= entryMax);
   bool isMarket = (executeAtMarket || priceInsideEntryRange);
   bool isLimit = !isMarket;
   double minTick = SymbolInfoDouble(tradeSymbol, SYMBOL_POINT);
   if(minTick <= 0)
      minTick = 0.01; // safe fallback for XAUUSD / gold-style price resolution
   double validPrice = 0.0;

   if(entryMin > 0 && entryMax > 0 && isLimit)
   {
      double offsetDistance = (double)EntryOffsetPoints;
      if(isBuy)
      {
         // BUY: start at entryMax minus the configured point offset.
         double candidate = entryMax - offsetDistance;
         if(candidate < entryMin)
            candidate = entryMin;
         candidate = NormalizeDouble(candidate, Digits());

         // A Buy Limit must remain below the current ask.
         if(candidate >= ask - minTick)
            candidate = 0.0;

         if(candidate >= entryMin && candidate < ask)
            price = candidate;
         else
            price = 0.0;
      }
      else
      {
         // SELL: start at entryMin plus the configured point offset.
         double candidate = entryMin + offsetDistance;
         if(candidate > entryMax)
            candidate = entryMax;
         candidate = NormalizeDouble(candidate, Digits());

         // A Sell Limit must remain above the current bid.
         if(candidate <= bid + minTick)
            candidate = 0.0;

         if(candidate <= entryMax && candidate > bid)
            price = candidate;
         else
            price = 0.0;
      }
   }
   else if(entryMin > 0 && isLimit)
   {
      price = entryMin;
   }

   Print("SimpleSignalTrader: signal -> signalId=", signalId,
         " symbol=", symbol,
         " side=", side,
         " entryType=", entryType,
         " entryMin=", DoubleToString(entryMin, Digits()),
         " entryMax=", DoubleToString(entryMax, Digits()),
         " entryOffsetPoints=", EntryOffsetPoints,
         " bid=", DoubleToString(bid, Digits()),
         " ask=", DoubleToString(ask, Digits()),
         " sl=", DoubleToString(sl, Digits()),
         " tp=", DoubleToString(tp, Digits()),
         " chosenLimitPrice=", DoubleToString(price, Digits()),
         " volume=", DoubleToString(volume, 2));
   WriteSignalEvent(signalId, "signal_details|signalId=" + signalId +
                    "|symbol=" + tradeSymbol +
                    "|side=" + side +
                    "|entry_min=" + DoubleToString(entryMin, Digits()) +
                    "|entry_max=" + DoubleToString(entryMax, Digits()) +
                    "|chosen_price=" + DoubleToString(price, Digits()) +
                    "|initial_sl=" + DoubleToString(sl, Digits()) +
                    "|initial_tp=" + DoubleToString(tp, Digits()) +
                    "|volume=" + DoubleToString(volume, 2));

   if(isLimit && price > 0)
   {
      if(isBuy && price >= ask)
         Print("SimpleSignalTrader: WARNING - BUY LIMIT price is not below current ask. This can trigger invalid price.");
      if(isSell && price <= bid)
         Print("SimpleSignalTrader: WARNING - SELL LIMIT price is not above current bid. This can trigger invalid price.");
   }

   if(isLimit && price <= 0)
   {
      Print("SimpleSignalTrader: no valid limit price for this market condition. Holding signal until market enters range. signalId=",
            signalId,
            " side=", side,
            " entryMin=", DoubleToString(entryMin, Digits()),
            " entryMax=", DoubleToString(entryMax, Digits()),
            " ask=", DoubleToString(ask, Digits()),
            " bid=", DoubleToString(bid, Digits()));

      if(SavePendingSignal(signalId, side, tradeSymbol, entryMin, entryMax, sl, tp, line))
      {
         Print("SimpleSignalTrader: queued pending signal for later execution. holdExpiryMinutes=", HoldSignalExpiryMinutes > 0 ? HoldSignalExpiryMinutes : PendingOrderExpiryMinutes);
         WriteSignalEvent(signalId, "queued_pending_signal|signalId=" + signalId + "|side=" + side + "|entryMin=" + DoubleToString(entryMin, Digits()) + "|entryMax=" + DoubleToString(entryMax, Digits()) + "|entryOffsetPoints=" + IntegerToString(EntryOffsetPoints) + "|holdExpiryMinutes=" + IntegerToString(HoldSignalExpiryMinutes > 0 ? HoldSignalExpiryMinutes : PendingOrderExpiryMinutes));
         WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=QUEUED_PENDING|side=" + side + "|entryMin=" + DoubleToString(entryMin, Digits()) + "|entryMax=" + DoubleToString(entryMax, Digits()) + "|entryOffsetPoints=" + IntegerToString(EntryOffsetPoints));
      }
      return(true);
   }

   if(!EnableTrading)
   {
      Print("SimpleSignalTrader: trading disabled, skipping order execution.");
      WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=SKIPPED|reason=TRADING_DISABLED");
      return(true);
   }

   if(IsSignalAlreadyProcessed(signalId))
   {
      Print("SimpleSignalTrader: already processed signalId=", signalId, " skipping duplicate.");
      WriteSignalEvent(signalId, "signal_replay_skipped|reason=already_processed");
      return(true);
   }

   if(!executeAtMarket && IsSignalPending(signalId))
   {
      Print("SimpleSignalTrader: signalId=", signalId, " already pending; skipping duplicate queued copy.");
      WriteSignalEvent(signalId, "signal_replay_skipped|reason=already_pending");
      return(true);
   }

   bool result = false;
   Print("trade type isLimit=", (string)isLimit, " entryMin=", entryMin, " entryMax=", entryMax, " entryType=", normalizedEntryType);
   Print("SimpleSignalTrader: pre-order check symbol=", tradeSymbol,
         " autoTrading=", TerminalInfoInteger(TERMINAL_TRADE_ALLOWED),
         " expertAllowed=", MQLInfoInteger(MQL_TRADE_ALLOWED),
         " symbolTradeMode=", (int)SymbolInfoInteger(tradeSymbol, SYMBOL_TRADE_MODE),
         " symbolSelect=", SymbolSelect(tradeSymbol, true));

   if(isLimit && entryMin > 0 && entryMax > 0)
   {
      if(price <= 0)
      {
         if(UseMarketFallback)
         {
            Print("SimpleSignalTrader: no valid limit price inside signal band. Using market fallback side=", side, " ask=", DoubleToString(ask, Digits()), " bid=", DoubleToString(bid, Digits()));
            isLimit = false;
            isMarket = true;
         }
         else
         {
            Print("SimpleSignalTrader: no valid limit price inside signal band. Skipping order side=", side,
                  " entryMin=", DoubleToString(entryMin, Digits()), " entryMax=", DoubleToString(entryMax, Digits()),
                  " ask=", DoubleToString(ask, Digits()), " bid=", DoubleToString(bid, Digits()));
            WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=SKIPPED|reason=NO_VALID_LIMIT_PRICE|entry_min=" + DoubleToString(entryMin, Digits()) + "|entry_max=" + DoubleToString(entryMax, Digits()));
            return(true);
         }
      }
      else
      {
         Print("placing LIMIT order from signal, price=", DoubleToString(price, Digits()));
         datetime expiry = TimeCurrent() + (PendingOrderExpiryMinutes > 0 ? PendingOrderExpiryMinutes * 60 : 24 * 60 * 60);
         if(isBuy)
            result = trade.BuyLimit(volume, price, tradeSymbol, sl, submittedTp, ORDER_TIME_GTC, expiry, "SimpleSignalTrader");
         else
            result = trade.SellLimit(volume, price, tradeSymbol, sl, submittedTp, ORDER_TIME_GTC, expiry, "SimpleSignalTrader");
      }
   }

   if(isMarket && !result)
   {
      if(isBuy)
            result = trade.Buy(volume, tradeSymbol, 0, sl, submittedTp, "SimpleSignalTrader");
      else
            result = trade.Sell(volume, tradeSymbol, 0, sl, submittedTp, "SimpleSignalTrader");
   }

   if(result)
   {
      ulong placedTicket = trade.ResultOrder();
      SaveTpLevelsForOrder((long)placedTicket, tpField);
      SaveSignalTicketMapping(placedTicket, signalId);
      MarkSignalProcessed(signalId);
      Print("SimpleSignalTrader: order placed successfully, ticket=", placedTicket,
            " price=", DoubleToString(trade.ResultPrice(), Digits()));
      WriteSignalEvent(signalId, "order_placed|signalId=" + signalId + "|ticket=" + IntegerToString((int)placedTicket) + "|price=" + DoubleToString(trade.ResultPrice(), Digits()) + "|side=" + side + "|type=" + (isLimit ? "LIMIT" : "MARKET"));
      WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=" + (isLimit ? "WAITING_LIMIT" : "EXECUTED") + "|ticket=" + IntegerToString((int)placedTicket) + "|side=" + side + "|chosenEntry=" + DoubleToString(trade.ResultPrice(), Digits()));
   }
   else
   {
      Print("SimpleSignalTrader: order failed -> ", trade.ResultRetcode(), " comment=", trade.ResultComment());
      WriteSignalEvent(signalId, "order_failed|signalId=" + signalId + "|retcode=" + IntegerToString((int)trade.ResultRetcode()) + "|comment=" + trade.ResultComment());
      WriteSignalEvent(signalId, "signal_state|signalId=" + signalId + "|status=FAILED|side=" + side);
      return(!executeAtMarket);
   }
   return(true);
}

//+------------------------------------------------------------------+
