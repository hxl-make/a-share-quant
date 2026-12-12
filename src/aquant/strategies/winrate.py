"""Issue #23。三个独立变体只在 #19 的前高突破信号上各改一处。"""

from dataclasses import replace
from decimal import Decimal

from aquant.models import OrderIntent, Side
from aquant.strategies.base import register_strategy
from aquant.strategies.behavior import AnchorBreak
from aquant.strategies.ma_cross import _mean_decimal


class _Candidate(AnchorBreak):
    def __init__(self):
        super().__init__()
        # #19 通过实例的 name 选择入场规则。始终由原策略实例判断金叉、突破和原退出。
        self._anchor = AnchorBreak()
        self.note: tuple[str, str] | None = None

    def params(self):
        return {**self._anchor.params(), "candidate": self.name, "registration": 7658621451}

    def on_close(self, view, portfolio):
        self.note = None
        original = self._anchor.on_close(view, portfolio)
        return self._adjust(view, portfolio, original)


def _exit(view, reason):
    return [OrderIntent(symbol=view.symbol, side=Side.SELL, signal_date=view.as_of,
                        sell_all=True, reason=reason)]


@register_strategy
class AnchorVwap(_Candidate):
    name = "anchor_vwap"

    def _adjust(self, view, portfolio, original):
        if not original or portfolio.has_position:
            return original
        buy, = original
        bar = view.current_bar
        if bar.is_suspended or bar.close <= 0 or bar.volume <= 0 or bar.amount <= 0:
            self.note = ("blocked", f"{buy.reason}，收盘确认未通过（须正常交易且收盘、量、额均为正，"
                         f"停牌={bar.is_suspended}，原收盘 {bar.close}，{bar.volume} 股，{bar.amount} 元）")
            return []
        info = (f"原收盘 {bar.close} 元 × {bar.volume} 股，成交额 {bar.amount} 元，"
                f"当日成交均价 {bar.amount / bar.volume:.6f} 元")
        # 用原始量额交叉相乘，不按显示精度比较均价。
        if bar.close * bar.volume < bar.amount:
            self.note = ("blocked", f"{buy.reason}，原收盘低于当日成交均价（{info}）")
            return []
        return [replace(buy, reason=f"{buy.reason}，收盘确认通过（原收盘 ≥ 当日成交均价，{info}）")]


@register_strategy
class AnchorRepair(_Candidate):
    name = "anchor_repair"

    def __init__(self):
        super().__init__()
        self._start: int | None = None

    def _adjust(self, view, portfolio, original):
        if not portfolio.has_position or portfolio.has_pending_exit:
            self._start = None
            return original
        if self._start is None and not original:
            return []
        close = view.current_aligned_close
        entry = portfolio.entry_price_aligned
        ma5 = _mean_decimal(view.aligned_closes[-5:])
        # 原账本每个交易日都会推进窗口，含停牌日。死叉当日记为 D+0。
        day = len(view.aligned_closes)
        stopped = close <= entry * (1 - self.stop_loss_pct)
        if self._start is None:
            # 母策略持仓时只有硬止损和新死叉两种退出，硬止损绝不延缓。
            if stopped or close >= entry or close >= ma5:
                return original
            self._start = day
        elapsed = day - self._start
        info = (f"死叉修复 D+{elapsed}（死叉日 {view.dates[self._start - 1]}，"
                f"今收 {close:.6f}，MA5 {ma5:.6f}，可比入场价 {entry:.6f}）")
        if stopped:
            cause = original[0].reason
        elif close >= ma5 or close >= entry:
            cause = "今收回到 MA5 或可比入场价，结束等待"
        elif elapsed >= 3:
            cause = "到达 D+3 期限，清仓"
        else:
            self.note = ("wait", f"{info}，今收低于两道门槛，最迟 D+3 发出清仓意图")
            return []
        self._start = None
        return _exit(view, f"{info}，{cause}")


@register_strategy
class AnchorGuard(_Candidate):
    name = "anchor_guard"

    def _adjust(self, view, portfolio, original):
        if original or not portfolio.has_position or portfolio.has_pending_exit:
            return original
        # 持仓天数从买成当天起算，窗口内全部历史收盘都已换算至当前价格尺度。
        peak = max(view.aligned_closes[-portfolio.holding_trading_days:])
        entry = portfolio.entry_price_aligned
        close = view.current_aligned_close
        arm = entry * Decimal("1.08")
        floor = entry * Decimal("1.02")
        if peak >= arm and close <= floor:
            return _exit(view, f"浮盈保护（可比入场价 {entry:.6f}，持仓最高收盘 {peak:.6f} ≥ "
                         f"108% 门槛 {arm:.6f}，今收 {close:.6f} ≤ 102% 门槛 {floor:.6f}）")
        return []
