"""Issue #11 原始扫描与复跑账本的交付检查。"""

import csv
from collections import Counter
from html import unescape
from pathlib import Path

import pytest

from aquant.report.issue8_scan import SCAN_FIELDS, merge_original_scan


REPORTS = Path(__file__).resolve().parents[1] / "docs/reports/issue11_lowvol20"
ORIGINAL = REPORTS / "inputs/original_scan_2025_nonsuccess_649.csv"


def _read(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def test_published_scan_retains_every_source_field_and_separates_ranks():
    rerun = _read(REPORTS / "2025_per_stock_comparison.csv")
    expected = merge_original_scan(ORIGINAL, rerun)
    actual = _read(REPORTS / "2025_original_scan.csv")
    assert len(actual) == len({r["code"] for r in actual}) == 1000
    assert Counter(r["reason_code"] for r in actual) == {
        "ok": 351, "skipped_scope": 625, "skipped_st": 18, "skipped_listed_after_start": 1,
        "skipped_listed_after_end": 3, "failed_data": 2,
    }
    for row, source in zip(actual, expected, strict=True):
        assert row == {key: source.get(key) or "" for key in row}
        if row["status"] == "success":
            assert row["rerun_rank"] and not row["pool_rank"]
        else:
            assert row["pool_rank"] and row["reason_detail"]
            assert not any(value for key, value in row.items() if key not in SCAN_FIELDS)


@pytest.mark.parametrize("file", ["index.html", "2025_comparison_report.html"])
def test_html_scan_has_complete_errors_and_links(file):
    page = unescape((REPORTS / file).read_text(encoding="utf-8"))
    scan = page.split('id="original-scan-2025"', 1)[1].split("</section>", 1)[0]
    assert 'href="2025_original_scan.csv"' in scan
    assert scan.count('data-status="success"') == scan.count('href="#rerun-') == 351
    assert scan.count('data-status="skipped"') == 647
    assert scan.count('data-status="failed"') == 2
    for row in _read(ORIGINAL):
        assert row["code"] in scan and row["reason_detail"] in scan


def test_scan_rejects_altered_source_wrong_stocks_or_unsuccessful_rerun(tmp_path):
    rerun = _read(REPORTS / "2025_per_stock_comparison.csv")
    modified = tmp_path / "modified.csv"
    modified.write_bytes(ORIGINAL.read_bytes().replace(b"2025-03-31", b"2025-04-01"))
    with pytest.raises(ValueError, match="原始记录"):
        merge_original_scan(modified, rerun)
    with pytest.raises(ValueError, match="351"):
        merge_original_scan(ORIGINAL, rerun[1:] + rerun[1:2])
    rerun[0]["baseline_status"] = "failed"
    with pytest.raises(ValueError, match="未成功复跑"):
        merge_original_scan(ORIGINAL, rerun)
