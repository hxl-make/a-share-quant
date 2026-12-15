"""#47 只读行情源。一个串行会话复用日历及证券资料，出错交给上层顺延。"""

import socket
from datetime import date
from decimal import Decimal
from itertools import pairwise

import baostock.common.context as connection

from aquant.config import DataIntegrityError, classify_symbol_prefix, normalize_symbol, to_baostock_code
from aquant.data.baostock_src import (
    BaoStockFetchResult, _consume_result_rows, _map_security_type, _parse_date, _parse_decimal,
    _query_corp_actions, _raise_if_result_error, bs,
)
from aquant.data.selection_source import _query_trade_calendar
from aquant.engine.rules import validate_corporate_action
from aquant.models import DailyBar, SecurityInfo

INDEX = "sh.000300"


def _history(code, fields, days):
    """历史查询可能成功返回空表、重复日期或未更新到截止日。"""
    rs = bs.query_history_k_data_plus(code, "date,code," + fields, start_date=str(days[0]),
                                      end_date=str(days[-1]), frequency="d", adjustflag="3")
    rows = _consume_result_rows(rs, f"query_history_k_data_plus({code})")
    if (any(row.get("code") != code for row in rows)
            or [row.get("date") for row in rows] != [str(day) for day in days]):
        raise DataIntegrityError(code, days[-1], "日线代码或日期与交易日历不一致，检查缺行、重复和更新延迟。")
    return rows


def _bar(symbol, day, row):
    if row.get("tradestatus") not in ("0", "1") or row.get("isST") not in ("0", "1"):
        raise DataIntegrityError(symbol, day, "缺少交易状态或风险警示标志。")
    suspended = row["tradestatus"] == "0"

    def number(field):
        value = _parse_decimal(row.get(field, ""), None, symbol=symbol, field_name=field, trade_date=day)
        if value is None:
            raise DataIntegrityError(symbol, day, f"缺少或无效的 {field}。")
        return value

    volume = number("volume")
    if volume != int(volume):
        raise DataIntegrityError(symbol, day, "成交量必须为整股。")
    return DailyBar(symbol, day, number("open"), number("high"), number("low"), number("close"),
                    number("preclose"), int(volume), number("amount"), suspended, row["isST"] == "1")


def validate_market(data: BaoStockFetchResult) -> BaoStockFetchResult:
    """在线下载和离线续跑使用相同的完整性检查。"""
    symbol = data.security_info.symbol
    days, bars, actions = data.trading_calendar, data.bars, data.corp_actions
    if (not days or tuple(sorted(set(days))) != days or tuple(b.trade_date for b in bars) != days
            or any(b.symbol != symbol for b in bars)):
        raise DataIntegrityError(symbol, None, "日线代码或日期不一致。")
    if data.warnings:
        raise DataIntegrityError(symbol, days[-1], " ".join(data.warnings))
    for b in bars:
        prices = (b.open, b.high, b.low, b.close, b.preclose)
        if (any(not isinstance(p, Decimal) or not p.is_finite() or p <= 0 for p in prices)
                or not b.low <= min(b.open, b.close) <= max(b.open, b.close) <= b.high):
            raise DataIntegrityError(symbol, b.trade_date, "开高低收或前收不一致。")
        if (type(b.volume) is not int or not isinstance(b.amount, Decimal) or not b.amount.is_finite()
                or b.volume < 0 or b.amount < 0 or (not b.is_suspended and (not b.volume or not b.amount))):
            raise DataIntegrityError(symbol, b.trade_date, "成交量或成交额异常。")
    ex_dates = {a.ex_date for a in actions}
    if len(ex_dates) != len(actions):
        raise DataIntegrityError(symbol, None, "同日存在重复公司行为。")
    for previous, current in pairwise(bars):
        if current.preclose != previous.close and current.trade_date not in ex_dates:
            raise DataIntegrityError(symbol, current.trade_date, "前收不连续且未提供对应的公司行为。")
    for action in actions:
        if action.symbol != symbol or action.ex_date not in days:
            raise DataIntegrityError(symbol, action.ex_date, "除权日或证券代码不符。")
        i = days.index(action.ex_date)
        validate_corporate_action(action, bars[i - 1].close if i else None)
    return data


class _Connection:
    """BaoStock 0.9.4 的收包循环只识别报文结束符，将远端提前关闭转为通信异常。"""

    def __init__(self, raw):
        self.raw = raw

    def __getattr__(self, name):
        return getattr(self.raw, name)

    def recv(self, size):
        packet = self.raw.recv(size)
        if not packet:
            raise ConnectionError("BaoStock 在报文结束之前断开连接。")
        return packet


class BaoStockFeed:
    """以 with 打开单个匿名连接，不在失败时切换行情源或自动重试。"""

    def __init__(self, timeout=30):
        self.timeout = timeout
        self._active = False

    def __enter__(self):
        if self._active or isinstance(getattr(connection, "default_socket", None), _Connection):
            raise RuntimeError("请勿嵌套登录。")
        self._basics = None
        self._calendars = {}
        self._prior = getattr(connection, "default_socket", None)
        previous_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(self.timeout)
        try:
            _raise_if_result_error(bs.login(), "login", "登录响应")
            self._active = True
        finally:
            # 只影响登录创建的新连接，不在整个会话内改写默认超时。
            socket.setdefaulttimeout(previous_timeout)
            raw = getattr(connection, "default_socket", None)
            self._socket = _Connection(raw) if raw is not None and raw is not self._prior else None
            if self._socket:
                connection.default_socket = self._socket
                if not self._active:
                    self._close()
        return self

    def _close(self):
        self._active = False
        if self._socket:
            if getattr(connection, "default_socket", None) is self._socket:
                connection.default_socket = self._prior
            self._socket.close()

    def __exit__(self, exc_type, exc, tb):
        try:
            self._check()
            _raise_if_result_error(bs.logout(), "logout", "退出响应")
        except Exception:
            # 连接中断后退出也可能失败，保留触发顺延的原始错误。
            if exc is None:
                raise
        finally:
            self._close()

    def _check(self):
        if not self._active:
            raise RuntimeError("请在 with BaoStockFeed() 内获取数据。")
        if self._socket and getattr(connection, "default_socket", None) is not self._socket:
            raise RuntimeError("BaoStock 连接已被其他会话替换。")

    def calendar(self, start: date, end: date) -> list[date]:
        self._check()
        if start > end:
            raise ValueError("日历起点晚于终点。")
        for (a, b), days in self._calendars.items():
            if a <= start and end <= b:
                return [d for d in days if start <= d <= end]
        days = _query_trade_calendar(str(start), str(end))
        self._calendars[start, end] = tuple(days)
        return days

    def index(self, start: date, end: date) -> dict[date, Decimal]:
        days = self.calendar(start, end)
        if not days:
            return {}
        closes = {}
        for day, row in zip(days, _history(INDEX, "close", days)):
            close = _parse_decimal(row.get("close", ""), None, symbol=INDEX, field_name="close", trade_date=day)
            if close is None or close <= 0:
                raise DataIntegrityError(INDEX, day, "沪深 300 收盘缺失或非正。")
            closes[day] = close
        return closes

    def constituents(self, asof: date) -> list[dict]:
        self._check()
        rows = _consume_result_rows(bs.query_hs300_stocks(date=str(asof)), "query_hs300_stocks")
        dates = {row.get("updateDate") for row in rows}
        update = _parse_date(dates.pop(), symbol=INDEX, field_name="updateDate") if len(dates) == 1 else None
        if not update or update > asof or update.year != asof.year:
            raise DataIntegrityError(INDEX, asof, "成分日期缺失、混杂或晚于查询时点。")
        if (len(rows) != 300 or len({r.get("code") for r in rows}) != 300
                or any(not r.get("code_name") or not r.get("code") or to_baostock_code(r["code"]) != r["code"]
                       for r in rows)):
            raise DataIntegrityError(INDEX, asof, "未获得 300 个完整且不重复的时点成分。")
        return rows

    def _security(self, symbol, code, end):
        if self._basics is None:
            # 同一会话只批量读取一次。当前状态不作为历史股票池筛选条件。
            rows = _consume_result_rows(bs.query_stock_basic(), "query_stock_basic")
            basics = {r["code"]: r for r in rows}
            if len(basics) != len(rows):
                raise DataIntegrityError(symbol, end, "证券资料出现重复代码。")
            self._basics = basics
        row = self._basics.get(code)
        if not row or not row.get("ipoDate") or not row.get("code_name") or not row.get("type"):
            raise DataIntegrityError(symbol, end, "缺少证券基础信息。")
        ipo = _parse_date(row["ipoDate"], symbol=symbol, field_name="ipoDate")
        out = _parse_date(row.get("outDate", ""), symbol=symbol, field_name="outDate")
        exchange, board = classify_symbol_prefix(symbol)
        return SecurityInfo(symbol, row["code_name"], exchange, _map_security_type(row["type"]), board,
                            ipo, out if out and out <= end else None)

    def market(self, symbol: str, days: list[date]) -> BaoStockFetchResult:
        self._check()
        days = list(days)
        if not days or days != sorted(set(days)) or days != self.calendar(days[0], days[-1]):
            raise ValueError(f"{symbol} 需要连续且不重复的交易所开市日。")
        symbol = normalize_symbol(symbol)
        code = to_baostock_code(symbol)
        security = self._security(symbol, code, days[-1])
        fields = "open,high,low,close,preclose,volume,amount,tradestatus,isST"
        bars = tuple(_bar(symbol, d, r) for d, r in zip(days, _history(code, fields, days)))
        actions, warnings = _query_corp_actions(symbol, code, days[0], days[-1], bars=bars)
        return validate_market(BaoStockFetchResult(security, bars, tuple(days), tuple(actions), tuple(warnings)))
