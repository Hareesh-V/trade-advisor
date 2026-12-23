"""Big-Mover DNA Analyzer, Candlestick Pattern Detector & Look-Alike Finder.

Reverse-engineers stocks that moved 8% / 10% / 15%+ in NSE Bhavcopy history:
  1. Detects classic candlestick formations (Hammer, Bullish Engulfing,
     Inside Bar, Morning Star, Marubozu, Doji, Shooting Star).
  2. Extracts the exact Pre-Breakout DNA (1–3 days BEFORE the big surge):
     tightness (NR7/VCP), Delivery %, Volume, RSI, EMA20 position,
     RSI Divergence, Liquidity Sweep, FVG, and Candle Pattern.
  3. Scans all liquid NSE stocks on the latest day to find Look-Alike
     candidates sitting in a similar pre-breakout setup right now.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from config import AppConfig, CONFIG
from core.indicators import atr, ema, rsi
from core.models import Candle
from core.price_action import (
    detect_liquidity_sweep,
    detect_rsi_divergence,
    detect_vcp_nr7,
)


def detect_candlestick_patterns(candles: Sequence[Candle], idx: Optional[int] = None) -> List[str]:
    """Detect objective single-, 2-, and 3-candle price-action formations at bar `idx`."""
    if not candles:
        return []
    i = len(candles) - 1 if idx is None else idx
    if i < 0 or i >= len(candles):
        return []

    c = candles[i]
    rng = max(c.high - c.low, 1e-6)
    body = abs(c.close - c.open)
    body_pct = body / rng
    upper_wick = c.high - max(c.open, c.close)
    lower_wick = min(c.open, c.close) - c.low
    is_bull = c.close > c.open
    is_bear = c.close < c.open

    patterns: List[str] = []

    if body_pct <= 0.14:
        patterns.append("Doji")

    if body_pct >= 0.72 and is_bull and upper_wick <= rng * 0.15:
        patterns.append("Bullish Marubozu")

    if lower_wick >= max(body * 2.0, rng * 0.55) and upper_wick <= rng * 0.18:
        patterns.append("Hammer / Pin Bar")

    if upper_wick >= max(body * 2.0, rng * 0.55) and lower_wick <= rng * 0.18:
        patterns.append("Shooting Star")

    if i >= 1:
        p = candles[i - 1]
        p_body = abs(p.close - p.open)
        if c.high <= p.high and c.low >= p.low:
            patterns.append("Inside Bar")
        if is_bull and p.close < p.open and c.open <= p.close and c.close >= p.open and body > p_body:
            patterns.append("Bullish Engulfing")
        if is_bear and p.close > p.open and c.open >= p.close and c.close <= p.open and body > p_body:
            patterns.append("Bearish Engulfing")

    if i >= 2:
        c1, c2, c3 = candles[i - 2], candles[i - 1], c
        r1 = max(c1.high - c1.low, 1e-6)
        r2 = max(c2.high - c2.low, 1e-6)
        if (
            c1.close < c1.open
            and abs(c1.close - c1.open) / r1 >= 0.45
            and abs(c2.close - c2.open) / r2 <= 0.35
            and is_bull
            and c3.close > (c1.open + c1.close) / 2.0
        ):
            patterns.append("Morning Star")

    return patterns


ETF_SUFFIXES = ("BEES", "ETF", "IETF", "CASE", "GOLD", "SILVER", "ADD")


def is_etf_instrument(symbol: str, company: str = "") -> bool:
    s = symbol.upper()
    c = company.upper()
    if any(s.endswith(suf) for suf in ETF_SUFFIXES):
        return True
    if "ETF" in c or "EXCHANGE TRADED" in c or "BEES" in c or "MUTUAL FUND" in c:
        return True
    return False


class PatternFinder:
    def __init__(self, db_path: Path | None = None, config: AppConfig | None = None) -> None:
        self.config = config or CONFIG
        self.db_path = db_path or self.config.db_path

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _load_bhav_series(self, min_turnover_cr: float = 1.0, days_limit: int = 80) -> Dict[str, Any]:
        with self._conn() as conn:
            dates = [
                r["trade_date"]
                for r in conn.execute("SELECT DISTINCT trade_date FROM nse_bhavcopy ORDER BY trade_date DESC LIMIT ?", (days_limit,)).fetchall()
            ]
            if not dates:
                return {"dates": [], "by_sym": {}, "company_map": {}}
            oldest_d = dates[-1]
            rows = conn.execute(
                """
                SELECT trade_date, symbol, open, high, low, close, prev_close, volume, turnover_lacs, deliv_per, is_circuit
                FROM nse_bhavcopy
                WHERE trade_date >= ?
                ORDER BY symbol, trade_date ASC
                """,
                (oldest_d,),
            ).fetchall()
            company_map: Dict[str, Dict[str, str]] = {}
            for r in conn.execute("SELECT symbol, company_name, industry FROM nse_constituents").fetchall():
                if r["symbol"] not in company_map:
                    company_map[r["symbol"]] = {"company": r["company_name"], "industry": r["industry"]}

        by_sym: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            by_sym.setdefault(r["symbol"], []).append(dict(r))

        return {"dates": dates, "by_sym": by_sym, "company_map": company_map, "min_turnover_cr": min_turnover_cr}

    def _extract_pre_dna(self, series: List[Dict[str, Any]], idx: int) -> Dict[str, Any]:
        """Extract pre-breakout DNA at bar `idx` (using only bars <= idx)."""
        candles = [
            Candle(
                timestamp=x["trade_date"],
                open=float(x["open"]),
                high=float(x["high"]),
                low=float(x["low"]),
                close=float(x["close"]),
                volume=float(x["volume"]),
            )
            for x in series[: idx + 1]
        ]
        closes = [c.close for c in candles]
        highs = [c.high for c in candles]
        c = candles[-1]
        rng_pct = ((c.high - c.low) / c.close * 100.0) if c.close > 0 else 0.0
        close_pos = ((c.close - c.low) / max(c.high - c.low, 1e-6) * 100.0)

        prior_vols = [x.volume for x in candles[:-1]]
        avg_vol = (sum(prior_vols[-20:]) / min(20, len(prior_vols))) if prior_vols else max(c.volume, 1.0)
        vol_ratio = (c.volume / avg_vol) if avg_vol > 0 else 1.0

        prior_deliv = [float(x["deliv_per"]) for x in series[:idx]]
        avg_deliv = (sum(prior_deliv[-20:]) / min(20, len(prior_deliv))) if prior_deliv else float(series[idx]["deliv_per"])
        deliv_per = float(series[idx]["deliv_per"])

        ema20_s = ema(closes, min(20, max(5, len(closes) - 1)))
        above_ema20 = bool(ema20_s[-1] and c.close >= ema20_s[-1])
        ema20_dist = ((c.close - ema20_s[-1]) / ema20_s[-1] * 100.0) if (ema20_s[-1] and ema20_s[-1] > 0) else 0.0

        rsi_s = rsi(closes, 14) if len(closes) > 15 else [None] * len(closes)
        rsi_v = float(rsi_s[-1]) if rsi_s[-1] is not None else 50.0

        hi20 = max(highs[-min(20, len(highs)) :])
        dist_20d_high = ((c.close - hi20) / hi20 * 100.0) if hi20 > 0 else 0.0

        vcp = detect_vcp_nr7(candles) if len(candles) >= 26 else {"is_nr7": False, "is_vcp": False, "state": "NONE"}
        div = detect_rsi_divergence(candles, rsi_s, lookback_bars=min(45, len(candles) - 1), max_age_bars=8) if len(candles) >= 28 else {"signal": "NONE"}
        sw = detect_liquidity_sweep(candles, lookback=15) if len(candles) >= 19 else {"signal": "NONE"}
        c_pats = detect_candlestick_patterns(candles)

        return {
            "date": series[idx]["trade_date"],
            "close": round(c.close, 2),
            "range_pct": round(rng_pct, 2),
            "close_pos_pct": round(close_pos, 0),
            "vol_ratio": round(vol_ratio, 2),
            "deliv_per": round(deliv_per, 1),
            "deliv_vs_avg": round(deliv_per - avg_deliv, 1),
            "rsi_14": round(rsi_v, 1),
            "above_ema20": above_ema20,
            "ema20_dist_pct": round(ema20_dist, 2),
            "dist_20d_high_pct": round(dist_20d_high, 2),
            "is_nr7": bool(vcp["is_nr7"]),
            "is_vcp": bool(vcp["is_vcp"]),
            "has_bull_div": div["signal"] == "BULLISH",
            "has_bull_sweep": sw["signal"] == "BULLISH",
            "candle_patterns": c_pats,
        }

    def find_big_movers(
        self,
        min_move_pct: float = 10.0,
        lookback_days: int = 10,
        min_turnover_cr: float = 2.0,
        search: str = "",
        limit: int = 80,
    ) -> Dict[str, Any]:
        """Find all recent NSE stocks that surged >= min_move_pct% and dissect their pre-move DNA."""
        loaded = self._load_bhav_series(min_turnover_cr=min_turnover_cr)
        dates = loaded["dates"]
        if not dates:
            return {"needs_sync": True, "movers": [], "blueprint": {}}

        target_dates = set(dates[: max(1, lookback_days)])
        by_sym = loaded["by_sym"]
        company_map = loaded["company_map"]
        search_q = search.strip().upper()
        movers: List[Dict[str, Any]] = []

        for sym, series in by_sym.items():
            if len(series) < 20:
                continue
            meta = company_map.get(sym) or {"company": sym, "industry": "NSE Equity"}
            if search_q and search_q not in sym and search_q not in meta["company"].upper():
                continue

            for idx in range(15, len(series)):
                row = series[idx]
                if row["trade_date"] not in target_dates:
                    continue
                turnover_cr = float(row["turnover_lacs"]) / 100.0
                if turnover_cr < min_turnover_cr:
                    continue
                prev_c = float(row["prev_close"]) or float(series[idx - 1]["close"])
                close = float(row["close"])
                if prev_c <= 0:
                    continue
                move_pct = (close - prev_c) / prev_c * 100.0
                if move_pct < min_move_pct:
                    continue

                # Extract pre-breakout DNA from T-1 (day right before the surge!)
                pre_dna = self._extract_pre_dna(series, idx - 1)
                t0_dna = self._extract_pre_dna(series, idx)

                # Plain-English story of what happened BEFORE the surge
                story_bits: List[str] = []
                if pre_dna["is_nr7"] or pre_dna["is_vcp"] or pre_dna["range_pct"] <= 2.8:
                    story_bits.append(f"tight coil ({pre_dna['range_pct']}% bar{' · NR7' if pre_dna['is_nr7'] else ''})")
                if pre_dna["deliv_per"] >= 50:
                    story_bits.append(f"high {pre_dna['deliv_per']}% delivery before move")
                if pre_dna["candle_patterns"]:
                    story_bits.append(f"{'/'.join(pre_dna['candle_patterns'][:2])} candle")
                if pre_dna["has_bull_div"]:
                    story_bits.append("RSI Bullish Divergence")
                if pre_dna["has_bull_sweep"]:
                    story_bits.append("Liquidity Sweep")
                if pre_dna["above_ema20"]:
                    story_bits.append("held above EMA20")
                if not story_bits:
                    story_bits.append(f"RSI {pre_dna['rsi_14']}, {pre_dna['dist_20d_high_pct']}% off 20D high")

                movers.append({
                    "symbol": sym,
                    "company": meta["company"],
                    "sector": meta["industry"] or "Equity",
                    "move_date": row["trade_date"],
                    "move_pct": round(move_pct, 2),
                    "close": round(close, 2),
                    "turnover_cr": round(turnover_cr, 2),
                    "t0_vol_burst": t0_dna["vol_ratio"],
                    "t0_deliv_per": t0_dna["deliv_per"],
                    "t0_candles": t0_dna["candle_patterns"],
                    "pre_dna": pre_dna,
                    "story": f"Before +{move_pct:.1f}% surge: " + ", ".join(story_bits) + f" → exploded on {t0_dna['vol_ratio']}× vol.",
                })

        movers.sort(key=lambda x: (x["move_date"], x["move_pct"]), reverse=True)

        # Aggregate "10%+ Mover Blueprint" across top movers
        bp_src = movers[:40]
        blueprint = {}
        if bp_src:
            n = len(bp_src)
            pat_counts: Dict[str, int] = {}
            for m in bp_src:
                for pt in m["pre_dna"]["candle_patterns"]:
                    pat_counts[pt] = pat_counts.get(pt, 0) + 1
            top_pats = sorted(pat_counts.items(), key=lambda x: x[1], reverse=True)[:4]
            blueprint = {
                "sample_count": n,
                "avg_pre_rsi": round(sum(m["pre_dna"]["rsi_14"] for m in bp_src) / n, 1),
                "avg_pre_deliv": round(sum(m["pre_dna"]["deliv_per"] for m in bp_src) / n, 1),
                "avg_pre_range_pct": round(sum(m["pre_dna"]["range_pct"] for m in bp_src) / n, 2),
                "pct_above_ema20": round(sum(1 for m in bp_src if m["pre_dna"]["above_ema20"]) / n * 100.0, 0),
                "pct_tight_or_nr7": round(sum(1 for m in bp_src if m["pre_dna"]["is_nr7"] or m["pre_dna"]["is_vcp"] or m["pre_dna"]["range_pct"] <= 3.0) / n * 100.0, 0),
                "top_pre_candles": [{"pattern": k, "count": v} for k, v in top_pats],
            }

        return {
            "needs_sync": False,
            "latest_date": dates[0],
            "lookback_days": lookback_days,
            "min_move_pct": min_move_pct,
            "count": len(movers),
            "blueprint": blueprint,
            "movers": movers[:limit],
        }

    def find_similar_setups(
        self,
        reference_symbol: Optional[str] = None,
        reference_date: Optional[str] = None,
        min_move_pct: float = 10.0,
        min_turnover_cr: float = 5.0,
        min_price: float = 50.0,
        candle_filter: str = "ALL",
        strictness: str = "strict",  # strict | balanced | wide
        universe: str = "ALL_NSE",
        exclude_etfs: bool = True,
        min_similarity: Optional[int] = None,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Scan NSE stocks for look-alike setups with Strict A+ narrowing."""
        loaded = self._load_bhav_series(min_turnover_cr=min_turnover_cr)
        dates = loaded["dates"]
        if not dates:
            return {"needs_sync": True, "matches": []}

        latest_d = dates[0]
        by_sym = loaded["by_sym"]
        company_map = loaded["company_map"]

        st_mode = strictness.lower()
        if st_mode == "strict":
            eff_min_sim = min_similarity if min_similarity is not None else 78
            eff_limit = limit if limit is not None else 15
            eff_min_to = max(min_turnover_cr, 5.0)
            eff_max_to = 600.0
            eff_min_px = max(min_price, 50.0)
            eff_max_px = 5000.0
        elif st_mode == "balanced":
            eff_min_sim = min_similarity if min_similarity is not None else 70
            eff_limit = limit if limit is not None else 30
            eff_min_to = max(min_turnover_cr, 3.0)
            eff_max_to = 0.0
            eff_min_px = max(min_price, 25.0)
            eff_max_px = 0.0
        else:
            eff_min_sim = min_similarity if min_similarity is not None else 55
            eff_limit = limit if limit is not None else 60
            eff_min_to = min_turnover_cr
            eff_max_to = 0.0
            eff_min_px = min_price
            eff_max_px = 0.0

        allowed_syms: Optional[set[str]] = None
        u_code = universe.upper()
        if u_code != "ALL_NSE":
            with self._conn() as conn:
                allowed_syms = {
                    r["symbol"]
                    for r in conn.execute("SELECT symbol FROM nse_constituents WHERE index_code = ?", (u_code,)).fetchall()
                }

        # Build target profile
        ref_profile: Dict[str, Any]
        ref_label = f"10%+ Mover Blueprint"
        if reference_symbol and reference_symbol.strip().upper() in by_sym:
            rsym = reference_symbol.strip().upper()
            rseries = by_sym[rsym]
            target_idx = len(rseries) - 1
            if reference_date:
                for i, r in enumerate(rseries):
                    if r["trade_date"] == reference_date and i >= 15:
                        target_idx = i - 1  # Pre-breakout day before move_date!
                        break
            elif target_idx >= 16:
                # Find their biggest surge day in last 15 bars
                best_i = max(range(max(15, len(rseries) - 15), len(rseries)), key=lambda i: (rseries[i]["close"] - rseries[i]["prev_close"]) / max(rseries[i]["prev_close"], 1e-6))
                target_idx = max(14, best_i - 1)
            ref_profile = self._extract_pre_dna(rseries, target_idx)
            ref_label = f"{rsym} (pre-move {ref_profile['date']})"
        else:
            movers_res = self.find_big_movers(min_move_pct=min_move_pct, lookback_days=12, min_turnover_cr=min_turnover_cr, limit=40)
            bp = movers_res.get("blueprint") or {}
            ref_profile = {
                "rsi_14": bp.get("avg_pre_rsi", 55.0),
                "deliv_per": bp.get("avg_pre_deliv", 52.0),
                "range_pct": bp.get("avg_pre_range_pct", 2.8),
                "above_ema20": bp.get("pct_above_ema20", 60) >= 50,
                "is_nr7": True,
                "is_vcp": True,
                "candle_patterns": [x["pattern"] for x in bp.get("top_pre_candles", [])[:2]],
            }

        matches: List[Dict[str, Any]] = []
        cf = candle_filter.strip()

        for sym, series in by_sym.items():
            if allowed_syms is not None and sym not in allowed_syms:
                continue
            if len(series) < 20 or series[-1]["trade_date"] != latest_d:
                continue
            last = series[-1]
            if last["is_circuit"]:
                continue
            meta = company_map.get(sym) or {"company": sym, "industry": "NSE Equity"}
            if exclude_etfs and is_etf_instrument(sym, meta["company"]):
                continue
            turnover_cr = float(last["turnover_lacs"]) / 100.0
            close = float(last["close"])
            if turnover_cr < eff_min_to or (eff_max_to > 0 and turnover_cr > eff_max_to):
                continue
            if close < eff_min_px or (eff_max_px > 0 and close > eff_max_px):
                continue

            dna = self._extract_pre_dna(series, len(series) - 1)
            if cf != "ALL" and cf not in dna["candle_patterns"]:
                continue

            # Skip stocks that ALREADY exploded +7.5% today (we want BEFORE the move!)
            prev_c = float(last["prev_close"]) or close
            chg_today = ((close - prev_c) / prev_c * 100.0) if prev_c > 0 else 0.0
            if chg_today >= 7.5:
                continue

            # Strict A+ structural gates (cuts 1,200+ stocks down to 5–15 high-conviction names)
            is_tight = dna["is_nr7"] or dna["is_vcp"] or dna["range_pct"] <= 3.5 or ("Inside Bar" in dna["candle_patterns"])
            if st_mode == "strict":
                if not is_tight:
                    continue
                if dna["deliv_per"] < 48.0 or dna["deliv_vs_avg"] < 2.0:
                    continue
                if not dna["above_ema20"] or dna["dist_20d_high_pct"] < -6.5:
                    continue
            elif st_mode == "balanced":
                if dna["deliv_per"] < 42.0:
                    continue

            # Compute similarity score (0–100)
            sim = 35.0
            traits: List[str] = []

            # 1. Tightness / Coiling
            if dna["is_nr7"] or dna["is_vcp"]:
                sim += 16
                traits.append("NR7/VCP Coil")
            elif dna["range_pct"] <= ref_profile["range_pct"] * 1.25:
                sim += 10
                traits.append(f"Tight {dna['range_pct']}% bar")

            # 2. Delivery % match
            if dna["deliv_per"] >= max(45.0, ref_profile["deliv_per"] - 6.0):
                sim += 14
                traits.append(f"Deliv {dna['deliv_per']}%")
                if dna["deliv_vs_avg"] >= 4.0:
                    sim += 5
                    traits.append(f"+{dna['deliv_vs_avg']}% Deliv↑")

            # 3. RSI Zone similarity
            rsi_diff = abs(dna["rsi_14"] - ref_profile["rsi_14"])
            if rsi_diff <= 8.0:
                sim += 12
                traits.append(f"RSI {dna['rsi_14']}")
            elif rsi_diff <= 14.0:
                sim += 6

            # 4. EMA20 & Near-High Structure
            if dna["above_ema20"] == ref_profile["above_ema20"]:
                sim += 8
                if dna["above_ema20"]:
                    traits.append("Above EMA20")
            if -6.0 <= dna["dist_20d_high_pct"] <= 0.0:
                sim += 8
                traits.append(f"{dna['dist_20d_high_pct']}% off 20D High")

            # 5. Candlestick & Non-lagging match
            shared_pats = set(dna["candle_patterns"]) & set(ref_profile.get("candle_patterns", []))
            if shared_pats:
                sim += 10
                traits.append(f"Candle: {', '.join(shared_pats)}")
            elif dna["candle_patterns"]:
                sim += 4
                traits.append(dna["candle_patterns"][0])

            if dna["has_bull_div"]:
                sim += 8
                traits.append("RSI Bull Div")
            if dna["has_bull_sweep"]:
                sim += 7
                traits.append("Liquidity Sweep")

            sim_pct = max(0, min(99, int(round(sim))))
            if sim_pct < eff_min_sim:
                continue

            # Compute ATR Stop-Loss & Target
            candles_obj = [
                Candle(x["trade_date"], float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"]), float(x["volume"]))
                for x in series[-25:]
            ]
            atr_s = atr([c.high for c in candles_obj], [c.low for c in candles_obj], [c.close for c in candles_obj], 14)
            atr_v = atr_s[-1] or (close * 0.02)
            sl_d = max(close * 0.01, min(close * 0.08, atr_v * 1.6))
            sl_px = round(close - sl_d, 2)
            tgt_px = round(close + sl_d * 2.5, 2)

            matches.append({
                "symbol": sym,
                "company": meta["company"],
                "sector": meta["industry"] or "Equity",
                "close": round(close, 2),
                "change_pct": round(chg_today, 2),
                "turnover_cr": round(turnover_cr, 2),
                "similarity_pct": sim_pct,
                "traits": traits[:5],
                "candle_patterns": dna["candle_patterns"],
                "deliv_per": dna["deliv_per"],
                "rsi_14": dna["rsi_14"],
                "range_pct": dna["range_pct"],
                "vol_ratio": dna["vol_ratio"],
                "stop_loss": sl_px,
                "target": tgt_px,
                "trade_date": latest_d,
            })

        matches.sort(key=lambda x: (x["similarity_pct"], x["deliv_per"]), reverse=True)
        return {
            "needs_sync": False,
            "strictness": st_mode,
            "universe": u_code,
            "reference": ref_label,
            "reference_profile": ref_profile,
            "latest_date": latest_d,
            "matched_count": len(matches),
            "matches": matches[:eff_limit],
        }
