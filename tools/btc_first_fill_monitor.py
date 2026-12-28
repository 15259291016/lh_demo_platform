#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
btc_first_fill_monitor.py — 只读监控 BTC 策略持仓与成交事件

只连接已登录的 MT5 终端，不下单、不改任何状态。
只在「状态发生变化」时打印（成交、手数变化、SL 变化、持仓消失），
外加每 60 秒一次心跳，避免日志刷屏。
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import MetaTrader5 as mt5

ROOT = Path(r"E:\code\python\lh_demo_platform")
LOG = ROOT / "logs" / "exness" / "btc_first_fill_monitor.log"
SYMBOL = "BTCUSDm"
MAGIC = 20260413
POLL = 5
DURATION = int(sys.argv[1]) if len(sys.argv) > 1 else 3600


def log(msg):
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def main():
    setting = json.loads((ROOT / "setting.json").read_text(encoding="utf-8"))["EXNESS"]
    if not mt5.initialize(path=setting["path"]):
        log(f"初始化失败: {mt5.last_error()}")
        return
    ti, ai = mt5.terminal_info(), mt5.account_info()
    log(f"=== 监控启动 === account={ai.login} {ai.server} {ai.currency} "
        f"equity={ai.equity:.2f} trade_allowed={ti.trade_allowed}")
    mt5.symbol_select(SYMBOL, True)

    seen_deals = set()
    last_pos_sig = None      # (ticket, volume, sl, tp) 快照
    pos_gone_reported = True
    start = time.time()
    last_heartbeat = 0.0
    trade_allowed_warned = False

    while time.time() - start < DURATION:
        ti = mt5.terminal_info()
        ai = mt5.account_info()
        if ti is None or ai is None:
            log("终端信息获取失败，重试中")
            time.sleep(POLL)
            continue

        if not ti.trade_allowed and not trade_allowed_warned:
            trade_allowed_warned = True
            log("!! 自动交易开关已关闭（trade_allowed=False），下单/改单会被拒(10027)")
        elif ti.trade_allowed and trade_allowed_warned:
            trade_allowed_warned = False
            log("自动交易开关已恢复")

        pos = [p for p in (mt5.positions_get(symbol=SYMBOL) or []) if p.magic == MAGIC]
        sig = tuple(sorted((int(p.ticket), float(p.volume), float(p.sl or 0), float(p.tp or 0))
                           for p in pos))
        if sig != last_pos_sig:
            if last_pos_sig is not None or pos:
                for p in pos:
                    log(f"持仓变化 ticket={p.ticket} {'BUY' if p.type == 0 else 'SELL'} "
                        f"vol={p.volume} open={p.price_open:.2f} cur={p.price_current:.2f} "
                        f"sl={p.sl:.2f} tp={p.tp:.2f} profit={p.profit:+.2f}")
                if not pos and not pos_gone_reported:
                    log(">>> 持仓已全部离场 <<<")
                    pos_gone_reported = True
            if pos:
                pos_gone_reported = False
            last_pos_sig = sig

        # 历史成交（捕获开仓 / 分批平仓 / 全平）
        deals = mt5.history_deals_get(
            datetime.now().replace(hour=0, minute=0, second=0, microsecond=0),
            datetime.now(),
        ) or []
        for d in deals:
            if d.magic != MAGIC or d.ticket in seen_deals:
                continue
            seen_deals.add(d.ticket)
            side = {0: "BUY", 1: "SELL"}.get(d.type, str(d.type))
            entry = {0: "开仓", 1: "平仓", 2: "反手"}.get(d.entry, str(d.entry))
            log(f"成交 deal={d.ticket} order={d.order} {side} {entry} vol={d.volume} "
                f"price={d.price:.2f} commission={d.commission:+.2f} "
                f"fee={d.fee:+.2f} profit={d.profit:+.2f} "
                f"time={datetime.fromtimestamp(d.time):%H:%M:%S}")
            if d.entry == 0:
                log(">>> 新开仓成交 <<<")
            else:
                log(f">>> 平仓成交，实现 {d.profit:+.2f} <<<")

        now = time.time()
        if now - last_heartbeat >= 60:
            last_heartbeat = now
            t = mt5.symbol_info_tick(SYMBOL)
            log(f"心跳 equity={ai.equity:.2f} balance={ai.balance:.2f} "
                f"持仓={len(pos)} 挂单={len(mt5.orders_get(symbol=SYMBOL) or [])} "
                f"bid={t.bid:.2f} ask={t.ask:.2f} trade_allowed={ti.trade_allowed}")

        time.sleep(POLL)

    log("=== 监控结束 ===")
    mt5.shutdown()


if __name__ == "__main__":
    main()
