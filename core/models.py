"""Shared dataclasses for market data, signals, orders, risk, and backtesting."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


@dataclass
class Candle:
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OrderRequest:
    trading_symbol: str
    quantity: int
    transaction_type: str  # BUY | SELL
    order_type: str = "MARKET"  # MARKET | LIMIT | SL | SL-M
    exchange: str = "NSE"  # NSE | BSE | MCX
    segment: str = "CASH"  # CASH | FNO | COMMODITY
    product: str = "MIS"  # CNC | MIS | NRML
    validity: str = "DAY"  # DAY | IOC
    price: float = 0.0
    trigger_price: float = 0.0
    stop_loss: Optional[float] = None
    target: Optional[float] = None
    order_reference_id: str = ""
    strategy: str = "manual"
    ltp: float = 0.0  # Used for risk checks on MARKET orders & paper fills

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TradeRecord:
    symbol: str
    exchange: str
    side: str  # LONG | SHORT
    entry_time: str
    exit_time: str
    entry_price: float
    exit_price: float
    quantity: int
    stop_loss: float
    target: float
    exit_reason: str  # STOP_LOSS | TARGET | SIGNAL | TRAILING_SL | EOD_SQUARE_OFF | END_OF_DATA
    gross_pnl: float
    charges: float
    net_pnl: float
    pnl_pct: float
    r_multiple: float
    bars_held: int

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BacktestResult:
    symbol: str
    exchange: str
    strategy: str
    timeframe: str
    sl_strategy: str
    initial_capital: float
    final_capital: float
    net_pnl: float
    return_pct: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    profit_factor: float
    max_drawdown_pct: float
    max_drawdown_inr: float
    sharpe_ratio: float
    expectancy: float
    avg_win: float
    avg_loss: float
    avg_r_multiple: float
    total_charges: float
    score: float
    equity_curve: List[Dict[str, Any]] = field(default_factory=list)
    trades: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
