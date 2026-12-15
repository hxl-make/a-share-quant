"""模拟行情测试。只用构造的开市日、股票和指数，不联网。"""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal as D
import json

import pytest

from aquant import paper, paper_inputs
from aquant.data.baostock_src import BaoStockFetchResult
from aquant.models import DailyBar, SecurityInfo
from aquant.years_data import constituents

START = paper.START
POOL = {f"60000{i}.SH": f"股票{i}" for i in range(7)}


class Source:
    def __init__(self, fail=None):
        self.fail = fail
        self.calls = []
        self.days = [START + timedelta(days=i) for i in range(-55, 36)
                     if (START + timedelta(days=i)).weekday() < 5]
        self.days.remove(date(2027, 1, 1))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def calendar(self, start, end):
        return [d for d in self.days if start <= d <= end]

    def index(self, start, end):
        return {d: D(4000 + self.days.index(d)) for d in self.calendar(start, end)}

    def constituents(self, asof):
        assert asof == date(2026, 12, 31)
        return [{"code": "sh.600008", "code_name": "新增", "updateDate": str(asof)}]

    def market(self, symbol, days):
        self.calls.append((symbol, list(days)))
        if self.fail == symbol:
            raise TimeoutError(f"缺 {symbol}")
        security = SecurityInfo(symbol, symbol, "SH", "STOCK", "MAINBOARD", date(2010, 1, 1))

        def price(day):
            changes = {14: "9.70", 15: "10.40", 16: "10.20", 17: "10.00", 18: "9.50"}
            if symbol == "600002.SH" and day.month == 12:
                return D(changes.get(day.day, "10"))
            return D("10")

        bars = []
        for d in days:
            prior, close = price(self.days[self.days.index(d) - 1]), price(d)
            opening = D("9.99") if d == date(2026, 12, 16) else close
            bars.append(DailyBar(symbol, d, opening, max(opening, close), min(opening, close), close,
                                 prior, 100000, close * 100000, source="synthetic"))
        return BaoStockFetchResult(security, tuple(bars), tuple(days), ())


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(paper_inputs, "universe",
                        lambda rows, year: POOL if year == 2026 else {**POOL, "600008.SH": "新增"})
    return Source()


def apply(root, source, day):
    return paper.update(root, through=day, source=lambda: source)[1]


def test_partial_download_resume_daily_and_idempotency(tmp_path, small):
    small.fail = "600004.SH"
    with pytest.raises(TimeoutError):
        apply(tmp_path, small, START)
    assert not list((tmp_path / "days").iterdir())
    small.fail = None
    small.calls.clear()
    first = apply(tmp_path, small, START)
    assert len(small.calls) == 3 and len(first["pending"]) == 1
    assert first["equity"] == 100000 and not first["trades"]
    before = (tmp_path / "days/2026-12-15/account.json").read_bytes()
    small.calls.clear()
    today = START + timedelta(days=1)
    second = apply(tmp_path, small, today)
    assert second["trades"][0]["side"] == "BUY"
    assert all(days == [today] for _, days in small.calls)
    small.calls.clear()
    assert paper.encode(apply(tmp_path, small, today)) == paper.encode(second)
    assert not small.calls
    assert before == (tmp_path / "days/2026-12-15/account.json").read_bytes()


def test_resume_matches_batch_and_offline_recovery(tmp_path, small):
    stop = date(2026, 12, 22)
    direct = apply(tmp_path, small, stop)
    root = tmp_path / "step"
    root.mkdir()
    for day in small.calendar(START, stop):
        split = apply(root, small, day)
    assert any(t["side"] == "SELL" for p in (root / "days").glob("*/account.json")
               for t in json.loads(p.read_text(encoding="utf-8"))["trades"])
    assert paper.encode(direct) == paper.encode(split)
    _, account = paper.update(root, through=stop, offline=True, source=None)
    assert paper.encode(account) == paper.encode(split)
    with (root / "days/2026-12-16/input.json").open("a") as stream:
        stream.write(" ")
    with pytest.raises(ValueError, match="校验失败"):
        paper.update(root, through=stop, offline=True, source=None)


def test_cross_year_and_new_stock_warmup(tmp_path, small):
    apply(tmp_path, small, date(2026, 12, 31))
    frame = json.loads((tmp_path / "days/2026-12-31/input.json").read_text(encoding="utf-8"))
    assert frame["next_pool"] == small.constituents(date(2026, 12, 31))
    small.calls.clear()
    day = date(2027, 1, 4)
    account = apply(tmp_path, small, day)
    assert str(account["date"]) == str(day)
    assert {s: len(days) for s, days in small.calls} == {**dict.fromkeys(POOL, 1), "600008.SH": 21}


def test_missing_index_stops_and_cli_records_failure(tmp_path, small, monkeypatch):
    small.index = lambda a, b: {}
    with pytest.raises(ValueError, match="指数"):
        apply(tmp_path, small, START)
    assert not small.calls
    monkeypatch.setattr(paper, "clock", lambda: datetime(2026, 12, 15, 17, tzinfo=paper.CST))
    original = paper.update
    monkeypatch.setattr(paper, "update", lambda *a, **kw: original(*a, **kw, source=lambda: small))
    args = ["--root", str(tmp_path), "--dry-run", str(START), str(START)]
    assert paper.main(args) == 2
    status = json.loads(next(tmp_path.glob("dry-*/status.json")).read_text(encoding="utf-8"))
    assert not status["ok"] and status["last_committed"] is None
    assert not (tmp_path / "live").exists()


def test_universe_snapshot_and_membership():
    rows = constituents(2026)
    names = paper_inputs.universe(rows, 2026)
    assert len(names) == 245 and "601059.SH" not in names
    with pytest.raises(ValueError):
        paper_inputs.universe(rows[:-1], 2026)
    with pytest.raises(ValueError):
        paper_inputs.universe(rows, 2027)
    with pytest.raises(ValueError):
        paper_inputs.universe([*rows[:-1], rows[0]], 2026)


def test_short_or_missing_feed_stops_without_removing_a_symbol(tmp_path, small):
    market = small.market

    def missing(symbol, days):
        data = market(symbol, days)
        return replace(data, bars=data.bars[:-1])

    small.market = missing
    with pytest.raises(ValueError, match="不完整"):
        apply(tmp_path, small, START)
    assert not list((tmp_path / "days").iterdir())


def test_detect_lost_tail_without_replaying_it(tmp_path, small):
    day = date(2026, 12, 16)
    apply(tmp_path, small, day)
    (tmp_path / "days" / str(day)).rename(tmp_path / "saved")
    small.calls.clear()
    with pytest.raises(ValueError, match="禁止倒退"):
        apply(tmp_path, small, day)
    assert not small.calls


def test_detect_changed_target_or_cross_batch_gap(tmp_path, small):
    first = apply(tmp_path, small, START)
    second = date(2026, 12, 16)
    apply(tmp_path, small, second)
    history, _, _ = paper.restore(tmp_path, START, paper.END, False)
    first["pending"][0]["target_weight"] = D("0.16")
    with pytest.raises(ValueError, match="委托不一致"):
        paper.check_prior(history.result, [first])
    original = small.market

    def wrong_previous(symbol, days):
        item = original(symbol, days)
        return replace(item, bars=(replace(item.bars[0], preclose=D("8")),))

    small.market = wrong_previous
    with pytest.raises(ValueError, match="跨批次前收"):
        apply(tmp_path, small, date(2026, 12, 17))
    assert not (tmp_path / "days/2026-12-17").exists()


def test_weekend_does_not_create_report_or_order(tmp_path, small):
    friday = apply(tmp_path, small, date(2026, 12, 18))
    small.calls.clear()
    weekend = apply(tmp_path, small, date(2026, 12, 20))
    assert paper.encode(friday) == paper.encode(weekend)
    assert not small.calls
    assert len(list((tmp_path / "days").iterdir())) == 4


def test_account_lock_prevents_concurrent_runs(tmp_path):
    with paper.exclusive(tmp_path), pytest.raises(OSError):
        with paper.exclusive(tmp_path):
            pytest.fail("重复锁不应成功")
    with paper.exclusive(tmp_path):
        pass


def test_daily_cli_before_close_restart_and_isolation(tmp_path, small, monkeypatch, capsys):
    today = datetime(2026, 12, 15, 15, 30, tzinfo=paper.CST)
    monkeypatch.setattr(paper, "clock", lambda: today)
    original = paper.update
    monkeypatch.setattr(paper, "update", lambda *a, **kw: original(*a, **kw, source=lambda: small))
    args = ["--root", str(tmp_path)]
    assert paper.main(args) == 0
    assert not json.loads(capsys.readouterr().out)["new_days"]
    assert not small.calls
    today += timedelta(hours=1)
    assert paper.main(args) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["new_days"] == [str(START)] and not status["dry_run"]
    assert paper.main(args + ["--dry-run", str(START), str(START)]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"]
    assert paper.main(args + ["--offline"]) == 0
    assert not json.loads(capsys.readouterr().out)["new_days"]
    assert len(list(tmp_path.glob("*/days/*/account.json"))) == 2


def test_departures_only_follow_unsettled_cash_or_holdings(small):
    from aquant.engine.portfolio import PortfolioResult
    history = paper_inputs.History()
    history.days = [date(2027, 1, 4)]
    history.names[2027] = {"one": "现有"}
    history.result = PortfolioResult(
        holdings=[dict(date=history.days[-1], symbol="two")],
        dividends=[dict(symbol="three", gross_cash_amount=D("1"), settled_date=None),
                   dict(symbol="four", gross_cash_amount=D("0"), settled_date=None),
                   dict(symbol="five", gross_cash_amount=D("1"), settled_date=history.days[-1])])
    assert history.required(2027) == {"one", "two", "three"}


def test_late_posting_is_labelled_and_immutable(tmp_path, small, monkeypatch):
    now = datetime(2026, 12, 17, 17, 15, tzinfo=paper.CST)
    monkeypatch.setattr(paper, "clock", lambda: now)
    day = date(2026, 12, 16)
    late = apply(tmp_path, small, day)
    assert late["delayed"]
    report = tmp_path / "days/2026-12-16/report.md"
    archived = report.read_bytes()
    assert "延后补账" in archived.decode()
    assert not apply(tmp_path, small, now.date())["delayed"]
    assert report.read_bytes() == archived


def test_no_unannounced_membership_change_or_index_revision(tmp_path, small):
    apply(tmp_path, small, START)
    original = small.index
    small.index = lambda a, b: {**original(a, b), a: D("1234.00")}
    with pytest.raises(ValueError, match="指数前收"):
        apply(tmp_path, small, date(2026, 12, 16))
    small.index = original
    real_calendar = small.calendar
    small.calendar = lambda a, b: [d for d in real_calendar(a, b) if d != START]
    with pytest.raises(ValueError, match="首个信号日"):
        apply(tmp_path, small, date(2026, 12, 16))


def test_cache_damage_never_passes_as_a_valid_quote(tmp_path, small):
    small.fail = "600003.SH"
    with pytest.raises(TimeoutError):
        apply(tmp_path, small, START)
    small.fail = None
    path = next((tmp_path / "downloads").glob("*/*.json"))
    record = json.loads(path.read_text(encoding="utf-8"))
    record["data"]["bars"][-1]["close"] = "222"
    path.write_text(json.dumps(record), encoding="utf-8")
    with pytest.raises(ValueError, match="缓存损坏"):
        apply(tmp_path, small, START)
    assert not (tmp_path / "head.json").exists()
