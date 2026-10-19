# Strategy Promotion Registry

Each Momentum configuration has a SHA-256 identity derived from its strategy
name, model version, and canonical parameter values. A parameter or model
revision creates a different identity. Circuit Alpha registers configurations
observed in a trading cycle at **Research** and never promotes them because
they ranked highly in an optimizer run.

New Shadow observations carry that identity. Older observations remain
unversioned; they are not attributed retroactively. Per-market candidate
checks count only resolved Shadow observations for the current configuration.
The command center shows registered versions, stage, and attributed resolved
Shadow sample count. Paper performance, Shadow results, and live positions
remain separate.

New browser paper positions carry the strategy version that opened them. The
version survives paper-runtime restart and remains attached when the position
closes, even if the current optimizer later selects different parameters.
Closed paper trade rows and per-version realized PnL are shown in Trading
Records. Older unversioned rows stay unassigned; manual rows never count as
versioned paper evidence. These figures are evidence only: they do not account
for every open-position mark-to-market move or qualify a version for Paper
promotion.

Stage changes are append-only. Explicit Research-to-Backtested review requires
structured backtest provenance and metrics. Backtested-to-Out-of-Sample review
requires at least three distinct stored walk-forward reports for one market:
every fold must evaluate the exact version, test windows cannot overlap, their
combined span must reach seven days, at least ten closed test trades are
required, aggregate test return must be positive, and no fold may exceed 10%
drawdown. The reviewer supplies a reason and report IDs; optimizer ranking and
new reports never promote a version automatically. This is a research milestone,
not a guarantee of future profit. Suspension remains possible. Paper, Shadow,
and Limited Live promotions are still unavailable; no browser promotion control
is exposed.

After separately recording a reviewed Backtested event, an operator can run
`python -m scripts.review_out_of_sample --version-hash HASH --report-id ID1
--report-id ID2 --report-id ID3 --reason "review notes" --confirm-review`.
The command checks the stored reports again inside the ledger transaction; it
does not call Kraken or enable another stage.

## Walk-Forward Diagnostics

Trading Records offers an explicit, per-market Walk-Forward Diagnostics run.
It fetches public 5-minute OHLC data and discards Kraken's final, still-open
candle. The validator uses the latest 240 closed bars: 120 training bars and
60 unseen test bars in the first fold, then 180 training bars and a disjoint
60-bar test in the second. Each fold selects a strategy using only its training
prefix. Test metrics include mark-to-market equity and paper exits at the fold
boundary. Gaps, duplicate timestamps, invalid prices, or insufficient history
fail the run without saving a report.

Reports store fold metrics, exact strategy identities, data and configuration
hashes, and an explicit inconclusive status when a fold has no test trades.
Identical reruns are idempotent; changed optimizer settings produce a different
configuration hash. A result labeled EVALUATED is diagnostic, not a profit
claim or promotion qualification: this is only about 20 hours of 5-minute
history, with no broad regime coverage. Reports alone never change strategy
stage, enable Limited Live, or place an order. See Kraken's
[OHLC documentation](https://docs.kraken.com/api-reference/market-data/get-ohlc-data)
for the incomplete last-candle rule.

Limited Live readiness requires a reviewed current strategy version in addition
to the existing market candidate gate. No version can reach the Limited Live
candidate stage yet;
the separate missing daily-loss/drawdown baseline and all other live locks
remain in force. No real order is placed by this registry.
