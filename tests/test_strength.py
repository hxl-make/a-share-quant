"""#31 横截面先排名、再过滤、最后由共享账户在下一交易日撮合。"""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from aquant.engine.portfolio import Instrument, run_portfolio
from aquant.models import BacktestConfig, CorporateAction, DailyBar
from aquant.strength import build_panel, rank_day


BREAK, TREND, RECLAIM = "strong_break", "strong_trend", "strong_reclaim"
DAYS = [date(2025, 2, 10) + timedelta(days=i // 5 * 7 + i % 5) for i in range(31)]
A, B, C, X, Y, Z = SYMBOLS = [f"60000{i}.SH" for i in range(6)]


def _row(symbol, **changes):
    record = dict(date=DAYS[20], symbol=symbol, close_t=D("10.01"), c1=D("9.70"), c2=D(10),
                  c5=D("9.50"), high20=D(10), signal_amount=D(15000), prev_amount=D(14999),
                  avg_amount=D(10000), up5=3)
    return {**record, **changes}


@pytest.mark.parametrize("strategy,invalid", [
    (BREAK, {"signal_amount": D("14999.99")}),
    (BREAK, {"high20": D("10.01")}),
    (TREND, {"up5": 2}),
    (TREND, {"high20": D("10.01")}),
    (TREND, {"signal_amount": D(10000)}),
    (RECLAIM, {"c1": D("9.71")}),
    (RECLAIM, {"close_t": D(10)}),
    (RECLAIM, {"prev_amount": D(15000)}),
])
def test_shape_boundaries_after_ranking(strategy, invalid):
    # 正样本恰好为均额的 1.5 倍、五日中上涨三次、昨日恰好跌 3%。
    leaders = rank_day([_row(A), _row(B, **invalid)])
    flags = {r["symbol"]: r["qualified"] for r in leaders if r["strategy"] == strategy}
    assert flags == {A: 1, B: 0}
    assert all(r["pool_size"] == 2 for r in leaders)


def test_each_score_has_its_own_rank_and_uses_unrounded_ratios():
    rows = [_row(A, close_t=D("10.02")), _row(B, c5=D("9.49")), _row(C, c1=D("9.69"))]
    best = {r["strategy"]: r["symbol"] for r in rank_day(rows) if r["pool_rank"] == 1}
    assert best == {BREAK: A, TREND: B, RECLAIM: C}
    # 可比价格极接近，先舍入百分比会把成交额较大的 C 错排在首位。
    rows = [_row(C, signal_amount=D(20000)), _row(B), _row(A), _row(X, c2=D("9.99"), high20=D("9.9999999999"))]
    rank_day(rows)
    assert {r["symbol"]: r["rank_break"] for r in rows} == {X: 1, C: 2, A: 3, B: 4}


def test_rank_requires_unique_symbols_and_a_single_date():
    assert rank_day([]) == []
    with pytest.raises(ValueError):
        rank_day([_row(A), _row(A)])
    with pytest.raises(ValueError):
        rank_day([_row(A), _row(B, date=DAYS[21])])


def _stock(symbol, tail, *, volumes=None, opens=None, suspended=(), actions=()):
    prices = [D(10)] * 20 + list(map(D, tail))
    bars = []
    for i, close in enumerate(prices):
        opening = D((opens or {}).get(i, close))
        volume = 0 if i in suspended else (volumes or {}).get(i, 100_000)
        bars.append(DailyBar(symbol, DAYS[i], opening, max(opening, close), min(opening, close),
                             close, prices[i - 1] if i else None, volume, close * volume,
                             is_suspended=i in suspended, source="synthetic"))
    return Instrument(BacktestConfig(symbol, DAYS[0], bars[-1].trade_date), bars, actions)


def _run(pool, strategy=BREAK):
    _, leaders = build_panel(pool)
    return run_portfolio(pool, strategy, limit=5, weight=D("0.20"), leaders=leaders)


def test_missing_panel_or_mismatched_signal_cannot_trade():
    pool = {A: _stock(A, ["10.20", "10.20"], volumes={20: 200_000})}
    with pytest.raises(ValueError, match="排名"):
        run_portfolio(pool, BREAK, limit=5, weight=D("0.20"))
    _, leaders = build_panel({A: _stock(A, ["10.10"], volumes={20: 200_000})})
    with pytest.raises(ValueError, match="行情"):
        run_portfolio(pool, BREAK, limit=5, weight=D("0.20"), leaders=leaders)


def test_pool_requires_complete_valid_window_and_recovers_after_bad_day_rolls_off():
    pool = {A: _stock(A, [10] * 3), B: _stock(B, [10] * 3, suspended=(1,)),
            C: _stock(C, [10] * 3, volumes={20: 0})}
    ranks, leaders = build_panel(pool)
    assert {(r["date"], r["symbol"]) for r in ranks} == {
        (DAYS[20], A), (DAYS[21], A), (DAYS[22], A), (DAYS[22], B),
    }
    assert all(r["pool_size"] == (2 if r["date"] == DAYS[22] else 1) for r in leaders)
    assert not any(r["qualified"] for r in leaders)


def test_split_aligns_only_visible_prices_and_does_not_rewrite_yesterday():
    split = CorporateAction(A, DAYS[21], record_date=DAYS[20], share_listing_date=DAYS[21],
                            transfer_ratio=D(1))
    before = build_panel({A: _stock(A, [10])})
    full = build_panel({A: _stock(A, [10, "5.10"], volumes={21: 300_000}, actions=(split,))})
    for short, extended in zip(before, full, strict=True):
        assert short == [r for r in extended if r["date"] == DAYS[20]]
    today, = [r for r in full[1] if r["date"] == DAYS[21] and r["strategy"] == BREAK]
    assert today["c1"] == today["c5"] == today["high20"] == D(5)
    assert today["avg_amount"] == D(1_000_000)
    assert today["strength"] == D("0.02") and today["qualified"] == 1


def test_top_five_before_filters_and_no_sixth_after_limit_up_rejection():
    # A 形态不合格，B 次日涨停拒买。Z 排名第六，即使放量也不递补。
    pool = {s: _stock(s, [f"10.{6 - i}0", "10.10"], volumes={20: 100_000 if s == A else 200_000},
                      opens={21: "11.55"} if s == B else None)
            for i, s in enumerate(SYMBOLS)}
    result = _run(pool)
    buys = [r for r in result.orders if r["side"] == "BUY"]
    assert [(r["symbol"], r["pool_rank"], r["rank"], r["status"]) for r in buys] == [
        (B, 2, 1, "rejected"), (C, 3, 2, "filled"), (X, 4, 3, "filled"), (Y, 5, 4, "filled"),
    ]
    assert "LIMIT_UP_OPEN" in buys[0]["detail"]
    assert all(r["pool_size"] == 6 and r["trade_date"] == DAYS[21] for r in buys)


def test_strongest_first_shares_one_cash_balance_and_five_slots():
    # 排名与成交额、代码方向相反。第六名次日独自放量，但再下一日仍无空位。
    pool = {s: _stock(s, [f"10.{i}0", "10.60" if s == A else "10.40", "10.40"],
                      volumes={20: 300_000 - i * 20_000, 21: 500_000 if s == A else 100_000},
                      opens={21: "9.99"})
            for i, s in enumerate(SYMBOLS)}
    result = _run(pool)
    buys = [r for r in result.orders if r["side"] == "BUY"]
    assert [r["symbol"] for r in buys] == list(reversed(SYMBOLS))
    assert [r["quantity"] for r in buys[:5]] == [20_000] * 4 + [19_900]
    assert all(r["fill_price"] == D(10) and r["cash_after"] >= 0 for r in buys[:5])
    assert buys[-1]["trade_date"] == DAYS[22] and buys[-1]["status"] == "squeezed"
    assert result.daily[-1]["positions"] == result.daily[-2]["positions"] == 5


def test_held_leader_counts_toward_top_five_without_another_buy():
    pool = {s: _stock(s, ["10.10" if s == A else "10", "10.80" if s == A else f"10.{7 - i}0", "10.50"],
                      volumes={20: 200_000 if s == A else 100_000, 21: 200_000})
            for i, s in enumerate(SYMBOLS)}
    buys = [r for r in _run(pool).orders if r["side"] == "BUY"]
    assert [r["symbol"] for r in buys] == SYMBOLS[:5]
    assert [r["pool_rank"] for r in buys] == [1, 2, 3, 4, 5]
    assert [r["rank"] for r in buys] == [1, 1, 2, 3, 4]


@pytest.mark.parametrize("strategy", [BREAK, TREND, RECLAIM])
def test_all_candidates_share_timeout_and_keep_original_exit_on_retry(strategy):
    # 五日内严格上涨三次，昨跌 3%，今放量收复。第 3 日收盘到期，随后跌停拒卖一次。
    stock = _stock(A, ["9.50", "9.60", "9.60", "10", "9.70", "10.10"] + ["10.10"] * 5,
                   volumes={25: 200_000}, opens={29: "9.09"})
    buy, refused, sold = _run({A: stock}, strategy).orders
    assert buy["signal_date"] == DAYS[25] and buy["trade_date"] == DAYS[26]
    assert buy["up5"] == 3 and buy["pool_rank"] == buy["pool_size"] == 1
    assert refused["status"] == "rejected" and "LIMIT_DOWN_OPEN" in refused["detail"]
    assert refused["signal_date"] == sold["signal_date"] == DAYS[28]
    assert sold["exit_type"] == "timeout" and sold["held_at_signal"] == 3
    assert sold["trade_date"] == DAYS[30] and sold["status"] == "filled"
