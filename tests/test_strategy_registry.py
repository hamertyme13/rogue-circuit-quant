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
    with pytest.raises(ValueError, match="not yet available"):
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
