"""前向账户在每日收盘只看到已到达的行情。所有测试价格均为合成样本。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import Instrument
from aquant.models import BacktestConfig, CorporateAction, DailyBar
from aquant.paper_engine import pending_orders, run
from aquant.rolling import rolling_portfolio
from aquant.rolling_inputs import panel


def weekdays(first, count):
    result = []
    while len(result) < count:
        if first.weekday() < 5:
            result.append(first)
        first += timedelta(days=1)
    return result


DATES = weekdays(date(2026, 11, 17), 25)
POOL = [f"60000{i}.SH" for i in range(7)]
STOCK = POOL[2]


def stock(symbol, dates, changes=None, opens=None):
    bars = []
    for day in dates:
        close = D((changes or {}).get(day, "10"))
        opening = D((opens or {}).get(day, close))
        bars.append(DailyBar(symbol, day, opening, max(opening, close), min(opening, close), close,
                             bars[-1].close if bars else D(10), 100000, 100000 * close, source="synthetic"))
    return Instrument(BacktestConfig(symbol, dates[0], dates[-1]), bars, trading_calendar=dates)


def market(n, *, reject_buy=False):
    dates = DATES[:20+n]
    d1, d2, d3, d4, d5 = DATES[20:]
    prices = {DATES[19]: "9.70", d1: "10.40", d2: "10.20", d3: "10.00", d4: "9.50", d5: "9.60"}
    opens = {d2: "11.44" if reject_buy else "9.99", d4: "9.00", d5: "9.49"}
    changes = [{d1: "10.9"}, {d1: "10.8"}, prices, {d1: "10.6"}, {d1: "10.5"},
               {DATES[19]: "9.7", d1: "10.11"}, {}]
    spans = [stock(s, dates, c, opens if s == STOCK else None) for s, c in zip(POOL, changes)]
    return spans, {2026: set(POOL)}, dates[20:]


def test_same_year_warmup_not_booked_and_rank_three_is_not_reweighted():
    account, leaders = run(*market(1))
    assert len(account.daily) == 1 and account.daily[0]["equity"] == D("100000")
    assert len(leaders) == 5 and [r["pool_rank"] for r in leaders if r["qualified"]] == [3]
    order, = pending_orders(account)
    assert order["symbol"] == STOCK and order["target_weight"] == D(".20")
    assert order["pool_rank"] == 3 and order["rank"] == 1 and order["trade_date"] is None
    assert order["status"] == "pending" and not order["retry"]
    assert account.orders[0]["status"] == "end"

    tomorrow, _ = run(*market(2))
    buy, = tomorrow.orders
    assert buy["signal_date"] == DATES[20] and buy["trade_date"] == DATES[21]
    assert (buy["fill_price"], buy["quantity"], buy["total_fee"]) == (10, 2000, D("6.20"))
    assert tomorrow.holdings[0]["sellable"] == 0
    assert account.daily == tomorrow.daily[:1]


def test_blocked_buys_expire_but_exit_retries_keep_original_signal():
    failed, _ = run(*market(2, reject_buy=True))
    assert failed.orders[0]["status"] == "rejected" and not pending_orders(failed)
    at_exit, _ = run(*market(3))
    sell, = pending_orders(at_exit)
    assert sell["exit_type"] == "scratch" and not sell["retry"]
    blocked, _ = run(*market(4))
    assert "LIMIT_DOWN" in blocked.orders[-1]["detail"]
    retry, = pending_orders(blocked)
    assert retry["retry"] and retry["signal_date"] == sell["signal_date"] == DATES[22]
    assert retry["trade_date"] is None
    final, _ = run(*market(5))
    sale = final.orders[-1]
    assert sale["status"] == "filled" and sale["signal_date"] == DATES[22]
    assert sale["fill_price"] == D("9.48") and not pending_orders(final)
    assert final.daily[-1]["equity"] == D("100000") + sale["net_pnl"]
    for prefix in (at_exit, blocked):
        assert prefix.daily == final.daily[:len(prefix.daily)]


def test_year_end_exit_known_before_next_open_matches_frozen_replay():
    dec = weekdays(date(2026, 12, 1), 23)[-22:]
    jan = [date(2027, 1, 4)]
    changes = {dec[-3]: "9.70", dec[-2]: "10.40", dec[-1]: "10.20", jan[0]: "10.10"}
    pools = {2026: set(POOL), 2027: set(POOL) - {STOCK} | {"600007.SH"}}

    def members(dates):
        return [stock(s, dates, changes if s == STOCK else {}, {dec[-1]: "9.99"}) for s in POOL]

    end, _ = run(members(dec), pools, dec[20:])
    pending, = pending_orders(end)
    assert pending["exit_type"] == "rebalance" and pending["signal_date"] == dec[-1]
    spans = members(dec+jan) + [stock("600007.SH", dec[-20:]+jan, {dec[-1]: "9.70", jan[0]: "10.40"})]
    days = dec[20:] + jan
    result, leaders = run(spans, pools, days)
    assert result.daily[:2] == end.daily
    assert result.orders[1]["trade_date"] == jan[0] and result.orders[1]["exit_type"] == "rebalance"
    assert pending_orders(result)[0]["symbol"] == "600007.SH"
    assert not any(r["symbol"] == STOCK and r["date"] == jan[0] for r in leaders)
    _, prior = panel(spans, pools, days)
    frozen = rolling_portfolio(spans, pools, "c_weight", prior)
    assert frozen.daily[-3:] == result.daily
    assert frozen.orders == result.orders and frozen.holdings == result.holdings


def test_outgoing_final_close_does_not_create_buy():
    dec = weekdays(date(2026, 12, 1), 23)[-21:]
    pools = {2026: set(POOL), 2027: set(POOL) - {STOCK}}
    changes = {dec[-2]: "9.70", dec[-1]: "10.40"}
    spans = [stock(s, dec, changes if s == STOCK else {}) for s in POOL]
    account, leaders = run(spans, pools, dec[-1:])
    assert any(r["symbol"] == STOCK and r["qualified"] for r in leaders)
    assert not account.orders


def test_missing_data_fee_change_or_future_bar_stops_the_account():
    spans, pools, days = market(2)
    with pytest.raises(ValueError, match="缺少在池证券"):
        run(spans[:-1], pools, days)
    with pytest.raises(ValueError, match="交易日历"):
        run(spans, pools, days[:-1])
    with pytest.raises(ValueError, match="预热"):
        run(spans, pools, days[1:])
    cfg = replace(spans[0].config, slippage_ticks=0)
    spans[0] = replace(spans[0], config=cfg)
    with pytest.raises(ValueError, match="滑点"):
        run(spans, pools, days)


def test_partial_exit_after_share_distribution_keeps_only_locked_remainder():
    action = CorporateAction(STOCK, ex_date=DATES[23], record_date=DATES[22],
                             share_listing_date=DATES[24], bonus_ratio=D("0.1"))

    def with_distribution(n):
        spans, pools, days = market(n)
        spans[2] = replace(spans[2], corp_actions=[action])
        return run(spans, pools, days)[0]

    first = with_distribution(4)
    assert first.orders[-1]["quantity"] == 2000 and first.orders[-1]["position_after"] == 200
    retry, = pending_orders(first)
    assert retry["retry"] and retry["signal_date"] == DATES[22]
    assert not {"quantity", "amount", "total_fee", "net_pnl"}.intersection(retry)
    final = with_distribution(5)
    assert final.orders[-1]["quantity"] == 200 and final.orders[-1]["position_after"] == 0
    assert final.orders[-1]["signal_date"] == DATES[22] and not pending_orders(final)
