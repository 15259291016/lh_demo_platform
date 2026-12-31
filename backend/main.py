import asyncio
import json
import logging
from datetime import datetime, timedelta
import os
import sys
import threading
import time
from pathlib import Path
from typing import Literal

from fastapi import Body, FastAPI, HTTPException, Path as PathParam, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from binance_service import BinanceService
from binance_demo_performance import demo_performance
from binance.exceptions import BinanceAPIException
from requests.exceptions import RequestException
from event_contracts import EventContracts
from event_operations import EventOperations
from event_risk import EventRisk, EventRiskConfig
from exness_service import ExnessService
from schemas import TradeRequest, TradeResponse
from schemas_auth import BinanceLoginRequest, ExnessLoginRequest, LoginResponse
from schemas_exness import ExnessErrorResponse, ExnessTradeRequest, ExnessTradeResponse
import mt5_health
from mt5_health import TradeGateError
from stats_service import StrategyStatsService
from strategy_management.process_manager import StrategyProcessManager
from strategy_management.registries import build_binance_registry, build_exness_registry
import strategy_identity
import strategy_registry_api
import strategy_registry_store
from strategy_registry_store import RegistrationError

import daily_risk  # 单日止盈止损共享模块（路径由 exness_service 注入）
import trade_sl_tp  # 单笔止损止盈共享模块
import account_risk  # 账户级总亏损熔断（策略进程与后端共用）
import lot_size  # 手数模式（自动 / 自定义）共享模块
import donchian_config  # 严格唐奇安策略独立配置

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Quant Demo API", version="2.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5176", "http://127.0.0.1:5176"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(TradeGateError)
async def trade_gate_error_handler(request: Request, exc: TradeGateError) -> JSONResponse:
    """冻结契约 §0：结构化错误 detail + code + reason + state。"""
    payload = ExnessErrorResponse(
        detail=exc.detail, code=exc.code, reason=exc.reason, state=exc.state or None,
    ).model_dump(exclude_none=True)
    logger.warning("交易闸门拒绝 %s: %s (%s)", request.url.path, exc.code, exc.detail)
    return JSONResponse(status_code=exc.status, content=payload)


ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# 全局止盈止损调试开关（setting.json → GLOBAL_TP_SL.enabled）：只在后端进程启动时
# 读一次，不做热加载；与策略进程用同一份 StrategyBase 单例口径，保证面板与执行一致。
try:
    import strategy_base as _strategy_base
    _strategy_base.StrategyBase.load(os.path.join(ROOT_DIR, "setting.json"))
    logger.info(_strategy_base.StrategyBase.describe())
except Exception as exc:  # 读取失败不影响启动，StrategyBase 默认按启用处理
    logger.warning("全局止盈止损开关加载失败，按默认启用处理: %s", exc)

import gold_trend_pullback_config_api
bnb = BinanceService()
event_contracts = EventContracts(ROOT_DIR)
event_risk = EventRisk(event_contracts)
event_operations = EventOperations(event_contracts)
# 诊断器的进程管理器从初始化起就禁用 PID 回写；路由内懒加载 event_diagnosis，
# 避免无该模块时整个后端起不来。
event_diagnosis = None


def _reliable_from_env():
    """可选：声明决策记录开始可靠覆盖的时刻（spec §2.6）。未配置返回 None。

    支持 UTC 毫秒或 ISO-8601（如 2026-12-09T06:30:00+00:00），让生产能声明
    「采集正常但从无信号」，从而报告真实覆盖而不是误报 none。
    """
    raw = os.getenv('BINANCE_DIAG_RELIABLE_FROM', '').strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(raw).timestamp() * 1000)
    except ValueError:
        logger.warning('BINANCE_DIAG_RELIABLE_FROM 无法解析: %s', raw)
        return None


def _get_event_diagnosis():
    global event_diagnosis
    if event_diagnosis is None:
        from event_diagnosis import EventDiagnosis
        event_diagnosis = EventDiagnosis(event_contracts, ROOT_DIR, process_manager=binance_strategy_mgr,
                                         reliable_from_ms=_reliable_from_env())
    return event_diagnosis
exn = ExnessService(ROOT_DIR)

AUTH_STATE = {
    "binance": {"logged_in": False, "username": ""},
    "exness": {"logged_in": False, "username": "", "server": ""},
}


def _exness_locked() -> bool:
    # 未登录 Exness 时禁止触碰任何 exness 数据接口。
    # 这些接口内部 _ensure_connected() 会调 mt5.initialize(path=...)，
    # 而该调用在终端未运行时会自动拉起 terminal64.exe —— 必须在此之前挡住。
    return not bool(AUTH_STATE["exness"]["logged_in"])


@app.middleware("http")
async def exness_auth_guard(request: Request, call_next):
    path = request.url.path
    # Exness 数据与策略 API 都只属于 Exness 登录态，Binance 页面不能借用这些入口。
    offline_research = path.startswith("/api/exness/research/gold-trend-pullback/")
    if path.startswith("/api/exness/") and path != "/api/exness/health" and not offline_research and _exness_locked():
        return JSONResponse(status_code=401, content={"detail": "Exness 未登录，拒绝访问（未连接 MT5）"})
    if (path == "/api/binance/strategies" or path.startswith("/api/binance/strategies/")
            or path.startswith("/api/binance/event-contracts")
            or path.startswith("/api/binance/advisor")) and not AUTH_STATE["binance"]["logged_in"]:
        return JSONResponse(status_code=401, content={"detail": "Binance 未登录，拒绝访问策略管理接口"})
    return await call_next(request)


exness_registry = build_exness_registry(ROOT_DIR)
binance_registry = build_binance_registry(ROOT_DIR)
exness_strategy_mgr = StrategyProcessManager(
    ROOT_DIR, platform="exness", definitions=exness_registry.process_definitions()
)
binance_strategy_mgr = StrategyProcessManager(
    ROOT_DIR, platform="binance", definitions=binance_registry.process_definitions()
)
stats_svc = StrategyStatsService(exn, ROOT_DIR)


def _raise(e: Exception, status: int = 502, prefix: str = "请求失败") -> None:
    logger.error("%s: %s", prefix, e)
    raise HTTPException(status_code=status, detail=f"{prefix}: {e}")


# ══════════════════════════════════════════════════════════════════════
# Binance 路由
# ══════════════════════════════════════════════════════════════════════

@app.get('/api/binance/event-contracts/quote')
def event_contract_quote(symbol: str = 'BTCUSDT'):
    """只读行情健康：页面刷新不发起外部行情调用。下单入口另行实时取价。"""
    try:
        return event_contracts.quote_status(symbol)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception:
        logger.exception('模拟行情状态读取失败')
        raise HTTPException(status_code=502, detail='模拟行情状态读取失败，请稍后重试') from None


@app.get('/api/binance/event-contracts/strategy-risk')
def event_risk_status():
    return event_risk.status()


@app.put('/api/binance/event-contracts/strategy-risk')
def event_risk_config(config: EventRiskConfig, resume: bool = False):
    # 新页面不传 resume：只保存配置，暂停状态保持原值；旧页面 resume=true 仍兼容。
    return event_risk.configure(config.model_dump(), resume=resume,
                                channel='confirm_save' if resume else 'web')


@app.post('/api/binance/event-contracts/strategy-risk/resume')
def event_risk_resume():
    try:
        return event_risk.resume(channel='web')
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@app.get('/api/binance/event-contracts/risk-audit')
def event_risk_audit(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    action: Literal['configure', 'resume'] | None = None,
):
    return event_risk.audit(page=page, page_size=page_size, action=action)


class DiagnosisExplainRequest(BaseModel):
    # Spec §3.3：只接收 snapshot_id，额外字段按 422 明细返回，不静默忽略。
    model_config = ConfigDict(extra='forbid')
    snapshot_id: str = Field(min_length=1, max_length=128)


@app.get('/api/binance/event-contracts/diagnosis')
def event_contracts_diagnosis() -> dict:
    """系统诊断：一次读同一版本账本，进程状态查询不写 PID 文件。

    账本读取失败只回固定文案，异常细节留在服务端日志，不向前端暴露内部实现。
    """
    try:
        return _get_event_diagnosis().snapshot()
    except Exception:
        logger.exception('事件合约诊断失败')
        raise HTTPException(status_code=502, detail='事件合约诊断失败，请稍后重试') from None


@app.post('/api/binance/event-contracts/diagnosis/explain')
async def event_contracts_explain(payload: DiagnosisExplainRequest = Body(...)) -> dict:
    """AI 解读：错误契约见 spec §3.3，按异常类型返回 409/429/500/502 指定文案。"""
    try:
        from event_explain import (ExplainBusy, IncompleteExplain, ModelUnavailable,
                                   SnapshotExpired, explain_safe)
    except Exception:
        logger.warning('AI 解读模块加载失败', exc_info=True)
        raise HTTPException(status_code=500, detail='AI 解读模块暂不可用') from None
    snapshot = _get_event_diagnosis().cache.get(payload.snapshot_id)
    if snapshot is None:
        raise HTTPException(status_code=409, detail='诊断快照已过期或不存在，请刷新诊断后重试')
    try:
        return await asyncio.to_thread(explain_safe, snapshot)
    except ExplainBusy as e:
        raise HTTPException(status_code=429, detail=str(e)) from None
    except SnapshotExpired as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except ModelUnavailable as e:
        logger.warning('AI 解读模型不可用 (%s)', e)
        raise HTTPException(status_code=502, detail='模型暂不可用') from None
    except IncompleteExplain as e:
        logger.warning('AI 解读输出校验失败 (%s)', e)
        raise HTTPException(status_code=502, detail='解读结果校验失败') from None
    except Exception:
        logger.warning('AI 解读执行失败', exc_info=True)
        raise HTTPException(status_code=502, detail='模型暂不可用') from None


@app.get('/api/binance/event-contracts/operations')
def event_contracts_operations() -> dict:
    """运营卡：一次读取同一账本，进程/覆盖复用诊断口径但不依赖解读缓存。"""
    diagnosis = None
    try:
        diagnosis = _get_event_diagnosis().snapshot()
    except Exception:
        logger.warning('运营卡进程状态读取失败，按未知处理', exc_info=True)
    try:
        return event_operations.snapshot(diagnosis=diagnosis)
    except Exception:
        logger.exception('事件合约运营数据读取失败')
        raise HTTPException(status_code=502, detail='事件合约运营数据读取失败，请稍后重试') from None


@app.get('/api/binance/event-contracts/decisions')
def event_contracts_decisions(
    symbol: Literal['BTCUSDT', 'ETHUSDT'] | None = None,
    result: Literal['hold', 'opened', 'blocked', 'directional'] | None = None,
    from_ms: int | None = Query(default=None, ge=0),
    to_ms: int | None = Query(default=None, ge=0),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    try:
        return event_operations.decisions(symbol=symbol, result=result, from_ms=from_ms,
                                          to_ms=to_ms, page=page, page_size=page_size)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    except Exception:
        logger.exception('事件合约决策明细读取失败')
        raise HTTPException(status_code=502, detail='事件合约决策明细读取失败，请稍后重试') from None


@app.get('/api/binance/event-contracts/contract/{contract_id}')
def event_contract_detail(contract_id: int = PathParam(ge=1)) -> dict:
    """按订单 ID 定位完整明细，不受分页/筛选影响（诊断跳转用）。未找到返回 404。"""
    row = event_contracts.by_id(contract_id)
    if row is None:
        raise HTTPException(status_code=404, detail='订单不存在')
    return row


@app.get('/api/binance/event-contracts')
def list_event_contracts(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=200, ge=1, le=200),
    source: Literal['all', 'strategy', 'manual'] = 'all',
    symbol: Literal['BTCUSDT', 'ETHUSDT'] | None = None,
    status: Literal['open', 'win', 'loss', 'tie'] | None = None,
    time_field: Literal['opened', 'settled'] | None = None,
    from_ms: int | None = Query(default=None, ge=0),
    to_ms: int | None = Query(default=None, ge=0),
    overdue_only: bool = False,
):
    if from_ms is not None and to_ms is not None and from_ms >= to_ms:
        raise HTTPException(status_code=422, detail='时间范围无效，from_ms 必须小于 to_ms')
    try:
        return event_contracts.list(
            page=page, page_size=page_size, source=source, symbol=symbol, status=status,
            time_field=time_field, from_ms=from_ms, to_ms=to_ms, overdue_only=overdue_only)
    except Exception:
        logger.exception('事件合约订单读取失败')
        raise HTTPException(status_code=502, detail='事件合约订单读取失败，请稍后重试') from None


@app.get('/api/binance/event-contracts/account')
def event_contract_account():
    return event_contracts.account()


@app.post('/api/binance/event-contracts')
def create_event_contract(payload: dict = Body(...)):
    try:
        from decimal import InvalidOperation
        return event_contracts.open(payload.get('symbol'), payload.get('direction'), payload.get('amount'))
    except (ValueError, TypeError, InvalidOperation) as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        _raise(e, 502, '模拟事件合约创建失败')

@app.post("/api/auth/binance/login", response_model=LoginResponse)
def binance_login(req: BinanceLoginRequest) -> LoginResponse:
    # Demo 验证：仅校验非空，可替换为真实用户体系
    if not req.username.strip() or not req.password.strip():
        raise HTTPException(status_code=400, detail="Binance 用户名或密码不能为空")
    AUTH_STATE["binance"] = {"logged_in": True, "username": req.username.strip()}
    return LoginResponse(ok=True, system="binance")


@app.post("/api/auth/exness/login", response_model=LoginResponse)
def exness_login(req: ExnessLoginRequest) -> LoginResponse:
    login = (req.username or "").strip()
    password = (req.password or "").strip()
    server = (req.server or "").strip()

    if not login or not password or not server:
        raise HTTPException(status_code=400, detail="Exness 用户名/密码/服务器不能为空")
    if not login.isdigit():
        raise HTTPException(status_code=400, detail="Exness 用户名必须是纯数字账户号")

    try:
        exn.apply_runtime_login(login=login, password=password, server=server)
        AUTH_STATE["exness"] = {
            "logged_in": True,
            "username": login,
            "server": server,
        }
        mt5_health.invalidate_probe_cache()
        return LoginResponse(ok=True, system="exness")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Exness 登录验证失败")
        raise HTTPException(status_code=401, detail=f"Exness 登录验证失败: {e}")


@app.get("/api/auth/exness/credential-status")
def exness_credential_status() -> dict:
    """只报告 setting.json 是否配置了 Exness 凭证；绝不返回密码内容。"""
    cfg = exn.cfg or {}
    login = str(cfg.get("login") or "").strip()
    password = str(cfg.get("password") or "").strip()
    server = str(cfg.get("server") or "").strip()
    return {
        "ok": True,
        "credentials": {
            "configured": bool(login and password and server),
            "login": login,
            "server": server,
        },
    }


@app.post("/api/auth/exness/auto-login", response_model=LoginResponse)
def exness_auto_login() -> LoginResponse:
    """Exness 免登录：直接用 setting.json 中配置的账号密码连接 MT5。"""
    cfg = exn.cfg or {}
    login = str(cfg.get("login") or "").strip()
    password = str(cfg.get("password") or "").strip()
    server = str(cfg.get("server") or "").strip()
    if not (login and password and server):
        raise HTTPException(status_code=400, detail="setting.json 未配置完整的 EXNESS 账号/密码/服务器")
    if not login.isdigit():
        raise HTTPException(status_code=400, detail="EXNESS login 必须是纯数字账户号")
    try:
        exn.apply_runtime_login(login=login, password=password, server=server)
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Exness 免登录失败")
        raise HTTPException(status_code=401, detail=f"Exness 免登录失败: {e}")
    AUTH_STATE["exness"] = {"logged_in": True, "username": login, "server": server}
    mt5_health.invalidate_probe_cache()
    return LoginResponse(ok=True, system="exness")


@app.get("/api/auth/status")
def auth_status() -> dict:
    return {"ok": True, "auth": AUTH_STATE}


@app.post("/api/auth/logout")
def auth_logout() -> dict:
    AUTH_STATE["binance"] = {"logged_in": False, "username": ""}
    AUTH_STATE["exness"] = {"logged_in": False, "username": "", "server": ""}
    mt5_health.invalidate_probe_cache()
    return {"ok": True}


# ══════════════════════════════════════════════════════════════════════
# Binance AI 策略研判（只读，不下单）
# 路由内懒加载 ai_advisor：它依赖 binance 包与本地 Ollama，
# 放在函数里 import，避免无这些依赖时整个后端起不来。
# ══════════════════════════════════════════════════════════════════════

class BinanceAdvisorRequest(BaseModel):
    goal: str = Field(default="", max_length=2000)
    symbol: str = Field(default="BTCUSDT", pattern=r"^[A-Z0-9]{2,20}$")
    mode: Literal["testnet", "mainnet"] = "testnet"
    model: str = Field(default="qwen3.5:4b", min_length=1, max_length=128)

    @field_validator("symbol", mode="before")
    @classmethod
    def normalize_symbol(cls, value):
        return value.strip().upper() if isinstance(value, str) else value


@app.get("/api/binance/advisor/tools")
def binance_advisor_tools() -> dict:
    """列出研判可用的只读工具，供前端展示"它能做什么"。"""
    if not AUTH_STATE["binance"]["logged_in"]:
        raise HTTPException(status_code=401, detail="Binance 未登录")
    try:
        from ai_advisor import build_registry
        reg = build_registry()
        return {"tools": [{"name": n, "readonly": not reg._tools[n].side_effect,
                           "description": reg._tools[n].description}
                          for n in reg.names()]}
    except Exception as e:
        logger.warning("研判工具集加载失败 (%s)", type(e).__name__)
        raise HTTPException(status_code=500, detail="研判工具集加载失败，请检查 Agent 环境") from None


@app.post("/api/binance/advisor/analyze")
async def binance_advisor_analyze(payload: BinanceAdvisorRequest = Body(default=BinanceAdvisorRequest())) -> dict:
    """跑一次研判。研判耗时 30s+，丢线程池避免阻塞 FastAPI 事件循环。"""
    if not AUTH_STATE["binance"]["logged_in"]:
        raise HTTPException(status_code=401, detail="Binance 未登录")
    try:
        from ai_advisor import AdvisorBusy, IncompleteAnalysis, TASK_TEMPLATE, analyze
    except Exception as e:
        logger.warning("研判模块加载失败 (%s)", type(e).__name__)
        raise HTTPException(status_code=500, detail="研判模块加载失败，请检查 Agent 环境") from None
    goal = payload.goal.strip() or TASK_TEMPLATE.format(symbol=payload.symbol)
    task = f"默认行情交易对为 {payload.symbol}。任务明确指定交易对时以任务为准。\n任务：{goal}"
    try:
        return await asyncio.to_thread(analyze, task, payload.mode, payload.model)
    except AdvisorBusy as e:
        raise HTTPException(status_code=429, detail=str(e)) from None
    except IncompleteAnalysis as e:
        raise HTTPException(status_code=502, detail=str(e)) from None
    except Exception as e:
        logger.warning("研判执行失败 (%s)", type(e).__name__)
        raise HTTPException(status_code=502, detail="研判执行失败，请检查 Ollama 和行情连接") from None


@app.get("/api/health")
def health(mode: str = Query(default="testnet")) -> dict:
    """契约 §1.1：只读 AUTH_STATE + 只读探测（不登录、不 initialize）。"""
    probe = mt5_health.probe_mt5(exn, AUTH_STATE)
    return mt5_health.build_api_health(probe, bnb.normalize_mode(mode))


@app.get("/api/binance/key-status")
def binance_key_status() -> dict:
    """只报告各模式是否配置了密钥（布尔值），绝不返回密钥内容。"""
    settings = bnb.settings or {}
    result = {}
    for mode in ("testnet", "mainnet"):
        section = settings.get(mode.upper(), {}) or {}
        # 同时接受 setting.json 与环境变量两条来源，和 _load_keys_by_mode 保持一致
        env_key = os.getenv("BINANCE_TESTNET_API_KEY" if mode == "testnet" else "BINANCE_MAINNET_API_KEY", "")
        env_secret = os.getenv(
            "BINANCE_TESTNET_SECRET_KEY" if mode == "testnet" else "BINANCE_MAINNET_SECRET_KEY", ""
        )
        result[mode] = bool(
            (section.get("API_Key") or env_key) and (section.get("Secret_Key") or env_secret)
        )
    result["default"] = bnb.normalize_mode(None)
    result["any"] = result["testnet"] or result["mainnet"]
    return {"ok": True, "keys": result}


@app.get("/api/account")
def account_info(mode: str = Query(default="testnet")) -> dict:
    try:
        return bnb.get_account_info(mode=mode)
    except Exception as e:
        _raise(e, 502, "账户接口请求失败")


@app.get("/api/profit")
def profit(symbol: str = Query(default="BTCUSDT"), mode: str = Query(default="testnet")) -> dict:
    try:
        return bnb.get_profit_summary(symbol=symbol, mode=mode)
    except Exception as e:
        _raise(e, 502, "盈亏接口请求失败")


@app.get("/api/price")
def price(symbol: str = Query(default="BTCUSDT"), mode: str = Query(default="testnet")) -> dict:
    try:
        return bnb.get_symbol_price(symbol=symbol, mode=mode)
    except Exception as e:
        _raise(e, 502, "行情接口请求失败")


@app.post("/api/trade", response_model=TradeResponse)
def trade(
    req: TradeRequest,
    paper: bool = Query(default=True),
    mode: str = Query(default="testnet"),
) -> TradeResponse:
    try:
        result = bnb.create_market_order(
            symbol=req.symbol, side=req.side, quantity=req.quantity, paper=paper, mode=mode
        )
        return TradeResponse(**result)
    except Exception as e:
        _raise(e, 502, "下单失败")


@app.get("/api/klines")
def klines(
    symbol: str = Query(default="BTCUSDT"),
    interval: str = Query(default="1h"),
    limit: int = Query(default=200, ge=10, le=1000),
    mode: str = Query(default="testnet"),
) -> list[dict]:
    try:
        return bnb.get_klines(symbol=symbol, interval=interval, limit=limit, mode=mode)
    except Exception as e:
        _raise(e, 502, "K线接口请求失败")


@app.get("/api/trades")
def trades(
    symbol: str = Query(default="BTCUSDT"),
    limit: int = Query(default=20, ge=1, le=100),
    mode: str = Query(default="testnet"),
) -> list[dict]:
    try:
        return bnb.get_recent_trades(symbol=symbol, limit=limit, mode=mode)
    except Exception as e:
        _raise(e, 502, "成交记录请求失败")


@app.websocket("/ws/account")
async def account_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    active_mode = bnb.normalize_mode(websocket.query_params.get("mode", "testnet"))
    logger.info("WS /ws/account 已连接，mode=%s", active_mode)
    try:
        while True:
            try:
                account = await asyncio.to_thread(bnb.get_account_info, active_mode)
                await websocket.send_json({"type": "account", "data": account})
            except WebSocketDisconnect:
                logger.info("WS /ws/account 客户端主动断开")
                break
            except RuntimeError as e:
                logger.info("WS /ws/account 已关闭，停止推送: %s", e)
                break
            except Exception as e:
                logger.warning("WS 账户推送失败: %s", e)
                try:
                    await websocket.send_json({"type": "error", "message": f"账户推送失败: {e}"})
                except Exception:
                    break
            await asyncio.sleep(5)
    except WebSocketDisconnect:
        logger.info("WS /ws/account 已断开")


# ══════════════════════════════════════════════════════════════════════
# Exness / MT5 路由
# ══════════════════════════════════════════════════════════════════════

@app.get("/api/exness/health")
def exness_health() -> dict:
    """契约 §1.2：mt5_available 仅在 mt5 == connected 时为 true。"""
    probe = mt5_health.probe_mt5(exn, AUTH_STATE)
    return mt5_health.build_exness_health(probe)


@app.get("/api/exness/account")
def exness_account() -> dict:
    try:
        return exn.get_account_info()
    except Exception as e:
        _raise(e, 502, "Exness 账户接口请求失败")


@app.get("/api/exness/klines")
def exness_klines(
    symbol: str = Query(default="EURUSDm"),
    timeframe: str = Query(default="M5"),
    bars: int = Query(default=200, ge=10, le=1000),
) -> list[dict]:
    try:
        return exn.get_klines(symbol=symbol, timeframe=timeframe, bars=bars)
    except Exception as e:
        _raise(e, 502, "Exness K线接口请求失败")


@app.get("/api/exness/signal")
def exness_signal(
    symbol: str = Query(default="EURUSDm"),
    timeframe: str = Query(default="M5"),
) -> dict:
    try:
        return exn.get_signal(symbol=symbol, timeframe=timeframe)
    except Exception as e:
        _raise(e, 502, "Exness 信号接口请求失败")


@app.get("/api/exness/positions")
def exness_positions(symbol: str | None = Query(default=None)) -> list[dict]:
    try:
        return exn.get_positions(symbol=symbol)
    except Exception as e:
        _raise(e, 502, "Exness 持仓接口请求失败")


def _assert_close_account() -> None:
    """平仓前只核对账户，不套开仓闸门（Spec §接口约束第 41 行 / 契约 §1.4）。"""
    probe = mt5_health.probe_mt5(exn, AUTH_STATE)
    if probe["state"] == "account_mismatch":
        raise TradeGateError(
            "ACCOUNT_MISMATCH", "MT5 账户与期望不符，拒绝平仓", 409,
            probe["reason"], probe["state"],
        )


@app.post("/api/exness/trade", response_model=ExnessTradeResponse)
def exness_trade(req: ExnessTradeRequest) -> ExnessTradeResponse:
    # 契约 §1.4：MT5 状态 → 账户 → 数据新鲜度 → 当日锁；拒绝时不触发任何平仓。
    mt5_health.check_trade_gate(exn, AUTH_STATE, ROOT_DIR, symbol=req.symbol)
    try:
        result = exn.place_order(
            symbol=req.symbol, side=req.side, lot=req.lot, dry_run=req.dry_run
        )
        return ExnessTradeResponse(**result)
    except TradeGateError:
        raise
    except Exception as e:
        _raise(e, 502, "Exness 下单失败")


@app.post("/api/exness/positions/{ticket}/close")
def exness_close_position(ticket: int) -> dict:
    # 平仓/风控能力不进入开仓闸门；只核对账户（Spec 第 41 行）。
    _assert_close_account()
    try:
        return exn.close_position(ticket)
    except Exception as e:
        _raise(e, 502, "Exness 平仓失败")


@app.post("/api/exness/positions/close-all")
def exness_close_all(symbol: str = Query(default="XAUUSDm")) -> dict:
    _assert_close_account()
    try:
        return exn.close_all_by_symbol(symbol)
    except Exception as e:
        _raise(e, 502, "Exness 全平失败")


@app.get("/api/exness/grid/status")
def exness_grid_status() -> dict:
    try:
        return exn.get_grid_status()
    except Exception as e:
        _raise(e, 502, "网格状态接口请求失败")


EXNESS_TICK_LOCK = asyncio.Lock()


@app.websocket("/ws/exness/tick")
async def exness_tick_ws(
    websocket: WebSocket,
    symbol: str = Query(default="XAUUSDm"),
    timeframe: str = Query(default="M5"),
) -> None:
    await websocket.accept()
    # 未登录时直接关闭，避免循环里调用 exn 方法触发 mt5.initialize 拉起终端
    if _exness_locked():
        await websocket.close(code=4401, reason="Exness 未登录")
        return
    logger.info("WS /ws/exness/tick 已连接 symbol=%s tf=%s", symbol, timeframe)

    last_bar_time: int | None = None
    loop_count = 0
    # MT5 持续失败时的日志限频与退避：原实现每 0.2s 重试并写一条 warning，
    # 长时间不可用会把 stderr 刷到数十 GB（2026-12-26 曾达 37 GB 并写满磁盘）。
    last_warn_at = 0.0
    consecutive_errors = 0

    try:
        while True:
            has_position = False
            try:
                loop_count += 1
                last_bar = None
                account_brief = None
                positions = None

                # MT5 调用串行化，避免与策略进程/API并发冲突
                async with EXNESS_TICK_LOCK:
                    tick = await asyncio.to_thread(exn.get_tick, symbol)

                    # 账户/持仓每 100ms 拉取
                    positions = await asyncio.to_thread(exn.get_positions)
                    has_position = len(positions) > 0
                    account_brief = await asyncio.to_thread(exn.get_account_brief)

                    # K线每 100ms 拉取
                    bars = await asyncio.to_thread(exn.get_klines, symbol, timeframe, 2)
                    last_bar = bars[-1] if bars else None
                    if last_bar is not None:
                        bt = int(last_bar.get("time", 0))
                        last_bar_time = bt

                # tick 每轮都推送，保证前端价格持续刷新
                await websocket.send_json({
                    "type": "tick",
                    "symbol": symbol,
                    "timeframe": timeframe,
                    "tick": tick,
                    "last_bar": last_bar,
                    "positions": positions,
                    "has_position": has_position,
                    "account_brief": account_brief,
                })
                # 推送成功即清零退避计数，恢复正常 0.1s 高频推送
                consecutive_errors = 0

            except WebSocketDisconnect:
                logger.info("WS /ws/exness/tick 客户端主动断开")
                break
            except RuntimeError as e:
                # MT5 短暂调用失败时不断线，避免前端价格停更
                consecutive_errors += 1
                now = time.monotonic()
                if now - last_warn_at >= 30.0 or consecutive_errors == 1:
                    logger.warning(
                        "WS /ws/exness/tick 运行时错误，继续重试（连续 %d 次，30s 内限频）: %s",
                        consecutive_errors, e)
                    last_warn_at = now
                # 退避逐步拉长：0.5s → 1s → 2s，上限 5s，避免空转刷日志
                await asyncio.sleep(min(0.5 * (2 ** min(consecutive_errors - 1, 3)), 5.0))
                continue
            except Exception as e:
                logger.warning("WS Exness tick 推送失败: %s", e)
                try:
                    await websocket.send_json({"type": "error", "message": f"Exness tick 推送失败: {e}"})
                except Exception:
                    break

            # 固定高频推送，保证无持仓时也持续实时刷新
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        logger.info("WS /ws/exness/tick 已断开")


@app.websocket("/ws/exness/grid")
async def exness_grid_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    if _exness_locked():
        await websocket.close(code=4401, reason="Exness 未登录")
        return
    logger.info("WS /ws/exness/grid 已连接")

    last_sig: tuple | None = None
    idle_push_every = 12  # 长时间无变化时兜底推送（约 1.2s）
    idle_count = 0

    try:
        while True:
            try:
                status = await asyncio.to_thread(exn.get_grid_status)

                # 仅在关键字段变化时推送，降低前端抖动并提升“实时感”
                sig = (
                    round(float(status.get("current_price", 0.0)), 2),
                    round(float(status.get("floating_pnl", 0.0)), 2),
                    int(status.get("position_count", 0)),
                    int(status.get("order_count", 0)),
                    round(float(status.get("total_pnl", 0.0)), 2),
                )

                changed = (sig != last_sig)
                if changed or idle_count >= idle_push_every:
                    await websocket.send_json({"type": "grid_status", "data": status})
                    last_sig = sig
                    idle_count = 0
                else:
                    idle_count += 1

            except WebSocketDisconnect:
                logger.info("WS /ws/exness/grid 客户端主动断开")
                break
            except RuntimeError as e:
                logger.info("WS /ws/exness/grid 已关闭，停止推送: %s", e)
                break
            except Exception as e:
                logger.warning("WS Exness 状态推送失败: %s", e)
                try:
                    await websocket.send_json({"type": "error", "message": f"Exness 状态推送失败: {e}"})
                except Exception:
                    break

            # 约 100ms 一轮，高频实时刷新
            await asyncio.sleep(0.1)
    except WebSocketDisconnect:
        logger.info("WS /ws/exness/grid 已断开")


@app.get("/api/exness/strategies")
def exness_strategy_catalog() -> dict:
    return {"ok": True, "strategies": exness_registry.catalog()}


@app.post("/api/exness/strategies/{name}/validate")
def exness_strategy_validate(name: str, payload: dict = Body(...)) -> dict:
    try:
        return {"ok": True, "config": exness_registry.validate_config(name, payload)}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        _raise(e, 422, "Exness 策略配置校验失败")


@app.get("/api/exness/strategies/status")
def exness_strategies_status() -> dict:
    try:
        strategies = exness_strategy_mgr.list_status()
        # 契约 §1.3：在进程状态之上合并 E2 状态文件；PID 不匹配时强制 unknown。
        # 新字段同时平铺在 strategies[id]（契约示例形态），并保留 recovery 对象（Spec 形态）。
        for name, row in strategies.items():
            runtime = mt5_health.read_strategy_runtime(ROOT_DIR, name, row.get("pid"))
            row.update(runtime)
            row["recovery"] = runtime
        return {"ok": True, "strategies": strategies}
    except Exception as e:
        _raise(e, 502, "策略状态查询失败")


_STRATEGY_START_LOCK = threading.Lock()
_MANUAL_STOP_PATH = os.path.join(ROOT_DIR, "runtime", "manual_stop_flags.json")
_MANUAL_STOP_LOCK = threading.Lock()


def _read_manual_stops() -> dict:
    try:
        data = json.loads(Path(_MANUAL_STOP_PATH).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _set_manual_stop(name: str, stopped: bool) -> None:
    with _MANUAL_STOP_LOCK:
        data = _read_manual_stops()
        if stopped:
            data[name] = datetime.now().astimezone().isoformat(timespec="seconds")
        else:
            data.pop(name, None)
        Path(_MANUAL_STOP_PATH).parent.mkdir(parents=True, exist_ok=True)
        tmp = _MANUAL_STOP_PATH + ".tmp"
        Path(tmp).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, _MANUAL_STOP_PATH)


def _positions_for_strategy(name: str) -> list[dict]:
    """按策略 magic 取当前持仓；取不到 magic 时返回空（保守显示需人工核对）。"""
    try:
        mmap = stats_svc.magic_map()  # {magic: name}
        magic = next((m for m, n in mmap.items() if n == name), None)
        positions = exn.get_positions()
    except Exception:
        return []
    if magic is None:
        return []
    return [p for p in positions if int(p.get("magic", 0)) == int(magic)]


@app.post("/api/exness/strategies/{name}/start")
def exness_strategy_start(name: str, force: bool = Query(
        False, description="手动停止后需显式 force=true 才允许重新启动")) -> dict:
    # 手动停止闸门：停止后不会被任何自动拉起/轮询绕过，必须显式 force=true。
    stopped_at = _read_manual_stops().get(name)
    if stopped_at and not force:
        raise TradeGateError(
            "MANUALLY_STOPPED",
            f"策略 {name} 于 {stopped_at} 被手动停止；确认要恢复请带 force=true 重新启动。",
            423, "手动停止保护", "",
        )
    # 用户故事：平台注册的策略必须填齐交易参数才能运行，防止裸跑。
    # 内置策略由项目内置配置保证，不经过注册表，直接放行。
    try:
        complete, reason = strategy_registry_store.params_complete(ROOT_DIR, name)
        if not complete:
            raise TradeGateError(
                "PARAM_INCOMPLETE",
                f"策略 {name} 不能直接启动：{reason}。请到「策略注册与版本管理」编辑该策略并填齐参数。",
                422, reason, "",
            )
    except TradeGateError:
        raise
    except Exception as e:
        logger.warning("启动前核对注册参数失败，保守放行: %s", e)

    # magic 唯一性闸门：重复 magic 会导致成交归属混淆，注册/启动阶段拒绝。
    try:
        dups = strategy_identity.duplicate_magics(ROOT_DIR)
        if dups:
            detail = "；".join(f"magic {m} 被 {', '.join(names)} 共用"
                              for m, names in sorted(dups.items()))
            raise TradeGateError(
                "DUPLICATE_MAGIC",
                f"检测到重复 magic，拒绝启动策略：{detail}。请先修正各策略的 magic 配置。",
                409, detail, "",
            )
    except TradeGateError:
        raise

    # 契约 §1.4：启动前核对账户、服务器、账户模式（以 MT5 实际返回为准）。
    probe = mt5_health.check_start_gate(exn, AUTH_STATE)
    context = mt5_health.strategy_context_env(probe, exn)
    try:
        # process_manager.start() 内部复制 os.environ；在此临时注入已核验的启动上下文。
        with _STRATEGY_START_LOCK:
            previous = {k: os.environ.get(k) for k in context}
            try:
                os.environ.update(context)
                result = exness_strategy_mgr.start(name)
            finally:
                for key, value in previous.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
        # 显式启动（含 force）成功后清除手动停止标记，避免标记残留影响后续启停。
        _set_manual_stop(name, False)
        return {"ok": True, **result}
    except Exception as e:
        _raise(e, 502, "策略启动失败")


@app.post("/api/exness/strategies/{name}/stop")
def exness_strategy_stop(name: str) -> dict:
    # 先记录手动停止意图，再停进程：即使停止过程异常也不会被自动拉起。
    _set_manual_stop(name, True)
    try:
        result = exness_strategy_mgr.stop(name)
    except Exception as e:
        _raise(e, 502, "策略停止失败")

    # 停止后按 magic 查持仓：进程状态与持仓状态分开返回，不自动平仓。
    positions = _positions_for_strategy(name)
    unprotected = sum(1 for p in positions
                      if not (float(p.get("sl") or 0) > 0 or float(p.get("tp") or 0) > 0))
    payload = {
        "ok": True,
        **result,
        "running": False,
        "open_positions": len(positions),
        "unprotected_positions": unprotected,
        "requires_action": bool(positions),
        "positions": [{
            "ticket": p.get("ticket"), "symbol": p.get("symbol"),
            "type": p.get("type"), "volume": p.get("volume"),
            "sl": p.get("sl"), "tp": p.get("tp"),
        } for p in positions],
        "message": ("策略已停止，仍有持仓，请手动处理" if positions
                    else "策略已停止，无遗留持仓"),
    }
    return payload


@app.post("/api/exness/strategies/{name}/manual-stop/resume")
def exness_strategy_resume(name: str) -> dict:
    """清除手动停止标记（仅清除保护，不启动进程；启动仍需走 start 接口）。"""
    _set_manual_stop(name, False)
    return {"ok": True, "name": name, "cleared": True}


@app.get("/api/exness/strategies/{name}/logs")
def exness_strategy_logs(name: str, lines: int = Query(default=80, ge=10, le=500)) -> dict:
    try:
        status = exness_strategy_mgr.list_status()
        if name not in status:
            raise ValueError(f"未知策略: {name}")
        log_path = status[name]["log"]
        p = Path(log_path)
        if not p.exists():
            return {"ok": True, "name": name, "running": status[name]["running"], "lines": []}

        text = p.read_text(encoding="utf-8", errors="ignore")
        arr = text.splitlines()
        tail = arr[-lines:]
        return {"ok": True, "name": name, "running": status[name]["running"], "lines": tail}
    except Exception as e:
        _raise(e, 502, "策略日志读取失败")


# ══════════════════════════════════════════════════════════════════════
# 平台策略注册与版本管理（用户在 Web 页填脚本路径注册）
# ══════════════════════════════════════════════════════════════════════

def _sync_registered() -> None:
    strategy_registry_api.sync_managers(
        ROOT_DIR, {"exness": exness_strategy_mgr, "binance": binance_strategy_mgr}
    )
    # 让 magic 归属识别动态感知注册策略（统计/持仓标签共用）
    for magic, sid in strategy_registry_store.published_magic_map(ROOT_DIR).items():
        exness_registry.catalog()  # 确保 registry 已初始化
        strategy_identity._cache[magic] = sid
    strategy_identity._cache_mtime = -1.0  # 下次读取时重建，包含新 magic


@app.get("/api/strategy-registry")
def strategy_registry_list() -> dict:
    try:
        return strategy_registry_api.list_registered(ROOT_DIR)
    except Exception as e:
        _raise(e, 502, "读取策略注册列表失败")


@app.get("/api/exness/research/gold-trend-pullback/config")
def gold_trend_pullback_config_get() -> dict:
    return {"ok": True, "config": gold_trend_pullback_config_api.get_config()}


@app.put("/api/exness/research/gold-trend-pullback/config")
def gold_trend_pullback_config_put(payload: dict = Body(...)) -> dict:
    try:
        return {"ok": True, "config": gold_trend_pullback_config_api.save_config(payload)}
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.post("/api/strategy-registry/validate")
def strategy_registry_validate(payload: dict = Body(...)) -> dict:
    try:
        return strategy_registry_api.preview_registration(ROOT_DIR, payload)
    except RegistrationError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        _raise(e, 422, "策略注册校验失败")


@app.post("/api/strategy-registry")
def strategy_registry_register(payload: dict = Body(...)) -> dict:
    if not str(payload.get("id", "")).strip():
        raise HTTPException(status_code=422, detail="策略 ID 不能为空")
    try:
        result = strategy_registry_api.register(ROOT_DIR, payload)
        _sync_registered()
        return result
    except RegistrationError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        _raise(e, 502, "注册策略失败")


@app.put("/api/strategy-registry/{name}")
def strategy_registry_update(name: str, payload: dict = Body(...)) -> dict:
    try:
        result = strategy_registry_api.modify(ROOT_DIR, name, payload)
        _sync_registered()
        return result
    except RegistrationError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.delete("/api/strategy-registry/{name}")
def strategy_registry_delete(name: str) -> dict:
    status = exness_strategy_mgr.list_status().get(name, {})
    if status.get("running"):
        raise HTTPException(status_code=409, detail="请先停止策略，再注销")
    try:
        result = strategy_registry_api.unregister(ROOT_DIR, name)
        _sync_registered()
        return result
    except RegistrationError as e:
        raise HTTPException(status_code=404, detail=str(e))


@app.get("/api/strategy-registry/{name}/versions")
def strategy_versions_list(name: str) -> dict:
    try:
        return strategy_registry_api.versions_list(ROOT_DIR, name)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/strategy-registry/{name}/versions")
def strategy_versions_save(name: str, payload: dict = Body(...)) -> dict:
    note = str(payload.get("note", "")).strip()
    if not note:
        raise HTTPException(status_code=422, detail="请填写版本说明")
    try:
        return strategy_registry_api.versions_save(ROOT_DIR, name, note)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.get("/api/strategy-registry/{name}/versions/diff")
def strategy_versions_diff(name: str, a: str = Query(...), b: str = Query(...)) -> dict:
    try:
        return strategy_registry_api.versions_diff(ROOT_DIR, name, a, b)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/strategy-registry/{name}/versions/rollback")
def strategy_versions_rollback(name: str, payload: dict = Body(...)) -> dict:
    version = str(payload.get("version", "")).strip()
    if not version:
        raise HTTPException(status_code=422, detail="请填写目标版本")
    try:
        return strategy_registry_api.versions_rollback(
            ROOT_DIR, name, version, dry_run=bool(payload.get("dry_run"))
        )
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.get("/api/binance/strategies")
def binance_strategy_catalog() -> dict:
    return {"ok": True, "strategies": binance_registry.catalog()}


@app.post("/api/binance/strategies/{name}/validate")
def binance_strategy_validate(name: str, payload: dict = Body(...)) -> dict:
    try:
        return {"ok": True, "config": binance_registry.validate_config(name, payload)}
    except KeyError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    except Exception as e:
        _raise(e, 422, "Binance 策略配置校验失败")


@app.get("/api/binance/strategies/status")
def binance_strategies_status() -> dict:
    """Binance 策略注册表，与 Exness/MT5 进程状态完全隔离。"""
    return {"ok": True, "strategies": binance_strategy_mgr.list_status()}


@app.get("/api/binance/strategies/demo-performance")
def binance_demo_strategy_performance(days: int = Query(default=7, ge=1, le=7),
                                      include_account: bool = False) -> dict:
    try:
        return demo_performance(ROOT_DIR, days, include_account=include_account)
    except BinanceAPIException as exc:
        logger.warning("Binance Demo performance request failed (code=%s)", exc.code)
        raise HTTPException(status_code=502, detail=f"Binance 模拟盘返回错误（{exc.code}）") from None
    except (RequestException, RuntimeError, OSError, ValueError) as exc:
        logger.warning("Binance Demo performance unavailable (%s)", type(exc).__name__)
        raise HTTPException(status_code=502, detail="无法加载模拟盘成交，请检查模拟盘配置或稍后刷新") from None


@app.post("/api/binance/strategies/{name}/start")
def binance_strategy_start(name: str) -> dict:
    try:
        return {"ok": True, **binance_strategy_mgr.start(name)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        _raise(e, 502, "Binance 策略启动失败")


@app.post("/api/binance/strategies/{name}/stop")
def binance_strategy_stop(name: str) -> dict:
    try:
        return {"ok": True, **binance_strategy_mgr.stop(name)}
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        _raise(e, 502, "Binance 策略停止失败")


@app.get("/api/binance/strategies/{name}/logs")
def binance_strategy_logs(name: str, lines: int = Query(default=80, ge=10, le=500)) -> dict:
    try:
        status = binance_strategy_mgr.list_status()
        if name not in status:
            raise HTTPException(status_code=404, detail=f"未知 Binance 策略: {name}")
        log_path = Path(status[name]["log"])
        tail = log_path.read_text(encoding="utf-8", errors="ignore").splitlines()[-lines:]
        return {"ok": True, "name": name, "running": status[name]["running"], "lines": tail}
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 502, "Binance 策略日志读取失败")


@app.get("/api/exness/donchian/config")
def donchian_get() -> dict:
    """读取严格唐奇安策略的独立配置（默认模拟，不发送真实订单）。"""
    try:
        cfg = donchian_config.load_config()
        status = exness_strategy_mgr.list_status().get("gold_donchian", {})
        return {"ok": True, "config": cfg, "running": bool(status.get("running"))}
    except Exception as e:
        _raise(e, 502, "读取唐奇安策略配置失败")


@app.post("/api/exness/donchian/config")
def donchian_save(payload: dict = Body(...)) -> dict:
    """保存配置；运行中热生效，真实下单需显式二次确认。"""
    current = donchian_config.load_config(force=True)
    if "dry_run" in payload:
        requested = bool(payload["dry_run"])
        if not requested and bool(current["dry_run"]) and not (
            payload.get("allow_live") is True
            and str(payload.get("live_confirmation") or "").strip().upper() == "LIVE"
        ):
            raise HTTPException(status_code=422, detail="启用真实下单需要明确二次确认")
    try:
        cfg = donchian_config.save_config(payload)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    running = bool(exness_strategy_mgr.list_status().get("gold_donchian", {}).get("running"))
    return {"ok": True, "config": cfg, "running": running}


@app.get("/api/exness/score-gate/config")
def score_gate_get() -> dict:
    """读取评分门槛实验策略的独立配置（默认模拟，不发送真实订单）。"""
    try:
        path = exness_strategy_mgr.root_dir / "runtime" / "gold_score_gate.json"
        cfg = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        status = exness_strategy_mgr.list_status().get("gold_score_gate", {})
        return {"ok": True, "config": cfg, "running": bool(status.get("running"))}
    except Exception as e:
        _raise(e, 502, "读取评分策略配置失败")


@app.post("/api/exness/score-gate/config")
def score_gate_save(payload: dict = Body(...)) -> dict:
    """保存评分门槛；运行中热生效，真实下单需显式二次确认。"""
    path = exness_strategy_mgr.root_dir / "runtime" / "gold_score_gate.json"
    try:
        current = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:
        current = {}

    if "dry_run" in payload:
        requested = bool(payload["dry_run"])
        if not requested and bool(current.get("dry_run", True)) and not (
            payload.get("allow_live") is True
            and str(payload.get("live_confirmation") or "").strip().upper() == "LIVE"
        ):
            raise HTTPException(status_code=422, detail="启用真实下单需要明确二次确认")

    if "min_entry_score" in payload:
        try:
            v = int(payload["min_entry_score"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="评分门槛必须是 0-7 的整数")
        if not 0 <= v <= 7:
            raise HTTPException(status_code=422, detail="评分门槛必须在 0-7 之间")
        payload["min_entry_score"] = v

    # 止盈止损核心参数：数值校验，避免非法值写坏独立配置
    _num_fields = {
        "rsi_ob": (0.0, 100.0), "rsi_os": (0.0, 100.0), "rsi_period": (2, 100),
        "atr_period": (1, 100), "risk_pct": (0.01, 100.0),
        "sl_atr_mult": (0.1, 10.0), "tp1_atr_mult": (0.1, 20.0),
        "tp2_atr_mult": (0.1, 20.0), "tp3_atr_mult": (0.1, 20.0),
    }
    for fld, (lo, hi) in _num_fields.items():
        if fld in payload:
            try:
                nv = float(payload[fld])
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=f"{fld} 必须是数字")
            if not lo <= nv <= hi:
                raise HTTPException(status_code=422, detail=f"{fld} 必须在 {lo}~{hi} 之间")
            payload[fld] = nv if fld in ("risk_pct", "sl_atr_mult", "tp1_atr_mult",
                                         "tp2_atr_mult", "tp3_atr_mult") else int(nv)

    try:
        merged = {**current, **payload}
        merged["version"] = 1
        merged["strategy"] = "gold_score_gate"
        merged["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except Exception as e:
        _raise(e, 502, "保存评分策略配置失败")
    running = bool(exness_strategy_mgr.list_status().get("gold_score_gate", {}).get("running"))
    return {"ok": True, "config": merged, "running": running}


@app.get("/api/exness/stats/summary")
def exness_stats_summary(days: int = Query(default=30, ge=1, le=365)) -> dict:
    """按策略 / 日期聚合的历史盈亏统计。"""
    try:
        return stats_svc.summary(days=days)
    except Exception as e:
        _raise(e, 502, "策略盈亏统计失败")


@app.get("/api/exness/stats/trades")
def exness_stats_trades(
    days: int = Query(default=30, ge=1, le=365),
    strategy: str | None = Query(default=None),
    side: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
    refresh: bool = Query(default=False),
) -> dict:
    """按条件查询买/卖成交记录。refresh=true 时跳过 15s 缓存（刚成交后立即取）。"""
    try:
        return stats_svc.trade_list(
            days=days, strategy=strategy, side=side, limit=limit, force=refresh
        )
    except Exception as e:
        _raise(e, 502, "成交记录查询失败")


# ══════════════════════════════════════════════════════════════════════════
# 单日止盈止损（按策略配置，供前端面板读写）
# ══════════════════════════════════════════════════════════════════════════
_DAILY_RISK_LOCK = threading.Lock()
_DAILY_RISK_SNAPSHOT = None
_DAILY_RISK_PENDING = False
_DAILY_RISK_RETRY_AT = 0.0
_DAILY_SUMMARY_SNAPSHOT = None
_DAILY_SUMMARY_PENDING = False
_DAILY_SUMMARY_RETRY_AT = 0.0


def _refresh_daily_risk_snapshot(key: tuple, needs_pct: bool) -> None:
    global _DAILY_RISK_SNAPSHOT, _DAILY_RISK_PENDING, _DAILY_RISK_RETRY_AT
    try:
        cfg = exn._active_cfg()
        if (cfg.get("login"), cfg.get("server")) != key[1:3]:
            return
        realized = exn.get_today_realized_by_magic()
        floating = exn.get_floating_by_magic()
        principal = exn.get_principal() if needs_pct else 0.0
        status = exness_strategy_mgr.list_status(persist=False, cache_discovery=True)
        snapshot = (key, time.monotonic(), realized, floating, principal, status)
        with _DAILY_RISK_LOCK:
            if exn._active_cfg() is cfg and daily_risk.today_str() == key[0]:
                _DAILY_RISK_SNAPSHOT = snapshot
        # 账户级熔断自动评估：与单日快照同频，聚合全部策略盈亏。
        # 独立取 principal（不依赖 needs_pct），避免 principal_pct 模式漏判。
        try:
            if account_risk.load_config().get("enabled"):
                acct_principal = round(float(exn.get_principal()), 2)
                account_risk.evaluate_and_lock(
                    login=cfg.get("login"), server=cfg.get("server"),
                    realized=sum(float(v) for v in realized.values()),
                    floating=sum(float(v) for v in floating.values()),
                    principal=acct_principal,
                )
        except Exception:
            logger.exception("账户级熔断自动评估失败")
    except Exception:
        logger.exception("刷新单日风控行情快照失败")
    finally:
        with _DAILY_RISK_LOCK:
            _DAILY_RISK_RETRY_AT = time.monotonic() + 5
            _DAILY_RISK_PENDING = False


def _daily_risk_snapshot(today: str, needs_pct: bool) -> tuple:
    global _DAILY_RISK_PENDING
    account = exn._active_cfg()
    key = (today, account.get("login"), account.get("server"), needs_pct)
    with _DAILY_RISK_LOCK:
        snapshot = _DAILY_RISK_SNAPSHOT
        if snapshot is not None and snapshot[0] != key:
            snapshot = None
        now = time.monotonic()
        stale = snapshot is None or now - snapshot[1] >= 25
        if stale and not _DAILY_RISK_PENDING and now >= _DAILY_RISK_RETRY_AT:
            _DAILY_RISK_PENDING = True
            threading.Thread(target=_refresh_daily_risk_snapshot, args=(key, needs_pct),
                             daemon=True, name="exness-daily-risk").start()
        return snapshot, stale, _DAILY_RISK_PENDING


def _refresh_daily_summary(key: tuple) -> None:
    global _DAILY_SUMMARY_SNAPSHOT, _DAILY_SUMMARY_PENDING, _DAILY_SUMMARY_RETRY_AT
    cfg = exn._active_cfg()
    try:
        if (cfg.get("login"), cfg.get("server")) != key[1:]:
            return
        stats = stats_svc.summary(days=1)
        with _DAILY_RISK_LOCK:
            if exn._active_cfg() is cfg and daily_risk.today_str() == key[0] and stats["to"] == key[0]:
                _DAILY_SUMMARY_SNAPSHOT = (key, time.monotonic(), stats)
    except Exception:
        logger.exception("刷新今日概览成交汇总失败")
    finally:
        with _DAILY_RISK_LOCK:
            _DAILY_SUMMARY_PENDING = False
            _DAILY_SUMMARY_RETRY_AT = time.monotonic() + 5


def _daily_summary_snapshot(today: str) -> tuple:
    global _DAILY_SUMMARY_PENDING
    cfg = exn._active_cfg()
    key = (today, cfg.get("login"), cfg.get("server"))
    with _DAILY_RISK_LOCK:
        snapshot = _DAILY_SUMMARY_SNAPSHOT
        if snapshot is not None and snapshot[0] != key:
            snapshot = None
        now = time.monotonic()
        stale = snapshot is None or now - snapshot[1] >= 25
        if stale and not _DAILY_SUMMARY_PENDING and now >= _DAILY_SUMMARY_RETRY_AT:
            _DAILY_SUMMARY_PENDING = True
            worker = threading.Thread(target=_refresh_daily_summary, args=(key,),
                                      daemon=True, name="exness-daily-summary")
            try:
                worker.start()
            except RuntimeError:
                _DAILY_SUMMARY_PENDING = False
                logger.exception("启动今日概览刷新失败")
        return snapshot[2] if snapshot else None, stale, _DAILY_SUMMARY_PENDING


def _build_daily_risk_view(include_summary: bool = False) -> dict:
    cfg = daily_risk.load_config(force=True)
    today = daily_risk.today_str()
    needs_pct = any(str(e.get("mode", "")).lower() == "principal_pct"
                    for e in cfg["strategies"].values())
    snapshot, stale, refreshing = _daily_risk_snapshot(today, needs_pct)
    realized_map, floating_map, principal, status = snapshot[2:] if snapshot else ({}, {}, 0.0, {})
    stats, summary_stale, summary_refreshing = _daily_summary_snapshot(today) if include_summary else (None, False, False)
    if stats is not None:
        day = next((row for row in stats["daily"] if row["date"] == today), {})
        realized_map = {int(magic): net for magic, net in day.get("magic_net", {}).items()}
    magic_by_name = {name: magic for magic, name in stats_svc.magic_map().items()}

    rows = []
    for name, entry in cfg["strategies"].items():
        magic = magic_by_name.get(name)
        realized = realized_map.get(int(magic), 0.0) if magic is not None else 0.0
        floating = floating_map.get(int(magic), 0.0) if magic is not None else 0.0
        view = daily_risk.evaluate(name, realized=realized, floating=floating, principal=principal)
        view["magic"] = magic
        rows.append(view)

    # 运行状态一并返回，前端可直接显示
    running = {k: bool(v.get("running")) for k, v in status.items()}
    for row in rows:
        row["running"] = running.get(row["name"], False)

    result = {
        "ok": True,
        "today": today,
        "principal": round(principal, 2),
        "updated_at": cfg.get("updated_at", ""),
        "strategies": rows,
        "data_ready": snapshot is not None,
        "data_stale": stale,
        "refreshing": refreshing,
        # 全局止盈止损调试开关（setting.json → GLOBAL_TP_SL.enabled，启动时读取一次）。
        # false 时单日止盈止损失效，前端据此提示“全局关闭（调试）”。
        "global_tp_sl_enabled": daily_risk.global_tp_sl_enabled(),
    }
    if include_summary:
        result["closed_trades"] = stats["totals"]["closed"] if stats else None
        result["pnl_summary"] = stats
        result["summary_stale"] = summary_stale
        result["summary_refreshing"] = summary_refreshing
    return result


@app.get("/api/exness/risk/daily")
def risk_daily_get(include_summary: bool = False) -> dict:
    """读取各策略的单日止盈止损配置与今日盈亏状态。"""
    try:
        return _build_daily_risk_view(include_summary)
    except Exception as e:
        _raise(e, 502, "读取单日止盈止损状态失败")


@app.post("/api/exness/risk/daily")
def risk_daily_save(payload: dict = Body(...), config_only: bool = False) -> dict:
    """保存各策略单日止盈止损配置。策略进程下一轮自动读取，无需重启。"""
    strategies = payload.get("strategies")
    if not isinstance(strategies, dict) or not strategies:
        raise HTTPException(status_code=422, detail="strategies 必须是非空对象")

    cleaned: dict[str, dict] = {}
    for name, patch in strategies.items():
        if not isinstance(patch, dict):
            raise HTTPException(status_code=422, detail=f"{name} 配置格式错误")
        item: dict = {}
        if "enabled" in patch:
            item["enabled"] = bool(patch["enabled"])
        if "mode" in patch:
            mode = str(patch["mode"]).lower().strip()
            if mode not in daily_risk.VALID_MODES:
                raise HTTPException(status_code=422, detail=f"{name} 模式仅支持 usd / principal_pct")
            item["mode"] = mode
        for key in ("target", "stop"):
            if key in patch:
                try:
                    item[key] = max(0.0, float(patch[key]))
                except (TypeError, ValueError):
                    raise HTTPException(status_code=422, detail=f"{name}.{key} 必须是数字")
        cleaned[str(name)] = item

    try:
        saved = daily_risk.save_config(cleaned)
        if config_only:
            return {"ok": True, **saved}
        return _build_daily_risk_view()
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 500, "保存单日止盈止损配置失败")


@app.post("/api/exness/risk/daily/resume")
def risk_daily_resume(name: str = Query(..., description="策略名")) -> dict:
    """解除策略当日的止盈/止损锁定，允许继续交易。"""
    cleared = daily_risk.clear_state(name)
    return {"ok": True, "name": name, "cleared": cleared, "today": daily_risk.today_str()}


# ── 账户级总亏损熔断 ────────────────────────────────────────────────────
def _account_identity() -> tuple[str, str]:
    info = exn.get_account_info()
    return str(info["login"]), str(info["server"])


def _account_aggregates() -> dict:
    """聚合全账户盈亏：按 magic 汇总已实现/浮动 + 日初本金。"""
    realized_by = exn.get_today_realized_by_magic()
    floating_by = exn.get_floating_by_magic()
    realized = round(sum(float(v) for v in realized_by.values()), 2)
    floating = round(sum(float(v) for v in floating_by.values()), 2)
    try:
        principal = round(float(exn.get_principal()), 2)
    except Exception:
        principal = 0.0
    # 连续亏损笔数：今日逐笔平仓从最新往回数连续亏损（2026-12-31 修复：
    # 原从 daily_risk 汇总快照取 max_consecutive_losses，语义是「历史最大
    # 连亏」且不含服务器止损平仓，当天连亏 2 笔仍显示 0，连亏熔断防线失效）
    consecutive = 0
    try:
        for pnl in reversed(exn.get_today_closed_profits()):
            if pnl < 0:
                consecutive += 1
            else:
                break
    except Exception:
        pass
    return {"realized": realized, "floating": floating,
            "principal": principal, "consecutive_losses": consecutive}


@app.get("/api/exness/risk/account")
def risk_account_get() -> dict:
    """读取账户级熔断配置、当前锁状态与审计尾部。"""
    try:
        login, server = _account_identity()
        view = account_risk.view(login, server)
        view["aggregates"] = _account_aggregates()
        return view
    except Exception as e:
        _raise(e, 502, "读取账户级熔断状态失败")


@app.post("/api/exness/risk/account")
def risk_account_save(payload: dict = Body(...)) -> dict:
    """保存账户级熔断配置，并立即按当前聚合盈亏评估一次。"""
    patch = payload.get("config", payload)
    if not isinstance(patch, dict):
        raise HTTPException(status_code=422, detail="config 必须是对象")
    allowed = {"enabled", "mode", "daily_loss_limit", "max_floating_loss",
               "max_consecutive_losses", "action", "close_positions", "manual_resume_required"}
    cleaned = {k: v for k, v in patch.items() if k in allowed}
    # 安全红线：不允许配置自动平仓
    cleaned.pop("close_positions", None)
    if "mode" in cleaned and str(cleaned["mode"]).lower().strip() not in account_risk.VALID_MODES:
        raise HTTPException(status_code=422, detail="mode 仅支持 usd / principal_pct")
    for k in ("daily_loss_limit", "max_floating_loss", "max_consecutive_losses"):
        if k in cleaned:
            try:
                cleaned[k] = max(0.0, float(cleaned[k]))
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=f"{k} 必须是数字")
    try:
        cfg = account_risk.save_config(cleaned)
        login, server = _account_identity()
        agg = _account_aggregates()
        result = account_risk.evaluate_and_lock(
            login=login, server=server, realized=agg["realized"],
            floating=agg["floating"], principal=agg["principal"],
            consecutive_losses=agg["consecutive_losses"])
        view = account_risk.view(login, server)
        view["aggregates"] = agg
        view["evaluation"] = result
        return view
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 500, "保存账户级熔断配置失败")


@app.post("/api/exness/risk/account/resume")
def risk_account_resume(payload: dict = Body(default={})) -> dict:
    """人工解除账户级熔断（写审计）。仅解除锁，不影响任何持仓。"""
    try:
        login, server = _account_identity()
        note = str(payload.get("note", "")) if isinstance(payload, dict) else ""
        return account_risk.manual_resume(login, server, note=note)
    except Exception as e:
        _raise(e, 500, "解除账户级熔断失败")


# ── 单笔（逐笔）止损止盈 ────────────────────────────────────────────────
def _build_trade_risk_view() -> dict:
    """各策略单笔止损止盈配置 + 当前每笔持仓的浮盈与触发线对照。"""
    cfg = trade_sl_tp.load_config(force=True)
    magic_by_name = {name: magic for magic, name in stats_svc.magic_map().items()}

    try:
        positions = exn.get_positions()
    except Exception as e:
        logger.warning("读取持仓失败，单笔风控视图按无持仓返回: %s", e)
        positions = []

    meta_cache: dict[str, dict] = {}
    status = exness_strategy_mgr.list_status()
    running = {k: bool(v.get("running")) for k, v in status.items()}
    reg_names = {
        sid: v.get("name", sid)
        for sid, v in strategy_registry_store.load_registry(ROOT_DIR)["strategies"].items()
    }

    rows = []
    for name, entry in cfg["strategies"].items():
        magic = magic_by_name.get(name)
        my_pos = [p for p in positions
                  if (magic is None or int(p.get("magic", 0)) == int(magic))]
        pos_rows = []
        for p in my_pos:
            sym = p.get("symbol", "")
            if sym not in meta_cache:
                try:
                    meta_cache[sym] = exn.symbol_meta(sym)
                except Exception as e:
                    logger.warning("读取品种参数失败 %s: %s", sym, e)
                    meta_cache[sym] = {}
            sm = trade_sl_tp.sym_meta(meta_cache.get(sym, {}))
            ev = trade_sl_tp.evaluate(entry, float(p.get("profit", 0)), float(p.get("volume", 0)), sm)
            pos_rows.append({
                "ticket": p.get("ticket"),
                "symbol": sym,
                "type": p.get("type"),
                "volume": p.get("volume"),
                "price_open": p.get("price_open"),
                "price_current": p.get("price_current"),
                "profit": p.get("profit"),
                "sl": p.get("sl"),
                "tp": p.get("tp"),
                "stop_usd": ev["stop_usd"],
                "target_usd": ev["target_usd"],
                "status": ev["status"],
                "server_protected": bool(float(p.get("sl") or 0) > 0 or float(p.get("tp") or 0) > 0),
            })
        item = dict(entry)
        item["name"] = name
        # trade_sl_tp 配置本身不存 label；内置策略有历史 label 字段，
        # 平台注册策略没有——统一从注册表补，保证各面板显示名一致。
        if not item.get("label"):
            item["label"] = reg_names.get(name, name)
        item["magic"] = magic
        item["running"] = running.get(name, False)
        item["positions"] = pos_rows
        item["position_count"] = len(pos_rows)
        # 兜底摘要：把「USD 口径」在 0.01 手、0.1 手下的实际价差算出来，方便判断松紧
        meta = next(iter(meta_cache.values()), {})
        if meta:
            sm = trade_sl_tp.sym_meta(meta)
            item["stop_price_at_min"] = round(trade_sl_tp.price_distance(entry, meta.get("volume_min", 0.01), sm, "stop"), 4)
            item["target_price_at_min"] = round(trade_sl_tp.price_distance(entry, meta.get("volume_min", 0.01), sm, "target"), 4)
        rows.append(item)

    return {
        "ok": True,
        "today": daily_risk.today_str(),
        "updated_at": cfg.get("updated_at", ""),
        "strategies": rows,
    }


@app.get("/api/exness/risk/trade")
def risk_trade_get() -> dict:
    """读取单笔止损止盈配置与当前持仓触发线。"""
    try:
        return _build_trade_risk_view()
    except Exception as e:
        _raise(e, 502, "读取单笔止损止盈状态失败")


@app.post("/api/exness/risk/trade/verify-server-protection")
def risk_trade_verify_server_protection(name: str | None = Query(
        None, description="只校验单策略；不传=校验全部启用服务端保护的策略")) -> dict:
    """基于 MT5 实际持仓校验服务端 SL/TP 是否真的挂上（配置保存不等于保护成功）。

    只读：不改单、不平仓。返回每笔持仓的保护状态与「是否应阻断新开仓」，
    供前端展示与开仓闸门引用。启用保护但存在无保护持仓时 requires_action=true。
    """
    cfg = trade_sl_tp.load_config(force=True)
    magic_by_name = {n: m for m, n in stats_svc.magic_map().items()}
    rows: list[dict] = []
    requires_action = False
    try:
        positions = exn.get_positions()
    except Exception as e:
        _raise(e, 502, "校验服务端保护失败：读取 MT5 持仓失败")

    for sname, entry in cfg["strategies"].items():
        if name and sname != name:
            continue
        enabled_srv = bool(entry.get("enabled")) and bool(entry.get("server_sl_tp"))
        magic = magic_by_name.get(sname)
        mine = [p for p in positions if magic is not None
                and int(p.get("magic", 0)) == int(magic)]
        pos_rows = []
        for p in mine:
            has_sl = float(p.get("sl") or 0) > 0
            has_tp = float(p.get("tp") or 0) > 0
            protected = has_sl or has_tp
            if enabled_srv and not protected:
                requires_action = True
            pos_rows.append({
                "ticket": p.get("ticket"),
                "symbol": p.get("symbol"),
                "magic": int(p.get("magic", 0)),
                "sl": p.get("sl"),
                "tp": p.get("tp"),
                "server_protected": protected,
            })
        rows.append({
            "name": sname,
            "server_sl_tp_enabled": enabled_srv,
            "position_count": len(mine),
            "unprotected_count": sum(1 for p in pos_rows if not p["server_protected"]),
            "positions": pos_rows,
        })

    return {
        "ok": True,
        "today": daily_risk.today_str(),
        "requires_action": requires_action,
        "strategies": rows,
        "note": "只读校验，基于 MT5 positions_get 的 sl/tp 字段；不自动改单或平仓。",
    }


@app.post("/api/exness/risk/trade")
def risk_trade_save(payload: dict = Body(...)) -> dict:
    """保存单笔止损止盈配置，策略下一轮自动读取。"""
    strategies = payload.get("strategies")
    if not isinstance(strategies, dict) or not strategies:
        raise HTTPException(status_code=422, detail="strategies 必须是非空对象")

    cleaned: dict[str, dict] = {}
    for name, patch in strategies.items():
        if not isinstance(patch, dict):
            raise HTTPException(status_code=422, detail=f"{name} 配置格式错误")
        item: dict = {}
        if "enabled" in patch:
            item["enabled"] = bool(patch["enabled"])
        # 服务端 SL/TP 开关：由界面明确传入；未传入时沿用现有配置值，
        # 不再强制关闭。启用后下单会按金额阈值换算并挂到券商侧，
        # 拒单/最小距离不足时由 trade_sl_tp.server_levels 拒绝挂单。
        if "server_sl_tp" in patch:
            item["server_sl_tp"] = bool(patch["server_sl_tp"])
        if "mode" in patch:
            mode = str(patch["mode"]).lower().strip()
            if mode not in trade_sl_tp.VALID_MODES:
                raise HTTPException(status_code=422, detail=f"{name} 口径仅支持 usd / price")
            item["mode"] = mode
        for key in ("stop", "target"):
            if key in patch:
                try:
                    item[key] = max(0.0, float(patch[key]))
                except (TypeError, ValueError):
                    raise HTTPException(status_code=422, detail=f"{name}.{key} 必须是数字")
        cleaned[str(name)] = item

    try:
        trade_sl_tp.save_config(cleaned)
        return _build_trade_risk_view()
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 500, "保存单笔止损止盈配置失败")


# ══════════════════════════════════════════════════════════════════════════
# 手数模式（自动计算 / 自定义手数）
# 配置落盘 runtime/lot_size.json，策略每轮读取，保存后下一轮即生效

@app.get("/api/exness/lot")
def lot_get() -> dict:
    """读取各策略的手数模式（按策略独立配置）。"""
    try:
        cfg = lot_size.load_config(force=True)
        risk_pct = 0.0
        symbol = "XAUUSDm"
        try:
            raw = json.loads((Path(ROOT_DIR) / "setting.json").read_text(encoding="utf-8"))
            fun = raw.get("EXNESS_FUN", {})
            risk_pct = float(fun.get("risk_pct", 0) or 0)
            symbol = str(fun.get("symbol") or symbol)
        except Exception:
            pass
        try:
            meta = exn.symbol_meta(symbol) or {}
        except Exception:
            meta = {}

        # 每 1 手、价格变动 1.00 对应的账户货币价值（XAUUSDm：1 手 = 100 USD）
        vpu = None
        try:
            tv = float(meta.get("trade_tick_value") or 0)
            ts = float(meta.get("trade_tick_size") or 0)
            if tv > 0 and ts > 0:
                vpu = round(tv / ts, 4)
        except Exception:
            vpu = None

        # 显示名：内置策略取 STRATEGY_SPEC.label，注册策略取注册表里的 name
        reg_names = {
            sid: v.get("name", sid)
            for sid, v in strategy_registry_store.load_registry(ROOT_DIR)["strategies"].items()
        }
        rows = []
        for name, entry in cfg["strategies"].items():
            if name not in lot_size.STRATEGY_SPEC and name not in reg_names:
                continue  # 既非内置也非注册：历史残留条目，不展示
            spec = lot_size.STRATEGY_SPEC.get(name, {})
            # 单笔止损金额（仅 usd 口径能直接换算成价差）
            stop_usd = None
            try:
                tr = trade_sl_tp.get_entry(name) or {}
                if tr.get("enabled") and str(tr.get("mode", "usd")).lower() == "usd":
                    stop_usd = float(tr.get("stop") or 0) or None
            except Exception:
                stop_usd = None
            rows.append({
                "name": name,
                "label": spec.get("label") or reg_names.get(name, name),
                "mode": entry.get("mode", "fixed"),
                # 自动计算时不对前端暴露固定手数，输入框留空，避免误以为它还在生效
                "fixed_lot": entry.get("fixed_lot", 0.01) if entry.get("mode") == "fixed" else None,
                "supports_auto": bool(spec.get("supports_auto")),
                "stop_usd": stop_usd,
                # 连胜倍率上限：仅黄金快攻（自动手数模式）有此项
                "max_momentum_mult": entry.get("max_momentum_mult")
                    if "max_momentum_mult" in entry else None,
            })

        return {
            "ok": True,
            "strategies": rows,
            "updated_at": cfg.get("updated_at", ""),
            "risk_pct": risk_pct,
            "symbol": symbol,
            "volume_min": meta.get("volume_min"),
            "volume_step": meta.get("volume_step"),
            "value_per_price_unit": vpu,
        }
    except Exception as e:
        _raise(e, 502, "读取手数设置失败")


@app.post("/api/exness/lot")
def lot_save(payload: dict = Body(...)) -> dict:
    """按策略保存手数模式：mode=auto 由策略计算，mode=fixed 用 fixed_lot。"""
    strategies = payload.get("strategies")
    if not isinstance(strategies, dict) or not strategies:
        raise HTTPException(status_code=422, detail="strategies 必须是非空对象")

    cleaned: dict[str, dict] = {}
    for name, patch in strategies.items():
        # 平台注册策略不在 STRATEGY_SPEC 里，但在注册表已有手数条目时允许调整
        known = name in lot_size.STRATEGY_SPEC or name in strategy_registry_store.load_registry(ROOT_DIR)["strategies"]
        if not known:
            raise HTTPException(status_code=422, detail=f"未知策略 {name}")
        if not isinstance(patch, dict):
            raise HTTPException(status_code=422, detail=f"{name} 配置格式错误")

        item: dict = {}
        if "mode" in patch:
            mode = str(patch["mode"]).lower().strip()
            if mode not in lot_size.VALID_MODES:
                raise HTTPException(status_code=422, detail=f"{name}.mode 仅支持 auto / fixed")
            spec = lot_size.STRATEGY_SPEC.get(name, {})
            if mode == "auto" and not spec.get("supports_auto"):
                raise HTTPException(status_code=422, detail=f"{name} 不支持自动计算手数（新注册策略仅支持固定手数）")
            item["mode"] = mode
        if "fixed_lot" in patch:
            try:
                lot = float(patch["fixed_lot"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=f"{name}.fixed_lot 必须是数字")
            if lot <= 0:
                raise HTTPException(status_code=422, detail=f"{name}.fixed_lot 必须大于 0")
            if lot > 100:
                raise HTTPException(status_code=422, detail=f"{name}.fixed_lot 过大（上限 100 手）")
            item["fixed_lot"] = lot
        if "max_momentum_mult" in patch and patch["max_momentum_mult"] is not None:
            if "max_momentum_mult" not in lot_size.STRATEGY_SPEC.get(name, {}):
                raise HTTPException(status_code=422, detail=f"{name} 不支持连胜倍率上限")
            try:
                cap = float(patch["max_momentum_mult"])
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail=f"{name}.max_momentum_mult 必须是数字")
            if not 1.0 <= cap <= 10.0:
                raise HTTPException(status_code=422, detail=f"{name}.max_momentum_mult 必须在 1.0~10.0 之间")
            item["max_momentum_mult"] = round(cap, 2)
        cleaned[name] = item

    try:
        lot_size.save_config(cleaned)
        return lot_get()
    except HTTPException:
        raise
    except Exception as e:
        _raise(e, 500, "保存手数设置失败")


# ══════════════════════════════════════════════════════════════════════════
# 账户级熔断守护线程（独立于前端轮询，固定周期自动评估）
# ══════════════════════════════════════════════════════════════════════════
# 背景：evaluate_and_lock 此前只在「前端轮询单日风控快照」和「手动保存配置」时
# 被调用，前端面板不打开就没人评估，锁永远不会写入 —— 熔断形同虚设。
# 这里由后端自带一个 daemon 线程固定周期评估，保证与前端是否打开无关。
ACCOUNT_RISK_WATCHDOG_DEFAULT_INTERVAL = 30.0
_ACCOUNT_RISK_WATCHDOG_STOP = threading.Event()
_ACCOUNT_RISK_WATCHDOG_THREAD: threading.Thread | None = None
_ACCOUNT_RISK_EVAL_LOCK = threading.Lock()


def _account_risk_watchdog_interval() -> float:
    """评估周期（秒），可用环境变量 ACCOUNT_RISK_WATCHDOG_INTERVAL 覆盖。"""
    try:
        v = float(os.getenv("ACCOUNT_RISK_WATCHDOG_INTERVAL", "") or
                  ACCOUNT_RISK_WATCHDOG_DEFAULT_INTERVAL)
    except (TypeError, ValueError):
        v = ACCOUNT_RISK_WATCHDOG_DEFAULT_INTERVAL
    return max(5.0, v)


def _account_risk_eval_once() -> dict | None:
    """评估一次账户级熔断。

    未启用 / 未建立 MT5 会话 / 已有评估在跑时返回 None（不产生副作用）。
    绝不主动 initialize()，避免在没有会话时把 MT5 终端拉起来。
    """
    try:
        if not account_risk.load_config().get("enabled"):
            return None
    except Exception:
        logger.exception("读取账户熔断配置失败")
        return None

    try:
        probe = exn.probe_connection()  # 只读探测，不修改连接状态
    except Exception:
        return None
    acct = probe.get("account") if isinstance(probe, dict) else None
    if not probe.get("initialized") or not acct:
        # 后端默认不自动登录（避免只选 Binance 时把 MT5 拉起来）。
        # 但只要有 Exness 策略进程在跑，就必须建立会话，否则熔断读不到盈亏。
        try:
            status = exness_strategy_mgr.list_status(persist=False, cache_discovery=True)
            any_running = any(bool(v.get("running")) for v in (status or {}).values())
        except Exception:
            any_running = False
        if not any_running:
            return None
        try:
            info = exn.get_account_info()  # 内部 _ensure_connected，仅在有策略运行时才连
        except Exception as e:
            logger.debug("账户熔断守护：建立 MT5 会话失败: %s", e)
            return None
        acct = {"login": info.get("login"), "server": info.get("server")}
        if not acct.get("login"):
            return None

    # 不并发评估：另一轮（守护线程/请求触发）还在跑就跳过本轮
    if not _ACCOUNT_RISK_EVAL_LOCK.acquire(blocking=False):
        return None
    try:
        agg = _account_aggregates()
        result = account_risk.evaluate_and_lock(
            login=str(acct.get("login")), server=str(acct.get("server")),
            realized=agg["realized"], floating=agg["floating"],
            principal=agg["principal"],
            consecutive_losses=agg["consecutive_losses"],
        )
        if result.get("triggered"):
            lock = result.get("lock") or {}
            logger.warning(
                "账户级熔断已触发: reason=%s realized=%s floating=%s account=%s",
                lock.get("reason"), lock.get("realized"), lock.get("floating"),
                lock.get("account_key"),
            )
        return result
    except Exception:
        logger.exception("账户级熔断守护评估失败")
        return None
    finally:
        _ACCOUNT_RISK_EVAL_LOCK.release()


def _account_risk_watchdog_loop() -> None:
    interval = _account_risk_watchdog_interval()
    logger.info("账户级熔断守护线程已启动，评估周期 %.0fs", interval)
    while True:
        try:
            _account_risk_eval_once()
        except Exception:
            logger.exception("账户级熔断守护线程异常")
        if _ACCOUNT_RISK_WATCHDOG_STOP.wait(interval):
            break
    logger.info("账户级熔断守护线程已停止")


def start_account_risk_watchdog() -> None:
    global _ACCOUNT_RISK_WATCHDOG_THREAD
    if _ACCOUNT_RISK_WATCHDOG_THREAD is not None and _ACCOUNT_RISK_WATCHDOG_THREAD.is_alive():
        return
    _ACCOUNT_RISK_WATCHDOG_STOP.clear()
    _ACCOUNT_RISK_WATCHDOG_THREAD = threading.Thread(
        target=_account_risk_watchdog_loop,
        name="account-risk-watchdog", daemon=True,
    )
    _ACCOUNT_RISK_WATCHDOG_THREAD.start()


def stop_account_risk_watchdog() -> None:
    _ACCOUNT_RISK_WATCHDOG_STOP.set()
    t = _ACCOUNT_RISK_WATCHDOG_THREAD
    if t is not None and t.is_alive():
        t.join(timeout=5)


@app.on_event("startup")
def on_startup() -> None:
    """启动时的初始化。

    EXNESS.auto_login 默认为 False：后端启动不再主动连 MT5，避免用户只选
    Binance 时也把 terminal64.exe 拉起来。只有显式开启才自动登录。
    用户在前端选择 Exness 并登录时，走 /api/auth/exness/login 按需连接。
    """
    # 平台注册的策略注入启停管理器（不影响内置策略）
    try:
        strategy_registry_api.sync_managers(
            ROOT_DIR, {"exness": exness_strategy_mgr, "binance": binance_strategy_mgr}
        )
    except Exception as e:
        logger.warning("同步平台注册策略失败: %s", e)

    # 账户级熔断守护线程：必须在这里启动，不能放到下面的 auto_login 早退之后，
    # 否则 auto_login 关闭时（默认）熔断又会退化成「只有前端打开才评估」。
    try:
        start_account_risk_watchdog()
    except Exception as e:
        logger.warning("启动账户级熔断守护线程失败: %s", e)

    event_contracts.start_settlement_worker()
    # 隔离验收可显式关闭外部行情采样；生产默认开启。
    if os.getenv('BINANCE_EVENT_SAMPLER', '1') != '0':
        event_contracts.start_market_sampler()
    cfg = exn.cfg or {}
    if not cfg.get("auto_login", False):
        logger.info("EXNESS.auto_login 未开启，跳过启动自动登录（等待前端选择平台）")
        return
    login = str(cfg.get("login") or "").strip()
    password = str(cfg.get("password") or "").strip()
    server = str(cfg.get("server") or "").strip()
    if not (login and password and server):
        logger.info("EXNESS 未配置账号密码，跳过自动登录")
        return
    try:
        exn.apply_runtime_login(login=login, password=password, server=server)
        AUTH_STATE["exness"] = {"logged_in": True, "username": login, "server": server}
        logger.info("Exness 自动登录成功: login=%s server=%s", login, server)
    except Exception as e:
        logger.warning("Exness 自动登录失败: %s", e)


@app.on_event("shutdown")
def on_shutdown() -> None:
    try:
        stop_account_risk_watchdog()
    except Exception as e:
        logger.warning("停止账户级熔断守护线程失败: %s", e)
    event_contracts.stop_settlement_worker()
    # 尽量优雅停止子策略
    for manager in (exness_strategy_mgr, binance_strategy_mgr):
        for n in list(manager._defs):
            try:
                manager.stop(n)
            except Exception:
                pass
    exn.shutdown()
    logger.info("MT5 已断开")
