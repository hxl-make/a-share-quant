"""Issue #19 的三项个股实验。价格与历史成交均价对齐至信号日的同一尺度。"""

from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP

from aquant.models import OrderIntent, Side
from aquant.strategies.base import register_strategy
from aquant.strategies.ma_cross import MaCrossStrategy, _mean_decimal

HALF = Decimal("0.50")
TRIGGERS = ("golden", "extra", "both")


@dataclass(frozen=True)
class Observation:
    valid_window: int
    close_t: Decimal
    c4: Decimal
    c3: Decimal
    c2: Decimal
    c1: Decimal
    amount: Decimal
    prev_amount: Decimal
    high20: Decimal | None = None
    avg_amount: Decimal | None = None
    overhead_amount: Decimal | None = None
    total_amount: Decimal | None = None
    overhead: Decimal | None = None

    def extra(self, name):
        if not self.valid_window:
            return False
        if name == "ma_anchor_break":
            return self.close_t > self.high20 and self.amount > self.avg_amount
        if name == "ma_panic_reclaim":
            return (self.c4 > self.c3 > self.c2 > self.c1 and self.prev_amount > self.avg_amount
                    and self.close_t > self.c2)
        return False

    def weight(self, name):
        if name != "ma_cost_weight" or not self.valid_window:
            return HALF
        # 对最终预算比例一次舍入。先在金额尺度组合分子，避免中途舍入 H。
        budget = (Decimal("0.75") * self.total_amount - HALF * self.overhead_amount) / self.total_amount
        return budget.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def describe(self, name):
        if not self.valid_window:
            return "21 日窗口含停牌、ST 或缺少有效价量，沿用原规则"
        if name == "ma_anchor_break":
            return (f"收盘 {self.close_t:.4f}，前 20 日最高收盘 {self.high20:.4f}，"
                    f"当日成交额 {self.amount:.2f} 元，前 20 日均额 {self.avg_amount:.2f} 元")
        if name == "ma_panic_reclaim":
            prices = " → ".join(f"{p:.4f}" for p in (self.c4, self.c3, self.c2, self.c1, self.close_t))
            return (f"最近五日可比收盘 {prices}，昨日成交额 {self.prev_amount:.2f} 元，"
                    f"前 20 日均额 {self.avg_amount:.2f} 元")
        return (f"收盘 {self.close_t:.4f}，上方成交额 {self.overhead_amount:.2f} 元 / "
                f"前 20 日总额 {self.total_amount:.2f} 元，H={self.overhead:.4%}")


def observe(view):
    """只在有 21 个交易日时调用。上方成交按日均价严格大于今收判断。"""
    prices = view.aligned_closes[-21:]
    bars = view.raw_bars[-21:]
    factors = view.cum_factors[-21:]
    if min(len(prices), len(bars), len(factors)) < 21:
        raise ValueError("行为指标需要 21 个交易日。")
    common = dict(close_t=prices[-1], c4=prices[-5], c3=prices[-4], c2=prices[-3], c1=prices[-2],
                  amount=bars[-1].amount, prev_amount=bars[-2].amount)
    if any(b.is_suspended or b.is_st or p <= 0 or b.volume <= 0 or b.amount <= 0 or f <= 0
           for b, p, f in zip(bars, prices, factors, strict=True)):
        return Observation(valid_window=0, **common)
    total = sum(b.amount for b in bars[:-1])
    above = sum((b.amount for b, f in zip(bars[:-1], factors[:-1], strict=True)
                 if b.amount * f > prices[-1] * b.volume * factors[-1]), Decimal(0))
    return Observation(valid_window=1, high20=max(prices[:-1]), avg_amount=total / 20,
                       overhead_amount=above, total_amount=total, overhead=above / total, **common)


def trigger_for(name, observation, golden):
    if observation.extra(name):
        return "both" if golden else "extra"
    if not golden:
        raise ValueError("买入意图没有对应触发条件。")
    return "golden"


def golden_at_close(view):
    prices = view.aligned_closes
    return (len(prices) >= 21 and _mean_decimal(prices[-6:-1]) <= _mean_decimal(prices[-21:-1])
            and _mean_decimal(prices[-5:]) > _mean_decimal(prices[-20:]))


class _BehaviorEntry(MaCrossStrategy):
    def __init__(self):
        super().__init__()

    def params(self):
        return {**super().params(), "entry_rule": self.name, "registration": 7657672119}

    def on_close(self, view, portfolio):
        original = super().on_close(view, portfolio)
        if portfolio.has_position or len(view.aligned_closes) < 21:
            return original
        if not original and self.name == "ma_cost_weight":
            return []
        point = observe(view)
        extra = point.extra(self.name)
        if not original and not extra:
            return []
        weight = point.weight(self.name)
        if original:
            buy, = original
            reason = buy.reason + ("，补充条件同时成立" if extra else "")
        else:
            buy = OrderIntent(symbol=view.symbol, signal_date=view.as_of, side=Side.BUY)
            reason = "前高突破" if self.name == "ma_anchor_break" else "连续三跌后收复"
        reason += f"，{point.describe(self.name)}，首次预算 {weight:.2%}"
        return [replace(buy, reason=reason, target_weight=weight)]


@register_strategy
class AnchorBreak(_BehaviorEntry):
    name = "ma_anchor_break"


@register_strategy
class CostWeight(_BehaviorEntry):
    name = "ma_cost_weight"


@register_strategy
class PanicReclaim(_BehaviorEntry):
    name = "ma_panic_reclaim"
