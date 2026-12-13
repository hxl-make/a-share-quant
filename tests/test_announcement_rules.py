"""公告条件、披露日与执行日的合成回归测试。只向策略提供最近收盘及之前的行情。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.announcement_rules import NewsOverlay, position
from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import BacktestConfig, DailyBar, PortfolioView, Side, StrategyMarketView
from aquant.strategies.behavior import AnchorBreak


SYMBOL = "600000.SH"
FRIDAY = date(2025, 5, 30)
SATURDAY = date(2025, 5, 31)
REOPEN = date(2025, 6, 3)
AFTER = date(2025, 6, 4)
MAY_WINDOW = (FRIDAY - timedelta(days=i) for i in range(50, -1, -1))
DAYS = tuple(d for d in MAY_WINDOW if d.weekday() < 5 and not date(2025, 5, 1) <= d <= date(2025, 5, 5))
CATEGORIES = {"news_earn": "业绩明示向好", "news_reduce": "减持计划", "news_repurchase": "首次回购"}


def _notice(name, day, seq=1):
    return dict(notice_date=day.isoformat(), category=CATEGORIES[name], title=f"合成公告{seq}",
                em_id=f"AN20250530000000000{seq}", cn_id=f"122333440{seq}")


def _view(closes, *, factors=None, end=FRIDAY):
    raw = tuple(map(D, closes))
    days = tuple(d for d in (*DAYS, REOPEN, AFTER) if d <= end)[-len(raw):]
    bars = tuple(DailyBar(SYMBOL, day, c, c, c, c, raw[i-1] if i else c, 1000, c * 1000)
                 for i, (c, day) in enumerate(zip(raw, days, strict=True)))
    factors = tuple(map(D, factors or [1] * len(raw)))
    prices = tuple(c * f for c, f in zip(raw, factors, strict=True))
    aligned = tuple(c / factors[-1] for c in prices)
    return StrategyMarketView(SYMBOL, days[-1], days, bars, prices, aligned, factors, bars[-1], raw[-1], prices[-1])


def _account(view, entry=None, pending=False):
    entry = D(entry) if entry is not None else None
    shares = 100 if entry else 0
    return PortfolioView(view.as_of, D(50000), D(0), D(50000) + view.current_aligned_close * shares,
                         shares, shares, bool(shares), pending, entry, entry, 2 if shares else 0)


def _decide(name, tail, entry=None, pending=False):
    v = _view([10] * 20 + tail)
    account = _account(v, entry, pending)
    candidate = NewsOverlay(name, [*v.dates, REOPEN], [_notice(name, FRIDAY)])
    orders = candidate.on_close(v, account)
    event, = candidate.events
    return orders, event["action"], AnchorBreak().on_close(v, account)


@pytest.mark.parametrize(("first", "last", "zone"), [
    (12, 11, "低位"),  # P = 1/3，R < 0
    (11, 12, "高位"),  # P = 2/3，R > 0
    (11, 11, "中间"),  # P = 1/3，R = 0
    (13, 12, "中间"),  # 位置高但涨幅为负
    (10, 11, "中间"),  # 位置低但涨幅为正
])
def test_thresholds_are_inclusive_but_direction_is_strict(first, last, zone):
    v = _view([first, 13] + [10] * 18 + [last])
    result = position(v, SATURDAY)
    assert result["zone"] == zone and result["valid_window"] == 1
    assert result["r20"] == D(last) / first - 1
    assert result["range20"] == D(last - 10) / 3
    assert result["to_high"] == D(last) / 13 - 1


def test_position_uses_only_days_strictly_before_notice_even_if_t_has_a_corporate_action():
    # T 日收盘和因子不能改变 D 日计算，20 日区间排除第 21 根，收益起点保留它。
    prev = [18, 12] + [10] * 18 + [9]
    a = position(_view(prev + [20]), FRIDAY)
    b = position(_view(prev + [6], factors=[1] * 21 + [3]), FRIDAY)
    assert a == b and a["position_date"] == DAYS[-2].isoformat()
    assert a["r20"] == D("-0.5") and a["to_high"] == D("-0.25")
    assert a["zone"] == "低位"


def test_profit_share_compares_adjusted_vwap_and_excludes_equal_prices():
    # 除权后 18 元和 20 元的旧均价分别对应 9 元与 10 元，只有第一天严格低于 D 日收盘。
    v = _view([24, 18] + [20] * 18 + [10], factors=[1] * 20 + [2])
    a = position(v, SATURDAY)
    assert a["profit_share"] == D(18) / (18 + 20 * 18 + 10)
    assert a["range20"] == 1 and a["zone"] == "中间"


@pytest.mark.parametrize("issue", ["short", "flat", "suspended", "st", "price", "volume", "amount", "factor"])
def test_unusable_window_never_generates_a_news_signal(issue):
    prices = [10] * 20 + [9]
    if issue == "short":
        prices.pop(0)
    if issue == "flat":
        prices[0], prices[-1] = 11, 10
    if issue == "price":
        prices[0] = 0
    factors = [1] * len(prices)
    if issue == "factor":
        factors[0] = 0
    v = _view(prices, factors=factors)
    changed = {"suspended": {"is_suspended": True}, "st": {"is_st": True}, "volume": {"volume": 0},
               "amount": {"amount": D(0)}}
    if issue in changed:
        v = replace(v, raw_bars=(replace(v.raw_bars[0], **changed[issue]), *v.raw_bars[1:]))
    assert position(v, SATURDAY)["zone"] == "不足"
    strategy = NewsOverlay("news_earn", [*v.dates, REOPEN], [_notice("news_earn", SATURDAY)])
    assert strategy.on_close(v, _account(v)) == AnchorBreak().on_close(v, _account(v))
    assert strategy.events[0]["action"] == "位置不足"


@pytest.mark.parametrize("name", ["news_earn", "news_reduce"])
def test_high_zone_blocks_buys_exits_held_and_respects_existing_exit(name):
    orders, action, base = _decide(name, ["10.2", "10.4"])
    assert base[0].side == Side.BUY and not orders and action == "拦截买入"
    orders, action, base = _decide(name, ["10.2", "10.2"])
    assert not base and not orders and action == "未触发"
    orders, action, base = _decide(name, ["10.2", "10.2"], entry=10)
    assert not base and orders[0].side == Side.SELL and orders[0].sell_all and action == "消息卖出"
    orders, action, base = _decide(name, ["10.2", "9.2"], entry=10)
    assert orders == base and "止损" in base[0].reason and action == "沿用原退出"
    orders, action, _ = _decide(name, ["10.2", "10.2"], entry=10, pending=True)
    assert not orders and action == "等待清仓"


@pytest.mark.parametrize("name", ["news_earn", "news_repurchase"])
def test_low_zone_adds_one_buy_without_replacing_original_or_adding_to_holdings(name):
    orders, action, base = _decide(name, ["9.9", "9.9"])
    buy, = orders
    assert not base and buy.side == Side.BUY and buy.target_weight == D("0.5") and action == "消息买入"
    orders, action, base = _decide(name, ["9.9", "10.3"])
    assert orders == base and base[0].side == Side.BUY and action == "沿用原买点"
    orders, action, _ = _decide(name, ["9.9", "9.9"], entry=10)
    assert not orders and action == "已有持仓"


def test_no_opposite_side_extrapolation_for_plans_and_first_repurchases():
    orders, _, base = _decide("news_reduce", ["9.9", "9.9"])
    assert orders == base == []
    orders, _, base = _decide("news_repurchase", ["10.2", "10.2"], entry=10)
    assert orders == base == []


def _replay(name, notices, end=AFTER, suspended=False):
    tail = [d for d in (REOPEN, AFTER) if d <= end]
    view = _view([10] * 20 + ["9.7", "9.6"] + ["9.6"] * len(tail), end=end)
    bars = [replace(b, is_suspended=True, volume=0, amount=D(0))
            if b.trade_date == REOPEN and suspended else b for b in view.raw_bars]
    config = BacktestConfig(SYMBOL, view.dates[0], view.as_of)
    candidate = NewsOverlay(name, list(view.dates), notices)
    result = DailyLedgerEngine().run(config, candidate, bars, trading_calendar=view.dates)
    return result, candidate.events


def test_weekend_first_notice_wins_lexical_tie_before_holiday_reopen():
    name = "news_repurchase"
    notices = [_notice(name, date(2025, 6, 2), 3), _notice(name, SATURDAY, 2), _notice(name, SATURDAY, 1)]
    result, events = _replay(name, notices)
    trade, = result.trades
    assert trade.side == Side.BUY and trade.trade_date == REOPEN
    assert trade.signal_date == SATURDAY
    assert all(day.shares_total == 0 for day in result.daily_equity if day.trade_date <= FRIDAY)
    first, = [e for e in events if e["action"] == "消息买入"]
    assert first["em_id"] == notices[2]["em_id"]
    assert first["position_date"] == first["anchor_date"] == FRIDAY.isoformat()
    assert first["trade_date"] == REOPEN.isoformat()
    assert sum(e["action"] == "同窗合并" for e in events) == 2


def test_suspended_reopen_does_not_roll_the_buy_forward():
    result, events = _replay("news_earn", [_notice("news_earn", SATURDAY)], suspended=True)
    rejected, = result.rejections
    assert rejected.trade_date == REOPEN and rejected.side == Side.BUY
    assert not result.trades and events[0]["trade_date"] == REOPEN.isoformat()


def test_notice_on_last_day_cannot_be_filled():
    result, events = _replay("news_earn", [_notice("news_earn", FRIDAY)], end=FRIDAY)
    assert not result.trades and not result.rejections
    assert not events[0]["trade_date"]


def test_notice_before_first_day_stays_in_audit_without_a_prior_period_price():
    first = DAYS[-22]
    result, events = _replay("news_earn", [_notice("news_earn", first - timedelta(days=1))])
    event, = events
    assert event["trade_date"] == first.isoformat()
    assert event["action"] == "位置不足" and not event["position_date"]
    assert not result.trades


def test_failed_weekend_risk_exit_keeps_its_original_signal_across_retry():
    view = _view([10] * 20 + ["10.2", "10.3", "10.35", "10.4", "9.36", "9.40"], end=AFTER)
    config = BacktestConfig(SYMBOL, view.dates[0], view.as_of)
    strategy = NewsOverlay("news_reduce", list(view.dates), [_notice("news_reduce", SATURDAY)])
    result = DailyLedgerEngine().run(config, strategy, view.raw_bars, trading_calendar=view.dates)
    buy, sell = result.trades
    rejected, = result.rejections
    assert buy.trade_date < FRIDAY and rejected.trade_date == REOPEN
    assert rejected.reason_code == "LIMIT_DOWN_OPEN"
    assert rejected.signal_date == sell.signal_date == SATURDAY
    assert sell.side == Side.SELL and sell.trade_date == AFTER and not result.final_shares
    assert strategy.events[0]["em_id"] in sell.reason


def test_unknown_category_cannot_silently_enter_the_wrong_strategy():
    with pytest.raises(ValueError, match="类别"):
        NewsOverlay("news_earn", [FRIDAY, REOPEN], [_notice("news_repurchase", FRIDAY)])
