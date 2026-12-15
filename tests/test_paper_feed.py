"""模拟盘行情适配器只用本地伪响应测试，禁止单测访问行情服务。"""

import csv
import socket
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import pytest

from aquant.config import DataIntegrityError, SourceRateLimitError, TransientSourceError
from aquant.paper_feed import BaoStockFeed, bs, connection, validate_market

DAYS = [date(2026, 12, 15), date(2026, 12, 16)]


class Result:
    def __init__(self, rows=(), *, error="0", last="0"):
        self.error_code, self.last = error, last
        self.rows = iter(rows)

    def next(self):
        row = next(self.rows, None)
        if row is None:
            self.error_code = self.last
            return False
        self.fields = list(row)
        self.values = list(row.values())
        return True

    def get_row_data(self):
        return self.values


@pytest.fixture
def source(monkeypatch):
    for name in ("login", "logout", "query_trade_dates", "query_history_k_data_plus",
                 "query_hs300_stocks", "query_stock_basic", "query_dividend_data", "query_adjust_factor"):
        monkeypatch.setattr(bs, name, Mock(return_value=Result()))
    bs.query_trade_dates.return_value = Result(
        dict(calendar_date=str(d), is_trading_day="1") for d in DAYS
    )
    bs.query_stock_basic.return_value = Result([
        dict(code="sh.600000", code_name="浦发银行", ipoDate="1999-11-10", outDate="2027-01-01", type="1")
    ])
    return bs


def quotes(code="sh.600000", **changes):
    rows = [dict(code=code, date=str(d), open="10", high="10", low="10", close="10", preclose="10",
                 volume="1000", amount="10000", tradestatus="1", isST="0") for d in DAYS]
    rows[-1].update(changes)
    return rows


def test_one_login_and_timeout_even_on_failure(source):
    before = socket.getdefaulttimeout()
    feed = BaoStockFeed(timeout=17)
    during_login = []
    source.login.side_effect = lambda: during_login.append(socket.getdefaulttimeout()) or Result()
    with pytest.raises(RuntimeError, match="with"):
        feed.calendar(*DAYS)
    with pytest.raises(TimeoutError):
        with feed:
            assert during_login == [17]
            assert socket.getdefaulttimeout() == before
            source.query_trade_dates.side_effect = TimeoutError("超时")
            source.logout.return_value = Result(error="999")
            feed.calendar(*DAYS)
    assert socket.getdefaulttimeout() == before
    source.login.assert_called_once()
    source.logout.assert_called_once()


def test_rate_limit_not_retried(source):
    before = socket.getdefaulttimeout()
    source.login.return_value = Result(error="429")
    with pytest.raises(SourceRateLimitError):
        with BaoStockFeed():
            pytest.fail("登录失败必须立即停止")
    source.login.assert_called_once()
    source.query_trade_dates.assert_not_called()
    assert socket.getdefaulttimeout() == before


def test_full_calendar_and_raw_index(source):
    with BaoStockFeed() as feed:
        assert feed.calendar(*DAYS) == DAYS
        source.query_history_k_data_plus.return_value = Result(quotes("sh.000300", close="4100.0182"))
        assert feed.index(*DAYS) == {DAYS[0]: Decimal("10"), DAYS[1]: Decimal("4100.0182")}
        source.query_trade_dates.assert_called_once()
        source.query_history_k_data_plus.assert_called_once_with(
            "sh.000300", "date,code,close", start_date=str(DAYS[0]), end_date=str(DAYS[-1]),
            frequency="d", adjustflag="3",
        )


def test_incomplete_calendar_and_index_do_not_advance(source):
    with BaoStockFeed() as feed:
        source.query_trade_dates.return_value = Result([dict(calendar_date=str(DAYS[0]), is_trading_day="0")])
        with pytest.raises(DataIntegrityError, match="完整覆盖"):
            feed.calendar(*DAYS)
        source.query_trade_dates.return_value = Result(
            dict(calendar_date=str(d), is_trading_day="1") for d in DAYS
        )
        source.query_history_k_data_plus.return_value = Result(quotes("sh.000300")[:-1])
        with pytest.raises(DataIntegrityError, match="不一致"):
            feed.index(*DAYS)
        source.query_history_k_data_plus.return_value = Result(quotes("sh.000300", close="NaN"))
        with pytest.raises(DataIntegrityError, match="非有限"):
            feed.index(*DAYS)


def test_year_end_constituents(source):
    with Path("docs/reports/issue41_years/inputs/hs300_2026.csv").open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    with BaoStockFeed() as feed:
        asof = date(2025, 12, 31)
        source.query_hs300_stocks.return_value = Result(rows)
        assert feed.constituents(asof) == rows
        source.query_hs300_stocks.assert_called_once_with(date="2025-12-31")
        for bad in (rows[:-1], rows[1:] + [rows[-1]], [dict(r, updateDate="2026-01-01") for r in rows]):
            source.query_hs300_stocks.return_value = Result(bad)
            with pytest.raises(DataIntegrityError):
                feed.constituents(asof)


def test_same_session_reuses_basic_ignores_future_and_checks_dividends(source):
    source.query_history_k_data_plus.side_effect = [
        Result(quotes()[:1]),
        Result(quotes(preclose="9.7")),
    ]
    source.query_dividend_data.side_effect = [
        Result(),
        Result([
            dict(dividOperateDate=str(DAYS[1]), dividRegistDate=str(DAYS[0]), dividPayDate=str(DAYS[1]),
                 dividCashPsBeforeTax="0.30"),
            dict(dividOperateDate="2026-12-17", dividCashPsBeforeTax="0.10"),
        ]),
    ]
    with BaoStockFeed() as feed:
        feed.calendar(*DAYS)
        assert feed.market("600000.SH", DAYS[:1]).security_info.out_date is None
        result = feed.market("600000.SH", DAYS)
        assert result.trading_calendar == tuple(DAYS)
        assert [a.ex_date for a in result.corp_actions] == DAYS[1:]
        assert result.corp_actions[0].cash_div_per_share == Decimal("0.30")
        assert result.corp_actions[0].ex_ref_price == Decimal("9.70")
        source.query_stock_basic.assert_called_once()
        assert source.query_adjust_factor.call_args.kwargs["end_date"] == str(DAYS[-1])


@pytest.mark.parametrize("rows", [
    quotes()[:-1], quotes(date=str(DAYS[0])), quotes("sz.000001"), quotes(isST=""),
    quotes(volume="100.1"), quotes(amount=""), quotes(close="11"), quotes(preclose="9.7"),
])
def test_fail_closed_on_partial_or_inconsistent_market(source, rows):
    source.query_history_k_data_plus.return_value = Result(rows)
    with BaoStockFeed() as feed, pytest.raises(DataIntegrityError):
        feed.market("600000.SH", DAYS)


def test_no_silent_corporate_action_gaps(source):
    source.query_history_k_data_plus.return_value = Result(quotes())
    source.query_adjust_factor.return_value = Result([dict(dividOperateDate=str(DAYS[-1]), backAdjustFactor="1.2")])
    with BaoStockFeed() as feed, pytest.raises(DataIntegrityError, match="明细缺失"):
        feed.market("600000.SH", DAYS)


def test_pagination_error_blocks_market(source):
    source.query_history_k_data_plus.return_value = Result(quotes(), last="10002001")
    with BaoStockFeed() as feed, pytest.raises(TransientSourceError, match="翻页"):
        feed.market("600000.SH", DAYS)


def test_eof_guard_only_wraps_own_connection(source, monkeypatch):
    prior, raw = Mock(), Mock()
    monkeypatch.setattr(connection, "default_socket", prior, raising=False)
    raw.recv.side_effect = [b"part", b""]

    def login():
        connection.default_socket = raw
        return Result()

    source.login.side_effect = login
    with BaoStockFeed():
        with pytest.raises(RuntimeError, match="嵌套"):
            with BaoStockFeed():
                pytest.fail("不允许嵌套同一 SDK 全局会话")
        assert connection.default_socket.recv(8192) == b"part"
        with pytest.raises(ConnectionError, match="断开连接"):
            connection.default_socket.recv(8192)
    assert connection.default_socket is prior
    prior.close.assert_not_called()
    raw.close.assert_called_once()


def test_feed_does_not_close_another_session(source, monkeypatch):
    raw, other = Mock(), Mock()
    monkeypatch.setattr(connection, "default_socket", None, raising=False)

    def login():
        connection.default_socket = raw
        return Result()

    source.login.side_effect = login
    with pytest.raises(RuntimeError, match="其他会话"):
        with BaoStockFeed():
            connection.default_socket = other
    source.logout.assert_not_called()
    raw.close.assert_called_once()
    other.close.assert_not_called()
    assert connection.default_socket is other


def test_suspended_day_is_recorded_without_fabricating_trades(source):
    source.query_history_k_data_plus.return_value = Result(quotes(tradestatus="0", volume="0", amount="0"))
    with BaoStockFeed() as feed:
        day = feed.market("600000.SH", DAYS).bars[-1]
        assert day.is_suspended and day.volume == 0 and day.amount == 0


def test_offline_recheck_rejects_changed_bar(source):
    source.query_history_k_data_plus.return_value = Result(quotes())
    with BaoStockFeed() as feed:
        sample = feed.market("600000.SH", DAYS)
    assert validate_market(sample) == sample
    for fields in ({"high": Decimal("9")}, {"preclose": Decimal("11")}, {"amount": Decimal("NaN")}):
        changed = replace(sample.bars[-1], **fields)
        with pytest.raises(DataIntegrityError):
            validate_market(replace(sample, bars=(sample.bars[0], changed)))
