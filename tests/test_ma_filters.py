"""Issue #15 独立开仓过滤器的合成行情边界，不依赖真实回测结果。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import (
    BacktestConfig, CorporateAction, DailyBar, PortfolioView, SecurityInfo, Side, StrategyMarketView,
)
from aquant.strategies import MaCrossStrategy, get_strategy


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


@pytest.mark.parametrize("name", ["ma_reentry_cooldown", "ma_rising_slow", "ma_market_gate"])
def test_only_flat_golden_cross_is_filtered(name):
    options = {"index_closes": {d: D(100 + i) for i, d in enumerate(DAYS)}} if name == "ma_market_gate" else {}
    strategy = get_strategy(name, **options)
    baseline = MaCrossStrategy()
    for prices in ([10] * 19 + [11], [10] * 21):
        view = _view(prices)
        assert strategy.on_close(view, _account(view)) == []
    assert strategy.decisions == []

    view = _view([10] * 20 + [11])
    expected, = baseline.on_close(view, _account(view))
    buy, = strategy.on_close(view, _account(view))
    assert replace(buy, reason=expected.reason) == expected
    assert buy.target_weight == D("0.50")
    assert str(view.as_of) in buy.reason and expected.reason in buy.reason
    assert strategy.decisions == [
        {"signal_date": view.as_of.isoformat(), "allowed": True, "reason": buy.reason}
    ]

    # 持仓期间不加仓，死叉、恰好 8% 止损和未完成清仓的处理逐项等同基线。
    for last, pending, sell in [(11, False, False), ("9.90", False, True),
                                ("9.20", False, True), ("9.20", True, False)]:
        view = _view([10] * 20 + [last])
        account = _account(view, 100, pending=pending)
        intents = strategy.on_close(view, account)
        assert intents == baseline.on_close(view, account)
        assert bool(intents) == sell
        if sell:
            assert intents[0].side == Side.SELL and intents[0].sell_all
    assert len(strategy.decisions) == 1


@pytest.mark.parametrize("offset", range(6))
def test_cooldown_from_actual_flat_day_counts_suspensions(offset):
    strategy = get_strategy("ma_reentry_cooldown")
    # 先发清仓意图，再拒卖、部分卖出，仍有持仓。第 24 日开盘才全部卖完。
    for n, shares, pending in [(21, 200, False), (22, 200, True), (23, 100, True)]:
        view = _view([10] * n)
        orders = strategy.on_close(view, _account(view, shares, entry="12", pending=pending))
        assert bool(orders) == (n == 21)
    for i in range(offset):
        view = _view([10] * (24 + i), suspended=(i == 1))
        assert strategy.on_close(view, _account(view)) == []
    view = _view([10] * (23 + offset) + [11])
    assert bool(strategy.on_close(view, _account(view))) == (offset == 5)
    decision, = strategy.decisions
    assert decision["allowed"] == (offset == 5)
    assert str(DAYS[23]) in decision["reason"] and f"D+{offset}" in decision["reason"]
    assert "D+5" in decision["reason"]
    fresh = get_strategy("ma_reentry_cooldown")
    assert fresh.decisions == [] and fresh.on_close(view, _account(view))


def test_ledger_retries_rejected_exit_and_does_not_replay_a_blocked_cross():
    bars = list(_view([10] * 20 + [
        "10.20", "10.20", "9.50", "9.50", "9.90", "10.40", "10.80", "10.80", 11, 11, 11,
    ]).raw_bars)
    bars[23] = replace(bars[23], is_suspended=True, volume=0, amount=D(0))
    strategy = get_strategy("ma_reentry_cooldown")
    result = DailyLedgerEngine().run(
        BacktestConfig(SYMBOL, DAYS[0], DAYS[30]), strategy, bars, security_info=SECURITY,
    )
    assert [(t.side, t.signal_date, t.trade_date) for t in result.trades] == [
        (Side.BUY, DAYS[20], DAYS[21]), (Side.SELL, DAYS[22], DAYS[24]),
    ]
    rejection, = result.rejections
    assert rejection.side == Side.SELL and rejection.trade_date == DAYS[23]
    first, second = strategy.decisions
    assert first["allowed"] and not second["allowed"]
    assert second["signal_date"] == str(DAYS[27]) and "D+3" in second["reason"]


@pytest.mark.parametrize("oldest,allowed", [(10, True), (11, False), (12, False)])
def test_ma20_slope_is_strict_and_skipped_cross_expires(oldest, allowed):
    strategy = get_strategy("ma_rising_slow")
    prices = [oldest] + [10] * 19 + [11]
    view = _view(prices)
    assert bool(strategy.on_close(view, _account(view))) == allowed
    tomorrow = _view(prices + [12])
    assert strategy.on_close(tomorrow, _account(tomorrow)) == []
    decision, = strategy.decisions
    assert decision["allowed"] == allowed
    assert "MA20=10.05" in decision["reason"] and str(DAYS[19]) in decision["reason"]


def test_split_on_cross_day_recomputes_both_averages_on_same_scale():
    # 除权日原始价格由 20 变成 10.40，前一日 MA20 在当日尺度为 10。
    bars = list(_view([20] * 20 + ["10.40", "10.50"]).raw_bars)
    split = CorporateAction(
        SYMBOL, DAYS[20], record_date=DAYS[19], share_listing_date=DAYS[20], bonus_ratio=D(1),
    )
    strategy = get_strategy("ma_rising_slow")
    result = DailyLedgerEngine().run(
        BacktestConfig(SYMBOL, DAYS[0], DAYS[21]), strategy, bars, corp_actions=[split],
        security_info=SECURITY,
    )
    trade, = result.trades
    assert trade.signal_date == DAYS[20] and trade.trade_date == DAYS[21]
    assert trade.reason == strategy.decisions[0]["reason"]


@pytest.mark.parametrize("level,allowed", [(99, False), (100, False), (101, True)])
def test_market_gate_includes_today_and_never_reads_future(level, allowed):
    prices = [10] * 20 + [11]
    view = _view(prices)
    index = {d: D(100) for d in reversed(view.dates)}
    index[DAYS[0]] = D(10000)  # 早于当日窗口
    index[DAYS[20]] = D(level)
    index[DAYS[21]] = D("NaN")  # 明日无效，只应在明日才报错
    strategy = get_strategy("ma_market_gate", index_closes=index)
    assert bool(strategy.on_close(view, _account(view))) == allowed
    decision, = strategy.decisions
    assert decision["allowed"] == allowed
    assert f"MA20={D(1900 + level) / 20}" in decision["reason"]
    assert "000300.SH" in decision["reason"] and str(DAYS[1]) in decision["reason"]
    tomorrow = _view(prices + [12])
    with pytest.raises(ValueError, match=str(DAYS[21])):
        strategy.on_close(tomorrow, _account(tomorrow, 100))


@pytest.mark.parametrize("bad", [None, D(0), D(-1), D("NaN"), D("Infinity")])
def test_invalid_index_stops_even_without_a_signal(bad):
    with pytest.raises(ValueError, match="index_closes"):
        get_strategy("ma_market_gate")
    index = {} if bad is None else {DAYS[0]: bad}
    strategy = get_strategy("ma_market_gate", index_closes=index)
    view = _view([10], suspended=True)
    with pytest.raises(ValueError, match=str(DAYS[0])):
        strategy.on_close(view, _account(view))
    assert strategy.decisions == []


def test_market_gate_does_not_fill_calendar_gap():
    view = _view([10] * 20 + [11])
    index = {d: D(100) for d in DAYS if d != DAYS[8]}
    strategy = get_strategy("ma_market_gate", index_closes=index)
    with pytest.raises(ValueError, match=str(DAYS[8])):
        strategy.on_close(view, _account(view))
