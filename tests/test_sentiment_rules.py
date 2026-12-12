"""Issue #17 情绪开仓规则的合成行情边界，不依赖真实回测结果。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import BacktestConfig, DailyBar, PortfolioView, SecurityInfo, StrategyMarketView
from aquant.strategies import MaCrossStrategy, get_strategy


SYMBOL = "600000.SH"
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


NAMES = ("ma_loss_spread", "ma_phase_size", "ma_hidden_loss")


def _row(day, phase, up=60, down=40, losers=5, observed=10):
    return dict(trade_date=str(day), phase=phase, up=up, down=down, observed=observed,
                losers=losers, breadth=up / (up + down), premium=.01 if observed else None,
                loss_ratio=losers / observed if observed else None)


@pytest.mark.parametrize("phase,up,losers,weights", [
    ("冰点", 10, 8, (0, 25, 50)), ("退潮", 40, 5, (0, 25, 50)),
    ("修复", 40, 4, (50, 75, 50)), ("发酵", 60, 4, (50, 75, 50)),
    ("高潮", 80, 4, (50, 50, 50)), ("分歧", 60, 6, (50, 50, 0)),
    ("分歧", 60, 5, (50, 50, 50)), ("分歧", 50, 6, (50, 50, 50)),
    ("无观测", 60, 0, (50, 50, 50)),
])
def test_independent_entry_weights_and_blocked_not_deferred(phase, up, losers, weights):
    today = _view([10] * 20 + [11])
    tomorrow = _view([10] * 20 + [11, 11])
    day, future = str(today.as_of), str(tomorrow.as_of)
    row = _row(day, phase, up, 100-up, losers, 0 if phase == "无观测" else 10)
    for name, weight in zip(NAMES, weights, strict=True):
        market = {day: row, future: _row(future, "发酵")}
        strategy = get_strategy(name, market=market)
        orders = strategy.on_close(today, _account(today))
        if weight:
            assert len(orders) == 1 and not strategy.blocked
            assert orders[0].target_weight == D(weight) / 100
            reason = orders[0].reason
        else:
            assert not orders and len(strategy.blocked) == 1
            reason = strategy.blocked[0]["reason"]
            assert "拦截" in reason
        assert all(s in reason for s in (day, phase, "B=", "P=", "L="))
        assert not strategy.on_close(tomorrow, _account(tomorrow))
        # 删除未来值，今天的订单逐字段相同。
        earlier = get_strategy(name, market={day: row})
        assert earlier.on_close(today, _account(today)) == orders
        assert earlier.blocked == strategy.blocked


@pytest.mark.parametrize("name", NAMES)
def test_missing_market_fails_and_exits_ignore_regime(name):
    with pytest.raises(ValueError, match="情绪规则"):
        get_strategy(name)
    rising = _view([10] * 20 + [11])
    with pytest.raises(ValueError, match="缺少匹配"):
        get_strategy(name, market={}).on_close(rising, _account(rising))
    views = [_view([10] * 20 + [end]) for end in [11, "9.90", "9.20"]]
    for view in views:
        day = str(view.as_of)
        for phase in ["冰点", "发酵", "分歧"]:
            strategy = get_strategy(name, market={day: _row(day, phase)})
            for pending in [False, True]:
                portfolio = _account(view, shares=100, pending=pending)
                assert strategy.on_close(view, portfolio) == MaCrossStrategy().on_close(view, portfolio)
                assert not strategy.blocked


@pytest.mark.parametrize("phase,quantity", [("退潮", 2200), ("高潮", 4500), ("修复", 6800)])
def test_real_ledger_sizes_on_signal_day_not_execution_or_later_change(phase, quantity):
    market = {str(d): _row(d, "发酵") for d in DAYS[:23]}
    market[str(DAYS[20])] = _row(DAYS[20], phase)
    market[str(DAYS[21])] = _row(DAYS[21], "冰点")
    strategy = get_strategy("ma_phase_size", market=market)
    result = DailyLedgerEngine().run(
        BacktestConfig(SYMBOL, DAYS[0], DAYS[22], initial_cash=D("100000")),
        strategy, list(_view([10] * 20 + [11, 11, 11]).raw_bars),
        security_info=SecurityInfo(SYMBOL, "测试", "SH", "STOCK", "MAINBOARD", date(2000, 1, 1)),
    )
    trade, = result.trades
    assert trade.quantity == quantity
    assert trade.signal_date == DAYS[20] and trade.trade_date == DAYS[21]
    assert phase in trade.reason
