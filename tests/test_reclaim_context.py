"""#33 归因对照须覆盖所有原版买单，包括拒单、末日信号和未平仓。"""

from decimal import Decimal as D
from pathlib import Path

import pytest

from aquant.reclaim_context import _link, _market, _period, _read, _results


def _daily():
    return _market([
        dict(date="2025-02-03", index_return="0.10", up="3", down="1", limit_up="1", limit_down="0"),
        dict(date="2025-02-04", index_return="-0.10", up="2", down="2", limit_up="0", limit_down="0"),
    ])


def _sample():
    tags, orders = [], []
    for symbol, status in [("A", "filled"), ("B", "rejected"), ("C", "filled"), ("D", "end")]:
        day = "2025-02-04" if symbol == "D" else "2025-02-03"
        tags.append(dict(symbol=symbol, signal_date=day, update_date="2025-02-03", industry="C39"))
        orders.append(dict(year="2025", symbol=symbol, name=symbol, side="BUY", status=status,
                           signal_date=day, trade_date="2025-02-04" if symbol != "D" else ""))
    closed = [dict(entry_signal="2025-02-03", symbol="A", entry_date="2025-02-04",
                   exit_date="2025-02-05", net_pnl="12.00", net_return="0.02")]
    return tags, closed, orders


def test_use_signal_day_and_count_each_market_day_once():
    market = _daily()
    linked = _link(market, *_sample())
    assert _results(linked) == dict(signals=4, buys=2, closed=1, wins=1, net_pnl=D(12), mean_return=D(".02"))
    assert linked[1]["entry_date"] == linked[2]["exit_date"] == linked[3]["entry_date"] == ""
    stats = {r["scope"]: r for r in _period("2025", market, linked)}
    assert stats["all"]["index_return"] == D("-.01")
    assert stats["signal_days"]["index_mean"] == 0
    assert stats["all"]["mean_breadth"] == D(".625")
    assert stats["advancers"]["signals"] == 3 and stats["others"]["signals"] == 1
    assert stats["index_up"]["net_pnl"] == D(12) and stats["index_other"]["mean_return"] is None


@pytest.mark.parametrize("change", ["future", "missing", "duplicate", "purchase"])
def test_reject_unmatched_or_late_classification(change):
    tags, closed, orders = _sample()
    if change == "future":
        tags[0]["update_date"] = "2025-02-04"
    elif change == "missing":
        tags.pop()
    elif change == "duplicate":
        tags.append(tags[0])
    else:
        closed[0]["entry_date"] = "2025-02-03"
    with pytest.raises(ValueError):
        _link(_daily(), tags, closed, orders)


def test_inputs_and_fingerprint(tmp_path):
    inputs = Path(__file__).resolve().parents[1] / "docs/reports/issue33_reclaim/inputs"
    assert len(_read(inputs, "market33.csv")) == 462
    assert len(_read(inputs, "industry33.csv")) == 179
    (tmp_path / "market33.csv").write_text("date\n2025-01-02\n", encoding="utf-8")
    with pytest.raises(ValueError):
        _read(tmp_path, "market33.csv")
