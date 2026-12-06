"""
Kraken Client

Responsible only for communicating with Kraken.
"""

import ccxt
from time import time_ns

from config import (
    KRAKEN_API_KEY,
    KRAKEN_API_SECRET,
    KRAKEN_REQUEST_TIMEOUT_SECONDS,
)


class KrakenClient:

    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
    ):

        options = {
            "enableRateLimit": True,
            "timeout": max(1, int(KRAKEN_REQUEST_TIMEOUT_SECONDS * 1000)),
            "maxRetriesOnFailure": 0,
        }

        key = api_key or KRAKEN_API_KEY
        secret = api_secret or KRAKEN_API_SECRET

        if key and secret:
            options["apiKey"] = key
            options["secret"] = secret

        self.exchange = ccxt.kraken(options)
        self.has_credentials = bool(key and secret)

    @classmethod
    def from_credentials(cls, credentials: dict[str, str] | None):

        if not credentials:
            return cls()

        return cls(
            api_key=credentials.get("api_key", ""),
            api_secret=credentials.get("api_secret", ""),
        )

    def load_markets(self):
        """Load all available Kraken markets."""
        return self.exchange.load_markets()

    def has_market(self, symbol: str) -> bool:
        """Return whether Kraken exposes a tradable market."""
        return symbol in self.load_markets()

    def market(self, symbol: str) -> dict:
        """Return Kraken market metadata for a symbol."""
        markets = self.load_markets()

        if symbol not in markets:
            raise ValueError(f"{symbol} is not available on Kraken.")

        return markets[symbol]

    def fetch_ohlcv(
        self,
        symbol: str,
        timeframe: str,
        limit: int = 720,
    ):
        """Download OHLCV candles."""
        return self.exchange.fetch_ohlcv(
            symbol,
            timeframe=timeframe,
            limit=limit,
        )

    def fetch_ticker(
        self,
        symbol: str,
    ):
        """Get current ticker."""
        ticker = self.exchange.fetch_ticker(symbol)
        if not isinstance(ticker, dict):
            return ticker
        return {**ticker, "fetched_at_ms": time_ns() // 1_000_000}

    def fetch_tickers(self, symbols=None):
        """Get tickers used to rank a bounded market scan."""
        return self.exchange.fetch_tickers(symbols)

    def fetch_balance(self):
        """Will be used later after API keys are added."""
        return self.exchange.fetch_balance()

    def fetch_api_key_info(self):
        """Return the active key's permissions and restrictions."""
        method = getattr(self.exchange, "privatePostGetApiKeyInfo", None)
        if method is None:
            method = getattr(self.exchange, "private_post_getapikeyinfo", None)
        if method is not None:
            return method()
        # Kraken may expose a signed endpoint before ccxt generates a helper.
        return self.exchange.request("GetApiKeyInfo", "private", "POST", {})

    def amount_to_precision(self, symbol: str, amount: float) -> str:
        return self.exchange.amount_to_precision(symbol, amount)

    def validate_market_order(
        self, symbol: str, side: str, amount: float,
    ) -> dict:
        """Ask Kraken to validate an order without submitting it to the engine."""
        market = self.market(symbol)
        payload = self.exchange.request("AddOrder", "private", "POST", {
            "pair": market["id"],
            "type": side.lower(),
            "ordertype": "market",
            "volume": self.amount_to_precision(symbol, amount),
            "validate": True,
        })
        errors = payload.get("error") or []
        if errors:
            raise RuntimeError("Kraken order validation failed: " + "; ".join(errors))
        if not payload.get("result"):
            raise RuntimeError("Kraken order validation returned no result.")
        return payload

    def create_market_order(
        self,
        symbol: str,
        side: str,
        amount: float,
        client_order_id: str = "",
    ):
        """Create a Kraken market order through ccxt."""
        params = {}
        if client_order_id:
            params["cl_ord_id"] = client_order_id

        return self.exchange.create_order(
            symbol=symbol,
            type="market",
            side=side.lower(),
            amount=amount,
            params=params,
        )

    def fetch_order(self, order_id: str, symbol: str):
        return self.exchange.fetch_order(order_id, symbol)

    def fetch_order_trades(self, order_id: str, symbol: str, trade_ids: list):
        return self.exchange.fetch_order_trades(
            order_id, symbol, params={"trades": trade_ids}
        )

    def fetch_open_orders(self, symbol: str | None = None):
        return self.exchange.fetch_open_orders(symbol)

    def fetch_ledger_entries(self, start: int, end: int, max_pages: int = 20) -> list[dict]:
        """Read a complete bounded Kraken ledger window or fail without partial data."""
        if not isinstance(start, int) or not isinstance(end, int) or start >= end:
            raise ValueError("Invalid Kraken ledger time window.")
        if not isinstance(max_pages, int) or max_pages < 1:
            raise ValueError("Invalid Kraken ledger page limit.")
        entries = []
        seen_ids = set()
        seen_cursors = set()
        cursor = None
        for _ in range(max_pages):
            params = {"start": start, "end": end, "type": "all", "with_cursor": True}
            if cursor:
                params["cursor"] = cursor
            payload = self.exchange.request("Ledgers", "private", "POST", params)
            if (
                not isinstance(payload, dict)
                or not isinstance(payload.get("error"), list)
                or payload["error"]
            ):
                raise RuntimeError("Kraken ledger request failed.")
            result = payload.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("ledger"), dict):
                raise RuntimeError("Kraken ledger response is incomplete.")
            for ledger_id, row in result["ledger"].items():
                if not ledger_id or ledger_id in seen_ids or not isinstance(row, dict):
                    raise RuntimeError("Kraken ledger pagination is inconsistent.")
                seen_ids.add(ledger_id)
                if "id" in row and row["id"] != ledger_id:
                    raise RuntimeError("Kraken ledger identity is inconsistent.")
                entries.append({**row, "id": ledger_id})
            page_cursor = result.get("cursor")
            if not isinstance(page_cursor, dict):
                raise RuntimeError("Kraken ledger cursor is invalid.")
            cursor = page_cursor.get("next")
            if not cursor:
                return entries
            if not isinstance(cursor, str) or cursor in seen_cursors:
                raise RuntimeError("Kraken ledger pagination is inconsistent.")
            seen_cursors.add(cursor)
        raise RuntimeError("Kraken ledger page limit reached; history is incomplete.")

    def cancel_all_orders(self, symbol: str | None = None):
        return self.exchange.cancel_all_orders(symbol)
