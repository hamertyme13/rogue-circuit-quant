"""Fail-closed, exchange-derived risk checks for Limited Live submissions."""

from dataclasses import asdict, dataclass
from math import isfinite
from time import time_ns

from accounting.valuation import ASSET_ALIASES
from config import (
    LIMITED_LIVE_MAX_ORDER_NOTIONAL,
    LIVE_SLIPPAGE_RATE,
    LIVE_TAKER_FEE_RATE,
    MAX_ASSET_EXPOSURE,
    MAX_DAILY_LOSS,
    MAX_DRAWDOWN,
    MAX_OPEN_POSITIONS,
    MAX_PORTFOLIO_EXPOSURE,
    MIN_CASH_RESERVE,
)


@dataclass(frozen=True)
class LiveRiskDecision:
    allowed: bool
    requested_notional: float
    approved_notional: float
    reasons: tuple[str, ...]
    snapshot: dict
    thresholds: dict

    def as_dict(self) -> dict:
        return asdict(self)


class LivePortfolioRiskEngine:
    MAX_TICKER_AGE_MS = 60_000

    def __init__(self):
        self.thresholds = {
            "max_open_positions": MAX_OPEN_POSITIONS,
            "max_portfolio_exposure": MAX_PORTFOLIO_EXPOSURE,
            "max_asset_exposure": MAX_ASSET_EXPOSURE,
            "min_cash_reserve": MIN_CASH_RESERVE,
            "max_daily_loss": MAX_DAILY_LOSS,
            "max_drawdown": MAX_DRAWDOWN,
            "max_order_notional": LIMITED_LIVE_MAX_ORDER_NOTIONAL,
            "fee_rate": LIVE_TAKER_FEE_RATE,
            "slippage_rate": LIVE_SLIPPAGE_RATE,
        }

    def collect(self, client, ledger, balance: dict, now_ms: int | None = None) -> dict:
        now_ms = now_ms if now_ms is not None else time_ns() // 1_000_000
        open_orders = client.fetch_open_orders()
        if not isinstance(open_orders, list):
            raise ValueError("Kraken account-wide open orders are unavailable.")
        if open_orders:
            raise ValueError("Kraken account has open orders requiring reconciliation.")
        if not isinstance(balance, dict) or not isinstance(balance.get("total"), dict):
            raise ValueError("Kraken account totals are unavailable.")
        if not isinstance(balance.get("free"), dict):
            raise ValueError("Kraken available balances are unavailable.")
        totals = self._normalize_balances(balance["total"])
        free = self._normalize_balances(balance["free"])
        if any(amount > 0 and asset not in totals for asset, amount in free.items()):
            raise ValueError("Kraken available balance has no account total.")
        if any(free.get(asset, 0) > amount + 1e-8 for asset, amount in totals.items()):
            raise ValueError("Kraken available balance exceeds account total.")
        prices = {"USD": 1.0}
        for asset, amount in totals.items():
            if asset == "USD" or amount == 0:
                continue
            ticker = client.fetch_ticker(f"{asset}/USD")
            if not isinstance(ticker, dict):
                raise ValueError(f"Kraken {asset}/USD ticker is unavailable.")
            timestamp = ticker.get("timestamp")
            if timestamp is None:
                timestamp = ticker.get("fetched_at_ms")
            bid = float(ticker.get("bid") or 0)
            if (
                not isinstance(timestamp, (int, float))
                or not isfinite(timestamp)
                or timestamp > now_ms + 5_000
                or now_ms - timestamp > self.MAX_TICKER_AGE_MS
                or not isfinite(bid) or bid <= 0
            ):
                raise ValueError(f"Kraken {asset}/USD quote is missing or stale.")
            prices[asset] = bid
        equity = sum(
            amount * prices[asset] for asset, amount in totals.items() if amount > 0
        )
        exposure_by_asset = {
            asset: amount * prices[asset]
            for asset, amount in totals.items() if asset != "USD" and amount > 0
        }
        if not isfinite(equity) or equity <= 0:
            raise ValueError("Kraken account equity is unavailable.")
        return {
            "observed_at_ms": now_ms,
            "equity_usd": equity,
            "cash_usd": totals.get("USD", 0.0),
            "free_cash_usd": free.get("USD", 0.0),
            "total_by_asset": totals,
            "free_by_asset": free,
            "prices_usd": prices,
            "exposure_by_asset_usd": exposure_by_asset,
            "portfolio_exposure_usd": sum(exposure_by_asset.values()),
            "open_positions": len(exposure_by_asset),
            "open_order_count": 0,
            "bot_positions": {
                row["symbol"]: row["quantity"]
                for row in ledger.live_positions() if row["quantity"] > 0
            },
            "daily_loss_percent": None,
            "drawdown_percent": None,
            "risk_authoritative": False,
            "sampled_equity_risk": ledger.live_equity_window(now_ms=now_ms),
        }

    def assert_balance_unchanged(self, snapshot: dict, balance: dict) -> None:
        """Reject a read-only checkpoint if Kraken balances moved during ledger paging."""
        if (
            not isinstance(balance, dict)
            or not isinstance(balance.get("total"), dict)
            or not isinstance(balance.get("free"), dict)
        ):
            raise ValueError("Kraken account balances are unavailable after ledger paging.")
        for field, source in (("total_by_asset", "total"), ("free_by_asset", "free")):
            expected = snapshot.get(field)
            if not isinstance(expected, dict):
                raise ValueError("Initial Kraken balance snapshot is incomplete.")
            current = self._normalize_balances(balance[source])
            if any(
                abs(current.get(asset, 0.0) - expected.get(asset, 0.0)) > 1e-12
                for asset in current.keys() | expected.keys()
            ):
                raise ValueError("Kraken account balances changed during equity check.")

    def evaluate(
        self, client, ledger, balance: dict, symbol: str, side: str,
        quantity: float, reference_price: float,
    ) -> LiveRiskDecision:
        snapshot = self.collect(client, ledger, balance)
        return self.decide(snapshot, symbol, side, quantity, reference_price)

    def decide(
        self, snapshot: dict, symbol: str, side: str,
        quantity: float, reference_price: float,
    ) -> LiveRiskDecision:
        reasons = []
        notional = quantity * reference_price
        if (
            side not in {"buy", "sell"} or not symbol.endswith("/USD")
            or not all(isfinite(value) and value > 0 for value in (quantity, reference_price))
        ):
            reasons.append("Only positive BTC-style /USD spot orders can be evaluated.")
        if not isfinite(notional) or notional <= 0 or notional > self.thresholds["max_order_notional"] + 1e-8:
            reasons.append("Requested notional exceeds the Limited Live order cap.")
        equity = snapshot["equity_usd"]
        asset = symbol.split("/")[0]
        loss = snapshot["daily_loss_percent"]
        drawdown = snapshot["drawdown_percent"]
        if snapshot.get("risk_authoritative") is not True or any(
            value is None or not isfinite(value) or value < 0
            for value in (loss, drawdown)
        ):
            reasons.append("Verified daily-loss and drawdown baselines are unavailable.")
        else:
            if loss >= self.thresholds["max_daily_loss"]:
                reasons.append("Daily loss limit reached.")
            if drawdown >= self.thresholds["max_drawdown"]:
                reasons.append("Drawdown limit reached.")
        sampled = snapshot.get("sampled_equity_risk")
        if isinstance(sampled, dict) and sampled.get("coverage_complete"):
            sampled_loss = sampled.get("sampled_daily_loss_percent")
            sampled_drawdown = sampled.get("sampled_drawdown_percent")
            if (
                isinstance(sampled_loss, (int, float))
                and isfinite(sampled_loss)
                and sampled_loss >= self.thresholds["max_daily_loss"] * 100
            ):
                reasons.append("Observed 24-hour equity loss reached the daily-loss limit.")
            if (
                isinstance(sampled_drawdown, (int, float))
                and isfinite(sampled_drawdown)
                and sampled_drawdown >= self.thresholds["max_drawdown"] * 100
            ):
                reasons.append("Observed 24-hour equity drawdown reached the drawdown limit.")
        if side == "buy":
            projected_cost = notional * (
                1 + self.thresholds["fee_rate"] + self.thresholds["slippage_rate"]
            )
            if projected_cost > snapshot["free_cash_usd"] + 1e-8:
                reasons.append("Kraken available USD is insufficient.")
            if snapshot["cash_usd"] - projected_cost < equity * self.thresholds["min_cash_reserve"] - 1e-8:
                reasons.append("Minimum cash reserve would be breached.")
            if (snapshot["portfolio_exposure_usd"] + notional) / equity > self.thresholds["max_portfolio_exposure"] + 1e-8:
                reasons.append("Portfolio exposure limit would be breached.")
            if (snapshot["exposure_by_asset_usd"].get(asset, 0) + notional) / equity > self.thresholds["max_asset_exposure"] + 1e-8:
                reasons.append("Asset exposure limit would be breached.")
            if asset not in snapshot["exposure_by_asset_usd"] and snapshot["open_positions"] >= self.thresholds["max_open_positions"]:
                reasons.append("Open position limit would be breached.")
        elif side == "sell":
            if quantity > snapshot["bot_positions"].get(symbol, 0) + 1e-8:
                reasons.append("Sell exceeds verified Circuit Alpha-owned quantity.")
            if quantity > snapshot["free_by_asset"].get(asset, 0) + 1e-8:
                reasons.append("Kraken available asset balance is insufficient.")
        return LiveRiskDecision(
            allowed=not reasons,
            requested_notional=notional,
            approved_notional=notional if not reasons else 0.0,
            reasons=tuple(reasons),
            snapshot=snapshot,
            thresholds=dict(self.thresholds),
        )

    @staticmethod
    def _normalize_balances(values: dict) -> dict[str, float]:
        normalized = {}
        for raw_asset, raw_amount in values.items():
            asset = ASSET_ALIASES.get(str(raw_asset).upper(), str(raw_asset).upper())
            amount = float(raw_amount)
            if not isfinite(amount) or amount < 0:
                raise ValueError("Kraken balance contains an invalid amount.")
            normalized[asset] = normalized.get(asset, 0.0) + amount
        return normalized
