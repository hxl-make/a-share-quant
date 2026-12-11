"""验收测试 1：跨 2023-08-28 印花税调整日（及过户费切换/最低佣金）逐分对账。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from aquant.config import UnsupportedScopeError, calculate_fees
from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import (
    BacktestConfig,
    DailyBar,
    OrderIntent,
    PortfolioView,
    SecurityInfo,
    Side,
    StrategyMarketView,
)
from aquant.strategies.base import Strategy


class ScriptedStrategy(Strategy):
    """按指定信号日输出固定意图的确定性测试策略。"""

    name = "scripted_tax_test"

    def __init__(self, schedule: dict[date, list[OrderIntent]]) -> None:
        self._schedule = schedule

    def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
        return list(self._schedule.get(view.as_of, []))


def _make_bar(symbol: str, d: date, price: str = "10.00") -> DailyBar:
    p = Decimal(price)
    return DailyBar(
        symbol=symbol,
        trade_date=d,
        open=p,
        high=p,
        low=p,
        close=p,
        preclose=p,
        volume=1_000_000,
        amount=p * Decimal(1_000_000),
    )


def test_cross_2023_08_28_stamp_tax_switch_exact_ledger() -> None:
    """Issue #1 / #2 约定手算对账用例：期末零持仓、现金精确等于 29,968.60 元。"""
    symbol = "600000.SH"
    sec = SecurityInfo(
        symbol=symbol,
        name="浦发银行",
        exchange="SH",
        security_type="STOCK",
        board="MAINBOARD",
        ipo_date=date(1999, 11, 10),
    )

    # 2023-08-23 收盘发买单 -> 08-24 开盘买 2,000 股 @ 10.00
    # 2023-08-24 收盘发卖单 -> 08-25 开盘卖 1,000 股 @ 10.00（旧印花税 0.1%）
    # 2023-08-25 收盘发卖单 -> 08-28 开盘卖 1,000 股 @ 10.00（新印花税 0.05%）
    bars = [
        _make_bar(symbol, date(2023, 8, 23), "10.00"),
        _make_bar(symbol, date(2023, 8, 24), "10.00"),
        _make_bar(symbol, date(2023, 8, 25), "10.00"),
        _make_bar(symbol, date(2023, 8, 28), "10.00"),
    ]
    strategy = ScriptedStrategy(
        {
            date(2023, 8, 23): [
                OrderIntent(
                    symbol=symbol,
                    side=Side.BUY,
                    signal_date=date(2023, 8, 23),
                    quantity=2000,
                    allow_shrink_to_cash=False,
                    reason="手算对账买入 2000 股",
                )
            ],
            date(2023, 8, 24): [
                OrderIntent(
                    symbol=symbol,
                    side=Side.SELL,
                    signal_date=date(2023, 8, 24),
                    quantity=1000,
                    reason="旧税率卖出 1000 股",
                )
            ],
            date(2023, 8, 25): [
                OrderIntent(
                    symbol=symbol,
                    side=Side.SELL,
                    signal_date=date(2023, 8, 25),
                    quantity=1000,
                    reason="新税率卖出 1000 股",
                )
            ],
        }
    )

    cfg = BacktestConfig(
        symbol=symbol,
        start_date=date(2023, 8, 23),
        end_date=date(2023, 8, 28),
        initial_cash=Decimal("30000.00"),
        slippage_ticks=0,
        commission_rate=Decimal("0.0003"),
        min_commission=Decimal("5.00"),
    )

    res = DailyLedgerEngine().run(config=cfg, strategy=strategy, bars=bars, security_info=sec)

    assert len(res.trades) == 3
    assert len(res.rejections) == 0

    # 第 1 笔：2023-08-24 买入 2,000 股 @ 10.00，佣金 6.00 + 过户费 0.20 = 6.20，现金 9,993.80
    t1 = res.trades[0]
    assert t1.trade_date == date(2023, 8, 24)
    assert t1.side == Side.BUY
    assert t1.quantity == 2000
    assert t1.commission == Decimal("6.00")
    assert t1.transfer_fee == Decimal("0.20")
    assert t1.stamp_tax == Decimal("0.00")
    assert t1.total_fee == Decimal("6.20")
    assert t1.cash_after == Decimal("9993.80")
    assert t1.position_after == 2000

    # 第 2 笔：2023-08-25 卖出 1,000 股 @ 10.00，最低佣金 5.00 + 过户费 0.10 + 印花税 10.00 = 15.10，现金 19,978.70
    t2 = res.trades[1]
    assert t2.trade_date == date(2023, 8, 25)
    assert t2.side == Side.SELL
    assert t2.quantity == 1000
    assert t2.commission == Decimal("5.00")
    assert t2.transfer_fee == Decimal("0.10")
    assert t2.stamp_tax == Decimal("10.00")
    assert t2.total_fee == Decimal("15.10")
    assert t2.cash_after == Decimal("19978.70")
    assert t2.position_after == 1000

    # 第 3 笔：2023-08-28 卖出 1,000 股 @ 10.00，最低佣金 5.00 + 过户费 0.10 + 印花税 5.00 = 10.10，现金 29,968.60
    t3 = res.trades[2]
    assert t3.trade_date == date(2023, 8, 28)
    assert t3.side == Side.SELL
    assert t3.quantity == 1000
    assert t3.commission == Decimal("5.00")
    assert t3.transfer_fee == Decimal("0.10")
    assert t3.stamp_tax == Decimal("5.00")
    assert t3.total_fee == Decimal("10.10")
    assert t3.cash_after == Decimal("29968.60")
    assert t3.position_after == 0

    assert res.final_shares == 0
    assert res.final_cash == Decimal("29968.60")
    assert res.final_equity == Decimal("29968.60")


def test_transfer_fee_2022_04_29_switch_and_min_commission() -> None:
    """核对 2015-08-01~2022-04-28 沪深双向 0.002%、2022-04-29 起 0.001% 过户费、最低 5 元佣金及更早历史拦截。"""
    amt = Decimal("10000.00")

    for side in (Side.BUY, Side.SELL):
        sh_before = calculate_fees(amt, side, date(2022, 4, 28), "SH")
        sh_after = calculate_fees(amt, side, date(2022, 4, 29), "SH")
        sz_before = calculate_fees(amt, side, date(2022, 4, 28), "SZ")
        sz_after = calculate_fees(amt, side, date(2022, 4, 29), "SZ")
        sz_floor = calculate_fees(amt, side, date(2015, 8, 1), "SZ")

        assert sh_before.commission == Decimal("5.00")
        assert sh_before.transfer_fee == Decimal("0.20")  # 0.002%
        assert sh_after.transfer_fee == Decimal("0.10")  # 0.001%
        assert sz_before.transfer_fee == Decimal("0.20")  # 2022-04-28 深市双向 0.002% = 0.20 元
        assert sz_after.transfer_fee == Decimal("0.10")  # 2022-04-29 深市双向 0.001% = 0.10 元
        assert sz_floor.transfer_fee == Decimal("0.20")  # 2015-08-01 生效边界

    # 早于 2015-08-01 的未核实历史费率区间必须明确报出覆盖边界
    with pytest.raises(UnsupportedScopeError) as exc_fee:
        calculate_fees(amt, Side.BUY, date(2015, 7, 31), "SZ", symbol="000651.SZ")
    assert "2015-07-31" in str(exc_fee.value)
    assert "2015-08-01" in str(exc_fee.value)

    # 引擎层运行 2015-08-01 之前的交易日也必须明确拦截
    sec_sz = SecurityInfo(
        symbol="000651.SZ",
        name="格力电器",
        exchange="SZ",
        security_type="STOCK",
        board="MAINBOARD",
        ipo_date=date(1996, 11, 18),
    )
    cfg_old = BacktestConfig(
        symbol="000651.SZ",
        start_date=date(2015, 7, 31),
        end_date=date(2015, 7, 31),
    )
    with pytest.raises(UnsupportedScopeError) as exc_eng:
        DailyLedgerEngine().run(
            cfg_old,
            ScriptedStrategy({}),
            [_make_bar("000651.SZ", date(2015, 7, 31), "10.00")],
            security_info=sec_sz,
        )
    assert "000651.SZ" in str(exc_eng.value) and "2015-07-31" in str(exc_eng.value)
