"""低波动验证报告的输入驱动结论、分组覆盖率与逐股明细。"""

import csv
from pathlib import Path

import pytest

from aquant.report.lowvol20_html import write_combined_lowvol20_deliverable
from aquant.report.performance_charts import build_charts, distribution_rows
from aquant.selection import _summarize_group


def _period(year, selected_return, other_return, *, unknown=False):
    def account(rate):
        return {
            "status": "success",
            "reason_code": "ok",
            "snapshot_id": "input",
            "ledger_sha256": "b" * 64,
            "net_return": rate,
            "max_drawdown": max(0, -rate),
            "trade_count": 2 if rate else 0,
            "closed_trade_count": int(bool(rate)),
            "closed_trade_wins": int(rate > 0),
            "win_rate": float(rate > 0) if rate else None,
            "total_fees": "12.34" if rate else "0.00",
            "final_equity": 100000 * (1 + rate),
        }

    rows = [
        {"code": "600001.SH", "status": "selected", "reason_code": "selected", "name": "=测试",
         "vol20": 0.02, "reason_detail": "2.00% <= 3.00%，入选"},
        {"code": "600002.SH", "status": "excluded",
         "reason_code": "excluded_data_failed" if unknown else "excluded_high_vol",
         "vol20": None if unknown else 0.04,
         "reason_detail": "资格数据未知" if unknown else "4.00% > 3.00%，排除"},
        {"code": "300001.SZ", "status": "excluded", "reason_code": "excluded_non_mainboard",
         "reason_detail": "不在主板范围"},
    ]
    base = {
        "600001.SH": account(selected_return),
        "600002.SH": account(other_return),
        "300001.SZ": {"status": "skipped", "reason_detail": "超出回测范围"},
    }
    low = {**base, "600002.SH": account(0)}
    selected = [base["600001.SH"]]
    other = [] if unknown else [base["600002.SH"]]
    size = len(selected) + len(other)
    groups = {
        "baseline_all_comparable": _summarize_group(selected + other, size),
        "lowvol_selected": _summarize_group(selected, size),
        "unselected_tradable_baseline": _summarize_group(other, size),
        "high_vol_excluded_baseline": _summarize_group(other, size),
        "lowvol_all_comparable_with_cash": _summarize_group([selected[0]] + [account(0)] * len(other), size),
    }
    data = {
        "strategy_spec_id": "annual_lowvol20_ma_cross_v1",
        "backtest_start": f"{year}-01-01",
        "backtest_end": f"{year}-11-30",
        "cutoff_date": f"{year-1}-12-31",
        "pool_total": 3,
        "comparable_count": size,
        "coverage_ratio": 1 / size,
        "selected_identity_verified": True,
        "groups": groups,
        "evidence_note": f"{year} 年来源标记",
        "selected_vs_unselected_profitable_ratio_diff": (
            int(selected_return > 0) - int(other_return > 0) if other else None
        ),
    }
    return {"report_data": data, "sel": {"items": rows}, "base_items": base, "low_items": low}


@pytest.mark.parametrize(("returns", "expected"), [
    ((0.10, -0.20), "样本外入选组的盈利账户占比更高"),
    ((-0.10, 0.20), "样本外验证失败，两组盈利比例反向"),
    ((0.10, 0.20), "样本外验证失败，两组盈利比例持平"),
])
def test_report_verdict_and_coverage(tmp_path, returns, expected):
    paths = write_combined_lowvol20_deliverable(
        output_dir=tmp_path,
        in_sample_2025=_period(2025, -0.01, 0.01),
        out_sample_2026=_period(2026, *returns),
    )
    validation = paths["2026_hs300"]
    for report in (paths["index_html"], validation["comparison_html"]):
        text = Path(report).read_text(encoding="utf-8")
        assert expected in text and "2026 年来源标记" in text
        assert "4.00% &gt; 3.00%" in text and "超出回测范围" in text
        assert "177 只" not in text and "成功 242" not in text
        if returns == (0.10, -0.20):
            assert "全池含现金平均净收益 5.00%，基线 -5.00%" in text
            assert "样本外验证失败" not in text

    with Path(validation["group_summary_csv"]).open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [float(row["coverage_ratio"]) for row in rows] == [1, 0.5, 0.5, 0.5, 1]
    assert {row["selection_coverage_ratio"] for row in rows} == {"0.5"}
    with Path(validation["per_stock_comparison_csv"]).open(encoding="utf-8-sig", newline="") as stream:
        selected, excluded, skipped = list(csv.DictReader(stream))
    assert selected["name"] == "'=测试" and selected["lowvol_total_fees"] == "12.34"
    assert selected["baseline_snapshot_id"] == selected["lowvol_snapshot_id"] == "input"
    assert selected["baseline_ledger_sha256"] == selected["lowvol_ledger_sha256"] == "b" * 64
    assert excluded["lowvol_trade_count"] == "0" and excluded["baseline_trade_count"] == "2"
    assert skipped["lowvol_net_return"] == "" and "超出回测范围" in skipped["reason_detail"]


def test_unknown_eligibility_is_separate_from_zero_or_negative_spread(tmp_path):
    paths = write_combined_lowvol20_deliverable(
        output_dir=tmp_path,
        in_sample_2025=_period(2025, 0.1, -0.1),
        out_sample_2026=_period(2026, 0.1, 0.2, unknown=True),
    )
    html = Path(paths["index_html"]).read_text(encoding="utf-8")
    assert "样本外缺少可比的两组样本" in html
    assert "0 未入选可比 + 1 资格未知" in html
    assert "样本外验证失败" not in html


def test_no_comparable_accounts_has_no_performance_verdict(tmp_path):
    validation = _period(2026, 0.10, 0.20)
    for side in ("base_items", "low_items"):
        for ticker in ("600001.SH", "600002.SH"):
            validation[side][ticker] = {"status": "failed", "reason_detail": "缺少分红数据"}
    report = validation["report_data"]
    report.update(comparable_count=0, coverage_ratio=None, selected_vs_unselected_profitable_ratio_diff=None)
    report["groups"] = {name: _summarize_group([], 0) for name in report["groups"]}
    paths = write_combined_lowvol20_deliverable(
        output_dir=tmp_path,
        in_sample_2025=_period(2025, 0.10, 0.20),
        out_sample_2026=validation,
    )
    html = Path(paths["2026_hs300"]["comparison_html"]).read_text(encoding="utf-8")
    assert "无可比账户" in html and "无入选可比样本" in html
    assert "3 只 = 0 成功 + 1 跳过 + 2 失败" in html
    assert "缺少分红数据" in html and "0/0" not in html


def test_distribution_is_stable_at_ties_and_keeps_both_tails():
    accounts = [
        {"code": code, "net_return": value}
        for code, value in (("C", 0.0), ("A", 0.0), ("D", -0.04), ("B", 0.75))
    ]
    result = distribution_rows({"cash": accounts, "one": accounts[:1], "empty": []})
    assert [(r["code"], r["percentile"]) for r in result] == [
        ("D", 0), ("A", 1 / 3), ("C", 2 / 3), ("B", 1), ("C", 0.5),
    ]
    assert [r["net_return"] for r in result] == [-0.04, 0, 0, 0.75, 0]


def test_chart_checks_endpoints_sample_size_and_median():
    period = _period(2025, 0.10, -0.20)
    groups = period["report_data"]["groups"]
    base, low = period["base_items"], period["low_items"]
    a, b = "600001.SH", "600002.SH"
    accounts = {
        "baseline_all_comparable": [dict(base[c], code=c) for c in (a, b)],
        "lowvol_all_comparable_with_cash": [dict(low[c], code=c) for c in (a, b)],
        "lowvol_selected": [dict(low[a], code=a)],
        "unselected_tradable_baseline": [dict(base[b], code=b)],
        "high_vol_excluded_baseline": [dict(base[b], code=b)],
    }
    nav = [
        dict(trade_date="2025-01-02", baseline_all_comparable=1.0,
             lowvol_all_comparable_with_cash=1.0, unselected_tradable_baseline=1.0),
        dict(trade_date="2025-01-03", baseline_all_comparable=0.95,
             lowvol_all_comparable_with_cash=1.05, unselected_tradable_baseline=0.8),
    ]
    curves = dict(nav=nav, distribution=distribution_rows(accounts))
    daily, distribution = build_charts(curves, groups)
    assert len(daily["series"]) == 3 and len(distribution["series"]) == 5
    assert distribution["series"][0]["default"] == pytest.approx(-0.05)
    for chart in (daily, distribution):
        for series in chart["series"]:
            xy = [tuple(map(float, pair.split(","))) for pair in series["points"].split()]
            assert all(16 <= y <= 262 for _, y in xy)
            if len(xy) == 1:
                assert xy[0][0] == 340
            else:
                assert xy[0][0] < xy[-1][0]
                assert (xy[-1][1] - xy[0][1]) * (series["data"][-1] - series["data"][0]) < 0
    with pytest.raises(ValueError, match="日期"):
        build_charts(dict(curves, nav=nav[::-1]), groups)
    with pytest.raises(ValueError, match="组均值"):
        build_charts(dict(curves, nav=nav[:1]), groups)
    with pytest.raises(ValueError, match="样本量"):
        build_charts(dict(curves, distribution=curves["distribution"][1:]), groups)
    groups["lowvol_selected"]["median_net_return"] = 0.2
    with pytest.raises(ValueError, match="中位数"):
        build_charts(curves, groups)
