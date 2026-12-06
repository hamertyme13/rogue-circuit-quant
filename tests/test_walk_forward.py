import math

import pandas as pd
import pytest

from accounting.ledger import InvestmentLedger
from backtesting.engine import BacktestEngine
from models.constants import BUY
from models.signal import Signal
from optimization.result import OptimizationResult
from risk.portfolio import Portfolio
from validation.walk_forward import WalkForwardValidator


def candles(count=300):
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=count, freq="5min"),
        "close": [100 + 8 * math.sin(index / 5) for index in range(count)],
    })


class RecordingOptimizer:
    def __init__(self):
        self.windows = []

    def optimize(self, frame):
        self.windows.append((len(frame), frame.iloc[-1]["timestamp"]))
        return [OptimizationResult(
            fast_ema=10, slow_ema=30, rsi_period=10,
            buy_rsi=55, sell_rsi=45, trades=5,
            win_rate=0.5, net_profit=1.0, drawdown=0.1,
        )]


def test_walk_forward_trains_only_on_chronological_prefixes():
    optimizer = RecordingOptimizer()
    report = WalkForwardValidator(optimizer=optimizer).evaluate("BTC/USD", candles())
    assert [length for length, _ in optimizer.windows] == [120, 180]
    assert all(row["train_end"] < row["test_start"] for row in report["folds"])
    assert report["candle_count"] == 240
    assert report["promotion_eligible"] is False
    assert all(row["version_hash"] == row["identity"]["version_hash"] for row in report["folds"])


def test_walk_forward_rejects_gaps_duplicates_and_short_data():
    validator = WalkForwardValidator(optimizer=RecordingOptimizer())
    with pytest.raises(ValueError, match="closed candles"):
        validator.evaluate("BTC/USD", candles(239))
    frame = candles(240)
    frame.loc[80, "timestamp"] = frame.loc[79, "timestamp"]
    with pytest.raises(ValueError, match="gaps, duplicates"):
        validator.evaluate("BTC/USD", frame)
    frame = candles(240)
    frame.loc[80, "close"] = float("nan")
    with pytest.raises(ValueError, match="invalid prices"):
        validator.evaluate("BTC/USD", frame)


def test_cost_comparison_uses_same_candles_and_distinct_configurations(monkeypatch):
    from scripts import compare_research_costs

    monkeypatch.setattr(
        compare_research_costs, "WalkForwardValidator",
        lambda **kwargs: WalkForwardValidator(optimizer=RecordingOptimizer(), **kwargs),
    )
    reports = compare_research_costs.compare("ETH/USD", candles())
    baseline, configured = reports["baseline"], reports["configured_costs"]
    assert baseline["data_hash"] == configured["data_hash"]
    assert baseline["configuration_hash"] != configured["configuration_hash"]
    assert not baseline["promotion_eligible"] and not configured["promotion_eligible"]


def test_cost_comparison_csv_uses_no_exchange(tmp_path, monkeypatch, capsys):
    import json
    import sys
    from scripts import compare_research_costs as cli

    path = tmp_path / "candles.csv"
    candles(240).to_csv(path, index=False)
    monkeypatch.setattr(sys, "argv", ["compare", "ETH/USD", "--csv", str(path)])

    def reject_exchange(*args, **kwargs):
        pytest.fail("Offline mode must not construct an exchange")

    monkeypatch.setattr(cli.ccxt, "kraken", reject_exchange)
    monkeypatch.setattr(
        cli, "WalkForwardValidator",
        lambda **kwargs: WalkForwardValidator(optimizer=RecordingOptimizer(), **kwargs),
    )
    cli.main()
    result = json.loads(capsys.readouterr().out)
    assert result["baseline"]["candle_count"] == 240
    assert result["baseline"]["data_hash"] == result["configured_costs"]["data_hash"]


def test_strategy_benchmarks_share_momentum_test_windows():
    from scripts.compare_research_strategies import compare

    frame = candles(240)
    frame = frame.assign(high=frame.close + 1, low=frame.close - 1, volume=10)
    report = compare("ETH/USD", frame, WalkForwardValidator(optimizer=RecordingOptimizer()))
    folds = report["momentum_train_tuned"]["folds"]
    assert report["variant_parameters"]["SelectiveBreakout"] == {
        "lookback": 30, "volume_multiplier": 1.8,
    }
    for results in report["fixed_defaults"].values():
        assert [(r["test_start"], r["test_end"]) for r in results] == [
            (r["test_start"], r["test_end"]) for r in folds
        ]


def test_strategy_scorecard_does_not_treat_no_trades_as_flat_performance():
    import json
    import numpy as np
    from scripts.compare_research_strategies import summarize

    pending = {"status": "INCONCLUSIVE_NO_TEST_TRADES", "return_fraction": 0}
    loss = {"status": "EVALUATED", "return_fraction": np.float64(-0.01), "closed_trades": 2}
    result = summarize([pending, loss])
    json.dumps(result, allow_nan=False)
    assert result["inconclusive_windows"] == 1
    assert result["flat_windows"] == 0
    assert result["losing_windows"] == 1
    assert result["mean_evaluated_return_fraction"] == -0.01
    assert summarize([pending])["mean_evaluated_return_fraction"] is None


def test_period_comparison_rejects_overlap_and_reports_actual_dates(monkeypatch):
    from scripts import compare_research_strategies as bench

    frame = candles(361)
    validator = WalkForwardValidator(optimizer=RecordingOptimizer())
    calls = []
    monkeypatch.setattr(bench, "compare", lambda symbol, window, validator:
                        calls.append(len(window)) or {})
    periods = bench.compare_periods(
        "ETH/USD", frame, [frame.timestamp[360], frame.timestamp[240]], validator,
    )["periods"]
    assert calls == [240, 240]
    assert periods[0]["test_end"] < periods[1]["test_start"]
    assert periods[0]["test_end"] < periods[0]["before"]
    with pytest.raises(ValueError, match="reuse out-of-sample"):
        bench.compare_periods(
            "ETH/USD", frame, [frame.timestamp[240], frame.timestamp[359]], validator,
        )
    assert calls == [240, 240]


def test_public_strategy_benchmark_drops_open_candle(monkeypatch, capsys, tmp_path):
    import json
    import sys
    from types import SimpleNamespace
    from scripts import compare_research_strategies as bench

    rows = [[0, 100, 101, 99, 100, 1], [300_000, 100, 101, 99, 100, 1]]
    snapshot = tmp_path / "snapshot.csv"
    monkeypatch.setattr(sys, "argv", [
        "bench", "ETH/USD", "--public-kraken", "--save-csv", str(snapshot),
    ])
    monkeypatch.setattr(bench.ccxt, "kraken", lambda _: SimpleNamespace(
        fetch_ohlcv=lambda *args, **kwargs: rows,
    ))
    monkeypatch.setattr(bench, "compare", lambda symbol, frame: {
        "count": len(frame), "last": frame["timestamp"].iloc[-1].isoformat(),
    })
    bench.main()
    assert json.loads(capsys.readouterr().out) == {
        "count": 1, "last": "1970-01-01T00:00:00+00:00",
    }
    assert len(pd.read_csv(snapshot)) == 1
    with pytest.raises(SystemExit) as error:
        bench.main()
    assert error.value.code == 1
    assert len(pd.read_csv(snapshot)) == 1


def test_reference_windows_charge_both_sides_and_evaluate_cash():
    from scripts.compare_research_strategies import reference_windows, summarize

    frame = pd.DataFrame({"close": [900, 100, 100, 900]})
    references = reference_windows(
        frame, [{"test_start": "start", "test_end": "end"}], 1, 2,
        {"taker_fee_rate": 0.008, "slippage_rate": 0.002},
    )
    cash = summarize(references["cash"])
    assert cash["flat_windows"] == 1
    assert cash["closed_trades"] == 0
    assert cash["inconclusive_windows"] == 0
    hold = references["buy_and_hold_full_capital"][0]
    assert hold["return_fraction"] == pytest.approx(99.8 * 0.992 / (100.2 * 1.008) - 1)


def test_average_deployed_fraction_accounts_for_time_and_size():
    from types import SimpleNamespace
    from validation.walk_forward import average_deployed_fraction

    start = pd.Timestamp("2026-01-01", tz="UTC")
    portfolio = SimpleNamespace(starting_balance=1000, closed_trades=[
        SimpleNamespace(entry_notional=200, entry_time=start,
                        exit_time=start + pd.Timedelta(minutes=5)),
    ])
    assert average_deployed_fraction(portfolio, 600_000) == pytest.approx(0.1)


def test_strategy_archives_preserve_gaps_and_reject_duplicates(tmp_path):
    from scripts.compare_research_strategies import load_archives

    first, second = tmp_path / "first.csv", tmp_path / "second.csv"
    frame = candles(2)
    frame.to_csv(first, index=False)
    frame.assign(timestamp=frame.timestamp + pd.Timedelta(days=10)).to_csv(second, index=False)
    combined, cutoffs = load_archives([second, first])
    assert combined.timestamp.is_monotonic_increasing
    assert combined.timestamp.diff().max() > pd.Timedelta(days=9)
    assert sorted(cutoffs)[0] == combined.timestamp.iloc[1] + pd.Timedelta(minutes=5)
    with pytest.raises(ValueError, match="overlapping candle timestamps"):
        load_archives([first, first])


def test_kraken_archive_partitions_are_disjoint(tmp_path):
    from scripts.compare_research_strategies import load_archives, select_partition

    path = tmp_path / "ETHUSD_5.csv"
    path.write_text("1767225600,100,101,99,100,3,2\n1767225900,100,102,99,101,4,3\n")
    frame, _ = load_archives([path], kraken_ohlcvt=True)
    boundary = "2026-01-01T00:05:00Z"
    research = select_partition(frame, boundary, "research")
    holdout = select_partition(frame, boundary, "holdout")
    assert research["close"].tolist() == [100]
    assert holdout["close"].tolist() == [101]
    assert research.timestamp.max() < holdout.timestamp.min()


def test_execution_attribution_reconciles_round_trip():
    from types import SimpleNamespace
    from risk.position_manager import PositionManager
    from validation.walk_forward import execution_attribution

    portfolio = Portfolio(taker_fee_rate=0.008, slippage_rate=0.002)
    manager = PositionManager(portfolio)
    signal = SimpleNamespace(price=100, timestamp=None, strategy="test")
    manager.open_position("ETH/USD", signal, 2)
    signal.price = 110
    manager.close_position("ETH/USD", signal)
    parts = execution_attribution(portfolio)
    assert parts["gross_return_fraction"] == pytest.approx(20 / portfolio.starting_balance)
    assert parts["fee_drag_fraction"] > 0
    assert parts["slippage_drag_fraction"] > 0
    assert parts["turnover_fraction"] == pytest.approx(
        (100.2 + 109.78) * 2 / portfolio.starting_balance,
    )
    assert (parts["gross_return_fraction"] - parts["fee_drag_fraction"]
            - parts["slippage_drag_fraction"]) == pytest.approx(
        portfolio.account_value() / portfolio.starting_balance - 1,
    )


def test_paired_breakout_excludes_unshared_trade_windows():
    from scripts.compare_research_strategies import paired_breakout

    first = {"test_start": "a", "test_end": "b", "status": "EVALUATED",
             "return_fraction": -0.02, "closed_trades": 1}
    second = {**first, "test_start": "c", "test_end": "d"}
    report = paired_breakout([first, second], [
        {**first, "return_fraction": -0.01},
        {**second, "status": "INCONCLUSIVE_NO_TEST_TRADES",
         "return_fraction": 0.0, "closed_trades": 0},
    ])
    assert report["shared_windows"] == 1
    assert report["selective_minus_standard_return_fraction"] == pytest.approx(0.01)
    assert report["non_shared_windows"][0]["standard_return_fraction"] == -0.02
    with pytest.raises(ValueError, match="matching test windows"):
        paired_breakout([first], [second])


def test_backtest_warmup_bars_cannot_execute_trades():
    class BuyEveryBar:
        def generate_signals(self, frame):
            last = frame.iloc[-1]
            return [Signal(
                timestamp=last["timestamp"], action=BUY,
                price=last["close"], confidence=0.9, strategy="Test",
            )]

    frame = candles(80)
    portfolio = BacktestEngine(BuyEveryBar(), Portfolio()).run(
        frame, trade_start_index=70, mark_to_market=True, close_at_end=True,
    )
    assert portfolio.closed_trades
    assert portfolio.closed_trades[0].entry_time == frame.iloc[70]["timestamp"]
    assert portfolio.closed_trades[0].exit_time == frame.iloc[-1]["timestamp"]
    assert not portfolio.open_trades
    assert len(set(portfolio.equity_history)) > 2


def test_walk_forward_can_report_inconclusive_without_promoting():
    class NoTrades:
        def optimize(self, frame):
            return []

    report = WalkForwardValidator(optimizer=NoTrades()).evaluate("BTC/USD", candles(240))
    assert report["status"] == "INCONCLUSIVE"
    assert report["summary"]["mean_test_return_fraction"] is None
    assert all(row["version_hash"] is None for row in report["folds"])


def test_walk_forward_report_is_durable_idempotent_and_never_promotes(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = InvestmentLedger(path)
    report = WalkForwardValidator(optimizer=RecordingOptimizer()).evaluate(
        "BTC/USD", candles(240),
    )
    with pytest.raises(ValueError, match="not registered"):
        ledger.record_walk_forward_report(report)
    for fold in report["folds"]:
        ledger.register_strategy_version(fold["identity"])
    first_id = ledger.record_walk_forward_report(report)
    assert ledger.record_walk_forward_report(report) == first_id
    rows = InvestmentLedger(path).walk_forward_reports()
    assert len(rows) == 1
    assert rows[0]["report"]["data_hash"] == report["data_hash"]
    assert {row["stage"] for row in ledger.strategy_versions()} == {"RESEARCH"}
    with pytest.raises(ValueError, match="changed"):
        ledger.record_walk_forward_report({**report, "status": "INCONCLUSIVE"})
    with pytest.raises(ValueError, match="unsafe"):
        ledger.record_walk_forward_report({**report, "promotion_eligible": True})
def test_cost_aware_round_trip_loses_money_at_flat_prices():
    from types import SimpleNamespace
    from risk.portfolio import Portfolio
    from risk.position_manager import PositionManager

    portfolio = Portfolio(taker_fee_rate=0.008, slippage_rate=0.002)
    manager = PositionManager(portfolio)
    signal = SimpleNamespace(price=100, timestamp=None, strategy="test")
    trade = manager.open_position("BTC/USD", signal, 1)
    manager.close_position("BTC/USD", signal)

    assert round(trade.entry_price, 2) == 100.20
    assert round(trade.exit_price, 2) == 99.80
    assert round(trade.pnl, 2) == -2.00
