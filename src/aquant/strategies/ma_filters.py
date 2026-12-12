"""Issue #15 预登记的三种独立开仓过滤器。每只股票、每个回测区间新建实例。"""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from aquant.models import OrderIntent, PortfolioView, Side, StrategyMarketView
from aquant.strategies.base import register_strategy
from aquant.strategies.ma_cross import MaCrossStrategy, _mean_decimal


class _FilteredMA(MaCrossStrategy):
    def __init__(self) -> None:
        super().__init__()
        self.decisions: list[dict[str, str | bool]] = []

    @abstractmethod
    def _allow_entry(self, view: StrategyMarketView) -> tuple[bool, str]:
        """只在基线发出空仓金叉买入意图时调用。"""

    def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
        intents = super().on_close(view, portfolio)
        if not intents or intents[0].side != Side.BUY:
            return intents

        buy = intents[0]
        allowed, evidence = self._allow_entry(view)
        reason = f"{view.as_of} {buy.reason}，{evidence}，{'通过' if allowed else '拦截'}"
        self.decisions.append(dict(signal_date=view.as_of.isoformat(), allowed=allowed, reason=reason))
        return [replace(buy, reason=reason)] if allowed else []


@register_strategy
class MaReentryCooldown(_FilteredMA):
    name = "ma_reentry_cooldown"
    cooldown_days = 5

    def __init__(self) -> None:
        super().__init__()
        self._was_holding = False
        self._exit_index: int | None = None

    def params(self) -> dict[str, Any]:
        return {**super().params(), "cooldown_days": self.cooldown_days}

    def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
        # 开盘成交已记账。仅由持仓变为空仓才启动冷却，拒卖与部分成交均不启动。
        if self._was_holding and not portfolio.has_position:
            self._exit_index = len(view.dates) - 1
        self._was_holding = portfolio.has_position
        return super().on_close(view, portfolio)

    def _allow_entry(self, view: StrategyMarketView) -> tuple[bool, str]:
        if self._exit_index is None:
            return True, f"尚无清仓成交，免 {self.cooldown_days} 个交易日冷却"
        elapsed = len(view.dates) - 1 - self._exit_index
        return elapsed >= self.cooldown_days, (
            f"{view.dates[self._exit_index]} 清仓，当前 D+{elapsed}，要求 D+{self.cooldown_days} 起"
        )


@register_strategy
class MaRisingSlow(_FilteredMA):
    name = "ma_rising_slow"

    def _allow_entry(self, view: StrategyMarketView) -> tuple[bool, str]:
        # 前一日的均值也按本日尺度重算，避免除权时误判方向。
        closes = view.aligned_closes
        today = _mean_decimal(closes[-self.long_window :])
        previous = _mean_decimal(closes[-self.long_window - 1 : -1])
        return today > previous, (
            f"当日 MA20={today}，要求严格高于 {view.dates[-2]} 的同尺度 MA20={previous}"
        )


@register_strategy
class MaMarketGate(_FilteredMA):
    name = "ma_market_gate"
    index_symbol = "000300.SH"
    index_window = 20

    def __init__(self, *, index_closes: dict[date, Decimal] | None = None) -> None:
        super().__init__()
        if index_closes is None:
            raise ValueError(f"需提供 {self.index_symbol} 指数收盘价 index_closes")
        self._index_closes = index_closes

    def params(self) -> dict[str, Any]:
        return {**super().params(), "index_symbol": self.index_symbol, "index_window": self.index_window}

    def _index_close(self, day: date) -> Decimal:
        price = self._index_closes.get(day)
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            raise ValueError(f"{self.index_symbol} {day} 指数收盘价缺失或无效")
        return price

    def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
        # 每日都核验，包括预热期、持仓期和停牌日。按交易日取值，不预读整份指数数据。
        self._index_close(view.as_of)
        return super().on_close(view, portfolio)

    def _allow_entry(self, view: StrategyMarketView) -> tuple[bool, str]:
        dates = view.dates[-self.index_window :]
        prices = tuple(self._index_close(day) for day in dates)
        average = _mean_decimal(prices)
        return prices[-1] > average, (
            f"沪深300（{self.index_symbol}）收盘={prices[-1]}，"
            f"要求严格高于 {dates[0]} 至 {dates[-1]} 的指数 MA20={average}"
        )
