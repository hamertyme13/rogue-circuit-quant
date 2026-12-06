from live.market_health import (
    HEALTHY,
    LEARNING,
    QUARANTINED,
    MarketHealthEngine,
)


def _shadow(symbol, value):
    return {
        "symbol": symbol,
        "net_return": value,
        "resolved_at": "2026-09-01T00:00:00+00:00",
        "preview_version": 2,
    }


def test_market_health_quarantines_repeated_weak_outcomes():
    profiles = MarketHealthEngine(min_samples=5).evaluate(
        [_shadow("BTC/USD", value) for value in [-0.03, -0.02, 0.01, -0.01]],
        [{"symbol": "BTC/USD", "pnl": -2.0}],
    )

    profile = profiles["BTC/USD"]
    assert profile.status == QUARANTINED
    assert profile.samples == 5
    assert profile.win_rate == 0.2
    assert profile.average_shadow_return < 0


def test_market_health_promotes_consistent_market():
    profiles = MarketHealthEngine(min_samples=5).evaluate(
        [_shadow("ETH/USD", value) for value in [0.03, 0.02, -0.01, 0.01]],
        [{"symbol": "ETH/USD", "pnl": 4.0}],
    )

    assert profiles["ETH/USD"].status == HEALTHY
    assert profiles["ETH/USD"].win_rate == 0.8


def test_market_health_keeps_small_sample_in_learning():
    profiles = MarketHealthEngine(min_samples=5).evaluate(
        [_shadow("SOL/USD", 0.05)],
        [],
    )

    assert profiles["SOL/USD"].status == LEARNING


def test_market_health_ignores_legacy_shadow_without_erasing_paper():
    profiles = MarketHealthEngine().evaluate(
        [{**_shadow("BTC/USD", -0.5), "preview_version": 0}],
        [{"symbol": "BTC/USD", "pnl": 2.0}],
    )
    assert profiles["BTC/USD"].samples == 1
    assert profiles["BTC/USD"].average_shadow_return == 0.0


def test_live_market_health_uses_only_current_strategy_outcomes():
    old = {"strategy_version_hash": "old"}
    current = {"strategy_version_hash": "current"}
    profiles = MarketHealthEngine(min_samples=5).evaluate(
        [{**_shadow("BTC/USD", 0.05), **old} for _ in range(5)]
        + [{**_shadow("BTC/USD", -0.02), **current}],
        [{"symbol": "BTC/USD", "pnl": 5.0, **old},
         {"symbol": "BTC/USD", "pnl": -1.0, **current}],
        strategy_versions={"BTC/USD": "current"},
    )
    assert profiles["BTC/USD"].status == LEARNING
    assert profiles["BTC/USD"].samples == 2
    assert profiles["BTC/USD"].paper_pnl == -1.0
    assert MarketHealthEngine().evaluate(
        [{**_shadow("BTC/USD", 0.05), **old}], [], strategy_versions={}
    ) == {}
