"""Configuration loader for Groww Screener, Backtester & Automated Trader."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Dict

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)


def load_dotenv(env_path: Path | None = None) -> None:
    """Minimal zero-dependency .env parser."""
    path = env_path or (BASE_DIR / ".env")
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_dotenv()


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass
class WatchlistItem:
    symbol: str
    exchange: str = "NSE"
    segment: str = "CASH"
    sector: str = "Equity"
    lot_size: int = 1
    base_price: float = 1000.0
    yahoo_symbol: str = ""
    volatility: float = 0.016


# Curated Indian market watchlist (NSE Cash, BSE Cash, F&O Futures, MCX Commodities)
DEFAULT_WATCHLIST: List[WatchlistItem] = [
    WatchlistItem("RELIANCE", "NSE", "CASH", "Energy", 1, 2920.0, "RELIANCE.NS", 0.015),
    WatchlistItem("TCS", "NSE", "CASH", "IT", 1, 4120.0, "TCS.NS", 0.014),
    WatchlistItem("HDFCBANK", "NSE", "CASH", "Banking", 1, 1740.0, "HDFCBANK.NS", 0.013),
    WatchlistItem("INFY", "NSE", "CASH", "IT", 1, 1890.0, "INFY.NS", 0.016),
    WatchlistItem("ICICIBANK", "NSE", "CASH", "Banking", 1, 1285.0, "ICICIBANK.NS", 0.015),
    WatchlistItem("SBIN", "NSE", "CASH", "Banking", 1, 835.0, "SBIN.NS", 0.019),
    WatchlistItem("BHARTIARTL", "NSE", "CASH", "Telecom", 1, 1615.0, "BHARTIARTL.NS", 0.014),
    WatchlistItem("TMPV", "NSE", "CASH", "Auto (Tata PV)", 1, 250.0, "TMPV.NS", 0.022),
    WatchlistItem("TMCV", "NSE", "CASH", "Auto (Tata CV)", 1, 410.0, "TMCV.NS", 0.021),
    WatchlistItem("ITC", "NSE", "CASH", "FMCG", 1, 478.0, "ITC.NS", 0.012),
    WatchlistItem("LT", "NSE", "CASH", "Infra", 1, 3640.0, "LT.NS", 0.016),
    WatchlistItem("AXISBANK", "NSE", "CASH", "Banking", 1, 1145.0, "AXISBANK.NS", 0.017),
    WatchlistItem("SUNPHARMA", "NSE", "CASH", "Pharma", 1, 1820.0, "SUNPHARMA.NS", 0.015),
    WatchlistItem("WIPRO", "NSE", "CASH", "IT", 1, 305.0, "WIPRO.NS", 0.018),
    WatchlistItem("BAJFINANCE", "NSE", "CASH", "Finance", 1, 7250.0, "BAJFINANCE.NS", 0.021),
    WatchlistItem("TITAN", "NSE", "CASH", "Consumer", 1, 3410.0, "TITAN.NS", 0.016),
    WatchlistItem("ADANIENT", "NSE", "CASH", "Metals/Infra", 1, 2480.0, "ADANIENT.NS", 0.028),
    WatchlistItem("MARUTI", "NSE", "CASH", "Auto", 1, 11480.0, "MARUTI.NS", 0.015),
    WatchlistItem("TATASTEEL", "NSE", "CASH", "Metals", 1, 146.0, "TATASTEEL.NS", 0.022),
    WatchlistItem("RELIANCE", "BSE", "CASH", "Energy", 1, 2921.0, "RELIANCE.BO", 0.015),
    WatchlistItem("NIFTY26DECFUT", "NSE", "FNO", "Index Futures", 75, 24650.0, "^NSEI", 0.011),
    WatchlistItem("BANKNIFTY26DECFUT", "NSE", "FNO", "Index Futures", 30, 52400.0, "^NSEBANK", 0.014),
    WatchlistItem("GOLDM26DECFUT", "MCX", "COMMODITY", "Bullion", 10, 77800.0, "GC=F", 0.010),
    WatchlistItem("CRUDEOIL26DECFUT", "MCX", "COMMODITY", "Energy", 100, 5940.0, "CL=F", 0.024),
]

WATCHLIST_MAP: Dict[str, WatchlistItem] = {
    f"{item.exchange}:{item.symbol}": item for item in DEFAULT_WATCHLIST
}


def get_instrument_key(symbol: str, exchange: str = "NSE") -> str:
    return f"{exchange.upper()}:{symbol.upper()}"


def lookup_instrument(symbol: str, exchange: str = "NSE") -> WatchlistItem:
    key = get_instrument_key(symbol, exchange)
    if key in WATCHLIST_MAP:
        return WATCHLIST_MAP[key]
    return WatchlistItem(
        symbol=symbol.upper(),
        exchange=exchange.upper(),
        segment="COMMODITY" if exchange.upper() == "MCX" else ("FNO" if "FUT" in symbol.upper() or "CE" in symbol.upper() or "PE" in symbol.upper() else "CASH"),
        sector="Custom",
        lot_size=1,
        base_price=1000.0,
        yahoo_symbol=f"{symbol.upper()}.NS" if exchange.upper() == "NSE" else (f"{symbol.upper()}.BO" if exchange.upper() == "BSE" else ""),
        volatility=0.018,
    )


@dataclass
class AppConfig:
    groww_api_key: str = field(default_factory=lambda: os.getenv("GROWW_API_KEY", ""))
    groww_api_secret: str = field(default_factory=lambda: os.getenv("GROWW_API_SECRET", ""))
    groww_auth_token: str = field(default_factory=lambda: os.getenv("GROWW_AUTH_TOKEN", ""))
    groww_totp_secret: str = field(default_factory=lambda: os.getenv("GROWW_TOTP_SECRET", ""))

    trading_mode: str = field(default_factory=lambda: os.getenv("TRADING_MODE", "paper").lower())
    live_trading_confirmed: bool = field(default_factory=lambda: _env_bool("LIVE_TRADING_CONFIRMED", False))
    data_provider: str = field(default_factory=lambda: os.getenv("DATA_PROVIDER", "auto").lower())

    host: str = field(default_factory=lambda: os.getenv("APP_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("APP_PORT", 8765))

    initial_capital: float = field(default_factory=lambda: _env_float("INITIAL_CAPITAL", 500000.0))
    max_capital_per_trade: float = field(default_factory=lambda: _env_float("MAX_CAPITAL_PER_TRADE", 50000.0))
    max_open_positions: int = field(default_factory=lambda: _env_int("MAX_OPEN_POSITIONS", 5))
    max_daily_loss: float = field(default_factory=lambda: _env_float("MAX_DAILY_LOSS", 10000.0))
    max_daily_loss_pct: float = field(default_factory=lambda: _env_float("MAX_DAILY_LOSS_PCT", 2.0))
    max_order_value: float = field(default_factory=lambda: _env_float("MAX_ORDER_VALUE", 100000.0))
    max_trades_per_day: int = field(default_factory=lambda: _env_int("MAX_TRADES_PER_DAY", 20))
    require_stop_loss: bool = field(default_factory=lambda: _env_bool("REQUIRE_STOP_LOSS", True))
    intraday_square_off_time: str = field(default_factory=lambda: os.getenv("INTRADAY_SQUARE_OFF_TIME", "15:15"))
    allowed_segments: List[str] = field(default_factory=lambda: ["CASH", "FNO", "COMMODITY"])

    db_path: Path = field(default_factory=lambda: DATA_DIR / "trading_state.db")

    @property
    def is_live_allowed(self) -> bool:
        return (
            self.trading_mode == "live"
            and self.live_trading_confirmed
            and bool(self.groww_auth_token)
        )


CONFIG = AppConfig()
