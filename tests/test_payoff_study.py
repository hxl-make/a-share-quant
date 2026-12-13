"""#35 收益单独裁决、分母边界、未平成本和分档对账。"""

from decimal import Decimal as D

import pytest

from aquant.payoff_study import BANDS, compare, distribution, open_positions, payoff_metrics, return_band, verdict


def _trade(symbol, value, days=2):
    return dict(symbol=symbol, entry_date=1, exit_date=days+1, net_pnl=D(value),
                net_return=D(value)/100, hold_days=days)


def test_only_strict_yearly_returns_decide_even_when_drawdown_warns():
    base = dict(end_equity=D(1000000), max_drawdown=D("-.10"))
    win = compare(base, dict(end_equity=D("1000000.01"), max_drawdown=D("-.15001")))
    assert win["dd_warning"] == 1 and win["beats_return"] == 1
    tie = compare(base, dict(end_equity=D(1000000), max_drawdown=D("-.15")))
    assert tie["dd_warning"] == 0 and tie["beats_return"] == 0
    a, b = [dict(year=y, strategy="pay_floor", wins=0, **win) for y in (2025, 2026)]
    assert verdict([a, b], "pay_floor")
    assert not verdict([a, dict(b, **tie)], "pay_floor")
    assert not verdict([a, a], "pay_floor")
    assert not verdict([a], "pay_floor")
    assert not verdict([a, b], "strong_reclaim")


def test_three_different_profit_denominators_and_ties():
    rows = [_trade(k, 10) for k in "FEDCBA"] + [_trade("G", -20, 1), _trade("H", 0, 5)]
    info = payoff_metrics(rows, D(25))
    assert [r["top5_rank"] for r in rows] == [None, 5, 4, 3, 2, 1, None, None]
    assert info["top5_pnl"] == 50 and info["top5_positive_share"] == D(5)/6
    assert info["top5_closed_share"] == D("1.25") and info["top5_net_share"] == 2
    assert info["open_pnl"] == -15 and info["payoff"] == D("0.5")
    assert (info["avg_win_days"], info["avg_loss_days"], info["flat"]) == (2, 1, 1)
    buckets = list(distribution(rows))
    assert sum(r["count"] for r in buckets) == len(rows)
    assert sum(r["net_pnl"] for r in buckets) == 40


def test_no_fake_ratios_for_losses_or_no_sales():
    r = payoff_metrics([_trade("A", -1)], D(-2))
    assert r["avg_win"] is r["payoff"] is None
    assert r["top5_positive_share"] is r["top5_closed_share"] is r["top5_net_share"] is None
    r = payoff_metrics([], D(1))
    assert r["open_pnl"] == 1 and r["closed_pnl"] == 0 and r["avg_loss"] is None
    assert all(x["share"] is None for x in distribution([]))


def test_band_boundaries_are_disjoint():
    assert [return_band(D(rate)) for rate in (
        "-0.101", "-0.10", "-0.05", "-0.03", "0", "0.001", "0.03", "0.05", "0.10"
    )] == BANDS


def test_partial_sale_and_prior_round_do_not_double_count_dividends():
    history = [dict(symbol="A", side="BUY", amount=100, total_fee=5),
               dict(symbol="A", side="SELL", entry_cost_total=105, dividend_income=3),
               dict(symbol="A", side="BUY", amount=200, total_fee=5),
               dict(symbol="A", side="SELL", entry_cost_total=50, dividend_income=1)]
    events = [dict(symbol="A", gross_cash_amount=3), dict(symbol="A", gross_cash_amount=5)]
    held = [dict(symbol="A", date=6, entry_date=4, hold_days=3, name="甲", market_value=180, shares=100)]
    r, = open_positions([{"date": 6}], held, history, events)
    assert (r["entry_cost_total"], r["dividend_income"], r["net_pnl"]) == (155, 4, 29)
    with pytest.raises(ValueError):
        list(open_positions([{"date": 6}], [], history, events))
