"""Issue #19 个股行为规则的合成行情边界，不依赖真实回测结果。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import (
    BacktestConfig, CorporateAction, DailyBar, PortfolioView, SecurityInfo, Side, StrategyMarketView,
)
from aquant.strategies import MaCrossStrategy, get_strategy
from aquant.strategies.behavior import golden_at_close, observe, trigger_for


SYMBOL = "600000.SH"
SECURITY = SecurityInfo(SYMBOL, "测试", "SH", "STOCK", "MAINBOARD", date(2000, 1, 1))
DAYS = tuple(
    date(2025, 3, 3) + timedelta(days=i) for i in range(60) if i % 7 < 5
)


def _view(closes, *, suspended=False):
    prices = tuple(map(D, closes))
    dates = DAYS[:len(prices)]
    bars = tuple(
        DailyBar(SYMBOL, d, p, p, p, p, prices[max(i - 1, 0)], 10000, 10000 * p,
                 is_suspended=suspended and d == dates[-1])
        for i, (d, p) in enumerate(zip(dates, prices, strict=True))
    )
    return StrategyMarketView(
        SYMBOL, dates[-1], dates, bars, prices, prices, (D(1),) * len(dates),
        bars[-1], prices[-1], prices[-1],
    )


def _account(view, shares=0, entry="10", pending=False):
    price = D(entry) if shares else None
    return PortfolioView(
        view.as_of, D(50000), D(0), D(100000), shares, shares,
        bool(shares), pending, price, price, 1 if shares else 0,
    )


NAMES = ("ma_anchor_break", "ma_cost_weight", "ma_panic_reclaim")


def _change(view, i, **changes):
    bars = list(view.raw_bars)
    bars[i] = replace(bars[i], **changes)
    return replace(view, raw_bars=tuple(bars), current_bar=bars[-1])


@pytest.mark.parametrize("name", NAMES)
def test_warmup_and_original_exit_are_unchanged(name):
    rule = get_strategy(name)
    for prices in ([10] * 19 + [11], [10] * 21):
        view = _view(prices)
        assert not rule.on_close(view, _account(view))
    for last in [11, "9.90", "9.20"]:
        view = _view([10] * 20 + [last])
        for pending in [False, True]:
            holder = _account(view, 100, pending=pending)
            assert rule.on_close(view, holder) == MaCrossStrategy().on_close(view, holder)


def test_previous_high_excludes_today_and_overlapping_cross_has_one_order():
    view = _view([10] * 20 + [11])
    observation = observe(view)
    assert observation.high20 == 10 and observation.avg_amount == 100000
    assert trigger_for("ma_anchor_break", observation, golden_at_close(view)) == "both"
    buy, = get_strategy("ma_anchor_break").on_close(view, _account(view))
    assert buy.target_weight == D(".5") and buy.signal_date == DAYS[20]


@pytest.mark.parametrize("last,amount,enters", [(12, 140000, True), (11, 140000, False), (12, 102500, False)])
def test_breakout_can_act_without_cross_using_strict_price_and_amount(last, amount, enters):
    view = _change(_view([10] * 15 + [11] * 5 + [last]), -1, amount=D(amount))
    assert not golden_at_close(view)
    rule = get_strategy("ma_anchor_break")
    assert bool(rule.on_close(view, _account(view))) == enters


@pytest.mark.parametrize("end,prev_amount,enters", [("10.01", 160000, True), (10, 160000, False),
                                                   ("10.01", 90000, False)])
def test_panic_requires_three_declines_then_full_recovery(end, prev_amount, enters):
    view = _change(_view([12] * 16 + [12, 11, 10, 9, end]), -2, amount=D(prev_amount))
    point = observe(view)
    assert not golden_at_close(view)
    assert point.avg_amount == (D(12*17+11+10)*10000 + prev_amount) / 20
    assert bool(get_strategy("ma_panic_reclaim").on_close(view, _account(view))) == enters
    no_decline = _view([12] * 16 + [11, 11, 10, 9, end])
    no_decline = _change(no_decline, -2, amount=D(160000))
    assert not observe(no_decline).extra("ma_panic_reclaim")


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("invalid", [dict(is_st=True), dict(is_suspended=True), dict(amount=D(0)), dict(volume=0)])
def test_invalid_window_reverts_to_original_buy(name, invalid):
    view = _change(_view([10] * 20 + [11]), 0, **invalid)
    assert not observe(view).valid_window
    order, = get_strategy(name).on_close(view, _account(view))
    assert order.target_weight == D(".5") and "沿用原规则" in order.reason
    extra = _change(_view([10] * 15 + [11] * 5 + [12]), -1, **invalid)
    assert not get_strategy(name).on_close(extra, _account(extra))


def test_cost_is_amount_weighted_and_compares_unrounded_daily_vwap():
    view = _view([10] * 21)
    # 19 日成交均价恰等于今收，不计入上方。
    view = _change(view, 0, amount=D("300001"), volume=30000)
    point = observe(view)
    assert point.overhead_amount == 300001 and point.total_amount == 2200001
    assert point.weight("ma_cost_weight") == D("0.6818")
    # T 日成交额变化不影响前 20 日权重。
    assert observe(_change(view, -1, amount=D(1))).overhead == point.overhead
    all_above = observe(_view([11] * 20 + [10]))
    assert all_above.weight("ma_cost_weight") == D("0.25")
    assert observe(_view([10] * 21)).weight("ma_cost_weight") == D("0.75")
    tie = replace(point, overhead_amount=D(1), total_amount=D(10000), overhead=D(".0001"))
    assert tie.weight("ma_cost_weight") == D(".7500")


def test_ex_rights_comparison_and_execution_use_signal_scale_only():
    bars = list(_view([20] * 20 + ["10.40", "10.50"]).raw_bars)
    split = CorporateAction(
        SYMBOL, DAYS[20], record_date=DAYS[19], share_listing_date=DAYS[20], bonus_ratio=D(1),
    )
    # 除权前的 20 元在信号日可比为 10 元，全部低于 10.40。
    strategy = get_strategy("ma_cost_weight")
    result = DailyLedgerEngine().run(
        BacktestConfig(SYMBOL, DAYS[0], DAYS[21]), strategy, bars, corp_actions=[split],
        security_info=SECURITY,
    )
    trade, = result.trades
    assert trade.signal_date == DAYS[20] and trade.trade_date == DAYS[21]
    assert "H=0.0000%" in trade.reason and "75.00%" in trade.reason
    assert trade.side == Side.BUY


def test_breakout_may_retrigger_after_rejection_never_carries_a_buy():
    bars = list(_view([10] * 20 + [11, "12.10", "12.20"]).raw_bars)
    rule = get_strategy("ma_anchor_break")
    result = DailyLedgerEngine().run(
        BacktestConfig(SYMBOL, DAYS[0], DAYS[22]), rule, bars, security_info=SECURITY,
    )
    reject, = result.rejections
    assert reject.signal_date == DAYS[20] and reject.reason_code == "LIMIT_UP_OPEN"
    trade, = result.trades
    assert trade.signal_date == DAYS[21] and trade.trade_date == DAYS[22]
    assert "前高突破" in trade.reason
