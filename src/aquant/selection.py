"""盘前低波动选股器（annual_lowvol20_ma_cross_v1）与基线对比验收模块。

规则（依据 Issue #8 定稿规格与 Issue #9 任务要求）：
1. 选股时点：在回测起点之前最后一个交易所交易日收盘后冻结名单，全年只选一次。
2. 纳入资格：截至该日的连续 20 个交易所交易日均有记录、可交易（非停牌）、非 ST，
   且每日收盘价和参考前收均为正的有限值；非主板、缺历史、停牌、ST、无效价格分别记因。
3. 选股公式：每日 r = close / preclose - 1，计算最近 20 个 r 的样本标准差（分母 19），
   按未舍入、未年化数值判断 vol20 <= 0.0300。
4. 回测执行：预热数据仅用于筛选；入选标的运行标准 ma_cross（自区间首日重新累计至少 21 根日线），
   未入选标的独立账户持有现金（0 成交、0 收益、0 回撤）。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import csv
import hashlib
import json
import math
from pathlib import Path
import socket
import statistics
import time
from typing import Any, Callable, Optional, Sequence

import baostock as bs

from aquant.config import (
    DataIntegrityError,
    SourceRateLimitError,
    TransientSourceError,
    classify_symbol_prefix,
    normalize_symbol,
)
from aquant.data.baostock_src import (
    BaoStockFetchResult,
    _query_trade_calendar,
    _raise_if_result_error,
    fetch_from_baostock,
    fetch_from_baostock_in_session,
)
from aquant.data.store import DataStore
from aquant.models import DailyBar, SecurityInfo
from aquant.pools import FrozenPool, PoolItem, build_frozen_pool_from_items, load_and_verify_pool
from aquant.report.lowvol20_html import write_combined_lowvol20_deliverable, write_lowvol20_period_reports

STRATEGY_SPEC_ID = "annual_lowvol20_ma_cross_v1"
DEFAULT_VOL_WINDOW = 20
DEFAULT_VOL_THRESHOLD = 0.0300


class SelectionError(ValueError):
    """选股或选股名单校验失败。"""


def compute_selected_codes_sha256(codes: Sequence[str]) -> str:
    """按 000001.SZ 格式升序、LF 换行（含末行换行）计算入选名单 SHA-256。"""
    ordered = sorted({normalize_symbol(c) for c in codes})
    if not ordered:
        return hashlib.sha256(b"").hexdigest()
    payload = ("\n".join(ordered) + "\n").encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_selection_id(payload_without_id: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload_without_id,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def load_and_verify_selection(selection_path: str | Path) -> dict[str, Any]:
    """读取并校验冻结选股名单 JSON 的 selection_id 与 selected_codes_sha256。"""
    p = Path(selection_path)
    if not p.exists() or not p.is_file():
        raise FileNotFoundError(f"选股名单文件不存在: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise SelectionError(f"选股名单格式非法: {p}")

    recorded_id = str(data.get("selection_id") or "").strip()
    if not recorded_id:
        raise SelectionError(f"选股名单缺少 selection_id: {p}")
    without_id = {k: v for k, v in data.items() if k != "selection_id"}
    expected_id = compute_selection_id(without_id)
    if recorded_id != expected_id:
        raise SelectionError(
            f"选股名单校验失败（内容被修改或损坏）: selection_id={recorded_id}, expected={expected_id}"
        )

    codes = [normalize_symbol(str(c)) for c in (data.get("selected_codes") or [])]
    expected_codes_sha = compute_selected_codes_sha256(codes)
    if str(data.get("selected_codes_sha256") or "") != expected_codes_sha:
        raise SelectionError(
            f"选股名单 selected_codes_sha256 校验失败: {data.get('selected_codes_sha256')} != {expected_codes_sha}"
        )
    return data


def _default_calendar_fetcher(
    start_date: date,
    end_date: date,
    socket_timeout: float = 30.0,
) -> list[date]:
    prev_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(socket_timeout)
    try:
        lg = bs.login()
        _raise_if_result_error(lg, "login", "登录响应")
        try:
            return _query_trade_calendar(start_date.isoformat(), end_date.isoformat())
        finally:
            try:
                bs.logout()
            except Exception:
                pass
    finally:
        socket.setdefaulttimeout(prev_timeout)


def _load_offline_calendar(db_path: Path, start_date: date, end_date: date) -> list[date]:
    if not db_path.exists():
        return []
    import duckdb

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT DISTINCT trade_date
            FROM trade_cal
            WHERE is_open = TRUE AND trade_date >= ? AND trade_date <= ?
            ORDER BY trade_date ASC
            """,
            [start_date, end_date],
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


def resolve_prestart_window_dates(
    *,
    backtest_start: date,
    window_size: int = DEFAULT_VOL_WINDOW,
    cutoff_date: Optional[date] = None,
    db_path: Optional[Path] = None,
    offline: bool = False,
    calendar_fetcher: Optional[Callable[[date, date], list[date]]] = None,
    socket_timeout: float = 30.0,
) -> tuple[date, tuple[date, ...]]:
    """解析严格早于 backtest_start 的连续 window_size 个交易所交易日窗口。"""
    if window_size < 2:
        raise SelectionError(f"波动率窗口长度必须 >= 2，当前为 {window_size}。")
    upper = cutoff_date if cutoff_date is not None else (backtest_start - timedelta(days=1))
    if upper >= backtest_start:
        raise SelectionError(
            f"选股截止日 ({upper.isoformat()}) 必须严格早于回测开始日 ({backtest_start.isoformat()})。"
        )
    lookback_start = upper - timedelta(days=max(120, window_size * 5))

    cal_dates: list[date] = []
    if offline:
        if db_path is None:
            raise SelectionError("离线模式解析选股交易日历需要提供 --db。")
        cal_dates = _load_offline_calendar(db_path, lookback_start, upper)
        if len(cal_dates) < window_size:
            raise FileNotFoundError(
                f"离线模式 DuckDB ({db_path}) 中 {lookback_start}..{upper} 仅含 {len(cal_dates)} 个交易日，"
                f"不足 {window_size} 个交易日。"
            )
    else:
        if calendar_fetcher is not None:
            cal_dates = sorted(set(calendar_fetcher(lookback_start, upper)))
        else:
            cal_dates = _default_calendar_fetcher(lookback_start, upper, socket_timeout=socket_timeout)
        cal_dates = [d for d in cal_dates if lookback_start <= d <= upper]

    if len(cal_dates) < window_size:
        raise SelectionError(
            f"截至 {upper.isoformat()} 的交易所交易日不足 {window_size} 个（仅 {len(cal_dates)} 个）。"
        )
    window = tuple(cal_dates[-window_size:])
    return window[-1], window


@dataclass(frozen=True)
class SymbolSelectionEval:
    code: str
    name: str
    pool_rank: int
    segment: str
    status: str  # "selected" | "excluded"
    reason_code: str
    reason_detail: str
    vol20: Optional[float] = None
    snapshot_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "pool_rank": self.pool_rank,
            "segment": self.segment,
            "status": self.status,
            "reason_code": self.reason_code,
            "reason_detail": self.reason_detail,
            "vol20": self.vol20,
            "snapshot_id": self.snapshot_id,
        }


def evaluate_symbol_lowvol20(
    *,
    symbol: str,
    name: str,
    pool_rank: int,
    segment: str,
    window_dates: Sequence[date],
    security_info: Optional[SecurityInfo],
    bars: Sequence[DailyBar],
    vol_threshold: float = DEFAULT_VOL_THRESHOLD,
    snapshot_id: str = "",
) -> SymbolSelectionEval:
    """按规格判定单只标的在预热窗口内的低波动入选资格，明确区分每类剔除原因。"""
    sym = normalize_symbol(symbol)
    ex, inferred_board = classify_symbol_prefix(sym)
    window_start = window_dates[0]
    cutoff = window_dates[-1]
    win_len = len(window_dates)
    win_prefix = f"筛选截止日 {cutoff.isoformat()}（窗口 {window_start.isoformat()}~{cutoff.isoformat()} 共 {win_len} 个交易日）："

    if ex not in ("SH", "SZ") or inferred_board != "MAINBOARD":
        return SymbolSelectionEval(
            code=sym,
            name=name,
            pool_rank=pool_rank,
            segment=segment,
            status="excluded",
            reason_code="excluded_non_mainboard",
            reason_detail=f"{win_prefix}代码前缀非沪深主板（{ex}/{inferred_board}），不在适用范围",
            snapshot_id=snapshot_id,
        )

    if security_info is not None:
        if security_info.security_type != "STOCK" or security_info.board != "MAINBOARD":
            return SymbolSelectionEval(
                code=sym,
                name=security_info.name or name,
                pool_rank=pool_rank,
                segment=segment,
                status="excluded",
                reason_code="excluded_non_mainboard",
                reason_detail=f"{win_prefix}非沪深主板普通 A 股（type={security_info.security_type}, board={security_info.board}）",
                snapshot_id=snapshot_id,
            )

    disp_name = (security_info.name if security_info and security_info.name else name) or ""

    if security_info is not None:
        if security_info.out_date is not None and security_info.out_date <= cutoff:
            return SymbolSelectionEval(
                code=sym,
                name=disp_name,
                pool_rank=pool_rank,
                segment=segment,
                status="excluded",
                reason_code="excluded_missing_history",
                reason_detail=f"{win_prefix}退市日期 {security_info.out_date.isoformat()} 不晚于选股截止日 {cutoff.isoformat()}，窗口不合格",
                snapshot_id=snapshot_id,
            )
        if security_info.ipo_date is not None and security_info.ipo_date > window_start:
            return SymbolSelectionEval(
                code=sym,
                name=disp_name,
                pool_rank=pool_rank,
                segment=segment,
                status="excluded",
                reason_code="excluded_missing_history",
                reason_detail=f"{win_prefix}上市日期 {security_info.ipo_date.isoformat()} 晚于选股窗口首日 {window_start.isoformat()}，20日历史不足",
                snapshot_id=snapshot_id,
            )

    window_set = set(window_dates)
    bar_by_date: dict[date, DailyBar] = {}
    for b in bars:
        if b.trade_date in window_set:
            bar_by_date[b.trade_date] = b

    missing_days = [d for d in window_dates if d not in bar_by_date]
    if missing_days:
        preview = ", ".join(d.isoformat() for d in missing_days[:4])
        return SymbolSelectionEval(
            code=sym,
            name=disp_name,
            pool_rank=pool_rank,
            segment=segment,
            status="excluded",
            reason_code="excluded_missing_history",
            reason_detail=f"{win_prefix}选股窗口缺失 {len(missing_days)} 个交易日记录（{preview}），历史不完整",
            snapshot_id=snapshot_id,
        )

    ordered_bars = [bar_by_date[d] for d in window_dates]

    susp_days = [b.trade_date.isoformat() for b in ordered_bars if b.is_suspended]
    if susp_days:
        return SymbolSelectionEval(
            code=sym,
            name=disp_name,
            pool_rank=pool_rank,
            segment=segment,
            status="excluded",
            reason_code="excluded_suspended",
            reason_detail=f"{win_prefix}选股窗口存在停牌交易日（{len(susp_days)} 天: {', '.join(susp_days[:4])}），不满足整窗可交易要求",
            snapshot_id=snapshot_id,
        )

    st_days = [b.trade_date.isoformat() for b in ordered_bars if b.is_st]
    if st_days:
        return SymbolSelectionEval(
            code=sym,
            name=disp_name,
            pool_rank=pool_rank,
            segment=segment,
            status="excluded",
            reason_code="excluded_st",
            reason_detail=f"{win_prefix}选股窗口存在 ST / 风险警示交易日（{len(st_days)} 天: {', '.join(st_days[:4])}），资格不合格",
            snapshot_id=snapshot_id,
        )

    rets: list[float] = []
    for b in ordered_bars:
        if b.preclose is None:
            return SymbolSelectionEval(
                code=sym,
                name=disp_name,
                pool_rank=pool_rank,
                segment=segment,
                status="excluded",
                reason_code="excluded_invalid_price",
                reason_detail=f"{win_prefix}交易日 {b.trade_date.isoformat()} 缺少参考前收 preclose，价格无效",
                snapshot_id=snapshot_id,
            )
        cl = float(b.close)
        pc = float(b.preclose)
        if not (math.isfinite(cl) and math.isfinite(pc) and cl > 0.0 and pc > 0.0):
            return SymbolSelectionEval(
                code=sym,
                name=disp_name,
                pool_rank=pool_rank,
                segment=segment,
                status="excluded",
                reason_code="excluded_invalid_price",
                reason_detail=f"{win_prefix}交易日 {b.trade_date.isoformat()} 收盘或参考前收非正有限值 (close={b.close}, preclose={b.preclose})，价格无效",
                snapshot_id=snapshot_id,
            )
        rets.append(cl / pc - 1.0)

    mean_r = sum(rets) / len(rets)
    var = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
    vol20 = math.sqrt(var)

    if vol20 <= vol_threshold:
        return SymbolSelectionEval(
            code=sym,
            name=disp_name,
            pool_rank=pool_rank,
            segment=segment,
            status="selected",
            reason_code="selected",
            reason_detail=(
                f"{win_prefix}近{win_len}日日收益波动率 {vol20 * 100:.4f}%（{vol20:.6f}）"
                f" <= 阈值 {vol_threshold * 100:.2f}%（{vol_threshold:.4f}），入选；"
                "资格核验通过（沪深主板普通A股、非ST、整窗可交易、历史与正有限价格完整）"
            ),
            vol20=vol20,
            snapshot_id=snapshot_id,
        )
    return SymbolSelectionEval(
        code=sym,
        name=disp_name,
        pool_rank=pool_rank,
        segment=segment,
        status="excluded",
        reason_code="excluded_high_vol",
        reason_detail=(
            f"{win_prefix}近{win_len}日日收益波动率 {vol20 * 100:.4f}%（{vol20:.6f}）"
            f" > 阈值 {vol_threshold * 100:.2f}%（{vol_threshold:.4f}），超阈值排除"
            "（已核验沪深主板、非ST、整窗可交易、历史完整）"
        ),
        vol20=vol20,
        snapshot_id=snapshot_id,
    )


def run_annual_lowvol20_selection(
    *,
    pool_path: str | Path,
    backtest_start: date,
    output_dir: str | Path,
    db_path: str | Path = "data/aquant.duckdb",
    cutoff_date: Optional[date] = None,
    vol_window: int = DEFAULT_VOL_WINDOW,
    vol_threshold: float = DEFAULT_VOL_THRESHOLD,
    offline: bool = False,
    request_interval: float = 0.05,
    socket_timeout: float = 30.0,
    prefetch_end: Optional[date] = None,
    calendar_fetcher: Optional[Callable[[date, date], list[date]]] = None,
    stock_fetcher: Optional[Callable[[str, date, date], BaoStockFetchResult]] = None,
) -> dict[str, Any]:
    """对冻结股票池执行盘前 20 日波动率选股，冻结 selection.json、selection.csv 与 pool_selected.json。"""
    pool = load_and_verify_pool(pool_path)
    dbp = Path(db_path).resolve()
    store = DataStore(dbp)
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    eff_cutoff, window_dates = resolve_prestart_window_dates(
        backtest_start=backtest_start,
        window_size=vol_window,
        cutoff_date=cutoff_date,
        db_path=dbp,
        offline=offline,
        calendar_fetcher=calendar_fetcher,
        socket_timeout=socket_timeout,
    )
    window_start = window_dates[0]
    window_end = window_dates[-1]
    fetch_end = prefetch_end if (prefetch_end is not None and prefetch_end > window_end) else window_end

    evals: list[SymbolSelectionEval] = []
    selected_pool_items: list[PoolItem] = []

    use_shared_session = (not offline) and (stock_fetcher is None)
    shared_cal: Optional[list[date]] = None
    prev_timeout = socket.getdefaulttimeout()
    bs_logged_in = False
    if use_shared_session:
        socket.setdefaulttimeout(socket_timeout)
        lg = bs.login()
        _raise_if_result_error(lg, "login", "登录响应")
        bs_logged_in = True
        shared_cal = _query_trade_calendar(window_start.isoformat(), fetch_end.isoformat())

    try:
        total_items = len(pool.items)
        sel_t0 = time.monotonic()
        for idx, item in enumerate(pool.items, start=1):
            code = normalize_symbol(item.code)
            ex, inferred_board = classify_symbol_prefix(code)
            if ex not in ("SH", "SZ") or inferred_board != "MAINBOARD":
                evals.append(
                    evaluate_symbol_lowvol20(
                        symbol=code,
                        name=item.name,
                        pool_rank=item.rank,
                        segment=item.segment,
                        window_dates=window_dates,
                        security_info=None,
                        bars=(),
                        vol_threshold=vol_threshold,
                    )
                )
                continue

            cached = store.find_latest_snapshot(
                code, start_date=window_start, end_date=fetch_end, require_valid=True
            )
            if cached is None and fetch_end != window_end and (offline or prefetch_end is None):
                cached = store.find_latest_snapshot(
                    code, start_date=window_start, end_date=window_end, require_valid=True
                )
            if cached is not None:
                bundle = store.load_snapshot(cached.snapshot_id)
                ev = evaluate_symbol_lowvol20(
                    symbol=code,
                    name=item.name,
                    pool_rank=item.rank,
                    segment=item.segment,
                    window_dates=window_dates,
                    security_info=bundle.security_info,
                    bars=bundle.bars,
                    vol_threshold=vol_threshold,
                    snapshot_id=bundle.metadata.snapshot_id,
                )
                evals.append(ev)
                if ev.status == "selected":
                    selected_pool_items.append(item)
                continue

            if offline:
                evals.append(
                    SymbolSelectionEval(
                        code=code,
                        name=item.name,
                        pool_rank=item.rank,
                        segment=item.segment,
                        status="excluded",
                        reason_code="excluded_data_failed",
                        reason_detail=f"筛选截止日 {window_end.isoformat()}：离线模式缺少覆盖 {window_start.isoformat()}..{window_end.isoformat()} 的 VALID 快照",
                    )
                )
                continue

            try:
                if stock_fetcher is not None:
                    bs_res = stock_fetcher(code, window_start, fetch_end)
                    snap_end = fetch_end
                else:
                    try:
                        if not bs_logged_in:
                            lg = bs.login()
                            _raise_if_result_error(lg, "login", "登录响应")
                            bs_logged_in = True
                        bs_res = fetch_from_baostock_in_session(
                            code, window_start, fetch_end, cal_dates=shared_cal
                        )
                    except (OSError, TimeoutError, ConnectionError, EOFError, TransientSourceError):
                        try:
                            bs.logout()
                        except Exception:
                            pass
                        bs_res = fetch_from_baostock(
                            code, window_start, fetch_end, socket_timeout=socket_timeout
                        )
                        try:
                            lg2 = bs.login()
                            _raise_if_result_error(lg2, "login", "重连登录")
                        except Exception:
                            bs_logged_in = False
                    snap_end = fetch_end

                # 若因预热区间延伸至回测期末而出现尾部退市缺口，回退仅拉选股窗口以冻结选股证据
                win_bar_dates = {b.trade_date for b in bs_res.bars if window_start <= b.trade_date <= window_end}
                full_cal_days = {d for d in bs_res.trading_calendar if window_start <= d <= snap_end}
                all_bar_dates = {b.trade_date for b in bs_res.bars if window_start <= b.trade_date <= snap_end}

                snap_id = ""
                if (
                    bs_res.security_info is not None
                    and full_cal_days
                    and not (full_cal_days - all_bar_dates)
                ):
                    meta = store.write_snapshot(
                        symbol=code,
                        start_date=window_start,
                        end_date=snap_end,
                        bars=bs_res.bars,
                        trading_calendar=bs_res.trading_calendar,
                        corp_actions=bs_res.corp_actions,
                        security_info=bs_res.security_info,
                        primary_source="baostock",
                        fallback_used=False,
                        degraded_notes=bs_res.warnings,
                        has_independent_calendar=True,
                        has_corp_actions=True,
                        has_security_status=True,
                    )
                    snap_id = meta.snapshot_id
                elif (
                    snap_end != window_end
                    and bs_res.security_info is not None
                    and not (set(window_dates) - win_bar_dates)
                ):
                    win_bars = [b for b in bs_res.bars if window_start <= b.trade_date <= window_end]
                    win_cal = [d for d in bs_res.trading_calendar if window_start <= d <= window_end]
                    win_acts = [a for a in bs_res.corp_actions if window_start <= a.ex_date <= window_end]
                    meta = store.write_snapshot(
                        symbol=code,
                        start_date=window_start,
                        end_date=window_end,
                        bars=win_bars,
                        trading_calendar=win_cal,
                        corp_actions=win_acts,
                        security_info=bs_res.security_info,
                        primary_source="baostock",
                        fallback_used=False,
                        degraded_notes=bs_res.warnings,
                        has_independent_calendar=True,
                        has_corp_actions=True,
                        has_security_status=True,
                    )
                    snap_id = meta.snapshot_id

                ev = evaluate_symbol_lowvol20(
                    symbol=code,
                    name=item.name,
                    pool_rank=item.rank,
                    segment=item.segment,
                    window_dates=window_dates,
                    security_info=bs_res.security_info,
                    bars=bs_res.bars,
                    vol_threshold=vol_threshold,
                    snapshot_id=snap_id,
                )
                evals.append(ev)
                if ev.status == "selected":
                    selected_pool_items.append(item)
            except (SourceRateLimitError,):
                raise
            except (DataIntegrityError, TransientSourceError, Exception) as exc:
                evals.append(
                    SymbolSelectionEval(
                        code=code,
                        name=item.name,
                        pool_rank=item.rank,
                        segment=item.segment,
                        status="excluded",
                        reason_code="excluded_data_failed",
                        reason_detail=str(exc),
                    )
                )
            if request_interval > 0:
                time.sleep(request_interval)
            if idx % 25 == 0 or idx == total_items:
                sel_cnt = sum(1 for ev in evals if ev.status == "selected")
                elapsed = time.monotonic() - sel_t0
                print(
                    f"[选股进度 {idx}/{total_items}] 已选={sel_cnt} | 当前={code} | 耗时={elapsed:.1f}s",
                    flush=True,
                )
    finally:
        if bs_logged_in:
            try:
                bs.logout()
            except Exception:
                pass
            socket.setdefaulttimeout(prev_timeout)

    selected_codes = sorted(ev.code for ev in evals if ev.status == "selected")
    selected_codes_sha = compute_selected_codes_sha256(selected_codes)
    reason_counts = dict(sorted(Counter(ev.reason_code for ev in evals).items()))

    # 先冻结筛选后的子池文件，以便直接使用 batch --pool pool_selected.json 独立复跑
    selected_pool_path = out_dir / "pool_selected.json"
    if selected_pool_items:
        build_frozen_pool_from_items(
            source=f"{pool.source}_lowvol{vol_window}",
            rank_type=f"{pool.rank_type}_annual_lowvol{vol_window}",
            request_params={
                "parent_pool_id": pool.pool_id,
                "strategy_spec_id": STRATEGY_SPEC_ID,
                "cutoff_date": eff_cutoff.isoformat(),
                "vol_window": vol_window,
                "vol_threshold": vol_threshold,
                "selected_codes_sha256": selected_codes_sha,
            },
            requested_limit=len(selected_pool_items),
            items=selected_pool_items,
            output_path=selected_pool_path,
            source_asof=eff_cutoff.isoformat(),
        )

    draft_selection: dict[str, Any] = {
        "schema_version": 1,
        "strategy_spec_id": STRATEGY_SPEC_ID,
        "pool_id": pool.pool_id,
        "pool_source": pool.source,
        "pool_total": len(evals),
        "backtest_start": backtest_start.isoformat(),
        "cutoff_date": eff_cutoff.isoformat(),
        "window_dates": [d.isoformat() for d in window_dates],
        "vol_window": vol_window,
        "vol_threshold": vol_threshold,
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reason_counts": reason_counts,
        "selected_count": len(selected_codes),
        "selected_codes": selected_codes,
        "selected_codes_sha256": selected_codes_sha,
        "items": [ev.to_dict() for ev in evals],
    }
    selection_id = compute_selection_id(draft_selection)
    draft_selection["selection_id"] = selection_id

    selection_json_path = out_dir / "selection.json"
    _atomic_write_text(
        selection_json_path,
        json.dumps(draft_selection, ensure_ascii=False, indent=2),
    )

    selection_csv_path = out_dir / "selection.csv"
    tmp_csv = selection_csv_path.with_suffix(".csv.tmp")
    with tmp_csv.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(
            ["pool_rank", "code", "name", "segment", "status", "reason_code", "vol20", "snapshot_id", "reason_detail"]
        )
        for ev in evals:
            writer.writerow(
                [
                    ev.pool_rank,
                    ev.code,
                    ev.name,
                    ev.segment,
                    ev.status,
                    ev.reason_code,
                    "" if ev.vol20 is None else f"{ev.vol20:.8f}",
                    ev.snapshot_id,
                    ev.reason_detail,
                ]
            )
    tmp_csv.replace(selection_csv_path)

    return {
        **draft_selection,
        "selection_json_path": str(selection_json_path),
        "selection_csv_path": str(selection_csv_path),
        "selected_pool_path": str(selected_pool_path) if selected_pool_items else None,
    }


def _percentile(sorted_vals: Sequence[float], q: float) -> Optional[float]:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _load_batch_items_by_code(run_dir: Path) -> dict[str, dict[str, Any]]:
    items_dir = run_dir / "items"
    if not items_dir.exists():
        raise FileNotFoundError(f"批量运行目录缺少 items 目录: {run_dir}")
    out: dict[str, dict[str, Any]] = {}
    for p in sorted(items_dir.glob("*.json")):
        rec = json.loads(p.read_text(encoding="utf-8"))
        out[normalize_symbol(rec["code"])] = rec
    return out


def _load_closed_trade_wins_from_run(
    run_dir: Path,
    db_path: Path,
    start_date: date,
    end_date: date,
    codes: Sequence[str],
    *,
    strategy_arg: Optional[str],
    strategy_file: Optional[str],
    selection_file: Optional[str],
    initial_cash: Decimal,
    slippage_ticks: int,
) -> tuple[int, int]:
    """对指定代码在绑定快照上离线汇总扣费后盈利平仓笔数与总平仓笔数（不改变原运行目录）。"""
    from aquant.runner import filter_bundle_window, resolve_strategy
    from aquant.engine.ledger import DailyLedgerEngine
    from aquant.models import BacktestConfig

    items_by_code = _load_batch_items_by_code(run_dir)
    store = DataStore(db_path)
    strat_kwargs = {"selection_file": selection_file} if selection_file else None
    strategy = resolve_strategy(strategy_arg, strategy_file=strategy_file, strategy_kwargs=strat_kwargs)

    wins = 0
    total_closed = 0
    engine = DailyLedgerEngine()
    for code in codes:
        rec = items_by_code.get(code)
        if not rec or rec.get("status") != "success":
            continue
        closed_n = int(rec.get("closed_trade_count") or 0)
        if closed_n == 0:
            continue
        wr = rec.get("win_rate")
        if wr is not None:
            # 可直接由 closed_trade_count 与 win_rate 精确还原整数胜场，同时核对四舍五入误差
            approx_w = int(round(float(wr) * closed_n))
            if abs(approx_w / closed_n - float(wr)) < 1e-12:
                wins += approx_w
                total_closed += closed_n
                continue

        sid = str(rec.get("snapshot_id") or "").strip()
        if not sid:
            continue
        bundle = store.load_snapshot(sid)
        bars, cal, acts = filter_bundle_window(bundle, start_date, end_date)
        cfg = BacktestConfig(
            symbol=code,
            start_date=start_date,
            end_date=end_date,
            initial_cash=initial_cash,
            slippage_ticks=slippage_ticks,
            snapshot_id=sid,
        )
        res = engine.run(
            config=cfg,
            strategy=strategy,
            bars=bars,
            corp_actions=acts,
            security_info=bundle.security_info,
            trading_calendar=cal,
        )
        total_closed += len(res.closed_trades)
        wins += sum(1 for ct in res.closed_trades if ct.net_pnl > Decimal("0"))
    return wins, total_closed


def _summarize_group(
    records: Sequence[dict[str, Any]],
    *,
    closed_wins: int,
    closed_total: int,
) -> dict[str, Any]:
    n = len(records)
    if n == 0:
        return {
            "count": 0,
            "profitable_count": 0,
            "profitable_ratio": None,
            "zero_trade_count": 0,
            "mean_net_return": None,
            "median_net_return": None,
            "median_max_drawdown": None,
            "p90_max_drawdown": None,
            "closed_trade_wins": 0,
            "closed_trade_total": 0,
            "closed_trade_win_rate": None,
        }
    rets = [float(r["net_return"]) for r in records if r.get("net_return") is not None]
    mdds = sorted(float(r["max_drawdown"]) for r in records if r.get("max_drawdown") is not None)
    profitable = sum(1 for x in rets if x > 0.0)
    zero_trades = sum(1 for r in records if int(r.get("trade_count") or 0) == 0)
    return {
        "count": n,
        "profitable_count": profitable,
        "profitable_ratio": profitable / n,
        "zero_trade_count": zero_trades,
        "mean_net_return": statistics.mean(rets) if rets else None,
        "median_net_return": statistics.median(rets) if rets else None,
        "median_max_drawdown": statistics.median(mdds) if mdds else None,
        "p90_max_drawdown": _percentile(mdds, 0.90),
        "closed_trade_wins": closed_wins,
        "closed_trade_total": closed_total,
        "closed_trade_win_rate": (closed_wins / closed_total) if closed_total > 0 else None,
    }


def compare_lowvol20_runs(
    *,
    baseline_run_dir: str | Path,
    lowvol_run_dir: str | Path,
    selection_path: str | Path,
    output_dir: str | Path,
    write_reports: bool = True,
) -> dict[str, Any]:
    """对比基线 ma_cross 与 annual_lowvol20_ma_cross_v1，执行逐股一致性断言并输出完整验收报告。"""
    base_dir = Path(baseline_run_dir).resolve()
    low_dir = Path(lowvol_run_dir).resolve()
    sel = load_and_verify_selection(selection_path)
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    base_manifest = json.loads((base_dir / "manifest.json").read_text(encoding="utf-8"))
    low_manifest = json.loads((low_dir / "manifest.json").read_text(encoding="utf-8"))
    base_items = _load_batch_items_by_code(base_dir)
    low_items = _load_batch_items_by_code(low_dir)

    if set(base_items.keys()) != set(low_items.keys()):
        raise SelectionError("基线与新策略批量运行的股票池代码集合不一致，无法配对对比。")

    sel_evals = {normalize_symbol(it["code"]): it for it in sel["items"]}
    selected_codes = set(normalize_symbol(c) for c in sel["selected_codes"])

    # 验收断言：对同一入选标的且两边均 success 的股票，逐笔回测结果必须完全一致
    mismatches: list[str] = []
    compare_fields = (
        "net_return",
        "max_drawdown",
        "trade_count",
        "buy_count",
        "sell_count",
        "closed_trade_count",
        "win_rate",
        "total_fees",
        "final_equity",
    )
    for code in sorted(selected_codes):
        b = base_items.get(code)
        l = low_items.get(code)
        if b and l and b.get("status") == "success" and l.get("status") == "success":
            for fld in compare_fields:
                if b.get(fld) != l.get(fld):
                    mismatches.append(f"{code}.{fld}: baseline={b.get(fld)!r} vs lowvol={l.get(fld)!r}")
    if mismatches:
        raise SelectionError(
            "入选标的在 ma_cross 基线与 annual_lowvol20_ma_cross_v1 之间逐股结果不一致: "
            + "; ".join(mismatches[:10])
        )

    # 统计全池计数（按基线回测结果区分 success / skipped / failed）
    all_codes = sorted(base_items.keys())
    base_status_counts = dict(sorted(Counter(base_items[c]["status"] for c in all_codes).items()))
    base_reason_counts = dict(sorted(Counter(base_items[c]["reason_code"] for c in all_codes).items()))

    comparable_codes = [
        c for c in all_codes if base_items[c]["status"] == "success" and low_items[c]["status"] == "success"
    ]
    comparable_selected = [c for c in comparable_codes if c in selected_codes]
    comparable_unselected = [c for c in comparable_codes if c not in selected_codes]
    comparable_high_vol = [
        c for c in comparable_unselected
        if sel_evals.get(c, {}).get("reason_code") == "excluded_high_vol"
    ]

    base_db = Path(base_manifest["db_path"])
    low_db = Path(low_manifest["db_path"])
    start_d = date.fromisoformat(base_manifest["start_date"])
    end_d = date.fromisoformat(base_manifest["end_date"])
    cash_d = Decimal(str(base_manifest["initial_cash"]))
    slip_i = int(base_manifest["slippage_ticks"])

    base_all_wins, base_all_closed = _load_closed_trade_wins_from_run(
        base_dir, base_db, start_d, end_d, comparable_codes,
        strategy_arg=base_manifest.get("strategy_arg"),
        strategy_file=base_manifest.get("strategy_file"),
        selection_file=base_manifest.get("selection_file"),
        initial_cash=cash_d, slippage_ticks=slip_i,
    )
    sel_wins, sel_closed = _load_closed_trade_wins_from_run(
        low_dir, low_db, start_d, end_d, comparable_selected,
        strategy_arg=low_manifest.get("strategy_arg"),
        strategy_file=low_manifest.get("strategy_file"),
        selection_file=low_manifest.get("selection_file"),
        initial_cash=cash_d, slippage_ticks=slip_i,
    )
    unsel_wins, unsel_closed = _load_closed_trade_wins_from_run(
        base_dir, base_db, start_d, end_d, comparable_unselected,
        strategy_arg=base_manifest.get("strategy_arg"),
        strategy_file=base_manifest.get("strategy_file"),
        selection_file=base_manifest.get("selection_file"),
        initial_cash=cash_d, slippage_ticks=slip_i,
    )
    hv_wins, hv_closed = _load_closed_trade_wins_from_run(
        base_dir, base_db, start_d, end_d, comparable_high_vol,
        strategy_arg=base_manifest.get("strategy_arg"),
        strategy_file=base_manifest.get("strategy_file"),
        selection_file=base_manifest.get("selection_file"),
        initial_cash=cash_d, slippage_ticks=slip_i,
    )
    low_all_wins, low_all_closed = _load_closed_trade_wins_from_run(
        low_dir, low_db, start_d, end_d, comparable_codes,
        strategy_arg=low_manifest.get("strategy_arg"),
        strategy_file=low_manifest.get("strategy_file"),
        selection_file=low_manifest.get("selection_file"),
        initial_cash=cash_d, slippage_ticks=slip_i,
    )

    grp_baseline_all = _summarize_group(
        [base_items[c] for c in comparable_codes], closed_wins=base_all_wins, closed_total=base_all_closed
    )
    grp_lowvol_selected = _summarize_group(
        [low_items[c] for c in comparable_selected], closed_wins=sel_wins, closed_total=sel_closed
    )
    grp_unselected_tradable_baseline = _summarize_group(
        [base_items[c] for c in comparable_unselected], closed_wins=unsel_wins, closed_total=unsel_closed
    )
    grp_high_vol_baseline = _summarize_group(
        [base_items[c] for c in comparable_high_vol], closed_wins=hv_wins, closed_total=hv_closed
    )
    grp_lowvol_all_cash = _summarize_group(
        [low_items[c] for c in comparable_codes], closed_wins=low_all_wins, closed_total=low_all_closed
    )

    paired_diffs = [
        float(low_items[c]["net_return"]) - float(base_items[c]["net_return"])
        for c in comparable_codes
        if low_items[c].get("net_return") is not None and base_items[c].get("net_return") is not None
    ]
    sel_prof = grp_lowvol_selected["profitable_ratio"]
    unsel_prof = grp_unselected_tradable_baseline["profitable_ratio"]
    prof_diff = (sel_prof - unsel_prof) if (sel_prof is not None and unsel_prof is not None) else None

    report_data = {
        "strategy_spec_id": STRATEGY_SPEC_ID,
        "selection_id": sel["selection_id"],
        "selected_codes_sha256": sel["selected_codes_sha256"],
        "cutoff_date": sel["cutoff_date"],
        "backtest_start": base_manifest["start_date"],
        "backtest_end": base_manifest["end_date"],
        "pool_total": len(all_codes),
        "baseline_status_counts": base_status_counts,
        "baseline_reason_counts": base_reason_counts,
        "selection_reason_counts": sel["reason_counts"],
        "comparable_count": len(comparable_codes),
        "coverage_ratio": (len(comparable_selected) / len(comparable_codes)) if comparable_codes else None,
        "selected_identity_verified": True,
        "selected_vs_unselected_profitable_ratio_diff": prof_diff,
        "paired_return_diff_all_cash_minus_baseline": {
            "mean": statistics.mean(paired_diffs) if paired_diffs else None,
            "median": statistics.median(paired_diffs) if paired_diffs else None,
            "improved": sum(1 for d in paired_diffs if d > 1e-12),
            "worsened": sum(1 for d in paired_diffs if d < -1e-12),
            "unchanged": sum(1 for d in paired_diffs if abs(d) <= 1e-12),
        },
        "groups": {
            "baseline_all_comparable": grp_baseline_all,
            "lowvol_selected": grp_lowvol_selected,
            "unselected_tradable_baseline": grp_unselected_tradable_baseline,
            "high_vol_excluded_baseline": grp_high_vol_baseline,
            "lowvol_all_comparable_with_cash": grp_lowvol_all_cash,
        },
    }

    def _pct(v: Optional[float]) -> str:
        return "无可用值" if v is None else f"{v * 100:.2f}%"

    md_lines = [
        f"# {STRATEGY_SPEC_ID} 对比验收报告",
        "",
        f"- 回测区间：`{report_data['backtest_start']} ~ {report_data['backtest_end']}` | 选股截止日：`{report_data['cutoff_date']}`",
        f"- 选股名单 `selection_id`：`{report_data['selection_id']}`",
        f"- 入选代码 `SHA-256`：`{report_data['selected_codes_sha256']}`",
        f"- 入选股逐笔回测一致性断言：**通过**（共核验 {len(comparable_selected)} 只入选可比标的）",
        "",
        "## 一、全池计数（不挑数、不隐藏跳过/失败）",
        "",
        f"- 原始入池总数：{report_data['pool_total']}",
        f"- 基线回测状态分布：`{json.dumps(base_status_counts, ensure_ascii=False)}`",
        f"- 基线原因码分布：`{json.dumps(base_reason_counts, ensure_ascii=False)}`",
        f"- 盘前选股原因码分布：`{json.dumps(sel['reason_counts'], ensure_ascii=False)}`",
        f"- 覆盖率（可比入选 / 全部可比）：{len(comparable_selected)}/{len(comparable_codes)}（{_pct(report_data['coverage_ratio'])}）",
        "",
        "## 二、分组绩效对比",
        "",
        "| 分组 | 账户数 | 盈利账户比例 | 零成交 | 净收益均值 | 净收益中位数 | 最大回撤中位数 | 最大回撤 P90 | 扣费平仓胜率（盈/总） |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for label, key in (
        ("基线 ma_cross（全部可比）", "baseline_all_comparable"),
        ("新策略入选组（运行 ma_cross）", "lowvol_selected"),
        ("未入选可交易组（基线照常交易）", "unselected_tradable_baseline"),
        ("超阈值高波组（基线照常交易）", "high_vol_excluded_baseline"),
        ("新策略全可比账户（未入选持现金）", "lowvol_all_comparable_with_cash"),
    ):
        g = report_data["groups"][key]
        prof_s = f"{g['profitable_count']}/{g['count']} ({_pct(g['profitable_ratio'])})" if g["count"] else "0/0"
        cw_s = f"{_pct(g['closed_trade_win_rate'])} ({g['closed_trade_wins']}/{g['closed_trade_total']})"
        md_lines.append(
            f"| {label} | {g['count']} | {prof_s} | {g['zero_trade_count']} | "
            f"{_pct(g['mean_net_return'])} | {_pct(g['median_net_return'])} | "
            f"{_pct(g['median_max_drawdown'])} | {_pct(g['p90_max_drawdown'])} | {cw_s} |"
        )

    pd_info = report_data["paired_return_diff_all_cash_minus_baseline"]
    md_lines.extend(
        [
            "",
            "## 三、配对与验证结论指标",
            "",
            f"- 入选组 vs 未入选可交易组 盈利账户比例差：{_pct(prof_diff)}",
            f"- 逐股配对净收益差（全池持现金 - 基线）：均值 {_pct(pd_info['mean'])}，中位数 {_pct(pd_info['median'])}（改善 {pd_info['improved']} / 恶化 {pd_info['worsened']} / 持平 {pd_info['unchanged']}）",
        ]
    )

    period_files: dict[str, str] = {}
    if write_reports:
        comp_json = out_dir / "comparison.json"
        comp_md = out_dir / "comparison.md"
        _atomic_write_text(comp_json, json.dumps(report_data, ensure_ascii=False, indent=2))
        _atomic_write_text(comp_md, "\n".join(md_lines) + "\n")
        period_files = write_lowvol20_period_reports(
            output_dir=out_dir,
            report_data=report_data,
            sel=sel,
            base_items=base_items,
            low_items=low_items,
        )
        period_files["comparison_json"] = str(comp_json)
        period_files["comparison_md"] = str(comp_md)

    return {
        **report_data,
        **period_files,
        "_bundle": {
            "report_data": report_data,
            "sel": sel,
            "base_items": base_items,
            "low_items": low_items,
        },
    }


def generate_issue9_deliverables(
    *,
    base_2025_dir: str | Path,
    low_2025_dir: str | Path,
    sel_2025_path: str | Path,
    base_2026_dir: str | Path,
    low_2026_dir: str | Path,
    sel_2026_path: str | Path,
    output_dir: str | Path,
) -> dict[str, Any]:
    """基于 2025 复现与 2026 沪深 300 样本外运行目录，生成完整 Issue #9 可交付 HTML + CSV 套件。"""
    out_dir = Path(output_dir).resolve()
    res_2025 = compare_lowvol20_runs(
        baseline_run_dir=base_2025_dir,
        lowvol_run_dir=low_2025_dir,
        selection_path=sel_2025_path,
        output_dir=out_dir,
        write_reports=False,
    )
    res_2026 = compare_lowvol20_runs(
        baseline_run_dir=base_2026_dir,
        lowvol_run_dir=low_2026_dir,
        selection_path=sel_2026_path,
        output_dir=out_dir,
        write_reports=False,
    )
    return write_combined_lowvol20_deliverable(
        output_dir=out_dir,
        in_sample_2025=res_2025["_bundle"],
        out_sample_2026=res_2026["_bundle"],
    )
