"""SQLite-backed Custom Watchlist & Price/Indicator Alerts Storage."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Any, Dict, List

from config import AppConfig, CONFIG, DEFAULT_WATCHLIST, WatchlistItem


class UserStore:
    def __init__(self, db_path: Path | None = None, config: AppConfig | None = None) -> None:
        self.config = config or CONFIG
        self.db_path = db_path or self.config.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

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
                CREATE TABLE IF NOT EXISTS custom_watchlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    segment TEXT NOT NULL,
                    sector TEXT NOT NULL,
                    lot_size INTEGER NOT NULL DEFAULT 1,
                    base_price REAL NOT NULL DEFAULT 1000.0,
                    yahoo_symbol TEXT NOT NULL DEFAULT '',
                    volatility REAL NOT NULL DEFAULT 0.018,
                    UNIQUE(exchange, symbol)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    operator TEXT NOT NULL,
                    threshold REAL NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    triggered_at TEXT,
                    triggered_value REAL
                )
                """
            )

    # ── Watchlist ─────────────────────────────────────────────────────────────

    def get_custom_items(self) -> List[WatchlistItem]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM custom_watchlist ORDER BY id DESC").fetchall()
        return [
            WatchlistItem(
                symbol=r["symbol"],
                exchange=r["exchange"],
                segment=r["segment"],
                sector=r["sector"],
                lot_size=int(r["lot_size"]),
                base_price=float(r["base_price"]),
                yahoo_symbol=r["yahoo_symbol"],
                volatility=float(r["volatility"]),
            )
            for r in rows
        ]

    def get_full_watchlist(self) -> List[WatchlistItem]:
        seen = set()
        merged: List[WatchlistItem] = []
        for item in self.get_custom_items() + list(DEFAULT_WATCHLIST):
            key = f"{item.exchange.upper()}:{item.symbol.upper()}"
            if key not in seen:
                seen.add(key)
                merged.append(item)
        return merged

    def add_watchlist_symbol(
        self,
        symbol: str,
        exchange: str = "NSE",
        segment: str = "CASH",
        sector: str = "Custom",
        lot_size: int = 1,
        base_price: float = 1000.0,
    ) -> Dict[str, Any]:
        sym = symbol.strip().upper()
        ex = exchange.strip().upper()
        seg = segment.strip().upper()
        if not sym:
            return {"ok": False, "error": "Symbol is required"}
        y_sym = f"{sym}.NS" if ex == "NSE" and seg == "CASH" else (f"{sym}.BO" if ex == "BSE" and seg == "CASH" else "")
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO custom_watchlist (symbol, exchange, segment, sector, lot_size, base_price, yahoo_symbol, volatility)
                VALUES (?, ?, ?, ?, ?, ?, ?, 0.018)
                ON CONFLICT(exchange, symbol) DO UPDATE SET
                    segment = excluded.segment,
                    sector = excluded.sector,
                    lot_size = excluded.lot_size,
                    base_price = excluded.base_price
                """,
                (sym, ex, seg, sector.strip() or "Custom", max(1, int(lot_size)), max(1.0, float(base_price)), y_sym),
            )
        return {"ok": True, "symbol": sym, "exchange": ex, "segment": seg}

    def remove_watchlist_symbol(self, symbol: str, exchange: str = "NSE") -> Dict[str, Any]:
        with self._conn() as conn:
            cur = conn.execute(
                "DELETE FROM custom_watchlist WHERE exchange = ? AND symbol = ?",
                (exchange.upper(), symbol.upper()),
            )
        return {"ok": cur.rowcount > 0, "deleted": cur.rowcount}

    # ── Alerts ────────────────────────────────────────────────────────────────

    def add_alert(
        self,
        symbol: str,
        exchange: str,
        metric: str,
        operator: str,
        threshold: float,
        note: str = "",
    ) -> Dict[str, Any]:
        metric_u = metric.upper()
        op = operator.strip()
        if metric_u not in ("PRICE", "RSI_14", "ADX_14", "VOL_RATIO", "MACD_HIST", "SUPERTREND_DIR"):
            return {"ok": False, "error": f"Unsupported metric: {metric}"}
        if op not in (">", ">=", "<", "<=", "=="):
            return {"ok": False, "error": f"Unsupported operator: {operator}"}
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO alerts (created_at, symbol, exchange, metric, operator, threshold, note, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE')
                """,
                (now_str, symbol.strip().upper(), exchange.strip().upper(), metric_u, op, float(threshold), note.strip()),
            )
            aid = cur.lastrowid
        return {"ok": True, "id": aid, "status": "ACTIVE"}

    def list_alerts(self) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM alerts ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]

    def delete_alert(self, alert_id: int) -> Dict[str, Any]:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM alerts WHERE id = ?", (int(alert_id),))
        return {"ok": cur.rowcount > 0}

    def evaluate_alerts(self, snapshots: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Check all ACTIVE alerts against latest indicator snapshots dict keyed by 'EXCH:SYMBOL'."""
        triggered: List[Dict[str, Any]] = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as conn:
            active = conn.execute("SELECT * FROM alerts WHERE status = 'ACTIVE'").fetchall()
            for a in active:
                key = f"{a['exchange']}:{a['symbol']}"
                snap = snapshots.get(key)
                if not snap:
                    continue
                field_map = {
                    "PRICE": "ltp",
                    "RSI_14": "rsi_14",
                    "ADX_14": "adx_14",
                    "VOL_RATIO": "vol_ratio",
                    "MACD_HIST": "macd_hist",
                    "SUPERTREND_DIR": "supertrend_dir",
                }
                val = snap.get(field_map[a["metric"]])
                if val is None:
                    continue
                val_f = float(val)
                thr = float(a["threshold"])
                op = a["operator"]
                hit = (
                    (op == ">" and val_f > thr)
                    or (op == ">=" and val_f >= thr)
                    or (op == "<" and val_f < thr)
                    or (op == "<=" and val_f <= thr)
                    or (op == "==" and abs(val_f - thr) < 1e-6)
                )
                if hit:
                    conn.execute(
                        "UPDATE alerts SET status = 'TRIGGERED', triggered_at = ?, triggered_value = ? WHERE id = ?",
                        (now_str, round(val_f, 2), a["id"]),
                    )
                    triggered.append({
                        "id": a["id"],
                        "symbol": a["symbol"],
                        "exchange": a["exchange"],
                        "metric": a["metric"],
                        "operator": op,
                        "threshold": thr,
                        "value": round(val_f, 2),
                        "note": a["note"],
                        "triggered_at": now_str,
                    })
        return triggered
