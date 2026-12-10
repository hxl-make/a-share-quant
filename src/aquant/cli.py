"""aquant 命令行入口（支持 demo / fetch / backtest 三个子命令）。"""

from __future__ import annotations

import argparse
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import sys
from typing import Optional, Sequence

from aquant.config import (
    AquantError,
    DEFAULT_DEMO_END,
    DEFAULT_DEMO_START,
    DEFAULT_DEMO_SYMBOL,
    DEFAULT_INITIAL_CASH,
    normalize_symbol,
)
from aquant.data.fetcher import fetch_and_freeze_snapshot, load_or_fetch_snapshot
from aquant.data.store import DataStore, SnapshotBundle, validate_snapshot_for_backtest
from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import BacktestConfig, BacktestResult
from aquant.report.html import export_csvs, generate_html_report
from aquant.strategies import (
    Strategy,
    discover_strategies,
    get_strategy,
    list_strategies,
    load_strategy_from_file,
)


def _parse_iso_date(text: str) -> date:
    return datetime.strptime(text.strip(), "%Y-%m-%d").date()


def _filter_bundle_window(
    bundle: SnapshotBundle,
    start_date: date,
    end_date: date,
) -> tuple[list, list, list]:
    bars = [b for b in bundle.bars if start_date <= b.trade_date <= end_date]
    cal = [d for d in bundle.trading_calendar if start_date <= d <= end_date]
    acts = [a for a in bundle.corp_actions if start_date <= a.ex_date <= end_date]
    return bars, cal, acts


def _resolve_strategy(
    strategy_arg: Optional[str],
    strategy_file: Optional[str] = None,
) -> Strategy:
    """按注册名称或单文件路径解析策略实例（支持自动发现与 --strategy-file）。"""
    discover_strategies()
    if strategy_file:
        return load_strategy_from_file(strategy_file, strategy_name=strategy_arg)

    if strategy_arg:
        candidate_path = Path(strategy_arg)
        if strategy_arg.lower().endswith(".py") or (candidate_path.exists() and candidate_path.is_file()):
            return load_strategy_from_file(candidate_path)
        return get_strategy(strategy_arg)

    return get_strategy("ma_cross")


def _run_and_report(
    bundle: SnapshotBundle,
    symbol: str,
    start_date: date,
    end_date: date,
    strategy: Strategy,
    initial_cash: Decimal,
    slippage_ticks: int,
    output_dir: Path,
    report_name: Optional[str] = None,
) -> tuple[BacktestResult, Path, dict[str, Path]]:
    # demo 与 backtest 共用入口：强制核对标的、日期覆盖、事件/状态/独立日历完整性，禁止降级源出具正式盈亏
    validate_snapshot_for_backtest(bundle, symbol=symbol, start_date=start_date, end_date=end_date)

    bars, cal, acts = _filter_bundle_window(bundle, start_date, end_date)
    meta = bundle.metadata

    config = BacktestConfig(
        symbol=symbol,
        start_date=start_date,
        end_date=end_date,
        initial_cash=initial_cash,
        slippage_ticks=slippage_ticks,
        snapshot_id=meta.snapshot_id,
        data_source=meta.primary_source,
        data_updated_at=meta.created_at,
        data_cutoff_date=meta.cutoff_date,
        degraded_warnings=meta.degraded_notes,
    )
    result = DailyLedgerEngine().run(
        config=config,
        strategy=strategy,
        bars=bars,
        corp_actions=acts,
        security_info=bundle.security_info,
        trading_calendar=cal,
    )

    stem = (
        report_name
        or f"{symbol.replace('.', '_')}_{strategy.name}_{start_date.strftime('%Y%m%d')}_{end_date.strftime('%Y%m%d')}"
    )
    html_path = generate_html_report(
        result=result,
        output_path=output_dir / f"{stem}.html",
        security_name=bundle.security_info.name if bundle.security_info else "",
    )
    csv_paths = export_csvs(result=result, output_dir=output_dir, prefix=stem)
    return result, html_path, csv_paths


def _print_summary(result: BacktestResult, html_path: Path, csv_paths: dict[str, Path]) -> None:
    m = result.metrics
    net_ret = f"{m['net_return'] * 100:.2f}%" if m["net_return"] is not None else "无可用值"
    mdd = f"{m['max_drawdown'] * 100:.2f}%" if m["max_drawdown"] is not None else "无可用值"
    sharpe = f"{m['sharpe_ratio']:.3f}" if m["sharpe_ratio"] is not None else "无可用值"
    win_rate = f"{m['win_rate'] * 100:.2f}%" if m["win_rate"] is not None else "无可用值"

    print("=" * 68)
    print(f"aquant v0.1 回测完成 | {result.config.symbol} | 策略: {result.strategy_name}")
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
    # 建立 CLI 参数前自动发现本地策略模块
    available_strategies = discover_strategies()

    parser = argparse.ArgumentParser(
        prog="aquant",
        description="aquant v0.1 — A股本地免费量化策略研究与回测工具",
    )
    parser.add_argument(
        "--db",
        default="data/aquant.duckdb",
        help="本地 DuckDB 文件路径（默认 data/aquant.duckdb）",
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
    p_bt.add_argument("--cash", default=str(DEFAULT_INITIAL_CASH), help="初始资金（默认 100000.00）")
    p_bt.add_argument("--slippage-ticks", type=int, default=1, help="滑点档位（默认 1 档=0.01 元）")
    p_bt.add_argument("--snapshot-id", default=None, help="指定本地快照 ID")
    p_bt.add_argument("--offline", action="store_true", help="离线模式：仅读本地快照")
    p_bt.add_argument("--refresh", action="store_true", help="强制联网刷新快照")
    p_bt.add_argument("--output-dir", default="reports", help="报告输出目录（默认 reports）")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    parser = build_parser()
    args = parser.parse_args(argv)
    store = DataStore(args.db)

    try:
        if args.command == "demo":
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
            result, html_path, csv_paths = _run_and_report(
                bundle=bundle,
                symbol=sym,
                start_date=DEFAULT_DEMO_START,
                end_date=DEFAULT_DEMO_END,
                strategy=get_strategy("ma_cross"),
                initial_cash=Decimal(str(args.cash)),
                slippage_ticks=args.slippage_ticks,
                output_dir=Path(args.output_dir),
                report_name="demo_600000_SH_ma_cross",
            )
            _print_summary(result, html_path, csv_paths)
            return 0

        if args.command == "fetch":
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
            sym = normalize_symbol(args.symbol)
            start_d = _parse_iso_date(args.start)
            end_d = _parse_iso_date(args.end)
            strategy = _resolve_strategy(args.strategy, strategy_file=args.strategy_file)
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
            result, html_path, csv_paths = _run_and_report(
                bundle=bundle,
                symbol=sym,
                start_date=start_d,
                end_date=end_d,
                strategy=strategy,
                initial_cash=Decimal(str(args.cash)),
                slippage_ticks=args.slippage_ticks,
                output_dir=Path(args.output_dir),
            )
            _print_summary(result, html_path, csv_paths)
            return 0

        parser.error(f"未知命令: {args.command}")
        return 2
    except (AquantError, FileNotFoundError, KeyError, ValueError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        return 1
