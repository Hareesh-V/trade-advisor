"""Risk Management & Guardrails Engine with SQLite Audit Logging.

Every order (paper OR live) must pass through `validate_order()` before execution.
Protects against:
  - Missing stop-loss (when require_stop_loss is enabled)
  - Inverted / invalid stop-loss direction
  - Single-trade capital limit & max order value
  - Max open positions limit
  - Max daily trades cap
  - Daily loss cap (triggers automatic Kill Switch)
  - Unauthorized live orders (requires explicit opt-in confirmation)
  - Disallowed exchanges/segments
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple

from config import AppConfig, CONFIG
from core.models import OrderRequest


@dataclass
class RiskSettings:
    max_capital_per_trade: float = 50000.0
    max_open_positions: int = 5
    max_daily_loss: float = 10000.0
    max_daily_loss_pct: float = 2.0
    max_order_value: float = 100000.0
    max_trades_per_day: int = 20
    require_stop_loss: bool = True
    kill_switch_active: bool = False
    kill_switch_reason: str = ""
    intraday_square_off_time: str = "15:15"
    allowed_segments: List[str] | None = None

    def __post_init__(self) -> None:
        if self.allowed_segments is None:
            self.allowed_segments = ["CASH", "FNO", "COMMODITY"]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class RiskGuardrails:
    def __init__(self, db_path: Path | None = None, config: AppConfig | None = None) -> None:
        self.config = config or CONFIG
        self.db_path = db_path or self.config.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self.settings = self._load_settings()

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS risk_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    payload TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS risk_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    order_value REAL NOT NULL,
                    stop_loss REAL,
                    mode TEXT NOT NULL,
                    allowed INTEGER NOT NULL,
                    reasons TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def _load_settings(self) -> RiskSettings:
        with self._conn() as conn:
            row = conn.execute("SELECT payload FROM risk_settings WHERE id = 1").fetchone()
            if row:
                data = json.loads(row["payload"])
                return RiskSettings(**data)
        defaults = RiskSettings(
            max_capital_per_trade=self.config.max_capital_per_trade,
            max_open_positions=self.config.max_open_positions,
            max_daily_loss=self.config.max_daily_loss,
            max_daily_loss_pct=self.config.max_daily_loss_pct,
            max_order_value=self.config.max_order_value,
            max_trades_per_day=self.config.max_trades_per_day,
            require_stop_loss=self.config.require_stop_loss,
            intraday_square_off_time=self.config.intraday_square_off_time,
            allowed_segments=list(self.config.allowed_segments),
        )
        self._save_settings(defaults)
        return defaults

    def _save_settings(self, s: RiskSettings) -> None:
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO risk_settings (id, payload) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload = excluded.payload",
                (json.dumps(s.to_dict()),),
            )
            conn.commit()

    def update_settings(self, updates: Dict[str, Any]) -> RiskSettings:
        s = self.settings
        for field_name in (
            "max_capital_per_trade",
            "max_open_positions",
            "max_daily_loss",
            "max_daily_loss_pct",
            "max_order_value",
            "max_trades_per_day",
            "require_stop_loss",
            "kill_switch_active",
            "kill_switch_reason",
            "intraday_square_off_time",
            "allowed_segments",
        ):
            if field_name in updates and updates[field_name] is not None:
                val = updates[field_name]
                if field_name in ("max_capital_per_trade", "max_daily_loss", "max_daily_loss_pct", "max_order_value"):
                    val = max(0.0, float(val))
                elif field_name in ("max_open_positions", "max_trades_per_day"):
                    val = max(1, int(val))
                elif field_name in ("require_stop_loss", "kill_switch_active"):
                    val = bool(val)
                setattr(s, field_name, val)
        if not s.kill_switch_active:
            s.kill_switch_reason = ""
        self._save_settings(s)
        return s

    def trigger_kill_switch(self, reason: str) -> None:
        self.settings.kill_switch_active = True
        self.settings.kill_switch_reason = reason
        self._save_settings(self.settings)

    def reset_kill_switch(self) -> None:
        self.settings.kill_switch_active = False
        self.settings.kill_switch_reason = ""
        self._save_settings(self.settings)

    def validate_order(
        self,
        req: OrderRequest,
        mode: str,
        open_positions_count: int,
        trades_today_count: int,
        daily_pnl: float,
        account_equity: float,
        live_ready: bool = False,
        is_closing_position: bool = False,
    ) -> Tuple[bool, List[str]]:
        """Validate an order against all risk guardrails and log the decision."""
        reasons: List[str] = []
        s = self.settings
        ref_price = req.price if (req.order_type.upper() == "LIMIT" and req.price > 0) else (req.ltp or req.price)
        order_value = max(0.0, ref_price * req.quantity)

        # Always allow closing existing risk when kill switch is active? No, allow manual square-off flag.
        if not is_closing_position:
            if s.kill_switch_active:
                reasons.append(f"Kill switch is ACTIVE ({s.kill_switch_reason or 'manual halt'}).")

            # Check daily loss cap
            pct_cap_inr = account_equity * (s.max_daily_loss_pct / 100.0)
            effective_cap = min(s.max_daily_loss, pct_cap_inr) if s.max_daily_loss > 0 and pct_cap_inr > 0 else max(s.max_daily_loss, pct_cap_inr)
            if effective_cap > 0 and daily_pnl <= -effective_cap:
                msg = f"Daily loss cap breached (P&L ₹{daily_pnl:.2f} ≤ -₹{effective_cap:.2f}). Kill switch triggered."
                self.trigger_kill_switch(msg)
                reasons.append(msg)

            if req.quantity <= 0:
                reasons.append("Quantity must be greater than 0.")

            if req.segment.upper() not in (s.allowed_segments or []):
                reasons.append(f"Segment {req.segment} is not allowed by risk rules.")

            if order_value <= 0:
                reasons.append("Could not determine valid order price/value for risk check.")

            if s.max_order_value > 0 and order_value > s.max_order_value:
                reasons.append(f"Order value ₹{order_value:,.2f} exceeds max order value ₹{s.max_order_value:,.2f}.")

            if s.max_capital_per_trade > 0 and order_value > s.max_capital_per_trade:
                reasons.append(
                    f"Order value ₹{order_value:,.2f} exceeds max capital per trade ₹{s.max_capital_per_trade:,.2f}."
                )

            if open_positions_count >= s.max_open_positions:
                reasons.append(f"Open positions limit reached ({open_positions_count}/{s.max_open_positions}).")

            if trades_today_count >= s.max_trades_per_day:
                reasons.append(f"Daily trades limit reached ({trades_today_count}/{s.max_trades_per_day}).")

            if s.require_stop_loss:
                if req.stop_loss is None or req.stop_loss <= 0:
                    reasons.append("Stop-loss is mandatory on every new order.")
                elif ref_price > 0:
                    if req.transaction_type.upper() == "BUY" and req.stop_loss >= ref_price:
                        reasons.append(f"BUY stop-loss (₹{req.stop_loss:.2f}) must be below entry (₹{ref_price:.2f}).")
                    elif req.transaction_type.upper() == "SELL" and req.stop_loss <= ref_price:
                        reasons.append(f"SELL stop-loss (₹{req.stop_loss:.2f}) must be above entry (₹{ref_price:.2f}).")

        if mode.lower() == "live" and not live_ready:
            reasons.append("LIVE mode is blocked: requires TRADING_MODE=live, LIVE_TRADING_CONFIRMED=true, and active Groww connection.")

        allowed = len(reasons) == 0
        self._log_audit(req, order_value, mode, allowed, reasons)
        return allowed, reasons

    def _log_audit(self, req: OrderRequest, order_value: float, mode: str, allowed: bool, reasons: List[str]) -> None:
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO risk_audit_log
                    (ts, symbol, exchange, side, quantity, order_value, stop_loss, mode, allowed, reasons)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    req.trading_symbol.upper(),
                    req.exchange.upper(),
                    req.transaction_type.upper(),
                    int(req.quantity),
                    round(order_value, 2),
                    req.stop_loss,
                    mode.upper(),
                    1 if allowed else 0,
                    json.dumps(reasons if reasons else ["PASSED"]),
                ),
            )
            conn.commit()

    def get_audit_log(self, limit: int = 50) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM risk_audit_log ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "ts": r["ts"],
                    "symbol": r["symbol"],
                    "exchange": r["exchange"],
                    "side": r["side"],
                    "quantity": r["quantity"],
                    "order_value": r["order_value"],
                    "stop_loss": r["stop_loss"],
                    "mode": r["mode"],
                    "allowed": bool(r["allowed"]),
                    "reasons": json.loads(r["reasons"]),
                }
            )
        return out
