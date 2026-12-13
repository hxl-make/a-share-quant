"""#35 先比较收盘退出边界，再用合成日线检查共享账户的实际成交。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig, CorporateAction, DailyBar
from aquant.payoff import exit_rule
from aquant.strength import build_panel


ANCHOR, RECLAIM, FLOOR = "pay_anchor", "pay_reclaim", "pay_floor"
SYMBOL = "600000.SH"
DAYS = [date(2025, 2, 10) + timedelta(days=i // 5 * 7 + i % 5) for i in range(60)]


@pytest.mark.parametrize("name", [ANCHOR, RECLAIM])
def test_tracking_boundaries_and_priority(name):
    def rule(*held):
        # 入场前的 15 元高点不可参与峰值。持有天数从实际买入日计。
        prices = (D(15),) * 21 + tuple(map(D, held))
        return exit_rule(name, prices, D("10"), len(held))

    assert rule("9.70") == "stop"
    assert rule("9.71") == rule("10", "10") == ""
    assert rule("10", "10", "10") == "stalled"
    assert rule("10", "10", "10.01", "10") == "stalled"
    assert rule("11", "10.13") == ""
    assert rule("11", "10.12") == "trail"
    assert rule("11", "10.20", "10") == "stalled"
    assert rule("11", "10.20", "9.70") == "stop"
    assert rule("11", *(["10.60"] * 25), "10.12") == "trail"


def test_floor_excludes_today_includes_fifth_prior_close_and_allows_pre_entry_prices():
    # 9 元是六天前的价格。此前五日最低 10.20 是买入前的价格。
    prices = (D(9),) * 20 + tuple(map(D, ["10.20", "10.50", "10.60", "10.70", "10.80"]))
    assert exit_rule(FLOOR, prices + (D("10.20"),), D(10), 1) == ""
    assert exit_rule(FLOOR, prices + (D("10.19"),), D(10), 1) == "floor"
    assert exit_rule(FLOOR, prices + (D(10),), D(10), 1) == "scratch"
    assert exit_rule(FLOOR, prices + (D("9.90"),), D(10), 6) == "scratch"


def _stock(*tail, symbol=SYMBOL, previous="9.70", signal="10.10", volume=200_000,
           opens=None, suspended=(), actions=()):
    """下标 20 同时满足突破与反攻，买入日默认 9.99 开，含滑点成交价 10。"""
    prices = [D(10)] * 19 + list(map(D, [previous, signal, *tail]))
    opening = {21: "9.99", **(opens or {})}
    bars = []
    for i, c in enumerate(prices):
        o = D(opening.get(i, c))
        v = 0 if i in suspended else (volume if i == 20 else 100_000)
        bars.append(DailyBar(symbol, DAYS[i], o, max(o, c), min(o, c), c, prices[i-1] if i else None,
                             v, c * v, is_suspended=i in suspended, source="synthetic"))
    return Instrument(BacktestConfig(symbol, DAYS[0], bars[-1].trade_date), bars, actions)


def _run(name, stock):
    pool = {SYMBOL: stock}
    return run_portfolio(pool, name, leaders=build_panel(pool)[1])


def test_anchor_preserves_both_entry_routes_turnover_order_and_ten_slot_budget():
    pool = {}
    for i in range(11):
        symbol = f"6000{i:02}.SH"
        pool[symbol] = _stock("10.10", symbol=symbol, previous="10.10" if i == 0 else "10",
                              signal="10.20" if i == 0 else "10.10", volume=50_000 if i == 10 else 200_000)
    reference = run_portfolio(pool, "ma_anchor_break")
    candidate = run_portfolio(pool, ANCHOR)
    fields = "symbol trigger signal_date trade_date status rank quantity fill_price cash_after".split()
    assert [[r.get(k) for k in fields] for r in candidate.orders] == [
        [r.get(k) for k in fields] for r in reference.orders
    ]
    assert [o["trigger"] for o in candidate.orders] == ["extra"] + ["both"] * 9 + ["golden"]
    assert [o["quantity"] for o in candidate.orders[:-1]] == [10000] * 9 + [9900]
    assert candidate.orders[-1]["status"] == "squeezed"
    assert candidate.daily[-1]["positions"] == 10


@pytest.mark.parametrize("name", [RECLAIM, FLOOR])
def test_reclaim_preserves_ranking_budget_and_no_refill(name):
    # 涨幅第一名不放量，第二名次日涨停，第六名不得递补。成交额与涨幅次序相反。
    pool = {}
    for i in range(6):
        symbol = f"6000{i:02}.SH"
        pool[symbol] = _stock("10.10", symbol=symbol, signal=D("10.10") + D(".05") * i,
                              volume=10_000 if i == 5 else 300_000 - i * 20_000,
                              opens={21: "11.33"} if i == 4 else None)
    leaders = build_panel(pool)[1]
    ref = run_portfolio(pool, "strong_reclaim", leaders=leaders)
    test = run_portfolio(pool, name, leaders=leaders)
    fields = "symbol signal_date trade_date rank pool_rank pool_size strength status quantity cash_after".split()
    assert [[r.get(k) for k in fields] for r in test.orders] == [[r.get(k) for k in fields] for r in ref.orders]
    assert [o["pool_rank"] for o in test.orders] == [2, 3, 4, 5]
    assert "LIMIT_UP_OPEN" in test.orders[0]["detail"]
    assert [o["quantity"] for o in test.orders[1:]] == [20000] * 3


@pytest.mark.parametrize("name", [ANCHOR, RECLAIM, FLOOR])
def test_profitable_positions_have_no_take_profit_or_time_limit(name):
    result = _run(name, _stock("10.50", "11.00", *(["10.90"] * 24)))
    buy, = result.orders
    assert buy["side"] == "BUY" and buy["fill_price"] == D(10)
    assert len(result.holdings) == 26 and result.daily[-1]["positions"] == 1
    assert result.daily[-1]["market_value"] == D("10.90") * buy["quantity"]


@pytest.mark.parametrize("name", [ANCHOR, RECLAIM, FLOOR])
def test_buy_day_exit_waits_for_next_open_and_retries_with_original_evidence(name):
    # 第一次卖出遇跌停开盘，收盘反弹不撤销原单。首日峰值也不能包含买入前的价格。
    short = _run(name, _stock("9.70"))
    assert short.orders[-1]["status"] == "end" and short.daily[-1]["positions"] == 1
    full = _run(name, _stock("9.70", "10.10", "10.20", opens={22: "8.73"}))
    assert full.daily[:22] == short.daily
    buy = full.orders[0]
    rejected, sold = [x for x in full.orders if x["side"] == "SELL"]
    assert buy["trade_date"] == DAYS[21] and buy["fill_price"] == D(10)
    assert rejected["trade_date"] == DAYS[22] and "LIMIT_DOWN_OPEN" in rejected["detail"]
    assert sold["trade_date"] == DAYS[23] and sold["status"] == "filled"
    for r in (short.orders[-1], rejected, sold):
        assert r["signal_date"] == DAYS[21] and r["held_at_signal"] == 1
        assert r["exit_type"] == ("scratch" if name == FLOOR else "stop")
        assert r["peak_close"] == r["close_t"] == r["low5"] == D("9.70")
        assert r["entry_aligned"] == D(10)


@pytest.mark.parametrize("name", [ANCHOR, RECLAIM])
def test_suspension_counts_toward_third_close(name):
    result = _run(name, _stock("10", "10", "10", "10.05", suspended=(22,)))
    sell, = [r for r in result.orders if r["side"] == "SELL"]
    assert sell["signal_date"] == DAYS[23] and sell["trade_date"] == DAYS[24]
    assert sell["held_at_signal"] == 3 and sell["exit_type"] == "stalled"


def test_profitable_floor_exit_requires_strict_break_of_previous_five_closes():
    # 第六日恰好触及此前五日低点，第七日才跌破。此时仍高于入场价。
    result = _run(FLOOR, _stock("10.20", "10.30", "10.50", "10.60", "10.70", "10.20", "10.19", "10.25"))
    sell, = [r for r in result.orders if r["side"] == "SELL"]
    assert sell["exit_type"] == "floor" and sell["held_at_signal"] == 7
    assert sell["signal_date"] == DAYS[27] and sell["trade_date"] == DAYS[28]
    assert sell["low5"] == D("10.20") and sell["close_t"] == D("10.19")
    assert sell["peak_close"] == D("10.70") and sell["net_pnl"] > 0


@pytest.mark.parametrize("name", [ANCHOR, RECLAIM, FLOOR])
def test_split_aligns_peak_floor_and_entry_before_applying_rules(name):
    split = CorporateAction(SYMBOL, DAYS[22], record_date=DAYS[21], share_listing_date=DAYS[22],
                            transfer_ratio=D(1))
    # 除权后买价 5，峰值 5.50，五日低点 4.85。除权日 5.40 不应误卖。
    result = _run(name, _stock("11", "5.40", "5" if name == FLOOR else "5.06", "5.10", actions=(split,)))
    sell, = [r for r in result.orders if r["side"] == "SELL"]
    assert sell["signal_date"] == DAYS[23] and sell["trade_date"] == DAYS[24]
    assert sell["exit_type"] == ("scratch" if name == FLOOR else "trail")
    assert sell["entry_aligned"] == D(5) and sell["peak_close"] == D("5.50")
    assert sell["low5"] == D("4.85")
    assert sell["quantity"] == 2 * result.orders[0]["quantity"]
