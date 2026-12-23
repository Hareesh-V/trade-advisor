"""Standalone Automated Trading CLI using Groww's Official Python SDK (growwapi).

Defaults strictly to PAPER / DRY-RUN mode. Live orders require BOTH:
  - TRADING_MODE=live in .env
  - LIVE_TRADING_CONFIRMED=true in .env
  - valid GROWW_AUTH_TOKEN and installed `growwapi` package
  - passing `--live` explicitly on the command line

Examples:
  py groww_bot.py status
  py groww_bot.py scan --strategy ema_vwap_momentum --timeframe 5m
  py groww_bot.py backtest --symbol RELIANCE --strategy ema_swing_pullback --sl trailing_atr
  py groww_bot.py portfolio
  py groww_bot.py order --symbol WIPRO --side BUY --qty 5 --sl 298 --target 315
  py groww_bot.py stream --symbols RELIANCE TCS INFY --segment CASH
  py groww_bot.py autorun --strategy vwap_rsi_reversion --timeframe 5m --cycles 5
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime

from config import CONFIG, lookup_instrument
from core.backtester import BacktestEngine
from core.data_provider import MarketDataProvider
from core.groww_client import GrowwClient
from core.models import OrderRequest
from core.paper_broker import PaperBroker
from core.risk import RiskGuardrails
from core.screener import ScreenerEngine
from core.strategies import STRATEGIES


def build_services():
    groww = GrowwClient(CONFIG)
    data = MarketDataProvider(CONFIG, groww)
    screener = ScreenerEngine(data)
    backtester = BacktestEngine(data)
    risk = RiskGuardrails(CONFIG.db_path, CONFIG)
    paper = PaperBroker(CONFIG.db_path, CONFIG)
    return groww, data, screener, backtester, risk, paper


def cmd_status(args):
    groww, _, _, _, risk, paper = build_services()
    print(json.dumps({
        "groww": groww.status(),
        "risk_settings": risk.settings.to_dict(),
        "paper_summary": {
            k: v for k, v in paper.get_summary().items() if k != "positions"
        },
    }, indent=2))


def cmd_portfolio(args):
    groww, _, _, _, _, paper = build_services()
    if args.live and groww.is_connected:
        print("=== LIVE GROWW PORTFOLIO ===")
        print(json.dumps({
            "holdings": groww.get_holdings(),
            "positions_cash": groww.get_positions("CASH"),
            "positions_fno": groww.get_positions("FNO"),
            "margins": groww.get_margin_details(),
        }, indent=2, default=str))
    else:
        print("=== PAPER PORTFOLIO (dry-run) ===")
        print(json.dumps(paper.get_summary(), indent=2))


def cmd_history(args):
    _, data, _, _, _, _ = build_services()
    candles, src = data.get_candles(
        symbol=args.symbol,
        exchange=args.exchange,
        segment=args.segment,
        timeframe=args.timeframe,
        bars=args.bars,
    )
    print(f"Source: {src} | Candles: {len(candles)}")
    for c in candles[-10:]:
        print(f"  {c.timestamp}  O={c.open:.2f}  H={c.high:.2f}  L={c.low:.2f}  C={c.close:.2f}  V={int(c.volume)}")


def cmd_scan(args):
    _, _, screener, _, _, _ = build_services()
    res = screener.scan(
        strategy_id=args.strategy,
        timeframe=args.timeframe,
        exchange_filter=args.exchange,
        signal_filter=args.signal,
        sl_strategy=args.sl,
    )
    print(f"Strategy: {res['strategy']['name']} | TF: {res['timeframe']} | Sources: {res['sources']}")
    print(f"Summary: {res['summary']}")
    print("-" * 105)
    print(f"{'EXCH:SYMBOL':<22} {'SIG':<5} {'SCORE':>5} {'LTP':>10} {'ENTRY':>10} {'SL':>10} {'TARGET':>10}  REASON")
    print("-" * 105)
    for r in res["results"][:20]:
        key = f"{r['exchange']}:{r['symbol']}"
        print(f"{key:<22} {r['signal']:<5} {r['score']:>5} {r['indicators']['ltp']:>10.2f} {r['entry']:>10.2f} {r['stop_loss']:>10.2f} {r['target']:>10.2f}  {r['signal_reason']}")


def cmd_backtest(args):
    _, _, _, backtester, _, _ = build_services()
    if args.symbol:
        r = backtester.run_single(
            symbol=args.symbol,
            exchange=args.exchange,
            strategy_id=args.strategy,
            timeframe=args.timeframe,
            sl_strategy=args.sl,
            rr_ratio=args.rr,
            initial_capital=args.capital,
            bars=args.bars,
        )
        d = r.to_dict()
        d.pop("equity_curve", None)
        print(json.dumps(d, indent=2))
    else:
        ranked = backtester.rank_stocks(
            strategy_id=args.strategy,
            timeframe=args.timeframe,
            sl_strategy=args.sl,
            rr_ratio=args.rr,
            initial_capital=args.capital,
            bars=args.bars,
        )
        print(f"{'RANK':<5} {'SYMBOL':<20} {'SCORE':>6} {'RET%':>8} {'WIN%':>6} {'PF':>6} {'DD%':>7} {'TRADES':>6}")
        for idx, r in enumerate(ranked["rankings"], 1):
            print(f"{idx:<5} {r['exchange']}:{r['symbol']:<15} {r['score']:>6.1f} {r['return_pct']:>7.2f}% {r['win_rate']:>5.1f}% {r['profit_factor']:>6.2f} {r['max_drawdown_pct']:>6.2f}% {r['total_trades']:>6}")


def cmd_order(args):
    groww, data, _, _, risk, paper = build_services()
    item = lookup_instrument(args.symbol, args.exchange)
    candles, _ = data.get_candles(args.symbol, args.exchange, args.segment or item.segment, "5m", bars=40)
    ltp = candles[-1].close if candles else args.price
    mode = "live" if args.live else "paper"

    req = OrderRequest(
        trading_symbol=args.symbol.upper(),
        quantity=args.qty,
        transaction_type=args.side.upper(),
        order_type=args.type.upper(),
        exchange=args.exchange.upper(),
        segment=(args.segment or item.segment).upper(),
        product=args.product.upper(),
        price=args.price or ltp,
        trigger_price=args.trigger_price or 0.0,
        stop_loss=args.sl,
        target=args.target,
        strategy="cli_manual",
        ltp=ltp,
    )
    summary = paper.get_summary()
    allowed, reasons = risk.validate_order(
        req=req,
        mode=mode,
        open_positions_count=summary["open_positions_count"],
        trades_today_count=summary["trades_today_count"],
        daily_pnl=summary["daily_pnl"],
        account_equity=summary["equity"],
        live_ready=(CONFIG.is_live_allowed and groww.is_connected),
    )
    if not allowed:
        print(json.dumps({"ok": False, "mode": mode, "blocked_by_risk": reasons}, indent=2))
        sys.exit(1)

    if mode == "live":
        resp = groww.place_order(req)
    else:
        resp = paper.place_order(req)
    print(json.dumps({"ok": True, "mode": mode, "response": resp}, indent=2))


def cmd_modify(args):
    groww, _, _, _, _, paper = build_services()
    if args.live and groww.is_connected and CONFIG.is_live_allowed:
        resp = groww.modify_order(args.order_id, segment=args.segment, quantity=args.qty, price=args.price, trigger_price=args.trigger_price)
    else:
        resp = paper.modify_order(args.order_id, quantity=args.qty, price=args.price, trigger_price=args.trigger_price)
    print(json.dumps(resp, indent=2))


def cmd_cancel(args):
    groww, _, _, _, _, paper = build_services()
    if args.live and groww.is_connected and CONFIG.is_live_allowed:
        resp = groww.cancel_order(args.order_id, segment=args.segment)
    else:
        resp = paper.cancel_order(args.order_id)
    print(json.dumps(resp, indent=2))


def cmd_stream(args):
    groww, _, _, _, _, _ = build_services()
    if not groww.is_connected:
        print("GrowwAPI is not connected. Install `growwapi` and set GROWW_AUTH_TOKEN in .env to stream live WebSocket ticks.")
        sys.exit(1)
    print(f"Starting GrowwFeed WebSocket stream for {args.symbols} ({args.segment})... Press Ctrl+C to stop.")
    res = groww.start_ltp_stream(
        symbols=args.symbols,
        segment=args.segment,
        on_tick=lambda sym, ltp: print(f"[{datetime.now().strftime('%H:%M:%S')}] {sym}: ₹{ltp:.2f}"),
    )
    if not res.get("started"):
        print("Failed:", res)
        sys.exit(1)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        groww.stop_ltp_stream()
        print("Stream stopped.")


def cmd_autorun(args):
    groww, data, screener, _, risk, paper = build_services()
    mode = "live" if args.live else "paper"
    print(f"Starting Auto-Trader [{mode.upper()}] | strategy={args.strategy} | tf={args.timeframe} | sl={args.sl}")
    if mode == "live" and not (CONFIG.is_live_allowed and groww.is_connected):
        print("Refusing live auto-run: check TRADING_MODE=live, LIVE_TRADING_CONFIRMED=true, and Groww token.")
        sys.exit(1)

    for cycle in range(1, args.cycles + 1):
        print(f"\n--- Cycle {cycle}/{args.cycles} @ {datetime.now().strftime('%H:%M:%S')} ---")
        res = screener.scan(strategy_id=args.strategy, timeframe=args.timeframe, sl_strategy=args.sl, rr_ratio=args.rr)
        price_map = {f"{r['exchange']}:{r['symbol']}": r["entry"] for r in res["results"]}
        closed = paper.check_sl_and_targets(price_map)
        for c in closed:
            print(f"  [EXIT] {c}")

        actionable = [r for r in res["results"] if r["signal"] in ("BUY", "SELL") and r["signal_bar_offset"] == 0]
        print(f"  Found {len(actionable)} fresh signal(s).")

        for row in actionable[:2]:
            summary = paper.get_summary(price_map)
            entry = float(row["entry"])
            qty = max(1, int(min(risk.settings.max_capital_per_trade, summary["available_margin"]) // max(entry, 1.0)))
            if row["lot_size"] > 1:
                qty = (qty // row["lot_size"]) * row["lot_size"]
            if qty <= 0:
                continue
            req = OrderRequest(
                trading_symbol=row["symbol"],
                quantity=qty,
                transaction_type=row["signal"],
                order_type="MARKET",
                exchange=row["exchange"],
                segment=row["segment"],
                product="MIS" if res["strategy"]["mode"] == "intraday" else "CNC",
                price=entry,
                stop_loss=row["stop_loss"],
                target=row["target"],
                strategy=args.strategy,
                ltp=entry,
            )
            allowed, reasons = risk.validate_order(
                req=req,
                mode=mode,
                open_positions_count=summary["open_positions_count"],
                trades_today_count=summary["trades_today_count"],
                daily_pnl=summary["daily_pnl"],
                account_equity=summary["equity"],
                live_ready=(CONFIG.is_live_allowed and groww.is_connected),
            )
            if not allowed:
                print(f"  [RISK BLOCK] {row['symbol']} {row['signal']}: {reasons}")
                continue
            resp = groww.place_order(req) if mode == "live" else paper.place_order(req)
            print(f"  [ORDER {mode.upper()}] {row['symbol']} {row['signal']} x{qty} @ ~{entry:.2f} | SL={row['stop_loss']:.2f} TGT={row['target']:.2f} -> {resp}")

        if cycle < args.cycles:
            time.sleep(args.interval)


def main():
    parser = argparse.ArgumentParser(description="Groww Trading API CLI (Paper-first with Risk Guardrails)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Show Groww SDK, risk guardrails, and paper account status")

    p_port = sub.add_parser("portfolio", help="View holdings, positions, and available margin")
    p_port.add_argument("--live", action="store_true")

    p_hist = sub.add_parser("history", help="Fetch historical OHLCV candles")
    p_hist.add_argument("--symbol", required=True)
    p_hist.add_argument("--exchange", default="NSE")
    p_hist.add_argument("--segment", default="CASH")
    p_hist.add_argument("--timeframe", default="15m")
    p_hist.add_argument("--bars", type=int, default=120)

    p_scan = sub.add_parser("scan", help="Run intraday/swing screener")
    p_scan.add_argument("--strategy", default="ema_vwap_momentum", choices=list(STRATEGIES.keys()))
    p_scan.add_argument("--timeframe", default=None)
    p_scan.add_argument("--exchange", default="ALL")
    p_scan.add_argument("--signal", default="ALL")
    p_scan.add_argument("--sl", default=None)

    p_bt = sub.add_parser("backtest", help="Backtest single stock or rank watchlist")
    p_bt.add_argument("--symbol", default=None)
    p_bt.add_argument("--exchange", default="NSE")
    p_bt.add_argument("--strategy", default="ema_vwap_momentum", choices=list(STRATEGIES.keys()))
    p_bt.add_argument("--timeframe", default=None)
    p_bt.add_argument("--sl", default=None)
    p_bt.add_argument("--rr", type=float, default=None)
    p_bt.add_argument("--capital", type=float, default=100000.0)
    p_bt.add_argument("--bars", type=int, default=300)

    p_ord = sub.add_parser("order", help="Place risk-checked order (paper by default)")
    p_ord.add_argument("--symbol", required=True)
    p_ord.add_argument("--side", required=True, choices=["BUY", "SELL"])
    p_ord.add_argument("--qty", type=int, required=True)
    p_ord.add_argument("--type", default="MARKET", choices=["MARKET", "LIMIT", "SL", "SL-M"])
    p_ord.add_argument("--exchange", default="NSE")
    p_ord.add_argument("--segment", default=None)
    p_ord.add_argument("--product", default="MIS")
    p_ord.add_argument("--price", type=float, default=0.0)
    p_ord.add_argument("--trigger-price", type=float, default=0.0)
    p_ord.add_argument("--sl", type=float, default=None)
    p_ord.add_argument("--target", type=float, default=None)
    p_ord.add_argument("--live", action="store_true")

    p_mod = sub.add_parser("modify", help="Modify an open order")
    p_mod.add_argument("--order-id", required=True)
    p_mod.add_argument("--segment", default="CASH")
    p_mod.add_argument("--qty", type=int, default=None)
    p_mod.add_argument("--price", type=float, default=None)
    p_mod.add_argument("--trigger-price", type=float, default=None)
    p_mod.add_argument("--live", action="store_true")

    p_can = sub.add_parser("cancel", help="Cancel an open order")
    p_can.add_argument("--order-id", required=True)
    p_can.add_argument("--segment", default="CASH")
    p_can.add_argument("--live", action="store_true")

    p_str = sub.add_parser("stream", help="Stream live WebSocket LTP via GrowwFeed")
    p_str.add_argument("--symbols", nargs="+", required=True)
    p_str.add_argument("--segment", default="CASH")

    p_auto = sub.add_parser("autorun", help="Run automated strategy scanner & order loop")
    p_auto.add_argument("--strategy", default="ema_vwap_momentum", choices=list(STRATEGIES.keys()))
    p_auto.add_argument("--timeframe", default="5m")
    p_auto.add_argument("--sl", default="atr")
    p_auto.add_argument("--rr", type=float, default=2.0)
    p_auto.add_argument("--cycles", type=int, default=3)
    p_auto.add_argument("--interval", type=int, default=15)
    p_auto.add_argument("--live", action="store_true")

    args = parser.parse_args()
    dispatch = {
        "status": cmd_status,
        "portfolio": cmd_portfolio,
        "history": cmd_history,
        "scan": cmd_scan,
        "backtest": cmd_backtest,
        "order": cmd_order,
        "modify": cmd_modify,
        "cancel": cmd_cancel,
        "stream": cmd_stream,
        "autorun": cmd_autorun,
    }
    dispatch[args.cmd](args)


if __name__ == "__main__":
    main()
