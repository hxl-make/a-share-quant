"""情绪图表的组内排序、分母、净值终点与离线渲染。"""

import json
import re
from types import SimpleNamespace

import pytest

from aquant.report.sentiment_charts import render_charts
from aquant.report.sentiment_html import render_study


NAMES = ("ma_cross", "ma_loss_spread", "ma_phase_size", "ma_hidden_loss")


def _market(day, observed=False):
    return dict(trade_date=day, up=3, down=2, flat=0, limit_up=1, limit_down=0,
                max_streak=1, repeaters=0, listed=6, rows=6, missing=0, eligible=5,
                breadth=.6, premium=-.03 if observed else None, loss_ratio=1 if observed else None,
                prior_count=int(observed), observed=int(observed), losers=int(observed),
                phase="分歧" if observed else "无观测")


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
    return nav, distribution, [_market("2025-01-02"), _market("2025-01-03", True)]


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
    html = render_charts(daily, ranks, [_market("2025-01-02")])
    assert html.count('<polyline points="346,139.0"') == 8
    assert "没有可比账户" in render_charts([], [], [])


def test_chart_rejects_bad_calendar_and_inconsistent_universe_or_returns(data):
    daily, rows, market = data
    with pytest.raises(ValueError, match="交易日"):
        render_charts(daily[::-1], rows, market)
    with pytest.raises(ValueError, match="账户"):
        render_charts(daily, rows[1:], market)
    with pytest.raises(ValueError, match="百分位"):
        render_charts(daily, rows[::-1], market)
    with pytest.raises(ValueError, match="逐股均值"):
        render_charts(daily[:1], rows, market[:1])
    with pytest.raises(ValueError, match="无效值"):
        render_charts(daily, [dict(rows[0], net_return=float("nan")), *rows[1:]], market)


def test_market_values_day_bands_and_drilldown(data):
    page = render_charts(*data)
    values = json.loads(re.search(r"data-market='([^']+)'", page)[1])
    assert values[0][:5] == ["2025-01-02", "无观测", "0.6", "", ""]
    assert values[1] == ["2025-01-03", "分歧", "0.6", "-0.03", "1", "3", "2", "0",
                         "1", "0", "1", "0", "1", "1", "1"]
    assert re.findall(r'data-phase="([^"]+)"', page) == ["无观测", "分歧"]
    assert 'class="pc-day"' in page and 'class="pc-phase"' in page
    assert '查当日信号' in page and '无观测 1' in page
    assert 'x="76" y="16" width="270.0"' in page and 'x="346.0" y="16" width="270.0"' in page
    assert '60.00%' in page and '-3.00%' in page and '100.00%' in page


def test_market_layer_rejects_future_dates_or_unknown_phases(data):
    daily, rows, market = data
    for bad in [market[:1], market[::-1], [*market, market[-1]]]:
        with pytest.raises(ValueError, match="交易日"):
            render_charts(daily, rows, bad)
    with pytest.raises(ValueError, match="未知情绪阶段"):
        render_charts(daily, rows, [market[0], dict(market[1], phase="事后标记")])
    with pytest.raises(ValueError, match="无效值"):
        render_charts(daily, rows, [market[0], dict(market[1], premium=float("nan"))])


def test_report_keeps_blocked_reasons_and_unrounded_decisions():
    names = dict(zip(NAMES, ("均线基线", "亏损扩散停做", "情绪调仓", "普涨中避分歧"), strict=True))
    periods = []
    for year in (2025, 2026):
        day = f"{year}-03-03"
        reason = f"{day} 市场普涨但昨日涨停股多数下跌，拦截 </script>"
        identity = dict(year=year, strategy=NAMES[-1], code="000001.SZ", name="样例")
        returns = dict(zip(NAMES, [0, 0.000001, 0, 0], strict=True))
        p = SimpleNamespace(
            year=year, summary=[], distribution=[], closed=[], market=[_market(day, True)],
            phase_summary=[dict(phase="分歧", days=1, strategy=NAMES[-1], blocked_count=1, buy_signals=0,
                                buy_count=0, buy_rejected=0, buy_end=0, closed_trade_wins=0,
                                closed_trade_count=0, net_pnl=0)],
            nav=[{"trade_date": day, **{k: 1 + v for k, v in returns.items()}}],
            signals=[dict(**identity, status="blocked", signal_date=day, side="BUY", reason=reason,
                          phase="分歧", breadth=.6, premium=-.03, loss_ratio=1, weight=None)],
            accounts=[dict(**identity, status="success", blocked_count=1, first_block=reason)],
        )
        for k, value in returns.items():
            wins = None if k == NAMES[-1] else int(value > 0)
            p.summary.append(dict(
                strategy=k, mean_net_return=value, median_net_return=value, delta_mean=value,
                profitable_ratio=int(value > 0), win_rate=wins, closed_trade_count=int(wins is not None),
                median_max_drawdown=0, p90_max_drawdown=0, mean_exposure=.3333, total_fees=0, improved=int(value > 0),
                worsened=0, unchanged=int(value == 0), blocked_count=int(wins is None),
            ))
            p.distribution.append(dict(strategy=k, code=identity["code"], percentile=.5, net_return=value))
        periods.append(p)
    html = render_study(periods, names, ["亏损扩散停做"])
    assert "通过两期全部门槛的候选为 亏损扩散停做" in html
    assert "6 / 6 项改善" in html and "+0.0001" in html
    assert "持平" in html and "无平仓" in html
    assert html.count('<svg data-chart=') == 4 and '<script src=' not in html
    assert 'blocked:\'拦截\'' in html and 'id="strategy"' in html and 'id="state"' in html
    assert "拦截 </script>" not in html
    tables = json.loads(re.search(r"const tables=(.*), names=", html)[1])
    assert tables["accounts"][-1][-2:] == ["1", reason]
    assert tables["signals"][-1][4:14] == ["blocked", day, "BUY", "", "", "", "", "", "", reason]
    assert tables["signals"][-1][16:] == ["分歧", "0.6", "-0.03", "1", ""]
    assert 'id="day"' in html and 'id="phase"' in html and "33.33%" in html
    assert 'id="side"' in html and 'data-entry="分歧" data-strategy="ma_hidden_loss"' in html
    assert html.count('data-name="冰点"') == 2
    assert '已平仓净损益' in html and '最低覆盖率 100.0000%' in html
    assert 'href="phase_summary.csv"' in html and 'href="market.csv"' in html
    assert "issuecomment-7656234172" in html
    assert "保留均线基线" in render_study(periods, names, [])
