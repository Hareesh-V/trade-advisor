"""Simple Picks — Plain-English Stock Rating & Non-Lagging Confirmation Engine.

Combines:
  1. Multi-timeframe consensus (15m / 1h / 1d) across all 14 strategies
  2. All 6 non-lagging / price-action confirmations:
     - RSI Bullish / Bearish Divergence
     - CPR (Central Pivot Range) + Narrow Day bias
     - PDH / PDL Sweep & Position
     - VCP / NR7 Volatility Contraction
     - Fair Value Gap (FVG) Retest
     - Relative Strength (RS) vs Nifty 50 benchmark
  3. Honest Confirmation Gate: flags CONFIRMED, PARTIAL, or CONFLICT when
     indicators disagree so you never blindly trust a single signal.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any, Dict, List, Optional

from config import WatchlistItem
from core.data_provider import MarketDataProvider, is_intraday_timeframe
from core.indicators import compute_all_indicators, latest_snapshot
from core.models import Candle
from core.price_action import compute_price_action_bundle
from core.strategies import (
    STRATEGIES,
    compute_composite_score,
    compute_stop_loss_and_target,
    evaluate_signal_with_lookback,
)


class SimpleAdvisor:
    def __init__(self, data_provider: MarketDataProvider) -> None:
        self.data_provider = data_provider

    def _get_benchmark(self, timeframe: str, force_refresh: bool = False) -> Optional[List[Candle]]:
        candles, src = self.data_provider.get_candles(
            symbol="NIFTY26DECFUT",
            exchange="NSE",
            segment="FNO",
            timeframe=timeframe,
            bars=220,
            force_refresh=force_refresh,
        )
        return candles if candles and len(candles) >= 30 else None

    def _analyze_one(
        self,
        item: WatchlistItem,
        style: str = "overall",
        force_refresh: bool = False,
        bench_candles: Optional[List[Candle]] = None,
        delivery_info: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        if style == "intraday":
            tfs = ["5m", "15m", "1h"]
            weights = {"5m": 0.25, "15m": 0.45, "1h": 0.30}
            plan_tf = "15m"
            strategy_filter = "intraday"
            rr_target = 2.0
        elif style == "swing":
            tfs = ["1h", "1d"]
            weights = {"1h": 0.35, "1d": 0.65}
            plan_tf = "1d"
            strategy_filter = "swing"
            rr_target = 2.2
        else:
            tfs = ["15m", "1h", "1d"]
            weights = {"15m": 0.25, "1h": 0.30, "1d": 0.45}
            plan_tf = "1d"
            strategy_filter = "all"
            rr_target = 2.0

        tf_data: Dict[str, Dict[str, Any]] = {}
        tf_trends: Dict[str, str] = {}
        weighted_score = 0.0
        total_w = 0.0

        for tf in tfs:
            candles, src = self.data_provider.get_candles(
                symbol=item.symbol,
                exchange=item.exchange,
                segment=item.segment,
                timeframe=tf,
                bars=220,
                force_refresh=force_refresh,
            )
            if len(candles) < 40:
                continue
            ind = compute_all_indicators(candles, is_intraday=is_intraday_timeframe(tf))
            snap = latest_snapshot(ind, candles)
            sc, bias = compute_composite_score(candles, ind, len(candles) - 1)
            tf_data[tf] = {"candles": candles, "ind": ind, "snap": snap, "score": sc, "bias": bias, "src": src}
            tf_trends[tf] = "Up" if bias == "BULLISH" else ("Down" if bias == "BEARISH" else "Sideways")
            w = weights.get(tf, 0.33)
            weighted_score += sc * w
            total_w += w

        if not tf_data or total_w <= 0:
            return None

        plan_bundle = tf_data.get(plan_tf) or list(tf_data.values())[-1]
        candles = plan_bundle["candles"]
        ind = plan_bundle["ind"]
        snap = plan_bundle["snap"]
        primary_src = plan_bundle["src"]
        ltp = float(snap["ltp"] or candles[-1].close)

        # ── Run all 6 non-lagging detectors on the active plan timeframe ─────
        pa = compute_price_action_bundle(candles, ind["rsi_14"], benchmark_candles=bench_candles)
        # Also evaluate CPR/PDHL & Sweep on 15m if available for sharper intraday precision
        intra_pa = pa
        if "15m" in tf_data and plan_tf != "15m":
            intra_pa = compute_price_action_bundle(tf_data["15m"]["candles"], tf_data["15m"]["ind"]["rsi_14"], benchmark_candles=None)

        checks: List[Dict[str, str]] = []
        leading_bull = 0
        leading_bear = 0
        pa_badges: List[Dict[str, str]] = []

        # 1. RSI Divergence
        div = pa["rsi_divergence"]
        if div["signal"] == "BULLISH":
            leading_bull += 1
            a = div["active"]
            checks.append({"name": "RSI Divergence", "status": "BULL", "detail": f"Bullish div (P {a['p1']}→{a['p2']}, RSI {a['r1']}→{a['r2']})"})
            pa_badges.append({"label": "BULL DIV", "tone": "bull"})
        elif div["signal"] == "BEARISH":
            leading_bear += 1
            a = div["active"]
            checks.append({"name": "RSI Divergence", "status": "BEAR", "detail": f"Bearish div (P {a['p1']}→{a['p2']}, RSI {a['r1']}→{a['r2']})"})
            pa_badges.append({"label": "BEAR DIV", "tone": "bear"})
        else:
            checks.append({"name": "RSI Divergence", "status": "NEUTRAL", "detail": "No recent divergence"})

        # 2. CPR Bias (from intraday 15m when available)
        cpr = intra_pa["cpr"]
        narrow_txt = " · Narrow day" if cpr["is_narrow"] else ""
        if cpr["position"] == "ABOVE_TC":
            leading_bull += 1
            checks.append({"name": "CPR Pivot", "status": "BULL", "detail": f"Above TC ₹{cpr['tc']}{narrow_txt}"})
            if cpr["is_narrow"]:
                pa_badges.append({"label": "NARROW CPR↑", "tone": "bull"})
        elif cpr["position"] == "BELOW_BC":
            leading_bear += 1
            checks.append({"name": "CPR Pivot", "status": "BEAR", "detail": f"Below BC ₹{cpr['bc']}{narrow_txt}"})
            if cpr["is_narrow"]:
                pa_badges.append({"label": "NARROW CPR↓", "tone": "bear"})
        else:
            checks.append({"name": "CPR Pivot", "status": "NEUTRAL", "detail": f"Inside range ₹{cpr['bc']}–₹{cpr['tc']}{narrow_txt}"})

        # 3. PDH / PDL & Liquidity Sweep
        sw = intra_pa["liquidity_sweep"]
        pdhl = cpr["pdhl_status"]
        if sw["signal"] == "BULLISH" or pdhl == "SWEPT_PDL":
            leading_bull += 1
            checks.append({"name": "PDH/PDL & Sweep", "status": "BULL", "detail": f"Bullish stop-hunt sweep reclaimed support"})
            pa_badges.append({"label": "SWEEP LOW", "tone": "bull"})
        elif sw["signal"] == "BEARISH" or pdhl == "SWEPT_PDH":
            leading_bear += 1
            checks.append({"name": "PDH/PDL & Sweep", "status": "BEAR", "detail": f"Bearish stop-hunt sweep rejected resistance"})
            pa_badges.append({"label": "SWEEP HIGH", "tone": "bear"})
        elif pdhl == "ABOVE_PDH":
            leading_bull += 1
            checks.append({"name": "PDH/PDL & Sweep", "status": "BULL", "detail": f"Trading above prev day high ₹{cpr['pdh']}"})
        elif pdhl == "BELOW_PDL":
            leading_bear += 1
            checks.append({"name": "PDH/PDL & Sweep", "status": "BEAR", "detail": f"Trading below prev day low ₹{cpr['pdl']}"})
        else:
            checks.append({"name": "PDH/PDL & Sweep", "status": "NEUTRAL", "detail": f"Inside prev day range (₹{cpr['pdl']}–₹{cpr['pdh']})"})

        # 4. VCP / NR7
        vcp = pa["vcp_nr7"]
        if vcp["breakout_dir"] == "UP":
            leading_bull += 1
            checks.append({"name": "VCP / NR7", "status": "BULL", "detail": f"Breakout above tight box ₹{vcp['range_high']}"})
            pa_badges.append({"label": "VCP BREAK↑", "tone": "bull"})
        elif vcp["breakout_dir"] == "DOWN":
            leading_bear += 1
            checks.append({"name": "VCP / NR7", "status": "BEAR", "detail": f"Breakdown below tight box ₹{vcp['range_low']}"})
            pa_badges.append({"label": "VCP BREAK↓", "tone": "bear"})
        elif vcp["state"] in ("VCP_NR7_READY", "VCP_TIGHT", "NR7"):
            checks.append({"name": "VCP / NR7", "status": "WATCH", "detail": f"{vcp['state'].replace('_', ' ')} — big move coiling"})
            pa_badges.append({"label": "NR7/VCP", "tone": "warn"})
        else:
            checks.append({"name": "VCP / NR7", "status": "NEUTRAL", "detail": "Normal volatility range"})

        # 5. Fair Value Gap (FVG) Retest
        fvg = pa["fvg"]
        if fvg["retest"] == "BULLISH_RETEST" and fvg["retest_zone"]:
            leading_bull += 1
            z = fvg["retest_zone"]
            checks.append({"name": "FVG Zone", "status": "BULL", "detail": f"Bouncing off Bullish FVG ₹{z['bottom']}–₹{z['top']}"})
            pa_badges.append({"label": "BULL FVG", "tone": "bull"})
        elif fvg["retest"] == "BEARISH_RETEST" and fvg["retest_zone"]:
            leading_bear += 1
            z = fvg["retest_zone"]
            checks.append({"name": "FVG Zone", "status": "BEAR", "detail": f"Rejected at Bearish FVG ₹{z['bottom']}–₹{z['top']}"})
            pa_badges.append({"label": "BEAR FVG", "tone": "bear"})
        else:
            checks.append({"name": "FVG Zone", "status": "NEUTRAL", "detail": f"{len(fvg['zones'])} open imbalance zone(s), no active retest"})

        # 6. Relative Strength vs Nifty 50
        rs = pa["relative_strength"]
        if rs["available"]:
            if rs["status"] == "LEADER":
                leading_bull += 1
                checks.append({"name": "RS vs Nifty", "status": "BULL", "detail": f"Leader ({rs['rs_20']:+.1f}% vs Nifty over 20 bars)"})
                pa_badges.append({"label": f"RS +{rs['rs_20']:.1f}%", "tone": "bull"})
            elif rs["status"] == "LAGGARD":
                leading_bear += 1
                checks.append({"name": "RS vs Nifty", "status": "BEAR", "detail": f"Laggard ({rs['rs_20']:+.1f}% vs Nifty over 20 bars)"})
                pa_badges.append({"label": f"RS {rs['rs_20']:.1f}%", "tone": "bear"})
            else:
                checks.append({"name": "RS vs Nifty", "status": "NEUTRAL", "detail": f"Moving inline with Nifty ({rs['rs_20']:+.1f}%)"})
        else:
            checks.append({"name": "RS vs Nifty", "status": "NEUTRAL", "detail": "Benchmark unavailable"})

        # 7. Institutional Delivery % (from official NSE Bhavcopy)
        deliv_per = None
        turnover_cr = None
        if delivery_info:
            deliv_per = delivery_info.get("deliv_per")
            turnover_cr = delivery_info.get("turnover_cr")
            eod_chg = delivery_info.get("eod_change_pct", 0.0)
            if delivery_info.get("is_circuit"):
                checks.append({"name": "NSE Delivery %", "status": "WATCH", "detail": f"Circuit-locked EOD bar (Deliv {deliv_per:.1f}%)"})
                pa_badges.append({"label": "CIRCUIT", "tone": "warn"})
            elif deliv_per is not None and deliv_per >= 52.0 and eod_chg >= 0.2:
                leading_bull += 1
                checks.append({"name": "NSE Delivery %", "status": "BULL", "detail": f"High delivery {deliv_per:.1f}% on up day (₹{turnover_cr:.1f} Cr)"})
                pa_badges.append({"label": f"DELIV {deliv_per:.0f}%↑", "tone": "bull"})
            elif deliv_per is not None and deliv_per >= 52.0 and eod_chg <= -0.5:
                leading_bear += 1
                checks.append({"name": "NSE Delivery %", "status": "BEAR", "detail": f"High delivery {deliv_per:.1f}% on down day (distribution)"})
                pa_badges.append({"label": f"DELIV {deliv_per:.0f}%↓", "tone": "bear"})
            else:
                checks.append({"name": "NSE Delivery %", "status": "NEUTRAL", "detail": f"Deliv {deliv_per:.1f}% · Turnover ₹{turnover_cr:.1f} Cr"})
        else:
            checks.append({"name": "NSE Delivery %", "status": "NEUTRAL", "detail": "Sync NSE Bhavcopy to enable"})

        # Strategy vote tally across matching strategies (now 14 total!)
        buy_votes = 0
        sell_votes = 0
        hold_votes = 0
        matched_signals: List[str] = []
        for sid, meta in STRATEGIES.items():
            if strategy_filter != "all" and meta.mode != strategy_filter:
                continue
            ev = evaluate_signal_with_lookback(sid, candles, ind, lookback_bars=3)
            if ev["signal"] == "BUY":
                buy_votes += 1
                matched_signals.append(f"{meta.name} (BUY)")
            elif ev["signal"] == "SELL":
                sell_votes += 1
                matched_signals.append(f"{meta.name} (SELL)")
            else:
                hold_votes += 1

        # Weighted blend: multi-timeframe trend + leading confirmation edge + strategy votes
        base_score = weighted_score / total_w
        leading_net = (leading_bull - leading_bear) * 5.0
        vote_net = (buy_votes - sell_votes) * 3.5
        final_score = max(0, min(100, int(round(base_score + max(-22.0, min(22.0, leading_net + vote_net))))))

        rsi_v = snap.get("rsi_14")
        adx_v = snap.get("adx_14") or 0.0
        atr_v = snap.get("atr_14") or (ltp * 0.015)
        vol_r = snap.get("vol_ratio") or 1.0
        atr_pct = (atr_v / max(ltp, 1e-6)) * 100.0
        is_proxy = primary_src == "yahoo" and item.segment in ("FNO", "COMMODITY")

        up_tfs = [tf for tf, tr in tf_trends.items() if tr == "Up"]
        dn_tfs = [tf for tf, tr in tf_trends.items() if tr == "Down"]

        # ── Honest Confirmation Gate ─────────────────────────────────────────
        has_conflict = (leading_bull >= 2 and leading_bear >= 2) or (len(up_tfs) > 0 and len(dn_tfs) > 0 and abs(leading_bull - leading_bear) <= 1)
        dominant_count = max(leading_bull, leading_bear)
        if has_conflict:
            confirmation = "CONFLICT"
        elif dominant_count >= 3 and min(leading_bull, leading_bear) <= 1:
            confirmation = "CONFIRMED"
        elif dominant_count >= 2:
            confirmation = "PARTIAL"
        else:
            confirmation = "LOW"

        # Honest score cap: reserve 80-100 exclusively for clean CONFIRMED setups
        if confirmation == "PARTIAL":
            final_score = min(final_score, 78) if final_score >= 50 else max(final_score, 22)
        elif confirmation in ("LOW", "CONFLICT"):
            final_score = min(final_score, 64) if final_score >= 50 else max(final_score, 36)

        # Risk level
        risk_points = 0
        if atr_pct >= 3.2:
            risk_points += 2
        elif atr_pct >= 1.8:
            risk_points += 1
        if rsi_v is not None and (rsi_v >= 75 or rsi_v <= 25):
            risk_points += 1
        if has_conflict:
            risk_points += 1
        if is_proxy or primary_src == "demo":
            risk_points += 1
        risk_level = "High" if risk_points >= 3 else ("Medium" if risk_points >= 1 else "Low")

        # Rating assignment (gated by confirmation!)
        if final_score >= 70 and confirmation == "CONFIRMED" and leading_bull > leading_bear and len(dn_tfs) == 0:
            rating = "STRONG BUY"
            action = "BUY"
        elif final_score >= 59 and leading_bull >= leading_bear and not (has_conflict and final_score < 66):
            rating = "BUY"
            action = "BUY"
        elif final_score <= 30 and confirmation == "CONFIRMED" and leading_bear > leading_bull and len(up_tfs) == 0:
            rating = "STRONG SELL"
            action = "SELL"
        elif final_score <= 41 and leading_bear >= leading_bull and not (has_conflict and final_score > 34):
            rating = "SELL"
            action = "SELL"
        else:
            rating = "HOLD / WAIT"
            action = "BUY" if final_score >= 50 else "SELL"

        cautions: List[str] = []
        if has_conflict:
            cautions.append(f"Mixed/conflicting signals ({leading_bull} bullish vs {leading_bear} bearish checks) — wait for confirmation.")
        if rsi_v is not None and rsi_v >= 72:
            if rating == "STRONG BUY":
                rating = "BUY"
            final_score = min(final_score, 78)
            cautions.append(f"DON'T CHASE: RSI is high ({rsi_v:.0f}) — wait for a pullback near support.")
        elif rsi_v is not None and rsi_v <= 28:
            if rating == "STRONG SELL":
                rating = "SELL"
            final_score = max(final_score, 22)
            cautions.append(f"Oversold (RSI {rsi_v:.0f}) — sharp bounce possible, don't chase shorts.")
        if plan_tf == "1d" and vol_r < 0.5:
            cautions.append("Today's daily volume is still partial (normal during market hours).")
        elif vol_r < 0.7:
            cautions.append("Low trading volume — breakout may lack follow-through.")
        if atr_pct >= 3.2:
            cautions.append(f"High volatility (~{atr_pct:.1f}% ATR) — reduce position size.")
        if is_proxy:
            cautions.append("Yahoo global/index proxy price (not exact INR futures contract).")
        if primary_src == "demo":
            cautions.append("Demo fallback data — verify live price on Groww.")

        reasons: List[str] = []
        total_checks = len(checks)
        if dominant_count >= 2:
            dir_word = "bullish" if leading_bull >= leading_bear else "bearish"
            reasons.append(f"{dominant_count}/{total_checks} non-lagging checks agree {dir_word} ({confirmation.lower()}).")
        if len(up_tfs) == len(tf_trends):
            reasons.append(f"Uptrend on all checked charts ({', '.join(up_tfs)}).")
        elif len(dn_tfs) == len(tf_trends):
            reasons.append(f"Downtrend on all checked charts ({', '.join(dn_tfs)}).")
        if buy_votes != sell_votes:
            reasons.append(f"Strategies vote {buy_votes} BUY / {hold_votes} HOLD / {sell_votes} SELL.")
        if adx_v >= 25:
            reasons.append(f"Strong trend strength (ADX {adx_v:.0f}).")

        dist = abs(final_score - 50)
        if dist >= 20 and confirmation == "CONFIRMED":
            confidence = "High"
        elif dist >= 11 and not has_conflict:
            confidence = "Medium"
        else:
            confidence = "Low"

        sl_price, target_price = compute_stop_loss_and_target(
            side=action,
            entry_price=ltp,
            candles=candles,
            ind=ind,
            idx=len(candles) - 1,
            sl_strategy="swing_hl" if div["signal"] != "NONE" else "atr",
            atr_mult=1.8,
            rr_ratio=rr_target,
        )
        risk_pct = round(abs(ltp - sl_price) / max(ltp, 1e-6) * 100.0, 2)
        reward_pct = round(abs(target_price - ltp) / max(ltp, 1e-6) * 100.0, 2)

        if rating == "STRONG BUY":
            summary = f"Confirmed upward setup ({leading_bull}/{total_checks} leading checks agree)."
        elif rating == "BUY":
            summary = f"Bullish lean ({leading_bull}/{total_checks} bull vs {leading_bear}/{total_checks} bear) — use stop-loss."
        elif rating == "STRONG SELL":
            summary = f"Confirmed downward setup ({leading_bear}/{total_checks} leading checks agree)."
        elif rating == "SELL":
            summary = f"Bearish lean ({leading_bear}/{total_checks} bear vs {leading_bull}/{total_checks} bull) — stay cautious."
        elif has_conflict:
            summary = f"Conflicting indicators ({leading_bull} bull vs {leading_bear} bear) — WAIT."
        else:
            summary = "Not enough confirmation yet. Best to stay patient."

        return {
            "symbol": item.symbol,
            "exchange": item.exchange,
            "segment": item.segment,
            "sector": item.sector,
            "lot_size": item.lot_size,
            "ltp": round(ltp, 2),
            "change_pct": snap.get("change_pct") or 0.0,
            "rating": rating,
            "action": action,
            "score": final_score,
            "confidence": confidence,
            "confirmation": confirmation,
            "leading_bull": leading_bull,
            "leading_bear": leading_bear,
            "leading_checks": checks,
            "pa_badges": pa_badges[:4],
            "has_bull_div": div.get("signal") == "BULLISH",
            "risk_level": risk_level,
            "summary": summary,
            "reasons": reasons[:4],
            "cautions": cautions[:3],
            "tf_trends": tf_trends,
            "votes": {"buy": buy_votes, "sell": sell_votes, "hold": hold_votes},
            "matched_strategies": matched_signals[:4],
            "plan": {
                "timeframe": plan_tf,
                "entry": round(ltp, 2),
                "stop_loss": sl_price,
                "target": target_price,
                "risk_pct": risk_pct,
                "reward_pct": reward_pct,
                "rr_ratio": rr_target,
            },
            "data_source": primary_src,
            "is_proxy": is_proxy,
            "deliv_per": deliv_per,
            "turnover_cr": turnover_cr,
            "last_bar_time": candles[-1].timestamp,
        }

    def rate_watchlist(
        self,
        watchlist: List[WatchlistItem],
        style: str = "overall",
        rating_filter: str = "ALL",
        risk_filter: str = "ALL",
        search: str = "",
        force_refresh: bool = False,
        confirmed_only: bool = False,
        delivery_map: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        results: List[Dict[str, Any]] = []
        dmap = delivery_map or {}
        search_q = search.strip().upper()
        filtered_items = [
            it for it in watchlist
            if not search_q or search_q in it.symbol.upper() or search_q in it.sector.upper()
        ]
        bench_tf = "15m" if style == "intraday" else "1d"
        bench_candles = self._get_benchmark(bench_tf, force_refresh=force_refresh)

        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [
                pool.submit(self._analyze_one, it, style, force_refresh, bench_candles, dmap.get(it.symbol.upper()))
                for it in filtered_items
            ]
            for fut in as_completed(futs):
                try:
                    row = fut.result()
                    if row is not None:
                        results.append(row)
                except Exception:
                    pass

        summary = {
            "total": len(results),
            "strong_buy": sum(1 for r in results if r["rating"] == "STRONG BUY"),
            "buy": sum(1 for r in results if r["rating"] == "BUY"),
            "hold": sum(1 for r in results if r["rating"] == "HOLD / WAIT"),
            "sell": sum(1 for r in results if r["rating"] == "SELL"),
            "strong_sell": sum(1 for r in results if r["rating"] == "STRONG SELL"),
            "confirmed": sum(1 for r in results if r["confirmation"] == "CONFIRMED"),
            "conflicts": sum(1 for r in results if r["confirmation"] == "CONFLICT"),
            "sources": {
                "groww": sum(1 for r in results if r["data_source"] == "groww"),
                "yahoo": sum(1 for r in results if r["data_source"] == "yahoo"),
                "demo": sum(1 for r in results if r["data_source"] == "demo"),
            },
        }

        if rating_filter != "ALL":
            rf = rating_filter.upper()
            results = [r for r in results if r["rating"] == rf]
        if risk_filter != "ALL":
            results = [r for r in results if r["risk_level"].upper() == risk_filter.upper()]
        if confirmed_only:
            results = [r for r in results if r["confirmation"] == "CONFIRMED"]

        rating_rank = {"STRONG BUY": 0, "BUY": 1, "HOLD / WAIT": 2, "SELL": 3, "STRONG SELL": 4}
        conf_rank = {"CONFIRMED": 0, "PARTIAL": 1, "LOW": 2, "CONFLICT": 3}
        results.sort(key=lambda r: (rating_rank.get(r["rating"], 2), conf_rank.get(r["confirmation"], 2), -r["score"]))

        return {
            "style": style,
            "updated_at": datetime.now().strftime("%H:%M:%S"),
            "summary": summary,
            "results": results,
        }

    def analyze_instant_verdict(
        self,
        symbol: str,
        exchange: str = "NSE",
        capital: float = 100000.0,
        risk_pct: float = 1.0,
        delivery_map: Optional[Dict[str, Dict[str, Any]]] = None,
        market_mood: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Single-stock Instant Trade Decision Sheet answering:
        1. Can I enter right now? (YES / WAIT / NO)
        2. Rating (STRONG BUY / BUY / HOLD / WAIT / SELL / STRONG SELL)
        3. Entry, Stop-Loss, Target 1, Target 2, Safe Qty & Max ₹ Loss
        4. Expected Holding Time (Intraday vs Swing side-by-side)
        5. What invalidates the trade + plain-English checklist
        """
        sym = symbol.strip().upper()
        exch = exchange.strip().upper()
        item = WatchlistItem(
            symbol=sym,
            exchange=exch,
            segment="CASH",
            sector="NSE Equity",
            lot_size=1,
            base_price=1000.0,
            yahoo_symbol=f"{sym}.NS" if exch == "NSE" else f"{sym}.BO",
            volatility=0.018,
        )
        dmap = delivery_map or {}
        d_info = dmap.get(sym)
        mood = market_mood or {"mood": "NEUTRAL", "nifty_change_pct": 0.0, "vix": None}

        # Analyze both Intraday (15m) and Swing (1d) side-by-side
        bench_15m = self._get_benchmark("15m", force_refresh=False)
        bench_1d = self._get_benchmark("1d", force_refresh=False)
        intra = self._analyze_one(item, style="intraday", force_refresh=True, bench_candles=bench_15m, delivery_info=d_info)
        swing = self._analyze_one(item, style="swing", force_refresh=True, bench_candles=bench_1d, delivery_info=d_info)

        if not intra and not swing:
            return {"ok": False, "error": f"Could not load market data for '{sym}'. Check the exact NSE ticker symbol."}

        primary = swing or intra
        assert primary is not None
        ltp = primary["ltp"]
        plan_tf = primary["plan"]["timeframe"]
        candles, src = self.data_provider.get_candles(sym, exch, "CASH", plan_tf, bars=220, force_refresh=False)
        ind = compute_all_indicators(candles, is_intraday=is_intraday_timeframe(plan_tf))
        snap = latest_snapshot(ind, candles)
        atr_v = float(snap.get("atr_14") or (ltp * 0.018))
        rsi_v = snap.get("rsi_14")
        ema20_v = snap.get("ema_20")
        vwap_v = snap.get("vwap")
        st_val = snap.get("supertrend")
        st_dir = snap.get("supertrend_dir")

        # Determine clear "Can I enter right now?" answer + holding time for BOTH modes
        def _build_mode_plan(row: Optional[Dict[str, Any]], mode_name: str) -> Optional[Dict[str, Any]]:
            if not row:
                return None
            pl = row["plan"]
            entry = float(pl["entry"])
            sl = float(pl["stop_loss"])
            risk_d = abs(entry - sl)
            is_buy = row["action"] == "BUY"
            t1 = round(entry + risk_d * 1.5 if is_buy else max(0.05, entry - risk_d * 1.5), 2)
            t2 = round(entry + risk_d * 2.5 if is_buy else max(0.05, entry - risk_d * 2.5), 2)

            # Safe quantity strictly capped by user's risk budget
            max_loss_budget = max(100.0, float(capital) * (float(risk_pct) / 100.0))
            safe_qty = max(0, min(int(max_loss_budget // max(risk_d, 1e-6)), int(float(capital) // max(entry, 1e-6))))
            max_loss_actual = round(safe_qty * risk_d, 2)

            # Check entry timing & market mood
            stretched_buy = is_buy and any("DON'T CHASE" in c or "Stretched" in c for c in row.get("cautions", []))
            market_weak = mood.get("mood") == "CAUTION" and is_buy
            conflict = row["confirmation"] == "CONFLICT"

            if row["rating"] == "STRONG BUY" and not stretched_buy and not market_weak:
                can_enter = "YES"
                entry_advice = f"Enter near ₹{entry:.2f} with Stop-Loss placed immediately."
            elif row["rating"] == "BUY" and not conflict:
                if stretched_buy:
                    can_enter = "WAIT"
                    dip_zone = round(entry - atr_v * 0.8, 2)
                    entry_advice = f"Stretched right now — wait for a dip toward ₹{dip_zone:.2f} instead of chasing."
                elif market_weak:
                    can_enter = "CAUTION"
                    safe_qty = max(1, safe_qty // 2) if safe_qty > 0 else 0
                    max_loss_actual = round(safe_qty * risk_d, 2)
                    entry_advice = f"Market is weak today — enter only with HALF size near ₹{entry:.2f}."
                else:
                    can_enter = "YES"
                    entry_advice = f"Can enter near ₹{entry:.2f} with strict Stop-Loss."
            elif row["rating"] in ("SELL", "STRONG SELL"):
                can_enter = "NO — AVOID BUYING"
                entry_advice = f"Bearish setup ({row['leading_bear']} bear checks). Avoid fresh buys; protect existing holdings."
            else:
                can_enter = "WAIT"
                # Suggest realistic confirmation breakout trigger
                if mode_name == "intraday":
                    trig = round(max(filter(None, [vwap_v, ema20_v, st_val])) if is_buy else min(filter(None, [vwap_v, ema20_v, st_val])), 2) if any([vwap_v, ema20_v, st_val]) else entry
                    entry_advice = f"Wait for a 15m close {'above' if is_buy else 'below'} ₹{trig:.2f} with volume before entering."
                else:
                    trig = round((entry + atr_v * 0.7) if is_buy else (entry - atr_v * 0.7), 2)
                    entry_advice = f"Signals are mixed — wait for a daily close {'above' if is_buy else 'below'} ₹{trig:.2f}."

            # Realistic Holding Time estimate based on timeframe & ATR distance to Target 1 / Target 2
            mode_candles, _ = self.data_provider.get_candles(sym, exch, "CASH", "15m" if mode_name == "intraday" else "1d", bars=60, force_refresh=False)
            mode_atr = atr_v
            if len(mode_candles) >= 20:
                mi = compute_all_indicators(mode_candles, is_intraday=(mode_name == "intraday"))
                ms = latest_snapshot(mi, mode_candles)
                mode_atr = float(ms.get("atr_14") or atr_v)

            if mode_name == "intraday":
                bars_t1 = max(2, min(20, int(round(abs(t1 - entry) / max(mode_atr * 0.65, 1e-6)))))
                hrs_lo = max(1, int(round(bars_t1 * 15 / 60)))
                hrs_hi = min(6, max(hrs_lo + 1, hrs_lo + 2))
                hold_time = f"{hrs_lo}–{hrs_hi} hours (exit before 3:15 PM today)"
            else:
                d_lo = max(2, min(20, int(round(abs(t1 - entry) / max(mode_atr * 0.75, 1e-6)))))
                d_hi = max(d_lo + 2, min(35, int(round(abs(t2 - entry) / max(mode_atr * 0.65, 1e-6)))))
                hold_time = f"{d_lo}–{d_hi} trading days"

            invalidation = (
                f"Exit immediately if price closes below ₹{sl:.2f} — do NOT average down."
                if is_buy
                else f"Stop/reverse thesis if price closes above ₹{sl:.2f}."
            )

            return {
                "mode": mode_name,
                "timeframe": "15m" if mode_name == "intraday" else "1d",
                "rating": row["rating"],
                "action": row["action"],
                "confirmation": row["confirmation"],
                "score": row["score"],
                "risk_level": row["risk_level"],
                "can_enter": can_enter,
                "entry_advice": entry_advice,
                "entry": round(entry, 2),
                "stop_loss": round(sl, 2),
                "risk_pct": round(abs(entry - sl) / max(entry, 1e-6) * 100.0, 2),
                "target_1": t1,
                "target_1_pct": round(abs(t1 - entry) / max(entry, 1e-6) * 100.0, 2),
                "target_2": t2,
                "target_2_pct": round(abs(t2 - entry) / max(entry, 1e-6) * 100.0, 2),
                "safe_qty": safe_qty,
                "max_loss_inr": max_loss_actual,
                "capital_needed": round(safe_qty * entry, 2),
                "hold_time": hold_time,
                "invalidation": invalidation,
                "summary": row["summary"],
                "checks": row["leading_checks"],
                "reasons": row["reasons"],
                "cautions": row["cautions"],
                "pa_badges": row["pa_badges"],
                "votes": row["votes"],
                "tf_trends": row["tf_trends"],
                "deliv_per": row.get("deliv_per"),
                "last_bar_time": row["last_bar_time"],
            }

        intra_plan = _build_mode_plan(intra, "intraday")
        swing_plan = _build_mode_plan(swing, "swing")
        headline = swing_plan if swing_plan else intra_plan
        assert headline is not None

        return {
            "ok": True,
            "symbol": sym,
            "exchange": exch,
            "ltp": round(ltp, 2),
            "change_pct": primary["change_pct"],
            "source": src,
            "updated_at": datetime.now().strftime("%H:%M:%S"),
            "market_mood": mood,
            "capital": capital,
            "risk_pct": risk_pct,
            "snapshot": {
                "rsi_14": rsi_v,
                "ema_20": ema20_v,
                "vwap": vwap_v,
                "supertrend": st_val,
                "supertrend_dir": st_dir,
                "atr_14": round(atr_v, 2),
                "deliv_per": d_info.get("deliv_per") if d_info else None,
            },
            "intraday": intra_plan,
            "swing": swing_plan,
            "headline": headline,
        }
