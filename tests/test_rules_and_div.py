"""验收测试 2：T+1、部分可卖、零股、停牌、开盘封板与滑点截断、分红到账分离、主板范围护栏。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from aquant.config import UnsupportedScopeError
from aquant.engine.ledger import DailyLedgerEngine
from aquant.engine.rules import compute_price_limits, evaluate_open_execution
from aquant.models import (
    BacktestConfig,
    CorporateAction,
    DailyBar,
    OrderIntent,
    PortfolioView,
    SecurityInfo,
    Side,
    StrategyMarketView,
)
from aquant.strategies.base import Strategy


class ScriptedStrategy(Strategy):
    name = "scripted_rules_test"

    def __init__(self, schedule: dict[date, list[OrderIntent]]) -> None:
        self._schedule = schedule

    def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
        return list(self._schedule.get(view.as_of, []))


def _sec(symbol: str = "600000.SH", name: str = "浦发银行", ipo_date: date = date(1999, 11, 10)) -> SecurityInfo:
    ex = symbol.split(".")[1]
    return SecurityInfo(
        symbol=symbol,
        name=name,
        exchange=ex,
        security_type="STOCK",
        board="MAINBOARD",
        ipo_date=ipo_date,
    )


def _bar(
    d: date,
    open_p: str,
    close_p: str,
    preclose: str,
    symbol: str = "600000.SH",
    high_p: str | None = None,
    low_p: str | None = None,
    volume: int = 1_000_000,
    is_suspended: bool = False,
    is_st: bool = False,
) -> DailyBar:
    op = Decimal(open_p)
    cl = Decimal(close_p)
    hi = Decimal(high_p) if high_p is not None else max(op, cl)
    lo = Decimal(low_p) if low_p is not None else min(op, cl)
    return DailyBar(
        symbol=symbol,
        trade_date=d,
        open=op,
        high=hi,
        low=lo,
        close=cl,
        preclose=Decimal(preclose),
        volume=0 if is_suspended else volume,
        amount=Decimal("0") if is_suspended else cl * Decimal(volume),
        is_suspended=is_suspended,
        is_st=is_st,
    )


def test_slippage_clamp_and_open_limit_lock_both_sides() -> None:
    """Issue #2 定稿规则：先验开盘封板，通过后再施不利滑点并截断至 [limit_down, limit_up]（买卖对称）。"""
    limit_down, limit_up = compute_price_limits("600000.SH", date(2024, 3, 12), prev_close=Decimal("10.00"))
    assert limit_down == Decimal("9.00")
    assert limit_up == Decimal("11.00")

    # 买方：开盘 10.99（未封涨停）-> 1 档滑点恰到 11.00；3 档滑点截断至 11.00
    bar_near_up = _bar(date(2024, 3, 12), "10.99", "10.99", "10.00")
    fill_1, err_1 = evaluate_open_execution(bar_near_up, Side.BUY, limit_down, limit_up, slippage_ticks=1)
    fill_3, err_3 = evaluate_open_execution(bar_near_up, Side.BUY, limit_down, limit_up, slippage_ticks=3)
    assert err_1 is None and fill_1 == Decimal("11.00")
    assert err_3 is None and fill_3 == Decimal("11.00")

    # 买方：开盘已在涨停 11.00（即使盘中最低回落至 10.50 且有大成交量）仍保守拒单
    bar_lock_up = _bar(date(2024, 3, 12), "11.00", "10.80", "10.00", high_p="11.00", low_p="10.50", volume=5_000_000)
    fill_lu, err_lu = evaluate_open_execution(bar_lock_up, Side.BUY, limit_down, limit_up, slippage_ticks=1)
    assert fill_lu is None and err_lu is not None and err_lu[0] == "LIMIT_UP_OPEN"

    # 对称卖方：开盘 9.01（未封跌停）-> 1 档滑点恰到 9.00；3 档滑点截断至 9.00
    bar_near_dn = _bar(date(2024, 3, 12), "9.01", "9.01", "10.00")
    sfill_1, serr_1 = evaluate_open_execution(bar_near_dn, Side.SELL, limit_down, limit_up, slippage_ticks=1)
    sfill_3, serr_3 = evaluate_open_execution(bar_near_dn, Side.SELL, limit_down, limit_up, slippage_ticks=3)
    assert serr_1 is None and sfill_1 == Decimal("9.00")
    assert serr_3 is None and sfill_3 == Decimal("9.00")

    # 对称卖方：开盘已在跌停 9.00 -> 保守拒单
    bar_lock_dn = _bar(date(2024, 3, 12), "9.00", "9.40", "10.00", high_p="9.50", low_p="9.00", volume=5_000_000)
    sfill_ld, serr_ld = evaluate_open_execution(bar_lock_dn, Side.SELL, limit_down, limit_up, slippage_ticks=1)
    assert sfill_ld is None and serr_ld is not None and serr_ld[0] == "LIMIT_DOWN_OPEN"


def test_t_plus_1_partial_sellable_odd_lot_and_suspension_retry() -> None:
    """验证 T+1 可卖追踪、部分可卖（含送股未上市锁定）、零股必须一次性卖完、停牌拒单及买单过期 vs 卖单重试。"""
    symbol = "600000.SH"
    bars = [
        _bar(date(2024, 5, 6), "10.00", "10.00", "10.00"),  # D0: 收盘发买 1000 股
        _bar(date(2024, 5, 7), "10.00", "10.00", "10.00"),  # D1: 开盘买 1000（当日可卖 0）；收盘再买 100 股
        _bar(date(2024, 5, 8), "10.00", "10.00", "10.00"),  # D2: 开盘买 100（收盘总 1100，可卖 1000）；收盘发买单但 D3 停牌
        _bar(date(2024, 5, 9), "10.00", "10.00", "10.00", is_suspended=True),  # D3: 停牌，买单拒单并到期
        _bar(date(2024, 5, 10), "10.00", "10.00", "10.00"),  # D4: 复牌，确认 D3 买单不会续跑；收盘发除权前持仓 1100 股
        # D5: 送股 10 送 0.5（bonus_ratio=0.05 -> 55 股零股），于 D6 上市流通；同时 D4 收盘发清仓意图
        _bar(date(2024, 5, 13), "9.52", "9.52", "10.00"),
        _bar(date(2024, 5, 14), "9.52", "9.52", "9.52"),  # D6: 55 股零股解锁，退出意图自动清仓 55 股
    ]
    actions = [
        CorporateAction(
            symbol=symbol,
            record_date=date(2024, 5, 10),
            ex_date=date(2024, 5, 13),
            pay_date=date(2024, 5, 13),
            share_listing_date=date(2024, 5, 14),
            bonus_ratio=Decimal("0.05"),  # 1100 * 0.05 = 55 股零股
        )
    ]

    strategy = ScriptedStrategy(
        {
            date(2024, 5, 6): [
                OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 5, 6), quantity=1000, allow_shrink_to_cash=False)
            ],
            date(2024, 5, 7): [
                OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 5, 7), quantity=100, allow_shrink_to_cash=False)
            ],
            date(2024, 5, 8): [
                OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 5, 8), quantity=100, allow_shrink_to_cash=False)
            ],
            date(2024, 5, 10): [
                OrderIntent(symbol=symbol, side=Side.SELL, signal_date=date(2024, 5, 10), sell_all=True, reason="测试清仓")
            ],
        }
    )

    cfg = BacktestConfig(
        symbol=symbol,
        start_date=date(2024, 5, 6),
        end_date=date(2024, 5, 14),
        initial_cash=Decimal("50000.00"),
        slippage_ticks=0,
    )
    res = DailyLedgerEngine().run(cfg, strategy, bars, corp_actions=actions, security_info=_sec(symbol))

    # 验证 D1 收盘总持仓 1000、可卖 0（T+1）
    eq_by_date = {e.trade_date: e for e in res.daily_equity}
    assert eq_by_date[date(2024, 5, 7)].shares_total == 1000
    assert eq_by_date[date(2024, 5, 7)].shares_sellable == 0

    # 验证 D2 收盘总持仓 1100、可卖 1000（部分可卖）
    assert eq_by_date[date(2024, 5, 8)].shares_total == 1100
    assert eq_by_date[date(2024, 5, 8)].shares_sellable == 1000

    # 验证 D3 停牌买单拒单，且 D4 不会续跑该过期买单
    susp_rejs = [r for r in res.rejections if r.trade_date == date(2024, 5, 9)]
    assert len(susp_rejs) == 1 and susp_rejs[0].reason_code == "SUSPENDED"
    assert all(t.trade_date != date(2024, 5, 10) for t in res.trades)

    # 验证 D5（送股日）卖出已可卖的 1100 股，剩余 55 股零股未上市锁定；D6 解锁后自动清仓 55 股零股
    sells = [t for t in res.trades if t.side == Side.SELL]
    assert len(sells) == 2
    assert sells[0].trade_date == date(2024, 5, 13) and sells[0].quantity == 1100
    assert sells[1].trade_date == date(2024, 5, 14) and sells[1].quantity == 55
    assert res.final_shares == 0


def test_odd_lot_partial_sell_rejected_full_odd_lot_allowed() -> None:
    """验证主板零股规则：不足 100 股时部分卖出被拒（ODD_LOT_MUST_SELL_ALL），一次性全卖通过。"""
    symbol = "600000.SH"
    bars = [
        _bar(date(2024, 6, 3), "10.00", "10.00", "10.00"),
        _bar(date(2024, 6, 4), "10.00", "10.00", "10.00"),  # 买 1000 股
        _bar(date(2024, 6, 5), "9.52", "9.52", "10.00"),    # 除权 10 送 0.5 -> +50 股（当日流通）
        _bar(date(2024, 6, 6), "9.52", "9.52", "9.52"),     # 卖 1000 股，余 50 股零股
        _bar(date(2024, 6, 7), "9.52", "9.52", "9.52"),     # 尝试只卖 20 股 -> 拒单
        _bar(date(2024, 6, 11), "9.52", "9.52", "9.52"),    # 一次性全卖 50 股 -> 成交
    ]
    actions = [
        CorporateAction(
            symbol=symbol,
            record_date=date(2024, 6, 4),
            ex_date=date(2024, 6, 5),
            pay_date=date(2024, 6, 5),
            share_listing_date=date(2024, 6, 5),
            bonus_ratio=Decimal("0.05"),
        )
    ]
    strategy = ScriptedStrategy(
        {
            date(2024, 6, 3): [OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 6, 3), quantity=1000)],
            date(2024, 6, 5): [OrderIntent(symbol=symbol, side=Side.SELL, signal_date=date(2024, 6, 5), quantity=1000)],
            date(2024, 6, 6): [OrderIntent(symbol=symbol, side=Side.SELL, signal_date=date(2024, 6, 6), quantity=20)],
            date(2024, 6, 7): [OrderIntent(symbol=symbol, side=Side.SELL, signal_date=date(2024, 6, 7), quantity=50)],
        }
    )
    cfg = BacktestConfig(symbol=symbol, start_date=date(2024, 6, 3), end_date=date(2024, 6, 11), initial_cash=Decimal("20000.00"), slippage_ticks=0)
    res = DailyLedgerEngine().run(cfg, strategy, bars, corp_actions=actions, security_info=_sec(symbol))

    assert any(r.trade_date == date(2024, 6, 7) and r.reason_code == "ODD_LOT_MUST_SELL_ALL" for r in res.rejections)
    assert res.trades[-1].trade_date == date(2024, 6, 11) and res.trades[-1].quantity == 50
    assert res.final_shares == 0


def test_spd_bank_2024_07_18_dividend_321_and_separated_pay_date() -> None:
    """浦发银行 2024-07-17 登记/07-18 除息 0.321 元：1,000 股税前 321.00 元单次入账 + 派息前现金不可用验证。"""
    symbol = "600000.SH"

    # 场景 A：登记 07-17、除息并派息 07-18（浦发银行真实口径）
    bars_a = [
        _bar(date(2024, 7, 16), "8.50", "8.50", "8.50"),
        _bar(date(2024, 7, 17), "8.50", "8.50", "8.50"),  # 买 1,000 股，收盘登记确权
        _bar(date(2024, 7, 18), "8.18", "8.18", "8.50"),  # 除息参考价 = 8.50 - 0.321 = 8.179 -> 8.18
        _bar(date(2024, 7, 19), "8.18", "8.18", "8.18"),
    ]
    action_a = CorporateAction(
        symbol=symbol,
        record_date=date(2024, 7, 17),
        ex_date=date(2024, 7, 18),
        pay_date=date(2024, 7, 18),
        cash_div_per_share=Decimal("0.321"),
    )
    strat_a = ScriptedStrategy(
        {date(2024, 7, 16): [OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 7, 16), quantity=1000)]}
    )
    cfg_a = BacktestConfig(symbol=symbol, start_date=date(2024, 7, 16), end_date=date(2024, 7, 19), initial_cash=Decimal("10000.00"), slippage_ticks=0)
    res_a = DailyLedgerEngine().run(cfg_a, strat_a, bars_a, corp_actions=[action_a], security_info=_sec(symbol))

    # 买入 1000 * 8.50 = 8500，佣金 5.00 + 过户费 0.09 = 5.09，买后现金 1494.91
    # 07-18 派息 321.00 单次入账 -> 现金 1815.91，应收股利 0.00
    assert len(res_a.dividends) == 1
    assert res_a.dividends[0].gross_cash_amount == Decimal("321.00")
    assert res_a.dividends[0].settled is True
    assert res_a.dividends[0].settled_date == date(2024, 7, 18)
    assert res_a.final_cash == Decimal("1815.91")
    assert res_a.final_receivable_dividend == Decimal("0.00")
    # 净值只计一次分红：1815.91 + 1000 * 8.18 = 9995.91（较 07-17 收盘 9994.91 仅差参考价四舍五入的 0.001*1000=1.00）
    assert res_a.final_equity == Decimal("9995.91")

    # 场景 B：除息日（07-18）与派息到账日（07-22）分离，验证派息前现金不可动用
    bars_b = [
        _bar(date(2024, 7, 16), "8.50", "8.50", "8.50"),
        _bar(date(2024, 7, 17), "8.50", "8.50", "8.50"),  # 买 1000 股，剩余现金 694.91（初始 9200.00）
        _bar(date(2024, 7, 18), "8.18", "8.18", "8.50"),  # 除息：应收 +321.00，现金仍 694.91
        _bar(date(2024, 7, 19), "8.00", "8.00", "8.18"),  # 尝试再买 100 股（需 805.01）：现金 694.91 不够（应收未到账）-> 拒单！
        _bar(date(2024, 7, 22), "8.00", "8.00", "8.00"),  # 派息到账：现金变为 1015.91 -> 再买 100 股成交！
    ]
    action_b = CorporateAction(
        symbol=symbol,
        record_date=date(2024, 7, 17),
        ex_date=date(2024, 7, 18),
        pay_date=date(2024, 7, 22),
        cash_div_per_share=Decimal("0.321"),
    )
    strat_b = ScriptedStrategy(
        {
            date(2024, 7, 16): [OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 7, 16), quantity=1000, allow_shrink_to_cash=False)],
            date(2024, 7, 18): [OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 7, 18), quantity=100, allow_shrink_to_cash=False)],
            date(2024, 7, 19): [OrderIntent(symbol=symbol, side=Side.BUY, signal_date=date(2024, 7, 19), quantity=100, allow_shrink_to_cash=False)],
        }
    )
    cfg_b = BacktestConfig(symbol=symbol, start_date=date(2024, 7, 16), end_date=date(2024, 7, 22), initial_cash=Decimal("9200.00"), slippage_ticks=0)
    res_b = DailyLedgerEngine().run(cfg_b, strat_b, bars_b, corp_actions=[action_b], security_info=_sec(symbol))

    eq_b = {e.trade_date: e for e in res_b.daily_equity}
    assert eq_b[date(2024, 7, 18)].cash == Decimal("694.91")
    assert eq_b[date(2024, 7, 18)].receivable_dividend == Decimal("321.00")
    assert any(r.trade_date == date(2024, 7, 19) and r.reason_code == "INSUFFICIENT_CASH" for r in res_b.rejections)
    assert any(t.trade_date == date(2024, 7, 22) and t.side == Side.BUY and t.quantity == 100 for t in res_b.trades)
    assert res_b.final_receivable_dividend == Decimal("0.00")


def test_v01_scope_guards_reject_unsupported_boards_st_ipo_and_actions() -> None:
    """验证 v0.1 范围护栏：非主板、ST、新股初期、配股、缺除权参考价均明确报错（含代码、日期、原因）。"""
    engine = DailyLedgerEngine()
    noop = ScriptedStrategy({})

    # 1) 非主板代码拦截（创业板、科创板、北交所、ETF）
    for bad_sym in ("300750.SZ", "688981.SH", "830799.BJ", "510300.SH"):
        cfg = BacktestConfig(symbol=bad_sym, start_date=date(2024, 1, 2), end_date=date(2024, 1, 3))
        with pytest.raises(UnsupportedScopeError) as exc:
            engine.run(cfg, noop, [_bar(date(2024, 1, 2), "10.00", "10.00", "10.00", symbol=bad_sym)])
        assert bad_sym in str(exc.value)

    # 2) ST 当日状态拦截
    cfg_ok = BacktestConfig(symbol="600000.SH", start_date=date(2024, 1, 2), end_date=date(2024, 1, 3))
    with pytest.raises(UnsupportedScopeError) as exc_st:
        engine.run(cfg_ok, noop, [_bar(date(2024, 1, 2), "10.00", "10.00", "10.00", is_st=True)], security_info=_sec())
    assert "600000.SH" in str(exc_st.value) and "2024-01-02" in str(exc_st.value)

    # 3) 新股上市前 5 个交易日拦截
    ipo_sec = _sec("600999.SH", "新股样例", ipo_date=date(2024, 1, 2))
    cfg_ipo = BacktestConfig(symbol="600999.SH", start_date=date(2024, 1, 2), end_date=date(2024, 1, 3))
    with pytest.raises(UnsupportedScopeError) as exc_ipo:
        engine.run(cfg_ipo, noop, [_bar(date(2024, 1, 2), "10.00", "12.00", "10.00", symbol="600999.SH")], security_info=ipo_sec)
    assert "600999.SH" in str(exc_ipo.value) and "2024-01-02" in str(exc_ipo.value)

    # 4) 不支持的公司行为（配股）拦截
    bad_action = CorporateAction(symbol="600000.SH", ex_date=date(2024, 1, 3), allotment_ratio=Decimal("0.3"))
    bars_2 = [
        _bar(date(2024, 1, 2), "10.00", "10.00", "10.00"),
        _bar(date(2024, 1, 3), "9.00", "9.00", "10.00"),
    ]
    with pytest.raises(UnsupportedScopeError) as exc_act:
        engine.run(cfg_ok, noop, bars_2, corp_actions=[bad_action], security_info=_sec())
    assert "600000.SH" in str(exc_act.value) and "2024-01-03" in str(exc_act.value)

    # 5) 除权日缺少前收盘价导致参考价无法确认 -> 拦截
    no_preclose_bar = DailyBar(
        symbol="600000.SH",
        trade_date=date(2024, 1, 2),
        open=Decimal("9.50"),
        high=Decimal("9.60"),
        low=Decimal("9.40"),
        close=Decimal("9.50"),
        preclose=None,
        volume=1_000_000,
        amount=Decimal("9500000"),
    )
    div_day0 = CorporateAction(symbol="600000.SH", ex_date=date(2024, 1, 2), cash_div_per_share=Decimal("0.50"))
    with pytest.raises(UnsupportedScopeError) as exc_ref:
        engine.run(cfg_ok, noop, [no_preclose_bar], corp_actions=[div_day0], security_info=_sec())
    assert "2024-01-02" in str(exc_ref.value)
