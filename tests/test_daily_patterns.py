"""Issue #13 锁定条件的边界与下一交易日撮合。测试日线只在本文件内构造。"""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import BacktestConfig, DailyBar, PortfolioView, SecurityInfo, Side, StrategyMarketView
from aquant.strategies import get_strategy


CODE = "600000.SH"
DAYS = [date(2025, 6, d) for d in range(3, 21) if date(2025, 6, d).weekday() < 5]
FLAT = PortfolioView(DAYS[0], Decimal(100000), Decimal(0), Decimal(100000), 0, 0, False, False, None, None, 0)


def _bar(i, prev, opening, close, *, volume=100000, high=None, low=None):
    op, cp = Decimal(opening), Decimal(close)
    return DailyBar(CODE, DAYS[i], op, Decimal(high) if high else max(op, cp),
                    Decimal(low) if low else min(op, cp), cp, Decimal(prev), volume, cp * volume)


def _signals(name, bars, factors=None, portfolio=FLAT):
    closes = tuple(b.close for b in bars)
    view = StrategyMarketView(
        CODE, bars[-1].trade_date, tuple(b.trade_date for b in bars), tuple(bars),
        closes, closes, tuple(factors or [Decimal(1)] * len(bars)), bars[-1], closes[-1], closes[-1],
    )
    return get_strategy(name).on_close(view, replace(portfolio, trade_date=view.as_of))


def _run(bars, name="first_limit_follow"):
    return DailyLedgerEngine().run(
        BacktestConfig(CODE, bars[0].trade_date, bars[-1].trade_date), get_strategy(name), bars,
        trading_calendar=[b.trade_date for b in bars],
        security_info=SecurityInfo(CODE, "测试股", "SH", "STOCK", "MAINBOARD", date(1999, 1, 1)),
    )


FIRST = [_bar(0, "10", "10", "10"), _bar(1, "10", "10", "11")]


def test_first_board_requires_a_predecessor_and_obeys_the_rounded_price_cap():
    def first(bars):
        return _signals("first_limit_follow", bars)

    assert not first(FIRST[1:])
    assert not first([FIRST[0], _bar(1, "10", "11", "11")])
    assert not first([FIRST[1], _bar(2, "11", "11", "12.10")])
    assert not first([FIRST[0], _bar(1, "10", "10", "10.99", high="11")])
    signal, = first([_bar(0, "18.18", "18.18", "18.18"), _bar(1, "18.18", "19", "20")])
    assert (signal.signal_date, signal.side, signal.target_weight) == (DAYS[1], Side.BUY, Decimal("0.40"))
    assert not first([_bar(0, "18.19", "18.19", "18.19"), _bar(1, "18.19", "19", "20.01")])


def _n_shape(n):
    bars = FIRST + [_bar(2, "11", "11", "11.50", volume=50000)]
    bars.append(_bar(3, "11.50", "11.50", "11", volume=50000))
    bars.extend(_bar(i, "11", "11", "11", volume=50000) for i in range(4, n + 2))
    return bars + [_bar(n + 2, "11", "11", "12.10")]


def test_n_shape_uses_all_pullback_days_and_inclusive_duration_bounds():
    name = "n_limit_reseal"
    for n in (2, 3, 9, 10):
        assert bool(_signals(name, _n_shape(n))) == (3 <= n <= 9)
    bars = _n_shape(3)
    assert not _signals(name, bars[:-1])
    # 仅首板要求非一字。T 日收盘确认，不假定以当日收盘价成交。
    one_price = bars[:-1] + [_bar(5, "11", "12.10", "12.10")]
    assert _signals(name, one_price)[0].signal_date == DAYS[5]
    assert not _run(one_price, name).trades
    for overrides in (dict(low=Decimal("10.99")), dict(volume=200000), dict(volume=0),
                      dict(is_suspended=True), dict(is_st=True), dict(preclose=None),
                      dict(open=Decimal(0)), dict(high=Decimal("NaN"))):
        invalid = bars.copy()
        invalid[3] = replace(invalid[3], **overrides)
        assert not _signals(name, invalid)
    assert not _signals(name, bars, [Decimal(1)] * 3 + [Decimal("1.1")] * 3)
    # 只有均量须缩小，某一日可以放量。
    assert _signals(name, bars[:3] + [replace(bars[3], volume=199999)] + bars[4:])
    flat = FIRST + [_bar(i, "11", "11", "11", volume=50000) for i in range(2, 5)]
    assert not _signals(name, flat + [bars[-1]])


def test_broken_limit_requires_three_boards_volume_and_strict_close_recovery():
    name = "broken_limit_rebound"
    streak = [_bar(0, "9.92", "10", "10.91"), _bar(1, "10.91", "12", "12"),
              _bar(2, "12", "13.20", "13.20")]
    broken = _bar(3, "13.20", "13.20", "13", volume=100001, high="13.46", low="12.80")
    rebound = _bar(4, "13", "13", "13.14")
    bars = streak + [broken, rebound]
    signal, = _signals(name, bars)
    assert "5.00%" in signal.reason and "13.130" in signal.reason
    assert not _signals(name, bars[1:])
    assert not _signals(name, [_bar(0, "9.92", "10.91", "10.91")] + bars[1:])
    for invalid in (replace(broken, high=Decimal("13.45")), replace(broken, volume=100000),
                    replace(broken, high=Decimal("14.52"), close=Decimal("14.52")),
                    replace(broken, low=Decimal("11.88"), close=Decimal("11.88"))):
        assert not _signals(name, streak + [invalid, rebound])
    assert not _signals(name, bars[:-1] + [replace(rebound, close=Decimal("13.13"))])
    assert not _signals(name, bars[:-1] + [replace(rebound, open=rebound.close)])
    assert not _signals(name, streak + [replace(broken, close=rebound.close),
                                        replace(rebound, preclose=rebound.close)])
    assert not _signals(name, bars, [Decimal(1)] * 4 + [Decimal("1.2")])


@pytest.mark.parametrize("next_close", ["12.10", "11.50"])
def test_limit_up_open_rejected_even_when_later_unlocked_and_no_buy_retry(next_close):
    bars = FIRST + [_bar(2, "11", "12.10", next_close), _bar(3, next_close, "12", "12")]
    result = _run(bars)
    assert not result.trades and result.final_equity == Decimal("100000.00")
    reject, = result.rejections
    assert (reject.signal_date, reject.trade_date, reject.reason_code) == (DAYS[1], DAYS[2], "LIMIT_UP_OPEN")


def test_suspended_next_open_expires_and_incomplete_calendar_does_not_bridge_gaps():
    from aquant.config import DataIntegrityError

    halted = replace(_bar(2, "11", "11", "11", volume=0), is_suspended=True)
    result = _run(FIRST + [halted, _bar(3, "11", "11", "11")])
    assert not result.trades and result.rejections[0].reason_code == "SUSPENDED"
    with pytest.raises(DataIntegrityError):
        DailyLedgerEngine().run(
            BacktestConfig(CODE, DAYS[0], DAYS[2]), get_strategy("first_limit_follow"),
            [FIRST[0], replace(FIRST[1], trade_date=DAYS[2])], trading_calendar=DAYS[:3],
            security_info=SecurityInfo(CODE, "测试股", "SH", "STOCK", "MAINBOARD", date(1999, 1, 1)),
        )


def test_pending_exit_is_not_duplicated_and_adjusted_entry_drives_stop():
    position = replace(FLAT, has_position=True, shares_total=100, shares_sellable=100,
                       holding_trading_days=2, entry_price_aligned=Decimal("11"),
                       entry_price_continuous=Decimal("22"))
    assert not _signals("first_limit_follow", FIRST, portfolio=position)
    stopped = replace(position, entry_price_aligned=Decimal("12"))
    exit_order, = _signals("first_limit_follow", FIRST, portfolio=stopped)
    assert exit_order.side == Side.SELL and exit_order.sell_all
    assert not _signals("first_limit_follow", FIRST, portfolio=replace(stopped, has_pending_exit=True))


def test_three_day_timeout_counts_fill_day_and_never_forces_a_terminal_sale():
    bars = FIRST + [_bar(i, "11", "11", "11") for i in range(2, 6)]
    result = _run(bars)
    buy, sell = result.trades
    assert buy.signal_date == DAYS[1] and buy.trade_date == DAYS[2]
    assert buy.quantity == 3600 and buy.fill_price == Decimal("11.01")
    assert result.daily_equity[2].shares_sellable == 0
    assert sell.signal_date == DAYS[4] and sell.trade_date == DAYS[5]
    assert sell.fill_price == Decimal("10.99") and "持仓到期" in sell.reason
    assert _run(bars[:-1]).final_shares == buy.quantity


def test_exact_five_percent_stop_waits_through_limit_down_and_suspension():
    # 10.99 加一档滑点成交于 11 元，10.45 恰好达到止损线。
    bars = FIRST + [_bar(2, "11", "10.99", "10.45"), _bar(3, "10.45", "9.41", "9.41"),
                    replace(_bar(4, "9.41", "9.41", "9.41", volume=0), is_suspended=True),
                    _bar(5, "9.41", "10", "10")]
    result = _run(bars)
    buy, sell = result.trades
    assert buy.fill_price == Decimal("11") and "止损" in sell.reason
    assert sell.signal_date == DAYS[2] and sell.trade_date == DAYS[5]
    assert [r.reason_code for r in result.rejections] == ["LIMIT_DOWN_OPEN", "SUSPENDED"]
    assert result.final_shares == 0
