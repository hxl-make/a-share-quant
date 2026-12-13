"""从批次绑定的本地快照还原每日账本，按初始等权汇总，不做日间再平衡。"""

from datetime import date
from decimal import Decimal
from typing import Any, Collection, Sequence

from aquant.data.store import DataStore
from aquant.models import BacktestResult


def _verified_equity(result: BacktestResult, record: dict[str, Any], days: list[date]) -> list[Decimal]:
    from aquant.runner import ledger_sha256

    code = record["code"]
    if ledger_sha256(result) != record["ledger_sha256"]:
        raise ValueError(f"{code} 逐笔交易或每日净值与原账本摘要不一致。")
    if len(days) != record["trading_days"] or [r.trade_date for r in result.daily_equity] != days:
        raise ValueError(f"{code} 每日净值与组合交易日不一致。")
    if result.daily_equity[-1].equity != Decimal(record["final_equity"]):
        raise ValueError(f"{code} 期末净值与原账本不一致。")
    return [r.equity for r in result.daily_equity]


def replay_portfolio_nav(
    *,
    base_manifest: dict[str, Any],
    low_manifest: dict[str, Any],
    base_items: dict[str, dict[str, Any]],
    low_items: dict[str, dict[str, Any]],
    comparable_codes: Sequence[str],
    selected_codes: Collection[str],
) -> list[dict[str, Any]]:
    """仅处理已经配对核验的成功账户。遇到缺失快照或账本不符时中止，不联网补数。"""
    if not comparable_codes:
        return []

    # 策略注册依赖选股模块，延迟导入以避免报表与策略相互导入。
    from aquant.runner import run_single_backtest
    from aquant.strategies.annual_lowvol20_ma_cross import AnnualLowVol20MaCrossStrategy
    from aquant.strategies.ma_cross import MaCrossStrategy

    start = date.fromisoformat(base_manifest["start_date"])
    end = date.fromisoformat(base_manifest["end_date"])
    cash = Decimal(base_manifest["initial_cash"])
    base_store = DataStore(base_manifest["db_path"])
    low_store = DataStore(low_manifest["db_path"])
    baseline = MaCrossStrategy(**base_manifest["strategy_params"])
    low = AnnualLowVol20MaCrossStrategy(selected_symbols=selected_codes, **base_manifest["strategy_params"])
    days: list[date] = []
    n_other = 0
    for code in comparable_codes:
        base_rec, low_rec = base_items[code], low_items[code]
        bundle = base_store.load_snapshot(base_rec["bound_snapshot_id"])
        if not days:
            days = [d for d in bundle.trading_calendar if start <= d <= end]
            if not days or days != sorted(set(days)):
                raise ValueError(f"{code} 快照交易日历缺失或顺序错误。")
            all_sums = [Decimal(0)] * len(days)
            cash_sums = [Decimal(0)] * len(days)
            other_sums = [Decimal(0)] * len(days)

        result, _, _ = run_single_backtest(
            bundle, code, start, end, baseline, cash, base_manifest["slippage_ticks"], write_reports=False,
        )
        base_values = _verified_equity(result, base_rec, days)
        if code in selected_codes:
            # 入选股两份批次的账本摘要已逐股比较，直接复用相同的每日净值。
            if low_rec["ledger_sha256"] != base_rec["ledger_sha256"]:
                raise ValueError(f"{code} 入选股的双策略账本不一致。")
            low_values = base_values
        else:
            n_other += 1
            if low_store.db_path != base_store.db_path:
                bundle = low_store.load_snapshot(low_rec["bound_snapshot_id"])
            result, _, _ = run_single_backtest(
                bundle, code, start, end, low, cash, low_manifest["slippage_ticks"], write_reports=False,
            )
            low_values = _verified_equity(result, low_rec, days)
            if any(v != cash for v in low_values):
                raise ValueError(f"{code} 未入选账户的每日净值不等于初始本金。")
            for i, value in enumerate(base_values):
                other_sums[i] += value
        for i, value in enumerate(base_values):
            all_sums[i] += value
            cash_sums[i] += low_values[i]

    principal = cash * len(comparable_codes)
    return [
        {
            "trade_date": day.isoformat(),
            "baseline_all_comparable": float(all_sums[i] / principal),
            "lowvol_all_comparable_with_cash": float(cash_sums[i] / principal),
            "unselected_tradable_baseline": float(other_sums[i] / (cash * n_other)) if n_other else None,
        }
        for i, day in enumerate(days)
    ]
