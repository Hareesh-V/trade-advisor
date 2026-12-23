"""Pure-Python technical indicator library for intraday & swing trading.

Zero external dependencies — runs fast on Python 3.10+ (including 3.14).
All functions return lists aligned 1-to-1 with input candle arrays (using None
for warmup bars where an indicator is not yet defined).
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.models import Candle

FloatOpt = Optional[float]


def _round(val: FloatOpt, digits: int = 2) -> FloatOpt:
    if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
        return None
    return round(val, digits)


def sma(values: Sequence[FloatOpt], period: int) -> List[FloatOpt]:
    n = len(values)
    out: List[FloatOpt] = [None] * n
    if period <= 0 or n < period:
        return out
    window_sum = 0.0
    valid_count = 0
    for i in range(n):
        v = values[i]
        if v is not None:
            window_sum += v
            valid_count += 1
        if i >= period:
            old = values[i - period]
            if old is not None:
                window_sum -= old
                valid_count -= 1
        if i >= period - 1 and valid_count == period:
            out[i] = window_sum / period
    return out


def ema(values: Sequence[FloatOpt], period: int) -> List[FloatOpt]:
    n = len(values)
    out: List[FloatOpt] = [None] * n
    if period <= 0 or n < period:
        return out
    k = 2.0 / (period + 1)
    # Seed with SMA of the first `period` contiguous non-None values
    seed_vals: List[float] = []
    start_idx = -1
    for i, v in enumerate(values):
        if v is None:
            seed_vals.clear()
            continue
        seed_vals.append(v)
        if len(seed_vals) == period:
            out[i] = sum(seed_vals) / period
            start_idx = i + 1
            break
    if start_idx == -1:
        return out
    prev = out[start_idx - 1]
    assert prev is not None
    for i in range(start_idx, n):
        v = values[i]
        if v is None:
            out[i] = prev
        else:
            prev = (v - prev) * k + prev
            out[i] = prev
    return out


def wma(values: Sequence[float], period: int) -> List[FloatOpt]:
    n = len(values)
    out: List[FloatOpt] = [None] * n
    if period <= 0 or n < period:
        return out
    denom = period * (period + 1) / 2.0
    for i in range(period - 1, n):
        total = 0.0
        for j in range(period):
            total += values[i - period + 1 + j] * (j + 1)
        out[i] = total / denom
    return out


def rsi(closes: Sequence[float], period: int = 14) -> List[FloatOpt]:
    """Wilder's smoothed RSI (0–100)."""
    n = len(closes)
    out: List[FloatOpt] = [None] * n
    if n <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    if avg_loss == 0:
        out[period] = 100.0
    else:
        rs = avg_gain / avg_loss
        out[period] = 100.0 - (100.0 / (1.0 + rs))
    for i in range(period + 1, n):
        diff = closes[i] - closes[i - 1]
        gain = diff if diff > 0 else 0.0
        loss = -diff if diff < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            out[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def macd(
    closes: Sequence[float], fast: int = 12, slow: int = 26, signal_period: int = 9
) -> Tuple[List[FloatOpt], List[FloatOpt], List[FloatOpt]]:
    ema_fast = ema(closes, fast)
    ema_slow = ema(closes, slow)
    n = len(closes)
    macd_line: List[FloatOpt] = [None] * n
    for i in range(n):
        f, s = ema_fast[i], ema_slow[i]
        if f is not None and s is not None:
            macd_line[i] = f - s
    sig_line = ema(macd_line, signal_period)
    hist: List[FloatOpt] = [None] * n
    for i in range(n):
        m, s = macd_line[i], sig_line[i]
        if m is not None and s is not None:
            hist[i] = m - s
    return macd_line, sig_line, hist


def bollinger_bands(
    closes: Sequence[float], period: int = 20, num_std: float = 2.0
) -> Tuple[List[FloatOpt], List[FloatOpt], List[FloatOpt], List[FloatOpt], List[FloatOpt]]:
    """Returns (upper, middle, lower, bandwidth_pct, percent_b)."""
    n = len(closes)
    mid = sma(closes, period)
    upper: List[FloatOpt] = [None] * n
    lower: List[FloatOpt] = [None] * n
    bw: List[FloatOpt] = [None] * n
    pct_b: List[FloatOpt] = [None] * n
    for i in range(period - 1, n):
        m = mid[i]
        if m is None:
            continue
        window = closes[i - period + 1 : i + 1]
        var = sum((x - m) ** 2 for x in window) / period
        sd = math.sqrt(var)
        u = m + num_std * sd
        lo = m - num_std * sd
        upper[i] = u
        lower[i] = lo
        bw[i] = ((u - lo) / m * 100.0) if m > 0 else 0.0
        span = u - lo
        pct_b[i] = ((closes[i] - lo) / span) if span > 0 else 0.5
    return upper, mid, lower, bw, pct_b


def true_range(highs: Sequence[float], lows: Sequence[float], closes: Sequence[float]) -> List[float]:
    n = len(closes)
    if n == 0:
        return []
    tr = [highs[0] - lows[0]]
    for i in range(1, n):
        tr.append(
            max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
        )
    return tr


def atr(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> List[FloatOpt]:
    """Wilder's ATR."""
    n = len(closes)
    out: List[FloatOpt] = [None] * n
    if n < period:
        return out
    tr = true_range(highs, lows, closes)
    val = sum(tr[:period]) / period
    out[period - 1] = val
    for i in range(period, n):
        val = (val * (period - 1) + tr[i]) / period
        out[i] = val
    return out


def adx(
    highs: Sequence[float], lows: Sequence[float], closes: Sequence[float], period: int = 14
) -> Tuple[List[FloatOpt], List[FloatOpt], List[FloatOpt]]:
    """Returns (adx, plus_di, minus_di)."""
    n = len(closes)
    adx_out: List[FloatOpt] = [None] * n
    pdi_out: List[FloatOpt] = [None] * n
    mdi_out: List[FloatOpt] = [None] * n
    if n < period * 2:
        return adx_out, pdi_out, mdi_out

    tr = true_range(highs, lows, closes)
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    for i in range(1, n):
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]
        if up_move > down_move and up_move > 0:
            plus_dm[i] = up_move
        if down_move > up_move and down_move > 0:
            minus_dm[i] = down_move

    sm_tr = sum(tr[1 : period + 1])
    sm_pdm = sum(plus_dm[1 : period + 1])
    sm_mdm = sum(minus_dm[1 : period + 1])

    dx_vals: List[FloatOpt] = [None] * n
    for i in range(period, n):
        if i > period:
            sm_tr = sm_tr - (sm_tr / period) + tr[i]
            sm_pdm = sm_pdm - (sm_pdm / period) + plus_dm[i]
            sm_mdm = sm_mdm - (sm_mdm / period) + minus_dm[i]
        if sm_tr == 0:
            pdi = 0.0
            mdi = 0.0
        else:
            pdi = 100.0 * sm_pdm / sm_tr
            mdi = 100.0 * sm_mdm / sm_tr
        pdi_out[i] = pdi
        mdi_out[i] = mdi
        denom = pdi + mdi
        dx_vals[i] = (100.0 * abs(pdi - mdi) / denom) if denom > 0 else 0.0

    # Smooth DX into ADX
    first_dx_slice = [dx_vals[i] for i in range(period, period * 2) if dx_vals[i] is not None]
    if len(first_dx_slice) == period:
        idx = period * 2 - 1
        cur_adx = sum(first_dx_slice) / period
        adx_out[idx] = cur_adx
        for i in range(idx + 1, n):
            dx = dx_vals[i] or 0.0
            cur_adx = (cur_adx * (period - 1) + dx) / period
            adx_out[i] = cur_adx
    return adx_out, pdi_out, mdi_out


def supertrend(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 10,
    multiplier: float = 3.0,
) -> Tuple[List[FloatOpt], List[Optional[int]]]:
    """Returns (supertrend_line, direction) where direction is +1 (bullish) or -1 (bearish)."""
    n = len(closes)
    atr_vals = atr(highs, lows, closes, period)
    line: List[FloatOpt] = [None] * n
    direction: List[Optional[int]] = [None] * n
    final_upper = [0.0] * n
    final_lower = [0.0] * n

    start = -1
    for i in range(n):
        if atr_vals[i] is not None:
            start = i
            break
    if start == -1:
        return line, direction

    for i in range(start, n):
        hl2 = (highs[i] + lows[i]) / 2.0
        a = atr_vals[i] or 0.0
        basic_upper = hl2 + multiplier * a
        basic_lower = hl2 - multiplier * a
        if i == start:
            final_upper[i] = basic_upper
            final_lower[i] = basic_lower
            direction[i] = 1 if closes[i] >= hl2 else -1
            line[i] = final_lower[i] if direction[i] == 1 else final_upper[i]
            continue

        if basic_upper < final_upper[i - 1] or closes[i - 1] > final_upper[i - 1]:
            final_upper[i] = basic_upper
        else:
            final_upper[i] = final_upper[i - 1]

        if basic_lower > final_lower[i - 1] or closes[i - 1] < final_lower[i - 1]:
            final_lower[i] = basic_lower
        else:
            final_lower[i] = final_lower[i - 1]

        prev_dir = direction[i - 1] or 1
        if prev_dir == 1:
            if closes[i] < final_lower[i]:
                direction[i] = -1
                line[i] = final_upper[i]
            else:
                direction[i] = 1
                line[i] = final_lower[i]
        else:
            if closes[i] > final_upper[i]:
                direction[i] = 1
                line[i] = final_lower[i]
            else:
                direction[i] = -1
                line[i] = final_upper[i]
    return line, direction


def vwap(candles: Sequence[Candle], session_reset: bool = True, rolling_period: int = 20) -> List[FloatOpt]:
    """Session-anchored VWAP for intraday candles, or rolling VWAP for daily swing candles."""
    n = len(candles)
    out: List[FloatOpt] = [None] * n
    if n == 0:
        return out
    if session_reset:
        cum_pv = 0.0
        cum_vol = 0.0
        prev_day = ""
        for i, c in enumerate(candles):
            day = c.timestamp[:10]
            if day != prev_day:
                cum_pv = 0.0
                cum_vol = 0.0
                prev_day = day
            tp = (c.high + c.low + c.close) / 3.0
            vol = max(c.volume, 0.0)
            cum_pv += tp * vol
            cum_vol += vol
            out[i] = (cum_pv / cum_vol) if cum_vol > 0 else c.close
    else:
        tp_vol = [((c.high + c.low + c.close) / 3.0) * max(c.volume, 0.0) for c in candles]
        vols = [max(c.volume, 0.0) for c in candles]
        for i in range(n):
            start = max(0, i - rolling_period + 1)
            sv = sum(vols[start : i + 1])
            out[i] = (sum(tp_vol[start : i + 1]) / sv) if sv > 0 else candles[i].close
    return out


def stochastic(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    k_period: int = 14,
    smooth_k: int = 3,
    d_period: int = 3,
) -> Tuple[List[FloatOpt], List[FloatOpt]]:
    n = len(closes)
    raw_k: List[FloatOpt] = [None] * n
    for i in range(k_period - 1, n):
        hh = max(highs[i - k_period + 1 : i + 1])
        ll = min(lows[i - k_period + 1 : i + 1])
        span = hh - ll
        raw_k[i] = ((closes[i] - ll) / span * 100.0) if span > 0 else 50.0
    k_line = sma(raw_k, smooth_k)
    d_line = sma(k_line, d_period)
    return k_line, d_line


def obv(closes: Sequence[float], volumes: Sequence[float]) -> List[float]:
    n = len(closes)
    if n == 0:
        return []
    out = [volumes[0]]
    for i in range(1, n):
        if closes[i] > closes[i - 1]:
            out.append(out[-1] + volumes[i])
        elif closes[i] < closes[i - 1]:
            out.append(out[-1] - volumes[i])
        else:
            out.append(out[-1])
    return out


def roc(closes: Sequence[float], period: int = 10) -> List[FloatOpt]:
    n = len(closes)
    out: List[FloatOpt] = [None] * n
    for i in range(period, n):
        prev = closes[i - period]
        if prev != 0:
            out[i] = (closes[i] - prev) / prev * 100.0
    return out


def donchian(
    highs: Sequence[float], lows: Sequence[float], period: int = 20
) -> Tuple[List[FloatOpt], List[FloatOpt]]:
    n = len(highs)
    upper: List[FloatOpt] = [None] * n
    lower: List[FloatOpt] = [None] * n
    for i in range(period - 1, n):
        upper[i] = max(highs[i - period + 1 : i + 1])
        lower[i] = min(lows[i - period + 1 : i + 1])
    return upper, lower


def volume_ratio(volumes: Sequence[float], period: int = 20) -> List[FloatOpt]:
    vol_sma = sma(volumes, period)
    out: List[FloatOpt] = [None] * len(volumes)
    for i in range(len(volumes)):
        avg = vol_sma[i]
        if avg and avg > 0:
            out[i] = volumes[i] / avg
    return out


def pivot_points(candles: Sequence[Candle]) -> Dict[str, float]:
    """Classic floor pivot points calculated from the prior session / bar range."""
    if len(candles) < 2:
        c = candles[-1] if candles else Candle("", 0, 0, 0, 0, 0)
        return {"p": round(c.close, 2), "r1": round(c.high, 2), "s1": round(c.low, 2), "r2": round(c.high, 2), "s2": round(c.low, 2), "r3": round(c.high, 2), "s3": round(c.low, 2)}

    last_day = candles[-1].timestamp[:10]
    prev_day_candles = [c for c in candles[:-1] if c.timestamp[:10] < last_day]
    if prev_day_candles:
        target_day = prev_day_candles[-1].timestamp[:10]
        session = [c for c in prev_day_candles if c.timestamp[:10] == target_day]
        high = max(c.high for c in session)
        low = min(c.low for c in session)
        close = session[-1].close
    else:
        prev = candles[-2]
        high, low, close = prev.high, prev.low, prev.close

    p = (high + low + close) / 3.0
    r1 = 2 * p - low
    s1 = 2 * p - high
    r2 = p + (high - low)
    s2 = p - (high - low)
    r3 = high + 2 * (p - low)
    s3 = low - 2 * (high - p)
    return {
        "p": round(p, 2),
        "r1": round(r1, 2),
        "r2": round(r2, 2),
        "r3": round(r3, 2),
        "s1": round(s1, 2),
        "s2": round(s2, 2),
        "s3": round(s3, 2),
    }


def opening_range(candles: Sequence[Candle], bars: int = 3) -> Dict[str, FloatOpt]:
    """Opening range high/low for the most recent intraday session."""
    if not candles:
        return {"or_high": None, "or_low": None}
    last_day = candles[-1].timestamp[:10]
    today = [c for c in candles if c.timestamp[:10] == last_day]
    if not today:
        return {"or_high": None, "or_low": None}
    first = today[: min(bars, len(today))]
    return {
        "or_high": round(max(c.high for c in first), 2),
        "or_low": round(min(c.low for c in first), 2),
    }


def compute_all_indicators(candles: Sequence[Candle], is_intraday: bool = True) -> Dict[str, Any]:
    """Compute the full indicator bundle used by the screener, strategies, backtester & charts."""
    closes = [c.close for c in candles]
    highs = [c.high for c in candles]
    lows = [c.low for c in candles]
    volumes = [c.volume for c in candles]

    sma_20 = sma(closes, 20)
    sma_50 = sma(closes, 50)
    sma_200 = sma(closes, 200)
    ema_9 = ema(closes, 9)
    ema_20 = ema(closes, 20)
    ema_50 = ema(closes, 50)
    ema_200 = ema(closes, 200)

    rsi_14 = rsi(closes, 14)
    macd_line, macd_signal, macd_hist = macd(closes, 12, 26, 9)
    bb_upper, bb_mid, bb_lower, bb_bw, bb_pct_b = bollinger_bands(closes, 20, 2.0)
    atr_14 = atr(highs, lows, closes, 14)
    adx_14, plus_di, minus_di = adx(highs, lows, closes, 14)
    st_line, st_dir = supertrend(highs, lows, closes, 10, 3.0)
    vwap_line = vwap(candles, session_reset=is_intraday, rolling_period=20)
    stoch_k, stoch_d = stochastic(highs, lows, closes, 14, 3, 3)
    obv_line = obv(closes, volumes)
    obv_ema_10 = ema(obv_line, 10)
    roc_10 = roc(closes, 10)
    dc_upper, dc_lower = donchian(highs, lows, 20)
    vol_sma_20 = sma(volumes, 20)
    vol_ratio = volume_ratio(volumes, 20)

    return {
        "sma_20": sma_20,
        "sma_50": sma_50,
        "sma_200": sma_200,
        "ema_9": ema_9,
        "ema_20": ema_20,
        "ema_50": ema_50,
        "ema_200": ema_200,
        "rsi_14": rsi_14,
        "macd_line": macd_line,
        "macd_signal": macd_signal,
        "macd_hist": macd_hist,
        "bb_upper": bb_upper,
        "bb_mid": bb_mid,
        "bb_lower": bb_lower,
        "bb_bw": bb_bw,
        "bb_pct_b": bb_pct_b,
        "atr_14": atr_14,
        "adx_14": adx_14,
        "plus_di": plus_di,
        "minus_di": minus_di,
        "supertrend": st_line,
        "supertrend_dir": st_dir,
        "vwap": vwap_line,
        "stoch_k": stoch_k,
        "stoch_d": stoch_d,
        "obv": obv_line,
        "obv_ema_10": obv_ema_10,
        "roc_10": roc_10,
        "dc_upper": dc_upper,
        "dc_lower": dc_lower,
        "vol_sma_20": vol_sma_20,
        "vol_ratio": vol_ratio,
        "pivots": pivot_points(candles),
        "opening_range": opening_range(candles, 3) if is_intraday else {"or_high": None, "or_low": None},
    }


def latest_snapshot(ind: Dict[str, Any], candles: Sequence[Candle]) -> Dict[str, Any]:
    """Extract rounded latest scalar indicator values for table/screener display."""
    if not candles:
        return {}
    i = len(candles) - 1
    c = candles[i]
    last_day = c.timestamp[:10]

    # Always compute Chg % against prior session's close when intraday spans multiple days
    ref_close = candles[max(0, i - 1)].close
    for k in range(i - 1, -1, -1):
        if candles[k].timestamp[:10] < last_day:
            ref_close = candles[k].close
            break
    chg_pct = ((c.close - ref_close) / ref_close * 100.0) if ref_close else 0.0

    # If the newest forming intraday bar has Volume=0, use last completed bar's vol_ratio
    vr = ind["vol_ratio"][i]
    forming_bar = c.volume == 0 and i > 0
    if forming_bar and ind["vol_ratio"][i - 1] is not None:
        vr = ind["vol_ratio"][i - 1]

    obv_val = ind["obv"][i]
    obv_ema = ind["obv_ema_10"][i]
    obv_trend = "BULLISH" if (obv_ema is not None and obv_val > obv_ema) else "BEARISH"
    return {
        "ltp": _round(c.close),
        "open": _round(c.open),
        "high": _round(c.high),
        "low": _round(c.low),
        "volume": int(c.volume),
        "forming_bar": forming_bar,
        "change_pct": _round(chg_pct),
        "ema_9": _round(ind["ema_9"][i]),
        "ema_20": _round(ind["ema_20"][i]),
        "ema_50": _round(ind["ema_50"][i]),
        "ema_200": _round(ind["ema_200"][i]),
        "sma_20": _round(ind["sma_20"][i]),
        "sma_50": _round(ind["sma_50"][i]),
        "rsi_14": _round(ind["rsi_14"][i]),
        "macd_line": _round(ind["macd_line"][i]),
        "macd_signal": _round(ind["macd_signal"][i]),
        "macd_hist": _round(ind["macd_hist"][i]),
        "vwap": _round(ind["vwap"][i]),
        "bb_upper": _round(ind["bb_upper"][i]),
        "bb_mid": _round(ind["bb_mid"][i]),
        "bb_lower": _round(ind["bb_lower"][i]),
        "bb_bw": _round(ind["bb_bw"][i]),
        "bb_pct_b": _round(ind["bb_pct_b"][i]),
        "atr_14": _round(ind["atr_14"][i]),
        "adx_14": _round(ind["adx_14"][i]),
        "plus_di": _round(ind["plus_di"][i]),
        "minus_di": _round(ind["minus_di"][i]),
        "supertrend": _round(ind["supertrend"][i]),
        "supertrend_dir": ind["supertrend_dir"][i],
        "stoch_k": _round(ind["stoch_k"][i]),
        "stoch_d": _round(ind["stoch_d"][i]),
        "obv": round(obv_val, 0),
        "obv_trend": obv_trend,
        "roc_10": _round(ind["roc_10"][i]),
        "vol_ratio": _round(vr),
        "pivots": ind["pivots"],
        "opening_range": ind["opening_range"],
    }


def serialize_series(ind: Dict[str, Any], max_bars: int = 180) -> Dict[str, Any]:
    """Slice & round indicator time series for fast JSON transport to charts."""
    keys = [
        "ema_9", "ema_20", "ema_50", "ema_200", "sma_20", "sma_50",
        "rsi_14", "macd_line", "macd_signal", "macd_hist",
        "vwap", "bb_upper", "bb_mid", "bb_lower",
        "atr_14", "adx_14", "plus_di", "minus_di",
        "supertrend", "supertrend_dir", "stoch_k", "stoch_d",
        "dc_upper", "dc_lower", "vol_sma_20",
    ]
    out: Dict[str, Any] = {}
    for k in keys:
        arr = ind.get(k, [])[-max_bars:]
        if k == "supertrend_dir":
            out[k] = arr
        else:
            out[k] = [_round(v, 2) for v in arr]
    out["pivots"] = ind.get("pivots", {})
    out["opening_range"] = ind.get("opening_range", {})
    return out
