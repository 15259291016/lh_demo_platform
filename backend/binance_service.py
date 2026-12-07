import json
import logging
import os
from datetime import datetime, timezone

from binance.client import Client

logger = logging.getLogger(__name__)


class BinanceService:
    def __init__(self) -> None:
        self.root_dir = os.path.dirname(os.path.dirname(__file__))
        self.settings = self._load_settings()

    # ------------------------------------------------------------------
    # 内部工具方法
    # ------------------------------------------------------------------

    def _load_settings(self) -> dict:
        setting_path = os.path.join(self.root_dir, "setting.json")
        if not os.path.exists(setting_path):
            logger.warning("未找到 setting.json，将仅依赖环境变量")
            return {}
        with open(setting_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def normalize_mode(self, mode: str | None) -> str:
        """将任意输入规范化为 'testnet' 或 'mainnet'。"""
        if mode in {"testnet", "mainnet"}:
            return mode
        default_mode = self.settings.get("DEFAULT_MODE", "testnet")
        if isinstance(default_mode, str) and default_mode.lower() in {"testnet", "mainnet"}:
            return default_mode.lower()
        return "testnet"

    def _load_keys_by_mode(self, mode: str) -> tuple[str, str]:
        normalized_mode = self.normalize_mode(mode)
        section = self.settings.get(normalized_mode.upper(), {})

        api_key = section.get("API_Key", "")
        api_secret = section.get("Secret_Key", "")

        if normalized_mode == "testnet":
            api_key = api_key or os.getenv("BINANCE_TESTNET_API_KEY", "")
            api_secret = api_secret or os.getenv("BINANCE_TESTNET_SECRET_KEY", "")
        else:
            api_key = api_key or os.getenv("BINANCE_MAINNET_API_KEY", "")
            api_secret = api_secret or os.getenv("BINANCE_MAINNET_SECRET_KEY", "")

        if not api_key or not api_secret:
            raise ValueError(
                f"缺少 {normalized_mode} 的 API Key/Secret，请在 setting.json 或环境变量中配置"
            )
        return api_key, api_secret

    def _get_client(self, mode: str) -> tuple[Client, str]:
        normalized_mode = self.normalize_mode(mode)
        api_key, api_secret = self._load_keys_by_mode(normalized_mode)
        client = Client(api_key, api_secret, testnet=(normalized_mode == "testnet"))
        return client, normalized_mode

    # ------------------------------------------------------------------
    # 公开业务方法
    # ------------------------------------------------------------------

    def get_account_info(self, mode: str) -> dict:
        client, normalized_mode = self._get_client(mode)
        account = client.get_account()

        balances = account.get("balances", [])

        # 外置覆盖：按资产覆盖显示余额（如把 USDT 可用改为 500），仅作用于展示，不改真实账户
        overrides = self.settings.get("BINANCE_BALANCE_OVERRIDE", {}) or {}
        if overrides:
            for b in balances:
                asset = b.get("asset")
                ov = overrides.get(asset)
                if isinstance(ov, dict):
                    if "free" in ov:
                        b["free"] = str(ov["free"])
                    if "locked" in ov:
                        b["locked"] = str(ov["locked"])

        non_zero_balances = [
            b
            for b in balances
            if float(b.get("free", 0)) > 0 or float(b.get("locked", 0)) > 0
        ]

        return {
            "mode": normalized_mode,
            "can_trade": account.get("canTrade", False),
            "account_type": account.get("accountType", "SPOT"),
            "maker_commission": account.get("makerCommission"),
            "taker_commission": account.get("takerCommission"),
            "buyer_commission": account.get("buyerCommission"),
            "seller_commission": account.get("sellerCommission"),
            "total_asset_count": len(balances),
            "balances_non_zero": non_zero_balances,
            "non_zero_asset_count": len(non_zero_balances),
            "update_time": account.get("updateTime")}

    def get_profit_summary(self, symbol: str, mode: str) -> dict:
        client, normalized_mode = self._get_client(mode)
        raw_trades = client.get_my_trades(symbol=symbol, limit=500)

        buy_qty = 0.0
        buy_cost = 0.0   # 买入花费的 quote（含手续费）
        sell_qty = 0.0
        sell_income = 0.0  # 卖出获得的 quote（扣手续费）

        for t in raw_trades:
            qty = float(t["qty"])
            quote_qty = float(t["quoteQty"])
            commission = float(t["commission"])
            commission_asset = t["commissionAsset"]

            if t["isBuyer"]:
                # 买入成本 = 花费 quote + 若手续费以 quote 计价则加上
                cost = quote_qty
                if commission_asset == "USDT":
                    cost += commission
                buy_qty += qty
                buy_cost += cost
            else:
                # 卖出收入 = 获得 quote - 若手续费以 quote 计价则扣除
                income = quote_qty
                if commission_asset == "USDT":
                    income -= commission
                sell_qty += qty
                sell_income += income

        # 均摊买入成本（每单位 BTC 的平均成本）
        avg_buy_price = (buy_cost / buy_qty) if buy_qty > 0 else 0.0

        # 已实现盈亏：卖出收入 - 按均价计算的卖出成本
        realized_pnl = sell_income - (avg_buy_price * sell_qty) if sell_qty > 0 else 0.0

        ticker = client.get_symbol_ticker(symbol=symbol)
        last_price = float(ticker["price"])

        net_position = buy_qty - sell_qty
        # 未实现盈亏：净仓位 * (当前价 - 均价)
        unrealized_pnl = net_position * (last_price - avg_buy_price) if net_position > 0 else 0.0

        return {
            "mode": normalized_mode,
            "symbol": symbol,
            "trade_count": len(raw_trades),
            "buy_qty": round(buy_qty, 8),
            "sell_qty": round(sell_qty, 8),
            "net_position": round(net_position, 8),
            "avg_buy_price": round(avg_buy_price, 4),
            "buy_cost": round(buy_cost, 4),
            "sell_income": round(sell_income, 4),
            "realized_pnl": round(realized_pnl, 4),
            "unrealized_pnl_est": round(unrealized_pnl, 4),
            "last_price": last_price,
            "updated_at": datetime.now(timezone.utc).isoformat()}

    def create_market_order(
        self, symbol: str, side: str, quantity: float, paper: bool, mode: str
    ) -> dict:
        # 先规范化 mode，paper 模式下不需要真实 client
        normalized_mode = self.normalize_mode(mode)

        if paper:
            logger.info("[PAPER] %s %s qty=%s mode=%s", side, symbol, quantity, normalized_mode)
            return {
                "order_id": None,
                "status": "PAPER_SUCCESS",
                "executed_qty": str(quantity),
                "quote_qty": None,
                "mode": f"paper_{normalized_mode}"}

        client, normalized_mode = self._get_client(mode)
        logger.info("[LIVE] %s %s qty=%s mode=%s", side, symbol, quantity, normalized_mode)
        order = client.create_order(
            symbol=symbol,
            side=side,
            type="MARKET",
            quantity=quantity,
        )

        return {
            "order_id": order.get("orderId"),
            "status": order.get("status", "UNKNOWN"),
            "executed_qty": order.get("executedQty"),
            "quote_qty": order.get("cummulativeQuoteQty"),
            "mode": f"live_{normalized_mode}"}

    def get_recent_trades(self, symbol: str, limit: int, mode: str) -> list[dict]:
        client, _ = self._get_client(mode)
        raw_trades = client.get_my_trades(symbol=symbol, limit=limit)

        result = [
            {
                "id": t.get("id"),
                "order_id": t.get("orderId"),
                "is_buyer": t.get("isBuyer"),
                "price": t.get("price"),
                "qty": t.get("qty"),
                "quote_qty": t.get("quoteQty"),
                "commission": t.get("commission"),
                "commission_asset": t.get("commissionAsset"),
                "time": t.get("time")}
            for t in raw_trades
        ]

        return list(reversed(result))

    def get_symbol_price(self, symbol: str, mode: str) -> dict:
        client, normalized_mode = self._get_client(mode)
        ticker = client.get_symbol_ticker(symbol=symbol)
        return {
            "mode": normalized_mode,
            "symbol": symbol,
            "price": float(ticker["price"]),
            "updated_at": datetime.now(timezone.utc).isoformat()}

    def get_klines(self, symbol: str, interval: str, limit: int, mode: str) -> list[dict]:
        """获取 K 线数据，返回 lightweight-charts 兼容格式。"""
        client, _ = self._get_client(mode)
        raw = client.get_klines(symbol=symbol, interval=interval, limit=limit)
        result = []
        for k in raw:
            # k[0]=开盘时间ms, k[1]=open, k[2]=high, k[3]=low, k[4]=close, k[5]=volume
            result.append({
                "time": int(k[0]) // 1000,   # 转为秒级 Unix 时间戳
                "open": float(k[1]),
                "high": float(k[2]),
                "low": float(k[3]),
                "close": float(k[4]),
                "volume": float(k[5]),
            })
        return result
