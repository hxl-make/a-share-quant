"""BaoStock 免费数据源适配器（v0.1 主源：不复权日线、交易日历、证券基础信息、分红送转事件）。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import socket
import time
from typing import Optional, Sequence

import baostock as bs

from aquant.config import (
    DataIntegrityError,
    SourceRateLimitError,
    TransientSourceError,
    UnsupportedScopeError,
    classify_symbol_prefix,
    normalize_symbol,
    round_price,
    to_baostock_code,
)
from aquant.models import CorporateAction, DailyBar, SecurityInfo

FACTOR_QUANT = Decimal("0.00000001")


@dataclass(frozen=True)
class BaoStockFetchResult:
    security_info: SecurityInfo
    bars: tuple[DailyBar, ...]
    trading_calendar: tuple[date, ...]
    corp_actions: tuple[CorporateAction, ...]
    warnings: tuple[str, ...] = ()


def _parse_date(
    raw: str,
    *,
    symbol: str = "MARKET",
    field_name: str = "date",
    trade_date: Optional[date] = None,
) -> Optional[date]:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError as exc:
        raise DataIntegrityError(
            symbol,
            trade_date,
            f"BaoStock 字段 {field_name} 日期解析失败: {raw!r}",
        ) from exc


def _parse_decimal(
    raw: str,
    default: Optional[Decimal] = Decimal("0"),
    *,
    symbol: str = "MARKET",
    field_name: str = "decimal",
    trade_date: Optional[date] = None,
) -> Optional[Decimal]:
    s = (raw or "").strip()
    if not s:
        return default
    try:
        val = Decimal(s)
    except InvalidOperation as exc:
        raise DataIntegrityError(
            symbol,
            trade_date,
            f"BaoStock 字段 {field_name} 数值解析失败: {raw!r}",
        ) from exc
    if not val.is_finite():
        raise DataIntegrityError(
            symbol,
            trade_date,
            f"BaoStock 字段 {field_name} 数值非法（非有限数）: {raw!r}",
        )
    return val


def _parse_int_shares(
    raw: str,
    *,
    symbol: str = "MARKET",
    field_name: str = "volume",
    trade_date: Optional[date] = None,
) -> int:
    s = (raw or "").strip()
    if not s:
        return 0
    try:
        val = Decimal(s)
        if not val.is_finite():
            raise ValueError("non-finite")
        return int(val)
    except (InvalidOperation, ValueError) as exc:
        raise DataIntegrityError(
            symbol,
            trade_date,
            f"BaoStock 字段 {field_name} 股数解析失败: {raw!r}",
        ) from exc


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
    socket_timeout: Optional[float] = 30.0,
) -> BaoStockFetchResult:
    """使用 BaoStock 匿名会话拉取单标的原始日线、日历、基础信息与分红送转数据。

    注意：仅对短暂网络/连接/查询错误做有界重试；UnsupportedScopeError、DataIntegrityError
    与 SourceRateLimitError 立即上抛，绝不无谓重试等待并吞掉原始异常类别。
    """
    sym = normalize_symbol(canonical_symbol)
    bs_code = to_baostock_code(sym)
    start_str = start_date.isoformat()
    end_str = end_date.isoformat()

    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        try:
            return _fetch_once(
                sym,
                bs_code,
                start_date,
                end_date,
                start_str,
                end_str,
                socket_timeout=socket_timeout,
            )
        except (UnsupportedScopeError, DataIntegrityError, SourceRateLimitError):
            raise
        except TransientSourceError as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(backoff_seconds * (2**attempt))
        except (OSError, TimeoutError, ConnectionError, EOFError) as exc:
            last_exc = TransientSourceError(
                f"BaoStock 拉取 {sym} ({start_str}..{end_str}) 网络/通信异常: {exc}"
            )
            if attempt < max_retries:
                time.sleep(backoff_seconds * (2**attempt))
        except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
            raise DataIntegrityError(
                sym,
                None,
                f"BaoStock 返回字段解析异常: {exc}",
            ) from exc

    if isinstance(last_exc, TransientSourceError):
        raise last_exc
    raise TransientSourceError(f"BaoStock 拉取 {sym} ({start_str}..{end_str}) 失败: {last_exc}") from last_exc


def _raise_if_result_error(rs: object, query_name: str, phase: str) -> None:
    err_code = str(getattr(rs, "error_code", "") or "").strip()
    err_msg = str(getattr(rs, "error_msg", "") or "").strip()
    if err_code == "0":
        return
    combined = f"{err_code} {err_msg}".lower()
    if (
        err_code in ("403", "429")
        or "频繁" in err_msg
        or "限流" in err_msg
        or "429" in combined
        or "403" in combined
        or "rate limit" in combined
        or "too many" in combined
    ):
        raise SourceRateLimitError(
            f"BaoStock {query_name} ({phase}) 触发限流: {err_code} {err_msg}"
        )
    raise TransientSourceError(
        f"BaoStock {query_name} ({phase}) 失败: {err_code} {err_msg}"
    )


def _consume_result_rows(rs: object, query_name: str) -> list[dict[str, str]]:
    """安全遍历 BaoStock ResultData：在初始、迭代中、迭代结束统一检查 error_code/message 与限流。"""
    _raise_if_result_error(rs, query_name, "初始响应")
    rows: list[dict[str, str]] = []
    while rs.next():  # type: ignore[attr-defined]
        _raise_if_result_error(rs, query_name, "迭代中途")
        rows.append(dict(zip(rs.fields, rs.get_row_data())))  # type: ignore[attr-defined]
    # ResultData.next() 在翻页失败时会改写 error_code 并返回 False
    _raise_if_result_error(rs, query_name, "翻页迭代")
    return rows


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


def _fetch_once(
    sym: str,
    bs_code: str,
    start_date: date,
    end_date: date,
    start_str: str,
    end_str: str,
    socket_timeout: Optional[float] = 30.0,
) -> BaoStockFetchResult:
    prev_timeout = socket.getdefaulttimeout()
    if socket_timeout is not None:
        socket.setdefaulttimeout(socket_timeout)
    try:
        lg = bs.login()
        _raise_if_result_error(lg, "login", "登录响应")

        try:
            # 1) 证券基础信息
            sec_info = _query_security_info(sym, bs_code)

            # 2) 交易所交易日历
            cal_dates = _query_trade_calendar(start_str, end_str, symbol=sym)

            # 3) 原始不复权日线（adjustflag="3"）
            bars = _query_raw_bars(sym, bs_code, start_str, end_str)

            # 4) 分红送转公司行为 + 全历史后复权因子单次步进校验（不吞错误、不伪造日期）
            corp_actions, action_warnings = _query_corp_actions(
                sym, bs_code, start_date, end_date, bars=bars
            )

            return BaoStockFetchResult(
                security_info=sec_info,
                bars=tuple(bars),
                trading_calendar=tuple(cal_dates),
                corp_actions=tuple(corp_actions),
                warnings=tuple(action_warnings),
            )
        finally:
            try:
                bs.logout()
            except Exception:
                pass
    finally:
        socket.setdefaulttimeout(prev_timeout)


def _query_security_info(sym: str, bs_code: str) -> SecurityInfo:
    ex, inferred_board = classify_symbol_prefix(sym)
    rs = bs.query_stock_basic(code=bs_code)
    rows = _consume_result_rows(rs, "query_stock_basic")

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
        ipo_date=_parse_date(row.get("ipoDate", ""), symbol=sym, field_name="ipoDate"),
        out_date=_parse_date(row.get("outDate", ""), symbol=sym, field_name="outDate"),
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
    rows = _consume_result_rows(rs, "query_history_k_data_plus")

    bars: list[DailyBar] = []
    for row in rows:
        td = _parse_date(row.get("date", ""), symbol=sym, field_name="date")
        if td is None:
            continue

        tradestatus = (row.get("tradestatus") or "").strip()
        if tradestatus not in ("0", "1"):
            raise DataIntegrityError(
                sym,
                td,
                f"BaoStock 缺少有效开盘可见交易状态 tradestatus={tradestatus!r}。",
            )
        is_st_raw = (row.get("isST") or "").strip()
        if is_st_raw not in ("0", "1"):
            raise DataIntegrityError(
                sym,
                td,
                f"BaoStock 缺少有效风险警示状态 isST={is_st_raw!r}。",
            )

        is_st = is_st_raw == "1"
        vol = _parse_int_shares(row.get("volume", ""), symbol=sym, field_name="volume", trade_date=td)
        # 严格仅使用开盘前可见的 tradestatus 判断停牌，不用收盘后才齐全的全天成交量反推
        is_suspended = tradestatus == "0"

        op = _parse_decimal(row.get("open", ""), Decimal("0"), symbol=sym, field_name="open", trade_date=td) or Decimal("0")
        hi = _parse_decimal(row.get("high", ""), Decimal("0"), symbol=sym, field_name="high", trade_date=td) or Decimal("0")
        lo = _parse_decimal(row.get("low", ""), Decimal("0"), symbol=sym, field_name="low", trade_date=td) or Decimal("0")
        cl = _parse_decimal(row.get("close", ""), Decimal("0"), symbol=sym, field_name="close", trade_date=td) or Decimal("0")
        pre = _parse_decimal(row.get("preclose", ""), None, symbol=sym, field_name="preclose", trade_date=td)
        amt = _parse_decimal(row.get("amount", ""), Decimal("0"), symbol=sym, field_name="amount", trade_date=td) or Decimal("0")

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
    bars: Sequence[DailyBar] = (),
) -> tuple[list[CorporateAction], list[str]]:
    actions_by_ex: dict[date, CorporateAction] = {}
    warnings: list[str] = []

    for year in range(start_date.year, end_date.year + 1):
        rs = bs.query_dividend_data(code=bs_code, year=str(year), yearType="operate")
        rows = _consume_result_rows(rs, f"query_dividend_data({year})")
        for row in rows:
            ex_d = _parse_date(row.get("dividOperateDate", ""), symbol=sym, field_name="dividOperateDate")
            if ex_d is None or ex_d < start_date or ex_d > end_date:
                continue

            # 严禁将缺失的派息日/上市日回填为除息日：保留 None 交给正式账本校验拦截
            rec_d = _parse_date(row.get("dividRegistDate", ""), symbol=sym, field_name="dividRegistDate", trade_date=ex_d)
            pay_d = _parse_date(row.get("dividPayDate", ""), symbol=sym, field_name="dividPayDate", trade_date=ex_d)
            list_d = _parse_date(row.get("dividStockMarketDate", ""), symbol=sym, field_name="dividStockMarketDate", trade_date=ex_d)

            cash_div = _parse_decimal(row.get("dividCashPsBeforeTax", ""), Decimal("0"), symbol=sym, field_name="dividCashPsBeforeTax", trade_date=ex_d) or Decimal("0")
            bonus_ps = _parse_decimal(row.get("dividStocksPs", ""), Decimal("0"), symbol=sym, field_name="dividStocksPs", trade_date=ex_d) or Decimal("0")
            transfer_ps = _parse_decimal(row.get("dividReserveToStockPs", ""), Decimal("0"), symbol=sym, field_name="dividReserveToStockPs", trade_date=ex_d) or Decimal("0")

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
                price_factor=None,
                action_type="DIVIDEND_OR_SPLIT",
                source="baostock",
            )

    # 强制校验 query_adjust_factor（查询失败必须抛错，绝不把失败当成无事件）
    # 使用 1990-01-01..end_date 的后复权因子（backAdjustFactor 仅向前累乘，无未来前视）计算单次步进因子
    rs_adj = bs.query_adjust_factor(
        code=bs_code,
        start_date="1990-01-01",
        end_date=end_date.isoformat(),
    )
    adj_rows = _consume_result_rows(rs_adj, "query_adjust_factor")

    parsed_adj: list[tuple[date, Optional[Decimal]]] = []
    for row in adj_rows:
        ex_d = _parse_date(row.get("dividOperateDate", ""), symbol=sym, field_name="dividOperateDate")
        if ex_d is None or ex_d > end_date:
            continue
        bf = _parse_decimal(row.get("backAdjustFactor", ""), None, symbol=sym, field_name="backAdjustFactor", trade_date=ex_d)
        parsed_adj.append((ex_d, bf))
    parsed_adj.sort(key=lambda item: item[0])

    step_factor_by_ex: dict[date, Decimal] = {}
    prev_back: Optional[Decimal] = None
    for ex_d, bf in parsed_adj:
        step_f: Optional[Decimal] = None
        if bf is not None and bf > 0:
            if prev_back is not None and prev_back > 0:
                step_f = (bf / prev_back).quantize(FACTOR_QUANT, rounding=ROUND_HALF_UP)
            else:
                step_f = bf.quantize(FACTOR_QUANT, rounding=ROUND_HALF_UP)
            prev_back = bf
        if start_date <= ex_d <= end_date:
            if step_f is not None and step_f > 0:
                step_factor_by_ex[ex_d] = step_f
            # 若区间内存在实际除权变动（排除上市日 backAdjustFactor=1.0 的初始锚点）但分红送转表缺失，记录未覆盖事件
            is_ipo_anchor = step_f is not None and step_f == Decimal("1").quantize(FACTOR_QUANT)
            if ex_d not in actions_by_ex and not is_ipo_anchor:
                actions_by_ex[ex_d] = CorporateAction(
                    symbol=sym,
                    ex_date=ex_d,
                    price_factor=step_f,
                    action_type="UNRESOLVED_EX_EVENT",
                    source="baostock_adjust_factor_check",
                )
                warnings.append(f"在 {ex_d.isoformat()} 检测到复权因子变动但分红送转明细缺失。")

    # 结合当日原始行情 preclose（BaoStock 在除权日返回的交易所官方除权除息参考价）与单次步进因子回填参考价/因子
    sorted_bars = sorted(bars, key=lambda b: b.trade_date)
    bar_idx_by_date = {b.trade_date: i for i, b in enumerate(sorted_bars)}
    for ex_d, act in list(actions_by_ex.items()):
        verified_ref = act.ex_ref_price
        verified_factor = step_factor_by_ex.get(ex_d, act.price_factor)

        idx = bar_idx_by_date.get(ex_d)
        if idx is not None:
            bar_ex = sorted_bars[idx]
            if bar_ex.preclose is not None and bar_ex.preclose > 0:
                if not bar_ex.is_suspended:
                    verified_ref = round_price(bar_ex.preclose)
                elif idx > 0 and sorted_bars[idx - 1].close != bar_ex.preclose:
                    verified_ref = round_price(bar_ex.preclose)

        actions_by_ex[ex_d] = replace(
            act,
            ex_ref_price=verified_ref,
            price_factor=verified_factor,
        )

    return sorted(actions_by_ex.values(), key=lambda a: a.ex_date), warnings
