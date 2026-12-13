"""#45 定版配置及历史核验。"""

import csv
from decimal import Decimal

import pytest

from aquant import current


def test_current_selection_and_source_freeze(monkeypatch):
    current.verify_current()
    assert current.CURRENT_STRATEGY == "c_weight"
    assert current.BASELINE == "ma_cross"
    assert current.COMPARISON == "ma_anchor_break"
    assert current.CAPITAL == Decimal("100000.00")
    assert current.WEIGHTS == tuple(Decimal(n) / 100 for n in (24, 22, 20, 18, 16))
    monkeypatch.setitem(current.FROZEN, "rolling.py", "0" * 64)
    with pytest.raises(ValueError, match="rolling.py"):
        current.verify_current()


def test_current_replay_requires_every_day():
    with (current.ROOT / "daily.csv").open(encoding="utf-8-sig", newline="") as f:
        daily = [r for r in csv.DictReader(f) if r["strategy"] == "c_weight"]
    assert current.check_history(daily) == "113684.31"
    daily[90]["equity"] = "0.00"
    with pytest.raises(ValueError, match="逐日权益"):
        current.check_history(daily)
    with pytest.raises(ValueError, match="逐日权益"):
        current.check_history(daily[1:])
