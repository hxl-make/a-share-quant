"""v0.2 盘前低波动选股 + MA5/MA20 均线交叉策略（annual_lowvol20_ma_cross_v1）。

规格（依据 Issue #8 定稿与 Issue #9）：
1. 每年开市前（严格早于回测起点的最后一个交易日收盘后），用过去 20 个交易所交易日的
   日收益 r = close/preclose - 1 的样本标准差（分母 19、未年化、未舍入）筛选出 vol20 <= 0.0300 的标的。
2. 预热数据仅用于筛选；区间内入选标的运行与标准 ma_cross 完全一致的入场、止损（8%）与死叉离场规则；
   未入选标的独立账户全年持有现金（0 成交、0 收益、0 回撤）。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable, Optional

from aquant.config import normalize_symbol
from aquant.models import OrderIntent, PortfolioView, StrategyMarketView
from aquant.selection import (
    DEFAULT_VOL_THRESHOLD,
    DEFAULT_VOL_WINDOW,
    STRATEGY_SPEC_ID,
    compute_selected_codes_sha256,
    load_and_verify_selection,
    validate_selection_context,
)
from aquant.strategies.base import register_strategy
from aquant.strategies.ma_cross import MaCrossStrategy


@register_strategy
class AnnualLowVol20MaCrossStrategy(MaCrossStrategy):
    """盘前 20 日低波动选股 + 标准 ma_cross 策略（单文件可自动发现）。"""

    name = STRATEGY_SPEC_ID

    def __init__(
        self,
        selection_file: Optional[str | Path] = None,
        selected_symbols: Optional[Iterable[str]] = None,
        short_window: int = 5,
        long_window: int = 20,
        position_weight: Decimal | float | str = Decimal("0.50"),
        stop_loss_pct: Decimal | float | str = Decimal("0.08"),
        vol_window: int = DEFAULT_VOL_WINDOW,
        vol_threshold: Decimal | float | str = Decimal(f"{DEFAULT_VOL_THRESHOLD:.4f}"),
    ) -> None:
        super().__init__(
            short_window=short_window,
            long_window=long_window,
            position_weight=position_weight,
            stop_loss_pct=stop_loss_pct,
        )
        self.vol_window = int(vol_window)
        self.vol_threshold = Decimal(str(vol_threshold))
        self.cutoff_date: Optional[str] = None
        self.selection_id: Optional[str] = None
        self.selection: Optional[dict[str, Any]] = None

        if selection_file is not None:
            sel = load_and_verify_selection(selection_file)
            self.selection = sel
            codes = sorted({normalize_symbol(str(c)) for c in (sel.get("selected_codes") or [])})
            self.selected_symbols = frozenset(codes)
            self.selected_codes_sha256 = str(sel.get("selected_codes_sha256") or "")
            self.cutoff_date = str(sel.get("cutoff_date") or "") or None
            self.selection_id = str(sel.get("selection_id") or "") or None
            if sel.get("vol_window") is not None:
                self.vol_window = int(sel["vol_window"])
            if sel.get("vol_threshold") is not None:
                self.vol_threshold = Decimal(str(sel["vol_threshold"]))
        elif selected_symbols is not None:
            codes = sorted({normalize_symbol(str(c)) for c in selected_symbols})
            self.selected_symbols = frozenset(codes)
            self.selected_codes_sha256 = compute_selected_codes_sha256(codes)
        else:
            raise ValueError(
                "annual_lowvol20_ma_cross_v1 必须提供 --selection-file（由 `python -m aquant select` 生成的冻结选股名单）"
                "或显式传入 selected_symbols，禁止在缺少盘前选股窗口时静默运行。"
            )

    def validate_backtest(self, symbol: str, start_date: date) -> None:
        if self.selection is not None:
            validate_selection_context(self.selection, start_date=start_date, symbol=symbol)

    def params(self) -> dict[str, Any]:
        base_params = super().params()
        base_params.update(
            {
                "vol_window": self.vol_window,
                "vol_threshold": str(self.vol_threshold),
                "cutoff_date": self.cutoff_date,
                "selection_id": self.selection_id,
                "selected_codes_sha256": self.selected_codes_sha256,
                "selected_count": len(self.selected_symbols),
            }
        )
        return base_params

    def on_close(
        self,
        view: StrategyMarketView,
        portfolio: PortfolioView,
    ) -> list[OrderIntent]:
        if normalize_symbol(view.symbol) not in self.selected_symbols:
            return []
        return super().on_close(view, portfolio)
