"""验收测试 3：无前视偏差（逐日截断对照、未来行情/分红扰动不变性、双拆股价格尺度一致性与边界指标）。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import math

from aquant.engine.ledger import DailyLedgerEngine
from aquant.factors.adjust import align_price_to_signal_day, build_pit_price_series
from aquant.models import (
    BacktestConfig,
    CorporateAction,
    DailyBar,
    SecurityInfo,
)
from aquant.strategies.ma_cross import MaCrossStrategy


def _make_weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _build_double_split_synthetic_series(
    symbol: str = "600000.SH",
    total_days: int = 66,
) -> tuple[list[DailyBar], list[CorporateAction]]:
    """构造含两次 10 送 10 拆股与多次均线方向切换的 66 日合成序列（46 个有效 MA20 窗口）。"""
    dates = _make_weekdays(date(2023, 6, 1), total_days)
    split1_idx = 26
    split2_idx = 48

    # 真实经济价值（连续价格）做正弦波动，产生 >= 5 次 MA5/MA20 方向切换
    econ_closes: list[Decimal] = []
    for i in range(total_days):
        val = 40.0 + 4.5 * math.sin(i * 0.42) + 0.08 * i
        econ_closes.append(Decimal(f"{val:.2f}"))

    bars: list[DailyBar] = []
    actions: list[CorporateAction] = []
    cum_split = Decimal("1")
    prev_raw = econ_closes[0]

    for i, d in enumerate(dates):
        if i == split1_idx:
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    record_date=dates[i - 1],
                    ex_date=d,
                    pay_date=d,
                    share_listing_date=d,
                    bonus_ratio=Decimal("1.0"),
                )
            )
            cum_split *= Decimal("2")
        elif i == split2_idx:
            actions.append(
                CorporateAction(
                    symbol=symbol,
                    record_date=dates[i - 1],
                    ex_date=d,
                    pay_date=d,
                    share_listing_date=d,
                    transfer_ratio=Decimal("1.0"),
                )
            )
            cum_split *= Decimal("2")

        raw_close = (econ_closes[i] / cum_split).quantize(Decimal("0.01"))
        raw_open = raw_close
        bars.append(
            DailyBar(
                symbol=symbol,
                trade_date=d,
                open=raw_open,
                high=raw_close,
                low=raw_close,
                close=raw_close,
                preclose=prev_raw,
                volume=1_000_000,
                amount=raw_close * Decimal(1_000_000),
            )
        )
        prev_raw = raw_close

    return bars, actions


def test_double_split_continuous_vs_signal_aligned_scale_equivalence() -> None:
    """Issue #2 交接回归用例：双拆股合成序列 46 个有效窗口，两种尺度 MA5/MA20 方向及入场后价格比值全部一致。"""
    bars, actions = _build_double_split_synthetic_series(total_days=66)
    valid_windows = 0
    direction_switches = 0
    prev_dir: int | None = None

    entry_idx = 10
    entry_raw = bars[entry_idx].close
    _, _, entry_factors = build_pit_price_series(bars, actions, as_of=bars[entry_idx].trade_date)
    entry_cont = entry_raw * entry_factors[-1]

    for i in range(20, len(bars)):
        as_of = bars[i].trade_date
        cont, aligned, factors = build_pit_price_series(bars, actions, as_of=as_of)
        valid_windows += 1

        # 末端价格必须等于当日原始收盘价
        assert aligned[-1] == bars[i].close

        # 两种尺度的 MA5 / MA20 方向完全一致
        ma5_c = sum(cont[-5:]) / Decimal(5)
        ma20_c = sum(cont[-20:]) / Decimal(20)
        ma5_a = sum(aligned[-5:]) / Decimal(5)
        ma20_a = sum(aligned[-20:]) / Decimal(20)

        dir_c = 1 if ma5_c > ma20_c else (-1 if ma5_c < ma20_c else 0)
        dir_a = 1 if ma5_a > ma20_a else (-1 if ma5_a < ma20_a else 0)
        assert dir_c == dir_a

        if prev_dir is not None and dir_c != 0 and prev_dir != 0 and dir_c != prev_dir:
            direction_switches += 1
        if dir_c != 0:
            prev_dir = dir_c

        # 入场后的价格比值在两种尺度下严格一致（用于止损与盈亏比例判断）
        ratio_c = cont[-1] / entry_cont
        entry_aligned = align_price_to_signal_day(entry_cont, factors[-1])
        ratio_a = aligned[-1] / entry_aligned
        assert abs(ratio_c - ratio_a) < Decimal("1e-18")

    assert valid_windows == 46
    assert direction_switches >= 5


def test_daily_truncation_and_future_mutation_no_lookahead() -> None:
    """逐日截断与追加未来分红/修改未来价格对照：截断日及之前的信号、订单、现金、净值逐项相同。"""
    symbol = "600000.SH"
    sec = SecurityInfo(symbol=symbol, name="浦发银行", exchange="SH", security_type="STOCK", board="MAINBOARD", ipo_date=date(1999, 11, 10))
    bars, actions = _build_double_split_synthetic_series(symbol=symbol, total_days=66)

    engine = DailyLedgerEngine()
    full_cfg = BacktestConfig(
        symbol=symbol,
        start_date=bars[0].trade_date,
        end_date=bars[-1].trade_date,
        initial_cash=Decimal("100000.00"),
        slippage_ticks=1,
    )
    full_res = engine.run(full_cfg, MaCrossStrategy(), bars, corp_actions=actions, security_info=sec)
    assert len(full_res.trades) >= 2  # 确保策略在合成序列上确实发生了交易

    # 1) 抽样逐日截断对照（覆盖首拆股前、首拆股当日、首拆股后、次拆股前、次拆股当日与末段）
    for cutoff_idx in (22, 25, 26, 35, 47, 48, 55):
        cutoff_date = bars[cutoff_idx].trade_date
        trunc_bars = bars[: cutoff_idx + 1]
        trunc_actions = [a for a in actions if a.ex_date <= cutoff_date]
        trunc_cfg = BacktestConfig(
            symbol=symbol,
            start_date=bars[0].trade_date,
            end_date=cutoff_date,
            initial_cash=Decimal("100000.00"),
            slippage_ticks=1,
        )
        trunc_res = engine.run(trunc_cfg, MaCrossStrategy(), trunc_bars, corp_actions=trunc_actions, security_info=sec)

        assert trunc_res.daily_equity == full_res.daily_equity[: cutoff_idx + 1]
        assert trunc_res.trades == [t for t in full_res.trades if t.trade_date <= cutoff_date]
        assert trunc_res.rejections == [r for r in full_res.rejections if r.trade_date <= cutoff_date]

    # 2) 修改未来价格 + 追加未来大额现金分红，检查第 35 日（含）之前账本完全不变
    pivot_idx = 35
    pivot_date = bars[pivot_idx].trade_date
    mutated_bars = list(bars)
    for j in range(pivot_idx + 1, len(mutated_bars)):
        b = mutated_bars[j]
        mutated_bars[j] = DailyBar(
            symbol=b.symbol,
            trade_date=b.trade_date,
            open=(b.open * Decimal("1.05")).quantize(Decimal("0.01")),
            high=(b.high * Decimal("1.05")).quantize(Decimal("0.01")),
            low=(b.low * Decimal("1.05")).quantize(Decimal("0.01")),
            close=(b.close * Decimal("1.05")).quantize(Decimal("0.01")),
            preclose=mutated_bars[j - 1].close,
            volume=b.volume,
            amount=b.amount,
        )
    mutated_actions = list(actions) + [
        CorporateAction(
            symbol=symbol,
            record_date=bars[pivot_idx + 2].trade_date,
            ex_date=bars[pivot_idx + 3].trade_date,
            pay_date=bars[pivot_idx + 3].trade_date,
            cash_div_per_share=Decimal("1.50"),
        )
    ]
    mutated_res = engine.run(full_cfg, MaCrossStrategy(), mutated_bars, corp_actions=mutated_actions, security_info=sec)

    assert mutated_res.daily_equity[: pivot_idx + 1] == full_res.daily_equity[: pivot_idx + 1]
    assert [t for t in mutated_res.trades if t.trade_date <= pivot_date] == [
        t for t in full_res.trades if t.trade_date <= pivot_date
    ]
    assert [r for r in mutated_res.rejections if r.trade_date <= pivot_date] == [
        r for r in full_res.rejections if r.trade_date <= pivot_date
    ]


def test_zero_trade_and_zero_volatility_metrics_return_none() -> None:
    """无成交或波动率为零时，夏普比率与胜率必须为 None（报告渲染为 '无可用值'）。"""
    symbol = "600000.SH"
    sec = SecurityInfo(symbol=symbol, name="浦发银行", exchange="SH", security_type="STOCK", board="MAINBOARD", ipo_date=date(1999, 11, 10))
    dates = _make_weekdays(date(2024, 1, 2), 30)
    flat_bars = [
        DailyBar(
            symbol=symbol,
            trade_date=d,
            open=Decimal("10.00"),
            high=Decimal("10.00"),
            low=Decimal("10.00"),
            close=Decimal("10.00"),
            preclose=Decimal("10.00"),
            volume=1_000_000,
            amount=Decimal("10000000.00"),
        )
        for d in dates
    ]
    cfg = BacktestConfig(symbol=symbol, start_date=dates[0], end_date=dates[-1], initial_cash=Decimal("100000.00"))
    res = DailyLedgerEngine().run(cfg, MaCrossStrategy(), flat_bars, security_info=sec)

    assert len(res.trades) == 0
    assert res.metrics["sharpe_ratio"] is None
    assert res.metrics["win_rate"] is None
    assert res.metrics["net_return"] == 0.0
    assert res.metrics["max_drawdown"] == 0.0
