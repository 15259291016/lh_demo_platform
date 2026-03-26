import asyncio
import logging

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from binance_service import BinanceService
from schemas import TradeRequest, TradeResponse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(title="Binance Quant Demo API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5176", "http://127.0.0.1:5176"],
    allow_methods=["*"],
    allow_headers=["*"],
)

service = BinanceService()


def _raise(e: Exception, status: int = 502, prefix: str = "请求失败") -> None:
    logger.error("%s: %s", prefix, e)
    raise HTTPException(status_code=status, detail=f"{prefix}: {e}")


@app.get("/api/health")
def health(mode: str = Query(default="testnet")) -> dict:
    active_mode = service.normalize_mode(mode)
    return {"ok": True, "mode": active_mode}


@app.get("/api/account")
def account_info(mode: str = Query(default="testnet")) -> dict:
    try:
        return service.get_account_info(mode=mode)
    except Exception as e:
        _raise(e, 502, "账户接口请求失败")


@app.get("/api/profit")
def profit(
    symbol: str = Query(default="BTCUSDT"),
    mode: str = Query(default="testnet"),
) -> dict:
    try:
        return service.get_profit_summary(symbol=symbol, mode=mode)
    except Exception as e:
        _raise(e, 502, "盈亏接口请求失败")


@app.get("/api/price")
def price(
    symbol: str = Query(default="BTCUSDT"),
    mode: str = Query(default="testnet"),
) -> dict:
    try:
        return service.get_symbol_price(symbol=symbol, mode=mode)
    except Exception as e:
        _raise(e, 502, "行情接口请求失败")


@app.post("/api/trade", response_model=TradeResponse)
def trade(
    req: TradeRequest,
    paper: bool = Query(default=True),
    mode: str = Query(default="testnet"),
) -> TradeResponse:
    try:
        result = service.create_market_order(
            symbol=req.symbol,
            side=req.side,
            quantity=req.quantity,
            paper=paper,
            mode=mode,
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
        return service.get_klines(symbol=symbol, interval=interval, limit=limit, mode=mode)
    except Exception as e:
        _raise(e, 502, "K线接口请求失败")


@app.get("/api/trades")
def trades(
    symbol: str = Query(default="BTCUSDT"),
    limit: int = Query(default=20, ge=1, le=100),
    mode: str = Query(default="testnet"),
) -> list[dict]:
    try:
        return service.get_recent_trades(symbol=symbol, limit=limit, mode=mode)
    except Exception as e:
        _raise(e, 502, "成交记录请求失败")


@app.websocket("/ws/account")
async def account_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    active_mode = service.normalize_mode(websocket.query_params.get("mode", "testnet"))
    logger.info("WS /ws/account 已连接，mode=%s", active_mode)

    try:
        while True:
            try:
                account = await asyncio.to_thread(service.get_account_info, active_mode)
                await websocket.send_json({"type": "account", "data": account})
            except Exception as e:
                logger.warning("WS 账户推送失败: %s", e)
                await websocket.send_json({"type": "error", "message": f"账户推送失败: {e}"})

            await asyncio.sleep(5)
    except WebSocketDisconnect:
        logger.info("WS /ws/account 已断开")
