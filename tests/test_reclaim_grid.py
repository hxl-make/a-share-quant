"""#33 只改变指定的四个参数。用合成价格直接检验下单时点与四笔压力重播。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant._issue33.strategy import build_panel
from aquant.engine.portfolio import Instrument
from aquant.models import BacktestConfig, DailyBar
from aquant.reclaim_grid import CELLS, ORIGIN, Cell, account, first_four
from aquant.reclaim_study import attribution, compare


def stock(i, tail):
    s = f"6000{i:02}.SH"
    days = [date(2025, 2, 10) + timedelta(days=j // 5 * 7 + j % 5) for j in range(28)]
    closes = [D(10)] * 19 + [D("9.70"), D("10.10")] + list(map(D, tail))
    bars = []
    for j, c in enumerate(closes):
        o = D("9.99") if j == 21 else c
        volume = 200000 if j == 20 else 100000
        bars.append(DailyBar(s, days[j], o, max(o, c), min(o, c), c, closes[j-1] if j else None,
                             volume, c * volume, source="synthetic"))
    return Instrument(BacktestConfig(s, days[0], bars[-1].trade_date), bars)


def sample(tail, n=1):
    pool = {x.config.symbol: x for x in (stock(i, tail) for i in range(n))}
    _, leaders = build_panel(pool, top=7)
    usable = [r for r in leaders if r["strategy"] == "strong_reclaim" and r["qualified"]]
    sizes = {bar.trade_date: n if i >= 20 else 0 for i, bar in enumerate(next(iter(pool.values())).bars)}
    benchmark = dict(end_equity=D(1000000), closed=4, wins=2)
    return 2025, {s: s for s in pool}, sizes, benchmark, pool, usable


def test_cartesian_grid_and_register():
    assert len(CELLS) == len({c.label for c in CELLS}) == 81
    assert sum(c.adjacent for c in CELLS) == 8
    assert ORIGIN.label == "r5_d3_l3_p5" and not ORIGIN.adjacent
    for kw in [dict(top=6), dict(days=5), dict(loss=1), dict(profit=3)]:
        with pytest.raises(ValueError):
            Cell(**kw)


@pytest.mark.parametrize("days", (2, 3, 4))
def test_timeout_uses_parameter(days):
    r = account(sample(["10.10"] * 5), Cell(days=days))
    sale, = r["closed"]
    assert sale["hold_days"] == days and sale["exit_type"] == "timeout"
    assert r["summary"][0]["overdue"] == 0


@pytest.mark.parametrize("loss", (2, 3, 4))
def test_stop_at_exact_threshold_has_priority_over_weakness(loss):
    r = account(sample([D(10) - D(loss)/10, 10]), Cell(loss=loss))
    assert r["closed"][0]["exit_type"] == "stop"


@pytest.mark.parametrize("profit", (4, 5, 6))
def test_take_profit_at_exact_threshold(profit):
    r = account(sample([D(10) + D(profit)/10, 10]), Cell(profit=profit))
    assert r["closed"][0]["exit_type"] == "take"


def test_rank_cutoff_does_not_change_slots_or_refill_blocked_orders():
    data = sample(["10.10"] * 5, 8)
    narrow, base, wide = [account(data, Cell(top=n)) for n in (3, 5, 7)]
    assert [x["summary"][0]["buy_signals"] for x in [narrow, base, wide]] == [3, 5, 7]
    assert len(wide["squeezed"]) == 2
    assert all(r["pool_size"] == 8 for r in wide["closed"])
    blocked = first_four(base["closed"])
    stress = account(data, ORIGIN, blocked=blocked)
    assert len(stress["closed"]) == 1 and stress["closed"][0]["pool_rank"] == 5
    assert stress["summary"][0]["scenario"] == "drop4"
    assert account(data, ORIGIN) == base


def test_grid_requires_all_accounts_and_ignores_stress_for_hits():
    records = [dict(year=y, scenario=cell.label, **cell.fields(), net_return=D("0.04"),
                    win_rate=D("0.5"), beats_return=int(y == 2025), beats_win=1)
               for y in (2025, 2026) for cell in CELLS]
    records.extend(dict(year=y, scenario="drop4") for y in (2025, 2026))
    assert all(r["hits"] == 3 and not r["passed"] for r in compare(records))
    for bad in (records[:-1], records + records[:1]):
        with pytest.raises(ValueError):
            list(compare(bad))


def test_weighted_change_in_trade_expectation_is_exact():
    a = dict(year="2025", flat=0, win_rate=D(".4"), avg_win=D(10), avg_loss=D(-10), expect_pnl=D(-2))
    b = dict(year="2026", flat=0, win_rate=D(".5"), avg_win=D(12), avg_loss=D(-8), expect_pnl=D(2))
    assert [r["contribution"] for r in attribution([b, a])] == [D(2), D(".9"), D("1.1")]
    with pytest.raises(ValueError):
        attribution([a, dict(b, expect_pnl=D(3))])
