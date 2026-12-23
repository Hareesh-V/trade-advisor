"""Non-Lagging / Leading Price-Action & Market Structure Detectors.

Pure-Python, zero external dependencies. Works directly on OHLCV candles from
Groww API, Yahoo Finance, or demo data.

Detectors:
  1. RSI Bullish & Bearish Divergence (regular, swing-pivot based)
  2. CPR (Central Pivot Range) + Previous Day High/Low (PDH / PDL)
  3. VCP (Volatility Contraction Pattern) & NR7 (Narrowest Range of 7 bars)
  4. Liquidity Sweep / Stop-Hunt Reversal (wick sweep + close back inside)
  5. Fair Value Gap (FVG) 3-candle imbalance zones & retest detection
  6. Relative Strength (RS) vs Nifty 50 benchmark
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.models import Candle


# ── 1. RSI Divergence (Regular Bullish & Bearish) ────────────────────────────

def _find_pivots(
    values: Sequence[Optional[float]], left: int = 3, right: int = 2, mode: str = "low"
) -> List[int]:
    """Return indices of confirmed local swing lows or highs."""
    n = len(values)
    pivots: List[int] = []
    for i in range(left, n - right):
        v = values[i]
        if v is None:
            continue
        ok = True
        for j in range(i - left, i + right + 1):
            if j == i:
                continue
            vj = values[j]
            if vj is None:
                ok = False
                break
            if mode == "low" and v > vj:
                ok = False
                break
            if mode == "high" and v < vj:
                ok = False
                break
        if ok:
            pivots.append(i)
    return pivots


def detect_rsi_divergence(
    candles: Sequence[Candle],
    rsi_series: Sequence[Optional[float]],
    lookback_bars: int = 55,
    max_age_bars: int = 12,
    idx: Optional[int] = None,
) -> Dict[str, Any]:
    """Detect latest confirmed regular RSI Bullish or Bearish Divergence.

    Regular Bullish: Price makes Lower Low (LL), RSI makes Higher Low (HL).
    Regular Bearish: Price makes Higher High (HH), RSI makes Lower High (LH).
    """
    end = len(candles) - 1 if idx is None else min(idx, len(candles) - 1)
    start = max(14, end - lookback_bars)
    sub_lows = [candles[i].low for i in range(start, end + 1)]
    sub_highs = [candles[i].high for i in range(start, end + 1)]
    sub_rsi = [rsi_series[i] for i in range(start, end + 1)]

    low_pivs = _find_pivots(sub_lows, left=3, right=2, mode="low")
    high_pivs = _find_pivots(sub_highs, left=3, right=2, mode="high")

    bull: Optional[Dict[str, Any]] = None
    if len(low_pivs) >= 2:
        p2 = low_pivs[-1]
        for p1 in reversed(low_pivs[:-1]):
            if p2 - p1 < 5 or p2 - p1 > 40:
                continue
            r1, r2 = sub_rsi[p1], sub_rsi[p2]
            if r1 is None or r2 is None:
                continue
            # Regular Bullish: Price LL, RSI HL, first RSI reasonably weak
            # Clean-swing check: NO candle strictly between p1 and p2 may violate below min(p1, p2) * 0.999
            if sub_lows[p2] < sub_lows[p1] * 0.999 and r2 > r1 + 2.0 and r1 <= 48:
                between_low = min(sub_lows[p1 + 1 : p2]) if p2 > p1 + 1 else sub_lows[p2]
                if between_low < sub_lows[p2] * 0.998:
                    continue
                age = (len(sub_lows) - 1) - p2
                if age <= max_age_bars:
                    bull = {
                        "type": "BULLISH",
                        "idx1": start + p1,
                        "idx2": start + p2,
                        "p1": round(sub_lows[p1], 2),
                        "p2": round(sub_lows[p2], 2),
                        "r1": round(r1, 1),
                        "r2": round(r2, 1),
                        "age": age,
                    }
                    break

    bear: Optional[Dict[str, Any]] = None
    if len(high_pivs) >= 2:
        p2 = high_pivs[-1]
        for p1 in reversed(high_pivs[:-1]):
            if p2 - p1 < 5 or p2 - p1 > 40:
                continue
            r1, r2 = sub_rsi[p1], sub_rsi[p2]
            if r1 is None or r2 is None:
                continue
            # Regular Bearish: Price HH, RSI LH, first RSI elevated
            # Clean-swing check: NO candle strictly between p1 and p2 may break above p2
            if sub_highs[p2] > sub_highs[p1] * 1.001 and r2 < r1 - 2.0 and r1 >= 52:
                between_high = max(sub_highs[p1 + 1 : p2]) if p2 > p1 + 1 else sub_highs[p2]
                if between_high > sub_highs[p2] * 1.002:
                    continue
                age = (len(sub_highs) - 1) - p2
                if age <= max_age_bars:
                    bear = {
                        "type": "BEARISH",
                        "idx1": start + p1,
                        "idx2": start + p2,
                        "p1": round(sub_highs[p1], 2),
                        "p2": round(sub_highs[p2], 2),
                        "r1": round(r1, 1),
                        "r2": round(r2, 1),
                        "age": age,
                    }
                    break

    # Return whichever valid divergence is freshest
    active: Optional[Dict[str, Any]] = None
    if bull and bear:
        active = bull if bull["age"] <= bear["age"] else bear
    else:
        active = bull or bear

    return {
        "signal": active["type"] if active else "NONE",
        "active": active,
        "bullish": bull,
        "bearish": bear,
    }


# ── 2. CPR (Central Pivot Range) + PDH / PDL ─────────────────────────────────

def compute_cpr_and_pdhl(candles: Sequence[Candle], idx: Optional[int] = None) -> Dict[str, Any]:
    """Compute Central Pivot Range (TC, P, BC) and PDH/PDL from the prior session."""
    end = len(candles) - 1 if idx is None else min(idx, len(candles) - 1)
    if end < 2:
        c = candles[end] if candles else Candle("", 0, 0, 0, 0, 0)
        return {
            "p": c.close, "tc": c.close, "bc": c.close, "width_pct": 0.0, "is_narrow": False,
            "pdh": c.high, "pdl": c.low, "pdc": c.close, "position": "INSIDE", "pdhl_status": "INSIDE",
        }

    cur_day = candles[end].timestamp[:10]
    prev_bars = [c for c in candles[:end] if c.timestamp[:10] < cur_day]
    if prev_bars:
        target_day = prev_bars[-1].timestamp[:10]
        session = [c for c in prev_bars if c.timestamp[:10] == target_day]
        pdh = max(c.high for c in session)
        pdl = min(c.low for c in session)
        pdc = session[-1].close
    else:
        prev = candles[end - 1]
        pdh, pdl, pdc = prev.high, prev.low, prev.close

    p = (pdh + pdl + pdc) / 3.0
    bc = (pdh + pdl) / 2.0
    tc = (p - bc) + p
    top = max(tc, bc)
    bot = min(tc, bc)
    width_pct = ((top - bot) / p * 100.0) if p > 0 else 0.0
    is_narrow = width_pct <= 0.50

    cur = candles[end]
    if cur.close > top:
        position = "ABOVE_TC"
    elif cur.close < bot:
        position = "BELOW_BC"
    else:
        position = "INSIDE"

    if cur.close > pdh:
        pdhl_status = "ABOVE_PDH"
    elif cur.close < pdl:
        pdhl_status = "BELOW_PDL"
    elif cur.low < pdl and cur.close > pdl:
        pdhl_status = "SWEPT_PDL"
    elif cur.high > pdh and cur.close < pdh:
        pdhl_status = "SWEPT_PDH"
    else:
        pdhl_status = "INSIDE"

    return {
        "p": round(p, 2),
        "tc": round(top, 2),
        "bc": round(bot, 2),
        "width_pct": round(width_pct, 3),
        "is_narrow": is_narrow,
        "pdh": round(pdh, 2),
        "pdl": round(pdl, 2),
        "pdc": round(pdc, 2),
        "position": position,
        "pdhl_status": pdhl_status,
    }


# ── 3. VCP (Volatility Contraction Pattern) & NR7 ────────────────────────────

def detect_vcp_nr7(candles: Sequence[Candle], idx: Optional[int] = None) -> Dict[str, Any]:
    """Detect NR7 (narrowest range in 7 bars) & VCP tightening contraction."""
    end = len(candles) - 1 if idx is None else min(idx, len(candles) - 1)
    if end < 25:
        return {"is_nr7": False, "is_vcp": False, "state": "NONE", "breakout_dir": "NONE", "range_high": 0.0, "range_low": 0.0, "vol_contraction": False}

    ranges = [candles[i].high - candles[i].low for i in range(end - 24, end + 1)]
    last_7 = ranges[-7:]
    cur_rng = ranges[-1]
    prev_rng = ranges[-2]
    is_nr7 = cur_rng <= min(last_7) * 1.0001
    prev_was_nr7 = prev_rng <= min(ranges[-8:-1]) * 1.0001

    # Compare 3 rolling volatility bands (older -> middle -> recent)
    avg1 = sum(ranges[-24:-16]) / 8.0
    avg2 = sum(ranges[-16:-8]) / 8.0
    avg3 = sum(ranges[-8:-1]) / 7.0
    is_vcp = (avg2 < avg1 * 0.92 and avg3 < avg2 * 0.95) or (avg3 < avg1 * 0.72)

    vols = [candles[i].volume for i in range(end - 20, end + 1)]
    avg_vol_old = sum(vols[:13]) / 13.0
    avg_vol_rec = sum(vols[13:-1]) / max(1, len(vols[13:-1]))
    vol_contraction = avg_vol_rec < avg_vol_old * 0.90

    box_bars = candles[end - 6 : end]
    box_high = max(c.high for c in box_bars)
    box_low = min(c.low for c in box_bars)
    cur = candles[end]
    avg_vol = sum(vols[:-1]) / max(1, len(vols) - 1)
    vol_thrust = cur.volume >= avg_vol * 1.25

    breakout_dir = "NONE"
    if (is_vcp or prev_was_nr7) and cur.close > box_high and vol_thrust:
        breakout_dir = "UP"
    elif (is_vcp or prev_was_nr7) and cur.close < box_low and vol_thrust:
        breakout_dir = "DOWN"

    if breakout_dir == "UP":
        state = "BREAKOUT_UP"
    elif breakout_dir == "DOWN":
        state = "BREAKOUT_DOWN"
    elif is_vcp and is_nr7:
        state = "VCP_NR7_READY"
    elif is_vcp:
        state = "VCP_TIGHT"
    elif is_nr7:
        state = "NR7"
    else:
        state = "NONE"

    return {
        "is_nr7": is_nr7,
        "is_vcp": is_vcp,
        "vol_contraction": vol_contraction,
        "state": state,
        "breakout_dir": breakout_dir,
        "range_high": round(box_high, 2),
        "range_low": round(box_low, 2),
    }


# ── 4. Liquidity Sweep / Stop-Hunt Reversal ──────────────────────────────────

def detect_liquidity_sweep(candles: Sequence[Candle], idx: Optional[int] = None, lookback: int = 18) -> Dict[str, Any]:
    """Detect wick sweep beyond recent swing high/low followed by close back inside."""
    end = len(candles) - 1 if idx is None else min(idx, len(candles) - 1)
    if end < lookback + 3:
        return {"signal": "NONE", "swept_level": None, "age": 99}

    # Check latest bar and up to 2 prior bars
    for age in range(3):
        ci = end - age
        if ci < lookback:
            break
        cur = candles[ci]
        prior = candles[ci - lookback : ci]
        swing_low = min(c.low for c in prior)
        swing_high = max(c.high for c in prior)
        body = abs(cur.close - cur.open)
        lower_wick = min(cur.open, cur.close) - cur.low
        upper_wick = cur.high - max(cur.open, cur.close)

        # Bullish sweep: wick below swing_low, closes back above it with meaningful lower wick
        if cur.low < swing_low * 0.999 and cur.close > swing_low and lower_wick >= max(body * 0.5, cur.close * 0.001):
            return {"signal": "BULLISH", "swept_level": round(swing_low, 2), "age": age}

        # Bearish sweep: wick above swing_high, closes back below it with meaningful upper wick
        if cur.high > swing_high * 1.001 and cur.close < swing_high and upper_wick >= max(body * 0.5, cur.close * 0.001):
            return {"signal": "BEARISH", "swept_level": round(swing_high, 2), "age": age}

    return {"signal": "NONE", "swept_level": None, "age": 99}


# ── 5. Fair Value Gaps (FVG) & Retest ────────────────────────────────────────

def detect_fvgs(
    candles: Sequence[Candle], max_zones: int = 6, idx: Optional[int] = None, lookback: int = 60
) -> Dict[str, Any]:
    """Identify recent unfilled 3-candle Fair Value Gaps (FVGs) and active retests."""
    end = len(candles) - 1 if idx is None else min(idx, len(candles) - 1)
    start = max(2, end - lookback)
    zones: List[Dict[str, Any]] = []

    for i in range(start, end):
        c1, c2, c3 = candles[i - 2], candles[i - 1], candles[i]
        mid_price = c2.close if c2.close > 0 else 1.0
        min_gap = mid_price * 0.002  # Ignore microscopic noise gaps (< 0.2%)

        # Bullish FVG: c1.high < c3.low
        if c3.low > c1.high + min_gap:
            bottom, top = c1.high, c3.low
            # Check if completely mitigated after formation
            filled = any(candles[k].low < bottom for k in range(i + 1, end))
            if not filled:
                zones.append({
                    "type": "BULLISH",
                    "start_idx": i - 1,
                    "top": round(top, 2),
                    "bottom": round(bottom, 2),
                    "time": c2.timestamp,
                })
        # Bearish FVG: c1.low > c3.high
        elif c1.low > c3.high + min_gap:
            top, bottom = c1.low, c3.high
            filled = any(candles[k].high > top for k in range(i + 1, end))
            if not filled:
                zones.append({
                    "type": "BEARISH",
                    "start_idx": i - 1,
                    "top": round(top, 2),
                    "bottom": round(bottom, 2),
                    "time": c2.timestamp,
                })

    zones = zones[-max_zones:]
    cur = candles[end]
    retest = "NONE"
    retest_zone: Optional[Dict[str, Any]] = None
    for z in reversed(zones):
        if z["type"] == "BULLISH" and cur.low <= z["top"] and cur.close >= z["bottom"] and cur.close >= cur.open:
            retest = "BULLISH_RETEST"
            retest_zone = z
            break
        if z["type"] == "BEARISH" and cur.high >= z["bottom"] and cur.close <= z["top"] and cur.close <= cur.open:
            retest = "BEARISH_RETEST"
            retest_zone = z
            break

    return {
        "zones": zones,
        "retest": retest,
        "retest_zone": retest_zone,
    }


# ── 6. Relative Strength vs Benchmark (Nifty 50) ─────────────────────────────

def compute_relative_strength(
    stock_candles: Sequence[Candle], benchmark_candles: Optional[Sequence[Candle]], lookback_short: int = 20, lookback_long: int = 50
) -> Dict[str, Any]:
    """Compare stock return vs Nifty 50 benchmark return over 20 & 50 bars."""
    if not benchmark_candles or len(stock_candles) < lookback_short + 1 or len(benchmark_candles) < lookback_short + 1:
        return {"available": False, "rs_20": 0.0, "rs_50": 0.0, "status": "UNAVAILABLE"}

    def _ret(seq: Sequence[Candle], lb: int) -> float:
        if len(seq) <= lb:
            return 0.0
        old = seq[-lb - 1].close
        return ((seq[-1].close - old) / old * 100.0) if old > 0 else 0.0

    s20 = _ret(stock_candles, lookback_short)
    b20 = _ret(benchmark_candles, lookback_short)
    rs20 = round(s20 - b20, 2)

    s50 = _ret(stock_candles, min(lookback_long, len(stock_candles) - 1))
    b50 = _ret(benchmark_candles, min(lookback_long, len(benchmark_candles) - 1))
    rs50 = round(s50 - b50, 2)

    if rs20 >= 2.0 and rs50 >= 0:
        status = "LEADER"
    elif rs20 <= -2.0 and rs50 <= 0:
        status = "LAGGARD"
    else:
        status = "INLINE"

    return {
        "available": True,
        "stock_ret_20": round(s20, 2),
        "bench_ret_20": round(b20, 2),
        "rs_20": rs20,
        "rs_50": rs50,
        "status": status,
    }


def compute_price_action_bundle(
    candles: Sequence[Candle],
    rsi_series: Sequence[Optional[float]],
    benchmark_candles: Optional[Sequence[Candle]] = None,
) -> Dict[str, Any]:
    """Compute all 6 non-lagging detectors in one clean dictionary."""
    return {
        "rsi_divergence": detect_rsi_divergence(candles, rsi_series),
        "cpr": compute_cpr_and_pdhl(candles),
        "vcp_nr7": detect_vcp_nr7(candles),
        "liquidity_sweep": detect_liquidity_sweep(candles),
        "fvg": detect_fvgs(candles),
        "relative_strength": compute_relative_strength(candles, benchmark_candles),
    }
