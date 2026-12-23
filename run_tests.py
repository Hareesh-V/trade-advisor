"""Comprehensive test suite for Groww TradeLab.

Run with:
    py run_tests.py
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from config import AppConfig
from core.advisor import SimpleAdvisor
from core.backtester import BacktestEngine, estimate_indian_charges
from core.data_provider import MarketDataProvider
from core.groww_client import GrowwClient
from core.indicators import compute_all_indicators, latest_snapshot
from core.models import Candle, OrderRequest
from core.nse_universe import NSEUniverseStore
from core.paper_broker import PaperBroker
from core.patterns import detect_candlestick_patterns
from core.pretrade import TradeJournal, evaluate_pretrade_plan
from core.price_action import compute_price_action_bundle
from core.risk import RiskGuardrails
from core.screener import ScreenerEngine
from core.storage import UserStore
from core.strategies import SL_STRATEGIES, STRATEGIES, evaluate_bar


def test_indicators():
    provider = MarketDataProvider()
    candles, src = provider.get_candles("RELIANCE", "NSE", "CASH", "15m", bars=260, source_override="demo")
    assert src == "demo" and len(candles) == 260
    ind = compute_all_indicators(candles, is_intraday=True)
    snap = latest_snapshot(ind, candles)
    for k in ("ltp", "ema_9", "ema_20", "ema_50", "ema_200", "rsi_14", "macd_line", "vwap", "supertrend", "adx_14", "atr_14", "bb_upper", "bb_lower", "stoch_k", "vol_ratio", "pivots"):
        assert snap[k] is not None, f"Indicator {k} should not be None"
    assert 0 <= snap["rsi_14"] <= 100
    assert 0 <= snap["stoch_k"] <= 100
    assert snap["bb_upper"] > snap["bb_lower"]
    print("[PASS] Indicators computed accurately")


def test_strategies_and_screener():
    provider = MarketDataProvider()
    screener = ScreenerEngine(provider)
    for strat_id, meta in STRATEGIES.items():
        res = screener.scan(strategy_id=strat_id, timeframe=meta.default_timeframe, source_override="demo")
        assert res["summary"]["total"] > 0, f"Screener returned 0 rows for {strat_id}"
        assert set(r["signal"] for r in res["results"]).issubset({"BUY", "SELL", "HOLD"})
    print(f"[PASS] All {len(STRATEGIES)} strategies scanned cleanly via ScreenerEngine")


def test_backtester_and_sl_modes():
    provider = MarketDataProvider()
    bt = BacktestEngine(provider)
    for sl_id in SL_STRATEGIES:
        r = bt.run_single(
            symbol="TMPV",
            exchange="NSE",
            strategy_id="ema_vwap_momentum",
            timeframe="15m",
            sl_strategy=sl_id,
            initial_capital=100000,
            position_size_pct=40,
            bars=320,
            source_override="demo",
        )
        assert r.final_capital > 0
        assert len(r.equity_curve) > 5
    ranked = bt.rank_stocks(strategy_id="supertrend_swing", timeframe="1d", sl_strategy="trailing_atr", bars=260, source_override="demo")
    assert ranked["count"] >= 15
    assert ranked["rankings"][0]["score"] >= ranked["rankings"][-1]["score"]
    # Verify charges sanity
    chg_intra = estimate_indian_charges(50000, 50500, is_intraday=True)
    chg_del = estimate_indian_charges(50000, 50500, is_intraday=False)
    assert chg_intra > 0 and chg_del > chg_intra
    print(f"[PASS] Backtester verified across all {len(SL_STRATEGIES)} SL modes + multi-stock ranking + Indian charges")


def test_risk_guardrails():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "test.db"
        cfg = AppConfig(db_path=db, max_capital_per_trade=50000, max_order_value=60000, max_open_positions=2, max_daily_loss=5000, max_daily_loss_pct=5.0, require_stop_loss=True)
        risk = RiskGuardrails(db, cfg)

        # 1. Missing SL blocked
        ok, reasons = risk.validate_order(
            OrderRequest("WIPRO", 10, "BUY", ltp=300), "paper", 0, 0, 0, 500000
        )
        assert not ok and any("Stop-loss" in r for r in reasons)

        # 2. Inverted SL blocked
        ok, reasons = risk.validate_order(
            OrderRequest("WIPRO", 10, "BUY", stop_loss=310, ltp=300), "paper", 0, 0, 0, 500000
        )
        assert not ok and any("below entry" in r for r in reasons)

        # 3. Valid order passes
        ok, reasons = risk.validate_order(
            OrderRequest("WIPRO", 10, "BUY", stop_loss=290, ltp=300), "paper", 0, 0, 0, 500000
        )
        assert ok and reasons == []

        # 4. Capital per trade limit blocked
        ok, reasons = risk.validate_order(
            OrderRequest("RELIANCE", 30, "BUY", stop_loss=2800, ltp=2900), "paper", 0, 0, 0, 500000
        )
        assert not ok and any("capital per trade" in r for r in reasons)

        # 5. Live mode blocked when not confirmed/connected
        ok, reasons = risk.validate_order(
            OrderRequest("WIPRO", 10, "BUY", stop_loss=290, ltp=300), "live", 0, 0, 0, 500000, live_ready=False
        )
        assert not ok and any("LIVE mode" in r for r in reasons)

        # 6. Daily loss cap triggers kill switch
        ok, reasons = risk.validate_order(
            OrderRequest("WIPRO", 10, "BUY", stop_loss=290, ltp=300), "paper", 0, 0, -6000, 500000
        )
        assert not ok and risk.settings.kill_switch_active
        risk.reset_kill_switch()
        assert not risk.settings.kill_switch_active
        assert len(risk.get_audit_log()) >= 6
    print("[PASS] RiskGuardrails (SL, direction, sizing, live gate, kill switch, audit log)")


def test_paper_broker_lifecycle():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "paper.db"
        cfg = AppConfig(db_path=db, initial_capital=100000)
        broker = PaperBroker(db, cfg)

        # Market BUY fills immediately
        r1 = broker.place_order(OrderRequest("WIPRO", 10, "BUY", "MARKET", stop_loss=290, target=320, ltp=300))
        assert r1["order_status"] == "EXECUTED"

        # Limit BUY rests as OPEN, then modify and cancel
        r2 = broker.place_order(OrderRequest("INFY", 5, "BUY", "LIMIT", price=1700, stop_loss=1650, ltp=1890))
        assert r2["order_status"] == "OPEN"
        mod = broker.modify_order(r2["groww_order_id"], quantity=6, price=1710)
        assert mod["ok"]
        can = broker.cancel_order(r2["groww_order_id"])
        assert can["ok"] and can["order_status"] == "CANCELLED"

        # Auto-target close
        closed = broker.check_sl_and_targets({"NSE:WIPRO": 325.0})
        assert len(closed) == 1 and closed[0]["reason"] == "TARGET" and closed[0]["net_pnl"] > 0
        summary = broker.get_summary()
        assert summary["open_positions_count"] == 0 and summary["realized_pnl"] > 0
    print("[PASS] PaperBroker lifecycle (market, limit modify/cancel, target auto-exit, P&L)")


def test_groww_client_status():
    gc = GrowwClient()
    st = gc.status()
    assert "sdk_installed" in st and "connected" in st and "live_allowed" in st
    print(f"[PASS] GrowwClient initialized gracefully (sdk_installed={st['sdk_installed']}, connected={st['connected']})")


def test_price_action_detectors():
    provider = MarketDataProvider()
    candles, _ = provider.get_candles("RELIANCE", "NSE", "CASH", "1d", bars=220, source_override="demo")
    bench, _ = provider.get_candles("NIFTY26DECFUT", "NSE", "FNO", "1d", bars=220, source_override="demo")
    ind = compute_all_indicators(candles, is_intraday=False)
    pa = compute_price_action_bundle(candles, ind["rsi_14"], benchmark_candles=bench)
    for k in ("rsi_divergence", "cpr", "vcp_nr7", "liquidity_sweep", "fvg", "relative_strength"):
        assert k in pa, f"Missing detector {k}"
    assert pa["cpr"]["tc"] >= pa["cpr"]["bc"]
    assert pa["relative_strength"]["available"] is True
    assert pa["rsi_divergence"]["signal"] in ("BULLISH", "BEARISH", "NONE")
    assert pa["liquidity_sweep"]["signal"] in ("BULLISH", "BEARISH", "NONE")
    # Candlestick pattern check
    hammer = [Candle("d1", 100, 102, 99, 101, 1000), Candle("d2", 100, 100.5, 92, 99.8, 2000)]
    assert "Hammer / Pin Bar" in detect_candlestick_patterns(hammer)
    inside = [Candle("d1", 100, 110, 95, 105, 1000), Candle("d2", 102, 107, 98, 104, 800)]
    assert "Inside Bar" in detect_candlestick_patterns(inside)
    print("[PASS] All 6 non-lagging price-action + candlestick detectors verified")


def test_pretrade_and_journal():
    provider = MarketDataProvider()
    candles, _ = provider.get_candles("RELIANCE", "NSE", "CASH", "1d", bars=120, source_override="demo")
    px = candles[-1].close

    # 1. Missing SL -> hard NO-TRADE
    r1 = evaluate_pretrade_plan("RELIANCE", "BUY", px, 0, px * 1.05, 100000, 1.0, False, candles, {"mood": "NEUTRAL"})
    assert r1["verdict"] == "NO-TRADE" and r1["hard_blocks"] >= 1

    # 2. Poor R:R (< 1.3) -> hard NO-TRADE
    r2 = evaluate_pretrade_plan("RELIANCE", "BUY", px, px * 0.96, px * 1.02, 100000, 1.0, False, candles, {"mood": "NEUTRAL"})
    assert r2["verdict"] == "NO-TRADE" and r2["rr_ratio"] < 1.3

    # 3. Clean trade plan passes with capped safe qty
    r3 = evaluate_pretrade_plan("RELIANCE", "BUY", px, px * 0.98, px * 1.05, 100000, 1.0, False, candles, {"mood": "RISK-ON"})
    assert r3["safe_qty"] >= 1 and r3["max_loss_if_sl"] <= 1050.0 and r3["rr_ratio"] >= 2.0

    # 4. Daily loss cap & consecutive loss streak guard in TradeJournal
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "j.db"
        j = TradeJournal(db)
        a = j.add_entry({"symbol": "INFY", "side": "BUY", "quantity": 10, "entry": 1500, "stop_loss": 1470, "target": 1560, "exit_price": 1400, "mistake": "No SL"})
        b = j.add_entry({"symbol": "TCS", "side": "BUY", "quantity": 10, "entry": 2500, "stop_loss": 2450, "target": 2600, "exit_price": 2250, "mistake": "Revenge"})
        stats = j.get_stats()
        assert stats["consecutive_losses"] == 2 and stats["cooldown_recommended"] is True
        assert stats["today_pnl"] == -3500.0
        r4 = evaluate_pretrade_plan("RELIANCE", "BUY", px, px * 0.98, px * 1.05, 100000, 1.0, False, candles, {"mood": "RISK-ON"}, journal_stats=stats, daily_loss_cap=3000.0)
        assert r4["verdict"] == "NO-TRADE" and r4["hard_blocks"] >= 1
        assert j.delete_entry(a["id"])["ok"] and j.delete_entry(b["id"])["ok"]
    print("[PASS] Pre-Trade 6-Gate Safety Audit & TradeJournal tilt guard verified")


def test_user_store_and_compare():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "store.db"
        cfg = AppConfig(db_path=db)
        store = UserStore(db, cfg)

        # Custom watchlist add/list/remove
        add_res = store.add_watchlist_symbol("ZOMATO", "NSE", "CASH", "Consumer Tech", 1, 250.0)
        assert add_res["ok"]
        full = store.get_full_watchlist()
        assert any(i.symbol == "ZOMATO" and i.exchange == "NSE" for i in full)
        rem_res = store.remove_watchlist_symbol("ZOMATO", "NSE")
        assert rem_res["ok"]

        # Alerts add/evaluate/delete
        al = store.add_alert("RELIANCE", "NSE", "RSI_14", ">", 40.0, "test alert")
        assert al["ok"]
        trig = store.evaluate_alerts({"NSE:RELIANCE": {"rsi_14": 62.5, "ltp": 2920.0}})
        assert len(trig) == 1 and trig[0]["value"] == 62.5
        alerts = store.list_alerts()
        assert alerts[0]["status"] == "TRIGGERED"
        assert store.delete_alert(al["id"])["ok"]

        # SimpleAdvisor Easy Mode ratings
        advisor = SimpleAdvisor(MarketDataProvider())
        picks = advisor.rate_watchlist(store.get_full_watchlist()[:6], style="overall")
        assert picks["summary"]["total"] == 6
        valid_ratings = {"STRONG BUY", "BUY", "HOLD / WAIT", "SELL", "STRONG SELL"}
        assert all(r["rating"] in valid_ratings and r["reasons"] for r in picks["results"])
        assert all(r["confirmation"] in ("CONFIRMED", "PARTIAL", "CONFLICT", "LOW") for r in picks["results"])
        assert all(len(r["leading_checks"]) == 7 for r in picks["results"])
        nse = NSEUniverseStore(db, cfg)
        st_nse = nse.status()
        assert len(st_nse["indices"]) == 20

    # Head-to-head strategy comparison
    bt = BacktestEngine(MarketDataProvider())
    cmp_res = bt.compare_strategies("RELIANCE", "NSE", "CASH", "15m", "atr", bars=240)
    assert len(cmp_res["results"]) == len(STRATEGIES)
    print(f"[PASS] UserStore, 8-strategy comparator, and SimpleAdvisor ratings verified")


if __name__ == "__main__":
    test_indicators()
    test_strategies_and_screener()
    test_backtester_and_sl_modes()
    test_risk_guardrails()
    test_paper_broker_lifecycle()
    test_groww_client_status()
    test_price_action_detectors()
    test_pretrade_and_journal()
    test_user_store_and_compare()
    print("\nALL TESTS PASSED!")
