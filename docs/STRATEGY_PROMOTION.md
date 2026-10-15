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

Stage changes are append-only. This sprint permits only explicit
Research-to-Backtested recording with structured backtest provenance and
metrics, or suspension. It does not expose a browser promotion control or
permit Out-of-Sample, Paper, Shadow, or Limited Live promotion. Backtested is a
record of reviewed evidence, not proof of future profit.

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
history, with no broad regime coverage. Reports never change strategy stage,
enable Limited Live, or place an order. See Kraken's
[OHLC documentation](https://docs.kraken.com/api-reference/market-data/get-ohlc-data)
for the incomplete last-candle rule.

Limited Live readiness requires a reviewed current strategy version in addition
to the existing market candidate gate. No version can reach that stage yet;
the separate missing daily-loss/drawdown baseline and all other live locks
remain in force. No real order is placed by this registry.
