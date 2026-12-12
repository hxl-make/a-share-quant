"""用独立账户的逐日账本直接核验等权组合及拒绝篡改的行为。"""

from datetime import date
from decimal import Decimal

import pytest

from aquant.data.store import DataStore
from aquant.models import DailyBar, SecurityInfo
from aquant.report.ledger_curves import replay_portfolio_nav
from aquant.runner import ledger_sha256, run_single_backtest
from aquant.strategies.annual_lowvol20_ma_cross import AnnualLowVol20MaCrossStrategy
from aquant.strategies.ma_cross import MaCrossStrategy


@pytest.fixture()
def accounts(tmp_path):
    days = [date(2025, 1, n) for n in (2, 3, 6, 7, 8, 9)]
    cash = Decimal("100000.00")
    codes = ["600000.SH", "600001.SH"]
    store = DataStore(tmp_path / "bound.duckdb")
    params = dict(short_window=1, long_window=2)
    manifest = dict(db_path=store.db_path, start_date=str(days[0]), end_date=str(days[-1]),
                    initial_cash=str(cash), strategy_params=params, slippage_ticks=1)
    base, low, values = {}, {}, []
    for code, last in zip(codes, ["10.60", "9.90"], strict=True):
        bars = []
        prev = Decimal("10")
        for day, price in zip(days, ("10", "9.8", "10", "10.1", "10.3", last), strict=True):
            close = Decimal(price)
            bars.append(DailyBar(code, day, close, close, close, close, prev, 1000000, close * 1000000))
            prev = close
        meta = store.write_snapshot(
            symbol=code, start_date=days[0], end_date=days[-1], bars=bars, trading_calendar=days,
            security_info=SecurityInfo(code, code, "SH", "STOCK", "MAINBOARD"), corp_actions=[],
            primary_source="baostock",
        )
        bundle = store.load_snapshot(meta.snapshot_id)
        for records, strategy in (
            (base, MaCrossStrategy(**params)),
            (low, AnnualLowVol20MaCrossStrategy(selected_symbols=codes[:1], **params)),
        ):
            result, _, _ = run_single_backtest(bundle, code, days[0], days[-1], strategy, cash, 1, write_reports=False)
            records[code] = dict(code=code, bound_snapshot_id=meta.snapshot_id, ledger_sha256=ledger_sha256(result),
                                 final_equity=str(result.final_equity), trading_days=len(days))
            if records is base:
                values.append([float(r.equity / cash) for r in result.daily_equity])
    args = dict(base_manifest=manifest, low_manifest=manifest, base_items=base, low_items=low,
                comparable_codes=codes, selected_codes=codes[:1])
    return args, days, values


def test_daily_nav_uses_initial_weights_and_keeps_cash(accounts):
    args, days, (selected, other) = accounts
    assert selected[-1] > 1 > other[-1]
    rows = replay_portfolio_nav(**args)
    assert [r["trade_date"] for r in rows] == list(map(str, days))
    for row, a, b in zip(rows, selected, other, strict=True):
        assert row["baseline_all_comparable"] == pytest.approx((a + b) / 2)
        assert row["lowvol_all_comparable_with_cash"] == pytest.approx((a + 1) / 2)
        assert row["unselected_tradable_baseline"] == b
    args["comparable_codes"] = args["selected_codes"]
    assert all(row["unselected_tradable_baseline"] is None for row in replay_portfolio_nav(**args))
    args["comparable_codes"] = []
    assert replay_portfolio_nav(**args) == []


def test_replay_rejects_missing_store_and_inconsistent_ledgers(accounts, tmp_path):
    args, _, _ = accounts
    record = args["low_items"]["600001.SH"]
    for key, value, message in (("ledger_sha256", "a" * 64, "摘要"),
                                ("trading_days", 5, "交易日"), ("final_equity", "99999", "期末净值")):
        original = record[key]
        record[key] = value
        with pytest.raises(ValueError, match=message):
            replay_portfolio_nav(**args)
        record[key] = original
    missing = tmp_path / "missing.duckdb"
    args["base_manifest"]["db_path"] = missing
    with pytest.raises(FileNotFoundError):
        replay_portfolio_nav(**args)
    assert not missing.exists()
