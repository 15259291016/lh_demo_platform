import argparse
import json
from dataclasses import dataclass

import MetaTrader5 as mt5
import pandas as pd

TIMEFRAME_MAP = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
}


@dataclass
class Settings:
    login: int
    password: str
    server: str
    path: str
    symbol: str
    timeframe: str
    bars: int
    lot: float
    sl_points: int
    tp_points: int
    deviation: int
    magic: int
    dry_run: bool



def load_settings(config_path: str) -> Settings:
    with open(config_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return Settings(**data)



def connect(settings: Settings) -> None:
    if not mt5.initialize(path=settings.path):
        raise RuntimeError(f"MT5 initialize 失败: {mt5.last_error()}")

    if not mt5.login(settings.login, password=settings.password, server=settings.server):
        err = mt5.last_error()
        mt5.shutdown()
        raise RuntimeError(f"MT5 login 失败: {err}")



def get_signal(settings: Settings) -> str:
    timeframe = TIMEFRAME_MAP.get(settings.timeframe.upper())
    if timeframe is None:
        raise ValueError(f"不支持的 timeframe: {settings.timeframe}")

    rates = mt5.copy_rates_from_pos(settings.symbol, timeframe, 0, settings.bars)
    if rates is None or len(rates) < 60:
        raise RuntimeError("K线数据不足，无法计算均线")

    df = pd.DataFrame(rates)
    df["fast"] = df["close"].rolling(20).mean()
    df["slow"] = df["close"].rolling(50).mean()
    df = df.dropna()

    prev = df.iloc[-2]
    curr = df.iloc[-1]

    if prev["fast"] <= prev["slow"] and curr["fast"] > curr["slow"]:
        return "BUY"
    if prev["fast"] >= prev["slow"] and curr["fast"] < curr["slow"]:
        return "SELL"
    return "HOLD"



def has_open_position(settings: Settings) -> bool:
    positions = mt5.positions_get(symbol=settings.symbol)
    if positions is None:
        return False
    return any(p.magic == settings.magic for p in positions)



def place_order(settings: Settings, signal: str) -> None:
    symbol_info = mt5.symbol_info(settings.symbol)
    if symbol_info is None:
        raise RuntimeError(f"找不到品种: {settings.symbol}")

    if not symbol_info.visible and not mt5.symbol_select(settings.symbol, True):
        raise RuntimeError(f"无法选择品种: {settings.symbol}")

    tick = mt5.symbol_info_tick(settings.symbol)
    if tick is None:
        raise RuntimeError(f"无法获取报价: {settings.symbol}")

    point = symbol_info.point

    if signal == "BUY":
        order_type = mt5.ORDER_TYPE_BUY
        price = tick.ask
        sl = price - settings.sl_points * point
        tp = price + settings.tp_points * point
    elif signal == "SELL":
        order_type = mt5.ORDER_TYPE_SELL
        price = tick.bid
        sl = price + settings.sl_points * point
        tp = price - settings.tp_points * point
    else:
        return

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": settings.symbol,
        "volume": settings.lot,
        "type": order_type,
        "price": price,
        "sl": sl,
        "tp": tp,
        "deviation": settings.deviation,
        "magic": settings.magic,
        "comment": "python_mt5_exness_demo",
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": symbol_info.filling_mode,
    }

    if settings.dry_run:
        print(f"[DRY RUN] 准备下单: {request}")
        return

    result = mt5.order_send(request)
    if result is None:
        raise RuntimeError(f"下单失败: {mt5.last_error()}")

    print(f"下单返回: retcode={result.retcode}, comment={result.comment}, order={result.order}")



def run_once(settings: Settings) -> None:
    signal = get_signal(settings)
    print(f"策略信号: {signal}")

    if signal == "HOLD":
        print("无交易信号，结束。")
        return

    if has_open_position(settings):
        print("检测到同 magic 的持仓，跳过开仓。")
        return

    place_order(settings, signal)



def main() -> None:
    parser = argparse.ArgumentParser(description="MT5 + Exness Python 量化交易 Demo")
    parser.add_argument("--config", default="config.json", help="配置文件路径，默认 config.json")
    args = parser.parse_args()

    settings = load_settings(args.config)

    try:
        connect(settings)
        run_once(settings)
    finally:
        mt5.shutdown()


if __name__ == "__main__":
    main()

