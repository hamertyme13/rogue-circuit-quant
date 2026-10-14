import pytest

from accounting.ledger import InvestmentLedger


def entry(ledger_id, kind, asset, amount, time_seconds):
    return {
        "id": ledger_id, "type": kind, "asset": asset,
        "amount": str(amount), "time": time_seconds,
    }


def test_cash_flow_adjusted_history_is_separate_and_survives_restart(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = InvestmentLedger(path)
    ledger.add_deposit(999, "manual display deposit")
    ledger.record_snapshot(999, 999, 0, "manual")
    ledger.record_live_equity_check(
        observed_at_ms=1_000_000, equity_usd=100, cash_usd=80,
        coverage_start_ms=900_000,
        entries=[entry("L-before", "deposit", "ZUSD", 100, 950)],
    )
    ledger.record_live_equity_check(
        observed_at_ms=2_000_000, equity_usd=115, cash_usd=95,
        coverage_start_ms=999_000,
        entries=[
            entry("L-in", "deposit", "ZUSD", 20, 1500),
            entry("L-out", "withdrawal", "USD", -5, 1700),
        ],
    )
    history = InvestmentLedger(path).live_equity_history()
    assert history["check_count"] == 2
    assert history["external_flow_count"] == 3
    assert history["net_external_flow_usd"] == 15
    assert history["cash_flow_adjusted_change_usd"] == pytest.approx(0)
    assert history["risk_authoritative"] is False

    ledger.record_live_equity_check(
        observed_at_ms=3_000_000, equity_usd=120, cash_usd=100,
        coverage_start_ms=999_000,
        entries=[
            entry("L-in", "deposit", "ZUSD", 20, 1500),
            entry("L-out", "withdrawal", "USD", -5, 1700),
        ],
    )
    history = InvestmentLedger(path).live_equity_history()
    assert history["external_flow_count"] == 3
    assert history["cash_flow_adjusted_change_usd"] == pytest.approx(5)


@pytest.mark.parametrize("bad_entry,reason", [
    (entry("L-token", "deposit", "BTC", 0.01, 1500), "Non-USD"),
    (entry("L-transfer", "transfer", "ZUSD", 5, 1500), "unsupported"),
    (entry("L-negative", "deposit", "ZUSD", -5, 1500), "inconsistent"),
])
def test_unsupported_kraken_cash_flows_roll_back(tmp_path, bad_entry, reason):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    ledger.record_live_equity_check(
        observed_at_ms=1_000_000, equity_usd=100, cash_usd=100,
        coverage_start_ms=900_000, entries=[],
    )
    with pytest.raises(ValueError, match=reason):
        ledger.record_live_equity_check(
            observed_at_ms=2_000_000, equity_usd=105, cash_usd=105,
            coverage_start_ms=999_000,
            entries=[entry("L-valid", "deposit", "USD", 5, 1400), bad_entry],
        )
    history = ledger.live_equity_history()
    assert history["check_count"] == 1
    assert history["external_flow_count"] == 0


def test_missing_or_changed_prior_flow_blocks_new_checkpoint(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    ledger.record_live_equity_check(
        observed_at_ms=1_000_000, equity_usd=100, cash_usd=100,
        coverage_start_ms=900_000, entries=[],
    )
    ledger.record_live_equity_check(
        observed_at_ms=2_000_000, equity_usd=110, cash_usd=110,
        coverage_start_ms=999_000,
        entries=[entry("L-deposit", "deposit", "USD", 10, 1500)],
    )
    with pytest.raises(ValueError, match="omitted"):
        ledger.record_live_equity_check(
            observed_at_ms=3_000_000, equity_usd=110, cash_usd=110,
            coverage_start_ms=999_000, entries=[],
        )
    with pytest.raises(ValueError, match="changed"):
        ledger.record_live_equity_check(
            observed_at_ms=3_000_000, equity_usd=111, cash_usd=111,
            coverage_start_ms=999_000,
            entries=[entry("L-deposit", "deposit", "USD", 11, 1500)],
        )
    assert ledger.live_equity_history()["check_count"] == 2
