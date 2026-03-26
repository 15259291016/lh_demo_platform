import asyncio

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from binance_service import BinanceService
from schemas import TradeRequest, TradeResponse

app = FastAPI(title="Binance Quant Demo API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

service = BinanceService()


@app.get("/api/health")
def health(mode: str = Query(default="testnet")) -> dict:
    active_mode = service._normalize_mode(mode)
    return {"ok": True, "mode": active_mode}


@app.get("/api/account")
def account_info(mode: str = Query(default="testnet")) -> dict:
    try:
        return service.get_account_info(mode=mode)
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"账户接口请求失败: {e}")


@app.get("/api/profit")
def profit(
    symbol: str = Query(default="BTCUSDT"),
    mode: str = Query(default="testnet"),
) -> dict:
    return service.get_profit_summary(symbol=symbol, mode=mode)


@app.get("/api/price")
def price(
    symbol: str = Query(default="BTCUSDT"),
    mode: str = Query(default="testnet"),
) -> dict:
    return service.get_symbol_price(symbol=symbol, mode=mode)


@app.post("/api/trade", response_model=TradeResponse)
def trade(
    req: TradeRequest,
    paper: bool = Query(default=True),
    mode: str = Query(default="testnet"),
) -> TradeResponse:
    result = service.create_market_order(
        symbol=req.symbol,
        side=req.side,
        quantity=req.quantity,
        paper=paper,
        mode=mode,
    )
    return TradeResponse(**result)


@app.get("/api/trades")
def trades(
    symbol: str = Query(default="BTCUSDT"),
    limit: int = Query(default=20, ge=1, le=100),
    mode: str = Query(default="testnet"),
) -> list[dict]:
    return service.get_recent_trades(symbol=symbol, limit=limit, mode=mode)


@app.websocket("/ws/account")
async def account_ws(websocket: WebSocket) -> None:
    await websocket.accept()
    active_mode = service._normalize_mode(websocket.query_params.get("mode", "testnet"))

    try:
        while True:
            try:
                account = await asyncio.to_thread(service.get_account_info, active_mode)
                await websocket.send_json({"type": "account", "data": account})
            except Exception as e:
                await websocket.send_json({"type": "error", "message": f"账户推送失败: {e}"})

            await asyncio.sleep(5)
    except WebSocketDisconnect:
        return
