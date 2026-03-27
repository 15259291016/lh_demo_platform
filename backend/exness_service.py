"""Exness MT5 服务层 —— 封装 MetaTrader5 Python API 操作。

注意：MetaTrader5 仅支持 Windows，且需要本机已安装并运行 MT5 客户端。
"""
import json
import logging
import os
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

TIMEFRAME_MAP: dict = {}

try:
    import MetaTrader5 as mt5
    TIMEFRAME_MAP = {
        "M1": mt5.TIMEFRAME_M1,
        "M5": mt5.TIMEFRAME_M5,
        "M15": mt5.TIMEFRAME_M15,
        "M30": mt5.TIMEFRAME_M30,
        "H1": mt5.TIMEFRAME_H1,
        "H4": mt5.TIMEFRAME_H4,
        "D1": mt5.TIMEFRAME_D1,
    }
    MT5_AVAILABLE = True
except ImportError:
    mt5 = None  # type: ignore
    MT5_AVAILABLE = False
    logger.warning("MetaTrader5 未安装，Exness 功能不可用")


class ExnessService:
    def __init__(self, root_dir: str) -> None:
        self.root_dir = root_dir
        self.cfg = self._load_cfg()
        self._connected = False

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    def _load_cfg(self) -> dict:
        path = os.path.join(self.root_dir, "setting.json")
        if not os.path.exists(path):
            return {}
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data.get("EXNESS", {})

    def _require_mt5(self) -> None:
        if not MT5_AVAILABLE:
            raise RuntimeError("MetaTrader5 未安装，请执行: pip install MetaTrader5")

    def _ensure_connected(self) -> None:
        self._require_mt5()
        if self._connected:
            return
        cfg = self.cfg
        if not cfg:
            raise RuntimeError("setting.json 中缺少 EXNESS 配置节")
        if not mt5.initialize(path=cfg.get("path", "")):
            raise RuntimeError(f"MT5 initialize 失败: {mt5.last_error()}")
        if not mt5.login(cfg["login"], password=cfg["password"], server=cfg["server"]):
            err = mt5.last_error()
            mt5.shutdown()
            raise RuntimeError(f"MT5 login 失败: {err}")
        self._connected = True
        logger.info("MT5 已连接: login=%s server=%s", cfg["login"], cfg["server"])

    def shutdown(self) -> None:
        if MT5_AVAILABLE and self._connected:
            mt5.shutdown()
            self._connected = False

    # ------------------------------------------------------------------
    # 公开业务方法
    # ------------------------------------------------------------------

    def get_account_info(self) -> dict:
        self._ensure_connected()
        acc = mt5.account_info()
        if acc is None:
            raise RuntimeError(f"获取账户信息失败: {mt5.last_error()}")
        term = mt5.terminal_info()
        return {
            "login": acc.login,
            "name": acc.name,
            "server": acc.server,
            "currency": acc.currency,
            "balance": round(acc.balance, 2),
            "equity": round(acc.equity, 2),
            "margin": round(acc.margin, 2),
            "margin_free": round(acc.margin_free, 2),
            "leverage": acc.leverage,
            "trade_mode": "demo" if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else "real",
            "terminal_connected": term.connected if term else False,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def get_klines(self, symbol: str | None = None, timeframe: str | None = None, bars: int | None = None) -> list[dict]:
        self._ensure_connected()
        symbol = symbol or self.cfg.get("symbol", "EURUSDm")
        timeframe = (timeframe or self.cfg.get("timeframe", "M5")).upper()
        bars = bars or self.cfg.get("bars", 200)
        tf = TIMEFRAME_MAP.get(timeframe)
        if tf is None:
            raise ValueError(f"不支持的 timeframe: {timeframe}")
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
        if rates is None:
            raise RuntimeError(f"获取 K 线失败: {mt5.last_error()}")
        return [
            {
                "time": int(r["time"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["tick_volume"]),
            }
            for r in rates
        ]

    def get_signal(self, symbol: str | None = None, timeframe: str | None = None) -> dict:
        import pandas as pd
        self._ensure_connected()
        symbol = symbol or self.cfg.get("symbol", "EURUSDm")
        timeframe = (timeframe or self.cfg.get("timeframe", "M5")).upper()
        bars = self.cfg.get("bars", 300)
        tf = TIMEFRAME_MAP.get(timeframe)
        if tf is None:
            raise ValueError(f"不支持的 timeframe: {timeframe}")
        rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
        if rates is None or len(rates) < 60:
            raise RuntimeError("K 线数据不足，无法计算均线")
        df = pd.DataFrame(rates)
        df["fast"] = df["close"].rolling(20).mean()
        df["slow"] = df["close"].rolling(50).mean()
        df = df.dropna()
        prev, curr = df.iloc[-2], df.iloc[-1]
        if prev["fast"] <= prev["slow"] and curr["fast"] > curr["slow"]:
            signal = "BUY"
        elif prev["fast"] >= prev["slow"] and curr["fast"] < curr["slow"]:
            signal = "SELL"
        else:
            signal = "HOLD"
        return {
            "symbol": symbol,
            "timeframe": timeframe,
            "signal": signal,
            "fast_ma": round(float(curr["fast"]), 5),
            "slow_ma": round(float(curr["slow"]), 5),
            "last_close": round(float(curr["close"]), 5),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def get_positions(self, symbol: str | None = None) -> list[dict]:
        self._ensure_connected()
        symbol = symbol or self.cfg.get("symbol", "EURUSDm")
        positions = mt5.positions_get(symbol=symbol) or []
        return [
            {
                "ticket": p.ticket,
                "symbol": p.symbol,
                "type": "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                "volume": p.volume,
                "price_open": p.price_open,
                "price_current": p.price_current,
                "profit": round(p.profit, 2),
                "sl": p.sl,
                "tp": p.tp,
                "magic": p.magic,
                "comment": p.comment,
                "time": int(p.time),
            }
            for p in positions
        ]

    def get_grid_status(self) -> dict:
        """
        读取网格策略实时状态：
        - 账户盈亏（余额/净值）
        - 当前所有网格持仓（按 magic 过滤）
        - 挂单列表
        - ATR / 趋势方向（通过 EMA50 H1 计算）
        - 今日已实现盈亏（从历史成交记录估算）
        """
        self._ensure_connected()
        import json as _json
        import os as _os
        import numpy as _np

        # 读取网格配置
        cfg_path = _os.path.join(self.root_dir, "setting.json")
        with open(cfg_path, "r", encoding="utf-8") as f:
            all_cfg = _json.load(f)
        g = all_cfg.get("EXNESS_GRID", {})
        symbol  = g.get("symbol", "XAUUSDm")
        magic   = g.get("magic", 20260326)
        atr_period     = g.get("atr_period", 14)
        ema_period     = g.get("trend_ema_period", 50)
        atr_multiplier = g.get("atr_multiplier", 0.5)
        min_step       = g.get("min_step_points", 300)
        max_step       = g.get("max_step_points", 1500)

        # 品种信息
        sym_info = mt5.symbol_info(symbol)
        if sym_info is None:
            mt5.symbol_select(symbol, True)
            sym_info = mt5.symbol_info(symbol)
        point  = sym_info.point if sym_info else 0.01
        digits = sym_info.digits if sym_info else 2

        tick = mt5.symbol_info_tick(symbol)
        current_price = round((tick.bid + tick.ask) / 2.0, digits) if tick else 0.0

        # 账户净值
        acc = mt5.account_info()
        balance = round(acc.balance, 2) if acc else 0.0
        equity  = round(acc.equity,  2) if acc else 0.0

        # 网格持仓
        all_pos = mt5.positions_get(symbol=symbol) or []
        grid_positions = [p for p in all_pos if p.magic == magic]
        positions_data = []
        total_floating = 0.0
        for p in grid_positions:
            profit = round(p.profit, 2)
            total_floating += profit
            positions_data.append({
                "ticket":       p.ticket,
                "type":         "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
                "volume":       p.volume,
                "price_open":   round(p.price_open, digits),
                "price_current":round(p.price_current, digits),
                "sl":           round(p.sl, digits),
                "tp":           round(p.tp, digits),
                "profit":       profit,
                "comment":      p.comment,
            })

        # 网格挂单
        all_orders = mt5.orders_get(symbol=symbol) or []
        pending_types = {mt5.ORDER_TYPE_BUY_LIMIT, mt5.ORDER_TYPE_SELL_LIMIT}
        grid_orders = [o for o in all_orders if o.magic == magic and o.type in pending_types]
        orders_data = []
        for o in grid_orders:
            orders_data.append({
                "ticket":     o.ticket,
                "type":       "BUY_LIMIT" if o.type == mt5.ORDER_TYPE_BUY_LIMIT else "SELL_LIMIT",
                "price":      round(o.price_open, digits),
                "sl":         round(o.sl, digits),
                "tp":         round(o.tp, digits),
                "volume":     o.volume,
                "comment":    o.comment,
            })

        # 今日已实现盈亏（历史成交）
        from datetime import datetime, timezone, timedelta
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        ts_from = int(today_start.timestamp())
        ts_to   = int(time.time())
        deals = mt5.history_deals_get(ts_from, ts_to) or []
        today_realized = 0.0
        today_trades   = 0
        for d in deals:
            if d.magic == magic and d.symbol == symbol and d.entry == mt5.DEAL_ENTRY_OUT:
                today_realized += d.profit
                today_trades   += 1
        today_realized = round(today_realized, 2)

        # ATR 计算（H1）
        tf_h1  = mt5.TIMEFRAME_H1
        rates  = mt5.copy_rates_from_pos(symbol, tf_h1, 0, atr_period + 2)
        atr_pts = g.get("grid_step_points", 500)  # fallback
        if rates is not None and len(rates) >= atr_period + 1:
            highs  = _np.array([r["high"]  for r in rates], dtype=float)
            lows   = _np.array([r["low"]   for r in rates], dtype=float)
            closes = _np.array([r["close"] for r in rates], dtype=float)
            tr_list = [
                max(highs[i]-lows[i], abs(highs[i]-closes[i-1]), abs(lows[i]-closes[i-1]))
                for i in range(1, len(closes))
            ]
            atr_val  = float(_np.mean(tr_list[-atr_period:]))
            atr_pts  = int(atr_val * atr_multiplier / point)
            atr_pts  = max(min_step, min(max_step, atr_pts))

        # 趋势判断（EMA50 H1）
        rates_ema = mt5.copy_rates_from_pos(symbol, tf_h1, 0, ema_period + 5)
        trend = "neutral"
        ema_val = 0.0
        if rates_ema is not None and len(rates_ema) >= ema_period:
            cls = _np.array([r["close"] for r in rates_ema], dtype=float)
            alpha = 2.0 / (ema_period + 1)
            ema   = float(cls[0])
            for c in cls[1:]:
                ema = alpha * c + (1 - alpha) * ema
            ema_val = round(ema, digits)
            buf = ema * 0.001
            if current_price > ema + buf:
                trend = "up"
            elif current_price < ema - buf:
                trend = "down"

        return {
            "symbol":           symbol,
            "current_price":    current_price,
            "balance":          balance,
            "equity":           equity,
            "floating_pnl":     round(total_floating, 2),
            "today_realized":   today_realized,
            "today_trades":     today_trades,
            "total_pnl":        round(today_realized + total_floating, 2),
            "trend":            trend,
            "ema50":            ema_val,
            "atr_step_points":  atr_pts,
            "positions":        positions_data,
            "pending_orders":   orders_data,
            "position_count":   len(positions_data),
            "order_count":      len(orders_data),
            "updated_at":       datetime.now(timezone.utc).isoformat(),
        }


        self._ensure_connected()
        symbol = symbol or self.cfg.get("symbol", "EURUSDm")
        lot = lot if lot is not None else self.cfg.get("lot", 0.01)
        dry_run = dry_run if dry_run is not None else self.cfg.get("dry_run", True)
        sl_points = self.cfg.get("sl_points", 300)
        tp_points = self.cfg.get("tp_points", 600)
        deviation = self.cfg.get("deviation", 20)
        magic = self.cfg.get("magic", 0)

        symbol_info = mt5.symbol_info(symbol)
        if symbol_info is None:
            raise RuntimeError(f"找不到品种: {symbol}")
        if not symbol_info.visible:
            mt5.symbol_select(symbol, True)

        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"无法获取报价: {symbol}")

        point = symbol_info.point
        if side.upper() == "BUY":
            order_type = mt5.ORDER_TYPE_BUY
            price = tick.ask
            sl = price - sl_points * point
            tp = price + tp_points * point
        elif side.upper() == "SELL":
            order_type = mt5.ORDER_TYPE_SELL
            price = tick.bid
            sl = price + sl_points * point
            tp = price - tp_points * point
        else:
            raise ValueError(f"无效方向: {side}")

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": lot,
            "type": order_type,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": deviation,
            "magic": magic,
            "comment": "bidemo_exness",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": symbol_info.filling_mode,
        }

        if dry_run:
            logger.info("[DRY RUN] %s", request)
            return {
                "status": "DRY_RUN",
                "symbol": symbol,
                "side": side.upper(),
                "lot": lot,
                "price": price,
                "sl": round(sl, 5),
                "tp": round(tp, 5),
            }

        result = mt5.order_send(request)
        if result is None:
            raise RuntimeError(f"下单失败: {mt5.last_error()}")
        logger.info("[LIVE] retcode=%s order=%s", result.retcode, result.order)
        return {
            "status": "OK" if result.retcode == mt5.TRADE_RETCODE_DONE else "ERROR",
            "retcode": result.retcode,
            "order": result.order,
            "comment": result.comment,
            "symbol": symbol,
            "side": side.upper(),
            "lot": lot,
            "price": result.price,
        }
