"""v0.1 示例策略：均线交叉（MA5 / MA20）+ 8% 止损。

规则（依据 Issue #1 / #2 共识）：
- 信号计算严格基于信号日 T 对齐的无前视连续价格窗口（aligned_closes），禁止前复权前视偏差。
- 买入：空仓时，5 日均线上穿 20 日均线 -> 下一可交易开盘买入，最多动用信号日净值 50%，按 100 股取整，不加仓。
- 卖出：持仓时，5 日均线下穿 20 日均线，或收盘价较入场可比价格回撤 >= 8% -> 下一可卖开盘清仓（退出意图持续重试至清仓，受 T+1 限制）。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from aquant.models import OrderIntent, PortfolioView, Side, StrategyMarketView
from aquant.strategies.base import Strategy, register_strategy


def _mean_decimal(values: tuple[Decimal, ...]) -> Decimal:
    return sum(values, Decimal("0")) / Decimal(len(values))


@register_strategy
class MaCrossStrategy(Strategy):
    name = "ma_cross"

    def __init__(
        self,
        short_window: int = 5,
        long_window: int = 20,
        position_weight: Decimal | float | str = Decimal("0.50"),
        stop_loss_pct: Decimal | float | str = Decimal("0.08"),
    ) -> None:
        if short_window <= 0 or long_window <= 0 or short_window >= long_window:
            raise ValueError(
                f"均线参数非法：需满足 0 < short_window ({short_window}) < long_window ({long_window})"
            )
        self.short_window = int(short_window)
        self.long_window = int(long_window)
        self.position_weight = Decimal(str(position_weight))
        self.stop_loss_pct = Decimal(str(stop_loss_pct))

    def params(self) -> dict[str, Any]:
        return {
            "short_window": self.short_window,
            "long_window": self.long_window,
            "position_weight": str(self.position_weight),
            "stop_loss_pct": str(self.stop_loss_pct),
        }

    def on_close(
        self,
        view: StrategyMarketView,
        portfolio: PortfolioView,
    ) -> list[OrderIntent]:
        closes = view.aligned_closes
        if len(closes) < self.long_window + 1:
            return []

        curr_short = _mean_decimal(closes[-self.short_window :])
        curr_long = _mean_decimal(closes[-self.long_window :])
        prev_short = _mean_decimal(closes[-self.short_window - 1 : -1])
        prev_long = _mean_decimal(closes[-self.long_window - 1 : -1])

        # 持仓风控与死叉清仓优先
        if portfolio.has_position:
            if portfolio.has_pending_exit:
                return []

            # 1) 8% 止损（与入场成交价统一换算至信号日 T 尺度比较）
            if portfolio.entry_price_aligned is not None and portfolio.entry_price_aligned > 0:
                stop_threshold = portfolio.entry_price_aligned * (Decimal("1") - self.stop_loss_pct)
                if view.current_aligned_close <= stop_threshold:
                    return [
                        OrderIntent(
                            symbol=view.symbol,
                            side=Side.SELL,
                            signal_date=view.as_of,
                            sell_all=True,
                            reason=(
                                f"触发止损（收盘 {view.current_aligned_close:.2f} <= "
                                f"可比入场价 {portfolio.entry_price_aligned:.2f} × {1 - float(self.stop_loss_pct):.2f}）"
                            ),
                        )
                    ]

            # 2) 均线死叉清仓
            if prev_short >= prev_long and curr_short < curr_long:
                return [
                    OrderIntent(
                        symbol=view.symbol,
                        side=Side.SELL,
                        signal_date=view.as_of,
                        sell_all=True,
                        reason=f"MA{self.short_window}({curr_short:.3f})下穿MA{self.long_window}({curr_long:.3f})",
                    )
                ]
            return []

        # 空仓：均线金叉开仓（最多 50% 信号日净值，不加仓）
        if prev_short <= prev_long and curr_short > curr_long:
            return [
                OrderIntent(
                    symbol=view.symbol,
                    side=Side.BUY,
                    signal_date=view.as_of,
                    target_weight=self.position_weight,
                    reason=f"MA{self.short_window}({curr_short:.3f})上穿MA{self.long_window}({curr_long:.3f})",
                )
            ]

        return []
