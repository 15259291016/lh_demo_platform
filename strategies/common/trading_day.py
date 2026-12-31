#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""风控「交易日」边界：每日 07:00 切日（替代自然日 00:00）。

背景
----
原先所有当日口径（账户级熔断、策略级单日止盈止损、当日开盘余额、当日已实现盈亏）
都按自然日 00:00 切分。问题是：跨零点后亏损额度立刻「洗白」，凌晨几笔亏损会被
算到新的一天，等于变相放大单日风险敞口。改为 07:00 切日后，一个交易日的统计区间
是「当日 07:00 → 次日 07:00」。

约定
----
* ``day_start(ref)``  返回 ref 所属交易日的起点（ref < 当日 07:00 时回退到前一日 07:00）。
* ``day_str(ref)``    返回 ref 所属交易日的标签（起点所在自然日，``YYYY-MM-DD``）。
* 切日小时可用环境变量 ``TRADING_DAY_RESET_HOUR`` 覆盖（0-23，默认 7），
  便于回归测试；改动它等于改口径，必须重新验证风控。

本模块只做时间换算，不读文件、不依赖 MT5、不产生副作用。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta

DEFAULT_RESET_HOUR = 7


def reset_hour() -> int:
    """当前生效的切日小时（0-23）。环境变量非法时回落默认值。"""
    raw = os.environ.get("TRADING_DAY_RESET_HOUR", "")
    try:
        hour = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_RESET_HOUR
    return hour if 0 <= hour <= 23 else DEFAULT_RESET_HOUR


def day_start(ref: datetime | None = None) -> datetime:
    """ref 所属交易日的起点。"""
    ref = ref or datetime.now()
    start = ref.replace(hour=reset_hour(), minute=0, second=0, microsecond=0)
    if ref < start:
        start -= timedelta(days=1)
    return start


def day_end(ref: datetime | None = None) -> datetime:
    """ref 所属交易日的终点（= 下一交易日起点，不含）。"""
    return day_start(ref) + timedelta(days=1)


def day_str(ref: datetime | None = None) -> str:
    """ref 所属交易日的标签，格式 YYYY-MM-DD。"""
    return day_start(ref).date().isoformat()


def day_start_ts(ref: datetime | None = None) -> int:
    """ref 所属交易日起点的 Unix 秒。"""
    return int(day_start(ref).timestamp())


def in_day(ts: int, ref: datetime | None = None) -> bool:
    """Unix 秒 ts 是否落在 ref 所属交易日区间内。"""
    start = day_start_ts(ref)
    return start <= int(ts) < start + 86400
