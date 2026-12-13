"""#23 的合成收盘窗口。只给策略传递截至当日的行情和账户。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.models import DailyBar, PortfolioView, Side, StrategyMarketView
from aquant.strategies import get_strategy
from aquant.strategies.behavior import AnchorBreak, golden_at_close
from aquant.strategies.winrate import AnchorGuard, AnchorRepair, AnchorVwap


def _window(*tail, entry=None, days=1, pending=False, **changes):
    prices = (D("10"),) * 20 + tuple(map(D, tail))
    dates = tuple(date(2025, 1, 1) + timedelta(days=i) for i in range(len(prices)))
    bars = [DailyBar("600000.SH", day, c, c, c, c, prices[i - 1] if i else None, 1000, c * 1000)
            for i, (day, c) in enumerate(zip(dates, prices, strict=True))]
    bars[-1] = replace(bars[-1], **changes)
    view = StrategyMarketView("600000.SH", dates[-1], dates, tuple(bars), prices, prices,
                              (D(1),) * len(prices), bars[-1], prices[-1], prices[-1])
    held = entry is not None
    e = D(entry) if held else None
    shares = 100 if held else 0
    account = PortfolioView(dates[-1], D(5000), D(0), D(5000) + shares * prices[-1],
                            shares, shares if days > 1 else 0, held, pending, e, e, days if held else 0)
    return view, account


@pytest.mark.parametrize("cls", [AnchorVwap, AnchorRepair, AnchorGuard])
def test_all_candidates_keep_pure_breakout_and_registration(cls):
    candidate = get_strategy(cls.name)
    assert isinstance(candidate, cls)
    assert candidate.params()["registration"] == 7658621451
    view, account = _window("10.1", "10.2")
    assert not golden_at_close(view)
    buy, = candidate.on_close(view, account)
    assert buy.side == Side.BUY and buy.target_weight == D("0.50")
    assert "前高突破" in buy.reason
    assert candidate.note is None


def test_vwap_compares_unrounded_raw_amount_and_never_defers_rejection():
    candidate = AnchorVwap()
    assert not candidate.on_close(*_window("10.2", amount=D("10200.00001")))
    assert candidate.note[0] == "blocked" and "10200.00001" in candidate.note[1]
    assert not candidate.on_close(*_window("10.2", "10.2"))
    assert candidate.note is None
    buy, = candidate.on_close(*_window("10.2", amount=D("10200")))
    assert "收盘确认通过" in buy.reason
    # 退回金叉，确认仍适用。当日成交额不超过历史均值，只有金叉。
    assert candidate.on_close(*_window("10.2", amount=D("9800")))
    assert not candidate.on_close(*_window("10.2", volume=900, amount=D("9900")))
    assert candidate.note[0] == "blocked"
    held = _window("9.8", entry="10")
    assert candidate.on_close(*held) == AnchorBreak().on_close(*held)
    assert candidate.note is None


@pytest.mark.parametrize("invalid", [
    {"volume": 0}, {"amount": D(0)}, {"close": D(0)}, {"is_suspended": True},
])
def test_vwap_invalid_data_block_a_golden_signal(invalid):
    candidate = AnchorVwap()
    args = _window("10.2", **invalid)
    assert AnchorBreak().on_close(*args)
    assert not candidate.on_close(*args)
    assert candidate.note[0] == "blocked"


@pytest.mark.parametrize("entry,second", [("10", "9.95"), ("9.9", "9.9")])
def test_repair_releases_at_exact_ma5_or_entry_then_ledger_retries(entry, second):
    candidate = AnchorRepair()
    assert not candidate.on_close(*_window("9.8", entry=entry))
    assert candidate.note[0] == "wait"
    sell, = candidate.on_close(*_window("9.8", second, entry=entry, days=2))
    assert sell.sell_all and "D+1" in sell.reason and "回到" in sell.reason
    assert candidate.note is None
    assert not candidate.on_close(*_window("9.8", second, "9.0", entry=entry, days=3, pending=True))
    assert candidate.note is None


def test_repair_deadline_counts_suspension_and_keeps_hard_stop():
    candidate = AnchorRepair()
    tail = ("9.8", "9.8", "9.7", "9.6")
    for i in range(3):
        assert not candidate.on_close(*_window(*tail[:i+1], entry="10", days=i+1, is_suspended=i == 1))
        status, note = candidate.note
        assert status == "wait" and f"D+{i}" in note
    sale, = candidate.on_close(*_window(*tail, entry="10", days=4))
    assert "D+3 期限" in sale.reason
    assert candidate.note is None
    assert not candidate.on_close(*_window("9.8", entry="10"))
    stopped, = candidate.on_close(*_window("9.8", "9.2", entry="10", days=2))
    assert "止损" in stopped.reason and "D+1" in stopped.reason
    assert candidate.note is None


@pytest.mark.parametrize("close,entry", [("9.8", "9.8"), ("9.2", "10")])
def test_repair_does_not_delay_equal_entry_or_hard_stop(close, entry):
    args = _window(close, entry=entry)
    original = AnchorBreak().on_close(*args)
    assert original and AnchorRepair().on_close(*args) == original


def test_repair_does_not_delay_close_exactly_at_ma5():
    args = _window("10.4", "9.9", "9.9", "9.9", "9.9", "9.9", entry="10", days=6)
    original = AnchorBreak().on_close(*args)
    assert "下穿" in original[0].reason
    assert AnchorRepair().on_close(*args) == original


def test_new_golden_and_death_cross_cannot_reset_the_deadline():
    candidate = AnchorRepair()
    prev = ("10.3", "9.5", "10.2", "10.15", "10")
    tail = ("9.9", "9.85", "9.8", "9.7")
    for i in range(4):
        args = _window(*prev, *tail[:i+1], entry="10", days=6+i)
        if i == 1:
            assert golden_at_close(args[0])
        elif i in (0, 2):
            assert "下穿" in AnchorBreak().on_close(*args)[0].reason
        orders = candidate.on_close(*args)
        if i < 3:
            assert not orders and f"D+{i}" in candidate.note[1]
        else:
            assert "D+3 期限" in orders[0].reason


def test_guard_includes_buy_day_close_and_both_boundaries_but_not_earlier_highs():
    candidate = AnchorGuard()
    assert not candidate.on_close(*_window("11", "10.79", "10.2", entry="10", days=2))
    assert not candidate.on_close(*_window("10.8", "10.21", entry="10", days=2))
    sale, = candidate.on_close(*_window("10.8", "10.2", entry="10", days=2))
    assert sale.side == Side.SELL and sale.sell_all and "浮盈保护" in sale.reason
    assert not candidate.on_close(*_window("10.8", "10.2", entry="10", days=2, pending=True))


@pytest.mark.parametrize("close,reason", [("9.2", "止损"), ("9.8", "下穿")])
def test_guard_preserves_original_exit_priority(close, reason):
    args = _window("10.8", "10", "10", "10", "10", close, entry="10", days=6)
    original = AnchorBreak().on_close(*args)
    assert reason in original[0].reason
    assert AnchorGuard().on_close(*args) == original
