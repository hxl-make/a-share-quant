"""存储事务、离线快照复跑一致性、腾讯备用源解析、策略扩展性与离线 HTML 报告测试。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from aquant.config import DataIntegrityError
from aquant.data.store import DataStore
from aquant.data.tencent_src import EndpointForbiddenError, fetch_raw_bars_from_tencent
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
from aquant.report.html import export_csvs, generate_html_report
from aquant.strategies.base import Strategy
from aquant.strategies.ma_cross import MaCrossStrategy


def _sample_bars(symbol: str = "600000.SH") -> list[DailyBar]:
    # 26 个交易日构造一次先跌后涨的均线金叉
    closes = [
        "7.00", "6.98", "6.95", "6.90", "6.88", "6.85", "6.82", "6.80", "6.78", "6.75",
        "6.72", "6.70", "6.68", "6.66", "6.64", "6.62", "6.60", "6.58", "6.57", "6.56",
        "6.60", "6.68", "6.78", "6.88", "6.96", "7.05",
    ]
    bars: list[DailyBar] = []
    from datetime import timedelta

    cur = date(2024, 1, 2)
    prev = Decimal("7.00")
    for c_str in closes:
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        c = Decimal(c_str)
        bars.append(
            DailyBar(
                symbol=symbol,
                trade_date=cur,
                open=c,
                high=c + Decimal("0.05"),
                low=c - Decimal("0.05"),
                close=c,
                preclose=prev,
                volume=10_000_000,
                amount=c * Decimal(10_000_000),
            )
        )
        prev = c
        cur += timedelta(days=1)
    return bars


def test_duckdb_snapshot_offline_replay_determinism_and_rollback(tmp_path: Path) -> None:
    """验证 DuckDB 原子写入、只读加载离线复跑完全一致、以及坏数据不破坏已有快照。"""
    db_path = tmp_path / "test_aquant.duckdb"
    store = DataStore(db_path)
    bars = _sample_bars()
    sec = SecurityInfo(
        symbol="600000.SH",
        name="浦发银行",
        exchange="SH",
        security_type="STOCK",
        board="MAINBOARD",
        ipo_date=date(1999, 11, 10),
    )

    meta = store.write_snapshot(
        symbol="600000.SH",
        start_date=bars[0].trade_date,
        end_date=bars[-1].trade_date,
        bars=bars,
        trading_calendar=[b.trade_date for b in bars],
        corp_actions=[],
        security_info=sec,
        primary_source="baostock",
    )

    # 坏数据批次（重复日期）必须抛错且不影响已有快照
    with pytest.raises(DataIntegrityError):
        store.write_snapshot(
            symbol="600000.SH",
            start_date=bars[0].trade_date,
            end_date=bars[-1].trade_date,
            bars=[bars[0], bars[0]],
            trading_calendar=[bars[0].trade_date],
            corp_actions=[],
            security_info=sec,
            primary_source="baostock",
        )

    # 连续两次只读加载同一冻结快照并重跑回测，结果逐项相同
    b1 = store.load_snapshot(meta.snapshot_id)
    b2 = store.load_snapshot(meta.snapshot_id)
    cfg = BacktestConfig(
        symbol="600000.SH",
        start_date=bars[0].trade_date,
        end_date=bars[-1].trade_date,
        initial_cash=Decimal("100000.00"),
        snapshot_id=meta.snapshot_id,
        data_source=meta.primary_source,
        data_updated_at=meta.created_at,
        data_cutoff_date=meta.cutoff_date,
    )
    res1 = DailyLedgerEngine().run(cfg, MaCrossStrategy(), b1.bars, b1.corp_actions, b1.security_info, b1.trading_calendar)
    res2 = DailyLedgerEngine().run(cfg, MaCrossStrategy(), b2.bars, b2.corp_actions, b2.security_info, b2.trading_calendar)

    assert res1.trades == res2.trades
    assert res1.daily_equity == res2.daily_equity
    assert res1.final_equity == res2.final_equity
    assert res1.metrics == res2.metrics


def test_offline_html_report_and_custom_strategy_plugin(tmp_path: Path) -> None:
    """验证替换自定义策略无需修改引擎，以及离线 HTML 零外链且完整披露来源与降级信息。"""

    class BuyHoldOnceStrategy(Strategy):
        name = "buy_hold_once"

        def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
            if len(view.dates) == 1 and not portfolio.has_position:
                return [OrderIntent(symbol=view.symbol, side=Side.BUY, signal_date=view.as_of, target_weight=Decimal("0.50"), reason="首日建仓")]
            return []

    bars = _sample_bars()
    sec = SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10))
    cfg = BacktestConfig(
        symbol="600000.SH",
        start_date=bars[0].trade_date,
        end_date=bars[-1].trade_date,
        initial_cash=Decimal("100000.00"),
        snapshot_id="snap_test_001",
        data_source="baostock",
        data_updated_at="2026-12-10T12:00:00Z",
        data_cutoff_date=bars[-1].trade_date,
        degraded_warnings=("测试降级提示信息",),
    )
    res = DailyLedgerEngine().run(cfg, BuyHoldOnceStrategy(), bars, security_info=sec)
    assert len(res.trades) == 1

    html_path = generate_html_report(res, tmp_path / "report.html", security_name="浦发银行")
    csvs = export_csvs(res, tmp_path, prefix="test")

    html = html_path.read_text(encoding="utf-8")
    assert "snap_test_001" in html
    assert "baostock" in html
    assert "测试降级提示信息" in html
    assert "无可用值" in html  # 未平仓，胜率显示无可用值
    assert "<svg" in html
    # 确认离线 HTML 无任何外部 CDN 脚本或样式引用
    assert "https://" not in html and "http://" not in html
    assert csvs["trades"].exists() and csvs["daily_equity"].exists() and csvs["rejections"].exists()


def test_tencent_fallback_unit_conversion_and_403_stop() -> None:
    """验证腾讯历史日线将手（×100）统一换算为股，以及 HTTP 403 立即停止请求。"""
    fake_payload = {
        "code": 0,
        "data": {
            "sh600000": {
                "day": [
                    ["2024-01-02", "6.62", "6.60", "6.66", "6.58", "220667.00"],
                    ["2024-01-03", "6.60", "6.64", "6.65", "6.59", "182037.00"],
                ]
            }
        },
    }
    mock_ok = MagicMock(status_code=200)
    mock_ok.json.return_value = fake_payload

    with patch("aquant.data.tencent_src.requests.get", return_value=mock_ok) as m_get:
        bars = fetch_raw_bars_from_tencent("600000.SH", date(2024, 1, 2), date(2024, 1, 3))
        assert len(bars) == 2
        assert bars[0].volume == 22_066_700
        assert bars[1].volume == 18_203_700
        assert bars[0].close == Decimal("6.60")
        assert m_get.call_count == 1

    mock_403 = MagicMock(status_code=403)
    with patch("aquant.data.tencent_src.requests.get", return_value=mock_403) as m_403:
        with pytest.raises(EndpointForbiddenError):
            fetch_raw_bars_from_tencent("600000.SH", date(2024, 1, 2), date(2024, 1, 3), max_retries=2)
        # 403 必须立即停用，绝不重试
        assert m_403.call_count == 1
