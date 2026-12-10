"""Binance AI 策略研判模块（赋能模块）。

设计红线：
  1. 只研判不下单 —— 本模块注册的每一个工具都是只读的，下单函数根本没有注册进工具表，
     模型在物理上拿不到下单能力，不是靠提示词"请别下单"来约束。
  2. 工具无文件写入 —— 移除骨架自带的 write_file/read_file；状态查询禁用 PID 持久化。
  3. 不改 Agent 内核 —— 复用 E:/code/python/AI_agent_demo 的 ReActAgent/ToolRegistry/OllamaLLM，
     通过它已预留的 domain_prompt 一等接口注入 Binance 场景规则。
  4. 行情口径与策略一致 —— K 线统一取 U 本位永续合约已收盘 K 线（按交易所 closeTime 过滤），
     不能取现货 K 线，否则研判页的 ADX / 布林带会和两个 BTC 永续策略进程对不上。
  5. 摘要而非原文 —— K 线 200 根原文不塞给模型，只给区间高低/涨跌幅/近20根均值，
     既省上下文又避免模型被数字淹没。

跨项目 import 走 sys.path，路径可用环境变量 AI_AGENT_DEMO_ROOT 覆盖，Agent 升级不用两边同步。
"""
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from math import isfinite
from statistics import fmean
from threading import Lock

from binance.client import Client
from binance.exceptions import BinanceAPIException
from requests.exceptions import RequestException
from btc_perpetual_market import INTERVAL_MS, checked_candles

# 研判行情域名：与下单执行器解耦。下单执行器写死 demo-fapi.binance.com，该域名在部分网络不可达；
# testnet.binancefuture.com 是同一套 Binance USD-M 测试网的官方别名，python-binance 原生支持，
# 只用于只读行情，环境变量可覆盖以便切换节点。
ADVISOR_FUTURES_URL = os.environ.get(
    "BINANCE_ADVISOR_FUTURES_URL", "https://testnet.binancefuture.com/fapi")

# --- 复用 Agent 骨架：路径配置化，默认指向同级的 AI_agent_demo ---
AGENT_ROOT = os.environ.get("AI_AGENT_DEMO_ROOT", r"E:\code\python\AI_agent_demo")
if AGENT_ROOT not in sys.path:
    sys.path.insert(0, AGENT_ROOT)

from src.tools import ToolRegistry, ToolSpec          # noqa: E402
from src.llm import OllamaLLM                          # noqa: E402
from src.memory import Memory                          # noqa: E402
from src.agent import ReActAgent                       # noqa: E402
from src.observability import EventLog                 # noqa: E402

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(ROOT_DIR, "logs", "binance")


# === 改这里 1/3：场景规则。教 Agent 这个环节怎么研判、输出什么、禁止什么 ===
DOMAIN_PROMPT = """你是 Binance 策略研判助手。你的职责是分析行情与策略状态，输出研判结论给人看。

## 硬约束（不可违反）
- 你只能研判，不能下单、不能改仓、不能启停策略。所有可用工具都是只读的，不要尝试下单。
- 不要编造数据。没有工具返回的数字就说"未获取"，不要臆测价格或指标。
- 行情使用 U 本位合约已收盘 K 线，报价使用合约买卖中价。工具返回错误时说明数据未获取，禁止引用失败工具的数据。
- 策略进程仍在运行但日志较久未更新时，只报告日志延迟；仅凭这个指标无法确认进程卡死。

## 研判流程
1. 先用 regime_check 判断行情状态（TREND/RANGE/UNKNOWN）。
2. 再用 tech_indicators 和 range_signal_check 交叉验证信号方向与强度。
3. 按需用 market_quote 取最新价、strategy_status 看策略是否在跑、demo_performance 看模拟盘表现。
4. 信息足够后 action=finish，在 final_answer 里给出结构化研判结论。
只查策略状态的任务直接调用 strategy_status；行情相关段落如实注明未获取。

## 输出契约（final_answer 必须是下面 6 段的中文文本）
【行情状态】TREND/RANGE/UNKNOWN + ADX 数值 + 依据
【方向倾向】偏多/偏空/中性 + 置信度(高/中/低)
【关键依据】列出支撑结论的 2-3 个数据点（带具体数值）
【风险点】当前有哪些反向信号或不确定性
【参数建议】若 regime 明确，给出该用哪套策略的参数方向（不写具体下单动作）
【免责】固定写：本研判仅供参考，不构成交易指令。"""


# === 改这里 2/3：研判任务模板。前端/路由可覆盖 goal，这里给默认触发语 ===
TASK_TEMPLATE = "对 {symbol} 做一次盘前研判：判断当前行情状态、方向倾向、风险点，并给出参数建议。"
ANSWER_SECTIONS = ("行情状态", "方向倾向", "关键依据", "风险点", "参数建议", "免责")
ANALYSIS_LOCK = Lock()


class IncompleteAnalysis(RuntimeError):
    """The agent did not produce a complete, tool-backed report."""


class AdvisorBusy(RuntimeError):
    """A report is already running on the local model."""


class AnalysisEventLog(EventLog):
    """Persist the normal audit log and collect this call's events in memory."""

    def __init__(self, path):
        super().__init__(path)
        self.events = []

    def emit(self, event, run_id, step=None, **fields):
        row = super().emit(event, run_id, step=step, **fields)
        self.events.append(row)
        return row


def _summarize_klines(rows):
    """把 N 根 K 线压成摘要，避免把原始数组塞给模型。"""
    closes = [r["close"] for r in rows]
    highs = [r["high"] for r in rows]
    lows = [r["low"] for r in rows]
    vols = [r["volume"] for r in rows]
    first, last = closes[0], closes[-1]
    return {
        "bars": len(rows),
        "first_close": round(first, 4),
        "last_close": round(last, 4),
        "change_pct": round((last - first) / first * 100, 3) if first else 0,
        "period_high": round(max(highs), 4),
        "period_low": round(min(lows), 4),
        "ma20": round(fmean(closes[-20:]), 4) if len(closes) >= 20 else round(fmean(closes), 4),
        "avg_volume_last20": round(fmean(vols[-20:]), 2) if len(vols) >= 20 else round(fmean(vols), 2),
    }


def build_registry(mode="testnet"):
    """构建研判工具集：全部只读，注册期就能看出有没有混入写工具。"""
    if mode not in ("testnet", "mainnet"):
        raise ValueError("invalid futures mode")
    from btc_perpetual_regime import market_regime, range_signal, rsi, bollinger, ema, adx
    from binance_demo_performance import demo_performance
    from strategy_management.process_manager import StrategyProcessManager
    from strategy_management.registries import build_binance_registry

    mgr = StrategyProcessManager(
        ROOT_DIR, platform="binance",
        definitions=build_binance_registry(ROOT_DIR).process_definitions(),
        persist=False,
    )

    reg = ToolRegistry(os.path.join(ROOT_DIR, "workspace"), default_timeout=25.0)
    # ToolRegistry 构造时默认带 read_file/write_file/calculator/now。
    # 研判场景只保留只读的 calculator/now，移除文件工具——尤其 write_file 有副作用，
    # 留在工具表里等于给模型开了写文件的口子，违反"只研判不下单不改文件"红线。
    for name in ("read_file", "write_file"):
        reg._tools.pop(name, None)

    def _futures_client():
        client = Client(testnet=(mode == "testnet"), ping=False, requests_params={"timeout": 5})
        if mode == "testnet":
            client.FUTURES_TESTNET_URL = ADVISOR_FUTURES_URL
        return client

    def _klines(client, symbol, interval, limit, now_ms):
        if not re.fullmatch(r"[A-Z0-9]{2,20}", symbol):
            raise ValueError("交易对格式无效")
        if not 1 <= limit <= 1000:
            raise ValueError("K 线数量须在 1 至 1000 之间")
        return checked_candles(client, symbol, interval, limit, now_ms)

    def candles(symbol, interval, limit):
        client = _futures_client()
        try:
            now_ms = int(client.futures_time()["serverTime"])
            return _klines(client, symbol, interval, limit, now_ms)
        finally:
            client.close_connection()

    def market_quote(symbol="BTCUSDT"):
        # 合约盘口买卖中价，与策略下单参考价同源；bookTicker 是公开行情接口。
        client = _futures_client()
        try:
            book = client.futures_orderbook_ticker(symbol=symbol)
            bid, ask = float(book["bidPrice"]), float(book["askPrice"])
            if not (isfinite(bid) and isfinite(ask) and 0 < bid <= ask):
                raise ValueError("合约盘口价格无效")
            return {"symbol": symbol, "market": "usdm-perpetual",
                    "price": round((bid + ask) / 2, 8),
                    "bid": bid, "ask": ask, "mode": mode,
                    "updated_at": datetime.now(timezone.utc).isoformat()}
        finally:
            client.close_connection()

    def fetch_klines(symbol="BTCUSDT", interval="15m", limit=100):
        rows = candles(symbol, interval, limit)
        return {"symbol": symbol, "interval": interval, "closed_at_ms": rows[-1]["open_time"] + INTERVAL_MS[interval],
                **_summarize_klines(rows)}

    def regime_check(symbol="BTCUSDT"):
        # market_regime 固定用最近 80 根 M15 收盘 K 线，与两个策略进程口径一致
        rows = candles(symbol, "15m", 80)
        return {"symbol": symbol, "timeframe": "M15", "closed_at_ms": rows[-1]["open_time"] + INTERVAL_MS["15m"],
                **market_regime(rows)}

    def range_signal_check(symbol="BTCUSDT"):
        client = _futures_client()
        try:
            now_ms = int(client.futures_time()["serverTime"])
            regime = market_regime(_klines(client, symbol, "15m", 80, now_ms))
            c5 = _klines(client, symbol, "5m", 30, now_ms) if regime["regime"] == "RANGE" else []
            return {"symbol": symbol, **range_signal(c5, regime)}
        finally:
            client.close_connection()

    def tech_indicators(symbol="BTCUSDT", interval="15m", limit=100):
        if limit < 30:
            raise ValueError("技术指标至少需要 30 根 K 线")
        rows = candles(symbol, interval, limit)
        closes = [r["close"] for r in rows]
        lower, mid, upper = bollinger(closes)
        # ADX 固定用 80 根 M15 已收盘 K 线，与 regime_check 及两个策略进程同口径。
        # 否则模型会把不同窗口的 ADX 并列写进报告，出现自相矛盾的数字。
        regime_rows = rows if interval == "15m" and len(rows) >= 80 else candles(symbol, "15m", 80)
        out = {
            "symbol": symbol, "interval": interval,
            "rsi14": round(rsi(closes), 2),
            "ema20": round(ema(closes, 20)[-1], 4),
            "bollinger_lower": round(lower, 4),
            "bollinger_mid": round(mid, 4),
            "bollinger_upper": round(upper, 4),
            "adx14": round(adx(regime_rows[-80:]), 2),
            "adx_timeframe": "M15", "adx_bars": min(80, len(regime_rows)),
        }
        return out

    def strategy_status():
        # persist=False 是关键：list_status 默认会回写 PID 文件，
        # 研判作为只读模块必须显式关掉这个文件系统副作用。
        raw = mgr.list_status(persist=False)
        # 只给模型关心的字段，去掉本机绝对路径与日志路径
        return {name: {"running": None if v["identity_unknown"] else v["running"],
                       "stale": v["stale"], "seconds_since_log": v["stale_seconds"],
                       "last_log_at": v["last_log_at"], "last_signal_at": v["last_signal_at"]}
                for name, v in raw.items()}

    def demo_perf(days=7):
        if not 1 <= days <= 7:
            raise ValueError("模拟盘收益仅支持近 1 至 7 天")
        try:
            report = demo_performance(ROOT_DIR, days)
        except BinanceAPIException as exc:
            raise RuntimeError(f"模拟盘收益接口返回错误（{exc.code}）") from None
        except (RequestException, ValueError, OSError, RuntimeError):
            raise RuntimeError("模拟盘收益暂不可用") from None
        # report 含 Decimal，需转字符串再给模型
        return json.loads(json.dumps({
            "days": days,
            "strategies": report.get("strategies", []),
            "position": report.get("position"),
            "unattributed_position": report.get("unattributed_position"),
        }, ensure_ascii=False, default=str))

    S = {"type": "string"}
    tools = [
        ToolSpec("market_quote", market_quote, "查询 U 本位永续合约盘口买卖中价（只读）",
                 {"type": "object", "properties": {
                     "symbol": {**S, "description": "交易对，如 BTCUSDT"}}}),
        ToolSpec("fetch_klines", fetch_klines, "获取 U 本位合约已收盘 K 线摘要（区间高低/涨跌幅/均线），不返回原始K线",
                 {"type": "object", "properties": {
                     "symbol": {**S, "description": "交易对"},
                     "interval": {**S, "description": "周期：5m/15m/1h/4h/1d", "enum": ["5m", "15m", "1h", "4h", "1d"]},
                     "limit": {"type": "integer", "description": "K线根数，建议 50-200"}},
                  "required": ["symbol"]}),
        ToolSpec("regime_check", regime_check, "用 U 本位合约已收盘 M15 判断 TREND/RANGE/UNKNOWN，含 ADX 与 EMA 斜率，与策略进程同口径",
                 {"type": "object", "properties": {
                     "symbol": {**S, "description": "交易对"}}, "required": ["symbol"]}),
        ToolSpec("range_signal_check", range_signal_check, "检查布林带+RSI 均值回归信号状态（只读，不下单）",
                 {"type": "object", "properties": {
                     "symbol": {**S, "description": "交易对"}}, "required": ["symbol"]}),
        ToolSpec("tech_indicators", tech_indicators, "基于 U 本位合约已收盘 K 线的 RSI/EMA/布林带/ADX",
                 {"type": "object", "properties": {
                     "symbol": {**S, "description": "交易对"},
                     "interval": {**S, "description": "周期", "enum": ["5m", "15m", "1h", "4h", "1d"]},
                     "limit": {"type": "integer", "description": "K线根数，30 至 1000"}},
                  "required": ["symbol"]}),
        ToolSpec("strategy_status", strategy_status, "只读查看5个Binance策略的运行/卡住状态，不回写PID文件",
                 {"type": "object", "properties": {}}),
        ToolSpec("demo_performance", demo_perf, "查看模拟盘近N天收益摘要",
                 {"type": "object", "properties": {
                     "days": {"type": "integer", "description": "近 1 至 7 天，默认 7"}}}, timeout=25),
    ]
    for spec in tools:
        reg.register(spec)
    # 红线自检：检查最终注册表（而非仅本次注册的），任何工具被误标 side_effect=True
    # 或名字带下单语义就立刻失败，杜绝模型拿到下单/写文件能力。
    writable = [s.name for s in reg._tools.values() if s.side_effect]
    trade_like = [n for n in reg.names()
                  if any(k in n.lower() for k in ("order", "trade", "buy", "sell", "file"))]
    if writable or trade_like:
        raise RuntimeError(f"研判模块出现越权工具: 有副作用={writable} 疑似下单/文件={trade_like}")
    return reg


def build_advisor(mode="testnet", model="qwen3.5:4b", verbose=False, event_log=True):
    """装配研判 Agent：复用现有骨架，注入 Binance 场景规则。"""
    cfg = {"llm": {"base_url": os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
                   "model": model, "think": False, "num_ctx": 8192, "temperature": 0}}
    tools = build_registry(mode)
    log = AnalysisEventLog(os.path.join(LOG_DIR, "ai_advisor_events.jsonl")) if event_log else None
    agent = ReActAgent(
        OllamaLLM(cfg), tools, Memory(keep_recent=12),
        work_dir=ROOT_DIR, verbose=verbose, max_steps=12,
        event_log=log, domain_prompt=DOMAIN_PROMPT,
    )
    return agent, tools, log


def analyze(goal, mode="testnet", model="qwen3.5:4b"):
    """对外主入口：跑一次研判，返回结论 + 工具轨迹 + token 统计。"""
    if not ANALYSIS_LOCK.acquire(blocking=False):
        raise AdvisorBusy("已有研判正在执行，请稍后重试")
    try:
        return _run_analysis(goal, mode, model)
    finally:
        ANALYSIS_LOCK.release()


def _run_analysis(goal, mode, model):
    agent, _, log = build_advisor(mode=mode, model=model)
    started = time.monotonic()
    answer = agent.run(goal)
    events = log.events
    tool_calls = [{"action": e["action"], "args": e.get("args", {}),
                   "ok": e.get("ok"), "latency_ms": e.get("latency_ms")}
                  for e in events if e["event"] == "tool_call"]
    section_pattern = r"^\s*【(" + "|".join(ANSWER_SECTIONS) + r")】[ \t]*(\S.*)"
    sections = re.findall(section_pattern, answer, re.MULTILINE) if isinstance(answer, str) else []
    has_data = any(call["ok"] and call["action"] not in ("now", "calculator") for call in tool_calls)
    if tuple(name for name, _ in sections) != ANSWER_SECTIONS or not has_data:
        raise IncompleteAnalysis("研判未取得足够的数据或未生成完整报告，请重试")
    return {
        "run_id": agent.run_id,
        "answer": answer,
        "tool_calls": tool_calls,
        "total_tokens": agent.total_tokens,
        "elapsed": round(time.monotonic() - started, 2),
        "events": events,
    }


if __name__ == "__main__":
    # 直接运行 = 一次完整的 BTC 研判冒烟测试
    goal = TASK_TEMPLATE.format(symbol="BTCUSDT")
    print("研判任务:", goal, "\n")
    result = analyze(goal)
    print("\n" + "=" * 60)
    print("研判结论：")
    print(result["answer"])
    print("\n工具调用轨迹：")
    for tc in result["tool_calls"]:
        print(f"  - {tc['action']}({tc['args']}) ok={tc['ok']} {tc['latency_ms']}ms")
    print(f"\n耗时 {result['elapsed']}s  token={result['total_tokens']}")
