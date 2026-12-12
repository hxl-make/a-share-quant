"""Issue #26。覆盖裁决的严格不等式、分母变化、拒单及期末未平仓。"""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from aquant.dual_attribution import REFERENCE, TradeIndex, attribute
from aquant.dual_study import Period, anchor_checksums, load_pool, passes, payoffs, verdict


CANDIDATE = "anchor_roll"


def _row(name, wins, closed=4, equity="200000.00", profitable=1):
    return dict(strategy=name, closed_trade_wins=wins, closed_trade_count=closed,
                end_equity=Decimal(equity), profitable_count=profitable)


def test_win_rate_and_return_strict_but_profitable_count_can_tie():
    base = _row(REFERENCE, 2)
    better = _row(CANDIDATE, 3, equity="200000.01")
    assert not passes(_row(CANDIDATE, 3), base)
    assert passes(better, base)
    assert not passes(_row(CANDIDATE, 3, 6, equity="200000.01"), base)
    assert not passes(_row(CANDIDATE, 3, equity="199999.99"), base)
    assert not passes(_row(CANDIDATE, 3, equity="200000.01", profitable=0), base)
    assert not passes(_row(CANDIDATE, 0, 0), base)
    assert not passes(better, _row(REFERENCE, 0, 0))
    p, q = (Period(y, summary=[base, better]) for y in (2025, 2026))
    assert verdict([p, q], CANDIDATE)
    assert not verdict([p, p], CANDIDATE)
    assert not verdict([p], CANDIDATE)
    q.summary = [base, _row(CANDIDATE, 2, equity="200000.01")]
    assert not verdict([p, q], CANDIDATE)


def test_matching_keeps_open_positions_separate_from_absent_entries_and_counts_partial_exits():
    p = Period(2025)
    for code in ("600000.SH", "600001.SH", "600002.SH"):
        for strategy in (REFERENCE, CANDIDATE):
            identity = dict(code=code, name=code, strategy=strategy)
            order = dict(**identity, trade_date="2025-01-03", signal_date="2025-01-02", side="BUY")
            if code == "600002.SH" and strategy == CANDIDATE:
                p.signals.append(dict(**order, status="rejected", reject_detail="开盘拒单"))
                continue
            p.signals.append(dict(**order, status="filled"))
            if code == "600001.SH" and strategy == CANDIDATE:
                continue
            split = code == "600000.SH" and strategy == REFERENCE
            for d in ([7, 6] if split else [6]):
                exit_date = date(2025, 1, d)
                pnl = Decimal(-d if strategy == REFERENCE else 9)
                p.closed.append(dict(**identity, entry_date=date(2025, 1, 3), exit_date=exit_date, net_pnl=pnl))
                p.signals.append(dict(**identity, trade_date=str(exit_date), side="SELL", status="filled",
                                      reason=f"卖出 {d}"))
    rows = list(TradeIndex(p).matched(2025, CANDIDATE))
    assert [r["cur_state"] for r in rows] == ["win", "partial", "open", "absent"]
    assert [r["part"] for r in rows] == [1, 2, 1, 1]
    assert rows[0]["ref_reason"] == "卖出 6"
    assert "拒单" in rows[-1]["cur_reason"]
    assert rows[2]["cur_pnl"] is None
    assert rows[0]["category"] == "同买亏转盈"
    assert sum(r["delta_pnl"] for r in rows) == 34


def test_contributions_account_for_changed_denominator_and_zero_profit():
    rows = [
        dict(year=2025, strategy=CANDIDATE, category=k, ref_state=s1, cur_state=s2,
             ref_pnl=a, cur_pnl=b, delta_pnl=Decimal((b or 0) - (a or 0)))
        for k, s1, s2, a, b in [
            ("同买均盈", "win", "win", 3, 4),
            ("仅参照亏", "loss", "absent", -1, None),
            ("参照未平·候选平", "open", "flat", None, 0),
            ("仅候选盈", "absent", "win", None, 9),
        ]
    ]
    base, cur = _row(REFERENCE, 1, 2), dict(_row(CANDIDATE, 2, 3), delta_closed_pnl=Decimal(11))
    groups = attribute(rows, base, cur)
    assert [r["contribution"] for r in groups] == [0, Decimal(1)/6, -Decimal(1)/6, Decimal(1)/6]
    with pytest.raises(ValueError):
        attribute(rows[:-1], base, cur)


def test_payoffs_do_not_count_breakeven_as_a_gain_or_loss():
    p = payoffs(list(map(Decimal, [0, 8, -4, 4])))
    assert p == dict(avg_win=6, avg_loss=-4, payoff_ratio=Decimal("1.5"), profit_factor=3, pnl_per_close=2)
    assert payoffs([Decimal(3)])["profit_factor"] is None
    assert payoffs([])["pnl_per_close"] is None


def test_anchor_checksums_are_pinned_for_all_eligible_symbols(tmp_path):
    folder = Path(__file__).resolve().parents[1] / "docs/reports/issue26_dual/inputs"
    for y in (2025, 2026):
        pool = {r["code"] for r in load_pool(folder, y) if r["status"] == "success"}
        assert set(anchor_checksums(folder, y)) == pool
    (tmp_path / "anchor.csv").write_text("year,code,ledger_sha256\n", encoding="utf-8")
    with pytest.raises(ValueError, match="前高突破"):
        anchor_checksums(tmp_path, 2025)


def test_two_stock_diagnostic_uses_equity_and_code_for_ties():
    from aquant.dual_study import concentration

    accounts = [{"code": c} for c in ("b", "d", "a", "c")]
    result = concentration(accounts, list(map(Decimal, (2, 1, 2, -7))))
    assert result == dict(top1_code="a", top1_delta=2, top2_code="b", top2_delta=2, delta_without_top2=-6)
