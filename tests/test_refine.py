"""#37 用合成日线验证三个变体各自的改动及其与原账本的交界。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig, CorporateAction, DailyBar
from aquant.payoff import exit_rule
from aquant.payoff_study import open_positions
from aquant.refine_study import verdict
from aquant.strength import build_panel
from aquant.strength_study import match_positions


SYMBOL = "600000.SH"
DAYS = [date(2025, 2, 10) + timedelta(days=i // 5 * 7 + i % 5) for i in range(40)]


def _stock(*tail, symbol=SYMBOL, day=20, signal="10.10", volume=200_000, opens=None, actions=()):
    """第 day 日反攻，默认下一日开盘 9.99，含滑点买入价 10。"""
    closes = [D(10)] * (day - 1) + list(map(D, ["9.70", signal, *tail]))
    opening = {day + 1: "9.99", **(opens or {})}
    bars = []
    for i, close in enumerate(closes):
        op = D(opening.get(i, close))
        vol = volume if i == day else 100_000
        bars.append(DailyBar(symbol, DAYS[i], op, max(op, close), min(op, close), close,
                             closes[i-1] if i else None, vol, vol * close, source="synthetic"))
    return Instrument(BacktestConfig(symbol, DAYS[0], bars[-1].trade_date), bars, actions)


def _run(name, *stocks, limit=5):
    pool = {x.config.symbol: x for x in stocks}
    return run_portfolio(pool, name, leaders=build_panel(pool)[1], limit=limit)


def test_add_on_first_close_uses_signal_equity_and_keeps_first_anchor_and_lot_locks():
    # 加仓成交后当日收盘跌至加权买价之下，仍高于首仓买价。满名额也能加仓。
    r = _run("c_add", _stock("10.50", "10.10", "10", "10.05", opens={22: "10.79"}), limit=1)
    buy, add, sell = r.orders
    assert buy["target_weight"] == D(".20") and add["target_weight"] == D(".10")
    assert add["trigger"] == "add" and add["signal_date"] == DAYS[21] and add["trade_date"] == DAYS[22]
    assert add["close_t"] == D("1.05") * buy["fill_price"]
    assert add["amount"] <= r.daily[21]["equity"] / 10 < add["amount"] + 100 * add["fill_price"]
    assert r.holdings[1]["sellable"] == buy["quantity"]
    assert r.holdings[2]["sellable"] == sell["quantity"] == buy["quantity"] + add["quantity"]
    assert sell["exit_type"] == "scratch" and sell["signal_date"] == DAYS[23]
    assert sell["entry_aligned"] == D(10) and sell["peak_close"] == D("10.50")
    closed, = match_positions(r.daily, r.holdings, r.orders, {SYMBOL: "甲"})
    assert closed["hold_days"] == 3 and closed["entry_date"] == DAYS[21]
    assert closed["entry_quantity"] == buy["quantity"] and closed["add_quantity"] == add["quantity"]
    assert closed["add_date"] == DAYS[22] and closed["add_price"] == add["fill_price"]
    assert closed["entry_cost_total"] == sum(t["amount"] + t["total_fee"] for t in (buy, add))
    assert closed["fees"] == sum(t["total_fee"] for t in r.orders)
    assert closed["slippage"] == sum(t["slippage"] for t in r.orders)
    assert closed["net_pnl"] == r.daily[-1]["equity"] - D(1_000_000)


def test_add_threshold_end_order_and_next_open_gap():
    short = _run("c_add", _stock("10.49", "10.50"))
    buy, pending = short.orders
    assert pending["trigger"] == "add" and pending["status"] == "end"
    assert pending["signal_date"] == DAYS[22] and short.holdings[-1]["shares"] == buy["quantity"]
    # 信号日有浮盈，次日低开至原买价以下也不得事后取消。
    r = _run("c_add", _stock("10.49", "10.50", "10.60", "10.70", opens={23: "9.90"}))
    assert r.daily[:23] == short.daily
    first, add = r.orders
    assert add["status"] == "filled" and add["fill_price"] < first["fill_price"]
    assert not match_positions(r.daily, r.holdings, r.orders, {SYMBOL: "甲"})
    opened, = open_positions(r.daily, r.holdings, r.orders, r.dividends)
    assert opened["hold_days"] == 4 and opened["entry_date"] == DAYS[21]
    assert opened["net_pnl"] == r.daily[-1]["equity"] - D(1_000_000)


def test_rejected_add_is_consumed_until_flat_then_rearmed_on_new_entry():
    # 第 22 天涨停开盘拒买，收盘仍达标。第 24 天卖出后收盘重新上榜。
    r = _run("c_add", _stock("10.50", "10.60", "10", "10.70", "10.70", "10.70",
                             opens={22: "11.55", 24: "10", 25: "9.99"}))
    first, blocked, sell, second, add = r.orders
    assert blocked["trigger"] == "add" and "LIMIT_UP_OPEN" in blocked["detail"]
    assert sell["quantity"] == first["quantity"] and sell["trade_date"] == second["signal_date"] == DAYS[24]
    assert add["trigger"] == "add" and add["status"] == "filled" and add["signal_date"] == DAYS[25]


def test_floor_exit_precedes_first_add_when_buy_day_gaps_down():
    # 首仓成交 9.20，收盘 9.69 已浮盈 5%，但低于前五日最低收盘 9.70。
    r = _run("c_add", _stock("9.69", "9.80", opens={21: "9.19"}))
    first, sale = r.orders
    assert sale["exit_type"] == "floor" and sale["signal_date"] == DAYS[21]
    assert first["fill_price"] * D("1.05") <= sale["close_t"] < sale["low5"]
    assert r.daily[-1]["positions"] == 0


def test_pending_exit_prevents_add_even_if_close_recovers():
    r = _run("c_add", _stock("10", "10.60", "10.70", opens={22: "9"}))
    buy, blocked, sell = r.orders
    assert "LIMIT_DOWN_OPEN" in blocked["detail"]
    assert blocked["signal_date"] == sell["signal_date"] == DAYS[21]
    assert sell["trade_date"] == DAYS[23] and sell["quantity"] == buy["quantity"]
    assert r.daily[-1]["positions"] == 0


def test_add_queue_follows_sells_and_entries_then_sorts_by_code():
    a, b, c, d = [f"60000{i}.SH" for i in range(4)]
    r = _run("c_add", _stock("10.50", "10.60", symbol=a), _stock("10.80", "10.90", symbol=b),
             _stock("10", "10.10", symbol=c), _stock("10.20", day=21, symbol=d), limit=3)
    rows = [t for t in r.orders if t["trade_date"] == DAYS[22]]
    assert [(t["symbol"], t["rank"]) for t in rows] == [(c, None), (d, 1), (a, 2), (b, 3)]
    assert [t["trigger"] for t in rows] == ["exit", "c_add", "add", "add"]
    assert all(t["status"] == "filled" for t in rows) and r.daily[-1]["positions"] == 3


def test_full_account_rejects_additions_for_cash_without_squeezing_or_borrowing():
    stocks = [_stock("10.50", "10.60", "10.60", symbol=f"60000{i}.SH") for i in range(5)]
    r = _run("c_add", *stocks)
    adds = [t for t in r.orders if t["trigger"] == "add"]
    assert len(adds) == 5 and all(t["status"] == "rejected" and "INSUFFICIENT_CASH" in t["detail"]
                                  for t in adds)
    assert r.daily[-1]["positions"] == 5 and r.daily[-1]["cash"] == r.daily[21]["cash"] > 0


def test_split_after_add_realigns_first_entry_and_peak_without_resetting_days():
    split = CorporateAction(SYMBOL, DAYS[23], record_date=DAYS[22], share_listing_date=DAYS[23],
                            transfer_ratio=D(1))
    r = _run("c_add", _stock("10.50", "10.80", "5.10", "5", "5.10", actions=(split,)))
    first, add, sale = r.orders
    assert sale["entry_aligned"] == D("5") and sale["peak_close"] == D("5.40")
    assert sale["held_at_signal"] == 4 and sale["signal_date"] == DAYS[24]
    assert sale["quantity"] == 2 * (first["quantity"] + add["quantity"])


@pytest.mark.parametrize("skip_first", [False, True])
def test_weight_uses_original_pool_rank_without_refill_or_rescaling(skip_first):
    stocks = [_stock("10.15", symbol=f"60000{i}.SH", signal=D("10.35") - D(".05") * i,
                     volume=10_000 if i == 0 and skip_first else 200_000) for i in range(6)]
    rows = _run("c_weight", *stocks).orders
    assert [t["pool_rank"] for t in rows] == list(range(2 if skip_first else 1, 6))
    budgets = [22, 20, 18, 16] if skip_first else [24, 22, 20, 18, 16]
    assert [t["target_weight"] for t in rows] == [D(n) / 100 for n in budgets]
    # 五档预算之和等于本金。满配时最后一档须留足手续费，少买一手。
    shares = [22000, 20000, 18000, 16000] if skip_first else [24000, 22000, 20000, 18000, 15900]
    assert [t["quantity"] for t in rows] == shares


def test_trail_is_inclusive_and_preserves_original_exit_priority():
    stock = _stock("11", "10.13", "10.12", "10.20")
    buy, sell = _run("c_trail", stock).orders
    assert buy["target_weight"] == D(".20") and sell["exit_type"] == "trail"
    assert sell["signal_date"] == DAYS[23] and sell["trade_date"] == DAYS[24]
    assert sell["close_t"] == D(".92") * sell["peak_close"]
    assert len(_run("pay_floor", stock).orders) == 1
    prices = tuple(map(D, ["11", "11.50", "11.40", "11.20", "11.10"]))
    assert exit_rule("c_trail", prices + (D("10.50"),), D("10"), 6) == "floor"
    assert exit_rule("c_trail", prices + (D("10"),), D("10"), 6) == "scratch"


def test_both_controls_required_in_both_years_without_win_rate_or_drawdown_gate():
    rows = [dict(year=y, strategy="c_add", beats_return=1, beats_c=1, wins=0, dd_warning=1)
            for y in (2025, 2026)]
    assert verdict(rows, "c_add")
    for i in (0, 1):
        for flag in ("beats_c", "beats_return"):
            assert not verdict([rows[1-i], dict(rows[i], **{flag: 0})], "c_add")
    assert not verdict(rows[:1], "c_add")
    assert not verdict([rows[0], rows[0]], "c_add")
    assert not verdict(rows, "c_weight")
    assert not verdict([dict(t, strategy="pay_floor") for t in rows], "pay_floor")
