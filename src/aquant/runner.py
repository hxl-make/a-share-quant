"""共用单股回测执行器（demo / backtest / batch worker / replay 统一入口）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
import errno
import hashlib
import json
from pathlib import Path
from typing import Any, Optional

import duckdb

from aquant import ENGINE_VERSION
from aquant.config import (
    DataIntegrityError,
    SourceRateLimitError,
    TransientSourceError,
    UnsupportedScopeError,
    classify_symbol_prefix,
    normalize_symbol,
)
from aquant.data.baostock_src import fetch_from_baostock
from aquant.data.store import DataStore, SnapshotBundle, validate_snapshot_for_backtest
from aquant.engine.ledger import DailyLedgerEngine
from aquant.models import BacktestConfig, BacktestResult, CorporateAction, DailyBar, SecurityInfo
from aquant.report.html import export_csvs, generate_html_report
from aquant.strategies import (
    Strategy,
    discover_strategies,
    get_strategy,
    load_strategy_from_file,
)


def filter_bundle_window(
    bundle: SnapshotBundle,
    start_date: date,
    end_date: date,
) -> tuple[list[DailyBar], list[date], list[CorporateAction]]:
    bars = [b for b in bundle.bars if start_date <= b.trade_date <= end_date]
    cal = [d for d in bundle.trading_calendar if start_date <= d <= end_date]
    acts = [a for a in bundle.corp_actions if start_date <= a.ex_date <= end_date]
    return bars, cal, acts


def resolve_strategy(
    strategy_arg: Optional[str],
    strategy_file: Optional[str] = None,
    strategy_kwargs: Optional[dict[str, Any]] = None,
) -> Strategy:
    """按注册名称或单文件路径解析策略实例（支持自动发现与 --strategy-file）。"""
    discover_strategies()
    kwargs = dict(strategy_kwargs or {})
    if strategy_file:
        return load_strategy_from_file(strategy_file, strategy_name=strategy_arg, **kwargs)

    if strategy_arg:
        candidate_path = Path(strategy_arg)
        if strategy_arg.lower().endswith(".py") or (
            candidate_path.exists() and candidate_path.is_file()
        ):
            return load_strategy_from_file(candidate_path, **kwargs)
        return get_strategy(strategy_arg, **kwargs)

    return get_strategy("ma_cross", **kwargs)


def run_single_backtest(
    bundle: SnapshotBundle,
    symbol: str,
    start_date: date,
    end_date: date,
    strategy: Strategy,
    initial_cash: Decimal,
    slippage_ticks: int,
    output_dir: Optional[Path] = None,
    report_name: Optional[str] = None,
    write_reports: bool = True,
) -> tuple[BacktestResult, Optional[Path], dict[str, Path]]:
    """demo / backtest / batch 共用的单股确定性回测入口。"""
    strategy.validate_backtest(normalize_symbol(symbol), start_date)
    validate_snapshot_for_backtest(bundle, symbol=symbol, start_date=start_date, end_date=end_date)

    bars, cal, acts = filter_bundle_window(bundle, start_date, end_date)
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

    if not write_reports or output_dir is None:
        return result, None, {}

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


def classify_lifecycle_skip(
    symbol: str,
    start_date: date,
    end_date: date,
    security_info: Optional[SecurityInfo],
    bars: tuple[DailyBar, ...] | list[DailyBar],
    trading_calendar: tuple[date, ...] | list[date],
) -> Optional[tuple[str, str]]:
    """根据请求区间内首/末应覆盖交易日与核验后的上市/退市证据判定是否应归类 skipped。

    仅在有可靠生命周期/板块证据时返回 (reason_code, reason_detail)；
    日期未知、out_date 与实际行情冲突或存续期缺行情均返回 None（交由完整性校验报 failed_data）。
    """
    if security_info is None:
        return None

    if security_info.security_type != "STOCK" or security_info.board != "MAINBOARD":
        return (
            "skipped_scope",
            f"非沪深主板普通股票（type={security_info.security_type}, board={security_info.board}）",
        )

    expected_days = sorted(d for d in set(trading_calendar) if start_date <= d <= end_date)
    if not expected_days:
        return None
    first_day = expected_days[0]
    last_day = expected_days[-1]

    bar_dates = {b.trade_date for b in bars if start_date <= b.trade_date <= end_date}

    # 若 out_date 早于实际行情日期，说明 out_date 不可信/冲突，按数据异常处理
    if security_info.out_date is not None and any(d > security_info.out_date for d in bar_dates):
        return None
    if security_info.ipo_date is not None and any(d < security_info.ipo_date for d in bar_dates):
        return None

    # 1) 区间首日前已退市
    if security_info.out_date is not None and security_info.out_date < first_day:
        if not bar_dates:
            return (
                "skipped_delisted",
                f"已于 {security_info.out_date.isoformat()} 退市，早于区间首个交易日 {first_day.isoformat()}",
            )
        return None

    # 2) 区间末日后才上市
    if security_info.ipo_date is not None and security_info.ipo_date > last_day:
        if not bar_dates:
            return (
                "skipped_listed_after_end",
                f"上市日 {security_info.ipo_date.isoformat()} 晚于区间末个交易日 {last_day.isoformat()}",
            )
        return None

    # 3) 区间中途上市（ipo_date > first_day）：仅当自上市日起至区间内应覆盖交易日无缺口才归 skipped
    if security_info.ipo_date is not None and security_info.ipo_date > first_day:
        if security_info.out_date is not None and security_info.out_date < last_day:
            if not bar_dates:
                return None
            last_bar = max(bar_dates)
            active_days = {
                d for d in expected_days if security_info.ipo_date <= d <= last_bar
            }
            if active_days - bar_dates:
                return None
        else:
            active_days = {d for d in expected_days if d >= security_info.ipo_date}
            if not active_days or (active_days - bar_dates):
                return None
        return (
            "skipped_listed_after_start",
            f"上市日 {security_info.ipo_date.isoformat()} 晚于区间首个交易日 {first_day.isoformat()}（不缩短区间）",
        )

    # 4) 区间中途退市（out_date < last_day）：必须已知 ipo_date 且截至末个行情日无存续期缺口
    if security_info.out_date is not None and security_info.out_date < last_day:
        if security_info.ipo_date is None or not bar_dates:
            return None
        last_bar = max(bar_dates)
        active_start = max(first_day, security_info.ipo_date)
        active_days = {d for d in expected_days if active_start <= d < security_info.out_date}
        if not active_days or (active_days - bar_dates):
            return None
        return (
            "skipped_delisted",
            f"退市日 {security_info.out_date.isoformat()} 早于区间末个交易日 {last_day.isoformat()}"
            f"（核验区间末行情日 {last_bar.isoformat()}，不缩短区间）",
        )

    return None


def ledger_sha256(result: BacktestResult) -> str:
    """只对账户流水取摘要，使同一输入下不同策略的逐笔结果可比较。"""
    ledger = {
        "trades": result.trades,
        "closed_trades": result.closed_trades,
        "daily_equity": result.daily_equity,
        "dividends": result.dividends,
        "rejections": result.rejections,
    }
    rows = {key: [asdict(row) for row in records] for key, records in ledger.items()}
    raw = json.dumps(rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class WorkerItemResult:
    code: str
    status: str  # "success" | "skipped" | "failed" | "rate_limited" | "global_fatal"
    reason_code: str
    reason_detail: str
    security_name: str = ""
    snapshot_id: str = ""
    snapshot_source: str = ""
    snapshot_created_at: str = ""
    snapshot_cutoff_date: str = ""
    reused_snapshot: bool = False
    net_return: Optional[float] = None
    annualized_return: Optional[float] = None
    max_drawdown: Optional[float] = None
    sharpe_ratio: Optional[float] = None
    win_rate: Optional[float] = None
    trade_count: Optional[int] = None
    buy_count: Optional[int] = None
    sell_count: Optional[int] = None
    rejection_count: Optional[int] = None
    total_fees: Optional[str] = None
    final_equity: Optional[str] = None
    trading_days: Optional[int] = None
    closed_trade_count: Optional[int] = None
    closed_trade_wins: Optional[int] = None
    ledger_sha256: str = ""
    engine_version: str = ENGINE_VERSION
    strategy_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _classify_unsupported_reason(reason: str) -> str:
    if "ST" in reason or "风险警示" in reason:
        return "skipped_st"
    if "新股上市" in reason or "前 5 个交易日" in reason:
        return "skipped_new_listing"
    return "skipped_scope"


_GLOBAL_IO_ERRNOS = {
    errno.ENOSPC,
    errno.EACCES,
    errno.EPERM,
    errno.EROFS,
    errno.EIO,
    errno.EBUSY,
    errno.EMFILE,
    errno.ENFILE,
}
if hasattr(errno, "EDQUOT"):
    _GLOBAL_IO_ERRNOS.add(errno.EDQUOT)

_GLOBAL_IO_WINERRORS = {5, 32, 33, 112}


def _is_global_io_oserror(exc: OSError) -> bool:
    if isinstance(exc, PermissionError):
        return True
    if exc.errno in _GLOBAL_IO_ERRNOS:
        return True
    if getattr(exc, "winerror", None) in _GLOBAL_IO_WINERRORS:
        return True
    msg = str(exc).lower()
    return any(
        kw in msg
        for kw in ("no space", "permission", "locked", "disk full", "read-only", "out of space")
    )


def run_batch_worker_item(
    *,
    db_path: str | Path,
    symbol: str,
    start_date: date,
    end_date: date,
    strategy_arg: Optional[str],
    strategy_file: Optional[str],
    initial_cash: Decimal,
    slippage_ticks: int,
    bound_snapshot_id: Optional[str] = None,
    reused_snapshot: bool = False,
    offline: bool = False,
    write_detail_reports: bool = False,
    detail_output_dir: Optional[Path] = None,
    socket_timeout: float = 30.0,
    selection_file: Optional[str] = None,
) -> WorkerItemResult:
    """在独立工作进程内执行单只标的的快照加载/拉取、范围校验与确定性回测。"""
    sym = normalize_symbol(symbol)
    ex, inferred_board = classify_symbol_prefix(sym)
    if ex not in ("SH", "SZ") or inferred_board != "MAINBOARD":
        return WorkerItemResult(
            code=sym,
            status="skipped",
            reason_code="skipped_scope",
            reason_detail=f"代码前缀初筛非沪深主板（{ex}/{inferred_board}）",
        )

    try:
        strat_kwargs = {"selection_file": selection_file} if selection_file else None
        strategy = resolve_strategy(
            strategy_arg,
            strategy_file=strategy_file,
            strategy_kwargs=strat_kwargs,
        )
    except Exception as exc:
        return WorkerItemResult(
            code=sym,
            status="global_fatal",
            reason_code="global_fatal_strategy",
            reason_detail=f"策略解析失败: {exc}",
        )

    store = DataStore(db_path)

    try:
        bundle: Optional[SnapshotBundle] = None
        did_reuse = reused_snapshot

        if bound_snapshot_id:
            if store.has_snapshot(bound_snapshot_id):
                # 恢复或已绑定场景：严格加载精确绑定的 snapshot_id，绝不改用最新快照
                bundle = store.load_snapshot(bound_snapshot_id)
                did_reuse = bool(reused_snapshot)
            elif reused_snapshot:
                # 已存在的冻结快照在库中缺失，绝不用原 ID 重新抓数覆盖冻结输入
                raise DataIntegrityError(
                    sym,
                    None,
                    f"已绑定的冻结快照 {bound_snapshot_id} 在数据库中缺失，拒绝重新抓取并替换原冻结输入。",
                )
            elif offline:
                raise DataIntegrityError(
                    sym,
                    None,
                    f"离线模式缺少绑定快照 {bound_snapshot_id}（不能用其他快照静默替代）。",
                )
            else:
                # 仅尚未提交的预分配 ID（reused_snapshot=False）允许继续在线采集并按该 ID 写入
                bs_res = fetch_from_baostock(
                    sym,
                    start_date,
                    end_date,
                    socket_timeout=socket_timeout,
                )
                skip_info = classify_lifecycle_skip(
                    sym,
                    start_date,
                    end_date,
                    bs_res.security_info,
                    bs_res.bars,
                    bs_res.trading_calendar,
                )
                if skip_info is not None:
                    rc_code, rc_detail = skip_info
                    return WorkerItemResult(
                        code=sym,
                        status="skipped",
                        reason_code=rc_code,
                        reason_detail=rc_detail,
                        security_name=bs_res.security_info.name if bs_res.security_info else "",
                        strategy_name=strategy.name,
                    )

                meta = store.write_snapshot(
                    symbol=sym,
                    start_date=start_date,
                    end_date=end_date,
                    bars=bs_res.bars,
                    trading_calendar=bs_res.trading_calendar,
                    corp_actions=bs_res.corp_actions,
                    security_info=bs_res.security_info,
                    primary_source="baostock",
                    fallback_used=False,
                    degraded_notes=bs_res.warnings,
                    snapshot_id=bound_snapshot_id,
                    has_independent_calendar=True,
                    has_corp_actions=True,
                    has_security_status=True,
                )
                bundle = store.load_snapshot(meta.snapshot_id)
                did_reuse = False
        else:
            if offline:
                if bound_snapshot_id:
                    raise DataIntegrityError(
                        sym,
                        None,
                        f"离线模式缺少绑定快照 {bound_snapshot_id}（不能用其他快照静默替代）。",
                    )
                # 有完整窗口的降级快照时，保留其分红等缺失原因。正式记账仍须通过完整校验。
                cached = store.find_latest_snapshot(sym, start_date=start_date, end_date=end_date)
                if cached is None:
                    # 区间内退市只有存续期行情。仅供下面的生命周期核验，不缩短回测区间。
                    cached = store.find_latest_snapshot(sym, start_date=start_date, require_valid=True)
                if cached is None:
                    raise DataIntegrityError(
                        sym,
                        None,
                        f"离线模式找不到覆盖 {sym} ({start_date}..{end_date}) 的 VALID 完整快照。",
                    )
                bundle = store.load_snapshot(cached.snapshot_id)
                did_reuse = True
            else:
                # 在线拉取前先获取并执行生命周期检查，仅完整区间有效的标的才写入正式快照
                bs_res = fetch_from_baostock(
                    sym,
                    start_date,
                    end_date,
                    socket_timeout=socket_timeout,
                )
                skip_info = classify_lifecycle_skip(
                    sym,
                    start_date,
                    end_date,
                    bs_res.security_info,
                    bs_res.bars,
                    bs_res.trading_calendar,
                )
                if skip_info is not None:
                    rc_code, rc_detail = skip_info
                    return WorkerItemResult(
                        code=sym,
                        status="skipped",
                        reason_code=rc_code,
                        reason_detail=rc_detail,
                        security_name=bs_res.security_info.name if bs_res.security_info else "",
                        strategy_name=strategy.name,
                    )

                meta = store.write_snapshot(
                    symbol=sym,
                    start_date=start_date,
                    end_date=end_date,
                    bars=bs_res.bars,
                    trading_calendar=bs_res.trading_calendar,
                    corp_actions=bs_res.corp_actions,
                    security_info=bs_res.security_info,
                    primary_source="baostock",
                    fallback_used=False,
                    degraded_notes=bs_res.warnings,
                    snapshot_id=bound_snapshot_id,
                    has_independent_calendar=True,
                    has_corp_actions=True,
                    has_security_status=True,
                )
                bundle = store.load_snapshot(meta.snapshot_id)
                did_reuse = False

        # 对已加载快照同样执行生命周期边界判断（例如离线复用快照时）
        if bundle is not None:
            skip_info = classify_lifecycle_skip(
                sym,
                start_date,
                end_date,
                bundle.security_info,
                bundle.bars,
                bundle.trading_calendar,
            )
            if skip_info is not None:
                rc_code, rc_detail = skip_info
                return WorkerItemResult(
                    code=sym,
                    status="skipped",
                    reason_code=rc_code,
                    reason_detail=rc_detail,
                    security_name=bundle.security_info.name if bundle.security_info else "",
                    snapshot_id=bundle.metadata.snapshot_id,
                    strategy_name=strategy.name,
                )

        assert bundle is not None
        bt_res, _, _ = run_single_backtest(
            bundle=bundle,
            symbol=sym,
            start_date=start_date,
            end_date=end_date,
            strategy=strategy,
            initial_cash=initial_cash,
            slippage_ticks=slippage_ticks,
            output_dir=detail_output_dir,
            write_reports=write_detail_reports,
        )
        m = bt_res.metrics
        sec_name = bundle.security_info.name if bundle.security_info else ""
        return WorkerItemResult(
            code=sym,
            status="success",
            reason_code="ok",
            reason_detail="",
            security_name=sec_name,
            snapshot_id=bundle.metadata.snapshot_id,
            snapshot_source=bundle.metadata.primary_source,
            snapshot_created_at=bundle.metadata.created_at,
            snapshot_cutoff_date=bundle.metadata.cutoff_date.isoformat(),
            reused_snapshot=did_reuse,
            net_return=m["net_return"],
            annualized_return=m["annualized_return"],
            max_drawdown=m["max_drawdown"],
            sharpe_ratio=m["sharpe_ratio"],
            win_rate=m["win_rate"],
            trade_count=m["trade_count"],
            buy_count=m["buy_count"],
            sell_count=m["sell_count"],
            rejection_count=m["rejection_count"],
            total_fees=str(m["total_fees"]),
            final_equity=str(m["final_equity"]),
            trading_days=m["trading_days"],
            closed_trade_count=m["closed_trade_count"],
            closed_trade_wins=m["closed_trade_wins"],
            ledger_sha256=ledger_sha256(bt_res),
            engine_version=bt_res.engine_version,
            strategy_name=bt_res.strategy_name,
        )
    except UnsupportedScopeError as exc:
        return WorkerItemResult(
            code=sym,
            status="skipped",
            reason_code=_classify_unsupported_reason(exc.reason),
            reason_detail=str(exc),
            strategy_name=strategy.name,
        )
    except SourceRateLimitError as exc:
        return WorkerItemResult(
            code=sym,
            status="rate_limited",
            reason_code="rate_limited",
            reason_detail=str(exc),
            strategy_name=strategy.name,
        )
    except DataIntegrityError as exc:
        return WorkerItemResult(
            code=sym,
            status="failed",
            reason_code="failed_data",
            reason_detail=str(exc),
            strategy_name=strategy.name,
        )
    except TransientSourceError as exc:
        return WorkerItemResult(
            code=sym,
            status="failed",
            reason_code="failed_network",
            reason_detail=str(exc),
            strategy_name=strategy.name,
        )
    except duckdb.Error as exc:
        return WorkerItemResult(
            code=sym,
            status="global_fatal",
            reason_code="global_fatal_db",
            reason_detail=f"数据库全局异常 ({type(exc).__name__}): {exc}",
            strategy_name=strategy.name,
        )
    except OSError as exc:
        # 依据系统 errno / 权限异常类型识别本地存储全局故障
        if _is_global_io_oserror(exc):
            return WorkerItemResult(
                code=sym,
                status="global_fatal",
                reason_code="global_fatal_io",
                reason_detail=f"本地存储或数据库不可安全访问 (errno={exc.errno}): {exc}",
                strategy_name=strategy.name,
            )
        return WorkerItemResult(
            code=sym,
            status="failed",
            reason_code="failed_network",
            reason_detail=str(exc),
            strategy_name=strategy.name,
        )
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if "duckdb" in low or "disk" in low or "out of space" in low or "no space left" in low:
            return WorkerItemResult(
                code=sym,
                status="global_fatal",
                reason_code="global_fatal_db",
                reason_detail=f"数据库或系统全局故障: {exc}",
                strategy_name=strategy.name,
            )
        return WorkerItemResult(
            code=sym,
            status="failed",
            reason_code="failed_data",
            reason_detail=msg,
            strategy_name=strategy.name,
        )
