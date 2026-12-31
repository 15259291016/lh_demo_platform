#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Exness MT5 断线检测与恢复 · 五策略共用模块（E2）。

契约：EXNESS_MT5_RECOVERY_CONTRACT.md 第 2 节（冻结）。

职责边界
--------
1. 只负责「检测 / 闸门 / 退避重连 / 对账 / 状态上报」，不触碰任何策略的
   入场信号、出场信号、magic、手数与止盈止损参数。
2. 状态文件 ``runtime/exness_strategy_status/<name>.json`` 每 5 秒原子写入；
   事件追加到同目录 ``events.jsonl``。绝不写入密码 / path / API key。
3. 当日锁只读 ``runtime/daily_risk_state.json``（通过策略注册的 daily_lock
   hook），本模块从不覆盖、不静默恢复。
4. MT5 实际返回值是账户核对的唯一真相源；成交结果不明时先对账再放行开仓。

线程 / 进程模型：单策略进程内单实例。所有可变状态仅保存在内存中。
"""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

__all__ = [
    "RecoveryMonitor", "HARD_REJECT_RETCODES", "LogRateLimiter",
    "signal_fingerprint", "SIGNAL_REJECT_COOLDOWN_SECONDS",
]


# 明确拒单后，同一持续信号在冷却期内不再重发（避免主循环每轮重复 order_send）。
# 只按「品种|方向|止损价」做指纹：sl 基于已收盘 K 线，同一根 K 线内稳定；
# 不纳入逐 tick 变化的 entry，否则指纹每轮都不同、去重失效。
SIGNAL_REJECT_COOLDOWN_SECONDS = 300.0


def signal_fingerprint(symbol, direction, sl, lot=None) -> str:
    """稳定信号指纹：同一根 K 线上的同一信号跨主循环轮次保持一致。"""
    try:
        sl_key = f"{float(sl):.2f}"
    except (TypeError, ValueError):
        sl_key = str(sl)
    lot_key = "" if lot is None else f"|{float(lot):.4f}"
    return f"{symbol}|{int(direction)}|{sl_key}{lot_key}"


# ──────────────────────────────────────────────────────────────────────
# 小工具
# ──────────────────────────────────────────────────────────────────────
def _iso(ts: Optional[float] = None) -> str:
    """本地时区 RFC3339（与契约示例 +08:00 一致）。"""
    if ts is None:
        ts = time.time()
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")
    except Exception:
        return ""


def _mask_login(login: Any) -> str:
    raw = str(login or "")
    if not raw:
        return ""
    return "***" + (raw[-4:] if len(raw) > 4 else raw)


_MODE_MAP_STR = {
    "0": "demo", "demo": "demo", "sim": "demo",
    "1": "contest", "contest": "contest",
    "2": "real", "real": "real", "live": "real",
}
_MODE_MAP_INT = {0: "demo", 1: "contest", 2: "real"}

# 拦截源优先级：数值越小越优先。执行 / 对账类优先于行情类，
# 保证行情恢复只解除行情拦截，不会掩盖「委托结果未知」（EX-R01）。
_BLOCK_PRIORITY = {
    "account": 0,
    "connection": 1,
    "execution": 2,
    "deals": 3,
    "positions": 4,
    "bars": 5,
}

# 首轮只纳入本轮任务明确的 10019；其他拒单码保持原行为。
# 明确拒单代表服务器已拒绝请求，不会产生成交/持仓，不能登记待确认委托。
HARD_REJECT_RETCODES = frozenset({10019})

# 只限频重复量大的事件；重连成功、账户核验等状态切换日志仍逐条输出。
_THROTTLED_EVENT_CODES = {
    "data_fail": "DATA_FAIL",
    "order_still_pending": "ORDER_STILL_PENDING",
    "order_rejected_terminal": "ORDER_REJECTED_TERMINAL",
}


class LogRateLimiter:
    """按 (strategy_id, code, reason[:80]) 限频重复日志。

    首次立即放行；同键 60 秒内抑制；窗口到期后放行一条并附 ``suppressed=N``
    （N 为上一窗口被抑制的条数）。状态文件与心跳不经过本限流器。
    """

    def __init__(self, interval_seconds: float = 60.0, clock: Optional[Callable] = None):
        self.interval_seconds = float(interval_seconds)
        self._clock = clock or time.time
        self._state: dict[tuple, tuple] = {}

    def set_clock(self, clock: Optional[Callable]) -> None:
        self._clock = clock or time.time

    def allow(self, strategy_id, code, reason="", *, now=None) -> tuple:
        key = (str(strategy_id), str(code), str(reason or "")[:80])
        ts = float(self._clock() if now is None else now)
        last_ts, suppressed = self._state.get(key, (None, 0))
        if last_ts is None:
            self._state[key] = (ts, 0)
            return True, 0
        if ts - last_ts < self.interval_seconds:
            self._state[key] = (last_ts, suppressed + 1)
            return False, suppressed + 1
        # 窗口到期：补上累计抑制条数后放行
        self._state[key] = (ts, 0)
        return True, suppressed


def _mode_name(mode: Any) -> str:
    if mode is None:
        return ""
    if isinstance(mode, bool):
        return "demo" if not mode else "real"
    if isinstance(mode, int):
        return _MODE_MAP_INT.get(mode, str(mode))
    text = str(mode).strip().lower()
    return _MODE_MAP_STR.get(text, text)


def _mt5_module():
    """延迟导入 MT5，便于在无终端环境做语法 / 单测。"""
    try:
        import MetaTrader5 as mt5  # type: ignore
        return mt5
    except Exception:
        return None


_SENSITIVE_KEYS = {
    "password", "passwd", "pwd", "path", "mt5_path", "api_key", "apikey",
    "token", "secret", "login", "credential", "credentials",
}


def _sanitize(obj: Any) -> Any:
    """事件 detail / extra 脱敏，防止凭证写进状态文件。"""
    if isinstance(obj, dict):
        return {
            str(k): _sanitize(v)
            for k, v in obj.items()
            if str(k).lower().replace("-", "_") not in _SENSITIVE_KEYS
        }
    if isinstance(obj, (list, tuple)):
        return [_sanitize(x) for x in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)[:300]


def _normalize_lock(lock: Any) -> dict:
    if isinstance(lock, dict):
        return {
            "locked": bool(lock.get("triggered", lock.get("locked", False))),
            "kind": str(lock.get("kind", "") or ""),
            "at": str(lock.get("at", "") or ""),
        }
    if isinstance(lock, bool):
        return {"locked": lock, "kind": "", "at": ""}
    return {"locked": False, "kind": "", "at": ""}


class RecoveryMonitor:
    """五策略共用的断线检测 / 开仓闸门 / 退避重连 / 状态上报。

    构造签名严格遵循契约 2.1；另外提供若干 ``set_*_hook`` 注册方法，让
    策略把「自己的 MT5 凭据 / 品种 / magic / 对账逻辑」注入进来，公共模块
    本身不持有、不输出任何凭证。
    """

    def __init__(self, strategy_id, status_path, *, heartbeat_seconds=5.0,
                 stale_seconds=15.0, fail_limit=3,
                 backoff_seconds=(1, 2, 4, 8, 16, 30),
                 expected_login=None, expected_server=None, expected_mode=None,
                 log_interval_seconds=60.0, log_clock=None):
        self.strategy_id = str(strategy_id)
        self.status_path = Path(status_path)
        self.heartbeat_seconds = float(heartbeat_seconds)
        self.stale_seconds = float(stale_seconds)
        self.fail_limit = int(fail_limit)
        self.backoff_seconds = tuple(float(x) for x in (backoff_seconds or (30.0,)))

        # 期望账户参数：均只来自启动上下文，绝不写进状态文件
        self.expected_login = expected_login
        self.expected_server = expected_server
        self.expected_mode = expected_mode

        # 进程身份：boot_id / boot_at 进程内生成一次后保持不变
        self.boot_id = str(uuid.uuid4())
        self.boot_at = _iso()
        self.pid = os.getpid()

        self._heartbeat_at = time.time()
        self._data_at: dict = {}
        self._failures: dict = {}
        self._account = {
            "login_masked": "", "server": "", "mode": "",
            "verified": False, "seen": False,
        }
        self._account_block = False
        # 按来源分别保存拦截，互不覆盖；生效拦截由 _immediate_block 优先级选出。
        self._blocks: dict[str, tuple[str, str]] = {}   # source -> (code, reason)
        self._need_reconcile = False
        # 待确认委托：order_send 结果不明时登记；只有核实到该笔委托才放行。
        # "UNKNOWN" 表示确实有未确认委托但拿不到 ticket，不得被任意成交放行。
        self._pending_order: Optional[str] = None
        self._confirmed_orders: list = []
        # 明确拒单（如 10019）的信号指纹 -> 冷却到期时间戳。
        # 瞬时状态：只在本进程内存保留，不写状态文件，不进版本，重启清空。
        self._signal_rejects: dict[str, float] = {}
        self._conn = "unknown"
        self._reason = ""
        self._reconnecting = False
        self._next_reconnect_at = 0.0
        self._last_publish = 0.0
        self._daily_lock = {"locked": False, "kind": "", "at": ""}
        self._reconciled_positions: list = []

        # 策略注入的钩子
        self._reconnect_fn: Optional[Callable] = None
        self._account_fn: Optional[Callable] = None
        self._positions_fn: Optional[Callable] = None
        self._deals_fn: Optional[Callable] = None
        self._bars_fn: Optional[Callable] = None
        self._daily_lock_fn: Optional[Callable] = None
        self._unprotected_fn: Optional[Callable] = None
        self._log_fn: Optional[Callable] = None
        self._log_limiter = LogRateLimiter(log_interval_seconds, clock=log_clock)
        self._expected_symbol: Optional[str] = None
        self._expected_magic: Optional[int] = None

    @property
    def _immediate_block(self) -> Optional[tuple]:
        """当前生效的拦截（按优先级取一条），供闸门 / 状态上报只读使用。

        各来源独立保存，互不覆盖；行情成功只清 bars 来源，委托结果未知
        必须由成交对账成功清除（EX-R01）。
        """
        if not self._blocks:
            return None
        key = min(self._blocks, key=lambda k: _BLOCK_PRIORITY.get(k, 99))
        return self._blocks[key]

    def _set_block(self, source: str, code: str, reason: str) -> None:
        """登记某来源的拦截；同来源后一次覆盖前一次。"""
        src = str(source)
        self._blocks[src] = (str(code), str(reason or "")[:300])
        self._reason = self._blocks[src][1]

    def _clear_block(self, source: str) -> None:
        """只解除指定来源的拦截，保留其它来源的拦截与原因。"""
        self._blocks.pop(str(source), None)
        block = self._immediate_block
        if block:
            self._reason = block[1]

    # ── 钩子注册（实现细节，不属于冻结 API） ───────────────────────────
    def set_reconnect_hook(self, fn: Callable) -> None:
        """重建 MT5 连接（含凭据重新登录），返回 True 表示连接可用。"""
        self._reconnect_fn = fn

    def set_account_hook(self, fn: Callable) -> None:
        """返回 mt5.account_info()（或等价对象），失败返回 None。"""
        self._account_fn = fn

    def set_positions_hook(self, fn: Callable) -> None:
        """返回按账户+品种+magic 过滤后的持仓列表；读取失败返回 None。"""
        self._positions_fn = fn

    def set_deals_hook(self, fn: Callable) -> None:
        """补读并去重成交；返回成交行，或 ``{"ok": bool, "deals": [...]}``。

        旧版只返回 bool（仅表示读取成功），恢复模块拿不到可关联原委托的
        成交记录（EX-R01-D）。bool 仍兼容，但不会核实任何委托。
        """
        self._deals_fn = fn

    def set_bars_hook(self, fn: Callable) -> None:
        """验证策略所需行情，返回 True 表示 K 线可读。"""
        self._bars_fn = fn

    def set_daily_lock_hook(self, fn: Callable) -> None:
        """返回 daily_risk.get_lock(name) 的原始 dict（只读）。"""
        self._daily_lock_fn = fn

    def set_unprotected_hook(self, fn: Callable) -> None:
        """返回缺少服务器端 SL/TP 的持仓数量。"""
        self._unprotected_fn = fn

    def set_log_hook(self, fn: Callable) -> None:
        """可选：把关键事件同步到策略日志 fn(msg)。"""
        self._log_fn = fn

    def set_log_clock(self, clock: Optional[Callable]) -> None:
        """替换日志限频时钟，供替身自测使用；不改变心跳/状态时钟。"""
        self._log_limiter.set_clock(clock)

    def log_throttled(self, code: str, reason: str, message: str, *, now=None) -> bool:
        """重复日志限频输出；状态与心跳仍按原频率写入。"""
        allow, suppressed = self._log_limiter.allow(
            self.strategy_id, code, reason, now=now)
        if not allow:
            return False
        suffix = f" suppressed={suppressed}" if suppressed else ""
        if self._log_fn is not None:
            try:
                self._log_fn(f"{message}{suffix}")
            except Exception:
                pass
        return True

    def set_position_filter(self, *, symbol=None, magic=None) -> None:
        self._expected_symbol = str(symbol) if symbol else None
        if magic is not None:
            self._expected_magic = int(magic)

    # ── 契约 2.1 公共 API ──────────────────────────────────────────────
    def note_heartbeat(self) -> None:
        """主循环每轮调用：只刷新心跳，不代表任何数据读取成功。"""
        self._heartbeat_at = time.time()
        self._refresh_connection()

    def note_data_ok(self, kind: str) -> None:
        """关键数据读取成功；kind: bars / deals / positions / tick / execution。

        注意：K 线非空但最后一根时间未推进属于「等待新 K 线」，调用方仍应
        调本方法——无新 K 线不等于读取失败，不计入失败次数。

        每种数据只解除自己来源的拦截。**成交读取成功只代表历史可读，不代表
        原委托结果已核实**：空列表或无关成交都不得解除执行拦截（EX-R01-A/B），
        只有 ``confirm_pending_order()`` 核实到原委托后才放行（EX-R01-C）。
        """
        key = str(kind)
        self._failures[key] = 0
        self._data_at[key] = time.time()
        if key == "bars":
            # 行情恢复只解除行情拦截；委托结果未知必须等成交对账确认（EX-R01）
            self._clear_block("bars")
        elif key == "deals":
            self._need_reconcile = False
            self._clear_block("deals")
            self._clear_block("positions")
            # 注意：这里刻意不清 execution —— 读取成功 ≠ 委托结果已核实
        elif key == "positions":
            self._clear_block("positions")
        elif key == "execution":
            # 调用方已明确确认委托结果（如 order_send 返回 DONE）
            self._pending_order = None
            self._clear_block("execution")
        self._refresh_connection()

    def note_data_fail(self, kind: str, err: str, *, pending=None) -> None:
        """关键数据读取失败，累计连续失败次数。

        ``pending`` 仅用于 ``execution``：登记结果未知的委托 ticket / order id。

        账户 / 执行 / 持仓 / 成交类失败立即阻止开仓，不等 fail_limit。
        行情 bars：首次失败即拦截本轮开仓（DATA_UNAVAILABLE，不触发重连）；
        连续 fail_limit 次失败才升级为 DATA_STALE，交给主循环触发退避重连。
        这样「账户在线但读不到 K 线」时不会带着旧行情继续开仓，也不会因
        一次抖动就重启整个会话。无新 K 线仍走 note_data_ok，不计失败。
        """
        key = str(kind)
        err_s = str(err or "")[:300]
        self._failures[key] = int(self._failures.get(key, 0)) + 1
        self._reason = f"{key}: {err_s}"

        if key == "account_info":
            self._account_block = True
            self._set_block("account", "ACCOUNT_UNVERIFIED", f"账户校验失败：{err_s}")
        elif key == "execution":
            self._pending_order = str(pending) if pending is not None else "UNKNOWN"
            self._set_block("execution", "RECOVERING", f"执行链路异常，需重连核对：{err_s}")
        elif key in ("deals", "positions"):
            self._need_reconcile = True
            label = "成交" if key == "deals" else "持仓"
            self._set_block(key, "RECONCILE_PENDING", f"{label}读取失败，先对账防重发：{err_s}")
        elif key == "bars":
            cnt = int(self._failures[key])
            if cnt >= self.fail_limit:
                # 达阈值：升级为可恢复码，主循环据此触发退避重连。
                self._set_block("bars", "DATA_STALE", f"行情连续 {cnt} 次读取失败，需重连：{err_s}")
            else:
                # 首次/前两次：只拦本轮新开仓，不触发重连（避免抖动误重连）。
                self._set_block("bars", "DATA_UNAVAILABLE", f"行情读取失败，本轮禁止开仓：{err_s}")
        self._event("data_fail", "warn", {
            "kind": key, "error": err_s, "failures": self._failures[key],
        })
        self._refresh_connection()

    @staticmethod
    def _owning_order_ids(row) -> set:
        """从成交记录取「所属委托编号」（EX-R01-E）。

        MT5 的 ``ticket`` 是成交号，``order`` / ``order_id`` 才是产生该笔成交
        的委托号。待确认委托登记的是 ``order_send`` 返回的 order，因此只能
        用 order/order_id 关联；否则 ``ticket=9001, order=8888`` 会被误当成
        原委托已成交而放行。缺少所属委托编号的记录一律不参与匹配。
        """
        ids = set()
        if isinstance(row, dict):
            get = row.get
        else:
            get = lambda k: getattr(row, k, None)
        for key in ("order", "order_id"):
            try:
                value = get(key)
            except Exception:
                continue
            if value not in (None, 0, "", "0"):
                ids.add(str(value))
        return ids

    # 兼容旧调用名；语义已收紧为「只取所属委托编号」
    _row_ids = _owning_order_ids

    def confirm_pending_order(self, ticket=None) -> bool:
        """核实待确认委托结果后才解除执行拦截。

        - 未登记待确认委托 → 无操作；
        - 登记为 ``UNKNOWN``（拿不到 ticket）→ 不允许靠任意成交放行，
          调用方必须改用 ``note_data_ok("execution")`` 显式确认；
        - ticket 与登记的委托一致 → 解除拦截并记录已核实，重复调用幂等。
        """
        if not self._pending_order or self._pending_order == "UNKNOWN":
            return False
        if ticket is None or str(ticket) != str(self._pending_order):
            return False
        confirmed = str(ticket)
        if confirmed not in self._confirmed_orders:
            self._confirmed_orders.append(confirmed)
        self._pending_order = None
        self._clear_block("execution")
        self._event("order_confirmed", "info", {"ticket": confirmed})
        self._refresh_connection()
        return True

    def note_order_terminal(self, retcode: int, order=None) -> bool:
        """服务器明确拒单：终结本次请求，不新增待确认委托、不自动重发。

        只有本次拒单编号与当前 ``pending_order`` 完全一致时才清除该执行拦截；
        ``UNKNOWN``、其他委托编号、行情/持仓/成交/账户拦截和当日锁都不受影响。
        """
        try:
            rc = int(retcode)
        except (TypeError, ValueError):
            return False
        if rc not in HARD_REJECT_RETCODES:
            return False

        current = str(self._pending_order or "")
        oid = "" if order is None else str(order)
        cleared = False
        if current and current != "UNKNOWN" and oid and current == oid:
            self._pending_order = None
            self._clear_block("execution")
            cleared = True

        self._event("order_rejected_terminal", "info", {
            "retcode": rc,
            "order": oid,
            "pending_before": current,
            "cleared": cleared,
        })
        self._refresh_connection()
        return cleared

    def note_signal_rejected(self, signal_key, *, cooldown_seconds=None, now=None) -> None:
        """登记「明确拒单」的信号指纹，进入本地冷却期。

        仅针对已确认的硬拒单（如 10019）；不改变任何开仓闸门拦截来源，
        只让同一持续信号在冷却期内被 ``is_signal_suppressed`` 判定为跳过，
        避免主循环每轮对同一信号重复 order_send。
        """
        key = str(signal_key or "")
        if not key:
            return
        ts = float(self._log_limiter._clock() if now is None else now)
        cd = float(SIGNAL_REJECT_COOLDOWN_SECONDS if cooldown_seconds is None
                   else cooldown_seconds)
        self._signal_rejects[key] = ts + max(0.0, cd)
        self._event("order_signal_suppressed", "info", {
            "signal": key, "cooldown_seconds": cd,
        })

    def is_signal_suppressed(self, signal_key, *, now=None) -> bool:
        """同一信号是否仍处于明确拒单冷却期（到期自动失效）。"""
        key = str(signal_key or "")
        if not key:
            return False
        until = self._signal_rejects.get(key)
        if until is None:
            return False
        ts = float(self._log_limiter._clock() if now is None else now)
        if ts < until:
            return True
        self._signal_rejects.pop(key, None)
        return False

    def clear_signal_suppressed(self, signal_key) -> None:
        """信号已变化或明确要求时解除该指纹的冷却。"""
        self._signal_rejects.pop(str(signal_key or ""), None)

    def verify_account(self, account_info) -> tuple:
        """以 MT5 实际返回值核对账户 / 服务器 / 账户模式。"""
        if account_info is None:
            self._account_block = True
            self._account.update({
                "login_masked": "", "server": "", "mode": "",
                "verified": False, "seen": False,
            })
            self._set_block("account", "ACCOUNT_UNVERIFIED", "MT5 账户信息为空（返回 None）")
            self._reason = self._immediate_block[1]
            self._event("account_unverified", "error", {"reason": self._reason})
            self._refresh_connection()
            return False, "ACCOUNT_UNVERIFIED: " + self._reason

        try:
            login = getattr(account_info, "login", None)
            server = getattr(account_info, "server", "")
            mode = _mode_name(getattr(account_info, "trade_mode", None))
        except Exception as exc:
            self._account_block = True
            self._set_block("account", "ACCOUNT_UNVERIFIED", f"账户对象读取异常：{exc}")
            self._reason = self._immediate_block[1]
            self._refresh_connection()
            return False, self._reason

        # 只允许脱敏后的账户信息进入状态文件
        self._account.update({
            "login_masked": _mask_login(login),
            "server": str(server or ""),
            "mode": str(mode or ""),
            "verified": False,
            "seen": True,
        })

        problems = []
        if self.expected_login is not None and login is not None \
                and int(login) != int(self.expected_login):
            problems.append(
                f"账户不一致（MT5={login}，期望={self.expected_login}）"
            )
        if self.expected_server and str(server) != str(self.expected_server):
            problems.append(
                f"服务器不一致（MT5={server}，期望={self.expected_server}）"
            )
        if self.expected_mode and mode \
                and _mode_name(self.expected_mode) != mode:
            problems.append(
                f"账户模式不一致（MT5={mode}，期望={_mode_name(self.expected_mode)}）"
            )

        if problems:
            msg = "账户不匹配：" + "；".join(problems)
            self._account_block = True
            self._set_block("account", "ACCOUNT_MISMATCH", msg)
            self._reason = msg
            self._event("account_mismatch", "error", {"reason": msg})
            self._refresh_connection()
            return False, msg

        self._account_block = False
        self._account["verified"] = True
        self._clear_block("account")
        self.note_data_ok("account_info")
        self._refresh_connection()
        return True, ""

    def can_open(self) -> tuple:
        """开仓闸门：返回 (allow, code, reason)。

        仅负责连接 / 数据 / 对账 / 账户维度的拦截；策略自身的当日锁与交易
        信号仍由策略原有风控链路判定，两者叠加。
        """
        if self._account_block or not self._account.get("verified", False):
            if self._account.get("seen"):
                return False, "ACCOUNT_MISMATCH", self._reason or "账户未通过核验"
            return False, "ACCOUNT_UNVERIFIED", self._reason or "账户尚未核验"

        if self._immediate_block:
            return False, self._immediate_block[0], self._immediate_block[1]

        # 账户级总亏损熔断：优先于策略级风控。策略进程只读后端写入的锁状态，
        # 一旦账户锁生效，所有策略禁止新开仓（不影响平仓/监控/补保护）。
        # 账户身份从后端启动时注入的环境变量读取（状态文件本身刻意不存明文账号）。
        try:
            import account_risk
            _login = os.environ.get("EXNESS_EXPECTED_LOGIN", "") or self.expected_login
            _server = os.environ.get("EXNESS_EXPECTED_SERVER", "") or self.expected_server
            if _login and _server and account_risk.is_locked(_login, _server):
                _lock = account_risk.get_lock(_login, _server) or {}
                return False, "ACCOUNT_CIRCUIT_BREAKER", (
                    f"账户级熔断锁定：{_lock.get('reason', '超过风险限额')}"
                )
        except Exception:
            pass  # 熔断状态读取失败不阻断，由后端闸门兜底

        now = time.time()
        if now - self._heartbeat_at > self.stale_seconds:
            return False, "HEARTBEAT_EXPIRED", (
                f"心跳过期 {int(now - self._heartbeat_at)}s"
            )
        if self._conn in ("offline", "reconnecting"):
            code = "RECOVERING" if self._conn == "reconnecting" else "MT5_OFFLINE"
            return False, code, self._reason or "连接不可用"

        for key in ("bars", "deals", "positions"):
            cnt = int(self._failures.get(key, 0))
            if cnt >= self.fail_limit:
                return False, "DATA_STALE", f"{key} 连续 {cnt} 次读取失败"

        bars_at = float(self._data_at.get("bars", 0) or 0)
        if bars_at and now - bars_at > max(self.stale_seconds * 4.0, 60.0):
            return False, "DATA_STALE", f"行情数据过期 {int(now - bars_at)}s"

        return True, "", ""

    def reconnect(self) -> bool:
        """退避重连 → 账户核对 → 持仓/成交对账 → 行情验证。

        采用「单次调用完成一组有限次尝试」的语义：尝试间隔按契约
        1/2/4/8/16/30 秒退避（上限 30 秒），退避期间仍写心跳与状态，
        避免上游误判进程死亡。全部失败后设置 30 秒冷却，主循环可继续
        调用本方法而不会陷入忙循环。
        """
        if self._reconnecting:
            return False
        if time.time() < self._next_reconnect_at:
            return False

        self._reconnecting = True
        self._reason = "断线重连中：核对账户 / 持仓 / 成交 / 行情"
        self._refresh_connection()
        self._event("reconnect_start", "warn", {"attempts_max": len(self.backoff_seconds)})

        delays = self.backoff_seconds or (30.0,)
        max_attempts = min(len(delays), 5)   # 1+2+4+8 秒，之后交给 30 秒冷却
        ok = False
        attempt = 0
        last_stage = "connect"
        try:
            for i in range(max_attempts):
                if i > 0:
                    self._backoff_sleep(delays[min(i - 1, len(delays) - 1)])
                attempt = i + 1

                # 1) 重建 MT5 连接
                last_stage = "connect"
                try:
                    linked = bool(self._reconnect_fn()) if self._reconnect_fn \
                        else self._default_reconnect()
                except Exception as exc:
                    linked = False
                    self._event("reconnect_error", "error", {"error": str(exc)[:200]})
                if not linked:
                    last_stage = "connect"
                    self._event("reconnect_attempt", "warn",
                                {"attempt": attempt, "stage": last_stage})
                    continue

                # 2) 账户 / 服务器 / 模式以 MT5 实际返回为准
                last_stage = "account"
                try:
                    acc = self._account_fn() if self._account_fn else self._default_account()
                except Exception:
                    acc = None
                acc_ok, acc_why = self.verify_account(acc)
                if not acc_ok:
                    self._event("reconnect_attempt", "warn",
                                {"attempt": attempt, "stage": last_stage,
                                 "detail": str(acc_why)[:200]})
                    continue

                # 3) 拉取并归属持仓（账户 + 品种 + magic）
                last_stage = "positions"
                if not self._reconcile_positions():
                    self._event("reconnect_attempt", "warn",
                                {"attempt": attempt, "stage": last_stage})
                    continue

                # 4) 从最后确认点补读成交并去重；结果不明保持停开仓
                last_stage = "deals"
                if not self._reconcile_deals():
                    self._event("reconnect_attempt", "warn",
                                {"attempt": attempt, "stage": last_stage})
                    continue

                # 5) 验证策略所需行情
                last_stage = "bars"
                if not self._verify_market():
                    self._event("reconnect_attempt", "warn",
                                {"attempt": attempt, "stage": last_stage})
                    continue

                ok = True
                break
        finally:
            self._reconnecting = False

        if ok:
            # 6) 恢复持仓管理之后才清空闸门；当日锁不受影响。
            #    execution 拦截不随重连成功自动清除——必须核实原委托结果。
            self._failures.clear()
            for src in ("bars", "deals", "positions", "connection", "account"):
                self._blocks.pop(src, None)
            self._account_block = False
            self._need_reconcile = False
            # 有待确认委托时按心跳周期轮询对账，避免每轮主循环都跑完整重连
            self._next_reconnect_at = (0.0 if not self._pending_order
                                       else time.time() + max(self.stale_seconds, 5.0))
            self._reason = ""
            self._conn = "connected"
            self._event("reconnect_ok", "info", {
                "attempts": attempt,
                "order_pending": str(self._pending_order or ""),
            })
        else:
            self._set_block("connection", "MT5_OFFLINE", f"重连失败（卡在 {last_stage} 阶段）")
            self._reason = self._immediate_block[1]
            self._next_reconnect_at = time.time() + max(self.backoff_seconds or (30.0,))
            self._conn = "offline"
            self._event("reconnect_fail", "error",
                        {"attempts": attempt, "stage": last_stage})
        self._refresh_connection()
        self.publish(force=True)
        return ok

    @property
    def connection(self) -> str:
        return self._conn

    def should_publish(self) -> bool:
        """主循环据此决定是否调用 publish()，避免每轮写磁盘。"""
        return (time.time() - self._last_publish) >= self.heartbeat_seconds

    def publish(self, *, daily_lock=None, positions_unprotected=0, extra=None,
                force: bool = False) -> None:
        """每 heartbeat_seconds 秒原子写状态文件，并按需刷新当日锁。

        daily_lock 传入 None 时使用策略注册的 daily_lock hook（只读
        runtime/daily_risk_state.json）；本模块绝不写该文件。
        """
        now = time.time()
        if not force and not self.should_publish():
            return
        self._last_publish = now

        if daily_lock is None and self._daily_lock_fn is not None:
            try:
                daily_lock = self._daily_lock_fn()
            except Exception:
                daily_lock = None
        if daily_lock is not None:
            self._daily_lock = _normalize_lock(daily_lock)

        unprotected = positions_unprotected
        if not unprotected and self._unprotected_fn is not None:
            try:
                unprotected = int(self._unprotected_fn() or 0)
            except Exception:
                unprotected = 0

        payload = {
            "strategy_id": self.strategy_id,
            "boot_id": self.boot_id,
            "boot_at": self.boot_at,
            "pid": self.pid,
            "heartbeat_at": _iso(self._heartbeat_at),
            "data_at": _iso(max(self._data_at.values())) if self._data_at else None,
            "connection": self.connection,
            "reason": str(self._reason or ""),
            "read_failures": max([int(v) for v in self._failures.values()] or [0]),
            "daily_lock": dict(self._daily_lock),
            "positions_unprotected": int(unprotected or 0),
            "pending_order": str(self._pending_order or ""),
            "account": {
                "login_masked": str(self._account.get("login_masked", "")),
                "server": str(self._account.get("server", "")),
                "mode": str(self._account.get("mode", "")),
                "verified": bool(self._account.get("verified", False)),
            },
        }
        if isinstance(extra, dict) and extra:
            for k, v in _sanitize(extra).items():
                if k not in payload:
                    payload[k] = v

        self._atomic_write(payload)

    # ── 内部实现 ───────────────────────────────────────────────────────
    def _refresh_connection(self) -> None:
        if self._reconnecting:
            self._conn = "reconnecting"
            return
        if self._account_block:
            self._conn = "offline"
            return
        if self._immediate_block and self._immediate_block[0] in (
                "MT5_OFFLINE", "ACCOUNT_UNVERIFIED", "ACCOUNT_MISMATCH"):
            self._conn = "offline"
            return
        if time.time() - self._heartbeat_at > self.stale_seconds:
            self._conn = "offline"
            if not self._reason:
                self._reason = "心跳过期"
            return
        if self._immediate_block or any(int(v) > 0 for v in self._failures.values()):
            self._conn = "degraded"
            if self._immediate_block:
                self._reason = self._immediate_block[1]
            return
        self._conn = "connected"
        self._reason = ""

    def _atomic_write(self, payload: dict) -> None:
        try:
            self.status_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.status_path.with_name(
                f"{self.status_path.name}.tmp.{self.pid}"
            )
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.replace(str(tmp), str(self.status_path))
        except Exception as exc:
            self._event("publish_error", "error", {"error": str(exc)[:200]})

    @staticmethod
    def _throttle_event_key(event: str, detail: dict) -> Optional[tuple]:
        """返回重复事件的 (限频 code, reason)；非重复事件返回 None。"""
        code = _THROTTLED_EVENT_CODES.get(event)
        if not code:
            return None
        if event == "data_fail":
            return f"{code}:{detail.get('kind', '')}", detail.get("error") or event
        if event == "order_still_pending":
            return code, detail.get("ticket") or event
        if event == "order_rejected_terminal":
            return code, f"{detail.get('retcode', '')}:{detail.get('order', '')}"
        return code, event

    def _event(self, event: str, level: str = "info", detail=None) -> None:
        detail_dict = detail if isinstance(detail, dict) else {}
        record = {
            "strategy_id": self.strategy_id,
            "boot_id": self.boot_id,
            "ts": _iso(),
            "event": str(event),
            "level": str(level),
            "detail": _sanitize(detail_dict),
        }

        throttle = self._throttle_event_key(event, detail_dict)
        suppressed = 0
        if throttle is not None:
            allow, suppressed = self._log_limiter.allow(
                self.strategy_id, throttle[0], throttle[1])
            if not allow:
                return
            if suppressed:
                record["detail"]["suppressed"] = suppressed

        line = json.dumps(record, ensure_ascii=False)
        try:
            path = self.status_path.parent / "events.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception:
            pass
        if self._log_fn is not None:
            suffix = f" suppressed={suppressed}" if suppressed else ""
            try:
                self._log_fn(f"[恢复] {event}: {line}{suffix}")
            except Exception:
                pass

    def _backoff_sleep(self, seconds: float) -> None:
        end = time.time() + max(0.0, float(seconds))
        while True:
            remain = end - time.time()
            if remain <= 0:
                break
            time.sleep(min(1.0, remain))
            self.note_heartbeat()
            self.publish()

    def _default_reconnect(self) -> bool:
        mt5 = _mt5_module()
        if mt5 is None:
            return False
        try:
            if mt5.account_info() is not None:
                return True
            return bool(mt5.initialize())
        except Exception:
            return False

    def _default_account(self):
        mt5 = _mt5_module()
        if mt5 is None:
            return None
        try:
            return mt5.account_info()
        except Exception:
            return None

    def _default_positions(self):
        mt5 = _mt5_module()
        if mt5 is None:
            return None
        try:
            return mt5.positions_get()
        except Exception:
            return None

    def _note_deals_read(self, rows, *, confirmed_flag: bool = False) -> None:
        """成交历史读取成功的统一处理（常规读取与重连对账共用）。

        读取成功只记 deals 数据可用；执行拦截只在核实到原委托时解除。
        """
        self.note_data_ok("deals")
        if not self._pending_order or self._pending_order == "UNKNOWN":
            return
        ids = set()
        for row in (rows or []):
            ids |= self._owning_order_ids(row)
        if str(self._pending_order) in ids:
            self.confirm_pending_order(self._pending_order)
        elif confirmed_flag:
            # 对账方显式声明已核实（例如按订单状态确认 rejected / cancelled）
            self.confirm_pending_order(self._pending_order)
        else:
            self._event("order_still_pending", "warn", {
                "ticket": self._pending_order, "deal_count": len(ids),
            })

    def _default_deals(self):
        """常规成交历史读取：返回成交行（空列表也算读取成功），失败返回 None。"""
        mt5 = _mt5_module()
        if mt5 is None:
            return None
        try:
            now = datetime.now()
            # 与风控同口径：取本交易日（每日 07:00 起）成交，跨零点不丢分腿。
            try:
                import trading_day
                start = trading_day.day_start(now)
            except Exception:
                start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            rows = mt5.history_deals_get(start, now)
            if rows is None:
                return None
            self._note_deals_read(rows)
            return rows
        except Exception:
            return None

    def _reconcile_positions(self) -> bool:
        try:
            rows = self._positions_fn() if self._positions_fn else self._default_positions()
        except Exception as exc:
            rows = None
            self._event("reconcile_positions_error", "error", {"error": str(exc)[:200]})
        if rows is None:
            self.note_data_fail("positions", "持仓读取返回 None")
            return False

        matched = []
        for pos in rows:
            if self._expected_symbol and str(getattr(pos, "symbol", "")) != self._expected_symbol:
                continue
            if self._expected_magic is not None \
                    and int(getattr(pos, "magic", 0)) != self._expected_magic:
                continue
            matched.append(pos)
        self._reconciled_positions = matched
        self.note_data_ok("positions")
        self._event("reconcile_positions_ok", "info", {
            "count": len(matched),
            "symbol": self._expected_symbol or "",
            "magic": self._expected_magic,
        })
        return True

    def _reconcile_deals(self) -> bool:
        """重连对账路径。

        deals hook 可返回：bool（旧语义，仅表示读取成功）、成交行列表，或
        ``{"ok": bool, "confirmed": bool, "deals": [...]}``。空列表与无关成交
        都算读取成功，但都不会解除待确认委托的执行拦截。
        """
        raw = None
        try:
            raw = self._deals_fn() if self._deals_fn else self._default_deals()
        except Exception as exc:
            raw = None
            self._event("reconcile_deals_error", "error", {"error": str(exc)[:200]})
        if raw is None or raw is False:
            self.note_data_fail("deals", "成交对账未完成（结果不明，禁止重发）")
            return False

        rows = None
        confirmed_flag = False
        if isinstance(raw, dict):
            if not bool(raw.get("ok", True)):
                self.note_data_fail("deals", "成交对账未完成（结果不明，禁止重发）")
                return False
            confirmed_flag = bool(raw.get("confirmed", False))
            rows = raw.get("deals") or raw.get("rows") or raw.get("tickets")
        elif isinstance(raw, (list, tuple)):
            rows = raw
        # raw is True：只表示历史读取成功，不代表原委托结果已核实

        self._note_deals_read(rows, confirmed_flag=confirmed_flag)
        self._event("reconcile_deals_ok", "info", {
            "order_pending": str(self._pending_order or ""),
        })
        return True

    def _verify_market(self) -> bool:
        if self._bars_fn is not None:
            try:
                ok = bool(self._bars_fn())
            except Exception:
                ok = False
        else:
            bars_at = float(self._data_at.get("bars", 0) or 0)
            ok = bool(bars_at) and (time.time() - bars_at <= self.stale_seconds)
        if not ok:
            self.note_data_fail("bars", "恢复后行情验证失败")
            return False
        return True
