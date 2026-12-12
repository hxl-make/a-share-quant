"""Issue #17 预登记的情绪开仓规则。只在基线打算买入时读取当日横截面。"""

from abc import abstractmethod
from dataclasses import replace
from decimal import Decimal

from aquant.models import Side
from aquant.sentiment_market import PHASES
from aquant.strategies.base import register_strategy
from aquant.strategies.ma_cross import MaCrossStrategy

HALF = Decimal("0.50")
COLD = ("冰点", "退潮")


def evidence(day):
    def percent(x):
        return "无观测" if x is None else f"{x:.4%}"

    return (
        f"{day['phase']}，上涨 {day['up']}、下跌 {day['down']}，B={percent(day['breadth'])}，"
        f"昨日板可比 {day['observed']} 家，P={percent(day['premium'])}，"
        f"其中下跌 {day['losers']} 家，L={percent(day['loss_ratio'])}"
    )


class _SentimentEntry(MaCrossStrategy):
    def __init__(self, *, market=None):
        super().__init__()
        if market is None:
            raise ValueError("情绪规则需要 market 日历，请使用 python -m aquant.sentiment_study。")
        self.market = market
        self.blocked = []

    def params(self):
        return {**super().params(), "sentiment_rule": self.name, "registration": 7656234172}

    @abstractmethod
    def weight(self, day):
        raise NotImplementedError

    def on_close(self, view, portfolio):
        stamp = view.as_of.isoformat()
        day = self.market.get(stamp)
        if not day or day["trade_date"] != stamp or day["phase"] not in PHASES:
            raise ValueError(f"{stamp} 缺少匹配的当日情绪记录。")
        intents = super().on_close(view, portfolio)
        if not intents or intents[0].side != Side.BUY:
            return intents
        buy = intents[0]
        weight = self.weight(day)
        reason = f"{stamp} {buy.reason}，{evidence(day)}"
        if not weight:
            self.blocked.append(dict(signal_date=stamp, reason=f"{reason}，{self.veto}，拦截"))
            return []
        return [replace(buy, target_weight=weight, reason=f"{reason}，新仓预算 {weight:.0%}")]


@register_strategy
class LossSpread(_SentimentEntry):
    name = "ma_loss_spread"
    veto = "市场宽度不超过一半且昨板平均溢价非正"

    def weight(self, day):
        return Decimal(0) if day["phase"] in COLD else HALF


@register_strategy
class PhaseSize(_SentimentEntry):
    name = "ma_phase_size"

    def weight(self, day):
        if day["phase"] in COLD:
            return Decimal("0.25")
        if day["phase"] in ("修复", "发酵"):
            return Decimal("0.75")
        return HALF


@register_strategy
class HiddenLoss(_SentimentEntry):
    name = "ma_hidden_loss"
    veto = "市场上涨过半而昨日板下跌过半"

    def weight(self, day):
        # 使用整数比较。恰好一半和无观测均不拦截。
        if day["up"] > day["down"] and 2 * day["losers"] > day["observed"]:
            return Decimal(0)
        return HALF
