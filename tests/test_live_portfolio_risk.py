import json
from time import time_ns

import pytest

from accounting.ledger import InvestmentLedger
from risk.live_portfolio import LivePortfolioRiskEngine


class Client:
    def __init__(self, tickers, open_orders=None):
        self.tickers = tickers
        self.open_orders = open_orders or []

    def fetch_ticker(self, symbol):
        return self.tickers[symbol]

    def fetch_open_orders(self):
        return self.open_orders


def test_live_buy_requires_verified_history_and_respects_exchange_exposure(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    engine = LivePortfolioRiskEngine()
    balance = {"total": {"USD": 10, "XXBT": 0}, "free": {"USD": 10, "XXBT": 0}}
    snapshot = engine.collect(Client({}), ledger, balance)
    blocked = engine.decide(snapshot, "BTC/USD", "buy", 0.005, 100)
    assert blocked.allowed is False
    assert blocked.approved_notional == 0
    assert "baselines are unavailable" in blocked.reasons[0]

    snapshot["daily_loss_percent"] = 0.0
    snapshot["drawdown_percent"] = 0.0
    assert engine.decide(snapshot, "BTC/USD", "buy", 0.005, 100).allowed is False
    snapshot["risk_authoritative"] = True
    allowed = engine.decide(snapshot, "BTC/USD", "buy", 0.005, 100)
    assert allowed.allowed is True
    assert allowed.approved_notional == pytest.approx(0.5)
    snapshot["daily_loss_percent"] = float("nan")
    assert engine.decide(snapshot, "BTC/USD", "buy", 0.005, 100).allowed is False
    snapshot["daily_loss_percent"] = 0.0
    too_large = engine.decide(snapshot, "BTC/USD", "buy", 0.02, 100)
    assert "Asset exposure limit would be breached." in too_large.reasons


def test_sampled_equity_breach_is_an_extra_stop_not_an_unlock(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    engine = LivePortfolioRiskEngine()
    hour_ms = 3_600_000
    start_ms = time_ns() // 1_000_000 - 24 * hour_ms
    for index in range(25):
        ledger.record_live_equity_check(
            observed_at_ms=start_ms + index * hour_ms,
            equity_usd=100 if index < 24 else 95,
            cash_usd=80,
            coverage_start_ms=start_ms - 1000,
            entries=[],
        )
    snapshot = engine.collect(
        Client({}), ledger,
        {"total": {"USD": 95}, "free": {"USD": 95}},
        now_ms=start_ms + 24 * hour_ms,
    )
    assert snapshot["sampled_equity_risk"]["coverage_complete"] is True
    assert "baselines are unavailable" in " ".join(
        engine.decide(snapshot, "BTC/USD", "buy", 0.005, 100).reasons
    )
    snapshot["daily_loss_percent"] = 0.0
    snapshot["drawdown_percent"] = 0.0
    snapshot["risk_authoritative"] = True
    reasons = engine.decide(snapshot, "BTC/USD", "buy", 0.005, 100).reasons
    assert "Observed 24-hour equity loss reached the daily-loss limit." in reasons
    snapshot["sampled_equity_risk"] = {
        "coverage_complete": True,
        "sampled_daily_loss_percent": 0.0,
        "sampled_drawdown_percent": 12.0,
    }
    reasons = engine.decide(snapshot, "BTC/USD", "buy", 0.005, 100).reasons
    assert "Observed 24-hour equity drawdown reached the drawdown limit." in reasons


def test_live_risk_rejects_stale_or_unpriced_kraken_assets(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    engine = LivePortfolioRiskEngine()
    now = time_ns() // 1_000_000
    balance = {"total": {"USD": 10, "BTC": 0.01},
               "free": {"USD": 10, "BTC": 0.01}}
    with pytest.raises(ValueError, match="stale"):
        engine.collect(Client({"BTC/USD": {"bid": 100, "timestamp": now - 120_000}}),
                       ledger, balance, now_ms=now)
    received = engine.collect(
        Client({"BTC/USD": {"bid": 100, "timestamp": None, "fetched_at_ms": now}}),
        ledger, balance, now_ms=now,
    )
    assert received["equity_usd"] == pytest.approx(11)
    with pytest.raises(ValueError, match="stale"):
        engine.collect(Client({"BTC/USD": {
            "bid": 100, "timestamp": now - 120_000, "fetched_at_ms": now,
        }}), ledger, balance, now_ms=now)
    with pytest.raises(KeyError):
        engine.collect(Client({}), ledger, balance, now_ms=now)
    with pytest.raises(ValueError, match="available balances"):
        engine.collect(Client({}), ledger, {"total": {"USD": 10}}, now_ms=now)
    with pytest.raises(ValueError, match="open orders requiring reconciliation"):
        engine.collect(Client({}, open_orders=[{"id": "other-market"}]), ledger,
                       balance, now_ms=now)


def test_equity_checkpoint_balance_recheck_uses_normalized_totals_and_free(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    engine = LivePortfolioRiskEngine()
    balance = {
        "total": {"USD": 10, "XXBT": 0.01},
        "free": {"USD": 9, "XXBT": 0.01},
    }
    now = time_ns() // 1_000_000
    snapshot = engine.collect(
        Client({"BTC/USD": {"bid": 100, "timestamp": now}}),
        ledger, balance, now_ms=now,
    )
    engine.assert_balance_unchanged(snapshot, {
        "total": {"ZUSD": 10, "BTC": 0.01},
        "free": {"ZUSD": 9, "BTC": 0.01},
    })
    for changed in (
        {"total": {"USD": 11, "BTC": 0.01}, "free": {"USD": 9, "BTC": 0.01}},
        {"total": {"USD": 10, "BTC": 0.01}, "free": {"USD": 8, "BTC": 0.01}},
        {"total": {"USD": 10}, "free": {"USD": 9}},
    ):
        with pytest.raises(ValueError, match="changed"):
            engine.assert_balance_unchanged(snapshot, changed)
    with pytest.raises(ValueError, match="unavailable"):
        engine.assert_balance_unchanged(snapshot, {})


def test_live_sell_requires_bot_owned_fill_and_free_balance(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    ledger.begin_live_order("session", "ca-buy", "BTC/USD", "buy", 0.02, 2)
    ledger.update_live_order("ca-buy", "observed", "kraken-buy")
    ledger.record_live_fills("ca-buy", [{
        "trade_id": "trade-1", "exchange_order_id": "kraken-buy",
        "symbol": "BTC/USD", "side": "buy", "quantity": 0.02,
        "price": 100, "fee": 0, "fee_currency": "USD", "timestamp_ms": 1000,
    }])
    engine = LivePortfolioRiskEngine()
    now = time_ns() // 1_000_000
    client = Client({"BTC/USD": {"bid": 100, "timestamp": now}})
    balance = {"total": {"USD": 100, "BTC": 0.02},
               "free": {"USD": 100, "BTC": 0.005}}
    snapshot = engine.collect(client, ledger, balance, now_ms=now)
    snapshot["daily_loss_percent"] = 0.0
    snapshot["drawdown_percent"] = 0.0
    snapshot["risk_authoritative"] = True
    decision = engine.decide(snapshot, "BTC/USD", "sell", 0.01, 100)
    assert decision.allowed is False
    assert "available asset balance" in " ".join(decision.reasons)
    snapshot["free_by_asset"]["BTC"] = 0.02
    assert engine.decide(snapshot, "BTC/USD", "sell", 0.01, 100).allowed is True
    assert engine.decide(snapshot, "BTC/USD", "sell", 0.03, 100).allowed is False


def test_risk_decision_audit_is_immutable_across_restart(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = InvestmentLedger(path)
    decision = LivePortfolioRiskEngine().decide({
        "equity_usd": 10, "cash_usd": 10, "free_cash_usd": 10,
        "portfolio_exposure_usd": 0, "exposure_by_asset_usd": {},
        "open_positions": 0, "bot_positions": {}, "free_by_asset": {},
        "daily_loss_percent": None, "drawdown_percent": None,
    }, "BTC/USD", "buy", 0.005, 100)
    ledger.record_live_risk_decision("ca-risk", "BTC/USD", "buy", decision.as_dict())
    recorded = InvestmentLedger(path).live_risk_decisions()[0]
    assert recorded["allowed"] == 0
    assert json.loads(recorded["decision_json"])["reasons"] == list(decision.reasons)
    with pytest.raises(Exception):
        ledger.record_live_risk_decision("ca-risk", "BTC/USD", "buy", decision.as_dict())
