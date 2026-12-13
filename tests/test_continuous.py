"""用合成开盘价、收盘价和成交额核对 #41 的跨年共享账户。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import Instrument
from aquant.models import BacktestConfig, DailyBar
from aquant.rolling import rolling_portfolio
from aquant.strength import build_panel


DROP, KEEP, PENDING, NEW = "600000.SH", "600001.SH", "600002.SH", "600003.SH"
ANCHOR = "ma_anchor_break"


def _month(start):
    return [start + timedelta(days=i // 5 * 7 + i % 5) for i in range(20)]


WARM = _month(date(2022, 12, 5))
DEC = _month(date(2023, 12, 4))
JAN = [date(2024, 1, 2), date(2024, 1, 3)]


def _stock(symbol, dates, closes, opens=None, volumes=None, base="10"):
    bars = []
    for day in dates:
        close = D(closes.get(day, base))
        opening = D((opens or {}).get(day, close))
        volume = (volumes or {}).get(day, 100_000)
        bars.append(DailyBar(symbol, day, opening, max(opening, close), min(opening, close),
                             close, bars[-1].close if bars else None, volume, volume * close,
                             source="synthetic"))
    return Instrument(BacktestConfig(symbol, dates[0], dates[-1]), bars, trading_calendar=dates)


def test_rebalance_sells_first_and_carries_positions_cash_and_pending_buy():
    # 年末最后一个开盘同时买入两只，另一个留池标的在当日收盘才触发买单。
    dates = WARM + DEC + JAN
    held = {DEC[-2]: "10.10", DEC[-1]: "10.10"}
    dropped = _stock(DROP, dates[:-1], {**held, JAN[0]: "9.40"}, {DEC[-1]: "9.99", JAN[0]: "9.51"})
    kept = _stock(KEEP, dates, {**held, **dict.fromkeys(JAN, "10.10")}, {DEC[-1]: "9.99"})
    pending = _stock(PENDING, dates, dict.fromkeys([DEC[-1], *JAN], "10.10"), {JAN[0]: "9.99"})
    eligible = {2023: {DROP, KEEP, PENDING}, 2024: {KEEP, PENDING}}
    result = rolling_portfolio([pending, kept, dropped], eligible, ANCHOR)

    assert [r["date"] for r in result.daily] == DEC + JAN
    assert result.daily[0]["cash"] == result.daily[0]["equity"] == D("100000")
    assert [(o["symbol"], o["side"], o["trade_date"]) for o in result.orders] == [
        (DROP, "BUY", DEC[-1]), (KEEP, "BUY", DEC[-1]),
        (DROP, "SELL", JAN[0]), (PENDING, "BUY", JAN[0]),
    ]
    a, b, sale, buy = result.orders
    assert all(o["status"] == "filled" and o["commission"] == 5 for o in result.orders)
    assert all(o["quantity"] == 1000 and o["fill_price"] == 10 and o["total_fee"] == D("5.10")
               for o in (a, b, buy))
    assert sale["signal_date"] == buy["signal_date"] == DEC[-1]
    assert sale["trigger"] == "exit" and sale["exit_type"] == "rebalance"
    assert (sale["raw_open"], sale["fill_price"], sale["quantity"]) == (D("9.51"), D("9.50"), 1000)
    assert (sale["stamp_tax"], sale["transfer_fee"], sale["total_fee"]) == (D("4.75"), D(".10"), D("9.85"))
    assert sale["entry_cost_total"] == D("10005.10") and sale["net_pnl"] == D("-514.95")

    # 跳空低开后按新权益重算预算会少买一手。原订单仍用前一日的收盘权益。
    before, after = result.daily[-3:-1]
    assert before["equity"] == D("100189.80") and before["cash"] == D("79989.80")
    assert sale["cash_after"] == D("89479.95")
    assert after["cash"] == buy["cash_after"] == D("79474.85")
    assert after["equity"] == D("99674.85") and after["nav"] == D(".9967485")
    assert after["drawdown"] == after["equity"] / before["equity"] - 1
    assert {(h["symbol"], h["shares"], h["sellable"]) for h in result.holdings if h["date"] == JAN[0]} == {
        (KEEP, 1000, 1000), (PENDING, 1000, 0),
    }


def test_new_member_uses_december_only_for_warmup():
    incumbent = _stock(KEEP, WARM + DEC + JAN, {})
    new = _stock(NEW, DEC + JAN, {DEC[-1]: "10.10", JAN[0]: "10.20", JAN[1]: "10.20"},
                 {JAN[1]: "9.99"}, {JAN[0]: 200_000})
    result = rolling_portfolio([new, incumbent], {2023: {KEEP}, 2024: {NEW, KEEP}}, ANCHOR)
    assert all(row["positions"] == 0 and row["cash"] == 100_000 for row in result.daily[:-1])
    buy, = result.orders
    assert (buy["symbol"], buy["signal_date"], buy["trade_date"]) == (NEW, JAN[0], JAN[1])
    assert buy["trigger"] == "extra" and buy["quantity"] == 1000


def test_outgoing_stock_cannot_queue_a_new_buy_on_its_last_close():
    dropped = _stock(DROP, WARM + DEC + JAN[:1], {DEC[-1]: "10.10", JAN[0]: "10.10"})
    kept = _stock(KEEP, WARM + DEC + JAN, {})
    result = rolling_portfolio([dropped, kept], {2023: {DROP, KEEP}, 2024: {KEEP}}, "ma_cross")
    assert not result.orders and not result.holdings
    assert result.daily[-1]["cash"] == 100_000


def test_blocked_rebalance_requires_a_later_quote_and_preserves_the_original_signal():
    # 首日以跌停价开盘，不能直接删掉调出仓位，也不能拿收盘反弹价代替开盘价。
    dates = WARM + DEC + JAN
    closes = {DEC[-2]: "10.10", DEC[-1]: "10.10", JAN[0]: "9.50", JAN[1]: "9.60"}
    opens = {DEC[-1]: "9.99", JAN[0]: "9.09", JAN[1]: "9.51"}
    kept = _stock(KEEP, dates, {})
    eligible = {2023: {DROP, KEEP}, 2024: {KEEP}}
    with pytest.raises(ValueError, match="后续行情不足"):
        rolling_portfolio([_stock(DROP, dates[:-1], closes, opens), kept], eligible, ANCHOR)

    result = rolling_portfolio([_stock(DROP, dates, closes, opens), kept], eligible, ANCHOR)
    buy, blocked, sold = result.orders
    assert blocked["trade_date"] == JAN[0] and blocked["status"] == "rejected"
    assert "LIMIT_DOWN_OPEN" in blocked["detail"]
    assert result.daily[-2]["positions"] == 1 and result.daily[-2]["cash"] == buy["cash_after"]
    assert blocked["signal_date"] == sold["signal_date"] == DEC[-1]
    assert blocked["exit_type"] == sold["exit_type"] == "rebalance"
    assert sold["trade_date"] == JAN[1] and sold["quantity"] == buy["quantity"]
    assert result.daily[-1]["positions"] == 0 and result.daily[-1]["equity"] == 100_000 + sold["net_pnl"]


@pytest.mark.parametrize("name,shares,fee", [
    ("ma_cross", 1000, "5.10"), (ANCHOR, 1000, "5.10"), ("c_weight", 2400, "7.44"),
])
def test_frozen_allocations_round_to_lots_in_independent_accounts(name, shares, fee):
    stock = _stock(KEEP, DEC + JAN, {DEC[-1]: "9.70", JAN[0]: "10.40", JAN[1]: "10.40"},
                   {JAN[1]: "9.99"}, {JAN[0]: 200_000})
    _, leaders = build_panel({KEEP: stock})
    result = rolling_portfolio([stock], {2024: {KEEP}}, name, leaders=leaders)
    buy, = result.orders
    assert buy["quantity"] == shares and buy["total_fee"] == D(fee)
    assert result.daily[-1]["cash"] == 100_000 - shares * D("10") - D(fee)


def test_golden_cross_rejects_unaffordable_lot_without_charging_fees():
    # 缩量金叉只触发原规则。全账户够买，但 10% 的预算不足一手。
    stock = _stock(KEEP, DEC + JAN, {JAN[0]: "101.10", JAN[1]: "101.10"},
                   {JAN[1]: "101"}, {JAN[0]: 50_000}, base="101")
    result = rolling_portfolio([stock], {2024: {KEEP}}, "ma_cross")
    rejected, = result.orders
    assert rejected["trigger"] == "golden" and rejected["trade_date"] == JAN[1]
    assert rejected["status"] == "rejected" and "INSUFFICIENT_CASH" in rejected["detail"]
    assert not result.holdings
    assert all(row["cash"] == row["equity"] == 100_000 for row in result.daily)
