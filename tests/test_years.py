"""#41 连续复利、实际整手与佣金增量，成分和退出快照完整性。"""

from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest

from aquant.rolling_inputs import exit_bars
from aquant.years_data import ROOT, constituents
from aquant.years_study import annual, impact, tag_year


def test_annual_returns_carry_actual_previous_balance_and_reset_only_local_peak():
    keys = {2023: {"x"}, 2024: {"x", "y"}}
    group = dict(orders=[], closed=[], daily=[
        dict(year=y, equity=D(v), positions=0) for y, v in [
            (2023, 120000), (2023, 80000), (2024, 72000), (2024, 90000)]
    ])
    a, b = annual("ma_cross", group, keys)
    assert a["initial_cash"] == D("100000.00") and a["net_return"] == D("-.2")
    assert b["initial_cash"] == a["end_equity"] == D(80000)
    assert b["max_drawdown"] == D("-.10")
    assert b["net_return"] == D(".125") and b["symbols"] == 2
    assert (1+a["net_return"])*(1+b["net_return"]) == D(".9")
    assert a["net_pnl"] + b["net_pnl"] == D("-10000")
    assert b["win_rate"] is None and b["payoff"] is None


def test_minimum_uplift_is_increment_only_and_rejections_are_separate():
    buys = [dict(side="BUY", status="filled", amount=D(x), commission=D(c)) for x, c in
            [(10000, 5), (16666, 5), (20000, 6)]]
    buys += [dict(side="BUY", status="rejected", detail=msg)
             for msg in ["INSUFFICIENT_CASH · 买不起一手", "LIMIT_UP"]]
    assert impact(buys, []) == dict(lot_rejections=1, min_commissions=1, min_extra=D(2),
                                    forced_sells=0, cross_year=0)


def test_order_books_into_execution_year_and_last_signal_stays_in_final_year():
    order = dict(signal_date=date(2023, 12, 29), trade_date=date(2024, 1, 2))
    assert tag_year("trades", order) == 2024
    assert tag_year("orders", dict(order, trade_date=None)) == 2023


def test_missing_or_revised_exit_prices_stop_replay(tmp_path):
    (tmp_path / "exit.csv").write_text("symbol,trade_date\n", encoding="utf-8")
    with pytest.raises(ValueError):
        exit_bars(tmp_path)


@pytest.mark.parametrize("year,as_of", [
    (2023, "2022-12-12"), (2024, "2023-12-25"),
    (2025, "2024-12-30"), (2026, "2025-12-29"),
])
def test_frozen_constituent_snapshots_and_same_size_substitution(tmp_path, year, as_of):
    folder = Path(__file__).resolve().parents[1] / ROOT / "inputs"
    snapshot = folder / f"hs300_{year}.csv"
    members = constituents(year, snapshot)
    assert len({r["code"] for r in members}) == 300
    assert {r["updateDate"] for r in members} == {as_of}

    altered = tmp_path / "changed.csv"
    altered.write_bytes(snapshot.read_bytes().replace(members[0]["code"].encode(), b"sh.999999", 1))
    with pytest.raises(ValueError):
        constituents(year, altered)
