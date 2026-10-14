# Live Execution Telemetry

Limited Live attempts append one durable event per stage: Kraken validation,
intent recording, submission start, exchange acknowledgment, confirmed order
observation, or uncertain submission. The event log stores event time in UTC
epoch milliseconds, the validation-time bid/ask when available, and the known
exchange order ID. It contains no API credentials or raw exchange payloads.

The Trading Stage panel shows validation-to-submit and submit-to-ack timing
for the latest attempt. The API's `live_execution_telemetry` additionally
reports first/final Kraken-confirmed fill times, submit-to-first-fill timing,
filled quantity, actual notional, average fill price, and fees by asset.
Unknown stages remain `null`; a negative duration caused by clock differences
is also unavailable. These are execution measurements, not return or profit
statistics. In particular, the current path does not provide a trustworthy
signal timestamp, preview timestamp, model version, or strategy attribution
for every live attempt, so those fields are not invented.

Telemetry is written only after the durable intent exists. A write failure
before exchange submission stops the attempt and leaves the intent locked.
An ambiguous submission is still journaled as `uncertain`; telemetry does not
resolve or unlock it. Reconciliation and fill accounting remain separate
explicit workflows. No live mode or order cap is changed by this feature.
