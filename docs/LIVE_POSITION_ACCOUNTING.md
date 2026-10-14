# Live Position Accounting

Circuit Alpha records Kraken trade IDs only after an explicit order-linked
reconciliation verifies the fill amount. `live_fills` is a separate durable
ledger from paper trades and the Kraken account balance. A repeated trade ID
with identical details is a no-op; changed details, mismatched order data,
fills above the journaled order quantity, or a sell above bot-owned quantity
roll back the entire ingestion transaction.

`live_positions` is reconstructed from recorded fills on every read. It shows
remaining base-asset quantity, quote-asset cost basis, average entry price,
realized PnL denominated in the quote asset, and fees separated into base and
quote units. Buy fees in the base asset reduce acquired quantity; quote fees
increase cost basis. Sell fees in the base asset increase removed quantity;
quote fees reduce proceeds. These are accounting values, not mark-to-market
portfolio value or tax-lot accounting.

Existing Kraken holdings, deposits, transfers, and trades outside Circuit
Alpha's journal are **not** bot-owned positions. Missing trade metadata or a
conflict leaves fill ingestion blocked and visible in the reconciliation
report. The current Limited Live lock still requires explicit review and
does not use this ledger to grant permission for another order. No automatic
backfill or live order submission occurs during position reconstruction.
