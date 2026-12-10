"""策略模块：定义统一策略协议与内置示例策略。"""

from aquant.strategies.base import Strategy, get_strategy, list_strategies
from aquant.strategies.ma_cross import MaCrossStrategy

__all__ = ["Strategy", "MaCrossStrategy", "get_strategy", "list_strategies"]
