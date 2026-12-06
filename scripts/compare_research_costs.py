"""Compare walk-forward cost assumptions without recording promotion evidence."""

import argparse
import json

import ccxt
import pandas as pd

from risk.fees import FeeModel
from validation.walk_forward import WalkForwardValidator


def compare(symbol, closed_candles):
    baseline = WalkForwardValidator(taker_fee_rate=FeeModel().taker_fee, slippage_rate=0)
    configured = WalkForwardValidator()
    return {
        "baseline": baseline.evaluate(symbol, closed_candles),
        "configured_costs": configured.evaluate(symbol, closed_candles),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", help="Kraken USD spot market, e.g. ETH/USD")
    parser.add_argument("--csv", help="Offline CSV of closed 5-minute candles (timestamp,close)")
    args = parser.parse_args()
    if not args.symbol.endswith("/USD"):
        parser.error("Specify a USD market.")
    try:
        if args.csv:
            frame = pd.read_csv(args.csv, dtype={"timestamp": "string"})
        else:
            exchange = ccxt.kraken({"timeout": 10_000, "enableRateLimit": True})
            rows = exchange.fetch_ohlcv(args.symbol, "5m", limit=241)
            frame = pd.DataFrame(rows[:-1], columns=["timestamp", "open", "high", "low", "close", "volume"])
            frame["timestamp"] = pd.to_datetime(frame["timestamp"], unit="ms", utc=True)
        result = compare(args.symbol, frame)
    except (OSError, ValueError, ccxt.BaseError) as exc:
        parser.exit(1, f"Comparison failed: {exc}\n")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
