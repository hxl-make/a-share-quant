"""DuckDB 本地存储管理器：短时写锁原子事务提交 + read_only=True 冻结快照读取。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Optional, Sequence
import uuid

import duckdb

from aquant.config import DataIntegrityError, normalize_symbol
from aquant.data.schema import SNAPSHOT_VERIFICATION_VERSION, init_schema
from aquant.models import CorporateAction, DailyBar, SecurityInfo


_BAR_DEC18_4_LIMIT = Decimal("100000000000000")
_BAR_AMOUNT_LIMIT = Decimal("10000000000000000")
_ACTION_DEC18_6_LIMIT = Decimal("1000000000000")
_ACTION_FACTOR_LIMIT = Decimal("10000000000")
_INT64_MAX = 9_223_372_036_854_775_807


def _validate_decimal_field(
    symbol: str,
    event_date: Optional[date],
    field_name: str,
    val: Optional[Decimal],
    abs_limit: Decimal,
    *,
    allow_negative: bool = False,
) -> None:
    if val is None:
        return
    if not isinstance(val, Decimal) or not val.is_finite():
        raise DataIntegrityError(
            symbol,
            event_date,
            f"待入库字段 {field_name}={val!r} 非有效有限十进制数，拒绝写入快照。",
        )
    if (not allow_negative and val < 0) or abs(val) >= abs_limit:
        raise DataIntegrityError(
            symbol,
            event_date,
            f"待入库字段 {field_name}={val!r} 超出存储范围（要求小于 {abs_limit}），拒绝写入快照。",
        )


@dataclass(frozen=True)
class SnapshotMetadata:
    snapshot_id: str
    symbol: str
    start_date: date
    end_date: date
    cutoff_date: date
    primary_source: str
    fallback_used: bool
    degraded_notes: tuple[str, ...]
    created_at: str
    status: str
    has_independent_calendar: Optional[bool] = None
    has_corp_actions: Optional[bool] = None
    has_security_status: Optional[bool] = None
    verification_version: Optional[int] = None


@dataclass(frozen=True)
class SnapshotBundle:
    metadata: SnapshotMetadata
    security_info: Optional[SecurityInfo]
    bars: tuple[DailyBar, ...]
    trading_calendar: tuple[date, ...]
    corp_actions: tuple[CorporateAction, ...]


def validate_snapshot_for_backtest(
    bundle: SnapshotBundle,
    symbol: str,
    start_date: date,
    end_date: date,
) -> None:
    """正式回测共用入口校验：核对标的、日期覆盖、事件/状态/独立日历完整性与缺口。"""
    sym = normalize_symbol(symbol)
    if start_date > end_date:
        raise ValueError(f"回测开始日期 ({start_date}) 不能晚于结束日期 ({end_date})。")

    meta = bundle.metadata
    meta_sym = normalize_symbol(meta.symbol)
    if meta_sym != sym:
        raise DataIntegrityError(
            sym,
            None,
            f"快照 {meta.snapshot_id} 的标的为 {meta_sym}，与请求的 {sym} 不匹配，拒绝加载。",
        )

    if bundle.security_info is None:
        raise DataIntegrityError(
            sym,
            None,
            f"快照 {meta.snapshot_id} 缺少证券基础信息（security_info），无法验证板块与状态。",
        )
    sec_sym = normalize_symbol(bundle.security_info.symbol)
    if sec_sym != sym:
        raise DataIntegrityError(
            sym,
            None,
            f"快照 {meta.snapshot_id} 证券元数据标的 ({sec_sym}) 与请求标的 ({sym}) 不一致。",
        )

    for b in bundle.bars:
        b_sym = normalize_symbol(b.symbol)
        if b_sym != sym:
            raise DataIntegrityError(
                sym,
                b.trade_date,
                f"快照 {meta.snapshot_id} 含有不匹配标的 {b_sym} 的日线记录。",
            )
    for a in bundle.corp_actions:
        a_sym = normalize_symbol(a.symbol)
        if a_sym != sym:
            raise DataIntegrityError(
                sym,
                a.ex_date,
                f"快照 {meta.snapshot_id} 含有不匹配标的 {a_sym} 的公司行为记录。",
            )

    missing_caps: list[str] = []
    unknown_caps: list[str] = []

    if meta.has_independent_calendar is False:
        missing_caps.append("独立交易所日历")
    elif meta.has_independent_calendar is None:
        unknown_caps.append("独立交易所日历核验状态未知")

    if meta.has_corp_actions is False:
        missing_caps.append("公司行为/分红除权数据")
    elif meta.has_corp_actions is None:
        unknown_caps.append("公司行为/除权因子核验状态未知")

    if meta.has_security_status is False:
        missing_caps.append("每日停牌与 ST 状态")
    elif meta.has_security_status is None:
        unknown_caps.append("每日停牌与 ST 状态核验状态未知")

    unverified_version = (
        meta.verification_version is None
        or meta.verification_version < SNAPSHOT_VERIFICATION_VERSION
    )

    if meta.status != "VALID" or meta.fallback_used or missing_caps:
        detail_parts: list[str] = []
        if missing_caps:
            detail_parts.append("缺少: " + "、".join(missing_caps))
        if unknown_caps:
            detail_parts.append("未知: " + "、".join(unknown_caps))
        if meta.degraded_notes:
            detail_parts.append("; ".join(meta.degraded_notes))
        detail_suffix = f"（{' | '.join(detail_parts)}）" if detail_parts else ""
        raise DataIntegrityError(
            sym,
            None,
            f"快照 {meta.snapshot_id}（来源={meta.primary_source}, 状态={meta.status}）"
            f"不满足正式回测完整性要求，禁止仅凭降级/价量快照生成正式盈亏报告{detail_suffix}。"
            "请恢复主源重拉完整快照或指定已有 VALID 快照。",
        )

    if unknown_caps or unverified_version:
        reason_parts: list[str] = []
        if unknown_caps:
            reason_parts.append("、".join(unknown_caps))
        if unverified_version:
            ver_desc = "缺失" if meta.verification_version is None else f"v{meta.verification_version}"
            reason_parts.append(
                f"核验版本为 {ver_desc}（要求 >= v{SNAPSHOT_VERIFICATION_VERSION}）"
            )
        reason_text = "；".join(reason_parts)
        raise DataIntegrityError(
            sym,
            None,
            f"快照 {meta.snapshot_id}（来源={meta.primary_source}, 状态={meta.status}）"
            f"属于旧版或核验状态未知的快照（{reason_text}），无法证明已完成除权参考价/复权因子、"
            "公司行为关键日期及开市日完整性核验，禁止直接生成正式回测报告。"
            "旧快照已保留供只读查看；请联网刷新重建（去掉 --offline，或执行 fetch / --refresh）生成新版快照后再离线复跑。",
        )

    if meta.start_date > start_date or meta.end_date < end_date:
        bad_date = start_date if meta.start_date > start_date else end_date
        raise DataIntegrityError(
            sym,
            bad_date,
            f"快照 {meta.snapshot_id} 覆盖区间为 {meta.start_date.isoformat()}..{meta.end_date.isoformat()}，"
            f"未覆盖请求的 {start_date.isoformat()}..{end_date.isoformat()}。",
        )

    expected_days = sorted(d for d in set(bundle.trading_calendar) if start_date <= d <= end_date)
    if not expected_days:
        raise DataIntegrityError(
            sym,
            start_date,
            f"快照 {meta.snapshot_id} 在请求区间 {start_date.isoformat()}..{end_date.isoformat()} 内无有效开市日历。",
        )

    bar_dates = {b.trade_date for b in bundle.bars if start_date <= b.trade_date <= end_date}
    missing_days = sorted(set(expected_days) - bar_dates)
    if missing_days:
        preview = ", ".join(d.isoformat() for d in missing_days[:5])
        more = f" 等共 {len(missing_days)} 天" if len(missing_days) > 5 else f"（共 {len(missing_days)} 天）"
        raise DataIntegrityError(
            sym,
            missing_days[0],
            f"快照 {meta.snapshot_id} 在请求区间 {start_date.isoformat()}..{end_date.isoformat()} 缺失已知开市日行情: {preview}{more}。",
        )


class DataStore:
    """本地单文件 DuckDB 快照仓库（读阶段始终 read_only=True，避免 Windows 文件锁冲突）。"""

    def __init__(self, db_path: str | Path = "data/aquant.duckdb") -> None:
        self.db_path = Path(db_path)

    def exists(self) -> bool:
        return self.db_path.exists()

    def has_snapshot(self, snapshot_id: str) -> bool:
        """只读检查指定 snapshot_id 是否已完整提交到 DuckDB。"""
        if not self.db_path.exists():
            return False
        conn = duckdb.connect(str(self.db_path), read_only=True)
        try:
            cols = self._table_columns(conn, "snapshots")
            if "snapshot_id" not in cols:
                return False
            row = conn.execute(
                "SELECT 1 FROM snapshots WHERE snapshot_id = ? LIMIT 1",
                [snapshot_id],
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def recover_and_verify(self) -> int:
        """父进程在无子进程写锁冲突且持有库级排他锁时，完成 WAL 恢复与只读核验。"""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = duckdb.connect(str(self.db_path), read_only=False)
        try:
            init_schema(conn)
            conn.execute("CHECKPOINT")
            row = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()

    def write_snapshot(
        self,
        symbol: str,
        start_date: date,
        end_date: date,
        bars: Sequence[DailyBar],
        trading_calendar: Sequence[date],
        corp_actions: Sequence[CorporateAction],
        security_info: Optional[SecurityInfo],
        primary_source: str,
        fallback_used: bool = False,
        degraded_notes: Sequence[str] = (),
        snapshot_id: Optional[str] = None,
        has_independent_calendar: Optional[bool] = None,
        has_corp_actions: Optional[bool] = None,
        has_security_status: Optional[bool] = None,
    ) -> SnapshotMetadata:
        """先在内存完成全量校验，再以短时写锁单事务写入 DuckDB；失败自动回滚不覆盖旧快照。"""
        sym = normalize_symbol(symbol)
        if start_date > end_date:
            raise ValueError(f"快照开始日期 ({start_date}) 不能晚于结束日期 ({end_date})。")
        if not bars:
            raise DataIntegrityError(sym, None, "待入库日线行情为空，拒绝写入快照。")

        if security_info is not None:
            sec_sym = normalize_symbol(security_info.symbol)
            if sec_sym != sym:
                raise DataIntegrityError(
                    sym,
                    None,
                    f"证券基础信息标的 ({sec_sym}) 与快照标的 ({sym}) 不一致。",
                )

        # 入库前完整性检查（标的、重复键、OHLC 合法性）
        seen_dates: set[date] = set()
        sorted_bars = sorted(bars, key=lambda b: b.trade_date)
        for b in sorted_bars:
            b_sym = normalize_symbol(b.symbol)
            if b_sym != sym:
                raise DataIntegrityError(
                    sym,
                    b.trade_date,
                    f"待入库日线标的 ({b_sym}) 与快照标的 ({sym}) 不一致。",
                )
            if b.trade_date in seen_dates:
                raise DataIntegrityError(sym, b.trade_date, "待入库日线存在重复交易日。")
            seen_dates.add(b.trade_date)
            if not b.is_suspended:
                if b.open <= 0 or b.high <= 0 or b.low <= 0 or b.close <= 0:
                    raise DataIntegrityError(sym, b.trade_date, "待入库非停牌日线存在非正价格。")
                if b.high < max(b.open, b.close, b.low) or b.low > min(b.open, b.close, b.high):
                    raise DataIntegrityError(sym, b.trade_date, "待入库日线 OHLC 高低关系异常。")
            if isinstance(b.volume, bool) or not isinstance(b.volume, int) or b.volume < 0 or b.volume > _INT64_MAX:
                raise DataIntegrityError(
                    sym,
                    b.trade_date,
                    f"待入库字段 volume={b.volume!r} 超出 BIGINT 存储范围（0..{_INT64_MAX}），拒绝写入快照。",
                )
            for fname, fval, flimit in (
                ("open", b.open, _BAR_DEC18_4_LIMIT),
                ("high", b.high, _BAR_DEC18_4_LIMIT),
                ("low", b.low, _BAR_DEC18_4_LIMIT),
                ("close", b.close, _BAR_DEC18_4_LIMIT),
                ("preclose", b.preclose, _BAR_DEC18_4_LIMIT),
                ("amount", b.amount, _BAR_AMOUNT_LIMIT),
            ):
                _validate_decimal_field(sym, b.trade_date, fname, fval, flimit)

        for a in corp_actions:
            a_sym = normalize_symbol(a.symbol)
            if a_sym != sym:
                raise DataIntegrityError(
                    sym,
                    a.ex_date,
                    f"待入库公司行为标的 ({a_sym}) 与快照标的 ({sym}) 不一致。",
                )
            for fname, fval, flimit in (
                ("cash_div_per_share", a.cash_div_per_share, _ACTION_DEC18_6_LIMIT),
                ("bonus_ratio", a.bonus_ratio, _ACTION_DEC18_6_LIMIT),
                ("transfer_ratio", a.transfer_ratio, _ACTION_DEC18_6_LIMIT),
                ("allotment_ratio", a.allotment_ratio, _ACTION_DEC18_6_LIMIT),
                ("allotment_price", a.allotment_price, _ACTION_DEC18_6_LIMIT),
                ("ex_ref_price", a.ex_ref_price, _BAR_DEC18_4_LIMIT),
                ("price_factor", a.price_factor, _ACTION_FACTOR_LIMIT),
            ):
                _validate_decimal_field(sym, a.ex_date, fname, fval, flimit, allow_negative=True)

        eff_has_cal = (not fallback_used) if has_independent_calendar is None else bool(has_independent_calendar)
        eff_has_actions = (not fallback_used) if has_corp_actions is None else bool(has_corp_actions)
        eff_has_status = (not fallback_used) if has_security_status is None else bool(has_security_status)

        unique_cal = sorted(set(trading_calendar))
        expected_open_days = [d for d in unique_cal if start_date <= d <= end_date]
        missing_days = sorted(set(expected_open_days) - seen_dates)

        notes_list = list(degraded_notes)
        if not fallback_used:
            if security_info is None:
                raise DataIntegrityError(sym, None, "正式快照缺少证券基础信息（security_info），拒绝写入 VALID 快照。")
            if not eff_has_cal or not expected_open_days:
                raise DataIntegrityError(
                    sym,
                    start_date,
                    f"正式快照缺少覆盖 {start_date.isoformat()}..{end_date.isoformat()} 的独立交易所开市日历，拒绝写入 VALID 快照。",
                )
            if not eff_has_actions:
                raise DataIntegrityError(sym, None, "正式快照缺少公司行为/除权因子完整核验结果，拒绝写入 VALID 快照。")
            if not eff_has_status:
                raise DataIntegrityError(sym, None, "正式快照缺少每日交易与 ST 状态，拒绝写入 VALID 快照。")
            if missing_days:
                preview = ", ".join(d.isoformat() for d in missing_days[:5])
                more = f" 等共 {len(missing_days)} 天" if len(missing_days) > 5 else f"（共 {len(missing_days)} 天）"
                raise DataIntegrityError(
                    sym,
                    missing_days[0],
                    f"请求区间 {start_date.isoformat()}..{end_date.isoformat()} 缺失已知开市日行情，拒绝写入 VALID 快照: {preview}{more}。",
                )
        elif missing_days:
            preview = ", ".join(d.isoformat() for d in missing_days[:5])
            notes_list.append(
                f"降级快照缺失 {len(missing_days)} 个已知开市日行情: {preview}"
            )

        cutoff_date = sorted_bars[-1].trade_date
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sid = snapshot_id or f"snap_{sym.replace('.', '_')}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"
        notes_tuple = tuple(notes_list)
        is_complete = (
            not fallback_used
            and not notes_tuple
            and eff_has_cal
            and eff_has_actions
            and eff_has_status
            and security_info is not None
            and bool(expected_open_days)
            and not missing_days
        )
        status = "VALID" if is_complete else "DEGRADED"

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = duckdb.connect(str(self.db_path), read_only=False)
        try:
            init_schema(conn)
            conn.execute("BEGIN TRANSACTION")
            try:
                conn.execute(
                    """
                    INSERT INTO snapshots (
                        snapshot_id, symbol, start_date, end_date, cutoff_date,
                        primary_source, fallback_used, degraded_notes, created_at, status,
                        has_independent_calendar, has_corp_actions, has_security_status,
                        verification_version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        sid,
                        sym,
                        start_date,
                        end_date,
                        cutoff_date,
                        primary_source,
                        fallback_used,
                        json.dumps(list(notes_tuple), ensure_ascii=False),
                        now_iso,
                        status,
                        eff_has_cal,
                        eff_has_actions,
                        eff_has_status,
                        SNAPSHOT_VERIFICATION_VERSION,
                    ],
                )

                if security_info is not None:
                    conn.execute(
                        """
                        INSERT INTO security_info (
                            snapshot_id, symbol, name, exchange, security_type, board, ipo_date, out_date
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            sid,
                            sym,
                            security_info.name,
                            security_info.exchange,
                            security_info.security_type,
                            security_info.board,
                            security_info.ipo_date,
                            security_info.out_date,
                        ],
                    )

                conn.executemany(
                    """
                    INSERT INTO bars_raw (
                        snapshot_id, symbol, trade_date, open, high, low, close, preclose,
                        volume, amount, is_suspended, is_st, source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        [
                            sid,
                            sym,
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
                        for b in sorted_bars
                    ],
                )

                if unique_cal:
                    conn.executemany(
                        "INSERT INTO trade_cal (snapshot_id, trade_date, is_open) VALUES (?, ?, ?)",
                        [[sid, d, True] for d in unique_cal],
                    )

                if corp_actions:
                    conn.executemany(
                        """
                        INSERT INTO corp_actions (
                            snapshot_id, symbol, ex_date, record_date, pay_date, share_listing_date,
                            cash_div_per_share, bonus_ratio, transfer_ratio, allotment_ratio,
                            allotment_price, ex_ref_price, price_factor, action_type, source
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        [
                            [
                                sid,
                                sym,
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
                                a.price_factor,
                                a.action_type,
                                a.source,
                            ]
                            for a in sorted(corp_actions, key=lambda x: x.ex_date)
                        ],
                    )

                conn.execute("COMMIT")
            except (
                duckdb.ConversionException,
                duckdb.OutOfRangeException,
                duckdb.InvalidInputException,
                duckdb.InvalidTypeException,
                duckdb.TypeMismatchException,
                duckdb.DataError,
            ) as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise DataIntegrityError(
                    sym,
                    None,
                    f"快照入库输入转换或数值范围异常 ({type(exc).__name__}): {exc}",
                ) from exc
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
        finally:
            conn.close()

        return SnapshotMetadata(
            snapshot_id=sid,
            symbol=sym,
            start_date=start_date,
            end_date=end_date,
            cutoff_date=cutoff_date,
            primary_source=primary_source,
            fallback_used=fallback_used,
            degraded_notes=notes_tuple,
            created_at=now_iso,
            status=status,
            has_independent_calendar=eff_has_cal,
            has_corp_actions=eff_has_actions,
            has_security_status=eff_has_status,
            verification_version=SNAPSHOT_VERIFICATION_VERSION,
        )

    @staticmethod
    def _table_columns(conn: duckdb.DuckDBPyConnection, table_name: str) -> set[str]:
        rows = conn.execute(f"PRAGMA table_info('{table_name}')").fetchall()
        return {str(r[1]) for r in rows}

    def find_latest_snapshot(
        self,
        symbol: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        prefer_valid: bool = True,
        require_valid: bool = False,
    ) -> Optional[SnapshotMetadata]:
        """以只读方式查找最新符合条件的本地快照（默认优先返回 VALID 完整快照）。"""
        if not self.db_path.exists():
            return None
        sym = normalize_symbol(symbol)
        conn = duckdb.connect(str(self.db_path), read_only=True)
        try:
            snap_cols = self._table_columns(conn, "snapshots")
            has_all_verify_cols = {
                "has_independent_calendar",
                "has_corp_actions",
                "has_security_status",
                "verification_version",
            }.issubset(snap_cols)

            if require_valid and not has_all_verify_cols:
                return None

            cal_expr = (
                "has_independent_calendar"
                if "has_independent_calendar" in snap_cols
                else "CAST(NULL AS BOOLEAN)"
            )
            act_expr = (
                "has_corp_actions"
                if "has_corp_actions" in snap_cols
                else "CAST(NULL AS BOOLEAN)"
            )
            st_expr = (
                "has_security_status"
                if "has_security_status" in snap_cols
                else "CAST(NULL AS BOOLEAN)"
            )
            ver_expr = (
                "verification_version"
                if "verification_version" in snap_cols
                else "CAST(NULL AS INTEGER)"
            )

            clauses = ["symbol = ?"]
            params: list[object] = [sym]
            if start_date is not None:
                clauses.append("start_date <= ?")
                params.append(start_date)
            if end_date is not None:
                clauses.append("end_date >= ?")
                params.append(end_date)
            if require_valid:
                clauses.append("status = 'VALID'")
                clauses.append("fallback_used = FALSE")
                clauses.append("has_independent_calendar IS TRUE")
                clauses.append("has_corp_actions IS TRUE")
                clauses.append("has_security_status IS TRUE")
                clauses.append("verification_version >= ?")
                params.append(SNAPSHOT_VERIFICATION_VERSION)

            if prefer_valid:
                if has_all_verify_cols:
                    order_sql = (
                        "ORDER BY CASE "
                        "WHEN status = 'VALID' AND fallback_used = FALSE "
                        "AND has_independent_calendar IS TRUE "
                        "AND has_corp_actions IS TRUE "
                        "AND has_security_status IS TRUE "
                        f"AND verification_version >= {SNAPSHOT_VERIFICATION_VERSION} THEN 0 "
                        "WHEN status = 'VALID' THEN 1 "
                        "ELSE 2 END, created_at DESC LIMIT 1"
                    )
                else:
                    order_sql = (
                        "ORDER BY CASE WHEN status = 'VALID' THEN 0 ELSE 1 END, created_at DESC LIMIT 1"
                    )
            else:
                order_sql = "ORDER BY created_at DESC LIMIT 1"

            sql = (
                "SELECT snapshot_id, symbol, start_date, end_date, cutoff_date, "
                "primary_source, fallback_used, degraded_notes, created_at, status, "
                f"{cal_expr}, {act_expr}, {st_expr}, {ver_expr} "
                f"FROM snapshots WHERE {' AND '.join(clauses)} "
                f"{order_sql}"
            )
            row = conn.execute(sql, params).fetchone()
            if row is None:
                return None
            return self._row_to_metadata(row)
        finally:
            conn.close()

    def load_snapshot(self, snapshot_id: str) -> SnapshotBundle:
        """以 read_only=True 读取冻结快照的全部行情、日历、公司行为与证券元数据。"""
        if not self.db_path.exists():
            raise FileNotFoundError(f"本地数据库文件不存在: {self.db_path}")

        conn = duckdb.connect(str(self.db_path), read_only=True)
        try:
            snap_cols = self._table_columns(conn, "snapshots")
            cal_expr = (
                "has_independent_calendar"
                if "has_independent_calendar" in snap_cols
                else "CAST(NULL AS BOOLEAN)"
            )
            act_expr = (
                "has_corp_actions"
                if "has_corp_actions" in snap_cols
                else "CAST(NULL AS BOOLEAN)"
            )
            st_expr = (
                "has_security_status"
                if "has_security_status" in snap_cols
                else "CAST(NULL AS BOOLEAN)"
            )
            ver_expr = (
                "verification_version"
                if "verification_version" in snap_cols
                else "CAST(NULL AS INTEGER)"
            )
            meta_row = conn.execute(
                f"""
                SELECT snapshot_id, symbol, start_date, end_date, cutoff_date,
                       primary_source, fallback_used, degraded_notes, created_at, status,
                       {cal_expr}, {act_expr}, {st_expr}, {ver_expr}
                FROM snapshots WHERE snapshot_id = ?
                """,
                [snapshot_id],
            ).fetchone()
            if meta_row is None:
                raise KeyError(f"未找到指定快照 snapshot_id={snapshot_id!r}")
            metadata = self._row_to_metadata(meta_row)

            sec_row = conn.execute(
                """
                SELECT symbol, name, exchange, security_type, board, ipo_date, out_date
                FROM security_info WHERE snapshot_id = ? AND symbol = ?
                """,
                [snapshot_id, metadata.symbol],
            ).fetchone()
            security_info = (
                SecurityInfo(
                    symbol=sec_row[0],
                    name=sec_row[1],
                    exchange=sec_row[2],
                    security_type=sec_row[3],
                    board=sec_row[4],
                    ipo_date=sec_row[5],
                    out_date=sec_row[6],
                )
                if sec_row is not None
                else None
            )

            bar_rows = conn.execute(
                """
                SELECT symbol, trade_date, open, high, low, close, preclose,
                       volume, amount, is_suspended, is_st, source
                FROM bars_raw WHERE snapshot_id = ? AND symbol = ?
                ORDER BY trade_date ASC
                """,
                [snapshot_id, metadata.symbol],
            ).fetchall()
            bars = tuple(
                DailyBar(
                    symbol=r[0],
                    trade_date=r[1],
                    open=Decimal(str(r[2])),
                    high=Decimal(str(r[3])),
                    low=Decimal(str(r[4])),
                    close=Decimal(str(r[5])),
                    preclose=Decimal(str(r[6])) if r[6] is not None else None,
                    volume=int(r[7]),
                    amount=Decimal(str(r[8])),
                    is_suspended=bool(r[9]),
                    is_st=bool(r[10]),
                    source=str(r[11]),
                )
                for r in bar_rows
            )

            cal_rows = conn.execute(
                """
                SELECT trade_date FROM trade_cal
                WHERE snapshot_id = ? AND is_open = TRUE
                ORDER BY trade_date ASC
                """,
                [snapshot_id],
            ).fetchall()
            trading_calendar = tuple(r[0] for r in cal_rows)

            act_cols = self._table_columns(conn, "corp_actions")
            has_price_factor = "price_factor" in act_cols
            if has_price_factor:
                act_rows = conn.execute(
                    """
                    SELECT symbol, ex_date, record_date, pay_date, share_listing_date,
                           cash_div_per_share, bonus_ratio, transfer_ratio, allotment_ratio,
                           allotment_price, ex_ref_price, price_factor, action_type, source
                    FROM corp_actions WHERE snapshot_id = ? AND symbol = ?
                    ORDER BY ex_date ASC
                    """,
                    [snapshot_id, metadata.symbol],
                ).fetchall()
                corp_actions = tuple(
                    CorporateAction(
                        symbol=r[0],
                        ex_date=r[1],
                        record_date=r[2],
                        pay_date=r[3],
                        share_listing_date=r[4],
                        cash_div_per_share=Decimal(str(r[5])),
                        bonus_ratio=Decimal(str(r[6])),
                        transfer_ratio=Decimal(str(r[7])),
                        allotment_ratio=Decimal(str(r[8])),
                        allotment_price=Decimal(str(r[9])),
                        ex_ref_price=Decimal(str(r[10])) if r[10] is not None else None,
                        price_factor=Decimal(str(r[11])) if r[11] is not None else None,
                        action_type=str(r[12]),
                        source=str(r[13]),
                    )
                    for r in act_rows
                )
            else:
                act_rows = conn.execute(
                    """
                    SELECT symbol, ex_date, record_date, pay_date, share_listing_date,
                           cash_div_per_share, bonus_ratio, transfer_ratio, allotment_ratio,
                           allotment_price, ex_ref_price, action_type, source
                    FROM corp_actions WHERE snapshot_id = ? AND symbol = ?
                    ORDER BY ex_date ASC
                    """,
                    [snapshot_id, metadata.symbol],
                ).fetchall()
                corp_actions = tuple(
                    CorporateAction(
                        symbol=r[0],
                        ex_date=r[1],
                        record_date=r[2],
                        pay_date=r[3],
                        share_listing_date=r[4],
                        cash_div_per_share=Decimal(str(r[5])),
                        bonus_ratio=Decimal(str(r[6])),
                        transfer_ratio=Decimal(str(r[7])),
                        allotment_ratio=Decimal(str(r[8])),
                        allotment_price=Decimal(str(r[9])),
                        ex_ref_price=Decimal(str(r[10])) if r[10] is not None else None,
                        price_factor=None,
                        action_type=str(r[11]),
                        source=str(r[12]),
                    )
                    for r in act_rows
                )

            return SnapshotBundle(
                metadata=metadata,
                security_info=security_info,
                bars=bars,
                trading_calendar=trading_calendar,
                corp_actions=corp_actions,
            )
        finally:
            conn.close()

    @staticmethod
    def _row_to_metadata(row: tuple) -> SnapshotMetadata:
        notes_raw = json.loads(row[7]) if row[7] else []
        fallback_used = bool(row[6])
        # 严禁将缺失列或迁移后 NULL 推定为已核验：统一保留 None 表示未知状态
        has_cal = None if (len(row) <= 10 or row[10] is None) else bool(row[10])
        has_act = None if (len(row) <= 11 or row[11] is None) else bool(row[11])
        has_st = None if (len(row) <= 12 or row[12] is None) else bool(row[12])
        ver = None if (len(row) <= 13 or row[13] is None) else int(row[13])
        return SnapshotMetadata(
            snapshot_id=str(row[0]),
            symbol=str(row[1]),
            start_date=row[2],
            end_date=row[3],
            cutoff_date=row[4],
            primary_source=str(row[5]),
            fallback_used=fallback_used,
            degraded_notes=tuple(str(x) for x in notes_raw),
            created_at=str(row[8]),
            status=str(row[9]),
            has_independent_calendar=has_cal,
            has_corp_actions=has_act,
            has_security_status=has_st,
            verification_version=ver,
        )
