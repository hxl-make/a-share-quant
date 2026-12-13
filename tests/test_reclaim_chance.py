"""#33 事后归因、按日循环块的独立小样本校验。"""

from datetime import date, timedelta
from decimal import Decimal as D

import numpy as np
import pytest

from aquant.reclaim_chance import _block_sums, _bootstrap, _concentration, _periods, build_chance


def test_circular_blocks_keep_order_and_truncate_only_the_last_block():
    seed = 33202605
    data = np.array([8, 0, -3, 4, 2, 1, -8])
    starts = np.random.Generator(np.random.PCG64(seed)).integers(len(data), size=(50, 3), dtype=np.int64)
    expected = []
    for indices in starts:
        series = [data[(start + step) % len(data)] for start in indices for step in range(3)]
        expected.append(sum(series[:len(data)]))
    assert (starts[:, 0] >= len(data) - 2).any()
    assert list(_block_sums(data, 3, len(expected), seed)) == expected
    assert list(_block_sums(data, 7, 3, seed)) == [sum(data)] * 3
    with pytest.raises(ValueError):
        _block_sums(data, 8, 3, seed)


def test_zero_account_paths_include_flat_days_and_count_null_ties():
    path = [{"equity": "1000000"} for _ in range(45)]
    rows = list(_bootstrap("2026", path))
    assert [r["days"] for r in rows] == [25] * 3
    assert [r["seed"] for r in rows] == [33202605, 33202610, 33202620]
    for row in rows:
        assert row["draws"] == row["null_hits"] == 20000
        assert row["null_p"] == 1 and row["loss_rate"] == 0
        assert D(row["q025"]) == D(row["q50"]) == D(row["q975"]) == 0
    path[0]["equity"] = "999999"
    with pytest.raises(ValueError, match="预热"):
        list(_bootstrap("2026", path))


def test_bootstrap_compounds_and_null_centering_is_independent_of_daily_level():
    # 观察期每天增长约 0.1%，重复抽样仍均为正，零均值情景无一达到实绩。
    path = [dict(equity=D(1000000) * D("1.001") ** max(j - 19, 0)) for j in range(40)]
    rows = list(_bootstrap("2025", path))
    assert rows == list(_bootstrap("2025", path))
    for row in rows:
        assert row["null_hits"] == row["loss_count"] == 0
        assert row["null_p"] == D(1) / 20001
        assert float(row["q025"]) == pytest.approx(1.001**20 - 1)
        assert float(row["q975"]) == pytest.approx(1.001**20 - 1)


def test_concentration_separates_account_net_positive_trades_and_open_position():
    monthly = [dict(month="2025-02", net_pnl="15", end_equity="1000015")]
    closed = [dict(net_pnl=x, net_return=D(x) / 100, fees=1, slippage=2) for x in [9, 8, 7, 6, 5, -10]]
    r = _concentration("2025", monthly, closed)
    assert r["top4_pnl"] == 30
    assert r["top4_positive_share"] == D(30) / 35
    assert r["top4_net_share"] == 2
    assert r["other_closed_pnl"] == -5
    assert r["open_net_pnl"] == -10 and r["other_account_pnl"] == -15
    assert r["payoff_ratio"] == D("0.7") and r["breakeven_win_rate"] == D(10) / 17
    assert r["closed_gross_pnl"] == 43
    monthly[0].update(net_pnl="-20", end_equity="999980")
    assert _concentration("2025", monthly, closed)["top4_net_share"] is None


def test_mark_to_market_is_separate_from_realized_and_leave_one_compounds():
    days = [dict(date="2025-03-31", equity="1100000", buys=1, sells=0),
            dict(date="2025-04-01", equity="990000", buys=0, sells=1)]
    months = [dict(month=d["date"][:7], net_pnl=x, end_equity=d["equity"],
                   buys=d["buys"], sells=d["sells"], fees=1, slippage=2)
              for d, x in zip(days, [100000, -110000])]
    closed = [dict(exit_date="2025-04-01", net_pnl=-10000)]
    march, april, q1, q2 = _periods("2025", days, months, closed)
    assert march["net_pnl"] == q1["net_pnl"] == 100000 and march["sells"] == 0
    assert april["net_pnl"] == q2["net_pnl"] == -110000
    assert q2["closed_net_pnl"] == q2["top4_exit_pnl"] == -10000
    assert q1["without_return"] == D("-0.1") and q2["without_return"] == D("0.1")
    months[0]["net_pnl"] += 1
    with pytest.raises(ValueError, match="不一致"):
        list(_periods("2025", days, months, closed))


def test_build_chance_excludes_other_strategies_and_restarts_by_year():
    daily, monthly = [], []
    for year in ("2025", "2026"):
        template = dict(year=year, strategy="strong_reclaim", buys=0, sells=0)
        dates = [str(date(int(year), 1, 1) + timedelta(days=i)) for i in range(41)]
        daily.extend(dict(template, date=d, equity=1000000) for d in dates)
        monthly.extend(dict(template, month=m, end_equity=1000000, net_pnl=0, fees=0, slippage=0)
                       for m in sorted({d[:7] for d in dates}))
    report = build_chance(daily, monthly, [])
    assert [r["year"] for r in report["concentration"]] == ["2025", "2026"]
    assert [r["days"] for r in report["bootstrap"]] == [21] * 6
    assert not report["winners"]
    daily[0]["strategy"] = "rot_reclaim"
    with pytest.raises(ValueError, match="反攻领先"):
        build_chance(daily, monthly, [])
    daily[0].update(strategy="strong_reclaim", scenario="drop4")
    with pytest.raises(ValueError, match="反攻领先"):
        build_chance(daily, monthly, [])


def test_winners_have_a_stable_tie_break_and_do_not_include_other_years():
    common = dict(year="2025", strategy="strong_reclaim", scenario="r5_d3_l3_p5")
    days = [dict(common, date=str(date(2025, 3, i + 1)), equity=1000000, buys=0, sells=0)
            for i in range(31)]
    days += [dict(common, date=str(date(2025, 4, i + 1)), equity=1000000, buys=0, sells=0)
             for i in range(10)]
    days[-1].update(equity=1000010, sells=5)
    days[-2].update(buys=5)
    months = [dict(common, month=m, end_equity=1000000 + gain, net_pnl=gain,
                   buys=count, sells=count, fees=0, slippage=0)
              for m, gain, count in [("2025-03", 0, 0), ("2025-04", 10, 5)]]
    closed = [dict(common, symbol=s, entry_date="2025-04-09", exit_date="2025-04-10",
                   net_pnl=2, net_return="0.01", fees=0, slippage=0) for s in "EDCBA"]
    report = build_chance(days, months, closed)
    assert [r["symbol"] for r in report["winners"]] == list("ABCD")
    assert [r["profit_rank"] for r in report["winners"]] == [1, 2, 3, 4]
    assert "scenario" not in report["winners"][0]
    assert report["concentration"][0]["other_closed_pnl"] == 2
    assert report["periods"][-1]["top4_exits"] == 4
