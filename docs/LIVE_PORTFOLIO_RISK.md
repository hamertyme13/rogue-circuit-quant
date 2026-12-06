# Limited Live Portfolio Risk

The final Limited Live submission boundary now evaluates an exchange-derived
snapshot and records the exact decision before creating an order intent. The
decision contains the observed balances, USD bid valuations, bot-owned fill
quantities, thresholds, approved notional, and blocking reasons. It is stored
in `live_risk_decisions`; the latest decisions appear in the Trading Stage.
An unavailable snapshot, failed audit write, stale quote, unpriced asset, or
invalid balance blocks submission. This does not change the $10 order cap or
the two-attempt session cap.
Any account-wide open Kraken order also blocks, including orders on another
market, because its eventual fill could change exposure after the snapshot.

Buys check free USD, fee/slippage-adjusted spending, cash reserve, aggregate
and per-asset exposure, and open position count. Sells require both a verified
Circuit Alpha-owned live fill and sufficient free Kraken asset balance. Paper
positions do not establish live ownership, size a live buy, or get updated by
an order response; confirmed fills enter the live ledger only through explicit
reconciliation.

Daily-loss and drawdown limits are intentionally **not** inferred from the
current balance. Deposits, withdrawals, transfers, and non-bot trades can
change account equity. A verified, cash-flow-adjusted historical baseline is
not yet available, so these metrics remain unavailable and every Limited Live
risk decision is blocked. This is an explicit remaining prerequisite to any
controlled live experiment, not a setting to bypass. Kraken can still be
managed directly outside Circuit Alpha.
If the separate sampled 24-hour equity report has complete coverage and shows
a loss or drawdown over a configured limit, readiness and the final risk
decision add an explicit stop. A clean sample never fills in missing verified
metrics or permits an order; gaps and stale observations cannot be treated as
evidence that no loss occurred.

The Trading Stage's **Check Live Readiness** button makes an explicit read-only
account check. It inspects API permissions, fetches account balances and
account-wide open orders, values holdings with fresh USD quotes, and re-reads
balances to detect changes during the check. It reports unavailable checks as
blockers. It does not record a risk baseline, validate an order, submit an
order, change execution mode, or unlock Limited Live. A stable pair of reads
is not an atomic Kraken account snapshot.

## Verified Baseline Acceptance

The current sampled equity history is advisory, even when its 24-hour coverage
report is complete. Before any code can set `risk_authoritative=True`, a
separate verifier must demonstrate all of the following with replayable tests:

- Account balances, prices, and ledger events are reconciled to a defined
  observation boundary; concurrent deposits, withdrawals, trades, and open
  orders cannot silently change the computed equity.
- Every account flow affecting the period is classified and valued in USD.
  Unsupported or missing events invalidate the baseline, rather than being
  treated as zero flow.
- The daily starting equity and peak equity follow a documented loss/drawdown
  policy. Missing observations and intrahour price moves cannot silently
  lower the reported maximum drawdown.
- A fresh order-time risk read independently rechecks the baseline and fails
  closed on stale, inconsistent, or incomplete evidence.

Until those properties are implemented and independently exercised, no UI
setting, checkpoint count, or deployment flag may unlock Limited Live.
