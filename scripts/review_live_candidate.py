"""Explicit strategy-candidate review; does not enable live orders."""

import argparse

from accounting.ledger import InvestmentLedger
from config import LEDGER_DB_PATH
from live.strategy_registry import LIMITED_LIVE_CANDIDATE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(LEDGER_DB_PATH))
    parser.add_argument("--version-hash", required=True)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--confirm-review", action="store_true", required=True)
    args = parser.parse_args()
    ledger = InvestmentLedger(args.db)
    ids = ledger.shadow_review_ids(args.version_hash, args.symbol)
    ledger.record_strategy_stage(
        args.version_hash, LIMITED_LIVE_CANDIDATE, args.reason,
        {"source": "shadow_review", "symbol": args.symbol, "observation_ids": ids},
    )
    print("Candidate review recorded. Account-risk and live-order gates remain in force.")


if __name__ == "__main__":
    main()
