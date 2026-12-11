"""统一数据采集与降级编排：BaoStock 主源 -> 腾讯原始日线备用（仅限诊断快照或已核验缺口）/ 本地离线快照。"""

from __future__ import annotations

from datetime import date
from typing import Optional

from aquant.config import (
    DataIntegrityError,
    SourceRateLimitError,
    TransientSourceError,
    UnsupportedScopeError,
    classify_symbol_prefix,
    normalize_symbol,
    validate_v01_security_scope,
)
from aquant.data.baostock_src import fetch_from_baostock
from aquant.data.store import DataStore, SnapshotBundle, validate_snapshot_for_backtest
from aquant.data.tencent_src import fetch_raw_bars_from_tencent
from aquant.models import SecurityInfo


def fetch_and_freeze_snapshot(
    store: DataStore,
    symbol: str,
    start_date: date,
    end_date: date,
    allow_tencent_fallback: bool = True,
    snapshot_id: Optional[str] = None,
) -> SnapshotBundle:
    """联网拉取并冻结新快照（BaoStock 主源；失败时仅在允许降级时保存 DEGRADED 价量备用快照）。

    注意：腾讯公开历史日线仅含原始价量，不含公司行为、每日 ST/停牌状态与独立交易所日历，
    写入后状态强制为 DEGRADED，禁止直接用于 demo / backtest 正式盈亏报告。
    """
    sym = normalize_symbol(symbol)
    if start_date > end_date:
        raise ValueError(f"开始日期 ({start_date}) 不能晚于结束日期 ({end_date})。")
    validate_v01_security_scope(sym)

    try:
        bs_res = fetch_from_baostock(sym, start_date, end_date)
        validate_v01_security_scope(sym, security_info=bs_res.security_info)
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
            snapshot_id=snapshot_id,
            has_independent_calendar=True,
            has_corp_actions=True,
            has_security_status=True,
        )
        return store.load_snapshot(meta.snapshot_id)
    except (UnsupportedScopeError, SourceRateLimitError):
        raise
    except Exception as primary_err:
        if not allow_tencent_fallback:
            raise

        # 备用降级：仅补原始日线价量，明确标记缺少公司行为/ST与停牌状态/独立交易所日历
        tx_bars = fetch_raw_bars_from_tencent(sym, start_date, end_date)
        ex, board = classify_symbol_prefix(sym)
        fallback_sec = SecurityInfo(
            symbol=sym,
            name=sym,
            exchange=ex,
            security_type="STOCK",
            board=board,
        )
        notes = (
            f"主源 BaoStock 不可用（{primary_err}），已降级保存腾讯公开历史日线（仅含原始价量）。",
            "降级快照不含公司行为、ST/停牌状态与独立交易所日历，状态为 DEGRADED，禁止用于正式回测盈亏报告。",
        )
        meta = store.write_snapshot(
            symbol=sym,
            start_date=start_date,
            end_date=end_date,
            bars=tx_bars,
            trading_calendar=[],
            corp_actions=[],
            security_info=fallback_sec,
            primary_source="tencent_fallback",
            fallback_used=True,
            degraded_notes=notes,
            snapshot_id=snapshot_id,
            has_independent_calendar=False,
            has_corp_actions=False,
            has_security_status=False,
        )
        return store.load_snapshot(meta.snapshot_id)


def load_or_fetch_snapshot(
    store: DataStore,
    symbol: str,
    start_date: date,
    end_date: date,
    snapshot_id: Optional[str] = None,
    offline: bool = False,
    refresh: bool = False,
    require_valid: bool = True,
    allow_fetch_missing_snapshot_id: bool = False,
) -> SnapshotBundle:
    """按指定快照 / 离线优先 / 按需联网拉取策略加载冻结快照，并核对标的与日期覆盖。"""
    sym = normalize_symbol(symbol)
    if start_date > end_date:
        raise ValueError(f"开始日期 ({start_date}) 不能晚于结束日期 ({end_date})。")
    validate_v01_security_scope(sym)

    if snapshot_id:
        if allow_fetch_missing_snapshot_id and not store.has_snapshot(snapshot_id):
            if offline:
                raise FileNotFoundError(
                    f"离线模式找不到预绑定快照 {snapshot_id}（标的 {sym}，数据库: {store.db_path}）。"
                )
            bundle = fetch_and_freeze_snapshot(
                store,
                sym,
                start_date,
                end_date,
                allow_tencent_fallback=not require_valid,
                snapshot_id=snapshot_id,
            )
            if require_valid:
                validate_snapshot_for_backtest(bundle, sym, start_date, end_date)
            return bundle

        bundle = store.load_snapshot(snapshot_id)
        if require_valid:
            validate_snapshot_for_backtest(bundle, sym, start_date, end_date)
        else:
            meta = bundle.metadata
            if normalize_symbol(meta.symbol) != sym:
                raise DataIntegrityError(
                    sym,
                    None,
                    f"快照 {meta.snapshot_id} 的标的为 {meta.symbol}，与请求的 {sym} 不匹配。",
                )
            if meta.start_date > start_date or meta.end_date < end_date:
                raise DataIntegrityError(
                    sym,
                    start_date if meta.start_date > start_date else end_date,
                    f"快照 {meta.snapshot_id} 覆盖区间为 {meta.start_date}..{meta.end_date}，"
                    f"未覆盖请求的 {start_date}..{end_date}。",
                )
        return bundle

    cached_valid = store.find_latest_snapshot(
        sym, start_date=start_date, end_date=end_date, require_valid=True
    )
    cached_any = (
        cached_valid
        if cached_valid is not None
        else store.find_latest_snapshot(sym, start_date=start_date, end_date=end_date, prefer_valid=True)
    )

    if offline:
        if cached_any is None:
            raise FileNotFoundError(
                f"离线模式找不到覆盖 {sym} ({start_date}..{end_date}) 的本地快照，"
                f"请先联网执行 fetch 或 demo（数据库: {store.db_path}）。"
            )
        bundle = store.load_snapshot(cached_any.snapshot_id)
        if require_valid:
            validate_snapshot_for_backtest(bundle, sym, start_date, end_date)
        return bundle

    if cached_valid is not None and not refresh:
        bundle = store.load_snapshot(cached_valid.snapshot_id)
        if require_valid:
            validate_snapshot_for_backtest(bundle, sym, start_date, end_date)
        return bundle

    # 正式回测（require_valid=True）下，主源失败时优先停留在本地已有覆盖区间的 VALID 完整快照；
    # 若本地无完整快照，绝不回退到仅含价量的腾讯源生成正式盈亏报告。
    try:
        bundle = fetch_and_freeze_snapshot(
            store,
            sym,
            start_date,
            end_date,
            allow_tencent_fallback=not require_valid,
        )
        if require_valid:
            validate_snapshot_for_backtest(bundle, sym, start_date, end_date)
        return bundle
    except (UnsupportedScopeError, SourceRateLimitError):
        raise
    except Exception as fetch_err:
        if cached_valid is not None:
            bundle = store.load_snapshot(cached_valid.snapshot_id)
            if require_valid:
                validate_snapshot_for_backtest(bundle, sym, start_date, end_date)
            return bundle
        if isinstance(fetch_err, (TransientSourceError, DataIntegrityError)):
            raise
        if require_valid:
            extra_hint = ""
            if cached_any is not None:
                extra_hint = (
                    f"（本地虽存在旧版或降级快照 {cached_any.snapshot_id}，但未经新版完整性核验，"
                    "仍保留供只读查看，不可用于正式回测）"
                )
            raise DataIntegrityError(
                sym,
                None,
                f"主源 BaoStock 获取完整快照失败（{fetch_err}），且本地无覆盖 {start_date}..{end_date} "
                f"且通过新版核验的 VALID 完整快照{extra_hint}；"
                "为防止遗漏分红/除权参考价、ST/停牌状态或交易日历导致错误盈亏，已拒绝继续正式回测。",
            ) from fetch_err
        raise
