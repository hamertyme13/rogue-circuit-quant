"""Deterministic classification of Kraken order observations."""

from dataclasses import asdict, dataclass
from math import isfinite


BLOCKING_STATES = frozenset({
    "PENDING", "PARTIALLY_FILLED", "UNCERTAIN", "UNKNOWN", "OBSERVED",
})
TERMINAL_STATES = frozenset({"FILLED", "CANCELED", "REJECTED"})


@dataclass(frozen=True)
class OrderReconciliation:
    client_order_id: str
    exchange_order_id: str
    state: str
    exchange_status: str
    filled_quantity: float | None
    remaining_quantity: float | None
    average_fill_price: float | None
    reason: str

    def as_dict(self) -> dict:
        return asdict(self)


def classify_order(intent, order: dict | None, lookup_failed: bool = False) -> OrderReconciliation:
    client_id = intent["client_order_id"]
    order_id = intent["order_id"]

    def result(state, reason, status="", filled=None, remaining=None, average=None):
        return OrderReconciliation(
            client_id, order_id, state, status, filled, remaining, average, reason,
        )

    if lookup_failed:
        return result("UNCERTAIN", "Kraken order lookup failed.")
    if not order_id:
        return result("UNKNOWN", "No exchange order ID is recorded.")
    if not isinstance(order, dict):
        return result("UNKNOWN", "Kraken returned no order details.")

    status = str(order.get("status") or "").lower()
    client_match = order.get("clientOrderId") in (None, client_id)
    try:
        amount = float(order["amount"])
        filled = float(order["filled"])
        requested = float(intent["quantity"])
        average = order.get("average")
        average = float(average) if average is not None else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return result("UNKNOWN", "Kraken order quantity is incomplete.", status)

    if not (
        order.get("id") == order_id
        and order.get("symbol") == intent["symbol"]
        and order.get("side") == intent["side"]
        and client_match
        and isfinite(amount) and isfinite(filled) and isfinite(requested)
        and requested > 0 and abs(amount - requested) < 1e-8
        and -1e-8 <= filled <= requested + 1e-8
        and (average is None or (isfinite(average) and average > 0))
    ):
        return result("UNKNOWN", "Kraken order does not match the local intent.", status)

    remaining = max(0.0, requested - filled)
    if status in {"open", "pending"}:
        state = "PARTIALLY_FILLED" if filled > 0 else "OBSERVED"
    elif status == "closed":
        state = "FILLED" if remaining < 1e-8 else "PARTIALLY_FILLED"
    elif status in {"canceled", "expired"}:
        state = "CANCELED" if filled == 0 else "PARTIALLY_FILLED"
    elif status == "rejected" and filled == 0:
        state = "REJECTED"
    else:
        return result("UNKNOWN", "Kraken order status is unsupported.", status)
    return result(state, "Kraken order state observed.", status, filled, remaining, average)
