"""模拟日报须逐日对账，不能把末日信号或拒单写成成交。"""

from copy import deepcopy
from datetime import date
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import PortfolioResult
from aquant.paper_report import build_report


PREV, FIRST, BUY, NEXT = (date(2026, 12, d) for d in (14, 15, 16, 17))
INDEX = {PREV: D(4000), FIRST: D(4040), BUY: D(4242), NEXT: D(4242)}
SYMBOL = "600000.SH"
NAMES = {SYMBOL: "甲|股", "600001.SH": "乙股"}


def daily(day, cash=100000, market=0, receivable=0):
    equity = D(cash) + D(market) + D(receivable)
    return dict(date=day, cash=D(cash), market_value=D(market), receivable=D(receivable),
                equity=equity, drawdown=min(equity / 100000 - 1, D(0)))


def purchase():
    return dict(symbol=SYMBOL, side="BUY", rank=1, signal_date=FIRST, trade_date=BUY,
                status="filled", amount=D("1000"), total_fee=D("5.01"), quantity=100,
                slippage=D("1.00"), fill_price=D("10"), reason="反攻", pool_rank=3)


def lot(day, price):
    return dict(date=day, symbol=SYMBOL, shares=100, close=D(price), market_value=D(price) * 100,
                suspended=False)


def test_first_signal_budget_uses_pool_rank_and_benchmark_has_different_daily_base():
    signal = dict(symbol=SYMBOL, side="BUY", rank=1, signal_date=FIRST, trade_date=None,
                  status="end", pool_rank=3, target_weight=D(".20"), reason="反攻")
    top = [dict(date=FIRST, symbol=SYMBOL, strategy="strong_reclaim", pool_rank=3,
                qualified=1, strength=D(".06"))]
    result = PortfolioResult(daily=[daily(FIRST)], orders=[signal])
    r, md = build_report(result, top, NAMES, INDEX, True)
    assert r["net_return"] == r["daily_return"] == r["index_return"] == D(0)
    assert r["index_daily_return"] == D(".01")
    assert r["pending"][0]["budget"] == D(20000) and not r["trades"]
    assert "干跑" in md and "20,000.00" in md and "第 3 名" in md and r"甲\|股" in md
    r, md = build_report(result, top, NAMES, INDEX, False, last_day=True)
    assert not r["pending"] and r["expired"][0]["status"] == "expired"
    assert "验证期结束" in md and "正式模拟" in md and signal["status"] == "end"


def test_cost_includes_buy_fee_and_dividend_is_not_counted_twice_on_sell_retry():
    rejected = dict(symbol=SYMBOL, side="SELL", status="rejected", rank=None, reason="止跌退出",
                    signal_date=BUY, trade_date=NEXT, detail="跌停")
    result = PortfolioResult(
        daily=[daily(FIRST), daily(BUY, "98994.99", 990), daily(NEXT, "98994.99", 891, 10)],
        holdings=[lot(BUY, "9.90"), lot(NEXT, "8.91")],
        dividends=[dict(symbol=SYMBOL, gross_cash_amount=D(10))],
        orders=[purchase(), rejected, dict(rejected, side="BUY", symbol="600001.SH", rank=1, detail="涨停")],
    )
    before = deepcopy(result)
    r, md = build_report(result, [], NAMES, INDEX, False)
    assert r["total_fees"] == D("5.01") and r["fees"] == 0
    assert r["net_pnl"] == r["holdings"][0]["net_pnl"] == D("-104.01")
    assert r["daily_pnl"] == -89 and r["max_drawdown"] == D("-0.0010401")
    assert r["index_return"] == D(".05") and r["index_daily_return"] == 0
    assert r["holdings"][0]["cost_price"] == D("10.0501")
    order, = r["pending"]
    assert order["retry"] and order["signal_date"] == BUY and order["side"] == "SELL"
    assert "重试卖出" in md and "涨停" in md and "跌停" in md
    assert result == before


def test_closed_fill_and_fees_match_equity():
    sale = dict(symbol=SYMBOL, side="SELL", rank=None, signal_date=BUY, trade_date=NEXT,
                status="filled", amount=D("1020"), total_fee=D("5.52"), quantity=100,
                slippage=D("1.00"), fill_price=D("10.20"), reason="离场", position_after=0,
                entry_cost_total=D("1005.01"), net_pnl=D("9.47"), exit_proceeds_net=D("1014.48"),
                net_return=D("9.47") / D("1005.01"), dividend_income=D(0))
    result = PortfolioResult(daily=[daily(FIRST), daily(BUY, "98994.99", 990), daily(NEXT, "100009.47")],
                             holdings=[lot(BUY, "9.90")], orders=[purchase(), sale])
    r, md = build_report(result, [], NAMES, INDEX, False)
    assert not r["holdings"] and not r["pending"] and "卖出" in md
    assert r["total_fees"] == D("10.53") and r["fees"] == D("5.52")
    assert r["net_pnl"] == D("9.47") and r["max_drawdown"] == D("-0.0001501")
    result.daily[-1]["cash"] += D(".01")
    with pytest.raises(ValueError, match="总权益"):
        build_report(result, [], NAMES, INDEX, False)


@pytest.mark.parametrize("missing", [FIRST, PREV, BUY])
def test_missing_benchmark_blocks_report(missing):
    result = PortfolioResult(daily=[daily(FIRST), daily(BUY)])
    with pytest.raises(ValueError, match="指数收盘"):
        build_report(result, [], NAMES, {k: v for k, v in INDEX.items() if k != missing}, False)
