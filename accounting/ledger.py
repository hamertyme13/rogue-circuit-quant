import json
import sqlite3
from math import isfinite
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from config import (
    LIVE_CANDIDATE_EVIDENCE_WINDOW, LIVE_CANDIDATE_MIN_AVERAGE_RETURN,
    LIVE_CANDIDATE_MIN_PROFITABLE_RATE, LIVE_CANDIDATE_MIN_SHADOW_SAMPLES,
    LIVE_CANDIDATE_MIN_VALID_RATE,
)
from live.execution_safety import SHADOW_EXCHANGE_PREVIEW_VERSION
from live.strategy_registry import (
    BACKTESTED, LIMITED_LIVE_CANDIDATE, OUT_OF_SAMPLE, RESEARCH,
    SUSPENDED, strategy_identity,
)


DEPOSIT = "DEPOSIT"
WITHDRAWAL = "WITHDRAWAL"
LIVE_EQUITY_LOOKBACK_MS = 25 * 3_600_000


@dataclass
class LedgerSummary:

    deposits: float
    withdrawals: float
    net_deposits: float
    current_value: float
    net_growth: float
    growth_percent: float


@dataclass
class PortfolioSnapshot:

    timestamp: str
    total_value: float
    cash_value: float
    positions_value: float
    source: str


@dataclass
class BotControls:

    emergency_stop: bool
    max_order_notional: float
    min_signal_confidence: float
    loop_seconds: float


class InvestmentLedger:

    def __init__(self, db_path: str | Path):

        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        self._initialize()

    def add_deposit(
        self,
        amount: float,
        note: str = "",
        currency: str = "USD",
    ):

        return self._add_transaction(
            DEPOSIT,
            amount,
            note,
            currency,
        )

    def add_withdrawal(
        self,
        amount: float,
        note: str = "",
        currency: str = "USD",
    ):

        return self._add_transaction(
            WITHDRAWAL,
            amount,
            note,
            currency,
        )

    def record_trade(
        self,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        fee: float = 0.0,
        pnl: float = 0.0,
        source: str = "manual",
        mode: str = "manual",
        strategy_version_hash: str | None = None,
    ):

        if mode not in {"manual", "paper"}:
            raise ValueError("Trade mode is invalid.")
        if strategy_version_hash is not None and mode != "paper":
            raise ValueError("Only paper trades can carry strategy version evidence.")

        with self._connect() as conn:
            if strategy_version_hash is not None:
                version = conn.execute(
                    "SELECT name FROM strategy_versions WHERE version_hash = ?",
                    (strategy_version_hash,),
                ).fetchone()
                if version is None or version["name"] != source:
                    raise ValueError("Paper trade strategy version is not registered or mismatched.")
            cursor = conn.execute(
                """
                INSERT INTO trades (
                    symbol,
                    side,
                    quantity,
                    price,
                    fee,
                    pnl,
                    source,
                    mode,
                    strategy_version_hash,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    side.upper(),
                    float(quantity),
                    float(price),
                    float(fee),
                    float(pnl),
                    source,
                    mode,
                    strategy_version_hash,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def record_snapshot(
        self,
        total_value: float,
        cash_value: float = 0.0,
        positions_value: float = 0.0,
        source: str = "manual",
    ):

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO portfolio_snapshots (
                    total_value,
                    cash_value,
                    positions_value,
                    source,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    float(total_value),
                    float(cash_value),
                    float(positions_value),
                    source,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def record_decision(
        self,
        symbol: str,
        strategy: str,
        action: str,
        confidence: float,
        price: float,
        executed: bool,
        quantity: float = 0.0,
        reason: str = "",
        order_id: str = "",
        mode: str = "paper",
    ):

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO decisions (
                    symbol,
                    strategy,
                    action,
                    confidence,
                    price,
                    executed,
                    quantity,
                    reason,
                    order_id,
                    mode,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    strategy,
                    action,
                    float(confidence),
                    float(price),
                    int(executed),
                    float(quantity),
                    reason,
                    order_id,
                    mode,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def record_strategy_performance(
        self,
        symbol: str,
        strategy: str,
        score: float,
        net_profit: float,
        win_rate: float,
        drawdown: float,
        trades: int,
        rationale: str = "",
    ):

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO strategy_performance (
                    symbol,
                    strategy,
                    score,
                    net_profit,
                    win_rate,
                    drawdown,
                    trades,
                    rationale,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    strategy,
                    float(score),
                    float(net_profit),
                    float(win_rate),
                    float(drawdown),
                    int(trades),
                    rationale,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def register_strategy_version(self, identity: dict) -> str:
        """Record an immutable configuration once; never promote it automatically."""
        verified = strategy_identity(
            identity["name"], identity["model_version"], identity["parameters"],
        )
        if identity.get("version_hash") != verified["version_hash"]:
            raise ValueError("Strategy version hash does not match its parameters.")
        version_hash = verified["version_hash"]
        parameters_json = json.dumps(
            verified["parameters"], sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        )
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM strategy_versions WHERE version_hash = ?",
                (version_hash,),
            ).fetchone()
            if row is not None:
                if (
                    row["name"], row["model_version"], row["parameters_json"]
                ) != (
                    verified["name"], verified["model_version"], parameters_json
                ):
                    raise ValueError("Registered strategy identity changed.")
                return version_hash
            conn.execute(
                """
                INSERT INTO strategy_versions (
                    version_hash, name, model_version, parameters_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (version_hash, verified["name"], verified["model_version"],
                 parameters_json, self._now()),
            )
            conn.execute(
                """
                INSERT INTO strategy_promotion_events (
                    version_hash, stage, reason, evidence_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (version_hash, RESEARCH, "Configuration first observed.", "{}", self._now()),
            )
        return version_hash

    def record_strategy_stage(
        self, version_hash: str, stage: str, reason: str, evidence: dict,
    ) -> None:
        """Append reviewed evidence without changing execution mode."""
        if stage not in {BACKTESTED, OUT_OF_SAMPLE, LIMITED_LIVE_CANDIDATE, SUSPENDED}:
            raise ValueError("This strategy stage is not yet available for promotion.")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A promotion reason is required.")
        if not isinstance(evidence, dict):
            raise ValueError("Structured strategy evidence is required.")
        evidence_json = json.dumps(evidence, sort_keys=True, allow_nan=False)
        if stage == BACKTESTED:
            required = {"trades", "net_profit", "max_drawdown", "source"}
            if not required.issubset(evidence) or evidence["source"] != "backtest":
                raise ValueError("Backtest provenance and metrics are required.")
            if (
                type(evidence["trades"]) is not int or evidence["trades"] <= 0
                or any(
                    type(evidence[key]) not in {int, float}
                    or not isfinite(evidence[key])
                    for key in ("net_profit", "max_drawdown")
                )
                or not 0 <= evidence["max_drawdown"] <= 1
            ):
                raise ValueError("Backtest metrics are invalid.")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = conn.execute(
                """
                SELECT stage, created_at FROM strategy_promotion_events
                WHERE version_hash = ? ORDER BY id DESC LIMIT 1
                """,
                (version_hash,),
            ).fetchone()
            if previous is None:
                raise ValueError("Strategy version is not registered.")
            if stage == BACKTESTED and previous["stage"] != RESEARCH:
                raise ValueError("Only Research versions can enter Backtested review.")
            if stage == OUT_OF_SAMPLE:
                if previous["stage"] != BACKTESTED:
                    raise ValueError("Only Backtested versions can enter Out-of-Sample review.")
                self._validate_out_of_sample_review(conn, version_hash, evidence)
            if stage == LIMITED_LIVE_CANDIDATE:
                if previous["stage"] != OUT_OF_SAMPLE:
                    raise ValueError("Only Out-of-Sample versions can enter Limited Live Candidate review.")
                self._validate_live_candidate_review(
                    conn, version_hash, evidence, previous["created_at"],
                )
            if stage == SUSPENDED and previous["stage"] == SUSPENDED:
                raise ValueError("Strategy version is already suspended.")
            conn.execute(
                """
                INSERT INTO strategy_promotion_events (
                    version_hash, stage, reason, evidence_json, created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (version_hash, stage, reason.strip(), evidence_json, self._now()),
            )

    @staticmethod
    def _validate_out_of_sample_review(conn, version_hash: str, evidence: dict) -> None:
        """Require distinct, chronologically separated evidence for this exact version."""
        report_ids = evidence.get("report_ids")
        if (
            evidence.get("source") != "walk_forward_review"
            or not isinstance(report_ids, list)
            or len(report_ids) < 3
            or any(type(item) is not int or item <= 0 for item in report_ids)
            or len(set(report_ids)) != len(report_ids)
        ):
            raise ValueError("Out-of-Sample review needs at least three unique report IDs.")
        rows = conn.execute(
            f"SELECT id, report_json FROM walk_forward_reports WHERE id IN "
            f"({','.join('?' for _ in report_ids)})",
            report_ids,
        ).fetchall()
        if len(rows) != len(report_ids):
            raise ValueError("An Out-of-Sample report is missing.")
        windows = []
        trade_count = 0
        returns = []
        symbols = set()
        for row in rows:
            report = json.loads(row["report_json"])
            symbols.add(report["symbol"])
            if report["status"] != "EVALUATED":
                raise ValueError("Inconclusive walk-forward reports cannot be reviewed.")
            for fold in report["folds"]:
                if fold["status"] != "EVALUATED" or fold["version_hash"] != version_hash:
                    raise ValueError("Every test fold must evaluate the reviewed version.")
                metrics = fold["out_of_sample"]
                trade_count += metrics["closed_trades"]
                returns.append(metrics["return_fraction"])
                if metrics["max_drawdown_fraction"] > 0.10:
                    raise ValueError("Out-of-Sample drawdown exceeds the review limit.")
                windows.append((datetime.fromisoformat(fold["test_start"]),
                                datetime.fromisoformat(fold["test_end"])))
        if len(symbols) != 1:
            raise ValueError("Out-of-Sample reports must cover one market.")
        windows.sort()
        if any(left[1] >= right[0] for left, right in zip(windows, windows[1:])):
            raise ValueError("Out-of-Sample test windows must not overlap.")
        if (windows[-1][1] - windows[0][0]).days < 7:
            raise ValueError("Out-of-Sample evidence must span at least seven days.")
        if trade_count < 10 or sum(returns) <= 0:
            raise ValueError("Out-of-Sample trades or aggregate return are insufficient.")

    @staticmethod
    def _validate_live_candidate_review(
        conn, version_hash: str, evidence: dict, oos_reviewed_at: str,
    ) -> None:
        symbol = evidence.get("symbol")
        ids = evidence.get("observation_ids")
        if (
            evidence.get("source") != "shadow_review"
            or not isinstance(symbol, str) or not symbol.endswith("/USD")
            or not isinstance(ids, list) or not ids
            or any(type(item) is not int or item <= 0 for item in ids)
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("Limited Live Candidate review needs a market and shadow observation IDs.")
        rows = conn.execute(
            """
            SELECT id, valid, net_return FROM shadow_observations
            WHERE symbol = ? AND strategy_version_hash = ?
              AND preview_version = ? AND created_at > ? AND resolved_at IS NOT NULL
            ORDER BY created_at DESC, id DESC LIMIT ?
            """,
            (symbol, version_hash, SHADOW_EXCHANGE_PREVIEW_VERSION, oos_reviewed_at,
             LIVE_CANDIDATE_EVIDENCE_WINDOW),
        ).fetchall()
        if [row["id"] for row in rows] != ids:
            raise ValueError("Shadow review must use the latest resolved observations for this version and market.")
        if len(rows) < LIVE_CANDIDATE_MIN_SHADOW_SAMPLES:
            raise ValueError("Insufficient resolved shadow observations for candidate review.")
        returns = [row["net_return"] for row in rows]
        if any(value is None or not isfinite(value) for value in returns):
            raise ValueError("Shadow returns are incomplete or non-finite.")
        count = len(rows)
        if (
            sum(bool(row["valid"]) for row in rows) / count < LIVE_CANDIDATE_MIN_VALID_RATE
            or sum(value > 0 for value in returns) / count < LIVE_CANDIDATE_MIN_PROFITABLE_RATE
            or sum(returns) / count < LIVE_CANDIDATE_MIN_AVERAGE_RETURN
        ):
            raise ValueError("Latest shadow evidence does not meet candidate thresholds.")

    def strategy_versions(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT v.*, e.stage, e.reason AS stage_reason, e.created_at AS stage_at,
                    (SELECT COUNT(*) FROM shadow_observations s
                     WHERE s.strategy_version_hash = v.version_hash
                       AND s.resolved_at IS NOT NULL) AS resolved_shadow_samples,
                    (SELECT COUNT(*) FROM trades t
                     WHERE t.strategy_version_hash = v.version_hash
                       AND t.mode = 'paper' AND t.side = 'SELL') AS closed_paper_trades,
                    (SELECT COALESCE(SUM(t.pnl), 0) FROM trades t
                     WHERE t.strategy_version_hash = v.version_hash
                       AND t.mode = 'paper' AND t.side = 'SELL') AS paper_realized_pnl
                FROM strategy_versions v
                JOIN strategy_promotion_events e ON e.id = (
                    SELECT id FROM strategy_promotion_events
                    WHERE version_hash = v.version_hash ORDER BY id DESC LIMIT 1
                )
                ORDER BY v.created_at DESC, v.version_hash
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def strategy_promotion_events(self, version_hash: str) -> list[dict]:
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(
                """
                SELECT version_hash, stage, reason, evidence_json, created_at
                FROM strategy_promotion_events WHERE version_hash = ?
                ORDER BY id
                """,
                (version_hash,),
            ).fetchall()]

    def record_walk_forward_report(self, report: dict) -> int:
        """Persist immutable, no-order validation evidence without changing stage."""
        if (
            not isinstance(report, dict)
            or report.get("validator_version") not in ("walk-forward-v1", "walk-forward-v2")
            or report.get("promotion_eligible") is not False
            or report.get("status") not in {"EVALUATED", "INCONCLUSIVE"}
            or not isinstance(report.get("symbol"), str)
            or not report["symbol"].endswith("/USD")
            or not isinstance(report.get("data_hash"), str)
            or len(report["data_hash"]) != 64
            or not isinstance(report.get("configuration_hash"), str)
            or len(report["configuration_hash"]) != 64
            or not isinstance(report.get("folds"), list)
            or not report["folds"]
        ):
            raise ValueError("Walk-forward report is incomplete or unsafe.")
        encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for fold in report["folds"]:
                version_hash = fold.get("version_hash")
                if version_hash and conn.execute(
                    "SELECT 1 FROM strategy_versions WHERE version_hash = ?",
                    (version_hash,),
                ).fetchone() is None:
                    raise ValueError("Walk-forward strategy version is not registered.")
            existing = conn.execute(
                """
                SELECT id, report_json FROM walk_forward_reports
                WHERE symbol = ? AND validator_version = ? AND data_hash = ?
                  AND configuration_hash = ?
                """,
                (report["symbol"], report["validator_version"], report["data_hash"],
                 report["configuration_hash"]),
            ).fetchone()
            if existing is not None:
                if existing["report_json"] != encoded:
                    raise ValueError("Walk-forward report changed for identical data.")
                return existing["id"]
            cursor = conn.execute(
                """
                INSERT INTO walk_forward_reports (
                    symbol, validator_version, data_hash, configuration_hash,
                    report_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (report["symbol"], report["validator_version"], report["data_hash"],
                 report["configuration_hash"], encoded, self._now()),
            )
            return cursor.lastrowid

    def walk_forward_reports(self, limit: int = 20) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, symbol, report_json, created_at
                FROM walk_forward_reports ORDER BY id DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {"id": row["id"], "symbol": row["symbol"],
             "created_at": row["created_at"], "report": json.loads(row["report_json"])}
            for row in rows
        ]

    def add_alert(
        self,
        level: str,
        message: str,
        source: str = "dashboard",
    ):

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO alerts (
                    level,
                    message,
                    source,
                    created_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    level.upper(),
                    message,
                    source,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def record_audit_event(
        self,
        actor: str,
        action: str,
        detail: str,
        source: str = "system",
    ):

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO audit_log (
                    actor,
                    action,
                    detail,
                    source,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    actor,
                    action,
                    detail,
                    source,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def record_paper_live_comparison(
        self,
        symbol: str,
        paper_action: str,
        live_action: str,
        paper_price: float,
        live_price: float,
        difference: float,
        reason: str = "",
    ):

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO paper_live_comparison (
                    symbol,
                    paper_action,
                    live_action,
                    paper_price,
                    live_price,
                    difference,
                    reason,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    paper_action,
                    live_action,
                    float(paper_price),
                    float(live_price),
                    float(difference),
                    reason,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def record_shadow_observation(
        self,
        symbol: str,
        action: str,
        strategy: str,
        confidence: float,
        entry_price: float,
        quantity: float,
        valid: bool,
        cost_rate: float,
        reason: str = "",
        preview_version: int = 0,
        strategy_version_hash: str | None = None,
    ):
        with self._connect() as conn:
            if strategy_version_hash is not None:
                version = conn.execute(
                    "SELECT name FROM strategy_versions WHERE version_hash = ?",
                    (strategy_version_hash,),
                ).fetchone()
                if version is None:
                    raise ValueError("Shadow strategy version is not registered.")
                if version["name"] != strategy:
                    raise ValueError("Shadow strategy name does not match its version.")
            cursor = conn.execute(
                """
                INSERT INTO shadow_observations (
                    symbol, action, strategy, confidence, entry_price,
                    quantity, valid, cost_rate, reason, created_at,
                    preview_version, strategy_version_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol, action.upper(), strategy, float(confidence),
                    float(entry_price), float(quantity), int(valid),
                    float(cost_rate), reason, self._now(), int(preview_version),
                    strategy_version_hash,
                ),
            )
            return cursor.lastrowid

    def resolve_shadow_observations(self, symbol: str, current_price: float):
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, action, entry_price, cost_rate
                FROM shadow_observations
                WHERE symbol = ? AND resolved_at IS NULL
                """,
                (symbol,),
            ).fetchall()
            resolved_at = self._now()
            for row in rows:
                entry = float(row["entry_price"])
                gross = (float(current_price) / entry - 1.0) if entry else 0.0
                if row["action"] == "SELL":
                    gross = -gross
                net = gross - float(row["cost_rate"])
                conn.execute(
                    """
                    UPDATE shadow_observations
                    SET exit_price = ?, gross_return = ?, net_return = ?,
                        resolved_at = ?
                    WHERE id = ?
                    """,
                    (float(current_price), gross, net, resolved_at, row["id"]),
                )
            return len(rows)

    def set_setting(
        self,
        key: str,
        value: str | int | float | bool,
    ):

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (
                    key,
                    value,
                    updated_at
                )
                VALUES (?, ?, ?)
                ON CONFLICT(key)
                DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (
                    key,
                    str(value),
                    self._now(),
                ),
            )

    def get_setting(
        self,
        key: str,
        default: str = "",
    ) -> str:

        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT value
                FROM settings
                WHERE key = ?
                """,
                (key,),
            ).fetchone()

        if row is None:
            return default

        return row["value"]

    def set_json_setting(self, key: str, value):
        self.set_setting(key, json.dumps(value, separators=(",", ":")))

    def get_json_setting(self, key: str, default=None):
        raw = self.get_setting(key, "")
        if not raw:
            return default
        try:
            return json.loads(raw)
        except (TypeError, ValueError):
            return default

    def set_emergency_stop(self, enabled: bool):

        self.set_setting(
            "emergency_stop",
            "1" if enabled else "0",
        )

    def bot_controls(
        self,
        max_order_notional: float,
        min_signal_confidence: float,
        loop_seconds: float,
    ) -> BotControls:

        return BotControls(
            emergency_stop=self.get_setting(
                "emergency_stop",
                "0",
            ) == "1",
            max_order_notional=float(
                self.get_setting(
                    "max_order_notional",
                    str(max_order_notional),
                )
            ),
            min_signal_confidence=float(
                self.get_setting(
                    "min_signal_confidence",
                    str(min_signal_confidence),
                )
            ),
            loop_seconds=float(
                self.get_setting(
                    "loop_seconds",
                    str(loop_seconds),
                )
            ),
        )

    def summary(
        self,
        snapshot_sources: tuple[str, ...] | None = None,
    ) -> LedgerSummary:

        deposits = self.total_transactions(DEPOSIT)
        withdrawals = self.total_transactions(WITHDRAWAL)
        net_deposits = deposits - withdrawals
        current_value = self.current_value(snapshot_sources)
        net_growth = current_value - net_deposits

        if net_deposits > 0:
            growth_percent = net_growth / net_deposits
        else:
            growth_percent = 0.0

        return LedgerSummary(
            deposits=deposits,
            withdrawals=withdrawals,
            net_deposits=net_deposits,
            current_value=current_value,
            net_growth=net_growth,
            growth_percent=growth_percent,
        )

    def total_transactions(self, transaction_type: str) -> float:

        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(amount), 0)
                FROM transactions
                WHERE type = ?
                """,
                (transaction_type,),
            ).fetchone()

        return float(row[0])

    def current_value(
        self,
        snapshot_sources: tuple[str, ...] | None = None,
    ) -> float:

        latest = self.latest_snapshot(snapshot_sources)

        if latest is not None:
            return latest.total_value

        return (
            self.total_transactions(DEPOSIT)
            - self.total_transactions(WITHDRAWAL)
        )

    def latest_snapshot(
        self,
        sources: tuple[str, ...] | None = None,
    ) -> PortfolioSnapshot | None:

        source_clause, params = self._source_filter(sources)

        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT
                    created_at,
                    total_value,
                    cash_value,
                    positions_value,
                    source
                FROM portfolio_snapshots
                {source_clause}
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                params,
            ).fetchone()

        if row is None:
            return None

        return PortfolioSnapshot(
            timestamp=row["created_at"],
            total_value=float(row["total_value"]),
            cash_value=float(row["cash_value"]),
            positions_value=float(row["positions_value"]),
            source=row["source"],
        )

    def snapshots(
        self,
        limit: int = 250,
        sources: tuple[str, ...] | None = None,
    ) -> list[PortfolioSnapshot]:

        source_clause, params = self._source_filter(sources)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    created_at,
                    total_value,
                    cash_value,
                    positions_value,
                    source
                FROM portfolio_snapshots
                {source_clause}
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()

        return [
            PortfolioSnapshot(
                timestamp=row["created_at"],
                total_value=float(row["total_value"]),
                cash_value=float(row["cash_value"]),
                positions_value=float(row["positions_value"]),
                source=row["source"],
            )
            for row in reversed(rows)
        ]

    def _source_filter(
        self,
        sources: tuple[str, ...] | None,
    ) -> tuple[str, tuple[str, ...]]:

        if not sources:
            return "", ()

        placeholders = ", ".join("?" for _ in sources)
        return f"WHERE source IN ({placeholders})", tuple(sources)

    def transactions(self, limit: int = 100):

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    type,
                    amount,
                    currency,
                    note,
                    created_at
                FROM transactions
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def trades(self, limit: int = 100):

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    symbol,
                    side,
                    quantity,
                    price,
                    fee,
                    pnl,
                    source,
                    mode,
                    strategy_version_hash,
                    created_at
                FROM trades
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def decisions(self, limit: int = 100):

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    symbol,
                    strategy,
                    action,
                    confidence,
                    price,
                    executed,
                    quantity,
                    reason,
                    order_id,
                    mode,
                    created_at
                FROM decisions
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def strategy_performance(self, limit: int = 100):

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    symbol,
                    strategy,
                    score,
                    net_profit,
                    win_rate,
                    drawdown,
                    trades,
                    rationale,
                    created_at
                FROM strategy_performance
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def alerts(self, limit: int = 100):

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    level,
                    message,
                    source,
                    created_at
                FROM alerts
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def audit_log(self, limit: int = 100):

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    actor,
                    action,
                    detail,
                    source,
                    created_at
                FROM audit_log
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def paper_live_comparisons(self, limit: int = 100):

        with self._connect() as conn:
            return conn.execute(
                """
                SELECT
                    symbol,
                    paper_action,
                    live_action,
                    paper_price,
                    live_price,
                    difference,
                    reason,
                    created_at
                FROM paper_live_comparison
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def shadow_observations(self, limit: int = 500):
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT id, symbol, action, strategy, confidence, entry_price,
                       exit_price, quantity, valid, cost_rate, gross_return,
                       net_return, reason, created_at, resolved_at,
                       preview_version, strategy_version_hash
                FROM shadow_observations
                ORDER BY created_at DESC, id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    def shadow_review_ids(self, version_hash: str, symbol: str) -> list[int]:
        with self._connect() as conn:
            stage = conn.execute(
                """
                SELECT stage, created_at FROM strategy_promotion_events
                WHERE version_hash = ? ORDER BY id DESC LIMIT 1
                """,
                (version_hash,),
            ).fetchone()
            if stage is None or stage["stage"] != OUT_OF_SAMPLE:
                raise ValueError("Strategy must pass Out-of-Sample review first.")
            return [row["id"] for row in conn.execute(
                """
                SELECT id FROM shadow_observations
                WHERE symbol = ? AND strategy_version_hash = ?
                  AND preview_version = ? AND created_at > ? AND resolved_at IS NOT NULL
                ORDER BY created_at DESC, id DESC LIMIT ?
                """,
                (symbol, version_hash, SHADOW_EXCHANGE_PREVIEW_VERSION,
                 stage["created_at"], LIVE_CANDIDATE_EVIDENCE_WINDOW),
            ).fetchall()]

    def live_order_block_reason(
        self, session_id: str | None, max_session_orders: int,
    ) -> str:
        with self._connect() as conn:
            return self._live_order_block_reason(
                conn, session_id, max_session_orders,
            )

    def begin_live_order(
        self, session_id: str, client_order_id: str, symbol: str,
        side: str, quantity: float, max_session_orders: int,
        base_balance_before: float | None = None,
    ):
        if not session_id or not client_order_id:
            raise RuntimeError("Live order requires a durable session and client ID.")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            reason = self._live_order_block_reason(
                conn, session_id, max_session_orders,
            )
            if reason:
                raise RuntimeError(reason)
            now = self._now()
            conn.execute(
                """
                INSERT INTO live_order_intents (
                    client_order_id, session_id, symbol, side, quantity,
                    status, order_id, created_at, updated_at, base_balance_before
                ) VALUES (?, ?, ?, ?, ?, 'pending', '', ?, ?, ?)
                """,
                (client_order_id, session_id, symbol, side,
                 float(quantity), now, now, base_balance_before),
            )

    def update_live_order(
        self, client_order_id: str, status: str, order_id: str = "",
    ):
        if status not in {"observed", "uncertain"}:
            raise ValueError("Unsupported live order journal status.")
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE live_order_intents
                SET status = ?, order_id = ?, updated_at = ?
                WHERE client_order_id = ? AND status = 'pending'
                """,
                (status, order_id, self._now(), client_order_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Live order intent could not be updated.")

    def live_order_intents(self):
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM live_order_intents ORDER BY created_at DESC"
            ).fetchall()

    def resolve_zero_fill_live_order(self, client_order_id: str, order_id: str):
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                """
                UPDATE live_order_intents
                SET status = 'reconciled_no_fill', updated_at = ?
                WHERE client_order_id = ? AND order_id = ?
                  AND status IN ('observed', 'uncertain')
                """,
                (self._now(), client_order_id, order_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Live order intent changed during reconciliation.")
            conn.execute(
                """
                INSERT INTO audit_log (actor, action, detail, source, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "local-user", "live_order_zero_fill_reconciled",
                    f"{client_order_id} / {order_id} verified canceled or expired with zero fills.",
                    "kraken_reconciliation", self._now(),
                ),
            )

    def record_live_order_check(self, result: dict):
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO live_order_checks (
                    client_order_id, order_id, exchange_status, filled,
                    verified, reason, checked_at, fills_verified,
                    fill_count, fill_amount, base_balance, position_covered,
                    balance_delta, movement_consistent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    result["client_order_id"], result["order_id"] or "",
                    result["exchange_status"], result["filled"],
                    int(result["verified"]), result["reason"], self._now(),
                    int(result["fills_verified"]), result["fill_count"],
                    result["fill_amount"], result["base_balance"],
                    int(result["position_covered"]),
                    result["balance_delta"], int(result["movement_consistent"]),
                ),
            )

    def latest_live_order_checks(self):
        with self._connect() as conn:
            return conn.execute(
                """
                SELECT checks.* FROM live_order_checks AS checks
                JOIN (
                    SELECT client_order_id, MAX(id) AS latest_id
                    FROM live_order_checks GROUP BY client_order_id
                ) AS latest ON latest.latest_id = checks.id
                ORDER BY checks.checked_at DESC, checks.id DESC
                """
            ).fetchall()

    def record_live_reconciliation(self, observation: dict) -> bool:
        """Append a changed observation; a repeated snapshot is idempotent."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            intent = conn.execute(
                "SELECT status FROM live_order_intents WHERE client_order_id = ?",
                (observation["client_order_id"],),
            ).fetchone()
            if intent is None:
                raise ValueError("Unknown live order intent.")
            last = conn.execute(
                """
                SELECT * FROM live_order_reconciliation_events
                WHERE client_order_id = ? ORDER BY id DESC LIMIT 1
                """,
                (observation["client_order_id"],),
            ).fetchone()
            fields = {
                "exchange_order_id": "exchange_order_id",
                "new_status": "state",
                "exchange_status": "exchange_status",
                "filled_quantity": "filled_quantity",
                "remaining_quantity": "remaining_quantity",
                "average_fill_price": "average_fill_price",
                "reason": "reason",
            }
            if last is not None and all(
                last[column] == observation[key] for column, key in fields.items()
            ):
                return False
            conn.execute(
                """
                INSERT INTO live_order_reconciliation_events (
                    client_order_id, exchange_order_id, previous_status,
                    new_status, exchange_status, filled_quantity,
                    remaining_quantity, average_fill_price, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    observation["client_order_id"], observation["exchange_order_id"],
                    last["new_status"] if last else intent["status"].upper(),
                    observation["state"], observation["exchange_status"],
                    observation["filled_quantity"], observation["remaining_quantity"],
                    observation["average_fill_price"], observation["reason"], self._now(),
                ),
            )
            return True

    def live_reconciliation_events(self, client_order_id: str | None = None):
        with self._connect() as conn:
            if client_order_id is None:
                return conn.execute(
                    "SELECT * FROM live_order_reconciliation_events ORDER BY id DESC"
                ).fetchall()
            return conn.execute(
                """
                SELECT * FROM live_order_reconciliation_events
                WHERE client_order_id = ? ORDER BY id DESC
                """,
                (client_order_id,),
            ).fetchall()

    def record_live_fills(self, client_order_id: str, fills: list[dict]) -> int:
        """Atomically ingest verified order-linked fills, never paper trades."""
        if not fills:
            return 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            intent = conn.execute(
                "SELECT * FROM live_order_intents WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
            if intent is None or not intent["order_id"]:
                raise ValueError("A known exchange order intent is required.")
            inserted = 0
            for fill in fills:
                trade_id = str(fill.get("trade_id") or "")
                amount = float(fill["quantity"])
                price = float(fill["price"])
                fee = float(fill["fee"])
                timestamp = int(fill["timestamp_ms"])
                fee_currency = str(fill["fee_currency"])
                base, quote = intent["symbol"].split("/")[:2]
                if not (
                    trade_id and fill.get("exchange_order_id") == intent["order_id"]
                    and fill.get("symbol") == intent["symbol"]
                    and fill.get("side") == intent["side"]
                    and fee_currency in {base, quote}
                    and all(isfinite(value) for value in (amount, price, fee))
                    and amount > 0 and price > 0 and fee >= 0 and timestamp > 0
                ):
                    raise ValueError("Live fill does not match the journaled order.")
                values = (
                    trade_id, client_order_id, intent["order_id"], intent["symbol"],
                    intent["side"], amount, price, fee, fee_currency, timestamp,
                )
                existing = conn.execute(
                    "SELECT * FROM live_fills WHERE trade_id = ?", (trade_id,)
                ).fetchone()
                if existing is not None:
                    columns = (
                        "trade_id", "client_order_id", "exchange_order_id", "symbol",
                        "side", "quantity", "price", "fee", "fee_currency",
                        "timestamp_ms",
                    )
                    if tuple(existing[column] for column in columns) != values:
                        raise ValueError("Trade ID conflicts with an existing live fill.")
                    continue
                conn.execute(
                    """
                    INSERT INTO live_fills (
                        trade_id, client_order_id, exchange_order_id, symbol,
                        side, quantity, price, fee, fee_currency, timestamp_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    values,
                )
                inserted += 1
            filled_amount = conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) FROM live_fills WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()[0]
            if filled_amount > float(intent["quantity"]) + 1e-8:
                raise ValueError("Live fills exceed the journaled order quantity.")
            self._calculate_live_positions(conn.execute(
                "SELECT * FROM live_fills ORDER BY timestamp_ms, trade_id"
            ).fetchall())
            return inserted

    def live_fills(self):
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM live_fills ORDER BY timestamp_ms, trade_id"
            ).fetchall()

    def record_live_execution_event(
        self, client_order_id: str, event_type: str, occurred_at_ms: int,
        *, bid: float | None = None, ask: float | None = None,
        exchange_order_id: str = "",
    ):
        allowed = {
            "validated", "intent_recorded", "submission_started",
            "acknowledged", "order_observed", "submission_uncertain",
        }
        if event_type not in allowed or not isinstance(occurred_at_ms, int) or occurred_at_ms <= 0:
            raise ValueError("Invalid live execution event.")
        if any(
            value is not None and (not isfinite(value) or value <= 0)
            for value in (bid, ask)
        ):
            raise ValueError("Invalid live execution price snapshot.")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            intent = conn.execute(
                "SELECT order_id FROM live_order_intents WHERE client_order_id = ?",
                (client_order_id,),
            ).fetchone()
            if intent is None:
                raise ValueError("Unknown live order intent.")
            if exchange_order_id and intent["order_id"] and exchange_order_id != intent["order_id"]:
                raise ValueError("Execution event exchange order ID does not match the intent.")
            conn.execute(
                """
                INSERT INTO live_execution_events (
                    client_order_id, event_type, occurred_at_ms, bid, ask, exchange_order_id
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (client_order_id, event_type, occurred_at_ms, bid, ask, exchange_order_id),
            )

    def live_execution_events(self, client_order_id: str | None = None):
        with self._connect() as conn:
            if client_order_id is None:
                return conn.execute(
                    "SELECT * FROM live_execution_events ORDER BY id"
                ).fetchall()
            return conn.execute(
                "SELECT * FROM live_execution_events WHERE client_order_id = ? ORDER BY id",
                (client_order_id,),
            ).fetchall()

    def live_execution_telemetry(self) -> list[dict]:
        """Report observed execution timing and cost without inferring missing stages."""
        with self._connect() as conn:
            intents = conn.execute(
                "SELECT * FROM live_order_intents ORDER BY created_at DESC"
            ).fetchall()
            events = conn.execute("SELECT * FROM live_execution_events ORDER BY id").fetchall()
            fills = conn.execute("SELECT * FROM live_fills ORDER BY timestamp_ms, trade_id").fetchall()
        events_by_order = {}
        for event in events:
            events_by_order.setdefault(event["client_order_id"], {})[event["event_type"]] = event
        fills_by_order = {}
        for fill in fills:
            fills_by_order.setdefault(fill["client_order_id"], []).append(fill)

        reports = []
        for intent in intents:
            order_events = events_by_order.get(intent["client_order_id"], {})
            order_fills = fills_by_order.get(intent["client_order_id"], [])
            def elapsed(start, end):
                first = order_events.get(start)
                last = order_events.get(end)
                if first is None or last is None:
                    return None
                delta = last["occurred_at_ms"] - first["occurred_at_ms"]
                return delta if delta >= 0 else None

            submission = order_events.get("submission_started")
            first_fill_ms = order_fills[0]["timestamp_ms"] if order_fills else None
            fill_latency = (
                first_fill_ms - submission["occurred_at_ms"]
                if submission is not None and first_fill_ms is not None else None
            )
            if fill_latency is not None and fill_latency < 0:
                fill_latency = None
            filled_quantity = sum(fill["quantity"] for fill in order_fills)
            actual_notional = sum(fill["quantity"] * fill["price"] for fill in order_fills)
            fee_by_asset = {}
            for fill in order_fills:
                fee_by_asset[fill["fee_currency"]] = (
                    fee_by_asset.get(fill["fee_currency"], 0.0) + fill["fee"]
                )
            validation = order_events.get("validated")
            reports.append({
                "client_order_id": intent["client_order_id"],
                "exchange_order_id": intent["order_id"],
                "symbol": intent["symbol"],
                "side": intent["side"],
                "journal_status": intent["status"],
                "requested_quantity": intent["quantity"],
                "observed_bid": validation["bid"] if validation else None,
                "observed_ask": validation["ask"] if validation else None,
                "event_times_ms": {
                    name: event["occurred_at_ms"] for name, event in order_events.items()
                },
                "first_fill_time_ms": first_fill_ms,
                "final_fill_time_ms": order_fills[-1]["timestamp_ms"] if order_fills else None,
                "validation_to_submit_ms": elapsed("validated", "submission_started"),
                "submit_to_ack_ms": elapsed("submission_started", "acknowledged"),
                "submit_to_first_fill_ms": fill_latency,
                "filled_quantity": filled_quantity,
                "actual_notional": actual_notional if order_fills else None,
                "average_fill_price": (
                    actual_notional / filled_quantity if filled_quantity else None
                ),
                "fees_by_asset": fee_by_asset,
            })
        return reports

    def record_live_risk_decision(
        self, client_order_id: str, symbol: str, side: str, decision: dict,
    ):
        if not client_order_id or not symbol or side not in {"buy", "sell"}:
            raise ValueError("Invalid live risk decision identity.")
        payload = json.dumps(decision, sort_keys=True, allow_nan=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO live_risk_decisions (
                    client_order_id, symbol, side, allowed,
                    requested_notional, approved_notional, decision_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    client_order_id, symbol, side, int(decision["allowed"]),
                    decision["requested_notional"], decision["approved_notional"],
                    payload, self._now(),
                ),
            )

    def live_risk_decisions(self):
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM live_risk_decisions ORDER BY id DESC"
            ).fetchall()

    def record_live_equity_check(
        self, *, observed_at_ms: int, equity_usd: float, cash_usd: float,
        coverage_start_ms: int, entries: list[dict],
    ):
        """Atomically store one read-only Kraken valuation and verified USD flows."""
        if not (
            isinstance(observed_at_ms, int) and observed_at_ms > 0
            and isinstance(coverage_start_ms, int) and 0 < coverage_start_ms < observed_at_ms
            and isfinite(equity_usd) and equity_usd > 0
            and isfinite(cash_usd) and 0 <= cash_usd <= equity_usd + 1e-8
            and isinstance(entries, list)
        ):
            raise ValueError("Invalid Kraken equity checkpoint.")
        flows = []
        events = []
        seen = set()
        for entry in entries:
            ledger_id = str(entry.get("id") or "")
            event_type = str(entry.get("type") or "").lower()
            timestamp = float(entry["time"])
            occurred_at_ms = round(timestamp * 1000)
            if (
                not ledger_id or ledger_id in seen or not isfinite(timestamp)
                or occurred_at_ms < coverage_start_ms
                or occurred_at_ms > observed_at_ms
            ):
                raise ValueError("Kraken ledger identity or timestamp is inconsistent.")
            seen.add(ledger_id)
            if event_type not in {"deposit", "withdrawal", "trade"}:
                raise ValueError("Kraken ledger contains an unsupported account flow.")
            asset = str(entry.get("asset") or "").upper()
            amount = float(entry["amount"])
            if not asset or not isfinite(amount):
                raise ValueError("Kraken ledger event is incomplete.")
            events.append((ledger_id, event_type, asset, occurred_at_ms, amount))
            if event_type == "trade":
                continue
            if asset not in {"USD", "ZUSD"}:
                raise ValueError("Non-USD Kraken cash flow cannot be valued historically.")
            if (
                event_type == "deposit" and amount <= 0
            ) or (event_type == "withdrawal" and amount >= 0):
                raise ValueError("Kraken cash flow amount is inconsistent.")
            flows.append((ledger_id, event_type, occurred_at_ms, amount))

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            first_relevant = conn.execute(
                """SELECT observed_at_ms FROM live_equity_checks
                   WHERE observed_at_ms >= ? ORDER BY observed_at_ms LIMIT 1""",
                (observed_at_ms - LIVE_EQUITY_LOOKBACK_MS,),
            ).fetchone()
            latest = conn.execute(
                "SELECT observed_at_ms FROM live_equity_checks ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if latest is not None and observed_at_ms <= latest["observed_at_ms"]:
                raise ValueError("Kraken equity checkpoints must advance in time.")
            if first_relevant is not None and coverage_start_ms > first_relevant["observed_at_ms"]:
                raise ValueError("Kraken ledger window does not cover the equity baseline.")
            previously_seen = {
                row["ledger_id"] for row in conn.execute(
                    """
                    SELECT ledger_id FROM live_external_flows
                    WHERE occurred_at_ms BETWEEN ? AND ?
                    """,
                    (coverage_start_ms, observed_at_ms),
                ).fetchall()
            }
            if not previously_seen.issubset(seen):
                raise ValueError("Kraken ledger window omitted a recorded cash flow.")
            previously_seen_events = {
                row["ledger_id"] for row in conn.execute(
                    """
                    SELECT ledger_id FROM live_ledger_events
                    WHERE occurred_at_ms BETWEEN ? AND ?
                    """,
                    (coverage_start_ms, observed_at_ms),
                ).fetchall()
            }
            if not previously_seen_events.issubset(seen):
                raise ValueError("Kraken ledger window omitted a recorded account event.")
            for ledger_id, event_type, asset, occurred_at_ms, amount in events:
                previous = conn.execute(
                    "SELECT * FROM live_ledger_events WHERE ledger_id = ?",
                    (ledger_id,),
                ).fetchone()
                if previous is not None:
                    if (
                        previous["event_type"], previous["asset"],
                        previous["occurred_at_ms"], previous["amount"],
                    ) != (event_type, asset, occurred_at_ms, amount):
                        raise ValueError("Kraken ledger event changed after recording.")
                    continue
                conn.execute(
                    """
                    INSERT INTO live_ledger_events (
                        ledger_id, event_type, asset, occurred_at_ms, amount
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (ledger_id, event_type, asset, occurred_at_ms, amount),
                )
            for ledger_id, event_type, occurred_at_ms, amount in flows:
                previous = conn.execute(
                    "SELECT * FROM live_external_flows WHERE ledger_id = ?",
                    (ledger_id,),
                ).fetchone()
                if previous is not None:
                    if (
                        previous["event_type"], previous["occurred_at_ms"],
                        previous["amount_usd"],
                    ) != (event_type, occurred_at_ms, amount):
                        raise ValueError("Kraken ledger entry changed after recording.")
                    continue
                conn.execute(
                    """
                    INSERT INTO live_external_flows (
                        ledger_id, event_type, occurred_at_ms, amount_usd
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (ledger_id, event_type, occurred_at_ms, amount),
                )
            conn.execute(
                """
                INSERT INTO live_equity_checks (
                    observed_at_ms, equity_usd, cash_usd,
                    coverage_start_ms, flow_count
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (observed_at_ms, equity_usd, cash_usd, coverage_start_ms, len(flows)),
            )

    def live_equity_history(self) -> dict:
        with self._connect() as conn:
            checks = conn.execute(
                "SELECT * FROM live_equity_checks ORDER BY observed_at_ms"
            ).fetchall()
            flows = conn.execute(
                "SELECT * FROM live_external_flows ORDER BY occurred_at_ms, ledger_id"
            ).fetchall()
        result = {
            "check_count": len(checks),
            "external_flow_count": len(flows),
            "first_observed_at_ms": checks[0]["observed_at_ms"] if checks else None,
            "latest_observed_at_ms": checks[-1]["observed_at_ms"] if checks else None,
            "latest_equity_usd": checks[-1]["equity_usd"] if checks else None,
            "net_external_flow_usd": None,
            "cash_flow_adjusted_change_usd": None,
            "risk_authoritative": False,
        }
        if len(checks) >= 2:
            first_time = checks[0]["observed_at_ms"]
            latest_time = checks[-1]["observed_at_ms"]
            net_flow = sum(
                row["amount_usd"] for row in flows
                if first_time < row["occurred_at_ms"] <= latest_time
            )
            result["net_external_flow_usd"] = net_flow
            result["cash_flow_adjusted_change_usd"] = (
                checks[-1]["equity_usd"] - checks[0]["equity_usd"] - net_flow
            )
        return result

    def live_equity_window(self, now_ms: int | None = None) -> dict:
        """Report sampled 24-hour risk evidence without authorizing live orders."""
        from time import time_ns

        now_ms = now_ms if now_ms is not None else time_ns() // 1_000_000
        with self._connect() as conn:
            checks = conn.execute(
                "SELECT * FROM live_equity_checks ORDER BY observed_at_ms"
            ).fetchall()
            flows = conn.execute(
                "SELECT * FROM live_external_flows ORDER BY occurred_at_ms, ledger_id"
            ).fetchall()
        report = {
            "coverage_complete": False,
            "risk_authoritative": False,
            "authority_blockers": [
                "Kraken balance and ledger reads are not atomic.",
                "Sampled checkpoints cannot bound intrahour drawdown.",
            ],
            "reasons": [],
            "sampled_daily_loss_percent": None,
            "sampled_drawdown_percent": None,
            "daily_loss_baseline_usd": None,
            "drawdown_peak_baseline_usd": None,
            "baseline_observed_at_ms": None,
            "window_check_count": 0,
        }
        if not checks:
            report["reasons"].append("No Kraken equity checkpoints recorded.")
            return report
        latest = checks[-1]
        if latest["observed_at_ms"] > now_ms or now_ms - latest["observed_at_ms"] > 300_000:
            report["reasons"].append("Latest Kraken equity checkpoint is stale.")
        target = latest["observed_at_ms"] - 86_400_000
        baseline = next((row for row in reversed(checks) if row["observed_at_ms"] <= target), None)
        if baseline is None or target - baseline["observed_at_ms"] > 3_600_000:
            report["reasons"].append("No checkpoint within one hour before the 24-hour baseline.")
            return report
        window = [row for row in checks if row["observed_at_ms"] >= baseline["observed_at_ms"]]
        report["window_check_count"] = len(window)
        if any(
            right["observed_at_ms"] - left["observed_at_ms"] > 3_600_000
            for left, right in zip(window, window[1:])
        ):
            report["reasons"].append("Equity checkpoints have a gap longer than one hour.")
        if any(row["coverage_start_ms"] > baseline["observed_at_ms"] for row in window[1:]):
            report["reasons"].append("Kraken ledger coverage does not span the baseline.")
        if report["reasons"]:
            return report
        baseline_time = baseline["observed_at_ms"]
        adjusted = []
        for check in window:
            net_flow = sum(
                flow["amount_usd"] for flow in flows
                if baseline_time < flow["occurred_at_ms"] <= check["observed_at_ms"]
            )
            adjusted.append(check["equity_usd"] - net_flow)
        baseline_equity = adjusted[0]
        if baseline_equity <= 0:
            report["reasons"].append("Baseline equity is not positive.")
            return report
        peak = adjusted[0]
        drawdown = 0.0
        for value in adjusted[1:]:
            if peak > 0:
                drawdown = max(drawdown, (peak - value) / peak * 100)
            peak = max(peak, value)
        report["coverage_complete"] = True
        report["daily_loss_baseline_usd"] = baseline_equity
        report["drawdown_peak_baseline_usd"] = max(adjusted)
        report["baseline_observed_at_ms"] = baseline_time
        report["sampled_daily_loss_percent"] = max(
            0.0, (baseline_equity - adjusted[-1]) / baseline_equity * 100
        )
        report["sampled_drawdown_percent"] = drawdown
        return report

    def live_positions(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM live_fills ORDER BY timestamp_ms, trade_id"
            ).fetchall()
        return self._calculate_live_positions(rows)

    @staticmethod
    def _calculate_live_positions(rows) -> list[dict]:
        positions = {}
        for fill in rows:
            symbol = fill["symbol"]
            base, quote = symbol.split("/")[:2]
            position = positions.setdefault(symbol, {
                "symbol": symbol, "asset": base, "quote_asset": quote,
                "quantity": 0.0, "cost_basis": 0.0, "realized_pnl": 0.0,
                "base_fees": 0.0, "quote_fees": 0.0, "fill_count": 0,
            })
            quantity = float(fill["quantity"])
            fee = float(fill["fee"])
            if fill["side"] == "buy":
                acquired = quantity - (fee if fill["fee_currency"] == base else 0)
                if acquired <= 0:
                    raise ValueError("Base-asset fee consumes the entire live fill.")
                position["quantity"] += acquired
                position["cost_basis"] += quantity * fill["price"] + (
                    fee if fill["fee_currency"] == quote else 0
                )
            else:
                removed = quantity + (fee if fill["fee_currency"] == base else 0)
                if removed > position["quantity"] + 1e-8:
                    raise ValueError("Live sell exceeds Circuit Alpha-owned quantity.")
                basis = position["cost_basis"] * removed / position["quantity"]
                proceeds = quantity * fill["price"] - (
                    fee if fill["fee_currency"] == quote else 0
                )
                position["realized_pnl"] += proceeds - basis
                position["quantity"] = max(0.0, position["quantity"] - removed)
                position["cost_basis"] = max(0.0, position["cost_basis"] - basis)
            fee_key = "base_fees" if fill["fee_currency"] == base else "quote_fees"
            position[fee_key] += fee
            position["fill_count"] += 1
        return [
            {**position, "average_entry_price": (
                position["cost_basis"] / position["quantity"]
                if position["quantity"] > 0 else 0.0
            )}
            for position in positions.values()
        ]

    @staticmethod
    def _live_order_block_reason(conn, session_id, max_session_orders):
        rows = conn.execute(
            "SELECT session_id, status FROM live_order_intents"
        ).fetchall()
        if any(row["status"] in {"pending", "uncertain"} for row in rows):
            return "Live orders are locked until an unresolved Kraken submission is reconciled."
        if any(
            row["session_id"] != session_id
            and row["status"] != "reconciled_no_fill"
            for row in rows
        ):
            return "Live orders are locked until prior-session orders are reconciled."
        if sum(row["session_id"] == session_id for row in rows) >= max_session_orders:
            return "Live orders are locked: session order limit reached."
        return ""

    def _add_transaction(
        self,
        transaction_type: str,
        amount: float,
        note: str,
        currency: str,
    ):

        if amount <= 0:
            raise ValueError("Amount must be greater than zero.")

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO transactions (
                    type,
                    amount,
                    currency,
                    note,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    transaction_type,
                    float(amount),
                    currency.upper(),
                    note,
                    self._now(),
                ),
            )

            return cursor.lastrowid

    def _initialize(self):

        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    type TEXT NOT NULL,
                    amount REAL NOT NULL,
                    currency TEXT NOT NULL DEFAULT 'USD',
                    note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS portfolio_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    total_value REAL NOT NULL,
                    cash_value REAL NOT NULL,
                    positions_value REAL NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    fee REAL NOT NULL,
                    pnl REAL NOT NULL,
                    source TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'manual',
                    strategy_version_hash TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            trade_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(trades)")
            }
            if "mode" not in trade_columns:
                conn.execute("ALTER TABLE trades ADD COLUMN mode TEXT NOT NULL DEFAULT 'manual'")
            if "strategy_version_hash" not in trade_columns:
                conn.execute("ALTER TABLE trades ADD COLUMN strategy_version_hash TEXT")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    action TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    price REAL NOT NULL,
                    executed INTEGER NOT NULL,
                    quantity REAL NOT NULL,
                    reason TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_performance (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    score REAL NOT NULL,
                    net_profit REAL NOT NULL,
                    win_rate REAL NOT NULL,
                    drawdown REAL NOT NULL,
                    trades INTEGER NOT NULL,
                    rationale TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_live_comparison (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    paper_action TEXT NOT NULL,
                    live_action TEXT NOT NULL,
                    paper_price REAL NOT NULL,
                    live_price REAL NOT NULL,
                    difference REAL NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shadow_observations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    action TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL,
                    quantity REAL NOT NULL,
                    valid INTEGER NOT NULL,
                    cost_rate REAL NOT NULL,
                    gross_return REAL,
                    net_return REAL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT,
                    preview_version INTEGER NOT NULL DEFAULT 0,
                    strategy_version_hash TEXT
                )
                """
            )
            columns = {
                row["name"] for row in conn.execute(
                    "PRAGMA table_info(shadow_observations)"
                )
            }
            if "preview_version" not in columns:
                conn.execute(
                    "ALTER TABLE shadow_observations "
                    "ADD COLUMN preview_version INTEGER NOT NULL DEFAULT 0"
                )
            if "strategy_version_hash" not in columns:
                conn.execute(
                    "ALTER TABLE shadow_observations ADD COLUMN strategy_version_hash TEXT"
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_versions (
                    version_hash TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    model_version TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS strategy_promotion_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version_hash TEXT NOT NULL REFERENCES strategy_versions(version_hash),
                    stage TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS walk_forward_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    validator_version TEXT NOT NULL,
                    data_hash TEXT NOT NULL,
                    configuration_hash TEXT NOT NULL,
                    report_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(symbol, validator_version, data_hash, configuration_hash)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_order_intents (
                    client_order_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    status TEXT NOT NULL,
                    order_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    base_balance_before REAL
                )
                """
            )
            intent_columns = {
                row["name"] for row in conn.execute(
                    "PRAGMA table_info(live_order_intents)"
                )
            }
            if "base_balance_before" not in intent_columns:
                conn.execute(
                    "ALTER TABLE live_order_intents ADD COLUMN base_balance_before REAL"
                )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_order_checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_order_id TEXT NOT NULL REFERENCES live_order_intents(client_order_id),
                    order_id TEXT NOT NULL,
                    exchange_status TEXT,
                    filled REAL,
                    verified INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    checked_at TEXT NOT NULL,
                    fills_verified INTEGER NOT NULL DEFAULT 0,
                    fill_count INTEGER NOT NULL DEFAULT 0,
                    fill_amount REAL,
                    base_balance REAL,
                    position_covered INTEGER NOT NULL DEFAULT 0,
                    balance_delta REAL,
                    movement_consistent INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            check_columns = {
                row["name"] for row in conn.execute(
                    "PRAGMA table_info(live_order_checks)"
                )
            }
            for name, declaration in {
                "fills_verified": "INTEGER NOT NULL DEFAULT 0",
                "fill_count": "INTEGER NOT NULL DEFAULT 0",
                "fill_amount": "REAL",
                "base_balance": "REAL",
                "position_covered": "INTEGER NOT NULL DEFAULT 0",
                "balance_delta": "REAL",
                "movement_consistent": "INTEGER NOT NULL DEFAULT 0",
            }.items():
                if name not in check_columns:
                    conn.execute(
                        f"ALTER TABLE live_order_checks ADD COLUMN {name} {declaration}"
                    )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_order_reconciliation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_order_id TEXT NOT NULL REFERENCES live_order_intents(client_order_id),
                    exchange_order_id TEXT NOT NULL,
                    previous_status TEXT NOT NULL,
                    new_status TEXT NOT NULL,
                    exchange_status TEXT NOT NULL,
                    filled_quantity REAL,
                    remaining_quantity REAL,
                    average_fill_price REAL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS live_order_reconciliation_events_intent
                ON live_order_reconciliation_events (client_order_id, id)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_fills (
                    trade_id TEXT PRIMARY KEY,
                    client_order_id TEXT NOT NULL REFERENCES live_order_intents(client_order_id),
                    exchange_order_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    fee REAL NOT NULL,
                    fee_currency TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_execution_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_order_id TEXT NOT NULL REFERENCES live_order_intents(client_order_id),
                    event_type TEXT NOT NULL,
                    occurred_at_ms INTEGER NOT NULL,
                    bid REAL,
                    ask REAL,
                    exchange_order_id TEXT NOT NULL DEFAULT '',
                    UNIQUE (client_order_id, event_type)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_risk_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    client_order_id TEXT NOT NULL UNIQUE,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    requested_notional REAL NOT NULL,
                    approved_notional REAL NOT NULL,
                    decision_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_external_flows (
                    ledger_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    occurred_at_ms INTEGER NOT NULL,
                    amount_usd REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_ledger_events (
                    ledger_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    asset TEXT NOT NULL,
                    occurred_at_ms INTEGER NOT NULL,
                    amount REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS live_equity_checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    observed_at_ms INTEGER NOT NULL UNIQUE,
                    equity_usd REAL NOT NULL,
                    cash_usd REAL NOT NULL,
                    coverage_start_ms INTEGER NOT NULL,
                    flow_count INTEGER NOT NULL
                )
                """
            )

    def _connect(self):

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _now(self) -> str:

        return datetime.now(timezone.utc).isoformat()
