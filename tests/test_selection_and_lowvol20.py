"""annual_lowvol20_ma_cross_v1 选股、HS300 成分池、策略一致性和离线复现测试。"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path

import pytest

from aquant.batch import replay_batch, run_batch
from aquant.data.baostock_src import BaoStockFetchResult
from aquant.data.store import DataStore
from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import BacktestConfig, DailyBar, SecurityInfo
from aquant.pools import PoolFetchError, PoolItem, build_frozen_pool_from_items, fetch_and_freeze_pool
from aquant.selection import (
    SelectionError,
    compare_lowvol20_runs,
    compute_selected_codes_sha256,
    evaluate_symbol_lowvol20,
    generate_issue9_deliverables,
    load_and_verify_selection,
    run_annual_lowvol20_selection,
)
from aquant.strategies import discover_strategies, get_strategy
from aquant.strategies.annual_lowvol20_ma_cross import AnnualLowVol20MaCrossStrategy
from aquant.strategies.ma_cross import MaCrossStrategy


def _weekdays(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _make_bars_from_returns(
    symbol: str,
    dates: list[date],
    returns: list[float],
    *,
    start_price: float = 10.0,
    suspended_idx: set[int] | None = None,
    st_idx: set[int] | None = None,
    bad_preclose_idx: set[int] | None = None,
) -> list[DailyBar]:
    bars: list[DailyBar] = []
    prev_close = Decimal(f"{start_price:.2f}")
    suspended_idx = suspended_idx or set()
    st_idx = st_idx or set()
    bad_preclose_idx = bad_preclose_idx or set()
    for i, (d, ret) in enumerate(zip(dates, returns)):
        cl_val = float(prev_close) * (1.0 + ret)
        cl = Decimal(f"{cl_val:.4f}")
        pre: Decimal | None = Decimal("0") if i in bad_preclose_idx else prev_close
        bars.append(
            DailyBar(
                symbol=symbol,
                trade_date=d,
                open=cl,
                high=cl,
                low=cl,
                close=cl,
                preclose=pre,
                volume=0 if i in suspended_idx else 1_000_000,
                amount=Decimal("0") if i in suspended_idx else cl * Decimal(1_000_000),
                is_suspended=(i in suspended_idx),
                is_st=(i in st_idx),
            )
        )
        prev_close = cl
    return bars


def test_hs300_pool_fetch_validation(tmp_path: Path) -> None:
    """hs300 池支持 --as-of 校验、重复代码拦截与 source_asof 记录。"""
    with pytest.raises(PoolFetchError, match="as-of"):
        fetch_and_freeze_pool("hs300", 300, tmp_path / "missing_asof.json")

    dup_rows = [
        {"updateDate": "2025-12-29", "code": "sh.600000", "code_name": "浦发银行"},
        {"updateDate": "2025-12-29", "code": "sh.600000", "code_name": "浦发银行"},
    ]
    with pytest.raises(PoolFetchError, match="重复代码"):
        fetch_and_freeze_pool(
            "hs300",
            2,
            tmp_path / "dup.json",
            as_of="2025-12-31",
            hs300_fetcher=lambda _: dup_rows,
        )

    ok_rows = [
        {"updateDate": "2025-12-29", "code": "sh.600000", "code_name": "浦发银行"},
        {"updateDate": "2025-12-29", "code": "sz.000001", "code_name": "平安银行"},
        {"updateDate": "2025-12-29", "code": "sz.300750", "code_name": "宁德时代"},
    ]
    pool = fetch_and_freeze_pool(
        "hs300",
        3,
        tmp_path / "hs300.json",
        as_of="2025-12-31",
        hs300_fetcher=lambda d: ok_rows,
    )
    assert pool.actual_count == 3
    assert pool.source == "hs300"
    assert pool.source_asof == "2025-12-29"
    assert [it.code for it in pool.items] == ["600000.SH", "000001.SZ", "300750.SZ"]
    assert pool.items[2].board_prefix == "CHINEXT"


def test_evaluate_symbol_lowvol20_reasons_and_formula() -> None:
    """精确检验 vol20 样本标准差（分母19）与各类剔除原因码独立计数。"""
    win = _weekdays(date(2024, 12, 4), 20)
    sec_ok = lambda sym: SecurityInfo(
        symbol=sym, name=sym, exchange=sym.split(".")[1], security_type="STOCK", board="MAINBOARD", ipo_date=date(2015, 1, 1)
    )

    # 1) 非主板
    ev_non_mb = evaluate_symbol_lowvol20(
        symbol="300750.SZ", name="宁德时代", pool_rank=1, segment="hs300",
        window_dates=win, security_info=None, bars=(),
    )
    assert ev_non_mb.status == "excluded" and ev_non_mb.reason_code == "excluded_non_mainboard"

    # 2) 缺历史（上市晚于窗口首日 / 缺日线）
    ev_ipo = evaluate_symbol_lowvol20(
        symbol="600000.SH", name="浦发银行", pool_rank=2, segment="hs300",
        window_dates=win,
        security_info=SecurityInfo(
            symbol="600000.SH", name="浦发银行", exchange="SH", security_type="STOCK", board="MAINBOARD", ipo_date=win[1]
        ),
        bars=(),
    )
    assert ev_ipo.reason_code == "excluded_missing_history"

    low_rets = [0.01 if i % 2 == 0 else -0.01 for i in range(20)]  # std ~ 0.010259 <= 0.03
    bars_ok = _make_bars_from_returns("600000.SH", win, low_rets)
    ev_miss_bar = evaluate_symbol_lowvol20(
        symbol="600000.SH", name="浦发银行", pool_rank=2, segment="hs300",
        window_dates=win, security_info=sec_ok("600000.SH"), bars=bars_ok[:-1],
    )
    assert ev_miss_bar.reason_code == "excluded_missing_history"

    # 3) 停牌
    bars_susp = _make_bars_from_returns("600001.SH", win, low_rets, suspended_idx={5})
    ev_susp = evaluate_symbol_lowvol20(
        symbol="600001.SH", name="A", pool_rank=3, segment="hs300",
        window_dates=win, security_info=sec_ok("600001.SH"), bars=bars_susp,
    )
    assert ev_susp.reason_code == "excluded_suspended"

    # 4) ST
    bars_st = _make_bars_from_returns("600002.SH", win, low_rets, st_idx={10})
    ev_st = evaluate_symbol_lowvol20(
        symbol="600002.SH", name="B", pool_rank=4, segment="hs300",
        window_dates=win, security_info=sec_ok("600002.SH"), bars=bars_st,
    )
    assert ev_st.reason_code == "excluded_st"

    # 5) 无效参考前收
    bars_bad = _make_bars_from_returns("600003.SH", win, low_rets, bad_preclose_idx={3})
    ev_bad = evaluate_symbol_lowvol20(
        symbol="600003.SH", name="C", pool_rank=5, segment="hs300",
        window_dates=win, security_info=sec_ok("600003.SH"), bars=bars_bad,
    )
    assert ev_bad.reason_code == "excluded_invalid_price"

    # 6) 高波动 vs 入选（核对样本标准差分母 19）
    high_rets = [0.04 if i % 2 == 0 else -0.04 for i in range(20)]  # std ~ 0.041039 > 0.03
    bars_hv = _make_bars_from_returns("600004.SH", win, high_rets)
    ev_hv = evaluate_symbol_lowvol20(
        symbol="600004.SH", name="D", pool_rank=6, segment="hs300",
        window_dates=win, security_info=sec_ok("600004.SH"), bars=bars_hv,
    )
    assert ev_hv.reason_code == "excluded_high_vol"
    assert ev_hv.vol20 is not None and ev_hv.vol20 > 0.0300
    assert "超阈值排除" in ev_hv.reason_detail and "3.00%" in ev_hv.reason_detail

    ev_sel = evaluate_symbol_lowvol20(
        symbol="600000.SH", name="浦发银行", pool_rank=7, segment="hs300",
        window_dates=win, security_info=sec_ok("600000.SH"), bars=bars_ok,
    )
    assert ev_sel.status == "selected" and ev_sel.reason_code == "selected"
    assert "入选" in ev_sel.reason_detail and "非ST" in ev_sel.reason_detail and "整窗可交易" in ev_sel.reason_detail
    # 手算验证样本标准差（分母 19）
    actual_rets = [float(b.close) / float(b.preclose) - 1.0 for b in bars_ok if b.preclose]
    mean_r = sum(actual_rets) / 20.0
    expected_vol = math.sqrt(sum((r - mean_r) ** 2 for r in actual_rets) / 19.0)
    assert ev_sel.vol20 == pytest.approx(expected_vol, rel=1e-12)


def test_strategy_discovery_identity_and_batch_replay(tmp_path: Path) -> None:
    """验证单文件自动发现、选股名单防篡改、入选股与 ma_cross 逐笔一致及批量离线复现。"""
    assert "annual_lowvol20_ma_cross_v1" in discover_strategies()
    with pytest.raises(ValueError, match="selection-file"):
        get_strategy("annual_lowvol20_ma_cross_v1")

    # 构造 2024-12 20 个预热交易日 + 2025 年 30 个区间交易日
    all_days = _weekdays(date(2024, 12, 4), 55)
    pre_days = all_days[:20]
    bt_days = [d for d in all_days[20:] if d >= date(2025, 1, 1)][:30]
    assert len(pre_days) == 20 and len(bt_days) == 30

    # 构造 3 只股票：
    # 600000.SH: 低波动（入选）且在 2025 区间触发金叉成交
    # 600001.SH: 高波动（未入选）但在 2025 区间同样有走势
    # 300750.SZ: 非主板（skipped_scope）
    pre_low = [0.005 if i % 2 == 0 else -0.005 for i in range(20)]
    pre_high = [0.05 if i % 2 == 0 else -0.05 for i in range(20)]
    bt_rets = [-0.004] * 20 + [0.025] * 10  # 先缓跌 20 日再上扬 10 日 -> 触发 MA5/MA20 金叉

    db_path = tmp_path / "test.duckdb"
    store = DataStore(db_path)

    for sym, pre_r in (("600000.SH", pre_low), ("600001.SH", pre_high)):
        sec = SecurityInfo(
            symbol=sym, name=sym, exchange="SH", security_type="STOCK", board="MAINBOARD", ipo_date=date(2015, 1, 1)
        )
        pre_bars = _make_bars_from_returns(sym, pre_days, pre_r, start_price=10.0)
        bt_bars = _make_bars_from_returns(sym, bt_days, bt_rets, start_price=10.0)
        store.write_snapshot(
            symbol=sym,
            start_date=pre_days[0],
            end_date=pre_days[-1],
            bars=pre_bars,
            trading_calendar=pre_days,
            corp_actions=[],
            security_info=sec,
            primary_source="baostock",
            has_independent_calendar=True,
            has_corp_actions=True,
            has_security_status=True,
        )
        store.write_snapshot(
            symbol=sym,
            start_date=bt_days[0],
            end_date=bt_days[-1],
            bars=bt_bars,
            trading_calendar=bt_days,
            corp_actions=[],
            security_info=sec,
            primary_source="baostock",
            has_independent_calendar=True,
            has_corp_actions=True,
            has_security_status=True,
        )

    pool_path = tmp_path / "pool.json"
    pool_items = [
        PoolItem(code="600000.SH", raw_code="600000", name="浦发银行", rank=1, source="test", fetched_at="2026-01-01T00:00:00+08:00", board_prefix="MAINBOARD"),
        PoolItem(code="600001.SH", raw_code="600001", name="高波股", rank=2, source="test", fetched_at="2026-01-01T00:00:00+08:00", board_prefix="MAINBOARD"),
        PoolItem(code="300750.SZ", raw_code="300750", name="宁德时代", rank=3, source="test", fetched_at="2026-01-01T00:00:00+08:00", board_prefix="CHINEXT"),
    ]
    build_frozen_pool_from_items(
        source="test",
        rank_type="test",
        request_params={},
        requested_limit=3,
        items=pool_items,
        output_path=pool_path,
    )

    sel_dir = tmp_path / "sel"
    sel_res = run_annual_lowvol20_selection(
        pool_path=pool_path,
        backtest_start=bt_days[0],
        output_dir=sel_dir,
        db_path=db_path,
        cutoff_date=pre_days[-1],
        offline=True,
    )
    assert sel_res["selected_codes"] == ["600000.SH"]
    assert sel_res["selected_codes_sha256"] == compute_selected_codes_sha256(["600000.SH"])
    assert sel_res["reason_counts"] == {
        "excluded_high_vol": 1,
        "excluded_non_mainboard": 1,
        "selected": 1,
    }
    sel_file = Path(sel_res["selection_json_path"])
    load_and_verify_selection(sel_file)

    with pytest.raises(SelectionError, match="回测起点"):
        run_batch(
            run_dir=tmp_path / "wrong_year",
            db_path=db_path,
            pool_path=pool_path,
            start_date=pre_days[0],
            end_date=bt_days[-1],
            strategy_arg="annual_lowvol20_ma_cross_v1",
            selection_file=sel_file,
            offline=True,
        )

    # 离线运行 ma_cross 基线与 annual_lowvol20_ma_cross_v1
    base_dir = tmp_path / "run_base"
    low_dir = tmp_path / "run_low"
    s_base = run_batch(
        run_dir=base_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=bt_days[0],
        end_date=bt_days[-1],
        strategy_arg="ma_cross",
        offline=True,
    )
    s_low = run_batch(
        run_dir=low_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=bt_days[0],
        end_date=bt_days[-1],
        strategy_arg="annual_lowvol20_ma_cross_v1",
        selection_file=sel_file,
        offline=True,
    )
    assert s_base.success_count == 2 and s_base.skipped_count == 1
    assert s_low.success_count == 2 and s_low.skipped_count == 1

    # 未入选 600001.SH 在新策略下全现金、0 成交、0 收益、0 回撤
    rec_600001_low = json.loads((low_dir / "items" / "0002_600001_SH.json").read_text(encoding="utf-8"))
    assert rec_600001_low["trade_count"] == 0
    assert rec_600001_low["net_return"] == 0.0
    assert rec_600001_low["max_drawdown"] == 0.0

    # 离线 --replay 逐字节一致
    replay_sum = replay_batch(run_dir=low_dir)
    assert replay_sum.status == "replayed"

    # 对比与逐笔一致性断言通过，并校验 HTML + CSV 交付报表
    cmp_res = compare_lowvol20_runs(
        baseline_run_dir=base_dir,
        lowvol_run_dir=low_dir,
        selection_path=sel_file,
        output_dir=tmp_path / "cmp",
    )
    assert cmp_res["selected_identity_verified"] is True
    assert cmp_res["groups"]["lowvol_selected"]["count"] == 1
    assert cmp_res["groups"]["lowvol_all_comparable_with_cash"]["count"] == 2

    import csv as _csv

    html_file = Path(cmp_res["comparison_html"])
    sel_csv = Path(cmp_res["selection_list_csv"])
    stock_csv = Path(cmp_res["per_stock_comparison_csv"])
    grp_csv = Path(cmp_res["group_summary_csv"])
    for p in (html_file, sel_csv, stock_csv, grp_csv):
        assert p.exists() and p.stat().st_size > 0

    html_txt = html_file.read_text(encoding="utf-8")
    assert "60.67%" in html_txt and "45.66%" in html_txt
    assert "前视偏差与幸存者偏差提示" in html_txt
    assert "600000.SH" in html_txt and "600001.SH" in html_txt and "300750.SZ" in html_txt

    with sel_csv.open("r", encoding="utf-8-sig", newline="") as f:
        sel_rows = list(_csv.DictReader(f))
    assert len(sel_rows) == 3
    assert "reason_detail" in sel_rows[0]
    assert all(r["reason_detail"].strip() for r in sel_rows)

    with stock_csv.open("r", encoding="utf-8-sig", newline="") as f:
        stock_rows = list(_csv.DictReader(f))
    assert len(stock_rows) == 3
    assert "reason_detail" in stock_rows[0]
    assert all(r["reason_detail"].strip() for r in stock_rows)

    dlv_res = generate_issue9_deliverables(
        base_2025_dir=base_dir,
        low_2025_dir=low_dir,
        sel_2025_path=sel_file,
        base_2026_dir=base_dir,
        low_2026_dir=low_dir,
        sel_2026_path=sel_file,
        output_dir=tmp_path / "deliverables",
    )
    assert Path(dlv_res["index_html"]).exists()
    assert Path(dlv_res["2025"]["per_stock_comparison_csv"]).exists()
    assert Path(dlv_res["2026_hs300"]["per_stock_comparison_csv"]).exists()
    for result in (cmp_res, dlv_res["2025"], dlv_res["2026_hs300"]):
        page = Path(result["comparison_html"]).read_text(encoding="utf-8")
        assert page.count('<svg data-chart="nav"') == page.count('<svg data-chart="distribution"') == 1
        with Path(result["portfolio_nav_csv"]).open(encoding="utf-8-sig", newline="") as stream:
            nav = list(_csv.DictReader(stream))
        assert [r["trade_date"] for r in nav] == list(map(str, bt_days))
        for key in ("baseline_all_comparable", "lowvol_all_comparable_with_cash", "unselected_tradable_baseline"):
            assert float(nav[-1][key]) - 1 == pytest.approx(cmp_res["groups"][key]["mean_net_return"])
        with Path(result["return_distribution_csv"]).open(encoding="utf-8-sig", newline="") as stream:
            points = list(_csv.DictReader(stream))
        assert {r["code"] for r in points} == {"600000.SH", "600001.SH"}
        assert all(r["percentile"] == "0.5" for r in points if cmp_res["groups"][r["group_key"]]["count"] == 1)
    assert Path(dlv_res["index_html"]).read_text(encoding="utf-8").count("<svg data-chart=") == 4

    # 直接引擎层面断言入选股逐笔结果与 MaCrossStrategy 完全一致
    bundle_600000 = store.load_snapshot(
        store.find_latest_snapshot("600000.SH", start_date=bt_days[0], end_date=bt_days[-1], require_valid=True).snapshot_id  # type: ignore[union-attr]
    )
    eng = DailyLedgerEngine()
    cfg = BacktestConfig(symbol="600000.SH", start_date=bt_days[0], end_date=bt_days[-1])
    res_ma = eng.run(cfg, MaCrossStrategy(), bundle_600000.bars, security_info=bundle_600000.security_info, trading_calendar=bundle_600000.trading_calendar)
    res_lv = eng.run(
        cfg,
        AnnualLowVol20MaCrossStrategy(selection_file=sel_file),
        bundle_600000.bars,
        security_info=bundle_600000.security_info,
        trading_calendar=bundle_600000.trading_calendar,
    )
    assert res_lv.trades == res_ma.trades
    assert res_lv.daily_equity == res_ma.daily_equity
    assert res_lv.metrics == res_ma.metrics

    # 两批角色、终态、筛选文件、快照及流水摘要需同时对齐。
    def compare(low_run: Path = low_dir, selection: Path = sel_file) -> dict:
        return compare_lowvol20_runs(
            baseline_run_dir=base_dir,
            lowvol_run_dir=low_run,
            selection_path=selection,
            output_dir=tmp_path / "cmp_fail",
            write_reports=False,
        )

    with pytest.raises(SelectionError, match="策略角色"):
        compare(low_run=base_dir)

    selected_item = low_dir / "items" / "0001_600000_SH.json"
    cash_item = low_dir / "items" / "0002_600001_SH.json"
    for target, changes, message in (
        (low_dir / "manifest.json", {"slippage_ticks": 2}, "slippage_ticks"),
        (low_dir / "manifest.json", {"status": "paused"}, "尚未完成"),
        (cash_item, {"status": "pending"}, "尚未完成"),
        (cash_item, {"total_fees": "1.00"}, "全现金"),
        (selected_item, {"ledger_sha256": "0" * 64}, "ledger_sha256"),
        (selected_item, {"snapshot_id": "other", "bound_snapshot_id": "other"}, "snapshot_id"),
        (selected_item, {"closed_trade_wins": 1}, "胜率"),
    ):
        saved = target.read_bytes()
        target.write_text(json.dumps({**json.loads(saved), **changes}), encoding="utf-8")
        try:
            with pytest.raises(SelectionError, match=message):
                compare()
        finally:
            target.write_bytes(saved)

    # 预热取数失败时，回测区间仍能成功。该股只能单列，不能充当高波股对照。
    from aquant.selection import compute_selection_id

    unresolved = load_and_verify_selection(sel_file)
    del unresolved["selection_id"]
    unresolved["items"][1].update(reason_code="excluded_data_failed", reason_detail="缺预热数据", vol20=None)
    unresolved["reason_counts"].pop("excluded_high_vol")
    unresolved["reason_counts"]["excluded_data_failed"] = 1
    unresolved["selection_id"] = compute_selection_id(unresolved)
    new_file = tmp_path / "unresolved_selection.json"
    new_file.write_text(json.dumps(unresolved), encoding="utf-8")
    with pytest.raises(SelectionError, match="selection_id"):
        compare(selection=new_file)
    unresolved_dir = tmp_path / "run_unresolved"
    run_batch(
        run_dir=unresolved_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=bt_days[0],
        end_date=bt_days[-1],
        strategy_arg="annual_lowvol20_ma_cross_v1",
        selection_file=new_file,
        offline=True,
    )
    isolated = compare(low_run=unresolved_dir, selection=new_file)
    assert isolated["baseline_status_counts"]["success"] == 2
    assert isolated["selection_unresolved_codes"] == ["600001.SH"]
    assert isolated["comparable_count"] == 1
    assert isolated["groups"]["unselected_tradable_baseline"]["count"] == 0
    assert isolated["selected_vs_unselected_profitable_ratio_diff"] is None

    # 篡改入选结果应触发断言失败
    item_path = low_dir / "items" / "0001_600000_SH.json"
    tampered = json.loads(item_path.read_text(encoding="utf-8"))
    tampered["net_return"] = 999.0
    item_path.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(SelectionError, match="不一致"):
        compare_lowvol20_runs(
            baseline_run_dir=base_dir,
            lowvol_run_dir=low_dir,
            selection_path=sel_file,
            output_dir=tmp_path / "cmp_fail",
        )


def test_select_prefetch_end_does_not_skip_when_only_window_cached(tmp_path: Path) -> None:
    """在线 select 显式指定 --prefetch-end 时，即使已有仅覆盖选股窗口的旧快照，也应拉取至 prefetch_end。"""
    all_days = _weekdays(date(2025, 12, 4), 45)
    pre_days = all_days[:20]
    bt_days = [d for d in all_days[20:] if d >= date(2026, 1, 1)][:15]
    assert len(pre_days) == 20 and len(bt_days) == 15

    db_path = tmp_path / "prefetch.duckdb"
    store = DataStore(db_path)
    sec = SecurityInfo(
        symbol="600000.SH", name="浦发银行", exchange="SH", security_type="STOCK", board="MAINBOARD", ipo_date=date(2015, 1, 1)
    )
    pre_bars = _make_bars_from_returns("600000.SH", pre_days, [0.005 if i % 2 == 0 else -0.005 for i in range(20)])
    # 先写入仅覆盖 pre_days[-1]（即 2025-12-31）的旧快照
    store.write_snapshot(
        symbol="600000.SH",
        start_date=pre_days[0],
        end_date=pre_days[-1],
        bars=pre_bars,
        trading_calendar=pre_days,
        corp_actions=[],
        security_info=sec,
        primary_source="baostock",
        has_independent_calendar=True,
        has_corp_actions=True,
        has_security_status=True,
    )

    pool_path = tmp_path / "pool.json"
    build_frozen_pool_from_items(
        source="test",
        rank_type="test",
        request_params={},
        requested_limit=1,
        items=[
            PoolItem(code="600000.SH", raw_code="600000", name="浦发银行", rank=1, source="test", fetched_at="2026-01-01T00:00:00+08:00", board_prefix="MAINBOARD"),
        ],
        output_path=pool_path,
    )

    full_days = pre_days + bt_days
    full_bars = _make_bars_from_returns("600000.SH", full_days, [0.005 if i % 2 == 0 else -0.005 for i in range(len(full_days))])
    fetch_calls: list[tuple[str, date, date]] = []

    def _mock_stock_fetcher(code: str, start: date, end: date) -> BaoStockFetchResult:
        fetch_calls.append((code, start, end))
        return BaoStockFetchResult(
            security_info=sec,
            bars=tuple(full_bars),
            trading_calendar=tuple(full_days),
            corp_actions=(),
            warnings=(),
        )

    sel_res = run_annual_lowvol20_selection(
        pool_path=pool_path,
        backtest_start=bt_days[0],
        output_dir=tmp_path / "sel",
        db_path=db_path,
        cutoff_date=pre_days[-1],
        prefetch_end=bt_days[-1],
        offline=False,
        request_interval=0.0,
        calendar_fetcher=lambda s, e: pre_days,
        stock_fetcher=_mock_stock_fetcher,
    )
    assert len(fetch_calls) == 1
    assert fetch_calls[0] == ("600000.SH", pre_days[0], bt_days[-1])
    assert sel_res["selected_codes"] == ["600000.SH"]
    assert store.find_latest_snapshot("600000.SH", start_date=bt_days[0], end_date=bt_days[-1], require_valid=True) is not None
