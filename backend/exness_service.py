"""Exness MT5 服务层 —— 封装 MetaTrader5 Python API 操作。

注意：MetaTrader5 仅支持 Windows，且需要本机已安装并运行 MT5 客户端。
"""
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mt5_bridge_client import Mt5BridgeClient
from strategy_identity import strategy_of

# 单日止盈止损共享模块（与策略进程读同一份配置）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "strategies" / "common"))
import daily_risk  # noqa: E402
import trading_day  # noqa: E402  交易日边界（每日 07:00 切日）

logger = logging.getLogger(__name__)

TIMEFRAME_MAP: dict = {}

try:
    import MetaTrader5 as mt5
    TIMEFRAME_MAP = {
        "M1": mt5.TIMEFRAME_M1,
        "M2": mt5.TIMEFRAME_M2,
        "M3": mt5.TIMEFRAME_M3,
        "M4": mt5.TIMEFRAME_M4,
        "M5": mt5.TIMEFRAME_M5,
        "M6": mt5.TIMEFRAME_M6,
        "M10": mt5.TIMEFRAME_M10,
        "M12": mt5.TIMEFRAME_M12,
        "M15": mt5.TIMEFRAME_M15,
        "M20": mt5.TIMEFRAME_M20,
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
        self.runtime_cfg: dict = {}
        self._connected = False
        self.bridge = Mt5BridgeClient(root_dir, bridge_root=self.cfg.get("bridge_root"))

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

    def _active_cfg(self) -> dict:
        return self.runtime_cfg or self.cfg

    def _use_bridge(self) -> bool:
        cfg = self._active_cfg()
        return bool(cfg.get("use_ea_bridge", False))

    def _ensure_connected(self) -> None:
        self._require_mt5()
        if self._connected:
            return
        cfg = self._active_cfg()
        if not cfg:
            raise RuntimeError("setting.json 中缺少 EXNESS 配置节")
        if not mt5.initialize(path=cfg.get("path", ""), login=int(cfg["login"]),
                              password=cfg["password"], server=cfg["server"]):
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

    def probe_connection(self) -> dict:
        """只读连接探测（E1 健康接口/闸门使用）。

        绝不调用 ``initialize()`` / ``login()``，不修改 ``_connected``，
        不拉起 MT5 终端；仅在后端已建立会话时读取一次账户/终端快照。
        返回字典中的账号为脱敏掩码，不含密码、终端路径或 API key。
        """
        out: dict = {
            "mt5_available": bool(MT5_AVAILABLE),
            "initialized": bool(self._connected),
            "account": None,
            "error": "",
        }
        if not MT5_AVAILABLE:
            out["error"] = "MetaTrader5 未安装"
            return out
        if not self._connected:
            return out
        try:
            acc = mt5.account_info()
            if acc is None:
                out["error"] = f"account_info 返回空: {mt5.last_error()}"
                return out
            term = mt5.terminal_info()
            mode = "unknown"
            demo = getattr(mt5, "ACCOUNT_TRADE_MODE_DEMO", None)
            real = getattr(mt5, "ACCOUNT_TRADE_MODE_REAL", None)
            if demo is not None and acc.trade_mode == demo:
                mode = "demo"
            elif real is not None and acc.trade_mode == real:
                mode = "real"
            out["account"] = {
                "login": int(acc.login),
                "server": str(acc.server),
                "trade_mode": mode,
                "trade_connected": bool(term.connected) if term else False,
            }
        except Exception as exc:
            out["error"] = f"{type(exc).__name__}: {exc}"
        return out

    def strategy_probe_symbol(self) -> tuple[str, str]:
        """返回健康探测应使用的策略实际交易品种与来源标识。

        背景：顶层 EXNESS.symbol 只是登录/默认节（当前为 EURUSDm），五支黄金
        策略实际交易品种在各策略节（EXNESS_FUN / EXNESS_HEDGE_BOX /
        EXNESS_DONCHIAN ...）的 symbol。健康看板若探测 EURUSDm，会在 XAUUSDm
        K 线挂掉时误报正常，因此探测品种必须取策略交易品种。

        优先级：
        1) setting.json EXNESS.health_probe_symbol（显式覆盖，便于未来多品种）；
        2) 策略节 symbol 中出现次数最多的品种（避免被单个节的配置漂移带偏）；
        3) 兜底顶层 EXNESS.symbol。

        返回 (symbol, source)，source 用于看板标识探测品种来源，便于排障。
        """
        full: dict = {}
        try:
            path = os.path.join(self.root_dir, "setting.json")
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    full = json.load(f) or {}
        except Exception:
            full = {}

        exness_cfg = full.get("EXNESS", {}) if isinstance(full.get("EXNESS"), dict) else {}
        explicit = str(exness_cfg.get("health_probe_symbol") or "").strip()
        if explicit:
            return explicit, "setting.EXNESS.health_probe_symbol"

        strategy_symbols: list[str] = []
        for key, val in full.items():
            if not isinstance(val, dict):
                continue
            if key == "EXNESS" or not key.startswith("EXNESS_"):
                continue
            sym = str(val.get("symbol") or "").strip()
            if sym:
                strategy_symbols.append(sym)
        if strategy_symbols:
            # 取出现次数最多的策略品种；并列时取第一个，保证结果稳定。
            counts: dict[str, int] = {}
            for sym in strategy_symbols:
                counts[sym] = counts.get(sym, 0) + 1
            best = max(counts.items(), key=lambda kv: (kv[1], -strategy_symbols.index(kv[0])))[0]
            return best, "strategy_sections"

        fallback = str(exness_cfg.get("symbol") or "EURUSDm")
        return fallback, "EXNESS.symbol (fallback)"

    def probe_market(self, symbol: str | None = None,
                     timeframe: str | None = None) -> dict:
        """只读行情探测：判断关键 K 线是否可读（健康看板 / 下单闸门使用）。

        硬约束：不调用 initialize() / login()，不修改连接状态，不拉起终端。
        仅在后端已建立会话时做一次轻量 copy_rates（只取少量 bar）；空列表
        视为成功（休市/无新 bar 不等于故障），None 或异常视为读取失败。

        默认探测品种取策略实际交易品种（见 strategy_probe_symbol），不再用
        顶层 EXNESS.symbol(EURUSDm)，避免黄金行情异常被 EURUSDm 正常掩盖。
        显式传入 symbol 时仍以调用方为准（手动下单闸门按实际下单品种探测）。

        返回字段脱敏，只含品种/周期/可读性/原因/来源，不含任何凭证。
        """
        probe_symbol, probe_source = self.strategy_probe_symbol()
        out: dict = {
            "readable": False,
            "symbol": str(symbol or probe_symbol),
            "symbol_source": "caller" if symbol else probe_source,
            "timeframe": str(timeframe or "M5").upper(),
            "reason": "",
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }
        if not MT5_AVAILABLE:
            out["reason"] = "MetaTrader5 未安装"
            return out
        if not self._connected:
            out["reason"] = "后端 MT5 会话未建立，未探测行情"
            return out
        tf = TIMEFRAME_MAP.get(out["timeframe"])
        if tf is None:
            out["reason"] = f"不支持的周期 {out['timeframe']}"
            return out
        try:
            rates = mt5.copy_rates_from_pos(out["symbol"], tf, 0, 2)
            if rates is None:
                out["reason"] = f"copy_rates 返回 None: {mt5.last_error()}"
                return out
            # 空数组表示当前无新 bar（休市），按成功处理，不计故障。
            out["readable"] = True
            return out
        except Exception as exc:
            out["reason"] = f"{type(exc).__name__}: {exc}"
            return out

    def apply_runtime_login(self, login: str, password: str, server: str) -> dict:
        """应用运行时登录配置，并切换到对应账户。"""
        base = self.cfg or {}
        self.runtime_cfg = {
            **base,
            "login": int(login),
            "password": password,
            "server": server,
            "path": base.get("path", ""),
        }
        if self._connected:
            mt5.shutdown()
            self._connected = False
        self._ensure_connected()
        acc = mt5.account_info()
        if acc is None:
            raise RuntimeError("无法读取项目启动时的 MT5 账户余额")
        daily_risk.capture_start_balance(acc)
        return {
            "login": acc.login,
            "server": server,
            "ok": True,
        }

    def test_login(self, login: str, password: str, server: str) -> dict:
        """仅验证 Exness/MT5 登录是否可用，不改变全局连接状态。"""
        self._require_mt5()
        login_int = int(login)
        if self._connected:
            mt5.shutdown()
            self._connected = False
        path = self._active_cfg().get("path", "")
        if not mt5.initialize(path=path):
            raise RuntimeError(f"MT5 initialize 失败: {mt5.last_error()}")
        if not mt5.login(login_int, password=password, server=server):
            err = mt5.last_error()
            mt5.shutdown()
            raise RuntimeError(f"MT5 login 失败: {err}")
        acc = mt5.account_info()
        mt5.shutdown()
        return {
            "login": acc.login if acc else login_int,
            "server": server,
            "ok": True,
        }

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
        import pandas as pd

        self._ensure_connected()
        active = self._active_cfg()
        symbol = symbol or active.get("symbol", "EURUSDm")
        timeframe = (timeframe or active.get("timeframe", "M5")).upper()
        bars = bars or active.get("bars", 200)
        tf = TIMEFRAME_MAP.get(timeframe)
        if tf is None:
            raise ValueError(f"不支持的 timeframe: {timeframe}")

        sym_info = mt5.symbol_info(symbol)
        if sym_info is None:
            raise RuntimeError(f"品种不存在或未授权: {symbol}")
        if not sym_info.visible:
            mt5.symbol_select(symbol, True)

        rates = mt5.copy_rates_from_pos(symbol, tf, 0, bars)
        if rates is None or len(rates) == 0:
            # 某些品种/周期一次拉取过大可能失败，降级重试
            retry_bars = min(300, int(bars))
            rates = mt5.copy_rates_from_pos(symbol, tf, 0, retry_bars)
        if rates is None or len(rates) == 0:
            raise RuntimeError(f"获取 K 线失败: {mt5.last_error()} (symbol={symbol}, tf={timeframe}, bars={bars})")

        df = pd.DataFrame(rates)
        if df.empty:
            return []

        close = df["close"].astype(float)

        # 常用指标
        df["ema20"] = close.ewm(span=20, adjust=False).mean()
        df["ema50"] = close.ewm(span=50, adjust=False).mean()

        delta = close.diff()
        up = delta.clip(lower=0.0)
        down = (-delta.clip(upper=0.0))
        roll_up = up.rolling(14).mean()
        roll_down = down.rolling(14).mean()
        rs = roll_up / roll_down.replace(0, pd.NA)
        df["rsi14"] = 100 - (100 / (1 + rs))

        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        macd = ema12 - ema26
        signal = macd.ewm(span=9, adjust=False).mean()
        hist = macd - signal
        df["macd"] = macd
        df["macd_signal"] = signal
        df["macd_hist"] = hist

        ma20 = close.rolling(20).mean()
        std20 = close.rolling(20).std(ddof=0)
        df["boll_mid"] = ma20
        df["boll_upper"] = ma20 + 2 * std20
        df["boll_lower"] = ma20 - 2 * std20

        # Donchian 通道(20) —— N 根内的最高/最低所围成的通道，突破上/下轨即区间突破
        dc_period = 20
        df["donchian_upper"] = df["high"].rolling(dc_period).max()
        df["donchian_lower"] = df["low"].rolling(dc_period).min()
        df["donchian_mid"] = (df["donchian_upper"] + df["donchian_lower"]) / 2.0

        # 唐奇安多空状态：收盘上破"上一根的上轨"→ 做多；下破"上一根的下轨"→ 做空；
        # 其余保持原方向。经典唐奇安系统以中轨（或多空反转）作为离场参考。
        dc_dir: list[int] = []
        _dir = 0
        prev_up = df["donchian_upper"].shift(1)
        prev_lo = df["donchian_lower"].shift(1)
        for i in range(len(df)):
            _c = df["close"].iloc[i]
            _u, _l = prev_up.iloc[i], prev_lo.iloc[i]
            if pd.notna(_u) and _c > _u:
                _dir = 1
            elif pd.notna(_l) and _c < _l:
                _dir = -1
            dc_dir.append(_dir)
        df["donchian_dir"] = dc_dir

        # SuperTrend(10, 3) —— 黄金常用趋势多空指标
        atr_period = 10
        tr1 = (df["high"] - df["low"]).abs()
        tr2 = (df["high"] - df["close"].shift(1)).abs()
        tr3 = (df["low"] - df["close"].shift(1)).abs()
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
        atr = tr.rolling(atr_period).mean()
        hl2 = (df["high"] + df["low"]) / 2.0
        upper_basic = hl2 + 3.0 * atr
        lower_basic = hl2 - 3.0 * atr

        final_upper = upper_basic.copy()
        final_lower = lower_basic.copy()
        st = pd.Series(index=df.index, dtype=float)
        st_dir = pd.Series(index=df.index, dtype=float)  # 1=多头, -1=空头
        st_signal = pd.Series(index=df.index, dtype=object)  # BUY / SELL / None

        for i in range(1, len(df)):
            if pd.notna(final_upper.iloc[i - 1]):
                if upper_basic.iloc[i] < final_upper.iloc[i - 1] or df["close"].iloc[i - 1] > final_upper.iloc[i - 1]:
                    final_upper.iloc[i] = upper_basic.iloc[i]
                else:
                    final_upper.iloc[i] = final_upper.iloc[i - 1]

            if pd.notna(final_lower.iloc[i - 1]):
                if lower_basic.iloc[i] > final_lower.iloc[i - 1] or df["close"].iloc[i - 1] < final_lower.iloc[i - 1]:
                    final_lower.iloc[i] = lower_basic.iloc[i]
                else:
                    final_lower.iloc[i] = final_lower.iloc[i - 1]

            prev_st = st.iloc[i - 1] if pd.notna(st.iloc[i - 1]) else final_upper.iloc[i - 1]
            if prev_st == final_upper.iloc[i - 1]:
                st.iloc[i] = final_upper.iloc[i] if df["close"].iloc[i] <= final_upper.iloc[i] else final_lower.iloc[i]
            else:
                st.iloc[i] = final_lower.iloc[i] if df["close"].iloc[i] >= final_lower.iloc[i] else final_upper.iloc[i]

            st_dir.iloc[i] = 1.0 if df["close"].iloc[i] > st.iloc[i] else -1.0
            if pd.notna(st_dir.iloc[i - 1]) and st_dir.iloc[i] != st_dir.iloc[i - 1]:
                st_signal.iloc[i] = "BUY" if st_dir.iloc[i] > 0 else "SELL"

        df["supertrend"] = st
        df["supertrend_dir"] = st_dir
        df["supertrend_signal"] = st_signal

        # ── 指标买卖提示 ────────────────────────────────────────────────
        # 只标"事件发生"的那一根（交叉/突破那一刻），不是状态；同一根上多个
        # 指标同时提示时合并成一个标签，如 "EMA·RSI"，避免图上标记打架。
        e20, e50 = df["ema20"], df["ema50"]
        ema_buy = (e20 > e50) & (e20.shift(1) <= e50.shift(1))     # 金叉
        ema_sell = (e20 < e50) & (e20.shift(1) >= e50.shift(1))    # 死叉

        rsi = df["rsi14"]
        rsi_buy = (rsi > 30) & (rsi.shift(1) <= 30)                # 从超卖区回升
        rsi_sell = (rsi < 70) & (rsi.shift(1) >= 70)               # 从超买区回落

        # 唐奇安突破：与"上一根"的轨道比，且只保留首次突破的那一根
        # （等价于通达信 CROSS(C, REF(HHV(H,20),1))，回落后再破才重复提示）
        dc_buy = df["close"] > df["donchian_upper"].shift(1)
        dc_sell = df["close"] < df["donchian_lower"].shift(1)
        dc_buy = dc_buy & ~dc_buy.shift(1, fill_value=False)
        dc_sell = dc_sell & ~dc_sell.shift(1, fill_value=False)

        out: list[dict] = []
        # 同方向唐奇安信号在 8 根内只标一次：趋势中价格贴着轨道反复"重新突破"，
        # 不去抖的话图上会挤出一串同向标签，反而看不清真正的多空切换。
        dc_gap = 8
        dc_last_buy = -dc_gap - 1
        dc_last_sell = -dc_gap - 1
        for i, (_, r) in enumerate(df.iterrows()):
            buy_tags: list[str] = []
            sell_tags: list[str] = []
            if st_signal.iloc[i] == "BUY":
                buy_tags.append("ST")
            elif st_signal.iloc[i] == "SELL":
                sell_tags.append("ST")
            if bool(ema_buy.iloc[i]):
                buy_tags.append("EMA")
            if bool(ema_sell.iloc[i]):
                sell_tags.append("EMA")
            if bool(rsi_buy.iloc[i]):
                buy_tags.append("RSI")
            if bool(rsi_sell.iloc[i]):
                sell_tags.append("RSI")
            if bool(dc_buy.iloc[i]) and i - dc_last_buy > dc_gap:
                buy_tags.append("唐奇安多")
                dc_last_buy = i
            if bool(dc_sell.iloc[i]) and i - dc_last_sell > dc_gap:
                sell_tags.append("唐奇安空")
                dc_last_sell = i

            out.append({
                "time": int(r["time"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["tick_volume"]),
                "ema20": None if pd.isna(r["ema20"]) else float(r["ema20"]),
                "ema50": None if pd.isna(r["ema50"]) else float(r["ema50"]),
                "rsi14": None if pd.isna(r["rsi14"]) else float(r["rsi14"]),
                "macd": None if pd.isna(r["macd"]) else float(r["macd"]),
                "macd_signal": None if pd.isna(r["macd_signal"]) else float(r["macd_signal"]),
                "macd_hist": None if pd.isna(r["macd_hist"]) else float(r["macd_hist"]),
                "boll_mid": None if pd.isna(r["boll_mid"]) else float(r["boll_mid"]),
                "boll_upper": None if pd.isna(r["boll_upper"]) else float(r["boll_upper"]),
                "boll_lower": None if pd.isna(r["boll_lower"]) else float(r["boll_lower"]),
                "donchian_upper": None if pd.isna(r["donchian_upper"]) else float(r["donchian_upper"]),
                "donchian_mid": None if pd.isna(r["donchian_mid"]) else float(r["donchian_mid"]),
                "donchian_lower": None if pd.isna(r["donchian_lower"]) else float(r["donchian_lower"]),
                "donchian_dir": int(r["donchian_dir"]),
                "supertrend": None if pd.isna(r["supertrend"]) else float(r["supertrend"]),
                "supertrend_dir": None if pd.isna(r["supertrend_dir"]) else int(r["supertrend_dir"]),
                "supertrend_signal": None if pd.isna(r["supertrend_signal"]) else str(r["supertrend_signal"]),
                "hints_buy": "·".join(buy_tags) or None,
                "hints_sell": "·".join(sell_tags) or None,
            })
        return out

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

    def get_tick(self, symbol: str | None = None) -> dict:
        self._ensure_connected()
        active = self._active_cfg()
        symbol = symbol or active.get("symbol", "XAUUSDm")
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"获取 tick 失败: {symbol}")
        return {
            "symbol": symbol,
            "time": int(tick.time),
            "bid": float(tick.bid),
            "ask": float(tick.ask),
            "last": float(tick.last) if hasattr(tick, "last") else 0.0,
        }

    def get_account_brief(self) -> dict:
        self._ensure_connected()
        acc = mt5.account_info()
        if acc is None:
            raise RuntimeError(f"获取账户简要信息失败: {mt5.last_error()}")
        return {
            "balance": round(float(acc.balance), 2),
            "equity": round(float(acc.equity), 2),
            "margin": round(float(acc.margin), 2),
            "margin_free": round(float(acc.margin_free), 2),
            "profit": round(float(acc.profit), 2),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    def symbol_meta(self, symbol: str) -> dict:
        """品种合约参数（用于把单笔止损的金额/价差互相换算）。"""
        self._ensure_connected()
        info = mt5.symbol_info(symbol)
        if info is None:
            raise RuntimeError(f"获取品种信息失败: {symbol} err={mt5.last_error()}")
        return {
            "symbol": info.name,
            "digits": int(info.digits),
            "point": float(info.point),
            "trade_tick_value": float(info.trade_tick_value),
            "trade_tick_size": float(info.trade_tick_size),
            "trade_stops_level": int(getattr(info, "trade_stops_level", 0) or 0),
            "volume_min": float(info.volume_min),
            "volume_step": float(info.volume_step),
        }

    def get_positions(self, symbol: str | None = None) -> list[dict]:
        self._ensure_connected()
        if symbol:
            positions = mt5.positions_get(symbol=symbol) or []
        else:
            positions = mt5.positions_get() or []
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
                "strategy": strategy_of(int(p.magic), self.root_dir),
                "comment": p.comment,
                "time": int(p.time),
            }
            for p in positions
        ]

    def close_position(self, ticket: int) -> dict:
        if self._use_bridge():
            result = self.bridge.close_position(ticket)
            ok = bool(result.get("ok", False))
            if not ok:
                raise RuntimeError(f"EA桥接平仓失败: {result}")
            return {
                "status": "OK",
                "ticket": int(ticket),
                "retcode": int(result.get("retcode", 0)),
                "order": int(result.get("order", 0)),
                "comment": str(result.get("message", "bridge")),
            }

        self._ensure_connected()

        # 先精确按 ticket 查，找不到时从全持仓兜底（应对瞬时同步延迟）
        pos_list = mt5.positions_get(ticket=int(ticket)) or []
        if not pos_list:
            all_pos = mt5.positions_get() or []
            pos_list = [p for p in all_pos if int(p.ticket) == int(ticket)]
        if not pos_list:
            raise RuntimeError(f"未找到持仓 ticket={ticket}（可能已平仓或列表延迟）")

        p = pos_list[0]
        symbol = p.symbol
        volume = float(p.volume)

        sym_info = mt5.symbol_info(symbol)
        if sym_info is None:
            raise RuntimeError(f"找不到品种: {symbol}")
        if not sym_info.visible:
            mt5.symbol_select(symbol, True)

        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"无法获取报价: {symbol}")

        if p.type == mt5.ORDER_TYPE_BUY:
            close_type = mt5.ORDER_TYPE_SELL
            price = float(tick.bid)
        else:
            close_type = mt5.ORDER_TYPE_BUY
            price = float(tick.ask)

        digits = int(sym_info.digits)
        price = round(price, digits)

        filling_candidates = [
            mt5.ORDER_FILLING_RETURN,
            mt5.ORDER_FILLING_IOC,
            mt5.ORDER_FILLING_FOK,
        ]

        last_err = None
        for fill_mode in filling_candidates:
            req = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": symbol,
                "volume": volume,
                "type": close_type,
                "position": int(p.ticket),
                "price": price,
                "deviation": 50,
                "magic": int(p.magic),
                "comment": "bidemo_close_position",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": fill_mode,
            }

            result = mt5.order_send(req)
            if result is None:
                last_err = f"mt5返回空: {mt5.last_error()}"
                continue
            if result.retcode == mt5.TRADE_RETCODE_DONE:
                return {
                    "status": "OK",
                    "ticket": int(ticket),
                    "symbol": symbol,
                    "volume": volume,
                    "retcode": int(result.retcode),
                    "order": int(result.order),
                    "comment": result.comment,
                }
            last_err = f"retcode={result.retcode}, comment={result.comment}"

        raise RuntimeError(f"平仓被拒绝: {last_err}")

    def close_all_by_symbol(self, symbol: str) -> dict:
        symbol = (symbol or "").strip()
        if not symbol:
            raise ValueError("symbol 不能为空")

        if self._use_bridge():
            result = self.bridge.close_all_by_symbol(symbol)
            ok = bool(result.get("ok", False))
            if not ok:
                raise RuntimeError(f"EA桥接全平失败: {result}")
            return {
                "status": "OK",
                "symbol": symbol,
                "retcode": int(result.get("retcode", 0)),
                "comment": str(result.get("message", "bridge")),
                "closed_tickets": result.get("closed_tickets", []),
                "failed_tickets": result.get("failed_tickets", []),
            }

        self._ensure_connected()
        positions = mt5.positions_get(symbol=symbol) or []
        closed = []
        failed = []
        for p in positions:
            try:
                self.close_position(int(p.ticket))
                closed.append(int(p.ticket))
            except Exception as e:
                failed.append({"ticket": int(p.ticket), "error": str(e)})

        if failed:
            raise RuntimeError(f"部分持仓平仓失败: {failed}")

        return {
            "status": "OK",
            "symbol": symbol,
            "closed_tickets": closed,
            "retcode": 0,
            "comment": f"close_all_by_symbol done: closed={len(closed)}",
        }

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

    def place_order(self, symbol: str, side: str, lot: float | None = None, dry_run: bool | None = None) -> dict:
        active = self._active_cfg()
        symbol = symbol or active.get("symbol", "EURUSDm")
        lot = lot if lot is not None else active.get("lot", 0.01)
        dry_run = dry_run if dry_run is not None else active.get("dry_run", True)
        sl_points = active.get("sl_points", 300)
        tp_points = active.get("tp_points", 600)
        deviation = active.get("deviation", 20)
        magic = active.get("magic", 0)

        if self._use_bridge():
            if dry_run:
                return {
                    "status": "DRY_RUN",
                    "symbol": symbol,
                    "side": side.upper(),
                    "lot": lot,
                }
            result = self.bridge.place_order(
                symbol=symbol,
                side=side,
                lot=float(lot),
                sl_points=int(sl_points),
                tp_points=int(tp_points),
                deviation=int(deviation),
                magic=int(magic),
                comment="bidemo_ea_bridge",
            )
            ok = bool(result.get("ok", False))
            if not ok:
                raise RuntimeError(f"EA桥接下单失败: {result}")
            return {
                "status": "OK",
                "retcode": int(result.get("retcode", 0)),
                "order": int(result.get("order", 0)),
                "comment": str(result.get("message", "bridge")),
                "symbol": symbol,
                "side": side.upper(),
                "lot": lot,
                "price": float(result.get("price", 0.0)),
            }

        self._ensure_connected()

        symbol_info = mt5.symbol_info(symbol)
        if symbol_info is None:
            raise RuntimeError(f"找不到品种: {symbol}")
        if not symbol_info.visible:
            mt5.symbol_select(symbol, True)

        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            raise RuntimeError(f"无法获取报价: {symbol}")

        point = symbol_info.point
        digits = int(symbol_info.digits)
        # 经纪商最小止损距离（points）
        min_stop_points = int(getattr(symbol_info, "trade_stops_level", 0) or 0)
        # 给一点缓冲，避免跳价导致刚好触线被拒
        min_stop_points = max(min_stop_points, 0) + 5

        # 用户配置的止损止盈 points 需满足最小限制
        eff_sl_points = max(int(sl_points), min_stop_points)
        eff_tp_points = max(int(tp_points), min_stop_points)

        if side.upper() == "BUY":
            order_type = mt5.ORDER_TYPE_BUY
            price = float(tick.ask)
            sl = price - eff_sl_points * point
            tp = price + eff_tp_points * point
        elif side.upper() == "SELL":
            order_type = mt5.ORDER_TYPE_SELL
            price = float(tick.bid)
            sl = price + eff_sl_points * point
            tp = price - eff_tp_points * point
        else:
            raise ValueError(f"无效方向: {side}")

        # 统一价格精度
        price = round(price, digits)
        sl = round(sl, digits)
        tp = round(tp, digits)

        # 优先尝试 RETURN，不支持时降级 IOC / FOK（避免 retcode=10030）
        filling_candidates = [
            mt5.ORDER_FILLING_RETURN,
            mt5.ORDER_FILLING_IOC,
            mt5.ORDER_FILLING_FOK,
        ]

        if dry_run:
            return {
                "status": "DRY_RUN",
                "symbol": symbol,
                "side": side.upper(),
                "lot": lot,
                "price": price,
                "sl": round(sl, 5),
                "tp": round(tp, 5),
            }

        def _send_with(stops_pad_points: int) -> tuple[dict | None, str | None]:
            # 根据补偿 points 重新计算 stops，专门规避 10016
            use_sl_points = eff_sl_points + max(0, int(stops_pad_points))
            use_tp_points = eff_tp_points + max(0, int(stops_pad_points))

            if side.upper() == "BUY":
                _sl = round(price - use_sl_points * point, digits)
                _tp = round(price + use_tp_points * point, digits)
            else:
                _sl = round(price + use_sl_points * point, digits)
                _tp = round(price - use_tp_points * point, digits)

            local_last_err = None
            for fill_mode in filling_candidates:
                request = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": symbol,
                    "volume": lot,
                    "type": order_type,
                    "price": price,
                    "deviation": deviation,
                    "magic": magic,
                    "comment": "bidemo_exness_naked_first",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill_mode,
                }

                # 1) 先 order_check 预检（裸单）
                check = mt5.order_check(request)
                check_ret = getattr(check, "retcode", None) if check is not None else None
                if check is not None and check_ret not in (None, 0, mt5.TRADE_RETCODE_DONE):
                    local_last_err = f"order_check retcode={check_ret}, comment={getattr(check, 'comment', '')}"
                    continue

                # 2) 先裸单成交
                result = mt5.order_send(request)
                if result is None:
                    local_last_err = f"mt5返回空: {mt5.last_error()}"
                    continue
                logger.info("[LIVE] fill=%s pad=%s retcode=%s order=%s comment=%s", fill_mode, stops_pad_points, result.retcode, result.order, result.comment)
                if result.retcode == mt5.TRADE_RETCODE_DONE:
                    # 3) 裸单成交后再补 SLTP（失败也不影响成交）
                    pos_ticket = int(result.order)
                    sreq = {
                        "action": mt5.TRADE_ACTION_SLTP,
                        "symbol": symbol,
                        "position": pos_ticket,
                        "sl": _sl,
                        "tp": _tp,
                    }
                    sres = mt5.order_send(sreq)
                    if sres is not None and sres.retcode == mt5.TRADE_RETCODE_DONE:
                        return ({
                            "status": "OK",
                            "retcode": int(result.retcode),
                            "order": int(result.order),
                            "comment": "filled-then-sltp",
                            "symbol": symbol,
                            "side": side.upper(),
                            "lot": lot,
                            "price": result.price,
                        }, None)
                    return ({
                        "status": "OK",
                        "retcode": int(result.retcode),
                        "order": int(result.order),
                        "comment": f"filled-sltp-failed:{(sres.retcode if sres else 'none')}",
                        "symbol": symbol,
                        "side": side.upper(),
                        "lot": lot,
                        "price": result.price,
                    }, None)

                local_last_err = f"retcode={result.retcode}, comment={result.comment}, price={result.price}"

            return (None, local_last_err)

        # 第一次：按基础 stops
        ok_result, last_err = _send_with(0)
        if ok_result is not None:
            return ok_result

        # 若是 Invalid stops，再自动放宽 stops 进行二次重试
        if last_err and "retcode=10016" in last_err:
            ok_result, last_err2 = _send_with(max(50, min_stop_points))
            if ok_result is not None:
                return ok_result
            if last_err2:
                last_err = f"{last_err}; retry=>{last_err2}"

        raise RuntimeError(f"下单被拒绝: {last_err}")

    # ------------------------------------------------------------------
    # 历史成交
    # ------------------------------------------------------------------

    def get_deal_history(self, date_from: datetime, date_to: datetime) -> list[dict]:
        """读取指定时间区间的历史成交明细。

        返回的是「成交分腿」（deal），而非持仓：一个完整回合通常包含
        一条 entry=0（入场）和一条或多条 entry=1（出场）记录。
        """
        self._ensure_connected()
        deals = mt5.history_deals_get(date_from, date_to)
        if deals is None:
            raise RuntimeError(f"读取历史成交失败: {mt5.last_error()}")
        return self._serialize_deals(deals)

    def get_position_deal_history(self, position_id: int) -> list[dict]:
        """只读取一个持仓编号的全部成交，避免为旧持仓扫描整年账户历史。"""
        self._ensure_connected()
        deals = mt5.history_deals_get(position=int(position_id))
        if deals is None:
            raise RuntimeError(f"读取持仓成交失败 position={position_id}: {mt5.last_error()}")
        return self._serialize_deals(deals)

    @staticmethod
    def _serialize_deals(deals) -> list[dict]:
        rows: list[dict] = []
        for d in deals:
            if d.type not in (mt5.DEAL_TYPE_BUY, mt5.DEAL_TYPE_SELL):
                continue
            rows.append(
                {
                    "ticket": int(d.ticket),
                    "order": int(d.order),
                    "position_id": int(d.position_id),
                    "time": int(d.time),
                    "type": "BUY" if d.type == mt5.DEAL_TYPE_BUY else "SELL",
                    "entry": int(d.entry),
                    "volume": float(d.volume),
                    "price": float(d.price),
                    "profit": float(d.profit),
                    "commission": float(d.commission),
                    "swap": float(d.swap),
                    "fee": float(getattr(d, "fee", 0.0)),
                    "symbol": d.symbol,
                    "magic": int(d.magic),
                    "comment": d.comment,
                    "external_id": getattr(d, "external_id", "") or "",
                }
            )
        rows.sort(key=lambda r: (r["time"], r["ticket"]))
        return rows

    def get_principal(self) -> float:
        self._ensure_connected()
        return daily_risk.day_opening_balance(mt5)

    @staticmethod
    def realized_by_magic(deals: list[dict]) -> dict[int, float]:
        """从已读取的成交分腿中归集今日已实现盈亏。"""
        out: dict[int, float] = {}
        for d in deals:
            if d["entry"] not in (1, 3):
                continue
            magic = int(d["magic"])
            net = d["profit"] + d["commission"] + d["swap"] + d["fee"]
            out[magic] = round(out.get(magic, 0.0) + net, 2)
        return out

    def get_today_realized_by_magic(self) -> dict[int, float]:
        """本交易日各 magic 的已实现盈亏（仅出场分腿；交易日自每日 07:00 起算）。"""
        now = datetime.now()
        start = trading_day.day_start(now)
        deals = self.get_deal_history(start, now + timedelta(minutes=5))
        return self.realized_by_magic(deals)

    def get_today_closed_profits(self) -> list[float]:
        """本交易日逐笔平仓净盈亏（出场分腿，含费用，按时间升序；07:00 起算）。

        2026-12-31 新增：供账户级熔断统计当前连续亏损笔数。
        原实现从 daily_risk 汇总快照取 max_consecutive_losses，语义是
        「历史最大连亏」且不含服务器止损平仓，导致当天连亏 2 笔时
        aggregates.consecutive_losses 仍为 0，连亏熔断防线失效。
        """
        now = datetime.now()
        start = trading_day.day_start(now)
        deals = self.get_deal_history(start, now + timedelta(minutes=5))
        rows: list[tuple[int, float]] = []
        for d in deals:
            if d["entry"] not in (1, 3):
                continue
            net = (float(d["profit"]) + float(d["commission"])
                   + float(d["swap"]) + float(d["fee"]))
            rows.append((int(d["time"]), net))
        rows.sort(key=lambda x: x[0])
        return [p for _, p in rows]

    def get_floating_by_magic(self) -> dict[int, float]:
        """各 magic 当前浮动盈亏。"""
        out: dict[int, float] = {}
        for p in self.get_positions():
            magic = int(p["magic"])
            out[magic] = round(out.get(magic, 0.0) + float(p["profit"]), 2)
        return out


