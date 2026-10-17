from live.equity_scheduler import EquityCheckScheduler


def test_equity_scheduler_is_opt_in_and_respects_interval_and_retry():
    enabled = False
    observed = None
    attempts = []

    def run_check():
        attempts.append(True)
        if len(attempts) == 1:
            raise RuntimeError("exchange unavailable")

    scheduler = EquityCheckScheduler(
        enabled_loader=lambda: enabled,
        last_observed_loader=lambda: observed,
        run_check=run_check,
    )
    assert scheduler.tick(now_ms=1_000_000) is False
    enabled = True
    assert scheduler.tick(now_ms=1_000_000) is True
    assert "failed" in scheduler.status()["last_result"]
    assert scheduler.tick(now_ms=1_000_001) is False
    assert scheduler.tick(now_ms=1_000_000 + scheduler.RETRY_MS) is True
    observed = 1_000_000 + scheduler.RETRY_MS
    assert scheduler.tick(now_ms=observed + scheduler.INTERVAL_MS - 1) is False
    assert scheduler.tick(now_ms=observed + scheduler.INTERVAL_MS) is True
    assert len(attempts) == 3
