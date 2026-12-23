"""Local Web Server for Groww Screener, Backtester & Automated Paper/Live Trader.

Runs with ZERO external dependencies on Python 3.10+ (including Python 3.14)!
Start with:
    py app.py
Then open:
    http://127.0.0.1:8765
"""
from __future__ import annotations

import csv
import io
import json
import mimetypes
import threading
import urllib.parse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

from config import CONFIG, DEFAULT_WATCHLIST, lookup_instrument
from core.advisor import SimpleAdvisor
from core.backtester import BacktestEngine, estimate_indian_charges
from core.data_provider import MarketDataProvider, is_intraday_timeframe
from core.groww_client import GrowwClient
from core.indicators import compute_all_indicators, latest_snapshot, serialize_series
from core.models import OrderRequest
from core.nse_universe import NSEUniverseStore
from core.paper_broker import PaperBroker
from core.patterns import PatternFinder
from core.pretrade import TradeJournal, evaluate_pretrade_plan
from core.price_action import compute_price_action_bundle
from core.risk import RiskGuardrails
from core.screener import ScreenerEngine
from core.storage import UserStore
from core.strategies import SL_STRATEGIES, STRATEGIES, compute_composite_score, evaluate_bar

STATIC_DIR = Path(__file__).resolve().parent / "static"


class AppContext:
    def __init__(self) -> None:
        self.groww = GrowwClient(CONFIG)
        self.data = MarketDataProvider(CONFIG, self.groww)
        self.screener = ScreenerEngine(self.data)
        self.backtester = BacktestEngine(self.data)
        self.risk = RiskGuardrails(CONFIG.db_path, CONFIG)
        self.paper = PaperBroker(CONFIG.db_path, CONFIG)
        self.store = UserStore(CONFIG.db_path, CONFIG)
        self.nse = NSEUniverseStore(CONFIG.db_path, CONFIG)
        self.advisor = SimpleAdvisor(self.data)
        self.journal = TradeJournal(CONFIG.db_path, CONFIG)
        self.patterns = PatternFinder(CONFIG.db_path, CONFIG)

        # Automated scanner loop state (paper by default)
        self.bot_running = False
        self.bot_thread: threading.Thread | None = None
        self.bot_config: Dict[str, Any] = {
            "strategy_id": "ema_vwap_momentum",
            "timeframe": "15m",
            "sl_strategy": "atr",
            "rr_ratio": 2.0,
            "interval_sec": 20,
            "mode": "paper",
        }
        self.bot_log: List[Dict[str, str]] = []
        self._lock = threading.Lock()

    def log_bot(self, level: str, message: str) -> None:
        with self._lock:
            self.bot_log.insert(0, {
                "ts": datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "message": message,
            })
            self.bot_log = self.bot_log[:60]

    def current_price_map(self) -> Dict[str, float]:
        pmap: Dict[str, float] = {}
        for item in self.store.get_full_watchlist():
            candles, _ = self.data.get_candles(item.symbol, item.exchange, item.segment, "15m", bars=40)
            if candles:
                pmap[f"{item.exchange}:{item.symbol}"] = candles[-1].close
                pmap[item.symbol] = candles[-1].close
        for sym, tick in self.groww.get_latest_ticks().items():
            pmap[sym] = tick["ltp"]
        return pmap

    def current_snapshots(self, timeframe: str = "15m") -> Dict[str, Dict[str, Any]]:
        snaps: Dict[str, Dict[str, Any]] = {}
        for item in self.store.get_full_watchlist():
            candles, _ = self.data.get_candles(item.symbol, item.exchange, item.segment, timeframe, bars=120)
            if len(candles) >= 35:
                ind = compute_all_indicators(candles, is_intraday=is_intraday_timeframe(timeframe))
                snaps[f"{item.exchange}:{item.symbol}"] = latest_snapshot(ind, candles)
        return snaps

    def start_bot(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        if self.bot_running:
            return {"ok": True, "message": "Auto-trader is already running.", "config": self.bot_config}
        mode = str(cfg.get("mode", "paper")).lower()
        if mode == "live" and not (CONFIG.is_live_allowed and self.groww.is_connected):
            return {
                "ok": False,
                "message": "LIVE auto-trader blocked: requires TRADING_MODE=live, LIVE_TRADING_CONFIRMED=true, and active Groww connection.",
            }
        self.bot_config = {
            "strategy_id": cfg.get("strategy_id", "ema_vwap_momentum"),
            "timeframe": cfg.get("timeframe", "15m"),
            "sl_strategy": cfg.get("sl_strategy", "atr"),
            "rr_ratio": float(cfg.get("rr_ratio", 2.0)),
            "interval_sec": max(5, int(cfg.get("interval_sec", 20))),
            "mode": mode,
        }
        self.bot_running = True
        self.log_bot("INFO", f"Started auto-trader [{mode.upper()}] on {self.bot_config['strategy_id']} ({self.bot_config['timeframe']})")

        def _worker() -> None:
            while self.bot_running:
                try:
                    c = self.bot_config
                    scan = self.screener.scan(
                        strategy_id=c["strategy_id"],
                        timeframe=c["timeframe"],
                        sl_strategy=c["sl_strategy"],
                        rr_ratio=c["rr_ratio"],
                    )
                    pmap = {f"{r['exchange']}:{r['symbol']}": r["entry"] for r in scan["results"]}
                    for ex in self.paper.check_sl_and_targets(pmap):
                        self.log_bot("EXIT", f"Auto-closed {ex['symbol']} ({ex['reason']}) Net P&L: ₹{ex['net_pnl']}")
                    fresh = [r for r in scan["results"] if r["signal"] in ("BUY", "SELL") and r["signal_bar_offset"] == 0]
                    if fresh:
                        row = fresh[0]
                        summary = self.paper.get_summary(pmap)
                        # Avoid duplicate open positions in same symbol
                        already_open = any(p["symbol"] == row["symbol"] and p["exchange"] == row["exchange"] for p in summary["positions"])
                        if not already_open:
                            entry = float(row["entry"])
                            qty = max(1, int(min(self.risk.settings.max_capital_per_trade, summary["available_margin"]) // max(entry, 1.0)))
                            if row["lot_size"] > 1:
                                qty = (qty // row["lot_size"]) * row["lot_size"]
                            if qty > 0:
                                req = OrderRequest(
                                    trading_symbol=row["symbol"],
                                    quantity=qty,
                                    transaction_type=row["signal"],
                                    order_type="MARKET",
                                    exchange=row["exchange"],
                                    segment=row["segment"],
                                    product="MIS" if scan["strategy"]["mode"] == "intraday" else "CNC",
                                    price=entry,
                                    stop_loss=row["stop_loss"],
                                    target=row["target"],
                                    strategy=c["strategy_id"],
                                    ltp=entry,
                                )
                                allowed, reasons = self.risk.validate_order(
                                    req=req,
                                    mode=c["mode"],
                                    open_positions_count=summary["open_positions_count"],
                                    trades_today_count=summary["trades_today_count"],
                                    daily_pnl=summary["daily_pnl"],
                                    account_equity=summary["equity"],
                                    live_ready=(CONFIG.is_live_allowed and self.groww.is_connected),
                                )
                                if allowed:
                                    resp = self.groww.place_order(req) if c["mode"] == "live" else self.paper.place_order(req)
                                    self.log_bot("ORDER", f"[{c['mode'].upper()}] {row['signal']} {row['symbol']} x{qty} @ ₹{entry:.2f} (SL ₹{row['stop_loss']:.2f}) -> {resp['order_status']}")
                                else:
                                    self.log_bot("RISK", f"Blocked {row['symbol']}: {reasons[0]}")
                    else:
                        self.log_bot("SCAN", f"Scanned {scan['summary']['total']} symbols — no fresh bar-0 trigger.")
                except Exception as exc:
                    self.log_bot("ERR", str(exc))
                threading.Event().wait(self.bot_config["interval_sec"])

        self.bot_thread = threading.Thread(target=_worker, daemon=True)
        self.bot_thread.start()
        return {"ok": True, "message": "Auto-trader started.", "config": self.bot_config}

    def stop_bot(self) -> Dict[str, Any]:
        self.bot_running = False
        self.log_bot("INFO", "Auto-trader stopped by user.")
        return {"ok": True, "message": "Auto-trader stopped."}


CTX = AppContext()


class TradingHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass  # Keep stdout clean

    def _send_json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_csv(self, filename: str, content: str) -> None:
        body = content.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        return json.loads(raw) if raw.strip() else {}

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/") or "index.html"
        file_path = (STATIC_DIR / clean).resolve()
        if not str(file_path).startswith(str(STATIC_DIR.resolve())) or not file_path.is_file():
            self._send_json({"error": "Not found"}, 404)
            return
        mime, _ = mimetypes.guess_type(str(file_path))
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        def q(name: str, default: str = "") -> str:
            return qs.get(name, [default])[0]

        try:
            if path == "/api/meta":
                watch = CTX.store.get_full_watchlist()
                custom_keys = {f"{c.exchange}:{c.symbol}" for c in CTX.store.get_custom_items()}
                return self._send_json({
                    "strategies": [m.to_dict() for m in STRATEGIES.values()],
                    "sl_strategies": list(SL_STRATEGIES.values()),
                    "watchlist": [
                        {
                            "symbol": w.symbol,
                            "exchange": w.exchange,
                            "segment": w.segment,
                            "sector": w.sector,
                            "lot_size": w.lot_size,
                            "is_custom": f"{w.exchange}:{w.symbol}" in custom_keys,
                        }
                        for w in watch
                    ],
                    "groww": CTX.groww.status(),
                    "data_provider": CONFIG.data_provider,
                })

            if path == "/api/watchlist":
                custom_keys = {f"{c.exchange}:{c.symbol}" for c in CTX.store.get_custom_items()}
                return self._send_json({
                    "items": [
                        {
                            "symbol": w.symbol,
                            "exchange": w.exchange,
                            "segment": w.segment,
                            "sector": w.sector,
                            "lot_size": w.lot_size,
                            "base_price": w.base_price,
                            "is_custom": f"{w.exchange}:{w.symbol}" in custom_keys,
                        }
                        for w in CTX.store.get_full_watchlist()
                    ]
                })

            if path == "/api/alerts":
                return self._send_json({"alerts": CTX.store.list_alerts()})

            if path == "/api/mtf":
                symbol = q("symbol", "RELIANCE").upper()
                exchange = q("exchange", "NSE").upper()
                segment = q("segment") or lookup_instrument(symbol, exchange).segment
                tfs = ["5m", "15m", "1h", "1d"]
                rows = []
                score_sum = 0
                for tf in tfs:
                    candles, src = CTX.data.get_candles(symbol, exchange, segment, tf, bars=220)
                    ind = compute_all_indicators(candles, is_intraday=is_intraday_timeframe(tf))
                    snap = latest_snapshot(ind, candles)
                    sc, bias = compute_composite_score(candles, ind, len(candles) - 1)
                    score_sum += sc
                    rows.append({
                        "timeframe": tf,
                        "source": src,
                        "score": sc,
                        "bias": bias,
                        "ltp": snap.get("ltp"),
                        "rsi_14": snap.get("rsi_14"),
                        "adx_14": snap.get("adx_14"),
                        "macd_hist": snap.get("macd_hist"),
                        "supertrend_dir": snap.get("supertrend_dir"),
                        "vwap": snap.get("vwap"),
                        "ema_20": snap.get("ema_20"),
                        "ema_50": snap.get("ema_50"),
                    })
                avg_score = round(score_sum / len(tfs), 1)
                overall = "STRONG BULLISH" if avg_score >= 68 else ("BULLISH" if avg_score >= 56 else ("STRONG BEARISH" if avg_score <= 32 else ("BEARISH" if avg_score <= 44 else "MIXED / NEUTRAL")))
                return self._send_json({
                    "symbol": symbol,
                    "exchange": exchange,
                    "avg_score": avg_score,
                    "overall": overall,
                    "timeframes": rows,
                })

            if path == "/api/export/screener.csv":
                res = CTX.screener.scan(
                    strategy_id=q("strategy", "ema_vwap_momentum"),
                    timeframe=q("timeframe") or None,
                    exchange_filter=q("exchange", "ALL"),
                    segment_filter=q("segment", "ALL"),
                    signal_filter=q("signal", "ALL"),
                    sl_strategy=q("sl_strategy") or None,
                    rr_ratio=float(q("rr_ratio")) if q("rr_ratio") else None,
                    watchlist=CTX.store.get_full_watchlist(),
                )
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["Exchange", "Symbol", "Segment", "Sector", "Signal", "Score", "LTP", "ChangePct", "RSI14", "MACD_Hist", "VWAP", "Supertrend", "ADX14", "ATR14", "Entry", "StopLoss", "Target", "Reason"])
                for r in res["results"]:
                    ind = r["indicators"]
                    w.writerow([r["exchange"], r["symbol"], r["segment"], r["sector"], r["signal"], r["score"], ind["ltp"], ind["change_pct"], ind["rsi_14"], ind["macd_hist"], ind["vwap"], ind["supertrend"], ind["adx_14"], ind["atr_14"], r["entry"], r["stop_loss"], r["target"], r["signal_reason"]])
                return self._send_csv(f"screener_{res['strategy']['id']}_{res['timeframe']}.csv", buf.getvalue())

            if path == "/api/simple-picks":
                res = CTX.advisor.rate_watchlist(
                    watchlist=CTX.store.get_full_watchlist(),
                    style=q("style", "overall"),
                    rating_filter=q("rating", "ALL"),
                    risk_filter=q("risk", "ALL"),
                    search=q("search", ""),
                    force_refresh=q("force", "0") in ("1", "true", "yes"),
                    confirmed_only=q("confirmed_only", "0") in ("1", "true", "yes"),
                    delivery_map=CTX.nse.get_delivery_map(),
                )
                return self._send_json(res)

            if path == "/api/nse/status":
                return self._send_json(CTX.nse.status())

            if path == "/api/nse/mood":
                return self._send_json({
                    "market": CTX.nse.get_market_mood(force=q("force", "0") in ("1", "true")),
                    "heatmap": CTX.nse.get_sector_heatmap(),
                })

            if path == "/api/nse/ratings":
                return self._send_json(CTX.nse.rate_all_from_bhavcopy(
                    universe=q("universe", "NIFTY500"),
                    rating_filter=q("rating", "ALL"),
                    confirmed_only=q("confirmed_only", "0") in ("1", "true", "yes"),
                    min_turnover_cr=float(q("min_turnover_cr", "5") or 0),
                    min_price=float(q("min_price", "20") or 0),
                    max_price=float(q("max_price", "0") or 0),
                    min_deliv_per=float(q("min_deliv_per", "0") or 0),
                    exclude_circuit=q("exclude_circuit", "1") in ("1", "true", "yes"),
                    search=q("search", ""),
                    limit=min(400, max(20, int(q("limit", "150")))),
                ))

            if path == "/api/nse/scan":
                return self._send_json(CTX.nse.scan_universe(
                    universe=q("universe", "NIFTY500"),
                    min_turnover_cr=float(q("min_turnover_cr", "5") or 0),
                    min_price=float(q("min_price", "20") or 0),
                    max_price=float(q("max_price", "0") or 0),
                    min_deliv_per=float(q("min_deliv_per", "0") or 0),
                    exclude_circuit=q("exclude_circuit", "1") in ("1", "true", "yes"),
                    setup_filter=q("setup", "ALL"),
                    search=q("search", ""),
                    sort_by=q("sort", "score"),
                    limit=min(300, max(10, int(q("limit", "120")))),
                ))

            if path == "/api/screener":
                res = CTX.screener.scan(
                    strategy_id=q("strategy", "ema_vwap_momentum"),
                    mode=q("mode", "all"),
                    timeframe=q("timeframe") or None,
                    exchange_filter=q("exchange", "ALL"),
                    segment_filter=q("segment", "ALL"),
                    signal_filter=q("signal", "ALL"),
                    sl_strategy=q("sl_strategy") or None,
                    rr_ratio=float(q("rr_ratio")) if q("rr_ratio") else None,
                    sl_pct=float(q("sl_pct", "1.5")),
                    atr_mult=float(q("atr_mult", "1.8")),
                    min_score=int(q("min_score", "0")),
                    search=q("search", ""),
                    source_override=q("source") or None,
                    watchlist=CTX.store.get_full_watchlist(),
                    force_refresh=q("force", "0") in ("1", "true", "yes"),
                )
                return self._send_json(res)

            if path == "/api/chart":
                raw_sym = q("symbol", "RELIANCE").upper()
                if ":" in raw_sym:
                    parts = raw_sym.split(":")
                    exchange = (q("exchange") or parts[0] or "NSE").upper()
                    symbol = parts[1] if len(parts) > 1 else raw_sym
                    segment = (q("segment") or (parts[2] if len(parts) > 2 else "") or lookup_instrument(symbol, exchange).segment).upper()
                else:
                    symbol = raw_sym
                    exchange = q("exchange", "NSE").upper()
                    segment = q("segment") or lookup_instrument(symbol, exchange).segment
                tf = q("timeframe", "15m").lower()
                strategy_id = q("strategy", "ema_vwap_momentum")
                bars = min(400, max(60, int(q("bars", "240"))))
                force_refresh = q("force", "0") in ("1", "true", "yes")
                candles, src = CTX.data.get_candles(symbol, exchange, segment, tf, bars=bars, force_refresh=force_refresh)
                ind = compute_all_indicators(candles, is_intraday=is_intraday_timeframe(tf))
                snap = latest_snapshot(ind, candles)
                max_plot = min(len(candles), 160)
                offset = len(candles) - max_plot
                markers = []
                for idx in range(max(30, offset), len(candles)):
                    sig, reason = evaluate_bar(strategy_id, candles, ind, idx)
                    if sig in ("BUY", "SELL"):
                        markers.append({
                            "index": idx - offset,
                            "time": candles[idx].timestamp,
                            "signal": sig,
                            "price": candles[idx].close,
                            "reason": reason,
                        })
                # Compute non-lagging overlays (offset indices to match plotted slice)
                pa = compute_price_action_bundle(candles, ind["rsi_14"])
                div_plot = {}
                for k in ("bullish", "bearish"):
                    d = pa["rsi_divergence"].get(k)
                    if d and d["idx1"] >= offset:
                        div_plot[k] = {**d, "i1": d["idx1"] - offset, "i2": d["idx2"] - offset}
                fvg_plot = []
                for z in pa["fvg"]["zones"]:
                    fvg_plot.append({**z, "i_start": max(0, z["start_idx"] - offset)})

                return self._send_json({
                    "symbol": symbol,
                    "exchange": exchange,
                    "segment": segment,
                    "timeframe": tf,
                    "source": src,
                    "candles": [c.to_dict() for c in candles[offset:]],
                    "indicators": serialize_series(ind, max_bars=max_plot),
                    "latest": snap,
                    "markers": markers,
                    "price_action": {
                        "cpr": pa["cpr"],
                        "rsi_divergence": div_plot,
                        "fvg_zones": fvg_plot,
                        "vcp_nr7": pa["vcp_nr7"],
                        "liquidity_sweep": pa["liquidity_sweep"],
                    },
                })

            if path == "/api/portfolio":
                pmap = CTX.current_price_map()
                summary = CTX.paper.get_summary(pmap)
                return self._send_json({
                    "paper": summary,
                    "orders": CTX.paper.get_orders(60),
                    "trade_history": CTX.paper.get_trade_history(60),
                    "risk": CTX.risk.settings.to_dict(),
                    "audit_log": CTX.risk.get_audit_log(40),
                    "groww": CTX.groww.status(),
                    "bot": {
                        "running": CTX.bot_running,
                        "config": CTX.bot_config,
                        "log": CTX.bot_log[:25],
                    },
                })

            if path == "/api/patterns/movers":
                return self._send_json(CTX.patterns.find_big_movers(
                    min_move_pct=float(q("min_move_pct", "10") or 10),
                    lookback_days=int(q("lookback_days", "10") or 10),
                    min_turnover_cr=float(q("min_turnover_cr", "2") or 2),
                    search=q("search", ""),
                    limit=min(150, max(20, int(q("limit", "80")))),
                ))

            if path == "/api/patterns/similar":
                return self._send_json(CTX.patterns.find_similar_setups(
                    reference_symbol=q("symbol", "") or None,
                    reference_date=q("date", "") or None,
                    min_move_pct=float(q("min_move_pct", "10") or 10),
                    min_turnover_cr=float(q("min_turnover_cr", "5") or 5),
                    min_price=float(q("min_price", "50") or 50),
                    candle_filter=q("candle", "ALL"),
                    strictness=q("strictness", "strict"),
                    universe=q("universe", "ALL_NSE"),
                    exclude_etfs=q("exclude_etfs", "1") in ("1", "true", "yes"),
                ))

            if path == "/api/journal":
                return self._send_json({
                    "entries": CTX.journal.list_entries(100),
                    "stats": CTX.journal.get_stats(),
                })

            if path == "/api/groww/status":
                return self._send_json({
                    "status": CTX.groww.status(),
                    "ticks": CTX.groww.get_latest_ticks(),
                })

            if path.startswith("/api/"):
                return self._send_json({"error": "Unknown API endpoint"}, 404)

            return self._serve_static(path)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()

            if path == "/api/backtest":
                res = CTX.backtester.run_single(
                    symbol=body.get("symbol", "RELIANCE"),
                    exchange=body.get("exchange", "NSE"),
                    segment=body.get("segment", "CASH"),
                    strategy_id=body.get("strategy_id", "ema_vwap_momentum"),
                    timeframe=body.get("timeframe"),
                    sl_strategy=body.get("sl_strategy", "atr"),
                    sl_pct=float(body.get("sl_pct", 1.5)),
                    atr_mult=float(body.get("atr_mult", 1.8)),
                    rr_ratio=float(body.get("rr_ratio", 2.0)),
                    initial_capital=float(body.get("initial_capital", 100000)),
                    position_size_pct=float(body.get("position_size_pct", 25)),
                    slippage_bps=float(body.get("slippage_bps", 3)),
                    allow_short=bool(body.get("allow_short", True)),
                    bars=int(body.get("bars", 320)),
                )
                return self._send_json(res.to_dict())

            if path == "/api/nse/sync":
                days = min(80, max(3, int(body.get("days", 12))))
                idx_res = CTX.nse.sync_indices() if body.get("sync_indices", True) else {"ok": True, "synced": 0}
                bhav_res = CTX.nse.sync_bhavcopy(days_back=days, force_latest=bool(body.get("force_latest", True)))
                return self._send_json({
                    "ok": True,
                    "indices": idx_res,
                    "bhavcopy": bhav_res,
                    "status": CTX.nse.status(),
                })

            if path == "/api/analyze":
                sym = str(body.get("symbol", "")).strip().upper()
                exch = str(body.get("exchange", "NSE")).strip().upper()
                if not sym:
                    return self._send_json({"ok": False, "error": "Please enter an NSE stock symbol."}, 400)
                cap = float(body.get("capital") or 100000)
                rk = float(body.get("risk_pct") or 1.0)
                mood = CTX.nse.get_market_mood()
                dmap = CTX.nse.get_delivery_map()
                res = CTX.advisor.analyze_instant_verdict(
                    symbol=sym,
                    exchange=exch,
                    capital=cap,
                    risk_pct=rk,
                    delivery_map=dmap,
                    market_mood=mood,
                )
                return self._send_json(res, 200 if res.get("ok") else 404)

            if path == "/api/simple-picks/one":
                sym = str(body.get("symbol", "")).strip().upper()
                if not sym:
                    return self._send_json({"ok": False, "error": "Symbol is required"}, 400)
                exch = str(body.get("exchange", "NSE")).strip().upper()
                style = str(body.get("style", "overall"))
                from config import WatchlistItem
                item = WatchlistItem(
                    symbol=sym,
                    exchange=exch,
                    segment="CASH",
                    sector="Live Check",
                    lot_size=1,
                    base_price=1000.0,
                    yahoo_symbol=f"{sym}.NS" if exch == "NSE" else f"{sym}.BO",
                    volatility=0.018,
                )
                dmap = CTX.nse.get_delivery_map()
                res = CTX.advisor.rate_watchlist(
                    watchlist=[item],
                    style=style,
                    force_refresh=True,
                    delivery_map=dmap,
                )
                return self._send_json({"ok": True, "symbol": sym, **res})

            if path == "/api/nse/live-quotes":
                from concurrent.futures import ThreadPoolExecutor, as_completed
                import urllib.parse as _up
                import urllib.request as _ur
                syms = [str(s).strip().upper() for s in (body.get("symbols") or []) if str(s).strip()][:60]

                def _fetch_live(sym: str):
                    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{_up.quote(sym + '.NS')}?interval=5m&range=2d"
                    req = _ur.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    with _ur.urlopen(req, timeout=4.0) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    res = data["chart"]["result"][0]
                    meta = res["meta"]
                    ts_list = res.get("timestamp", [])
                    closes = res["indicators"]["quote"][0].get("close", [])
                    ltp = meta.get("regularMarketPrice")
                    if ltp is None:
                        for c in reversed(closes):
                            if c is not None:
                                ltp = c
                                break
                    prev = meta.get("chartPreviousClose") or meta.get("previousClose") or ltp
                    # Prefer true previous trading day close if 2d range contains prior day bars
                    if ts_list and closes:
                        cur_day = datetime.fromtimestamp(ts_list[-1]).strftime("%Y-%m-%d")
                        for i in range(len(ts_list) - 1, -1, -1):
                            if closes[i] is not None and datetime.fromtimestamp(ts_list[i]).strftime("%Y-%m-%d") < cur_day:
                                prev = closes[i]
                                break
                    if ltp is None or not prev:
                        return sym, None
                    ltp_f = float(ltp)
                    prev_f = float(prev)
                    chg = ((ltp_f - prev_f) / prev_f * 100.0) if prev_f > 0 else 0.0
                    bar_time = datetime.fromtimestamp(ts_list[-1]).strftime("%Y-%m-%d %H:%M") if ts_list else ""
                    return sym, {
                        "ltp": round(ltp_f, 2),
                        "prev_close": round(prev_f, 2),
                        "change_pct": round(chg, 2),
                        "bar_time": bar_time,
                    }

                quotes: Dict[str, Any] = {}
                with ThreadPoolExecutor(max_workers=8) as pool:
                    futs = {pool.submit(_fetch_live, s): s for s in syms}
                    for fut in as_completed(futs):
                        try:
                            s, qd = fut.result()
                            if qd:
                                quotes[s] = qd
                        except Exception:
                            pass
                return self._send_json({
                    "ok": True,
                    "count": len(quotes),
                    "updated_at": datetime.now().strftime("%H:%M:%S"),
                    "quotes": quotes,
                })

            if path == "/api/simple-picks/universe":
                syms = body.get("symbols") or []
                u_code = str(body.get("universe", "")).upper()
                style = str(body.get("style", "overall"))
                limit = min(40, max(5, int(body.get("limit", 24))))
                from config import WatchlistItem
                if syms:
                    items = [
                        WatchlistItem(
                            symbol=str(s).strip().upper(),
                            exchange="NSE",
                            segment="CASH",
                            sector=u_code or "NSE",
                            lot_size=1,
                            base_price=1000.0,
                            yahoo_symbol=f"{str(s).strip().upper()}.NS",
                            volatility=0.018,
                        )
                        for s in syms[:limit]
                    ]
                elif u_code:
                    items = CTX.nse.get_index_symbols(u_code)[:limit]
                else:
                    items = CTX.store.get_full_watchlist()
                res = CTX.advisor.rate_watchlist(
                    watchlist=items,
                    style=style,
                    rating_filter=str(body.get("rating", "ALL")),
                    risk_filter=str(body.get("risk", "ALL")),
                    confirmed_only=bool(body.get("confirmed_only", False)),
                    delivery_map=CTX.nse.get_delivery_map(),
                )
                res["universe"] = u_code or "SELECTED"
                return self._send_json(res)

            if path == "/api/backtest/rank":
                res = CTX.backtester.rank_stocks(
                    strategy_id=body.get("strategy_id", "ema_vwap_momentum"),
                    timeframe=body.get("timeframe"),
                    sl_strategy=body.get("sl_strategy", "atr"),
                    sl_pct=float(body.get("sl_pct", 1.5)),
                    atr_mult=float(body.get("atr_mult", 1.8)),
                    rr_ratio=float(body.get("rr_ratio", 2.0)),
                    initial_capital=float(body.get("initial_capital", 100000)),
                    position_size_pct=float(body.get("position_size_pct", 25)),
                    exchange_filter=body.get("exchange", "ALL"),
                    segment_filter=body.get("segment", "ALL"),
                    allow_short=bool(body.get("allow_short", True)),
                    bars=int(body.get("bars", 280)),
                    watchlist=CTX.store.get_full_watchlist(),
                )
                return self._send_json(res)

            if path == "/api/backtest/compare":
                res = CTX.backtester.compare_strategies(
                    symbol=body.get("symbol", "RELIANCE"),
                    exchange=body.get("exchange", "NSE"),
                    segment=body.get("segment", "CASH"),
                    timeframe=body.get("timeframe", "15m"),
                    sl_strategy=body.get("sl_strategy", "atr"),
                    sl_pct=float(body.get("sl_pct", 1.5)),
                    atr_mult=float(body.get("atr_mult", 1.8)),
                    rr_ratio=float(body.get("rr_ratio", 2.0)),
                    initial_capital=float(body.get("initial_capital", 100000)),
                    position_size_pct=float(body.get("position_size_pct", 35)),
                    allow_short=bool(body.get("allow_short", True)),
                    bars=int(body.get("bars", 320)),
                )
                return self._send_json(res)

            if path == "/api/watchlist/add":
                res = CTX.store.add_watchlist_symbol(
                    symbol=body.get("symbol", ""),
                    exchange=body.get("exchange", "NSE"),
                    segment=body.get("segment", "CASH"),
                    sector=body.get("sector", "Custom"),
                    lot_size=int(body.get("lot_size", 1)),
                    base_price=float(body.get("base_price", 1000)),
                )
                return self._send_json(res, 200 if res.get("ok") else 400)

            if path == "/api/watchlist/remove":
                return self._send_json(CTX.store.remove_watchlist_symbol(
                    symbol=body.get("symbol", ""),
                    exchange=body.get("exchange", "NSE"),
                ))

            if path == "/api/alerts/add":
                res = CTX.store.add_alert(
                    symbol=body.get("symbol", ""),
                    exchange=body.get("exchange", "NSE"),
                    metric=body.get("metric", "PRICE"),
                    operator=body.get("operator", ">"),
                    threshold=float(body.get("threshold", 0)),
                    note=body.get("note", ""),
                )
                return self._send_json(res, 200 if res.get("ok") else 400)

            if path == "/api/alerts/delete":
                return self._send_json(CTX.store.delete_alert(int(body["id"])))

            if path == "/api/alerts/check":
                snaps = CTX.current_snapshots(timeframe=body.get("timeframe", "15m"))
                triggered = CTX.store.evaluate_alerts(snaps)
                return self._send_json({"ok": True, "triggered": triggered, "alerts": CTX.store.list_alerts()})

            if path == "/api/pretrade/check":
                from config import WatchlistItem
                sym = str(body.get("symbol", "")).strip().upper()
                exch = str(body.get("exchange", "NSE")).strip().upper()
                if not sym:
                    return self._send_json({"ok": False, "error": "Please enter a stock name (e.g. TITAN, RELIANCE)."}, 400)
                style = str(body.get("style", "swing"))
                tf = "15m" if style == "intraday" else "1d"
                is_intra = style == "intraday"
                capital = float(body.get("capital") or 100000)
                risk_pct = float(body.get("risk_pct") or 1.0)
                daily_cap = float(body.get("daily_loss_cap") or CTX.risk.settings.max_daily_loss)

                mood = CTX.nse.get_market_mood()
                dmap = CTX.nse.get_delivery_map()
                auto_mode = not (float(body.get("stop_loss") or 0) > 0 and float(body.get("target") or 0) > 0)

                # Always run full instant verdict analysis so laymen NEVER need to guess Entry/SL/Target!
                verdict_full = CTX.advisor.analyze_instant_verdict(
                    symbol=sym,
                    exchange=exch,
                    capital=capital,
                    risk_pct=risk_pct,
                    delivery_map=dmap,
                    market_mood=mood,
                )
                if not verdict_full.get("ok"):
                    return self._send_json(verdict_full, 404)

                mode_plan = (verdict_full["intraday"] if is_intra else verdict_full["swing"]) or verdict_full["headline"]
                candles, src = CTX.data.get_candles(sym, exch, "CASH", tf, bars=220, force_refresh=False)
                ltp = verdict_full["ltp"]

                if auto_mode:
                    side = mode_plan["action"]
                    entry = mode_plan["entry"]
                    sl = mode_plan["stop_loss"]
                    tgt = mode_plan["target_2"]
                    target_1 = mode_plan["target_1"]
                else:
                    side = str(body.get("side") or mode_plan["action"]).upper()
                    entry = float(body.get("entry") or ltp)
                    sl = float(body.get("stop_loss") or 0)
                    tgt = float(body.get("target") or 0)
                    risk_d = abs(entry - sl)
                    target_1 = round(entry + risk_d * 1.5 if side == "BUY" else max(0.05, entry - risk_d * 1.5), 2)

                # Extract matching advisor row shape
                adv_row = {
                    "confirmation": mode_plan["confirmation"],
                    "leading_bull": sum(1 for c in mode_plan["checks"] if c["status"] == "BULL"),
                    "leading_bear": sum(1 for c in mode_plan["checks"] if c["status"] == "BEAR"),
                    "cautions": mode_plan["cautions"],
                }
                j_stats = CTX.journal.get_stats()

                result = evaluate_pretrade_plan(
                    symbol=sym,
                    side=side,
                    entry=entry,
                    stop_loss=sl,
                    target=tgt,
                    capital=capital,
                    risk_pct=risk_pct,
                    is_intraday=is_intra,
                    candles=candles,
                    market_mood=mood,
                    advisor_row=adv_row,
                    journal_stats=j_stats,
                    daily_loss_cap=daily_cap,
                )
                result["auto_calculated"] = auto_mode
                result["data_source"] = src
                result["ltp"] = round(ltp, 2)
                result["change_pct"] = verdict_full["change_pct"]
                result["timeframe"] = tf
                result["style"] = style
                result["target_1"] = target_1
                result["target_2"] = round(tgt, 2)
                result["hold_time"] = mode_plan["hold_time"]
                result["invalidation"] = mode_plan["invalidation"]
                result["rating"] = mode_plan["rating"]
                result["can_enter"] = mode_plan["can_enter"]
                result["entry_advice"] = mode_plan["entry_advice"]
                result["leading_checks"] = mode_plan["checks"]
                result["market_mood"] = mood
                return self._send_json({"ok": True, **result})

            if path == "/api/journal/add":
                return self._send_json(CTX.journal.add_entry(body))

            if path == "/api/journal/close":
                return self._send_json(CTX.journal.close_entry(
                    entry_id=int(body["id"]),
                    exit_price=float(body["exit_price"]),
                    mistake=str(body.get("mistake", "None")),
                    notes=str(body.get("notes", "")),
                ))

            if path == "/api/journal/delete":
                return self._send_json(CTX.journal.delete_entry(int(body["id"])))

            if path == "/api/calc/position":
                capital = float(body.get("capital", 100000))
                risk_pct = float(body.get("risk_pct", 1.0))
                entry = float(body.get("entry", 0))
                sl = float(body.get("stop_loss", 0))
                target = float(body.get("target", 0))
                is_intra = bool(body.get("is_intraday", True))
                if entry <= 0 or sl <= 0 or abs(entry - sl) < 1e-6:
                    return self._send_json({"ok": False, "error": "Entry and Stop-Loss must be positive and different."}, 400)
                risk_per_share = abs(entry - sl)
                max_risk_inr = capital * (risk_pct / 100.0)
                qty_by_risk = int(max_risk_inr // risk_per_share)
                qty_by_cap = int(capital // entry)
                qty = max(0, min(qty_by_risk, qty_by_cap))
                capital_used = qty * entry
                actual_risk = qty * risk_per_share
                reward_per_share = abs(target - entry) if target > 0 else 0.0
                potential_profit = qty * reward_per_share
                rr = (reward_per_share / risk_per_share) if risk_per_share > 0 and target > 0 else 0.0
                side = "BUY" if sl < entry else "SELL"
                buy_val = capital_used if side == "BUY" else qty * (target or entry)
                sell_val = qty * (target or entry) if side == "BUY" else capital_used
                charges = estimate_indian_charges(buy_val, sell_val, is_intraday=is_intra)
                return self._send_json({
                    "ok": True,
                    "side": side,
                    "quantity": qty,
                    "capital_used": round(capital_used, 2),
                    "risk_per_share": round(risk_per_share, 2),
                    "max_risk_inr": round(actual_risk, 2),
                    "potential_profit_inr": round(potential_profit, 2),
                    "rr_ratio": round(rr, 2),
                    "est_charges": charges,
                    "net_profit_if_target": round(potential_profit - charges, 2),
                })

            if path == "/api/orders":
                symbol = str(body.get("trading_symbol", "")).upper().strip()
                exchange = str(body.get("exchange", "NSE")).upper()
                item = lookup_instrument(symbol, exchange)
                segment = str(body.get("segment") or item.segment).upper()
                mode = str(body.get("mode", "paper")).lower()
                candles, _ = CTX.data.get_candles(symbol, exchange, segment, "15m", bars=40)
                ltp = float(body.get("ltp") or (candles[-1].close if candles else body.get("price", 0)))

                req = OrderRequest(
                    trading_symbol=symbol,
                    quantity=int(body.get("quantity", 0)),
                    transaction_type=str(body.get("transaction_type", "BUY")).upper(),
                    order_type=str(body.get("order_type", "MARKET")).upper(),
                    exchange=exchange,
                    segment=segment,
                    product=str(body.get("product", "MIS")).upper(),
                    validity=str(body.get("validity", "DAY")).upper(),
                    price=float(body.get("price", 0) or 0),
                    trigger_price=float(body.get("trigger_price", 0) or 0),
                    stop_loss=float(body["stop_loss"]) if body.get("stop_loss") not in (None, "", 0, "0") else None,
                    target=float(body["target"]) if body.get("target") not in (None, "", 0, "0") else None,
                    strategy=str(body.get("strategy", "manual")),
                    ltp=ltp,
                )
                summary = CTX.paper.get_summary(CTX.current_price_map())
                allowed, reasons = CTX.risk.validate_order(
                    req=req,
                    mode=mode,
                    open_positions_count=summary["open_positions_count"],
                    trades_today_count=summary["trades_today_count"],
                    daily_pnl=summary["daily_pnl"],
                    account_equity=summary["equity"],
                    live_ready=(CONFIG.is_live_allowed and CTX.groww.is_connected),
                )
                if not allowed:
                    return self._send_json({"ok": False, "mode": mode, "blocked": True, "reasons": reasons}, 400)

                if mode == "live":
                    resp = CTX.groww.place_order(req)
                else:
                    resp = CTX.paper.place_order(req)
                return self._send_json({"ok": True, "mode": mode, "order": resp})

            if path == "/api/orders/modify":
                mode = str(body.get("mode", "paper")).lower()
                if mode == "live" and CONFIG.is_live_allowed and CTX.groww.is_connected:
                    resp = CTX.groww.modify_order(
                        groww_order_id=body["order_id"],
                        segment=body.get("segment", "CASH"),
                        quantity=int(body["quantity"]) if body.get("quantity") else None,
                        price=float(body["price"]) if body.get("price") else None,
                        trigger_price=float(body["trigger_price"]) if body.get("trigger_price") else None,
                    )
                    return self._send_json({"ok": True, "result": resp})
                resp = CTX.paper.modify_order(
                    order_id=body["order_id"],
                    quantity=int(body["quantity"]) if body.get("quantity") else None,
                    price=float(body["price"]) if body.get("price") else None,
                    trigger_price=float(body["trigger_price"]) if body.get("trigger_price") else None,
                    stop_loss=float(body["stop_loss"]) if body.get("stop_loss") else None,
                    target=float(body["target"]) if body.get("target") else None,
                )
                return self._send_json(resp)

            if path == "/api/orders/cancel":
                mode = str(body.get("mode", "paper")).lower()
                if mode == "live" and CONFIG.is_live_allowed and CTX.groww.is_connected:
                    resp = CTX.groww.cancel_order(body["order_id"], segment=body.get("segment", "CASH"))
                    return self._send_json({"ok": True, "result": resp})
                return self._send_json(CTX.paper.cancel_order(body["order_id"]))

            if path == "/api/positions/close":
                pos_id = int(body["position_id"])
                pmap = CTX.current_price_map()
                summary = CTX.paper.get_summary(pmap)
                target_pos = next((p for p in summary["positions"] if p["id"] == pos_id), None)
                if not target_pos:
                    return self._send_json({"ok": False, "remark": "Position not found"}, 404)
                exit_px = float(body.get("exit_price") or target_pos["ltp"])
                return self._send_json(CTX.paper.close_position(pos_id, exit_px, body.get("reason", "MANUAL_EXIT")))

            if path == "/api/paper/reset":
                cap = float(body.get("initial_capital", CONFIG.initial_capital))
                return self._send_json({"ok": True, "paper": CTX.paper.reset(cap)})

            if path == "/api/risk":
                s = CTX.risk.update_settings(body)
                return self._send_json({"ok": True, "risk": s.to_dict()})

            if path == "/api/risk/kill-switch":
                action = body.get("action", "trigger")
                if action == "reset":
                    CTX.risk.reset_kill_switch()
                else:
                    CTX.risk.trigger_kill_switch(body.get("reason", "Manual kill switch activated from UI"))
                    CTX.stop_bot()
                return self._send_json({"ok": True, "risk": CTX.risk.settings.to_dict()})

            if path == "/api/bot/start":
                return self._send_json(CTX.start_bot(body))

            if path == "/api/bot/stop":
                return self._send_json(CTX.stop_bot())

            return self._send_json({"error": "Unknown API endpoint"}, 404)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 500)


def main() -> None:
    server = ThreadingHTTPServer((CONFIG.host, CONFIG.port), TradingHTTPHandler)
    print(f"============================================================")
    print(f"  Groww TradeLab — Screener, Backtester & Auto-Trader UI")
    print(f"  URL:  http://{CONFIG.host}:{CONFIG.port}")
    print(f"  Mode: {CONFIG.trading_mode.upper()} (live_allowed={CONFIG.is_live_allowed})")
    print(f"  Groww SDK installed: {CTX.groww.sdk_installed} | connected: {CTX.groww.is_connected}")
    print(f"============================================================")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        CTX.stop_bot()
        CTX.groww.stop_ltp_stream()
        server.server_close()


if __name__ == "__main__":
    main()
