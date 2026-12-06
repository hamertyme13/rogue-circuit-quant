# Strategy Promotion Registry

Each Momentum configuration has a SHA-256 identity derived from its strategy
name, model version, and canonical parameter values. A parameter or model
revision creates a different identity. Circuit Alpha registers configurations
observed in a trading cycle at **Research** and never promotes them because
they ranked highly in an optimizer run.

New Shadow observations carry that identity. Older observations remain
unversioned; they are not attributed retroactively. Per-market candidate
checks count only resolved Shadow observations for the current configuration.
The global Shadow readiness gate applies the same current-version filter across
selected markets. Resolved observations from older preview formats, retired
strategies, or markets without an active strategy remain visible as excluded
history; they do not satisfy the sample or profitability thresholds.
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
not a guarantee of future profit. Suspension remains possible. An explicit
Out-of-Sample-to-Limited Live Candidate review now requires the most recent
resolved Kraken-preview Shadow observations for the same version and market,
all created after the Out-of-Sample review. The ledger recomputes sample count,
valid rate, profitable rate, and average return inside the promotion
transaction. Selected or older observations cannot substitute for the latest
window. No browser promotion control is exposed.

After separately recording a reviewed Backtested event, an operator can run
`python -m scripts.review_out_of_sample --version-hash HASH --report-id ID1
--report-id ID2 --report-id ID3 --reason "review notes" --confirm-review`.
The command checks the stored reports again inside the ledger transaction; it
does not call Kraken or enable another stage.

After Out-of-Sample review and fresh Shadow evidence, an operator can run
`python -m scripts.review_live_candidate --version-hash HASH --symbol BTC/USD
--reason "review notes" --confirm-review`. This records a candidate review,
not a live order or a mode change. The dynamic market-health and candidate
checks still run at readiness time using only paper and Shadow outcomes
attributed to the active configuration for each selected market. The broader
market-research view may still show historical outcomes from older versions.
Account-risk baselines and all other live
locks remain independent.

## Walk-Forward Diagnostics

For an offline cost comparison, run
`python -m scripts.compare_research_costs ETH/USD --csv candles.csv`.
Provide at least 240 consecutive closed five-minute candles in ascending order,
with `timestamp` (ISO 8601 UTC) and `close` columns. The CSV must describe the
requested market and must not include a still-open candle. The command prints
both reports without writing to the ledger or calling Kraken.

For a three-strategy benchmark, run
`python -m scripts.compare_research_strategies BTC/USD --csv data/historical/BTC_USD/5m.csv`.
It needs at least 620 closed bars and also uses `high`, `low`, and `volume`.
Momentum is tuned on each training prefix; mean reversion and breakout use
fixed defaults. The scorecard reports inconclusive windows separately and
averages returns only across evaluated windows, so compare coverage as well
as return. This command does not record promotion evidence.
The research-only SelectiveBreakout variant uses a 30-bar lookback and 1.8x
volume confirmation. Compare its closed trades and evaluated coverage with
standard breakout. Turnover sums both sides' simulated fill notionals,
divided by starting capital, and its scorecard mean uses evaluated windows.
The scorecard includes cash (zero return) and full-capital buy-and-hold,
reset independently each test window and charged the configured fees and
slippage on entry and exit. Buy-and-hold is not exposure-matched to the bot.
The benchmark also scales the buy-and-hold return by each strategy's
time-weighted entry notional as a fraction of starting capital. This is a
retrospective exposure proxy, not a tradable benchmark or a match for trade
timing, turnover, mark-to-market exposure, or risk. Only evaluated windows
contribute to the mean paired excess return.
Repeat `--before ISO_UTC_TIMESTAMP` to compare distinct periods from a longer
CSV. Cutoffs exclude candles at or after the timestamp. The output lists actual
test dates, and overlapping test periods are rejected before replay. Two
adjacent comparison periods require at least 1,120 consecutive bars.
Repeat `--csv` to compare separate archives. By default the benchmark uses
one cutoff at the end of each archive; duplicate timestamps are rejected
and gaps inside a requested replay window are not filled.
Extract the desired pair's five-minute CSV from a Kraken historical OHLCVT
archive and pass `--kraken-ohlcvt` for the headerless Unix-seconds format.
Declare `--holdout-start 2026-09-01T00:00:00Z --partition research` during
exploration. After freezing the strategy and costs, use the same boundary with
`--partition holdout` for a separate replay. Each partition needs its own
contiguous training and test candles. This split does not enforce a freeze
across invocations; repeated holdout tuning invalidates the holdout.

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
to the existing market candidate gate. Candidate review does not assert future
profitability; the missing authoritative daily-loss/drawdown baseline and all
other live locks remain in force. No real order is placed by this registry.
