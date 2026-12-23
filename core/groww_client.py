"""Official Groww Trading API Python SDK (growwapi) Wrapper.

Supports:
  - Placing, modifying, and cancelling Equity & F&O orders (NSE, BSE, MCX)
  - Fetching historical candle data
  - Streaming live market data via GrowwFeed WebSockets
  - Portfolio management (holdings, positions, available margin)

If `growwapi` is not installed or no token is configured, this wrapper reports
its status cleanly and falls back without crashing so paper trading & screening
continue to work seamlessly.
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from config import AppConfig, CONFIG
from core.models import Candle, OrderRequest

try:
    from growwapi import GrowwAPI, GrowwFeed  # type: ignore

    GROWW_SDK_AVAILABLE = True
except Exception:
    GrowwAPI = None  # type: ignore
    GrowwFeed = None  # type: ignore
    GROWW_SDK_AVAILABLE = False


class GrowwClient:
    def __init__(self, config: AppConfig | None = None) -> None:
        self.config = config or CONFIG
        self._client: Any = None
        self._feed: Any = None
        self._feed_lock = threading.Lock()
        self._stream_running = False
        self._stream_thread: Optional[threading.Thread] = None
        self._latest_ticks: Dict[str, Dict[str, Any]] = {}
        self.last_error: str = ""

        if GROWW_SDK_AVAILABLE and self.config.groww_auth_token:
            self.connect(self.config.groww_auth_token)

    @property
    def sdk_installed(self) -> bool:
        return GROWW_SDK_AVAILABLE

    @property
    def is_connected(self) -> bool:
        return self._client is not None

    def status(self) -> Dict[str, Any]:
        return {
            "sdk_installed": GROWW_SDK_AVAILABLE,
            "token_configured": bool(self.config.groww_auth_token),
            "api_key_configured": bool(self.config.groww_api_key),
            "connected": self.is_connected,
            "stream_running": self._stream_running,
            "subscribed_ticks": len(self._latest_ticks),
            "trading_mode": self.config.trading_mode,
            "live_allowed": self.config.is_live_allowed,
            "last_error": self.last_error,
        }

    def connect(self, auth_token: str) -> bool:
        if not GROWW_SDK_AVAILABLE:
            self.last_error = "growwapi SDK is not installed (run: pip install growwapi)"
            return False
        if not auth_token.strip():
            self.last_error = "GROWW_AUTH_TOKEN is empty"
            return False
        try:
            self._client = GrowwAPI(auth_token.strip())
            self.last_error = ""
            return True
        except Exception as exc:
            self._client = None
            self.last_error = f"Failed to initialize GrowwAPI: {exc}"
            return False

    # ── Enum helpers ──────────────────────────────────────────────────────────

    def _map_exchange(self, exchange: str) -> Any:
        ex = exchange.upper()
        if not self._client:
            return ex
        if ex == "BSE":
            return getattr(self._client, "EXCHANGE_BSE", "BSE")
        if ex == "MCX":
            return getattr(self._client, "EXCHANGE_MCX", "MCX")
        return getattr(self._client, "EXCHANGE_NSE", "NSE")

    def _map_segment(self, segment: str) -> Any:
        seg = segment.upper()
        if not self._client:
            return seg
        if seg == "FNO":
            return getattr(self._client, "SEGMENT_FNO", "FNO")
        if seg == "COMMODITY":
            return getattr(self._client, "SEGMENT_COMMODITY", "COMMODITY")
        return getattr(self._client, "SEGMENT_CASH", "CASH")

    def _map_product(self, product: str) -> Any:
        prod = product.upper()
        if not self._client:
            return prod
        if prod == "CNC":
            return getattr(self._client, "PRODUCT_CNC", "CNC")
        if prod == "NRML":
            return getattr(self._client, "PRODUCT_NRML", "NRML")
        return getattr(self._client, "PRODUCT_MIS", "MIS")

    def _map_order_type(self, order_type: str) -> Any:
        ot = order_type.upper()
        if not self._client:
            return ot
        mapping = {
            "MARKET": "ORDER_TYPE_MARKET",
            "LIMIT": "ORDER_TYPE_LIMIT",
            "SL": "ORDER_TYPE_STOP_LOSS",
            "SL-M": "ORDER_TYPE_STOP_LOSS_MARKET",
        }
        return getattr(self._client, mapping.get(ot, "ORDER_TYPE_MARKET"), ot)

    def _map_txn_type(self, txn: str) -> Any:
        t = txn.upper()
        if not self._client:
            return t
        if t == "SELL":
            return getattr(self._client, "TRANSACTION_TYPE_SELL", "SELL")
        return getattr(self._client, "TRANSACTION_TYPE_BUY", "BUY")

    def _map_validity(self, validity: str) -> Any:
        v = validity.upper()
        if not self._client:
            return v
        if v == "IOC":
            return getattr(self._client, "VALIDITY_IOC", "IOC")
        return getattr(self._client, "VALIDITY_DAY", "DAY")

    # ── Historical Data ───────────────────────────────────────────────────────

    def get_historical_candles(
        self,
        trading_symbol: str,
        exchange: str,
        segment: str,
        start_time: str,
        end_time: str,
        interval_in_minutes: int = 15,
    ) -> List[Candle]:
        if not self._client:
            return []
        try:
            resp = self._client.get_historical_candle_data(
                trading_symbol=trading_symbol.upper(),
                exchange=self._map_exchange(exchange),
                segment=self._map_segment(segment),
                start_time=start_time,
                end_time=end_time,
                interval_in_minutes=interval_in_minutes,
            )
            raw_candles = resp.get("candles", []) if isinstance(resp, dict) else []
            candles: List[Candle] = []
            for row in raw_candles:
                if len(row) < 6:
                    continue
                ts_raw, o, h, lo, c, vol = row[:6]
                if isinstance(ts_raw, (int, float)):
                    dt = datetime.fromtimestamp(ts_raw / 1000.0 if ts_raw > 1e12 else ts_raw)
                    ts_str = dt.strftime("%Y-%m-%d %H:%M" if interval_in_minutes < 1440 else "%Y-%m-%d")
                else:
                    ts_str = str(ts_raw)[:16]
                candles.append(
                    Candle(
                        timestamp=ts_str,
                        open=float(o),
                        high=float(h),
                        low=float(lo),
                        close=float(c),
                        volume=float(vol),
                    )
                )
            return candles
        except Exception as exc:
            self.last_error = f"get_historical_candle_data failed: {exc}"
            return []

    # ── Orders ────────────────────────────────────────────────────────────────

    def place_order(self, req: OrderRequest) -> Dict[str, Any]:
        if not self._client:
            raise RuntimeError("GrowwAPI client is not connected.")
        kwargs: Dict[str, Any] = {
            "trading_symbol": req.trading_symbol.upper(),
            "quantity": int(req.quantity),
            "validity": self._map_validity(req.validity),
            "exchange": self._map_exchange(req.exchange),
            "segment": self._map_segment(req.segment),
            "product": self._map_product(req.product),
            "order_type": self._map_order_type(req.order_type),
            "transaction_type": self._map_txn_type(req.transaction_type),
        }
        if req.order_type.upper() in ("LIMIT", "SL") and req.price > 0:
            kwargs["price"] = float(req.price)
        if req.order_type.upper() in ("SL", "SL-M") and req.trigger_price > 0:
            kwargs["trigger_price"] = float(req.trigger_price)
        if req.order_reference_id:
            kwargs["order_reference_id"] = req.order_reference_id[:20]
        return self._client.place_order(**kwargs)

    def modify_order(
        self,
        groww_order_id: str,
        segment: str = "CASH",
        quantity: Optional[int] = None,
        order_type: Optional[str] = None,
        price: Optional[float] = None,
        trigger_price: Optional[float] = None,
    ) -> Dict[str, Any]:
        if not self._client:
            raise RuntimeError("GrowwAPI client is not connected.")
        kwargs: Dict[str, Any] = {
            "groww_order_id": groww_order_id,
            "segment": self._map_segment(segment),
        }
        if quantity is not None:
            kwargs["quantity"] = int(quantity)
        if order_type is not None:
            kwargs["order_type"] = self._map_order_type(order_type)
        if price is not None and price > 0:
            kwargs["price"] = float(price)
        if trigger_price is not None and trigger_price > 0:
            kwargs["trigger_price"] = float(trigger_price)
        return self._client.modify_order(**kwargs)

    def cancel_order(self, groww_order_id: str, segment: str = "CASH") -> Dict[str, Any]:
        if not self._client:
            raise RuntimeError("GrowwAPI client is not connected.")
        return self._client.cancel_order(
            groww_order_id=groww_order_id,
            segment=self._map_segment(segment),
        )

    def get_orders(self, timeout: int = 5) -> Dict[str, Any]:
        if not self._client:
            return {"order_list": []}
        return self._client.get_order_list(timeout=timeout)

    # ── Portfolio ─────────────────────────────────────────────────────────────

    def get_holdings(self, timeout: int = 5) -> Dict[str, Any]:
        if not self._client:
            return {"holdings": []}
        return self._client.get_holdings_for_user(timeout=timeout)

    def get_positions(self, segment: str = "CASH") -> Dict[str, Any]:
        if not self._client:
            return {"positions": []}
        return self._client.get_positions_for_user(segment=self._map_segment(segment))

    def get_margin_details(self) -> Dict[str, Any]:
        if not self._client:
            return {}
        return self._client.get_available_margin_details()

    # ── Live WebSocket Feed (GrowwFeed) ───────────────────────────────────────

    def start_ltp_stream(
        self,
        symbols: List[str],
        segment: str = "CASH",
        on_tick: Optional[Callable[[str, float], None]] = None,
        poll_interval_sec: float = 1.5,
    ) -> Dict[str, Any]:
        if not GROWW_SDK_AVAILABLE or not self._client:
            return {"started": False, "reason": "GrowwAPI not connected or growwapi not installed."}
        with self._feed_lock:
            if self._stream_running:
                return {"started": True, "reason": "Stream already running."}
            try:
                self._feed = GrowwFeed(self._client)
                mapped_seg = self._map_segment(segment)
                for sym in symbols:
                    self._feed.subscribe_live_data(mapped_seg, sym.upper())
            except Exception as exc:
                self.last_error = f"GrowwFeed init failed: {exc}"
                return {"started": False, "reason": self.last_error}

            self._stream_running = True

            def _loop() -> None:
                while self._stream_running:
                    for sym in symbols:
                        try:
                            ltp_resp = self._feed.get_stocks_ltp(sym.upper(), timeout=2)
                            if ltp_resp is not None:
                                val = float(ltp_resp.get("ltp", ltp_resp) if isinstance(ltp_resp, dict) else ltp_resp)
                                self._latest_ticks[sym.upper()] = {
                                    "symbol": sym.upper(),
                                    "ltp": val,
                                    "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                }
                                if on_tick:
                                    on_tick(sym.upper(), val)
                        except Exception:
                            pass
                    threading.Event().wait(poll_interval_sec)

            self._stream_thread = threading.Thread(target=_loop, daemon=True)
            self._stream_thread.start()
            return {"started": True, "symbols": symbols, "segment": segment}

    def stop_ltp_stream(self) -> None:
        with self._feed_lock:
            self._stream_running = False

    def get_latest_ticks(self) -> Dict[str, Dict[str, Any]]:
        return dict(self._latest_ticks)
