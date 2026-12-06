from datetime import datetime, timezone
from time import time_ns
import pytest

from exchange.client import KrakenClient
from live.trader import MarketOpportunity
from models.signal import Signal
from web_app import WebCommandCenter


def test_ticker_records_local_receipt_without_inventing_exchange_timestamp():
    class Exchange:
        def fetch_ticker(self, symbol):
            assert symbol == "QUID/USD"
            return {"bid": 1.0, "timestamp": None}

    client = KrakenClient()
    client.exchange = Exchange()
    before = time_ns() // 1_000_000
    ticker = client.fetch_ticker("QUID/USD")
    after = time_ns() // 1_000_000
    assert ticker["timestamp"] is None
    assert before <= ticker["fetched_at_ms"] <= after


def test_key_info_uses_signed_generic_request_when_ccxt_has_no_helper():
    class Exchange:
        def request(self, path, api, method, params):
            assert (path, api, method, params) == (
                "GetApiKeyInfo", "private", "POST", {}
            )
            return {"result": {"permissions": ["query-funds"]}}

    client = KrakenClient()
    client.exchange = Exchange()
    assert client.fetch_api_key_info()["result"]["permissions"] == [
        "query-funds"
    ]


def test_validate_market_order_sends_only_exchange_dry_run():
    class Exchange:
        def request(self, path, api, method, params):
            assert (path, api, method) == ("AddOrder", "private", "POST")
            assert params == {
                "pair": "XXBTZUSD", "type": "buy", "ordertype": "market",
                "volume": "0.0002", "validate": True,
            }
            return {"error": [], "result": {"descr": {"order": "validated"}}}

    client = KrakenClient()
    client.exchange = Exchange()
    client.market = lambda symbol: {"id": "XXBTZUSD"}
    client.amount_to_precision = lambda symbol, amount: "0.0002"
    assert client.validate_market_order("BTC/USD", "buy", 0.0002)["error"] == []


def test_kraken_ledger_paginates_without_accepting_partial_history():
    class Exchange:
        def __init__(self):
            self.calls = []

        def request(self, path, api, method, params):
            assert (path, api, method) == ("Ledgers", "private", "POST")
            self.calls.append(params)
            if len(self.calls) == 1:
                return {"error": [], "result": {"ledger": {
                    "L-1": {"type": "deposit", "asset": "ZUSD", "amount": "10", "time": 100},
                }, "cursor": {"next": "page-2"}}}
            return {"error": [], "result": {"ledger": {
                "L-2": {"type": "trade", "asset": "ZUSD", "amount": "-1", "time": 101},
            }, "cursor": {"next": None}}}

    client = KrakenClient()
    client.exchange = Exchange()
    rows = client.fetch_ledger_entries(99, 102)
    assert [row["id"] for row in rows] == ["L-1", "L-2"]
    assert client.exchange.calls == [
        {"start": 99, "end": 102, "type": "all", "with_cursor": True},
        {"start": 99, "end": 102, "type": "all", "with_cursor": True, "cursor": "page-2"},
    ]

    client.exchange = Exchange()
    with pytest.raises(RuntimeError, match="page limit"):
        client.fetch_ledger_entries(99, 102, max_pages=1)

    class RepeatingCursor:
        def request(self, path, api, method, params):
            return {"error": [], "result": {
                "ledger": {}, "cursor": {"next": "same-page"},
            }}

    client.exchange = RepeatingCursor()
    with pytest.raises(RuntimeError, match="pagination is inconsistent"):
        client.fetch_ledger_entries(99, 102)


@pytest.mark.parametrize("response,reason", [
    ({"result": {"ledger": {}, "cursor": {"next": None}}}, "request failed"),
    ({"error": [], "result": {"ledger": {}}}, "cursor is invalid"),
    ({"error": [], "result": {"ledger": {
        "L-real": {"id": "L-other", "type": "trade", "asset": "ZUSD",
                   "amount": "-1", "time": 100},
    }, "cursor": {"next": None}}}, "identity is inconsistent"),
])
def test_kraken_ledger_rejects_incomplete_or_conflicting_pages(response, reason):
    class Exchange:
        def request(self, path, api, method, params):
            return response

    client = KrakenClient()
    client.exchange = Exchange()
    with pytest.raises(RuntimeError, match=reason):
        client.fetch_ledger_entries(99, 102)


class FakeKrakenClient:

    has_credentials = True

    def __init__(
        self,
        market_available=True,
        balance=100.0,
        price=0.045,
    ):
        self.market_available = market_available
        self.balance = balance
        self.price = price

    def has_market(self, symbol):
        return self.market_available

    def fetch_balance(self):
        return {
            "total": {
                "QUID": self.balance,
            }
        }

    def fetch_ticker(self, symbol):
        return {
            "last": self.price,
        }

    def load_markets(self):
        return {
            symbol: {
                "quote": "USD",
                "spot": True,
                "active": True,
            }
            for symbol in ("BTC/USD", "ETH/USD", "SOL/USD", "QUID/USD")
        }

    def fetch_tickers(self, symbols=None):
        volumes = {
            "BTC/USD": 1000,
            "ETH/USD": 900,
            "SOL/USD": 800,
            "QUID/USD": 20,
        }
        return {
            symbol: {"quoteVolume": volumes[symbol]}
            for symbol in symbols
        }


def center(tmp_path):
    command_center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    command_center.credential_vault.store_kraken_credentials(
        "key",
        "secret",
    )
    return command_center


def test_kraken_target_asset_status_detects_ready_paper_mode(tmp_path):
    command_center = center(tmp_path)
    command_center.client = FakeKrakenClient(
        market_available=True,
        balance=200,
        price=0.05,
    )
    command_center.trader.symbols = ["QUID/USD"]

    status = command_center.target_asset_status(refresh=True)

    assert status["asset"] == "QUID"
    assert status["symbol"] == "QUID/USD"
    assert status["market_available"] is True
    assert status["balance"] == 200
    assert status["estimated_usd"] == 10
    assert status["ready_for_paper"] is True
    assert status["ready_for_live"] is False


def test_kraken_target_asset_status_requires_bot_symbol(tmp_path):
    command_center = center(tmp_path)
    command_center.client = FakeKrakenClient(
        market_available=True,
        balance=200,
        price=0.05,
    )

    status = command_center.target_asset_status(refresh=True)

    assert status["configured_for_bot"] is False
    assert status["ready_for_paper"] is False
    assert "Set the bot symbol" in status["message"]


def test_kraken_target_asset_status_locks_missing_market(tmp_path):
    command_center = center(tmp_path)
    command_center.client = FakeKrakenClient(
        market_available=False,
        balance=200,
    )

    status = command_center.target_asset_status(refresh=True)

    assert status["market_available"] is False
    assert status["ready_for_paper"] is False
    assert "not currently available" in status["message"]


def test_kraken_check_caches_status_in_state(tmp_path):
    command_center = center(tmp_path)
    command_center.client = FakeKrakenClient(
        market_available=True,
        balance=50,
        price=0.05,
    )
    command_center.trader.symbols = ["QUID/USD"]

    state = command_center.check_kraken_connection()

    assert state["target_asset"]["balance"] == 50
    assert state["target_asset"]["ready_for_paper"] is True
    assert "QUID balance found" in state["message"]


def test_use_target_symbol_configures_bot_for_quid(tmp_path):
    command_center = center(tmp_path)
    command_center.client = FakeKrakenClient(
        market_available=True,
        balance=50,
        price=0.05,
    )

    state = command_center.use_target_symbol()

    assert state["service"]["symbols"] == ["QUID/USD"]
    assert state["target_asset"]["configured_for_bot"] is True
    assert state["target_asset"]["ready_for_paper"] is True


def test_market_scan_selects_multiple_ranked_paper_symbols(tmp_path):
    command_center = center(tmp_path)
    command_center.client = FakeKrakenClient()
    command_center.trader.client = command_center.client

    def scan_markets(symbols):
        return [
            MarketOpportunity(
                rank=index,
                symbol=symbol,
                action="BUY",
                confidence=0.8,
                price=10.0,
                strategy="Momentum",
                score=100 - index,
                net_profit=25.0,
                win_rate=0.6,
                drawdown=0.04,
                trades=10,
            )
            for index, symbol in enumerate(symbols, start=1)
        ]

    command_center.trader.scan_markets = scan_markets
    state = command_center.scan_market_opportunities({
        "scan_limit": 4,
        "active_limit": 3,
    })

    assert len(state["market_opportunities"]) == 4
    assert len(state["service"]["symbols"]) == 3
    assert command_center.ledger.get_setting("live_symbols", "")


def test_market_scan_retains_open_paper_symbol(tmp_path):
    command_center = center(tmp_path)
    command_center.client = FakeKrakenClient()
    command_center.trader.client = command_center.client
    command_center.trader.positions.open_position(
        "QUID/USD",
        Signal(
            timestamp=datetime.now(timezone.utc),
            action="BUY",
            price=0.05,
            confidence=0.9,
            strategy="Momentum",
        ),
        10,
    )
    command_center.trader.scan_markets = lambda symbols: [
        MarketOpportunity(
            rank=index,
            symbol=symbol,
            action="BUY",
            confidence=0.8,
            price=10.0,
            strategy="Momentum",
            score=100 - index,
            net_profit=25.0,
            win_rate=0.6,
            drawdown=0.04,
            trades=10,
        )
        for index, symbol in enumerate(symbols, start=1)
    ]

    state = command_center.scan_market_opportunities({
        "scan_limit": 4,
        "active_limit": 3,
    })

    assert "QUID/USD" in state["service"]["symbols"]
    assert len(state["service"]["symbols"]) == 3
