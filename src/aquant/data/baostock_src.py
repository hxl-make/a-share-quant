"""BaoStock 免费数据源适配器（v0.1 主源：不复权日线、交易日历、证券基础信息、分红送转事件）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import time
from typing import Optional

import baostock as bs

from aquant.config import (
    DataIntegrityError,
    classify_symbol_prefix,
    normalize_symbol,
    to_baostock_code,
)
from aquant.models import CorporateAction, DailyBar, SecurityInfo


@dataclass(frozen=True)
class BaoStockFetchResult:
    security_info: SecurityInfo
    bars: tuple[DailyBar, ...]
    trading_calendar: tuple[date, ...]
    corp_actions: tuple[CorporateAction, ...]
    warnings: tuple[str, ...] = ()


def _parse_date(raw: str) -> Optional[date]:
    s = (raw or "").strip()
    if not s:
        return None
    return datetime.strptime(s, "%Y-%m-%d").date()


def _parse_decimal(raw: str, default: Optional[Decimal] = Decimal("0")) -> Optional[Decimal]:
    s = (raw or "").strip()
    if not s:
        return default
    try:
        return Decimal(s)
    except InvalidOperation:
        return default


def _parse_int_shares(raw: str) -> int:
    s = (raw or "").strip()
    if not s:
        return 0
    try:
        return int(Decimal(s))
    except (InvalidOperation, ValueError):
        return 0


def _map_security_type(bs_type: str) -> str:
    return {
        "1": "STOCK",
        "2": "INDEX",
        "3": "OTHER",
        "4": "BOND",
        "5": "ETF",
    }.get((bs_type or "").strip(), "OTHER")


def fetch_from_baostock(
    canonical_symbol: str,
    start_date: date,
    end_date: date,
    max_retries: int = 2,
    backoff_seconds: float = 1.5,
) -> BaoStockFetchResult:
    """使用 BaoStock 匿名会话拉取单标的原始日线、日历、基础信息与分红送转数据。"""
    sym = normalize_symbol(canonical_symbol)
    bs_code = to_baostock_code(sym)
    start_str = start_date.isoformat()
    end_str = end_date.isoformat()

    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            return _fetch_once(sym, bs_code, start_date, end_date, start_str, end_str)
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(backoff_seconds * (2**attempt))

    raise RuntimeError(f"BaoStock 拉取 {sym} ({start_str}..{end_str}) 失败: {last_exc}") from last_exc


def _fetch_once(
    sym: str,
    bs_code: str,
    start_date: date,
    end_date: date,
    start_str: str,
    end_str: str,
) -> BaoStockFetchResult:
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError(f"BaoStock 登录失败: {lg.error_code} {lg.error_msg}")

    try:
        # 1) 证券基础信息
        sec_info = _query_security_info(sym, bs_code)

        # 2) 交易所交易日历
        cal_dates = _query_trade_calendar(start_str, end_str)

        # 3) 原始不复权日线（adjustflag="3"）
        bars = _query_raw_bars(sym, bs_code, start_str, end_str)

        # 4) 分红送转公司行为（按自然年遍历）
        corp_actions, action_warnings = _query_corp_actions(sym, bs_code, start_date, end_date)

        return BaoStockFetchResult(
            security_info=sec_info,
            bars=tuple(bars),
            trading_calendar=tuple(cal_dates),
            corp_actions=tuple(corp_actions),
            warnings=tuple(action_warnings),
        )
    finally:
        bs.logout()


def _query_security_info(sym: str, bs_code: str) -> SecurityInfo:
    ex, inferred_board = classify_symbol_prefix(sym)
    rs = bs.query_stock_basic(code=bs_code)
    if rs.error_code != "0":
        raise RuntimeError(f"BaoStock query_stock_basic 失败: {rs.error_code} {rs.error_msg}")

    rows: list[dict[str, str]] = []
    while rs.next():
        rows.append(dict(zip(rs.fields, rs.get_row_data())))

    if not rows:
        raise DataIntegrityError(sym, None, f"BaoStock 未返回 {bs_code} 的证券基础信息。")

    row = rows[0]
    sec_type = _map_security_type(row.get("type", ""))
    board = inferred_board if sec_type == "STOCK" else "OTHER"
    return SecurityInfo(
        symbol=sym,
        name=row.get("code_name", "").strip(),
        exchange=ex,
        security_type=sec_type,
        board=board,
        ipo_date=_parse_date(row.get("ipoDate", "")),
        out_date=_parse_date(row.get("outDate", "")),
    )


def _query_trade_calendar(start_str: str, end_str: str) -> list[date]:
    rs = bs.query_trade_dates(start_date=start_str, end_date=end_str)
    if rs.error_code != "0":
        raise RuntimeError(f"BaoStock query_trade_dates 失败: {rs.error_code} {rs.error_msg}")

    dates: list[date] = []
    while rs.next():
        row = dict(zip(rs.fields, rs.get_row_data()))
        if row.get("is_trading_day") == "1":
            d = _parse_date(row.get("calendar_date", ""))
            if d is not None:
                dates.append(d)
    return sorted(set(dates))


def _query_raw_bars(sym: str, bs_code: str, start_str: str, end_str: str) -> list[DailyBar]:
    fields = "date,code,open,high,low,close,preclose,volume,amount,tradestatus,isST"
    rs = bs.query_history_k_data_plus(
        bs_code,
        fields,
        start_date=start_str,
        end_date=end_str,
        frequency="d",
        adjustflag="3",  # 3 = 不复权原始价
    )
    if rs.error_code != "0":
        raise RuntimeError(f"BaoStock query_history_k_data_plus 失败: {rs.error_code} {rs.error_msg}")

    bars: list[DailyBar] = []
    while rs.next():
        row = dict(zip(rs.fields, rs.get_row_data()))
        td = _parse_date(row.get("date", ""))
        if td is None:
            continue

        tradestatus = (row.get("tradestatus") or "").strip()
        is_st = (row.get("isST") or "").strip() == "1"
        vol = _parse_int_shares(row.get("volume", ""))
        is_suspended = (tradestatus == "0") or (vol == 0)

        op = _parse_decimal(row.get("open", ""), Decimal("0")) or Decimal("0")
        hi = _parse_decimal(row.get("high", ""), Decimal("0")) or Decimal("0")
        lo = _parse_decimal(row.get("low", ""), Decimal("0")) or Decimal("0")
        cl = _parse_decimal(row.get("close", ""), Decimal("0")) or Decimal("0")
        pre = _parse_decimal(row.get("preclose", ""), None)
        amt = _parse_decimal(row.get("amount", ""), Decimal("0")) or Decimal("0")

        bars.append(
            DailyBar(
                symbol=sym,
                trade_date=td,
                open=op,
                high=hi,
                low=lo,
                close=cl,
                preclose=pre,
                volume=vol,
                amount=amt,
                is_suspended=is_suspended,
                is_st=is_st,
                source="baostock",
            )
        )
    return sorted(bars, key=lambda b: b.trade_date)


def _query_corp_actions(
    sym: str,
    bs_code: str,
    start_date: date,
    end_date: date,
) -> tuple[list[CorporateAction], list[str]]:
    actions_by_ex: dict[date, CorporateAction] = {}
    warnings: list[str] = []

    for year in range(start_date.year, end_date.year + 1):
        rs = bs.query_dividend_data(code=bs_code, year=str(year), yearType="operate")
        if rs.error_code != "0":
            raise RuntimeError(
                f"BaoStock query_dividend_data ({year}) 失败: {rs.error_code} {rs.error_msg}"
            )
        while rs.next():
            row = dict(zip(rs.fields, rs.get_row_data()))
            ex_d = _parse_date(row.get("dividOperateDate", ""))
            if ex_d is None or ex_d < start_date or ex_d > end_date:
                continue

            rec_d = _parse_date(row.get("dividRegistDate", ""))
            pay_d = _parse_date(row.get("dividPayDate", "")) or ex_d
            list_d = _parse_date(row.get("dividStockMarketDate", "")) or ex_d

            cash_div = _parse_decimal(row.get("dividCashPsBeforeTax", ""), Decimal("0")) or Decimal("0")
            bonus_ps = _parse_decimal(row.get("dividStocksPs", ""), Decimal("0")) or Decimal("0")
            transfer_ps = _parse_decimal(row.get("dividReserveToStockPs", ""), Decimal("0")) or Decimal("0")

            if cash_div == 0 and bonus_ps == 0 and transfer_ps == 0:
                continue

            actions_by_ex[ex_d] = CorporateAction(
                symbol=sym,
                ex_date=ex_d,
                record_date=rec_d,
                pay_date=pay_d,
                share_listing_date=list_d,
                cash_div_per_share=cash_div,
                bonus_ratio=bonus_ps,
                transfer_ratio=transfer_ps,
                allotment_ratio=Decimal("0"),
                allotment_price=Decimal("0"),
                ex_ref_price=None,
                action_type="DIVIDEND_OR_SPLIT",
                source="baostock",
            )

    # 用 query_adjust_factor 交叉检查是否存在未出现在分红送转表中的其他除权事件（如配股/缩股）
    rs_adj = bs.query_adjust_factor(
        code=bs_code,
        start_date=start_date.isoformat(),
        end_date=end_date.isoformat(),
    )
    if rs_adj.error_code == "0":
        while rs_adj.next():
            row = dict(zip(rs_adj.fields, rs_adj.get_row_data()))
            ex_d = _parse_date(row.get("dividOperateDate", ""))
            if ex_d is not None and start_date <= ex_d <= end_date and ex_d not in actions_by_ex:
                # 若复权因子表中存在除权日，但分红送转表无对应记录，记录为未覆盖事件以触发引擎安全护栏
                actions_by_ex[ex_d] = CorporateAction(
                    symbol=sym,
                    ex_date=ex_d,
                    action_type="UNRESOLVED_EX_EVENT",
                    source="baostock_adjust_factor_check",
                )
                warnings.append(f"在 {ex_d.isoformat()} 检测到复权因子变动但分红送转明细缺失。")

    return sorted(actions_by_ex.values(), key=lambda a: a.ex_date), warnings
