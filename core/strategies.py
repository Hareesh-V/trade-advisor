"""Intraday & Swing Trading Strategies + Stop-Loss / Target Calculators.

8 curated strategies:
  Intraday:
    1. vwap_rsi_reversion      - VWAP + RSI Mean Reversion / Pullback
    2. orb_breakout            - Opening Range Breakout + Volume Spike
    3. ema_vwap_momentum       - EMA 9/20 Crossover + VWAP + ADX
    4. supertrend_adx_intraday - Supertrend Flip + ADX Confirmation
  Swing:
    5. ema_swing_pullback      - Trend Pullback to EMA20/50 + RSI Bounce
    6. bb_squeeze_breakout     - Bollinger Band Squeeze Breakout + MACD
    7. macd_volume_swing       - MACD Crossover + OBV + EMA200 Filter
    8. supertrend_swing        - Supertrend + ADX + Stochastic Confirmation
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from core.models import Candle
from core.price_action import (
    compute_cpr_and_pdhl,
    detect_fvgs,
    detect_liquidity_sweep,
    detect_rsi_divergence,
    detect_vcp_nr7,
)


@dataclass
class StrategyMeta:
    id: str
    name: str
    mode: str  # "intraday" | "swing"
    default_timeframe: str
    description: str
    default_sl_strategy: str
    default_rr: float
    indicators_used: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "mode": self.mode,
            "default_timeframe": self.default_timeframe,
            "description": self.description,
            "default_sl_strategy": self.default_sl_strategy,
            "default_rr": self.default_rr,
            "indicators_used": self.indicators_used,
        }


STRATEGIES: Dict[str, StrategyMeta] = {
    "vwap_rsi_reversion": StrategyMeta(
        id="vwap_rsi_reversion",
        name="VWAP + RSI Reversion",
        mode="intraday",
        default_timeframe="5m",
        description="Fades overextended RSI dips/spikes back toward session VWAP with volume confirmation.",
        default_sl_strategy="atr",
        default_rr=2.0,
        indicators_used=["VWAP", "RSI(14)", "ATR(14)", "Volume Ratio"],
    ),
    "orb_breakout": StrategyMeta(
        id="orb_breakout",
        name="Opening Range Breakout",
        mode="intraday",
        default_timeframe="15m",
        description="Trades breakouts above/below the first 3 intraday bars with VWAP alignment and volume surge.",
        default_sl_strategy="swing_hl",
        default_rr=2.0,
        indicators_used=["Opening Range", "VWAP", "Volume Ratio", "ATR(14)"],
    ),
    "ema_vwap_momentum": StrategyMeta(
        id="ema_vwap_momentum",
        name="EMA 9/20 + VWAP Momentum",
        mode="intraday",
        default_timeframe="5m",
        description="Captures intraday momentum when EMA9 crosses EMA20 in the direction of VWAP and rising ADX.",
        default_sl_strategy="trailing_atr",
        default_rr=2.2,
        indicators_used=["EMA(9)", "EMA(20)", "VWAP", "ADX(14)"],
    ),
    "supertrend_adx_intraday": StrategyMeta(
        id="supertrend_adx_intraday",
        name="Supertrend + ADX Intraday",
        mode="intraday",
        default_timeframe="15m",
        description="Follows Supertrend(10,3) direction flips filtered by ADX trend strength > 18.",
        default_sl_strategy="supertrend",
        default_rr=2.0,
        indicators_used=["Supertrend(10,3)", "ADX(14)", "+DI/-DI", "ATR(14)"],
    ),
    "ema_swing_pullback": StrategyMeta(
        id="ema_swing_pullback",
        name="EMA 20/50 Swing Pullback",
        mode="swing",
        default_timeframe="1d",
        description="Buys pullbacks to EMA20/EMA50 inside an established EMA50 > EMA200 uptrend (and reverse for shorts).",
        default_sl_strategy="swing_hl",
        default_rr=2.5,
        indicators_used=["EMA(20)", "EMA(50)", "EMA(200)", "RSI(14)"],
    ),
    "bb_squeeze_breakout": StrategyMeta(
        id="bb_squeeze_breakout",
        name="Bollinger Squeeze Breakout",
        mode="swing",
        default_timeframe="1d",
        description="Detects low-volatility Bollinger Band contraction followed by breakout with MACD & volume thrust.",
        default_sl_strategy="trailing_atr",
        default_rr=2.8,
        indicators_used=["Bollinger Bands", "MACD", "Volume Ratio", "ATR(14)"],
    ),
    "macd_volume_swing": StrategyMeta(
        id="macd_volume_swing",
        name="MACD + OBV Trend Swing",
        mode="swing",
        default_timeframe="1d",
        description="Trades MACD signal-line crossovers confirmed by OBV trend and EMA50 alignment.",
        default_sl_strategy="atr",
        default_rr=2.5,
        indicators_used=["MACD(12,26,9)", "OBV", "EMA(50)", "ADX(14)"],
    ),
    "supertrend_swing": StrategyMeta(
        id="supertrend_swing",
        name="Supertrend + Stochastic Swing",
        mode="swing",
        default_timeframe="1d",
        description="Combines Supertrend trend regime with Stochastic %K/%D momentum turns and ADX filter.",
        default_sl_strategy="supertrend",
        default_rr=2.5,
        indicators_used=["Supertrend(10,3)", "Stochastic(14,3,3)", "ADX(14)"],
    ),
    # ── Non-Lagging / Leading Price-Action Strategies ────────────────────────
    "rsi_divergence": StrategyMeta(
        id="rsi_divergence",
        name="RSI Divergence Reversal",
        mode="swing",
        default_timeframe="1d",
        description="Leading momentum reversal: Price Lower Low + RSI Higher Low (Bullish) or HH vs LH (Bearish).",
        default_sl_strategy="swing_hl",
        default_rr=2.5,
        indicators_used=["RSI Divergence", "Swing Pivots", "Confirmation Candle"],
    ),
    "cpr_breakout": StrategyMeta(
        id="cpr_breakout",
        name="Narrow CPR + PDH/PDL Breakout",
        mode="intraday",
        default_timeframe="15m",
        description="Uses prior-day Central Pivot Range (TC/P/BC) & PDH/PDL levels known before market open.",
        default_sl_strategy="swing_hl",
        default_rr=2.0,
        indicators_used=["CPR (TC/P/BC)", "PDH / PDL", "Volume Ratio"],
    ),
    "vcp_nr7_breakout": StrategyMeta(
        id="vcp_nr7_breakout",
        name="VCP / NR7 Squeeze Breakout",
        mode="swing",
        default_timeframe="1d",
        description="Spots shrinking price range & drying supply (VCP/NR7) before a high-volume breakout.",
        default_sl_strategy="swing_hl",
        default_rr=2.8,
        indicators_used=["VCP", "NR7", "Volume Contraction/Thrust"],
    ),
    "liquidity_sweep_mss": StrategyMeta(
        id="liquidity_sweep_mss",
        name="Liquidity Sweep (Stop-Hunt)",
        mode="intraday",
        default_timeframe="15m",
        description="Catches fake breakdowns/breakouts where wicks sweep stops then close sharply back inside.",
        default_sl_strategy="swing_hl",
        default_rr=2.2,
        indicators_used=["Swing High/Low Sweep", "Wick Rejection", "Price Action"],
    ),
    "fvg_retest": StrategyMeta(
        id="fvg_retest",
        name="Fair Value Gap (FVG) Retest",
        mode="intraday",
        default_timeframe="15m",
        description="Maps unfilled 3-candle institutional imbalances and trades confirmed retest rejections.",
        default_sl_strategy="atr",
        default_rr=2.2,
        indicators_used=["3-Candle FVG", "Retest Rejection", "ATR(14)"],
    ),
    "rs_leader_breakout": StrategyMeta(
        id="rs_leader_breakout",
        name="RS Leader Breakout (20D)",
        mode="swing",
        default_timeframe="1d",
        description="Targets strong leading stocks breaking out near 20-bar highs with expanding volume.",
        default_sl_strategy="trailing_atr",
        default_rr=2.5,
        indicators_used=["Donchian(20)", "ROC(20)", "Volume Ratio"],
    ),
}


SL_STRATEGIES: Dict[str, Dict[str, Any]] = {
    "atr": {
        "id": "atr",
        "name": "ATR Stop-Loss",
        "description": "Places SL at Entry ± (ATR × Multiplier). Adapts automatically to volatility.",
    },
    "trailing_atr": {
        "id": "trailing_atr",
        "name": "Trailing ATR SL",
        "description": "Dynamic ATR stop that ratchets forward to lock in profits as price moves favorably.",
    },
    "fixed_pct": {
        "id": "fixed_pct",
        "name": "Fixed % Stop-Loss",
        "description": "Simple fixed percentage distance below/above entry price.",
    },
    "swing_hl": {
        "id": "swing_hl",
        "name": "Swing High / Low SL",
        "description": "Places SL just beyond recent structural swing low (long) or swing high (short).",
    },
    "supertrend": {
        "id": "supertrend",
        "name": "Supertrend Dynamic SL",
        "description": "Uses the Supertrend(10,3) line as both initial stop and trailing protection.",
    },
}


def compute_stop_loss_and_target(
    side: str,
    entry_price: float,
    candles: Sequence[Candle],
    ind: Dict[str, Any],
    idx: int,
    sl_strategy: str = "atr",
    sl_pct: float = 1.5,
    atr_mult: float = 1.8,
    rr_ratio: float = 2.0,
) -> Tuple[float, float]:
    """Calculate initial Stop-Loss and Target prices for a trade signal."""
    a = ind["atr_14"][idx]
    if a is None or a <= 0:
        a = entry_price * 0.012

    is_long = side.upper() in ("BUY", "LONG")
    sl_price: float

    if sl_strategy == "fixed_pct":
        dist = entry_price * (sl_pct / 100.0)
        sl_price = entry_price - dist if is_long else entry_price + dist
    elif sl_strategy == "swing_hl":
        lookback = candles[max(0, idx - 8) : idx + 1]
        if is_long:
            sw = min(c.low for c in lookback)
            sl_price = min(sw * 0.9985, entry_price - a * 0.6)
        else:
            sw = max(c.high for c in lookback)
            sl_price = max(sw * 1.0015, entry_price + a * 0.6)
    elif sl_strategy == "supertrend":
        st = ind["supertrend"][idx]
        if st is not None and ((is_long and st < entry_price) or (not is_long and st > entry_price)):
            sl_price = st
        else:
            sl_price = entry_price - a * atr_mult if is_long else entry_price + a * atr_mult
    else:  # atr or trailing_atr
        sl_price = entry_price - a * atr_mult if is_long else entry_price + a * atr_mult

    # Guard against degenerate or inverted SL
    min_dist = entry_price * 0.0025
    max_dist = entry_price * 0.08
    raw_dist = abs(entry_price - sl_price)
    dist = max(min_dist, min(max_dist, raw_dist))
    sl_price = entry_price - dist if is_long else entry_price + dist
    target_price = entry_price + dist * rr_ratio if is_long else entry_price - dist * rr_ratio
    return round(sl_price, 2), round(max(0.05, target_price), 2)


def _session_or_levels(candles: Sequence[Candle], idx: int, bars: int = 3) -> Tuple[Optional[float], Optional[float]]:
    day = candles[idx].timestamp[:10]
    first_bars: List[Candle] = []
    # Scan back within same day
    start = idx
    while start > 0 and candles[start - 1].timestamp[:10] == day:
        start -= 1
    if idx < start + bars:
        return None, None
    first_bars = list(candles[start : start + bars])
    return max(c.high for c in first_bars), min(c.low for c in first_bars)


def evaluate_bar(
    strategy_id: str,
    candles: Sequence[Candle],
    ind: Dict[str, Any],
    idx: int,
) -> Tuple[str, str]:
    """Evaluate a single strategy at bar `idx`.

    Returns (signal, reason) where signal in {"BUY", "SELL", "HOLD"}.
    """
    if idx < 30 or idx >= len(candles):
        return "HOLD", "Warmup bars"

    c = candles[idx]
    prev_c = candles[idx - 1]
    close = c.close
    prev_close = prev_c.close

    ema9 = ind["ema_9"][idx]
    ema9_p = ind["ema_9"][idx - 1]
    ema20 = ind["ema_20"][idx]
    ema20_p = ind["ema_20"][idx - 1]
    ema50 = ind["ema_50"][idx]
    ema200 = ind["ema_200"][idx]
    rsi_v = ind["rsi_14"][idx]
    rsi_p = ind["rsi_14"][idx - 1]
    vwap_v = ind["vwap"][idx]
    adx_v = ind["adx_14"][idx]
    pdi = ind["plus_di"][idx]
    mdi = ind["minus_di"][idx]
    st_dir = ind["supertrend_dir"][idx]
    st_dir_p = ind["supertrend_dir"][idx - 1]
    macd_l = ind["macd_line"][idx]
    macd_s = ind["macd_signal"][idx]
    macd_l_p = ind["macd_line"][idx - 1]
    macd_s_p = ind["macd_signal"][idx - 1]
    macd_h = ind["macd_hist"][idx]
    bb_u = ind["bb_upper"][idx]
    bb_l = ind["bb_lower"][idx]
    bb_bw = ind["bb_bw"][idx]
    vr = ind["vol_ratio"][idx] or 1.0
    sk = ind["stoch_k"][idx]
    sd = ind["stoch_d"][idx]
    sk_p = ind["stoch_k"][idx - 1]
    sd_p = ind["stoch_d"][idx - 1]
    obv_v = ind["obv"][idx]
    obv_e = ind["obv_ema_10"][idx]

    if strategy_id == "vwap_rsi_reversion":
        if None in (vwap_v, rsi_v, rsi_p):
            return "HOLD", "Indicators warming up"
        if close < vwap_v * 0.996 and rsi_p < 36 and rsi_v > rsi_p and close > c.open:
            return "BUY", f"Oversold RSI rebound ({rsi_v:.1f}) below VWAP ({vwap_v:.2f})"
        if close > vwap_v * 1.004 and rsi_p > 64 and rsi_v < rsi_p and close < c.open:
            return "SELL", f"Overbought RSI fade ({rsi_v:.1f}) above VWAP ({vwap_v:.2f})"
        return "HOLD", "No VWAP/RSI extreme reversion"

    if strategy_id == "orb_breakout":
        or_h, or_l = _session_or_levels(candles, idx, bars=3)
        if None in (or_h, or_l, vwap_v):
            return "HOLD", "Waiting for Opening Range"
        if close > or_h and prev_close <= or_h and close > vwap_v and vr >= 1.1:
            return "BUY", f"Broke OR High ({or_h:.2f}) above VWAP with {vr:.1f}x vol"
        if close < or_l and prev_close >= or_l and close < vwap_v and vr >= 1.1:
            return "SELL", f"Broke OR Low ({or_l:.2f}) below VWAP with {vr:.1f}x vol"
        return "HOLD", "Inside or unconfirmed Opening Range"

    if strategy_id == "ema_vwap_momentum":
        if None in (ema9, ema9_p, ema20, ema20_p, vwap_v):
            return "HOLD", "Indicators warming up"
        adx_ok = (adx_v is None) or adx_v >= 16
        if ema9 > ema20 and ema9_p <= ema20_p and close >= vwap_v and adx_ok:
            return "BUY", f"EMA9/20 bull cross above VWAP (ADX {adx_v or 0:.1f})"
        if ema9 < ema20 and ema9_p >= ema20_p and close <= vwap_v and adx_ok:
            return "SELL", f"EMA9/20 bear cross below VWAP (ADX {adx_v or 0:.1f})"
        return "HOLD", "No EMA9/20 VWAP crossover"

    if strategy_id == "supertrend_adx_intraday":
        if None in (st_dir, st_dir_p):
            return "HOLD", "Indicators warming up"
        adx_ok = (adx_v is None) or adx_v >= 18
        if st_dir == 1 and st_dir_p == -1 and adx_ok:
            return "BUY", f"Supertrend flipped bullish (ADX {adx_v or 0:.1f})"
        if st_dir == -1 and st_dir_p == 1 and adx_ok:
            return "SELL", f"Supertrend flipped bearish (ADX {adx_v or 0:.1f})"
        return "HOLD", "Supertrend unchanged"

    if strategy_id == "ema_swing_pullback":
        if None in (ema20, ema50, rsi_v, rsi_p):
            return "HOLD", "Indicators warming up"
        trend_up = (ema20 > ema50) and (ema200 is None or ema50 >= ema200 * 0.98)
        trend_dn = (ema20 < ema50) and (ema200 is None or ema50 <= ema200 * 1.02)
        if trend_up and c.low <= ema20 * 1.008 and close > ema20 and rsi_v >= 42 and rsi_v > rsi_p:
            return "BUY", f"Pullback bounce at EMA20 ({ema20:.2f}), RSI rising ({rsi_v:.1f})"
        if trend_dn and c.high >= ema20 * 0.992 and close < ema20 and rsi_v <= 58 and rsi_v < rsi_p:
            return "SELL", f"Rally rejection at EMA20 ({ema20:.2f}), RSI falling ({rsi_v:.1f})"
        return "HOLD", "No EMA20 swing pullback setup"

    if strategy_id == "bb_squeeze_breakout":
        if None in (bb_u, bb_l, bb_bw, macd_h):
            return "HOLD", "Indicators warming up"
        hist_bw = [v for v in ind["bb_bw"][max(0, idx - 25) : idx] if v is not None]
        if not hist_bw:
            return "HOLD", "Warming up bandwidth history"
        avg_bw = sum(hist_bw) / len(hist_bw)
        was_squeezed = min(hist_bw[-8:]) <= avg_bw * 0.90
        if was_squeezed and close > bb_u and macd_h > 0 and vr >= 1.15:
            return "BUY", f"BB squeeze breakout up (vol {vr:.1f}x, MACD+)"
        if was_squeezed and close < bb_l and macd_h < 0 and vr >= 1.15:
            return "SELL", f"BB squeeze breakdown (vol {vr:.1f}x, MACD-)"
        return "HOLD", "No Bollinger squeeze breakout"

    if strategy_id == "macd_volume_swing":
        if None in (macd_l, macd_s, macd_l_p, macd_s_p, ema50, obv_e):
            return "HOLD", "Indicators warming up"
        if macd_l > macd_s and macd_l_p <= macd_s_p and close >= ema50 * 0.985 and obv_v >= obv_e:
            return "BUY", f"MACD bull cross confirmed by OBV & EMA50"
        if macd_l < macd_s and macd_l_p >= macd_s_p and close <= ema50 * 1.015 and obv_v <= obv_e:
            return "SELL", f"MACD bear cross confirmed by OBV & EMA50"
        return "HOLD", "No MACD+OBV crossover"

    if strategy_id == "supertrend_swing":
        if None in (st_dir, sk, sd, sk_p, sd_p):
            return "HOLD", "Indicators warming up"
        adx_ok = (adx_v is None) or adx_v >= 16
        if st_dir == 1 and sk > sd and sk_p <= sd_p and sk < 65 and adx_ok:
            return "BUY", f"Bull Supertrend + Stochastic cross ({sk:.1f})"
        if st_dir == -1 and sk < sd and sk_p >= sd_p and sk > 35 and adx_ok:
            return "SELL", f"Bear Supertrend + Stochastic cross ({sk:.1f})"
        return "HOLD", "No Supertrend+Stochastic turn"

    # ── Non-Lagging / Leading Price-Action Strategies ────────────────────────
    if strategy_id == "rsi_divergence":
        div = detect_rsi_divergence(candles, ind["rsi_14"], lookback_bars=55, max_age_bars=8, idx=idx)
        sig_d = div["signal"]
        act = div["active"]
        if sig_d == "BULLISH" and act and close > c.open and close >= prev_c.close * 0.998:
            return "BUY", f"Bullish RSI div (P {act['p1']}→{act['p2']}, RSI {act['r1']}→{act['r2']})"
        if sig_d == "BEARISH" and act and close < c.open and close <= prev_c.close * 1.002:
            return "SELL", f"Bearish RSI div (P {act['p1']}→{act['p2']}, RSI {act['r1']}→{act['r2']})"
        return "HOLD", "No confirmed RSI divergence"

    if strategy_id == "cpr_breakout":
        cpr = compute_cpr_and_pdhl(candles, idx=idx)
        if cpr["is_narrow"] and close > cpr["tc"] and prev_close <= cpr["tc"] and vr >= 1.05:
            return "BUY", f"Narrow CPR ({cpr['width_pct']}%) breakout above TC ({cpr['tc']})"
        if cpr["is_narrow"] and close < cpr["bc"] and prev_close >= cpr["bc"] and vr >= 1.05:
            return "SELL", f"Narrow CPR ({cpr['width_pct']}%) breakdown below BC ({cpr['bc']})"
        if cpr["pdhl_status"] == "SWEPT_PDL":
            return "BUY", f"Swept PDL ({cpr['pdl']}) and reclaimed inside"
        if cpr["pdhl_status"] == "SWEPT_PDH":
            return "SELL", f"Swept PDH ({cpr['pdh']}) and rejected inside"
        return "HOLD", "No Narrow CPR or PDH/PDL trigger"

    if strategy_id == "vcp_nr7_breakout":
        vcp = detect_vcp_nr7(candles, idx=idx)
        if vcp["breakout_dir"] == "UP":
            return "BUY", f"VCP/NR7 breakout above {vcp['range_high']} with volume"
        if vcp["breakout_dir"] == "DOWN":
            return "SELL", f"VCP/NR7 breakdown below {vcp['range_low']} with volume"
        return "HOLD", "No VCP/NR7 breakout trigger"

    if strategy_id == "liquidity_sweep_mss":
        sw = detect_liquidity_sweep(candles, idx=idx, lookback=18)
        if sw["signal"] == "BULLISH" and sw["age"] == 0 and close >= c.open:
            return "BUY", f"Bullish liquidity sweep below {sw['swept_level']}"
        if sw["signal"] == "BEARISH" and sw["age"] == 0 and close <= c.open:
            return "SELL", f"Bearish liquidity sweep above {sw['swept_level']}"
        return "HOLD", "No liquidity sweep on bar"

    if strategy_id == "fvg_retest":
        fvg = detect_fvgs(candles, max_zones=5, idx=idx, lookback=55)
        if fvg["retest"] == "BULLISH_RETEST" and fvg["retest_zone"]:
            z = fvg["retest_zone"]
            return "BUY", f"Bullish FVG retest ({z['bottom']}–{z['top']})"
        if fvg["retest"] == "BEARISH_RETEST" and fvg["retest_zone"]:
            z = fvg["retest_zone"]
            return "SELL", f"Bearish FVG retest ({z['bottom']}–{z['top']})"
        return "HOLD", "No active FVG retest"

    if strategy_id == "rs_leader_breakout":
        dc_u = ind["dc_upper"][idx - 1]
        dc_l = ind["dc_lower"][idx - 1]
        if dc_u and close > dc_u and prev_close <= dc_u and vr >= 1.2:
            return "BUY", f"20-bar leader breakout above {dc_u:.2f} ({vr:.1f}× vol)"
        if dc_l and close < dc_l and prev_close >= dc_l and vr >= 1.2:
            return "SELL", f"20-bar breakdown below {dc_l:.2f} ({vr:.1f}× vol)"
        return "HOLD", "No 20-bar breakout"

    return "HOLD", f"Unknown strategy: {strategy_id}"


def compute_composite_score(candles: Sequence[Candle], ind: Dict[str, Any], idx: int) -> Tuple[int, str]:
    """Compute a 0–100 multi-indicator technical bias score (50 = neutral)."""
    if idx < 25:
        return 50, "NEUTRAL"
    c = candles[idx].close
    score = 50.0

    ema9, ema20, ema50, ema200 = ind["ema_9"][idx], ind["ema_20"][idx], ind["ema_50"][idx], ind["ema_200"][idx]
    if ema9 and ema20:
        score += 7 if ema9 > ema20 else -7
    if ema20 and ema50:
        score += 8 if ema20 > ema50 else -8
    if ema200:
        score += 6 if c > ema200 else -6
    vwap_v = ind["vwap"][idx]
    if vwap_v:
        score += 6 if c > vwap_v else -6
    st_dir = ind["supertrend_dir"][idx]
    if st_dir:
        score += 9 if st_dir == 1 else -9
    macd_h = ind["macd_hist"][idx]
    if macd_h is not None:
        score += 6 if macd_h > 0 else -6
    rsi_v = ind["rsi_14"][idx]
    if rsi_v is not None:
        if 50 <= rsi_v <= 68:
            score += 5
        elif 32 <= rsi_v < 50:
            score -= 5
        elif rsi_v > 74:
            score -= 4  # overbought caution
        elif rsi_v < 28:
            score += 4  # oversold bounce watch
    obv_v = ind["obv"][idx]
    obv_e = ind["obv_ema_10"][idx]
    if obv_e is not None:
        score += 5 if obv_v > obv_e else -5

    final = max(0, min(100, int(round(score))))
    if final >= 65:
        bias = "BULLISH"
    elif final <= 35:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL"
    return final, bias


def evaluate_signal_with_lookback(
    strategy_id: str,
    candles: Sequence[Candle],
    ind: Dict[str, Any],
    lookback_bars: int = 3,
) -> Dict[str, Any]:
    """Evaluate strategy on latest bar (plus recent bars for fresh screener setups)."""
    last_idx = len(candles) - 1
    sig, reason = evaluate_bar(strategy_id, candles, ind, last_idx)
    signal_bar_offset = 0
    if sig == "HOLD" and lookback_bars > 1:
        for offset in range(1, min(lookback_bars, last_idx - 30)):
            s, r = evaluate_bar(strategy_id, candles, ind, last_idx - offset)
            if s != "HOLD":
                sig = s
                reason = f"{r} ({offset} bar{'s' if offset > 1 else ''} ago)"
                signal_bar_offset = offset
                break
    score, bias = compute_composite_score(candles, ind, last_idx)
    return {
        "signal": sig,
        "reason": reason,
        "signal_bar_offset": signal_bar_offset,
        "score": score,
        "bias": bias,
    }
