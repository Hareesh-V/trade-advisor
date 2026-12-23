# Groww TradeLab — Complete Instruction Sheet & Feature Guide

**Install Location:** `D:\GrowwTradeLab`  
**Desktop Shortcut:** `Groww TradeLab` (on your Desktop)  
**Local App URL:** `http://127.0.0.1:8765`  
**Default Theme:** **Light** (switchable in top bar: `☀ Light` · `◐ Slate` · `☾ Dark`)  
**Default Mode:** **Paper Trading / Dry-Run** (100% safe — zero real money used)

---

## 1. Quick Overview — The 6 Clean Tabs

1. **`Simple Picks`** *(Default Home)*
   - **Instant Stock Verdict:** Type **any NSE stock name** (e.g., `TITAN`, `RELIANCE`, `LGEINDIA`) into `Check any NSE stock...` and click **`Rate Live`**. In ~1 second you get:
     - **Can I enter right now?** (`YES` · `CAUTION` · `WAIT` · `NO — AVOID BUYING`)
     - **Rating:** `STRONG BUY` · `BUY` · `HOLD / WAIT` · `SELL` · `STRONG SELL`
     - **Auto-Calculated Trade Plan:** Entry, Stop-Loss, Target 1 (`1:1.5`), Target 2 (`1:2.5`), **Safe Qty** (capped to your risk budget), **Estimated Holding Time**, and **Invalidation Rule**
     - **Intraday (Today) ↔ Swing (Days)** toggle right inside the sheet
   - **Market Mood Bar:** Live **Nifty 50** + **India VIX** regime (`RISK-ON` / `NEUTRAL` / `CAUTION`) + collapsible **`Sectors ▾`** heatmap.
   - **Clean / Full Cards:** Defaults to **`Clean`** (5 essentials per card); click **`Details`** on any card to expand all **7 non-lagging checks** (`RSI Divergence`, `CPR`, `PDH/PDL Sweep`, `VCP/NR7`, `FVG`, `RS vs Nifty`, `NSE Delivery %`).

2. **`All NSE & Movers`** *(2 Sub-Tabs)*
   - **All NSE Stocks (2,800+):** Scans official NSE Cap Tiers (`Nifty 50`, `Next 50`, `Midcap 150`, `Smallcap 250`, `Microcap 250`, `Nifty 500`) and **14 Sectors** using cached NSE Daily Bhavcopy.
     - **`Rate All Stocks`:** Runs local EOD `BUY / HOLD / SELL` ratings across 1,500+ liquid stocks in ~1 second (zero Yahoo limits).
     - **`Live Today Prices`:** Pulls today's live LTP & % change for the top 50 rows alongside EOD Delivery %.
     - **`Rate` button on every row:** Opens the live `Simple Picks` Verdict Sheet for that stock.
     - **`Sync 65D History`:** Downloads official NSE index lists & daily Bhavcopy (click once after ~6 PM IST each day to add today's new file).
   - **Big Movers & Look-Alikes (10%+):** Reverse-engineers recent **+8% / +10% / +15%+** gainers (`Inside Bar`, `Doji`, `Hammer`, `Bullish Engulfing`, `Morning Star`, `NR7/VCP`, `Delivery %`) and finds **Strict A+ (Top 15)** look-alike stocks before they move (automatically excluding ETFs and already-spiked stocks).

3. **`Risk Shield`** *(Layman Auto-Planner + Trade Journal)*
   - Enter just **Stock Name**, **My Capital (₹)**, and **Swing / Intraday** → automatically calculates **Entry, Stop-Loss, Targets, Safe Qty, Max Loss ₹, and Holding Time** and runs a **6-Gate Discipline Audit** (Stop-Loss protection, Risk Budget, R:R, Don't Chase RSI check, Market Mood, and Daily Loss / Loss-Streak Tilt Guard).
   - Includes **Devil's Advocate ("How You Could Lose")** warnings and a persistent SQLite **Trade Journal** tracking Emotions, Mistakes, Win Rate, and consecutive-loss Cooldown alerts.

4. **`Charts & Screener`** *(2 Sub-Tabs)*
   - **Chart Lab:** Interactive Canvas candlestick chart with X-axis timestamps, volume bars, overlays (`EMA 9/20/50`, `VWAP`, `Bollinger Bands`, `Supertrend`, `Pivots`, `CPR+PDH/L`, `FVG`, `RSI Divergence`), and oscillator pane (`RSI`, `MACD`, `Stochastic`, `ADX`).
   - **Pro Screener:** Scans all **14 strategies** (`8` classic + `6` non-lagging price-action), with per-row data source badges (`YAHOO` / `PROXY` / `DEMO` / `GROWW`), Auto-Refresh, and **Export CSV**.

5. **`Backtester`**
   - Single-stock simulation with equity curve, X-axis dates, Win Rate, Profit Factor, Max Drawdown, Sharpe Ratio, slippage, and estimated Indian brokerage/STT/GST/stamp duty across **5 Stop-Loss modes** (`ATR`, `Trailing ATR`, `Fixed %`, `Swing H/L`, `Supertrend`).
   - **`Rank All Stocks`** + **`Compare All 8`** + **Export Trade Log CSV**.

6. **`Settings & Help`** *(4 Sub-Tabs)*
   - **Watchlist, Alerts & MTF:** Multi-Timeframe Confluence (`5m / 15m / 1h / 1d`), Custom Watchlist Manager (SQLite), and Price/Indicator Alerts.
   - **Paper & Auto-Trader:** SQLite Paper Broker, Risk Guardrails, Kill Switch, Order Ticket, and automated dry-run scanner loop.
   - **Groww API:** Official `growwapi` SDK status & setup guide.
   - **Guide:** In-app quick-reference checklist.

---

## 2. Launching & Stopping the Windows App

- **Start:** Double-click the **`Groww TradeLab`** icon on your Desktop (or `D:\GrowwTradeLab\Start_Groww_TradeLab.bat`).
- **Stop background server:** Double-click `D:\GrowwTradeLab\Stop_Groww_TradeLab.bat`.
- **Run self-tests anytime:**
  ```powershell
  cd D:\GrowwTradeLab
  py run_tests.py
  ```

---

## 3. Connecting Real Groww API (Optional)

1. Generate credentials in your Groww Trade API dashboard (`https://groww.in/trade-api/api-keys`).
2. Copy `D:\GrowwTradeLab\.env.example` → `D:\GrowwTradeLab\.env` and add `GROWW_AUTH_TOKEN` (never commit or share `.env`).
3. Install optional SDK (`py -m pip install growwapi pyotp` — use Python 3.11/3.12 venv if 3.14 wheels are unavailable).
4. Keep `TRADING_MODE=paper` until thoroughly tested.

---

## 4. Disclaimer

All ratings, verdicts, and backtests are **automated technical analysis for educational and paper-testing purposes** — not SEBI-registered financial advice or guaranteed profits. Always verify live prices on Groww, place a hard Stop-Loss order, and respect your daily loss limit.
