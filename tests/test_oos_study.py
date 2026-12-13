"""#39 对照须齐全且只用期末权益裁决。任何预热期账务都应触发失败。"""

from datetime import timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import PortfolioResult
from aquant.oos_data import FIRST, RULE_SHA, verify_rules
from aquant.oos_study import CASH, NAMES, verdict, without_warmup


def _cases(amounts):
    return [dict(year=2024, strategy=k, end_equity=D(a), wins=0, dd_warning=1)
            for k, a in zip(NAMES, amounts, strict=True)]


@pytest.mark.parametrize("amounts,expected", [
    (("100", "101", "101.01"), True),
    (("101", "100", "101.01"), True),
    (("101", "100", "101.00"), False),
    (("100", "101", "101.00"), False),
    (("101", "102", "99.99"), False),
])
def test_verdict(amounts, expected):
    assert verdict(_cases(amounts)) is expected


def test_accounts_must_be_unique_and_from_2024():
    rows = _cases((99, 100, 101))
    for other in [rows[:2], rows + rows[:1], rows[:2] + [dict(rows[2], year=2025)]]:
        with pytest.raises(ValueError):
            verdict(other)


def test_frozen_source_integrity(monkeypatch):
    verify_rules()
    monkeypatch.setitem(RULE_SHA, "payoff.py", "changed")
    with pytest.raises(ValueError, match="payoff"):
        verify_rules()


def test_never_discard_a_warmup_signal_or_change():
    days = [FIRST + timedelta(days=i) for i in range(-20, 242)]
    rows = [dict(date=d, cash=CASH, equity=CASH, receivable=0, positions=0, buys=0, sells=0,
                 paid=0, entitled=0) for d in days]
    result = PortfolioResult(daily=rows)
    result.orders.append(dict(signal_date=days[19]))
    with pytest.raises(ValueError):
        without_warmup(result, days)
    result.orders[0]["signal_date"] = FIRST
    rows[0]["cash"] -= D("0.01")
    with pytest.raises(ValueError):
        without_warmup(result, days)
    rows[0]["cash"] = CASH
    assert without_warmup(result, days).daily == rows[20:]
