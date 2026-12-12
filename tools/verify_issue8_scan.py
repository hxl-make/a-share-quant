"""核对 Issue #8 原始 1000 股批次，用原始行导出跳过与失败明细。"""

import argparse
from collections import Counter
import csv
from datetime import datetime
import hashlib
import math
from pathlib import Path
import re
from tempfile import TemporaryDirectory


# Issue #8 的成功表按代码升序，每行 "代码,段\n"，包括末行 LF。
ISSUE8_SUCCESS_SHA256 = "c570e0ce65a5aa2754d4be87c24b3afc14c81f3333f482e68535b46eccfbf77a"
OUT_FIELDS = (
    "pool_id", "pool_fetched_at", "pool_rank", "code", "name", "segment",
    "pool_source", "status", "reason_code", "reason_detail",
)


def _rows(path: Path) -> dict[str, dict[str, str]]:
    result = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError(f"{path} 表头缺失或列名重复。")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"{path} 第 {reader.line_num} 行字段数错误。")
            code = row["code"]
            if not re.fullmatch(r"[0-9]{6}\.(SH|SZ|BJ)", code) or code in result:
                raise ValueError(f"{path} 代码格式错误或重复 {code}。")
            result[code] = row
    return result


def _check_baseline(row: dict[str, str], comparison: dict[str, str]) -> None:
    code = row["code"]
    if comparison["baseline_status"] != "success" or comparison["segment"] != row["segment"]:
        raise ValueError(f"{code} 的成功状态或所属分段不同。")
    for field in ("net_return", "max_drawdown", "win_rate", "trade_count", "total_fees", "final_equity"):
        original, current = row[field], comparison["baseline_" + field]
        if field == "win_rate" and original == current == "":
            continue
        if not math.isfinite(float(original)) or float(original) != float(current):
            raise ValueError(f"{code} 的 {field} 与复跑基线不一致。")


def verify_and_export(summary: Path, comparison: Path, output: Path) -> None:
    """只接受同一批次、计数闭合且成功股与复跑基线一致的两份报告。"""
    if output.resolve() in {summary.resolve(), comparison.resolve()}:
        raise ValueError("导出路径不能覆盖输入文件。")
    rows = _rows(summary)
    current = _rows(comparison)
    statuses = Counter(r["status"] for r in rows.values())
    if statuses != {"success": 351, "skipped": 647, "failed": 2}:
        raise ValueError(f"原始批次计数不符，期望 351 成功、647 跳过、2 失败，实际 {dict(statuses)}。")
    successful = {code for code, r in rows.items() if r["status"] == "success"}
    payload = "".join(f"{code},{rows[code]['segment']}\n" for code in sorted(successful))
    if successful != current.keys() or hashlib.sha256(payload.encode()).hexdigest() != ISSUE8_SUCCESS_SHA256:
        raise ValueError("成功股清单与 Issue #8 或 2025 复跑清单不一致。")

    pool_ids = {r["pool_id"] for r in rows.values()}
    times = {r["pool_fetched_at"] for r in rows.values()}
    if len(pool_ids) != 1 or not re.fullmatch("[a-f0-9]{64}", next(iter(pool_ids))) or len(times) != 1:
        raise ValueError("原始记录缺少一致的股票池 ID 或冻结时间。")
    frozen_at = datetime.fromisoformat(next(iter(times)))
    # 原批次在 12 月 11 日取榜，完成时点不能晚于 Issue #8 公布结果的时间。
    if (frozen_at.tzinfo is None
            or not datetime.fromisoformat("2026-12-11T00:00:00+08:00") <= frozen_at
            <= datetime.fromisoformat("2026-12-12T07:05:28+00:00")):
        raise ValueError("批次的冻结时间不在 Issue #8 取榜至公布结果的区间内。")
    ordered = sorted(rows.values(), key=lambda r: int(r["pool_rank"]))
    excluded = []
    for rank, row in enumerate(ordered, 1):
        code = row["code"]
        segment, source = ("hot", "ths") if rank <= 100 else ("tech", "sina_sw_tech(seed=20261211)")
        if (int(row["pool_rank"]) != rank or row["segment"] != segment
                or row["pool_source"] != source or row["strategy_name"] != "ma_cross"):
            raise ValueError(f"{code} 的排名、分段、来源或基线与 Issue #8 不一致。")
        if row["status"] == "success":
            _check_baseline(row, current[code])
        else:
            if any(not row[field].strip() for field in ("name", "reason_code", "reason_detail")):
                raise ValueError(f"{code} 缺少名称或逐股排除原因，请核对原始记录。")
            excluded.append(row)
    reasons = Counter(r["reason_code"] for r in excluded if r["status"] == "skipped")
    if (reasons["skipped_scope"] != 625 or reasons["skipped_st"] != 18
            or reasons["skipped_listed_after_end"] + reasons["skipped_listed_after_start"] != 4):
        raise ValueError(f"跳过原因计数与 Issue #8 不一致，实际 {dict(reasons)}。")
    failed = {r["code"] for r in excluded if r["status"] == "failed" and r["reason_code"] == "failed_data"}
    if failed != {"000002.SZ", "002955.SZ"}:
        raise ValueError("失败股代码或原因与 Issue #8 不一致。")

    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as stage:
        tmp = Path(stage) / "exclusions.csv"
        with tmp.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(OUT_FIELDS)
            for row in excluded:
                writer.writerow([row[field] for field in OUT_FIELDS])
        tmp.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", type=Path, required=True, help="原始 1000 股批次 summary.csv")
    parser.add_argument("--comparison", type=Path, required=True, help="2025_per_stock_comparison.csv")
    parser.add_argument("--output", type=Path, required=True, help="核对成功后的 649 行明细 CSV")
    args = parser.parse_args()
    try:
        verify_and_export(args.summary, args.comparison, args.output)
    except (KeyError, OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
    print(f"核对通过，已导出 647 只跳过及 2 只失败股的逐股原因至 {args.output}")
