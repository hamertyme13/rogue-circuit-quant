"""Explicit local Out-of-Sample review; cannot enable live trading."""

import argparse

from accounting.ledger import InvestmentLedger
from config import LEDGER_DB_PATH
from live.strategy_registry import OUT_OF_SAMPLE


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=str(LEDGER_DB_PATH))
    parser.add_argument("--version-hash", required=True)
    parser.add_argument("--report-id", type=int, action="append", required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--confirm-review", action="store_true", required=True)
    args = parser.parse_args()
    ledger = InvestmentLedger(args.db)
    ledger.record_strategy_stage(
        args.version_hash, OUT_OF_SAMPLE, args.reason,
        {"source": "walk_forward_review", "report_ids": args.report_id},
    )
    print("Out-of-Sample review recorded. Paper, Shadow, and Limited Live remain locked.")


if __name__ == "__main__":
    main()
