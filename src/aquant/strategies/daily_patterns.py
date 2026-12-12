"""Issue #13 的三种收盘形态，按评论 7653955224 锁定。成交和拒单由日线账本处理。"""

from abc import abstractmethod
from decimal import Decimal
from typing import Any

from aquant.engine.rules import MAINBOARD_LIMIT_PCT, compute_price_limits
from aquant.models import DailyBar, OrderIntent, PortfolioView, Side, StrategyMarketView
from aquant.strategies.base import Strategy, register_strategy


def _window(view: StrategyMarketView, size: int) -> tuple[DailyBar, ...]:
    # 引擎已对齐交易所日历。只取连续后缀，不能先滤去停牌等无效交易日再拼接。
    bars = view.raw_bars[-size:]
    factors = view.cum_factors[-size:]
    if len(bars) != size or len(factors) != size or len(set(factors)) != 1:
        return ()
    for bar in bars:
        if bar.is_st or bar.is_suspended or bar.volume <= 0:
            return ()
        prices = (bar.open, bar.high, bar.low, bar.close, bar.preclose)
        if any(p is None or not p.is_finite() or p <= 0 for p in prices):
            return ()
    return bars


def _limit_up(bar: DailyBar) -> bool:
    return bar.close == compute_price_limits(bar.symbol, bar.trade_date, bar.preclose)[1]


def _one_price(bar: DailyBar) -> bool:
    return bar.open == bar.high == bar.low == bar.close


def _first_limit(previous: DailyBar, board: DailyBar) -> bool:
    return _limit_up(board) and not _one_price(board) and not _limit_up(previous)


class _DailyPattern(Strategy):
    position_weight = Decimal("0.40")
    stop_loss_pct = Decimal("0.05")
    max_holding_days = 3

    def params(self) -> dict[str, Any]:
        return {
            "position_weight": str(self.position_weight),
            "stop_loss_pct": str(self.stop_loss_pct),
            "max_holding_days": self.max_holding_days,
            "limit_pct": str(MAINBOARD_LIMIT_PCT),
        }

    @abstractmethod
    def entry_reason(self, view: StrategyMarketView) -> str:
        """满足买入形态时返回截至当日的证据，否则返回空字符串。"""

    def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
        if portfolio.has_pending_exit:
            return []
        if portfolio.has_position:
            reasons = []
            entry = portfolio.entry_price_aligned
            if entry is not None and view.current_aligned_close <= entry * (1 - self.stop_loss_pct):
                reasons.append(f"止损，收盘 {view.current_aligned_close:.2f} ≤ 可比入场价 {entry:.4f} × 95%")
            if portfolio.holding_trading_days >= self.max_holding_days:
                reasons.append(f"持仓到期，买入日起已持有 {portfolio.holding_trading_days} 个交易日")
            if not reasons:
                return []
            return [OrderIntent(symbol=view.symbol, side=Side.SELL, signal_date=view.as_of,
                                sell_all=True, reason=f"{view.as_of} " + "，".join(reasons))]

        reason = self.entry_reason(view)
        if not reason:
            return []
        return [OrderIntent(symbol=view.symbol, side=Side.BUY, signal_date=view.as_of,
                            target_weight=self.position_weight, reason=reason)]


@register_strategy
class FirstLimitFollowStrategy(_DailyPattern):
    name = "first_limit_follow"
    max_close = Decimal("20")

    def params(self) -> dict[str, Any]:
        return {**super().params(), "max_close": str(self.max_close)}

    def entry_reason(self, view: StrategyMarketView) -> str:
        bars = _window(view, 2)
        if not bars or bars[-1].close > self.max_close or not _first_limit(*bars):
            return ""
        previous, board = bars
        return (f"{previous.trade_date} 收盘未涨停，{board.trade_date} 非一字首板，"
                f"涨停收盘 {board.close:.2f} ≤ {self.max_close} 元")


@register_strategy
class NLimitResealStrategy(_DailyPattern):
    name = "n_limit_reseal"
    min_pullback_days = 3
    max_pullback_days = 9

    def params(self) -> dict[str, Any]:
        return {**super().params(), "min_pullback_days": self.min_pullback_days,
                "max_pullback_days": self.max_pullback_days}

    def entry_reason(self, view: StrategyMarketView) -> str:
        if not _window(view, 1) or not _limit_up(view.current_bar):
            return ""
        # 从最近的 B 开始，窗口包含 B 的前一日、B、全部回调日和今日。
        for duration in range(self.min_pullback_days, self.max_pullback_days + 1):
            bars = _window(view, duration + 3)
            if not bars:
                break  # 更长的后缀也不满足资格
            previous, board, *pullback, today = bars
            if not _first_limit(previous, board) or any(_limit_up(b) for b in pullback):
                continue
            low = min(b.low for b in pullback)
            volume = sum(b.volume for b in pullback)
            down_days = sum(b.close < b.preclose for b in pullback)
            if low >= board.high and down_days and volume < duration * board.volume:
                return (f"{previous.trade_date} 未涨停，{board.trade_date} 非一字首板，"
                        f"随后 {duration} 日均未涨停，其中 {down_days} 日收跌，"
                        f"最低 {low:.2f} ≥ 首板高点 {board.high:.2f}，"
                        f"均量 {volume}/{duration} < 首板量 {board.volume} 股，"
                        f"{today.trade_date} 再涨停收于 {today.close:.2f}")
        return ""


@register_strategy
class BrokenLimitReboundStrategy(_DailyPattern):
    name = "broken_limit_rebound"
    streak_days = 3
    min_amplitude = Decimal("0.05")

    def params(self) -> dict[str, Any]:
        return {**super().params(), "streak_days": self.streak_days,
                "min_amplitude": str(self.min_amplitude)}

    def entry_reason(self, view: StrategyMarketView) -> str:
        bars = _window(view, self.streak_days + 2)
        if not bars:
            return ""
        *streak, broken, today = bars
        if not all(_limit_up(b) for b in streak) or all(_one_price(b) for b in streak):
            return ""
        limits = compute_price_limits(broken.symbol, broken.trade_date, broken.preclose)
        spread = broken.high - broken.low
        midpoint = (broken.high + broken.low) / 2
        if (broken.close in limits or spread < self.min_amplitude * broken.preclose
                or broken.volume <= streak[-1].volume
                or today.close <= max(today.open, broken.close, midpoint)):
            return ""
        return (f"{streak[0].trade_date} 至 {streak[-1].trade_date} 连续 3 日涨停且不全为一字，"
                f"{broken.trade_date} 断板未跌停，振幅 {spread / broken.preclose:.2%} ≥ 5%，"
                f"成交量 {broken.volume} > 前日 {streak[-1].volume} 股，"
                f"{today.trade_date} 收盘 {today.close:.2f} 高于开盘 {today.open:.2f}、"
                f"断板收盘 {broken.close:.2f} 和中点 {midpoint:.3f}")
