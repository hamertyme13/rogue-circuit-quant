"""Compare three strategies on identical offline test windows."""

import argparse
import json
from functools import partial

import ccxt
import numpy as np
import pandas as pd

from backtesting.engine import BacktestEngine
from risk.portfolio import Portfolio
from strategies.breakout import BreakoutStrategy
from strategies.mean_reversion import MeanReversionStrategy
from validation.walk_forward import (
    WalkForwardValidator, average_deployed_fraction, execution_attribution,
)


def summarize(windows):
    evaluated = [row for row in windows if row["status"] == "EVALUATED"]
    returns = [float(row["return_fraction"]) for row in evaluated]
    paired = [row for row in evaluated if "matched_hold_return_fraction" in row]
    return {
        "profitable_windows": sum(value > 0 for value in returns),
        "losing_windows": sum(value < 0 for value in returns),
        "flat_windows": sum(value == 0 for value in returns),
        "inconclusive_windows": len(windows) - len(evaluated),
        "closed_trades": sum(row["closed_trades"] for row in evaluated),
        "mean_evaluated_return_fraction": sum(returns) / len(returns) if returns else None,
        **{
            f"mean_{key}": float(sum(row[key] for row in evaluated) / len(evaluated))
            for key in ("gross_return_fraction", "fee_drag_fraction", "slippage_drag_fraction", "turnover_fraction")
            if evaluated and all(key in row for row in evaluated)
        },
        "mean_excess_vs_matched_hold_fraction": (
            float(sum(row["excess_vs_matched_hold_fraction"] for row in paired) / len(paired))
            if paired else None
        ),
    }


def paired_breakout(standard, selective):
    pairs = list(zip(standard, selective, strict=True))
    shared = []
    skipped = []
    for first, second in pairs:
        dates = {key: first[key] for key in ("test_start", "test_end")}
        if any(second[key] != value for key, value in dates.items()):
            raise ValueError("Breakout comparison requires matching test windows.")
        if first["status"] == second["status"] == "EVALUATED":
            shared.append((first, second))
        else:
            skipped.append({
                **dates,
                "standard_trades": first["closed_trades"],
                "selective_trades": second["closed_trades"],
                "standard_return_fraction": float(first["return_fraction"]),
                "selective_return_fraction": float(second["return_fraction"]),
            })
    return {
        "shared_windows": len(shared),
        "standard": summarize([first for first, _ in shared]),
        "selective": summarize([second for _, second in shared]),
        "selective_minus_standard_return_fraction": (
            float(sum(second["return_fraction"] - first["return_fraction"]
                      for first, second in shared) / len(shared)) if shared else None
        ),
        "non_shared_windows": skipped,
    }


def reference_windows(frame, folds, train_bars, test_bars, costs):
    fee = costs["taker_fee_rate"]
    slippage = costs["slippage_rate"]
    cash, hold = [], []
    for index, fold in enumerate(folds):
        start = train_bars + index * test_bars
        entry = float(frame["close"].iloc[start]) * (1 + slippage) * (1 + fee)
        exit_value = float(frame["close"].iloc[start + test_bars - 1]) * (1 - slippage) * (1 - fee)
        window = {
            "test_start": fold["test_start"], "test_end": fold["test_end"],
            "status": "EVALUATED",
        }
        cash.append({**window, "closed_trades": 0, "return_fraction": 0.0})
        hold.append({
            **window, "closed_trades": 1, "return_fraction": exit_value / entry - 1,
        })
    return {"cash": cash, "buy_and_hold_full_capital": hold}


def compare(symbol, candles, validator=None):
    validator = validator or WalkForwardValidator(test_bars=100, folds=5)
    fields = ["high", "low", "volume"]
    if not set(fields).issubset(candles):
        raise ValueError("Breakout requires high, low, and volume columns.")
    frame = candles.tail(validator.train_bars + validator.folds * validator.test_bars).copy()
    frame[fields] = frame[fields].apply(pd.to_numeric, errors="raise")
    if (not np.isfinite(frame[fields]).all().all()
            or (frame["low"] <= 0).any()
            or (frame["high"] < frame["low"]).any()
            or (frame["volume"] < 0).any()):
        raise ValueError("Invalid high, low, or volume.")
    momentum = validator.evaluate(symbol, frame, include_exposure=True)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True)
    frame["close"] = pd.to_numeric(frame["close"])
    benchmarks = {}
    variants = {
        "MeanReversionStrategy": MeanReversionStrategy,
        "BreakoutStrategy": BreakoutStrategy,
        "SelectiveBreakout": partial(BreakoutStrategy, lookback=30, volume_multiplier=1.8),
    }
    for name, strategy_factory in variants.items():
        results = []
        for index, fold in enumerate(momentum["folds"]):
            start = validator.train_bars + index * validator.test_bars
            portfolio = BacktestEngine(
                strategy_factory(), Portfolio(**validator.costs),
            ).run(frame.iloc[:start + validator.test_bars], trade_start_index=start,
                  mark_to_market=True, close_at_end=True)
            trades = len(portfolio.closed_trades)
            results.append({
                "test_start": fold["test_start"],
                "test_end": fold["test_end"],
                "closed_trades": trades,
                "status": "EVALUATED" if trades else "INCONCLUSIVE_NO_TEST_TRADES",
                "return_fraction": portfolio.account_value() / portfolio.starting_balance - 1,
                **execution_attribution(portfolio),
                "average_deployed_fraction": average_deployed_fraction(
                    portfolio, validator.test_bars * validator.interval_ms,
                ),
            })
        benchmarks[name] = results
    momentum_windows = [
        {"status": fold["status"], **fold.get("out_of_sample", {})}
        for fold in momentum["folds"]
    ]
    references = reference_windows(
        frame, momentum["folds"], validator.train_bars, validator.test_bars, validator.costs,
    )
    for windows in (momentum_windows, *benchmarks.values()):
        for row, hold in zip(windows, references["buy_and_hold_full_capital"]):
            if row["status"] != "EVALUATED":
                continue
            matched = row["average_deployed_fraction"] * hold["return_fraction"]
            row["matched_hold_return_fraction"] = matched
            row["excess_vs_matched_hold_fraction"] = row["return_fraction"] - matched
    for fold, row in zip(momentum["folds"], momentum_windows):
        if row["status"] == "EVALUATED":
            fold["out_of_sample"].update({
                key: row[key] for key in (
                    "matched_hold_return_fraction", "excess_vs_matched_hold_fraction",
                )
            })
    return {
        "momentum_train_tuned": momentum,
        "fixed_defaults": benchmarks,
        "variant_parameters": {"SelectiveBreakout": {"lookback": 30, "volume_multiplier": 1.8}},
        "paired_breakout": paired_breakout(benchmarks["BreakoutStrategy"], benchmarks["SelectiveBreakout"]),
        "references": references,
        "scorecard": {
            name: summarize(windows)
            for name, windows in {
                "momentum_train_tuned": momentum_windows, **benchmarks, **references,
            }.items()
        },
    }


def compare_periods(symbol, candles, cutoffs, validator=None):
    validator = validator or WalkForwardValidator(test_bars=100, folds=5)
    frame = candles.copy()
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="raise")
    if frame["timestamp"].isna().any() or not frame["timestamp"].is_monotonic_increasing:
        raise ValueError("Expected valid candles in ascending timestamp order.")
    needed = validator.train_bars + validator.folds * validator.test_bars
    periods = []
    for cutoff in sorted(pd.to_datetime(cutoffs, utc=True, errors="raise")):
        if pd.isna(cutoff):
            raise ValueError("Invalid period cutoff.")
        window = frame.loc[frame["timestamp"] < cutoff].tail(needed)
        if len(window) < needed:
            raise ValueError(f"Cutoff {cutoff.isoformat()} needs {needed} earlier candles.")
        start = window["timestamp"].iloc[validator.train_bars]
        end = window["timestamp"].iloc[-1]
        if periods and start <= periods[-1][2]:
            raise ValueError("Requested periods reuse out-of-sample candles.")
        periods.append((cutoff, start, end, window))
    return {"periods": [
        {
            "before": cutoff.isoformat(),
            "test_start": start.isoformat(),
            "test_end": end.isoformat(),
            **compare(symbol, window, validator),
        }
        for cutoff, start, end, window in periods
    ]}


def select_partition(candles, boundary, partition):
    cutoff = pd.to_datetime(boundary, utc=True, errors="raise")
    if pd.isna(cutoff):
        raise ValueError("Invalid holdout boundary.")
    stamps = pd.to_datetime(candles["timestamp"], utc=True, errors="raise")
    mask = stamps < cutoff if partition == "research" else stamps >= cutoff
    return candles.loc[mask].copy()


def load_archives(paths, *, kraken_ohlcvt=False):
    frames = []
    cutoffs = []
    for path in paths:
        if kraken_ohlcvt:
            frame = pd.read_csv(path, header=None)
            if frame.shape[1] != 7:
                raise ValueError(f"{path}: expected seven Kraken OHLCVT columns.")
            frame.columns = ["timestamp", "open", "high", "low", "close", "volume", "trades"]
            stamps = pd.to_datetime(frame["timestamp"], unit="s", utc=True, errors="raise")
        else:
            frame = pd.read_csv(path, dtype={"timestamp": "string"})
            stamps = pd.to_datetime(frame["timestamp"], utc=True, errors="raise")
        if (stamps.empty or stamps.isna().any() or not stamps.is_monotonic_increasing
                or stamps.duplicated().any()):
            raise ValueError(f"{path}: expected unique ascending candle timestamps.")
        frames.append(frame.assign(timestamp=stamps))
        cutoffs.append(stamps.iloc[-1] + pd.Timedelta(minutes=5))
    combined = pd.concat(frames, ignore_index=True).sort_values("timestamp")
    if combined["timestamp"].duplicated().any():
        raise ValueError("Archives contain overlapping candle timestamps.")
    return combined, cutoffs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--csv", action="append", help="Ascending closed five-minute candles; repeat for separate archives")
    source.add_argument("--public-kraken", action="store_true", help="Use recent public Kraken candles")
    parser.add_argument("--save-csv", help="Save downloaded closed candles to a new CSV file")
    parser.add_argument("--kraken-ohlcvt", action="store_true", help="Read headerless Kraken archive CSVs")
    parser.add_argument("--holdout-start", help="UTC boundary between research and holdout candles")
    parser.add_argument("--partition", choices=["research", "holdout"])
    parser.add_argument("--before", action="append", help="Exclusive UTC candle timestamp cutoff; repeat for disjoint tests")
    args = parser.parse_args()
    if args.save_csv and not args.public_kraken:
        parser.error("--save-csv requires --public-kraken.")
    if args.kraken_ohlcvt and not args.csv:
        parser.error("--kraken-ohlcvt requires --csv.")
    if bool(args.holdout_start) != bool(args.partition):
        parser.error("--holdout-start and --partition must be supplied together.")
    try:
        archive_cutoffs = None
        if args.public_kraken:
            if not args.symbol.endswith("/USD"):
                parser.error("Specify a USD market.")
            exchange = ccxt.kraken({"timeout": 10_000, "enableRateLimit": True})
            rows = exchange.fetch_ohlcv(args.symbol, "5m", limit=720)
            candles = pd.DataFrame(
                rows[:-1], columns=["timestamp", "open", "high", "low", "close", "volume"],
            )
            candles["timestamp"] = pd.to_datetime(candles["timestamp"], unit="ms", utc=True)
            if args.save_csv:
                candles.to_csv(args.save_csv, index=False, mode="x")
        else:
            candles, archive_cutoffs = load_archives(args.csv, kraken_ohlcvt=args.kraken_ohlcvt)
            if len(args.csv) == 1:
                archive_cutoffs = None
        if args.partition:
            candles = select_partition(candles, args.holdout_start, args.partition)
            archive_cutoffs = None
        cutoffs = args.before or archive_cutoffs
        report = (compare_periods(args.symbol, candles, cutoffs)
                  if cutoffs else compare(args.symbol, candles))
        if args.partition:
            report["partition"] = args.partition
            report["holdout_start"] = pd.to_datetime(args.holdout_start, utc=True).isoformat()
    except (KeyError, OSError, ValueError, ccxt.BaseError) as exc:
        parser.exit(1, f"Comparison failed: {exc}\n")
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
