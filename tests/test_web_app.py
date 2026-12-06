from web_app import WebCommandCenter
import web_app
from io import BytesIO
import threading
import math
import pytest
import pandas as pd
from dataclasses import replace
from time import time_ns
from types import SimpleNamespace
from security.auth import TokenAuth


def test_health_endpoint_is_independent_of_auth(monkeypatch):
    monkeypatch.setattr(web_app, "APP_STATE", SimpleNamespace(auth=TokenAuth("secret")))
    handler = object.__new__(web_app.RogueCircuitRequestHandler)
    handler.path = "/api/health"
    handler.headers = {"Host": "127.0.0.1:8765"}
    handler.server = SimpleNamespace(server_address=("127.0.0.1", 8765))
    handler.wfile = BytesIO()
    statuses = []
    handler.send_response = statuses.append
    handler.send_header = lambda *args: None
    handler.end_headers = lambda: None
    handler.do_GET()
    assert statuses == [200]
    assert b'"status": "ok"' in handler.wfile.getvalue()
    assert b'"app": "circuit-alpha"' in handler.wfile.getvalue()


def test_post_rejects_cross_origin_and_non_json(monkeypatch):
    monkeypatch.setattr(web_app, "APP_STATE", SimpleNamespace(auth=TokenAuth("")))

    def post(headers):
        handler = object.__new__(web_app.RogueCircuitRequestHandler)
        handler.path = "/api/bot/start"
        handler.headers = headers
        handler.server = SimpleNamespace(server_address=("127.0.0.1", 8765))
        handler.rfile = BytesIO(b"{}")
        handler.wfile = BytesIO()
        statuses = []
        handler.send_response = statuses.append
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        handler.do_POST()
        return statuses

    assert post({"Host": "evil.test:8765", "Content-Type": "application/json"}) == [403]
    assert post({"Host": "127.0.0.1:8765", "Origin": "https://evil.test", "Content-Type": "application/json"}) == [403]
    assert post({"Host": "127.0.0.1:8765", "Content-Type": "text/plain"}) == [415]
    assert post({"Host": "127.0.0.1:8765", "Content-Type": "application/json", "Content-Length": "65537"}) == [413]


def test_state_api_requires_token_for_get_and_head(monkeypatch):
    calls = []
    monkeypatch.setattr(web_app, "APP_STATE", SimpleNamespace(
        auth=TokenAuth("configured-token"),
        state=lambda: calls.append("state") or {"ready": True},
    ))

    def handler(headers):
        instance = object.__new__(web_app.RogueCircuitRequestHandler)
        instance.path = "/api/state"
        instance.headers = {"Host": "127.0.0.1:8765", **headers}
        instance.server = SimpleNamespace(server_address=("127.0.0.1", 8765))
        instance.wfile = BytesIO()
        statuses = []
        instance.send_response = statuses.append
        instance.send_header = lambda *args: None
        instance.end_headers = lambda: None
        return instance, statuses

    for method in ("do_GET", "do_HEAD"):
        denied, statuses = handler({})
        getattr(denied, method)()
        assert statuses == [401]
        assert calls == []

        allowed, statuses = handler({"X-Rogue-Token": "configured-token"})
        getattr(allowed, method)()
        assert statuses == [200]
        assert calls == (["state"] if method == "do_GET" else [])
        calls.clear()


def test_local_server_rejects_untrusted_host_on_reads_and_public_bind(monkeypatch):
    monkeypatch.setattr(web_app, "APP_STATE", SimpleNamespace(auth=TokenAuth("")))
    for method in ("do_GET", "do_HEAD"):
        handler = object.__new__(web_app.RogueCircuitRequestHandler)
        handler.path = "/api/health"
        handler.headers = {"Host": "attacker.example:8765"}
        handler.server = SimpleNamespace(server_address=("127.0.0.1", 8765))
        handler.wfile = BytesIO()
        statuses = []
        handler.send_response = statuses.append
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        getattr(handler, method)()
        assert statuses == [403]

    with pytest.raises(ValueError, match="loopback"):
        web_app.run(host="0.0.0.0", port=0)

from ai.strategy_analysis import StrategyDecision
from live.trader import StrategyPerformanceSnapshot, TradeCycleEvent
from optimization.result import OptimizationResult
from validation.walk_forward import WalkForwardValidator


def test_limited_live_cycle_rechecks_readiness(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.trader.set_execution_mode("limited_live")
    with pytest.raises(RuntimeError, match="Live trading is locked"):
        center.run_one_cycle()


def test_live_readiness_surfaces_sampled_equity_breach_without_unlock(tmp_path, monkeypatch):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    monkeypatch.setattr(center.ledger, "live_equity_window", lambda: {
        "coverage_complete": True,
        "sampled_daily_loss_percent": 99.0,
        "sampled_drawdown_percent": 99.0,
        "authority_blockers": ["Sampled observations are not authoritative."],
    })
    readiness = center.live_readiness()
    assert readiness["ready"] is False
    assert any("Observed 24-hour equity loss" in reason for reason in readiness["reasons"])
    assert any("Observed 24-hour equity drawdown" in reason for reason in readiness["reasons"])
    assert any("baselines are unavailable" in reason for reason in readiness["reasons"])


def test_live_readiness_excludes_shadow_evidence_without_current_strategy(tmp_path, monkeypatch):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    monkeypatch.setattr(center.ledger, "shadow_observations", lambda **kwargs: [{
        "symbol": "BTC/USD", "strategy_version_hash": "retired-version",
        "valid": 1, "cost_rate": 0.01, "net_return": 0.03,
        "resolved_at": "2026-01-01T00:00:00+00:00", "preview_version": 2,
    }])
    report = center.live_readiness()["shadow_validation"]
    assert report["resolved_samples"] == 0
    assert report["legacy_samples"] == 1


def test_dashboard_keeps_historical_market_health_out_of_live_candidates(tmp_path, monkeypatch):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.trader.symbols = ["BTC/USD"]
    old_outcomes = [{
        "symbol": "BTC/USD", "strategy_version_hash": "retired-version",
        "net_return": 0.02, "resolved_at": "2026-01-01T00:00:00+00:00",
        "preview_version": 2,
    } for _ in range(5)]
    monkeypatch.setattr(center.ledger, "shadow_observations", lambda **kwargs: old_outcomes)
    monkeypatch.setattr(center.ledger, "trades", lambda **kwargs: [])

    state = center.state()
    assert state["market_health"][0]["status"] == "healthy"
    assert state["live_candidates"][0]["health_status"] == "unrated"
    assert state["live_candidates"][0]["eligible"] is False


def test_auto_equity_checks_default_off_and_require_connected_vault(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    assert center.state()["equity_schedule"]["enabled"] is False
    with pytest.raises(RuntimeError, match="Connect Kraken"):
        center.set_auto_equity_checks({"enabled": True})
    center.credential_vault.store_kraken_credentials("key", "secret")
    result = center.set_auto_equity_checks({"enabled": True})
    assert result["equity_schedule"]["enabled"] is True
    assert result["live_readiness"]["ready"] is False
    assert center.ledger.live_equity_history()["check_count"] == 0
    assert center.set_auto_equity_checks({"enabled": False})["equity_schedule"]["enabled"] is False


def test_read_only_live_account_check_never_submits_order(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    reads = []

    class ReadOnlyClient:
        has_credentials = True

        def fetch_balance(self):
            reads.append("balance")
            return {"total": {"USD": 10}, "free": {"USD": 10}}

        def fetch_open_orders(self):
            reads.append("open_orders")
            return []

    center.client = ReadOnlyClient()
    center.trader.execution_safety.inspect_permissions = lambda client: SimpleNamespace(
        checked=True, safe_for_live=True, message="Permissions verified.",
    )
    result = center.check_live_account_readiness()["account_check"]
    assert reads == ["balance", "open_orders", "balance"]
    assert result["permissions_safe"] is True
    assert result["account_stable"] is True
    assert result["equity_usd"] == 10
    assert result["ready"] is False
    assert any("baselines" in reason for reason in result["reasons"])
    assert result["check_groups"]["Risk history"]
    assert result["check_groups"]["Deployment"]
    assert center.trader.mode == "paper"


def test_state_separates_kraken_and_paper_value_sources(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.ledger.record_snapshot(25, 5, 20, source="kraken")
    center.ledger.record_snapshot(10050, 8000, 2050, source="browser_paper_trader")
    state = center.state()
    assert state["snapshots"][0]["total_value"] == 25
    assert state["paper_snapshots"][0]["total_value"] == 10050
    assert state["allocation"]["equity"] == center.trader.portfolio.account_value()
    assert state["live_readiness"]["check_groups"]["Strategy"]


def test_read_only_live_account_check_rejects_changed_balance(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )

    class ChangingClient:
        has_credentials = True
        reads = 0

        def fetch_balance(self):
            self.reads += 1
            cash = 10 if self.reads == 1 else 9
            return {"total": {"USD": cash}, "free": {"USD": cash}}

        def fetch_open_orders(self):
            return []

    center.client = ChangingClient()
    center.trader.execution_safety.inspect_permissions = lambda client: SimpleNamespace(
        checked=True, safe_for_live=True, message="Permissions verified.",
    )
    result = center.check_live_account_readiness()["account_check"]
    assert result["account_checked"] is True
    assert result["account_stable"] is False
    assert result["equity_usd"] is None
    assert any("rechecking Kraken balances" in reason for reason in result["reasons"])
    assert result["ready"] is False
    assert center.ledger.live_risk_decisions() == []


def test_read_only_live_account_check_reports_no_available_usd(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )

    class NoUsdClient:
        has_credentials = True

        def fetch_balance(self):
            return {"total": {"BTC": 0.01}, "free": {"BTC": 0.01}}

        def fetch_open_orders(self):
            return []

        def fetch_ticker(self, symbol):
            return {"bid": 100, "fetched_at_ms": time_ns() // 1_000_000}

    center.client = NoUsdClient()
    center.trader.execution_safety.inspect_permissions = lambda client: SimpleNamespace(
        checked=True, safe_for_live=True, message="Permissions verified.",
    )
    result = center.check_live_account_readiness()["account_check"]
    assert result["account_stable"] is True
    assert result["free_cash_usd"] == 0
    assert "No available Kraken USD for a first live buy." in result["reasons"]
    assert result["ready"] is False


def test_manual_walk_forward_uses_closed_candles_and_never_promotes(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.trader.symbols = ["BTC/USD"]
    frame = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=241, freq="5min"),
        "close": [100 + 8 * math.sin(index / 5) for index in range(241)],
    })
    center.trader._fetch_market_frame = lambda symbol: frame

    class FixedOptimizer:
        def optimize(self, train):
            return [OptimizationResult(
                fast_ema=10, slow_ema=30, rsi_period=10,
                buy_rsi=55, sell_rsi=45, trades=5,
                win_rate=0.5, net_profit=1, drawdown=0.1,
            )]

    center.walk_forward_validator = WalkForwardValidator(optimizer=FixedOptimizer())
    center.state = lambda: {"walk_forward_reports": center.ledger.walk_forward_reports()}
    result = center.run_walk_forward_validation({"symbol": "BTC/USD"})
    report = result["walk_forward_reports"][0]["report"]
    assert report["data_end"] == frame.iloc[-2]["timestamp"].tz_localize("UTC").isoformat()
    assert report["promotion_eligible"] is False
    assert {row["stage"] for row in center.ledger.strategy_versions()} == {"RESEARCH"}
    assert center.trader.mode == "paper"
    assert len(center.run_walk_forward_validation({"symbol": "BTC/USD"})["walk_forward_reports"]) == 1
    assert center.walk_forward_lock.acquire(blocking=False)
    try:
        with pytest.raises(RuntimeError, match="already running"):
            center.run_walk_forward_validation({"symbol": "BTC/USD"})
    finally:
        center.walk_forward_lock.release()


def test_manual_walk_forward_rejects_incomplete_candles_without_saving(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.trader.symbols = ["BTC/USD"]
    center.trader._fetch_market_frame = lambda symbol: pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=100, freq="5min"),
        "close": [100] * 100,
    })
    with pytest.raises(ValueError, match="closed candles"):
        center.run_walk_forward_validation({"symbol": "BTC/USD"})
    assert center.ledger.walk_forward_reports() == []
    assert center.ledger.strategy_versions() == []


def test_explicit_kraken_equity_check_records_only_complete_history(tmp_path, monkeypatch):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    observed = time_ns() // 1_000_000

    class Client:
        def __init__(self):
            self.fail = True
            self.ledger_reads = 0
            self.balance_reads = 0

        def fetch_balance(self):
            self.balance_reads += 1
            return {"total": {"USD": 100}, "free": {"USD": 100}}

        def fetch_ledger_entries(self, start, end):
            self.ledger_reads += 1
            assert start < end
            if self.fail:
                raise RuntimeError("incomplete ledger page")
            return []

    client = Client()
    center.client = client
    monkeypatch.setattr(
        center.trader.live_risk_engine, "collect",
        lambda *args: {
            "observed_at_ms": observed, "equity_usd": 100, "cash_usd": 100,
            "total_by_asset": {"USD": 100}, "free_by_asset": {"USD": 100},
        },
    )
    monkeypatch.setattr(center, "state", lambda: {"live_equity_history": center.ledger.live_equity_history()})
    with pytest.raises(RuntimeError, match="reading Kraken ledger history.*No checkpoint was recorded"):
        center.check_live_equity_history()
    assert center.ledger.live_equity_history()["check_count"] == 0

    client.fail = False
    result = center.check_live_equity_history()
    assert result["live_equity_history"]["check_count"] == 1
    assert result["live_equity_history"]["risk_authoritative"] is False
    assert client.ledger_reads == 3
    assert client.balance_reads == 4


def test_equity_check_rejects_net_zero_ledger_change_between_reads(tmp_path, monkeypatch):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    observed = time_ns() // 1_000_000

    class Client:
        ledger_reads = 0

        def fetch_balance(self):
            return {"total": {"USD": 100}, "free": {"USD": 100}}

        def fetch_ledger_entries(self, start, end):
            self.ledger_reads += 1
            if self.ledger_reads == 1:
                return []
            return [
                {"id": "trade-out", "type": "trade", "asset": "ZUSD", "amount": "-1", "time": (observed - 1000) / 1000},
                {"id": "trade-in", "type": "trade", "asset": "ZUSD", "amount": "1", "time": (observed - 1000) / 1000},
            ]

    center.client = Client()
    monkeypatch.setattr(center.trader.live_risk_engine, "collect", lambda *args: {
        "observed_at_ms": observed, "equity_usd": 100, "cash_usd": 100,
        "total_by_asset": {"USD": 100}, "free_by_asset": {"USD": 100},
    })
    with pytest.raises(RuntimeError, match="rechecking Kraken ledger history.*No checkpoint was recorded"):
        center.check_live_equity_history()
    assert center.ledger.live_equity_history()["check_count"] == 0


def test_equity_check_fetches_only_recent_ledger_window_after_old_checkpoint(tmp_path, monkeypatch):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    observed = time_ns() // 1_000_000
    hour = 3_600_000
    center.ledger.record_live_equity_check(
        observed_at_ms=observed - 26 * hour, equity_usd=100, cash_usd=100,
        coverage_start_ms=observed - 26 * hour - 1000, entries=[],
    )

    class Client:
        def fetch_balance(self):
            return {"total": {"USD": 100}, "free": {"USD": 100}}

        def fetch_ledger_entries(self, start, end):
            assert observed // 1000 - 25 * 3600 - 2 <= start <= observed // 1000 - 25 * 3600
            assert end > observed // 1000
            return []

    center.client = Client()
    monkeypatch.setattr(center.trader.live_risk_engine, "collect", lambda *args: {
        "observed_at_ms": observed, "equity_usd": 100, "cash_usd": 100,
        "total_by_asset": {"USD": 100}, "free_by_asset": {"USD": 100},
    })
    monkeypatch.setattr(center, "state", lambda: {"live_equity_history": center.ledger.live_equity_history()})
    result = center.check_live_equity_history()
    assert result["live_equity_history"]["check_count"] == 2
    assert result["live_equity_history"]["risk_authoritative"] is False


def test_equity_check_covers_fractional_observation_second_and_rejects_later_event(tmp_path, monkeypatch):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    observed = 100_001_500

    class Client:
        event_time = 100_001.234

        def fetch_balance(self):
            return {"total": {"USD": 110}, "free": {"USD": 110}}

        def fetch_ledger_entries(self, start, end):
            assert start < self.event_time < end
            assert end >= 100_003
            return [{
                "id": "L-deposit", "type": "deposit", "asset": "ZUSD",
                "amount": "10", "time": self.event_time,
            }]

    client = Client()
    center.client = client
    monkeypatch.setattr(
        center.trader.live_risk_engine, "collect",
        lambda *args: {
            "observed_at_ms": observed, "equity_usd": 110, "cash_usd": 110,
            "total_by_asset": {"USD": 110}, "free_by_asset": {"USD": 110},
        },
    )
    monkeypatch.setattr(center, "state", lambda: {"live_equity_history": center.ledger.live_equity_history()})
    center.check_live_equity_history()
    assert center.ledger.live_equity_history()["external_flow_count"] == 1

    client.event_time = 100_001.8
    with pytest.raises(ValueError, match="timestamp is inconsistent"):
        center.check_live_equity_history()
    assert center.ledger.live_equity_history()["check_count"] == 1


@pytest.mark.parametrize("second_balance", [
    {"total": {"USD": 101}, "free": {"USD": 101}},
    {"total": {"USD": 100}, "free": {"USD": 99}},
    None,
])
def test_equity_check_discards_checkpoint_if_balances_move_during_ledger_read(
    tmp_path, monkeypatch, second_balance,
):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    observed = time_ns() // 1_000_000

    class Client:
        reads = 0

        def fetch_balance(self):
            self.reads += 1
            return (
                {"total": {"USD": 100}, "free": {"USD": 100}}
                if self.reads == 1 else second_balance
            )

        def fetch_ledger_entries(self, start, end):
            return []

    client = Client()
    center.client = client
    monkeypatch.setattr(
        center.trader.live_risk_engine, "collect",
        lambda *args: {
            "observed_at_ms": observed, "equity_usd": 100, "cash_usd": 100,
            "total_by_asset": {"USD": 100}, "free_by_asset": {"USD": 100},
        },
    )
    with pytest.raises(RuntimeError, match="rechecking Kraken balances.*No checkpoint was recorded"):
        center.check_live_equity_history()
    assert client.reads == 2
    assert center.ledger.live_equity_history()["check_count"] == 0


def test_live_readiness_blocks_prior_session_order_intent(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.ledger.begin_live_order(
        "old-session", "ca-existing", "BTC/USD", "buy", 0.01, 2,
    )
    center.ledger.update_live_order("ca-existing", "observed", "kraken-1")
    state = center.state()
    reasons = state["live_readiness"]["reasons"]
    assert any("daily-loss and drawdown baselines" in reason for reason in reasons)
    assert state["live_execution_telemetry"][0]["submit_to_ack_ms"] is None
    assert any("prior-session orders" in reason for reason in reasons)
    assert state["execution_safety"]["live_order_journal"] == {
        "attempts": 1,
        "uncertain": 0,
        "awaiting_reconciliation": True,
        "resolved_no_fill": 0,
        "reviewable": [{
            "client_order_id": "ca-existing",
            "symbol": "BTC/USD",
            "status": "observed",
        }],
        "latest_checks": [],
        "reconciliation_events": [],
    }


def test_explicit_zero_fill_resolution_requires_fresh_terminal_match(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.ledger.begin_live_order("old-session", "ca-1", "BTC/USD", "buy", 0.01, 2)
    center.ledger.update_live_order("ca-1", "uncertain", "kraken-1")

    class Client:
        calls = 0
        status = "open"
        filled = 0
        client_id = "ca-1"
        trades = []

        def fetch_order(self, order_id, symbol):
            self.calls += 1
            return {
                "id": order_id, "clientOrderId": self.client_id,
                "symbol": symbol, "side": "buy", "amount": 0.01,
                "status": self.status, "filled": self.filled,
                "trades": self.trades,
            }

    center.client = Client()
    payload = {"client_order_id": "ca-1"}
    for status, filled, client_id, trades in [
        ("open", 0, "ca-1", []),
        ("canceled", 0.001, "ca-1", ["trade-1"]),
        ("canceled", 0, "other-client", []),
        ("canceled", 0, "ca-1", ["trade-1"]),
    ]:
        center.client.status = status
        center.client.filled = filled
        center.client.client_id = client_id
        center.client.trades = trades
        with pytest.raises(RuntimeError, match="lock unchanged"):
            center.resolve_canceled_live_order(payload)
        assert center.ledger.live_order_intents()[0]["status"] == "uncertain"

    center.client.trades = []
    result = center.resolve_canceled_live_order(payload)
    assert center.client.calls == 5
    assert result["execution_safety"]["live_order_journal"]["resolved_no_fill"] == 1
    assert result["execution_safety"]["live_order_journal"]["awaiting_reconciliation"] is False
    assert center.ledger.live_order_intents()[0]["status"] == "reconciled_no_fill"
    assert center.ledger.audit_log()[0]["action"] == "live_order_zero_fill_reconciled"
    assert center.ledger.live_order_block_reason("new-session", 2) == ""
    assert result["live_readiness"]["ready"] is False
    with pytest.raises(ValueError, match="No unresolved order"):
        center.resolve_canceled_live_order(payload)


def test_zero_fill_resolution_rejects_missing_id_and_lookup_error(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.ledger.begin_live_order("old-session", "ca-1", "BTC/USD", "buy", 0.01, 2)
    center.ledger.update_live_order("ca-1", "uncertain")
    with pytest.raises(ValueError, match="no Kraken ID"):
        center.resolve_canceled_live_order({"client_order_id": "ca-1"})
    assert center.ledger.live_order_block_reason("new-session", 2)


def test_read_only_reconciliation_preserves_live_lock(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.ledger.begin_live_order("old-session", "ca-1", "BTC/USD", "buy", 0.01, 2)
    center.ledger.update_live_order("ca-1", "observed", "kraken-1")

    class Client:
        def fetch_order(self, order_id, symbol):
            assert (order_id, symbol) == ("kraken-1", "BTC/USD")
            return {"id": order_id, "symbol": symbol, "side": "buy", "amount": 0.01,
                    "status": "closed", "filled": 0.01}

    center.client = Client()
    report = center.reconcile_live_orders()
    assert report["orders"][0]["verified"] is True
    assert report["orders"][0]["filled"] == 0.01
    assert report["live_locked"] is True
    assert center.ledger.live_order_intents()[0]["status"] == "observed"
    assert center.ledger.live_order_block_reason("new-session", 2)
    checks = center.state()["execution_safety"]["live_order_journal"]["latest_checks"]
    assert len(checks) == 1
    assert checks[0]["verified"] == 1
    assert checks[0]["exchange_status"] == "closed"
    reopened = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    assert reopened.state()["execution_safety"]["live_order_journal"]["latest_checks"] == checks
    assert reopened.ledger.live_order_block_reason("new-session", 2)


def test_reconciliation_keeps_unknown_and_mismatched_orders_unverified(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.ledger.begin_live_order("old-session", "ca-1", "BTC/USD", "buy", 0.01, 2)
    assert center.reconcile_live_orders()["orders"][0]["verified"] is False
    center.ledger.update_live_order("ca-1", "observed", "kraken-1")

    class Client:
        def fetch_order(self, order_id, symbol):
            return {"id": order_id, "symbol": symbol, "side": "sell", "amount": 0.01,
                    "status": "closed", "filled": 0.01}

    center.client = Client()
    assert center.reconcile_live_orders()["orders"][0]["verified"] is False
    assert center.ledger.live_order_block_reason("new-session", 2)

    def failed_lookup(order_id, symbol):
        raise RuntimeError("private Kraken details")

    center.client.fetch_order = failed_lookup
    report = center.reconcile_live_orders()
    assert report["orders"][0]["verified"] is False
    assert "private Kraken details" not in report["orders"][0]["reason"]
    checks = center.ledger.latest_live_order_checks()
    assert len(checks) == 1
    assert checks[0]["verified"] == 0
    assert "private Kraken details" not in checks[0]["reason"]
    with center.ledger._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM live_order_checks").fetchone()[0] == 3


def test_reconciliation_verifies_order_linked_fills_and_balance_coverage(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3", tmp_path / "vault.json", tmp_path / "vault.key",
    )
    center.ledger.begin_live_order(
        "old-session", "ca-1", "BTC/USD", "buy", 0.01, 2,
        base_balance_before=0.01,
    )
    center.ledger.update_live_order("ca-1", "observed", "kraken-1")

    class Client:
        balance = 0.02
        trades = [
            {"id": "trade-1", "order": "kraken-1", "symbol": "BTC/USD",
             "side": "buy", "amount": 0.004, "price": 100, "timestamp": 1000,
             "fee": {"currency": "USD", "cost": 0.01}},
            {"id": "trade-2", "order": "kraken-1", "symbol": "BTC/USD",
             "side": "buy", "amount": 0.006, "price": 100, "timestamp": 2000,
             "fee": {"currency": "USD", "cost": 0.01}},
        ]

        def fetch_order(self, order_id, symbol):
            return {"id": order_id, "symbol": symbol, "side": "buy", "amount": 0.01,
                    "status": "closed", "filled": 0.01,
                    "trades": [{"id": "trade-1"}, {"id": "trade-2"}]}

        def fetch_order_trades(self, order_id, symbol, trade_ids):
            assert trade_ids == [{"id": "trade-1"}, {"id": "trade-2"}]
            return self.trades

        def fetch_balance(self):
            return {"total": {"XXBT": self.balance, "USD": 10}}

    center.client = Client()
    report = center.reconcile_live_orders()["orders"][0]
    assert report["verified"] is True
    assert report["fills_verified"] is True
    assert report["fill_amount"] == pytest.approx(0.01)
    assert report["position_covered"] is True
    assert report["base_balance_before"] == 0.01
    assert report["balance_delta"] == pytest.approx(0.01)
    assert report["movement_consistent"] is True
    assert report["fill_ingestion"] == "2 new fill(s)"
    assert center.ledger.live_positions()[0]["quantity"] == pytest.approx(0.01)
    assert center.ledger.live_positions()[0]["cost_basis"] == pytest.approx(1.02)
    assert center.ledger.latest_live_order_checks()[0]["fills_verified"] == 1
    assert center.ledger.live_order_block_reason("new-session", 2)

    center.client.balance = 0.002
    report = center.reconcile_live_orders()["orders"][0]
    assert report["fills_verified"] is True
    assert report["fill_ingestion"] == "already recorded"
    assert report["position_covered"] is False
    assert report["movement_consistent"] is False

    center.client.trades = [center.client.trades[0], center.client.trades[0]]
    report = center.reconcile_live_orders()["orders"][0]
    assert report["fills_verified"] is False
    assert report["position_covered"] is False

    center.client.trades = [
        {**trade, "fee": {"currency": "BTC", "cost": 0.0001}}
        for trade in Client.trades
    ]
    center.client.balance = 0.0198
    report = center.reconcile_live_orders()["orders"][0]
    assert report["fills_verified"] is True
    assert report["movement_consistent"] is True
    assert report["fill_ingestion"].startswith("blocked:")

    center.client.trades = [
        {key: value for key, value in trade.items() if key != "fee"}
        for trade in Client.trades
    ]
    center.client.balance = 0.02
    report = center.reconcile_live_orders()["orders"][0]
    assert report["fills_verified"] is True
    assert report["movement_consistent"] is False


def test_web_command_center_tracks_browser_ledger_state(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )

    state = center.add_deposit({
        "amount": 1_000,
        "note": "initial",
    })
    center.ledger.record_snapshot(
        total_value=1_200,
        cash_value=200,
        positions_value=1_000,
        source="kraken",
    )
    state = center.state()

    assert state["summary"]["deposits"] == 1_000
    assert state["summary"]["current_value"] == 1_200
    assert state["summary"]["net_growth"] == 200
    assert state["snapshots"][-1]["source"] == "kraken"
    assert state["chart_data"]["net_growth"] == 200
    assert state["live_readiness"]["ready"] is False
    assert "paper_validation" in state["live_readiness"]
    assert "shadow_validation" in state["live_readiness"]
    assert "candidate_validation" in state["live_readiness"]
    assert state["live_readiness"]["eligible_candidate_count"] == 0
    assert state["execution_safety"]["live_order_journal"]["attempts"] == 0
    assert "live_candidates" in state
    assert state["live_readiness"]["shadow_validation"]["passed"] is False
    assert state["shadow_observations"] == []
    assert state["market_health"] == []
    assert state["audit_log"][0]["action"] == "deposit_added"
    assert state["deployment_mode"]["name"] in {
        "local",
        "paper",
        "live_locked",
        "live_enabled",
        "maintenance",
    }


def test_web_command_center_settings_and_emergency_stop(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )

    state = center.apply_settings({
        "max_order_notional": 300,
        "min_signal_confidence": 0.8,
        "loop_seconds": 5,
        "max_open_positions": 4,
        "max_portfolio_exposure": 0.4,
        "max_asset_exposure": 0.12,
        "min_cash_reserve": 0.25,
    })

    assert state["controls"]["max_order_notional"] == 300
    assert state["controls"]["min_signal_confidence"] == 0.8
    assert state["controls"]["loop_seconds"] == 5
    assert state["allocation"]["max_open_positions"] == 4
    assert state["allocation"]["max_portfolio_exposure"] == 0.4
    assert state["allocation"]["max_asset_exposure"] == 0.12
    assert state["allocation"]["min_cash_reserve"] == 0.25

    state = center.emergency_stop()

    assert state["service"]["emergency_stop"] is True
    assert state["audit_log"][0]["action"] == "emergency_stop"


def test_web_command_center_stores_credentials_without_exposing_them(
    tmp_path,
):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )

    state = center.store_credentials({
        "api_key": "key-value",
        "api_secret": "secret-value",
    })

    raw = (tmp_path / "vault.json").read_text(encoding="utf-8")

    assert "secret-value" not in raw
    assert state["credential_status"]["kraken_configured"] is True
    assert state["live_readiness"]["credentials_configured"] is True
    assert "secret-value" not in str(state)


def test_web_command_center_live_readiness_explains_locked_state(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )

    readiness = center.state()["live_readiness"]

    assert readiness["ready"] is False
    assert readiness["deployment_allows_live"] is False
    assert readiness["paper_validation"]["cycles"] == 0
    assert readiness["paper_validation"]["passed"] is False
    assert any(
        "Deployment mode" in reason
        for reason in readiness["reasons"]
    )


def test_web_command_center_persists_shadow_mode(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.credential_vault.store_kraken_credentials("key", "secret")

    state = center.set_execution_mode({"mode": "shadow"})

    assert state["execution_safety"]["mode"] == "shadow"
    assert center.ledger.get_setting("execution_mode", "") == "shadow"


def test_web_command_center_persists_daily_paper_schedule(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )

    state = center.apply_daily_schedule({
        "enabled": True,
        "time": "07:30",
        "cycles": 18,
        "auto_scan": True,
        "scan_limit": 10,
        "active_limit": 4,
        "auto_shadow": True,
        "shadow_cycles": 5,
    })

    assert state["daily_schedule"]["enabled"] is True
    assert state["daily_schedule"]["time"] == "07:30"
    assert state["daily_schedule"]["cycles"] == 18
    assert state["daily_schedule"]["auto_scan"] is True
    assert state["daily_schedule"]["scan_limit"] == 10
    assert state["daily_schedule"]["active_limit"] == 4
    assert state["daily_schedule"]["auto_shadow"] is True
    assert state["daily_schedule"]["shadow_cycles"] == 5
    assert center.ledger.get_setting("daily_paper_enabled") == "1"
    assert center.ledger.get_setting("daily_auto_shadow") == "1"
    assert center.ledger.get_setting("daily_shadow_cycles") == "5"


def test_completed_daily_paper_session_schedules_shadow_followup(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    scheduled = []
    center._scheduled_session_phase = "paper"
    center.ledger.set_setting("pending_shadow_cycles", 4)
    center._schedule_shadow_followup = scheduled.append

    center._service_stopped()

    assert scheduled == [4]
    assert center._scheduled_session_phase == ""


def test_shadow_followup_runs_without_orders_then_returns_to_paper(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.credential_vault.store_kraken_credentials("key", "secret")

    class FakeService:
        def __init__(self):
            self.started_cycles = None

        def is_running(self):
            return False

        def start(self, max_cycles=None):
            self.started_cycles = max_cycles
            return True

    service = FakeService()
    center.service = service

    center._start_shadow_followup(3)

    assert service.started_cycles == 3
    assert center.trader.execution_mode == "shadow"
    assert center._scheduled_session_phase == "shadow"

    center._service_stopped()

    assert center.trader.execution_mode == "paper"
    assert center.ledger.get_setting("pending_shadow_cycles") == "0"


def test_shadow_followup_skips_without_credentials(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.ledger.set_setting("pending_shadow_cycles", 3)

    center._start_shadow_followup(3)

    assert center.trader.execution_mode == "paper"
    assert center.ledger.get_setting("pending_shadow_cycles") == "0"
    assert "credentials missing" in center.ledger.alerts(limit=1)[0]["message"]


def test_stop_during_scheduled_scan_prevents_bot_start(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.ledger.set_setting("daily_paper_auto_scan", 1)
    started = []
    center.service.start = lambda max_cycles=None: started.append(max_cycles) or True

    def scan_then_stop(*_):
        center.stop_service()
        return [], ["BTC/USD"]

    center._perform_market_scan = scan_then_stop

    result = center._start_daily_paper_session(12, "2026-09-27")

    assert "stopped" in result
    assert started == []
    assert center.ledger.get_setting("pending_shadow_cycles", "0") == "0"


def test_market_cycle_does_not_block_dashboard_state(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    entered = threading.Event()
    release = threading.Event()

    def slow_cycle():
        entered.set()
        release.wait(timeout=1)
        return []

    center.trader.run_once = slow_cycle
    worker = threading.Thread(target=center.run_one_cycle)
    worker.start()
    assert entered.wait(timeout=1)

    state = center.state()
    release.set()
    worker.join(timeout=1)

    assert state["service"]["running"] is False
    assert worker.is_alive() is False


def test_web_command_center_restores_paper_runtime(tmp_path):
    ledger_path = tmp_path / "ledger.sqlite3"
    center = WebCommandCenter(
        ledger_path,
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.trader.portfolio.cash = 9_500
    center.trader.cycles = 7
    center.paper_evidence.update({
        "cycles": 6,
        "total_events": 18,
        "executed_events": 3,
        "opportunity_events": 5,
    })
    center._save_paper_runtime()

    restored = WebCommandCenter(
        ledger_path,
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    state = restored.state()

    assert state["paper_runtime"]["restored"] is True
    assert state["paper_runtime"]["cycles"] == 6
    assert restored.trader.portfolio.cash == 9_500
    assert state["live_readiness"]["paper_validation"]["cycles"] == 6


def test_paper_readiness_counts_only_complete_fresh_market_cycles(tmp_path):
    ledger_path = tmp_path / "ledger.sqlite3"
    center = WebCommandCenter(
        ledger_path,
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.trader.symbols = ["BTC/USD", "ETH/USD"]
    healthy = TradeCycleEvent(
        symbol="BTC/USD",
        action="HOLD",
        confidence=0.0,
        price=100.0,
        strategy="Momentum",
        executed=False,
        mode="paper",
    )
    failed = TradeCycleEvent(
        symbol="ETH/USD",
        action="HOLD",
        confidence=0.0,
        price=0.0,
        strategy="MarketError",
        executed=False,
        mode="paper",
    )
    center.trader.run_once = lambda: [healthy, failed]

    center.run_one_cycle()

    assert center.paper_evidence["cycles"] == 0
    assert center.paper_evidence["unverified_cycles"] == 1
    assert len(center.ledger.decisions()) == 2

    center.trader.run_once = lambda: [healthy, TradeCycleEvent(
        symbol="ETH/USD",
        action="HOLD",
        confidence=0.0,
        price=200.0,
        strategy="Momentum",
        executed=False,
        mode="paper",
    )]
    center.run_one_cycle()

    assert center.paper_evidence["cycles"] == 1
    assert center.paper_evidence["total_events"] == 2
    assert center.paper_evidence["unverified_cycles"] == 1
    restored = WebCommandCenter(
        ledger_path,
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    assert restored.paper_evidence["cycles"] == 1
    assert restored.paper_evidence["unverified_cycles"] == 1


def test_paper_buy_gate_diagnostics_count_only_qualified_cycles(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.trader.symbols = ["BTC/USD"]
    center.trader.strategy_performance["BTC/USD"] = StrategyPerformanceSnapshot(
        symbol="BTC/USD", strategy="Momentum", score=1,
        net_profit=2, win_rate=0.6, drawdown=0.01, trades=3,
        rationale="Test result.",
    )
    buy = TradeCycleEvent(
        symbol="BTC/USD", action="BUY", confidence=0.8, price=100,
        strategy="Momentum", executed=False, opportunity=True, mode="paper",
    )
    center.trader.run_once = lambda: [buy]
    center.run_one_cycle()
    diagnostics = center.live_readiness()["paper_signal_diagnostics"]
    assert diagnostics == {
        "buy_signals": 1,
        "confident_buy_signals": 1,
        "backtest_profit_gate_buys": 1,
        "qualified_win_rate_buys": 1,
        "opportunity_events": 1,
    }

    center.trader.last_cycle_note = "Partial cycle."
    center.run_one_cycle()
    assert center.live_readiness()["paper_signal_diagnostics"] == diagnostics

    center.trader.last_cycle_note = ""
    center.trader.run_once = lambda: [replace(buy, opportunity=False)]
    center.trader.strategy_performance["BTC/USD"].net_profit = -1
    center.run_one_cycle()
    assert center.paper_evidence["buy_signals"] == 2
    assert center.paper_evidence["backtest_profit_gate_buys"] == 1

    center.trader.strategy_performance["BTC/USD"].net_profit = 2
    center.trader.strategy_performance["BTC/USD"].win_rate = 0.2
    center.run_one_cycle()
    assert center.paper_evidence["backtest_profit_gate_buys"] == 2
    assert center.paper_evidence["qualified_win_rate_buys"] == 1
    assert center.paper_evidence["opportunity_events"] == 1


def test_shadow_cycle_records_actionable_buy_without_opportunity_label(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.trader.set_execution_mode("shadow")
    center.trader.decisions["BTC/USD"] = StrategyDecision(
        result=OptimizationResult(
            fast_ema=10, slow_ema=30, rsi_period=14, buy_rsi=60,
            sell_rsi=40, trades=12, win_rate=0.6, net_profit=2,
            drawdown=0.05,
        ),
        score=1.0,
        rationale="Test configuration.",
    )
    center.trader.last_order_previews["BTC/USD"] = {
        "valid": True,
        "notional": 5.0,
        "estimated_fee": 0.04,
        "estimated_slippage": 0.01,
    }
    center.trader.run_once = lambda: [TradeCycleEvent(
        symbol="BTC/USD",
        action="BUY",
        confidence=0.8,
        price=50_000,
        strategy="Momentum",
        executed=False,
        quantity=0.0001,
        reason="Shadow BUY validated; no Kraken order sent.",
        order_id="ca-test",
        order_status="validated",
        mode="shadow",
        opportunity=False,
    )]

    center.run_one_cycle()

    rows = center.ledger.shadow_observations()
    assert len(rows) == 1
    assert rows[0]["symbol"] == "BTC/USD"
    assert rows[0]["valid"] == 1
    assert rows[0]["preview_version"] == 2
    assert rows[0]["cost_rate"] == 0.01
    assert rows[0]["strategy_version_hash"] == center.trader.decisions["BTC/USD"].identity()["version_hash"]
    assert center.ledger.strategy_versions()[0]["stage"] == "RESEARCH"
    assert "No current strategy configuration" in " ".join(center.live_readiness()["reasons"])
    assert center.state()["strategy_versions"][0]["version_hash"] == rows[0]["strategy_version_hash"]
    center.ledger.resolve_shadow_observations("BTC/USD", 51_000)
    center.trader.symbols = ["BTC/USD"]
    assert center._live_candidates()[0].resolved_samples == 1
    assert center.live_readiness()["shadow_validation"]["resolved_samples"] == 1
    center.trader.decisions["BTC/USD"].result.fast_ema = 11
    assert center._live_candidates()[0].resolved_samples == 0
    assert center.live_readiness()["shadow_validation"]["resolved_samples"] == 0


def test_shadow_hold_does_not_record_stale_order_preview(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.trader.set_execution_mode("shadow")
    center.trader.last_order_previews["BTC/USD"] = {"valid": True}
    center.trader.run_once = lambda: [TradeCycleEvent(
        symbol="BTC/USD",
        action="HOLD",
        confidence=0.0,
        price=50_000,
        strategy="Momentum",
        executed=False,
        mode="shadow",
    )]

    center.run_one_cycle()

    assert center.ledger.shadow_observations() == []


def test_dashboard_retains_unversioned_shadow_rows_without_counting_them_for_readiness(tmp_path):
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    center.ledger.record_shadow_observation(
        symbol="BTC/USD",
        action="BUY",
        strategy="Momentum",
        confidence=0.8,
        entry_price=100,
        quantity=0.05,
        valid=True,
        cost_rate=0.01,
        preview_version=2,
    )
    center.ledger.resolve_shadow_observations("BTC/USD", 102)

    state = center.state()

    assert len(state["shadow_observations"]) == 1
    assert state["live_readiness"]["shadow_validation"]["resolved_samples"] == 0
    assert state["live_readiness"]["shadow_validation"]["legacy_samples"] == 1
