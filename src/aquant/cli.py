"""aquant 命令行入口（支持 demo / fetch / backtest / pool-fetch / batch）。"""

from __future__ import annotations

import argparse
from datetime import date, datetime
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
from typing import Optional, Sequence

from aquant.batch import (
    BatchConfigError,
    BatchLockError,
    BatchReplayError,
    replay_batch,
    run_batch,
)
from aquant.config import (
    AquantError,
    DEFAULT_DEMO_END,
    DEFAULT_DEMO_START,
    DEFAULT_DEMO_SYMBOL,
    DEFAULT_INITIAL_CASH,
    normalize_symbol,
)
from aquant.data.fetcher import fetch_and_freeze_snapshot, load_or_fetch_snapshot
from aquant.data.store import DataStore
from aquant.models import BacktestResult
from aquant.pools import DEFAULT_POOL_SEED, PoolFetchError, fetch_and_freeze_pool
from aquant.runner import resolve_strategy, run_batch_worker_item, run_single_backtest
from aquant.selection import (
    DEFAULT_VOL_THRESHOLD,
    DEFAULT_VOL_WINDOW,
    SelectionError,
    compare_lowvol20_runs,
    generate_issue9_deliverables,
    run_annual_lowvol20_selection,
)
from aquant.strategies import discover_strategies, get_strategy


def _parse_iso_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%Y-%m-%d").date()


def _print_summary(result: BacktestResult, html_path: Path, csv_paths: dict[str, Path]) -> None:
    m = result.metrics
    net_ret = f"{m['net_return'] * 100:.2f}%" if m["net_return"] is not None else "无可用值"
    mdd = f"{m['max_drawdown'] * 100:.2f}%" if m["max_drawdown"] is not None else "无可用值"
    sharpe = f"{m['sharpe_ratio']:.3f}" if m["sharpe_ratio"] is not None else "无可用值"
    win_rate = f"{m['win_rate'] * 100:.2f}%" if m["win_rate"] is not None else "无可用值"

    print("=" * 68)
    print(f"aquant 回测完成 | {result.config.symbol} | 策略: {result.strategy_name}")
    print(f"区间: {result.config.start_date} ~ {result.config.end_date} | 交易日: {m['trading_days']}")
    print(f"数据来源: {result.config.data_source} | 快照: {result.config.snapshot_id}")
    print(f"数据更新时间: {result.config.data_updated_at} | 截止日: {result.config.data_cutoff_date}")
    if result.config.degraded_warnings:
        for w in result.config.degraded_warnings:
            print(f"[警告] {w}")
    print("-" * 68)
    print(f"初始资金: {result.config.initial_cash} 元  ->  期末总净值: {result.final_equity} 元")
    print(f"期末现金: {result.final_cash} 元 | 持仓: {result.final_shares} 股 | 应收股利: {result.final_receivable_dividend} 元")
    print(f"净收益率: {net_ret} | 最大回撤: {mdd} | 夏普比率: {sharpe} | 胜率(扣费后): {win_rate}")
    print(
        f"成交: {m['trade_count']} 笔（买 {m['buy_count']} / 卖 {m['sell_count']}） | "
        f"拒单: {m['rejection_count']} 笔 | 总费用: {m['total_fees']} 元"
        f"（佣金 {m['total_commission']} / 过户 {m['total_transfer_fee']} / 印花税 {m['total_stamp_tax']}）"
    )
    print("-" * 68)
    print(f"离线 HTML 报告: {html_path.resolve()}")
    print(f"CSV 明细导出: {csv_paths['trades'].resolve()}")
    print("=" * 68)


def build_parser() -> argparse.ArgumentParser:
    available_strategies = discover_strategies()

    parser = argparse.ArgumentParser(
        prog="aquant",
        description="aquant v0.2 — A股本地免费量化策略研究与回测工具",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="本地 DuckDB 文件路径（默认 data/aquant.duckdb；--resume/--replay 自动读取原批次路径）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # 1) demo
    p_demo = sub.add_parser(
        "demo",
        help="一键运行 v0.1 默认示例（600000.SH, 2023-11-01~2024-03-29, MA5/MA20 均线交叉）",
    )
    p_demo.add_argument("--offline", action="store_true", help="离线模式：仅使用已有本地快照重跑")
    p_demo.add_argument("--refresh", action="store_true", help="强制联网重新拉取并冻结新快照")
    p_demo.add_argument("--snapshot-id", default=None, help="指定冻结快照 ID 精确复现")
    p_demo.add_argument("--cash", default=str(DEFAULT_INITIAL_CASH), help="初始资金（默认 100000.00）")
    p_demo.add_argument("--slippage-ticks", type=int, default=1, help="滑点档位（默认 1 档=0.01 元）")
    p_demo.add_argument("--output-dir", default="reports", help="报告输出目录（默认 reports）")

    # 2) fetch
    p_fetch = sub.add_parser("fetch", help="拉取单只沪深主板 A 股历史日线并冻结本地 DuckDB 快照")
    p_fetch.add_argument("--symbol", required=True, help="股票代码，如 600000.SH 或 000001.SZ")
    p_fetch.add_argument("--start", required=True, help="开始日期 YYYY-MM-DD")
    p_fetch.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    p_fetch.add_argument("--no-fallback", action="store_true", help="主源失败时不启用腾讯原始日线备用")

    # 3) backtest
    p_bt = sub.add_parser("backtest", help="对指定沪深主板股票与策略运行本地回测并生成 HTML 报告")
    p_bt.add_argument("--symbol", required=True, help="股票代码，如 600000.SH 或 000001.SZ")
    p_bt.add_argument("--start", required=True, help="开始日期 YYYY-MM-DD")
    p_bt.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    p_bt.add_argument(
        "--strategy",
        default=None,
        help=(
            f"策略名称（已自动发现: {', '.join(available_strategies)}；默认 ma_cross），"
            "也可直接传入单个策略 .py 文件路径"
        ),
    )
    p_bt.add_argument(
        "--strategy-file",
        default=None,
        help="直接指定单个本地策略 .py 文件路径（新增单文件策略无需修改包内任何文件）",
    )
    p_bt.add_argument(
        "--selection-file",
        default=None,
        help="冻结选股名单 selection.json 路径（供 annual_lowvol20_ma_cross_v1 使用）",
    )
    p_bt.add_argument("--cash", default=str(DEFAULT_INITIAL_CASH), help="初始资金（默认 100000.00）")
    p_bt.add_argument("--slippage-ticks", type=int, default=1, help="滑点档位（默认 1 档=0.01 元）")
    p_bt.add_argument("--snapshot-id", default=None, help="指定本地快照 ID")
    p_bt.add_argument("--offline", action="store_true", help="离线模式：仅读本地快照")
    p_bt.add_argument("--refresh", action="store_true", help="强制联网刷新快照")
    p_bt.add_argument("--output-dir", default="reports", help="报告输出目录（默认 reports）")

    # 4) pool-fetch
    p_pool = sub.add_parser(
        "pool-fetch",
        help="显式拉取并冻结股票池 JSON（同花顺 Top100 / 东财人气 Top100 / 热门100+随机科技900 / 沪深300历史成分）",
    )
    p_pool.add_argument(
        "--source",
        default="hot100_tech900",
        choices=["ths", "eastmoney", "hot100_tech900", "hs300"],
        help="股票池来源：ths / eastmoney / hot100_tech900（默认）/ hs300（指定历史日期沪深300成分）",
    )
    p_pool.add_argument(
        "--limit",
        type=int,
        default=None,
        help="请求标的数（ths/eastmoney 默认 100，hs300 默认 300，hot100_tech900 默认 1000）",
    )
    p_pool.add_argument(
        "--hot-source",
        default="ths",
        choices=["ths", "eastmoney"],
        help="hot100_tech900 组合池中热门 100 的来源（默认 ths）",
    )
    p_pool.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_POOL_SEED,
        help=f"hot100_tech900 随机科技股固定种子（默认 {DEFAULT_POOL_SEED}）",
    )
    p_pool.add_argument(
        "--as-of",
        default=None,
        help="历史成分股查询基准日 YYYY-MM-DD（--source hs300 时必填，如 2025-12-31）",
    )
    p_pool.add_argument("--output", required=True, help="冻结池输出 JSON 路径")

    # 5) batch
    p_batch = sub.add_parser(
        "batch",
        help="对冻结股票池执行批量串行回测、断点续跑与离线汇总报告",
    )
    p_batch.add_argument("--pool", default=None, help="冻结股票池 JSON 文件路径")
    p_batch.add_argument("--start", default=None, help="开始日期 YYYY-MM-DD")
    p_batch.add_argument("--end", default=None, help="结束日期 YYYY-MM-DD")
    p_batch.add_argument(
        "--strategy",
        default=None,
        help=f"策略名称（已自动发现: {', '.join(available_strategies)}；默认 ma_cross）或 .py 路径",
    )
    p_batch.add_argument("--strategy-file", default=None, help="单文件策略 .py 路径")
    p_batch.add_argument("--selection-file", default=None, help="冻结选股名单 selection.json 路径")
    p_batch.add_argument("--cash", default=None, help=f"每只独立初始资金（默认 {DEFAULT_INITIAL_CASH}）")
    p_batch.add_argument("--slippage-ticks", type=int, default=None, help="滑点档位（默认 1）")
    p_batch.add_argument("--run-dir", default=None, help="运行工作目录（保存 manifest/checkpoints/汇总）")
    p_batch.add_argument("--resume", default=None, help="从指定运行目录断点续跑")
    p_batch.add_argument("--retry-failed", action="store_true", help="续跑时重试先前 failed 的标的")
    p_batch.add_argument("--replay", default=None, help="对已完成运行目录执行离线真实重算")
    p_batch.add_argument("--output-dir", default=None, help="--replay 汇总报告输出目录")
    p_batch.add_argument("--offline", action="store_true", help="离线模式：仅读本地快照")
    p_batch.add_argument("--refresh", action="store_true", help="强制联网重拉快照")
    p_batch.add_argument("--timeout-seconds", type=float, default=120.0, help="单只子进程超时秒数（默认 120）")
    p_batch.add_argument("--request-interval", type=float, default=0.5, help="在线抓取请求最小间隔秒数（默认 0.5）")
    p_batch.add_argument("--socket-timeout", type=float, default=30.0, help="单次网络 socket 超时秒数（默认 30）")
    p_batch.add_argument("--save-detail-reports", action="store_true", help="可选输出单股详情 HTML/CSV（默认关闭）")

    # 6) _batch-worker (internal)
    p_worker = sub.add_parser("_batch-worker", help=argparse.SUPPRESS)
    p_worker.add_argument("--symbol", required=True)
    p_worker.add_argument("--start", required=True)
    p_worker.add_argument("--end", required=True)
    p_worker.add_argument("--strategy", default=None)
    p_worker.add_argument("--strategy-file", default=None)
    p_worker.add_argument("--selection-file", default=None)
    p_worker.add_argument("--cash", default=str(DEFAULT_INITIAL_CASH))
    p_worker.add_argument("--slippage-ticks", type=int, default=1)
    p_worker.add_argument("--snapshot-id", default=None)
    p_worker.add_argument("--reused-snapshot", action="store_true")
    p_worker.add_argument("--offline", action="store_true")
    p_worker.add_argument("--write-detail-reports", action="store_true")
    p_worker.add_argument("--detail-output-dir", default=None)
    p_worker.add_argument("--result-file", required=True)
    p_worker.add_argument("--socket-timeout", type=float, default=30.0)

    # 7) select
    p_sel = sub.add_parser(
        "select",
        help="在回测起点前按盘前 20 日日收益波动率 <= 3%% 冻结选股名单（annual_lowvol20_ma_cross_v1）",
    )
    p_sel.add_argument("--pool", required=True, help="待筛选冻结股票池 JSON 路径")
    p_sel.add_argument("--start", required=True, help="回测开始日期 YYYY-MM-DD（选股截止于其前最后一个交易日）")
    p_sel.add_argument("--cutoff", default=None, help="可选，须为回测开始前最后一个交易日 YYYY-MM-DD")
    p_sel.add_argument("--vol-window", type=int, default=DEFAULT_VOL_WINDOW, help="波动率窗口交易日数（默认 20）")
    p_sel.add_argument("--vol-threshold", type=float, default=DEFAULT_VOL_THRESHOLD, help="日收益样本标准差上限（默认 0.03）")
    p_sel.add_argument("--output-dir", required=True, help="选股结果输出目录（写入 selection.json/csv 与 pool_selected.json）")
    p_sel.add_argument("--offline", action="store_true", help="离线模式：仅读取 DuckDB 已有快照")
    p_sel.add_argument("--prefetch-end", default=None, help="可选将快照覆盖延伸至回测末日 YYYY-MM-DD（供后续离线批量复用）")
    p_sel.add_argument("--request-interval", type=float, default=0.05, help="在线抓取请求间隔秒数（默认 0.05）")
    p_sel.add_argument("--socket-timeout", type=float, default=30.0, help="单次网络 socket 超时秒数（默认 30）")

    # 8) compare-lowvol20
    p_cmp = sub.add_parser(
        "compare-lowvol20",
        help="对比 ma_cross 基线与 annual_lowvol20_ma_cross_v1 批量回测并校验入选股逐笔一致性",
    )
    p_cmp.add_argument("--baseline-run", required=True, help="ma_cross 基线运行目录")
    p_cmp.add_argument("--lowvol-run", required=True, help="annual_lowvol20_ma_cross_v1 运行目录")
    p_cmp.add_argument("--selection", required=True, help="冻结选股名单 selection.json 路径")
    p_cmp.add_argument("--output-dir", required=True, help="对比报告输出目录（写入 HTML / CSV / Markdown / JSON）")

    # 9) deliver-lowvol20
    p_dlv = sub.add_parser(
        "deliver-lowvol20",
        help="汇总 2025 复现与 2026 沪深 300 样本外验收结果，生成完整可交付 HTML + CSV 报表套件",
    )
    p_dlv.add_argument("--base-2025", required=True, help="2025 ma_cross 基线运行目录")
    p_dlv.add_argument("--lowvol-2025", required=True, help="2025 annual_lowvol20_ma_cross_v1 运行目录")
    p_dlv.add_argument("--sel-2025", required=True, help="2025 冻结选股名单 selection.json")
    p_dlv.add_argument("--base-2026", required=True, help="2026 沪深300 ma_cross 基线运行目录")
    p_dlv.add_argument("--lowvol-2026", required=True, help="2026 沪深300 annual_lowvol20_ma_cross_v1 运行目录")
    p_dlv.add_argument("--sel-2026", required=True, help="2026 沪深300 冻结选股名单 selection.json")
    p_dlv.add_argument("--original-scan-2025", help="附上 Issue #11 提供的 649 条原始跳过及失败记录 CSV")
    p_dlv.add_argument("--output-dir", required=True, help="交付报表输出目录")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    effective_db = args.db or "data/aquant.duckdb"

    try:
        if args.command == "demo":
            store = DataStore(effective_db)
            sym = DEFAULT_DEMO_SYMBOL
            bundle = load_or_fetch_snapshot(
                store=store,
                symbol=sym,
                start_date=DEFAULT_DEMO_START,
                end_date=DEFAULT_DEMO_END,
                snapshot_id=args.snapshot_id,
                offline=args.offline,
                refresh=args.refresh,
                require_valid=True,
            )
            result, html_path, csv_paths = run_single_backtest(
                bundle=bundle,
                symbol=sym,
                start_date=DEFAULT_DEMO_START,
                end_date=DEFAULT_DEMO_END,
                strategy=get_strategy("ma_cross"),
                initial_cash=Decimal(str(args.cash)),
                slippage_ticks=args.slippage_ticks,
                output_dir=Path(args.output_dir),
                report_name="demo_600000_SH_ma_cross",
                write_reports=True,
            )
            assert html_path is not None
            _print_summary(result, html_path, csv_paths)
            return 0

        if args.command == "fetch":
            store = DataStore(effective_db)
            sym = normalize_symbol(args.symbol)
            start_d = _parse_iso_date(args.start)
            end_d = _parse_iso_date(args.end)
            bundle = fetch_and_freeze_snapshot(
                store=store,
                symbol=sym,
                start_date=start_d,
                end_date=end_d,
                allow_tencent_fallback=not args.no_fallback,
            )
            m = bundle.metadata
            print(
                f"已冻结本地快照: {m.snapshot_id} | {m.symbol} | "
                f"{len(bundle.bars)} 条日线 | 来源: {m.primary_source} | 状态: {m.status} | 截止日: {m.cutoff_date}"
            )
            for w in m.degraded_notes:
                print(f"[警告] {w}")
            return 0

        if args.command == "backtest":
            store = DataStore(effective_db)
            sym = normalize_symbol(args.symbol)
            start_d = _parse_iso_date(args.start)
            end_d = _parse_iso_date(args.end)
            strategy = resolve_strategy(
                args.strategy,
                strategy_file=args.strategy_file,
                strategy_kwargs={"selection_file": args.selection_file} if args.selection_file else None,
            )
            strategy.validate_backtest(sym, start_d)
            bundle = load_or_fetch_snapshot(
                store=store,
                symbol=sym,
                start_date=start_d,
                end_date=end_d,
                snapshot_id=args.snapshot_id,
                offline=args.offline,
                refresh=args.refresh,
                require_valid=True,
            )
            result, html_path, csv_paths = run_single_backtest(
                bundle=bundle,
                symbol=sym,
                start_date=start_d,
                end_date=end_d,
                strategy=strategy,
                initial_cash=Decimal(str(args.cash)),
                slippage_ticks=args.slippage_ticks,
                output_dir=Path(args.output_dir),
                write_reports=True,
            )
            assert html_path is not None
            _print_summary(result, html_path, csv_paths)
            return 0

        if args.command == "pool-fetch":
            if args.source == "hot100_tech900":
                default_limit = 1000
            elif args.source == "hs300":
                default_limit = 300
            else:
                default_limit = 100
            limit = default_limit if args.limit is None else int(args.limit)
            pool = fetch_and_freeze_pool(
                source=args.source,
                limit=limit,
                output_path=args.output,
                hot_source=args.hot_source,
                seed=args.seed,
                as_of=args.as_of,
            )
            mb_cnt = sum(1 for it in pool.items if it.board_prefix == "MAINBOARD")
            print(
                f"已冻结股票池: {args.output} | pool_id={pool.pool_id[:12]}... | "
                f"来源={pool.source} ({pool.rank_type}) | 总数={pool.actual_count} | "
                f"初筛主板={mb_cnt} / 非主板={pool.actual_count - mb_cnt} | "
                f"抓取日期(上海)={pool.fetched_date_shanghai}"
            )
            return 0

        if args.command == "batch":
            if args.resume and args.replay:
                raise BatchConfigError("--resume 与 --replay 不能同时传入。")

            if args.replay:
                if any(
                    x is not None
                    for x in (
                        args.pool,
                        args.start,
                        args.end,
                        args.strategy,
                        args.strategy_file,
                        args.selection_file,
                        args.cash,
                        args.slippage_ticks,
                        args.run_dir,
                    )
                ):
                    raise BatchConfigError("--replay 不允许同时传入冲突的 --pool / --start / --end / --strategy / --selection-file / --cash / --slippage-ticks 参数。")
                if args.db is not None:
                    # 校验传入的 --db 是否与原批次一致
                    m_path = Path(args.replay).resolve() / "manifest.json"
                    if m_path.exists():
                        rec_db = Path(json.loads(m_path.read_text(encoding="utf-8"))["db_path"]).resolve()
                        if Path(args.db).resolve() != rec_db:
                            raise BatchConfigError(
                                f"--replay 传入的 --db ({Path(args.db).resolve()}) 与原批次 ({rec_db}) 不一致。"
                            )
                summary = replay_batch(run_dir=args.replay, output_dir=args.output_dir)
                print(
                    f"离线复现完成: status={summary.status} | total={summary.total_count} | "
                    f"success={summary.success_count} skipped={summary.skipped_count} failed={summary.failed_count} | "
                    f"HTML={summary.html_path}"
                )
                return summary.exit_code

            if args.resume:
                if args.run_dir is not None and Path(args.run_dir).resolve() != Path(args.resume).resolve():
                    raise BatchConfigError("--resume 与 --run-dir 指向不同目录。")
                if any(
                    x is not None
                    for x in (
                        args.pool,
                        args.start,
                        args.end,
                        args.strategy,
                        args.strategy_file,
                        args.selection_file,
                        args.cash,
                        args.slippage_ticks,
                    )
                ):
                    raise BatchConfigError(
                        "--resume 不允许同时传入与原批次冲突的新 --pool / --start / --end / --strategy / --strategy-file / --selection-file / --cash / --slippage-ticks 参数。"
                    )
                summary = run_batch(
                    run_dir=args.resume,
                    db_path=args.db,
                    offline=args.offline,
                    refresh=args.refresh,
                    resume=True,
                    retry_failed=args.retry_failed,
                    timeout_seconds=args.timeout_seconds,
                    request_interval=args.request_interval,
                    write_detail_reports=args.save_detail_reports,
                    socket_timeout=args.socket_timeout,
                    selection_file=args.selection_file,
                )
            else:
                if not args.pool or not args.start or not args.end:
                    raise BatchConfigError("初次运行 batch 必须提供 --pool、--start 与 --end。")
                rdir = args.run_dir or f"runs/batch_{Path(args.pool).stem}_{args.start}_{args.end}"
                summary = run_batch(
                    run_dir=rdir,
                    db_path=effective_db,
                    pool_path=args.pool,
                    start_date=_parse_iso_date(args.start),
                    end_date=_parse_iso_date(args.end),
                    strategy_arg=args.strategy,
                    strategy_file=args.strategy_file,
                    initial_cash=Decimal(str(args.cash)) if args.cash is not None else None,
                    slippage_ticks=args.slippage_ticks,
                    offline=args.offline,
                    refresh=args.refresh,
                    resume=False,
                    retry_failed=args.retry_failed,
                    timeout_seconds=args.timeout_seconds,
                    request_interval=args.request_interval,
                    write_detail_reports=args.save_detail_reports,
                    socket_timeout=args.socket_timeout,
                    selection_file=args.selection_file,
                )

            print(
                f"批量回测结束 (exit={summary.exit_code}, status={summary.status}) | "
                f"total={summary.total_count} | success={summary.success_count} | "
                f"skipped={summary.skipped_count} | failed={summary.failed_count} | "
                f"pending={summary.pending_count}\n"
                f"汇总 HTML: {summary.html_path}\n"
                f"汇总 CSV:  {summary.csv_path}"
            )
            return summary.exit_code

        if args.command == "_batch-worker":
            wres = run_batch_worker_item(
                db_path=effective_db,
                symbol=args.symbol,
                start_date=_parse_iso_date(args.start),
                end_date=_parse_iso_date(args.end),
                strategy_arg=args.strategy,
                strategy_file=args.strategy_file,
                initial_cash=Decimal(str(args.cash)),
                slippage_ticks=args.slippage_ticks,
                bound_snapshot_id=args.snapshot_id,
                reused_snapshot=args.reused_snapshot,
                offline=args.offline,
                write_detail_reports=args.write_detail_reports,
                detail_output_dir=Path(args.detail_output_dir) if args.detail_output_dir else None,
                socket_timeout=args.socket_timeout,
                selection_file=args.selection_file,
            )
            out_p = Path(args.result_file)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            tmp_p = out_p.with_suffix(out_p.suffix + f".{os.getpid()}.tmp")
            tmp_p.write_text(json.dumps(wres.to_dict(), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp_p, out_p)
            return 0

        if args.command == "select":
            res = run_annual_lowvol20_selection(
                pool_path=args.pool,
                backtest_start=_parse_iso_date(args.start),
                output_dir=args.output_dir,
                db_path=effective_db,
                cutoff_date=_parse_iso_date(args.cutoff) if args.cutoff else None,
                vol_window=args.vol_window,
                vol_threshold=args.vol_threshold,
                offline=args.offline,
                request_interval=args.request_interval,
                socket_timeout=args.socket_timeout,
                prefetch_end=_parse_iso_date(args.prefetch_end) if args.prefetch_end else None,
            )
            print(
                f"盘前选股完成 | cutoff={res['cutoff_date']} | 总数={res['pool_total']} | "
                f"入选={res['selected_count']} | SHA-256={res['selected_codes_sha256']}\n"
                f"原因分布: {json.dumps(res['reason_counts'], ensure_ascii=False)}\n"
                f"冻结选股文件: {res['selection_json_path']}"
            )
            if res.get("prefetch_errors"):
                print("回测预取异常（选股按历史窗口计算）", json.dumps(res["prefetch_errors"], ensure_ascii=False))
            return 0

        if args.command == "compare-lowvol20":
            res = compare_lowvol20_runs(
                baseline_run_dir=args.baseline_run,
                lowvol_run_dir=args.lowvol_run,
                selection_path=args.selection,
                output_dir=args.output_dir,
            )
            identity = "入选股逐笔一致" if res["selected_identity_verified"] else "无入选可比样本"
            coverage = res["coverage_ratio"]
            coverage_text = f"{coverage:.2%}" if coverage is not None else "无可比样本"
            print(
                f"对比验收完成（{identity}）| 可比={res['comparable_count']} | "
                f"覆盖率={coverage_text}\n"
                f"HTML 报告:     {res['comparison_html']}\n"
                f"逐股对比 CSV:  {res['per_stock_comparison_csv']}\n"
                f"选股名单 CSV:  {res['selection_list_csv']}\n"
                f"分组汇总 CSV:  {res['group_summary_csv']}\n"
                f"Markdown 报告: {res['comparison_md']}\n"
                f"JSON 报告:     {res['comparison_json']}"
            )
            return 0

        if args.command == "deliver-lowvol20":
            res = generate_issue9_deliverables(
                base_2025_dir=args.base_2025,
                low_2025_dir=args.lowvol_2025,
                sel_2025_path=args.sel_2025,
                base_2026_dir=args.base_2026,
                low_2026_dir=args.lowvol_2026,
                sel_2026_path=args.sel_2026,
                original_scan_2025=args.original_scan_2025,
                output_dir=args.output_dir,
            )
            print(f"已生成两期低波动策略验收报表: {res['index_html']}")
            return 0

        parser.error(f"未知命令: {args.command}")
        return 2
    except (BatchConfigError, BatchLockError) as exc:
        print(f"[参数/配置错误] {exc}", file=sys.stderr)
        return 2
    except (PoolFetchError, BatchReplayError, SelectionError, AquantError, FileNotFoundError, KeyError, ValueError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
