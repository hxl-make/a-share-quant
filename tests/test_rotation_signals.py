"""#29 合成收盘窗口。只验证意图，次日可成交性和排队由共享账户处理。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.models import DailyBar, PortfolioView, Side, StrategyMarketView
from aquant.strategies import get_strategy


BREAK, DIP, RECLAIM = "rot_break", "rot_dip", "rot_reclaim"
ENTRIES = {
    BREAK: (("10.01",), 15000),
    DIP: (("10.3", "10.3", "10.3", "10.3", "10.7", "10.4"), 9900),
    RECLAIM: (("10", "9.7", "10.01"), 10001),
}


def _window(tail, amount=10000, *, n=21, split=False, flags=None, entry=None, days=1):
    prices = (D(10),) * (n - len(tail)) + tuple(map(D, tail))
    dates = tuple(date(2025, 1, 1) + timedelta(days=i) for i in range(n))
    # 送转时 T 以前的原始价格是 T 日可比尺度的两倍，成交额不复权。
    factors = (D(1),) * (n - 1) + (D(2 if split else 1),)
    continuous = tuple(c * factors[-1] for c in prices)
    raw = tuple(c / f for c, f in zip(continuous, factors, strict=True))
    bars = []
    for i, (day, c) in enumerate(zip(dates, raw, strict=True)):
        money = D(amount if i == n - 1 else 10000)
        bar = DailyBar("600000.SH", day, c, c, c, c, raw[i - 1] if i else None,
                       int(money / c) if c else 0, money)
        bars.append(replace(bar, **(flags or {}).get(i - n, {})))
    view = StrategyMarketView("600000.SH", dates[-1], dates, tuple(bars), continuous, prices,
                              factors, bars[-1], prices[-1], continuous[-1])
    held = entry is not None
    e = D(entry) if held else None
    qty = 100 if held else 0
    account = PortfolioView(view.as_of, D(900000), D(0), D(900000) + qty * prices[-1],
                            qty, qty if days > 1 else 0, held, False, e,
                            e * factors[-1] if held else None, days if held else 0)
    return view, account


@pytest.mark.parametrize("name", ENTRIES)
@pytest.mark.parametrize("split", [False, True])
def test_aligned_signal_has_one_tenth_budget_and_no_add_on(name, split):
    s = get_strategy(name)
    view, acct = _window(*ENTRIES[name], split=split)
    order, = s.on_close(view, acct)
    assert order.side == Side.BUY and order.target_weight == D("0.10")
    assert order.signal_date == view.as_of and order.symbol == view.symbol and order.reason
    assert s.params()["registration"] == 7659594692 and s.exit_type == ""
    assert s.evidence["held_at_signal"] == 0 and s.evidence["entry_aligned"] is None
    assert s.evidence["high20"] == max(view.aligned_closes[:-1])
    assert s.evidence["c1"] == view.aligned_closes[-2] and s.evidence["avg_amount"] == D(10000)
    # 即使信号条件仍满足，持仓中也不能再买。
    held = _window(*ENTRIES[name], entry=view.current_aligned_close, split=split)
    assert not any(o.side == Side.BUY for o in s.on_close(*held))


@pytest.mark.parametrize("name", ENTRIES)
def test_full_window_only_and_no_earlier_flags_leak_in(name):
    s = get_strategy(name)
    setup = ENTRIES[name]
    assert not s.on_close(*_window(*setup, n=20))
    assert s.on_close(*_window(*setup, n=22, flags={-22: {"is_st": True}}))
    for offset, change in [(-21, {"is_st": True}), (-1, {"is_suspended": True}),
                           (-7, {"amount": D(0)}), (-2, {"volume": 0})]:
        assert not s.on_close(*_window(*setup, flags={offset: change}))
    view, acct = _window(*setup)
    assert not s.on_close(replace(view, cum_factors=(D(0),) + view.cum_factors[1:]), acct)
    assert not s.on_close(replace(view, aligned_closes=(D(0),) + view.aligned_closes[1:]), acct)


def test_break_compares_to_previous_twenty_excluding_today():
    s = get_strategy(BREAK)
    assert s.on_close(*_window(["10.01"], 15000))  # 放量恰好 1.5 倍
    assert not s.on_close(*_window(["10.01"], "14999.99"))
    assert not s.on_close(*_window(["10.01"] + ["10"] * 19 + ["10.01"], 15000))
    assert not s.on_close(*_window(["10.01"], 15000, flags={-21: {"amount": D(10001)}}))


@pytest.mark.parametrize("tail,amount", [
    (["10.3"] * 4 + ["10.7", "10.1"], 9900),   # C = 今日 MA20
    (["10.3"] * 4 + ["10.7", "10.41"], 9900),  # C > 今日 MA5
    (["10.3"] * 5 + ["10.2"], 9900),           # C1 = 昨日 MA5
    (["9.9"] * 4 + ["10.4", "10.01"], 9900),   # 昨日 MA5 = 昨日 MA20
    (["9.8"] + ["10.6"] * 3 + ["10.5"] * 2, 9900),  # C = C1
    (ENTRIES[DIP][0], 10000),                   # A = A1
])
def test_dip_strict_boundaries(tail, amount):
    s = get_strategy(DIP)
    assert s.on_close(*_window(*ENTRIES[DIP]))  # C = 今日 MA5
    assert not s.on_close(*_window(tail, amount))


def test_reclaim_requires_a_full_recovery_and_strictly_higher_amount():
    s = get_strategy(RECLAIM)
    assert s.on_close(*_window(*ENTRIES[RECLAIM]))  # 昨跌恰好 3%
    assert not s.on_close(*_window(["10", "9.71", "10.01"], 10001))
    assert not s.on_close(*_window(["10", "9.7", "10"], 10001))
    assert not s.on_close(*_window(["10", "9.7", "10.01"], 10000))


@pytest.mark.parametrize("name", ENTRIES)
@pytest.mark.parametrize("tail,days,kind", [
    (["9.7"], 1, "stop"),    # 买入当日可发清仓意图，执行留待下一交易日
    (["9.7"], 3, "stop"),    # 止损优先于走弱及到期
    (["10.7", "10.7", "10.7", "10.7", "10.5"], 3, "take"),
    (["9.99"], 3, "weak"),   # 走弱优先于到期
    (["10"], 3, "timeout"),
])
def test_exit_priority_alignment_and_retry(name, tail, days, kind):
    s = get_strategy(name)
    view, acct = _window(tail, entry="10", days=days, split=True)
    order, = s.on_close(view, acct)
    assert order.side == Side.SELL and order.sell_all and order.signal_date == view.as_of
    assert order.reason and s.exit_type == kind
    assert s.evidence["held_at_signal"] == days and s.evidence["entry_aligned"] == D(10)
    assert s.evidence["exit_type"] == kind
    assert not s.on_close(view, replace(acct, has_pending_exit=True))
    assert s.exit_type == "" and not s.evidence


@pytest.mark.parametrize("name", ENTRIES)
def test_timeout_includes_suspension_without_requiring_valid_buy_window(name):
    s = get_strategy(name)
    flags = {-2: {"is_suspended": True}, -1: {"is_suspended": True}}
    assert not s.on_close(*_window(["10"], entry="10", days=2, flags=flags))
    sell, = s.on_close(*_window(["10"], entry="10", days=3, flags=flags))
    assert sell.sell_all and s.exit_type == "timeout"
    assert s.on_close(*_window(*ENTRIES[name])) and s.exit_type == ""


@pytest.mark.parametrize("tail", [
    ["9.71", "9.71"],        # 跌破 MA5，但不低于昨收，也未触发止损
    ["10.4", "10.1"],        # 低于昨收，但恰好等于 MA5
    ["10.49"],               # 尚未止盈
])
def test_weak_exit_requires_both_strict_inequalities_and_ignores_intraday_extremes(tail):
    args = _window(tail, entry="10", days=2, flags={-1: {"high": D(11), "low": D(9)}})
    assert not get_strategy(BREAK).on_close(*args)
