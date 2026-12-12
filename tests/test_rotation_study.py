"""#29 共享资金及披露口径。所有价格与日期为合成数据。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig, DailyBar
from aquant.rotation_study import (
    CASH, END, EXPORT, ROOT, add_result, improves, load_pool, match_positions, monthly_rows, verdict,
)
from aquant.report.rotation_html import _comparison


DAYS = [date(2025, 2, 10) + timedelta(days=i // 5 * 7 + i % 5) for i in range(29)]
A, B = "000001.SZ", "600000.SH"


def stock(code, tail, trigger=20, volume=2_000_000, suspended=()):
    data = []
    last = D(10)
    for i, pair in enumerate([("10", "10")] * 20 + tail):
        opening, closing = map(D, pair)
        trade_volume = 0 if i in suspended else volume if i == trigger else 1_000_000
        data.append(DailyBar(code, DAYS[i], opening, max(opening, closing), min(opening, closing),
                             closing, last, trade_volume, trade_volume * closing, is_suspended=i in suspended))
        last = closing
    return Instrument(BacktestConfig(code, DAYS[0], data[-1].trade_date), data)


def results(instruments, limit=10):
    out = run_portfolio(instruments, "rot_break", limit=limit)
    tables = {k: [] for k in EXPORT}
    row = add_result(tables, 2025, "rot_break", out, {s: s for s in instruments})
    return row, tables


def test_limit_buy_rejection_allows_next_rank_but_never_retries_buy():
    a = stock(A, [("10", "10.5"), ("11.55", "11.5"), ("11", "11")], volume=3_000_000)
    b = stock(B, [("10", "10.5"), ("10", "10"), ("10", "10")])
    row, tables = results({A: a, B: b}, limit=1)
    buys = [r for r in tables["orders"] if r["side"] == "BUY"]
    assert [(r["symbol"], r["status"], r["rank"]) for r in buys] == [(A, "rejected", 1), (B, "filled", 2)]
    assert row["rejected_buys"] == row["buys"] == 1


def test_stop_at_close_sell_delayed_keeps_ranked_signal_out_until_filled():
    # 首日止损，次日开盘跌停。另股同日想买，仍被原仓位占用。
    a = stock(A, [("10", "10.5"), ("10.50", "10.00"), ("9", "9.00"), ("9", "9.00")])
    b = stock(B, [("10", "10"), ("10", "10.5"), ("10.5", "10.5"), ("10.5", "10.5")], trigger=21)
    row, tables = results({A: a, B: b}, limit=1)
    assert [r["status"] for r in tables["orders"]] == ["filled", "rejected", "squeezed", "filled"]
    pair, = tables["closed"]
    assert pair["entry_date"] == pair["exit_signal"] == DAYS[21]
    assert pair["exit_type"] == "stop" and pair["hold_days"] == 2 and pair["delay_days"] == 1
    assert row["squeezed"] == row["rejected_sells"] == 1
    assert row["fee_share"] is row["cost_share"] is None
    assert row["gross_pnl"] == row["net_pnl"] + row["fees"] + row["slippage"]


def test_one_night_switches_symbols_and_counts_unrealized_costs():
    a = stock(A, [("10", "10.5"), ("10.50", "10.00"), ("10", "10")])
    b = stock(B, [("10", "10"), ("10", "10.5"), ("10.5", "10.5")], trigger=21)
    row, tables = results({A: a, B: b}, limit=1)
    assert [(t["side"], t["symbol"]) for t in tables["trades"]] == [("BUY", A), ("SELL", A), ("BUY", B)]
    assert row["avg_hold"] == row["overnight"] == row["end_positions"] == 1
    assert row["slippage"] == sum(D("0.01") * t["quantity"] for t in tables["trades"])
    assert row["gross_pnl"] == -D("0.50") * tables["trades"][0]["quantity"]
    assert tables["holdings"][-1]["entry_date"] == DAYS[22]
    assert tables["holdings"][-1]["symbol"] == B


def test_expiry_and_suspension_keep_original_clock_and_signal_evidence():
    bars = [("10", "10.5")] + [("10.5", "10.5")] * 5
    row, tables = results({A: stock(A, bars, suspended=(24,))})
    pair, = tables["closed"]
    assert pair["exit_type"] == "timeout" and pair["exit_signal"] == DAYS[23]
    assert pair["hold_days"] == 4 and pair["delay_days"] == 1 and row["overdue"] == 1
    assert tables["orders"][-1]["held_at_signal"] == 3
    assert tables["orders"][-1]["signal_date"] == tables["orders"][-2]["signal_date"]
    assert row["max_hold"] == 4


def test_last_day_not_executed_and_zero_activity_month_included():
    row, tables = results({A: stock(A, [("10", "10.5")])})
    assert row["end_buys"] == 1 and row["closed"] == row["trades"] == 0
    assert row["win_rate"] is row["avg_hold"] is row["cost_share"] is None
    assert row["turnover"] == 0 and row["end_equity"] == CASH
    assert [r["month"] for r in tables["monthly"]] == ["2025-02", "2025-03"]
    assert all(r["turnover"] == r["net_pnl"] == 0 for r in tables["monthly"])


def test_unlocked_batches_keep_original_purchase_date():
    daily = [dict(date=d) for d in DAYS[:5]]
    trades = [dict(trade_date=DAYS[0], symbol=A, side="BUY", signal_date=date(2025, 2, 7), rank=2,
                   reason="入场", fill_price=D("10"), quantity=100)]
    for i in [2, 4]:
        trades.append(dict(trade_date=DAYS[i], symbol=A, side="SELL", signal_date=DAYS[1],
                           position_after=50 if i == 2 else 0, quantity=100 if i == 2 else 50, reason="退出",
                           fill_price=9, entry_cost_total=100, exit_proceeds_net=120, dividend_income=1,
                           net_pnl=21, net_return=D("0.21")))
    held = [dict(date=d, symbol=A) for d in DAYS[:4]]
    closed = match_positions(daily, held, trades, {A: "样例"})
    assert [r["entry_date"] for r in closed] == [DAYS[0]] * 2
    assert [r["hold_days"] for r in closed] == [2, 4]
    assert [r["delay_days"] for r in closed] == [0, 2]


def test_month_uses_previous_month_closing_equity_including_dividend_receivable():
    days = [dict(date=date(2026, 1, 30), equity=D("1000100")), dict(date=date(2026, 2, 2), equity=D("1000200"))]
    jan, feb = list(monthly_rows(days, []))
    assert jan["net_pnl"] == feb["net_pnl"] == D("100")
    assert feb["net_return"] == D("1000200") / D("1000100") - 1


@pytest.mark.parametrize("end,won,total,expected", [
    ("1000000.01", 25001, 100000, True), ("1000000.00", 25001, 100000, False),
    ("1000000.01", 2, 8, False), ("1000000.01", 0, 0, False),
])
def test_every_period_both_metrics_strict_even_if_display_equal(end, won, total, expected):
    ref = dict(initial_cash=CASH, end_equity=CASH, wins=1, closed=4, strategy="ma_anchor_break")
    cur = dict(initial_cash=CASH, end_equity=D(end), wins=won, closed=total, strategy="rot_dip")
    assert improves(ref, cur) is expected
    assert all(_comparison(ref, cur)) is expected
    table = [dict(year=y, **r) for y in END for r in (ref, cur)]
    assert verdict(table, "rot_dip") is expected
    assert not verdict(table[:-1], "rot_dip")


def test_frozen_pool_digest(tmp_path):
    inputs = ROOT / "inputs"
    assert len(load_pool(inputs, 2025)) == 351
    assert len(load_pool(inputs, 2026)) == 300
    data = (inputs / "2025.csv").read_text(encoding="utf-8-sig")
    (tmp_path / "2025.csv").write_text(data.replace("000021.SZ", "000022.SZ"), encoding="utf-8")
    with pytest.raises(ValueError, match="输入清单校验失败"):
        load_pool(tmp_path, 2025)
