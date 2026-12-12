"""#25 冻结输入、累计影响和双基准严格比较。"""

from decimal import Decimal
from pathlib import Path

import pytest

from aquant.announcement_study import Period, impact_by_position, read_notices, verdict

INPUTS = Path(__file__).resolve().parents[1] / "docs/reports/issue25_announcements/inputs"


def metrics(key, wins=5, equity=200000, positive=1):
    return dict(strategy=key, closed_trade_wins=wins, closed_trade_count=12, end_equity=Decimal(equity),
                profitable_count=positive)


@pytest.mark.parametrize("key", ["ma_cross", "ma_anchor_break"])
@pytest.mark.parametrize("column", ["closed_trade_wins", "end_equity", "profitable_count"])
def test_both_controls_must_lose_strictly_in_each_year(key, column):
    periods = [
        Period(y, summary=[metrics("ma_cross"), metrics("ma_anchor_break"), metrics("news_earn", 6, 200001, 2)])
        for y in (2025, 2026)
    ]
    assert verdict(periods, "news_earn")
    assert not verdict(periods[:1], "news_earn")
    for row in periods[1].summary:
        if row["strategy"] == key:
            row[column] = periods[1].summary[-1][column]
    assert not verdict(periods, "news_earn")


def test_impact_does_not_attribute_one_account_to_multiple_buckets():
    p = Period(2025)
    p.accounts = [dict(code="600000.SH", status="success", strategy=k, final_equity=Decimal(amount))
                  for k, amount in (("ma_anchor_break", 100050), ("news_earn", 100060))]
    p.events = [dict(code="600000.SH", strategy="news_earn", zone=z, action=a) for z, a in
                (("低位", "消息买入"), ("低位", "已有持仓"), ("高位", "消息卖出"))]
    p.summary = [dict(strategy="news_earn", end_equity=Decimal(100060), news_signals=2, news_stocks=1)]
    group, = impact_by_position(p)
    assert (group["zone"], group["equity_delta"], group["decisions"], group["stocks"]) == ("高低均有", 10, 2, 1)
    p.events.clear()
    with pytest.raises(ValueError, match="无消息干预"):
        impact_by_position(p)


def test_notice_date_is_locked(tmp_path):
    for year, count in ((2025, 372), (2026, 167)):
        assert sum(map(len, read_notices(INPUTS, year).values())) == count
    data = (INPUTS / "notices.csv").read_text(encoding="utf-8-sig").replace("2025-12-05", "2025-12-06", 1)
    (tmp_path / "notices.csv").write_text(data, encoding="utf-8-sig")
    with pytest.raises(ValueError, match="清单校验"):
        read_notices(tmp_path, 2025)
