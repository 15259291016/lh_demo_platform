#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略基类：全局止盈止损总开关（调试用）
=========================================================

配置位于 ``setting.json`` 顶层::

    "GLOBAL_TP_SL": {
      "enabled": true        // true / 缺省 = 正常启用；false = 全局关闭（调试）
    }

作用范围（``enabled=false`` 时）
--------------------------------
* **只影响「单日止盈止损」**（``strategies/common/daily_risk.py``）：
  - 不再触发单日止盈/止损强平，也不再写入当日锁；
  - 当日已存在的锁定记录也忽略（不再拦开仓）。
* **不影响**以下内容，它们照常生效：
  - 策略自身的 ATR 止损 / 三档止盈 / 动态止损 / 单笔止损止盈等本地判定；
  - 每笔下到 MT5 服务器上的挂单 SL/TP（照常挂）；
  - 账户级熔断（``account_risk``）。

读取时机
--------
**只在进程启动时读一次**：策略 ``main()`` / 后端启动时调用
``StrategyBase.load(setting_path)``；运行中修改 ``setting.json`` 不会生效
（不做热加载、不监听文件），要改开关请重启策略进程。

安全口径
--------
配置缺失、文件读不到、解析失败、没写 ``enabled`` → 一律按 ``true`` 处理，
宁可不生效也绝不因为配置写错而意外关掉单日风控。
"""

from __future__ import annotations

import json
import os

# 本文件位于 <root>/strategies/common/strategy_base.py
_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_SETTING_PATH = os.path.join(_ROOT, "setting.json")
CONFIG_SECTION = "GLOBAL_TP_SL"

_TRUTHY = ("1", "true", "yes", "on")
_FALSY = ("0", "false", "no", "off")


def _as_bool(value: object, default: bool = True) -> bool:
    """宽松解析开关值；无法识别时回退 default。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUTHY:
            return True
        if text in _FALSY:
            return False
    return default


class StrategyBase:
    """策略基类（全局止盈止损开关层）。

    各策略进程启动时调用一次 ``StrategyBase.load(setting_path)`` 绑定配置；
    之后公共风控模块只读内存值 ``StrategyBase.tp_sl_enabled()``。
    未调用 ``load`` 时默认 ``True``（正常启用，与改造前行为一致）。
    """

    CONFIG_SECTION = CONFIG_SECTION
    _tp_sl_enabled: bool = True
    _loaded: bool = False
    _source: str = "default(未加载配置，按启用处理)"

    # ── 启动加载（仅一次）────────────────────────────────────────────
    @classmethod
    def load(cls, setting_path: "str | os.PathLike | None" = None) -> bool:
        """启动时读取全局止盈止损开关；每次进程启动只调用一次。

        返回 True=正常启用，False=全局关闭（调试）。
        任何读取/解析异常都回退为 True 并打印提示。
        """
        path = os.fspath(setting_path) if setting_path else DEFAULT_SETTING_PATH
        enabled = True
        source = f"default(未找到或未配置 {CONFIG_SECTION}，按启用处理)"
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except FileNotFoundError:
            print(f"[全局止盈止损] 未找到配置文件 {path}，按默认启用处理")
            cfg = None
        except Exception as exc:  # 解析失败 / 无权限等
            print(f"[全局止盈止损] 读取 {path} 失败（{exc}），按默认启用处理")
            cfg = None
        if isinstance(cfg, dict):
            sec = cfg.get(CONFIG_SECTION)
            if isinstance(sec, dict) and "enabled" in sec:
                enabled = _as_bool(sec.get("enabled"), True)
                source = f"{CONFIG_SECTION}.enabled={str(enabled).lower()}（{path}）"
        cls._tp_sl_enabled = bool(enabled)
        cls._loaded = True
        cls._source = source
        return cls._tp_sl_enabled

    # ── 查询 ──────────────────────────────────────────────────────────
    @classmethod
    def tp_sl_enabled(cls) -> bool:
        """全局止盈止损开关：True=单日止盈止损正常生效；False=全局关闭（调试）。"""
        return bool(cls._tp_sl_enabled)

    @classmethod
    def is_loaded(cls) -> bool:
        return bool(cls._loaded)

    @classmethod
    def describe(cls) -> str:
        """启动日志用的一行状态描述。"""
        state = "启用（单日止盈止损生效）" if cls._tp_sl_enabled else "关闭（调试：单日止盈止损失效）"
        return f"全局止盈止损={state}  来源={cls._source}（仅启动时读取，不热加载）"
