from copy import deepcopy
import sqlite3

import pytest

from accounting.ledger import InvestmentLedger
from live.strategy_registry import strategy_identity


def test_strategy_identity_changes_with_parameters_or_model_version():
    first = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 10, "slow_ema": 30})
    reordered = strategy_identity("Momentum", "momentum-v1", {"slow_ema": 30, "fast_ema": 10})
    changed = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 11, "slow_ema": 30})
    revised = strategy_identity("Momentum", "momentum-v2", {"fast_ema": 10, "slow_ema": 30})
    assert first["version_hash"] == reordered["version_hash"]
    assert len({first["version_hash"], changed["version_hash"], revised["version_hash"]}) == 3


def test_versioned_paper_trades_are_attributed_without_reusing_legacy_rows(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.execute("""
            CREATE TABLE trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL,
                side TEXT NOT NULL, quantity REAL NOT NULL, price REAL NOT NULL,
                fee REAL NOT NULL, pnl REAL NOT NULL, source TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            INSERT INTO trades (symbol, side, quantity, price, fee, pnl, source, created_at)
            VALUES ('BTC/USD', 'SELL', 1, 110, 0, 10, 'Momentum', '2026-01-01')
        """)
    ledger = InvestmentLedger(path)
    first = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 10})
    second = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 11})
    ledger.register_strategy_version(first)
    ledger.register_strategy_version(second)
    with pytest.raises(ValueError, match="not registered"):
        ledger.record_trade("BTC/USD", "SELL", 1, 110, source="Momentum",
                            mode="paper", strategy_version_hash="unknown")
    ledger.record_trade("BTC/USD", "SELL", 1, 110, pnl=5, source="Momentum",
                        mode="paper", strategy_version_hash=first["version_hash"])
    ledger.record_trade("BTC/USD", "SELL", 1, 90, pnl=-2, source="Momentum",
                        mode="paper", strategy_version_hash=second["version_hash"])
    versions = {row["version_hash"]: row for row in InvestmentLedger(path).strategy_versions()}
    assert versions[first["version_hash"]]["closed_paper_trades"] == 1
    assert versions[first["version_hash"]]["paper_realized_pnl"] == 5
    assert versions[second["version_hash"]]["closed_paper_trades"] == 1
    assert versions[second["version_hash"]]["paper_realized_pnl"] == -2
    assert sum(row["strategy_version_hash"] is None for row in ledger.trades()) == 1


def test_strategy_registry_is_immutable_and_does_not_auto_promote(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = InvestmentLedger(path)
    first = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 10})
    second = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 11})
    assert ledger.register_strategy_version(first) == first["version_hash"]
    assert ledger.register_strategy_version(first) == first["version_hash"]
    ledger.register_strategy_version(second)
    versions = InvestmentLedger(path).strategy_versions()
    assert len(versions) == 2
    assert {row["stage"] for row in versions} == {"RESEARCH"}
    assert len(ledger.strategy_promotion_events(first["version_hash"])) == 1

    with pytest.raises(ValueError, match="hash"):
        ledger.register_strategy_version({**first, "version_hash": second["version_hash"]})
    with pytest.raises(ValueError, match="Out-of-Sample"):
        ledger.record_strategy_stage(first["version_hash"], "LIMITED_LIVE_CANDIDATE", "ranked", {})
    with pytest.raises(ValueError, match="provenance"):
        ledger.record_strategy_stage(first["version_hash"], "BACKTESTED", "reviewed", {})

    ledger.record_strategy_stage(first["version_hash"], "BACKTESTED", "Reviewed backtest", {
        "source": "backtest", "trades": 12, "net_profit": 1.5, "max_drawdown": 0.12,
    })
    assert ledger.strategy_promotion_events(first["version_hash"])[-1]["stage"] == "BACKTESTED"
    assert next(row for row in ledger.strategy_versions() if row["version_hash"] == second["version_hash"])["stage"] == "RESEARCH"
    with pytest.raises(ValueError, match="Research"):
        ledger.record_strategy_stage(first["version_hash"], "BACKTESTED", "again", {
            "source": "backtest", "trades": 12, "net_profit": 1.5, "max_drawdown": 0.12,
        })
    ledger.record_strategy_stage(first["version_hash"], "SUSPENDED", "Review failed", {})
    assert [row["stage"] for row in InvestmentLedger(path).strategy_promotion_events(first["version_hash"])] == [
        "RESEARCH", "BACKTESTED", "SUSPENDED",
    ]


def test_shadow_evidence_must_reference_registered_version(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    details = dict(
        symbol="BTC/USD", action="BUY", strategy="Momentum", confidence=0.8,
        entry_price=100, quantity=0.01, valid=True, cost_rate=0.01,
        preview_version=2,
    )
    with pytest.raises(ValueError, match="not registered"):
        ledger.record_shadow_observation(**details, strategy_version_hash="unknown")
    identity = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 10})
    ledger.register_strategy_version(identity)
    with pytest.raises(ValueError, match="does not match"):
        ledger.record_shadow_observation(
            **{**details, "strategy": "Breakout"},
            strategy_version_hash=identity["version_hash"],
        )
    ledger.record_shadow_observation(**details, strategy_version_hash=identity["version_hash"])
    ledger.resolve_shadow_observations("BTC/USD", 102)
    assert ledger.shadow_observations()[0]["strategy_version_hash"] == identity["version_hash"]
    assert ledger.strategy_versions()[0]["resolved_shadow_samples"] == 1


def test_out_of_sample_review_requires_disjoint_versioned_evidence(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    identity = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 10})
    other = strategy_identity("Momentum", "momentum-v1", {"fast_ema": 11})
    version_hash = ledger.register_strategy_version(identity)
    ledger.register_strategy_version(other)
    report_ids = []
    reports = []
    for index, day in enumerate((1, 5, 9)):
        folds = []
        for fold in (1, 2):
            folds.append({
                "fold": fold, "status": "EVALUATED", "version_hash": version_hash,
                "test_start": f"2026-01-{day:02d}T0{fold}:00:00+00:00",
                "test_end": f"2026-01-{day:02d}T0{fold}:30:00+00:00",
                "out_of_sample": {
                    "closed_trades": 2, "return_fraction": 0.01,
                    "max_drawdown_fraction": 0.02,
                },
            })
        report = {
            "validator_version": "walk-forward-v1", "symbol": "BTC/USD",
            "status": "EVALUATED", "promotion_eligible": False,
            "data_hash": f"{index + 1:064x}", "configuration_hash": "a" * 64,
            "folds": folds,
        }
        reports.append(report)
        report_ids.append(ledger.record_walk_forward_report(report))
    evidence = {"source": "walk_forward_review", "report_ids": report_ids}
    with pytest.raises(ValueError, match="Backtested"):
        ledger.record_strategy_stage(version_hash, "OUT_OF_SAMPLE", "reviewed", evidence)
    ledger.record_strategy_stage(version_hash, "BACKTESTED", "Reviewed backtest", {
        "source": "backtest", "trades": 12, "net_profit": 1.5, "max_drawdown": 0.05,
    })
    with pytest.raises(ValueError, match="unique"):
        ledger.record_strategy_stage(version_hash, "OUT_OF_SAMPLE", "reviewed", {
            "source": "walk_forward_review", "report_ids": [report_ids[0]] * 3,
        })
    overlap = deepcopy(reports[0])
    overlap["data_hash"] = "f" * 64
    overlap_id = ledger.record_walk_forward_report(overlap)
    with pytest.raises(ValueError, match="not overlap"):
        ledger.record_strategy_stage(version_hash, "OUT_OF_SAMPLE", "reviewed", {
            "source": "walk_forward_review", "report_ids": report_ids[:2] + [overlap_id],
        })
    mismatched = deepcopy(reports[2])
    mismatched["data_hash"] = "e" * 64
    mismatched["folds"][0]["version_hash"] = other["version_hash"]
    mismatch_id = ledger.record_walk_forward_report(mismatched)
    with pytest.raises(ValueError, match="reviewed version"):
        ledger.record_strategy_stage(version_hash, "OUT_OF_SAMPLE", "reviewed", {
            "source": "walk_forward_review", "report_ids": report_ids[:2] + [mismatch_id],
        })
    inconclusive = deepcopy(reports[2])
    inconclusive["data_hash"] = "d" * 64
    inconclusive["status"] = "INCONCLUSIVE"
    inconclusive_id = ledger.record_walk_forward_report(inconclusive)
    with pytest.raises(ValueError, match="Inconclusive"):
        ledger.record_strategy_stage(version_hash, "OUT_OF_SAMPLE", "reviewed", {
            "source": "walk_forward_review", "report_ids": report_ids[:2] + [inconclusive_id],
        })
    ledger.record_shadow_observation(
        "BTC/USD", "BUY", "Momentum", 0.8, 100, 0.01,
        True, 0.01, preview_version=2, strategy_version_hash=version_hash,
    )
    ledger.resolve_shadow_observations("BTC/USD", 102)
    ledger.record_strategy_stage(version_hash, "OUT_OF_SAMPLE", "Reviewed seven-day OOS evidence", evidence)
    assert any(
        row["version_hash"] == version_hash and row["stage"] == "OUT_OF_SAMPLE"
        for row in ledger.strategy_versions()
    )
    with pytest.raises(ValueError, match="observation IDs"):
        ledger.record_strategy_stage(version_hash, "LIMITED_LIVE_CANDIDATE", "reviewed", {})
    assert ledger.shadow_review_ids(version_hash, "BTC/USD") == []

    for _ in range(5):
        ledger.record_shadow_observation(
            "BTC/USD", "BUY", "Momentum", 0.8, 100, 0.01,
            False, 0.01, preview_version=2,
            strategy_version_hash=version_hash,
        )
    ledger.resolve_shadow_observations("BTC/USD", 98)
    weak_ids = ledger.shadow_review_ids(version_hash, "BTC/USD")
    with pytest.raises(ValueError, match="thresholds"):
        ledger.record_strategy_stage(
            version_hash, "LIMITED_LIVE_CANDIDATE", "weak evidence",
            {"source": "shadow_review", "symbol": "BTC/USD", "observation_ids": weak_ids},
        )

    for _ in range(10):
        ledger.record_shadow_observation(
            "BTC/USD", "BUY", "Momentum", 0.8, 100, 0.01,
            True, 0.01, preview_version=2,
            strategy_version_hash=version_hash,
        )
    ledger.resolve_shadow_observations("BTC/USD", 102)
    ids = ledger.shadow_review_ids(version_hash, "BTC/USD")
    evidence = {"source": "shadow_review", "symbol": "BTC/USD", "observation_ids": ids}
    with pytest.raises(ValueError, match="latest resolved"):
        ledger.record_strategy_stage(
            version_hash, "LIMITED_LIVE_CANDIDATE", "cherry picked",
            {**evidence, "observation_ids": ids[:-1]},
        )
    with pytest.raises(ValueError, match="latest resolved"):
        ledger.record_strategy_stage(
            version_hash, "LIMITED_LIVE_CANDIDATE", "wrong version",
            {**evidence, "observation_ids": [1, 2, 3, 4, 5]},
        )
    ledger.record_strategy_stage(
        version_hash, "LIMITED_LIVE_CANDIDATE", "Reviewed recent shadow evidence", evidence,
    )
    assert next(row for row in ledger.strategy_versions()
                if row["version_hash"] == version_hash)["stage"] == "LIMITED_LIVE_CANDIDATE"
    assert ledger.get_setting("execution_mode", "paper") == "paper"
    with pytest.raises(ValueError, match="Out-of-Sample"):
        ledger.record_strategy_stage(
            version_hash, "LIMITED_LIVE_CANDIDATE", "repeat", evidence,
        )
