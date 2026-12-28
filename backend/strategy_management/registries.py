"""Static per-platform strategy registrations."""
from pathlib import Path

from .models import StrategyRegistry, StrategySpec
from .binance_demo_config import BinanceDemoConfig
from .binance_btc_fast_attack_config import BinanceBtcFastAttackConfig
from .binance_btc_range_config import BinanceBtcRangeConfig
from .binance_btc_perpetual_config import BinanceBtcPerpetualConfig


def build_exness_registry(project_root: str | Path) -> StrategyRegistry:
    root = Path(project_root).resolve()
    specs = [
        StrategySpec("gold_trade", "exness", "黄金主策略", "黄金趋势策略与交易控制", "mt5", root / "strategies/gold_trade/gold_trade.py", root / "strategies/gold_trade", "EXNESS"),
        StrategySpec("gold_box_hedge", "exness", "黄金箱体对冲", "黄金箱体对冲策略", "mt5", root / "strategies/gold_trade/gold_box_hedge.py", root / "strategies/gold_trade", None),
        StrategySpec("gold_donchian", "exness", "黄金唐奇安", "黄金唐奇安突破策略", "mt5", root / "strategies/gold_trade/gold_donchian.py", root / "strategies/gold_trade", None),
        StrategySpec("gold_score_gate", "exness", "黄金评分门槛", "黄金评分门槛实验策略", "mt5", root / "strategies/gold_trade/gold_score_gate.py", root / "strategies/gold_trade", None),
        StrategySpec("gold_trade_guard", "exness", "黄金快攻护栏版", "黄金快攻母本 + 开仓前避峰/插针/高波动护栏(magic 20260412)", "mt5", root / "strategies/gold_trade/gold_trade_guard.py", root / "strategies/gold_trade", None),
        StrategySpec("gold_trade_candle_confirm", "exness", "Gold Fast Attack Candle Confirm", "Independent copy with closed breakout candle confirmation", "mt5", root / "strategies/gold_trade/gold_trade_candle_confirm.py", root / "strategies/gold_trade", None),
        StrategySpec("gold_score_gate_candle_confirm", "exness", "Gold Score Gate Candle Confirm", "Independent score gate copy with closed breakout candle confirmation", "mt5", root / "strategies/gold_trade/gold_score_gate_candle_confirm.py", root / "strategies/gold_trade", None),
        StrategySpec("gold_trade_guard_candle_confirm", "exness", "Gold Trade Guard Candle Confirm", "Independent guard copy with closed breakout candle confirmation", "mt5", root / "strategies/gold_trade/gold_trade_guard_candle_confirm.py", root / "strategies/gold_trade", None),
        StrategySpec("usoil_volrisk", "exness", "USOIL 阶段记忆+振幅法", "多周期阶段记忆投票入场 + 振幅法止盈止损 + 入场极值过滤；模型只做波动率门控，不预测方向(magic 20261218)", "mt5", root / "strategies/exness/usoil_volrisk/usoil_volrisk.py", root / "strategies/exness/usoil_volrisk", None),
        StrategySpec("btc_trade_guard", "exness", "BTC快攻护栏版", "BTC 快攻 + 开仓前避峰/插针/高波动护栏，参数按 BTCUSDm 实测标定(magic 20260413)", "mt5", root / "strategies/btc_trade/btc_trade_guard.py", root / "strategies/btc_trade", None),
    ]
    return StrategyRegistry("exness", root, specs)


def build_binance_registry(project_root: str | Path) -> StrategyRegistry:
    root = Path(project_root).resolve()
    demo_dir = root / "strategies" / "binance" / "demo_sma_crossover"
    fast_attack_dir = root / "strategies" / "binance" / "btc_fast_attack"
    specs = [
        StrategySpec("btc_perpetual", "binance", "BTC 永续合约快攻", "趋势行情及高周期同向过滤，默认用 M5 KDJ 确认入场；支持显式启用 U 本位合约测试网下单。", "python-binance-usdm-signal", root / "strategies/binance/btc_perpetual/main.py", root / "strategies/binance/btc_perpetual", "BINANCE_BTC_PERPETUAL", BinanceBtcPerpetualConfig),
        StrategySpec("btc_range", "binance", "BTC 永续布林带回归", "震荡行情布林带及 RSI 回归；支持显式启用 U 本位合约测试网下单。", "python-binance-usdm-signal", root / "strategies/binance/btc_range/main.py", root / "strategies/binance/btc_range", "BINANCE_BTC_RANGE", BinanceBtcRangeConfig),
        StrategySpec("event_direction", "binance", "事件合约十分钟模拟策略", "BTC/ETH U本位行情滚动预测，模型未经校准，仅创建本地模拟订单，不连接实盘。", "python-binance-usdm-paper", root / "strategies/binance/event_direction/main.py", root / "strategies/binance/event_direction"),
        StrategySpec(
            "btc_fast_attack", "binance", "BTC 快攻策略",
            "BTCUSDT U 本位 M5 RSI/EMA/突破策略；可显式启用测试网市价单，按 ATR 止损/止盈和持仓时限管理。",
            "python-binance-usdm-testnet", fast_attack_dir / "main.py", fast_attack_dir,
            "BINANCE_BTC_FAST_ATTACK", BinanceBtcFastAttackConfig,
        ),
        StrategySpec(
            "demo_sma_crossover", "binance", "SMA 均线交叉 Demo",
            "BTCUSDT U 本位 SMA 交叉；可显式启用测试网市价单，止盈止损和超时退出均可配置。",
            "python-binance-usdm-testnet", demo_dir / "main.py", demo_dir,
            "BINANCE_DEMO", BinanceDemoConfig,
        ),
    ]
    return StrategyRegistry("binance", root, specs)
