"""Point-in-Time（无前视偏差）连续价格构造与信号日窗口对齐模块。

规则（依据 Issue #1 / #2 评审共识）：
1. 禁止使用以“今天”为锚点的全量前复权历史价直接计算信号。
2. 在交易日 T，仅使用原始行情及截至 T（ex_date <= T）已知、已生效的单次公司行为，
   构造固定起点连续价格指数 continuous_closes[0..T]。
3. 展示或计算信号日局部对齐价 aligned_closes[0..T] 时，将整个历史窗口
   continuous_closes[0..T] 乘以同一个正数 1 / F(T)，使 T 日末端价等于当日原始价；
   绝不逐日拼接各窗口末端值。
4. 入场成交价与止损比较价同步转换到同一尺度（entry_cont / F(T)）。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional, Sequence

from aquant.config import DataIntegrityError, UnsupportedScopeError
from aquant.engine.rules import compute_ex_ref_price
from aquant.models import CorporateAction, DailyBar

ONE = Decimal("1")


def compute_step_factor(prev_raw_close: Decimal, action: CorporateAction) -> Decimal:
    """计算单次已生效公司行为（除权除息）的向后连续乘数 f(d)。

    优先级：
    1) 已核实的单次除权价格因子 action.price_factor（如交易所折算口径/后复权因子步进比）；
    2) 已核实的交易所除权参考价 action.ex_ref_price（prev_raw_close / ex_ref_price）；
    3) 无前两项时按标准公式 (C_prev * (1 + bonus + transfer)) / (C_prev - cash_div) 计算。
    """
    if action.action_type != "DIVIDEND_OR_SPLIT" or action.allotment_ratio > 0:
        raise UnsupportedScopeError(
            action.symbol,
            action.ex_date,
            f"v0.1 暂不支持此类公司行为（type={action.action_type}, allotment_ratio={action.allotment_ratio}）。",
        )
    if action.price_factor is not None:
        if action.price_factor <= 0:
            raise DataIntegrityError(
                action.symbol,
                action.ex_date,
                f"除权连续价格因子无效（price_factor={action.price_factor}）。",
            )
        return action.price_factor

    if prev_raw_close <= 0:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            f"除权前一日收盘价异常（prev_raw_close={prev_raw_close}），无法计算连续因子。",
        )

    if action.ex_ref_price is not None:
        if action.ex_ref_price <= 0:
            raise DataIntegrityError(
                action.symbol,
                action.ex_date,
                f"除权参考价无效（ex_ref_price={action.ex_ref_price}），无法计算连续因子。",
            )
        return prev_raw_close / action.ex_ref_price

    denom_price = prev_raw_close - action.cash_div_per_share
    share_mult = ONE + action.bonus_ratio + action.transfer_ratio
    if denom_price <= 0 or share_mult <= 0:
        raise DataIntegrityError(
            action.symbol,
            action.ex_date,
            f"公司行为参数异常（prev_close={prev_raw_close}, cash_div={action.cash_div_per_share}, "
            f"bonus={action.bonus_ratio}, transfer={action.transfer_ratio}）。",
        )
    return (prev_raw_close * share_mult) / denom_price


def build_pit_price_series(
    raw_bars: Sequence[DailyBar],
    corp_actions: Sequence[CorporateAction],
    as_of: date,
) -> tuple[tuple[Decimal, ...], tuple[Decimal, ...], tuple[Decimal, ...]]:
    """构造截至信号日 as_of 的 Point-in-Time 价格序列（严格排除所有 > as_of 的行情与事件）。

    返回:
        (continuous_closes, aligned_closes, cum_factors)
        - continuous_closes: 固定起点连续价格指数（各日 raw_close * F(t)）
        - aligned_closes: 将整个历史窗口乘以 1 / F(as_of) 对齐至信号日原始价的局部序列
        - cum_factors: 各交易日累积连续乘数 F(t)
    """
    visible_bars = [b for b in raw_bars if b.trade_date <= as_of]
    if not visible_bars:
        return (), (), ()

    # 严格过滤：仅纳入 ex_date <= as_of 的已生效公司行为，按 ex_date 升序排列
    visible_actions = sorted(
        (a for a in corp_actions if a.ex_date <= as_of),
        key=lambda a: a.ex_date,
    )

    cum_factors: list[Decimal] = []
    continuous_closes: list[Decimal] = []
    current_factor = ONE
    action_idx = 0
    first_date = visible_bars[0].trade_date
    last_valid_close: Optional[Decimal] = None

    # 跳过早于或等于窗口首日的事件（窗口首日之前没有更早 K 线需要缩放）
    while action_idx < len(visible_actions) and visible_actions[action_idx].ex_date <= first_date:
        action_idx += 1

    for i, bar in enumerate(visible_bars):
        ref_close_cursor = last_valid_close if last_valid_close is not None else bar.preclose
        if i > 0:
            prev_bar = visible_bars[i - 1]
            while (
                action_idx < len(visible_actions)
                and visible_actions[action_idx].ex_date <= bar.trade_date
            ):
                act = visible_actions[action_idx]
                if act.ex_date > prev_bar.trade_date:
                    base_close = (
                        ref_close_cursor
                        if (ref_close_cursor is not None and ref_close_cursor > 0)
                        else prev_bar.close
                    )
                    current_factor = current_factor * compute_step_factor(base_close, act)
                    adjusted_ref = compute_ex_ref_price(base_close, act)
                    ref_close_cursor = adjusted_ref
                    if last_valid_close is not None or bar.is_suspended:
                        last_valid_close = adjusted_ref
                action_idx += 1

        mark_close = (
            bar.close
            if (not bar.is_suspended and bar.close > 0)
            else (last_valid_close if last_valid_close is not None else bar.close)
        )
        if not bar.is_suspended and bar.close > 0:
            last_valid_close = bar.close

        cum_factors.append(current_factor)
        continuous_closes.append(mark_close * current_factor)

    # 将整个窗口统一乘以正标量 1 / F(as_of)，使末端价格等于 as_of 日有效估值收盘价
    anchor_factor = cum_factors[-1]
    last_mark_close = continuous_closes[-1] / anchor_factor
    if not visible_bars[-1].is_suspended and visible_bars[-1].close > 0:
        last_mark_close = visible_bars[-1].close
    elif last_valid_close is not None:
        last_mark_close = last_valid_close
    aligned_closes = [
        (last_mark_close if i == len(continuous_closes) - 1 else c / anchor_factor)
        for i, c in enumerate(continuous_closes)
    ]

    return tuple(continuous_closes), tuple(aligned_closes), tuple(cum_factors)


def align_price_to_signal_day(
    entry_continuous_price: Decimal,
    signal_cum_factor: Decimal,
) -> Decimal:
    """将连续尺度下的入场价换算到信号日 T 的对齐价格尺度。"""
    if signal_cum_factor <= 0:
        raise ValueError(f"signal_cum_factor 必须为正数，当前为 {signal_cum_factor}")
    return entry_continuous_price / signal_cum_factor
