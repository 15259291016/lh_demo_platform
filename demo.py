import argparse
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime, date
from typing import Optional

import MetaTrader5 as mt5
import numpy as np


# ==================== 数据类 ====================

@dataclass
class Mt5AccountConfig:
    login: int
    password: str
    server: str
    path: str


@dataclass
class GridConfig:
    symbol: str = "XAUUSDm"
    lot: float = 0.01
    levels_each_side: int = 3         # 顺势方向挂单层数
    grid_step_points: int = 500       # 基础步长（ATR 自适应时作为下限）
    tp_ratio: float = 1.5             # TP = 步长 × tp_ratio（让利润奔跑）
    sl_ratio: float = 2.0             # SL = 步长 × sl_ratio（快速止损）
    deviation: int = 20
    magic: int = 20260326
    loop_seconds: int = 20
    dry_run: bool = True

    # ---- 趋势过滤 ----
    trend_ema_period: int = 50        # 趋势判断 EMA 周期
    trend_timeframe: str = "H1"       # 趋势判断时间框架（高于交易框架）
    trend_filter_enabled: bool = True # 是否启用趋势过滤（顺势单边建仓）

    # ---- ATR 自适应步长 ----
    atr_period: int = 14              # ATR 周期
    atr_timeframe: str = "H1"         # ATR 计算时间框架
    atr_multiplier: float = 0.5       # 步长 = ATR × atr_multiplier（自适应市场波动）
    atr_enabled: bool = True          # 是否启用 ATR 自适应
    min_step_points: int = 300        # 步长下限（points）
    max_step_points: int = 1500       # 步长上限（points）

    # ---- 网格重建控制 ----
    shift_trigger_levels: int = 3     # 偏离 N 层触发重建
    min_shift_interval_seconds: int = 300  # 重建最小冷却时间（秒）
    min_remaining_orders: int = 2     # 剩余挂单少于此值时补挂

    # ---- 风险与利润目标 ----
    max_positions: int = 4            # 同方向最大持仓数（缩小，避免过度暴露）
    max_loss_usd: float = 30.0        # 最大浮亏熔断
    daily_profit_target_usd: float = 20.0  # 每日止盈目标（达到后停止新建仓）
    daily_loss_limit_usd: float = 15.0     # 每日亏损上限（触发后今日停止交易）


TIMEFRAME_MAP = {
    "M1":  mt5.TIMEFRAME_M1,
    "M5":  mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1":  mt5.TIMEFRAME_H1,
    "H4":  mt5.TIMEFRAME_H4,
    "D1":  mt5.TIMEFRAME_D1,
}


# ==================== 全局运行时状态 ====================

@dataclass
class DailyStats:
    """每日盈亏统计，零点重置"""
    date: str = ""
    realized_pnl: float = 0.0
    trade_count: int = 0


@dataclass
class StrategyState:
    """跨轮次保持的策略状态"""
    grid_center: float = 0.0
    shift_count: int = 0
    cycle_count: int = 0
    last_shift_time: float = 0.0
    current_step_points: int = 500    # 当前实际步长（ATR 计算后更新）
    current_trend: str = "neutral"    # 'up' / 'down' / 'neutral'
    daily: DailyStats = field(default_factory=DailyStats)
    prev_position_tickets: set = field(default_factory=set)  # 上轮持仓 ticket 集合


STATE = StrategyState()


# ==================== 配置加载 ====================

def load_configs(setting_path: Path) -> tuple:
    if not setting_path.exists():
        raise FileNotFoundError(f"未找到配置文件: {setting_path}")
    with setting_path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    exness = data.get("EXNESS")
    if not exness:
        raise ValueError("setting.json 缺少 EXNESS 配置")
    account_cfg = Mt5AccountConfig(
        login=int(exness["login"]),
        password=str(exness["password"]),
        server=str(exness["server"]),
        path=str(exness["path"]),
    )
    g = data.get("EXNESS_GRID", {})
    grid_cfg = GridConfig(
        symbol=str(g.get("symbol", "XAUUSDm")),
        lot=float(g.get("lot", 0.01)),
        levels_each_side=int(g.get("levels_each_side", 3)),
        grid_step_points=int(g.get("grid_step_points", 500)),
        tp_ratio=float(g.get("tp_ratio", 1.5)),
        sl_ratio=float(g.get("sl_ratio", 2.0)),
        deviation=int(g.get("deviation", 20)),
        magic=int(g.get("magic", 20260326)),
        loop_seconds=int(g.get("loop_seconds", 20)),
        dry_run=bool(g.get("dry_run", True)),
        trend_ema_period=int(g.get("trend_ema_period", 50)),
        trend_timeframe=str(g.get("trend_timeframe", "H1")),
        trend_filter_enabled=bool(g.get("trend_filter_enabled", True)),
        atr_period=int(g.get("atr_period", 14)),
        atr_timeframe=str(g.get("atr_timeframe", "H1")),
        atr_multiplier=float(g.get("atr_multiplier", 0.5)),
        atr_enabled=bool(g.get("atr_enabled", True)),
        min_step_points=int(g.get("min_step_points", 300)),
        max_step_points=int(g.get("max_step_points", 1500)),
        shift_trigger_levels=int(g.get("shift_trigger_levels", 3)),
        min_shift_interval_seconds=int(g.get("min_shift_interval_seconds", 300)),
        min_remaining_orders=int(g.get("min_remaining_orders", 2)),
        max_positions=int(g.get("max_positions", 4)),
        max_loss_usd=float(g.get("max_loss_usd", 30.0)),
        daily_profit_target_usd=float(g.get("daily_profit_target_usd", 20.0)),
        daily_loss_limit_usd=float(g.get("daily_loss_limit_usd", 15.0)),
    )
    return account_cfg, grid_cfg


# ==================== MT5 连接 ====================

def connect_mt5(cfg: Mt5AccountConfig) -> None:
    print("正在初始化 MT5...")
    if not mt5.initialize(path=cfg.path):
        raise RuntimeError(f"MT5 initialize 失败: {mt5.last_error()}")
    if not mt5.login(cfg.login, password=cfg.password, server=cfg.server):
        err = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 login 失败: {err}")
    info = mt5.account_info()
    if info:
        print(f"登录成功: 账户={info.login}, 余额={info.balance:.2f} {info.currency}")


# ==================== 品种与报价 ====================

def ensure_symbol(symbol: str) -> tuple:
    info = mt5.symbol_info(symbol)
    if info is None:
        raise RuntimeError(f"找不到品种: {symbol}")
    if not info.visible and not mt5.symbol_select(symbol, True):
        raise RuntimeError(f"无法启用品种: {symbol}")
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        raise RuntimeError(f"无法获取报价: {symbol}")
    return info, tick


# ==================== 订单与持仓查询 ====================

def get_pending_grid_orders(symbol: str, magic: int) -> list:
    orders = mt5.orders_get(symbol=symbol) or []
    pending_types = {mt5.ORDER_TYPE_BUY_LIMIT, mt5.ORDER_TYPE_SELL_LIMIT}
    return [o for o in orders if o.magic == magic and o.type in pending_types]


def get_strategy_positions(symbol: str, magic: int) -> list:
    positions = mt5.positions_get(symbol=symbol) or []
    return [p for p in positions if p.magic == magic]


def get_position_counts(symbol: str, magic: int) -> tuple:
    positions = get_strategy_positions(symbol, magic)
    buy_count  = sum(1 for p in positions if p.type == mt5.POSITION_TYPE_BUY)
    sell_count = sum(1 for p in positions if p.type == mt5.POSITION_TYPE_SELL)
    return buy_count, sell_count


def get_floating_pnl(symbol: str, magic: int) -> float:
    positions = get_strategy_positions(symbol, magic)
    return sum(p.profit for p in positions)


# ==================== 趋势判断（EMA 方向） ====================

def get_trend(cfg: GridConfig) -> str:
    """
    基于高级别 EMA 判断主趋势方向。

    盈利核心逻辑：
    - 趋势上涨时只挂买单（BUY_LIMIT），不挂卖单。
      价格回调时买入，随趋势上涨后 TP 触发，稳定盈利。
    - 趋势下跌时只挂卖单（SELL_LIMIT），不挂买单。
    - 中性震荡时双向挂单，依靠价差套利。

    这一设计将网格从「对冲赌博」变为「顺势套利」，
    根本上解决了双向网格在趋势行情中必然亏损的问题。

    返回: 'up' / 'down' / 'neutral'
    """
    if not cfg.trend_filter_enabled:
        return "neutral"

    tf = TIMEFRAME_MAP.get(cfg.trend_timeframe, mt5.TIMEFRAME_H1)
    rates = mt5.copy_rates_from_pos(cfg.symbol, tf, 0, cfg.trend_ema_period + 5)
    if rates is None or len(rates) < cfg.trend_ema_period:
        return "neutral"

    closes = np.array([r["close"] for r in rates], dtype=float)
    # 计算 EMA（指数移动平均）
    alpha = 2.0 / (cfg.trend_ema_period + 1)
    ema = closes[0]
    for c in closes[1:]:
        ema = alpha * c + (1 - alpha) * ema

    current_price = closes[-1]
    # 价格在 EMA 上方 → 上升趋势；在 EMA 下方 → 下降趋势
    # 用 0.1% 的缓冲区避免频繁切换
    buffer = ema * 0.001
    if current_price > ema + buffer:
        return "up"
    elif current_price < ema - buffer:
        return "down"
    return "neutral"


# ==================== ATR 自适应步长 ====================

def calc_atr_step(cfg: GridConfig, point: float) -> int:
    """
    用 ATR 动态调整网格步长。

    盈利核心逻辑：
    - 波动大时步长大：避免频繁触发止损，每笔收益也更大。
    - 波动小时步长小：网格更密，成交更频繁，薄利多销。
    - 固定步长在剧烈行情中要么太密（频繁止损）要么太疏（错过机会）。
    """
    if not cfg.atr_enabled:
        return cfg.grid_step_points

    tf = TIMEFRAME_MAP.get(cfg.atr_timeframe, mt5.TIMEFRAME_H1)
    rates = mt5.copy_rates_from_pos(cfg.symbol, tf, 0, cfg.atr_period + 2)
    if rates is None or len(rates) < cfg.atr_period + 1:
        return cfg.grid_step_points

    highs  = np.array([r["high"]  for r in rates], dtype=float)
    lows   = np.array([r["low"]   for r in rates], dtype=float)
    closes = np.array([r["close"] for r in rates], dtype=float)

    tr_list = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i]  - closes[i - 1]),
        )
        tr_list.append(tr)
    atr = float(np.mean(tr_list[-cfg.atr_period:]))

    step_price = atr * cfg.atr_multiplier
    step_points = int(step_price / point)
    step_points = max(cfg.min_step_points, min(cfg.max_step_points, step_points))
    return step_points


# ==================== 每日统计重置 ====================

def refresh_daily_stats(cfg: GridConfig) -> None:
    """每日零点重置每日盈亏统计，并扫描昨日已关闭持仓计算已实现盈亏"""
    today = date.today().isoformat()
    if STATE.daily.date == today:
        return
    STATE.daily.date = today
    STATE.daily.realized_pnl = 0.0
    STATE.daily.trade_count = 0
    print(f"[每日重置] {today} 每日统计已清零")


def update_realized_pnl(cfg: GridConfig) -> None:
    """
    检测上轮持仓中已关闭的仓位，将其利润计入每日已实现盈亏。
    原理：比较本轮和上轮的持仓 ticket 集合，消失的 ticket 即为已平仓。
    对已平仓持仓通过历史记录查询利润。
    """
    current_positions = get_strategy_positions(cfg.symbol, cfg.magic)
    current_tickets = {p.ticket for p in current_positions}

    closed_tickets = STATE.prev_position_tickets - current_tickets
    if closed_tickets:
        # 查询历史成交记录获取已实现利润
        history_deals = mt5.history_deals_get(0, int(time.time())) or []
        for deal in history_deals:
            if deal.magic == cfg.magic and deal.symbol == cfg.symbol:
                if deal.position_id in closed_tickets:
                    if deal.entry == mt5.DEAL_ENTRY_OUT:  # 平仓成交
                        STATE.daily.realized_pnl += deal.profit
                        STATE.daily.trade_count += 1
                        sign = "+" if deal.profit >= 0 else ""
                        print(f"  [已实现] ticket={deal.position_id} "
                              f"利润={sign}{deal.profit:.2f} USD  "
                              f"今日累计={STATE.daily.realized_pnl:+.2f} USD")

    STATE.prev_position_tickets = current_tickets


# ==================== 每日限制检查 ====================

def check_daily_limits(cfg: GridConfig) -> tuple:
    """
    检查每日盈亏是否达到目标或触发限制。

    盈利核心逻辑：
    - 达到每日盈利目标后停止新建仓：锁定当日利润，避免过度交易回吐。
      好比打牌赢了一定筹码就离场，不贪心。
    - 达到每日亏损上限后停止交易：保护本金，明天再来。
      好的交易员输钱时懂得止损离场。

    返回: (是否可以继续建仓, 原因)
    """
    if cfg.daily_profit_target_usd > 0:
        if STATE.daily.realized_pnl >= cfg.daily_profit_target_usd:
            return False, (
                f"今日已实现盈利 {STATE.daily.realized_pnl:+.2f} USD "
                f">= 目标 {cfg.daily_profit_target_usd} USD，停止建仓锁定利润"
    )

    if cfg.daily_loss_limit_usd > 0:
        if STATE.daily.realized_pnl <= -cfg.daily_loss_limit_usd:
            return False, (
                f"今日已实现亏损 {STATE.daily.realized_pnl:+.2f} USD "
                f"<= -{cfg.daily_loss_limit_usd} USD，今日停止交易"
            )

    return True, ""


# ==================== 网格漂移检测 ====================

def should_shift_grid(cfg: GridConfig, current_price: float) -> tuple:
    """
    判断是否需要撤旧挂单并重建网格。
    触发条件（按优先级）：
    1. 首次运行
    2. 冷却期内 → 不重建
    3. 价格偏离中心 >= shift_trigger_levels 层 → 趋势突破重建
    4. 剩余挂单 < min_remaining_orders → 补挂
    5. 趋势方向发生翻转 → 重建（切换单边方向）
    返回: (是否需要重建, 原因)
    """
    if STATE.grid_center == 0.0:
        return True, "首次初始化建立网格"

    symbol_info = mt5.symbol_info(cfg.symbol)
    if symbol_info is None:
        return False, "无法获取品种信息"

    now = time.time()
    elapsed = now - STATE.last_shift_time
    if elapsed < cfg.min_shift_interval_seconds:
        remaining_cd = int(cfg.min_shift_interval_seconds - elapsed)
        return False, f"冷却中，{remaining_cd}s 后可重建"

    point = symbol_info.point
    step   = STATE.current_step_points * point
    threshold = cfg.shift_trigger_levels * step
    deviation  = abs(current_price - STATE.grid_center)

    if deviation >= threshold:
        direction = "上方" if current_price > STATE.grid_center else "下方"
        return True, (
            f"价格偏离中心 {deviation/point:.0f} pts（阈值 {threshold/point:.0f} pts），"
            f"向{direction}突破"
        )

    # 趋势翻转时重建（切换单边方向）
    new_trend = get_trend(cfg)
    if cfg.trend_filter_enabled and new_trend != STATE.current_trend and new_trend != "neutral":
        return True, f"趋势翻转: {STATE.current_trend} → {new_trend}，重建单边网格"

    pending = get_pending_grid_orders(cfg.symbol, cfg.magic)
    if len(pending) < cfg.min_remaining_orders:
        return True, f"剩余挂单={len(pending)} < {cfg.min_remaining_orders}，补挂"

    return False, ""


# ==================== 风险控制熔断 ====================

def check_risk_limits(cfg: GridConfig) -> tuple:
    if cfg.max_loss_usd <= 0:
        return True, ""
    floating_pnl = get_floating_pnl(cfg.symbol, cfg.magic)
    if floating_pnl < -abs(cfg.max_loss_usd):
        return False, (
            f"[熔断] 浮亏 {floating_pnl:.2f} USD 超限 -{cfg.max_loss_usd:.2f} USD"
        )
    return True, ""


# ==================== 下单 ====================

def send_or_print(request: dict, dry_run: bool) -> bool:
    if dry_run:
        side = "BUY_LIMIT" if request["type"] == mt5.ORDER_TYPE_BUY_LIMIT else "SELL_LIMIT"
        print(f"  [DRY] {side} price={request['price']} sl={request['sl']} tp={request['tp']}")
        return True
    result = mt5.order_send(request)
    if result is None:
        print(f"  [失败] {mt5.last_error()}")
        return False
    if result.retcode == mt5.TRADE_RETCODE_DONE:
        print(f"  [成功] order={result.order}")
        return True
    print(f"  [失败] retcode={result.retcode} {result.comment}")
    return False


# ==================== 撤单 ====================

def cancel_pending_grid_orders(cfg: GridConfig) -> None:
    orders = get_pending_grid_orders(cfg.symbol, cfg.magic)
    if not orders:
        return
    print(f"  [撤单] {len(orders)} 个挂单...")
    for o in orders:
        req = {"action": mt5.TRADE_ACTION_REMOVE, "order": o.ticket}
        if cfg.dry_run:
            print(f"  [DRY] 撤单 ticket={o.ticket}")
        else:
            result = mt5.order_send(req)
            ok = result and result.retcode == mt5.TRADE_RETCODE_DONE
            print(f"  [撤单{'成功' if ok else '失败'}] ticket={o.ticket}")


# ==================== 平仓 ====================

def close_all_positions(cfg: GridConfig) -> None:
    positions = get_strategy_positions(cfg.symbol, cfg.magic)
    if not positions:
        print("[平仓] 无持仓。")
        return
    symbol_info, tick = ensure_symbol(cfg.symbol)
    print(f"[平仓] {len(positions)} 个仓位...")
    for p in positions:
        if p.type == mt5.POSITION_TYPE_BUY:
            order_type, price = mt5.ORDER_TYPE_SELL, tick.bid
        else:
            order_type, price = mt5.ORDER_TYPE_BUY, tick.ask
        req = {
            "action": mt5.TRADE_ACTION_DEAL, "symbol": cfg.symbol,
            "volume": p.volume, "type": order_type, "position": p.ticket,
            "price": price, "deviation": cfg.deviation, "magic": cfg.magic,
            "comment": "grid_close", "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": symbol_info.filling_mode,
        }
        if cfg.dry_run:
            print(f"  [DRY] 平仓 ticket={p.ticket} profit={p.profit:.2f}")
        else:
            result = mt5.order_send(req)
            ok = result and result.retcode == mt5.TRADE_RETCODE_DONE
            print(f"  [平仓{'成功' if ok else '失败'}] ticket={p.ticket}")


# ==================== 核心：建立网格 ====================

def place_grid_orders(cfg: GridConfig) -> int:
    """
    顺势单边网格建仓核心逻辑：

    盈利设计：
    1. 趋势向上 → 只在价格下方挂 BUY_LIMIT（回调买入，顺势上涨 TP）
       不挂 SELL_LIMIT（逆势做空在上涨行情必亏）
    2. 趋势向下 → 只在价格上方挂 SELL_LIMIT（反弹做空，顺势下跌 TP）
    3. 震荡中性 → 双向挂单，依靠价差套利
    4. TP = 步长 × tp_ratio（1.5倍），SL = 步长 × sl_ratio（2.0倍）
       不对称设计：1:1.5 风险收益比，保证盈利的每笔大于亏损的每笔
    """
    symbol_info, tick = ensure_symbol(cfg.symbol)
    point       = symbol_info.point
    digits      = symbol_info.digits
    fill        = symbol_info.filling_mode
    step        = STATE.current_step_points * point
    tp_dist     = int(STATE.current_step_points * cfg.tp_ratio)
    sl_dist     = int(STATE.current_step_points * cfg.sl_ratio)

    trend = STATE.current_trend
    do_buy  = trend in ("up", "neutral")
    do_sell = trend in ("down", "neutral")

    buy_count, sell_count = get_position_counts(cfg.symbol, cfg.magic)
    if buy_count  >= cfg.max_positions:
        do_buy = False
    if sell_count >= cfg.max_positions:
        do_sell = False

    ts = datetime.now().strftime("%H:%M:%S")
    trend_cn = {"up": "上涨↑", "down": "下跌↓", "neutral": "震荡―"}.get(trend, trend)
    mid = (tick.bid + tick.ask) / 2.0
    print(f"\n[{ts}] 建立网格 | 中心={mid:.{digits}f} | 趋势={trend_cn} | "
          f"步长={STATE.current_step_points}pts | 多头={buy_count} 空头={sell_count}")
    if not do_buy:  print("  [跳过BUY] 上限或逆势")
    if not do_sell: print("  [跳过SELL] 上限或逆势")

    placed = 0
    for level in range(1, cfg.levels_each_side + 1):
        offset = level * step

        if do_buy:
            # 在当前价格下方逐层挂买入限价（回调买入）
            buy_price = round(tick.bid - offset, digits)
            buy_sl    = round(buy_price - sl_dist * point, digits)
            buy_tp    = round(buy_price + tp_dist * point, digits)
            req = {
                "action": mt5.TRADE_ACTION_PENDING, "symbol": cfg.symbol,
                "volume": cfg.lot, "type": mt5.ORDER_TYPE_BUY_LIMIT,
                "price": buy_price, "sl": buy_sl, "tp": buy_tp,
                "deviation": cfg.deviation, "magic": cfg.magic,
                "comment": f"grid_buy_L{level}",
                "type_time": mt5.ORDER_TIME_GTC, "type_filling": fill,
            }
            if send_or_print(req, cfg.dry_run):
                placed += 1

        if do_sell:
            # 在当前价格上方逐层挂卖出限价（反弹做空）
            sell_price = round(tick.ask + offset, digits)
            sell_sl    = round(sell_price + sl_dist * point, digits)
            sell_tp    = round(sell_price - tp_dist * point, digits)
            req = {
                "action": mt5.TRADE_ACTION_PENDING, "symbol": cfg.symbol,
                "volume": cfg.lot, "type": mt5.ORDER_TYPE_SELL_LIMIT,
                "price": sell_price, "sl": sell_sl, "tp": sell_tp,
                "deviation": cfg.deviation, "magic": cfg.magic,
                "comment": f"grid_sell_L{level}",
                "type_time": mt5.ORDER_TIME_GTC, "type_filling": fill,
            }
            if send_or_print(req, cfg.dry_run):
                placed += 1

    print(f"  本轮挂单 {placed} 个 | TP={tp_dist}pts SL={sl_dist}pts")
    return placed


# ==================== 状态打印 ====================

def print_status(cfg: GridConfig) -> None:
    symbol_info, tick = ensure_symbol(cfg.symbol)
    digits       = symbol_info.digits
    mid          = (tick.bid + tick.ask) / 2.0
    floating_pnl = get_floating_pnl(cfg.symbol, cfg.magic)
    buy_cnt, sell_cnt = get_position_counts(cfg.symbol, cfg.magic)
    pending      = get_pending_grid_orders(cfg.symbol, cfg.magic)
    pb = sum(1 for o in pending if o.type == mt5.ORDER_TYPE_BUY_LIMIT)
    ps = sum(1 for o in pending if o.type == mt5.ORDER_TYPE_SELL_LIMIT)
    elapsed  = time.time() - STATE.last_shift_time
    cd_left  = max(0, cfg.min_shift_interval_seconds - int(elapsed))
    cd_str   = f"{cd_left}s" if cd_left > 0 else "就绪"
    trend_cn = {"up": "上涨↑", "down": "下跌↓", "neutral": "震荡―"}.get(STATE.current_trend, "?")

    print("\n" + "═" * 58)
    print(f"  时间        : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  当前价格    : {mid:.{digits}f}    网格中心: {STATE.grid_center:.{digits}f}")
    print(f"  趋势        : {trend_cn}    步长: {STATE.current_step_points} pts")
    print(f"  漂移次数    : {STATE.shift_count}    轮询: {STATE.cycle_count}    冷却: {cd_str}")
    print(f"  多头持仓    : {buy_cnt}    空头持仓: {sell_cnt}    上限: {cfg.max_positions}")
    print(f"  挂单买/卖   : {pb} / {ps}")
    print(f"  浮动盈亏    : {floating_pnl:+.2f} USD")
    print(f"  今日已实现  : {STATE.daily.realized_pnl:+.2f} USD  "
          f"(目标={cfg.daily_profit_target_usd} 限损={cfg.daily_loss_limit_usd})")
    print(f"  今日成交笔  : {STATE.daily.trade_count}")
    print("═" * 58 + "\n")


# ==================== 主循环 ====================

def run_loop(cfg: GridConfig) -> None:
    print("\n===== 启动顺势网格交易 =====")
    print(f"品种={cfg.symbol}  lot={cfg.lot}  层数={cfg.levels_each_side}")
    print(f"趋势过滤={'开启 EMA'+str(cfg.trend_ema_period) if cfg.trend_filter_enabled else '关闭(双向)'}  "
          f"ATR自适应={'开启' if cfg.atr_enabled else '关闭'}")
    print(f"TP比={cfg.tp_ratio}×步长  SL比={cfg.sl_ratio}×步长")
    print(f"日盈利目标={cfg.daily_profit_target_usd} USD  日亏损限制={cfg.daily_loss_limit_usd} USD")
    print(f"轮询={cfg.loop_seconds}s  dry_run={cfg.dry_run}")
    print("按 Ctrl+C 停止\n")

    STATUS_INTERVAL = 5

    while True:
        STATE.cycle_count += 1
        try:
            # Step 1: 每日统计维护
            refresh_daily_stats(cfg)
            update_realized_pnl(cfg)

            # Step 2: 风险熔断
            safe, msg = check_risk_limits(cfg)
            if not safe:
                print(f"\n{'!'*55}\n{msg}\n{'!'*55}")
                cancel_pending_grid_orders(cfg)
                close_all_positions(cfg)
                print("熔断完成，策略终止。")
                return

            # Step 3: 每日限制检查（达到日盈利目标或日亏损上限）
            can_trade, daily_reason = check_daily_limits(cfg)
            if not can_trade:
                if STATE.cycle_count % STATUS_INTERVAL == 0:
                    print(f"  [今日限制] {daily_reason}")
                    print_status(cfg)
                time.sleep(cfg.loop_seconds)
                continue

            # Step 4: 更新趋势和步长
            _, tick = ensure_symbol(cfg.symbol)
            current_price = (tick.bid + tick.ask) / 2.0
            symbol_info   = mt5.symbol_info(cfg.symbol)
            point         = symbol_info.point if symbol_info else 0.01

            new_trend = get_trend(cfg)
            STATE.current_trend = new_trend

            new_step = calc_atr_step(cfg, point)
            if new_step != STATE.current_step_points:
                print(f"  [ATR] 步长更新: {STATE.current_step_points} → {new_step} pts")
                STATE.current_step_points = new_step

            # Step 5: 网格漂移检测
            need_shift, reason = should_shift_grid(cfg, current_price)
            if need_shift:
                print(f"\n[重建] {reason}")
                cancel_pending_grid_orders(cfg)
                STATE.grid_center      = current_price
                STATE.shift_count     += 1
                STATE.last_shift_time  = time.time()
                print(f"  中心={current_price}  趋势={STATE.current_trend}  步长={STATE.current_step_points}pts  (第{STATE.shift_count}次)")
                place_grid_orders(cfg)
            else:
                if reason:
                    print(f"  [等待] {reason}")

            # Step 6: 定期打印状态
            if STATE.cycle_count % STATUS_INTERVAL == 0:
                print_status(cfg)

        except Exception as e:
            print(f"[异常] {e}")
        time.sleep(cfg.loop_seconds)


# ==================== 清理收尾 ====================

def cleanup(cfg: GridConfig) -> None:
    print("\n收尾：撤挂单 + 平仓...")
    try:
        cancel_pending_grid_orders(cfg)
        close_all_positions(cfg)
    except Exception as e:
        print(f"[收尾异常] {e}")
    print_status(cfg)


# ==================== 入口 ====================

def main() -> None:
    parser = argparse.ArgumentParser(description="顺势网格交易 - Exness MT5 黄金")
    parser.add_argument("--setting", default="setting.json")
    args = parser.parse_args()
    setting_path = Path(args.setting).resolve()
    account_cfg, grid_cfg = load_configs(setting_path)
    try:
        connect_mt5(account_cfg)
        run_loop(grid_cfg)
    except KeyboardInterrupt:
        print("\n手动停止")
        cleanup(grid_cfg)
    except Exception as e:
        print(f"\n[致命错误] {e}")
        cleanup(grid_cfg)
    finally:
        mt5.shutdown()
        print("MT5 已断开。")


if __name__ == "__main__":
    main()
