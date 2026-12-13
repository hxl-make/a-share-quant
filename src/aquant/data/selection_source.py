"""低波动选股使用完整自然日日历和共享会话，独立于 #37 封存的数据适配器。"""

from datetime import date
from typing import Optional, Sequence

from aquant.config import DataIntegrityError, normalize_symbol, to_baostock_code
from aquant.data.baostock_src import (
    BaoStockFetchResult,
    _consume_result_rows,
    _parse_date,
    _query_corp_actions,
    _query_raw_bars,
    _query_security_info,
    bs,
)


def _query_trade_calendar(start_str: str, end_str: str, *, symbol: str = "MARKET") -> list[date]:
    rs = bs.query_trade_dates(start_date=start_str, end_date=end_str)
    rows = _consume_result_rows(rs, "query_trade_dates")

    start = date.fromisoformat(start_str)
    end = date.fromisoformat(end_str)
    calendar: dict[date, bool] = {}
    for row in rows:
        d = _parse_date(row.get("calendar_date", ""), symbol=symbol, field_name="calendar_date")
        flag = row.get("is_trading_day")
        if d is None or not start <= d <= end or d in calendar or flag not in ("0", "1"):
            raise DataIntegrityError(symbol, d, f"交易所日历存在非法或重复的日期/开市状态: {row}")
        calendar[d] = flag == "1"
    # BaoStock 返回每个自然日。丢失一行不能解释为该日休市。
    if len(calendar) != (end - start).days + 1:
        raise DataIntegrityError(symbol, None, f"交易所日历未完整覆盖 {start}..{end}，请重新获取。")
    return sorted(d for d, is_open in calendar.items() if is_open)


def fetch_from_baostock_in_session(
    canonical_symbol: str,
    start_date: date,
    end_date: date,
    *,
    cal_dates: Optional[Sequence[date]] = None,
) -> BaoStockFetchResult:
    """在已登录的 BaoStock 会话内拉取单标的数据（供选股/预热复用长连接，避免重复 login/logout）。"""
    sym = normalize_symbol(canonical_symbol)
    bs_code = to_baostock_code(sym)
    start_str = start_date.isoformat()
    end_str = end_date.isoformat()

    sec_info = _query_security_info(sym, bs_code)
    eff_cal = (
        sorted(d for d in set(cal_dates) if start_date <= d <= end_date)
        if cal_dates is not None
        else _query_trade_calendar(start_str, end_str, symbol=sym)
    )
    bars = _query_raw_bars(sym, bs_code, start_str, end_str)
    corp_actions, action_warnings = _query_corp_actions(
        sym, bs_code, start_date, end_date, bars=bars
    )
    return BaoStockFetchResult(
        security_info=sec_info,
        bars=tuple(bars),
        trading_calendar=tuple(eff_cal),
        corp_actions=tuple(corp_actions),
        warnings=tuple(action_warnings),
    )
