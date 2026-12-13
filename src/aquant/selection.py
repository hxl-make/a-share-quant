"""盘前低波动选股器（annual_lowvol20_ma_cross_v1）与基线对比验收模块。

规则依据 Issue #8 的定稿规格，验收与报表见 Issue #11。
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
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import csv
import hashlib
import json
import math
from pathlib import Path
import socket
import statistics
import tempfile
import time
from typing import Any, Callable, Iterator, Optional, Sequence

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
    _raise_if_result_error,
    fetch_from_baostock,
)
from aquant.data.selection_source import _query_trade_calendar, fetch_from_baostock_in_session
from aquant.data.store import DataStore
from aquant.data.schema import SNAPSHOT_VERIFICATION_VERSION
from aquant.models import DailyBar, SecurityInfo
from aquant.pools import FrozenPool, PoolItem, build_frozen_pool_from_items, load_and_verify_pool
from aquant.report.ledger_curves import replay_portfolio_nav
from aquant.report.lowvol20_html import write_combined_lowvol20_deliverable, write_lowvol20_period_reports
from aquant.report.performance_charts import distribution_rows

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


def _canonical_sha256(payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def compute_selection_id(payload_without_id: dict[str, Any]) -> str:
    return _canonical_sha256(payload_without_id)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{hashlib.sha256(text.encode('utf-8')).hexdigest()[:8]}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def _replace_selection_file(source: Path, target: Path) -> None:
    # Windows 索引器可能在一轮刚结束后短暂持有 CSV 句柄。
    for attempt in range(6):
        try:
            source.replace(target)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.05)


@contextmanager
def _stage_selection(output: Path) -> Iterator[Path]:
    """在临时目录准备整组文件，同一目录只允许一轮发布；失败时恢复上一轮。"""
    from aquant.batch import _exclusive_file_lock

    with tempfile.TemporaryDirectory(dir=output, prefix=".selection-") as directory:
        stage = Path(directory)
        yield stage
        with _exclusive_file_lock(output / ".selection.lock"):
            backups: dict[Path, Path] = {}
            published: list[Path] = []
            try:
                for name in ("pool_selected.json", "selection.csv", "selection.json"):
                    destination = output / name
                    if destination.is_dir():
                        raise IsADirectoryError(destination)
                    if destination.exists():
                        backup = stage / f"{name}.old"
                        _replace_selection_file(destination, backup)
                        backups[destination] = backup
                    source = stage / name
                    if source.exists():
                        _replace_selection_file(source, destination)
                        published.append(destination)
            except BaseException:
                for destination in published:
                    if destination not in backups:
                        destination.unlink(missing_ok=True)
                for destination, backup in backups.items():
                    _replace_selection_file(backup, destination)
                raise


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


def _check_historical_pool(pool: FrozenPool, cutoff: date) -> None:
    if pool.source != "hs300":
        return
    try:
        requested = date.fromisoformat(pool.request_params["as_of"])
        effective = date.fromisoformat(pool.source_asof or "")
    except (TypeError, KeyError, ValueError) as exc:
        raise SelectionError("沪深 300 冻结池缺少有效的 as_of 或 source_asof。") from exc
    if not effective <= requested <= cutoff:
        raise SelectionError(f"沪深 300 成分日期 {effective}、请求日 {requested} 与筛选截止日 {cutoff} 的顺序不符。")


def _check_rule(window: int, threshold: float) -> None:
    if type(window) is not int or window < 2:
        raise SelectionError("波动率窗口必须是至少 2 个交易日的整数。")
    if type(threshold) not in (float, int) or not math.isfinite(threshold) or threshold < 0:
        raise SelectionError("波动率上限必须是非负有限数。")


def validate_selection_context(
    sel: dict[str, Any],
    *,
    start_date: date,
    pool: FrozenPool | None = None,
    symbol: str | None = None,
) -> None:
    """在使用已验哈希的名单前检查时点、规则、逐股资格和股票池归属。"""
    if sel.get("strategy_spec_id") != STRATEGY_SPEC_ID or sel.get("schema_version") != 1:
        raise SelectionError("选股名单版本或策略标识不匹配。")
    if sel.get("backtest_start") != start_date.isoformat():
        raise SelectionError("冻结名单的 backtest_start 与实际回测起点不一致。")
    _check_rule(sel.get("vol_window"), sel.get("vol_threshold"))
    try:
        cutoff = date.fromisoformat(sel["cutoff_date"])
        days = [date.fromisoformat(d) for d in sel["window_dates"]]
    except (TypeError, KeyError, ValueError) as exc:
        raise SelectionError("筛选截止日或选股窗口日期无效。") from exc
    if cutoff >= start_date or len(days) != sel["vol_window"] or days != sorted(set(days)) or days[-1] != cutoff:
        raise SelectionError("选股窗口必须严格递增，结束于回测起点之前的筛选截止日。")

    items = sel.get("items")
    if not isinstance(items, list) or len(items) != sel.get("pool_total") or not sel.get("pool_id"):
        raise SelectionError("冻结选股名单缺少股票池或逐股明细不完整。")
    codes: set[str] = set()
    selected: set[str] = set()
    reasons: Counter[str] = Counter()
    for row in items:
        code = normalize_symbol(row["code"])
        reason = row.get("reason_code")
        if code in codes or code != row["code"]:
            raise SelectionError(f"冻结名单代码重复或格式错误：{code}")
        codes.add(code)
        if reason == "selected":
            selected.add(code)
        elif reason not in {
            "excluded_high_vol", "excluded_missing_history", "excluded_suspended",
            "excluded_st", "excluded_non_mainboard", "excluded_invalid_price", "excluded_data_failed",
        }:
            raise SelectionError(f"{code} 的筛选原因无效。")
        if row.get("status") != ("selected" if reason == "selected" else "excluded"):
            raise SelectionError(f"{code} 入选状态与筛选原因不一致。")
        if reason in ("selected", "excluded_high_vol"):
            value = row.get("vol20")
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise SelectionError(f"{code} 缺少有效的波动率。")
            if (value <= sel["vol_threshold"]) != (reason == "selected"):
                raise SelectionError(f"{code} 波动率与入选结论不一致。")
        reasons[reason] += 1
    if (sorted(selected) != sel.get("selected_codes") or len(selected) != sel.get("selected_count")
            or dict(reasons) != sel.get("reason_counts")
            or compute_selected_codes_sha256(sorted(selected)) != sel.get("selected_codes_sha256")):
        raise SelectionError("入选名单、计数或代码哈希与逐股筛选结果不一致。")
    if symbol is not None and normalize_symbol(symbol) not in codes:
        raise SelectionError(f"回测证券 {symbol} 未包含在冻结选股名单中。")
    if pool is None:
        return
    _check_historical_pool(pool, cutoff)
    actual = {item.code for item in pool.items}
    if pool.pool_id == sel["pool_id"]:
        if actual != codes:
            raise SelectionError("母池与选股明细的代码集合不一致。")
        return
    params = pool.request_params
    matches_selection = (
        params.get("parent_pool_id") == sel["pool_id"]
        and actual == selected
        and all(params.get(k) == sel[k] for k in (
            "strategy_spec_id", "cutoff_date", "selected_codes_sha256", "vol_window", "vol_threshold"
        ))
    )
    if not matches_selection:
        raise SelectionError("批量回测股票池与选股母池或冻结子池不匹配。")


def _load_offline_calendar(db_path: Path, start_date: date, end_date: date, window_size: int) -> list[date]:
    if not db_path.exists():
        return []
    import duckdb

    conn = duckdb.connect(str(db_path), read_only=True)
    try:
        if "has_independent_calendar" not in DataStore._table_columns(conn, "snapshots"):
            return []
        # 独立日历的请求区间包括休市日。只有日线记录，无法证明两个缓存片段之间是否开市。
        rows = conn.execute(
            """
            WITH trading_days AS (
                SELECT snapshot_id, trade_date FROM trade_cal WHERE is_open
            )
            SELECT DISTINCT s.start_date, s.end_date, c.trade_date, b.trade_date
            FROM trading_days c FULL JOIN bars_raw b USING (snapshot_id, trade_date)
            JOIN snapshots s ON s.snapshot_id = COALESCE(c.snapshot_id, b.snapshot_id)
            WHERE COALESCE(c.trade_date, b.trade_date) BETWEEN ? AND ?
              AND COALESCE(c.trade_date, b.trade_date) BETWEEN s.start_date AND s.end_date
              AND s.status = 'VALID' AND s.has_independent_calendar IS TRUE
              AND s.fallback_used = FALSE AND s.verification_version >= ?
            """,
            [start_date, end_date, SNAPSHOT_VERIFICATION_VERSION],
        ).fetchall()
    finally:
        conn.close()
    if any(cal != bar for _, _, cal, bar in rows):
        raise SelectionError("离线交易所日历与快照行情日期不一致，请重新获取完整日历。")
    days = sorted({cal for _, _, cal, _ in rows})
    if len(days) >= window_size:
        spans = {(a, b) for a, b, _, _ in rows}
        day = days[-window_size]
        while day <= end_date:
            if day.weekday() < 5 and not any(a <= day <= b for a, b in spans):
                raise SelectionError(f"离线交易所日历未覆盖 {day}，无法确认连续选股窗口。")
            day += timedelta(days=1)
    return days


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
    upper = backtest_start - timedelta(days=1)
    if cutoff_date is not None and cutoff_date >= backtest_start:
        raise SelectionError(
            f"选股截止日 ({cutoff_date}) 必须严格早于回测开始日 ({backtest_start})。"
        )
    lookback_start = upper - timedelta(days=max(120, window_size * 5))

    cal_dates: list[date] = []
    if offline:
        if db_path is None:
            raise SelectionError("离线模式解析选股交易日历需要提供 --db。")
        cal_dates = _load_offline_calendar(db_path, lookback_start, upper, window_size)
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
    if cutoff_date is not None and cutoff_date != window[-1]:
        raise SelectionError(f"选股截止日 {cutoff_date} 与回测前最后一个交易日 {window[-1]} 不一致。")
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

    rets: list[Decimal] = []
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
        cl, pc = b.close, b.preclose
        if not (cl.is_finite() and pc.is_finite() and cl > 0 and pc > 0):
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
        rets.append(cl / pc - 1)

    variance = statistics.variance(rets)
    vol20 = float(variance.sqrt())

    # 与十进制阈值的平方比较，避免恰等于 3% 的股票因浮点舍入被剔除。
    if variance <= Decimal(str(vol_threshold)) ** 2:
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
    _check_rule(vol_window, vol_threshold)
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
    _check_historical_pool(pool, eff_cutoff)
    window_start = window_dates[0]
    window_end = window_dates[-1]
    fetch_end = prefetch_end if (prefetch_end is not None and prefetch_end > window_end) else window_end

    evals: list[SymbolSelectionEval] = []
    selected_pool_items: list[PoolItem] = []
    prefetch_errors: dict[str, str] = {}
    shared_cal: list[date] | None = None
    prev_timeout = socket.getdefaulttimeout()
    bs_logged_in = False

    def fetch(code: str, end: date) -> BaoStockFetchResult:
        nonlocal bs_logged_in, shared_cal
        if stock_fetcher is not None:
            return stock_fetcher(code, window_start, end)
        try:
            if not bs_logged_in:
                socket.setdefaulttimeout(socket_timeout)
                _raise_if_result_error(bs.login(), "login", "登录响应")
                bs_logged_in = True
            if end > window_end and shared_cal is None:
                shared_cal = _query_trade_calendar(window_start.isoformat(), end.isoformat())
            return fetch_from_baostock_in_session(
                code, window_start, end, cal_dates=window_dates if end == window_end else shared_cal
            )
        except (OSError, EOFError, TransientSourceError):
            if bs_logged_in:
                bs_logged_in = False
                bs.logout()
            return fetch_from_baostock(code, window_start, end, socket_timeout=socket_timeout)

    def evaluate(item: PoolItem) -> SymbolSelectionEval:
        code = item.code
        args = dict(
            symbol=code, name=item.name, pool_rank=item.rank, segment=item.segment,
            window_dates=window_dates, vol_threshold=vol_threshold,
        )
        ex, board = classify_symbol_prefix(code)
        if ex not in ("SH", "SZ") or board != "MAINBOARD":
            return evaluate_symbol_lowvol20(**args, security_info=None, bars=())

        cached = store.find_latest_snapshot(code, start_date=window_start, end_date=window_end, require_valid=True)
        if not offline and fetch_end > window_end and (cached is None or cached.end_date < fetch_end):
            # 较长的回测期仅用于预取。未来下载失败、退市或分红异常都不能改变筛选时点的资格。
            try:
                result = fetch(code, fetch_end)
                if not set(window_dates).issubset(result.trading_calendar):
                    raise SelectionError("预取日历缺少选股窗口交易日。")
                meta = store.write_snapshot(
                    symbol=code, start_date=window_start, end_date=fetch_end,
                    bars=result.bars, trading_calendar=result.trading_calendar,
                    corp_actions=result.corp_actions, security_info=result.security_info,
                    primary_source="baostock", degraded_notes=result.warnings,
                )
                if meta.status != "VALID":
                    prefetch_errors[code] = "；".join(result.warnings) or "预取行情降级"
                elif cached is None:
                    cached = meta
            except SourceRateLimitError:
                raise
            except Exception as exc:
                prefetch_errors[code] = str(exc)
            if request_interval > 0:
                time.sleep(request_interval)

        if cached is not None:
            bundle = store.load_snapshot(cached.snapshot_id)
            return evaluate_symbol_lowvol20(
                **args, security_info=bundle.security_info, bars=bundle.bars, snapshot_id=cached.snapshot_id
            )
        if offline:
            raise FileNotFoundError(f"离线模式缺少覆盖 {window_start}..{window_end} 的 VALID 快照")

        result = fetch(code, window_end)
        if request_interval > 0:
            time.sleep(request_interval)
        evaluation = evaluate_symbol_lowvol20(**args, security_info=result.security_info, bars=result.bars)
        if evaluation.reason_code in ("excluded_missing_history", "excluded_invalid_price"):
            return evaluation
        if set(result.trading_calendar) != set(window_dates):
            raise SelectionError("数据源返回的日历与选股窗口不一致。")
        meta = store.write_snapshot(
            symbol=code, start_date=window_start, end_date=backtest_start - timedelta(days=1),
            bars=result.bars, trading_calendar=result.trading_calendar,
            corp_actions=result.corp_actions, security_info=result.security_info,
            primary_source="baostock", degraded_notes=result.warnings,
        )
        return replace(evaluation, snapshot_id=meta.snapshot_id)

    try:
        for item in pool.items:
            try:
                ev = evaluate(item)
            except SourceRateLimitError:
                raise
            except (OSError, EOFError, ValueError, TransientSourceError, DataIntegrityError) as exc:
                ev = SymbolSelectionEval(
                    code=item.code, name=item.name, pool_rank=item.rank, segment=item.segment,
                    status="excluded", reason_code="excluded_data_failed",
                    reason_detail=f"筛选截止日 {window_end}，资格取数失败：{exc}",
                )
            evals.append(ev)
            if ev.status == "selected":
                selected_pool_items.append(item)
            if len(evals) % 25 == 0 or len(evals) == len(pool.items):
                print(f"[选股进度 {len(evals)}/{len(pool.items)}] 已选={len(selected_pool_items)} | 当前={item.code}", flush=True)
    finally:
        try:
            if bs_logged_in:
                bs.logout()
        finally:
            socket.setdefaulttimeout(prev_timeout)

    selected_codes = sorted(ev.code for ev in evals if ev.status == "selected")
    selected_codes_sha = compute_selected_codes_sha256(selected_codes)
    reason_counts = dict(sorted(Counter(ev.reason_code for ev in evals).items()))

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
    validate_selection_context(draft_selection, start_date=backtest_start, pool=pool)

    selected_pool_path = out_dir / "pool_selected.json"
    selection_json_path = out_dir / "selection.json"
    selection_csv_path = out_dir / "selection.csv"
    with _stage_selection(out_dir) as stage:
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
                output_path=stage / selected_pool_path.name,
                source_asof=eff_cutoff.isoformat(),
            )
        (stage / selection_json_path.name).write_text(
            json.dumps(draft_selection, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
        )

        with (stage / selection_csv_path.name).open("w", encoding="utf-8-sig", newline="") as f:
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

    return {
        **draft_selection,
        "prefetch_errors": prefetch_errors,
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


def _read_comparison_run(
    run_dir: Path, strategy_name: str, sel: dict[str, Any]
) -> tuple[FrozenPool, dict[str, Any], dict[str, dict[str, Any]]]:
    """逐批验证冻结母池、策略角色与参数，读取完整的终态记录。"""
    # 策略本身依赖本模块，延迟导入以避免循环引用。只加载项目内的两种策略。
    from aquant.strategies.annual_lowvol20_ma_cross import AnnualLowVol20MaCrossStrategy
    from aquant.strategies.ma_cross import MaCrossStrategy

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("status") != "completed":
        raise SelectionError(f"{run_dir} 批次尚未完成。")
    is_lowvol = strategy_name == STRATEGY_SPEC_ID
    if manifest.get("strategy_name") != strategy_name or bool(manifest.get("has_frozen_selection")) != is_lowvol:
        raise SelectionError(f"{run_dir} 的策略角色不一致，应为 {strategy_name}。")

    pool = load_and_verify_pool(run_dir / "pool_frozen.json")
    if pool.pool_id != manifest.get("pool_id") or pool.pool_id != sel["pool_id"]:
        raise SelectionError(f"{run_dir} 与选股名单的冻结母池不一致。")
    validate_selection_context(sel, start_date=date.fromisoformat(manifest["start_date"]), pool=pool)

    if is_lowvol:
        strategy = AnnualLowVol20MaCrossStrategy(selection_file=run_dir / "selection_frozen.json")
        if strategy.selection_id != sel["selection_id"]:
            raise SelectionError("传入的选股名单与回测冻结的 selection_id 不一致。")
        source = "annual_lowvol20_ma_cross.py"
    else:
        strategy = MaCrossStrategy()
        source = "ma_cross.py"
    detail = manifest["fingerprint_detail"]
    if _canonical_sha256(detail) != manifest["fingerprint"]:
        raise SelectionError(f"{run_dir} 的配置指纹校验失败。")
    fields = ("pool_id", "start_date", "end_date", "initial_cash", "slippage_ticks",
              "strategy_name", "strategy_params", "engine_version")
    for key in fields:
        if detail[key] != manifest[key]:
            raise SelectionError(f"{run_dir} 的 {key} 与配置指纹不一致。")
    strategy_file = Path(__file__).parent / "strategies" / source
    if (manifest["strategy_params"] != strategy.params()
            or detail["strategy_source_hash"] != hashlib.sha256(strategy_file.read_bytes()).hexdigest()):
        raise SelectionError(f"{run_dir} 的策略源码或参数与 {strategy_name} 不一致。")

    ranks = {item.code: item.rank for item in pool.items}
    records: dict[str, dict[str, Any]] = {}
    for path in sorted((run_dir / "items").glob("*.json")):
        rec = json.loads(path.read_text(encoding="utf-8"))
        code = rec["code"]
        if code in records or code not in ranks or rec.get("pool_rank") != ranks[code]:
            raise SelectionError(f"{path} 代码重复或与冻结池序号不一致。")
        if rec.get("status") not in ("success", "skipped", "failed") or rec.get("snapshot_commit_unverified"):
            raise SelectionError(f"{path} 尚未完成或快照提交未核实。")
        records[code] = rec
    if records.keys() != ranks.keys():
        raise SelectionError(f"{run_dir} 缺少逐股记录，无法核对全池计数。")
    return pool, manifest, records


def _check_success_record(record: dict[str, Any], cash: Decimal) -> None:
    code = record["code"]
    digest = record.get("ledger_sha256") or ""
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise SelectionError(f"{code} 缺少有效的账本摘要，请用当前版本重跑批次。")
    if not record.get("snapshot_id") or record["snapshot_id"] != record.get("bound_snapshot_id"):
        raise SelectionError(f"{code} 的快照未绑定或与实际回测快照不一致。")

    for field in ("trade_count", "buy_count", "sell_count", "closed_trade_count",
                  "closed_trade_wins", "rejection_count", "trading_days"):
        value = record.get(field)
        if type(value) is not int or value < 0:
            raise SelectionError(f"{code} 的 {field} 缺失或无效。")
    closed, wins = record["closed_trade_count"], record["closed_trade_wins"]
    win_rate = wins / closed if closed else None
    if (record["trade_count"] != record["buy_count"] + record["sell_count"]
            or not wins <= closed <= record["sell_count"] or record["win_rate"] != win_rate):
        raise SelectionError(f"{code} 的成交、平仓笔数与胜率不一致。")
    equity = float(record["final_equity"])
    expected_return = (equity - float(cash)) / float(cash)
    if (not math.isfinite(equity) or record["net_return"] != expected_return
            or not math.isfinite(record["max_drawdown"]) or not math.isfinite(float(record["total_fees"]))):
        raise SelectionError(f"{code} 的收益与期末净值不一致，或回撤、费用缺失。")


def _verify_pair(
    base: dict[str, Any], low: dict[str, Any], *, selected: bool, cash: Decimal
) -> None:
    # 与 batch --replay 逐项使用同一口径，包括成交及每日净值的账本摘要。
    from aquant.batch import _REPLAY_COMPARE_FIELDS

    code = base["code"]
    if base["status"] != low["status"] or base["reason_code"] != low["reason_code"]:
        raise SelectionError(f"{code} 两批终态或原因码不一致，请先对齐批次。")
    if base["status"] != "success":
        return
    _check_success_record(base, cash)
    _check_success_record(low, cash)
    if base["snapshot_id"] != low["snapshot_id"]:
        raise SelectionError(f"{code} 两批绑定的 snapshot_id 不一致。")
    if selected:
        for field in _REPLAY_COMPARE_FIELDS:
            if base[field] != low[field]:
                raise SelectionError(f"入选标的 {code} 的 {field} 不一致。")
    elif (low["trade_count"] or low["rejection_count"] or low["net_return"] or low["max_drawdown"]
          or Decimal(low["total_fees"]) != 0 or Decimal(low["final_equity"]) != cash):
        raise SelectionError(f"{code} 未入选却有交易、费用或净值变动，无法按全现金账户统计。")


def _summarize_group(records: Sequence[dict[str, Any]], comparable_count: int) -> dict[str, Any]:
    n = len(records)
    rets = [r["net_return"] for r in records]
    mdds = sorted(r["max_drawdown"] for r in records)
    profitable = sum(x > 0 for x in rets)
    closed_total = sum(r["closed_trade_count"] for r in records)
    closed_wins = sum(r["closed_trade_wins"] for r in records)
    return {
        "count": n,
        "group_coverage_ratio": n / comparable_count if comparable_count else None,
        "profitable_count": profitable,
        "profitable_ratio": profitable / n if n else None,
        "zero_trade_count": sum(r["trade_count"] == 0 for r in records),
        "mean_net_return": statistics.mean(rets) if rets else None,
        "median_net_return": statistics.median(rets) if rets else None,
        "median_max_drawdown": statistics.median(mdds) if mdds else None,
        "p90_max_drawdown": _percentile(mdds, 0.90),
        "closed_trade_wins": closed_wins,
        "closed_trade_total": closed_total,
        "closed_trade_win_rate": closed_wins / closed_total if closed_total else None,
    }


def compare_lowvol20_runs(
    *,
    baseline_run_dir: str | Path,
    lowvol_run_dir: str | Path,
    selection_path: str | Path,
    output_dir: str | Path,
    write_reports: bool = True,
    prepare_charts: bool = False,
) -> dict[str, Any]:
    """对比基线 ma_cross 与 annual_lowvol20_ma_cross_v1，执行逐股一致性断言并输出完整验收报告。"""
    base_dir = Path(baseline_run_dir).resolve()
    low_dir = Path(lowvol_run_dir).resolve()
    sel = load_and_verify_selection(selection_path)
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    pool, base_manifest, base_items = _read_comparison_run(base_dir, "ma_cross", sel)
    _, low_manifest, low_items = _read_comparison_run(low_dir, STRATEGY_SPEC_ID, sel)
    # 核对两批使用的手续费、撮合、复权口径以及交易区间。策略本身分别按角色验证。
    for key in ("start_date", "end_date", "initial_cash", "slippage_ticks", "engine_version", "module_hashes"):
        if base_manifest["fingerprint_detail"][key] != low_manifest["fingerprint_detail"][key]:
            raise SelectionError(f"基线与低波策略批次的 {key} 不一致。")

    all_codes = sorted(base_items)
    sel_evals = {row["code"]: row for row in sel["items"]}
    selected_codes = set(sel["selected_codes"])
    cash = Decimal(base_manifest["initial_cash"])
    comparable_codes = []
    unresolved_codes = []
    for code in all_codes:
        base, low = base_items[code], low_items[code]
        _verify_pair(base, low, selected=code in selected_codes, cash=cash)
        if base["status"] == "success":
            # 筛选期取数失败并不能证明该股高波动；即使后续回测有行情，也要另列。
            if sel_evals[code]["reason_code"] == "excluded_data_failed":
                unresolved_codes.append(code)
            else:
                comparable_codes.append(code)

    comparable_selected = [c for c in comparable_codes if c in selected_codes]
    comparable_unselected = [c for c in comparable_codes if c not in selected_codes]
    comparable_high_vol = [c for c in comparable_unselected if sel_evals[c]["reason_code"] == "excluded_high_vol"]
    n = len(comparable_codes)
    # 表格和排序曲线共享账户集合。未入选组使用基线业绩，含现金口径使用整个低波动批次。
    accounts = {
        "baseline_all_comparable": [base_items[c] for c in comparable_codes],
        "lowvol_selected": [low_items[c] for c in comparable_selected],
        "unselected_tradable_baseline": [base_items[c] for c in comparable_unselected],
        "high_vol_excluded_baseline": [base_items[c] for c in comparable_high_vol],
        "lowvol_all_comparable_with_cash": [low_items[c] for c in comparable_codes],
    }
    groups = {key: _summarize_group(rows, n) for key, rows in accounts.items()}
    curves = None
    if write_reports or prepare_charts:
        curves = {
            "nav": replay_portfolio_nav(
                base_manifest=base_manifest, low_manifest=low_manifest,
                base_items=base_items, low_items=low_items,
                comparable_codes=comparable_codes, selected_codes=selected_codes,
            ),
            "distribution": distribution_rows(accounts),
        }

    base_status_counts = dict(Counter(r["status"] for r in base_items.values()))
    base_reason_counts = dict(Counter(r["reason_code"] for r in base_items.values()))
    paired_diffs = [low_items[c]["net_return"] - base_items[c]["net_return"] for c in comparable_codes]
    sel_prof = groups["lowvol_selected"]["profitable_ratio"]
    unsel_prof = groups["unselected_tradable_baseline"]["profitable_ratio"]
    prof_diff = (sel_prof - unsel_prof) if (sel_prof is not None and unsel_prof is not None) else None

    report_data = {
        "strategy_spec_id": STRATEGY_SPEC_ID,
        "selection_id": sel["selection_id"],
        "selected_codes_sha256": sel["selected_codes_sha256"],
        "cutoff_date": sel["cutoff_date"],
        "vol_window": sel["vol_window"],
        "vol_threshold": sel["vol_threshold"],
        "backtest_start": base_manifest["start_date"],
        "backtest_end": base_manifest["end_date"],
        "initial_cash": base_manifest["initial_cash"],
        "slippage_ticks": base_manifest["slippage_ticks"],
        "pool_id": pool.pool_id,
        "pool_source": pool.source,
        "source_asof": pool.source_asof,
        "pool_total": len(all_codes),
        "baseline_status_counts": base_status_counts,
        "baseline_reason_counts": base_reason_counts,
        "lowvol_status_counts": dict(Counter(r["status"] for r in low_items.values())),
        "lowvol_reason_counts": dict(Counter(r["reason_code"] for r in low_items.values())),
        "selection_unresolved_codes": unresolved_codes,
        "selection_reason_counts": sel["reason_counts"],
        "comparable_count": len(comparable_codes),
        "coverage_ratio": (len(comparable_selected) / len(comparable_codes)) if comparable_codes else None,
        "selected_identity_verified": True if comparable_selected else None,
        "selected_vs_unselected_profitable_ratio_diff": prof_diff,
        "paired_return_diff_all_cash_minus_baseline": {
            "mean": statistics.mean(paired_diffs) if paired_diffs else None,
            "median": statistics.median(paired_diffs) if paired_diffs else None,
            "improved": sum(1 for d in paired_diffs if d > 1e-12),
            "worsened": sum(1 for d in paired_diffs if d < -1e-12),
            "unchanged": sum(1 for d in paired_diffs if abs(d) <= 1e-12),
        },
        "groups": groups,
    }

    def _pct(v: Optional[float]) -> str:
        return "无可用值" if v is None else f"{v * 100:.2f}%"

    identity_text = "通过" if comparable_selected else "无入选可比样本"
    md_lines = [
        f"# {STRATEGY_SPEC_ID} 对比验收报告",
        "",
        f"- 回测区间：`{report_data['backtest_start']} ~ {report_data['backtest_end']}` | 选股截止日：`{report_data['cutoff_date']}`",
        f"- 选股名单 `selection_id`：`{report_data['selection_id']}`",
        f"- 入选代码 `SHA-256`：`{report_data['selected_codes_sha256']}`",
        f"- 入选股成交与每日净值摘要核验：**{identity_text}**（{len(comparable_selected)} 只入选可比标的）",
        "",
        "## 一、全池计数（不挑数、不隐藏跳过/失败）",
        "",
        f"- 原始入池总数：{report_data['pool_total']}",
        f"- 基线回测状态分布：`{json.dumps(base_status_counts, ensure_ascii=False)}`",
        f"- 基线原因码分布：`{json.dumps(base_reason_counts, ensure_ascii=False)}`",
        f"- 资格未核实、单列的双侧成功账户：{len(unresolved_codes)} 只",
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

    bundle = dict(report_data=report_data, sel=sel, base_items=base_items, low_items=low_items, curves=curves)
    period_files: dict[str, str] = {}
    if write_reports:
        comp_json = out_dir / "comparison.json"
        comp_md = out_dir / "comparison.md"
        _atomic_write_text(comp_json, json.dumps(report_data, ensure_ascii=False, indent=2))
        _atomic_write_text(comp_md, "\n".join(md_lines) + "\n")
        period_files = write_lowvol20_period_reports(output_dir=out_dir, **bundle)
        period_files["comparison_json"] = str(comp_json)
        period_files["comparison_md"] = str(comp_md)

    return {
        **report_data,
        **period_files,
        "_bundle": bundle,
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
    original_scan_2025: str | Path | None = None,
) -> dict[str, Any]:
    """基于 2025 复现与 2026 沪深 300 样本外运行目录，生成两期 HTML 和 CSV 报表。"""
    out_dir = Path(output_dir).resolve()
    res_2025 = compare_lowvol20_runs(
        baseline_run_dir=base_2025_dir,
        lowvol_run_dir=low_2025_dir,
        selection_path=sel_2025_path,
        output_dir=out_dir,
        write_reports=False,
        prepare_charts=True,
    )
    res_2026 = compare_lowvol20_runs(
        baseline_run_dir=base_2026_dir,
        lowvol_run_dir=low_2026_dir,
        selection_path=sel_2026_path,
        output_dir=out_dir,
        write_reports=False,
        prepare_charts=True,
    )
    for period in (res_2025, res_2026):
        rule = period["_bundle"]["sel"]
        if rule["vol_window"] != DEFAULT_VOL_WINDOW or rule["vol_threshold"] != DEFAULT_VOL_THRESHOLD:
            raise SelectionError("两期验证须固定 20 个交易日及 3% 阈值。")
    return write_combined_lowvol20_deliverable(
        output_dir=out_dir,
        in_sample_2025=res_2025["_bundle"],
        out_sample_2026=res_2026["_bundle"],
        original_scan_2025=original_scan_2025,
    )
