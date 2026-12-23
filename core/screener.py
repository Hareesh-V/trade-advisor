"""Stock Screener engine across intraday & swing strategies with full indicators."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from config import DEFAULT_WATCHLIST, WatchlistItem
from core.data_provider import MarketDataProvider, is_intraday_timeframe
from core.indicators import compute_all_indicators, latest_snapshot
from core.strategies import (
    STRATEGIES,
    compute_stop_loss_and_target,
    evaluate_signal_with_lookback,
)


class ScreenerEngine:
    def __init__(self, data_provider: MarketDataProvider) -> None:
        self.data_provider = data_provider

    def scan(
        self,
        strategy_id: str = "ema_vwap_momentum",
        mode: str = "all",  # all | intraday | swing
        timeframe: Optional[str] = None,
        exchange_filter: str = "ALL",  # ALL | NSE | BSE | MCX
        segment_filter: str = "ALL",  # ALL | CASH | FNO | COMMODITY
        signal_filter: str = "ALL",  # ALL | BUY | SELL | HOLD
        sl_strategy: Optional[str] = None,
        rr_ratio: Optional[float] = None,
        sl_pct: float = 1.5,
        atr_mult: float = 1.8,
        min_score: int = 0,
        search: str = "",
        source_override: Optional[str] = None,
        watchlist: Optional[List[WatchlistItem]] = None,
        force_refresh: bool = False,
    ) -> Dict[str, Any]:
        meta = STRATEGIES.get(strategy_id) or STRATEGIES["ema_vwap_momentum"]
        tf = (timeframe or meta.default_timeframe).lower()
        is_intra = is_intraday_timeframe(tf)
        sl_strat = sl_strategy or meta.default_sl_strategy
        rr = rr_ratio if rr_ratio is not None else meta.default_rr

        items = watchlist or DEFAULT_WATCHLIST
        rows: List[Dict[str, Any]] = []
        sources_used = set()
        search_q = search.strip().upper()

        for item in items:
            if exchange_filter != "ALL" and item.exchange.upper() != exchange_filter.upper():
                continue
            if segment_filter != "ALL" and item.segment.upper() != segment_filter.upper():
                continue
            if search_q and search_q not in item.symbol.upper() and search_q not in item.sector.upper():
                continue
            if mode == "intraday" and meta.mode != "intraday":
                pass

            candles, src = self.data_provider.get_candles(
                symbol=item.symbol,
                exchange=item.exchange,
                segment=item.segment,
                timeframe=tf,
                bars=260,
                source_override=source_override,
                force_refresh=force_refresh,
            )
            sources_used.add(src)
            if len(candles) < 40:
                continue

            ind = compute_all_indicators(candles, is_intraday=is_intra)
            snap = latest_snapshot(ind, candles)
            eval_res = evaluate_signal_with_lookback(meta.id, candles, ind, lookback_bars=4)

            sig = eval_res["signal"]
            if signal_filter != "ALL" and sig != signal_filter.upper():
                continue
            if eval_res["score"] < min_score:
                continue

            entry = snap["ltp"] or candles[-1].close
            side_for_levels = "BUY" if sig == "BUY" else ("SELL" if sig == "SELL" else ("BUY" if eval_res["score"] >= 50 else "SELL"))
            sl_price, target_price = compute_stop_loss_and_target(
                side=side_for_levels,
                entry_price=entry,
                candles=candles,
                ind=ind,
                idx=len(candles) - 1,
                sl_strategy=sl_strat,
                sl_pct=sl_pct,
                atr_mult=atr_mult,
                rr_ratio=rr,
            )
            risk_per_share = abs(entry - sl_price)
            risk_pct = (risk_per_share / entry * 100.0) if entry else 0.0

            rows.append(
                {
                    "symbol": item.symbol,
                    "exchange": item.exchange,
                    "segment": item.segment,
                    "sector": item.sector,
                    "lot_size": item.lot_size,
                    "timeframe": tf,
                    "strategy_id": meta.id,
                    "strategy_name": meta.name,
                    "mode": meta.mode,
                    "signal": sig,
                    "signal_reason": eval_res["reason"],
                    "signal_bar_offset": eval_res["signal_bar_offset"],
                    "score": eval_res["score"],
                    "bias": eval_res["bias"],
                    "entry": entry,
                    "stop_loss": sl_price,
                    "target": target_price,
                    "sl_strategy": sl_strat,
                    "risk_pct": round(risk_pct, 2),
                    "rr_ratio": rr,
                    "data_source": src,
                    "is_proxy": (src == "yahoo" and item.segment in ("FNO", "COMMODITY")),
                    "last_bar_time": candles[-1].timestamp,
                    "indicators": snap,
                }
            )

        # Rank BUY/SELL fresh signals first, then by conviction distance from 50
        def sort_key(r: Dict[str, Any]):
            sig_rank = 0 if r["signal"] in ("BUY", "SELL") and r["signal_bar_offset"] == 0 else (1 if r["signal"] in ("BUY", "SELL") else 2)
            conviction = -abs(r["score"] - 50)
            return (sig_rank, r["signal_bar_offset"], conviction)

        rows.sort(key=sort_key)

        summary = {
            "total": len(rows),
            "buy": sum(1 for r in rows if r["signal"] == "BUY"),
            "sell": sum(1 for r in rows if r["signal"] == "SELL"),
            "hold": sum(1 for r in rows if r["signal"] == "HOLD"),
            "bullish_bias": sum(1 for r in rows if r["bias"] == "BULLISH"),
            "bearish_bias": sum(1 for r in rows if r["bias"] == "BEARISH"),
        }
        return {
            "strategy": meta.to_dict(),
            "timeframe": tf,
            "sl_strategy": sl_strat,
            "sources": sorted(sources_used),
            "source_counts": {
                "groww": sum(1 for r in rows if r["data_source"] == "groww"),
                "yahoo": sum(1 for r in rows if r["data_source"] == "yahoo"),
                "demo": sum(1 for r in rows if r["data_source"] == "demo"),
            },
            "updated_at": datetime.now().strftime("%H:%M:%S"),
            "summary": summary,
            "results": rows,
        }
