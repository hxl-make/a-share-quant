"""冻结输入、成交关联、空组判据与交付检查。"""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from aquant.models import OrderIntent, Side
from aquant.ma_study import attempts, load_index, load_pool, read_market, verdict
from aquant.data.store import DataStore

REPORT = Path(__file__).resolve().parents[1] / "docs/reports/issue15_ma"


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



def test_index_is_offline_by_default_and_changes_fail_closed(tmp_path, monkeypatch):
    import hashlib
    from decimal import Decimal
    from aquant import ma_study

    original = "trade_date,close\n2025-01-02,3820.3952\n"
    index = tmp_path / "cache/index.csv"
    monkeypatch.setattr(ma_study, "INDEX_SHA", hashlib.sha256(original.encode()).hexdigest())
    monkeypatch.setattr(ma_study, "fetch_index", lambda: original)
    with pytest.raises(ValueError, match="缺少沪深"):
        load_index(index)
    assert not index.exists()
    prices = load_index(index, fetch_missing=True)
    assert prices == {date(2025, 1, 2): Decimal("3820.3952")}
    assert index.read_bytes() == original.encode()
    index.write_bytes(original.replace("\n", "\r\n").encode("utf-8-sig"))
    assert load_index(index) == prices
    index.write_bytes(original.replace("3820", "3821").encode())
    with pytest.raises(ValueError, match="冻结文件"):
        load_index(index, fetch_missing=True)


@pytest.mark.parametrize("values", ["0", "-1.4", "NaN", "Infinity", "1\n2025-01-02,1"])
def test_reject_invalid_or_duplicate_index_days(tmp_path, monkeypatch, values):
    import hashlib
    from aquant import ma_study

    content = f"trade_date,close\n2025-01-02,{values}\n"
    monkeypatch.setattr(ma_study, "INDEX_SHA", hashlib.sha256(content.encode()).hexdigest())
    monkeypatch.setattr(ma_study, "fetch_index", lambda: content)
    with pytest.raises(ValueError, match="重复或价格无效"):
        load_index(tmp_path / "index.csv", fetch_missing=True)
    assert not (tmp_path / "index.csv").exists()
