from datetime import datetime, timezone
from types import SimpleNamespace
import pytest

import live.trader as trader_module

from accounting.ledger import InvestmentLedger
from live.trader import (
    AutomatedKrakenTrader,
    StrategyPerformanceSnapshot,
)
from models.signal import Signal
from risk.portfolio import Portfolio
from risk.position_manager import PositionManager
from risk.live_portfolio import LivePortfolioRiskEngine, LiveRiskDecision


@pytest.fixture
def approved_live_risk(monkeypatch):
    """Keep exchange-response tests focused on submission and journal behavior."""
    def approve(self, client, ledger, balance, symbol, side, quantity, price):
        return LiveRiskDecision(
            allowed=True, requested_notional=quantity * price,
            approved_notional=quantity * price, reasons=(),
            snapshot={"test_only": True}, thresholds=dict(self.thresholds),
        )

    monkeypatch.setattr(LivePortfolioRiskEngine, "evaluate", approve)


def signal(
    action="BUY",
    price=100.0,
    confidence=0.9,
    strategy="Momentum",
):
    return Signal(
        timestamp=datetime.now(timezone.utc),
        action=action,
        price=price,
        confidence=confidence,
        strategy=strategy,
    )


def test_position_tracker_moves_cash_and_values_open_entries():
    portfolio = Portfolio(1_000)
    manager = PositionManager(portfolio)

    manager.open_position(
        "BTC/USD",
        signal(price=100),
        2,
    )
    portfolio.update_market_price("BTC/USD", 110)

    assert portfolio.cash < 800
    assert portfolio.position_value() == 220
    assert portfolio.account_value() > portfolio.cash
    assert portfolio.has_open_position_for("BTC/USD") is True


def test_position_tracker_closes_matching_symbol_only():
    portfolio = Portfolio(1_000)
    manager = PositionManager(portfolio)

    manager.open_position(
        "BTC/USD",
        signal(price=100),
        1,
    )
    manager.open_position(
        "ETH/USD",
        signal(price=50),
        1,
    )
    manager.close_position(
        "ETH/USD",
        signal(action="SELL", price=60),
    )

    assert portfolio.has_open_position_for("BTC/USD") is True
    assert portfolio.has_open_position_for("ETH/USD") is False
    assert portfolio.closed_trades[0].symbol == "ETH/USD"


def test_trader_marks_qualified_buy_signal_as_opportunity():
    trader = AutomatedKrakenTrader()
    trader.strategy_performance["BTC/USD"] = StrategyPerformanceSnapshot(
        symbol="BTC/USD",
        strategy="Momentum",
        score=150,
        net_profit=100,
        win_rate=0.7,
        drawdown=0.05,
        trades=10,
        rationale="Strong backtest.",
    )

    event = trader._execute_signal(
        "BTC/USD",
        signal(price=50_000, confidence=0.95),
    )

    assert event.executed is True
    assert event.opportunity is True
    assert "not a profit guarantee" in event.opportunity_reason
    assert trader.portfolio.has_open_position_for("BTC/USD") is True


def test_trader_isolates_market_failure_and_continues_cycle():
    trader = AutomatedKrakenTrader()
    trader.symbols = ["BAD/USD", "BTC/USD"]

    def run_symbol(symbol):
        if symbol == "BAD/USD":
            raise RuntimeError("market unavailable")
        return trader._execute_signal("BTC/USD", signal(action="HOLD"))

    trader._run_symbol = run_symbol

    events = trader.run_once()

    assert len(events) == 2
    assert events[0].strategy == "MarketError"
    assert "market unavailable" in events[0].reason
    assert events[1].symbol == "BTC/USD"
    assert trader.cycles == 1


def test_trader_stops_between_markets_when_service_requests_stop():
    trader = AutomatedKrakenTrader()
    trader.symbols = ["BTC/USD", "ETH/USD"]
    checked = []
    trader._run_symbol = lambda symbol: checked.append(symbol) or trader._execute_signal(
        symbol, signal(action="HOLD")
    )
    trader.stop_requested = lambda: bool(checked)

    events = trader.run_once()

    assert checked == ["BTC/USD"]
    assert len(events) == 1
    assert "stopped" in trader.last_cycle_note


def test_trader_ends_cycle_after_time_budget(monkeypatch):
    trader = AutomatedKrakenTrader()
    trader.symbols = ["BTC/USD", "ETH/USD"]
    trader.cycle_deadline_seconds = 1
    checked = []
    trader._run_symbol = lambda symbol: checked.append(symbol) or trader._execute_signal(
        symbol, signal(action="HOLD")
    )
    times = iter([0, 0, 2])
    monkeypatch.setattr("live.trader.time.monotonic", lambda: next(times))

    events = trader.run_once()

    assert checked == ["BTC/USD"]
    assert len(events) == 1
    assert "time budget" in trader.last_cycle_note


def test_market_scan_stops_before_next_symbol_after_time_budget(monkeypatch):
    trader = AutomatedKrakenTrader()
    trader.cycle_deadline_seconds = 1
    checked = []

    def fetch(symbol):
        checked.append(symbol)
        raise RuntimeError("unavailable")

    trader._fetch_market_frame = fetch
    times = iter([0, 0, 2])
    monkeypatch.setattr("live.trader.time.monotonic", lambda: next(times))

    result = trader.scan_markets(["BTC/USD", "ETH/USD"])

    assert result == []
    assert checked == ["BTC/USD"]
    assert "time budget" in trader.last_scan_note


def test_shadow_mode_validates_buy_without_sending_order():
    class ShadowClient:
        def market(self, symbol):
            return {
                "base": "BTC",
                "quote": "USD",
                "limits": {"amount": {"min": 0.0001}},
            }

        def fetch_balance(self):
            return {"free": {"USD": 1_000}}

        def amount_to_precision(self, symbol, quantity):
            return str(quantity)

        def validate_market_order(self, symbol, side, amount):
            assert (symbol, side) == ("BTC/USD", "buy")
            return {"error": [], "result": {"descr": {"order": "validated"}}}

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("Shadow mode must not submit an order.")

    trader = AutomatedKrakenTrader(client=ShadowClient())
    trader.set_execution_mode("shadow")

    event = trader._execute_signal(
        "BTC/USD",
        signal(price=100, confidence=0.95),
    )

    assert event.executed is False
    assert event.order_status == "validated"
    assert "no Kraken order sent" in event.reason
    assert "BTC/USD" in trader.last_order_previews


def test_shadow_buy_ignores_paper_position_and_uses_kraken_balance():
    class ShadowClient:
        def market(self, symbol):
            return {
                "base": "BTC",
                "quote": "USD",
                "limits": {"amount": {"min": 0.0001}},
            }

        def fetch_balance(self):
            return {"free": {"USD": 10}}

        def amount_to_precision(self, symbol, quantity):
            return f"{quantity:.4f}"

        def validate_market_order(self, symbol, side, amount):
            assert (symbol, side) == ("BTC/USD", "buy")
            return {"error": [], "result": {"descr": {"order": "validated"}}}

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("Shadow mode must not submit an order.")

    trader = AutomatedKrakenTrader(client=ShadowClient())
    trader.positions.open_position(
        "BTC/USD",
        signal(price=100),
        1,
    )
    trader.set_execution_mode("shadow")

    event = trader._execute_signal(
        "BTC/USD",
        signal(price=50_000, confidence=0.95),
    )

    assert event.order_status == "validated"
    assert event.executed is False
    assert event.quantity == 0.0001
    assert "no Kraken order sent" in event.reason


def test_shadow_buy_marks_failed_exchange_dry_run_invalid():
    class ShadowClient:
        def market(self, symbol):
            return {"base": "BTC", "quote": "USD", "limits": {"amount": {"min": 0.0001}}}

        def fetch_balance(self):
            return {"free": {"USD": 100}}

        def amount_to_precision(self, symbol, quantity):
            return str(quantity)

        def validate_market_order(self, symbol, side, amount):
            raise RuntimeError("minimum cost rejected")

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("Shadow mode must not submit an order.")

    trader = AutomatedKrakenTrader(client=ShadowClient())
    trader.set_execution_mode("shadow")
    event = trader._execute_signal("BTC/USD", signal(price=100))
    assert event.executed is False
    assert "minimum cost rejected" in event.reason
    assert trader.last_order_previews["BTC/USD"]["valid"] is False


def test_limited_live_blocks_buy_without_promoted_symbol():
    trader = AutomatedKrakenTrader()
    trader.set_execution_mode("limited_live")

    event = trader._execute_signal(
        "BTC/USD",
        signal(price=100, confidence=0.95),
    )

    assert event.executed is False
    assert "promotion gates" in event.reason


def test_limited_live_never_sells_a_paper_position():
    trader = AutomatedKrakenTrader()
    trader.positions.open_position("BTC/USD", signal(price=100), 0.05)
    trader.set_execution_mode("limited_live")
    event = trader._sell("BTC/USD", signal(action="SELL", price=100))
    assert event.executed is False
    assert "no verified bot-owned position" in event.reason
    assert trader.portfolio.has_open_position_for("BTC/USD")


def test_limited_live_buy_does_not_size_or_book_from_paper_portfolio(monkeypatch):
    trader = AutomatedKrakenTrader()
    trader.positions.open_position("BTC/USD", signal(price=100), 0.05)
    paper_quantity = trader.portfolio.open_position_for("BTC/USD").quantity
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}
    preview_calls = []

    def preview(client, symbol, side, quantity, price, **options):
        preview_calls.append((quantity, options))
        return SimpleNamespace(
            valid=True, quantity=quantity, client_order_id="ca-buy",
            as_dict=lambda: {"valid": True},
        )

    monkeypatch.setattr(trader.execution_safety, "preview", preview)
    monkeypatch.setattr(trader, "_place_live_order", lambda *args: {
        "id": "kraken-buy", "status": "closed", "filled": 0.1,
    })
    event = trader._buy("BTC/USD", signal(price=100))
    assert preview_calls == [(0.1, {"fit_to_available": True})]
    assert event.executed is False
    assert "awaits reconciliation" in event.reason
    assert trader.portfolio.open_position_for("BTC/USD").quantity == paper_quantity


def test_limited_live_sell_uses_verified_fill_not_paper_position(monkeypatch, tmp_path):
    trader = AutomatedKrakenTrader()
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    ledger.begin_live_order("session", "ca-buy", "BTC/USD", "buy", 0.02, 2)
    ledger.update_live_order("ca-buy", "observed", "kraken-buy")
    ledger.record_live_fills("ca-buy", [{
        "trade_id": "trade-1", "exchange_order_id": "kraken-buy",
        "symbol": "BTC/USD", "side": "buy", "quantity": 0.02,
        "price": 100, "fee": 0, "fee_currency": "USD", "timestamp_ms": 1000,
    }])
    trader.live_order_journal = ledger
    trader.set_execution_mode("limited_live")
    seen = []

    def preview(client, symbol, side, quantity, price):
        seen.append(quantity)
        return SimpleNamespace(
            valid=True, quantity=quantity, client_order_id="ca-sell",
            as_dict=lambda: {"valid": True},
        )

    monkeypatch.setattr(trader.execution_safety, "preview", preview)
    monkeypatch.setattr(trader, "_place_live_order", lambda *args: {
        "id": "kraken-sell", "status": "closed", "filled": 0.02,
    })
    event = trader._sell("BTC/USD", signal(action="SELL", price=100))
    assert seen == [0.02]
    assert event.executed is False
    assert ledger.live_positions()[0]["quantity"] == pytest.approx(0.02)
    assert not trader.portfolio.has_open_position_for("BTC/USD")


def test_live_order_boundary_caps_and_counts_attempts(monkeypatch, tmp_path, approved_live_risk):
    class Client:
        def __init__(self):
            self.sent = []
            self.validated = []
            self.reject_validation = False

        def fetch_ticker(self, symbol):
            return {"ask": 100, "bid": 99}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            self.validated.append((symbol, side, amount))
            if self.reject_validation:
                raise RuntimeError("Kraken rejected dry run")
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            return {"total": {"XXBT": 0.25}}

        def create_market_order(self, symbol, side, amount, client_order_id):
            self.sent.append((symbol, side, amount))
            raise TimeoutError("ambiguous submission")

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    client = Client()
    trader = AutomatedKrakenTrader(client=client)
    trader.live_order_journal = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}

    trader.emergency_stop()
    with pytest.raises(RuntimeError, match="emergency stop"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "id-stop")
    trader.resume_trading()

    with pytest.raises(RuntimeError, match="order cap"):
        trader._place_live_order("BTC/USD", "buy", 0.11, "id-1")
    assert client.sent == []

    client.reject_validation = True
    with pytest.raises(RuntimeError, match="rejected dry run"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "id-reject")
    assert client.sent == []
    assert trader.live_order_attempts == 0
    client.reject_validation = False

    with pytest.raises(TimeoutError):
        trader._place_live_order("BTC/USD", "buy", 0.05, "id-2")
    assert trader.live_order_attempts == 1
    assert len(client.sent) == 1
    assert len(client.validated) == 2
    assert trader.live_order_journal.live_order_intents()[0]["status"] == "uncertain"
    assert trader.live_order_journal.live_order_intents()[0]["base_balance_before"] == 0.25
    assert [event["event_type"] for event in trader.live_order_journal.live_execution_events()] == [
        "validated", "intent_recorded", "submission_started", "submission_uncertain",
    ]

    with pytest.raises(RuntimeError, match="reconcile"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "id-3")
    assert len(client.sent) == 1

    restarted = AutomatedKrakenTrader(client=client)
    restarted.live_order_journal = trader.live_order_journal
    restarted.set_execution_mode("limited_live")
    restarted.live_symbol_allowlist = {"BTC/USD"}
    with pytest.raises(RuntimeError, match="reconciled"):
        restarted._place_live_order("BTC/USD", "buy", 0.05, "id-restart")
    assert len(client.sent) == 1


def test_missing_balance_blocks_live_submission_before_intent(monkeypatch, tmp_path):
    class Client:
        def fetch_ticker(self, symbol):
            return {"ask": 100}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            raise TimeoutError("Kraken balance unavailable")

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("A balance failure must prevent submission.")

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    trader = AutomatedKrakenTrader(client=Client())
    trader.live_order_journal = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}

    with pytest.raises(RuntimeError, match="risk snapshot is unavailable"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "ca-no-balance")
    assert trader.live_order_journal.live_order_intents() == []
    assert trader.live_order_attempts == 0
    assert trader.live_order_journal.live_risk_decisions()[0]["allowed"] == 0


@pytest.mark.parametrize(
    "status,filled,client_id,expected_observed",
    [
        ("closed", 0.05, "ca-fill", True),
        ("open", 0.01, "ca-fill", False),
        ("closed", 0.01, "ca-fill", False),
        ("closed", 0.05, "other-id", False),
    ],
)
def test_live_submission_requires_fresh_matching_full_fill(
    monkeypatch, tmp_path, status, filled, client_id, expected_observed,
    approved_live_risk,
):
    class Client:
        lookups = 0
        submissions = 0

        def fetch_ticker(self, symbol):
            return {"ask": 100}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            return {"total": {"BTC": 0}}

        def create_market_order(self, *args, **kwargs):
            self.submissions += 1
            return {"id": "kraken-1", "status": "closed", "filled": 0.05}

        def fetch_order(self, order_id, symbol):
            self.lookups += 1
            return {
                "id": order_id, "symbol": symbol, "side": "buy",
                "clientOrderId": client_id, "amount": 0.05,
                "status": status, "filled": filled,
            }

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    client = Client()
    trader = AutomatedKrakenTrader(client=client)
    trader.live_order_journal = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}

    if expected_observed:
        order = trader._place_live_order("BTC/USD", "buy", 0.05, "ca-fill")
        assert order["filled"] == 0.05
    else:
        with pytest.raises(RuntimeError, match="reconcile before retrying"):
            trader._place_live_order("BTC/USD", "buy", 0.05, "ca-fill")
    assert client.submissions == 1
    assert client.lookups == 1
    assert trader.live_order_journal.live_order_intents()[0]["status"] == (
        "observed" if expected_observed else "uncertain"
    )
    event_types = [
        event["event_type"] for event in trader.live_order_journal.live_execution_events()
    ]
    assert event_types[:4] == [
        "validated", "intent_recorded", "submission_started", "acknowledged",
    ]
    assert event_types[-1] == (
        "order_observed" if expected_observed else "submission_uncertain"
    )
    if not expected_observed:
        assert trader.live_submission_uncertain is True
        with pytest.raises(RuntimeError, match="reconcile"):
            trader._place_live_order("BTC/USD", "buy", 0.05, "ca-next")
        assert client.submissions == 1


def test_live_submission_rejects_client_id_without_exchange_id(
    monkeypatch, tmp_path, approved_live_risk,
):
    class Client:
        def fetch_ticker(self, symbol):
            return {"ask": 100}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            return {"total": {"BTC": 0}}

        def create_market_order(self, *args, **kwargs):
            return {"clientOrderId": "ca-only", "status": "closed", "filled": 0.05}

        def fetch_order(self, *args, **kwargs):
            raise AssertionError("A client ID is not a Kraken exchange order ID.")

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    trader = AutomatedKrakenTrader(client=Client())
    trader.live_order_journal = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}
    with pytest.raises(RuntimeError, match="no exchange ID"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "ca-only")
    row = trader.live_order_journal.live_order_intents()[0]
    assert row["status"] == "uncertain"
    assert row["order_id"] == ""

def test_emergency_stop_after_live_dry_run_prevents_submission(monkeypatch, tmp_path):
    class Client:
        def fetch_ticker(self, symbol):
            return {"ask": 100}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            trader.emergency_stop()

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("Emergency stop must prevent submission.")

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    trader = AutomatedKrakenTrader(client=Client())
    trader.live_order_journal = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}
    with pytest.raises(RuntimeError, match="emergency stop"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "id-stop")
    assert trader.live_order_attempts == 0


def test_incomplete_live_order_response_stays_uncertain(
    monkeypatch, tmp_path, approved_live_risk,
):
    class Client:
        def fetch_ticker(self, symbol):
            return {"ask": 100}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            return {"total": {"BTC": 0}}

        def create_market_order(self, *args, **kwargs):
            return {"status": "open"}

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    trader = AutomatedKrakenTrader(client=Client())
    trader.live_order_journal = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}
    with pytest.raises(RuntimeError, match="reconcile before retrying"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "ca-incomplete")
    assert trader.live_order_journal.live_order_intents()[0]["status"] == "uncertain"


def test_telemetry_write_failure_before_submission_keeps_live_locked(
    monkeypatch, tmp_path, approved_live_risk,
):
    class Client:
        def fetch_ticker(self, symbol):
            return {"ask": 100}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            return {"total": {"BTC": 0}}

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("Telemetry failure must prevent submission.")

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    trader = AutomatedKrakenTrader(client=Client())
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.live_order_journal = ledger
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}

    def fail_write(*args, **kwargs):
        raise RuntimeError("telemetry unavailable")

    monkeypatch.setattr(ledger, "record_live_execution_event", fail_write)
    with pytest.raises(RuntimeError, match="telemetry unavailable"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "ca-telemetry-fail")
    assert trader.live_order_attempts == 0
    assert ledger.live_order_intents()[0]["status"] == "pending"
    assert ledger.live_order_block_reason("new-session", 2)


def test_risk_audit_failure_prevents_live_submission(
    monkeypatch, tmp_path, approved_live_risk,
):
    class Client:
        def fetch_ticker(self, symbol):
            return {"ask": 100}

        def fetch_open_orders(self, symbol):
            return []

        def validate_market_order(self, symbol, side, amount):
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            return {"total": {"BTC": 0}}

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("Risk audit failure must prevent submission.")

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    trader = AutomatedKrakenTrader(client=Client())
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.live_order_journal = ledger
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}
    def fail_audit(*args):
        raise RuntimeError("risk audit unavailable")

    monkeypatch.setattr(ledger, "record_live_risk_decision", fail_audit)
    with pytest.raises(RuntimeError, match="risk audit unavailable"):
        trader._place_live_order("BTC/USD", "buy", 0.05, "ca-audit-fail")
    assert ledger.live_order_intents() == []
    assert trader.live_order_attempts == 0


def test_real_live_risk_gate_blocks_without_verified_history(monkeypatch, tmp_path):
    class Client:
        def fetch_ticker(self, symbol):
            return {"ask": 100, "bid": 99}

        def fetch_open_orders(self, symbol=None):
            return []

        def validate_market_order(self, symbol, side, amount):
            return {"result": {"descr": {"order": "validated"}}}

        def fetch_balance(self):
            return {"total": {"USD": 100, "BTC": 0},
                    "free": {"USD": 100, "BTC": 0}}

        def create_market_order(self, *args, **kwargs):
            raise AssertionError("Unavailable loss history must prevent submission.")

    monkeypatch.setattr(trader_module, "ALLOW_LIVE_TRADING", True)
    trader = AutomatedKrakenTrader(client=Client())
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trader.live_order_journal = ledger
    trader.set_execution_mode("limited_live")
    trader.live_symbol_allowlist = {"BTC/USD"}

    with pytest.raises(RuntimeError, match="baselines are unavailable"):
        trader._place_live_order("BTC/USD", "buy", 0.005, "ca-no-history")
    assert ledger.live_order_intents() == []
    assert ledger.live_risk_decisions()[0]["allowed"] == 0
    assert trader.live_order_attempts == 0
