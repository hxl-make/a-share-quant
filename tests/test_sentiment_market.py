"""冻结市场输入、逐日可交易集与情绪划分的边界用例。"""

from copy import deepcopy
from pathlib import Path

import pytest

from aquant.sentiment_market import (
    CALENDAR_SHA, UNIVERSE_SHA, aggregate, checked_csv, classify, load_market, parse_bars,
)

INPUTS = Path(__file__).resolve().parents[1] / "docs/reports/issue17_sentiment/inputs"
DAYS = ["2025-12-19", "2025-12-22", "2025-12-23", "2025-12-24", "2025-12-25",
        "2025-12-26", "2025-12-29", "2025-12-30", "2025-12-31", "2026-01-05"]


def test_universe_includes_exited_and_new_issues(tmp_path):
    days = checked_csv(INPUTS / "calendar.csv", CALENDAR_SHA)
    stocks = checked_csv(INPUTS / "universe.csv", UNIVERSE_SHA)
    assert len(days) == 467 and days[5]["trade_date"] == "2025-01-02"
    assert len(stocks) == len(set(s["code"] for s in stocks)) == 5278
    assert any(s["out_date"] for s in stocks)
    assert any(s["ipo_date"] > "2026-01-01" for s in stocks)
    (tmp_path / "changed.csv").write_text("trade_date\n2025-01-02\n")
    with pytest.raises(ValueError, match="冻结"):
        load_market(tmp_path / "changed.csv")


def _universe(*codes):
    return [dict(code=code, ipo_date="2020-01-01", out_date="") for code in codes]


def _bars(*values):
    return dict(zip(DAYS[5:], [s.split(",") for s in values], strict=True))


def test_ipo_uses_exchange_age_and_exit_removes_only_from_that_date():
    sec = _universe("sh.600111", "sz.001111", "sh.600222")
    sec[0]["ipo_date"] = DAYS[2]
    sec[1]["out_date"] = DAYS[6]
    bars = _bars(*(["11,10,1,0"] * 5))
    days = aggregate(DAYS, sec, lambda _: bars)
    assert [r["listed"] for r in days] == [3, 2, 2, 2, 2]
    assert [r["ipo_excluded"] for r in days] == [1, 1, 0, 0, 0]
    assert days[1]["excluded"] == 1 and days[1]["observed"] == 1
    assert days[3]["max_streak"] == 4 and days[3]["repeaters"] == 2
    assert days[4]["prior_count"] == 0 and days[4]["max_streak"] == 1
    assert days[4]["phase"] == "无观测"


def test_board_width_reference_price_and_premium_only_from_yesterday():
    sec = _universe("sh.600111", "sz.300001", "sh.688001", "sz.002222")
    bars = {
        "sh.600111": _bars("11.06,10.05,1,0", "9,10,1,0", "11,10,1,0", "11,11,0,0", "10,10,1,0"),
        "sz.300001": _bars("12,10,1,0", "12,10,1,0", "11,11,1,0", "11,10,1,0", "10,10,1,0"),
        "sh.688001": _bars("11,10,1,0", "8,10,1,0", "12,10,1,0", "12,10,1,1", "10,10,1,0"),
        "sz.002222": _bars("11,10,1,0", "2,3,1,0", "0,1,1,0", "10,10,1,0", "10,10,1,0"),
    }
    first, next_day, third, fourth, _ = aggregate(DAYS, sec, bars.__getitem__)
    assert first["limit_up"] == 3 and first["observed"] == 0
    assert next_day["observed"] == 2 and next_day["excluded"] == 1
    assert next_day["outside"] == 1 and next_day["limit_down"] == 2
    assert next_day["continued"] == next_day["broken"] == 1
    assert next_day["premium"] == .05 and next_day["loss_ratio"] == .5
    assert third["invalid"] == 1 and third["premium"] == 0
    assert fourth["suspended"] == fourth["st"] == 1
    assert fourth["excluded"] == 2 and fourth["observed"] == 0 and fourth["premium"] is None
    assert fourth["phase"] == "无观测"

    # 修改未来交易日，今天以前的所有计数和标签必须逐项一致。
    changed = deepcopy(bars)
    changed["sz.300001"][DAYS[8]] = ["12", "10", "1", "0"]
    assert aggregate(DAYS, sec, changed.__getitem__)[:3] == [first, next_day, third]


def test_round_premium_before_averaging():
    sec = _universe("sh.600111", "sz.300001")
    bars = _bars("12,10,1,0", "3.01,3,1,0", "12,10,1,0", "2.99,3,1,0", "12,10,1,0")
    rows = aggregate(DAYS, sec, lambda _: bars)
    assert rows[1]["premium_units"] == 3333333333
    assert rows[3]["premium_units"] == -3333333333


def test_missing_rows_not_filled_and_reject_low_coverage():
    sec = _universe(*(f"sh.{600000+i}" for i in range(100)))
    complete = _bars(*(["11,10,1,0"] * 5))
    absent = {k: v for k, v in complete.items() if k != DAYS[6]}
    read = lambda code: absent if code.endswith("000") else complete
    rows = aggregate(DAYS, sec, read)
    assert rows[1]["missing"] == rows[1]["excluded"] == 1
    assert rows[2]["observed"] == 99
    with pytest.raises(ValueError, match="99%"):
        aggregate(DAYS, sec[:-1], read)
    with pytest.raises(ValueError, match="重复"):
        parse_bars("2025-01-02,1,1,1,0\n" * 2, "sh.600000")


@pytest.mark.parametrize("up,down,p,previous,phase", [
    (1, 3, 0,  1, "冰点"), (3, 1, 1, -1, "高潮"), (2, 3, 1, 0, "修复"),
    (3, 2, 1,  1, "发酵"), (2, 2, 0, 1, "退潮"), (3, 2, -1, 1, "分歧"),
    (1, 2, 1,  1, "分歧"), (0, 0, 1, 0, "无观测"), (1, 1, 1, None, "分歧"),
])
def test_priority_and_thresholds(up, down, p, previous, phase):
    prior = dict(observed=int(previous is not None), premium_units=previous)
    today = dict(up=up, down=down, observed=10, premium_units=p)
    assert classify(today, prior) == phase
    assert classify(dict(today, observed=0), prior) == "无观测"
