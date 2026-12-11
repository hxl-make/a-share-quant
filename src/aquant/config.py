"""配置、异常、证券代码标准化、沪深主板白名单与按成交日生效的费率表。"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional

from aquant.models import FeeBreakdown, SecurityInfo, Side

TICK_SIZE = Decimal("0.01")
MONEY_QUANT = Decimal("0.01")
MAINBOARD_LOT_SIZE = 100

# 历史费率调整生效日（按成交日查表）
# 2015-08-01 起，中国结算将沪深 A 股过户费统一调整为按成交金额 0.002%（双向）收取；
# 印花税自 2008-09-19 起为卖方单边 0.1%，2023-08-28 起减半至 0.05%。
# 更早历史存在按面值/差异化经手费口径，v0.1 明确仅覆盖 2015-08-01 及之后交易日。
FEE_SCHEDULE_START_DATE = date(2015, 8, 1)
TRANSFER_FEE_UNIFIED_DATE = date(2022, 4, 29)  # 沪深 A 股过户费统一下调至双向 0.001%
STAMP_TAX_CUT_DATE = date(2023, 8, 28)  # 印花税仅卖方，由 0.1% 下调至 0.05%

# 沪深主板普通 A 股前缀白名单（初筛，正式运行须结合 SecurityInfo 联合判断）
SH_MAINBOARD_PREFIXES = ("600", "601", "603", "605")
SZ_MAINBOARD_PREFIXES = ("000", "001", "002", "003")

DEFAULT_DEMO_SYMBOL = "600000.SH"
DEFAULT_DEMO_START = date(2023, 11, 1)
DEFAULT_DEMO_END = date(2024, 3, 29)
DEFAULT_INITIAL_CASH = Decimal("100000.00")


class AquantError(Exception):
    """aquant 基础异常。"""


class TransientSourceError(AquantError, RuntimeError):
    """数据源短暂网络、登录或超时错误（允许有界重试，隔离记为 failed_network）。"""


class SourceRateLimitError(AquantError, RuntimeError):
    """数据源触发限频/封禁（HTTP 403/429 等），应立即暂停联网并保留 pending 待恢复。"""


class UnsupportedScopeError(AquantError):
    """标的或交易日超出 v0.1 已验收规则覆盖范围时抛出。"""

    def __init__(self, symbol: str, trade_date: Optional[date], reason: str) -> None:
        self.symbol = symbol
        self.trade_date = trade_date
        self.reason = reason
        date_str = trade_date.isoformat() if trade_date else "N/A"
        super().__init__(f"[{symbol} @ {date_str}] 超出 v0.1 规则覆盖范围: {reason}")


class DataIntegrityError(AquantError):
    """行情、日历或公司行为数据不完整或冲突时抛出。"""

    def __init__(self, symbol: str, trade_date: Optional[date], reason: str) -> None:
        self.symbol = symbol
        self.trade_date = trade_date
        self.reason = reason
        date_str = trade_date.isoformat() if trade_date else "N/A"
        super().__init__(f"[{symbol} @ {date_str}] 数据完整性校验失败: {reason}")


def round_price(value: Decimal) -> Decimal:
    """按 A 股最小报价单位 0.01 元四舍五入（ROUND_HALF_UP）。"""
    return value.quantize(TICK_SIZE, rounding=ROUND_HALF_UP)


def round_money(value: Decimal) -> Decimal:
    """按人民币分（0.01 元）四舍五入（ROUND_HALF_UP）。"""
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def normalize_symbol(raw_symbol: str) -> str:
    """将常见代码格式（如 sh.600000 / 600000.SH / sz000001 / 600000）标准化为 XXXXXX.SH / XXXXXX.SZ。"""
    s = raw_symbol.strip().upper()
    # 格式 1: 600000.SH / 000001.SZ
    m = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", s)
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    # 格式 2: SH.600000 / SH600000 / SZ.000001
    m = re.fullmatch(r"(SH|SZ|BJ)\.?(\d{6})", s)
    if m:
        return f"{m.group(2)}.{m.group(1)}"
    # 格式 3: 纯 6 位数字（仅按明确主板前缀推断，避免歧义）
    m = re.fullmatch(r"(\d{6})", s)
    if m:
        code = m.group(1)
        if code.startswith(SH_MAINBOARD_PREFIXES):
            return f"{code}.SH"
        if code.startswith(SZ_MAINBOARD_PREFIXES):
            return f"{code}.SZ"
        raise UnsupportedScopeError(
            raw_symbol,
            None,
            "无法从纯 6 位代码确认沪深主板交易所，且非沪深主板常见前缀，请使用如 600000.SH / 000001.SZ 格式。",
        )
    raise UnsupportedScopeError(
        raw_symbol,
        None,
        f"不支持的证券代码格式: {raw_symbol!r}，请使用 600000.SH 或 000001.SZ 格式。",
    )


def to_baostock_code(canonical_symbol: str) -> str:
    """600000.SH -> sh.600000"""
    sym = normalize_symbol(canonical_symbol)
    code, ex = sym.split(".")
    return f"{ex.lower()}.{code}"


def to_tencent_code(canonical_symbol: str) -> str:
    """600000.SH -> sh600000"""
    sym = normalize_symbol(canonical_symbol)
    code, ex = sym.split(".")
    return f"{ex.lower()}{code}"


def classify_symbol_prefix(canonical_symbol: str) -> tuple[str, str]:
    """按代码前缀做初筛，返回 (exchange, inferred_board)。"""
    sym = normalize_symbol(canonical_symbol)
    code, ex = sym.split(".")
    if ex == "SH":
        if code.startswith(SH_MAINBOARD_PREFIXES):
            return ex, "MAINBOARD"
        if code.startswith(("688", "689")):
            return ex, "STAR"
        return ex, "OTHER"
    if ex == "SZ":
        if code.startswith(SZ_MAINBOARD_PREFIXES):
            return ex, "MAINBOARD"
        if code.startswith(("300", "301")):
            return ex, "CHINEXT"
        return ex, "OTHER"
    if ex == "BJ":
        return ex, "BSE"
    return ex, "OTHER"


def validate_v01_security_scope(
    canonical_symbol: str,
    security_info: Optional[SecurityInfo] = None,
    trade_date: Optional[date] = None,
) -> None:
    """联合检查交易所、代码前缀、证券类型与板块，仅放行沪深主板普通 A 股。"""
    sym = normalize_symbol(canonical_symbol)
    ex, inferred_board = classify_symbol_prefix(sym)

    if ex not in ("SH", "SZ") or inferred_board != "MAINBOARD":
        raise UnsupportedScopeError(
            sym,
            trade_date,
            f"v0.1 仅支持沪深主板普通 A 股（600/601/603/605.SH, 000/001/002/003.SZ），当前识别为 {ex}/{inferred_board}。",
        )

    if security_info is not None:
        info_sym = normalize_symbol(security_info.symbol)
        if info_sym != sym:
            raise UnsupportedScopeError(
                sym,
                trade_date,
                f"证券元数据标的 ({info_sym}) 与请求标的 ({sym}) 不一致。",
            )
        if security_info.exchange != ex:
            raise UnsupportedScopeError(
                sym,
                trade_date,
                f"证券元数据交易所 ({security_info.exchange}) 与代码交易所 ({ex}) 不一致。",
            )
        if security_info.security_type != "STOCK":
            raise UnsupportedScopeError(
                sym,
                trade_date,
                f"v0.1 仅支持普通股票（STOCK），当前证券类型为 {security_info.security_type}。",
            )
        if security_info.board != "MAINBOARD":
            raise UnsupportedScopeError(
                sym,
                trade_date,
                f"v0.1 仅支持沪深主板（MAINBOARD），当前板块为 {security_info.board}。",
            )
        if security_info.name and ("ST" in security_info.name.upper() or "退" in security_info.name):
            # 若当日 bar 显式标记 is_st=False 且在非 ST 历史区间由 bar 级别控制；若元数据当前就是 ST 且未提供逐日状态提示警告/拦截
            pass


def validate_fee_schedule_date(
    trade_date: date,
    symbol: Optional[str] = None,
    exchange: Optional[str] = None,
) -> None:
    """确认成交日处于 v0.1 已核实的历史费率生效区间（2015-08-01 及之后）。"""
    if trade_date < FEE_SCHEDULE_START_DATE:
        label = symbol or (f"EXCHANGE:{exchange}" if exchange else "UNKNOWN")
        raise UnsupportedScopeError(
            label,
            trade_date,
            f"交易日早于 v0.1 已核实历史费率起始日 {FEE_SCHEDULE_START_DATE.isoformat()}"
            "（2015-08-01 起沪深过户费统一按成交金额 0.002% 双向计收，更早历史费率规则暂未覆盖）。",
        )


def get_transfer_fee_rate(
    trade_date: date,
    exchange: str,
    symbol: Optional[str] = None,
) -> Decimal:
    """按成交日查表获取沪深 A 股过户费率（买卖双向适用）。"""
    validate_fee_schedule_date(trade_date, symbol=symbol, exchange=exchange)
    if exchange not in ("SH", "SZ"):
        raise UnsupportedScopeError(
            symbol or f"EXCHANGE:{exchange}",
            trade_date,
            f"v0.1 过户费表仅支持沪深交易所（SH/SZ），当前为 {exchange!r}。",
        )
    if trade_date >= TRANSFER_FEE_UNIFIED_DATE:
        return Decimal("0.00001")  # 2022-04-29 起：沪深统一 0.001%（十万分之一，双向）
    return Decimal("0.00002")  # 2015-08-01 ~ 2022-04-28：沪深统一 0.002%（十万分之二，双向）


def get_stamp_tax_rate(
    trade_date: date,
    side: Side,
    symbol: Optional[str] = None,
) -> Decimal:
    """按成交日查表获取印花税率（仅卖方征收）。"""
    validate_fee_schedule_date(trade_date, symbol=symbol)
    if side != Side.SELL:
        return Decimal("0")
    if trade_date >= STAMP_TAX_CUT_DATE:
        return Decimal("0.0005")  # 2023-08-28 起减半至 0.05%
    return Decimal("0.001")  # 2015-08-01 ~ 2023-08-27：卖方 0.1%


def calculate_fees(
    amount: Decimal,
    side: Side,
    trade_date: date,
    exchange: str,
    commission_rate: Decimal = Decimal("0.0003"),
    min_commission: Decimal = Decimal("5.00"),
    symbol: Optional[str] = None,
) -> FeeBreakdown:
    """按成交日查表计算分项费用（佣金、过户费、印花税），分项精确到分。"""
    validate_fee_schedule_date(trade_date, symbol=symbol, exchange=exchange)
    if amount <= 0:
        zero = Decimal("0.00")
        return FeeBreakdown(
            commission=zero,
            transfer_fee=zero,
            stamp_tax=zero,
            total_fee=zero,
            commission_rate=commission_rate,
            transfer_fee_rate=Decimal("0"),
            stamp_tax_rate=Decimal("0"),
        )

    raw_comm = round_money(amount * commission_rate)
    commission = max(round_money(min_commission), raw_comm)

    transfer_rate = get_transfer_fee_rate(trade_date, exchange, symbol=symbol)
    transfer_fee = round_money(amount * transfer_rate)

    stamp_rate = get_stamp_tax_rate(trade_date, side, symbol=symbol)
    stamp_tax = round_money(amount * stamp_rate)

    total_fee = round_money(commission + transfer_fee + stamp_tax)
    return FeeBreakdown(
        commission=commission,
        transfer_fee=transfer_fee,
        stamp_tax=stamp_tax,
        total_fee=total_fee,
        commission_rate=commission_rate,
        transfer_fee_rate=transfer_rate,
        stamp_tax_rate=stamp_rate,
    )
