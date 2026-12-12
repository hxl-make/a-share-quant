"""冻结输入、成交关联、空组判据与交付检查。"""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from aquant.models import OrderIntent, Side
from aquant.sentiment_study import Period, attempts, by_entry_phase, load_pool, read_market, verdict
from aquant.data.store import DataStore

REPORT = Path(__file__).resolve().parents[1] / "docs/reports/issue17_sentiment"


def test_locked_universes_and_missing_snapshot(tmp_path):
    rows = load_pool(REPORT / "inputs", 2026)
    assert len(load_pool(REPORT / "inputs", 2025)) == 351
    assert len(rows) == 300 and sum(r["status"] == "success" for r in rows) == 242
    with pytest.raises(ValueError, match="匹配的本地快照"):
        read_market(DataStore(tmp_path / "absent.duckdb"), rows[0], date(2026, 1, 1), date(2026, 11, 30))
    assert not (tmp_path / "absent.duckdb").exists()
    data = (REPORT / "inputs/2026.csv").read_bytes().replace(b"000001.SZ", b"000002.SZ")
    (tmp_path / "2026.csv").write_bytes(data)
    with pytest.raises(ValueError, match="输入清单"):
        load_pool(tmp_path, 2026)


def test_keep_retry_and_end_of_period_separate():
    day, retry, last = (date(2026, 1, d) for d in (5, 6, 7))
    sell = OrderIntent("600000.SH", Side.SELL, day, sell_all=True, reason="到期")
    buy = OrderIntent("600000.SH", Side.BUY, last, reason="金叉")
    reject = SimpleNamespace(signal_date=day, trade_date=retry, side=Side.SELL, reason_code="LIMIT_DOWN_OPEN")
    fill = SimpleNamespace(signal_date=day, trade_date=last, side=Side.SELL, fill_price=10)
    result = SimpleNamespace(trades=[fill], rejections=[reject], daily_equity=[SimpleNamespace(trade_date=last)])
    events = list(attempts({}, [sell, buy], result))
    assert [(x["status"], x["attempt"]) for x in events] == [("rejected", 1), ("filled", 2), ("end", 1)]
    assert events[1]["reason"] == "到期" and events[-1]["price"] is None
    with pytest.raises(ValueError, match="未关联"):
        list(attempts({}, [buy], result))
    fill.trade_date = day
    with pytest.raises(ValueError, match="信号当日"):
        list(attempts({}, [sell], result))


@pytest.mark.parametrize("metric", ["win_rate", "mean_net_return", "profitable_ratio"])
def test_need_strict_improvement_in_both_periods(metric):
    base = dict(strategy="ma_cross", win_rate=.3, mean_net_return=.01, profitable_ratio=.4)
    better = dict(strategy="candidate", win_rate=.4, mean_net_return=.02, profitable_ratio=.5)
    periods = [SimpleNamespace(year=y, summary=[base, better.copy()]) for y in (2025, 2026)]
    assert verdict(periods, "candidate")
    assert not verdict(periods[:1], "candidate")
    assert not verdict([periods[0], periods[0]], "candidate")
    periods[1].summary[1][metric] = base[metric]
    assert not verdict(periods, "candidate")
    periods.reverse()
    assert not verdict(periods, "candidate")
    periods[0].summary[1][metric] = None
    assert not verdict(periods, "candidate")


def test_closed_trade_is_attributed_to_signal_phase():
    period = Period(2025)
    period.market = [dict(phase="发酵"), dict(phase="退潮")]
    ident = dict(strategy="ma_phase_size", code="600000.SH")
    period.signals = [
        dict(**ident, side="BUY", status="filled", phase="发酵", trade_date="2025-05-06"),
        dict(**ident, side="SELL", status="filled", phase="退潮", trade_date="2025-05-07"),
        dict(**ident, side="BUY", status="end", phase="退潮"),
    ]
    period.closed = [dict(**ident, entry_date=date(2025, 5, 6), net_pnl=123)]
    rows = {r["phase"]: r for r in by_entry_phase(period) if r["strategy"] == "ma_phase_size"}
    assert len(rows) == 7
    assert rows["发酵"]["closed_trade_wins"] == rows["发酵"]["buy_count"] == 1
    assert rows["发酵"]["net_pnl"] == 123 and rows["退潮"]["net_pnl"] == 0
    assert rows["退潮"]["buy_end"] == 1
