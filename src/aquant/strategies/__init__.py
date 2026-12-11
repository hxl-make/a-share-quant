"""策略模块：定义统一策略协议，自动发现本包下所有单文件策略，无需手动修改 __init__.py。"""

from aquant.strategies.base import (
    Strategy,
    discover_strategies,
    get_strategy,
    list_strategies,
    load_strategy_from_file,
    register_strategy,
)

# 导入包时自动发现 aquant/strategies/ 下全部非私有策略模块
discover_strategies()

from aquant.strategies.ma_cross import MaCrossStrategy  # noqa: E402

__all__ = [
    "Strategy",
    "MaCrossStrategy",
    "discover_strategies",
    "get_strategy",
    "list_strategies",
    "load_strategy_from_file",
    "register_strategy",
]
