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
