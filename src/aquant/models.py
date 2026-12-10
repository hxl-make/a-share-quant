"""核心领域数据模型（统一采用 Decimal 保证分厘级对账精度）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Any, Optional


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True)
class SecurityInfo:
    symbol: str
    name: str
    exchange: str  # "SH" | "SZ"
    security_type: str  # "STOCK" | "ETF" | "INDEX" | "OTHER"
    board: str  # "MAINBOARD" | "CHINEXT" | "STAR" | "BSE" | "OTHER"
    ipo_date: Optional[date] = None
    out_date: Optional[date] = None


@dataclass(frozen=True)
class DailyBar:
    symbol: str
    trade_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    preclose: Optional[Decimal]
    volume: int  # 单位：股（非手）
    amount: Decimal  # 单位：人民币元
    is_suspended: bool = False
    is_st: bool = False
    source: str = "baostock"


@dataclass(frozen=True)
class CorporateAction:
    symbol: str
    ex_date: date
    record_date: Optional[date] = None
    pay_date: Optional[date] = None
    share_listing_date: Optional[date] = None
    cash_div_per_share: Decimal = Decimal("0")
    bonus_ratio: Decimal = Decimal("0")
    transfer_ratio: Decimal = Decimal("0")
    allotment_ratio: Decimal = Decimal("0")
    allotment_price: Decimal = Decimal("0")
    ex_ref_price: Optional[Decimal] = None
    price_factor: Optional[Decimal] = None
    action_type: str = "DIVIDEND_OR_SPLIT"
    source: str = "baostock"


@dataclass(frozen=True)
class FeeBreakdown:
    commission: Decimal
    transfer_fee: Decimal
    stamp_tax: Decimal
    total_fee: Decimal
    commission_rate: Decimal
    transfer_fee_rate: Decimal
    stamp_tax_rate: Decimal


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: Side
    signal_date: date
    target_weight: Optional[Decimal] = None
    target_value: Optional[Decimal] = None
    quantity: Optional[int] = None
    sell_all: bool = False
    allow_shrink_to_cash: bool = True
    reason: str = ""


@dataclass(frozen=True)
class TradeRecord:
    trade_id: int
    symbol: str
    signal_date: date
    trade_date: date
    side: Side
    quantity: int
    raw_open_price: Decimal
    fill_price: Decimal
    amount: Decimal
    commission: Decimal
    transfer_fee: Decimal
    stamp_tax: Decimal
    total_fee: Decimal
    cash_after: Decimal
    position_after: int
    reason: str = ""


@dataclass(frozen=True)
class ClosedTradeRecord:
    symbol: str
    entry_date: date
    exit_date: date
    quantity: int
    entry_cost_total: Decimal
    exit_proceeds_net: Decimal
    net_pnl: Decimal
    net_return: Decimal
    dividend_income: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class RejectRecord:
    symbol: str
    signal_date: date
    trade_date: date
    side: Side
    requested_qty: Optional[int]
    reason_code: str
    reason_detail: str


@dataclass
class DividendEventRecord:
    symbol: str
    record_date: date
    ex_date: date
    pay_date: Optional[date]
    shares_entitled: int
    cash_div_per_share: Decimal
    gross_cash_amount: Decimal
    bonus_shares: int = 0
    settled: bool = False
    settled_date: Optional[date] = None


@dataclass(frozen=True)
class DailyEquityRecord:
    trade_date: date
    cash: Decimal
    receivable_dividend: Decimal
    market_value: Decimal
    equity: Decimal
    shares_total: int
    shares_sellable: int
    close_price: Decimal
    is_suspended: bool = False


@dataclass
class PositionLot:
    symbol: str
    shares: int
    acquired_date: date
    unlock_date: date
    raw_entry_price: Decimal
    entry_cum_factor: Decimal
    cost_basis_total: Decimal
    entitled_dividend_total: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class PortfolioView:
    trade_date: date
    cash: Decimal
    receivable_dividend: Decimal
    equity: Decimal
    shares_total: int
    shares_sellable: int
    has_position: bool
    has_pending_exit: bool
    entry_price_aligned: Optional[Decimal]
    entry_price_continuous: Optional[Decimal]
    holding_trading_days: int


@dataclass(frozen=True)
class StrategyMarketView:
    symbol: str
    as_of: date
    dates: tuple[date, ...]
    raw_bars: tuple[DailyBar, ...]
    continuous_closes: tuple[Decimal, ...]
    aligned_closes: tuple[Decimal, ...]
    cum_factors: tuple[Decimal, ...]
    current_bar: DailyBar
    current_aligned_close: Decimal
    current_continuous_close: Decimal


@dataclass(frozen=True)
class BacktestConfig:
    symbol: str
    start_date: date
    end_date: date
    initial_cash: Decimal = Decimal("100000.00")
    slippage_ticks: int = 1
    commission_rate: Decimal = Decimal("0.0003")
    min_commission: Decimal = Decimal("5.00")
    regulatory_fees_included: bool = True
    risk_free_rate_annual: Decimal = Decimal("0.0")
    annualization_days: int = 252
    snapshot_id: str = ""
    data_source: str = ""
    data_updated_at: str = ""
    data_cutoff_date: Optional[date] = None
    degraded_warnings: tuple[str, ...] = ()


@dataclass
class BacktestResult:
    config: BacktestConfig
    strategy_name: str
    strategy_params: dict[str, Any]
    engine_version: str
    daily_equity: list[DailyEquityRecord]
    trades: list[TradeRecord]
    closed_trades: list[ClosedTradeRecord]
    rejections: list[RejectRecord]
    dividends: list[DividendEventRecord]
    final_cash: Decimal
    final_receivable_dividend: Decimal
    final_shares: int
    final_equity: Decimal
    metrics: dict[str, Any] = field(default_factory=dict)
