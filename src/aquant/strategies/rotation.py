"""#29 事前登记的三个独立买点。所有候选共享按收盘判断的短线退出。"""

from dataclasses import dataclass
from decimal import Decimal

from aquant.models import OrderIntent, Side
from aquant.strategies.base import Strategy, register_strategy
from aquant.strategies.behavior import observe
from aquant.strategies.ma_cross import _mean_decimal


WEIGHT = Decimal("0.10")
ROTATIONS = ("rot_break", "rot_dip", "rot_reclaim")


@dataclass(frozen=True)
class ExitRules:
    days: int = 3
    loss: int = 3
    profit: int = 5


class _Rotation(Strategy):
    def __init__(self, exits=ExitRules()):
        self.exits = exits
        self.evidence = {}
        self.exit_type = ""

    def params(self):
        return dict(candidate=self.name, registration=7659594692, position_weight=str(WEIGHT),
                    loss=str(Decimal(self.exits.loss) / 100), profit=str(Decimal(self.exits.profit) / 100),
                    holding_limit=self.exits.days)

    def on_close(self, view, portfolio):
        self.evidence = {}
        self.exit_type = ""
        prices = view.aligned_closes
        if portfolio.has_pending_exit or len(prices) < 21:
            return []
        p = observe(view)
        if not portfolio.has_position and not p.valid_window:
            return []
        ma5, ma20 = _mean_decimal(prices[-5:]), _mean_decimal(prices[-20:])
        y5, y20 = _mean_decimal(prices[-6:-1]), _mean_decimal(prices[-21:-1])
        days, entry = portfolio.holding_trading_days, portfolio.entry_price_aligned

        if portfolio.has_position:
            if entry is None or entry <= 0:
                raise ValueError("缺少可比入场价")
            low, high = 100 - self.exits.loss, 100 + self.exits.profit
            if p.close_t <= (Decimal(low) / 100) * entry:
                self.exit_type, why = "stop", f"止损，收盘不高于成本的 {low}%"
            elif p.close_t >= (Decimal(high) / 100) * entry:
                self.exit_type, why = "take", f"止盈，收盘不低于成本的 {high}%"
            elif p.close_t < p.c1 and p.close_t < ma5:
                self.exit_type, why = "weak", f"走弱，低于昨收 {p.c1:.4f} 和 MA5 {ma5:.4f}"
            elif days >= self.exits.days:
                self.exit_type, why = "timeout", f"到期，已持有 {self.exits.days} 个交易日"
            else:
                return []
            order = OrderIntent(symbol=view.symbol, signal_date=view.as_of, side=Side.SELL, sell_all=True,
                                reason=f"{why}。第 {days} 日，今收 {p.close_t:.4f}，可比成交价 {entry:.4f}")
        else:
            why = self.entry(p, ma5, ma20, y5, y20)
            if not why:
                return []
            order = OrderIntent(symbol=view.symbol, signal_date=view.as_of, side=Side.BUY,
                                target_weight=WEIGHT, reason=why)
        self.evidence = dict(close_t=p.close_t, c1=p.c1, c2=p.c2, ma5=ma5, ma20=ma20,
                             prev_ma5=y5, prev_ma20=y20, prev_amount=p.prev_amount, high20=p.high20,
                             avg_amount=p.avg_amount, valid_window=p.valid_window,
                             entry_aligned=entry, held_at_signal=days, exit_type=self.exit_type)
        return [order]


@register_strategy
class RotationBreak(_Rotation):
    name = "rot_break"

    @staticmethod
    def entry(p, ma5, ma20, y5, y20):
        if p.close_t > p.high20 and p.amount >= Decimal("1.5") * p.avg_amount:
            return (f"放量突破。今收 {p.close_t:.4f} > 前 20 日最高收盘 {p.high20:.4f}，"
                    f"成交额为前 20 日均额的 {p.amount / p.avg_amount:.3f} 倍")


@register_strategy
class RotationDip(_Rotation):
    name = "rot_dip"

    @staticmethod
    def entry(p, ma5, ma20, y5, y20):
        if p.c1 > y5 > y20 and ma20 < p.close_t <= ma5 and p.close_t < p.c1 and p.amount < p.prev_amount:
            return (f"缩量回踩。昨收 {p.c1:.4f} > MA5 {y5:.4f} > MA20 {y20:.4f}，今日 MA20 {ma20:.4f}"
                    f" < 今收 {p.close_t:.4f} ≤ MA5 {ma5:.4f}，成交额为昨日的 {p.amount / p.prev_amount:.3f} 倍")


@register_strategy
class RotationReclaim(_Rotation):
    name = "rot_reclaim"

    @staticmethod
    def entry(p, ma5, ma20, y5, y20):
        if p.c1 <= Decimal("0.97") * p.c2 and p.close_t > p.c2 and p.amount > p.prev_amount:
            return (f"放量收复。可比收盘 {p.c2:.4f} → {p.c1:.4f} → {p.close_t:.4f}，"
                    f"成交额为昨日的 {p.amount / p.prev_amount:.3f} 倍")
