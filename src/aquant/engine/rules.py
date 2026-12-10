"""A 股沪深主板交易规则：板块/状态护栏、除权参考价、涨跌停边界、滑点截断、手数与零股规则。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from aquant.config import (
    DataIntegrityError,
    MAINBOARD_LOT_SIZE,
    TICK_SIZE,
    UnsupportedScopeError,
    calculate_fees,
    round_money,
    round_price,
    validate_fee_schedule_date,
)
from aquant.models import CorporateAction, DailyBar, SecurityInfo, Side

MAINBOARD_LIMIT_PCT = Decimal("0.10")
IPO_NO_LIMIT_TRADING_DAYS = 5  # 注册制主板新股上市前 5 个交易日无涨跌幅限制


def validate_bar_scope(
    bar: DailyBar,
    security_info: Optional[SecurityInfo],
    trading_days_since_ipo: Optional[int] = None,
) -> None:
    """检查单日行情是否处于 v0.1 已验收的普通主板规则覆盖范围内。"""
    validate_fee_schedule_date(bar.trade_date, symbol=bar.symbol)

    if bar.is_st:
        raise UnsupportedScopeError(
            bar.symbol,
            bar.trade_date,
            "标的当日处于 ST / 风险警示状态（历史涨跌幅存在 5%→10% 规则变更，v0.1 暂不覆盖）。",
        )

    if security_info is not None:
        if security_info.ipo_date is not None:
            if bar.trade_date < security_info.ipo_date:
                raise DataIntegrityError(
                    bar.symbol,
                    bar.trade_date,
                    f"行情日期早于上市日期 ({security_info.ipo_date.isoformat()})。",
                )
            if trading_days_since_ipo is not None and trading_days_since_ipo < IPO_NO_LIMIT_TRADING_DAYS:
                raise UnsupportedScopeError(
                    bar.symbol,
                    bar.trade_date,
                    f"处于新股上市初期前 {IPO_NO_LIMIT_TRADING_DAYS} 个交易日（上市日 {security_info.ipo_date.isoformat()}），无常规涨跌幅限制，v0.1 暂不覆盖。",
                )
            elif trading_days_since_ipo is None and (bar.trade_date - security_info.ipo_date).days <= 20:
                raise UnsupportedScopeError(
                    bar.symbol,
                    bar.trade_date,
                    f"可能处于新股上市初期特殊交易日（上市日 {security_info.ipo_date.isoformat()}），v0.1 暂不覆盖。",
                )

        if security_info.out_date is not None and bar.trade_date > security_info.out_date:
            raise UnsupportedScopeError(
                bar.symbol,
                bar.trade_date,
                f"行情日期晚于退市日期 ({security_info.out_date.isoformat()})。",
            )

    if not bar.is_suspended:
        if bar.open <= 0 or bar.high <= 0 or bar.low <= 0 or bar.close <= 0:
            raise DataIntegrityError(
                bar.symbol,
                bar.trade_date,
                f"非停牌日 OHLC 出现非正价格: O={bar.open}, H={bar.high}, L={bar.low}, C={bar.close}",
            )
        if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close, bar.high):
            raise DataIntegrityError(
                bar.symbol,
                bar.trade_date,
                f"OHLC 价格高低关系冲突: O={bar.open}, H={bar.high}, L={bar.low}, C={bar.close}",
            )


def validate_corporate_action(
    action: CorporateAction,
    prev_close: Optional[Decimal],
) -> None:
    """校验公司行为是否在 v0.1 支持范围内、除权参考价可确认且关键权益日期完整。"""
    if action.action_type != "DIVIDEND_OR_SPLIT" or action.allotment_ratio > 0:
        raise UnsupportedScopeError(
            action.symbol,
            action.ex_date,
            f"v0.1 暂不支持该类型公司行为（type={action.action_type}, allotment_ratio={action.allotment_ratio}）。",
        )
    if action.cash_div_per_share < 0 or action.bonus_ratio < 0 or action.transfer_ratio < 0:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            "公司行为参数出现负值。",
        )
    if action.ex_ref_price is not None and action.ex_ref_price <= 0:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            f"除权参考价无效: {action.ex_ref_price}",
        )
    if action.price_factor is not None and action.price_factor <= 0:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            f"除权连续价格因子无效: {action.price_factor}",
        )

    # 先校验交易所除权参考价是否可确认（缺失参考价且无前收时按超出覆盖范围拦截）
    if action.ex_ref_price is None:
        if prev_close is None or prev_close <= 0:
            raise UnsupportedScopeError(
                action.symbol,
                action.ex_date,
                "除权除息日缺少前收盘价，无法确认交易所除权参考价与涨跌停边界。",
            )
        if action.price_factor is None and prev_close <= action.cash_div_per_share:
            raise DataIntegrityError(
                action.symbol,
                action.ex_date,
                f"每股现金分红 ({action.cash_div_per_share}) 大于等于前收盘价 ({prev_close})，无法确认除权参考价。",
            )

    # 再校验与该事件相关的关键权益日期：缺失时严禁回填为除息日，必须阻止正式账本
    has_cash = action.cash_div_per_share > 0
    has_shares = (action.bonus_ratio + action.transfer_ratio) > 0
    if (has_cash or has_shares) and action.record_date is None:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            "分红送转事件缺少股权登记日（record_date），无法确认权益归属，阻止正式账本运行。",
        )
    if has_cash and action.pay_date is None:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            "现金分红缺少派息到账日（pay_date），禁止假定除息日即到账，阻止正式账本运行。",
        )
    if has_shares and action.share_listing_date is None:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            "送转股缺少新增股份上市流通日（share_listing_date），禁止假定除权日即可卖，阻止正式账本运行。",
        )
    if action.pay_date is not None and action.pay_date < action.ex_date:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            f"派息到账日 ({action.pay_date.isoformat()}) 早于除息日 ({action.ex_date.isoformat()})。",
        )
    if action.share_listing_date is not None and action.share_listing_date < action.ex_date:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            f"新增股份上市日 ({action.share_listing_date.isoformat()}) 早于除权日 ({action.ex_date.isoformat()})。",
        )


def compute_ex_ref_price(prev_close: Optional[Decimal], action: CorporateAction) -> Decimal:
    """按沪深交易所口径确定除权（息）参考价格（优先使用已核实参考价/因子，四舍五入至 0.01 元）。"""
    validate_corporate_action(action, prev_close)
    if action.ex_ref_price is not None:
        return round_price(action.ex_ref_price)
    assert prev_close is not None
    if action.price_factor is not None:
        return round_price(prev_close / action.price_factor)
    denom = Decimal("1") + action.bonus_ratio + action.transfer_ratio
    raw_ref = (prev_close - action.cash_div_per_share) / denom
    return round_price(raw_ref)


def compute_price_limits(
    symbol: str,
    trade_date: date,
    prev_close: Optional[Decimal],
    ex_action: Optional[CorporateAction] = None,
    limit_pct: Decimal = MAINBOARD_LIMIT_PCT,
) -> tuple[Decimal, Decimal]:
    """计算当日合法涨跌停价格区间 [limit_down, limit_up]（精确到分）。"""
    if ex_action is not None:
        ref_price = compute_ex_ref_price(prev_close, ex_action)
    else:
        if prev_close is None or prev_close <= 0:
            raise UnsupportedScopeError(
                symbol,
                trade_date,
                "缺少前收盘价（preclose），无法确认当日涨跌停边界。",
            )
        ref_price = round_price(prev_close)

    limit_up = round_price(ref_price * (Decimal("1") + limit_pct))
    limit_down = round_price(ref_price * (Decimal("1") - limit_pct))
    return limit_down, limit_up


def evaluate_open_execution(
    bar: DailyBar,
    side: Side,
    limit_down: Decimal,
    limit_up: Decimal,
    slippage_ticks: int = 1,
) -> tuple[Optional[Decimal], Optional[tuple[str, str]]]:
    """按开盘已知信息检查停牌与开盘封板；通过后再施加不利滑点并截断至 [limit_down, limit_up]。

    严格仅使用开盘前/开盘时可见的状态（is_suspended 与 open），
    绝不读取当日 high / low / close / 全天成交量来反推停牌或是否开板。
    """
    if bar.is_suspended:
        return None, ("SUSPENDED", "当日停牌，无法在开盘撮合成交。")
    if bar.open <= 0:
        return None, ("INVALID_OPEN_PRICE", f"开盘价异常 ({bar.open})，无法撮合成交。")

    if side == Side.BUY and bar.open >= limit_up:
        return None, (
            "LIMIT_UP_OPEN",
            f"开盘价 {bar.open:.2f} 触及或等于涨停价 {limit_up:.2f}，保守模型买单拒单。",
        )

    if side == Side.SELL and bar.open <= limit_down:
        return None, (
            "LIMIT_DOWN_OPEN",
            f"开盘价 {bar.open:.2f} 触及或等于跌停价 {limit_down:.2f}，保守模型卖单拒单。",
        )

    slip = Decimal(max(0, slippage_ticks)) * TICK_SIZE
    if side == Side.BUY:
        raw_fill = bar.open + slip
        clamped = min(max(raw_fill, limit_down), limit_up)
    else:
        raw_fill = bar.open - slip
        clamped = max(min(raw_fill, limit_up), limit_down)

    return round_price(clamped), None


def size_buy_quantity(
    budget: Decimal,
    available_cash: Decimal,
    fill_price: Decimal,
    trade_date: date,
    exchange: str,
    commission_rate: Decimal,
    min_commission: Decimal,
    symbol: Optional[str] = None,
) -> int:
    """按主板 100 股一手向下取整，且保证成交金额 + 买方费用不超过可用现金。"""
    if fill_price <= 0 or available_cash <= 0 or budget <= 0:
        return 0

    effective_budget = min(budget, available_cash)
    lot_cost = fill_price * Decimal(MAINBOARD_LOT_SIZE)
    lots = int(effective_budget // lot_cost)
    qty = lots * MAINBOARD_LOT_SIZE

    while qty >= MAINBOARD_LOT_SIZE:
        amount = round_money(Decimal(qty) * fill_price)
        fee = calculate_fees(
            amount=amount,
            side=Side.BUY,
            trade_date=trade_date,
            exchange=exchange,
            commission_rate=commission_rate,
            min_commission=min_commission,
            symbol=symbol,
        )
        if amount + fee.total_fee <= available_cash:
            return qty
        qty -= MAINBOARD_LOT_SIZE

    return 0


def resolve_sell_quantity(
    requested_qty: Optional[int],
    sell_all: bool,
    sellable_shares: int,
) -> tuple[int, Optional[tuple[str, str]]]:
    """根据 T+1 可卖股数与沪深主板零股规则确定实际可卖股数。"""
    if sellable_shares <= 0:
        return 0, ("T_PLUS_1_LOCKED", "当日可卖股数为 0（受 T+1 或送转股未上市限制）。")

    if sell_all:
        return sellable_shares, None

    if requested_qty is None or requested_qty <= 0:
        return 0, ("INVALID_SELL_QTY", f"卖出委托股数无效: {requested_qty}")

    if requested_qty > sellable_shares:
        return 0, (
            "INSUFFICIENT_SELLABLE",
            f"委托卖出 {requested_qty} 股超过当日可卖股数 {sellable_shares} 股。",
        )

    odd_tail = sellable_shares % MAINBOARD_LOT_SIZE

    # 主板零股规则：可卖不足 100 股时必须一次性全额申报卖出
    if sellable_shares < MAINBOARD_LOT_SIZE:
        if requested_qty != sellable_shares:
            return 0, (
                "ODD_LOT_MUST_SELL_ALL",
                f"当前可卖零股为 {sellable_shares} 股，主板规则要求零股必须一次性全部卖出（委托 {requested_qty} 股被拒）。",
            )
        return sellable_shares, None

    # 可卖 >= 100 股时：允许 100 股整数倍，或整笔带走全部尾数零股（余股为 100 股整数倍），禁止拆分尾数零股
    if (
        requested_qty % MAINBOARD_LOT_SIZE != 0
        and (sellable_shares - requested_qty) % MAINBOARD_LOT_SIZE != 0
    ):
        tail_hint = (
            f"或整笔带走全部 {odd_tail} 股零股尾数"
            if odd_tail > 0
            else ""
        )
        return 0, (
            "INVALID_SELL_LOT_SIZE",
            f"部分卖出须为 100 股整数倍{tail_hint}，不可拆分零股尾数（委托 {requested_qty} 股，可卖 {sellable_shares} 股）。",
        )

    return requested_qty, None
