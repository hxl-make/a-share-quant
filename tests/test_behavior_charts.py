"""均线图表的组内排序、分母、净值终点与离线渲染。"""

import json
import re
from types import SimpleNamespace

import pytest

from aquant.report.behavior_charts import render_charts
from aquant.report.behavior_html import _concentration, render_study


NAMES = ("ma_cross", "ma_anchor_break", "ma_cost_weight", "ma_panic_reclaim")


@pytest.fixture()
def data():
    returns = [[-0.2, 0.3], [-0.00002, 0.00001], [0.0, 0.0], [0.0, 0.01]]
    nav = [
        {"trade_date": "2025-01-02", **dict.fromkeys(NAMES, 1.0)},
        {"trade_date": "2025-01-03", **{k: 1 + sum(v)/2 for k, v in zip(NAMES, returns, strict=True)}},
    ]
    distribution = [
        dict(strategy=key, code=code, percentile=i, net_return=value)
        for key, values in zip(NAMES, returns, strict=True)
        for i, (code, value) in enumerate(zip(("000001.SZ", "600000.SH"), values, strict=True))
    ]
    return nav, distribution


def test_both_inline_charts_include_static_geometry_and_rescale(data):
    html = render_charts(*data)
    assert html.count('<svg data-chart="nav"') == html.count('<svg data-chart="distribution"') == 1
    assert "<script src" not in html and "http" not in html and ' id="' not in html
    assert "只看候选" in html and "第 50 百分位" in html
    paths = re.findall(r'<polyline points="([^"]+)"', html)
    assert len(paths) == 8
    for path in paths:
        points = [tuple(map(float, pair.split(","))) for pair in path.split()]
        assert points[0][0] < points[1][0]
        assert all(16 <= y <= 262 for _, y in points)
    # 去掉基线后，单独显示小波动候选的纵轴要覆盖它的波幅，不被基线极值压扁。
    scales = json.loads(re.findall(r"data-scales='([^']+)'", html)[1])
    assert len(scales) == 15
    assert scales["15"][-1][0] >= 0.3
    assert scales["2"][0][0] <= -0.00002 < 0.00001 <= scales["2"][-1][0] < 0.001
    assert scales["4"][0][0] < 0 < scales["4"][-1][0]


def test_single_stock_flat_traces_do_not_invent_endpoints():
    daily = [{"trade_date": "2025-01-02", **dict.fromkeys(NAMES, 1.0)}]
    ranks = [dict(strategy=k, code="600000.SH", percentile=0.5, net_return=0) for k in NAMES]
    html = render_charts(daily, ranks)
    assert html.count('<polyline points="346,139.0"') == 8
    assert "没有可比账户" in render_charts([], [])


def test_chart_rejects_bad_calendar_and_inconsistent_universe_or_returns(data):
    daily, rows = data
    with pytest.raises(ValueError, match="交易日"):
        render_charts(daily[::-1], rows)
    with pytest.raises(ValueError, match="账户"):
        render_charts(daily, rows[1:])
    with pytest.raises(ValueError, match="百分位"):
        render_charts(daily, rows[::-1])
    with pytest.raises(ValueError, match="逐股均值"):
        render_charts(daily[:1], rows)
    with pytest.raises(ValueError, match="无效值"):
        render_charts(daily, [dict(rows[0], net_return=float("nan")), *rows[1:]])


def test_report_keeps_occupied_reasons_and_unrounded_decisions():
    names = dict(zip(NAMES, ("均线基线", "前高突破", "上方成交调仓", "恐慌收复"), strict=True))
    periods = []
    for year in (2025, 2026):
        day = f"{year}-03-03"
        reason = f"{day} 上方成交占比 H，持仓占用 </script>"
        identity = dict(year=year, strategy=NAMES[-1], code="000001.SZ", name="样例")
        returns = dict(zip(NAMES, [0, 0.000001, 0, 0], strict=True))
        p = SimpleNamespace(
            year=year, summary=[], distribution=[], closed=[],
            nav=[{"trade_date": day, **{k: 1 + v for k, v in returns.items()}}],
            signals=[dict(**identity, status="occupied", signal_date=day, side="BUY", reason=reason,
                          trigger="both", valid_window=1, close_t=10, overhead=.125)],
            accounts=[dict(**identity, status="success", occupied_count=1, first_occupied=reason)],
            trigger_summary=[dict(**identity, trigger="both", occupied_count=1, buy_signals=0, net_pnl=0)],
        )
        for k, value in returns.items():
            wins = None if k == NAMES[-1] else int(value > 0)
            p.summary.append(dict(
                strategy=k, mean_net_return=value, median_net_return=value, delta_mean=value,
                profitable_ratio=int(value > 0), win_rate=wins, closed_trade_count=int(wins is not None),
                median_max_drawdown=0, p90_max_drawdown=0, total_fees=0, improved=int(value > 0),
                worsened=0, unchanged=int(value == 0), occupied_count=int(wins is None), mean_exposure=.1,
            ))
            p.distribution.append(dict(strategy=k, code=identity["code"], percentile=.5, net_return=value))
        periods.append(p)
    html = render_study(periods, names, ["前高突破"])
    assert "通过两期全部门槛的候选为 前高突破" in html
    assert "6 / 6 项改善" in html and "+0.0001" in html
    assert "持平" in html and "无平仓" in html
    assert html.count('<svg data-chart=') == 4 and '<script src=' not in html
    assert 'occupied:\'持仓占用\'' in html and 'id="strategy"' in html and 'id="state"' in html
    assert "持仓占用 </script>" not in html
    tables = json.loads(re.search(r"const tables=(.*), names=", html)[1])
    assert tables["accounts"][-1][15:17] == ["1", reason]
    assert tables["signals"][-1][4:14] == ["occupied", day, "BUY", "", "", "", "", "", "", reason]

    assert tables["signals"][-1][16:20] == ["both", "", "1", "10"]
    assert tables["signals"][-1][-1] == "0.125"
    assert 'id="trigger"' in html and 'id="day"' in html and "select-signals" in html
    assert "前高突破" in html and "重判" in html and "窗口无效" in html
    assert "没有主动拦截开关" in html


def test_concentration_uses_net_equity_difference_and_keeps_unprofitable_accounts():
    names = dict(zip(NAMES, ("均线基线", "前高突破", "上方成交调仓", "恐慌收复"), strict=True))
    records = [dict(code=k, strategy=strategy, final_equity=amount, status="success")
               for k, amounts in (("a", ("100", "130")), ("b", ("50", "60")), ("c", ("80", "60")))
               for strategy, amount in zip(NAMES[:2], amounts, strict=True)]
    period = SimpleNamespace(year=2026, accounts=[
        *records, dict(code="d", strategy=NAMES[1], status="failed")])
    row, = _concentration([period], names, ["前高突破"])
    assert row["total"] == 20 and row["lead"] == 40 and row["rest"] == -20
    assert row["share"] == 2
    assert [k for k, _ in row["first"]] == ["a", "b"]
    assert not list(_concentration([period], names, []))
