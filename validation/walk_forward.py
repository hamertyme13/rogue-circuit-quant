"""Chronological, no-order diagnostics for versioned momentum strategies."""

import hashlib
import json
from math import isfinite

import pandas as pd

from ai.strategy_analysis import StrategyAnalyst
from backtesting.engine import BacktestEngine
from backtesting.metrics import PerformanceMetrics
from config import LIVE_SLIPPAGE_RATE, LIVE_TAKER_FEE_RATE
from optimization.optimizer import StrategyOptimizer
from risk.portfolio import Portfolio


def average_deployed_fraction(portfolio, window_ms):
    """Average entry notional held between candle closes, relative to starting cash."""
    return float(sum(
        trade.entry_notional * (trade.exit_time - trade.entry_time).total_seconds() * 1000
        for trade in portfolio.closed_trades
    ) / (portfolio.starting_balance * window_ms))


def execution_attribution(portfolio):
    """Decompose the existing simulated round trips without changing fills or sizing."""
    gross = fees = slippage = 0.0
    rate = portfolio.slippage_rate
    for trade in portfolio.closed_trades:
        raw_entry = trade.entry_price / (1 + rate)
        raw_exit = trade.exit_price / (1 - rate)
        gross += (raw_exit - raw_entry) * trade.quantity
        fees += trade.entry_fee + trade.exit_fee
        slippage += ((trade.entry_price - raw_entry) + (raw_exit - trade.exit_price)) * trade.quantity
    return {
        key: float(value / portfolio.starting_balance)
        for key, value in {
            "gross_return_fraction": gross,
            "fee_drag_fraction": fees,
            "slippage_drag_fraction": slippage,
            "turnover_fraction": sum(
                (trade.entry_price + trade.exit_price) * trade.quantity
                for trade in portfolio.closed_trades
            ),
        }.items()
    }


class WalkForwardValidator:
    VERSION = "walk-forward-v2"

    def __init__(
        self, optimizer=None, analyst=None, *, train_bars=120,
        test_bars=60, folds=2, interval_ms=300_000,
        taker_fee_rate=LIVE_TAKER_FEE_RATE, slippage_rate=LIVE_SLIPPAGE_RATE,
    ):
        if train_bars < 50 or test_bars < 1 or not 1 <= folds <= 5 or interval_ms < 1:
            raise ValueError("Walk-forward window settings are invalid.")
        self.costs = {
            "taker_fee_rate": taker_fee_rate,
            "slippage_rate": slippage_rate,
        }
        self.optimizer = optimizer or StrategyOptimizer(**self.costs)
        self.analyst = analyst or StrategyAnalyst()
        self.train_bars = train_bars
        self.test_bars = test_bars
        self.folds = folds
        self.interval_ms = interval_ms

    def evaluate(self, symbol: str, candles: pd.DataFrame, *, include_exposure=False) -> dict:
        if not isinstance(symbol, str) or not symbol.endswith("/USD"):
            raise ValueError("Walk-forward validation requires a USD market.")
        if not isinstance(candles, pd.DataFrame) or not {"timestamp", "close"}.issubset(candles):
            raise ValueError("Walk-forward candles are incomplete.")
        needed = self.train_bars + self.folds * self.test_bars
        if len(candles) < needed:
            raise ValueError(f"Walk-forward validation needs {needed} closed candles.")
        frame = candles.tail(needed).copy().reset_index(drop=True)
        frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="raise")
        frame["close"] = pd.to_numeric(frame["close"], errors="raise")
        if (
            frame["timestamp"].isna().any()
            or not frame["timestamp"].is_monotonic_increasing
            or frame["timestamp"].duplicated().any()
            or not frame["timestamp"].diff().iloc[1:].eq(
                pd.Timedelta(milliseconds=self.interval_ms)
            ).all()
            or any(not isfinite(value) or value <= 0 for value in frame["close"])
        ):
            raise ValueError("Walk-forward candles contain gaps, duplicates, or invalid prices.")

        digest_rows = [
            (int(timestamp.value), format(float(close), ".17g"))
            for timestamp, close in zip(frame["timestamp"], frame["close"])
        ]
        data_hash = hashlib.sha256(
            json.dumps(digest_rows, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        search_space = (
            self.optimizer.search_space()
            if hasattr(self.optimizer, "search_space")
            else {"optimizer": type(self.optimizer).__name__}
        )
        configuration = {
            "validator_version": self.VERSION,
            "execution_costs": dict(self.costs),
            "search_space": search_space,
            "ranking_version": "momentum-ranker-v1",
            "model_version": "momentum-v1",
            "train_bars": self.train_bars,
            "test_bars": self.test_bars,
            "fold_count": self.folds,
        }
        configuration_hash = hashlib.sha256(
            json.dumps(configuration, sort_keys=True, separators=(",", ":"),
                       allow_nan=False).encode("utf-8")
        ).hexdigest()
        results = []
        for index in range(self.folds):
            train_end = self.train_bars + index * self.test_bars
            test_end = train_end + self.test_bars
            train = frame.iloc[:train_end].copy()
            try:
                decision = self.analyst.choose_best(self.optimizer.optimize(train))
            except ValueError as exc:
                if "No viable strategies" not in str(exc):
                    raise
                results.append({
                    "fold": index + 1,
                    "train_end": frame.iloc[train_end - 1]["timestamp"].isoformat(),
                    "test_start": frame.iloc[train_end]["timestamp"].isoformat(),
                    "test_end": frame.iloc[test_end - 1]["timestamp"].isoformat(),
                    "status": "INCONCLUSIVE_NO_TRAINING_TRADES",
                    "version_hash": None,
                })
                continue
            identity = decision.identity()
            portfolio = BacktestEngine(
                decision.build_strategy(), Portfolio(**self.costs),
            ).run(
                frame.iloc[:test_end].copy(), trade_start_index=train_end,
                mark_to_market=True, close_at_end=True,
            )
            metrics = PerformanceMetrics(portfolio)
            peak = portfolio.starting_balance
            drawdown = 0.0
            for equity in portfolio.equity_history:
                peak = max(peak, equity)
                drawdown = max(drawdown, (peak - equity) / peak)
            closed = len(portfolio.closed_trades)
            results.append({
                "fold": index + 1,
                "train_end": frame.iloc[train_end - 1]["timestamp"].isoformat(),
                "test_start": frame.iloc[train_end]["timestamp"].isoformat(),
                "test_end": frame.iloc[test_end - 1]["timestamp"].isoformat(),
                "status": "EVALUATED" if closed else "INCONCLUSIVE_NO_TEST_TRADES",
                "version_hash": identity["version_hash"],
                "identity": identity,
                "training": {
                    "trades": decision.result.trades,
                    "net_profit_usd": decision.result.net_profit,
                    "drawdown_fraction": decision.result.drawdown,
                },
                "out_of_sample": {
                    **({
                        "average_deployed_fraction": average_deployed_fraction(
                            portfolio, self.test_bars * self.interval_ms,
                        ),
                        **execution_attribution(portfolio),
                    } if include_exposure else {}),
                    "closed_trades": closed,
                    "net_profit_usd": metrics.total_profit(),
                    "return_fraction": (
                        portfolio.account_value() / portfolio.starting_balance - 1
                    ),
                    "max_drawdown_fraction": drawdown,
                    "win_rate": metrics.win_rate(),
                },
            })
        complete = all(item["status"] == "EVALUATED" for item in results)
        return {
            "validator_version": self.VERSION,
            "symbol": symbol,
            "status": "EVALUATED" if complete else "INCONCLUSIVE",
            "promotion_eligible": False,
            "data_hash": data_hash,
            "configuration_hash": configuration_hash,
            "configuration": configuration,
            "data_start": frame.iloc[0]["timestamp"].isoformat(),
            "data_end": frame.iloc[-1]["timestamp"].isoformat(),
            "candle_count": len(frame),
            "train_bars": self.train_bars,
            "test_bars": self.test_bars,
            "folds": results,
            "summary": {
                "evaluated_folds": sum(item["status"] == "EVALUATED" for item in results),
                "closed_trades": sum(
                    item.get("out_of_sample", {}).get("closed_trades", 0)
                    for item in results
                ),
                "mean_test_return_fraction": (
                    sum(item["out_of_sample"]["return_fraction"] for item in results)
                    / len(results) if complete else None
                ),
                "worst_test_drawdown_fraction": (
                    max(item["out_of_sample"]["max_drawdown_fraction"] for item in results)
                    if complete else None
                ),
            },
        }
