import pytest

from accounting.ledger import InvestmentLedger


def make_intent(ledger, client_id, order_id, side, quantity):
    ledger.begin_live_order("session-a", client_id, "BTC/USD", side, quantity, 10)
    ledger.update_live_order(client_id, "observed", order_id)


def fill(trade_id, order_id, side, quantity, price, fee, fee_currency, timestamp):
    return {
        "trade_id": trade_id, "exchange_order_id": order_id,
        "symbol": "BTC/USD", "side": side, "quantity": quantity,
        "price": price, "fee": fee, "fee_currency": fee_currency,
        "timestamp_ms": timestamp,
    }


def test_live_fills_are_idempotent_and_survive_restart(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = InvestmentLedger(path)
    make_intent(ledger, "ca-buy", "kraken-buy", "buy", 0.1)
    first = fill("trade-1", "kraken-buy", "buy", 0.1, 100, 0.1, "USD", 1000)

    assert ledger.record_live_fills("ca-buy", [first]) == 1
    assert ledger.record_live_fills("ca-buy", [first]) == 0
    reopened = InvestmentLedger(path)
    assert len(reopened.live_fills()) == 1
    position = reopened.live_positions()[0]
    assert position["quantity"] == pytest.approx(0.1)
    assert position["cost_basis"] == pytest.approx(10.1)
    assert position["average_entry_price"] == pytest.approx(101)
    assert position["realized_pnl"] == 0
    assert position["quote_fees"] == pytest.approx(0.1)


def test_base_fee_and_sell_reduction_use_owned_quantity(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    make_intent(ledger, "ca-buy", "kraken-buy", "buy", 0.1)
    ledger.record_live_fills("ca-buy", [
        fill("trade-1", "kraken-buy", "buy", 0.1, 100, 0.001, "BTC", 1000)
    ])
    make_intent(ledger, "ca-sell", "kraken-sell", "sell", 0.04)
    ledger.record_live_fills("ca-sell", [
        fill("trade-2", "kraken-sell", "sell", 0.04, 120, 0.1, "USD", 2000)
    ])
    position = ledger.live_positions()[0]
    assert position["quantity"] == pytest.approx(0.059)
    assert position["cost_basis"] == pytest.approx(10 * 0.059 / 0.099)
    assert position["realized_pnl"] == pytest.approx(4.7 - 10 * 0.04 / 0.099)
    assert position["base_fees"] == pytest.approx(0.001)
    assert position["quote_fees"] == pytest.approx(0.1)


def test_fills_cannot_exceed_journaled_order_quantity(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    make_intent(ledger, "ca-buy", "kraken-buy", "buy", 0.1)
    with pytest.raises(ValueError, match="exceed the journaled"):
        ledger.record_live_fills("ca-buy", [
            fill("trade-1", "kraken-buy", "buy", 0.06, 100, 0, "USD", 1000),
            fill("trade-2", "kraken-buy", "buy", 0.06, 100, 0, "USD", 2000),
        ])
    assert ledger.live_fills() == []


def test_oversell_and_conflicting_duplicate_roll_back(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    make_intent(ledger, "ca-buy", "kraken-buy", "buy", 0.02)
    ledger.record_live_fills("ca-buy", [
        fill("trade-1", "kraken-buy", "buy", 0.02, 100, 0, "USD", 1000)
    ])
    make_intent(ledger, "ca-sell", "kraken-sell", "sell", 0.03)
    with pytest.raises(ValueError, match="exceeds Circuit Alpha-owned"):
        ledger.record_live_fills("ca-sell", [
            fill("trade-2", "kraken-sell", "sell", 0.03, 120, 0, "USD", 2000)
        ])
    assert len(ledger.live_fills()) == 1
    with pytest.raises(ValueError, match="conflicts"):
        ledger.record_live_fills("ca-buy", [
            fill("trade-1", "kraken-buy", "buy", 0.02, 110, 0, "USD", 1000)
        ])
    assert ledger.live_positions()[0]["quantity"] == pytest.approx(0.02)


def test_unrelated_kraken_holding_cannot_be_sold_as_bot_owned(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    make_intent(ledger, "ca-sell", "kraken-sell", "sell", 0.01)
    with pytest.raises(ValueError, match="exceeds Circuit Alpha-owned"):
        ledger.record_live_fills("ca-sell", [
            fill("trade-1", "kraken-sell", "sell", 0.01, 100, 0, "USD", 1000)
        ])
    assert ledger.live_positions() == []


def test_execution_telemetry_is_durable_and_does_not_infer_missing_stages(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = InvestmentLedger(path)
    make_intent(ledger, "ca-buy", "kraken-buy", "buy", 0.1)
    ledger.record_live_execution_event("ca-buy", "validated", 1000, bid=99, ask=100)
    ledger.record_live_execution_event("ca-buy", "intent_recorded", 1010)
    ledger.record_live_execution_event("ca-buy", "submission_started", 1020)
    ledger.record_live_execution_event(
        "ca-buy", "acknowledged", 1050, exchange_order_id="kraken-buy",
    )
    ledger.record_live_fills("ca-buy", [
        fill("trade-1", "kraken-buy", "buy", 0.1, 101, 0.02, "USD", 1100)
    ])
    with pytest.raises(ValueError, match="does not match"):
        ledger.record_live_execution_event(
            "ca-buy", "order_observed", 1060, exchange_order_id="wrong-order",
        )
    with pytest.raises(Exception):
        ledger.record_live_execution_event("ca-buy", "validated", 1000)

    report = InvestmentLedger(path).live_execution_telemetry()[0]
    assert report["validation_to_submit_ms"] == 20
    assert report["submit_to_ack_ms"] == 30
    assert report["submit_to_first_fill_ms"] == 80
    assert report["actual_notional"] == pytest.approx(10.1)
    assert report["fees_by_asset"] == {"USD": 0.02}
    assert report["average_fill_price"] == pytest.approx(101)
    assert "order_observed" not in report["event_times_ms"]

    make_intent(ledger, "ca-empty", "kraken-empty", "buy", 0.1)
    empty = InvestmentLedger(path).live_execution_telemetry()[0]
    assert empty["validation_to_submit_ms"] is None
    assert empty["submit_to_ack_ms"] is None
    assert empty["submit_to_first_fill_ms"] is None
    assert empty["actual_notional"] is None
