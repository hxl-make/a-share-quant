"""存储事务、离线快照复跑一致性、腾讯备用源解析、策略扩展性与离线 HTML 报告测试。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import MagicMock, patch

import duckdb
import pytest

from aquant.cli import main as cli_main
from aquant.config import DataIntegrityError
from aquant.data.baostock_src import BaoStockFetchResult, _query_corp_actions
from aquant.data.fetcher import fetch_and_freeze_snapshot, load_or_fetch_snapshot
from aquant.data.schema import SNAPSHOT_VERIFICATION_VERSION, init_schema
from aquant.data.store import DataStore, validate_snapshot_for_backtest
from aquant.data.tencent_src import EndpointForbiddenError, fetch_raw_bars_from_tencent
from aquant.engine.ledger import DailyLedgerEngine
from aquant.engine.rules import compute_price_limits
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


def test_price_only_degraded_snapshot_blocked_from_formal_backtest_and_demo(tmp_path: Path) -> None:
    """PR #3 [1] 回归：主源断开时仅含价量的腾讯降级快照禁止在 demo / backtest 出具正式盈亏。"""
    db_path = tmp_path / "degraded.duckdb"
    out_dir = tmp_path / "reports"
    store = DataStore(db_path)
    bars = _sample_bars("600000.SH")
    start_d, end_d = bars[0].trade_date, bars[-1].trade_date

    # 1) 模拟主源断开、通过 fetch 降级写入腾讯价量快照 -> 状态必为 DEGRADED 且缺少事件/状态/独立日历
    with (
        patch("aquant.data.fetcher.fetch_from_baostock", side_effect=RuntimeError("BaoStock offline")),
        patch("aquant.data.fetcher.fetch_raw_bars_from_tencent", return_value=tuple(bars)),
    ):
        degraded_bundle = fetch_and_freeze_snapshot(
            store, "600000.SH", start_d, end_d, allow_tencent_fallback=True
        )
    assert degraded_bundle.metadata.status == "DEGRADED"
    assert degraded_bundle.metadata.fallback_used is True
    assert degraded_bundle.metadata.has_corp_actions is False
    assert degraded_bundle.metadata.has_security_status is False
    assert degraded_bundle.metadata.has_independent_calendar is False

    # 2) 用 backtest（指定快照 ID 或离线或主源断开在线）均必须被拒绝且不产出正式报告
    rc_sid = cli_main(
        [
            "--db",
            str(db_path),
            "backtest",
            "--symbol",
            "600000.SH",
            "--start",
            start_d.isoformat(),
            "--end",
            end_d.isoformat(),
            "--snapshot-id",
            degraded_bundle.metadata.snapshot_id,
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc_sid == 1
    assert not list(out_dir.glob("*.html"))

    rc_off = cli_main(
        [
            "--db",
            str(db_path),
            "backtest",
            "--symbol",
            "600000.SH",
            "--start",
            start_d.isoformat(),
            "--end",
            end_d.isoformat(),
            "--offline",
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc_off == 1

    with (
        patch("aquant.data.fetcher.fetch_from_baostock", side_effect=RuntimeError("BaoStock offline")),
        patch("aquant.data.fetcher.fetch_raw_bars_from_tencent", return_value=tuple(bars)),
    ):
        rc_online = cli_main(
            [
                "--db",
                str(db_path),
                "backtest",
                "--symbol",
                "600000.SH",
                "--start",
                start_d.isoformat(),
                "--end",
                end_d.isoformat(),
                "--output-dir",
                str(out_dir),
            ]
        )
    assert rc_online == 1
    assert not list(out_dir.glob("*.html"))

    # 3) demo 共用入口同样拒绝 DEGRADED 价量快照
    rc_demo = cli_main(
        [
            "--db",
            str(db_path),
            "demo",
            "--snapshot-id",
            degraded_bundle.metadata.snapshot_id,
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc_demo == 1


def test_explicit_snapshot_id_validates_symbol_and_date_range(tmp_path: Path) -> None:
    """PR #3 [2] 回归：指定快照 ID 必须核对标的（同交易所不同股票亦拒绝）与请求起止日期覆盖。"""
    db_path = tmp_path / "mismatch.duckdb"
    out_dir = tmp_path / "reports"
    store = DataStore(db_path)
    bars = _sample_bars("600000.SH")
    sec = SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10))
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

    # 1) 同交易所不同股票（601318.SH 指定 600000.SH 的快照）-> 必须拒绝
    with pytest.raises(DataIntegrityError) as exc_sym:
        load_or_fetch_snapshot(
            store, "601318.SH", bars[0].trade_date, bars[-1].trade_date, snapshot_id=meta.snapshot_id
        )
    assert "600000.SH" in str(exc_sym.value) and "601318.SH" in str(exc_sym.value)

    rc_sym = cli_main(
        [
            "--db",
            str(db_path),
            "backtest",
            "--symbol",
            "601318.SH",
            "--start",
            bars[0].trade_date.isoformat(),
            "--end",
            bars[-1].trade_date.isoformat(),
            "--snapshot-id",
            meta.snapshot_id,
            "--output-dir",
            str(out_dir),
        ]
    )
    assert rc_sym == 1
    assert not list(out_dir.glob("*.html"))

    # 2) 扩大开始日期或扩大结束日期 -> 均必须拒绝
    earlier = bars[0].trade_date - timedelta(days=5)
    later = bars[-1].trade_date + timedelta(days=5)
    with pytest.raises(DataIntegrityError):
        load_or_fetch_snapshot(store, "600000.SH", earlier, bars[-1].trade_date, snapshot_id=meta.snapshot_id)
    with pytest.raises(DataIntegrityError):
        load_or_fetch_snapshot(store, "600000.SH", bars[0].trade_date, later, snapshot_id=meta.snapshot_id)

    # 3) 同一标的的严格子区间 -> 正常通过
    sub_bundle = load_or_fetch_snapshot(
        store, "600000.SH", bars[2].trade_date, bars[-3].trade_date, snapshot_id=meta.snapshot_id
    )
    assert sub_bundle.metadata.snapshot_id == meta.snapshot_id


def test_incomplete_trading_day_coverage_rejected_for_leading_middle_and_trailing_gaps(tmp_path: Path) -> None:
    """PR #3 [3] 回归：4 个已知开市日出现首、中、尾任意缺口均不得写成 VALID，也不得被引擎隐式补成停牌。"""
    store = DataStore(tmp_path / "gaps.duckdb")
    sec = SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10))
    d1, d2, d3, d4 = date(2024, 1, 2), date(2024, 1, 3), date(2024, 1, 4), date(2024, 1, 5)
    cal = [d1, d2, d3, d4]

    def mk(d: date, suspended: bool = False) -> DailyBar:
        return DailyBar(
            symbol="600000.SH",
            trade_date=d,
            open=Decimal("10.00"),
            high=Decimal("10.00"),
            low=Decimal("10.00"),
            close=Decimal("10.00"),
            preclose=Decimal("10.00"),
            volume=0 if suspended else 1_000_000,
            amount=Decimal("0") if suspended else Decimal("10000000.00"),
            is_suspended=suspended,
        )

    b1, b2, b3, b4 = mk(d1), mk(d2), mk(d3), mk(d4)
    engine = DailyLedgerEngine()
    cfg = BacktestConfig(symbol="600000.SH", start_date=d1, end_date=d4)

    # 首缺（缺 D1）、中缺（缺 D2）、尾缺（缺 D4）、中+尾缺（仅传 D1, D3）均必须报错
    gap_cases = [
        ([b2, b3, b4], "2024-01-02"),
        ([b1, b3, b4], "2024-01-03"),
        ([b1, b2, b3], "2024-01-05"),
        ([b1, b3], "2024-01-03"),
    ]
    for partial_bars, expected_missing in gap_cases:
        with pytest.raises(DataIntegrityError) as exc_store:
            store.write_snapshot(
                symbol="600000.SH",
                start_date=d1,
                end_date=d4,
                bars=partial_bars,
                trading_calendar=cal,
                corp_actions=[],
                security_info=sec,
                primary_source="baostock",
            )
        assert expected_missing in str(exc_store.value)

        with pytest.raises(DataIntegrityError) as exc_eng:
            engine.run(cfg, MaCrossStrategy(), partial_bars, security_info=sec, trading_calendar=cal)
        assert expected_missing in str(exc_eng.value)

    # 只有显式携带独立停牌证据（is_suspended=True）的完整 4 天才允许写入 VALID 并运行
    valid_meta = store.write_snapshot(
        symbol="600000.SH",
        start_date=d1,
        end_date=d4,
        bars=[b1, mk(d2, suspended=True), b3, b4],
        trading_calendar=cal,
        corp_actions=[],
        security_info=sec,
        primary_source="baostock",
    )
    assert valid_meta.status == "VALID"
    bundle = store.load_snapshot(valid_meta.snapshot_id)
    validate_snapshot_for_backtest(bundle, "600000.SH", d1, d4)
    res = engine.run(cfg, MaCrossStrategy(), bundle.bars, security_info=bundle.security_info, trading_calendar=bundle.trading_calendar)
    assert [e.trade_date for e in res.daily_equity] == cal
    assert res.daily_equity[1].is_suspended is True


class _FakeBSResult:
    """模拟 BaoStock ResultData（支持初始错误与迭代翻页中途报错）。"""

    def __init__(
        self,
        fields: list[str],
        rows: list[list[str]],
        error_code: str = "0",
        error_msg: str = "success",
        fail_after_rows: int | None = None,
        fail_code: str = "10002007",
        fail_msg: str = "pagination network error",
    ) -> None:
        self.fields = fields
        self._rows = rows
        self._idx = -1
        self.error_code = error_code
        self.error_msg = error_msg
        self._fail_after_rows = fail_after_rows
        self._fail_code = fail_code
        self._fail_msg = fail_msg

    def next(self) -> bool:
        next_idx = self._idx + 1
        if self._fail_after_rows is not None and next_idx >= self._fail_after_rows:
            self.error_code = self._fail_code
            self.error_msg = self._fail_msg
            return False
        if next_idx < len(self._rows):
            self._idx = next_idx
            return True
        return False

    def get_row_data(self) -> list[str]:
        return self._rows[self._idx]


def test_baostock_adjust_factor_failure_and_mid_iteration_error_not_swallowed() -> None:
    """PR #3 [7] & [8] 回归：除权因子查询失败/迭代中途失败必须抛错；缺失派息日/上市日保留 None 不回填除息日。"""
    div_fields = [
        "code",
        "dividRegistDate",
        "dividOperateDate",
        "dividPayDate",
        "dividStockMarketDate",
        "dividCashPsBeforeTax",
        "dividStocksPs",
        "dividReserveToStockPs",
    ]
    adj_fields = ["code", "dividOperateDate", "foreAdjustFactor", "backAdjustFactor", "adjustFactor"]

    # 1) 分红明细空 + query_adjust_factor 返回业务错误 -> 必须抛错（绝不当成无事件）
    with (
        patch("aquant.data.baostock_src.bs.query_dividend_data", return_value=_FakeBSResult(div_fields, [])),
        patch(
            "aquant.data.baostock_src.bs.query_adjust_factor",
            return_value=_FakeBSResult(adj_fields, [], error_code="-1", error_msg="service busy"),
        ),
    ):
        with pytest.raises(RuntimeError, match="query_adjust_factor"):
            _query_corp_actions("600000.SH", "sh.600000", date(2024, 1, 1), date(2024, 12, 31))

    # 2) query_adjust_factor 初始 error_code="0"，迭代 1 行后翻页失败 -> 必须抛错
    with (
        patch("aquant.data.baostock_src.bs.query_dividend_data", return_value=_FakeBSResult(div_fields, [])),
        patch(
            "aquant.data.baostock_src.bs.query_adjust_factor",
            return_value=_FakeBSResult(
                adj_fields,
                [["sh.600000", "1999-11-10", "0.07", "1.000000", "1.000000"]],
                fail_after_rows=1,
            ),
        ),
    ):
        with pytest.raises(RuntimeError, match="query_adjust_factor"):
            _query_corp_actions("600000.SH", "sh.600000", date(2024, 1, 1), date(2024, 12, 31))

    # 3) 查询成功且确实无事件 -> 返回空列表与空警告
    with (
        patch("aquant.data.baostock_src.bs.query_dividend_data", return_value=_FakeBSResult(div_fields, [])),
        patch("aquant.data.baostock_src.bs.query_adjust_factor", return_value=_FakeBSResult(adj_fields, [])),
    ):
        acts, warns = _query_corp_actions("600000.SH", "sh.600000", date(2024, 1, 1), date(2024, 3, 29))
        assert acts == [] and warns == []

    # 4) 上游缺失 dividPayDate 与 dividStockMarketDate -> 必须保留 None，不得回填为 dividOperateDate
    div_missing_dates = [
        ["sh.600000", "2024-07-17", "2024-07-18", "", "", "0.321", "0.10", "0"],
    ]
    adj_ok = [
        ["sh.600000", "2023-07-21", "0.89", "11.949786", "11.949786"],
        ["sh.600000", "2024-07-18", "0.92", "12.388310", "12.388310"],
    ]
    with (
        patch("aquant.data.baostock_src.bs.query_dividend_data", return_value=_FakeBSResult(div_fields, div_missing_dates)),
        patch("aquant.data.baostock_src.bs.query_adjust_factor", return_value=_FakeBSResult(adj_fields, adj_ok)),
    ):
        acts, warns = _query_corp_actions("600000.SH", "sh.600000", date(2024, 7, 1), date(2024, 7, 31))
        assert len(acts) == 1
        assert warns == []
        assert acts[0].record_date == date(2024, 7, 17)
        assert acts[0].ex_date == date(2024, 7, 18)
        assert acts[0].pay_date is None
        assert acts[0].share_listing_date is None
        assert acts[0].price_factor is not None


def test_cli_discovers_single_file_strategy_in_fresh_process(tmp_path: Path) -> None:
    """PR #3 [12] 回归：新进程 CLI 能自动发现仅新增 1 个策略文件的策略，以及 --strategy-file 单文件入口。"""
    db_path = tmp_path / "cli_strat.duckdb"
    out_dir = tmp_path / "reports"
    store = DataStore(db_path)
    bars = _sample_bars("600000.SH")
    sec = SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10))
    store.write_snapshot(
        symbol="600000.SH",
        start_date=bars[0].trade_date,
        end_date=bars[-1].trade_date,
        bars=bars,
        trading_calendar=[b.trade_date for b in bars],
        corp_actions=[],
        security_info=sec,
        primary_source="baostock",
    )

    strat_code = '''"""测试单文件自动发现策略。"""
from decimal import Decimal
from aquant.models import OrderIntent, PortfolioView, Side, StrategyMarketView
from aquant.strategies.base import Strategy, register_strategy

@register_strategy
class TempAutoDiscoverStrategy(Strategy):
    name = "temp_auto_discover"

    def on_close(self, view: StrategyMarketView, portfolio: PortfolioView) -> list[OrderIntent]:
        if len(view.dates) == 1 and not portfolio.has_position:
            return [OrderIntent(symbol=view.symbol, side=Side.BUY, signal_date=view.as_of, target_weight=Decimal("0.50"))]
        return []
'''

    # 方式 1：在 src/aquant/strategies/ 仅新增 1 个文件（不改 __init__.py），新进程调用 CLI --strategy temp_auto_discover
    import aquant.strategies as strat_pkg

    pkg_dir = Path(strat_pkg.__file__).parent
    drop_file = pkg_dir / "_tmp_drop_in_test_only.py"
    # 注意：非下划线开头才会被自动发现
    drop_file = pkg_dir / "tmp_drop_in_strategy_test.py"
    try:
        drop_file.write_text(strat_code, encoding="utf-8")
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "aquant",
                "--db",
                str(db_path),
                "backtest",
                "--symbol",
                "600000.SH",
                "--start",
                bars[0].trade_date.isoformat(),
                "--end",
                bars[-1].trade_date.isoformat(),
                "--strategy",
                "temp_auto_discover",
                "--offline",
                "--output-dir",
                str(out_dir),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
        assert "temp_auto_discover" in proc.stdout
        assert any(p.name.endswith(".html") and "temp_auto_discover" in p.name for p in out_dir.iterdir())
    finally:
        if drop_file.exists():
            drop_file.unlink()

    # 方式 2：仓库外独立单个策略文件，新进程调用 --strategy-file
    standalone_file = tmp_path / "my_standalone_strat.py"
    standalone_file.write_text(
        strat_code.replace("temp_auto_discover", "standalone_demo"),
        encoding="utf-8",
    )
    proc2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "aquant",
            "--db",
            str(db_path),
            "backtest",
            "--symbol",
            "600000.SH",
            "--start",
            bars[0].trade_date.isoformat(),
            "--end",
            bars[-1].trade_date.isoformat(),
            "--strategy-file",
            str(standalone_file),
            "--offline",
            "--output-dir",
            str(out_dir),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc2.returncode == 0, f"stdout={proc2.stdout}\nstderr={proc2.stderr}"
    assert "standalone_demo" in proc2.stdout


@pytest.mark.skipif(sys.platform != "win32", reason="Windows batch launcher test")
def test_run_demo_bat_detects_python_exe_without_py_launcher(tmp_path: Path) -> None:
    """PR #3 [11] 回归：PATH 中无 py.exe、仅有 64 位 python.exe 时，run_demo.bat 能正确检测并执行。"""
    repo_root = Path(__file__).resolve().parent.parent
    bat_src = repo_root / "run_demo.bat"
    assert bat_src.exists()

    # 在隔离临时目录布置 run_demo.bat + 已有 .venv（复用当前 64 位 Python 3.12）+ 离线快照
    sandbox = tmp_path / "bat_sandbox"
    sandbox.mkdir()
    shutil.copy2(bat_src, sandbox / "run_demo.bat")

    # 准备只含 python.exe 的目录，同时将 PATH 限定为该目录 + System32（排除 C:\Windows\py.exe）
    py_dir = Path(sys.executable).parent
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    restricted_path = f"{py_dir};{system32}"

    # 预置 .venv\Scripts\python.exe（使用轻量包装 bat/或指向当前 python 的 venv）避免联网安装耗时；
    # 先验证前半段：不依赖预置 .venv 也能走过无 py.exe 的 Python 检测逻辑
    env = os.environ.copy()
    env["PATH"] = restricted_path
    env["AQUANT_NO_PAUSE"] = "1"
    env["AQUANT_NO_OPEN"] = "1"

    # 先验证该受限 PATH 确实没有 py.exe 但有 python.exe
    chk_py = subprocess.run(["where", "py"], env=env, capture_output=True, text=True)
    chk_python = subprocess.run(["where", "python"], env=env, capture_output=True, text=True)
    assert chk_py.returncode != 0
    assert chk_python.returncode == 0

    # 在沙箱预置虚拟环境 python 并透传当前 venv 的 site-packages，确保 run_demo.bat 完整跑完检测并调用 aquant demo --offline
    import site

    venv_scripts = sandbox / ".venv" / "Scripts"
    venv_scripts.mkdir(parents=True)
    shutil.copy2(sys.executable, venv_scripts / "python.exe")
    src_venv_cfg = Path(sys.executable).parent.parent / "pyvenv.cfg"
    if src_venv_cfg.exists():
        shutil.copy2(src_venv_cfg, sandbox / ".venv" / "pyvenv.cfg")
    py_paths = [str(repo_root / "src")] + [p for p in site.getsitepackages() if Path(p).exists()]
    env["PYTHONPATH"] = os.pathsep.join(py_paths)

    # 为沙箱写入覆盖默认 demo 区间（2023-11-01..2024-03-29）的本地 VALID 快照
    demo_store = DataStore(sandbox / "data" / "aquant.duckdb")
    demo_bars: list[DailyBar] = []
    cur = date(2023, 11, 1)
    prev = Decimal("6.60")
    while cur <= date(2024, 3, 29):
        if cur.weekday() < 5:
            demo_bars.append(
                DailyBar(
                    symbol="600000.SH",
                    trade_date=cur,
                    open=prev,
                    high=prev,
                    low=prev,
                    close=prev,
                    preclose=prev,
                    volume=1_000_000,
                    amount=prev * Decimal(1_000_000),
                )
            )
        cur += timedelta(days=1)
    demo_store.write_snapshot(
        symbol="600000.SH",
        start_date=date(2023, 11, 1),
        end_date=date(2024, 3, 29),
        bars=demo_bars,
        trading_calendar=[b.trade_date for b in demo_bars],
        corp_actions=[],
        security_info=SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10)),
        primary_source="baostock",
    )

    proc = subprocess.run(
        ["cmd.exe", "/c", str(sandbox / "run_demo.bat"), "--offline"],
        cwd=str(sandbox),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert "[1/3] 检测到 Python 环境: python" in proc.stdout, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"


def _create_legacy_ce056ea_db(
    db_path: Path,
    snapshot_id: str,
    symbol: str,
    bars: list[DailyBar],
    sec: SecurityInfo,
    corp_actions: list[CorporateAction],
) -> None:
    """按旧提交 ce056ea 的 10 列 snapshots / 14 列 corp_actions 结构构造未迁移旧库。"""
    conn = duckdb.connect(str(db_path), read_only=False)
    try:
        conn.execute(
            """
            CREATE TABLE snapshots (
                snapshot_id VARCHAR PRIMARY KEY,
                symbol VARCHAR NOT NULL,
                start_date DATE NOT NULL,
                end_date DATE NOT NULL,
                cutoff_date DATE NOT NULL,
                primary_source VARCHAR NOT NULL,
                fallback_used BOOLEAN NOT NULL,
                degraded_notes VARCHAR NOT NULL,
                created_at VARCHAR NOT NULL,
                status VARCHAR NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE security_info (
                snapshot_id VARCHAR NOT NULL,
                symbol VARCHAR NOT NULL,
                name VARCHAR NOT NULL,
                exchange VARCHAR NOT NULL,
                security_type VARCHAR NOT NULL,
                board VARCHAR NOT NULL,
                ipo_date DATE,
                out_date DATE,
                PRIMARY KEY (snapshot_id, symbol)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE bars_raw (
                snapshot_id VARCHAR NOT NULL,
                symbol VARCHAR NOT NULL,
                trade_date DATE NOT NULL,
                open DECIMAL(18, 4) NOT NULL,
                high DECIMAL(18, 4) NOT NULL,
                low DECIMAL(18, 4) NOT NULL,
                close DECIMAL(18, 4) NOT NULL,
                preclose DECIMAL(18, 4),
                volume BIGINT NOT NULL,
                amount DECIMAL(20, 4) NOT NULL,
                is_suspended BOOLEAN NOT NULL,
                is_st BOOLEAN NOT NULL,
                source VARCHAR NOT NULL,
                PRIMARY KEY (snapshot_id, symbol, trade_date)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE trade_cal (
                snapshot_id VARCHAR NOT NULL,
                trade_date DATE NOT NULL,
                is_open BOOLEAN NOT NULL,
                PRIMARY KEY (snapshot_id, trade_date)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE corp_actions (
                snapshot_id VARCHAR NOT NULL,
                symbol VARCHAR NOT NULL,
                ex_date DATE NOT NULL,
                record_date DATE,
                pay_date DATE,
                share_listing_date DATE,
                cash_div_per_share DECIMAL(18, 6) NOT NULL,
                bonus_ratio DECIMAL(18, 6) NOT NULL,
                transfer_ratio DECIMAL(18, 6) NOT NULL,
                allotment_ratio DECIMAL(18, 6) NOT NULL,
                allotment_price DECIMAL(18, 6) NOT NULL,
                ex_ref_price DECIMAL(18, 4),
                action_type VARCHAR NOT NULL,
                source VARCHAR NOT NULL,
                PRIMARY KEY (snapshot_id, symbol, ex_date, action_type)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                snapshot_id,
                symbol,
                bars[0].trade_date,
                bars[-1].trade_date,
                bars[-1].trade_date,
                "baostock",
                False,
                "[]",
                "2026-12-10T10:00:00Z",
                "VALID",
            ],
        )
        conn.execute(
            "INSERT INTO security_info VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [snapshot_id, sec.symbol, sec.name, sec.exchange, sec.security_type, sec.board, sec.ipo_date, sec.out_date],
        )
        conn.executemany(
            "INSERT INTO bars_raw VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                [
                    snapshot_id,
                    b.symbol,
                    b.trade_date,
                    b.open,
                    b.high,
                    b.low,
                    b.close,
                    b.preclose,
                    b.volume,
                    b.amount,
                    b.is_suspended,
                    b.is_st,
                    b.source,
                ]
                for b in bars
            ],
        )
        conn.executemany(
            "INSERT INTO trade_cal VALUES (?, ?, ?)",
            [[snapshot_id, b.trade_date, True] for b in bars],
        )
        if corp_actions:
            conn.executemany(
                "INSERT INTO corp_actions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    [
                        snapshot_id,
                        a.symbol,
                        a.ex_date,
                        a.record_date,
                        a.pay_date,
                        a.share_listing_date,
                        a.cash_div_per_share,
                        a.bonus_ratio,
                        a.transfer_ratio,
                        a.allotment_ratio,
                        a.allotment_price,
                        a.ex_ref_price,
                        a.action_type,
                        a.source,
                    ]
                    for a in corp_actions
                ],
            )
    finally:
        conn.close()


def _gree_2024_08_sample() -> tuple[SecurityInfo, list[DailyBar], CorporateAction, CorporateAction]:
    """构造格力电器 000651.SZ 2024-08-26~2024-09-02 旧库未核验事件与新版已核验事件对照数据。"""
    sec = SecurityInfo("000651.SZ", "格力电器", "SZ", "STOCK", "MAINBOARD", date(1996, 11, 18))
    bars = [
        DailyBar("000651.SZ", date(2024, 8, 26), Decimal("40.90"), Decimal("41.40"), Decimal("40.80"), Decimal("41.30"), Decimal("40.85"), 25_000_000, Decimal("1030000000")),
        DailyBar("000651.SZ", date(2024, 8, 27), Decimal("41.30"), Decimal("41.95"), Decimal("41.20"), Decimal("41.77"), Decimal("41.30"), 30_000_000, Decimal("1248000000")),
        # 2024-08-28 除息日：交易所官方除权参考价 39.44（涨停 43.38），而旧算法 41.77 - 2.38 = 39.39 会算出错误涨停 43.33
        DailyBar("000651.SZ", date(2024, 8, 28), Decimal("39.50"), Decimal("40.10"), Decimal("39.30"), Decimal("39.90"), Decimal("39.44"), 28_000_000, Decimal("1115000000")),
        DailyBar("000651.SZ", date(2024, 8, 29), Decimal("39.95"), Decimal("40.50"), Decimal("39.80"), Decimal("40.30"), Decimal("39.90"), 22_000_000, Decimal("884000000")),
        DailyBar("000651.SZ", date(2024, 8, 30), Decimal("40.35"), Decimal("41.00"), Decimal("40.20"), Decimal("40.80"), Decimal("40.30"), 24_000_000, Decimal("976000000")),
        DailyBar("000651.SZ", date(2024, 9, 2), Decimal("40.80"), Decimal("41.20"), Decimal("40.50"), Decimal("40.95"), Decimal("40.80"), 21_000_000, Decimal("858000000")),
    ]
    # 旧版 ce056ea 保存的未核验事件：无 ex_ref_price / 无 price_factor，甚至可能用除息日代填到账日
    legacy_act = CorporateAction(
        symbol="000651.SZ",
        ex_date=date(2024, 8, 28),
        record_date=date(2024, 8, 27),
        pay_date=date(2024, 8, 28),
        share_listing_date=date(2024, 8, 28),
        cash_div_per_share=Decimal("2.38"),
        ex_ref_price=None,
        price_factor=None,
    )
    # 新版采集的已核验事件：明确保存交易所除息参考价 39.44 与步进复权因子 1.05907687
    verified_act = CorporateAction(
        symbol="000651.SZ",
        ex_date=date(2024, 8, 28),
        record_date=date(2024, 8, 27),
        pay_date=date(2024, 8, 28),
        share_listing_date=None,
        cash_div_per_share=Decimal("2.38"),
        ex_ref_price=Decimal("39.44"),
        price_factor=Decimal("1.05907687"),
    )
    return sec, bars, legacy_act, verified_act


def test_legacy_unverified_snapshot_blocked_readonly_and_migrated_then_rebuilt_online(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """PR #3 复审阻塞回归：旧库只读与 schema 迁移后两条路径均禁止旧快照出正式报告，在线可重建且新快照可离线复现。"""
    sec, bars, legacy_act, verified_act = _gree_2024_08_sample()
    start_s, end_s = bars[0].trade_date.isoformat(), bars[-1].trade_date.isoformat()
    legacy_id = "snap_000651_SZ_legacy_ce056ea"

    # 1) 路径一：旧库只读（未执行 schema 迁移）
    db_ro = tmp_path / "legacy_readonly.duckdb"
    out_ro = tmp_path / "reports_ro"
    _create_legacy_ce056ea_db(db_ro, legacy_id, "000651.SZ", bars, sec, [legacy_act])
    store_ro = DataStore(db_ro)

    # 旧快照仍保留供只读查看，但其核验状态必须为未知（None），绝不能推定为 True
    viewed_ro = store_ro.load_snapshot(legacy_id)
    assert viewed_ro.metadata.snapshot_id == legacy_id
    assert viewed_ro.metadata.has_independent_calendar is None
    assert viewed_ro.metadata.has_corp_actions is None
    assert viewed_ro.metadata.has_security_status is None
    assert viewed_ro.metadata.verification_version is None
    assert store_ro.find_latest_snapshot("000651.SZ", bars[0].trade_date, bars[-1].trade_date, require_valid=True) is None

    # 离线与显式指定旧 ID 均阻断正式报告，并给出清晰原因和刷新提示
    rc_off_ro = cli_main(
        ["--db", str(db_ro), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--offline", "--output-dir", str(out_ro)]
    )
    err_off_ro = capsys.readouterr().err
    assert rc_off_ro == 1
    assert legacy_id in err_off_ro and ("刷新" in err_off_ro or "--refresh" in err_off_ro)
    assert not out_ro.exists() or not list(out_ro.glob("*.html"))

    rc_id_ro = cli_main(
        ["--db", str(db_ro), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--snapshot-id", legacy_id, "--output-dir", str(out_ro)]
    )
    err_id_ro = capsys.readouterr().err
    assert rc_id_ro == 1
    assert legacy_id in err_id_ro and ("刷新" in err_id_ro or "--refresh" in err_id_ro)
    assert not out_ro.exists() or not list(out_ro.glob("*.html"))

    # 2) 路径二：执行 schema 迁移后（无 DEFAULT TRUE 回填，旧行新列保持 NULL）
    db_mig = tmp_path / "legacy_migrated.duckdb"
    out_mig = tmp_path / "reports_mig"
    _create_legacy_ce056ea_db(db_mig, legacy_id, "000651.SZ", bars, sec, [legacy_act])

    conn = duckdb.connect(str(db_mig), read_only=False)
    try:
        init_schema(conn)
        migrated_flags = conn.execute(
            """
            SELECT has_independent_calendar, has_corp_actions, has_security_status, verification_version
            FROM snapshots WHERE snapshot_id = ?
            """,
            [legacy_id],
        ).fetchone()
    finally:
        conn.close()
    assert migrated_flags == (None, None, None, None)

    store_mig = DataStore(db_mig)
    viewed_mig = store_mig.load_snapshot(legacy_id)
    assert viewed_mig.metadata.has_independent_calendar is None
    assert viewed_mig.metadata.has_corp_actions is None
    assert viewed_mig.metadata.has_security_status is None
    assert viewed_mig.metadata.verification_version is None
    assert store_mig.find_latest_snapshot("000651.SZ", bars[0].trade_date, bars[-1].trade_date, require_valid=True) is None

    rc_off_mig = cli_main(
        ["--db", str(db_mig), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--offline", "--output-dir", str(out_mig)]
    )
    err_off_mig = capsys.readouterr().err
    assert rc_off_mig == 1
    assert legacy_id in err_off_mig and ("刷新" in err_off_mig or "--refresh" in err_off_mig)
    assert not out_mig.exists() or not list(out_mig.glob("*.html"))

    rc_id_mig = cli_main(
        ["--db", str(db_mig), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--snapshot-id", legacy_id, "--output-dir", str(out_mig)]
    )
    err_id_mig = capsys.readouterr().err
    assert rc_id_mig == 1
    assert legacy_id in err_id_mig
    assert not out_mig.exists() or not list(out_mig.glob("*.html"))

    # 主源失败时联网运行也不得回退到旧未核验快照
    with patch("aquant.data.fetcher.fetch_from_baostock", side_effect=RuntimeError("BaoStock down")):
        rc_fail = cli_main(
            ["--db", str(db_mig), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--output-dir", str(out_mig)]
        )
    assert rc_fail == 1
    assert not out_mig.exists() or not list(out_mig.glob("*.html"))

    # 3) 在线重建：缺少新版核验依据时允许联网重拉，生成新版快照且保留旧快照供查看
    fresh_bs = BaoStockFetchResult(
        security_info=sec,
        bars=tuple(bars),
        trading_calendar=tuple(b.trade_date for b in bars),
        corp_actions=(verified_act,),
        warnings=(),
    )
    out_online = tmp_path / "reports_online"
    with patch("aquant.data.fetcher.fetch_from_baostock", return_value=fresh_bs) as mock_fetch:
        rc_online = cli_main(
            ["--db", str(db_mig), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--output-dir", str(out_online)]
        )
    assert rc_online == 0
    assert mock_fetch.call_count == 1

    new_meta = store_mig.find_latest_snapshot("000651.SZ", bars[0].trade_date, bars[-1].trade_date, require_valid=True)
    assert new_meta is not None
    assert new_meta.snapshot_id != legacy_id
    assert new_meta.verification_version == SNAPSHOT_VERIFICATION_VERSION
    assert new_meta.has_independent_calendar is True
    assert new_meta.has_corp_actions is True
    assert new_meta.has_security_status is True

    # 验证新快照 2024-08-28 的涨停价为 43.38（而非旧库算出的 43.33）
    new_bundle = store_mig.load_snapshot(new_meta.snapshot_id)
    assert len(new_bundle.corp_actions) == 1
    assert new_bundle.corp_actions[0].ex_ref_price == Decimal("39.44")
    assert new_bundle.corp_actions[0].price_factor == Decimal("1.05907687")
    lim_down, lim_up = compute_price_limits(
        "000651.SZ", date(2024, 8, 28), Decimal("41.77"), ex_action=new_bundle.corp_actions[0]
    )
    assert (lim_down, lim_up) == (Decimal("35.50"), Decimal("43.38"))

    # 旧快照仍保留在库中供查看，但显式指定旧 ID 依然禁止正式报告
    assert store_mig.load_snapshot(legacy_id).metadata.snapshot_id == legacy_id
    rc_old_after = cli_main(
        ["--db", str(db_mig), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--snapshot-id", legacy_id, "--output-dir", str(tmp_path / "reports_old_after")]
    )
    assert rc_old_after == 1

    # 4) 新快照离线复跑：与在线输出逐字节一致
    out_offline = tmp_path / "reports_offline"
    with patch("aquant.data.fetcher.fetch_from_baostock", side_effect=AssertionError("offline must not fetch")):
        rc_replay = cli_main(
            ["--db", str(db_mig), "backtest", "--symbol", "000651.SZ", "--start", start_s, "--end", end_s, "--offline", "--output-dir", str(out_offline)]
        )
    assert rc_replay == 0
    online_files = {p.name: p.read_bytes() for p in out_online.iterdir()}
    offline_files = {p.name: p.read_bytes() for p in out_offline.iterdir()}
    assert online_files == offline_files and len(online_files) == 4


def test_legacy_adjust_factor_error_snapshot_and_a29685f_default_true_migrated_db_blocked(
    tmp_path: Path,
) -> None:
    """回归：旧版因子查询出错后保存的无事件 VALID 快照，及曾被旧迁移 DEFAULT TRUE 污染的库，均不得通过正式校验。"""
    sec, bars, _, verified_act = _gree_2024_08_sample()
    start_d, end_d = bars[0].trade_date, bars[-1].trade_date

    # 1) 旧版因子接口报错吞错后写入的无事件 VALID 快照（ce056ea 结构）
    db_err = tmp_path / "legacy_factor_err.duckdb"
    err_sid = "snap_legacy_factor_err"
    _create_legacy_ce056ea_db(db_err, err_sid, "000651.SZ", bars, sec, corp_actions=[])
    store_err = DataStore(db_err)
    with pytest.raises(DataIntegrityError, match="旧版|核验"):
        load_or_fetch_snapshot(store_err, "000651.SZ", start_d, end_d, offline=True, require_valid=True)
    with pytest.raises(DataIntegrityError, match="旧版|核验"):
        load_or_fetch_snapshot(store_err, "000651.SZ", start_d, end_d, snapshot_id=err_sid, require_valid=True)

    # 2) 模拟已被上一版 a29685f 的 DEFAULT TRUE 迁移污染（有 3 个 has_*=TRUE 列，但无 verification_version 列）
    conn = duckdb.connect(str(db_err), read_only=False)
    try:
        conn.execute("ALTER TABLE snapshots ADD COLUMN has_independent_calendar BOOLEAN DEFAULT TRUE")
        conn.execute("ALTER TABLE snapshots ADD COLUMN has_corp_actions BOOLEAN DEFAULT TRUE")
        conn.execute("ALTER TABLE snapshots ADD COLUMN has_security_status BOOLEAN DEFAULT TRUE")
        conn.execute("ALTER TABLE corp_actions ADD COLUMN price_factor DECIMAL(18, 8)")
    finally:
        conn.close()

    # 只读状态：缺少 verification_version，仍必须阻断
    assert store_err.find_latest_snapshot("000651.SZ", start_d, end_d, require_valid=True) is None
    with pytest.raises(DataIntegrityError, match="核验版本"):
        load_or_fetch_snapshot(store_err, "000651.SZ", start_d, end_d, offline=True, require_valid=True)

    # 执行新版 init_schema 迁移后：verification_version 为 NULL，依然阻断
    conn2 = duckdb.connect(str(db_err), read_only=False)
    try:
        init_schema(conn2)
        ver_val = conn2.execute(
            "SELECT verification_version FROM snapshots WHERE snapshot_id = ?", [err_sid]
        ).fetchone()
    finally:
        conn2.close()
    assert ver_val == (None,)
    assert store_err.find_latest_snapshot("000651.SZ", start_d, end_d, require_valid=True) is None
    with pytest.raises(DataIntegrityError, match="核验版本"):
        load_or_fetch_snapshot(store_err, "000651.SZ", start_d, end_d, offline=True, require_valid=True)

    # 联网重建后可恢复正式回测与离线复现
    fresh_bs = BaoStockFetchResult(
        security_info=sec,
        bars=tuple(bars),
        trading_calendar=tuple(b.trade_date for b in bars),
        corp_actions=(verified_act,),
        warnings=(),
    )
    with patch("aquant.data.fetcher.fetch_from_baostock", return_value=fresh_bs):
        rebuilt = load_or_fetch_snapshot(store_err, "000651.SZ", start_d, end_d, offline=False, require_valid=True)
    assert rebuilt.metadata.snapshot_id != err_sid
    assert rebuilt.metadata.verification_version == SNAPSHOT_VERIFICATION_VERSION
    replayed = load_or_fetch_snapshot(store_err, "000651.SZ", start_d, end_d, offline=True, require_valid=True)
    assert replayed.metadata.snapshot_id == rebuilt.metadata.snapshot_id
