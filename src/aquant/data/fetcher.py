"""统一数据采集与降级编排：BaoStock 主源 -> 腾讯原始日线备用 / 本地离线快照。"""

from __future__ import annotations

from datetime import date
from typing import Optional

from aquant.config import (
    classify_symbol_prefix,
    normalize_symbol,
    validate_v01_security_scope,
)
from aquant.data.baostock_src import fetch_from_baostock
from aquant.data.store import DataStore, SnapshotBundle
from aquant.data.tencent_src import fetch_raw_bars_from_tencent
from aquant.models import SecurityInfo


def fetch_and_freeze_snapshot(
    store: DataStore,
    symbol: str,
    start_date: date,
    end_date: date,
    allow_tencent_fallback: bool = True,
) -> SnapshotBundle:
    """联网拉取并冻结新快照（BaoStock 主源；失败时仅在允许降级时尝试腾讯价格备用）。"""
    sym = normalize_symbol(symbol)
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
        )
        return store.load_snapshot(meta.snapshot_id)
    except Exception as primary_err:
        if not allow_tencent_fallback:
            raise

        # 备用降级：仅补原始日线价格，明确标记缺少公司行为/ST/完整交易日历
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
            f"主源 BaoStock 不可用（{primary_err}），已降级使用腾讯公开历史日线补充原始价量。",
            "降级快照不含公司行为、ST 状态与独立交易所日历；若区间内存在除权除息或停牌，请恢复 BaoStock 后重拉正式快照。",
        )
        meta = store.write_snapshot(
            symbol=sym,
            start_date=start_date,
            end_date=end_date,
            bars=tx_bars,
            trading_calendar=[b.trade_date for b in tx_bars],
            corp_actions=[],
            security_info=fallback_sec,
            primary_source="tencent_fallback",
            fallback_used=True,
            degraded_notes=notes,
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
) -> SnapshotBundle:
    """按离线优先 / 指定快照 / 按需联网拉取策略加载冻结快照。"""
    sym = normalize_symbol(symbol)
    validate_v01_security_scope(sym)

    if snapshot_id:
        return store.load_snapshot(snapshot_id)

    cached = store.find_latest_snapshot(sym, start_date=start_date, end_date=end_date)
    if offline:
        if cached is None:
            raise FileNotFoundError(
                f"离线模式找不到覆盖 {sym} ({start_date}..{end_date}) 的本地快照，"
                f"请先联网执行 fetch 或 demo（数据库: {store.db_path}）。"
            )
        return store.load_snapshot(cached.snapshot_id)

    if cached is not None and not refresh and cached.status == "VALID":
        return store.load_snapshot(cached.snapshot_id)

    # 若本地已有覆盖区间的 VALID 快照，刷新失败时优先保留已有完整快照而不降级为仅价量源
    allow_fallback = cached is None or cached.status != "VALID"
    try:
        return fetch_and_freeze_snapshot(
            store,
            sym,
            start_date,
            end_date,
            allow_tencent_fallback=allow_fallback,
        )
    except Exception:
        if cached is not None:
            return store.load_snapshot(cached.snapshot_id)
        raise
