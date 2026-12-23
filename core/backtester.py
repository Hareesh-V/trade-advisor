"""Event-driven Backtesting Engine & Multi-Stock Strategy Selector.

Features:
  - Supports all 8 intraday & swing strategies
  - 5 Stop-Loss strategies (ATR, Trailing ATR, Fixed %, Swing H/L, Supertrend)
  - Realistic Indian equity brokerage, STT, exchange txn, GST & stamp duty model
  - Slippage simulation (bps)
  - Intraday EOD square-off (no overnight gap risk for MIS strategies)
  - Full metrics: Net P&L, Win Rate, Profit Factor, Max DD, Sharpe, Expectancy, R-Multiples
  - Batch scanner mode to backtest & rank stocks to select the best candidates
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from config import DEFAULT_WATCHLIST, WatchlistItem, lookup_instrument
from core.data_provider import MarketDataProvider, is_intraday_timeframe
from core.indicators import compute_all_indicators
from core.models import BacktestResult, Candle, TradeRecord
from core.strategies import STRATEGIES, compute_stop_loss_and_target, evaluate_bar


def estimate_indian_charges(
    buy_value: float,
    sell_value: float,
    is_intraday: bool = True,
    brokerage_per_order: float = 20.0,
) -> float:
    """Approximate Groww/Indian equity brokerage + statutory charges (INR)."""
    turnover = buy_value + sell_value
    buy_brok = min(brokerage_per_order, buy_value * 0.0005)
    sell_brok = min(brokerage_per_order, sell_value * 0.0005)
    brokerage = buy_brok + sell_brok
    if is_intraday:
        stt = sell_value * 0.00025
        stamp = buy_value * 0.00003
    else:
        stt = turnover * 0.001
        stamp = buy_value * 0.00015
    txn = turnover * 0.0000325
    sebi = turnover * 0.000001
    gst = (brokerage + txn + sebi) * 0.18
    return round(brokerage + stt + stamp + txn + sebi + gst, 2)


class BacktestEngine:
    def __init__(self, data_provider: MarketDataProvider) -> None:
        self.data_provider = data_provider

    def run_single(
        self,
        symbol: str,
        exchange: str = "NSE",
        segment: str = "CASH",
        strategy_id: str = "ema_vwap_momentum",
        timeframe: Optional[str] = None,
        sl_strategy: Optional[str] = None,
        sl_pct: float = 1.5,
        atr_mult: float = 1.8,
        rr_ratio: Optional[float] = None,
        initial_capital: float = 100000.0,
        position_size_pct: float = 25.0,
        slippage_bps: float = 3.0,
        allow_short: bool = True,
        bars: int = 320,
        source_override: Optional[str] = None,
    ) -> BacktestResult:
        meta = STRATEGIES.get(strategy_id) or STRATEGIES["ema_vwap_momentum"]
        tf = (timeframe or meta.default_timeframe).lower()
        is_intra = is_intraday_timeframe(tf)
        sl_strat = sl_strategy or meta.default_sl_strategy
        rr = rr_ratio if rr_ratio is not None else meta.default_rr
        item = lookup_instrument(symbol, exchange)

        candles, _ = self.data_provider.get_candles(
            symbol=symbol,
            exchange=exchange,
            segment=segment or item.segment,
            timeframe=tf,
            bars=bars,
            source_override=source_override,
        )
        return self.simulate(
            candles=candles,
            symbol=symbol.upper(),
            exchange=exchange.upper(),
            strategy_id=meta.id,
            timeframe=tf,
            sl_strategy=sl_strat,
            sl_pct=sl_pct,
            atr_mult=atr_mult,
            rr_ratio=rr,
            initial_capital=initial_capital,
            position_size_pct=position_size_pct,
            slippage_bps=slippage_bps,
            allow_short=allow_short,
            lot_size=item.lot_size,
        )

    def simulate(
        self,
        candles: Sequence[Candle],
        symbol: str,
        exchange: str,
        strategy_id: str,
        timeframe: str,
        sl_strategy: str = "atr",
        sl_pct: float = 1.5,
        atr_mult: float = 1.8,
        rr_ratio: float = 2.0,
        initial_capital: float = 100000.0,
        position_size_pct: float = 25.0,
        slippage_bps: float = 3.0,
        allow_short: bool = True,
        lot_size: int = 1,
    ) -> BacktestResult:
        is_intra = is_intraday_timeframe(timeframe)
        ind = compute_all_indicators(candles, is_intraday=is_intra)

        equity = initial_capital
        peak_equity = initial_capital
        max_dd_inr = 0.0
        max_dd_pct = 0.0
        trades: List[TradeRecord] = []
        equity_curve: List[Dict[str, Any]] = []
        returns_series: List[float] = []

        # Active position state
        pos_side: Optional[str] = None
        entry_price = 0.0
        entry_time = ""
        entry_idx = 0
        qty = 0
        sl_price = 0.0
        initial_risk_per_unit = 0.0
        target_price = 0.0
        slip = slippage_bps / 10000.0

        def close_trade(exit_raw: float, exit_time: str, idx: int, reason: str) -> None:
            nonlocal equity, peak_equity, max_dd_inr, max_dd_pct, pos_side
            assert pos_side is not None
            if pos_side == "LONG":
                exit_px = exit_raw * (1.0 - slip)
                gross = (exit_px - entry_price) * qty
                buy_val = entry_price * qty
                sell_val = exit_px * qty
            else:
                exit_px = exit_raw * (1.0 + slip)
                gross = (entry_price - exit_px) * qty
                buy_val = exit_px * qty
                sell_val = entry_price * qty
            charges = estimate_indian_charges(buy_val, sell_val, is_intraday=is_intra)
            net = gross - charges
            pnl_pct = (net / max(buy_val, 1.0)) * 100.0
            r_mult = (gross / max(initial_risk_per_unit * qty, 1e-6)) if initial_risk_per_unit > 0 else 0.0

            prev_eq = equity
            equity += net
            if prev_eq > 0:
                returns_series.append((equity - prev_eq) / prev_eq)
            if equity > peak_equity:
                peak_equity = equity
            dd_inr = peak_equity - equity
            dd_pct = (dd_inr / peak_equity * 100.0) if peak_equity > 0 else 0.0
            if dd_inr > max_dd_inr:
                max_dd_inr = dd_inr
            if dd_pct > max_dd_pct:
                max_dd_pct = dd_pct

            trades.append(
                TradeRecord(
                    symbol=symbol,
                    exchange=exchange,
                    side=pos_side,
                    entry_time=entry_time,
                    exit_time=exit_time,
                    entry_price=round(entry_price, 2),
                    exit_price=round(exit_px, 2),
                    quantity=qty,
                    stop_loss=round(sl_price, 2),
                    target=round(target_price, 2),
                    exit_reason=reason,
                    gross_pnl=round(gross, 2),
                    charges=charges,
                    net_pnl=round(net, 2),
                    pnl_pct=round(pnl_pct, 2),
                    r_multiple=round(r_mult, 2),
                    bars_held=max(1, idx - entry_idx),
                )
            )
            pos_side = None

        n = len(candles)
        for i in range(30, n):
            c = candles[i]

            if pos_side is not None:
                # Trailing / Supertrend dynamic stop-loss update
                atr_v = ind["atr_14"][i] or (c.close * 0.012)
                if sl_strategy == "trailing_atr":
                    if pos_side == "LONG":
                        cand_sl = c.high - atr_v * atr_mult
                        if cand_sl > sl_price:
                            sl_price = cand_sl
                    else:
                        cand_sl = c.low + atr_v * atr_mult
                        if cand_sl < sl_price:
                            sl_price = cand_sl
                elif sl_strategy == "supertrend":
                    st_v = ind["supertrend"][i]
                    if st_v is not None:
                        if pos_side == "LONG" and st_v > sl_price and st_v < c.close:
                            sl_price = st_v
                        elif pos_side == "SHORT" and st_v < sl_price and st_v > c.close:
                            sl_price = st_v

                # Check SL / Target hit intra-bar (conservative: SL checked first)
                if pos_side == "LONG":
                    if c.low <= sl_price:
                        reason = "TRAILING_SL" if sl_strategy in ("trailing_atr", "supertrend") and sl_price > entry_price else "STOP_LOSS"
                        close_trade(sl_price, c.timestamp, i, reason)
                    elif c.high >= target_price:
                        close_trade(target_price, c.timestamp, i, "TARGET")
                else:
                    if c.high >= sl_price:
                        reason = "TRAILING_SL" if sl_strategy in ("trailing_atr", "supertrend") and sl_price < entry_price else "STOP_LOSS"
                        close_trade(sl_price, c.timestamp, i, reason)
                    elif c.low <= target_price:
                        close_trade(target_price, c.timestamp, i, "TARGET")

                # Intraday EOD square-off
                if pos_side is not None and is_intra:
                    is_last_bar_of_day = (i == n - 1) or (candles[i + 1].timestamp[:10] != c.timestamp[:10])
                    if is_last_bar_of_day or c.timestamp[11:16] >= "15:15":
                        close_trade(c.close, c.timestamp, i, "EOD_SQUARE_OFF")

            sig, _ = evaluate_bar(strategy_id, candles, ind, i)

            # Exit on opposite signal
            if pos_side is not None:
                if (pos_side == "LONG" and sig == "SELL") or (pos_side == "SHORT" and sig == "BUY"):
                    close_trade(c.close, c.timestamp, i, "SIGNAL")

            # Enter new position if flat
            if pos_side is None and sig in ("BUY", "SELL"):
                if sig == "SELL" and not allow_short:
                    pass
                elif is_intra and c.timestamp[11:16] >= "14:55":
                    pass  # Avoid fresh intraday entry right before square-off
                else:
                    alloc = equity * (position_size_pct / 100.0)
                    raw_entry = c.close * (1.0 + slip if sig == "BUY" else 1.0 - slip)
                    raw_qty = int(alloc // max(raw_entry, 1e-6))
                    if lot_size > 1:
                        raw_qty = (raw_qty // lot_size) * lot_size
                        if raw_qty == 0 and alloc >= raw_entry * lot_size * 0.15:
                            raw_qty = lot_size  # futures margin allowance in simulation
                    if raw_qty >= 1:
                        pos_side = "LONG" if sig == "BUY" else "SHORT"
                        entry_price = raw_entry
                        entry_time = c.timestamp
                        entry_idx = i
                        qty = raw_qty
                        sl_price, target_price = compute_stop_loss_and_target(
                            side=sig,
                            entry_price=entry_price,
                            candles=candles,
                            ind=ind,
                            idx=i,
                            sl_strategy=sl_strategy,
                            sl_pct=sl_pct,
                            atr_mult=atr_mult,
                            rr_ratio=rr_ratio,
                        )
                        initial_risk_per_unit = abs(entry_price - sl_price)

            # Mark-to-market equity curve (sampled to keep JSON compact)
            mtm = equity
            if pos_side == "LONG":
                mtm += (c.close - entry_price) * qty
            elif pos_side == "SHORT":
                mtm += (entry_price - c.close) * qty
            if i == n - 1 or i % max(1, (n - 30) // 120) == 0:
                equity_curve.append({"time": c.timestamp, "equity": round(mtm, 2)})

        if pos_side is not None and n > 0:
            close_trade(candles[-1].close, candles[-1].timestamp, n - 1, "END_OF_DATA")
            if equity_curve:
                equity_curve[-1]["equity"] = round(equity, 2)

        total_trades = len(trades)
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl <= 0]
        win_rate = (len(wins) / total_trades * 100.0) if total_trades > 0 else 0.0
        gross_win = sum(t.net_pnl for t in wins)
        gross_loss = abs(sum(t.net_pnl for t in losses))
        profit_factor = (gross_win / gross_loss) if gross_loss > 0 else (round(gross_win, 2) if gross_win > 0 else 0.0)
        avg_win = (gross_win / len(wins)) if wins else 0.0
        avg_loss = (-gross_loss / len(losses)) if losses else 0.0
        expectancy = (sum(t.net_pnl for t in trades) / total_trades) if total_trades > 0 else 0.0
        avg_r = (sum(t.r_multiple for t in trades) / total_trades) if total_trades > 0 else 0.0
        net_pnl = equity - initial_capital
        return_pct = (net_pnl / initial_capital * 100.0) if initial_capital > 0 else 0.0
        total_charges = sum(t.charges for t in trades)

        sharpe = 0.0
        if len(returns_series) >= 2:
            mean_r = sum(returns_series) / len(returns_series)
            var_r = sum((r - mean_r) ** 2 for r in returns_series) / (len(returns_series) - 1)
            sd_r = math.sqrt(var_r)
            if sd_r > 1e-9:
                sharpe = (mean_r / sd_r) * math.sqrt(min(252, max(12, total_trades * 4)))

        # Composite ranking score (0–100) for stock selection
        score = 50.0
        score += max(-20.0, min(25.0, return_pct * 2.2))
        score += max(-12.0, min(15.0, (win_rate - 45.0) * 0.45))
        score += max(-10.0, min(12.0, (min(profit_factor, 4.0) - 1.0) * 6.0))
        score -= min(18.0, max_dd_pct * 1.4)
        if total_trades < 2:
            score -= 10.0
        score = max(0.0, min(100.0, round(score, 1)))

        return BacktestResult(
            symbol=symbol,
            exchange=exchange,
            strategy=strategy_id,
            timeframe=timeframe,
            sl_strategy=sl_strategy,
            initial_capital=round(initial_capital, 2),
            final_capital=round(equity, 2),
            net_pnl=round(net_pnl, 2),
            return_pct=round(return_pct, 2),
            total_trades=total_trades,
            winning_trades=len(wins),
            losing_trades=len(losses),
            win_rate=round(win_rate, 1),
            profit_factor=round(min(profit_factor, 99.9), 2),
            max_drawdown_pct=round(max_dd_pct, 2),
            max_drawdown_inr=round(max_dd_inr, 2),
            sharpe_ratio=round(sharpe, 2),
            expectancy=round(expectancy, 2),
            avg_win=round(avg_win, 2),
            avg_loss=round(avg_loss, 2),
            avg_r_multiple=round(avg_r, 2),
            total_charges=round(total_charges, 2),
            score=score,
            equity_curve=equity_curve,
            trades=[t.to_dict() for t in trades],
        )

    def rank_stocks(
        self,
        strategy_id: str = "ema_vwap_momentum",
        timeframe: Optional[str] = None,
        sl_strategy: Optional[str] = None,
        sl_pct: float = 1.5,
        atr_mult: float = 1.8,
        rr_ratio: Optional[float] = None,
        initial_capital: float = 100000.0,
        position_size_pct: float = 25.0,
        exchange_filter: str = "ALL",
        segment_filter: str = "ALL",
        allow_short: bool = True,
        bars: int = 280,
        source_override: Optional[str] = None,
        watchlist: Optional[List[WatchlistItem]] = None,
    ) -> Dict[str, Any]:
        """Run backtest across multiple stocks to select the top-performing candidates."""
        items = watchlist or DEFAULT_WATCHLIST
        rankings: List[Dict[str, Any]] = []
        for item in items:
            if exchange_filter != "ALL" and item.exchange.upper() != exchange_filter.upper():
                continue
            if segment_filter != "ALL" and item.segment.upper() != segment_filter.upper():
                continue
            res = self.run_single(
                symbol=item.symbol,
                exchange=item.exchange,
                segment=item.segment,
                strategy_id=strategy_id,
                timeframe=timeframe,
                sl_strategy=sl_strategy,
                sl_pct=sl_pct,
                atr_mult=atr_mult,
                rr_ratio=rr_ratio,
                initial_capital=initial_capital,
                position_size_pct=position_size_pct,
                allow_short=allow_short,
                bars=bars,
                source_override=source_override,
            )
            d = res.to_dict()
            d.pop("equity_curve", None)
            d.pop("trades", None)
            d["sector"] = item.sector
            d["segment"] = item.segment
            rankings.append(d)

        rankings.sort(key=lambda r: (r["score"], r["return_pct"], r["profit_factor"]), reverse=True)
        return {
            "strategy_id": strategy_id,
            "timeframe": timeframe or (STRATEGIES[strategy_id].default_timeframe if strategy_id in STRATEGIES else "15m"),
            "sl_strategy": sl_strategy or (STRATEGIES[strategy_id].default_sl_strategy if strategy_id in STRATEGIES else "atr"),
            "count": len(rankings),
            "rankings": rankings,
        }

    def compare_strategies(
        self,
        symbol: str,
        exchange: str = "NSE",
        segment: str = "CASH",
        timeframe: str = "15m",
        sl_strategy: str = "atr",
        sl_pct: float = 1.5,
        atr_mult: float = 1.8,
        rr_ratio: float = 2.0,
        initial_capital: float = 100000.0,
        position_size_pct: float = 35.0,
        allow_short: bool = True,
        bars: int = 320,
    ) -> Dict[str, Any]:
        """Run all 8 built-in strategies head-to-head on a single stock."""
        rows: List[Dict[str, Any]] = []
        for strat_id, meta in STRATEGIES.items():
            res = self.run_single(
                symbol=symbol,
                exchange=exchange,
                segment=segment,
                strategy_id=strat_id,
                timeframe=timeframe,
                sl_strategy=sl_strategy,
                sl_pct=sl_pct,
                atr_mult=atr_mult,
                rr_ratio=rr_ratio,
                initial_capital=initial_capital,
                position_size_pct=position_size_pct,
                allow_short=allow_short,
                bars=bars,
            )
            d = res.to_dict()
            d.pop("equity_curve", None)
            d.pop("trades", None)
            d["strategy_name"] = meta.name
            d["mode"] = meta.mode
            rows.append(d)
        rows.sort(key=lambda r: (r["score"], r["return_pct"], r["profit_factor"]), reverse=True)
        return {
            "symbol": symbol.upper(),
            "exchange": exchange.upper(),
            "timeframe": timeframe,
            "sl_strategy": sl_strategy,
            "results": rows,
        }
