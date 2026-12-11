"""DuckDB 表结构定义（原始日线、交易日历、公司行为、证券基础信息、版本化快照）。"""

from __future__ import annotations

import duckdb

SNAPSHOT_VERIFICATION_VERSION = 2

DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS snapshots (
        snapshot_id VARCHAR PRIMARY KEY,
        symbol VARCHAR NOT NULL,
        start_date DATE NOT NULL,
        end_date DATE NOT NULL,
        cutoff_date DATE NOT NULL,
        primary_source VARCHAR NOT NULL,
        fallback_used BOOLEAN NOT NULL,
        degraded_notes VARCHAR NOT NULL,
        created_at VARCHAR NOT NULL,
        status VARCHAR NOT NULL,
        has_independent_calendar BOOLEAN,
        has_corp_actions BOOLEAN,
        has_security_status BOOLEAN,
        verification_version INTEGER
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS security_info (
        snapshot_id VARCHAR NOT NULL,
        symbol VARCHAR NOT NULL,
        name VARCHAR NOT NULL,
        exchange VARCHAR NOT NULL,
        security_type VARCHAR NOT NULL,
        board VARCHAR NOT NULL,
        ipo_date DATE,
        out_date DATE,
        PRIMARY KEY (snapshot_id, symbol)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS bars_raw (
        snapshot_id VARCHAR NOT NULL,
        symbol VARCHAR NOT NULL,
        trade_date DATE NOT NULL,
        open DECIMAL(18, 4) NOT NULL,
        high DECIMAL(18, 4) NOT NULL,
        low DECIMAL(18, 4) NOT NULL,
        close DECIMAL(18, 4) NOT NULL,
        preclose DECIMAL(18, 4),
        volume BIGINT NOT NULL,
        amount DECIMAL(20, 4) NOT NULL,
        is_suspended BOOLEAN NOT NULL,
        is_st BOOLEAN NOT NULL,
        source VARCHAR NOT NULL,
        PRIMARY KEY (snapshot_id, symbol, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trade_cal (
        snapshot_id VARCHAR NOT NULL,
        trade_date DATE NOT NULL,
        is_open BOOLEAN NOT NULL,
        PRIMARY KEY (snapshot_id, trade_date)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS corp_actions (
        snapshot_id VARCHAR NOT NULL,
        symbol VARCHAR NOT NULL,
        ex_date DATE NOT NULL,
        record_date DATE,
        pay_date DATE,
        share_listing_date DATE,
        cash_div_per_share DECIMAL(18, 6) NOT NULL,
        bonus_ratio DECIMAL(18, 6) NOT NULL,
        transfer_ratio DECIMAL(18, 6) NOT NULL,
        allotment_ratio DECIMAL(18, 6) NOT NULL,
        allotment_price DECIMAL(18, 6) NOT NULL,
        ex_ref_price DECIMAL(18, 4),
        price_factor DECIMAL(18, 8),
        action_type VARCHAR NOT NULL,
        source VARCHAR NOT NULL,
        PRIMARY KEY (snapshot_id, symbol, ex_date, action_type)
    )
    """,
)

MIGRATION_STATEMENTS = (
    "ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS has_independent_calendar BOOLEAN",
    "ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS has_corp_actions BOOLEAN",
    "ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS has_security_status BOOLEAN",
    "ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS verification_version INTEGER",
    "ALTER TABLE corp_actions ADD COLUMN IF NOT EXISTS price_factor DECIMAL(18, 8)",
)


def init_schema(conn: duckdb.DuckDBPyConnection) -> None:
    """幂等初始化并平滑升级 DuckDB 数据库表结构。"""
    for stmt in DDL_STATEMENTS:
        conn.execute(stmt)
    for stmt in MIGRATION_STATEMENTS:
        conn.execute(stmt)
