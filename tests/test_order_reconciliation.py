import pytest

from accounting.ledger import InvestmentLedger
from live.order_reconciliation import BLOCKING_STATES, classify_order


INTENT = {
    "client_order_id": "ca-1", "order_id": "kraken-1",
    "symbol": "BTC/USD", "side": "buy", "quantity": 0.05,
}


def order(**changes):
    return {
        "id": "kraken-1", "clientOrderId": "ca-1", "symbol": "BTC/USD",
        "side": "buy", "amount": 0.05, "filled": 0,
        "status": "open", "average": None,
        **changes,
    }


@pytest.mark.parametrize("exchange_status,filled,expected", [
    ("open", 0, "OBSERVED"),
    ("open", 0.02, "PARTIALLY_FILLED"),
    ("closed", 0.05, "FILLED"),
    ("closed", 0.02, "PARTIALLY_FILLED"),
    ("canceled", 0, "CANCELED"),
    ("canceled", 0.02, "PARTIALLY_FILLED"),
    ("expired", 0, "CANCELED"),
    ("rejected", 0, "REJECTED"),
    ("mystery", 0, "UNKNOWN"),
])
def test_classifies_order_states(exchange_status, filled, expected):
    result = classify_order(INTENT, order(status=exchange_status, filled=filled))
    assert result.state == expected
    assert result.filled_quantity == (None if expected == "UNKNOWN" else filled)


@pytest.mark.parametrize("changes", [
    {"id": "wrong"}, {"clientOrderId": "wrong"}, {"symbol": "ETH/USD"},
    {"side": "sell"}, {"amount": 0.06}, {"filled": 0.06},
    {"filled": float("nan")}, {"amount": None},
])
def test_mismatched_or_invalid_order_is_unknown(changes):
    assert classify_order(INTENT, order(**changes)).state == "UNKNOWN"


def test_missing_identity_and_network_failure_fail_closed():
    assert classify_order({**INTENT, "order_id": ""}, None).state == "UNKNOWN"
    assert classify_order(INTENT, None, lookup_failed=True).state == "UNCERTAIN"
    assert {"UNKNOWN", "UNCERTAIN", "PARTIALLY_FILLED"} <= BLOCKING_STATES


def test_reconciliation_events_append_changes_and_survive_restart(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = InvestmentLedger(path)
    ledger.begin_live_order("session-a", "ca-1", "BTC/USD", "buy", 0.05, 2)
    ledger.update_live_order("ca-1", "observed", "kraken-1")
    first = classify_order(INTENT, order()).as_dict()
    second = classify_order(INTENT, order(filled=0.02)).as_dict()
    assert ledger.record_live_reconciliation(first) is True
    assert ledger.record_live_reconciliation(first) is False
    assert ledger.record_live_reconciliation(second) is True

    reopened = InvestmentLedger(path)
    events = reopened.live_reconciliation_events("ca-1")
    assert len(events) == 2
    assert events[0]["new_status"] == "PARTIALLY_FILLED"
    assert events[0]["previous_status"] == "OBSERVED"
    assert events[1]["previous_status"] == "OBSERVED"
    assert "prior-session" in reopened.live_order_block_reason("session-b", 2)
