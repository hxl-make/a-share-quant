"""v0.2 股票池、批量回测、故障恢复、超时/WAL、排序与离线一致性测试。"""

from __future__ import annotations

import csv
from datetime import date, timedelta
from decimal import Decimal
import errno
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
from unittest.mock import MagicMock, patch

import duckdb
import pytest

from aquant.batch import (
    BatchConfigError,
    BatchLockError,
    BatchReplayError,
    _exclusive_file_lock,
    replay_batch,
    run_batch,
)
from aquant.cli import main as cli_main
from aquant.config import DataIntegrityError, SourceRateLimitError, TransientSourceError
from aquant.data.baostock_src import BaoStockFetchResult, fetch_from_baostock
from aquant.data.store import DataStore
from aquant.models import CorporateAction, DailyBar, SecurityInfo
from aquant.pools import (
    FrozenPool,
    PoolFetchError,
    PoolItem,
    PoolRateLimitError,
    compute_pool_id,
    fetch_and_freeze_pool,
    load_and_verify_pool,
)
from aquant.report.batch_html import generate_batch_reports
from aquant.runner import WorkerItemResult, classify_lifecycle_skip, run_batch_worker_item


def _make_sample_bars(
    symbol: str,
    start_price: str = "10.00",
    trend: str = "up_cross",
    days: int = 28,
) -> list[DailyBar]:
    bars: list[DailyBar] = []
    cur = date(2024, 1, 2)
    base = Decimal(start_price)
    prev = base
    for i in range(days):
        while cur.weekday() >= 5:
            cur += timedelta(days=1)
        if trend == "up_cross":
            # 先缓跌 20 日再上扬 8 日，触发 MA5 上穿 MA20
            delta = Decimal("-0.04") * i if i < 20 else Decimal("-0.80") + Decimal("0.22") * (i - 19)
            c = max(Decimal("1.00"), base + delta)
        elif trend == "flat":
            c = base
        else:
            delta = Decimal("0.04") * i if i < 20 else Decimal("0.80") - Decimal("0.22") * (i - 19)
            c = max(Decimal("1.00"), base + delta)
        bars.append(
            DailyBar(
                symbol=symbol,
                trade_date=cur,
                open=c,
                high=c + Decimal("0.08"),
                low=max(Decimal("0.01"), c - Decimal("0.08")),
                close=c,
                preclose=prev,
                volume=10_000_000,
                amount=c * Decimal(10_000_000),
            )
        )
        prev = c
        cur += timedelta(days=1)
    return bars


def _write_test_pool(path: Path, items: list[PoolItem], source: str = "ths") -> FrozenPool:
    draft = {
        "schema_version": 1,
        "source": source,
        "rank_type": f"{source}_test",
        "request_params": {"source": source, "limit": len(items)},
        "requested_limit": len(items),
        "actual_count": len(items),
        "fetched_started_at": "2026-12-11T14:00:00+08:00",
        "fetched_finished_at": "2026-12-11T14:00:05+08:00",
        "fetched_date_shanghai": "2026-12-11",
        "source_asof": None,
        "raw_response_files": [],
        "items": [it.to_dict() for it in items],
    }
    pid = compute_pool_id(draft)
    draft["pool_id"] = pid
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=2), encoding="utf-8")
    return load_and_verify_pool(path)


def test_pool_fetch_validation_empty_duplicate_limit_and_hot100_tech900(tmp_path: Path) -> None:
    """验收：空表、重复/回绕、请求1000超限拒绝；push2 补名失败保留候选；hot100_tech900 固定种子可复现。"""
    # 1) 同花顺请求 1000 明确报错
    with pytest.raises(PoolFetchError, match="上限为 100"):
        fetch_and_freeze_pool("ths", 1000, tmp_path / "ths_1000.json")

    # 2) 东财返回空表 / 翻页回绕拒绝生成池文件
    sess_empty = MagicMock()
    resp_empty = MagicMock(status_code=200)
    resp_empty.json.return_value = {"code": 0, "data": []}
    sess_empty.request.return_value = resp_empty
    with pytest.raises(PoolFetchError, match="实际仅返回 0 只"):
        fetch_and_freeze_pool("eastmoney", 100, tmp_path / "em_empty.json", session_factory=lambda: sess_empty)
    assert not (tmp_path / "em_empty.json").exists()

    # 3) 东财翻页重复代码拒绝生成池文件
    sess_dup = MagicMock()
    resp_dup = MagicMock(status_code=200)
    resp_dup.json.return_value = {
        "code": 0,
        "data": [{"sc": "SZ000158", "rk": 1}, {"sc": "SZ000158", "rk": 2}],
    }
    sess_dup.request.return_value = resp_dup
    with pytest.raises(PoolFetchError, match="重复"):
        fetch_and_freeze_pool("eastmoney", 2, tmp_path / "em_dup.json", session_factory=lambda: sess_dup)

    # 4) 东财 push2 补名失败保留候选并标“名称未知”，且成功条目按代码而非返回顺序联结
    sess_em = MagicMock()
    def _em_req(method, url, **kwargs):
        r = MagicMock(status_code=200)
        if "getAllCurrentList" in url:
            r.json.return_value = {
                "code": 0,
                "data": [{"sc": "SZ000158", "rk": 1}, {"sc": "SH600410", "rk": 2}],
            }
        else:
            # 故意颠倒返回顺序并漏掉 600410，模拟部分补名失败
            r.json.return_value = {
                "rc": 0,
                "data": {"diff": [{"f12": "000158", "f13": "0", "f14": "常山北明"}]},
            }
        return r

    sess_em.request.side_effect = _em_req
    em_pool = fetch_and_freeze_pool("eastmoney", 2, tmp_path / "em_ok.json", session_factory=lambda: sess_em)
    assert em_pool.actual_count == 2
    assert em_pool.items[0].code == "000158.SZ" and em_pool.items[0].name == "常山北明"
    assert em_pool.items[1].code == "600410.SH" and em_pool.items[1].name == "名称未知"

    # 5) hot100_tech900：100 热股 + 900 随机科技股（剔除重合），固定种子两次抽样完全一致
    ths_list = [
        {"market": 33 if i < 50 else 17, "code": f"{i:06d}" if i < 50 else f"600{i:03d}", "name": f"热股{i}", "order": i + 1}
        for i in range(100)
    ]
    # 五个申万科技节点均返回非空真实格式成分（含与热股重叠 + 跨行业交集 + 科创/创业板），剔除重叠后 >= 900
    sina_nodes = {
        "sw_dz": (
            [{"symbol": f"sz{i:06d}", "name": f"科技A{i}"} for i in range(10)]  # 与热股前 10 重叠
            + [{"symbol": f"sh688{i:03d}", "name": f"科创{i}"} for i in range(490)]
        ),
        "sw_jsj": (
            [{"symbol": "sh688000", "name": "科创0"}]  # 跨行业正常交集
            + [{"symbol": f"sz300{i:03d}", "name": f"创业{i}"} for i in range(300)]
        ),
        "sw_tx": [{"symbol": f"sz300{i:03d}", "name": f"通信{i}"} for i in range(300, 400)],
        "sw2_650500": [{"symbol": f"sz300{i:03d}", "name": f"军工电子{i}"} for i in range(400, 430)],
        "sw2_640700": [{"symbol": f"sz300{i:03d}", "name": f"自动化{i}"} for i in range(430, 460)],
    }

    def _make_combo_session():
        s = MagicMock()
        def _req(method, url, params=None, **kwargs):
            r = MagicMock(status_code=200)
            if "10jqka" in url:
                r.json.return_value = {"status_code": 0, "data": {"stock_list": ths_list}}
            elif "getHQNodeStockCount" in url:
                node = (params or {}).get("node")
                r.json.return_value = str(len(sina_nodes[node]))
            elif "getHQNodeData" in url:
                node = (params or {}).get("node")
                page = int((params or {}).get("page", 1))
                src_list = sina_nodes[node]
                r.json.return_value = src_list[(page - 1) * 100 : page * 100]
            return r
        s.request.side_effect = _req
        return s

    p1 = fetch_and_freeze_pool("hot100_tech900", 1000, tmp_path / "combo1.json", seed=42, session_factory=_make_combo_session)
    p2 = fetch_and_freeze_pool("hot100_tech900", 1000, tmp_path / "combo2.json", seed=42, session_factory=_make_combo_session)
    assert p1.actual_count == 1000
    assert len({it.code for it in p1.items}) == 1000
    assert [it.code for it in p1.items] == [it.code for it in p2.items]
    assert p1.request_params["hot_overlap_excluded"] == 10
    assert p1.request_params["tech_definition"] == "sina-sw-hardtech-v1"
    assert p1.request_params["sampling_algorithm"] == "py-random-sample-v1"
    assert p1.items[0].source_rank == 1 and p1.items[0].sample_order is None
    assert p1.items[100].source_rank is None and p1.items[100].sample_order == 1
    assert p1.raw_response_hashes["ths_hot_day.json"] == hashlib.sha256(
        (tmp_path / "combo1_raw" / "ths_hot_day.json").read_bytes()
    ).hexdigest()

    # 篡改池文件后校验必须失败
    tampered = json.loads((tmp_path / "combo1.json").read_text(encoding="utf-8"))
    tampered["items"][0]["name"] = "被篡改名称"
    (tmp_path / "combo_bad.json").write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PoolFetchError, match="校验失败"):
        load_and_verify_pool(tmp_path / "combo_bad.json")


def test_baostock_fast_fail_on_integrity_and_retry_on_transient() -> None:
    """确认 DataIntegrityError 立即上抛不等待重试；TransientSourceError 有界重试后仍保留异常类型。"""
    with (
        patch("aquant.data.baostock_src._fetch_once", side_effect=DataIntegrityError("600000.SH", None, "缺字段")) as m_once,
        patch("aquant.data.baostock_src.time.sleep") as m_sleep,
    ):
        with pytest.raises(DataIntegrityError):
            fetch_from_baostock("600000.SH", date(2024, 1, 1), date(2024, 1, 31))
        assert m_once.call_count == 1
        assert m_sleep.call_count == 0

    with (
        patch("aquant.data.baostock_src._fetch_once", side_effect=TransientSourceError("socket timeout")) as m_once2,
        patch("aquant.data.baostock_src.time.sleep") as m_sleep2,
    ):
        with pytest.raises(TransientSourceError):
            fetch_from_baostock("600000.SH", date(2024, 1, 1), date(2024, 1, 31), max_retries=2, backoff_seconds=0.1)
        assert m_once2.call_count == 3
        assert m_sleep2.call_count == 2


def test_lifecycle_classification_trading_days_and_out_date_verification() -> None:
    """验收：按请求区间内首末交易日判定生命周期；核对 out_date；未知日期或存续期缺口仍归 failed。"""
    bars = _make_sample_bars("600000.SH", days=10)
    cal = [b.trade_date for b in bars]
    start_d, end_d = cal[0], cal[-1]

    # 1) ipo_date == 首个交易日（非自然日 1 月 1 日）-> 覆盖完整交易日历，不应 skipped
    sec_exact = SecurityInfo("600000.SH", "浦发", "SH", "STOCK", "MAINBOARD", ipo_date=cal[0])
    assert classify_lifecycle_skip("600000.SH", date(2024, 1, 1), end_d, sec_exact, bars, cal) is None

    # 2) ipo_date > 首个交易日且后续连续无缺口 -> skipped_listed_after_start
    sec_late = SecurityInfo("600000.SH", "次新", "SH", "STOCK", "MAINBOARD", ipo_date=cal[3])
    res_late = classify_lifecycle_skip("600000.SH", start_d, end_d, sec_late, bars[3:], cal)
    assert res_late is not None and res_late[0] == "skipped_listed_after_start"

    # 3) ipo_date > 首个交易日但存续期内还缺行情 -> 返回 None（进入完整性检查报 failed_data）
    assert classify_lifecycle_skip("600000.SH", start_d, end_d, sec_late, bars[4:], cal) is None

    # 4) out_date 早于末个交易日且与 bars 核对一致 -> skipped_delisted
    sec_delist = SecurityInfo("600000.SH", "退市A", "SH", "STOCK", "MAINBOARD", ipo_date=date(2000, 1, 1), out_date=cal[7])
    res_delist = classify_lifecycle_skip("600000.SH", start_d, end_d, sec_delist, bars[:7], cal)
    assert res_delist is not None and res_delist[0] == "skipped_delisted"
    assert classify_lifecycle_skip("600000.SH", start_d, end_d, sec_delist, bars[:6], cal) is None

    # 5) out_date 早于实际行情日期（冲突）-> 返回 None（报 failed_data）
    assert classify_lifecycle_skip("600000.SH", start_d, end_d, sec_delist, bars, cal) is None

    # 6) out_date 存在但 ipo_date 未知 -> 返回 None（报 failed_data）
    sec_unknown_ipo = SecurityInfo("600000.SH", "未知IPO", "SH", "STOCK", "MAINBOARD", ipo_date=None, out_date=cal[7])
    assert classify_lifecycle_skip("600000.SH", start_d, end_d, sec_unknown_ipo, bars[:7], cal) is None


def test_batch_isolation_equivalence_resume_and_offline_replay(tmp_path: Path) -> None:
    """验收：坏股票隔离、单股结果等价、3个崩溃点恢复、参数/池/代码变更拒绝恢复、离线重算字节一致。"""
    db_path = tmp_path / "batch.duckdb"
    store = DataStore(db_path)

    bars_good1 = _make_sample_bars("600000.SH", start_price="10.00", trend="up_cross")
    bars_good2 = _make_sample_bars("600016.SH", start_price="8.00", trend="flat")  # 无成交
    bars_st = _make_sample_bars("600010.SH", start_price="5.00", trend="up_cross")
    bars_st[5] = DailyBar(
        symbol="600010.SH",
        trade_date=bars_st[5].trade_date,
        open=bars_st[5].open,
        high=bars_st[5].high,
        low=bars_st[5].low,
        close=bars_st[5].close,
        preclose=bars_st[5].preclose,
        volume=bars_st[5].volume,
        amount=bars_st[5].amount,
        is_st=True,
    )

    start_d = bars_good1[0].trade_date
    end_d = bars_good1[-1].trade_date
    cal = tuple(b.trade_date for b in bars_good1)

    pool_items = [
        PoolItem("600000.SH", "600000", "浦发银行", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
        PoolItem("300750.SZ", "300750", "宁德时代", 2, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "CHINEXT"),
        PoolItem("600010.SH", "600010", "ST测试", 3, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
        PoolItem("600999.SH", "600999", "坏数据股", 4, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
        PoolItem("600016.SH", "600016", "民生银行", 5, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
    ]
    pool_path = tmp_path / "pool.json"
    _write_test_pool(pool_path, pool_items)

    fake_map: dict[str, BaoStockFetchResult] = {
        "600000.SH": BaoStockFetchResult(
            SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10)),
            tuple(bars_good1),
            cal,
            (),
        ),
        "600010.SH": BaoStockFetchResult(
            SecurityInfo("600010.SH", "ST测试", "SH", "STOCK", "MAINBOARD", date(2001, 1, 1)),
            tuple(bars_st),
            cal,
            (),
        ),
        "600016.SH": BaoStockFetchResult(
            SecurityInfo("600016.SH", "民生银行", "SH", "STOCK", "MAINBOARD", date(2000, 12, 19)),
            tuple(bars_good2),
            cal,
            (),
        ),
    }

    def _inproc_worker(**kwargs):
        sym = kwargs["symbol"]
        with patch("aquant.runner.fetch_from_baostock") as m_bs:
            def _side(s, st, ed, **kw):
                if s == "600999.SH":
                    raise DataIntegrityError(s, None, "模拟数据缺失")
                return fake_map[s]
            m_bs.side_effect = _side
            return run_batch_worker_item(
                db_path=kwargs["db_path"],
                symbol=sym,
                start_date=kwargs["start_date"],
                end_date=kwargs["end_date"],
                strategy_arg=kwargs["strategy_arg"],
                strategy_file=kwargs["strategy_file"],
                initial_cash=kwargs["initial_cash"],
                slippage_ticks=kwargs["slippage_ticks"],
                bound_snapshot_id=kwargs["bound_snapshot_id"],
                reused_snapshot=kwargs["reused_snapshot"],
                offline=kwargs["offline"],
                write_detail_reports=kwargs["write_detail_reports"],
                detail_output_dir=kwargs["detail_output_dir"],
            )

    run_dir = tmp_path / "run1"
    summary = run_batch(
        run_dir=run_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=start_d,
        end_date=end_d,
        strategy_arg="ma_cross",
        request_interval=0.0,
        worker_runner=_inproc_worker,
    )
    # 存在 failed（600999.SH）且 pending=0 -> 退出码 3
    assert summary.exit_code == 3
    assert summary.total_count == 5
    assert summary.success_count == 2  # 600000.SH, 600016.SH
    assert summary.skipped_count == 2  # 300750.SZ, 600010.SH(ST)
    assert summary.failed_count == 1   # 600999.SH
    assert summary.pending_count == 0

    # 与单股 backtest CLI 结果等价核对
    single_out = tmp_path / "single_bt"
    rc_single = cli_main(
        [
            "--db", str(db_path),
            "backtest",
            "--symbol", "600000.SH",
            "--start", start_d.isoformat(),
            "--end", end_d.isoformat(),
            "--offline",
            "--output-dir", str(single_out),
        ]
    )
    assert rc_single == 0
    item_600000 = json.loads((run_dir / "items" / "0001_600000_SH.json").read_text(encoding="utf-8"))
    single_trades = list(csv.DictReader((single_out / f"600000_SH_ma_cross_{start_d.strftime('%Y%m%d')}_{end_d.strftime('%Y%m%d')}_trades.csv").open(encoding="utf-8-sig")))
    assert item_600000["trade_count"] == len(single_trades)

    # 离线真正重算（禁网），汇总 HTML 与 CSV 必须逐字节一致
    replay_dir = tmp_path / "replay_out"
    with patch("aquant.data.baostock_src.fetch_from_baostock", side_effect=AssertionError("offline replay must not hit network")):
        rep_summary = replay_batch(run_dir=run_dir, output_dir=replay_dir)
    assert rep_summary.success_count == 2
    assert (run_dir / "summary.html").read_bytes() == (replay_dir / "summary.html").read_bytes()
    assert (run_dir / "summary.csv").read_bytes() == (replay_dir / "summary.csv").read_bytes()

    # 校验 HTML 含前视偏差提示且无外链、无假零收益
    html_text = (run_dir / "summary.html").read_text(encoding="utf-8")
    assert "前视偏差与幸存者偏差提示" in html_text
    assert "https://" not in html_text and "http://" not in html_text
    assert "无可用值" in html_text  # 600016.SH 0 成交

    # 冲突参数/变更策略拒绝恢复
    with pytest.raises(BatchConfigError):
        run_batch(run_dir=run_dir, resume=True, pool_path=pool_path)

    manifest_raw = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    # 仅改 git_trace 不拒绝恢复
    manifest_raw["git_trace"] = {"git_head": "deadbeef" * 5, "git_dirty": True}
    (run_dir / "manifest.json").write_text(json.dumps(manifest_raw, ensure_ascii=False, indent=2), encoding="utf-8")
    res_git = run_batch(run_dir=run_dir, resume=True, worker_runner=_inproc_worker)
    assert res_git.exit_code == 3

    # 篡改指纹拒绝恢复
    manifest_raw["fingerprint"] = "0" * 64
    (run_dir / "manifest.json").write_text(json.dumps(manifest_raw, ensure_ascii=False, indent=2), encoding="utf-8")
    with pytest.raises(BatchConfigError, match="指纹"):
        run_batch(run_dir=run_dir, resume=True, worker_runner=_inproc_worker)


def test_crash_recovery_three_points_and_missing_replay_snapshot(tmp_path: Path) -> None:
    """验收：预分配 ID 后、DuckDB 提交后、结果提交后三个崩溃点恢复；replay 缺快照必须报错。"""
    db_path = tmp_path / "crash.duckdb"
    bars1 = _make_sample_bars("600000.SH", trend="up_cross")
    bars2 = _make_sample_bars("600036.SH", trend="up_cross")
    start_d, end_d = bars1[0].trade_date, bars1[-1].trade_date
    cal = tuple(b.trade_date for b in bars1)

    pool_path = tmp_path / "pool.json"
    _write_test_pool(
        pool_path,
        [
            PoolItem("600000.SH", "600000", "浦发", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
            PoolItem("600036.SH", "600036", "招行", 2, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
        ],
    )

    # 先完整跑通一次取得 run_dir 结构
    def _ok_worker(**kwargs):
        s = kwargs["symbol"]
        b = bars1 if s == "600000.SH" else bars2
        with patch("aquant.runner.fetch_from_baostock") as m_bs:
            m_bs.return_value = BaoStockFetchResult(
                SecurityInfo(s, s, "SH", "STOCK", "MAINBOARD", date(2000, 1, 1)),
                tuple(b),
                cal,
                (),
            )
            return run_batch_worker_item(
                db_path=kwargs["db_path"],
                symbol=s,
                start_date=kwargs["start_date"],
                end_date=kwargs["end_date"],
                strategy_arg=kwargs["strategy_arg"],
                strategy_file=kwargs["strategy_file"],
                initial_cash=kwargs["initial_cash"],
                slippage_ticks=kwargs["slippage_ticks"],
                bound_snapshot_id=kwargs["bound_snapshot_id"],
                reused_snapshot=kwargs["reused_snapshot"],
                offline=kwargs["offline"],
                write_detail_reports=False,
            )

    run_dir = tmp_path / "run_crash"
    s0 = run_batch(
        run_dir=run_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=start_d,
        end_date=end_d,
        request_interval=0.0,
        worker_runner=_ok_worker,
    )
    assert s0.exit_code == 0

    # 模拟崩溃点 1 & 2：
    # - 600000.SH（排名1）保持已提交结果（崩溃点 3：不重跑）
    # - 600036.SH 分别模拟：
    #   (a) 崩溃点 2：DuckDB 已提交 bound_snapshot_id（先留库中），但 checkpoint 仍为 running；再额外写入一个更新快照，恢复必须加载原 bound_snapshot_id 而非最新快照！
    item2_path = run_dir / "items" / "0002_600036_SH.json"
    item2 = json.loads(item2_path.read_text(encoding="utf-8"))
    orig_sid = item2["snapshot_id"]
    assert orig_sid

    # 向 DuckDB 插入一个更新的 600036 快照（不应在恢复时被误用）
    DataStore(db_path).write_snapshot(
        symbol="600036.SH",
        start_date=start_d,
        end_date=end_d,
        bars=bars2,
        trading_calendar=cal,
        corp_actions=(),
        security_info=SecurityInfo("600036.SH", "招行新版", "SH", "STOCK", "MAINBOARD", date(2000, 1, 1)),
        primary_source="baostock",
        snapshot_id="snap_newer_should_not_use",
    )

    item2["status"] = "running"
    item2["bound_snapshot_id"] = orig_sid
    item2["reused_snapshot"] = False
    item2["snapshot_id"] = ""
    item2_path.write_text(json.dumps(item2, ensure_ascii=False, indent=2), encoding="utf-8")

    called_symbols: list[str] = []
    def _resume_worker(**kwargs):
        called_symbols.append(kwargs["symbol"])
        return _ok_worker(**kwargs)

    s_res2 = run_batch(run_dir=run_dir, resume=True, request_interval=0.0, worker_runner=_resume_worker)
    assert s_res2.exit_code == 0
    assert called_symbols == ["600036.SH"]  # 崩溃点 3：600000.SH 不重跑
    item2_after = json.loads(item2_path.read_text(encoding="utf-8"))
    assert item2_after["snapshot_id"] == orig_sid  # 崩溃点 2：严格使用原绑定 ID

    # (b) 崩溃点 1：checkpoint 为 running 且预分配了库里尚不存在的 bound_snapshot_id
    prealloc_id = "snap_600036_prealloc_crash1"
    item2_after["status"] = "running"
    item2_after["bound_snapshot_id"] = prealloc_id
    item2_after["reused_snapshot"] = False
    item2_after["snapshot_id"] = ""
    item2_path.write_text(json.dumps(item2_after, ensure_ascii=False, indent=2), encoding="utf-8")

    s_res1 = run_batch(run_dir=run_dir, resume=True, request_interval=0.0, worker_runner=_resume_worker)
    assert s_res1.exit_code == 0
    item2_after1 = json.loads(item2_path.read_text(encoding="utf-8"))
    assert item2_after1["snapshot_id"] == prealloc_id
    assert DataStore(db_path).has_snapshot(prealloc_id)

    # replay 缺失绑定快照必须明确报错，不得静默替换
    conn = duckdb.connect(str(db_path), read_only=False)
    try:
        conn.execute("DELETE FROM snapshots WHERE snapshot_id = ?", [prealloc_id])
    finally:
        conn.close()
    with pytest.raises(BatchReplayError):
        replay_batch(run_dir=run_dir, output_dir=tmp_path / "bad_replay")


def test_subprocess_timeout_wal_recovery_and_rate_limit_pause(tmp_path: Path) -> None:
    """验收：真实子进程超时强杀后 WAL 恢复不阻塞下一只；限流暂停保留 pending 返回退出码 4；锁互斥。"""
    db_path = tmp_path / "timeout_wal.duckdb"
    bars = _make_sample_bars("600000.SH")
    start_d, end_d = bars[0].trade_date, bars[-1].trade_date

    # 先写入一条基础表使 DB 与 WAL 存在
    DataStore(db_path).write_snapshot(
        symbol="600000.SH",
        start_date=start_d,
        end_date=end_d,
        bars=bars,
        trading_calendar=[b.trade_date for b in bars],
        corp_actions=(),
        security_info=SecurityInfo("600000.SH", "浦发", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10)),
        primary_source="baostock",
    )

    pool_path = tmp_path / "pool_to.json"
    _write_test_pool(
        pool_path,
        [
            PoolItem("600001.SH", "600001", "超时股", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
            PoolItem("600000.SH", "600000", "浦发", 2, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD"),
        ],
    )

    from aquant.batch import _subprocess_worker_runner

    def _timeout_then_real_worker(**kwargs):
        if kwargs["symbol"] == "600001.SH":
            # 启动一个真正打开 DuckDB 并睡眠超过 timeout_seconds 的子进程，模拟强杀后恢复 WAL
            import subprocess
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    f"import duckdb, time; c = duckdb.connect(r'{db_path}'); time.sleep(10)",
                ]
            )
            try:
                proc.communicate(timeout=0.6)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            return WorkerItemResult(
                code="600001.SH",
                status="failed",
                reason_code="failed_timeout",
                reason_detail="子进程超时已强杀",
            )
        return _subprocess_worker_runner(**kwargs)

    run_dir = tmp_path / "run_to"
    summary = run_batch(
        run_dir=run_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=start_d,
        end_date=end_d,
        offline=True,
        request_interval=0.0,
        worker_runner=_timeout_then_real_worker,
    )
    assert summary.exit_code == 3
    assert summary.failed_count == 1
    assert summary.success_count == 1  # 600000.SH 在 WAL 恢复后顺利完成

    # 排他锁测试：同时对同一 DB 加锁必须报错 BatchLockError
    db_lock = Path(str(db_path.resolve()) + ".batch.lock")
    with _exclusive_file_lock(db_lock):
        with pytest.raises(BatchLockError):
            with _exclusive_file_lock(db_lock):
                pass

    # 限流暂停测试：触发 rate_limited 时返回退出码 4 且未处理项保留 pending
    def _rate_limit_worker(**kwargs):
        return WorkerItemResult(
            code=kwargs["symbol"],
            status="rate_limited",
            reason_code="rate_limited",
            reason_detail="HTTP 429",
        )

    run_rl = tmp_path / "run_rl"
    s_rl = run_batch(
        run_dir=run_rl,
        db_path=db_path,
        pool_path=pool_path,
        start_date=start_d,
        end_date=end_d,
        request_interval=0.0,
        worker_runner=_rate_limit_worker,
    )
    assert s_rl.exit_code == 4
    assert s_rl.pending_count == 2


def test_batch_report_sorting_escaping_and_all_skipped_exit_code(tmp_path: Path) -> None:
    """验收：未四舍五入净收益降序/代码升序、HTML/CSV转义、全部跳过返回退出码 3。"""
    manifest = {
        "strategy_name": "ma_cross",
        "strategy_params": {},
        "start_date": "2024-01-01",
        "end_date": "2024-03-01",
        "initial_cash": "100000.00",
        "slippage_ticks": 1,
        "engine_version": "0.1.0",
    }
    pool = {
        "pool_id": "pid123",
        "source": "ths",
        "rank_type": "ths_day_hot",
        "fetched_started_at": "2026-12-11T14:00:00+08:00",
        "fetched_finished_at": "2026-12-11T14:00:01+08:00",
        "source_asof": None,
    }
    items = [
        {"code": "600002.SH", "security_name": "=CMD|calc", "pool_rank": 1, "board_prefix": "MAINBOARD", "status": "success", "reason_code": "ok", "net_return": 0.05001, "max_drawdown": 0.01, "sharpe_ratio": 1.1, "win_rate": 1.0, "trade_count": 2, "total_fees": "10.00", "final_equity": "105001.00", "snapshot_id": "s1", "snapshot_created_at": "t", "snapshot_cutoff_date": "2024-03-01"},
        {"code": "600001.SH", "security_name": "<script>alert(1)</script>", "pool_rank": 2, "board_prefix": "MAINBOARD", "status": "success", "reason_code": "ok", "net_return": 0.05004, "max_drawdown": 0.01, "sharpe_ratio": 1.2, "win_rate": 1.0, "trade_count": 2, "total_fees": "10.00", "final_equity": "105004.00", "snapshot_id": "s2", "snapshot_created_at": "t", "snapshot_cutoff_date": "2024-03-01"},
        {"code": "300750.SZ", "security_name": "创业板", "pool_rank": 3, "board_prefix": "CHINEXT", "status": "skipped", "reason_code": "skipped_scope", "reason_detail": "非主板"},
        {"code": "600999.SH", "security_name": "失败股", "pool_rank": 4, "board_prefix": "MAINBOARD", "status": "failed", "reason_code": "failed_data", "reason_detail": "缺数据"},
    ]
    h_path, c_path = generate_batch_reports(
        manifest=manifest,
        pool=pool,
        items=items,
        html_path=tmp_path / "summary.html",
        csv_path=tmp_path / "summary.csv",
    )
    rows = list(csv.DictReader(c_path.open(encoding="utf-8-sig")))
    # 未四舍五入净收益：0.05004 (600001.SH) 排在 0.05001 (600002.SH) 之前
    assert [r["code"] for r in rows] == ["600001.SH", "600002.SH", "300750.SZ", "600999.SH"]
    assert rows[1]["name"].startswith("'=CMD")  # CSV 公式安全转义
    assert rows[2]["net_return"] == "" and rows[3]["net_return"] == ""  # 不填假零收益
    assert "前视偏差" in rows[0]["bias_warning"]
    html = h_path.read_text(encoding="utf-8")
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html

    # 全部跳过时退出码必须为 3
    pool_skip = tmp_path / "pool_skip.json"
    _write_test_pool(
        pool_skip,
        [PoolItem("300750.SZ", "300750", "宁德", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "CHINEXT")],
    )
    s_skip = run_batch(
        run_dir=tmp_path / "run_skip",
        db_path=tmp_path / "skip.duckdb",
        pool_path=pool_skip,
        start_date=date(2024, 1, 1),
        end_date=date(2024, 3, 1),
    )
    assert s_skip.exit_code == 3


def test_pool_review_fixes_rank_universe_staging_and_canonical_code(tmp_path: Path) -> None:
    """回归覆盖 PR #7 第 5、6、7、12 项：科技母集完整性、失败刷新不覆证据、非规范代码拒绝、热榜排名校验。"""
    # 第 12 项：同花顺 order 全为 1 或缺 order 必须拒绝
    bad_ths_dup = [{"market": 17, "code": f"600{i:03d}", "name": f"股{i}", "order": 1} for i in range(100)]
    sess_ths_dup = MagicMock()
    sess_ths_dup.request.return_value = MagicMock(
        status_code=200,
        json=MagicMock(return_value={"status_code": 0, "data": {"stock_list": bad_ths_dup}}),
    )
    with pytest.raises(PoolFetchError, match="重复源排名"):
        fetch_and_freeze_pool("ths", 100, tmp_path / "bad_ths_dup.json", session_factory=lambda: sess_ths_dup)

    bad_ths_missing = [{"market": 17, "code": f"600{i:03d}", "name": f"股{i}"} for i in range(100)]
    sess_ths_missing = MagicMock()
    sess_ths_missing.request.return_value = MagicMock(
        status_code=200,
        json=MagicMock(return_value={"status_code": 0, "data": {"stock_list": bad_ths_missing}}),
    )
    with pytest.raises(PoolFetchError, match="缺少有效源排名"):
        fetch_and_freeze_pool("ths", 100, tmp_path / "bad_ths_miss.json", session_factory=lambda: sess_ths_missing)

    # 东财缺 rk 必须拒绝
    sess_em_miss = MagicMock()
    sess_em_miss.request.return_value = MagicMock(
        status_code=200,
        json=MagicMock(return_value={"code": 0, "data": [{"sc": "SH600000"}]}),
    )
    with pytest.raises(PoolFetchError, match="缺少有效源排名"):
        fetch_and_freeze_pool("eastmoney", 1, tmp_path / "bad_em_miss.json", session_factory=lambda: sess_em_miss)

    # 第 5 项：科技母集缺页 / 重复页 / 空节点 / 缺字段均拒绝冻结
    ths_list = [
        {"market": 17, "code": f"600{i:03d}", "name": f"热股{i}", "order": i + 1}
        for i in range(100)
    ]
    base_nodes = {
        "sw_dz": [{"symbol": f"sh688{i:03d}", "name": f"电子{i}"} for i in range(500)],
        "sw_jsj": [{"symbol": f"sz300{i:03d}", "name": f"计算机{i}"} for i in range(300)],
        "sw_tx": [{"symbol": f"sz300{i:03d}", "name": f"通信{i}"} for i in range(300, 420)],
        "sw2_650500": [{"symbol": f"sz300{i:03d}", "name": f"军工{i}"} for i in range(420, 480)],
        "sw2_640700": [{"symbol": f"sz300{i:03d}", "name": f"自动化{i}"} for i in range(480, 560)],
    }

    def _run_fault_node(fault_kind: str):
        def _fac():
            s = MagicMock()
            def _req(method, url, params=None, **kwargs):
                r = MagicMock(status_code=200)
                if "10jqka" in url:
                    r.json.return_value = {"status_code": 0, "data": {"stock_list": ths_list}}
                elif "getHQNodeStockCount" in url:
                    node = (params or {}).get("node")
                    r.json.return_value = str(len(base_nodes[node]))
                elif "getHQNodeData" in url:
                    node = (params or {}).get("node")
                    page = int((params or {}).get("page", 1))
                    if fault_kind == "dup_page" and node == "sw_dz" and page == 2:
                        r.json.return_value = base_nodes["sw_dz"][0:100]  # 重复第 1 页
                    elif fault_kind == "empty_node" and node == "sw_tx" and page == 1:
                        r.json.return_value = []
                    elif fault_kind == "missing_field" and node == "sw_tx" and page == 1:
                        r.json.return_value = [{"symbol": "sz300300", "name": ""}] + base_nodes["sw_tx"][1:100]
                    elif fault_kind == "truncated" and node == "sw_jsj" and page == 2:
                        r.json.return_value = []  # 声明 300 条但只返 100 条
                    else:
                        r.json.return_value = base_nodes[node][(page - 1) * 100 : page * 100]
                return r
            s.request.side_effect = _req
            return s
        return _fac

    with pytest.raises(PoolFetchError, match="重复或翻页回绕"):
        fetch_and_freeze_pool("hot100_tech900", 1000, tmp_path / "f1.json", session_factory=_run_fault_node("dup_page"))
    with pytest.raises(PoolFetchError, match="首屏返回为空"):
        fetch_and_freeze_pool("hot100_tech900", 1000, tmp_path / "f2.json", session_factory=_run_fault_node("empty_node"))
    with pytest.raises(PoolFetchError, match="缺字段"):
        fetch_and_freeze_pool("hot100_tech900", 1000, tmp_path / "f3.json", session_factory=_run_fault_node("missing_field"))
    with pytest.raises(PoolFetchError, match="声明总数"):
        fetch_and_freeze_pool("hot100_tech900", 1000, tmp_path / "f4.json", session_factory=_run_fault_node("truncated"))

    # 第 6 项：先成功保存池，再向同一 output 刷新时科技源 429 -> 旧池与旧 *_raw 证据完全不变
    target_pool = tmp_path / "refresh_pool.json"
    fetch_and_freeze_pool("hot100_tech900", 1000, target_pool, session_factory=_run_fault_node("ok"))
    orig_pool_bytes = target_pool.read_bytes()
    orig_raw_ths_bytes = (tmp_path / "refresh_pool_raw" / "ths_hot_day.json").read_bytes()

    new_ths_list = [
        {"market": 17, "code": f"601{i:03d}", "name": f"新版热股{i}", "order": i + 1}
        for i in range(100)
    ]

    def _fail_429_fac():
        s = MagicMock()
        def _req(method, url, params=None, **kwargs):
            if "10jqka" in url:
                return MagicMock(status_code=200, json=MagicMock(return_value={"status_code": 0, "data": {"stock_list": new_ths_list}}))
            return MagicMock(status_code=429)
        s.request.side_effect = _req
        return s

    with pytest.raises(PoolRateLimitError):
        fetch_and_freeze_pool("hot100_tech900", 1000, target_pool, session_factory=_fail_429_fac)
    assert target_pool.read_bytes() == orig_pool_bytes
    assert (tmp_path / "refresh_pool_raw" / "ths_hot_day.json").read_bytes() == orig_raw_ths_bytes

    # 第 7 项：哈希正确但 code 为非规范格式 SZ300308 -> load_and_verify_pool 必须拒绝
    raw_bad_code = {
        "schema_version": 1,
        "source": "ths",
        "rank_type": "ths_test",
        "request_params": {"source": "ths", "limit": 1},
        "requested_limit": 1,
        "actual_count": 1,
        "fetched_started_at": "2026-12-11T14:00:00+08:00",
        "fetched_finished_at": "2026-12-11T14:00:05+08:00",
        "fetched_date_shanghai": "2026-12-11",
        "source_asof": None,
        "raw_response_files": [],
        "items": [
            {
                "code": "SZ300308",
                "raw_code": "SZ300308",
                "name": "中际旭创",
                "rank": 1,
                "source": "ths",
                "fetched_at": "2026-12-11T14:00:00+08:00",
                "segment": "hot",
                "industry_tag": "hot_rank",
                "board_prefix": "CHINEXT",
            }
        ],
    }
    raw_bad_code["pool_id"] = compute_pool_id(raw_bad_code)
    bad_code_path = tmp_path / "noncanon_code.json"
    bad_code_path.write_text(json.dumps(raw_bad_code, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(PoolFetchError, match="非规范格式"):
        load_and_verify_pool(bad_code_path)


def test_runner_and_baostock_review_fixes_snapshot_parse_ratelimit_and_io(tmp_path: Path) -> None:
    """回归覆盖 PR #7 第 1、9、10、11 项：已复用快照丢失禁重抓、字段解析归数据失败、翻页限流不重试、DuckDB/errno 全局故障。"""
    db_path = tmp_path / "rev.duckdb"
    bars = _make_sample_bars("600000.SH")
    start_d, end_d = bars[0].trade_date, bars[-1].trade_date
    cal = tuple(b.trade_date for b in bars)

    # 第 1 项：已绑定的既有冻结快照（reused_snapshot=True）在库中缺失时，即使在线模式也绝不用原 ID 重抓
    with patch("aquant.runner.fetch_from_baostock") as m_bs:
        wres_missing_reused = run_batch_worker_item(
            db_path=db_path,
            symbol="600000.SH",
            start_date=start_d,
            end_date=end_d,
            strategy_arg="ma_cross",
            strategy_file=None,
            initial_cash=Decimal("100000.00"),
            slippage_ticks=1,
            bound_snapshot_id="original_cached_snapshot",
            reused_snapshot=True,
            offline=False,
        )
        assert m_bs.call_count == 0
    assert wres_missing_reused.status == "failed"
    assert wres_missing_reused.reason_code == "failed_data"

    # 对照：未提交的预分配 ID（reused_snapshot=False）在线允许采集并按该 ID 写入
    with patch(
        "aquant.runner.fetch_from_baostock",
        return_value=BaoStockFetchResult(
            SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10)),
            tuple(bars),
            cal,
            (),
        ),
    ):
        wres_prealloc = run_batch_worker_item(
            db_path=db_path,
            symbol="600000.SH",
            start_date=start_d,
            end_date=end_d,
            strategy_arg="ma_cross",
            strategy_file=None,
            initial_cash=Decimal("100000.00"),
            slippage_ticks=1,
            bound_snapshot_id="prealloc_snap_001",
            reused_snapshot=False,
            offline=False,
        )
    assert wres_prealloc.status == "success"
    assert wres_prealloc.snapshot_id == "prealloc_snap_001"

    # 第 9 项：query_trade_dates 返回非法日期 '2025-13-01' -> 立即 DataIntegrityError，0 重试
    class _FakeLogin:
        error_code = "0"
        error_msg = ""

    class _FakeCalBadDate:
        error_code = "0"
        error_msg = ""
        fields = ["calendar_date", "is_trading_day"]

        def __init__(self):
            self._idx = 0
            self._rows = [["2025-13-01", "1"]]

        def next(self):
            if self._idx < len(self._rows):
                self._cur = self._rows[self._idx]
                self._idx += 1
                return True
            return False

        def get_row_data(self):
            return self._cur

    class _FakeBasicOk:
        error_code = "0"
        error_msg = ""
        fields = ["code", "code_name", "ipoDate", "outDate", "type", "status"]

        def __init__(self):
            self._done = False

        def next(self):
            if not self._done:
                self._done = True
                return True
            return False

        def get_row_data(self):
            return ["sh.600000", "浦发银行", "1999-11-10", "", "1", "1"]

    with (
        patch("aquant.data.baostock_src.bs.login", return_value=_FakeLogin()) as m_login,
        patch("aquant.data.baostock_src.bs.logout"),
        patch("aquant.data.baostock_src.bs.query_stock_basic", return_value=_FakeBasicOk()),
        patch("aquant.data.baostock_src.bs.query_trade_dates", return_value=_FakeCalBadDate()),
        patch("aquant.data.baostock_src.time.sleep") as m_sleep,
    ):
        with pytest.raises(DataIntegrityError, match="calendar_date"):
            fetch_from_baostock("600000.SH", date(2025, 1, 1), date(2025, 1, 31))
        assert m_login.call_count == 1
        assert m_sleep.call_count == 0

    # 第 10 项：ResultData.next() 翻页后变为 429/请求频繁 -> 立即 SourceRateLimitError，0 重试
    class _FakePaginateRateLimit:
        error_code = "0"
        error_msg = ""
        fields = ["calendar_date", "is_trading_day"]

        def next(self):
            self.error_code = "429"
            self.error_msg = "请求频繁"
            return False

        def get_row_data(self):
            return []

    with (
        patch("aquant.data.baostock_src.bs.login", return_value=_FakeLogin()) as m_login2,
        patch("aquant.data.baostock_src.bs.logout"),
        patch("aquant.data.baostock_src.bs.query_stock_basic", return_value=_FakeBasicOk()),
        patch("aquant.data.baostock_src.bs.query_trade_dates", return_value=_FakePaginateRateLimit()),
        patch("aquant.data.baostock_src.time.sleep") as m_sleep2,
    ):
        with pytest.raises(SourceRateLimitError, match="429"):
            fetch_from_baostock("600000.SH", date(2025, 1, 1), date(2025, 1, 31))
        assert m_login2.call_count == 1
        assert m_sleep2.call_count == 0

    # 第 11 项：duckdb.IOException（不含 duckdb/disk/out of space 字样）与 errno.ENOSPC -> global_fatal
    with patch("aquant.runner.DataStore.has_snapshot", side_effect=duckdb.IOException("IO Error: Failed to write to file probe.data: No space left on device")):
        w_db_fatal = run_batch_worker_item(
            db_path=db_path,
            symbol="600000.SH",
            start_date=start_d,
            end_date=end_d,
            strategy_arg="ma_cross",
            strategy_file=None,
            initial_cash=Decimal("100000.00"),
            slippage_ticks=1,
            bound_snapshot_id="prealloc_snap_001",
            reused_snapshot=True,
            offline=True,
        )
    assert w_db_fatal.status == "global_fatal"
    assert w_db_fatal.reason_code == "global_fatal_db"

    with patch("aquant.runner.DataStore.has_snapshot", side_effect=OSError(errno.ENOSPC, "write failed")):
        w_os_fatal = run_batch_worker_item(
            db_path=db_path,
            symbol="600000.SH",
            start_date=start_d,
            end_date=end_d,
            strategy_arg="ma_cross",
            strategy_file=None,
            initial_cash=Decimal("100000.00"),
            slippage_ticks=1,
            bound_snapshot_id="prealloc_snap_001",
            reused_snapshot=True,
            offline=True,
        )
    assert w_os_fatal.status == "global_fatal"
    assert w_os_fatal.reason_code == "global_fatal_io"


def test_batch_review_fixes_retry_binding_replay_diff_cli_resume_and_lock_init(tmp_path: Path) -> None:
    """回归覆盖 PR #7 第 2、3、4、8 项：超时重试保原绑定、竞争初始化锁、replay 差异拒发布、CLI resume 拒冲突参数。"""
    db_path = tmp_path / "batch_rev.duckdb"
    bars = _make_sample_bars("600000.SH", trend="up_cross")
    start_d, end_d = bars[0].trade_date, bars[-1].trade_date
    cal = tuple(b.trade_date for b in bars)

    DataStore(db_path).write_snapshot(
        symbol="600000.SH",
        start_date=start_d,
        end_date=end_d,
        bars=bars,
        trading_calendar=cal,
        corp_actions=(),
        security_info=SecurityInfo("600000.SH", "浦发旧快照", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10)),
        primary_source="baostock",
        snapshot_id="bound_before_timeout",
    )

    pool_path = tmp_path / "pool_rev.json"
    _write_test_pool(
        pool_path,
        [PoolItem("600000.SH", "600000", "浦发银行", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1)],
    )

    # 第 2 项：首次超时留下 bound_before_timeout；随后库里新增不同内容的快照；--retry-failed 必须沿用原绑定
    def _timeout_worker(**kwargs):
        return WorkerItemResult(
            code=kwargs["symbol"],
            status="failed",
            reason_code="failed_timeout",
            reason_detail="timeout",
        )

    run_dir = tmp_path / "run_retry"
    s_to = run_batch(
        run_dir=run_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=start_d,
        end_date=end_d,
        request_interval=0.0,
        worker_runner=_timeout_worker,
    )
    assert s_to.exit_code == 3
    item_p = run_dir / "items" / "0001_600000_SH.json"
    assert json.loads(item_p.read_text(encoding="utf-8"))["bound_snapshot_id"] == "bound_before_timeout"

    # 插入更新的不同内容快照
    bars_newer = _make_sample_bars("600000.SH", start_price="12.00", trend="flat")
    DataStore(db_path).write_snapshot(
        symbol="600000.SH",
        start_date=start_d,
        end_date=end_d,
        bars=bars_newer,
        trading_calendar=tuple(b.trade_date for b in bars_newer),
        corp_actions=(),
        security_info=SecurityInfo("600000.SH", "浦发新快照", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10)),
        primary_source="baostock",
        snapshot_id="new_snapshot_inserted_later",
    )

    s_ok = run_batch(
        run_dir=run_dir,
        resume=True,
        retry_failed=True,
        offline=True,
        request_interval=0.0,
    )
    assert s_ok.exit_code == 0
    item_after = json.loads(item_p.read_text(encoding="utf-8"))
    assert item_after["snapshot_id"] == "bound_before_timeout"
    assert item_after["security_name"] == "浦发旧快照"

    # 第 8 项：CLI --resume 传入冲突参数必须返回退出码 2
    rc_bad_cli = cli_main(
        [
            "batch",
            "--resume",
            str(run_dir),
            "--pool",
            str(tmp_path / "does_not_exist.json"),
            "--strategy",
            "does_not_exist",
            "--start",
            "2099-01-01",
            "--cash",
            "1",
        ]
    )
    assert rc_bad_cli == 2

    # 第 4 项：replay 结果漂移时必须报错 BatchReplayError 且不覆盖原 summary.html / summary.csv
    orig_html_bytes = (run_dir / "summary.html").read_bytes()
    orig_csv_bytes = (run_dir / "summary.csv").read_bytes()

    def _drifted_replay_worker(**kwargs):
        res = run_batch_worker_item(
            db_path=kwargs["db_path"],
            symbol=kwargs["symbol"],
            start_date=kwargs["start_date"],
            end_date=kwargs["end_date"],
            strategy_arg=kwargs["strategy_arg"],
            strategy_file=kwargs["strategy_file"],
            initial_cash=kwargs["initial_cash"],
            slippage_ticks=kwargs["slippage_ticks"],
            bound_snapshot_id=kwargs["bound_snapshot_id"],
            reused_snapshot=True,
            offline=True,
        )
        return WorkerItemResult(**{**res.to_dict(), "net_return": 0.999999})

    with pytest.raises(BatchReplayError, match="不一致"):
        replay_batch(run_dir=run_dir, output_dir=None, worker_runner=_drifted_replay_worker)
    assert (run_dir / "summary.html").read_bytes() == orig_html_bytes
    assert (run_dir / "summary.csv").read_bytes() == orig_csv_bytes

    # 第 3 项：竞争启动同一 run-dir 时，已持锁的目录绝不能被另一进程覆盖 pool_frozen.json
    race_dir = tmp_path / "race_run"
    pool_a = tmp_path / "pool_a.json"
    pool_b = tmp_path / "pool_b.json"
    _write_test_pool(
        pool_a,
        [PoolItem("600000.SH", "600000", "浦发A", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1)],
    )
    _write_test_pool(
        pool_b,
        [PoolItem("600036.SH", "600036", "招行B", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1)],
    )

    # 启动子进程在持锁前先占住 race_dir/.batch.lock，验证并发进程 B 直接报退出码 2 且不写 pool_frozen.json
    race_dir.mkdir(parents=True, exist_ok=True)
    proc_holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "import time\n"
                "from pathlib import Path\n"
                "from aquant.batch import _exclusive_file_lock\n"
                f"p = Path(r'{race_dir / '.batch.lock'}')\n"
                "with _exclusive_file_lock(p):\n"
                "    time.sleep(5)\n"
            ),
        ]
    )
    try:
        # 等待子进程拿到 OS 锁
        deadline = time.monotonic() + 5.0
        locked_by_holder = False
        while time.monotonic() < deadline:
            assert proc_holder.poll() is None
            try:
                with _exclusive_file_lock(race_dir / ".batch.lock"):
                    pass
                time.sleep(0.05)
            except BatchLockError:
                locked_by_holder = True
                break
        assert locked_by_holder

        proc_b = subprocess.run(
            [
                sys.executable,
                "-m",
                "aquant",
                "--db",
                str(db_path),
                "batch",
                "--pool",
                str(pool_b),
                "--start",
                start_d.isoformat(),
                "--end",
                end_d.isoformat(),
                "--run-dir",
                str(race_dir),
            ],
            capture_output=True,
            text=True,
        )
        assert proc_b.returncode == 2
        assert not (race_dir / "pool_frozen.json").exists()
        assert not (race_dir / "manifest.json").exists()
    finally:
        proc_holder.kill()
        proc_holder.wait()

    # 释放锁后正常以 pool_a 初始化并跑通，再以 pool_b 尝试同目录也必须拒绝且不覆盖 pool_frozen.json
    s_a = run_batch(
        run_dir=race_dir,
        db_path=db_path,
        pool_path=pool_a,
        start_date=start_d,
        end_date=end_d,
        offline=True,
        request_interval=0.0,
    )
    assert s_a.exit_code == 0
    frozen_a_bytes = (race_dir / "pool_frozen.json").read_bytes()
    with pytest.raises(BatchConfigError):
        run_batch(
            run_dir=race_dir,
            db_path=db_path,
            pool_path=pool_b,
            start_date=start_d,
            end_date=end_d,
            offline=True,
        )
    assert (race_dir / "pool_frozen.json").read_bytes() == frozen_a_bytes


def _inproc_worker(**kwargs: Any) -> WorkerItemResult:
    return run_batch_worker_item(
        db_path=kwargs["db_path"],
        symbol=kwargs["symbol"],
        start_date=kwargs["start_date"],
        end_date=kwargs["end_date"],
        strategy_arg=kwargs["strategy_arg"],
        strategy_file=kwargs["strategy_file"],
        initial_cash=kwargs["initial_cash"],
        slippage_ticks=kwargs["slippage_ticks"],
        bound_snapshot_id=kwargs["bound_snapshot_id"],
        reused_snapshot=kwargs["reused_snapshot"],
        offline=kwargs["offline"],
        write_detail_reports=kwargs["write_detail_reports"],
        detail_output_dir=kwargs["detail_output_dir"],
        socket_timeout=kwargs.get("socket_timeout", 30.0),
    )


def test_round2_consecutive_resume_and_timeout_preserve_reused_snapshot_binding(tmp_path: Path) -> None:
    """复审第 1 项回归：失败/超时不得把 reused_snapshot 写回 False；连续恢复也不得重抓替换原绑定快照。"""
    db_path = tmp_path / "db.duckdb"
    store = DataStore(db_path)
    bars = _make_sample_bars("600000.SH", trend="up_cross")
    cal = [b.trade_date for b in bars]
    start_d, end_d = bars[0].trade_date, bars[-1].trade_date
    sec = SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10), None)
    orig_meta = store.write_snapshot(
        symbol="600000.SH",
        start_date=start_d,
        end_date=end_d,
        bars=bars,
        trading_calendar=cal,
        corp_actions=[],
        security_info=sec,
        primary_source="baostock",
        snapshot_id="original_cached_snapshot",
    )

    pool_path = tmp_path / "pool.json"
    _write_test_pool(
        pool_path,
        [PoolItem("600000.SH", "600000", "浦发银行", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1)],
    )

    # 场景 A：已绑定 original_cached_snapshot (reused_snapshot=True) 且首轮超时，随后库恢复到不含该快照状态，
    # 连续两次 --resume --retry-failed 在线运行都不得把 reused_snapshot 降级为 False，也不得调用 fetch_from_baostock。
    run_dir = tmp_path / "run_timeout_lost"

    def _timeout_worker(**kwargs):
        assert kwargs["bound_snapshot_id"] == orig_meta.snapshot_id
        assert kwargs["reused_snapshot"] is True
        return WorkerItemResult(
            code="600000.SH",
            status="failed",
            reason_code="failed_timeout",
            reason_detail="模拟子进程超时",
        )

    s1 = run_batch(
        run_dir=run_dir,
        db_path=db_path,
        pool_path=pool_path,
        start_date=start_d,
        end_date=end_d,
        worker_runner=_timeout_worker,
        request_interval=0.0,
    )
    assert s1.exit_code == 3
    item_json_path = run_dir / "items" / "0001_600000_SH.json"
    rec1 = json.loads(item_json_path.read_text(encoding="utf-8"))
    assert rec1["bound_snapshot_id"] == "original_cached_snapshot"
    assert rec1["reused_snapshot"] is True

    # 模拟数据库恢复到不含 original_cached_snapshot 的空库
    db_path.unlink()
    DataStore(db_path).recover_and_verify()

    with patch("aquant.runner.fetch_from_baostock") as mock_fetch:
        s2 = run_batch(
            run_dir=run_dir,
            resume=True,
            retry_failed=True,
            offline=False,
            worker_runner=_inproc_worker,
            request_interval=0.0,
        )
        assert s2.exit_code == 3
        assert mock_fetch.call_count == 0
        rec2 = json.loads(item_json_path.read_text(encoding="utf-8"))
        assert rec2["reason_code"] == "failed_data"
        assert rec2["bound_snapshot_id"] == "original_cached_snapshot"
        assert rec2["reused_snapshot"] is True

        # 第二次连续 --resume --retry-failed（在线）仍必须拒抓，不得写入新行情
        s3 = run_batch(
            run_dir=run_dir,
            resume=True,
            retry_failed=True,
            offline=False,
            worker_runner=_inproc_worker,
            request_interval=0.0,
        )
        assert s3.exit_code == 3
        assert mock_fetch.call_count == 0
        rec3 = json.loads(item_json_path.read_text(encoding="utf-8"))
        assert rec3["reason_code"] == "failed_data"
        assert rec3["reused_snapshot"] is True
        assert not DataStore(db_path).has_snapshot("original_cached_snapshot")


def test_round2_batch_single_read_freeze_against_concurrent_pool_replace(tmp_path: Path) -> None:
    """复审第 2 项回归：解析校验与冻结使用同一次读取的池字节，并发替换源文件不影响 frozen 与回测一致性。"""
    db_path = tmp_path / "db.duckdb"
    store = DataStore(db_path)
    bars_a = _make_sample_bars("600000.SH", trend="up_cross")
    bars_b = _make_sample_bars("600036.SH", trend="down_cross")
    cal = [b.trade_date for b in bars_a]
    start_d, end_d = bars_a[0].trade_date, bars_a[-1].trade_date
    store.write_snapshot(
        symbol="600000.SH",
        start_date=start_d,
        end_date=end_d,
        bars=bars_a,
        trading_calendar=cal,
        corp_actions=[],
        security_info=SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10), None),
        primary_source="baostock",
    )
    store.write_snapshot(
        symbol="600036.SH",
        start_date=start_d,
        end_date=end_d,
        bars=bars_b,
        trading_calendar=cal,
        corp_actions=[],
        security_info=SecurityInfo("600036.SH", "招商银行", "SH", "STOCK", "MAINBOARD", date(2002, 4, 9), None),
        primary_source="baostock",
    )

    pool_live = tmp_path / "live_pool.json"
    pool_b_tmp = tmp_path / "pool_b.json"
    pool_a = _write_test_pool(
        pool_live,
        [PoolItem("600000.SH", "600000", "浦发银行", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1)],
    )
    _write_test_pool(
        pool_b_tmp,
        [PoolItem("600036.SH", "600036", "招商银行", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1)],
    )
    pool_b_bytes = pool_b_tmp.read_bytes()

    orig_read_bytes = Path.read_bytes
    read_count = {"n": 0}

    def _race_read_bytes(self_path: Path) -> bytes:
        data = orig_read_bytes(self_path)
        if self_path.resolve() == pool_live.resolve():
            read_count["n"] += 1
            if read_count["n"] == 1:
                # 在首次读取后立即用新池原子替换源文件
                tmp_swap = pool_live.with_suffix(".swap")
                tmp_swap.write_bytes(pool_b_bytes)
                tmp_swap.replace(pool_live)
        return data

    run_dir = tmp_path / "run_race"
    with patch.object(Path, "read_bytes", _race_read_bytes):
        summary = run_batch(
            run_dir=run_dir,
            db_path=db_path,
            pool_path=pool_live,
            start_date=start_d,
            end_date=end_d,
            offline=True,
            request_interval=0.0,
        )

    assert read_count["n"] == 1
    assert summary.exit_code == 0
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    frozen = load_and_verify_pool(run_dir / "pool_frozen.json")
    assert manifest["pool_id"] == pool_a.pool_id
    assert frozen.pool_id == pool_a.pool_id
    assert [it.code for it in frozen.items] == ["600000.SH"]
    rep = replay_batch(run_dir=run_dir)
    assert rep.exit_code == 0


def test_round2_pool_publish_json_failure_restores_old_raw_and_cleans_first_publish(tmp_path: Path) -> None:
    """复审第 3 项回归：最终 JSON 发布失败时必须撤回已安装的新 raw 并恢复旧 raw 证据；首次发布失败也清理新 raw。"""
    def _make_ths_session(start_code: int) -> MagicMock:
        sess = MagicMock()
        rows = [
            {"code": f"{start_code + i:06d}", "name": f"测试股{i}", "order": i + 1}
            for i in range(100)
        ]
        resp = MagicMock(status_code=200)
        resp.json.return_value = {"status_code": 0, "data": {"stock_list": rows}}
        sess.request.return_value = resp
        return sess

    out_path = tmp_path / "ths.json"
    raw_dir = tmp_path / "ths_raw"

    # 1) 首次发布即在 tmp_out.replace(out) 失败：不得残留 ths.json 或 ths_raw
    orig_replace = Path.replace

    def _fail_json_replace(self_path: Path, target: Path) -> Path:
        if Path(target) == out_path and self_path.name.endswith(".tmp"):
            raise PermissionError("模拟最终 JSON replace 权限失败")
        return orig_replace(self_path, target)

    with patch.object(Path, "replace", _fail_json_replace):
        with pytest.raises(PermissionError):
            fetch_and_freeze_pool("ths", 100, out_path, session_factory=lambda: _make_ths_session(600000))
    assert not out_path.exists()
    assert not raw_dir.exists()

    # 2) 先正常生成 v1 池与 v1 raw
    v1_pool = fetch_and_freeze_pool("ths", 100, out_path, session_factory=lambda: _make_ths_session(600000))
    v1_json_bytes = out_path.read_bytes()
    v1_raw_bytes = (raw_dir / "ths_hot_day.json").read_bytes()

    # 3) 刷新 v2 时在 tmp_out.replace(out) 抛 PermissionError：必须恢复 v1 raw 且不遗留 .bak 目录
    with patch.object(Path, "replace", _fail_json_replace):
        with pytest.raises(PermissionError):
            fetch_and_freeze_pool("ths", 100, out_path, session_factory=lambda: _make_ths_session(600500))

    assert out_path.read_bytes() == v1_json_bytes
    assert (raw_dir / "ths_hot_day.json").read_bytes() == v1_raw_bytes
    assert not list(tmp_path.glob(".ths_raw.bak.*"))
    reloaded = load_and_verify_pool(out_path)
    assert reloaded.pool_id == v1_pool.pool_id
    assert hashlib.sha256((raw_dir / "ths_hot_day.json").read_bytes()).hexdigest() == (
        reloaded.raw_response_hashes["ths_hot_day.json"]
    )


def test_round2_duckdb_numeric_overflow_is_failed_data_and_batch_continues(tmp_path: Path) -> None:
    """复审第 4 项回归：个股数值越界（amount=1E99 / volume=2^63）归类 failed_data 并继续后续股票，不误停整批。"""
    db_path = tmp_path / "db.duckdb"
    bars_ok = _make_sample_bars("600036.SH", trend="up_cross")
    start_d, end_d = bars_ok[0].trade_date, bars_ok[-1].trade_date
    cal = [b.trade_date for b in bars_ok]

    pool_path = tmp_path / "pool_overflow.json"
    _write_test_pool(
        pool_path,
        [
            PoolItem("600000.SH", "600000", "浦发越界", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1),
            PoolItem("600001.SH", "600001", "邯郸越界", 2, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=2),
            PoolItem("600036.SH", "600036", "招商银行", 3, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=3),
        ],
    )

    def _mock_fetch(sym: str, s_date: date, e_date: date, socket_timeout: float = 30.0) -> BaoStockFetchResult:
        if sym == "600000.SH":
            bad_bars = _make_sample_bars(sym, trend="flat")
            b0 = bad_bars[0]
            bad_bars[0] = DailyBar(
                symbol=b0.symbol,
                trade_date=b0.trade_date,
                open=b0.open,
                high=b0.high,
                low=b0.low,
                close=b0.close,
                preclose=b0.preclose,
                volume=b0.volume,
                amount=Decimal("1E99"),
            )
            return BaoStockFetchResult(
                security_info=SecurityInfo(sym, "浦发越界", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10), None),
                bars=tuple(bad_bars),
                trading_calendar=tuple(cal),
                corp_actions=(),
            )
        if sym == "600001.SH":
            bad_bars = _make_sample_bars(sym, trend="flat")
            b0 = bad_bars[0]
            bad_bars[0] = DailyBar(
                symbol=b0.symbol,
                trade_date=b0.trade_date,
                open=b0.open,
                high=b0.high,
                low=b0.low,
                close=b0.close,
                preclose=b0.preclose,
                volume=9223372036854775808,
                amount=b0.amount,
            )
            return BaoStockFetchResult(
                security_info=SecurityInfo(sym, "邯郸越界", "SH", "STOCK", "MAINBOARD", date(1998, 1, 22), None),
                bars=tuple(bad_bars),
                trading_calendar=tuple(cal),
                corp_actions=(),
            )
        return BaoStockFetchResult(
            security_info=SecurityInfo(sym, "招商银行", "SH", "STOCK", "MAINBOARD", date(2002, 4, 9), None),
            bars=tuple(bars_ok),
            trading_calendar=tuple(cal),
            corp_actions=(),
        )

    run_dir = tmp_path / "run_overflow"
    with patch("aquant.runner.fetch_from_baostock", side_effect=_mock_fetch):
        summary = run_batch(
            run_dir=run_dir,
            db_path=db_path,
            pool_path=pool_path,
            start_date=start_d,
            end_date=end_d,
            offline=False,
            worker_runner=_inproc_worker,
            request_interval=0.0,
        )

    assert summary.exit_code == 3
    assert summary.success_count == 1
    assert summary.failed_count == 2
    assert summary.pending_count == 0
    r1 = json.loads((run_dir / "items" / "0001_600000_SH.json").read_text(encoding="utf-8"))
    r2 = json.loads((run_dir / "items" / "0002_600001_SH.json").read_text(encoding="utf-8"))
    r3 = json.loads((run_dir / "items" / "0003_600036_SH.json").read_text(encoding="utf-8"))
    assert r1["status"] == "failed" and r1["reason_code"] == "failed_data" and "amount" in r1["reason_detail"]
    assert r2["status"] == "failed" and r2["reason_code"] == "failed_data" and "volume" in r2["reason_detail"]
    assert r3["status"] == "success"

    # 同时验证绕过内存预检查时，DuckDB 原生 ConversionException 也会在事务回滚后转为 DataIntegrityError，库保持健康
    with patch("aquant.data.store._validate_decimal_field"):
        with pytest.raises(DataIntegrityError, match="ConversionException"):
            DataStore(db_path).write_snapshot(
                symbol="600000.SH",
                start_date=start_d,
                end_date=end_d,
                bars=_mock_fetch("600000.SH", start_d, end_d).bars,
                trading_calendar=cal,
                corp_actions=(),
                security_info=SecurityInfo("600000.SH", "浦发越界", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10), None),
                primary_source="baostock",
            )

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    finally:
        conn.close()


def test_round2_baostock_login_rate_limit_pauses_immediately_without_retry(tmp_path: Path) -> None:
    """复审第 5 项回归：bs.login 返回 429/too many requests 必须立即抛 SourceRateLimitError 并暂停整批，0 重试。"""
    login_resp = MagicMock(error_code="429", error_msg="too many requests")

    with (
        patch("aquant.data.baostock_src.bs.login", return_value=login_resp) as mock_login,
        patch("aquant.data.baostock_src.time.sleep") as mock_sleep,
    ):
        with pytest.raises(SourceRateLimitError, match="429"):
            fetch_from_baostock("600000.SH", date(2024, 1, 2), date(2024, 1, 31))
        assert mock_login.call_count == 1
        assert mock_sleep.call_count == 0

    pool_path = tmp_path / "pool_rl.json"
    _write_test_pool(
        pool_path,
        [
            PoolItem("600000.SH", "600000", "浦发银行", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1),
            PoolItem("600036.SH", "600036", "招商银行", 2, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=2),
        ],
    )
    run_dir = tmp_path / "run_login_rl"
    db_path = tmp_path / "db_rl.duckdb"
    with (
        patch("aquant.data.baostock_src.bs.login", return_value=login_resp) as mock_login,
        patch("aquant.data.baostock_src.time.sleep") as mock_sleep,
    ):
        summary = run_batch(
            run_dir=run_dir,
            db_path=db_path,
            pool_path=pool_path,
            start_date=date(2024, 1, 2),
            end_date=date(2024, 1, 31),
            offline=False,
            worker_runner=_inproc_worker,
            request_interval=0.0,
        )
        assert mock_login.call_count == 1
        assert mock_sleep.call_count == 0

    assert summary.exit_code == 4
    assert summary.pending_count == 2
    assert summary.failed_count == 0
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "paused"


def test_round3_unverified_snapshot_lock_pauses_and_blocks_refetch_with_uncommitted_control(tmp_path: Path) -> None:
    """复审第 3 轮回归：真实文件锁导致 has_snapshot 抛 duckdb.IOException 时保留绑定并暂停，且禁止重抓；对照已核明未提交可重试。"""
    import shutil

    bars_orig = _make_sample_bars("600000.SH", start_price="10.00", trend="up_cross")
    bars_alt = _make_sample_bars("600000.SH", start_price="20.00", trend="down_cross")
    cal = tuple(b.trade_date for b in bars_orig)
    start_d, end_d = bars_orig[0].trade_date, bars_orig[-1].trade_date
    sec = SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD", date(1999, 11, 10), None)

    pool_path = tmp_path / "pool_lock.json"
    _write_test_pool(
        pool_path,
        [PoolItem("600000.SH", "600000", "浦发银行", 1, "ths", "2026-12-11T14:00:00+08:00", "hot", "hot_rank", "MAINBOARD", source_rank=1)],
    )

    db_path = tmp_path / "lock_test.duckdb"
    run_dir = tmp_path / "run_lock"
    lock_holder_procs: list[subprocess.Popen[str]] = []

    def _commit_then_fail_and_lock_worker(**kwargs: Any) -> WorkerItemResult:
        # 1) 测试 worker 先真实提交预分配 ID 的行情
        bound_sid = kwargs["bound_snapshot_id"]
        assert bound_sid and kwargs["reused_snapshot"] is False
        DataStore(kwargs["db_path"]).write_snapshot(
            symbol="600000.SH",
            start_date=kwargs["start_date"],
            end_date=kwargs["end_date"],
            bars=bars_orig,
            trading_calendar=cal,
            corp_actions=[],
            security_info=sec,
            primary_source="baostock",
            snapshot_id=bound_sid,
            has_independent_calendar=True,
            has_corp_actions=True,
            has_security_status=True,
        )
        # 2) 启动外部子进程持有 DuckDB 写连接，使父进程随后调用 has_snapshot 时触发真实文件锁 duckdb.IOException
        ready_flag = tmp_path / "duckdb_locked.ready"
        proc = subprocess.Popen(
            [
                sys.executable,
                "-c",
                (
                    "import duckdb, time\n"
                    "from pathlib import Path\n"
                    f"conn = duckdb.connect(r'{kwargs['db_path']}', read_only=False)\n"
                    f"Path(r'{ready_flag}').write_text('locked', encoding='utf-8')\n"
                    "time.sleep(15)\n"
                ),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        lock_holder_procs.append(proc)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not ready_flag.exists():
            assert proc.poll() is None
            time.sleep(0.02)
        assert ready_flag.exists()
        # 3) 返回个股失败（不填 snapshot_id）
        return WorkerItemResult(
            code="600000.SH",
            status="failed",
            reason_code="failed_data",
            reason_detail="模拟提交后回测校验失败",
        )

    try:
        s_lock = run_batch(
            run_dir=run_dir,
            db_path=db_path,
            pool_path=pool_path,
            start_date=start_d,
            end_date=end_d,
            offline=False,
            request_interval=0.0,
            worker_runner=_commit_then_fail_and_lock_worker,
        )
    finally:
        for p in lock_holder_procs:
            if p.poll() is None:
                p.kill()
            p.wait()

    # 无法核验时必须按全局故障暂停（退出码 1），持久化待核验与禁止重抓标志并保留原绑定 ID
    assert s_lock.exit_code == 1
    assert s_lock.status == "global_fatal"
    assert s_lock.pending_count == 1
    manifest_lock = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest_lock["status"] == "global_fatal"

    item_path = run_dir / "items" / "0001_600000_SH.json"
    rec_locked = json.loads(item_path.read_text(encoding="utf-8"))
    orig_bound_id = rec_locked["bound_snapshot_id"]
    assert orig_bound_id
    assert rec_locked["status"] == "pending"
    assert rec_locked["reason_code"] == "pending_snapshot_verify"
    assert "待核验" in rec_locked["reason_detail"] and "禁止重抓" in rec_locked["reason_detail"]
    assert rec_locked["reused_snapshot"] is True
    assert rec_locked["snapshot_commit_unverified"] is True
    assert rec_locked["snapshot_id"] == ""
    assert DataStore(db_path).has_snapshot(orig_bound_id)

    # 复制两份独立场景验证恢复行为：
    # 场景 A：库中存在原 ID -> 恢复继续读取该原快照，不调用数据源且完成成功
    run_dir_keep = tmp_path / "run_lock_keep"
    shutil.copytree(run_dir, run_dir_keep)
    with patch("aquant.runner.fetch_from_baostock") as mock_fetch_a:
        s_keep = run_batch(
            run_dir=run_dir_keep,
            resume=True,
            retry_failed=True,
            offline=False,
            request_interval=0.0,
            worker_runner=_inproc_worker,
        )
        assert mock_fetch_a.call_count == 0
    assert s_keep.exit_code == 0
    rec_keep = json.loads((run_dir_keep / "items" / "0001_600000_SH.json").read_text(encoding="utf-8"))
    assert rec_keep["status"] == "success"
    assert rec_keep["snapshot_id"] == orig_bound_id
    assert rec_keep["reused_snapshot"] is True
    assert rec_keep["snapshot_commit_unverified"] is False

    # 场景 B：模拟数据库恢复到缺少该快照的版本 -> 即使在线 --resume --retry-failed 也必须保留错误且禁止重抓
    db_path.unlink()
    DataStore(db_path).recover_and_verify()
    assert not DataStore(db_path).has_snapshot(orig_bound_id)

    alt_fetch = BaoStockFetchResult(
        security_info=sec,
        bars=tuple(bars_alt),
        trading_calendar=cal,
        corp_actions=(),
    )
    with patch("aquant.runner.fetch_from_baostock", return_value=alt_fetch) as mock_fetch_b:
        s_missing = run_batch(
            run_dir=run_dir,
            resume=True,
            retry_failed=True,
            offline=False,
            request_interval=0.0,
            worker_runner=_inproc_worker,
        )
        assert mock_fetch_b.call_count == 0
    assert s_missing.exit_code == 3
    assert s_missing.failed_count == 1
    assert s_missing.success_count == 0
    rec_missing = json.loads(item_path.read_text(encoding="utf-8"))
    assert rec_missing["status"] == "failed"
    assert rec_missing["reason_code"] == "failed_data"
    assert rec_missing["bound_snapshot_id"] == orig_bound_id
    assert rec_missing["reused_snapshot"] is True
    assert not DataStore(db_path).has_snapshot(orig_bound_id)

    # 场景 C（对照）：已核明确实未提交的预分配 ID -> 保留 failed 与 reused_snapshot=False，--resume --retry-failed 可继续抓取
    db_ctrl = tmp_path / "ctrl.duckdb"
    run_ctrl = tmp_path / "run_ctrl"

    def _fail_without_commit(**kwargs: Any) -> WorkerItemResult:
        return WorkerItemResult(
            code="600000.SH",
            status="failed",
            reason_code="failed_network",
            reason_detail="模拟拉数前网络超时（未写入库）",
        )

    s_ctrl_1 = run_batch(
        run_dir=run_ctrl,
        db_path=db_ctrl,
        pool_path=pool_path,
        start_date=start_d,
        end_date=end_d,
        offline=False,
        request_interval=0.0,
        worker_runner=_fail_without_commit,
    )
    assert s_ctrl_1.exit_code == 3
    rec_ctrl_1 = json.loads((run_ctrl / "items" / "0001_600000_SH.json").read_text(encoding="utf-8"))
    ctrl_bound_id = rec_ctrl_1["bound_snapshot_id"]
    assert ctrl_bound_id
    assert rec_ctrl_1["status"] == "failed"
    assert rec_ctrl_1["reused_snapshot"] is False
    assert rec_ctrl_1["snapshot_commit_unverified"] is False
    assert rec_ctrl_1["snapshot_id"] == ""

    with patch("aquant.runner.fetch_from_baostock", return_value=alt_fetch) as mock_fetch_c:
        s_ctrl_2 = run_batch(
            run_dir=run_ctrl,
            resume=True,
            retry_failed=True,
            offline=False,
            request_interval=0.0,
            worker_runner=_inproc_worker,
        )
        assert mock_fetch_c.call_count == 1
    assert s_ctrl_2.exit_code == 0
    rec_ctrl_2 = json.loads((run_ctrl / "items" / "0001_600000_SH.json").read_text(encoding="utf-8"))
    assert rec_ctrl_2["snapshot_id"] == ctrl_bound_id
    assert DataStore(db_ctrl).has_snapshot(ctrl_bound_id)
