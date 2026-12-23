"""Risk-First Pre-Trade Safety Gate & Trader's Journal (SQLite).

Built to prevent the 5 biggest capital-destroying mistakes:
  1. Entering without a Stop-Loss or oversized position (uncapped ₹ loss)
  2. Poor Risk:Reward (< 1:1.5)
  3. Chasing overextended spikes (high RSI / stretched far from EMA20)
  4. Trading against weak market mood or conflicting signals
  5. Revenge-trading after losses (consecutive loss streak & daily loss lock)
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional

from config import AppConfig, CONFIG
from core.backtester import estimate_indian_charges
from core.indicators import compute_all_indicators, latest_snapshot
from core.models import Candle


def evaluate_pretrade_plan(
    symbol: str,
    side: str,
    entry: float,
    stop_loss: float,
    target: float,
    capital: float,
    risk_pct: float,
    is_intraday: bool,
    candles: List[Candle],
    market_mood: Dict[str, Any],
    advisor_row: Optional[Dict[str, Any]] = None,
    journal_stats: Optional[Dict[str, Any]] = None,
    daily_loss_cap: float = 0.0,
) -> Dict[str, Any]:
    """Audit a trade idea like a disciplined risk manager BEFORE entering."""
    side_u = side.upper()
    is_buy = side_u == "BUY"
    capital = max(1000.0, float(capital))
    risk_pct = max(0.1, min(10.0, float(risk_pct)))
    max_risk_budget = capital * (risk_pct / 100.0)
    effective_entry = float(entry) if entry > 0 else (candles[-1].close if candles else 0.0)

    # Compute real ATR, RSI, EMA20, VWAP from candles
    atr_v = effective_entry * 0.015
    rsi_v = None
    ema20_v = None
    vwap_v = None
    if len(candles) >= 25:
        ind = compute_all_indicators(candles, is_intraday=is_intraday)
        snap = latest_snapshot(ind, candles)
        atr_v = float(snap.get("atr_14") or atr_v)
        rsi_v = snap.get("rsi_14")
        ema20_v = snap.get("ema_20")
        vwap_v = snap.get("vwap")

    checks: List[Dict[str, Any]] = []
    devils_advocate: List[str] = []
    hard_blocks = 0
    warnings = 0

    # ── 1. Stop-Loss Direction & Validity ────────────────────────────────────
    sl_valid = stop_loss > 0 and ((is_buy and stop_loss < effective_entry) or (not is_buy and stop_loss > effective_entry))
    if not sl_valid:
        hard_blocks += 1
        checks.append({
            "gate": "Stop-Loss Protection",
            "status": "BLOCK",
            "detail": f"Invalid or missing SL. For a {side_u} at ₹{effective_entry:.2f}, SL must be {'below' if is_buy else 'above'} entry.",
        })
        devils_advocate.append("Entering without a real stop-loss is how a small trade turns into a ₹1L+ loss.")
        risk_per_share = 0.0
        sl_pct = 0.0
        safe_qty = 0
    else:
        risk_per_share = abs(effective_entry - stop_loss)
        sl_pct = (risk_per_share / max(effective_entry, 1e-6)) * 100.0
        qty_by_risk = int(max_risk_budget // risk_per_share)
        qty_by_cap = int(capital // max(effective_entry, 1e-6))
        safe_qty = max(0, min(qty_by_risk, qty_by_cap))
        atr_ratio = risk_per_share / max(atr_v, 1e-6)

        if sl_pct > 8.0:
            warnings += 1
            checks.append({
                "gate": "Stop-Loss Width",
                "status": "WARN",
                "detail": f"SL is very wide ({sl_pct:.1f}% away = {atr_ratio:.1f}× ATR). Wait for a tighter setup or cut size.",
            })
            devils_advocate.append(f"Wide {sl_pct:.1f}% stop-loss forces tiny quantity or excessive pain if wrong.")
        elif atr_ratio < 0.6:
            warnings += 1
            checks.append({
                "gate": "Stop-Loss Width",
                "status": "WARN",
                "detail": f"SL is very tight ({sl_pct:.1f}% = {atr_ratio:.2f}× ATR) — normal market noise may stop you out.",
            })
            devils_advocate.append("Stop-loss sits inside normal candle noise; you risk getting whipped out early.")
        else:
            checks.append({
                "gate": "Stop-Loss Protection",
                "status": "PASS",
                "detail": f"SL ₹{stop_loss:.2f} ({sl_pct:.1f}% away, {atr_ratio:.1f}× ATR) — healthy breathing room.",
            })

    # ── 2. Position Risk % Check ─────────────────────────────────────────────
    if risk_pct > 2.0:
        warnings += 1
        checks.append({
            "gate": "Risk Budget",
            "status": "WARN",
            "detail": f"You set {risk_pct:.1f}% risk/trade (₹{max_risk_budget:,.0f}). Pros stay at 0.5%–1.5% so one loss can't hurt you.",
        })
        devils_advocate.append(f"Risking {risk_pct:.1f}% per trade means just 5 losses in a row wipes out ~{min(99, risk_pct * 5):.0f}% of capital.")
    elif safe_qty <= 0 and sl_valid:
        hard_blocks += 1
        checks.append({
            "gate": "Risk Budget",
            "status": "BLOCK",
            "detail": f"Even 1 share risks ₹{risk_per_share:.2f}, above your ₹{max_risk_budget:.2f} budget. Skip or tighten setup.",
        })
    else:
        checks.append({
            "gate": "Risk Budget",
            "status": "PASS",
            "detail": f"Max loss capped at ₹{safe_qty * risk_per_share:,.2f} ({risk_pct:.1f}% of ₹{capital:,.0f}) with {safe_qty} share(s).",
        })

    # ── 3. Risk : Reward & Breakeven Win Rate ────────────────────────────────
    rr_ratio = 0.0
    breakeven_wr = 0.0
    potential_profit = 0.0
    net_if_target = 0.0
    est_charges = 0.0
    if sl_valid and target > 0 and ((is_buy and target > effective_entry) or (not is_buy and target < effective_entry)):
        reward_per_share = abs(target - effective_entry)
        rr_ratio = reward_per_share / risk_per_share
        breakeven_wr = (1.0 / (1.0 + rr_ratio)) * 100.0
        potential_profit = safe_qty * reward_per_share
        buy_val = safe_qty * (effective_entry if is_buy else target)
        sell_val = safe_qty * (target if is_buy else effective_entry)
        est_charges = estimate_indian_charges(buy_val, sell_val, is_intraday=is_intraday) if safe_qty > 0 else 0.0
        net_if_target = potential_profit - est_charges

        if rr_ratio < 1.3:
            hard_blocks += 1
            checks.append({
                "gate": "Risk : Reward",
                "status": "BLOCK",
                "detail": f"Poor R:R (1:{rr_ratio:.2f}). Needs >{breakeven_wr:.0f}% win rate just to break even! Aim for ≥ 1:1.8.",
            })
            devils_advocate.append(f"At 1:{rr_ratio:.2f} R:R, one loser wipes out multiple winners.")
        elif rr_ratio < 1.8:
            warnings += 1
            checks.append({
                "gate": "Risk : Reward",
                "status": "WARN",
                "detail": f"Modest R:R (1:{rr_ratio:.2f}) — need {breakeven_wr:.0f}% wins to break even before charges.",
            })
        else:
            checks.append({
                "gate": "Risk : Reward",
                "status": "PASS",
                "detail": f"Strong R:R (1:{rr_ratio:.2f}) — only need >{breakeven_wr:.0f}% win rate before charges.",
            })
    else:
        warnings += 1
        checks.append({
            "gate": "Risk : Reward",
            "status": "WARN",
            "detail": "No valid profit target set — define where you'll exit BEFORE entering.",
        })

    # ── 4. Don't Chase / Overextension Check ─────────────────────────────────
    dist_ema20_pct = ((effective_entry - ema20_v) / ema20_v * 100.0) if (ema20_v and ema20_v > 0) else 0.0
    if rsi_v is not None:
        if is_buy and (rsi_v >= 72 or dist_ema20_pct >= 6.0):
            warnings += 1
            checks.append({
                "gate": "Entry Timing (Don't Chase)",
                "status": "WARN",
                "detail": f"Stretched! RSI is {rsi_v:.1f} and price is {dist_ema20_pct:+.1f}% above EMA20. High pullback risk.",
            })
            devils_advocate.append(f"Buying when RSI={rsi_v:.0f} means buying into euphoria; early buyers may book profit on you.")
        elif not is_buy and (rsi_v <= 28 or dist_ema20_pct <= -6.0):
            warnings += 1
            checks.append({
                "gate": "Entry Timing (Don't Chase)",
                "status": "WARN",
                "detail": f"Oversold! RSI is {rsi_v:.1f} ({dist_ema20_pct:+.1f}% vs EMA20). Sharp bounce risk.",
            })
            devils_advocate.append(f"Shorting at RSI={rsi_v:.0f} risks getting squeezed by a sudden relief rally.")
        else:
            checks.append({
                "gate": "Entry Timing (Don't Chase)",
                "status": "PASS",
                "detail": f"Healthy extension (RSI {rsi_v:.1f}, {dist_ema20_pct:+.1f}% vs EMA20).",
            })

    # ── 5. Market Mood & 7-Check Confirmation ────────────────────────────────
    mood = (market_mood or {}).get("mood", "NEUTRAL")
    if mood == "CAUTION" and is_buy:
        warnings += 1
        checks.append({
            "gate": "Market Regime",
            "status": "WARN",
            "detail": f"Market Mood is CAUTION (Nifty {(market_mood or {}).get('nifty_change_pct', 0):+.2f}%). Halve size or wait.",
        })
        devils_advocate.append("Fighting a falling Nifty pulls down even strong breakouts — 70% of stocks follow the index.")
    elif mood == "RISK-ON" and not is_buy:
        warnings += 1
        checks.append({
            "gate": "Market Regime",
            "status": "WARN",
            "detail": "Market Mood is RISK-ON (bullish Nifty) — shorting fights the tide.",
        })
    else:
        checks.append({
            "gate": "Market Regime",
            "status": "PASS",
            "detail": f"Market Mood: {mood} (VIX {(market_mood or {}).get('vix', '—')}).",
        })

    if advisor_row:
        conf = advisor_row.get("confirmation", "LOW")
        lb = advisor_row.get("leading_bull", 0)
        lbe = advisor_row.get("leading_bear", 0)
        if conf == "CONFLICT":
            warnings += 1
            checks.append({
                "gate": "Signal Confirmation",
                "status": "WARN",
                "detail": f"Indicators CONFLICT ({lb} Bull vs {lbe} Bear). Unclear edge.",
            })
            devils_advocate.append("Mixed signals mean you are guessing instead of trading an A+ setup.")
        elif (is_buy and lbe > lb) or (not is_buy and lb > lbe):
            warnings += 1
            checks.append({
                "gate": "Signal Confirmation",
                "status": "WARN",
                "detail": f"Your {side_u} goes AGAINST leading checks ({lb} Bull vs {lbe} Bear)!",
            })
            devils_advocate.append(f"Taking a {side_u} against the majority of non-lagging checks lowers your odds significantly.")
        elif conf == "CONFIRMED":
            checks.append({
                "gate": "Signal Confirmation",
                "status": "PASS",
                "detail": f"CONFIRMED ({lb} Bull vs {lbe} Bear across 7 non-lagging checks).",
            })
        else:
            checks.append({
                "gate": "Signal Confirmation",
                "status": "WARN",
                "detail": f"Only {conf} confirmation ({lb} Bull vs {lbe} Bear) — consider half size.",
            })
        for c_note in advisor_row.get("cautions", [])[:2]:
            if c_note not in devils_advocate:
                devils_advocate.append(c_note)

    # ── 6. Revenge-Trade & Daily Loss Cap Check ──────────────────────────────
    j = journal_stats or {}
    today_pnl = float(j.get("today_pnl", 0.0))
    consec_losses = int(j.get("consecutive_losses", 0))
    cap = float(daily_loss_cap) if daily_loss_cap > 0 else capital * 0.03
    if today_pnl <= -cap:
        hard_blocks += 1
        checks.append({
            "gate": "Daily Loss Limit",
            "status": "BLOCK",
            "detail": f"Daily loss cap HIT (Today: ₹{today_pnl:,.0f} vs Cap -₹{cap:,.0f}). STOP trading for today!",
        })
        devils_advocate.append("Trading after hitting your daily loss limit is how emotional ₹1L+ wipeouts happen.")
    elif consec_losses >= 2:
        warnings += 1
        checks.append({
            "gate": "Tilt / Streak Guard",
            "status": "WARN",
            "detail": f"{consec_losses} consecutive losses logged. Take a 30-min break before risking money!",
        })
        devils_advocate.append("After consecutive losses, traders subconsciously size up to 'win it back'. Step back.")
    else:
        checks.append({
            "gate": "Daily Loss Limit",
            "status": "PASS",
            "detail": f"Today's journal P&L: ₹{today_pnl:,.0f} (Cap: -₹{cap:,.0f}) · Loss streak: {consec_losses}.",
        })

    # ── Final Verdict & Halved Safe Size Recommendation ──────────────────────
    if hard_blocks > 0:
        verdict = "NO-TRADE"
        verdict_msg = "Skip this trade right now — one or more hard capital-protection rules failed."
        recommended_qty = 0
    elif warnings >= 2:
        verdict = "CAUTION"
        verdict_msg = f"Multiple warnings ({warnings}). Either WAIT for a cleaner setup or cut size in half."
        recommended_qty = max(1, safe_qty // 2) if safe_qty > 0 else 0
    elif warnings == 1:
        verdict = "CAUTION"
        verdict_msg = "Setup is tradable with 1 caution — stick strictly to your stop-loss & cap size."
        recommended_qty = max(1, int(safe_qty * 0.75)) if safe_qty > 0 else 0
    else:
        verdict = "GO"
        verdict_msg = "All 6 discipline gates passed. Place your Stop-Loss order IMMEDIATELY on entry."
        recommended_qty = safe_qty

    if not devils_advocate:
        devils_advocate.append("Even A+ setups lose 35%–45% of the time — your Stop-Loss is your only real guarantee.")

    return {
        "symbol": symbol.upper(),
        "side": side_u,
        "entry": round(effective_entry, 2),
        "stop_loss": round(stop_loss, 2),
        "target": round(target, 2),
        "capital": round(capital, 2),
        "risk_pct": round(risk_pct, 2),
        "max_risk_budget": round(max_risk_budget, 2),
        "safe_qty": safe_qty,
        "recommended_qty": recommended_qty,
        "capital_required": round(recommended_qty * effective_entry, 2),
        "max_loss_if_sl": round(recommended_qty * risk_per_share, 2) if sl_valid else 0.0,
        "potential_profit": round(recommended_qty * abs(target - effective_entry), 2) if (sl_valid and target > 0) else 0.0,
        "est_charges": round(est_charges, 2),
        "net_if_target": round(net_if_target, 2),
        "rr_ratio": round(rr_ratio, 2),
        "breakeven_win_rate": round(breakeven_wr, 1),
        "verdict": verdict,
        "verdict_msg": verdict_msg,
        "hard_blocks": hard_blocks,
        "warnings": warnings,
        "checks": checks,
        "devils_advocate": devils_advocate[:4],
    }


class TradeJournal:
    """SQLite Trade Journal tracking plans, emotions, mistakes, streaks & daily loss cap."""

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
                CREATE TABLE IF NOT EXISTS trade_journal (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    entry REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    target REAL NOT NULL,
                    exit_price REAL,
                    pnl REAL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    emotion TEXT NOT NULL DEFAULT 'Calm',
                    mistake TEXT NOT NULL DEFAULT 'None',
                    verdict TEXT NOT NULL DEFAULT 'MANUAL',
                    notes TEXT NOT NULL DEFAULT ''
                )
                """
            )

    def add_entry(self, data: Dict[str, Any]) -> Dict[str, Any]:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        qty = max(1, int(data.get("quantity", 1)))
        entry = float(data.get("entry", 0))
        sl = float(data.get("stop_loss", 0))
        tgt = float(data.get("target", 0))
        exit_px = float(data["exit_price"]) if data.get("exit_price") not in (None, "", 0, "0") else None
        side = str(data.get("side", "BUY")).upper()
        pnl = None
        status = str(data.get("status", "OPEN")).upper()
        if exit_px is not None:
            pnl = round((exit_px - entry) * qty if side == "BUY" else (entry - exit_px) * qty, 2)
            status = "CLOSED"
        elif data.get("pnl") not in (None, ""):
            pnl = round(float(data["pnl"]), 2)
            status = "CLOSED"

        with self._conn() as conn:
            cur = conn.execute(
                """
                INSERT INTO trade_journal
                    (created_at, symbol, side, quantity, entry, stop_loss, target,
                     exit_price, pnl, status, emotion, mistake, verdict, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    str(data.get("symbol", "")).strip().upper(),
                    side,
                    qty,
                    entry,
                    sl,
                    tgt,
                    exit_px,
                    pnl,
                    status,
                    str(data.get("emotion", "Calm")),
                    str(data.get("mistake", "None")),
                    str(data.get("verdict", "MANUAL")),
                    str(data.get("notes", "")).strip(),
                ),
            )
            jid = cur.lastrowid
        return {"ok": True, "id": jid, "status": status, "pnl": pnl}

    def close_entry(self, entry_id: int, exit_price: float, mistake: str = "None", notes: str = "") -> Dict[str, Any]:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM trade_journal WHERE id = ?", (int(entry_id),)).fetchone()
            if not row:
                return {"ok": False, "error": "Journal entry not found"}
            ep = float(row["entry"])
            qty = int(row["quantity"])
            pnl = round((exit_price - ep) * qty if row["side"] == "BUY" else (ep - exit_price) * qty, 2)
            conn.execute(
                "UPDATE trade_journal SET exit_price = ?, pnl = ?, status = 'CLOSED', mistake = ?, notes = CASE WHEN ? != '' THEN ? ELSE notes END WHERE id = ?",
                (float(exit_price), pnl, mistake, notes, notes, int(entry_id)),
            )
        return {"ok": True, "id": entry_id, "pnl": pnl}

    def delete_entry(self, entry_id: int) -> Dict[str, Any]:
        with self._conn() as conn:
            cur = conn.execute("DELETE FROM trade_journal WHERE id = ?", (int(entry_id),))
        return {"ok": cur.rowcount > 0}

    def list_entries(self, limit: int = 80) -> List[Dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM trade_journal ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def get_stats(self) -> Dict[str, Any]:
        with self._conn() as conn:
            closed = [dict(r) for r in conn.execute("SELECT * FROM trade_journal WHERE status = 'CLOSED' ORDER BY id DESC").fetchall()]
            open_cnt = conn.execute("SELECT COUNT(*) AS c FROM trade_journal WHERE status = 'OPEN'").fetchone()["c"]

        today = datetime.now().strftime("%Y-%m-%d")
        today_pnl = sum(float(r["pnl"] or 0) for r in closed if str(r["created_at"]).startswith(today))
        total_pnl = sum(float(r["pnl"] or 0) for r in closed)
        wins = [float(r["pnl"] or 0) for r in closed if (r["pnl"] or 0) > 0]
        losses = [float(r["pnl"] or 0) for r in closed if (r["pnl"] or 0) <= 0]
        win_rate = (len(wins) / len(closed) * 100.0) if closed else 0.0
        avg_win = (sum(wins) / len(wins)) if wins else 0.0
        avg_loss = (sum(losses) / len(losses)) if losses else 0.0
        worst_loss = min(losses) if losses else 0.0
        gross_win = sum(wins)
        gross_loss = abs(sum(losses))
        pf = (gross_win / gross_loss) if gross_loss > 0 else (gross_win if gross_win > 0 else 0.0)

        consec_losses = 0
        for r in closed:
            if (r["pnl"] or 0) < 0:
                consec_losses += 1
            else:
                break

        mistake_counts: Dict[str, int] = {}
        for r in closed:
            m = r.get("mistake") or "None"
            if m != "None" and (r["pnl"] or 0) < 0:
                mistake_counts[m] = mistake_counts.get(m, 0) + 1
        top_mistake = max(mistake_counts.items(), key=lambda x: x[1])[0] if mistake_counts else "None"

        return {
            "total_closed": len(closed),
            "open_count": int(open_cnt),
            "today_pnl": round(today_pnl, 2),
            "total_pnl": round(total_pnl, 2),
            "win_rate": round(win_rate, 1),
            "profit_factor": round(min(pf, 99.9), 2),
            "avg_win": round(avg_win, 2),
            "avg_loss": round(avg_loss, 2),
            "worst_loss": round(worst_loss, 2),
            "consecutive_losses": consec_losses,
            "top_mistake": top_mistake,
            "cooldown_recommended": consec_losses >= 2,
        }
