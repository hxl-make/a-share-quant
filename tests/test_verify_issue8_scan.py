"""原池审计工具的独立测试。夹具只在 pytest 临时目录中生成。"""

import csv
import hashlib
from pathlib import Path

import pytest


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def test_export_requires_matching_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import verify_issue8_scan as scan

    source = tmp_path / "summary.csv"
    comparison = tmp_path / "2025_per_stock_comparison.csv"
    output = tmp_path / "exclusions.csv"
    rows = []
    accounts = []
    metrics = dict(net_return=0, max_drawdown=0, win_rate="", trade_count=0, total_fees="0.00", final_equity=100000)
    for rank in range(1, 1001):
        code = f"{600000 + rank}.SH"
        segment = "hot" if rank <= 100 else "tech"
        if rank <= 77 or 101 <= rank <= 374:
            status, reason = "success", "ok"
            accounts.append(dict(code=code, segment=segment, baseline_status="success",
                                 **{"baseline_" + key: val for key, val in metrics.items()}))
        elif rank in (78, 375):
            status, reason = "failed", "failed_data"
            code = "000002.SZ" if rank == 78 else "002955.SZ"
        elif rank <= 96:
            status, reason = "skipped", "skipped_st"
        elif rank <= 100:
            status, reason = "skipped", "skipped_listed_after_start"
        else:
            status, reason = "skipped", "skipped_scope"
            code = f"{300000 + rank}.SZ"
        rows.append(dict(
            pool_rank=rank, code=code, name="测试", pool_id="a" * 64, pool_fetched_at="2026-12-11T18:00:00+08:00",
            segment=segment, pool_source="ths" if rank <= 100 else "sina_sw_tech(seed=20261211)",
            strategy_name="ma_cross", status=status, reason_code=reason, reason_detail=f"测试原因{rank}",
            **metrics,
        ))
    digest = hashlib.sha256("".join(f"{r['code']},{r['segment']}\n" for r in accounts).encode())
    monkeypatch.setattr(scan, "ISSUE8_SUCCESS_SHA256", digest.hexdigest())
    _write(comparison, accounts)
    _write(source, rows)
    scan.verify_and_export(source, comparison, output)
    with output.open(encoding="utf-8-sig", newline="") as stream:
        actual = list(csv.DictReader(stream))
    assert len(actual) == 649
    assert actual[0]["code"] == "000002.SZ" and actual[0]["reason_detail"] == "测试原因78"
    assert actual[-1]["status"] == "skipped"

    for index, changes in (
        (374, {"status": "success", "reason_code": "ok"}),  # 旧批次 352 成功
        (1, {"net_return": 0.01}),
        (77, {"reason_detail": ""}),
        (100, {"pool_source": "sina_sw_tech(seed=9)"}),
        (999, {"code": rows[0]["code"]}),
    ):
        invalid = rows.copy()
        invalid[index] = {**rows[index], **changes}
        _write(source, invalid)
        with pytest.raises(ValueError):
            scan.verify_and_export(source, comparison, tmp_path / "invalid.csv")
        assert not (tmp_path / "invalid.csv").exists()
