"""低波动筛选的时点、日历覆盖、数值边界和可选预取。"""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import pytest

from aquant.config import DataIntegrityError
from aquant.data import selection_source
from aquant.data.baostock_src import BaoStockFetchResult
from aquant.data.store import DataStore
from aquant.models import DailyBar, SecurityInfo
from aquant.pools import PoolFetchError, fetch_and_freeze_pool, load_and_verify_pool
from aquant.selection import (
    SelectionError,
    evaluate_symbol_lowvol20,
    resolve_prestart_window_dates,
    run_annual_lowvol20_selection,
    validate_selection_context,
)


START = date(2026, 1, 1)
DAYS = [date(2025, 12, n) for n in range(4, 32) if date(2025, 12, n).weekday() < 5]
SEC = SecurityInfo("600000.SH", "浦发银行", "SH", "STOCK", "MAINBOARD")


def bar(day: date, change_per_mille: int = 0) -> DailyBar:
    close = Decimal("6.00") * (1 + Decimal(change_per_mille) / 1000)
    return DailyBar(SEC.symbol, day, close, close, close, close, Decimal("6.00"), 1000, close * 1000)


def write_days(db: Path, days: list[date]) -> None:
    DataStore(db).write_snapshot(
        symbol=SEC.symbol, start_date=days[0], end_date=days[-1],
        trading_calendar=days, bars=[bar(d) for d in days],
        corp_actions=[], security_info=SEC, primary_source="baostock",
    )


def pool_file(tmp_path: Path, update: str = "2025-12-29", as_of: str = "2025-12-31") -> Path:
    path = tmp_path / "pool.json"
    fetch_and_freeze_pool(
        "hs300", 1, path, as_of=as_of,
        hs300_fetcher=lambda _: [{"code": "sh.600000", "code_name": SEC.name, "updateDate": update}],
    )
    return path


@pytest.mark.parametrize("update", ["", "12/29/2025", "2026-01-01"])
def test_hs300_requires_known_constituent_date(tmp_path: Path, update: str) -> None:
    with pytest.raises(PoolFetchError, match="成分日期"):
        pool_file(tmp_path, update)


@pytest.mark.parametrize("delta, expected", [(-1, "selected"), (0, "selected"), (1, "excluded_high_vol")])
def test_unrounded_volatility_boundary(delta: int, expected: str) -> None:
    returns = [5, -75, 75, 0, 0, -5, 0, 0, 0, 0, -50, 50, 0, 0, 0, 0, 0, -20, 0, 20 + delta]
    result = evaluate_symbol_lowvol20(
        symbol=SEC.symbol, name=SEC.name, pool_rank=1, segment="hs300",
        window_dates=DAYS, security_info=SEC,
        bars=[bar(d, r) for d, r in zip(DAYS, returns, strict=True)],
    )
    assert result.reason_code == expected
    if delta == 0:
        assert result.vol20 == 0.03


def test_offline_rejects_stale_and_gapped_calendar(tmp_path: Path) -> None:
    db = tmp_path / "history.duckdb"
    write_days(db, DAYS)
    with pytest.raises(SelectionError, match="未覆盖"):
        resolve_prestart_window_dates(backtest_start=date(2026, 2, 1), offline=True, db_path=db)
    with pytest.raises(SelectionError, match="最后一个交易日"):
        resolve_prestart_window_dates(backtest_start=START, cutoff_date=DAYS[-2], offline=True, db_path=db)
    with duckdb.connect(str(db)) as conn:
        conn.execute("DELETE FROM trade_cal WHERE trade_date = ?", [DAYS[9]])
    with pytest.raises(SelectionError, match="日历与快照"):
        resolve_prestart_window_dates(backtest_start=START, offline=True, db_path=db)

    partial = tmp_path / "partial.duckdb"
    write_days(partial, [DAYS[0] - timedelta(days=1), *DAYS[:9]])
    write_days(partial, DAYS[10:])
    with pytest.raises(SelectionError, match="未覆盖"):
        resolve_prestart_window_dates(backtest_start=START, offline=True, db_path=partial)


def test_source_calendar_requires_explicit_closed_days(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        {"calendar_date": "2025-12-05", "is_trading_day": "1"},
        {"calendar_date": "2025-12-07", "is_trading_day": "0"},
    ]
    monkeypatch.setattr(selection_source.bs, "query_trade_dates", lambda **_: None)
    monkeypatch.setattr(selection_source, "_consume_result_rows", lambda *_: rows)
    with pytest.raises(DataIntegrityError, match="日历未完整覆盖"):
        selection_source._query_trade_calendar("2025-12-05", "2025-12-07")
    rows.append({"calendar_date": "2025-12-06", "is_trading_day": "0"})
    assert selection_source._query_trade_calendar("2025-12-05", "2025-12-07") == [date(2025, 12, 5)]


def test_selection_requires_matching_dates_and_pool(tmp_path: Path) -> None:
    db = tmp_path / "history.duckdb"
    write_days(db, DAYS)
    options = dict(db_path=db, output_dir=tmp_path / "sel", backtest_start=START, offline=True)
    with pytest.raises(SelectionError, match="沪深 300"):
        run_annual_lowvol20_selection(pool_path=pool_file(tmp_path, as_of="2026-01-02"), **options)
    pool = pool_file(tmp_path)
    result = run_annual_lowvol20_selection(pool_path=pool, **options)
    parent = load_and_verify_pool(pool)
    child = load_and_verify_pool(result["selected_pool_path"])
    validate_selection_context(result, start_date=START, pool=parent, symbol=SEC.symbol)
    validate_selection_context(result, start_date=START, pool=child)
    with pytest.raises(SelectionError, match="回测起点"):
        validate_selection_context(result, start_date=DAYS[0], pool=parent)
    with pytest.raises(SelectionError, match="股票池"):
        validate_selection_context(result, start_date=START, pool=replace(parent, pool_id="different"))
    with pytest.raises(SelectionError, match="未包含"):
        validate_selection_context(result, start_date=START, symbol="600001.SH")
    with pytest.raises(SelectionError, match="上限"):
        validate_selection_context(dict(result, vol_threshold=float("nan")), start_date=START)
    with pytest.raises(SelectionError, match="计数"):
        validate_selection_context(dict(result, selected_codes=[]), start_date=START)


@pytest.mark.parametrize("cached", [False, True])
def test_prefetch_error_does_not_change_selection(tmp_path: Path, cached: bool) -> None:
    db = tmp_path / "history.duckdb"
    if cached:
        write_days(db, DAYS)
    calls = []

    def fetch(code: str, start: date, end: date) -> BaoStockFetchResult:
        calls.append(end)
        if end >= START:
            raise TimeoutError("future data missing")
        return BaoStockFetchResult(SEC, tuple(bar(d) for d in DAYS), tuple(DAYS), ())

    params = dict(
        pool_path=pool_file(tmp_path), db_path=db, backtest_start=START, output_dir=tmp_path / "sel",
        request_interval=0, calendar_fetcher=lambda *_: DAYS,
    )
    end = date(2026, 11, 30)
    selected = run_annual_lowvol20_selection(**params, prefetch_end=end, stock_fetcher=fetch)
    assert selected["selected_codes"] == [SEC.symbol]
    assert selected["prefetch_errors"] == {SEC.symbol: "future data missing"}
    assert calls == ([end] if cached else [end, DAYS[-1]])
    assert Path(selected["selected_pool_path"]).exists()

    # 同一目录再次选股，若结果为空，不能继续使用上一次非空的子池。
    params["db_path"] = tmp_path / "empty.duckdb"
    excluded = run_annual_lowvol20_selection(
        **params, stock_fetcher=lambda *_: BaoStockFetchResult(SEC, (), tuple(DAYS), ()),
    )
    assert excluded["selected_count"] == 0
    assert not Path(selected["selected_pool_path"]).exists()


def test_republish_rolls_back_partial_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = tmp_path / "history.duckdb"
    write_days(db, DAYS)
    options = dict(pool_path=pool_file(tmp_path), db_path=db, backtest_start=START,
                   output_dir=tmp_path / "sel", offline=True)
    first = run_annual_lowvol20_selection(**options)
    old_files = [Path(first[k]) for k in ("selection_json_path", "selection_csv_path", "selected_pool_path")]
    contents = {f: f.read_bytes() for f in old_files}
    original = Path.replace

    def fail_final_write(source: Path, target: Path) -> Path:
        if target == old_files[0] and source.name == "selection.json":
            raise OSError("write failed")
        return original(source, target)

    monkeypatch.setattr(Path, "replace", fail_final_write)
    with pytest.raises(OSError, match="write failed"):
        run_annual_lowvol20_selection(**options, vol_threshold=0.05)
    assert {f: f.read_bytes() for f in old_files} == contents
