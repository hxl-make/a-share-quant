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
from aquant.data.schema import init_schema
from aquant.models import CorporateAction, DailyBar, SecurityInfo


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


@dataclass(frozen=True)
class SnapshotBundle:
    metadata: SnapshotMetadata
    security_info: Optional[SecurityInfo]
    bars: tuple[DailyBar, ...]
    trading_calendar: tuple[date, ...]
    corp_actions: tuple[CorporateAction, ...]


class DataStore:
    """本地单文件 DuckDB 快照仓库（读阶段始终 read_only=True，避免 Windows 文件锁冲突）。"""

    def __init__(self, db_path: str | Path = "data/aquant.duckdb") -> None:
        self.db_path = Path(db_path)

    def exists(self) -> bool:
        return self.db_path.exists()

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
    ) -> SnapshotMetadata:
        """先在内存完成全量校验，再以短时写锁单事务写入 DuckDB；失败自动回滚不覆盖旧快照。"""
        sym = normalize_symbol(symbol)
        if not bars:
            raise DataIntegrityError(sym, None, "待入库日线行情为空，拒绝写入快照。")

        # 入库前完整性检查（重复键、OHLC 合法性）
        seen_dates: set[date] = set()
        sorted_bars = sorted(bars, key=lambda b: b.trade_date)
        for b in sorted_bars:
            if b.trade_date in seen_dates:
                raise DataIntegrityError(sym, b.trade_date, "待入库日线存在重复交易日。")
            seen_dates.add(b.trade_date)
            if not b.is_suspended:
                if b.open <= 0 or b.high <= 0 or b.low <= 0 or b.close <= 0:
                    raise DataIntegrityError(sym, b.trade_date, "待入库非停牌日线存在非正价格。")
                if b.high < max(b.open, b.close, b.low) or b.low > min(b.open, b.close, b.high):
                    raise DataIntegrityError(sym, b.trade_date, "待入库日线 OHLC 高低关系异常。")

        cutoff_date = sorted_bars[-1].trade_date
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        sid = snapshot_id or f"snap_{sym.replace('.', '_')}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid.uuid4().hex[:6]}"
        notes_tuple = tuple(degraded_notes)
        status = "DEGRADED" if (fallback_used or notes_tuple) else "VALID"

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
                        primary_source, fallback_used, degraded_notes, created_at, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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

                unique_cal = sorted(set(trading_calendar))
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
                            allotment_price, ex_ref_price, action_type, source
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                                a.action_type,
                                a.source,
                            ]
                            for a in sorted(corp_actions, key=lambda x: x.ex_date)
                        ],
                    )

                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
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
        )

    def find_latest_snapshot(
        self,
        symbol: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        prefer_valid: bool = True,
    ) -> Optional[SnapshotMetadata]:
        """以只读方式查找最新符合条件的本地快照（默认优先返回 VALID 完整快照）。"""
        if not self.db_path.exists():
            return None
        sym = normalize_symbol(symbol)
        conn = duckdb.connect(str(self.db_path), read_only=True)
        try:
            clauses = ["symbol = ?"]
            params: list[object] = [sym]
            if start_date is not None:
                clauses.append("start_date <= ?")
                params.append(start_date)
            if end_date is not None:
                clauses.append("end_date >= ?")
                params.append(end_date)
            order_sql = (
                "ORDER BY CASE WHEN status = 'VALID' THEN 0 ELSE 1 END, created_at DESC LIMIT 1"
                if prefer_valid
                else "ORDER BY created_at DESC LIMIT 1"
            )
            sql = (
                "SELECT snapshot_id, symbol, start_date, end_date, cutoff_date, "
                "primary_source, fallback_used, degraded_notes, created_at, status "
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
            meta_row = conn.execute(
                """
                SELECT snapshot_id, symbol, start_date, end_date, cutoff_date,
                       primary_source, fallback_used, degraded_notes, created_at, status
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
        return SnapshotMetadata(
            snapshot_id=str(row[0]),
            symbol=str(row[1]),
            start_date=row[2],
            end_date=row[3],
            cutoff_date=row[4],
            primary_source=str(row[5]),
            fallback_used=bool(row[6]),
            degraded_notes=tuple(str(x) for x in notes_raw),
            created_at=str(row[8]),
            status=str(row[9]),
        )
