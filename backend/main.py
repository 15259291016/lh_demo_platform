import asyncio
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from binance_service import BinanceService
from exness_service import ExnessService
from schemas import TradeRequest, TradeResponse
from schemas_auth import BinanceLoginRequest, ExnessLoginRequest, LoginResponse
from schemas_exness import ExnessTradeRequest, ExnessTradeResponse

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

ROOT_DIR = os.path.dirname(os.path.dirname(__file__))
bnb = BinanceService()
exn = ExnessService(ROOT_DIR)

AUTH_STATE = {
    "binance": {"logged_in": False, "username": ""},
    "exness": {"logged_in": False, "username": "", "server": ""},
}


class StrategyProcessManager:
    def __init__(self, root_dir: str):
        self.root_dir = Path(root_dir)
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen] = {}
        self._log_fps: dict[str, object] = {}
        self.log_dir = self.root_dir / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._defs = {
            "gold_trade": {
                "script": self.root_dir / "strategies" / "gold_trade" / "gold_trade.py",
                "cwd": self.root_dir / "strategies" / "gold_trade",
            },
            "gold_box_hedge": {
                "script": self.root_dir / "strategies" / "gold_trade" / "gold_box_hedge.py",
                "cwd": self.root_dir / "strategies" / "gold_trade",
            },
        }

    def list_status(self) -> dict:
        with self._lock:
            out = {}
            for name, d in self._defs.items():
                p = self._procs.get(name)
                running = bool(p and p.poll() is None)
                out[name] = {
                    "running": running,
                    "pid": p.pid if running else None,
                    "script": str(d["script"]),
                    "log": str(self.log_dir / f"{name}.log"),
                }
            return out

    def start(self, name: str) -> dict:
        if name not in self._defs:
            raise ValueError(f"未知策略: {name}")
        with self._lock:
            p = self._procs.get(name)
            if p and p.poll() is None:
                return {"name": name, "status": "already_running", "pid": p.pid}
            d = self._defs[name]
            cmd = [sys.executable, str(d["script"]), "--setting", str(self.root_dir / "setting.json")]
            log_path = self.log_dir / f"{name}.log"
            fp = open(log_path, "a", encoding="utf-8")
            proc = subprocess.Popen(
                cmd,
                cwd=str(d["cwd"]),
                stdout=fp,
                stderr=subprocess.STDOUT,
                bufsize=1,
                universal_newlines=True,
            )
            self._procs[name] = proc
            self._log_fps[name] = fp
            return {"name": name, "status": "started", "pid": proc.pid, "log": str(log_path)}

    def stop(self, name: str) -> dict:
        if name not in self._defs:
            raise ValueError(f"未知策略: {name}")
        with self._lock:
            p = self._procs.get(name)
            if not p or p.poll() is not None:
                return {"name": name, "status": "not_running", "pid": None}
            p.terminate()
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()

            fp = self._log_fps.pop(name, None)
            if fp:
                try:
                    fp.flush()
                    fp.close()
                except Exception:
                    pass

            return {"name": name, "status": "stopped", "pid": None, "log": str(self.log_dir / f"{name}.log")}


strategy_mgr = StrategyProcessManager(ROOT_DIR)


def _raise(e: Exception, status: int = 502, prefix: str = "请求失败") -> None:
    logger.error("%s: %s", prefix, e)
    raise HTTPException(status_code=status, detail=f"{prefix}: {e}")


# ══════════════════════════════════════════════════════════════════════
# Binance 路由
# ══════════════════════════════════════════════════════════════════════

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
        return LoginResponse(ok=True, system="exness")
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Exness 登录验证失败")
        raise HTTPException(status_code=401, detail=f"Exness 登录验证失败: {e}")


@app.get("/api/auth/status")
def auth_status() -> dict:
    return {"ok": True, "auth": AUTH_STATE}


@app.get("/api/health")
def health(mode: str = Query(default="testnet")) -> dict:
    return {"ok": True, "mode": bnb.normalize_mode(mode)}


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
    return {"ok": True, "platform": "exness", "mt5_available": exn._connected or True}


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


@app.post("/api/exness/trade", response_model=ExnessTradeResponse)
def exness_trade(req: ExnessTradeRequest) -> ExnessTradeResponse:
    try:
        result = exn.place_order(
            symbol=req.symbol, side=req.side, lot=req.lot, dry_run=req.dry_run
        )
        return ExnessTradeResponse(**result)
    except Exception as e:
        _raise(e, 502, "Exness 下单失败")


@app.post("/api/exness/positions/{ticket}/close")
def exness_close_position(ticket: int) -> dict:
    try:
        return exn.close_position(ticket)
    except Exception as e:
        _raise(e, 502, "Exness 平仓失败")


@app.post("/api/exness/positions/close-all")
def exness_close_all(symbol: str = Query(default="XAUUSDm")) -> dict:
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
    logger.info("WS /ws/exness/tick 已连接 symbol=%s tf=%s", symbol, timeframe)

    last_bar_time: int | None = None
    loop_count = 0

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

            except WebSocketDisconnect:
                logger.info("WS /ws/exness/tick 客户端主动断开")
                break
            except RuntimeError as e:
                # MT5 短暂调用失败时不断线，避免前端价格停更
                logger.warning("WS /ws/exness/tick 运行时错误，继续重试: %s", e)
                await asyncio.sleep(0.2)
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


@app.get("/api/exness/strategies/status")
def exness_strategies_status() -> dict:
    try:
        return {"ok": True, "strategies": strategy_mgr.list_status()}
    except Exception as e:
        _raise(e, 502, "策略状态查询失败")


@app.post("/api/exness/strategies/{name}/start")
def exness_strategy_start(name: str) -> dict:
    try:
        return {"ok": True, **strategy_mgr.start(name)}
    except Exception as e:
        _raise(e, 502, "策略启动失败")


@app.post("/api/exness/strategies/{name}/stop")
def exness_strategy_stop(name: str) -> dict:
    try:
        return {"ok": True, **strategy_mgr.stop(name)}
    except Exception as e:
        _raise(e, 502, "策略停止失败")


@app.get("/api/exness/strategies/{name}/logs")
def exness_strategy_logs(name: str, lines: int = Query(default=80, ge=10, le=500)) -> dict:
    try:
        status = strategy_mgr.list_status()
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


@app.on_event("shutdown")
def on_shutdown() -> None:
    # 尽量优雅停止子策略
    for n in ["gold_trade", "gold_box_hedge"]:
        try:
            strategy_mgr.stop(n)
        except Exception:
            pass
    exn.shutdown()
    logger.info("MT5 已断开")
