# Groww TradeLab — Stock Screener, Risk Shield, Backtester & Groww API Trader

A local, risk-first Indian stock market analysis & paper-trading workstation (`NSE`, `BSE`, `F&O`, `MCX`) with **zero mandatory third-party dependencies** on Python 3.10+ (including Python 3.14).

## Clean 6-Tab Workspace

1. **Simple Picks:** Instant single-stock **Yes / Wait / No** Verdict Sheet (`15m + 1h + 1d`), Market Mood (`Nifty 50` + `India VIX`), collapsible Sector Heatmap, and plain-English cards backed by **7 non-lagging checks** (`RSI Divergence`, `CPR`, `PDH/PDL Sweep`, `VCP/NR7`, `FVG`, `RS vs Nifty`, `NSE Delivery %`) + **14 strategies**.
2. **All NSE & Movers:** Official NSE Cap/Sector universe (`2,800+` EQ stocks via Bhavcopy + Delivery %), local EOD `BUY/HOLD/SELL` ratings, live intraday price overlay, and **Big Movers (`10%–15%+`) DNA + Strict A+ (Top 15) Look-Alike Finder**.
3. **Risk Shield:** Layman-friendly auto-planner (enter just Stock + Capital + Horizon) with 6-Gate Safety Audit, Safe Max Qty, Devil's Advocate risk warnings, and SQLite **Trade Journal** with loss-streak tilt guard.
4. **Charts & Screener:** Interactive HTML5 Canvas Candlestick Chart (`CPR`, `FVG`, `RSI Divergence`, `Supertrend`, `VWAP`, `BB`, `Pivots`, X-axis timestamps) and 14-strategy Pro Screener with CSV export.
5. **Backtester:** Equity curve, Indian brokerage/STT/GST/stamp-duty model, 5 Stop-Loss strategies, watchlist ranker, and multi-strategy comparator.
6. **Settings & Help:** Multi-Timeframe Confluence, Custom Watchlist, Indicator Alerts, Paper/Auto-Trader with Kill Switch, `growwapi` SDK console, and Guide.

## Quick Start

```powershell
py run_tests.py   # Run full test suite
py app.py         # Start local server at http://127.0.0.1:8765
```

Or double-click `Start_Groww_TradeLab.bat` (or the **Groww TradeLab** Desktop shortcut) for standalone Windows app mode.

See [INSTRUCTION_SHEET.md](INSTRUCTION_SHEET.md) for the complete user & setup guide.
