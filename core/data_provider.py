"""Unified Market Data Provider: Groww API -> Yahoo Finance -> Realistic Synthetic Demo.

Ensures the screener, charts, and backtester work seamlessly out of the box
even without API keys, while plugging straight into Groww's official API when
credentials are configured.
"""
from __future__ import annotations

import hashlib
import json
import math
import random
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from config import AppConfig, CONFIG, lookup_instrument
from core.groww_client import GrowwClient
from core.models import Candle

TIMEFRAME_TO_MINUTES: Dict[str, int] = {
    "1m": 1,
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "1h": 60,
    "1d": 1440,
}

INTRADAY_TIMEFRAMES = {"1m", "5m", "15m", "30m", "1h"}


def is_intraday_timeframe(timeframe: str) -> bool:
    return timeframe.lower() in INTRADAY_TIMEFRAMES


class MarketDataProvider:
    def __init__(self, config: AppConfig | None = None, groww_client: GrowwClient | None = None) -> None:
        self.config = config or CONFIG
        self.groww_client = groww_client
        self._cache: Dict[Tuple[str, str, str, int, str], Tuple[float, str, List[Candle]]] = {}
        self._cache_lock = threading.Lock()

    def get_candles(
        self,
        symbol: str,
        exchange: str = "NSE",
        segment: str = "CASH",
        timeframe: str = "15m",
        bars: int = 260,
        source_override: Optional[str] = None,
        force_refresh: bool = False,
    ) -> Tuple[List[Candle], str]:
        """Returns (candles, source_used) where source_used is 'groww' | 'yahoo' | 'demo'."""
        tf = timeframe.lower()
        mode = (source_override or self.config.data_provider or "auto").lower()
        now_ts = datetime.now().timestamp()
        cache_key = (exchange.upper(), symbol.upper(), tf, bars, mode)
        with self._cache_lock:
            cached = self._cache.get(cache_key)
        ttl = 20.0 if mode == "groww" else 45.0
        if not force_refresh and cached and (now_ts - cached[0]) < ttl:
            return cached[2], cached[1]

        candles: List[Candle] = []
        used = "demo"

        if mode in ("auto", "groww") and self.groww_client and self.groww_client.is_connected:
            candles = self._fetch_groww(symbol, exchange, segment, tf, bars)
            if candles:
                used = "groww"

        if not candles and mode in ("auto", "yahoo"):
            candles = self._fetch_yahoo(symbol, exchange, tf, bars)
            if candles:
                used = "yahoo"

        if not candles:
            candles = self._generate_demo_candles(symbol, exchange, tf, bars)
            used = "demo"

        with self._cache_lock:
            self._cache[cache_key] = (now_ts, used, candles)
        return candles, used

    def _fetch_groww(
        self, symbol: str, exchange: str, segment: str, timeframe: str, bars: int
    ) -> List[Candle]:
        assert self.groww_client is not None
        interval_min = TIMEFRAME_TO_MINUTES.get(timeframe, 15)
        end_dt = datetime.now()
        if is_intraday_timeframe(timeframe):
            lookback_days = max(5, int((bars * interval_min) / 375) + 5)
        else:
            lookback_days = int(bars * 1.6) + 15
        start_dt = end_dt - timedelta(days=lookback_days)
        raw = self.groww_client.get_historical_candles(
            trading_symbol=symbol.upper(),
            exchange=exchange.upper(),
            segment=segment.upper(),
            start_time=start_dt.strftime("%Y-%m-%d %H:%M:%S"),
            end_time=end_dt.strftime("%Y-%m-%d %H:%M:%S"),
            interval_in_minutes=interval_min,
        )
        return raw[-bars:] if raw else []

    def _fetch_yahoo(self, symbol: str, exchange: str, timeframe: str, bars: int) -> List[Candle]:
        """Optional stdlib fetch from Yahoo Finance chart JSON (fails quietly when offline)."""
        item = lookup_instrument(symbol, exchange)
        y_sym = item.yahoo_symbol
        if not y_sym:
            return []
        interval_map = {"1m": "1m", "5m": "5m", "15m": "15m", "30m": "30m", "1h": "60m", "1d": "1d"}
        range_map = {"1m": "5d", "5m": "15d", "15m": "30d", "30m": "60d", "1h": "90d", "1d": "2y"}
        y_int = interval_map.get(timeframe, "15m")
        y_rng = range_map.get(timeframe, "30d")
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(y_sym)}"
            f"?interval={y_int}&range={y_rng}"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=3.5) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            result = payload["chart"]["result"][0]
            timestamps = result.get("timestamp", [])
            quote = result["indicators"]["quote"][0]
            opens = quote.get("open", [])
            highs = quote.get("high", [])
            lows = quote.get("low", [])
            closes = quote.get("close", [])
            vols = quote.get("volume", [])
            candles: List[Candle] = []
            for idx, ts in enumerate(timestamps):
                o, h, lo, c = opens[idx], highs[idx], lows[idx], closes[idx]
                if None in (o, h, lo, c):
                    continue
                v = vols[idx] if idx < len(vols) and vols[idx] is not None else 0.0
                dt = datetime.fromtimestamp(ts)
                fmt = "%Y-%m-%d %H:%M" if is_intraday_timeframe(timeframe) else "%Y-%m-%d"
                candles.append(
                    Candle(
                        timestamp=dt.strftime(fmt),
                        open=round(float(o), 2),
                        high=round(float(h), 2),
                        low=round(float(lo), 2),
                        close=round(float(c), 2),
                        volume=float(v),
                    )
                )
            return candles[-bars:]
        except Exception:
            return []

    def _generate_demo_candles(
        self, symbol: str, exchange: str, timeframe: str, bars: int
    ) -> List[Candle]:
        """Generate realistic multi-regime OHLCV candles with authentic NSE/MCX timestamps."""
        item = lookup_instrument(symbol, exchange)
        seed_hex = hashlib.sha256(f"{exchange}:{symbol}:{timeframe}:202612".encode()).hexdigest()
        rng = random.Random(int(seed_hex[:12], 16))

        is_intra = is_intraday_timeframe(timeframe)
        step_min = TIMEFRAME_TO_MINUTES.get(timeframe, 15)
        bar_vol = item.volatility * (math.sqrt(step_min / 375.0) if is_intra else 1.0)
        base_price = item.base_price

        # Build valid trading timestamps ending around recent market session
        timestamps: List[str] = []
        if is_intra:
            cur_day = datetime(2026, 12, 21)
            session_bars: List[str] = []
            while len(timestamps) < bars:
                if cur_day.weekday() < 5:
                    day_start = cur_day.replace(hour=9, minute=15, second=0)
                    day_end = cur_day.replace(hour=15, minute=29, second=0)
                    t = day_start
                    session_bars = []
                    while t <= day_end:
                        session_bars.append(t.strftime("%Y-%m-%d %H:%M"))
                        t += timedelta(minutes=step_min)
                    timestamps = session_bars + timestamps
                cur_day -= timedelta(days=1)
            timestamps = timestamps[-bars:]
        else:
            cur_day = datetime(2026, 12, 21)
            while len(timestamps) < bars:
                if cur_day.weekday() < 5:
                    timestamps.append(cur_day.strftime("%Y-%m-%d"))
                cur_day -= timedelta(days=1)
            timestamps.reverse()

        # Multi-regime price generation (trends, pullbacks, squeeze consolidations, breakouts)
        price = base_price * rng.uniform(0.90, 1.04)
        drift = rng.choice([-1, 1]) * bar_vol * 0.22
        regime_len = 0
        vol_scale = 1.0
        base_vol_qty = max(12000.0, 900000.0 / max(base_price / 100.0, 1.0))
        if item.segment == "FNO":
            base_vol_qty *= 2.5

        candles: List[Candle] = []
        for idx, ts in enumerate(timestamps):
            if regime_len <= 0:
                regime = rng.choices(
                    ["uptrend", "downtrend", "squeeze", "breakout_up", "breakout_down"],
                    weights=[30, 22, 20, 16, 12],
                )[0]
                if regime == "uptrend":
                    drift = bar_vol * rng.uniform(0.18, 0.42)
                    vol_scale = rng.uniform(0.9, 1.2)
                    regime_len = rng.randint(18, 42)
                elif regime == "downtrend":
                    drift = -bar_vol * rng.uniform(0.16, 0.38)
                    vol_scale = rng.uniform(0.95, 1.25)
                    regime_len = rng.randint(14, 34)
                elif regime == "squeeze":
                    drift = rng.uniform(-0.04, 0.04) * bar_vol
                    vol_scale = rng.uniform(0.45, 0.70)
                    regime_len = rng.randint(12, 24)
                elif regime == "breakout_up":
                    drift = bar_vol * rng.uniform(0.55, 0.90)
                    vol_scale = rng.uniform(1.3, 1.8)
                    regime_len = rng.randint(5, 11)
                else:
                    drift = -bar_vol * rng.uniform(0.50, 0.85)
                    vol_scale = rng.uniform(1.3, 1.8)
                    regime_len = rng.randint(5, 10)
            regime_len -= 1

            # Create occasional intraday gap on new day
            open_price = price
            if is_intra and idx > 0 and ts[:10] != timestamps[idx - 1][:10]:
                open_price = price * (1.0 + rng.gauss(0, bar_vol * 1.4))

            shock = rng.gauss(drift, bar_vol * vol_scale)
            close_price = max(open_price * 0.85, open_price * (1.0 + shock))
            wick_up = abs(rng.gauss(0, bar_vol * vol_scale * 0.55)) * max(open_price, close_price)
            wick_dn = abs(rng.gauss(0, bar_vol * vol_scale * 0.55)) * min(open_price, close_price)
            high_price = max(open_price, close_price) + wick_up
            low_price = max(0.05, min(open_price, close_price) - wick_dn)

            # Authentic U-shaped intraday volume profile (higher at open/close)
            u_mult = 1.0
            if is_intra:
                hm = ts[11:16]
                if hm <= "09:45" or hm >= "14:45":
                    u_mult = rng.uniform(1.5, 2.3)
                elif "11:45" <= hm <= "13:15":
                    u_mult = rng.uniform(0.55, 0.85)
            body_mult = 1.0 + min(2.2, abs(shock) / max(bar_vol, 1e-6) * 0.55)
            vol = base_vol_qty * u_mult * body_mult * rng.uniform(0.65, 1.45)

            candles.append(
                Candle(
                    timestamp=ts,
                    open=round(open_price, 2),
                    high=round(high_price, 2),
                    low=round(low_price, 2),
                    close=round(close_price, 2),
                    volume=round(vol, 0),
                )
            )
            price = close_price

        return candles
