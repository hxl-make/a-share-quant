"""#26。三项改动各自以独立的前高突破实例判断原信号。"""

from aquant.models import OrderIntent, Side
from aquant.strategies.base import register_strategy
from aquant.strategies.behavior import AnchorBreak, observe
from aquant.strategies.ma_cross import _mean_decimal


def averages(view):
    """昨日、今日和假设今日收平的均线均采用同一个 T 日价格尺度。"""
    c = tuple(view.aligned_closes[-21:])
    flat = c[:-1] + (c[-2],)
    return dict(c5=c[-6], c20=c[-21], ma5=_mean_decimal(c[-5:]), ma20=_mean_decimal(c[-20:]),
                prev_ma5=_mean_decimal(c[-6:-1]), prev_ma20=_mean_decimal(c[-21:-1]),
                flat_ma5=_mean_decimal(flat[-5:]), flat_ma20=_mean_decimal(flat[-20:]))


class _Candidate(AnchorBreak):
    def __init__(self):
        super().__init__()
        self._anchor = AnchorBreak()
        self.note = None
        self.rule_action = ""

    def params(self):
        return {**self._anchor.params(), "candidate": self.name, "registration": 7659192660}

    def on_close(self, view, portfolio):
        self.note, self.rule_action = None, ""
        original = self._anchor.on_close(view, portfolio)
        if portfolio.has_pending_exit or len(view.aligned_closes) < 21:
            return original
        return self._adjust(view, portfolio, original)


@register_strategy
class AnchorRoll(_Candidate):
    name = "anchor_roll"

    def _adjust(self, view, portfolio, original):
        if not original or portfolio.has_position or observe(view).extra(self._anchor.name):
            return original
        a = averages(view)
        if a["flat_ma5"] <= a["flat_ma20"]:
            return original
        self.rule_action = "roll_block"
        self.note = ("blocked", f"{original[0].reason}。今收若等于昨收 {view.aligned_closes[-2]:.6f}，"
                     f"MA5* {a['flat_ma5']:.6f} 仍高于 MA20* {a['flat_ma20']:.6f}，取消纯金叉")
        return []


@register_strategy
class AnchorRebound(_Candidate):
    name = "anchor_rebound"

    def _adjust(self, view, portfolio, original):
        if original or portfolio.has_position:
            return original
        a = averages(view)
        if not (a["ma5"] > a["ma20"] and a["prev_ma5"] > a["prev_ma20"]
                and a["prev_ma20"] <= view.aligned_closes[-2] <= a["prev_ma5"]
                and view.current_aligned_close > a["ma5"]):
            return []
        point = observe(view)
        if not point.valid_window or point.prev_amount >= point.avg_amount:
            return []
        self.rule_action = "rebound"
        reason = (f"趋势回踩。昨日 MA20 {a['prev_ma20']:.6f} ≤ 昨收 {point.c1:.6f} ≤ "
                  f"昨日 MA5 {a['prev_ma5']:.6f}，昨日成交额 {point.prev_amount:.2f} 元 "
                  f"< 前 20 日均额 {point.avg_amount:.2f} 元，今收 {point.close_t:.6f} "
                  f"> MA5 {a['ma5']:.6f} > MA20 {a['ma20']:.6f}")
        return [OrderIntent(symbol=view.symbol, side=Side.BUY, signal_date=view.as_of,
                            target_weight=self._anchor.position_weight, reason=reason)]


@register_strategy
class AnchorStall(_Candidate):
    name = "anchor_stall"

    def _adjust(self, view, portfolio, original):
        if original or not portfolio.has_position or portfolio.holding_trading_days != 5:
            return original
        peak = max(view.aligned_closes[-5:])
        entry = portfolio.entry_price_aligned
        if entry is None or entry <= 0 or peak > entry:
            return []
        self.rule_action = "stall"
        reason = f"首周弱势。持仓第 5 日，五日最高可比收盘 {peak:.6f} ≤ 可比买入价 {entry:.6f}，清仓"
        return [OrderIntent(symbol=view.symbol, side=Side.SELL, signal_date=view.as_of,
                            sell_all=True, reason=reason)]
