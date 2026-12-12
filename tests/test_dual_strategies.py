"""#26 只传入截至 T 的合成收盘历史，独立验证三个预登记改动。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.models import DailyBar, PortfolioView, Side, StrategyMarketView
from aquant.strategies import get_strategy
from aquant.strategies.behavior import AnchorBreak, golden_at_close, observe
from aquant.strategies.dual import AnchorRebound, AnchorRoll, AnchorStall


def _window(*tail, entry=None, days=1, pending=False, volumes=None, flags=None, split=False):
    prices = (D(10),) * 20 + tuple(map(D, tail))
    dates = tuple(date(2025, 1, 1) + timedelta(days=i) for i in range(len(prices)))
    # 模拟 T 日股数翻倍。历史原始收盘是 T 尺度的两倍。
    factors = (D(1),) * (len(prices) - 1) + (D(2 if split else 1),)
    continuous = tuple(c * factors[-1] for c in prices)
    raw = tuple(c / f for c, f in zip(continuous, factors, strict=True))
    bars = []
    for i, (day, c) in enumerate(zip(dates, raw, strict=True)):
        loc = i - len(prices)
        volume = (volumes or {}).get(loc, 1000)
        bar = DailyBar("600000.SH", day, c, c, c, c, raw[i - 1] if i else None, volume, c * volume)
        bars.append(replace(bar, **(flags or {}).get(loc, {})))
    view = StrategyMarketView("600000.SH", dates[-1], dates, tuple(bars), continuous, prices,
                              factors, bars[-1], prices[-1], continuous[-1])
    held = entry is not None
    shares = 100 if held else 0
    e = D(entry) if held else None
    account = PortfolioView(dates[-1], D(5000), D(0), D(5000) + shares * prices[-1],
                            shares, shares if days > 1 else 0, held, pending, e,
                            e * factors[-1] if held else None, days if held else 0)
    return view, account


@pytest.mark.parametrize("cls", [AnchorRoll, AnchorRebound, AnchorStall])
def test_registration_and_unmodified_breakout(cls):
    candidate = get_strategy(cls.name)
    assert isinstance(candidate, cls)
    assert candidate.params()["registration"] == 7659192660
    args = _window("10.1", "10.2")
    assert not golden_at_close(args[0])
    buy, = candidate.on_close(*args)
    assert buy.side == Side.BUY and buy.target_weight == D("0.50")
    assert candidate.note is None and candidate.rule_action == ""


def test_roll_blocks_only_the_current_golden_without_delayed_order():
    # 昨日 MA5=9.96，MA20=9.99。即使今日收平，MA5=10 > MA20=9.99。
    tail = ("9.8", "10", "10", "10", "10", "10")
    candidate = AnchorRoll()
    for flags in ({}, {-2: {"is_st": True}}, {-1: {"amount": D(0)}}):
        args = _window(*tail, flags=flags)
        assert golden_at_close(args[0]) and AnchorBreak().on_close(*args)
        assert not candidate.on_close(*args)
        assert candidate.note[0] == "blocked" and candidate.note[1]
        assert candidate.rule_action == "roll_block"
    assert not candidate.on_close(*_window(*tail, "10"))
    assert candidate.note is None and candidate.rule_action == ""


@pytest.mark.parametrize("split", [False, True])
def test_roll_equal_hypothetical_averages_allow_golden_even_after_split(split):
    args = _window("10.1", volumes={-1: 900}, split=split)
    assert golden_at_close(args[0]) and not observe(args[0]).extra("ma_anchor_break")
    candidate = AnchorRoll()
    buy, = candidate.on_close(*args)
    assert buy.signal_date == args[0].as_of and buy.side == Side.BUY
    assert candidate.note is None and candidate.rule_action == ""


def test_roll_does_not_block_simultaneous_breakout_even_if_flat_would_cross():
    args = _window("9.8", "10", "10", "10", "10", "10.1")
    assert golden_at_close(args[0]) and observe(args[0]).extra("ma_anchor_break")
    candidate = AnchorRoll()
    buy, = candidate.on_close(*args)
    assert buy.side == Side.BUY and candidate.note is None and candidate.rule_action == ""


def _dip(prev="10.2", today="11", *, vol=900, current_vol=800, **kwargs):
    # 昨日前 19 天为 15 × 10 和 4 × 10.95，均价 10.20。
    return _window(*(["10.95"] * 4), prev, today, volumes={-2: vol, -1: current_vol}, **kwargs)


@pytest.mark.parametrize("prev", ["10.2", "10.95"])
def test_rebound_includes_both_ends_of_yesterdays_band(prev):
    args = _dip(prev)
    assert not AnchorBreak().on_close(*args)
    candidate = AnchorRebound()
    buy, = candidate.on_close(*args)
    assert buy.signal_date == args[0].as_of and buy.side == Side.BUY and buy.target_weight == D("0.50")
    assert candidate.note is None and candidate.rule_action == "rebound"


@pytest.mark.parametrize("kwargs", [
    {"prev": "10.19"}, {"prev": "10.96"}, {"vol": 1000},  # 昨日成交额恰等于均值
    {"today": "10.7625"},  # 今日恰好触及 MA5
    {"flags": {-21: {"is_suspended": True}}}, {"flags": {-1: {"is_st": True}}},
    {"flags": {-8: {"amount": D(0)}}}, {"flags": {-7: {"volume": 0}}},
    {"entry": "10.5"},
])
def test_rebound_rejects_invalid_window_outside_band_equalities_and_held_position(kwargs):
    args = _dip(**kwargs)
    assert not AnchorBreak().on_close(*args)
    candidate = AnchorRebound()
    assert not candidate.on_close(*args)
    assert candidate.note is None and candidate.rule_action == ""


def test_rebound_requires_ma5_to_stay_above_ma20_today():
    # 前五天中的 12 元移出窗口，尽管今收 10.1 > MA5=9.94，短均线已经下穿。
    args = _window("12", "9.8", "9.8", "9.8", "10.2", "10.1", volumes={-2: 900})
    assert not AnchorRebound().on_close(*args)


def test_rebound_honors_twenty_one_day_window_and_original_breakout_priority():
    candidate = AnchorRebound()
    buy, = candidate.on_close(*_dip(today="10.7626", flags={-22: {"is_st": True}}))
    assert buy.side == Side.BUY and candidate.rule_action == "rebound"
    args = _dip(current_vol=1100)
    assert observe(args[0]).extra("ma_anchor_break")
    assert candidate.on_close(*args) == AnchorBreak().on_close(*args)
    assert candidate.rule_action == "" and candidate.note is None


@pytest.mark.parametrize("cls", [AnchorRoll, AnchorRebound, AnchorStall])
def test_short_history_does_not_use_future_bars_or_synthesize_a_signal(cls):
    candidate = cls()
    assert not candidate.on_close(*_window())
    assert candidate.rule_action == "" and candidate.note is None
    # 第 21 日才有今日和昨日两份完整长均线。昨日两均线相等，原金叉优先。
    args = _window("10.1", volumes={-2: 900, -1: 800})
    assert golden_at_close(args[0]) and not observe(args[0]).extra("ma_anchor_break")
    assert candidate.on_close(*args) == AnchorBreak().on_close(*args)
    assert candidate.rule_action == "" and candidate.note is None


@pytest.mark.parametrize("split", [False, True])
def test_stall_counts_the_buy_day_but_not_before_it_and_uses_aligned_prices(split):
    candidate = AnchorStall()
    tail = ("10.4", "10.2", "10.2", "10.2", "10.2", "10.2")
    args = _window(*tail, entry="10.2", days=5, split=split, flags={-3: {"is_suspended": True}})
    assert not AnchorBreak().on_close(*args)
    sell, = candidate.on_close(*args)
    assert sell.side == Side.SELL and sell.sell_all and sell.signal_date == args[0].as_of
    assert candidate.rule_action == "stall" and candidate.note is None
    assert not candidate.on_close(*_window(*tail, entry="10.2", days=6))
    assert candidate.rule_action == ""


@pytest.mark.parametrize("days,pending,first", [(4, False, "10"), (5, True, "10"), (5, False, "10.01")])
def test_stall_never_sells_early_or_during_retry_or_after_a_stronger_buy_day(days, pending, first):
    args = _window(first, "10", "10", "10", "10", entry="10", days=days, pending=pending)
    candidate = AnchorStall()
    assert not candidate.on_close(*args)
    assert candidate.rule_action == ""


@pytest.mark.parametrize("cls", [AnchorRoll, AnchorRebound, AnchorStall])
@pytest.mark.parametrize("close,reason", [("9.2", "止损"), ("9.8", "下穿")])
def test_existing_exit_takes_precedence_and_pending_sale_is_not_duplicated(cls, close, reason):
    args = _window("10", "10", "10", "10", close, entry="10", days=5)
    original = AnchorBreak().on_close(*args)
    assert reason in original[0].reason
    candidate = cls()
    assert candidate.on_close(*args) == original
    assert candidate.note is None and candidate.rule_action == ""
    assert not candidate.on_close(args[0], replace(args[1], has_pending_exit=True))
