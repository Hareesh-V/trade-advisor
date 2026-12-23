"""SQLite-backed Paper Trading Broker (dry-run simulation ledger).

Simulates the full Groww order lifecycle:
  - Place / Modify / Cancel orders (MARKET, LIMIT, SL, SL-M)
  - Open positions with stop-loss & target tracking
  - Holdings (CNC) & Margins / Available Cash
  - Realized + unrealized P&L tracking for daily loss cap enforcement
  - Reset helper
"""
from __future__ import annotations

from contextlib import contextmanager
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import AppConfig, CONFIG
from core.backtester import estimate_indian_charges
from core.models import OrderRequest


class PaperBroker:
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
                CREATE TABLE IF NOT EXISTS paper_account (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initial_capital REAL NOT NULL,
                    cash_balance REAL NOT NULL,
                    realized_pnl REAL NOT NULL DEFAULT 0.0,
                    charges_paid REAL NOT NULL DEFAULT 0.0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_orders (
                    order_id TEXT PRIMARY KEY,
                    ts TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    segment TEXT NOT NULL,
                    product TEXT NOT NULL,
                    transaction_type TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    price REAL NOT NULL,
                    trigger_price REAL NOT NULL,
                    stop_loss REAL,
                    target REAL,
                    status TEXT NOT NULL,
                    fill_price REAL,
                    strategy TEXT,
                    remark TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_positions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    segment TEXT NOT NULL,
                    product TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_loss REAL,
                    target REAL,
                    strategy TEXT,
                    opened_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_trade_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    exchange TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    entry_price REAL NOT NULL,
                    exit_price REAL NOT NULL,
                    gross_pnl REAL NOT NULL,
                    charges REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    reason TEXT NOT NULL,
                    opened_at TEXT NOT NULL,
                    closed_at TEXT NOT NULL
                )
                """
            )
            row = conn.execute("SELECT id FROM paper_account WHERE id = 1").fetchone()
            if not row:
                conn.execute(
                    "INSERT INTO paper_account (id, initial_capital, cash_balance, realized_pnl, charges_paid) VALUES (1, ?, ?, 0, 0)",
                    (self.config.initial_capital, self.config.initial_capital),
                )
            conn.commit()

    def reset(self, initial_capital: Optional[float] = None) -> Dict[str, Any]:
        cap = initial_capital if initial_capital and initial_capital > 0 else self.config.initial_capital
        with self._conn() as conn:
            conn.execute("DELETE FROM paper_orders")
            conn.execute("DELETE FROM paper_positions")
            conn.execute("DELETE FROM paper_trade_history")
            conn.execute(
                "UPDATE paper_account SET initial_capital = ?, cash_balance = ?, realized_pnl = 0.0, charges_paid = 0.0 WHERE id = 1",
                (cap, cap),
            )
            conn.commit()
        return self.get_summary()

    def get_summary(self, price_map: Optional[Dict[str, float]] = None) -> Dict[str, Any]:
        pmap = price_map or {}
        with self._conn() as conn:
            acct = conn.execute("SELECT * FROM paper_account WHERE id = 1").fetchone()
            positions = [dict(r) for r in conn.execute("SELECT * FROM paper_positions ORDER BY id DESC").fetchall()]
            today = datetime.now().strftime("%Y-%m-%d")
            orders_today = conn.execute(
                "SELECT COUNT(*) AS cnt FROM paper_orders WHERE ts LIKE ?", (f"{today}%",)
            ).fetchone()["cnt"]
            today_realized = conn.execute(
                "SELECT COALESCE(SUM(net_pnl), 0) AS pnl FROM paper_trade_history WHERE closed_at LIKE ?",
                (f"{today}%",),
            ).fetchone()["pnl"]

        unrealized = 0.0
        used_margin = 0.0
        for p in positions:
            key = f"{p['exchange']}:{p['symbol']}"
            ltp = pmap.get(key, pmap.get(p["symbol"], p["entry_price"]))
            p["ltp"] = round(ltp, 2)
            diff = (ltp - p["entry_price"]) if p["side"] == "LONG" else (p["entry_price"] - ltp)
            p["unrealized_pnl"] = round(diff * p["quantity"], 2)
            p["pnl_pct"] = round((diff / max(p["entry_price"], 1e-6)) * 100.0, 2)
            unrealized += p["unrealized_pnl"]
            used_margin += p["entry_price"] * p["quantity"]

        equity = float(acct["cash_balance"]) + unrealized
        daily_pnl = float(today_realized) + unrealized
        return {
            "mode": "PAPER",
            "initial_capital": round(float(acct["initial_capital"]), 2),
            "cash_balance": round(float(acct["cash_balance"]), 2),
            "used_margin": round(used_margin, 2),
            "available_margin": round(max(0.0, float(acct["cash_balance"]) - used_margin), 2),
            "equity": round(equity, 2),
            "realized_pnl": round(float(acct["realized_pnl"]), 2),
            "unrealized_pnl": round(unrealized, 2),
            "daily_pnl": round(daily_pnl, 2),
            "charges_paid": round(float(acct["charges_paid"]), 2),
            "open_positions_count": len(positions),
            "trades_today_count": int(orders_today),
            "positions": positions,
        }

    def place_order(self, req: OrderRequest) -> Dict[str, Any]:
        order_id = f"PPR{uuid.uuid4().hex[:10].upper()}"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        ot = req.order_type.upper()
        ref_price = req.ltp if req.ltp > 0 else req.price

        # Market orders fill immediately in paper mode; Limit fills immediately if marketable
        should_fill = ot == "MARKET"
        if ot == "LIMIT" and req.price > 0 and ref_price > 0:
            if req.transaction_type.upper() == "BUY" and ref_price <= req.price:
                should_fill = True
            elif req.transaction_type.upper() == "SELL" and ref_price >= req.price:
                should_fill = True

        status = "EXECUTED" if should_fill else "OPEN"
        fill_price = ref_price if should_fill else None
        if ot == "LIMIT" and should_fill and req.price > 0:
            fill_price = min(req.price, ref_price) if req.transaction_type.upper() == "BUY" else max(req.price, ref_price)

        remark = "Paper market order executed" if should_fill else f"Paper {ot} order resting"

        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO paper_orders
                    (order_id, ts, symbol, exchange, segment, product, transaction_type,
                     order_type, quantity, price, trigger_price, stop_loss, target,
                     status, fill_price, strategy, remark)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    now_str,
                    req.trading_symbol.upper(),
                    req.exchange.upper(),
                    req.segment.upper(),
                    req.product.upper(),
                    req.transaction_type.upper(),
                    ot,
                    int(req.quantity),
                    round(float(req.price or ref_price), 2),
                    round(float(req.trigger_price or 0.0), 2),
                    round(float(req.stop_loss), 2) if req.stop_loss else None,
                    round(float(req.target), 2) if req.target else None,
                    status,
                    round(float(fill_price), 2) if fill_price else None,
                    req.strategy,
                    remark,
                ),
            )
            if should_fill and fill_price:
                side = "LONG" if req.transaction_type.upper() == "BUY" else "SHORT"
                conn.execute(
                    """
                    INSERT INTO paper_positions
                        (symbol, exchange, segment, product, side, quantity, entry_price,
                         stop_loss, target, strategy, opened_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        req.trading_symbol.upper(),
                        req.exchange.upper(),
                        req.segment.upper(),
                        req.product.upper(),
                        side,
                        int(req.quantity),
                        round(float(fill_price), 2),
                        round(float(req.stop_loss), 2) if req.stop_loss else None,
                        round(float(req.target), 2) if req.target else None,
                        req.strategy,
                        now_str,
                    ),
                )
            conn.commit()

        return {
            "groww_order_id": order_id,
            "order_status": status,
            "fill_price": round(float(fill_price), 2) if fill_price else None,
            "remark": remark,
        }

    def modify_order(
        self,
        order_id: str,
        quantity: Optional[int] = None,
        price: Optional[float] = None,
        trigger_price: Optional[float] = None,
        stop_loss: Optional[float] = None,
        target: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
            if not row:
                return {"ok": False, "remark": f"Order {order_id} not found"}
            if row["status"] != "OPEN":
                return {"ok": False, "remark": f"Only OPEN orders can be modified (current: {row['status']})"}
            conn.execute(
                """
                UPDATE paper_orders
                SET quantity = ?, price = ?, trigger_price = ?, stop_loss = ?, target = ?, remark = ?
                WHERE order_id = ?
                """,
                (
                    int(quantity) if quantity else row["quantity"],
                    round(float(price), 2) if price else row["price"],
                    round(float(trigger_price), 2) if trigger_price is not None else row["trigger_price"],
                    round(float(stop_loss), 2) if stop_loss is not None else row["stop_loss"],
                    round(float(target), 2) if target is not None else row["target"],
                    "Modified (paper)",
                    order_id,
                ),
            )
            conn.commit()
        return {"ok": True, "groww_order_id": order_id, "order_status": "OPEN", "remark": "Order modified"}

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
            if not row:
                return {"ok": False, "remark": f"Order {order_id} not found"}
            if row["status"] != "OPEN":
                return {"ok": False, "remark": f"Cannot cancel order in status {row['status']}"}
            conn.execute(
                "UPDATE paper_orders SET status = 'CANCELLED', remark = 'Cancelled by user (paper)' WHERE order_id = ?",
                (order_id,),
            )
            conn.commit()
        return {"ok": True, "groww_order_id": order_id, "order_status": "CANCELLED", "remark": "Order cancelled"}

    def close_position(self, position_id: int, exit_price: float, reason: str = "MANUAL_EXIT") -> Dict[str, Any]:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self._conn() as conn:
            pos = conn.execute("SELECT * FROM paper_positions WHERE id = ?", (position_id,)).fetchone()
            if not pos:
                return {"ok": False, "remark": f"Position {position_id} not found"}
            ep = float(pos["entry_price"])
            qty = int(pos["quantity"])
            if pos["side"] == "LONG":
                gross = (exit_price - ep) * qty
                buy_val, sell_val = ep * qty, exit_price * qty
            else:
                gross = (ep - exit_price) * qty
                buy_val, sell_val = exit_price * qty, ep * qty
            charges = estimate_indian_charges(buy_val, sell_val, is_intraday=(pos["product"] == "MIS"))
            net = gross - charges
            conn.execute(
                """
                INSERT INTO paper_trade_history
                    (symbol, exchange, side, quantity, entry_price, exit_price,
                     gross_pnl, charges, net_pnl, reason, opened_at, closed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    pos["symbol"],
                    pos["exchange"],
                    pos["side"],
                    qty,
                    round(ep, 2),
                    round(exit_price, 2),
                    round(gross, 2),
                    charges,
                    round(net, 2),
                    reason,
                    pos["opened_at"],
                    now_str,
                ),
            )
            conn.execute("DELETE FROM paper_positions WHERE id = ?", (position_id,))
            conn.execute(
                """
                UPDATE paper_account
                SET cash_balance = cash_balance + ?,
                    realized_pnl = realized_pnl + ?,
                    charges_paid = charges_paid + ?
                WHERE id = 1
                """,
                (net, net, charges),
            )
            conn.commit()
        return {
            "ok": True,
            "symbol": pos["symbol"],
            "exit_price": round(exit_price, 2),
            "net_pnl": round(net, 2),
            "charges": charges,
            "reason": reason,
        }

    def check_sl_and_targets(self, price_map: Dict[str, float]) -> List[Dict[str, Any]]:
        """Monitor open paper positions against stop-loss & target thresholds."""
        closed: List[Dict[str, Any]] = []
        with self._conn() as conn:
            positions = [dict(r) for r in conn.execute("SELECT * FROM paper_positions").fetchall()]
        for p in positions:
            key = f"{p['exchange']}:{p['symbol']}"
            ltp = price_map.get(key, price_map.get(p["symbol"]))
            if ltp is None:
                continue
            sl = p.get("stop_loss")
            tgt = p.get("target")
            if p["side"] == "LONG":
                if sl and ltp <= sl:
                    closed.append(self.close_position(p["id"], sl, "STOP_LOSS"))
                elif tgt and ltp >= tgt:
                    closed.append(self.close_position(p["id"], tgt, "TARGET"))
            else:
                if sl and ltp >= sl:
                    closed.append(self.close_position(p["id"], sl, "STOP_LOSS"))
                elif tgt and ltp <= tgt:
                    closed.append(self.close_position(p["id"], tgt, "TARGET"))
        return closed

    def get_orders(self, limit: int = 80) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM paper_orders ORDER BY ts DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_trade_history(self, limit: int = 80) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM paper_trade_history ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
