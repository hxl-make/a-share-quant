"""#43 在人工价量上核验同股冲突、共享队列、名额和逐分裁决。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.duo_engine import shared_portfolio
from aquant.engine.portfolio import Instrument
from aquant.models import BacktestConfig, CorporateAction, DailyBar
from aquant.rolling import rolling_portfolio
from aquant.strength import build_panel


E, ANCHOR = "c_weight", "ma_anchor_break"
WARM = [date(2023, 12, 4) + timedelta(days=i // 5 * 7 + i % 5) for i in range(20)]
JAN = [date(2024, 1, d) for d in (2, 3, 4, 5, 8)]


def _stock(index, closes, *, prior="10", opens=None, volumes=None):
    symbol = f"600{index:03}.SH"
    days = WARM + JAN[:len(closes)]
    prices = [D(10)] * 19 + list(map(D, (prior, *closes)))
    bars = []
    for i, (day, price) in enumerate(zip(days, prices, strict=True)):
        opening = D((opens or {}).get(day, price))
        volume = (volumes or {}).get(day, 100_000)
        bars.append(DailyBar(symbol, day, opening, max(price, opening), min(price, opening),
                             price, prices[i - 1] if i else None, volume, volume * price,
                             source="synthetic"))
    return Instrument(BacktestConfig(symbol, days[0], days[-1]), bars, trading_calendar=days)


def _inputs(stocks):
    pool = {s.config.symbol: s for s in stocks}
    _, leaders = build_panel(pool)
    return {2024: set(pool)}, [r for r in leaders if r["strategy"] == "strong_reclaim"]


def _run(stocks, name="shared"):
    eligible, leaders = _inputs(stocks)
    return shared_portfolio(stocks, eligible, name, leaders)


def test_same_buy_can_fill_in_both_independent_sleeves_without_moving_cash():
    x = _stock(0, ["10.40", "10.40"], prior="9.70", opens={JAN[1]: "9.99"})
    eligible, leaders = _inputs([x])
    e, trend = [rolling_portfolio([x], eligible, name, leaders, initial_cash=D("50000.00"))
                for name in (E, ANCHOR)]
    assert e.daily[0]["cash"] == trend.daily[0]["cash"] == D("50000")
    assert e.orders[0]["quantity"] == 1200 and trend.orders[0]["quantity"] == 500
    assert e.orders[0]["commission"] == trend.orders[0]["commission"] == 5
    assert e.daily[-1]["equity"] + trend.daily[-1]["equity"] == D("100669.83")


@pytest.mark.parametrize("name", ["shared", "reserve"])
def test_e_has_priority_over_larger_turnover_but_keeps_original_pool_rank(name):
    # 榜首没有前一日大跌，只有突破信号。反攻在全池第二，先买却仍用 22%。
    high = _stock(1, ["10.90", "10.90"], opens={JAN[1]: "9.99"}, volumes={JAN[0]: 400_000})
    both = _stock(2, ["10.40", "10.40"], prior="9.70", opens={JAN[1]: "9.99"})
    result, conflicts = _run([high, both], name)
    first, second = result.orders
    assert (first["owner"], first["rank"], first["pool_rank"]) == (E, 1, 2)
    assert (first["target_weight"], first["quantity"]) == (D(".22"), 2200)
    assert (second["owner"], second["rank"], second["quantity"]) == (ANCHOR, 2, 1000)
    assert second["cash_after"] == D(100_000) - D("22006.82") - D("10005.10")
    tie, = conflicts
    assert (tie["symbol"], tie["reason"], tie["chosen"], tie["blocked"]) == (
        both.config.symbol, "both", E, ANCHOR)
    assert {h["owner"] for h in result.holdings} == {E, ANCHOR}


def test_e_rejection_does_not_restore_the_discarded_breakout():
    x = _stock(0, ["10.40", "10.40", "10.40"], prior="9.70", opens={JAN[1]: "11.44"})
    result, conflicts = _run([x])
    order, = result.orders
    assert order["owner"] == E and order["status"] == "rejected"
    assert "LIMIT_UP_OPEN" in order["detail"] and conflicts[0]["reason"] == "both"
    assert all(d["cash"] == D(100000) and d["positions"] == 0 for d in result.daily)


def test_owner_exit_beats_challenger_and_stays_pending_after_limit_down():
    # 买入日收盘再次创新高，但没有超过含滑点的 E 买价。突破想买，E 要卖。
    x = _stock(0, ["10.40", "10.45", "10.20", "10.20"], prior="9.70",
               opens={JAN[1]: "10.44", JAN[2]: "9.41"}, volumes={JAN[1]: 300_000})
    result, conflicts = _run([x])
    assert [(r["date"], r["reason"]) for r in conflicts] == [(JAN[0], "both"), (JAN[1], "exit")]
    buy, rejected, sold = result.orders
    assert buy["fill_price"] == D("10.45")
    assert rejected["status"] == "rejected" and "LIMIT_DOWN_OPEN" in rejected["detail"]
    assert rejected["signal_date"] == sold["signal_date"] == JAN[1]
    assert sold["exit_type"] == "scratch" and sold["trade_date"] == JAN[3]
    assert all(o["owner"] == E for o in result.orders)
    assert result.daily[-1]["equity"] == D(100000) + sold["net_pnl"]


def test_original_breakout_owner_keeps_holding_when_e_qualifies():
    x = _stock(0, ["10.50", "10.10", "10.60", "10.40"], opens={JAN[1]: "9.99"})
    result, conflicts = _run([x])
    collision, = conflicts
    assert (collision["reason"], collision["chosen"], collision["blocked"]) == ("held", ANCHOR, E)
    assert len(result.orders) == 1 and result.orders[0]["owner"] == ANCHOR
    assert all(h["owner"] == ANCHOR and h["shares"] == 1000 for h in result.holdings)


@pytest.mark.parametrize("name,limit,status", [("shared", 10, "squeezed"), ("reserve", 5, "filled")])
def test_trend_slot_cap_decides_whether_tomorrows_e_can_enter(name, limit, status):
    trend = [_stock(i, ["10.10"] * 3, opens={JAN[1]: "9.99"}, volumes={JAN[0]: 200_000 + i})
             for i in range(11)]
    late = _stock(20, ["9.70", "10.40", "10.40"], opens={JAN[2]: "9.99"})
    result, _ = _run([*trend, late], name)
    fills = [r for r in result.orders if r["owner"] == ANCHOR and r["status"] == "filled"]
    assert [r["symbol"] for r in fills] == [x.config.symbol for x in trend[::-1][:limit]]
    assert result.daily[1]["positions"] == limit
    e, = [r for r in result.orders if r["owner"] == E]
    assert e["status"] == status and e["trade_date"] == JAN[2]
    assert result.daily[2]["positions"] == limit + (status == "filled")
    assert all(r["side"] == "BUY" for r in result.orders)


@pytest.mark.parametrize("sale,expected", [
    (None, "squeezed"), ("rejected", "squeezed"), ("filled", "filled"),
])
def test_no_fallback_on_full_e_book_and_only_completed_exits_free_slots(sale, expected):
    # 当天先买满 E 五只。下一日第六只双触发，突破仍有名额，但不可改派给突破。
    first = [_stock(i, ["10.40", "10" if sale and i == 0 else "10.40", "10"], prior="9.70",
                    opens={JAN[1]: "9.99", JAN[2]: "9" if i == 0 and sale == "rejected" else "10"})
             for i in range(5)]
    late = _stock(5, ["9.70", "10.40", "10.40"], opens={JAN[2]: "9.99"})
    result, conflicts = _run([*first, late])
    early = [o for o in result.orders if o["trade_date"] == JAN[1]]
    assert [o["quantity"] for o in early] == [2400, 2200, 2000, 1800, 1500]
    assert result.daily[1]["positions"] == 5
    next_open = [o for o in result.orders if o["trade_date"] == JAN[2]]
    assert [o["side"] for o in next_open] == (["SELL", "BUY"] if sale else ["BUY"])
    if sale:
        assert next_open[0]["status"] == sale
    assert next_open[-1]["owner"] == E and next_open[-1]["status"] == expected
    assert any(r["symbol"] == late.config.symbol and r["reason"] == "both" for r in conflicts)
    assert result.daily[2]["positions"] == 5 and result.daily[2]["cash"] >= 0


def test_dividend_belongs_to_entry_owner_and_cash_waits_for_pay_date():
    x = _stock(0, ["10.40", "10.40", "10.30", "10.30"], prior="9.70", opens={JAN[1]: "9.99"})
    dividend = CorporateAction(x.config.symbol, JAN[2], record_date=JAN[1], pay_date=JAN[3],
                               cash_div_per_share=D(".10"))
    result, _ = _run([replace(x, corp_actions=[dividend])])
    event, = result.dividends
    assert event["owner"] == E and event["gross_cash_amount"] == D("240")
    ex, pay = result.daily[-2:]
    assert ex["receivable"] == pay["paid"] == D("240")
    assert pay["cash"] - ex["cash"] == D("240") and ex["equity"] == pay["equity"]


@pytest.mark.parametrize("end,dd,label", [
    ("113684.31", "-.20", "未通过"),
    ("113684.30", "-.10", "未通过"),
    ("113684.32", "-.3044641047836674300942620495", "通过"),
    ("113684.32", "-.304465", "风险换收益"),
])
def test_strict_equity_and_full_precision_drawdown(end, dd, label):
    from aquant.duo_study import verdict

    assert verdict(D(end), D(dd), D("113684.31"), D("-.3044641047836674300942620495")) == label
