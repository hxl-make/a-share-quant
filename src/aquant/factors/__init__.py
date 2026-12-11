"""因子与 Point-in-Time 价格连续化模块。"""

from aquant.factors.adjust import (
    align_price_to_signal_day,
    build_pit_price_series,
    compute_step_factor,
)

__all__ = [
    "align_price_to_signal_day",
    "build_pit_price_series",
    "compute_step_factor",
]
