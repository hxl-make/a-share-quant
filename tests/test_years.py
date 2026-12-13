"""#41 按策略汇总四笔独立本金，校验跨年样本边界。"""

from decimal import Decimal as D
from pathlib import Path

import pytest

from aquant.years_data import ROOT, constituents
from aquant.years_study import aggregate


@pytest.fixture
def rows():
    # 年份交错，包含零收益、亏损、只有一分钱差异的期末权益。
    rates = {
        "ma_cross": (".12", "0", "-.04", ".08"),
        "ma_anchor_break": (".03",) * 4,
        "c_weight": ("-.01000001", ".00999999") * 2,
    }
    return [
        dict(year=year, strategy=name, initial_cash="1000000.00", net_return=returns[i],
             end_equity=str(D(1_000_000) * (1 + D(returns[i]))),
             max_drawdown=("-.06", "-.21", "-.09", "-.13")[i])
        for i, year in enumerate(("2025", 2023, "2026", 2024))
        for name, returns in rates.items()
    ]


def test_four_independent_accounts_and_population_dispersion(rows):
    result = aggregate(rows)
    assert len(result) == 3
    by_name = {r["strategy"]: r for r in result}
    # 四期合计 16%，每期等权 4%。离差平方和为 0.016，总体方差除以 4。
    assert by_name["ma_cross"] == dict(
        strategy="ma_cross", periods=4, positive_periods=2, total_capital=D(4_000_000),
        total_end_equity=D(4_160_000), total_pnl=D(160_000), sum_return=D(".16"),
        mean_return=D(".04"), worst_return=D("-.04"), worst_drawdown=D("-.21"),
        best_return=D(".12"), stdev_return=D(".004").sqrt(),
    )
    anchor = by_name["ma_anchor_break"]
    assert anchor["positive_periods"] == 4 and anchor["stdev_return"] == 0
    weighted = by_name["c_weight"]
    assert weighted["total_pnl"] == D("-.04")
    assert weighted["sum_return"] == D("-.00000004")
    assert weighted["mean_return"] == D("-.00000001")
    assert weighted["stdev_return"] == D(".01")


@pytest.mark.parametrize("replacement", [None, 2025, "2022"])
def test_each_strategy_needs_each_of_the_four_years_once(rows, replacement):
    # 删除 2024 年 E，或把它换成已有年份（另一条以字符串表示）或区间外年份。
    last = rows.pop()
    if replacement is not None:
        rows.append(dict(last, year=replacement))
    with pytest.raises(ValueError):
        aggregate(rows)


def test_extra_duplicate_cannot_count_as_another_account(rows):
    with pytest.raises(ValueError):
        aggregate(rows + [rows[0].copy()])


def test_missing_a_whole_strategy_is_incomplete(rows):
    with pytest.raises(ValueError):
        aggregate([r for r in rows if r["strategy"] != "ma_anchor_break"])


@pytest.mark.parametrize("field,value", [
    ("initial_cash", "999999.99"), ("end_equity", "1120000.01"), ("net_return", ".12000001"),
])
def test_account_mismatch_of_even_one_cent_is_rejected(rows, field, value):
    rows[0][field] = value
    with pytest.raises(ValueError):
        aggregate(rows)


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
