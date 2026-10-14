# Live Order Reconciliation

Circuit Alpha records an order intent before a Limited Live submission. The
explicit Kraken check classifies an exchange observation in
`live/order_reconciliation.py` and appends changed observations to
`live_order_reconciliation_events`. It never changes Kraken state.

| State | Meaning |
| --- | --- |
| `OBSERVED` | Matching order is open with zero reported fills. |
| `PARTIALLY_FILLED` | Matching order has a nonzero, incomplete fill. |
| `FILLED` | Matching closed order reports the full requested quantity. |
| `CANCELED` | Matching canceled or expired order reports zero fills. |
| `REJECTED` | Matching rejected order reports zero fills. |
| `UNCERTAIN` | Kraken lookup failed. |
| `UNKNOWN` | No trustworthy order mapping or unsupported response. |

`PENDING` is the local pre-submission journal status. The exchange order ID,
symbol, side, amount, and available client ID must match the intent. A balance
change alone never establishes a fill. The separate fill check queries
order-linked trade IDs; only verified trades with complete price, timestamp,
fee, and asset metadata can become live position data.

The event table is append-only and deduplicates consecutive identical
observations in one SQLite transaction. Network requests happen before the
transaction. A missing exchange ID remains `UNKNOWN`; the current app does not
claim that a paginated open/closed order listing proves absence of an order.

The durable intent lock remains authoritative. Fill ingestion does not unlock
filled or partially filled orders or enable live trading. A zero-fill
cancellation still requires the explicit review workflow and fresh Kraken
query. See [live position accounting](LIVE_POSITION_ACCOUNTING.md).
