"""独立验证裁决、单笔期望、部分平仓分摊与空仓口径。"""

from decimal import Decimal as D

import pytest

from aquant.strength_study import STRONG, exposure, paired_cost, rank_evidence, verdict


def _score(year, strategy, equity, wins, n):
    return dict(year=year, strategy=strategy, end_equity=D(equity), wins=wins, closed=n)


def test_verdict_needs_both_years_both_metrics_and_ignores_secondary_control():
    rows = [_score(y, "ma_anchor_break", "1000000", 1, 3) for y in (2025, 2026)]
    rows += [_score(y, "rot_reclaim", "2000000", 10, 10) for y in (2025, 2026)]
    rows.append(_score(2025, STRONG[0], "1000000.01", 33334, 100000))
    assert not verdict(rows, STRONG[0])
    for amount, wins, n, passed in [
        ("1000000.01", 33334, 100000, True), ("1000000.00", 5, 6, False),
        ("1000000.01", 2, 6, False), ("1000000.01", 0, 0, False),
    ]:
        assert verdict(rows + [_score(2026, STRONG[0], amount, wins, n)], STRONG[0]) == passed
    assert not verdict(rows, "rot_reclaim")


def test_closed_only_means_and_both_idle_denominators():
    days = [dict(pool_size=n, positions=q) for n, q in [(0, 0), (3, 0), (2, 1)]]
    trades = [dict(net_pnl=D(10), net_return=D(".10"), cost_rate=D(".01"), gross_rate=D(".11")),
              dict(net_pnl=D(-10), net_return=D("-.01"), cost_rate=D(".02"), gross_rate=D(".01"))]
    r = exposure(STRONG[2], days, trades)
    assert r["expect_pnl"] == 0 and r["expect_return"] == D(".045")
    assert r["mean_cost_rate"] == D(".015") and r["mean_gross_rate"] == D(".06")
    assert r["empty_ratio"] == D(2) / 3 and r["empty_valid_ratio"] == D(".5")
    empty = exposure("ma_anchor_break", days[:1], [])
    assert empty["expect_return"] is None and empty["empty_valid_ratio"] is None


def test_split_sale_releases_all_entry_fees_and_slippage_without_rounding_loss():
    basis = dict(cost=D(300), total_fee=D(5), slippage=D(1))
    sale = dict(entry_cost_total=D(100), total_fee=D(5), slippage=D(1), net_return=D(".03"))
    rows = [paired_cost(basis, dict(sale, position_after=q)) for q in (200, 100, 0)]
    assert sum(r["fees"] for r in rows) == 20
    assert sum(r["slippage"] for r in rows) == 4
    assert all(r["gross_rate"] - r["cost_rate"] == D(".03") for r in rows)
    assert not any(basis.values())
    with pytest.raises(ValueError):
        paired_cost(basis, dict(sale, position_after=0))


def test_public_ranks_keep_ties_without_redistributing_all_prices():
    sample = [dict(symbol=k, date="2025-03-20", signal_amount=D(a), close_t=D(10),
                   high20=D(10), c1=D(10), c5=D(10), rank_break=i, rank_reclaim=i, rank_trend=i)
              for i, (k, a) in enumerate([("A", 9), ("B", 9), ("C", 8)], 1)]
    rows = list(rank_evidence(2025, sample))
    assert [r["amount_rank"] for r in rows] == [1, 1, 3]
    assert all("close_t" not in r and "signal_amount" not in r and r["score_trend"] == 0 for r in rows)
