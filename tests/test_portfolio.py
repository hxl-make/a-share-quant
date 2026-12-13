"""用合成行情检验共享资金账本。所有意图均由真实策略在收盘时生成。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.ledger import DailyLedgerEngine
from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig, CorporateAction, DailyBar
from aquant.strategies.ma_cross import MaCrossStrategy


A, B, C = "000001.SZ", "000002.SZ", "600000.SH"
DAYS = tuple(date(2025, 2, 10) + timedelta(days=i // 5 * 7 + i % 5) for i in range(30))


def _stock(symbol, *tail, prev="10", opens=None, volumes=None, actions=(), suspended=()):
    """前 19 日平盘，prev 是第 20 日收盘。tail 从首个可触发日（下标 20）开始。"""
    bars = []
    previous = D("10")
    for i, price in enumerate(["10"] * 19 + [prev, *tail]):
        close = D(price)
        opening = D((opens or {}).get(i, price))
        volume = 0 if i in suspended else (volumes or {}).get(i, 1_000_000)
        bars.append(DailyBar(
            symbol=symbol, trade_date=DAYS[i], preclose=previous,
            open=opening, high=max(opening, close), low=min(opening, close), close=close,
            volume=volume, amount=close * volume, is_suspended=i in suspended, source="synthetic",
        ))
        previous = close
    config = BacktestConfig(symbol, DAYS[0], bars[-1].trade_date)
    return Instrument(config, bars, corp_actions=actions)


def test_default_budget_ten_slots_and_last_lot_must_leave_room_for_fees():
    # 乱序输入。同额时按代码升序，买价 9.99 加一档滑点，每手 1,000 元。
    symbols = [f"600{i:03d}.SH" for i in range(11)]
    stocks = {s: _stock(s, "10.10", "9.99") for s in reversed(symbols)}
    result = run_portfolio(stocks, name="ma_cross")
    assert [o["symbol"] for o in result.orders] == symbols
    assert [o["rank"] for o in result.orders] == list(range(1, 12))
    assert [o["status"] for o in result.orders] == ["filled"] * 10 + ["squeezed"]
    assert [o["quantity"] for o in result.orders[:10]] == [10_000] * 9 + [9_900]
    cash = D("1000000.00")
    for order in result.orders[:10]:
        assert order["fill_price"] == D("10.00")
        assert order["amount"] == order["quantity"] * D("10.00")
        cash -= order["amount"] + order["total_fee"]
        assert order["cash_after"] == cash >= 0
    day = result.daily[-1]
    assert (day["positions"], day["buys"], day["squeezed"]) == (10, 10, 1)
    assert day["cash"] == cash
    assert day["equity"] == cash + D("9.99") * 99_900
    assert day["nav"] == day["equity"] / D("1000000.00")
    assert day["drawdown"] == day["nav"] - 1
    assert day["usage"] == day["market_value"] / day["equity"]
    assert {h["symbol"] for h in result.holdings} == set(symbols[:10])
    assert all(h["sellable"] == 0 for h in result.holdings)


def test_rank_uses_signal_turnover_and_rejected_buy_frees_slot_without_retry():
    # C 的 T 日成交额最大，次日涨停开盘后回落。A、B 在 T 同额，B 次日放量。
    stocks = {
        B: _stock(B, "10.10", "10.10", "10.10", volumes={21: 4_000_000}),
        A: _stock(A, "10.10", "10.10", "10.10"),
        C: _stock(C, "10.10", "10.10", "10.10", opens={21: "11.11"}, volumes={20: 2_000_000}),
    }
    result = run_portfolio(stocks, name="ma_cross", limit=1)
    assert [(o["symbol"], o["rank"], o["status"]) for o in result.orders] == [
        (C, 1, "rejected"), (A, 2, "filled"), (B, 3, "squeezed"),
    ]
    assert [o["signal_amount"] for o in result.orders] == [20_200_000, 10_100_000, 10_100_000]
    assert "LIMIT_UP_OPEN" in result.orders[0]["detail"]
    assert all((o["signal_date"], o["trade_date"]) == (DAYS[20], DAYS[21]) for o in result.orders)
    assert [(h["date"], h["symbol"], h["sellable"]) for h in result.holdings] == [
        (DAYS[21], A, 0), (DAYS[22], A, result.orders[1]["quantity"]),
    ]


def test_rejected_exit_keeps_slot_then_releases_proceeds_before_next_buy():
    # C 入场当日收盘止损。次日开盘跌停，A 被挤出。再下一日卖 C，资金可买 B。
    stocks = {
        A: _stock(A, "10", "10.10", "10.10", "10.10"),
        B: _stock(B, "10", "10", "10.10", "9.99"),
        C: _stock(C, "10.10", "9.10", "9", "9.75", opens={21: "9.99", 22: "8.19"}),
    }
    result = run_portfolio(stocks, name="ma_cross", limit=1, weight=D("0.90"))
    assert [(o["symbol"], o["side"], o["status"]) for o in result.orders] == [
        (C, "BUY", "filled"), (C, "SELL", "rejected"), (A, "BUY", "squeezed"),
        (C, "SELL", "filled"), (B, "BUY", "filled"),
    ]
    entry, rejected, _, sold, bought = result.orders
    assert "LIMIT_DOWN_OPEN" in rejected["detail"]
    assert rejected["signal_date"] == sold["signal_date"] == DAYS[21]
    assert rejected["trade_date"] == DAYS[22]
    assert sold["trade_date"] == bought["trade_date"] == DAYS[23]
    assert sold["trigger"] == "exit"
    assert sold["quantity"] == entry["quantity"] == 90_000
    signal = result.daily[22]
    assert signal["cash"] == entry["cash_after"] < bought["amount"]
    assert sold["cash_after"] == signal["cash"] + sold["amount"] - sold["total_fee"]
    assert bought["cash_after"] == sold["cash_after"] - bought["amount"] - bought["total_fee"]
    # B 的预算按 T 日组合权益确定，T+1 卖出跳空只改变可用现金。
    assert bought["amount"] <= signal["equity"] * D("0.90") < bought["amount"] + 1_000
    assert result.daily[-1]["positions"] == 1
    assert result.daily[-1]["cash"] == bought["cash_after"]


def test_anchor_attribution_and_final_day_signals_have_no_execution():
    def universe(*future):
        return {
            A: _stock(A, "10.20", *future, prev="10.10"),  # 昨日已是多头
            B: _stock(B, "10.10", *future),
            C: _stock(C, "10.10", *future, volumes={20: 500_000}),
        }

    truncated = run_portfolio(universe(), name="ma_anchor_break")
    full = run_portfolio(universe("10.10"), name="ma_anchor_break")
    assert truncated.daily == full.daily[:21]
    assert truncated.holdings == []
    for result in (truncated, full):
        assert [(o["symbol"], o["rank"], o["trigger"]) for o in result.orders] == [
            (A, 1, "extra"), (B, 2, "both"), (C, 3, "golden"),
        ]
        assert all(o["signal_date"] == DAYS[20] for o in result.orders)
    assert all(o["trade_date"] is None and o["status"] == "end" for o in truncated.orders)
    assert all(o["trade_date"] == DAYS[21] and o["status"] == "filled" for o in full.orders)
    assert all(o["quantity"] == 9_800 for o in full.orders)


def test_dividend_paid_after_exit_and_single_symbol_matches_ledger():
    dividend = CorporateAction(A, record_date=DAYS[21], ex_date=DAYS[22],
                               pay_date=DAYS[25], cash_div_per_share=D("0.20"))
    stock = _stock(A, "10.10", "10", "9.80", "9", "9", "9", "9",
                   opens={21: "9.99"}, actions=(dividend,))
    reference = DailyLedgerEngine().run(stock.config, MaCrossStrategy(), stock.bars, stock.corp_actions)
    result = run_portfolio({A: stock}, name="ma_cross", limit=1, weight=D("0.5"),
                           initial_cash=stock.config.initial_cash)
    assert len(reference.trades) == len(result.orders) == 2
    for day, baseline in zip(result.daily, reference.daily_equity, strict=True):
        assert (day["date"], day["cash"], day["receivable"], day["market_value"], day["equity"]) == (
            baseline.trade_date, baseline.cash, baseline.receivable_dividend, baseline.market_value, baseline.equity,
        )
    for order, trade in zip(result.orders, reference.trades, strict=True):
        for key in ("signal_date", "trade_date", "side", "quantity", "fill_price", "amount",
                    "commission", "transfer_fee", "stamp_tax", "total_fee", "cash_after", "position_after"):
            assert order[key] == getattr(trade, key)
    buy, sell = result.orders
    assert sell["trade_date"] == DAYS[24]
    assert sell["net_pnl"] == reference.closed_trades[0].net_pnl
    assert sell["net_return"] == reference.closed_trades[0].net_return
    income = buy["quantity"] * D("0.20")
    assert result.daily[22]["entitled"] == result.daily[24]["receivable"] == income
    assert sum(row["paid"] for row in result.daily) == result.daily[25]["paid"] == income
    assert result.daily[-1]["cash"] == sell["cash_after"] + income
    assert result.daily[-1]["cash"] - stock.config.initial_cash == sell["net_pnl"]


def test_suspended_stock_dividend_funds_another_symbol_only_on_pay_date():
    # 首笔余款 969.31 元。除息日新增的 1,980 元应收不可买 A，次日到账后可以买 B。
    dividend = CorporateAction(C, record_date=DAYS[21], ex_date=DAYS[22],
                               pay_date=DAYS[23], cash_div_per_share=D("0.20"))
    stocks = {
        A: _stock(A, "10", "10.10", "9.99", "9.99"),
        B: _stock(B, "10", "10", "10.10", "9.99"),
        C: _stock(C, "10.10", "10", "10", "9.80", opens={21: "9.99"},
                  actions=(dividend,), suspended=(22,)),
    }
    result = run_portfolio(stocks, initial_cash=D("100000"), limit=2, weight=D("1"))
    assert [(o["symbol"], o["status"]) for o in result.orders] == [
        (C, "filled"), (A, "rejected"), (B, "filled"),
    ]
    ex, pay = result.daily[-2:]
    assert ex["cash"] == D("969.31")
    assert ex["receivable"] == pay["paid"] == D("1980")
    assert pay["receivable"] == 0
    held, = [h for h in result.holdings if h["date"] == DAYS[22]]
    assert held["suspended"] and held["close"] == D("9.80")
    assert ex["equity"] == result.daily[21]["equity"]
    buy = result.orders[-1]
    assert buy["quantity"] == 200
    assert pay["cash"] == ex["cash"] + pay["paid"] - buy["amount"] - buy["total_fee"]


def test_stop_on_last_close_does_not_liquidate_or_duplicate_fill():
    stock = _stock(A, "10.10", "9.10", opens={21: "9.99"})
    result = run_portfolio({A: stock})
    buy, stop = result.orders
    assert (stop["side"], stop["status"], stop["signal_date"]) == ("SELL", "end", DAYS[21])
    assert stop["trade_date"] is None and "net_pnl" not in stop
    assert result.daily[-1]["sells"] == 0
    assert result.holdings[-1]["shares"] == buy["quantity"]


def test_inconsistent_calendars_cannot_silently_truncate_portfolio():
    with pytest.raises(ValueError, match="交易日历"):
        run_portfolio({A: _stock(A, "10.10"), B: _stock(B, "10.10", "10.20")}, name="ma_cross")
