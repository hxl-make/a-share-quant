"""组合研究的输入与裁决边界。"""

from decimal import Decimal
from pathlib import Path

import pytest

from aquant.portfolio_study import improves, load_pool
from aquant.report.portfolio_html import _comparison


@pytest.mark.parametrize("end,won,total,expected", [
    ("1000000.01", 25001, 100000, True),
    ("1000000.00", 25001, 100000, False),
    ("1000000.01", 2, 8, False),
    ("1000000.01", 0, 0, False),
])
def test_strict_comparison_and_html_agree_before_rounding(end, won, total, expected):
    base = dict(initial_cash=1000000, end_equity=Decimal("1000000"), wins=1, closed=4, strategy="ma_cross")
    test = dict(initial_cash=1000000, end_equity=Decimal(end), wins=won, closed=total, strategy="ma_anchor_break")
    assert improves(base, test) is expected
    assert all(_comparison([test, base])) is expected


def test_changed_pool_cannot_be_substituted(tmp_path):
    inputs = Path(__file__).resolve().parents[1] / "docs/reports/issue21_portfolio/inputs"
    assert len(load_pool(inputs, 2025)) == 351
    assert len(load_pool(inputs, 2026)) == 300
    data = (inputs / "2025.csv").read_text(encoding="utf-8-sig")
    (tmp_path / "2025.csv").write_text(data.replace("000021.SZ", "000022.SZ"), encoding="utf-8-sig")
    with pytest.raises(ValueError, match="输入清单校验失败"):
        load_pool(tmp_path, 2025)
