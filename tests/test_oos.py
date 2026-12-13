"""#39 用跨年合成行情检查冻结的三组规则和预热边界。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.config import DataIntegrityError, UnsupportedScopeError
from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig, CorporateAction, DailyBar
from aquant.strength import build_panel


ANCHOR, C, E = "ma_anchor_break", "pay_floor", "c_weight"
DECEMBER = [date(2023, 12, 4) + timedelta(days=i // 5 * 7 + i % 5) for i in range(20)]
JANUARY = [date(2024, 1, 2) + timedelta(days=i) for i in range(14) if (i + 1) % 7 < 5]
DAYS = DECEMBER + JANUARY


def _stock(i=0, *, signal="10.10", volume=200_000, tail=("10.10",), delay=0, split=False):
    symbol = f"6000{i:02}.SH"
    first = 20 + delay
    prices = [D(10)] * (first - 1) + list(map(D, ("9.70", signal, *tail)))
    actions = []
    if split:
        # 12 月 29 日一股转增一股。除权后上一交易日的 20 元按 10 元比较。
        prices[:19] = [D(20)] * 19
        actions.append(CorporateAction(symbol, DAYS[19], record_date=DAYS[18],
                                       share_listing_date=DAYS[19], transfer_ratio=D(1)))
    bars = []
    for j, close in enumerate(prices):
        open_price = D("9.99") if j == first + 1 else close
        size = volume if j == first else (50_000 if split and j < 19 else 100_000)
        bars.append(DailyBar(symbol, DAYS[j], open_price, max(open_price, close), min(open_price, close),
                             close, prices[j - 1] if j else None, size, size * close, source="synthetic"))
    config = BacktestConfig(symbol, DAYS[0], bars[-1].trade_date)
    return Instrument(config, bars, actions, trading_calendar=DAYS[:len(bars)])


def _run(name, stocks):
    pool = {s.config.symbol: s for s in stocks}
    ranks, leaders = build_panel(pool)
    assert all(r["date"] >= JANUARY[0] for r in ranks + leaders)
    return run_portfolio(pool, name, leaders=leaders)


@pytest.mark.parametrize("name,shares", [(ANCHOR, 10000), (C, 20000), (E, 24000)])
def test_december_split_warms_prices_without_opening_a_position(name, shares):
    result = _run(name, [_stock(split=True)])
    assert [row["date"] for row in result.daily[:20]] == DECEMBER
    assert all(row["equity"] == row["cash"] == D(1_000_000) and row["positions"] == 0
               for row in result.daily[:21])
    assert not result.dividends
    buy, = result.orders
    assert buy["signal_date"] == date(2024, 1, 2)
    assert buy["trade_date"] == date(2024, 1, 3)
    assert buy["fill_price"] == D(10) and buy["quantity"] == shares
    if name == ANCHOR:
        assert buy["trigger"] == "extra"
    else:
        assert buy["c2"] == buy["high20"] == D(10) and buy["c1"] == D("9.70")


@pytest.mark.parametrize("name", [ANCHOR, C, E])
def test_nineteen_preload_sessions_cannot_issue_first_day_signal(name):
    stock = _stock(tail=())
    short = replace(stock, config=replace(stock.config, start_date=DECEMBER[1]))
    assert not _run(name, [short]).orders
    pending, = _run(name, [stock]).orders
    assert pending["status"] == "end" and pending["signal_date"] == JANUARY[0]


@pytest.mark.parametrize("name", [C, E])
def test_first_queue_sorts_return_then_amount_then_symbol_before_sizing(name):
    # 第二、三、四名涨幅相同，先看成交额，相同再看代码。第六名成交额最高仍不能入队。
    specs = [("10.20", 200000), ("10.20", 250000), ("10.15", 200000),
             ("10.20", 250000), ("10.10", 400000), ("10.25", 200000)]
    stocks = [_stock(i, signal=p, volume=v) for i, (p, v) in enumerate(specs)]
    orders = _run(name, reversed(stocks)).orders
    assert [t["symbol"] for t in orders] == [stocks[i].config.symbol for i in (5, 1, 3, 0, 2)]
    assert [t["pool_rank"] for t in orders] == [1, 2, 3, 4, 5]
    budgets = [24, 22, 20, 18, 16] if name == E else [20] * 5
    assert [t["target_weight"] for t in orders] == [D(x) / 100 for x in budgets]
    # 第五笔须为五张买单的费用留足现金，少买一手。
    assert [t["quantity"] for t in orders] == [x * 1000 for x in budgets[:-1]] + [budgets[-1] * 1000 - 100]
    assert all(t["cash_after"] >= 0 for t in orders)


def test_failed_first_shape_leaves_second_rank_weight_and_no_replacement():
    stocks = [_stock(i, signal=D("10.35") - D(".05") * i, volume=10_000 if i == 0 else 200_000)
              for i in range(6)]
    orders = _run(E, stocks).orders
    assert [(r["rank"], r["pool_rank"]) for r in orders] == [(1, 2), (2, 3), (3, 4), (4, 5)]
    assert [r["quantity"] for r in orders] == [22000, 20000, 18000, 16000]


def test_anchor_uses_signal_turnover_instead_of_first_reclaim_ranks():
    stocks = [_stock(i, signal=D("10.22") - D(".01") * i, volume=200_000 + 10_000 * i)
              for i in range(11)]
    result = _run(ANCHOR, stocks)
    entries = [r for r in result.orders if r["signal_date"] == JANUARY[0]]
    assert [r["symbol"] for r in entries] == [s.config.symbol for s in reversed(stocks)]
    assert [r["status"] for r in entries] == ["filled"] * 10 + ["squeezed"]
    assert all(r["target_weight"] == D(".10") for r in result.orders)
    assert result.daily[-1]["positions"] == 10
    # 当日开盘被挤出的股票仍可在收盘产生新的金叉信号。
    last = result.orders[-1]
    assert last["symbol"] == entries[-1]["symbol"] and last["signal_date"] == JANUARY[1]
    assert last["trigger"] == "golden" and last["status"] == "end"


@pytest.mark.parametrize("name", [C, E])
def test_flat_buy_close_queues_sale_before_next_entry(name):
    result = _run(name, [_stock(1, tail=("10", "10.05")), _stock(0, delay=1)])
    first, sale, second = result.orders
    assert first["fill_price"] == sale["close_t"] == D(10) and sale["exit_type"] == "scratch"
    assert sale["signal_date"] == second["signal_date"] == first["trade_date"] == JANUARY[1]
    assert sale["trade_date"] == second["trade_date"] == JANUARY[2]
    assert sale["side"] == "SELL" and second["side"] == "BUY"
    assert second["amount"] <= result.daily[21]["equity"] * second["target_weight"] < second["amount"] + 1000


@pytest.mark.parametrize("name", [C, E])
def test_profitable_exit_waits_for_strict_five_session_low(name):
    result = _run(name, [_stock(tail=("10.20", "10.40", "10.60", "10.55", "10.50", "10.20", "10.19", "10.25"))])
    buy, sale = result.orders
    assert sale["exit_type"] == "floor" and sale["held_at_signal"] == 7
    assert sale["signal_date"] == JANUARY[7] and sale["trade_date"] == JANUARY[8]
    assert buy["fill_price"] < sale["close_t"] < sale["low5"] == D("10.20")


def test_preload_distinguishes_missing_day_risk_warning_and_documented_suspension():
    stock = _stock(signal="10.40", tail=())
    bars = stock.bars
    with pytest.raises(DataIntegrityError):
        _run(E, [replace(stock, bars=bars[:8] + bars[9:])])
    with pytest.raises(UnsupportedScopeError):
        _run(E, [replace(stock, bars=bars[:8] + [replace(bars[8], is_st=True)] + bars[9:])])
    halt = replace(bars[8], is_suspended=True, amount=D(0), volume=0)
    stock = replace(stock, bars=bars[:8] + [halt] + bars[9:])
    assert not _run(C, [stock]).orders and not _run(E, [stock]).orders
    # #21 的原始均线金叉可以触发，前高补充条件和两种反攻均要求有效窗口。
    pending, = _run(ANCHOR, [stock]).orders
    assert pending["trigger"] == "golden" and pending["status"] == "end"
