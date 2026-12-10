"""策略抽象接口与注册表（换策略只需新增 1 个策略文件，无需修改引擎）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from aquant.models import OrderIntent, PortfolioView, StrategyMarketView


class Strategy(ABC):
    """策略基类：仅在收盘后读取截至当日的只读数据，不得直接联网或修改账户账本。"""

    name: str = "base"

    @abstractmethod
    def on_close(
        self,
        view: StrategyMarketView,
        portfolio: PortfolioView,
    ) -> list[OrderIntent]:
        """在交易日 T 收盘后生成下一交易日开盘执行意图。"""

    def params(self) -> dict[str, Any]:
        return {}


_STRATEGY_REGISTRY: dict[str, type[Strategy]] = {}


def register_strategy(cls: type[Strategy]) -> type[Strategy]:
    _STRATEGY_REGISTRY[cls.name] = cls
    return cls


def get_strategy(name: str, **kwargs: Any) -> Strategy:
    if name not in _STRATEGY_REGISTRY:
        available = ", ".join(sorted(_STRATEGY_REGISTRY.keys()))
        raise ValueError(f"未知策略 {name!r}，可用策略: {available}")
    return _STRATEGY_REGISTRY[name](**kwargs)


def list_strategies() -> list[str]:
    return sorted(_STRATEGY_REGISTRY.keys())
