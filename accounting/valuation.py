from dataclasses import dataclass
from math import isfinite


USD_ASSETS = {
    "USD",
    "USDC",
    "USDT",
    "ZUSD",
}

ASSET_ALIASES = {
    "XBT": "BTC",
    "XXBT": "BTC",
    "XETH": "ETH",
    "ZUSD": "USD",
}


@dataclass
class BalanceValuation:

    total_value: float
    cash_value: float
    positions_value: float
    positions: dict[str, float]
    unpriced_positions: dict[str, float] | None = None


class KrakenBalanceValuator:

    def __init__(self, client):

        self.client = client

    @staticmethod
    def asset_total(balance: dict, asset: str) -> float:
        totals = balance.get("total") if isinstance(balance, dict) else None
        if not isinstance(totals, dict):
            raise ValueError("Kraken balance response has no totals.")
        target = ASSET_ALIASES.get(asset.upper(), asset.upper())
        amount = sum(
            float(value or 0) for name, value in totals.items()
            if ASSET_ALIASES.get(name.upper(), name.upper()) == target
        )
        if not isfinite(amount) or amount < 0:
            raise ValueError("Kraken balance contains an invalid asset amount.")
        return amount

    def snapshot(self) -> BalanceValuation:

        balance = self.client.fetch_balance()
        totals = balance.get("total", {})
        cash_value = 0.0
        positions_value = 0.0
        positions = {}
        unpriced_positions = {}

        for raw_asset, raw_amount in totals.items():
            amount = float(raw_amount or 0)

            if amount == 0:
                continue

            asset = self._normalize_asset(raw_asset)

            if asset in USD_ASSETS:
                cash_value += amount
                positions[asset] = positions.get(asset, 0.0) + amount
                continue

            try:
                value = self._value_asset_usd(asset, amount)
            except ValueError:
                unpriced_positions[asset] = amount
                positions[asset] = amount
                continue

            positions_value += value
            positions[asset] = amount

        return BalanceValuation(
            total_value=cash_value + positions_value,
            cash_value=cash_value,
            positions_value=positions_value,
            positions=positions,
            unpriced_positions=unpriced_positions,
        )

    def _value_asset_usd(
        self,
        asset: str,
        amount: float,
    ) -> float:

        ticker = self.client.fetch_ticker(f"{asset}/USD")
        price = ticker.get("last") or ticker.get("close")

        if price is None:
            raise ValueError(
                f"Could not price {asset}/USD from Kraken ticker."
            )

        return amount * float(price)

    def _normalize_asset(self, asset: str) -> str:

        clean = asset.upper()
        return ASSET_ALIASES.get(clean, clean)
