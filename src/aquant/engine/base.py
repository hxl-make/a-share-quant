"""回测引擎抽象接口（保留统一契约以便 v0.2 接入加速引擎并复用同等回归测试）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date
from typing import Optional, Sequence

from aquant.models import (
    BacktestConfig,
    BacktestResult,
    CorporateAction,
    DailyBar,
    SecurityInfo,
)
from aquant.strategies.base import Strategy


class BacktestEngine(ABC):
    @abstractmethod
    def run(
        self,
        config: BacktestConfig,
        strategy: Strategy,
        bars: Sequence[DailyBar],
        corp_actions: Sequence[CorporateAction] = (),
        security_info: Optional[SecurityInfo] = None,
        trading_calendar: Optional[Sequence[date]] = None,
    ) -> BacktestResult:
        """执行确定性回测并返回完整账本与绩效结果。"""
