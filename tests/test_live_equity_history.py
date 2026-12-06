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


def test_trade_ledger_events_are_immutable_and_must_reappear(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    trade = entry("L-trade", "trade", "ZUSD", -5, 1500)
    ledger.record_live_equity_check(
        observed_at_ms=1_000_000, equity_usd=100, cash_usd=100,
        coverage_start_ms=900_000, entries=[],
    )
    ledger.record_live_equity_check(
        observed_at_ms=2_000_000, equity_usd=100, cash_usd=95,
        coverage_start_ms=999_000, entries=[trade],
    )
    with pytest.raises(ValueError, match="omitted a recorded account event"):
        ledger.record_live_equity_check(
            observed_at_ms=3_000_000, equity_usd=100, cash_usd=95,
            coverage_start_ms=999_000, entries=[],
        )
    with pytest.raises(ValueError, match="event changed"):
        ledger.record_live_equity_check(
            observed_at_ms=3_000_000, equity_usd=100, cash_usd=95,
            coverage_start_ms=999_000,
            entries=[entry("L-trade", "trade", "ZUSD", -6, 1500)],
        )
    assert ledger.live_equity_history()["check_count"] == 2


def test_sampled_window_adjusts_flows_but_never_authorizes_risk(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    hour = 3_600_000
    start = 100 * hour
    for index in range(25):
        observed = start + index * hour
        deposit = [entry("L-deposit", "deposit", "USD", 20, (start + 12 * hour - 1) / 1000)] if index >= 12 else []
        equity = 100 + (20 if index >= 12 else 0) - (5 if index >= 18 else 0)
        ledger.record_live_equity_check(
            observed_at_ms=observed, equity_usd=equity, cash_usd=equity,
            coverage_start_ms=start - 1000, entries=deposit,
        )
    report = ledger.live_equity_window(now_ms=start + 24 * hour)
    assert report["coverage_complete"] is True
    assert report["sampled_daily_loss_percent"] == pytest.approx(5)
    assert report["sampled_drawdown_percent"] == pytest.approx(5)
    assert report["daily_loss_baseline_usd"] == pytest.approx(100)
    assert report["drawdown_peak_baseline_usd"] == pytest.approx(100)
    assert report["baseline_observed_at_ms"] == start
    assert report["risk_authoritative"] is False
    assert "not atomic" in " ".join(report["authority_blockers"])


def test_sampled_window_rejects_gaps_and_stale_checks(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    start = 400_000_000
    for observed in (start, start + 24 * 3_600_000):
        ledger.record_live_equity_check(
            observed_at_ms=observed, equity_usd=100, cash_usd=100,
            coverage_start_ms=start - 1000, entries=[],
        )
    report = ledger.live_equity_window(now_ms=start + 24 * 3_600_000)
    assert report["coverage_complete"] is False
    assert "gap" in " ".join(report["reasons"])
    assert report["sampled_daily_loss_percent"] is None
    assert report["daily_loss_baseline_usd"] is None
    assert report["drawdown_peak_baseline_usd"] is None
    stale = ledger.live_equity_window(now_ms=start + 25 * 3_600_000)
    assert "stale" in " ".join(stale["reasons"])


def test_equity_check_can_roll_past_old_ledger_history_without_losing_recent_continuity(tmp_path):
    ledger = InvestmentLedger(tmp_path / "ledger.sqlite3")
    hour = 3_600_000
    first = 100 * hour
    recent = first + 26 * hour
    ledger.record_live_equity_check(
        observed_at_ms=first, equity_usd=100, cash_usd=100,
        coverage_start_ms=first - 1000,
        entries=[entry("old-trade", "trade", "ZUSD", -1, (first - 500) / 1000)],
    )
    ledger.record_live_equity_check(
        observed_at_ms=recent, equity_usd=100, cash_usd=100,
        coverage_start_ms=recent - 25 * hour - 1000, entries=[],
    )
    flow = entry("recent-deposit", "deposit", "USD", 10, (recent + hour) / 1000)
    ledger.record_live_equity_check(
        observed_at_ms=recent + hour, equity_usd=110, cash_usd=110,
        coverage_start_ms=recent - 1000, entries=[flow],
    )
    with pytest.raises(ValueError, match="omitted a recorded cash flow"):
        ledger.record_live_equity_check(
            observed_at_ms=recent + 2 * hour, equity_usd=110, cash_usd=110,
            coverage_start_ms=recent - 1000, entries=[],
        )
